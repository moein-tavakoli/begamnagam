"""Transactional, fixed-text SMS notices for new support messages."""
from datetime import timedelta

from cryptography.fernet import InvalidToken
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from .budget import lock_dispatch_control, observe_cost, reserve_cost
from .invitations import lock_phone
from .limits import policy
from .models import Account, SupportReplyNotice
from .privacy import decrypt, digest, normalize_phone
from .providers import Kavenegar, ProviderDisabled, ProviderRejected, ProviderUnknown
from .reconciliation import due_reconciliation_ids
from .safety import defer_until_open
from .sms import sms_segments

REPLY_NOTICE = 'پشتیبانی بگم نگم به پیامت پاسخ داد.'
ADMIN_NOTICE = 'کاربری درخواست پشتیبانی دارد.'
QUEUE_LIFETIME = timedelta(hours=24)
LOOKUP_LIFETIME = timedelta(hours=12)
LOOKUP_COOLDOWN = timedelta(minutes=5)
LEASE = timedelta(seconds=30)
LOOKUP_STATUSES = ('submitting', 'unknown', 'accepted')


def live_sms_available():
    return (not settings.DEMO_MODE and settings.SMS_BACKEND == 'kavenegar'
            and settings.PROVIDER_ENVIRONMENT == 'live'
            and settings.PROVIDER_NETWORK_MODE == 'external' and settings.LIVE_PROVIDERS_ENABLED)


def enabled(role):
    return live_sms_available() and (
        settings.SUPPORT_REPLY_SMS_ENABLED if role == 'staff' else bool(settings.SUPPORT_ADMIN_SMS_PHONE_CIPHER)
    )


def admin_recipient_phone():
    cipher = settings.SUPPORT_ADMIN_SMS_PHONE_CIPHER
    if not cipher:
        return ''
    try:
        return normalize_phone(decrypt(cipher))
    except (InvalidToken, ValueError):
        return ''


@sensitive_variables('phone')
def enqueue(message):
    if not enabled(message.role):
        return
    if message.role == 'staff':
        recipient_hash = message.conversation.account.phone_hash
    else:
        phone = admin_recipient_phone()
        if not phone:
            return
        recipient_hash = digest(phone)
    notice = SupportReplyNotice.objects.create(reply=message, recipient_hash=recipient_hash)
    transaction.on_commit(lambda: publish(notice.pk), robust=True)


def publish(notice_id):
    from .tasks import deliver_support_reply

    try:
        deliver_support_reply.delay(str(notice_id))
    except Exception:
        # Beat republishes pending intents. The queue contains only the notice ID.
        pass


def publish_due():
    roles = [role for role in ('staff', 'customer') if enabled(role)]
    if not roles:
        return
    pending = SupportReplyNotice.objects.filter(status='pending', available_at__lte=timezone.now(), reply__role__in=roles)
    for notice_id in pending.order_by('available_at', 'pk').values_list('pk', flat=True)[:100]:
        publish(notice_id)


def finish(notice, status, code='', reference=''):
    notice.status = status
    notice.last_error_code = code
    notice.checked_at = timezone.now()
    notice.lease_until = None
    if reference:
        notice.provider_reference = reference
    notice.save(update_fields=['status', 'last_error_code', 'checked_at', 'lease_until', 'provider_reference'])


def locked_notice(notice_id, metadata):
    # Same recipient-before-account lock order as actual SMS submission.
    state = lock_phone(metadata['recipient_hash'])
    account = None
    if metadata['reply__role'] == 'staff':
        account = Account.objects.select_for_update(of=('self',)).select_related('user').get(
            pk=metadata['reply__conversation__account_id'])
    notice = SupportReplyNotice.objects.select_for_update().get(pk=notice_id)
    return state, account, notice


def eligible(notice, state, account, role, admin_phone_hash):
    if not enabled(role):
        finish(notice, 'suppressed', 'sms_disabled')
    elif account and (account.suspended or account.deletion_requested_at or not account.user.is_active):
        finish(notice, 'suppressed', 'account_unavailable')
    elif state.blocked or (account and (account.phone_hash != notice.recipient_hash or not account.phone_cipher)):
        finish(notice, 'suppressed', 'recipient_unavailable')
    elif role == 'customer' and admin_phone_hash != notice.recipient_hash:
        finish(notice, 'suppressed', 'recipient_unavailable')
    elif settings.SMS_RECIPIENT_POLICY != 'all' and notice.recipient_hash not in settings.PILOT_RECIPIENT_HASHES:
        finish(notice, 'suppressed', 'outside_pilot_allowlist')
    else:
        return True
    return False


def apply_result(notice, result):
    observe_cost('support:' + str(notice.pk), result.cost_rial)
    status = result.status
    if status in ('accepted', 'delivered'):
        finish(notice, status, reference=result.reference)
    elif status == 'failed':
        finish(notice, status, 'provider_terminal_failure', result.reference)
    else:
        finish(notice, 'unknown', 'submission_uncertain', result.reference)


@sensitive_variables('phone', 'admin_phone')
def submit(notice_id):
    metadata = SupportReplyNotice.objects.filter(pk=notice_id, status='pending').values(
        'recipient_hash', 'reply__role', 'reply__conversation__account_id').first()
    if not metadata:
        return
    role = metadata['reply__role']
    is_reply = role == 'staff'
    admin_phone = '' if is_reply else admin_recipient_phone()
    admin_phone_hash = digest(admin_phone) if admin_phone else ''
    origin = settings.APP_BASE_URL.rstrip('/')
    text = f'{REPLY_NOTICE}\n{origin}' if is_reply else f'{ADMIN_NOTICE}\n{origin}/manage/support'
    with transaction.atomic():
        state, account, notice = locked_notice(notice_id, metadata)
        now = timezone.now()
        if notice.status != 'pending' or notice.available_at > now:
            return
        if notice.created_at <= now - QUEUE_LIFETIME:
            finish(notice, 'suppressed', 'queue_expired')
            return
        if not eligible(notice, state, account, role, admin_phone_hash) or defer_until_open(notice, respect_sending_window=is_reply):
            return
        if sms_segments(text) != 1:
            finish(notice, 'failed', 'sms_configuration_invalid')
            return
        try:
            reserve_cost('support:' + str(notice.pk), 'support', policy().sms_max_cost_rial)
        except ProviderDisabled:
            finish(notice, 'suppressed', 'provider_budget_unavailable')
            return
        # Commit the attempt before touching Kavenegar. An ambiguous worker
        # interruption can be looked up by local_id but is never submitted again.
        notice.submission_claimed_at = timezone.now()
        claim = notice.submission_claimed_at + LEASE
        notice.status = 'submitting'
        notice.lease_until = claim
        notice.save(update_fields=['status', 'submission_claimed_at', 'lease_until'])

    with transaction.atomic():
        state, account, notice = locked_notice(notice_id, metadata)
        if notice.status != 'submitting' or notice.lease_until != claim or claim <= timezone.now():
            return
        if not eligible(notice, state, account, role, admin_phone_hash):
            return
        lock_dispatch_control()
        if defer_until_open(notice, respect_sending_window=is_reply):
            finish(notice, 'suppressed', notice.last_error_code)
            return
        try:
            phone = normalize_phone(decrypt(account.phone_cipher)) if is_reply else admin_phone
        except (InvalidToken, ValueError):
            finish(notice, 'suppressed', 'recipient_unavailable')
            return
        if digest(phone) != notice.recipient_hash:
            finish(notice, 'suppressed', 'recipient_unavailable')
            return
        try:
            result = Kavenegar().submit(phone=phone, text=text, local_id=notice.local_id)
        except ProviderRejected:
            finish(notice, 'failed', 'provider_rejected')
        except (ProviderUnknown, ProviderDisabled):
            finish(notice, 'unknown', 'submission_uncertain')
        else:
            apply_result(notice, result)


def reconcile(notice_id):
    if not live_sms_available():
        return
    with transaction.atomic():
        now = timezone.now()
        notice = SupportReplyNotice.objects.select_for_update().filter(
            pk=notice_id, status__in=LOOKUP_STATUSES, submission_claimed_at__gt=now - LOOKUP_LIFETIME).first()
        if (not notice
                or (notice.lease_until and notice.lease_until > now)
                or (notice.checked_at and notice.checked_at > now - LOOKUP_COOLDOWN)):
            return
        claim = now + LEASE
        notice.lease_until = claim
        notice.save(update_fields=['lease_until'])

    try:
        result = Kavenegar().status(local_id=notice.local_id, message_id=notice.provider_reference)
    except (ProviderDisabled, ProviderRejected, ProviderUnknown):
        SupportReplyNotice.objects.filter(pk=notice_id, lease_until=claim).update(
            lease_until=None, checked_at=timezone.now(),
            status='unknown' if notice.status == 'submitting' else notice.status)
        return
    with transaction.atomic():
        notice = SupportReplyNotice.objects.select_for_update().filter(pk=notice_id, lease_until=claim).first()
        if notice:
            apply_result(notice, result)


def reconcile_due():
    if not live_sms_available():
        return
    now = timezone.now()
    notices = SupportReplyNotice.objects.filter(status__in=LOOKUP_STATUSES, submission_claimed_at__gt=now - LOOKUP_LIFETIME)
    for notice_id in due_reconciliation_ids(notices, now=now, cooldown=LOOKUP_COOLDOWN):
        reconcile(notice_id)

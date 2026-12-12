"""One fixed notification after funding, with a durable no-resend submission claim."""
from datetime import timedelta

from cryptography.fernet import InvalidToken
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from .budget import lock_dispatch_control, observe_cost, reserve_cost
from .invitations import lock_phone
from .limits import next_sending_time, policy, recipient_next_allowed
from .models import PackageGift
from .privacy import digest, normalize_phone
from .providers import Kavenegar, ProviderDisabled, ProviderRejected, ProviderUnknown
from .sms import site_sms_origin, sms_segments
from .support_notification import live_sms_available

PENDING_LIFETIME = timedelta(days=1)
LOOKUP_INTERVAL = timedelta(minutes=5)
LOOKUP_LIFETIME = timedelta(hours=12)


def enabled():
    if settings.DEMO_MODE:
        return settings.SMS_BACKEND == 'console'
    return (settings.PACKAGE_GIFT_SMS_ENABLED and live_sms_available()
            and settings.PROVIDER_CONTRACT_APPROVED and settings.REFUND_PROCESS_APPROVED
            and 0 < policy().sms_max_cost_rial <= settings.PACKAGE_GIFT_SMS_DAILY_BUDGET_RIAL)


def publish(gift_id):
    from .tasks import deliver_package_gift
    try:
        deliver_package_gift.delay(str(gift_id))
    except Exception:
        # Beat republishes pending intents.
        pass


def publish_due():
    now = timezone.now()
    PackageGift.objects.filter(notice_status='pending', purchase__credited_at__lt=now-PENDING_LIFETIME).update(
        notice_status='suppressed', recipient_phone='', notice_checked_at=now)
    PackageGift.objects.filter(notice_status='waiting', purchase__created_at__lt=now-timedelta(days=30)).exclude(
        recipient_phone='').update(recipient_phone='')
    if settings.DEMO_MODE or not enabled():
        return
    ready = PackageGift.objects.filter(notice_status='pending', notice_available_at__lte=now,
        purchase__environment='live').order_by('notice_available_at', 'pk').values_list('pk', flat=True)
    for gift_id in ready[:50]:
        publish(gift_id)


def finish(gift, status, reference=''):
    gift.notice_status = status
    gift.notice_checked_at = timezone.now()
    gift.recipient_phone = ''
    if reference:
        gift.notice_reference = reference
    gift.save(update_fields=['notice_status', 'notice_checked_at', 'recipient_phone', 'notice_reference'])


def next_allowed(state, now, gift):
    times = (next_sending_time(timezone.localtime(now)), recipient_next_allowed(state, now, exclude_package_gift=gift.pk))
    return max((value for value in times if value), default=None)


def allowed(gift, state):
    return (gift.purchase.credited_at and not gift.accepted_at and not state.blocked
            and (settings.SMS_RECIPIENT_POLICY == 'all' or gift.recipient_hash in settings.PILOT_RECIPIENT_HASHES))


@sensitive_variables('name', 'text')
def notice_text(gift):
    name = gift.sender_name
    source = name + ' برایت بستهٔ پیام هدیه خریده.' if name else 'یکی از آشنایانت برایت بستهٔ پیام هدیه خریده.'
    reply = '\nبعد از پذیرش می‌تونی جواب بدی.' if gift.allow_reply else ''
    origin = site_sms_origin()
    text = f'{source}{reply}\nپذیرش هدیه: {origin}/gifts\nلغو دریافت: {origin}/preferences'
    if sms_segments(text) > 3:
        raise ValueError('Gift notice does not fit')
    return text


def apply_result(gift, result):
    observe_cost('package-gift:' + str(gift.pk), result.cost_rial)
    status = result.status if result.status in {'accepted', 'delivered', 'failed'} else 'unknown'
    finish(gift, status, result.reference)


@sensitive_variables('phone', 'text')
def submit(gift_id):
    if settings.DEMO_MODE or not enabled():
        return
    gifts = PackageGift.objects.select_related('purchase').filter(pk=gift_id, purchase__environment='live')
    target = gifts.values_list('recipient_hash', flat=True).first()
    if not target:
        return
    with transaction.atomic():
        state = lock_phone(target)
        gift = gifts.select_for_update(of=('self',)).get()
        now = timezone.now()
        if gift.notice_status != 'pending' or gift.notice_available_at > now:
            return
        if not allowed(gift, state) or gift.purchase.credited_at <= now-PENDING_LIFETIME:
            finish(gift, 'suppressed')
            return
        blocked_until = next_allowed(state, now, gift)
        if lock_dispatch_control().halted or blocked_until:
            gift.notice_available_at = blocked_until or now + LOOKUP_INTERVAL
            gift.save(update_fields=['notice_available_at'])
            return
        try:
            reserve_cost('package-gift:' + str(gift.pk), 'package_gift', policy().sms_max_cost_rial)
        except ProviderDisabled:
            finish(gift, 'suppressed')
            return
        gift.notice_status = 'submitting'
        gift.notice_claimed_at = now
        gift.save(update_fields=['notice_status', 'notice_claimed_at'])

    with transaction.atomic():
        state = lock_phone(target)
        gift = gifts.select_for_update(of=('self',)).get()
        if gift.notice_status != 'submitting':
            return
        if (not enabled() or not allowed(gift, state) or lock_dispatch_control().halted
                or next_allowed(state, timezone.now(), gift)):
            finish(gift, 'suppressed')
            return
        try:
            phone = normalize_phone(gift.recipient_phone)
            text = notice_text(gift)
        except (InvalidToken, ValueError):
            finish(gift, 'suppressed')
            return
        if digest(phone) != target:
            finish(gift, 'suppressed')
            return
        try:
            result = Kavenegar().submit(phone=phone, text=text, local_id=gift.notice_local_id)
        except ProviderRejected:
            finish(gift, 'failed')
        except (ProviderUnknown, ProviderDisabled):
            finish(gift, 'unknown')
        else:
            apply_result(gift, result)


def reconcile_due():
    if settings.DEMO_MODE or not live_sms_available():
        return
    now = timezone.now()
    ready = PackageGift.objects.filter(notice_status__in=['submitting', 'accepted', 'unknown'],
        purchase__environment='live', notice_claimed_at__lte=now-LOOKUP_INTERVAL).filter(
        Q(notice_checked_at__isnull=True) | Q(notice_checked_at__lte=now-LOOKUP_INTERVAL))
    for gift_id in ready.order_by('notice_checked_at', 'notice_claimed_at', 'pk').values_list('pk', flat=True)[:50]:
        reconcile(gift_id, now)


def reconcile(gift_id, now):
    with transaction.atomic():
        gift = PackageGift.objects.select_for_update().get(pk=gift_id)
        if (gift.notice_status not in {'submitting', 'accepted', 'unknown'}
                or gift.notice_checked_at and gift.notice_checked_at > now-LOOKUP_INTERVAL):
            return
        if gift.notice_claimed_at <= now-LOOKUP_LIFETIME:
            finish(gift, 'unresolved')
            return
        gift.notice_checked_at = now
        gift.save(update_fields=['notice_checked_at'])
    try:
        result = Kavenegar().status(local_id=gift.notice_local_id, message_id=gift.notice_reference)
    except (ProviderDisabled, ProviderUnknown, ProviderRejected):
        return
    with transaction.atomic():
        gift = PackageGift.objects.select_for_update().get(pk=gift_id)
        if gift.notice_status in {'submitting', 'accepted', 'unknown'} and gift.notice_checked_at == now:
            apply_result(gift, result)

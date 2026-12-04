"""Deliver confirmed administrative SMS jobs with durable, single-attempt claims."""
from datetime import timedelta

from cryptography.fernet import InvalidToken
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from .admin_broadcasts import PERMISSION, audience, mode, validate_snapshot
from .budget import lock_dispatch_control, observe_cost, reserve_cost
from .invitations import lock_phone
from .limits import policy, recipient_next_allowed
from .models import Account, AdminSMSBroadcast, AdminSMSDelivery
from .privacy import decrypt, digest, normalize_phone
from .providers import Kavenegar, ProviderDisabled, ProviderRejected, ProviderUnknown
from .reconciliation import due_reconciliation_ids
from .safety import defer_until_open
from .services import APIError
from .support_notification import live_sms_available

QUEUE_LIFETIME = timedelta(hours=24)
LOOKUP_LIFETIME = timedelta(hours=12)
LOOKUP_COOLDOWN = timedelta(minutes=5)
LEASE = timedelta(seconds=30)
PUBLICATION_LEASE = timedelta(minutes=5)
LOOKUP_STATUSES = ('submitting', 'unknown', 'accepted')


def publish_due():
    from .tasks import deliver_admin_sms

    now = timezone.now()
    claim = now + PUBLICATION_LEASE
    with transaction.atomic():
        due = list(AdminSMSDelivery.objects.select_for_update(skip_locked=True).filter(
            status='pending', available_at__lte=now).filter(
            Q(publish_after__isnull=True) | Q(publish_after__lte=now)
        ).order_by('available_at', 'pk').values_list('pk', flat=True)[:25])
        AdminSMSDelivery.objects.filter(pk__in=due).update(publish_after=claim)
    for position, delivery_id in enumerate(due):
        try:
            deliver_admin_sms.delay(delivery_id)
        except Exception:
            # Only the unpublished tail may be reclaimed immediately.
            AdminSMSDelivery.objects.filter(pk__in=due[position:], status='pending', publish_after=claim).update(
                publish_after=None)
            break


def finish(item, status, code='', reference=''):
    item.status = status
    item.last_error_code = code
    item.checked_at = timezone.now()
    item.lease_until = None
    if reference:
        item.provider_reference = reference
    item.save(update_fields=['status', 'last_error_code', 'checked_at', 'lease_until', 'provider_reference'])


def locked_delivery(delivery_id, meta):
    # Shared with message delivery, signup and opt-out.
    state = lock_phone(meta['recipient_hash'])
    account = Account.objects.select_for_update(of=('self',)).filter(pk=meta['recipient_id']).first()
    item = AdminSMSDelivery.objects.select_related('campaign__actor').defer('campaign__message').select_for_update(
        of=('self',)).filter(pk=delivery_id).first()
    return state, account, item


def eligible(item, state, account, campaign):
    if mode() != campaign.mode:
        finish(item, 'suppressed', 'sms_disabled')
    elif not (campaign.actor.is_staff and campaign.actor.is_active and campaign.actor.has_perm(PERMISSION)):
        finish(item, 'suppressed', 'operator_unavailable')
    elif (account is None or state.blocked or account.phone_hash != item.recipient_hash
            or not audience(campaign.group, campaign.mode).filter(pk=account.pk).exists()):
        finish(item, 'suppressed', 'recipient_unavailable')
    else:
        return True
    return False


def apply_result(item, result):
    observe_cost('admin-sms:' + str(item.pk), result.cost_rial)
    if result.status in ('accepted', 'delivered'):
        finish(item, result.status, reference=result.reference)
    elif result.status == 'failed':
        finish(item, 'failed', 'provider_terminal_failure', result.reference)
    else:
        finish(item, 'unknown', 'submission_uncertain', result.reference)


@sensitive_variables('phone', 'message', 'item', 'campaign')
def submit(delivery_id):
    meta = AdminSMSDelivery.objects.filter(pk=delivery_id, status='pending').values(
        'recipient_id', 'recipient_hash').first()
    if not meta:
        return

    with transaction.atomic():
        state, account, item = locked_delivery(delivery_id, meta)
        now = timezone.now()
        if not item or item.status != 'pending' or item.available_at > now:
            return
        campaign = item.campaign
        if campaign.created_at <= now - QUEUE_LIFETIME:
            finish(item, 'suppressed', 'queue_expired')
            return
        if not eligible(item, state, account, campaign) or defer_until_open(item):
            return
        next_at = recipient_next_allowed(state, now, exclude_admin_sms=item.pk)
        if next_at:
            item.available_at = min(next_at, campaign.created_at + QUEUE_LIFETIME)
            item.last_error_code = 'recipient_cooldown'
            item.publish_after = None
            item.save(update_fields=['available_at', 'last_error_code', 'publish_after'])
            return
        try:
            validate_snapshot(campaign)
        except (APIError, InvalidToken):
            finish(item, 'suppressed', 'unreviewed_snapshot')
            return
        if campaign.mode == 'demo':
            item.submission_claimed_at = timezone.now()
            item.save(update_fields=['submission_claimed_at'])
            finish(item, 'delivered_demo')
            return
        try:
            reserve_cost('admin-sms:' + str(item.pk), 'admin_sms', policy().sms_max_cost_rial)
        except ProviderDisabled:
            finish(item, 'suppressed', 'provider_budget_unavailable')
            return
        item.submission_claimed_at = timezone.now()
        claim = item.submission_claimed_at + LEASE
        item.lease_until = claim
        item.status = 'submitting'
        item.save(update_fields=['status', 'submission_claimed_at', 'lease_until'])

    with transaction.atomic():
        state, account, item = locked_delivery(delivery_id, meta)
        if not item or item.status != 'submitting' or item.lease_until != claim or claim <= timezone.now():
            return
        lock_dispatch_control()
        campaign = AdminSMSBroadcast.objects.defer('message').select_for_update().get(pk=item.campaign_id)
        if not eligible(item, state, account, campaign):
            return
        if defer_until_open(item):
            finish(item, 'suppressed', item.last_error_code)
            return
        if recipient_next_allowed(state, timezone.now(), exclude_admin_sms=item.pk):
            finish(item, 'suppressed', 'recipient_cooldown')
            return
        try:
            phone = normalize_phone(decrypt(account.phone_cipher))
        except (InvalidToken, ValueError):
            finish(item, 'suppressed', 'recipient_unavailable')
            return
        if digest(phone) != item.recipient_hash:
            finish(item, 'suppressed', 'recipient_unavailable')
            return
        try:
            message = validate_snapshot(campaign)
        except (APIError, InvalidToken):
            finish(item, 'suppressed', 'unreviewed_snapshot')
            return
        try:
            result = Kavenegar().submit(phone=phone, text=message, local_id=item.local_id)
        except ProviderRejected:
            finish(item, 'failed', 'provider_rejected')
        except (ProviderUnknown, ProviderDisabled):
            finish(item, 'unknown', 'submission_uncertain')
        else:
            apply_result(item, result)


def reconcile(delivery_id):
    with transaction.atomic():
        now = timezone.now()
        item = AdminSMSDelivery.objects.select_for_update().filter(
            pk=delivery_id, campaign__mode='live', status__in=LOOKUP_STATUSES,
            submission_claimed_at__gt=now - LOOKUP_LIFETIME).first()
        if (not item or (item.lease_until and item.lease_until > now)
                or (item.checked_at and item.checked_at > now - LOOKUP_COOLDOWN)):
            return
        claim = now + LEASE
        item.lease_until = claim
        item.save(update_fields=['lease_until'])

    try:
        result = Kavenegar().status(local_id=item.local_id, message_id=item.provider_reference)
    except (ProviderDisabled, ProviderRejected, ProviderUnknown):
        AdminSMSDelivery.objects.filter(pk=delivery_id, lease_until=claim).update(
            lease_until=None, checked_at=timezone.now(),
            status='unknown' if item.status == 'submitting' else item.status)
        return
    with transaction.atomic():
        item = AdminSMSDelivery.objects.select_for_update().filter(pk=delivery_id, lease_until=claim).first()
        if item:
            apply_result(item, result)


def reconcile_due():
    now = timezone.now()
    AdminSMSDelivery.objects.filter(status='submitting', submission_claimed_at__lte=now - LOOKUP_LIFETIME
        ).update(status='unknown', lease_until=None, last_error_code='submission_uncertain')
    if live_sms_available():
        active = AdminSMSDelivery.objects.filter(campaign__mode='live', status__in=LOOKUP_STATUSES,
            submission_claimed_at__gt=now - LOOKUP_LIFETIME)
        for delivery_id in due_reconciliation_ids(active, now=now, cooldown=LOOKUP_COOLDOWN):
            reconcile(delivery_id)

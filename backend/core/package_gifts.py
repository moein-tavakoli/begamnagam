"""Purchased message units held for a verified recipient until acceptance."""
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from .limits import policy
from .models import Account, CreditEntry, MessagePackage, PackageGift
from .moderation import ModerationRejected, moderate
from .privacy import decrypt, digest, normalize_phone
from .services import APIError, api, limited
from .views import body


@dataclass(frozen=True)
class Recipient:
    phone: str
    name: str
    allow_reply: bool

    @property
    def phone_hash(self):
        return digest(self.phone)


def available():
    from .package_gift_delivery import enabled
    value = policy()
    return value.package_gifts_enabled and value.prepared_gifts_only and value.prepared_gift_limit == 1 and enabled()


def catalog():
    from .packages import package_data
    return [package_data(package) for package in MessagePackage.objects.filter(active=True, price_experiment_only=False)]


@sensitive_variables('target', 'phone', 'name')
def parse_recipient(data):
    target = data.pop('recipient_phone', None)
    name = data.pop('sender_name', '')
    allow_reply = data.pop('allow_reply', False)
    phone = normalize_phone(target)
    if not isinstance(name, str) or type(allow_reply) is not bool:
        raise APIError('invalid_input', 'نام نمایشی یا گزینهٔ پاسخ معتبر نیست.', 422)
    name = ' '.join(name.split())
    if len(name) > 40 or any(not (char.isalpha() or char in ' ‌-') for char in name):
        raise APIError('invalid_input', 'نام نمایشی را با حروف وارد کن.', 422)
    if name:
        try:
            moderate(name)
        except ModerationRejected:
            raise APIError('invalid_input', 'نام نمایشی برای پیامک قابل استفاده نیست.', 422) from None
    return Recipient(phone, name, allow_reply)


def matches(purchase, target):
    gift = getattr(purchase, 'gift', None)
    if target is None:
        return gift is None
    return bool(gift and gift.recipient_hash == target.phone_hash and gift.sender_name == target.name
                and gift.allow_reply == target.allow_reply)


def check_checkout(account, target):
    if target.phone_hash == account.phone_hash:
        raise APIError('self_recipient', 'برای خرید برای خودت، از بسته‌های عادی استفاده کن.', 422)
    if not available():
        raise APIError('package_gifts_disabled', 'خرید هدیه فعلاً در دسترس نیست.', 409)


def attach(purchase, account, target):
    return PackageGift.objects.create(purchase=purchase, recipient_hash=target.phone_hash,
        recipient_phone=target.phone, sender_name=target.name, allow_reply=target.allow_reply,
        sender_hash=account.phone_hash)


def fund(gift):
    from .package_gift_delivery import publish
    gift.notice_status = 'delivered_demo' if settings.DEMO_MODE else 'pending'
    fields = ['notice_status']
    if settings.DEMO_MODE:
        gift.recipient_phone = ''
        fields.append('recipient_phone')
    gift.save(update_fields=fields)
    if not settings.DEMO_MODE:
        transaction.on_commit(lambda: publish(gift.pk), robust=True)


def gift_data(gift, *, received=False):
    status = 'ready' if gift.purchase.credited_at else 'unpaid'
    if received and gift.accepted_at:
        status = 'accepted'
    data = {'id': str(gift.pk), 'name': gift.purchase.package_name, 'message_count': gift.purchase.message_count,
            'status': status, 'created_at': gift.purchase.created_at.isoformat()}
    if received:
        data['sender_name'] = gift.sender_name
        data['reply_url'] = f'/send#{gift.pk.hex}' if gift.accepted_at and gift.allow_reply else None
    else:
        data['purchase_id'] = str(gift.purchase_id)
    return data


def visible_gifts():
    gifts = PackageGift.objects.select_related('purchase')
    return gifts.exclude(purchase__environment='live') if settings.DEMO_MODE else gifts.filter(purchase__environment='live')


def incoming(user):
    return visible_gifts().filter(recipient_hash=user.account.phone_hash, purchase__credited_at__isnull=False)


@api(['GET', 'POST'], authenticated=True)
def gifts(request):
    from .packages import begin_purchase, checkout_enabled
    if request.method == 'GET':
        outgoing = visible_gifts().filter(purchase__owner=request.user).order_by('-purchase__created_at')[:30]
        received = incoming(request.user).order_by(F('accepted_at').asc(nulls_first=True), '-purchase__created_at')[:30]
        return {'packages': catalog() if available() and checkout_enabled() else [],
                'received': [gift_data(g, received=True) for g in received],
                'sent': [gift_data(g) for g in outgoing]}

    data = body(request)
    target = parse_recipient(data)
    key = request.headers.get('Idempotency-Key', '')
    if data.get('payment_method') == 'card':
        from .manual_payments import begin_purchase as begin_card
        from .packages import purchase_data
        receipt = purchase_data(begin_card(request.user, data, key, gift_target=target))
    else:
        receipt = begin_purchase(request.user, data, key, gift_target=target)
    gift = PackageGift.objects.select_related('purchase').get(purchase_id=receipt['id'], purchase__owner=request.user)
    return {**gift_data(gift), 'payment': receipt}


@api(['POST'], authenticated=True)
@transaction.atomic
def accept(request, gift_id):
    from .packages import balance_field
    if body(request):
        raise APIError('invalid_input', 'فقط پذیرش همین هدیه را تأیید کن.', 422)
    limited('accept-package-gift', str(request.user.pk), 20, 600)
    gift = incoming(request.user).select_for_update(of=('self',)).filter(pk=gift_id).first()
    if not gift:
        raise APIError('not_found', 'هدیه پیدا نشد.', 404)
    account = Account.objects.select_for_update().get(user=request.user)
    if account.phone_hash != gift.recipient_hash or account.suspended or account.deletion_requested_at:
        raise APIError('account_unavailable', 'پذیرش هدیه برای این حساب در دسترس نیست.', 403)
    if not gift.accepted_at:
        field = balance_field(gift.purchase.environment)
        if getattr(account, field) + gift.purchase.message_count > 2147483647:
            raise APIError('credit_capacity', 'ماندهٔ اعتبار نیازمند بررسی است.', 409)
        CreditEntry.objects.create(account=account, purchase=gift.purchase, kind='purchase',
                                   units=gift.purchase.message_count, environment=gift.purchase.environment)
        Account.objects.filter(pk=account.pk).update(**{field: F(field)+gift.purchase.message_count})
        gift.accepted_at = timezone.now()
        gift.save(update_fields=['accepted_at'])
    return gift_data(gift, received=True)


@sensitive_variables('number')
def reply_destination(user, token_id, *, lock=False):
    rows = incoming(user).select_related('purchase__owner__account').filter(
        pk=token_id, accepted_at__isnull=False, allow_reply=True, purchase__owner__is_active=True,
        purchase__owner__account__suspended=False, purchase__owner__account__deletion_requested_at__isnull=True)
    if lock:
        rows = rows.select_for_update(of=('self',))
    gift = rows.first()
    if not gift or gift.purchase.owner.account.phone_hash != gift.sender_hash:
        return None
    from cryptography.fernet import InvalidToken
    try:
        number = normalize_phone(decrypt(gift.purchase.owner.account.phone_cipher))
    except (InvalidToken, ValueError):
        return None
    return number if digest(number) == gift.sender_hash and gift.sender_hash != user.account.phone_hash else None

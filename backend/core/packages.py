"""Configurable credit bundles; no client-supplied monetary or credit amounts."""
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from .limit_services import validate_reason
from .models import Account, CreditEntry, CreditPurchase, MessagePackage, OperatorAudit, PaymentAttempt, FinancialEvent
from .payment_gateways import (GATEWAY_PROVIDERS, VERIFY_LEASE, checkout_gateway, record_verify_error,
                               request_gateway, verify_gateway)
from .providers import ProviderDisabled, ProviderRejected, ProviderUnknown
from . import purchase_resume
from .services import APIError, limited

PACKAGE_FIELDS = ('name', 'message_count', 'price_toman', 'active', 'sort_order')


def package_data(package):
    return {'id': package.pk, **{key: getattr(package, key) for key in PACKAGE_FIELDS},
            'gift_only': package.gift_only, 'revision': package.revision}


def balance_field(environment=None):
    return 'demo_sends_remaining' if (environment != 'live' if environment else settings.DEMO_MODE) else 'purchased_sends_remaining'


def credit_environment():
    return 'demo' if settings.DEMO_MODE else 'live'


def checkout_enabled(available=None):
    from .payment_options import options
    if available is None:
        available = options()
    return (settings.DEMO_MODE and settings.PAYMENT_BACKEND == 'demo') or available['wallet_enabled'] or available['gateway_enabled'] or available.get('card_enabled', False)


@transaction.atomic
def save_package(actor, data, package_id=None):
    if not actor.is_active or not actor.is_staff or not actor.has_perm('core.manage_message_packages'):
        raise APIError('forbidden', 'مجوز مدیریت بسته‌ها را ندارید.', 403)
    if not isinstance(data, dict) or set(data) - {'values', 'revision', 'reason'}:
        raise APIError('invalid_input', 'اطلاعات بسته معتبر نیست.', 422)
    reason = validate_reason(data.get('reason'))
    values, revision = data.get('values'), data.get('revision')
    if not isinstance(values, dict) or set(values) - {'gift_only'} != set(PACKAGE_FIELDS) or type(revision) is not int:
        raise APIError('invalid_input', 'همهٔ مشخصات بسته و نسخهٔ فعلی را وارد کن.', 422)
    for key, value in values.items():
        expected = str if key == 'name' else bool if key in {'active', 'gift_only'} else int
        if type(value) is not expected:
            raise APIError('invalid_input', 'نوع مقادیر بسته معتبر نیست.', 422)
    if package_id is None:
        package, before = MessagePackage(), {}
    else:
        package = MessagePackage.objects.select_for_update().filter(pk=package_id, price_experiment_only=False).first()
        if not package:
            raise APIError('not_found', 'بسته پیدا نشد.', 404)
        before = package_data(package)
    if package.revision != revision:
        raise APIError('settings_changed', 'مشخصات بسته تغییر کرده؛ تازه‌سازی کن.', 409)
    for key, value in values.items():
        setattr(package, key, value.strip() if key == 'name' else value)
    try:
        package.full_clean()
    except ValidationError:
        raise APIError('invalid_package', 'نام، تعداد و قیمت مثبت و معتبر برای بسته وارد کن.', 422) from None
    package.revision += 1
    package.save()
    OperatorAudit.objects.create(actor=actor, action='update_message_package', object_id=str(package.pk),
        reason=reason, before=before, after=package_data(package))
    return package


def purchase_data(purchase, *, session_key=None):
    attempt = PaymentAttempt.objects.filter(purchase=purchase).defer('zibal_merchant').first()
    returned = attempt and attempt.return_to_wallet and attempt.refunds.filter(status='refunded').exists()
    result = {'id': str(purchase.pk), 'package_id': purchase.package_id, 'name': purchase.package_name,
        'message_count': purchase.message_count, 'amount_toman': purchase.amount_toman,
        'environment': purchase.environment, 'payment_method': purchase.payment_method,
        'status': 'credited' if purchase.credited_at else 'wallet_returned' if returned else attempt.status if attempt else 'created',
        'created_at': purchase.created_at.isoformat(),
        'credited_at': purchase.credited_at.isoformat() if purchase.credited_at else None,
        'payment_reference': attempt.provider_reference if attempt and attempt.status == 'verified' else None,
        'redirect_url': attempt.redirect_url if attempt and attempt.status == 'pending' else None}
    from .package_gifts import gift_data
    gift = getattr(purchase, 'gift', None)
    if gift:
        result['gift'] = gift_data(gift)
    from .manual_payments import channels
    result['receipt_channels'] = channels()
    if purchase.payment_method == 'card':
        from .models import ManualPayment
        manual = ManualPayment.objects.filter(purchase=purchase).first()
        if manual:
            result['status'] = 'credited' if purchase.credited_at else manual.status
            result['manual_payment_id'] = str(manual.pk)
            result['card'] = {'number':manual.card_number, 'holder':manual.card_holder, 'bank_name':manual.bank_name}
            result['receipt_channels'] = channels(manual)
            result['receipt_submitted_at'] = manual.receipt_submitted_at.isoformat() if manual.receipt_submitted_at else None
            if manual.status == 'rejected':result['review_note'] = manual.review_note
        else:
            result['status'] = 'unknown'
    if session_key:
        result.update(purchase_resume.purchase_fields(purchase, session_key))
    return result


def begin_purchase(user, data, key, *, session_key=None, gift_target=None):
    from . import package_gifts

    allowed = {'package_id', 'package_revision', 'payment_method', 'wallet_consent', 'wallet_terms_version'}
    if session_key:
        allowed.add('resume_preview_id')
    if not isinstance(data, dict) or set(data) - allowed or type(data.get('package_id')) is not int or type(data.get('package_revision')) is not int:
        raise APIError('invalid_input', 'شناسه و نسخهٔ بسته را انتخاب کن؛ مبلغ و تعداد از سرور خوانده می‌شود.', 422)
    method = data.get('payment_method', 'gateway')
    if not isinstance(method, str) or method not in {'wallet', 'gateway'}:
        raise APIError('invalid_input', 'روش پرداخت معتبر نیست.', 422)
    try:
        key = uuid.UUID(str(key))
    except (TypeError, ValueError, AttributeError):
        raise APIError('invalid_input', 'کلید یکتای خرید معتبر نیست.', 422) from None
    preview_id, reference_digest = purchase_resume.resume_reference(data, key)
    from .safety import ensure_open
    ensure_open()
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        account = Account.objects.get(user=user)
        if account.suspended or account.deletion_requested_at:
            raise APIError('account_unavailable', 'خرید با این حساب فعلاً مجاز نیست.', 403)
        previous = CreditPurchase.objects.filter(owner=user, idempotency_key=key).first()
        if previous:
            if (previous.package_id != data['package_id'] or previous.payment_method != method
                    or previous.resume_reference_digest != reference_digest or not package_gifts.matches(previous, gift_target)
                    or (previous.environment == 'live') != (not settings.DEMO_MODE)):
                raise APIError('idempotency_conflict', 'کلید خرید برای بستهٔ دیگری ثبت شده.', 409)
            return purchase_data(previous, session_key=session_key)
        if preview_id:
            existing = purchase_resume.checkout_for_preview(user, session_key, preview_id, data['package_id'], method)
            if existing:
                return purchase_data(existing, session_key=session_key)
        if not checkout_enabled():
            raise APIError('payment_disabled', 'خرید بسته فعلاً فعال نیست.', 409)
        if gift_target:
            package_gifts.check_checkout(account, gift_target)
        from .payment_options import options, WALLET_TERMS_VERSION
        available = options()
        demo = settings.DEMO_MODE and settings.PAYMENT_BACKEND == 'demo' and method == 'gateway'
        if not demo and not available[method + '_enabled']:
            raise APIError('payment_disabled', 'این روش پرداخت فعلاً فعال نیست.', 409)
        accepted = data.get('wallet_consent') is True and data.get('wallet_terms_version') == WALLET_TERMS_VERSION
        if not demo and not accepted:
            raise APIError('wallet_consent_required', 'شرایط اعتبار غیرقابل برداشت را تأیید کن.', 422)
        limited('credit-purchases', str(user.pk), 5, 60)
        # A lost HTTP response must not cause a second automatic checkout.
        from .wallet import has_open_checkout
        if has_open_checkout(user):
            raise APIError('payment_reconciliation', 'یک پرداخت باز داری؛ وضعیتش را در صفحهٔ خرید بسته بررسی کن.', 409)
        from .conversion_experiments import checkout_package
        package = checkout_package(data['package_id'], account, for_gift=bool(gift_target))
        if not package or package.revision != data['package_revision']:
            raise APIError('package_changed', 'این بسته تغییر کرده یا غیرفعال شده؛ بسته‌ها را تازه‌سازی کن.', 409)
        environment = credit_environment() if method == 'wallet' else 'demo' if demo else settings.PROVIDER_ENVIRONMENT
        # Sandbox money can never fund real SMS.
        if not settings.DEMO_MODE and environment != 'live':
            raise APIError('payment_disabled', 'درگاه محیط واقعی آماده نیست.', 409)
        purchase = CreditPurchase.objects.create(owner=user, package=package, idempotency_key=key,
            resume_preview_id=preview_id, resume_reference_digest=reference_digest,
            from_measured_text_trial=purchase_resume.is_measured_trial(user, preview_id, environment),
            payment_method=method, wallet_refund_consent=accepted, wallet_terms_version=WALLET_TERMS_VERSION if accepted else '',
            package_name=package.name, message_count=package.message_count, amount_toman=package.price_toman, environment=environment)
        gift = package_gifts.attach(purchase, account, gift_target) if gift_target else None
        if method == 'wallet':
            from .wallet import movement
            account = Account.objects.select_for_update().get(pk=account.pk)
            field = balance_field(environment)
            if not gift and getattr(account, field) + purchase.message_count > 2147483647:
                raise APIError('credit_capacity', 'ماندهٔ اعتبار نیازمند بررسی است.', 409)
            movement(account, 'package_debit', purchase.amount_toman, environment, purchase=purchase)
            apply_units(purchase, account, gift)
            purchase.credited_at = timezone.now()
            purchase.save(update_fields=['credited_at'])
            return purchase_data(purchase, session_key=session_key)
        gateway, description = ({'provider': 'demo'}, None) if demo else checkout_gateway(purchase.amount_toman)
        attempt = PaymentAttempt.objects.create(purchase=purchase, amount_toman=purchase.amount_toman,
            return_to_wallet=accepted, environment=environment, status='created' if demo else 'unknown', **gateway)
        if demo:
            _apply_verified(purchase, attempt, 'demo-package-' + str(purchase.pk))
            return purchase_data(purchase, session_key=session_key)
    try:
        result = request_gateway(attempt, description)
    except ProviderRejected:
        PaymentAttempt.objects.filter(pk=attempt.pk).update(status='failed', checked_at=timezone.now(), zibal_merchant='')
        return purchase_data(purchase, session_key=session_key)
    except (ProviderUnknown, ProviderDisabled):
        # Retain the uncertain attempt; do not retry the request or grant credits.
        return purchase_data(purchase, session_key=session_key)
    with transaction.atomic():
        attempt = PaymentAttempt.objects.select_for_update().get(pk=attempt.pk)
        attempt.authority, attempt.redirect_url, attempt.status = result.authority, result.redirect_url, 'pending'
        attempt.save(update_fields=['authority', 'redirect_url', 'status', 'updated_at'])
    return purchase_data(purchase, session_key=session_key)


def _apply_verified(purchase, attempt, reference, *, require_credit=False):
    """Caller locks purchase and attempt; grant, receipt and units commit together."""
    if purchase.credited_at or (attempt.return_to_wallet and attempt.refunds.filter(status='refunded').exists()):
        return
    if (attempt.purchase_id != purchase.pk or attempt.amount_toman != purchase.amount_toman
            or attempt.environment != purchase.environment):
        raise APIError('payment_mismatch', 'پرداخت نیاز به تطبیق دارد.', 409)
    account = Account.objects.select_for_update().get(user_id=purchase.owner_id)
    field = balance_field(purchase.environment)
    gift = getattr(purchase, 'gift', None)
    unavailable = account.suspended or account.deletion_requested_at or (not gift and getattr(account, field) + purchase.message_count > 2147483647)
    if unavailable and (require_credit or not attempt.return_to_wallet):
        raise APIError('credit_limit', 'موجودی حساب نیاز به بررسی دارد.', 409)
    attempt.status, attempt.provider_reference = 'verified', reference
    attempt.checked_at, attempt.lease_until = timezone.now(), None
    attempt.zibal_merchant = ''
    attempt.save(update_fields=['status', 'provider_reference', 'checked_at', 'lease_until', 'zibal_merchant', 'updated_at'])
    FinancialEvent.objects.get_or_create(payment=attempt, kind='payment', defaults={'amount_toman': attempt.amount_toman})
    if unavailable:
        from .provider_services import request_refund
        request_refund(attempt, 'package_unavailable')
        return
    apply_units(purchase, account, gift)
    purchase.credited_at = timezone.now()
    purchase.save(update_fields=['credited_at'])


def apply_units(purchase, account, gift):
    if gift:
        from .package_gifts import fund
        fund(gift)
        return
    field = balance_field(purchase.environment)
    CreditEntry.objects.create(account=account, purchase=purchase, kind='purchase', units=purchase.message_count, environment=purchase.environment)
    Account.objects.filter(pk=account.pk).update(**{field: F(field) + purchase.message_count})


def verify_purchase(attempt_id):
    meta = PaymentAttempt.objects.filter(pk=attempt_id, provider__in=GATEWAY_PROVIDERS, purchase__isnull=False).values('purchase_id').first()
    if not meta:
        return
    with transaction.atomic():
        purchase = CreditPurchase.objects.select_for_update().get(pk=meta['purchase_id'])
        attempt = PaymentAttempt.objects.defer('zibal_merchant').select_for_update().get(pk=attempt_id)
        if (attempt.environment != settings.PROVIDER_ENVIRONMENT or purchase.credited_at
                or (attempt.return_to_wallet and attempt.refunds.filter(status='refunded').exists())
                or (attempt.provider == 'zibal' and attempt.status not in {'pending', 'unknown'})
                or not attempt.authority or (attempt.lease_until and attempt.lease_until > timezone.now())):
            return
        claimed_lease = timezone.now() + VERIFY_LEASE
        attempt.lease_until = claimed_lease
        attempt.save(update_fields=['lease_until'])
    try:
        result = verify_gateway(attempt)
    except (ProviderUnknown, ProviderDisabled, ProviderRejected) as exc:
        record_verify_error(attempt, exc)
        return
    try:
        with transaction.atomic():
            purchase = CreditPurchase.objects.select_for_update().get(pk=meta['purchase_id'])
            attempt = PaymentAttempt.objects.defer('zibal_merchant').select_for_update().get(pk=attempt_id)
            if attempt.lease_until != claimed_lease:
                return
            _apply_verified(purchase, attempt, result.reference)
    except IntegrityError:
        # A receipt already assigned to another purchase cannot mint more units.
        PaymentAttempt.objects.filter(pk=attempt_id, lease_until=claimed_lease).exclude(status='verified').update(
            status='unknown', checked_at=timezone.now(), lease_until=None)


def credit_required():
    return APIError('credit_required', 'اعتبار کافی برای ارسال پیام نداری.', 409)


def reserve_credit(user, order):
    """Called in the order transaction. Conditional UPDATE prevents overspending."""
    field, environment = balance_field(), credit_environment()
    account = Account.objects.get(user=user)
    if not Account.objects.filter(pk=account.pk, **{field + '__gt': 0}).update(**{field: F(field)-1}):
        raise credit_required()
    CreditEntry.objects.create(account=account, order=order, kind='reserve', units=-1, environment=environment)


def release_credit(order):
    """Caller holds order lock. Uncertain/accepted sends never call this path."""
    if not order.uses_purchased_credit or order.purchased_credit_released_at:
        return
    environment = 'demo' if order.payment_mode == 'credit_demo' else 'live'
    field = balance_field(environment)
    account = Account.objects.get(user_id=order.owner_id)
    CreditEntry.objects.create(account=account, order=order, kind='release', units=1, environment=environment)
    Account.objects.filter(pk=account.pk).update(**{field: F(field)+1})
    order.purchased_credit_released_at = timezone.now()
    order.save(update_fields=['purchased_credit_released_at'])

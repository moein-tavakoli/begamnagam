"""Staff reconciliation of an existing gateway payment."""
import re
import uuid

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from .input_digits import ascii_digits
from .limit_services import validate_reason
from .models import CreditPurchase, OperatorAudit, PaymentAttempt, WalletTopup
from .payment_gateways import GATEWAY_PROVIDERS, verify_gateway
from .provider_services import verify_payment
from .providers import ProviderDisabled, ProviderRejected, ProviderUnknown
from .services import APIError


OPEN_STATUSES = ('pending', 'unknown')
PROOF_FIELDS = ('provider', 'environment', 'amount_toman', 'authority', 'request_key', 'purchase_id', 'wallet_topup_id')


def review_environment():
    expected = 'sandbox' if settings.DEMO_MODE else 'live'
    return expected if settings.PROVIDER_ENVIRONMENT == expected else None


def review_fields(row):
    if (row['provider'] not in GATEWAY_PROVIDERS or row['status'] not in OPEN_STATUSES
            or row['environment'] != review_environment()):
        return None
    return {'provider': row['provider'], 'amount_toman': row['amount_toman'], 'authority': row['authority'],
            'can_recheck': bool(row['authority']),
            'can_approve': bool(row['authority'] and (row['purchase_id'] or row['wallet_topup_id']))}


def result(attempt):
    return {'status': attempt.status, 'checked_at': attempt.checked_at,
            'payment_reference': attempt.provider_reference if attempt.status == 'verified' else None,
            'checking': bool(attempt.lease_until and attempt.lease_until > timezone.now())}


def require_open(attempt):
    if attempt.status not in OPEN_STATUSES:
        raise APIError('payment_already_resolved', 'وضعیت پرداخت تغییر کرده است. فهرست را تازه کنید.', 409)


def payment_conflict():
    return APIError('payment_proof_mismatch', 'مبلغ، مرجع بانکی یا مشخصات پرداخت با سند تأییدشده تطبیق ندارد.', 409)


def approve_payment(actor, snapshot, data):
    amount, reference = data.get('amount_toman'), data.get('bank_reference')
    reason = validate_reason(data.get('reason'))
    if type(amount) is not int or not isinstance(reference, str) or not re.fullmatch(r'[0-9]{1,30}', ascii_digits(reference.strip())):
        raise APIError('invalid_payment_proof', 'مبلغ به تومان و شمارهٔ مرجع عددی درگاه را وارد کنید.', 422)
    reference = ascii_digits(reference.strip())
    if snapshot.provider == 'zibal':
        reference = reference.lstrip('0')
    if amount != snapshot.amount_toman or not reference:
        raise payment_conflict()
    if snapshot.status == 'verified' and snapshot.provider_reference == reference:
        return result(snapshot)
    require_open(snapshot)
    if not snapshot.authority or not (snapshot.purchase_id or snapshot.wallet_topup_id):
        raise APIError('payment_unavailable', 'تأیید مستند برای این ردیف در دسترس نیست.', 409)

    try:
        verified = verify_gateway(snapshot, prefer_inquiry=True)
    except (ProviderUnknown, ProviderRejected, ProviderDisabled):
        raise APIError('payment_unconfirmed', 'درگاه هنوز این پرداخت را تأیید نکرده یا پاسخ قابل تطبیق در دسترس نیست.', 409) from None
    if verified.reference != reference:
        raise payment_conflict()

    from .packages import _apply_verified
    from .wallet import apply_verified_topup
    model, target_id, apply = ((CreditPurchase, snapshot.purchase_id, _apply_verified) if snapshot.purchase_id
                               else (WalletTopup, snapshot.wallet_topup_id, apply_verified_topup))
    try:
        with transaction.atomic():
            target = model.objects.select_for_update().get(pk=target_id)
            attempt = PaymentAttempt.objects.defer('zibal_merchant').select_for_update().get(pk=snapshot.pk)
            if any(getattr(attempt, field) != getattr(snapshot, field) for field in PROOF_FIELDS):
                raise payment_conflict()
            if attempt.status == 'verified' and attempt.provider_reference == reference:
                return result(attempt)
            require_open(attempt)
            previous = attempt.status
            apply(target, attempt, verified.reference)
            if attempt.status != 'verified':
                raise payment_conflict()
            OperatorAudit.objects.create(actor=actor, action='approve_gateway_payment', object_id=attempt.pk,
                reason=reason, before={'status': previous}, after={'status': attempt.status,
                    'provider': attempt.provider, 'amount_toman': amount})
            return result(attempt)
    except IntegrityError:
        raise APIError('payment_receipt_conflict', 'ثبت مالی انجام نشد. وضعیت تراکنش و مرجع بانکی را دوباره بررسی کنید.', 409) from None


def review_payment(actor, data):
    operation = data.get('operation')
    required = {'payment_id', 'operation'}
    if operation == 'review':
        required.add('reason')
    elif operation == 'approve':
        required.update(('reason', 'amount_toman', 'bank_reference'))
    if operation not in ('review', 'approve', 'recheck') or set(data) != required:
        raise APIError('invalid_input', 'اطلاعات بررسی پرداخت معتبر نیست.', 422)
    try:
        payment_id = uuid.UUID(data['payment_id'])
    except (TypeError, ValueError, AttributeError):
        raise APIError('invalid_input', 'شناسهٔ پرداخت معتبر نیست.', 422) from None
    attempt = PaymentAttempt.objects.defer('zibal_merchant').filter(pk=payment_id, provider__in=GATEWAY_PROVIDERS,
        environment=review_environment()).first()
    if not attempt:
        raise APIError('not_found', 'پرداخت پیدا نشد.', 404)
    if operation == 'approve':
        return approve_payment(actor, attempt, data)

    if operation == 'review':
        reason = validate_reason(data.get('reason'))
        with transaction.atomic():
            attempt = PaymentAttempt.objects.defer('zibal_merchant').select_for_update().get(pk=attempt.pk)
            require_open(attempt)
            OperatorAudit.objects.create(actor=actor, action='review_gateway_payment', object_id=attempt.pk,
                reason=reason, before={'status': attempt.status}, after={'status': attempt.status})
        return result(attempt)

    if attempt.status not in OPEN_STATUSES:
        return result(attempt)
    if not attempt.authority:
        raise APIError('payment_unavailable', 'هنوز شناسهٔ درگاه برای این پرداخت ثبت نشده است.', 409)
    previous = attempt.status
    verify_payment(attempt.pk)
    attempt.refresh_from_db(fields=('status', 'checked_at', 'lease_until', 'provider_reference'))
    response = result(attempt)
    OperatorAudit.objects.create(actor=actor, action='recheck_gateway_payment', object_id=attempt.pk,
        reason='درخواست بررسی دوبارهٔ همین تراکنش در درگاه', before={'status': previous},
        after={'status': attempt.status, 'checking': response['checking']})
    return response

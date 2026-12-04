"""Route new checkouts by server profile and verification by persisted provider."""
from datetime import timedelta

from cryptography.fernet import InvalidToken
from django.conf import settings
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from .models import PaymentAttempt
from .providers import ProviderDisabled, Zarinpal
from .providers.zibal import MAX_TOMAN, MIN_TOMAN, Zibal, valid_merchant
from .services import APIError

GATEWAY_PROVIDERS = ('zarinpal', 'zibal')
VERIFY_LEASE = timedelta(seconds=45)


@sensitive_variables('merchant')
def checkout_gateway(amount):
    if settings.PAYMENT_BACKEND != 'zibal':
        return {'provider': 'zarinpal'}, None
    if not MIN_TOMAN <= amount <= MAX_TOMAN:
        raise APIError('invalid_amount', 'مبلغ پرداخت زیبال باید بین ۱۰۰ تومان و ۴۰۰ میلیون تومان باشد.', 422)
    from .zibal_settings import read_merchant, saved_settings
    config = saved_settings()
    merchant = read_merchant(config)
    if not valid_merchant(merchant):
        raise APIError('payment_disabled', 'درگاه پرداخت فعلاً فعال نیست.', 409)
    return {'provider': 'zibal', 'zibal_merchant': merchant}, config.description


def request_gateway(attempt, description):
    callback = settings.APP_BASE_URL + '/api/v1/payments/return/' + attempt.provider
    if attempt.provider == 'zibal':
        return Zibal(attempt.zibal_merchant).request(amount_toman=attempt.amount_toman,
            callback_url=callback, order_id=str(attempt.request_key), description=description)
    return Zarinpal().request(amount_toman=attempt.amount_toman, callback_url=callback)


def verify_gateway(attempt, *, prefer_inquiry=False):
    if attempt.provider == 'zibal':
        try:
            gateway = Zibal(attempt.zibal_merchant)
        except InvalidToken:
            raise ProviderDisabled('zibal_merchant_unreadable') from None
        verify = gateway.inquire_verified if prefer_inquiry else gateway.verify
        return verify(authority=attempt.authority, amount_toman=attempt.amount_toman, order_id=str(attempt.request_key))
    return Zarinpal().verify(authority=attempt.authority, amount_toman=attempt.amount_toman)


def record_verify_error(attempt, error):
    status = {'zibal_unpaid': 'failed', 'zibal_waiting': 'pending'}.get(str(error), 'unknown')
    updates = {'status': status, 'checked_at': timezone.now(), 'lease_until': None}
    if status == 'failed':
        updates['zibal_merchant'] = ''
    PaymentAttempt.objects.filter(pk=attempt.pk, lease_until=attempt.lease_until).update(**updates)

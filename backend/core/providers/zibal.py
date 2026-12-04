"""Standard Zibal IPG protocol (request, verify and inquiry)."""
import re

from django.views.decorators.debug import sensitive_variables

from .http import ProviderDisabled, ProviderRejected, ProviderUnknown, post
from .zarinpal import PaymentRequest, VerifiedPayment, rial

BASE = 'https://gateway.zibal.ir'
HOSTS = {'gateway.zibal.ir'}
MIN_TOMAN, MAX_TOMAN = 100, 400_000_000
REQUEST_REJECTIONS = {*range(102, 119), 140, 141}
UNPAID_TERMINAL_STATUSES = {3, 15, 18}
RETRYABLE_STATUSES = {-1, *range(4, 13)}


def valid_merchant(value):
    return isinstance(value, str) and value.lower() != 'zibal' and bool(re.fullmatch(r'[A-Za-z0-9._-]{1,256}', value))


def valid_track(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[1-9][0-9]{0,18}', value)) and int(value) < 2**63


class Zibal:
    @sensitive_variables('merchant')
    def __init__(self, merchant):
        if not valid_merchant(merchant):
            raise ProviderDisabled('zibal_merchant_missing')
        self._merchant = merchant

    @sensitive_variables('self')
    def _call(self, method, data):
        return post(BASE, '/v1/' + method, {'merchant': self._merchant, **data}, HOSTS)

    def request(self, *, amount_toman, callback_url, order_id, description):
        if not MIN_TOMAN <= amount_toman <= MAX_TOMAN:
            raise ProviderRejected('zibal_amount_out_of_range')
        data = self._call('request', {
            'amount': rial(amount_toman), 'callbackUrl': callback_url,
            'description': description, 'orderId': order_id,
        })
        result, track = data.get('result'), data.get('trackId')
        if type(result) is int and result in REQUEST_REJECTIONS:
            raise ProviderRejected(f'zibal_request_{result}')
        if result != 100 or type(result) is not int or type(track) is not int or not valid_track(str(track)):
            raise ProviderUnknown('zibal_request_uncertain')
        return PaymentRequest(str(track), f'{BASE}/start/{track}')

    def verify(self, *, authority, amount_toman, order_id):
        if not valid_track(authority):
            raise ProviderUnknown('zibal_invalid_track')
        payload = {'trackId': int(authority)}
        data = self._call('verify', payload)
        # Reconstruct a lost verification result from a separate authenticated lookup.
        result = data.get('result')
        if type(result) is int and result in {201, 202}:
            data = self._call('inquiry', payload)
        return self._verified_payment(data, amount_toman, order_id)

    def inquire_verified(self, *, authority, amount_toman, order_id):
        if not valid_track(authority):
            raise ProviderUnknown('zibal_invalid_track')
        return self._verified_payment(self._call('inquiry', {'trackId': int(authority)}), amount_toman, order_id)

    def _verified_payment(self, data, amount_toman, order_id):
        amount, status, reference = data.get('amount'), data.get('status'), data.get('refNumber')
        if (type(data.get('result')) is not int or data['result'] != 100 or type(status) is not int
                or type(amount) is not int or amount != rial(amount_toman) or data.get('orderId') != order_id):
            raise ProviderUnknown('zibal_unbound_verification')
        if status in RETRYABLE_STATUSES:
            raise ProviderRejected('zibal_waiting')
        if status in UNPAID_TERMINAL_STATUSES:
            raise ProviderRejected('zibal_unpaid')
        # Live inquiry can return the numeric bank reference as a JSON string.
        if isinstance(reference, str) and re.fullmatch(r'[0-9]{1,19}', reference):
            reference = int(reference)
        if status != 1 or type(reference) is not int or not 0 < reference < 2**63:
            raise ProviderUnknown('zibal_unverified')
        return VerifiedPayment(str(reference))

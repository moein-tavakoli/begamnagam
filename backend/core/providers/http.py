import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from django.conf import settings
from django.views.decorators.debug import sensitive_variables
from config.origins import local_otp_origin_allowed


class ProviderDisabled(RuntimeError):
    pass


class ProviderUnknown(RuntimeError):
    """A request may have been accepted. Never blindly repeat a mutation."""
    pass


class ProviderRejected(RuntimeError):
    """A documented, definite provider rejection; no raw response is exposed."""
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def endpoint(base, path, allowed_hosts, *, otp=False):
    parsed = urllib.parse.urlparse(base)
    mode = settings.PROVIDER_NETWORK_MODE
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ProviderDisabled('unsafe_endpoint')
    if otp and settings.LOCAL_REAL_OTP_ENABLED:
        if (not settings.DEMO_MODE or mode != 'disabled' or settings.LIVE_PROVIDERS_ENABLED
                or settings.OTP_BACKEND != 'kavenegar' or settings.SMS_BACKEND != 'console'
                or settings.PAYMENT_BACKEND != 'demo'
                or not local_otp_origin_allowed(settings.APP_BASE_URL, settings.INTERNAL_DEMO_HOST,
                    settings.PUBLIC_DEMO_HOST if settings.TRUST_DOMAIN_PROXY else "")
                or base != 'https://api.kavenegar.com'
                or not re.fullmatch(r'/v1/[A-Za-z0-9_-]{1,256}/(?:sms/send|verify/lookup)\.json', path)):
            raise ProviderDisabled('local_real_otp_scope_violation')
        return base + path
    if mode == 'local':
        if not settings.DEMO_MODE or parsed.scheme != 'http' or parsed.hostname not in {'127.0.0.1', 'localhost', '::1'}:
            raise ProviderDisabled('local_contract_only')
    elif mode == 'external':
        if settings.DEMO_MODE or not settings.LIVE_PROVIDERS_ENABLED or parsed.scheme != 'https' or parsed.hostname not in allowed_hosts or parsed.port not in {None, 443}:
            raise ProviderDisabled('external_not_activated')
        if parsed.hostname.endswith('.zarinpal.com') and not (
                settings.PAYMENT_BACKEND == 'zarinpal' or (
                    settings.PAYMENT_BACKEND == 'zibal' and bool(settings.ZARINPAL_MERCHANT_ID)
                    and path in {'/pg/v4/payment/verify.json', '/pg/v4/payment/inquiry.json', '/pg/v4/payment/reverse.json'}
                )):
            raise ProviderDisabled('payment_disabled')
        if parsed.hostname == 'gateway.zibal.ir' and not (
                settings.PROVIDER_ENVIRONMENT == 'live' and (
                    settings.PAYMENT_BACKEND == 'zibal' or (
                        settings.PAYMENT_BACKEND == 'zarinpal' and path in {'/v1/verify', '/v1/inquiry'}
                    ))):
            raise ProviderDisabled('payment_disabled')
        if parsed.hostname == 'api.kavenegar.com' and (
                settings.OTP_BACKEND != 'kavenegar' if otp else settings.SMS_BACKEND != 'kavenegar'):
            raise ProviderDisabled('sms_disabled')
    else:
        raise ProviderDisabled('provider_network_disabled')
    return base.rstrip('/') + path


@sensitive_variables('url', 'payload', 'body', 'request', 'data', 'result')
def post(base, path, payload, allowed_hosts, form=False, *, otp=False):
    url = endpoint(base, path, allowed_hosts, otp=otp)
    body = urllib.parse.urlencode(payload).encode() if form else json.dumps(payload).encode()
    request = urllib.request.Request(url, data=body, headers={
        'Content-Type': 'application/x-www-form-urlencoded' if form else 'application/json',
        'Accept': 'application/json',
    }, method='POST')
    try:
        opener = urllib.request.build_opener(NoRedirect())
        try:
            response = opener.open(request, timeout=settings.PROVIDER_TIMEOUT_SECONDS)
        except urllib.error.HTTPError as exc:
            if exc.code >= 500 or 300 <= exc.code < 400:
                exc.close()
                raise ProviderUnknown('http_uncertain') from None
            response = exc
        with response:
            data = response.read(32769)
            if len(data) > 32768:
                raise ProviderUnknown('oversized_response')
            result = json.loads(data)
            if not isinstance(result, dict):
                raise ProviderUnknown('invalid_response')
            return result
    except urllib.error.URLError as exc:
        # Certificate/DNS/connect rejection occurs before an HTTP submission.
        # Never stringify the error: it can contain a key-bearing request URL.
        if isinstance(exc.reason, ssl.SSLCertVerificationError):
            raise ProviderRejected('tls_certificate_verification_failed') from None
        if isinstance(exc.reason, (socket.gaierror, ConnectionRefusedError)):
            raise ProviderRejected('provider_connection_failed') from None
        raise ProviderUnknown('transport_or_format') from None
    except ssl.SSLCertVerificationError:
        raise ProviderRejected('tls_certificate_verification_failed') from None
    except (OSError, ValueError, TypeError) as exc:
        # HTTP errors include request URLs (Kavenegar embeds its key). Discard them.
        raise ProviderUnknown('transport_or_format') from None

"""Runtime switches cannot replace server-owned provider activation controls."""
import uuid
from django.conf import settings

WALLET_TERMS_VERSION = 'wallet-credit-v1'


def gateway_problem():
    from urllib.parse import urlsplit
    from .payment_gateways import GATEWAY_PROVIDERS

    backend = settings.PAYMENT_BACKEND
    if (settings.DEMO_MODE or backend not in GATEWAY_PROVIDERS
            or settings.PROVIDER_NETWORK_MODE != 'external' or not settings.LIVE_PROVIDERS_ENABLED
            or settings.PROVIDER_ENVIRONMENT != 'live'):
        return 'پروفایل پرداخت واقعی سرور هنوز آماده نشده است.'
    if backend == 'zibal':
        from .zibal_settings import settings_data, saved_settings
        if not settings_data(saved_settings())['configured']:
            return 'توکن زیبال را در تنظیمات پنل مدیریت وارد کنید.'
        if urlsplit(settings.APP_BASE_URL).scheme != 'https':
            return 'زیبال به دامنهٔ HTTPS ثبت‌شدهٔ سایت نیاز دارد.'
    else:
        if not settings.ZARINPAL_MERCHANT_ID:
            return 'مرچنت زرین‌پال در env خصوصی تنظیم نشده است.'
        try:
            uuid.UUID(settings.ZARINPAL_MERCHANT_ID)
        except (ValueError, TypeError, AttributeError):
            return 'شناسهٔ مرچنت زرین‌پال معتبر نیست.'
        if (settings.ZARINPAL_BASE_URL not in {'https://payment.zarinpal.com', 'https://api.zarinpal.com'}
                or settings.ZARINPAL_REDIRECT_BASE != 'https://www.zarinpal.com'):
            return 'نشانی درگاه واقعی معتبر نیست.'
    if not all([settings.OPERATIONS_OWNER, settings.PROVIDER_CONTRACT_APPROVED,
                settings.REFUND_PROCESS_APPROVED, settings.SUPPORT_CONTACT]):
        return 'تنظیمات انتشار پرداخت روی سرور کامل نیست.'
    if settings.ZIBAL_PUBLIC_WITH_GIFTS:
        if backend != 'zibal' or settings.SMS_RECIPIENT_POLICY != 'all':
            return 'پروفایل پرداخت عمومی زیبال روی سرور کامل نیست.'
    elif (settings.SMS_RECIPIENT_POLICY != 'pilot' or not settings.PILOT_RECIPIENT_HASHES
            or settings.PROVIDER_DAILY_BUDGET_RIAL <= 0 or settings.PROVIDER_DAILY_BUDGET_UNLIMITED):
        return 'تنظیمات انتشار پرداخت و بودجهٔ مجاز روی سرور کامل نیست.'
    return ''


def options():
    from .limits import policy
    current = policy()
    problem = gateway_problem()
    from .manual_payments import available as card_available, channels, current as manual_settings
    manual = manual_settings()
    return {'wallet_enabled': current.wallet_enabled, 'card_enabled': card_available(manual), 'receipt_channels': channels(manual),
        'gateway_enabled': current.gateway_enabled and not problem,
        'gateway_configured': not problem, 'wallet_terms_version': WALLET_TERMS_VERSION}

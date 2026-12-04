"""Approved public Zibal payments with separately funded gift SMS."""
from .trusted_proxy_settings import *  # noqa: F403

if (not ZIBAL_PUBLIC_WITH_GIFTS or not PROVIDER_DAILY_BUDGET_UNLIMITED
        or LOCAL_REAL_OTP_ENABLED or DEMO_TEST_TOOLS_ENABLED or not PUBLIC_DEMO_HOST):
    raise ImproperlyConfigured('This profile requires explicit public Zibal and gift SMS configuration')

SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False

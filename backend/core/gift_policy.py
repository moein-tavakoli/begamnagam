"""Decide which outgoing message may use a standard gift."""
from django.conf import settings
from django.db.models import Q

from .models import Order


def remaining_prepared_gifts(account, limits):
    environment = 'demo' if settings.DEMO_MODE else settings.PROVIDER_ENVIRONMENT
    spent = Order.objects.filter(owner_id=account.user_id, is_free=True, is_sponsored=False,
        free_credit_released_at__isnull=True).filter(Q(delivery__isnull=True) | Q(delivery__environment=environment)).count()
    return min(account.free_sends_remaining, max(0, limits.prepared_gift_limit - spent))


def can_use_gift(account, prepared, limits):
    if not limits.prepared_gifts_only:
        return account.unlimited_free_sends or account.free_sends_remaining > 0
    return prepared and (account.unlimited_free_sends or remaining_prepared_gifts(account, limits) > 0)

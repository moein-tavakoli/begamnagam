"""First-party measurements from the signed-in web product."""
from .models import Order, ProductFunnelEvent
from .packages import balance_field, credit_environment
from .services import APIError, api, limited


RETENTION_DAYS = 90
FORM_EVENTS = {
    'form_opened': {''},
    'draft_started': {''},
    'recipient_step': {''},
    'preview_requested': {''},
    'trial_preview_ready': {''},
    'preview_ready': {''},
    'send_clicked': {''},
    'form_error': {'draft_short', 'draft_unavailable', 'invalid_phrase', 'invalid_recipient', 'consent',
                   'preview_expired', 'review_rejected', 'rewrite_unavailable', 'preview_request', 'send_request'},
}
PACKAGE_EVENTS = {
    'offer_seen': {'preview_open', 'preview_closed', 'pricing_open', 'pricing_closed'},
    'offer_clicked': {'starter', 'packages', 'catalog'},
    'checkout_seen': {''},
    'payment_clicked': {'gateway', 'card'},
    'payment_error': {'consent', 'preview_expired', 'package_changed', 'payment_disabled',
                      'payment_reconciliation', 'invalid_gateway', 'request_timeout', 'request_failed'},
    'gateway_redirect': {''},
}
EVENTS = {**FORM_EVENTS, **PACKAGE_EVENTS}


def confirmed_gift_at(environment, owner_id, gift_limit):
    return Order.objects.filter(owner_id=owner_id, delivery__environment=environment, paid_at__isnull=False,
        is_free=True, is_sponsored=False, free_credit_released_at__isnull=True
    ).order_by('paid_at', 'pk').values_list('paid_at', flat=True)[gift_limit - 1:gift_limit]


@api(['POST'], authenticated=True)
def events(request):
    from .views import body

    data = body(request)
    stage, detail = data.get('stage'), data.get('detail')
    if (set(data) != {'stage', 'detail'} or not isinstance(stage, str)
            or not isinstance(detail, str) or detail not in EVENTS.get(stage, ())):
        raise APIError('invalid_input', 'رویداد معتبر نیست.', 422)

    account = request.user.account
    environment = credit_environment()
    if account.deletion_requested_at or request.user.is_staff or request.user.is_superuser:
        return {'recorded': False}
    limited('product-funnel', str(account.pk), 60, 60)
    cohort_at = account.created_at
    if stage in PACKAGE_EVENTS:
        from .gift_policy import remaining_prepared_gifts
        from .limits import policy

        limits = policy()
        gift_limit = limits.prepared_gift_limit if limits.prepared_gifts_only else 3
        remaining = remaining_prepared_gifts(account, limits) if limits.prepared_gifts_only else account.free_sends_remaining
        if (not gift_limit or remaining or account.suspended or account.unlimited_free_sends
                or getattr(account, balance_field(environment))):
            return {'recorded': False, 'eligible': False}
        cohort_at = next(iter(confirmed_gift_at(environment, account.user_id, gift_limit)), None)
        if cohort_at is None:
            return {'recorded': False, 'eligible': False}
    _, created = ProductFunnelEvent.objects.get_or_create(
        account=account, environment=environment, cohort_at=cohort_at, stage=stage, detail=detail)
    return {'recorded': created}

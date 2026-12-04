"""Read the provider's recorded result for one existing delivery."""
import re
import uuid

from django.conf import settings
from django.db.models import Q

from .models import MessageDelivery, OperatorAudit
from .provider_delivery import reconcile_delivery
from .services import APIError


SOURCE_FIELDS = {'deliveries': 'pk', 'outbox': 'order__outbox__pk'}


def reviewable_deliveries():
    environment = 'sandbox' if settings.DEMO_MODE else 'live'
    rows = MessageDelivery.objects.all()
    if settings.PROVIDER_ENVIRONMENT != environment:
        return rows.none()
    return rows.filter(provider='kavenegar', environment=environment, status='unknown',
        order__status='unknown', order__outbox__state__in=('unknown', 'archived')).filter(
        Q(local_id__gt=0) | Q(provider_reference__gt=''))


def review_delivery(actor, data):
    source = data.get('source')
    if set(data) != {'source', 'record_id'} or not isinstance(source, str) or source not in SOURCE_FIELDS:
        raise APIError('invalid_input', 'درخواست استعلام پیامک معتبر نیست.', 422)
    permission = 'core.view_messagedelivery' if source == 'deliveries' else 'core.view_outbox'
    if not actor.has_perm(permission):
        raise APIError('forbidden', 'مجوز مشاهدهٔ این بخش را ندارید.', 403)
    value = data['record_id']
    try:
        if source == 'outbox':
            if not isinstance(value, str) or not re.fullmatch(r'[1-9][0-9]{0,18}', value) or int(value) >= 2**63:
                raise ValueError()
            record_id = int(value)
        else:
            record_id = uuid.UUID(value)
    except (TypeError, ValueError, AttributeError):
        raise APIError('invalid_input', 'شناسهٔ ردیف معتبر نیست.', 422) from None

    delivery = reviewable_deliveries().filter(**{SOURCE_FIELDS[source]: record_id}).first()
    if not delivery:
        raise APIError('delivery_review_unavailable', 'این ردیف در وضعیت نامشخصِ قابل استعلام نیست. فهرست را تازه کنید.', 409)
    lookup = reconcile_delivery(delivery.pk, operator_recheck=True)
    current = MessageDelivery.objects.filter(pk=delivery.pk).values(
        'status', 'checked_at', 'provider_reference', 'local_id', 'order__outbox__state').get()
    OperatorAudit.objects.create(actor=actor, action='recheck_sms_delivery', object_id=delivery.pk,
        reason='درخواست استعلام همین پیامک از کاوه‌نگار', before={'status': delivery.status},
        after={'status': current['status'], 'lookup': lookup})
    return {
        'status': current['status'],
        'queue_state': current['order__outbox__state'],
        'checked_at': current['checked_at'],
        'lookup': lookup,
        'provider_reference': current['provider_reference'],
        'local_id': str(current['local_id']) if current['local_id'] is not None else '',
    }

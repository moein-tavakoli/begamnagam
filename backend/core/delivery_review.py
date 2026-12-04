"""Staff operations on existing, uncertain deliveries."""
import re
import uuid

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import MessageDelivery, OperatorAudit, Order, Outbox
from .provider_delivery import reconcile_delivery
from .services import APIError


REVIEW_SOURCES = ('deliveries', 'outbox')
SOURCE_FIELDS = {'orders': 'order_id', 'deliveries': 'pk', 'outbox': 'order__outbox__pk'}
SOURCE_PERMISSIONS = {'orders': 'core.view_order', 'deliveries': 'core.view_messagedelivery', 'outbox': 'core.view_outbox'}
STAFF_HIDDEN_FIELDS = {
    'orders': 'delivery__staff_hidden_at',
    'deliveries': 'staff_hidden_at',
    'outbox': 'order__delivery__staff_hidden_at',
}
REMOVED_FILTER = 'removed'


def uncertain_deliveries():
    return MessageDelivery.objects.filter(status=MessageDelivery.Status.UNKNOWN, order__status=Order.Status.UNKNOWN,
        order__outbox__state__in=('unknown', 'archived'))


def reviewable_deliveries():
    environment = 'sandbox' if settings.DEMO_MODE else 'live'
    if settings.PROVIDER_ENVIRONMENT != environment:
        return MessageDelivery.objects.none()
    return uncertain_deliveries().filter(provider='kavenegar', environment=environment).filter(
        Q(local_id__gt=0) | Q(provider_reference__gt=''))


def delivery_selection(actor, data, sources):
    source = data.get('source')
    if set(data) != {'source', 'record_id'} or not isinstance(source, str) or source not in sources:
        raise APIError('invalid_input', 'درخواست پیامک معتبر نیست.', 422)
    if not actor.has_perm(SOURCE_PERMISSIONS[source]):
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
    return {SOURCE_FIELDS[source]: record_id}


def review_delivery(actor, data):
    delivery = reviewable_deliveries().filter(**delivery_selection(actor, data, REVIEW_SOURCES)).first()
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


def dismiss_delivery(actor, data):
    selection = delivery_selection(actor, data, SOURCE_FIELDS)
    meta = MessageDelivery.objects.filter(**selection).values('order_id', 'id').get()
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=meta['order_id'])
        event = Outbox.objects.select_for_update().filter(order=order).first()
        delivery = MessageDelivery.objects.select_for_update().get(pk=meta['id'])
        if delivery.staff_hidden_at is None:
            if (order.status != Order.Status.UNKNOWN or delivery.status != MessageDelivery.Status.UNKNOWN
                    or not event or event.state not in ('unknown', 'archived')):
                raise APIError('delivery_dismiss_unavailable', 'فقط پیام با نتیجهٔ نامعلوم را می‌توان از این فهرست حذف کرد.', 409)
            delivery.staff_hidden_at = timezone.now()
            delivery.save(update_fields=['staff_hidden_at'])
            OperatorAudit.objects.create(actor=actor, action='dismiss_unknown_delivery', object_id=delivery.pk,
                reason='حذف از فهرست مدیریت به درخواست مدیر', before={'staff_hidden': False}, after={'staff_hidden': True})
    return {'ok': True}

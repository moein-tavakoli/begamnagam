"""Management-only SMS previews and immutable recipient snapshots."""
import hmac
import json
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.vary import vary_on_cookie

from . import models as m
from .ai_config import current as review_settings
from .draft_guard import validate_polite_body
from .freeform import reserve as reserve_review
from .gapgpt import GapGPTRejected, GapGPTUnavailable, review_admin_notice
from .input_digits import ascii_digits
from .limits import policy
from .management_api import staff_api
from .moderation import ModerationRejected
from .privacy import digest
from .providers import ProviderRejected
from .providers.kavenegar import current_api_key, valid_api_key
from .services import APIError, limited
from .sms import SMS_WARNING_SEGMENTS, site_sms_origin, sms_segments
from .support_notification import live_sms_available
from .views import body

PERMISSION = 'core.send_admin_sms'
PREVIEW_SALT = 'admin-sms-preview-v1'
PREVIEW_SECONDS = 600
BODY_MAX_UNITS = 145
HEADER = 'بگم نگم\n'
GROUPS = {
    'all': ('همهٔ کاربران', 'حساب‌های تأییدشدهٔ فعال که امکان دریافت پیامک دارند.',
            'سلام، برای دیدن امکانات و متن‌های آماده به سایت سر بزن. اگر پرسشی داری، پشتیبانی همراه توست.'),
    'no_successful_send': ('کاربران بدون ارسال موفق', 'حساب‌هایی که پیام پذیرفته‌شده یا تحویل‌شده ندارند.',
                           'اگر هنوز پیامک موفقی نداشتی، می‌توانی از متن‌های آماده کمک بگیری و پیش از ارسال نتیجه را مرور کنی.'),
    'no_send_request': ('کاربران بدون درخواست ارسال', 'حساب‌هایی که هیچ سفارش ارسال پیام ثبت نکرده‌اند.',
                        'برای اولین پیام، یک متن آماده انتخاب کن یا حرفت را بنویس. پیش از ارسال، متن نهایی را می‌بینی.'),
}


def mode():
    if settings.DEMO_MODE:
        return 'demo' if settings.SMS_BACKEND == 'console' else 'disabled'
    if not settings.ADMIN_SMS_ENABLED or not live_sms_available():
        return 'disabled'
    cost_ceiling = policy().sms_max_cost_rial
    if cost_ceiling <= 0 or (not settings.ADMIN_SMS_DAILY_BUDGET_UNLIMITED
                            and cost_ceiling > settings.ADMIN_SMS_DAILY_BUDGET_RIAL):
        return 'disabled'
    try:
        if valid_api_key(current_api_key()):
            return 'live'
    except ProviderRejected:
        pass
    return 'disabled'


def audience(group, environment):
    blocked = m.RecipientState.objects.filter(phone_hash=OuterRef('phone_hash'), blocked=True)
    accounts = m.Account.objects.filter(user__is_active=True, suspended=False,
        deletion_requested_at__isnull=True).exclude(phone_cipher='').exclude(Exists(blocked))
    if environment == 'live' and settings.SMS_RECIPIENT_POLICY != 'all':
        accounts = accounts.filter(phone_hash__in=settings.PILOT_RECIPIENT_HASHES)
    if group == 'all':
        return accounts
    orders = m.Order.objects.filter(owner_id=OuterRef('user_id'))
    if group == 'no_successful_send':
        success = (Q(status='delivered_demo') if environment == 'demo' else
                   Q(status__in=['accepted', 'delivered']) | Q(status='unknown', delivery__accepted_at__isnull=False))
        return accounts.exclude(Exists(orders.filter(success, delivery__environment=environment)))
    other_modes = ('credit_live', 'live') if environment == 'demo' else ('credit_demo', 'demo')
    candidates = orders.filter(Q(delivery__environment=environment) | Q(delivery__isnull=True)).exclude(
        delivery__isnull=True, payment_mode__in=other_modes)
    return accounts.exclude(Exists(candidates))


def audience_rows(group, environment):
    return list(audience(group, environment).order_by('pk').values_list('pk', 'phone_hash'))


def audience_digest(rows):
    return digest('admin-sms-audience-v1:' + json.dumps(rows, separators=(',', ':')))


def message_digest(message):
    return digest('admin-sms-message-v1:' + message)


@sensitive_variables('value')
def clean_message(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 280:
        raise APIError('admin_sms_text_invalid', 'متن کوتاه و فارسی پیامک را وارد کنید.', 422)
    try:
        return validate_polite_body(ascii_digits(value).strip(), max_units=BODY_MAX_UNITS)
    except ModerationRejected:
        raise APIError('admin_sms_text_invalid', 'متن را کوتاه، فارسی و بدون نشانی یا اطلاعات حساس وارد کنید.', 422) from None


def render_message(text):
    message = HEADER + text + '\nلغو دریافت: ' + site_sms_origin() + '/preferences'
    if sms_segments(message) > SMS_WARNING_SEGMENTS:
        raise APIError('admin_sms_text_invalid', 'متن نهایی پیامک بیش از حد طولانی است.', 422)
    return message


@sensitive_variables('message')
def validate_snapshot(campaign):
    message = campaign.message
    tail = '\nلغو دریافت: ' + site_sms_origin() + '/preferences'
    if not (hmac.compare_digest(message_digest(message), campaign.message_digest)
            and message.startswith(HEADER) and message.endswith(tail)):
        raise APIError('admin_sms_text_invalid', 'متن پیامک با پیش‌نمایش مطابقت ندارد.', 422)
    clean_message(message.removeprefix(HEADER).removesuffix(tail))
    return message


def active_mode():
    environment = mode()
    if environment == 'disabled':
        raise APIError('admin_sms_disabled', 'ارسال پیامک مدیریتی در این محیط فعال نیست.', 409)
    return environment


def requested_group(value):
    if not isinstance(value, str) or value not in GROUPS:
        raise APIError('invalid_input', 'گروه مخاطبان را انتخاب کنید.', 422)
    return value


def preview_changed():
    return APIError('admin_sms_preview_expired', 'برای این متن و گروه، پیش‌نمایش تازه بگیرید.', 409)


def rows_with_counts(campaigns):
    campaign_ids = [item.id for item in campaigns]
    counts = {key: {} for key in campaign_ids}
    for row in (m.AdminSMSDelivery.objects.filter(campaign_id__in=campaign_ids).order_by()
                .values('campaign_id', 'status').annotate(count=Count('pk'))):
        counts[row['campaign_id']][row['status']] = row['count']
    return [dict(id=str(item.pk), group=item.group, mode=item.mode, created_at=item.created_at.isoformat(),
                 recipient_count=item.recipient_count, counts=counts[item.pk]) for item in campaigns]


@vary_on_cookie
@staff_api(['GET', 'POST'], PERMISSION)
def broadcasts(request):
    if request.method == 'POST':
        return enqueue(request.user, body(request))
    environment = 'demo' if settings.DEMO_MODE else 'live'
    groups = [dict(key=key, label=label, description=description, default_message=default,
                   recipient_count=audience(key, environment).count())
              for key, (label, description, default) in GROUPS.items()]
    history = list(m.AdminSMSBroadcast.objects.filter(mode=environment).defer('message', 'message_digest')
                   .order_by('-created_at', '-pk')[:20])
    return {'mode': mode(), 'groups': groups, 'recent': rows_with_counts(history)}


@vary_on_cookie
@staff_api(['POST'], PERMISSION)
@sensitive_variables('data', 'message', 'full')
def preview(request):
    data = body(request)
    if set(data) != {'group', 'message'}:
        raise APIError('invalid_input', 'گروه و متن پیامک را وارد کنید.', 422)
    group = requested_group(data['group'])
    message = clean_message(data['message'])
    limited('admin-sms-preview', str(request.user.pk), 8, 60)
    full = render_message(message)
    send_mode = mode()
    result = dict(group=group, token=None, message=full, segments=sms_segments(full), mode=send_mode)
    if send_mode == 'disabled':
        environment = 'demo' if settings.DEMO_MODE else 'live'
        return dict(result, recipient_count=audience(group, environment).count())
    recipients = audience_rows(group, send_mode)
    if not recipients:
        return dict(result, recipient_count=0)
    if send_mode == 'live' and message != GROUPS[group][2]:
        try:
            config = review_settings()
            reserve_review(request.user, config, administrative=True)
            review_admin_notice(message, max_units=BODY_MAX_UNITS, config=config)
        except (ModerationRejected, GapGPTRejected):
            raise APIError('admin_sms_text_invalid', 'متن ویرایش‌شده در بازبینی تأیید نشد.', 422) from None
        except (GapGPTUnavailable, APIError):
            raise APIError('admin_sms_review_unavailable', 'بازبینی متن ویرایش‌شده فعلاً در دسترس نیست.', 409) from None
    token = signing.dumps(dict(id=uuid.uuid4().hex, actor=request.user.pk, group=group, mode=send_mode,
                               draft=message_digest(message), message=message_digest(full),
                               audience=audience_digest(recipients)), salt=PREVIEW_SALT)
    return dict(result, token=token, recipient_count=len(recipients))


@sensitive_variables('data', 'full', 'recipients', 'token')
def enqueue(actor, data):
    if set(data) != {'group', 'message', 'token'}:
        raise APIError('invalid_input', 'گروه، متن و پیش‌نمایش لازم است.', 422)
    token = data['token']
    if not isinstance(token, str) or len(token) > 1024:
        raise preview_changed()
    try:
        sealed = signing.loads(token, salt=PREVIEW_SALT)
    except signing.BadSignature:
        raise preview_changed() from None
    group = requested_group(data['group'])
    message = clean_message(data['message'])
    if sealed['actor'] != actor.pk or sealed['group'] != group or not hmac.compare_digest(
            sealed['draft'], message_digest(message)):
        raise preview_changed()
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=actor.pk)
        previous = m.AdminSMSBroadcast.objects.filter(pk=sealed['id'], actor=actor).defer('message').first()
        if previous:
            return {'broadcast': rows_with_counts([previous])[0]}
        try:
            signing.loads(token, salt=PREVIEW_SALT, max_age=PREVIEW_SECONDS)
        except signing.BadSignature:
            raise preview_changed() from None
        full = render_message(message)
        if not hmac.compare_digest(sealed['message'], message_digest(full)):
            raise preview_changed()
        environment = active_mode()
        if sealed['mode'] != environment:
            raise preview_changed()
        limited('admin-sms-queue', str(actor.pk), 3, 60)
        recipients = audience_rows(group, environment)
        if not hmac.compare_digest(sealed['audience'], audience_digest(recipients)):
            raise APIError('admin_sms_audience_changed', 'گروه مخاطبان تغییر کرده است. پیش‌نمایش تازه بگیرید.', 409)
        campaign = m.AdminSMSBroadcast.objects.create(pk=uuid.UUID(hex=sealed['id']), actor=actor, group=group, mode=environment,
            message=full, message_digest=sealed['message'], recipient_count=len(recipients))
        m.AdminSMSDelivery.objects.bulk_create(
            [m.AdminSMSDelivery(campaign=campaign, recipient_id=pk, recipient_hash=phone_hash)
             for pk, phone_hash in recipients], batch_size=500)
        m.OperatorAudit.objects.create(actor=actor, action='queue_admin_sms', object_id=str(campaign.pk),
            reason='ثبت ارسال پیامک مدیریتی', after={'group': group, 'mode': environment, 'recipients': len(recipients)})
        return {'broadcast': rows_with_counts([campaign])[0]}

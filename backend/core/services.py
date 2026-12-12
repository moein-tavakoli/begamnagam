import logging
import uuid
from datetime import timedelta
from functools import wraps

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone

from .models import Account, Order, Outbox, Preview, RecipientState, PaymentAttempt, MessageDelivery, FinancialEvent
from .privacy import decrypt, digest, encrypt, mask, normalize_phone

logger = logging.getLogger(__name__)
PAYMENT_WINDOW = timedelta(minutes=15)
ACTIVE_RECIPIENT_ORDERS = (Order.Status.QUEUED, Order.Status.ACCEPTED, Order.Status.UNKNOWN)
PUBLIC_VALIDATION_MESSAGES = frozenset({
    "شماره موبایل معتبر ایران را وارد کنید.",
    "دسته‌بندی معتبر را انتخاب کنید.",
    "متن باید حداکثر ۲۸۰ نویسه باشد.",
})


class APIError(Exception):
    def __init__(self, code, message, status=400, fields=None, *, details=None):
        self.code, self.message, self.status, self.fields = code, message, status, fields
        self.details = details


def is_product_authenticated(user):
    return user.is_authenticated and hasattr(user, "account")


def api(methods, authenticated=False):
    def decorate(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if request.method not in methods:
                return error_response(APIError("method_not_allowed", "روش درخواست مجاز نیست.", 405))
            if authenticated and not is_product_authenticated(request.user):
                return error_response(APIError("authentication_required", "ابتدا شماره خود را تأیید کنید.", 401))
            try:
                result = view(request, *args, **kwargs)
                if isinstance(result, dict):
                    result = JsonResponse(result, json_dumps_params={"ensure_ascii": False})
                result["Cache-Control"] = "no-store"
                return result
            except APIError as exc:
                return error_response(exc)
            except ValueError as exc:
                message = str(exc)
                return error_response(APIError("invalid_input", message if message in PUBLIC_VALIDATION_MESSAGES
                                               else "ورودی درخواست معتبر نیست."))
        return wrapped
    return decorate


def error_response(exc):
    from .status_reasons import PUBLIC_SERVICE_ERRORS, REQUEST_UNAVAILABLE
    message = PUBLIC_SERVICE_ERRORS.get(exc.code, REQUEST_UNAVAILABLE) if exc.status >= 500 else exc.message
    error = {"code": exc.code, "message": message}
    if exc.fields and exc.status < 500:
        error["fields"] = exc.fields
    if exc.details and exc.status < 500:
        error['details'] = exc.details
    response = JsonResponse({"error": error}, status=exc.status, json_dumps_params={"ensure_ascii": False})
    response["Cache-Control"] = "no-store"
    return response


def limited(scope, identity, limit, seconds):
    from .limits import request_limit
    rule = request_limit(scope, limit, seconds)
    if not rule.enabled:
        return
    limit, seconds = rule.maximum, rule.window_seconds
    # An absent runtime override retains the original key and its active window
    # across deployment. An edited rule gets its own revision/window namespace.
    namespace = f"rate:{scope}:" if rule._state.adding else f"rate:{scope}:{rule.revision}:{limit}:{seconds}:"
    key = namespace + digest(identity)
    try:
        count = 1 if cache.add(key, 1, timeout=seconds) else cache.incr(key)
    except Exception as exc:
        logger.warning("Rate limiter unavailable")
        raise APIError("service_unavailable", "سرویس موقتاً در دسترس نیست؛ کمی بعد تلاش کنید.", 503) from exc
    if count > limit:
        raise APIError("rate_limited", "تعداد درخواست‌ها زیاد است؛ کمی بعد تلاش کنید.", 429)


def recipient_unavailable():
    # Do not reveal whether a recipient is registered, opted out or in cooldown.
    from .status_reasons import RECIPIENT_LIMIT
    return APIError("recipient_unavailable", RECIPIENT_LIMIT, 409)


def visible_orders(user):
    return Order.objects.filter(owner=user, owner_hidden_at__isnull=True)


def message_visibility_revision(user):
    # Tombstones are permanent: retention redacts content but never removes an
    # Order or clears owner_hidden_at. Count changes even if the clock moves back.
    removed = Order.objects.filter(owner=user, owner_hidden_at__isnull=False).count()
    return digest(f'message-visibility:{user.pk}:{removed}')


def get_owned_order(user, order_id):
    try:
        return visible_orders(user).get(pk=order_id)
    except Order.DoesNotExist:
        raise APIError("not_found", "درخواست پیدا نشد.", 404)


def hide_owned_order(user, order_id):
    orders = Order.objects.filter(pk=order_id, owner=user)
    changed = orders.filter(owner_hidden_at__isnull=True).update(owner_hidden_at=timezone.now())
    if not changed and not orders.exists():
        raise APIError("not_found", "درخواست پیدا نشد.", 404)
    return {"ok": True}


def serialize_order(order, *, related=None):
    from .models import Refund, WalletEntry
    from .sms import sender_sms
    if related is None:
        # A caller may have loaded this object before a concurrent deletion.
        snapshot = Order.objects.filter(pk=order.pk, owner_hidden_at__isnull=True).values('preview__is_shared_destination').first()
        if snapshot is None:
            raise APIError('not_found', 'درخواست پیدا نشد.', 404)
        shared_destination = snapshot['preview__is_shared_destination']
        payment = order.payment_attempts.filter(applied_to_order=True).first() or order.payment_attempts.order_by("-created_at").first()
        delivery = MessageDelivery.objects.filter(order=order).first()
        open_refund = Refund.objects.filter(payment__order=order).exclude(status="refunded").exists()
        event = Outbox.objects.filter(order=order).first()
        wallet_returned = WalletEntry.objects.filter(order=order, kind='order_return').exists() if order.payment_method == 'wallet' else False
        refunded = bool(payment and payment.refunds.filter(status='refunded').exists())
    else:
        shared_destination = order.pk in related['shared_destinations']
        payment = related['payments'].get(order.pk)
        delivery = related['deliveries'].get(order.pk)
        event = related['events'].get(order.pk)
        open_refund = order.pk in related['open_refunds']
        wallet_returned = order.pk in related['wallet_returns']
        refunded = bool(payment and payment.pk in related['refunded_payments'])
    from .status_reasons import order_status_reason
    is_reply = order.reply_depth > 0
    visible = order.owner_hidden_at is None
    show_recipient = visible and not is_reply
    return {"financial_status": ('wallet_returned' if wallet_returned else 'wallet_paid' if order.paid_at else 'unpaid') if order.payment_method == 'wallet' else ("credit_returned" if order.purchased_credit_released_at else "credit_reserved") if order.uses_purchased_credit else ("free_credit_returned" if order.free_credit_released_at else "free") if order.is_free else 'wallet_returned' if payment and payment.return_to_wallet and refunded else "refunded" if payment and refunded else "refund_pending" if open_refund else payment.status if payment else "legacy_demo_paid" if order.paid_at else "unpaid",
        "payment_method": order.payment_method,
        "uses_purchased_credit": order.uses_purchased_credit,
        "status_reason": order_status_reason(order, delivery, event),
        "delivery_status": delivery.status if delivery else "not_ready","id": str(order.id), "status": order.status, "amount_toman": order.amount_toman,
        "payment_mode": order.payment_mode, "recipient_masked": order.recipient_masked if show_recipient else '', "is_free": order.is_free,
        "recipient_phone": decrypt(order.recipient_cipher) if show_recipient and not shared_destination and order.recipient_cipher else '',
        "is_shared_destination": shared_destination,
        "is_reply": is_reply,
        "text": sender_sms(order.full_sms or order.text, hide_recipient_links=is_reply or shared_destination) if visible else '',
        "category": order.category, "paid_at": order.paid_at.isoformat() if order.paid_at else None,
        "created_at": order.created_at.isoformat(), "payment_expires_at": (order.created_at + PAYMENT_WINDOW).isoformat()}


def serialize_orders(orders):
    """Batch history reads without one payment/refund/delivery query per row."""
    from .models import Refund, WalletEntry
    if not orders:
        return []
    # Check again after loading rows; never serialize a stale in-memory record.
    visible = dict(Order.objects.filter(pk__in=[order.pk for order in orders], owner_hidden_at__isnull=True)
                   .values_list('pk', 'preview__is_shared_destination'))
    ids = set(visible)
    orders = [order for order in orders if order.pk in ids]
    if not orders:
        return []
    payments = {}
    for payment in PaymentAttempt.objects.filter(order_id__in=ids).order_by('-created_at', 'pk'):
        if payment.order_id not in payments or payment.applied_to_order:
            payments[payment.order_id] = payment
    refunds = list(Refund.objects.filter(payment__order_id__in=ids).values_list('payment__order_id', 'payment_id', 'status'))
    wallet_ids = [order.pk for order in orders if order.payment_method == 'wallet']
    related = {
        'shared_destinations': {order_id for order_id, shared in visible.items() if shared},
        'payments': payments,
        'deliveries': {row.order_id: row for row in MessageDelivery.objects.filter(order_id__in=ids)},
        'events': {row.order_id: row for row in Outbox.objects.filter(order_id__in=ids)},
        'open_refunds': {order_id for order_id, _, status in refunds if status != 'refunded'},
        'refunded_payments': {payment_id for _, payment_id, status in refunds if status == 'refunded'},
        'wallet_returns': set(WalletEntry.objects.filter(order_id__in=wallet_ids, kind='order_return').values_list('order_id', flat=True)) if wallet_ids else set(),
    }
    return [serialize_order(order, related=related) for order in orders]


def create_order(user, session_key, data, idempotency_key, *, allow_purchase_resume=False):
    from .purchase_resume import direct_recipient, linked_purchase
    # The browser supplies references and consent, never an outgoing body,
    # moderation verdict, price, signature or identity override.
    if not isinstance(data, dict) or set(data) - {'preview_id', 'recipient_phone', 'consent', 'terms_version', 'wallet_consent'}:
        raise APIError('server_snapshot_required', 'متن ارسال فقط از پیش‌نمایش بررسی‌شدهٔ سرور خوانده می‌شود؛ دوباره متن نهایی را آماده کن.', 422)
    try:
        key = uuid.UUID(idempotency_key)
        preview_id = uuid.UUID(str(data.get("preview_id", "")))
    except (ValueError, TypeError, AttributeError):
        raise APIError("invalid_input", "شناسه پیش‌نمایش و کلید یکتای درخواست معتبر نیست.")
    phone = normalize_phone(data["recipient_phone"]) if "recipient_phone" in data else ''
    phone_hash = digest(phone) if phone else ''
    now = timezone.now()
    with transaction.atomic():
        # Serializes quota/idempotency checks for a sender across all workers.
        get_user_model().objects.select_for_update().get(pk=user.pk)
        # Refresh after the sender lock; operator count changes take that lock
        # too. Keep the established recipient-before-balance lock order.
        user.account = Account.objects.get(user_id=user.pk)
        previous = Order.objects.filter(owner=user, idempotency_key=key).first()
        if previous:
            if previous.owner_hidden_at is not None:
                raise APIError('not_found', 'درخواست پیدا نشد.', 404)
            if previous.preview.from_text_trial and previous.preview.session_key != session_key:
                raise APIError('not_found', 'پیش‌نمایش پیدا نشد.', 404)
            expected_hash = '' if previous.reply_depth or previous.preview.is_shared_destination else previous.recipient_hash
            if previous.preview_id == preview_id:
                purchase = linked_purchase(user, session_key, previous.preview)
                if allow_purchase_resume and not phone and purchase and purchase.credited_at:
                    # The original immutable order supplies its own destination on a lost-response retry.
                    expected_hash = ''
            if previous.preview_id != preview_id or expected_hash != phone_hash:
                raise APIError("idempotency_conflict", "این کلید برای درخواست دیگری استفاده شده است.", 409)
            return previous
        from .safety import ensure_open
        ensure_open()
        if user.account.suspended or user.account.deletion_requested_at:
            raise APIError("account_unavailable", "این حساب فعلاً اجازه ارسال ندارد.", 403)
        from .demo_limits import unlimited_demo_sends
        unlimited = unlimited_demo_sends(user)
        if not unlimited:
            limited("orders", str(user.pk), 10, 60)
        try:
            preview = Preview.objects.select_for_update().get(id=preview_id)
        except Preview.DoesNotExist:
            raise APIError("preview_expired", "پیش‌نمایش معتبر نیست؛ دوباره متن را آماده کنید.", 409)
        if preview.owner_id != user.pk and not (preview.owner_id is None and preview.session_key == session_key):
            raise APIError("not_found", "پیش‌نمایش پیدا نشد.", 404)
        if preview.from_text_trial and (not preview.recipient_hash or preview.session_key != session_key):
            raise APIError("not_found", "پیش‌نمایش پیدا نشد.", 404)
        purchase = linked_purchase(user, session_key, preview)
        reply_depth = 0
        private_destination_label = None
        if preview.reply_to_id:
            if phone:
                raise APIError('server_snapshot_required', 'مقصد پاسخ را سرور از پیام قبلی تعیین می‌کند.', 422)
            from .anonymous_replies import check_turn, counterpart_phone
            parent = Order.objects.select_for_update().get(pk=preview.reply_to_id)
            reply_depth = check_turn(parent, user)
            phone = counterpart_phone(parent, user)
            phone_hash = digest(phone)
        elif preview.is_shared_destination:
            if phone:
                raise APIError('server_snapshot_required', 'مقصد این پیام از لینک شخصی انتخاب می‌شود.', 422)
            from .personal_share import GIFT_DESTINATION_LABEL, destination
            phone, destination_kind = destination(user, preview.personal_share_token, lock=True)
            if destination_kind == 'gift':
                private_destination_label = GIFT_DESTINATION_LABEL
            phone_hash = digest(phone)
        elif not phone:
            if not allow_purchase_resume or not purchase or not purchase.credited_at:
                raise APIError('invalid_input', 'شماره موبایل معتبر ایران را وارد کنید.')
            phone = direct_recipient(preview)
            phone_hash = digest(phone)
        if user.account.phone_hash == phone_hash:
            raise APIError("self_recipient", "شمارهٔ گیرنده باید با شمارهٔ خودت متفاوت باشد.", 409)
        if preview.recipient_hash and preview.recipient_hash != phone_hash:
            raise APIError("quote_recipient_changed", "شماره عوض شده؛ پیش‌نمایش تازه بساز.", 409)
        if preview.from_text_trial or preview.moderation_mode in {'gapgpt', 'ollama'}:
            from .freeform import validate_preview
            from .moderation import ModerationRejected
            try:
                validate_preview(preview, recipient_hash=phone_hash)
            except ModerationRejected:
                raise APIError('preview_expired', 'متن نهایی معتبر نیست؛ دوباره آماده‌اش کن.', 409) from None
        consent = data.get("consent") is True and data.get("terms_version") == preview.terms_version
        if (settings.PROVIDER_NETWORK_MODE == "external" or purchase or preview.from_text_trial) and preview.terms_version != settings.TERMS_VERSION:
            raise APIError("preview_expired", "شرایط ارسال تغییر کرده؛ متن نهایی را دوباره آماده کن.", 409)
        if (settings.PROVIDER_NETWORK_MODE == "external" or purchase or preview.reply_to_id or preview.is_shared_destination or preview.from_text_trial) and not consent:
            raise APIError("consent_required", "نسخه شرایط و رضایت ارسال را پیش از خرید تأیید کن.", 422)
        if preview.expires_at <= now or Order.objects.filter(preview=preview).exists():
            raise APIError("preview_expired", "پیش‌نمایش منقضی یا استفاده شده است؛ دوباره متن را آماده کنید.", 409)
        # A reviewed legacy money quote is not authority to create a new sale.
        # Existing orders above retain their original idempotent response.
        if preview.payment_method != 'credit':
            raise APIError('package_required', 'ارسال تازه فقط از هدیه یا اعتبار بسته انجام می‌شود؛ پیش‌نمایش تازه بساز.', 409)
        if preview.price_toman != 0:
            raise APIError('preview_expired', 'روش خرید به بسته تغییر کرده؛ پیش‌نمایش تازه بساز.', 409)
        from .demo_limits import quota_start, recipient_in_cooldown
        from .gift_policy import can_use_gift
        from .limits import policy, fa_number
        limits = policy()
        if limits.prepared_gifts_only:
            from .packages import balance_field
            if not preview.is_prepared_message and not getattr(user.account, balance_field()):
                raise APIError('personal_message_requires_package', 'هدیه فقط برای پیام آماده است؛ برای ارسال پیام شخصی بستهٔ پیام بخر.', 409)
            if preview.is_free and not can_use_gift(user.account, preview.is_prepared_message, limits):
                raise APIError('free_quota_changed', 'هدیهٔ این گروه در دسترس نیست؛ پیش‌نمایش تازه بگیر.', 409)
        sender_maximum, sender_hours = limits.sender_limit, limits.sender_window_hours
        if user.account.sender_daily_limit is not None:
            sender_maximum, sender_hours = user.account.sender_daily_limit, 24
        if not unlimited and sender_maximum and sender_hours:
            sender_start = quota_start(now, hours=sender_hours, sender=user)
            sender_orders = Order.objects.filter(owner=user, created_at__gte=sender_start)
            if not settings.DEMO_MODE:
                sender_orders = sender_orders.exclude(status=Order.Status.DELIVERED_DEMO)
            if sender_orders.count() >= sender_maximum:
                raise APIError("daily_limit", f"سقف {fa_number(sender_maximum)} درخواست در {fa_number(sender_hours)} ساعت شما تکمیل شده است؛ بعد از گذشت این بازه دوباره تلاش کن.", 429)
        RecipientState.objects.get_or_create(phone_hash=phone_hash)
        state = RecipientState.objects.select_for_update().get(phone_hash=phone_hash)
        # A private draft cannot act as a recipient probe. Unconfirmed replies
        # stay isolated from other orders until confirmation serializes actual sends.
        open_orders = Order.objects.filter(recipient_hash=phone_hash).filter(models_busy_query(now))
        if reply_depth:
            open_orders = open_orders.exclude(status=Order.Status.AWAITING_PAYMENT)
        else:
            open_orders = open_orders.exclude(status=Order.Status.AWAITING_PAYMENT, reply_depth__gt=0)
        busy = open_orders.exists() or recipient_has_open_invite(phone_hash)
        pair_start = quota_start(now, hours=limits.pair_cooldown_hours, sender=user, recipient_hash=phone_hash)
        sent_statuses = [Order.Status.ACCEPTED, Order.Status.DELIVERED, Order.Status.UNKNOWN]
        if settings.DEMO_MODE:
            sent_statuses.append(Order.Status.DELIVERED_DEMO)
        if not unlimited and limits.pair_cooldown_hours:
            recent_pair = Order.objects.filter(owner=user, recipient_hash=phone_hash, status__in=sent_statuses,
                                               updated_at__gte=pair_start)
            if (not reply_depth and not preview.is_shared_destination
                    and recent_pair.filter(reply_depth=0, preview__is_shared_destination=False).exists()):
                raise APIError("pair_cooldown", f"بین ارسال‌های شما به همین شماره باید {limits.pair_cooldown_hours} ساعت فاصله باشد؛ بعد از گذشت این زمان دوباره تلاش کن.", 409)
            if recent_pair.exists():
                raise recipient_unavailable()
        if state.blocked or busy or recipient_in_cooldown(state, now, sender=user):
            raise recipient_unavailable()
        if user.account.unlimited_free_sends and not preview.is_free and (not limits.prepared_gifts_only or preview.is_prepared_message):
            raise APIError('free_quota_changed', 'مجوز ارسال رایگان تغییر کرده؛ پیش‌نمایش تازه بساز تا اعتبار بسته مصرف نشود.', 409)
        sponsored = preview.is_free and user.account.unlimited_free_sends
        if preview.is_free and not sponsored:
            from django.db.models import F
            if not Account.objects.filter(user=user, free_sends_remaining__gt=0).update(free_sends_remaining=F("free_sends_remaining")-1):
                raise APIError("free_quota_changed", "اعتبار هدیه برای این پیش‌نمایش کافی نیست. متن نهایی را دوباره آماده کن.", 409)
        order = Order.objects.create(owner=user, preview=preview, reply_to_id=preview.reply_to_id, reply_depth=reply_depth,
            idempotency_key=key,
            payment_method='credit', wallet_refund_consent=False,
            consent_at=now if consent else None, terms_version=preview.terms_version if consent else "",
            recipient_hash=phone_hash, recipient_cipher=encrypt(phone), recipient_masked=private_destination_label or mask(phone),
            text=preview.text, full_sms=preview.full_sms, category=preview.category, amount_toman=0,
            is_free=preview.is_free, is_sponsored=sponsored, uses_purchased_credit=not preview.is_free,
            payment_mode="free" if preview.is_free else "credit_demo" if settings.DEMO_MODE else "credit_live")
        if not preview.recipient_hash:
            from .models import RecipientGrant
            RecipientGrant.objects.filter(preview=preview, recipient_hash='', activated_at__isnull=True).update(
                recipient_hash=phone_hash)
        if order.uses_purchased_credit:
            from .packages import reserve_credit
            reserve_credit(user, order)
        return order


def models_busy_query(now):
    from django.db.models import Q
    return Q(status__in=ACTIVE_RECIPIENT_ORDERS) | Q(status=Order.Status.AWAITING_PAYMENT, created_at__gt=now - PAYMENT_WINDOW)


def recipient_has_open_invite(phone_hash):
    from .models import InvitationSend
    return InvitationSend.objects.filter(invitation__phone_hash=phone_hash,
        status__in=['pending', 'submitting', 'unknown']).exists()


def pay_order(user, order_id):
    if not settings.DEMO_MODE or settings.PAYMENT_BACKEND != "demo":
        raise APIError("payment_disabled", "پرداخت واقعی هنوز فعال نشده است.", 503)
    from .safety import ensure_open
    ensure_open()
    with transaction.atomic():
        try:
            order = visible_orders(user).select_for_update().get(id=order_id)
        except Order.DoesNotExist:
            raise APIError("not_found", "درخواست پیدا نشد.", 404)
        if order.is_free:
            return confirm_free_order(user, order_id)
        if order.uses_purchased_credit:
            return confirm_free_order(user, order_id)
        if order.paid_at:
            return order
        raise APIError('package_required', 'خرید تکی پیام بسته است؛ از اعتبار بسته استفاده کن.', 409)


def dispatch(event_id):
    from .tasks import deliver_message
    try:
        deliver_message.delay(event_id)
    except Exception:
        # The committed outbox remains pending. Beat/management command retries it.
        logger.warning("Outbox publish deferred event=%s", event_id)


def record_demo_refund(order, reason):
    """Called inside the worker transaction; repeated tasks never refund twice."""
    from .models import PaymentAttempt, Refund, FinancialEvent
    if order.payment_method == 'wallet':
        from .wallet import return_order
        order.save(update_fields=['status', 'updated_at'])
        return_order(order, reason)
        return
    if order.uses_purchased_credit:
        from .packages import release_credit
        release_credit(order)
        return
    if order.is_free:
        release_free_credit(order)
        return
    payment = PaymentAttempt.objects.filter(order=order, applied_to_order=True).first()
    if payment:
        if payment.provider != "demo":
            from .provider_services import request_refund
            request_refund(payment, reason)
            return
        refund, _ = Refund.objects.get_or_create(payment=payment,
            defaults={"reason_code": reason, "amount_toman": payment.amount_toman, "status": "refunded"})
        if refund.status != "refunded":
            refund.status = "refunded"
            refund.save(update_fields=["status", "updated_at"])
        FinancialEvent.objects.get_or_create(refund=refund,
            defaults={"payment": payment, "kind": "refund", "amount_toman": refund.amount_toman})


def release_free_credit(order):
    """Caller holds the order lock in a transaction; a definitive failure returns once."""
    from django.db.models import F
    if order.uses_purchased_credit:
        from .packages import release_credit
        release_credit(order)
        return
    if order.is_free and not order.is_sponsored and not order.free_credit_released_at:
        order.free_credit_released_at = timezone.now()
        order.save(update_fields=["free_credit_released_at"])
        Account.objects.filter(user_id=order.owner_id).update(free_sends_remaining=F("free_sends_remaining")+1)


def confirm_free_order(user, order_id):
    from .safety import ensure_open
    from .demo_limits import recipient_in_cooldown
    ensure_open()
    with transaction.atomic():
        order = visible_orders(user).select_for_update().filter(id=order_id).first()
        if not order:
            raise APIError("not_found", "درخواست پیدا نشد.", 404)
        if not (order.is_free or order.uses_purchased_credit) or order.amount_toman != 0:
            raise APIError("free_order_required", "این سفارش از سهمیهٔ رایگان نیست.", 409)
        if order.paid_at:
            return order
        if order.status != Order.Status.AWAITING_PAYMENT or order.created_at + PAYMENT_WINDOW <= timezone.now():
            raise APIError("order_expired", "مهلت سفارش تمام شده؛ متن نهایی را دوباره آماده کن.", 409)
        if order.uses_purchased_credit and order.payment_mode != ('credit_demo' if settings.DEMO_MODE else 'credit_live'):
            raise APIError('credit_environment', 'اعتبار این سفارش متعلق به محیط دیگری است.', 409)
        if order.preview.is_shared_destination:
            from .personal_share import target_phone, unavailable
            if digest(target_phone(user, order.preview.personal_share_token, lock=True)) != order.recipient_hash:
                raise unavailable()
        validate_confirmation_snapshot(order)
        if user.account.suspended or user.account.deletion_requested_at:
            raise APIError("account_unavailable", "این حساب فعلاً اجازه ارسال ندارد.", 403)
        state = RecipientState.objects.select_for_update().get(phone_hash=order.recipient_hash)
        busy = Order.objects.filter(recipient_hash=order.recipient_hash,
            status__in=ACTIVE_RECIPIENT_ORDERS).exclude(pk=order.pk).exists()
        if state.blocked or busy or recipient_has_open_invite(order.recipient_hash) or recipient_in_cooldown(state, timezone.now(), sender=user):
            raise recipient_unavailable()
        demo = settings.DEMO_MODE and settings.SMS_BACKEND == "console"
        live = (not settings.DEMO_MODE and settings.SMS_BACKEND == "kavenegar"
                and settings.PROVIDER_NETWORK_MODE == "external" and settings.LIVE_PROVIDERS_ENABLED)
        if not demo and not live:
            raise APIError("sms_disabled", "ارسال پیام فعلاً فعال نیست.", 503)
        if live and (not order.consent_at or order.terms_version != settings.TERMS_VERSION):
            raise APIError("preview_expired", "شرایط ارسال تغییر کرده؛ متن نهایی را دوباره آماده کن.", 409)
        # paid_at is the existing dispatch authorization timestamp; there is no payment.
        order.paid_at, order.status = timezone.now(), Order.Status.QUEUED
        order.save(update_fields=["paid_at", "status", "updated_at"])
        defaults = {"status": "queued"}
        if live:
            defaults.update(provider="kavenegar", environment=settings.PROVIDER_ENVIRONMENT,
                            local_id=(uuid.uuid4().int % (2**63-1)) or 1)
        MessageDelivery.objects.get_or_create(order=order, defaults=defaults)
        event, _ = Outbox.objects.get_or_create(order=order, defaults={"available_at": timezone.now()})
        transaction.on_commit(lambda: dispatch(event.pk))
    return order


def validate_confirmation_snapshot(order):
    from .freeform import validate_order
    from .moderation import ModerationRejected
    if order.payment_method in {'wallet', 'gateway'} and (order.payment_method != order.preview.payment_method
            or not order.wallet_refund_consent or order.amount_toman != order.preview.price_toman):
        raise APIError('preview_expired', 'روش پرداخت یا مبلغ با پیش‌نمایش تأییدشده تطبیق ندارد.', 409)
    try:
        validate_order(order)
    except ModerationRejected:
        raise APIError('preview_expired', 'متن تأییدشده معتبر نیست؛ دوباره پیش‌نمایش بساز.', 409) from None

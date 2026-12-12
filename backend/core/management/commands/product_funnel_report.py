"""Aggregate the first live web signup and gift-to-package journeys."""
import json
from datetime import datetime, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, Exists, F, OuterRef, Q, Subquery, Value
from django.utils import timezone

from core.models import Account, CreditPurchase, Order, PaymentAttempt, ProductFunnelEvent
from core.product_funnel import FORM_EVENTS, PACKAGE_EVENTS, RETENTION_DAYS, confirmed_gift_at


def parse_time(value):
    try:
        result = datetime.fromisoformat(value)
    except ValueError as exc:
        raise CommandError('Enter an ISO date or date and time.') from exc
    return timezone.make_aware(result) if timezone.is_naive(result) else result


def in_window(query, field):
    return query.filter(**{field + '__gte': OuterRef('start'), field + '__lt': OuterRef('end')})


def event_counts(events, stages):
    return {stage: Exists(events.filter(stage=stage)) for stage in stages}


def detail_counts(events, name, stage, details):
    return {name + detail: Exists(events.filter(stage=stage, detail=detail)) for detail in details}


def signup_metrics(events):
    orders = in_window(Order.objects.filter(owner_id=OuterRef('user_id'),
        delivery__environment='live'), 'paid_at')
    accepted = orders.filter(delivery__accepted_at__lt=OuterRef('end'))
    return {
        **event_counts(events, FORM_EVENTS.keys() - {'form_error'}),
        **detail_counts(events, 'error_', 'form_error', FORM_EVENTS['form_error']),
        'send_confirmed': Exists(orders),
        'carrier_accepted': Exists(accepted),
        'sent': Exists(accepted.filter(status__in=['accepted', 'delivered', 'unknown'])),
    }


def customer_purchases():
    return CreditPurchase.objects.filter(environment='live', gift__isnull=True).exclude(
        payment_method='card', wallet_refund_consent=False)


def package_metrics(events):
    purchases = customer_purchases().filter(owner_id=OuterRef('user_id'))
    gateway_failures = in_window(PaymentAttempt.objects.filter(
        purchase__owner_id=OuterRef('user_id'), purchase__environment='live',
        purchase__gift__isnull=True,
        environment='live', provider__in=['zibal', 'zarinpal'], status='failed'), 'checked_at')
    return {
        **event_counts(events, PACKAGE_EVENTS.keys() - {'payment_error'}),
        **detail_counts(events, 'error_', 'payment_error', PACKAGE_EVENTS['payment_error']),
        'open_offer_seen': Exists(events.filter(stage='offer_seen', detail__in=['preview_open', 'pricing_open'])),
        'closed_offer_seen': Exists(events.filter(stage='offer_seen', detail__in=['preview_closed', 'pricing_closed'])),
        'checkout_started': Exists(in_window(purchases, 'created_at')),
        'gateway_failed': Exists(gateway_failures),
        'purchase_credited': Exists(in_window(purchases, 'credited_at')),
    }


def summarize(cohort, now, window, metrics, errors_key, outcome):
    mature = cohort.filter(start__lte=now - window).annotate(end=F('start') + window)
    events = in_window(ProductFunnelEvent.objects.filter(
        account_id=OuterRef('pk'), environment='live', cohort_at=OuterRef('cohort_at')), 'created_at')
    stages = {'hit_' + name: expression for name, expression in metrics(events).items()}
    counts = {name[4:]: Count('pk', filter=Q(**{name: True})) for name in stages}
    if outcome == 'purchase_credited':
        counts['started_without_credit'] = Count('pk', filter=Q(hit_checkout_started=True, hit_purchase_credited=False))
        counts['clicked_payment_without_checkout'] = Count('pk', filter=Q(hit_payment_clicked=True, hit_checkout_started=False))
    result = mature.annotate(**stages).aggregate(accounts=Count('pk'), **counts)
    result[errors_key] = {key[6:]: result.pop(key) for key in list(result) if key.startswith('error_')}
    result['awaiting_window'] = cohort.filter(start__gt=now - window).count()
    result[outcome + '_rate'] = round(result[outcome] / result['accounts'], 4) if result['accounts'] else None
    return result


class Command(BaseCommand):
    help = 'Report unique-account live web funnel stages in complete follow-up windows. Output is aggregate only.'

    def add_arguments(self, parser):
        parser.add_argument('--since', required=True, help='First cohort timestamp (inclusive, from deployment).')
        parser.add_argument('--until', required=True, help='Last cohort timestamp (exclusive).')
        parser.add_argument('--window-days', type=int, default=7)
        parser.add_argument('--prepared-gift-limit', type=int, help='Use the prepared gift cap in effect during this observation period.')

    def handle(self, *args, **options):
        since, until = (parse_time(options[key]) for key in ('since', 'until'))
        days = options['window_days']
        if since >= until or not 1 <= days <= RETENTION_DAYS:
            raise CommandError(f'Use an increasing time range and a window of 1–{RETENTION_DAYS} days.')
        now = timezone.now()
        if since < now - timedelta(days=RETENTION_DAYS):
            raise CommandError(f'Start within the last {RETENTION_DAYS} days of web-event retention.')
        window = timedelta(days=days)
        accounts = Account.objects.filter(user__is_staff=False, user__is_superuser=False,
            deletion_requested_at__isnull=True)
        signup = accounts.filter(signup_source='web').annotate(start=F('created_at'), cohort_at=F('created_at')).filter(
            start__gte=since, start__lt=min(until, now))
        prepared_limit = options['prepared_gift_limit']
        if prepared_limit is not None and not 1 <= prepared_limit <= 1_000_000:
            raise CommandError('Use a prepared gift limit from 1 to 1000000.')
        gift_limit = 3 if prepared_limit is None else prepared_limit
        key = 'third_gift' if prepared_limit is None else 'prepared_gift'
        exhausted = confirmed_gift_at('live', OuterRef('user_id'), gift_limit)
        bought_before_exhaustion = customer_purchases().filter(
            owner_id=OuterRef('user_id'), credited_at__lt=OuterRef('exhausted_at'))
        gift_accounts = accounts.filter(unlimited_free_sends=False, suspended=False)
        if prepared_limit is None:
            gift_accounts = gift_accounts.filter(free_sends_earned_total=0)
        gift_accounts = gift_accounts.annotate(
            exhausted_at=Subquery(exhausted), cohort_at=F('exhausted_at')).exclude(Exists(bought_before_exhaustion))
        new_gifts = gift_accounts.annotate(start=F('exhausted_at')).filter(start__gte=since, start__lt=min(until, now))
        already_paid = customer_purchases().filter(owner_id=OuterRef('user_id'), credited_at__lt=since)
        previous_gifts = gift_accounts.filter(exhausted_at__lt=min(since, now)).exclude(
            Exists(already_paid)).annotate(start=Value(since))
        report = {
            'environment': 'live', 'as_of': now.isoformat(),
            'since_inclusive': since.isoformat(), 'until_exclusive': until.isoformat(), 'window_days': days,
            'signup': summarize(signup, now, window, signup_metrics, 'form_errors', 'sent'),
            key: summarize(new_gifts, now, window, package_metrics, 'payment_errors', 'purchase_credited'),
            key + '_before_since': summarize(
                previous_gifts, now, window, package_metrics, 'payment_errors', 'purchase_credited'),
        }
        self.stdout.write(json.dumps(report, sort_keys=True))

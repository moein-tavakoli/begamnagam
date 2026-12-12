import io
import json
import uuid
from datetime import datetime, timedelta, timezone as datetime_timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from . import models as m


def gift_order(user, confirmed, environment='live'):
    preview = m.Preview.objects.create(owner=user, price_toman=0, expires_at=timezone.now())
    order = m.Order.objects.create(owner=user, preview=preview, idempotency_key=uuid.uuid4(),
        amount_toman=0, is_free=True, paid_at=confirmed, status='delivered' if confirmed else 'awaiting_payment')
    m.MessageDelivery.objects.create(order=order, provider='kavenegar' if environment == 'live' else 'demo',
        environment=environment, status='delivered' if confirmed else 'not_ready', accepted_at=confirmed)
    return order


@override_settings(DEMO_MODE=True)
class ProductFunnelEventsTests(TestCase):
    path = '/api/v1/product-funnel/events'

    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user('funnel-account')
        self.account = m.Account.objects.create(user=self.user, phone_hash='test-funnel')
        self.client.force_login(self.user)

    def send(self, stage, detail='', client=None, **extra):
        return (client or self.client).post(self.path, {'stage': stage, 'detail': detail, **extra},
            content_type='application/json')

    def test_only_first_event_per_account_stage_detail_and_environment_is_recorded(self):
        first = self.send('form_opened')
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.json()['recorded'])
        self.assertFalse(self.send('form_opened').json()['recorded'])
        self.assertTrue(self.send('draft_started').json()['recorded'])
        self.assertEqual(list(m.ProductFunnelEvent.objects.order_by('stage')
            .values_list('account_id', 'environment', 'stage', 'detail')), [
                (self.account.pk, 'demo', 'draft_started', ''),
                (self.account.pk, 'demo', 'form_opened', ''),
            ])

    def test_only_bounded_event_fields_and_verified_product_sessions_are_accepted(self):
        self.assertEqual(self.send('form_error', 'invalid_recipient', text='private').status_code, 422)
        self.assertEqual(self.send('form_error', 'free text').status_code, 422)
        self.assertEqual(self.send('account', 'invalid_recipient').status_code, 422)
        self.assertEqual(self.send([], 'invalid_recipient').status_code, 422)
        self.assertEqual(self.send('form_opened', client=Client()).status_code, 401)
        staff = get_user_model().objects.create_user('staff-only', is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.send('form_opened').status_code, 401)
        self.assertFalse(m.ProductFunnelEvent.objects.exists())

    def test_post_requires_csrf_even_with_a_verified_account(self):
        guarded = Client(enforce_csrf_checks=True)
        guarded.force_login(self.user)
        self.assertEqual(self.send('form_opened', client=guarded).status_code, 403)

    def test_offer_and_checkout_events_require_no_remaining_send_credits(self):
        for minutes in (3, 2, 1):
            gift_order(self.user, timezone.now() - timedelta(minutes=minutes), environment='demo')
        self.assertFalse(self.send('offer_seen', 'preview_open').json()['recorded'])
        m.Account.objects.filter(pk=self.account.pk).update(free_sends_remaining=0, demo_sends_remaining=1)
        self.assertFalse(self.send('offer_clicked', 'starter').json()['recorded'])
        m.Account.objects.filter(pk=self.account.pk).update(demo_sends_remaining=0, unlimited_free_sends=True)
        self.assertFalse(self.send('payment_clicked', 'gateway').json()['recorded'])
        m.Account.objects.filter(pk=self.account.pk).update(unlimited_free_sends=False)
        self.assertTrue(self.send('offer_seen', 'preview_open').json()['recorded'])
        self.assertTrue(self.send('offer_clicked', 'starter').json()['recorded'])
        self.assertTrue(self.send('payment_clicked', 'gateway').json()['recorded'])

    def test_reserved_gift_cannot_start_cohort_and_a_restored_third_gift_can_be_measured_again(self):
        now = timezone.now()
        m.Account.objects.filter(pk=self.account.pk).update(free_sends_remaining=0)
        for minutes in (5, 4):
            gift_order(self.user, now - timedelta(minutes=minutes), environment='demo')
        third = gift_order(self.user, None, environment='demo')
        self.assertEqual(self.send('offer_seen', 'preview_open').json(), {'recorded': False, 'eligible': False})
        m.Order.objects.filter(pk=third.pk).update(paid_at=now - timedelta(minutes=3))
        self.assertTrue(self.send('offer_seen', 'preview_open').json()['recorded'])
        self.assertFalse(self.send('offer_seen', 'preview_open').json()['recorded'])
        m.Order.objects.filter(pk=third.pk).update(free_credit_released_at=now - timedelta(minutes=2))
        gift_order(self.user, now - timedelta(minutes=1), environment='demo')
        self.assertTrue(self.send('offer_seen', 'preview_open').json()['recorded'])
        self.assertEqual(list(m.ProductFunnelEvent.objects.order_by('cohort_at').values_list('cohort_at', flat=True)),
            [now - timedelta(minutes=3), now - timedelta(minutes=1)])

    @override_settings(PREPARED_GIFTS_DEFAULT=True)
    def test_prepared_gift_cohort_starts_at_first_confirmation_even_with_legacy_balance(self):
        order = gift_order(self.user, None, environment='demo')
        self.assertFalse(self.send('offer_seen', 'preview_open').json()['recorded'])
        confirmed = timezone.now()
        m.Order.objects.filter(pk=order.pk).update(paid_at=confirmed)
        self.assertTrue(self.send('offer_seen', 'preview_open').json()['recorded'])
        self.assertEqual(m.ProductFunnelEvent.objects.get().cohort_at, confirmed)
        self.assertEqual(m.Account.objects.get(pk=self.account.pk).free_sends_remaining, 3)

    def test_retention_and_completed_account_deletion_prune_only_eligible_events(self):
        now = timezone.now()
        self.assertTrue(self.send('form_opened').json()['recorded'])
        self.assertTrue(self.send('draft_started').json()['recorded'])
        m.ProductFunnelEvent.objects.filter(stage='form_opened').update(created_at=now - timedelta(days=91))
        removed = m.Account.objects.create(user=get_user_model().objects.create_user('funnel-deleted'),
            phone_hash='test-funnel-deleted', deletion_requested_at=now - timedelta(days=31))
        m.ProductFunnelEvent.objects.create(account=removed, environment='live', stage='form_opened',
            cohort_at=removed.created_at)
        call_command('prune_private_data', dry_run=True, stdout=io.StringIO())
        self.assertEqual(m.ProductFunnelEvent.objects.count(), 3)
        call_command('prune_private_data', stdout=io.StringIO())
        self.assertEqual(list(m.ProductFunnelEvent.objects.values_list('stage', flat=True)), ['draft_started'])


@override_settings(DEMO_MODE=True)
class ProductFunnelReportTests(TestCase):
    def setUp(self):
        self.since = datetime(2026, 12, 4, tzinfo=datetime_timezone.utc)
        self.user = get_user_model().objects.create_user('funnel-report-member')
        self.account = m.Account.objects.create(user=self.user, phone_hash='test-report',
            signup_source='web', free_sends_remaining=0)
        m.Account.objects.filter(pk=self.account.pk).update(created_at=self.since)

    def test_report_counts_windowed_events_and_uses_server_financial_and_dispatch_facts(self):
        for index in range(3):
            confirmed = self.since + timedelta(hours=index + 1)
            gift_order(self.user, confirmed)

        for stage, detail, hours, environment in (
            ('form_opened', '', 0.1, 'live'),
            ('form_error', 'draft_short', 0.2, 'live'),
            ('draft_started', '', 0.3, 'demo'),
            ('offer_seen', 'preview_open', 4, 'live'),
            ('offer_seen', 'pricing_open', 5, 'live'),
            ('offer_clicked', 'starter', 5, 'live'),
            ('payment_clicked', 'gateway', 6, 'live'),
            ('gateway_redirect', '', 6, 'live'),
            ('payment_error', 'request_timeout', 28, 'live'),
            ('checkout_seen', '', 26, 'live'),
            ('offer_clicked', 'packages', 2, 'live'),
        ):
            cohort_at = self.since + timedelta(hours=3) if stage in {
                'offer_seen', 'offer_clicked', 'checkout_seen', 'payment_clicked', 'gateway_redirect', 'payment_error',
            } else self.since
            event = m.ProductFunnelEvent.objects.create(account=self.account, environment=environment,
                stage=stage, detail=detail, cohort_at=cohort_at)
            m.ProductFunnelEvent.objects.filter(pk=event.pk).update(created_at=self.since + timedelta(hours=hours))

        package = m.MessagePackage.objects.filter(active=True).first()
        for created_hours, credited_hours, environment, state in (
            (6, 7, 'live', 'verified'),
            (8, None, 'live', 'failed'),
            (10, 30, 'live', 'verified'),
            (12, 13, 'demo', 'verified'),
        ):
            purchase = m.CreditPurchase.objects.create(owner=self.user, package=package,
                idempotency_key=uuid.uuid4(), package_name=package.name, message_count=package.message_count,
                amount_toman=package.price_toman, environment=environment,
                credited_at=self.since + timedelta(hours=credited_hours) if credited_hours else None)
            m.CreditPurchase.objects.filter(pk=purchase.pk).update(created_at=self.since + timedelta(hours=created_hours))
            m.PaymentAttempt.objects.create(purchase=purchase, amount_toman=package.price_toman,
                environment=environment, provider='zibal' if environment == 'live' else 'demo',
                status=state, checked_at=self.since + timedelta(hours=created_hours + 1))

        output = io.StringIO()
        with patch('django.utils.timezone.now', return_value=self.since + timedelta(days=3)):
            call_command('product_funnel_report', since=self.since.isoformat(),
                until=(self.since + timedelta(days=1)).isoformat(), window_days=1, stdout=output)
        result = json.loads(output.getvalue())
        signup, gift = result['signup'], result['third_gift']
        self.assertEqual(signup['accounts'], 1)
        self.assertEqual(signup['form_opened'], 1)
        self.assertEqual(signup['draft_started'], 0)
        self.assertEqual(signup['form_errors']['draft_short'], 1)
        self.assertEqual(signup['send_confirmed'], 1)
        self.assertEqual(signup['carrier_accepted'], 1)
        self.assertEqual(signup['sent'], 1)
        self.assertEqual(gift['accounts'], 1)
        self.assertEqual(gift['offer_seen'], 1)
        self.assertEqual(gift['offer_clicked'], 1)
        self.assertEqual(gift['gateway_redirect'], 1)
        self.assertEqual(gift['gateway_failed'], 1)
        self.assertEqual(gift['purchase_credited'], 1)
        self.assertEqual(gift['payment_errors']['request_timeout'], 0)
        self.assertEqual(result['third_gift_before_since']['accounts'], 0)
        self.assertNotIn('funnel-report-member', output.getvalue())

    def test_existing_checkout_credited_during_observation_counts_in_earlier_gift_cohort(self):
        for hours in (4, 3, 2):
            gift_order(self.user, self.since - timedelta(hours=hours))
        package = m.MessagePackage.objects.filter(active=True).first()
        purchase = m.CreditPurchase.objects.create(owner=self.user, package=package, idempotency_key=uuid.uuid4(),
            package_name=package.name, message_count=package.message_count, amount_toman=package.price_toman,
            environment='live', credited_at=self.since + timedelta(hours=1))
        m.CreditPurchase.objects.filter(pk=purchase.pk).update(created_at=self.since - timedelta(hours=1))
        output = io.StringIO()
        with patch('django.utils.timezone.now', return_value=self.since + timedelta(days=3)):
            call_command('product_funnel_report', since=self.since.isoformat(),
                until=(self.since + timedelta(days=1)).isoformat(), window_days=1, stdout=output)
        gift = json.loads(output.getvalue())['third_gift_before_since']
        self.assertEqual(gift['accounts'], 1)
        self.assertEqual(gift['checkout_started'], 0)
        self.assertEqual(gift['purchase_credited'], 1)

    def test_prepared_gift_report_includes_first_gift_and_ignores_purchases_for_others(self):
        confirmed = self.since + timedelta(hours=1)
        gift_order(self.user, confirmed)
        event = m.ProductFunnelEvent.objects.create(account=self.account, environment='live', stage='offer_seen',
                                                   detail='preview_open', cohort_at=confirmed)
        m.ProductFunnelEvent.objects.filter(pk=event.pk).update(created_at=confirmed + timedelta(hours=1))
        package = m.MessagePackage.objects.filter(active=True, gift_only=True).first()
        purchase = m.CreditPurchase.objects.create(owner=self.user, package=package, idempotency_key=uuid.uuid4(),
            package_name=package.name, message_count=package.message_count, amount_toman=package.price_toman,
            environment='live', credited_at=confirmed + timedelta(hours=2))
        m.CreditPurchase.objects.filter(pk=purchase.pk).update(created_at=confirmed + timedelta(hours=1))
        m.PackageGift.objects.create(purchase=purchase, recipient_hash='target', sender_hash=self.account.phone_hash)
        output = io.StringIO()
        with patch('django.utils.timezone.now', return_value=self.since + timedelta(days=3)):
            call_command('product_funnel_report', since=self.since.isoformat(),
                until=(self.since + timedelta(days=1)).isoformat(), window_days=1, prepared_gift_limit=1, stdout=output)
        gift = json.loads(output.getvalue())['prepared_gift']
        self.assertEqual(gift['accounts'], 1)
        self.assertEqual(gift['offer_seen'], 1)
        self.assertEqual(gift['checkout_started'], 0)
        self.assertEqual(gift['purchase_credited'], 0)

    def test_partially_observed_signup_is_excluded_from_conversion_denominator(self):
        output = io.StringIO()
        with patch('django.utils.timezone.now', return_value=self.since + timedelta(hours=1)):
            call_command('product_funnel_report', since=self.since.isoformat(),
                until=(self.since + timedelta(days=1)).isoformat(), window_days=1, stdout=output)
        signup = json.loads(output.getvalue())['signup']
        self.assertEqual(signup['awaiting_window'], 1)
        self.assertEqual(signup['accounts'], 0)
        self.assertIsNone(signup['sent_rate'])

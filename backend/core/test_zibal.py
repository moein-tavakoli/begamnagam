import json
import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import IntegrityError, connection
from django.test import Client, TestCase, override_settings

from . import tests as fixture
from .limits import defaults
from .models import Account, CreditEntry, FinancialEvent, MessagePackage, OperatorAudit, PaymentAttempt, SafetyControl, WalletEntry
from .payment_options import WALLET_TERMS_VERSION
from .provider_services import verify_payment

CONFIG = '/api/v1/manage/zibal-settings'
CALLBACK = '/api/v1/payments/return/zibal'
REVIEW = '/manage/payments/review'
MERCHANT = 'Synthetic_Zibal_Merchant'
TRACK = 15966442233311


class ZibalAdminTests(TestCase):
    def setUp(self):
        manager = get_user_model().objects.create_superuser('zibal-admin')
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(manager)
        self.client.get('/api/v1/manage/session')
        self.csrf = self.client.cookies['csrftoken'].value

    def put(self, data, **headers):
        return self.client.put(CONFIG, data, content_type='application/json', **headers)

    def test_only_main_admin_can_edit_and_secret_is_write_only(self):
        self.assertEqual(Client().get(CONFIG).status_code, 401)
        staff = Client()
        staff.force_login(get_user_model().objects.create_user('zibal-staff', is_staff=True))
        self.assertEqual(staff.get(CONFIG).status_code, 403)
        values = {'merchant': MERCHANT, 'description': 'خرید اعتبار', 'revision': 0}
        self.assertEqual(self.put(values).status_code, 403)
        result = self.put(values, HTTP_X_CSRFTOKEN=self.csrf)
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json(), {'configured': True, 'description': 'خرید اعتبار', 'revision': 1})
        self.assertEqual(self.client.get(CONFIG).json(), result.json())
        self.assertEqual(self.put(values, HTTP_X_CSRFTOKEN=self.csrf).status_code, 409)
        audit = OperatorAudit.objects.get(action='update_zibal_settings')
        self.assertNotIn(MERCHANT, json.dumps([audit.before, audit.after]))
        with connection.cursor() as cursor:
            cursor.execute('SELECT merchant FROM core_zibalsettings WHERE id = 1')
            raw, = cursor.fetchone()
        self.assertTrue(raw.startswith('enc:v1:'))
        self.assertNotIn(MERCHANT, raw)


@override_settings(DEMO_MODE=False, PAYMENT_BACKEND='zibal', PROVIDER_ENVIRONMENT='live',
    PROVIDER_NETWORK_MODE='external', LIVE_PROVIDERS_ENABLED=True, APP_BASE_URL='https://example.test',
    OPERATIONS_OWNER='test', PROVIDER_CONTRACT_APPROVED=True, REFUND_PROCESS_APPROVED=True,
    SUPPORT_CONTACT='support@example.test', PILOT_RECIPIENT_HASHES={'test-hash'},
    SMS_RECIPIENT_POLICY='pilot', PROVIDER_DAILY_BUDGET_RIAL=10000, PROVIDER_DAILY_BUDGET_UNLIMITED=False)
class ZibalCheckoutTests(TestCase):
    post = fixture.APITestCase.post

    def setUp(self):
        fixture.APITestCase.setUp(self)
        self.user = get_user_model().objects.create_user('zibal-customer')
        Account.objects.create(user=self.user, phone_hash='zibal-phone')
        self.client.force_login(self.user)
        SafetyControl.objects.update_or_create(pk=1, defaults={'halted': False})
        limits = defaults()
        limits.wallet_enabled = limits.gateway_enabled = True
        limits.sms_max_cost_rial = limits.otp_max_cost_rial = 1000
        limits.save()

    def create_settings(self, merchant=MERCHANT):
        from .models import ZibalSettings
        return ZibalSettings.objects.create(merchant=merchant, description='خرید اعتبار')

    def topup(self, key=None, amount=10000):
        return self.post('/wallet/topups', {'amount_toman': amount, 'consent': True,
            'terms_version': WALLET_TERMS_VERSION}, HTTP_IDEMPOTENCY_KEY=str(key or uuid.uuid4()))

    def proof(self, attempt, **overrides):
        return {'result': 100, 'status': 1, 'refNumber': 82751,
                'amount': attempt.amount_toman * 10, 'orderId': str(attempt.request_key), **overrides}

    def review_payment(self, attempt, operation, staff=None, **extra):
        return self.post(REVIEW, {'payment_id': str(attempt.pk), 'operation': operation, **extra}, staff)

    def finance_client(self):
        staff = get_user_model().objects.create_user('payment-finance', is_staff=True)
        staff.user_permissions.add(*Permission.objects.filter(content_type__app_label='core',
            codename__in=['view_paymentattempt', 'approve_manual_payments']))
        client = Client()
        client.force_login(staff)
        return client

    def unknown_topup(self):
        self.create_settings()
        with patch('core.providers.zibal.post', return_value={'result': 100, 'trackId': TRACK}):
            self.assertEqual(self.topup().status_code, 200)
        attempt = PaymentAttempt.objects.get()
        PaymentAttempt.objects.filter(pk=attempt.pk).update(status='unknown')
        attempt.refresh_from_db()
        return attempt

    def test_staff_can_recheck_only_the_selected_existing_payment(self):
        attempt = self.unknown_topup()
        staff = self.finance_client()
        viewer = get_user_model().objects.create_user('payment-viewer', is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(content_type__app_label='core', codename='view_paymentattempt'))
        observer = Client()
        observer.force_login(viewer)
        row = self.post('/manage/records/payments', {}, staff).json()['rows'][0]
        self.assertTrue(row['gateway_review']['can_recheck'])
        self.assertEqual(row['gateway_review']['authority'], str(TRACK))
        viewer_row = self.post('/manage/records/payments', {}, observer).json()['rows'][0]
        self.assertNotIn('gateway_review', viewer_row)
        self.assertNotIn('authority', viewer_row)
        with patch('core.providers.zibal.post', return_value=self.proof(attempt, refNumber='82751')) as provider:
            self.assertEqual(self.review_payment(attempt, 'recheck').status_code, 403)
            self.assertEqual(self.review_payment(attempt, 'recheck', observer).status_code, 403)
            provider.assert_not_called()
            result = self.review_payment(attempt, 'recheck', staff)
            self.assertEqual(result.status_code, 200, result.content)
            self.assertEqual(result.json()['status'], 'verified')
            self.assertEqual(result.json()['payment_reference'], '82751')
            self.assertEqual(self.review_payment(attempt, 'recheck', staff).json()['status'], 'verified')
        self.assertEqual([call.args[1] for call in provider.call_args_list], ['/v1/verify'])
        self.assertEqual(WalletEntry.objects.filter(topup=attempt.wallet_topup).count(), 1)
        self.assertEqual(OperatorAudit.objects.filter(action='recheck_gateway_payment', object_id=attempt.pk).count(), 1)

    def test_manual_approval_uses_exact_inquiry_proof_and_credits_the_package_once(self):
        self.create_settings()
        package = MessagePackage.objects.create(name='بستهٔ بررسی', message_count=3, price_toman=20000, active=True)
        with patch('core.providers.zibal.post', return_value={'result': 100, 'trackId': TRACK}):
            purchase = self.post('/credit-purchases', {'package_id': package.pk, 'package_revision': package.revision,
                'wallet_consent': True, 'wallet_terms_version': WALLET_TERMS_VERSION}, HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
        self.assertEqual(purchase.status_code, 200, purchase.content)
        staff = self.finance_client()
        attempt = PaymentAttempt.objects.get()
        proof = {'amount_toman': 20000, 'bank_reference': '۰۸۲۷۵۱', 'reason': 'تطبیق با گزارش پذیرنده'}
        with patch('core.providers.zibal.post', return_value=self.proof(attempt, refNumber='82751')) as provider:
            mismatched = self.review_payment(attempt, 'approve', staff, **{**proof, 'amount_toman': 10000})
            self.assertEqual(mismatched.status_code, 409, mismatched.content)
            provider.assert_not_called()
            mismatched = self.review_payment(attempt, 'approve', staff, **{**proof, 'bank_reference': '82752'})
            self.assertEqual(mismatched.status_code, 409, mismatched.content)
            self.assertFalse(CreditEntry.objects.exists())
            approved = self.review_payment(attempt, 'approve', staff, **proof)
            self.assertEqual(approved.status_code, 200, approved.content)
            self.assertEqual(approved.json()['status'], 'verified')
            duplicate = self.review_payment(attempt, 'approve', staff, **proof)
            self.assertEqual(duplicate.status_code, 200, duplicate.content)
        self.assertEqual([call.args[1] for call in provider.call_args_list], ['/v1/inquiry', '/v1/inquiry'])
        self.assertEqual((CreditEntry.objects.count(), FinancialEvent.objects.count()), (1, 1))
        self.assertEqual(Account.objects.get(user=self.user).purchased_sends_remaining, 3)
        audit = OperatorAudit.objects.get(action='approve_gateway_payment', object_id=attempt.pk)
        self.assertNotIn('bank_reference', audit.after)

    def test_manual_note_does_not_change_payment_and_unverified_inquiry_cannot_credit_wallet(self):
        attempt = self.unknown_topup()
        staff = self.finance_client()
        note = 'مرجع بانکی هنوز قابل تطبیق نیست.'
        with patch('core.providers.zibal.post', return_value=self.proof(attempt, status=2)) as provider:
            result = self.review_payment(attempt, 'review', staff, reason=note)
            self.assertEqual(result.status_code, 200, result.content)
            provider.assert_not_called()
            result = self.review_payment(attempt, 'approve', staff, amount_toman=10000, bank_reference='82751', reason=note)
            self.assertEqual(result.status_code, 409, result.content)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, 'unknown')
        self.assertFalse(WalletEntry.objects.exists())
        self.assertEqual(OperatorAudit.objects.get(action='review_gateway_payment').reason, note)
        proof = {'amount_toman': 10000, 'bank_reference': '82751', 'reason': 'تطبیق استعلام با گزارش پذیرنده'}
        with patch('core.providers.zibal.post', return_value=self.proof(attempt, refNumber='82751')), patch(
                'core.payment_review.OperatorAudit.objects.create', side_effect=IntegrityError):
            rejected = self.review_payment(attempt, 'approve', staff, **proof)
            self.assertEqual(rejected.status_code, 409, rejected.content)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, 'unknown')
        self.assertFalse(WalletEntry.objects.exists())
        self.assertFalse(FinancialEvent.objects.exists())
        with patch('core.providers.zibal.post', return_value=self.proof(attempt, refNumber='82751')) as provider:
            approved = self.review_payment(attempt, 'approve', staff, **proof)
            self.assertEqual(approved.status_code, 200, approved.content)
            self.assertEqual(self.review_payment(attempt, 'approve', staff, **proof).status_code, 200)
        self.assertEqual([call.args[1] for call in provider.call_args_list], ['/v1/inquiry'])
        self.assertEqual(WalletEntry.objects.filter(topup=attempt.wallet_topup).count(), 1)

    def test_staff_approval_reuses_settlement_completed_during_inquiry(self):
        from .providers.zarinpal import VerifiedPayment

        attempt = self.unknown_topup()
        staff = self.finance_client()

        def finish_during_inquiry(*args):
            self.assertEqual(args[1], '/v1/inquiry')
            with patch('core.wallet.verify_gateway', return_value=VerifiedPayment('82751')):
                verify_payment(attempt.pk)
            return self.proof(attempt, refNumber='82751')

        with patch('core.providers.zibal.post', side_effect=finish_during_inquiry):
            result = self.review_payment(attempt, 'approve', staff, amount_toman=10000, bank_reference='82751',
                                         reason='تطبیق استعلام با گزارش پذیرنده')
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()['status'], 'verified')
        self.assertEqual((WalletEntry.objects.count(), FinancialEvent.objects.count()), (1, 1))
        self.assertEqual(Account.objects.get(user=self.user).wallet_balance_toman, 10000)
        self.assertFalse(OperatorAudit.objects.filter(action='approve_gateway_payment').exists())

    def test_staff_review_cannot_use_live_attempts_in_demo_or_leak_unreadable_credentials(self):
        attempt = self.unknown_topup()
        staff = self.finance_client()
        with override_settings(DEMO_MODE=True), patch('core.providers.zibal.post') as provider:
            result = self.review_payment(attempt, 'recheck', staff)
            self.assertEqual(result.status_code, 404, result.content)
            row = self.post('/manage/records/payments', {}, staff).json()['rows'][0]
            self.assertIsNone(row['gateway_review'])
            provider.assert_not_called()
        with connection.cursor() as cursor:
            cursor.execute('UPDATE core_paymentattempt SET zibal_merchant = %s WHERE id = %s',
                           ['enc:v1:unreadable', PaymentAttempt._meta.pk.get_db_prep_value(attempt.pk, connection)])
        with patch('core.providers.zibal.post') as provider:
            note = self.review_payment(attempt, 'review', staff, reason='نیازمند بررسی دسترسی درگاه')
            self.assertEqual(note.status_code, 200, note.content)
            denied = self.review_payment(attempt, 'approve', staff, amount_toman=10000, bank_reference='82751',
                                         reason='نیازمند بررسی دسترسی درگاه')
            self.assertEqual(denied.status_code, 409, denied.content)
            self.assertEqual(denied.json()['error']['code'], 'payment_unconfirmed')
            provider.assert_not_called()
        self.assertFalse(WalletEntry.objects.exists())

    def test_wallet_callback_proof_and_retries_use_original_merchant(self):
        config = self.create_settings()
        key = uuid.uuid4()
        with patch('core.providers.zibal.post', return_value={'result': 100, 'trackId': TRACK}) as request:
            response = self.topup(key)
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(self.topup(key).json(), response.json())
        attempt = PaymentAttempt.objects.get()
        request.assert_called_once_with('https://gateway.zibal.ir', '/v1/request',
            {'merchant': MERCHANT, 'amount': 100000, 'callbackUrl': 'https://example.test' + CALLBACK,
             'description': 'خرید اعتبار', 'orderId': str(attempt.request_key)}, {'gateway.zibal.ir'})
        self.assertEqual(response.json()['redirect_url'], f'https://gateway.zibal.ir/start/{TRACK}')
        self.assertEqual(attempt.provider, 'zibal')
        config.merchant = 'Rotated_Merchant'
        config.save(update_fields=['merchant'])
        with patch('core.tasks.verify_provider_payment.delay') as task:
            callback = Client().get(CALLBACK, {'trackId': TRACK, 'success': 1, 'status': 2, 'orderId': 'other'})
            self.assertNotIn('topup=', callback['Location'])
            task.assert_not_called()
            callback = Client().get(CALLBACK, {'trackId': TRACK, 'success': 1, 'status': 2, 'orderId': attempt.request_key})
            self.assertTrue(callback['Location'].endswith('/payments/receipt?topup=' + response.json()['id']))
            task.assert_called_once_with(str(attempt.pk))
        self.assertFalse(WalletEntry.objects.exists())
        with patch('core.providers.zibal.post', side_effect=[{'result': 201}, self.proof(attempt, refNumber='82751')]) as request:
            verify_payment(attempt.pk)
            verify_payment(attempt.pk)
        self.assertEqual([call.args[1] for call in request.call_args_list], ['/v1/verify', '/v1/inquiry'])
        self.assertTrue(all(call.args[2] == {'merchant': MERCHANT, 'trackId': TRACK} for call in request.call_args_list))
        self.assertEqual((WalletEntry.objects.count(), FinancialEvent.objects.count()), (1, 1))
        self.assertEqual(Account.objects.get(user=self.user).wallet_balance_toman, 10000)
        detail = self.client.get('/api/v1/wallet/topups/' + response.json()['id']).json()
        self.assertEqual((detail['status'], detail['payment_reference']), ('credited', '82751'))

    def test_purchase_rejects_mismatched_amount_then_credits_once(self):
        self.create_settings()
        package = MessagePackage.objects.create(name='بستهٔ زیبال', message_count=3, price_toman=20000, active=True)
        with patch('core.providers.zibal.post', return_value={'result': 100, 'trackId': TRACK}):
            response = self.post('/credit-purchases', {'package_id': package.pk, 'package_revision': package.revision, 'payment_method': 'gateway',
                'wallet_consent': True, 'wallet_terms_version': WALLET_TERMS_VERSION},
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
        self.assertEqual(response.status_code, 200, response.content)
        attempt = PaymentAttempt.objects.get()
        with patch('core.providers.zibal.post', return_value=self.proof(attempt, amount=10)):
            verify_payment(attempt.pk)
        self.assertFalse(FinancialEvent.objects.exists())
        for invalid_reference in (True, '0', '1e4', ' 82751', '۱۲۳', '9223372036854775808'):
            with self.subTest(reference=invalid_reference):
                with patch('core.providers.zibal.post', return_value=self.proof(attempt, refNumber=invalid_reference)):
                    verify_payment(attempt.pk)
                self.assertFalse(FinancialEvent.objects.exists())
        with patch('core.providers.zibal.post', return_value=self.proof(attempt, refNumber='00082751')):
            verify_payment(attempt.pk)
            verify_payment(attempt.pk)
        self.assertEqual((CreditEntry.objects.count(), FinancialEvent.objects.count()), (1, 1))
        self.assertEqual(Account.objects.get(user=self.user).purchased_sends_remaining, 3)
        detail = self.client.get('/api/v1/credit-purchases/' + response.json()['id']).json()
        self.assertEqual((detail['status'], detail['payment_reference']), ('credited', '82751'))

    def test_cancelled_checkout_is_released_only_after_provider_confirmation(self):
        self.create_settings()
        with patch('core.providers.zibal.post', return_value={'result': 100, 'trackId': TRACK}):
            self.assertEqual(self.topup().status_code, 200)
        attempt = PaymentAttempt.objects.get()
        with patch('core.tasks.verify_provider_payment.delay'):
            Client().get(CALLBACK, {'trackId': TRACK, 'success': 0, 'status': 3})
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, 'pending')
        with patch('core.providers.zibal.post', side_effect=[
            {'result': 202}, self.proof(attempt, status=3, refNumber=None),
        ]):
            verify_payment(attempt.pk)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, 'failed')
        self.assertEqual(attempt.zibal_merchant, '')
        self.assertFalse(WalletEntry.objects.exists())
        with patch('core.providers.zibal.post', return_value={'result': 100, 'trackId': TRACK + 1}):
            self.assertEqual(self.topup().status_code, 200)

    def test_documented_request_rejection_allows_a_fresh_checkout(self):
        self.create_settings()
        with patch('core.providers.zibal.post', return_value={'result': 117}):
            self.assertEqual(self.topup().json()['status'], 'failed')
        with patch('core.providers.zibal.post', return_value={'result': 100, 'trackId': TRACK}):
            self.assertEqual(self.topup().json()['status'], 'pending')

    def test_retryable_card_failure_preserves_the_original_checkout(self):
        self.create_settings()
        with patch('core.providers.zibal.post', return_value={'result': 100, 'trackId': TRACK}):
            self.assertEqual(self.topup().status_code, 200)
        attempt = PaymentAttempt.objects.get()
        with patch('core.providers.zibal.post', side_effect=[
            {'result': 202}, self.proof(attempt, status=6, refNumber=None),
        ]):
            verify_payment(attempt.pk)
        attempt.refresh_from_db()
        self.assertEqual((attempt.status, attempt.zibal_merchant), ('pending', MERCHANT))
        self.assertFalse(WalletEntry.objects.exists())
        with patch('core.providers.zibal.post', return_value=self.proof(attempt)):
            verify_payment(attempt.pk)
        self.assertEqual(WalletEntry.objects.count(), 1)

    def test_verification_result_cannot_overwrite_a_newer_lease(self):
        self.create_settings()
        with patch('core.providers.zibal.post', return_value={'result': 100, 'trackId': TRACK}):
            self.assertEqual(self.topup().status_code, 200)
        attempt = PaymentAttempt.objects.get()

        def arrive_after_newer_check(*args):
            PaymentAttempt.objects.filter(pk=attempt.pk).update(status='failed', lease_until=None, zibal_merchant='')
            return self.proof(attempt)

        with patch('core.providers.zibal.post', side_effect=arrive_after_newer_check):
            verify_payment(attempt.pk)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, 'failed')
        self.assertFalse(WalletEntry.objects.exists())

    def test_uncertain_request_is_not_submitted_again(self):
        from .providers import ProviderUnknown
        self.create_settings()
        key = uuid.uuid4()
        with patch('core.providers.zibal.post', side_effect=ProviderUnknown) as request:
            self.assertEqual(self.topup(key).json()['status'], 'unknown')
            self.assertEqual(self.topup(key).json()['status'], 'unknown')
            self.assertEqual(self.topup().status_code, 409)
        request.assert_called_once()
        self.assertFalse(WalletEntry.objects.exists())

    def test_transport_gate_prevents_new_payments_after_provider_switch(self):
        from .providers import ProviderDisabled
        from .providers.http import endpoint
        from .providers.zibal import BASE, HOSTS
        self.assertEqual(endpoint(BASE, '/v1/request', HOSTS), BASE + '/v1/request')
        with override_settings(PAYMENT_BACKEND='zarinpal'):
            with self.assertRaises(ProviderDisabled):
                endpoint(BASE, '/v1/request', HOSTS)
            self.assertEqual(endpoint(BASE, '/v1/verify', HOSTS), BASE + '/v1/verify')
        with override_settings(PAYMENT_BACKEND='disabled'), self.assertRaises(ProviderDisabled):
            endpoint(BASE, '/v1/verify', HOSTS)

    @override_settings(ZIBAL_PUBLIC_WITH_GIFTS=True,
        PROVIDER_DAILY_BUDGET_UNLIMITED=True, PROVIDER_DAILY_BUDGET_RIAL=0, SMS_RECIPIENT_POLICY='all',
        PILOT_RECIPIENT_HASHES=set())
    def test_public_checkout_keeps_gifts_and_needs_no_phone_allowlist(self):
        self.create_settings()
        package = MessagePackage.objects.create(name='بستهٔ عمومی', message_count=3, price_toman=20000, active=True)
        request = {'package_id': package.pk, 'package_revision': package.revision, 'payment_method': 'gateway',
                   'wallet_consent': True, 'wallet_terms_version': WALLET_TERMS_VERSION}
        flags = self.client.get('/api/v1/bootstrap').json()
        self.assertTrue(flags['payment_options']['gateway_enabled'])
        self.assertTrue(flags['package_checkout_enabled'])
        with patch('core.providers.zibal.post', return_value={'result': 100, 'trackId': TRACK}):
            response = self.post('/credit-purchases', request, HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
        self.assertEqual(response.json()['status'], 'pending')

    @override_settings(ZIBAL_PUBLIC_WITH_GIFTS=True, SUPPORT_REPLY_SMS_DAILY_BUDGET_RIAL=2000,
        PROVIDER_DAILY_BUDGET_UNLIMITED=True, PROVIDER_DAILY_BUDGET_RIAL=0)
    def test_public_sms_is_unlimited_and_support_has_a_separate_budget(self):
        from .budget import observe_cost, reserve_cost
        from .models import SiteLimits, SpendBudget
        from .providers import ProviderDisabled
        SiteLimits.objects.update(provider_budget_unlimited=True)
        reserve_cost('gift:test', 'sms', 5000)
        first = reserve_cost('package:one', 'sms', 900)
        self.assertEqual(first.pk, reserve_cost('package:one', 'sms', 900).pk)
        reserve_cost('support:one', 'support', 1900)
        reserve_cost('package:two', 'sms', 4000)
        with self.assertRaisesRegex(ProviderDisabled, 'daily_budget_exhausted'):
            reserve_cost('support:exhausted', 'support', 200)
        reserve_cost('gift:again', 'sms', 1000)
        observe_cost('package:one', 850)
        self.assertEqual(SpendBudget.objects.get().reserved_rial, 12800)

    def test_test_merchant_never_activates_live_checkout(self):
        self.create_settings('zibal')
        with patch('core.providers.zibal.post') as provider:
            self.assertEqual(self.topup().status_code, 409)
        provider.assert_not_called()
        self.assertFalse(PaymentAttempt.objects.exists())

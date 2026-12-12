import uuid
from unittest.mock import patch

from django.test import Client, TestCase, override_settings

from . import tests as fixture
from .limits import defaults
from .models import Account, CreditEntry, CreditPurchase, MessagePackage, Outbox, SafetyControl


class PackageGiftTests(TestCase):
    post, authenticate = fixture.APITestCase.post, fixture.APITestCase.authenticate

    def setUp(self):
        fixture.APITestCase.setUp(self)
        self.buyer = self.authenticate(free_sends=None)
        self.recipient = Client()
        self.target = self.authenticate('09901234561', self.recipient, free_sends=None)
        self.other = Client()
        self.authenticate('09901234562', self.other, free_sends=None)
        SafetyControl.objects.update_or_create(pk=1, defaults={'halted': False})
        self.package = MessagePackage.objects.create(name='سه پیام هدیه', message_count=3, price_toman=1500, active=True)
        self.limits = defaults()
        self.limits.prepared_gifts_only = True
        self.limits.package_gifts_enabled = True
        self.limits.save()

    def purchase(self, key=None, **changes):
        data = {'package_id': self.package.pk, 'package_revision': self.package.revision,
                'recipient_phone': '09901234561', 'sender_name': 'سارا', 'allow_reply': True}
        return self.post('/package-gifts', data | changes, HTTP_IDEMPOTENCY_KEY=str(key or uuid.uuid4()))

    def balance(self, user):
        return Account.objects.get(user=user).demo_sends_remaining

    def test_paid_gift_credits_only_verified_recipient_after_acceptance(self):
        key = uuid.uuid4()
        first = self.purchase(key)
        self.assertEqual(first.status_code, 200, first.content)
        gift = first.json()['id']
        self.assertEqual(self.purchase(key).json()['id'], gift)
        self.assertEqual(self.purchase(key, recipient_phone='09901234562').status_code, 409)
        self.assertEqual(CreditPurchase.objects.count(), 1)
        self.assertEqual((self.balance(self.buyer), self.balance(self.target)), (0, 0))
        self.assertFalse(CreditEntry.objects.exists())
        self.assertFalse(Outbox.objects.exists())
        gifts = self.recipient.get('/api/v1/package-gifts').json()['received']
        self.assertEqual([(item['id'], item['sender_name'], item['status']) for item in gifts], [(gift, 'سارا', 'ready')])
        self.assertIsNone(gifts[0]['reply_url'])
        self.assertEqual(self.post(f'/package-gifts/{gift}/accept', {}, self.other).status_code, 404)
        for _ in range(2):
            accepted = self.post(f'/package-gifts/{gift}/accept', {}, self.recipient)
            self.assertEqual(accepted.status_code, 200, accepted.content)
            self.assertEqual(accepted.json()['status'], 'accepted')
        sent = self.client.get('/api/v1/package-gifts').json()['sent'][0]
        self.assertEqual(sent['status'], 'ready')
        self.assertNotIn('recipient_phone', sent)
        self.assertEqual((self.balance(self.buyer), self.balance(self.target)), (0, 3))
        self.assertEqual(CreditEntry.objects.get().account.user_id, self.target.pk)
        token = accepted.json()['reply_url'].split('#')[1]
        resolve = self.post('/personal-share/resolve', {'share_token': token}, self.recipient)
        self.assertEqual(resolve.json(), {'recipient_masked': 'فرستندهٔ هدیه', 'kind': 'gift'})
        self.assertEqual(self.post('/personal-share/resolve', {'share_token': token}, self.other).status_code, 404)
        self.assertFalse(Outbox.objects.exists())
        quote = self.post('/messages/preview', {
            'share_token': token, 'category': 'appreciation', 'text': 'از همراهی‌ات ممنونم!',
        }, self.recipient)
        self.assertEqual(quote.status_code, 200, quote.content)
        message = self.post('/orders', {
            'preview_id': quote.json()['preview_id'], 'terms_version': quote.json()['terms_version'], 'consent': True,
        }, self.recipient, HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
        self.assertEqual(message.status_code, 200, message.content)
        stored = self.recipient.get('/api/v1/orders/' + message.json()['id']).json()
        for item in (message.json(), stored):
            self.assertEqual(item['recipient_masked'], 'فرستندهٔ هدیه')
            self.assertEqual(item['recipient_phone'], '')

    def test_acceptance_preserves_choice_and_wallet_debit(self):
        from .payment_options import WALLET_TERMS_VERSION

        self.limits.wallet_enabled = True
        self.limits.save()
        Account.objects.filter(user=self.buyer).update(demo_wallet_balance_toman=5000)
        first = self.purchase(payment_method='wallet', wallet_consent=True, wallet_terms_version=WALLET_TERMS_VERSION,
                              sender_name='', allow_reply=False)
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(Account.objects.get(user=self.buyer).demo_wallet_balance_toman, 3500)
        result = self.post(f"/package-gifts/{first.json()['id']}/accept", {}, self.recipient).json()
        self.assertIsNone(result['reply_url'])
        self.assertEqual(self.balance(self.target), 3)

    def test_gift_checkout_switch_does_not_cancel_funded_gifts(self):
        first = self.purchase()
        self.assertEqual(first.status_code, 200, first.content)
        self.limits.package_gifts_enabled = False
        self.limits.save()
        self.assertEqual(self.purchase().status_code, 409)
        self.assertEqual(self.post(f"/package-gifts/{first.json()['id']}/accept", {}, self.recipient).status_code, 200)

    def test_seeded_gift_price_is_separate_from_self_purchase(self):
        package = MessagePackage.objects.get(gift_only=True, name='بستهٔ هدیهٔ ۳ پیامی')
        published = self.client.get('/api/v1/package-gifts').json()['packages']
        self.assertIn((package.pk, 15000, 3), [(item['id'], item['price_toman'], item['message_count']) for item in published])
        result = self.post('/credit-purchases', {'package_id': package.pk, 'package_revision': package.revision},
                           HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
        self.assertEqual(result.status_code, 409)

    @override_settings(PREPARED_GIFTS_DEFAULT=True)
    def test_default_prepared_gift_policy_without_saved_settings(self):
        self.limits.delete()
        bootstrap = self.client.get('/api/v1/bootstrap').json()
        self.assertTrue(bootstrap['prepared_gifts_only'])
        self.assertEqual(bootstrap['prepared_gifts_remaining'], 1)

    @override_settings(DEMO_MODE=False, PAYMENT_BACKEND='zarinpal', PROVIDER_ENVIRONMENT='live',
        PROVIDER_NETWORK_MODE='external', LIVE_PROVIDERS_ENABLED=True, SMS_BACKEND='kavenegar',
        PROVIDER_CONTRACT_APPROVED=True, REFUND_PROCESS_APPROVED=True, SMS_RECIPIENT_POLICY='all',
        PACKAGE_GIFT_SMS_ENABLED=True, PACKAGE_GIFT_SMS_DAILY_BUDGET_RIAL=600)
    def test_live_notice_follows_verified_payment_and_never_resends_unknown(self):
        from .models import PackageGift, PaymentAttempt, SpendReservation
        from .package_gift_delivery import submit
        from .packages import verify_purchase
        from .payment_options import WALLET_TERMS_VERSION
        from .providers import ProviderUnknown
        from .providers.zarinpal import PaymentRequest, VerifiedPayment

        self.limits.wallet_enabled = self.limits.gateway_enabled = True
        self.limits.otp_max_cost_rial = 200
        self.limits.sms_max_cost_rial = 200
        self.limits.provider_daily_budget_rial = 2000
        self.limits.sending_window_enabled = False
        self.limits.save()
        authority = 'A' + 'x'*20
        with patch('core.payment_options.gateway_problem', return_value=''), patch(
                'core.providers.zarinpal.Zarinpal.request', return_value=PaymentRequest(
                    authority, 'https://www.zarinpal.com/pg/StartPay/' + authority)):
            paid = self.purchase(wallet_consent=True, wallet_terms_version=WALLET_TERMS_VERSION)
        self.assertEqual(paid.status_code, 200, paid.content)
        self.assertEqual(paid.json()['status'], 'unpaid')
        self.assertEqual(self.recipient.get('/api/v1/package-gifts').json()['received'], [])
        gift = PackageGift.objects.get()
        self.assertEqual(gift.notice_status, 'waiting')
        with patch('core.providers.zarinpal.Zarinpal.verify', return_value=VerifiedPayment('12345')) as verify, patch(
                'core.tasks.deliver_package_gift.delay') as enqueue:
            with self.captureOnCommitCallbacks(execute=True):
                attempt = PaymentAttempt.objects.get()
                verify_purchase(attempt.pk)
                verify_purchase(attempt.pk)
            verify.assert_called_once()
            enqueue.assert_called_once_with(str(gift.pk))
        self.assertEqual(self.recipient.get('/api/v1/package-gifts').json()['received'][0]['status'], 'ready')
        with patch('core.package_gift_delivery.Kavenegar.submit', side_effect=ProviderUnknown('transport')) as send:
            submit(gift.pk)
            submit(gift.pk)
            send.assert_called_once()
            self.assertIn('سارا برایت بستهٔ پیام هدیه خریده.', send.call_args.kwargs['text'])
            self.assertIn('بعد از پذیرش می‌تونی جواب بدی.', send.call_args.kwargs['text'])
            self.assertIn('/preferences', send.call_args.kwargs['text'])
        gift.refresh_from_db()
        self.assertEqual((gift.notice_status, gift.recipient_phone), ('unknown', ''))
        self.assertEqual(SpendReservation.objects.get(kind='package_gift').amount_rial, 200)
        self.assertFalse(CreditEntry.objects.exists())

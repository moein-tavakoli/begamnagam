import uuid
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from . import models as m
from .privacy import digest, encrypt
from .gapgpt import GapGPTRejected
from .providers import ProviderUnknown
from .providers.kavenegar import SMSResult


@override_settings(DEMO_MODE=True, SMS_BACKEND='console', SENDING_WINDOW_ENABLED=False)
class AdminBroadcastTests(TestCase):
    path = '/api/v1/manage/sms-broadcasts'
    text = 'سلام، اگر برای شروع پرسشی داری، از پشتیبانی کمک بگیر.'

    def setUp(self):
        cache.clear()
        self.staff = get_user_model().objects.create_superuser('broadcast-admin')
        self.client.force_login(self.staff)
        m.SafetyControl.objects.update_or_create(pk=1, defaults={'halted': False})
        self.member = self.account(1)

    def account(self, number, **fields):
        phone = f'09901234{number:03}'
        user = get_user_model().objects.create_user(f'broadcast-member-{number}')
        return m.Account.objects.create(user=user, phone_hash=digest(phone), phone_cipher=encrypt(phone), **fields)

    def order(self, account, status, *, environment='demo'):
        preview = m.Preview.objects.create(owner=account.user, expires_at=timezone.now(), price_toman=0)
        order = m.Order.objects.create(owner=account.user, preview=preview, status=status,
            idempotency_key=uuid.uuid4(), amount_toman=0, is_free=True, payment_mode='free')
        if environment:
            m.MessageDelivery.objects.create(order=order, environment=environment,
                provider='demo' if environment=='demo' else 'kavenegar', status='not_ready')
        return order

    def preview(self, group='all', message=None):
        return self.client.post(self.path+'/preview', {'group': group, 'message': self.text if message is None else message},
            content_type='application/json')

    def confirm(self, token, *, group='all', message=None):
        return self.client.post(self.path, {'group': group, 'message': self.text if message is None else message,
            'token': token}, content_type='application/json')

    def test_lists_distinct_segments_eligible_counts_and_editable_defaults(self):
        attempted = self.account(2)
        self.order(attempted, 'failed')
        self.order(self.account(3), 'delivered_demo')
        self.order(self.account(4), 'awaiting_payment', environment=None)
        excluded = self.account(5)
        m.RecipientState.objects.create(phone_hash=excluded.phone_hash, blocked=True)
        self.account(6, suspended=True)
        self.account(7, deletion_requested_at=timezone.now())
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200)
        report = response.json()
        self.assertEqual(report['mode'], 'demo')
        self.assertEqual({group['key']: group['recipient_count'] for group in report['groups']},
            {'all': 4, 'no_successful_send': 3, 'no_send_request': 1})
        self.assertEqual(len({group['default_message'] for group in report['groups']}), 3)
        for group in report['groups']:
            self.assertEqual(self.preview(group['key'], group['default_message']).status_code, 200)
        self.assertNotIn(excluded.phone_hash, response.content.decode())

    def test_permission_and_csrf_are_required(self):
        self.assertEqual(Client().get(self.path).status_code, 401)
        staff = get_user_model().objects.create_user('restricted-staff', is_staff=True)
        stranger = Client()
        stranger.force_login(staff)
        self.assertEqual(stranger.get(self.path).status_code, 403)
        permission = Permission.objects.get(content_type__app_label='core', codename='send_admin_sms')
        staff.user_permissions.add(permission)
        self.assertEqual(stranger.get(self.path).status_code, 200)
        guarded = Client(enforce_csrf_checks=True)
        guarded.force_login(self.staff)
        self.assertEqual(guarded.post(self.path+'/preview', {}).status_code, 403)

    @override_settings(DEMO_MODE=False, SMS_RECIPIENT_POLICY='all', ADMIN_SMS_ENABLED=False)
    def test_disabled_delivery_still_previews_edited_messages_without_issuing_send_tokens(self):
        groups = self.client.get(self.path).json()['groups']
        with patch('core.admin_broadcasts.reserve_review') as reserve, patch('core.admin_broadcasts.review_admin_notice') as review:
            for group in groups:
                result = self.preview(group['key'], self.text)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json()['mode'], 'disabled')
                self.assertEqual(result.json()['recipient_count'], 1)
                self.assertIn(self.text, result.json()['message'])
                self.assertIsNone(result.json()['token'])
            reserve.assert_not_called()
            review.assert_not_called()
        self.assertEqual(self.confirm(None).status_code, 409)
        self.assertFalse(m.AdminSMSBroadcast.objects.exists())
        self.assertFalse(m.AdminSMSDelivery.objects.exists())

    def test_empty_audience_can_preview_without_a_send_token(self):
        m.RecipientState.objects.create(phone_hash=self.member.phone_hash, blocked=True)
        result = self.preview()
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()['recipient_count'], 0)
        self.assertIsNone(result.json()['token'])

    def test_enqueue_seals_preview_recipient_set_and_same_token_is_idempotent(self):
        review = self.preview()
        self.assertEqual(review.status_code, 200)
        preview = review.json()
        self.assertIn(self.text, preview['message'])
        self.assertIn('/preferences', preview['message'])
        self.assertEqual(preview['recipient_count'], 1)
        self.assertFalse(m.AdminSMSBroadcast.objects.exists())
        self.assertEqual(self.confirm(preview['token'], message='سلام، متن بعد از پیش‌نمایش عوض شد.').status_code, 409)
        self.account(2)
        self.assertEqual(self.confirm(preview['token']).status_code, 409)
        new_review = self.preview().json()
        first = self.confirm(new_review['token'])
        second = self.confirm(new_review['token'])
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.json(), first.json())
        self.assertEqual(first.json()['broadcast']['recipient_count'], 2)
        self.assertEqual(m.AdminSMSBroadcast.objects.count(), 1)
        self.assertEqual(m.AdminSMSDelivery.objects.count(), 2)
        self.assertEqual(m.OperatorAudit.objects.filter(action='queue_admin_sms').count(), 1)

    def test_expired_confirmation_recovers_committed_campaign_without_creating_another(self):
        queued = self.preview().json()['token']
        unconfirmed = self.preview().json()['token']
        existing = self.confirm(queued).json()
        with patch('core.admin_broadcasts.PREVIEW_SECONDS', -1), override_settings(APP_BASE_URL='https://alternate.local'):
            self.assertEqual(self.confirm(queued).json(), existing)
            self.assertEqual(self.confirm(unconfirmed).status_code, 409)
        self.assertEqual(m.AdminSMSBroadcast.objects.count(), 1)

    def test_worker_checks_new_opt_out_and_never_uses_live_provider_in_demo(self):
        from .admin_sms_delivery import submit

        review = self.preview().json()
        self.confirm(review['token'])
        item = m.AdminSMSDelivery.objects.get()
        m.RecipientState.objects.create(phone_hash=self.member.phone_hash, blocked=True)
        with patch('core.admin_sms_delivery.Kavenegar') as provider:
            submit(item.pk)
            submit(item.pk)
        item.refresh_from_db()
        self.assertEqual(item.status, 'suppressed')
        provider.assert_not_called()

    def test_worker_rechecks_audience_and_demo_success_preserves_gift_credit(self):
        from .admin_sms_delivery import submit

        self.account(2)
        preview = self.preview('no_send_request').json()
        self.confirm(preview['token'], group='no_send_request')
        self.order(self.member, 'awaiting_payment', environment=None)
        first, second = m.AdminSMSDelivery.objects.order_by('recipient_id')
        with patch('core.admin_sms_delivery.Kavenegar') as provider:
            submit(first.pk)
            submit(second.pk)
        provider.assert_not_called()
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((first.status, second.status), ('suppressed', 'delivered_demo'))
        self.assertEqual(m.Account.objects.get(pk=self.member.pk).free_sends_remaining, 3)
        self.assertFalse(m.SpendReservation.objects.exists())

    @override_settings(RECIPIENT_COOLDOWN_HOURS=1)
    def test_distinct_campaigns_obey_shared_recipient_cooldown(self):
        from .admin_sms_delivery import submit
        from .limits import recipient_next_allowed

        for _ in range(2):
            self.confirm(self.preview().json()['token'])
        first, second = m.AdminSMSDelivery.objects.order_by('pk')
        submit(first.pk)
        submit(second.pk)
        first.refresh_from_db()
        second.refresh_from_db()
        state = m.RecipientState.objects.get(phone_hash=self.member.phone_hash)
        self.assertEqual(first.status, 'delivered_demo')
        self.assertEqual(second.status, 'pending')
        self.assertEqual(second.last_error_code, 'recipient_cooldown')
        self.assertEqual(second.available_at, first.submission_claimed_at + timedelta(hours=1))
        self.assertEqual(recipient_next_allowed(state, timezone.now()), second.available_at)

    def test_publication_lease_prevents_queue_duplicates_and_retries_broker_failure(self):
        from .admin_sms_delivery import publish_due

        self.confirm(self.preview().json()['token'])
        item = m.AdminSMSDelivery.objects.get()
        with patch('core.tasks.deliver_admin_sms.delay', side_effect=[RuntimeError('test broker'), None]) as publish:
            publish_due()
            publish_due()
            publish_due()
        self.assertEqual([call.args for call in publish.call_args_list], [(item.pk,), (item.pk,)])
        self.assertEqual(m.AdminSMSDelivery.objects.get().status, 'pending')

    @override_settings(DEMO_MODE=False, SMS_BACKEND='kavenegar', ADMIN_SMS_ENABLED=True,
        ADMIN_SMS_DAILY_BUDGET_UNLIMITED=True, ADMIN_SMS_DAILY_BUDGET_RIAL=0, SMS_MAX_COST_RIAL=200,
        PROVIDER_DAILY_BUDGET_UNLIMITED=True, PROVIDER_NETWORK_MODE='external', PROVIDER_ENVIRONMENT='live',
        LIVE_PROVIDERS_ENABLED=True, SMS_RECIPIENT_POLICY='all', KAVENEGAR_API_KEY='isolated-key')
    def test_unlimited_admin_sms_still_reserves_cost_per_recipient(self):
        from .admin_sms_delivery import submit

        self.account(2)
        self.assertEqual(self.client.get(self.path).json()['mode'], 'live')
        with override_settings(SMS_MAX_COST_RIAL=0):
            self.assertEqual(self.client.get(self.path).json()['mode'], 'disabled')
        with patch('core.admin_broadcasts.reserve_review'), patch('core.admin_broadcasts.review_admin_notice'):
            preview = self.preview().json()
        self.assertEqual(self.confirm(preview['token']).status_code, 200)
        with patch('core.admin_sms_delivery.Kavenegar.submit', return_value=SMSResult('accepted', '123', 90)) as send:
            for item in m.AdminSMSDelivery.objects.order_by('pk'):
                submit(item.pk)
        self.assertEqual(send.call_count, 2)
        charges = m.SpendReservation.objects.filter(kind='admin_sms', amount_rial=200, actual_rial=90)
        self.assertEqual(charges.count(), 2)
        self.assertEqual(m.SpendBudget.objects.get().reserved_rial, 400)

    @override_settings(DEMO_MODE=False, SMS_BACKEND='kavenegar', ADMIN_SMS_ENABLED=True,
        ADMIN_SMS_DAILY_BUDGET_RIAL=200, SMS_MAX_COST_RIAL=200, PROVIDER_DAILY_BUDGET_UNLIMITED=True,
        PROVIDER_NETWORK_MODE='external', PROVIDER_ENVIRONMENT='live', LIVE_PROVIDERS_ENABLED=True,
        SMS_RECIPIENT_POLICY='all', KAVENEGAR_API_KEY='isolated-key')
    def test_live_edit_needs_independent_review_and_unknown_send_is_never_replayed(self):
        from .admin_sms_delivery import reconcile_due, submit

        self.account(2)
        with patch('core.admin_broadcasts.reserve_review') as reserve:
            with patch('core.admin_broadcasts.review_admin_notice', side_effect=GapGPTRejected('review_unsafe')):
                self.assertEqual(self.preview().status_code, 422)
            with patch('core.admin_broadcasts.review_admin_notice') as review_notice:
                preview = self.preview().json()
                review_notice.assert_called_once()
                self.assertEqual(review_notice.call_args.args[0], self.text)
            self.assertEqual(reserve.call_count, 2)
        self.assertEqual(self.confirm(preview['token']).status_code, 200)
        first, second = m.AdminSMSDelivery.objects.order_by('recipient_id')
        with patch('core.admin_sms_delivery.Kavenegar.submit', side_effect=ProviderUnknown('transport_or_format')) as send:
            submit(first.pk)
            submit(first.pk)
            submit(second.pk)
        send.assert_called_once_with(phone='09901234001', text=preview['message'], local_id=first.local_id)
        second.refresh_from_db()
        self.assertEqual(second.status, 'suppressed')
        m.AdminSMSDelivery.objects.filter(pk=first.pk).update(checked_at=timezone.now() - timedelta(minutes=6))
        with patch('core.admin_sms_delivery.Kavenegar.status', return_value=SMSResult('delivered', '123', 90)) as status:
            reconcile_due()
        status.assert_called_once_with(local_id=first.local_id, message_id='')
        first.refresh_from_db()
        self.assertEqual(first.status, 'delivered')
        self.assertEqual(m.SpendReservation.objects.get(kind='admin_sms').actual_rial, 90)

    @override_settings(DEMO_MODE=False, SMS_BACKEND='kavenegar', ADMIN_SMS_ENABLED=True,
        ADMIN_SMS_DAILY_BUDGET_RIAL=200, SMS_MAX_COST_RIAL=200, PROVIDER_DAILY_BUDGET_UNLIMITED=True,
        PROVIDER_NETWORK_MODE='external', PROVIDER_ENVIRONMENT='live', LIVE_PROVIDERS_ENABLED=True,
        SMS_RECIPIENT_POLICY='all', KAVENEGAR_API_KEY='isolated-key')
    def test_final_dispatch_checks_revoked_operator_after_waiting_for_dispatch_lock(self):
        from .admin_broadcasts import GROUPS
        from .admin_sms_delivery import submit
        from .budget import lock_dispatch_control

        default = GROUPS['all'][2]
        self.confirm(self.preview(message=default).json()['token'], message=default)
        item = m.AdminSMSDelivery.objects.get()

        def lock_after_revocation():
            get_user_model().objects.filter(pk=self.staff.pk).update(is_staff=False)
            return lock_dispatch_control()

        with patch('core.admin_sms_delivery.lock_dispatch_control', side_effect=lock_after_revocation), \
                patch('core.admin_sms_delivery.Kavenegar') as provider:
            submit(item.pk)
        item.refresh_from_db()
        self.assertEqual(item.last_error_code, 'operator_unavailable')
        provider.assert_not_called()

    def test_turning_off_delivery_rejects_an_existing_send_token(self):
        token = self.preview().json()['token']
        with override_settings(SMS_BACKEND='disabled'):
            self.assertEqual(self.client.get(self.path).json()['mode'], 'disabled')
            result = self.confirm(token)
        self.assertEqual(result.status_code, 409)
        self.assertEqual(result.json()['error']['code'], 'admin_sms_disabled')
        self.assertFalse(m.AdminSMSBroadcast.objects.exists())

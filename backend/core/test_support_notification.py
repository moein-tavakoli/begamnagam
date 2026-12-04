import uuid
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from .models import Account, RecipientState, SafetyControl, SpendReservation, SupportConversation
from .providers import ProviderUnknown
from .providers.kavenegar import SMSResult
from .test_support import SupportFixture


@override_settings(
    SUPPORT_REPLY_SMS_ENABLED=True, DEMO_MODE=False, SMS_BACKEND='kavenegar',
    PROVIDER_NETWORK_MODE='external', PROVIDER_ENVIRONMENT='live', LIVE_PROVIDERS_ENABLED=True,
    SMS_RECIPIENT_POLICY='all', APP_BASE_URL='https://begamnagam.ir',
    PROVIDER_DAILY_BUDGET_RIAL=15000, SMS_MAX_COST_RIAL=700, SENDING_WINDOW_ENABLED=False,
)
class SupportNotificationTests(SupportFixture, TestCase):
    def setUp(self):
        # The fixture creates a verified account with demo OTP before exercising
        # the same support routes in a live-settings test with a mocked adapter.
        with override_settings(DEMO_MODE=True, OTP_BACKEND='demo', SMS_BACKEND='console',
                               PROVIDER_NETWORK_MODE='disabled', PROVIDER_ENVIRONMENT='sandbox',
                               LIVE_PROVIDERS_ENABLED=False):
            super().setUp()
        SafetyControl.objects.update_or_create(pk=1, defaults={'halted': False})
        self.send()
        self.thread = SupportConversation.objects.get(account__user=self.user)

    def test_staff_reply_publishes_once_and_duplicate_post_reuses_notice(self):
        from .models import SupportReplyNotice

        self.assertFalse(SupportReplyNotice.objects.exists())
        key = str(uuid.uuid4())
        path = f'/manage/support/{self.thread.pk}/messages'
        with patch('core.tasks.deliver_support_reply.delay') as publish:
            with self.captureOnCommitCallbacks(execute=True):
                first = self.post(path, {'text': 'پاسخ خصوصی', 'reply_to_sequence': 1},
                                  self.staff, HTTP_IDEMPOTENCY_KEY=key)
                duplicate = self.post(path, {'text': 'پاسخ خصوصی', 'reply_to_sequence': 1},
                                      self.staff, HTTP_IDEMPOTENCY_KEY=key)
                publish.assert_not_called()
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(duplicate.status_code, 200, duplicate.content)
        self.assertEqual(first.json()['message']['id'], duplicate.json()['message']['id'])
        notice = SupportReplyNotice.objects.get()
        self.assertEqual(str(notice.reply_id), first.json()['message']['id'])
        publish.assert_called_once_with(str(notice.pk))

    def test_worker_sends_fixed_text_once_and_records_cost_without_using_credit(self):
        from .models import SupportReplyNotice
        from .support_notification import submit

        reply = self.reply(self.thread, text='متن خصوصی پشتیبانی')
        notice = SupportReplyNotice.objects.get(reply_id=reply['message']['id'])
        with patch('core.support_notification.Kavenegar.submit', return_value=SMSResult('accepted', '1234', 500)) as send:
            submit(notice.pk)
            submit(notice.pk)
        send.assert_called_once_with(
            phone='09123456789', text='پشتیبانی بگم نگم به پیامت پاسخ داد.\nhttps://begamnagam.ir',
            local_id=notice.local_id,
        )
        self.assertEqual(SpendReservation.objects.get(kind='support').actual_rial, 500)
        notice.refresh_from_db()
        self.assertEqual(notice.status, 'accepted')
        self.assertEqual(Account.objects.get(user=self.user).free_sends_remaining, 3)

    def test_opt_out_and_account_deletion_suppress_pending_sms(self):
        from .models import SupportReplyNotice
        from .support_notification import submit

        reply = self.reply(self.thread)
        account = Account.objects.get(user=self.user)
        notice = SupportReplyNotice.objects.get(reply_id=reply['message']['id'])
        RecipientState.objects.update_or_create(phone_hash=account.phone_hash, defaults={'blocked': True})
        with patch('core.support_notification.Kavenegar.submit') as send:
            submit(notice.pk)
        send.assert_not_called()
        notice.refresh_from_db()
        self.assertEqual(notice.status, 'suppressed')
        self.assertFalse(SpendReservation.objects.exists())

        RecipientState.objects.filter(phone_hash=account.phone_hash).update(blocked=False)
        reply = self.reply(self.thread)
        Account.objects.filter(pk=account.pk).update(deletion_requested_at=timezone.now())
        with patch('core.support_notification.Kavenegar.submit') as send:
            submit(SupportReplyNotice.objects.get(reply_id=reply['message']['id']).pk)
        send.assert_not_called()
        self.assertEqual(SupportReplyNotice.objects.get(reply_id=reply['message']['id']).status, 'suppressed')

    def test_uncertain_provider_never_resubmits_and_can_reconcile(self):
        from .models import SupportReplyNotice
        from .support_notification import reconcile, submit

        reply = self.reply(self.thread)
        ident = SupportReplyNotice.objects.get(reply_id=reply['message']['id']).pk
        with patch('core.support_notification.Kavenegar.submit', side_effect=ProviderUnknown('transport_or_format')) as send:
            submit(ident)
            submit(ident)
        send.assert_called_once()
        notice = SupportReplyNotice.objects.get(pk=ident)
        self.assertEqual(notice.status, 'unknown')
        self.assertEqual(SpendReservation.objects.filter(kind='support').count(), 1)
        SupportReplyNotice.objects.filter(pk=ident).update(checked_at=timezone.now()-timedelta(minutes=6))
        with patch('core.support_notification.Kavenegar.status', return_value=SMSResult('delivered', '1234', 500)) as lookup:
            reconcile(ident)
        lookup.assert_called_once_with(local_id=notice.local_id, message_id='')
        notice.refresh_from_db()
        self.assertEqual(notice.status, 'delivered')
        self.assertEqual(SpendReservation.objects.get(kind='support').actual_rial, 500)

    def test_notice_deferred_over_twelve_hours_remains_reconcilable_after_submission(self):
        from .models import SupportReplyNotice
        from .support_notification import reconcile_due, submit

        reply = self.reply(self.thread)
        notice = SupportReplyNotice.objects.get(reply_id=reply['message']['id'])
        submitted_at = timezone.now()
        SupportReplyNotice.objects.filter(pk=notice.pk).update(created_at=submitted_at - timedelta(hours=13))
        with patch('core.support_notification.timezone.now', return_value=submitted_at):
            with patch('core.support_notification.Kavenegar.submit', return_value=SMSResult('accepted', '1234', 500)):
                submit(notice.pk)

        later = submitted_at + timedelta(minutes=6)
        with patch('core.support_notification.timezone.now', return_value=later):
            with patch('core.support_notification.Kavenegar.status', return_value=SMSResult('delivered', '1234', 500)) as lookup:
                reconcile_due()
        lookup.assert_called_once_with(local_id=notice.local_id, message_id='1234')
        notice.refresh_from_db()
        self.assertEqual(notice.status, 'delivered')
        self.assertEqual(notice.submission_claimed_at, submitted_at)

    @override_settings(PROVIDER_DAILY_BUDGET_RIAL=500)
    def test_budget_limit_blocks_sms_without_losing_the_reply(self):
        from .models import SupportReplyNotice
        from .support_notification import submit

        reply = self.reply(self.thread)
        notice = SupportReplyNotice.objects.get(reply_id=reply['message']['id'])
        with patch('core.support_notification.Kavenegar.submit') as send:
            submit(notice.pk)
        send.assert_not_called()
        notice.refresh_from_db()
        self.assertEqual(notice.status, 'suppressed')
        self.assertEqual(notice.last_error_code, 'provider_budget_unavailable')
        self.assertEqual(self.client.get('/api/v1/support/messages').json()['messages'][-1]['id'],
                         reply['message']['id'])

    @override_settings(SUPPORT_REPLY_SMS_ENABLED=False)
    def test_disabled_feature_does_not_queue_or_replay_prior_replies(self):
        from .models import SupportReplyNotice

        self.reply(self.thread)
        self.assertFalse(SupportReplyNotice.objects.exists())
        with override_settings(SUPPORT_REPLY_SMS_ENABLED=True):
            from .support_notification import publish_due
            with patch('core.tasks.deliver_support_reply.delay') as send:
                publish_due()
        send.assert_not_called()

    def test_publisher_recovers_queued_notice_in_existing_beat_task(self):
        from .models import SupportReplyNotice
        from .tasks import reconcile_outbox

        with patch('core.tasks.deliver_support_reply.delay', side_effect=OSError):
            with self.captureOnCommitCallbacks(execute=True):
                reply = self.reply(self.thread)
        with patch('core.tasks.deliver_support_reply.delay') as send:
            reconcile_outbox()
        send.assert_called_once_with(str(SupportReplyNotice.objects.get(reply_id=reply['message']['id']).pk))

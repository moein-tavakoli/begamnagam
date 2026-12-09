import json
import uuid
from datetime import timedelta
from unittest.mock import patch
from django.core.cache import cache
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from . import tests as legacy
from .freeform import reserve, validate_preview, validate_order
from .models import Account, Preview, Order, Outbox, RewriteBudget, RewriteUsage, SafetyControl, ModerationAudit
from .moderation import ModerationRejected
from .gapgpt import GapGPTRejected, GapGPTUnavailable
from .privacy import digest, encrypt, mask
from .services import APIError
from .sms import MAX_REWRITE_BODY_UNITS

BODY = 'لطفاً پولی را که قرض گرفته‌اید، در زمان توافق‌شده برگردانید. از توجهتان ممنونم.'


@override_settings(AI_MODE='gapgpt', GAPGPT_API_KEY='synthetic-key', GAPGPT_MODEL='synthetic-model',
    GAPGPT_DAILY_REQUEST_LIMIT=20, GAPGPT_USER_DAILY_LIMIT=5, APP_BASE_URL='https://begamnagam.ir')
class FreeformTests(TestCase):
    post, authenticate = legacy.APITestCase.post, legacy.APITestCase.authenticate

    def setUp(self):
        cache.clear()
        self.client = Client()
        self.user = self.authenticate(free_sends=None)
        SafetyControl.objects.update_or_create(pk=1, defaults={'halted':False})

    def quote(self, text='احمق پولی که قرض گرفتی را به موقع برگردان', category='', phone='09901234567'):
        return self.post('/messages/preview', {'text':text, 'category':category, 'recipient_phone':phone})

    def make_order(self, quote):
        return self.post('/orders', {'preview_id':quote['preview_id'], 'recipient_phone':'09901234567',
            'consent':True, 'terms_version':quote['terms_version']}, HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))

    def test_freeform_filters_model_input_and_keeps_approved_sms_separate_from_private_original(self):
        with patch('core.gapgpt.rewrite_message', return_value=BODY) as model:
            result = self.quote(category='parking')
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(model.call_args.args[0], 'پولی که قرض گرفتی را به موقع برگردان')
        self.assertIs(model.call_args.kwargs['preview'], True)
        quote, preview = result.json(), Preview.objects.get()
        self.assertEqual(quote['moderation_mode'], 'gapgpt')
        self.assertEqual(quote['rewritten_text'], BODY)
        self.assertEqual(preview.category, 'custom')
        self.assertEqual(preview.text, '')
        self.assertEqual(preview.generated_body, BODY)
        self.assertEqual(len(preview.review_signature), 64)
        self.assertTrue(quote['full_sms'].startswith('نمیدونم بهت بگم یا نگم؟\n'+BODY+'\n'))
        self.assertLessEqual(quote['sms_segments'], 3)
        with connection.cursor() as cursor:
            cursor.execute('SELECT generated_body FROM core_preview')
            self.assertTrue(cursor.fetchone()[0].startswith('enc:v1:'))
        self.assertEqual(RewriteBudget.objects.get().reserved_requests, 1)
        self.assertEqual(Account.objects.get(user=self.user).free_sends_remaining, 3)
        validate_preview(preview, recipient_hash=digest('09901234567'))

    def test_restricted_gift_uses_catalog_template_even_with_freeform_enabled(self):
        from .limits import defaults
        from .models import MessageExample

        limits = defaults()
        limits.prepared_gifts_only = True
        limits.save()
        example = MessageExample.objects.filter(topic='appreciation', active=True, group__active=True).first()
        data = {'category': example.topic, 'text': example.text, 'recipient_phone': '09901234567',
                'source_mode': 'suggestion'}
        with patch('core.gapgpt.rewrite_message', return_value=BODY) as model:
            prepared = self.post('/messages/preview', data).json()
            self.assertTrue(prepared['is_free'])
            self.assertEqual(prepared['moderation_mode'], 'template')
            model.assert_not_called()
            edited = self.post('/messages/preview', {**data, 'text': 'سلام، بابت کمک امروز ازت ممنونم.'}).json()
        model.assert_called_once()
        self.assertFalse(edited['is_free'])
        self.assertEqual(edited['credit_requirement'], 'personal_message')
        self.assertEqual(edited['moderation_mode'], 'gapgpt')

    def test_preview_uses_the_same_layout_before_and_after_model_review(self):
        path = '/api/v1/manage/sms-template'
        editor = Client()
        editor.force_login(get_user_model().objects.create_superuser('freeform-sms-editor'))
        intro = 'درود از بگم نگم و آرزوی یک روز آرام برای شما. ' * 12
        first = editor.put(path, {'template': intro + '\n{{message}}\n{{opt_out}}',
            'variables': [], 'revision': 0}, content_type='application/json')
        self.assertEqual(first.status_code, 200, first.content)

        def review(*args, **options):
            self.assertEqual(options['max_units'], MAX_REWRITE_BODY_UNITS)
            updated = editor.put(path, {'template': 'سلام\n{{message}}\n{{opt_out}}',
                'variables': [], 'revision': 1}, content_type='application/json')
            self.assertEqual(updated.status_code, 200, updated.content)
            return BODY

        with patch('core.gapgpt.rewrite_message', side_effect=review):
            result = self.quote()
        self.assertEqual(result.status_code, 200, result.content)
        self.assertTrue(result.json()['full_sms'].startswith(intro + '\n' + BODY + '\n'))
        self.assertGreater(result.json()['sms_segments'], 3)
        validate_preview(Preview.objects.get(pk=result.json()['preview_id']))

    def test_threat_contact_pure_insult_and_invalid_recipient_never_reach_api_or_budget(self):
        with patch('core.gapgpt.rewrite_message') as model:
            for text in ['می کشمت اگر پولم را ندهی', 'احمق لعنتی', 'به 09123456789 زنگ بزن']:
                self.assertEqual(self.quote(text).status_code, 422)
            self.assertEqual(self.quote(phone='invalid').status_code, 400)
            self.assertEqual(self.quote(phone='09123456789').status_code, 422)
        model.assert_not_called()
        self.assertFalse(RewriteUsage.objects.exists())
        self.assertFalse(Preview.objects.exists())

    def test_anonymous_and_suspended_requests_never_reach_model(self):
        with patch('core.gapgpt.rewrite_message') as model:
            self.assertEqual(Client().post('/api/v1/messages/preview', data='{"text":"یک درخواست تازه"}', content_type='application/json').status_code, 401)
            Account.objects.filter(user=self.user).update(suspended=True)
            self.assertEqual(self.quote().status_code, 403)
        model.assert_not_called()

    def test_invalid_unicode_audit_returns_only_safe_content_error(self):
        response = self.quote('لطفاً\ud800 وسایل را برگردان')
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()['error']['code'], 'moderation_rejected')
        self.assertNotIn('codec', response.content.decode())

    @override_settings(AI_MODE='template')
    def test_explicit_custom_or_edited_suggestion_never_silently_becomes_topic_template(self):
        for mode in ['freeform', 'suggestion']:
            response = self.post('/messages/preview', {'text':'پولم را پس بده', 'category':'parking',
                'recipient_phone':'09901234567', 'source_mode':mode})
            self.assertEqual(response.json()['error']['code'], 'freeform_unavailable')

    def test_report_triage_can_read_generated_body_without_exposing_capability(self):
        from .admin import AbuseReportAdmin
        from .models import AbuseReport, RecipientGrant
        from django.contrib import admin
        with patch('core.gapgpt.rewrite_message', return_value=BODY): self.quote()
        report = AbuseReport.objects.create(grant=RecipientGrant.objects.get(), reason='unwanted')
        self.assertEqual(AbuseReportAdmin(AbuseReport,admin.site).reviewed_text(report), BODY)

    def test_blank_key_and_no_budget_leave_templates_available_without_network(self):
        with patch('core.gapgpt.rewrite_message') as model:
            for config in [{'GAPGPT_API_KEY':''}, {'GAPGPT_MODEL':''}, {'GAPGPT_DAILY_REQUEST_LIMIT':0}]:
                with override_settings(**config):
                    self.assertEqual(self.client.get('/api/v1/bootstrap').json()['rewrite_mode'], 'template')
                    self.assertEqual(self.quote().json()['error']['code'], 'freeform_unavailable')
                    self.assertEqual(self.quote('از همراهی تو ممنونم', category='appreciation').status_code, 200)
        model.assert_not_called()
        self.assertFalse(RewriteUsage.objects.exists())

    def test_bad_model_output_refusal_and_timeout_fail_closed_without_template_fallback(self):
        for failure in [GapGPTRejected(), GapGPTUnavailable()]:
            with patch('core.gapgpt.rewrite_message', side_effect=failure):
                response = self.quote()
            self.assertIn(response.status_code, [422, 503])
        with patch('core.gapgpt.rewrite_message', return_value='احمق پولم را بده'):
            self.assertEqual(self.quote().status_code, 422)
        self.assertFalse(Preview.objects.exists())
        self.assertEqual(RewriteUsage.objects.count(), 3)

    @override_settings(GAPGPT_USER_DAILY_LIMIT=15)
    def test_rejection_reasons_have_distinct_guidance_and_never_create_sendable_records(self):
        cases = [('review_intent', 'rewrite_intent_changed', 'منظورت را دقیق'),
                 ('review_added_claims', 'rewrite_intent_changed', 'منظورت را دقیق'),
                 ('generation_unclear', 'rewrite_intent_unclear', 'روشن نبود'),
                 ('review_format', 'rewrite_output_rejected', 'نسخهٔ آماده‌شده'),
                 ('review_tone', 'rewrite_output_rejected', 'لحن انتخابی'),
                 ('candidate_too_long', 'rewrite_output_rejected', 'برای پیامک طولانی بود'),
                 ('candidate_rejected', 'rewrite_output_rejected', 'نسخهٔ آماده‌شده'),
                 ('generation_rejected', 'moderation_rejected', 'تأیید نشد'),
                 ('generation_unsafe', 'moderation_rejected', 'مدل نتوانست'),
                 ('review_unsafe', 'moderation_rejected', 'بازبین نتوانست'),
                 ('generation_private', 'moderation_rejected', 'حریم خصوصی'),
                 ('review_private', 'moderation_rejected', 'حریم خصوصی')]
        for reason, code, message in cases:
            with self.subTest(reason=reason), patch('core.gapgpt.rewrite_message', side_effect=GapGPTRejected(reason)):
                response = self.quote('رفیق پولدار منی')
                self.assertEqual(response.status_code, 422, response.content)
                error = response.json()['error']
                self.assertEqual(error['code'], code)
                self.assertIn(message, error['message'])
                if reason not in {'generation_unsafe', 'review_unsafe'}:
                    self.assertNotIn('تهدید', error['message'])
                self.assertNotIn('رفیق پولدار منی', error['message'])
                self.assertEqual(ModerationAudit.objects.latest('created_at').reason_code, reason)
        self.assertEqual(RewriteUsage.objects.count(), len(cases))
        self.assertFalse(Preview.objects.exists())
        self.assertFalse(Order.objects.exists())
        self.assertFalse(Outbox.objects.exists())
        self.assertEqual(Account.objects.get(user=self.user).free_sends_remaining, 3)

    def test_unknown_rejection_reason_cannot_escape_into_audit_or_response(self):
        secret = 'private source synthetic-api-key'
        with patch('core.gapgpt.rewrite_message', side_effect=GapGPTRejected(secret)):
            response = self.quote('رفیق پولدار منی')
        self.assertEqual(response.status_code, 422)
        self.assertEqual(ModerationAudit.objects.get().reason_code, 'checks_uncertain')
        self.assertNotIn(secret, response.content.decode())
        self.assertNotIn('تهدید', response.json()['error']['message'])

    @override_settings(GAPGPT_USER_DAILY_LIMIT=1)
    def test_user_cap_counts_uncertain_calls_and_does_not_spend_sms_budget(self):
        with patch('core.gapgpt.rewrite_message', side_effect=GapGPTUnavailable()) as model:
            self.assertEqual(self.quote().status_code, 503)
            response = self.quote()
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()['error']['code'], 'rewrite_daily_limit')
        self.assertEqual(model.call_count, 1)
        from .models import SpendReservation
        self.assertFalse(SpendReservation.objects.exists())

    @override_settings(GAPGPT_DAILY_REQUEST_LIMIT=1)
    def test_shared_site_cap_survives_cache_clear_and_failed_request(self):
        with patch('core.gapgpt.rewrite_message', side_effect=GapGPTUnavailable()) as model:
            self.assertEqual(self.quote().status_code, 503)
            cache.clear()
            self.assertEqual(self.quote().status_code, 503)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(RewriteBudget.objects.get().reserved_requests, 1)

    def test_order_and_worker_preserve_confirmed_output_without_another_model_call(self):
        with patch('core.gapgpt.rewrite_message', return_value=BODY) as model:
            quote = self.quote().json()
            order = self.make_order(quote).json()
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.post(f"/orders/{order['id']}/confirm-free").status_code, 200)
        self.assertEqual(model.call_count, 1)
        stored = Order.objects.get()
        self.assertEqual(stored.status, 'delivered_demo')
        self.assertEqual(stored.text, '')
        self.assertEqual(stored.full_sms, quote['full_sms'])
        self.assertEqual(self.client.get('/api/v1/messages').json()['results'][0]['text'], quote['full_sms'])

    def test_tampering_body_sms_recipient_or_signature_prevents_checkout(self):
        with patch('core.gapgpt.rewrite_message', return_value=BODY):
            quote = self.quote().json()
        original = Preview.objects.get()
        for field, value in [('generated_body','لطفاً برای کار دیگری آماده شوید.'), ('full_sms','متن عوض شده'),
                ('review_signature','a'*64), ('recipient_hash',digest('09901234568'))]:
            with self.subTest(field=field):
                before = getattr(original, field)
                Preview.objects.filter(pk=original.pk).update(**{field:value})
                self.assertEqual(self.make_order(quote).status_code, 409)
                Preview.objects.filter(pk=original.pk).update(**{field:before})
        self.assertFalse(Order.objects.exists())

    def test_tampered_queued_snapshot_never_dispatches_and_returns_credit(self):
        with patch('core.gapgpt.rewrite_message', return_value=BODY):
            quote = self.quote().json()
        order = self.make_order(quote).json()
        with self.captureOnCommitCallbacks(execute=False): self.post(f"/orders/{order['id']}/confirm-free")
        Preview.objects.filter(pk=quote['preview_id']).update(generated_body='لطفاً چیز دیگری بفرستید.')
        from .tasks import deliver_message
        deliver_message(Outbox.objects.get().pk)
        self.assertEqual(Order.objects.get().status, 'failed')
        self.assertEqual(Account.objects.get(user=self.user).free_sends_remaining, 3)

    def test_live_adapter_sends_exact_approved_sms_with_emoji_and_punctuation_once(self):
        from .provider_delivery import submit_delivery
        from .providers.kavenegar import SMSResult
        from .test_gapgpt import VERDICT, _Response, _completion

        text = 'میشه فردا خبر بدی؟! ❤️👩🏽‍💻'
        generated = 'میشه فردا خبر بدی. ❤️👩🏽‍💻'
        with override_settings(DEMO_MODE=False, SMS_BACKEND='kavenegar', PAYMENT_BACKEND='disabled',
                PROVIDER_NETWORK_MODE='external', LIVE_PROVIDERS_ENABLED=True, PROVIDER_ENVIRONMENT='live',
                SMS_RECIPIENT_POLICY='all', SMS_MAX_COST_RIAL=20000, PROVIDER_DAILY_BUDGET_RIAL=100000,
                SENDING_WINDOW_ENABLED=False, TERMS_VERSION='v0.10.0-review'):
            with patch('core.gapgpt.urllib.request.build_opener') as model:
                model.return_value.open.side_effect = [
                    _Response(_completion({'allowed': True, 'message': generated})),
                    _Response(_completion(VERDICT)),
                ]
                result = self.post('/messages/preview', {
                    'text': text, 'recipient_phone': '09901234567',
                    'source_mode': 'freeform', 'message_tone': 'polite',
                })
            self.assertEqual(result.status_code, 200, result.content)
            requests = [json.loads(call.args[0].data) for call in model.return_value.open.call_args_list]
            generation, review = [json.loads(request['messages'][1]['content']) for request in requests]
            self.assertEqual(generation['text'], text)
            self.assertEqual(review, {'source': text, 'candidate': text})
            quote = result.json()
            self.assertEqual(quote['rewritten_text'], text)
            self.assertIn(text, quote['full_sms'])
            order = self.make_order(quote).json()
            with self.captureOnCommitCallbacks(execute=False):
                self.assertEqual(self.post(f"/orders/{order['id']}/confirm-free").status_code, 200)
            with patch('core.provider_delivery.Kavenegar.submit', return_value=SMSResult('accepted','101',1000)) as wire:
                outbox_id = Outbox.objects.get().pk
                submit_delivery(outbox_id)
                submit_delivery(outbox_id)
            wire.assert_called_once()
            self.assertEqual(wire.call_args.kwargs['text'], quote['full_sms'])


@override_settings(AI_MODE='gapgpt', GAPGPT_API_KEY='synthetic-key', GAPGPT_MODEL='synthetic-model',
    GAPGPT_DAILY_REQUEST_LIMIT=1, GAPGPT_USER_DAILY_LIMIT=10)
class RewriteConcurrencyTests(TransactionTestCase):
    setUp = legacy.PostgreSQLConcurrencyTests.setUp
    parallel = legacy.PostgreSQLConcurrencyTests.parallel

    def test_parallel_users_cannot_exceed_global_rewrite_budget(self):
        other = get_user_model().objects.create_user(username='other-rewriter')
        Account.objects.create(user=other, phone_hash=digest('09901234566'), phone_cipher=encrypt('09901234566'), phone_masked=mask('09901234566'))
        users = iter([self.user.pk, other.pk])
        def operation(_):
            try: reserve(get_user_model().objects.get(pk=next(users)));return 'reserved'
            except Exception as exc:
                from .moderation import RewriteUnavailable
                if isinstance(exc, RewriteUnavailable): return 'limited'
                raise
        self.assertCountEqual(self.parallel(operation), ['reserved','limited'])
        self.assertEqual(RewriteUsage.objects.count(), 1)

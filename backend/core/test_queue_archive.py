import io
from datetime import timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.db import transaction
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from . import test_live_sms as live
from .models import Account, MessageDelivery, OperatorAudit, Order, Outbox, RecipientState
from .provider_delivery import apply_result, reconcile_delivery, submit_delivery
from .providers import ProviderUnknown
from .providers.kavenegar import SMSResult
from .queue_archive import archive_unknown_outbox
from .safety import refresh_alerts, snapshot
from .services import APIError


class QueueArchiveTests(TestCase):
    setUp = live.LiveGiftSMSTests.setUp
    post, authenticate, preview = live.LiveGiftSMSTests.post, live.LiveGiftSMSTests.authenticate, live.LiveGiftSMSTests.preview
    make_order, confirm = live.LiveGiftSMSTests.make_order, live.LiveGiftSMSTests.confirm

    def unknown(self, days=11):
        result=self.make_order();self.assertEqual(result.status_code,200,result.content)
        self.confirm(result.json());order=Order.objects.get(pk=result.json()['id'])
        age=timezone.now()-timedelta(days=days)
        Order.objects.filter(pk=order.pk).update(status='unknown')
        Outbox.objects.filter(order=order).update(state='unknown',created_at=age)
        MessageDelivery.objects.filter(order=order).update(status='unknown',created_at=age,provider_reference='700')
        return Order.objects.get(pk=order.pk),Outbox.objects.get(order=order),MessageDelivery.objects.get(order=order)

    def test_staff_can_dismiss_new_unknown_delivery_from_management_lists_only(self):
        order, event, delivery = self.unknown(days=0)
        actor = get_user_model().objects.create_superuser('dismiss-operator')
        staff = Client(enforce_csrf_checks=True)
        staff.force_login(actor)
        staff.get('/api/v1/manage/session')
        headers = {'content_type': 'application/json', 'HTTP_X_CSRFTOKEN': staff.cookies['csrftoken'].value}
        endpoint = '/api/v1/manage/deliveries/dismiss'
        payload = {'source': 'orders', 'record_id': str(order.pk)}
        lists = {'orders': order.pk, 'deliveries': delivery.pk, 'outbox': event.pk}

        self.assertEqual(staff.post(endpoint, payload, content_type='application/json').status_code, 403)
        for resource in lists:
            data = staff.post('/api/v1/manage/records/' + resource, {'status': 'unknown'}, **headers).json()
            self.assertTrue(data['rows'][0]['can_dismiss_delivery'])
            self.assertIn(['removed', 'removed'], data['statuses'])

        balance = Account.objects.get(user=self.user).free_sends_remaining
        with patch('core.provider_delivery.Kavenegar.submit') as send:
            for attempt in (payload, {'source': 'outbox', 'record_id': str(event.pk)}):
                result = staff.post(endpoint, attempt, **headers)
                self.assertEqual(result.status_code, 200, result.content)
            send.assert_not_called()

        for resource, identifier in lists.items():
            path = '/api/v1/manage/records/' + resource
            for status in ('', 'unknown'):
                self.assertEqual(staff.post(path, {'status': status}, **headers).json()['rows'], [])
            rows = staff.post(path, {'status': 'removed'}, **headers).json()['rows']
            self.assertEqual([row['record_id'] for row in rows], [str(identifier)])
            self.assertFalse(rows[0]['can_dismiss_delivery'])

        self.assertEqual(OperatorAudit.objects.filter(action='dismiss_unknown_delivery', actor=actor).count(), 1)
        order.refresh_from_db()
        event.refresh_from_db()
        self.assertEqual((order.status, event.state, order.owner_hidden_at), ('unknown', 'unknown', None))
        self.assertEqual(Account.objects.get(user=self.user).free_sends_remaining, balance)
        with patch('core.provider_delivery.Kavenegar.status', return_value=SMSResult('delivered', '700')):
            self.assertEqual(reconcile_delivery(delivery.pk), 'checked')
        order.refresh_from_db()
        self.assertEqual(order.status, 'delivered')
        self.assertIsNone(order.owner_hidden_at)

    def test_dismissal_requires_source_permission_and_rejects_resolved_delivery(self):
        order, event, delivery = self.unknown()
        staff = Client()
        actor = get_user_model().objects.create_user('restricted-dismiss-operator', is_staff=True)
        actor.user_permissions.add(Permission.objects.get(content_type__app_label='core', codename='operate_safety'))
        staff.force_login(actor)
        endpoint = '/api/v1/manage/deliveries/dismiss'
        payload = {'source': 'deliveries', 'record_id': str(delivery.pk)}
        self.assertEqual(staff.post(endpoint, payload, content_type='application/json').status_code, 403)
        actor.user_permissions.add(Permission.objects.get(content_type__app_label='core', codename='view_messagedelivery'))
        MessageDelivery.objects.filter(pk=delivery.pk).update(status='delivered')
        response = staff.post(endpoint, payload, content_type='application/json')
        self.assertEqual(response.status_code, 409, response.content)
        self.assertFalse(OperatorAudit.objects.filter(action='dismiss_unknown_delivery').exists())

    def test_archive_is_audited_idempotent_and_preserves_history_and_balances(self):
        order,event,delivery=self.unknown()
        balance=Account.objects.get(user=self.user).free_sends_remaining
        before=(order.full_sms,order.recipient_cipher,delivery.provider_reference,delivery.local_id)
        self.assertGreater(snapshot()['oldest_queue_seconds'],48*3600)
        for _ in range(2):archive_unknown_outbox(event.pk,'بایگانی سوابق قدیمی با نتیجه نامعلوم')
        data=refresh_alerts();self.assertEqual(data['oldest_queue_seconds'],0)
        self.assertEqual(data['outbox_pending'],0);self.assertEqual(data['delivery_unknown'],1)
        order.refresh_from_db();delivery.refresh_from_db()
        self.assertEqual((order.status,delivery.status),('unknown','unknown'))
        self.assertEqual(before,(order.full_sms,order.recipient_cipher,delivery.provider_reference,delivery.local_id))
        self.assertEqual(Account.objects.get(user=self.user).free_sends_remaining,balance)
        self.assertEqual(OperatorAudit.objects.filter(action='archive_unknown_outbox').count(),1)
        self.assertEqual((Order.objects.count(),Outbox.objects.count(),MessageDelivery.objects.count()),(1,1,1))

    def test_archived_item_is_not_sent_or_polled_again(self):
        order,event,delivery=self.unknown();archive_unknown_outbox(event.pk,'خروج صریح از صف فعال')
        with patch('core.provider_delivery.Kavenegar.submit') as send, patch('core.provider_delivery.Kavenegar.status') as status:
            submit_delivery(event.pk);reconcile_delivery(delivery.pk)
            send.assert_not_called();status.assert_not_called()
        with patch('core.provider_delivery.reconcile_delivery') as lookup, patch('core.provider_services.reconcile_payments'):
            from .tasks import reconcile_providers
            reconcile_providers();lookup.assert_not_called()
        event.refresh_from_db();self.assertEqual(event.state,'archived')

    def test_late_unknown_status_response_cannot_reactivate_archive(self):
        order,event,delivery=self.unknown();archive_unknown_outbox(event.pk,'خروج صریح از صف فعال')
        with transaction.atomic():
            order=Order.objects.select_for_update().get(pk=order.pk)
            event=Outbox.objects.select_for_update().get(pk=event.pk)
            delivery=MessageDelivery.objects.select_for_update().get(pk=delivery.pk)
            state=RecipientState.objects.get(phone_hash=order.recipient_hash)
            apply_result(order,state,event,delivery,SMSResult('unknown','700'))
        event.refresh_from_db();self.assertEqual(event.state,'archived')
        self.assertEqual(snapshot()['oldest_queue_seconds'],0)

    def test_recent_or_nonunknown_items_and_missing_reason_are_rejected(self):
        order,event,delivery=self.unknown(days=1)
        with self.assertRaises(APIError):archive_unknown_outbox(event.pk,'نباید بایگانی شود')
        with self.assertRaises(APIError):archive_unknown_outbox(event.pk,'')
        Outbox.objects.filter(pk=event.pk).update(created_at=timezone.now()-timedelta(days=11))
        MessageDelivery.objects.filter(pk=delivery.pk).update(created_at=timezone.now()-timedelta(days=11))
        Order.objects.filter(pk=order.pk).update(status='accepted')
        with self.assertRaises(APIError):archive_unknown_outbox(event.pk,'نباید بایگانی شود')
        self.assertFalse(OperatorAudit.objects.filter(action='archive_unknown_outbox').exists())

    def test_command_defaults_to_readonly_and_apply_preserves_unknown(self):
        order,event,delivery=self.unknown()
        call_command('archive_unknown_outbox',id=event.pk,reason='پاک‌سازی صف فعال',stdout=io.StringIO())
        event.refresh_from_db();self.assertEqual(event.state,'unknown')
        call_command('archive_unknown_outbox',id=event.pk,reason='پاک‌سازی صف فعال',apply=True,stdout=io.StringIO())
        event.refresh_from_db();self.assertEqual(event.state,'archived')
        order.refresh_from_db();self.assertEqual(order.status,'unknown')

    def test_management_lists_and_archives_old_unknown_send_with_operator_permissions(self):
        order, event, delivery = self.unknown()
        actor = get_user_model().objects.create_user('queue-operator', is_staff=True)
        actor.user_permissions.add(Permission.objects.get(content_type__app_label='core', codename='view_outbox'))
        staff = Client(enforce_csrf_checks=True)
        staff.force_login(actor)
        staff.get('/api/v1/manage/session')
        headers = {'content_type': 'application/json', 'HTTP_X_CSRFTOKEN': staff.cookies['csrftoken'].value}
        action = '/api/v1/manage/actions'
        records = '/api/v1/manage/records/outbox'
        payload = {'action': 'archive_unknown_outbox', 'object_id': str(event.pk)}
        self.assertEqual(staff.post(action, payload, **headers).status_code, 403)

        actor.user_permissions.add(Permission.objects.get(content_type__app_label='core', codename='operate_safety'))
        self.assertEqual(staff.post(action, payload, content_type='application/json').status_code, 403)
        rows = staff.post(records, {'status': 'unknown'}, **headers).json()['rows']
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]['can_archive'])
        self.assertIn('created_at', rows[0])

        for _ in range(2):
            result = staff.post(action, payload, **headers)
            self.assertEqual(result.status_code, 200, result.content)
        audit = OperatorAudit.objects.get(action='archive_unknown_outbox', object_id=str(event.pk))
        self.assertEqual(audit.actor, actor)
        self.assertEqual(staff.post(records, {'status': 'unknown'}, **headers).json()['rows'], [])
        archive = staff.post(records, {'status': 'archived'}, **headers).json()
        self.assertIn(['archived', 'archived'], archive['statuses'])
        self.assertEqual(archive['rows'][0]['state'], 'archived')
        self.assertFalse(archive['rows'][0]['can_archive'])
        self.assertEqual(snapshot()['oldest_queue_seconds'], 0)
        order.refresh_from_db()
        delivery.refresh_from_db()
        self.assertEqual((order.status, delivery.status), ('unknown', 'unknown'))

    def test_staff_can_recheck_same_message_without_resending_or_exposing_content(self):
        order, event, delivery = self.unknown(days=1)
        actor = get_user_model().objects.create_user('delivery-operator', is_staff=True)
        actor.user_permissions.add(Permission.objects.get(content_type__app_label='core', codename='view_messagedelivery'))
        staff = Client(enforce_csrf_checks=True)
        staff.force_login(actor)
        staff.get('/api/v1/manage/session')
        headers = {'content_type': 'application/json', 'HTTP_X_CSRFTOKEN': staff.cookies['csrftoken'].value}
        path = '/api/v1/manage/deliveries/recheck'
        payload = {'source': 'deliveries', 'record_id': str(delivery.pk)}
        self.assertNotIn('can_recheck_delivery', staff.post('/api/v1/manage/records/deliveries', {}, **headers).json()['rows'][0])
        self.assertEqual(staff.post(path, payload, **headers).status_code, 403)
        actor.user_permissions.add(Permission.objects.get(content_type__app_label='core', codename='operate_safety'))
        self.assertEqual(staff.post(path, payload, content_type='application/json').status_code, 403)
        self.assertTrue(staff.post('/api/v1/manage/records/deliveries', {}, **headers).json()['rows'][0]['can_recheck_delivery'])
        self.assertEqual(staff.post(path, {'source': 'outbox', 'record_id': str(event.pk)}, **headers).status_code, 403)

        with patch('core.provider_delivery.Kavenegar.status', return_value=SMSResult('delivered', '700')) as status, patch(
                'core.provider_delivery.Kavenegar.submit') as send:
            response = staff.post(path, payload, **headers)
        self.assertEqual(response.status_code, 200, response.content)
        status.assert_called_once_with(local_id=delivery.local_id, message_id='700')
        send.assert_not_called()
        self.assertEqual(response.json()['status'], 'delivered')
        self.assertEqual(response.json()['lookup'], 'checked')
        self.assertEqual(response.json()['local_id'], str(delivery.local_id))
        self.assertNotIn(order.full_sms, str(response.json()))
        order.refresh_from_db()
        event.refresh_from_db()
        self.assertEqual((order.status, event.state), ('delivered', 'sent'))
        self.assertEqual(OperatorAudit.objects.get(action='recheck_sms_delivery').actor, actor)

    def test_archived_unknown_message_can_be_checked_but_stays_archived_without_proof(self):
        order, event, delivery = self.unknown()
        archive_unknown_outbox(event.pk, 'پایان پیگیری در صف فعال')
        staff = Client()
        staff.force_login(get_user_model().objects.create_superuser('delivery-owner'))
        path = '/api/v1/manage/deliveries/recheck'
        payload = {'source': 'outbox', 'record_id': str(event.pk)}
        self.assertTrue(staff.post('/api/v1/manage/records/outbox', {'status':'archived'}, content_type='application/json').json()['rows'][0]['can_recheck_delivery'])
        balance = Account.objects.get(user=self.user).free_sends_remaining
        with patch('core.provider_delivery.Kavenegar.status', side_effect=ProviderUnknown('unavailable')) as status, patch(
                'core.provider_delivery.Kavenegar.submit') as send:
            response = staff.post(path, payload, content_type='application/json')
            repeat = staff.post(path, payload, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()['status'], response.json()['lookup']), ('unknown', 'unavailable'))
        self.assertEqual(repeat.json()['lookup'], 'recent')
        status.assert_called_once()
        send.assert_not_called()
        event.refresh_from_db()
        self.assertEqual(event.state, 'archived')
        self.assertEqual(Account.objects.get(user=self.user).free_sends_remaining, balance)

        MessageDelivery.objects.filter(pk=delivery.pk).update(checked_at=timezone.now() - timedelta(minutes=2))
        with patch('core.provider_delivery.Kavenegar.status', return_value=SMSResult('failed', '700')):
            response = staff.post(path, payload, content_type='application/json')
        self.assertEqual(response.json()['status'], 'failed')
        order.refresh_from_db()
        self.assertEqual(order.status, 'failed')
        self.assertEqual(Account.objects.get(user=self.user).free_sends_remaining, balance + 1)

    def test_staff_demo_session_cannot_recheck_a_live_delivery(self):
        order, event, delivery = self.unknown()
        staff = Client()
        staff.force_login(get_user_model().objects.create_superuser('delivery-demo-owner'))
        payload = {'source': 'deliveries', 'record_id': str(delivery.pk)}
        with override_settings(DEMO_MODE=True), patch('core.provider_delivery.Kavenegar.status') as status:
            rows = staff.post('/api/v1/manage/records/deliveries', {}, content_type='application/json').json()['rows']
            self.assertFalse(rows[0]['can_recheck_delivery'])
            response = staff.post('/api/v1/manage/deliveries/recheck', payload, content_type='application/json')
        self.assertEqual(response.status_code, 409, response.content)
        status.assert_not_called()

    def test_late_lookup_cannot_overwrite_a_newer_claim(self):
        order, event, delivery = self.unknown()
        new_lease = timezone.now() + timedelta(minutes=2)

        def claim_again(**kwargs):
            MessageDelivery.objects.filter(pk=delivery.pk).update(lease_until=new_lease)
            return SMSResult('delivered', '700')

        with patch('core.provider_delivery.Kavenegar.status', side_effect=claim_again):
            self.assertEqual(reconcile_delivery(delivery.pk, operator_recheck=True), 'checking')
        delivery.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual((delivery.status, order.status), ('unknown', 'unknown'))
        self.assertEqual(delivery.lease_until, new_lease)

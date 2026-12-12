from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase

from .models import OperatorAudit


MANAGEMENT_PATH = '/api/v1/manage/seasonal-theme'
PUBLIC_PATH = '/api/v1/seasonal-theme'


class SeasonalThemeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = get_user_model().objects.create_user(username='theme-manager', is_staff=True)
        cls.manager.user_permissions.add(Permission.objects.get(codename='manage_site_limits'))

    def save_theme(self, client, theme, revision, **headers):
        return client.put(MANAGEMENT_PATH, {'theme': theme, 'revision': revision},
                          content_type='application/json', **headers)

    def test_staff_selection_is_public_and_can_be_reverted(self):
        self.client.force_login(self.manager)
        visitor = Client()
        self.assertEqual(self.client.get(MANAGEMENT_PATH).json(), {'theme': 'default', 'revision': 0})
        self.assertEqual(visitor.get(PUBLIC_PATH).json(), {'theme': 'default'})

        result = self.save_theme(self.client, 'yalda', 0)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), {'theme': 'yalda', 'revision': 1})
        public = visitor.get(PUBLIC_PATH)
        self.assertEqual(public.json(), {'theme': 'yalda'})
        self.assertEqual(public['Cache-Control'], 'no-store')

        self.assertEqual(self.save_theme(self.client, 'default', 0).status_code, 409)
        self.assertEqual(self.save_theme(self.client, 'other', 1).status_code, 422)
        self.assertEqual(self.save_theme(self.client, 'yalda', 1).json(), result.json())
        mourning = {'theme': 'mourning', 'revision': 2}
        self.assertEqual(self.save_theme(self.client, 'mourning', 1).json(), mourning)
        self.assertEqual(self.client.get(MANAGEMENT_PATH).json(), mourning)
        self.assertEqual(visitor.get(PUBLIC_PATH).json(), {'theme': 'mourning'})
        self.assertEqual(self.save_theme(self.client, 'default', 2).json(), {'theme': 'default', 'revision': 3})
        self.assertEqual(visitor.get(PUBLIC_PATH).json(), {'theme': 'default'})
        changes = OperatorAudit.objects.filter(actor=self.manager, action='update_seasonal_theme')
        self.assertCountEqual(changes.values_list('before', 'after'), [
            ({'theme': 'default'}, {'theme': 'yalda'}),
            ({'theme': 'yalda'}, {'theme': 'mourning'}),
            ({'theme': 'mourning'}, {'theme': 'default'}),
        ])

    def test_mutation_requires_permission_and_csrf(self):
        self.assertEqual(self.client.get(MANAGEMENT_PATH).status_code, 401)
        self.assertEqual(self.save_theme(self.client, 'yalda', 0).status_code, 401)
        other = get_user_model().objects.create_user(username='unprivileged-staff', is_staff=True)
        self.client.force_login(other)
        self.assertEqual(self.client.get(MANAGEMENT_PATH).status_code, 403)
        self.assertEqual(self.save_theme(self.client, 'yalda', 0).status_code, 403)

        checked = Client(enforce_csrf_checks=True)
        checked.force_login(self.manager)
        self.assertEqual(self.save_theme(checked, 'yalda', 0).status_code, 403)
        checked.get('/api/v1/manage/session')
        token = checked.cookies['csrftoken'].value
        self.assertEqual(self.save_theme(checked, 'yalda', 0, HTTP_X_CSRFTOKEN=token).status_code, 200)

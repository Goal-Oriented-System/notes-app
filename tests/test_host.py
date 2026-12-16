from importlib.metadata import distribution
from importlib.util import find_spec
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.test import SimpleTestCase, TestCase
from django.urls import Resolver404, resolve, reverse
from django.utils import timezone

from api.identity import issue_credential


class HostTests(SimpleTestCase):
    def test_installed_package(self):
        wheel = distribution('goose-api')
        for package in ('api', 'work_history'):
            expected = wheel.locate_file(package + '/__init__.py')
            self.assertEqual(Path(find_spec(package).origin).resolve(), expected.resolve())
        for package in ('gostest', 'pilot_notes', 'api.tests'):
            self.assertIsNone(find_spec(package))
        self.assertFalse(hasattr(settings, 'GOS_TOKEN'))

    def test_home(self):
        self.assertEqual(self.client.get('/').status_code, 302)
        page = self.client.get('/login/')
        self.assertTemplateUsed(page, 'login.html')
        self.assertContains(page, 'BeeDesk')
        self.assertContains(page, '/static/host.css')
        self.assertTrue(finders.find('host.css'))

    def test_project_mount_excludes_legacy_and_pilot(self):
        self.assertEqual(reverse('projects'), '/api/v1/projects/')
        self.assertEqual(reverse('session-guide', args=[7]), '/api/v1/projects/7/sessions/guide')
        for path in ('goals/', 'goals/1/evidence', 'inspect', 'projects/1/inspect'):
            with self.subTest(path=path), self.assertRaises(Resolver404):
                resolve('/api/v1/' + path)

    def test_no_bearer_or_mixed_credentials(self):
        for url in (reverse('projects'), reverse('sessions', args=[1])):
            for headers in ({}, {'X-GOS-Token': 'legacy'}, {'Authorization': 'Bearer bad',
                                                            'X-GOS-Token': 'legacy'}):
                with self.subTest(url=url, headers=headers):
                    self.assertEqual(self.client.get(url, headers=headers).status_code, 403)


class AccessTests(TestCase):
    def test_individual_bearer_is_distinct_from_login(self):
        user = get_user_model().objects.create_superuser('tester', email='test@example.invalid')
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('projects')).status_code, 403)
        credential, token = issue_credential(user)
        headers = {'Authorization': 'Bearer ' + token}
        result = self.client.get(reverse('projects'), headers=headers)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), [])
        credential.revoked_at = timezone.now()
        credential.save(update_fields=["revoked_at"])
        self.assertEqual(self.client.get(reverse('projects'), headers=headers).status_code, 403)

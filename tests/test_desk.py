import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from itertools import product

from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse

from api.graph import write_node
from api.models import BotIdentity, Organization, Project, WorkspaceDefault, WorkSession
from api.workspaces import create_shared, invite, join, revoke, setup_workspace, workspaces
from apps.desk.accounts import register
from apps.notes.services import apply
from .workspace_data import make_note, start_note

User = get_user_model()


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class DeskTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.a = User.objects.create_user('alice', password='pw')
        self.b = User.objects.create_user('bob', password='pw')
        register(self.a)
        register(self.b)
        self.login(self.a)

    def login(self, user, target='/'):
        self.client.get('/login/')
        return self.client.post('/login/', dict(username=user.username, password='pw', next=target,
            csrfmiddlewaretoken=self.client.cookies['csrftoken'].value))

    def post(self, action, **data):
        return self.client.post(action['url'], dict(data, binding=action['binding'],
            csrfmiddlewaretoken=self.client.cookies['csrftoken'].value))

    def shared(self):
        action = self.client.get('/').context['create']
        result = self.post(action, name='Design')
        self.assertEqual(result.status_code, 302)
        self.assertEqual(self.post(action, name='Design').url, result.url)
        return self.client.get(result.url)

    def test_commands_and_confirmed_backfill(self):
        with patch.dict(os.environ, DJANGO_SUPERUSER_PASSWORD='pw'):
            call_command('createsuperuser', username='root', email='a@example.org', interactive=False)
        with patch('apps.desk.management.commands.human.getpass', return_value='pw'):
            call_command('human', 'human')
        user = User.objects.create_user('old')
        bot = User.objects.create_user('bot')
        BotIdentity.objects.create(user=bot, provider='test')
        self.assertFalse(workspaces(user).exists())
        with self.assertRaises(CommandError):
            call_command('human', 'bot', backfill_confirmed_human=True)
        for name in ('old', 'root', 'human'):
            for _ in range(2):
                call_command('human', name, backfill_confirmed_human=True)
            org = workspaces(User.objects.get(username=name)).get()
            self.assertEqual(org.workspacedefault.project.head_rev, 1)
        self.assertFalse(WorkSession.objects.exists())

    def test_neutral_tab_titles_on_all_workspace_pages(self):
        self.assertContains(Client().get('/login/'), '<title>Sign in · BeeDesk</title>')
        personal = workspaces(self.a).get()
        shared = self.shared().context['current']
        self.assertContains(self.client.get('/'), '<title>Workspaces · BeeDesk</title>')
        for space in (personal, shared):
            note = make_note(space)
            for route in ('workspace', 'desk-projects', 'desk-notes', 'desk-note'):
                args = [space.key]
                if route == 'desk-note':
                    args.extend([space.workspacedefault.project_id, note])
                with self.subTest(space=space.name, route=route):
                    response = self.client.get(reverse(route, args=args))
                    self.assertContains(response, space.name)
                    self.assertContains(response, '<title>Workspaces · BeeDesk</title>', count=1)

    def test_isolation_mismatches_and_navigation(self):
        one, two = [self.shared().context['current'] for _ in range(2)]
        project = one.workspacedefault.project
        before = list(Project.objects.values())
        for org in (one, two, one):
            for route in ('workspace', 'desk-notes', 'desk-projects'):
                response = self.client.get(reverse(route, args=[org.key]))
                self.assertEqual(response.context['current'], org)
                self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(list(Project.objects.values()), before)
        self.assertFalse(WorkSession.objects.exists())
        ids = [make_note(space) for space in (one, two)]
        for workspace, pid, item in product(range(2), repeat=3):
            with self.subTest(workspace=workspace, project=pid, note=item):
                org = (one, two)[workspace]
                target = (one, two)[pid].workspacedefault.project_id
                url = reverse('desk-note', args=[org.key, target, ids[item]])
                if workspace == pid == item:
                    self.assertContains(self.client.get(url), 'Confidential Design')
                else:
                    self.assertNotContains(self.client.get(url), 'Confidential Design', status_code=404)
        write_node(self.a, project, 'routine', deleted=True)
        self.assertEqual(self.client.get(reverse('desk-notes', args=[one.key])).status_code, 404)
        self.assertNotContains(self.client.get(reverse('workspace', args=[one.key])), 'Open notes')
        self.client.force_login(self.b)
        for route in ('workspace', 'desk-notes', 'desk-projects'):
            self.assertEqual(self.client.get(reverse(route, args=[one.key])).status_code, 404)

    def test_explicit_setup_and_retry(self):
        org = create_shared(self.a, 'Setup')
        url = reverse('workspace', args=[org.key])
        action = self.client.get(url).context['setup']
        self.assertFalse(WorkspaceDefault.objects.filter(organization=org).exists())
        for _ in range(2):
            self.assertEqual(self.post(action).url, url)
        self.assertEqual(Project.objects.filter(organization=org).count(), 1)

    def test_invitation_grant_and_revoke(self):
        page = self.shared()
        org = page.context['current']
        url = reverse('workspace', args=[org.key])
        notes = reverse('desk-notes', args=[org.key])
        self.assertEqual(self.post(page.context['invite'], username='bob').status_code, 302)
        self.client.force_login(self.b)
        stale = self.client.get('/').context['invites'][0][1]
        self.client.force_login(self.a)
        self.assertEqual(self.post(stale).status_code, 403)
        cancel = self.client.get(url).context['pending'][0][1]
        self.assertEqual(self.post(cancel).status_code, 302)
        invite = self.client.get(url).context['invite']
        self.assertEqual(self.post(invite, username='bob').status_code, 302)
        self.assertEqual(self.post(cancel).status_code, 404)
        self.client.force_login(self.b)
        accept = self.client.get('/').context['invites'][0][1]
        self.assertEqual(self.post(accept).url, url)
        self.assertEqual(self.post(accept).status_code, 404)
        self.assertNotContains(self.client.get(url), 'View projects')
        self.assertEqual(self.client.get(notes).status_code, 404)
        self.client.force_login(self.a)
        _, remove, grant = self.client.get(url).context['people'][0]
        self.assertEqual(self.post(grant).url, url)
        self.assertEqual(self.post(grant).url, url)
        guest = Client()
        guest.force_login(self.b)
        self.assertContains(guest.get(notes), 'No notes')
        self.assertEqual(self.post(remove).url, url)
        self.assertEqual(guest.get(notes).status_code, 404)
        self.assertEqual(self.post(grant).status_code, 404)

    def test_resume_rechecks_every_destination_and_control(self):
        org = self.shared().context['current']
        workspace = reverse('workspace', args=[org.key])
        note = make_note(org)
        project = org.workspacedefault.project
        detail = reverse('desk-note', args=[org.key, project.pk, note])
        personal = reverse('workspace', args=[workspaces(self.b).get().key])
        guest = Client()
        guest.force_login(self.b)

        def proof(client, url):
            check = client.get(url).context['login_check']
            self.assertEqual(check['url'], url)
            return dict(HTTP_X_DESK_PAGE=check['binding'], HTTP_X_DESK_STAMP=check['stamp'])

        def admit():
            join(self.b, org.pk, invite(self.a, org.pk, self.b).pk)
            return self.client.get(workspace).context['people'][0][2]

        grant = admit()
        controls = proof(self.client, workspace)
        self.assertEqual(self.client.head(workspace, **controls).status_code, 204)
        self.assertEqual(self.post(grant).status_code, 302)
        self.assertEqual(self.client.head(workspace, **controls).status_code, 409)
        urls = ['/', personal, workspace, reverse('desk-projects', args=[org.key]),
                reverse('desk-notes', args=[org.key]), detail]
        proofs = [proof(guest, url) for url in urls]

        def verify(phase, statuses):
            for url, headers, status in zip(urls, proofs, statuses, strict=True):
                with self.subTest(phase=phase, url=url):
                    response = guest.head(url, **headers)
                    self.assertEqual(response.status_code, status)
                    self.assertEqual(response.content, b'')
                    self.assertIn('no-store', response['Cache-Control'])

        verify('current', [204] * 6)
        for i, j in product(range(6), repeat=2):
            if i != j:
                with self.subTest(source=i, target=j):
                    self.assertEqual(guest.head(urls[j], **proofs[i]).status_code, 403)
        revoke(self.a, org.pk, self.b)
        verify('removed', [409, 409, 404, 404, 404, 404])
        grant = admit()
        verify('rejoined without grant', [204, 204, 409, 409, 404, 404])
        self.assertEqual(self.post(grant).status_code, 302)
        verify('restored', [204] * 6)
        write_node(self.a, project, 'routine', deleted=True)
        verify('default gone', [204, 204, 409, 409, 404, 404])

    def test_note_proof_expires_on_edit_and_delete(self):
        org = self.shared().context['current']
        actor, session, item = start_note(org)
        pid = org.workspacedefault.project_id
        detail = reverse('desk-note', args=[org.key, pid, item])
        listing = reverse('desk-notes', args=[org.key])
        for version, (action, fields) in enumerate((
            ('edit_note', {'body': 'Replacement'}), ('delete_note', {}),
        ), 1):
            pages = [self.client.get(url).context['login_check'] for url in (listing, detail)]
            apply(actor, pid, session.pk, action, dict(fields, version=version), key=action, note_id=item)
            for page in pages:
                with self.subTest(action=action, url=page['url']):
                    result = self.client.head(page['url'], HTTP_X_DESK_PAGE=page['binding'],
                                              HTTP_X_DESK_STAMP=page['stamp'])
                    deleted = action == 'delete_note' and page['url'] == detail
                    self.assertEqual(result.status_code, 404 if deleted else 409)
                    self.assertNotContains(self.client.get(page['url']), 'Confidential Design',
                                           status_code=404 if deleted else 200)

    def test_mixed_credentials_csrf_stale_forms_and_redirects(self):
        page = self.client.get('/')
        action = page.context['create']
        self.assertEqual(self.client.post(action['url'], {'binding': action['binding']}).status_code, 403)
        for header in ({'HTTP_AUTHORIZATION': 'Bearer nope'}, {'HTTP_X_GOS_TOKEN': 'x'}):
            self.assertEqual(self.client.get('/', **header).status_code, 404)
            self.assertEqual(self.client.post(action['url'], dict(binding=action['binding'],
                csrfmiddlewaretoken=self.client.cookies['csrftoken'].value), **header).status_code, 403)
        for user in (self.b, self.a):
            self.assertEqual(self.post(self.client.get('/').context['sign_out']).url, '/login/')
            self.assertEqual(self.client.get('/').status_code, 302)
            self.assertEqual(self.login(user, '//untrusted.invalid/').url, '/')
            self.assertEqual(self.post(action, name='Bad').status_code, 403)
        self.assertFalse(Organization.objects.filter(name='Bad').exists())


class SetupTests(TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_simultaneous_setup(self):
        user = User.objects.create_user('person')
        org = create_shared(user, 'Example')
        barrier = Barrier(2)

        def setup():
            try:
                barrier.wait(timeout=10)
                return setup_workspace(user, org.pk).project_id
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(setup) for _ in range(2)]
            self.assertEqual(len({f.result(timeout=20) for f in futures}), 1)
        self.assertEqual(Project.objects.count(), 1)


class PageProofTests(TestCase):
    def test_page_proof_requires_same_active_login(self):
        a, b = (User.objects.create_user(name) for name in ('alice', 'bob'))
        self.client.force_login(a)
        check = self.client.get('/').context['login_check']
        url = check['url']
        headers = {'HTTP_X_DESK_PAGE': check['binding'], 'HTTP_X_DESK_STAMP': check['stamp']}
        self.assertEqual(self.client.head(url, **headers).status_code, 204)
        self.assertEqual(self.client.head(url).status_code, 403)
        self.assertEqual(self.client.head(url, HTTP_AUTHORIZATION='Bearer no', **headers).status_code, 403)
        for user in (None, b, a):
            with self.subTest(user=user):
                self.client.logout()
                if user:
                    self.client.force_login(user)
                response = self.client.head(url, **headers)
                self.assertEqual(response.status_code, 403 if user else 302)
                self.assertEqual(response.content, b'')

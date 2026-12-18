from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from rest_framework.test import APIClient

from api.graph import create_project, write_node
from api.identity import authenticate_bearer, issue_credential
from api.models import BotIdentity, Organization, OrganizationGrant, RevisionActor, SessionTransition, Team
from api.sessions import open_session
from apps.notes.models import Revision
from apps.notes.services import apply
from work_history.models import Change, Operation


def grant_creation(owner):
    org = Organization.objects.create(name='Example')
    team = Team.objects.create(organization=org, name='Creators')
    org.membership_set.create(user=owner)
    team.members.add(owner)
    permission = Permission.objects.get(
        content_type__app_label='api', content_type__model='organization', codename='create_project',
    )
    OrganizationGrant.objects.create(team=team, organization=org, permission=permission)


def write_result(*args, **kwargs):
    return apply(*args, key=str(uuid4()), **kwargs)['result']


class KeyedClient(APIClient):
    """Existing CRUD tests submit a fresh command per request."""

    def request(self, **kwargs):
        kwargs.setdefault('HTTP_IDEMPOTENCY_KEY', str(uuid4()))
        return super().request(**kwargs)


class NotesFixture:
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_user('author')
        self.bot = get_user_model().objects.create_user('worker')
        BotIdentity.objects.create(user=self.bot, provider='example')
        grant_creation(self.owner)
        self.project = create_project(owner=self.owner, slug='one', title='One')
        self.pid = self.project.pk
        self.team = self.project.teamgrant_set.first().team
        self.project.organization.membership_set.create(user=self.bot)
        self.team.members.add(self.bot)
        write_node(self.owner, self.project, 'goal', value='Original goal')
        self.key, self.token = issue_credential(self.bot)
        self.actor = authenticate_bearer(self.token)
        self.payload = dict(
            goal_id='goal', based_on_rev=1, brief='Inspect', instruction='Inspect item 3.',
            expected_seconds=600, source='human', source_ref='request-1',
        )
        self.session, _ = open_session(self.actor, self.pid, 'test', **self.payload)
        self.sid = self.session.pk
        self.base = f'/api/v1/projects/{self.pid}/'
        self.human_token = issue_credential(self.owner)[1]
        self.human = authenticate_bearer(self.human_token)
        self.client = self.client_for(self.token)
        self.label = self.write('create_label', {'name': 'Red'})
        self.lid = self.label['id']
        self.nid = self.write('create_note', {'title': 'First'})['id']
        self.note = self.write('add_section', {'body': 'One', 'version': 1}, note_id=self.nid)
        self.section = self.note['sections'][0]['id']
        self.url = self.base + 'notes/' + self.nid
        self.label_url = self.base + 'labels/' + self.lid
        self.section_url = self.url + '/sections/' + self.section

    @staticmethod
    def client_for(token):
        client = KeyedClient()
        client.credentials(HTTP_AUTHORIZATION='Bearer ' + token)
        return client

    def write(self, action, data, **targets):
        return write_result(self.actor, self.pid, self.sid, action, data, **targets)

    def cases(self):
        note = {'note_id': self.nid}
        label = {'label_id': self.lid}
        section = dict(note, section_id=self.section)
        body = {'version': 2, 'body': 'Two'}
        yield 'post', self.base + 'notes', 'create_note', {}, {'title': 'New'}
        yield 'put', self.url, 'replace_note', note, dict(body, title='New', label_ids=[])
        yield 'patch', self.url, 'edit_note', note, body
        yield 'delete', self.url, 'delete_note', note, {'version': 2}
        for mode in ('add', 'remove', 'set', 'clear'):
            data = dict(version=2, mode=mode)
            if mode != 'clear':
                data['label_ids'] = [self.lid]
            yield 'post', self.url + '/labels', 'membership', note, data
        yield 'post', self.url + '/sections', 'add_section', note, body
        for method in ('put', 'patch'):
            yield method, self.section_url, 'edit_section', section, body
            yield method, self.label_url, 'rename_label', label, {'version': 1, 'name': 'Blue'}
        yield 'delete', self.section_url, 'delete_section', section, {'version': 2}
        yield 'post', self.base + 'labels', 'create_label', {}, {'name': 'New'}
        yield 'delete', self.label_url, 'delete_label', label, {'version': 1}

    def assert_clock(self, head, transitions):
        self.project.refresh_from_db()
        self.assertEqual(self.project.head_rev, head)
        actors = RevisionActor.objects.filter(project=self.project).order_by('rev')
        self.assertEqual(list(actors.values_list('rev', flat=True)), list(range(head + 1)))
        rows = SessionTransition.objects.filter(session__project=self.project).order_by('revision__rev')
        self.assertEqual(list(rows.values_list('revision__rev', 'current')), transitions)


class HistoryFixture(NotesFixture):
    def headers(self, key, sid=None):
        return dict(HTTP_IDEMPOTENCY_KEY=key, HTTP_X_WORK_SESSION=str(sid or self.sid))

    def lookup(self, action, key, client=None, sid=None):
        return (client or self.client).get(self.base + 'receipts/' + action, **self.headers(key, sid))

    def submit(self, action, data, key, **targets):
        return apply(self.actor, self.pid, self.sid, action, data, key=key, **targets)

    def event_set(self, operation):
        return {(row.object_model, str(row.object_id), row.kind) for row in operation.changes.all()}

    def counts(self):
        return tuple(model.objects.count() for model in (Operation, Change, Revision))

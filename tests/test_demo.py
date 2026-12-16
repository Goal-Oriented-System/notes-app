"""The demo is optional, scoped, atomic and never repairs or resets an installation."""

import secrets
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.test import TestCase, override_settings

from api.access import AccessDenied, require_access
from api.briefings import assignments, briefing
from api.models import BotIdentity, Credential, Organization, Project, WorkSession
from api.sessions import open_session
from api.workspaces import revoke
from apps.desk.management.commands.seed_demo import individual, seed
from apps.notes.models import Note, Revision
from apps.notes.services import apply
from work_history.history import history
from work_history.models import Change, Operation


User = get_user_model()


class DemoTests(TestCase):
    def test_command_rejects_test_database_and_non_debug_settings(self):
        for debug in (False, True):
            with self.subTest(debug=debug), override_settings(DEBUG=debug):
                with self.assertRaisesMessage(CommandError, 'local development SQLite'):
                    call_command('seed_demo')
        self.assertFalse(User.objects.exists())

    def test_existing_account_is_never_adopted(self):
        User.objects.create_user('demo-owner')
        with self.assertRaisesMessage(CommandError, 'Existing data left unchanged'):
            seed()
        self.assertEqual(User.objects.count(), 1)
        self.assertFalse(Organization.objects.exists())

    def test_failure_after_writes_leaves_an_empty_installation(self):
        with patch('apps.desk.management.commands.seed_demo.write_edge', side_effect=RuntimeError('stop')):
            with self.assertRaisesMessage(RuntimeError, 'stop'):
                seed()
        for model in (User, Organization, Project, Credential, WorkSession, Note, Revision, Operation, Change):
            self.assertFalse(model.objects.exists(), model.__name__)
        self.assertTrue(seed())

    def test_actors_scope_and_interruption(self):
        self.assertTrue(seed())
        self.assertFalse(Credential.objects.filter(revoked_at=None).exists())
        self.assertEqual(BotIdentity.objects.count(), 2)
        for user in User.objects.all():
            self.assertFalse(user.has_usable_password() or user.is_staff or user.is_superuser)
        north = Organization.objects.get(name='North Depot')
        south = Organization.objects.get(name='South Depot')
        self.assertEqual(Organization.objects.count(), 4)
        project = north.workspacedefault.project
        with individual(User.objects.get(username='demo-auditor')) as actor:
            with self.assertRaises(AccessDenied):
                require_access(actor, project, write=True)
            with self.assertRaises(AccessDenied):
                require_access(actor, south.workspacedefault.project)
            task, = assignments(actor, project.pk)['results']
            self.assertEqual(task['outcome'], 'unknown')
            sid = task['latest_session_id']
            packet = briefing(actor, project.pk, sid)
            self.assertEqual(packet['work']['outstanding']['items'][0]['node_id'], 'question')
            work = WorkSession.objects.get(pk=sid)
            self.assertEqual(work.principal.username, 'demo-dispatch')
            self.assertEqual(work.sponsor, north.owner)
            self.assertFalse(work.handoff)
            latest, = history(actor, project.pk, session_id=sid)['results']
            self.assertEqual(latest['operation_id'], packet['assignment']['last_change']['operation_id'])
            revision = Revision.objects.get(operation_id=latest['operation_id'])
            self.assertEqual(revision.before['sections'][0]['body'], 'Expected 4 May')
            self.assertEqual(revision.after['sections'][0]['body'], 'Expected 8 May')

    def test_repeat_preserves_edits_passwords_deletions_and_revocations(self):
        seed()
        org = Organization.objects.get(name='North Depot')
        owner = org.owner
        owner.set_password(secrets.token_urlsafe())
        owner.save(update_fields=['password'])
        revoke(owner, org.pk, User.objects.get(username='demo-auditor'))
        project = org.workspacedefault.project
        with individual(owner) as actor:
            session, _ = open_session(actor, project.pk, 'amend', goal_id='routine',
                                      based_on_rev=project.head_rev, brief='Edit', instruction='Correct',
                                      source='human', expected_seconds=600)
            for note in Note.objects.all():
                action = 'edit_note' if note.title == 'Orchard delivery' else 'delete_note'
                values = {'version': note.version}
                if action == 'edit_note':
                    values['body'] = 'Owner correction'
                apply(actor, project.pk, session.pk, action, values, key=action, note_id=note.pk)

        def snapshot():
            return [list(model.objects.order_by('pk').values()) for model in (
                User, Organization, Project, Credential, WorkSession, Note, Revision, Operation, Change,
            )]

        before = snapshot()
        with self.assertNumQueries(3):  # Savepoint, marker read, release.
            self.assertFalse(seed())
        self.assertEqual(snapshot(), before)
        self.assertEqual(Note.objects.get().body, 'Owner correction')
        self.assertFalse(org.membership_set.filter(user__username='demo-auditor').exists())

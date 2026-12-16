"""One optional, atomic example on a fresh local installation."""

from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from api.graph import write_edge, write_node
from api.identity import authenticate_bearer, issue_credential
from api.models import BotIdentity, Organization, Project, Team, TeamGrant, WorkSession
from api.sessions import close_session, open_session
from api.workspaces import create_shared, invite, join, setup_workspace
from apps.desk.accounts import register
from apps.notes.services import apply


SOURCE = 'seed_demo/delivery'


@contextmanager
def individual(user, **delegation):
    credential, token = issue_credential(user, **delegation)
    try:
        yield authenticate_bearer(token)
    finally:
        credential.revoked_at = timezone.now()
        credential.save(update_fields=['revoked_at'])


def grant(project, name, members, *rights):
    team = Team.objects.create(organization=project.organization, name=name)
    team.members.add(*members)
    for code in rights:
        permission = Permission.objects.get(
            content_type__app_label='api', content_type__model='project', codename=code,
        )
        TeamGrant.objects.create(project=project, team=team, permission=permission)


def assignment(actor, project, brief, instruction, duration):
    project.refresh_from_db()
    session, _ = open_session(
        actor, project.pk, 'delivery', goal_id='routine', based_on_rev=project.head_rev,
        brief=brief, instruction=instruction, expected_seconds=duration, source='human', source_ref=SOURCE,
    )
    return session


@transaction.atomic
def seed():
    User = get_user_model()
    # This is a no-op marker only. Never use an existing identity to provision grants.
    if WorkSession.objects.filter(source_ref=SOURCE, principal__username='demo-dispatch').exists():
        return False
    if User.objects.exists() or Organization.objects.exists() or Project.objects.exists():
        raise CommandError('Use a fresh, migrated demo installation. Existing data left unchanged.')

    owner = User.objects.create_user('demo-owner')
    auditor = User.objects.create_user('demo-auditor')
    for human in (owner, auditor):
        register(human)
    north = create_shared(owner, 'North Depot')
    project = setup_workspace(owner, north.pk).project
    setup_workspace(owner, create_shared(owner, 'South Depot').pk)
    dispatch = User.objects.create_user('demo-dispatch')
    relief = User.objects.create_user('demo-relief')
    for worker in (dispatch, relief):
        BotIdentity.objects.create(user=worker, provider='synthetic')
    for member in (dispatch, relief, auditor):
        join(member, north.pk, invite(owner, north.pk, member).pk)
    grant(project, 'Dispatch', [dispatch, relief], 'view_project', 'change_project')
    grant(project, 'Audit', [auditor], 'view_project', 'view_history')

    pid = project.pk
    with individual(owner) as actor:
        session = assignment(actor, project, 'Plan deliveries', 'Record the provisional schedule.', 600)
        label = apply(actor, pid, session.pk, 'create_label', {'name': 'Incoming'}, key='label')
        delivery = apply(actor, pid, session.pk, 'create_note', {
            'title': 'Orchard delivery', 'body': 'Meet the driver at the north gate.',
            'label_ids': [label['root_id']], 'reason': 'Prepare for the first shipment.',
        }, key='delivery')
        note = apply(actor, pid, session.pk, 'add_section', {
            'version': delivery['version'], 'body': 'Expected 4 May',
        }, key='date', note_id=delivery['root_id'])
        apply(actor, pid, session.pk, 'create_note', {
            'title': 'Receiving checklist', 'body': 'Count the crates and confirm the lot numbers.',
        }, key='checklist')
        close_session(actor, pid, session.pk, 'Confirm the delivery date with dispatch.')

    with individual(dispatch, sponsor=owner, project=project) as actor:
        session = assignment(actor, project, 'Check the date', 'Update the date and flag uncertainty.', 10)
        apply(actor, pid, session.pk, 'edit_section', {
            'version': note['version'], 'body': 'Expected 8 May',
            'reason': 'The carrier rescheduled the truck.',
        }, key='change', note_id=note['root_id'], section_id=note['result']['sections'][0]['id'])
        question = write_node(actor, project, 'question', value='Which delivery year did the carrier mean?',
                              metadata={'state': 'missing'}, based_on_rev=session.opened_rev)
        write_edge(actor, project, 'requires', 'routine', 'question', based_on_rev=question.rev)
        # Leave the assignment without a handoff. Normal expiry records the interruption.
    return True


class Command(BaseCommand):
    help = 'Create optional synthetic work once on an empty local SQLite installation.'

    def handle(self, **options):
        local = settings.BASE_DIR / '.local' / 'beedesk.sqlite3'
        if (not settings.DEBUG or connection.vendor != 'sqlite'
                or Path(connection.settings_dict['NAME']) != local or local.resolve() != local):
            raise CommandError('Only the local development SQLite database is supported.')
        if seed():
            self.stdout.write('Demo created. Set passwords with changepassword demo-owner and '
                              'changepassword demo-auditor. After 10 seconds run expire_sessions.')
        else:
            self.stdout.write('Demo already exists. Nothing changed.')

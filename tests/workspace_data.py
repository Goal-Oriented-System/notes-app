"""Synthetic browser fixtures created exclusively through authorized commands."""

from api.graph import get_project
from api.identity import authenticate_bearer, issue_credential
from api.models import Organization
from api.sessions import open_session
from apps.notes.services import apply


def start_note(org):
    credential, token = issue_credential(org.owner)
    actor = authenticate_bearer(token)
    binding = org.workspacedefault
    project = get_project(actor, binding.project_id)
    session, _ = open_session(actor, project.pk, 'fixture', goal_id=binding.goal_id,
                              based_on_rev=project.head_rev, brief='Example', instruction='Add a note',
                              source='human', expected_seconds=600)
    result = apply(actor, project.pk, session.pk, 'create_note',
                   {'title': 'Private ' + org.name, 'body': 'Confidential ' + org.name}, key='example')
    return actor, session, result['result']['id']


def make_note(org):
    return start_note(org)[2]


if __name__ == '__main__':
    for workspace in Organization.objects.filter(kind='shared'):
        make_note(workspace)

"""Disposable operator and two separate REST clients for inspection_browser.py."""
import json
import time
from datetime import datetime
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.utils import timezone

from api.graph import write_node
from api.identity import issue_credential
from api.models import BotIdentity, Organization, Team, TeamGrant
from api.workspaces import invite, join
from work_history.models import Operation


def provision(org, project):
    workers = []
    for name in ('first', 'second'):
        user = get_user_model().objects.create_user(name)
        BotIdentity.objects.create(user=user, provider='synthetic')
        join(user, org.pk, invite(org.owner, org.pk, user).pk)
        workers.append(user.pk)
    auditor = get_user_model().objects.get(username='bob')
    for name, members, rights in (
        ('Workers', workers, ('view_project', 'change_project')),
        ('Auditors', [auditor.pk], ('view_project', 'view_history')),
    ):
        team = Team.objects.create(organization=org, name=name)
        team.members.add(*members)
        for code in rights:
            TeamGrant.objects.create(project=project, team=team, permission=Permission.objects.get(
                content_type__app_label='api', content_type__model='project', codename=code))


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError('Unexpected worker redirect')


def worker(origin, project, name, run):
    target = urlsplit(origin)
    if target.hostname != '127.0.0.1' or origin != f'http://127.0.0.1:{target.port}':
        raise ValueError('Only a disposable loopback server is supported')
    client = build_opener(ProxyHandler({}), LocalOnly)
    user = get_user_model().objects.get(username=name)
    credential, token = issue_credential(user, sponsor=project.organization.owner, project=project)
    prefix = f'/api/v1/projects/{project.pk}/'

    def request(path, data=None, *, headers=None, method=None, status=200):
        assert path.startswith(prefix)
        req = Request(origin + path, method=method,
                      data=json.dumps(data).encode() if data is not None else None,
                      headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json',
                               **(headers or {})})
        try:
            res = client.open(req, timeout=30)
        except HTTPError as exc:
            res = exc
        with res:
            assert res.status == status, (path, res.status, status)
            return json.load(res)

    try:
        result = run(request, prefix)
    finally:
        credential.revoked_at = timezone.now()
        credential.save(update_fields=['revoked_at'])
        request(prefix + 'sessions/guide', status=403)
    if run is revise:
        check_receipts(request, prefix, result[0], revoked=True)
    return result


def check_receipts(request, base, sid, *, revoked=False):
    path = base + 'receipts/edit_section'
    results = []
    for key, expected in (('june', 200), ('never-used', 404)):
        headers = {'Idempotency-Key': key, 'X-Work-Session': str(sid)}
        results.append(request(path, headers=headers, status=403 if revoked else expected))
    if revoked:
        assert results[0] == results[1]
    else:
        assert results[0]['session_id'] == sid
        assert results[0]['result']['sections'][0]['body'] == 'June <draft>'


def revise(request, base):
    note, = request(base + 'notes')
    url = base + 'notes/' + note['id']
    section, = request(url)['sections']
    assignments = request(base + 'assignments')
    session = request(base + 'sessions', dict(
        goal_id='routine', based_on_rev=assignments['as_of'], brief='Review dates',
        instruction='Check the published dates.', expected_seconds=10, source='human',
    ), headers={'Idempotency-Key': 'work-a'}, status=201)
    path = url + '/sections/' + section['id']
    command = dict(version=note['version'], body='June <draft>', reason='Calendar <revision>')
    headers = {'Idempotency-Key': 'june', 'X-Work-Session': str(session['id'])}
    request(path, command, headers=headers, method='PATCH')
    rev = session['opened_rev']
    request(base + 'nodes', dict(node_id='question', value='Which year?', metadata={'state': 'missing'},
                                 based_on_rev=rev), status=201)
    request(base + 'edges', dict(edge_type='requires', from_name='routine', to_name='question',
                                 based_on_rev=rev + 1), status=201)
    request(base + 'nodes', dict(node_id='routine', value='Updated plan', based_on_rev=rev + 2), status=201)
    time.sleep(max(0, (datetime.fromisoformat(session['expires_at']) - timezone.now()).total_seconds()))
    call_command('expire_sessions')
    call_command('expire_sessions')
    request(path, command, headers=headers, method='PATCH', status=409)
    check_receipts(request, base, session['id'])
    return session['id'], session['principal_id']


def recover(request, base):
    guide = request(base + 'sessions/guide')
    page = request(guide['assignments_url'])
    task = next(t for t in page['results'] if t['goal_id'] == 'routine')
    prior = request(task['session_url'])
    assert prior['status'] == 'expired' and not prior['handoff']
    session = request(guide['sessions_url'], dict(
        goal_id=task['goal_id'], based_on_rev=page['as_of'], brief=prior['brief'],
        instruction=prior['instruction'], source='inference', source_ref=task['session_url'],
        expected_seconds=600,
    ), headers={'Idempotency-Key': 'work-b'}, status=201)
    packet = session['briefing']
    assert packet['previous']['outcome'] == 'unknown'
    assert packet['work']['outstanding']['items'][0]['node_id'] == 'question'
    last = packet['previous']['last_change']
    assert last['stated_reason'] == 'Calendar <revision>'
    assert last['principal_id'] != session['principal_id']
    assert request(last['history_url'])['results'][0]['operation_id'] == last['operation_id']
    return last['operation_id']


def operate(origin, action):
    org = Organization.objects.get(name='North')
    project = org.workspacedefault.project
    if action in ('remove goal', 'restore goal'):
        write_node(org.owner, project, org.workspacedefault.goal_id, value='Updated plan',
                   deleted=action == 'remove goal')
    if action == 'owner':
        return org.owner_id
    if action == 'start':
        provision(org, project)
        sid, actor = worker(origin, project, 'first', revise)
        op = worker(origin, project, 'second', recover)
        return dict(session=sid, actor=actor, operation=op)
    if action == 'revoke':
        project.teamgrant_set.get(permission__codename='view_history').delete()
    return Operation.objects.filter(project=project).count()

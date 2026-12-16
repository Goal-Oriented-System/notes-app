"""Real cross-tab revalidation and HTML submission against disposable Notes."""
import json
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from browser import prepare, runserver
from document_browser import login


# Only synthetic IDs and URLs leave the setup process. A worker supplies
# values the browser itself could never have transmitted verbatim.
SEED = r"""
import json
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.urls import reverse

from api.identity import authenticate_bearer, issue_credential
from api.models import BotIdentity
from api.sessions import open_session
from api.workspaces import create_shared, invite, join, setup_workspace, workspaces
from apps.notes.services import apply

User = get_user_model()
alice, bob = (User.objects.get(username=name) for name in ('alice', 'bob'))
personal = workspaces(alice).get(kind='personal', owner=alice)
org = create_shared(bob, 'Shared')
project = setup_workspace(bob, org.pk).project
worker = User.objects.create_user('worker')
BotIdentity.objects.create(user=worker, provider='fixture')
for user in (worker, alice):
    join(user, org.pk, invite(bob, org.pk, user).pk)
    project.teamgrant_set.get(permission__codename='change_project').team.members.add(user)
other = create_shared(bob, 'Elsewhere')
invite(bob, other.pk, alice)
actor = authenticate_bearer(issue_credential(worker)[1])
session, _ = open_session(actor, project.pk, 'original', goal_id='routine', based_on_rev=1,
                          brief='Prepare', instruction='Create records', source='human', expected_seconds=600)
def write(action, **fields):
    return apply(actor, project.pk, session.pk, action, fields, key=uuid4().hex)['root_id']

def url(action, *ids):
    return reverse('documents:' + action, args=[org.key, project.pk, *ids])

routes = dict(other=reverse('workspace', args=[other.key]), shared=reverse('workspace', args=[org.key]),
              personal=reverse('documents:create_note', args=[personal.key, personal.workspacedefault.project_id]))
for name in ('body', 'title', 'unchanged', 'section', 'draft'):
    note = write('create_note', title='Plan\nA', body='First\r\nSecond\rThird')
    if name == 'draft':
        routes['choose'] = url('membership', note)
    if name == 'section':
        result = apply(actor, project.pk, session.pk, 'add_section', dict(version=1, body='\r\nPart\rA\n'),
                       key='part', note_id=note)['result']
        routes[name] = url('edit_section', note, result['sections'][0]['id'])
    else:
        routes[name] = url('edit_note', note)
    routes['delete_' + name] = url('delete_note', note)
for name in ('Red', 'Green', 'Blue'):
    routes[name] = url('delete_label', write('create_label', name=name))
label = write('create_label', name='Group\r\nA\rB\nC')
routes['label'] = url('rename_label', label)
routes['delete_label'] = url('delete_label', label)
for name, model, field, limit in (('long_title', 'note', 'title', 200), ('long_name', 'label', 'name', 120)):
    target = write('create_' + model, **{field: '😀' * (limit - 1) + '\r'})
    routes[name] = url('edit_note' if model == 'note' else 'rename_label', target)
    routes['delete_' + name] = url('delete_' + model, target)
print(json.dumps(routes))
"""

AUDIT = r"""
import json
from apps.notes.models import Revision
print(json.dumps([
    [r.operation.reason, r.before, r.after, r.operation.changes.count()]
    for r in Revision.objects.filter(operation__reason__startswith='probe-').order_by('operation_id')
]))
"""


def check_reconciliation(page):
    expect(page.get_by_role('alert')).to_be_visible()
    expect(page.locator('main form')).to_have_count(0)
    expect(page.get_by_role('link', name='Reload in a new tab')).to_be_visible()
    # Detect implicit keyboard submission without letting a regression write.
    page.evaluate("""document.addEventListener('submit', event => {
        event.preventDefault()
        window.sent = true
    })""")
    for field in page.locator('main textarea, #id_reason').all():
        expect(field).not_to_be_editable()
        field.press('Enter')
    assert not page.evaluate('Boolean(window.sent)')


def create_conflicts(page, url, shell):
    for changed_retry in (True, False):
        page.goto(url)
        page.locator('#id_title').fill('Draft title')
        if changed_retry:
            # Commit the original command while leaving the same editor open.
            original = page.locator('form.editor').evaluate('f => Object.fromEntries(new FormData(f))')
            assert page.request.post(url, form=original, max_redirects=0).status == 302
            message = 'different change'
        else:
            shell("""
from django.contrib.auth import get_user_model
from api.graph import write_node
from api.workspaces import workspaces
alice = get_user_model().objects.get(username='alice')
write_node(alice, workspaces(alice).get(kind='personal', owner=alice).workspacedefault.project, 'routine', value='Revised')
print('true')
""")
            message = 'assignment changed'
        page.locator('#id_reason').fill('New reason')
        with page.expect_response(lambda r: r.request.method == 'POST') as result:
            page.get_by_role('button', name='Create note').click()
        assert result.value.status == 409
        expect(page.get_by_role('alert')).to_contain_text(message)
        check_reconciliation(page)
        expect(page.locator('#id_reason')).to_have_value('New reason')
        expect(page.locator('#id_title')).to_have_value('Draft title')


def drafts(context, page, owner, base, routes, failures):
    # Prepare normal, invalid and stale drafts before unrelated changes.
    tabs = []
    for kind in ('normal', 'invalid', 'conflict'):
        tab = context.new_page()
        tab.goto(base + routes['draft' if kind == 'conflict' else 'personal'])
        tab.locator('#id_title').fill('  ' if kind == 'invalid' else 'Draft')
        tab.locator('#id_body').fill('Do not lose ' + kind)
        if kind == 'invalid':
            tab.get_by_role('button', name='Create note').click()
            expect(tab.get_by_role('alert')).to_be_visible()
        if kind == 'conflict':
            page.goto(base + routes['draft'])
            page.locator('#id_body').fill('Another tab')
            page.get_by_role('button', name='Save changes').click()
            tab.get_by_role('button', name='Save changes').click()
            expect(tab.get_by_role('alert')).to_contain_text('document changed')
            check_reconciliation(tab)
        tabs.append((kind, tab))

    def snapshot(tab):
        return tab.locator('.editor').evaluate("""editor => [
            editor.tagName, editor.querySelector('small')?.textContent,
            ...Array.from(editor.querySelectorAll('input, textarea'), field => [field.name, field.value])
        ]""")

    def check(event, change):
        originals = []
        for kind, tab in tabs:
            tab.evaluate("document.dispatchEvent(new Event('freeze'))")
            originals.append(snapshot(tab))
        change()
        for (kind, tab), original in zip(tabs, originals, strict=True):
            tab.bring_to_front()
            with tab.expect_response(lambda r: r.request.method == 'HEAD' and r.url == tab.url) as result:
                tab.evaluate("document.dispatchEvent(new Event('resume'))")
            if result.value.status != 204:
                failures.append((kind, event, result.value.status))
                tab.wait_for_function("!document.body.hidden")
            expect(tab.locator('main')).to_be_visible()
            if kind != 'normal' and not tab.get_by_role('alert').is_visible():
                failures.append((kind, event, 'lost message'))
            if snapshot(tab) != original:
                failures.append((kind, event, 'form replaced'))
            if 'Elsewhere' in tab.locator('header').text_content():
                failures.append((kind, event, 'private menu'))

    page.goto(base + '/')
    page.get_by_label('Organization name').fill('Additional')
    check('create', lambda: page.get_by_role('button', name='Create workspace').click())
    page.goto(base + '/')
    check('join', lambda: page.get_by_role('button', name='Accept invitation').click())
    owner.goto(base + routes['other'])
    check('remove', lambda: owner.get_by_role('button', name='Remove member').click())
    revoked = tabs[-1][1]
    revoked.evaluate("document.dispatchEvent(new Event('freeze'))")
    owner.goto(base + routes['shared'])
    owner.locator('.row').filter(has_text='alice').get_by_role('button', name='Remove member').click()
    revoked.bring_to_front()
    revoked.evaluate("document.dispatchEvent(new Event('resume'))")
    expect(revoked.locator('.editor')).to_have_count(0)
    assert revoked.goto(base + routes['draft']).status == 403
    for _, tab in tabs:
        tab.close()


def round_trip(page, base, routes, probe, failures):
    submitted = []
    for name in ('body', 'title', 'unchanged', 'label', 'section', 'long_title', 'long_name'):
        page.goto(base + routes[name])
        if name in ('body', 'title'):
            page.locator('#id_' + name).fill('New ' + name)
        page.locator('#id_reason').fill('probe-' + name)
        with page.expect_response(lambda r: r.request.method == 'POST') as result:
            page.get_by_role('button', name='Save changes').click()
        assert result.value.status == 302
        submitted.append((name, result.value.request))

    rows = probe()
    assert len(rows) == len(submitted)
    for reason, before, after, changes in rows:
        field = reason.removeprefix('probe-')
        if field == 'long_title':
            assert before['title'] == '😀' * 199 + '\r'
        elif field == 'long_name':
            assert before['name'] == '😀' * 119 + '\r'
        elif field == 'label':
            assert before['name'] == 'Group\r\nA\rB\nC'
        else:
            assert before['title'] == 'Plan\nA' and before['body'] == 'First\r\nSecond\rThird'
            if field == 'section':
                assert before['sections'][0]['body'] == '\r\nPart\rA\n'
        expected = dict(before)
        if field in ('title', 'body'):
            expected.update({field: 'New ' + field, 'version': before['version'] + 1})
        if after != expected or changes != int(field in ('title', 'body')):
            failures.append((field, 'saved snapshot or change count'))

    for name, request in submitted:
        page.goto(base + routes['delete_' + name])
        page.get_by_role('button', name='Confirm deletion').click()
        response = page.request.post(request.url, data=request.post_data_buffer, max_redirects=0,
                                     headers={'Content-Type': request.headers['content-type']})
        assert response.status == 302, (name, response.status)
    assert probe() == rows


def label_conflicts(context, page, base, routes):
    other = context.new_page()
    reason = '"Keep <this> & that"'
    for removed, selected in [('Red', ['Blue']), ('Green', []), ('Blue', [])]:
        page.goto(base + routes['choose'])
        for name in [removed, *selected]:
            page.get_by_label(name).check()
        page.locator('#id_reason').fill(reason)
        other.goto(base + routes[removed])
        other.get_by_role('button', name='Confirm deletion').click()
        page.bring_to_front()
        with page.expect_response(lambda r: r.request.method == 'POST') as result:
            page.get_by_role('button', name='Save changes').click()
        assert result.value.status == 409
        check_reconciliation(page)
        expect(page.locator('#id_reason')).to_have_value(reason)
        assert removed not in page.locator('main').inner_text()
        expect(page.locator('main input[type=checkbox]:enabled')).to_have_count(0)
        assert page.locator('main input:checked').count() == len(selected)
        for name in selected:
            expect(page.get_by_label(name)).to_be_checked()
    with page.expect_popup() as popup:
        page.get_by_role('link', name='Reload in a new tab').click()
    expect(popup.value.get_by_text('There are no labels to choose from.')).to_be_visible()
    popup.value.close()
    other.close()


def exercise(directory, browser):
    cmd, password = prepare(directory)

    def shell(source):
        output = subprocess.check_output(cmd + ['shell', '-c', source], cwd=directory, text=True)
        return json.loads(output.splitlines()[-1])

    routes = shell(SEED)
    failures = []
    with runserver(directory, cmd) as base:
        context = browser.new_context()
        page = context.new_page()
        login(page, base, password)
        round_trip(page, base, routes, lambda: shell(AUDIT), failures)
        label_conflicts(context, page, base, routes)
        create_conflicts(page, base + routes['personal'], shell)
        owner = browser.new_page()
        owner.goto(base + '/login/')
        owner.get_by_label('Username').fill('bob')
        owner.get_by_label('Password').fill(password)
        owner.get_by_role('button', name='Sign in').click()
        drafts(context, page, owner, base, routes, failures)
        owner.close()
        context.close()
    assert not failures, failures


if __name__ == '__main__':
    with TemporaryDirectory() as root, sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=shutil.which('chromium'))
        exercise(Path(root), browser)
        browser.close()
    print('Draft retention, text evidence and replay passed.')

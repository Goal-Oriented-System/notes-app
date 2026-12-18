"""B11/B13 unseeded checkpoint. All browser work uses the normal HTML UI."""
import json
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from browser import prepare, runserver
from document_browser import fits, login


TITLE = 'Field log  <Plan>\nDay one'
LABEL = 'Dates  <A>\nReview'
CORRECTED = 'June (year unknown)'
REASON = 'The year still needs confirmation.'
PARENT = 'Meeting date pending confirmation.'


def link(page, name):
    page.get_by_role('link', name=name, exact=True).click()


def button(page, name='Save changes'):
    page.get_by_role('button', name=name, exact=True).click()


def author(page, guest, base, password):
    login(page, base, password)
    guest.goto(base + '/login/')
    guest.get_by_label('Username').fill('bob')
    guest.get_by_label('Password').fill(password)
    button(guest, 'Sign in')
    for org in ('South', 'North'):
        page.goto(base)
        page.get_by_label('Organization name').fill(org)
        button(page, 'Create workspace')
        expect(page.get_by_role('heading', name=org)).to_be_visible()
    north = page.url
    page.get_by_label('Invite by account name').fill('bob')
    button(page, 'Invite')
    guest.goto(base)
    button(guest, 'Accept invitation')
    assert guest.goto(north + 'notes/').status == 404
    page.get_by_role('link', name='Open notes').click()
    link(page, '+ New note')
    page.locator('#id_title').fill(TITLE)
    page.locator('#id_body').fill('Meeting')
    button(page, 'Create note')
    link(page, '+ Add section')
    page.locator('#id_body').fill('May')
    button(page)
    expect(page.get_by_text('May')).to_be_visible()
    record = urlsplit(page.url).path
    link(page, '← Notes')
    link(page, 'Labels')
    link(page, '+ New label')
    page.get_by_label('Label name').fill(LABEL)
    button(page, 'Create label')
    page.goto(base + record)
    link(page, 'Choose labels')
    page.get_by_label('Dates').check()
    button(page)
    expect(page.locator('.chip')).to_have_text(LABEL)
    return record


def correct(page, worker, owner, original, session):
    # A parent correction or a receipt alone cannot prove a section edit.
    link(page, 'Edit section')
    expect(page.locator('#id_body')).to_have_value('June <draft>')
    page.locator('#id_body').fill(CORRECTED)
    page.locator('#id_reason').fill(REASON)
    button(page)
    expect(page.locator('.part .prose')).to_have_text(CORRECTED)
    expect(page.locator('article > .prose')).to_have_text('Meeting')

    link(page, 'Make a correction')
    page.locator('#id_body').fill(PARENT)
    page.locator('#id_reason').fill('Flag the open date in the summary.')
    button(page)
    expect(page.locator('article > .prose')).to_have_text(PARENT)
    expect(page.locator('.part .prose')).to_have_text(CORRECTED)
    record = page.url
    link(page, 'History')
    parent = page.locator('tbody tr').filter(has_text='Flag the open date in the summary.')
    expect(parent).to_contain_text('notes.edit_note')
    link(parent, 'Earlier version')
    expect(page.locator('.saved > .prose')).to_have_text(['Meeting', PARENT])
    expect(page.locator('.part .prose')).to_have_text([CORRECTED, CORRECTED])

    page.goto(record)
    link(page, 'Section history')
    page.get_by_label('Exact action').fill('notes.edit_section')
    button(page, 'Filter')
    timeline = page.url
    rows = page.locator('tbody tr')
    expect(rows).to_have_count(2)
    assert owner != worker['actor']
    section_id = urlsplit(timeline).path.rstrip('/').split('/')[-1]
    bookmarks = []
    for row, attribution, reason, pair in (
        (rows.first, f'Human #{owner}', REASON, ['June <draft>', CORRECTED]),
        (rows.last, f"Bot #{worker['actor']} · Sponsor #{owner}", 'Calendar <revision>', ['May', 'June <draft>']),
    ):
        expect(row.locator('td').nth(1)).to_contain_text(attribution)
        expect(row.locator('td .text').first).to_have_text(reason)
        expect(row).to_contain_text('Update · notes.notesection')
        link(row, 'Earlier version')
        expect(page.locator('.part .prose')).to_have_text(pair)
        expect(page.locator('.part small')).to_have_text([f'Section 1 · notes.notesection · {section_id}'] * 2)
        bookmarks.append(page.url)
        page.goto(timeline)
    corrected, prior = bookmarks
    assert corrected != original and prior == original
    page.goto(session)
    for text in ('Which year?', 'Outcome unknown'):
        expect(page.locator('main')).to_contain_text(text)
    page.goto(record)
    return corrected


def inspect(page, guest, base, record, operator, password):
    link(page, '← Notes')
    page.get_by_label('Search notes').fill('May')
    button(page, 'Search')
    page.get_by_role('link', name='Field log').click()
    expect(page.locator('.chip')).to_have_text(LABEL)
    link(page, 'Edit note')
    page.locator('#id_body').fill('Unsubmitted draft')
    worker = operator('start')
    count = operator('count')
    with page.expect_response(lambda r: r.request.method == 'POST') as result:
        button(page)
    assert result.value.status == 409 and operator('count') == count
    # Both the version and the pinned assignment moved. Assignment
    # admission rejects first. document_browser covers a version-only race.
    expect(page.get_by_role('alert')).to_contain_text('assignment changed')
    expect(page.locator('#id_body')).to_have_value('Unsubmitted draft')
    link(page, 'Cancel')
    link(page, 'History')
    fits(page)
    history = page.url
    expect(page.get_by_text('No reason recorded.').first).to_be_visible()
    page.get_by_label('Actor ID').fill(str(worker['actor']))
    page.get_by_label('Exact action').fill('notes.edit_section')
    button(page, 'Filter')
    expect(page.locator('tbody tr')).to_have_count(1)
    expect(page.get_by_text('Calendar <revision>')).to_be_visible()
    op = f"Operation #{worker['operation']}"
    sid = f"Session #{worker['session']}"
    link(page, op)
    operation = page.url
    page.get_by_role('link', name='Change #').click()
    change = page.url
    expect(page.locator('details[open]')).to_contain_text('June <draft>')
    link(page, 'Earlier version')
    saved = page.url
    expect(page.locator('.part .prose')).to_have_text(['May', 'June <draft>'])
    for selector, text in (('h2.saved-value', TITLE), ('.chip', LABEL)):
        cells = page.locator('.saved ' + selector)
        expect(cells).to_have_count(2)
        for cell in cells.all():
            expect(cell).to_have_css('white-space', 'break-spaces')
            assert cell.text_content().endswith(text)
    fits(page)
    link(page, '← ' + op)
    link(page, sid + ' · Instruction')
    session = page.url
    for text in ('Interrupted', 'Outcome unknown', 'Routine work', 'Updated plan',
                 'Which year?', 'Check the published dates.'):
        expect(page.locator('main')).to_contain_text(text)
    link(page.get_by_role('navigation', name='History'), 'Goal · routine')
    expect(page.get_by_role('heading', name='Goal · routine')).to_be_visible()
    goal = page.url
    link(page, 'GoOSe')
    page.locator('main').get_by_role('link', name='Workspace').click()
    project = page.url
    projects = base + page.get_by_role('navigation', name='History').get_by_role(
        'link', name='Projects', exact=True).get_attribute('href')
    link(page, 'routine')
    link(page, sid)
    link(page, op)
    assert page.url == operation
    operator('remove goal')
    page.reload()
    expect(page.get_by_role('link', name='Current record')).to_have_count(0)
    expect(page.locator('main')).to_contain_text('Current record unavailable')
    assert page.goto(base + record).status == 404
    page.goto(saved)
    expect(page.locator('.part .prose')).to_have_text(['May', 'June <draft>'])
    operator('restore goal')
    page.goto(operation)
    link(page, 'Current record')
    assert page.url == base + record
    assert operator('count') == count
    corrected = correct(page, worker, operator('owner'), saved, session)
    assert operator('count') == count + 2

    guest.goto(page.url)
    expect(guest.get_by_role('link', name='Edit note')).to_have_count(0)
    link(guest, 'History')
    other = guest.context.new_page()
    assert other.goto(corrected).status == 200
    expect(other.locator('.part .prose')).to_have_text(['June <draft>', CORRECTED])
    other.goto(saved)
    for tab in (guest, other):
        expect(tab.locator('main')).to_be_visible()
        expect(tab.locator('main')).to_contain_text('June <draft>')
        tab.evaluate("document.dispatchEvent(new Event('freeze'))")
        expect(tab.locator('body')).to_be_hidden()
    operator('revoke')
    for tab in (guest, other):
        expect(tab.locator('body')).to_be_hidden()
        tab.evaluate("document.dispatchEvent(new Event('resume'))")
        tab.bring_to_front()
        expect(tab.locator('body')).not_to_contain_text('June <draft>')
    expect(guest.get_by_role('heading', name='Workspaces', exact=True)).to_be_visible()
    expect(other.get_by_text('Page unavailable.')).to_be_visible()
    for path in (history, operation, saved, corrected):
        assert guest.goto(path).status in (403, 404)
    page.bring_to_front()
    link(page, 'Delete note')
    button(page, 'Confirm deletion')
    expect(page.get_by_text('No notes in this workspace yet.')).to_be_visible()
    page.goto(operation)
    expect(page.get_by_text('Current record unavailable', exact=False)).to_be_visible()
    page.goto(corrected)
    expect(page.locator('.part .prose')).to_have_text(['June <draft>', CORRECTED])
    page.goto(saved)
    expect(page.locator('.part .prose')).to_have_text(['May', 'June <draft>'])
    # A successful GET alone misses a null Origin on the native logout POST.
    for path in (saved, projects, project, goal, session, history, operation, change):
        if path != saved:
            login(page, base, password)
            assert page.goto(path).status == 200
        page.locator('.account summary').click()
        with page.expect_response(lambda r: r.request.method == 'POST') as result:
            button(page, 'Sign out')
        assert result.value.status == 302 and result.value.request.headers.get('origin') == base
        page.goto(path)
        expect(page.get_by_role('heading', name='Sign in')).to_be_visible()
    return urlsplit(operation).path, [urlsplit(url).path for url in (saved, corrected)]


def exercise(directory, browser):
    expect.set_options(timeout=20000)
    cmd, password = prepare(directory)
    member, reader = browser.new_context(viewport={'width': 375, 'height': 812}), browser.new_context()
    with runserver(directory, cmd) as base:
        record = author(member.new_page(), reader.new_page(), base, password)
    with runserver(directory, cmd) as base:
        def operator(action):
            source = Path(__file__).with_name('inspection_workers.py').read_text()
            source += f'\nprint(json.dumps(operate({base!r}, {action!r})))'
            output = subprocess.check_output(cmd + ['shell', '-c', source], cwd=directory, text=True)
            return json.loads(output.splitlines()[-1])

        page, guest = member.new_page(), reader.new_page()
        page.goto(base + record)
        expect(page.get_by_text('May')).to_be_visible()
        operation, comparisons = inspect(page, guest, base, record, operator, password)
        owner_id = operator('owner')
    # Restart only the temporary copy with a historical mask for the owner.
    with (directory / 'config/settings.py').open('a') as settings:
        settings.write(f'\nNOTES_HISTORY_MASKED_PRINCIPALS = {{{owner_id}}}\n')
    with runserver(directory, cmd) as base:
        page = member.new_page()
        login(page, base, password)
        page.goto(base + operation)
        expect(page.get_by_text('Restricted', exact=True)).to_be_visible()
        for value in ('Calendar <revision>', 'June <draft>', 'Earlier version'):
            expect(page.locator('body')).not_to_contain_text(value)
        for path in comparisons:
            assert page.goto(base + path).status == 404
    member.close()
    reader.close()


if __name__ == '__main__':
    with TemporaryDirectory() as root, sync_playwright() as p:
        browser = p.chromium.launch(executable_path=shutil.which('chromium'))
        exercise(Path(root), browser)
        browser.close()
    print('Unseeded Notes and GoOSe walkthrough passed.')

"""Human editing on a real, disposable Django server, including restarts."""
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from browser import prepare, runserver

# Only the other worker uses a fixture. All human work goes through the UI.
BOT = """
from django.contrib.auth import get_user_model
from api.identity import authenticate_bearer, issue_credential
from api.models import BotIdentity
from api.sessions import open_session
from api.workspaces import invite, join
from apps.notes.models import Note
from apps.notes.services import apply

note = Note.objects.get(title='Shared notebook')
project = note.project
org = project.organization
bot = get_user_model().objects.create_user('helper')
BotIdentity.objects.create(user=bot, provider='example')
join(bot, org.pk, invite(org.owner, org.pk, bot).pk)
project.teamgrant_set.get(permission__codename='change_project').team.members.add(bot)
actor = authenticate_bearer(issue_credential(bot)[1])
session, _ = open_session(actor, project.pk, 'bot', goal_id='routine', based_on_rev=project.head_rev,
                          brief='Update', instruction='Check section', source='human', expected_seconds=300)
apply(actor, project.pk, session.pk, 'edit_section', dict(version=note.version, body='Bot revision'),
      key='bot', note_id=note.pk, section_id=note.sections.get().pk)
"""


def login(page, base, password):
    page.goto(base + '/login/')
    page.get_by_label('Username').fill('alice')
    page.get_by_label('Password').fill(password)
    page.get_by_role('button', name='Sign in').click()
    expect(page.get_by_role('heading', name='Workspaces', exact=True)).to_be_visible()


def fits(page):
    expect(page.locator('main')).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), page.url


def journey(page, base, password, bot):
    def link(name):
        page.get_by_role('link', name=name, exact=True).click()

    def button(name='Save changes'):
        page.get_by_role('button', name=name, exact=True).click()

    def create(title):
        expect(page.get_by_text('No notes in this workspace yet.')).to_be_visible()
        fits(page)
        page.get_by_role('link', name='New note').focus()
        page.keyboard.press('Enter')
        page.get_by_label('Title').fill(title)
        page.keyboard.press('Tab')
        expect(page.locator('#id_body')).to_be_focused()
        page.keyboard.type('Written here')
        fits(page)
        button('Create note')
        expect(page.get_by_role('heading', name=title)).to_be_visible()
        fits(page)
        return urlsplit(page.url).path

    login(page, base, password)
    page.get_by_role('link', name='Personal').last.click()
    page.get_by_role('link', name='Open notes').click()
    personal = create('Private notebook')
    link('← Notes')
    page.get_by_label('Search notes').fill('Written here')
    page.keyboard.press('Enter')
    page.get_by_role('link', name='Private notebook').click()
    link('← Notes')
    link('Labels')
    link('+ New label')
    page.get_by_label('Label name').fill('Topics')
    button('Create label')
    link('← Notes')
    page.get_by_role('link', name='Private notebook').click()
    link('Choose labels')
    page.get_by_label('Topics').check()
    button()
    expect(page.locator('.chip')).to_have_text('Topics')
    link('← Notes')
    link('Labels')
    link('Rename')
    page.get_by_label('Label name').fill('Tasks')
    button()
    link('Delete')
    button('Confirm deletion')
    expect(page.get_by_role('alert')).to_contain_text('still linked')
    link('Cancel')
    link('← Notes')
    page.get_by_role('link', name='Private notebook').click()
    expect(page.locator('.chip')).to_have_text('Tasks')
    expect(page.get_by_text('Version 2')).to_be_visible()
    link('Choose labels')
    page.get_by_label('Tasks').uncheck()
    button()
    link('← Notes')
    link('Labels')
    link('Delete')
    button('Confirm deletion')
    expect(page.get_by_text('No labels yet.')).to_be_visible()
    page.goto(base)
    page.get_by_label('Organization name').fill('Notebook club')
    button('Create workspace')
    page.get_by_role('link', name='Open notes').click()
    shared = create('Shared notebook')
    link('+ Add section')
    page.get_by_label('Text:', exact=True).fill('First')
    button()
    link('Edit section')
    page.get_by_label('Text:', exact=True).fill('Second')
    button()
    link('Edit note')
    page.get_by_label('Text:', exact=True).fill('Unsaved draft')
    bot()
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    button()
    expect(page.get_by_role('alert')).to_contain_text('document changed')
    expect(page.locator('#id_body')).to_have_value('Unsaved draft')
    fits(page)
    with page.expect_popup() as popup:
        link('Compare the current note')
    comparison = popup.value
    expect(comparison.get_by_text('Bot revision')).to_be_visible()
    expect(comparison.get_by_text('Written here')).to_be_visible()
    comparison.close()
    page.bring_to_front()
    expect(page.locator('#id_body')).to_have_value('Unsaved draft')
    link('Cancel')
    expect(page.get_by_text('Bot revision')).to_be_visible()
    link('Make a correction')
    page.locator('#id_body').fill('Corrected draft')
    button()
    expect(page.get_by_text('Corrected draft')).to_be_visible()
    expect(page.get_by_text('Bot revision')).to_be_visible()
    return personal, shared


def exercise(directory, browser):
    cmd, password = prepare(directory)

    def worker():
        subprocess.run(cmd + ['shell', '-c', BOT], cwd=directory, check=True)

    with runserver(directory, cmd) as base:
        phone = browser.new_page(viewport={'width': 375, 'height': 812})
        personal, shared = journey(phone, base, password, worker)
        phone.close()
    for seeded in (False, True):
        if seeded:
            source = Path(__file__).with_name('workspace_data.py').read_text()
            subprocess.run(cmd + ['shell', '-c', "exec(" + repr(source) + ", {'__name__':'__main__'})"],
                           cwd=directory, check=True)
        with runserver(directory, cmd) as base:
            page = browser.new_page()
            login(page, base, password)
            page.goto(base + personal)
            expect(page.get_by_text('Written here')).to_be_visible()
            page.goto(base + shared)
            expect(page.get_by_text('Corrected draft')).to_be_visible()
            expect(page.get_by_text('Bot revision')).to_be_visible()
            if seeded:
                for target in ('section', 'note'):
                    page.get_by_role('link', name='Delete ' + target, exact=True).click()
                    page.get_by_role('button', name='Confirm deletion').click()
                expect(page.get_by_role('heading', name='Notes')).to_be_visible()
                expect(page.get_by_role('link', name='Shared notebook')).to_have_count(0)
                expect(page.get_by_role('link', name='Private Notebook club')).to_be_visible()
            page.close()


if __name__ == '__main__':
    with TemporaryDirectory() as root, sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=shutil.which('chromium'))
        exercise(Path(root), browser)
        browser.close()
    print('Notes editing and restart walkthrough passed.')

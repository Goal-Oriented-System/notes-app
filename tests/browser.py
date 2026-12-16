"""Local Chromium walkthrough on a disposable copy. Run with Playwright installed."""
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from urllib.error import URLError

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def journey(browser, base, password, seed_notes):
    owner = browser.new_context(base_url=base)
    guest = browser.new_context(base_url=base)

    def login(tab, name):
        tab.goto('/login/')
        tab.get_by_label('Username').fill(name)
        tab.get_by_label('Password').fill(password)
        tab.get_by_role('button', name='Sign in').click()
        expect(tab.get_by_role('heading', name='Workspaces', exact=True)).to_be_visible()

    tab = owner.new_page()
    login(tab, 'alice')
    personal = owner.new_page()
    personal.goto(tab.get_by_role('link', name='Personal').last.get_attribute('href'))
    personal.get_by_role('link', name='Open notes').click()
    expect(personal.get_by_text('No notes in this workspace yet.')).to_be_visible()
    shared = []
    for name in ('North', 'South'):
        tab.goto('/')
        tab.get_by_label('Organization name').fill(name)
        tab.get_by_role('button', name='Create workspace').click()
        expect(tab.get_by_role('heading', name=name)).to_be_visible()
        shared.append(tab.url)
        # Creating a workspace invalidates the other tab's menu. Its reload
        # signals a visibility check that can otherwise interrupt the next click.
        expect(personal.locator('.menu a').filter(has_text=name)).to_have_count(1)
        expect(personal.locator('main')).to_be_visible()
    north = owner.new_page()
    north.goto(shared[0])
    north.get_by_role('link', name='View projects').click()
    north.reload()
    expect(north.get_by_role('heading', name='GoOSe projects')).to_be_visible()
    north.go_back()
    expect(north.get_by_role('heading', name='North')).to_be_visible()
    personal.reload()
    expect(personal.get_by_role('heading', name='Notes')).to_be_visible()
    expect(tab.get_by_role('heading', name='South')).to_be_visible()

    other = guest.new_page()
    login(other, 'bob')
    assert other.goto(shared[0]).status == 404
    north.get_by_label('Invite by account name').fill('bob')
    north.get_by_role('button', name='Invite').click()
    other.goto('/')
    other.get_by_role('button', name='Accept invitation').click()
    expect(other.get_by_text('No projects available.', exact=False)).to_be_visible()
    assert other.goto(shared[0] + 'notes/').status == 404
    seed_notes()
    north.evaluate("window.dispatchEvent(new Event('focus'))")
    north.get_by_role('button', name='Grant project access').click()
    expect(north.get_by_role('button', name='Grant project access')).to_have_count(0)
    assert other.goto(shared[0] + 'notes/').status == 200

    disclosures = []
    # Capture immediately, without focusing, resuming or waiting for a redirect.
    background_titles = {}

    def freeze(path, forbidden, context=guest):
        page = context.new_page()
        assert page.goto(path).status == 200
        expect(page.locator('main')).to_be_visible()
        page.on('console', lambda event: disclosures.append(path) if event.text == 'disclosure' else None)
        page.evaluate('''text => {
            const body = document.body
            if (!body.textContent.includes(text)) throw Error('Missing fixture')
            let armed = false
            document.addEventListener('freeze', () => { armed = true })
            new MutationObserver(() => {
                if (armed && !body.hidden && body.textContent.includes(text)) console.log('disclosure')
            }).observe(body, {attributes: true, attributeFilter: ['hidden']})
        }''', forbidden)
        # Headless Chromium can acknowledge CDP freeze without emitting
        # a lifecycle event. Dispatch it explicitly and verify the page is hidden.
        page.evaluate("document.dispatchEvent(new Event('freeze'))")
        expect(page.locator('body')).to_be_hidden()
        return page

    def resume(page):
        expect(page.locator('body')).to_be_hidden()
        page.evaluate("document.dispatchEvent(new Event('resume'))")
        page.bring_to_front()
        return page

    note_url = other.get_by_role('link', name='Private North').get_attribute('href')
    protected = [freeze(note_url, 'Confidential North') for _ in range(2)]
    listing = freeze('/', 'North')
    controls = freeze(shared[0], 'Remove member', owner)
    personal_link = other.get_by_role('link', name='Personal', include_hidden=True).first
    personal_guest = freeze(personal_link.get_attribute('href'), 'North')
    north.get_by_role('button', name='Remove member').click()
    expect(north.get_by_role('button', name='Remove member')).to_have_count(0)
    for name, page in [('removed', protected[0]), ('list', listing), ('owner', controls),
                       ('personal', personal_guest)]:
        background_titles[name] = page.title()
    denied = resume(protected[0])
    expect(denied.get_by_text('Confidential North')).to_have_count(0)
    expect(denied.get_by_text('Page unavailable.')).to_be_visible()
    expect(resume(listing).locator('main')).not_to_contain_text('North')
    expect(resume(personal_guest).get_by_role('heading', name='Personal')).to_be_visible()
    expect(resume(controls).get_by_role('heading', name='North')).to_be_visible()
    expect(controls.get_by_text('Remove member')).to_have_count(0)
    assert other.reload().status == 404
    north.get_by_label('Invite by account name').fill('bob')
    north.get_by_role('button', name='Invite').click()
    expect(north.get_by_role('button', name='Cancel invitation')).to_be_visible()
    other.goto('/')
    other.get_by_role('button', name='Accept invitation').click()
    expect(other.get_by_text('No projects available.', exact=False)).to_be_visible()
    background_titles['rejoined without grant'] = protected[1].title()
    expect(resume(protected[1]).get_by_text('Confidential North')).to_have_count(0)
    expect(protected[1].get_by_text('Page unavailable.')).to_be_visible()
    assert other.goto(note_url).status == 404
    assert not disclosures, disclosures
    # A revalidation may already be replacing the stale owner page.
    # Wait for the rejoined member instead of racing a forced reload.
    north.evaluate("window.dispatchEvent(new Event('focus'))")
    north.get_by_role('button', name='Remove member').click()
    expect(north.get_by_role('button', name='Remove member')).to_have_count(0)

    private = []
    for index, name in enumerate(('North', 'South')):
        document = owner.new_page()
        if index:
            # Simulate a suspended document missing every cross-tab notification.
            document.add_init_script("window.addEventListener('storage', e => e.stopImmediatePropagation())")
        document.goto(shared[index] + 'notes/')
        document.get_by_role('link', name='Private ' + name).click()
        expect(document.get_by_text('Confidential ' + name)).to_be_visible()
        private.append(document)
    private[1].evaluate("document.dispatchEvent(new Event('freeze'))")
    expect(private[1].locator('body')).to_be_hidden()
    tab.bring_to_front()
    assert owner.request.post('/logout/').status == 403
    tab.locator('.account summary').click()
    tab.get_by_role('button', name='Sign out').click()
    expect(tab.get_by_role('heading', name='Sign in')).to_be_visible()
    background_titles['signed out'] = private[1].title()
    private[0].bring_to_front()
    expect(private[0].get_by_text('Confidential North')).not_to_be_visible()
    expect(private[0].get_by_role('heading', name='Sign in')).to_be_visible()
    personal.bring_to_front()
    expect(personal.get_by_role('heading', name='Sign in')).to_be_visible()
    tab.go_back()
    expect(tab.get_by_role('heading', name='Sign in')).to_be_visible()
    login(tab, 'bob')
    background_titles['changed account'] = private[1].title()
    resume(private[1])
    expect(private[1].get_by_text('Confidential South')).not_to_be_visible()
    expect(private[1].get_by_text('Confidential South')).to_have_count(0)
    expect(private[1].get_by_role('heading', name='Sign in').or_(
        private[1].get_by_role('heading', name='Workspaces', exact=True))).to_be_visible()
    assert north.goto(shared[0]).status == 404
    assert set(background_titles.values()) == {'Workspaces · BeeDesk'}, background_titles
    owner.close()
    guest.close()


def copy_host(directory):
    for name in ('apps', 'config', 'templates', 'static'):
        shutil.copytree(ROOT / name, directory / name, ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy(ROOT / 'manage.py', directory)


def prepare(directory):
    copy_host(directory)
    password = secrets.token_urlsafe()
    cmd = [os.environ.get('HOST_PYTHON', sys.executable), 'manage.py']
    for args in (['migrate', '--noinput', '-v0'], *[
        ['createsuperuser', '--noinput', '--username', user, '--email', f'{user}@example.org']
        for user in ('alice', 'bob')
    ]):
        subprocess.run(cmd + args, cwd=directory, check=True,
                       env=dict(os.environ, DJANGO_SUPERUSER_PASSWORD=password))
    return cmd, password


@contextmanager
def runserver(directory, cmd):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        address = f'127.0.0.1:{sock.getsockname()[1]}'
    base = 'http://' + address
    server = subprocess.Popen(cmd + ['runserver', address, '--noreload'], cwd=directory)
    try:
        for _ in range(80):
            try:
                with urlopen(base, timeout=2):
                    break
            except URLError:
                time.sleep(.2)
        else:
            raise RuntimeError('Django never became ready')
        yield base
    finally:
        server.terminate()
        server.wait(timeout=10)


def exercise(directory):
    cmd, password = prepare(directory)
    with runserver(directory, cmd) as base:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=shutil.which('chromium'))
            def seed_notes():
                source = (ROOT / 'tests/workspace_data.py').read_text()
                subprocess.run(cmd + ['shell', '-c', "exec(" + repr(source) + ", {'__name__':'__main__'})"],
                               cwd=directory, check=True)
            journey(browser, base, password, seed_notes)
            browser.close()


if __name__ == '__main__':
    with TemporaryDirectory() as root:
        exercise(Path(root))
    print('Chromium walkthrough passed.')

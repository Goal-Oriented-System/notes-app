"""Local Chromium walkthrough on a disposable copy. Run with Playwright installed."""
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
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
    north.reload()
    north.get_by_role('button', name='Grant project access').click()
    expect(north.get_by_role('button', name='Grant project access')).to_have_count(0)
    assert other.goto(shared[0] + 'notes/').status == 200
    north.get_by_role('button', name='Remove member').click()
    expect(north.get_by_role('button', name='Remove member')).to_have_count(0)
    assert other.reload().status == 404

    seed_notes()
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
    suspended = owner.new_cdp_session(private[1])
    suspended.send('Page.setWebLifecycleState', {'state': 'frozen'})
    tab.bring_to_front()
    assert owner.request.post('/logout/').status == 403
    tab.locator('.account summary').click()
    tab.get_by_role('button', name='Sign out').click()
    expect(tab.get_by_role('heading', name='Sign in')).to_be_visible()
    private[0].bring_to_front()
    expect(private[0].get_by_text('Confidential North')).not_to_be_visible()
    expect(private[0].get_by_role('heading', name='Sign in')).to_be_visible()
    personal.bring_to_front()
    expect(personal.get_by_role('heading', name='Sign in')).to_be_visible()
    tab.go_back()
    expect(tab.get_by_role('heading', name='Sign in')).to_be_visible()
    login(tab, 'bob')
    suspended.send('Page.setWebLifecycleState', {'state': 'active'})
    private[1].bring_to_front()
    expect(private[1].get_by_text('Confidential South')).not_to_be_visible()
    expect(private[1].get_by_text('Confidential South')).to_have_count(0)
    expect(private[1].get_by_role('heading', name='Sign in').or_(
        private[1].get_by_role('heading', name='Workspaces', exact=True))).to_be_visible()
    assert north.goto(shared[0]).status == 404
    owner.close()
    guest.close()


def exercise(directory):
    for name in ('apps', 'config', 'templates', 'static'):
        shutil.copytree(ROOT / name, directory / name, ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy(ROOT / 'manage.py', directory)
    password = secrets.token_urlsafe()
    cmd = [os.environ.get('HOST_PYTHON', sys.executable), 'manage.py']
    for args in (['migrate', '--noinput', '-v0'], *[
        ['createsuperuser', '--noinput', '--username', user, '--email', f'{user}@example.org']
        for user in ('alice', 'bob')
    ]):
        subprocess.run(cmd + args, cwd=directory, check=True,
                       env=dict(os.environ, DJANGO_SUPERUSER_PASSWORD=password))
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
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=shutil.which('chromium'))
            def seed_notes():
                source = (ROOT / 'tests/workspace_data.py').read_text()
                subprocess.run(cmd + ['shell', '-c', "exec(" + repr(source) + ", {'__name__':'__main__'})"],
                               cwd=directory, check=True)
            journey(browser, base, password, seed_notes)
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)


if __name__ == '__main__':
    with TemporaryDirectory() as root:
        exercise(Path(root))
    print('Chromium walkthrough passed.')

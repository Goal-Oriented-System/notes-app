"""Two real server processes against one private, temporary installation."""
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
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright


@contextmanager
def runserver(directory):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        address = f'127.0.0.1:{sock.getsockname()[1]}'
    base = 'http://' + address
    server = subprocess.Popen([sys.executable, 'manage.py', 'runserver', address, '--noreload'], cwd=directory)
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


def journey(browser, directory, password, width):
    def login(base):
        page = browser.new_context(viewport={'width': width, 'height': 840}).new_page()
        page.set_default_timeout(5000)
        page.goto(base)
        page.get_by_label('Username').fill('local')
        page.get_by_label('Password').fill(password)
        page.get_by_role('button', name='Sign in').click()
        page.get_by_role('link', name='Notebook').click()
        return page

    def click(text):
        page.get_by_role('link', name=text, exact=True).click()

    def save(button='Save changes'):
        page.get_by_role('button', name=button, exact=True).click()

    with runserver(directory) as base:
        page = login(base)
        folder = urlsplit(page.url).path
        assert folder.startswith('/folders/f-')
        click('+ New note')
        page.get_by_label('Title').fill('Meeting log')
        page.get_by_label('Text:', exact=True).fill('Agenda')
        save('Create note')
        note = urlsplit(page.url).path
        assert note.startswith(folder + 'n-')
        click('+ Add section')
        page.get_by_label('Text:', exact=True).fill('Decision')
        save()
        draft = page.context.new_page()
        draft.goto(page.url)
        draft.get_by_role('link', name='Edit section').click()
        draft.get_by_label('Text:', exact=True).fill('Draft <uncommitted>\nline two')
        click('Edit section')
        section = urlsplit(page.url).path
        assert section.startswith(note + 'sections/s-')
        page.get_by_label('Text:', exact=True).fill('Approved today')
        save()
        with draft.expect_response(lambda response: response.request.method == 'POST') as saved:
            draft.get_by_role('button', name='Save changes').click()
        assert saved.value.status == 409
        expect(draft.get_by_label('Text:', exact=True)).to_have_value('Draft <uncommitted>\nline two')
        expect(draft.get_by_role('button', name='Save changes')).to_have_count(0)
        draft.close()
        click('← Notes')
        click('Labels')
        click('+ New label')
        page.get_by_label('Label name').fill('Initial')
        save('Create label')
        click('Rename')
        label = urlsplit(page.url).path
        assert label.startswith(folder + 'labels/l-')
        page.get_by_label('Label name').fill('Reviewed')
        save()
        click('← Notes')
        page.get_by_role('link', name='Meeting log').click()
        click('Choose labels')
        membership = urlsplit(page.url).path
        key = page.get_by_label('Reviewed').get_attribute('value')
        assert key == label.split('/')[-3]
        page.get_by_label('Reviewed').check()
        save()
        expect(page.locator('.chip')).to_have_text('Reviewed')
        page.context.close()

    with runserver(directory) as base:
        page = login(base)
        assert urlsplit(page.url).path == folder
        for path, field, value in [(section, 'Text:', 'Approved today'), (label, 'Label name', 'Reviewed')]:
            assert page.goto(base + path).status == 200
            expect(page.get_by_label(field)).to_have_value(value)
        assert page.goto(base + membership).status == 200
        expect(page.get_by_label('Reviewed')).to_be_checked()
        expect(page.get_by_label('Reviewed')).to_have_value(key)
        assert page.goto(base + note).status == 200
        expect(page.locator('.chip')).to_have_text('Reviewed')
        assert page.goto(base + folder).status == 200
        page.get_by_label('Search notes').fill('Approved today')
        save('Search')
        page.get_by_role('link', name='Meeting log').click()
        expect(page.locator('.chip')).to_have_text('Reviewed')
        assert urlsplit(page.url).path == note
        expect(page.locator('.part .prose')).to_have_text('Approved today')
        expect(page.locator('main')).not_to_contain_text('History')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        click('Delete note')
        save('Confirm deletion')
        expect(page.locator('main')).to_contain_text('No notes')
        click('Labels')
        click('Delete')
        save('Confirm deletion')
        expect(page.locator('main')).to_contain_text('No labels')
        for path in (note, membership, section, label):
            assert page.goto(base + path).status == 404
        page.context.close()


def exercise(directory):
    root = Path(__file__).resolve().parents[1]
    for name in ('config', 'templates'):
        shutil.copytree(root / name, directory / name, ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy(root / 'manage.py', directory)
    cmd = [sys.executable, 'manage.py']
    subprocess.run(cmd + ['migrate', '--noinput', '-v0'], cwd=directory, check=True)
    password = secrets.token_urlsafe()
    seed = """import os
from django.contrib.auth import get_user_model
from beedesk_notes.models import Folder
user = get_user_model().objects.create_user('local', password=os.environ['DEMO_PASSWORD'])
Folder.objects.create(name='Notebook', owner=user)
"""
    subprocess.run(cmd + ['shell', '-c', seed], cwd=directory, check=True,
                   env={**os.environ, 'DEMO_PASSWORD': password})
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_BIN'))
        try:
            for width in (1280, 375):
                journey(browser, directory, password, width)
                print(f'Chromium restart and document lifecycle passed at {width}px.')
        finally:
            browser.close()


if __name__ == '__main__':
    with TemporaryDirectory() as temp:
        exercise(Path(temp))

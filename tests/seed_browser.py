"""Optional seed on a separate disposable host. No login shortcuts."""
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from browser import copy_host, runserver


def sign_in(browser, base, username, password):
    page = browser.new_page(base_url=base)
    page.goto('/')
    page.get_by_label('Username').fill(username)
    page.get_by_label('Password').fill(password)
    page.get_by_role('button', name='Sign in').click()
    expect(page.get_by_role('heading', name='Workspaces', exact=True)).to_be_visible()
    return page


def exercise(directory, browser):
    copy_host(directory)
    cmd = [os.environ.get('HOST_PYTHON', sys.executable), 'manage.py']

    def manage(*args, **options):
        subprocess.run(cmd + list(args), cwd=directory, check=True, **options)

    manage('migrate', '--noinput', '-v0')
    manage('seed_demo')
    passwords = {user: secrets.token_urlsafe() for user in ('demo-owner', 'demo-auditor')}
    for user, password in passwords.items():
        manage('shell', '-c', '''
import os
from django.contrib.auth import get_user_model
user = get_user_model().objects.get(username=os.environ["DEMO_USER"])
assert not user.has_usable_password()
user.set_password(os.environ["DEMO_PASSWORD"])
user.save(update_fields=["password"])
''', env=dict(os.environ, DEMO_USER=user, DEMO_PASSWORD=password))

    with runserver(directory, cmd) as base:
        page = sign_in(browser, base, 'demo-owner', passwords['demo-owner'])
        main = page.locator('main')
        south = main.get_by_role('link', name='South Depot').get_attribute('href')
        main.get_by_role('link', name='North Depot').click()
        north = urlsplit(page.url).path
        main.get_by_role('link', name='Open notes').click()
        main.get_by_role('link', name='Orchard delivery').click()
        note = urlsplit(page.url).path
        expect(main).to_contain_text('Expected 8 May')
        main.get_by_role('link', name='Edit note').click()
        page.locator('#id_body').fill('Meet outside the gate.')
        main.get_by_role('button', name='Save changes').click()
        expect(main).to_contain_text('Meet outside the gate.')
        page.close()

    manage('seed_demo')
    with runserver(directory, cmd) as base:
        auditor = sign_in(browser, base, 'demo-auditor', passwords['demo-auditor'])
        expect(auditor.locator('main')).not_to_contain_text('South Depot')
        assert auditor.goto(south).status == 404
        assert auditor.goto(note).status == 200
        expect(auditor.locator('main')).to_contain_text('Meet outside the gate.')
        expect(auditor.get_by_role('link', name='Edit note')).to_have_count(0)
        auditor.get_by_role('link', name='History', exact=True).click()
        expect(auditor.locator('main')).to_contain_text('The carrier rescheduled the truck.')
        bookmark = auditor.url
        owner = sign_in(browser, base, 'demo-owner', passwords['demo-owner'])
        owner.goto(north)
        member = owner.locator('.row').filter(has_text='demo-auditor')
        member.get_by_role('button', name='Remove member').click()
        expect(owner.locator('main')).not_to_contain_text('demo-auditor')
        assert auditor.goto(bookmark).status == 404


if __name__ == '__main__':
    with TemporaryDirectory() as root, sync_playwright() as p:
        browser = p.chromium.launch(executable_path=shutil.which('chromium'))
        exercise(Path(root), browser)
        browser.close()
    print('Seeded Chromium walkthrough passed.')

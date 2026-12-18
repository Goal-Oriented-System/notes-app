"""Exercise real processes with a private copy of only the host source."""

import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def exercise(directory):
    for name in ('apps', 'config', 'templates', 'static'):
        shutil.copytree(ROOT / name, directory / name, ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy(ROOT / 'manage.py', directory)
    env = {k: v for k, v in os.environ.items() if k in ('PATH', 'HOME', 'SYSTEMROOT', 'LANG')}
    env['DATABASE_URL'] = 'invalid://must-be-ignored'
    cmd = [sys.executable, 'manage.py']

    def run(*args, **extra):
        subprocess.run([*cmd, *args], cwd=directory, env={**env, **extra}, check=True)

    run('migrate', '--noinput', '--verbosity=0')
    run('createsuperuser', '--noinput', '--username', 'local', '--email', 'local@example.invalid',
        DJANGO_SUPERUSER_PASSWORD=secrets.token_urlsafe())
    for _ in range(2):
        run('migrate', '--noinput', '--verbosity=0')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            address = '127.0.0.1:%d' % sock.getsockname()[1]
        server = subprocess.Popen([*cmd, 'runserver', address, '--noreload'], cwd=directory, env=env)
        try:
            deadline = time.monotonic() + 20
            while True:
                if server.poll() is not None:
                    raise RuntimeError('runserver exited before serving the home page')
                try:
                    with urlopen('http://' + address + '/', timeout=2) as response:
                        if response.status != 200 or b'BeeDesk' not in response.read():
                            raise AssertionError('Unexpected landing page')
                    break
                except URLError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.2)
        finally:
            server.terminate()
            server.wait(timeout=10)
        run('shell', '-c', 'from django.contrib.auth import get_user_model; '
            'get_user_model().objects.get(username="local", is_superuser=True)')


if __name__ == '__main__':
    with TemporaryDirectory() as temp:
        exercise(Path(temp))
    print('Two server starts, one persisted account.')

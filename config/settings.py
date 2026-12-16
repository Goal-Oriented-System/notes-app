"""Local development only. Never read a deployment database URL."""

import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / '.local'
DATA_DIR.mkdir(mode=0o700, exist_ok=True)
key_path = DATA_DIR / 'secret-key'
if not key_path.exists():
    try:
        with key_path.open('x') as key_file:
            key_file.write(secrets.token_urlsafe(64))
    except FileExistsError:
        pass
SECRET_KEY = key_path.read_text().strip()

DEBUG = True
ALLOWED_HOSTS = ['localhost', '127.0.0.1', '[::1]']
ROOT_URLCONF = 'config.urls'
WSGI_APPLICATION = 'config.wsgi.application'
ASGI_APPLICATION = 'config.asgi.application'
INSTALLED_APPS = [
    'apps.desk',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.staticfiles',
    'rest_framework',
    'api.apps.ApiConfig',
    'work_history',
    'apps.notes',
]
WORK_HISTORY_ADAPTERS = ('apps.notes.history',)
NOTES_HISTORY_MASKED_PRINCIPALS = frozenset()
AUTHENTICATION_BACKENDS = ['api.access.ProjectBackend']
MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]
TEMPLATES = [{
    'BACKEND': 'django.template.backends.django.DjangoTemplates',
    'DIRS': [BASE_DIR / 'templates'],
    'APP_DIRS': True,
    'OPTIONS': {'context_processors': [
        'django.template.context_processors.request',
        'django.contrib.auth.context_processors.auth',
    ]},
}]
STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
USE_TZ = True
TIME_ZONE = 'UTC'
DATABASES = {'default': {
    'ENGINE': 'django.db.backends.sqlite3',
    'NAME': DATA_DIR / 'beedesk.sqlite3',
}}
LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'home'

# Explicit local host policy. No group or global user receives a new grant.
NOTES_HISTORY_AUDITORS = True
NOTES_HISTORY_HIDDEN = {}
WORK_HISTORY_BROWSER_ROUTES = ('desk-note', 'desk-label', 'desk-saved')

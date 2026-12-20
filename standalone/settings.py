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
ROOT_URLCONF = 'standalone.urls'
WSGI_APPLICATION = 'standalone.wsgi.application'
ASGI_APPLICATION = 'standalone.asgi.application'
INSTALLED_APPS = [
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.staticfiles',
    'notes',
]
NOTES_MODEL_MODULE = 'standalone.models'
NOTES_POLICY = 'standalone.policy.OwnerPolicy'
NOTES_INTEGRATION = 'standalone.notes_integration.StandaloneIntegration'
MIGRATION_MODULES = {'notes': 'standalone.migrations.notes'}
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
    'DIRS': [BASE_DIR / 'standalone' / 'templates'],
    'APP_DIRS': True,
    'OPTIONS': {'context_processors': [
        'django.template.context_processors.request',
        'django.contrib.auth.context_processors.auth',
    ]},
}, {
    'BACKEND': 'django.template.backends.jinja2.Jinja2',
    'DIRS': [BASE_DIR / 'standalone' / 'templates'],
    'APP_DIRS': False,
    'OPTIONS': {'environment': 'notes.environment.environment'},
}]
STATIC_URL = '/static/'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
USE_TZ = True
TIME_ZONE = 'UTC'
DATABASES = {'default': {
    'ENGINE': 'django.db.backends.sqlite3',
    'NAME': DATA_DIR / 'standalone.sqlite3',
    'OPTIONS': {'transaction_mode': 'IMMEDIATE'},
}}
LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'home'
NOTES_BASE_TEMPLATE = 'notes_shell.html'

"""Explicit opt-in to a disposable, loopback-only PostgreSQL test service."""

import os

from .settings import *  # noqa: F403

DATABASES = {'default': {
    'ENGINE': 'django.db.backends.postgresql',
    'HOST': '127.0.0.1',
    'PORT': int(os.environ['EXAMPLE_TEST_PGPORT']),
    'USER': 'postgres',
    'PASSWORD': os.environ['EXAMPLE_TEST_PGPASSWORD'],
    'NAME': 'example_ci',
}}

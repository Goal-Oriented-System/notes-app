# Notes for Django

Notes is a reusable Django application for notes, sections, labels and note-label relationships. The `notes/` package contains domain models, validation, services, views, URLs, templates and static assets. `standalone/` is a runnable example installation; it owns its concrete models, private notebook scopes, permissions, migrations and local replay journal. The wheel contains only the reusable app.

## Model ownership

The app exposes abstract `Note`, `NoteSection`, `Label` and `NoteLabel` models and resolves the installed concrete models with `get_note_model()`, `get_note_section_model()`, `get_label_model()` and `get_note_label_model()`. Configure `NOTES_MODEL_MODULE` to import the installation's concrete model definitions. Keep the Django app label `notes`.

Notes has no Folder model or migration. Each installation owns its scope. Its configured integration supplies `scope_queryset(resource, scope_id)` for notes and labels, `scope_fields(resource, scope_id)` for new rows, transaction-bound command admission and recording, and identity existence/reservation. The configured policy supplies access checks, request actor resolution, write context and display scope. The Notes service performs validation, locking, mutations and optimistic version checks through these interfaces. It does not import a host or tracking package.

## Standalone installation

The example runs without GoOSe, `work_history` or `django-trusts`:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python manage.py migrate
python manage.py createsuperuser --username local --email local@example.invalid
python manage.py shell -c "from django.contrib.auth import get_user_model; from standalone.models import Folder; Folder.objects.get_or_create(name='Notebook', owner=get_user_model().objects.get(username='local'))"
python manage.py runserver 127.0.0.1:8000
```

Sign in at `http://127.0.0.1:8000/`. The owner of a standalone Folder is the only user who can access it. Standalone stores its local key and database under `.local/`.

## Embed Notes in a host

Install the wheel with Django and register the host-owned concrete models under the `notes` app label. Point `NOTES_MODEL_MODULE`, `NOTES_POLICY` and `NOTES_INTEGRATION` at host code, and set `MIGRATION_MODULES['notes']` to the host's migration package. The host owns concrete relationships, project or organization scoping, authorization, tracking records and schema migrations.

The existing `scope_id` route works for mounts that include a scope segment. For direct project mounts with no scope segment, set `NOTES_URL_CONTEXT` to a host callable that returns the scoped id and the named parent-route parameters Notes should preserve when reversing links. The standalone folder URLs remain the default when this setting is absent:

```python
def notes_url_context(request):
    match = request.resolver_match
    project = resolve_project_from_mount(match.kwargs)
    return {
        'scope': 'project',
        'scope_id': project.notes_scope_id,
        'reverse_kwargs': {
            'organization_key': match.kwargs['organization_key'],
            'project_key': match.kwargs['project_key'],
        },
    }

NOTES_URL_CONTEXT = 'host.notes.notes_url_context'
```

`reverse_kwargs` names must match captured parameters in the host's mount route. Notes adds its own note, section and label parameters when generating detail, form, redirect and pagination links. The host policy still authorizes every request; URL context maps the mount to the host-owned scope.

The policy must implement `allowed`, `reader`, `prepare`, `writer` and `display_scope`. The integration must implement `scope_queryset`, `scope_fields`, `admit`, `record`, `identity_exists` and `protect_identity`. `admit` runs in the same transaction as the domain write, returns an exact replay or reserves a new operation once, and enforces authorization again after waits. `record` stores before/after results. `protect_identity` permanently reserves a deleted object ID. Keep optional host actions in template overrides through `notes/actions.html` and `notes/edit_actions.html`.

## Migrations and compatibility

Concrete installations own all Notes schema migrations. The `standalone/migrations/notes` history retains app label `notes`, migration names, table names, primary keys, Folder scope and operation journal. Moving the runnable project does not change its migration graph or rewrite rows. The reusable wheel has no schema migration.

For a populated host, inspect its migration recorder, table definitions and references before changing models. Use additive fields and backfills, verify counts and preserved keys, bookmarks, history links, operation IDs, retries and deleted-ID reservations on SQLite and PostgreSQL, and retain the old schema until the upgrade checks pass. Do not fold identifier or URL redesign into an application integration.

## Development checks

Install the project dependencies with `python -m pip install -e .`. Run `python manage.py check`, `python manage.py makemigrations --check --dry-run notes`, and `python manage.py test standalone.tests notes.tests`. For PostgreSQL, use the explicitly disposable settings module `standalone.postgres_ci` with `EXAMPLE_TEST_PGPORT` and `EXAMPLE_TEST_PGPASSWORD` set. The browser restart journey is `python standalone/tests/restart.py` and uses Playwright-managed or `CHROMIUM_BIN` Chromium.

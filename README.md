# Notes for Django

Open a private folder, search notes, edit text and sections, and manage shared
labels. The example uses Django login, server-rendered HTML, SQLite and local
tracking. It runs without graph, teams, work sessions, DRF endpoints, host
navigation or a second server. It is for fresh synthetic databases only.

## Run the example

Use Python 3.12 or later and a clean checkout. These commands use your
existing GitHub SSH access for the private dependency. They do not change
global Git settings. The source pin in requirements.txt is also used by CI.

```sh
python3 -m venv .venv
source .venv/bin/activate
GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0='url.git@github.com:.insteadOf' \
  GIT_CONFIG_VALUE_0='https://github.com/' python -m pip install -r requirements.txt -e .
python manage.py migrate
python manage.py createsuperuser --username local --email local@example.invalid
python manage.py shell -c "from django.contrib.auth import get_user_model; from beedesk_notes.models import Folder; Folder.objects.get_or_create(name='Notebook',owner=get_user_model().objects.get(username='local'))"
python manage.py runserver 127.0.0.1:8000
```

Visit http://127.0.0.1:8000/ and sign in. Superuser status gives no folder
access. Only the assigned owner sees Notebook. Add a note and a section,
create a label, attach it, and search for the section text. Stop and restart
the last command to see the saved document. An attached label must be
unlinked before deletion. This local example stores its key and database
under `.local/`. Keep them private. Do not use its debug settings in production.

## Reproduce the wheels

Use a clean builder with `python -m pip install -r build-requirements.txt`.
From the Notes checkout, with a separate trusted checkout of goose-api, use
two new output directories. Supply an exact reviewed Notes commit in
NOTES_SHA and its reported SHA-256 in NOTES_DIGEST.

```sh
upstream=038e28f24605c515c2669a47dccbfddd39d38855
digest=968f017acdd95343c61e5b25ca111c00039f804a179828ffacc32c23fa409a25
out=$(mktemp -d)
(cd ../goose-api && bash wheel_tests/build.sh "$upstream" "$out/upstream")
bash build.sh "$NOTES_SHA" "$out/notes"
printf '%s  %s\n' "$digest" "$out"/upstream/*.whl | shasum -a 256 -c -
printf '%s  %s\n' "$NOTES_DIGEST" "$out"/notes/*.whl | shasum -a 256 -c -
```

Stop if either digest differs. Versions alone do not identify private
development builds. Install the two verified local wheel files together in
a fresh Python environment. Run outside the checkout to exclude source
imports. No publishing step is required.

```sh
python3 -m venv "$out/venv"
source "$out/venv/bin/activate"
python -m pip install "$out"/upstream/*.whl "$out"/notes/*.whl 'psycopg[binary]>=3.2,<4'
python -m pip check
mkdir "$out/example"
git archive "$NOTES_SHA" config templates manage.py tests package.json package-lock.json | tar -x -C "$out/example"
cd "$out/example"
npm ci --ignore-scripts --no-audit --no-fund
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test tests -v2
```

For PostgreSQL use a disposable loopback service with database creation
rights for its test role. Provide EXAMPLE_TEST_PGPORT and
EXAMPLE_TEST_PGPASSWORD privately. Run
`python manage.py test tests --settings=config.postgres_ci -v2`.
The shared-template tests also use Node 22, pinned test-only Nunjucks and parse5 packages.
For the real restart walkthrough on Python 3.12 install `playwright==1.62.0`,
set CHROMIUM_BIN to a local Chromium binary or run `playwright install chromium`,
then run `python tests/restart.py`. The script uses disposable data and a
temporary login at desktop and narrow widths.

## Embed the wheel

Install `beedesk_notes` (app label `notes`) alongside auth, content types,
and the upstream tracking app. Django HTML hosts that render the shared Notes
templates also configure the Jinja2 backend with
`beedesk_notes.environment.environment`; the Notes backend loads the packaged
templates and the host's configured template directories. Storeys uses the
same templates through its Nunjucks exporter. See config/settings.py for the
standalone configuration.
Use one transactional default database, Django session, authentication and
CSRF middleware, request template context and app template discovery.
Register the folder converter once, then include the Notes routes.

```python
from django.urls import include, path, register_converter
from beedesk_notes.keys import FolderKey

register_converter(FolderKey, "notes_folder")
urlpatterns = [
    path("folders/<notes_folder:folder_id>/", include("beedesk_notes.urls")),
]
```

Add Django's Jinja2 backend for Notes' shared templates. The Notes environment
loads the packaged templates after any host template directories and supplies
the standard `url` and `static` helpers. Keep the host's existing Django
template backend for its own templates.

```python
TEMPLATES.append({
    "BACKEND": "django.template.backends.jinja2.Jinja2",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": False,
    "OPTIONS": {"environment": "beedesk_notes.environment.environment"},
})
```

An optional parent `<slug:scope>` precedes the folder. Pass the integer PK
and internal UUIDs to reverse(). The [public ID contract](KEYS.md) describes
the route, form, JSON and receipt adapters. Keep model labels and internal
keys in evidence. Never reuse a deleted identity.

Choose one trusted NOTES_POLICY class by dotted path. Missing policy denies
access. The example's OwnerPolicy uses `work_history.apps.StandaloneConfig`
and `local_write`. An integrated host supplies its own policy and upstream
session-bound admission. Standalone writes are disabled there. A folder
with no owner has no standalone grant. Hosts provision folders and own any
mapping to external data.

- `allowed(actor, folder_id, write=...)` returns True only for present
  access. Consult current database grants on every call, including after
  waits. `reader(request, folder_id, scope)` authenticates the browser and
  checks parent scope. `prepare(actor, folder_id, correction)` supplies an
  opaque string signed into the form. `writer(request, folder_id, scope, basis)`
  is a context manager yielding the current actor and trusted command
  context. Check the login and mapping through commit. Translate denial to
  PermissionDenied and a changed assignment to NoteError('stale_basis', 409).
- `admit(actor, folder_id, context, **command)` resolves the authoritative
  scope and returns a transactional context yielding an operation and fresh
  flag. The command contains root, revision_model, key, action, command and
  reason. Preserve current authorization on replay, including the complete
  saved revision. No request parameter may choose the policy or writer.
- Call `beedesk_notes.services.apply(actor, folder_id, action, data, key=...,
  context=..., **targets)` for every mutation. Use COMMANDS for fields and
  integer versions. Only HTML sets browser=True to preserve native line
  endings. Retrying the exact command returns its committed result, including
  after deletion. The result carries operation_id. A real no-op has a
  revision but no Change. Call read or browse for current content. External
  atomic blocks and savepoints participate in the same transaction. Direct
  ORM writes, bulk edits, SQL, other database aliases and client snapshots
  are unsupported.
- Select NOTES_BASE_TEMPLATE for navigation. Override `notes/actions.html`
  in the host template directory for optional links on live records. It
  receives request, folder, resource and record. Use named routes, check
  permission before showing a link and again at its destination. See
  tests/test_access.py. `notes/edit_actions.html` adds host-only editing
  controls. Both slots are empty by default.

See [the transfer record](TRANSFER.md) for retained host checks and rollback.

# Notes for Django

Notes is a reusable Django application for folder-scoped notes, sections and
labels. Its domain rules, validation, command service, forms and templates live
in `beedesk_notes`. Installation-specific models, migrations, permissions and
tracking live in the host project.

## Model and integration boundary

The package defines abstract `Folder`, `Note`, `NoteSection`, `Label` and
`NoteLabel` models. It resolves the concrete classes by the `notes` app label
through `get_folder_model()`, `get_note_model()`, `get_note_section_model()`,
`get_label_model()` and `get_note_label_model()`, in the same style as
Django's `get_user_model()`. The installation sets one `NOTES_MODEL_MODULE`
whose import registers all five concrete classes. Each concrete class keeps
the `notes` app label. This keeps model resolution small and avoids an
independent plugin registry per model.

The host also selects `NOTES_POLICY` and `NOTES_INTEGRATION`. A policy owns
folder access, browser identity and assignment checks. An integration owns the
small command boundary used by `services.apply`: transactional admission and
replay, immutable result storage, and identity tombstones. The shared service
owns input validation, locking, optimistic versions, mutations and no-op
behavior. A GoOSe host can implement admission and history recording with its
own tracking models; the reusable package does not import GoOSe or
`work_history`.

## Migration ownership and upgrade strategy

Hosts set `MIGRATION_MODULES['notes']` to their migration package. The
installation owns concrete-model schema and any integration tables. The
standalone reference uses `config.models` and `config.migrations.notes`.
Main-server owns its Notes models and tracking fields and will maintain its
own migration graph.

The migration baseline retains app label `notes`, the existing table names,
Folder integer primary keys, UUID object primary keys, and public key formats.
The package's existing `notes.0001_initial` name stays in place, but its new
installation schema does not create a tracking Revision table or depend on a
tracking app. A database that already recorded the earlier 0001 does not run
it again; old tracking/evidence tables and saved rows are left in place.
Standalone migration `0002_standalone_integration` adds its command and
identity tables. If the old standalone `work_history_operation` and
`notes_revision` tables exist, it copies Notes command key digests,
fingerprints, action, original operation IDs and before/after snapshots into
the local receipt journal. It also copies historical Notes object IDs from
`work_history_change` into the local identity reservation table. Original
evidence rows and links remain untouched. After restart, retrying the same
actor/folder/action/key and payload returns the original operation ID and
snapshot; changing the payload for that key returns `idempotency_conflict`
without creating another note. Fresh installs have no legacy tables, so this
adoption step is a no-op. No existing row, primary key, public identifier,
app label, or saved evidence is deleted or rewritten. Before a host adopts this schema,
compare its migration state and row identities on SQLite and PostgreSQL and
verify its historical references. Destructive schema changes require a
separate compatibility decision.

The standalone journal reserves rows through the integration's private,
capability-guarded path. Ordinary manager or queryset `create`,
`get_or_create`, `update_or_create` and `bulk_create` calls, and direct model
saves, cannot add command receipts or identity reservations. Each command
receipt finalizes once. Ordinary updates or deletes cannot alter finalized
results or reservations. Folder deletion is protected while receipts
reference it, so deleting a folder cannot erase replay evidence indirectly.

## Standalone reference

The standalone project owns private folder ownership, its models and local
command journal. It runs without installing `goose-api` or `work_history`.
For a clean checkout:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python manage.py migrate
python manage.py createsuperuser --username local --email local@example.invalid
python manage.py shell -c "from django.contrib.auth import get_user_model; from config.models import Folder; Folder.objects.get_or_create(name='Notebook', owner=get_user_model().objects.get(username='local'))"
python manage.py runserver 127.0.0.1:8000
```

Visit http://127.0.0.1:8000/ and sign in. Superuser status gives no folder
access; the folder owner is the only user who sees it. Add a note and section,
create and attach a label, and search section text. Restart the server to
verify persistence. The local key and SQLite database are under `.local/`.

## Embed in a host

Install the Notes wheel alongside Django auth and content types. Register
concrete models under app label `notes` and set the host-owned modules:

```python
INSTALLED_APPS += ["beedesk_notes"]
NOTES_MODEL_MODULE = "host.notes_models"
NOTES_POLICY = "host.notes_policy.NotesPolicy"
NOTES_INTEGRATION = "host.notes_integration.NotesIntegration"
MIGRATION_MODULES = {**MIGRATION_MODULES, "notes": "host.migrations.notes"}
```

Concrete `Note` and `Label` models may inherit host tracking mixins and declare
their tracking relations. Keep organization, project, session and history
behavior in the host. The integration needs four operations: `admit(...)`
must be a transaction-bound context yielding a receipt and whether the command
is new; `record(receipt, root, before, after)` stores the committed result;
`identity_exists(model, pk)` checks permanent identity reservations; and
`protect_identity(model, pk)` reserves an identity before deletion. It must
enforce authorization on replay, exact-command idempotency, atomic rollback,
and identity immutability. The policy provides `allowed`, `reader`, `prepare`
and `writer`; host authorization is rechecked after waits and before commit.

For a Django HTML host, configure session, authentication and CSRF middleware,
the shared Jinja2 template backend, and the Notes URL converter once:

```python
from django.urls import include, path, register_converter
from beedesk_notes.keys import FolderKey

register_converter(FolderKey, "notes_folder")
urlpatterns += [path("folders/<notes_folder:folder_id>/", include("beedesk_notes.urls"))]
```

`NOTES_BASE_TEMPLATE` selects host navigation. A host may override
`notes/actions.html` and `notes/edit_actions.html` for optional actions; every
destination must check permission again. See `KEYS.md` for the stable public
ID contract.

## Verification checkpoint

The architecture acceptance covers fresh and existing-data installs on SQLite
and PostgreSQL, a standalone run with neither GoOSe nor `work_history`, a
separate tracking adapter, the main-server GoOSe integration, browser journeys,
and S8 regression coverage. This Notes PR is the reusable-package checkpoint;
main-server integration remains gated on its independent review and merge.

Local checkpoint evidence so far: the standalone model/command and legacy
upgrade tests pass on SQLite; Django checks and migration drift checks pass; an upgrade simulated
from the pre-refactor SQLite migration history retained the existing Folder
PK, Note UUID/body and `notes_revision` table, adopted its operation/revision
into the standalone journal, and reserved prior change identities. Retrying
that exact create returned the original operation ID and snapshot after the
upgrade; a changed payload returned 409 without a duplicate row. The same
populated legacy operation/revision/identity replay test passes in CI on
disposable PostgreSQL. The real Chromium restart journey passed at 1280px and
375px, including a retained 409 draft and persistence after restart. CI also
passes the fresh-install migration path on both backends.

Legacy receipt rows retain their original operation ID as the standalone
command primary key. The migration resets the database sequence above the
maximum adopted ID, so later writes use the same collision-free ID namespace
on SQLite and PostgreSQL. A sparse-ID regression retries an old receipt after
reopening the connection, then creates new receipts beyond the historical ID
range and checks that all returned operation IDs remain unique.

The reusable-package regression suite is run as full `tests` discovery on
SQLite and disposable PostgreSQL. The ported checks resolve the concrete
standalone models and integration while retaining command authorization,
optimistic version checks, race handling, rollback, identity/key protection,
editor and document behavior, and shared-template assertions. A separate
test-owned adapter implements receipt and identity storage independently from
`StandaloneIntegration`; its SQLite test proves create/replay, changed-payload
conflict, update snapshots and deleted-identity protection while GoOSe and
`work_history` remain uninstalled. The current local SQLite run passed 50 tests
with 7 database-lock-dependent skips. Local disposable PostgreSQL full
discovery passed all 50 tests.

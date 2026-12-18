# goose-example-app

BeeDesk is a local Django host for [Notes](NOTES.md) and GoOSe.
One login opens workspace navigation, searchable documents and project lists.
Use **Notes → New note** in your personal workspace or an authorized shared
project. Edit the document or individual sections, manage labels and
confirm deletions. Use **History** beside the version to inspect changes.
From **GoOSe**, open a project and follow a session to the same document.
Start with the [product walkthrough](WALKTHROUGH.md) for a fresh desk or the optional delivery demo.
See the [inspection reference](INSPECTION.md) for worker setup,
access checks and the cross-repository test map.

## Local setup

Use an account with read access to both private repositories. Configure
Git's HTTPS credential helper before running pip. Do not put tokens in a
URL, requirements file or shell history. No sibling checkout is required.

Run the following inside a fresh clone of the example integration branch.
Python 3.12 and 3.15 are exercised. Use a clean environment for each pin.

```sh
python3 -m venv .venv
source .venv/bin/activate
SOURCE_DATE_EPOCH=1704067200 python -m pip install --no-cache-dir -r requirements.txt
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Open http://localhost:8000/. Stop with Ctrl-C and repeat the last command
to reuse the same local data. SQLite and a generated Django key live in
the ignored .local/ directory. Keep them private. This development-only
host uses synthetic data and ignores deployment database URLs. It has
no default password, external service requirement or automatic login.
Use only on loopback. The project API at /api/v1/projects/ requires a
separately provisioned individual bearer. A superuser account alone
confers no project access. Legacy public goals are absent.

## Accounts and navigation

Use a fresh synthetic installation. Migration installs Django database sessions
and the API workspace schema through 0012. The host overrides the interactive
and noninteractive createsuperuser command to provision a confirmed human,
personal space, creator grant, default project and routine goal together.
For a regular account run `python manage.py human alice` and enter the password
twice. To backfill a known human use
`python manage.py human alice --backfill-confirmed-human`. Backfill is
idempotent. Neither raw user creation nor sign-in provisions anything.

Sign in and open Personal. From All workspaces, create a shared organization,
invite an existing username, and have that person accept from their own home
page. The owner separately selects Grant project access for a member to allow
view and change on the designated project only. Removal also removes those
rights. Open two organizations in separate tabs. Each address uses its own
workspace key and the menu shows a short key suffix to distinguish equal names.
The Notes link requires a live accessible default. GoOSe lists permitted
projects. The owner can run setup for an unconfigured workspace. The host
creates a fresh default with scoped creation rights or reuses the explicit
binding. Binding a different existing project and goal is a trusted operator
service in GoOSe, outside the browser controls.

All setup commands are CSRF-protected POSTs bound to login, user and route.
The host locks the current database login and account and uses trusted Django
setup services. Read actors and project forms never administer organizations.
GET navigation and login do not start work sessions. Responses are uncached.
Tab titles stay generic even while a page is suspended. Workspace, note and
label names belong in the authorized page body.
Sign out from the account menu. Protected tabs hide on suspension and recheck
the current login and page permissions before redisplay. A storage signal carries only a random nonce.
Visible tabs compare it locally each second to catch missed notifications.
JavaScript is required for private pages. A same-origin HEAD check returns
only a status. It runs the same Django view at the same URL and compares
a signed rendering of the permitted page, including workspace links and
owner controls. For workspaces it ignores the random create nonce and CSRF mask.
Editors list only the current workspace and an All workspaces link.
An unrelated membership change cannot replace the draft or leave a stale
workspace name in the menu. The editor still revalidates the login,
project, target and navigation while excluding
form content and per-intent tokens from the comparison. A concurrent edit
can therefore reach the version check without silently replacing a draft. A change
clears the old page before loading fresh HTML. Loss of access yields a
generic unavailable page. This costs an extra server render and query on
each check. It does not push remote revocations to an already visible tab.
The Chromium test dispatches freeze and resume events explicitly because
a headless browser can acknowledge suspension without emitting them.
To reset, stop the server and move .local to a private backup outside the
checkout. Migrate and create new accounts. Keep old snapshots offline.

## Dependency and rollback

This host consumes the upstream package. GoOSe never fetches the host.
B12 pin on the verified DEV_REFOCUS merge of Goal-Oriented-System/goose-api:

- Git SHA `da180534b4c4f1b0e1b23c4229b1b12f6bf5fbd5`
- Wheel `goose_api-0.1.0.dev0-py3-none-any.whl`
- SHA-256 `3de8967b5b224d63f7ab7706059f1a6a7cf64fc1819e4a95e084f15db37aa7d1`

Pip builds from the immutable Git requirement. The fixed timestamp avoids
a different ZIP header when reproducing the wheel. For a byte-verified
installation follow [the pinned build instructions](https://github.com/Goal-Oriented-System/goose-api/blob/da180534b4c4f1b0e1b23c4229b1b12f6bf5fbd5/INSTALL.md#reproduce-a-pinned-wheel)
with the SHA and digest above, then install the checked wheel directly
in place of the requirements step. CI builds that artifact separately,
verifies the digest on both sides of the transfer and passes only the
wheel to the host runner. The built-in Actions token cannot read another private repository.
An administrator must set the example's Actions secret
`GOOSE_API_READ_TOKEN` to a fine-grained, read-only Contents token scoped
only to goose-api. Only the dependency job's checkout uses it. That job
runs no consumer code, disables credential persistence and exports only
the checked wheel for one day. The host job has no upstream credential.

This workflow assumes trusted maintainers control same-repository branches
and workflow edits. Fork PRs cannot run the private job. Do not run
unreviewed changes to workflow definitions with repository secrets.

On every pin update verify the old SHA is an ancestor of the new SHA
and the new SHA is on the upstream integration branch. Use
`git merge-base --is-ancestor OLD NEW` and
`git merge-base --is-ancestor NEW origin/DEV_REFOCUS` in the trusted
upstream fetch. Update the single requirements pin, CI and this record
together. Keep the previous host revision with its wheel and a matching
local database snapshot. Restore only a compatible pair, preserving
revocations. The previous host pin was
`b164386611cf9f18c294e5cc95bde517339b6d17`, SHA-256
`3de8967b5b224d63f7ab7706059f1a6a7cf64fc1819e4a95e084f15db37aa7d1`.

## Checks

```sh
python -m pip check
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test -v2
python tests/restart.py
```

The restart check creates an isolated temporary host, migrates, creates a
random-password account, runs and stops two loopback servers, and checks the
account in separate processes. It does not use your workspace database.
For a disposable PostgreSQL 16 service on loopback install
`psycopg[binary]>=3.2,<4` separately and set EXAMPLE_TEST_PGPORT and
EXAMPLE_TEST_PGPASSWORD for its postgres user with test database creation
rights. Run `python manage.py test --settings=config.postgres_ci -v2`.

For the separate synthetic Chromium walkthrough, install Playwright and
Chromium in a test environment and run `python tests/browser.py` for workspace access
and `python tests/document_browser.py` for phone-width document editing,
a competing bot revision and persistence across restarts. Run
`python tests/editor_browser.py` for cross-tab draft retention and native
form submission of worker-authored text. Run
`python tests/inspection_browser.py` for an unseeded worker interruption,
handoff, stale save, inspection and correction. Run `python tests/seed_browser.py`
for the separate optional seed, edits, restart and auditor removal. Each uses
an isolated copy and a loopback server. Set HOST_PYTHON to the host virtual
environment's Python if the browser driver runs in a separate environment.

# goose-example-app

A note taking app and local Django host for BeeDesk. This first slice
provides a landing page and the authenticated GoOSe project API. Notes
models, browser sign-in and the editor follow in later slices.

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

## Dependency and rollback

This host consumes the upstream package. GoOSe never fetches the host.
B01 pin on the verified DEV_REFOCUS merge of Goal-Oriented-System/goose-api:

- Git SHA `1ccef637794c34bfaefa978e9a86ff086febb11d`
- Wheel `goose_api-0.1.0.dev0-py3-none-any.whl`
- SHA-256 `8aadf8660d788047a84c1a6c29b37809dea2c419743daac1c1917f47b9db5d50`

Pip builds from the immutable Git requirement. The fixed timestamp avoids
a different ZIP header when reproducing the wheel. For a byte-verified
installation follow [the pinned build instructions](https://github.com/Goal-Oriented-System/goose-api/blob/1ccef637794c34bfaefa978e9a86ff086febb11d/INSTALL.md#reproduce-a-pinned-wheel)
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
revocations. This first host has no preceding package pin.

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

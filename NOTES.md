# Notes in the BeeDesk host

The host owns the Notes models, commands, HTML details, validation, REST
bindings and history projections. The installed wheel supplies project
grants, sessions, the operation writer and both history queries. The
`apply` and `apply_human` entry points in `apps.notes.services` share
validation, the locked writer, change recording and receipt construction.
The host registers one Notes adapter. It checks current project rights and
[disclosure of the whole snapshot](INSPECTION.md#disclosure) separately. There is no admin,
bulk, import or background write endpoint. Direct ORM writes are unsupported
and guarded. Trusted code with raw SQL access remains outside this boundary.

## Work in the browser

After [setup](README.md#local-setup), open Personal → Notes → New note.
A shared workspace starts the same way after an owner grants project access.
Readers can open and search documents. Editors can also write. Results
match titles, text, sections and linked label names within the current
default project. Pages contain up to 12 notes ordered by title then UUID.
Search terms appear in the URL and local server logs. Use synthetic data.

Open a note to edit its title and text, add or change sections, or choose
labels. Create and rename labels from the Notes list. Clear the checkboxes
to unlink all labels. Deleting a linked label fails. Use **Edit section** to correct section text.
**Make a correction** edits the parent title or body under a distinct
assignment with a fixed instruction. The optional reason explains the
edit. Changing only the reason leaves the version and content unchanged
and produces no Change. The instruction contains no note text.

GET and HEAD do not open work sessions. Each form carries CSRF protection
and a login binding over its route, operation key, expected root version
and signed assignment. The server supplies the target, command, project
and principal. The first successful save opens an automatic 30-minute
assignment and advances the graph once. Subsequent edits on the same
basis reuse it. Actual expiry also advances the graph once. The app
transaction itself never advances it. An unrelated graph edit leaves the
assignment valid. Explicit bot sessions remain on the bearer API.

Titles, label names, note text and section text support multiple lines.
The browser presents CR, LF and CRLF as LF. For a new or edited field the
form normalizes to LF before validating character limits (200 code points
for a title, 120 for a label). After checking the expected version, the
writer preserves the exact stored value of each field whose displayed text
is unchanged. A no-op records the attempt without changing a version or
emitting a change. To change only the encoding of line breaks, use the
bearer API, which accepts the exact text. Replay checks the original form
command before looking up live records, even after deletion.

Retry a lost response with the original form unchanged. Current rights,
including masks, apply to the saved result even after expiry. Successful
POSTs redirect to the live document or list. Correctable validation errors
keep the editable form and intent. Every conflict shows a read-only draft
without a submission form. Leave it open and use Reload in a new tab
to compare and submit a fresh form. For example, after another tab
unlinks a label, open a fresh confirmation to delete it.

Choose labels keeps the reason and marks the selected labels that are
still available, even if none remain. If the checkboxes cannot reproduce
the submitted set, validation errors also require a fresh form so a
missing option cannot silently unlink other labels. An edit to a section advances
the parent version. A label rename only advances the label. No background
draft storage or automatic merging. Losing access or the target ends the
editor. PostgreSQL is required for the lock ordering tests.

## Try it with synthetic data

Follow the [host setup](README.md#local-setup). The following test opens
a project and a session, edits a note, asks a question and lets a second
bot discover the change, follow its link and continue with its own session.
It runs in an isolated test database with host-owned fixtures.

```sh
python manage.py test tests.notes.test_briefings.HandoffTests -v2
```

For a provisioned test project all paths below start at
`/api/v1/projects/{project_id}/`. Use an individual bearer on every request.
A browser login or a shared token cannot authorize these API paths. Both API details
are read-only and require the same bearer as the API. No credential goes
in a link.

| Path | Methods and purpose |
| --- | --- |
| `notes`, `labels` | GET list, POST create |
| `notes/{uuid}`, `labels/{uuid}` | GET current JSON, PUT, PATCH, DELETE |
| `notes/{uuid}/detail`, `labels/{uuid}/detail` | GET escaped HTML |
| `notes/{uuid}/labels` | POST membership mode add, remove, set or clear |
| `notes/{uuid}/sections` | POST an owned section |
| `notes/{uuid}/sections/{section_uuid}` | PUT, PATCH, DELETE under the original note |
| `sessions/{session_id}/history` | GET operations with changes grouped by command |
| `history/{notes,labels,sections}/{uuid}` | GET the corresponding object timeline |
| `receipts/{action}` | GET the original result using the same session and key, even after close or expiry |

For example, open a session via `sessions` as described by `sessions/guide`.
Send JSON to POST `notes` with `{"title":"Draft"}`, a fresh
`Idempotency-Key` and the returned session ID in `X-Work-Session`.
PATCH `notes/{uuid}` using the returned ID with a new key and
`{"version":1,"title":"Reviewed","reason":"Checked date"}`.
Repeating that exact command with the same key returns its saved result.
A fresh key with version 1 now fails with HTTP 409. Use `receipts/edit_note`
to recover a lost PATCH response. Receipt retrieval does not reopen a session.

Title, label name, body and reason must be UTF-8 encodable without NUL.
Malformed text returns a field-specific HTTP 400 before reserving a key.

Each edit supplies the version used by the writer. Note owns section
and membership changes. Reparenting is rejected. Label has its own version
and cannot be deleted while attached. A command commits its operation,
app snapshot pair and events atomically. App writes leave the graph clock
unchanged. Each object's UUID is scoped to its project and model. Reusing
a deleted identity in that scope aborts the command. A deleted record loses
its live link and its saved values remain in authorized history.

Current project view suffices for a live read. Receipts and edits
require current view and change grants for the principal and any sponsor.
History requires view plus either change or an explicit scoped history
grant in this host. Both parties must qualify.
`NOTES_HISTORY_MASKED_PRINCIPALS` suppresses values, reasons and links in
history and blocks exact receipts and mutation replay. History defaults to
25 operations. Pass `limit` (1–100) and the previous response's
`next_before_id` as `before_id` on the same timeline.

## Extraction and verification

| Comparison installation | Fresh host |
| --- | --- |
| `pilot_notes` package and label | `apps.notes` package, `notes` label |
| `pilot_notes.<command>`, `pilot_notes.<model>` | `notes.<command>`, `notes.<model>` |
| `pilot_notes.history`, `PILOT_HISTORY_MASKED_PRINCIPALS` | `apps.notes.history`, `NOTES_HISTORY_MASKED_PRINCIPALS` |
| `pilot-*` names, including `pilot-detail` | `notes:*`, including `notes:note-detail` and `notes:label-detail` |
| Two pilot migrations | `notes.0001_initial` after `api.0009` and `work_history.0002` |

Run `python manage.py migrate` on the host's synthetic database. There is
no migration bridge. Never mount the comparison app here or use its database.
To roll back a disposable installation, restore the previous host revision
and its matching pre-change database separately. Keep the newer database
intact for evidence. Do not reverse migrations to erase recorded work.

The comparison source is the frozen pilot at
`b4982d937ea451a969a53e2aa06e05461e1f2b21`. All 54 domain tests moved to
`tests.notes` as command, history, evidence, query and briefing tests.
New cases cover copied contexts, identity reuse and links through deletion.
The [inspection map](INSPECTION.md#test-map) pairs the six baseline
inspection tests and browser walkthrough with their replacements. They cover read-only navigation, access loss, masking,
sponsorship, interrupted sessions, deletion, escaping and missing reasons.

Use the [host checks](README.md#checks) on both databases. Standard discovery
includes 59 Notes command and history tests, 15 host and workspace tests,
24 document/editor, 14 inspection and 5 optional demo tests. SQLite skips 14 locking cases.
PostgreSQL exercises all of them, including revocation during a lock wait.
Run the separate selective-page benchmark with the disposable PostgreSQL
settings from the host checks.

```sh
python manage.py test tests.notes.benchmark_history --settings=config.postgres_ci -v2
```

The benchmark prints query plans for session, note and section timelines.
Compare grouped changes, returned values and authorization outcomes across
fresh scenarios. Generated IDs, database plans and timings may differ.

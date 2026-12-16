# Inspection from either end

Start with the [local setup](README.md#local-setup) on an empty synthetic
installation. Use a single Django login for both apps. The host uses the
[verified B12 wheel](README.md#dependency-and-rollback) at
`da180534b4c4f1b0e1b23c4229b1b12f6bf5fbd5`. No pilot installation, shared
source directory, seed command or browser API client is needed.

1. Open a note, then **History** beside its version. Each section and the
   label list have their own links. Select an operation to expand sibling
   effects, then a change. **Earlier version** opens the complete saved
   pair. Compare the label name at save time with the current name after a
   rename. **Current record** leads to the note for section and membership
   events, or the label for a standalone label change. Deletion removes the
   live destination. Bookmarked comparisons still check permission.
2. Follow **Session** for the opening instruction, original goal, current
   goal, unanswered requirements and outcome. For the reverse route use
   **GoOSe → Workspace → routine → Session → Operation → Change → Current
   record**. A goal with no assignment may have no sessions yet.
3. Filter a session or object timeline by actor number, exact action
   (e.g. `notes.edit_section`) or UTC dates, inclusive start and exclusive
   end. Pages hold up to ten operations, with three changes in preview and
   ten per expanded page. Counts describe just the permitted page. A
   revoked cursor may become unavailable. Reopen the timeline from its start.

The shared inspector shows named fields with JSON-quoted text so moving
a line between the title and body remains visible. Long excerpts can still
look alike. Follow **Earlier version** for full snapshots, including
the type and UUID of each label membership. Names and versions can match
across unrelated labels. The readable view keeps spacing and line breaks.
Expand **Exact field values** for escaped tabs, line endings and quotes
when browser text normalization could hide a difference. An empty side means no record at that point.
A reason is the writer's statement. A blank reason displays as “No reason
recorded.” The evidence remains unchanged. An expired session, a closed
session and a committed edit each leave completion unknown.

## Unseeded exercise

Run the four [Chromium checks](README.md#checks) separately on a clean
installation. The following steps also work interactively on loopback.

1. Create two humans with `createsuperuser` and `python manage.py human bob`.
   As owner, visit Personal, create North and South, then keep each open in
   a tab. In North invite Bob. Have Bob accept from his own login. Verify
   membership alone gives no Notes access. Leave the editor grant off.
2. In North write a note with a section, create a label and attach it.
   Search by section text. Restart `python manage.py runserver`, reopen the
   note and leave an edit in progress.
3. In a trusted local Django shell on this fresh database, use the unique
   North URL key from the owner page. The following references the same
   operator routines used by the downstream test. Run from the repo root.
   Only use this on the disposable workspace. It creates new teams and
   two passwordless worker identities once.

```python
from api.models import Organization
from tests.inspection_workers import provision, worker, revise, recover
org = Organization.objects.get(key=input("North URL key: "))
project = org.workspacedefault.project
provision(org, project)
origin = "http://127.0.0.1:8000"
work = worker(origin, project, "first", revise)
operation = worker(origin, project, "second", recover)
```

   Use one note with one section. The first worker opens an assignment
   against the current revision, patches that section over REST with a reason,
   adds an unanswered question and revises the goal. It stops without a
   handoff. The exercise waits for the deadline and runs `expire_sessions`
   twice. An expired retry gets 409. The second worker discovers the assignment
   through the guide with its own credential and opens a new session. It
   checks the previous operation and the question without receiving any
   first-worker identifiers. This checks resumption, not task completion.

   Operator details are in [inspection_workers.py](tests/inspection_workers.py).
   Each bot gets a distinct user and BotIdentity, an invitation and membership,
   then scoped view and change permissions. The credential is delegated by
   the owner for this project. The test issues it in memory with
   `issue_credential`, uses it only on the loopback server, sets the individual
   credential's `revoked_at` in a finally block and checks rejection. Never
   print, commit or paste a credential. On interruption revoke the affected
   worker's outstanding credentials from the trusted shell before continuing.

4. Submit the old human form. Confirm a visible conflict and retained draft,
   inspect the current note and follow both routes above. Use **Edit section**
   to replace the worker’s draft with **June (year unknown)** and give a
   reason. Inspect both writers in **Section history**. Check a separate
   parent text edit with **Make a correction** as described in the
   [walkthrough](WALKTHROUGH.md#correct-the-date-and-check-both-edits).
   The failed draft is observable at conflict time.
   It leaves no committed operation or persistent copy of the failed POST.
   Delete the note and follow the earlier comparison bookmark again.
5. As Bob, verify the explicit view and history grants permit inspection
   without editing. Open a history tab and a saved version. In the operator
   shell revoke just the synthetic grant with
   `project.teamgrant_set.get(team__name="Auditors", permission__codename="view_history").delete()`.
   Refocus both tabs and try the direct links. Sign out and check again.
   For a separate masked run set `NOTES_HISTORY_MASKED_PRINCIPALS` to the set
   containing Bob's user ID in local settings before restarting with the
   grant still present. Expect metadata without reasons or comparisons.

## Disclosure

The host mounts the installed routes in the workspace under `history/`.
Even fragment requests get the authenticated shell and the existing
login/visibility check. Only the installed renderer supplies panel HTML.
The adapter returns text and allowlisted Django destinations. A live
link resolves through Notes services in the configured default project.
The link and destination share the workspace access and live goal check.
While the bound goal is missing, links to current records are unavailable.
Restoring the goal restores links to surviving records. This restriction
only affects workspace navigation. The bearer API keeps its project scope
and authorized historical bookmarks remain inspectable.
Historical identity uses project, typed UUID, operation and change.
The saved page checks the exact operation and change before reading
the Notes Revision and rechecks the disclosure after rendering.

Graph access, current record access, permission to inspect history and
permission to recover a receipt are checked separately. With the host's
explicit `NOTES_HISTORY_AUDITORS` opt-in, grant `view_project` plus
`view_history` on the project for read-only inspection. Without opt-in,
the adapter retains its editor requirement. The global mask hides historical
values, reasons and app links while retaining authorized event metadata.
It does not redact the independently authorized graph or live documents.

For synthetic object restrictions `NOTES_HISTORY_HIDDEN` maps
`(user_id, project_id)` to sets of `(model_label, canonical_uuid_string)`.
Either principal or sponsor can restrict disclosure. Hidden roots remove
all their events and no-ops. Hidden children remove affected rows before
paging. If either snapshot includes a hidden child, even unchanged, withhold
the entire comparison, exact receipt, shared reason and briefing summary.
Selecting a single visible section alone imposes no extra masking.
These are static test policies. There is no live policy editor or scanning
of unrelated free text. Already displayed pages recheck on visibility and
login events. See [tab limits](README.md#accounts-and-navigation).

## Test map

| Baseline behavior | Installed GoOSe owner | Example host owner |
| --- | --- | --- |
| Domain commands, replay, query boundaries, immutable evidence and resumption | Shared writers, registry and sessions | `tests/notes/` including the original bearer suite and separate PostgreSQL benchmark |
| Read-only navigation, direct scope, revocation, delegation and independent masking | `browser_tests/inspection.py` and `browser_tests/policy.py` | `tests/test_inspection.py` including SQL capture, historical bookmarks and whole-snapshot restrictions |
| Interrupted and deleted work, escaped worker text and blank reasons | Shared inspection templates and neutral adapter tests | HTTP comparisons and 11 inputs × two writers × two timelines, persisted evidence and API checked separately |
| Preview overflow and section deletion across pages | Shared preview, cursor and lookahead tests | Twelve-change deletion, scoped child cursor and revocation |
| Real login and two-way navigation | Neutral `browser_tests/inspect_walk.py` | `tests/browser.py`, `document_browser.py`, `editor_browser.py` and `inspection_browser.py` with disposable operator helpers |

The [product walkthrough](WALKTHROUGH.md) includes direct access checks,
a temporary historical mask and a separate optional seed. No schema or
data conversion here. Roll back by restoring the previous host checkout
and its matching wheel. Preserve the evidence database.

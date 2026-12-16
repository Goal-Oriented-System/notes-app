# BeeDesk product walkthrough

**Can you tell who changed a date, why, and what remains unresolved?**
Start with a document in Notes. Use GoOSe when you need to investigate.
Both views use the same Django login. Everything here runs locally with
synthetic data. No browser automation is needed.

## Start from an empty desk

Use a fresh directory and a Git HTTPS credential helper with read access to
both repositories. Keep tokens out of commands. Use Python 3.12 or 3.15.

```sh
git clone --branch DEV_REFOCUS --single-branch https://github.com/Goal-Oriented-System/goose-example-app.git beedesk
cd beedesk
python3 -m venv .venv
source .venv/bin/activate
SOURCE_DATE_EPOCH=1704067200 python -m pip install --no-cache-dir -r requirements.txt
python -m pip check
python manage.py migrate
python manage.py createsuperuser --username alice
python manage.py human bob
python manage.py runserver
```

Enter local passwords when prompted. Visit <http://localhost:8000/> as
Alice. Use a private window or a second browser profile for Bob. Tabs in
one profile share a login. Keep JavaScript enabled for access rechecks.

1. Bookmark **Personal**. From **All workspaces** create **South** and
   **North**. Keep each in its own tab. Switch with the workspace menu and
   reload the bookmarks. The address identifies the workspace.
2. Invite `bob` in North. As Bob accept on the home page. North should
   have no project access yet. Try Alice's South URL as Bob. It should be
   unavailable. Leave **Grant project access** off in North so Bob can be
   the read-only auditor later.
3. As Alice open North → **Open notes** → **+ New note**. Create **Field
   log** with body **Meeting**. Add one section containing **May**. Under
   **Notes → Labels** create **Dates**. Reopen Field log and use **Choose
   labels** to attach Dates. Bookmark the note. Search for **May**.
4. Stop the server with Ctrl-C. Run `python manage.py runserver` again
   from this directory. Reopen the bookmark and check the section and
   label. Select **Edit note**, type a draft and leave it unsaved.

## Interrupt a worker and recover

In another terminal open the same checkout and activate the same venv.
Use only this fresh scenario with one North, one note, one section and
Bob already joined. Start the shell below once. Leave it open for the
later access check.

```sh
cd beedesk
source .venv/bin/activate
python manage.py shell -i python
```

```python
from api.models import Organization
from tests.inspection_workers import provision, worker, revise, recover
org = Organization.objects.get(name="North")
project = org.workspacedefault.project
origin = "http://127.0.0.1:8000"
provision(org, project)
work = worker(origin, project, "first", revise)
print(work)
```

The [local clients](tests/inspection_workers.py) provision separate
worker identities and an audit grant for Bob. The first worker uses REST
to open a session, change May to `June <draft>`, give the reason
`Calendar <revision>`, ask **Which year?** and update the goal. It leaves
no handoff. Allow about ten seconds for expiry. The operator runs
`expire_sessions` twice on this disposable database. Retrying the write
returns 409. An authorized receipt lookup still distinguishes a committed
key from a missing key (200 and 404). After credential revocation both
return the same 403. The printed numbers identify the session and actor.

Now run this in the same shell. The second worker gets only the project
and its own identity. It discovers the prior assignment through the REST
guide, opens its own session and checks the last effect against history.

```python
operation = worker(origin, project, "second", recover)
print(operation)
```

* Submit Alice's stale draft. Expect a conflict with the draft intact.
  The assignment and document both changed, so the assignment check wins.
  Copy any text you need before cancelling. There is no committed operation
  for this rejection. Retained graph attempts are separate evidence. You
  cannot reconstruct the failed form body later.
* On the note open **History**. Filter by the first worker's actor ID and
  `notes.edit_section`. Open the numbered operation, change and **Earlier
  version**. Bookmark the comparison. Check May, June and the reason.
* Open the operation's **Session · Instruction** link. Look for **Check
  the published dates.**, the original and current goal, interruption,
  **Which year?** and **Outcome unknown**. Neither the change nor the
  recovery proves the year or completes the assignment.

### Correct the date and check both edits

1. Follow **GoOSe → Workspace → routine** back through the first worker’s
   session and operation to **Current record**. Beside the section that
   says `June <draft>`, select **Edit section**. Replace the text with
   **June (year unknown)**. Enter **The year still needs confirmation.**
   as the reason and save. Check the section changed and the note body
   still says **Meeting**.
2. Separately, select **Make a correction** at the top of the note. This
   edits the parent note. Change its body to **Meeting date pending
   confirmation.** and enter **Flag the open date in the summary.** as
   the reason. Save. Under **History** open **Earlier version** on that
   operation. Check the two note bodies and the unchanged corrected
   section on both sides. A reason alone can yield a receipt without a
   version increase or a saved change.
3. Return to the note. Choose **Section history** beside the date, enter
   `notes.edit_section` in **Exact action** and select **Filter**. Leave
   **Actor ID** blank. Expect two updates, newest first. Compare their
   actor numbers, stated reasons and **Earlier version** links.

   | Actor | Stated reason | Before | After |
   | --- | --- | --- | --- |
   | Human (Alice) | The year still needs confirmation. | `June <draft>` | June (year unknown) |
   | Bot (first worker, sponsored by Alice) | `Calendar <revision>` | May | `June <draft>` |

   The worker’s actor number should match the second number printed in
   `work`. Alice’s number should match its sponsor. Both comparisons refer
   to the same section ID. Bookmark both. The worker’s original comparison
   should still match your first bookmark.
4. Reopen the first worker’s session. **Which year?** should still be open
   with **Outcome unknown**. The human clarified the uncertainty without
   establishing a year.

### Mask, revoke and delete

As Bob reopen North, the note, History and both saved comparisons. There
should be no edit controls. Save the direct URLs. Stop the server and run
this from the activated server terminal to mask Bob's historical values
for one process only.

```sh
python manage.py shell -c '
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
settings.NOTES_HISTORY_MASKED_PRINCIPALS = {get_user_model().objects.get(username="bob").pk}
call_command("runserver", "127.0.0.1:8000", use_reloader=False)'
```

Refresh as Bob. Event metadata remains, the reason and saved values are
withheld, and separately permitted live text remains readable. Stop with
Ctrl-C and restart normally. Confirm the comparison is readable again.
In the still-open operator shell remove only the synthetic history grant.

```python
project.teamgrant_set.get(team__name="Auditors", permission__codename="view_history").delete()
```

Refocus and reload Bob's bookmarks. History and both comparisons should
be unavailable even though Bob can still read the live note. Sign out,
then retry the URLs. Already visible pages receive no instant remote
revocation push. New requests check current access. As Alice delete the
note. Its live bookmark should fail. Alice's two comparison bookmarks should
still show the saved pairs without a live destination. See the
[inspection reference](INSPECTION.md) for access rules and filters.

### Individual credentials

The operator uses `issue_credential` per worker, scoped to this project
with Alice as sponsor. It supplies the bearer directly in memory to one
loopback client, rejects redirects and proxies, revokes in `finally` and
checks denial. No browser session, shared token or worker-supplied ID can
substitute. For separate clients use a trusted secret store with delivery
restricted to the intended worker. Never paste secrets in chat, source,
URLs or logs. If interrupted before cleanup, revoke outstanding credentials
for these two disposable identities in the operator shell before retrying.

```python
from api.models import Credential
from django.utils import timezone
Credential.objects.filter(project=project, sponsor=org.owner, principal__username__in=["first", "second"], revoked_at=None).update(revoked_at=timezone.now())
```

## Optional ready-made example

Use a **second empty clone** named `beedesk-demo`. Repeat the first setup
block with that directory through `migrate` only. Stop the other server.
Run these commands instead of creating users.

```sh
python manage.py seed_demo
python manage.py changepassword demo-owner
python manage.py changepassword demo-auditor
python manage.py runserver
```

Sign in as `demo-owner`. Open **North Depot → Notes → Orchard delivery**.
Inspect the **Incoming** label and the section changing from **Expected 4
May** to **Expected 8 May**. After at least ten seconds, run
`python manage.py expire_sessions` in another activated terminal. Inspect
the interrupted dispatch session and its open question. As owner edit the
note body. Stop the server, run `python manage.py seed_demo` again and
restart. Reopen the edit with the same password.

In a separate profile `demo-auditor` can read North and its history but
cannot edit or open South Depot. Remove the auditor from North and try
the same bookmark. Repeating the seed preserves removal, edits and
deletions. The first run is atomic and restricted to the default local
development SQLite path. It refuses an unrelated populated installation.
It sets no passwords, leaves no issued bearer active and never signs
anyone in. Dispatch and relief are distinct passwordless workers. Use the
unseeded exercise for the live two-worker REST exchange.

## Integrating another app

1. Install the [pinned upstream dependency](README.md#dependency-and-rollback)
   in the host. Follow [settings](config/settings.py) for Django auth,
   sessions, DRF, `api.apps.ApiConfig`, `work_history` and
   `api.access.ProjectBackend`. Migrate and bind each permitted workspace
   to its project and goal explicitly.
2. Opt independent [roots](apps/notes/models.py) into `TrackableMixin`.
   Validate declarations in [AppConfig](apps/notes/apps.py). Note owns
   sections. Label has an independent lifetime. Label membership is tracked
   on Note. Exclude the join model, inverse links and project pointers
   from traversal. Django can check relationships but cannot decide ownership.
3. Route HTML and REST through [protected commands](apps/notes/services.py).
   Keep authorization, expected versions, operation keys, write guards,
   domain validation and native before/after evidence in the transaction.
   Supply explicit worker sessions or use the signed human assignment.
4. Register the [adapter](apps/notes/history.py) in `WORK_HISTORY_ADAPTERS`.
   Define stable scoped IDs, deletion rules, complete snapshot disclosure,
   masking, saved versions and allowed destinations in
   `WORK_HISTORY_BROWSER_ROUTES`. Mount [login-protected routes](config/urls.py)
   and link **History** from each record. Keep live and historical access
   checks separate.

The remaining work per app is mostly deciding what constitutes one change
and which related values can be shown together. Reusing existing native
revisions could avoid duplicate snapshots. It requires equivalent deletion
and masking behavior. Manual team grants and trusted shell provisioning
are awkward for repeated demos. A small operator command could replace
them if another app needs the same policy. This checkpoint uses a single
database and server-rendered pages. It establishes no cross-service delivery,
financial integration, automated verification or deployment procedure.

# Standalone verification and remaining host coverage

The [frozen B13 checkout](https://github.com/Goal-Oriented-System/notes-app/tree/14d4ba92bd08f92dad838187bcc12785ab1c1fde)
is the runnable prior configuration. Restore its entire tree and pinned
dependency in a separate environment with its own synthetic database.

```sh
git worktree add --detach ../notes-b13 14d4ba92bd08f92dad838187bcc12785ab1c1fde
cd ../notes-b13
# Follow that revision's README.md and WALKTHROUGH.md.
```

The former application, tests and example are retained under reference/b13
for comparison only. Do not install them or add that directory to the
Python path. The new initial migration creates folders and document tables
against standalone tracking. It does not upgrade a host schema. Roll back
by switching to the isolated prior installation.

## Where to check each behavior

Follow the [baseline matrix](https://github.com/Goal-Oriented-System/main-server/blob/70cf87dd11b4660b25a94fbf1a2a9672b6e77e2b/baseline/COVERAGE.md)
for the original 117 tests, browser scripts, timing probe and exact counts.
The smaller installed suite proves the folder application. It does not
establish host parity.

| Former B13 area | Standalone coverage | Integrated coverage still required |
| --- | --- | --- |
| host, desk | test_access checks login, current folder scope, CSRF, signed intent and optional action. test_services checks package isolation. | S5–7 own team and project grants, invitations, stale pages, scope withdrawal, logout, browser/bearer isolation, assets and mounts. |
| documents, editors | test_documents and test_editors exercise search, lifecycle, native line endings and unchanged fields, changes versus no-ops, label conflicts, invalid commands, exact retries, linked deletion and stale drafts. restart.py exercises sign-in, two tabs, a conflicting section edit and retained draft, narrow and desktop restart, search and deletion. | S6 repeat the 54 editor variants under integrated bindings, automatic admission, session and logout races, full native browser text and label retry paths. S7 checks correction and visible reasons. |
| notes/commands, notes/unicode | test_services covers version and text rejection, folder isolation, identity reuse, relationship modes and locks. | S6 repeat the full Unicode and HTTP matrices including 11 commands across 16 variants, sponsors and revocation. |
| notes/history, notes/evidence | test_services checks revisions, combined changes, rollback, replay and guards. Upstream owns generic append-only and transaction tests. | S6 carry over receipt races, closed/expired retries, all revision guard paths, worker identity and rollback with graph admission. |
| notes/queries, inspection, notes/briefings | No history UI or graph. Optional actions are exercised with a test host. | S6–8 verify delegated receipts, both history directions, field masking, deleted keys, grant checks, paging, causal links and bounded recovery. |
| demo and timing probe | Only local, temporary users. | S8 owns repeatable seed, two workers, interruption and correction, password and deletion safety, measured query plans and final walkthrough. |

Run the commands in README.md. Seven concurrency tests require PostgreSQL.
They cover section versus note, membership versus section, label races,
both link/delete orders, authorization after waiting and same-key contention.
SQLite skips these tests. The restart script uses SQLite and Chromium.

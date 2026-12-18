# Notes public IDs, version 1

The standalone example serves HTML. The installed wheel also supplies
converters and projections for the [S6 host](https://github.com/Goal-Oriented-System/main-server/pull/9).
Both surfaces use the same case-sensitive values.

| Key in beedesk_notes.keys | Public locations | Internal input |
| --- | --- | --- |
| FolderKey | folder_id in HTML and API paths | positive integer below 2⁶³ |
| NoteKey | note_id in paths and commands, note id in lists, details and snapshots | UUID |
| SectionKey | section_id in paths and commands, sections[].id | UUID |
| LabelKey | label_id in paths and commands, label_ids[] on forms and JSON, label id and labels[].id | UUID |

Receipt root_id identifies the label for label creation, rename or deletion,
and the note for all other actions, including section and membership changes.
Apply the same rules to result and its children. Keep operation_id, version,
status, action, session, intent, organization, project and user fields unchanged.
The folder is selected by the URL. Clients cannot override it in a body.

```python
from uuid import UUID
from beedesk_notes.keys import FolderKey, NoteKey, SectionKey, LabelKey
from beedesk_notes.transport import decode_command

assert FolderKey().to_url(7) == "f-AXs1ig"
assert NoteKey().to_python("n-vxmDzq") == UUID(int=1)
assert SectionKey().to_url(UUID(int=1)) == "s-vxmDzq"
assert LabelKey().to_url(UUID(int=1)) == "l-vxmDzq"
assert decode_command({"label_ids": ["l-vxmDzq"]}) == {"label_ids": [UUID(int=1)]}
```

## Stability and limits

Use 64-bit Python and sqids 0.5.2 with the explicit alphabet in keys.py,
minimum payload length 6 and empty blocklist. Folder IDs encode a single
number. A UUID exceeds the library's single-number limit. Split all 128 bits
into three unsigned words of 46, 41 and 41 bits from high to low and encode
them together. The payload is 6–12 characters for folders and 6–25 for UUIDs,
plus a two-character type prefix. Real random UUIDs usually need most of
that space. No truncation, mutable lookup, secret, collision retry or content
filtering is involved. Treat a codec change as a public link change.
Decoding checks type, alphabet, length, word count, ranges and exact
re-encoding. Raw UUIDs, numeric folder paths and aliases are rejected.

The encoding is reversible. Always check the current principal, parent
scope, folder and command permissions. A well-formed key can identify a
missing, deleted or foreign record. Keep all membership and section lookups
within the authorized folder and parent note.

## Integration checklist

1. Pin the reviewed Notes commit and SHA-256 in the host wheel build and
   install sqids==0.5.2 before the offline wheel install. Reproduce the
   wheel as in README.md. Check the import path outside the checkout.
2. In config/urls.py register FolderKey as in the example. Replace integer
   folder captures in the HTML mount and desk/notes_api_urls.py. Register
   NoteKey, SectionKey and LabelKey under unique API converter names there
   in place of the old generic PublicKey. Django supplies typed internal
   targets. Reverse with internal PKs. Keep workspace conversion separate.
3. In desk/notes_api.py reject duplicate URL/body targets, then call
   beedesk_notes.transport.decode_command once on the parsed JSON object.
   Move only COMMANDS[action] target fields into targets. Pass remaining
   data and targets to services.apply. Invalid body keys raise ValueError
   (400). Invalid route keys fail resolution (404). Keep current media,
   access and session checks, versioning and exact replay before live lookup.
4. Use public_record("notes", row) for every authorized browse result and
   detail, and public_record("labels", row) for each label. Preserve paging.
   Use public_receipt on the trusted receipt in the common response path for
   first write, retry and authorized recovery. Keep 204 responses empty.
   Recovery can return a null result with an encoded root after deletion.
   These projections copy the returned fields and need no live database rows.
   Stored commands, audit references, revision snapshots and trusted service
   results retain their internal IDs.
5. Recheck typed bookmarks across restart, API/HTML round trips, stale
   versions, foreign keys, revoked access, retries and deleted targets in
   the integrated host. Standalone checks cannot establish host parity.

No schema change. Use clean synthetic installations. For the UUID comparison
or rollback use the isolated [S4 tree](https://github.com/Goal-Oriented-System/notes-app/tree/3d4f1eabf1452580a249b714cd20ce7646aa8996)
and its matching host pins. Bookmarks are specific to each contract.
[The frozen B13 configuration](TRANSFER.md) remains separate.

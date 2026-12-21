# Notes public IDs, version 2

Installations mount the same Notes routes and use the same case-sensitive
public values. This v2 contract intentionally changes all v1 public values;
existing v1 links and bookmarks are invalid and are not accepted.

| Key in notes.keys | Public locations | Internal input |
| --- | --- | --- |
| ScopeKey | scope_id in HTML and API paths | positive integer below 2⁶³ |
| NoteKey | note_id in paths and commands, note id in lists, details and snapshots | UUID |
| SectionKey | section_id in paths and commands, sections[].id | UUID |
| LabelKey | label_id in paths and commands, label_ids[] on forms and JSON, label id and labels[].id | UUID |

Receipt root_id identifies the label for label creation, rename or deletion,
and the note for all other actions, including section and membership changes.
Apply the same rules to result and its children. Keep operation_id, version,
status, action, session, intent, organization, project and user fields unchanged.
The installation scope is selected by the URL. Clients cannot override it in a body.

```python
from uuid import UUID
from notes.keys import ScopeKey, NoteKey, SectionKey, LabelKey
from notes.transport import decode_command

assert ScopeKey().to_url(7) == "f-znytrk"
assert NoteKey().to_python("n-txrbqg") == UUID(int=1)
assert SectionKey().to_url(UUID(int=1)) == "s-txrbqg"
assert LabelKey().to_url(UUID(int=1)) == "l-txrbqg"
assert decode_command({"label_ids": ["l-txrbqg"]}) == {"label_ids": [UUID(int=1)]}
```

## Stability and limits

Use 64-bit Python and sqids 0.5.2 with the explicit alphabet
`bcdghjklmnpqrstvwxyz`, minimum payload length 6 and the library's default
blocklist. Scope IDs encode a single number. A UUID exceeds the library's
single-number limit. Split all 128 bits into three unsigned words of 46, 41
and 41 bits from high to low and encode them together. The payload is 6–16
characters for signed-64-bit scopes and 6–34 for UUIDs, plus a two-character
type prefix.
No truncation, mutable lookup, secret, collision retry or content filtering
is involved. Treat a codec change as a public link change.
Decoding checks type, alphabet, length, word count, ranges and exact
re-encoding. The v2 alphabet intentionally changes public values; old v1
Sqids are not accepted. Raw UUIDs, numeric folder paths and aliases are
rejected.

The encoding is reversible. Always check the current principal, parent
scope and command permissions. A well-formed key can identify a
missing, deleted or foreign record. Keep all membership and section lookups
within the authorized installation scope and parent note.

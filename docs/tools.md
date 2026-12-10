# Tools

Apple Mail MCP provides **14 MCP tools** — a consolidated API designed for AI assistants.

## Overview

| Tool | Purpose | Parameters |
|------|---------|------------|
| `list_accounts()` | List email accounts | — |
| `list_mailboxes()` | List mailboxes | `account?` |
| `get_emails()` | Get emails with filtering | `account?`, `mailbox?`, `filter?`, `limit?` |
| `get_email()` | Get single email with content + attachments | `message_id`, `account?`, `mailbox?` |
| `search()` | Search emails | `query`, `account?`, `mailbox?`, `scope?`, `limit?`, `exclude_mailboxes?`, `before?`, `after?`, `highlight?` |
| `get_email_links()` | Extract links from an email | `message_id`, `account?`, `mailbox?` |
| `get_email_attachment()` | Extract attachment content | `message_id`, `filename`, `account?`, `mailbox?` |
| `get_attachment()` | *Deprecated* — use `get_email_attachment()` | `message_id`, `filename`, `account?`, `mailbox?` |
| `update_email_status()` | **Write.** Mark read/unread, flag/unflag | `message_ids`, `read?`, `flagged?`, `account?`, `mailbox?` |
| `move_email()` | **Write.** Move / archive / trash | `message_ids`, `target_mailbox`, `account?`, `mailbox?` |
| `send_email()` | **Write.** Draft by default; send with `confirm` | `to`, `subject`, `body`, `cc?`, `bcc?`, `account?`, `confirm?`, `attachments?` |
| `create_draft(to, subject, body, ...)` | **Write.** Save an unsent draft | to, subject, body, cc, bcc, account, attachments |
| `reply_email(message_id, body, ...)` | **Write.** Native reply; draft by default | message_id, body, account, mailbox, reply_all, confirm, attachments |
| `reply_draft(message_id, body, ...)` | **Write.** Native reply draft; no send option | message_id, body, account, mailbox, reply_all, attachments |

### Tool annotations

Every tool declares MCP tool annotations so clients and gateways can classify it without guessing from its name. All eight tools only read mail and declare `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, and `openWorldHint: true` (the tools reach external systems: Mail.app and, through it, the accounts' mail servers). `get_email_attachment()` and `get_attachment()` write the extracted file to a local cache, but never change mail state. The hints are advisory: they do not replace read-only mode or account exclusion.

---

Every tool exposes [MCP annotations](https://gofastmcp.com/servers/tools#mcp-annotations).
Reads are read-only and idempotent; status updates are non-destructive and
idempotent; mailbox moves and draft-only tools are non-destructive writes.
`send_email` and `reply_email` remain destructive because they can transmit.
All use `openWorldHint=true`. Attachment extraction writes a local cache but
does not change mail. Hints are advisory: clients choose their approval UI,
and every write remains blocked in read-only mode.

## `list_accounts()`

List all configured email accounts in Apple Mail.

**Parameters:** None

**Returns:** List of accounts with `name` and `id` fields.

```python
list_accounts()
# → [{"name": "Work", "id": "abc123"}, {"name": "Personal", "id": "def456"}]
```

---

## `list_mailboxes()`

List all mailboxes for an email account.

**Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `account` | `string?` | env default | Account name |

**Returns:** List of mailboxes with `name` and `unreadCount` fields.

```python
list_mailboxes()
# → [{"name": "INBOX", "unreadCount": 5}, {"name": "Sent", "unreadCount": 0}]

list_mailboxes("Work")
# → [{"name": "INBOX", "unreadCount": 12}, ...]
```

---

## `get_emails()`

Get emails from a mailbox with optional filtering. This is the primary tool for listing emails.

**Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `account` | `string?` | env default | Account name |
| `mailbox` | `string?` | `INBOX` | Mailbox name |
| `filter` | `string?` | `all` | Filter type (see below) |
| `limit` | `int?` | `50` | Max emails to return |

**Filters:**

| Filter | Description |
|--------|-------------|
| `all` | All emails (default) |
| `unread` | Only unread emails |
| `flagged` | Only flagged emails |
| `today` | Emails received today |
| `last_7_days` | Emails from the last 7 days |
| `this_week` | Alias for `last_7_days` |

**Returns:** List of email summaries sorted by date (newest first), each with: `id`, `subject`, `sender`, `date_received`, `read`, `flagged`.

```python
get_emails()
# All emails from default mailbox

get_emails(filter="unread", limit=10)
# 10 most recent unread emails

get_emails("Work", "INBOX", filter="today")
# Today's work emails
```

---

## `get_email()`

Get a single email with full content. Uses a 4-strategy cascade to find the message:

0. Read the `.emlx` file directly from disk via the index (~1–5ms, no JXA)
1. Try the specified mailbox directly via JXA
2. Look up the email's real location in the FTS5 index, then JXA
3. Iterate all mailboxes with per-mailbox error handling (15s timeout, max 50 mailboxes)

**Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `message_id` | `int` | *required* | Email ID (from list/search results) |
| `account` | `string?` | env default | Helps find the message faster |
| `mailbox` | `string?` | `INBOX` | Helps find the message faster |

**Returns:** Full email with: `id`, `subject`, `sender`, `content` (full body text), `date_received`, `date_sent`, `read`, `flagged`, `reply_to`, `message_id` (RFC 822 Message-ID header), `to` and `cc` (lists of `{name, address}`; `name` is `""` when the header has no display name), `attachments` (list of `{filename, mime_type, size}`).

```python
get_email(12345)
# → {"id": 12345, "subject": "Meeting notes", "content": "Hi team,...",
#    "attachments": [{"filename": "notes.pdf", "mime_type": "application/pdf", "size": 52340}], ...}
```

!!! tip
    If `account` and `mailbox` are not provided, the server searches all mailboxes in the default account to find the message.

!!! note
    The `attachments` list comes from JXA and only reports file attachments visible in Mail.app's UI. For reliable extraction (including inline images), use `get_email_attachment()`.

---

## `search()`

Search emails with automatic FTS5 optimization. Uses the FTS5 index for fast search (~2ms) when available, falls back to JXA-based search otherwise.

**Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `query` | `string` | *required* | Search term or phrase |
| `account` | `string?` | `None` | Account filter. `None` = search all (FTS) or default (JXA) |
| `mailbox` | `string?` | `None` | Mailbox filter. `None` = search all (FTS) or default (JXA). With the index: full path (`Archive/2025`), parent (`[Gmail]` → its subfolders), or an unambiguous folder name (`2025`); case-insensitive. An ambiguous name raises with the full paths to retry with |
| `scope` | `string?` | `all` | Search scope (see below) |
| `limit` | `int?` | `20` | Max results |
| `offset` | `int?` | `0` | Skip first N results (for pagination) |
| `exclude_mailboxes` | `list?` | `["Drafts"]` | Mailboxes to exclude (FTS/attachment scopes only). A name excludes every mailbox it matches — full path, folder name, and everything below either |
| `before` | `string?` | `None` | Only return emails before this date (YYYY-MM-DD) |
| `after` | `string?` | `None` | Only return emails after this date (YYYY-MM-DD) |
| `highlight` | `bool?` | `False` | Highlight matching terms in results |

**Scopes:**

| Scope | Searches | Engine |
|-------|----------|--------|
| `all` | Subject + sender + body | FTS5 (if indexed) |
| `subject` | Subject line only | FTS5 column filter (if indexed) |
| `sender` | Sender field only | FTS5 column filter (if indexed) |
| `body` | Body content only | FTS5 (if indexed) |
| `attachments` | Attachment filenames; every term must appear in the name | SQL (requires index) |

**Returns:** List of results sorted by relevance (FTS5) or date (JXA fallback), each with: `id`, `subject`, `sender`, `date_received`, `score`, `matched_in`, and optionally `content_snippet`, `account`, `mailbox`.

**When nothing is found**, the return is `{"result": [], "hint": "..."}` instead of a list. The hint distinguishes three different situations, so a caller never mistakes an unusable index for an empty mailbox:

| Situation | What the hint says |
|-----------|--------------------|
| Genuine zero match | Try fewer keywords, check spelling, widen the scope |
| No index built | Subject and sender were searched live; **body text was not**. Names the index path and `apple-mail-mcp index` |
| Index exists but holds 0 emails | The build could not read your mail — names the index path and the Full Disk Access prerequisite |

**When the index is behind**, the return is `{"result": [...], "note": "..."}`. That happens when the last sync is more than an hour old and no running server holds the index writer lock, so mail that arrived since then is absent from search. The note gives the last sync time and points to `get_emails()` for recent mail and to `apple-mail-mcp sync`. An empty result carries the note alongside the keyword hint; if `after` is later than the last sync, the note is the hint, because no other keywords can match mail the index does not hold.

**Scopes only the index can serve raise instead of returning empty**: `scope="body"`, `scope="attachments"`, and any `before`/`after` filter fail with a message naming the index path and how to build it. Subject and sender searches keep their live fallback.

```python
search("invoice")
# Search everywhere — uses FTS5 for instant results

search("john@example.com", scope="sender")
# Find emails from a specific sender

search("meeting notes", scope="body")
# Search body content only

search("pdf", scope="attachments")
# Find emails with PDF attachments

search("budget xlsx", scope="attachments")
# Filenames containing every term, in any order

search("deadline", limit=5)
# Top 5 results

search("invoice", after="2025-01-01", before="2025-12-31")
# Emails from 2025 only

search("meeting", limit=20, offset=20)
# Page 2 of results (skip first 20)

search("meeting", highlight=True)
# Results with matching terms highlighted
```

---

## `get_email_links()`

Extract all links (URLs) from an email's body content.

**Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `message_id` | `int` | *required* | Email ID |
| `account` | `string?` | `None` | Account (helps disambiguate) |
| `mailbox` | `string?` | `None` | Mailbox (helps disambiguate) |

**Returns:** List of links found in the email body.

```python
get_email_links(12345)
# → [{"url": "https://example.com/invoice", "text": "View Invoice"}, ...]
```

---

## `get_email_attachment()`

Extract attachment content from an email. Parses the raw `.emlx` MIME structure, so it works for all attachment types including inline images.

**Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `message_id` | `int` | *required* | Email ID |
| `filename` | `string` | *required* | Attachment filename to extract. Case and repeated spaces are ignored; a name that matches nothing raises an error listing the email's attachments |
| `account` | `string?` | `None` | Account (helps disambiguate) |
| `mailbox` | `string?` | `None` | Mailbox (helps disambiguate) |

**Returns:** Dictionary with `filename`, `mime_type`, `size`, and `file_path`. The attachment bytes are written to `~/.apple-mail-mcp/attachments/` (owner-only permissions, cleaned up after 24 hours) and the path is returned — content is never inlined in the response.

```python
get_email_attachment(12345, "invoice.pdf")
# → {"filename": "invoice.pdf", "mime_type": "application/pdf",
#    "size": 52340, "file_path": "/Users/you/.apple-mail-mcp/attachments/tmpa1b2/invoice.pdf"}
```

A denied read of the email file (no Full Disk Access on the process running the server) raises an error naming the permission problem; "not found" means the attachment genuinely isn't in that message.

!!! note
    Requires the FTS5 search index. If upgrading from v0.1.x, run `apple-mail-mcp rebuild` to populate attachment metadata.

---

## `get_attachment()` *(Deprecated)*

!!! warning
    `get_attachment()` is deprecated since v0.2.0. Use `get_email_attachment()` instead. The old name still works but may be removed in a future release.

Identical to `get_email_attachment()`. See above for parameters and return value.

---

## Write tools

The three tools below mutate Mail.app state. They share one contract:

- **Off in read-only mode** — `APPLE_MAIL_READ_ONLY=true`, `[server] read_only = true`, or `apple-mail-mcp serve -r` makes every write tool raise `PermissionError` before touching Mail.app.
- **Hidden accounts stay hidden** — an account listed in `exclude_accounts` is reported as not found; the default account is never silently substituted with a hidden one.
- **Bounded batches** — `message_ids` is deduplicated and clamped to 10 ids per call; extra ids are dropped, an empty list is an error.
- **The result is the new state**, not `{"success": true}`, so the caller can verify what Mail.app reports after the change.

---

## `update_email_status()`

Mark messages read/unread and/or flagged/unflagged. Pass only the flags you want to change.

**Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `message_ids` | `list[int]` | *required* | Message IDs (≤ 10) |
| `read` | `bool?` | `None` | `True` marks read, `False` unread, `None` unchanged |
| `flagged` | `bool?` | `None` | `True` flags, `False` unflags, `None` unchanged |
| `account` | `string?` | env default | Account name |
| `mailbox` | `string?` | `INBOX` | Mailbox holding the messages |

**Returns:** One `{"id", "read", "flagged"}` per message, as reported by Mail.app after the update. Read/flagged flags live in the Envelope Index and the `.emlx` plist footer, not in the FTS5 index, so no index write happens.

```python
update_email_status([12345, 12346], read=True)
# → [{"id": 12345, "read": true, "flagged": false}, ...]
update_email_status([12345], flagged=True, read=False)
```

---

## `move_email()`

Move messages to another mailbox. Archiving and trashing are just moves to `Archive` / `Trash`.

**Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `message_ids` | `list[int]` | *required* | Message IDs (≤ 10) |
| `target_mailbox` | `string` | *required* | Destination — `Archive`, `Trash`, `Work/Projects`, … (alias-aware) |
| `account` | `string?` | env default | Account name |
| `mailbox` | `string?` | `INBOX` | Source mailbox holding the messages |

**Returns:** One `{"id", "account", "mailbox"}` per message with its new location. The target is resolved before any message moves; an unknown target raises `ValueError` and nothing changes.

**Index coherence (eventual):** the index converges through the file watcher or the next sync, which indexes the message under its new mailbox. As a shortcut, the instance that holds the index writer lock evicts the stale source-mailbox row as soon as Mail.app confirms the move. An index-passive instance (for example the second server a desktop client spawns, see #106) skips that step, so a `search()` there can briefly return the old location.

```python
move_email([12345], "Archive")
# → [{"id": 12345, "account": "iCloud", "mailbox": "Archive"}]
move_email([12345, 12346], "Trash")
```

---

## `send_email()`

Compose an email. **Saves a draft by default**; only `confirm=True` transmits.
Prefer `create_draft` when saving an unsent message. Disabled accounts are
rejected; Mail must retain a sender address belonging to the selected account.

**Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `to` | `list[string]` | *required* | Recipient addresses (≥ 1) |
| `subject` | `string` | *required* | Subject line |
| `body` | `string` | *required* | Plain-text body |
| `cc` | `list[string]?` | `None` | CC addresses |
| `bcc` | `list[string]?` | `None` | BCC addresses |
| `account` | `string?` | env default | Account to send from (its primary address is the sender) |
| `confirm` | `bool` | `False` | `False` saves a draft in Mail.app; `True` sends now |
| `attachments` | `list[string]?` | `None` | Absolute (or `~`) paths of local files to attach |

Recipients may be bare addresses or `Name <address>` strings. Names containing
commas must be quoted, for example `'"Doe, Jane" <jane@example.com>'`.

**Friendly names by default.** A bare address is given the display name it
most often used as a sender in the local index (junk and deleted mail not
counted), the most recent one breaking ties, so `jane@example.com` is addressed as `Jane Doe <jane@example.com>`.
A name you supply always wins, an address the index has never seen as a
sender stays bare, and mail in excluded accounts is never consulted. The
names used are in `recipients`; `to`/`cc`/`bcc` stay bare addresses.

**Attachments.** Each entry is an absolute (or `~`) path to a readable,
non-empty regular file: at most 10 files and 25 MB in total, with distinct
file names. Symlinks are resolved first. Hidden files and folders (`~/.ssh`,
`.env`, …) and app data in `~/Library` are refused, which keeps the usual
credential locations out of reach; cloud drives stored there (iCloud Drive,
OneDrive, Dropbox, Google Drive) are allowed. Every check runs before Mail
is called.

Mail drops files attached to a hidden compose window, so a message with
attachments is composed in a **shown** window (in the background, for a few
seconds). The message is saved and read back from Drafts: `attachments_status`
is `confirmed` when the saved copy lists every file, and the window is then
closed. With `confirm=True` the send goes ahead **only** after that check;
otherwise the call fails with "nothing was sent" and the message stays open
in Mail. `unconfirmed` on a draft means the readback (about 15 seconds)
ran out, which a slow server-stored Drafts folder can cause: the window
is left open for you to check, and retrying would create a second draft.
Each list entry contains exactly one recipient. At most 10 recipients across
To/Cc/Bcc; malformed addresses, control characters and ambiguous lists fail
before Mail is called.

**Returns:** `status`, `account`, bare-address `to`/`cc`/`bcc`, `subject`,
structured `recipients: {to: [{name, address}], cc: [...], bcc: [...]}`,
`draft`, `draft_status`, `attachments: [{filename, size}]` and
`attachments_status` (`confirmed`, `unconfirmed`, or `not_applicable` when
nothing was attached).

When uniquely identified after save, `draft` is
`{"account": "Work", "mailbox": "Drafts", "message_id": 12345}` and
`draft_status` is `confirmed`. This is the actual saved Mail message ID,
not the unrelated outgoing-message ID. Localized/provider mailbox names
are returned as stored. Delayed, inaccessible or ambiguous readback returns
`draft: null`, `draft_status: "unconfirmed"` even though save succeeded.
Check Drafts before retrying; repeated calls create separate messages.
Sends return `draft: null`, `draft_status: "not_applicable"`; `sent` means
Mail accepted the request, not recipient delivery. `confirm=True` composes
a new message and does not send a previously saved draft.

```python
send_email(["a@example.com"], "Lunch?", "Thursday works for me.")
# → {"status": "draft", ...}   # review it in Mail.app's Drafts
send_email(["a@example.com"], "Lunch?", "Thursday works for me.", confirm=True)
# → {"status": "sent", ...}
```

!!! warning
    `confirm=True` sends immediately with no further prompt. Agents should surface the draft to the user and only confirm on explicit approval.

---

## `create_draft()`

Same recipient, subject, body and account arguments and return shape as
`send_email`, with **no `confirm` parameter**. Always saves a draft. Its
script contains no send instruction. Read-only mode still blocks it.
CLI: `apple-mail-mcp draft --to 'Name <a@example.com>' -s Hi -b -` reads
the body from stdin; `--attach /path/to/file` (repeatable) attaches files.
`send`, `reply` and `reply-draft` take `--attach` too.

## `reply_draft()` and `reply_email()`

Create a reply using Mail's native reply command for thread headers and
recipients. The original message is re-quoted as plain text after the
supplied body. On Mail 16, a native AppleScript setter applies the body
because JXA rich-text assignment is ignored. The body is verified before
saving or sending. HTML formatting and original attachments are not copied.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `message_id` | `int` | required | Positive numeric Mail ID of the source |
| `body` | `string` | required | Plain-text reply body |
| `account` | `string?` | configured default | Source account and sender account |
| `mailbox` | `string?` | configured default (`INBOX`) | Source mailbox |
| `reply_all` | `bool` | `False` | Let Mail derive all reply recipients |
| `confirm` | `bool` | `False` | **`reply_email` only:** send this new reply |
| `attachments` | `list[string]?` | `None` | Local files to add, as for `send_email` (the original's attachments are not carried over) |

Source identity is scoped to account/mailbox; these tools never search a
different account when lookup fails. `reply_draft` has no send option.
Both enforce the 10-recipient ceiling without dropping recipients.

Returns the compose fields above plus `in_reply_to` (the source Internet
Message-ID) and `threaded`. `threaded=true` requires reading the saved
`In-Reply-To` header and matching its parent ID. It is `false` when readback
shows a mismatched/missing header, and `"unconfirmed"` when no saved header
could be checked (including sent replies). No top-level `message_id` is
added; the numeric draft ID is nested in the scoped `draft` reference.

```bash
apple-mail-mcp reply-draft 12345 -a Work -m Archive -b "Thanks." --reply-all
apple-mail-mcp reply 12345 -a Work -m Archive -b "Thanks." --confirm
```

---

## MCP Resources

Tools are model-invoked (the LLM calls them). **Resources** are typically client-polled — read-only data the MCP client can pull as context without an LLM round-trip.

### `index://status` *(added v0.3.0)*

Read-only JSON snapshot of FTS5 search-index health. Lets clients render an "index OK" indicator or surface staleness without invoking a tool.

**MIME type:** `application/json`

**Payload (when index exists):**

| Field | Type | Description |
|-------|------|-------------|
| `has_index` | `bool` | Always `true` when index file is present |
| `email_count` | `int` | Number of indexed emails |
| `mailbox_count` | `int` | Number of distinct (account, mailbox) pairs |
| `attachment_count` | `int` | Total attachment metadata rows |
| `disk_email_count` | `int?` | Total `.emlx` files on disk (best-effort; `null` if Full Disk Access denied) |
| `db_size_mb` | `float` | Size of index DB on disk, rounded to 0.01 MB |
| `capped_mailboxes` | `int` | Number of mailboxes that hit `APPLE_MAIL_INDEX_MAX_EMAILS` cap |
| `failed_jobs_count` | `int` | `.emlx` files whose parse failed |
| `skipped_files_count` | `int` | Files passed over without an error: over 25 MB, or not a message file |
| `last_sync` | `string?` | ISO-8601 of last sync, or `null` if never synced |
| `staleness_hours` | `float?` | Hours since `last_sync`, rounded to 0.01 |
| `excluded_accounts` | `list[str]` | Account display names hidden via `APPLE_MAIL_INDEX_EXCLUDE_ACCOUNTS` |

**Payload (when no index):**

```json
{
  "has_index": false,
  "message": "No index found. Run 'apple-mail-mcp index' to build it."
}
```

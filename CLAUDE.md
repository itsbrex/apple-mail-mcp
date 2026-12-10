# Apple Mail MCP - Project Instructions

## Project Overview

The only Apple Mail MCP server with full-coverage FTS5 body search. Reliable on large mailboxes (tested at ~73K messages) where AppleScript-based servers timeout, and the only one whose body search has no recency cap. Disk-first email reads (~3ms via .emlx parsing), batch JXA property fetching, and an FTS5 search index for full-text body search (~2ms, BM25-ranked).

## Project Structure

```
src/apple_mail_mcp/
├── __init__.py         # CLI entry point, exports main()
├── cli.py              # CLI commands (index, status, rebuild, serve)
├── server.py           # FastMCP server with 14 MCP tools
├── config.py           # Environment variable configuration
├── choices.py          # Filter/scope Literals shared by server and CLI
├── builders.py         # QueryBuilder, AccountsQueryBuilder
├── executor.py         # run_jxa(), execute_with_core(), execute_query()
├── index/              # FTS5 search index module
│   ├── __init__.py     # Exports IndexManager
│   ├── schema.py       # SQLite schema v6 (full mailbox paths, DLQ + attachments)
│   ├── lock.py         # IndexLock — cross-process single-writer flock (#106)
│   ├── accounts.py     # AccountMap — account name↔UUID cache
│   ├── envelope_direct.py  # Direct Envelope Index SQLite reads (get_emails fast path)
│   ├── manager.py      # IndexManager class (disk-based sync)
│   ├── disk.py         # .emlx reading + get_disk_inventory()
│   ├── sync.py         # Disk-based state reconciliation
│   ├── search.py       # FTS5 search functions
│   ├── mailbox_resolver.py  # Mailbox name → stored full path(s) (#107)
│   └── watcher.py      # Real-time file watcher
└── jxa/
    ├── __init__.py     # Exports MAIL_CORE_JS
    └── mail_core.js    # Shared JXA utilities (MailCore object)
```

## MCP Tools (14 total)

| Tool | Purpose | Key Parameters |
|------|---------|----------------|
| `list_accounts()` | List email accounts | - |
| `list_mailboxes(account?)` | List mailboxes | account (optional) |
| `get_emails(...)` | Unified listing | filter: all/unread/flagged/today/last_7_days |
| `get_email(id)` | Full email content + attachments | message_id |
| `search(query, ...)` | Unified search | scope, before, after, offset, highlight |
| `get_email_links(id)` | Extract links from an email | message_id |
| `get_email_attachment(id, filename)` | Extract attachment content | message_id, filename |
| `get_attachment(id, filename)` | *Deprecated* — use `get_email_attachment()` | message_id, filename |
| `update_email_status(ids, read?, flagged?)` | **Write.** Mark read/unread, flag/unflag | message_ids (≤10), read, flagged, account, mailbox |
| `move_email(ids, target_mailbox)` | **Write.** Move / archive / trash; index catches up eventually (writer evicts early, #66) | message_ids (≤10), target_mailbox, account, mailbox |
| `send_email(to, subject, body, ...)` | **Write.** Draft by default; `confirm=True` sends | to, subject, body, cc, bcc, account, confirm, attachments |
| `create_draft(to, subject, body, ...)` | **Write.** Save an unsent draft | to, subject, body, cc, bcc, account, attachments |
| `reply_email(message_id, body, ...)` | **Write.** Native reply; draft by default | message_id, body, account, mailbox, reply_all, confirm, attachments |
| `reply_draft(message_id, body, ...)` | **Write.** Native reply draft; no send option | message_id, body, account, mailbox, reply_all, attachments |

## MCP Resources (1 total)

| URI | Purpose | MIME |
|-----|---------|------|
| `index://status` | Read-only JSON snapshot of FTS5 index health: `email_count`, `mailbox_count`, `attachment_count`, `disk_email_count`, `db_size_mb`, `capped_mailboxes`, `failed_jobs_count`, `skipped_files_count`, `last_sync`, `staleness_hours`. Lets MCP clients assess index state without invoking a tool. | `application/json` |

### get_emails() Filters

```python
get_emails()                      # All emails (default)
get_emails(filter="unread")       # Unread only
get_emails(filter="flagged")      # Flagged only
get_emails(filter="today")        # Received today
get_emails(filter="last_7_days")  # Last 7 days
```

### search() Scopes

```python
search("invoice")                          # Search everywhere (FTS5)
search("john@", scope="sender")            # Sender only (FTS5 column; JXA fallback without index)
search("meeting", scope="subject")         # Subject only (FTS5 column; JXA fallback without index)
search("deadline", scope="body")           # Body only (FTS5)
search("pdf", scope="attachments")         # By attachment filename (SQL)
search("invoice", after="2025-01-01")      # Date-range filtering
search("meeting", highlight=True)          # Highlighted results
search("meeting", limit=20, offset=20)    # Page 2 of results
```

## Architecture

### Disk-First Sync

**Problem:** JXA-based sync was timing out at 60s for large mailboxes.

**Solution:** State reconciliation via filesystem scanning:

```
Startup Sync Flow:
1. Get DB inventory: {(account, mailbox, msg_id): emlx_path}  ← from SQLite
2. Get Disk inventory: {(account, mailbox, msg_id): emlx_path}  ← fast walk
3. Calculate diff:
   - NEW: on disk, not in DB → parse & insert
   - DELETED: in DB, not on disk → remove from DB
   - MOVED: same ID, different path → re-read the file
```

**Performance:**

| Operation | JXA (old) | Disk (new) | Speedup |
|-----------|-----------|------------|---------|
| Startup sync | 60s timeout | <5s | **12x** |
| Handles deletions | No | Yes | - |
| Handles moves | No | Yes | - |

### Layer Separation

1. **cli.py** - CLI entry point, commands for indexing
2. **server.py** - 14 MCP tools, uses builders and index
3. **builders.py** - Constructs JXA scripts from Python, type-safe
4. **executor.py** - Runs scripts via osascript, handles JSON parsing
5. **index/** - FTS5 search index with disk-based sync
6. **jxa/mail_core.js** - Shared JS utilities injected into all scripts

### Data Flow (JXA Path)

```
MCP Tool → QueryBuilder.build() → executor.execute_query()
                                        ↓
                           MAIL_CORE_JS + script body
                                        ↓
                              osascript -l JavaScript
                                        ↓
                              JSON.parse(stdout)
```

### Data Flow (Disk Sync)

```
Server startup → IndexManager.sync_updates()
                        ↓
         sync.sync_from_disk(conn, mail_dir)
                        ↓
    disk.walk_message_dirs() → list the message folders whose
                               modification time moved (disk_dirs)
                        ↓
    Compare the listed files with the index: NEW, DELETED, MOVED
                        ↓
    NEW → parse_emlx() → INSERT
    DELETED → DELETE from DB
    MOVED → parse_emlx() → REPLACE (path-only UPDATE if it won't parse)
```

### Hybrid Access Pattern

| Access Method | Use Case | Latency | When Used |
|---------------|----------|---------|-----------|
| **Disk (Single)** | Read single email by ID | ~1-5ms | `get_email()` Strategy 0 |
| **Envelope Index SQL** | List accounts, list emails by metadata | ~1-5ms | `list_accounts()` (warm cache), `get_emails()` Strategy 0 (0.4+) |
| **FTS5 (Cached)** | Body search, complex filtering | ~2-10ms | `search()` |
| **JXA (Live)** | Real-time ops, fallback path | ~100-300ms | `list_mailboxes()`, `get_email()` Strategies 1-3, cold `list_accounts()` to seed name cache, fallback for `get_emails()` |
| **Disk (Batch)** | Indexing, sync | ~15ms/100 emails | startup, `apple-mail-mcp index` |

### get_email() Strategy Cascade

```
Strategy 0: Disk read (.emlx)     ← fastest, requires index
    ↓ fail
Strategy 1: JXA specified mailbox ← uses account + mailbox params
    ↓ fail
Strategy 2: Index lookup + JXA   ← finds mailbox via SQLite, then JXA
    ↓ fail
Strategy 3: Iterate all mailboxes ← slowest, always works (with timeout)
```

All strategies return identical response schema. Strategy 0 extracts read/flagged
from plist footer flags bitmask (bit 0 = read, bit 4 = flagged) and date_sent,
reply_to, message_id and to/cc recipients (`[{name, address}]`) from MIME
headers. JXA strategies read recipients via `MailCore.getRecipients()`.

### Design Patterns

| Pattern | Location | Purpose |
|---------|----------|---------|
| **Builder** | `QueryBuilder` | Safe JXA script construction, prevents injection |
| **Singleton** | `IndexManager` | Single SQLite writer, one file watcher |
| **Facade** | `MailCore` JS | Clean API over verbose Apple Events |
| **Factory** | `create_connection()` | Consistent DB configuration |
| **State Reconciliation** | `sync_from_disk()` | Fast diff-based sync |

## FTS5 Search Index

### Database Schema (v6)

```sql
-- Email content cache
CREATE TABLE emails (
    rowid INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL,     -- Mail.app ID (per-mailbox only)
    account TEXT NOT NULL,
    mailbox TEXT NOT NULL,
    subject TEXT,
    sender TEXT,
    content TEXT,                    -- Body text
    date_received TEXT,
    emlx_path TEXT,                  -- Path for sync
    attachment_count INTEGER DEFAULT 0,
    indexed_at TEXT DEFAULT (datetime('now')),
    UNIQUE(account, mailbox, message_id)
);

CREATE INDEX idx_emails_path ON emails(emlx_path);

-- Attachment metadata (one-to-many from emails)
CREATE TABLE attachments (
    rowid INTEGER PRIMARY KEY AUTOINCREMENT,
    email_rowid INTEGER NOT NULL REFERENCES emails(rowid) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    mime_type TEXT,
    file_size INTEGER,
    content_id TEXT
);
CREATE INDEX idx_attachments_email ON attachments(email_rowid);
CREATE INDEX idx_attachments_filename ON attachments(filename);

-- FTS5 index (external content - shares storage with emails table)
CREATE VIRTUAL TABLE emails_fts USING fts5(
    subject, sender, content,
    content='emails',
    content_rowid='rowid',
    tokenize='porter unicode61'
);

-- Triggers keep FTS in sync automatically
-- Sync state tracking per mailbox
CREATE TABLE sync_state (
    account TEXT NOT NULL,
    mailbox TEXT NOT NULL,
    last_sync TEXT,
    message_count INTEGER DEFAULT 0,
    PRIMARY KEY(account, mailbox)
);

-- Message folders as the last sync left them (#84). A sync lists only
-- folders whose modification time or indexed row count has changed.
CREATE TABLE disk_dirs (
    path TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL,
    indexed INTEGER NOT NULL          -- rows indexed for the folder
) WITHOUT ROWID;

-- Dead letter queue for `.emlx` parse failures (added v5).
-- Populated by the watcher and disk-sync paths so operators can
-- audit which messages are missing from the index. Cleared
-- automatically on a successful re-parse of the same path.
CREATE TABLE failed_index_jobs (
    emlx_path TEXT PRIMARY KEY,
    account TEXT NOT NULL,
    mailbox TEXT NOT NULL,
    error_type TEXT NOT NULL,
    error_message TEXT NOT NULL,
    first_seen TEXT DEFAULT (datetime('now')),
    last_seen TEXT DEFAULT (datetime('now')),
    attempt_count INTEGER DEFAULT 1
);
CREATE INDEX idx_failed_jobs_mailbox
    ON failed_index_jobs(account, mailbox);
```

### IndexManager API

```python
from apple_mail_mcp.index import IndexManager

manager = IndexManager.get_instance()

# Build index from disk (requires Full Disk Access)
manager.build_from_disk(progress_callback=None)

# Disk-based sync (fast, <5s)
changes = manager.sync_updates()  # Returns total changes count

# Search indexed content
results = manager.search(query, account=None, mailbox=None, limit=20)

# Get statistics (includes failed_jobs_count from DLQ)
stats = manager.get_stats()  # IndexStats dataclass

# Check staleness
if manager.is_stale():
    manager.sync_updates()

# Single-row primitives (added v0.3.0)
manager.delete_email(message_id, account=None, mailbox=None)
manager.record_parse_failure(emlx_path, account, mailbox, error)
manager.clear_parse_failure(emlx_path)  # called on successful re-parse
```

### Disk Functions

```python
from apple_mail_mcp.index.disk import (
    find_mail_directory,      # → ~/Library/Mail/V10/
    parse_emlx,               # Parse single .emlx file; raises EmlxParseError
    EmlxParseError,           # .cause holds the original exception
    scan_all_emails,          # Iterator over all emails (with content)
    get_disk_inventory,       # Fast walk, NO content parsing → dict
    iter_disk_inventory,      # Streaming variant → generator
    walk_message_dirs,        # The walk itself, one folder at a time;
                              # an `unchanged` test skips folders (#84)
)

# Fast inventory (for sync)
inventory = get_disk_inventory(mail_dir)
# Returns: {(account, mailbox, msg_id): "/path/to/email.emlx", ...}
```

### Sync Functions

```python
from apple_mail_mcp.index.sync import (
    get_db_inventory,     # Get {(account, mailbox, msg_id): path} from DB
    sync_from_disk,       # State reconciliation
    SyncResult,           # Dataclass with added/deleted/moved counts
)

result = sync_from_disk(conn, mail_dir, progress_callback)
# result.added, result.deleted, result.moved, result.errors
```

## Coding Standards

- **Python 3.11+**, type hints required
- **Formatter / linter**: ruff, scoped to `src/ tests/` (`just fmt`, `just lint`)
- Line length: 80 characters

## Developer Workflow

`just` is the single entry point; every recipe is a thin wrapper over
uv/ruff/pytest (`just --list`). The suite is ~3s and fully mocked
(no Mail.app, no `~/Library/Mail` — see `tests/conftest.py`).

| Intent | Command | Cost |
|--------|---------|------|
| One-time setup (deps + hooks + global dev command) | `just setup` | — |
| Link / inspect / undo global dev command | `just dev-link` / `just dev-status` / `just dev-unlink` | — |
| Inner loop, one file | `just test tests/test_server.py -k name` | <1s |
| Rerun last failures | `just tf` | <1s |
| Everything CI runs, same order | `just check` | ~6s |
| Live check against real Mail.app | `just smoke` (`SMOKE_ACCOUNT=…`) | ~20s |
| Type check only (part of `check`) | `just typecheck [paths]` | ~2s |
| Cut a release | `just release X.Y.Z [--push]` | — |

**Global development command:** `just setup` installs a reversible launcher
in `uv tool dir --bin`, pinned to this checkout. Each new invocation runs
the repo's editable `.venv` package and syncs locked dependencies, including
the `watch` extra. Source edits need no reinstall or edit hook. Run `uv lock`
and review the diff after dependency or metadata changes; stale locks fail
at launch. Restart/reconnect already-running MCP servers to load new code.
Use `just dev-status` to inspect the link, `just dev-link` to select this
checkout or refresh the launcher, and `just dev-unlink` to restore the prior
executable. Do not replace it with a registry install during development.
Use the absolute global launcher path for MCP clients: an activated `.venv`
can shadow the command name and bypass launch-time dependency syncing.
See [CONTRIBUTING.md](CONTRIBUTING.md#global-development-command) for client
paths, worktrees, and backup behavior. This workflow applies equally to
Codex, Claude, terminal edits, and Git branch changes.

**Layers of checks, cheapest first:** Claude Code `PostToolUse` hook runs
ruff on the file just edited (`.claude/hooks/ruff-on-edit.sh`, ~100ms) →
`pre-commit` runs ruff on staged files → `pre-push` runs `just check` →
CI runs the same on 3 Python versions. Green `just check` == green CI.

**Definition of done for any change:** `just check` green; CHANGELOG
`[Unreleased]` entry for user-visible changes; docs/tables updated when
`tests/test_release_metadata.py` says so. For JXA-path changes also
`just smoke`. Say explicitly if smoke was not run.

**Drift guards** (`tests/test_release_metadata.py`): `pyproject.toml` ↔
`server.json` versions, CHANGELOG section for the current version, and
the tool roster in `server.py` ↔ counts/tables in README, CLAUDE.md,
docs/. They fail with the list of files to fix.

### Agent delegation (Claude subagents, Codex)

Token spend is a budget, not a by-product. Defaults:

- **Do it inline** when one focused agent can finish it. No swarms for
  single-file edits or a test run.
- **Parallelize only independent work** (e.g. one agent per write tool
  when each owns disjoint functions + tests). Give each a narrow brief:
  goal, the files it owns, the contract in `.claude/skills/write-tool`,
  and "return a ≤10-line summary + `just check` result".
- **Hand over findings, not re-research.** Pass `file:line` pointers
  and the relevant paragraph; never the whole conversation or repo.
- **No recursive delegation** without a stated reason.
- **Stop at the acceptance criterion** (`just check` green + checklist);
  verification depth scales with blast radius — a doc change needs no
  review agent, a new JXA write path gets one reviewer on the diff.
- Skills: `write-tool` (new mutating MCP tool), `jxa-debug` (live
  Mail.app failures). Invoke them instead of re-deriving the checklist.

## Adding New Query Tools

With the consolidated API, extend `get_emails()` filters or `search()` scopes:

```python
# In server.py - adding a new filter
@mcp.tool
async def get_emails(
    ...
    filter: Literal["all", "unread", "flagged", "today", "last_7_days", "starred"] = "all",
    ...
):
    ...
    elif filter == "starred":
        query = query.where("data.flaggedStatus[i] === true")
```

For completely new operations, use `execute_with_core_async()`.
**Write tools** (anything that mutates mail) follow the `write-tool`
skill: `_ensure_writable()` first (enforced by an AST test), hidden-
account gate, `json.dumps()` for every string that enters the script,
bounded batches, and the new state in the return value:

```python
@mcp.tool
async def update_email_status(
    message_id: int,
    read: bool | None = None,
    account: str | None = None,
    mailbox: str | None = None,
) -> dict:
    """Set read status. Returns the resulting state."""
    _ensure_writable()
    if _hidden_account(account):
        raise ValueError(f"Message {message_id} not found.")
    setup = build_mailbox_setup_js(
        await _resolve_visible_account(account), _resolve_mailbox(mailbox)
    )
    script = f"""{setup}
const msg = mailbox.messages.byId({json.dumps(message_id)});
if ({json.dumps(read)} !== null) msg.readStatus = {json.dumps(read)};
JSON.stringify({{id: msg.id(), read: msg.readStatus()}});
"""
    return await execute_with_core_async(script)
```

## MailCore Date Helpers

```javascript
// Get today at midnight
MailCore.today()  // Date

// Get N days ago at midnight
MailCore.daysAgo(7)  // Date (for "last_7_days" filter)

// Format for JSON
MailCore.formatDate(date)  // ISO string or null
```

## CLI Commands

```bash
apple-mail-mcp              # Run MCP server (default)
apple-mail-mcp serve        # Run MCP server explicitly
apple-mail-mcp serve -r     # Run in read-only mode
apple-mail-mcp --watch      # Run with real-time index updates
apple-mail-mcp init         # Write a commented config.toml template
apple-mail-mcp index        # Build search index from disk
apple-mail-mcp sync         # Apply what changed since the last sync
apple-mail-mcp sync --full  # Same, listing every message folder
apple-mail-mcp status       # Show index statistics
apple-mail-mcp rebuild      # Force rebuild index
apple-mail-mcp search       # Search emails (JSON output)
apple-mail-mcp read         # Read a single email (JSON output)
apple-mail-mcp emails       # List emails (JSON output)
apple-mail-mcp accounts     # List accounts (JSON output)
apple-mail-mcp mailboxes    # List mailboxes (JSON output)
apple-mail-mcp extract      # Extract attachment (JSON output)
apple-mail-mcp mark         # Mark read/unread, flag/unflag (write)
apple-mail-mcp move         # Move / archive / trash (write)
apple-mail-mcp send         # Draft by default; --confirm sends (write)
apple-mail-mcp draft        # Save a draft; no send option (write)
apple-mail-mcp reply        # Native reply; --confirm sends (write)
apple-mail-mcp reply-draft  # Native reply draft; no send option (write)
apple-mail-mcp integrate claude  # Generate a Claude Code skill file
```

## Testing

- `just test [pytest args]` — unit suite (~3s, 500+ tests, all JXA
  mocked, real `~/Library/Mail` stubbed by `tests/conftest.py`).
  A test that needs the real directory lookup against a sandboxed
  `Path.home` opts in with `@pytest.mark.real_mail_dir`.
- `just smoke [step]` — runs each read tool through the CLI against the
  real Mail.app + index and checks JSON shape + timing. Steps:
  `status accounts mailboxes emails search read`. Targets the first
  account unless `SMOKE_ACCOUNT=` is set, so a stale
  `APPLE_MAIL_DEFAULT_ACCOUNT` in local config can't look like a bug.
- Tests that mock `execute_with_core_async` assert on the generated
  script text — that is the contract for JXA builders.

## Git Workflow & CI/CD

### Branching: Trunk-Based

- Commit directly to `main` for small changes (bug fixes, housekeeping, single-file edits)
- Use short-lived feature branches (`feat/write-ops`, `fix/search-filter`) for multi-commit work
- Merge back to `main` via fast-forward or squash merge
- No long-lived `dev` branch. Tags mark releases.

### CI Workflows (`.github/workflows/`)

| Workflow | Trigger | What it does |
|----------|---------|--------------|
| `lint.yml` | Push/PR to `main` | `lint` job: `ruff check` + `ruff format --check` on `src/ tests/`, `ty check src/`. `test` job: pytest on Linux × Python 3.11–3.14; one macOS 3.13 run on main. All install with `uv sync --locked`. Mirrored locally by `just check`. |
| `release.yml` | Tag push (`v*`) | `uv build` → PyPI publish → GitHub Release → MCP registry |
| `docs.yml` | Push to `main` touching `docs/**` | zensical build → GitHub Pages |

### Releasing

A single tag push triggers the full pipeline: **build → PyPI publish → GitHub Release**.

`just release` keeps all release version carriers in sync:

- `pyproject.toml` → `version`
- `server.json` → `version` and `packages[0].version`
- `plugin/.claude-plugin/plugin.json` → `version`
- `.claude-plugin/marketplace.json` → `plugins[0].version`
- `mcpb/manifest.json` → `version` (also names the `.mcpb` asset)

The marketplace's independent `metadata.version` stays unchanged.

```bash
# 1. Add a `## [X.Y.Z] - YYYY-MM-DD` section to CHANGELOG.md (rename [Unreleased])
# 2. From a clean, up-to-date main:
just release X.Y.Z          # bumps all five version files + uv.lock,
                            # runs `just check`, commits, tags — no push
just release X.Y.Z --push   # ...and pushes main + tag (irreversible: publishes)
```

`scripts/release.sh` refuses to run off `main`, with a dirty tree, out
of sync with `origin/main`, without a CHANGELOG section, or if the tag
exists. `tests/test_release_metadata.py` keeps the version carriers in
lockstep between releases.

**What happens automatically:**
1. `build` job — `uv build` creates sdist + wheel
2. `publish` job — uploads to PyPI via OIDC trusted publisher (no tokens)
3. `github-release` job — builds the `.mcpb` bundle (`mcpb/build.sh`) and creates a GitHub Release with auto-generated notes and the bundle attached

## Distribution Packaging

Three install surfaces, all serving the released PyPI package — nothing is vendored:

These launchers use the upstream release, not this fork's source or its
checkout-bound development command. Fork-only write tools and development
changes require the global development command described above. Installing
the plugin or bundle does not select or relink a development checkout.

| Surface | Files | Install command |
|---------|-------|-----------------|
| **Claude Code plugin** | `.claude-plugin/marketplace.json` (marketplace `imdinu`), `plugin/.claude-plugin/plugin.json`, `plugin/start.sh` | `claude plugin marketplace add imdinu/apple-mail-mcp` then `claude plugin install apple-mail@imdinu` |
| **Claude Desktop bundle** | `mcpb/manifest.json`, `mcpb/build.sh` (zips manifest + `plugin/start.sh` → `dist/apple-mail-mcp-<version>.mcpb`) | Download from GitHub Release, double-click |
| **PyPI** | `pyproject.toml` | `pipx install apple-mail-mcp` |

`plugin/start.sh` is the single canonical launcher (uvx → pipx → private-venv fallback, `serve --watch`); the `.mcpb` build copies it into the bundle. It prepends `~/.local/bin`, `/opt/homebrew/bin`, and `/usr/local/bin` to PATH because MCP hosts launch servers with a minimal environment.

Both PyPI and GitHub Releases stay in sync from a single `git push`.

**Trusted Publishers:** PyPI is configured to trust `release.yml` in the `pypi` GitHub environment — no API tokens needed. If this breaks, check:
- PyPI project settings → Trusted Publishers
- GitHub repo → Settings → Environments → `pypi`

### Pre-push Checklist

`just check` — or install the hooks once with `just hooks` and
`pre-push` runs it for you (`git push --no-verify` to bypass).

## Critical: JXA Performance

**ALWAYS use batch property fetching.** Never iterate messages individually:

```javascript
// WRONG - 87x slower
for (let msg of inbox.messages()) {
    results.push({ from: msg.sender() });  // IPC per message
}

// RIGHT - Use MailCore.batchFetch
const data = MailCore.batchFetch(msgs, ["sender", "subject"]);
for (let i = 0; i < data.sender.length; i++) {
    results.push({ from: data.sender[i] });
}
```

## Configuration

Values resolve in this precedence order (highest first):

1. CLI flag (e.g. `apple-mail-mcp serve -r`)
2. Environment variable (`APPLE_MAIL_*`)
3. `~/.apple-mail-mcp/config.toml` (TOML, schema v1 — generated by `apple-mail-mcp init`)
4. Built-in default

Every env var has a matching TOML key. The loader lives in `config.py`.
`CONFIG_SCHEMA` drives validation; the `apple-mail-mcp init` template is
the hand-maintained `CONFIG_TEMPLATE` string in the same file — when
adding a key, update BOTH (the round-trip test
`test_template_passes_loader_validation` catches drift). Malformed
TOML, unknown keys, type mismatches, and `config_version` mismatches
all raise `ConfigError` with file-path context — the server refuses to
start rather than silently using degraded config.

| Variable | TOML key | Default | Description |
|----------|----------|---------|-------------|
| `APPLE_MAIL_DEFAULT_ACCOUNT` | `[defaults] account` | First account | Default email account |
| `APPLE_MAIL_DEFAULT_MAILBOX` | `[defaults] mailbox` | `INBOX` | Default mailbox |
| `APPLE_MAIL_INDEX_PATH` | `[index] path` | `~/.apple-mail-mcp/index.db` | Index database location |
| `APPLE_MAIL_INDEX_MAX_EMAILS` | `[index] max_emails` | _unset_ | Optional per-mailbox ceiling (default: uncapped) |
| `APPLE_MAIL_INDEX_STALENESS_HOURS` | `[index] staleness_hours` | `24` | Hours before refresh |
| `APPLE_MAIL_INDEX_EXCLUDE_MAILBOXES` | `[index] exclude_mailboxes` | `["Drafts"]` | Mailboxes to skip during indexing |
| `APPLE_MAIL_INDEX_EXCLUDE_ACCOUNTS` | `[index] exclude_accounts` | _unset_ | Accounts (by display name, exact/case-sensitive) hidden from the whole server: never indexed, filtered from search, invisible to list/get tools (#90) |
| `APPLE_MAIL_READ_ONLY` | `[server] read_only` | `false` | Disable write operations (enforced via `_ensure_writable()` in `server.py`, #80) |
| `APPLE_MAIL_LOCK_RETRY_SECONDS` | `[server] lock_retry_seconds` | `180` | How often an index-passive server retries the index writer lock (min 1, #106) |

**Single index writer (#106, #130, #122)**: only one process may write
the index, and it holds the advisory flock (`IndexLock`,
`index/lock.py`, on `index.db.lock`) only while it is writing.
`_run_serve` try-acquires it and runs `_writer_duties()` (sync, then
watcher). The process calls `_stand_down()` — `index_writer = False`,
then release — when the sync was blocked (`last_sync_blocked`; it then
stops contending), when no watcher is running after the sync, or when
the watcher fails to start. Only a server with a live watcher keeps
the lock. Losers and no-index servers run index-passive
(`IndexManager.index_writer = False` gates all index writes) and retry
every `lock_retry_seconds` via `_index_writer_retry_loop`, which a
no-index server enters with `ready=manager.has_index`. The holder
writes its pid and start time into the lockfile; `IndexLock.holder()`
reads them for `status` and for CLI errors. CLI `sync`/`index`/`rebuild`
block up to 30s for the lock, then exit 1 naming the holder.

**Index freshness**: `sync_from_disk()` and every watcher batch that
changes rows stamp `sync_state.last_sync`
(`IndexManager.last_sync_time()`). `search()` calls
`_index_freshness_note()`: with the last sync over an hour old and no
lock holder, results come back as `{"result": [...], "note": ...}`.
`status` prints the stale warning only when no process holds the lock.
`index_writer` is deliberately orthogonal to `read_only`: the former is
cross-process index coordination, the latter gates JXA mail mutations.

**Empty list semantics**: `exclude_mailboxes = []` in TOML (or empty
string in env) explicitly means "no exclusions" — different from
omitting the key, which uses the `["Drafts"]` default.

## Benchmarks

Competitive benchmarks live in `benchmarks/` and compare against 6 other Apple Mail MCP servers.

```bash
# Install all competitors
bash benchmarks/setup.sh

# Run all benchmarks (outputs JSON to benchmarks/results/)
uv run --group bench python -m benchmarks.run

# Generate Plotly charts (PNG to repo root, HTML to results/)
uv run --group bench python -m benchmarks.charts

# Single competitor or scenario
uv run --group bench python -m benchmarks.run --competitor imdinu
uv run --group bench python -m benchmarks.run --scenario search_body
```

Key files:
- `benchmarks/harness.py` — MCP client + timing engine (JSON-RPC over stdio)
- `benchmarks/competitors.py` — Competitor configs (commands, tool name mappings)
- `benchmarks/run.py` — CLI runner (argparse, outputs JSON + stdout summary)
- `benchmarks/charts.py` — Plotly horizontal bar charts (PNG + HTML)
- `benchmarks/setup.sh` — Install all competitors to `~/.cache/apple-mail-mcp-bench/`
- `BENCHMARKS.md` — Results document with embedded chart PNGs

Chart PNGs are committed (they ARE the results). JSON and HTML in `benchmarks/results/` are gitignored.

## Known Limitations

1. **macOS Only** - Requires Apple Mail and `osascript`
2. **Mail Version** - Auto-detects highest `~/Library/Mail/V*/` directory (dynamic V10+ detection)
3. **Full Disk Access** - Required for disk-based indexing and sync

## Security

### Implemented Protections

| Threat | Mitigation | Location |
|--------|------------|----------|
| **SQL Injection** | Parameterized queries with `?` placeholders | search.py, sync.py |
| **JXA Injection** | `json.dumps()` serialization for all strings | sync.py |
| **FTS5 Query Injection** | Special character escaping via regex | search.py |
| **XSS via HTML Emails** | BeautifulSoup HTML parsing (not regex) | disk.py |
| **DoS via Large Files** | 25 MB file size limit (`MAX_EMLX_SIZE`) | disk.py |
| **DoS via Spam** | Max emails per mailbox limit (configurable) | manager.py |
| **Path Traversal** | Path validation in file watcher | watcher.py |
| **Data Exposure** | Database and attachment cache files created with 0o600 permissions | schema.py, server.py |
| **Unbounded Memory** | Pending changes limit in watcher | watcher.py |
| **Excluded-Account Exposure** | `APPLE_MAIL_INDEX_EXCLUDE_ACCOUNTS` boundary (#90). Every NEW tool/read path must gate: `_hidden_account()` at tool entry, `exclude_accounts` in SQL search, `_path_in_excluded_account()` before disk reads, `_resolve_visible_account()` before any JXA call that defaults to `Mail.accounts()[0]`. `AccountMap.ensure_loaded()` raises when the JXA lookup fails and exclusions are configured (names cannot be resolved, so nothing could be filtered); with none configured it degrades to UUID passthrough for the TTL (#121) | server.py, index/search.py, index/accounts.py |

## Agent skills

### Issue tracker

Issues live as local markdown under `.scratch/<feature-slug>/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-role vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `CONTEXT.md` + `docs/adr/` at the repo root. See `docs/agents/domain.md`.

### Compose contracts

Recipient strings accept bare addresses or `Name <address>`; quote names
containing commas. Responses retain bare `to`/`cc`/`bcc` and add structured
`recipients`. A saved `draft` reference contains account, mailbox and numeric
Mail ID; `draft_status=unconfirmed` means readback could not identify it,
not that saving failed. Sends return `draft=null`. Native reply tools scope
source lookup to account/mailbox and confirm threading only from the saved
`In-Reply-To` header. Draft-only tools carry non-destructive write hints;
send-capable tools retain destructive hints even on their default draft path.

A bare recipient address defaults to its best known display name
(`IndexManager.lookup_sender_names()`: most-used sender name in the index,
junk/deleted mail and excluded accounts never read); a caller-supplied name always wins.
`attachments` (absolute paths, ≤10 files, ≤25 MB, no hidden paths or
`~/Library` app data) are validated by `_validate_attachments()` before any script.
A hidden compose window drops attached files (Mail 16), so a message with
attachments is composed in a shown window, saved, and read back with
`MailCore.findSavedDraft(..., attachmentNames)`; only a saved copy that lists
every file is confirmed, and a send goes ahead only after that.

<!-- handoff:learnings:begin -->
## Session Learnings (auto-updated by handoff)

### Implicit Rules
- Python 3.11+, uv only, ruff 80 columns on src/ and tests/, ty gate; just check mirrors CI; pre-push hook runs it
- Live test: SMOKE_ACCOUNT="Brian Cresa Internal" just smoke. Config excludes accounts iCloud and Brian Gmail
- Use trash, never rm. Commit and push only when user asks. Commit style: gitmoji + conventional commits
- codedb hooks block grep/cat/sed in repo; prefix CODEDB_NO_HOOKS=1 or use codedb tools
- docs/plans/index.html is generated; never hand-edit
- Ask user before closing or commenting on upstream PRs
- User wants replies in very simple words (ELI5 output style)

### Key Decisions
- Decision: -1743 root cause taken from tccd log (responsible_path outside .app bundle, unable to compute designated requirement), not missing permission for background sessions — Reason: same refusal hit user's own Warp tab and background session
- Decision: CHANGELOG.md conflict resolved by keeping fork [Unreleased] above upstream 0.5.2 — Reason: fork-only features not released upstream
- Decision: CLAUDE.md conflict resolved by keeping fork CI row and agent sections, taking upstream #121 Excluded-Account row — Reason: each side changed different facts
- Decision: tests/test_mcp_registration.py conflict resolved by keeping both sides' tests — Reason: both sides added distinct coverage
- Decision: upstream test files reformatted to 80 columns — Reason: fork lints tests/, upstream lints src/ only; will recur on each merge
- Decision: index count drop 115,288 to 73,292 treated as not data loss — Reason: gap equals two excluded accounts (Brian Gmail, iCloud) purged per #90; 117,281 mails still on disk
- Decision: close #117/#118/#129 only after whole-PR net diff showed every added line present in v0.5.1; branches contrib/perf, contrib/ty-gate, contrib/read-annotations kept on fork — Reason: nothing lost
- Decision: did not quit Warp for user — Reason: closes user's tabs and running sessions

<!-- handoff:learnings:end -->

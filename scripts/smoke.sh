#!/usr/bin/env bash
# Smoke test against the REAL Mail.app + index on this machine.
#
# The unit suite mocks every JXA call and never touches ~/Library/Mail,
# so it cannot tell you that a change broke the live path. This runs
# each read tool once through the CLI (same code as the MCP tools),
# checks for valid JSON + a sane shape, and prints timings.
#
#   just smoke              # all read tools
#   just smoke search       # one step (accounts|mailboxes|emails|search|read|status)
#   SMOKE_QUERY=invoice just smoke
#
# Needs: Full Disk Access for the terminal, Mail.app configured, an
# index (`just index`). Exit 1 on the first failing step.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
only="${1:-}"
query="${SMOKE_QUERY:-the}"
fail=0
hinted=0

# -1743 = macOS refused the Apple event before Mail ever saw it. It is a
# permission problem, never a code bug. The usual cause is a terminal app
# that auto-updated while it stayed open: its running binary was moved
# aside, its signature can no longer be checked, so every script it
# spawns is refused until the app is restarted.
hint_1743() {
    if [[ "$hinted" == 0 && "$1" == *"(-1743)"* ]]; then
        hinted=1
        printf '%s\n' \
            '  hint: macOS blocked this terminal from controlling Mail (-1743).' \
            '        Quit and reopen the terminal app, rerun, click Allow if asked.' \
            '        Still blocked? System Settings > Privacy & Security >' \
            '        Automation > your terminal > turn on Mail.' >&2
    fi
}

run() {
    # run <name> <jq-assertion> <cmd...>
    local name="$1" assert="$2"; shift 2
    if [[ -n "$only" && "$only" != "$name" ]]; then return; fi
    local start end ms out
    start=$(python3 -c 'import time;print(int(time.time()*1000))')
    if ! out="$("$@" 2>&1)"; then
        printf '✗ %-10s command failed\n%s\n' "$name" "$out" >&2
        hint_1743 "$out"
        fail=1; return
    fi
    end=$(python3 -c 'import time;print(int(time.time()*1000))')
    ms=$((end - start))
    if ! jq -e "$assert" >/dev/null 2>&1 <<<"$out"; then
        printf '✗ %-10s %5dms  assertion failed: %s\n%s\n' \
            "$name" "$ms" "$assert" "$(head -c 400 <<<"$out")" >&2
        fail=1; return
    fi
    printf '✓ %-10s %5dms  %s\n' "$name" "$ms" "$(jq -c 'if type=="array" then length else (keys|join(",")) end' <<<"$out")"
}

cli() { uv run --frozen apple-mail-mcp "$@"; }

# `status` is human-formatted, not JSON: exit code + "Emails:" line only.
if [[ -z "$only" || "$only" == "status" ]]; then
    if out="$(cli status 2>&1)" && grep -q -i "email" <<<"$out"; then
        printf '✓ %-10s        %s\n' status "$(grep -i -m1 'email' <<<"$out" | tr -s ' ')"
    else
        printf '✗ %-10s no index? run `just index`\n%s\n' status "$out" >&2
        fail=1
    fi
fi

run accounts 'type=="array" and length>0 and .[0].name' cli accounts

# Target an explicit account so a stale APPLE_MAIL_DEFAULT_ACCOUNT in
# the local config can't masquerade as a code failure.
account="${SMOKE_ACCOUNT:-$(cli accounts | jq -r '.[0].name')}"
printf '  account: %s  (override: SMOKE_ACCOUNT=...)\n' "$account"

run mailboxes 'type=="array" and length>0 and .[0].name' \
    cli mailboxes --account "$account"
run emails   'type=="array" and length>0 and .[0].id' \
    cli emails --account "$account" --limit 3
# Since 0.5.2 a stale index with no running writer wraps the hits as
# {"result": [...], "note": "..."}; a fresh one returns the bare array.
run search   '(type=="array" and length>0) or (type=="object" and (has("hint") or (.result|type=="array" and length>0)))' \
    cli search "$query" --limit 3

# read: fetch an *indexed* message (first hit of `search`, which only
# returns index rows) so this measures the documented disk-first path.
# The newest message from `emails` is usually not in the index yet
# unless a `serve` has synced recently, and a miss there falls back to
# a JXA walk of the whole mailbox (~10s on a 5K-message INBOX) — a real
# behaviour, but a misleading number for a smoke timing.
if [[ -z "$only" || "$only" == "read" ]]; then
    hit="$(cli search "$query" --account "$account" --limit 1 \
        | jq -r '(if type=="object" then (.result // []) else . end)
            | if type=="array" and length>0 then "\(.[0].id) \(.[0].mailbox)" else empty end')"
    if [[ -n "$hit" ]]; then
        id="${hit%% *}"; mailbox="${hit#* }"
        run read 'has("subject") and has("content")' \
            cli read "$id" --account "$account" --mailbox "$mailbox"
    else
        printf '✗ %-10s no indexed message for %q in %s (run `just index`?)\n' \
            read "$query" "$account" >&2
        fail=1
    fi
fi

exit "$fail"

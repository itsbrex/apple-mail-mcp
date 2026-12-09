"""Bare recipient addresses default to their best known display name.

The name comes from the local index (the sender column), never from
mail in an excluded account, and never replaces a name the caller gave.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from apple_mail_mcp import server
from apple_mail_mcp.index.schema import (
    INSERT_EMAIL_SQL,
    create_connection,
    get_schema_sql,
)
from apple_mail_mcp.index.search import lookup_sender_names
from tests.test_write_send import JXA, _draft_result, _isolate  # noqa: F401

ROWS = [
    # (account, sender, date)
    ("work", "Brian Roach <broach@cresa.com>", "2026-01-01T00:00:00"),
    ("work", "Brian Roach <BRoach@Cresa.com>", "2026-02-01T00:00:00"),
    ("work", '"Roach, Brian" <broach@cresa.com>', "2026-03-01T00:00:00"),
    ("work", "broach@cresa.com", "2026-04-01T00:00:00"),
    ("work", "Old Name <tie@example.com>", "2025-01-01T00:00:00"),
    ("work", "New Name <tie@example.com>", "2026-01-01T00:00:00"),
    ("work", "Impostor <broach@cresa.com.evil.test>", "2026-05-01T00:00:00"),
    ("work", "broach@cresa.com <other@example.com>", "2026-05-01T00:00:00"),
    ("work", "a_b@example.com <a_b@example.com>", "2026-05-01T00:00:00"),
    ("work", "Wild Card <axb@example.com>", "2026-05-01T00:00:00"),
    ("work", "Wild Card <uxs@example.com>", "2026-05-02T00:00:00"),
    ("work", "Wild Card <uxs@example.com>", "2026-05-03T00:00:00"),
    ("work", "Under Score <u_s@example.com>", "2026-05-01T00:00:00"),
    ("hidden", "Secret Name <private@example.com>", "2026-05-01T00:00:00"),
    ("hidden", "Hidden Alias <broach@cresa.com>", "2026-06-01T00:00:00"),
    ("hidden", "Hidden Alias <broach@cresa.com>", "2026-06-02T00:00:00"),
    ("hidden", "Hidden Alias <broach@cresa.com>", "2026-06-03T00:00:00"),
]


@pytest.fixture
def conn():
    conn = create_connection(":memory:")
    conn.executescript(get_schema_sql())
    for i, (account, sender, date) in enumerate(ROWS, start=1):
        conn.execute(
            INSERT_EMAIL_SQL,
            (i, account, "INBOX", "Subject", sender, "Body", date, None, 0),
        )
    conn.commit()
    yield conn
    conn.close()


def test_most_used_name_wins_case_insensitively(conn):
    names = lookup_sender_names(
        conn, ["BROACH@cresa.com"], exclude_accounts=["hidden"]
    )
    assert names == {"broach@cresa.com": "Brian Roach"}


def test_most_recent_name_breaks_a_tie(conn):
    assert lookup_sender_names(conn, ["tie@example.com"]) == {
        "tie@example.com": "New Name"
    }


def test_unknown_or_nameless_addresses_are_left_out(conn):
    assert lookup_sender_names(conn, ["nobody@example.com", "", " "]) == {}
    # Only ever seen with the address as its own display name.
    assert lookup_sender_names(conn, ["a_b@example.com"]) == {}


def test_lookalike_addresses_do_not_lend_their_name(conn):
    # "_" is not a wildcard: the busier u?s@ sender is someone else.
    assert lookup_sender_names(conn, ["u_s@example.com"]) == {
        "u_s@example.com": "Under Score"
    }
    # A longer address containing this one is a different sender.
    names = lookup_sender_names(conn, ["broach@cresa.com"], ["hidden"])
    assert names == {"broach@cresa.com": "Brian Roach"}


@pytest.mark.parametrize(
    "mailbox", ["Junk", "Junk Email", "[Gmail]/Spam", "Deleted Items", "Trash"]
)
def test_junk_and_deleted_mail_gets_no_vote(conn, mailbox):
    for i in range(5):
        conn.execute(
            INSERT_EMAIL_SQL,
            (
                900 + i,
                "work",
                mailbox,
                "Subject",
                "Rude Name <broach@cresa.com>",
                "Body",
                "2026-07-01T00:00:00",
                None,
                0,
            ),
        )
    names = lookup_sender_names(conn, ["broach@cresa.com"], ["hidden"])
    assert names == {"broach@cresa.com": "Brian Roach"}
    # Mail that was only ever junk gives no name at all.
    conn.execute(
        INSERT_EMAIL_SQL,
        (
            999,
            "work",
            mailbox,
            "Subject",
            "Spam Name <only-junk@example.com>",
            "Body",
            "2026-07-01T00:00:00",
            None,
            0,
        ),
    )
    assert lookup_sender_names(conn, ["only-junk@example.com"]) == {}


def test_excluded_accounts_are_never_read(conn):
    visible = lookup_sender_names(
        conn,
        ["private@example.com", "broach@cresa.com"],
        exclude_accounts=["hidden"],
    )
    assert visible == {"broach@cresa.com": "Brian Roach"}
    # Without the exclusion the hidden account would have decided both.
    everything = lookup_sender_names(
        conn, ["private@example.com", "broach@cresa.com"]
    )
    assert everything == {
        "private@example.com": "Secret Name",
        "broach@cresa.com": "Hidden Alias",
    }


def _manager(names: dict[str, str], *, has_index: bool = True) -> MagicMock:
    manager = MagicMock()
    manager.has_index.return_value = has_index
    manager.lookup_sender_names.return_value = names
    return manager


@pytest.mark.parametrize("tool", ["send_email", "create_draft"])
@pytest.mark.asyncio
async def test_bare_recipients_get_names_and_typed_names_win(tool):
    manager = _manager(
        {"broach@cresa.com": "Brian Roach", "typed@example.com": "Index Name"}
    )
    with (
        patch(JXA, new_callable=AsyncMock) as jxa,
        patch.object(server, "_get_index_manager", return_value=manager),
    ):
        jxa.return_value = _draft_result()
        await getattr(server, tool)(
            ["BRoach@cresa.com", "Typed Name <typed@example.com>"],
            "Hi",
            "Body",
            cc=["unknown@example.com"],
        )
    script = jxa.call_args.args[0]
    assert (
        json.dumps(
            [
                {"name": "Brian Roach", "address": "BRoach@cresa.com"},
                {"name": "Typed Name", "address": "typed@example.com"},
            ]
        )
        in script
    )
    assert (
        json.dumps([{"name": "", "address": "unknown@example.com"}]) in script
    )
    # Only the bare addresses are looked up.
    assert manager.lookup_sender_names.call_args.args[0] == [
        "BRoach@cresa.com",
        "unknown@example.com",
    ]
    # The bare address list in the response is unchanged.
    assert json.dumps(["BRoach@cresa.com", "typed@example.com"]) in script


@pytest.mark.asyncio
async def test_excluded_account_uuids_reach_the_lookup(monkeypatch):
    monkeypatch.setenv("APPLE_MAIL_INDEX_EXCLUDE_ACCOUNTS", "PHI")
    manager = _manager({})
    with (
        patch(JXA, new_callable=AsyncMock) as jxa,
        patch.object(server, "_get_index_manager", return_value=manager),
        patch.object(
            server,
            "_excluded_account_uuids",
            new_callable=AsyncMock,
            return_value={"uuid-phi"},
        ),
        patch.object(
            server,
            "_resolve_visible_account",
            new_callable=AsyncMock,
            return_value="Work",
        ),
    ):
        jxa.return_value = _draft_result()
        await server.create_draft(["a@b.com"], "Hi", "Body")
    assert manager.lookup_sender_names.call_args.kwargs == {
        "exclude_accounts": ["uuid-phi"]
    }


@pytest.mark.asyncio
async def test_partly_resolved_exclusions_skip_the_lookup(monkeypatch):
    """A hidden account the map cannot name could not be filtered out."""
    monkeypatch.setenv("APPLE_MAIL_INDEX_EXCLUDE_ACCOUNTS", "PHI,Renamed")
    manager = _manager({"a@b.com": "Leaked Name"})
    with (
        patch(JXA, new_callable=AsyncMock) as jxa,
        patch.object(server, "_get_index_manager", return_value=manager),
        patch.object(
            server,
            "_excluded_account_uuids",
            new_callable=AsyncMock,
            return_value={"uuid-phi"},
        ),
        patch.object(
            server,
            "_resolve_visible_account",
            new_callable=AsyncMock,
            return_value="Work",
        ),
    ):
        jxa.return_value = _draft_result()
        await server.create_draft(["a@b.com"], "Hi", "Body")
    manager.lookup_sender_names.assert_not_called()


@pytest.mark.asyncio
async def test_unresolvable_exclusions_skip_the_lookup(monkeypatch):
    monkeypatch.setenv("APPLE_MAIL_INDEX_EXCLUDE_ACCOUNTS", "PHI")
    manager = _manager({"a@b.com": "Leaked Name"})
    with (
        patch(JXA, new_callable=AsyncMock) as jxa,
        patch.object(server, "_get_index_manager", return_value=manager),
        patch.object(
            server,
            "_excluded_account_uuids",
            new_callable=AsyncMock,
            side_effect=RuntimeError("account names unavailable"),
        ),
        patch.object(
            server,
            "_resolve_visible_account",
            new_callable=AsyncMock,
            return_value="Work",
        ),
    ):
        jxa.return_value = _draft_result()
        await server.create_draft(["a@b.com"], "Hi", "Body")
    manager.lookup_sender_names.assert_not_called()
    script = jxa.call_args.args[0]
    assert json.dumps([{"name": "", "address": "a@b.com"}]) in script


@pytest.mark.parametrize(
    "manager",
    [
        _manager({"a@b.com": "Name"}, has_index=False),
        MagicMock(
            has_index=MagicMock(return_value=True),
            lookup_sender_names=MagicMock(side_effect=OSError("locked")),
        ),
    ],
)
@pytest.mark.asyncio
async def test_no_index_or_failed_lookup_leaves_addresses_bare(manager):
    with (
        patch(JXA, new_callable=AsyncMock) as jxa,
        patch.object(server, "_get_index_manager", return_value=manager),
    ):
        jxa.return_value = _draft_result()
        await server.create_draft(["a@b.com"], "Hi", "Body")
    script = jxa.call_args.args[0]
    assert json.dumps([{"name": "", "address": "a@b.com"}]) in script


@pytest.mark.parametrize(
    "tool, args",
    [
        ("send_email", (["a@b.com"], "Hi", "Body")),
        ("create_draft", (["a@b.com"], "Hi", "Body")),
        ("reply_email", (42, "Reply")),
        ("reply_draft", (42, "Reply")),
    ],
)
@pytest.mark.asyncio
async def test_from_line_keeps_the_friendly_form(tool, args):
    """The sender is "Full Name <address>" whenever the account has a name."""
    with patch(JXA, new_callable=AsyncMock) as jxa:
        jxa.return_value = _draft_result()
        await getattr(server, tool)(*args)
    script = jxa.call_args.args[0]
    assert "const fullName = acct.fullName();" in script
    assert 'fullName ? fullName + " <" + addr + ">" : addr' in script

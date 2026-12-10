"""Outgoing attachments on the four compose tools.

All JXA is mocked; the generated script text is the contract. A message
with attachments is composed in a shown window and read back from the
saved copy, because a hidden compose window drops the files.
"""

from __future__ import annotations

import json
import os
from unittest.mock import AsyncMock, patch

import pytest

from apple_mail_mcp import server
from tests.test_write_send import JXA, _draft_result, _isolate  # noqa: F401

COMPOSE = ["send_email", "create_draft"]
REPLY = ["reply_email", "reply_draft"]


@pytest.fixture
def card(tmp_path):
    path = tmp_path / "Holiday Card.png"
    path.write_bytes(b"png-bytes")
    return path


async def _call(tool: str, attachments, **kwargs):
    if tool in COMPOSE:
        return await getattr(server, tool)(
            ["a@b.com"], "Hi", "Body", attachments=attachments, **kwargs
        )
    return await getattr(server, tool)(
        42, "Reply", attachments=attachments, **kwargs
    )


@pytest.mark.parametrize("tool", COMPOSE + REPLY)
@pytest.mark.asyncio
async def test_draft_attaches_in_a_shown_window_and_reads_back(tool, card):
    with patch(JXA, new_callable=AsyncMock) as jxa:
        jxa.return_value = _draft_result()
        await _call(tool, [str(card)])
    script = jxa.call_args.args[0]
    resolved = str(card.resolve())
    assert json.dumps([resolved]) in script
    assert "Mail.Attachment({fileName: Path(p)})" in script
    assert ".send(" not in script
    if tool in COMPOSE:
        assert "visible: true" in script
        assert "visible: false" not in script
    else:
        assert script.index("MailCore.setReplyBody") < script.index(
            "msg.visible = true;"
        )
    names = json.dumps(["Holiday Card.png"])
    order = [
        "MailCore.snapshotDrafts",
        "MailCore.assertSenderAccount",
        "msg.content.attachments.push",
        f"delay({server.ATTACHMENT_SETTLE_SECONDS});",
        "msg.save()",
        "MailCore.findSavedDraft(beforeDrafts, msg",
        names,
        "MailCore.closeSaved(msg)",
    ]
    positions = [script.index(step) for step in order]
    assert positions == sorted(positions)
    assert json.dumps([{"filename": "Holiday Card.png", "size": 9}]) in script
    assert "attachments_status: attachmentsStatus" in script


@pytest.mark.parametrize("tool", ["send_email", "reply_email"])
@pytest.mark.asyncio
async def test_send_goes_ahead_only_after_saved_copy_lists_files(tool, card):
    with patch(JXA, new_callable=AsyncMock) as jxa:
        jxa.return_value = _draft_result(status="sent")
        await _call(tool, [str(card)], confirm=True)
    script = jxa.call_args.args[0]
    order = [
        "MailCore.snapshotDrafts",
        "msg.content.attachments.push",
        "msg.save()",
        "MailCore.findSavedDraft(beforeDrafts, msg",
        'if (attachmentsStatus !== "confirmed")',
        "nothing was",
        "msg.send()",
    ]
    positions = [script.index(step) for step in order]
    assert positions == sorted(positions)


@pytest.mark.parametrize("tool", COMPOSE + REPLY)
@pytest.mark.asyncio
async def test_without_attachments_the_window_stays_hidden(tool):
    with patch(JXA, new_callable=AsyncMock) as jxa:
        jxa.return_value = _draft_result()
        await _call(tool, None)
    script = jxa.call_args.args[0]
    assert "Mail.Attachment" not in script
    assert "msg.visible = true" not in script
    assert "visible: true" not in script
    assert "closeSaved" not in script
    assert 'const attachmentsStatus = "not_applicable";' in script
    assert "attachments: []," in script


@pytest.mark.asyncio
async def test_hostile_filename_enters_script_only_as_json(tmp_path):
    name = 'x"); Mail.quit(); (".txt'
    path = tmp_path / name
    path.write_text("data")
    with patch(JXA, new_callable=AsyncMock) as jxa:
        jxa.return_value = _draft_result()
        await server.create_draft(
            ["a@b.com"], "Hi", "Body", attachments=[str(path)]
        )
    script = jxa.call_args.args[0]
    assert json.dumps([str(path.resolve())]) in script
    assert json.dumps([name]) in script
    assert name not in script


def _bad_paths(tmp_path):
    (tmp_path / "empty.txt").write_bytes(b"")
    (tmp_path / "ok.txt").write_text("ok")
    hidden = tmp_path / ".secrets"
    hidden.mkdir()
    (hidden / "key.pem").write_text("key")
    (tmp_path / ".env").write_text("TOKEN=1")
    (tmp_path / "link.pem").symlink_to(hidden / "key.pem")
    other = tmp_path / "other"
    other.mkdir()
    (other / "OK.txt").write_text("same name")
    return {
        "not a list": str(tmp_path / "ok.txt"),
        "not a string": [42],
        "blank": ["  "],
        "relative": ["ok.txt"],
        "missing": [str(tmp_path / "nope.txt")],
        "directory": [str(other)],
        "empty file": [str(tmp_path / "empty.txt")],
        "hidden folder": [str(hidden / "key.pem")],
        "hidden file": [str(tmp_path / ".env")],
        "symlink into hidden": [str(tmp_path / "link.pem")],
        "control character": [str(tmp_path / "ok.txt") + chr(10)],
        "duplicate name": [
            str(tmp_path / "ok.txt"),
            str(other / "OK.txt"),
        ],
    }


@pytest.mark.parametrize("tool", COMPOSE + REPLY)
@pytest.mark.asyncio
async def test_bad_attachments_fail_before_any_script(tool, tmp_path):
    with patch(JXA, new_callable=AsyncMock) as jxa:
        for label, value in _bad_paths(tmp_path).items():
            with pytest.raises(ValueError, match="attachments"):
                await _call(tool, value)
            assert not jxa.called, label


def test_library_app_data_is_refused_but_cloud_drives_are_not(
    tmp_path, monkeypatch
):
    home = tmp_path / "home"
    (home / "Library" / "Keychains").mkdir(parents=True)
    keychain = home / "Library" / "Keychains" / "login.keychain-db"
    keychain.write_text("secret")
    monkeypatch.setattr(server._Path, "home", classmethod(lambda cls: home))
    with pytest.raises(ValueError, match="hidden or system location"):
        server._validate_attachments([str(keychain)])

    icloud = home / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
    icloud.mkdir(parents=True)
    (icloud / "lease.pdf").write_bytes(b"pdf")
    (home / "iCloud").symlink_to(icloud)
    files = server._validate_attachments([str(home / "iCloud" / "lease.pdf")])
    assert files[0]["filename"] == "lease.pdf"
    onedrive = home / "Library" / "CloudStorage" / "OneDrive-Work"
    onedrive.mkdir(parents=True)
    (onedrive / "deck.pptx").write_bytes(b"pptx")
    assert server._validate_attachments([str(onedrive / "deck.pptx")])
    (icloud / ".hidden").write_text("x")
    with pytest.raises(ValueError, match="hidden or system location"):
        server._validate_attachments([str(icloud / ".hidden")])


@pytest.mark.parametrize(
    "spelling",
    ["library/Keychains/k.db", "LIBRARY/keychains/K.DB", "Library"],
)
def test_library_check_ignores_case(spelling):
    """The default macOS volume ignores case; resolve() keeps the typing."""
    home = server._Path("/Users/someone")
    assert server._attachment_off_limits(home / spelling, home)
    upper = server._Path("/USERS/SOMEONE") / spelling
    assert server._attachment_off_limits(upper, home)
    assert not server._attachment_off_limits(home / "Documents/a.pdf", home)
    assert server._attachment_off_limits(home / "Documents/.Env", home)


def test_limits_are_refused(tmp_path, monkeypatch):
    many = []
    for i in range(server.MAX_ATTACHMENTS + 1):
        path = tmp_path / f"f{i}.txt"
        path.write_text("x")
        many.append(str(path))
    with pytest.raises(ValueError, match="Too many attachments"):
        server._validate_attachments(many)

    monkeypatch.setattr(server, "MAX_ATTACHMENT_TOTAL_BYTES", 1)
    with pytest.raises(ValueError, match="limit is 1 bytes"):
        server._validate_attachments(many[:2])


def test_valid_attachments_are_resolved_and_deduplicated(tmp_path):
    real = tmp_path / "report.pdf"
    real.write_bytes(b"12345")
    link = tmp_path / "alias.pdf"
    link.symlink_to(real)
    assert server._validate_attachments(None) == []
    assert server._validate_attachments([]) == []
    files = server._validate_attachments([str(real), str(link), str(real)])
    assert files == [
        {"path": str(real.resolve()), "filename": "report.pdf", "size": 5}
    ]


def test_home_relative_path_is_expanded(tmp_path, monkeypatch):
    (tmp_path / "card.png").write_bytes(b"png")
    monkeypatch.setenv("HOME", str(tmp_path))
    files = server._validate_attachments(["~/card.png"])
    assert files[0]["path"] == os.path.realpath(tmp_path / "card.png")


@pytest.mark.parametrize(
    "command, tool, args",
    [
        ("draft", "create_draft", ["--to", "a@b.com", "-s", "Hi"]),
        ("send", "send_email", ["--to", "a@b.com", "-s", "Hi"]),
        ("reply-draft", "reply_draft", ["42"]),
        ("reply", "reply_email", ["42"]),
    ],
)
def test_cli_attach_is_repeatable(command, tool, args, capsys):
    from apple_mail_mcp.cli import app

    with patch(f"apple_mail_mcp.server.{tool}", new_callable=AsyncMock) as op:
        op.return_value = {"status": "draft"}
        with pytest.raises(SystemExit) as exit_result:
            app(
                [
                    command,
                    *args,
                    "-b",
                    "Body",
                    "--attach",
                    "/tmp/a.pdf",
                    "--attach",
                    "/tmp/b c.png",
                ],
                exit_on_error=False,
            )
        assert exit_result.value.code == 0
    assert op.call_args.kwargs["attachments"] == ["/tmp/a.pdf", "/tmp/b c.png"]
    capsys.readouterr()

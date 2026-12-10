"""Exercise compose helpers in JXA with fake Mail and Foundation objects.

No Apple Events or real mail access. macOS CI runs these with its built-in
JavaScript runtime; Linux still covers generated scripts in write tests.
"""

import json
import subprocess
import sys

import pytest

from apple_mail_mcp.jxa import MAIL_CORE_JS

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin", reason="Uses macOS's built-in JXA runtime"
)

FIXTURE = r"""
function recipients(values) {
    return {name: () => values.map(() => "Fixture"), address: () => values};
}
function message(id, body, headers) {
    return {
        id: () => id, subject: () => "Subject", content: () => body,
        sender: () => "Sender <sender@example.invalid>",
        source: () => headers,
        toRecipients: recipients(["to@example.invalid"]),
        ccRecipients: recipients([]), bccRecipients: recipients([]),
    };
}
const outgoing = message(0, "Body", "");
const saved = message(99, "\nBody \r\n",
    "In-Reply-To: <parent@invalid>\r\n\r\nBody");
let newIds = [99];
const snapshot = {
    account: "Work", ids: [1], mailbox: {
        name: () => "Drafts", messages: {
            whose: () => ({id: () => newIds}), byId: () => saved,
        },
    },
};
function check(value) { if (!value) throw new Error("Assertion failed"); }
"""


def run_js(test: str, setup: str = "") -> None:
    """Shadow application and bridge globals before loading the real core."""
    script = (
        "(function(Application, ObjC, $, Ref, delay) {\n"
        + MAIL_CORE_JS
        + FIXTURE
        + setup
        + test
        + "\nreturn JSON.stringify({ok:true});\n})("
        + "() => ({}), {}, {}, () => ({}), () => {});"
    )
    result = subprocess.run(
        ["osascript", "-l", "JavaScript"],
        input=script,
        text=True,
        capture_output=True,
        timeout=10,
        check=True,
    )
    assert json.loads(result.stdout) == {"ok": True}


@pytest.mark.parametrize(
    "setup, expected",
    [
        ("", {"account": "Work", "mailbox": "Drafts", "message_id": 99}),
        ("newIds = [1];", None),
        ("newIds = [];", None),
        ("newIds = [99, 100];", None),
        ("newIds = [0];", None),
        ('saved.content = () => "Other body";', None),
        ('saved.sender = () => "other@example.invalid";', None),
        ('saved.toRecipients = recipients(["other@invalid"]);', None),
        ('saved.content = () => {throw Error("gone");};', None),
        # Both recipient reads fail: two failures must not compare equal.
        (
            'const gone = {name: () => {throw Error("gone");},'
            " address: () => []};"
            "outgoing.toRecipients = gone; saved.toRecipients = gone;",
            None,
        ),
    ],
)
def test_saved_reference_requires_unique_matching_mailbox_message(
    setup, expected
):
    run_js(
        "const result = MailCore.findSavedDraft(snapshot, outgoing, null);"
        "check(JSON.stringify(result.reference) === JSON.stringify("
        + json.dumps(expected)
        + "));",
        setup,
    )


@pytest.mark.parametrize(
    "headers, expected",
    [
        ("In-Reply-To: <parent@invalid>\r\n\r\nBody", True),
        ("In-Reply-To:\r\n <parent@invalid>\r\n\r\nBody", True),
        ("In-Reply-To: <other@invalid>\r\n\r\nBody", False),
        ("Subject: Example\n\nIn-Reply-To: <parent@invalid>", False),
    ],
)
def test_threading_checks_only_saved_mime_headers(headers, expected):
    run_js(
        "const result = MailCore.findSavedDraft("
        'snapshot, outgoing, "parent@invalid");'
        f"check(result.threaded === {json.dumps(expected)});",
        f"saved.source = () => {json.dumps(headers)};",
    )


def test_missing_headers_keep_reference_without_claiming_threading():
    run_js(
        'saved.source = () => {throw Error("unavailable");};'
        "const result = MailCore.findSavedDraft("
        'snapshot, outgoing, "parent@invalid");'
        "check(result.reference.message_id === 99 && "
        'result.threaded === "unconfirmed");'
    )


ATTACHED = r"""
function attached(base, names) {
    base.mailAttachments = {name: () => names};
    return base;
}
const partial = attached(message(99, "\nBody \r\n", ""), []);
const whole = attached(message(100, "\nBody \r\n", ""), ["Card.png"]);
let reads = 0;
snapshot.mailbox.messages = {
    whose: () => ({id: () => listing(reads++)}),
    byId: id => (id === 100 ? whole : partial),
};
"""


def test_attachment_readback_waits_for_the_whole_copy():
    """Mail stores a copy without the files first, then replaces it."""
    run_js(
        "const result = MailCore.findSavedDraft("
        'snapshot, outgoing, null, ["Card.png"]);'
        "check(result.reference.message_id === 100);"
        "check(reads === 3);",
        ATTACHED
        + "const listing = n => n < 2 ? [99] : n === 2 ? [99, 100] : [100];",
    )


@pytest.mark.parametrize(
    "listing",
    ["() => [99]", "() => []"],
)
def test_attachment_readback_never_returns_a_copy_without_the_files(listing):
    run_js(
        "const result = MailCore.findSavedDraft("
        'snapshot, outgoing, null, ["Card.png"]);'
        "check(result.reference === null);"
        "check(reads === 75);",
        ATTACHED + f"const listing = {listing};",
    )


def test_attachment_readback_picks_the_whole_copy_beside_a_partial_one():
    """A partial copy that lingers must not hide the complete one."""
    run_js(
        "const result = MailCore.findSavedDraft("
        'snapshot, outgoing, null, ["Card.png"]);'
        "check(result.reference.message_id === 100);"
        "check(reads === 1);",
        ATTACHED + "const listing = () => [99, 100];",
    )


def test_attachment_readback_refuses_two_complete_copies():
    run_js(
        "const result = MailCore.findSavedDraft("
        'snapshot, outgoing, null, ["Card.png"]);'
        "check(result.reference === null);",
        ATTACHED
        + "const listing = () => [100, 101];"
        + "snapshot.mailbox.messages.byId = () => whole;",
    )


def test_attachment_readback_survives_a_copy_that_vanishes_mid_read():
    run_js(
        "const result = MailCore.findSavedDraft("
        'snapshot, outgoing, null, ["Card.png"]);'
        "check(result.reference.message_id === 100);",
        ATTACHED
        + "const listing = n => n < 2 ? [99] : [100];"
        + 'partial.content = () => {throw Error("gone");};',
    )


def test_saved_body_comparison_ignores_what_mail_adds_for_attachments():
    """U+FFFC per attachment, U+2028 on blank lines, no-break spaces."""
    run_js(
        "const mark = String.fromCharCode(0xFFFC);"
        "const sep = String.fromCharCode(0x2028);"
        "const nbsp = String.fromCharCode(0xA0);"
        'const unsaved = mark + "Hi there\\n\\nBye " + mark;'
        'const stored = "\\nHi" + nbsp + "there\\n" + sep + "\\nBye \\n";'
        "check(MailCore.normalizeBody(unsaved) === "
        "MailCore.normalizeBody(stored));"
        'check(MailCore.normalizeBody(stored) === "Hi there\\n\\nBye");'
    )


def test_body_comparison_treats_line_separators_as_line_breaks():
    """Mail turns a quoted U+2028/U+2029 into a newline when it sets a body."""
    run_js(
        "const sep = String.fromCharCode(0x2028);"
        "const para = String.fromCharCode(0x2029);"
        'const sent = "Jo" + sep + "Principal\\n> next." + sep + "\\n> a"'
        ' + para + "b";'
        'const applied = "Jo\\nPrincipal\\n> next.\\n\\n> a\\nb";'
        "check(MailCore.normalizeBody(sent) === "
        "MailCore.normalizeBody(applied));"
        'check(MailCore.normalizeBody("a\\nb") !== '
        'MailCore.normalizeBody("ab"));'
    )


def test_attachment_names_compare_across_unicode_forms():
    run_js(
        'const name = "caf" + String.fromCharCode(0xE9) + ".txt";'
        'const listed = [name.normalize("NFD")];'
        "const stored = {mailAttachments: {name: () => listed}};"
        "check(MailCore.hasAttachments(stored, [name]));"
        'check(!MailCore.hasAttachments(stored, [name, "other.txt"]));'
        "check(MailCore.hasAttachments({}, []));"
    )


BRIDGE = r"""
let sourceText, eventParams, values = [];
ObjC.import = () => {};
ObjC.unwrap = value => value;
$.NSAppleEventDescriptor = {
    currentProcessDescriptor: "local-target",
    appleEventWithEventClassEventIDTargetDescriptorReturnIDTransactionID:
        (eventClass, id, target) => {
            check(target === "local-target");
            eventParams = {};
            return {setParamDescriptorForKeyword: (value, key) => {
                eventParams[key] = value;
            }};
        },
    descriptorWithString: value => value,
    descriptorWithInt32: value => value,
    listDescriptor: {insertDescriptorAtIndex: (value, index) => {
        values[index - 1] = value;
    }},
};
let resultValue = () => ({stringValue: values[2]});
$.NSAppleScript = {alloc: {initWithSource: source => {
    sourceText = source;
    return {executeAppleEventError: () => resultValue()};
}}};
"""


def test_reply_body_travels_as_data_and_is_verified():
    run_js(
        r"""
const body = 'Unicode \u2713 " ); Mail.quit(); --';
outgoing.content = () => {throw Error("Uninitialized rich text read");};
MailCore.setReplyBody(outgoing, body, "Original");
check(sourceText.indexOf(body) === -1);
check(values[0] === 0 && values[1] === "Subject");
check(values[2] === body + "\n\nOriginal");
check(eventParams[0x736e616d] === "fillreply");
""",
        BRIDGE,
    )


@pytest.mark.parametrize(
    "result", ["null", '{stringValue: "Ignored body update"}']
)
def test_reply_body_failure_stops_before_save_or_send(result):
    run_js(
        f"resultValue = () => ({result});"
        "let failure, closedWith;"
        "outgoing.close = options => {closedWith = options.saving;};"
        'try {MailCore.setReplyBody(outgoing, "Body", "Original");}'
        "catch (error) {failure = String(error);}"
        'check(failure && failure.indexOf("nothing was sent") !== -1);'
        # An abandoned reply left open is autosaved to Drafts by Mail.
        'check(closedWith === "no");',
        BRIDGE,
    )


def test_reply_body_with_quoted_line_separator_is_accepted():
    """The original's U+2028 comes back from Mail as a newline."""
    run_js(
        "const sep = String.fromCharCode(0x2028);"
        "resultValue = () => ({stringValue:"
        ' values[2].split(sep).join("\\n")});'
        "let closed = false;"
        "outgoing.close = () => {closed = true;};"
        'MailCore.setReplyBody(outgoing, "Body", "> Jo" + sep + "Principal");'
        "check(!closed);",
        BRIDGE,
    )


def test_recipient_readers_differ_only_on_failure():
    """get_email tolerates an unresolvable recipient list; compose does not.

    ``getRecipients`` returns ``[]`` so one bad header cannot fail a
    read. ``readRecipientsStrict`` throws, so a reply's recipient cap
    and the saved-draft comparison never run on a partial list.
    """
    run_js(
        'const ok = recipients(["a@example.invalid"]);'
        'const gone = {name: () => {throw Error("gone");}, address: () => []};'
        "const want = JSON.stringify("
        '[{name: "Fixture", address: "a@example.invalid"}]);'
        "check(JSON.stringify(MailCore.getRecipients({r: ok}, 'r')) === want);"
        "check(JSON.stringify(MailCore.readRecipientsStrict({r: ok}, 'r'))"
        " === want);"
        "check(MailCore.getRecipients({r: gone}, 'r').length === 0);"
        "let threw = false;"
        "try { MailCore.readRecipientsStrict({r: gone}, 'r'); }"
        " catch (_) { threw = true; }"
        "check(threw);"
    )

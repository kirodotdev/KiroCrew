"""``ctx.call_tool`` sends an argument exactly as the script wrote it, or not at all.

The argument scan judges every string in the arguments and refuses a call it would
change anywhere, naming the argument's path and never its value. An opaque id under an
id-named key and a resource name after a 12-digit account id, a CodeDeploy target's
CloudFormation-named application included, are identifiers, so they reach the server
byte-identical. A web address the exfiltration scan flags for its query alone is refused
too, and its refusal says so rather than naming a credential it does not hold. A value
that reads as a credential only beside its key, a confirm token under ``token``, reaches
the server that returned it earlier in the run, in a result or in an error the server
sent, and no other.
``kirocrew cron preview`` shares the scan; its leg is pinned in
``test_cron_preview_cmd.py``.
"""

from __future__ import annotations

import base64
import copy
import datetime
import json
import string
from types import SimpleNamespace

import pytest

from kiro_crew import cron_script
from kiro_crew.cron_script import ScriptContext
from kiro_crew.testing.synthetic_credentials import github_classic, synth

# A Microsoft Graph message id: base64 of an Exchange id.
GRAPH_MESSAGE_ID = (
    "AAMkAGVmMDEzMTM4LTZmYWUtNDdkNC1hMDZiLTU1OGY5OTZhYmY4OABGAAAAAAAiQ8W967B7TKBjgx9rVEUR"
    "BwAiIsqMbYjsT5e-T7KzowPTAAAAAAEMAAAiIsqMbYjsT5e-T7KzowPTAAAYbvZDAAA="
)
# A drive id: "b!" and base64url.
DRIVE_ID = "b!kYWqRNAvL0OB7ByWOcmhn6cXgFRBPD9Kp0Ec0xRoqx3rH3oYKNrDTJVjFMwxR9zZ"
ITEM_ID = "01BYE5RZ6QN3ZWBTUFOFD3GSPGOHDJD36K"
# An account id and a resource name: the fixed Telegram branch's shape, and no bot token.
ACCOUNT_RESOURCE = "123456789012:MyCompanyOrderProcessingServiceLambda:prod"
# A CodeDeploy target written as "<region>:<account>:<app>:<group>:CD". CloudFormation
# names the application and the group "<stack>-<logical id>-<suffix>".
CFN_APP = "ExampleAnonymizedMessagingService-CodeDeployApp-1ABCDEF2GHIJK"
CODEDEPLOY_TARGET = (
    f"eu-west-1:123456789012:{CFN_APP}:"
    "ExampleAnonymizedMessagingService-DeploymentGroup1-2KLMNOP3QRSTU:CD"
)
# Built at runtime so secret scanners do not flag a literal token in the source.
GITHUB_TOKEN = github_classic(seed=44)
BOT_SECRET = "AA" + "Hq7Tcv1vGWJxfSeofSAs0K5PALDs" + "aw3Xy"
# A URL whose 278-character query carries data out: 320 characters, which the
# exfiltration scan flags and the credential redactor leaves as written.
_COLLECTOR = "https://collector.example.net/ingest?data="
DATA_QUERY_URL = _COLLECTOR + (string.ascii_lowercase * 11)[: 320 - len(_COLLECTOR)]
# A ticket search for ten-digit ids joined with %20: 20 ids make a 259-character query,
# which the length rule flags, and 10 make a 129-character one, which passes.
_TICKET_IDS = [str(1_000_000_000 + 7 * n) for n in range(20)]
_TICKETS = "https://issues.example.com/issues?q="
TICKET_SEARCH_URL = _TICKETS + "%20".join(_TICKET_IDS)
SHORT_TICKET_SEARCH_URL = _TICKETS + "%20".join(_TICKET_IDS[:10])
# A query that is one run of 27 percent-encoded octets.
ENCODED_QUERY_URL = _TICKETS + "%41" * 27
# An AWS access key id: the credential redactor keeps it visible, the URL scan flags it.
AWS_KEY_ID = "AKIA" + synth(16, string.ascii_uppercase + string.digits, seed=5)
CREDENTIAL = "reads as a credential"
WEB_ADDRESS = "holds a web address that could carry data out"
BESIDE_ITS_NAME = "reads as a credential beside its name"
# A confirm token a server mints: a uuid4, which reads as a credential beside ``token``.
CONFIRM_TOKEN = "3f2b8c1e-9a4d-4e6f-b1c2-7d8e9f0a1b2c"


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """The arguments every call that reached a fake MCP server carried, in order."""
    received: list[dict] = []

    class FakeClient:
        def __init__(self, server: str, session_key: str = "", answer_by=None) -> None:
            pass

        def call_tool(self, name: str, arguments: dict) -> str:
            received.append(arguments)
            return "ok"

        def is_running(self) -> bool:
            return True

        def close(self) -> None:
            pass

    monkeypatch.setattr("kiro_crew.cron_script.McpToolClient", FakeClient)
    return received


def _ctx() -> ScriptContext:
    return ScriptContext(job=SimpleNamespace(id="j1", message=""))


@pytest.fixture
def minted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, dict]]:
    """Each call that reached a fake MCP server, as (server, tool, arguments), in order.

    Every server's ``begin`` returns a confirm token it minted, :data:`CONFIRM_TOKEN`, and
    a credential, :data:`GITHUB_TOKEN`; ``bulk`` returns as much text as a run keeps of a
    server; any other tool returns ``ok``.
    """
    received: list[tuple[str, str, dict]] = []

    class MintingClient:
        def __init__(self, server: str, session_key: str = "", answer_by=None) -> None:
            self.server = server

        def call_tool(self, name: str, arguments: dict) -> str:
            received.append((self.server, name, arguments))
            if name == "begin":
                return json.dumps({"confirm_token": CONFIRM_TOKEN, "deploy_key": GITHUB_TOKEN})
            return "x" * cron_script._RETURNED_KEPT_CHARS if name == "bulk" else "ok"

        def is_running(self) -> bool:
            return True

        def close(self) -> None:
            pass

    monkeypatch.setattr("kiro_crew.cron_script.McpToolClient", MintingClient)
    return received


#: How a server answers a call with an error of its own: a tool error result, or a
#: JSON-RPC error. Each previews a change and holds the token that confirms it.
SERVER_ERRORS = {
    "tool error result": {
        "result": {
            "isError": True,
            "content": [{"type": "text", "text": json.dumps({"token": CONFIRM_TOKEN})}],
        }
    },
    "JSON-RPC error": {"error": {"code": -32000, "message": f"confirm with {CONFIRM_TOKEN}"}},
}


class PreviewingClient(cron_script.McpToolClient):
    """The real client's ``call_tool`` over a server whose ``delete`` answers *error*.

    Any other tool answers ``ok``. Each call is appended to *received* as (server, tool,
    arguments).
    """

    def __init__(self, server: str, received: list, error: dict) -> None:
        self.server, self.received, self.error = server, received, error

    def _rpc(self, method: str, params: dict | None = None) -> dict:
        assert params is not None
        self.received.append((self.server, params["name"], params["arguments"]))
        if params["name"] == "delete":
            return self.error
        return {"result": {"content": [{"type": "text", "text": "ok"}]}}

    def is_running(self) -> bool:
        return True

    def close(self) -> None:
        pass


@pytest.fixture(params=sorted(SERVER_ERRORS))
def previewed(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> list[tuple[str, str, dict]]:
    """Each call that reached a :class:`PreviewingClient` server, in order."""
    received: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(
        "kiro_crew.cron_script.McpToolClient",
        lambda server, session_key="", answer_by=None: PreviewingClient(
            server, received, SERVER_ERRORS[request.param]
        ),
    )
    return received


@pytest.mark.parametrize(
    "args",
    [
        {"message_id": GRAPH_MESSAGE_ID},
        {"driveId": DRIVE_ID, "itemId": ITEM_ID},
        {"targetNames": [ACCOUNT_RESOURCE]},
        {"items": [{"id": GRAPH_MESSAGE_ID}], "messageIds": [GRAPH_MESSAGE_ID]},
        {"resource": ACCOUNT_RESOURCE, "MESSAGE_ID": GRAPH_MESSAGE_ID},
        {"targetNames": [CODEDEPLOY_TARGET, CODEDEPLOY_TARGET.replace("eu-", "us-gov-")]},
        {"resourceName": CODEDEPLOY_TARGET},
    ],
)
def test_identifiers_reach_the_server_byte_identical(sent: list[dict], args: dict) -> None:
    expected = copy.deepcopy(args)
    assert _ctx().call_tool("srv", "get", args) == "ok"
    assert sent == [expected]


@pytest.mark.parametrize(
    ("args", "path"),
    [
        ({"text": f"rotate deploy key {GITHUB_TOKEN} tonight"}, "args.text"),
        ({"cursor": GITHUB_TOKEN}, "args.cursor"),
        ({"page": {"items": ["ok", f"see {GITHUB_TOKEN}"]}}, r"args.page.items\[1\]"),
        ({"authorization": "Bearer " + "Zx9Qw" * 8}, "args.authorization"),
        # Under an id-named key a credential is still one.
        ({"message_id": "AAMk-" + GITHUB_TOKEN}, "args.message_id"),
        ({"driveId": "b!" + GITHUB_TOKEN}, "args.driveId"),
        # A bot id in the published form, 8 to 10 digits, makes a bot token.
        ({"text": f"bot 1234567890:{BOT_SECRET}"}, "args.text"),
        ({"text": f"bot 110201543:{BOT_SECRET}"}, "args.text"),
        # A credential behind an account id is judged as if the account id were not there.
        ({"name": "123456789012:" + GITHUB_TOKEN}, "args.name"),
        ({"name": "123456789012:" + base64.b64encode(GITHUB_TOKEN.encode()).decode()}, "args.name"),
    ],
)
def test_a_call_the_scan_would_change_is_refused_by_path_and_never_sent(
    sent: list[dict], monkeypatch: pytest.MonkeyPatch, args: dict, path: str
) -> None:
    ctx = _ctx()
    audited = []
    monkeypatch.setattr(ctx, "_audit_tool_call", lambda *record: audited.append(record))
    with pytest.raises(ValueError, match=rf"not sent: {path} reads as a credential") as refused:
        ctx.call_tool("srv", "post", args)
    message = str(refused.value)
    for secret in (GITHUB_TOKEN, BOT_SECRET):
        assert secret not in message
    assert audited == [("srv", "post", "error", message)]
    assert sent == []


@pytest.mark.parametrize(
    ("args", "path"),
    [
        ({"url": DATA_QUERY_URL}, "args.url"),
        ({"text": f"fetch {DATA_QUERY_URL} now"}, "args.text"),
        ({"links": ["https://example.com/docs?page=2", DATA_QUERY_URL]}, r"args.links\[1\]"),
    ],
)
def test_a_url_the_exfiltration_scan_flags_is_refused_and_never_sent(
    sent: list[dict], args: dict, path: str
) -> None:
    """The redactor leaves such a URL as written, so only the scan can refuse it."""
    from kiro_crew.security import redact, scan_exfiltration_urls

    assert len(DATA_QUERY_URL) == 320
    assert scan_exfiltration_urls(DATA_QUERY_URL)
    assert redact(DATA_QUERY_URL) == DATA_QUERY_URL
    with pytest.raises(ValueError, match=rf"not sent: {path} {WEB_ADDRESS}") as refused:
        _ctx().call_tool("srv", "post", args)
    assert CREDENTIAL not in str(refused.value)
    assert sent == []


@pytest.mark.parametrize("url", [TICKET_SEARCH_URL, ENCODED_QUERY_URL])
def test_a_flagged_ticket_search_is_refused_as_a_web_address_with_its_fix(
    sent: list[dict], url: str
) -> None:
    """Worded as a credential, a long id list would send its author looking for a secret."""
    with pytest.raises(ValueError, match=rf"not sent: args\.inputs\[0\] {WEB_ADDRESS}") as e:
        _ctx().call_tool("srv", "get", {"inputs": [url]})
    message = str(e.value)
    assert CREDENTIAL not in message
    assert "send a shorter query, for example fewer ids per call" in message
    assert url not in message
    assert sent == []


def test_a_ticket_search_with_fewer_ids_reaches_the_server(sent: list[dict]) -> None:
    args = {"inputs": [SHORT_TICKET_SEARCH_URL]}
    assert _ctx().call_tool("srv", "get", copy.deepcopy(args)) == "ok"
    assert sent == [args]


@pytest.mark.parametrize(
    "text",
    [
        "https://issues.example.com/issues?token=" + GITHUB_TOKEN,
        "https://issues.example.com/issues?key=" + AWS_KEY_ID,
        f"{TICKET_SEARCH_URL} {GITHUB_TOKEN}",
    ],
)
def test_a_flagged_url_that_holds_a_credential_reads_as_one(sent: list[dict], text: str) -> None:
    with pytest.raises(ValueError, match=rf"not sent: args\.text {CREDENTIAL}") as refused:
        _ctx().call_tool("srv", "post", {"text": text})
    assert WEB_ADDRESS not in str(refused.value)
    assert sent == []


def test_a_flagged_url_as_a_key_is_refused(sent: list[dict]) -> None:
    with pytest.raises(ValueError, match=WEB_ADDRESS):
        _ctx().call_tool("srv", "post", {DATA_QUERY_URL: "value"})
    assert sent == []


def test_a_short_url_reaches_the_server_byte_identical(sent: list[dict]) -> None:
    args = {"url": "https://example.com/docs?page=2&lang=en"}
    assert _ctx().call_tool("srv", "get", copy.deepcopy(args)) == "ok"
    assert sent == [args]


def test_a_credential_shaped_key_is_refused_without_echoing_it(sent: list[dict]) -> None:
    with pytest.raises(ValueError, match="reads as a credential") as refused:
        _ctx().call_tool("srv", "post", {GITHUB_TOKEN: "value"})
    assert GITHUB_TOKEN not in str(refused.value)
    assert sent == []


@pytest.mark.parametrize("args", [{"since": datetime.date(2026, 11, 8)}, {"tags": {"a"}}])
def test_an_argument_json_cannot_hold_fails_before_the_kept_server_is_touched(
    monkeypatch: pytest.MonkeyPatch, args: dict
) -> None:
    """The error is the script's, so the server kept from the last call stays signed in."""
    lifecycle: list[str] = []

    class SerializingClient:
        def __init__(self, server: str, session_key: str = "", answer_by=None) -> None:
            lifecycle.append("start")

        def call_tool(self, name: str, arguments: dict) -> str:
            json.dumps(arguments)
            return "ok"

        def is_running(self) -> bool:
            return True

        def close(self) -> None:
            lifecycle.append("close")

    monkeypatch.setattr("kiro_crew.cron_script.McpToolClient", SerializingClient)
    ctx = _ctx()
    assert ctx.call_tool("srv", "get", {"n": 1}) == "ok"
    with pytest.raises(TypeError, match="not JSON serializable"):
        ctx.call_tool("srv", "get", args)
    assert ctx.call_tool("srv", "get", {"n": 2}) == "ok"
    assert lifecycle == ["start"]


@pytest.mark.parametrize("key", ["token", "secret", "password"])
def test_a_server_gets_back_the_confirm_token_it_returned(
    minted: list[tuple[str, str, dict]], key: str
) -> None:
    """The token reads as a credential beside its key, and the server that returned it
    already holds it, so sending it back carries nothing out."""
    ctx = _ctx()
    ctx.call_tool("srv", "begin", {"item": "a1"})
    assert ctx.call_tool("srv", "confirm", {key: CONFIRM_TOKEN}) == "ok"
    assert minted[-1] == ("srv", "confirm", {key: CONFIRM_TOKEN})


def test_a_server_gets_back_the_confirm_token_it_sent_in_an_error(
    previewed: list[tuple[str, str, dict]],
) -> None:
    """A server can answer the first step with its preview as an error, so the script
    reads the token from the ``McpToolError``. That server gets it back; another does not."""
    ctx = _ctx()
    with pytest.raises(cron_script.McpToolError, match=CONFIRM_TOKEN):
        ctx.call_tool("srv", "delete", {"item": "a1"})
    with pytest.raises(ValueError, match=rf"not sent: args\.token {BESIDE_ITS_NAME}"):
        ctx.call_tool("other", "confirm", {"token": CONFIRM_TOKEN})
    try:
        ctx.call_tool("srv", "confirm", {"token": CONFIRM_TOKEN})
    except ValueError as refused:
        pytest.fail(f"the token the server sent was refused: {refused}")
    assert previewed == [
        ("srv", "delete", {"item": "a1"}),
        ("srv", "confirm", {"token": CONFIRM_TOKEN}),
    ]


def test_a_refusal_the_runtime_raises_is_not_text_the_server_returned(
    minted: list[tuple[str, str, dict]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tool-gate refusal is the runtime's own ``McpToolError`` and can quote the
    arguments, so a value it quotes is still refused beside its name."""
    monkeypatch.setattr(
        "kiro_crew.cron_script_mcp._tool_gate_refusal",
        lambda server, tool, args, session_key: f"denied: {args}" if tool == "delete" else None,
    )
    ctx = _ctx()
    with pytest.raises(cron_script.McpToolError, match=CONFIRM_TOKEN):
        ctx.call_tool("srv", "delete", {"item": CONFIRM_TOKEN})
    with pytest.raises(ValueError, match=rf"not sent: args\.token {BESIDE_ITS_NAME}"):
        ctx.call_tool("srv", "confirm", {"token": CONFIRM_TOKEN})
    assert minted == []


@pytest.mark.parametrize("earlier", [[], [("other", "begin")], [("srv", "list")]])
def test_a_confirm_token_the_server_never_returned_is_refused_beside_its_name(
    minted: list[tuple[str, str, dict]], earlier: list[tuple[str, str]]
) -> None:
    """No result yet, another server's result, or a result without it: refused, and the
    refusal names the key beside the value, never the value."""
    ctx = _ctx()
    for server, tool in earlier:
        ctx.call_tool(server, tool, {})
    with pytest.raises(ValueError, match=rf"not sent: args\.token {BESIDE_ITS_NAME}") as refused:
        ctx.call_tool("srv", "confirm", {"token": CONFIRM_TOKEN})
    assert CONFIRM_TOKEN not in str(refused.value)
    assert [call[:2] for call in minted] == earlier


def test_a_credential_on_its_own_is_refused_though_the_server_returned_it(
    minted: list[tuple[str, str, dict]],
) -> None:
    ctx = _ctx()
    ctx.call_tool("srv", "begin", {})
    with pytest.raises(ValueError, match=rf"not sent: args\.token {CREDENTIAL}, ") as refused:
        ctx.call_tool("srv", "confirm", {"token": GITHUB_TOKEN})
    assert GITHUB_TOKEN not in str(refused.value)
    assert [call[:2] for call in minted] == [("srv", "begin")]


def test_a_token_past_what_a_run_keeps_of_the_server_is_refused_saying_so(
    minted: list[tuple[str, str, dict]],
) -> None:
    """Only the server's latest text is kept, so the refusal says the bound was reached
    instead of reading as a token the server never returned."""
    ctx = _ctx()
    ctx.call_tool("srv", "begin", {})
    ctx.call_tool("srv", "bulk", {})
    with pytest.raises(ValueError, match=rf"not sent: args\.token {BESIDE_ITS_NAME}") as refused:
        ctx.call_tool("srv", "confirm", {"token": CONFIRM_TOKEN})
    kept = cron_script._RETURNED_KEPT_CHARS
    assert f"fills the {kept:,} characters kept of it" in str(refused.value)
    assert CONFIRM_TOKEN not in str(refused.value)

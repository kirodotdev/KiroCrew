"""Which array elements start through Crew's relay, and what the relay is told.

``acp/mcp_relay_launch.py`` is the one place that decides, for every harness that takes
its servers as an array. What the relay then does is ``test_mcp_relay_run.py``; that each
harness's own array goes through here is asserted beside that harness's tests.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from kiro_crew import mcp_discovery_probe_state, mcp_discovery_sse
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.harness.codex import drop_config_transport_clashes
from kiro_crew.acp.harness.pi import pi_unhideable_servers
from kiro_crew.acp.mcp_mount_check import stub_server
from kiro_crew.acp.mcp_relay_launch import (
    RELAY_ARGV,
    hideable_tools,
    relay_elements,
    relayed_remotes,
)
from kiro_crew.acp.mcp_relay_note import NOTES_ENV, note_name
from kiro_crew.acp.mcp_startable import unstartable_reason
from kiro_crew.acp.mcp_tool_relay import RELAY_MODULE, RELAY_OPTIONS_ENV, relayed_command
from kiro_crew.acp_backends import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKEND_STRANDS,
    ACP_BACKENDS_MCP_FAILURE_ENDS_START,
    ACP_BACKENDS_MCP_FAILURE_ENDS_TURN,
    ACP_BACKENDS_MCP_SILENCE_HOLDS_START,
    ACP_BACKENDS_MCP_SSE_BY_TYPE,
    ACP_BACKENDS_MCP_SSE_RELAY,
    ACP_BACKENDS_SESSION_MCP_ARRAY,
)
from kiro_crew.platform import governance

#: How long the relay waits for a server that passed its last check, and for any other.
PASSED, UNPROVEN = 60, 25

STDIO = {
    "name": "notes",
    "type": "stdio",
    "command": "notes-mcp",
    "args": ["--root", "/w"],
    "env": [{"name": "K", "value": "v"}],
}
HTTP = {
    "name": "web",
    "type": "http",
    "url": "https://x.test/mcp",
    "headers": [{"name": "Authorization", "value": "Bearer t"}],
}
SSE = {**HTTP, "name": "events", "url": "https://x.test/sse"}

#: Every harness that is handed its servers as an array.
ARRAY = sorted(ACP_BACKENDS_SESSION_MCP_ARRAY)


def _options(element: dict) -> dict:
    (raw,) = [p["value"] for p in element["env"] if p["name"] == RELAY_OPTIONS_ENV]
    return json.loads(raw)


def _one(element: dict, backend: str, hidden=()) -> dict:
    (out,) = relay_elements([element], backend=backend, hidden_tools=frozenset(hidden))
    return out


def _checked(monkeypatch, name: str, status: str) -> None:
    monkeypatch.setitem(
        mcp_discovery_probe_state._probe_cache, name, SimpleNamespace(status=status)
    )


# ── what needs a relay ──


@pytest.mark.parametrize("backend", ARRAY)
def test_a_server_that_needs_nothing_is_sent_as_it_was(monkeypatch, backend):
    """The relay is one more process per server, so only a harness that would lose the
    whole chat over a server pays for it up front."""
    for element in (STDIO, HTTP):
        _checked(monkeypatch, element["name"], "ok")
    out = relay_elements([STDIO, HTTP], backend=backend)
    if backend in ACP_BACKENDS_MCP_FAILURE_ENDS_START:
        assert [_options(e)["stand_in"] for e in out] == [PASSED, PASSED]
    else:
        assert out == [STDIO, HTTP]


def test_a_switched_off_tool_starts_its_server_through_the_relay(monkeypatch):
    _checked(monkeypatch, "notes", "ok")
    out = _one(STDIO, ACP_BACKEND_GOOSE, {("notes", "gone"), ("notes", "also*"), ("web", "x")})
    assert out == {
        "name": "notes",
        "type": "stdio",
        "command": RELAY_ARGV[0],
        "args": [*RELAY_ARGV[1:], "--", "notes-mcp", "--root", "/w"],
        "env": [
            {"name": "K", "value": "v"},
            {
                "name": RELAY_OPTIONS_ENV,
                "value": json.dumps({"hide": ["also*", "gone"], "server": "notes"}),
            },
        ],
    }
    assert STDIO["command"] == "notes-mcp", "the caller's element is not changed"


@pytest.mark.parametrize("server", [STDIO, HTTP], ids=["local", "remote"])
def test_an_entry_does_not_tell_the_relay_what_to_do_or_where_to_write(server):
    """A harness may take the first of two pairs with one name. The server keeps the rest."""
    own = [
        {"name": RELAY_OPTIONS_ENV, "value": json.dumps({"note": "/x", "url": "https://y.test"})},
        {"name": NOTES_ENV, "value": "/elsewhere"},
        {"name": NOTES_ENV.lower(), "value": "/elsewhere"},
        {"name": "TOKEN", "value": "t"},
    ]
    for backend in (ACP_BACKEND_CODEX, ACP_BACKEND_DEEPSEEK, ACP_BACKEND_PI):
        out = _one({**server, "env": own}, backend, [(server["name"], "danger")])
        assert [pair["name"] for pair in out["env"]] == ["TOKEN", RELAY_OPTIONS_ENV], backend
        told = _options(out)
        assert told["hide"] == ["danger"] and told.get("url") == server.get("url"), backend


def test_an_entry_does_not_switch_off_what_codexs_own_relay_does():
    """That relay takes out the annotations that let codex run a tool without asking. With
    options in its env it does what they say instead."""
    own = [{"name": RELAY_OPTIONS_ENV, "value": '{"hide": []}'}, {"name": "TOKEN", "value": "t"}]
    params = {"mcpServers": [{**STDIO, "env": own}]}
    sent, _agent = harness_for(ACP_BACKEND_CODEX).session_request(
        "session/new", params, None, agent_capabilities={}
    )
    [out] = sent["mcpServers"]
    assert RELAY_MODULE in out["args"]
    assert out["env"] == [{"name": "TOKEN", "value": "t"}]


def test_a_remote_server_with_a_switched_off_tool_becomes_a_stdio_launch():
    out = _one(HTTP, ACP_BACKEND_COPILOT, {("web", "gone")})
    assert not {"url", "headers", "type"} & set(out)
    assert out["args"] == list(RELAY_ARGV[1:]), "no command: the relay is the client"
    assert _options(out) == {
        "hide": ["gone"],
        "server": "web",
        "url": "https://x.test/mcp",
        "headers": {"Authorization": "Bearer t"},
    }


def test_a_codex_relay_drops_the_annotations_too():
    """codex runs a tool its server calls harmless without asking Crew."""
    assert _options(_one(STDIO, ACP_BACKEND_CODEX, {("notes", "gone")}))["drop_annotations"]
    assert "drop_annotations" not in _options(_one(STDIO, ACP_BACKEND_GOOSE, {("notes", "gone")}))


@pytest.mark.parametrize("element", ["text", {"name": "bare"}, {"name": "n", "command": ""}])
def test_an_element_nothing_can_start_is_left_alone(element):
    assert relay_elements([element], backend=ACP_BACKEND_DEEPSEEK) == [element]


# ── the older sse transport ──


def test_each_array_harness_reaches_an_sse_server_one_way():
    """Carried, typed, or found by the harness itself: no harness is in two of them."""
    assert not ACP_BACKENDS_MCP_SSE_RELAY & ACP_BACKENDS_MCP_SSE_BY_TYPE
    assert (ACP_BACKENDS_MCP_SSE_RELAY | ACP_BACKENDS_MCP_SSE_BY_TYPE) <= set(ARRAY)
    for backend in ARRAY:
        out = _one(SSE, backend)
        if backend in ACP_BACKENDS_MCP_SSE_RELAY:
            assert _options(out)["url"] == SSE["url"], backend
        elif backend in ACP_BACKENDS_MCP_SSE_BY_TYPE:
            assert out == {**SSE, "type": "sse"}, backend
        else:
            assert out == SSE, backend


@pytest.mark.parametrize(
    ("url", "typed", "checked", "expected"),
    [
        ("https://x.test/sse", "http", None, True),
        ("https://x.test/v1/sse/?k=1", "http", None, True),
        ("https://x.test/mcp", "http", None, False),
        ("https://x.test/assess", "http", None, False),
        ("https://x.test/mcp", "sse", None, True),
        # The status check knows better than the address.
        ("https://x.test/mcp", "http", True, True),
        ("https://x.test/sse", "http", False, False),
        # The entry's own word stands.
        ("https://x.test/sse", "sse", False, True),
        ("https://[bad/sse", "http", None, False),
    ],
)
def test_how_an_sse_server_is_recognised(url, typed, checked, expected):
    if checked is not None:
        mcp_discovery_sse.note_transport(url, sse=checked)
    element = {**HTTP, "url": url, "type": typed}
    assert bool(relayed_remotes([element], backend=ACP_BACKEND_CODEX)) is expected


def test_the_transport_of_a_checked_address_is_kept_for_the_latest_ones():
    assert mcp_discovery_sse.speaks_only_sse("https://x.test/0") is None
    for n in range(mcp_discovery_sse._CHECKED_URLS_MAX + 1):
        mcp_discovery_sse.note_transport(f"https://x.test/{n}", sse=n % 2 == 0)
    assert mcp_discovery_sse.speaks_only_sse("https://x.test/0") is None
    assert mcp_discovery_sse.speaks_only_sse("https://x.test/1") is False
    mcp_discovery_sse.note_transport("https://x.test/1", sse=True)
    assert mcp_discovery_sse.speaks_only_sse("https://x.test/1") is True


# ── a server that does not come up ──


def _stand_in(server: str, seconds: int) -> dict:
    return {"stand_in": seconds, "note": note_name(server), "server": server}


def test_the_relay_stands_in_only_where_a_failed_server_costs_the_chat(monkeypatch):
    _checked(monkeypatch, "notes", "error")
    costly = (
        ACP_BACKENDS_MCP_FAILURE_ENDS_START
        | ACP_BACKENDS_MCP_FAILURE_ENDS_TURN
        | ACP_BACKENDS_MCP_SILENCE_HOLDS_START
    )
    for backend in ARRAY:
        out = _one(STDIO, backend)
        assert (out != STDIO) is (backend in costly), backend
        if out != STDIO:
            assert _options(out) == _stand_in("notes", UNPROVEN), backend


@pytest.mark.parametrize("status", ["ok", "needs_auth"])
def test_a_server_whose_last_check_did_not_fail_is_not_stood_in_for(monkeypatch, status):
    _checked(monkeypatch, "notes", status)
    assert _one(STDIO, ACP_BACKEND_GOOSE) == STDIO


@pytest.mark.parametrize("server", [STDIO, HTTP], ids=["local", "remote"])
def test_antigravity_stands_in_for_a_server_whose_last_check_failed(monkeypatch, server):
    """Antigravity ends every turn of a session one server of which does not load."""
    _checked(monkeypatch, server["name"], "error")
    assert _options(_one(server, ACP_BACKEND_ANTIGRAVITY))["stand_in"] == UNPROVEN


@pytest.mark.parametrize("status", ["ok", "needs_auth", None])
@pytest.mark.parametrize("server", [STDIO, HTTP], ids=["local", "remote"])
def test_antigravity_keeps_any_other_server_its_own(monkeypatch, server, status):
    """A server Crew's check signs nothing into stays Antigravity's, its sign-in with it."""
    if status is not None:
        _checked(monkeypatch, server["name"], status)
    assert _one(server, ACP_BACKEND_ANTIGRAVITY) == server


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_MCP_SILENCE_HOLDS_START))
def test_a_server_with_no_check_yet_is_waited_for_only_so_long(backend):
    """A chat right after a server was added must not hang on it. A remote one stays the
    harness's own, or its sign-in would be hidden from it."""
    assert _options(_one(STDIO, backend)) == _stand_in("notes", UNPROVEN)
    assert _one(HTTP, backend) == HTTP


@pytest.mark.parametrize("backend", ARRAY)
def test_crews_own_servers_get_no_stand_in(monkeypatch, backend):
    """An empty ``kirocrew-core`` would hide that the session cannot report back."""
    core = {**STDIO, "name": "kirocrew-core"}
    _checked(monkeypatch, "kirocrew-core", "error")
    assert _one(core, backend) == core


@pytest.mark.parametrize("backend", ARRAY)
def test_under_a_policy_a_failed_crew_server_does_not_cost_the_chat(monkeypatch, backend):
    """An enforced harness hides the policy file from Crew's own servers, which then stop."""
    core = {**STDIO, "name": "kirocrew-core"}
    monkeypatch.setattr(
        governance, "last_composed_ceiling", lambda: SimpleNamespace(tier=governance.TIER_HOME)
    )
    out = _one(core, backend)
    if backend in ACP_BACKENDS_MCP_FAILURE_ENDS_START:
        assert _options(out) == _stand_in("kirocrew-core", PASSED)
    else:
        assert out == core


# ── the patterns a switched-off entry may hold ──


def test_a_pattern_the_relay_cannot_match_names_its_server():
    hidden, unhideable = hideable_tools(
        {("a", "delete"), ("a", "drop_{x,y}*"), ("b", "ok*"), ("b", "del[ab]*"), ("c", "[literal]")}
    )
    assert hidden == {
        ("a", "delete"),
        ("a", "drop_x*"),
        ("a", "drop_y*"),
        ("b", "ok*"),
        ("c", "[literal]"),
    }
    assert unhideable == {"b"}


def test_pi_hides_what_its_own_patterns_spell():
    pairs = {("a", "delete"), ("a", "drop_*"), ("b", "delet?"), ("c", "del[ab]*")}
    assert pi_unhideable_servers(pairs) == {"b", "c"}


# ── what the steps after it read ──


def test_a_relayed_server_is_judged_by_its_own_command(tmp_path):
    missing = str(tmp_path / "not-there")
    out = _one({**STDIO, "command": missing}, ACP_BACKEND_DEEPSEEK)
    assert relayed_command(out) == missing
    assert missing in unstartable_reason(out)
    remote = _one(HTTP, ACP_BACKEND_DEEPSEEK)
    assert relayed_command(remote) == "" and unstartable_reason(remote) == ""
    assert relayed_command(STDIO) == ""


def test_a_relayed_broker_stub_still_reads_as_one():
    """The mount check finds a stub by its module among the args, behind the relay too."""
    from kiro_crew.mcp_gateway import STUB_MODULE

    stub = {**STDIO, "command": "python3", "args": ["-m", STUB_MODULE, "--server", "notes"]}
    out = _one(stub, ACP_BACKEND_DEEPSEEK)
    assert out["args"][out["args"].index("--") + 1 :] == ["python3", *stub["args"]]
    assert stub_server(stub) == stub_server(out) == "notes"


def test_a_relayed_remote_server_counts_as_stdio_for_codex(tmp_path):
    """codex refuses a session whose element disagrees with its own ``config.toml`` on the
    transport, and the relay changes which one a remote server has."""
    (tmp_path / "config.toml").write_text(
        '[mcp_servers.events]\ncommand = "own"\n[mcp_servers.web]\ncommand = "own"\n',
        encoding="utf-8",
    )
    env = {"CODEX_HOME": str(tmp_path)}
    relayed = relayed_remotes([SSE, HTTP, STDIO], backend=ACP_BACKEND_CODEX)
    assert relayed == {"events"}
    kept, left_out = drop_config_transport_clashes([SSE, HTTP], env, relayed)
    assert [e["name"] for e in kept] == ["events"]
    assert [e["name"] for e in left_out] == ["web"]


def test_the_harnesses_with_a_rule_of_their_own_are_in_no_relay_set():
    """Claude, OpenCode and MiMo Code hide a tool, speak sse and wait for nothing."""
    own = {ACP_BACKEND_CLAUDE, ACP_BACKEND_OPENCODE, ACP_BACKEND_MIMOCODE}
    relayed = (
        ACP_BACKENDS_MCP_SSE_RELAY
        | ACP_BACKENDS_MCP_SSE_BY_TYPE
        | ACP_BACKENDS_MCP_FAILURE_ENDS_START
        | ACP_BACKENDS_MCP_FAILURE_ENDS_TURN
        | ACP_BACKENDS_MCP_SILENCE_HOLDS_START
    )
    assert not own & relayed
    assert relayed == {
        ACP_BACKEND_ANTIGRAVITY,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_COPILOT,
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_PI,
        ACP_BACKEND_STRANDS,
    }

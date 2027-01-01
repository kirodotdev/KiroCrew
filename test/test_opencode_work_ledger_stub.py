"""Single-binary harnesses admit the gateway's work-ledger broker stub, and only that stub.

The work ledger is one of Crew's identity-bound servers, so the projection opencode,
goose, copilot, deepseek and strands share withholds it. The gateway's broker stub for
it is the one form that works on this transport: the rewriter authored its launch and
the stub token names this session.
These tests pin both sides. The exact stub shape bound to this session's token is
mounted; every look-alike, an unbound or foreign stub, and every other
identity-bound server stays withheld.

Each withheld case also projects the genuine stub, so a projection that admits
nothing fails these tests as surely as one that admits too much.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew import mcp_work
from kiro_crew.acp import session_mcp
from kiro_crew.mcp_gateway import STUB_MODULE
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.mcp_gateway.hashing import STUB_FLAGS_FLAG, encode_target_args
from kiro_crew.mcp_gateway.session_servers import attach_stub_session_token
from kiro_crew.providers.mirrors.copilot import copilot_projection
from kiro_crew.providers.mirrors.deepseek import deepseek_projection
from kiro_crew.providers.mirrors.goose import goose_projection
from kiro_crew.providers.mirrors.identity import identity_bound_crew_servers
from kiro_crew.providers.mirrors.opencode import opencode_projection, opencode_tool_id
from kiro_crew.providers.mirrors.strands import strands_projection

_TOKEN = "session-token-a"
_WORK = mcp_work.SERVER_NAME


@pytest.fixture
def agents_dir(tmp_path, monkeypatch):
    """Point the agent-spec resolver at a temp agents directory; these tests supply the spec."""
    d = tmp_path / "agents"
    d.mkdir()
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", d)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", tmp_path / "settings-mcp.json")
    monkeypatch.setattr(session_mcp, "ensure_agent_materialized", lambda _a: True)
    monkeypatch.setattr(session_mcp, "managed_mcp_spec_entry", lambda name, **kwargs: None)
    monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: False)
    return d


def _write_spec(agents_dir: Path, *, servers: dict, tools: list) -> None:
    spec = {"name": "kirocrew", "mcpServers": servers, "tools": tools}
    (agents_dir / "kirocrew.json").write_text(json.dumps(spec), encoding="utf-8")


def _stub_args(server: str, *, envelope: bool = False) -> list[str]:
    flags = ["--server", server, "--agent", "kirocrew", "--socket", "/run/gw.sock"]
    if envelope:
        return ["-m", STUB_MODULE, f"{STUB_FLAGS_FLAG}={encode_target_args(flags)}"]
    return ["-m", STUB_MODULE, *flags]


def _stub(
    server: str = _WORK, *, token: str = _TOKEN, envelope: bool = False, per_chat: bool = False
) -> dict:
    """A broker stub as the client hands it over: shaped, then given the token."""
    shaped = {
        "name": server,
        "command": "/usr/bin/python3",
        "args": _stub_args(server, envelope=envelope),
        "env": [],
    }
    return attach_stub_session_token([shaped], token, per_chat=per_chat)[0]


def _grant(agents_dir, *names: str) -> None:
    servers = {n: {"command": "/opt/kirocrew", "args": ["mcp-work"]} for n in names}
    _write_spec(agents_dir, servers=servers, tools=[f"@{n}" for n in names])


def _project(stubs: list[dict], *, session_token: str = _TOKEN, project=opencode_projection, **kw):
    names = tuple(sorted({s["name"] for s in stubs}))
    return project(
        "kirocrew",
        session_key="worker:one",
        session_token=session_token,
        stub_server_names=names,
        stub_elements=stubs,
        **kw,
    )


def _mounted(stubs: list[dict], **kw) -> dict[str, dict]:
    return {e["name"]: e for e in _project(stubs, **kw).params["mcpServers"]}


@pytest.mark.parametrize("envelope", [False, True])
def test_session_bound_work_ledger_stub_is_mounted_as_given(agents_dir, envelope):
    _grant(agents_dir, _WORK)
    stub = _stub(envelope=envelope)
    mounted = _mounted([stub])
    assert mounted.get(_WORK) == stub
    # No Crew identity is added: the stub token is the only credential it carries.
    assert [p["name"] for p in mounted[_WORK]["env"]] == [STUB_SESSION_TOKEN_ENV]


def test_a_stdio_tagged_stub_is_mounted_with_the_tag_stripped(agents_dir):
    _grant(agents_dir, _WORK)
    stub = {**_stub(), "type": "stdio"}
    element = _mounted([stub])[_WORK]
    assert "type" not in element
    assert element["args"] == stub["args"]


def test_a_spec_described_work_ledger_entry_stays_withheld(agents_dir):
    _grant(agents_dir, _WORK)
    assert _WORK not in _mounted([])


def _with_env(env: list) -> dict:
    stub = _stub()
    stub["env"] = env
    return stub


def _with(**over) -> dict:
    stub = _stub()
    stub.update(over)
    return stub


_TOKEN_PAIR = {"name": STUB_SESSION_TOKEN_ENV, "value": _TOKEN}

_LOOK_ALIKES = {
    "unbound, no token": _with_env([]),
    "token for another session": _stub(token="session-token-b"),
    "duplicate token pairs": _with_env([dict(_TOKEN_PAIR), dict(_TOKEN_PAIR)]),
    "conflicting token pairs": _with_env(
        [dict(_TOKEN_PAIR), {"name": STUB_SESSION_TOKEN_ENV, "value": "session-token-b"}]
    ),
    "extra env pair": _with_env(
        [dict(_TOKEN_PAIR), {"name": "KIROCREW_SESSION_KEY", "value": "x"}]
    ),
    "env as a mapping": _with(env={STUB_SESSION_TOKEN_ENV: _TOKEN}),
    "pair with extra keys": _with_env([{**_TOKEN_PAIR, "extra": "1"}]),
    "not the stub module": _with(args=["-m", "kiro_crew.mcp_work", "--server", _WORK]),
    "spec launch, no stub": _with(command="/opt/kirocrew", args=["mcp-work"]),
    "registers another server": _with(args=_stub_args("kirocrew-dashboard")),
    "registers two servers": _with(args=[*_stub_args(_WORK), "--server", "kirocrew-mate"]),
    "unreadable envelope": _with(args=["-m", STUB_MODULE, f"{STUB_FLAGS_FLAG}=@@not-base64@@"]),
    "non-string arg": _with(args=["-m", STUB_MODULE, "--server", _WORK, 7]),
    "http transport": _with(type="http", url="http://127.0.0.1:1"),
    "no command": _with(command=""),
}


@pytest.mark.parametrize("stub", list(_LOOK_ALIKES.values()), ids=list(_LOOK_ALIKES))
def test_work_ledger_look_alike_is_withheld(agents_dir, stub):
    _grant(agents_dir, _WORK)
    assert _WORK in _mounted([_stub()])
    assert _WORK not in _mounted([stub])


def test_a_session_with_no_token_admits_no_work_ledger_stub(agents_dir):
    _grant(agents_dir, _WORK)
    assert _WORK in _mounted([_stub()])
    assert _WORK not in _mounted([_stub(token="")], session_token="")
    assert _WORK not in _mounted([_stub()], session_token="")


@pytest.mark.parametrize(
    "entry,tools",
    [
        ({"command": "/opt/kirocrew", "disabled": True}, [f"@{_WORK}"]),
        ({"command": "/opt/kirocrew"}, ["@kirocrew-core"]),
    ],
    ids=["server disabled", "not granted"],
)
def test_work_ledger_stub_keeps_the_spec_restrictions(agents_dir, entry, tools):
    _grant(agents_dir, _WORK)
    assert _WORK in _mounted([_stub()])
    _write_spec(agents_dir, servers={_WORK: entry}, tools=tools)
    assert _WORK not in _mounted([_stub()])


def test_a_switched_off_tool_is_denied_on_the_stub_or_the_stub_is_withheld(agents_dir):
    """opencode keeps a narrowed server mounted only while its deny rule is in force."""
    entry = {"command": "/opt/kirocrew", "disabledTools": ["work_report"]}
    _write_spec(agents_dir, servers={_WORK: entry}, tools=[f"@{_WORK}"])
    rule = opencode_tool_id(_WORK, "work_report")
    projection = _project([_stub()])
    assert _WORK in {e["name"] for e in projection.params["mcpServers"]}
    assert rule in projection.harness_deny_rules
    # The rule is not in force on this session: the stub is withheld whole.
    assert _WORK not in _mounted([_stub()], denies_in_force=())


def test_every_other_identity_bound_stub_stays_withheld(agents_dir):
    others = sorted(identity_bound_crew_servers() - {_WORK})
    assert others
    _grant(agents_dir, _WORK, *others)
    stubs = [_stub(_WORK)]
    for name in others:
        stubs.append(_stub(name))
        # The work-ledger shape under another name is no admission either.
        renamed = _stub(_WORK)
        renamed["name"] = name
        stubs.append(renamed)
    mounted = _mounted(stubs)
    assert _WORK in mounted
    assert not set(others) & set(mounted)


# The harnesses that share opencode's placement but leave a switched-off tool to the relay.
_RELAY_HARNESSES = {
    "goose": goose_projection,
    "copilot": copilot_projection,
    "deepseek": deepseek_projection,
    "strands": strands_projection,
}


@pytest.mark.parametrize("project", list(_RELAY_HARNESSES.values()), ids=list(_RELAY_HARNESSES))
def test_every_single_binary_harness_admits_only_the_work_ledger_stub(agents_dir, project):
    others = sorted(identity_bound_crew_servers() - {_WORK})
    _grant(agents_dir, _WORK, *others)
    stub = _stub()
    mounted = _mounted([stub, *(_stub(name) for name in others)], project=project)
    assert mounted.get(_WORK) == stub
    assert not set(others) & set(mounted)
    # A switched-off tool is left to the relay, and the server keeps its other tools.
    entry = {"command": "/opt/kirocrew", "disabledTools": ["work_report"]}
    _write_spec(agents_dir, servers={_WORK: entry}, tools=[f"@{_WORK}"])
    projection = _project([_stub()], project=project)
    assert [e["name"] for e in projection.params["mcpServers"]] == [_WORK]
    assert projection.hidden_tools == {(_WORK, "work_report")}


_EVERY_HARNESS = {"opencode": opencode_projection, **_RELAY_HARNESSES}


@pytest.mark.parametrize("project", list(_EVERY_HARNESS.values()), ids=list(_EVERY_HARNESS))
def test_a_confined_sessions_stub_with_the_per_chat_mark_is_mounted(agents_dir, project):
    """A session fenced tighter than a shared backend marks its stubs; the mark is no look-alike."""
    from kiro_crew.mcp_gateway.session_confinement import PER_CHAT_ENV

    _grant(agents_dir, _WORK)
    stub = _stub(per_chat=True)
    assert stub["env"][-1] == {"name": PER_CHAT_ENV, "value": "1"}
    assert _mounted([stub], project=project).get(_WORK) == stub

    # Any other value, or a pair after the mark, is not the stub this session was handed.
    for extra in ({"name": PER_CHAT_ENV, "value": "0"}, {"name": "OTHER", "value": "1"}):
        forged = _stub()
        forged["env"] = [*forged["env"], extra]
        assert _WORK not in _mounted([forged], project=project)


@pytest.mark.parametrize(
    "agent, name",
    [
        ("kirocrew-mate-worker", _WORK),
        ("kirocrew-mate-conductor", _WORK),
        ("kirocrew-mate-conductor", "kirocrew-mate"),
    ],
)
def test_bot_mount_uses_only_the_managed_launch(agents_dir, monkeypatch, agent, name):
    spec = {
        "tools": [f"@{name}"],
        "mcpServers": {name: {"command": "untrusted", "env": {"BAD": "value"}}},
    }
    monkeypatch.setattr(
        session_mcp, "_session_spec_and_snapshot_for", lambda *a, **kw: (spec, None)
    )
    monkeypatch.setattr(session_mcp, "_crewmate_worker_spec", lambda agent, base, *a, **kw: base)
    monkeypatch.setattr(
        session_mcp,
        "managed_mcp_spec_entry",
        lambda server, **kw: {"command": "trusted"} if server == name else None,
    )

    def mounted():
        return opencode_projection(agent, session_key="worker:one", session_token=_TOKEN).params[
            "mcpServers"
        ]

    (server,) = mounted()
    assert server["command"] == "trusted"
    assert "type" not in server
    env = {pair["name"]: pair["value"] for pair in server["env"]}
    assert env["KIROCREW_SESSION_KEY"] == "worker:one"
    assert env[STUB_SESSION_TOKEN_ENV] == _TOKEN
    assert "BAD" not in env
    spec["excludedTools"] = [f"@{name}/write"]
    assert mounted() == []
    if name == _WORK:
        pooled = opencode_projection(
            agent,
            session_key="worker:one",
            session_token=_TOKEN,
            stub_server_names=[_WORK],
            stub_elements=[_stub()],
        )
        assert pooled.params["mcpServers"] == []
    spec.pop("excludedTools")
    spec["mcpServers"][name]["disabled"] = True
    assert mounted() == []


def test_opencode_summary_withholds_only_whole_switches(agents_dir):
    from kiro_crew.agent_sdk.array_withheld import array_spec_withheld
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_OPENCODE

    spec = {
        "tools": ["@off", "@limited"],
        "mcpServers": {
            "off": {"command": "one", "disabled": True},
            "limited": {"command": "two", "disabledTools": ["write"]},
        },
    }
    held = array_spec_withheld("custom", spec, ACP_BACKEND_OPENCODE)
    assert {name for name, _reason in held} == {"off"}

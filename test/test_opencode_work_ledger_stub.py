"""Which of Crew's broker stubs the single-binary harnesses admit.

The work ledger, Computer Use and the guide are three of Crew's identity-bound servers, so the
projection opencode, goose, copilot, deepseek, strands and antigravity share withholds
them. The gateway's broker stub for each is the one form that works on this transport:
the rewriter authored its launch and the stub token names this session. Every one of
those harnesses admits the work-ledger stub. Only opencode also admits the Computer Use
and guide stubs, and only while the ``mcp`` scope is ungoverned.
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
from kiro_crew import mcp_computer, mcp_discovery_managed, mcp_guide_tool_list, mcp_work
from kiro_crew.acp import session_mcp
from kiro_crew.mcp_gateway import STUB_MODULE
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.mcp_gateway.hashing import STUB_FLAGS_FLAG, encode_target_args
from kiro_crew.mcp_gateway.session_servers import attach_stub_session_token
from kiro_crew.platform import governance
from kiro_crew.providers.mirrors import opencode as opencode_mirror
from kiro_crew.providers.mirrors.antigravity import antigravity_projection
from kiro_crew.providers.mirrors.copilot import copilot_projection
from kiro_crew.providers.mirrors.deepseek import deepseek_projection
from kiro_crew.providers.mirrors.goose import goose_projection
from kiro_crew.providers.mirrors.identity import identity_bound_crew_servers
from kiro_crew.providers.mirrors.opencode import opencode_projection, opencode_tool_id
from kiro_crew.providers.mirrors.strands import strands_projection

_TOKEN = "session-token-a"
_WORK = mcp_work.SERVER_NAME
_COMPUTER = mcp_computer.SERVER_NAME
_GUIDE = mcp_guide_tool_list.SERVER_NAME
_ADMITTED = frozenset({_WORK, _COMPUTER, _GUIDE})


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


_SWITCHED_OFF = [(_WORK, "work_report"), (_COMPUTER, "computer_click")]


@pytest.mark.parametrize("server,tool", _SWITCHED_OFF, ids=[s for s, _t in _SWITCHED_OFF])
def test_a_switched_off_tool_is_denied_on_the_stub_or_the_stub_is_withheld(
    agents_dir, server, tool
):
    """opencode keeps a narrowed server mounted only while its deny rule is in force."""
    entry = {"command": "/opt/kirocrew", "disabledTools": [tool]}
    _write_spec(agents_dir, servers={server: entry}, tools=[f"@{server}"])
    rule = opencode_tool_id(server, tool)
    projection = _project([_stub(server)])
    assert server in {e["name"] for e in projection.params["mcpServers"]}
    assert rule in projection.harness_deny_rules
    # The rule is not in force on this session: the stub is withheld whole.
    assert server not in _mounted([_stub(server)], denies_in_force=())


def test_every_other_identity_bound_stub_stays_withheld(agents_dir):
    others = sorted(identity_bound_crew_servers() - _ADMITTED)
    assert others
    _grant(agents_dir, *sorted(_ADMITTED), *others)
    stubs = [_stub(admitted) for admitted in sorted(_ADMITTED)]
    for name in others:
        stubs.append(_stub(name))
        # An admitted server's shape under another name is no admission either.
        for admitted in sorted(_ADMITTED):
            renamed = _stub(admitted)
            renamed["name"] = name
            stubs.append(renamed)
    mounted = _mounted(stubs)
    assert _ADMITTED <= set(mounted)
    assert not set(others) & set(mounted)


# The harnesses that share opencode's placement but leave a switched-off tool to the relay.
_RELAY_HARNESSES = {
    "goose": goose_projection,
    "copilot": copilot_projection,
    "deepseek": deepseek_projection,
    "strands": strands_projection,
    "antigravity": antigravity_projection,
}
_EVERY_HARNESS = {"opencode": opencode_projection, **_RELAY_HARNESSES}


@pytest.mark.parametrize("project", list(_RELAY_HARNESSES.values()), ids=list(_RELAY_HARNESSES))
def test_every_other_single_binary_harness_admits_only_the_work_ledger_stub(agents_dir, project):
    others = sorted(identity_bound_crew_servers() - {_WORK})
    assert {_COMPUTER, _GUIDE} <= set(others)
    _grant(agents_dir, _WORK, *others)
    work = _stub(_WORK)
    mounted = _mounted([work, *(_stub(name) for name in others)], project=project)
    assert mounted.get(_WORK) == work
    assert not set(others) & set(mounted)
    # A switched-off tool is left to the relay, and the server keeps its other tools.
    entry = {"command": "/opt/kirocrew", "disabledTools": ["work_report"]}
    _write_spec(agents_dir, servers={_WORK: entry}, tools=[f"@{_WORK}"])
    projection = _project([_stub(_WORK)], project=project)
    assert [e["name"] for e in projection.params["mcpServers"]] == [_WORK]
    assert projection.hidden_tools == {(_WORK, "work_report")}


_CONFINED = [
    *((harness, _WORK) for harness in _EVERY_HARNESS),
    ("opencode", _COMPUTER),
    ("opencode", _GUIDE),
]


@pytest.mark.parametrize("harness,server", _CONFINED, ids=[f"{h}-{s}" for h, s in _CONFINED])
def test_a_confined_sessions_stub_with_the_per_chat_mark_is_mounted(agents_dir, harness, server):
    """A session fenced tighter than a shared backend marks its stubs; the mark is no look-alike."""
    from kiro_crew.mcp_gateway.session_confinement import PER_CHAT_ENV

    project = _EVERY_HARNESS[harness]
    _grant(agents_dir, server)
    stub = _stub(server, per_chat=True)
    assert stub["env"][-1] == {"name": PER_CHAT_ENV, "value": "1"}
    assert _mounted([stub], project=project).get(server) == stub

    # Any other value, or a pair after the mark, is not the stub this session was handed.
    for base, extra in (
        (_stub(server), {"name": PER_CHAT_ENV, "value": "0"}),
        (_stub(server), {"name": "OTHER", "value": "1"}),
        (_stub(server, per_chat=True), {"name": "OTHER", "value": "1"}),
        (_stub(server, per_chat=True), {"name": PER_CHAT_ENV, "value": "1"}),
    ):
        forged = {**base, "env": [*base["env"], extra]}
        assert server not in _mounted([forged], project=project)


def test_a_crew_server_that_reads_identity_from_its_process_is_withheld(agents_dir, monkeypatch):
    _grant(agents_dir, _COMPUTER, _GUIDE)
    assert {_COMPUTER, _GUIDE} <= set(_mounted([_stub(_COMPUTER), _stub(_GUIDE)]))
    real = mcp_discovery_managed.managed_server_is_session_bound
    monkeypatch.setattr(
        mcp_discovery_managed,
        "managed_server_is_session_bound",
        lambda name: name == _COMPUTER or real(name),
    )
    mounted = _mounted([_stub(_COMPUTER), _stub(_GUIDE)])
    assert _GUIDE in mounted
    assert _COMPUTER not in mounted


def test_a_governed_mcp_scope_withholds_the_computer_and_guide_stubs(agents_dir, monkeypatch):
    _grant(agents_dir, *sorted(_ADMITTED))
    stubs = [_stub(name) for name in sorted(_ADMITTED)]
    assert _ADMITTED <= set(_mounted(stubs))
    monkeypatch.setattr(governance, "mcp_scope_governed_now", lambda: True)
    mounted = _mounted(stubs)
    assert _WORK in mounted
    assert not {_COMPUTER, _GUIDE} & set(mounted)


def test_the_admitted_names_are_each_servers_own():
    assert opencode_mirror._ADMITTED_STUB_SERVERS == {_COMPUTER, _GUIDE}


@pytest.mark.parametrize("server", [_COMPUTER, _GUIDE])
def test_a_session_bound_computer_or_guide_stub_is_mounted(agents_dir, server):
    _grant(agents_dir, server)
    stub = _stub(server)
    mounted = _mounted([stub])
    assert mounted.get(server) == stub
    assert [p["name"] for p in mounted[server]["env"]] == [STUB_SESSION_TOKEN_ENV]


@pytest.mark.parametrize("server", [_COMPUTER, _GUIDE])
def test_a_spec_described_computer_or_guide_entry_stays_withheld(agents_dir, server):
    _grant(agents_dir, server)
    assert server not in _mounted([])


def _admitted_with(server: str, **over) -> dict:
    stub = _stub(server)
    stub.update(over)
    return stub


def _look_alikes(server: str, other: str, module: str) -> dict[str, dict]:
    return {
        "registers another server": _admitted_with(server, args=_stub_args(other)),
        "registers the work ledger": _admitted_with(server, args=_stub_args(_WORK)),
        "token for another session": _stub(server, token="session-token-b"),
        "extra env pair": _admitted_with(
            server, env=[dict(_TOKEN_PAIR), {"name": "KIROCREW_SESSION_KEY", "value": "x"}]
        ),
        "unbound, no token": _admitted_with(server, env=[]),
        "not the stub module": _admitted_with(server, args=["-m", module, "--server", server]),
    }


_ADMITTED_LOOK_ALIKES = {
    f"{server}: {case}": stub
    for server, other, module in (
        (_COMPUTER, _GUIDE, mcp_computer.__name__),
        (_GUIDE, _COMPUTER, mcp_guide_tool_list.__name__),
    )
    for case, stub in _look_alikes(server, other, module).items()
}


@pytest.mark.parametrize(
    "stub", list(_ADMITTED_LOOK_ALIKES.values()), ids=list(_ADMITTED_LOOK_ALIKES)
)
def test_a_computer_or_guide_look_alike_is_withheld(agents_dir, stub):
    server = stub["name"]
    _grant(agents_dir, server)
    assert server in _mounted([_stub(server)])
    assert server not in _mounted([stub])

"""The default agent starts ``kirocrew-mate`` only on a Bot's own thread.

Every ``kirocrew-mate`` tool acts on the calling Bot and answers only a turn in that
Bot's own dashboard thread, so on any other session of Kiro Crew's default agent
(a dashboard chat, the CLI, a channel, a cron run, a pre-warmed session) the
server was a process and a catalogue nothing could use. A Bot bound to the default
agent runs its thread under a member key, which keeps the server, and every other
agent keeps what its spec declares. These tests pin the predicate, the pure spec and
array filters, the KAS projection (the spec entry and the pooled stub, which both
the start and the resume apply), the two mirrored array paths, and the spec their
unresolved-ref guard judges, which must leave the server out as the array does.
"""

from __future__ import annotations

import asyncio
import copy
import json
from types import SimpleNamespace

import pytest
from acp_session_mcp_helpers import _installed_claude_adapter_version  # noqa: F401
from acp_session_mcp_helpers import _no_ambient_pin_setting  # noqa: F401
from acp_session_mcp_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401
from acp_session_mcp_helpers import _by_name, _write_spec

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.acp.runtime_session_setup import _drop_withdrawn_stubs
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_PI,
)
from kiro_crew.member_mate_tools import (
    MATE_SERVER,
    session_uses_mate_tools,
    without_idle_mate_elements,
    without_idle_mate_server,
)
from kiro_crew.members_parts.member_sessions import is_member_app_turn_key

MATE = {"command": "kirocrew", "args": ["mcp-mate"]}
CORE = {"command": "kirocrew", "args": ["mcp-core"]}

#: The keys a Bot's own thread travels under, and an app's turn for a Bot.
APP_TURN_KEY = "dashboard:member-pebble.memory-pebble-notes.app-tracker"
BOT_KEYS = [
    "member-pebble",
    "dashboard_member-pebble",
    "dashboard:member-pebble",
    "dashboard:member-pebble.memory-pebble-notes",
    APP_TURN_KEY,
]
#: Sessions of the default agent no ``kirocrew-mate`` tool answers.
OTHER_KEYS = ["dashboard:chat-1", "dashboard_chat-1", "cli:abc", "cron:job-1", "", None]


def _spec() -> dict:
    return {
        "name": "kirocrew",
        "prompt": "p",
        "tools": ["read", "@kirocrew-core", "@kirocrew-mate", "@kirocrew-mate/goal_read"],
        "allowedTools": ["read", "@kirocrew-mate/set_goal", "@kirocrew-core/wait"],
        "mcpServers": {"kirocrew-core": dict(CORE), "kirocrew-mate": dict(MATE)},
    }


class TestThePredicate:
    def test_the_app_turn_key_here_is_one(self):
        assert is_member_app_turn_key(APP_TURN_KEY)

    @pytest.mark.parametrize("agent", [None, "", "kirocrew"], ids=["none", "empty", "named"])
    @pytest.mark.parametrize("key", OTHER_KEYS)
    def test_the_default_agent_s_other_sessions_have_no_caller(self, agent, key):
        assert session_uses_mate_tools(agent, key) is False

    @pytest.mark.parametrize("agent", [None, "kirocrew"], ids=["none", "named"])
    @pytest.mark.parametrize("key", BOT_KEYS)
    def test_a_bot_s_thread_on_the_default_agent_keeps_it(self, agent, key):
        assert session_uses_mate_tools(agent, key) is True

    @pytest.mark.parametrize(
        "agent",
        ["kirocrew-mate-conductor", "kirocrew-mate-worker", "kirocrew-conductor", "my-own-agent"],
    )
    @pytest.mark.parametrize("key", ["dashboard:chat-1", "dashboard:member-pebble", None])
    def test_every_other_agent_keeps_what_its_spec_declares(self, agent, key):
        assert session_uses_mate_tools(agent, key) is True


class TestTheFilters:
    def test_the_spec_loses_the_server_and_its_refs_and_is_never_written(self):
        spec = _spec()
        before = copy.deepcopy(spec)
        out = without_idle_mate_server(spec, "kirocrew", "dashboard:chat-1")
        assert spec == before
        assert out["mcpServers"] == {"kirocrew-core": CORE}
        assert out["tools"] == ["read", "@kirocrew-core"]
        assert out["allowedTools"] == ["read", "@kirocrew-core/wait"]
        assert out["prompt"] == "p"

    @pytest.mark.parametrize("key", BOT_KEYS)
    def test_a_bot_s_thread_gets_its_spec_back_as_is(self, key):
        spec = _spec()
        assert without_idle_mate_server(spec, None, key) is spec

    def test_another_agent_gets_its_spec_back_as_is(self):
        spec = _spec()
        assert without_idle_mate_server(spec, "my-own-agent", "dashboard:chat-1") is spec

    def test_a_name_that_only_looks_like_mate_is_kept(self):
        spec = {
            "tools": ["kirocrew-mate", "@kirocrew-mate-extra"],
            "mcpServers": {"kirocrew-mate-extra": {"command": "x"}},
        }
        assert without_idle_mate_server(spec, "kirocrew", "dashboard:chat-1") is spec

    def test_the_array_loses_the_element_only_where_the_spec_does(self):
        array = [{"name": "kirocrew-core"}, {"name": MATE_SERVER}, {"name": "kirocrew-mate-x"}]
        before = copy.deepcopy(array)
        out = without_idle_mate_elements(array, "kirocrew", "dashboard:chat-1")
        assert array == before
        assert [e["name"] for e in out] == ["kirocrew-core", "kirocrew-mate-x"]
        assert without_idle_mate_elements(array, "kirocrew", "dashboard:member-pebble") is array
        assert without_idle_mate_elements(array, "my-own-agent", "dashboard:chat-1") is array


@pytest.fixture()
def _default_agent_spec(monkeypatch, tmp_path):
    user = tmp_path / "agents"
    user.mkdir()
    spec = _spec()
    # A server of the user's own beside Crew's, whose pooled stub nothing withdraws.
    spec["mcpServers"]["foo"] = {"command": "/bin/foo"}
    spec["tools"].append("@foo")
    (user / "kirocrew.json").write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)


def _entry(extras) -> dict:
    return next(a for a in extras.custom_agents if a.get("id") == "kirocrew")


@pytest.mark.usefixtures("_default_agent_spec")
class TestTheKasProjection:
    """``session_extras`` builds the payload of the shared and the dedicated KAS start,
    for ``session/new`` and ``session/load`` alike."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("key", ["dashboard:chat-1", ""])
    async def test_a_plain_session_declares_and_mounts_no_mate(self, key):
        extras = await KasHarness().session_extras("kirocrew", work_dir=None, session_key=key)
        entry = _entry(extras)
        assert MATE_SERVER not in entry["mcpServers"]
        assert "kirocrew-core" in entry["mcpServers"]
        for listed in ("tools", "allowedTools"):
            assert not any(str(t).startswith("@kirocrew-mate") for t in entry.get(listed, []))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("key", BOT_KEYS[:4])
    async def test_a_bot_s_thread_keeps_the_server_and_its_refs(self, key):
        extras = await KasHarness().session_extras("kirocrew", work_dir=None, session_key=key)
        entry = _entry(extras)
        assert MATE_SERVER in entry["mcpServers"]
        assert "@kirocrew-mate" in entry["tools"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("key", "kept"),
        [("dashboard:chat-1", False), ("dashboard:member-pebble", True)],
        ids=["plain-chat", "bot-thread"],
    )
    async def test_the_pooled_stub_goes_with_the_spec_entry(self, key, kept):
        """A pooled stub mounts its server whatever the spec holds: withdrawn with it.
        Both the start and the resume drop the payload's withdrawn stubs from the
        array they send (``_drop_withdrawn_stubs``)."""
        pooled = [{"name": "foo"}, {"name": MATE_SERVER}]
        extras = await KasHarness().session_extras(
            "kirocrew",
            work_dir=None,
            session_key=key,
            worker_stub_names=frozenset(e["name"] for e in pooled),
        )
        assert (MATE_SERVER in extras.withdrawn_stub_names) is not kept
        sent = _drop_withdrawn_stubs(pooled, extras.withdrawn_stub_names)
        assert (MATE_SERVER in {e["name"] for e in sent}) is kept
        assert "foo" in {e["name"] for e in sent}
        # A stubbed server is never declared twice, and a plain chat's tools name none.
        entry = _entry(extras)
        assert MATE_SERVER not in entry["mcpServers"]
        assert ("@kirocrew-mate" in entry["tools"]) is kept


class TestTheMirroredClient:
    """A claude chat, whose array the client composes from the spec and the stubs."""

    def _client(self, tmp_path, key, overlay=None):
        from kiro_crew.acp.client import ClaudeAcpClient

        client = ClaudeAcpClient(
            work_dir=tmp_path,
            agent="kirocrew",
            acp_backend=ACP_BACKEND_CLAUDE,
            session_key=key,
            mcp_gateway_overlay=overlay,
        )
        client._write_claude_local_settings()
        return client

    @pytest.mark.parametrize(
        ("key", "kept"), [("dashboard:chat-1", False), ("dashboard:member-pebble", True)]
    )
    def test_the_spec_entry_follows_the_thread(self, tmp_path, agents_dir, key, kept):
        _write_spec(
            agents_dir,
            servers={"kirocrew-mate": dict(MATE), "foo": {"command": "/bin/foo"}},
            tools=["@kirocrew-mate", "@foo"],
        )
        names = _by_name(self._client(tmp_path, key)._session_mcp_servers())
        assert (MATE_SERVER in names) is kept
        assert "foo" in names

    @pytest.mark.parametrize(
        ("key", "kept"), [("dashboard:chat-1", False), ("dashboard:member-pebble", True)]
    )
    def test_a_pooled_stub_follows_the_thread(self, tmp_path, agents_dir, key, kept):
        from kiro_crew.mcp_gateway.rewriter import _WRAPPER_MARKER

        _write_spec(
            agents_dir,
            servers={"kirocrew-mate": dict(MATE), "foo": {"command": "/bin/foo"}},
            tools=["@kirocrew-mate", "@foo"],
        )
        overlay = tmp_path / "broker-overlay"
        overlay.mkdir()
        stub = {_WRAPPER_MARKER: True, "command": "broker-stub", "args": [], "env": {}}
        (overlay / "kirocrew.json").write_text(
            json.dumps({"name": "kirocrew", "mcpServers": {"kirocrew-mate": stub, "foo": stub}}),
            encoding="utf-8",
        )
        client = self._client(tmp_path, key, overlay)
        names = _by_name(client._session_mcp_servers())
        assert (MATE_SERVER in names) is kept
        assert names["foo"]["command"] == "broker-stub"
        assert client._pooled_mcp_servers() == []

    @pytest.mark.parametrize(
        ("key", "kept"), [("dashboard:chat-1", False), ("dashboard:member-pebble", True)]
    )
    def test_the_ref_guard_judges_the_spec_the_array_is_built_for(
        self, tmp_path, agents_dir, key, kept
    ):
        """Only the array satisfies a ref on a mirrored host, so the snapshot the spawn
        takes for the guard drops the idle server's refs with it: a plain chat reports
        nothing unresolved, and a Bot's thread is judged as before."""
        from kiro_crew.acp.mcp_session_report import McpSessionReport

        _write_spec(
            agents_dir,
            servers={"kirocrew-mate": dict(MATE), "foo": {"command": "/bin/foo"}},
            tools=["@kirocrew-mate", "@foo"],
        )
        client = self._client(tmp_path, key)
        client._prepare_spawn_workspace()
        array = client._session_mcp_servers()
        assert ("@kirocrew-mate" in client._mcp_ref_spec["tools"]) is kept
        client._guard_unresolved_mcp_refs(array)
        assert client._mcp_report.unresolved_refs == ()
        assert client._mcp_report.problem_summary() == ""
        # The witness: judged against the spec as written, a plain chat's array misses it.
        client._mcp_report = McpSessionReport()
        client._mcp_ref_spec = client._read_mcp_ref_spec()
        client._guard_unresolved_mcp_refs(array)
        assert client._mcp_report.unresolved_refs == (() if kept else ("@kirocrew-mate",))


@pytest.mark.parametrize(
    ("backend", "left_out"),
    [
        (ACP_BACKEND_CLAUDE, True),
        (ACP_BACKEND_CODEX, True),
        (ACP_BACKEND_KIRO, False),
        (ACP_BACKEND_KAS, False),
        (ACP_BACKEND_PI, False),
    ],
)
def test_only_a_mirrored_host_s_guard_snapshot_leaves_the_server_out(
    tmp_path, monkeypatch, backend, left_out
):
    """kiro-cli starts the spec's own servers and KAS satisfies a ref from them, and pi
    keeps the element, so each is judged on the spec as written (kiro-cli's unattended
    wait reads its declared servers from it too). A mirrored host's array is all that
    satisfies a ref, and it leaves the server out of a plain chat."""
    from kiro_crew.acp import client as client_mod
    from kiro_crew.acp.client import AcpClient

    monkeypatch.setattr(client_mod, "agent_spec_snapshot", lambda _a, **_k: _spec())
    client = AcpClient(
        work_dir=tmp_path / "work",
        agent="kirocrew",
        acp_backend=backend,
        session_key="dashboard:chat-1",
    )
    client._prepare_spawn_workspace()
    spec = client._mcp_ref_spec
    assert ("@kirocrew-mate" in spec["tools"]) is not left_out
    assert (MATE_SERVER in spec["mcpServers"]) is not left_out
    assert "@kirocrew-core" in spec["tools"]


def _mirrored_runtime_start(tmp_path, monkeypatch, key, ref_spec=None, dropped_from=None):
    """``AcpRuntime._mirrored_session_mcp`` for the default agent under *key*, with a
    projection that returns ``kirocrew-core`` and ``kirocrew-mate`` whatever it is
    handed. Returns the runtime, its result and the stubs handed to the projection;
    *dropped_from* collects the spec the drop record is read against."""
    from kiro_crew.acp import runtime as setup
    from kiro_crew.acp import runtime_session_setup as setup_owner
    from kiro_crew.acp.runtime import AcpRuntime

    handed_stubs: list[list[dict]] = []

    def _projection(*_a, stub_elements=(), **_k):
        handed_stubs.append(list(stub_elements))
        return SimpleNamespace(
            params={"mcpServers": [{"name": "kirocrew-core"}, {"name": MATE_SERVER}]},
            denied_tools=frozenset(),
            hidden_tools=frozenset(),
            derived_spec_snapshot=None,
            agent_spec={"mcpServers": {}},
            zero_tools=False,
            builtin_tools=None,
        )

    monkeypatch.setattr(
        setup, "mirror_for", lambda backend: SimpleNamespace(session_projection=_projection)
    )
    monkeypatch.setattr(setup, "injection_server_names", lambda *a, **k: frozenset())
    monkeypatch.setattr(
        setup, "pooled_session_servers", lambda *a, **k: [{"name": MATE_SERVER, "command": "s"}]
    )
    monkeypatch.setattr(setup, "_ref_spec_snapshot", lambda *a, **k: ref_spec)

    def _dropped(_agent, spec):
        if dropped_from is not None:
            dropped_from.append(spec)
        return ()

    monkeypatch.setattr(setup_owner, "spec_dropped_servers", _dropped)
    monkeypatch.setattr(setup_owner, "with_ipc_pickups", lambda servers, **k: servers)
    rt = AcpRuntime(work_dir=str(tmp_path), acp_backend=ACP_BACKEND_CLAUDE)

    async def _own(stubs, _key, work_dir=""):
        return stubs, "tok"

    monkeypatch.setattr(rt, "_own_stub_session", _own)
    out = asyncio.run(
        rt._mirrored_session_mcp("kirocrew", work_dir=str(tmp_path), session_key=key, channel_id="")
    )
    assert out is not None
    return rt, out, handed_stubs


@pytest.mark.parametrize(
    ("key", "kept"), [("dashboard:chat-1", False), ("dashboard:member-pebble", True)]
)
def test_the_shared_runtime_s_mirrored_array_follows_the_thread(tmp_path, monkeypatch, key, kept):
    """The shared runtime's mirrored path: the stubs it hands the projection and the
    array the projection returns."""
    _rt, out, handed_stubs = _mirrored_runtime_start(tmp_path, monkeypatch, key)
    assert (MATE_SERVER in {e["name"] for e in out.servers}) is kept
    assert (MATE_SERVER in {e["name"] for e in handed_stubs[0]}) is kept


@pytest.mark.parametrize(
    ("key", "kept"), [("dashboard:chat-1", False), ("dashboard:member-pebble", True)]
)
def test_the_shared_runtime_s_ref_guard_judges_the_spec_the_array_is_built_for(
    tmp_path, monkeypatch, key, kept
):
    """The runtime twin of the client's: the snapshot ``session/new`` and
    ``session/load`` hand the guard drops the idle server's refs with the array. The
    drop record still reads the spec as written, whose own entry answers a stale one."""
    from kiro_crew.acp.mcp_session_report import McpSessionReport

    spec = {
        "tools": ["@kirocrew-core", "@kirocrew-mate"],
        "mcpServers": {"kirocrew-core": dict(CORE), "kirocrew-mate": dict(MATE)},
    }
    dropped_from: list = []
    rt, out, _stubs = _mirrored_runtime_start(tmp_path, monkeypatch, key, spec, dropped_from)
    assert dropped_from == [spec]
    assert (out.ref_spec is spec) is kept
    assert ("@kirocrew-mate" in out.ref_spec["tools"]) is kept

    def _guard(ref_spec) -> McpSessionReport:
        report = McpSessionReport()
        handle = SimpleNamespace(mcp_session_report=lambda: report)
        rt._guard_unresolved_mcp_refs(handle, ref_spec, "kirocrew", out.servers)
        return report

    report = _guard(out.ref_spec)
    assert report.unresolved_refs == ()
    assert report.problem_summary() == ""
    # The witness: judged against the spec as written, a plain chat's array misses it.
    assert _guard(spec).unresolved_refs == (() if kept else ("@kirocrew-mate",))

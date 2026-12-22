"""What was recorded for a harness decides what it shares with the runtime fabric on.

``agent_sdk.backends_sessions`` holds the recordings: which harnesses keep same-named MCP
servers apart on one process, which may share a cron run or a workflow step, and the oldest
release of each that was recorded. The fabric's sharing rules read them; with the fabric
off nothing does, and every harness shares as main's preview says.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from chat_runtime_sharing_helpers import (
    PlacementGateway,
    SessionPlacementProvider,
    StandInEngine,
    _holds,
    _native_never,
)

import kiro_crew
import kiro_crew.runtime_ownership as ro
from kiro_crew import runtime_spare, session_idle_clock
from kiro_crew.acp import chat_runtime_sharing, chat_runtime_sharing_fabric
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.harness.codex import _relayed
from kiro_crew.agent_sdk import backends
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKENDS_BOT_SHARED_RUNTIME,
    ACP_BACKENDS_CHAT_RUNTIME_SHARING,
    ACP_BACKENDS_HTTP_CREW_MCP,
    ACP_BACKENDS_IDLE_HIBERNATION,
    ACP_BACKENDS_KNOWN,
    ACP_BACKENDS_SAME_NAME_MCP_PER_SESSION,
    ACP_BACKENDS_SCOPED_LAZY_MCP,
    ACP_BACKENDS_SHARED_UNATTENDED_SESSIONS,
    ACP_BACKENDS_WARM_SPARE,
    CHAT_SHARING_MIN_VERSIONS,
)
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.fabric_session_verdict import JOIN_REFUSALS
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.providers import chat_share, chat_share_fabric

_SRC = Path(kiro_crew.__file__).resolve().parent
CHAT = "dashboard:chat-1-1790000000"
#: One key per origin the fabric shares beside a dashboard chat.
UNATTENDED = {
    "cron": "cron:job-1",
    "app turn": "deck-writer-1790000000",
    "workflow step": "wf-pool:wf_000001:0",
}
#: A harness of the future: in main's sharing set and nowhere else.
NEW = "harness-of-tomorrow"


@pytest.fixture(autouse=True)
def nothing_seen_below_its_floor(monkeypatch):
    monkeypatch.setattr(chat_runtime_sharing_fabric, "_BELOW_FLOOR_AT", {})


def _reason(module, backend: str, session_key: str = CHAT) -> str:
    return module.chat_sharing_ineligible_reason(
        session_key=session_key,
        memory_mode="persistent",
        sharing_enabled=True,
        backend=backend,
        member_context=False,
        kas_engine_ready=True,
        harness_enabled=True,
    )


def _ask(backend: str, session_key: str = CHAT) -> str:
    """The rule a start meets in this process: the fabric's with it on, main's with it off."""
    module = chat_runtime_sharing_fabric if runtime_fabric_on() else chat_runtime_sharing
    return _reason(module, backend, session_key)


# ── Row 26: the four KAS-only capabilities are named sets ──────────────────────────


def _hibernates(backend: str) -> bool:
    provider = SimpleNamespace(_client=SimpleNamespace(backend=backend, _shared_runtime=False))
    session = SimpleNamespace(provider=provider, last_turn_automated=True)
    return session_idle_clock.hibernate_limit(session, 10_000) != 10_000


def _bots_share(backend: str) -> bool:
    scope = chat_runtime_sharing_fabric.trust_scope_for(backend, "pool", ("bot", "store"))
    return scope == ("pool", "", "")


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_rf_row_26_each_capability_answers_from_its_named_set(backend, runtime_fabric_on):
    kas = backend == ACP_BACKEND_KAS
    for named in (
        ACP_BACKENDS_SCOPED_LAZY_MCP,
        ACP_BACKENDS_IDLE_HIBERNATION,
        ACP_BACKENDS_WARM_SPARE,
        ACP_BACKENDS_BOT_SHARED_RUNTIME,
    ):
        assert (backend in named) is kas
    assert _hibernates(backend) is kas
    assert runtime_spare._keeps_spare(SimpleNamespace(acp_backend=backend)) is kas
    assert _bots_share(backend) is kas


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_rf_row_26_no_session_hibernates_with_the_fabric_off(backend, monkeypatch):
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    assert _hibernates(backend) is False


@pytest.mark.parametrize(
    ("module", "function"),
    [("runtime_session_create", "create_session"), ("runtime_session_load", "load_session")],
)
def test_rf_row_26_both_session_starts_scope_their_servers_by_the_set(module, function):
    tree = ast.parse((_SRC / "acp" / f"{module}.py").read_text(encoding="utf-8"))
    start = next(n for n in tree.body if getattr(n, "name", "") == function)
    gates = [
        ast.unparse(node.test)
        for node in ast.walk(start)
        if isinstance(node, ast.If) and "ACP_BACKENDS_SCOPED_LAZY_MCP" in ast.unparse(node.test)
    ]
    assert gates == ["self.acp_backend in ACP_BACKENDS_SCOPED_LAZY_MCP and runtime_fabric_on()"]


# ── Row 64: what shares beside a chat needs a recording of its own ─────────────────


@pytest.mark.parametrize("origin", sorted(UNATTENDED))
@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_CHAT_RUNTIME_SHARING))
def test_rf_row_64_a_harness_shares_unattended_sessions_only_when_recorded(
    backend, origin, monkeypatch
):
    key = UNATTENDED[origin]
    if not runtime_fabric_on():
        assert (_ask(backend), _ask(backend, key)) == ("", "origin_not_dashboard")
        return
    assert (_ask(backend), _ask(backend, key)) == ("", "")
    monkeypatch.setattr(
        chat_runtime_sharing_fabric,
        "ACP_BACKENDS_SHARED_UNATTENDED_SESSIONS",
        ACP_BACKENDS_SHARED_UNATTENDED_SESSIONS - {backend},
    )
    # Main's answer, main's code: a chat shares, the rest keep a process each.
    assert (_ask(backend), _ask(backend, key)) == ("", "origin_not_dashboard")


def test_rf_row_64_a_sub_agent_is_no_shareable_origin():
    assert (
        _reason(chat_runtime_sharing_fabric, ACP_BACKEND_KAS, "subagent:a:1")
        == "origin_not_dashboard"
    )


def _codex_array(servers: list[dict]) -> list[dict]:
    params, _ = harness_for(ACP_BACKEND_CODEX).session_request(
        "session/new", {"cwd": "/w", "mcpServers": servers}, None, agent_capabilities={}
    )
    return params["mcpServers"]


def test_rf_row_64_two_codex_sessions_declare_no_launch_alike():
    """codex holds a start whose server another session is calling, while the launches match."""
    own = {"name": "browser", "command": "/usr/bin/browser", "args": [], "env": []}
    first, second = _codex_array([own])[0], _codex_array([own])[0]
    assert (first == second) is not runtime_fabric_on()
    if not runtime_fabric_on():
        assert first["env"] == []
        return
    assert [e["name"] for e in first["env"]] == ["KIROCREW_MCP_SESSION_SCOPE"]
    assert {**first, "env": []} == {**second, "env": []}
    token = {**own, "env": [{"name": STUB_SESSION_TOKEN_ENV, "value": "t"}]}
    remote = {"name": "r", "type": "http", "url": "https://example.test/mcp", "headers": []}
    assert _codex_array([token, remote]) == [_relayed(token), remote]


# ── Row 95: same-named servers of two chats ────────────────────────────────────────


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_CHAT_RUNTIME_SHARING))
def test_rf_row_95_a_harness_with_no_same_name_recording_keeps_its_own_engine(backend, monkeypatch):
    assert _ask(backend) == ""
    monkeypatch.setattr(
        chat_runtime_sharing_fabric,
        "ACP_BACKENDS_SAME_NAME_MCP_PER_SESSION",
        ACP_BACKENDS_SAME_NAME_MCP_PER_SESSION - {backend},
    )
    assert _ask(backend) == ("same_name_mcp_unrecorded" if runtime_fabric_on() else "")


def _goose_state(on: bool, monkeypatch):
    if on:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    harness = harness_for(ACP_BACKEND_GOOSE)
    state = asyncio.run(
        harness.prepare_session(
            work_dir="/w",
            agent="kirocrew",
            model="",
            session_key=CHAT,
            channel_id="",
            memory_mode="persistent",
        )
    )
    harness.session_meta(state, [{"name": "note"}, {"name": "kirocrew-core"}])
    return state


def test_rf_row_95_a_shared_goose_session_answers_which_servers_it_placed(monkeypatch):
    """A tool call that asks reads them, so without the answer the turn failed."""
    from kiro_crew.acp.session_handle_permissions import _claude_mcp_identity_servers

    state = _goose_state(True, monkeypatch)
    runtime = SimpleNamespace(
        acp_backend=ACP_BACKEND_GOOSE, _session_harness_states={"s1": state, "s2": None}
    )
    handle = SimpleNamespace(_runtime=runtime, _session_id="s1")
    assert _claude_mcp_identity_servers(handle) == (("kirocrew-core", "note"), ())
    monkeypatch.setattr(
        "kiro_crew.connections.crew_oauth_proxy.is_connection_server",
        lambda key, name: (key, name) == (CHAT, "note"),
    )
    assert _claude_mcp_identity_servers(handle) == (("kirocrew-core", "note"), ("note",))


def test_rf_row_95_the_goose_session_is_mains_with_the_fabric_off(monkeypatch):
    from kiro_crew.acp.harness.goose import _GooseSession

    assert type(_goose_state(False, monkeypatch)) is _GooseSession


# ── Row 143: the release a process runs, against the recorded floor ────────────────


class _Engine(StandInEngine):
    def __init__(self, pid: int, backend: str, version: str, installed: str) -> None:
        super().__init__(pid)
        self.acp_backend = backend
        self.agent_version = version
        self._harness = harness_for(backend)
        if backend == ACP_BACKEND_DEEPSEEK:
            self._harness._installed_version = installed


class _Gateway(PlacementGateway):
    """Starts of one harness whose engines report *version*."""

    def __init__(self, backend: str, version: str, installed: str = "") -> None:
        super().__init__()
        self.backend, self.version, self.installed = backend, version, installed

    async def _spawn(self) -> StandInEngine:
        return _Engine(next(self._pids), self.backend, self.version, self.installed)

    async def share(self, n: int):
        """Chat *n*'s place on a shared engine, or the code that refused it one."""
        provider = SessionPlacementProvider(f"dashboard:chat-{n}-1790000000")
        provider._client.backend = self.backend
        return await self.resolve(provider) or provider._join_refusal

    async def chat(self, n: int):
        """Chat *n*'s share and engine, or its refusal and ``None``."""
        share = await self.share(n)
        if isinstance(share, str):
            return share, None
        with patch.object(chat_share, "record_refused", self.refused):
            return share, await self.place(share)


@pytest.fixture
def shared_era(monkeypatch, runtime_fabric_on):
    """Every chat signed in as one account, with every harness switched on, on a fresh table."""
    monkeypatch.setattr(chat_share, "_self_signed_era", lambda *_a: "era-1")
    monkeypatch.setattr(chat_share, "chat_runtime_sharing_harness_enabled", lambda *_a: True)
    ro._reset_for_tests()
    yield
    ro._reset_for_tests()


def _dotted(version: tuple[int, int, int]) -> str:
    return ".".join(map(str, version))


def _older(version: tuple[int, int, int]) -> str:
    major, minor, patch = version
    return _dotted((major, minor, patch - 1) if patch else (major, minor - 1, 99))


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", sorted(CHAT_SHARING_MIN_VERSIONS))
async def test_rf_row_143_chats_at_the_recorded_release_share_an_engine(backend, shared_era):
    floor = _dotted(CHAT_SHARING_MIN_VERSIONS[backend])
    gateway = _Gateway(backend, "0.0.1" if backend == ACP_BACKEND_DEEPSEEK else floor, floor)
    _, first = await gateway.chat(1)
    share, second = await gateway.chat(2)
    assert first is second and share.joined
    gateway.refused.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("unknown", [False, True])
@pytest.mark.parametrize("backend", sorted(CHAT_SHARING_MIN_VERSIONS))
async def test_rf_row_143_a_release_below_the_floor_or_none_founds_its_own_engine(
    backend, unknown, shared_era, monkeypatch
):
    version = "" if unknown else _older(CHAT_SHARING_MIN_VERSIONS[backend])
    gateway = _Gateway(backend, version, version)
    clock = SimpleNamespace(now=1_000.0)
    monkeypatch.setattr(
        chat_runtime_sharing_fabric, "time", SimpleNamespace(monotonic=lambda: clock.now)
    )
    share, first = await gateway.chat(1)
    # The chat that found out keeps the engine it started, and nobody joins it.
    assert first.alive and not share.joined and first.chat_joinable is False
    gateway.refused.assert_called_once_with("harness_below_recorded_floor", backend=backend)
    # The next ones are refused before a spawn, so they start as main's do.
    assert await gateway.chat(2) == ("harness_below_recorded_floor", None)
    clock.now += chat_runtime_sharing_fabric.BELOW_FLOOR_SECS
    # Later one start asks the process again: an upgrade shares.
    gateway.version = gateway.installed = _dotted(CHAT_SHARING_MIN_VERSIONS[backend])
    _, third = await gateway.chat(3)
    share, fourth = await gateway.chat(4)
    assert third is fourth and share.joined and third is not first


@pytest.mark.asyncio
async def test_rf_row_143_chats_waiting_on_a_launch_do_not_join_a_low_release(
    shared_era, monkeypatch
):
    gateway = _Gateway(ACP_BACKEND_GOOSE, "1.50.1")
    gate = asyncio.Event()
    spawn = gateway._spawn

    async def held():
        await gate.wait()
        return await spawn()

    shares = [await gateway.share(n) for n in (1, 2, 3)]
    # One patch round the three starts: each start entering and leaving its own would
    # restore them out of order and leave one behind.
    placement = chat_share_fabric.ChatSharePlacement
    monkeypatch.setattr(placement, "_read_confirmation", _holds)
    monkeypatch.setattr(chat_share_fabric, "_refuses_native_subagents", _native_never)
    monkeypatch.setattr("kiro_crew.agent.require_fork_governance", lambda *_a: None)
    monkeypatch.setattr(chat_share, "record_refused", gateway.refused)
    chats = [asyncio.ensure_future(share.place(held)) for share in shares]
    while len(ro.table()._foundings) == 0 or len(ro.table()._foundings[0].sessions) < 3:
        await asyncio.sleep(0)
    gate.set()
    engines = await asyncio.gather(*chats)
    assert len({engine.pid for engine in engines}) == 3


def test_rf_row_143_only_deepseek_reads_its_release_off_disk():
    for backend in sorted(CHAT_SHARING_MIN_VERSIONS):
        harness = harness_for(backend)
        disk = backend == ACP_BACKEND_DEEPSEEK
        assert harness.chat_sharing_version("9.9.9") == ("" if disk else "9.9.9")


# ── Rows 97, 98, 142: a second harness on the HTTP front ───────────────────────────

#: What a harness needs recorded before gatewayd serves it Crew's servers over HTTP, as
#: ``{backend: {recording: where it is}}``. A stub process gives all three today.
HTTP_FRONT_NEEDS = (
    "rule_frames: the frames that carry the organization's sandbox rule for a session, which "
    "mcp_gateway.http_rule reads (row 97)",
    "headers_off_disk: a fake credential in an http element's headers is found in no argv, "
    "config directory or log of the harness (row 98)",
    "tool_annotations: a tool that says readOnlyHint still asks session/request_permission, or "
    "the front drops the annotation as the stub does (row 142)",
)
#: KAS speaks the Kiro frames the rule table reads, keeps an http element's headers in
#: memory, and asks through Crew's own gate whatever a tool says of itself.
HTTP_FRONT_RECORDED = {ACP_BACKEND_KAS: HTTP_FRONT_NEEDS}


def _http_front_missing(members: frozenset[str]) -> dict[str, list[str]]:
    return {
        backend: missing
        for backend in sorted(members)
        if (
            missing := [
                n for n in HTTP_FRONT_NEEDS if n not in HTTP_FRONT_RECORDED.get(backend, ())
            ]
        )
    }


def test_rf_row_97_98_142_a_second_http_front_harness_needs_three_recordings():
    missing = _http_front_missing(ACP_BACKENDS_HTTP_CREW_MCP)
    assert not missing, (
        "a harness joined ACP_BACKENDS_HTTP_CREW_MCP without these recordings; make each, then "
        f"add its row to HTTP_FRONT_RECORDED: {missing}"
    )
    added = _http_front_missing(ACP_BACKENDS_HTTP_CREW_MCP | {ACP_BACKEND_CODEX})
    assert added == {ACP_BACKEND_CODEX: list(HTTP_FRONT_NEEDS)}


# ── Rows 110, 144: a new row in main's sharing set ─────────────────────────────────


def test_rf_row_110_144_a_new_sharing_harness_needs_no_exception_entry(monkeypatch):
    for module in (chat_runtime_sharing, chat_runtime_sharing_fabric):
        monkeypatch.setattr(
            module, "ACP_BACKENDS_CHAT_RUNTIME_SHARING", ACP_BACKENDS_CHAT_RUNTIME_SHARING | {NEW}
        )
    if not runtime_fabric_on():
        assert _ask(NEW) == ""
        return
    codes = {row.code for row in JOIN_REFUSALS}
    assert _ask(NEW) == "same_name_mcp_unrecorded" and _ask(NEW) in codes
    monkeypatch.setattr(
        chat_runtime_sharing_fabric,
        "ACP_BACKENDS_SAME_NAME_MCP_PER_SESSION",
        ACP_BACKENDS_SAME_NAME_MCP_PER_SESSION | {NEW},
    )
    assert _ask(NEW) == "harness_version_unrecorded" and _ask(NEW) in codes
    monkeypatch.setattr(
        chat_runtime_sharing_fabric,
        "CHAT_SHARING_MIN_VERSIONS",
        {**CHAT_SHARING_MIN_VERSIONS, NEW: (1, 0, 0)},
    )
    assert (_ask(NEW), _ask(NEW, UNATTENDED["cron"])) == ("", "origin_not_dashboard")


def test_rf_row_110_144_every_recorded_harness_shares_today():
    """The recordings name no harness that shares no chats, and each floor is a full release."""
    recorded = (
        ACP_BACKENDS_SAME_NAME_MCP_PER_SESSION
        | ACP_BACKENDS_SHARED_UNATTENDED_SESSIONS
        | set(CHAT_SHARING_MIN_VERSIONS)
    )
    assert recorded <= ACP_BACKENDS_CHAT_RUNTIME_SHARING
    assert all(len(floor) == 3 for floor in CHAT_SHARING_MIN_VERSIONS.values())
    assert set(CHAT_SHARING_MIN_VERSIONS) == {
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_GOOSE,
    }
    assert backends.CHAT_SHARING_MIN_VERSIONS is CHAT_SHARING_MIN_VERSIONS

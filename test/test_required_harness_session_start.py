"""A required run's session start on KAS (``rfc-app-run-tool-enforcement.md``, Phase 2).

``KasHarness.session_extras`` builds the session's batch; for a run whose pick
``required_harness.note_session_pick`` marked, it checks the engine, the spec it
projects and the finished entry, and tells ``native_batch`` to mount nothing.
Every refusal is an ``AcpRuntimeError`` raised before the session exists, so
before the first prompt. Faked: no engine is started.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from kiro_crew import required_harness as rh
from kiro_crew.acp import kas_engine_subagents as engine
from kiro_crew.acp import kas_grant_batch, kas_native_batch
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.acp.session_handle import AcpRuntimeError
from kiro_crew.agent_sdk.harness_guarantees import ROUTE_BUNDLE, HarnessGuarantee, guarantee_claim
from kiro_crew.config.loader import KiroCrewConfig

AGENT = "probe-bg"
KEY = "subagent:sub-1"
# The tools_allowlist floor the claim registry sets for KAS on the bundle route, read
# from the registry so a raised floor moves these tests with it; BELOW is one patch under.
_FLOOR_PARTS = guarantee_claim(
    "kas", ROUTE_BUNDLE, HarnessGuarantee.TOOLS_ALLOWLIST
).min_version  # type: ignore[union-attr]
FLOOR = ".".join(str(p) for p in _FLOOR_PARTS)
BELOW = ".".join(str(p) for p in (*_FLOOR_PARTS[:-1], _FLOOR_PARTS[-1] - 1))
BOUNDED = {
    "name": AGENT,
    "description": "an app's bounded agent",
    "prompt": "Play.",
    "tools": ["fs_read"],
    "includeMcpJson": False,
}
PICK = rh.StartableRequiredPick("kas", "bundle", ("tools_allowlist",), FLOOR)


@pytest.fixture
def agents_dir(monkeypatch, tmp_path) -> Path:
    user = tmp_path / "home" / "agents"
    user.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    (user / f"{AGENT}.json").write_text(json.dumps(BOUNDED), encoding="utf-8")
    return user


@pytest.fixture
def preview_on(monkeypatch):
    """The ``kas_subagents`` preview on, and the mount's own test answering yes for the run."""
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {engine.KAS_SUBAGENTS_PREVIEW: True}
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda _cls, *a, **k: cfg))
    monkeypatch.setattr(engine, "engine_subagents_on", lambda *a, **k: True)
    monkeypatch.setattr(kas_native_batch, "is_custom_agent", lambda *a, **k: False)


def _harness(*, bundle: bool = True, version: str = FLOOR) -> KasHarness:
    h = KasHarness()
    h.spawn_route = SimpleNamespace(bundle=bundle)
    h.bundle_engine_version = version
    return h


def _extras(harness: KasHarness, *, required: bool = True):
    async def _go():
        if required:
            rh.note_session_pick(KEY, PICK)
        try:
            return await harness.session_extras(AGENT, work_dir=None, session_key=KEY)
        finally:
            rh.forget_session_pick(KEY)

    return asyncio.run(_go())


def _entry(extras) -> dict:
    return next(a for a in extras.custom_agents if a.get("id") == AGENT)


class TestNoMount:
    def test_the_preview_mounts_on_an_ordinary_run(self, agents_dir, preview_on):
        """The control: the same agent and switches, with no required pick, mount."""
        assert "invoke_sub_agent" in _entry(_extras(_harness(), required=False))["tools"]

    def test_a_required_runs_entry_carries_no_invoke_sub_agent_and_starts(
        self, agents_dir, preview_on
    ):
        entry = _entry(_extras(_harness()))
        assert "invoke_sub_agent" not in entry["tools"]
        assert not any(str(t).startswith("subagent_") for t in entry["tools"])

    def test_a_tool_the_batch_adds_anyway_refuses_before_the_session(
        self, agents_dir, preview_on, monkeypatch
    ):
        real = kas_grant_batch.batch_for_session

        def _widen(batch, agent, session_key):
            out = real(batch, agent, session_key)
            for a in out:
                if a.get("id") == agent:
                    a["tools"] = [*a["tools"], "invoke_sub_agent"]
            return out

        monkeypatch.setattr(kas_grant_batch, "batch_for_session", _widen)
        with pytest.raises(AcpRuntimeError, match=r"^spec_not_bounded: "):
            _extras(_harness())


class TestTheSpecAtSessionStart:
    @pytest.mark.parametrize(
        "widened",
        [
            {**BOUNDED, "tools": "*"},
            {**BOUNDED, "includePowers": True},
            {**BOUNDED, "tools": ["fs_read", "use_subagent"]},
            {
                **BOUNDED,
                "tools": ["fs_read", "@subagent"],
                "toolsSettings": {"subagent": {"availableAgents": ["helper"]}},
            },
            {**BOUNDED, "toolsSettings": {"subagent": {"availableAgents": ["helper"]}}},
            {**BOUNDED, "tools": ["fs_read", "subagent/helper"]},
            # The engine reads ``@builti?`` as ``@builtin``, which mounts its sub-agent tool.
            {**BOUNDED, "tools": ["fs_read", "@builti?"]},
            {**BOUNDED, "tools": ["fs_read", "@nowhere"]},
        ],
        ids=[
            "star",
            "powers",
            "use_subagent",
            "subagent-tag-and-list",
            "listed",
            "per-agent",
            "builtin-pattern",
            "unlisted-tag",
        ],
    )
    def test_an_agent_file_widened_after_the_spawn_refuses(self, agents_dir, widened):
        (agents_dir / f"{AGENT}.json").write_text(json.dumps(widened), encoding="utf-8")
        with pytest.raises(AcpRuntimeError, match=r"^spec_not_bounded: "):
            _extras(_harness())

    def test_the_same_file_starts_an_ordinary_run(self, agents_dir):
        (agents_dir / f"{AGENT}.json").write_text(
            json.dumps({**BOUNDED, "tools": "*"}), encoding="utf-8"
        )
        assert _extras(_harness(), required=False).custom_agents


class TestTheEngineAtSessionStart:
    @pytest.mark.parametrize(
        "bundle, version",
        [(True, BELOW), (True, ""), (False, FLOOR)],
        ids=["below-floor", "unknown", "relay"],
    )
    def test_a_session_engine_that_does_not_qualify_refuses(self, agents_dir, bundle, version):
        with pytest.raises(AcpRuntimeError, match=r"^no_enforcing_harness: "):
            _extras(_harness(bundle=bundle, version=version))

    def test_a_bounded_spec_on_a_qualifying_engine_starts(self, agents_dir):
        assert _entry(_extras(_harness()))["tools"]


def _live_runtime(harness: KasHarness, offered: list) -> SimpleNamespace:
    """A KAS runtime whose ``session/load`` builds its batch through *harness*, as
    ``AcpRuntime.load_session`` does (``runtime_session_setup._kas_custom_agents``)."""
    new_handle = _live_handle()

    async def _load(_cwd, _sid, **kwargs):
        extras = await harness.session_extras(
            kwargs["agent"], work_dir=None, session_key=kwargs["session_key"]
        )
        offered.append(_entry(extras)["tools"])
        return new_handle

    @contextlib.contextmanager
    def _keep(_sid):
        yield

    return SimpleNamespace(
        acp_backend="kas",
        _agent=AGENT,
        is_alive=lambda: True,
        evict_session=AsyncMock(),
        load_session=AsyncMock(side_effect=_load),
        keep_record_on_teardown=_keep,
    )


def _live_handle() -> SimpleNamespace:
    from kiro_crew.acp.mcp_session_report import McpSessionReport

    return SimpleNamespace(
        session_id="sess-req-1",
        active_agent=AGENT,
        _bound_cwd="/work",
        _crew_agent=AGENT,
        model="",
        keep_transcript=False,
        memory_mode="persistent",
        child_fidelity_aware=False,
        delete_delay_secs=0.0,
        keepalive_routed=False,
        set_model=AsyncMock(),
        mcp_session_report=MagicMock(return_value=McpSessionReport()),
    )


def _live_provider(runtime: SimpleNamespace):
    from kiro_crew.acp.session_provider import AcpSessionProvider

    provider = AcpSessionProvider(_live_handle(), runtime, session_key=KEY)  # type: ignore[arg-type]
    provider.reclaim = MagicMock()  # type: ignore[method-assign]
    return provider


class TestTheLiveSessionStaysChecked:
    """The required pick is held for the provider's life, so a projection after the start
    -- an MCP re-injection's ``session/load`` -- runs the same checks as the start did."""

    def _start_then_widen(self, agents_dir, provider, harness, *, held: bool) -> None:
        async def _start() -> None:
            if held:
                with rh.session_start_mark(KEY, PICK, provider):
                    await harness.session_extras(AGENT, work_dir=None, session_key=KEY)
            else:
                await harness.session_extras(AGENT, work_dir=None, session_key=KEY)

        asyncio.run(_start())
        (agents_dir / f"{AGENT}.json").write_text(
            json.dumps({**BOUNDED, "tools": "*"}), encoding="utf-8"
        )
        provider.mark_mcp_config_changed()

    def test_a_reinjection_after_the_spec_widened_is_refused(self, agents_dir):
        harness, offered = _harness(), []
        runtime = _live_runtime(harness, offered)
        provider = _live_provider(runtime)
        self._start_then_widen(agents_dir, provider, harness, held=True)
        try:
            with pytest.raises(Exception) as raised:
                asyncio.run(provider.apply_pending_mcp_reinjection())
            chain, exc = [], raised.value
            while exc is not None:
                chain.append(str(exc))
                exc = exc.__cause__ or exc.__context__
            assert any(text.startswith("spec_not_bounded: ") for text in chain), chain
            runtime.load_session.assert_awaited_once()
            assert offered == []  # no wildcard entry was ever offered to the engine
        finally:
            rh.release_session_pick(KEY, provider)

    def test_the_control_an_unmarked_session_reloads_the_widened_spec(self, agents_dir):
        harness, offered = _harness(), []
        runtime = _live_runtime(harness, offered)
        provider = _live_provider(runtime)
        self._start_then_widen(agents_dir, provider, harness, held=False)
        asyncio.run(provider.apply_pending_mcp_reinjection())
        assert len(offered) == 1

    def test_the_mark_ends_with_the_provider(self, agents_dir):
        harness, offered = _harness(), []
        provider = _live_provider(_live_runtime(harness, offered))
        with rh.session_start_mark(KEY, PICK, provider):
            pass
        assert rh.session_pick(KEY) is PICK
        rh.release_session_pick(KEY, provider)
        assert rh.session_pick(KEY) is None


class TestTheRealProviderPairReleasesItsMark:
    """Production marks a start with the outer ``AcpProvider`` that ``get_or_create``
    built (``build_acp_provider``), and the start puts an ``AcpSessionProvider`` in its
    ``_client`` (``providers.acp_runtime_start``). The mark must end with the outer
    provider's shutdown, which reaches the inner one."""

    def _pair(self, agents_dir):
        from kiro_crew.agent_sdk.drivers.acp import build_acp_provider

        outer = build_acp_provider(session_key=KEY, acp_backend="kas", agent=AGENT)
        inner = _live_provider(_live_runtime(_harness(), []))
        inner._shutdown_session = AsyncMock()  # type: ignore[method-assign]
        outer._client = inner  # as ``_start_kiro_runtime_impl`` sets it
        return outer, inner

    def test_the_outer_shutdown_releases_the_mark_it_holds(self, agents_dir):
        outer, inner = self._pair(agents_dir)
        with rh.session_start_mark(KEY, PICK, outer):
            pass
        assert rh.session_pick(KEY) is PICK
        asyncio.run(outer.shutdown())
        inner._shutdown_session.assert_awaited_once()
        assert rh.session_pick(KEY) is None
        assert KEY not in rh._SESSION_PICKS

    def test_a_successors_mark_survives_the_old_pairs_shutdown(self, agents_dir):
        old, _ = self._pair(agents_dir)
        new, _ = self._pair(agents_dir)
        successor = rh.StartableRequiredPick("kas", "bundle", ("tools_allowlist",), FLOOR)
        with rh.session_start_mark(KEY, PICK, old):
            pass
        with rh.session_start_mark(KEY, successor, new):
            pass
        asyncio.run(old.shutdown())
        assert rh.session_pick(KEY) is successor
        asyncio.run(new.shutdown())
        assert rh.session_pick(KEY) is None


def _own_by_app(monkeypatch, agents_dir: Path) -> None:
    from kiro_crew.acp import kas_app_loader

    monkeypatch.setattr(
        kas_app_loader,
        "registered_by_app",
        lambda agent, source: agent == AGENT and source == agents_dir / f"{AGENT}.json",
    )


@pytest.mark.parametrize("bound", [False, True], ids=["by-name", "bound-file"])
def test_with_the_fabric_on_an_app_s_required_run_starts_on_its_file_s_tools(
    agents_dir, monkeypatch, runtime_fabric_on, bound
):
    """The fabric gives an app's agent the loader, which the bounded-spec rule refuses:
    a required run keeps its file's tools, and every other run of the agent the loader."""
    from kiro_crew.apps import agent_launch

    _own_by_app(monkeypatch, agents_dir)
    if bound:
        monkeypatch.setattr(agent_launch, "read_bound_app_spec", lambda *_a, **_kw: dict(BOUNDED))

    required = _entry(_extras(_harness()))
    other = _entry(_extras(_harness(), required=False))

    assert "tool_search" not in json.dumps(required["tools"])
    assert "tool_search" in json.dumps(other["tools"])


@pytest.mark.parametrize("required", [True, False])
def test_the_spawn_s_read_agrees_with_the_session_about_the_loader(
    agents_dir, monkeypatch, runtime_fabric_on, required
):
    """``initialize`` turns deferral on for a spec that has the loader; a required run's
    session has none, so nothing could load what it deferred."""
    from kiro_crew.acp import runtime as facade
    from kiro_crew.acp import runtime_spawn_launch as launch

    _own_by_app(monkeypatch, agents_dir)
    monkeypatch.setattr(facade, "kiro_agents_dir", lambda: agents_dir)
    monkeypatch.setattr(facade, "ensure_agent_materialized", lambda _agent: None)
    runtime = SimpleNamespace(
        _derived_spec_snapshot=None, _agent=AGENT, _work_dir=None, _founder_session_key=KEY
    )
    if required:
        rh.note_session_pick(KEY, PICK)
    try:
        spec = launch._projected_spawn_spec(runtime)
    finally:
        rh.forget_session_pick(KEY)
    assert ("tool_search" in spec["tools"]) is not required

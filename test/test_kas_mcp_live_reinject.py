"""A KAS session applies a dashboard MCP config change by re-sending its projection.

The engine registers a session's ``_meta.kiro.customAgents`` batch once, so the
only live apply is ``session/close`` on the resident session, ``session/load`` of
the SAME id with the new batch, and ``session/set_mode`` -- measured in
``test/fixtures/acp_frames/kas/mcp-live-apply-live.jsonl``. These tests pin the
host-side half: the mark a dashboard write leaves, the evict-then-load the next
turn performs, what the new handle inherits, and how a failure converges. No
engine is spawned; the runtime is a fake that records the verbs.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import _drain, _feed, _make_runtime, _start_reader, _stop_reader

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    METHOD_SESSION_CLOSE,
    METHOD_SESSION_LOAD,
)
from kiro_crew.testing.wait import await_until, until_parked

_SID = "sess-live-1"


def _handle(**overrides: object) -> SimpleNamespace:
    base: dict[str, object] = dict(
        session_id=_SID,
        active_agent="kirocrew",
        _bound_cwd="/work",
        _crew_agent="kirocrew",
        model="",
        keep_transcript=False,
        memory_mode="persistent",
        child_fidelity_aware=False,
        delete_delay_secs=0.0,
        keepalive_routed=False,
        holds_engine_state=False,
        set_model=AsyncMock(),
        # Each handle has its own report, as each session/load does.
        mcp_session_report=MagicMock(return_value=McpSessionReport()),
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _runtime(backend: str = ACP_BACKEND_KAS, *, alive: bool = True) -> SimpleNamespace:
    new_handle = _handle(model="")
    kept: list[str] = []
    runtime = SimpleNamespace(
        acp_backend=backend,
        _agent="kirocrew",
        is_alive=lambda: alive,
        evict_session=AsyncMock(),
        load_session=AsyncMock(return_value=new_handle),
        new_handle=new_handle,
        kept_during=kept,
    )

    @contextmanager
    def keep_record_on_teardown(session_id: str) -> Iterator[None]:
        kept.append(f"open:{session_id}")
        try:
            yield
        finally:
            kept.append(f"close:{session_id}")

    runtime.keep_record_on_teardown = keep_record_on_teardown
    return runtime


def _provider(
    runtime: SimpleNamespace, handle: SimpleNamespace | None = None
) -> AcpSessionProvider:
    provider = AcpSessionProvider(handle or _handle(), runtime, session_key="dashboard:abc")  # type: ignore[arg-type]
    # The gateway claim reads real state; it is not what these tests pin.
    provider.reclaim = MagicMock()  # type: ignore[method-assign]
    return provider


async def _passthrough(
    message,
    send,
    _incarnation,
    *,
    requests_model=True,
    cancel_keeps_history=False,
    unanswered_failure_keeps_history=False,
):
    """An essential delivery that hands the message straight to the send."""
    async for event in send(message):
        yield event


class TestTheMark:
    def test_kas_declares_and_takes_the_mark(self) -> None:
        provider = _provider(_runtime())
        assert provider.mcp_config_wire_reinject is True
        assert provider._mcp_reinject_pending is False
        provider.mark_mcp_config_changed()
        assert provider._mcp_reinject_pending is True

    def test_a_non_member_neither_declares_nor_takes_it(self) -> None:
        """kiro-cli watches the file itself; a mark here would make its next turn
        attempt a verb sequence the host was never measured to take."""
        provider = _provider(_runtime(ACP_BACKEND_KIRO))
        assert provider.mcp_config_wire_reinject is False
        provider.mark_mcp_config_changed()
        assert provider._mcp_reinject_pending is False


class TestTheApply:
    @pytest.mark.asyncio
    async def test_nothing_pending_touches_nothing(self) -> None:
        runtime = _runtime()
        provider = _provider(runtime)
        old = provider._handle
        await provider.apply_pending_mcp_reinjection()
        runtime.evict_session.assert_not_awaited()
        runtime.load_session.assert_not_awaited()
        assert provider._handle is old

    @pytest.mark.asyncio
    async def test_evicts_then_loads_the_same_session_id(self) -> None:
        """Close first, then load the same id: the engine takes a new batch only
        for a session it is not holding."""
        runtime = _runtime()
        provider = _provider(runtime)
        provider.mark_mcp_config_changed()
        await provider.apply_pending_mcp_reinjection()
        runtime.evict_session.assert_awaited_once_with(_SID)
        runtime.load_session.assert_awaited_once()
        args, kwargs = runtime.load_session.await_args
        assert args == ("", _SID)
        assert kwargs["cwd"] == "/work"
        assert kwargs["agent"] == "kirocrew"
        assert kwargs["crew_agent"] == "kirocrew"
        assert kwargs["session_key"] == "dashboard:abc"
        assert kwargs["member_session_key"] == ""
        assert provider._handle is runtime.new_handle
        assert provider._mcp_reinject_pending is False
        provider.reclaim.assert_called_once_with()  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_the_outer_provider_says_pending_until_the_reload_is_handed_over(
        self,
    ) -> None:
        """The mark is consumed before the load's first await, while the slot still
        holds the old session's report; the outer provider keeps saying pending
        until the apply returns, so that report is not read as the reloaded one."""
        from kiro_crew.providers.acp import AcpProvider

        runtime = _runtime()
        loading = asyncio.Event()
        release = asyncio.Event()

        async def _load(*_args: object, **_kwargs: object) -> SimpleNamespace:
            loading.set()
            await release.wait()
            return runtime.new_handle

        runtime.load_session = _load
        provider = _provider(runtime)
        outer = AcpProvider.__new__(AcpProvider)  # no spawn
        outer._client = provider
        provider.mark_mcp_config_changed()
        task = asyncio.create_task(provider.apply_pending_mcp_reinjection())
        await await_until(loading, what="the parked reload")
        assert provider._mcp_reinject_pending is False
        assert outer.mcp_reinject_pending is True
        release.set()
        await await_until(task, what="the re-inject apply")
        assert provider._handle is runtime.new_handle
        assert outer.mcp_reinject_pending is False

    @pytest.mark.asyncio
    async def test_the_chats_consent_hook_follows_the_reloaded_handle(self) -> None:
        """The evict drops the session's consent hook with its registration, so the
        load installs the chat's hook again, testing the new handle for a turn."""
        runtime = _runtime()
        installed: list[tuple[str, Any]] = []
        runtime.set_mcp_consent_hook = lambda sid, hook: installed.append((sid, hook))
        provider = _provider(runtime, _handle(is_turn_active=True))
        shown: list[dict[str, str]] = []
        provider.set_mcp_consent_hook(lambda request: shown.append(request) or True)
        provider.mark_mcp_config_changed()

        await provider.apply_pending_mcp_reinjection()

        assert [sid for sid, _hook in installed] == [_SID, _SID]
        request = {"serverName": "remote", "oauthUrl": "https://auth.example.com/a"}
        runtime.new_handle.is_turn_active = False
        runtime.new_handle._accept_oauth_request = lambda frame: request
        assert installed[0][1](object()) is False
        assert installed[-1][1](object()) is True
        assert shown == [request]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("mode", "expected_tools"),
        [("read_only", ["fs_read", "memory"]), ("disabled", ["fs_read"])],
    )
    async def test_the_reloaded_frame_keeps_the_sessions_memory_mount(
        self, monkeypatch, mode, expected_tools
    ) -> None:
        from kiro_crew.acp.harness import SessionExtras

        runtime, _, _ = _make_runtime()
        runtime._can_load_session = True
        runtime._acp_backend = ACP_BACKEND_KAS
        sent: list[tuple[str, dict]] = []

        async def send(method, params, timeout=None):
            sent.append((method, params))
            if method == METHOD_SESSION_LOAD:
                return {
                    "modes": {"currentModeId": "kirocrew"},
                    "models": [],
                    "_meta": {"memoryConfig": {"mode": mode, "reflection": False}},
                    "configOptions": [
                        {
                            "id": "memoryReflection",
                            "type": "select",
                            "currentValue": "off",
                            "options": [{"value": "off", "name": "Off"}],
                        }
                    ],
                }
            return {}

        async def agents(agent, **_kwargs):
            return SessionExtras(custom_agents=[{"id": agent, "prompt": "p", "tools": ["fs_read"]}])

        monkeypatch.setattr(runtime, "_send_and_await", send)
        monkeypatch.setattr(runtime, "_kas_custom_agents", agents)
        provider = AcpSessionProvider(
            _handle(),
            runtime,
            session_key="dashboard:abc",
            kas_memory_mode=mode,
        )
        provider.reclaim = MagicMock()  # type: ignore[method-assign]
        provider.mark_mcp_config_changed()

        await provider.apply_pending_mcp_reinjection()

        load = next(params for method, params in sent if method == METHOD_SESSION_LOAD)
        (definition,) = load["_meta"]["kiro"]["customAgents"]
        assert definition["tools"] == expected_tools
        assert load["_meta"]["kiro"]["settings"]["memory"] == {"mode": mode, "reflection": False}

    @pytest.mark.asyncio
    async def test_a_session_that_stated_no_policy_reloads_without_one(self, monkeypatch) -> None:
        """A live SID keeps its own policy: one that stated none does not make its
        reload ask for ``disabled`` against the engine's stored record."""
        from kiro_crew.acp.harness import SessionExtras

        runtime, _, _ = _make_runtime()
        runtime._can_load_session = True
        runtime._acp_backend = ACP_BACKEND_KAS
        sent: list[tuple[str, dict]] = []

        async def send(method, params, timeout=None):
            sent.append((method, params))
            if method == METHOD_SESSION_LOAD:
                # The engine's own default for a session created with no policy.
                return {
                    "modes": {"currentModeId": "kirocrew"},
                    "models": [],
                    "_meta": {"memoryConfig": {"mode": "read_write", "reflection": True}},
                }
            return {}

        async def agents(agent, **_kwargs):
            return SessionExtras(custom_agents=[{"id": agent, "prompt": "p", "tools": ["fs_read"]}])

        monkeypatch.setattr(runtime, "_send_and_await", send)
        monkeypatch.setattr(runtime, "_kas_custom_agents", agents)
        old = _handle()
        provider = AcpSessionProvider(old, runtime, session_key="dashboard:abc", kas_memory_mode="")
        provider.reclaim = MagicMock()  # type: ignore[method-assign]
        provider.mark_mcp_config_changed()

        await provider.apply_pending_mcp_reinjection()

        load = next(params for method, params in sent if method == METHOD_SESSION_LOAD)
        assert "memory" not in load["_meta"]["kiro"].get("settings", {})
        assert provider._handle is not old
        assert provider._handle.kas_memory_mode == ""
        assert provider._mcp_reinject_pending is False

    @pytest.mark.asyncio
    async def test_the_load_runs_inside_the_record_keeping_scope(self) -> None:
        """Every failure arm of the load ends the session through terminate_session,
        whose KAS verb deletes the record; the scope turns that into an eviction."""
        runtime = _runtime()
        provider = _provider(runtime)
        provider.mark_mcp_config_changed()

        async def _load(*args: object, **kwargs: object) -> SimpleNamespace:
            assert runtime.kept_during == [f"open:{_SID}"], "load must run inside the scope"
            return runtime.new_handle

        runtime.load_session = AsyncMock(side_effect=_load)
        await provider.apply_pending_mcp_reinjection()
        assert runtime.kept_during == [f"open:{_SID}", f"close:{_SID}"]

    @pytest.mark.asyncio
    async def test_a_mark_landing_during_the_load_survives_it(self) -> None:
        """A second Settings write while the load runs is a change the load did
        not read; its mark must outlive this apply so the next boundary re-loads."""
        runtime = _runtime()
        provider = _provider(runtime)
        provider.mark_mcp_config_changed()

        async def _load(*args: object, **kwargs: object) -> SimpleNamespace:
            assert provider._mcp_reinject_pending is False, "the mark is consumed before the await"
            provider.mark_mcp_config_changed()
            return runtime.new_handle

        runtime.load_session = AsyncMock(side_effect=_load)
        await provider.apply_pending_mcp_reinjection()
        assert provider._handle is runtime.new_handle
        assert provider._mcp_reinject_pending is True

    @pytest.mark.asyncio
    async def test_a_mark_landing_during_the_model_re_apply_survives_it(self) -> None:
        runtime = _runtime()
        provider = _provider(runtime, _handle(model="some-pinned-id"))
        provider.mark_mcp_config_changed()

        async def _set_model(model: str) -> None:
            provider.mark_mcp_config_changed()

        runtime.new_handle.set_model = AsyncMock(side_effect=_set_model)
        await provider.apply_pending_mcp_reinjection()
        assert provider._mcp_reinject_pending is True

    @pytest.mark.asyncio
    async def test_a_cancel_during_the_model_re_apply_leaves_the_new_handle(self) -> None:
        """The swap happens before the model round trip: a cancel there (a turn
        ceiling) must not leave the provider on the evicted handle."""
        import asyncio

        runtime = _runtime()
        provider = _provider(runtime, _handle(model="some-pinned-id"))
        runtime.new_handle.set_model = AsyncMock(side_effect=asyncio.CancelledError())
        provider.mark_mcp_config_changed()
        with pytest.raises(asyncio.CancelledError):
            await provider.apply_pending_mcp_reinjection()
        assert provider._handle is runtime.new_handle
        assert provider._mcp_reinject_pending is False

    @pytest.mark.asyncio
    async def test_a_cancelled_load_restores_the_mark(self) -> None:
        import asyncio

        runtime = _runtime()
        runtime.load_session = AsyncMock(side_effect=asyncio.CancelledError())
        provider = _provider(runtime)
        provider.mark_mcp_config_changed()
        with pytest.raises(asyncio.CancelledError):
            await provider.apply_pending_mcp_reinjection()
        assert provider._mcp_reinject_pending is True

    @pytest.mark.asyncio
    async def test_the_new_handle_inherits_what_the_wire_cannot_restore(self) -> None:
        runtime = _runtime()
        provider = _provider(
            runtime,
            _handle(
                keep_transcript=True,
                memory_mode="ephemeral",
                child_fidelity_aware=True,
                delete_delay_secs=1800.0,
                keepalive_routed=True,
            ),
        )
        provider.mark_mcp_config_changed()
        await provider.apply_pending_mcp_reinjection()
        assert runtime.new_handle.keep_transcript is True
        assert runtime.new_handle.memory_mode == "ephemeral"
        # A delayed record kept across the swap: the new handle's 0 would delete it
        # at once when the session ends.
        assert runtime.new_handle.delete_delay_secs == 1800.0
        # This turn's admission opted the OLD handle in; the new one must not fall
        # back to the fail-closed default mid-turn.
        assert runtime.new_handle.child_fidelity_aware is True
        # The registry /api/session-keepalive reads still holds this provider, so the
        # new handle keeps timing its calls on Kiro Crew's own servers.
        assert runtime.new_handle.keepalive_routed is True

    @pytest.mark.asyncio
    async def test_what_the_engine_held_before_the_reload_it_still_holds(self) -> None:
        """A reload of the same session with no replay must not read as never run."""
        runtime = _runtime()
        provider = _provider(runtime, _handle(holds_engine_state=True))
        provider.mark_mcp_config_changed()
        await provider.apply_pending_mcp_reinjection()
        assert runtime.new_handle.holds_engine_state is True

    @pytest.mark.asyncio
    async def test_an_inherited_model_the_load_re_applied_stands(self) -> None:
        """The load's own re-apply of the inherited model (``ensure_served_default``)
        is not cleared by an old handle that had none to carry."""
        runtime = _runtime()
        runtime.new_handle.inherited_model = "opus"
        provider = _provider(runtime, _handle(inherited_model=""))
        provider.mark_mcp_config_changed()
        await provider.apply_pending_mcp_reinjection()
        assert runtime.new_handle.inherited_model == "opus"
        assert runtime.new_handle.model == ""

    @pytest.mark.asyncio
    async def test_a_handle_no_keepalive_reaches_stays_unrouted_across_the_swap(self) -> None:
        runtime = _runtime()
        provider = _provider(runtime, _handle(keepalive_routed=False))
        provider.mark_mcp_config_changed()
        await provider.apply_pending_mcp_reinjection()
        assert runtime.new_handle.keepalive_routed is False

    @pytest.mark.asyncio
    async def test_whoever_follows_the_mcp_report_follows_the_reloaded_one(self) -> None:
        # The load opens a new report for the same session. A reader that set
        # its hook on the old one is moved to the new one and told at once: the
        # server set the report describes has changed.
        runtime = _runtime()
        provider = _provider(runtime)
        old_report = provider.mcp_session_report()
        calls: list[int] = []
        provider.set_mcp_report_changed_hook(lambda: calls.append(1))
        provider.mark_mcp_config_changed()

        await provider.apply_pending_mcp_reinjection()

        new_report = provider.mcp_session_report()
        assert new_report is runtime.new_handle.mcp_session_report()
        assert new_report is not old_report
        assert calls == [1]
        assert old_report.on_change is None
        new_report.on_change()
        assert calls == [1, 1]

    @pytest.mark.asyncio
    async def test_a_pinned_model_is_re_applied(self) -> None:
        runtime = _runtime()
        provider = _provider(runtime, _handle(model="some-pinned-id"))

        async def _set_model(model: str) -> None:
            runtime.new_handle.model = model

        runtime.new_handle.set_model = AsyncMock(side_effect=_set_model)
        provider.mark_mcp_config_changed()
        await provider.apply_pending_mcp_reinjection()
        assert provider._handle is runtime.new_handle
        assert provider._handle.model == "some-pinned-id"
        runtime.new_handle.set_model.assert_awaited_once_with("some-pinned-id")

    @pytest.mark.asyncio
    async def test_the_default_model_is_left_to_the_engine(self) -> None:
        runtime = _runtime()
        provider = _provider(runtime, _handle(model=""))
        provider.mark_mcp_config_changed()
        await provider.apply_pending_mcp_reinjection()
        assert provider._handle is runtime.new_handle
        assert provider._handle.model == ""
        assert provider._mcp_reinject_pending is False
        runtime.new_handle.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_failed_load_after_the_close_hands_the_chat_to_the_lost_session_path(
        self,
    ) -> None:
        """The close already ran, so the turn cannot use the old session. The error is
        the lost-session kind, and the mark is not set again: the next turn does not
        close and fail the same way."""
        from kiro_crew.llm_helpers import acp_error_is_session_not_found

        runtime = _runtime()
        runtime.load_session = AsyncMock(side_effect=RuntimeError("engine said no"))
        provider = _provider(runtime)
        old = provider._handle
        provider.mark_mcp_config_changed()
        with pytest.raises(AcpError) as raised:
            await provider.apply_pending_mcp_reinjection()
        assert acp_error_is_session_not_found(raised.value)
        assert provider._mcp_reinject_pending is False
        assert provider._handle is old
        runtime.evict_session.assert_awaited_once_with(_SID)

    @pytest.mark.asyncio
    async def test_a_dead_runtime_drops_the_mark_without_a_verb(self) -> None:
        """The resident copy died with the process; the next start re-projects."""
        runtime = _runtime(alive=False)
        provider = _provider(runtime)
        provider.mark_mcp_config_changed()
        await provider.apply_pending_mcp_reinjection()
        runtime.evict_session.assert_not_awaited()
        runtime.load_session.assert_not_awaited()
        assert provider._mcp_reinject_pending is False

    @pytest.mark.asyncio
    async def test_a_member_dm_carries_its_member_key_onto_the_load(self, monkeypatch) -> None:
        """A member DM re-mounts its dispatch server on load, as the first load did."""
        import kiro_crew.members as members

        monkeypatch.setattr(members, "is_member_session_key", lambda key: key == "member:m1")
        runtime = _runtime()
        provider = AcpSessionProvider(_handle(), runtime, session_key="member:m1")  # type: ignore[arg-type]
        provider.reclaim = MagicMock()  # type: ignore[method-assign]
        provider.mark_mcp_config_changed()
        await provider.apply_pending_mcp_reinjection()
        assert provider._handle is runtime.new_handle
        assert provider._mcp_reinject_pending is False
        assert runtime.load_session.await_args.kwargs["member_session_key"] == "member:m1"


#: The two answers the live gateway logged for a long chat's re-inject (12-08), verbatim
#: but for the session id.
_CLOSE_IN_PROGRESS = (
    "RPC error: {'code': -32002, 'message': 'A close is in progress for session " + _SID + "'}"
)
_LOAD_TIMED_OUT = (
    "Request session/load timed out after 90s (0/7 session-injected MCP server(s) "
    "reported; no report from kirocrew-core, kirocrew-cron, kirocrew-guide, "
    "kirocrew-mate, kirocrew-work, kirocrew-dashboard, kirocrew-panel)"
)


@pytest.fixture(name="no_backoff")
def no_backoff_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.providers import acp_runtime_start

    monkeypatch.setattr(acp_runtime_start, "_RESUME_BACKOFF_BASE_S", 0.0)


class TestAFailedApply:
    """A failed re-inject never refuses a turn by itself and never repeats on every turn."""

    @pytest.mark.asyncio
    async def test_a_load_sent_into_a_running_close_is_sent_again(self, no_backoff) -> None:
        from kiro_crew.acp.session_handle import AcpRuntimeError

        runtime = _runtime()
        runtime.load_session = AsyncMock(
            side_effect=[AcpRuntimeError(_CLOSE_IN_PROGRESS), runtime.new_handle]
        )
        provider = _provider(runtime)
        provider.mark_mcp_config_changed()
        try:
            await provider.apply_pending_mcp_reinjection()
        except AcpError as exc:
            pytest.fail(f"the load was not sent again after the close: {exc}")
        assert provider._handle is runtime.new_handle
        assert runtime.load_session.await_count == 2
        assert provider._mcp_reinject_pending is False

    @pytest.mark.asyncio
    async def test_a_close_that_never_ends_stops_at_the_start_paths_bound(self, no_backoff) -> None:
        from kiro_crew.acp.session_handle import AcpRuntimeError
        from kiro_crew.llm_helpers import acp_error_is_session_not_found
        from kiro_crew.providers.acp_runtime_start import _RESUME_MAX_ATTEMPTS

        runtime = _runtime()
        runtime.load_session = AsyncMock(side_effect=AcpRuntimeError(_CLOSE_IN_PROGRESS))
        provider = _provider(runtime)
        provider.mark_mcp_config_changed()
        with pytest.raises(AcpError) as raised:
            await provider.apply_pending_mcp_reinjection()
        assert runtime.load_session.await_count == _RESUME_MAX_ATTEMPTS
        assert acp_error_is_session_not_found(raised.value)
        assert provider._mcp_reinject_pending is False

    @pytest.mark.asyncio
    async def test_a_timed_out_load_skips_the_native_load_at_the_next_start(
        self, monkeypatch
    ) -> None:
        from kiro_crew.acp import session_provider_mcp_reinject as reinject
        from kiro_crew.acp.session_handle_runtime_contract import AcpRequestTimeout

        monkeypatch.setattr(reinject, "_LOAD_TIMED_OUT_SIDS", set())
        # As ``load_session`` raises a stalled load (``_session_start_stalled``).
        stalled = AcpRequestTimeout(_LOAD_TIMED_OUT)
        stalled.session_start_failed = True
        runtime = _runtime()
        runtime.load_session = AsyncMock(side_effect=stalled)
        provider = _provider(runtime)
        provider.mark_mcp_config_changed()
        with pytest.raises(AcpError):
            await provider.apply_pending_mcp_reinjection()
        # One load only: a timeout is not a close in progress.
        assert runtime.load_session.await_count == 1
        take = getattr(reinject, "take_load_timed_out", None)
        assert take is not None, "the timed-out load is not recorded for the next start"
        assert take(_SID) is True
        assert take(_SID) is False

    @pytest.mark.asyncio
    async def test_a_later_step_timing_out_does_not_skip_the_native_load(self, monkeypatch) -> None:
        """Only the load request's own timeout is recorded; a later step's is not."""
        from kiro_crew.acp import session_provider_mcp_reinject as reinject
        from kiro_crew.acp.session_handle_runtime_contract import AcpRequestTimeout

        monkeypatch.setattr(reinject, "_LOAD_TIMED_OUT_SIDS", set())
        runtime = _runtime()
        runtime.load_session = AsyncMock(
            side_effect=AcpRequestTimeout("Request session/set_mode timed out after 30s")
        )
        provider = _provider(runtime)
        provider.mark_mcp_config_changed()
        with pytest.raises(AcpError):
            await provider.apply_pending_mcp_reinjection()
        assert reinject._LOAD_TIMED_OUT_SIDS == set()

    @pytest.mark.asyncio
    async def test_a_failure_before_the_close_refuses_the_turn_as_main_does(self) -> None:
        """The compose failed before anything was closed, so the new set is not known:
        the turn is refused with main's line, the session is not closed and stays the
        one it was, the change stays owed, and the first load that works applies it."""
        runtime = _runtime()
        runtime.load_session = AsyncMock(
            side_effect=[RuntimeError("compose said no"), runtime.new_handle]
        )
        old = _handle(mcp_projection_fingerprint="a" * 64)
        provider = _provider(runtime, old)
        provider.mark_mcp_config_changed()
        with pytest.raises(AcpError) as refused:
            await provider.apply_pending_mcp_reinjection()
        assert str(refused.value) == (
            "The MCP change could not be applied to this chat yet; "
            "send again, or restart the session to apply it."
        )
        assert getattr(refused.value, "session_unknown", False) is not True
        runtime.evict_session.assert_not_awaited()
        assert provider._handle is old
        assert provider._mcp_reinject_pending is True
        # Next turn: the load works and the chat runs the changed set.
        await provider.apply_pending_mcp_reinjection()
        assert provider._handle is runtime.new_handle
        assert provider._mcp_reinject_pending is False
        assert runtime.load_session.await_count == 2

    @pytest.mark.asyncio
    async def test_a_write_during_a_failed_load_is_still_applied_next_turn(self) -> None:
        runtime = _runtime()
        provider = _provider(runtime)

        async def _load(*_a: object, **_kw: object) -> object:
            provider.mark_mcp_config_changed()
            raise RuntimeError("engine said no")

        runtime.load_session = AsyncMock(side_effect=_load)
        provider.mark_mcp_config_changed()
        with pytest.raises(AcpError):
            await provider.apply_pending_mcp_reinjection()
        assert provider._mcp_reinject_pending is True

    def test_the_start_path_waits_out_a_close_in_progress(self) -> None:
        from kiro_crew.acp.session_handle import AcpRuntimeError
        from kiro_crew.providers.acp_runtime_start import _is_transient_resume_lock_error

        assert _is_transient_resume_lock_error(AcpRuntimeError(_CLOSE_IN_PROGRESS))
        assert not _is_transient_resume_lock_error(AcpRuntimeError(_LOAD_TIMED_OUT))

    @pytest.mark.asyncio
    async def test_the_start_path_skips_a_native_load_that_just_timed_out(
        self, monkeypatch
    ) -> None:
        from kiro_crew.acp import session_provider_mcp_reinject as reinject
        from kiro_crew.providers.acp_runtime_start import _load_session_with_retry

        runtime = SimpleNamespace(
            acp_backend=ACP_BACKEND_KAS, load_session=AsyncMock(), is_alive=lambda: True
        )
        monkeypatch.setattr(reinject, "_LOAD_TIMED_OUT_SIDS", {_SID})
        handle = await _load_session_with_retry(
            SimpleNamespace(), runtime, "", _SID, "/work", "kirocrew"  # type: ignore[arg-type]
        )
        assert handle is None
        runtime.load_session.assert_not_awaited()
        assert reinject.take_load_timed_out(_SID) is False

    @pytest.mark.asyncio
    async def test_a_kiro_start_never_reads_the_kas_record(self, monkeypatch) -> None:
        """Only a host that re-injects records a timed-out load; a kiro-cli start loads."""
        from kiro_crew.acp import session_provider_mcp_reinject as reinject
        from kiro_crew.providers import acp_runtime_start

        loaded = _handle()
        runtime = SimpleNamespace(
            acp_backend=ACP_BACKEND_KIRO,
            load_session=AsyncMock(return_value=loaded),
            is_alive=lambda: True,
        )
        monkeypatch.setattr(reinject, "_LOAD_TIMED_OUT_SIDS", {_SID})
        monkeypatch.setattr(acp_runtime_start, "_harness_session_options", lambda _p: {})
        handle = await acp_runtime_start._load_session_with_retry(
            SimpleNamespace(), runtime, "", _SID, "/work", "kirocrew"  # type: ignore[arg-type]
        )
        assert handle is loaded
        assert reinject._LOAD_TIMED_OUT_SIDS == {_SID}


class TestTheTurnBoundary:
    @pytest.mark.asyncio
    async def test_a_refused_apply_releases_the_shared_turn_claim(self, monkeypatch) -> None:
        """The apply runs before the turn's own try/finally, so its claim is
        released on the failure path too."""
        runtime = _runtime()
        runtime.load_session = AsyncMock(side_effect=RuntimeError("engine said no"))
        provider = _provider(runtime)
        provider.mark_mcp_config_changed()
        released: list[object] = []
        monkeypatch.setattr(provider, "_claim_shared_turn", lambda: "claim-1")

        async def _end(claim: object) -> None:
            released.append(claim)

        monkeypatch.setattr(provider, "_end_shared_turn", _end)
        with pytest.raises(AcpError):
            async for _ in provider.stream("hello"):
                pass
        assert released == ["claim-1"]

    @pytest.mark.asyncio
    async def test_a_prompt_gate_refusal_after_the_apply_sends_nothing(self, monkeypatch) -> None:
        """The channel's gate reaches the session through the outer provider and is
        handed to the handle the apply swapped in; its refusal sends no prompt."""
        from kiro_crew.providers.acp import AcpProvider

        runtime = _runtime()
        inner = _provider(runtime)
        inner.mark_mcp_config_changed()
        prompted: list[str] = []

        async def _prompt(message: str, *, prompt_gate: Any = None, **_kw: object):
            # The real handle asks the gate after its last await (see the handle test).
            prompt_gate()
            prompted.append(message)
            if False:
                yield None

        runtime.new_handle.prompt = _prompt
        released: list[object] = []
        monkeypatch.setattr(inner, "_claim_shared_turn", lambda: "claim-1")

        async def _end(claim: object) -> None:
            released.append(claim)

        monkeypatch.setattr(inner, "_end_shared_turn", _end)
        inner.essential_delivery = SimpleNamespace(stream=_passthrough, invalidate=lambda: None)
        outer = AcpProvider.__new__(AcpProvider)
        outer._client = inner
        outer.essential_delivery = SimpleNamespace(stream=_passthrough, invalidate=lambda: None)
        asked_on: list[object] = []

        def _refuse() -> None:
            asked_on.append(inner._handle)
            raise PermissionError("sender no longer admitted")

        with pytest.raises(PermissionError):
            async for _ in outer.stream("hello", prompt_gate=_refuse):
                pass
        assert asked_on == [runtime.new_handle]
        assert prompted == [] and released == ["claim-1"]

    @pytest.mark.asyncio
    async def test_the_direct_client_asks_the_gate_under_the_write_lock(self) -> None:
        """The direct client builds the prompt and waits for the write lock; a sender
        revoked during that wait is refused under the lock, nothing is written, and the
        turn is released."""
        from kiro_crew.acp.client import AcpClient
        from kiro_crew.providers.acp import AcpProvider

        client = AcpClient()
        client.ensure_ready = AsyncMock()  # type: ignore[method-assign]
        client._settle_orphan_steers = AsyncMock()  # type: ignore[method-assign]
        client._process = MagicMock()
        client._process.stdin.write = MagicMock()
        client._process.stdin.drain = AsyncMock()
        outer = AcpProvider.__new__(AcpProvider)
        outer._client = client
        outer._ready_confirmed_session = AsyncMock()  # type: ignore[method-assign]
        outer.essential_delivery = SimpleNamespace(stream=_passthrough, invalidate=lambda: None)
        admitted = [True]

        def _gate() -> None:
            if not admitted[0]:
                raise PermissionError("sender no longer admitted")

        async def _drive() -> None:
            async for _ in outer.stream("hello", prompt_gate=_gate):
                pass

        lock = client._stdin_write_lock()
        await lock.acquire()  # another frame (a permission answer) holds the pipe
        turn = asyncio.ensure_future(_drive())
        await until_parked(lock)
        admitted[0] = False
        lock.release()
        with pytest.raises(PermissionError):
            await await_until(turn, what="the direct client's gated prompt")
        client._process.stdin.write.assert_not_called()
        assert client._turn_done.is_set()


def _the_reloads_replay() -> list[dict]:
    """What the engine sent between the close's answer and the load's, as measured.

    Each frame is a turn KAS replays on ``session/load``, marked
    ``_meta.kiro.replay``, sent before the load is answered.
    """
    fixture = Path(__file__).parent / "fixtures/acp_frames/kas/mcp-live-apply-live.jsonl"
    frames = [json.loads(line) for line in fixture.read_text().splitlines()]
    close_answered = next(i for i, f in enumerate(frames) if f.get("id") == 7)
    load_answered = next(i for i, f in enumerate(frames) if f.get("id") == 8)
    replay = frames[close_answered + 1 : load_answered]
    for frame in replay:
        frame["params"]["sessionId"] = _SID
    return replay


class TestTheReloadsReplay:
    @pytest.mark.asyncio
    async def test_the_reloads_replay_is_no_lost_update(self, monkeypatch) -> None:
        """The reload's ``session/load`` replays the conversation before it is
        answered, after the close took the session's queue, so the reader drops
        each replayed turn. That replay is the load's own, as a resume's is: counted
        ``method_class=replay``, apart from the ``update`` hang signature, and no
        frame lost on its way to a session (``unrouted_child_frames``)."""
        from kiro_crew.acp import runtime as runtime_mod
        from kiro_crew.acp.harness import SessionExtras
        from kiro_crew.metrics.events import DROPPED_FRAMES

        recorded: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            runtime_mod, "emit_counter", lambda name, attrs: recorded.append((name, dict(attrs)))
        )
        replay = _the_reloads_replay()
        assert len(replay) == 6
        rt, reader, _ = _make_runtime()
        rt._acp_backend = ACP_BACKEND_KAS
        rt._can_load_session = True

        async def _send(method: str, params: dict, timeout: float | None = None) -> dict:
            if method == METHOD_SESSION_LOAD:
                for frame in replay:
                    _feed(reader, frame)
                await _drain(reader)
                return {"modes": {"currentModeId": "kirocrew"}, "models": []}
            return {}

        async def _agents(agent: str, **_kw: Any) -> SessionExtras:
            return SessionExtras(custom_agents=[{"id": agent, "prompt": "p", "tools": []}])

        monkeypatch.setattr(rt, "_send_and_await", _send)
        monkeypatch.setattr(rt, "_kas_custom_agents", _agents)
        provider = _provider(rt)  # type: ignore[arg-type]
        old = provider._handle
        provider.mark_mcp_config_changed()
        reader_task = await _start_reader(rt)
        try:
            await provider.apply_pending_mcp_reinjection()
        finally:
            await _stop_reader(reader_task)
        assert provider._handle is not old
        assert provider._handle.session_id == _SID
        classes = [attrs["method_class"] for name, attrs in recorded if name == DROPPED_FRAMES]
        assert classes == ["replay"] * len(replay)
        assert rt.unrouted_child_frames() == 0
        assert rt._load_replay_frames == {}
        # The reload replayed turns, so the engine holds this conversation.
        assert provider._handle.holds_engine_state is True


class TestKeepRecordOnTeardown:
    @staticmethod
    def _runtime() -> object:
        from kiro_crew.acp.runtime_class import AcpRuntime

        runtime = object.__new__(AcpRuntime)
        runtime._dead = False
        runtime._process = object()
        # The harness resolves from the backend id; KAS's teardown verb is the
        # record-deleting one this scope exists to avoid.
        runtime._acp_backend = ACP_BACKEND_KAS
        runtime._agent_capabilities = {}
        runtime._session_harness_states = {}
        runtime.unregister_session = MagicMock()  # type: ignore[method-assign]
        return runtime

    @pytest.mark.asyncio
    async def test_terminate_inside_the_scope_evicts_instead_of_deleting(self) -> None:
        from kiro_crew.acp.runtime_class import AcpRuntime

        runtime = self._runtime()
        sent: list[str] = []

        async def _send(method: str, params: dict, timeout: float = 0.0) -> dict:
            sent.append(method)
            return {}

        runtime._send_and_await = _send  # type: ignore[attr-defined]
        with AcpRuntime.keep_record_on_teardown(runtime, _SID):
            await AcpRuntime.terminate_session(runtime, _SID)
        assert sent == [METHOD_SESSION_CLOSE]
        runtime.unregister_session.assert_called_once_with(_SID)  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_terminate_outside_the_scope_uses_the_harness_verb(self) -> None:
        from kiro_crew.acp.runtime_class import AcpRuntime

        runtime = self._runtime()
        sent: list[str] = []

        async def _send(method: str, params: dict, timeout: float = 0.0) -> dict:
            sent.append(method)
            return {}

        runtime._send_and_await = _send  # type: ignore[attr-defined]
        with AcpRuntime.keep_record_on_teardown(runtime, _SID):
            pass
        await AcpRuntime.terminate_session(runtime, _SID)
        assert sent == ["_kiro/session/delete"]

    @pytest.mark.asyncio
    async def test_another_session_is_not_covered_by_the_scope(self) -> None:
        from kiro_crew.acp.runtime_class import AcpRuntime

        runtime = self._runtime()
        sent: list[str] = []

        async def _send(method: str, params: dict, timeout: float = 0.0) -> dict:
            sent.append(method)
            return {}

        runtime._send_and_await = _send  # type: ignore[attr-defined]
        with AcpRuntime.keep_record_on_teardown(runtime, _SID):
            await AcpRuntime.terminate_session(runtime, "sess-other")
        assert sent == ["_kiro/session/delete"]


class TestEvict:
    @pytest.mark.asyncio
    async def test_sends_the_standard_close_and_unregisters(self) -> None:
        """``session/close`` keeps the stored record; KAS's own teardown verb
        (``_kiro/session/delete``) would remove what the load restores."""
        from kiro_crew.acp.runtime_class import AcpRuntime

        runtime = object.__new__(AcpRuntime)
        runtime._dead = False
        runtime._process = object()
        sent: list[tuple[str, dict]] = []

        async def _send(method: str, params: dict, timeout: float = 0.0) -> dict:
            sent.append((method, params))
            return {}

        runtime._send_and_await = _send  # type: ignore[method-assign]
        runtime._session_harness_states = {}
        runtime.unregister_session = MagicMock()  # type: ignore[method-assign]
        await AcpRuntime.evict_session(runtime, _SID)
        assert sent == [(METHOD_SESSION_CLOSE, {"sessionId": _SID})]
        runtime.unregister_session.assert_called_once_with(_SID)

    @pytest.mark.asyncio
    async def test_a_refused_close_still_unregisters(self, tmp_path) -> None:
        import asyncio

        from kiro_crew.acp.runtime_class import AcpRuntime

        runtime = AcpRuntime(work_dir=tmp_path, sandbox_mode="off", acp_backend=ACP_BACKEND_KAS)
        runtime._session_queues[_SID] = asyncio.Queue()
        runtime._process = object()  # type: ignore[assignment]
        runtime._send_and_await = AsyncMock(side_effect=RuntimeError("no such session"))  # type: ignore[method-assign]
        await runtime.evict_session(_SID)
        assert _SID not in runtime._session_queues

    @pytest.mark.asyncio
    async def test_a_dead_runtime_sends_nothing(self, tmp_path) -> None:
        import asyncio

        from kiro_crew.acp.runtime_class import AcpRuntime

        runtime = AcpRuntime(work_dir=tmp_path, sandbox_mode="off", acp_backend=ACP_BACKEND_KAS)
        runtime._session_queues[_SID] = asyncio.Queue()
        # A live process is set, so being dead is the only reason to skip the close.
        runtime._process = SimpleNamespace(returncode=None)  # type: ignore[assignment]
        runtime._dead = True
        runtime._send_and_await = AsyncMock()  # type: ignore[method-assign]
        await runtime.evict_session(_SID)
        runtime._send_and_await.assert_not_awaited()
        assert _SID not in runtime._session_queues

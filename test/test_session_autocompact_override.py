"""Per-session auto-compact threshold override.

Covers the SessionManager map (an out-of-range value clamps to the nearest firing
value, never disabling the backstop), the ``/api/chat/slots/{slot}/autocompact``
endpoint, and the persistence validator for tampered metadata.
"""

from __future__ import annotations

import asyncio
import math
import threading
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from aiohttp import streams, web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from kiro_crew.agent_sdk.backends import ACP_BACKEND_DEEPSEEK, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.config.loader import (
    AUTOCOMPACT_PCT_MAX,
    AUTOCOMPACT_PCT_MIN,
    KiroCrewConfig,
)
from kiro_crew.dashboard.chat import api_chat_slot_autocompact
from kiro_crew.dashboard.chat_handlers import _autocompact_txn_lock
from kiro_crew.dashboard.chat_persistence import _validate_autocompact_pct
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.session import SessionManager
from kiro_crew.testing.wait import async_wait_until

#: The selector a slash command's backend lookup calls for a session with no
#: positively live provider, as the dashboard's turn code binds it.
_COMMAND_BACKEND_SELECTOR = "kiro_crew.dashboard.chat_runner.select_provider_backend"


def _manager() -> SessionManager:
    return SessionManager(KiroCrewConfig(), provider_factory=lambda *a, **k: object())


def _override_of(mgr: SessionManager, key: str) -> float | None:
    """*key*'s stored override via the coordinator (no SessionManager facade)."""
    return mgr._compaction.state.pct_overrides.get(mgr._fold_key(key))


class TestSessionManagerOverride:
    def test_override_moves_the_gate_for_its_session_only(self) -> None:
        mgr = _manager()
        glob = mgr._cfg.session.autocompact_pct
        pct = glob - 10.0  # below global, above the override we set
        mgr.set_autocompact_pct("mine", pct - 5.0)

        # The overridden session is now over ITS threshold…
        assert mgr._compaction_gate_decision("mine", object(), pct) != "below_threshold"
        # …while a sibling session at the same usage still declines on the global.
        assert mgr._compaction_gate_decision("other", object(), pct) == "below_threshold"

    def test_effective_pct_falls_back_to_global(self) -> None:
        mgr = _manager()
        assert mgr._compaction.effective_autocompact_pct("k") == mgr._cfg.session.autocompact_pct
        mgr.set_autocompact_pct("k", 42.0)
        assert mgr._compaction.effective_autocompact_pct("k") == 42.0
        assert _override_of(mgr, "k") == 42.0
        mgr.set_autocompact_pct("k", None)
        assert mgr._compaction.effective_autocompact_pct("k") == mgr._cfg.session.autocompact_pct
        assert _override_of(mgr, "k") is None

    def test_values_clamp_into_the_documented_range(self) -> None:
        mgr = _manager()
        mgr.set_autocompact_pct("k", 200.0)
        assert mgr._compaction.effective_autocompact_pct("k") == AUTOCOMPACT_PCT_MAX
        mgr.set_autocompact_pct("k", 0.5)
        assert mgr._compaction.effective_autocompact_pct("k") == AUTOCOMPACT_PCT_MIN

    def test_nan_is_ignored_not_stored(self) -> None:
        # NaN survives min/max unchanged (every comparison is False), so a
        # stored NaN would make ``pct >= threshold`` never fire — silently
        # disabling the backstop. The facade drops it instead.
        mgr = _manager()
        mgr.set_autocompact_pct("k", 42.0)
        mgr.set_autocompact_pct("k", float("nan"))
        assert mgr._compaction.effective_autocompact_pct("k") == 42.0

    def test_huge_int_is_ignored_not_raised(self) -> None:
        # float(10**400) raises OverflowError; the facade drops it like NaN
        # rather than propagating to the caller.
        mgr = _manager()
        mgr.set_autocompact_pct("k", 42.0)
        mgr.set_autocompact_pct("k", 10**400)
        assert mgr._compaction.effective_autocompact_pct("k") == 42.0

    def test_clearing_an_absent_override_is_a_noop(self) -> None:
        mgr = _manager()
        mgr.set_autocompact_pct("never-set", None)
        assert _override_of(mgr, "never-set") is None


def _make_app(state: DashboardState, request_app: str | None = None) -> web.Application:
    app = web.Application()
    app["state"] = state
    if request_app is not None:

        @web.middleware
        async def _tag_app(request: web.Request, handler):  # type: ignore[no-untyped-def]
            request["app"] = request_app
            return await handler(request)

        app.middlewares.append(_tag_app)
    app.router.add_get("/api/chat/slots/{slot}/autocompact", api_chat_slot_autocompact)
    app.router.add_post("/api/chat/slots/{slot}/autocompact", api_chat_slot_autocompact)
    return app


def _mock_state(slot: _ChatSlot | None = None) -> DashboardState:
    state = MagicMock(spec=DashboardState)
    state._slots = {}
    if slot:
        state._slots[slot.key] = slot
    state.sessions = MagicMock()
    # No agent default unless a test sets one: the session follows the global.
    state.sessions.agent_autocompact_default.return_value = None
    # A registered provider is alive unless a test says otherwise.
    state.sessions.is_provider_alive = AsyncMock(return_value=True)
    state.conversation_log = MagicMock()
    return state


def _alias_state(key: str) -> tuple[_ChatSlot, _ChatSlot, DashboardState]:
    """Two live slots on one transcript, joined the way every join site joins them."""
    from kiro_crew.dashboard.transcript_binding import bind_transcript

    a = _ChatSlot("tab-a")
    b = _ChatSlot("tab-b")
    a.linked_session_key = key
    b.linked_session_key = key
    state = _mock_state(a)
    state._slots[b.key] = b
    bind_transcript(state, b)
    return a, b, state


class TestAutocompactEndpoint:
    @pytest.mark.asyncio
    async def test_get_reports_override_global_and_range(self) -> None:
        slot = _ChatSlot("test")
        slot.autocompact_pct = 55.0
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.get("/api/chat/slots/test/autocompact")
            assert resp.status == 200
            data = await resp.json()
            assert data["pct"] == 55.0
            assert data["min"] == AUTOCOMPACT_PCT_MIN
            assert data["max"] == AUTOCOMPACT_PCT_MAX
            assert AUTOCOMPACT_PCT_MIN < data["global_pct"] <= AUTOCOMPACT_PCT_MAX

    @pytest.mark.asyncio
    async def test_get_names_a_live_self_compacting_backend(self) -> None:
        """A live KAS session compacts on its own, so GET names it and the
        popover can say the slider does not apply."""
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        state.sessions.get_provider.return_value = SimpleNamespace(
            harness_managed_compaction_backend="kas"
        )
        async with TestClient(TestServer(_make_app(state))) as client:
            data = await (await client.get("/api/chat/slots/test/autocompact")).json()
        assert data["harness_managed"] == "kas"

    @pytest.mark.asyncio
    async def test_get_reports_none_for_a_live_crew_compacted_backend(self) -> None:
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        state.sessions.get_provider.return_value = SimpleNamespace(
            harness_managed_compaction_backend=None
        )
        async with TestClient(TestServer(_make_app(state))) as client:
            data = await (await client.get("/api/chat/slots/test/autocompact")).json()
        assert data["harness_managed"] is None

    @pytest.mark.asyncio
    async def test_get_without_a_live_session_asks_the_backend_selector(self) -> None:
        """No live session: the answer is for the backend the next session
        starts on, from the same selector a new session uses."""
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        state.sessions.get_provider.return_value = None
        with patch(
            "kiro_crew.members.select_provider_backend",
            return_value="kas",
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                data = await (await client.get("/api/chat/slots/test/autocompact")).json()
        assert data["harness_managed"] == "kas"

    @pytest.mark.asyncio
    async def test_get_names_a_live_backend_that_takes_no_manual_compact(self) -> None:
        """A live session whose backend has no ``/compact`` is named, so the
        popover leaves its Compact control out. The provider answers for itself,
        as it does for the turn's ``/compact`` gate."""
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        state.sessions.get_provider.return_value = AcpProvider(acp_backend=ACP_BACKEND_DEEPSEEK)
        async with TestClient(TestServer(_make_app(state))) as client:
            data = await (await client.get("/api/chat/slots/test/autocompact")).json()
        assert data["manual_compact_unsupported"] == ACP_BACKEND_DEEPSEEK

    @pytest.mark.asyncio
    async def test_get_reports_none_for_a_live_backend_that_compacts(self) -> None:
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        state.sessions.get_provider.return_value = AcpProvider(acp_backend=ACP_BACKEND_KAS)
        async with TestClient(TestServer(_make_app(state))) as client:
            data = await (await client.get("/api/chat/slots/test/autocompact")).json()
        assert data["manual_compact_unsupported"] is None

    @pytest.mark.asyncio
    async def test_a_dead_row_does_not_answer_for_the_next_backend(self) -> None:
        """As the ``/compact`` gate decides: a provider that is not positively
        alive is replaced at the next start, so the selector answers."""
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        state.sessions.get_provider.return_value = AcpProvider(acp_backend=ACP_BACKEND_DEEPSEEK)
        state.sessions.is_provider_alive = AsyncMock(return_value=False)
        with patch(_COMMAND_BACKEND_SELECTOR, return_value=ACP_BACKEND_KAS):
            async with TestClient(TestServer(_make_app(state))) as client:
                data = await (await client.get("/api/chat/slots/test/autocompact")).json()
        assert data["manual_compact_unsupported"] is None

    @pytest.mark.parametrize(
        ("next_backend", "unsupported"),
        [
            (ACP_BACKEND_DEEPSEEK, ACP_BACKEND_DEEPSEEK),
            (ACP_BACKEND_KAS, None),
            (ACP_BACKEND_KIRO, None),
        ],
    )
    @pytest.mark.asyncio
    async def test_get_without_a_live_session_answers_for_the_next_backend(
        self, next_backend: str, unsupported: str | None
    ) -> None:
        """No live session: only a backend outside the set that takes
        ``/compact`` is named, by the selector a slash command uses."""
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        state.sessions.get_provider.return_value = None
        with patch(_COMMAND_BACKEND_SELECTOR, return_value=next_backend):
            async with TestClient(TestServer(_make_app(state))) as client:
                data = await (await client.get("/api/chat/slots/test/autocompact")).json()
        assert data["manual_compact_unsupported"] == unsupported

    @pytest.mark.asyncio
    async def test_a_claude_code_provider_is_never_named(self) -> None:
        """Claude Code compacts natively, whatever backend the selector names."""
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        state.sessions.get_provider.return_value = None
        with (
            patch("kiro_crew.config.load_memo.memoized", return_value="claude_code"),
            patch(_COMMAND_BACKEND_SELECTOR, return_value=ACP_BACKEND_DEEPSEEK),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                data = await (await client.get("/api/chat/slots/test/autocompact")).json()
        assert data["manual_compact_unsupported"] is None

    @pytest.mark.asyncio
    async def test_get_loads_the_config_off_the_event_loop(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No live session: the backend lookup reads the config, in a worker thread."""
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        state.sessions.get_provider.return_value = None
        cfg = KiroCrewConfig()
        seen: list[int] = []

        def _load(_cls: type, *_a: object, **_k: object) -> KiroCrewConfig:
            seen.append(threading.get_ident())
            return cfg

        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_load))
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.get("/api/chat/slots/test/autocompact")
            assert resp.status == 200
        assert seen, "the config was not loaded"
        assert threading.get_ident() not in seen, "the config was loaded on the event loop"

    @pytest.mark.asyncio
    async def test_get_without_a_resolvable_backend_claims_nothing(self) -> None:
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        state.sessions.get_provider.return_value = None
        with patch(_COMMAND_BACKEND_SELECTOR, side_effect=RuntimeError("no")):
            async with TestClient(TestServer(_make_app(state))) as client:
                data = await (await client.get("/api/chat/slots/test/autocompact")).json()
        assert data["manual_compact_unsupported"] is None

    @pytest.mark.asyncio
    async def test_post_sets_slot_and_live_session(self) -> None:
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        with patch(
            "kiro_crew.dashboard.chat_handlers.save_slot_off_loop",
            new=AsyncMock(return_value=True),
        ) as saver:
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/test/autocompact", json={"pct": 60})
                assert resp.status == 200
                data = await resp.json()
                assert data["ok"] is True and data["pct"] == 60.0
        assert slot.autocompact_pct == 60.0
        # The live gate reads the SessionManager map, so the set must reach it.
        state.sessions.set_autocompact_pct.assert_called_once()
        assert state.sessions.set_autocompact_pct.call_args.args[1] == 60.0
        # Persisted through the SAME forced-save mechanism every other
        # slot-metadata route uses (tags / folders / pin), with the durable
        # write confirmed (best_effort=False) before the live gate moves, and
        # the write pinned to the transcript the authorization covered. One
        # save, carrying the value staged: the shared field moves once it lands.
        saver.assert_awaited_once_with(
            state,
            slot,
            force=True,
            best_effort=False,
            expected_history_key=slot_history_key(slot),
            autocompact_override=(60.0,),
            after_commit_on_transcript=ANY,
        )

    @pytest.mark.asyncio
    async def test_post_null_clears_back_to_global(self) -> None:
        slot = _ChatSlot("test")
        slot.autocompact_pct = 60.0
        state = _mock_state(slot)
        with patch(
            "kiro_crew.dashboard.chat_handlers.save_slot_off_loop",
            new=AsyncMock(return_value=True),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/test/autocompact", json={"pct": None})
                assert resp.status == 200
        assert slot.autocompact_pct is None
        assert state.sessions.set_autocompact_pct.call_args.args[1] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "pct",
        [AUTOCOMPACT_PCT_MIN - 1, AUTOCOMPACT_PCT_MAX + 1, float("nan"), "80", True, [80]],
    )
    async def test_post_rejects_invalid_values(self, pct: object) -> None:
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        payload = '{"pct": NaN}' if isinstance(pct, float) and math.isnan(pct) else None
        async with TestClient(TestServer(_make_app(state))) as client:
            if payload is not None:
                resp = await client.post(
                    "/api/chat/slots/test/autocompact",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                )
            else:
                resp = await client.post("/api/chat/slots/test/autocompact", json={"pct": pct})
            assert resp.status == 400
        assert slot.autocompact_pct is None
        state.sessions.set_autocompact_pct.assert_not_called()

    @pytest.mark.asyncio
    async def test_post_without_pct_key_is_rejected(self) -> None:
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/test/autocompact", json={})
            assert resp.status == 400

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", ["null", "42", '"pct"', "[80]"])
    async def test_post_non_object_json_body_is_400_not_500(self, payload: str) -> None:
        # `"pct" in body` raises TypeError on non-dict JSON, which would turn
        # a malformed request into an HTTP 500.
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/autocompact",
                data=payload,
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 400
        assert slot.autocompact_pct is None
        state.sessions.set_autocompact_pct.assert_not_called()

    @pytest.mark.asyncio
    async def test_post_huge_int_is_400_not_500(self) -> None:
        # float(10**400) raises OverflowError; the handler must catch it.
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/autocompact",
                data='{"pct": %d}' % 10**400,
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 400
        assert slot.autocompact_pct is None
        state.sessions.set_autocompact_pct.assert_not_called()

    @pytest.mark.asyncio
    async def test_unknown_slot_is_404(self) -> None:
        state = _mock_state()
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.get("/api/chat/slots/nope/autocompact")
            assert resp.status == 404

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("payload", "expected_code"),
        [
            ("not json", "invalid_json"),
            ("null", "invalid_json"),
            ('{"nope": 1}', "pct_required"),
            ('{"pct": "80"}', "pct_not_a_number"),
            ('{"pct": %d}' % 10**400, "pct_not_finite"),
            ('{"pct": 1}', "pct_out_of_range"),
        ],
    )
    async def test_error_bodies_carry_machine_readable_codes(
        self, payload: str, expected_code: str
    ) -> None:
        # docs/system-specs/common/code-style.md: new non-2xx JSON bodies MUST
        # carry a stable ``code`` so
        # clients can branch without parsing the human-readable message.
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/autocompact",
                data=payload,
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == expected_code
            not_found = await client.get("/api/chat/slots/nope/autocompact")
            assert not_found.status == 404
            assert (await not_found.json())["code"] == "slot_not_found"

    @pytest.mark.asyncio
    async def test_app_token_on_linked_slot_is_denied(self) -> None:
        # The POST writes the override keyed by effective_session_key(slot) --
        # for a channel-linked slot that is the channel's own session, which the
        # app does NOT own. An app naming an existing channel stem must not
        # modify a foreign session's threshold.
        # The session-aware gate (slot_ownership.deny_app_slot_session_access) must deny this.
        slot = _ChatSlot("someapp-slot")
        slot._app = "someapp"
        slot.linked_session_key = "slack:1234567890.123456"
        state = _mock_state(slot)
        with patch(
            "kiro_crew.dashboard.chat_handlers.save_slot_off_loop",
            new=AsyncMock(return_value=True),
        ) as saver:
            async with TestClient(TestServer(_make_app(state, request_app="someapp"))) as client:
                resp = await client.post(
                    "/api/chat/slots/someapp-slot/autocompact", json={"pct": 60}
                )
                assert resp.status == 404
                # Byte-identical to a missing slot (anti-enumeration).
                assert (await resp.json())["code"] == "slot_not_found"
        assert slot.autocompact_pct is None
        state.sessions.set_autocompact_pct.assert_not_called()
        saver.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_rebind_during_persist_await_is_denied(self) -> None:
        # The persist await is a rebind window -- a slot rebound
        # during the metadata write (cron/workflow injection re-pointing
        # linked_session_key at a foreign channel) must not let an app's
        # override land on that foreign session. Invariant: every write is
        # immediately preceded by an authorization decision with no await
        # between them -- the reauth after the persist await must deny and
        # leave live state untouched.
        slot = _ChatSlot("someapp-slot")
        slot._app = "someapp"
        state = _mock_state(slot)

        async def _rebind_mid_persist(*args: object, **kwargs: object) -> bool:
            slot.linked_session_key = "slack:1234567890.123456"
            return True

        with patch(
            "kiro_crew.dashboard.chat_handlers.save_slot_off_loop",
            new=AsyncMock(side_effect=_rebind_mid_persist),
        ):
            async with TestClient(TestServer(_make_app(state, request_app="someapp"))) as client:
                resp = await client.post(
                    "/api/chat/slots/someapp-slot/autocompact", json={"pct": 60}
                )
                assert resp.status == 404
                assert (await resp.json())["code"] == "slot_not_found"
        # The persisted line is inert for the rebound slot; the live field
        # rolls back and the override map is never touched.
        assert slot.autocompact_pct is None
        state.sessions.set_autocompact_pct.assert_not_called()

    @pytest.mark.asyncio
    async def test_persist_failure_leaves_live_state_untouched(self) -> None:
        # An I/O failure in the confirmed write (best_effort=False) must return
        # 500 with the slot field rolled back and the SessionManager
        # override (the live gate) untouched -- never a 500 whose change is
        # already live and silently reverts on restart.
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        with patch(
            "kiro_crew.dashboard.chat_handlers.save_slot_off_loop",
            new=AsyncMock(side_effect=OSError("disk full")),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/test/autocompact", json={"pct": 60})
                assert resp.status == 500
                assert (await resp.json())["code"] == "persist_failed"
        assert slot.autocompact_pct is None
        # The failure re-arms the periodic flush, which reconverges disk to the
        # unchanged field.
        assert slot._dirty is True
        state.sessions.set_autocompact_pct.assert_not_called()

    @pytest.mark.asyncio
    async def test_post_racing_a_permanent_delete_does_not_resurrect(self) -> None:
        # A threshold POST racing a permanent delete_session must not
        # resurrect the unlinked transcript. The forced save runs main's own
        # delete-won guard and returns False for exactly that skip -- the
        # endpoint must honor the verdict: 409, field rolled back, live gate
        # untouched.
        slot = _ChatSlot("test")
        slot._disk_meta_created_at = "2026-01-01T00:00:00+00:00"  # was on disk
        state = _mock_state(slot)
        with patch(
            "kiro_crew.dashboard.chat_handlers.save_slot_off_loop",
            new=AsyncMock(return_value=False),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/test/autocompact", json={"pct": 60})
                assert resp.status == 409
                assert (await resp.json())["code"] == "session_gone"
        assert slot.autocompact_pct is None
        state.sessions.set_autocompact_pct.assert_not_called()


class TestPersistedValueValidator:
    def test_valid_values_round_trip(self) -> None:
        assert _validate_autocompact_pct(55.0) == 55.0
        assert _validate_autocompact_pct(60) == 60.0

    def test_out_of_range_clamps_like_the_facade(self) -> None:
        assert _validate_autocompact_pct(500.0) == AUTOCOMPACT_PCT_MAX
        assert _validate_autocompact_pct(1.0) == AUTOCOMPACT_PCT_MIN

    @pytest.mark.parametrize("raw", ["80", True, [80], {}, float("nan")])
    def test_garbage_is_discarded(self, raw: object) -> None:
        assert _validate_autocompact_pct(raw) is None

    def test_huge_int_is_discarded_not_crash(self) -> None:
        # float(10**400) raises OverflowError, which would abort the
        # recent-session restore path (gateway startup) on corrupted metadata.
        assert _validate_autocompact_pct(10**400) is None

    def test_none_is_discarded_silently(self) -> None:
        assert _validate_autocompact_pct(None) is None


class TestOverrideLifecycle:
    """The two leak paths the review mirrors caught on the first pass."""

    def test_slot_save_owns_the_key_so_a_clear_erases_it(self) -> None:
        """A cleared override must not resurrect from stale metadata.

        ``carry_unowned_metadata`` carries forward keys the slot does not own, so
        ``autocompact_pct`` must be in ``SLOT_OWNED_META_KEYS`` or a clear is undone.
        """
        from kiro_crew.history import SLOT_OWNED_META_KEYS, carry_unowned_metadata

        assert "autocompact_pct" in SLOT_OWNED_META_KEYS
        rebuilt = {"_type": "meta", "model": "m"}  # cleared: key absent
        existing = {"_type": "meta", "model": "m", "autocompact_pct": 85.0}
        merged = carry_unowned_metadata(rebuilt, existing, SLOT_OWNED_META_KEYS)
        assert "autocompact_pct" not in merged

    @pytest.mark.asyncio
    async def test_destroy_clears_the_override(self) -> None:
        """A destroyed session's override must not leak to a same-key successor.

        ``destroy`` is permanent (unlike reset/recycle, which the override
        deliberately survives): a session recreated on the key afterwards is a
        new conversation, and silently inheriting the deleted one's threshold
        while the endpoint reports "following global" is state divergence.
        """
        mgr = _manager()
        mgr.set_autocompact_pct("gone", 50.0)
        assert _override_of(mgr, "gone") == 50.0
        await mgr.destroy("gone")
        assert _override_of(mgr, "gone") is None


class TestExpectedHistoryKeyPin:
    """The forced save refuses a write whose routing moved off the pinned key.

    The worker reads ``slot.linked_session_key`` at write time, after a possible
    rebind, so the ``expected_history_key`` pin returns ``False`` and writes nothing.
    """

    def test_moved_routing_refuses_the_save(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.chat import _save_slot_to_history
        from kiro_crew.history import ConversationLog

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        sessions = MagicMock(count=0)
        state = DashboardState(
            sessions=sessions,
            crons=MagicMock(
                list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})
            ),
            lessons=MagicMock(load_all=MagicMock(return_value=[])),
            start_time=0.0,
            conversation_log=ConversationLog(base_dir=tmp_path),
        )
        slot = state.get_or_create_slot("s1")
        slot.autocompact_pct = 55.0
        slot.append("user", "hello")
        slot.drain()
        # The caller authorized against the slot's own transcript, but the
        # routing has since moved to a foreign channel session.
        pinned = slot_history_key(slot)
        slot.linked_session_key = "channel:foreign:123"
        applied = _save_slot_to_history(state, slot, force=True, expected_history_key=pinned)
        assert applied is False
        # Nothing was written to either transcript.
        assert not (state.conversation_log._read_metadata(pinned) or {}).get("autocompact_pct")
        foreign_meta = state.conversation_log._read_metadata("channel:foreign:123")
        assert not (foreign_meta or {}).get("autocompact_pct")

    def test_matching_routing_saves_normally(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.chat import _save_slot_to_history
        from kiro_crew.history import ConversationLog

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        sessions = MagicMock(count=0)
        state = DashboardState(
            sessions=sessions,
            crons=MagicMock(
                list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})
            ),
            lessons=MagicMock(load_all=MagicMock(return_value=[])),
            start_time=0.0,
            conversation_log=ConversationLog(base_dir=tmp_path),
        )
        slot = state.get_or_create_slot("s1")
        slot.autocompact_pct = 55.0
        slot.append("user", "hello")
        slot.drain()
        applied = _save_slot_to_history(
            state, slot, force=True, expected_history_key=slot_history_key(slot)
        )
        assert applied is True
        meta = state.conversation_log._read_metadata(slot_history_key(slot))
        assert meta.get("autocompact_pct") == 55.0


class TestHydrationRestoresOverride:
    """Every path that hydrates a slot from persisted metadata must restore
    ``autocompact_pct`` — a hydration site that skips it leaves the field
    ``None``, so the live gate silently uses the global and the slot's next
    save overwrites the persisted override with null (data loss).
    """

    def test_channel_surfacing_restores_and_seeds(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import channel_slots
        from kiro_crew.history import ConversationLog

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        sessions = MagicMock(count=0)
        sessions.channel_key_for_stem = lambda stem: ""
        state = DashboardState(
            sessions=sessions,
            crons=MagicMock(
                list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})
            ),
            lessons=MagicMock(load_all=MagicMock(return_value=[])),
            start_time=0.0,
            conversation_log=ConversationLog(base_dir=tmp_path),
        )
        slot = channel_slots.surface_channel_session(
            state,
            {"key": "slack:1785370133.085469", "title": "t", "modified": 0.0},
            {"autocompact_pct": 55.0},
            [{"role": "user", "content": "hi"}],
        )
        assert slot is not None
        assert slot.autocompact_pct == 55.0
        sessions.set_autocompact_pct.assert_called_once_with("dashboard:" + slot.key, 55.0)

    def test_channel_surfacing_discards_a_tampered_value(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import channel_slots
        from kiro_crew.history import ConversationLog

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        sessions = MagicMock(count=0)
        sessions.channel_key_for_stem = lambda stem: ""
        state = DashboardState(
            sessions=sessions,
            crons=MagicMock(
                list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})
            ),
            lessons=MagicMock(load_all=MagicMock(return_value=[])),
            start_time=0.0,
            conversation_log=ConversationLog(base_dir=tmp_path),
        )
        slot = channel_slots.surface_channel_session(
            state,
            {"key": "slack:1785370133.085470", "title": "t", "modified": 0.0},
            {"autocompact_pct": "not-a-number"},
            [{"role": "user", "content": "hi"}],
        )
        assert slot is not None
        assert slot.autocompact_pct is None
        sessions.set_autocompact_pct.assert_not_called()


class TestConcurrentPostSerialization:
    """Concurrent POSTs for one slot must serialize as whole transactions.

    The write span awaits, so a failed request could roll back past a sibling's commit.
    The first save is held open until the second commits, then failed.
    """

    @pytest.mark.asyncio
    async def test_failed_request_cannot_erase_a_committed_sibling(self) -> None:
        slot = _ChatSlot("test")
        slot.autocompact_pct = 70.0
        state = _mock_state(slot)
        calls = 0
        second_done = asyncio.Event()
        txn_lock = _autocompact_txn_lock(slot_history_key(slot))

        async def saver(*args: object, **kwargs: object) -> bool:
            nonlocal calls
            calls += 1
            if calls == 1:
                # Hold the first request's persist open until the second request is
                # parked on the slot's transaction lock -- or, absent serialization,
                # has run its whole transaction -- then fail.
                await async_wait_until(
                    lambda: second_done.is_set() or bool(txn_lock._waiters),
                    describe=lambda: f"second committed: {second_done.is_set()}",
                )
                raise OSError("disk full")
            second_done.set()
            return True

        with patch(
            "kiro_crew.dashboard.chat_handlers.save_slot_off_loop",
            new=AsyncMock(side_effect=saver),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                r1, r2 = await asyncio.gather(
                    client.post("/api/chat/slots/test/autocompact", json={"pct": 60}),
                    client.post("/api/chat/slots/test/autocompact", json={"pct": 60}),
                )
                assert sorted([r1.status, r2.status]) == [200, 500]
        # The acknowledged write survives: the failed request's rollback may
        # only undo its own write, never the committed sibling's.
        assert slot.autocompact_pct == 60.0
        state.sessions.set_autocompact_pct.assert_called_once_with("dashboard:test", 60.0)


class TestAliasSlotsShareOneTranscript:
    """Slots aliased onto ONE transcript must not undo each other's commit.

    A sibling still holding the old ``autocompact_pct`` would write it back on flush,
    and a lock keyed by SLOT would let alias requests interleave one transcript.
    """

    @pytest.mark.asyncio
    async def test_commit_is_the_alias_slots_value(self) -> None:
        a, b, state = _alias_state("channel:shared:1")
        assert slot_history_key(a) == slot_history_key(b)
        b.autocompact_pct = 40.0  # the group's value before the request

        async def _commit(*args, **kwargs):
            kwargs["after_commit_on_transcript"]()
            return True

        with patch(
            "kiro_crew.dashboard.chat_handlers.save_slot_off_loop",
            new=AsyncMock(side_effect=_commit),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/tab-a/autocompact", json={"pct": 60})
                assert resp.status == 200
        assert a.autocompact_pct == 60.0
        # The sibling's field now matches the durable commit, so its next
        # ordinary flush re-writes 60, not the stale 40.
        assert b.autocompact_pct == 60.0

    @pytest.mark.asyncio
    async def test_unrelated_slot_keeps_its_threshold(self) -> None:
        a = _ChatSlot("tab-a")
        other = _ChatSlot("tab-c")
        other.autocompact_pct = 40.0
        state = _mock_state(a)
        state._slots[other.key] = other
        with patch(
            "kiro_crew.dashboard.chat_handlers.save_slot_off_loop",
            new=AsyncMock(return_value=True),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/tab-a/autocompact", json={"pct": 60})
                assert resp.status == 200
        assert other.autocompact_pct == 40.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("outcome", ["refused", "committed", "unwritten"])
    @pytest.mark.parametrize("new_peer_pct", [50.0, None], ids=["live-peer", "no-peer"])
    @pytest.mark.parametrize("pct", [60.0, None], ids=["set", "clear"])
    async def test_a_rebind_during_the_save_leaves_each_transcript_its_own_value(
        self, pct: float | None, new_peer_pct: float | None, outcome: str
    ) -> None:
        from kiro_crew.dashboard.transcript_binding import bind_transcript

        a, b, state = _alias_state("channel:shared:5")
        b.autocompact_pct = 40.0
        if new_peer_pct is not None:
            c = _ChatSlot("tab-c")
            c.linked_session_key = "channel:other:5"
            c.autocompact_pct = new_peer_pct
            state._slots[c.key] = c

        async def _rebind_during_save(*args, **kwargs):
            # The rebind lands after the save's routing read, so a write it
            # commits still lands on the transcript the slot left, and both save
            # paths run the transcript's hook. "unwritten" returns without running
            # it; the route publishes either way once the save returns.
            a.linked_session_key = "channel:other:5"
            bind_transcript(state, a)
            if outcome == "committed":
                kwargs["after_commit_on_transcript"]()
            return outcome != "refused"

        with patch(
            "kiro_crew.dashboard.chat_handlers.save_slot_off_loop",
            new=AsyncMock(side_effect=_rebind_during_save),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/tab-a/autocompact", json={"pct": pct})
                assert resp.status == 409
        # The transcript the slot left keeps what its line holds: the commit, or
        # the old value when the save was refused.
        assert b.autocompact_pct == (40.0 if outcome == "refused" else pct)
        # The rebound slot holds the new transcript's value, or with no peer there,
        # the value it held before the request: never this request's.
        assert a.autocompact_pct == (40.0 if new_peer_pct is None else new_peer_pct)

    @pytest.mark.asyncio
    async def test_the_commit_hook_writes_no_binding(self) -> None:
        """The hook runs in the save's worker, while rebinds run on the event loop.

        It only records the commit, and the route publishes it on the loop, so a cron
        bind landing right after the commit leaves it on the transcript it landed on.
        """
        from kiro_crew.dashboard.chat_handlers import autocompact_commits
        from kiro_crew.dashboard.transcript_binding import bind_transcript

        a, b, state = _alias_state("channel:shared:6")
        b.autocompact_pct = 40.0
        c = _ChatSlot("tab-c")
        c.linked_session_key = "channel:other:6"
        c.autocompact_pct = 50.0
        state._slots[c.key] = c
        committed_key = slot_history_key(b)
        after_hook: list = []

        async def _commit_then_rebind(*args, **kwargs):
            kwargs["after_commit_on_transcript"]()
            after_hook.append((b.autocompact_pct, dict(autocompact_commits)))
            a.linked_session_key = "channel:other:6"
            bind_transcript(state, a)
            return True

        with patch(
            "kiro_crew.dashboard.chat_handlers.save_slot_off_loop",
            new=AsyncMock(side_effect=_commit_then_rebind),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/tab-a/autocompact", json={"pct": 60})
                assert resp.status == 409
        assert after_hook == [(40.0, {committed_key: (60.0,)})]
        assert b.autocompact_pct == 60.0
        assert a.autocompact_pct == c.autocompact_pct == 50.0
        assert autocompact_commits == {}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("case", ["rebound", "line-less"])
    async def test_a_queued_alias_save_writes_a_merges_commit(
        self, tmp_path, monkeypatch, case: str
    ) -> None:
        """A real merge records the threshold under its own lock.

        An alias save queued on the transcript lock runs as soon as the merge releases
        it, before the route publishes, so it must write the committed value, not the
        old one it still holds: for a slot rebound mid-save, and for a transcript with
        no line yet, which the alias's own save then creates.
        """
        from test_cleared_project_not_resurrected import _make_state

        from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
        from kiro_crew.dashboard.transcript_binding import bind_transcript

        key = "dashboard:shared"
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        state.sessions.agent_autocompact_default.return_value = None
        log = state.conversation_log
        if case == "rebound":
            await asyncio.to_thread(log.update_metadata, key, {"folder_id": "f1"})
        a = state.get_or_create_slot("a", linked_session_key=key)
        b = state.get_or_create_slot("b", linked_session_key=key)
        a.autocompact_pct = 40.0
        if case == "line-less":
            b.messages.append({"role": "user", "content": "hi", "ts": 1.0})
        real_update = log.update_metadata_if
        merges: list = []

        def _release_to_the_alias(*args, **kwargs):  # type: ignore[no-untyped-def]
            if merges:
                return real_update(*args, **kwargs)
            merges.append(args[0])
            if case == "rebound":
                # After the save's routing read: the merge still writes the
                # transcript the slot left.
                a.linked_session_key = "dashboard:elsewhere"
                bind_transcript(state, a)
            applied = real_update(*args, **kwargs)
            _save_slot_to_history(state, b, force=True)  # queued on the released lock
            return applied

        monkeypatch.setattr(log, "update_metadata_if", _release_to_the_alias)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/a/autocompact", json={"pct": 60})
            assert resp.status == (409 if case == "rebound" else 200)
        assert merges == [key]
        assert log._read_metadata(key).get("autocompact_pct") == b.autocompact_pct == 60.0

    @pytest.mark.parametrize("path", ["merge", "full-save"])
    @pytest.mark.parametrize("rebind", ["moved-away", "joined-in-gap"])
    def test_a_queued_save_writes_its_own_transcripts_threshold(
        self, tmp_path, monkeypatch, path: str, rebind: str
    ) -> None:
        """A rebind while a save waits for the lock gives the slot another binding.

        A slot that left still writes the threshold of the transcript the save
        targets, and a slot whose key moved before its join writes the group's.
        """
        from test_cleared_project_not_resurrected import _make_state

        from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
        from kiro_crew.dashboard.transcript_binding import bind_transcript

        here, there = "dashboard:here", "dashboard:there"
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        log = state.conversation_log
        state.get_or_create_slot("peer", linked_session_key=there).autocompact_pct = 60.0
        slot = state.get_or_create_slot("slot", linked_session_key=here)
        slot.autocompact_pct = 40.0
        if rebind == "joined-in-gap":
            slot.linked_session_key = there  # the key moves now; the join runs in the lock below
        target = slot_history_key(slot)
        if path == "merge":
            log.update_metadata(target, {"folder_id": "f1"})
        else:
            slot.append("user", "hello")
            slot.drain()
        real_locked = log._locked
        rebound: list = []

        def _rebind_then_lock(*args, **kwargs):  # type: ignore[no-untyped-def]
            if not rebound:
                rebound.append(args[0])
                slot.linked_session_key = there
                bind_transcript(state, slot)
            return real_locked(*args, **kwargs)

        monkeypatch.setattr(log, "_locked", _rebind_then_lock)
        assert _save_slot_to_history(state, slot, force=True) is True
        assert rebound == [target]
        expected = 40.0 if rebind == "moved-away" else 60.0
        assert log._read_metadata(target).get("autocompact_pct") == expected

    def test_alias_slots_resolve_to_one_lock(self) -> None:
        from kiro_crew.dashboard.chat_handlers import _autocompact_txn_lock

        a = _ChatSlot("tab-a")
        b = _ChatSlot("tab-b")
        a.linked_session_key = "channel:shared:2"
        b.linked_session_key = "channel:shared:2"
        lock_a = _autocompact_txn_lock(slot_history_key(a))
        lock_b = _autocompact_txn_lock(slot_history_key(b))
        assert lock_a is lock_b, "alias slots must serialize on the transcript's one lock"


class TestLegacyMetadataDeleteWon:
    """The delete-won guard must cover LEGACY transcripts (no ``created_at``).

    An empty identity must not read as "fresh slot", so observation is its own bit and
    the missing-file witness fires; identity comparison still needs both ``created_at``.
    """

    def _state(self, tmp_path, monkeypatch):
        from kiro_crew.history import ConversationLog

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        sessions = MagicMock(count=0)
        return DashboardState(
            sessions=sessions,
            crons=MagicMock(
                list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})
            ),
            lessons=MagicMock(load_all=MagicMock(return_value=[])),
            start_time=0.0,
            conversation_log=ConversationLog(base_dir=tmp_path),
        )

    def test_deleted_legacy_session_is_not_resurrected(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.chat import _save_slot_to_history

        state = self._state(tmp_path, monkeypatch)
        slot = state.get_or_create_slot("legacy")
        # As a hydrate of a legacy transcript records it: metadata observed on
        # disk, but no ``created_at`` to record as the identity.
        slot._disk_meta_created_at = ""
        slot._disk_meta_observed = True
        slot.append("user", "post-delete activity", "msg msg-u")
        slot.drain()
        # The permanent delete wins the race (no file was ever written here,
        # which is exactly the deleted-file state the guard must witness).
        path = state.conversation_log._path(slot_history_key(slot))
        assert not path.exists()

        assert _save_slot_to_history(state, slot, force=True) is False
        assert not path.exists(), "the save recreated a permanently deleted legacy transcript"

    def test_existing_legacy_file_still_saves(self, tmp_path, monkeypatch):
        """A legacy observation must NOT refuse a save while the file exists.

        The file may even have gained a ``created_at`` since (a sibling's save
        stamps one in) — with no RECORDED identity to compare against, the
        guard fails open for the existing file, as documented.
        """
        from kiro_crew.dashboard.chat import _save_slot_to_history

        state = self._state(tmp_path, monkeypatch)
        slot = state.get_or_create_slot("legacy2")
        slot.append("user", "hello", "msg msg-u")
        slot.drain()
        # First save creates the file (and stamps a created_at into it).
        assert _save_slot_to_history(state, slot, force=True) is True
        # Rewind the slot to the legacy-hydrate observation state.
        slot._disk_meta_created_at = ""
        slot._disk_meta_observed = True
        slot.append("user", "more", "msg msg-u2")
        slot.drain()
        assert (
            _save_slot_to_history(state, slot, force=True) is True
        ), "a legacy observation false-positived delete-won against a live file"


class TestObservedBitRecordedAtEveryHydrationSite:
    """Every ``_disk_meta_created_at`` recording site must set the observed bit.

    The delete-won guard reads ``_disk_meta_observed``, so a site that skips the bit
    leaves legacy transcripts unprotected. This census pins every site structurally.
    """

    def test_every_identity_recording_site_sets_the_observed_bit(self) -> None:
        import pathlib

        import kiro_crew.dashboard as dash_pkg

        root = pathlib.Path(dash_pkg.__file__).parent
        missing: list = []
        for py in sorted(root.rglob("*.py")):
            lines = py.read_text(encoding="utf-8").splitlines()
            for i, line in enumerate(lines):
                stripped = line.strip()
                if stripped.startswith("#") or "._disk_meta_created_at = " not in line:
                    continue
                window = "\n".join(lines[max(0, i - 6) : i + 8])
                if "_disk_meta_observed" not in window:
                    missing.append(f"{py.relative_to(root)}:{i + 1}")
        assert not missing, (
            "hydration sites record the transcript identity without the "
            f"observed bit (delete-won guard skipped for legacy files): {missing}"
        )


class TestMidPersistRebindDoesNotSeedForeignSession:
    """A rebind the pin cannot see must not seed the foreign session's gate.

    A rebind AFTER the save's routing read writes the right transcript, but seeding
    from effective_session_key(slot) would hit another session; reauth can still pass.
    """

    @pytest.mark.asyncio
    async def test_rebind_after_saves_routing_read_returns_409_and_skips_seed(self) -> None:
        slot = _ChatSlot("test")
        slot.autocompact_pct = 40.0
        state = _mock_state(slot)

        async def _save_then_rebind(*args, **kwargs):
            # Simulate the narrow window: the durable write lands (True) and
            # the slot is rebound before control returns to the handler.
            slot.linked_session_key = "channel:elsewhere:9"
            return True

        with patch(
            "kiro_crew.dashboard.chat_handlers.save_slot_off_loop",
            new=AsyncMock(side_effect=_save_then_rebind),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/test/autocompact", json={"pct": 60})
                assert resp.status == 409
                data = await resp.json()
                assert data["code"] == "session_gone"
        # The live gate was never seeded — neither for the old session nor,
        # critically, for the foreign one the slot now resolves to.
        state.sessions.set_autocompact_pct.assert_not_called()
        # The rebound slot's field does not leak the value into the NEW
        # transcript's next ordinary flush.
        assert slot.autocompact_pct == 40.0


class TestSiblingFlushCannotStaleTheCommit:
    """An alias reads only a committed threshold, never the one a request is saving.

    The request stages its value in its own save and publishes it to the shared binding
    only once the save has run its commit hook, so a value that never lands is never
    seen: not by an alias's save, nor by a restore seeding the session's live gate.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("outcome", ["committed", "failed", "failed-after-commit"])
    async def test_an_alias_holds_the_committed_value_while_the_save_runs(
        self, outcome: str
    ) -> None:
        a, b, state = _alias_state("channel:shared:3")
        b.autocompact_pct = 40.0
        held_during_save: list = []
        lands = outcome != "failed"

        async def _save(*args, **kwargs):
            held_during_save.append((a.autocompact_pct, b.autocompact_pct))
            assert kwargs["autocompact_override"] == (60.0,)
            if lands:
                kwargs["after_commit_on_transcript"]()
            if outcome != "committed":
                raise OSError("disk full")
            return True

        with patch(
            "kiro_crew.dashboard.chat_handlers.save_slot_off_loop",
            new=AsyncMock(side_effect=_save),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/tab-a/autocompact", json={"pct": 60})
                assert resp.status == (200 if lands else 500)
        assert held_during_save == [(40.0, 40.0)]
        assert a.autocompact_pct == b.autocompact_pct == (60.0 if lands else 40.0)
        if lands:
            state.sessions.set_autocompact_pct.assert_called_once()
        else:
            state.sessions.set_autocompact_pct.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_refused_commit_leaves_the_group_alone(self) -> None:
        a, b, state = _alias_state("channel:shared:4")
        b.autocompact_pct = 40.0

        with patch(
            "kiro_crew.dashboard.chat_handlers.save_slot_off_loop",
            new=AsyncMock(return_value=False),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/tab-a/autocompact", json={"pct": 60})
                assert resp.status == 409
        assert a.autocompact_pct == 40.0
        assert b.autocompact_pct == 40.0, "refused transaction leaked the value to a sibling"
        state.sessions.set_autocompact_pct.assert_not_called()


class TestACancelledRequestLeavesNoCommit:
    """A request cancelled during its save leaves no commit for later saves to write.

    The real save shields its executor future, so the worker runs on after the
    request unwinds and may run the commit hook before or after the cancellation.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("hook", ["before-cancel", "after-cancel"])
    async def test_a_cancelled_request_drops_its_commit(self, hook: str) -> None:
        from kiro_crew.dashboard.chat_handlers import autocompact_commits

        slot = _ChatSlot("cancelled-threshold")
        slot.autocompact_pct = 40.0
        state = _mock_state(slot)
        history_key = slot_history_key(slot)
        entered, release, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
        hook_ran = asyncio.Event()
        workers: list[asyncio.Task[bool]] = []

        async def _shielded_save(*args, **kwargs):  # type: ignore[no-untyped-def]
            async def _worker() -> bool:
                await release.wait()
                kwargs["after_commit_on_transcript"]()
                hook_ran.set()
                await finish.wait()
                return True

            workers.append(asyncio.ensure_future(_worker()))
            entered.set()
            return await asyncio.shield(workers[0])

        raw = b'{"pct": 60}'
        body = streams.StreamReader(MagicMock(), 2**16, loop=asyncio.get_running_loop())
        body.feed_data(raw)
        body.feed_eof()
        request = make_mocked_request(
            "POST",
            f"/api/chat/slots/{slot.key}/autocompact",
            headers={"Content-Type": "application/json", "Content-Length": str(len(raw))},
            match_info={"slot": slot.key},
            app=_make_app(state),
            payload=body,
        )
        try:
            with patch(
                "kiro_crew.dashboard.chat_handlers.save_slot_off_loop",
                new=AsyncMock(side_effect=_shielded_save),
            ):
                handler = asyncio.ensure_future(api_chat_slot_autocompact(request))
                await asyncio.wait_for(entered.wait(), 30)
                if hook == "before-cancel":
                    release.set()
                    await asyncio.wait_for(hook_ran.wait(), 30)
                handler.cancel()
                release.set()
                finish.set()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(handler, 30)
                assert await asyncio.wait_for(workers[0], 30) is True
            assert hook_ran.is_set()
            assert history_key not in autocompact_commits
            assert slot.autocompact_pct == 40.0
            state.sessions.set_autocompact_pct.assert_not_called()
        finally:
            autocompact_commits.pop(history_key, None)


class TestSlotlessDeletionPreservesOverride:
    """History deletion preserves independently owned override state."""

    @pytest.mark.asyncio
    async def test_slotless_history_delete_preserves_the_override(self) -> None:
        """A transcript delete never proves cross-process override ownership."""
        from kiro_crew.dashboard.handlers.sessions import _remove_slot_for_history_key

        key = "dashboard_chat-77-1788240000"
        mgr = _manager()
        mgr.set_autocompact_pct(key, 55.0)
        state = MagicMock(spec=DashboardState)
        state._slots = {}
        state.conversation_log = None
        state.sessions = mgr
        state.conversation_log = None

        await _remove_slot_for_history_key(state, key)

        assert _override_of(mgr, key) == 55.0

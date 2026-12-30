"""Session snooze: the stored value checks and ``PATCH /api/chat/slots/{slot}/snooze``.

The route shares the mute toggle's fences, so these tests pin what is specific to
snooze: the instant it accepts (finite, 60 s to 366 days ahead), the codes it
refuses with, the pair it writes (``snooze_siblings.write_snooze_pair``, the two
snooze keys alone), and that an early wake keeps ``snooze_woke_at``. The clock is
``snooze_values.clock``, replaced per test.
"""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from slot_close_recreation_race_helpers import _Req

from kiro_crew.dashboard import snooze_values
from kiro_crew.dashboard.chat_folders import api_chat_slot_snooze
from kiro_crew.dashboard.chat_handlers import api_chat_slots_cleanup
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.wait import async_wait_until, default_timeout

NOW = 1_800_000_000.0
DAY = 86400.0
KEY = "chat-1-100"
URL = f"/api/chat/slots/{KEY}/snooze"


@pytest.fixture(autouse=True)
def _clock(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(snooze_values, "clock", lambda: NOW)


# ── The stored and requested values ──


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (NOW + 60, NOW + 60),
        (int(NOW) + 3600, NOW + 3600),
        (NOW + 366 * DAY, NOW + 366 * DAY),
        (None, None),
    ],
)
def test_parse_until_accepts_a_finite_instant_in_range(raw: object, expected: object) -> None:
    assert snooze_values.parse_until(raw, now=NOW) == expected


@pytest.mark.parametrize(
    "raw",
    [
        NOW + 59.5,
        NOW,
        NOW - 1,
        NOW + 366 * DAY + 1,
        True,
        False,
        "1800003600",
        [NOW + 3600],
        {"at": NOW + 3600},
        float("nan"),
        float("inf"),
        float("-inf"),
        10**400,
        snooze_values.INVALID,
    ],
)
def test_parse_until_refuses_everything_else(raw: object) -> None:
    assert snooze_values.parse_until(raw, now=NOW) is snooze_values.INVALID


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (NOW, NOW),
        (5, 5.0),
        (0, None),
        (-1.0, None),
        (True, None),
        ("1800000000", None),
        (float("nan"), None),
        (float("inf"), None),
        (10**400, None),
        (None, None),
    ],
)
def test_a_line_value_reads_as_positive_finite_seconds_or_unset(
    raw: object, expected: object
) -> None:
    assert snooze_values.snooze_epoch(raw) == expected


def test_kept_like_pinned_keeps_a_pinned_or_snoozed_tab_and_bounds_only_the_snooze() -> None:
    assert snooze_values.kept_like_pinned(True, None)
    assert snooze_values.kept_like_pinned(False, NOW)
    assert not snooze_values.kept_like_pinned(False, None)
    assert not snooze_values.kept_like_pinned(False, "soon")
    assert not snooze_values.kept_like_pinned(False, NOW, snooze_room=False)
    assert snooze_values.kept_like_pinned(True, NOW, snooze_room=False)


# ── The route ──


def _make_app(state: MagicMock, *, declared_app: str = "", internal_auth: bool = False):
    app = web.Application()
    app["state"] = state

    @web.middleware
    async def _publish_identity(request: web.Request, handler):
        request["app"] = declared_app
        request["user"] = "local-app"
        request["internal_auth"] = internal_auth
        request["is_dashboard_user"] = declared_app == "" and not internal_auth
        return await handler(request)

    app.middlewares.append(_publish_identity)
    app.router.add_patch("/api/chat/slots/{slot}/snooze", api_chat_slot_snooze)
    return app


def _state(slot: _ChatSlot, *, line: tuple[dict[str, Any], bool] | None = None) -> MagicMock:
    """A mocked state whose log answers the route's line read.

    By default the line holds the slot's own pair at the time of the read, so a test
    that does not care about the line sees the pair it set. *line* replaces the answer.
    """
    state = MagicMock()
    state._slots = {slot.key: slot}
    state.push_slot_patch = MagicMock()

    def _read(_key: str) -> tuple[dict[str, Any], bool]:
        if line is not None:
            return line
        stored = {"snoozed_until": slot.snoozed_until, "snooze_woke_at": slot.snooze_woke_at}
        return {k: v for k, v in stored.items() if v is not None}, True

    state.conversation_log.get_metadata_status = MagicMock(side_effect=_read)
    return state


def _fences(*, attributable: bool = True):
    fences = [
        patch("kiro_crew.dashboard.chat_folders.member_slot_write_refused", return_value=None),
        patch("kiro_crew.dashboard.chat_folders.deny_app_slot_access", return_value=None),
        patch("kiro_crew.dashboard.chat_folders.app_owns_transcript", return_value=True),
        patch("kiro_crew.dashboard.chat_folders._effective_request_app", return_value=""),
    ]
    if attributable:
        fences.append(
            patch(
                "kiro_crew.dashboard.chat_folders.refuse_unattributable_caller", return_value=None
            )
        )
    return fences


class _Patched:
    """Enter every patch in *patches*, and the pair-write stand-in *save* when given."""

    def __init__(self, patches: list[Any], save: Any = None) -> None:
        self._patches = list(patches)
        if save is not None:
            self._patches.append(patch("kiro_crew.dashboard.chat_folders.write_snooze_pair", save))

    def __enter__(self) -> None:
        for p in self._patches:
            p.start()

    def __exit__(self, *exc: object) -> None:
        for p in reversed(self._patches):
            p.stop()


async def _send(state: MagicMock, *, json: object = None, data: str | None = None, **app_kwargs):
    app = _make_app(state, **app_kwargs)
    async with TestClient(TestServer(app)) as client:
        if data is not None:
            resp = await client.patch(URL, data=data, headers={"Content-Type": "application/json"})
        else:
            resp = await client.patch(URL, json=json)
        return resp.status, await resp.json()


def _committing_save(seen: dict[str, object], slot: _ChatSlot):
    """A ``write_snooze_pair`` stand-in that records its call, then commits."""

    async def _write(_state, _slot, _history_key, pair, *, expected=None, same_file=None, apply):
        seen["live_during_write"] = slot.snoozed_until
        seen["pair"] = pair
        seen["expected"] = expected
        if same_file is not None:
            same_file.clear()
        apply()
        return None

    return _write


class TestRefusals:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "caller", [{"internal_auth": True}, {"declared_app": "issue-radar"}], ids=["agent", "app"]
    )
    async def test_an_agent_or_app_caller_is_refused_before_any_write(self, caller) -> None:
        slot = _ChatSlot(KEY)
        state = _state(slot)
        save = AsyncMock(return_value=None)
        with _Patched(_fences(), save):
            status, body = await _send(state, json={"until": NOW + 3600}, **caller)
        assert (status, body["code"]) == (403, "snooze_user_only")
        assert slot.snoozed_until is None
        save.assert_not_called()
        state.push_slot_patch.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_unattributable_caller_is_refused(self) -> None:
        """A caller that names a dashboard slot that is gone cannot be attributed."""
        slot = _ChatSlot(KEY)
        state = _state(slot)
        save = AsyncMock(return_value=None)
        app = _make_app(state)
        with _Patched(_fences(attributable=False), save):
            async with TestClient(TestServer(app)) as client:
                resp = await client.patch(
                    URL,
                    json={"until": NOW + 3600},
                    headers={"X-Session-Key": "dashboard:chat-9-gone"},
                )
                status, body = resp.status, await resp.json()
        assert (status, body["code"]) == (403, "caller_unattributable")
        assert slot.snoozed_until is None
        save.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {"until": NOW + 59},
            {"until": NOW - 10},
            {"until": NOW + 366 * DAY + 1},
            {"until": True},
            {"until": "tomorrow"},
            {"until": [NOW + 3600]},
            {},
        ],
        ids=["under-60s", "past", "over-366-days", "bool", "string", "list", "missing"],
    )
    async def test_an_invalid_instant_is_400(self, body: dict) -> None:
        slot = _ChatSlot(KEY)
        state = _state(slot)
        save = AsyncMock(return_value=None)
        with _Patched(_fences(), save):
            status, reply = await _send(state, json=body)
        assert (status, reply["code"]) == (400, "snooze_until_invalid")
        assert slot.snoozed_until is None
        save.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
    async def test_a_non_finite_number_is_400(self, literal: str) -> None:
        """The shared JSON parser accepts these literals, so the route must refuse them."""
        slot = _ChatSlot(KEY)
        save = AsyncMock(return_value=None)
        with _Patched(_fences(), save):
            status, reply = await _send(_state(slot), data='{"until": %s}' % literal)
        assert (status, reply["code"]) == (400, "snooze_until_invalid")
        save.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_write_that_raises_is_503_and_changes_nothing(self) -> None:
        slot = _ChatSlot(KEY)
        slot._dirty = False
        state = _state(slot)
        with _Patched(_fences(), AsyncMock(side_effect=OSError("disk full"))):
            status, body = await _send(state, json={"until": NOW + 3600})
        assert (status, body["code"]) == (503, "snooze_save_failed")
        assert slot.snoozed_until is None
        # No dirty mark: the next flush would save this tab's marks in full.
        assert not slot._dirty
        state.push_slot_patch.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reason", ["rebound", "moved", "not written"])
    async def test_a_write_that_does_not_commit_is_409(self, reason: str) -> None:
        slot = _ChatSlot(KEY)
        slot._dirty = False
        state = _state(slot)
        with _Patched(_fences(), AsyncMock(return_value=reason)):
            status, body = await _send(state, json={"until": NOW + 3600})
        assert (status, body["code"]) == (409, "session_gone")
        assert body["error"] == "session was deleted or rebound"
        assert slot.snoozed_until is None and not slot._dirty
        state.push_slot_patch.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_transcript_with_no_line_is_409_cannot_be_saved_yet(self) -> None:
        slot = _ChatSlot(KEY)
        state = _state(slot)
        with _Patched(_fences(), AsyncMock(return_value="no line")):
            status, body = await _send(state, json={"until": NOW + 3600})
        assert (status, body["code"]) == (409, "session_gone")
        assert "cannot be saved yet" in body["error"]
        assert slot.snoozed_until is None
        state.push_slot_patch.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_route_writes_only_the_pair_under_the_transcript_lock(self) -> None:
        """The real pair write: two keys, ``require_write``, no ``require_existing``."""
        slot = _ChatSlot(KEY)
        slot.snooze_woke_at = NOW - DAY
        state = _state(slot)
        calls: list[tuple[str, dict, dict]] = []

        def _update_metadata_if(key: str, fields: dict, guard, **kwargs: Any) -> bool:
            calls.append((key, fields, kwargs))
            assert guard({"title": "t", "pinned": True, "snooze_woke_at": NOW - DAY})
            kwargs["after_commit_under_lock"]()
            return True

        state.conversation_log.update_metadata_if = MagicMock(side_effect=_update_metadata_if)
        with _Patched(_fences()):
            status, body = await _send(state, json={"until": NOW + 3600})
        assert status == 200, body
        [(key, fields, kwargs)] = calls
        assert key == slot_history_key(slot)
        assert fields == {"snoozed_until": NOW + 3600, "snooze_woke_at": NOW - DAY}
        assert kwargs["require_write"] is True and "require_existing" not in kwargs
        assert kwargs["durable"] is True
        assert (slot.snoozed_until, slot.snooze_woke_at) == (NOW + 3600, NOW - DAY)


class TestSnoozeAndEarlyWake:
    @pytest.mark.asyncio
    async def test_a_snooze_is_staged_then_applied_after_commit_and_published(self) -> None:
        slot = _ChatSlot(KEY)
        slot.snooze_woke_at = NOW - DAY
        state = _state(slot)
        seen: dict[str, object] = {}
        with _Patched(_fences(), _committing_save(seen, slot)):
            status, body = await _send(state, json={"until": NOW + 3600})
        assert status == 200
        assert body == {"ok": True, "snoozed_until": NOW + 3600, "changed": True}
        assert seen == {
            "live_during_write": None,
            "pair": (NOW + 3600, NOW - DAY),
            "expected": (None, NOW - DAY),
        }
        assert slot.snoozed_until == NOW + 3600
        assert slot.snooze_woke_at == NOW - DAY
        state.push_slot_patch.assert_called_once_with(KEY, ("snoozed_until",))

    @pytest.mark.asyncio
    async def test_an_early_wake_clears_the_snooze_and_keeps_the_last_wake_time(self) -> None:
        slot = _ChatSlot(KEY)
        slot.snoozed_until = NOW + 3600
        slot.snooze_woke_at = NOW - DAY
        state = _state(slot)
        seen: dict[str, object] = {}
        with _Patched(_fences(), _committing_save(seen, slot)):
            status, body = await _send(state, json={"until": None})
        assert status == 200
        assert body == {"ok": True, "snoozed_until": None, "changed": True}
        assert seen["pair"] == (None, NOW - DAY)
        assert (slot.snoozed_until, slot.snooze_woke_at) == (None, NOW - DAY)
        state.push_slot_patch.assert_called_once_with(KEY, ("snoozed_until",))
        state.notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_same_instant_again_writes_and_publishes_nothing(self) -> None:
        slot = _ChatSlot(KEY)
        slot.snoozed_until = NOW + 3600
        state = _state(slot)
        save = AsyncMock(return_value=None)
        with _Patched(_fences(), save):
            status, body = await _send(state, json={"until": NOW + 3600})
        assert status == 200
        assert body == {"ok": True, "snoozed_until": NOW + 3600, "changed": False}
        save.assert_not_called()
        state.push_slot_patch.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_answer_comes_from_the_line_and_not_from_the_tabs_copy(self) -> None:
        """A tab whose copy is unset while its line is due: an early wake changes it."""
        slot = _ChatSlot(KEY)
        state = _state(slot, line=({"snoozed_until": NOW + 60, "snooze_woke_at": NOW - DAY}, True))
        seen: dict[str, object] = {}
        with _Patched(_fences(), _committing_save(seen, slot)):
            status, body = await _send(state, json={"until": None})
        assert status == 200
        assert body == {"ok": True, "snoozed_until": None, "changed": True}
        assert seen["pair"] == (None, NOW - DAY)
        assert slot._snooze_key == slot_history_key(slot)

    @pytest.mark.asyncio
    async def test_a_line_that_cannot_be_read_is_503_and_writes_nothing(self) -> None:
        slot = _ChatSlot(KEY)
        slot.snoozed_until = NOW + 3600
        state = _state(slot, line=({}, False))
        save = AsyncMock(return_value=None)
        with _Patched(_fences(), save):
            status, body = await _send(state, json={"until": None})
        assert (status, body["code"]) == (503, "snooze_save_failed")
        assert slot._snooze_key is None
        save.assert_not_called()
        state.push_slot_patch.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("read", ["unreadable", "raises"])
    async def test_a_stamped_copy_whose_line_cannot_be_read_is_503(self, read: str) -> None:
        """An older stamp does not stand in for a read that fails now."""
        slot = _ChatSlot(KEY)
        slot.snoozed_until = NOW + 3600
        slot._snooze_key = slot_history_key(slot)
        state = _state(slot, line=({}, False))
        if read == "raises":
            state.conversation_log.get_metadata_status = MagicMock(side_effect=OSError("disk"))
        save = AsyncMock(return_value=None)
        with _Patched(_fences(), save):
            status, body = await _send(state, json={"until": NOW + 3600})
        assert (status, body["code"]) == (503, "snooze_save_failed")
        assert slot._snooze_key is None
        assert slot.snoozed_until == NOW + 3600
        save.assert_not_called()
        state.push_slot_patch.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_stale_expected_created_stamp_is_409(self) -> None:
        slot = _ChatSlot(KEY)
        state = _state(slot)
        save = AsyncMock(return_value=None)
        with _Patched(_fences(), save):
            status, body = await _send(
                state, json={"until": NOW + 3600, "expected_created": "not-this-session"}
            )
        assert (status, body["code"]) == (409, "session_gone")
        save.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_unknown_slot_is_404(self) -> None:
        state = MagicMock()
        state._slots = {}
        with _Patched(_fences()):
            status, body = await _send(state, json={"until": NOW + 3600})
        assert status == 404
        assert body["code"] == "slot_not_found"


# ── The write against a retraction of the tab ──


def _real_state(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    # No auto-nudge service, so Clean up reads no loop as armed.
    monkeypatch.setattr("kiro_crew.autonudge._INSTANCE", None)
    return _make_state(tmp_path)


def _stage_idle_line(state, slot: _ChatSlot) -> None:
    """Give *slot* one old message and its line. Run it off the loop (K20)."""
    slot.created_at = "2020-01-01T00:00:00+00:00"
    slot.append("user", "hello", ts="2020-01-01T00:00:00+00:00")
    slot.drain()
    assert _save_slot_to_history(state, slot, force=True)


class TestRetraction:
    @pytest.mark.asyncio
    async def test_a_transcript_recreated_under_the_same_key_is_409_and_writes_nothing(
        self, tmp_path, monkeypatch
    ) -> None:
        state = _real_state(tmp_path, monkeypatch)
        slot = state.get_or_create_slot(KEY)
        slot.created_at = "2020-01-01T00:00:00+00:00"
        await asyncio.to_thread(_stage_idle_line, state, slot)
        log = state.conversation_log
        history_key = slot_history_key(slot)
        assert slot._disk_meta_created_at == slot.created_at
        assert slot._disk_meta_key == history_key
        await asyncio.to_thread(log.delete_session, history_key)
        await asyncio.to_thread(log.append, history_key, "user", "replacement")
        await asyncio.to_thread(
            log.update_metadata,
            history_key,
            {"created_at": "2025-01-01T00:00:00+00:00"},
        )
        before = await asyncio.to_thread(log.get_metadata, history_key)
        assert before["created_at"] != slot._disk_meta_created_at
        push = MagicMock(wraps=state.push_slot_patch)
        monkeypatch.setattr(state, "push_slot_patch", push)

        with _Patched(_fences()):
            status, body = await _send(state, json={"until": NOW + 3600})

        assert status == 409, body
        assert body["code"] == "session_gone"
        assert await asyncio.to_thread(log.get_metadata, history_key) == before
        push.assert_not_called()

    @pytest.mark.asyncio
    async def test_cleanup_defers_a_tab_while_its_snooze_write_runs(
        self, tmp_path, monkeypatch
    ) -> None:
        """The pair write is a guarded history write, so Clean up sees it and defers.

        The write parks on its worker after its guard passed, before its commit, so
        the live tab still reads as not snoozed and as idle. A Clean up that cannot
        see the write archives the tab, and the commit then lands on a popped slot.
        """
        state = _real_state(tmp_path, monkeypatch)
        slot = state.get_or_create_slot(KEY)
        await asyncio.to_thread(_stage_idle_line, state, slot)
        log = state.conversation_log
        reached, release = threading.Event(), threading.Event()
        real_write = log.update_metadata_if

        def _parked_write(key: str, fields: dict, guard: Any, **kwargs: Any) -> bool:
            def _guard_then_park(meta: dict) -> bool:
                accepted = guard(meta)
                reached.set()
                assert release.wait(default_timeout()), "the test never released the write"
                return accepted

            return real_write(key, fields, _guard_then_park, **kwargs)

        monkeypatch.setattr(log, "update_metadata_if", _parked_write)
        pending: list[asyncio.Future[Any]] = []
        with _Patched(_fences()):
            snooze = asyncio.ensure_future(_send(state, json={"until": NOW + 3600}))
            pending.append(snooze)
            try:
                await async_wait_until(reached.is_set, describe=lambda: "the pair write parked")
                cleanup = asyncio.ensure_future(api_chat_slots_cleanup(_Req(state, KEY)))
                pending.append(cleanup)
                await async_wait_until(lambda: cleanup.done() or state._slots.get(KEY) is not slot)
                assert state._slots.get(KEY) is slot, "Clean up archived the tab mid-write"
                reply = json.loads((await cleanup).text)
                assert KEY in reply["failed"] and KEY not in reply["keys"]
            finally:
                release.set()
                await asyncio.wait(pending, timeout=default_timeout())
        status, body = snooze.result()
        assert status == 200, body
        assert body["snoozed_until"] == NOW + 3600
        assert slot.snoozed_until == NOW + 3600
        line = await asyncio.to_thread(log.get_metadata, slot_history_key(slot))
        assert line["snoozed_until"] == NOW + 3600

    @pytest.mark.asyncio
    async def test_snooze_on_a_closing_tab_is_refused_and_writes_nothing(
        self, tmp_path, monkeypatch
    ) -> None:
        """A close holds the fence while it waits for guarded writes; no write starts then."""
        state = _real_state(tmp_path, monkeypatch)
        slot = state.get_or_create_slot(KEY)
        await asyncio.to_thread(_stage_idle_line, state, slot)
        log = state.conversation_log
        history_key = slot_history_key(slot)
        before = await asyncio.to_thread(log.get_metadata, history_key)
        dispatched = MagicMock(wraps=log.update_metadata_if)
        monkeypatch.setattr(log, "update_metadata_if", dispatched)
        slot._dirty = False
        slot.begin_close()
        try:
            with _Patched(_fences()):
                status, body = await _send(state, json={"until": NOW + 3600})
        finally:
            slot.cancel_close()
        assert (status, body["code"]) == (409, "session_gone")
        dispatched.assert_not_called()
        assert await asyncio.to_thread(log.get_metadata, history_key) == before
        assert slot.snoozed_until is None and not slot._dirty

    @pytest.mark.asyncio
    async def test_a_repeated_snooze_on_a_closing_tab_is_refused(
        self, tmp_path, monkeypatch
    ) -> None:
        state = _real_state(tmp_path, monkeypatch)
        slot = state.get_or_create_slot(KEY)
        await asyncio.to_thread(_stage_idle_line, state, slot)
        log = state.conversation_log
        history_key = slot_history_key(slot)
        with _Patched(_fences()):
            first_status, first_body = await _send(state, json={"until": NOW + 3600})
        assert first_status == 200, first_body
        before = await asyncio.to_thread(log.get_metadata, history_key)
        dispatched = MagicMock(wraps=log.update_metadata_if)
        push_slot_patch = MagicMock(wraps=state.push_slot_patch)
        monkeypatch.setattr(log, "update_metadata_if", dispatched)
        monkeypatch.setattr(state, "push_slot_patch", push_slot_patch)
        slot._dirty = False
        slot.begin_close()
        try:
            with _Patched(_fences()):
                status, body = await _send(state, json={"until": NOW + 3600})
        finally:
            slot.cancel_close()
        assert (status, body.get("code")) == (409, "session_gone"), body
        dispatched.assert_not_called()
        push_slot_patch.assert_not_called()
        assert await asyncio.to_thread(log.get_metadata, history_key) == before
        assert slot.snoozed_until == NOW + 3600
        assert not slot._dirty

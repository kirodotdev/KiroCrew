"""Session snooze: the stored value checks and ``PATCH /api/chat/slots/{slot}/snooze``.

The route shares the mute toggle's fences and commit tail, so these tests pin what
is specific to snooze: the instant it accepts (finite, 60 s to 366 days ahead), the
codes it refuses with, the staged ``snooze_override`` pair, and that an early wake
keeps ``snooze_woke_at``. The clock is ``snooze_values.clock``, replaced per test.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard import snooze_values
from kiro_crew.dashboard.chat_folders import api_chat_slot_snooze
from kiro_crew.dashboard.state import _ChatSlot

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


def _state(slot: _ChatSlot) -> MagicMock:
    state = MagicMock()
    state._slots = {slot.key: slot}
    state.push_slot_patch = MagicMock()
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
    """Enter every patch in *patches*, and the save stand-in *save* when given."""

    def __init__(self, patches: list[Any], save: Any = None) -> None:
        self._patches = list(patches)
        if save is not None:
            self._patches.append(patch("kiro_crew.dashboard.chat_folders.save_slot_off_loop", save))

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
    async def _save(*args, **kwargs):
        seen["live_during_save"] = slot.snoozed_until
        seen["snooze_override"] = kwargs.get("snooze_override")
        seen["muted_override"] = kwargs.get("muted_override")
        kwargs["after_commit_under_lock"]()
        return True

    return _save


class TestRefusals:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "caller", [{"internal_auth": True}, {"declared_app": "issue-radar"}], ids=["agent", "app"]
    )
    async def test_an_agent_or_app_caller_is_refused_before_any_write(self, caller) -> None:
        slot = _ChatSlot(KEY)
        state = _state(slot)
        save = AsyncMock(return_value=True)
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
        save = AsyncMock(return_value=True)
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
        save = AsyncMock(return_value=True)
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
        save = AsyncMock(return_value=True)
        with _Patched(_fences(), save):
            status, reply = await _send(_state(slot), data='{"until": %s}' % literal)
        assert (status, reply["code"]) == (400, "snooze_until_invalid")
        save.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_save_that_raises_is_503_and_changes_nothing(self) -> None:
        slot = _ChatSlot(KEY)
        state = _state(slot)
        with _Patched(_fences(), AsyncMock(side_effect=OSError("disk full"))):
            status, body = await _send(state, json={"until": NOW + 3600})
        assert (status, body["code"]) == (503, "snooze_save_failed")
        assert slot.snoozed_until is None
        state.push_slot_patch.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("saved", [False, True], ids=["refused", "uncommitted"])
    async def test_a_save_that_does_not_commit_is_409(self, saved: bool) -> None:
        slot = _ChatSlot(KEY)
        state = _state(slot)
        with _Patched(_fences(), AsyncMock(return_value=saved)):
            status, body = await _send(state, json={"until": NOW + 3600})
        assert (status, body["code"]) == (409, "session_gone")
        assert slot.snoozed_until is None
        state.push_slot_patch.assert_not_called()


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
            "live_during_save": None,
            "snooze_override": (NOW + 3600, NOW - DAY),
            "muted_override": None,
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
        assert seen["snooze_override"] == (None, NOW - DAY)
        assert (slot.snoozed_until, slot.snooze_woke_at) == (None, NOW - DAY)
        state.push_slot_patch.assert_called_once_with(KEY, ("snoozed_until",))
        state.notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_same_instant_again_writes_and_publishes_nothing(self) -> None:
        slot = _ChatSlot(KEY)
        slot.snoozed_until = NOW + 3600
        state = _state(slot)
        save = AsyncMock(return_value=True)
        with _Patched(_fences(), save):
            status, body = await _send(state, json={"until": NOW + 3600})
        assert status == 200
        assert body == {"ok": True, "snoozed_until": NOW + 3600, "changed": False}
        save.assert_not_called()
        state.push_slot_patch.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_stale_expected_created_stamp_is_409(self) -> None:
        slot = _ChatSlot(KEY)
        state = _state(slot)
        save = AsyncMock(return_value=True)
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

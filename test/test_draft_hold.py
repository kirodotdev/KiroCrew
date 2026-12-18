"""An app send that asks to wait while a person drafts: the draft flag and the hold.

The flag rides the presence channel (``PresenceRegistry``), driven here with an
explicit clock; the hold is ``draft_hold.hold_answer`` and ``POST /api/chat``.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard import draft_hold
from kiro_crew.shared_crew.collab import PRESENCE_TTL_SECONDS, Activity
from kiro_crew.shared_crew.contracts import (
    DisplaySnapshot,
    Principal,
    PrincipalKind,
    Provenance,
    principal_id_for,
)
from kiro_crew.shared_crew.presence import (
    DRAFT_IDLE_SECONDS,
    KEPT_DRAFT_MAX_SECONDS,
    MAX_KEPT_DRAFTS,
    PresenceRegistry,
    handle_activity_frame,
    handle_kept_draft_frame,
    kept_draft_refused_frame,
)

OWNER = Principal(
    id=principal_id_for("local", "machine", "owner"),
    kind=PrincipalKind.HUMAN,
    provider="local",
    issuer="machine",
    subject="owner",
    provenance=Provenance.LOCAL_OPERATOR,
    display=DisplaySnapshot(name="Owner", login="owner"),
)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def registry(clock: _Clock) -> PresenceRegistry:
    return PresenceRegistry(clock=clock, wall_clock=clock)


# -- the flag ---------------------------------------------------------------------------


def test_typing_opens_the_draft_and_the_entry_ttl_ends_it(registry, clock):
    assert registry.draft_open_seconds("s1") == 0
    registry.report("tab", OWNER, "s1", Activity.TYPING)
    assert registry.draft_open_seconds("s1") == PRESENCE_TTL_SECONDS
    clock.now += PRESENCE_TTL_SECONDS
    assert registry.draft_open_seconds("s1") == 0


def test_the_open_flag_keeps_the_draft_and_a_report_without_it_closes(registry, clock):
    registry.report("tab", OWNER, "s1", Activity.TYPING)
    clock.now += 5
    registry.report("tab", OWNER, "s1", Activity.VIEWING, draft_open=True)
    assert registry.draft_open_seconds("s1") == PRESENCE_TTL_SECONDS
    clock.now += 5
    registry.report("tab", OWNER, "s1", Activity.IDLE, draft_open=True)
    clock.now += 2
    assert registry.draft_open_seconds("s1") == PRESENCE_TTL_SECONDS - 2
    clock.now += 3
    # A tab that forgot its draft (a remount) reports without the flag: closed.
    registry.report("tab", OWNER, "s1", Activity.VIEWING)
    assert registry.draft_open_seconds("s1") == 0


def test_an_open_draft_lapses_a_minute_after_the_last_keystroke(registry, clock):
    registry.report("tab", OWNER, "s1", Activity.TYPING)
    for _ in range(DRAFT_IDLE_SECONDS // 10 - 1):
        clock.now += 10
        registry.report("tab", OWNER, "s1", Activity.VIEWING, draft_open=True)
    assert registry.draft_open_seconds("s1") == 10
    clock.now += 10
    registry.report("tab", OWNER, "s1", Activity.VIEWING, draft_open=True)
    assert registry.draft_open_seconds("s1") == 0
    clock.now += 3
    registry.report("tab", OWNER, "s1", Activity.TYPING)
    assert registry.draft_open_seconds("s1") == PRESENCE_TTL_SECONDS


def test_an_open_report_on_a_new_connection_starts_its_own_window(registry, clock):
    registry.report("tab", OWNER, "s1", Activity.VIEWING, draft_open=True)
    assert registry.draft_open_seconds("s1") == PRESENCE_TTL_SECONDS
    for left in (PRESENCE_TTL_SECONDS, DRAFT_IDLE_SECONDS - 40, 0):
        clock.now += 20
        registry.report("tab", OWNER, "s1", Activity.VIEWING, draft_open=True)
        assert registry.draft_open_seconds("s1") == left


def test_a_plain_report_never_opens_a_draft(registry):
    registry.report("tab", OWNER, "s1", Activity.VIEWING)
    assert registry.draft_open_seconds("s1") == 0


def test_moving_to_another_session_closes_the_draft_there(registry, clock):
    registry.report("tab", OWNER, "s1", Activity.TYPING)
    clock.now += 3
    registry.report("tab", OWNER, "s2", Activity.VIEWING)
    assert registry.draft_open_seconds("s1") == 0
    assert registry.draft_open_seconds("s2") == 0


def test_closing_and_disconnecting_end_the_draft(registry):
    registry.report("a", OWNER, "s1", Activity.TYPING)
    registry.report("b", OWNER, "s1", Activity.TYPING)
    registry.close_draft("a", "s1")
    assert registry.draft_open_seconds("s1") > 0
    registry.close_draft("b", "other")
    assert registry.draft_open_seconds("s1") > 0
    registry.disconnect("b")
    assert registry.draft_open_seconds("s1") == 0


def test_an_unknown_principal_never_counts_as_drafting(registry):
    registry.report("tab", Principal.unknown(), "s1", Activity.TYPING)
    assert registry.draft_open_seconds("s1") == 0


def test_an_empty_draft_frame_inside_the_spacing_still_closes(clock):
    state = MagicMock()
    state._slots = {"s1": object()}
    state._shared_crew_presence = PresenceRegistry(clock=clock, wall_clock=clock)
    state._shared_crew_typing_lease = None
    frame = {"type": "shared_crew.activity", "session_key": "s1", "activity": "typing"}
    handle_activity_frame(state, "tab", OWNER, frame, dashboard_user=True)
    assert draft_hold.owner_drafting(state, "s1")
    clock.now += 0.5
    empty = {**frame, "activity": "viewing", "draft": "empty"}
    handle_activity_frame(state, "tab", OWNER, empty, dashboard_user=True)
    assert not draft_hold.owner_drafting(state, "s1")


def test_an_open_frame_reaches_the_registry(clock):
    state = MagicMock()
    state._slots = {"s1": object()}
    state._shared_crew_presence = PresenceRegistry(clock=clock, wall_clock=clock)
    state._shared_crew_typing_lease = None
    frame = {"session_key": "s1", "activity": "viewing", "draft": "open"}
    handle_activity_frame(state, "tab", OWNER, frame, dashboard_user=True)
    assert draft_hold.owner_drafting(state, "s1")


# -- kept drafts ------------------------------------------------------------------------


def test_a_kept_draft_outlasts_the_idle_window_until_cleared(registry, clock):
    assert registry.keep_draft("tab", OWNER, "s1", True).accepted
    registry.keep_draft("tab", OWNER, "s2", True)
    clock.now += DRAFT_IDLE_SECONDS * 10
    registry.sweep()
    assert registry.draft_open_seconds("s1") == PRESENCE_TTL_SECONDS
    assert registry.draft_open_seconds("s2") == PRESENCE_TTL_SECONDS
    registry.keep_draft("tab", OWNER, "s1", False)
    assert registry.draft_open_seconds("s1") == 0
    assert registry.draft_open_seconds("s2") == PRESENCE_TTL_SECONDS


def test_a_kept_draft_stops_holding_sends_past_its_ceiling(registry, clock):
    state = MagicMock()
    state._shared_crew_presence = registry
    body = {"hold_for_draft": True}
    registry.keep_draft("tab", OWNER, "s1", True)
    clock.now += KEPT_DRAFT_MAX_SECONDS - 1
    assert registry.draft_open_seconds("s1") == 1
    assert draft_hold.hold_answer(state, "s1", body, person_send=False).status == 409
    clock.now += 1
    assert registry.draft_open_seconds("s1") == 0
    assert draft_hold.hold_answer(state, "s1", body, person_send=False) is None


def test_a_fresh_open_report_renews_a_kept_draft(registry, clock):
    registry.keep_draft("tab", OWNER, "s1", True)
    clock.now += KEPT_DRAFT_MAX_SECONDS - 10
    registry.keep_draft("tab", OWNER, "s1", True)
    clock.now += 20
    assert registry.draft_open_seconds("s1") == PRESENCE_TTL_SECONDS
    clock.now += KEPT_DRAFT_MAX_SECONDS - 20
    assert registry.draft_open_seconds("s1") == 0
    registry.keep_draft("tab", OWNER, "s1", True)
    assert registry.draft_open_seconds("s1") == PRESENCE_TTL_SECONDS


def test_a_lapsed_kept_draft_leaves_the_activity_lapse_alone(registry, clock):
    registry.keep_draft("kept", OWNER, "s1", True)
    clock.now += KEPT_DRAFT_MAX_SECONDS
    registry.report("tab", OWNER, "s1", Activity.TYPING)
    for _ in range(DRAFT_IDLE_SECONDS // 10 - 1):
        clock.now += 10
        registry.report("tab", OWNER, "s1", Activity.VIEWING, draft_open=True)
    assert registry.draft_open_seconds("s1") == 10
    clock.now += 10
    registry.report("tab", OWNER, "s1", Activity.VIEWING, draft_open=True)
    assert registry.draft_open_seconds("s1") == 0


def test_reporting_another_session_leaves_kept_drafts_open(registry):
    registry.keep_draft("tab", OWNER, "s1", True)
    registry.report("tab", OWNER, "s2", Activity.VIEWING)
    registry.close_draft("tab", "s1")
    assert registry.draft_open_seconds("s1") > 0


def test_disconnecting_ends_kept_drafts(registry):
    registry.keep_draft("a", OWNER, "s1", True)
    registry.keep_draft("b", OWNER, "s1", True)
    registry.disconnect("a")
    assert registry.draft_open_seconds("s1") > 0
    registry.disconnect("b")
    assert registry.draft_open_seconds("s1") == 0


def test_an_unknown_principal_keeps_no_draft_that_counts(registry):
    registry.keep_draft("tab", Principal.unknown(), "s1", True)
    assert registry.draft_open_seconds("s1") == 0


def test_kept_drafts_are_bounded_per_connection_and_clearing_frees_room(registry):
    for n in range(MAX_KEPT_DRAFTS):
        assert registry.keep_draft("tab", OWNER, f"s{n}", True).accepted
    assert registry.keep_draft("tab", OWNER, "s0", True).accepted
    assert registry.keep_draft("tab", OWNER, "one-more", True).reason == "registry_full"
    registry.keep_draft("tab", OWNER, "s0", False)
    assert registry.keep_draft("tab", OWNER, "one-more", True).accepted


def test_kept_draft_connections_are_bounded(clock):
    registry = PresenceRegistry(clock=clock, wall_clock=clock, max_connections=1)
    assert registry.keep_draft("a", OWNER, "s1", True).accepted
    assert registry.keep_draft("b", OWNER, "s1", True).reason == "registry_full"
    assert registry.keep_draft("b", OWNER, "s1", False).accepted


def _frame_state(clock):
    state = MagicMock()
    state._slots = {"s1": object()}
    state._shared_crew_presence = PresenceRegistry(clock=clock, wall_clock=clock)
    return state


def test_a_kept_draft_frame_holds_only_for_a_dashboard_user(clock):
    state = _frame_state(clock)
    frame = {"type": "shared_crew.kept_draft", "session_key": "s1", "draft": "open"}
    assert not handle_kept_draft_frame(state, "tab", OWNER, frame, dashboard_user=False).accepted
    assert handle_kept_draft_frame(state, "tab", OWNER, frame, dashboard_user=True).accepted
    assert draft_hold.owner_drafting(state, "s1")
    empty = {**frame, "draft": "empty"}
    assert handle_kept_draft_frame(state, "tab", OWNER, empty, dashboard_user=True).accepted
    assert not draft_hold.owner_drafting(state, "s1")


def test_only_a_cap_refusal_earns_a_refused_reply(clock):
    state = _frame_state(clock)
    frame = {"type": "shared_crew.kept_draft", "session_key": "s1", "draft": "open"}
    for n in range(MAX_KEPT_DRAFTS):
        held = {**frame, "session_key": f"k{n}"}
        result = handle_kept_draft_frame(state, "tab", OWNER, held, dashboard_user=True)
        assert kept_draft_refused_frame(held, result) is None
    full = handle_kept_draft_frame(state, "tab", OWNER, frame, dashboard_user=True)
    assert kept_draft_refused_frame(frame, full) == {
        "type": "shared_crew.kept_draft_refused",
        "session_key": "s1",
        "reason": "registry_full",
    }
    denied = handle_kept_draft_frame(state, "other", OWNER, frame, dashboard_user=False)
    assert kept_draft_refused_frame(frame, denied) is None


def test_a_kept_draft_sent_before_restore_holds_once_the_session_opens(clock):
    state = _frame_state(clock)
    del state._slots["s1"]
    frame = {"type": "shared_crew.kept_draft", "session_key": "s1", "draft": "open"}
    assert handle_kept_draft_frame(state, "tab", OWNER, frame, dashboard_user=True).accepted
    assert not draft_hold.owner_drafting(state, "s1")
    state._slots["s1"] = object()
    assert draft_hold.owner_drafting(state, "s1")


@pytest.mark.parametrize(
    "frame",
    [
        {"session_key": "s1"},
        {"session_key": "s1", "draft": "maybe"},
        {"session_key": "", "draft": "open"},
        {"session_key": "x" * 257, "draft": "open"},
        {"draft": "open"},
        "not a frame",
    ],
)
def test_a_malformed_kept_draft_frame_is_refused(clock, frame):
    state = _frame_state(clock)
    assert not handle_kept_draft_frame(state, "tab", OWNER, frame, dashboard_user=True).accepted
    assert not draft_hold.owner_drafting(state, "s1")


def test_a_kept_draft_frame_stores_no_text(clock):
    state = _frame_state(clock)
    frame = {"session_key": "s1", "draft": "open", "text": "TOP-SECRET-DRAFT"}
    handle_kept_draft_frame(state, "tab", OWNER, frame, dashboard_user=True)
    assert "TOP-SECRET-DRAFT" not in repr(vars(state._shared_crew_presence))


# -- the hold decision ------------------------------------------------------------------


@pytest.fixture
def drafting_state(registry):
    state = MagicMock()
    state._shared_crew_presence = registry
    registry.report("tab", OWNER, "s1", Activity.TYPING)
    return state


def test_a_send_without_the_field_or_with_false_is_never_held(drafting_state):
    assert draft_hold.hold_answer(drafting_state, "s1", {}, person_send=False) is None
    body = {"hold_for_draft": False}
    assert draft_hold.hold_answer(drafting_state, "s1", body, person_send=False) is None


def test_a_persons_send_is_never_held(drafting_state):
    body = {"hold_for_draft": True}
    assert draft_hold.hold_answer(drafting_state, "s1", body, person_send=True) is None


@pytest.mark.parametrize("value", [1, "yes", 30, None])
def test_a_non_boolean_field_is_a_400(value):
    resp = draft_hold.field_error({"hold_for_draft": value})
    assert resp is not None and resp.status == 400


@pytest.mark.parametrize("body", [{}, {"hold_for_draft": True}, {"hold_for_draft": False}])
def test_an_absent_or_boolean_field_is_accepted(body):
    assert draft_hold.field_error(body) is None


def test_an_opted_in_send_is_held_only_while_the_draft_is_open(drafting_state, registry):
    body = {"hold_for_draft": True}
    resp = draft_hold.hold_answer(drafting_state, "s1", body, person_send=False)
    assert resp is not None and resp.status == 409
    assert resp.headers["Retry-After"] == str(draft_hold.MAX_RETRY_AFTER_SECONDS)
    assert draft_hold.hold_answer(drafting_state, "s2", body, person_send=False) is None
    registry.close_draft("tab", "s1")
    assert draft_hold.hold_answer(drafting_state, "s1", body, person_send=False) is None


@pytest.mark.parametrize(("open_for", "hint"), [(0.2, 1), (2.5, 3), (5.0, 5), (29.0, 5)])
def test_the_retry_hint_is_bounded(open_for, hint):
    assert draft_hold.retry_after_seconds(open_for) == hint


# -- the route --------------------------------------------------------------------------


@pytest.fixture
def _patch_sel():
    with patch("kiro_crew.dashboard.chat_handlers.sel", return_value=MagicMock()):
        yield


@pytest.fixture
def chat_state(tmp_path, monkeypatch, registry, _patch_sel):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state._shared_crew_presence = registry
    slot = state.get_or_create_slot("s1")
    slot._app = "app-A"
    busy = MagicMock()
    busy.done.return_value = False
    slot.task = busy  # a running turn: an accepted send is queued, no turn starts
    return state


def _client(state, *, app_name: str = "") -> TestClient:
    app = _make_app(state)
    if app_name:

        @web.middleware
        async def _as_app(request, handler):
            request["app"] = app_name
            return await handler(request)

        app.middlewares.insert(0, _as_app)
    return TestClient(TestServer(app))


@pytest.mark.asyncio
async def test_an_opted_in_app_send_waits_for_the_draft_then_goes(chat_state, registry):
    registry.report("tab", OWNER, "s1", Activity.TYPING)
    slot = chat_state._slots["s1"]
    async with _client(chat_state, app_name="app-A") as client:
        body = {"slot": "s1", "message": "follow-up", "hold_for_draft": True}
        resp = await client.post("/api/chat", json=body)
        data = await resp.json()
        assert resp.status == 409, data
        assert data["code"] == "owner_drafting"
        assert data["session_key"] == "s1"
        assert 1 <= data["retry_after"] <= draft_hold.MAX_RETRY_AFTER_SECONDS
        assert resp.headers["Retry-After"] == str(data["retry_after"])
        assert slot._queue == []

        registry.close_draft("tab", "s1")
        resp = await client.post("/api/chat", json=body)
        data = await resp.json()
        assert resp.status == 200, data
        assert data.get("queued") is True
    assert len(slot._queue) == 1 and "follow-up" in repr(slot._queue[0])


@pytest.mark.asyncio
async def test_a_bad_field_is_refused_before_a_new_chat_is_made(chat_state):
    async with _client(chat_state, app_name="app-A") as client:
        body = {"slot": "s-new", "message": "hi", "hold_for_draft": "true"}
        resp = await client.post("/api/chat", json=body)
        data = await resp.json()
    assert resp.status == 400 and data["code"] == "invalid_hold_for_draft", data
    assert "s-new" not in chat_state._slots


@pytest.mark.asyncio
async def test_a_held_send_binds_no_agent(chat_state, registry):
    registry.report("tab", OWNER, "s1", Activity.TYPING)
    slot = chat_state._slots["s1"]
    before = slot.agent
    async with _client(chat_state, app_name="app-A") as client:
        body = {"slot": "s1", "message": "go", "agent": "other-agent", "hold_for_draft": True}
        resp = await client.post("/api/chat", json=body)
        data = await resp.json()
    assert resp.status == 409 and data["code"] == "owner_drafting", data
    assert slot.agent == before


@pytest.mark.asyncio
async def test_a_default_app_send_is_not_held(chat_state, registry):
    registry.report("tab", OWNER, "s1", Activity.TYPING)
    async with _client(chat_state, app_name="app-A") as client:
        resp = await client.post("/api/chat", json={"slot": "s1", "message": "now"})
        data = await resp.json()
    assert resp.status == 200, data
    assert data.get("queued") is True


@pytest.mark.asyncio
async def test_the_owners_own_send_is_not_held(chat_state, registry):
    registry.report("tab", OWNER, "s1", Activity.TYPING)
    async with _client(chat_state) as client:
        body = {"slot": "s1", "message": "mine", "hold_for_draft": True}
        resp = await client.post("/api/chat", json=body)
        data = await resp.json()
    assert resp.status == 200, data
    assert data.get("code") != "owner_drafting"


@pytest.mark.asyncio
async def test_a_kept_draft_holds_an_opted_in_send_past_the_idle_window(
    chat_state, registry, clock
):
    registry.keep_draft("tab", OWNER, "s1", True)
    clock.now += DRAFT_IDLE_SECONDS * 5
    async with _client(chat_state, app_name="app-A") as client:
        body = {"slot": "s1", "message": "later", "hold_for_draft": True}
        resp = await client.post("/api/chat", json=body)
        data = await resp.json()
        assert resp.status == 409 and data["code"] == "owner_drafting", data
        assert data["retry_after"] == draft_hold.MAX_RETRY_AFTER_SECONDS
        registry.keep_draft("tab", OWNER, "s1", False)
        resp = await client.post("/api/chat", json=body)
        assert resp.status == 200, await resp.json()


@pytest.mark.asyncio
async def test_the_slot_list_reads_the_flag_live(chat_state, registry, clock):
    async with _client(chat_state) as client:
        rows = await (await client.get("/api/chat/slots")).json()
        assert {r["key"]: r["owner_drafting"] for r in rows} == {"s1": False}
        registry.report("tab", OWNER, "s1", Activity.TYPING)
        rows = await (await client.get("/api/chat/slots")).json()
        assert {r["key"]: r["owner_drafting"] for r in rows} == {"s1": True}
        clock.now += PRESENCE_TTL_SECONDS
        rows = await (await client.get("/api/chat/slots")).json()
        assert {r["key"]: r["owner_drafting"] for r in rows} == {"s1": False}

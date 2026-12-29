"""The direct-owner mark survives every path that moves an owner's words to a later turn.

A monitor directive grants the owner's provider credentials only to a turn the owner
typed into this dashboard's own composer (``_turn_direct_owner_sent``,
``session_directive_apply``). A send queued behind a busy turn, a steer the turn
ended before reading, a take-back, a retry and a queue edit each reach the model in
a LATER turn, so each carries the mark: set only by the owner's direct send, kept by
a merged batch only when every entry has it, and dropped when unknown (a restart).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard import chat_runner as cr
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
from kiro_crew.dashboard.slot_queue_repository import DIRECT_OWNER_KEY, sanitize_restored_queue


def _busy(slot):
    task = MagicMock()
    task.done.return_value = False
    slot.task = task
    return slot


def _as(user: str):
    @web.middleware
    async def _mw(request, handler):
        request["user"] = user
        request["app"] = ""
        return await handler(request)

    return _mw


def _app(state, user: str = "local-app"):
    if user == "local-app":
        state.owner_id = ""
    app = _make_app(state)
    app.middlewares.insert(0, _as(user))
    return app


# ── the send handler's two queue sites ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user", "headers", "extra", "owner", "direct"),
    [
        pytest.param("local-app", {}, {}, True, True, id="composer"),
        pytest.param("local-app", {PANE_RELAY_MARKER: "1"}, {}, True, False, id="pane_relay"),
        pytest.param(
            "local-app", {}, {"launch_origin": "software"}, True, False, id="software_launch"
        ),
    ],
)
async def test_a_send_into_a_busy_slot_queues_the_direct_mark_it_earned(
    tmp_path, monkeypatch, user, headers, extra, owner, direct
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("s1"))

    async with TestClient(TestServer(_app(state, user))) as client:
        resp = await client.post(
            "/api/chat?ws=1",
            json={"message": "watch my CR", "slot": "s1", **extra},
            headers=headers,
        )
        assert resp.status == 200
        assert (await resp.json()).get("queued") is True
    (entry,) = slot._queue
    assert entry.get("_directive_owner_origin", False) is owner
    assert entry.get(DIRECT_OWNER_KEY, False) is direct


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "direct"),
    [
        pytest.param({}, True, id="composer"),
        pytest.param({PANE_RELAY_MARKER: "1"}, False, id="relay"),
    ],
)
async def test_a_send_held_behind_sub_agents_queues_the_direct_mark_it_earned(
    tmp_path, monkeypatch, headers, direct
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", AsyncMock(return_value=None))
    monkeypatch.setattr(cr, "_run_chat", MagicMock(return_value=MagicMock()))
    monkeypatch.setattr(cr, "spawn_guarded_turn", lambda *a, **k: None)
    load = MagicMock()
    load.return_value.dashboard.merge_queued_messages = False
    monkeypatch.setattr(cr.KiroCrewConfig, "load", load)
    subs = MagicMock()
    subs.running_agents_for = MagicMock(return_value=[{"id": "dead", "stalled": True}])
    state = _make_state(tmp_path, subagents=subs)
    slot = state.get_or_create_slot("s1")
    slot.queue_append("first, parked while the child was live")

    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post(
            "/api/chat?ws=1", json={"message": "parked", "slot": "s1"}, headers=headers
        )
        assert resp.status == 200
        assert (await resp.json()).get("queued") is True
    (entry,) = slot._queue
    assert entry["content"] == "parked"
    assert entry.get("_directive_owner_origin") is True
    assert entry.get(DIRECT_OWNER_KEY, False) is direct


# ── the slot queue and its stored form ──


@pytest.mark.parametrize(
    ("owner", "direct", "expected"),
    [(True, True, True), (True, False, False), (False, True, False), (False, False, False)],
)
def test_the_queue_sets_the_mark_only_under_the_owner_mark(
    tmp_path, owner, direct, expected
) -> None:
    slot = _make_state(tmp_path).get_or_create_slot("chat-1")
    slot.queue_append(
        "a", directive_user_origin=True, directive_owner_origin=owner, directive_direct_owner=direct
    )
    slot.queue_insert(
        0,
        "b",
        directive_user_origin=True,
        directive_owner_origin=owner,
        directive_direct_owner=direct,
    )
    assert [e.get(DIRECT_OWNER_KEY, False) for e in slot._queue] == [expected, expected]


def test_a_restored_entry_never_carries_the_direct_mark(tmp_path) -> None:
    slot = _make_state(tmp_path).get_or_create_slot("chat-1")
    slot.queue_append(
        "hi", directive_user_origin=True, directive_owner_origin=True, directive_direct_owner=True
    )
    from kiro_crew.dashboard.slot_queue_repository import durable_queue_entries

    written = durable_queue_entries(slot._queue)
    assert all(DIRECT_OWNER_KEY not in e for e in written), "never written"
    (restored,) = sanitize_restored_queue(
        [{"id": "q1", "content": "hi", "_directive_owner_origin": True, DIRECT_OWNER_KEY: True}]
    )
    assert DIRECT_OWNER_KEY not in restored, "a hand-added mark is dropped"


def test_an_edit_keeps_or_drops_the_direct_mark_but_never_adds_it(tmp_path) -> None:
    slot = _make_state(tmp_path).get_or_create_slot("chat-1")
    mine = slot.queue_append(
        "mine", directive_user_origin=True, directive_owner_origin=True, directive_direct_owner=True
    )
    launched = slot.queue_append(
        "a program's launch text", directive_user_origin=True, directive_owner_origin=True
    )
    first, second = slot._queue
    direct_edit = {
        "directive_user_origin": True,
        "directive_owner_origin": True,
        "directive_direct_owner": True,
    }
    assert slot.queue_edit_by_id(mine, "typed here", **direct_edit)
    assert first.get(DIRECT_OWNER_KEY) is True, "the owner typing here keeps it"
    assert slot.queue_edit_by_id(launched, "launch text, saved by the owner", **direct_edit)
    assert DIRECT_OWNER_KEY not in second, "an edit never adds it"
    assert slot.queue_edit_by_id(
        mine, "through a pane", directive_user_origin=True, directive_owner_origin=True
    )
    assert DIRECT_OWNER_KEY not in first, "a relayed edit drops it"
    assert slot.queue_edit_by_id(mine, "typed here again", **direct_edit)
    assert DIRECT_OWNER_KEY not in first, "and once dropped it stays dropped"
    other = slot.queue_append(
        "mine too",
        directive_user_origin=True,
        directive_owner_origin=True,
        directive_direct_owner=True,
    )
    assert slot.queue_edit_by_id(
        other, "someone else", directive_user_origin=True, directive_direct_owner=True
    )
    assert DIRECT_OWNER_KEY not in slot._queue[2], "never without the owner mark"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("had", "headers", "kept"),
    [
        pytest.param(True, {}, True, id="composer_keeps"),
        pytest.param(True, {PANE_RELAY_MARKER: "1"}, False, id="relay_drops"),
        pytest.param(False, {}, False, id="composer_never_adds"),
    ],
)
async def test_the_queue_edit_route_never_adds_the_direct_mark(
    tmp_path, monkeypatch, had, headers, kept
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("s1"))
    qid = slot.queue_append(
        "queued",
        directive_user_origin=True,
        directive_owner_origin=True,
        directive_direct_owner=had,
    )
    from kiro_crew.dashboard.chat import api_chat_slot_queue_edit

    app = _app(state)
    app.router.add_patch("/api/chat/slots/{slot}/queue/{queue_id}", api_chat_slot_queue_edit)
    async with TestClient(TestServer(app)) as client:
        resp = await client.patch(
            f"/api/chat/slots/s1/queue/{qid}", json={"content": "edited"}, headers=headers
        )
        assert resp.status == 200
    (entry,) = slot._queue
    assert entry.get("_directive_owner_origin") is True
    assert entry.get(DIRECT_OWNER_KEY, False) is kept


# ── the member-chat (responsive) send: its queue and steer arms ──


@pytest.mark.parametrize(
    ("headers", "injected", "expected"),
    [
        pytest.param({}, False, True, id="composer"),
        pytest.param({PANE_RELAY_MARKER: "1"}, False, False, id="relay"),
        pytest.param({}, True, False, id="text_injected"),
    ],
)
def test_a_member_chat_send_is_direct_only_when_typed_here(
    tmp_path, headers, injected, expected
) -> None:
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard import responsive_chat

    app = web.Application()
    app["state"] = _make_state(tmp_path)
    app["state"].owner_id = ""
    request = make_mocked_request("POST", "/api/chat?ws=1", headers=headers, app=app)
    request["app"] = ""
    request["user"] = "local-app"
    assert responsive_chat._owner_sent(request) is True
    assert responsive_chat._direct_owner_sent(request, injected) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "direct"),
    [
        pytest.param({}, True, id="composer"),
        pytest.param({PANE_RELAY_MARKER: "1"}, False, id="relay"),
    ],
)
async def test_a_member_chat_send_queues_the_direct_mark_it_earned(
    tmp_path, monkeypatch, headers, direct
) -> None:
    from kiro_crew.dashboard import responsive_chat

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(responsive_chat, "eligible", lambda *_a, **_kw: True)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    slot._stopping = True
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post(
            "/api/chat?ws=1",
            json={"message": "watch my CR", "slot": "s1", "responsive": True},
            headers=headers,
        )
        sent = await resp.json()
        assert sent.get("queued") is True and "responsive" in sent, sent
    (entry,) = slot._queue
    assert entry.get("_directive_owner_origin") is True
    assert entry.get(DIRECT_OWNER_KEY, False) is direct


# ── the drain: every consumed entry must carry it ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("marks", "expected"),
    [
        ([(True, True)], True),
        ([(True, True), (True, True)], True),
        ([(True, True), (True, False)], False),
        ([(True, True), (False, True)], False),
        ([(True, False)], False),
    ],
)
async def test_the_drain_passes_the_mark_only_when_every_entry_has_it(
    tmp_path, monkeypatch, marks, expected
) -> None:
    from test_acp_tool_identity import _stub_state

    from kiro_crew.config import KiroCrewConfig

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    for index, (owner, direct) in enumerate(marks):
        slot.queue_append(
            f"queued {index}",
            directive_user_origin=True,
            directive_owner_origin=owner,
            directive_direct_owner=direct,
        )
    seen: list[bool] = []

    async def _run(_state, _slot, _message, **kwargs):
        seen.append(kwargs.get("_directive_direct_owner", False))

    monkeypatch.setattr(cr, "_run_chat", _run)
    config = KiroCrewConfig()
    config.dashboard.merge_queued_messages = True
    with patch.object(KiroCrewConfig, "load", return_value=config):
        assert await cr._start_next_queued_turn(state, slot) is True
        await slot.task
    assert slot.queue_depth == 0
    assert seen == [expected]


# ── steers: the seam records it, the requeue carries it ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("owner", "direct", "expected"),
    [(True, True, True), (True, False, False), (False, True, False), (False, False, False)],
)
async def test_the_steer_seam_records_the_direct_mark_for_every_steer(
    owner, direct, expected
) -> None:
    from kiro_crew.dashboard import chat_delivery
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-1")
    client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
    seen: list[object] = []

    async def _steer(*_a, **_k):
        # Read while the RPC is in flight: the requeue reads the map in that window.
        seen.append(slot._steer_direct_owner.get("x"))

    client.steer = _steer
    slot._acp_client = client
    await chat_delivery.steer_into_running_turn(
        MagicMock(), slot, "x", user_origin=True, owner_origin=owner, direct_owner=direct
    )
    assert seen == [expected], "a definite value for every steer"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("owner", "direct", "app", "expected"),
    [
        (True, True, "", True),
        (True, False, "", False),
        (False, True, "", False),
        (True, True, "some-app", False),
    ],
)
async def test_a_requeued_steer_carries_the_direct_mark_it_earned(
    tmp_path, owner, direct, app, expected
) -> None:
    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("chat-1"))
    slot._app = app
    text = "steer that never landed"
    slot._pending_steers.append(text)
    slot._steer_user_origin[text] = True
    slot._steer_channel_origin[text] = False
    slot._steer_owner_origin[text] = owner
    slot._steer_direct_owner[text] = direct
    slot._steer_admissions[text] = sc.containment_meta(state, slot)

    cr._requeue_unconsumed_steers(state, slot)

    (entry,) = slot._queue
    assert entry.get(DIRECT_OWNER_KEY, False) is expected
    assert slot._steer_direct_owner == {}, "popped in lockstep with the other maps"


@pytest.mark.asyncio
async def test_a_requeued_steer_with_no_record_is_not_direct(tmp_path) -> None:
    """Missing is no: an owner steer whose direct record is absent requeues without it."""
    state = _make_state(tmp_path)
    slot = _busy(state.get_or_create_slot("chat-1"))
    text = "steer with no direct record"
    slot._pending_steers.append(text)
    slot._steer_user_origin[text] = True
    slot._steer_owner_origin[text] = True
    slot._steer_admissions[text] = sc.containment_meta(state, slot)

    cr._requeue_unconsumed_steers(state, slot)

    (entry,) = slot._queue
    assert entry.get("_directive_owner_origin") is True
    assert DIRECT_OWNER_KEY not in entry


@pytest.mark.asyncio
async def test_a_hard_kill_pops_the_direct_map_with_the_other_steer_maps(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.sessions.stop_turn = AsyncMock()
    slot = _busy(state.get_or_create_slot("s1"))
    slot._stop_state = "soft_pending"
    text = "steer the kill discards"
    slot._pending_steers = [text]
    slot._steer_user_origin[text] = True
    slot._steer_owner_origin[text] = True
    slot._steer_direct_owner[text] = True

    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post("/api/chat/slots/s1/stop?force=true")
        assert resp.status == 200

    assert slot._steer_direct_owner == {}


# ── the retry: a second turn of the same request, as the slot holds it ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("direct", "narrowed", "emitted", "expected"),
    [
        (True, False, False, True),
        (True, True, False, False),
        (False, False, False, False),
        # Output already streamed: the retry is the runner's fixed continuation of the
        # same request, which keeps the mark the dying turn held.
        (True, False, True, True),
        (False, False, True, False),
    ],
)
async def test_a_recovery_requeue_carries_the_direct_mark_as_the_dying_turn_held_it(
    tmp_path, monkeypatch, direct, narrowed, emitted, expected
) -> None:
    from test_acp_tool_identity import _stub_state

    from kiro_crew.acp.transport_errors import AcpProcessDied
    from kiro_crew.dashboard.chat_utils_injected_rows import SYNTHETIC_RECOVERY_KIND

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._titled = True

    async def _die(_msg):
        if emitted:
            from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Arming the watch")
        if narrowed:
            # A steer the owner did not type here clears the running turn's mark.
            slot._turn_direct_owner_sent = False
        raise AcpProcessDied("kiro-cli exited")
        yield  # pragma: no cover -- makes this an async generator

    client = MagicMock()
    client.stream = _die
    client.stream_command = _die
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    state.sessions.reset = AsyncMock()
    monkeypatch.setattr(cr, "_start_next_queued_turn", AsyncMock(return_value=False))

    with patch.object(cr, "_recovery_delay", new_callable=AsyncMock):
        await cr._run_chat(
            state,
            slot,
            "watch my CR",
            _directive_user_origin=True,
            _directive_owner_origin=True,
            _directive_direct_owner=direct,
        )

    (entry,) = [e for e in slot._queue if e.get("kind") == SYNTHETIC_RECOVERY_KIND]
    assert (entry["content"] == "watch my CR") is not emitted
    assert entry.get("_directive_owner_origin") is True
    assert entry.get(DIRECT_OWNER_KEY, False) is expected
    assert slot._turn_direct_owner_sent is False, "the dying turn's mark ends with it"


# ── a reopened approval turn is not a direct send ──


def test_an_approval_reopen_never_carries_the_direct_mark() -> None:
    from kiro_crew.dashboard.approval_opener import OpenerMarks

    marks = OpenerMarks(opener="owner", user=True, owner=True)
    entry = {"id": "q1", DIRECT_OWNER_KEY: True}
    marks.stamp(entry)
    assert entry["_directive_owner_origin"] is True
    assert DIRECT_OWNER_KEY not in entry
    assert "_directive_direct_owner" not in marks.run_kwargs()


# ── text nobody typed carries no mark ──


@pytest.mark.asyncio
@pytest.mark.parametrize("direct", [True, False], ids=["owner_direct", "owner_relayed"])
async def test_a_stop_hook_continuation_never_carries_the_direct_mark(tmp_path, direct) -> None:
    """A Stop hook's reason is hook-made text: it keeps the owner mark (the turn is
    still the owner's) but never the direct mark, so a monitor directive it leads to
    records no owner-credential grant."""
    from test_stop_hook_continuation import _harness

    from kiro_crew.dashboard.chat_utils import SYNTHETIC_RECOVERY_KIND

    state, slot, run_chat = _harness(
        tmp_path, '{"decision": "block", "reason": "Now watch my CR."}'
    )
    with patch.object(cr, "_start_next_queued_turn", AsyncMock(return_value=False)):
        await run_chat(
            state,
            slot,
            "do the thing",
            _directive_user_origin=True,
            _directive_owner_origin=True,
            _directive_direct_owner=direct,
        )

    (entry,) = [e for e in slot._queue if e.get("kind") == SYNTHETIC_RECOVERY_KIND]
    assert entry["content"].endswith("Now watch my CR.")
    assert entry.get(DIRECT_OWNER_KEY, False) is False


# Every file that may write the direct mark onto a queue entry, a steer record or a
# turn. Each one either sets it from the owner's own composer send or passes on a
# mark an earlier owner send set. Hook continuations, crons, nudges, loop wakes,
# session_send deliveries and subagent results queue through none of these with a
# mark, so they default to no mark; a new writer has to be added here on purpose.
_DIRECT_MARK_WRITERS = frozenset(
    {
        "dashboard/chat_api/chat_send.py",
        "dashboard/chat_api/prompt_queue.py",
        "dashboard/responsive_chat.py",
        "dashboard/chat_delivery.py",
        "dashboard/steer_retract.py",
        "dashboard/chat_turn/steer_queue.py",
        "dashboard/chat_turn/turn_ledgers.py",
        "dashboard/chat_turn/queue_drain.py",
        "dashboard/chat_turn/slash_commands.py",
        "dashboard/chat_turn/turn_entry.py",
        "dashboard/chat_turn/turn_locals.py",
        "dashboard/chat_runner.py",
        "dashboard/state_parts/slot_turns.py",
        "dashboard/slot_queue_repository.py",
    }
)

_DIRECT_MARK_WRITE = r"""(?x)
    \bdirective_direct_owner\s*=(?!=)          # a kwarg or local that carries it on
  | ["']_directive_direct_owner["']\s*\]\s*=(?!=)
  | \bDIRECT_OWNER_KEY\s*\]\s*=(?!=)
  | \b_directive_direct_owner\s*=(?!=)
  | \b_turn_direct_owner_sent\s*=(?!=)(?!\s*False\b)
  | \b_steer_direct_owner\s*\[[^\]]*\]\s*=(?!=)
  | (?:\bDIRECT_OWNER_KEY|["']_directive_direct_owner["'])\s*:(?!=)   # a dict literal
  | setdefault\(\s*(?:DIRECT_OWNER_KEY|["']_directive_direct_owner["'])
  | setattr\([^)]*["'](?:_turn|_steer)_direct_owner(?:_sent)?["']
"""


def test_only_the_owner_send_paths_write_the_direct_mark() -> None:
    import re
    from pathlib import Path

    import kiro_crew

    root = Path(kiro_crew.__file__).parent
    pattern = re.compile(_DIRECT_MARK_WRITE)
    writers = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if pattern.search(path.read_text(encoding="utf-8"))
    }
    assert writers - _DIRECT_MARK_WRITERS == set(), "a new path writes the direct mark"
    assert _DIRECT_MARK_WRITERS - writers == set(), "a listed writer no longer writes it"


@pytest.mark.parametrize(
    "queue",
    [
        pytest.param(lambda s: s.queue_append("[Cron notification]", kind="cron"), id="cron"),
        pytest.param(
            lambda s: s.queue_append("auto-nudge", directive_owner_origin=True), id="nudge"
        ),
        pytest.param(lambda s: s.queue_insert(0, "[Subagent completion event]"), id="subagent"),
    ],
)
def test_an_automation_queue_entry_carries_no_direct_mark(queue) -> None:
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("auto")
    queue(slot)
    assert slot._queue[0].get(DIRECT_OWNER_KEY, False) is False


# ── the caller, not the text, says whether a retry is the same request ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("direct", "same_request", "expected"),
    [
        (True, True, True),
        (True, False, False),
        (False, True, False),
    ],
    ids=["same_request_keeps", "other_text_drops", "never_adds"],
)
async def test_a_retry_keeps_the_mark_only_when_its_caller_says_same_request(
    tmp_path, direct, same_request, expected
) -> None:
    from test_stop_hook_continuation import _harness

    from kiro_crew.dashboard.chat_turn import turn_ledgers
    from kiro_crew.dashboard.chat_turn.stop_recovery import STALE_RECOVERY_PREFIX
    from kiro_crew.dashboard.chat_utils import SYNTHETIC_RECOVERY_KIND

    state, slot, run_chat = _harness(tmp_path, None)
    # The stale-turn continuation: runner text no list of known texts names.
    text = f"{STALE_RECOVERY_PREFIX}\nPick up where the stalled turn stopped."

    async def _retry(turn) -> None:
        turn_ledgers._queue_recovery(
            turn, 0, text, kind=SYNTHETIC_RECOVERY_KIND, retries_same_request=same_request
        )

    with (
        patch.object(cr, "_start_next_queued_turn", AsyncMock(return_value=False)),
        patch.object(cr, "_turn_stop_hook", new=AsyncMock(side_effect=_retry)),
    ):
        await run_chat(
            state,
            slot,
            "watch my CR",
            _directive_user_origin=True,
            _directive_owner_origin=True,
            _directive_direct_owner=direct,
        )

    (entry,) = [e for e in slot._queue if e["content"] == text]
    assert entry.get(DIRECT_OWNER_KEY, False) is expected


# The only callers that queue text other than the turn's own request: a Stop hook's
# instruction, the refusal recovery (it carries hook reasons) and a subagent
# completion handed back to the queue.
_OTHER_TEXT_CALLERS = {
    ("turn_spec_hooks.py", "_nudge"),
    ("turn_spec_hooks.py", 'f"{REFUSAL_RECOVERY_PREFIX}\\n{_recovery_body}"'),
    ("turn_ledgers.py", "turn._message_without_merge_cards"),
}


def test_every_retry_caller_says_whether_it_retries_the_same_request() -> None:
    import ast
    from collections import Counter
    from pathlib import Path

    from kiro_crew.dashboard import chat_turn

    calls = []
    for path in sorted(Path(chat_turn.__file__).parent.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name not in ("_queue_recovery", "queue_recovery"):
                continue
            (flag,) = [k.value for k in node.keywords if k.arg == "retries_same_request"]
            assert isinstance(flag, ast.Constant), f"{path.name}:{node.lineno} must say it"
            content = ast.get_source_segment(source, node.args[-1])
            calls.append((path.name, content, flag.value))

    assert len(calls) >= 30, "the scan found the callers"
    other = Counter((f, c) for f, c, same in calls if not same)
    assert other == Counter(_OTHER_TEXT_CALLERS), "each other-text caller is listed once"

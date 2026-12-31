"""A turn a restart cut still waits for Resume when only wake-ups ran after it."""

from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard.chat_handlers import _wait_over_refusal
from kiro_crew.dashboard.chat_persistence import _display_tail
from kiro_crew.dashboard.chat_resume_all import collect_interrupted_idle
from kiro_crew.dashboard.handlers.notification_inbox import _offered
from kiro_crew.dashboard.slot_persistence import turn_marker
from kiro_crew.dashboard.state import is_turn_interrupted
from kiro_crew.scheduling import idle


def _row(role, content="x", **meta):
    return {"role": role, "content": content, "ts": "", "meta": meta}


@pytest.fixture
def cut_turn():
    from kiro_crew.dashboard import cut_turn

    return cut_turn


FIRST = [_row("user", "first"), _row("assistant", "one")]
CUT = [
    _row("user", "count the files"),
    _row("assistant", "I start"),
    _row("error", "The gateway restarted", kind="gateway_restart_interruption"),
]
REMINDER = [_row("user", "[Wake-up] note RED", inboxDeliveryId="sch_a_1"), _row("assistant", "RED")]
RESUME = _row("inject", "continue", injectKind="recovery")  # of the turn right above it
PRESSED = _row("inject", "continue", injectKind="recovery", cutTurn="m1")  # below a wake-up
CUT_REMINDER = [REMINDER[0], CUT[2]]

WAKES = {
    "reminder": REMINDER,
    "reminders_in_one_turn": [
        _row("user", "wake", inboxDeliveryId=["sch_a_1", "sch_b_1"]),
        _row("assistant", "ok"),
    ],
    "kept_pause": [
        _row("user", "You waited for this", inboxDeliveryId="schp_a_1"),
        _row("assistant", "read it"),
    ],
    "quiet_time": [_row("user", "wake", inboxDeliveryId="schq_a_1"), _row("assistant", "ok")],
    "webhook": [_row("inject", "build failed", injectKind="webhook"), _row("assistant", "ok")],
    "cron": [_row("inject", "report", injectKind="cron"), _row("assistant", "ok")],
    "reminder_that_failed": [REMINDER[0], _row("error", "no network")],
    "failed_resume_then_reminder": [
        RESUME,
        _row("assistant", "The fi"),
        _row("error", "throttled"),
        *REMINDER,
    ],
    "reminder_retried": [
        REMINDER[0],
        _row("inject", "go on", injectKind="recovery", recoveryTurnId="t1"),
        REMINDER[1],
    ],
    "reminder_cut_too": [REMINDER[0], CUT[2], *REMINDER],
    "resume_cut_too": [*REMINDER, PRESSED, CUT[2], *REMINDER],
    "reminder_resumed_by_the_gateway": [*CUT_REMINDER, RESUME, REMINDER[1]],
    "that_and_a_later_one": [*CUT_REMINDER, RESUME, REMINDER[1], *REMINDER],
}


@pytest.mark.parametrize("wake", WAKES.values(), ids=WAKES)
def test_wake_ups_do_not_take_the_cut_turn_away(cut_turn, wake):
    rows = [*FIRST, *CUT, *wake]

    assert cut_turn.rows_to_continue(rows, below_wakes=True) == [*FIRST, *CUT]


def test_the_session_list_and_resume_all_offer_the_cut_turn(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    for row in [*FIRST, *CUT, *REMINDER]:
        slot.append(row["role"], row["content"], "msg", meta=row["meta"])

    assert slot.to_dict()["interrupted"] is True
    assert [name for name, _slot in collect_interrupted_idle(state)] == ["chat-1"]


@pytest.mark.parametrize("answered", [True, False], ids=["answered", "failed"])
def test_the_choices_of_a_finished_wake_up_stay_open_above_a_cut_turn(tmp_path, answered):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    asks = _row("assistant", "Which one?\n\n[OPTIONS: Red | Blue]")
    failed = [] if answered else [_row("error", "the connection was lost")]
    for row in [*FIRST, *CUT, REMINDER[0], asks, *failed]:
        slot.append(row["role"], row["content"], "msg", meta=row["meta"])

    row = slot.to_dict()

    assert row["interrupted"] is True and row["interrupted_below_wakes"] is answered
    assert _offered(row) == (["Red", "Blue"] if answered else [])
    # The send gate takes the answer exactly while the choice is offered.
    assert (_wait_over_refusal(slot, row["options_ts"]) is None) is answered


@pytest.mark.parametrize("wake", ["webhook", "cron"])
def test_a_wake_up_without_a_reply_does_not_reopen_the_choices_of_the_cut_turn(tmp_path, wake):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    asks = _row("assistant", "Which one?\n\n[OPTIONS: Red | Blue]")
    refused = [WAKES[wake][0], _row("error", "pick another model", kind="model_unavailable")]
    for row in [CUT[0], asks, CUT[2], *refused]:
        slot.append(row["role"], row["content"], "msg", meta=row["meta"])

    row = slot.to_dict()

    assert row["interrupted"] is True and row["interrupted_below_wakes"] is False
    assert row["options"] == ["Red", "Blue"] and _offered(row) == []
    assert _wait_over_refusal(slot, slot.messages[1]["ts"]) is not None


@pytest.mark.parametrize("wake", [REMINDER, REMINDER[:1]], ids=["answered", "failed"])
def test_a_new_wake_up_does_not_make_an_old_cut_turn_new(tmp_path, wake):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    for row in [*FIRST, *CUT]:
        slot.append(row["role"], row["content"], "msg", "2020-01-01T00:00:00Z", meta=row["meta"])
    for row in wake:
        slot.append(row["role"], row["content"], "msg", meta=row["meta"])

    row = slot.to_dict()
    assert row["interrupted"] is True and row["interrupted_stale"] is True
    assert collect_interrupted_idle(state) == []


@pytest.mark.parametrize(
    "later",
    [
        [_row("user", "never mind"), _row("assistant", "ok")],
        [_row("user", "from Slack", inboxDeliveryId="C1:171.2"), _row("assistant", "ok")],
        [PRESSED, _row("assistant", "there are 9 files")],
        [
            PRESSED,
            _row("inject", "go on", injectKind="recovery", recoveryTurnId="t1", cutTurn="m1"),
            _row("assistant", "there are 9 files"),
        ],
        [PRESSED, _row("error", "pick another model", kind="model_unavailable")],
        [_row("nudge", "cycle 2"), _row("assistant", "ok")],
        [_row("subagent", "report"), _row("assistant", "ok")],
        [_row("inject", "step", injectKind="workflow"), _row("assistant", "ok")],
    ],
    ids=[
        "message",
        "chat_app_message",
        "resume",
        "retry",
        "refused_model",
        "loop",
        "sub_agent",
        "workflow",
    ],
)
def test_a_newer_turn_of_the_chats_own_work_ends_the_offer(cut_turn, later):
    rows = [*FIRST, *CUT, *REMINDER, *later, *REMINDER]

    assert cut_turn.cut_turn_end(rows) is None


def test_a_resume_right_below_the_cut_turn_ends_the_offer_without_a_mark(cut_turn):
    rows = [*FIRST, *CUT, RESUME, _row("assistant", "there are 9 files"), *REMINDER]

    assert cut_turn.cut_turn_end(rows) is None


@pytest.mark.parametrize("wake", [REMINDER, CUT_REMINDER], ids=["answered", "cut"])
def test_only_a_persons_press_goes_below_a_wake_up(cut_turn, wake):
    rows = [*FIRST, *CUT, *wake]
    rows[2] = {**rows[2], "ts": "t-cut"}

    pressed = cut_turn.rows_to_continue(rows, below_wakes=True)
    assert cut_turn.resume_meta(rows, pressed) == {"cutTurn": "t-cut"}
    newest = cut_turn.rows_to_continue(rows, below_wakes=False)
    assert newest == rows and cut_turn.resume_meta(rows, newest) == {}


def test_a_pressed_resume_that_a_restart_cut_goes_on_with_its_own_turn(cut_turn):
    rows = [*FIRST, *CUT, *REMINDER, PRESSED, CUT[2]]
    rows[2] = {**rows[2], "ts": "m1"}

    turn = cut_turn.rows_to_continue(rows, below_wakes=False)

    assert turn == rows[:5] and cut_turn.resume_meta(rows, turn) == {"cutTurn": "m1"}


def test_no_offer_without_a_cut_turn_or_without_a_wake_up(cut_turn):
    assert cut_turn.cut_turn_end([*FIRST, *REMINDER]) is None
    # The newest turn itself is the cut one: ``is_turn_interrupted`` answers for it.
    assert cut_turn.cut_turn_end([*FIRST, *CUT]) is None
    assert is_turn_interrupted([*FIRST, *CUT])


@pytest.mark.parametrize("partial", [[], [_row("assistant", "The fi")]], ids=["nothing", "partial"])
def test_the_resume_after_a_failed_one_goes_on_with_the_same_turn(cut_turn, partial):
    rows = [*FIRST, *CUT, *REMINDER, RESUME, *partial, _row("error", "throttled")]

    assert cut_turn.rows_to_continue(rows, below_wakes=True) == [*FIRST, *CUT]


def test_the_prompt_of_the_resume_names_the_cut_request(cut_turn):
    resume = dict(PRESSED)
    rows = [*FIRST, {**CUT[0], "ts": "m1"}, *CUT[1:], *REMINDER, resume]
    slot = MagicMock(_owed_cut_turn=("", ""))

    preamble = cut_turn.cut_turn_preamble(slot, rows, resume_row=resume, resumed=False)

    assert "count the files" in preamble and "I start" in preamble
    assert "note RED" not in preamble


def test_the_retry_of_a_reminder_goes_on_with_the_reminder(cut_turn):
    retry = _row("inject", "go on", injectKind="recovery", recoveryTurnId="t1")
    rows = [*FIRST, *CUT, REMINDER[0], _row("assistant", "R"), retry]
    slot = MagicMock(_owed_cut_turn=("", ""))

    preamble = cut_turn.cut_turn_preamble(slot, rows, resume_row=retry, resumed=True)

    assert "note RED" in preamble and "count the files" not in preamble


@pytest.mark.parametrize("wake", [REMINDER, []], ids=["below_a_reminder", "newest"])
def test_a_replayed_session_gets_the_block_only_below_a_wake_up(cut_turn, wake):
    resume = dict(PRESSED)
    rows = [*FIRST, {**CUT[0], "ts": "m1"}, *CUT[1:], *wake, resume]
    slot = MagicMock(_owed_cut_turn=("", ""))

    preamble = cut_turn.cut_turn_preamble(
        slot, rows, resume_row=resume, resumed=False, replayed=True
    )

    assert ("count the files" in preamble) is bool(wake)


@pytest.mark.parametrize("resumed", [True, False])
def test_a_session_that_holds_its_newest_turn_gets_no_block(cut_turn, resumed):
    resume = dict(RESUME)
    slot = MagicMock(_owed_cut_turn=("", ""))

    preamble = cut_turn.cut_turn_preamble(
        slot, [*FIRST, *CUT, resume], resume_row=resume, resumed=resumed
    )

    assert ("count the files" in preamble) is resumed


@pytest.mark.parametrize("wake", WAKES.values(), ids=WAKES)
def test_the_restored_tail_of_an_unopened_chat_still_shows_it(cut_turn, wake):
    tail = _display_tail([*FIRST, *CUT, *wake])

    assert cut_turn.cut_turn_end(tail) == len([*FIRST, *CUT])


def test_the_kinds_and_ids_are_the_ones_the_writers_use(cut_turn):
    assert cut_turn._CUT_KINDS == {
        turn_marker._RESTART_INTERRUPTION_KIND,
        turn_marker._CLOSE_INTERRUPTION_KIND,
    }
    assert idle.ID_PREFIX in cut_turn._WAKE_ID_PREFIXES


def test_every_prefix_of_a_chats_own_wake_up_is_known(cut_turn):
    from types import SimpleNamespace

    from kiro_crew.scheduling import chat_wakes

    jobs = [("wake a", None), ("wake a", 60), (chat_wakes.PAUSE_PREFIX + "a", None)]
    given = {chat_wakes._prefix_of(SimpleNamespace(name=name), every) for name, every in jobs}
    assert given == set(cut_turn._WAKE_ID_PREFIXES)

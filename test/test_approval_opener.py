"""A card of a turn that is not the chat's own outlives its turn too, for that turn alone.

A linked channel's message, an app's, a card's reply, another person's, and every turn
under the Shared Crew preview: the agent goes on, the card stays open, and the late yes
answers the turn that asked and the one that passes it on, never a turn of someone else.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import threading
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from test_deferred_approvals import (
    _AFTER,
    _CLICK,
    _DONE,
    _WAIT,
    _answered,
    _ask,
    _cards,
    _click,
    _click_later,
    _screen_ask,
    _yes,
)
from test_kas_background_jobs_creator import _crew
from test_recent_rows_after_rotation import (  # noqa: F401 - the fixture
    _continue,
    _request,
    _row,
    _tools,
    _write_rows,
    small,
)
from turn_harness import Do, SlotSpec, TurnScript, Wait, run_turn

from kiro_crew.dashboard import approval_opener, chat_runner, chat_tool_data, deferred_approvals
from kiro_crew.dashboard.approval_opener import NO_OPENER, OpenerMarks
from kiro_crew.dashboard.archived_prefix import request_marks
from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
from kiro_crew.dashboard.chat_delivery import STEER_STEERED, steer_into_running_turn
from kiro_crew.dashboard.chat_turn import turn_ledgers
from kiro_crew.dashboard.chat_utils_injected_rows import APPROVAL_ANSWERED_PROMPT_KIND
from kiro_crew.dashboard.deny_override import opener_is_outside
from kiro_crew.dashboard.state import APPROVAL_ANSWERED_RECOVERY_PREFIX, _ChatSlot
from kiro_crew.shared_crew import turn_gate
from kiro_crew.shared_crew.attribution import author_stamp
from kiro_crew.shared_crew.contracts import Principal, PrincipalKind, principal_id_for
from kiro_crew.shared_crew.decisions import running_turn_initiator
from kiro_crew.shared_crew.identity import budget_id
from kiro_crew.stats import Stats

_ALICE, _BOB = (
    Principal(id=principal_id_for("made-up", "crew", name), kind=PrincipalKind.HUMAN)
    for name in ("alice", "bob")
)

_OWNER = {"_directive_user_origin": True, "_directive_owner_origin": True}
_PERSON = {"_directive_user_origin": True}
#: How the dashboard steers for each sender.
_BY_OWNER = {"user_origin": True, "owner_origin": True}
_BY_PERSON = {"user_origin": True}


@dataclasses.dataclass(frozen=True)
class Surface:
    """A kind of turn, as its production caller opens it."""

    name: str
    opened: dict[str, Any]
    slot: SlotSpec = SlotSpec()
    preview: bool = False


SURFACES = (
    Surface(
        "linked_channel",
        {**_PERSON, "_directive_channel_origin": True, "_directive_source_channels": ("slack",)},
    ),
    Surface(
        "linked_thread_reply_only",
        {**_PERSON, "_directive_channel_origin": True, "_mirror_reply_only": True},
    ),
    Surface("app_message", {"_turn_actor": "app"}),
    Surface("unattended_app_chat", {"_turn_actor": "app"}, SlotSpec(app="made-up-app")),
    Surface("card_reply", {"_card_origin": True}),
    Surface("unlisted_chat_sender", {"_card_origin": True, "_outside_sender": True}),
    Surface("untrusted_sender", {"_outside_text": True}),
    Surface("another_person", _PERSON),
    Surface("preview_owner", _OWNER, preview=True),
    Surface("preview_teammate", _PERSON, preview=True),
    Surface("preview_background", {}, preview=True),
)
every_surface = pytest.mark.parametrize("surface", SURFACES, ids=lambda each: each.name)


@pytest.fixture
def preview(monkeypatch: pytest.MonkeyPatch) -> Callable[[bool], None]:
    def turn(on: bool) -> None:
        monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: on)

    turn(False)
    return turn


@pytest.fixture
def passed_on(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The arguments of the turn that passes the last late answer on; it does not start."""
    kwargs: dict[str, Any] = {}

    def record(_slot: Any, _text: str, run: functools.partial, _state: Any, **_entry: Any) -> None:
        kwargs.clear()
        kwargs.update(run.keywords)

    monkeypatch.setattr(_ChatSlot, "enqueue_or_run_prompt", record)
    return kwargs


def _opened(marks: dict[str, Any], *events: Any, **script: Any) -> TurnScript:
    return TurnScript(events=[*events, _DONE], run_kwargs=marks, user_row=False, **script)


# ── Each kind of turn ──


@every_surface
@pytest.mark.asyncio
async def test_its_turn_goes_on_and_its_late_yes_is_for_that_turn_alone(
    preview: Callable[[bool], None], passed_on: dict[str, Any], surface: Surface
) -> None:
    """The same sender's next turn, then the owner's, draw cards of their own; the turn
    that passes the yes on uses it."""
    preview(surface.preview)
    seen: list[Any] = []
    record = await run_turn(
        _opened(
            surface.opened,
            _ask(),
            _AFTER,
            Do(lambda ctx: seen.append(_cards(ctx.slot)) and None),
            _click_later(20, _click()),
            then=_opened(
                surface.opened,
                _ask("req-2"),
                then=_opened(
                    _OWNER,
                    _ask("req-3"),
                    then=_opened(passed_on, _ask("req-4"), _ask("req-5")),
                ),
            ),
        ),
        slot=surface.slot,
    )
    assert _answered(record, "reject_tool") == [("req-1", _WAIT)]
    assert [(card.get("resolved"), card["outlives_turn"]) for card in seen[0]] == [(None, "1")]
    assert not record.rows("error"), "nothing expired"
    turns = [record.then, record.then.then, record.then.then.then]
    assert [
        (
            [rid for rid, _ in _answered(turn, "approve_tool")],
            [rid for rid, _ in _answered(turn, "reject_tool")],
        )
        for turn in turns
    ] == [([], ["req-2"]), ([], ["req-3"]), (["req-4"], ["req-5"])]


@every_surface
@pytest.mark.asyncio
async def test_the_owners_late_yes_is_no_answer_to_its_turn(
    preview: Callable[[bool], None], passed_on: dict[str, Any], surface: Surface
) -> None:
    preview(surface.preview)
    record = await run_turn(
        _opened(
            _OWNER,
            _ask(),
            _click_later(20, _click()),
            then=_opened(surface.opened, _ask("req-2")),
        ),
        slot=surface.slot,
    )
    assert record.then is not None
    assert _answered(record.then, "approve_tool") == []
    assert [rid for rid, _ in _answered(record.then, "reject_tool")] == ["req-2"]


def _saved_prompts(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The script of a turn whose message is a saved prompt: a second run answers it."""
    monkeypatch.setattr(
        chat_runner, "_resolve_prompt_mention", lambda *_a, **_kw: ("the saved prompt", "ok", "")
    )
    return {"message": "/prompts get notes"}


@every_surface
@pytest.mark.parametrize("saved_prompt", [False, True], ids=["typed", "saved_prompt"])
@pytest.mark.asyncio
async def test_the_turn_that_passes_its_answer_on_opens_with_its_marks(
    preview: Callable[[bool], None],
    passed_on: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    surface: Surface,
    saved_prompt: bool,
) -> None:
    preview(surface.preview)
    script = _saved_prompts(monkeypatch) if saved_prompt else {}
    await run_turn(
        _opened(surface.opened, _ask(), _click_later(20, _click()), **script), slot=surface.slot
    )
    for mark in (
        "_directive_user_origin",
        "_directive_owner_origin",
        "_directive_channel_origin",
        "_card_origin",
        "_outside_sender",
        "_mirror_reply_only",
    ):
        assert passed_on.get(mark, False) is surface.opened.get(mark, False), mark
    assert passed_on["_directive_source_channels"] == surface.opened.get(
        "_directive_source_channels", ()
    )
    assert passed_on["_outside_text"] is opener_is_outside(
        SimpleNamespace(
            **{**surface.opened, "_crew_log_actor": surface.opened.get("_turn_actor", "")}
        )
    )
    assert passed_on["_turn_actor"] == surface.opened.get("_turn_actor", "user")


@pytest.mark.asyncio
async def test_a_saved_prompt_of_the_chats_creator_passes_its_answer_on_as_theirs(
    preview: Callable[[bool], None], passed_on: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    preview(True)

    def created(ctx: Any) -> None:
        _state, creator, _worker = _crew(monkeypatch)
        ctx.state._slots["chat-c"] = creator
        ctx.slot._lineage_minted, ctx.slot._created_by = True, "chat-c"

    script = _saved_prompts(monkeypatch)
    opened = {"_live_sender_key": "chat-c"}
    await run_turn(_opened(opened, _ask(), _click_later(20, _click()), setup=created, **script))
    assert passed_on["_live_sender_key"] == "chat-c"


@every_surface
@pytest.mark.asyncio
async def test_a_yes_during_its_turn_is_told_there_and_used_once(
    preview: Callable[[bool], None], passed_on: dict[str, Any], surface: Surface
) -> None:
    preview(surface.preview)
    record = await run_turn(
        _opened(
            surface.opened,
            Do(lambda ctx: setattr(ctx.slot, "_acp_client", ctx.provider)),
            _ask(),
            Wait(60),
            _click(),
            Wait(1),
            _ask("req-2"),
            Wait(1),
            _ask("req-3"),
        ),
        slot=surface.slot,
    )
    assert [rid for rid, _ in _answered(record, "approve_tool")] == ["req-2"]
    assert [rid for rid, _ in _answered(record, "reject_tool")] == ["req-1", "req-3"]
    told = [call.args[0] for call in record.calls("steer")]
    assert sum(APPROVAL_ANSWERED_RECOVERY_PREFIX in text for text in told) == 1
    assert passed_on == {}, "no second turn is told of a yes this one used"


@pytest.mark.asyncio
async def test_an_answer_passed_on_is_not_counted_as_a_message(
    preview: Callable[[bool], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    counted: list[int] = []
    milestones: list[str] = []
    monkeypatch.setattr(Stats, "inc_message_admitted", lambda _self: counted.append(1))
    monkeypatch.setattr("kiro_crew.milestones.record", milestones.append)
    await run_turn(_opened(_PERSON, _AFTER))
    await run_turn(_opened(OpenerMarks("made-up", user=True, outside=True).run_kwargs(), _AFTER))
    assert counted == [1]
    assert milestones.count("turns-sent") == 1


# ── The turns whose card keeps its window ──


def _joins(slot: Any, mark: str = "_turn_foreign_steered") -> None:
    """Another's text reached the running turn: a steer takes the owner's mark off it."""
    slot._turn_owner_sent = False
    setattr(slot, mark, True)


@pytest.mark.parametrize(
    "mark", ["_turn_channel_narrowed", "_turn_run_from_channel", "_turn_foreign_steered"]
)
@pytest.mark.asyncio
async def test_a_turn_two_people_wrote_waits_for_its_card(
    preview: Callable[[bool], None], passed_on: dict[str, Any], mark: str
) -> None:
    record = await run_turn(_opened(_OWNER, Do(lambda ctx: _joins(ctx.slot, mark)), _ask()))
    assert _answered(record, "reject_tool") == [("req-1", 600.0)]


@pytest.mark.parametrize(
    ("opened", "sender", "waits"),
    [
        pytest.param(_OWNER, _BY_OWNER, _WAIT, id="the_owner_in_their_own"),
        pytest.param(_PERSON, _BY_OWNER, 600.0, id="the_owner_in_a_persons"),
        pytest.param(SURFACES[0].opened, _BY_OWNER, 600.0, id="the_owner_in_a_channels"),
        pytest.param({}, _BY_OWNER, 600.0, id="the_owner_in_a_background_one"),
        pytest.param(_OWNER, _BY_PERSON, 600.0, id="a_person_in_the_owners"),
        pytest.param(_PERSON, _BY_PERSON, 600.0, id="a_person_in_a_persons"),
        pytest.param(_OWNER, {}, 600.0, id="automation_in_the_owners"),
    ],
)
@pytest.mark.asyncio
async def test_a_steered_turn_is_one_persons_only_when_all_of_it_is_the_owners(
    preview: Callable[[bool], None],
    passed_on: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    opened: dict[str, Any],
    sender: dict[str, Any],
    waits: float,
) -> None:
    preview(True)
    outcomes: list[str] = []

    async def steer(ctx: Any) -> None:
        ctx.slot._acp_client = ctx.provider
        monkeypatch.setattr(ctx.provider, "has_active_turn", lambda: True)
        outcomes.append(
            await steer_into_running_turn(ctx.state, ctx.slot, "and this", admission={}, **sender)
        )

    record = await run_turn(_opened(opened, Do(steer), _ask()))
    assert outcomes == [STEER_STEERED]
    assert _answered(record, "reject_tool") == [("req-1", waits)]


@pytest.mark.parametrize(
    ("opened", "waits"), [(_OWNER, _WAIT), (_PERSON, 600.0)], ids=["all_the_owners", "not_all"]
)
@pytest.mark.asyncio
async def test_a_turn_of_several_queued_messages_waits_unless_all_are_the_owners(
    preview: Callable[[bool], None], passed_on: dict[str, Any], opened: dict[str, Any], waits: float
) -> None:
    preview(True)
    entries = tuple({"id": name, "content": name} for name in ("one", "two"))
    record = await run_turn(_opened({**opened, "_queued_entries": entries}, _ask()))
    assert _answered(record, "reject_tool") == [("req-1", waits)]


@pytest.mark.parametrize(
    "opened",
    [{"_turn_provenance_restored": True}, {**_PERSON, "_approval_opener": NO_OPENER}],
    ids=["read_back_from_disk", "a_retry_of_one_that_had_no_opener"],
)
@pytest.mark.parametrize("saved_prompt", [False, True], ids=["typed", "saved_prompt"])
@pytest.mark.asyncio
async def test_a_turn_with_no_sure_author_waits_for_its_card(
    preview: Callable[[bool], None],
    passed_on: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    saved_prompt: bool,
    opened: dict[str, Any],
) -> None:
    script = _saved_prompts(monkeypatch) if saved_prompt else {}
    record = await run_turn(_opened(opened, _ask(), **script))
    assert _answered(record, "reject_tool") == [("req-1", 600.0)]


@pytest.mark.asyncio
async def test_a_channel_turn_in_a_shared_users_session_waits_for_its_card(
    preview: Callable[[bool], None], passed_on: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "kiro_crew.slack.turn_requester.shared_session_marked_in_memory", lambda _key: True
    )
    record = await run_turn(_opened(SURFACES[0].opened, _ask()))
    assert _answered(record, "reject_tool") == [("req-1", 600.0)]


@every_surface
@pytest.mark.parametrize("mark", ["_turn_foreign_steered", "_turn_channel_narrowed"])
@pytest.mark.asyncio
async def test_a_message_that_joins_during_the_wait_has_the_turn_wait_its_window_out(
    preview: Callable[[bool], None], passed_on: dict[str, Any], surface: Surface, mark: str
) -> None:
    preview(surface.preview)
    seen: list[Any] = []
    record = await run_turn(
        _opened(
            surface.opened,
            _click_later(5, Do(lambda ctx: _joins(ctx.slot, mark))),
            _ask(),
            Do(lambda ctx: seen.append(dict(ctx.slot._deferred_approvals))),
        ),
        slot=surface.slot,
    )
    assert _answered(record, "reject_tool") == [("req-1", 180.0 if surface.slot.app else 600.0)]
    assert seen == [{}], "no card stays open past its wait"
    assert passed_on == {}


@every_surface
@pytest.mark.asyncio
async def test_a_message_that_joins_while_the_card_is_prepared_leaves_the_late_yes(
    preview: Callable[[bool], None],
    passed_on: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    surface: Surface,
) -> None:
    preview(surface.preview)
    prepare = chat_tool_data.ask

    async def joined(turn: Any, event: Any) -> Any:
        if event.request_id == "req-2":
            _joins(turn.slot)
        return await prepare(turn, event)

    monkeypatch.setattr(chat_tool_data, "ask", joined)
    kept: list[int] = []
    record = await run_turn(
        _opened(
            surface.opened,
            _ask(),
            Wait(5),
            _click(),
            Wait(1),
            _ask("req-2"),
            Do(lambda ctx: kept.append(len(ctx.slot._late_answers))),
        ),
        slot=surface.slot,
    )
    assert _answered(record, "approve_tool") == []
    [(_, first_at), (second, second_at)] = _answered(record, "reject_tool")
    assert second == "req-2" and second_at - first_at >= (180 if surface.slot.app else 600)
    assert kept == [1], "the yes is not this turn's to use any more"


@pytest.mark.asyncio
async def test_a_preview_turned_on_during_the_wait_ends_the_chats_own_opener(
    preview: Callable[[bool], None], passed_on: dict[str, Any]
) -> None:
    """The key was made for a chat with no teammate, and one can stand behind it now."""
    record = await run_turn(
        _opened(_OWNER, _click_later(5, Do(lambda _ctx: preview(True))), _ask())
    )
    assert _answered(record, "reject_tool") == [("req-1", 600.0)]


# ── The marks ──


@pytest.mark.parametrize(
    ("others_wrote", "owner"),
    [(False, True), (True, False)],
    ids=["the_owners_chat", "a_teammate_wrote"],
)
def test_under_the_preview_words_that_may_be_a_teammates_take_no_owner_mark(
    preview: Callable[[bool], None], others_wrote: bool, owner: bool
) -> None:
    preview(True)
    asked = OpenerMarks("made-up", user=True, owner=True, sender="chat-9", outside=True)
    slot = SimpleNamespace(_others_wrote=others_wrote)
    marks = approval_opener.marks_to_reopen(slot, asked)
    assert (marks.owner, marks.user, bool(marks.sender)) == (owner, owner, owner)
    assert marks.opener == "made-up" and marks.outside is True


def test_the_chats_own_turn_passes_its_answer_on_unmarked() -> None:
    marks = OpenerMarks()
    entry: dict[str, Any] = {}
    marks.stamp(entry)
    assert (marks.run_kwargs(), marks.entry_meta(), entry) == ({}, {}, {})


def test_the_opener_is_read_from_the_key_whatever_the_rule_holds() -> None:
    assert approval_opener.opener_in("made-up/abc:chmod.*/etc/.*") == "made-up"
    assert approval_opener.opener_in("abc:chmod.*/etc/.*") == ""
    assert approval_opener.opened_key("made-up", "") == "", "an unnamed call has no key"


@every_surface
@pytest.mark.parametrize("others_wrote", [False, True])
@pytest.mark.asyncio
async def test_an_answer_that_waits_in_the_queue_opens_its_turn_the_same_way(
    preview: Callable[[bool], None],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    surface: Surface,
    others_wrote: bool,
) -> None:
    """Less the owner's mark when a teammate's turn ran before it."""
    preview(surface.preview)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.subagents = None
    slot = state.get_or_create_slot("chat-1", app=surface.slot.app)
    opened = surface.opened
    actor = opened.get("_turn_actor", "")
    asked = OpenerMarks(
        "made-up",
        user=opened.get("_directive_user_origin", False),
        owner=opened.get("_directive_owner_origin", False),
        channel=opened.get("_directive_channel_origin", False),
        source_channels=opened.get("_directive_source_channels", ()),
        card=opened.get("_card_origin", False),
        outside_sender=opened.get("_outside_sender", False),
        outside=opener_is_outside(SimpleNamespace(**{**opened, "_crew_log_actor": actor})),
        actor=actor,
        author=author_stamp(_ALICE),
        reply_only=opened.get("_mirror_reply_only", False),
    )
    yes = _yes()
    deferred_approvals.keep_late_answer(slot, "made-up/k", yes)
    monkeypatch.setattr("kiro_crew.crew_pause.holds_slot", lambda _slot: True)
    turn = MagicMock(_over=True)
    entry = MagicMock(key="made-up/k", asked_by=asked, saves_nothing=False)
    await chat_runner._pass_on_answer(turn, state, slot, entry, yes, "run it")
    assert [entry["content"] for entry in slot._queue] == ["run it"]
    monkeypatch.setattr("kiro_crew.crew_pause.holds_slot", lambda _slot: False)
    slot._others_wrote = others_wrote
    run_chat = MagicMock(return_value=MagicMock())
    monkeypatch.setattr(chat_runner, "spawn_guarded_turn", MagicMock(return_value=MagicMock()))
    monkeypatch.setattr(chat_runner, "_run_chat", run_chat)
    assert await chat_runner._start_next_queued_turn(state, slot) is True

    run = run_chat.call_args.kwargs
    assert run["_approval_opener"] == "made-up"
    for mark in ("_directive_user_origin", "_directive_owner_origin", "_directive_channel_origin"):
        lost = others_wrote and asked.owner and mark != "_directive_channel_origin"
        assert run.get(mark, False) is (opened.get(mark, False) and not lost), mark
    assert run["_expansions_off"] is True
    assert run.get("_directive_source_channels", ()) == asked.source_channels
    assert run.get("_card_origin", False) is asked.card
    assert run.get("_outside_sender", False) is asked.outside_sender
    assert run.get("_mirror_reply_only", False) is asked.reply_only
    assert run.get("_turn_actor", "") == actor
    assert (
        opener_is_outside(SimpleNamespace(**{**run, "_crew_log_actor": run.get("_turn_actor", "")}))
        is asked.outside
    )
    assert request_marks(reversed(slot.messages), "", slot).is_card() is asked.card
    slot._turn_row = slot.messages[-1]
    slot.append("user", "sent since", meta={"author": author_stamp(_BOB)})
    assert running_turn_initiator(slot).id == _ALICE.id


@pytest.mark.asyncio
async def test_a_card_turns_answer_leaves_the_card_mark_for_a_later_continue(
    preview: Callable[[bool], None], tmp_path: Any
) -> None:
    slot = _ChatSlot("chat-1")
    state = _make_state(tmp_path)
    slot.append("user", "typed by the owner")
    ran: list[Any] = []

    async def run(*_args: Any, _current_message: dict[str, Any]) -> None:
        ran.append(_current_message)

    marks = OpenerMarks("made-up", card=True)
    slot.enqueue_or_run_prompt(
        "run it",
        run,
        state,
        extra_meta=marks.entry_meta(),
        gateway_prompt_kind=APPROVAL_ANSWERED_PROMPT_KIND,
    )
    row = slot.messages[-1]
    slot.append("user", "sent before the turn started")
    await slot.task
    assert ran == [row], "the turn is told its own row, not the newest"
    slot.messages.pop()
    assert slot.messages[-1]["meta"][CARD_ORIGIN_META_KEY] is True
    assert request_marks(reversed(slot.messages), "", slot).is_card() is True
    slot.append("user", "typed by the owner again")
    assert request_marks(reversed(slot.messages), "", slot).is_card() is False


@pytest.mark.asyncio
@pytest.mark.usefixtures("small")
@pytest.mark.parametrize("archive", [True, False], ids=["archived", "never rotated"])
async def test_a_continue_finds_the_card_mark_of_a_row_above_its_window(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, archive: bool
) -> None:
    """The owner wrote after the card, so only the row of the passed-on answer says it."""
    state = _make_state(tmp_path)
    answered = _row(1, "inject", "run it")
    answered["meta"][CARD_ORIGIN_META_KEY] = True
    count = 20 if archive else 700
    rows = [_request(0, "owner"), answered, *_tools(2, count), _row(count + 2, "assistant", "so")]
    _write_rows(state.conversation_log, rows, drop=3 if archive else 0)
    entry = await _continue(state, monkeypatch)
    assert entry["meta"][CARD_ORIGIN_META_KEY] is True


@pytest.mark.asyncio
async def test_a_click_on_a_page_waits_at_its_card_here_too(
    preview: Callable[[bool], None], passed_on: dict[str, Any]
) -> None:
    ask = _screen_ask("kirocrew-core", "browser", _CLICK)
    record = await run_turn(_opened({"_card_origin": True}, ask))
    assert _answered(record, "reject_tool") == [("req-1", 600.0)]


@pytest.mark.asyncio
async def test_a_call_approved_in_one_turn_leaves_another_openers_card_and_yes() -> None:
    slot = _ChatSlot("chat-1")
    call = deferred_approvals.call_key(_ask())
    cards = {}
    for opener in ("", "made-up", "another"):
        key = approval_opener.opened_key(opener, call)
        future = asyncio.get_running_loop().create_future()
        cards[opener] = future
        row = slot.append("permission", "make deploy", "{}")
        slot._deferred_approvals[opener] = deferred_approvals.DeferredApproval(
            opener,
            future,
            key,
            row,
            MagicMock(crew_log_session="", crew_log_turn=0),
            {},
            MagicMock(),
            object(),
        )
        deferred_approvals.keep_late_answer(slot, key, _yes())
    deferred_approvals.note_call_approved(slot, _ask(), "made-up")
    assert {opener: future.done() for opener, future in cards.items()} == {
        "": False,
        "made-up": True,
        "another": False,
    }
    assert list(slot._late_answers) == [call, approval_opener.opened_key("another", call)]


@pytest.mark.parametrize(
    ("marks", "had"),
    [
        ({}, ""),
        ({"_card_origin": True, "_approval_opener": "made-up"}, "made-up"),
        ({"_card_origin": True, "_approval_deferred": False}, None),
    ],
    ids=["the_chats_own", "a_cards", "asked_nothing"],
)
def test_a_turn_someone_joined_still_closes_the_cards_it_asked(
    preview: Callable[[bool], None], marks: dict[str, Any], had: str | None
) -> None:
    slot = _ChatSlot("chat-1")
    slot._turn_foreign_steered = True
    turn = SimpleNamespace(**{"_approval_opener": "", "_approval_deferred": True, **marks})
    assert approval_opener.opener_it_had(slot, turn) == had


@pytest.mark.asyncio
async def test_the_shared_users_record_is_read_off_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.slack import turn_requester

    read_in: list[int] = []
    loaded = turn_requester._loaded_marks

    def load() -> set[str] | None:
        read_in.append(threading.get_ident())
        return loaded()

    monkeypatch.setattr(turn_requester, "_loaded_marks", load)
    turn = SimpleNamespace(
        session_key="slack:1", _directive_channel_origin=True, _approval_opener="made-up"
    )
    slot = _ChatSlot("chat-1")
    slot._turn_channel_origin = True
    assert approval_opener.opener_of(slot, turn) is None, "unread, so taken as marked"
    await approval_opener.ready_opener(turn)
    assert read_in and threading.get_ident() not in read_in
    assert approval_opener.opener_of(slot, turn) == "made-up"


@pytest.mark.asyncio
async def test_a_mode_that_approves_the_call_again_closes_the_card_its_turn_left_open(
    preview: Callable[[bool], None], passed_on: dict[str, Any]
) -> None:
    seen: list[Any] = []
    record = await run_turn(
        _opened(
            {"_outside_text": True},
            _ask(),
            Do(lambda ctx: setattr(ctx.slot, "_trust", True)),
            _ask("req-2"),
            Wait(1),
            Do(lambda ctx: seen.extend(card.get("resolved") for card in _cards(ctx.slot))),
        )
    )
    assert [rid for rid, _ in _answered(record, "approve_tool")] == ["req-2"]
    assert len(seen) == 1 and seen[0] is not None


@every_surface
@pytest.mark.asyncio
async def test_the_cards_of_a_passed_on_answer_are_of_the_person_who_asked(
    preview: Callable[[bool], None], monkeypatch: pytest.MonkeyPatch, surface: Surface
) -> None:
    """Someone else wrote in the chat while the turn waited at the card: the further turn is
    not theirs, and is charged to the one who asked, not to the turn that ended."""
    preview(surface.preview)
    authors: list[Any] = []
    charged: list[Any] = []

    def record(_slot: Any, _text: str, _run: Any, _state: Any, **entry: Any) -> None:
        authors.append(entry["author"])
        charged.append((turn_gate._INITIATOR.get(), turn_gate._ADMITTED_WORK.get()))

    monkeypatch.setattr(_ChatSlot, "enqueue_or_run_prompt", record)

    def bob_writes(ctx: Any) -> None:
        ctx.slot.append("user", "mine", meta={"author": author_stamp(_BOB)})

    def alices(ctx: Any) -> None:
        # No row of a person's own opened the turn, so the newest one says who asks.
        ctx.slot._turn_row = None
        ctx.slot.append("user", "hers", meta={"author": author_stamp(_ALICE)})

    await run_turn(
        _opened(
            surface.opened,
            Do(alices),
            _click_later(5, Do(bob_writes)),
            _ask(),
            _click_later(20, _click()),
        ),
        slot=surface.slot,
    )
    assert [author["id"] for author in authors] == [_ALICE.id]
    assert charged == [(budget_id(_ALICE.id), "")]


@pytest.mark.parametrize("restored", [False, True], ids=["live", "restored"])
@pytest.mark.parametrize("role", ["inject", "user"])
@pytest.mark.asyncio
async def test_a_retry_is_of_the_person_whose_turn_it_retries(
    preview: Callable[[bool], None], monkeypatch: pytest.MonkeyPatch, role: str, restored: bool
) -> None:
    """Someone else's message is the newest when the turn is queued again. An author read
    back from disk is not verified, so that turn's retry is charged to nobody."""
    preview(True)
    queued: list[dict[str, Any]] = []

    async def retry(turn: Any) -> None:
        turn.slot.append("user", "mine", meta={"author": author_stamp(_BOB)})
        turn_ledgers._queue_recovery(turn, 0, "go on", kind="hook", extra_meta=row["meta"])
        queued.append(turn.slot.queue_pop(0))

    monkeypatch.setattr(chat_runner, "_turn_stop_hook", retry)
    row = {"role": role, "content": "go", "meta": {"author": author_stamp(_ALICE)}}
    await run_turn(
        TurnScript(
            message="go",
            user_row=False,
            run_kwargs={"_current_message": row, "_turn_provenance_restored": restored},
            events=[_AFTER, _DONE],
        )
    )
    if restored:
        assert "author" not in queued[0]["meta"]
        return
    assert turn_gate.queued_initiator(queued) == budget_id(_ALICE.id)
    slot = _ChatSlot("chat-1")
    slot.append("user", "mine", meta={"author": author_stamp(_BOB)})
    slot._turn_row = {"role": "inject", "content": "go on", "meta": queued[0]["meta"]}
    assert running_turn_initiator(slot).id == _ALICE.id


@pytest.mark.asyncio
async def test_a_record_being_read_makes_the_loop_wait_for_nothing() -> None:
    from kiro_crew.slack import turn_requester

    with turn_requester._marks_lock:
        assert turn_requester.shared_session_marked_in_memory("slack:1") is True


@pytest.mark.parametrize("narrowed", [False, True])
def test_a_retry_of_the_turn_keeps_the_yes_until_someone_else_wrote_in_it(
    preview: Callable[[bool], None], narrowed: bool
) -> None:
    from kiro_crew.dashboard.slot_queue_repository import APPROVAL_OPENER_KEY, stamp_approval_opener

    preview(True)
    slot = _ChatSlot("chat-1")
    qid = slot.queue_append("again")
    slot._turn_foreign_steered = narrowed
    turn = SimpleNamespace(_card_origin=True, _approval_opener="made-up")
    stamp_approval_opener(slot, qid, approval_opener.opener_of_retry(slot, turn))
    kept = slot._queue[0][APPROVAL_OPENER_KEY]
    assert (kept == "made-up") is not narrowed
    slot._turn_foreign_steered = False
    retry = SimpleNamespace(_card_origin=True, _approval_opener=kept)
    assert approval_opener.opener_of(slot, retry) == (None if narrowed else "made-up")
    slot.queue_edit_by_id(qid, "other words")
    assert APPROVAL_OPENER_KEY not in slot._queue[0]


def test_a_teammates_turn_passes_its_answer_on_as_theirs() -> None:
    """A teammate's turn in a session carries their mark to the turn that passes its
    late answer on, as the owner's does; the crew's own marks drop it."""
    turn = SimpleNamespace(
        _directive_user_origin=True,
        _directive_owner_origin=False,
        _directive_teammate_origin=("ssm:x",),
        _directive_channel_origin=False,
        _directive_source_channels=(),
        _vouched_sender="",
        _card_origin=False,
        _crew_log_actor="user",
    )
    marks = approval_opener.marks_of(
        turn, "made-up/abc", asker=Principal.system("cron"), reply_only=False
    )
    assert marks.run_kwargs()["_directive_teammate_origin"] == ("ssm:x",)
    entry: dict[str, Any] = {}
    marks.stamp(entry)
    assert entry["_directive_teammate_origin"] == ("ssm:x",)
    assert marks.as_the_crews().run_kwargs()["_directive_teammate_origin"] == ()


def test_a_late_answer_turn_rests_on_everyone_the_asking_turn_ran() -> None:
    """Teammates whose words the asking turn ran (``turn_sender.of_turn``) ride to the
    turn that passes its answer on, started now or queued, so that turn follows the
    chat's mode only while they are all admitted; the crew's marks keep them."""
    from kiro_crew.shared_crew.turn_sender import RESTS_ON_KEY

    slot = SimpleNamespace(
        _turn_teammate_sent=True, _turn_teammate_who=("ssm:a",), _turn_contributors=("ssm:b",)
    )
    turn = SimpleNamespace(
        slot=slot,
        _directive_user_origin=True,
        _directive_owner_origin=False,
        _directive_teammate_origin=("ssm:a",),
        _directive_channel_origin=False,
        _directive_source_channels=(),
        _vouched_sender="",
        _card_origin=False,
        _crew_log_actor="user",
    )
    marks = approval_opener.marks_of(
        turn, "made-up/abc", asker=Principal.system("cron"), reply_only=False
    )
    assert set(marks.run_kwargs()["_directive_rests_on"]) == {"ssm:a", "ssm:b"}
    entry: dict[str, Any] = {}
    marks.stamp(entry)
    assert set(entry[RESTS_ON_KEY]) == {"ssm:a", "ssm:b"}
    assert set(marks.as_the_crews().run_kwargs()["_directive_rests_on"]) == {"ssm:a", "ssm:b"}

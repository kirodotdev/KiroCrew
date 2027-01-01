"""What a slot-list pass keeps of each chat with Runtime Fabric on (``slot_row_memo_fabric``).

The owner's redaction setting is off by default, and the owner's list then shows every
text as written. Held here: the rows equal the ones main builds with nothing kept, for
every kind of chat, change and reader; each thing that ends a memo ends it at the next row,
so what the owner may see reaches nobody else; and the default state is the one the
gateway's own start leaves. The last part is what a walk over all rows of a chat gives,
which is kept whoever reads.
"""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import gc
import json
import random
import weakref
from collections import Counter
from collections.abc import Callable
from itertools import chain
from typing import Any
from unittest.mock import MagicMock

import pytest
from first_stage_helpers import opened, whole_answers
from test_credential_redaction_switch import _GOVERNED, _host_policy
from test_first_stage_chat import home  # noqa: F401 -- a fixture: a home with three saved chats
from test_slot_row_memo import (  # noqa: F401 -- _state and _no_check_status are fixtures
    _frames,
    _no_check_status,
    _register,
    _retitle,
    _state,
)

from kiro_crew import redaction_seams
from kiro_crew.dashboard import cut_turn, slot_row_memo_fabric
from kiro_crew.dashboard.chat_utils_display import display_redaction_stamp
from kiro_crew.dashboard.chat_utils_injected_rows import _reorder_queued_rows
from kiro_crew.dashboard.handlers import credential_redaction
from kiro_crew.dashboard.slot_row_memo import MAX_MEMO_TAIL
from kiro_crew.dashboard.state import _PROMPT_ROLES, _TRANSIENT_ROLES, DashboardState
from kiro_crew.dashboard.state_parts import slots_frame
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.platform.context import current_context, set_context
from kiro_crew.platform.defaults import DefaultCredentialPolicy
from kiro_crew.security import redaction_switch
from kiro_crew.testing.synthetic_credentials import github_classic

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

SECRET = github_classic(seed=7)
#: A channel id that reads as a credential: how it is drawn depends on the reader too.
CHANNEL = github_classic(seed=8)

PAGE, TURN, TEAMMATE, FILES = "owner's page", "owner's turn", "teammate", "owner's Files view"

#: The scope the pass of each reader runs in.
READERS: dict[str, Callable[[], Any]] = {
    PAGE: contextlib.nullcontext,
    TURN: lambda: redaction_seams.output_seam(redaction_seams.CHAT),
    TEAMMATE: redaction_switch.always_scan,
    FILES: redaction_switch.owner_view,
}


@pytest.fixture
def redaction_off() -> None:
    """The setting as the start of a gateway without a stored choice publishes it."""
    redaction_seams.publish(True)


def _whole_lists(state: DashboardState) -> str:
    """The list with each of the flags that say who may see the status of a linked pull
    request."""
    flags = ({"include_check_status": True}, {"dashboard_user": True})
    return json.dumps([state.serialize_slots(**flag) for flag in flags])


def _from_nothing(state: DashboardState, build: Callable[[Any], str] = _frames) -> str:
    """The same frames as main builds them, with nothing kept of any chat."""
    with pytest.MonkeyPatch.context() as patched:
        patched.setenv(RUNTIME_FABRIC_ENV, "0")
        patched.setattr(slots_frame, "_row_memo_context", lambda _self: None)
        return build(state)


def _assert_equal(got: str, want: str, when: str) -> None:
    if got != want:  # row by row: two texts of this size take pytest minutes to compare
        for ours, theirs in zip(chain(*json.loads(got)), chain(*json.loads(want)), strict=True):
            assert ours == theirs, when
        pytest.fail(when)


def _counted(state: DashboardState) -> tuple[str, Counter[str]]:
    """The frames of one pass, and how many parts of them it took from a memo or built."""
    passes: list[Any] = []
    real = slots_frame._row_memo_context
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(
            slots_frame, "_row_memo_context", lambda s: passes.append(real(s)) or passes[-1]
        )
        frames = _frames(state)
    (ctx,) = passes
    return frames, Counter() if ctx is None else ctx.counts


def _hits(state: DashboardState) -> tuple[int, int, int]:
    """How many summaries, titles and channel rows one pass takes from a memo."""
    counts = _counted(state)[1]
    return counts["summary_hit"], counts["redacted_hit"], counts["links_hit"]


# ── the rows are the same ───────────────────────────────────────────────────

_STOP = json.dumps({"kind": "stop_event", "id": "s1", "state": "stopped"})
_CARD = json.dumps({"request_id": "r1", "tool": "shell"})
_CUT = {"kind": "gateway_restart_interruption"}

#: Every kind of row a chat holds: role, text, class, meta.
ROWS: tuple[tuple[str, str, str, dict[str, Any] | None], ...] = (
    ("user", "please look at https://github.com/acme/public/pull/4", "msg", None),
    ("user", f"my token is {SECRET}", "msg", None),
    ("user", "and one more thing", "msg", {"steer": True}),
    ("user", "[Wake-up] look again", "msg", {"inboxDeliveryId": "sch_a_1"}),
    ("user", "/compact", "msg", None),
    ("assistant", "done, see https://github.com/acme/private/pull/2", "msg", None),
    ("assistant", f"the **token** is `{SECRET}` and it works", "msg", None),
    ("assistant", f"which one? [OPTIONS: keep {SECRET} | drop it]", "msg", None),
    ("assistant", "<thinking>\nhm\n</thinking>\nhere it is", "msg", None),
    ("assistant", "the history was compacted", "msg", {"kind": "compaction"}),
    ("assistant", "", "msg", {"file_changes": [{"path": "a.py"}]}),
    ("tool", "Running: pytest -q", "tool", {"tool_call_id": "t1", "status": "completed"}),
    ("tool", f"Running: export T={SECRET}", "tool", {"tool_call_id": "t2", "kind": "execute"}),
    ("tool_result", "12 passed", "tool", None),
    ("inject", "the queue moved", "reconcile-note", {"noteSession": "a"}),
    ("inject", "the build failed", "msg", {"injectKind": "webhook"}),
    ("inject", "the nightly report", "msg", {"injectKind": "cron"}),
    ("inject", "go on", "msg", {"injectKind": "recovery"}),
    ("inject", "go on", "msg", {"injectKind": "recovery", "cutTurn": "m1"}),
    ("nudge", "cycle 3", "msg", None),
    ("subagent", "the sub-agent is done", "msg", None),
    ("error", "the model is busy", "msg", None),
    ("error", "trying again", "msg", {"kind": "transient_retry"}),
    ("error", "The gateway restarted", "msg", _CUT),
    ("error", "please sign in", "msg", {"kind": "auth_required"}),
    ("system", _STOP, _STOP, None),
    ("system", "stopped", "msg", {"kind": "stop_event"}),
    ("notice", "a new conversation", "msg", {"kind": "conversation_reset"}),
    ("permission", "may I?", _CARD, None),
    ("elicitation", "which file?", _CARD, None),
    ("queued", "and then this", "", None),
    ("queued", f"and use {SECRET}", "", None),
    ("streaming", "", "streaming", None),
    ("chunk", "str", "chunk", None),
    ("done", "", "done", None),
)

_TITLES = ("A plain title", f"about {SECRET}", "", "wörk in prögress")


def _add_row(slot: Any, rng: random.Random, rows: Any = ROWS) -> None:
    role, text, cls, meta = rng.choice(rows)
    if role == "queued":
        cls = json.dumps({"queue_id": f"q{rng.random()}"})
    slot.append(role, text, cls, meta=dict(meta) if meta else None, broadcast=False)


def _edit_newest(slot: Any, rng: random.Random) -> None:
    if slot.messages:
        text = rng.choice(("edited", f"now {SECRET}", "pick [OPTIONS: left | right]"))
        slot.messages[-1]["content"] = text
        slot._dirty = True


def _mark_newest(slot: Any, rng: random.Random) -> None:
    saved = [row for row in slot.messages if row["role"] not in _TRANSIENT_ROLES]
    if saved:
        saved[-1].setdefault("meta", {})["kind"] = rng.choice(("compaction", "stop_event"))
        slot._dirty = True


def _reorder_the_queue(slot: Any, rng: random.Random) -> None:
    """Nothing on the slot says so: no row is saved by it."""
    waiting = [json.loads(row["cls"]) for row in slot.messages if row["role"] == "queued"]
    rng.shuffle(waiting)
    _reorder_queued_rows(slot.messages, [entry["queue_id"] for entry in waiting])


def _end_quietly(slot: Any, _rng: random.Random) -> None:
    """What a running turn writes on its tool row when a directive ends it. Nothing on the
    slot says so either."""
    for row in reversed(slot.messages):
        if row["role"] == "tool":
            row["meta"]["ends_turn"] = True
            return


def _rewind(slot: Any, rng: random.Random) -> None:
    slot.messages = slot.messages[: -rng.randint(1, 3)]
    slot._dirty = True


def _start_or_end_a_turn(slot: Any, _rng: random.Random) -> None:
    slot._task = None if slot._task else MagicMock(done=lambda: False)


def _ask_or_answer(slot: Any, _rng: random.Random) -> None:
    slot._question_pending = {} if slot._question_pending else {"q": {}}


#: What can happen to one chat between two passes.
CHANGES: tuple[Callable[[Any, random.Random], None], ...] = (
    _add_row,
    _add_row,
    _edit_newest,
    _mark_newest,
    _rewind,
    _reorder_the_queue,
    _end_quietly,
    _start_or_end_a_turn,
    _ask_or_answer,
    lambda slot, rng: _retitle(slot, rng.choice(_TITLES)),
    lambda slot, _rng: slot.purge_chunks(),
    lambda slot, rng: setattr(slot, "_slack_channel", rng.choice(("C0123", CHANNEL))),
)


def _change_links(state: DashboardState, key: str, rng: random.Random) -> None:
    sessions, name, target = state.sessions, f"dashboard:{key}", rng.choice(("1234567", CHANNEL))
    rng.choice(
        (
            lambda: sessions.set_mirror_link(name, ChannelLink("discord", target, None)),
            lambda: sessions.set_slack_link(name, "1700000000.000100", target),
            lambda: sessions.set_mirror_paused(name, True),
            lambda: sessions.clear_mirror_link(name),
        )
    )()


def _fleet(state: DashboardState, rng: random.Random, chats: int) -> list[Any]:
    fleet = []
    with state.suspend_slots_push():
        for i in range(chats):
            slot = state.get_or_create_slot(f"chat-{i:03d}")
            _retitle(slot, rng.choice(_TITLES))
            for _ in range(rng.choice((0, 1, 4, 12, 45))):
                _add_row(slot, rng)
            if rng.random() < 0.4:
                _change_links(state, slot.key, rng)
            fleet.append(slot)
    return fleet


def _assert_same_for_every_reader(state: DashboardState, when: str) -> None:
    # One reader right after the other: each meets what the one before it left.
    for reader, scope in READERS.items():
        with scope():
            first, again, plain = _frames(state), _frames(state), _from_nothing(state)
            whole, whole_plain = _whole_lists(state), _from_nothing(state, _whole_lists)
        _assert_equal(first, plain, f"{when}: {reader}")
        _assert_equal(again, plain, f"{when}: {reader}, the second pass")
        _assert_equal(whole, whole_plain, f"{when}: {reader}, the whole list")
        as_written = reader == FILES or (reader != TEAMMATE and redaction_seams.published_off())
        assert (SECRET in plain) is as_written, f"{when}: {reader}"


@pytest.mark.parametrize("seed", range(4))
def test_rows_equal_rows_built_from_nothing(
    state: DashboardState, redaction_off: None, seed: int
) -> None:
    rng = random.Random(seed)
    fleet = _fleet(state, rng, chats=75)
    _register(state, "discord", True)
    _assert_same_for_every_reader(state, "cold")
    for change in range(3):
        for slot in fleet:
            rng.choice(CHANGES)(slot, rng)
            if rng.random() < 0.1:
                _change_links(state, slot.key, rng)
        _assert_same_for_every_reader(state, f"change {change}")
    redaction_seams.publish(False)
    _assert_same_for_every_reader(state, "redaction on")
    redaction_seams.publish(True)
    for slot in fleet[::2]:
        _add_row(slot, rng)
    _assert_same_for_every_reader(state, "redaction off again")


# ── the default state keeps its rows ────────────────────────────────────────


def _three_chats(state: DashboardState) -> list[Any]:
    chats = []
    for key in ("chat-a", "chat-b", "chat-c"):
        slot = state.get_or_create_slot(key)
        slot.append("user", "what is the token?", "msg")
        pull = "https://github.com/acme/private/pull/2"
        slot.append("assistant", f"it is {SECRET}, see {pull}", "msg")
        _retitle(slot, f"{key} about {SECRET}")
        chats.append(slot)
    return chats


@pytest.mark.asyncio
async def test_the_state_the_gateways_own_start_leaves_keeps_its_rows(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, home: Any  # noqa: F811
) -> None:
    """Nothing here publishes the setting but the start (``first_stage_chat.open_state``)."""
    assert not redaction_seams.published_off()
    async with opened(tmp_path, monkeypatch) as at:
        async with whole_answers(at, monkeypatch) as state:
            assert redaction_switch.reads_the_default() and redaction_seams.published_off()
            assert display_redaction_stamp() is None
            for slot in state._slots.values():
                slot.append("assistant", f"the token is {SECRET}", "msg")
            first = _frames(state)
            assert _hits(state)[:2] == (3, 3)  # this start's sessions double counts no links
            again = _frames(state)
            with redaction_switch.always_scan():
                masked = _frames(state)
    _assert_equal(again, first, "a later pass")
    assert SECRET in first and SECRET not in masked


def test_a_second_pass_builds_only_the_chat_that_changed(
    state: DashboardState, redaction_off: None
) -> None:
    chats = _three_chats(state)
    _frames(state)
    assert _hits(state) == (3, 3, 3)
    chats[1].append("user", "thanks", "msg")
    assert _hits(state) == (2, 3, 3)
    _retitle(chats[2], "another title")
    assert _hits(state) == (3, 2, 3)
    state.sessions.set_mirror_link("dashboard:chat-a", ChannelLink("discord", "1234567", None))
    assert _hits(state) == (3, 3, 0)
    assert _hits(state) == (3, 3, 3)


def test_with_the_fabric_off_such_a_pass_keeps_nothing(
    state: DashboardState, redaction_off: None, runtime_fabric_off: None
) -> None:
    slot = _three_chats(state)[0]
    slot._row_summary_memo = slot._row_redacted_memo = slot._slot_links_memo = None
    assert slots_frame._row_memo_context(state) is None
    assert SECRET in _frames(state)
    assert slot._row_summary_memo is slot._row_redacted_memo is slot._slot_links_memo is None


# ── what ends a memo ────────────────────────────────────────────────────────


@pytest.mark.parametrize("off", [True, False])
def test_only_who_sees_text_as_written_while_redaction_is_off_has_a_stamp(off: bool) -> None:
    redaction_seams.publish(off)
    for reader, scope in READERS.items():
        with scope():
            stamp = slot_row_memo_fabric.as_written_stamp()
            assert (stamp is not None) is (off and reader != TEAMMATE), reader
            assert stamp is None or display_redaction_stamp() is None, reader


def test_turning_redaction_on_masks_the_next_pass(
    state: DashboardState, redaction_off: None
) -> None:
    _three_chats(state)
    assert SECRET in _frames(state) and _hits(state) == (3, 3, 3)
    redaction_seams.publish(False)
    assert SECRET not in _frames(state)


def test_turning_redaction_off_shows_the_next_pass_as_written(state: DashboardState) -> None:
    _three_chats(state)
    assert SECRET not in _frames(state) and _hits(state) == (3, 3, 3)
    redaction_seams.publish(True)
    assert _hits(state) == (0, 0, 0)
    assert SECRET in _frames(state)
    _assert_equal(_frames(state), _from_nothing(state), "turned off")


def test_a_setting_turned_on_and_off_again_ends_every_memo(
    state: DashboardState, redaction_off: None
) -> None:
    _three_chats(state)
    _frames(state)
    redaction_seams.publish(False)
    redaction_seams.publish(True)
    assert _hits(state) == (0, 0, 0)
    assert _hits(state) == (3, 3, 3)


def test_an_organisations_rule_that_keeps_redaction_on_ends_every_memo(
    state: DashboardState, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(redaction_switch, "_path", lambda: tmp_path / "credential_redaction.json")
    monkeypatch.setattr(credential_redaction, "_audit", lambda **_row: True)
    monkeypatch.setattr(credential_redaction, "_pushed_enabled", None)
    _three_chats(state)
    _host_policy(monkeypatch, {})
    credential_redaction.seed_pushed_switch()
    assert SECRET in _frames(state) and _hits(state) == (3, 3, 3)
    _host_policy(monkeypatch, _GOVERNED)
    credential_redaction.push_switch_moved_by_policy({"state": MagicMock()}, MagicMock())
    assert SECRET not in _frames(state)


#: An address whose ``?token=`` a platform calls public, and the target of a channel there.
ROOM = "https://chat.example.com/room"
ROOM_LINK = f"{ROOM}?token=abcdefgh12345678ZYXWvut"


class _Policy(DefaultCredentialPolicy):
    """A platform's policy: the addresses whose token is public, and a read that can fail."""

    addresses = frozenset({ROOM})
    fails = False

    def token_param_exempt_url_prefixes(self) -> frozenset[str]:
        if self.fails:
            raise RuntimeError("the policy cannot be read")
        return self.addresses


def test_another_answer_of_the_platforms_policy_ends_every_memo(
    state: DashboardState, redaction_off: None
) -> None:
    """The owner's page masks the target of a channel link whatever the setting, unless the
    policy calls its token public."""
    policy = _Policy()
    set_context(dataclasses.replace(current_context(), credentials=policy))
    _three_chats(state)
    state.sessions.set_mirror_link("dashboard:chat-a", ChannelLink("discord", ROOM_LINK, None))
    policy.fails = True
    _assert_same_for_every_reader(state, "the policy cannot be read")
    assert ROOM_LINK[-6:] not in _frames(state)
    policy.fails = False
    _assert_same_for_every_reader(state, "it is read")
    assert ROOM_LINK[-6:] in _frames(state)
    policy.addresses = frozenset()
    _assert_same_for_every_reader(state, "it names no address")
    assert ROOM_LINK[-6:] not in _frames(state)


def test_an_owners_pass_and_a_teammates_run_in_turn(
    state: DashboardState, redaction_off: None
) -> None:
    """Neither is given the other's rows, and neither takes the other's memos away. The
    source-link chips, which redaction does not touch, both take from one memo."""
    _three_chats(state)
    with redaction_switch.always_scan():
        later = contextvars.copy_context()  # what a task or a timer started in there runs in
    assert SECRET not in later.run(_frames, state)
    assert SECRET in _frames(state)
    for _ in range(2):
        masked, counts = later.run(_counted, state)
        assert SECRET not in masked and counts["summary_hit"] == counts["links_hit"] == 3
        assert counts["chips_hit"] == 3
        written, counts = _counted(state)
        assert SECRET in written and counts["summary_hit"] == counts["links_hit"] == 3
        assert counts["chips_hit"] == 3


def test_the_owners_running_turn_has_memos_of_its_own(
    state: DashboardState, redaction_off: None
) -> None:
    """A channel id that reads as a credential shows its tail in the turn's rows and nothing
    of it in the page's."""
    state.get_or_create_slot("chat-a").append("user", "hi", "msg")
    state.sessions.set_mirror_link("dashboard:chat-a", ChannelLink("discord", CHANNEL, None))
    frames = {}
    for reader in (PAGE, TURN):
        with READERS[reader]():
            frames[reader] = _from_nothing(state)
    assert CHANNEL[-6:] in frames[TURN] and CHANNEL[-6:] not in frames[PAGE]
    for hits in (0, 1, 1):
        for reader, want in frames.items():
            with READERS[reader]():
                got, counts = _counted(state)
            _assert_equal(got, want, reader)
            assert counts["links_hit"] == hits


def _rows_around(
    state: DashboardState, between: Callable[[int], None], text: str = SECRET
) -> list[bool]:
    """One pass over the owner's whole list that runs *between* after each row, as the loop
    runs; whether each row shows *text*. Each shows the status of its pull request."""
    rows: list[dict[str, Any]] = []
    build = slots_frame._build_rows(
        state,
        list(state._slots.values()),
        rows,
        {},
        include_check_status=True,
        dashboard_user=False,
    )
    for built, _ in enumerate(build, 1):
        between(built)
    assert all("ci" in row["source_links"][0] for row in rows)
    return [text in json.dumps(row) for row in rows]


def test_redaction_turned_on_between_two_rows_masks_the_rows_after_it(
    state: DashboardState, redaction_off: None
) -> None:
    _three_chats(state)
    _frames(state)
    shown = _rows_around(state, lambda built: redaction_seams.publish(False))
    assert shown == [True, False, False]


def test_a_row_built_while_redaction_was_on_is_kept_for_nobody(
    state: DashboardState, redaction_off: None
) -> None:
    """On for the second row only."""
    _three_chats(state)
    shown = _rows_around(state, lambda built: redaction_seams.publish(built != 1))
    assert shown == [True, False, True]
    _assert_equal(_frames(state), _from_nothing(state), "the next pass")


def test_a_policy_that_changes_between_two_rows_holds_for_the_rows_after_it(
    state: DashboardState, redaction_off: None
) -> None:
    policy = _Policy()
    set_context(dataclasses.replace(current_context(), credentials=policy))
    for chat in _three_chats(state):
        link = ChannelLink("discord", ROOM_LINK, None)
        state.sessions.set_mirror_link(f"dashboard:{chat.key}", link)
    _frames(state)
    shown = _rows_around(
        state, lambda built: setattr(policy, "addresses", frozenset()), ROOM_LINK[-6:]
    )
    assert shown == [True, False, False]


def test_a_row_built_while_the_policy_differed_is_kept_for_nobody(
    state: DashboardState, redaction_off: None
) -> None:
    """The policy cannot be read for the second row of one pass. A later pass begins under the
    same answer as that one, and redaction is turned on after its first row."""
    policy = _Policy()
    set_context(dataclasses.replace(current_context(), credentials=policy))
    _three_chats(state)
    _rows_around(state, lambda built: setattr(policy, "fails", built == 1))
    shown = _rows_around(state, lambda built: redaction_seams.publish(False))
    assert shown == [True, False, False]


def test_a_closed_chat_is_let_go(state: DashboardState, redaction_off: None) -> None:
    chats = [weakref.ref(slot) for slot in _three_chats(state)]
    _frames(state)
    state._slots.clear()
    gc.collect()
    assert [chat() for chat in chats] == [None, None, None]


# ── the walks over all rows ─────────────────────────────────────────────────


_WAKE = {"inboxDeliveryId": "sch_a_1"}


def _cut_chat(state: DashboardState) -> Any:
    """A chat whose cut turn waits for Resume below a wake-up: that turn ends at row 3."""
    slot = state.get_or_create_slot("chat-cut")
    slot.append("user", "count the files", "msg")
    slot.append("assistant", "I start", "msg")
    slot.append("error", "restarted", "msg", meta=dict(_CUT))
    slot.append("user", "[Wake-up]", "msg", meta=dict(_WAKE))
    slot.append("assistant", "ok", "msg")
    return slot


def _chat_gone_on(state: DashboardState) -> Any:
    """The same chat after the person wrote again: no cut turn waits."""
    slot = _cut_chat(state)
    slot.append("user", "never mind", "msg")
    slot.append("assistant", "ok", "msg")
    return slot


class _Row(dict):  # type: ignore[type-arg]
    """A row that counts how often it is read."""

    reads = 0

    def get(self, *key: Any) -> Any:
        self.reads += 1
        return super().get(*key)


@pytest.mark.parametrize("running", [False, True], ids=["at rest", "in a turn"])
def test_an_unchanged_chat_is_walked_once_whoever_reads(
    state: DashboardState, redaction_off: None, running: bool
) -> None:
    """In a turn too, where the newest prompt is as far up as the turn is long."""
    slot = state.get_or_create_slot("chat-a")
    slot.append("user", "count the files", "msg")
    for _ in range(MAX_MEMO_TAIL + 1):  # past the rows the summary's memo compares each time
        slot.append("tool", "Running: ls", "tool")
    slot.append("assistant", "twelve so far", "msg")
    slot._task = MagicMock(done=lambda: False) if running else None
    old = slot.messages[1] = _Row(slot.messages[1])
    reads = []
    for off in (True, False, True):
        redaction_seams.publish(off)
        for scope in READERS.values():
            with scope():
                (row,) = state.serialize_slots()
            assert row["running"] is running and row["interrupted"] is False
            assert row["last_turn_ts"] == slot.messages[0 if running else -1]["ts"]
            assert row["messages"] == len(slot.messages)
            reads.append(old.reads)
    assert reads[0] > 0 and set(reads) == {reads[0]}


def _kept(slot: Any) -> tuple[int | None, int, str]:
    """Where the cut turn of *slot* ends, how many of its rows are saved ones and when it was
    last asked something, as kept."""
    rows = slot.messages
    return (
        slot_row_memo_fabric.cut_turn_end(slot, rows),
        slot_row_memo_fabric.durable_rows(slot, rows, _TRANSIENT_ROLES),
        slot_row_memo_fabric.prompt_ts(slot, rows, _PROMPT_ROLES),
    )


def _walked(slot: Any) -> tuple[int | None, int, str]:
    """The same three, read off the rows."""
    rows = slot.messages
    saved = [row for row in rows if row["role"] not in _TRANSIENT_ROLES]
    asked = [row["ts"] for row in rows if row["role"] in _PROMPT_ROLES]
    return cut_turn.cut_turn_end(rows), len(saved), asked[-1] if asked else ""


def _fill_the_window(slot: Any) -> None:
    """A live row on a full window: its rows move up, and neither their number nor
    ``_dirty_gen`` changes."""
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr("kiro_crew.dashboard.state._MAX_SLOT_MESSAGES", len(slot.messages))
        slot.append("done", "", "done")


def _make_the_message_a_wake_up(slot: Any) -> None:
    slot.messages[5]["meta"] = dict(_WAKE)
    slot._dirty = True


def _drop_the_message(slot: Any) -> None:
    del slot.messages[5]


@pytest.mark.parametrize(
    ("change", "cut_end", "saved", "prompt"),
    [
        (lambda slot: slot.append("user", "thanks", "msg"), None, 8, 7),
        (_fill_the_window, None, 6, 4),
        (_make_the_message_a_wake_up, 3, 7, 5),
        (_drop_the_message, 3, 6, 3),
        (lambda slot: slot.messages.clear(), None, 0, None),
    ],
    ids=["a new row", "a full window", "an edited row", "a dropped row", "no row left"],
)
def test_each_change_of_the_rows_ends_what_was_kept(
    state: DashboardState,
    change: Callable[[Any], Any],
    cut_end: int | None,
    saved: int,
    prompt: int | None,
) -> None:
    slot = _chat_gone_on(state)
    assert _kept(slot) == (None, 7, slot.messages[5]["ts"])
    change(slot)
    asked = "" if prompt is None else slot.messages[prompt]["ts"]
    assert _kept(slot) == _walked(slot) == (cut_end, saved, asked)


def test_a_reorder_of_the_queue_moves_the_place_of_a_cut_turn(state: DashboardState) -> None:
    """It marks nothing on the slot and leaves the number of rows and the newest one."""
    slot = state.get_or_create_slot("chat-cut")
    slot.append("queued", "later", json.dumps({"queue_id": "q1"}))
    _cut_chat(state)
    slot.append("queued", "later", json.dumps({"queue_id": "q2"}))
    assert _kept(slot) == _walked(slot) and _kept(slot)[0] == 4
    before = slot._dirty_gen, len(slot.messages), slot.messages[-1]
    _reorder_queued_rows(slot.messages, ["q1", "q2"])
    assert before == (slot._dirty_gen, len(slot.messages), slot.messages[-1])
    assert _kept(slot) == _walked(slot) and _kept(slot)[0] == 3


#: The rows that say whether a cut turn waits, and the queued ones its place counts.
DECIDING: tuple[tuple[str, str, str, dict[str, Any] | None], ...] = (
    *(("error", "restarted", "msg", _CUT), ("user", "[Wake-up]", "msg", _WAKE)) * 3,
    ("inject", "go on", "msg", {"injectKind": "recovery", "cutTurn": "m1"}),
    ("tool", "Running: ls", "tool", {"tool_call_id": "t1"}),
    *(("queued", "later", "", None),) * 2,
)


def _add_deciding_row(slot: Any, rng: random.Random) -> None:
    _add_row(slot, rng, DECIDING)


@pytest.mark.parametrize("seed", range(4))
def test_what_is_kept_is_what_a_walk_finds(state: DashboardState, seed: int) -> None:
    rng = random.Random(seed)
    steps = (
        _add_row,
        *(_add_deciding_row,) * 5,
        _mark_newest,
        _rewind,
        _reorder_the_queue,
        _end_quietly,
    )
    found: Counter[bool] = Counter()
    for chat in range(60):
        slot = state.get_or_create_slot(f"chat-{chat}")
        for _ in range(40):
            rng.choice(steps)(slot, rng)
            want = _walked(slot)
            assert _kept(slot) == want
            assert _kept(slot) == want
            found[want[0] is None] += 1
    assert min(found[True], found[False]) > 300  # both answers are met

"""Random short orders of what moves a teammate's words, against a plain model of the rule.

The rule (``shared_crew.turn_sender``): a turn or run rests on everyone whose words
reached it, that list travels whole through every handoff, a refused text adds nobody,
and every call asks again whether all of them are still admitted. :class:`_Model` is
that rule over plain sets. Each step drives the code a handoff runs (a real steer into
a real slot, the Continue's and the follow-up's own readers, the continuation's
admission) and after every step the two must agree on whether the chat's turn and the
sub-agent run hold the owner's rights.

Fixed seeds, no sleeps. ``TEAMMATE_SEQUENCE_SEEDS`` runs more seeds locally.
"""

from __future__ import annotations

import os
import random
from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from teammate_caller import enable_teammates

from kiro_crew.dashboard import answering_mode, archived_prefix, chat_delivery, deny_override
from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY
from kiro_crew.shared_crew import participants, ssm_invites, turn_sender
from kiro_crew.subagent_manager.continuation import QueuedFollowUp
from kiro_crew.subagent_parts import admission_surface

OWNER = "owner"
_INVITES = {"A": "a11ce0000001", "B": "b0b000000002"}
KEY = {name: f"ssm:{invite}" for name, invite in _INVITES.items()}
PEOPLE = (OWNER, "A", "B")
#: Whose words a restart left unnamed (``turn_sender.UNNAMED``): never admitted.
UNKNOWN = "?"
#: Queued text a restart read back, resolved when it drains: rests on :data:`UNKNOWN`
#: where a teammate wrote in the chat, else on nobody but takes no chat mode
#: (:data:`OUTSIDE`).
RESTORED = "restored"
#: Text no chat mode answers for that rests on nobody: never admitted, never carried on.
OUTSIDE = "~"
#: The chat's session, which every run's record names.
CHAT = "dashboard:chat-1"
SEEDS = range(int(os.environ.get("TEAMMATE_SEQUENCE_SEEDS", "300")))
STEPS = 20


@pytest.fixture(autouse=True)
def _both_admitted(_floor_monkeypatch):
    enable_teammates(_floor_monkeypatch)
    _floor_monkeypatch.setattr(
        ssm_invites, "_cache", {invite: {"secret_sha256": "x"} for invite in _INVITES.values()}
    )


@pytest.fixture
def records(tmp_path, monkeypatch):
    """Run records (``state.json``) under *tmp_path*, which a restart keeps."""
    import json

    from kiro_crew import subagent_persistence_layout

    monkeypatch.setattr(subagent_persistence_layout, "_SUBAGENTS_DIR", tmp_path)

    def write(agent_id: str, **fields) -> None:
        folder = tmp_path / agent_id
        folder.mkdir(exist_ok=True)
        (folder / "state.json").write_text(json.dumps(fields), encoding="utf-8")

    return write


def _sender(person: str) -> tuple[str, ...]:
    return () if person == OWNER else (KEY[person],)


@dataclass
class _Model:
    """The rule over sets: who each piece of work rests on, and who is admitted.

    A restart keeps no memory: work that rested on a teammate then rests on words nobody
    can name (:data:`UNKNOWN`, never admitted), and a sub-agent conversation is known by
    the chat's participants list alone.
    """

    admitted: dict[str, bool] = field(default_factory=lambda: {"A": True, "B": True})
    turn: set[str] | None = None
    last: set[str] | None = None
    queue: list[set[str]] = field(default_factory=list)
    run: set[str] | None = None
    run_off: bool = False
    follow_ups: list[tuple[set[str], bool]] = field(default_factory=list)
    #: Everyone the runs of the current sub-agent conversation rested on.
    conversation: set[str] | None = None
    #: The teammates the chat's participants list holds: everyone who wrote in it or sent
    #: its runs anything, kept through a restart and never dropped.
    wrote: set[str] = field(default_factory=set)
    #: A restart left the conversation to be read from that list at its next continuation.
    conversation_unread: bool = False

    def holds(self, people: set[str]) -> bool:
        return all(self.admitted.get(p, False) for p in people)

    def turn_holds(self) -> bool:
        return self.turn is not None and self.holds(self.turn)

    def run_follows(self) -> bool:
        return self.run is not None and not self.run_off and self.holds(self.run)


async def _write_state(run, _what, **fields) -> bool:
    """The manager's off-loop ``state.json`` write, inline."""
    from kiro_crew.subagent_persistence import update_state

    return update_state(run.id, **fields)


class _World:
    """The real slot, runs, queue and run records the steps act on."""

    def __init__(self, records) -> None:
        from kiro_crew.dashboard.state import _ChatSlot

        self.slot = _ChatSlot("chat-1")
        self.client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
        self.slot._acp_client = self.client
        self.queue: list[dict] = []
        self.run: SimpleNamespace | None = None
        self.follow_ups: list[QueuedFollowUp] = []
        self.agents: dict[str, SimpleNamespace] = {}
        self.manager = SimpleNamespace(_agents=self.agents, _write_state_off_loop=_write_state)
        self.state = SimpleNamespace(
            subagents=self.manager,
            owner_id="",
            get_slot=lambda _k: self.slot,
            _slots={CHAT: self.slot},
        )
        self.records = records
        self.texts = 0
        self.runs = 0
        self.conversation = ""

    def text(self) -> str:
        self.texts += 1
        return f"words {self.texts}"

    def start(
        self, owner: bool, teammate: tuple[str, ...], entries: list[dict], *, outside=False
    ) -> None:
        """A turn opens as ``turn_entry`` opens it: its marks, then who it rests on."""
        slot = self.slot
        slot._turn_user_sent = True
        slot._turn_owner_sent = owner
        slot._turn_teammate_sent = (
            bool(teammate) and not owner and deny_override.is_teammate_session(slot)
        )
        turn_sender.start_turn(slot, teammate, entries)
        # A turn that takes no chat mode says so on its row (``outside_text.note_row``).
        meta = {OUTSIDE_TEXT_META_KEY: True} if outside else None
        row = slot.append("user", self.text(), "msg msg-u", broadcast=False, meta=meta)
        slot._turn_row = row
        turn_sender.note_row(slot, row, turn_sender.of_turn(slot))

    def clear_turn(self) -> None:
        slot = self.slot
        slot._turn_row = None
        slot._turn_owner_sent = slot._turn_teammate_sent = slot._turn_user_sent = False
        slot._turn_teammate_who = slot._turn_contributors = ()
        slot._turn_foreign_steered = False
        slot._pending_steers.clear()

    def end(self) -> None:
        """A turn ends as ``queue_cycle`` ends it."""
        turn_sender.row_noted_at_end(self.slot)
        self.clear_turn()

    def drain(self, entries: list[dict]) -> None:
        """The queue drain's reduction of a batch (``queue_drain``), then the turn."""
        owner = all(e.get("_directive_owner_origin") is True for e in entries)
        teammate = (
            turn_sender.merge(*(e.get("_directive_teammate_origin") for e in entries))
            if not owner
            and all(
                e.get("_directive_owner_origin") is True or e.get("_directive_teammate_origin")
                for e in entries
            )
            else ()
        )
        outside = any(e.get("restored") or e.get("outside") for e in entries)
        restored = any(e.get("restored") for e in entries)
        if restored and deny_override.teammate_wrote_in_slot(self.state, self.slot):
            # ``turn_entry``: text read back from disk, where a teammate may have written,
            # rests on words nobody can name.
            teammate = turn_sender.merge(teammate, turn_sender.UNNAMED)
        self.start(owner and not outside, teammate, entries, outside=outside)

    def new_run(self, follows: bool, senders: tuple[str, ...], conversation: str) -> None:
        """A run starts, and its session record names who it rests on."""
        self.runs += 1
        run_id = f"r{self.runs}"
        if not conversation:
            self.conversation = f"subagent:{run_id}"
            # The gate notes a conversation that starts in this process.
            self.manager.__dict__.setdefault("_conversations_born", {})[self.conversation] = True
        self.run = SimpleNamespace(
            id=run_id,
            conversation_key=conversation,
            app="",
            done=False,
            _deny_follows_chat_mode=follows,
            _spawn_senders=senders,
        )
        self.agents[run_id] = self.run
        self.follow_ups = []
        # ``create_agent_folder``: the record names the chat, and nothing about senders.
        self.records(run_id, conversation_key=conversation, parent_session=CHAT)
        self.run._folder_seeded = True

    def wrote(self, person: str) -> None:
        """*person* wrote a row in the chat, or sent its run text (``note_asking``)."""
        from kiro_crew.shared_crew.attribution import author_stamp
        from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY
        from kiro_crew.shared_crew.identity import ssm_principal
        from kiro_crew.shared_crew.owner import owner_principal

        who = owner_principal() if person == OWNER else ssm_principal(_INVITES[person])
        participants.note_author(self.slot, {MESSAGE_AUTHOR_META_KEY: author_stamp(who)})

    async def continue_conversation(self, follows: bool, asking: tuple[str, ...]) -> None:
        with deny_override.spawn_mode(None, follows, asking):
            senders = admission_surface._take_spawn_senders(
                self.manager, f"r{self.runs + 1}", False, self.conversation
            )
        if self.run is not None:
            self.run.done = True
        self.new_run(follows, senders, self.conversation)

    def restart(self) -> None:
        """Nothing in memory survives: rows, queue and records on disk do."""
        self.clear_turn()
        self.slot._row_senders.clear()
        # A queue read back from disk keeps no origin marks (``slot_queue_repository``).
        self.queue = [{"restored": True} for _ in self.queue]
        self.agents.clear()
        # The participants line the chat's save wrote, read back.
        saved = {"participants": participants.metadata_value(self.slot)}
        participants.restore_from_metadata(self.slot, saved)
        self.manager.__dict__.pop("_conversation_senders", None)
        self.manager.__dict__.pop("_conversations_born", None)
        self.run, self.follow_ups = None, []


def _entry(person: str) -> dict:
    return {
        "_directive_owner_origin": person == OWNER,
        "_directive_teammate_origin": _sender(person),
    }


async def _step(rng: random.Random, world: _World, model: _Model, log: list[str]) -> None:
    slot = world.slot
    # Only someone admitted can send anything: a removed teammate's request is refused.
    person = rng.choice([p for p in PEOPLE if p == OWNER or model.admitted[p]])
    teammate = rng.choice(("A", "B"))
    ops = ["revoke", "readmit", "restart"]
    if model.turn is None:
        ops += ["send"] + (["continue"] if model.last is not None else [])
    else:
        ops += ["send", "steer", "end", "retry"] + (["spawn"] if model.run is None else [])
        if model.conversation is not None:
            ops += ["continue-run"]
    if model.run is not None:
        # Twice as likely as the chat's steps: a run's orders need more of them.
        ops += 2 * (
            ["run-steer", "follow-up", "dismiss"] + (["dispatch"] if model.follow_ups else [])
        )
    op = rng.choice(ops)
    accepted = rng.random() < 0.5
    log.append(f"{op}({person if op not in ('revoke', 'readmit') else teammate}, {accepted})")
    me = {person} - {OWNER}

    if op in ("send", "steer", "continue", "run-steer", "follow-up"):
        world.wrote(person)
        model.wrote |= me
    if op == "send" and model.turn is None:
        world.start(person == OWNER, _sender(person), [])
        model.turn = set(me)
    elif op == "send":
        world.queue.append(_entry(person))
        model.queue.append(set(me))
    elif op == "steer":
        world.client.steer = AsyncMock(return_value=accepted)
        outcome = await chat_delivery.steer_into_running_turn(
            MagicMock(),
            slot,
            world.text(),
            user_origin=True,
            owner_origin=person == OWNER,
            teammate_origin=_sender(person),
        )
        if outcome == chat_delivery.STEER_UNAVAILABLE:
            # The route queues a steer the turn refused: it runs as its own turn.
            world.queue.append(_entry(person))
            model.queue.append(set(me))
        else:
            assert accepted, outcome
            model.turn |= me
    elif op == "end":
        world.end()
        model.last, model.turn = model.turn, None
        if world.queue:
            entries, world.queue = world.queue, []
            world.drain(entries)
            restored = {UNKNOWN} if model.wrote else {OUTSIDE}
            model.turn = set().union(*(restored if q == {RESTORED} else q for q in model.queue))
            model.queue = []
    elif op == "retry":
        # A recovery: the turn's own retry entry (``turn_ledgers``), drained next.
        entry = {
            "_directive_owner_origin": slot._turn_owner_sent is True,
            "_directive_teammate_origin": turn_sender.of_retry(slot, True),
            "outside": bool(model.turn & {UNKNOWN, OUTSIDE}),
        }
        world.end()
        world.drain([entry])
        model.last = None
    elif op == "continue":
        # ``continue_turn``: the entry names everyone the continued turn ran, read from the
        # rows down to its request (``archived_prefix.request_marks``).
        marks = archived_prefix.request_marks(reversed(slot.messages), "", slot)
        outside = marks.unnamed or marks.is_outside()
        origin = (
            turn_sender.UNNAMED
            if marks.unnamed
            else turn_sender.merge(_sender(person), marks.senders) if not outside else ()
        )
        entry = {
            "_directive_owner_origin": person == OWNER and not outside,
            "_directive_teammate_origin": origin,
            "outside": outside,
        }
        if outside and not marks.unnamed:
            entry[turn_sender.RESTS_ON_KEY] = turn_sender.merge(_sender(person), marks.senders)
        world.drain([entry])
        model.turn = model.last | me
    elif op == "spawn":
        follows = deny_override.turn_follows_chat_mode(slot)
        world.agents.clear()
        world.new_run(follows, turn_sender.of_turn(slot), "")
        model.run, model.run_off, model.follow_ups = set(model.turn), not follows, []
        model.conversation = model.turn - {OUTSIDE}
        model.conversation_unread = False
    elif op == "continue-run":
        # ``spawn_continue`` from the chat's running turn, after a restart too.
        follows = deny_override.turn_follows_chat_mode(slot)
        known = await deny_override.continuation_senders_known(
            world.state, world.conversation.partition(":")[2]
        )
        # ``spawn_continue``: a conversation resting on unnamed words follows no mode.
        await world.continue_conversation(
            follows and known,
            turn_sender.merge(turn_sender.of_turn(slot), () if known else turn_sender.UNNAMED),
        )
        if model.conversation_unread:
            model.conversation = {UNKNOWN} if model.wrote else set()
            model.conversation_unread = False
        model.conversation |= model.turn - {OUTSIDE}
        model.run = set(model.conversation)
        model.run_off = not model.turn_holds() or UNKNOWN in model.conversation
        model.follow_ups = []
    elif op == "run-steer":
        # ``run_control``: the run rests on the steerer once the text may reach it.
        token = turn_sender.run_steered(world.run, _sender(person))
        if not accepted:
            turn_sender.run_steer_refused(world.run, token)
        else:
            model.run |= me
            model.conversation |= me
    elif op == "follow-up":
        # ``run_control``: the message names its asker; the dispatch adds the run's.
        follows = answering_mode.run_follows(world.run)
        with deny_override.spawn_mode(None, follows, _sender(person)):
            world.follow_ups.append(QueuedFollowUp.asked_now(world.text()))
        model.follow_ups.append((model.run | me, model.run_follows()))
    elif op == "dispatch":
        # The run ended; its follow-ups start one continuation of its conversation.
        follows = all(m.follows_chat_mode for m in world.follow_ups)
        await world.continue_conversation(
            follows, turn_sender.of_follow_ups(world.run, world.follow_ups)
        )
        model.run = model.run.union(*(people for people, _ in model.follow_ups))
        model.conversation |= model.run - {OUTSIDE}
        model.run_off = not all(f for _, f in model.follow_ups)
        model.follow_ups = []
    elif op == "dismiss":
        # ``terminal_surface``: the record leaves memory; its senders stay by conversation.
        turn_sender.keep_conversation(
            world.manager.__dict__.setdefault("_conversation_senders", {}), world.run
        )
        world.agents.pop(world.run.id)
        world.run, world.follow_ups = None, []
        model.run, model.follow_ups = None, []
    elif op == "restart":
        world.restart()
        if model.turn is not None:
            model.last, model.turn = model.turn, None
        # Rows that rested on a teammate name nobody now, nor does queued text.
        if model.last and model.last - {OUTSIDE}:
            model.last = model.last | {UNKNOWN}
        model.queue = [{RESTORED} for _ in model.queue]
        model.run, model.follow_ups = None, []
        # A conversation is known by its chat's participants list alone now, as it reads
        # at the next continuation.
        model.conversation_unread = model.conversation is not None
    elif op == "revoke":
        ssm_invites._cache.pop(_INVITES[teammate], None)  # type: ignore[union-attr]
        # A revoke inside Crew also ends the chat mode of every run they started for good
        # (``routes_invites.drop_revoked_grants``).
        deny_override.stop_revoked_runs_following(world.state)
        model.admitted[teammate] = False
        if model.run is not None and not model.holds(model.run):
            model.run_off = True
    elif op == "readmit":
        ssm_invites._cache[_INVITES[teammate]] = {"secret_sha256": "x"}  # type: ignore[index]
        model.admitted[teammate] = True


def _check(world: _World, model: _Model, log: list[str]) -> None:
    where = " -> ".join(log)
    if model.turn is not None:
        assert (
            deny_override.turn_is_owners(world.slot) is model.turn_holds()
        ), f"turn resting on {sorted(model.turn)}: {where}"
    if model.run is not None:
        assert (
            answering_mode.run_follows(world.run) is model.run_follows()
        ), f"run resting on {sorted(model.run)}: {where}"


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", SEEDS)
async def test_every_order_rests_on_whose_words_reached_it(seed: int, records) -> None:
    rng = random.Random(seed)
    world, model, log = _World(records), _Model(), []
    for _ in range(STEPS):
        await _step(rng, world, model, log)
        _check(world, model, log)


class _Script:
    """A random source that plays back one fixed order: ``(person, teammate, op, accepted)``."""

    def __init__(self, step: tuple[str, str, str, bool]) -> None:
        self._picks = list(step[:3])
        self._accepted = step[3]

    def choice(self, options):
        want = self._picks.pop(0)
        assert want in options, (want, options)
        return want

    def random(self) -> float:
        return 0.0 if self._accepted else 1.0


#: The orders that found each finding of the 12-25 review, replayed as they ran.
_FOUND = {
    # A Continue the owner presses of a turn a teammate's words reached, after the
    # teammate's removal, runs their words again: no rights.
    "continue-after-revoke": [
        ("A", "A", "send", True),
        ("owner", "A", "end", True),
        ("owner", "A", "revoke", True),
        ("owner", "A", "continue", True),
    ],
    # A follow-up queued before a teammate steered the run rests on that teammate too.
    "follow-up-after-steer": [
        ("owner", "A", "send", True),
        ("owner", "A", "spawn", True),
        ("owner", "A", "follow-up", True),
        ("A", "A", "run-steer", True),
        ("owner", "A", "dispatch", True),
        ("owner", "A", "revoke", True),
    ],
    # A steer the run refused adds nobody: the teammate's removal changes nothing.
    "refused-run-steer": [
        ("owner", "A", "send", True),
        ("owner", "A", "spawn", True),
        ("A", "A", "run-steer", False),
        ("owner", "A", "revoke", True),
    ],
    # The same for a steer the chat's turn refused.
    "refused-chat-steer": [
        ("owner", "A", "send", True),
        ("A", "A", "steer", False),
        ("owner", "A", "revoke", True),
    ],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(_FOUND))
async def test_each_found_order_rests_on_whose_words_reached_it(name: str, records) -> None:
    world, model, log = _World(records), _Model(), []
    for step in _FOUND[name]:
        await _step(_Script(step), world, model, log)  # type: ignore[arg-type]
        _check(world, model, log)


def _chat_turn():
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-1")
    slot._turn_user_sent = slot._turn_owner_sent = True
    turn_sender.start_turn(slot, (), [])
    return slot


def test_a_refused_steer_takes_back_only_its_own_sender_while_another_is_pending() -> None:
    slot = _chat_turn()
    first = turn_sender.steer_reached(slot, _sender("A"), keeps_rights=True)
    turn_sender.steer_reached(slot, _sender("A"), keeps_rights=True)
    turn_sender.steer_refused(slot, first)
    assert slot._turn_contributors == _sender("A"), "the second steer of A still stands"
    other = _chat_turn()
    refused = turn_sender.steer_reached(other, _sender("A"), keeps_rights=True)
    turn_sender.steer_reached(other, _sender("B"), keeps_rights=True)
    turn_sender.steer_refused(other, refused)
    assert other._turn_contributors == _sender("B")
    assert other._turn_teammate_who == _sender("B")
    assert other._turn_owner_sent is False, "B's steer still narrows the turn"


def test_a_refused_steer_alone_leaves_the_owners_turn_as_it_was() -> None:
    slot = _chat_turn()
    token = turn_sender.steer_reached(slot, _sender("A"), keeps_rights=True)
    turn_sender.steer_refused(slot, token)
    assert (slot._turn_owner_sent, slot._turn_teammate_sent) == (True, False)
    assert slot._turn_contributors == slot._turn_teammate_who == ()


def _run(follows: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        id="r0",
        conversation_key="",
        app="",
        done=False,
        _deny_follows_chat_mode=follows,
        _spawn_senders=(),
    )


def test_overlapping_run_steers_take_back_only_the_refused_one() -> None:
    run = _run()
    first = turn_sender.run_steered(run, _sender("A"))
    turn_sender.run_steered(run, _sender("A"))
    turn_sender.run_steer_refused(run, first)
    assert run._spawn_senders == _sender("A")
    run = _run()
    refused = turn_sender.run_steered(run, _sender("A"))
    turn_sender.run_steered(run, _sender("B"))
    turn_sender.run_steer_refused(run, refused)
    assert run._spawn_senders == _sender("B")


def test_a_refused_steer_that_would_end_the_runs_mode_leaves_it_on() -> None:
    run = _run()
    token = turn_sender.run_steered(run, (), stops_following=True)
    assert answering_mode.run_follows(run) is False, "ended while the text may reach it"
    turn_sender.run_steer_refused(run, token)
    assert answering_mode.run_follows(run) is True
    # A revoke's end stays, whatever a refused steer pending then says.
    token = turn_sender.run_steered(run, (), stops_following=True)
    state = SimpleNamespace(subagents=SimpleNamespace(_agents={"r0": run}))
    deny_override.stop_following_chat_mode(state, "r0")
    turn_sender.run_steer_refused(run, token)
    assert answering_mode.run_follows(run) is False


def test_a_follow_up_queued_while_a_steer_waits_keeps_nobody_the_refusal_took_back() -> None:
    run = _run()
    token = turn_sender.run_steered(run, _sender("A"))
    with deny_override.spawn_mode(None, True, ()):
        queued = QueuedFollowUp.asked_now("and then")
    turn_sender.run_steer_refused(run, token)
    assert turn_sender.of_follow_ups(run, [queued]) == ()


def test_a_run_that_does_not_follow_still_names_whose_words_it_ran() -> None:
    """A continuation the owner asks for of such a run rests on them too."""
    with deny_override.spawn_mode(None, False, _sender("A")):
        assert deny_override.SPAWN_SENDERS.get() == _sender("A")
    first = SimpleNamespace(id="r0", conversation_key="", _spawn_senders=_sender("A"))
    with deny_override.spawn_mode(None, True, ()):
        senders = admission_surface._take_spawn_senders(
            SimpleNamespace(_agents={"r0": first}), "r1", False, "subagent:r0"
        )
    assert senders == _sender("A")


def test_a_dismissed_runs_senders_reach_a_continuation_of_its_conversation() -> None:
    kept: dict = {}
    turn_sender.keep_conversation(
        kept, SimpleNamespace(id="r0", conversation_key="", _spawn_senders=_sender("A"))
    )
    manager = SimpleNamespace(_agents={}, _conversation_senders=kept)
    with deny_override.spawn_mode(None, True, ()):
        senders = admission_surface._take_spawn_senders(manager, "r1", False, "subagent:r0")
    assert senders == _sender("A")


@pytest.mark.parametrize(
    ("detail", "undone"),
    [
        ("session_starting: retry", True),
        ("steer_unsupported: use follow_up", True),
        ("steer rejected by provider", False),
        ("steer failed: broken pipe", False),
    ],
)
def test_only_a_steer_the_run_never_saw_is_taken_back(detail: str, undone: bool) -> None:
    run = _run()
    token = turn_sender.run_steered(run, _sender("A"))
    if detail.startswith(turn_sender.RUN_STEER_NOT_DELIVERED):
        turn_sender.run_steer_refused(run, token)
    assert run._spawn_senders == (() if undone else _sender("A"))


@pytest.mark.asyncio
@pytest.mark.parametrize("unresolved", [False, True])
async def test_a_steer_the_client_still_holds_unresolved_keeps_its_sender(
    unresolved: bool, records
) -> None:
    """A False with the text still held (a late ``injected`` may run it) is no refusal."""
    world = _World(records)
    world.start(True, (), [])
    world.client.steer = AsyncMock(return_value=False)
    world.client.held_steers_possibly_delivered = frozenset({"go on"} if unresolved else ())
    await chat_delivery.steer_into_running_turn(
        MagicMock(),
        world.slot,
        "go on",
        user_origin=True,
        owner_origin=False,
        teammate_origin=_sender("A"),
    )
    assert world.slot._turn_contributors == (_sender("A") if unresolved else ())


@pytest.mark.parametrize("first_refused", [0, 1])
def test_two_refused_steers_leave_nobody_in_either_order(first_refused: int) -> None:
    slot = _chat_turn()
    chat = [turn_sender.steer_reached(slot, _sender("A"), keeps_rights=True) for _ in range(2)]
    turn_sender.steer_refused(slot, chat[first_refused])
    turn_sender.steer_refused(slot, chat[1 - first_refused])
    assert slot._turn_contributors == () and slot._turn_owner_sent is True
    run = _run()
    runs = [turn_sender.run_steered(run, _sender("A")) for _ in range(2)]
    turn_sender.run_steer_refused(run, runs[first_refused])
    turn_sender.run_steer_refused(run, runs[1 - first_refused])
    assert run._spawn_senders == ()


def test_a_refused_steer_after_a_workflows_end_leaves_the_owners_turn_its_rights() -> None:
    slot = _chat_turn()
    token = turn_sender.steer_reached(slot, _sender("B"), keeps_rights=True)
    turn_sender.reached(slot, _sender("A"))
    turn_sender.steer_refused(slot, token)
    assert slot._turn_owner_sent is True
    assert slot._turn_contributors == _sender("A"), "the workflow's end still counts"
    assert deny_override.turn_is_owners(slot) is True


def test_a_queued_child_that_does_not_follow_keeps_its_senders() -> None:
    manager = SimpleNamespace(_agents={})
    with deny_override.spawn_mode(None, False, _sender("A")):
        admission_surface.carry_spawn_follows(manager, "q1", None, follows=False)
    assert admission_surface._take_spawn_follows(manager, "q1", True) is False
    assert admission_surface._take_spawn_senders(manager, "q1", True, "", "") == _sender("A")


@pytest.mark.parametrize("teammate", [True, False], ids=["a-teammate-wrote", "owner-only"])
def test_a_queue_row_drained_after_a_restart_by_its_chat(teammate, records) -> None:
    """Nothing kept in memory: a row of a chat a teammate wrote in rests on words nobody
    can name, an owner-only chat's on nobody, as before (``_take_spawn_senders``)."""
    world = _World(records)
    world.wrote(OWNER)
    if teammate:
        world.wrote("A")
    world.manager.spawn_dashboard_state = world.state
    senders = admission_surface._take_spawn_senders(world.manager, "q1", True, "", CHAT)
    assert senders == (turn_sender.UNNAMED if teammate else ())


@pytest.mark.asyncio
async def test_a_teammates_chat_stays_unknown_after_one_continuation(records) -> None:
    """Its first continuation after a restart reads the chat's list; the next one does not
    take a held run for proof (``continuation_senders_known``)."""
    world = _World(records)
    world.wrote("A")
    records("r0", conversation_key="", parent_session=CHAT)
    state = world.state
    assert await deny_override.continuation_senders_known(state, "r0") is False
    state.subagents._agents["r1"] = SimpleNamespace(id="r1", conversation_key="subagent:r0")
    assert await deny_override.continuation_senders_known(state, "r0") is False

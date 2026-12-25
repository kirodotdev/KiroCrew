"""Pinned memory a starter chat pins onto a worker chat it started.

Pinned (rfc-pinned-memory, section 11): only the chat that created the worker may
pin onto it, named by the slot key ``session_create`` returns, and only when both use
one store; a worker not held in memory is reached through its creation record; a
refusal says nothing about the target; the worker cannot unpin its starter's pins and
the starter sees only its own there; ``remember_and_pin`` with ``chat`` writes
nothing; the worker's block tags a starter's pins and fits them first, and the
starter hears when they do not all fit; a replaced lesson keeps the starter's mark;
and the stored list is unchanged for a chat's own pins.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from aiohttp.test_utils import make_mocked_request
from test_pinned_memory import _KEY, _fact, _patch_route, _pin_now, world  # noqa: F401

from kiro_crew import pinned_memory as pm

_STARTER = "dashboard:starter"
_OTHER = "dashboard:other"
#: The worker's slot key: what ``session_create`` returns as ``target``.
_WORKER = "tab-1"


def _slot(key: str, created_by: str = "", creator_sid: str = "") -> SimpleNamespace:
    """A live slot on session ``sid-<key>``; one this process minted for *created_by*
    carries the creator's session id at mint, ``sid-<created_by>`` unless given."""
    return SimpleNamespace(
        key=key,
        _created_by=created_by,
        linked_session_key="",
        _acp_client=SimpleNamespace(session_id=f"sid-{key}"),
        _lineage_minted=bool(created_by),
        _created_by_sid=creator_sid or (f"sid-{created_by}" if created_by else ""),
    )


def _state(world, *, created_by: str = "starter", loaded: bool = True):  # noqa: F811
    """Live slots for the starter, a stranger and (when *loaded*) the worker."""
    for key in (_STARTER, _OTHER):
        world.log.touch(key)
    slots = {"starter": _slot("starter"), "other": _slot("other")}
    if loaded:
        slots[_WORKER] = _slot(_WORKER, created_by)
    return SimpleNamespace(conversation_log=world.log, _slots=slots, get_slot=slots.get)


def _call(world, monkeypatch, caller, body, state):  # noqa: F811
    route = _patch_route(world, monkeypatch)

    async def _body(request):
        return body, None

    monkeypatch.setattr(route, "read_bounded_json", _body)
    request = make_mocked_request(
        "POST", "/api/pinned-memory", headers={"X-Session-Key": caller}, app={"state": state}
    )
    request["internal_auth"] = True
    return json.loads(asyncio.run(route.api_pinned_memory(request)).text)


def _body_of(body):
    async def _body(request):
        return body, None

    return _body


def _pin(key: str = "user.target", **extra):
    return {"op": "pin", "kind": "fact", "id": key, "chat": _WORKER, **extra}


def _own(op: str, key: str = "user.target"):
    return {"op": op, "kind": "fact", "id": key}


def _unpin_on_a_person_s_turn(world, monkeypatch, state, key, slot):  # noqa: F811
    """*key*'s own unpin, on a turn a person opened in *slot*."""
    from kiro_crew.memory_origin_gate import HUMAN_TURN_META_KEY

    person = {"role": "user", "content": "drop that rule", "meta": {HUMAN_TURN_META_KEY: True}}
    slot._turn_row, slot.messages = person, [person]
    route = _patch_route(world, monkeypatch)
    monkeypatch.setattr(route, "_slot", lambda state, sk: slot)
    monkeypatch.setattr(route, "read_bounded_json", _body_of(_own("unpin")))
    request = make_mocked_request(
        "POST", "/api/pinned-memory", headers={"X-Session-Key": key}, app={"state": state}
    )
    request["internal_auth"] = True
    return json.loads(asyncio.run(route.api_pinned_memory(request)).text)


class TestWho:
    def test_the_starter_pins_onto_its_worker(self, world, monkeypatch):  # noqa: F811
        state = _state(world)
        _fact(world.store(""))
        out = _call(world, monkeypatch, _STARTER, _pin(), state)
        assert out["ok"] and out["outcome"] == "pinned" and out["fits"] is True
        (pin,) = pm.load(_KEY).pins
        assert pin.by == "starter"
        assert pm.load(_STARTER).pins == ()
        block = pm.compaction_block(_KEY)
        assert "- [fact user.target, from your starter] user.target: staging-2" in block
        assert "Memories pinned for this chat" in block

    def test_a_chat_that_did_not_start_the_worker_is_refused_alike(
        self, world, monkeypatch  # noqa: F811
    ):
        _fact(world.store(""))
        refused = {"ok": False, "reason": "not_your_worker"}
        for caller, created_by in ((_OTHER, "starter"), (_STARTER, "unverified:creator")):
            state = _state(world, created_by=created_by)
            assert _call(world, monkeypatch, caller, _pin(), state) == refused
        gone = {**_pin(), "chat": "chat-gone"}
        assert _call(world, monkeypatch, _STARTER, gone, _state(world)) == refused
        assert _call(world, monkeypatch, _KEY, _pin(), _state(world)) == refused
        assert pm.load(_KEY).pins == ()

    def test_each_reach_into_another_chat_is_audited(self, world, monkeypatch):  # noqa: F811
        from kiro_crew.dashboard import session_control

        seen = []
        monkeypatch.setattr(session_control, "_audit", lambda **kw: seen.append(kw))
        _fact(world.store(""))
        _call(world, monkeypatch, _OTHER, _pin(), _state(world))
        _call(world, monkeypatch, _STARTER, _pin(), _state(world))
        _call(world, monkeypatch, _STARTER, {**_pin(), "chat": 7}, _state(world))
        assert [(a["caller_session_key"], a["outcome"]) for a in seen] == [
            (_OTHER, "denied"),
            (_STARTER, "allowed"),
        ]
        assert {a["operation"] for a in seen} == {"pinned_memory_pin"}
        assert {a["slot_key"] for a in seen} == {_WORKER}

    def test_a_worker_not_held_in_memory_is_reached_by_its_creation_record(
        self, world, monkeypatch  # noqa: F811
    ):
        _fact(world.store(""))
        parents = {_WORKER: "starter"}
        #: The log each worker's ``session/spawned`` was written on.
        spawned = {_WORKER: "sid-starter"}
        monkeypatch.setattr(
            "kiro_crew.dashboard.session_control._creation_parent",
            lambda key: parents.get(key, ""),
        )
        monkeypatch.setattr(
            "kiro_crew.crew_log.session_tree_projection.spawned_by_lineage",
            lambda child, creator, sids: parents.get(child) == creator
            and spawned.get(child) in sids,
        )
        state = _state(world, loaded=False)
        assert _call(world, monkeypatch, _STARTER, _pin(), state)["outcome"] == "pinned"
        assert pm.load(_KEY).pins[0].by == "starter"
        unpin = {**_own("unpin"), "chat": _WORKER}
        # A chat that now holds the starter's key, on a log the worker was not made from.
        spawned[_WORKER] = "sid-gone"
        assert _call(world, monkeypatch, _STARTER, unpin, state)["reason"] == "not_your_worker"
        spawned[_WORKER] = "sid-starter"
        parents[_WORKER] = "other"
        assert _call(world, monkeypatch, _STARTER, unpin, state)["reason"] == "not_your_worker"

    def test_a_chat_that_took_a_deleted_starters_key_is_refused(
        self, world, monkeypatch  # noqa: F811
    ):
        """The worker was made from another session than the one the key runs now."""
        _fact(world.store(""))
        state = _state(world)
        state._slots[_WORKER] = _slot(_WORKER, "starter", creator_sid="sid-gone")
        refused = {"ok": False, "reason": "not_your_worker"}
        assert _call(world, monkeypatch, _STARTER, _pin(), state) == refused
        listing = {"op": "list", "chat": _WORKER}
        assert _call(world, monkeypatch, _STARTER, listing, state) == refused
        assert pm.load(_KEY).pins == ()

    def test_a_worker_on_another_store_is_refused(self, world, monkeypatch):  # noqa: F811
        _fact(world.store(""))
        _fact(world.store("member-bot"))
        world.chat_stores[_KEY] = "member-bot"
        out = _call(world, monkeypatch, _STARTER, _pin(), _state(world))
        assert out == {"ok": False, "reason": "not_your_worker"}

    def test_remember_and_pin_with_chat_writes_nothing(self, monkeypatch):
        from kiro_crew import mcp_core
        from kiro_crew.mcp_tools import learn

        posts: list[str] = []
        monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda msg: (_STARTER, ""))
        monkeypatch.setattr(mcp_core, "_vet_memory_writes_governance", lambda *a: "")
        monkeypatch.setattr(mcp_core, "_post", lambda path, *a, **kw: posts.append(path) or {})
        for content in ("Ask first.", "x" * 4000):
            args = {"op": "remember_and_pin", "kind": "directive", "content": content}
            out = learn.pinned_memory("pinned_memory", {**args, "chat": _WORKER})
            assert out.startswith("Error: remember_and_pin does not take chat")
        assert posts == []


class TestUnpinAndList:
    def test_a_person_s_turn_unpins_a_starters_pin(self, world, monkeypatch):  # noqa: F811
        """The starter may be gone; the person asks the worker, and that turn may unpin."""
        from kiro_crew.memory_origin_gate import HUMAN_TURN_META_KEY

        state = _state(world)
        _fact(world.store(""))
        _call(world, monkeypatch, _STARTER, _pin(), state)
        worker = state._slots[_WORKER]

        def _worker_unpin():
            route = _patch_route(world, monkeypatch)
            # The worker's own call runs in its own slot, whose turn is read.
            monkeypatch.setattr(route, "_slot", lambda state, sk: worker)
            monkeypatch.setattr(route, "read_bounded_json", _body_of(_own("unpin")))
            request = make_mocked_request(
                "POST", "/api/pinned-memory", headers={"X-Session-Key": _KEY}, app={"state": state}
            )
            request["internal_auth"] = True
            return json.loads(asyncio.run(route.api_pinned_memory(request)).text)

        nudge = {"role": "nudge", "content": "cycle", "meta": {}}
        worker._turn_row, worker.messages = nudge, [nudge]
        assert _worker_unpin()["reason"] == "pinned_by_starter"
        person = {"role": "user", "content": "drop that rule", "meta": {HUMAN_TURN_META_KEY: True}}
        worker._turn_row, worker.messages = person, [person]
        out = _worker_unpin()
        assert out["outcome"] == "unpinned" and pm.load(_KEY).pins == ()

    def test_after_the_starters_chat_closed_a_person_s_turn_still_unpins(
        self, world, monkeypatch  # noqa: F811
    ):
        state = _state(world)
        _fact(world.store(""))
        _call(world, monkeypatch, _STARTER, _pin(), state)
        del state._slots["starter"]
        gone = _call(world, monkeypatch, _STARTER, {**_own("unpin"), "chat": _WORKER}, state)
        assert gone["reason"] == "not_your_worker"
        out = _unpin_on_a_person_s_turn(world, monkeypatch, state, _KEY, state._slots[_WORKER])
        assert out["outcome"] == "unpinned" and pm.load(_KEY).pins == ()

    def test_a_fork_of_the_worker_unpins_the_starters_pin_on_a_person_s_turn(
        self, world, monkeypatch  # noqa: F811
    ):
        from kiro_crew.dashboard.chat_fork_pins import carry_pins

        state = _state(world)
        _fact(world.store(""))
        _call(world, monkeypatch, _STARTER, _pin(), state)
        fork_key = "dashboard:fork"
        world.log.touch(fork_key)
        assert carry_pins(world.log, _KEY, fork_key)
        assert [p.by for p in pm.load(fork_key).pins] == ["starter"]
        fork = state._slots["fork"] = _slot("fork")
        out = _unpin_on_a_person_s_turn(world, monkeypatch, state, fork_key, fork)
        assert out["outcome"] == "unpinned" and pm.load(fork_key).pins == ()

    def test_the_worker_cannot_unpin_its_starters_pin(self, world, monkeypatch):  # noqa: F811
        state = _state(world)
        _fact(world.store(""))
        _call(world, monkeypatch, _STARTER, _pin(), state)
        assert _call(world, monkeypatch, _KEY, _own("unpin"), state)["reason"] == (
            "pinned_by_starter"
        )
        out = _call(world, monkeypatch, _STARTER, {**_own("unpin"), "chat": _WORKER}, state)
        assert out["outcome"] == "unpinned" and pm.load(_KEY).pins == ()

    def test_the_starter_sees_and_unpins_only_its_own_pins(self, world, monkeypatch):  # noqa: F811
        state = _state(world)
        store = world.store("")
        _fact(store, "user.a")
        _fact(store, "user.b")
        _call(world, monkeypatch, _KEY, _own("pin", "user.a"), state)
        _call(world, monkeypatch, _STARTER, _pin("user.b"), state)
        listing = _call(world, monkeypatch, _STARTER, {"op": "list", "chat": _WORKER}, state)
        assert [row["id"] for row in listing["pins"]] == ["user.b"]
        theirs = {**_own("unpin", "user.a"), "chat": _WORKER}
        assert _call(world, monkeypatch, _STARTER, theirs, state)["reason"] == "not_pinned"
        assert len(pm.load(_KEY).pins) == 2

    def test_the_starter_lists_its_replaced_lesson_as_the_one_sent(
        self, world, monkeypatch  # noqa: F811
    ):
        state = _state(world)
        store = world.store("")
        old = store.write_lesson("Always ask before pushing", "knowledge", None, "user_explicit")
        new = store.write_lesson("Never push without review", "knowledge", None, "user_explicit")
        pin = {"op": "pin", "kind": "directive", "id": old.key, "chat": _WORKER}
        assert _call(world, monkeypatch, _STARTER, pin, state)["outcome"] == "pinned"
        assert store.delete_semantic(old.key, "user_explicit", superseded_by=new.key)
        listing = _call(world, monkeypatch, _STARTER, {"op": "list", "chat": _WORKER}, state)
        (row,) = listing["pins"]
        assert (row["id"], row["live"]) == (old.key, True)
        assert "Never push without review" in row["text"]

    def test_the_starter_lists_its_lesson_replaced_by_one_the_worker_pins(
        self, world, monkeypatch  # noqa: F811
    ):
        """The send drops the starter's pin and hands its mark to the worker's pin of
        the lesson that replaced it, so the starter is shown that lesson."""
        state = _state(world)
        store = world.store("")
        old = store.write_lesson("Always ask before pushing", "knowledge", None, "user_explicit")
        new = store.write_lesson("Never push without review", "knowledge", None, "user_explicit")
        pin = {"op": "pin", "kind": "directive", "id": old.key, "chat": _WORKER}
        assert _call(world, monkeypatch, _STARTER, pin, state)["outcome"] == "pinned"
        own = {"op": "pin", "kind": "directive", "id": new.key}
        assert _call(world, monkeypatch, _KEY, own, state)["outcome"] == "pinned"
        assert store.delete_semantic(old.key, "user_explicit", superseded_by=new.key)
        listing = _call(world, monkeypatch, _STARTER, {"op": "list", "chat": _WORKER}, state)
        (row,) = listing["pins"]
        assert (row["id"], row["live"]) == (old.key, True)
        assert "Never push without review" in row["text"]
        pm.compaction_block(_KEY)
        (kept,) = pm.load(_KEY).pins
        assert (kept.id, kept.by) == (new.key, "starter")

    def test_a_starter_listing_refuses_if_its_chat_turns_temporary_meanwhile(
        self, world, monkeypatch  # noqa: F811
    ):
        """The starter's binding is checked again after the next send was read."""
        state = _state(world)
        _fact(world.store(""))
        assert _call(world, monkeypatch, _STARTER, _pin(), state)["outcome"] == "pinned"
        preview = pm.preview

        def _preview(pins, vectors):
            world.modes[_STARTER] = "temporary"
            return preview(pins, vectors)

        monkeypatch.setattr(pm, "preview", _preview)
        listing = {"op": "list", "chat": _WORKER}
        refused = {"ok": False, "reason": "not_your_worker"}
        assert _call(world, monkeypatch, _STARTER, listing, state) == refused

    def test_the_starter_takes_over_a_pin_the_worker_made(self, world, monkeypatch):  # noqa: F811
        state = _state(world)
        _fact(world.store(""))
        _call(world, monkeypatch, _KEY, _own("pin"), state)
        assert _call(world, monkeypatch, _STARTER, _pin(), state)["outcome"] == "pinned"
        (pin,) = pm.load(_KEY).pins
        assert pin.by == "starter"
        assert _call(world, monkeypatch, _STARTER, _pin(), state)["reason"] == "already_pinned"

    def test_a_takeover_of_a_memory_saved_again_pins_its_new_life(
        self, world, monkeypatch  # noqa: F811
    ):
        state = _state(world)
        store = world.store("")
        _fact(store)
        _call(world, monkeypatch, _KEY, _own("pin"), state)
        store.delete_semantic("user.target", "user_explicit")
        _fact(store, value="staging-9")
        assert _call(world, monkeypatch, _STARTER, _pin(), state)["outcome"] == "pinned"
        assert "staging-9" in pm.compaction_block(_KEY)
        assert [p.by for p in pm.load(_KEY).pins] == ["starter"]


class TestSend:
    def _mark(self, world, kind: str, record_id: str, at: float, by: str = "starter"):  # noqa: F811
        store = world.store("")
        before = pm.load(_KEY)
        record = pm.read_record(store, kind, record_id)
        pin = pm.Pin(kind, record_id, record.incarnation, at, by=by)
        assert pm.save(_KEY, before, pm.Pins("", (*before.pins, pin)))

    def test_a_replaced_lesson_keeps_the_starters_mark(self, world):  # noqa: F811
        store = world.store("")
        old = store.write_lesson("Always ask before pushing", "knowledge", None, "user_explicit")
        new = store.write_lesson("Never push without review", "knowledge", None, "user_explicit")
        self._mark(world, "directive", old.key, 1.0)
        store.delete_semantic(old.key, "user_explicit", superseded_by=new.key)
        assert "from your starter" in pm.compaction_block(_KEY)
        (moved,) = pm.load(_KEY).pins
        assert moved.id == new.key and moved.by == "starter"

    def test_a_replaced_lesson_hands_its_mark_to_a_successor_already_pinned(
        self, world  # noqa: F811
    ):
        store = world.store("")
        old = store.write_lesson("Always ask before pushing", "knowledge", None, "user_explicit")
        new = store.write_lesson("Never push without review", "knowledge", None, "user_explicit")
        self._mark(world, "directive", new.key, 1.0, by="")
        self._mark(world, "directive", old.key, 2.0)
        store.delete_semantic(old.key, "user_explicit", superseded_by=new.key)
        assert f"[directive {new.key}, from your starter]" in pm.compaction_block(_KEY)
        (kept,) = pm.load(_KEY).pins
        assert kept.id == new.key and kept.by == "starter"

    def test_starter_pins_fit_first_and_the_starter_hears_when_they_do_not(
        self, world, monkeypatch  # noqa: F811
    ):
        state = _state(world)
        store = world.store("")
        for key, ch in (("user.own", "o"), ("user.s1", "a"), ("user.s2", "b")):
            _fact(store, key, ch * 40)
        _pin_now(world, "fact", "user.own")
        monkeypatch.setattr(pm, "HARD_CHARS", 60)
        assert _call(world, monkeypatch, _STARTER, _pin("user.s1"), state)["fits"] is True
        block = pm.compaction_block(_KEY)
        assert "user.s1, from your starter" in block
        assert "[fact user.own]" in block.split("Pinned but not sent")[1]
        assert _call(world, monkeypatch, _STARTER, _pin("user.s2"), state)["fits"] is False
        # The worker's reminder names only what the worker itself can unpin.
        from kiro_crew import pinned_memory_upkeep

        reminder = pinned_memory_upkeep.take(_KEY)
        assert "fact user.own" in reminder
        assert "user.s1" not in reminder and "user.s2" not in reminder
        block = pm.compaction_block(_KEY)
        tail = block.split("Pinned but not sent")[1]
        assert "user.s1" not in tail and "user.s2" not in tail
        # The send measures the same left-out list, so it arms nothing new.
        assert pinned_memory_upkeep.take(_KEY) == ""

    def test_a_fork_of_the_worker_keeps_the_starters_mark(self, world):  # noqa: F811
        from kiro_crew.dashboard.chat_fork_pins import carry_pins

        _fact(world.store(""))
        self._mark(world, "fact", "user.target", 1.0)
        world.log.touch("dashboard:fork")
        assert carry_pins(world.log, _KEY, "dashboard:fork")
        assert pm.load("dashboard:fork").pins == pm.load(_KEY).pins

    def test_a_chats_own_pin_is_stored_as_before(self):
        pin = pm.Pin("fact", "user.target", "abc", 1.0)
        assert "by" not in pin.to_json()
        assert pm.pins_from_json({"store": "", "pins": [pin.to_json()]}).pins == (pin,)
        marked = pm.Pin("fact", "user.target", "abc", 1.0, by="starter")
        assert pm.pins_from_json({"store": "", "pins": [marked.to_json()]}).pins == (marked,)

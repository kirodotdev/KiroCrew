"""With the Runtime Fabric on, one chat's running jobs are read from that chat's records.

``BackgroundTaskStore.running_for_key`` answers as main's walk over every record does, in
every state a record can be in, and an answer costs the same however many chats there are.
"""

from __future__ import annotations

import random
from unittest import mock

import pytest

from kiro_crew import session_ledger_layout
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.session_ledger_layout import ledger_key

CHATS = ("chat-1", "chat-2", "slack:17.5", "cron:nightly")
#: Every way a caller may spell those chats, and keys that name no chat.
ASKED = (
    *CHATS,
    *(f"dashboard:{chat}" for chat in CHATS),
    *(f"dashboard_{chat}" for chat in CHATS),
    "dashboard:dashboard_chat-1",
    "chat-10",
    "dashboard:",
    "",
)
SESSIONS = tuple(f"sid-{n}" for n in range(7))
ENGINES = ("e1", "e2")


def _hear(_session_id: str, _task: bt.BackgroundTask) -> None:
    return None


def _walk(store: bt.BackgroundTaskStore, key: str) -> int:
    """Main's answer on the same records: the same method, the switch read as off."""
    with mock.patch.object(bt, "runtime_fabric_on", lambda: False):
        return store.running_for_key(key)


def _bound(store: bt.BackgroundTaskStore) -> dict[str, list[int]]:
    """The records by chat, worked out from the records alone."""
    out: dict[str, list[int]] = {}
    for sess in store._records.values():
        if chat := ledger_key(sess.session_key):
            out.setdefault(chat, []).append(id(sess))
    return {chat: sorted(ids) for chat, ids in out.items()}


def _one_step(rng: random.Random, store: bt.BackgroundTaskStore) -> str:
    """One thing that happens to a record: a start, an end, a loss, a rebind, a drop."""
    sid, step = rng.choice(SESSIONS), rng.randrange(12)
    if step < 5:
        store.upsert(
            sid,
            rng.choice((bt.BACKEND_KAS, bt.BACKEND_KAS, bt.BACKEND_CLAUDE)),
            f"job-{rng.randrange(5)}",
            runtime_tag=rng.choice(("", *ENGINES)),
            status=rng.choice((*sorted(bt.STATUSES), *[bt.STATUS_RUNNING] * 9, "no such status")),
            resumed=rng.random() < 0.3,
        )
        return "job"
    if step < 8:
        store.bind(sid, rng.choice(ASKED), rng.choice((_hear, None)))
        return "bind"
    if step == 8:
        named = None if rng.random() < 0.5 else ["job-1", "job-2"]
        store.end_running(sid, bt.STATUS_CANCELLED, task_ids=named)
        return "end"
    if step == 9:
        store.runtime_exited(rng.choice(ENGINES), "the engine is gone")
        return "loss"
    if step == 10:
        store.forget(sid)
        return "drop"
    store.restore_interrupted(store.interrupted_snapshot())
    return "restore"


@pytest.mark.usefixtures("runtime_fabric_on")
def test_the_count_is_the_walks_in_every_state_a_record_can_be_in(monkeypatch) -> None:
    # Small bounds, so the store also drops records and jobs by itself.
    monkeypatch.setattr(bt, "MAX_SESSIONS", 5)
    monkeypatch.setattr(bt, "MAX_TASKS_PER_SESSION", 3)
    answers: set[int] = set()
    for seed in range(40):
        rng, store = random.Random(seed), bt.BackgroundTaskStore()
        done: list[str] = []
        for _ in range(150):
            done.append(_one_step(rng, store))
            got = {key: store.running_for_key(key) for key in ASKED}
            assert got == {key: _walk(store, key) for key in ASKED}, (seed, done)
            answers.update(got.values())
            # And what is kept is the records' own: none missing, none left behind.
            kept = {chat: sorted(map(id, held)) for chat, held in store._by_chat.items()}
            assert kept == _bound(store), (seed, done)
    assert {0, 1, 2, 3} <= answers


@pytest.mark.usefixtures("runtime_fabric_on")
def test_an_answer_about_one_chat_reads_no_other_chat(monkeypatch) -> None:
    store = bt.BackgroundTaskStore()
    for n in range(300):
        store.upsert(f"sid-{n}", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
        store.bind(f"sid-{n}", f"dashboard:chat-w{n}", _hear)
    folded: list[str] = []

    def fold(key: str) -> str:
        folded.append(key)
        return ledger_key(key)

    monkeypatch.setattr(session_ledger_layout, "ledger_key", fold)
    for sid, sess in store._records.items():
        if sid != "sid-7":
            monkeypatch.setattr(sess, "running", mock.Mock(side_effect=AssertionError(sid)))
    assert store.running_for_key("chat-w7") == 1
    assert folded == ["chat-w7"]


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_bind_to_the_same_chat_leaves_its_records_in_place() -> None:
    """A turn, and a read of the chat's job list, binds the chat again while the patrol asks on
    a thread of its own: a record taken out and put back would be missing for a moment."""
    store = bt.BackgroundTaskStore()
    store.bind("sid-1", "dashboard:chat-1", _hear)
    held = store._by_chat["chat-1"]
    for same_chat in ("dashboard:chat-1", "chat-1"):
        store.bind("sid-1", same_chat, _hear)
        assert store._by_chat["chat-1"] is held


@pytest.mark.usefixtures("runtime_fabric_off")
def test_with_the_switch_off_nothing_is_kept_by_chat() -> None:
    store = bt.BackgroundTaskStore()
    store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    store.bind("sid-1", "dashboard:chat-1", _hear)
    assert store.running_for_key("chat-1") == 1
    assert store._by_chat == {}

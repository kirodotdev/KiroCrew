"""A busy chat gets one turn for what waited: coalesce, trust classes, and a job's
event alone.

The chat is a recorder (``inbox_worker._receive``), as in ``test_schedule_wakes.py``. The
inbox store, the cron engine and the signatures are real.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import inbox_worker, wake_batch, wake_rights
from kiro_crew.channel_host.wake_batch import Row, plan
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.dashboard import resource_event_sink as sink
from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY
from kiro_crew.events.local import LocalEvents
from kiro_crew.events.resource_source import SOURCE_RESOURCE, THIS, ResourceSource
from kiro_crew.portable_events.api import Fault
from kiro_crew.portable_events.store import SqliteStore
from kiro_crew.portable_events.worker import Message, NotNow
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.testing.wait import async_wait_until

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
ENTRY = {"path": "wakes.db", "account": "crew"}
NOW = 1_800_000_000.0
#: A subscription's event type: any signed kiro.* type that is not a schedule's.
MATCH = "kiro.event.match"


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    return tmp_path


class Chat:
    def __init__(self) -> None:
        self.taken: list[dict[str, Any]] = []
        self.answer: NotNow | None = None

    async def receive(self, orch: Any, name: str, key: str, audited: Any, message: Any, **kw: Any):
        if self.answer is not None:
            return self.answer
        ids = kw.get("turn_ids") or (message.delivery_id,)
        self.taken.append({"event": message.event, "delivery_id": "\n".join(ids), **kw})
        return None


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Chat:
    seen = Chat()
    monkeypatch.setattr(inbox_worker, "_receive", seen.receive)
    return seen


def _orch(slot: Any = None) -> Any:
    state = SimpleNamespace(get_slot=lambda _key: slot, notify=lambda *a, **k: None)
    return SimpleNamespace(dashboard_state=state)


def _resource(sub: str, n: int, server_says: str = "", **more: Any) -> dict[str, Any]:
    """A resource wake as the Event service builds it (``resource_event_sink.signed_event``):
    the chat's own when it shows only the URI, untrusted when it carries the server's words.
    *more* adds data keys no in-tree sender sets yet."""
    uri = f"file:///{sub}"
    said = sink._said("files", sub, uri, "read it")
    row = {
        "id": sub,
        "to": CHAT.inbox,
        "grant": wake_rights.sign_grant(CHAT.inbox, sub, said, follows=True),
        "source": {"kind": SOURCE_RESOURCE, "server": "files", "uri": uri},
    }
    text = server_says or said[-1][0]
    payload = {"server_text": True} if server_says else {}
    event = sink.signed_event(row, str(n), text, payload, NOW, "read it")
    if more:
        event["data"].update(more)  # outside the signature: these give no right
    return event


def _wake(event_id: str, text: str = "check") -> dict[str, Any]:
    return wake_rights.wake_event(CHAT.inbox, event_id, NOW, text, follows=True)


def _store(home: Path) -> tuple[Any, str]:
    store = SqliteStore(home / "channel-host" / "wakes.db").for_account("crew")
    return store, store.ensure(key=CHAT.inbox)["address"]


def _left(store: Any, address: str) -> tuple[int, int]:
    box = store.backlog(address=address)["inboxes"][0]
    return box["waiting"], box["parked"]


async def _run(orch: Any, chat: Chat, turns: int) -> ChatWakes:
    wakes = build(orch, ENTRY)
    await wakes.start()
    await async_wait_until(lambda: len(chat.taken) >= turns and not wakes.reader._tasks)
    return wakes


# ── The plan, as a pure function ──


def _row(event: dict[str, Any], signed: bool | None = True) -> Row:
    own = signed is True and event["data"].get("own") is True
    return Row(f"d-{event['id']}", "crew", event, signed, own)


def _ev(event_id: str, kind: str = MATCH, **data: Any) -> dict[str, Any]:
    return {"id": event_id, "type": kind, "data": {"text": "t", "follows": True, **data}}


def test_ten_with_one_key_keep_only_the_newest() -> None:
    rows = [_row(_ev(f"evt_s1_{n}", coalesce="sub:s1", own=True)) for n in range(10)]
    got = plan(rows, NOW)
    assert [[r.id for r in turn] for turn in got.turns] == [["evt_s1_9"]]
    assert [r.id for r in got.replaced] == [f"evt_s1_{n}" for n in range(9)]


def test_the_key_comes_from_the_signed_id_not_an_unsigned_field() -> None:
    """Two subscriptions' wakes with one unsigned coalesce value both stay, and a job's
    event is never replaced."""
    rows = [
        _row(_ev("evt_s1_1", coalesce="same", own=True)),
        _row(_ev("evt_s2_1", coalesce="same", own=True)),
        _row(_ev("sch_j_60", kind=wake_rights.WAKE_TYPE, coalesce="same", own=True)),
        _row(_ev("sch_j_120", kind=wake_rights.WAKE_TYPE, coalesce="same", own=True)),
    ]
    got = plan(rows, NOW)
    assert not got.replaced


def test_a_servers_words_are_never_replaced() -> None:
    """Two wakes of one subscription that carry what the server wrote both reach the chat."""
    rows = [_row(_ev(f"e{n}", text=f"update {n}", coalesce="sub:s1")) for n in range(2)]
    got = plan(rows, NOW)
    assert not got.replaced
    assert [[r.id for r in t] for t in got.turns] == [["e0", "e1"]]


def test_trust_classes_never_share_a_turn_and_the_trusted_goes_first() -> None:
    trusted = _ev("evt_t", kind=wake_rights.WAKE_TYPE, subject="sub:mine", own=True)
    rows = [
        _row(_ev("u1")),
        _row(trusted),  # a schedule's own wake: trusted, and a job's
        _row(_ev("u2")),
        _row(_ev("f1"), signed=False),  # signed, but its setter did not follow the chat's mode
        _row(_ev("o1", own=True)),  # a resource wake's own fixed text: the chat's own turn
        _row(_ev("o2", own=True)),
    ]
    turns = [[r.id for r in turn] for turn in plan(rows, NOW).turns]
    # The job closes every turn before it: nothing after it joins one, of any class.
    assert turns == [["evt_t"], ["o1", "o2"], ["u1"], ["u2", "f1"]]
    assert all(not r.trusted for r in plan(rows, NOW).turns[2])


def test_a_jobs_event_is_always_its_own_turn() -> None:
    rows = [
        _row(_ev("sch_a_60", kind=wake_rights.WAKE_TYPE)),
        _row(_ev("sch_b_60", kind=wake_rights.WAKE_TYPE)),
        _row(_ev("x", subject="job:c")),
        _row(_ev("y")),
    ]
    assert [[r.id for r in t] for t in plan(rows, NOW).turns] == [
        ["sch_a_60"],
        ["sch_b_60"],
        ["x"],
        ["y"],
    ]


def test_an_unsigned_row_is_its_own_turn_and_its_keys_count_for_nothing() -> None:
    rows = [
        _row(_ev("a", coalesce="k", own=True), signed=None),
        _row(_ev("b", coalesce="k"), signed=None),
    ]
    got = plan(rows, NOW)
    assert not got.replaced
    assert [[r.id for r in t] for t in got.turns] == [["d-a"], ["d-b"]]


def test_a_turn_has_limits() -> None:
    many = [_row(_ev(f"m{n}", subject=f"sub:{n}")) for n in range(25)]
    assert [len(t) for t in plan(many, NOW).turns] == [20, 5]
    # The limit is the bytes the model reads, so many-byte text fills a turn sooner.
    big = [_row(_ev(f"b{n}", text="\U0001f600" * 4500)) for n in range(3)]
    assert [len(t) for t in plan(big, NOW).turns] == [1, 1, 1]


def test_a_job_closes_the_turn_before_it() -> None:
    rows = [
        _row(_ev("a")),
        _row(_ev("sch_j_60", kind=wake_rights.WAKE_TYPE)),
        _row(_ev("b")),
    ]
    assert [[r.id for r in t] for t in plan(rows, NOW).turns] == [["a"], ["sch_j_60"], ["b"]]


def test_a_turns_row_lists_its_ids() -> None:
    from kiro_crew.channel_host.deliver import _holds_delivery

    rows = [{"meta": {DELIVERY_ID_META_KEY: ["a", "b"]}}, {"meta": {DELIVERY_ID_META_KEY: "c\nd"}}]
    # A turn's list holds each of its ids; a store's id is text, compared whole.
    assert [_holds_delivery(rows, i) for i in ("a", "b", "c\nd", "c", "d", "z")] == [
        True,
        True,
        True,
        False,
        False,
        False,
    ]


# ── Through the real inbox ──


class Holders:
    """The holder service of resource subscriptions, as ``test_events_resource_chat.py``."""

    def __init__(self) -> None:
        self.held: dict[tuple[str, str, str], SimpleNamespace] = {}

    def subscription(self, session_key: str, server: str, uri: str) -> Any:
        return self.held.get((session_key, server, uri))

    def paused(self, session_key: str, server: str, uri: str) -> bool:
        return False

    async def charge_wake(self, *a: Any, **k: Any) -> tuple[int, Any] | None:
        return 1, self.held[(a[0], a[1], a[2])]

    async def bind_address(self, *a: Any) -> str | None:
        return a[4]


def _busy_slot() -> SimpleNamespace:
    return SimpleNamespace(
        running=True, turn_running=True, task=None, _queue=[], messages=[], is_closing=False
    )


@pytest.mark.asyncio
async def test_a_chat_busy_for_an_hour_gets_one_turn_with_the_newest(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ten changes of one subscribed resource while the chat runs a turn: one wake after."""
    monkeypatch.setattr(inbox_worker, "RETRY_MAX_SECS", 0.2)  # flake-ok: the reader's retry
    slot = _busy_slot()
    wakes = build(_orch(slot), ENTRY)
    await wakes.start()
    holders = Holders()
    session = "dashboard:tab-1"

    async def where(_key: str, _to: str) -> str:
        return THIS

    inbox = sink.ChatInbox(lambda: wakes)
    events = LocalEvents(sink.store_path(home), inbox)
    source = ResourceSource(
        events,
        holders,
        where,
        build_event=sink.signed_event,
        async_send=inbox,
        window_secs=0.0,
    )
    await source.start()
    store, address = _store(home)
    try:
        said = sink._said("files", "rs1", "file:///a", "read it")
        grant = wake_rights.sign_grant(CHAT.inbox, "rs1", said, follows=True)
        # The right is the subscription's own; the row comes with the first update.
        holders.held[(session, "files", "file:///a")] = SimpleNamespace(
            id="rs1", instruction="read it", grant=grant, to=CHAT.inbox
        )
        for _ in range(10):
            fields = {"session_key": session, "server": "files", "uri": "file:///a"}
            source.handle(
                SimpleNamespace(kind="updated", text="", reason="", notify=True, **fields)
            )
        await async_wait_until(
            lambda: (events.get("rs1") or {}).get("cursor") == "evt_rs1_10", off_loop=True
        )
        assert _left(store, address) == (10, 0) and chat.taken == []
        slot.running = slot.turn_running = False  # the hour-long turn ends
        await async_wait_until(lambda: chat.taken and _left(store, address) == (0, 0))
        assert [t["delivery_id"] for t in chat.taken] == ["evt_rs1_10"]
        assert chat.taken[0]["crew"] is True
    finally:
        await source.close()
        await wakes.stop()


@pytest.mark.asyncio
async def test_what_waited_comes_as_one_turn_per_trust_class(
    key: None, home: Path, chat: Chat
) -> None:
    store, address = _store(home)
    store.send(address=address, event=_resource("rs1", 1, "first, the server says"))
    store.send(address=address, event=_resource("rs2", 1))
    store.send(address=address, event=_resource("rs3", 1, "second, the server says"))
    store.send(address=address, event=_resource("rs4", 1))
    store.send(address=address, event=_wake("sch_j1_60", "my own check"))
    wakes = await _run(_orch(), chat, 3)
    try:
        assert [t["delivery_id"] for t in chat.taken] == [
            "evt_rs2_1\nevt_rs4_1",  # the chat's own resource wakes: trusted, first
            "sch_j1_60",  # a job's event: its own turn
            "evt_rs1_1\nevt_rs3_1",  # the server's words: untrusted, together
        ]
        assert [t["crew"] for t in chat.taken] == [True, True, False]
        both = chat.taken[2]["own_text"]
        assert both.index("first") < both.index("second")
        assert _left(store, address) == (0, 0)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_two_jobs_events_are_two_turns(key: None, home: Path, chat: Chat) -> None:
    store, address = _store(home)
    store.send(address=address, event=_wake("sch_j1_60"))
    store.send(address=address, event=_wake("sch_j2_60"))
    wakes = await _run(_orch(), chat, 2)
    try:
        assert [t["delivery_id"] for t in chat.taken] == ["sch_j1_60", "sch_j2_60"]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_event_a_turn_already_took_starts_none(key: None, home: Path, chat: Chat) -> None:
    store, address = _store(home)
    store.send(address=address, event=_resource("rs1", 1))
    slot = SimpleNamespace(
        running=False,
        turn_running=False,
        task=None,
        _queue=[],
        messages=[{"meta": {DELIVERY_ID_META_KEY: ["evt_rs1_1", "evt_rs2_1"]}}],
    )
    wakes = build(_orch(slot), ENTRY)
    await wakes.start()
    try:
        await async_wait_until(lambda: _left(store, address) == (0, 0) and not wakes.reader._tasks)
        assert chat.taken == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_rows_a_crash_left_aside_come_back(key: None, home: Path, chat: Chat) -> None:
    store, address = _store(home)
    store.send(address=address, event=_resource("rs1", 1))
    lease = store.claim(address=address)
    store.park(delivery_id=lease["delivery_id"], lease=lease["lease"], reason=wake_batch.HELD)
    wakes = await _run(_orch(), chat, 1)
    try:
        assert [t["delivery_id"] for t in chat.taken] == ["evt_rs1_1"]
        assert _left(store, address) == (0, 0)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_other_senders_see_no_change(key: None, home: Path, chat: Chat) -> None:
    """An event this gateway did not sign keeps its own turn and its delivery id."""
    store, address = _store(home)
    for name in ("x1", "x2"):
        store.send(address=address, event={"id": name, "type": "other", "data": {"coalesce": "k"}})
    wakes = await _run(_orch(), chat, 2)
    try:
        assert len(chat.taken) == 2
        assert [t["event"]["id"] for t in chat.taken] == ["x1", "x2"]
        assert all(t["signed"] is False for t in chat.taken)
        assert all(t["delivery_id"] not in ("x1", "x2") for t in chat.taken)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_busy_chat_hands_nothing_over(key: None, home: Path, chat: Chat) -> None:
    store, address = _store(home)
    store.send(address=address, event=_resource("rs1", 1))
    batcher = wake_batch.Batcher(build(_orch(_busy_slot()), ENTRY), CHAT)
    handed: list[Any] = []

    async def receive(message: Any) -> NotNow | None:
        handed.append(message)
        return None

    assert await batcher.dispatch(store, address, receive) is False
    assert handed == []
    box = store.backlog(address=address)["inboxes"][0]
    assert box["waiting"] == 1 and box["first"]["reason"] == "the session runs a turn"


def _webhook(event_id: str) -> dict[str, Any]:
    return wake_rights.signed_event(
        CHAT.inbox, event_id, NOW, "x", follows=False, kind=wake_batch.WEBHOOK_TYPE, own=False
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("answer", "acked"), [(None, True), (NotNow("queued"), False)])
async def test_a_busy_chats_head_webhook_message_goes_in_as_its_card(
    key: None, home: Path, chat: Chat, answer: NotNow | None, acked: bool
) -> None:
    """A webhook message keeps its own rules: at the head of a busy chat it is handed over,
    so it shows as the chat's webhook card and a cancel can drop it."""
    store, address = _store(home)
    store.send(address=address, event=_webhook("whk_1"))
    batcher = wake_batch.Batcher(build(_orch(_busy_slot()), ENTRY), CHAT)
    handed: list[Any] = []

    async def receive(message: Any) -> NotNow | None:
        handed.append(message.event["id"])
        return answer

    assert await batcher.dispatch(store, address, receive) is acked
    assert handed == ["whk_1"]
    assert _left(store, address) == ((0, 0) if acked else (1, 0))


@pytest.mark.asyncio
async def test_a_webhook_message_the_chat_holds_still_goes_to_its_hand_over(
    key: None, home: Path, chat: Chat
) -> None:
    """The chat's row in memory is no proof it is saved: the webhook hand-over saves it
    before it lets the row go, so the batch never drops one as already run."""
    store, address = _store(home)
    store.send(address=address, event=_webhook("whk_1"))
    slot = _idle_slot()
    slot.messages = [{"role": "user", "meta": {DELIVERY_ID_META_KEY: "whk_1"}}]
    batcher = wake_batch.Batcher(build(_orch(slot), ENTRY), CHAT)
    handed: list[str] = []

    async def receive(message: Any) -> NotNow | None:
        handed.append(message.event["id"])
        return None

    await batcher.dispatch(store, address, receive)
    assert handed == ["whk_1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["webhook messages are not started", "its chat is closing"])
async def test_a_webhook_message_that_waits_holds_no_schedule_behind_it(
    key: None, home: Path, chat: Chat, why: str
) -> None:
    """A webhook row that cannot be handed over now (its side not up, or any other wait)
    holds only the webhook messages behind it: the chat's schedule behind it still runs,
    though both rows are signed and untrusted alike."""
    store, address = _store(home)
    store.send(address=address, event=_webhook("whk_1"))
    store.send(address=address, event=_webhook("whk_2"))
    job = wake_rights.wake_event(CHAT.inbox, "sch_j1_60", NOW, "check", follows=False)
    store.send(address=address, event=job)
    batcher = wake_batch.Batcher(build(_orch(), ENTRY), CHAT)
    tried: list[str] = []

    async def receive(message: Any) -> NotNow | None:
        tried.append(message.event["id"])
        return NotNow(why) if message.event["type"] == wake_batch.WEBHOOK_TYPE else None

    assert await batcher.dispatch(store, address, receive) is True
    # The second webhook message waits behind the first, in order, never tried before it.
    assert tried == ["whk_1", "sch_j1_60"]
    assert _left(store, address) == (2, 0)
    first = store.backlog(address=address)["inboxes"][0]["first"]
    assert first["reason"] == why


@pytest.mark.asyncio
async def test_a_webhook_message_that_waits_alone_is_tried_again_with_the_short_backoff(
    key: None, home: Path, chat: Chat
) -> None:
    """Only a webhook row waits, for its own side: the look answers False, so the reader
    tries again after its backoff from 1 s, not the idle look's 30 s."""
    store, address = _store(home)
    store.send(address=address, event=_webhook("whk_1"))
    batcher = wake_batch.Batcher(build(_orch(), ENTRY), CHAT)

    async def receive(message: Any) -> NotNow | None:
        return NotNow("webhook messages are not started")

    assert await batcher.dispatch(store, address, receive) is False
    assert _left(store, address) == (1, 0)


@pytest.mark.asyncio
async def test_a_webhook_hand_over_that_raises_holds_no_schedule_behind_it(
    key: None, home: Path, chat: Chat
) -> None:
    """A webhook row whose own rules raised (an app refusal, a chat not there) is set aside
    with its try counted; the chat's schedule behind it still starts."""
    store, address = _store(home)
    store.send(address=address, event=_webhook("whk_1"))
    job = wake_rights.wake_event(CHAT.inbox, "sch_j1_60", NOW, "check", follows=False)
    store.send(address=address, event=job)
    batcher = wake_batch.Batcher(build(_orch(), ENTRY), CHAT)
    taken: list[str] = []

    async def receive(message: Any) -> NotNow | None:
        if message.event["type"] == wake_batch.WEBHOOK_TYPE:
            raise RuntimeError("chat unavailable")
        taken.append(message.event["id"])
        return None

    assert await batcher.dispatch(store, address, receive) is True
    assert taken == ["sch_j1_60"]
    assert _left(store, address) == (1, 0)
    assert list(batcher._tries.values()) == [1]


@pytest.mark.asyncio
async def test_an_unsigned_webhook_type_row_is_not_handed_over_in_a_busy_chat(
    key: None, home: Path, chat: Chat
) -> None:
    """Only a webhook row this gateway signed goes in as a busy chat's card: one of the
    type that no key signed waits for the turn as any other row does."""
    store, address = _store(home)
    store.send(
        address=address,
        event={"id": "whk_1", "type": wake_batch.WEBHOOK_TYPE, "data": {"text": "x"}},
    )
    batcher = wake_batch.Batcher(build(_orch(_busy_slot()), ENTRY), CHAT)

    async def receive(message: Any) -> NotNow | None:
        raise AssertionError("not handed over")

    assert await batcher.dispatch(store, address, receive) is False
    box = store.backlog(address=address)["inboxes"][0]
    assert box["waiting"] == 1 and box["first"]["reason"] == "the session runs a turn"


@pytest.mark.asyncio
async def test_a_dropped_webhook_row_takes_its_text_with_it(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A look that acks a webhook row with no hand-over removes its text too."""
    store, address = _store(home)
    store.send(address=address, event=_webhook("whk_1"))
    lease = store.claim(address=address)
    store.park(delivery_id=lease["delivery_id"], lease=lease["lease"], reason=wake_batch.HELD)
    batcher = wake_batch.Batcher(build(_orch(), ENTRY), CHAT)
    gone: list[list[str]] = []

    async def texts_gone(ids: list[str]) -> None:
        gone.append(ids)

    monkeypatch.setattr("kiro_crew.dashboard.webhook_wake_inbox_boot.texts_gone", texts_gone)
    row = wake_batch.Row(lease["delivery_id"], lease["sender"], lease["event"], False)
    assert await batcher._drop(store, address, row) is True
    assert gone == [["whk_1"]]
    assert _left(store, address) == (0, 0)


def test_a_webhook_message_never_shares_a_turn() -> None:
    rows = [_row(_ev("evt_a_1")), _row(_webhook("whk_1"), signed=False), _row(_ev("evt_a_2"))]
    assert [len(turn) for turn in wake_batch.plan(rows, NOW).turns] == [1, 1, 1]


@pytest.mark.asyncio
@pytest.mark.parametrize("follows", [True, False])
async def test_a_refusal_of_one_kind_lets_another_kind_start(
    key: None, home: Path, chat: Chat, follows: bool
) -> None:
    """An outside sender's row the policy holds does not hold the chat's own job, also an
    untrusted one that waits behind it in the same order."""
    store, address = _store(home)
    store.send(address=address, event={"id": "x1", "type": "other", "data": {}})
    job = wake_rights.wake_event(CHAT.inbox, "sch_j1_60", NOW, "check", follows=follows)
    store.send(address=address, event=job)
    batcher = wake_batch.Batcher(build(_orch(), ENTRY), CHAT)
    taken: list[str] = []

    async def receive(message: Any) -> NotNow | None:
        if message.event["type"] == "other":
            return NotNow("the policy does not permit it for this session's agent")
        taken.append(message.event["id"])
        return None

    assert await batcher.dispatch(store, address, receive) is True
    assert taken == ["sch_j1_60"]
    assert _left(store, address) == (1, 0)
    if not follows:
        # It was tried first and refused: the row that waits still says why.
        first = store.backlog(address=address)["inboxes"][0]["first"]
        assert first["reason"].startswith("the policy does not permit")


@pytest.mark.asyncio
async def test_an_unloaded_chat_finds_a_turn_it_took_on_disk(
    key: None, home: Path, chat: Chat
) -> None:
    store, address = _store(home)
    store.send(address=address, event=_resource("rs2", 1))
    read: list[str] = []

    class Log:
        def read_newest_first(self, key: str, consume: Any, *, chained: bool) -> Any:
            read.append(key)
            return consume(iter([{"meta": {DELIVERY_ID_META_KEY: ["evt_rs1_1", "evt_rs2_1"]}}]))

    orch = _orch()
    orch.dashboard_state.conversation_log = Log()
    batcher = wake_batch.Batcher(build(orch, ENTRY), CHAT)

    async def receive(message: Any) -> NotNow | None:
        raise AssertionError("no second turn")

    assert await batcher.dispatch(store, address, receive) is True
    assert read == [CHAT.history] and _left(store, address) == (0, 0)


@pytest.mark.asyncio
async def test_fresh_wakes_take_one_read_of_the_disk(key: None, home: Path, chat: Chat) -> None:
    store, address = _store(home)
    for sub in ("rs1", "rs2", "rs3"):
        store.send(address=address, event=_resource(sub, 1))
    read: list[str] = []

    class Log:
        def read_newest_first(self, key: str, consume: Any, *, chained: bool) -> Any:
            read.append(key)
            return consume(iter([{"meta": {}}] * 10))

    orch = _orch()
    orch.dashboard_state.conversation_log = Log()
    batcher = wake_batch.Batcher(build(orch, ENTRY), CHAT)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(inbox_worker, "_receive", chat.receive)
        assert await batcher.dispatch(store, address, lambda m: None) is True  # type: ignore[arg-type]
    assert read == [CHAT.history]
    assert [t["delivery_id"] for t in chat.taken] == ["evt_rs1_1\nevt_rs2_1\nevt_rs3_1"]


@pytest.mark.asyncio
async def test_a_lost_answer_to_setting_a_refused_row_aside_loses_it_not(
    key: None, home: Path, chat: Chat
) -> None:
    store, address = _store(home)
    store.send(address=address, event={"id": "x1", "type": "other", "data": {}})
    parks: list[str] = []

    class LostPark:
        def __getattr__(self, name: str) -> Any:
            return getattr(store, name)

        def park(self, **kw: Any) -> None:
            store.park(**kw)
            parks.append(kw["delivery_id"])
            if len(parks) == 2:  # the second is the refused row's
                raise Fault("unavailable")

    async def refuse(message: Any) -> NotNow | None:
        return NotNow("the policy does not permit it for this session's agent")

    batcher = wake_batch.Batcher(build(_orch(), ENTRY), CHAT)
    with pytest.raises(Fault):
        await batcher.dispatch(LostPark(), address, refuse)  # type: ignore[arg-type]
    box = store.backlog(address=address)["inboxes"][0]
    assert box["parked"] == 0 and box["waiting"] == 1


@pytest.mark.asyncio
async def test_a_row_that_keeps_failing_is_parked_after_five_tries(
    key: None, home: Path, chat: Chat
) -> None:
    store, address = _store(home)
    store.send(address=address, event=_resource("rs1", 1))
    batcher = wake_batch.Batcher(build(_orch(), ENTRY), CHAT)

    async def broken(message: Any) -> NotNow | None:
        raise RuntimeError("bad row")

    answers = [await batcher.dispatch(store, address, broken) for _ in range(5)]
    assert answers == [False, False, False, False, True]
    box = store.backlog(address=address)["inboxes"][0]
    assert box["waiting"] == 0 and box["parked_rows"][0]["reason"] == "failed: RuntimeError"


@pytest.mark.asyncio
async def test_a_store_fault_mid_look_leaves_nothing_set_aside(
    key: None, home: Path, chat: Chat
) -> None:
    store, address = _store(home)
    for sub in ("rs1", "rs2"):
        store.send(address=address, event=_resource(sub, 1))
    parks = []

    class Faulty:
        def __getattr__(self, name: str) -> Any:
            return getattr(store, name)

        def park(self, **kw: Any) -> None:
            parks.append(kw["delivery_id"])
            if len(parks) == 2:
                raise OSError("disk")
            store.park(**kw)

    batcher = wake_batch.Batcher(build(_orch(), ENTRY), CHAT)

    async def take(message: Any) -> NotNow | None:
        return None

    with pytest.raises(OSError):
        await batcher.dispatch(Faulty(), address, take)  # type: ignore[arg-type]
    assert store.backlog(address=address)["inboxes"][0]["parked"] == 0
    assert await batcher.dispatch(store, address, take) is True


@pytest.mark.asyncio
async def test_a_closed_chat_takes_the_first_event_alone(key: None, home: Path, chat: Chat) -> None:
    store, address = _store(home)
    store.send(address=address, event=_resource("rs1", 1))
    store.send(address=address, event=_resource("rs2", 1))
    chat.answer = NotNow(inbox_worker.NOT_OPEN)
    batcher = wake_batch.Batcher(build(_orch(), ENTRY), CHAT)
    alone: list[str] = []

    async def first_only(message: Any) -> NotNow | None:
        alone.append(message.event["id"])
        return None  # as a chat found gone: the event is settled

    assert await batcher.dispatch(store, address, first_only) is True
    assert alone == ["evt_rs1_1"]
    assert _left(store, address) == (1, 0)  # evt_rs2_1 still waits


# ── Crashes and lost answers ──


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


def _clocked(home: Path) -> tuple[Any, str, Clock]:
    clock = Clock()
    store = SqliteStore(home / "channel-host" / "wakes.db", clock=clock).for_account("crew")
    return store, store.ensure(key=CHAT.inbox)["address"], clock


def _idle_slot() -> SimpleNamespace:
    return SimpleNamespace(
        running=False, turn_running=False, task=None, _queue=[], messages=[], is_closing=False
    )


@pytest.mark.asyncio
async def test_a_crash_after_the_shared_turn_starts_runs_no_event_twice(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn's row is saved with both ids, then the gateway dies before any ack."""
    store, address, clock = _clocked(home)
    for sub in ("rs1", "rs2"):
        store.send(address=address, event=_resource(sub, 1))
    slot = _idle_slot()

    async def start_then_die(orch: Any, name: str, k: str, a: Any, message: Any, **kw: Any):
        ids = list(kw.get("turn_ids") or [message.delivery_id])
        slot.messages.append({"meta": {DELIVERY_ID_META_KEY: ids}})
        raise asyncio.CancelledError  # the process is gone: no ack, no requeue owed

    monkeypatch.setattr(inbox_worker, "_receive", start_then_die)
    first = wake_batch.Batcher(build(_orch(slot), ENTRY), CHAT)
    with pytest.raises(asyncio.CancelledError):
        await first.dispatch(store, address, lambda m: None)  # type: ignore[arg-type,return-value]
    clock.now += 3600  # the dead process's lease runs out
    monkeypatch.setattr(inbox_worker, "_receive", chat.receive)
    again = wake_batch.Batcher(build(_orch(slot), ENTRY), CHAT)

    async def receive(message: Any) -> NotNow | None:
        raise AssertionError("no second turn")

    while await again.dispatch(store, address, receive):
        pass
    assert chat.taken == [] and _left(store, address) == (0, 0)


@pytest.mark.asyncio
async def test_a_lost_ack_answer_runs_no_event_twice(key: None, home: Path, chat: Chat) -> None:
    """The store keeps the ack, but its answer never comes back."""
    store, address, clock = _clocked(home)
    for sub in ("rs1", "rs2"):
        store.send(address=address, event=_resource(sub, 1))
    slot = _idle_slot()
    acks: list[str] = []

    class LostAnswer:
        def __getattr__(self, name: str) -> Any:
            return getattr(store, name)

        def ack(self, **kw: Any) -> None:
            store.ack(**kw)
            acks.append(kw["delivery_id"])
            if len(acks) == 1:
                raise Fault("unavailable")

    async def record(orch: Any, name: str, k: str, a: Any, message: Any, **kw: Any):
        ids = list(kw.get("turn_ids") or [message.delivery_id])
        slot.messages.append({"meta": {DELIVERY_ID_META_KEY: ids}})
        chat.taken.append({"delivery_id": "\n".join(ids)})
        return None

    batcher = wake_batch.Batcher(build(_orch(slot), ENTRY), CHAT)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(inbox_worker, "_receive", record)
        with pytest.raises(Fault):
            await batcher.dispatch(LostAnswer(), address, lambda m: None)  # type: ignore[arg-type]
        clock.now += 3600
        while await batcher.dispatch(store, address, lambda m: None):  # type: ignore[arg-type]
            pass
    assert [t["delivery_id"] for t in chat.taken] == ["evt_rs1_1\nevt_rs2_1"]
    assert _left(store, address) == (0, 0)


@pytest.mark.asyncio
async def test_a_look_cut_off_while_rows_are_set_aside_loses_none(
    key: None, home: Path, chat: Chat
) -> None:
    """Cancelled while it holds rows aside: they go back, and the next look delivers once."""
    store, address, clock = _clocked(home)
    store.send(address=address, event=_wake("sch_j1_60"))
    store.send(address=address, event=_resource("rs1", 1))
    batcher = wake_batch.Batcher(build(_orch(), ENTRY), CHAT)

    async def cut(message: Any) -> NotNow | None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await batcher.dispatch(store, address, cut)
    box = store.backlog(address=address)["inboxes"][0]
    assert box["parked"] == 0 and box["waiting"] == 2
    clock.now += 3600
    taken: list[str] = []

    async def take(message: Any) -> NotNow | None:
        taken.append(message.event["id"])
        return None

    while await batcher.dispatch(store, address, take):
        pass
    assert taken == ["sch_j1_60", "evt_rs1_1"] and _left(store, address) == (0, 0)


@pytest.mark.asyncio
async def test_a_row_that_cannot_be_put_back_stops_no_later_wake(
    key: None, home: Path, chat: Chat
) -> None:
    store, address, _clock = _clocked(home)
    store.send(address=address, event=_resource("rs1", 1))
    lease = store.claim(address=address)
    store.park(delivery_id=lease["delivery_id"], lease=lease["lease"], reason=wake_batch.HELD)
    stuck = lease["delivery_id"]
    store.send(address=address, event=_resource("rs2", 1))

    class Stuck:
        def __getattr__(self, name: str) -> Any:
            return getattr(store, name)

        def requeue(self, *, delivery_id: str) -> None:
            if delivery_id == stuck:
                raise Fault("unavailable")
            store.requeue(delivery_id=delivery_id)

    taken: list[str] = []

    async def take(message: Any) -> NotNow | None:
        taken.append(message.event["id"])
        return None

    batcher = wake_batch.Batcher(build(_orch(), ENTRY), CHAT)
    assert await batcher.dispatch(Stuck(), address, take) is True  # type: ignore[arg-type]
    assert taken == ["evt_rs2_1"]
    # The store answers again: the row set aside comes too.
    while await batcher.dispatch(store, address, take):
        pass
    assert taken == ["evt_rs2_1", "evt_rs1_1"] and _left(store, address) == (0, 0)


@pytest.mark.asyncio
async def test_an_outside_event_with_no_text_reaches_the_chat_whole(
    key: None, home: Path, chat: Chat
) -> None:
    store, address = _store(home)
    event = {"id": "x1", "type": "build.failed", "data": {"status": "failed"}}
    store.send(address=address, event=event)
    wakes = await _run(_orch(), chat, 1)
    try:
        taken = chat.taken[0]
        # No wake line: the inbox's own formatter shows its type, sender and data.
        assert taken["own_text"] is None
        message = Message(taken["delivery_id"], "crew", taken["event"])
        shown = inbox_worker._message_text("wake", message)
        assert "build.failed" in shown and "failed" in shown
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_schedule_is_saved_with_its_grant_in_one_write(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = build(_orch(), ENTRY)
    await wakes.start()
    try:
        assert wakes.cron is not None

        async def no_second_write(*a: Any, **k: Any) -> Any:
            raise AssertionError("the grant must not be a second write")

        monkeypatch.setattr(wakes.cron, "update_job_async", no_second_write)
        recorded: list[str] = []
        monkeypatch.setattr("kiro_crew.milestones.record", recorded.append)
        made = await wakes.schedule(CHAT, "check", {"every_secs": 3600}, follows=True)
        assert recorded == ["scheduled-task"]  # Getting Started counts it, as cron_add's
        job = wakes.cron.get_job(made["id"])
        assert job is not None and job.header.startswith("w1:1:")
        # As read back from the store a restart reads.
        again = build(_orch(), ENTRY)
        await again.start()
        try:
            assert again.cron is not None
            stored = again.cron.get_job(made["id"])
            assert stored is not None and stored.header == job.header
        finally:
            await again.stop()
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_pages_of_refused_rows_do_not_hide_a_schedule_behind_them(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wake_batch, "LOOK_MAX", 3)
    store, address = _store(home)
    for n in range(7):  # more than two full pages, all held by the outside-inbox policy
        store.send(address=address, event={"id": f"x{n}", "type": "other", "data": {}})
    job = wake_rights.wake_event(CHAT.inbox, "sch_j1_60", NOW, "check", follows=False)
    store.send(address=address, event=job)
    taken: list[str] = []

    async def receive(message: Any) -> NotNow | None:
        if message.event["type"] == "other":
            return NotNow("the policy does not permit it for this session's agent")
        taken.append(message.event["id"])
        return None

    batcher = wake_batch.Batcher(build(_orch(), ENTRY), CHAT)
    assert await batcher.dispatch(store, address, receive) is True
    assert taken == ["sch_j1_60"]
    box = store.backlog(address=address)["inboxes"][0]
    assert box["waiting"] == 7 and box["parked"] == 0


@pytest.mark.asyncio
async def test_a_row_whose_due_time_no_float_holds_blocks_no_later_row(
    key: None, home: Path, chat: Chat
) -> None:
    store, address = _store(home)
    bad = {
        "id": "sch_x_1",
        "type": wake_rights.WAKE_TYPE,
        "data": {"text": "t", "follows": True, "own": True, "mac": "m", "due": 10**400},
    }
    store.send(address=address, event=bad)
    store.send(address=address, event=_resource("rs1", 1))
    taken: list[str] = []

    async def receive(message: Any) -> NotNow | None:
        if message.event["id"] == "sch_x_1":
            # As WakeReceiver._receive meets it: the signature check cannot read its time.
            wake_rights.event_follows(CHAT.inbox, message.event)
        taken.append(message.event["id"])
        return None

    batcher = wake_batch.Batcher(build(_orch(), ENTRY), CHAT)
    for _ in range(10):
        await batcher.dispatch(store, address, receive)
        if store.backlog(address=address)["inboxes"][0]["parked"]:
            break
    # The valid row ran; the bad one's tries counted, and it is set aside with its cause.
    assert taken == ["evt_rs1_1"]
    box = store.backlog(address=address)["inboxes"][0]
    assert box["waiting"] == 0 and box["parked"] == 1
    assert box["parked_rows"][0]["reason"] == "failed: OverflowError"


class _LazySlot:
    """A tab restored but not opened: reading ``messages`` would load its window."""

    running = False
    turn_running = False
    task = None
    _queue: list[Any] = []

    def __init__(self, loaded: list[dict]) -> None:
        self._loaded = loaded

    def loaded_messages(self) -> list[dict]:
        return list(self._loaded)

    @property
    def messages(self) -> list[dict]:
        raise AssertionError("the window was loaded on the event loop")


@pytest.mark.asyncio
async def test_a_receipt_check_never_loads_a_window_on_the_loop(
    key: None, home: Path, chat: Chat
) -> None:
    store, address = _store(home)
    store.send(address=address, event=_resource("rs1", 1))
    slot = _LazySlot([{"meta": {DELIVERY_ID_META_KEY: "evt_rs1_1"}}])
    batcher = wake_batch.Batcher(build(_orch(slot), ENTRY), CHAT)

    async def receive(message: Any) -> NotNow | None:
        raise AssertionError("no second turn")

    assert await batcher.dispatch(store, address, receive) is True
    assert _left(store, address) == (0, 0)


# ── Subscriptions removed or paused while their wakes waited ──


class _Subs:
    """The resource subscription service as the check reads it."""

    def __init__(self, held: dict[str, bool], *, started: bool = True, unreadable: bool = False):
        self.held = held  # subscription id -> paused?
        self.started = started
        self.store_unreadable = unreadable
        self.asked: list[str] = []

    def find_subscription(self, session_key: str, sub_id: str) -> Any:
        self.asked.append(sub_id)
        assert session_key == "dashboard:tab-1"
        if sub_id not in self.held:
            return None
        return SimpleNamespace(server="files"), f"file:///{sub_id}"

    def paused(self, session_key: str, server: str, uri: str) -> bool:
        return self.held[uri.rsplit("/", 1)[-1]]


@pytest.fixture
def subs(monkeypatch: pytest.MonkeyPatch) -> Any:
    from kiro_crew.mcp_gateway import resource_subscriptions

    box: dict[str, _Subs] = {}
    monkeypatch.setattr(resource_subscriptions, "active_service", lambda: box.get("s"))
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils.effective_session_key", lambda s: "dashboard:tab-1"
    )
    other = Conversation("tab-1", "dashboard_tab-1", "2027-01-01T00:00:00")
    monkeypatch.setattr(
        "kiro_crew.scheduling.chat_wakes.conversation_of",
        lambda slot: other if getattr(slot, "reused", False) else CHAT,
    )
    return box


def _open_tab(reused: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        key="tab-1",
        running=False,
        turn_running=False,
        task=None,
        _queue=[],
        messages=[],
        reused=reused,
    )


async def _taken_ids(
    home: Path, chat: Chat, subs: Any, service: _Subs, wakes: list, *, reused: bool = False
) -> Any:
    subs["s"] = service
    store, address = _store(home)
    for event in wakes:
        store.send(address=address, event=event)
    wakes = build(_orch(_open_tab(reused)), ENTRY)
    batcher = wake_batch.Batcher(wakes, CHAT)

    async def receive(message: Any) -> NotNow | None:
        return await wakes.reader._receive(CHAT, message, audited={})

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(inbox_worker, "_receive", chat.receive)
        patch.setattr(wake_batch.Batcher, "_slot", lambda self: _open_tab(reused))
        while await batcher.dispatch(store, address, receive):
            pass
    return [t["delivery_id"] for t in chat.taken], _left(store, address)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "held, ran",
    [
        ({}, []),  # removed
        ({"rsub_a": True}, []),  # paused
        ({"rsub_b": False}, ["evt_rsub_b_1"]),  # one of two stale
    ],
)
async def test_a_wake_of_a_dropped_or_paused_subscription_runs_no_more(
    key: None, home: Path, chat: Chat, subs: Any, held: dict, ran: list
) -> None:
    taken, left = await _taken_ids(
        home, chat, subs, _Subs(held), [_resource("rsub_a", 1), _resource("rsub_b", 1)]
    )
    assert taken == (["\n".join(ran)] if ran else []) and left == (0, 0)


@pytest.mark.asyncio
async def test_a_subscription_made_again_runs_only_its_own_wakes(
    key: None, home: Path, chat: Chat, subs: Any
) -> None:
    """The same resource, subscribed again: the old id is gone, the new one is held."""
    taken, left = await _taken_ids(
        home,
        chat,
        subs,
        _Subs({"rsub_new": False}),
        [_resource("rsub_old", 1), _resource("rsub_new", 1)],
    )
    assert taken == ["evt_rsub_new_1"] and left == (0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("service", [_Subs({}, started=False), _Subs({}, unreadable=True)])
async def test_until_a_readable_store_is_loaded_a_wake_waits(
    key: None, home: Path, chat: Chat, subs: Any, service: _Subs
) -> None:
    taken, left = await _taken_ids(home, chat, subs, service, [_resource("rsub_a", 1)])
    assert taken == [] and left == (1, 0)


@pytest.mark.asyncio
async def test_the_subscription_checked_is_the_signed_ids_not_an_unsigned_subject(
    key: None, home: Path, chat: Chat, subs: Any
) -> None:
    wake = _resource("rsub_old", 1, subject="sub:rsub_live", source="other")
    service = _Subs({"rsub_live": False})
    taken, left = await _taken_ids(home, chat, subs, service, [wake])
    assert taken == [] and left == (0, 0)
    assert service.asked and set(service.asked) == {"rsub_old"}


def test_the_last_check_before_the_turn_refuses_one_dropped_meanwhile(key: None, subs: Any) -> None:
    rows = [
        Row("d1", "crew", _resource("rsub_a", 1), True),
        Row("d2", "crew", _wake("sch_j_60"), True),
    ]
    check = wake_batch.admits(rows)
    subs["s"] = _Subs({"rsub_a": False})
    assert check(_open_tab()) is True
    subs["s"] = _Subs({})  # removed between the look and the start
    assert check(_open_tab()) is False
    # Any other row needs no subscription.
    assert wake_batch.admits(rows[1:])(_open_tab()) is True


def test_main_queue_path_asks_the_same_question(subs: Any) -> None:
    from kiro_crew.dashboard.resource_wake_held import subscription_held

    subs["s"] = _Subs({"rsub_a": False, "rsub_p": True})
    assert subscription_held("dashboard:tab-1", "rsub_a") is True
    assert subscription_held("dashboard:tab-1", "rsub_p") is False
    assert subscription_held("dashboard:tab-1", "rsub_gone") is False
    subs["s"] = _Subs({}, unreadable=True)
    assert subscription_held("dashboard:tab-1", "rsub_a") is None


@pytest.mark.asyncio
async def test_an_unknown_subscription_holds_only_its_own_wake_not_a_job(
    key: None, home: Path, chat: Chat, subs: Any
) -> None:
    taken, left = await _taken_ids(
        home, chat, subs, _Subs({}, unreadable=True), [_resource("rsub_a", 1), _wake("sch_j_60")]
    )
    assert taken == ["sch_j_60"] and left == (1, 0)


@pytest.mark.asyncio
async def test_a_tab_reused_by_another_conversation_drops_no_wake(
    key: None, home: Path, chat: Chat, subs: Any
) -> None:
    """The tab name shows another conversation now: its session is not asked about ours."""
    service = _Subs({})
    taken, _left_now = await _taken_ids(
        home, chat, subs, service, [_resource("rsub_a", 1)], reused=True
    )
    assert service.asked == []


@pytest.mark.asyncio
async def test_pages_of_unknown_resource_wakes_do_not_hide_a_job_behind_them(
    key: None, home: Path, chat: Chat, subs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wake_batch, "LOOK_MAX", 3)
    wakes = [_resource(f"rsub_{n}", 1) for n in range(7)] + [_wake("sch_j_60")]
    taken, left = await _taken_ids(home, chat, subs, _Subs({}, unreadable=True), wakes)
    assert taken == ["sch_j_60"] and left == (7, 0)


def test_a_listed_senders_wakes_share_no_turn_with_the_chats_own(key: None) -> None:
    """Three trust classes: the chat's own, a listed sender's and the untrusted. No class
    joins or replaces another's row, and the untrusted go last."""
    own = _ev("evt_a_1", own=True, coalesce="k")
    listed = [_ev("evt_a_2", own=True, coalesce="k"), _ev("evt_b_1", own=True)]
    rows = [
        _row(_ev("u1"), signed=False),
        _row(own),
        *(replace(_row(event, signed=False), listed=True) for event in listed),
    ]
    got = plan(rows, NOW)
    assert got.replaced == []
    assert [[r.id for r in turn] for turn in got.turns] == [
        ["evt_a_1"],
        ["evt_a_2", "evt_b_1"],
        ["u1"],
    ]
    assert len({turn[0].kind for turn in got.turns}) == 3


@pytest.mark.asyncio
async def test_a_listed_senders_waiting_wakes_come_as_one_listed_turn(
    key: None, home: Path, chat: Chat
) -> None:
    store, address = _store(home)
    for n in (1, 2):
        event = wake_rights.signed_event(
            CHAT.inbox,
            f"evt_rs{n}_1",
            NOW,
            f"file {n} changed",
            follows=wake_rights.LISTED,
            kind=MATCH,
            own=True,
        )
        store.send(address=address, event=event)
    wakes = await _run(_orch(), chat, 1)
    try:
        assert chat.taken[0]["delivery_id"] == "evt_rs1_1\nevt_rs2_1"
        assert (chat.taken[0]["crew"], chat.taken[0]["listed"]) == (False, True)
    finally:
        await wakes.stop()

"""``GET /api/crew-board`` sends its last answer again while a fresh build would make the same.

One rule judges every change below: the gateway that holds a kept board answers as a gateway
that never built it. :meth:`Gateway.get` asks the first, :meth:`Gateway.fresh` the second.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import make_mocked_request
from disk_calls_helpers import DiskCalls, ThreadHops
from skills_home_helpers import edition_hiding, unreadable

from kiro_crew import autonudge
from kiro_crew import crew_log as lg
from kiro_crew import work_ledger as wl
from kiro_crew import worker_ended
from kiro_crew.autonudge_service.model import NudgeLoop
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import eager as crew_log_eager
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import projection
from kiro_crew.dashboard import read_facts
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.handlers import work_ledger_board as board

CONDUCTOR = "chat-1-conductor"
OTHER = "chat-9-other-conductor"
#: Bound to the open item ``asked``; reported ``progress``.
WORKER = "chat-2-worker"
#: Bound to ``first``, which is closed, and then to ``second``, which is open.
TWICE = "chat-3-worker"
#: A worker on another crew, bound to ``remote``.
PEER, CREW = "chat-7-peer", "inst-1"
OWNER = "owner-subject"
REPO_PR = {"kind": "pr_merged", "repo": "acme/w", "pr": 7}
PR_URL = "https://github.com/acme/w/pull/7"

_JSON = {"encoding": "utf-8"}


class Gateway:
    """One dashboard's slots and loops, and the two ways to read a board from it."""

    def __init__(self) -> None:
        self.slots: dict[str, SimpleNamespace] = {}
        self.loops: dict[str, NudgeLoop] = {}
        self.items: dict[str, str] = {}
        #: What the clocks behind ``stale`` and a remote worker's state run ahead by.
        self.ahead = timedelta(0)
        #: The state that holds the kept boards.
        self.keeper = self.state()

    def state(self) -> SimpleNamespace:
        return SimpleNamespace(
            _slots=self.slots,
            get_slot=self.slots.get,
            slot_exists=self.slots.__contains__,
            owner_id=OWNER,
            subagents=None,
            workflow_service=None,
        )

    def slot(self, key: str, *, running: bool = False) -> None:
        self.slots[key] = SimpleNamespace(key=key, linked_session_key="", running=running)

    def item(self, title: str, conductor: str = CONDUCTOR, **fields: Any) -> str:
        fields.setdefault("acceptance", {"kind": "human_approval"})
        made = wl.apply_conductor_action(conductor, "create", title=title, **fields)
        self.items[title] = made["item"].item_id
        return self.items[title]

    def act(self, action: str, title: str, **fields: Any) -> None:
        wl.apply_conductor_action(CONDUCTOR, action, item_id=self.items[title], **fields)

    def report(self, title: str, status: str, summary: str = "here is where it is") -> None:
        wl.apply_worker_report(
            CONDUCTOR,
            self.items[title],
            status=status,
            summary=summary,
            reason="needs_human" if status in ("blocked", "question") else None,
        )

    def record(self, title: str, suffix: str = ".json") -> Path:
        return wl.items_dir(CONDUCTOR) / f"{self.items[title]}{suffix}"

    async def get(
        self,
        *,
        state: SimpleNamespace | None = None,
        user: str = OWNER,
        app: str = "",
        etag: str = "",
        conductor: str = CONDUCTOR,
    ):
        request = make_mocked_request(
            "GET",
            f"/api/crew-board?conductor={conductor}",
            headers={"If-None-Match": etag} if etag else {},
            app={"state": state if state is not None else self.keeper},
        )
        request["user"], request["app"] = user, app
        return await board.api_work_ledger_board(request)

    async def fresh(self):
        """The answer of a gateway over the same slots and files that keeps no board."""
        return await self.get(state=self.state())


@pytest.fixture(autouse=True)
def _isolated(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    # A file counts as settled at once: no test here waits for the clock.
    _floor_monkeypatch.setattr(read_facts, "SETTLE_NS", 0)


@pytest.fixture
def gateway(monkeypatch) -> Gateway:
    """A conductor with one item of each kind: waiting, never dispatched, closed, remote."""
    made = Gateway()

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + made.ahead

    monkeypatch.setattr(wl, "datetime", _Clock)
    service = SimpleNamespace(get_by_slot=made.loops.get)
    monkeypatch.setattr(autonudge, "get_instance", lambda: service)

    wl.ensure_conductor(CONDUCTOR, goal="drive the fleet")
    made.slot(CONDUCTOR)
    made.item("asked")
    made.act("bind", "asked", worker_session_key=WORKER)
    made.report("asked", "progress")
    made.slot(WORKER)
    made.item("spare", acceptance=REPO_PR)
    made.item("first")
    made.act("bind", "first", worker_session_key=TWICE)
    made.act("close", "first", state="abandoned")
    made.item("second")
    made.act("bind", "second", worker_session_key=TWICE)
    made.slot(TWICE, running=True)
    made.item("remote")
    wl.apply_remote_bind(
        CONDUCTOR, made.items["remote"], worker_session_key=PEER, worker_instance_id=CREW
    )
    _store_peer(made, running=True)
    return made


def _store_peer(gateway: Gateway, **fields: Any) -> None:
    """What the hub's last pull stored about the worker on the other crew."""
    now = datetime.now(timezone.utc).isoformat()
    state = wl.RemoteState(**{"crew_state": "connected", "ingested_at": now, **fields})
    wl.write_remote_state(CONDUCTOR, gateway.items["remote"], state)


@pytest.fixture
def builds(monkeypatch) -> list[str]:
    """The boards built: a build lists the ledger's items once."""
    calls: list[str] = []
    real = wl.list_work_items

    def counting(key, **how):
        calls.append(key)
        return real(key, **how)

    monkeypatch.setattr(wl, "list_work_items", counting)
    return calls


@pytest.mark.asyncio
async def test_an_unchanged_board_is_answered_without_a_build(gateway, builds):
    first = await gateway.get()
    assert first.status == 200 and builds == [CONDUCTOR]
    again = await gateway.get()
    held = await gateway.get(etag=first.headers["ETag"])
    assert builds == [CONDUCTOR]
    assert (again.status, again.body) == (200, first.body)
    assert again.headers["ETag"] == first.headers["ETag"]
    assert held.status == 304 and not held.body


@pytest.mark.asyncio
async def test_the_items_a_kept_board_asks_about_are_weighed(gateway):
    """Its notes hold them to ask about them again, beside the body that shows them."""
    beside_the_body = []
    for text in ("short", "z" * 500):
        gateway.report("asked", "progress", text)
        shown = await gateway.get()
        both_forms = 2 * len(shown.body)
        beside_the_body.append(board._boards._weight(board._boards._kept) - both_forms)
    assert beside_the_body[1] - beside_the_body[0] > 450


# ── every kind of change shows as a fresh build shows it ───────────────────

Step = Callable[[Gateway], Any]


def _rewrite(path: Path, **fields: Any) -> None:
    """Save a stored record in place, as an editor does."""
    path.write_text(json.dumps({**json.loads(path.read_text(**_JSON)), **fields}), **_JSON)


def _set(key: str, **fields: Any) -> Step:
    return lambda g: vars(g.slots[key]).update(fields)


def _later(**ahead: float) -> Step:
    return lambda g: setattr(g, "ahead", timedelta(**ahead))


def _loop(key: str, **fields: Any) -> Step:
    return lambda g: g.loops.update({key: NudgeLoop(id="l", slot_key=key, message="m", **fields)})


def _an_editor_adds_to_an_event_log(g: Gateway) -> None:
    path = g.record("asked", ".jsonl")
    last = json.loads(path.read_text(**_JSON).splitlines()[-1])
    with path.open("a", **_JSON) as log:
        log.write(json.dumps({**last, "id": "ev_by_hand", "text": "typed by hand"}) + "\n")


#: Each step changes what the page shows. Several steps are a state that comes and goes.
CHANGES: dict[str, list[Step]] = {
    "new item": [lambda g: g.item("one more")],
    "question and answer": [
        lambda g: g.report("asked", "question", "which of the two?"),
        lambda g: wl.apply_person_steer(CONDUCTOR, g.items["asked"], "the first one"),
    ],
    "lost report": [
        lambda g: wl.note_undelivered(WORKER, "work_report"),
        lambda g: wl.clear_undelivered(WORKER),
    ],
    "worker's turn": [_set(WORKER, running=True), _set(WORKER, running=False)],
    # Beside a sub-agent the worker counts as running all the time; only its turn ends.
    "turn of a worker the person is asked about": [
        lambda g: wl.apply_ask_record(CONDUCTOR, g.items["asked"], what="Pick one"),
        _set(WORKER, _compacting=True),
        _set(WORKER, turn_running=True),
        _set(WORKER, turn_running=False),
    ],
    "worker's tab closed and opened": [lambda g: g.slots.pop(WORKER), lambda g: g.slot(WORKER)],
    "worker stopped by the person": [lambda g: worker_ended.note(WORKER, worker_ended.STOPPED)],
    "conductor's turn": [_set(CONDUCTOR, running=True), _set(CONDUCTOR, running=False)],
    "conductor's tab closed": [lambda g: g.slots.pop(CONDUCTOR)],
    "worker's loop armed and held": [
        _later(days=2),
        _loop(WORKER, max_cycles=9),
        lambda g: setattr(g.loops[WORKER], "approval_stalled", True),
    ],
    "patrol on and off": [
        _loop(CONDUCTOR),
        lambda g: setattr(g.loops[CONDUCTOR], "active", False),
    ],
    "item gone quiet": [_later(seconds=wl.DEFAULT_STALE_WINDOW_SECS + 60)],
    "remote worker pulled": [lambda g: _store_peer(g, running=False)],
    "remote worker not pulled for long": [_later(seconds=wl.REMOTE_PULL_FRESH_SECS + 60)],
    "closed item asked to work again": [
        lambda g: _rewrite(wl.binding_path(TWICE), item_id=g.items["first"]),
        _set(TWICE, running=False),
        # Nobody asks a resting worker what it is bound to, so this shows with its turn.
        lambda g: (wl.binding_path(TWICE).unlink(), _set(TWICE, running=True)(g)),
    ],
    "record saved in an editor": [lambda g: _rewrite(g.record("asked"), title="renamed")],
    "event log saved in an editor": [_an_editor_adds_to_an_event_log],
    "goal saved in an editor": [
        lambda g: _rewrite(wl.conductor_dir(CONDUCTOR) / "conductor.json", goal="typed by hand")
    ],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", CHANGES)
async def test_a_change_shows_as_a_fresh_build_shows_it(gateway, builds, change):
    shown = (await gateway.get()).body
    for step in [*CHANGES[change], None]:
        builds.clear()
        assert (await gateway.get()).body == shown
        assert builds == [], "the board was not kept, so the next step proves nothing"
        if step:
            step(gateway)
            before, shown = shown, (await gateway.get()).body
            assert shown == (await gateway.fresh()).body
            assert shown != before, "the step changed nothing the page shows"


#: A reader of the store, and a write of what it has just read.
READ_THEN_WRITTEN = {
    "read_conductor": "goal saved in an editor",
    "list_work_items": "record saved in an editor",
    "read_events": "event log saved in an editor",
    "read_undelivered": "lost report",
    "remote_liveness_map": "remote worker pulled",
    "read_binding": "closed item asked to work again",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("read", READ_THEN_WRITTEN)
async def test_a_write_right_after_its_read_shows_on_the_next_request(gateway, monkeypatch, read):
    """The build's answer is the old board then, which may go out once only."""
    real = getattr(wl, read)
    left = [CHANGES[READ_THEN_WRITTEN[read]][0]]

    def about_it(args: tuple[Any, ...]) -> bool:
        if read not in ("read_events", "read_undelivered"):
            return True
        return getattr(args[1], "item_id", args[1]) == gateway.items["asked"]

    def reading(*args, **how):
        seen = real(*args, **how)
        if left and about_it(args):
            left.pop()(gateway)
        return seen

    with monkeypatch.context() as patch:
        patch.setattr(wl, read, reading)
        sent = await gateway.get()
    assert not left, "the build never read it"
    shown = await gateway.get()
    assert shown.body == (await gateway.fresh()).body != sent.body


#: The file or folder that cannot be read for a moment.
HELD: dict[str, Callable[[Gateway], Path]] = {
    "an item": lambda g: g.record("asked"),
    "its events": lambda g: g.record("asked", ".jsonl"),
    "the items": lambda g: wl.items_dir(CONDUCTOR),
    "a lost report": lambda g: wl.undelivered_path(WORKER),
    "a binding": lambda g: wl.binding_path(TWICE),
}
#: A read of the store, and the function that says where the file or folder it reads is.
PLACED = {"list_work_items": "items_dir", "read_undelivered": "undelivered_path"}


@contextmanager
def _placeless(monkeypatch: pytest.MonkeyPatch, read: str) -> Iterator[list[str]]:
    """Until the block ends *read* cannot find out where to read; every other read can."""
    real = getattr(wl, read)
    refused: list[str] = []

    def nowhere(key: str) -> Path:
        refused.append(key)
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    def reading(*args, **how):
        with monkeypatch.context() as inner:
            inner.setattr(wl, PLACED[read], nowhere)
            return real(*args, **how)

    with monkeypatch.context() as patch:
        patch.setattr(wl, read, reading)
        yield refused


@pytest.mark.asyncio
@pytest.mark.parametrize("what", [*HELD, *PLACED])
async def test_what_could_not_be_read_for_a_moment_is_on_the_next_board(gateway, monkeypatch, what):
    """Nothing about the file changes when it can be read again, so no stamp would say so."""
    CHANGES["lost report"][0](gateway)
    CHANGES["record saved in an editor"][0](gateway)  # the store keeps no reading of it
    if what == "a binding":
        CHANGES["closed item asked to work again"][0](gateway)
    if what in PLACED:
        failing = _placeless(monkeypatch, what)
    else:
        failing = unreadable(monkeypatch, HELD[what](gateway))
    with failing as refused:
        short = await gateway.get()
    assert refused and short.status == 200
    whole = await gateway.get()
    assert whole.body == (await gateway.fresh()).body != short.body


@pytest.mark.asyncio
async def test_one_board_s_change_leaves_another_kept(gateway, builds):
    wl.ensure_conductor(OTHER, goal="something else")
    gateway.item("theirs", OTHER)
    mine, theirs = await gateway.get(), await gateway.get(conductor=OTHER)
    gateway.report("asked", "progress", "half of it is done")
    builds.clear()
    assert (await gateway.get(conductor=OTHER)).body == theirs.body
    assert (await gateway.get()).body != mine.body
    assert builds == [CONDUCTOR]


# ── who may read it, and what is written down about it ─────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("who", [{"user": "someone-else"}, {"app": "an-app"}, {"user": ""}])
async def test_a_kept_board_is_no_answer_for_anyone_but_the_owner(gateway, builds, who):
    held = await gateway.get()
    builds.clear()
    refused = await gateway.get(**who)
    with_its_etag = await gateway.get(**who, etag=held.headers["ETag"])
    assert refused.status == with_its_etag.status == 403
    assert b"drive the fleet" not in refused.body + with_its_etag.body
    assert builds == []
    assert (await gateway.get()).body == held.body


@pytest.mark.asyncio
async def test_the_owner_s_wake_ref_is_not_on_the_board(gateway, builds):
    shown = await gateway.get()
    _rewrite(gateway.record("asked"), wake_ref="a")
    again = await gateway.get()
    assert builds == [CONDUCTOR] * 2
    assert again.body == shown.body


@pytest.mark.asyncio
async def test_each_read_of_a_kept_board_is_written_to_the_audit_log(gateway, monkeypatch):
    lines: list[tuple[Any, ...]] = []
    monkeypatch.setattr(board, "_audit", lambda *args, **kw: lines.append((*args, kw)))
    for _ in range(3):
        assert (await gateway.get()).status == 200
    assert (
        lines
        == [(OWNER, "crew_board_read", "ok", {"resources": f"conductor={CONDUCTOR} items=5"})] * 3
    )


@pytest.mark.asyncio
async def test_a_refusal_is_never_kept_and_each_one_is_written_down(gateway, monkeypatch):
    shown = await gateway.get()
    denied: list[tuple[Any, ...]] = []
    monkeypatch.setattr(routes, "_audit", lambda *args, **kw: denied.append((*args, kw)))
    wl.mark_cache_dirty(CONDUCTOR, "an undo failed")
    for _ in range(2):
        refused = await gateway.get()
        assert refused.status == 409
        assert json.loads(refused.body)["code"] == wl.CODE_CACHE_DIRTY
    assert (
        denied
        == [
            (OWNER, "work_ledger_board", "denied", {"error": wl.CODE_CACHE_DIRTY}),
        ]
        * 2
    )
    wl.clear_cache_dirty(CONDUCTOR)
    assert (await gateway.get()).body == shown.body


@pytest.mark.asyncio
async def test_a_board_that_is_gone_is_not_shown_from_the_kept_answer(gateway):
    assert (await gateway.get()).status == 200
    (wl.conductor_dir(CONDUCTOR) / "conductor.json").unlink()
    gone = await gateway.get()
    assert gone.status == 404
    assert json.loads(gone.body)["code"] == wl.CODE_NO_LEDGER


@pytest.mark.asyncio
async def test_a_board_masked_while_the_edition_s_rules_failed_is_built_again(
    gateway, builds, monkeypatch
):
    failing = edition_hiding(monkeypatch, "the fleet")
    assert b"drive the fleet" in (await gateway.get()).body
    failing.clear()
    for _ in range(2):
        assert b"drive [HIDDEN]" in (await gateway.get()).body
    assert builds == [CONDUCTOR] * 2


# ── what the conductor and the gateway wrote to its crew log ───────────────


@pytest.fixture
def crew_log(monkeypatch) -> Iterator[CrewLog]:
    """The conductor's own crew log, folded by nobody yet."""

    def forget():
        crew_log_emit.reset_caches()
        crew_log_eager.stop_for_tests()
        projection.forget_slot_folds()

    monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    monkeypatch.setattr(crew_log_eager, "note_commit", lambda *a, **k: None)
    forget()
    log = CrewLog.create(lg.KIND_SESSION, "acp-1", owner="o", agent="a", slot=CONDUCTOR)
    yield log
    log.release_ownership()
    forget()


async def _write(log: CrewLog, kind: str, data: dict[str, Any]) -> None:
    """Append one entry on a worker thread: there an append waits for the log's lock, which
    a fold that a board read left running takes for a moment. On the loop's thread it raises."""
    await asyncio.to_thread(log.append_many, [{"type": kind, "data": data}], src="gateway")


async def _offer(log: CrewLog, asks: dict[str, Any], field: str = "asks") -> None:
    data = {"field": field, "type": "object", "value": {"v": asks}}
    await _write(log, "dashboard/agentic_value", data)


@pytest.mark.asyncio
async def test_the_conductor_s_offered_answers_and_pull_requests_follow_its_log(
    gateway, builds, crew_log
):
    asked, spare = gateway.items["asked"], gateway.items["spare"]
    projection.read_slot_projection(CONDUCTOR, "objects")  # warm, as its prime leaves it
    assert json.loads((await gateway.get()).body)["asks"] == {}

    await _offer(crew_log, {asked: {"options": ["the first", "the second"]}})
    shown = await gateway.get()
    assert json.loads(shown.body)["asks"] == {asked: ["the first", "the second"]}
    assert shown.body == (await gateway.fresh()).body

    seen = {"producer": "warm_brief", "kind": "github_pull_request", "target": PR_URL}
    data = {**seen, "fingerprint": "f", "facts": {"state": "open"}, "observed_at": 5.0}
    await _write(crew_log, "object/observed", data)
    shown = await gateway.get()
    assert json.loads(shown.body)["pr_facts"][spare]["label"] == "acme/w#7"
    assert shown.body == (await gateway.fresh()).body

    # A line that is not on the page moves the log and both folds, not the board.
    builds.clear()
    await _offer(crew_log, {"a": 1}, field="something_else")
    assert (await gateway.get()).body == shown.body
    assert builds == []


@pytest.mark.asyncio
async def test_offered_answers_written_in_another_order_are_sent_in_that_order(gateway, crew_log):
    rows = [(gateway.items[title], {"options": [title]}) for title in ("asked", "spare")]
    await _offer(crew_log, dict(rows))
    before = await gateway.get()
    await _offer(crew_log, dict(reversed(rows)))
    after = await gateway.get()
    assert after.body == (await gateway.fresh()).body != before.body


# ── what an unchanged board costs ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_unchanged_board_opens_no_file_and_takes_one_thread_hop(
    gateway, tmp_path, monkeypatch
):
    for n in range(20):
        gateway.item(f"more {n}")
        gateway.act("bind", f"more {n}", worker_session_key=f"chat-{n + 20}-worker")
        gateway.report(f"more {n}", "progress")
    for n in range(10):
        gateway.act("close", f"more {n}", state="abandoned")
    items = len(gateway.items)
    etag = (await gateway.get()).headers["ETag"]
    calls, hops = DiskCalls(monkeypatch, tmp_path), ThreadHops(monkeypatch)
    with calls.counted() as made, hops.counted() as hopped:
        assert (await gateway.get(etag=etag)).status == 304
    assert made["opens"] == 0
    # The folder of crew logs, once for each of the two folds the board shows a part of.
    assert made["listings"] <= 2
    # A record and an event log per item, an undelivered call per open item, and the few
    # files a board has once.
    assert made["stats"] <= 3 * items + 25
    assert len(hopped) == 1

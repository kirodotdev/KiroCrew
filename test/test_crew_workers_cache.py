"""The Crew worker list keeps what only the session tree or a ledger write moves.

``GET /api/chat/slots/{root}/crew-workers`` reads, per root, the closed workers (a walk
of the session tree), their saved titles and every crew member's ledger store. Those are
kept and read again only when the tree object, the live keys or a store's change mark
moved; the live rows are read fresh on every call. These tests drive the real handler
with a real work-ledger store and count the reads.
"""

from __future__ import annotations

import gc
import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import crew_mode
from kiro_crew import work_ledger as wl
from kiro_crew.crew_log.session_tree import TreeNode
from kiro_crew.dashboard.handlers import crew_workers


def _yielding(serialize):
    """The state's ``serialize_slots_yielding`` over a stub's synchronous rows."""

    async def serialize_slots_yielding(**kwargs):
        return serialize(**kwargs)

    return serialize_slots_yielding


class _Tree:
    """A seeded session tree whose ``nodes()`` object is replaced when it changes."""

    seeded_for_current_store = True

    def __init__(self, edges: dict[str, str | None]) -> None:
        #: Slot -> its creation time; a slot not named has no creation record.
        self.born: dict[str, int] = {}
        self.set(edges)

    def set(self, edges: dict[str, str | None]) -> None:
        self._nodes = {slot: TreeNode(slot, parent, False) for slot, parent in edges.items()}

    def nodes(self) -> dict[str, TreeNode]:
        return self._nodes

    def created(self, *, copy: bool = True) -> dict[str, tuple[str, int]]:
        return {
            slot: (str(node.parent_slot), self.born[slot])
            for slot, node in self._nodes.items()
            if node.parent_slot and slot in self.born
        }


class _Log:
    """Saved session metadata, counting the reads."""

    def __init__(self, titles: dict[str, str]) -> None:
        self.titles = titles
        self.reads: list[str] = []

    def get_metadata(self, key: str) -> dict[str, str]:
        self.reads.append(key)
        slot = key.removeprefix("dashboard:")
        return {"title": self.titles.get(slot, ""), "agent": "kirocrew-worker"}

    def get_metadata_status(self, key: str) -> tuple[dict[str, str], bool]:
        return self.get_metadata(key), True


def _row(key: str, **over: Any) -> dict[str, Any]:
    return {"key": key, "agent": "kirocrew-worker", "title": key, "running": False, **over}


class _World:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from kiro_crew.crew_log import session_tree_projection

        self.rows = [_row("root", agent="kirocrew-conductor"), _row("w1", created_by="root")]
        self.tree = _Tree({"root": None, "w1": "root", "c1": "root", "c2": "c1"})
        self.log = _Log({"c1": "Closed one", "c2": "Closed two"})
        self.ledger_reads: list[str] = []
        self.walks = 0
        monkeypatch.setattr(session_tree_projection, "projection", lambda: self.tree)
        monkeypatch.setattr(
            crew_mode,
            "persisted_parents",
            lambda: {s: n.parent_slot for s, n in self.tree.nodes().items() if n.parent_slot},
        )
        walk, read = crew_workers._closed_workers, crew_workers._ledger_items

        def _walk(root: str, live: set[str]) -> list[str]:
            self.walks += 1
            return walk(root, live)

        def _read(key: str) -> dict[str, crew_workers.LedgerFacts]:
            self.ledger_reads.append(key)
            return read(key)

        async def _allow(*_a: Any, **_k: Any) -> None:
            return None

        monkeypatch.setattr(crew_workers, "_closed_workers", _walk)
        monkeypatch.setattr(crew_workers, "_ledger_items", _read)
        monkeypatch.setattr(crew_workers, "_deny_app_caller", _allow)
        monkeypatch.setattr(crew_workers, "require_owner_dashboard_request", _allow)

    def _state(self) -> Any:
        def serialize_slots(**_k: Any) -> list[dict[str, Any]]:
            out = [dict(r) for r in self.rows]
            crew_mode.stamp_rows(out)
            return out

        return SimpleNamespace(
            serialize_slots=serialize_slots,
            serialize_slots_yielding=_yielding(serialize_slots),
            get_slot=lambda key: None,
            conversation_log=self.log,
        )

    async def respond(
        self, headers: dict[str, str] | None = None, path: str = "/x"
    ) -> web.Response:
        app = web.Application()
        app["state"] = self._state()
        req = make_mocked_request(
            "GET", path, headers=headers, app=app, match_info={"slot": "root"}
        )
        return await crew_workers.api_crew_workers(req)

    async def read(self) -> dict[str, dict[str, Any]]:
        resp = await self.respond()
        assert resp.status == 200, resp.text
        return {w["key"]: w for w in json.loads(resp.text)["workers"]}

    def reset_counts(self) -> None:
        self.ledger_reads.clear()
        self.log.reads.clear()
        self.walks = 0


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> _World:
    return _World(monkeypatch)


@pytest.mark.asyncio
async def test_an_unchanged_world_is_answered_without_a_read(world: _World) -> None:
    first = await world.read()
    assert set(first) == {"w1", "c1", "c2"}
    assert first["c1"]["title"] == "Closed one"
    assert first["c2"]["dispatched_by"] == "c1"
    assert world.walks == 1 and world.ledger_reads and world.log.reads
    world.reset_counts()
    again = await world.read()
    assert again == first
    assert (world.walks, world.ledger_reads, world.log.reads) == (0, [], [])


@pytest.mark.asyncio
async def test_every_worker_row_carries_its_creation_time(world: _World) -> None:
    world.tree.born.update({"w1": 300, "c1": 100, "c2": 200})
    out = await world.read()
    # A live and a closed worker alike, from the session tree's creation records.
    assert {key: row["created_at"] for key, row in out.items()} == {"w1": 300, "c1": 100, "c2": 200}


@pytest.mark.asyncio
async def test_a_worker_with_no_creation_record_is_sent_created_at_zero(world: _World) -> None:
    world.tree.born.update({"c1": 100})
    out = await world.read()
    assert out["c1"]["created_at"] == 100
    assert out["w1"]["created_at"] == 0
    assert out["c2"]["created_at"] == 0


@pytest.mark.asyncio
async def test_a_tree_change_reads_only_the_new_closed_worker(world: _World) -> None:
    await world.read()
    world.reset_counts()
    world.log.titles["c3"] = "Closed three"
    world.tree.set({"root": None, "w1": "root", "c1": "root", "c2": "c1", "c3": "w1"})
    out = await world.read()
    assert out["c3"]["title"] == "Closed three"
    assert out["c3"]["dispatched_by"] == "w1"
    assert world.walks == 1
    assert world.log.reads == ["dashboard:c3"]
    assert world.ledger_reads == ["c3"]


@pytest.mark.asyncio
async def test_a_ledger_write_shows_on_the_next_read(world: _World) -> None:
    wl.ensure_conductor("root")
    wl.create_bound_item(
        "root",
        "it_0000c001",
        title="Port the pages",
        acceptance={},
        decision="",
        worker_session_key="w1",
    )
    assert (await world.read())["w1"]["summary"] == "Port the pages"
    world.reset_counts()
    wl.apply_worker_report("root", "it_0000c001", status="progress", summary="Half the pages")
    out = await world.read()
    assert out["w1"]["summary"] == "Half the pages"
    assert out["w1"]["ledger_item"] == "it_0000c001"
    # Only the store that was written is read again.
    assert world.ledger_reads == ["root"]
    assert (world.walks, world.log.reads) == (0, [])


@pytest.mark.asyncio
async def test_a_live_status_change_shows_without_a_cached_read(world: _World) -> None:
    assert (await world.read())["w1"]["status"] == crew_workers.STATUS_IDLE
    world.reset_counts()
    world.rows[1]["running"] = True
    world.rows[1]["title"] = "Renamed live"
    out = await world.read()
    assert out["w1"]["status"] == crew_workers.STATUS_WORKING
    assert out["w1"]["title"] == "Renamed live"
    assert (world.walks, world.ledger_reads, world.log.reads) == (0, [], [])


@pytest.mark.asyncio
async def test_a_worker_seen_live_reads_its_title_again_once_closed(world: _World) -> None:
    await world.read()
    world.rows.append(_row("c1", created_by="root", title="Reopened"))
    assert (await world.read())["c1"]["status"] != crew_workers.STATUS_CLOSED
    world.rows.pop()
    world.log.titles["c1"] = "Renamed after reopen"
    assert (await world.read())["c1"]["title"] == "Renamed after reopen"


@pytest.mark.asyncio
async def test_a_kept_answer_older_than_the_bound_is_read_again(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    wl.ensure_conductor("root")
    await world.read()
    world.reset_counts()
    # A negative bound makes every kept answer already too old: no clock is waited on.
    monkeypatch.setattr(crew_workers, "CACHE_MAX_AGE_SECS", -1.0)  # flake-ok: no clock wait
    await world.read()
    # Only the root owns a store; a member without one costs a stat (next test).
    assert world.walks == 1 and world.log.reads and world.ledger_reads == ["root"]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The handler's monotonic clock, moved by hand: no test waits on a real one."""
    now = [1000.0]
    monkeypatch.setattr(crew_workers, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


def _bind(board: str, item_id: str, title: str, worker: str) -> None:
    wl.ensure_conductor(board)
    wl.create_bound_item(
        board, item_id, title=title, acceptance={}, decision="", worker_session_key=worker
    )


@pytest.mark.asyncio
async def test_an_aged_member_without_a_store_is_checked_by_one_stat_not_read(
    world: _World, monkeypatch: pytest.MonkeyPatch, clock: list[float]
) -> None:
    first = await world.read()
    stats: list[str] = []
    present = crew_workers._store_present

    def counted(ledger: str) -> bool:
        stats.append(ledger)
        return present(ledger)

    monkeypatch.setattr(crew_workers, "_store_present", counted)
    world.reset_counts()
    clock[0] += crew_workers.CACHE_MAX_AGE_SECS + 1
    assert await world.read() == first
    assert world.ledger_reads == []
    assert sorted(stats) == ["c1", "c2", "root", "w1"]


@pytest.mark.asyncio
async def test_a_recap_reads_only_the_crew_boards_that_have_a_store(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recap's item lookup passes a member with no store on one stat; the item a
    sub-conductor's store binds is still found, and an off-board session still has none."""
    from kiro_crew.dashboard.handlers import crew_worker_recap, work_ledger_board

    closed = [f"c{i}" for i in range(3, 53)]
    world.tree.set(
        {"root": None, "w1": "root", "c1": "root", "c2": "c1", **dict.fromkeys(closed, "root")}
    )
    wl.ensure_conductor("root")
    _bind("c1", "it_0000c001", "Check the links", "c2")
    stores = ["c1", "root"]
    boards: list[str] = []
    task_records = work_ledger_board.task_records

    def counted(ledger: str, *a: Any, **k: Any) -> Any:
        boards.append(ledger)
        return task_records(ledger, *a, **k)

    monkeypatch.setattr(work_ledger_board, "task_records", counted)

    async def recap(worker: str) -> dict[str, Any]:
        app = web.Application()
        app["state"] = world._state()
        req = make_mocked_request(
            "GET", "/x", app=app, match_info={"slot": "root", "worker": worker}
        )
        resp = await crew_worker_recap.api_crew_worker_recap(req)
        assert resp.status == 200, resp.text
        return json.loads(resp.text)

    assert (await recap(closed[-1]))["ledger_item"] == ""
    assert sorted(boards) == stores
    boards.clear()
    assert (await recap("c2"))["ledger_item"] == "it_0000c001"
    assert sorted(boards) == stores


@pytest.mark.asyncio
async def test_a_member_store_another_process_creates_shows_once_the_bound_passes(
    world: _World, monkeypatch: pytest.MonkeyPatch, clock: list[float]
) -> None:
    assert (await world.read())["c2"]["summary"] == ""
    with monkeypatch.context() as elsewhere:
        # Another process's write moves no change mark here.
        elsewhere.setattr(wl, "_mark_changed", lambda _key: None)
        _bind("c1", "it_0000c004", "Check the links", "c2")
    clock[0] += crew_workers.CACHE_MAX_AGE_SECS - 1
    assert (await world.read())["c2"]["summary"] == ""
    clock[0] += 2
    assert (await world.read())["c2"]["summary"] == "Check the links"


@pytest.mark.asyncio
async def test_a_store_another_process_writes_shows_within_the_bound_of_its_own_read(
    world: _World, monkeypatch: pytest.MonkeyPatch, clock: list[float]
) -> None:
    _bind("c1", "it_0000c005", "Check the links", "c2")
    await world.read()
    clock[0] += 250
    wl.apply_worker_report("c1", "it_0000c005", status="progress", summary="Half the links")
    assert (await world.read())["c2"]["summary"] == "Half the links"
    with monkeypatch.context() as elsewhere:
        elsewhere.setattr(wl, "_mark_changed", lambda _key: None)
        wl.apply_worker_report("c1", "it_0000c005", status="progress", summary="All the links")
    # The root's entry ages out here, but c1 was read 51 s ago and is kept.
    clock[0] += 51
    assert (await world.read())["c2"]["summary"] == "Half the links"
    # 301 s after c1's own read: shown, though the replacing entry is only 250 s old.
    clock[0] += 250
    assert (await world.read())["c2"]["summary"] == "All the links"


def test_every_lock_hold_moves_its_stores_change_mark() -> None:
    wl.ensure_conductor("mark-board")
    before, newest = wl.change_mark("mark-board"), wl.last_change_mark()
    with wl.conductor_lock("mark-board"):
        pass
    after_conductor = wl.change_mark("mark-board")
    assert after_conductor > before and wl.last_change_mark() > newest
    wl.create_bound_item(
        "mark-board",
        "it_0000c002",
        title="t",
        acceptance={},
        decision="",
        worker_session_key="w9",
    )
    after_create = wl.change_mark("mark-board")
    with wl.item_lock("mark-board", "it_0000c002", create=False):
        pass
    assert wl.change_mark("mark-board") > after_create > after_conductor


def test_a_dropped_change_mark_never_answers_a_mark_kept_from_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wl, "CHANGE_MARKS_KEPT", 2)
    seen = wl.change_mark("drop-a")
    for key in ("drop-a", "drop-b", "drop-c"):
        wl._mark_changed(key)
    assert len(wl._change_marks) == 2
    # drop-a was written after `seen` was read, then dropped: it must not answer `seen`.
    assert wl.change_mark("drop-a") > seen
    assert wl.change_mark("drop-c") == wl.last_change_mark()


@pytest.mark.asyncio
async def test_a_root_past_the_budget_is_answered_in_full_and_not_kept(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(crew_workers, "CACHE_ROOT_SESSIONS", 1)
    first = await world.read()
    assert set(first) == {"w1", "c1", "c2"}
    entry = crew_workers._root_caches["root"]
    assert (entry.walk, entry.ledger, entry.boards, entry.titles) == (None, None, {}, {})
    world.reset_counts()
    assert await world.read() == first
    assert world.walks == 1 and world.ledger_reads and world.log.reads


@pytest.mark.asyncio
async def test_no_root_entry_holds_the_session_tree(world: _World) -> None:
    old = world.tree.nodes()
    await world.read()
    entry = crew_workers._root_caches["root"]
    assert entry.walk is not None and entry.walk[3] == {"c1": "root", "c2": "c1"}
    world.tree.set({"root": None, "w1": "root", "c1": "root", "c2": "c1", "c3": "c1"})
    await world.read()
    holders = [entry.__dict__, entry.walk, crew_workers._tree_seen]
    assert not any(any(r is h for h in holders) for r in gc.get_referrers(old))


@pytest.mark.asyncio
async def test_a_title_past_the_cap_is_answered_in_full_and_read_each_time(
    world: _World,
) -> None:
    long = "x" * (crew_workers.CACHE_TITLE_CHARS + 1)
    world.log.titles["c1"] = long
    assert (await world.read())["c1"]["title"] == long
    world.reset_counts()
    assert (await world.read())["c1"]["title"] == long
    assert world.log.reads == ["dashboard:c1"]


@pytest.mark.asyncio
async def test_a_store_that_left_the_crew_is_not_kept(world: _World) -> None:
    await world.read()
    entry = crew_workers._root_caches["root"]
    assert "c2" in entry.boards and "c2" in entry.titles
    world.tree.set({"root": None, "w1": "root", "c1": "root"})
    out = await world.read()
    assert "c2" not in out
    assert "c2" not in entry.boards and "c2" not in entry.titles


@pytest.mark.asyncio
async def test_an_unchanged_poll_is_a_304_and_any_shown_change_is_not(world: _World) -> None:
    first = await world.respond()
    tag = first.headers["ETag"]
    assert first.headers["Cache-Control"] == "private, no-cache"
    assert first.headers["Vary"] == "Accept-Encoding"
    same = await world.respond({"If-None-Match": tag})
    assert same.status == 304 and same.body is None and same.headers["ETag"] == tag
    assert same.headers["Vary"] == "Accept-Encoding"
    for field, value in (("title", "Renamed"), ("running", True)):
        world.rows[1][field] = value
        changed = await world.respond({"If-None-Match": tag})
        assert changed.status == 200 and changed.headers["ETag"] != tag
        tag = changed.headers["ETag"]
    world.log.titles["c1"] = "Closed one, renamed"
    world.tree.set({"root": None, "w1": "root", "c1": "root", "c2": "c1", "c3": "w1"})
    assert (await world.respond({"If-None-Match": tag})).status == 200


def _closed_crew(world: _World, monkeypatch: pytest.MonkeyPatch, n: int) -> list[str]:
    """*n* closed workers at the sizes measured on a long-lived root (a 21-character key, a
    53-character title, a 152-character task line on an accepted item), the last one
    created newest. The handler's own ``_ledger_items`` reads the ledger facts off the
    work items.
    Hex text, so gzip cannot fold the rows into each other as it does repeated words."""
    import hashlib

    def text(seed: str, size: int) -> str:
        out = ""
        while len(out) < size:
            out += hashlib.sha256((seed + out).encode()).hexdigest()
        return out[:size]

    keys = [f"chat-{1792540000 + i}-{i:05d}" for i in range(n)]
    world.tree.set({"root": None, "w1": "root", **{key: "root" for key in keys}})
    world.tree.born = {key: i for i, key in enumerate(keys)}
    world.log.titles.update({key: text("t" + key, 53) for key in keys})
    items = {
        key: wl.WorkItem(
            item_id=f"it_{i:05d}",
            title=f"Task {i}",
            summary=text("l" + key, 152),
            state="accepted",
            status="done",
        )
        for i, key in enumerate(keys)
    }
    monkeypatch.setattr(crew_workers, "_ledger_work_items", lambda root, remote=None: items)
    lines = crew_workers._ledger_items("root")
    monkeypatch.setattr(crew_workers, "_cached_crew_ledger_items", lambda *_a: lines)
    return keys


@pytest.mark.asyncio
async def test_a_3000_closed_worker_list_sends_the_newest_page_and_counts_the_rest(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import gzip

    def closed(resp: web.Response) -> tuple[list[str], Any]:
        answer = json.loads(resp.body)
        keys = [w["key"] for w in answer["workers"] if w["status"] == "closed"]
        return keys, answer.get("closed_omitted")

    keys = _closed_crew(world, monkeypatch, 3000)
    newest = keys[::-1]
    plain = await world.respond()
    assert plain.status == 200 and "Content-Encoding" not in plain.headers
    zipped = await world.respond({"Accept-Encoding": "gzip, br"})
    assert zipped.headers["Content-Encoding"] == "gzip"
    assert zipped.headers["ETag"] == plain.headers["ETag"]
    assert len(zipped.body) < 100_000
    assert json.loads(gzip.decompress(zipped.body)) == json.loads(plain.body)
    page = crew_workers.CLOSED_WORKERS_PAGE
    assert closed(plain) == (newest[:page], 3000 - page)
    refused = await world.respond({"Accept-Encoding": "gzip;q=0"})
    assert "Content-Encoding" not in refused.headers
    # Older closed workers come a page at a time, and an unchanged page is a 304.
    older = await world.respond(path=f"/x?closed_limit={2 * page}")
    assert closed(older) == (newest[: 2 * page], 3000 - 2 * page)
    for path, resp in (("/x", plain), (f"/x?closed_limit={2 * page}", older)):
        same = await world.respond({"If-None-Match": resp.headers["ETag"]}, path=path)
        assert same.status == 304 and same.body is None
    assert closed(await world.respond(path="/x?closed_limit=3000")) == (newest, None)
    for bad in ("-1", "many"):
        assert (await world.respond(path=f"/x?closed_limit={bad}")).status == 400
    # Twice the closed workers, the same plain size: the answer does not grow with them.
    _closed_crew(world, monkeypatch, 6000)
    assert len((await world.respond()).body) == len(plain.body)


@pytest.mark.asyncio
async def test_a_closed_lead_and_an_open_item_stay_listed_however_old(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A live worker and the newest closed one each sit under a lead older than the
    # page, and two old closed workers' ledger items are still open, one with a done
    # report awaiting acceptance: a page of one lists all of them, and only the
    # worker whose item was accepted is left out. The handler's own `_ledger_items`
    # reads the facts off the work items, so the item's state is what decides.
    world.rows[1]["created_by"] = "lead"
    edges = {"root": None, "w1": "lead", "lead": "root", "old": "root", "told": "root"}
    world.tree.set({**edges, "mid": "root", "top": "root", "new": "top"})
    world.tree.born = {"lead": 1, "old": 2, "told": 3, "top": 4, "mid": 5, "new": 6}
    items = {
        "old": wl.WorkItem(item_id="it_old", title="Still open", state="open"),
        "told": wl.WorkItem(
            item_id="it_told", title="Told", summary="Reported done", status="done", state="open"
        ),
        "mid": wl.WorkItem(
            item_id="it_mid", title="Mid", summary="Accepted", status="done", state="accepted"
        ),
    }
    monkeypatch.setattr(crew_workers, "_ledger_work_items", lambda root, remote=None: items)
    facts = crew_workers._ledger_items("root")
    monkeypatch.setattr(crew_workers, "_cached_crew_ledger_items", lambda *_a: facts)
    answer = json.loads((await world.respond(path="/x?closed_limit=1")).body)
    rows = {w["key"]: w for w in answer["workers"]}
    assert rows["w1"]["status"] != "closed" and rows["w1"]["dispatched_by"] == "lead"
    closed = [k for k, w in rows.items() if w["status"] == "closed"]
    assert closed == ["new", "top", "told", "old", "lead"] and answer["closed_omitted"] == 1


@pytest.mark.parametrize(
    ("accept", "gzipped"),
    [
        ("*;q=1, gzip;q=0", False),
        ("gzip;q=0, *;q=1", False),
        ("*", True),
        ("gzip;q=0.5", True),
        ("identity", False),
        ("gzip;q=0.000", False),
        ("gzip;q=abc", False),
        ("gzip;q=", False),
        ("x-gzip", True),
        ("", False),
    ],
)
def test_accept_encoding_gzip_follows_the_explicit_weight(accept: str, gzipped: bool) -> None:
    from kiro_crew.dashboard.conditional_get import _accepts_gzip

    req = make_mocked_request("GET", "/x", headers={"Accept-Encoding": accept})
    assert _accepts_gzip(req) is gzipped

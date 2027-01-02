"""A conductor's own tools at fleet size: the board summary, the one-item verify read,
settle, batch dispatch and the wake gate's rate file.

Each test fails on the build before these tools (``summary=true`` and ``items`` are
refused as unknown fields there, ``accept_eval`` read every tail, and the rate file
was ignored past 256,000 bytes).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_work_ledger_tools import (  # noqa: F401 - the autouse fixtures ride along
    _SLOTS,
    CONDUCTOR_A,
    _clean_slots,
    _dispatched,
    _isolated_home,
    _open_route,
    _record,
    _req,
)

from kiro_crew import ledger_wake, mcp_work, mcp_work_eval, work_board_summary
from kiro_crew import work_ledger as wl
from kiro_crew import work_verify
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as batch_fabric
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.mcp_reply_limit import KAS_ANSWER_LIMIT, REPLY_LIMIT_ENV
from kiro_crew.platform_compat import symlink_or_junction
from kiro_crew.testing.wait import default_timeout
from kiro_crew.work_vocab import verdict_after_report

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: More rows than a compact read can carry under its budget (about 120).
BOARD = 300


@pytest.fixture(autouse=True)
def _lifted(_floor_monkeypatch: pytest.MonkeyPatch, _clean_slots: None) -> None:  # noqa: F811
    from kiro_crew import limits_off

    # A gateway whose chats share: the open-item cap is lifted.
    _floor_monkeypatch.setattr(limits_off, "_shares", lambda: True)
    # A settle's append is swallowed, as ``_open_route`` swallows one write's.
    _floor_monkeypatch.setattr(batch_fabric, "on_work_recorded_together", lambda unit, rows: True)
    # The conductor's own tab is open, so no item reads orphaned.
    _dispatched(CONDUCTOR_A, "")


def _board(n: int = BOARD) -> list[str]:
    """*n* bound items through the store: a status mix like a busy round."""
    wl.ensure_conductor(CONDUCTOR_A, goal="fleet")
    ids: list[str] = []
    for index in range(n):
        item = wl.apply_conductor_action(
            CONDUCTOR_A, "create", title=f"item {index}", acceptance={"kind": "human_approval"}
        )["item"]
        worker = f"chat-w{index}"
        _dispatched(worker, CONDUCTOR_A)
        wl.apply_conductor_action(
            CONDUCTOR_A, "bind", item_id=item.item_id, worker_session_key=worker
        )
        status = ("progress", "done", "question", "blocked", None)[index % 5]
        if status:
            wl.apply_worker_report(
                CONDUCTOR_A, item.item_id, status=status, summary=f"{status} " + "x" * 400
            )
        ids.append(item.item_id)
    return ids


async def _read(query: str) -> dict[str, Any]:
    resp = await routes.api_work_ledger_get(_req("GET", f"/api/work-ledger{query}", sk=CONDUCTOR_A))
    assert resp.status == 200, resp.text
    return json.loads(resp.text)


@pytest.mark.asyncio
async def test_the_summary_counts_every_item_and_fits_where_the_compact_read_is_cut():
    """300 items: the compact read drops most rows; the summary counts all of them
    and lists every item that needs the conductor, a page at a time."""
    ids = _board()
    compact = json.loads(mcp_work.fit_ledger(await _read("?compact=true")))
    assert compact["truncated"] and len(compact["items"]) < BOARD

    page = await _read("?summary=true")
    text = work_board_summary.fit_summary(page)
    assert len(text) <= mcp_work._READ_BUDGET_CHARS
    counts = page["counts"]
    assert counts["items"] == BOARD == sum(counts["state"].values())
    assert counts["open_status"] == {
        "progress": 60,
        "done": 60,
        "question": 60,
        "blocked": 60,
        "none": 60,
    }
    # question, blocked and done need the conductor; an unreported idle worker is silent.
    assert page["needs_you_total"] == 240, (page["counts"], page["reconcile"])
    assert counts["needs_you"] == {"question": 60, "blocked": 60, "silent": 60, "done": 60}
    reconcile = page["reconcile"]
    assert reconcile["balanced"] and reconcile["created_total"] == BOARD
    assert reconcile["open_working"] + reconcile["open_needs_you"] == BOARD
    assert reconcile["open_silent"] == 60

    seen: list[str] = []
    after = ""
    while True:
        query = "?summary=true&limit=100" + (f"&after={after}" if after else "")
        page = await _read(query)
        seen += [row["item_id"] for row in page["needs_you"]]
        after = page["next_after"]
        if not after:
            break
    assert len(seen) == len(set(seen)) == 240
    assert set(seen) <= set(ids)
    # Questions come first.
    first = (await _read("?summary=true&limit=1"))["needs_you"][0]
    assert first["needs"][0] == "question"


@pytest.mark.asyncio
async def test_a_person_steer_newer_than_the_last_decision_is_listed():
    ids = _board(5)
    wl.apply_person_steer(CONDUCTOR_A, ids[0], "use the other API")
    page = await _read("?summary=true")
    row = next(r for r in page["needs_you"] if r["item_id"] == ids[0])
    assert "steer" in row["needs"]
    wl.apply_conductor_action(CONDUCTOR_A, "decide", item_id=ids[0], decision="ok, switching")
    page = await _read("?summary=true")
    assert all("steer" not in r["needs"] for r in page["needs_you"])


@pytest.mark.asyncio
async def test_an_open_item_with_no_worker_is_counted_unbound_unless_its_start_is_queued():
    wl.ensure_conductor(CONDUCTOR_A, goal="fleet")
    item = wl.apply_conductor_action(
        CONDUCTOR_A, "create", title="never bound", acceptance={"kind": "human_approval"}
    )["item"]
    page = await _read("?summary=true")
    assert page["reconcile"]["unbound_ids"] == [item.item_id]
    batch.STARTS.add(CONDUCTOR_A, [item.item_id])
    try:
        page = await _read("?summary=true")
        assert page["reconcile"]["open_starting"] == 1, page
        assert page["needs_you_total"] == 0
    finally:
        batch.STARTS.done(CONDUCTOR_A, item.item_id)


def test_a_summary_page_too_long_moves_its_cursor_back_instead_of_dropping_rows():
    rows = [
        {
            "item_id": f"it_{i:08x}",
            "state": "open",
            "status": "question",
            "worker_session_key": "w",
            "summary": "x" * 500,
        }
        for i in range(200)
    ]
    doc = work_board_summary.build(rows, {}, limit=200)
    fitted = json.loads(work_board_summary.fit_summary(doc, budget=20_000))
    kept = fitted["needs_you"]
    assert 0 < len(kept) < 200
    assert fitted["next_after"] == work_board_summary.cursor_of(kept[-1])
    rest = work_board_summary.build(rows, {}, limit=200, after=fitted["next_after"])
    assert rest["needs_you"][0]["item_id"] == rows[len(kept)]["item_id"]


def test_a_one_item_verify_reads_one_item_without_event_tails(monkeypatch):
    from kiro_crew import mcp_core

    reads: list[str] = []
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "chat-conductor")
    monkeypatch.setattr(
        mcp_work,
        "_get",
        lambda path, **_: reads.append(path) or {"items": [], "accept_batch": {"items": []}},
    )
    mcp_work._call_tool_inner("accept_eval", {"item_id": "it_0000abcd"})
    assert reads == ["/api/work-ledger?events=0&item_id=it_0000abcd"]


def _settle_board(tmp_path, n: int | None = None) -> dict[str, Any]:
    """Three items (a pass, a fail, a ruled fail), or *n* that pass."""
    done = tmp_path / "exists.txt"
    done.write_text("ok")
    rows = []
    batch_items = []
    cases = [
        (str(done), None),
        (str(tmp_path / "missing.txt"), None),
        (str(tmp_path / "missing.txt"), "fail"),
    ]
    for index, (path, verdict) in enumerate(cases if n is None else [(str(done), None)] * n):
        item_id = f"it_{index:08d}"
        rows.append(
            {
                "item_id": item_id,
                "state": "open",
                "status": "done",
                "verdict": verdict,
                "fails": 1 if verdict else 0,
                "worker_session_key": f"w{index}",
                "acceptance": {"kind": "file", "path": path},
                "summary": "did it",
            }
        )
        batch_items.append(
            {"id": item_id, "accept": {"kind": "file", "path": path}, "status": "done"}
        )
    return {"items": rows, "accept_batch": {"items": batch_items}}


def test_settle_closes_a_pass_records_a_fail_and_leaves_an_unreported_fail_alone(tmp_path):
    from kiro_crew.mcp_shared_calls import drive_deferred

    posted: list[dict[str, Any]] = []
    board = _settle_board(tmp_path)
    call = mcp_work_eval.LedgerEval(
        board,
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=mcp_work_eval.evaluate_with(mcp_work._skill_script("accept_eval")),
        finish=lambda doc, board: json.dumps(doc),
        settle=True,
        close_workers=True,
        record=lambda body: posted.append(body) or {"ok": True},
        render=lambda doc: json.dumps(doc),
        reported_since_fail=lambda item_id: False,
    )
    answer = json.loads(drive_deferred(call))
    bars = [{"acceptance": entry["accept"]} for entry in board["accept_batch"]["items"]]
    assert posted == [
        {
            "action": "settle",
            "items": [
                {"item_id": "it_00000000", "verdict": "pass", **bars[0]},
                {"item_id": "it_00000001", "verdict": "fail", "fails": 1, **bars[1]},
            ],
            "close_workers": True,
        },
    ]
    assert answer["settled"] == {"accepted": 1, "fail": 1}
    assert [row["id"] for row in answer["not_settled"]] == ["it_00000001"]
    assert answer["skipped"][0]["id"] == "it_00000002"


def test_a_long_evaluation_stops_at_its_budget_and_names_what_it_left(tmp_path, monkeypatch):
    from kiro_crew.mcp_shared_calls import drive_deferred

    now = [0.0]

    def _slow(entry):
        now[0] += mcp_work_eval.CALL_BUDGET_SECS / 2 + 1
        return {"id": entry["id"], "verdict": "pending", "evidence": "still running"}

    # Three unjudged items: a ruled fail is named under ``skipped``, not evaluated.
    call = mcp_work_eval.LedgerEval(
        _settle_board(tmp_path, n=3),
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=_slow,
        finish=lambda doc, board: json.dumps(doc),
        clock=lambda: now[0],
    )
    answer = json.loads(drive_deferred(call))
    assert len(answer["results"]) == 2
    assert answer["not_evaluated"] == ["it_00000002"]


@pytest.mark.parametrize("done", [1000, 4000])
def test_a_settle_of_thousands_answers_inside_the_callers_wait_and_says_whats_left(tmp_path, done):
    """1 conductor and 1000 workers: four settle calls ran past the ~300 s the caller waits
    ("fetch failed") while the server went on settling. Each call now answers well
    inside that wait with the count left, and calls again settle every item once,
    each through the evaluator (no item closed without its verdict)."""
    from kiro_crew.mcp_shared_calls import drive_deferred

    caller_wait = 300.0
    now = [0.0]
    board = _settle_board(tmp_path, n=done)
    verdicts: dict[str, int] = {}
    closed: list[str] = []

    def _evaluate(entry):
        now[0] += 0.05  # the file check
        return {"id": entry["id"], "verdict": "pass", "evidence": "ok"}

    def _record(body):
        assert body["action"] == "settle" and len(body["items"]) <= mcp_work_eval.SETTLE_ROWS
        for row in body["items"]:
            now[0] += 0.01  # the two writes of one item in the store
            verdicts[row["item_id"]] = verdicts.get(row["item_id"], 0) + 1
            closed.append(row["item_id"])
        return {"ok": True}

    calls = 0
    while True:
        open_board = {
            "items": [r for r in board["items"] if r["item_id"] not in set(closed)],
            "accept_batch": {
                "items": [e for e in board["accept_batch"]["items"] if e["id"] not in set(closed)]
            },
        }
        start = now[0]
        call = mcp_work_eval.LedgerEval(
            open_board,
            None,
            screen=lambda entry: (entry, None),
            evaluate_one=_evaluate,
            finish=lambda doc, whole: json.dumps(doc),
            settle=True,
            record=_record,
            render=lambda doc: json.dumps(doc),
            reported_since_fail=lambda item_id: False,
            clock=lambda: now[0],
        )
        answer = json.loads(drive_deferred(call))
        calls += 1
        assert now[0] - start < caller_wait / 2
        assert answer["left"] == done - len(closed)
        assert len(json.dumps(answer)) < 20_000
        if not answer["left"]:
            break
        assert answer["not_evaluated"]
    assert sorted(closed) == sorted(e["id"] for e in board["accept_batch"]["items"])
    assert set(verdicts.values()) == {1}
    assert calls == (1 if done == 1000 else 2)  # 60 ms an item, 120 s a call


@pytest.mark.asyncio
async def test_one_batch_call_creates_every_item_and_a_failed_start_is_written_on_its_item(
    monkeypatch,
):
    status, _ = await _record(CONDUCTOR_A, {"action": "goal", "goal": "fleet", "round": 1})
    assert status == 200
    sc = routes.session_control
    opened: list[str] = []

    async def _create(state, *, caller_session_key, title, ledger_item_id, **_):
        if title.endswith("2"):
            raise sc.SessionControlError("no capacity", code="engine_busy")
        key = f"chat-batch-{len(opened)}"
        opened.append(key)
        _dispatched(key, caller_session_key)
        return {"target": key}

    monkeypatch.setattr(sc, "create_session", _create)
    monkeypatch.setattr(sc, "prewarm_enabled_check", AsyncMock())
    monkeypatch.setattr(sc, "send_to_target", AsyncMock(return_value={"started": True}))
    monkeypatch.setattr(sc, "close_target", AsyncMock())
    monkeypatch.setattr(batch, "scope_fence", lambda *_a: (None, ""))
    body = {
        "title": "work {{n}}",
        "acceptance": {"kind": "file", "path": "/w/{{n}}.md"},
        "agent": "kirocrew-worker",
        "seed": "do part {{n}}",
        "items": [{"n": str(i)} for i in range(4)] + [{"m": "x"}],
    }
    resp = await routes.api_work_dispatch_batch(
        _req("POST", "/api/work-ledger/dispatch", body=body, sk=CONDUCTOR_A)
    )
    reply = json.loads(resp.text)
    assert reply["created"] == 4 and reply["not_created_total"] == 1
    assert "no value for {{n}}" in reply["not_created"][0]["error"]
    await asyncio.wait_for(asyncio.gather(*list(batch._TASKS)), timeout=30)
    items = {item.title: item for item in wl.list_work_items(CONDUCTOR_A)}
    assert items["work 1"].acceptance == {"kind": "file", "path": "/w/1.md"}
    assert items["work 1"].worker_session_key
    failed = items["work 2"]
    assert failed.worker_session_key is None
    assert "session_create" in failed.decision and "engine_busy" in failed.decision
    page = await _read("?summary=true")
    assert page["reconcile"]["unbound_ids"] == [failed.item_id]
    assert page["reconcile"]["created_total"] == 4


@pytest.mark.asyncio
async def test_a_batch_hands_its_skills_to_every_items_create(monkeypatch):
    """``skills`` reaches each item's session as a one-item dispatch hands it on."""
    status, _ = await _record(CONDUCTOR_A, {"action": "goal", "goal": "fleet", "round": 1})
    assert status == 200
    sc = routes.session_control
    seen: list[object] = []

    async def _create(state, *, caller_session_key, ledger_item_id, **kwargs):
        seen.append(kwargs.get("trigger_skills"))
        key = f"chat-skills-{len(seen)}"
        _dispatched(key, caller_session_key)
        return {"target": key}

    monkeypatch.setattr(sc, "create_session", _create)
    monkeypatch.setattr(sc, "prewarm_enabled_check", AsyncMock())
    monkeypatch.setattr(sc, "send_to_target", AsyncMock(return_value={"started": True}))
    monkeypatch.setattr(sc, "close_target", AsyncMock())
    monkeypatch.setattr(batch, "scope_fence", lambda *_a: (None, ""))
    body = {
        "title": "work {{n}}",
        "acceptance": {"kind": "file", "path": "/w/{{n}}.md"},
        "agent": "kirocrew-worker",
        "seed": "do part {{n}}",
        "skills": ["review"],
        "items": [{"n": str(i)} for i in range(2)],
    }
    resp = await routes.api_work_dispatch_batch(
        _req("POST", "/api/work-ledger/dispatch", body=body, sk=CONDUCTOR_A)
    )
    assert json.loads(resp.text)["created"] == 2
    await asyncio.wait_for(asyncio.gather(*list(batch._TASKS)), timeout=30)
    assert seen == [["review"], ["review"]]


def test_the_batch_tool_sends_skills_to_the_gateway():
    from unittest.mock import MagicMock

    from kiro_crew import dispatch_batch_tool_fabric as tool

    ctx = MagicMock()
    ctx.client.post.return_value = {"created": 0, "not_created": []}
    tool.run_work_dispatch_batch(
        {"title": "t", "acceptance": {}, "agent": "a", "seed": "s", "items": [{}], "skills": []},
        ctx,
    )
    assert ctx.client.post.call_args.args[1]["skills"] == []


def test_a_template_value_keeps_its_type_and_a_missing_one_is_named():
    assert batch.render({"pr": "{{pr}}", "repo": "o/{{r}}"}, {"pr": 7, "r": "x"}) == {
        "pr": 7,
        "repo": "o/x",
    }
    with pytest.raises(batch.BatchError, match="no value for"):
        batch.render("{{gone}}", {})


def test_the_rate_file_holds_a_4000_item_board_and_is_parsed_once_per_change(monkeypatch):
    """A board of 4,000 items each woken once stays readable: past a fixed 256,000-byte
    bound the file would be ignored and every delivered report would wake again."""
    key = "chat-rate-conductor"
    current = {
        f"it_{i:08x}": {"wakes": [1.0e9 + i], "seen": {"job1": [f"report:{i:032x}"]}}
        for i in range(4000)
    }
    assert ledger_wake._write_rate(key, current)
    assert ledger_wake._rate_path(key).stat().st_size > 256_000
    assert len(current) <= ledger_wake._max_tracked_items()
    assert ledger_wake.already_woke(key, "it_00000005", f"report:{5:032x}", watcher="job1")
    calls: list[int] = []
    real = json.loads
    monkeypatch.setattr(
        ledger_wake.json, "loads", lambda text, *a, **k: calls.append(1) or real(text, *a, **k)
    )
    for i in range(50):
        ledger_wake.already_woke(key, f"it_{i:08x}", "x", watcher="job1")
    assert calls == []


def test_a_create_no_cap_can_refuse_does_not_list_the_board(monkeypatch):
    """With the open-item caps lifted and no cap the person set, a create reads no
    listing: one per create made 1000 batch creates on a 4000-item board take 100 s."""
    from kiro_crew import work_ledger_writes

    wl.ensure_conductor(CONDUCTOR_A, goal="fleet")
    listed: list[str] = []
    real = work_ledger_writes.list_work_items
    monkeypatch.setattr(wl, "list_work_items", lambda key: listed.append(key) or real(key))
    wl.apply_conductor_action(
        CONDUCTOR_A, "create", title="one", acceptance={"kind": "human_approval"}
    )
    assert listed == []
    wl.apply_conductor_action(CONDUCTOR_A, "goal", concurrency_cap=2)
    wl.apply_conductor_action(
        CONDUCTOR_A, "create", title="two", acceptance={"kind": "human_approval"}
    )
    assert listed, "a cap the person set is still counted"


@pytest.mark.asyncio
async def test_a_start_waits_for_a_seat_instead_of_being_refused(monkeypatch):
    """A creator at its session cap: the start waits until a seat frees, so its create
    is never refused (a refused create spends the item's create-window exemption)."""
    answers = ["cap reached", "cap reached", None]
    asked: list[str] = []

    def _refusal(state, key):
        asked.append(key)
        return answers[len(asked) - 1]

    monkeypatch.setattr(batch, "_seat_refusal", _refusal)
    monkeypatch.setattr(batch, "SEAT_RECHECK_SECS", 0)
    await asyncio.wait_for(batch._wait_for_a_seat(object(), CONDUCTOR_A), default_timeout())
    # Asked again after each refusal, and returned once a seat was free.
    assert asked == [CONDUCTOR_A] * 3


# -- a settle under two conductors at once, and across a gateway restart --


def _done_items(conductor: str, tmp_path, n: int, *, failing: int = 0) -> list[str]:
    """*n* bound items reported done, each with a file bar; the last *failing* point
    at a file that does not exist."""
    _dispatched(conductor, "")
    wl.ensure_conductor(conductor, goal="fleet")
    ids: list[str] = []
    for index in range(n):
        path = tmp_path / f"{conductor}-{index}.md"
        if index < n - failing:
            path.write_text("ok")
        item = wl.apply_conductor_action(
            conductor,
            "create",
            title=f"item {index}",
            acceptance={"kind": "file", "path": str(path)},
        )["item"]
        worker = f"{conductor}-w{index}"
        _dispatched(worker, conductor)
        wl.apply_conductor_action(
            conductor, "bind", item_id=item.item_id, worker_session_key=worker
        )
        wl.apply_worker_report(conductor, item.item_id, status="done", summary="did it")
        ids.append(item.item_id)
    return ids


def _through_the_routes(monkeypatch, loop: asyncio.AbstractEventLoop):
    """Run ``accept_eval`` as the caller set in the returned thread-local, with its
    reads and writes served by the real ledger routes on *loop*."""
    import threading
    from urllib.parse import urlsplit

    caller = threading.local()

    class _Gone(Exception):
        """The gateway went away, before or after a write reached the ledger."""

    def _route(method: str, path: str, body: Any = ...) -> dict[str, Any]:
        if method == "POST" and caller.gone == "before":
            raise _Gone
        handler = (
            routes.api_work_ledger_get
            if method == "GET"
            else {"/api/work-ledger/record": routes.api_work_ledger_record}[urlsplit(path).path]
        )
        req = _req(method, path, body=body, sk=caller.key)
        resp = asyncio.run_coroutine_threadsafe(handler(req), loop).result(timeout=60)
        if method == "POST" and caller.gone == "after":
            raise _Gone
        doc = json.loads(resp.text)
        if resp.status != 200:
            doc.setdefault("error", f"HTTP {resp.status}")
        return doc

    monkeypatch.setattr(mcp_work, "_strict_caller", lambda: (caller.key, ""))
    monkeypatch.setattr(mcp_work, "_get", lambda path, **_: _route("GET", path))
    monkeypatch.setattr(mcp_work, "_post", lambda path, body, **_: _route("POST", path, body))

    def _settle(key: str, *, gone: str = "") -> str | None:
        """The settle's answer, or None when the gateway went away ``before`` its write
        reached the ledger or ``after`` it did."""
        from kiro_crew.mcp_shared_calls import drive_deferred

        caller.key, caller.gone = key, gone
        try:
            return drive_deferred(mcp_work._call_tool_inner("accept_eval", {"settle": True}))
        except _Gone:
            return None

    return _settle


def _events(conductor: str, item_id: str, kind: str) -> list[Any]:
    item = wl.read_work_item(conductor, item_id)
    return [e for e in wl.read_events(conductor, item_id) if e.kind == kind] if item else []


@pytest.mark.asyncio
async def test_two_conductors_settling_at_once_each_close_only_their_own(tmp_path, monkeypatch):
    from test_work_ledger_tools import CONDUCTOR_B

    a_ids = _done_items(CONDUCTOR_A, tmp_path, 40, failing=2)
    b_ids = _done_items(CONDUCTOR_B, tmp_path, 40, failing=2)
    settle = _through_the_routes(monkeypatch, asyncio.get_running_loop())
    answers = await asyncio.gather(
        asyncio.to_thread(settle, CONDUCTOR_A), asyncio.to_thread(settle, CONDUCTOR_B)
    )
    for conductor, ids, answer in zip((CONDUCTOR_A, CONDUCTOR_B), (a_ids, b_ids), answers):
        doc = json.loads(answer)
        assert doc["settled"] == {"accepted": 38, "fail": 2} and doc["left"] == 0, doc
        states = [wl.read_work_item(conductor, i).state for i in ids]
        assert states == ["accepted"] * 38 + ["open"] * 2
        assert all(len(_events(conductor, i, "verdict")) == 1 for i in ids)
        assert [wl.read_work_item(conductor, i).fails for i in ids[-2:]] == [1, 1]


@pytest.mark.asyncio
@pytest.mark.parametrize("gone", ["before", "after"])
async def test_a_settle_cut_by_a_restart_finishes_on_the_next_call_without_doubling(
    tmp_path, monkeypatch, gone
):
    ids = _done_items(CONDUCTOR_A, tmp_path, 30, failing=3)
    settle = _through_the_routes(monkeypatch, asyncio.get_running_loop())
    assert await asyncio.to_thread(settle, CONDUCTOR_A, gone=gone) is None
    cut = [wl.read_work_item(CONDUCTOR_A, i).state for i in ids]
    assert cut.count("accepted") == (27 if gone == "after" else 0), cut

    doc = json.loads(await asyncio.to_thread(settle, CONDUCTOR_A))
    assert doc["left"] == 0, doc
    states = [wl.read_work_item(CONDUCTOR_A, i).state for i in ids]
    assert states == ["accepted"] * 27 + ["open"] * 3
    # Each verdict and each fail is recorded once, and no item is closed twice.
    assert [wl.read_work_item(CONDUCTOR_A, i).fails for i in ids[-3:]] == [1, 1, 1]
    for item_id in ids:
        assert len(_events(CONDUCTOR_A, item_id, "verdict")) == 1
        assert len(_events(CONDUCTOR_A, item_id, "close")) <= 1


@pytest.mark.parametrize(
    "events, reported",
    [
        # The report lands in the same second as the fail verdict, after it.
        ([("verdict", None, "T10:00:00-08:00"), ("report", "done", "T10:00:00-08:00")], True),
        # Across a DST change the later stamp's string sorts lower.
        ([("verdict", None, "T01:30:00-07:00"), ("report", "done", "T01:10:00-08:00")], True),
        ([("report", "done", "T10:00:00-08:00"), ("verdict", None, "T10:00:00-08:00")], False),
        ([("verdict", None, "T10:00:00-08:00"), ("report", "progress", "T10:00:01-08:00")], False),
    ],
)
def test_a_report_after_the_fail_verdict_is_read_by_tail_position(monkeypatch, events, reported):
    tail = [
        {"kind": kind, "ts": f"2026-11-01{ts}", **({"status": status} if status else {})}
        for kind, status, ts in events
    ]
    monkeypatch.setattr(mcp_work, "_get", lambda path, **_: {"items": [{"events": tail}]})
    call = mcp_work_eval.ledger_eval({"settle": True}, {"items": []}, "chat-c")
    assert call._reported_since_fail("it_00000000") is reported


def test_ruled_fails_are_named_without_a_read_or_a_slice(tmp_path):
    """A done ruled ``fail`` is handed back (``work_verify.select_done``): named under
    ``skipped`` with no hold read, so a board of them answers in one step."""
    now = [0.0]
    board = _settle_board(tmp_path, n=20)
    for row in board["items"]:
        row["verdict"] = "fail"
    reads: list[str] = []

    call = mcp_work_eval.LedgerEval(
        board,
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=lambda entry: {"id": entry["id"], "verdict": "pass"},
        finish=lambda doc, whole: json.dumps(doc),
        settle=True,
        record=lambda body: {"ok": True},
        render=lambda doc: json.dumps(doc),
        reported_since_fail=lambda item_id: reads.append(item_id) or False,
        clock=lambda: now[0],
    )
    answer = json.loads(call.step())
    assert reads == []
    assert answer["left"] == 0 and answer["evaluated"] == 0
    assert [s["why"] for s in answer["skipped"]] == [work_verify.HANDED_BACK] * 20


@pytest.mark.asyncio
async def test_the_hold_check_reads_the_items_events_without_the_whole_board():
    ids = _board(5)
    one = await _read(f"?item_id={ids[1]}&batch=false")
    assert "accept_batch" not in one
    assert [row["item_id"] for row in one["items"]] == [ids[1]] and one["items"][0]["events"]
    assert "accept_batch" in await _read(f"?item_id={ids[1]}")


def test_already_pending_items_go_after_the_unjudged_ones(tmp_path):
    """Slow checks that stay pending at the front do not starve the rest of a call."""
    from kiro_crew.mcp_shared_calls import drive_deferred

    now = [0.0]
    board = _settle_board(tmp_path, n=6)
    for row in board["items"][:3]:
        row["verdict"] = "pending"

    def _evaluate(entry):
        now[0] += mcp_work_eval.CALL_BUDGET_SECS / 3
        return {"id": entry["id"], "verdict": "pass", "evidence": "ok"}

    call = mcp_work_eval.LedgerEval(
        board,
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=_evaluate,
        finish=lambda doc, whole: json.dumps(doc),
        settle=True,
        record=lambda body: {"ok": True},
        render=lambda doc: json.dumps(doc),
        reported_since_fail=lambda item_id: False,
        clock=lambda: now[0],
        shuffle=lambda judged: None,
    )
    answer = json.loads(drive_deferred(call))
    assert answer["not_evaluated"] == ["it_00000000", "it_00000001", "it_00000002"]


@pytest.mark.parametrize("recorded", ["error", "refused"])
def test_a_slow_judged_check_at_the_front_goes_after_the_newly_done_items(tmp_path, recorded):
    """A check that timed out (``error``) runs past the call budget; first, it would
    starve the items behind it on every call."""
    from kiro_crew.mcp_shared_calls import drive_deferred

    now = [0.0]
    board = _settle_board(tmp_path, n=4)
    slow = board["items"][0]["item_id"]
    board["items"][0]["verdict"] = recorded

    def _evaluate(entry):
        if entry["id"] == slow:
            now[0] += 300.0  # the evaluator's per-check timeout
            return {"id": slow, "verdict": "error", "evidence": "timed out after 300s"}
        now[0] += 1.0
        return {"id": entry["id"], "verdict": "pass", "evidence": "ok"}

    call = mcp_work_eval.LedgerEval(
        board,
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=_evaluate,
        finish=lambda doc, whole: json.dumps(doc),
        settle=True,
        record=lambda body: {"ok": True},
        render=lambda doc: json.dumps(doc),
        reported_since_fail=lambda item_id: False,
        clock=lambda: now[0],
    )
    answer = json.loads(drive_deferred(call))
    assert answer["settled"] == {"accepted": 3, "error": 1}
    assert answer["left"] == 0


def _held_fail_board(tmp_path, held: int) -> dict[str, Any]:
    """*held* items ruled ``fail`` ahead of one newly done item, the last row."""
    board = _settle_board(tmp_path, n=held + 1)
    for row in board["items"][:held]:
        row["verdict"] = "fail"
    return board


def _held_fail_call(board, now, reported) -> mcp_work_eval.LedgerEval:
    def _read_events(item_id: str) -> bool:
        now[0] += mcp_work_eval.CALL_BUDGET_SECS / 4  # one slow hold read
        return item_id in reported

    return mcp_work_eval.LedgerEval(
        board,
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=lambda entry: {"id": entry["id"], "verdict": "pass", "evidence": "ok"},
        finish=lambda doc, whole: json.dumps(doc),
        settle=True,
        record=lambda body: {"ok": True},
        render=lambda doc: json.dumps(doc),
        reported_since_fail=_read_events,
        clock=lambda: now[0],
    )


def test_held_fails_go_after_a_newly_done_item(tmp_path):
    """Slow hold reads of recorded fails at the front do not starve a new item."""
    from kiro_crew.mcp_shared_calls import drive_deferred

    now = [0.0]
    board = _held_fail_board(tmp_path, held=8)
    fresh = board["items"][-1]["item_id"]
    answer = json.loads(drive_deferred(_held_fail_call(board, now, reported=set())))
    assert answer["settled"] == {"accepted": 1}
    assert fresh not in answer.get("not_evaluated", [])


def test_a_fail_reported_again_is_evaluated_with_the_new_item(tmp_path):
    from kiro_crew.mcp_shared_calls import drive_deferred

    now = [0.0]
    board = _held_fail_board(tmp_path, held=1)
    again = board["items"][0]["item_id"]
    # The worker's next done clears the fail (``work_vocab.verdict_after_report``).
    board["items"][0]["verdict"] = verdict_after_report("done", "fail")
    answer = json.loads(drive_deferred(_held_fail_call(board, now, reported={again})))
    assert answer["settled"] == {"accepted": 2}
    assert answer["left"] == 0 and not answer.get("skipped")


def test_a_worker_chat_the_close_left_open_is_named_in_the_settle_reply(tmp_path):
    from kiro_crew.mcp_shared_calls import drive_deferred

    left_open = {"id": "it_00000000", "worker_session_key": "w0", "code": "not_creator"}
    call = mcp_work_eval.LedgerEval(
        _settle_board(tmp_path, n=1),
        None,
        screen=lambda entry: (entry, None),
        evaluate_one=lambda entry: {"id": entry["id"], "verdict": "pass", "evidence": "ok"},
        finish=lambda doc, whole: json.dumps(doc),
        settle=True,
        close_workers=True,
        record=lambda body: {"ok": True, "worker_open": [left_open]},
        render=lambda doc: json.dumps(doc),
        reported_since_fail=lambda item_id: False,
    )
    answer = json.loads(drive_deferred(call))
    assert answer["settled"] == {"accepted": 1}
    assert answer["worker_open"] == [left_open]


def _skips(n: int) -> list[dict[str, str]]:
    return [
        {"id": f"it_{i:08x}", "why": "ruled fail and not reported done since"} for i in range(n)
    ]


def test_a_settle_reply_of_a_thousand_skipped_rows_fits_its_budget_as_json():
    budget = mcp_work._READ_BUDGET_CHARS
    document = {
        "settled": {},
        "evaluated": 0,
        "not_settled": [],
        "skipped": _skips(1000),
        "write_failed": [
            {"id": f"it_{i:08x}", "action": "verdict", "error": "x" * 80} for i in range(400)
        ],
        "left": 0,
    }
    text = mcp_work_eval.fit_settle(document, mcp_work._render, budget)
    assert len(text) <= budget
    answer = json.loads(text)
    assert answer["truncated"] and answer["skipped_omitted"] == 1000 - len(answer["skipped"])


def test_a_plain_reply_of_a_thousand_skipped_rows_fits_its_budget_as_json():
    budget = mcp_work._READ_BUDGET_CHARS
    text = mcp_work._fit_answers({"results": [], "skipped": _skips(1500)}, budget)
    assert len(text) <= budget
    answer = json.loads(text)
    assert answer["skipped_omitted"] == 1500 - len(answer["skipped"]) > 0


@pytest.mark.asyncio
async def test_a_conductor_at_its_own_seat_cap_does_not_hold_the_start_lane(monkeypatch):
    """Conductor A waits for one of its own seats; conductor B's batch still starts."""
    from kiro_crew.testing.wait import async_wait_until, finished

    monkeypatch.setattr(batch, "STARTS", batch._Starts())
    monkeypatch.setattr(batch, "SEAT_RECHECK_SECS", 0.0)
    full = {"chat-a": True}
    monkeypatch.setattr(
        batch, "_seat_refusal", lambda state, key: "its cap" if full.get(key) else None
    )
    reached: list[str] = []
    monkeypatch.setattr(
        batch_fabric,
        "batch_item_unstarted",
        lambda key, item_id, **_k: reached.append(key) and False,
    )

    def _start(key: str) -> "asyncio.Task[None]":
        return asyncio.ensure_future(
            batch.start_items(
                object(),
                key,
                {},
                [(f"it_{key[-1] * 8}", {})],
                fence=None,
                write=AsyncMock(return_value=""),
                bind=AsyncMock(return_value=""),
            )
        )

    a = _start("chat-a")
    await asyncio.sleep(0)
    b = _start("chat-b")
    try:
        await async_wait_until(lambda: "chat-b" in reached, describe=lambda: reached)
        assert "chat-a" not in reached
    finally:
        full["chat-a"] = False
        await finished(asyncio.gather(a, b), "both batches end")
    assert reached == ["chat-b", "chat-a"]


@pytest.mark.asyncio
async def test_two_batches_of_one_creator_wait_for_a_seat_the_other_took(monkeypatch):
    """Cap 1, one seat freed: both batches see it free outside the lane, one holds it,
    and the other waits for the next seat instead of writing a failed start on its item."""
    from kiro_crew import fabric_session_create as session_create_fabric
    from kiro_crew import shutdown_event
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.testing.wait import async_wait_until, finished

    shutdown_event.clear()
    monkeypatch.setattr(batch, "STARTS", batch._Starts())
    monkeypatch.setattr(batch, "SEAT_RECHECK_SECS", 0.0)
    held = [1]  # live sessions the creator holds; its cap is 1
    refused_after = [0]
    first_create = asyncio.Event()
    created: list[str] = []
    decides: list[dict[str, Any]] = []

    def _refusal(state, key):  # the cap, counting the seats starts in flight hold
        if held[0] + batch.STARTS.seats(key) < 1:
            return None
        refused_after[0] += 1
        return "its cap"

    async def _create(state, *, ledger_item_id: str, **_kw):
        if held[0] >= 1:
            raise sc.SessionControlError("cap", code="creator_slot_cap_reached", status=409)
        if not created:
            await first_create.wait()
        created.append(ledger_item_id)
        held[0] += 1
        return {"target": f"chat-{len(created)}-w"}

    async def _write(action, fields):
        decides.append(fields)
        return ""

    monkeypatch.setattr(batch, "_seat_refusal", _refusal)
    monkeypatch.setattr(sc, "create_session", _create)
    monkeypatch.setattr(sc, "prewarm_enabled_check", AsyncMock())
    monkeypatch.setattr(sc, "send_to_target", AsyncMock())
    monkeypatch.setattr(session_create_fabric, "release_ledger_exempt", lambda *a, **k: None)
    monkeypatch.setattr(batch_fabric, "batch_item_unstarted", lambda key, item_id, **_k: True)
    monkeypatch.setattr(batch_fabric, "batch_note_start", lambda key, item_id: True)

    def _start(item_id: str) -> "asyncio.Future[None]":
        return asyncio.ensure_future(
            batch.start_items(
                object(),
                "chat-a",
                {},
                [(item_id, {})],
                fence=None,
                write=_write,
                bind=AsyncMock(return_value=""),
            )
        )

    tasks = [_start("it_aaaaaaaa"), _start("it_bbbbbbbb")]
    try:
        await async_wait_until(lambda: refused_after[0] >= 2, describe=lambda: refused_after)
        held[0] = 0  # one seat frees
        refused_after[0] = 0
        # One start holds the seat until its create returns; the other meets it and waits.
        await async_wait_until(
            lambda: batch.STARTS.seats("chat-a") == 1 and refused_after[0] > 0,
            describe=lambda: (batch.STARTS.seats("chat-a"), refused_after),
        )
        assert created == [] and decides == []
        first_create.set()  # the first start's create returns: its session holds the seat
        await async_wait_until(
            lambda: len(created) == 1 and batch.STARTS.seats("chat-a") == 0,
            describe=lambda: (created, batch.STARTS.seats("chat-a")),
        )
        refused_after[0] = 0
        await async_wait_until(lambda: refused_after[0] > 0, describe=lambda: refused_after)
        assert len(created) == 1 and decides == []
    finally:
        first_create.set()
        held[0] = 0  # the next seat frees
        await finished(asyncio.gather(*tasks), "both batches end")
    assert decides == []
    assert sorted(created) == ["it_aaaaaaaa", "it_bbbbbbbb"]


@pytest.mark.asyncio
async def test_a_seat_check_that_raises_inside_the_lane_leaves_the_create_to_its_gate(
    monkeypatch,
):
    """A raise is not a refusal: the create's own gate decides, as it does when the
    check outside the lane raises, and nothing is written as a failed start."""
    from kiro_crew import fabric_session_create as session_create_fabric
    from kiro_crew import shutdown_event
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.testing.wait import finished

    shutdown_event.clear()
    monkeypatch.setattr(batch, "STARTS", batch._Starts())
    answers: list[str] = []

    def _refusal(state, key):
        answers.append(key)
        if len(answers) > 1:
            raise RuntimeError("the slot walk failed")
        return None

    created: list[str] = []

    async def _create(state, *, ledger_item_id: str, **_kw):
        created.append(ledger_item_id)
        return {"target": "chat-1-w"}

    write = AsyncMock(return_value="")
    monkeypatch.setattr(batch, "_seat_refusal", _refusal)
    monkeypatch.setattr(sc, "create_session", _create)
    monkeypatch.setattr(sc, "prewarm_enabled_check", AsyncMock())
    monkeypatch.setattr(sc, "send_to_target", AsyncMock())
    monkeypatch.setattr(session_create_fabric, "release_ledger_exempt", lambda *a, **k: None)
    monkeypatch.setattr(batch_fabric, "batch_item_unstarted", lambda key, item_id, **_k: True)
    monkeypatch.setattr(batch_fabric, "batch_note_start", lambda key, item_id: True)
    await finished(
        batch.start_items(
            object(),
            "chat-a",
            {},
            [("it_aaaaaaaa", {})],
            fence=None,
            write=write,
            bind=AsyncMock(return_value=""),
        ),
        "the batch ends",
    )
    assert len(answers) == 2  # outside the lane, then inside it
    assert created == ["it_aaaaaaaa"]
    assert [c for c in write.await_args_list if c.args[0] == "decide"] == []


def test_the_batch_start_lane_and_its_tasks_are_reset_for_each_test():
    """``STARTS`` holds a lane and locks whose waiters belong to the loop that used them,
    and ``_TASKS`` the tasks of a loop that is gone: each test starts from import state."""
    import conftest_resets_memos

    before = batch.STARTS
    before.add(CONDUCTOR_A, ["it_00000000"])
    batch._TASKS.add(object())  # type: ignore[arg-type]
    conftest_resets_memos._to_import_state()
    assert batch.STARTS is not before and batch.STARTS.queued(CONDUCTOR_A) == frozenset()
    assert not batch._TASKS


@pytest.mark.asyncio
async def test_a_batch_bind_passes_the_requests_caller_attestation(monkeypatch):
    """A member thread's batch binds arm its default patrol as its one-item bind does."""
    from kiro_crew import conductor_patrol
    from kiro_crew.testing.wait import finished

    status, _ = await _record(CONDUCTOR_A, {"action": "goal", "goal": "fleet", "round": 1})
    assert status == 200
    sc = routes.session_control

    async def _create(state, *, caller_session_key, ledger_item_id, **_):
        key = f"chat-attest-{ledger_item_id}"
        _dispatched(key, caller_session_key)
        return {"target": key}

    armed: list[str] = []

    async def _ensure(state, key, *, attested_caller="", **_):
        armed.append(attested_caller)
        return "armed", ""

    monkeypatch.setattr(sc, "create_session", _create)
    monkeypatch.setattr(sc, "prewarm_enabled_check", AsyncMock())
    monkeypatch.setattr(sc, "send_to_target", AsyncMock(return_value={"started": True}))
    monkeypatch.setattr(batch, "scope_fence", lambda *_a: (None, ""))
    monkeypatch.setattr(conductor_patrol, "attested_caller_slot", AsyncMock(return_value="thr-1"))
    monkeypatch.setattr(conductor_patrol, "ensure_patrol", _ensure)
    body = {
        "title": "work {{n}}",
        "acceptance": {"kind": "file", "path": "/w/{{n}}.md"},
        "agent": "kirocrew-worker",
        "seed": "do part {{n}}",
        "items": [{"n": "0"}, {"n": "1"}],
    }
    resp = await routes.api_work_dispatch_batch(
        _req("POST", "/api/work-ledger/dispatch", body=body, sk=CONDUCTOR_A)
    )
    assert json.loads(resp.text)["created"] == 2
    await finished(asyncio.gather(*list(batch._TASKS)), "the batch's starts end")
    assert armed == ["thr-1", "thr-1"]


# -- a settle never records against a bar it did not evaluate --


def _replacing_the_bar(monkeypatch, conductor: str, item_id: str, bar: dict[str, Any]) -> None:
    """The evaluator answers for *item_id*'s snapshot, and the conductor replaces its
    acceptance with *bar* while that check runs."""
    real = mcp_work_eval.evaluate_with

    def _with(script):
        one = real(script)

        def _evaluate(entry):
            result = one(entry)
            if entry["id"] == item_id:
                wl.apply_acceptance_update(conductor, item_id, acceptance=bar)
            return result

        return _evaluate

    monkeypatch.setattr(mcp_work_eval, "evaluate_with", _with)


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", [0, 1])
async def test_a_bar_replaced_during_the_check_gets_neither_the_verdict_nor_the_close(
    tmp_path, monkeypatch, failing
):
    (item_id,) = _done_items(CONDUCTOR_A, tmp_path, 1, failing=failing)
    _replacing_the_bar(monkeypatch, CONDUCTOR_A, item_id, {"kind": "human_approval"})
    settle = _through_the_routes(monkeypatch, asyncio.get_running_loop())
    doc = json.loads(await asyncio.to_thread(settle, CONDUCTOR_A))
    item = wl.read_work_item(CONDUCTOR_A, item_id)
    assert (item.state, item.verdict, item.fails) == ("open", None, 0)
    assert [(f["id"], f["action"]) for f in doc["write_failed"]] == [(item_id, "verdict")]
    assert "acceptance" in doc["write_failed"][0]["error"]
    assert _events(CONDUCTOR_A, item_id, "verdict") == []


@pytest.mark.asyncio
async def test_a_bar_replaced_by_an_equal_one_still_settles(tmp_path, monkeypatch):
    (item_id,) = _done_items(CONDUCTOR_A, tmp_path, 1)
    same = dict(wl.read_work_item(CONDUCTOR_A, item_id).acceptance)
    _replacing_the_bar(monkeypatch, CONDUCTOR_A, item_id, same)
    settle = _through_the_routes(monkeypatch, asyncio.get_running_loop())
    doc = json.loads(await asyncio.to_thread(settle, CONDUCTOR_A))
    assert doc["settled"] == {"accepted": 1}, doc
    assert wl.read_work_item(CONDUCTOR_A, item_id).state == "accepted"


@pytest.mark.asyncio
@pytest.mark.parametrize("retyped", [True, 1.0])
async def test_a_bar_retyped_during_the_check_is_not_settled(tmp_path, monkeypatch, retyped):
    """``1``, ``true`` and ``1.0`` are one value to Python and three to JSON."""
    (item_id,) = _done_items(CONDUCTOR_A, tmp_path, 1)
    bar = dict(wl.read_work_item(CONDUCTOR_A, item_id).acceptance)
    wl.apply_acceptance_update(CONDUCTOR_A, item_id, acceptance={**bar, "min_bytes": 1})
    _replacing_the_bar(monkeypatch, CONDUCTOR_A, item_id, {**bar, "min_bytes": retyped})
    settle = _through_the_routes(monkeypatch, asyncio.get_running_loop())
    doc = json.loads(await asyncio.to_thread(settle, CONDUCTOR_A))
    item = wl.read_work_item(CONDUCTOR_A, item_id)
    assert (item.state, item.verdict) == ("open", None), doc
    assert [(f["id"], f["action"]) for f in doc["write_failed"]] == [(item_id, "verdict")]


@pytest.mark.asyncio
async def test_a_bar_replaced_between_the_verdict_and_the_close_is_not_closed(
    tmp_path, monkeypatch
):
    """The new bar's own pass lands between the two writes: the close was judged
    against the old bar, so it is refused and the new bar's verdict stays."""
    (item_id,) = _done_items(CONDUCTOR_A, tmp_path, 1)
    settle = _through_the_routes(monkeypatch, asyncio.get_running_loop())
    write = routes._write

    def _write(key, action, cleaned):
        if action == "close":
            wl.apply_acceptance_update(CONDUCTOR_A, item_id, acceptance={"kind": "human_approval"})
            wl.apply_conductor_action(CONDUCTOR_A, "verdict", item_id=item_id, verdict="pass")
        return write(key, action, cleaned)

    monkeypatch.setattr(routes, "_write", _write)
    doc = json.loads(await asyncio.to_thread(settle, CONDUCTOR_A))
    item = wl.read_work_item(CONDUCTOR_A, item_id)
    assert (item.state, item.verdict) == ("open", "pass")
    assert [(f["id"], f["action"]) for f in doc["write_failed"]] == [(item_id, "close")]


@pytest.mark.asyncio
async def test_an_item_closed_during_the_check_stays_as_closed(tmp_path, monkeypatch):
    (item_id,) = _done_items(CONDUCTOR_A, tmp_path, 1)
    real = mcp_work_eval.evaluate_with

    def _with(script):
        one = real(script)

        def _evaluate(entry):
            wl.apply_conductor_action(CONDUCTOR_A, "close", item_id=item_id, state="abandoned")
            return one(entry)

        return _evaluate

    monkeypatch.setattr(mcp_work_eval, "evaluate_with", _with)
    settle = _through_the_routes(monkeypatch, asyncio.get_running_loop())
    doc = json.loads(await asyncio.to_thread(settle, CONDUCTOR_A))
    assert wl.read_work_item(CONDUCTOR_A, item_id).state == "abandoned"
    assert [(f["id"], f["action"]) for f in doc["write_failed"]] == [(item_id, "verdict")]


def test_a_verdict_or_close_names_its_bar_only_when_it_carries_one(tmp_path):
    """No ``acceptance``: a verdict and a close write as before. One that names
    another bar is refused and leaves the item as it was."""
    (item_id,) = _done_items(CONDUCTOR_A, tmp_path, 1)
    bar = dict(wl.read_work_item(CONDUCTOR_A, item_id).acceptance)
    other = {"kind": "human_approval"}
    for action, fields in (("verdict", {"verdict": "pass"}), ("close", {"state": "accepted"})):
        with pytest.raises(wl.WorkLedgerError) as refused:
            wl.apply_conductor_action(
                CONDUCTOR_A, action, item_id=item_id, acceptance=other, **fields
            )
        assert refused.value.field == "acceptance"
        assert wl.read_work_item(CONDUCTOR_A, item_id).state == "open"
        if action == "verdict":
            wl.apply_conductor_action(CONDUCTOR_A, action, item_id=item_id, **fields)
    wl.apply_conductor_action(
        CONDUCTOR_A, "close", item_id=item_id, state="accepted", acceptance=bar
    )
    assert wl.read_work_item(CONDUCTOR_A, item_id).state == "accepted"


def test_off_a_verdict_ignores_the_bar_it_carries(tmp_path, monkeypatch):
    """Off, main's store: ``acceptance`` on a verdict is not read."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    (item_id,) = _done_items(CONDUCTOR_A, tmp_path, 1)
    wl.apply_conductor_action(
        CONDUCTOR_A, "verdict", item_id=item_id, verdict="pass", acceptance={"kind": "x"}
    )
    assert wl.read_work_item(CONDUCTOR_A, item_id).verdict == "pass"


def _bar_as_written(tmp_path, monkeypatch, written: str) -> dict[str, Any]:
    """A bar whose path the screen rewrites, though it names the same place.

    The home is a link to another folder, so ``~`` and a path through it differ from
    the canonical one the evaluator reads.
    """
    from test_accept_eval_git_commit import _git

    real, link = tmp_path / "real", tmp_path / "link"
    (real / "x").mkdir(parents=True)
    (real / "notes.md").write_text("ok")
    symlink_or_junction(real, link)
    # ``~`` is the profile folder: HOME on POSIX, USERPROFILE on Windows
    # (``os.path.expanduser`` reads that one there).
    monkeypatch.setenv("HOME", str(link))
    monkeypatch.setenv("USERPROFILE", str(link))
    if written.startswith("file"):
        path = {
            "file ~": "~/notes.md",
            "file through a link": str(link / "notes.md"),
            "file x/..": str(real / "x" / ".." / "notes.md"),
            "file trailing slash": f"{real / 'notes.md'}/",
        }[written]
        return {"kind": "file", "path": path}
    repo = real / "repo"
    repo.mkdir()
    for args in (("init", "-q", "-b", "main"), ("config", "user.email", "t@example.com")):
        _git(repo, *args)
    _git(repo, "config", "user.name", "t")
    _git(repo, "commit", "-q", "--allow-empty", "--no-gpg-sign", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "-b", "feat/x")
    _git(repo, "commit", "-q", "--allow-empty", "--no-gpg-sign", "-m", "work")
    return {"kind": "git_commit", "repo": str(link / "repo"), "branch": "feat/x", "base": base}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "written",
    [
        "file ~",
        "file through a link",
        "file x/..",
        "file trailing slash",
        "git_commit through a link",
    ],
)
async def test_an_unchanged_bar_settles_whatever_spelling_its_path_has(
    tmp_path, monkeypatch, written
):
    """The fence is the bar as stored; the evaluator reads the screened path."""
    from kiro_crew.edition_locks import runtime_fabric_on

    bar = _bar_as_written(tmp_path, monkeypatch, written)
    wl.ensure_conductor(CONDUCTOR_A, goal="fleet")
    item_id = wl.apply_conductor_action(CONDUCTOR_A, "create", title="t", acceptance=bar)[
        "item"
    ].item_id
    _dispatched("w-bar", CONDUCTOR_A)
    wl.apply_conductor_action(CONDUCTOR_A, "bind", item_id=item_id, worker_session_key="w-bar")
    wl.apply_worker_report(CONDUCTOR_A, item_id, status="done", summary="did it")
    settle = _through_the_routes(monkeypatch, asyncio.get_running_loop())
    assert runtime_fabric_on()
    doc = json.loads(await asyncio.to_thread(settle, CONDUCTOR_A))
    assert doc["settled"] == {"accepted": 1} and "write_failed" not in doc, doc
    item = wl.read_work_item(CONDUCTOR_A, item_id)
    assert (item.state, item.acceptance) == ("accepted", bar)


@pytest.mark.asyncio
async def test_a_bar_the_read_tool_would_elide_settles_against_itself(tmp_path, monkeypatch):
    """Settle reads the route's document, which carries every bar whole: an
    oversized one is elided only in the read tool's rendered reply."""
    (item_id,) = _done_items(CONDUCTOR_A, tmp_path, 1)
    big = {**wl.read_work_item(CONDUCTOR_A, item_id).acceptance, "note": "n" * 5_000}
    wl.apply_acceptance_update(CONDUCTOR_A, item_id, acceptance=big)
    settle = _through_the_routes(monkeypatch, asyncio.get_running_loop())
    sent: list[Any] = []
    post = mcp_work._post
    monkeypatch.setattr(
        mcp_work, "_post", lambda path, body, **kw: sent.append(body) or post(path, body, **kw)
    )
    doc = json.loads(await asyncio.to_thread(settle, CONDUCTOR_A))
    assert doc["settled"] == {"accepted": 1}, doc
    assert [row["acceptance"] for body in sent for row in body["items"]] == [big]


@pytest.mark.asyncio
async def test_a_refused_result_is_fenced_by_the_bar_it_was_refused_on(tmp_path, monkeypatch):
    (item_id,) = _done_items(CONDUCTOR_A, tmp_path, 1)
    wl.apply_acceptance_update(
        CONDUCTOR_A, item_id, acceptance={"kind": "file", "path": "rel/x.md"}
    )
    settle = _through_the_routes(monkeypatch, asyncio.get_running_loop())
    post = mcp_work._post

    def _post(path, body, **kw):
        wl.apply_acceptance_update(CONDUCTOR_A, item_id, acceptance={"kind": "human_approval"})
        return post(path, body, **kw)

    monkeypatch.setattr(mcp_work, "_post", _post)
    doc = json.loads(await asyncio.to_thread(settle, CONDUCTOR_A))
    assert wl.read_work_item(CONDUCTOR_A, item_id).verdict is None
    assert [(f["id"], f["action"]) for f in doc["write_failed"]] == [(item_id, "verdict")]


@pytest.mark.asyncio
async def test_a_batch_whose_acceptance_is_too_deep_to_read_is_refused_whole(monkeypatch):
    """Two thousand levels parse, but no walk of the template reaches the bottom: the call
    is refused as a whole, before any item or stored spec."""
    status, _ = await _record(CONDUCTOR_A, {"action": "goal", "goal": "fleet", "round": 1})
    assert status == 200
    monkeypatch.setattr(batch, "scope_fence", lambda *_a: (None, ""))
    acceptance: Any = "{{n}}"
    for _ in range(2000):
        acceptance = {"k": acceptance}
    body = {
        "title": "t",
        "acceptance": acceptance,
        "agent": "a",
        "seed": "s",
        "items": [{"n": "1"}],
    }
    resp = await routes.api_work_dispatch_batch(
        _req("POST", "/api/work-ledger/dispatch", body=body, sk=CONDUCTOR_A)
    )
    assert resp.status == 400
    reply = json.loads(resp.text)
    assert (reply["code"], reply["error"]) == ("invalid_value", "acceptance is nested too deeply")
    assert wl.list_work_items(CONDUCTOR_A) == []
    assert not list((wl.conductor_dir(CONDUCTOR_A) / batch.BATCH_DIR).glob("*.json"))


@pytest.mark.asyncio
async def test_a_batch_whose_session_title_is_not_text_is_refused_whole(monkeypatch):
    """Only the acceptance may nest; a nested session title is refused by name."""
    status, _ = await _record(CONDUCTOR_A, {"action": "goal", "goal": "fleet", "round": 1})
    assert status == 200
    monkeypatch.setattr(batch, "scope_fence", lambda *_a: (None, ""))
    nested: Any = "{{n}}"
    for _ in range(2000):
        nested = {"k": nested}
    body = {
        "title": "t",
        "acceptance": {"kind": "human_approval"},
        "agent": "a",
        "seed": "s",
        "session_title": nested,
        "items": [{"n": "1"}],
    }
    resp = await routes.api_work_dispatch_batch(
        _req("POST", "/api/work-ledger/dispatch", body=body, sk=CONDUCTOR_A)
    )
    assert resp.status == 400
    reply = json.loads(resp.text)
    assert (reply["code"], reply["error"]) == ("invalid_value", "session_title must be a string")
    assert wl.list_work_items(CONDUCTOR_A) == []
    assert not list((wl.conductor_dir(CONDUCTOR_A) / batch.BATCH_DIR).glob("*.json"))


@pytest.mark.asyncio
async def test_the_summary_keeps_a_steer_behind_many_newer_reports():
    (item_id,) = _board(1)
    wl.apply_person_steer(CONDUCTOR_A, item_id, "use the other branch")
    for index in range(routes._MAX_EVENT_TAIL):
        for status in ("question", "progress"):
            wl.apply_worker_report(CONDUCTOR_A, item_id, status=status, summary=f"r{index}")
    (row,) = (await _read("?summary=true"))["needs_you"]
    assert row["item_id"] == item_id and "steer" in row["needs"]
    wl.apply_conductor_action(CONDUCTOR_A, "decide", item_id=item_id, decision="ok")
    page = await _read("?summary=true")
    assert all("steer" not in r["needs"] for r in page["needs_you"])


@pytest.mark.asyncio
async def test_a_listed_row_carries_its_failure_count_and_a_reply_is_listed(monkeypatch):
    monkeypatch.setattr("kiro_crew.work_preview.remote_dispatch", lambda: True)
    (item_id,) = _board(1)
    wl.apply_worker_report(CONDUCTOR_A, item_id, status="reply", summary="it is main")
    wl.apply_conductor_action(CONDUCTOR_A, "verdict", item_id=item_id, verdict="fail", fails=2)
    (row,) = (await _read("?summary=true"))["needs_you"]
    assert (row["fails"], row["needs"][0], row["summary"]) == (2, "reply", "it is main")


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
async def test_a_report_that_copies_the_recoverys_trace_is_stored_as_the_workers(monkeypatch, on):
    """The recovery counts its tries on the item's summary; off, the text is main's."""
    from kiro_crew.dashboard.worker_recovery import tries_spent

    (item_id,) = _board(1)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if on else "0")
    said = "Auto-resume 6/6: the agent process died"
    body = {"status": "progress", "summary": said}
    resp = await routes.api_work_report(
        _req("POST", "/api/work-ledger/report", body=body, sk="chat-w0")
    )
    assert resp.status == 200, resp.text
    stored = wl.read_work_item(CONDUCTOR_A, item_id).summary
    assert (stored, tries_spent(stored)) == (
        (said.replace(" ", "\u00a0", 1), 0) if on else (said, 6)
    )


@pytest.mark.asyncio
async def test_a_steer_outlives_the_event_logs_cap():
    from kiro_crew.work_ledger_records import MAX_EVENTS_PER_ITEM

    (item_id,) = _board(1)
    wl.apply_person_steer(CONDUCTOR_A, item_id, "use the other branch")
    for index in range(MAX_EVENTS_PER_ITEM // 2 + 5):
        for status in ("blocked", "progress"):
            wl.apply_worker_report(CONDUCTOR_A, item_id, status=status, summary=f"r{index}")
    events = wl.read_events(CONDUCTOR_A, item_id)
    assert len(events) == MAX_EVENTS_PER_ITEM and events[0].kind == "steer"
    (row,) = (await _read("?summary=true"))["needs_you"]
    assert row["item_id"] == item_id and row["needs"] == ["steer"]
    wl.apply_conductor_action(CONDUCTOR_A, "decide", item_id=item_id, decision="ok")
    wl.apply_worker_report(CONDUCTOR_A, item_id, status="blocked", summary="next")
    assert all(e.kind != "steer" for e in wl.read_events(CONDUCTOR_A, item_id))


def test_the_crew_log_fold_keeps_the_same_events_as_the_store():
    """A rebuild compares the two by event id, and writes the fold's when they agree."""
    from kiro_crew.crew_log.projection_work import WORK_EVENT_LIMIT, _work_add_event

    item: dict[str, Any] = {"events": []}
    kinds = [("steer", None)] + [("report", "blocked")] * (WORK_EVENT_LIMIT + 5)
    for at, (kind, status) in enumerate(kinds):
        _work_add_event(item, {"id": str(at), "kind": kind, "status": status, "_t": at})
    assert len(item["events"]) == WORK_EVENT_LIMIT and item["events"][0]["kind"] == "steer"
    assert item["events"][1]["id"] == str(len(kinds) - WORK_EVENT_LIMIT + 1)
    _work_add_event(item, {"id": "d", "kind": "decision", "status": None, "_t": len(kinds)})
    assert all(e["kind"] != "steer" for e in item["events"])


def test_a_summary_page_is_cut_by_the_units_kas_counts(monkeypatch):
    monkeypatch.setenv(REPLY_LIMIT_ENV, str(KAS_ANSWER_LIMIT))
    row = {"item_id": "it_0", "needs": ["blocked"], "summary": "\U0001f600" * 400}
    doc = {
        "needs_you": [dict(row, item_id=f"it_{i:08d}") for i in range(40)],
        "next_after": None,
    }
    text = work_board_summary.fit_summary(doc)
    assert len(text.encode("utf-16-le")) // 2 <= 29_000
    assert 0 < len(doc["needs_you"]) < 40 and doc["next_after"]


@pytest.mark.asyncio
async def test_a_worker_whose_seed_waits_on_its_paused_slot_is_not_silent(monkeypatch):
    wl.ensure_conductor(CONDUCTOR_A, goal="fleet")
    item_id = wl.apply_conductor_action(
        CONDUCTOR_A, "create", title="t", acceptance={"kind": "human_approval"}
    )["item"].item_id
    _dispatched("chat-w0", CONDUCTOR_A)
    wl.apply_conductor_action(CONDUCTOR_A, "bind", item_id=item_id, worker_session_key="chat-w0")
    assert (await _read("?summary=true"))["reconcile"]["silent_ids"] == [item_id]
    _SLOTS["chat-w0"]._queue = [{"content": "the seed"}]
    page = await _read("?summary=true")
    assert page["reconcile"]["open_working"] == 1 and page["needs_you"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["verdict", "close"])
async def test_a_settle_never_lands_on_a_report_corrected_in_the_same_second(monkeypatch, action):
    """Stamps have whole seconds: the correction differs only in what it says."""
    from kiro_crew.ledger_writes_fabric import report_identity
    from kiro_crew.mcp_work_eval import JUDGED_REPORT_FIELD

    (item_id,) = _board(1)
    monkeypatch.setattr(wl, "_now_iso", lambda: "2027-01-01T00:00:00Z")
    done = {"status": "done", "summary": "did it"}
    wl.apply_worker_report(CONDUCTOR_A, item_id, **done, artifacts={"commit": "a"})
    (row,) = (await _read("?events=0"))["items"]
    judged = {
        "item_id": item_id,
        "verdict": "pass",
        "acceptance": row["acceptance"],
        JUDGED_REPORT_FIELD: report_identity(row),
    }
    write = routes._write

    def _write(key, asked, cleaned):
        if asked == action:
            wl.apply_worker_report(CONDUCTOR_A, item_id, **done, artifacts={"commit": "b"})
        return write(key, asked, cleaned)

    monkeypatch.setattr(routes, "_write", _write)
    status, answer = await _record(CONDUCTOR_A, {"action": "settle", "items": [judged]})
    assert status == 200, answer
    (refused,) = answer["refused"]
    assert (refused["item_id"], refused["action"]) == (item_id, action)
    assert "reported again" in refused["error"]
    assert wl.read_work_item(CONDUCTOR_A, item_id).state == "open"


@pytest.mark.asyncio
async def test_a_report_the_conductor_answered_is_not_the_conductors_to_act_on():
    """A corrected ``done`` and a decided ``question`` are the worker's again."""
    wl.ensure_conductor(CONDUCTOR_A, goal="fleet")
    ids = []
    for index, status in enumerate(("done", "question")):
        item = wl.apply_conductor_action(
            CONDUCTOR_A, "create", title="t", acceptance={"kind": "human_approval"}
        )["item"]
        worker = f"chat-w{index}"
        _dispatched(worker, CONDUCTOR_A)
        wl.apply_conductor_action(
            CONDUCTOR_A, "bind", item_id=item.item_id, worker_session_key=worker
        )
        wl.apply_worker_report(CONDUCTOR_A, item.item_id, status=status, summary="s")
        ids.append(item.item_id)
    assert (await _read("?summary=true"))["needs_you_total"] == 2
    wl.apply_conductor_action(CONDUCTOR_A, "verdict", item_id=ids[0], verdict="fail", fails=1)
    wl.apply_conductor_action(CONDUCTOR_A, "decide", item_id=ids[1], decision="use b")
    page = await _read("?summary=true")
    assert page["needs_you"] == [] and page["reconcile"]["open_working"] == 2

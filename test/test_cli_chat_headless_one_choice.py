"""``kirocrew chat --headless --until-done``: a reply that ends on one choice.

Driven against the scripted gateway client of ``test_cli_chat_headless.py``.
"""

from __future__ import annotations

from test_cli_chat_headless import BUSY, REPLY, WORKER, FakeGateway, _item, _opts, _run

KEEP_GOING = {"row": {}, "text": "Step B starts after both are done. [OPTIONS: Keep going]"}


def _conductor_run(states, items, monkeypatch, caps=None):
    gw = FakeGateway(states, slot_extra={"crew_mode_agent": "kirocrew-conductor"})
    opts = _opts(mode="conductor", until_done=True, caps=caps or {"idle_grace": 100})
    return _run(opts, gw, monkeypatch, items=items), gw


def test_one_choice_does_not_end_an_until_done_run_whose_items_are_open(monkeypatch):
    # The conductor's turn ended on one choice; its workers run, then sit idle for a
    # read before the wake, and one of them ends on one choice too.
    ended = {"has_options": True, "options": ["Keep going"]}
    states = [dict(KEEP_GOING, worker={"running": True}), dict(KEEP_GOING, worker=ended)]
    seq = iter([[_item("open", f"dashboard:{WORKER}")]] * 3)
    accepted = [_item("accepted", f"dashboard:{WORKER}")]
    r, gw = _conductor_run(states + [BUSY, REPLY], lambda: next(seq, accepted), monkeypatch)
    assert (r.status, r.completed, r.asks) == ("done", True, 0) and gw.i == 3


def test_one_choice_after_the_last_item_is_done(monkeypatch):
    r, _gw = _conductor_run([KEEP_GOING], [_item("accepted")], monkeypatch)
    assert (r.status, r.asks) == ("done", 0)


def test_two_choices_still_ask_while_items_are_open(monkeypatch):
    state = {"row": {}, "text": "Which first? [OPTIONS: A | B]", "worker": {"running": True}}
    r, _gw = _conductor_run([state], [_item("open", f"dashboard:{WORKER}")], monkeypatch)
    assert (r.status, r.asks) == ("asked", 1)


def test_one_choice_asks_once_the_quiet_window_has_passed(monkeypatch):
    # Nothing woke the run, so the choice is what it waits for: asked, not incomplete.
    r, _gw = _conductor_run([KEEP_GOING], [_item("open")], monkeypatch, {"idle_grace": 5})
    assert (r.status, r.asks) == ("asked", 1) and r.wall_s >= 5


def test_a_workers_one_choice_asks_after_the_quiet_window_without_a_root_reply(monkeypatch):
    # The conductor's turn ended without text; the worker's choice still surfaces.
    ended = {"has_options": True, "options": ["Keep going"]}
    caps = {"idle_grace": 5, "timeout": 50}
    items = [_item("open", f"dashboard:{WORKER}")]
    r, _gw = _conductor_run([{"row": {}, "worker": ended}], items, monkeypatch, caps)
    assert (r.status, r.ask_events[0]["slot"]) == ("asked", WORKER) and r.wall_s >= 5


def test_one_choice_asks_at_once_with_no_work_of_the_runs_own(monkeypatch):
    # A plan gate before the first item, and a run without --until-done.
    r, gw = _conductor_run([KEEP_GOING], [], monkeypatch)
    assert r.status == "asked" and gw.i == 0
    working = dict(KEEP_GOING, row={"subagents_running": True})
    assert _run(_opts(), FakeGateway([working]), monkeypatch).status == "asked"
    waits = _run(_opts(until_done=True), FakeGateway([working, BUSY, REPLY]), monkeypatch)
    assert waits.status == "done"

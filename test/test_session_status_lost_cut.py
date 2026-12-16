"""`session_status` over its row bound keeps the gone rows a patrol acts on.

Among gone rows, ``lost`` (re-dispatch it) and ``unknown`` (created, fate
unproven) are action items, while ``closed`` says nothing is left to do. The
union cut keeps open sessions first; these tests pin that, among the rest, a
``lost`` or ``unknown`` row whose key sorts after the closed ones is not the
one dropped. Tree children stay under the bound, so only the union cut acts.
"""

from __future__ import annotations

import asyncio

import pytest
from chat_test_helpers import _make_state
from test_session_status import (  # noqa: F401  (autouse fixtures)
    _child,
    _emitted,
    _enabled,
    _key,
    _rows,
    _slot,
    _status,
    _tree_on,
)

from kiro_crew.dashboard import session_control as sc


class TestTheCutKeepsLostAheadOfClosed:
    @pytest.mark.parametrize(
        "lost_close",
        [None, "reset"],
        ids=["no-close-edge", "recycled-close-edge"],
    )
    def test_a_lost_tree_worker_is_kept_over_closed_ones(self, tmp_path, monkeypatch, lost_close):
        """2 open + 2 closed + 1 lost under a bound of 4; the lost key sorts last."""
        cap = 4
        monkeypatch.setattr(sc, "MAX_SESSION_STATUS_ROWS", cap, raising=False)
        state = _make_state(tmp_path)
        caller = _slot(state, "chat-1")
        for key in ["chat-10", "chat-11"]:
            _emitted(key, caller.key, closed=True)
        lost = "chat-12"
        if lost_close is None:
            _emitted(lost, caller.key, closed=False)
        else:
            _emitted(lost, caller.key, closed=True, reason=lost_close)
        live = [_child(state, f"chat-2{index}", caller).key for index in range(2)]

        out = _status(state, caller)
        rows = _rows(out)
        targets = [row["target"] for row in out["sessions"]]

        assert out["roster_omitted"] == 1
        assert lost in rows, (
            f"session_status over its {cap}-row bound dropped lost worker {lost!r} "
            f"and kept closed rows {[k for k, r in rows.items() if r['status'] == 'closed']}"
        )
        assert rows[lost]["status"] == "lost"
        assert all(rows[key]["status"] == "idle" for key in live)
        assert sum(row["status"] == "closed" for row in rows.values()) == 1
        assert targets == sorted(targets), "the kept rows are listed in key order"

    def test_an_unknown_history_row_is_kept_over_closed_ones(self, tmp_path, monkeypatch):
        """A history-only birth (``unknown``) sorting after closed keys is not dropped."""
        from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

        cap = 4
        monkeypatch.setattr(sc, "MAX_SESSION_STATUS_ROWS", cap, raising=False)
        state = _make_state(tmp_path)
        caller = _slot(state, "chat-1")
        monkeypatch.setattr(sc, "_workspace_name_for_dir", lambda cfg, ws_dir: caller.workspace)
        result = asyncio.run(
            sc.create_session(state, caller_session_key=_key(caller), title="never started")
        )
        unknown = result["target"]
        born = state.get_slot(unknown)
        assert _save_slot_to_history(state, born, closed=True, force=True)
        state._slots.pop(born.key)
        closed = ["chat-!0", "chat-!1"]
        assert all(key < unknown for key in closed), "closed keys sort before the history row"
        for key in closed:
            _emitted(key, caller.key, closed=True)
        live = [_child(state, f"chat-~{index}", caller).key for index in range(2)]

        out = _status(state, caller)
        rows = _rows(out)
        targets = [row["target"] for row in out["sessions"]]

        assert out["roster_omitted"] == 1
        assert unknown in rows, (
            f"session_status over its {cap}-row bound dropped unknown row {unknown!r} "
            f"and kept closed rows {[k for k, r in rows.items() if r['status'] == 'closed']}"
        )
        assert rows[unknown]["status"] == "unknown"
        assert all(rows[key]["status"] == "idle" for key in live)
        assert sum(row["status"] == "closed" for row in rows.values()) == 1
        assert targets == sorted(targets), "the kept rows are listed in key order"

    def test_under_the_bound_lost_and_closed_rows_all_stay(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sc, "MAX_SESSION_STATUS_ROWS", 8, raising=False)
        state = _make_state(tmp_path)
        caller = _slot(state, "chat-1")
        _emitted("chat-10", caller.key, closed=True)
        _emitted("chat-11", caller.key, closed=False)
        _child(state, "chat-20", caller)

        out = _status(state, caller)
        targets = [row["target"] for row in out["sessions"]]

        assert out["roster_omitted"] == 0
        assert targets == ["chat-10", "chat-11", "chat-20"]
        assert [_rows(out)[k]["status"] for k in targets] == ["closed", "lost", "idle"]


class TestTheRealBound:
    """The unpatched bound, with real ``chat-<counter>-<unix s>`` keys.

    The tree read and the closed/lost fold are faked so the union holds more rows
    than the bound without writing hundreds of session logs; the union, the cut
    and the row loop are the real ones. The lost workers were created last, so
    their keys sort after every closed one when the counters share a width.
    """

    @pytest.mark.parametrize("first_counter", [1000, 2], ids=["same-width", "mixed-width"])
    def test_every_lost_worker_is_kept_past_the_bound(self, tmp_path, monkeypatch, first_counter):
        bound = sc.MAX_SESSION_STATUS_ROWS
        n_open, n_lost = 20, 10
        n_closed = bound - n_open
        counters = iter(range(first_counter, first_counter + n_closed + n_lost + n_open))
        state = _make_state(tmp_path)
        caller = _slot(state, "chat-1-1796000000")
        closed = [f"chat-{next(counters)}-{1796000100 + i}" for i in range(n_closed)]
        lost = [f"chat-{next(counters)}-{1796000400 + i}" for i in range(n_lost)]
        live = [
            _child(state, f"chat-{next(counters)}-{1796000500 + i}", caller).key
            for i in range(n_open)
        ]
        folded: list[str] = []

        def gone_lifecycles(slots):
            folded.extend(slots)
            return {
                slot: {"status": "closed", "closed_at": 1} if slot in closed else {"status": "lost"}
                for slot in slots
            }

        monkeypatch.setattr(
            sc, "_created_tree_roster", lambda caller_key: (sorted(closed + lost), "readable")
        )
        monkeypatch.setattr(sc, "_gone_slot_lifecycles", gone_lifecycles)

        out = _status(state, caller)
        rows = _rows(out)

        assert out["roster_omitted"] == n_lost
        assert len(out["sessions"]) == bound
        assert [key for key in lost if key not in rows] == [], "a lost worker was cut"
        assert all(rows[key]["status"] == "lost" for key in lost)
        assert all(rows[key]["status"] == "idle" for key in live)
        assert sum(row["status"] == "closed" for row in rows.values()) == n_closed - n_lost
        assert sorted(folded) == sorted(closed + lost), "every gone tree slot is folded once"

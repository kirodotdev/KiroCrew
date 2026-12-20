"""A restart pass the tool gate refuses tells the person once, in the conductor's chat.

``kirocrew restart`` starts the gateway again without ``--approval yolo``, so the
restart pass (``work_dispatch_batch.restart_unstarted``) is refused "needs a person"
for a conductor with no Trust. Each unstarted item gets its ``decide``, which wakes
nobody; the pass also writes ONE notice row in the conductor's own chat naming how
many items wait, why, and the way forward, so the person is not left with a board
that looks idle. The tool gate itself is unchanged.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_batch_restart_real_writes import (  # noqa: F401 - autouse fixtures
    CONDUCTOR,
    _dispatch,
    _Gateway,
    _live_crew_log,
    _restart,
)

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import gateway_notice as gn
from kiro_crew.dashboard import state as dstate
from kiro_crew.dashboard import work_dispatch_batch as batch

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _rows(monkeypatch, *, raises: bool = False) -> list[dict[str, Any]]:
    """Every row the gateway appends and surfaces in a chat, recorded."""
    rows: list[dict[str, Any]] = []

    def surfaced(state, slot, role, content, cls="", *, meta=None, **_kw):
        if raises:
            raise RuntimeError("the chat could not take the row")
        rows.append(dict(slot=slot.key, role=role, content=content, cls=cls, meta=meta))
        return {}

    monkeypatch.setattr(dstate, "append_and_surface", surfaced)
    return rows


def _refuse(monkeypatch, why: str) -> None:
    async def refused(state, slot, sk, *, answers=None) -> str:
        return why

    monkeypatch.setattr(batch, "_tool_gate_refusal", refused)


def _notices(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        r
        for r in rows
        if r["slot"] == CONDUCTOR
        and r["role"] == "notice"
        and (r["meta"] or {}).get("kind") == batch.RESTART_NOTICE_KIND
    ]


def test_a_refused_restart_pass_writes_one_notice_on_the_conductor_chat(monkeypatch) -> None:
    gateway = _Gateway(monkeypatch)
    ids = _dispatch(gateway, 3)
    rows = _rows(monkeypatch)
    _refuse(monkeypatch, "needs a person")
    assert _restart(gateway) == 0
    (notice,) = _notices(rows)
    assert notice["cls"] == "msg msg-warn"
    assert "3 work items" in notice["content"]
    assert "approval" in notice["content"] and "retry_unbound=true" in notice["content"]
    assert notice["content"] == batch.unstarted_notice(3, "needs a person")
    items = [wl.read_work_item(CONDUCTOR, i) for i in ids]
    assert all(not item.worker_session_key for item in items)  # nothing started
    assert all("(needs a person)" in (item.decision or "") for item in items)  # each says why
    assert gateway.sent == []


def test_the_notice_row_names_its_token_count_and_reason_for_the_dashboard(monkeypatch) -> None:
    """The dashboard words the row from its token (``gatewayNotice.ts``), in the reader's
    language; the English stays the row's content, for channel mirrors and the model."""
    gateway = _Gateway(monkeypatch)
    _dispatch(gateway, 3)
    rows = _rows(monkeypatch)
    _refuse(monkeypatch, "needs a person")
    _restart(gateway)
    (notice,) = _notices(rows)
    assert notice["meta"] == {
        "kind": batch.RESTART_NOTICE_KIND,
        gn.GATEWAY_NOTICE_META_KEY: gn.GATEWAY_NOTICE_BATCH_RESTART_UNSTARTED,
        gn.GATEWAY_NOTICE_ARGS_KEY: {"count": 3, "reason": "needs_person"},
    }
    assert notice["content"] == batch.unstarted_notice(3, "needs a person")


@pytest.mark.parametrize(
    ("why", "reason"),
    [
        ("needs a person", "needs_person"),
        ("hook", "hook"),
        ("denied", "denied"),
        ("held", "held"),
        ("gate error", "gate_error"),
        ("code channel", "close_only"),
        ("channel session", "close_only"),
        ("not recognised", "close_only"),
        ("restricted", "close_only"),
        ("member_scope_denied", "close_only"),
        ("no agent", "other"),
        ("member_identity_unavailable", "other"),
    ],
)
def test_every_refusal_reads_as_one_reason_of_the_closed_set(why: str, reason: str) -> None:
    assert batch.notice_reason(why) == reason
    assert reason in gn.BATCH_RESTART_UNSTARTED_REASONS
    # The card names closing alone exactly where the decide does (``unstarted_decision``).
    assert (reason in gn.BATCH_RESTART_CLOSE_ONLY_REASONS) is (why in batch._CLOSE_ONLY)


def test_the_same_refusal_is_noticed_once_across_restarts(monkeypatch) -> None:
    gateway = _Gateway(monkeypatch)
    _dispatch(gateway, 2)
    gateway.slots[CONDUCTOR]._session_notice_marks = []  # kept on the chat's metadata line
    rows = _rows(monkeypatch)
    _refuse(monkeypatch, "needs a person")
    _restart(gateway)
    _restart(gateway)
    assert len(_notices(rows)) == 1
    _refuse(monkeypatch, "hook")  # another reason is another notice
    _restart(gateway)
    assert [n["content"] for n in _notices(rows)][1:] == [batch.unstarted_notice(2, "hook")]


@pytest.mark.parametrize("why", ["restricted", "denied", "member_scope_denied"])
def test_a_close_only_refusal_names_only_closing(monkeypatch, why: str) -> None:
    text = batch.unstarted_notice(1, why)
    assert "1 work item " in text and "Close them" in text
    assert "retry_unbound" not in text
    assert "retry_unbound" not in batch.unstarted_decision(why)  # one rule for both


def test_every_gate_answer_reads_as_plain_words() -> None:
    for why in ("needs a person", "hook", "denied", "held", "gate error"):
        assert f": {why}." not in batch.unstarted_notice(2, why), why
    assert ": not a known answer." in batch.unstarted_notice(2, "not a known answer")


def test_a_notice_write_that_raises_does_not_stop_the_pass(monkeypatch, caplog) -> None:
    import logging

    gateway = _Gateway(monkeypatch)
    ids = _dispatch(gateway, 2)
    _rows(monkeypatch, raises=True)
    _refuse(monkeypatch, "needs a person")
    with caplog.at_level(logging.INFO, logger="kiro_crew.dashboard.work_dispatch_batch"):
        assert _restart(gateway) == 0
    assert all("(needs a person)" in (wl.read_work_item(CONDUCTOR, i).decision or "") for i in ids)
    said = [r.getMessage() for r in caplog.records]
    assert "batch dispatch: 2 item(s) of a board left unstarted: needs a person" in said
    assert "batch dispatch: 0 unstarted item(s) queued to start after the restart" in said


def test_a_board_with_nothing_unstarted_gets_no_notice(monkeypatch) -> None:
    gateway = _Gateway(monkeypatch)
    _dispatch(gateway, 2)
    assert _restart(gateway) == 2  # admitted: both start
    rows = _rows(monkeypatch)
    _refuse(monkeypatch, "needs a person")
    assert _restart(gateway) == 0
    assert _notices(rows) == []


def test_a_refused_decide_still_gets_the_notice(monkeypatch) -> None:
    """The decides are refused too (no crew-log unit): the reasons are kept in
    memory only, and the notice in the chat is then the one place a person reads it."""
    gateway = _Gateway(monkeypatch)
    ids = _dispatch(gateway, 2)
    rows = _rows(monkeypatch)
    _refuse(monkeypatch, "needs a person")
    monkeypatch.setattr("kiro_crew.session_ledger.newest_work_unit", lambda slot: "")
    _restart(gateway)
    assert not any(wl.read_work_item(CONDUCTOR, i).decision for i in ids)
    assert set(batch.STARTS.failed.get(CONDUCTOR, {})) == set(ids)
    (notice,) = _notices(rows)
    assert "2 work items" in notice["content"]

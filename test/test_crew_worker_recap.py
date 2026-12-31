"""``GET .../crew-workers/{worker}/recap``: one session's recap from records only.

The crewmate Sessions tab expands a row in place and shows this
(``docs/request-for-change/rfc-mate-sessions-folder-or-lineage.md``, "Owner decision:
a click shows the recap in place"). Every line comes from the work item and the
session's own crew-log folds; no model call. Every case names the rule it guards.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from redaction_structured_cases import github_classic

from kiro_crew import crew_mode
from kiro_crew.crew_log.projection_catalogue import Projection
from kiro_crew.members_parts.member_space import DM_SLOT_MODE
from kiro_crew.work_ledger_records import WorkItem

MATE = "dm-ada"


def _yielding(serialize):
    """The state's ``serialize_slots_yielding`` over a stub's synchronous rows."""

    async def serialize_slots_yielding(**kwargs):
        return serialize(**kwargs)

    return serialize_slots_yielding


@pytest.fixture(autouse=True)
def _fresh_roots(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(crew_mode, "_known_roots", set())
    _floor_monkeypatch.setattr(crew_mode, "_known_mate_roots", set())
    _floor_monkeypatch.setattr(crew_mode, "persisted_parents", lambda: {})
    _floor_monkeypatch.setattr(crew_mode, "persisted_tree_slots", lambda: None)
    _floor_monkeypatch.setattr(crew_mode, "_live_cfg", lambda: None)


def _row(key: str, **over: Any) -> dict[str, Any]:
    return {"key": key, "agent": "kirocrew", "agent_kind": "template", "parent": None, **over}


_TREE = [
    _row(MATE, agent="ada", agent_kind="member", mode=DM_SLOT_MODE),
    _row("m1", created_by=MATE, title="Slot title one"),
    _row("m2", created_by="m1", title="Slot title two"),
    _row("croot", agent="kirocrew-conductor"),
    _row("cw", created_by="croot"),
    _row("plain"),
]

_ITEM = WorkItem(
    item_id="it_aaaa1111",
    title="Write the release notes",
    acceptance={"kind": "pr_checks", "pr": 42, "repo": "kirodotdev/KiroCrew"},
    state="open",
    decision="Ship the short version first.",
    worker_session_key="m1",
    status="blocked",
    reason="needs_human",
    summary="Draft done; waiting on the changelog owner.",
    artifacts={"branch": "docs/notes"},
    pr=42,
    last_report_at="2026-11-03T05:00:00Z",
)


def _state(rows: list[dict[str, Any]]) -> Any:
    def serialize_slots(**_k: Any) -> list[dict[str, Any]]:
        out = [dict(r) for r in rows]
        crew_mode.stamp_rows(out)
        return out

    return SimpleNamespace(
        serialize_slots=serialize_slots,
        serialize_slots_yielding=_yielding(serialize_slots),
        get_slot=lambda key: None,
        conversation_log=SimpleNamespace(get_metadata_status=lambda key: ({}, True)),
        _slots={r["key"]: object() for r in rows},
    )


@pytest.fixture
def recap(monkeypatch):
    from kiro_crew.dashboard.handlers import crew_worker_recap, crew_workers

    async def _allow(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(crew_workers, "_deny_app_caller", _allow)
    monkeypatch.setattr(crew_workers, "require_owner_dashboard_request", _allow)
    monkeypatch.setattr(crew_workers, "_closed_workers", lambda root, live: [])
    # The faked boards stand for stores on disk: the lookup reads only a store that exists.
    monkeypatch.setattr(crew_workers, "_store_present", lambda ledger: True)
    monkeypatch.setattr(
        crew_workers, "_ledger_work_items", lambda board: {"m1": _ITEM} if board == MATE else {}
    )
    monkeypatch.setattr(
        crew_worker_recap,
        "_session_folds",
        lambda unit: {"last_turn": "", "approvals": [], "approvals_count": 0, "questions": 0},
    )
    return crew_worker_recap


async def _get(module: Any, state: Any, root: str, worker: str) -> web.Response:
    app = web.Application()
    app["state"] = state
    req = make_mocked_request("GET", "/x", app=app, match_info={"slot": root, "worker": worker})
    return await module.api_crew_worker_recap(req)


@pytest.mark.asyncio
async def test_the_recap_is_the_work_items_own_lines(recap):
    resp = await _get(recap, _state(_TREE), MATE, "m1")
    assert resp.status == 200, resp.text
    body = json.loads(resp.text)
    assert body["title"] == "Write the release notes"
    assert (body["status"], body["reason"], body["state"]) == ("blocked", "needs_human", "open")
    assert body["summary"] == "Draft done; waiting on the changelog owner."
    assert body["decision"] == "Ship the short version first."
    assert body["pr"] == 42
    assert body["pr_url"] == "https://github.com/kirodotdev/KiroCrew/pull/42"
    assert body["artifacts"] == {"branch": "docs/notes"}
    assert body["last_update"] == "2026-11-03T05:00:00Z"
    assert body["ledger_item"] == "it_aaaa1111"


@pytest.mark.asyncio
async def test_a_session_with_no_item_is_its_title_and_nothing_else(recap):
    """The empty state: the slot title, no report lines."""
    resp = await _get(recap, _state(_TREE), MATE, "m2")
    body = json.loads(resp.text)
    assert body["title"] == "Slot title two"
    assert body["summary"] == body["status"] == body["decision"] == body["pr_url"] == ""
    assert body["pr"] is None and body["ledger_item"] == ""


@pytest.mark.asyncio
async def test_a_grandchilds_item_on_its_sub_conductors_ledger_is_found(recap, monkeypatch):
    from kiro_crew.dashboard.handlers import crew_workers

    item = WorkItem(item_id="it_bbbb2222", title="Check links", worker_session_key="m2")
    monkeypatch.setattr(
        crew_workers, "_ledger_work_items", lambda board: {"m2": item} if board == "m1" else {}
    )
    body = json.loads((await _get(recap, _state(_TREE), MATE, "m2")).text)
    assert body["ledger_item"] == "it_bbbb2222" and body["title"] == "Check links"


@pytest.mark.asyncio
async def test_a_session_outside_the_tree_and_a_non_root_are_refused(recap):
    for root, worker, code in (
        (MATE, "cw", "not_a_worker"),
        (MATE, "plain", "not_a_worker"),
        ("croot", "m1", "not_a_worker"),
        ("m1", "m2", "not_crew_mode_root"),
    ):
        resp = await _get(recap, _state(_TREE), root, worker)
        assert resp.status == 404, (root, worker)
        assert json.loads(resp.text)["code"] == code


@pytest.mark.asyncio
async def test_the_recap_keeps_the_owner_gate(monkeypatch):
    from kiro_crew.dashboard.handlers import crew_worker_recap, crew_workers

    async def _allow(*_a: Any, **_k: Any) -> None:
        return None

    async def _deny(*_a: Any, **_k: Any) -> web.Response:
        return web.json_response({"code": "owner_only"}, status=403)

    monkeypatch.setattr(crew_workers, "_deny_app_caller", _allow)
    monkeypatch.setattr(crew_workers, "require_owner_dashboard_request", _deny)
    assert (await _get(crew_worker_recap, _state(_TREE), MATE, "m1")).status == 403
    monkeypatch.setattr(crew_workers, "_deny_app_caller", _deny)
    assert (await _get(crew_worker_recap, _state(_TREE), MATE, "m1")).status == 403


@pytest.mark.asyncio
async def test_the_recap_makes_no_model_call(recap, monkeypatch):
    """Records only: the model-written intent summary and its generator are never reached."""
    from kiro_crew.dashboard import chat_summary

    def _boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the recap must not read or make a model summary")

    for name in dir(chat_summary):
        if not name.startswith("__") and callable(getattr(chat_summary, name)):
            monkeypatch.setattr(chat_summary, name, _boom, raising=False)
    resp = await _get(recap, _state(_TREE), MATE, "m1")
    assert resp.status == 200
    source = open(recap.__file__, encoding="utf-8").read()
    assert "chat_summary" not in source.split('"""', 2)[2]


@pytest.mark.asyncio
async def test_report_text_is_redacted(recap, monkeypatch):
    from kiro_crew.dashboard.handlers import crew_workers

    secret = github_classic(seed=11)
    item = WorkItem(
        item_id="it_cccc3333", title="t", worker_session_key="m1", summary=f"key {secret}"
    )
    monkeypatch.setattr(crew_workers, "_ledger_work_items", lambda board: {"m1": item})
    body = json.loads((await _get(recap, _state(_TREE), MATE, "m1")).text)
    assert body["ledger_item"] == "it_cccc3333"
    assert secret not in body["summary"]


@pytest.mark.asyncio
async def test_text_is_redacted_before_it_is_cut(recap, monkeypatch):
    """A secret that straddles a length cap is removed whole: the cut runs on the
    redacted text, so no prefix of the secret survives it."""
    from kiro_crew.dashboard.handlers import crew_worker_recap, crew_workers

    secret = github_classic(seed=11)
    pad = "x" * (crew_worker_recap.RECAP_TEXT_MAX - 4)
    art_pad = "y" * (crew_worker_recap.RECAP_ARTIFACT_VALUE_MAX - 4)
    item = WorkItem(
        item_id="it_dddd4444",
        title="t",
        worker_session_key="m1",
        summary=pad + secret,
        decision=pad + secret,
        artifacts={"note": art_pad + secret},
    )
    monkeypatch.setattr(crew_workers, "_ledger_work_items", lambda board: {"m1": item})
    body = json.loads((await _get(recap, _state(_TREE), MATE, "m1")).text)
    for text in (body["summary"], body["decision"], body["artifacts"]["note"]):
        assert "ghp_" not in text
    assert len(body["summary"]) <= crew_worker_recap.RECAP_TEXT_MAX
    assert len(body["artifacts"]["note"]) <= crew_worker_recap.RECAP_ARTIFACT_VALUE_MAX


def test_the_pr_link_comes_from_typed_fields_and_never_from_a_bad_repo():
    from kiro_crew.dashboard.handlers import crew_worker_recap as r

    # The typed fields win: the link is built from ``pr`` and the acceptance repo.
    linked = WorkItem(
        artifacts={"pr": "https://github.com/o/n/pull/7"}, pr=9, acceptance={"repo": "o/n"}
    )
    assert r._github_pr_url(linked) == "https://github.com/o/n/pull/9"
    # With no typed number, a reported pull-request link is used.
    assert r._github_pr_url(WorkItem(artifacts={"pr": "https://github.com/o/n/pull/7"})) == (
        "https://github.com/o/n/pull/7"
    )
    for bad in (
        "https://github.com/o/n/tree/pull/7",
        "https://github.com//n/pull/7",
        "https://user@github.com/o/n/pull/7",
        "https://github.com:8443/o/n/pull/7",
        "https://github.com/o/x/../n/pull/7",
        "https://github.com/o/n!/pull/7",
        "https://github.com/o/n/pull/7/files/more",
        "http://github.com/o/n/pull/7",
        "https://github.com.evil/o/n/pull/7",
        "https://github.com/o/n/pull/07",
        "https://github.com/o/n/pull/7?x=1",
        "https://github.com/o/n/pull/7/other",
    ):
        assert r._github_pr_url(WorkItem(artifacts={"pr": bad})) == "", bad
    for repo in ("o/n/x", "evil.com/../x", "", None, "o/"):
        assert r._github_pr_url(WorkItem(pr=9, acceptance={"repo": repo})) == ""
    assert (
        r._github_pr_url(WorkItem(pr=9, acceptance={"repo": "o/n"}))
        == "https://github.com/o/n/pull/9"
    )
    assert r._github_pr_url(WorkItem(artifacts={"x": "https://evil.example/pull/1"})) == ""
    # A branch whose name holds "pull/7" is not a pull request: the real PR wins.
    branch = WorkItem(
        artifacts={"branch": "https://github.com/o/n/tree/pull/7"},
        pr=42,
        acceptance={"repo": "o/n"},
    )
    assert r._github_pr_url(branch) == "https://github.com/o/n/pull/42"
    # The repository's own PR parser takes only the canonical pull-request URL.
    assert r._github_pr_url(WorkItem(artifacts={"pr": "https://github.com/o/n/pull/7/files"})) == ""


def test_the_session_folds_give_last_turn_pending_approvals_and_open_questions(monkeypatch):
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.crew_log import projection_session_memo
    from kiro_crew.dashboard.handlers import crew_worker_recap as r

    values = {
        "timeline": {
            "moments": [
                {"type": "turn/completed", "time": 1_700_000_000_000},
                {"type": "turn/started", "time": 1_700_000_100_000},
            ]
        },
        "approvals": {
            "pending": 1,
            "pending_requests": [{"tool": "Shell", "time": 1_700_000_050_000}],
        },
        "tools": {
            "open_calls": [
                {"name": "mcp_kirocrew_core_ask_question"},
                {"name": "@kirocrew-core/ask_question"},
                {"name": "execute_bash"},
            ]
        },
    }
    calls: list[str] = []

    def one_pass(unit):
        calls.append(unit)
        return SimpleNamespace(
            projection=lambda name: Projection(name=name, seq=1, value=values[name])
        )

    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(projection_session_memo, "fold_session_warm", one_pass)
    out = r._session_folds("unit-1")
    # All three folds come from ONE warm pass.
    assert calls == ["unit-1"]
    assert out["last_turn"].startswith("2023-11-14T22:13:20")
    assert out["approvals_count"] == 1 and out["approvals"][0]["tool"] == "Shell"
    assert out["questions"] == 2
    # No unit, or the crew log off: nothing is read and nothing is claimed.
    assert r._session_folds("")["questions"] == 0
    monkeypatch.setattr(crew_log_emit, "enabled", lambda: False)
    assert r._session_folds("unit-1")["approvals_count"] == 0


def test_a_closed_session_reads_its_newest_saved_unit(monkeypatch):
    """A closed tab has no serving provider: its folds come from the newest unit the
    store holds for its slot, so its last turn and open calls still show."""
    from kiro_crew import session_ledger
    from kiro_crew.crew_log import projection_readers
    from kiro_crew.dashboard.handlers import crew_worker_recap as r
    from kiro_crew.dashboard.handlers import crew_workers

    seen: list[str] = []
    monkeypatch.setattr(projection_readers, "newest_unit_in_succession", lambda slot: f"u-{slot}")
    monkeypatch.setattr(
        session_ledger, "crew_log_units", lambda slot, *a, **k: ("u-old", f"u-{slot}")
    )
    monkeypatch.setattr(
        r,
        "_session_folds",
        lambda unit: seen.append(unit)
        or {
            "last_turn": "2026-11-03T04:00:00+00:00",
            "approvals": [],
            "approvals_count": 0,
            "questions": 1,
        },
    )
    monkeypatch.setattr(crew_workers, "_ledger_work_items", lambda board: {})
    monkeypatch.setattr(
        crew_workers, "_closed_titles", lambda state, keys: {k: ("Closed one", "") for k in keys}
    )
    out = r.build_recap(SimpleNamespace(), MATE, "m9", None, [])
    assert seen == ["u-m9"]
    assert out["title"] == "Closed one" and out["live"] is False
    assert out["last_update"] == "2026-11-03T04:00:00+00:00"
    assert out["open_questions"] == 1


def test_a_permanently_deleted_sessions_units_are_never_read(monkeypatch):
    """The store keeps a deleted session's files; the ledger seam excludes them. A
    unit the seam does not list is never folded, so nothing of it reaches the recap."""
    from kiro_crew import session_ledger
    from kiro_crew.crew_log import projection_readers
    from kiro_crew.dashboard.handlers import crew_worker_recap as r

    monkeypatch.setattr(projection_readers, "newest_unit_in_succession", lambda slot: "u-deleted")
    monkeypatch.setattr(session_ledger, "crew_log_units", lambda slot, *a, **k: ())
    assert r._unit_of(SimpleNamespace(), None, "m9") == ""
    # A deleted newest unit falls back to the newest one the seam still lists.
    monkeypatch.setattr(session_ledger, "crew_log_units", lambda slot, *a, **k: ("u-a", "u-b"))
    assert r._unit_of(SimpleNamespace(), None, "m9") == "u-b"


def test_a_peer_crews_item_never_stands_for_a_local_session(monkeypatch):
    """A remote bind names the peer's slot key, which can equal a local key; the
    local session's own item is the one read, whatever order the board lists them."""
    from kiro_crew.dashboard.handlers import crew_workers, work_ledger_board

    local = WorkItem(item_id="it_local001", title="Local task", worker_session_key="m1")
    peer = WorkItem(
        item_id="it_peer0001",
        title="Peer task",
        worker_session_key="m1",
        worker_instance_id="peer-crew",
    )
    monkeypatch.setattr(work_ledger_board, "task_records", lambda key: (None, [local, peer]))
    assert crew_workers._ledger_work_items(MATE)["m1"].item_id == "it_local001"
    monkeypatch.setattr(work_ledger_board, "task_records", lambda key: (None, [peer]))
    assert crew_workers._ledger_work_items(MATE) == {}


def _sent(sender: str, text: str, ts: str = "2026-11-05T01:00:00Z") -> dict[str, Any]:
    from kiro_crew.dashboard import relay_spans
    from kiro_crew.dashboard.session_control import _SEND_PROVENANCE

    header = _SEND_PROVENANCE.format(caller=sender, via="session_send")
    relay = {
        "senderKey": sender,
        "via": "session_send",
        "envelope": relay_spans.leading_span(header),
    }
    return {"role": "user", "content": header + text, "ts": ts, "meta": {"relay": relay}}


def test_queued_single_task_omits_drain_time():
    from kiro_crew.dashboard.handlers.crew_worker_recap import _last_task
    from kiro_crew.dashboard.session_control import SEND_ORIGIN_META_KEY

    row = _sent(MATE, "Count the blue cards", ts="2026-11-05T09:30:00Z")
    row["meta"][SEND_ORIGIN_META_KEY] = {"slot": MATE, "tab": "bot-tab"}
    assert _last_task([row], {MATE}) == ("Count the blue cards", "")


@pytest.mark.parametrize("closed", [False, True], ids=["live", "saved"])
@pytest.mark.parametrize(
    ("parent_mode", "new_delivery", "expected"),
    [
        ("persistent", False, ""),
        ("persistent", True, "For this worker"),
        ("unreadable", False, "For the parent"),
        ("temporary", False, "For the parent"),
    ],
)
def test_old_fork_hides_only_proved_copies(
    recap, tmp_path, closed, parent_mode, new_delivery, expected
):
    from chat_test_helpers import _make_state

    log = _make_state(tmp_path).conversation_log
    rows = [_sent(MATE, "For the parent")]
    rows[0]["meta"]["mid"] = "copied-id"
    parent = log._path("dashboard:parent")
    header = {"_type": "metadata", "memory_mode": parent_mode}
    parent.write_text(
        ('{"_type":"metadata",\n' if parent_mode == "unreadable" else json.dumps(header) + "\n")
        + json.dumps(rows[0])
        + "\n",
        encoding="utf-8",
    )
    if parent_mode != "unreadable":
        log.read_messages_chained_page("dashboard:parent", limit=0)
    if new_delivery:
        rows.append(_sent(MATE, "For this worker"))
        rows[-1]["meta"]["mid"] = "new-id"
    state = _state(_TREE)
    state.conversation_log = log
    meta = {"_type": "metadata", "forked_from": "dashboard:parent", "fork_direction": "head"}
    log._path("dashboard:m2").write_text(
        "".join(json.dumps(r) + "\n" for r in [meta, *rows]), encoding="utf-8"
    )
    if not closed:
        state.get_slot = lambda key: SimpleNamespace(messages=rows, **meta)
    result = recap.build_recap(state, MATE, "m2", None if closed else _TREE[2], [])
    assert result["summary"] == result["ledger_item"] == ""
    assert result["task"] == expected


@pytest.mark.parametrize("closed", [False, True], ids=["live", "saved"])
def test_old_copy_without_direction_keeps_task_without_reading_parent(
    recap, tmp_path, monkeypatch, closed
):
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    log = state.conversation_log
    meta = {"_type": "metadata", "forked_from": "dashboard:parent"}
    sent = _sent(MATE, "Count the green cards.")
    log._path("dashboard:m2").write_text(
        json.dumps(meta) + "\n" + json.dumps(sent) + "\n", encoding="utf-8"
    )
    monkeypatch.setattr(log, "derive_within_chain", lambda *_: pytest.fail("read parent"))
    slot = None if closed else SimpleNamespace(messages=[sent], **meta)
    assert recap._session_task(state, slot, "m2", {MATE}) == ("Count the green cards.", sent["ts"])


@pytest.mark.parametrize("closed", [False, True], ids=["live", "saved"])
def test_a_kept_fork_whose_marker_row_is_gone_never_reads_its_source(tmp_path, monkeypatch, closed):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.handlers.crew_worker_recap import _session_task

    state = _make_state(tmp_path)
    log = state.conversation_log
    kept = {"_type": "metadata", "forked_from": "dashboard:temp", "fork_copy_end_mid": "gone"}
    task = _sent(MATE, "Task still here")
    log._path("dashboard:kept").write_text(
        json.dumps(kept) + "\n" + json.dumps(task) + "\n", encoding="utf-8"
    )
    monkeypatch.setattr(log, "derive_within_chain", lambda *_: pytest.fail("read temporary source"))
    slot = None if closed else SimpleNamespace(messages=[task], **kept)
    assert _session_task(state, slot, "kept", {MATE}) == ("Task still here", task["ts"])


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [ValueError, RecursionError])
async def test_closed_recap_survives_metadata_decoder_refusal(
    recap, tmp_path, monkeypatch, failure
):
    from chat_test_helpers import _make_state

    from kiro_crew import history_projection
    from kiro_crew.dashboard.handlers import crew_workers

    state = _state(_TREE)
    log = state.conversation_log = _make_state(tmp_path).conversation_log
    log._path("dashboard:gone").write_text(
        '{"_type":"metadata","nested":[[[]]]}\n', encoding="utf-8"
    )

    # A small decoder limit exercises the same refusal without a process-wide
    # recursion-limit change. Other headers still go through the real parser.
    parse = history_projection.parse_metadata_line

    def refuse(raw):
        if b"[[[" in raw:
            raise failure("metadata exceeds decoder limit")
        return parse(raw)

    monkeypatch.setattr(history_projection, "parse_metadata_line", refuse)
    monkeypatch.setattr(crew_workers, "_closed_workers", lambda root, live: ["gone"])
    monkeypatch.setattr(
        recap,
        "_session_folds",
        lambda _: {
            "last_turn": "2026-11-05T01:00:00Z",
            "approvals": [],
            "approvals_count": 0,
            "questions": 1,
        },
    )
    response = await _get(recap, state, MATE, "gone")
    assert response.status == 200
    body = json.loads(response.text)
    assert body["last_update"] == "2026-11-05T01:00:00Z" and body["open_questions"] == 1


@pytest.mark.parametrize("status", ["cold", "indexed", "stale"])
def test_parent_lookup_never_decodes_more_than_one_tail_budget(tmp_path, monkeypatch, status):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.handlers import crew_worker_recap, crew_workers

    log = _make_state(tmp_path).conversation_log
    parent = "dashboard:parent"
    older = "dashboard:older"
    budget = crew_workers.CLOSED_LANE_ROWS
    total = budget + 37
    # The newest member alone is shorter than the budget. A read that gives
    # each member its own budget would also admit the oldest row of the parent.
    for key, numbers in ((older, range(budget)), (parent, range(budget, total))):
        with log._path(key).open("w", encoding="utf-8") as handle:
            handle.write('{"_type":"metadata"}\n')
            for i in numbers:
                row = {"role": "user", "content": "note", "meta": {"mid": str(i)}}
                handle.write(json.dumps(row) + "\n")
    if status != "cold":
        for key in (older, parent):
            log.read_messages_chained_page(key, limit=0)
    monkeypatch.setattr(log, "chained_keys", lambda key: [older, parent])
    if status == "stale":
        with log._path(parent).open("a", encoding="utf-8") as handle:
            handle.write('{"role":"user","content":"later"}\n')
    reads = type(log._read_projection)
    decode = reads._message_record
    calls = 0

    def count(raw):
        nonlocal calls
        calls += 1
        return decode(raw)

    monkeypatch.setattr(reads, "_message_record", staticmethod(count))
    ids = crew_worker_recap._parent_row_ids(log, parent, None, "worker")
    assert calls <= budget, (calls, budget)
    if status == "indexed":
        assert 0 < calls <= budget
        assert {str(total - 1), str(budget - 1)} <= ids and "0" not in ids
    else:
        assert calls == 0 and not ids


def test_a_closed_chat_with_an_unreadable_header_still_shows_its_task(recap, tmp_path):
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    log = state.conversation_log
    log._path("dashboard:m2").write_text(
        '{"_type":"metadata",\n' + json.dumps(_sent(MATE, "Read the notes")) + "\n",
        encoding="utf-8",
    )
    assert not log.get_metadata_status("dashboard:m2")[1]
    assert recap._session_task(state, None, "m2", {MATE})[0] == "Read the notes"


@pytest.mark.asyncio
async def test_a_fork_and_its_copy_each_mark_their_last_copied_row(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import chat_fork
    from kiro_crew.dashboard import chat_persistence as cp
    from kiro_crew.dashboard.handlers.crew_worker_recap import _session_task

    state = _make_state(tmp_path)

    def deliver(slot, text, ts):
        row = _sent(MATE, text, ts)
        slot.append("user", row["content"], "msg msg-u", meta=row["meta"], ts=ts)
        slot.drain()

    async def copy(slot):
        source = await chat_fork.resolve_fork_source(slot, audit_caller="dashboard")
        result = await chat_fork.fork_slot(
            state,
            source,
            at_index=None,
            at_message_id=None,
            direction="head",
            prompt="",
            mode_override=None,
            request_app="",
            origin="user",
            count_user_session=False,
            jev_route_allowed=False,
            folder_principal="owner",
            audit_caller="dashboard",
        )
        return result.slot

    parent = state.get_or_create_slot("parent")
    parent.append("assistant", "Ready", "msg msg-a", ts="2026-11-05T00:00:00Z")
    deliver(parent, "For the parent", "2026-11-05T00:15:00Z")
    # The clock steps back before the fork is created.
    birth = datetime(2026, 11, 5, 0, 10, tzinfo=UTC)
    monkeypatch.setattr(
        "kiro_crew.dashboard.state.datetime",
        SimpleNamespace(now=lambda tz: birth),
    )
    child = await copy(parent)
    assert child.created_at == birth.isoformat()
    assert _session_task(state, child, child.key, {MATE}) == ("", "")
    # The copied task's clock runs ahead of the fork; the new delivery's runs behind.
    deliver(child, "For the child", "2000-01-01T00:10:00Z")
    expected = ("For the child", "2000-01-01T00:10:00Z")
    assert _session_task(state, child, child.key, {MATE}) == expected
    grandchild = await copy(child)
    assert _session_task(state, grandchild, grandchild.key, {MATE}) == ("", "")
    deliver(grandchild, "For the grandchild", "2000-01-01T00:00:00Z")
    assert await cp.save_slot_off_loop(state, grandchild, force=True, best_effort=False)
    restarted = _make_state(tmp_path)
    for slot, task in [
        (child, expected),
        (grandchild, ("For the grandchild", "2000-01-01T00:00:00Z")),
    ]:
        reopened = await cp.rehydrate_slot_from_history_async(restarted, slot.key)
        assert reopened is not None
        assert _session_task(restarted, reopened, slot.key, {MATE}) == task
        assert _session_task(restarted, None, slot.key, {MATE}) == task


@pytest.mark.parametrize("relay", [None, {"senderKey": "other"}], ids=["absent", "different"])
def test_a_restored_composer_row_keeps_the_prior_task(relay):
    from kiro_crew.dashboard.chat_title import RESTORED_TURN_META_KEY
    from kiro_crew.dashboard.handlers.crew_worker_recap import _last_task

    prior = _sent(MATE, "Prior task")
    row = _sent(MATE, "Personal reminder")
    row["meta"] = {RESTORED_TURN_META_KEY: True}
    if relay:
        row["meta"]["relay"] = relay
    assert _last_task([prior, row], {MATE, "other"}) == ("Prior task", prior["ts"])


def test_only_a_restored_queue_entry_needs_a_relay():
    from kiro_crew.dashboard.handlers.crew_worker_recap import _last_task
    from kiro_crew.dashboard.session_control import SEND_ORIGIN_META_KEY

    row = _sent(MATE, "Count the cards")
    del row["meta"]
    assert _last_task([row], {MATE}) == ("Count the cards", row["ts"])
    row["meta"] = {SEND_ORIGIN_META_KEY: {"slot": MATE, "tab": "bot-tab"}}
    assert _last_task([row], {MATE}) == ("Count the cards", "")


def test_a_restored_queue_entry_does_not_show_its_drain_time():
    from kiro_crew.dashboard.chat_title import RESTORED_TURN_META_KEY
    from kiro_crew.dashboard.handlers.crew_worker_recap import _last_task

    row = _sent(MATE, "Delivered after restart")
    row["meta"][RESTORED_TURN_META_KEY] = True
    assert _last_task([row], {MATE}) == ("Delivered after restart", "")


@pytest.mark.parametrize("keep", [1, 2], ids=["marker-rotated-out", "marker-retained"])
def test_a_rotated_fork_uses_the_marked_row_not_its_old_offset(tmp_path, monkeypatch, keep):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.handlers.crew_worker_recap import _session_task

    state = _make_state(tmp_path)
    log = state.conversation_log
    key = "dashboard:worker"
    meta = {
        "_type": "metadata",
        "forked_from": "parent",
        "fork_copy_end_mid": "last-copy",
        "created_at": "2026-11-05T00:00:00Z",
    }
    last = _sent(MATE, "Parent task")
    last["meta"]["mid"] = "last-copy"
    received = _sent(MATE, "Child task")
    rows = [meta, _sent(MATE, "First copy"), last, received]
    path = log._path(key)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", path.stat().st_size - 1)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", keep)
    with log._locked(key):
        log._maybe_rotate(path, key)
    assert len(log.read_messages_chained_tail(key, 2000)) == keep
    assert _session_task(state, None, "worker", {MATE}) == ("Child task", received["ts"])


@pytest.mark.parametrize("fork", [False, True], ids=["plain", "forked"])
def test_a_task_in_the_newest_files_archive_beats_an_older_files_task(tmp_path, monkeypatch, fork):
    from kiro_crew.dashboard.handlers import crew_workers
    from kiro_crew.dashboard.handlers.crew_worker_recap import _session_task
    from kiro_crew.history import ConversationLog

    monkeypatch.setattr(crew_workers, "CLOSED_LANE_ROWS", 40)
    log = ConversationLog(base_dir=tmp_path / "sessions")
    state = SimpleNamespace(conversation_log=log)

    def steps(hour: int, count: int) -> list[dict[str, Any]]:
        ts = f"2026-11-05T{hour:02d}:00:"
        return [{"role": "tool", "content": "s", "ts": f"{ts}{n:02d}Z"} for n in range(count)]

    def save(name: str, hour: int, rows: list[dict[str, Any]], **extra: Any) -> Any:
        head = {"_type": "metadata", "tab_id": "tab", "created_at": f"2026-11-05T{hour:02d}:00:00Z"}
        head.update(extra, last_consolidated=len(rows))
        path = log._path(f"dashboard:{name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in [head, *rows]), encoding="utf-8")
        return path

    save("chat-0", 1, [_sent(MATE, "Old task"), *steps(1, 38)])
    copy = _sent(MATE, "Parent task", ts="2026-11-05T02:00:00Z")
    copy["meta"]["mid"] = "last-copy"
    received = _sent(MATE, "New task", ts="2026-11-05T02:00:01Z")
    marks = {"forked_from": "parent", "fork_copy_end_mid": "last-copy"} if fork else {}
    path = save("chat-1", 2, [copy, received, *steps(3, 10)], **marks)
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", path.stat().st_size - 1)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 5)
    with log._locked("dashboard:chat-1"):
        log._maybe_rotate(path, "dashboard:chat-1")
    assert log.chained_keys("dashboard:chat-1") == ["dashboard:chat-0", "dashboard:chat-1"]
    assert "New task" not in path.read_text(encoding="utf-8")

    assert _session_task(state, None, "chat-1", {MATE}) == ("New task", received["ts"])


def test_a_trimmed_live_fork_shows_its_unsaved_task_when_the_marker_is_on_disk(recap, monkeypatch):
    marker = _sent(MATE, "Parent task")
    marker["meta"]["mid"] = "copy-end"
    saved = _sent(MATE, "Earlier child task")
    saved["meta"]["mid"] = "saved-child-task"
    _closed_with(monkeypatch, [marker, saved])
    state = _state(_TREE)
    slot = SimpleNamespace(
        forked_from="parent",
        fork_copy_end_mid="copy-end",
        messages=[saved, _sent(MATE, "Latest child task")],
    )
    state.get_slot = lambda key: slot
    assert recap.build_recap(state, MATE, "m2", _TREE[2], [])["task"] == "Latest child task"
    # The rewind leaves one row with no id, so it cannot be proved copied.
    slot._pending_rewrite = True
    slot.messages = [_sent(MATE, "Earlier parent task")]
    assert recap.build_recap(state, MATE, "m2", _TREE[2], [])["task"] == "Earlier parent task"


def test_a_pending_fork_reads_past_its_own_marker_on_disk(recap, monkeypatch):
    state = _state(_TREE)
    state.get_slot = lambda key: SimpleNamespace(
        forked_from="parent-fork",
        fork_copy_end_mid="child-copy",
        window_pending=True,
        sidebar_messages=lambda: pytest.fail("read the restore preview"),
    )
    last = _sent(MATE, "For the parent fork")
    last["meta"]["mid"] = "child-copy"
    rows = [last]
    _closed_with(monkeypatch, rows)
    assert recap.build_recap(state, MATE, "m2", _TREE[2], [])["task"] == ""
    rows.append(_sent(MATE, "For the new fork"))
    assert recap.build_recap(state, MATE, "m2", _TREE[2], [])["task"] == "For the new fork"


def test_a_mixed_sender_batch_keeps_the_prior_task():
    from kiro_crew.dashboard.handlers.crew_worker_recap import _last_task

    prior = _sent(MATE, "Prior task")
    batch = {
        "role": "user",
        "content": "[2 queued messages merged]\n\n"
        + _sent(MATE, "First")["content"]
        + "\n\n"
        + _sent("sibling", "Second")["content"],
        "ts": "2026-11-05T03:00:00Z",
    }
    assert _last_task([prior, batch], {MATE}) == ("Prior task", prior["ts"])


def _closed_with(monkeypatch, rows: list[dict[str, Any]]) -> None:
    from kiro_crew.dashboard.handlers import crew_workers

    monkeypatch.setattr(crew_workers, "_closed_rows", lambda state, key: rows)


@pytest.mark.asyncio
async def test_a_session_with_no_report_shows_the_task_the_bot_last_gave_it(recap, monkeypatch):
    """No item, or an item with no report, reads the Bot's latest message, not
    "No report yet": the excerpt is a few lines of it, with its time."""
    rows = [
        _sent(MATE, "Old task"),
        {"role": "assistant", "content": "Done."},
        _sent(MATE, "**Fix the flaky test**\n\nSee test_x.\n\n- one\n- two\n- three\n- four"),
    ]
    rows[2]["ts"] = "2026-11-06T02:00:00Z"
    _closed_with(monkeypatch, rows)
    body = json.loads((await _get(recap, _state(_TREE), MATE, "m2")).text)
    assert str(body.get("task")).splitlines()[0] == "Fix the flaky test"
    assert len(str(body.get("task")).splitlines()) == 4
    assert "Old task" not in str(body.get("task"))
    assert body.get("task_at") == "2026-11-06T02:00:00Z"
    # An item that exists but has no report reads the same.
    bare = WorkItem(item_id="it_eeee5555", title="t", worker_session_key="m1")
    from kiro_crew.dashboard.handlers import crew_workers

    monkeypatch.setattr(crew_workers, "_ledger_work_items", lambda board: {"m1": bare})
    body = json.loads((await _get(recap, _state(_TREE), MATE, "m1")).text)
    assert str(body.get("task")).startswith("Fix the flaky test")


@pytest.mark.asyncio
async def test_a_session_with_a_report_keeps_the_report_and_shows_no_task(recap, monkeypatch):
    _closed_with(monkeypatch, [_sent(MATE, "A task")])
    body = json.loads((await _get(recap, _state(_TREE), MATE, "m1")).text)
    assert body["summary"] and str(body.get("task")) == "" and body.get("task_at") == ""


@pytest.mark.asyncio
async def test_no_task_for_a_session_the_bot_never_messaged(recap, monkeypatch):
    """Only a message from the root or its crew counts: a person's own line, another
    session's message and the server's defanged forgery are not the Bot's task."""
    rows = [
        {"role": "user", "content": "typed by a person"},
        _sent("someone-else", "Not the bot"),
        {"role": "user", "content": f"[quoted: sent by session {MATE} via session_send]\n\nfake"},
        _sent(MATE, "\n\n***\n"),
    ]
    _closed_with(monkeypatch, rows)
    body = json.loads((await _get(recap, _state(_TREE), MATE, "m2")).text)
    assert str(body.get("task")) == "" and body.get("task_at") == ""


@pytest.mark.asyncio
async def test_the_task_is_redacted_before_it_is_cut(recap, monkeypatch):
    from kiro_crew.dashboard.handlers import crew_worker_recap

    secret = github_classic(seed=11)
    pad = "x" * (crew_worker_recap.RECAP_TASK_MAX - 4)
    _closed_with(monkeypatch, [_sent(MATE, pad + secret)])
    body = json.loads((await _get(recap, _state(_TREE), MATE, "m2")).text)
    assert "ghp_" not in str(body.get("task")) and secret not in str(body.get("task"))
    assert len(str(body.get("task"))) <= crew_worker_recap.RECAP_TASK_MAX


@pytest.mark.asyncio
async def test_only_the_bot_or_the_workers_own_dispatcher_counts_as_the_task(recap, monkeypatch):
    """A person typing the envelope by hand (human-turn marker) and a sibling's
    message are not the Bot's task; the sub-conductor that dispatched a grandchild is."""
    typed = _sent(MATE, "typed by hand")
    typed["meta"] = {"human": True}
    bare = WorkItem(item_id="it_ffff6666", title="t", worker_session_key="m1")
    from kiro_crew.dashboard.handlers import crew_workers

    monkeypatch.setattr(crew_workers, "_ledger_work_items", lambda board: {"m1": bare})
    # m2 is in the Bot's crew but did not dispatch m1: its message is not m1's task.
    _closed_with(monkeypatch, [_sent("m2", "From another crew member"), typed])
    body = json.loads((await _get(recap, _state(_TREE), MATE, "m1")).text)
    assert str(body.get("task")) == ""
    _closed_with(monkeypatch, [_sent("m1", "From my dispatcher"), typed])
    body = json.loads((await _get(recap, _state(_TREE), MATE, "m2")).text)
    assert str(body.get("task")) == "From my dispatcher"


@pytest.mark.asyncio
async def test_a_live_session_reads_the_task_from_its_own_window(recap, monkeypatch):
    from kiro_crew.dashboard.handlers import crew_workers

    monkeypatch.setattr(crew_workers, "_closed_rows", lambda state, key: pytest.fail("read"))
    state = _state(_TREE)
    state.get_slot = lambda key: SimpleNamespace(messages=[_sent(MATE, "Live task")])
    body = json.loads((await _get(recap, state, MATE, "m2")).text)
    assert str(body.get("task")) == "Live task"


@pytest.mark.asyncio
async def test_a_fenced_example_is_one_line_and_leaves_room_for_the_instruction(recap, monkeypatch):
    text = "```diff\n-a\n+b\n-c\n+d\n```\n\nApply this diff to x.py and run the tests."
    _closed_with(monkeypatch, [_sent(MATE, text)])
    body = json.loads((await _get(recap, _state(_TREE), MATE, "m2")).text)
    assert str(body.get("task")).splitlines() == [
        "(diff)",
        "Apply this diff to x.py and run the tests.",
    ]


@pytest.mark.asyncio
async def test_a_live_session_whose_window_is_pending_reads_its_transcript(recap, monkeypatch):
    """A pending window's restore tail can hold no envelope, and has no human-turn
    marker: the task comes from the bounded transcript, as for a closed session."""
    typed = _sent(MATE, "typed by hand")
    typed["meta"] = {"human": True}
    _closed_with(monkeypatch, [_sent(MATE, "The real task"), typed])
    state = _state(_TREE)
    tail = [_sent(MATE, "typed by hand")] + [{"role": "tool", "content": "x"}] * 3
    state.get_slot = lambda key: SimpleNamespace(
        window_pending=True, sidebar_messages=lambda: tail, messages=[]
    )
    body = json.loads((await _get(recap, state, MATE, "m2")).text)
    assert str(body.get("task")) == "The real task"


@pytest.mark.asyncio
async def test_a_live_window_with_no_envelope_left_reads_its_transcript(recap, monkeypatch):
    _closed_with(monkeypatch, [_sent(MATE, "Older task")])
    state = _state(_TREE)
    state.get_slot = lambda key: SimpleNamespace(messages=[{"role": "tool", "content": "x"}])
    body = json.loads((await _get(recap, state, MATE, "m2")).text)
    assert str(body.get("task")) == "Older task"


@pytest.mark.asyncio
async def test_a_closed_grandchild_reads_its_sub_conductors_task(recap, monkeypatch):
    """A closed session has no row: its dispatcher comes from the saved session tree,
    so a closed grandchild still shows the task its sub-conductor gave it."""
    from kiro_crew.dashboard.handlers import crew_worker_recap, crew_workers

    monkeypatch.setattr(crew_workers, "_closed_workers", lambda root, live: ["gone"])
    monkeypatch.setattr(
        crew_worker_recap, "_saved_parent", lambda key: "m1" if key == "gone" else ""
    )
    _closed_with(monkeypatch, [_sent("m1", "Task from the sub-conductor"), _sent("m2", "Not mine")])
    body = json.loads((await _get(recap, _state(_TREE), MATE, "gone")).text)
    assert body["live"] is False
    assert str(body.get("task")) == "Task from the sub-conductor"


def test_the_saved_parent_is_the_session_trees_parent_slot(monkeypatch):
    from kiro_crew.crew_log import session_tree_projection
    from kiro_crew.dashboard.handlers import crew_worker_recap

    tree = SimpleNamespace(
        seeded_for_current_store=True,
        nodes=lambda: {"gone": SimpleNamespace(parent_slot="m1")},
    )
    monkeypatch.setattr(session_tree_projection, "projection", lambda: tree)
    assert crew_worker_recap._saved_parent("gone") == "m1"
    assert crew_worker_recap._saved_parent("other") == ""
    tree.seeded_for_current_store = False
    assert crew_worker_recap._saved_parent("gone") == ""

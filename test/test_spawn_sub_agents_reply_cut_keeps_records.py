"""A ``spawn_sub_agents`` reply over the response cap keeps its closing records.

The dispatcher's ``build_tool_response`` cuts the TAIL off a reply over
``MAX_RESPONSE_LEN``, where the refused (``spawn_errors``) and deferred (``queued``)
members are recorded; six Chinese reports (JSON escapes each character to six) fill it.
No clock: the gateway is a fake answering at once.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.spawn import _SubAgentsStep
from kiro_crew.validation import MAX_RESPONSE_LEN, build_tool_response

# Under the inline summary threshold (3,000), so each report is carried whole.
REPORT = ("调研结论：该模块的接口设计合理，但缓存失效策略需要改进。" * 200)[:2900]
REFUSAL = "agent_not_found: no agent named 'reviewr'; available: reviewer, researcher"
DEFERRED = {
    "done": False,
    "queued": True,
    "reason": "memory",
    "reason_detail": "Waiting for memory: 1.2 GB free, 2.0 GB needed.",
}


def _framed(monkeypatch, posts: list[dict], status: dict[str, dict]) -> tuple[str, list[str]]:
    """What the Bot reads (the framed reply) and the members the call marks collected."""
    answers = iter(posts)
    marked: list[str] = []

    def post(path, body=None, **_kw):
        if path == "/api/spawn":
            return next(answers)
        if path == "/api/spawn/mark-collected":
            marked.extend(body["ids"])
        return {"ok": True}

    def get(path, **_kw):
        return status[path.split("?")[0].rsplit("/", 1)[-1]]

    monkeypatch.setattr(mcp_core, "_post", post)
    monkeypatch.setattr(mcp_core, "_get", get)
    monkeypatch.setattr(mcp_core, "sel", MagicMock())
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:chat-1")
    agents = [{"prompt": f"task {i + 1}"} for i in range(len(posts))]
    raw = mcp_core._call_tool("spawn_sub_agents", {"agents": agents})
    return build_tool_response(raw)["content"][0]["text"], raw


def _records(text: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for block in text.split("\n\n"):
        try:
            record = json.loads(block)
        except ValueError:
            continue
        out.setdefault(record.get("status", ""), []).append(record)
    return out


def _wide_wave() -> tuple[list[dict], dict[str, dict]]:
    ids = [f"a{i}" for i in range(1, 8)]
    posts = [{"id": aid} for aid in ids] + [{"error": REFUSAL}]
    status = {aid: {"done": True, "result": REPORT} for aid in ids[:6]}
    status["a7"] = DEFERRED
    return posts, status


def test_a_refused_and_a_deferred_member_reach_the_bot_past_a_full_reply(monkeypatch):
    posts, status = _wide_wave()
    framed, _ = _framed(monkeypatch, posts, status)
    assert len(framed) <= MAX_RESPONSE_LEN + len("\n…[response truncated]")
    records = _records(framed)
    assert records.get("spawn_errors") == [
        {"status": "spawn_errors", "errors": [f"task 8: {REFUSAL}"]}
    ], framed[-300:]
    (queued,) = records.get("queued", [{}])
    assert list(queued.get("agents", {})) == ["a7"], framed[-300:]
    assert "Do not spawn them again" in queued["note"]
    carried = records.get("completed", [])
    assert 1 <= len(carried) <= 6 and all(r["text"] == REPORT for r in carried)


def test_every_member_marked_carried_is_whole_in_the_framed_reply():
    """The members the call will mark collected are judged against the cut it makes:
    each one's block is whole in the framed text, and none past the cut is marked."""
    results = [json.dumps({"id": f"a{i}", "status": "completed", "text": REPORT}) for i in range(6)]
    records = [json.dumps({"status": "spawn_errors", "errors": [REFUSAL]})]
    block_of = {f"a{i}": i for i in range(6)}
    reply, carried = _SubAgentsStep._fit_reply(results, records, block_of)
    framed = build_tool_response(reply)["content"][0]["text"]
    assert framed == reply
    assert carried and len(carried) < len(block_of)
    for aid, i in block_of.items():
        assert (results[i] in framed) == (aid in carried), aid


def test_a_reply_under_the_cap_is_unchanged(monkeypatch):
    """Two members, one refused: the framed reply is the plain join of the blocks."""
    framed, raw = _framed(
        monkeypatch,
        [{"id": "a1"}, {"error": REFUSAL}],
        {"a1": {"done": True, "result": "short report"}},
    )
    assert framed == raw
    assert [*_records(framed)] == ["completed", "spawn_errors"]


def test_a_full_reply_with_no_records_is_cut_as_before(monkeypatch):
    ids = [f"a{i}" for i in range(1, 8)]
    framed, raw = _framed(
        monkeypatch,
        [{"id": aid} for aid in ids],
        {aid: {"done": True, "result": REPORT} for aid in ids},
    )
    assert framed == build_tool_response(raw)["content"][0]["text"]
    assert framed.endswith("…[response truncated]")

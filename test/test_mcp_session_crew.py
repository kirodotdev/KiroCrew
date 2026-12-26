"""The MCP half of ``crew=`` (``mcp_session_crew``) and the switch (``remote_dispatch``).

Each tool body is driven with a recording client: what it sends on which route,
and what it renders for a success and for a refusal. The gateway's own checks are
covered by ``test_session_control_crew.py``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from session_once_helpers import without_once_fields

from kiro_crew import mcp_session_crew as tools
from kiro_crew import remote_dispatch
from kiro_crew.mcp_tools.dashboard_client import DashboardError
from kiro_crew.validation import MAX_RESPONSE_LEN, sanitize_response


class _Client:
    """Records every call; answers *reply*, or raises *refuse* as a DashboardError."""

    def __init__(self, reply: dict[str, Any] | None = None, refuse: dict | None = None) -> None:
        self.reply = reply or {}
        self.refuse = refuse
        self.calls: list[tuple[str, str, Any]] = []

    def _answer(self) -> dict[str, Any]:
        if self.refuse is not None:
            raise DashboardError(self.refuse)
        return self.reply

    def post(
        self, path: str, body: dict, *, session_key: str = "", timeout: float | None = None
    ) -> dict[str, Any]:
        # Create and send post once per call; the rest of their body is pinned here.
        once = "request_id" in body
        self.calls.append(("POST", path, without_once_fields(body) if once else body))
        return self._answer()

    def get(self, path: str, *, session_key: str = "") -> dict[str, Any]:
        self.calls.append(("GET", path, None))
        return self._answer()


def _ctx(client: _Client) -> Any:
    return SimpleNamespace(client=client, caller_key="dashboard:chat-1")


_REFUSAL = {"error": "nope", "code": "crew_owner_unverifiable"}


# ── schema overlay ───────────────────────────────────────────────────────────


def test_the_overlay_adds_crew_only_when_enabled_and_never_mutates_its_input():
    rows = [
        {"name": "session_send", "inputSchema": {"properties": {"target": {}}}},
        {"name": "chat_folder_tree", "inputSchema": {"properties": {}}},
    ]
    assert tools.with_crew_schema(rows, False) is rows
    out = tools.with_crew_schema(rows, True)
    assert "crew" in out[0]["inputSchema"]["properties"]
    assert "crew" not in out[1]["inputSchema"]["properties"]
    assert "crew" not in rows[0]["inputSchema"]["properties"]


# ── create ───────────────────────────────────────────────────────────────────


def test_create_sends_only_the_crew_fields_and_renders_the_key():
    client = _Client({"target": "chat-77", "crew_name": "lab", "title": "w", "agent": "worker"})
    out = tools.run_crew_create({"crew": "lab", "title": "w", "agent": "worker"}, _ctx(client))
    assert client.calls == [
        ("POST", "/api/session-control/create", {"crew": "lab", "title": "w", "agent": "worker"})
    ]
    assert "`chat-77`" in out and "crew `lab`" in out and "`worker`" in out


def test_create_names_the_model_the_crew_stored_and_only_then():
    stored = {"target": "chat-77", "crew_name": "lab", "model": "claude-sonnet-4.5"}
    out = tools.run_crew_create({"crew": "lab", "model": "sonnet"}, _ctx(_Client(stored)))
    assert "crew `lab` on model `claude-sonnet-4.5`. It is empty" in out
    unpinned = {"target": "chat-77", "crew_name": "lab", "model": ""}
    assert "on model" not in tools.run_crew_create({"crew": "lab"}, _ctx(_Client(unpinned)))


def _bound_create(**reply: Any) -> str:
    resp = {"target": "chat-77", "work_item_id": "it_0000abcd", **reply}
    return tools.run_crew_create({"crew": "lab", "work_item": "it_0000abcd"}, _ctx(_Client(resp)))


def test_a_bound_create_ends_with_the_patrol_outcome():
    """M4: a bound worker's reports are pulled on the patrol tick, so the reply says
    whether one runs, and how to arm one when none does."""
    armed = _bound_create(patrol="armed", patrol_reason="no-loop")
    assert armed.endswith(" patrol=armed (no-loop)")
    refused = _bound_create(patrol="refused", patrol_reason="user-stopped", patrol_note="Arm one.")
    assert refused.endswith(" patrol=refused (user-stopped). Arm one.")
    silent = _bound_create()
    assert (
        'patrol=unknown. No patrol runs on your session. Arm one yourself with monitor_start watch="work-ledger"'
        in silent
    )


def test_a_plain_crew_create_says_nothing_about_a_patrol():
    out = tools.run_crew_create({"crew": "lab"}, _ctx(_Client({"target": "chat-77"})))
    assert "patrol=" not in out


def test_create_reports_a_failed_rename():
    client = _Client({"target": "chat-77", "crew": "inst", "title_error": "rename failed"})
    out = tools.run_crew_create({"crew": "inst"}, _ctx(client))
    assert "title was not set: rename failed" in out


def test_create_refuses_a_local_only_field_before_sending():
    client = _Client()
    out = tools.run_crew_create({"crew": "lab", "folder": "f"}, _ctx(client))
    assert out.startswith("Error:") and "folder" in out
    assert client.calls == []


def test_create_forwards_agent_kind_for_the_gateway_to_judge():
    client = _Client({"target": "chat-77", "crew": "inst"})
    args = {"crew": "lab", "agent": "kirocrew-worker", "agent_kind": "template"}
    tools.run_crew_create(args, _ctx(client))
    assert client.calls == [("POST", "/api/session-control/create", args)]


def test_create_renders_a_refusal():
    out = tools.run_crew_create({"crew": "lab"}, _ctx(_Client(refuse=_REFUSAL)))
    assert out.startswith("Error: could not create a session on that crew: nope")


# ── send ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "steer, reply, phrase",
    [
        (False, {"steered": False}, "delivered (queued if busy)"),
        (True, {"steered": True}, "steered into its running turn"),
        (True, {"steered": False}, "could not steer"),
    ],
)
def test_send_renders_what_the_crew_did(steer, reply, phrase):
    client = _Client({"target": "chat-77", "crew": "inst", **reply})
    args = {"crew": "lab", "target": "chat-77", "message": "go"}
    if steer:
        args["steer"] = True
    out = tools.run_crew_send(args, _ctx(client))
    assert phrase in out
    sent = client.calls[0][2]
    assert sent["message"] == "go" and sent.get("steer", False) is steer


def test_send_renders_a_refusal():
    out = tools.run_crew_send(
        {"crew": "lab", "target": "t", "message": "m"}, _ctx(_Client(refuse=_REFUSAL))
    )
    assert out.startswith("Error: could not send to that crew session")


# ── read ─────────────────────────────────────────────────────────────────────


def test_read_builds_the_query_and_renders_messages():
    client = _Client(
        {
            "target": "chat-77",
            "crew_name": "lab",
            "title": "w",
            "running": True,
            "messages": [{"role": "assistant", "content": "hi"}, "junk"],
        }
    )
    out = tools.run_crew_read({"crew": "lab", "target": "chat-77", "limit": 5}, _ctx(client))
    assert client.calls == [
        ("GET", "/api/session-control/read?target=chat-77&crew=lab&limit=5", None)
    ]
    assert "still working" in out and "[assistant] hi" in out


def test_read_renders_an_empty_transcript():
    client = _Client({"target": "chat-77", "crew": "inst", "messages": []})
    out = tools.run_crew_read({"crew": "lab", "target": "chat-77"}, _ctx(client))
    assert "idle" in out and "No messages yet." in out


def test_read_passes_since_through_and_renders_the_cursor():
    client = _Client(
        {
            "target": "chat-77",
            "crew_name": "lab",
            "total": 5,
            "next_since": 5,
            "messages": [{"index": 4, "role": "assistant", "content": "hi"}],
        }
    )
    out = tools.run_crew_read({"crew": "lab", "target": "chat-77", "since": 3}, _ctx(client))
    assert client.calls == [
        ("GET", "/api/session-control/read?target=chat-77&crew=lab&limit=20&since=3", None)
    ]
    assert "[4] [assistant] hi" in out and "total=5" in out
    assert "Pass since=5 on your next read" in out


def test_read_says_why_a_running_tail_has_no_cursor():
    client = _Client({"target": "chat-77", "running": True, "total": 3, "messages": []})
    out = tools.run_crew_read({"crew": "lab", "target": "chat-77"}, _ctx(client))
    assert "No cursor while it is still working" in out and "Pass since" not in out


def _page(first: int, count: int, row_chars: int, fill: str = "x", **resp: Any) -> dict[str, Any]:
    rows = [
        {"index": i, "role": "assistant", "content": f"r{i} " + fill * row_chars}
        for i in range(first, first + count)
    ]
    return {"target": "chat-2", "crew": "c1", "title": "w", "messages": rows, **resp}


@pytest.mark.parametrize("limit,row_chars", [(20, 4000), (25, 4000), (50, 3000), (100, 2000)])
def test_a_tail_read_past_the_cut_keeps_its_newest_row_and_cursor(limit, row_chars):
    resp = _page(0, limit, row_chars, running=False, total=limit, next_since=limit)
    out = tools.run_crew_read(
        {"crew": "c1", "target": "chat-2", "limit": limit}, _ctx(_Client(resp))
    )
    sent = sanitize_response(out)
    assert sent == out
    assert f"[{limit - 1}] [assistant] r{limit - 1} " + "x" * row_chars + "\n" in sent
    assert sent.endswith(f"Pass since={limit} on your next read to see only what is new.")
    assert ("[0] [assistant] r0 " in sent) is (limit == 20)


def test_a_since_read_past_the_cut_resumes_at_the_first_row_it_leaves_out():
    resp = _page(10, 50, 3000, running=True, total=60, next_since=60)
    out = tools.run_crew_read(
        {"crew": "c1", "target": "chat-2", "limit": 50, "since": 10}, _ctx(_Client(resp))
    )
    assert sanitize_response(out) == out
    kept = [line for line in out.splitlines() if line.startswith("[")]
    assert kept[0].startswith("[10] ") and len(kept) < 50
    assert out.endswith(f"Pass since={10 + len(kept)} on your next read to see only what is new.")


# U+0344 is one character in the row and two once the reply is NFC-normalized.
@pytest.mark.parametrize("fill", ["x", "\u0344"], ids=["ascii", "nfc-lengthened"])
def test_one_row_past_the_cut_alone_is_cut_short_and_keeps_the_reply_cursor(fill):
    resp = _page(0, 1, MAX_RESPONSE_LEN, fill, running=True, total=1)
    out = tools.run_crew_read({"crew": "c1", "target": "chat-2"}, _ctx(_Client(resp)))
    sent = sanitize_response(out)
    assert sent.startswith("\U0001f4d6 `chat-2`") and "\n[0] [assistant] r0 " in sent
    assert " …[truncated]\n" in sent
    assert sent.endswith("No cursor while it is still working: read again without since.")


def test_a_tail_read_on_kas_keeps_its_newest_rows_under_the_budget_the_route_names():
    """KAS files a tool result at its own, smaller cut, so the route names a smaller budget."""
    from kiro_crew.skills_body_reads import KAS_SKILL_READ_CAPACITY

    resp = _page(0, 20, 4000, running=False, total=20, next_since=20)
    ask = {"crew": "c1", "target": "chat-2"}
    whole = tools.run_crew_read(ask, _ctx(_Client(resp)))
    out = tools.run_crew_read(ask, _ctx(_Client({**resp, "read_budget": KAS_SKILL_READ_CAPACITY})))
    sent = sanitize_response(out)
    assert sent == out and len(sent) <= KAS_SKILL_READ_CAPACITY < len(whole)
    assert "[19] [assistant] r19 " + "x" * 4000 + "\n" in sent
    assert "[0] [assistant] r0 " in whole and "[0] [assistant] r0 " not in sent
    assert sent.endswith("Pass since=20 on your next read to see only what is new.")


def test_a_since_read_on_kas_resumes_at_the_first_row_it_leaves_out():
    from kiro_crew.skills_body_reads import KAS_SKILL_READ_CAPACITY

    resp = _page(10, 20, 4000, running=True, total=30, next_since=30)
    out = tools.run_crew_read(
        {"crew": "c1", "target": "chat-2", "since": 10},
        _ctx(_Client({**resp, "read_budget": KAS_SKILL_READ_CAPACITY})),
    )
    assert sanitize_response(out) == out and len(out) <= KAS_SKILL_READ_CAPACITY
    kept = [line for line in out.splitlines() if line.startswith("[")]
    assert kept[0].startswith("[10] ") and 1 < len(kept) < 20
    assert out.endswith(f"Pass since={10 + len(kept)} on your next read to see only what is new.")


def test_read_renders_a_refusal():
    out = tools.run_crew_read({"crew": "lab", "target": "t"}, _ctx(_Client(refuse=_REFUSAL)))
    assert out.startswith("Error: could not read that crew session")


# ── stop and close ───────────────────────────────────────────────────────────


def test_stop_renders_a_stop_and_a_declined_stop():
    sent = tools.run_crew_stop(
        {"crew": "lab", "target": "t"}, _ctx(_Client({"target": "t", "crew": "i"}))
    )
    assert "Stop sent" in sent
    declined = tools.run_crew_stop(
        {"crew": "lab", "target": "t"},
        _ctx(_Client({"target": "t", "crew": "i", "compacting": True})),
    )
    assert "did not stop it" in declined


def test_stop_and_close_render_a_refusal():
    refusing = _ctx(_Client(refuse=_REFUSAL))
    assert tools.run_crew_stop({"crew": "lab", "target": "t"}, refusing).startswith("Error:")
    assert tools.run_crew_close({"crew": "lab", "target": "t"}, refusing).startswith("Error:")


def test_close_posts_and_renders():
    client = _Client({"target": "t", "crew_name": "lab"})
    out = tools.run_crew_close({"crew": "lab", "target": "t"}, _ctx(client))
    assert client.calls == [("POST", "/api/session-control/close", {"crew": "lab", "target": "t"})]
    assert "Closed `t`" in out


# ── the switch ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("value, expected", [(True, True), (False, False)])
def test_the_switch_reads_the_config(monkeypatch, value, expected):
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.work_ledger.remote_dispatch = value
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    assert remote_dispatch.remote_dispatch_enabled() is expected


def test_an_unreadable_config_reads_as_off(monkeypatch):
    from kiro_crew.config.loader import KiroCrewConfig

    def _boom(cls):
        raise OSError("unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_boom))
    assert remote_dispatch.remote_dispatch_enabled() is False

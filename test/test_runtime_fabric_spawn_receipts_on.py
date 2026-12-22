"""A child its own call already returned does not wake the parent chat (B#51).

With the runtime fabric on, ``kirocrew-core`` is a shared stub for every chat, so each
``spawn_sub_agents`` reply is a relayed one. Main confirms a relayed mark from kiro-cli's
frames alone, so a chat on KAS was woken once more for each child. On main the same chat
starts ``kirocrew-core`` itself and is woken 0 times.

The tool, the stdio loop, the ``mark-collected`` route, the ledger, the session handle and
the delivery routes are the real ones. The frames are each harness's captured MCP result
(``test/fixtures/acp_frames``) with this reply's text put in. No model, broker or harness runs.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import test_spawn_sub_agents_relayed_mark as relayed
from test_spawn_sub_agents_relayed_mark import (  # noqa: F401 -- the imports register fixtures
    _DASHBOARD_TAB,
    _SLACK_TAB,
    CHANNEL,
    SCOPE,
    TOOL_CALL,
    _channel_parent,
    _children,
    _drive_tab_parent,
    _framing_undetected,
    _relayed_mark,
    _run_tool,
    _taken,
    done,
)

from kiro_crew import mcp_core, subagent_read_collected
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.acp_backends import ACP_BACKEND_KIRO

KAS = "kas"
_FRAMES = Path(__file__).parent / "fixtures/acp_frames"

#: Each harness's captured MCP call that ended ``completed``, and the text it returned.
CAPTURES: dict[str, tuple[str, str]] = {
    "claude": ("claude/mcp-stdio-mount-live.jsonl", "crew-member-mount-proved"),
    "codex": ("codex/mcp-elicitation-live.jsonl", "Deleted probe.txt"),
    "copilot": ("copilot/mcp-stdio-mount-live.jsonl", "PROBE-MARKER-7731"),
    "deepseek": ("deepseek/mcp-stdio-mount-live.jsonl", "crew-stdio-mount-proved"),
    "goose": ("goose/mcp-stdio-mount-live.jsonl", "crew-stdio-mount-proved"),
    "kas": ("kas/mcp-live-apply-live.jsonl", "A-ECHO:one"),
    "mimocode": ("mimocode/mcp-stdio-mount-live.jsonl", "crew-stdio-mount-proved"),
    "opencode": ("opencode/mcp-directive-call-live.jsonl", "Monitor loop requested"),
    "pi": ("pi/mcp-stdio-mount-live.jsonl", "ECHO:ping"),
    "strands": ("strands/mcp-stdio-mount-live.jsonl", "tangerine-42"),
}


def _with_text(value: Any, old: str, new: str) -> Any:
    """*value* with every string that starts with *old* replaced by *new*."""
    if isinstance(value, dict):
        return {k: _with_text(v, old, new) for k, v in value.items()}
    if isinstance(value, list):
        return [_with_text(v, old, new) for v in value]
    return new if isinstance(value, str) and value.startswith(old) else value


def _result_frame(
    backend: str, text: str, *, status: str = "completed", call: str = TOOL_CALL
) -> dict[str, Any]:
    name, returned = CAPTURES[backend]
    for line in (_FRAMES / name).read_text(encoding="utf-8").splitlines():
        update = (json.loads(line).get("params") or {}).get("update") if line.strip() else None
        if (
            isinstance(update, dict)
            and update.get("sessionUpdate") == "tool_call_update"
            and update.get("status") == "completed"
            and returned in json.dumps(update)
        ):
            frame = _with_text(copy.deepcopy(update), returned, text)
            return {**frame, "toolCallId": call, "status": status}
    raise AssertionError(f"no completed MCP result in {name}")


def _report_from(backend: str) -> Any:
    """``relayed._report`` for a session of *backend*: its frames through a real handle."""

    def report(
        *frames: dict[str, Any],
        session: str = SCOPE,
        ownerless: bool = False,
        scope: str = SCOPE,
    ) -> None:
        runtime = MagicMock()
        runtime.acp_backend = backend
        runtime.pid = None
        runtime.is_alive = MagicMock(return_value=True)
        runtime.send_notification = AsyncMock()
        runtime.supports_image_prompt = False
        handle = AcpSessionHandle(scope, asyncio.Queue(), runtime)
        for update in frames:
            handle._handle_update(
                JsonRpcMessage(
                    method="session/update",
                    params={"sessionId": session, "update": update},
                    fanout_no_owner=ownerless,
                )
            )

    return report


def _run_on(monkeypatch: pytest.MonkeyPatch, backend: str) -> None:
    """Make the parent of the shared drivers a session of *backend*."""
    from kiro_crew.agent_sdk.capabilities import capabilities_for

    def on_backend(sessions: Any, key: str) -> None:
        provider = sessions.get_provider(key)
        provider.capabilities = capabilities_for(backend)
        provider.session_id = SCOPE

    monkeypatch.setattr(relayed, "_on_kiro_cli", on_backend)
    monkeypatch.setattr(relayed, "_report", _report_from(backend))
    monkeypatch.setattr(
        relayed,
        "_reply_report",
        lambda tool, call=TOOL_CALL: [_result_frame(backend, tool.reply_text(), call=call)],
    )


async def _woken(
    monkeypatch: pytest.MonkeyPatch, backend: str, n: int, *, pooled: bool = True, **frame: Any
) -> dict[str, Any]:
    """Run one call of *n* children in a turn that lands; how many wake the parent."""
    tool = await asyncio.to_thread(_run_tool, monkeypatch, _children(n), CHANNEL, pooled=pooled)
    _run_on(monkeypatch, backend)
    text = frame.pop("text", None) or tool.reply_text()
    return await _channel_parent([tool], reports=[[_result_frame(backend, text, **frame)]])


@pytest.mark.asyncio
async def test_rf_row_b51_thirty_returned_children_wake_the_parent_zero_times(
    monkeypatch: pytest.MonkeyPatch, runtime_fabric_on: None
) -> None:
    """The measured case: one KAS chat, 30 children, 29 more turns before the fix."""
    seen = await _woken(monkeypatch, KAS, 30)

    assert seen["injected"] == []
    assert seen["delivered"] == 30


@pytest.mark.asyncio
async def test_rf_row_b51_off_the_chats_own_server_wakes_it_zero_times(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The answer the fabric has to equal: off, the server is not shared, so its reply is
    a written one and needs no report."""
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    seen = await _woken(monkeypatch, KAS, 30, pooled=False)

    assert seen["injected"] == []
    assert seen["delivered"] == 30


@pytest.mark.asyncio
async def test_rf_row_b51_off_a_shared_server_keeps_mains_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Off, a server the operator shares is confirmed by kiro-cli alone, as on main."""
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    seen = await _woken(monkeypatch, KAS, 2)

    assert seen == {"held": [], "injected": _children(2), "delivered": 2}


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", sorted(CAPTURES))
async def test_rf_row_b51_each_harness_confirms_the_reply_its_frame_carries(
    monkeypatch: pytest.MonkeyPatch, runtime_fabric_on: None, backend: str
) -> None:
    seen = await _woken(monkeypatch, backend, 3)

    assert seen == {"held": _children(3), "injected": [], "delivered": 3}


def test_rf_row_b51_every_reporting_harness_has_a_captured_result(runtime_fabric_on: None) -> None:
    from kiro_crew.spawn_receipts_fabric import REPORTING_BACKENDS

    assert REPORTING_BACKENDS == set(CAPTURES)


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", sorted(CAPTURES))
@pytest.mark.parametrize(
    "frame",
    [
        {"text": "MCP error -32603: the relay was lost"},
        {"status": "failed"},
        {"text": "{} spilled"},
    ],
    ids=["stub-error-frame", "failed", "spilled"],
)
async def test_rf_row_b51_a_reply_the_harness_did_not_receive_wakes_the_parent(
    monkeypatch: pytest.MonkeyPatch, runtime_fabric_on: None, backend: str, frame: dict[str, str]
) -> None:
    """Never a loss: with no report of the whole reply, each child is delivered."""
    seen = await _woken(monkeypatch, backend, 2, **frame)

    assert seen["injected"] == _children(2)
    assert seen["delivered"] == 2


@pytest.mark.asyncio
async def test_rf_row_b51_a_child_no_call_returned_still_wakes_the_parent(
    monkeypatch: pytest.MonkeyPatch, runtime_fabric_on: None
) -> None:
    """A ``spawn_run`` child has no blocking call: its completion is the parent's turn."""
    _run_on(monkeypatch, KAS)
    seen = await _channel_parent([relayed._Backend(["child-0"])], reports=[])

    assert seen == {"held": [], "injected": ["child-0"], "delivered": 1}


@pytest.mark.parametrize("route", ["sub-agent-session", "no-owner"])
def test_rf_row_b51_a_frame_of_another_session_reports_nothing(
    runtime_fabric_on: None, route: str
) -> None:
    report = _report_from(KAS)
    frame = _result_frame(KAS, relayed._REPLY)
    if route == "no-owner":
        report(frame, session="", ownerless=True)
    else:
        report(frame, session="another-session")

    assert _taken() == set()
    report(frame)
    assert _taken() == {relayed._key()}


def test_rf_row_b51_other_tools_results_stay_out_of_the_capped_set(
    runtime_fabric_on: None,
) -> None:
    """64 chats share the 1,024 reports: a plain result must not push a reply out."""
    _report_from(KAS)(_result_frame(KAS, "A-ECHO:one"), _result_frame(KAS, "x" * 4096, call="c2"))

    assert relayed._noted() == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("parent", [_DASHBOARD_TAB, _SLACK_TAB], ids=["dashboard-tab", "slack-tab"])
@pytest.mark.parametrize("reported", [True, False], ids=["reported", "not-reported"])
async def test_rf_row_b51_a_dashboard_chat_is_woken_only_without_the_report(
    monkeypatch: pytest.MonkeyPatch,
    runtime_fabric_on: None,
    done: Any,  # noqa: F811 -- the fixture imported above
    parent: tuple[str, str],
    reported: bool,
) -> None:
    tool = await asyncio.to_thread(_run_tool, monkeypatch, ["child-1"], parent[0], pooled=True)
    _run_on(monkeypatch, KAS)

    seen = await _drive_tab_parent(
        done, parent, lands=True, mark=_relayed_mark(tool, reported=reported)
    )

    assert len(seen["chats"]) == (0 if reported else 1), seen["chats"]
    assert seen["info"]._report_delivered is reported


# ── a full ``spawn_status`` read of a finished run ───────────────────────────


def _status_read(
    monkeypatch: pytest.MonkeyPatch, result: str = "final answer", *, pooled: bool = True
) -> tuple[Any, dict[str, Any]]:
    """The parent's ``spawn_status`` of its finished ``child0``, answered through the
    hook the dispatcher runs; the shape ``_channel_parent`` reads, and the mark body."""
    from kiro_crew.mcp_core import _call_tool_inner

    monkeypatch.setattr(subagent_read_collected, "is_pooled_backend", lambda: pooled)
    tool = relayed._Backend(["child0"])
    payload = {"done": True, "result": result, "outcome": "completed"}
    with (
        patch.object(mcp_core, "_get", return_value=payload),
        patch.object(mcp_core, "_post", side_effect=tool.post),
        patch.object(mcp_core, "_resolve_session_key", return_value=CHANNEL),
        patch.object(mcp_core, "_resolve_session_key_strict", return_value=CHANNEL),
        patch.object(mcp_core, "sel", MagicMock()),
    ):
        answer = _call_tool_inner("spawn_status", {"agent_id": "child0"})
        assert not isinstance(answer, str), answer
        text = answer.step()
        answer.on_settled(text)
        if pooled:
            answer.on_relayed(text)
        else:
            answer.on_answered(True)
    tool.frames.append((1, {"content": [{"type": "text", "text": text}]}))
    return tool, tool.marks[0] if tool.marks else {}


def _status_frames(backend: str, text: str, **frame: str) -> list[dict[str, Any]]:
    """The frames *backend* sends for a ``spawn_status`` call that returned *text*. Only
    kiro-cli's call frame matters to the shared parser: it names the tool there."""
    if backend == ACP_BACKEND_KIRO:
        return relayed._kiro_cli_frames(text, tool="spawn_status", **frame)
    return [_result_frame(backend, text, **frame)]


#: Every harness whose relayed mark the gateway holds.
_HELD = [pytest.param(b, id=b or "kiro-cli") for b in sorted([*CAPTURES, ACP_BACKEND_KIRO])]


def test_rf_row_b51_every_harness_whose_mark_is_held_is_in_the_status_read_cases(
    runtime_fabric_on: None,
) -> None:
    """A harness whose mark is held but whose read nothing notes is always woken again."""
    from types import SimpleNamespace

    from kiro_crew.acp_backends import ACP_BACKENDS_KNOWN
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.spawn_receipts_fabric import reports_replies

    held = {
        b
        for b in ACP_BACKENDS_KNOWN
        if reports_replies(SimpleNamespace(capabilities=capabilities_for(b)), SCOPE)
    }
    assert held == {*CAPTURES, ACP_BACKEND_KIRO}


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", _HELD)
@pytest.mark.parametrize("ending", ["reported", "relay-lost", "failed"])
async def test_rf_row_b51_a_result_the_parent_read_itself_wakes_it_only_without_the_report(
    monkeypatch: pytest.MonkeyPatch, runtime_fabric_on: None, backend: str, ending: str
) -> None:
    tool, mark = _status_read(monkeypatch)
    _run_on(monkeypatch, backend)
    reported = ending == "reported"
    text = "MCP error -32603: the relay was lost" if ending == "relay-lost" else tool.reply_text()
    status = "failed" if ending == "failed" else "completed"

    seen = await _channel_parent([tool], reports=[_status_frames(backend, text, status=status)])

    assert mark["relayed_ids"] == ["child0"]
    assert seen == {
        "held": ["child0"],
        "injected": [] if reported else ["child0"],
        "delivered": 1,
    }


@pytest.mark.parametrize("fabric", [True, False], ids=["on", "off"])
def test_rf_row_b51_kiro_cli_reports_a_tagged_read_only_with_the_fabric_on(
    monkeypatch: pytest.MonkeyPatch, fabric: bool
) -> None:
    """Off, main's parser notes ``spawn_sub_agents`` alone. On, an untagged result of
    another tool still stays out of the capped set, whatever run it names."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if fabric else "0")
    tagged = "final answer\n\n[sub-agent run child0]"
    report = _report_from(ACP_BACKEND_KIRO)

    report(*relayed._kiro_cli_frames(relayed._REPLY, tool="spawn_list"))
    assert relayed._noted() == set()
    report(*relayed._kiro_cli_frames(tagged, tool="spawn_status", call="c2"))
    assert relayed._noted() == ({relayed._key(tagged)} if fabric else set())


@pytest.mark.parametrize("fabric", [True, False], ids=["on", "off"])
def test_rf_row_b51_only_a_shared_server_with_the_fabric_on_tags_a_status_read(
    monkeypatch: pytest.MonkeyPatch, fabric: bool
) -> None:
    """Off, a shared server's read marks nothing and its text is main's."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if fabric else "0")
    tool, mark = _status_read(monkeypatch)
    direct, written = _status_read(monkeypatch, pooled=False)

    assert direct.reply_text() == "final answer"
    assert written == {"ids": ["child0"], "parent_session": CHANNEL, "written": True}
    assert tool.reply_text() == "final answer" + ("\n\n[sub-agent run child0]" if fabric else "")
    assert bool(mark) is fabric


def test_rf_row_b51_a_status_read_with_no_room_for_its_tag_marks_nothing(
    monkeypatch: pytest.MonkeyPatch, runtime_fabric_on: None
) -> None:
    from kiro_crew.validation import MAX_RESPONSE_LEN

    tool, mark = _status_read(monkeypatch, "x" * MAX_RESPONSE_LEN)

    assert tool.reply_text() == "x" * MAX_RESPONSE_LEN
    assert mark == {}

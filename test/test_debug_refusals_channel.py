"""``debug_refusals`` lists the Agent-Channels loop's own refusals, once, under its session.

The channel loop judges a permission request itself, before any approval tier, and
writes the refusal under an outcome of its own: its PreToolUse gate's deny and an
agent spec hook's deny with the reason in ``metadata.reason``, and the refusal of a
direct-to-user messaging tool or of a request too long for an approval card with none.
This drives the real ``_stream_task`` into a real SEL log and reads it back.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import permission_floor
from kiro_crew import sel as sel_mod
from kiro_crew.channel import _APPROVAL_FIELD_MAX_CHARS, _stream_task
from kiro_crew.dashboard.handlers import debug as mod
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST

SESSION = "channel:c1:a1"
REASON = "Blocked: access to sensitive path: /w/x/f"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "refuser,title,outcome,reason,kind",
    [
        pytest.param(
            "gate", "Read f", "rejected_hook_deny", REASON, "sensitive_path_match", id="gate"
        ),
        pytest.param(
            "spec_hook",
            "Read f",
            "rejected_spec_hook",
            REASON,
            "sensitive_path_match",
            id="spec_hook",
        ),
        pytest.param(
            "surface",
            "send_message (kirocrew-core)",
            "rejected_blocked_tool",
            "",
            "unclassified",
            id="blocked_tool",
        ),
        pytest.param(
            "card_bound",
            "Read " + "x" * _APPROVAL_FIELD_MAX_CHARS,
            "rejected_over_bound_title",
            "",
            "unclassified",
            id="over_bound_title",
        ),
    ],
)
async def test_a_channel_loop_refusal_is_listed_once_under_the_agents_session(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    refuser: str,
    title: str,
    outcome: str,
    reason: str,
    kind: str,
) -> None:
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_instance", None)
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_initialized", False)
    log = sel_mod.SecurityEventLog(base_dir=tmp_path, sync=True)
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    monkeypatch.setattr(
        permission_floor, "refusal_for", lambda event, **_kw: REASON if refuser == "gate" else None
    )

    async def spec_refusal(*_args: Any, **_kwargs: Any) -> str | None:
        return REASON if refuser == "spec_hook" else None

    monkeypatch.setattr("kiro_crew.channel.pre_tool_refusal", spec_refusal)

    async def stream(_message: str) -> Any:
        yield SimpleNamespace(
            kind=EVENT_PERMISSION_REQUEST, text="", title=title, request_id="r1", tool_input="{}"
        )
        yield SimpleNamespace(kind=EVENT_COMPLETE)

    client = SimpleNamespace(stream=stream, approve_tool=AsyncMock(), reject_tool=AsyncMock())
    agent: Any = SimpleNamespace(
        id="a1",
        role="dev",
        agent_name="dev",
        session_key=SESSION,
        _approval_future=None,
        _trusted_commands=set(),
        _trusted_bases=set(),
        _pending_approval_command="",
    )
    # A trusted channel approves what reaches its tier; the card's bound is behind it.
    channel: Any = SimpleNamespace(
        id="c1",
        trusted=refuser != "card_bound",
        members={},
        _broadcast=MagicMock(),
        post=AsyncMock(),
    )
    await _stream_task(agent, channel, client, "hi")
    client.reject_tool.assert_awaited_once_with("r1")

    got = mod._read_refusals(keys={SESSION}, since_ts=None, limit=50)

    assert len(got["refusals"]) == 1, got["refusals"]
    entry = got["refusals"][0]
    assert entry["session"] == SESSION
    assert entry["outcome"] == outcome
    assert entry["reason"] == reason
    assert entry["class"] == kind

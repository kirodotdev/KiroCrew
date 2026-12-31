"""A tool result is redacted on a worker thread, never on the gateway's event loop.

A result can be up to 1 MB, and each whole-text pass over it takes about 0.5 s: on the
loop, every other chat would stop streaming meanwhile.
"""

from __future__ import annotations

import threading

import pytest
from chat_runner_coverage_helpers import (
    _coding_tool_call,
    _complete,
    _drive,
    _runner_state,
    _set_stream,
    _slot,
)

from kiro_crew.acp.types import EVENT_TOOL_RESULT
from kiro_crew.dashboard import chat_runner
from kiro_crew.providers.base import LLMEvent

PAYLOAD = "build log line\n" * 50


@pytest.mark.asyncio
async def test_a_tool_result_is_redacted_off_the_event_loop(tmp_path, monkeypatch) -> None:
    loop_thread = threading.get_ident()
    seen: list[tuple[str, bool]] = []

    def watch(name: str, real):
        def run(text, *args, **kwargs):
            if isinstance(text, str) and PAYLOAD in text:
                seen.append((name, threading.get_ident() == loop_thread))
            return real(text, *args, **kwargs)

        return run

    for name in ("_redact_tool_field", "redact_exfiltration_urls", "redact_credentials"):
        monkeypatch.setattr(chat_runner, name, watch(name, getattr(chat_runner, name)))
    state, client = _runner_state(tmp_path)
    slot = _slot()
    result = LLMEvent(
        kind=EVENT_TOOL_RESULT,
        tool_call_id="tc-big-1",
        tool_output=PAYLOAD,
        hook_tool_output=PAYLOAD + "and the longer copy the hold cut\n",
        tool_final=True,
        tool_kind="execute",
        tool_name="shell",
    )
    _set_stream(client, [_coding_tool_call("tc-big-1"), result, _complete()])
    await _drive(state, slot)
    names = {name for name, _on_loop in seen}
    assert names == {"_redact_tool_field", "redact_exfiltration_urls", "redact_credentials"}, seen
    # The field pass for the result and for the spec hooks' copy, then both URL and
    # credential passes for the card and hook copy and for the spec copy.
    assert len(seen) >= 6, seen
    assert not [name for name, on_loop in seen if on_loop], seen

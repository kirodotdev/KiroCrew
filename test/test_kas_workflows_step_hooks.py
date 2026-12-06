"""A workflow step's PreToolUse hooks read the call as a chat turn's hooks read it.

``policy.step_gate`` fires the Hooks page's PreToolUse hooks on a step's request
with the call's own arguments (``raw_tool_params``), the source the chat turn and
the cron, channel, messaging and sub-agent gates build the payload's
``tool_input`` from. An edit's display input is the diff shown to the person, which
is not JSON, so a hook given only that sees no ``tool_input``.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_kas_workflows_step_gate import (
    _EDIT_FRAME,
    _EDIT_REQ,
    _ask_framed,
    _real_identity_router,
    _sent,
)

from kiro_crew.testing.wait import async_wait_until


@pytest.mark.asyncio
async def test_a_pretooluse_hook_that_blocks_an_edit_by_its_path_refuses_the_step(
    monkeypatch, tmp_path
):
    from kiro_crew import hooks as hooks_mod

    store = hooks_mod.ScriptHookStore(tmp_path / "hooks")
    store.create({"name": "no-notes", "event": hooks_mod.HOOK_EVENT_PRE_TOOL_USE, "command": "x"})
    seen: list[Any] = []

    async def _run(hook, _context="", hook_event=None, **_kw):
        tool_input = (hook_event or {}).get("tool_input")
        seen.append(tool_input)
        blocked = isinstance(tool_input, dict) and tool_input.get("path") == "notes/out.txt"
        return hooks_mod.ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            stderr="notes/ is read-only" if blocked else "",
            exit_code=2 if blocked else 0,
        )

    monkeypatch.setattr(hooks_mod, "persisted_hook_store", lambda: store)
    monkeypatch.setattr(hooks_mod, "run_script_hook", _run)
    router, rt, sink, _, audits = await _real_identity_router("trust")
    # KAS's replace shape is shown as a diff, so its display input is not JSON.
    edit = {"path": "notes/out.txt", "oldStr": "a", "newStr": "b"}
    await _ask_framed(sink, 1, dict(_EDIT_FRAME, rawInput=edit), _EDIT_REQ)
    await async_wait_until(lambda: rt.responses)
    assert seen == [edit], "the hook read the call's own arguments"
    assert _sent(rt) == ["no"], "the hook's block refuses the step under Trust"
    assert "notes/ is read-only" in audits[-1]["metadata"]["reason"]

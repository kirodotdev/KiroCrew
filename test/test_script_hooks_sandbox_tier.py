"""The sandbox tier a script hook runs at follows the operator's ``agent.sandbox``.

A hook runs ``/bin/sh -c <command>`` in the session's folder, often a linter or a
test run that loads files the agent wrote there. Under ``strict`` (or a ``cc``
floor) that code must not see what the same tier hides from the agent, so the hook
asks the sandbox chokepoint for the operator's tier, never looser than ``standard``.
"""

from __future__ import annotations

import pytest

from kiro_crew.hooks import HOOK_EVENT_STOP, ScriptHook, run_script_hook


class _Recorded(Exception):
    """Stops the hook once the chokepoint has seen its request: nothing is spawned."""


def _record_tier(monkeypatch: pytest.MonkeyPatch, configured: str, floor: str | None = None):
    """Run one hook with ``agent.sandbox`` read as *configured*; return the mode asked for.

    The recorder keeps the chokepoint's own ``mode="standard"`` default, so a call
    that names no tier records ``standard``, as the real function would apply.
    """
    import kiro_crew.sandbox as sandbox

    seen: list[str] = []

    def chokepoint(argv, mode="standard", **_kwargs):
        seen.append(mode)
        raise _Recorded

    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: configured)
    if floor is not None:
        monkeypatch.setattr(
            sandbox,
            "effective_sandbox_mode",
            lambda mode: sandbox._clamp_sandbox_mode_to_floor(mode, floor),
        )
    else:
        monkeypatch.setattr(sandbox, "effective_sandbox_mode", lambda mode: mode)
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", chokepoint)
    hook = ScriptHook(id="tier", name="tier", event=HOOK_EVENT_STOP, command="true")
    return seen, hook


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ("strict", "strict"),
        ("cc", "cc"),
        ("standard", "standard"),
        ("auto", "standard"),
        ("off", "standard"),
    ],
)
async def test_a_hook_asks_for_the_operators_tier_never_below_standard(
    monkeypatch: pytest.MonkeyPatch, configured: str, expected: str
) -> None:
    seen, hook = _record_tier(monkeypatch, configured)

    result = await run_script_hook(hook, "ctx")

    assert seen == [expected]
    assert not result.succeeded


@pytest.mark.asyncio
async def test_a_governance_floor_raises_the_hook_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    seen, hook = _record_tier(monkeypatch, "auto", floor="strict")

    await run_script_hook(hook, "ctx")

    assert seen == ["strict"]

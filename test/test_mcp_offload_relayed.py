"""A call a shared backend runs on its step pool hears every hook its own tool defines.

With the Runtime Fabric on, a shared Crew backend wraps each call in
``mcp_shared_calls.OnStepPool``; a pooled backend's whole write then runs the
wrapper's ``on_relayed``. A wrapper that inherits that hook instead of forwarding it
turns it into ``on_answered(False)``, so ``spawn_sub_agents`` drops the members it
returned inline without marking them, and each comes back as one more parent turn.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from mcp_shared_helpers import _framing_undetected  # noqa: F401 -- autouse fixture
from test_spawn_sub_agents_relayed_mark import (
    CHANNEL,
    _channel_parent,
    _children,
    _reply_report,
    _run_tool,
)

from kiro_crew.mcp_shared_calls import (
    DeferredTool,
    _AuditedDeferred,
    _MappedDeferred,
    drive_deferred,
)
from kiro_crew.mcp_shared_calls_fabric import OnStepPool


class _Recorder(DeferredTool):
    """Settles at its first step and records every hook it hears."""

    def __init__(self) -> None:
        self.heard: list[tuple[str, Any]] = []

    def due_at(self) -> float:
        self.heard.append(("due_at", None))
        return 0.0

    def step(self) -> str | None:
        self.heard.append(("step", None))
        return "done"

    def cancel(self) -> None:
        self.heard.append(("cancel", None))

    def progress_phase(self) -> str:
        self.heard.append(("progress_phase", None))
        return "inner"

    def abandon(self) -> str | None:
        self.heard.append(("abandon", None))
        return "abandoned"

    def committed(self) -> bool:
        self.heard.append(("committed", None))
        return True

    def on_settled(self, text: str) -> None:
        self.heard.append(("on_settled", text))

    def watch(self) -> Any:
        self.heard.append(("watch", None))
        return None

    def on_answered(self, written: bool) -> None:
        self.heard.append(("on_answered", written))

    def on_relayed(self, text: str) -> None:
        self.heard.append(("on_relayed", text))


def _on_step_pool(inner: DeferredTool) -> DeferredTool:
    call = OnStepPool(lambda: inner)
    assert call.step() is None  # the whole call ran and handed over its own steps
    return call


_WRAPPERS = {
    "OnStepPool": _on_step_pool,
    "_MappedDeferred": lambda inner: _MappedDeferred(inner, lambda text: text),
    "_AuditedDeferred": lambda inner: _AuditedDeferred(inner, lambda text: None),
}

#: Each hook ``DeferredTool`` defines, called with an argument it takes.
_HOOKS: dict[str, tuple[Any, ...]] = {
    "due_at": (),
    "step": (),
    "cancel": (),
    "progress_phase": (),
    "abandon": (),
    "committed": (),
    "on_settled": ("text",),
    "watch": (),
    "on_answered": (True,),
    "on_relayed": ("text",),
}


def test_the_hook_table_covers_every_hook_the_base_defines() -> None:
    defined = {
        name
        for name, value in vars(DeferredTool).items()
        if callable(value) and not name.startswith("_")
    }
    assert defined == set(_HOOKS)


@pytest.mark.parametrize("hook", sorted(_HOOKS))
@pytest.mark.parametrize("wrapper", sorted(_WRAPPERS))
def test_a_wrapper_hands_each_hook_to_its_inner_tool_once(wrapper: str, hook: str) -> None:
    inner = _Recorder()
    call = _WRAPPERS[wrapper](inner)
    inner.heard.clear()

    getattr(call, hook)(*_HOOKS[hook])

    assert inner.heard == [(hook, _HOOKS[hook][0] if _HOOKS[hook] else None)]


def test_a_pooled_call_settled_whole_hears_a_relay_as_nothing() -> None:
    call = OnStepPool(lambda: "whole")
    assert drive_deferred(call) == "whole"
    call.on_relayed("whole")  # nothing inner to tell, and nothing raised


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_relayed_spawn_reply_on_the_step_pool_is_marked_relayed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = _run_tool(monkeypatch, ["a1", "a2"], CHANNEL, pooled=True, offload=True)

    (mark,) = backend.marks
    assert mark["relayed_ids"] == ["a1", "a2"] and "ids" not in mark


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_a_relayed_spawn_reply_on_the_step_pool_plays_no_second_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = await asyncio.to_thread(
        _run_tool, monkeypatch, _children(3), CHANNEL, pooled=True, offload=True
    )

    seen = await _channel_parent([backend], reports=[_reply_report(backend)])

    assert seen == {"held": _children(3), "injected": [], "delivered": 3}

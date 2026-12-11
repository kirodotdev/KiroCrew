"""An app's chat slot turn that never got a background-turn permit shows a localized card.

A former built-in whose worker turn waited behind the operator's background-turn cap and
gave up wrote its own error row and tagged it with a gateway notice token by private
name, so the dashboard could render it in the reader's language (App Kit seam level 24
asks for that token on the seam's failure row). ``ctx.chat_slots.send`` already starts
its turn under ``run_background_turn`` through ``spawn_guarded_turn``, whose done callback
is ``finish_turn_task``; what this test pins is that the composition gives an app's slot
the gateway's own never-started card, carrying the ``background_turn_abandoned`` token
and its wait, with nothing the app has to write.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
from kiro_crew.dashboard import gateway_notice as gn
from kiro_crew.dashboard import turn_dispatch
from kiro_crew.testing.wait import default_timeout

APP = "slot-probe"
KEY = f"{APP}-crew-1"


class _Slot:
    def __init__(self) -> None:
        self.key = KEY
        self._app = APP
        self.task: asyncio.Task[Any] | None = None
        self.rows: list[tuple[str, str, str, dict[str, Any] | None]] = []

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def append(
        self, role: str, content: str, cls: str = "", *, meta: dict[str, Any] | None = None
    ) -> None:
        self.rows.append((role, content, cls, meta))


class _State:
    def __init__(self, slot: _Slot) -> None:
        self._slots = {slot.key: slot}
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self.pushes = 0

    def get_slot(self, key: str) -> _Slot | None:
        return self._slots.get(key)

    def push_slots_update(self) -> None:
        self.pushes += 1

    async def run_background_turn(self, slot: _Slot, coro: Any) -> Any:
        coro.close()
        raise turn_dispatch.BackgroundTurnAbandoned(120.0, cap=4)


def test_a_turn_the_cap_abandoned_leaves_the_gateways_tokenized_card(monkeypatch):
    spawned: list[asyncio.Task[Any]] = []

    async def _turn(*_args: Any, **_kwargs: Any) -> None:  # pragma: no cover - closed unrun
        return None

    def _spawn(state: _State, slot: _Slot, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        spawned.append(task)
        return task

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _turn)
    monkeypatch.setattr("kiro_crew.dashboard.turn_dispatch.spawn_guarded_turn", _spawn)
    slot = _Slot()
    state = _State(slot)

    async def _go() -> None:
        task = ChatSlotSDK(APP).send(state, slot, "next cycle", append_user=False)
        assert task is not None and spawned == [task]
        with contextlib.suppress(turn_dispatch.BackgroundTurnAbandoned):
            await asyncio.wait_for(asyncio.shield(task), 30.0)
        # Never read on this branch: an abandoned turn returns before the ceiling path.
        turn_dispatch.finish_turn_task(state, slot, task, timeout_secs=default_timeout())

    asyncio.run(asyncio.wait_for(_go(), 30.0))
    ((role, _text, cls, meta),) = slot.rows
    assert (role, cls) == ("error", "msg msg-err")
    assert meta == gn.gateway_notice_meta(
        gn.GATEWAY_NOTICE_BACKGROUND_TURN_ABANDONED, waited_minutes=2
    )

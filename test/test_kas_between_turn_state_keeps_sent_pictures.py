"""KAS's between-turn state frames must not wipe the session's sent-picture record.

KAS sends ``available_commands_update`` and a ``context_usage`` ``session_info_update`` after
every prompt's answer, so the next turn's pre-turn drain always finds them. They only report
state (``_is_between_turn_state``), so ``SentImageLedger`` must hold across them; otherwise a
picture the conversation already holds is inlined again on every KAS turn until the replayed
blocks get the request refused. A late compaction or clear in the same drain still forgets it.
"""

from __future__ import annotations

import asyncio
import io
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import (
    METHOD_CLEAR_STATUS,
    METHOD_PROMPT,
    METHOD_SESSION_UPDATE,
    JsonRpcMessage,
)
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.asyncio

_SID = "sKas"
_REQ_ID = 41


def _png(width: int = 1) -> bytes:
    import PIL.Image as pil

    buf = io.BytesIO()
    pil.new("RGB", (width, 1), (10, 200, 30)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def picture(tmp_path):
    path = tmp_path / "shot.png"
    path.write_bytes(_png())
    return path


def _update(update: dict) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_SESSION_UPDATE, params={"sessionId": _SID, "update": update}
    )


def _available_commands() -> JsonRpcMessage:
    return _update(
        {
            "sessionUpdate": "available_commands_update",
            # A prompt row: a KAS session keeps only those, for the slash gate.
            "availableCommands": [
                {"name": "review", "description": "Review", "_meta": {"kiro": {"type": "prompt"}}}
            ],
        }
    )


def _kas_info(kind: str) -> JsonRpcMessage:
    return _update({"sessionUpdate": "session_info_update", "_meta": {"kiro": {"kind": kind}}})


def _cleared(*, co_tenant: bool = False) -> JsonRpcMessage:
    frame = JsonRpcMessage(method=METHOD_CLEAR_STATUS, params={"sessionId": _SID})
    frame.fanout_no_owner = co_tenant
    return frame


class _KasRuntime:
    """Answers every prompt, then queues the frames named for after that answer."""

    def __init__(self, queue: asyncio.Queue, after_answer: list[list[JsonRpcMessage]]) -> None:
        self.pid = None
        self.is_alive = MagicMock(return_value=True)
        self.send_notification = AsyncMock()
        self.mark_turn_active = MagicMock()
        self.supports_image_prompt = True
        self.acp_backend = ACP_BACKEND_KAS
        self.prompts: list[list[dict]] = []
        self._queue = queue
        self._after_answer = list(after_answer)
        self._last_activity = time.monotonic()
        self._agent_capabilities: dict = {}

    async def send_request(self, method: str, params: dict, **_kwargs: object) -> int:
        assert method == METHOD_PROMPT
        self.prompts.append(params["prompt"])
        self._queue.put_nowait(JsonRpcMessage(id=_REQ_ID, result={"stopReason": "end_turn"}))
        # After the answer: the turn has ended when these land, so no turn reads
        # them; the next turn's pre-turn drain does.
        for frame in self._after_answer.pop(0) if self._after_answer else []:
            self._queue.put_nowait(frame)
        return _REQ_ID


def _handle(after_answer: list[list[JsonRpcMessage]]) -> tuple[AcpSessionHandle, _KasRuntime]:
    queue: asyncio.Queue = asyncio.Queue()
    runtime = _KasRuntime(queue, after_answer)
    return AcpSessionHandle(_SID, queue, runtime), runtime


async def _turn(handle: AcpSessionHandle, text: str) -> None:
    async for _event in handle.prompt(text, timeout=FALLBACK_TIMEOUT_SECS):
        pass


def _image_counts(runtime: _KasRuntime) -> list[int]:
    return [sum(1 for b in blocks if b.get("type") == "image") for blocks in runtime.prompts]


@pytest.mark.parametrize("state_after_answer", [False, True])
async def test_a_picture_named_every_turn_is_inlined_once_on_kas(picture, state_after_answer):
    after = [[_available_commands(), _kas_info("context_usage")] if state_after_answer else []]
    handle, runtime = _handle(after * 4)

    for _ in range(4):
        await _turn(handle, f"[ledger] artifact shot: {picture}\nnext cycle")

    assert _image_counts(runtime) == [1, 0, 0, 0], (
        f"image blocks per prompt {_image_counts(runtime)}: the same picture went out "
        f"again on a later turn (KAS state frames after each answer: {state_after_answer})"
    )
    if state_after_answer:
        # The drain still reads the commands KAS re-advertises after an answer.
        assert handle._advertised_commands


_STATE_FRAMES = {
    "available_commands": _available_commands,
    "config_option": lambda: _update(
        {"sessionUpdate": "config_option_update", "configOptions": []}
    ),
    "context_usage": lambda: _kas_info("context_usage"),
    "display_error": lambda: _kas_info("display_error"),
    # A notification ``classify_notification`` skips: nothing reads its method.
    "unread": lambda: JsonRpcMessage(method="_kiro.dev/state/unread", params={"sessionId": _SID}),
}
# A late frame after a state frame in one drain, and the image blocks per prompt it leaves.
_LATE_DROPS = {
    "owned-compaction": (lambda: _kas_info("summarization_completed"), [1, 1]),
    "owned-clear": (_cleared, [1, 1]),
    "co-tenant-clear": (lambda: _cleared(co_tenant=True), [1, 0]),
}


@pytest.mark.parametrize(
    ("drained", "expected"),
    [
        *(pytest.param(lambda f=f: [f()], [1, 0], id=k) for k, f in _STATE_FRAMES.items()),
        *(
            pytest.param(lambda f=f: [_available_commands(), f()], e, id=k)
            for k, (f, e) in _LATE_DROPS.items()
        ),
    ],
)
async def test_a_drained_frame_keeps_or_forgets_the_record(picture, drained, expected):
    """Each state-only frame keeps the record. A state frame before it in the same
    drain does not shield a late, owned compaction or clear; a co-tenant's
    fanned-out copy still leaves the record."""
    handle, runtime = _handle([drained(), []])

    await _turn(handle, f"look {picture}")
    await _turn(handle, f"look {picture}")

    assert _image_counts(runtime) == expected


async def test_a_changed_picture_after_a_state_frame_is_inlined_once(picture):
    state = [_available_commands(), _kas_info("context_usage")]
    handle, runtime = _handle([state, state, state])

    await _turn(handle, f"look {picture}")
    picture.write_bytes(_png(3))  # new bytes at the same path: a new picture
    await _turn(handle, f"look {picture}")
    await _turn(handle, f"look {picture}")

    assert _image_counts(runtime) == [1, 1, 0]

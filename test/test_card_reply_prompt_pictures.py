"""A dashboard card's reply goes out as context, so a picture its text names stays a path.

A card's reply is the page's text behind the ``[Dashboard card]`` tag, not words the
person typed. The prompt builder upgrades a readable picture path into an image block
only inside the person's own text (:mod:`kiro_crew.prompt_segments`), so the card's turn
goes out as injected context: when it starts, on the retry of a turn that stalled or
answered nothing, and on a regenerate of its answer. Regenerate reads the card mark as
well as the row's injected mark, so a card row holding only the card mark re-runs as
context too. The person's own send into the same thread still attaches its picture.

The tests drive the real ``POST /api/chat`` and regenerate routes and the real
``_run_chat`` with a client faked at ``stream`` and ``stream_command`` and a real
``ContextBuilder``, and run the real prompt builder over the text each turn sent.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import pathlib
from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_runner_coverage_helpers import _async_iter
from chat_runner_coverage_helpers import _complete as _chat_complete
from chat_runner_coverage_helpers import _quiet_sel, _runner_state
from chat_test_helpers import _make_app

from kiro_crew.acp.prompt_blocks import build_prompt_blocks
from kiro_crew.acp.types import EVENT_TEXT_CHUNK, STOP_REASON_TOOL_STALL
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.dashboard import card_send, chat_handlers, chat_runner
from kiro_crew.dashboard.chat_turn import queue_drain
from kiro_crew.providers.base import LLMEvent
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# Smallest valid 1x1 PNG.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
#: What the session handle writes when a built-in's silence timer runs out.
_SILENCE = (
    "verdict=unknown; idle_secs=301; processes_terminated=0; "
    "silence_timer=builtin: no frame for this call in 301s (bound 300s)"
)
#: The row's and queue entry's meta keys, spelled out.
_CARD = "cardOrigin"
_MARK = "textInjected"
#: The tag the gateway puts before a card's text.
_TAG = "[Dashboard card] "


def _picture(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "shots" / "shot.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_PNG)
    return path


def _context_builder(tmp_path: pathlib.Path) -> Any:
    from kiro_crew.context import ContextBuilder
    from kiro_crew.learn import LessonStore
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path / "lessons"),
    )


@pytest.fixture
def card_thread(tmp_path, monkeypatch):
    """An idle crewmate thread whose Dashboard tab may send, on a faked client."""
    card_send._reset_rate_limit_for_tests()
    state, client = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    # The turn calls these synchronously; left on the AsyncMock they leave coroutines unawaited.
    client.set_mcp_report_changed_hook = MagicMock()
    client.set_mcp_consent_hook = MagicMock()
    client.note_user_message = MagicMock()
    client.client.pop_pending_oauth_requests = MagicMock(return_value=[])
    state.owner_id = ""
    state.notify = MagicMock()
    slot = state.get_or_create_slot("member-default", agent="default", mode="member")
    slot._titled = True
    slot._auto_tagged = True
    cfg = KiroCrewConfig()
    cfg.agents = {"default": KiroCrewAgentConfig(dashboard_card_send=True)}
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: cfg)
    binding = {"member": "default", "slot_key": slot.key, "memory_store": ""}
    monkeypatch.setattr(chat_handlers.members_mod, "read_dm_binding_for_slot", lambda key: binding)
    monkeypatch.setattr("kiro_crew.dashboard.chat_delivery.start_queue_persist", lambda *a: None)
    # A regenerate's KAS turn needs Kiro Crew's engine and sign-in, which this host
    # lacks; the readiness gate is not the subject here (test_kas_bundle_readiness_gate.py).
    from kiro_crew.dashboard import kiro_readiness

    async def _ready(*_a: Any, **_kw: Any) -> tuple[str, str]:
        return kiro_readiness.KAS_TURN_READY, ""

    monkeypatch.setattr(kiro_readiness, "kas_turn_verdict", _ready)
    yield state, client, slot
    # The rate limit is process-wide: a later test on this worker starts with no send.
    card_send._reset_rate_limit_for_tests()


def _reply(text: str) -> list[LLMEvent]:
    return [LLMEvent(kind=EVENT_TEXT_CHUNK, text=text), _chat_complete()]


def _script(client: Any, *turns: list[LLMEvent]) -> None:
    """Script the client's sends turn by turn; a send past the script ends at once."""
    queued = iter(turns)

    def _stream(*_args: Any, **_kwargs: Any) -> Any:
        return _async_iter(next(queued, [_chat_complete()]))

    client.stream = MagicMock(side_effect=_stream)
    client.stream_command = MagicMock(side_effect=_stream)


@contextlib.contextmanager
def _one_turn_at_a_time() -> Iterator[None]:
    """A turn's end starts nothing queued behind it; a test drains what it means to."""
    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        yield


def _sent(client: Any) -> list[str]:
    return [call.args[0] for call in client.stream.call_args_list]


def _blocks(prompt: str) -> list[str]:
    return [block["type"] for block in build_prompt_blocks(prompt)]


def _sent_as_text(prompt: str, shot: pathlib.Path) -> None:
    """*prompt* goes out as one text block that still names *shot* as written."""
    blocks = build_prompt_blocks(prompt)
    assert [b["type"] for b in blocks] == ["text"]
    assert shot.as_posix() in blocks[0]["text"]


def _user_rows(slot: Any) -> list[dict]:
    return [m for m in slot.messages if m.get("role") == "user"]


async def _send(http: TestClient, body: dict) -> None:
    resp = await http.post("/api/chat?ws=1", json=body)
    assert resp.status == 200, await resp.text()


async def _regenerate(http: TestClient, slot: Any) -> None:
    resp = await http.post(f"/api/chat/slots/{slot.key}/regenerate")
    assert resp.status == 200, await resp.text()


async def _settled(slot: Any) -> None:
    await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)


def _card_reply(slot: Any, text: str) -> dict:
    return {"slot": slot.key, "message": text, "origin": card_send.CARD_ORIGIN}


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_card_reply_and_its_regenerate_name_the_picture_as_a_path(tmp_path, card_thread):
    state, client, slot = card_thread
    shot = _picture(tmp_path)
    _script(client, _reply("They match."), _reply("They still match."))

    with _one_turn_at_a_time():
        async with TestClient(TestServer(_make_app(state))) as http:
            await _send(http, _card_reply(slot, f"Compare {shot.as_posix()}"))
            await _settled(slot)
            [row] = _user_rows(slot)
            await _regenerate(http, slot)
            await _settled(slot)

    sent, regenerated = _sent(client)
    _sent_as_text(sent, shot)
    # Its row records that its text is not the person's, which Regenerate reads.
    assert row["meta"].get(_CARD) is True
    assert row["meta"].get(_MARK) is True
    _sent_as_text(regenerated, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_the_persons_own_send_still_attaches_the_picture_it_names(tmp_path, card_thread):
    state, client, slot = card_thread
    shot = _picture(tmp_path)
    _script(client, _reply("They match."))

    with _one_turn_at_a_time():
        async with TestClient(TestServer(_make_app(state))) as http:
            await _send(http, {"slot": slot.key, "message": f"Compare {shot.as_posix()}"})
            await _settled(slot)

    [prompt] = _sent(client)
    assert _blocks(prompt) == ["text", "image"]
    [row] = _user_rows(slot)
    assert _MARK not in row["meta"]


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize(
    ("prefix", "meta", "blocks"),
    [(_TAG, {_CARD: True}, ["text"]), ("", {}, ["text", "image"])],
    ids=["card-row-with-only-the-card-mark", "persons-row"],
)
@pytest.mark.asyncio
async def test_a_regenerate_reads_the_card_mark(tmp_path, card_thread, prefix, meta, blocks):
    """A card's row re-runs as context even when its meta holds only the card mark;
    the person's own row re-runs as their words, and its picture attaches."""
    state, client, slot = card_thread
    shot = _picture(tmp_path)
    slot.append("user", f"{prefix}Compare {shot.as_posix()}", "msg msg-u", meta=dict(meta))
    slot.append("assistant", "They match.")
    slot.drain()
    _script(client, _reply("They still match."))

    with _one_turn_at_a_time():
        async with TestClient(TestServer(_make_app(state))) as http:
            await _regenerate(http, slot)
            await _settled(slot)

    [prompt] = _sent(client)
    assert _blocks(prompt) == blocks


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.parametrize("ending", ["stalled", "answered-nothing"])
@pytest.mark.asyncio
async def test_the_retry_of_a_card_reply_turn_names_its_picture_as_a_path(
    tmp_path, card_thread, ending
):
    """The card's turn ends on a stalled call, or answers nothing and is sent again
    word for word. Either retry is a second turn of the page's text, so its queue
    entry carries the mark and it goes out as context too."""
    state, client, slot = card_thread
    shot = _picture(tmp_path)
    if ending == "stalled":
        # An empty reply would otherwise be retried as a turn of its own.
        slot._empty_response_retries = 2
        first = [
            _chat_complete(
                STOP_REASON_TOOL_STALL, title=f"Running: identify {shot.as_posix()}", text=_SILENCE
            )
        ]
    else:
        first = [_chat_complete()]
    _script(client, first, _reply("They match."))

    with _one_turn_at_a_time():
        async with TestClient(TestServer(_make_app(state))) as http:
            await _send(http, _card_reply(slot, f"Compare {shot.as_posix()}"))
            await _settled(slot)
        [retry] = slot._queue
        assert (retry.get("meta") or {}).get(_MARK) is True
        assert await queue_drain._start_next_queued_turn(state, slot) is True
        await _settled(slot)

    prompts = _sent(client)
    assert len(prompts) == 2
    _sent_as_text(prompts[1], shot)

"""A background one-liner on the shared codex runtime leaves no rollout behind.

With ``agent.acp_backend = "codex"`` every background one-liner (chat titles,
suggestions, folder names, summaries) runs through ``run_bg_oneliner`` on a session
the shared ``_bg`` runtime opens with ``create_session(..., bg_runtime_start=True)``,
and ends with ``destroy()``. codex keeps the thread's rollout under ``CODEX_HOME``
after ``session/close``, so the teardown deletes it for a session ``create_session``
marked as Crew's own (``crew_background``). Every other persistent session keeps its
rollout, because ``session/load`` replays it: a person's chat, a sub-agent on the
shared runtime reaped without ``keep_transcript``, a session its owner kept.

The sessions here come from the REAL ``AcpRuntime.create_session`` on a codex
runtime whose wire is a fake (``test_codex_zero_tools``), and end through the real
``AcpSessionHandle.destroy()``; ``CODEX_HOME`` is a ``tmp_path`` tree.
"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from test_codex_zero_tools import _codex_runtime, _Plane, _projection

from kiro_crew.acp import session_handle
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import ACP_BACKEND_KIRO, EVENT_TEXT_CHUNK
from kiro_crew.llm_helpers import run_bg_oneliner

#: These tests start background helper turns, which are skipped while the host's
#: memory posture is critical (see ``ample_host_free_memory``).
pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

#: The ``sel_source`` of each background kind a person's chat starts.
_KINDS = ("chat_title", "suggestions", "chat_folder_suggest", "session_summary")
#: How many one-liners a day of codex chats starts, in this test.
_ONE_LINERS = 20
_STAMP = "rollout-2026-11-10T15-27-55-"
_OWN_SID = "01a1c611-b673-7e80-ac7a-9ff336984caf"


def _sid(index: int) -> str:
    """A codex thread id (lower-case UUIDv7 shape)."""
    return f"01a1c612-b002-72e3-89c4-{index:012x}"


@pytest.fixture
def codex_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A ``CODEX_HOME`` day directory holding the person's own chat rollout."""
    home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    day = home / "sessions" / "2026" / "11" / "10"
    day.mkdir(parents=True)
    _rollout(day, _OWN_SID).write_text("the person's own chat", encoding="utf-8")
    return day


def _rollout(day: Path, sid: str) -> Path:
    return day / f"{_STAMP}{sid}.jsonl"


async def _start(
    rt: AcpRuntime, stack: ExitStack, sid: str, *, bg: bool, **kw: str
) -> AcpSessionHandle:
    """One real ``create_session`` on *rt*, answered with *sid*."""
    _Plane(sid).install(rt, stack)
    stack.enter_context(patch.object(rt, "_mirrored_session_mcp", _projection(zero_tools=True)))
    return await rt.create_session(cwd="/work/proj", agent="kirocrew", bg_runtime_start=bg, **kw)


class _BgSessions:
    """The ``sessions`` a one-liner reads: ``get_bg_session`` as the ``_bg`` runtime opens it."""

    def __init__(self, rt: AcpRuntime, stack: ExitStack, sid: str) -> None:
        self._rt, self._stack, self._sid = rt, stack, sid

    async def get_bg_session(self, start_priority=None) -> AcpSessionHandle:
        handle = await _start(self._rt, self._stack, self._sid, bg=True)

        async def _prompt(_text, *, allow_image=True):
            yield SimpleNamespace(kind=EVENT_TEXT_CHUNK, text="A title")

        handle.prompt = _prompt  # type: ignore[method-assign]
        handle.set_model = AsyncMock()  # type: ignore[method-assign]
        return handle


@pytest.mark.asyncio
async def test_background_one_liners_on_codex_leave_no_rollout(codex_day: Path) -> None:
    """Each kind ends through ``run_bg_oneliner``'s ``destroy()``: its rollout goes."""
    rt = _codex_runtime()
    for index in range(_ONE_LINERS):
        sid = _sid(index)
        _rollout(codex_day, sid).write_text("title prompt", encoding="utf-8")
        with ExitStack() as stack:
            text = await run_bg_oneliner(
                _BgSessions(rt, stack, sid), "p", sel_source=_KINDS[index % len(_KINDS)]
            )
        assert text == "A title"

    left = sorted(p.name for p in codex_day.iterdir() if _OWN_SID not in p.name)
    assert left == [], f"{len(left)} of {_ONE_LINERS} one-liner rollouts left in CODEX_HOME"
    assert _rollout(codex_day, _OWN_SID).exists()


@pytest.mark.asyncio
async def test_an_unflagged_codex_session_in_the_same_folder_keeps_its_rollout(
    codex_day: Path,
) -> None:
    """A chat, or a sub-agent on the shared runtime reaped without ``keep_transcript``.

    Only the background session's own rollout goes; the other one, in the same day
    directory, is the resume material ``session/load`` replays.
    """
    rt = _codex_runtime()
    chat_sid, bg_sid = _sid(100), _sid(101)
    for sid in (chat_sid, bg_sid):
        _rollout(codex_day, sid).write_text("conversation", encoding="utf-8")
    with ExitStack() as stack:
        chat = await _start(rt, stack, chat_sid, bg=False)
        background = await _start(rt, stack, bg_sid, bg=True)
        assert (chat.memory_mode, chat.keep_transcript) == ("persistent", False)
        assert getattr(chat, "crew_background", False) is False
        assert background.crew_background is True
        await chat.destroy()
        await background.destroy()

    assert _rollout(codex_day, chat_sid).exists()
    assert not _rollout(codex_day, bg_sid).exists()
    assert _rollout(codex_day, _OWN_SID).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("bg", [True, False])
async def test_a_session_its_owner_kept_keeps_its_rollout(codex_day: Path, bg: bool) -> None:
    """``keep_transcript`` (a shared chat's ``shutdown_shared``, a continuable run) wins."""
    rt = _codex_runtime()
    sid = _sid(200)
    _rollout(codex_day, sid).write_text("resume material", encoding="utf-8")
    with ExitStack() as stack:
        handle = await _start(rt, stack, sid, bg=bg)
        handle.keep_transcript = True
        await handle.destroy()
    assert _rollout(codex_day, sid).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("memory_mode", ["incognito", "temporary"])
async def test_a_disposable_codex_session_still_deletes_its_rollout(
    codex_day: Path, memory_mode: str
) -> None:
    rt = _codex_runtime()
    sid = _sid(300)
    _rollout(codex_day, sid).write_text("conversation", encoding="utf-8")
    with ExitStack() as stack:
        await (await _start(rt, stack, sid, bg=False, memory_mode=memory_mode)).destroy()
    assert not _rollout(codex_day, sid).exists()
    assert _rollout(codex_day, _OWN_SID).exists()


@pytest.mark.asyncio
async def test_a_background_rollout_goes_from_the_runtime_extra_env_codex_home(
    codex_day: Path, tmp_path: Path
) -> None:
    """The runtime's child ran with its ``extra_env``, so that is the store searched."""
    moved = tmp_path / "moved" / "sessions" / "2026" / "11" / "10"
    moved.mkdir(parents=True)
    sid = _sid(400)
    for day in (codex_day, moved):
        _rollout(day, sid).write_text("title prompt", encoding="utf-8")
    rt = _codex_runtime()
    rt._extra_env = {"CODEX_HOME": str(tmp_path / "moved")}
    with ExitStack() as stack:
        await (await _start(rt, stack, sid, bg=True)).destroy()
    assert not _rollout(moved, sid).exists()
    assert _rollout(codex_day, sid).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("flagged", [True, False])
async def test_a_kiro_one_liner_still_unlinks_its_replay_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flagged: bool
) -> None:
    """kiro-cli's log of the same handle shape is unlinked whatever the flag says."""
    cli = tmp_path / "cli"
    cli.mkdir()
    # Through the facade, which re-binds the name on every owner (facade mirror guard).
    monkeypatch.setattr(session_handle, "kiro_sessions_dir", lambda: cli)
    sid = "kiro-one-liner"
    for suffix in (".json", ".jsonl"):
        (cli / f"{sid}{suffix}").write_text("title prompt", encoding="utf-8")
    runtime = MagicMock()
    runtime.acp_backend = ACP_BACKEND_KIRO
    runtime._extra_env = {}
    runtime.terminate_session = AsyncMock()
    handle = AcpSessionHandle(sid, asyncio.Queue(), runtime)
    handle.crew_background = flagged
    await handle.destroy()
    assert list(cli.iterdir()) == []

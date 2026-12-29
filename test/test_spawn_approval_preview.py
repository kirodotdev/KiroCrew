"""The spawn approval prompt says when the task it shows is cut.

A bare ``spawn_run(<first 80 characters>)`` makes a cut task look whole, and a
bidi override in those characters reaches every channel as is. Approve starts
the sub-agent with the whole task, so the approver must be able to tell
whether they saw all of it.

Not covered: the channels' own whitespace collapse and redaction, which this
change leaves as they are.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from test_discord_spawn_approval_delivery import _clean_seam  # noqa: F401
from test_discord_spawn_approval_delivery import _governance_permits  # noqa: F401
from test_discord_spawn_approval_delivery import _dispatcher as _discord_dispatcher

from kiro_crew.providers.base import LLMEvent
from kiro_crew.subagent import SubagentManager
from kiro_crew.subagent_manager.admission import spawn_preview
from kiro_crew.subagent_manager.admission.spawn_preview import (
    TASK_HIDDEN,
    spawn_approval_reason,
)
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory")

#: The issue's task: a 63-character sentence, 40 spaces, then a second part.
SENTENCE = "List the files in the repository and report how many there are."
LONG_TASK = SENTENCE + " " * 40 + "Then do SECOND_PART_MARK."


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers):
    """Every manager built here is closed at teardown; the body is in ``conftest``."""


def test_a_task_of_80_characters_or_fewer_is_shown_whole():
    task = "x" * 80
    assert spawn_approval_reason(task) == f"spawn_run({task})"


def test_a_cut_task_is_marked_and_says_how_much_is_missing():
    reason = spawn_approval_reason(LONG_TASK)
    missing = len(LONG_TASK) - len(SENTENCE)
    assert reason == f"spawn_run({SENTENCE} … [+{missing} characters not shown])"
    assert "SECOND_PART_MARK" not in reason


def test_a_task_with_a_format_character_is_replaced_by_a_fixed_line():
    reason = spawn_approval_reason("Summarise README.md \u202e MARKER")
    assert reason == f"spawn_run({TASK_HIDDEN})"
    assert "\u202e" not in reason and "MARKER" not in reason


def test_the_screen_sees_characters_past_the_cut():
    """Redact, then screen the whole task, then clip: a late override still hides it."""
    reason = spawn_approval_reason("a" * 100 + "\u202e")
    assert reason == f"spawn_run({TASK_HIDDEN})"


def test_a_credential_is_redacted_before_the_cut():
    from kiro_crew.testing.synthetic_credentials import github_classic

    token = github_classic()
    reason = spawn_approval_reason(f"use {token} to push")
    assert token not in reason


def _manager(approval) -> SubagentManager:  # type: ignore[no-untyped-def]
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    provider = AsyncMock()
    provider.context_usage_pct = lambda: 0.0

    async def _empty_stream(*_args: object, **_kwargs: object):  # type: ignore[no-untyped-def]
        return
        yield  # noqa: unreachable -- makes this an async generator

    provider.stream = MagicMock(side_effect=lambda *a, **kw: _empty_stream())
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    sessions.reset = AsyncMock()
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_agent_selection = MagicMock(return_value=("template", ""))
    sessions.get_approval_policy = MagicMock(return_value="ask")
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("built_message", None))
    ctx.hooks.auto_approve_subagent_spawn = False
    return SubagentManager(
        sessions=sessions, ctx_builder=ctx, on_spawn_approval=approval, is_yolo=lambda: False
    )


@pytest.mark.asyncio
async def test_the_gate_hands_the_marked_reason_to_the_approval_callback():
    """Red before the fix: the callback got the bare 80-character slice."""
    seen: list[str] = []
    entered = asyncio.Event()

    async def _deny(_rid: str, desc: str, _parent: str = "") -> bool:
        seen.append(desc)
        entered.set()
        return False

    mgr = _manager(_deny)
    info = mgr.spawn(LONG_TASK, parent_session_key="dashboard:chat-7")
    assert info is not None
    await await_until(entered, what="the approval callback")
    assert seen == [spawn_approval_reason(LONG_TASK)]
    assert " … [+" in seen[0]
    assert info.task == LONG_TASK, "the sub-agent's task is unchanged"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "task", [LONG_TASK, "Summarise README.md \u202e MARKER"], ids=["cut", "hidden"]
)
async def test_discord_posts_the_mark_and_never_the_override(task: str) -> None:
    """The channel posts what the gate built: the cut mark, and no U+202E."""
    d, cli, _ = _discord_dispatcher({"u1"})
    pending = asyncio.ensure_future(
        d.deliver_spawn_approval("spawn:a1", spawn_approval_reason(task), d._session_key("u1"))
    )
    for _ in range(50):
        if cli.sent:
            break
        await asyncio.sleep(0)
    text, _components = cli.sent[-1]
    assert "\u202e" not in text
    if task == LONG_TASK:
        assert "… [+65 characters not shown])" in text
    else:
        assert TASK_HIDDEN in text
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending


def test_the_whole_text_is_there_only_for_a_prompt_that_cut_it():
    assert spawn_preview.whole_text() == ""
    with spawn_preview.whole_text_of(LONG_TASK):
        assert spawn_preview.whole_text() == LONG_TASK
    for task in ("short", "a" * 100 + "\u202e"):
        with spawn_preview.whole_text_of(task):
            assert spawn_preview.whole_text() == ""
    with spawn_preview.whole_text_of("x" * (spawn_preview.WHOLE_TEXT_CHARS + 5)):
        assert spawn_preview.whole_text().endswith("x… [+5 characters not shown]")
    assert spawn_preview.whole_text() == ""


def test_the_whole_text_is_redacted():
    from kiro_crew.testing.synthetic_credentials import github_classic

    token = github_classic()
    with spawn_preview.whole_text_of(f"{'x ' * 60} use {token} to push"):
        assert spawn_preview.whole_text() and token not in spawn_preview.whole_text()


@pytest.mark.asyncio
async def test_the_dashboard_card_gets_the_whole_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person read 80 characters of what their yes starts, and could open no more."""
    from kiro_crew.slack.gateway import GatewayOrchestrator

    raised: list[dict] = []

    async def request_approval(_id: str, _source: str, title: str, **card: object) -> bool:
        raised.append({"title": title, **card})
        return False

    state = _make_state(tmp_path)
    monkeypatch.setattr(state, "request_approval", request_approval)
    gateway = SimpleNamespace(
        slack=None,
        _owner_id="",
        dashboard_state=state,
        _cfg=SimpleNamespace(hooks={}),
        _approval_mode="reads",
        autonudge_svc=None,
        sessions=None,
        _dashboard_client_attached=lambda: True,
    )
    callback = GatewayOrchestrator._interactive_approval(gateway, "subagent")

    async def approval(request_id: str, description: str, parent: str = "") -> bool:
        event = LLMEvent(kind="permission_request", request_id=request_id, title=description)
        return await callback(event, parent)

    mgr = _manager(approval)
    info = mgr.spawn(LONG_TASK, parent_session_key="dashboard:chat-7")
    assert info is not None
    await await_until(mgr._tasks[info.id])
    [card] = raised
    assert card["title"] == spawn_approval_reason(LONG_TASK)
    assert card["tool_input"] == LONG_TASK

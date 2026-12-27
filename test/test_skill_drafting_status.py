"""A running skill-detection pass is visible before it stages anything."""

from __future__ import annotations

import asyncio
import json
import threading
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import pytest

from kiro_crew import skills_drafting
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import server
from kiro_crew.dashboard.handlers import prompts
from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader
from kiro_crew.skills_drafting import (
    drafting_state,
    last_check,
    set_skill_drafting_hook,
    skill_drafting,
)
from kiro_crew.testing.wait import async_wait_until, default_timeout

_KEY = "dashboard:chat-drafting"


def test_overlapping_passes_announce_once_and_outlive_a_failing_observer() -> None:
    set_skill_drafting_hook(hook := MagicMock(side_effect=RuntimeError("loop closing")))
    with skill_drafting():
        with skill_drafting():
            inner = drafting_state()
        assert inner != drafting_state() and drafting_state()[0]  # an end is a change too
        assert hook.call_args_list == [call(True)]
    assert not drafting_state()[0]
    assert hook.call_args_list == [call(True), call(False)]


def _consolidator(tmp_path) -> HistoryConsolidator:
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    memory = MemoryStore(workspace=tmp_path / "memory")
    memory.init()
    for i in range(4):
        log.append(_KEY, "assistant", f"step {i}", tools=["execute_bash"])
    return HistoryConsolidator(
        log=log,
        memory=memory,
        skills_loader=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        auto_skills_enabled=True,
        auto_min_tool_calls=2,
    )


@pytest.mark.asyncio
async def test_the_pending_read_says_drafting_from_the_model_call_to_the_staging(tmp_path) -> None:
    c = _consolidator(tmp_path)
    state = SimpleNamespace(context_builder=SimpleNamespace(skills=c._skills_loader))
    request = SimpleNamespace(app={"state": state})
    during: list[bool] = []

    async def _drafting() -> bool:
        return json.loads((await prompts.api_skills_pending(request)).body)["drafting"]

    async def _llm(_prompt: str) -> dict:
        during.append(await _drafting())
        return {"new_skill": {"slug": "x"}}

    async def _late_worker(*args, to_thread=asyncio.to_thread, **kwargs):
        if during:  # past the model call: this is the handoff to the staging worker
            during.append(await _drafting())
        return await to_thread(*args, **kwargs)

    set_skill_drafting_hook(hook := MagicMock())
    with (
        patch.object(c, "_call_llm", side_effect=_llm),
        patch.object(c, "_process_auto_skills", lambda *a, **k: during.append(drafting_state()[0])),
        patch.object(asyncio, "to_thread", _late_worker),
    ):
        await c._run_skill_detection(_KEY)

    assert during == [True, True, True]
    assert hook.call_args_list == [call(True), call(False)]
    with ExitStack() as held, patch.object(state.context_builder, "skills") as skills:
        (reads := skills.list_pending_skills).side_effect = lambda: [  # the third ends every pass
            held.close() if reads.call_count == 3 else held.enter_context(skill_drafting())
        ]
        assert [await _drafting(), reads.call_count, await _drafting()] == [False, 3, True]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "found"),
    [
        ({"new_skill": None, "refined_skill": None}, False),
        ({"new_skill": {"slug": "x"}}, True),
        ({"new_skill": None, "refined_skill": {"name": "auto/x"}}, True),
    ],
)
async def test_the_last_check_is_there_when_the_end_is_announced(tmp_path, answer, found) -> None:
    c = _consolidator(tmp_path)
    state = SimpleNamespace(context_builder=SimpleNamespace(skills=c._skills_loader))
    request = SimpleNamespace(app={"state": state})
    announced: list[tuple] = []
    set_skill_drafting_hook(lambda active: announced.append((active, last_check())))
    with (
        patch.object(c, "_call_llm", return_value=answer),
        patch.object(c, "_process_auto_skills") as staging,
        patch.object(skills_drafting, "time", SimpleNamespace(time=lambda: 1234.5)),
    ):
        staging.side_effect = lambda *a, **k: announced.append(("staging", last_check()))
        await c._run_skill_detection(_KEY)

    result = {"at": 1234.5, "found": found}
    assert announced == [(True, None), ("staging", None), (False, result)]
    body = json.loads((await prompts.api_skills_pending(request)).body)
    assert body["last_check"] == result

    # A pass that got no usable answer says nothing, so the result before it stays.
    for unusable in (
        None,
        {"newSkill": None},
        {"new_skill": "null"},
        {"new_skill": None, "refined_skill": []},
    ):
        c._last_skillgen_marker.clear()
        with patch.object(c, "_call_llm", return_value=unusable) as asked:
            await c._run_skill_detection(_KEY)
        asked.assert_awaited_once()
        assert last_check() == result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "off",
    [
        None,
        ("skills", "auto_create_from_sessions"),
        ("memory", "persistence_enabled"),
        ("memory", "writes_enabled"),
    ],
)
async def test_the_pending_read_names_the_hours_only_while_checks_can_run(tmp_path, off) -> None:
    cfg = KiroCrewConfig()
    cfg.skills.auto_create_from_sessions = True
    cfg.memory.history_idle_hours = 6.0
    if off:
        setattr(getattr(cfg, off[0]), off[1], False)
    loader = SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)
    state = SimpleNamespace(context_builder=SimpleNamespace(skills=loader))
    request = SimpleNamespace(app={"state": state})
    with patch.object(KiroCrewConfig, "load", return_value=cfg):
        response = await prompts.api_skills_pending(request)
        with patch.object(loader, "list_pending_skills", side_effect=PermissionError):
            unlisted = await prompts.api_skills_pending(request)
    assert json.loads(response.body)["check_hours"] == (None if off else 6.0)
    assert json.loads(unlisted.body) == json.loads(response.body)


@pytest.mark.asyncio
async def test_a_failed_model_call_ends_the_status(tmp_path) -> None:
    c = _consolidator(tmp_path)
    with patch.object(c, "_call_llm", side_effect=RuntimeError), pytest.raises(RuntimeError):
        await c._run_skill_detection(_KEY)
    assert not drafting_state()[0]


@pytest.mark.asyncio
async def test_a_cancelled_pass_stays_visible_until_its_staging_ends(tmp_path) -> None:
    c = _consolidator(tmp_path)
    staging, release = threading.Event(), threading.Event()

    def _process(*_args, **_kwargs) -> None:
        staging.set()
        release.wait(default_timeout())

    with (
        patch.object(c, "_call_llm", return_value={"new_skill": {"slug": "x"}}),
        patch.object(c, "_process_auto_skills", _process),
    ):
        run = asyncio.ensure_future(c._run_skill_detection(_KEY))
        try:
            await async_wait_until(staging.is_set)
            run.cancel()
            with pytest.raises(asyncio.CancelledError):
                await run
            assert drafting_state()[0]
        finally:
            release.set()
    await async_wait_until(lambda: not drafting_state()[0])


@pytest.mark.asyncio
async def test_the_gateway_broadcasts_start_and_end_on_the_serving_loop(monkeypatch) -> None:
    monkeypatch.setattr(server, "set_pending_staged_hook", lambda _hook: None)
    monkeypatch.setattr(server, "set_pending_consumed_hook", lambda _hook: None)
    loop = asyncio.get_running_loop()
    frames: list[tuple] = []
    state = MagicMock(serving_loop=loop)
    state.broadcast_ws = lambda *f: frames.append((*f, asyncio.get_running_loop() is loop))
    server._register_pending_skill_hooks(state)
    await asyncio.to_thread(skill_drafting()(lambda: None))
    await async_wait_until(lambda: len(frames) == 2, describe=lambda: frames)
    assert frames == [("skills.drafting_changed", {"active": on}, True) for on in (True, False)]

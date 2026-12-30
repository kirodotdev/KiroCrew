"""Which model Crew's own background callers start ``kirocrew-lite`` on.

Default Model is pinned and Background Model is Auto or pinned, with and without a
``templates.kirocrew-lite.model``. The guide says of Background Model:
"Auto lets the provider pick, and does not follow your Default Model." Each caller here
is the real one, over the real ``SessionManager``, the real config file, the real
``kirocrew-lite`` spec (written by its installer) and the real provider factory. Only
``AcpProvider`` (no engine runs) and the reply stream are replaced; the model recorded
is the one the factory hands ``AcpProvider`` at construction ("" = the provider picks).
An app's ``run_oneshot`` takes the same path and is not covered here. The last tests
save a setting during or between jobs on the shared ``_consolidate`` session, with no
watcher to reset it, and check the model of the session each next job's prompt goes to.
The last two run the real config watcher and cancel its Background Model applier while
the reset records the idle ``_consolidate`` session's end or shuts it down, as the
watcher's deadline would.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import llm_helpers
from kiro_crew.agent import _install_lite_agent_fallback
from kiro_crew.agent_discovery import clear_list_agents_cache
from kiro_crew.config.loader import (
    KiroCrewConfig,
    build_provider_factory,
    config_path,
    kiro_agents_dir,
)
from kiro_crew.dashboard import request_priority
from kiro_crew.dashboard.handlers import member_export
from kiro_crew.llm_helpers_parts import background_turns
from kiro_crew.session import SessionManager
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import async_wait_until, default_timeout
from kiro_crew.workflows import service as workflow_service

#: These tests start background helper turns, which are refused while the host's
#: memory posture is critical (see ``ample_host_free_memory``).
pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

DEFAULT_MODEL_PIN = "model-chat"
BACKGROUND_PIN = "model-background"
TEMPLATE_PIN = "model-template"
SAVED_PIN = "model-saved"
SCRIPT = (
    'META = {"name": "demo", "description": "d"}\n'
    "async def workflow(ctx):\n"
    "    return {'ok': True}\n"
)


class _Recorder:
    """Stands where ``AcpProvider`` does and keeps the keywords it was built with."""

    built: list[dict] = []

    def __new__(cls, **kwargs):
        cls.built.append(kwargs)
        provider = AsyncMock()
        provider.is_process_alive = lambda: True
        provider.is_alive = lambda: True
        provider.context_usage_pct = lambda: 0.0
        provider.has_active_turn = lambda: False
        provider.set_delete_delay = lambda _s: None
        provider.client.reclaim = lambda: None
        provider.cwd = ""
        provider.session_id = ""
        provider.sandbox_mode = None
        provider.built_with = kwargs.get("model") or ""
        return provider


async def _background_turn(sessions) -> str:
    """One consolidation turn; the model of the session its prompt went to."""
    from kiro_crew.session import CONSOLIDATE_KEY

    async with llm_helpers.background_turn(
        sessions, task="consolidation", agent="kirocrew-lite", session_key=CONSOLIDATE_KEY
    ) as client:
        return client.built_with


async def _workflow_author(sessions):
    service = workflow_service.WorkflowService(sessions=sessions, persist=False)
    assert (await service.author("do a tiny thing"))["ok"] is True


async def _lessons_draft(sessions):
    request = SimpleNamespace(app={"state": SimpleNamespace(sessions=sessions)})
    await member_export._draft_turn(request, "distill these lessons")


CALLERS = [_background_turn, _workflow_author, _lessons_draft]


@pytest.fixture
def started_on(monkeypatch):
    """Run one caller under a config; return the model of every ``kirocrew-lite`` start."""

    async def _stream(_provider, _message, **_kwargs):
        return SCRIPT

    monkeypatch.setattr("kiro_crew.providers.acp.AcpProvider", _Recorder)
    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
    monkeypatch.setattr(workflow_service, "stream_and_collect", _stream)
    monkeypatch.setattr(
        request_priority, "owner_start_priority", lambda _r: StartPriority.BACKGROUND
    )

    async def _run(caller, *, background: str, template: str = "") -> list[str]:
        roles = {"background": background} if background else {}
        doc: dict = {
            "agent": {"model": DEFAULT_MODEL_PIN, "role_models": roles},
            "session": {"pool_size": 0},
        }
        if template:
            doc["templates"] = {"kirocrew-lite": {"model": template}}
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc), encoding="utf-8")
        kiro_agents_dir().mkdir(parents=True, exist_ok=True)
        _install_lite_agent_fallback()
        clear_list_agents_cache()
        spec = json.loads((kiro_agents_dir() / "kirocrew-lite.json").read_text(encoding="utf-8"))
        assert spec["model"] == (background or "auto")

        _Recorder.built = []
        cfg = KiroCrewConfig.load()
        assert cfg.agent.model == DEFAULT_MODEL_PIN
        assert cfg.agent.role_models.get("background", "") == background
        sessions = SessionManager(cfg, provider_factory=build_provider_factory(cfg))
        try:
            await caller(sessions)
        finally:
            await sessions.close_all()
        assert {b["agent"] for b in _Recorder.built} == {"kirocrew-lite"}
        return [b["model"] or "" for b in _Recorder.built]

    return _run


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", CALLERS)
async def test_background_auto_does_not_start_on_the_default_model(started_on, caller):
    assert await started_on(caller, background="") == [""]


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", CALLERS)
async def test_a_background_pin_is_the_model_it_starts_on(started_on, caller):
    """Control, passes on main: a set Background Model already reaches these callers."""
    assert await started_on(caller, background=BACKGROUND_PIN) == [BACKGROUND_PIN]


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", CALLERS)
@pytest.mark.parametrize(
    "background", ["", BACKGROUND_PIN], ids=["background-auto", "background-pin"]
)
async def test_a_template_pin_is_the_model_it_starts_on(started_on, caller, background):
    """Control, passes on main: ``templates.kirocrew-lite.model`` outranks the Background Model."""
    assert await started_on(caller, background=background, template=TEMPLATE_PIN) == [TEMPLATE_PIN]


#: Set while one job a test watches runs, so a read by any other job goes straight
#: to the real resolver (``asyncio.to_thread`` and new tasks copy it).
_THIS_JOB: contextvars.ContextVar[bool] = contextvars.ContextVar("this_job", default=False)


async def _as_this_job(job):
    previous = _THIS_JOB.get()
    _THIS_JOB.set(True)
    try:
        return await job
    finally:
        _THIS_JOB.set(previous)


def _save_background(model: str) -> None:
    doc = json.loads(config_path().read_text(encoding="utf-8"))
    doc["agent"]["role_models"]["background"] = model
    config_path().write_text(json.dumps(doc), encoding="utf-8")


def _save_template(model: str) -> None:
    doc = json.loads(config_path().read_text(encoding="utf-8"))
    doc.setdefault("templates", {})["kirocrew-lite"] = {"model": model}
    config_path().write_text(json.dumps(doc), encoding="utf-8")


async def _reset_lands(sessions) -> None:
    """Wait for a reset deferred to the end of a turn (``reset_after_turns``)."""
    from kiro_crew.session import CONSOLIDATE_KEY

    pending = sessions._deferred_resets.get(CONSOLIDATE_KEY)
    if pending is not None:
        await asyncio.wait_for(pending[1], default_timeout())


@pytest.mark.asyncio
async def test_a_save_during_a_start_reaches_the_next_job(started_on, monkeypatch):
    """A Background Model saved after a job reads its model and before its session starts.

    The watcher's reset finds no session while that start is in flight, so the job
    runs on the model it read; the next job on the same key must start on the saved one.
    """
    read = background_turns.background_session_model
    job_reads: list[str] = []

    def saved_after_the_first_read() -> str:
        model = read()
        if _THIS_JOB.get():
            job_reads.append(model)
            if len(job_reads) == 1:
                _save_background(SAVED_PIN)
        return model

    monkeypatch.setattr(background_turns, "background_session_model", saved_after_the_first_read)
    ran_on: list[str] = []

    async def jobs(sessions):
        ran_on.append(await _as_this_job(_background_turn(sessions)))
        await _reset_lands(sessions)
        ran_on.append(await _background_turn(sessions))

    assert await started_on(jobs, background=BACKGROUND_PIN) == [BACKGROUND_PIN, SAVED_PIN]
    assert ran_on == [BACKGROUND_PIN, SAVED_PIN]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("save", "saved"),
    [(_save_background, SAVED_PIN), (_save_template, TEMPLATE_PIN)],
    ids=["background-model", "template-pin"],
)
async def test_a_save_between_jobs_reaches_the_next_job(started_on, save, saved):
    """Saved between two jobs, with nothing else resetting the open session.

    No watcher runs here, as none resets these sessions for the template pin. The
    second job's own prompt goes to a session started on the saved model.
    """
    ran_on: list[str] = []

    async def jobs(sessions):
        ran_on.append(await _background_turn(sessions))
        save(saved)
        ran_on.append(await _background_turn(sessions))

    assert await started_on(jobs, background=BACKGROUND_PIN) == [BACKGROUND_PIN, saved]
    assert ran_on == [BACKGROUND_PIN, saved]


@pytest.mark.asyncio
async def test_a_job_cancelled_during_its_check_leaves_it_to_the_next(started_on, monkeypatch):
    """A save during a job's start, and that job is cancelled while it compares the models.

    The next job is not refused, and its own prompt goes to a session started on the
    saved model.
    """
    read = background_turns.background_session_model
    job_reads: list[str] = []
    timed_out: list[bool] = []
    compare_read, finish, returned = threading.Event(), threading.Event(), threading.Event()

    def saved_then_blocked() -> str:
        model = read()
        if _THIS_JOB.get():
            job_reads.append(model)
            if len(job_reads) == 1:
                _save_background(SAVED_PIN)
            else:
                compare_read.set()
                timed_out.append(not finish.wait(default_timeout()))
                returned.set()
        return model

    monkeypatch.setattr(background_turns, "background_session_model", saved_then_blocked)
    ran_on: list[str] = []

    async def jobs(sessions):
        job = asyncio.create_task(_as_this_job(_background_turn(sessions)))
        try:
            await async_wait_until(compare_read.is_set)
            job.cancel()
            done, _ = await asyncio.wait({job}, timeout=default_timeout())
            assert job in done, "the cancelled job's teardown finished"
            assert job.cancelled()
        finally:
            finish.set()
        await async_wait_until(returned.is_set)
        ran_on.append(await _background_turn(sessions))

    assert await started_on(jobs, background=BACKGROUND_PIN) == [BACKGROUND_PIN, SAVED_PIN]
    assert timed_out == [False], "the job's comparison returned before it was cancelled"
    assert ran_on == [SAVED_PIN]


def _watch(sessions) -> None:
    """Put the dashboard's config appliers on the real config watcher, over *sessions*."""
    from aiohttp import web

    from kiro_crew.config import live
    from kiro_crew.dashboard.server import _register_config_watch

    state = MagicMock()
    state.sessions = sessions
    state.dismiss_notification = AsyncMock(return_value=(False, True))
    _register_config_watch(web.Application(), state, KiroCrewConfig.load())
    live.watch().prime(KiroCrewConfig.load())


async def _cancel_the_applier_once(sessions, reached: asyncio.Event) -> None:
    """Save a Background Model through the real config watcher and cancel its applier
    once *reached* is set, as the watcher's deadline does to an applier past it."""
    from kiro_crew.config import live

    _watch(sessions)
    _save_background(SAVED_PIN)
    applying = asyncio.create_task(live.watch().refresh_now())
    await async_wait_until(reached.is_set)
    applying.cancel()
    done, _ = await asyncio.wait({applying}, timeout=default_timeout())
    assert applying in done, "the cancel reached the applier"
    assert applying.cancelled()


@pytest.mark.asyncio
async def test_a_cancelled_applier_still_finishes_the_shutdown_its_reset_began(started_on):
    """Cancelled while its reset shuts down the idle ``_consolidate`` session, which the
    reset has already taken out of the registry, the applier's shutdown still finishes:
    nothing could find the session's process again."""
    from kiro_crew.session import CONSOLIDATE_KEY

    began, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def slow_shutdown() -> None:
        began.set()
        await release.wait()
        finished.set()

    async def jobs(sessions):
        await _background_turn(sessions)
        sessions.get_provider(CONSOLIDATE_KEY).shutdown = slow_shutdown
        try:
            await _cancel_the_applier_once(sessions, began)
            assert sessions.get_provider(CONSOLIDATE_KEY) is None, "the reset removed it"
        finally:
            release.set()
        await async_wait_until(
            finished.is_set, describe=lambda: "the removed session's shutdown never finished"
        )

    assert await started_on(jobs, background=BACKGROUND_PIN) == [BACKGROUND_PIN]


@pytest.mark.asyncio
async def test_a_cancel_while_the_reset_records_the_end_still_shuts_the_session_down(
    started_on, monkeypatch
):
    """The cancel can also land after the reset took the session out of the registry and
    before its shutdown began, while the reset records the session's end."""
    from kiro_crew import session_lifecycle
    from kiro_crew.session import CONSOLIDATE_KEY

    recording, release, shut_down = asyncio.Event(), asyncio.Event(), asyncio.Event()
    record = session_lifecycle.record_sessions_ended

    async def held_record(keys, **kwargs):
        if CONSOLIDATE_KEY in keys:
            recording.set()
            await release.wait()
        return await record(keys, **kwargs)

    async def shutdown() -> None:
        shut_down.set()

    monkeypatch.setattr(session_lifecycle, "record_sessions_ended", held_record)

    async def jobs(sessions):
        await _background_turn(sessions)
        sessions.get_provider(CONSOLIDATE_KEY).shutdown = shutdown
        try:
            await _cancel_the_applier_once(sessions, recording)
        finally:
            release.set()
        await async_wait_until(
            shut_down.is_set, describe=lambda: "the session the reset took was never shut down"
        )

    assert await started_on(jobs, background=BACKGROUND_PIN) == [BACKGROUND_PIN]


@pytest.mark.asyncio
async def test_one_save_of_both_spawn_settings_resets_the_sessions_once(started_on):
    """A save that changes ``agent.env`` and ``templates.kirocrew-lite.model`` together
    resets the background sessions once, so the next job starts once."""
    from kiro_crew.config import live
    from kiro_crew.session import BACKGROUND_KEY, CONSOLIDATE_KEY, WRITING_STYLE_KEY

    resets: list[tuple[str, ...]] = []

    async def jobs(sessions):
        await _background_turn(sessions)
        reset = sessions.reset_after_turns

        async def counted(keys):
            resets.append(tuple(keys))
            return await reset(keys)

        sessions.reset_after_turns = counted
        _watch(sessions)
        doc = json.loads(config_path().read_text(encoding="utf-8"))
        doc["agent"]["env"] = {"BACKGROUND_PROBE": "after"}
        doc.setdefault("templates", {})["kirocrew-lite"] = {"model": TEMPLATE_PIN}
        config_path().write_text(json.dumps(doc), encoding="utf-8")
        change = await live.watch().refresh_now()
        assert change is not None and change.touched("agent.env")

    await started_on(jobs, background=BACKGROUND_PIN)
    assert resets == [(BACKGROUND_KEY, CONSOLIDATE_KEY, WRITING_STYLE_KEY)]

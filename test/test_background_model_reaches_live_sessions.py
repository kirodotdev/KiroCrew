"""A saved Background Model, or template pin, must be the model the next background job runs on.

Real path: a real ``SessionManager`` and provider factory start the repository's fake
KAS engine as a child process, the real consolidation and skill-judge callers run
their turns, a turn on the rewrite session opens it as a Bot's writing-style rewrite
does, and the real config watcher applies an edit of ``config.json`` through
the dashboard server's own appliers. The engine logs the model it was told to use
for the session of each prompt; the test counts prompts on the replaced model.

Every case reads one engine lifecycle, run by whichever case asks first: one manager
takes each change in turn, and the only engine starts are the first job's and the
ones a change or a reset is meant to cause.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import history_consolidation
from kiro_crew import history_consolidation_pass as consolidation_pass
from kiro_crew import history_consolidation_skills as skills
from kiro_crew.config import live
from kiro_crew.testing.fake_kas_engine import fake_kas_engine_env
from kiro_crew.testing.wait import default_timeout

# One engine lifecycle for the module (testing-conventions: a real interpreter child is
# started once per module), in the group test_consolidation_background_auto_model.py
# shares, so the two modules' engine starts run on one worker, one at a time. The case
# that asks first runs all of it: 31 s on a lightly loaded and 65 s on a fully loaded
# 16-core Linux host, more than half the suite's 120 s, so the module's timeout is
# about twice the slower run.
pytestmark = [
    pytest.mark.usefixtures("ample_host_free_memory"),
    pytest.mark.xdist_group("background_model_engine"),
    pytest.mark.timeout(150),
]

ENGINE = Path(__file__).with_name("model_logging_engine.py")
OLD, NEW, THIRD, TEMPLATE = "model-old", "model-new", "model-third", "model-template"
JOBS = 5  # of each kind, after each change


def _save(model: str, probe: str, template: str = "") -> None:
    from kiro_crew.config.loader import config_path

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    doc: dict = {"agent": {"sandbox": "off", "role_models": {"background": model}}}
    doc["agent"]["env"] = {"ENGINE_ENV_PROBE": probe}
    if template:
        doc["templates"] = {"kirocrew-lite": {"model": template}}
    path.write_text(json.dumps(doc), encoding="utf-8")


def _lite_spec_model() -> str:
    from kiro_crew.agent import kiro_agents_dir_path

    spec = kiro_agents_dir_path() / "kirocrew-lite.json"
    return json.loads(spec.read_text(encoding="utf-8")).get("model") or "auto"


async def _consolidate(sessions: object, text: str) -> None:
    owner = SimpleNamespace(_sessions=sessions, _logger=logging.getLogger("t"))
    # The fake answers prose, not the JSON a pass wants; its request is what counts.
    with contextlib.suppress(history_consolidation._ConsolidationReplyUnusable):
        await consolidation_pass._call_llm(owner, text)


async def _judge(sessions: object, text: str) -> None:
    owner = SimpleNamespace(_sessions=sessions, _logger=logging.getLogger("t"))
    assert await skills._dedupe_judge(owner, text)


async def _restyle(sessions: object, text: str) -> None:
    """A turn on ``_writing_style``, opened as ``member_writing_style_turn._restyle`` opens it."""
    from kiro_crew.llm_helpers import ToolApprovalPolicy, background_turn, stream_and_collect
    from kiro_crew.session import BACKGROUND_AGENT, WRITING_STYLE_KEY

    async with background_turn(
        sessions,
        task="writing_style",
        agent=BACKGROUND_AGENT,
        session_key=WRITING_STYLE_KEY,
        fresh_conversation=True,
    ) as client:
        await stream_and_collect(client, text, approval_policy=ToolApprovalPolicy.REJECT_ALL)


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    """``(start, prompts)``: a manager with the server's appliers, and the engine's log."""
    from aiohttp import web

    from kiro_crew.acp import session_handle
    from kiro_crew.agent import rebuild_agent_config_reporting
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.config.loader import build_provider_factory
    from kiro_crew.dashboard.server import _register_config_watch
    from kiro_crew.session import SessionManager

    monkeypatch.setattr(
        session_handle, "_MCP_DRAIN_NO_REPORT_CEILING", 0.05  # the fake reports no server
    )
    log = tmp_path / "model.jsonl"
    monkeypatch.setenv("MODEL_LOG", str(log))
    monkeypatch.setenv("ENGINE_MODELS", ",".join(("auto", OLD, NEW, THIRD, TEMPLATE)))
    for name, value in fake_kas_engine_env(tmp_path / "engine", ENGINE).items():
        monkeypatch.setenv(name, value)

    def start(model: str, probe: str):
        _save(model, probe)
        cfg = KiroCrewConfig.load()
        assert cfg.agent.acp_backend == "kas"  # the shipped default, not set here
        _path, wrote = rebuild_agent_config_reporting()
        assert wrote and _lite_spec_model() == model
        sessions = SessionManager(cfg, provider_factory=build_provider_factory(cfg))
        state = MagicMock()
        state.sessions = sessions
        state.dismiss_notification = AsyncMock(return_value=(False, True))
        app = web.Application()
        _register_config_watch(app, state, cfg)
        live.watch().prime(cfg)
        return sessions

    def prompts() -> list[dict]:
        lines = log.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    return start, prompts


async def _change_to(model: str, probe: str = "before") -> None:
    _save(model, probe)
    change = await live.watch().refresh_now()
    assert change is not None and change.touched("agent.role_models.background")
    assert live.watch().snapshot().agent.resolve_model("background") == model
    # What the setting is documented to do did happen: the spec names the new model.
    assert _lite_spec_model() == model


async def _change_during_a_turn(sessions: object, model: str) -> dict[str, bool]:
    """Change the setting while a consolidation turn holds ``_consolidate``."""
    from kiro_crew.llm_helpers import ToolApprovalPolicy, background_turn, stream_and_collect
    from kiro_crew.session import CONSOLIDATE_KEY

    async with background_turn(
        sessions,
        task="consolidation",
        agent="kirocrew-lite",
        session_key=CONSOLIDATE_KEY,
        fresh_conversation=True,
    ) as client:
        await stream_and_collect(
            client,
            "[during-a-turn] DURING before the change",
            approval_policy=ToolApprovalPolicy.REJECT_ALL,
        )
        await _change_to(model)
        kept = sessions.get_provider(CONSOLIDATE_KEY) is client
        await stream_and_collect(
            client,
            "[during-a-turn] DURING after the change",
            approval_policy=ToolApprovalPolicy.REJECT_ALL,
        )
    # The reset deferred to the end of the turn (``reset_after_turns``).
    pending = sessions._deferred_resets.get(CONSOLIDATE_KEY)
    if pending is not None:
        await asyncio.wait_for(pending[1], default_timeout())
    return {
        "kept during the turn": kept,
        "reset after it": sessions.get_provider(CONSOLIDATE_KEY) is not client,
    }


async def _run(start) -> dict[str, bool]:
    """Every case's steps, in order, on one manager; what the engine log cannot show."""
    from kiro_crew.session import BACKGROUND_KEY, CONSOLIDATE_KEY

    flags: dict[str, bool] = {}
    sessions = start(OLD, probe="before")
    try:
        # A cheaper pin, for consolidation, the skill judge and a rewrite at once.
        await _consolidate(sessions, "[consolidate-cheaper-pin] BEFORE")
        await _judge(sessions, "[judge-cheaper-pin] BEFORE")
        await _restyle(sessions, "[restyle-cheaper-pin] BEFORE")
        await _change_to(NEW)
        for i in range(JOBS):
            await _consolidate(sessions, f"[consolidate-cheaper-pin] AFTER {i}")
            await _judge(sessions, f"[judge-cheaper-pin] AFTER {i}")
            await _restyle(sessions, f"[restyle-cheaper-pin] AFTER {i}")
        # Auto, from that pin.
        await _consolidate(sessions, "[consolidate-auto] BEFORE")
        await _change_to("auto")
        for i in range(JOBS):
            await _consolidate(sessions, f"[consolidate-auto] AFTER {i}")
        # A change while a turn holds the session.
        flags.update(await _change_during_a_turn(sessions, THIRD))
        for i in range(JOBS):
            await _consolidate(sessions, f"[during-a-turn] AFTER {i}")
        # agent.env alone.
        await _consolidate(sessions, "[agent-env] BEFORE")
        await _restyle(sessions, "[restyle-agent-env] BEFORE")
        _save(THIRD, probe="after")
        change = await live.watch().refresh_now()
        flags["agent.env change seen"] = change is not None and change.touched("agent.env")
        for i in range(JOBS):
            await _consolidate(sessions, f"[agent-env] AFTER {i}")
            await _restyle(sessions, f"[restyle-agent-env] AFTER {i}")
        # templates.kirocrew-lite.model alone, for consolidation, the skill judge and a
        # rewrite.
        await _consolidate(sessions, "[template-pin] BEFORE")
        await _judge(sessions, "[template-pin] BEFORE")
        await _restyle(sessions, "[restyle-template-pin] BEFORE")
        _save(THIRD, probe="after", template=TEMPLATE)
        change = await live.watch().refresh_now()
        flags["template change seen"] = change is not None and change.touched("templates")
        for i in range(JOBS):
            await _consolidate(sessions, f"[template-pin] AFTER {i}")
            await _judge(sessions, f"[template-pin] AFTER {i}")
            await _restyle(sessions, f"[restyle-template-pin] AFTER {i}")
        # Control: both sessions restarted by hand after a change.
        await _change_to(NEW, probe="after")
        await sessions.reset(BACKGROUND_KEY)
        await sessions.reset(CONSOLIDATE_KEY)
        for i in range(JOBS):
            await _consolidate(sessions, f"[control] AFTER {i}")
    finally:
        await sessions.close_all()
    return flags


@dataclass
class _Lifecycle:
    prompts: list[dict] = field(default_factory=list)
    flags: dict[str, bool] = field(default_factory=dict)
    error: BaseException | None = None
    ran: bool = False


@pytest.fixture(scope="module")
def lifecycle() -> _Lifecycle:
    """The module's one engine lifecycle; :func:`_observed` runs it once."""
    return _Lifecycle()


async def _observed(lifecycle: _Lifecycle, gateway) -> tuple[list[dict], dict[str, bool]]:
    """Run the lifecycle under the first asking case's isolated home, then reuse it."""
    if not lifecycle.ran:
        lifecycle.ran = True
        start, prompts = gateway
        try:
            lifecycle.flags = await _run(start)
        except BaseException as exc:
            lifecycle.error = exc
            raise
        finally:
            with contextlib.suppress(FileNotFoundError):
                lifecycle.prompts = prompts()
    if lifecycle.error is not None:
        raise AssertionError("the shared engine lifecycle failed") from lifecycle.error
    return lifecycle.prompts, lifecycle.flags


def _rows(prompts: list[dict], tag: str) -> list[dict]:
    return [p for p in prompts if tag in p["text"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "before", "new"),
    [
        ("consolidate-cheaper-pin", OLD, NEW),
        ("judge-cheaper-pin", OLD, NEW),
        ("restyle-cheaper-pin", OLD, NEW),
        ("consolidate-auto", NEW, "auto"),
    ],
    ids=["consolidate-cheaper-pin", "judge-cheaper-pin", "restyle-cheaper-pin", "consolidate-auto"],
)
async def test_jobs_after_a_background_model_change_run_on_the_new_model(
    gateway, lifecycle, case, before, new
):
    prompts, _flags = await _observed(lifecycle, gateway)
    assert [p["model"] for p in _rows(prompts, f"[{case}] BEFORE")] == [
        before
    ], "the job before the change ran on the setting then in force"

    after = [p["model"] for p in _rows(prompts, f"[{case}] AFTER")]
    assert len(after) == JOBS
    stale = len(after) - after.count(new)
    assert stale == 0, f"{stale} of {JOBS} prompts ran on {before} after the setting became {new}"


@pytest.mark.asyncio
async def test_a_change_during_a_turn_waits_for_that_turn_to_end(gateway, lifecycle):
    """The turn holding ``_consolidate`` keeps its session; the next job gets a new one."""
    prompts, flags = await _observed(lifecycle, gateway)
    assert flags["kept during the turn"], "the change replaced the session a turn held"
    assert flags["reset after it"], "the session was not reset once the turn ended"
    during = _rows(prompts, "[during-a-turn] DURING")
    assert [p["model"] for p in during] == ["auto", "auto"]
    assert during[0]["sid"] == during[1]["sid"], "the running turn kept its session"
    assert [p["model"] for p in _rows(prompts, "[during-a-turn] AFTER")] == [THIRD] * JOBS


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["agent-env", "restyle-agent-env"])
async def test_jobs_after_an_agent_env_change_start_with_the_new_value(gateway, lifecycle, case):
    prompts, flags = await _observed(lifecycle, gateway)
    assert flags["agent.env change seen"]
    assert [p["probe"] for p in _rows(prompts, f"[{case}] BEFORE")] == ["before"]
    assert [p["probe"] for p in _rows(prompts, f"[{case}] AFTER")] == ["after"] * JOBS


@pytest.mark.asyncio
async def test_jobs_after_a_template_pin_change_run_on_the_pin(gateway, lifecycle):
    """``templates.kirocrew-lite.model`` saved: every open session starts again on it."""
    prompts, flags = await _observed(lifecycle, gateway)
    assert flags["template change seen"]
    assert [p["model"] for p in _rows(prompts, "[template-pin] BEFORE")] == [THIRD, THIRD]
    after = [p["model"] for p in _rows(prompts, "[template-pin] AFTER")]
    assert after == [TEMPLATE] * (2 * JOBS)
    assert [p["model"] for p in _rows(prompts, "[restyle-template-pin] BEFORE")] == [THIRD]
    restyled = [p["model"] for p in _rows(prompts, "[restyle-template-pin] AFTER")]
    assert restyled == [TEMPLATE] * JOBS


@pytest.mark.asyncio
async def test_control_a_session_started_after_the_change_runs_on_the_new_model(gateway, lifecycle):
    """Passes on main: the same harness sees the new model once the old session is gone."""
    prompts, _flags = await _observed(lifecycle, gateway)
    assert [p["model"] for p in _rows(prompts, "[control] AFTER")] == [NEW] * JOBS

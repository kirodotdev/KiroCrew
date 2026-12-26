"""Which model Crew's own background callers start ``kirocrew-lite`` on.

Default Model is pinned and Background Model is Auto or pinned, with and without a
``templates.kirocrew-lite.model``. Settings says of Background Model:
"Auto lets the provider pick, and does not follow your Default Model." Each caller here
is the real one, over the real ``SessionManager``, the real config file, the real
``kirocrew-lite`` spec (written by its installer) and the real provider factory. Only
``AcpProvider`` (no engine runs) and the reply stream are replaced; the model recorded
is the one the factory hands ``AcpProvider`` at construction ("" = the provider picks).
An app's ``run_oneshot`` takes the same path and is not covered here.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
from kiro_crew.session import SessionManager
from kiro_crew.start_priority import StartPriority
from kiro_crew.workflows import service as workflow_service

#: These tests start background helper turns, which are refused while the host's
#: memory posture is critical (see ``ample_host_free_memory``).
pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

DEFAULT_MODEL_PIN = "model-chat"
BACKGROUND_PIN = "model-background"
TEMPLATE_PIN = "model-template"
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
        return provider


async def _background_turn(sessions):
    from kiro_crew.session import CONSOLIDATE_KEY

    async with llm_helpers.background_turn(
        sessions, task="consolidation", agent="kirocrew-lite", session_key=CONSOLIDATE_KEY
    ):
        pass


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
        assert [b["agent"] for b in _Recorder.built] == ["kirocrew-lite"]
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

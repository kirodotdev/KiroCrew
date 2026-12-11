"""The composer's model chip against the model a chat's turns start on.

A slot with no model of its own shows what ``GET /api/agents/resolved-model?agent=<slot
agent>&kind=<slot agent_kind>`` answers (``composerChips.ts``). The turn resolves that
name in the namespace the slot was stamped in (``agent_kind``), so a template chat runs
its template even when a Bot (``agents.<name>``) has the same name, and the chip has to
ask in that namespace too.

The REAL ``_run_chat`` runs against a session boundary that resolves the model as
``SessionManager.get_or_create`` does (``_allocation_resolves``), and the REAL
resolved-model handler answers the chip's question.
"""

from __future__ import annotations

import asyncio
import json
import unittest.mock
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_runner_coverage_helpers import _drive, _slot
from test_chat_send_agent_model_default import (  # noqa: F401
    _load_config,
    _requested,
    _runner_config,
    _session_model,
    _turn_state,
)

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers import api_kirocrew_agent_resolved_model
from kiro_crew.member_memory_auth import bind_private_session_store
from kiro_crew.memory_stores import provision_member_memory

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

#: ``agent.model``, and the Bot's own ``agents.<name>.model``.
CONFIGURED = "claude-opus-5"
#: ``templates.<name>.model``: the template setting the template chat runs on.
TEMPLATE_PICK = "claude-sonnet-5"
#: The template file's own ``model``.
SPEC_PIN = "claude-opus-4.8"
#: A model picked in the chat's own picker (``slot.model``).
CHAT_PICK = "claude-haiku-5"

NAME = "worker"
SOLO = "solo"
SLOT_KEY = "chat-cov-1"


@pytest.fixture
def templates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Two installed templates, ``worker`` and ``solo``, neither pinning a model."""
    d = tmp_path / "agents"
    d.mkdir()
    for name in (NAME, SOLO):
        (d / f"{name}.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    monkeypatch.setattr("kiro_crew.config.loader.kiro_agents_dir", lambda: d)
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name in (NAME, SOLO) else "",
    )
    return d


def _config(
    tmp_path: Path, *, bot: bool = True, template_pick: str | None = TEMPLATE_PICK
) -> KiroCrewConfig:
    """``agent.model`` and the Bot ``worker`` (when *bot*) both on CONFIGURED.

    ``templates.worker`` and ``templates.solo`` carry *template_pick*.
    """
    data: dict = {
        "agent": {"model": CONFIGURED, "provider": "acp"},
        "agents": {"default": {"kiro_agent": "kirocrew", "memory_store": "default"}},
        "default_agent": "default",
    }
    if template_pick is not None:
        data["templates"] = {NAME: {"model": template_pick}, SOLO: {"model": template_pick}}
    if bot:
        data["agents"][NAME] = {"kiro_agent": NAME, "model": CONFIGURED}
    cfg = _load_config(tmp_path, data)
    if bot:
        provision_member_memory(cfg, NAME)
    return cfg


async def _chip(cfg: KiroCrewConfig, agent: str, kind: str = "") -> dict:
    """What the composer reads for a slot on *agent*, stamped *kind*, with no model of its own.

    ``kind=""`` sends no ``kind`` at all, as a reader that names a Bot on purpose does.
    """
    app = web.Application()
    app.router.add_get("/api/agents/resolved-model", api_kirocrew_agent_resolved_model)
    params = {"agent": agent, **({"kind": kind} if kind else {})}
    with unittest.mock.patch.object(KiroCrewConfig, "load", return_value=cfg):
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/agents/resolved-model", params=params)
            assert resp.status == 200, await resp.text()
            return await resp.json()


async def _turn(tmp_path: Path, cfg: KiroCrewConfig, agent: str, kind: str, model: str = ""):
    """Run one real turn on a slot named *agent*, stamped *kind*; answer the turn's state."""
    if kind == "member":
        # The Bot's private-store grant, as an owner-gated route writes it.
        await asyncio.to_thread(
            bind_private_session_store, f"dashboard:{SLOT_KEY}", cfg.agents[agent].memory_store
        )
    state, client = _turn_state(tmp_path)
    # Sync setters the turn calls without awaiting; as AsyncMock children they warn.
    client.set_mcp_report_changed_hook = unittest.mock.MagicMock()
    client.set_mcp_consent_hook = unittest.mock.MagicMock()
    slot = _slot(SLOT_KEY)
    slot.agent = agent
    slot.agent_kind = kind
    slot.model = model
    await _drive(state, slot)
    return state, slot


def _wire(cfg: KiroCrewConfig, agent: str, chosen: str | None) -> str:
    """The id the provider factory sends for that allocation (``acp_effective_model``)."""
    return cfg.acp_effective_model(agent, chosen)


class TestTemplateChatNamedLikeABot:
    """The reported case: a template chat whose name a Bot also uses."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("template_pick", "spec_pin", "runs_on"),
        [
            pytest.param(TEMPLATE_PICK, None, TEMPLATE_PICK, id="templates_setting"),
            pytest.param(None, SPEC_PIN, SPEC_PIN, id="template_file_model"),
        ],
    )
    async def test_the_chip_names_the_model_the_turn_starts_on(
        self, tmp_path, templates, _runner_config, template_pick, spec_pin, runs_on  # noqa: F811
    ):
        if spec_pin is not None:
            (templates / f"{NAME}.json").write_text(
                json.dumps({"name": NAME, "model": spec_pin}), encoding="utf-8"
            )
        cfg = _config(tmp_path, template_pick=template_pick)
        _runner_config(cfg)

        state, slot = await _turn(tmp_path, cfg, NAME, "template")
        chip = await _chip(cfg, slot.agent, slot.agent_kind)

        served = _session_model(state)
        assert _requested(state) is None
        assert served == runs_on
        assert _wire(cfg, NAME, served) == runs_on
        assert (
            chip["model"] == served
        ), f"the chip shows {chip['model']!r} while the chat's turns start on {served!r}"
        # The `· agent` marker: the template sets this model, and no crew pins it.
        assert chip["agent_model"] is True
        assert chip["pinned"] is False
        assert chip["kiro_agent"] == NAME


class TestReadersThatNameABot:
    """Readers that send no ``kind`` mean the Bot, and keep its answer."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["", "crew", "TEMPLATE"], ids=["no_kind", "unknown", "case"])
    async def test_no_kind_or_an_unknown_one_names_the_bot(self, tmp_path, templates, kind):
        cfg = _config(tmp_path)

        chip = await _chip(cfg, NAME, kind)

        assert chip["model"] == CONFIGURED
        assert chip["pinned"] is True
        assert chip["agent_model"] is True


class TestInputsThatAgree:
    """Nearby inputs that reach the same two paths and already agreed before the kind was sent."""

    @pytest.mark.asyncio
    async def test_a_bot_chat_shows_and_runs_the_bots_model(
        self, tmp_path, templates, _runner_config  # noqa: F811
    ):
        cfg = _config(tmp_path)
        _runner_config(cfg)

        state, slot = await _turn(tmp_path, cfg, NAME, "member")
        chip = await _chip(cfg, slot.agent, slot.agent_kind)

        assert _requested(state) == CONFIGURED
        assert _session_model(state) == CONFIGURED
        assert chip["model"] == CONFIGURED

    @pytest.mark.asyncio
    async def test_a_template_chat_no_bot_shares_shows_and_runs_the_templates_model(
        self, tmp_path, templates, _runner_config  # noqa: F811
    ):
        cfg = _config(tmp_path)
        _runner_config(cfg)

        state, slot = await _turn(tmp_path, cfg, SOLO, "template")
        chip = await _chip(cfg, slot.agent, slot.agent_kind)

        assert _requested(state) is None
        assert _session_model(state) == TEMPLATE_PICK
        assert chip["model"] == TEMPLATE_PICK

    @pytest.mark.asyncio
    async def test_a_template_chat_with_no_template_setting_runs_the_default(
        self, tmp_path, templates, _runner_config  # noqa: F811
    ):
        cfg = _config(tmp_path, bot=False, template_pick=None)
        _runner_config(cfg)

        state, slot = await _turn(tmp_path, cfg, SOLO, "template")
        chip = await _chip(cfg, slot.agent, slot.agent_kind)

        assert _session_model(state) == CONFIGURED
        assert chip["model"] == CONFIGURED

    @pytest.mark.asyncio
    async def test_a_chat_pick_is_what_the_turn_asks_for(
        self, tmp_path, templates, _runner_config  # noqa: F811
    ):
        """The composer shows ``slot.model`` itself and asks resolved-model nothing."""
        cfg = _config(tmp_path)
        _runner_config(cfg)

        state, _slot_ = await _turn(tmp_path, cfg, NAME, "template", model=CHAT_PICK)

        assert _requested(state) == CHAT_PICK
        assert _session_model(state) == CHAT_PICK

# SPDX-License-Identifier: Apache-2.0
"""``GET /api/agents`` says which model each crewmate itself runs on.

The roster's Model column read the crew record's own ``model`` alone, so a
crewmate whose template pins a model showed "Inherited" while it ran on that
pin. ``own_model`` carries the agent tier (``resolve_agent_tier_model``): the
crew's pin, else its template's; ``""`` only when the Default Model applies.
"""

from __future__ import annotations

import json
import unittest.mock
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.testing.synthetic_credentials import github_classic


def _make_app() -> web.Application:
    from kiro_crew.dashboard.handlers import api_kirocrew_agents

    app = web.Application()
    app.router.add_get("/api/agents", api_kirocrew_agents)
    return app


async def _rows(cfg_file: Path) -> dict[str, dict]:
    with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=cfg_file):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/agents")
            assert resp.status == 200
            return {a["name"]: a for a in (await resp.json())["agents"]}


@pytest.mark.asyncio
async def test_a_template_pin_is_the_crewmates_own_model(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "templates": {"reviewer": {"model": "claude-opus-5"}},
                "agents": {
                    # No pin of its own, on a template that pins one.
                    "rev": {"kiro_agent": "reviewer", "source": "kirocrew"},
                    # No pin anywhere: follows the Default Model. The built-in
                    # ``kirocrew`` template tracks the global without reading a
                    # template file, so the host's files cannot decide this row.
                    "plain": {"kiro_agent": "kirocrew", "source": "kirocrew"},
                },
                "default_agent": "plain",
            }
        ),
        encoding="utf-8",
    )
    rows = await _rows(cfg_file)

    assert rows["rev"]["model"] == ""
    assert rows["rev"]["own_model"] == "claude-opus-5"
    assert rows["plain"]["own_model"] == ""


@pytest.mark.asyncio
async def test_an_unresolvable_model_is_unknown_not_inherited(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "templates": {"reviewer": {"model": "claude-opus-5"}},
                "agents": {"rev": {"kiro_agent": "reviewer", "source": "kirocrew"}},
                "default_agent": "rev",
            }
        ),
        encoding="utf-8",
    )
    with unittest.mock.patch(
        "kiro_crew.dashboard.handlers.agents.resolve_agent_tier_model",
        side_effect=OSError("unreadable template"),
    ):
        rows = await _rows(cfg_file)

    assert rows["rev"]["own_model"] is None


@pytest.mark.asyncio
async def test_the_model_is_resolved_on_the_crewmates_own_harness(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "agents": {"rev": {"kiro_agent": "reviewer", "source": "kirocrew"}},
                "default_agent": "rev",
            }
        ),
        encoding="utf-8",
    )
    seen: list[object] = []

    def _tier(cfg: object, name: str, *, backend: object = None) -> str:
        seen.append(backend)
        return "routed-model" if backend == "routed-harness" else ""

    with (
        unittest.mock.patch(
            "kiro_crew.crewmate_harness.pinned_backend", return_value="routed-harness"
        ),
        unittest.mock.patch(
            "kiro_crew.dashboard.handlers.agents.resolve_agent_tier_model", side_effect=_tier
        ),
    ):
        rows = await _rows(cfg_file)

    assert seen == ["routed-harness"]
    assert rows["rev"]["own_model"] == "routed-model"


@pytest.mark.asyncio
async def test_own_model_is_masked_like_every_record_value(tmp_path: Path) -> None:
    probe = github_classic(seed=28)
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "templates": {"reviewer": {"model": probe}},
                "agents": {"rev": {"kiro_agent": "reviewer", "source": "kirocrew"}},
                "default_agent": "rev",
            }
        ),
        encoding="utf-8",
    )
    rows = await _rows(cfg_file)

    assert probe not in json.dumps(rows["rev"])

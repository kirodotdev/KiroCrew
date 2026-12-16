"""The Agents page detail of a contested name shows the file ``agent.spec_pins`` runs.

Two packages install differing specs under one declared name and the owner pins
one (``kirocrew agent pin`` or the chat's chooser card). Every session of the name
then runs the pinned file (``declared_spec_claim``). ``GET /api/agents/detail/{name}``
is what the Agents page and the skills editor show for that name: its prompt, model,
tools and the "no tools" flag must be the pinned file's, not whichever claimant the
directory lists first.

Both pins are run, so whichever file the platform lists first, one of the two
cases reads the claimant listed second: the order cannot hide the bug. With no pin
to choose (none, a broken one, a lone claimant) the detail is what it was, and the
PATCH refusal for two candidates is unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web

from kiro_crew import agent_spec_pins
from kiro_crew.agent_discovery import declared_spec_claim
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard.handlers import agents

_SPECS = {
    "PkgA-helper.json": {"name": "helper", "prompt": "A", "model": "model-a", "tools": ["read"]},
    "PkgB-helper.json": {"name": "helper", "prompt": "B", "model": "model-b", "tools": []},
}


def _request(name: str, method: str = "GET", body: object = None) -> MagicMock:
    request = MagicMock(spec=web.Request)
    request.method = method
    request.match_info = {"name": name}
    request.headers = {}
    request.app = {"state": MagicMock()}
    request.json = AsyncMock(return_value=body)
    return request


def _shown(body: dict) -> tuple:
    return (body["prompt"], body["model"], body["tools"], body["session_lists_tools"])


@pytest.fixture(name="agent_dir")
def _agent_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    agent_dir = tmp_path / "agents"
    agent_dir.mkdir()
    mates_dir = tmp_path / "mates" / "agents"
    mates_dir.mkdir(parents=True)
    monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", agent_dir)
    monkeypatch.setattr("kiro_crew.config.paths.mate_agents_dir", lambda: mates_dir)
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: KiroCrewConfig())
    monkeypatch.setattr(agents, "agent_skill_views", lambda *args: ([], []))
    # The PATCH owner gate has its own tests; the refusal behind it is read here.
    monkeypatch.setattr(agents, "_require_owner", AsyncMock(return_value=None))
    return agent_dir


def _write(agent_dir: Path, *file_names: str) -> None:
    for file_name in file_names:
        (agent_dir / file_name).write_text(json.dumps(_SPECS[file_name]), encoding="utf-8")


def _pin(monkeypatch: pytest.MonkeyPatch, pins: dict[str, str]) -> None:
    monkeypatch.setattr(agent_spec_pins, "spec_pins", lambda: pins)


async def _detail(name: str = "helper") -> tuple:
    response = await agents.api_agent_detail(_request(name))
    assert response.status == 200
    return _shown(json.loads(response.text))


def _first_listed() -> str:
    return agents._agent_detail_candidates("helper")[0][0].name


@pytest.mark.asyncio
@pytest.mark.parametrize("pinned", sorted(_SPECS))
async def test_the_detail_shows_the_pinned_claimant(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, pinned: str
) -> None:
    _write(agent_dir, *_SPECS)
    _pin(monkeypatch, {"helper": pinned})

    # The file every session of ``helper`` runs.
    claim = declared_spec_claim(agent_dir, "helper", operation="test", source="unknown")
    assert claim is not None and claim.path.name == pinned and claim.pinned

    spec = claim.spec
    runs = (spec["prompt"], spec["model"], spec["tools"], bool(spec["tools"]))
    shown = await _detail()
    assert shown == runs, f"the detail shows {shown}, the session runs {pinned} {runs}"


@pytest.mark.parametrize("pinned", sorted(_SPECS))
def test_a_pin_leaves_exactly_the_pinned_candidate(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, pinned: str
) -> None:
    _write(agent_dir, *_SPECS)
    _pin(monkeypatch, {"helper": pinned})
    candidates = agents._agent_detail_candidates("helper")

    chosen = agents._pinned_claimant_only("helper", candidates)

    assert [f.name for f, _spec in chosen] == [pinned]


@pytest.mark.asyncio
@pytest.mark.parametrize("pinned", sorted(_SPECS))
async def test_a_pinned_claimant_that_fails_to_render_shows_no_other_file(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, pinned: str
) -> None:
    _write(agent_dir, *_SPECS)
    _pin(monkeypatch, {"helper": pinned})

    def _views(_data: dict, path: Path, *_rest: object) -> tuple[list, list]:
        if path.name == pinned:
            raise OSError("the skill catalog read failed")
        return [], []

    monkeypatch.setattr(agents, "agent_skill_views", _views)

    response = await agents.api_agent_detail(_request("helper"))

    assert response.status == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("pins", [{}, {"helper": "gone-helper.json"}], ids=["no-pin", "broken-pin"])
async def test_with_no_pin_to_choose_the_detail_shows_the_first_listed(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch, pins: dict[str, str]
) -> None:
    _write(agent_dir, *_SPECS)
    _pin(monkeypatch, pins)
    first = _SPECS[_first_listed()]

    shown = await _detail()

    assert shown == (first["prompt"], first["model"], first["tools"], bool(first["tools"]))


@pytest.mark.asyncio
async def test_a_lone_claimant_with_a_pin_shows_that_file(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(agent_dir, "PkgB-helper.json")
    _pin(monkeypatch, {"helper": "PkgB-helper.json"})

    assert await _detail() == ("B", "model-b", [], False)


@pytest.mark.asyncio
async def test_a_patch_of_a_pinned_contested_name_is_still_refused(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(agent_dir, *_SPECS)
    _pin(monkeypatch, {"helper": "PkgB-helper.json"})
    before = {f: (agent_dir / f).read_bytes() for f in _SPECS}

    response = await agents.api_agent_detail(_request("helper", "PATCH", {"prompt": "new"}))

    assert response.status == 409
    assert json.loads(response.text)["code"] == "ambiguous_template_name"
    assert {f: (agent_dir / f).read_bytes() for f in _SPECS} == before


def test_the_shared_candidate_walk_keeps_its_scan_order_under_a_pin(
    agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(agent_dir, *_SPECS)
    _pin(monkeypatch, {})
    unpinned = [f.name for f, _spec in agents._agent_detail_candidates("helper")]

    for pinned in _SPECS:
        _pin(monkeypatch, {"helper": pinned})
        assert [f.name for f, _spec in agents._agent_detail_candidates("helper")] == unpinned

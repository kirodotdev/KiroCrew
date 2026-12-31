"""The Agent templates tab treats a side turn's derived spec as a runtime file.

Every Side Chat or thread side turn with tools publishes
``<agent>--readonly.json`` into the agents directory
(``dashboard.side_readonly_spec.publish_readonly_spec``) and rewrites it from
the base spec on the next turn. The tab labels it read-only (``runtime``), and
the definition PATCH and the delete refuse it with the same answer they give the
runtime's other files, so no definition edit or delete is reported as saved and
then undone.
A user's own ``<name>--readonly.json`` without the owner marker stays theirs.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers.agent_templates import (
    api_agent_template_create,
    api_agent_template_delete,
    api_agent_templates,
)
from kiro_crew.dashboard.handlers.agents import api_agent_detail
from kiro_crew.dashboard.side_readonly_spec import publish_readonly_spec


@pytest.fixture(autouse=True)
def _owner_caller(_floor_monkeypatch):
    """Past the owner boundary; owner-auth has its own enumerated coverage."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )


@pytest.fixture
def agents_dir(tmp_path):
    d = tmp_path / "agents"
    d.mkdir()
    with patch("kiro_crew.agent.KIRO_AGENTS_DIR", d):
        yield d


def _request(method: str, name: str | None = None, body=None):
    request = MagicMock(spec=web.Request)
    request.method = method
    request.match_info = {"name": name} if name else {}
    request.headers = {}
    state = MagicMock()
    state.read_folders = AsyncMock(side_effect=lambda read: read([]))

    async def _hold(section):
        return await section([])

    state.hold_folders = AsyncMock(side_effect=_hold)
    request.app = {"state": state}

    async def _json():
        return body

    request.json = _json
    return request


def _write(agents_dir, filename: str, **spec) -> None:
    data = {"name": filename.rsplit(".", 1)[0], "tools": ["fs_read"], **spec}
    (agents_dir / filename).write_text(json.dumps(data), encoding="utf-8")


def _publish_side_spec(agents_dir) -> str:
    """The base ``reviewer`` and the spec a side turn on it publishes."""
    _write(agents_dir, "reviewer.json", prompt="review")
    KiroCrewConfig().save()
    published = publish_readonly_spec("reviewer")
    assert published.name == "reviewer--readonly"
    return published.name


def _tombstones(agents_dir) -> list[str]:
    return sorted(p.name for p in agents_dir.glob("*.bak.*"))


async def _rows() -> dict[str, dict]:
    resp = await api_agent_templates(_request("GET"))
    return {r["name"]: r for r in json.loads(resp.text)["templates"]}


@pytest.mark.asyncio
async def test_roster_labels_the_side_turn_spec_runtime(agents_dir):
    name = _publish_side_spec(agents_dir)
    rows = await _rows()
    assert rows["reviewer"]["read_only"] is None
    assert rows[name]["read_only"] == "runtime"


@pytest.mark.asyncio
async def test_patch_and_delete_refuse_the_side_turn_spec_like_a_runtime_file(agents_dir):
    name = _publish_side_spec(agents_dir)
    path = agents_dir / f"{name}.json"
    published = path.read_bytes()
    _write(agents_dir, "kirocrew-worker.json")

    patched = await api_agent_detail(_request("PATCH", name, {"prompt": "my edit"}))
    assert patched.status == 409, patched.text
    owned_patch = await api_agent_detail(
        _request("PATCH", "kirocrew-worker", {"prompt": "my edit"})
    )
    assert owned_patch.status == 409, owned_patch.text
    assert json.loads(patched.text) == {
        "error": f"Template '{name}' is read-only (runtime)",
        "code": "template_read_only",
        "reason": "runtime",
    }
    assert json.loads(owned_patch.text) == {
        **json.loads(patched.text),
        "error": "Template 'kirocrew-worker' is read-only (runtime)",
    }

    deleted = await api_agent_template_delete(_request("DELETE", name))
    assert deleted.status == 409, deleted.text
    owned_delete = await api_agent_template_delete(_request("DELETE", "kirocrew-worker"))
    assert json.loads(deleted.text) == {
        "error": f"Template '{name}' is read-only (runtime)",
        "code": "template_read_only",
        "reason": "runtime",
    }
    assert json.loads(owned_delete.text) == {
        **json.loads(deleted.text),
        "error": "Template 'kirocrew-worker' is read-only (runtime)",
    }

    assert path.read_bytes() == published
    assert _tombstones(agents_dir) == []


@pytest.mark.asyncio
async def test_a_users_own_readonly_named_spec_stays_editable(agents_dir):
    _write(agents_dir, "notes--readonly.json", prompt="mine", description="my notes")
    rows = await _rows()
    assert rows["notes--readonly"]["read_only"] is None
    patched = await api_agent_detail(_request("PATCH", "notes--readonly", {"prompt": "edited"}))
    assert patched.status == 200, patched.text
    spec = json.loads((agents_dir / "notes--readonly.json").read_text(encoding="utf-8"))
    assert spec["prompt"] == "edited"


@pytest.mark.asyncio
async def test_side_turn_still_publishes_and_republishes_its_spec(agents_dir):
    name = _publish_side_spec(agents_dir)
    path = agents_dir / f"{name}.json"
    first = path.read_bytes()
    spec = json.loads(first)
    assert spec["name"] == name

    await _rows()
    again = publish_readonly_spec("reviewer")
    assert again.name == name
    assert path.read_bytes() == first
    assert _tombstones(agents_dir) == []


@pytest.mark.asyncio
async def test_a_copy_of_the_side_turn_spec_is_the_users_own_template(agents_dir):
    """Duplicate to edit is the remedy the read-only row offers: the copy drops
    the owner marker, so it is not read-only, hidden or refused like its source."""
    name = _publish_side_spec(agents_dir)
    created = await api_agent_template_create(
        _request("POST", body={"name": "my-reviewer", "from": name})
    )
    assert created.status == 201, created.text
    copy = json.loads((agents_dir / "my-reviewer.json").read_text(encoding="utf-8"))
    assert copy["description"] == ""
    rows = await _rows()
    assert rows["my-reviewer"]["read_only"] is None
    assert rows["my-reviewer"]["default_eligible"] is True
    patched = await api_agent_detail(_request("PATCH", "my-reviewer", {"prompt": "mine"}))
    assert patched.status == 200, patched.text

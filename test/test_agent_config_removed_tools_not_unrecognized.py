"""An Agent Config save that drops a shipped tool must not make every config load warn.

``PUT /api/agent/config`` records the shipped tools the person removed as a
top-level ``removedTools`` map in ``config.json``
(``dashboard/agent_admin/agent_config.py``, ``_record_removed_tools``). That key is
no ``SCHEMA_REGISTRY`` section, so unless the validator knows Kiro Crew wrote it,
every later load of ``config.json`` logs ``Config: unrecognized top-level keys:
removedTools`` -- the false positive ``_CORE_OWNED_TOP_KEYS`` exists to prevent for
the other sections the product writes itself (see
``test_config_core_owned_sections.py``). The CLI prints it on every command.

Counts the warnings over real loads after a real PUT; it waits on nothing.
"""

from __future__ import annotations

import json
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web

from kiro_crew.config import loader as L
from kiro_crew.dashboard.handlers import api_agent_config

_UNRECOGNIZED = "unrecognized top-level keys"


async def _put(config: dict, installed) -> web.Response:
    request = MagicMock(spec=web.Request)
    request.method = "PUT"
    request.app = {"state": MagicMock()}

    async def body():
        return {"config": config}

    request.json = body
    with (
        patch("kiro_crew.dashboard.handlers._installed_agent_config", return_value=installed),
        patch("kiro_crew.dashboard.handlers._reset_all_sessions", new_callable=AsyncMock),
        patch(
            "kiro_crew.dashboard.handlers.agents.get_shipped_tools",
            return_value={"tools": ["fs_read", "web_search"], "allowedTools": ["fs_read"]},
        ),
    ):
        return await api_agent_config(request)


@pytest.mark.asyncio
async def test_a_removed_shipped_tool_does_not_make_config_loads_warn(
    tmp_path, monkeypatch, caplog
):
    # Past the owner boundary, as the sibling PUT tests run.
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )
    L.KiroCrewConfig().save()
    installed = tmp_path / "kirocrew.json"
    installed.write_text(json.dumps({"name": "kirocrew"}), encoding="utf-8")

    # The person drops the shipped ``web_search`` tool in the Agent Config tab.
    response = await _put(
        {"name": "kirocrew", "tools": ["fs_read"], "allowedTools": ["fs_read"]}, installed
    )
    assert response.status == 200
    on_disk = json.loads(L.config_path().read_text(encoding="utf-8"))
    # The record the PUT exists to keep is kept.
    assert on_disk["removedTools"] == {"tools": ["web_search"]}

    caplog.clear()
    loads = 3
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        for _ in range(loads):
            L._invalidate_config_cache()
            L.KiroCrewConfig.load()
    warnings = [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.config.loader"
        and _UNRECOGNIZED in r.getMessage()
        and "removedTools" in r.getMessage()
    ]
    assert len(warnings) == 0, (
        f"{len(warnings)} 'unrecognized top-level keys: removedTools' warnings over "
        f"{loads} config loads, for a key Kiro Crew's own Agent Config save wrote"
    )


@pytest.mark.parametrize(
    "data, named",
    [
        # A truly unknown key beside the record is still reported, and only it.
        ({"removedTools": {"tools": ["web_search"]}, "removedTool": {}}, "removedTool"),
        # A hand-written value of a shape the Agent Config save never writes still warns.
        ({"removedTools": "web_search"}, "removedTools"),
        ({"removedTools": ["web_search"]}, "removedTools"),
    ],
)
def test_an_unknown_key_or_a_record_of_another_shape_still_warns(data, named, caplog):
    from kiro_crew.config import validation

    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        validation.validate_config_data(data)
    warnings = [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.config.loader" and _UNRECOGNIZED in r.getMessage()
    ]
    assert warnings == [f"Config: {_UNRECOGNIZED}: {named}"]


def test_the_record_set_is_removed_tools_and_overlaps_no_other_set():
    """``removedTools`` is the one record; a key in two sets would be classified twice."""
    from kiro_crew.config import validation
    from kiro_crew.config.loader import CONFIG_RESERVED_TOP_KEYS
    from kiro_crew.config.schema import SCHEMA_REGISTRY

    records = validation._CORE_WRITTEN_TOP_RECORD_KEYS
    # Written by ``_record_removed_tools`` in the Agent Config PUT (the test above).
    assert records == frozenset({"removedTools"})
    sections = {e.path for e in SCHEMA_REGISTRY if "." not in e.path and e.path != "*"}
    for other in (
        sections,
        CONFIG_RESERVED_TOP_KEYS,
        validation._APP_OWNED_TOP_KEYS,
        validation._CORE_OWNED_TOP_KEYS,
        validation._CORE_OWNED_TOP_LIST_KEYS,
    ):
        assert not (records & set(other))

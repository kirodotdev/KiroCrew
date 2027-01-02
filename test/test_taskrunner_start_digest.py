"""The task start's admission body, and so its replay digest, is main's with the fabric off.

The body tuple joins the replay digest (``admit_background_run``), so a request
replayed across an upgrade must hash as main hashed it. ``MAINS_DIGEST`` is what
main at MAIN_BASE computes for ``_REQUEST``, taken by running this file's capture
on a ``git archive`` of main.
"""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp import web
from handlers_taskrunner_coverage_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _request,
    _runner,
    _state,
    _stub_sel,
)

from kiro_crew.dashboard.handlers.taskrunner import api_taskrunner_start
from kiro_crew.shared_crew.admission_http import request_digest

# These tests start runs; a new install starts with Task Runner off.
pytestmark = pytest.mark.usefixtures("task_runner_on")

_REQUEST = {
    "spec": "__inline__:# t",
    "agent": "a",
    "name": "n",
    "source": "dashboard",
    "auto_approve": True,
    "mcp_servers": ["slack"],
}
MAINS_DIGEST = "83aa74770c8202d478ca1e092bb089b2b542c4164443ba82f7b200fc90f58492"


class _Refused:
    rejected = True

    def refusal_response(self) -> web.Response:
        return web.json_response({"error": "x", "code": "x"}, status=429)


async def _capture(tmp_path, monkeypatch, request_body: Any = None) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    async def _admit(request, **kwargs):
        seen.update(kwargs)
        return _Refused()

    monkeypatch.setattr(
        "kiro_crew.shared_crew.admission_entry.admit_background_run", _admit, raising=True
    )
    await api_taskrunner_start(
        _request(
            _state(_runner(tmp_path)), json_body=dict(request_body or _REQUEST), session="chat-1"
        )
    )
    return seen


@pytest.mark.asyncio
async def test_the_off_task_start_digest_is_mains(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    seen = await _capture(tmp_path, monkeypatch)
    digest = request_digest(seen["operation"].value, seen["session_key"], seen["body"])
    assert digest == MAINS_DIGEST


@pytest.mark.asyncio
async def test_the_on_task_start_body_carries_the_named_servers(
    tmp_path, monkeypatch, runtime_fabric_on
):
    seen = await _capture(tmp_path, monkeypatch)
    assert len(seen["body"]) == 9 and seen["body"][-1] == ["slack"]


@pytest.mark.asyncio
async def test_a_start_naming_no_servers_is_one_request_on_both_sides_of_the_switch(
    tmp_path, monkeypatch, runtime_fabric_on
):
    """A client retrying across a restart that turned the switch on gets its first run."""
    plain = {k: v for k, v in _REQUEST.items() if k != "mcp_servers"}
    seen = await _capture(tmp_path, monkeypatch, plain)
    assert (
        request_digest(seen["operation"].value, seen["session_key"], seen["body"]) == MAINS_DIGEST
    )
    none_named = await _capture(tmp_path, monkeypatch, {**plain, "mcp_servers": []})
    assert none_named["body"][-1] == [] and len(none_named["body"]) == 9

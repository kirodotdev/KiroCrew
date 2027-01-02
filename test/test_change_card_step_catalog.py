"""A Bot tools card step walks the skill catalog once, and every step walks again.

A ``crewmate.capabilities`` step reads the Bot's tools more than once: the preview
step for the card's check and in the route, the save step in the route and, on
Apply, for the card's read after the write. A step's reads share one walk of the
skill catalog (``agent_capabilities.one_catalog_walk``), while each read still runs.
The next step, each Undo step and every other request walk again, so nothing one
step saw reaches another.
"""

from __future__ import annotations

import asyncio
import contextvars
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from change_cards_helpers import OWNER, SK, SLOT, FakeState, _card_headers, _fake_auth

from kiro_crew import change_card_catalog as catalog
from kiro_crew.agent_capabilities import CapabilityError
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.change_cards_readers import _capability_state
from kiro_crew.dashboard.handlers import agent_capabilities as handler
from kiro_crew.dashboard.handlers import change_cards as routes

PROJECT = "/projects/scout"


class _MovedSnapshot:
    """A walk whose skill roots moved right after it, so no later read may reuse it:
    these tests pin what a step shares, apart from the Abilities catalog cache."""

    complete = True

    def __init__(self, entries: dict[str, Path]) -> None:
        self.entries = entries
        self.dir_mtimes: dict[Path, int | None] = {}

    def changed(self) -> bool:
        return True


@pytest.fixture
def walks(monkeypatch) -> list[str]:
    """The project of each skill-catalog walk; walk ``n`` finds the one skill ``skill-<n>``."""
    seen: list[str] = []

    def walk(view, session_key, _roots=None):
        seen.append(view._slots[session_key].project)
        return _MovedSnapshot({f"skill-{len(seen)}": Path(f"/skills/{len(seen)}/SKILL.md")})

    monkeypatch.setattr(handler, "walk_skill_catalog", walk)
    monkeypatch.setattr(handler, "skill_uri_for_key", lambda key, view, found: f"skill://{key}")
    return seen


def test_a_step_walks_each_project_once(walks):
    with handler.one_catalog_walk():
        first = handler._catalog(PROJECT)
        first["forged"] = "skill://elsewhere"  # a caller's copy, never the step's own
        assert handler._catalog(PROJECT) == {"skill-1": "skill://skill-1"}
        assert handler._catalog("/projects/other") == {"skill-2": "skill://skill-2"}
    assert walks == [PROJECT, "/projects/other"]


def test_every_new_step_and_every_read_outside_a_step_walks_again(walks):
    with handler.one_catalog_walk():
        handler._catalog(PROJECT)
    with handler.one_catalog_walk():
        assert handler._catalog(PROJECT) == {"skill-2": "skill://skill-2"}
    handler._catalog(PROJECT)
    handler._catalog(PROJECT)
    assert walks == [PROJECT] * 4


def test_a_task_started_in_a_step_walks_again_once_the_step_ended(walks):
    with handler.one_catalog_walk():
        handler._catalog(PROJECT)
        later = contextvars.copy_context()  # what a task created in the step runs in
        assert later.run(handler._catalog, PROJECT) == {"skill-1": "skill://skill-1"}
    assert later.run(handler._catalog, PROJECT) == {"skill-2": "skill://skill-2"}
    assert later.run(handler._catalog, PROJECT) == {"skill-3": "skill://skill-3"}


class _Tools:
    """A Bot's tools behind the real readers and route. Each read walks through
    ``handler._catalog`` as ``CapabilityService`` does, and the PUT reads twice
    (its plan, then the view after the write), as the fork path does."""

    def __init__(self) -> None:
        self.revision = 0
        self.on = False
        #: ``(request, catalog keys)`` for every read, in order.
        self.reads: list[tuple[str, list[str]]] = []
        self.request = ""

    def _view(self) -> dict[str, Any]:
        self.reads.append((self.request, sorted(handler._catalog(PROJECT))))
        row = {"section": "tools", "id": "fs_read", "state": "local", "value": self.on}
        return {
            "mode": "mate",
            "revision": f"r{self.revision}",
            "rows": [{**row, "present": self.on}],
        }

    def get(self, member: str) -> dict[str, Any]:
        return self._view()

    def preview(self, member: str, body: dict[str, Any]) -> dict[str, Any]:
        view = self._view()
        if body.get("revision") != view["revision"]:
            raise CapabilityError("stale_revision")
        return {**view, "preview_token": f"tok{self.revision}", "impact": []}

    def put(self, member: str, body: dict[str, Any]) -> dict[str, Any]:
        self._view()
        if body.get("preview_token") != f"tok{self.revision}":
            raise CapabilityError("stale_preview")
        self.on = body["operations"][0]["action"] == "set"
        self.revision += 1
        return self._view()


@pytest.fixture
def tools_app(tmp_path, monkeypatch, walks):
    tools = _Tools()

    async def owner(_request, _operation):
        return None

    async def announced(_state):
        return None

    class _Null:
        def log_api_access(self, **_kw):
            return None

    class _Mem:
        def append_history(self, entry: str) -> None:
            return None

    from kiro_crew import context
    from kiro_crew import sel as sel_module
    from kiro_crew.dashboard import agent_folders, crewmate_worker_reload
    from kiro_crew.mcp_gateway import overlay_refresh

    monkeypatch.setattr(handler, "require_owner_dashboard_request", owner)
    monkeypatch.setattr(agent_folders, "announce_written", announced)
    monkeypatch.setattr(crewmate_worker_reload, "schedule_reload_workers", lambda *_a: None)
    # No broker: the save runs under the config lock alone, as with none running.
    monkeypatch.setattr(overlay_refresh, "_refresher", None)
    monkeypatch.setattr(sel_module, "sel", lambda: _Null())
    monkeypatch.setattr(routes, "sel", lambda: _Null())
    monkeypatch.setattr(
        context.ContextBuilder, "get_memory_for", staticmethod(lambda *a, **k: _Mem())
    )
    store = CardStore(tmp_path / "cards.json")
    app = web.Application(middlewares=[_fake_auth, routes.change_card_middleware])
    app["state"] = FakeState(store)
    app[handler._SERVICE] = tools
    routes.register_change_card_routes(app)
    app.router.add_post("/api/agents/{name}/capabilities/preview", handler.api_member_capabilities)
    app.router.add_put("/api/agents/{name}/capabilities", handler.api_member_capabilities)
    return app, store, tools


def _propose(app: web.Application, store: CardStore) -> dict[str, Any]:
    params = catalog.validate_params(
        "crewmate.capabilities",
        {
            "member": "scout",
            "draft": {
                "operations": [
                    {"section": "tools", "id": "fs_read", "action": "set", "value": True}
                ]
            },
        },
    )
    before = _capability_state(app, params)
    impact = [{"section": "tools", "id": "fs_read", "change": "added", "approval_expanded": False}]
    preview = catalog.build_preview("crewmate.capabilities", params, before, {"impact": impact})
    return store.propose(
        slot_key=SLOT,
        session_key=SK,
        kind="crewmate.capabilities",
        params=params,
        reason="you asked to give scout the file reader",
        preview=preview,
        before=before,
        context={"impact": impact},
    )


async def _run_plan(c, tools: _Tools, card: dict[str, Any], op: str) -> list[int]:
    """Send each step of *card*'s *op* plan the way the dashboard does; their statuses."""
    statuses: list[int] = []
    answers: list[dict[str, Any]] = []
    for index, step in enumerate(card["plan"][op]):
        body = dict(step["body"])
        for fill in step.get("fill") or []:
            body[fill["field"]] = answers[fill["step"]][fill["key"]]
        tools.request = f"{op} {index}"
        r = await c.request(
            step["method"], step["path"], json=body, headers=_card_headers(card, op=op, step=index)
        )
        statuses.append(r.status)
        answers.append(await r.json())
    tools.request = ""
    return statuses


def test_each_card_step_walks_once_and_each_undo_step_walks_again(tools_app, walks):
    app, store, tools = tools_app
    card = _propose(app, store)
    tools.reads.clear()
    walks.clear()

    async def go(c):
        applied = await _run_plan(c, tools, card, catalog.OP_APPLY)
        pending = await (await c.get(f"/api/cards/pending?slot={SLOT}", headers=OWNER)).json()
        rec = pending["cards"][0]
        undone = await _run_plan(c, tools, rec, catalog.OP_UNDO)
        pending = await (await c.get(f"/api/cards/pending?slot={SLOT}", headers=OWNER)).json()
        return applied, rec, undone, pending["cards"][0]

    async def main():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            out = await go(client)
            if routes._BACKGROUND:
                await asyncio.gather(*list(routes._BACKGROUND))
            return out
        finally:
            await client.close()

    applied, rec, undone, last = asyncio.run(main())
    assert applied == [200, 200] and rec["status"] == "applied"
    assert undone == [200, 200] and last["status"] == "undone"
    # Every read still runs (the card's check, the route, the card's read after the
    # PUT), and each step's reads see that step's own walk, never an earlier one.
    assert tools.reads == [
        ("apply 0", ["skill-1"]),
        ("apply 0", ["skill-1"]),
        ("apply 1", ["skill-2"]),
        ("apply 1", ["skill-2"]),
        ("apply 1", ["skill-2"]),
        ("undo 0", ["skill-3"]),
        ("undo 0", ["skill-3"]),
        ("undo 1", ["skill-4"]),
        ("undo 1", ["skill-4"]),
    ]
    assert walks == [PROJECT] * 4

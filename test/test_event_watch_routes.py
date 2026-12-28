"""``/api/watches``: the owner's alone, and what each route answers."""

from __future__ import annotations

from pathlib import Path

import pytest
from teammate_caller import enable_teammates, publish_relay_teammate, publish_teammate
from webhooks_api_helpers import _payload, _req, wired_fixture  # noqa: F401

from kiro_crew import webhooks
from kiro_crew.dashboard import webhook_delivery
from kiro_crew.dashboard.handlers import event_watches as W
from kiro_crew.dashboard.webhook_delivery import NamedTarget
from kiro_crew.event_watch import mcp_source, service
from kiro_crew.event_watch.engine import WatchState
from kiro_crew.event_watch.store import WatchStore

ROUTES = [
    ("GET", W.api_watches),
    ("POST", W.api_watch_create),
    ("POST", W.api_watch_test),
    ("GET", W.api_watch_tools),
    ("PATCH", W.api_watch_update),
    ("DELETE", W.api_watch_delete),
]


@pytest.fixture
def home(wired, monkeypatch) -> Path:  # noqa: F811
    async def named(state, target):
        gone = target["id"] == "gone"
        return NamedTarget(refused="chat_unavailable") if gone else NamedTarget(label="My chat")

    monkeypatch.setattr(webhook_delivery, "describe_target", named)
    monkeypatch.setattr(mcp_source, "connected_servers", lambda: ["jira"])
    monkeypatch.setattr(W, "with_live_labels", lambda state, rows: rows)
    monkeypatch.setattr(service.WatchService, "changed", lambda self, watch_id="": None)
    return wired


def _body(home: Path, **more) -> dict:
    return {
        "source": "file",
        "params": {"path": str(home / "notes.txt")},
        "target": {"kind": "chat", "id": "chat-1"},
        **more,
    }


async def _create(home: Path, **more) -> dict:
    resp = await W.api_watch_create(_req("POST", "/api/watches", _body(home, **more)))
    assert resp.status == 201, await _payload(resp)
    return (await _payload(resp))["watch"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "handler"), ROUTES, ids=lambda v: getattr(v, "__name__", v))
@pytest.mark.parametrize(
    "caller", [{"user": "someone", "owner_id": "the-owner"}, {"app_token": "an-app"}]
)
async def test_only_the_owner_reaches_a_watch_route(home: Path, method, handler, caller) -> None:
    row = await _create(home)
    body = None if method in {"GET", "DELETE"} else {**_body(home), "id": row["id"]}
    request = _req(method, "/api/watches", body, match_info={"watch_id": row["id"]}, **caller)
    resp = await handler(request)
    assert resp.status == 403
    assert (await _payload(resp))["code"] == "owner_only"
    assert WatchStore(home).watches() == [row]


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "handler"), ROUTES, ids=lambda v: getattr(v, "__name__", v))
@pytest.mark.parametrize("publish", [publish_teammate, publish_relay_teammate])
async def test_a_teammate_reaches_every_watch_route(
    home: Path, monkeypatch, method, handler, publish
) -> None:
    """A Shared Crew teammate has the owner's rights here; no row holds watches back."""
    enable_teammates(monkeypatch)
    monkeypatch.setattr(mcp_source, "read_only_tools", lambda name: ([], True))
    row = await _create(home)
    body = {"PATCH": {"label": "Theirs"}, "POST": _body(home)}.get(method)
    path = "/api/watches/tools?server=jira"
    request = _req(
        method, path, body, match_info={"watch_id": row["id"]}, user="x", owner_id="the-owner"
    )
    publish(request)
    resp = await handler(request)
    assert resp.status in (200, 201), await _payload(resp)


@pytest.mark.asyncio
async def test_a_watch_is_created_with_its_defaults(home: Path) -> None:
    row = await _create(home)
    assert row["label"].startswith("File: ")
    assert row["interval_seconds"] == 300
    assert row["target"] == {"kind": "chat", "id": "chat-1", "label": "My chat"}
    listed = await _payload(await W.api_watches(_req("GET", "/api/watches")))
    assert [w["id"] for w in listed["watches"]] == [row["id"]]
    assert listed["watches"][0]["state"]["baseline"] is False
    assert {s["kind"] for s in listed["sources"]} >= {
        "github",
        "gitlab",
        "mcp_tool",
        "command",
        "file",
    }
    assert listed["servers"] == ["jira"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"source": "nope"}, "invalid_watch"),
        ({"source": ["file"]}, "invalid_watch"),
        ({"params": {"path": "relative"}}, "invalid_watch"),
        ({"params": {"path": 5}}, "invalid_watch"),
        ({"params": {}}, "invalid_watch"),
        ({"interval_seconds": 1}, "invalid_watch"),
        ({"interval_seconds": True}, "invalid_watch"),
        ({"target": {"kind": "chat"}}, "invalid_watch"),
        ({"target": {"kind": "chat", "id": "gone"}}, "chat_unavailable"),
        ({"instruction": 5}, "invalid_watch"),
    ],
)
async def test_a_watch_that_cannot_work_is_not_saved(home: Path, change: dict, code: str) -> None:
    resp = await W.api_watch_create(_req("POST", "/api/watches", _body(home, **change)))
    assert resp.status == 400
    assert (await _payload(resp))["code"] == code
    assert WatchStore(home).watches() == []


@pytest.mark.asyncio
async def test_a_test_shows_what_is_there_and_saves_nothing(home: Path) -> None:
    (home / "notes.txt").write_text("x")
    resp = await W.api_watch_test(_req("POST", "/api/watches/test", _body(home)))
    found = await _payload(resp)
    assert (found["ok"], found["count"], found["new"]) == (True, 1, 0)
    assert "notes.txt" in found["items"][0]["title"]
    row = await _create(home)
    await W.api_watch_test(_req("POST", "/api/watches/test", {"id": row["id"]}))
    assert WatchStore(home).load_state(row["id"]) == WatchState()


@pytest.mark.asyncio
async def test_a_test_of_a_source_that_fails_says_why(home: Path) -> None:
    body = _body(home, source="mcp_tool", params={"server": "s", "tool": "t", "id": "id"})
    found = await _payload(await W.api_watch_test(_req("POST", "/api/watches/test", body)))
    assert found["ok"] is False
    assert found["error"]


@pytest.mark.asyncio
async def test_pause_and_resume(home: Path) -> None:
    row = await _create(home)
    store = WatchStore(home)
    store.save_state(row, WatchState(baseline=True, seen=["k"]))
    match = {"watch_id": row["id"]}

    async def patch(**body) -> dict:
        resp = await W.api_watch_update(_req("PATCH", "/api/watches/x", body, match_info=match))
        return {"status": resp.status, **(await _payload(resp))}

    paused = await patch(enabled=False)
    assert (paused["watch"]["enabled"], paused["watch"]["paused_reason"]) == (False, "owner")
    assert store.load_state(row["id"]).baseline is True
    resumed = await patch(enabled=True)
    assert (resumed["watch"]["enabled"], resumed["watch"]["paused_reason"]) == (True, "")
    assert store.load_state(row["id"]).baseline is False
    assert (await patch(interval_seconds=600, label="new"))["watch"]["label"] == "new"
    for bad in ({}, {"params": {}}, {"interval_seconds": 1}, {"enabled": "no"}, {"label": ""}):
        assert (await patch(**bad))["status"] == 400
    match["watch_id"] = "wat_00000000"
    assert (await patch(enabled=False))["status"] == 404


@pytest.mark.asyncio
async def test_delete(home: Path) -> None:
    row = await _create(home)
    match = {"watch_id": row["id"]}
    request = _req("DELETE", "/api/watches/x", match_info=match)
    assert (await W.api_watch_delete(request)).status == 200
    assert WatchStore(home).watches() == []
    request = _req("DELETE", "/api/watches/x", match_info=match)
    assert (await W.api_watch_delete(request)).status == 404


@pytest.mark.asyncio
async def test_a_damaged_store_is_a_503(home: Path) -> None:
    await _create(home)
    WatchStore(home).path.write_text("{", encoding="utf-8")
    resp = await W.api_watches(_req("GET", "/api/watches"))
    assert resp.status == 503


@pytest.mark.asyncio
async def test_one_damaged_memory_does_not_hide_the_other_watches(home: Path) -> None:
    broken, fine = await _create(home), await _create(home)
    store = WatchStore(home)
    store.save_state(broken, WatchState(baseline=True))
    store._state_path(broken["id"]).write_text("{", encoding="utf-8")
    view = await _payload(await W.api_watches(_req("GET", "/api/watches")))
    states = {row["id"]: row["state"] for row in view["watches"]}
    assert "cannot be read" in states[broken["id"]]["error"]
    assert states[fine["id"]]["error"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(("reason", "known"), [("", False), ("owner", False), ("auth", True)])
async def test_the_time_of_a_check_before_a_restart(home: Path, reason: str, known: bool) -> None:
    """A quiet check is not on disk, so what is there tells only when a failure stopped it."""
    row = await _create(home)
    store = WatchStore(home)
    store.save_state(row, WatchState(baseline=True, partial=True, checked_at=5.0))
    if reason == "owner":
        store.update(row["id"], enabled=False, paused_reason="owner")
    elif reason:
        store.pause_failed(row, reason)
    view = await _payload(await W.api_watches(_req("GET", "/api/watches")))
    [state] = [w["state"] for w in view["watches"]]
    assert state["last_checked_at"] == (5.0 if known else None)
    assert state["partial"] is True


@pytest.mark.asyncio
async def test_a_cut_tool_list_says_so(home: Path, monkeypatch) -> None:
    tools = [{"name": "read", "description": ""}]
    monkeypatch.setattr(mcp_source, "read_only_tools", lambda name: (tools, False))
    found = await _payload(await W.api_watch_tools(_req("GET", "/api/watches/tools?server=jira")))
    assert (found["ok"], found["tools"]) == (True, tools)
    assert "more tools" in found["error"]


@pytest.mark.asyncio
async def test_a_kiro_crew_server_offers_no_tool(home: Path) -> None:
    resp = await W.api_watch_tools(_req("GET", "/api/watches/tools?server=kirocrew-cron"))
    found = await _payload(resp)
    assert (found["ok"], found["code"]) == (False, "invalid")
    assert (await W.api_watch_tools(_req("GET", "/api/watches/tools"))).status == 400


@pytest.mark.asyncio
async def test_no_server_is_asked_while_webhooks_are_off(home: Path, monkeypatch) -> None:
    from kiro_crew.event_watch import mcp_source

    monkeypatch.setattr(webhooks.WebhookTokenStore, "is_switch_on", lambda self: False)
    monkeypatch.setattr(mcp_source, "read_only_tools", lambda name: pytest.fail("asked"))
    resp = await W.api_watch_tools(_req("GET", "/api/watches/tools?server=jira"))
    found = await _payload(resp)
    assert (found["ok"], found["code"]) == (False, "webhooks_off")


@pytest.mark.asyncio
async def test_a_tool_list_asked_for_before_webhooks_went_off_is_not_read(
    home: Path, monkeypatch
) -> None:
    from kiro_crew.event_watch import executor

    async def later(ask):
        webhooks.token_store().set_switch(False)
        webhooks.token_store().set_switch(True)
        return ask()

    monkeypatch.setattr(executor, "run_blocking", later)
    monkeypatch.setattr(mcp_source, "read_only_tools", lambda name: pytest.fail("asked"))
    resp = await W.api_watch_tools(_req("GET", "/api/watches/tools?server=jira"))
    assert (await _payload(resp))["code"] == "webhooks_off"


def test_the_watch_files_sit_beside_the_webhook_secrets(home: Path) -> None:
    assert WatchStore().path.parent == home / webhooks.SECRETS_DIRNAME


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["off", "delete", "on", "edit"])
async def test_ending_a_watch_drops_what_it_has_queued(home: Path, monkeypatch, change) -> None:
    dropped: list = []
    monkeypatch.setattr(W, "drop_connections", lambda state, ids: dropped.append(ids))
    row = await _create(home)
    if change == "edit":
        assert WatchStore(home).pause_failed(row, "auth")
    where = {"match_info": {"watch_id": row["id"]}}
    if change == "delete":
        resp = await W.api_watch_delete(_req("DELETE", "/api/watches", None, **where))
    else:
        body = {"label": "Renamed"} if change == "edit" else {"enabled": change == "on"}
        resp = await W.api_watch_update(_req("PATCH", "/api/watches", body, **where))
    assert resp.status == 200
    assert dropped == ([] if change in ("on", "edit") else [{row["id"]}])

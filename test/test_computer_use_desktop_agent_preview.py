"""The Ask Kiro Crew feature preview at the gateway: off by default, off when unread.

While it is off the desktop agent's routes take no new ask, and a run that was going
keeps its Pause, Resume and Stop. The switch is read from a real config file here; the
hold runs on fakes whose poll never starts.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.config import live
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as mod
from kiro_crew.edition_locks import effective_previews

OWNER = "owner-subject"
NEW_ASKS = ("summon", "ask")


@pytest.fixture
def config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """Writes the config file the switch is read from, with no live snapshot over it."""
    monkeypatch.setattr(live, "snapshot", lambda: None)
    monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(
        "kiro_crew.config.loader.config_local_path", lambda: tmp_path / "config.local.json"
    )

    def write(text: str) -> None:
        (tmp_path / "config.json").write_text(text, encoding="utf-8")

    return write


def _switch(value: Any) -> str:
    return json.dumps({"dashboard": {"feature_previews": {mod.PREVIEW_NAME: value}}})


@pytest.mark.parametrize(
    ("text", "on"),
    [
        ("{}", False),
        (_switch(True), True),
        (_switch(False), False),
        (_switch("true"), False),
        (_switch(1), False),
        (json.dumps({"dashboard": {"feature_previews": "all"}}), False),
        ("{ not json", False),
    ],
)
def test_the_switch_is_on_only_for_a_stored_true(config: Any, text: str, on: bool) -> None:
    config(text)
    assert mod.preview_on() is on
    assert mod.read_facts().preview is on


@pytest.mark.parametrize(
    ("overlay", "on"),
    [(None, True), ("{}", True), ("{ not json", False), (_switch(False), False)],
)
def test_an_override_that_cannot_be_read_is_off(
    config: Any, tmp_path: Path, overlay: "str | None", on: bool
) -> None:
    config(_switch(True))
    if overlay is not None:
        (tmp_path / "config.local.json").write_text(overlay, encoding="utf-8")
    assert mod.preview_on() is on


def test_a_file_that_breaks_while_the_gateway_runs_is_off_until_it_is_repaired(
    config: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept: Any = None
    monkeypatch.setattr(live, "snapshot", lambda: kept)

    def read(text: str) -> bool:
        nonlocal kept
        config(text)
        kept = live.load_last_valid(kept)
        return mod.preview_on()

    torn = "{ not json"
    assert read(_switch(True)) is True
    assert read(torn) is False
    assert read(_switch(True)) is True
    assert read(_switch(False)) is False
    assert read(torn) is False, "an older on never comes back"


def test_a_dashboard_section_that_stops_reading_keeps_the_last_switch_read(
    config: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file parses, so nothing it holds can be an unread ``false``: the section in
    force is the last one a read parsed, on or off, never its defaults."""
    kept: Any = None
    monkeypatch.setattr(live, "snapshot", lambda: kept)

    def read(text: str) -> bool:
        nonlocal kept
        config(text)
        kept = live.load_last_valid(kept)
        return mod.preview_on()

    broken = json.dumps({"dashboard": False})
    assert read(_switch(True)) is True
    assert read(broken) is True
    assert read(_switch(False)) is False
    assert read(broken) is False, "an older on never comes back"
    assert read(_switch(True)) is True


def test_an_override_that_breaks_is_off_and_is_no_change_of_the_previews(
    config: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlay = tmp_path / "config.local.json"
    config(_switch(True))

    def load(text: str, prev: Any) -> Any:
        overlay.write_text(text, encoding="utf-8")
        return live.load_last_valid(prev)

    whole = load("{}", None)
    torn = load("{ not json", whole)
    repaired = load("{}", torn)
    shown = [
        effective_previews(cfg, cfg.dashboard.feature_previews).get(mod.PREVIEW_NAME)
        for cfg in (whole, torn, repaired)
    ]
    assert shown == [True, None, True], "Settings shows what the gateway acts on"
    # Neither load changes a stored preview. Counting one as a change would run every
    # subscriber of the previews, one of which stops the turns of installed Apps.
    for before, after in ((whole, torn), (torn, repaired)):
        changed = live.diff_config_docs(live.watch_document(before), live.watch_document(after))
        assert not [path for path in changed if path.startswith("dashboard.feature_previews")]


def test_a_config_that_cannot_be_read_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> Any:
        raise OSError("config unreadable")

    monkeypatch.setattr(live, "snapshot", broken)
    assert mod.preview_on() is False


class _State:
    owner_id = OWNER

    def __init__(self) -> None:
        self._slots: dict[str, Any] = {}
        self.made = 0
        self._background_tasks: set[Any] = set()

    def get_or_create_slot(self, _name: Any, *, origin: Any = None, **_: Any) -> Any:
        self.made += 1
        raise ValueError("no slot in this test")

    async def deliver_ws_host_owners(self, _msg_type: str, _data: Any) -> int:
        return 0


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> Any:
    fresh = hold_mod.Hold(
        idle_reader=lambda _event: 1_000.0, frontmost=lambda _pid: True, clock=lambda: 50.0
    )
    monkeypatch.setattr(fresh, "_start_poller_locked", lambda: None)
    monkeypatch.setattr(hold_mod, "_HOLD", fresh)
    yield fresh
    fresh.reset()


@pytest.fixture
def audits(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )
    return rows


def _app(state: _State) -> web.Application:
    @web.middleware
    async def owner(request: web.Request, handler: Any) -> web.StreamResponse:
        request["app"], request["user"], request["is_dashboard_user"] = "", OWNER, True
        return await handler(request)

    app = web.Application(middlewares=[owner])
    app["state"] = state
    app.router.add_get(mod.PATH, mod.api_desktop_agent_read)
    for name in (*NEW_ASKS, "stop", "pause", "resume", "panel_input"):
        path = f"{mod.PATH}/{name.replace('_', '-')}"
        app.router.add_post(path, getattr(mod, f"api_desktop_agent_{name}"))
    mod.bind_desktop_agent(app, is_macos=lambda: True)
    return app


@pytest.mark.asyncio
async def test_a_new_ask_is_refused_while_the_preview_is_off(
    monkeypatch: pytest.MonkeyPatch, config: Any, held: Any, audits: list[dict[str, Any]]
) -> None:
    monkeypatch.setattr(mod, "read_facts", lambda: mod.Facts(computer_use_on=True))
    reads: list[str] = []

    async def front() -> None:
        reads.append("front app")

    monkeypatch.setattr(mod, "_read_front_app", front)
    state = _State()
    async with TestClient(TestServer(_app(state))) as client:
        config(_switch(True))
        assert (await client.post(f"{mod.PATH}/summon")).status == 200
        assert reads == ["front app"]
        audits.clear()

        config("{}")
        for name in NEW_ASKS:
            resp = await client.post(f"{mod.PATH}/{name}", json={"text": "open Mail"})
            assert (resp.status, await resp.json()) == (
                409,
                {"error": "desktop_agent_off", "code": "desktop_agent_off"},
            )
        assert reads == ["front app"], "a refused summon reads no app"
        assert state.made == 0
        assert held.snapshot().state == hold_mod.RUN_IDLE
        assert [(row["operation"], row["outcome"]) for row in audits] == [
            (f"desktop_agent.{name}", "denied") for name in NEW_ASKS
        ]


class _Falsy(web.Response):
    """A response some aiohttp versions make: an empty mapping, so false in a truth test."""

    def __bool__(self) -> bool:
        return False


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [*NEW_ASKS, "read", "stop", "pause", "resume", "panel_input"])
async def test_a_refusal_that_is_false_in_a_truth_test_still_refuses(
    monkeypatch: pytest.MonkeyPatch, config: Any, held: Any, audits: list[dict[str, Any]], name: str
) -> None:
    def _error(code: str, status: int) -> web.Response:
        return _Falsy(text=json.dumps({"code": code}), status=status)

    async def front() -> None:
        raise AssertionError("a refused summon reads no app")

    monkeypatch.setattr(mod, "_error", _error)
    monkeypatch.setattr(mod, "_read_front_app", front)
    config("{}")
    app = _app(_State())
    request = make_mocked_request("POST", mod.PATH, app=app)
    request["app"], request["user"], request["is_dashboard_user"] = "", OWNER, True
    expected = (409, "desktop_agent_off")
    if name not in NEW_ASKS:  # these answer with the preview off, so another refusal
        request["internal_auth"], expected = True, (403, "internal_secret_required")
    response = await getattr(mod, f"api_desktop_agent_{name}")(request)
    assert (response.status, json.loads(response.text)["code"]) == expected
    assert [row["outcome"] for row in audits] == ["denied"]


@pytest.mark.asyncio
async def test_an_ask_under_way_as_the_preview_goes_off_starts_no_run(
    monkeypatch: pytest.MonkeyPatch, config: Any, held: Any, audits: list[dict[str, Any]]
) -> None:
    read = mod.read_facts

    def _facts() -> Any:
        facts = dataclasses.replace(read(), computer_use_on=True)
        config("{}")  # the switch goes off after the worker read it as on
        return facts

    monkeypatch.setattr(mod, "read_facts", _facts)
    state = _State()
    config(_switch(True))
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post(f"{mod.PATH}/ask", json={})
        assert (resp.status, (await resp.json())["code"]) == (409, "desktop_agent_off")
    assert [(row["operation"], row["outcome"]) for row in audits] == [
        ("desktop_agent.ask", "denied")
    ]
    assert state.made == 0 and held.snapshot().state == hold_mod.RUN_IDLE


@pytest.mark.asyncio
async def test_a_run_going_when_the_preview_goes_off_keeps_pause_resume_and_stop(
    config: Any, held: Any, audits: list[dict[str, Any]]
) -> None:
    config(_switch(True))
    async with TestClient(TestServer(_app(_State()))) as client:
        assert (await (await client.get(mod.PATH)).json())["preview"] is True
        held.start_run("dashboard:chat-1", seen=(held.snapshot().stops, held.snapshot().pauses))
        config(_switch(False))
        body = await (await client.get(mod.PATH)).json()
        assert (body["preview"], body["run"]["state"]) == (False, "running")
        for name, state in (("pause", "paused"), ("resume", "running"), ("stop", "stopped")):
            resp = await client.post(f"{mod.PATH}/{name}")
            assert (resp.status, (await resp.json())["run"]["state"]) == (200, state)

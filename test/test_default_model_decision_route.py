"""The Default Model's ``Auto (decision model)`` entry.

Saved through the config PATCH, the entry is resolved the way the chat picker's is:
``agent.model`` stores plain ``auto`` and the choice survives as
``agent.model_jev_route``, so the sentinel never reaches a model reader. A plain New
chat the owner opens then starts with ``slot.jev_route`` armed, but only while the
real gate would ask ``model.route`` for it and no agent it runs pins a model;
otherwise it starts exactly as it does without the flag. Saving the entry is
owner-only, like arming it in a chat, and every other write of ``agent.model``
drops the flag.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from dashboard_owner_helpers import as_owner

from kiro_crew.config.sections import DECISION_PROVIDER_ENDPOINT_DEFAULT, DecisionsConfig
from kiro_crew.config.sections_decisions import DecisionProviderConfig
from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard.chat_turn import decisions_hooks
from kiro_crew.decisions import gate as gate_mod
from kiro_crew.decisions.local_models import ENDPOINT_NONE

SENTINEL = chat_handlers.JEV_ROUTE_MODEL


@pytest.fixture
def tmp_config(tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"agent": {"model": "auto"}}), encoding="utf-8")
    with patch("kiro_crew.config.loader.config_path", return_value=cfg_path):
        yield cfg_path


async def _patch(body: dict[str, Any], *, owner: bool) -> int:
    from kiro_crew.dashboard.handlers import api_kirocrew_config_patch

    app = web.Application()
    app["state"] = _NoOwner()
    app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
    with patch(
        "kiro_crew.dashboard.handlers.core._hot_apply_after_write",
        _noop,
    ):
        async with TestClient(TestServer(as_owner(app) if owner else app)) as client:
            resp = await client.patch("/api/config/kirocrew", json=body)
            return resp.status


async def _patch_model(value: str, *, owner: bool = True) -> int:
    return await _patch({"path": "agent.model", "value": value}, owner=owner)


async def _noop() -> None:
    return None


class _NoOwner:
    owner_id = ""


def _agent_section(cfg_path: Path) -> dict:
    return json.loads(cfg_path.read_text(encoding="utf-8")).get("agent", {})


@pytest.mark.asyncio
async def test_only_the_owner_saves_the_entry_and_it_is_stored_as_auto_plus_the_flag(
    tmp_config,
):
    assert await _patch_model(SENTINEL, owner=False) == 403
    assert _agent_section(tmp_config) == {"model": "auto"}

    assert await _patch_model(SENTINEL) == 200
    assert _agent_section(tmp_config) == {"model": "auto", "model_jev_route": True}

    assert await _patch_model("auto") == 200
    assert _agent_section(tmp_config) == {"model": "auto"}


@pytest.mark.asyncio
async def test_a_model_pin_drops_the_flag(tmp_config):
    assert await _patch_model(SENTINEL) == 200
    assert await _patch_model("model-other") == 200
    assert _agent_section(tmp_config) == {"model": "model-other"}


@pytest.mark.asyncio
@pytest.mark.parametrize("pinned", [("agent", "model_jev_route"), ("agent", "model")])
async def test_an_overlay_pinning_either_key_refuses_a_default_model_save(tmp_config, pinned):
    def pins(*key_path: str) -> bool:
        return key_path == pinned

    with patch("kiro_crew.config.loader.overlay_pins", pins):
        assert await _patch_model(SENTINEL) == 409
        assert await _patch_model("model-other") == 409
    assert _agent_section(tmp_config) == {"model": "auto"}


@pytest.mark.parametrize("value", ["auto", "model-other"])
def test_a_cli_write_of_the_default_model_drops_the_flag(tmp_path, value):
    from kiro_crew.cli_config import _config_cmd

    home = tmp_path / "crew"
    home.mkdir()
    cfg_path = home / "config.json"
    cfg_path.write_text(
        json.dumps({"agent": {"model": "auto", "model_jev_route": True}}), encoding="utf-8"
    )
    args = argparse.Namespace(
        config_action="set", key="agent.model", value=value, file=None, local=False
    )
    with (
        patch("kiro_crew.cli_config.config_path", return_value=cfg_path),
        patch("kiro_crew.cli_config.config_local_path", return_value=home / "config.local.json"),
        patch("kiro_crew.config.loader.config_path", return_value=cfg_path),
        patch("kiro_crew.config.loader.config_dir", return_value=home),
        patch("kiro_crew.cli_config.sel"),
    ):
        _config_cmd(args)
    assert _agent_section(cfg_path) == {"model": value}


@pytest.fixture
def keystone(tmp_path, monkeypatch):
    """The real gate on a redirected keystone; returns a setter for its inputs."""
    path = tmp_path / "decisions_consent.json"
    monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: path)
    knobs: dict[str, Any] = {"endpoint": "", "bucket": 100, "denied": False}

    def _snapshot() -> Any:
        return SimpleNamespace(
            decisions=DecisionsConfig(
                bucket=knobs["bucket"],
                provider=DecisionProviderConfig(endpoint=knobs["endpoint"]),
            )
        )

    monkeypatch.setattr(gate_mod, "_snapshot", _snapshot)
    monkeypatch.setattr(gate_mod, "_capability_denied", lambda *_a, **_kw: knobs["denied"])

    def _set(*, consent: bool = True, **kw: Any) -> None:
        knobs.update(kw)
        if consent:
            path.write_text(
                json.dumps({"enabled": True, "endpoint": DECISION_PROVIDER_ENDPOINT_DEFAULT}),
                encoding="utf-8",
            )
        elif path.exists():
            path.unlink()

    _set()
    return _set


async def _create(
    state: Any,
    monkeypatch: pytest.MonkeyPatch,
    body: dict[str, Any] | None = None,
    *,
    owner: bool = True,
    model: str = "auto",
    flag: bool = True,
    crew_mode: bool = False,
    pins: dict[str, str] | None = None,
    overlay_model: bool = False,
    retained_conductor: str = "",
) -> tuple[int, Any]:
    from kiro_crew import crew_mode as crew_mode_mod

    if retained_conductor:
        monkeypatch.setattr(crew_mode_mod, "_unusable", {"conductor": retained_conductor})
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots", chat_handlers.api_chat_slot_create)
    real_load = chat_handlers.KiroCrewConfig.load

    def load(*a: Any, **kw: Any) -> Any:
        cfg = real_load(*a, **kw)
        cfg.agent.model = model
        cfg.agent.model_jev_route = flag
        cfg.dashboard.new_chat_crew_mode = crew_mode
        cfg.agent.crew_mode_agent = "conductor"
        return cfg

    def pin(_cfg: Any, name: str | None, **_kw: Any) -> str:
        table = pins or {}
        if name == "conductor":
            return table.get(name, "")
        return table.get(name or "", table.get("*", ""))

    monkeypatch.setattr("kiro_crew.config.loader.resolve_agent_tier_model", pin)
    monkeypatch.setattr(
        "kiro_crew.config.loader.overlay_pins",
        lambda *k: overlay_model and k == ("agent", "model"),
    )
    before = set(state._slots)
    with (
        patch.object(chat_handlers, "schedule_eager_spawn", lambda *a, **kw: None),
        patch.object(chat_handlers.KiroCrewConfig, "load", load),
    ):
        async with TestClient(TestServer(as_owner(app) if owner else app)) as client:
            payload = {"start_mode_default": True, **(body or {})}
            resp = await client.post(
                "/api/chat/slots", json={k: v for k, v in payload.items() if v is not None}
            )
            status = resp.status
    created = [state._slots[k] for k in set(state._slots) - before]
    return status, (created[0] if created else None)


@pytest.mark.asyncio
async def test_a_plain_new_owner_chat_starts_routed_when_the_gate_permits(
    tmp_path, monkeypatch, keystone
):
    state = _make_state(tmp_path)
    status, slot = await _create(state, monkeypatch)
    assert status < 300
    assert slot.jev_route is True
    assert slot.model == "auto"
    assert decisions_hooks._jev_route_armed(slot) is True


_OFF_CASES: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "consent off": ({"consent": False}, {}),
    "no decision model": ({"endpoint": ENDPOINT_NONE}, {}),
    "decisions disallowed": ({"denied": True}, {}),
    "outside the sample": ({"bucket": 0}, {}),
    "flag off": ({}, {"flag": False}),
    "default model pinned": ({}, {"model": "model-pinned"}),
    "default model pinned in the overlay": ({}, {"overlay_model": True}),
    "agent pins a model": ({}, {"pins": {"*": "model-pinned"}}),
    "conductor pins a model": (
        {},
        {
            "body": {"crew_mode": "default"},
            "crew_mode": True,
            "pins": {"conductor": "model-pinned"},
        },
    ),
    "retained conductor pins a model": (
        {},
        {
            "body": {"crew_mode": "default"},
            "crew_mode": True,
            "retained_conductor": "retained",
            "pins": {"retained": "model-pinned"},
        },
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_OFF_CASES))
async def test_every_refusal_starts_the_new_chat_as_it_does_today(
    tmp_path, monkeypatch, keystone, case
):
    gate_knobs, create_kw = _OFF_CASES[case]
    keystone(**gate_knobs)
    state = _make_state(tmp_path)
    status, slot = await _create(state, monkeypatch, **create_kw)
    assert status < 300
    assert slot.jev_route is False
    assert slot.model == ""
    assert decisions_hooks._jev_route_armed(slot) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "setting", "routed"),
    [
        ({"crew_mode": "requested"}, False, False),
        ({"crew_mode": "default"}, True, False),
        ({"crew_mode": "default"}, False, True),
        ({}, True, True),
    ],
    ids=[
        "conductor mode asked for while the setting is off",
        "following the setting while it is on",
        "following the setting while it is off",
        "a plain chat while the setting is on",
    ],
)
async def test_the_conductors_pin_counts_only_when_the_create_switches_to_it(
    tmp_path, monkeypatch, keystone, body, setting, routed
):
    state = _make_state(tmp_path)
    status, slot = await _create(
        state, monkeypatch, body, crew_mode=setting, pins={"conductor": "model-pinned"}
    )
    assert status < 300
    assert slot.jev_route is routed
    assert slot.model == ("auto" if routed else "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"model": "model-named"},
        {"ephemeral": True},
        {"start_mode_default": False},
        {"start_mode_default": None, "start_mode": "trust"},
        {"name": "named-chat"},
        {"memory_mode": "incognito"},
        {"memory_mode": "temporary"},
    ],
    ids=[
        "names a model",
        "ephemeral",
        "not a plain new chat",
        "headless start mode",
        "named create",
        "incognito",
        "temporary",
    ],
)
async def test_a_create_that_is_not_a_plain_new_chat_is_never_armed(
    tmp_path, monkeypatch, keystone, body
):
    state = _make_state(tmp_path)
    status, slot = await _create(state, monkeypatch, body)
    assert status < 300
    assert slot.jev_route is False
    assert slot.model == body.get("model", "")


@pytest.mark.asyncio
async def test_a_non_owner_create_is_never_armed(tmp_path, monkeypatch, keystone):
    state = _make_state(tmp_path)
    status, slot = await _create(state, monkeypatch, owner=False)
    assert status < 300
    assert slot.jev_route is False
    assert slot.model == ""


def test_the_predicate_refuses_a_bot_chat_and_a_chat_with_a_model(keystone, monkeypatch):
    _default_routes_new_chat = chat_handlers._default_routes_new_chat
    monkeypatch.setattr("kiro_crew.config.loader.resolve_agent_tier_model", lambda *_a, **_kw: "")
    monkeypatch.setattr("kiro_crew.config.loader.overlay_pins", lambda *_k: False)
    monkeypatch.setattr(chat_handlers, "effective_session_key", lambda s: s.key)
    cfg = chat_handlers.KiroCrewConfig()
    cfg.agent.model = "auto"
    cfg.agent.model_jev_route = True

    def slot(**kw: Any) -> Any:
        base = {"key": "chat-x", "model": "", "mode": "", "agent": "", "memory_mode": "persistent"}
        return SimpleNamespace(**{**base, **kw})

    assert _default_routes_new_chat(cfg, slot(), "template") is True
    assert _default_routes_new_chat(cfg, slot(mode="member"), "member") is False
    assert _default_routes_new_chat(cfg, slot(model="model-a"), "template") is False


def test_a_backend_override_checks_its_templates_model_pin(keystone, monkeypatch):
    from kiro_crew import model_registry
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX, ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.capabilities import capabilities_for

    template = "slot-template"
    pin = "slot-model"
    cfg = chat_handlers.KiroCrewConfig()
    cfg.agent.acp_backend = ACP_BACKEND_KAS
    cfg.agent.model = "auto"
    cfg.agent.model_jev_route = True
    cfg.templates = {template: SimpleNamespace(model=pin)}
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: template if name == template else "",
    )
    monkeypatch.setattr(
        model_registry,
        "_ADVERTISED_MODELS",
        {
            capabilities_for(ACP_BACKEND_KAS).model_id_namespace: ["gateway-model"],
            capabilities_for(ACP_BACKEND_CODEX).model_id_namespace: [pin],
        },
    )
    monkeypatch.setattr("kiro_crew.config.loader.overlay_pins", lambda *_k: False)
    monkeypatch.setattr(chat_handlers, "effective_session_key", lambda s: s.key)
    slot = SimpleNamespace(
        key="chat-backend-override",
        model="",
        mode="",
        memory_mode="persistent",
        agent=template,
        backend=ACP_BACKEND_CODEX,
    )

    assert chat_handlers._default_routes_new_chat(cfg, slot, "template") is False

    slot.backend = ""
    assert chat_handlers._default_routes_new_chat(cfg, slot, "template") is True


async def _follow_default(
    state: Any,
    routed_default: bool,
    *,
    jev_route: bool = True,
    overlay_model: bool = False,
    model: str = "auto",
    agent_pin: str = "",
    memory_mode: str = "persistent",
    gate_on: bool = True,
    gate: Any = None,
    open_created_by: str = "",
) -> tuple[dict, Any]:
    from kiro_crew.dashboard import chat_follow_default as follow
    from kiro_crew.dashboard.state import SlotOrigin

    routed = state.get_or_create_slot("chat-1-100", origin=SlotOrigin.USER)
    routed.model = model
    routed.jev_route = jev_route
    routed.memory_mode = memory_mode
    routed._created_by = open_created_by
    real_load = follow.KiroCrewConfig.load

    def load(*a: Any, **kw: Any) -> Any:
        cfg = real_load(*a, **kw)
        cfg.agent.model = "auto"
        cfg.agent.model_jev_route = routed_default
        return cfg

    app = web.Application()
    app["state"] = state
    app.router.add_get("/f", follow.api_chat_slots_follow_default)
    app.router.add_post("/f", follow.api_chat_slots_follow_default)
    with (
        patch.object(follow.KiroCrewConfig, "load", load),
        patch(
            "kiro_crew.config.loader.overlay_pins",
            lambda *k: overlay_model and k == ("agent", "model"),
        ),
        patch(
            "kiro_crew.config.loader.resolve_agent_tier_model",
            lambda *_a, **_kw: agent_pin,
        ),
        patch.object(gate_mod, "is_enabled", gate or (lambda *_a, **_kw: gate_on)),
    ):
        async with TestClient(TestServer(as_owner(app))) as client:
            count = await (await client.get("/f")).json()
            resp = await client.post("/f", json={"digest": count["digest"]})
            assert resp.status == 200, await resp.text()
    return count, routed


@pytest.mark.asyncio
@pytest.mark.parametrize("jev_route", [True, False], ids=["born routed", "reopened on auto"])
async def test_a_chat_on_auto_already_follows_a_routed_default(tmp_path, jev_route):
    count, routed = await _follow_default(
        _make_state(tmp_path), routed_default=True, jev_route=jev_route
    )
    assert count["count"] == 0
    assert (routed.model, routed.jev_route) == ("auto", jev_route)


@pytest.mark.asyncio
async def test_a_closed_chat_on_auto_already_follows_a_routed_default(tmp_path):
    line = tmp_path / "dashboard_chat-2-100.jsonl"
    head = {"_type": "metadata", "created_at": "2026-08-01T00:00:00", "origin": "user"}
    rows = [
        {**head, "model": "auto"},
        {"role": "user", "content": "hi", "ts": "2026-08-01T00:00:01"},
    ]
    line.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    count, _ = await _follow_default(_make_state(tmp_path), routed_default=True)
    assert count["count"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("routed_default", "overlay_model"),
    [(False, False), (True, True)],
    ids=["plain default", "default pinned in the overlay"],
)
async def test_a_routed_chat_keeps_its_own_pick_under_any_other_default(
    tmp_path, routed_default, overlay_model
):
    count, routed = await _follow_default(
        _make_state(tmp_path), routed_default=routed_default, overlay_model=overlay_model
    )
    assert count["count"] == 1
    assert (routed.model, routed.jev_route) == ("", False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("agent_pin", "memory_mode", "landed"),
    [
        ("", "persistent", ("auto", True)),
        ("model-pinned", "persistent", ("", False)),
        ("", "incognito", ("", False)),
    ],
    ids=["agent defers", "agent pins a model", "incognito"],
)
async def test_a_chat_on_a_model_follows_a_routed_default_onto_routing(
    tmp_path, agent_pin, memory_mode, landed
):
    count, chat = await _follow_default(
        _make_state(tmp_path),
        routed_default=True,
        jev_route=False,
        model="model-a",
        agent_pin=agent_pin,
        memory_mode=memory_mode,
    )
    assert count["count"] == 1
    assert count["routed_default"] is (landed[0] == "auto")
    assert (chat.model, chat.jev_route) == landed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "gate_on", "agent_pin"),
    [("model-a", False, ""), ("auto", False, ""), ("auto", True, "model-pinned")],
    ids=["gate refuses a chat on a model", "gate refuses a chat on auto", "agent pins a model"],
)
async def test_a_chat_lands_where_a_new_chat_would_start_unrouted(
    tmp_path, model, gate_on, agent_pin
):
    count, chat = await _follow_default(
        _make_state(tmp_path),
        routed_default=True,
        jev_route=False,
        model=model,
        gate_on=gate_on,
        agent_pin=agent_pin,
    )
    assert count["count"] == 1
    assert count["routed_default"] is False
    assert (chat.model, chat.jev_route) == ("", False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "gate_on", "agent_pin"),
    [("model-a", False, ""), ("auto", False, ""), ("auto", True, "model-pinned")],
    ids=["gate refuses a chat on a model", "gate refuses a chat on auto", "agent pins a model"],
)
async def test_a_closed_chat_lands_where_a_new_chat_would_start_unrouted(
    tmp_path, model, gate_on, agent_pin
):
    line = tmp_path / "dashboard_chat-2-100.jsonl"
    head = {"_type": "metadata", "created_at": "2026-08-01T00:00:00", "origin": "user"}
    rows = [
        {**head, "model": model},
        {"role": "user", "content": "hi", "ts": "2026-08-01T00:00:01"},
    ]
    line.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    count, _ = await _follow_default(
        _make_state(tmp_path),
        routed_default=True,
        model="model-b",
        gate_on=gate_on,
        agent_pin=agent_pin,
    )
    assert count["count"] == 2
    assert count["routed_default"] is False
    assert json.loads(line.read_text(encoding="utf-8").splitlines()[0])["model"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("routed_default", "gate_on", "created_by", "counted", "landed"),
    [
        (True, True, "", 1, ("auto", True)),
        (True, False, "", 0, ("", False)),
        (False, True, "", 0, ("", False)),
        (True, True, "dashboard:chat-0-1", 0, ("", False)),
    ],
    ids=["routed default", "gate refuses", "plain default", "not a person's chat"],
)
async def test_a_chat_with_no_model_follows_a_routed_default_onto_routing(
    tmp_path, routed_default, gate_on, created_by, counted, landed
):
    count, chat = await _follow_default(
        _make_state(tmp_path),
        routed_default=routed_default,
        jev_route=False,
        model="",
        gate_on=gate_on,
        open_created_by=created_by,
    )
    assert count["count"] == counted
    assert count["routed_default"] is bool(counted)
    assert count["models"] == ([{"model": "auto", "count": 1}] if counted else [])
    assert (chat.model, chat.jev_route) == landed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("gate_on", "line_created_by", "counted", "landed"),
    [(True, "", 1, "auto"), (False, "", 0, None), (True, "dashboard:chat-0-1", 0, None)],
    ids=["routed default", "gate refuses", "not a person's chat"],
)
async def test_a_closed_chat_with_no_model_follows_a_routed_default_onto_auto(
    tmp_path, gate_on, line_created_by, counted, landed
):
    line = tmp_path / "dashboard_chat-2-100.jsonl"
    head = {"_type": "metadata", "created_at": "2026-08-01T00:00:00", "origin": "user"}
    if line_created_by:
        head["created_by"] = line_created_by
    rows = [head, {"role": "user", "content": "hi", "ts": "2026-08-01T00:00:01"}]
    line.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    count, _ = await _follow_default(
        _make_state(tmp_path),
        routed_default=True,
        gate_on=gate_on,
        open_created_by="dashboard:chat-0-1",
    )
    assert count["count"] == counted
    assert count["routed_default"] is bool(landed)
    assert json.loads(line.read_text(encoding="utf-8").splitlines()[0]).get("model") == landed


@pytest.mark.asyncio
async def test_a_chat_with_no_model_that_stops_being_a_persons_is_left_alone(tmp_path):
    from kiro_crew.dashboard import chat_follow_default as follow
    from kiro_crew.dashboard.state import SlotOrigin

    line = tmp_path / "dashboard_chat-2-100.jsonl"
    head = {"_type": "metadata", "created_at": "2026-08-01T00:00:00", "origin": "user"}
    rows = [
        {**head, "created_by": "dashboard:chat-0-1"},
        {"role": "user", "content": "hi", "ts": "2026-08-01T00:00:01"},
    ]
    line.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    state = _make_state(tmp_path)
    chat = state.get_or_create_slot("chat-1-100", origin=SlotOrigin.USER)
    chat._created_by = "dashboard:chat-0-1"
    real_load = follow.KiroCrewConfig.load

    def load(*a: Any, **kw: Any) -> Any:
        cfg = real_load(*a, **kw)
        cfg.agent.model = "auto"
        cfg.agent.model_jev_route = True
        return cfg

    with (
        patch.object(follow.KiroCrewConfig, "load", load),
        patch("kiro_crew.config.loader.overlay_pins", lambda *_k: False),
        patch("kiro_crew.config.loader.resolve_agent_tier_model", lambda *_a, **_kw: ""),
        patch.object(gate_mod, "is_enabled", lambda *_a, **_kw: True),
    ):
        opened = await follow._clear(
            state, "chat-1-100", follow._Kept("", "dashboard_chat-1-100", routed_default=True)
        )
        closed = await follow._clear(
            state, "chat-2-100", follow._Kept("", "dashboard_chat-2-100", routed_default=True)
        )
    assert (opened, closed) == (follow.SKIPPED, follow.SKIPPED)
    assert (chat.model, chat.jev_route) == ("", False)
    assert "model" not in json.loads(line.read_text(encoding="utf-8").splitlines()[0])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["open", "closed", "reopened"], ids=["open chat", "closed chat", "opened mid-rewrite"]
)
async def test_a_target_that_moves_after_the_confirm_is_checked_leaves_the_chat_alone(
    tmp_path, case
):
    from kiro_crew.dashboard import chat_follow_default as follow
    from kiro_crew.dashboard.state import SlotOrigin

    state = _make_state(tmp_path)
    line = tmp_path / "dashboard_chat-2-100.jsonl"
    if case != "open":
        head = {"_type": "metadata", "created_at": "2026-08-01T00:00:00", "origin": "user"}
        rows = [
            {**head, "model": "model-a"},
            {"role": "user", "content": "hi", "ts": "2026-08-01T00:00:01"},
        ]
        line.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    gate_on = {"on": False}
    real_digest = follow._digest
    digests = []
    reopened = []

    def digest(kept: Any) -> str:
        digests.append(kept)
        if len(digests) == 2 and case != "reopened":
            gate_on["on"] = True
        return real_digest(kept)

    real_update = state.conversation_log.update_metadata_if

    def update(*a: Any, **kw: Any) -> Any:
        written = real_update(*a, **kw)
        if written:
            chat = state.get_or_create_slot("chat-2-100", origin=SlotOrigin.USER)
            chat.model = "model-a"
            reopened.append(chat)
            gate_on["on"] = True
        return written

    real_clear_loaded = follow._clear_loaded
    outcomes = []

    async def clear_loaded(*a: Any, **kw: Any) -> str:
        outcomes.append(await real_clear_loaded(*a, **kw))
        return outcomes[-1]

    with (
        patch.object(follow, "_digest", digest),
        patch.object(follow, "_clear_loaded", clear_loaded),
        patch.object(
            state.conversation_log,
            "update_metadata_if",
            update if case == "reopened" else real_update,
        ),
    ):
        count, chat = await _follow_default(
            state,
            routed_default=True,
            jev_route=False,
            model="model-a",
            gate=lambda *_a, **_kw: gate_on["on"],
            open_created_by="" if case == "open" else "dashboard:chat-0-1",
        )
    assert len(digests) == 2
    assert outcomes == ([] if case == "closed" else [follow.SKIPPED])
    assert count["count"] == 1
    assert count["routed_default"] is False
    if case == "open":
        assert (chat.model, chat.jev_route) == ("model-a", False)
    elif case == "closed":
        assert json.loads(line.read_text(encoding="utf-8").splitlines()[0])["model"] == "model-a"
    else:
        assert [(slot.model, slot.jev_route) for slot in reopened] == [("model-a", False)]


@pytest.mark.asyncio
async def test_each_chat_lands_on_its_own_sessions_gate_answer(tmp_path):
    line = tmp_path / "dashboard_chat-2-100.jsonl"
    head = {"_type": "metadata", "created_at": "2026-08-01T00:00:00", "origin": "user"}
    rows = [
        {**head, "model": "model-a"},
        {"role": "user", "content": "hi", "ts": "2026-08-01T00:00:01"},
    ]
    line.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    asked: set[str] = set()

    def gate(_point: str, *, session_key: str = "", **_kw: Any) -> bool:
        asked.add(session_key)
        return session_key == "dashboard:chat-1-100"

    count, chat = await _follow_default(
        _make_state(tmp_path), routed_default=True, model="model-a", gate=gate
    )
    assert asked == {"dashboard:chat-1-100", "dashboard:chat-2-100"}
    assert count["count"] == 2
    assert count["routed_default"] is True
    assert chat.model == "auto"
    assert json.loads(line.read_text(encoding="utf-8").splitlines()[0])["model"] == ""


@pytest.mark.asyncio
async def test_a_closed_chat_on_a_model_follows_a_routed_default_onto_auto(tmp_path):
    line = tmp_path / "dashboard_chat-2-100.jsonl"
    head = {"_type": "metadata", "created_at": "2026-08-01T00:00:00", "origin": "user"}
    rows = [
        {**head, "model": "model-a"},
        {"role": "user", "content": "hi", "ts": "2026-08-01T00:00:01"},
    ]
    line.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    count, _ = await _follow_default(_make_state(tmp_path), routed_default=True)
    assert count["count"] == 1
    assert json.loads(line.read_text(encoding="utf-8").splitlines()[0])["model"] == "auto"


@pytest.mark.asyncio
@pytest.mark.parametrize("switched", ["on", "gate"], ids=["default changed", "gate closed"])
async def test_the_count_says_the_default_is_routed_and_a_switch_refuses_the_confirm(
    tmp_path, switched
):
    from kiro_crew.dashboard import chat_follow_default as follow
    from kiro_crew.dashboard.state import SlotOrigin

    state = _make_state(tmp_path)
    chat = state.get_or_create_slot("chat-1-100", origin=SlotOrigin.USER)
    chat.model = "model-a"
    routed = {"on": True, "gate": True}
    real_load = follow.KiroCrewConfig.load

    def load(*a: Any, **kw: Any) -> Any:
        cfg = real_load(*a, **kw)
        cfg.agent.model = "auto"
        cfg.agent.model_jev_route = routed["on"]
        return cfg

    app = web.Application()
    app["state"] = state
    app.router.add_get("/f", follow.api_chat_slots_follow_default)
    app.router.add_post("/f", follow.api_chat_slots_follow_default)
    with (
        patch.object(follow.KiroCrewConfig, "load", load),
        patch("kiro_crew.config.loader.overlay_pins", lambda *_k: False),
        patch("kiro_crew.config.loader.resolve_agent_tier_model", lambda *_a, **_kw: ""),
        patch.object(gate_mod, "is_enabled", lambda *_a, **_kw: routed["gate"]),
    ):
        async with TestClient(TestServer(as_owner(app))) as client:
            count = await (await client.get("/f")).json()
            routed[switched] = False
            resp = await client.post("/f", json={"digest": count["digest"]})
    assert count["routed_default"] is True
    assert resp.status == 409
    assert (chat.model, chat.jev_route) == ("model-a", False)


def test_auto_and_empty_inherit_alike_on_the_harness_seams():
    from kiro_crew.acp.no_model_provider import is_opencode_hosted_fallback
    from kiro_crew.dashboard.chat_turn.model_fallback import _backfill_canonical_model

    for unset in ("", "auto"):
        client = SimpleNamespace(client=SimpleNamespace(_model=unset))
        assert _backfill_canonical_model(client, "acp") == ""
    hosted = ["opencode/big-pickle"]
    assert is_opencode_hosted_fallback("opencode/big-pickle", hosted, "") is True
    assert (
        is_opencode_hosted_fallback("opencode/big-pickle", [*hosted, "openrouter/x"], "") is False
    )


@pytest.mark.asyncio
async def test_a_routed_new_chat_saves_its_model_before_the_create_answers(
    tmp_path, monkeypatch, keystone
):
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.history import ConversationLog

    state = _make_state(tmp_path)
    state.conversation_log = ConversationLog()
    status, slot = await _create(state, monkeypatch)
    assert status < 300
    line = ConversationLog().get_metadata(slot_history_key(slot))
    assert (line.get("_type"), line.get("model")) == ("metadata", "auto")
    assert "jev_route" not in line
    assert (slot.model, slot.jev_route) == ("auto", True)


@pytest.mark.asyncio
async def test_a_routed_new_chat_whose_model_save_fails_starts_unrouted(
    tmp_path, monkeypatch, keystone
):
    calls: list[bool] = []

    async def refuse(*_a: Any, **_kw: Any) -> bool:
        calls.append(True)
        raise OSError("disk full")

    monkeypatch.setattr(chat_handlers, "save_slot_off_loop", refuse)
    state = _make_state(tmp_path)
    status, slot = await _create(state, monkeypatch)
    assert status < 300
    assert calls
    assert (slot.model, slot.jev_route) == ("", False)


@pytest.mark.asyncio
async def test_a_closed_chat_with_no_metadata_line_is_not_counted(tmp_path):
    line = tmp_path / "dashboard_chat-2-100.jsonl"
    rows = [{"role": "user", "content": "hi", "ts": "2026-08-01T00:00:01"}]
    line.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    count, _ = await _follow_default(
        _make_state(tmp_path), routed_default=True, open_created_by="dashboard:chat-0-1"
    )
    assert count["count"] == 0
    assert json.loads(line.read_text(encoding="utf-8").splitlines()[0]) == rows[0]


def _routed_line_patches(follow: Any) -> Any:
    import contextlib

    real_load = follow.KiroCrewConfig.load

    def load(*a: Any, **kw: Any) -> Any:
        cfg = real_load(*a, **kw)
        cfg.agent.model = "auto"
        cfg.agent.model_jev_route = True
        return cfg

    stack = contextlib.ExitStack()
    stack.enter_context(patch.object(follow.KiroCrewConfig, "load", load))
    stack.enter_context(patch("kiro_crew.config.loader.overlay_pins", lambda *_k: False))
    stack.enter_context(
        patch("kiro_crew.config.loader.resolve_agent_tier_model", lambda *_a, **_kw: "")
    )
    stack.enter_context(patch.object(gate_mod, "is_enabled", lambda *_a, **_kw: True))
    return stack


@pytest.mark.asyncio
async def test_a_closed_chat_switched_to_another_agent_mid_write_is_skipped(tmp_path):
    from kiro_crew.dashboard import chat_follow_default as follow

    line = tmp_path / "dashboard_chat-2-100.jsonl"
    head = {"_type": "metadata", "created_at": "2026-08-01T00:00:00", "origin": "user"}
    rows = [
        {**head, "model": "model-a", "agent": "agent-a"},
        {"role": "user", "content": "hi", "ts": "2026-08-01T00:00:01"},
    ]
    line.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    state = _make_state(tmp_path)
    real_update = state.conversation_log.update_metadata_if

    def switch_then_update(key: str, *a: Any, **kw: Any) -> Any:
        state.conversation_log.update_metadata(key, {"agent": "agent-b"})
        return real_update(key, *a, **kw)

    with (
        _routed_line_patches(follow),
        patch.object(state.conversation_log, "update_metadata_if", switch_then_update),
    ):
        outcome = await follow._clear(
            state,
            "chat-2-100",
            follow._Kept("model-a", "dashboard_chat-2-100", routed_default=True),
        )
    assert outcome == follow.SKIPPED
    first = json.loads(line.read_text(encoding="utf-8").splitlines()[0])
    assert (first["model"], first["agent"]) == ("model-a", "agent-b")


@pytest.mark.asyncio
async def test_a_closed_chat_that_cannot_be_read_at_the_confirm_fails(tmp_path):
    from kiro_crew.dashboard import chat_follow_default as follow

    state = _make_state(tmp_path)
    with (
        _routed_line_patches(follow),
        patch.object(state.conversation_log, "get_metadata_status", lambda *_a, **_kw: ({}, False)),
    ):
        outcome = await follow._clear(
            state, "chat-2-100", follow._Kept("model-a", "dashboard_chat-2-100")
        )
    assert outcome == follow.FAILED


@pytest.mark.asyncio
async def test_a_counted_chat_with_no_model_deleted_before_its_write_is_skipped(tmp_path):
    from kiro_crew.dashboard import chat_follow_default as follow

    state = _make_state(tmp_path)
    with _routed_line_patches(follow):
        outcome = await follow._clear(
            state, "chat-2-100", follow._Kept("", "dashboard_chat-2-100", routed_default=True)
        )
    assert outcome == follow.SKIPPED
    assert not (tmp_path / "dashboard_chat-2-100.jsonl").exists()

"""A New chat that opens in the previous chat's working directory.

``dashboard.new_chat_previous_project`` (off by default): ``POST /api/chat/slots``
with ``previous_slot`` names the chat the person last had open, and the new chat
takes that chat's ``project``, judged as a pick is. Only a person's own chat lends
it, a chosen linked folder and an explicit project win, a default folder linked
to a different directory is skipped, and a directory that is gone or cannot be
used falls back to where new chats start with the ``previous_project_unavailable``
notice.
"""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from chat_test_helpers import _make_app_with_agent_routes, _make_state
from dashboard_owner_helpers import as_owner

from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig, ResolvedBindings
from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

NOTICE = "previous_project_unavailable"


def _real(path: Any) -> str:
    return os.path.realpath(str(path))


@pytest.fixture
def owner_cfg(tmp_path, monkeypatch):
    cfg = KiroCrewConfig()
    cfg.agents = {"default": KiroCrewAgentConfig(kiro_agent="kirocrew")}
    cfg.default_agent = "default"
    cfg.dashboard.new_chat_previous_project = True
    cfg.save()
    monkeypatch.setattr(chat_handlers, "KiroCrewConfig", SimpleNamespace(load=lambda: cfg))
    monkeypatch.setattr(chat_handlers, "schedule_eager_spawn", lambda *a, **k: None)
    default_dir = tmp_path / "default-project"
    default_dir.mkdir()
    monkeypatch.setattr(chat_handlers, "default_project_dir", lambda _ws: str(default_dir))
    cfg._test_default_dir = str(default_dir)  # type: ignore[attr-defined]
    return cfg


@pytest.fixture
def proj_a(tmp_path) -> Path:
    path = tmp_path / "projA"
    path.mkdir()
    return path


def _source(state: Any, project: Any, *, key: str = "person-chat", **fields: Any) -> Any:
    """A live chat a person started on *project*, with *fields* overriding its marks."""
    slot = state.get_or_create_slot(key)
    slot._origin = SlotOrigin.USER
    slot.project = str(project)
    for name, value in fields.items():
        setattr(slot, name, value)
    return slot


async def _create(
    state: Any, payload: dict[str, Any], *, owner: bool = True
) -> tuple[int, dict[str, Any]]:
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots", chat_handlers.api_chat_slot_create)
    async with TestClient(TestServer(as_owner(app) if owner else app)) as client:
        resp = await client.post("/api/chat/slots", json=payload)
        return resp.status, await resp.json()


async def _carried(state: Any, project: Any, **payload: Any) -> None:
    """The control each guard below is measured against: a person's chat does lend."""
    _source(state, project, key="control-chat")
    status, data = await _create(state, {"previous_slot": "control-chat", **payload})
    assert status == 200, data
    assert data["project"] == _real(project)


# ── the carry ──


@pytest.mark.asyncio
async def test_a_new_chat_opens_in_the_previous_persons_chat_directory(tmp_path, owner_cfg, proj_a):
    state = _make_state(tmp_path)
    src = _source(state, proj_a)
    src._project_picked = True

    status, data = await _create(state, {"previous_slot": "person-chat"})

    assert status == 200, data
    assert data["project"] == _real(proj_a)
    assert state._slots[data["key"]]._project_picked is True
    assert "session_folder_notice" not in data


@pytest.mark.asyncio
async def test_a_carried_directory_the_source_did_not_pick_is_not_marked_picked(
    tmp_path, owner_cfg, proj_a
):
    state = _make_state(tmp_path)
    _source(state, proj_a)

    status, data = await _create(state, {"previous_slot": "person-chat"})

    assert status == 200, data
    assert data["project"] == _real(proj_a)
    assert state._slots[data["key"]]._project_picked is False


@pytest.mark.asyncio
async def test_with_the_setting_off_the_key_is_ignored(tmp_path, owner_cfg, proj_a, monkeypatch):
    owner_cfg.dashboard.new_chat_previous_project = False
    probed: list[str] = []
    real_probe = chat_handlers.probe_project_dir
    monkeypatch.setattr(
        chat_handlers, "probe_project_dir", lambda raw: probed.append(raw) or real_probe(raw)
    )
    state = _make_state(tmp_path)
    _source(state, proj_a)

    status, data = await _create(state, {"previous_slot": "person-chat"})

    assert status == 200, data
    assert data["project"] == owner_cfg._test_default_dir
    assert "session_folder_notice" not in data
    assert probed == []
    owner_cfg.dashboard.new_chat_previous_project = True
    await _carried(state, proj_a)


@pytest.mark.asyncio
async def test_a_deleted_directory_falls_back_with_the_notice(tmp_path, owner_cfg, proj_a):
    state = _make_state(tmp_path)
    _source(state, proj_a)
    proj_a.rmdir()

    status, data = await _create(state, {"previous_slot": "person-chat"})

    assert status == 200, data
    assert data["project"] == owner_cfg._test_default_dir
    assert data["session_folder_notice"] == NOTICE


@pytest.mark.asyncio
async def test_a_sensitive_directory_falls_back_with_the_notice(
    tmp_path, owner_cfg, proj_a, monkeypatch
):
    monkeypatch.setattr(chat_handlers, "probe_project_dir", lambda raw: (raw, True, True))
    state = _make_state(tmp_path)
    _source(state, proj_a)

    status, data = await _create(state, {"previous_slot": "person-chat"})

    assert status == 200, data
    assert data["project"] == owner_cfg._test_default_dir
    assert data["session_folder_notice"] == NOTICE


@pytest.mark.asyncio
async def test_no_such_slot_carries_nothing_and_says_nothing(tmp_path, owner_cfg, proj_a):
    state = _make_state(tmp_path)
    status, data = await _create(state, {"previous_slot": "gone"})
    assert status == 200, data
    assert data["project"] == owner_cfg._test_default_dir
    assert "session_folder_notice" not in data
    await _carried(state, proj_a)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        {"_app": "some-app"},
        {"_created_by": "agent:worker"},
        {"_saved_created_by": "agent:worker"},
        {"_origin": SlotOrigin.CRON},
        pytest.param({"_origin": ""}, id="untagged_origin"),
        {"mode": "member"},
        {"agent_kind": "member"},
        {"channel_origin": True},
        {"linked_session_key": "slack:C1:123"},
        {"executor": "remote"},
    ],
    ids=lambda f: next(iter(f)),
)
async def test_a_chat_no_person_started_lends_nothing(tmp_path, owner_cfg, proj_a, fields):
    state = _make_state(tmp_path)
    _source(state, proj_a, **fields)

    status, data = await _create(state, {"previous_slot": "person-chat"})

    assert status == 200, data
    assert data["project"] == owner_cfg._test_default_dir
    assert "session_folder_notice" not in data
    await _carried(state, proj_a)


@pytest.mark.asyncio
async def test_a_non_owner_create_is_ignored(tmp_path, owner_cfg, proj_a):
    state = _make_state(tmp_path)
    _source(state, proj_a)
    status, data = await _create(state, {"previous_slot": "person-chat"}, owner=False)
    assert status == 200, data
    assert data["project"] != _real(proj_a)
    await _carried(state, proj_a)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_marks, body",
    [
        ({"app": "some-app"}, {}),
        ({"internal_auth": True}, {}),
        ({}, {"agent_kind": "member", "agent": "a-bot"}),
        ({}, {"name": "named"}),
        ({}, {"ephemeral": True}),
        ({}, {"artifact": "notes"}),
        ({}, {"project": "/elsewhere"}),
        ({}, {"project_from_slot": "other"}),
    ],
    ids=["app", "agent-socket", "bot", "named", "ephemeral", "artifact", "project", "recreate"],
)
async def test_only_a_plain_owner_new_reads_the_key(
    tmp_path, owner_cfg, proj_a, monkeypatch, request_marks, body
):
    monkeypatch.setattr(chat_handlers, "is_owner_dashboard_request", lambda _r: True)
    state = _make_state(tmp_path)
    _source(state, proj_a)
    plain = make_mocked_request("POST", "/api/chat/slots")
    asked = {"previous_slot": "person-chat"}
    assert await chat_handlers._previous_chat_source(plain, state, asked, None, "", "") is (
        state._slots["person-chat"]
    )
    request = make_mocked_request("POST", "/api/chat/slots")
    for mark, value in request_marks.items():
        request[mark] = value
    payload = {**asked, **body}
    name, agent, agent_kind = body.get("name"), body.get("agent", ""), body.get("agent_kind", "")
    assert (
        await chat_handlers._previous_chat_source(request, state, payload, name, agent, agent_kind)
        is None
    )


# ── precedence ──


@pytest.mark.asyncio
async def test_a_chosen_linked_folder_wins(tmp_path, owner_cfg, proj_a):
    linked = tmp_path / "linked"
    linked.mkdir()
    state = _make_state(tmp_path)
    state._folders = [{"id": "f1", "name": "Work", "order": 0, "project_dir": str(linked)}]
    _source(state, proj_a)

    status, data = await _create(state, {"previous_slot": "person-chat", "folder_id": "f1"})

    assert status == 200, data
    assert data["project"] == _real(linked)
    assert data["folder_id"] == "f1"
    await _carried(state, proj_a)


@pytest.mark.asyncio
async def test_a_chosen_unlinked_folder_files_the_chat_in_the_carried_directory(
    tmp_path, owner_cfg, proj_a
):
    state = _make_state(tmp_path)
    state._folders = [{"id": "f1", "name": "Work", "order": 0}]
    _source(state, proj_a)

    status, data = await _create(state, {"previous_slot": "person-chat", "folder_id": "f1"})

    assert status == 200, data
    assert data["project"] == _real(proj_a)
    assert data["folder_id"] == "f1"


@pytest.mark.asyncio
async def test_a_bot_named_by_its_key_alone_carries_nothing(tmp_path, owner_cfg, proj_a):
    # A folder's "+" sends the folder's pin as a bare key, with no `agent_kind`.
    owner_cfg.agents["a-bot"] = KiroCrewAgentConfig(kiro_agent="kirocrew")
    state = _make_state(tmp_path)
    state._folders = [{"id": "f1", "name": "Work", "order": 0}]
    _source(state, proj_a)

    status, data = await _create(
        state, {"previous_slot": "person-chat", "folder_id": "f1", "agent": "a-bot"}
    )

    assert status == 200, data
    assert (data["agent"], data["agent_kind"]) == ("a-bot", "member")
    assert data["project"] == owner_cfg._test_default_dir
    assert data["folder_id"] == "f1"
    assert "session_folder_notice" not in data
    await _carried(state, proj_a)


@pytest.mark.asyncio
async def test_a_default_folder_dropped_for_a_gone_directory_lets_the_chat_carry(
    tmp_path, owner_cfg, proj_a
):
    # A default folder dropped for its gone directory takes its Bot pin with it.
    owner_cfg.agents["a-bot"] = KiroCrewAgentConfig(kiro_agent="kirocrew")
    owner_cfg.dashboard.default_session_folder = "f1"
    gone = tmp_path / "gone"
    gone.mkdir()
    state = _make_state(tmp_path)
    state._folders = [
        {
            "id": "f1",
            "name": "Default",
            "order": 0,
            "project_dir": str(gone),
            "default_agent": "a-bot",
        }
    ]
    _source(state, proj_a)
    gone.rmdir()

    status, data = await _create(state, {"previous_slot": "person-chat", "default_folder": True})

    assert status == 200, data
    assert data["project"] == _real(proj_a)
    assert not data.get("folder_id")
    assert data["agent"] != "a-bot"
    assert data["agent_kind"] != "member"
    assert "session_folder_notice" not in data


@pytest.mark.asyncio
async def test_a_default_folder_linked_elsewhere_is_skipped_with_its_pin(
    tmp_path, owner_cfg, proj_a
):
    other = tmp_path / "other"
    other.mkdir()
    owner_cfg.dashboard.default_session_folder = "f1"
    state = _make_state(tmp_path)
    state._folders = [
        {
            "id": "f1",
            "name": "Default",
            "order": 0,
            "project_dir": str(other),
            "default_agent": "pinned-agent",
        }
    ]
    _source(state, proj_a)

    status, data = await _create(state, {"previous_slot": "person-chat", "default_folder": True})

    assert status == 200, data
    assert data["project"] == _real(proj_a)
    assert not data.get("folder_id")
    assert data["agent"] != "pinned-agent"


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["same", "none"])
async def test_a_default_folder_on_the_same_directory_or_unlinked_still_files_it(
    tmp_path, owner_cfg, proj_a, link
):
    owner_cfg.dashboard.default_session_folder = "f1"
    folder: dict[str, Any] = {"id": "f1", "name": "Default", "order": 0}
    folder["default_agent"] = "pinned-agent"
    if link == "same":
        folder["project_dir"] = str(proj_a)
    state = _make_state(tmp_path)
    state._folders = [folder]
    # Picked on the chat it came from, so only the carry marks the new chat picked.
    _source(state, proj_a, _project_picked=True)

    status, data = await _create(state, {"previous_slot": "person-chat", "default_folder": True})

    assert status == 200, data
    assert data["project"] == _real(proj_a)
    assert data["folder_id"] == "f1"
    assert data["agent"] == "pinned-agent"
    assert state._slots[data["key"]]._project_picked is True


@pytest.mark.asyncio
async def test_the_carry_wins_over_a_fresh_session_folder(tmp_path, owner_cfg, proj_a):
    root = tmp_path / "session-root"
    root.mkdir()
    owner_cfg.dashboard.session_folder_root = str(root)
    state = _make_state(tmp_path)
    _source(state, proj_a)

    status, data = await _create(state, {"previous_slot": "person-chat"})

    assert status == 200, data
    assert data["project"] == _real(proj_a)
    assert list(root.iterdir()) == []


@pytest.mark.asyncio
async def test_a_refused_carry_falls_to_a_linked_default_folder(tmp_path, owner_cfg, proj_a):
    linked = tmp_path / "linked"
    linked.mkdir()
    root = tmp_path / "session-root"
    root.mkdir()
    owner_cfg.dashboard.session_folder_root = str(root)
    owner_cfg.dashboard.default_session_folder = "f1"
    state = _make_state(tmp_path)
    state._folders = [{"id": "f1", "name": "Default", "order": 0, "project_dir": str(linked)}]
    _source(state, proj_a)
    proj_a.rmdir()

    status, data = await _create(state, {"previous_slot": "person-chat", "default_folder": True})

    assert status == 200, data
    assert data["project"] == _real(linked)
    assert data["folder_id"] == "f1"
    assert data["session_folder_notice"] == NOTICE
    assert list(root.iterdir()) == []


@pytest.mark.asyncio
async def test_a_refused_carry_falls_to_a_fresh_session_folder(tmp_path, owner_cfg, proj_a):
    root = tmp_path / "session-root"
    root.mkdir()
    owner_cfg.dashboard.session_folder_root = str(root)
    state = _make_state(tmp_path)
    _source(state, proj_a)
    proj_a.rmdir()

    status, data = await _create(state, {"previous_slot": "person-chat"})

    assert status == 200, data
    assert os.path.dirname(data["project"]) == _real(root)
    assert data["session_folder_notice"] == NOTICE


@pytest.mark.asyncio
async def test_a_refused_carry_and_a_failed_session_folder_keep_the_carry_notice(
    tmp_path, owner_cfg, proj_a
):
    owner_cfg.dashboard.session_folder_root = str(tmp_path / "missing-root")
    state = _make_state(tmp_path)
    _source(state, proj_a)
    proj_a.rmdir()

    status, data = await _create(state, {"previous_slot": "person-chat"})

    assert status == 200, data
    assert data["project"] == owner_cfg._test_default_dir
    assert data["session_folder_notice"] == NOTICE


@pytest.mark.asyncio
async def test_a_named_template_resolves_in_the_carried_directory(
    tmp_path, owner_cfg, proj_a, monkeypatch
):
    # A template only the previous chat's project declares (a favorite saved from
    # that chat sends it with `agent_kind`): resolved there, not refused as unknown.
    real = chat_handlers._resolved_birth_bindings
    asked: list[Any] = []

    async def _resolve(cfg, agent, *, project_dir=None, agent_kind=""):
        if agent != "proj-tpl":
            return await real(cfg, agent, project_dir=project_dir, agent_kind=agent_kind)
        asked.append(project_dir)
        found = await real(cfg, "kirocrew", project_dir=project_dir, agent_kind="template")
        in_project = bool(project_dir) and _real(project_dir) == _real(proj_a)
        return dataclasses.replace(found, requested_resolved=in_project)

    monkeypatch.setattr(chat_handlers, "_resolved_birth_bindings", _resolve)
    state = _make_state(tmp_path)
    _source(state, proj_a)

    status, data = await _create(
        state, {"previous_slot": "person-chat", "agent": "proj-tpl", "agent_kind": "template"}
    )

    assert status == 200, data
    assert data["project"] == _real(proj_a)
    assert [_real(p) for p in asked] == [_real(proj_a)]


@pytest.mark.asyncio
async def test_a_named_template_resolves_in_its_folders_directory(
    tmp_path, owner_cfg, proj_a, monkeypatch
):
    # The same favorite started in a folder linked to that project, with nothing to
    # carry: the folder's directory is where the chat is born, so it resolves there.
    owner_cfg.dashboard.new_chat_previous_project = False
    real = chat_handlers._resolved_birth_bindings
    asked: list[Any] = []

    async def _resolve(cfg, agent, *, project_dir=None, agent_kind=""):
        if agent != "proj-tpl":
            return await real(cfg, agent, project_dir=project_dir, agent_kind=agent_kind)
        asked.append(project_dir)
        found = await real(cfg, "kirocrew", project_dir=project_dir, agent_kind="template")
        in_project = bool(project_dir) and _real(project_dir) == _real(proj_a)
        return dataclasses.replace(found, requested_resolved=in_project)

    monkeypatch.setattr(chat_handlers, "_resolved_birth_bindings", _resolve)
    state = _make_state(tmp_path)
    state._folders = [{"id": "f1", "name": "Work", "order": 0, "project_dir": str(proj_a)}]

    status, data = await _create(
        state, {"folder_id": "f1", "agent": "proj-tpl", "agent_kind": "template"}
    )

    assert status == 200, data
    assert data["project"] == _real(proj_a)
    assert data["folder_id"] == "f1"
    assert [_real(p) for p in asked] == [_real(proj_a)]


@pytest.mark.asyncio
async def test_the_conductor_switch_after_a_new_chat_keeps_the_carried_directory(
    tmp_path, owner_cfg, proj_a, monkeypatch
):
    owner_cfg.dashboard.new_chat_crew_mode = True
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.sessions.reset = AsyncMock()
    _source(state, proj_a)
    app = as_owner(_make_app_with_agent_routes(state))

    async with TestClient(TestServer(app)) as client:
        created = await client.post("/api/chat/slots", json={"previous_slot": "person-chat"})
        assert created.status == 200, await created.text()
        key = (await created.json())["key"]
        assert state._slots[key].project == _real(proj_a)
        # The default conductor, a template bound to no workspace of its own.
        conductor = owner_cfg.agent.crew_mode_agent or "conductor"
        bindings = ResolvedBindings(
            workspace_dir=Path(owner_cfg._test_default_dir),
            effective_memory_config={},
            memory_store_name="default",
            requested_resolved=True,
            resolved_alias=conductor,
            kiro_agent=conductor,
            selection_kind="template",
            execution_context=ExecutionContext(
                None, MemoryStoreRef("default"), "template", conductor, selection_name=conductor
            ),
        )
        monkeypatch.setattr(chat_handlers, "resolve_agent_bindings", lambda *a, **k: bindings)
        monkeypatch.setattr(chat_handlers, "_workspace_name_for_dir", lambda cfg, d: "default")
        monkeypatch.setattr(chat_handlers, "warm_project_agent_names", AsyncMock())
        monkeypatch.setattr(chat_handlers, "cached_project_agent_names", lambda _p: frozenset())
        switched = await client.post(
            f"/api/chat/slots/{key}/agent", json={"agent": conductor, "agent_kind": "template"}
        )
        assert switched.status == 200, await switched.text()

    assert state._slots[key].project == _real(proj_a)


# ── the setting ──


@pytest.fixture()
def config_app(tmp_path):
    from kiro_crew.dashboard.handlers.files import api_dashboard_config

    cfg_file = tmp_path / "config.json"
    cfg_file.write_text("{}", encoding="utf-8")
    with (
        patch("kiro_crew.config.loader.config_path", return_value=cfg_file),
        patch("kiro_crew.dashboard.handlers.sel", return_value=MagicMock()),
    ):
        app = web.Application()
        app.router.add_put("/api/dashboard/config", api_dashboard_config)
        app.router.add_get("/api/dashboard/config", api_dashboard_config)
        yield as_owner(app)


@pytest.mark.asyncio
async def test_the_setting_is_off_by_default_and_round_trips(config_app):
    assert KiroCrewConfig().dashboard.new_chat_previous_project is False
    async with TestClient(TestServer(config_app)) as client:
        got = await (await client.get("/api/dashboard/config")).json()
        assert got["new_chat_previous_project"] is False
        resp = await client.put("/api/dashboard/config", json={"new_chat_previous_project": True})
        assert resp.status == 200, await resp.text()
        got = await (await client.get("/api/dashboard/config")).json()
    assert got["new_chat_previous_project"] is True
    assert KiroCrewConfig.load().dashboard.new_chat_previous_project is True


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["yes", 1, None])
async def test_the_setting_takes_only_a_boolean(config_app, value):
    async with TestClient(TestServer(config_app)) as client:
        resp = await client.put("/api/dashboard/config", json={"new_chat_previous_project": value})
        assert resp.status == 400
        assert (await resp.json())["code"] == "invalid_new_chat_previous_project"
    assert KiroCrewConfig.load().dashboard.new_chat_previous_project is False

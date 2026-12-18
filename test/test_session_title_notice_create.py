"""A Sessions New row's create keeps a title notice record only when it is plausible.

``POST /api/chat/slots`` from the person's own dashboard may name the row it ran
(``session_create_item``). The new slot then holds ``{app, item_id, project_dir}``,
which its first full save writes and nothing at create time does. Anything short of
plausible records nothing, and the create goes on exactly as without the field. Also
here: the manifest field itself, and the hook signature that reloads its file.
"""

from __future__ import annotations

import os

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app_with_agent_routes
from dashboard_owner_helpers import as_owner
from session_title_notice_helpers import (
    APP,
    HOOK,
    META_KEY,
    ROW,
    install_row_app,
    line_of,
    record_for,
    row_manifest,
)
from test_chat_agent_selection import _turn_state

from kiro_crew.apps import hooks_integration
from kiro_crew.apps import manager as apps_manager
from kiro_crew.apps.manifest_sections import HooksConfig
from kiro_crew.dashboard import transcript_binding
from kiro_crew.dashboard.chat_persistence import save_slot_off_loop


async def _post(state, body, headers=None):
    async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
        response = await client.post("/api/chat/slots", json=body, headers=headers or {})
        return response.status, await response.json()


def _row_create(project, **extra):
    """The body the Sessions New row dispatch sends."""
    return {
        "memory_mode": "persistent",
        "no_session_folder": True,
        "project": str(project),
        "session_create_item": {"app": APP, "id": ROW},
        **extra,
    }


@pytest.fixture
def project(tmp_path):
    path = tmp_path / "prepared"
    path.mkdir()
    return path


def _no_record_anywhere(state) -> bool:
    return all(slot.session_title_notice is None for slot in state._slots.values())


@pytest.mark.asyncio
async def test_a_rows_create_keeps_the_record_and_its_first_save_writes_it(
    tmp_path, monkeypatch, project
):
    state = _turn_state(tmp_path, monkeypatch)
    install_row_app()
    status, body = await _post(state, _row_create(project))
    assert status == 200, body
    slot = state._slots[body["key"]]
    expected = record_for(os.path.realpath(project))
    assert slot.project == expected["project_dir"]
    assert slot.session_title_notice == expected
    assert META_KEY not in await line_of(state, slot), "the create writes nothing for it"
    slot.append("user", "set up the workspace", "msg msg-u")
    slot.drain()
    assert await save_slot_off_loop(state, slot, force=True, best_effort=False)
    assert (await line_of(state, slot))[META_KEY] == expected


@pytest.mark.parametrize(
    "case",
    ["undeclared_row", "disabled_app", "no_hook", "not_installed", "malformed_item"],
)
@pytest.mark.asyncio
async def test_an_implausible_row_records_nothing_and_still_creates_the_session(
    tmp_path, monkeypatch, project, case
):
    state = _turn_state(tmp_path, monkeypatch)
    body = _row_create(project)
    if case == "undeclared_row":
        install_row_app()
        body["session_create_item"] = {"app": APP, "id": "another-row"}
    elif case == "disabled_app":
        install_row_app(enabled=False)
    elif case == "no_hook":
        install_row_app(row_manifest(hook=False))
    elif case == "malformed_item":
        install_row_app()
        body["session_create_item"] = {"app": APP, "id": "Not A Row Id!"}
    status, created = await _post(state, body)
    assert status == 200, created
    slot = state._slots[created["key"]]
    assert slot.project == os.path.realpath(project)
    assert slot.session_title_notice is None


@pytest.mark.parametrize("item", [None, "ws-app", ["ws-app", "new-workspace"], {"app": 3}])
@pytest.mark.asyncio
async def test_a_field_of_the_wrong_shape_is_ignored(tmp_path, monkeypatch, project, item):
    state = _turn_state(tmp_path, monkeypatch)
    install_row_app()
    status, created = await _post(state, _row_create(project, session_create_item=item))
    assert status == 200, created
    assert state._slots[created["key"]].session_title_notice is None


@pytest.mark.asyncio
async def test_a_create_that_names_its_own_title_records_nothing(tmp_path, monkeypatch, project):
    state = _turn_state(tmp_path, monkeypatch)
    install_row_app()
    status, created = await _post(state, _row_create(project, title="Prepared"))
    assert status == 200, created
    slot = state._slots[created["key"]]
    assert slot.title == "Prepared"
    assert slot.session_title_notice is None


@pytest.mark.parametrize("existing", [False, True], ids=["new_key", "existing_slot"])
@pytest.mark.asyncio
async def test_a_create_that_names_a_slot_key_records_nothing(
    tmp_path, monkeypatch, project, existing
):
    state = _turn_state(tmp_path, monkeypatch)
    install_row_app()
    if existing:
        state.get_or_create_slot("named")
    status, created = await _post(state, _row_create(project, name="named"))
    assert status == 200, created
    assert "named" in state._slots
    assert _no_record_anywhere(state)


@pytest.mark.asyncio
async def test_a_tab_that_joins_a_live_conversation_records_nothing(tmp_path, monkeypatch, project):
    state = _turn_state(tmp_path, monkeypatch)
    install_row_app()
    monkeypatch.setattr(transcript_binding, "joined_agent_holder", lambda _slot, _held: True)
    status, created = await _post(state, _row_create(project))
    assert status == 200, created
    assert state._slots[created["key"]].session_title_notice is None


@pytest.mark.asyncio
async def test_an_app_tokens_create_records_nothing(tmp_path, monkeypatch, project):
    state = _turn_state(tmp_path, monkeypatch)
    install_row_app()
    status, created = await _post(state, _row_create(project), headers={"X-Test-App": APP})
    assert status == 200, created
    assert created["key"] in state._slots
    assert _no_record_anywhere(state)


def test_the_hook_round_trips_through_the_manifest_and_a_malformed_path_is_refused():
    hooks = HooksConfig.from_dict({HOOK: "backend.title:on_title_ready"})
    assert hooks.validate() == []
    assert hooks.to_dict() == {HOOK: "backend.title:on_title_ready"}
    assert HooksConfig.from_dict(hooks.to_dict()) == hooks
    assert HOOK not in HooksConfig().to_dict()
    refused = HooksConfig.from_dict({HOOK: "backend/title.py"}).validate()
    assert len(refused) == 1 and f"backend.hooks.{HOOK}" in refused[0]


def test_editing_the_hooks_file_changes_the_apps_hook_signature():
    install_row_app()
    source = apps_manager.app_dir(APP) / "backend" / "title.py"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("async def on_title_ready(ctx, event):\n    pass\n", encoding="utf-8")
    info = {"name": APP, "manifest": row_manifest()}
    before = hooks_integration.hook_signature(info)
    source.write_text("async def on_title_ready(ctx, event):\n    return event\n", encoding="utf-8")
    assert hooks_integration.hook_signature(info) != before

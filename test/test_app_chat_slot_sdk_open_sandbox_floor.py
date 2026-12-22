"""App Kit seam 105: a chat's floor is durable and lasts only for that chat."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import make_mocked_request
from body_stream_helpers import BodyStreamPayload
from chat_test_helpers import _make_state
from sandbox_floor_helpers import share_store, started_tier

from kiro_crew import chat_sandbox_floor, sandbox
from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
from kiro_crew.config import KiroCrewConfig
from kiro_crew.shared_crew.host_hooks import ensure_slot_recorded

APP = "slot-probe"
KEY = f"{APP}-job-1"
SESSION = f"dashboard:{KEY}"


@pytest.mark.asyncio
async def test_a_chat_opened_strict_on_an_auto_gateway_runs_and_reports_strict(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    state.sessions._cfg = KiroCrewConfig()
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr(sandbox, "enclosing_sandbox_tier", lambda: None)
    monkeypatch.setattr(sandbox, "_backend", "namespace")
    monkeypatch.setattr(sandbox, "detect_backend", lambda **kw: "namespace")
    sdk = ChatSlotSDK(APP)

    slot, created = await sdk.open(state, KEY, sandbox="strict")

    assert created
    assert slot.sandbox_floor == "strict"
    assert chat_sandbox_floor.session_tier("auto", SESSION) == "strict"
    await asyncio.to_thread(sandbox.applied_sandbox_state, "strict")
    status = sdk.status(state, KEY)
    assert status is not None
    assert (status["sandbox_floor"], status["sandbox_level"]) == ("strict", "strict")
    assert await ensure_slot_recorded(state, slot, extra={"app": APP})
    meta = await asyncio.to_thread(state.conversation_log.get_metadata, SESSION)
    assert meta["sandbox_floor"] == "strict"
    assert meta["app"] == APP


@pytest.mark.asyncio
async def test_floor_is_saved_before_it_is_published_and_never_lowered(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    sdk = ChatSlotSDK(APP)
    slot, _ = await sdk.open(state, KEY)
    assert await ensure_slot_recorded(state, slot, extra={"app": APP})
    write = state.conversation_log.update_metadata_if
    writes = []

    def persist(*args, **kwargs):
        writes.append(slot.sandbox_floor)
        assert slot.sandbox_floor == chat_sandbox_floor.floor_for(SESSION)
        return write(*args, **kwargs)

    monkeypatch.setattr(state.conversation_log, "update_metadata_if", persist)
    await sdk.open(state, KEY, sandbox="cc")
    await sdk.open(state, KEY, sandbox="strict")
    await sdk.open(state, KEY, sandbox="cc")

    assert writes == ["", "cc", "strict"]
    assert slot.sandbox_floor == chat_sandbox_floor.floor_for(SESSION) == "strict"
    meta = await asyncio.to_thread(state.conversation_log.get_metadata, SESSION)
    assert meta["sandbox_floor"] == "strict"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["refused", "raised"])
async def test_a_failed_floor_write_leaves_the_previous_floor_unpublished(
    tmp_path, monkeypatch, failure
):
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    sdk = ChatSlotSDK(APP)
    slot, _ = await sdk.open(state, KEY)
    assert await ensure_slot_recorded(state, slot, extra={"app": APP})

    def fail(*args, **kwargs):
        if failure == "raised":
            raise OSError("store unavailable")
        return False

    monkeypatch.setattr(state.conversation_log, "update_metadata_if", fail)
    with pytest.raises(OSError):
        await sdk.open(state, KEY, sandbox="strict")
    assert slot.sandbox_floor == ""
    assert chat_sandbox_floor.floor_for(SESSION) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("line_state", ["corrupt", "transient", "absent"])
async def test_a_live_floor_write_requires_a_readable_line(tmp_path, monkeypatch, line_state):
    from kiro_crew.execution_context import _unreadable_reason_for
    from kiro_crew.history_projection_reads import TranscriptReadProjection

    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _live_state(tmp_path)
    share_store(monkeypatch, state)
    slot = state.get_or_create_slot(name=KEY, app=APP)
    log = state.conversation_log
    if line_state == "absent":
        await ChatSlotSDK(APP).open(state, KEY, sandbox="standard")
        assert slot.sandbox_floor == chat_sandbox_floor.floor_for(SESSION) == "standard"
        assert not await asyncio.to_thread(log.has_log, SESSION)
        return

    await _save(state, app=APP, sandbox_floor="strict")
    path = log._path(SESSION)
    if line_state == "corrupt":
        await asyncio.to_thread(path.write_bytes, b"{not json\n")
    else:
        monkeypatch.setattr(
            TranscriptReadProjection, "_read_metadata_state", lambda self, key: ({}, "transient")
        )
    before = await asyncio.to_thread(path.read_bytes)
    assert slot.sandbox_floor == chat_sandbox_floor.floor_for(SESSION) == ""

    with pytest.raises(OSError) as refused:
        await ChatSlotSDK(APP).open(state, KEY, sandbox="standard")

    assert str(refused.value) == _unreadable_reason_for(line_state)
    assert await asyncio.to_thread(path.read_bytes) == before
    assert slot.sandbox_floor == chat_sandbox_floor.floor_for(SESSION) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", ["default", "session", "member", "crew"])
async def test_prelaunch_status_uses_the_factory_harness_floor(tmp_path, monkeypatch, selection):
    from kiro_crew import members
    from kiro_crew.config.loader import KiroCrewAgentConfig

    def probe(**kwargs):
        sandbox._backend = "namespace"
        return "namespace"

    _host(monkeypatch, probe)
    state = _live_state(tmp_path)
    cfg = KiroCrewConfig()
    cfg.agent.sandbox = "auto"
    cfg.agent.acp_backend = "codex" if selection == "default" else "claude"
    cfg.agent.harness_sandbox = {"codex": "strict"}
    if selection == "session":
        members.note_session_backend_pick(SESSION, "codex")
    elif selection in {"member", "crew"}:
        member_id = "floor-0123456789ab"
        members.note_crewmate_worker_session(SESSION, member_id)
        cfg.agent.member_acp_backend = "codex" if selection == "member" else "kas"
        cfg.agents["floor"] = KiroCrewAgentConfig(
            member_id=member_id, acp_backend="codex" if selection == "crew" else ""
        )
    state.sessions._cfg = cfg
    sdk = ChatSlotSDK(APP)

    await sdk.open(state, KEY, sandbox="standard")
    provider = await asyncio.to_thread(
        cfg.create_provider_factory(),
        session_key=SESSION,
        backend_override=members.session_backend_pick(SESSION),
    )

    def no_io(*args, **kwargs):
        raise AssertionError("status must not load config or probe")

    assert provider.client.backend == "codex"
    with monkeypatch.context() as display:
        display.setattr(KiroCrewConfig, "load", no_io)
        display.setattr(sandbox, "detect_backend", no_io)
        assert sdk.status(state, KEY)["sandbox_level"] == provider.sandbox_mode == "strict"
        cfg.agent.harness_sandbox = {}
        assert sdk.status(state, KEY)["sandbox_level"] == ""  # standard is not resolved yet
        state.sessions.get_provider.return_value = provider
        assert sdk.status(state, KEY)["sandbox_level"] == "strict"  # live spawn does not loosen
        state.sessions.get_provider.return_value = None
        cfg.agent.sandbox = "strict"
        assert sdk.status(state, KEY)["sandbox_level"] == "strict"
        state.sessions._cfg = None
        assert sdk.status(state, KEY)["sandbox_level"] == ""


@pytest.mark.asyncio
async def test_cancellation_does_not_strand_a_committed_floor(tmp_path, monkeypatch):
    import threading

    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    sdk = ChatSlotSDK(APP)
    slot, _ = await sdk.open(state, KEY)
    assert await ensure_slot_recorded(state, slot, extra={"app": APP})
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    write = state.conversation_log.update_metadata_if

    def persist(*args, **kwargs):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(30), "the test did not release its writer"
        return write(*args, **kwargs)

    monkeypatch.setattr(state.conversation_log, "update_metadata_if", persist)
    task = asyncio.create_task(sdk.open(state, KEY, sandbox="strict"))
    try:
        await asyncio.wait_for(started.wait(), 30)
        task.cancel()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 30)
    assert slot.sandbox_floor == chat_sandbox_floor.floor_for(SESSION) == "strict"


@pytest.mark.asyncio
async def test_cold_open_without_sandbox_keeps_the_archived_floor(tmp_path):
    state = _make_state(tmp_path)
    await asyncio.to_thread(
        state.conversation_log.update_metadata,
        SESSION,
        {"_type": "metadata", "app": APP, "sandbox_floor": "strict", "closed": True},
    )
    slot, created = await ChatSlotSDK(APP).open(state, KEY)

    assert created
    assert slot.sandbox_floor == "strict"
    assert chat_sandbox_floor.session_tier("auto", SESSION) == "strict"


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", [False, True])
@pytest.mark.parametrize("delete_key", [SESSION, f"dashboard_{KEY}"])
async def test_permanent_delete_retires_only_the_deleted_chats_floor(
    tmp_path, monkeypatch, replacement, delete_key
):
    from kiro_crew.dashboard.handlers.sessions_parts.delete_claim import (
        _capture_history_delete_claim,
    )
    from kiro_crew.dashboard.handlers.sessions_parts.slot_teardown import (
        _remove_slot_for_history_key,
    )

    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    state.sessions.session_keys.return_value = set()
    await asyncio.to_thread(
        state.conversation_log.update_metadata,
        SESSION,
        {"_type": "metadata", "app": APP, "sandbox_floor": "strict", "closed": True},
    )
    chat_sandbox_floor.note_floor(SESSION, "strict")
    claim = _capture_history_delete_claim(state, delete_key)
    assert await asyncio.to_thread(state.conversation_log.delete_session, delete_key)
    if replacement:
        await ChatSlotSDK(APP).open(state, KEY, sandbox="strict")

    await _remove_slot_for_history_key(state, delete_key, delete_claim=claim)
    assert chat_sandbox_floor.floor_for(SESSION) == ("strict" if replacement else "")
    slot, _ = await ChatSlotSDK(APP).open(state, KEY)
    assert slot.sandbox_floor == ("strict" if replacement else "")


async def _create(state, monkeypatch, body):
    """``POST /api/chat/slots`` with *body*, with no session started."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import chat_handlers

    cfg = KiroCrewConfig()
    cfg.agent.sandbox = "auto"
    monkeypatch.setattr(chat_handlers, "KiroCrewConfig", SimpleNamespace(load=lambda: cfg))
    monkeypatch.setattr(chat_handlers, "schedule_eager_spawn", lambda *a, **kw: None)
    raw = json.dumps(body).encode()
    request = make_mocked_request(
        "POST",
        "/api/chat/slots",
        headers={"Content-Type": "application/json", "Content-Length": str(len(raw))},
        payload=BodyStreamPayload(raw),
    )
    request.app["state"] = state
    return await chat_handlers.api_chat_slot_create(request)


@pytest.mark.asyncio
async def test_round_two_newborn_floor_needs_no_extra_write(tmp_path, monkeypatch):

    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    write = state.conversation_log.update_metadata_if

    def unavailable(*a, **kw):
        raise OSError("no first write yet")

    monkeypatch.setattr(state.conversation_log, "update_metadata_if", unavailable)
    slot, created = await ChatSlotSDK(APP).open(state, KEY, sandbox="strict")
    assert created and slot.sandbox_floor == "strict"
    assert chat_sandbox_floor.floor_for(SESSION) == "strict"
    assert not await asyncio.to_thread(state.conversation_log.has_log, SESSION)
    monkeypatch.setattr(state.conversation_log, "update_metadata_if", write)
    assert await ensure_slot_recorded(state, slot, extra={"app": APP})
    meta = await asyncio.to_thread(state.conversation_log.get_metadata, SESSION)
    assert meta["sandbox_floor"] == "strict"


@pytest.mark.asyncio
@pytest.mark.parametrize("full", [False, True], ids=["merge", "full"])
async def test_round_two_concurrent_save_keeps_the_committed_floor(tmp_path, monkeypatch, full):
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    sdk = ChatSlotSDK(APP)
    slot, _ = await sdk.open(state, KEY, sandbox="cc")
    assert await ensure_slot_recorded(state, slot, extra={"app": APP})
    if full:
        slot.append("user", "saved row")
    write = state.conversation_log.update_metadata_if
    saved = []

    def interleave(*args, **kwargs):
        result = write(*args, **kwargs)
        if result and not saved:
            saved.append(True)
            assert slot.sandbox_floor == "cc"
            slot.pinned = True
            assert _save_slot_to_history(state, slot, force=True)
        return result

    monkeypatch.setattr(state.conversation_log, "update_metadata_if", interleave)
    await sdk.open(state, KEY, sandbox="strict")
    meta = await asyncio.to_thread(state.conversation_log.get_metadata, SESSION)
    assert saved == [True]
    assert meta["pinned"] and meta["sandbox_floor"] == "strict"


def test_round_two_unconfined_status_reports_off(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    state.sessions._cfg = KiroCrewConfig()
    slot = state.get_or_create_slot(name=KEY, app=APP)
    slot.sandbox_floor = "strict"
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr(sandbox, "enclosing_sandbox_tier", lambda: None)
    monkeypatch.setattr(sandbox, "_backend", "none")
    monkeypatch.setattr(sandbox, "detect_backend", lambda **kw: "none")
    monkeypatch.setattr(sandbox, "_allow_unsandboxed_exec", lambda: True)
    assert sandbox.applied_sandbox_state("strict")["state"] == "unenforced"
    assert ChatSlotSDK(APP).status(state, KEY)["sandbox_level"] == "off"


@pytest.mark.asyncio
async def test_status_does_not_probe_a_cold_backend(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    state.sessions._cfg = KiroCrewConfig()
    slot = state.get_or_create_slot(name=KEY, app=APP)
    slot.sandbox_floor = "strict"
    calls = []

    def forbidden_probe(*args, **kwargs):
        calls.append(True)
        raise AssertionError("status must not run the host probe")

    monkeypatch.setattr(sandbox, "_backend", None)
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr(sandbox, "enclosing_sandbox_tier", lambda: None)
    monkeypatch.setattr(sandbox, "detect_backend", forbidden_probe)
    status = ChatSlotSDK(APP).status(state, KEY)
    assert status["sandbox_level"] == ""
    assert calls == []


@pytest.mark.asyncio
async def test_failed_cold_raise_keeps_the_already_saved_floor(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    await asyncio.to_thread(
        state.conversation_log.update_metadata,
        SESSION,
        {"app": APP, "sandbox_floor": "strict"},
    )

    def cannot_write(*args, **kwargs):
        raise OSError("record is read-only")

    monkeypatch.setattr(state.conversation_log, "update_metadata_if", cannot_write)
    sdk = ChatSlotSDK(APP)
    with pytest.raises(OSError):
        await sdk.open(state, KEY)
    slot = sdk.get(state, KEY)
    assert slot.sandbox_floor == "strict"
    assert chat_sandbox_floor.session_tier("auto", SESSION) == "strict"


def _host(monkeypatch, probe):
    """An ``auto`` gateway on a host whose verdict is not cached yet."""
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr(sandbox, "enclosing_sandbox_tier", lambda: None)
    monkeypatch.setattr(sandbox, "_backend", None)
    monkeypatch.setattr(sandbox, "detect_backend", probe)


def _live_state(tmp_path):
    state = _make_state(tmp_path)
    state.sessions._cfg = KiroCrewConfig()
    state.sessions.get_provider.return_value = None
    state.sessions.session_keys.return_value = set()
    return state


async def _save(state, **meta):
    await asyncio.to_thread(
        state.conversation_log.update_metadata, SESSION, {"_type": "metadata", **meta}
    )


async def _mint(path, state, monkeypatch):
    """Mint ``KEY`` through *path*; its slot, or the refusal it answered with."""
    if path == "create":
        response = await _create(state, monkeypatch, {"name": KEY})
        return state.get_slot(KEY) or response
    if path == "worker":
        from kiro_crew.apps.worker_slots import acquire_worker_slot

        project = str(state.conversation_log._dir)
        return (await acquire_worker_slot(state, APP, KEY, project=project)).slot
    if path == "sdk":
        return (await ChatSlotSDK(APP).open(state, KEY))[0]
    from aiohttp.test_utils import TestClient, TestServer
    from chat_test_helpers import _make_app

    from kiro_crew.dashboard import chat_handlers, openai_compat

    async def no_turn(*args, **kwargs):
        return None

    app = _make_app(state)
    if path == "openai":
        from aiohttp import web

        async def stop_after_the_mint(*args, **kwargs):
            raise web.HTTPConflict()

        monkeypatch.setattr(openai_compat, "rerun_signs_in_via_kiro_cli", stop_after_the_mint)
        app.router.add_post("/probe/completions", openai_compat.api_completions)
        url, body = "/probe/completions", {
            "id": KEY,
            "model": "auto",
            "messages": [{"role": "user", "content": "hello"}],
        }
    else:
        monkeypatch.setattr(chat_handlers, "_run_chat", no_turn)
        url, body = "/api/chat", {"slot": KEY, "message": "hello"}
    async with TestClient(TestServer(app)) as client:
        async with client.post(url, json=body) as response:
            text = await response.text() if response.status >= 400 else ""
            slot = state.get_slot(KEY)
            return slot or SimpleNamespace(status=response.status, text=text)


MINTS = ["create", "send", "openai", "worker", "sdk"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", MINTS)
async def test_a_name_minted_again_after_a_restart_keeps_its_saved_floor(
    tmp_path, monkeypatch, path
):
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _live_state(tmp_path)
    app = APP if path in ("worker", "sdk") else ""
    await _save(state, app=app, sandbox_floor="strict", closed=True)
    assert chat_sandbox_floor.floor_for(SESSION) == ""

    share_store(monkeypatch, state)

    slot = await _mint(path, state, monkeypatch)

    assert slot is state.get_slot(KEY)
    assert await started_tier(SESSION) == "strict"
    assert chat_sandbox_floor.slot_sandbox_status(state, slot, SESSION)["sandbox_floor"] == "strict"


@pytest.mark.asyncio
async def test_an_open_reports_the_floor_of_a_chat_a_route_reopened(tmp_path, monkeypatch):
    _host(monkeypatch, lambda **kw: "namespace")
    state = _live_state(tmp_path)
    share_store(monkeypatch, state)
    await _save(state, app=APP, sandbox_floor="strict", closed=True)
    state.get_or_create_slot(name=KEY, app=APP)
    sdk = ChatSlotSDK(APP)

    _, created = await sdk.open(state, KEY)

    assert not created
    assert sdk.status(state, KEY)["sandbox_floor"] == "strict"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", MINTS)
async def test_a_line_that_cannot_be_read_just_now_starts_nothing_and_keeps_its_floor(
    tmp_path, monkeypatch, path
):
    from kiro_crew.history import METADATA_LINE_TRANSIENT
    from kiro_crew.history_projection_reads import TranscriptReadProjection

    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _live_state(tmp_path)
    share_store(monkeypatch, state)
    await _save(state, app=APP if path in ("worker", "sdk") else "", sandbox_floor="strict")
    with monkeypatch.context() as unread:
        unread.setattr(
            TranscriptReadProjection,
            "_read_metadata_state",
            lambda self, key: ({}, METADATA_LINE_TRANSIENT),
        )
        if path == "sdk":
            with pytest.raises(OSError):
                await _mint(path, state, monkeypatch)
            assert state.get_slot(KEY) is None
        else:
            assert await _mint(path, state, monkeypatch) is state.get_slot(KEY)
        with pytest.raises(ValueError, match="session record is unreadable"):
            await started_tier(SESSION)

    assert await started_tier(SESSION) == "strict"


@pytest.mark.asyncio
async def test_a_damaged_line_refuses_its_apps_open(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _live_state(tmp_path)
    await _save(state, app=APP)
    path = state.conversation_log._path(SESSION)
    await asyncio.to_thread(path.write_bytes, b"{not json\n")

    with pytest.raises(OSError, match="its first line is damaged"):
        await ChatSlotSDK(APP).open(state, KEY, sandbox="strict")

    assert state.get_slot(KEY) is None
    assert await asyncio.to_thread(path.read_bytes) == b"{not json\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", MINTS)
async def test_an_ordinary_new_chat_has_no_floor(tmp_path, monkeypatch, path):
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _live_state(tmp_path)
    share_store(monkeypatch, state)
    slot = await _mint(path, state, monkeypatch)
    assert getattr(slot, "sandbox_floor", slot) == ""
    assert await started_tier(SESSION) == "auto"


@pytest.mark.asyncio
async def test_the_create_route_takes_no_floor(tmp_path, monkeypatch):
    state = _live_state(tmp_path)
    response = await _create(state, monkeypatch, {"name": KEY, "sandbox": "strict"})
    assert response.status == 200, response.text
    assert state.get_slot(KEY).sandbox_floor == ""
    assert "sandbox_floor" not in json.loads(response.text)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", MINTS)
@pytest.mark.parametrize("live", [False, True], ids=["ended", "runtime-live"])
async def test_a_chat_closed_unsaved_leaves_no_floor_to_the_next_of_its_name(
    tmp_path, monkeypatch, path, live
):
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _live_state(tmp_path)
    await ChatSlotSDK(APP).open(state, KEY, sandbox="strict")
    del state._slots[KEY]
    if live:
        state.sessions.session_keys.return_value = {SESSION}
    assert chat_sandbox_floor.floor_for(SESSION) == "strict"

    await _mint(path, state, monkeypatch)

    assert chat_sandbox_floor.floor_for(SESSION) == ("strict" if live else "")


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", [None, "strict"])
@pytest.mark.parametrize("chat", ["new", "cold", "live"])
async def test_every_open_of_a_floored_chat_resolves_its_level_off_the_loop(
    tmp_path, monkeypatch, chat, asked
):
    import threading

    probed = []

    def probe(**kwargs):
        probed.append(threading.current_thread() is threading.main_thread())
        sandbox._backend = "namespace"  # what the real probe publishes
        return "namespace"

    _host(monkeypatch, probe)
    state = _live_state(tmp_path)
    sdk = ChatSlotSDK(APP)
    if chat == "cold":
        await _save(state, app=APP, sandbox_floor="strict", closed=True)
    elif chat == "live":
        chat_sandbox_floor.stamp_newborn(state.get_or_create_slot(name=KEY, app=APP), "strict")

    await sdk.open(state, KEY, sandbox=asked)

    status = sdk.status(state, KEY)
    if chat == "new" and asked is None:
        assert (status["sandbox_floor"], probed) == ("", [])
        return
    assert (status["sandbox_floor"], status["sandbox_level"]) == ("strict", "strict")
    assert probed and not any(probed)


@pytest.mark.asyncio
@pytest.mark.parametrize("chat", ["new", "cold"])
async def test_a_failed_host_probe_does_not_fail_the_open(tmp_path, monkeypatch, chat):
    def broken(**kwargs):
        raise RuntimeError("probe failed")

    _host(monkeypatch, broken)
    state = _live_state(tmp_path)
    if chat == "cold":
        await _save(state, app=APP, sandbox_floor="strict", closed=True)
    sdk = ChatSlotSDK(APP)
    slot, created = await sdk.open(state, KEY, sandbox="strict")
    assert created and slot.sandbox_floor == "strict"
    assert sdk.status(state, KEY)["sandbox_level"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("full", [False, True], ids=["merge", "full"])
async def test_a_save_of_a_slot_with_no_floor_keeps_the_saved_one(tmp_path, monkeypatch, full):
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _live_state(tmp_path)
    await _save(state, app=APP, sandbox_floor="strict", closed=True)
    slot = state.get_or_create_slot(name=KEY, app=APP)
    assert chat_sandbox_floor.slot_floor(slot) == ""
    slot.pinned = True
    if full:
        slot.append("user", "a row")

    assert await asyncio.to_thread(_save_slot_to_history, state, slot, force=True)

    meta = await asyncio.to_thread(state.conversation_log.get_metadata, SESSION)
    assert meta["pinned"] and meta["sandbox_floor"] == "strict"

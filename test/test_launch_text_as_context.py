"""Launch text written by software, not typed by the person, goes out as context.

A send to ``POST /api/chat`` whose body carries ``launch_origin: "software"`` says
the person did not type its text. Its turn goes out as injected context, so a
readable picture the text names stays a path instead of becoming an image block:
started at once, queued behind a running turn, held, steered and requeued as its
own turn, or taken by the member chat's responsive path. Every row the send writes
keeps the mark, so a regenerate of its answer is context too, and a queued launch
never shares a merged turn with the person's own queued words. Text naming an MCP
server is not handed to its sign-in trigger either. The field can only take
authorship away: a send without it keeps the person's picture, and any other
value is refused before anything is written.

The turn tests drive the real ``POST /api/chat`` handler into the real ``_run_chat``
or the real queue drain, with a client faked at ``stream``, and run the real prompt
builder over the text the turn sent.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import steer_requeue_helpers
from aiohttp.test_utils import TestClient, TestServer
from chat_runner_coverage_helpers import _async_iter, _quiet_sel, _runner_state, _set_stream
from chat_test_helpers import _make_app, _make_state
from steer_requeue_helpers import _running_slot
from test_card_reply_prompt_pictures import _reply
from test_gateway_prompt_pictures import (
    _blocks,
    _context_builder,
    _drain,
    _drained_user_row_marked,
    _picture,
    _sent,
    _sent_as_text,
)

from kiro_crew import context as context_module
from kiro_crew import reply_language
from kiro_crew.acp.prompt_blocks import build_prompt_blocks
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.context_assembly.sections import _auto_language_rule
from kiro_crew.dashboard import chat_handlers, chat_runner
from kiro_crew.dashboard.chat_utils_injected_rows import _dequeue_next_message
from kiro_crew.prompt_segments import SOURCE_INJECTED, SOURCE_USER, segments_of
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# The shared fixture, bound here by name so pytest registers it for this module.
_patch_sel = steer_requeue_helpers._patch_sel

#: The queue entry's and row's meta key, spelled out: the durable queue file keeps it.
_MARK = "textInjected"
_SLOT = "chat-0"


def _launch_chat(tmp_path: Any, monkeypatch: Any) -> tuple[Any, Any, Any]:
    """A dashboard state with a real runner, its faked client and an idle chat."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state, client = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    state.notify = MagicMock()
    slot = state.get_or_create_slot(_SLOT)
    # Titled and tagged, so the send starts no background title or tag work.
    slot._titled = True
    slot._auto_tagged = True
    # An empty reply would otherwise be retried as a turn of its own.
    slot._empty_response_retries = 2
    _set_stream(client, [])
    return state, client, slot


def _responsive_member_chat(tmp_path: Any, monkeypatch: Any) -> tuple[Any, Any, Any]:
    """A member chat whose responsive sends run through the real queue drain."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state, client = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    client.pending_oauth_requests = MagicMock(return_value=[])
    client.set_mcp_report_changed_hook = MagicMock()
    client.set_mcp_consent_hook = MagicMock()
    client.note_user_message = MagicMock()
    state.notify = MagicMock()
    state.owner_id = ""
    slot = state.get_or_create_slot("member-default", agent="default", mode="member")
    slot._titled = True
    slot._auto_tagged = True
    slot._empty_response_retries = 2
    cfg = KiroCrewConfig()
    cfg.agents = {"default": KiroCrewAgentConfig()}
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: cfg)
    binding = {"member": "default", "slot_key": slot.key, "memory_store": ""}
    monkeypatch.setattr(chat_handlers.members_mod, "read_dm_binding_for_slot", lambda key: binding)
    monkeypatch.setattr("kiro_crew.dashboard.chat_delivery.start_queue_persist", lambda *a: None)

    def _stream(*_args: Any, **_kwargs: Any) -> Any:
        return _async_iter(_reply("Done."))

    client.stream = MagicMock(side_effect=_stream)
    client.stream_command = MagicMock(side_effect=_stream)
    return state, client, slot


async def _post(state: Any, body: dict, *, settle: Any = None) -> tuple[int, dict]:
    """POST *body* to the real handler; await *settle* while the server is up."""
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat?ws=1", json={"slot": _SLOT, **body})
        payload = await resp.json()
        if settle is not None:
            await settle()
        return resp.status, payload


async def _drain_responsive_queue(state: Any, slot: Any) -> None:
    """Drain the two responsive sends used by the mixed-origin regression."""
    slot._turn_admission_reserved = False
    for _ in range(2):
        if slot.task is not None and not slot.task.done():
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)
        elif slot._queue:
            await _drain(state, slot)
        else:
            break
    assert slot._queue == []
    if slot.task is not None and not slot.task.done():
        await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)


def _user_rows(slot: Any) -> list[dict]:
    return [m for m in slot.messages if m.get("role") == "user"]


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("busy", [False, True], ids=["started", "queued"])
@pytest.mark.asyncio
async def test_launch_text_names_its_picture_as_a_path(tmp_path, monkeypatch, busy):
    shot = _picture(tmp_path)
    state, client, slot = _launch_chat(tmp_path, monkeypatch)
    slot._turn_admission_reserved = busy

    async def _settle() -> None:
        if busy:
            [entry] = slot._queue
            assert (entry.get("meta") or {}).get(_MARK) is True
            slot._turn_admission_reserved = False
            await _drain(state, slot)
        else:
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    with (
        _quiet_sel(),
        patch.object(chat_handlers, "sel", return_value=MagicMock()),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        status, payload = await _post(
            state,
            {
                "message": f"The plan is drawn in {shot.as_posix()} now.",
                "launch_origin": "software",
            },
            settle=_settle,
        )

    assert status in (200, 202), payload
    [prompt] = _sent(client)
    _sent_as_text(prompt, shot)
    # Its row keeps the mark, which a regenerate of the answer reads.
    assert _drained_user_row_marked(slot) is True


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("busy", [False, True], ids=["started", "queued"])
@pytest.mark.asyncio
async def test_typed_text_keeps_its_picture(tmp_path, monkeypatch, busy):
    """The control: the same send without the field is the person's, and attaches."""
    shot = _picture(tmp_path)
    state, client, slot = _launch_chat(tmp_path, monkeypatch)
    slot._turn_admission_reserved = busy

    async def _settle() -> None:
        if busy:
            [entry] = slot._queue
            assert _MARK not in (entry.get("meta") or {})
            slot._turn_admission_reserved = False
            await _drain(state, slot)
        else:
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    with (
        _quiet_sel(),
        patch.object(chat_handlers, "sel", return_value=MagicMock()),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        status, payload = await _post(
            state, {"message": f"The plan is drawn in {shot.as_posix()} now."}, settle=_settle
        )

    assert status in (200, 202), payload
    [prompt] = _sent(client)
    assert _blocks(prompt) == ["text", "image"]
    assert _drained_user_row_marked(slot) is False


async def _started_prompt(root: Any, monkeypatch: Any, body: dict) -> str:
    """The prompt the backend received for *body*, sent to an idle chat of its own."""
    root.mkdir()
    state, client, slot = _launch_chat(root, monkeypatch)

    async def _settle() -> None:
        await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    with (
        _quiet_sel(),
        patch.object(chat_handlers, "sel", return_value=MagicMock()),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        status, payload = await _post(state, body, settle=_settle)

    assert status in (200, 202), payload
    [prompt] = _sent(client)
    return prompt


@pytest.mark.usefixtures("close_skills_loaders", "ample_host_resources")
@pytest.mark.asyncio
async def test_launch_text_without_a_picture_reaches_the_model_as_typed_text_does(
    tmp_path, monkeypatch, manual_clock
):
    """Text that names no picture reaches the model as the same prompt whoever wrote
    it. Only the prompt's provenance differs, which the gateway's own readers act on, and
    the reply-language line: words the person did not type may not start it from English,
    since a launch may be in another language than the chat.

    Both sends read one instant for the context's ``[CURRENT DATE]`` line, which
    carries minutes, and an ample host, so no ``[RESOURCES]`` line can appear in only
    one of them."""
    manual_clock.install(monkeypatch, context_module, time=False, datetime=True)
    text = "Draft the release notes from the merged changes."

    launch = await _started_prompt(
        tmp_path / "launch", monkeypatch, {"message": text, "launch_origin": "software"}
    )
    typed = await _started_prompt(tmp_path / "typed", monkeypatch, {"message": text})

    own, follow = (
        _auto_language_rule(code)
        for code in (reply_language.OWN_REQUEST, reply_language.FOLLOW_USER)
    )
    [block], [typed_block] = build_prompt_blocks(launch), build_prompt_blocks(typed)
    assert (block["text"].count(follow), typed_block["text"].count(own)) == (1, 1)
    assert block == {**typed_block, "text": typed_block["text"].replace(own, follow)}
    assert block["type"] == "text"
    assert text in block["text"]
    # The launch is context throughout; the typed text is the person's own segment.
    assert [segment.source for segment in segments_of(launch)] == [SOURCE_INJECTED]
    assert (SOURCE_USER, text) in segments_of(typed)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("busy", [False, True], ids=["started", "queued"])
@pytest.mark.parametrize("launch", [True, False], ids=["launch", "typed"])
@pytest.mark.asyncio
async def test_launch_text_naming_an_mcp_server_starts_no_sign_in(
    tmp_path, monkeypatch, launch, busy
):
    """A KAS session offers an unsigned MCP server's sign-in when the person's own
    message names it, which the runner hands over through ``note_user_message``.
    Launch text naming a server hands nothing over; the typed control does."""
    state, client, slot = _launch_chat(tmp_path, monkeypatch)
    client.note_user_message = MagicMock()
    slot._turn_admission_reserved = busy
    text = "Sign in to Notion, then pull the release checklist."

    async def _settle() -> None:
        if busy:
            slot._turn_admission_reserved = False
            await _drain(state, slot)
        else:
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    with (
        _quiet_sel(),
        patch.object(chat_handlers, "sel", return_value=MagicMock()),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        status, payload = await _post(
            state,
            {"message": text, **({"launch_origin": "software"} if launch else {})},
            settle=_settle,
        )

    assert status in (200, 202), payload
    # The turn ran.
    assert len(_sent(client)) == 1
    handed = [call.args[0] for call in client.note_user_message.call_args_list]
    assert handed == ([] if launch else [text])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value", ["person", "", "Software", 1, True, ["software"], {"origin": "software"}]
)
@pytest.mark.parametrize("target", ["new", "idle", "busy"])
async def test_an_unknown_launch_origin_is_refused_before_anything_is_written(
    tmp_path, monkeypatch, value, target
):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    received: list[str] = []

    async def run_chat(_state, _slot, message, **_kwargs):
        received.append(message)

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", run_chat)
    slot_name = "never-made" if target == "new" else _SLOT
    if target != "new":
        slot = state.get_or_create_slot(_SLOT)
        if target == "busy":
            slot._turn_admission_reserved = True

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/chat?ws=1",
            json={"slot": slot_name, "message": "Look at /tmp/shot.png", "launch_origin": value},
        )
        payload = await resp.json()

    assert resp.status == 400
    assert payload == {"error": 'launch_origin must be "software"', "code": "invalid_launch_origin"}
    assert received == []
    if target == "new":
        assert "never-made" not in state._slots
    else:
        assert slot.messages == []
        assert slot._queue == []
        assert slot.task is None


@pytest.mark.asyncio
@pytest.mark.parametrize("launch", [True, False], ids=["launch", "typed"])
async def test_a_held_launch_keeps_the_mark_on_its_entry(tmp_path, monkeypatch, launch):
    """A send held on an idle chat (here a pending conversation discard) waits in
    the queue; the drain reads the mark off that entry."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = state.get_or_create_slot(_SLOT)

    with (
        patch.object(chat_handlers, "sel", return_value=MagicMock()),
        patch.object(chat_handlers, "teardown_hold_active", return_value=True),
        patch.object(chat_handlers, "_arm_pending_reset_retry"),
        patch.object(chat_handlers, "_wake_pending_reset_retry"),
        patch.object(chat_runner, "_drain_parked_queues", new=AsyncMock()),
    ):
        status, payload = await _post(
            state,
            {
                "message": "Look at /tmp/shot.png",
                **({"launch_origin": "software"} if launch else {}),
            },
        )

    assert status == 200 and payload.get("queued") is True, payload
    [entry] = slot._queue
    assert ((entry.get("meta") or {}).get(_MARK) is True) is launch


def _steer_client(on_steer: Any) -> MagicMock:
    client = MagicMock()
    client.supports_steer = True
    client.steer = on_steer
    return client


@pytest.mark.asyncio
async def test_a_launch_steer_the_turn_ends_before_taking_is_requeued_with_the_mark(
    tmp_path, monkeypatch, _patch_sel
):
    """The turn ends while the steer is written, so its teardown requeues it as a
    turn of its own; that entry keeps the mark."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = _running_slot(state, _SLOT)

    async def _steer(_message: str, **_kwargs: Any) -> bool:
        from kiro_crew.dashboard.chat_runner import _requeue_unconsumed_steers

        _requeue_unconsumed_steers(state, slot)
        return True

    slot._acp_client = _steer_client(_steer)

    status, payload = await _post(
        state, {"message": "Look at /tmp/shot.png", "steer": True, "launch_origin": "software"}
    )

    assert status == 200 and payload.get("queued") is True, payload
    [entry] = slot._queue
    assert (entry.get("meta") or {}).get(_MARK) is True


@pytest.mark.asyncio
async def test_a_launch_steer_the_turn_takes_keeps_the_mark_on_its_row(
    tmp_path, monkeypatch, _patch_sel
):
    """A steer reaches the running turn as text alone; its row keeps the mark, so a
    regenerate that re-runs it sends it as context."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = _running_slot(state, _SLOT)
    slot._acp_client = _steer_client(AsyncMock(return_value=True))

    status, payload = await _post(
        state, {"message": "Look at /tmp/shot.png", "steer": True, "launch_origin": "software"}
    )

    assert status == 200 and payload.get("steered") is True, payload
    [row] = _user_rows(slot)
    assert row["meta"].get(_MARK) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("launch", [True, False], ids=["launch", "typed"])
async def test_a_launch_steer_reaches_the_running_turn_as_a_typed_steer_does(
    tmp_path, monkeypatch, _patch_sel, launch
):
    """The running turn gets the same ``steer`` call either way: the text alone, with
    no ``origin``, so the backend frames it as it frames the typed steer. Only the
    row the gateway writes differs, by the mark."""
    shot = _picture(tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = _running_slot(state, _SLOT)
    steer = AsyncMock(return_value=True)
    slot._acp_client = _steer_client(steer)
    text = f"The plan is drawn in {shot.as_posix()} now."

    status, payload = await _post(
        state,
        {"message": text, "steer": True, **({"launch_origin": "software"} if launch else {})},
    )

    assert status == 200 and payload.get("steered") is True, payload
    steer.assert_awaited_once_with(text)
    [row] = _user_rows(slot)
    assert (row["meta"].get(_MARK) is True) is launch


def _take_back_client() -> MagicMock:
    """A live client that takes a steer and can take one back."""
    client = MagicMock()
    client.supports_steer = True
    client.supports_steer_retract = True
    client.steer = AsyncMock(return_value=True)
    client.clear_pending_steers = AsyncMock(return_value=True)
    return client


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("launch", [True, False], ids=["launch", "typed"])
@pytest.mark.asyncio
async def test_a_steer_taken_back_to_the_queue_keeps_whose_text_it_is(
    tmp_path, monkeypatch, launch
):
    """The person takes a steer back with Queue instead before the turn reads it, and
    it drains as a turn of its own: a launch's picture stays a path, and a typed
    steer's picture attaches."""
    from kiro_crew.dashboard import steer_retract

    shot = _picture(tmp_path)
    state, client, slot = _launch_chat(tmp_path, monkeypatch)
    # Mid-turn, on a harness that can take a steer back.
    slot.task = MagicMock(done=MagicMock(return_value=False))
    slot._acp_client = _take_back_client()
    text = f"The plan is drawn in {shot.as_posix()} now."
    app = _make_app(state)
    app.router.add_post(
        "/api/chat/slots/{slot}/steers/{mid}/retract", chat_handlers.api_chat_slot_steer_retract
    )

    with patch.object(chat_handlers, "sel", return_value=MagicMock()):
        async with TestClient(TestServer(app)) as http:
            resp = await http.post(
                "/api/chat?ws=1",
                json={
                    "slot": _SLOT,
                    "message": text,
                    "steer": True,
                    **({"launch_origin": "software"} if launch else {}),
                },
            )
            assert resp.status == 200 and (await resp.json()).get("steered") is True
            [row] = _user_rows(slot)
            resp = await http.post(
                f"/api/chat/slots/{_SLOT}/steers/{row['meta']['mid']}/retract",
                json={"action": "queue"},
            )
            assert resp.status == 202, await resp.text()
        # The harness reports the steer dropped, so the take-back queues it.
        await steer_retract.on_dropped(state, slot)

    [entry] = slot._queue
    assert entry["content"] == text
    assert ((entry.get("meta") or {}).get(_MARK) is True) is launch
    # The turn ended, so the entry drains as a turn of its own.
    slot.task = None
    slot._acp_client = None
    with (
        _quiet_sel(),
        patch.object(chat_handlers, "sel", return_value=MagicMock()),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await _drain(state, slot)

    [prompt] = _sent(client)
    if launch:
        _sent_as_text(prompt, shot)
    else:
        assert _blocks(prompt) == ["text", "image"]


@pytest.mark.asyncio
@pytest.mark.parametrize("launch", [True, False], ids=["launch", "typed"])
async def test_a_responsive_member_send_keeps_the_mark_on_its_entry(tmp_path, monkeypatch, launch):
    """The owner's send into a member chat takes the responsive path, which queues
    the text and starts its turn from the queue."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.owner_id = ""
    slot = state.get_or_create_slot("member-default", agent="default", mode="member")
    slot._titled = True
    cfg = KiroCrewConfig()
    cfg.agents = {"default": KiroCrewAgentConfig()}
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: cfg)
    binding = {"member": "default", "slot_key": slot.key, "memory_store": ""}
    monkeypatch.setattr(chat_handlers.members_mod, "read_dm_binding_for_slot", lambda key: binding)
    monkeypatch.setattr("kiro_crew.dashboard.chat_delivery.start_queue_persist", lambda *a: None)

    with (
        patch.object(chat_handlers, "sel", return_value=MagicMock()),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat?ws=1",
                json={
                    "slot": slot.key,
                    "message": "Look at /tmp/shot.png",
                    "responsive": True,
                    **({"launch_origin": "software"} if launch else {}),
                },
            )
            payload = await resp.json()

    assert resp.status == 200 and payload.get("responsive") == "queued", payload
    [entry] = slot._queue
    assert ((entry.get("meta") or {}).get(_MARK) is True) is launch


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("taken", [True, False], ids=["steered", "refused"])
@pytest.mark.parametrize("launch", [True, False], ids=["launch", "typed"])
@pytest.mark.asyncio
async def test_a_launch_steer_into_a_running_member_chat_keeps_the_mark(
    tmp_path, monkeypatch, launch, taken
):
    """A launch steered into a member chat whose turn is running, as an app page's
    ``useHostSessions().send`` with ``steer`` sends it. The turn takes the steer, or the
    harness refuses it and the member chat's responsive path queues the text as a turn
    of its own. Either way the row the send writes keeps the mark, and so does the entry
    that turn starts from."""
    state, _client, slot = _responsive_member_chat(tmp_path, monkeypatch)
    # Mid-turn, on a harness that takes the steer or refuses it.
    slot.task = MagicMock(done=MagicMock(return_value=False))
    slot._acp_client = _steer_client(AsyncMock(return_value=taken))
    slot._acp_client.awaiting_permission = False

    with patch.object(chat_handlers, "sel", return_value=MagicMock()):
        async with TestClient(TestServer(_make_app(state))) as http:
            resp = await http.post(
                "/api/chat?ws=1",
                json={
                    "slot": slot.key,
                    "message": "Look at /tmp/shot.png",
                    "steer": True,
                    **({"launch_origin": "software"} if launch else {}),
                },
            )
            payload = await resp.json()

    assert resp.status == 200, payload
    if taken:
        assert payload.get("steered") is True, payload
    else:
        # The responsive path's own receipt: the plain queue's carries no "responsive".
        assert payload.get("responsive") == "queued", payload
    # The steer's own row, or the row the responsive path writes where the text was sent.
    [row] = _user_rows(slot)
    assert (row["meta"].get(_MARK) is True) is launch
    marks = [(entry.get("meta") or {}).get(_MARK) is True for entry in slot._queue]
    assert marks == ([] if taken else [launch])


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_responsive_launch_and_typed_words_run_as_separate_turns(tmp_path, monkeypatch):
    """A launch waiting beside typed words keeps the two authorship modes apart."""
    launch_shot = _picture(tmp_path / "launch")
    typed_shot = _picture(tmp_path / "typed")
    state, client, slot = _responsive_member_chat(tmp_path, monkeypatch)
    slot._turn_admission_reserved = True

    with _quiet_sel(), patch.object(chat_handlers, "sel", return_value=MagicMock()):
        async with TestClient(TestServer(_make_app(state))) as http:
            launch = await http.post(
                "/api/chat?ws=1",
                json={
                    "slot": slot.key,
                    "message": f"The launch uses {launch_shot.as_posix()}.",
                    "steer": True,
                    "launch_origin": "software",
                },
            )
            typed = await http.post(
                "/api/chat?ws=1",
                json={
                    "slot": slot.key,
                    "message": f"My words use {typed_shot.as_posix()}.",
                    "responsive": True,
                },
            )
            assert launch.status == 200, await launch.text()
            assert typed.status == 200, await typed.text()
        await _drain_responsive_queue(state, slot)

    prompts = _sent(client)
    assert len(prompts) == 2, "the launch and the typed words went out as one merged turn"
    launch_prompt, typed_prompt = prompts
    _sent_as_text(launch_prompt, launch_shot)
    assert _blocks(typed_prompt) == ["text", "image"]


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_two_responsive_typed_sends_still_merge_into_one_turn(tmp_path, monkeypatch):
    first_shot = _picture(tmp_path / "first")
    second_shot = _picture(tmp_path / "second")
    state, client, slot = _responsive_member_chat(tmp_path, monkeypatch)
    slot._turn_admission_reserved = True

    with _quiet_sel(), patch.object(chat_handlers, "sel", return_value=MagicMock()):
        async with TestClient(TestServer(_make_app(state))) as http:
            for message in (
                f"First typed send uses {first_shot.as_posix()}.",
                f"Second typed send uses {second_shot.as_posix()}.",
            ):
                response = await http.post(
                    "/api/chat?ws=1",
                    json={"slot": slot.key, "message": message, "responsive": True},
                )
                assert response.status == 200, await response.text()
        await _drain_responsive_queue(state, slot)

    [prompt] = _sent(client)
    assert "[2 queued messages merged]" in prompt
    assert _blocks(prompt) == ["text", "image"]


def test_a_queued_launch_never_shares_a_merged_turn_with_typed_words(tmp_path, monkeypatch):
    """Merged, the launch's mark would make the person's own words context too."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(_SLOT)
    slot.queue_append("typed first", meta={}, directive_user_origin=True)
    slot.queue_append("launch second", meta={_MARK: True}, directive_user_origin=True)
    slot.queue_append("launch third", meta={_MARK: True}, directive_user_origin=True)
    slot.queue_append("typed fourth", meta={}, directive_user_origin=True)
    slot.queue_append("typed fifth", meta={}, directive_user_origin=True)

    turns = []
    while slot._queue:
        _text, consumed = _dequeue_next_message(slot, merge_enabled=True)
        turns.append([item["content"] for item in consumed])

    # The two launches still merge with each other, and the last two typed sends do too.
    assert turns == [
        ["typed first"],
        ["launch second", "launch third"],
        ["typed fourth", "typed fifth"],
    ]


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("launch", [True, False], ids=["launch-picture", "typed-picture"])
@pytest.mark.asyncio
async def test_resume_after_a_launch_that_never_reached_the_agent_resends_it_as_context(
    tmp_path, monkeypatch, launch
):
    """The memory pool is busy, so the launch's turn ends before its prompt is sent.
    Resume sends the launch text again, as context: a picture it names stays a path.
    The typed control's resend is the person's own words, so its picture attaches."""
    from kiro_crew.memory_stores import UnknownMemoryStore

    shot = _picture(tmp_path)
    state, client, slot = _launch_chat(tmp_path, monkeypatch)
    text = f"The plan is drawn in {shot.as_posix()} now."
    app = _make_app(state)
    app.router.add_post("/api/chat/slots/{slot}/continue", chat_handlers.api_chat_slot_continue)

    with (
        _quiet_sel(),
        patch.object(chat_handlers, "sel", return_value=MagicMock()),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
        patch.object(chat_handlers, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        async with TestClient(TestServer(app)) as http:
            busy_pool = UnknownMemoryStore("the memory pool was busy")
            with patch.object(chat_runner, "resolve_agent_bindings", side_effect=busy_pool):
                resp = await http.post(
                    "/api/chat?ws=1",
                    json={
                        "slot": _SLOT,
                        "message": text,
                        **({"launch_origin": "software"} if launch else {}),
                    },
                )
                assert resp.status == 200, await resp.text()
                await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)
            assert _sent(client) == []
            assert slot._unsent_resends is not None
            _error, _text, recorded = slot._unsent_resends
            assert (recorded.get(_MARK) is True) is launch
            resp = await http.post(f"/api/chat/slots/{_SLOT}/continue")
            assert resp.status == 200, await resp.text()
        [entry] = slot._queue
        assert entry["content"] == text
        await _drain(state, slot)

    [prompt] = _sent(client)
    if launch:
        _sent_as_text(prompt, shot)
    else:
        assert _blocks(prompt) == ["text", "image"]


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("launch", [True, False], ids=["launch", "typed"])
@pytest.mark.asyncio
async def test_a_regenerate_of_a_launch_names_its_picture_as_a_path(tmp_path, monkeypatch, launch):
    """The launch's row keeps the mark, so a regenerate of its answer sends the picture
    it names as a path. The typed control's regenerate attaches it again."""
    shot = _picture(tmp_path)
    state, client, slot = _launch_chat(tmp_path, monkeypatch)
    _set_stream(client, _reply("Noted."))
    text = f"The plan is drawn in {shot.as_posix()} now."

    with (
        _quiet_sel(),
        patch.object(chat_handlers, "sel", return_value=MagicMock()),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        async with TestClient(TestServer(_make_app(state))) as http:
            resp = await http.post(
                "/api/chat?ws=1",
                json={
                    "slot": _SLOT,
                    "message": text,
                    **({"launch_origin": "software"} if launch else {}),
                },
            )
            assert resp.status == 200, await resp.text()
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)
            resp = await http.post(f"/api/chat/slots/{_SLOT}/regenerate")
            assert resp.status == 200, await resp.text()
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    _first, regenerated = _sent(client)
    if launch:
        _sent_as_text(regenerated, shot)
    else:
        assert _blocks(regenerated) == ["text", "image"]

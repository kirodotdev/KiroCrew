"""``PATCH /v1/crew/chats/{chat_id}``: one change to one listed chat, by the owner alone.

Driven on a real ``DashboardState`` with a real conversation log, so the title and
the language model go through the dashboard's own functions and land in the chat's file.
Only the session manager is a stand-in. Token auth is driven with a real app credential to
show that no app reaches the handler.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
import test_crew_api_app_credential as kit
import yaml
from aiohttp import web
from aiohttp.streams import StreamReader
from aiohttp.test_utils import make_mocked_request
from jsonschema import Draft202012Validator
from real_dashboard_state import (  # noqa: F401 -- autouse fixture
    _settle_real_dashboard_states,
    real_dashboard_state,
)
from test_crew_api_chats import _grant
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew import model_registry
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable
from kiro_crew.dashboard import (
    chat_handlers,
    chat_title,
    chat_utils_awaits,
    crew_api_auth,
)
from kiro_crew.dashboard import crew_api_chat_edit as edit_mod
from kiro_crew.dashboard import crew_api_chat_names as names
from kiro_crew.dashboard import crew_api_chat_rows as rows_mod
from kiro_crew.dashboard import (
    crew_api_conversations,
    crew_api_models,
    crew_api_owner,
    owed_tabs,
    route_access,
    session_control,
)
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.crew_api_scopes import ROUTES
from kiro_crew.history import ConversationLog
from kiro_crew.testing.synthetic_credentials import github_classic

audit, clock, store = kit.audit, kit.clock, kit.store

OWNER = "U_HOST_OWNER"
ROUTE_KEY = ("PATCH", names.CHAT_PATH)
_SECRET = b"s" * 32
_SPEC = Path(__file__).resolve().parents[1] / "docs/request-for-change/assets/crew-api"
_COMPONENTS = yaml.safe_load((_SPEC / "components.yaml").read_text(encoding="utf-8"))["components"]
_PUBLIC = yaml.safe_load((_SPEC / "crew-public.yaml").read_text(encoding="utf-8"))
_AGENTS = [
    {"id": "kirocrew", "crew": {"kind": "agent"}},
    {"id": "helper", "crew": {"kind": "agent"}},
    {"id": "scout", "crew": {"kind": "bot"}},
]


@pytest.fixture
def world(tmp_path, monkeypatch) -> SimpleNamespace:
    """One idle chat on a real dashboard state, with its file on disk."""
    monkeypatch.setattr("kiro_crew.dashboard.crew_api_instance._instance_id", lambda: "inst-1")
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    monkeypatch.setattr("kiro_crew.dashboard.token_secret._get_secret", lambda: _SECRET)
    monkeypatch.setattr(crew_api_models, "usable_models", lambda: list(_AGENTS))
    monkeypatch.setattr(session_control, "_unserved_model_reason", lambda model, backend: "")
    # One folder of transcripts, as on a real machine, for writes that build their own log.
    monkeypatch.setattr("kiro_crew.history._sessions_dir", lambda: tmp_path)
    seen = SimpleNamespace(
        state=real_dashboard_state(tmp_path), audit=Mock(spec=["log_api_access"])
    )
    seen.state.owner_id = OWNER
    monkeypatch.setattr(crew_api_conversations, "sel", lambda: seen.audit)
    seen.slot = _chat(seen, "c1")
    seen.chat = _id(seen.slot)
    return seen


def _chat(world, key: str, **fields: Any) -> Any:
    slot = world.state.get_or_create_slot(key)
    slot.agent, slot.agent_kind, slot.title = "kirocrew", "template", "Plan"
    for name, value in fields.items():
        setattr(slot, name, value)
    log = world.state.conversation_log
    log.append(slot_history_key(slot), "user", "hello")
    return slot


def _id(slot: Any) -> str:
    return rows_mod.chat_id(rows_mod.id_key(_SECRET), slot_history_key(slot))


def _saved(world, slot: Any = None) -> dict[str, Any]:
    """The chat's metadata line, read back from disk."""
    log = world.state.conversation_log
    return ConversationLog(log._dir).get_metadata(slot_history_key(slot or world.slot))


def _request(world, body: Any, chat: str = "", user: str = OWNER) -> web.Request:
    app = web.Application()
    app["state"] = world.state
    chat = chat or world.chat
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    loop = asyncio.get_running_loop()
    payload = StreamReader(Mock(_reading_paused=False), 2**16, loop=loop)
    payload.feed_data(raw)
    payload.feed_eof()
    request = make_mocked_request(
        "PATCH",
        names.CHAT_PATH.replace("{chat_id}", chat),
        headers={"Content-Type": "application/json", "Content-Length": str(len(raw))},
        app=app,
        match_info={"chat_id": chat},
        payload=payload,
    )
    request["app"] = ""
    request["user"] = user
    return request


async def _patch(world, body: Any, chat: str = "", user: str = OWNER) -> tuple[int, Any]:
    response = await edit_mod.api_chat_edit(_request(world, body, chat, user))
    assert response.headers["X-Request-Id"].startswith("req_")
    answer = json.loads(response.body)
    if response.status == 200:
        schema = {"$ref": f"#/components/schemas/{names.SCHEMA}", "components": _COMPONENTS}
        Draft202012Validator(schema).validate(answer)
        assert set(answer) == {*rows_mod.FIELDS, "crew"}
    return response.status, answer


async def _refused(world, body: Any, status: int, code: str, chat: str = "") -> str:
    got, answer = await _patch(world, body, chat)
    assert (got, answer["error"]["code"]) == (status, code), answer
    return answer["error"]["message"]


def _run_a_turn(slot: Any) -> None:
    slot.task = asyncio.get_running_loop().create_future()
    assert slot.running


def _save_fails(world, monkeypatch) -> None:
    monkeypatch.setattr(
        world.state.conversation_log, "update_metadata_if", Mock(side_effect=OSError("full"))
    )


# ── the route's rows in the tables ───────────────────────────────────────────


def test_the_route_is_owner_only_in_every_table() -> None:
    assert ROUTE_KEY not in crew_api_auth.APP_SERVED_ROUTES
    assert names.CHAT_PATH in crew_api_auth.app_owner_only_routes()
    assert ROUTES[ROUTE_KEY].scopes == frozenset()
    assert route_access.ROUTES[ROUTE_KEY].action == edit_mod.OPERATION


def test_the_contract_names_the_operation_and_the_fields() -> None:
    operation = _PUBLIC["paths"][names.CHAT_PATH]["patch"]
    assert operation["operationId"] == names.EDIT_OPERATION_ID
    schema = _COMPONENTS["schemas"]["UpdateChatRequest"]
    assert set(schema["properties"]) == edit_mod.FIELDS
    assert (schema["minProperties"], schema["maxProperties"]) == (1, 1)


@pytest.mark.asyncio
async def test_no_app_credential_reaches_the_route(store, clock, audit) -> None:
    token = _grant(store, clock)["access_token"]
    ran = Mock()
    app = web.Application()
    app.router.add_patch(names.CHAT_PATH, crew_api_owner.owner_route(ran, edit_mod.OPERATION))
    response, _request_seen, reached = await kit._send(
        app.router,
        path=names.CHAT_PATH.replace("{chat_id}", "chat_" + "0" * 32),
        method="PATCH",
        headers=kit._bearer(token),
    )
    assert (response.status, reached, ran.called) == (403, False, False)


@pytest.mark.asyncio
async def test_a_teammate_is_refused_before_anything_is_read(world) -> None:
    status, answer = await _patch(world, {"title": "Mine"}, user="U_TEAMMATE")
    assert (status, answer["error"]["code"]) == (403, "owner_only")
    assert world.slot.title == "Plan"


# ── the body ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "says"),
    [
        ({}, "exactly one of"),
        ({"title": "A", "llm": ""}, "exactly one of"),
        ({"model": "helper"}, "exactly one of"),
        ({"approval_mode": "auto"}, "exactly one of"),
        ({"title": None}, "title must be"),
        ({"title": 5}, "title must be"),
        ({"llm": None}, "llm must be"),
        (["title"], "a JSON object"),
        (b"{", "a JSON object"),
    ],
)
async def test_a_body_that_is_not_one_field_is_refused(world, body, says) -> None:
    assert says in await _refused(world, body, 400, "invalid_request")
    assert (world.slot.title, world.slot.agent, world.slot.model) == ("Plan", "kirocrew", "")


@pytest.mark.asyncio
async def test_a_body_past_the_cap_is_refused(world) -> None:
    await _refused(world, {"title": "x" * edit_mod.BODY_MAX}, 413, "payload_too_large")


# ── which chats ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_chat_the_list_does_not_list_is_not_found(world) -> None:
    hidden = _chat(world, "secret", memory_mode="incognito")
    closed = _chat(world, "closed")
    gone = _id(closed)
    del world.state._slots["closed"]
    for chat in (_id(hidden), gone, "chat_" + "0" * 32, "c1"):
        await _refused(world, {"title": "New"}, 404, "not_found", chat)
    assert hidden.title == "Plan"


@pytest.mark.asyncio
async def test_a_chat_still_coming_back_is_unavailable_and_not_unknown(world, monkeypatch) -> None:
    """An open chat waits for none. An id no open chat has may be one that is on its way."""
    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)
    unknown = "chat_" + "f" * 32
    world.state.begin_slot_list_rebuild()
    assert (await _patch(world, {"title": "Now"}))[0] == 200
    await _refused(world, {"title": "Now"}, 503, "instance_unavailable", unknown)
    owed_tabs.end(world.state)
    await _refused(world, {"title": "Now"}, 404, "not_found", unknown)


@pytest.mark.asyncio
async def test_a_chat_closed_while_the_request_waits_is_not_found(world, monkeypatch) -> None:
    async def _close(*_args: Any) -> None:
        del world.state._slots["c1"]

    monkeypatch.setattr(crew_api_conversations, "audit", _close)
    await _refused(world, {"title": "New"}, 404, "not_found")
    assert world.slot.title == "Plan"


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"title": "New"}, {"llm": "model-a"}])
@pytest.mark.parametrize("change", ["linked", "incognito"])
@pytest.mark.parametrize("when", ["audit", "switch"])
async def test_a_chat_that_becomes_another_while_the_request_waits_is_not_changed(
    world, monkeypatch, body, change, when
) -> None:
    """A scheduled job links the open chat to its own transcript, or the chat turns private."""
    if when == "switch" and "title" in body:
        pytest.skip("a rename waits for nothing after the audit")

    def _becomes_another() -> None:
        if change == "linked":
            world.slot.linked_session_key = "cron:job-1"
        else:
            world.slot.memory_mode = "incognito"

    async def _while_audited(*_args: Any) -> None:
        _becomes_another()

    switch_model = chat_handlers.switch_slot_model

    async def _model_switch_starts(*args: Any) -> Any:
        _becomes_another()
        return await switch_model(*args)

    if when == "audit":
        monkeypatch.setattr(crew_api_conversations, "audit", _while_audited)
    else:
        monkeypatch.setattr(chat_handlers, "switch_slot_model", _model_switch_starts)
    log = world.state.conversation_log
    key = slot_history_key(world.slot)
    before = ConversationLog(log._dir).get_metadata(key)
    await _refused(world, body, 404, "not_found")
    assert (world.slot.title, world.slot.agent, world.slot.model) == ("Plan", "kirocrew", "")
    assert ConversationLog(log._dir).get_metadata(key) == before
    assert not ConversationLog(log._dir).get_metadata("cron:job-1")


@pytest.mark.asyncio
async def test_chats_that_cannot_be_read_are_unavailable(world, monkeypatch) -> None:
    monkeypatch.setattr(crew_api_models, "usable_models", Mock(side_effect=OSError("disk")))
    await _refused(world, {"title": "New"}, 503, "instance_unavailable")


# ── the title ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", [False, True])
async def test_a_rename_is_saved_and_answered(world, busy) -> None:
    if busy:
        _run_a_turn(world.slot)
    status, answer = await _patch(world, {"title": "  Release notes  "})
    assert (status, answer["title"], answer["id"]) == (200, "Release notes", world.chat)
    assert _saved(world)["title"] == "Release notes"
    # A person's name: the automatic titler does not replace it.
    assert world.slot._title_origin == "user"
    (row,) = [c.kwargs for c in world.audit.log_api_access.call_args_list]
    assert (row["operation"], row["resources"]) == (edit_mod.OPERATION, "found=yes field=title")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "title",
    [
        "",
        "   ",
        "x" * 201,
        "Release notes\n",
        "a\nb",
        "a\x00b",
        "a\x1b[31mb",
        "a\x85b",
        "a\u2028b",
        "a\ud800b",
    ],
)
async def test_a_title_the_rules_do_not_allow_is_refused(world, title) -> None:
    message = await _refused(world, {"title": title}, 400, "invalid_request")
    assert message.startswith("title must")
    assert world.slot.title == "Plan"


@pytest.mark.asyncio
async def test_the_longest_title_is_kept_whole_and_the_answer_is_cut(world) -> None:
    status, answer = await _patch(world, {"title": "\U0001f600" * edit_mod.TITLE_MAX_CHARS})
    assert status == 200
    assert len(world.slot.title) == edit_mod.TITLE_MAX_CHARS
    assert len(answer["title"]) == rows_mod.TITLE_MAX_CHARS


@pytest.mark.asyncio
async def test_the_same_title_is_no_rename_but_is_saved(world) -> None:
    world.slot._title_origin = "auto"
    status, _answer = await _patch(world, {"title": "Plan"})
    assert (status, world.slot._title_origin) == (200, "auto")
    assert _saved(world)["title"] == "Plan"


@pytest.mark.asyncio
async def test_a_title_that_is_not_saved_is_not_a_success(world, monkeypatch) -> None:
    monkeypatch.setattr(chat_title, "_persist_title", AsyncMock(return_value=False))
    # The second call is the retry: the live chat already has the name.
    for _ in range(2):
        message = await _refused(world, {"title": "New"}, 503, "instance_unavailable")
        assert "retry" in message


@pytest.mark.asyncio
async def test_a_rename_an_old_file_cannot_hold_yet_is_not_a_success(world) -> None:
    """A file from before metadata lines starts with a message, and a rename skips it."""
    log = world.state.conversation_log
    path = log._path(slot_history_key(world.slot))
    path.write_text(json.dumps({"role": "user", "content": "hello"}) + "\n", encoding="utf-8")
    world.slot._dirty = False
    # The second call is the retry: the live chat already has the name.
    for _ in range(2):
        await _refused(world, {"title": "New"}, 503, "instance_unavailable")
    assert (world.slot.title, world.slot._dirty) == ("New", True)


@pytest.mark.asyncio
async def test_a_chat_linked_while_its_rename_is_saved_keeps_the_job_file_clean(
    world, monkeypatch
) -> None:
    rename = chat_title.apply_manual_title

    async def _linked_meanwhile(*args: Any, **kwargs: Any) -> bool:
        saved = await rename(*args, **kwargs)
        world.slot.linked_session_key = "cron:job-1"
        return saved

    monkeypatch.setattr(chat_title, "apply_manual_title", _linked_meanwhile)
    await _refused(world, {"title": "New"}, 404, "not_found")
    log = world.state.conversation_log
    assert not ConversationLog(log._dir).get_metadata("cron:job-1")


@pytest.mark.asyncio
async def test_an_agent_another_switch_takes_back_is_not_answered(world, monkeypatch) -> None:
    """The list is read while another switch shows an agent it then takes back."""
    build = rows_mod.build

    def _while_another_agent_shows(rows: Any, *args: Any, **kwargs: Any) -> Any:
        return build([{**row, "agent": "helper"} for row in rows], *args, **kwargs)

    monkeypatch.setattr(rows_mod, "build", _while_another_agent_shows)
    status, answer = await _patch(world, {"title": "New"})
    assert (status, answer["model"]) == (200, "kirocrew")


@pytest.mark.asyncio
async def test_two_renames_at_once_leave_one_name_live_and_on_disk(world) -> None:
    answers = await asyncio.gather(_patch(world, {"title": "One"}), _patch(world, {"title": "Two"}))
    assert [status for status, _answer in answers] == [200, 200]
    assert world.slot.title in ("One", "Two")
    assert _saved(world)["title"] == world.slot.title


# ── what the dashboard refuses, and other kinds of chat ───────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "code", "answered"),
    [
        (409, "turn_in_flight", (409, "turn_in_flight")),
        (409, "session_rebound", (409, "session_rebound")),
        (400, "model_switch_refused", (400, "model_switch_refused")),
        (409, "slot_subagents_running", (409, "slot_subagents_running")),
        (409, "relay_archive_read_only", (409, "chat_read_only")),
        (409, "cron_run_read_only", (409, "chat_read_only")),
        (404, "slot_not_found", (404, "not_found")),
    ],
)
async def test_what_the_dashboard_refuses_is_refused(
    world, monkeypatch, status, code, answered
) -> None:
    refusal = web.json_response({"error": "no", "code": code}, status=status)
    monkeypatch.setattr(chat_handlers, "switch_slot_model", AsyncMock(return_value=refusal))
    await _refused(world, {"llm": "model-a"}, *answered)


@pytest.mark.asyncio
async def test_a_bots_own_chat_is_renamed(world) -> None:
    world.state.get_or_create_slot("member-scout", agent="scout", mode="member")
    slot = _chat(world, "member-scout", agent="scout", agent_kind="member")
    status, answer = await _patch(world, {"title": "Scout notes"}, _id(slot))
    assert (status, answer.get("title")) == (200, "Scout notes"), answer
    assert slot.agent == "scout"


@pytest.mark.asyncio
async def test_a_chat_that_only_shows_a_saved_run_is_not_changed(world) -> None:
    """Its slot saves to another file than the run's, so not even a title would be kept."""
    before = _saved(world)
    world.slot.cron_run_read_only = True
    for body in ({"title": "Nightly run"}, {"title": "Plan"}, {"llm": "m-a"}):
        await _refused(world, body, 409, "chat_read_only")
    assert (world.slot.title, world.slot.agent, world.slot.model) == ("Plan", "kirocrew", "")
    assert _saved(world) == before


@pytest.mark.asyncio
async def test_a_chat_of_another_machine_is_renamed_and_nothing_else(world) -> None:
    world.slot.executor = "remote"
    status, answer = await _patch(world, {"title": "Old notes"})
    assert (status, answer.get("title")) == (200, "Old notes"), answer
    assert _saved(world)["title"] == "Old notes"
    await _refused(world, {"llm": "m-a"}, 409, "chat_read_only")


@pytest.mark.asyncio
async def test_a_chat_another_chat_opened_is_changed_like_any_other(world) -> None:
    worker = _chat(world, "worker", _created_by="c1")
    for body in ({"title": "Worker notes"}, {"llm": "model-a"}):
        status, answer = await _patch(world, body, _id(worker))
        assert status == 200, answer
    assert (worker.title, worker.model) == ("Worker notes", "model-a")
    assert (world.slot.title, world.slot.model) == ("Plan", "")


# ── the language model ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_language_model_is_set_and_saved(world) -> None:
    status, answer = await _patch(world, {"llm": "model-a"})
    assert (status, answer.get("crew")) == (200, {"llm": "model-a", "deferred": False}), answer
    assert (world.slot.model, _saved(world)["model"]) == ("model-a", "model-a")
    # Back to the default, on disk too.
    status, answer = await _patch(world, {"llm": ""})
    assert (status, answer["crew"]["llm"], _saved(world)["model"]) == (200, "", "")


@pytest.mark.asyncio
async def test_an_alias_is_kept_as_the_id_the_engine_takes(world, monkeypatch) -> None:
    monkeypatch.setattr(chat_handlers, "_configured_backend_for_slot", AsyncMock(return_value=""))
    monkeypatch.setattr(model_registry, "acp_id_correction", {"short-name": "vendor-model-1"}.get)
    status, answer = await _patch(world, {"llm": "short-name"})
    assert (status, answer.get("crew", {}).get("llm")) == (200, "vendor-model-1"), answer
    assert (world.slot.model, _saved(world)["model"]) == ("vendor-model-1", "vendor-model-1")


@pytest.mark.asyncio
async def test_a_credential_kept_as_the_language_model_is_not_answered(world) -> None:
    world.slot.model = github_classic()
    status, answer = await _patch(world, {"title": "New"})
    assert status == 200
    assert answer["crew"]["llm"] and github_classic() not in json.dumps(answer)


@pytest.mark.asyncio
async def test_the_language_model_passes_the_platforms_own_credential_rules(
    world, monkeypatch
) -> None:
    """A pattern only the platform's policy knows, not the built-in scanners."""
    monkeypatch.setattr(
        "kiro_crew.platform.context.redact_via_context",
        lambda text: text.replace("site-secret", "[REDACTED]"),
    )
    await _refused(world, {"llm": "site-secret-1"}, 400, "invalid_request")
    world.slot.model = "site-secret-1"
    status, answer = await _patch(world, {"title": "New"})
    assert (status, answer["crew"]["llm"]) == (200, "[REDACTED]-1")


@pytest.mark.asyncio
async def test_a_busy_chat_takes_the_language_model_for_its_next_turn(world) -> None:
    _run_a_turn(world.slot)
    status, answer = await _patch(world, {"llm": "model-a"})
    assert (status, answer.get("crew")) == (200, {"llm": "model-a", "deferred": True}), answer
    assert _saved(world)["model"] == "model-a"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "llm", ["auto:jev", "two words", "a\nb", "-x", "x" * 300, github_classic()]
)
async def test_a_value_that_is_no_language_model_id_is_refused(world, llm) -> None:
    message = await _refused(world, {"llm": llm}, 400, "invalid_request")
    assert message == "llm is not a language model id"
    assert world.slot.model == ""


@pytest.mark.asyncio
async def test_a_language_model_the_engine_does_not_serve_is_refused(world, monkeypatch) -> None:
    monkeypatch.setattr(session_control, "_unserved_model_reason", lambda *_a: "not served here")
    message = await _refused(world, {"llm": "model-a"}, 400, "model_unavailable")
    assert (message, world.slot.model) == ("not served here", "")


@pytest.mark.asyncio
async def test_a_bot_whose_engine_is_missing_is_refused(world, monkeypatch) -> None:
    gone = AsyncMock(side_effect=CrewmateHarnessUnavailable("scout", "no-engine"))
    monkeypatch.setattr(chat_handlers, "_configured_backend_for_slot", gone)
    await _refused(world, {"llm": "model-a"}, 409, CrewmateHarnessUnavailable.code)
    assert world.slot.model == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("runs_on", "starts_on", "status"),
    [
        (None, ACP_BACKEND_CODEX, 400),
        (ACP_BACKEND_CODEX, ACP_BACKEND_CODEX, 400),
        (ACP_BACKEND_KIRO, ACP_BACKEND_CODEX, 200),
        (ACP_BACKEND_CODEX, ACP_BACKEND_KIRO, 200),
        (ACP_BACKEND_KIRO, CrewmateHarnessUnavailable("scout", "no-engine"), 200),
    ],
)
async def test_a_running_session_on_another_engine_judges_the_model(
    world, monkeypatch, runs_on, starts_on, status
) -> None:
    """The engine was changed in Settings, which leaves a running session on its own."""
    live = None if runs_on is None else SimpleNamespace(capabilities=capabilities_for(runs_on))
    monkeypatch.setattr(world.state.sessions, "get_provider", lambda _key: live)
    monkeypatch.setattr(
        chat_handlers, "_configured_backend_for_slot", AsyncMock(side_effect=[starts_on])
    )
    monkeypatch.setattr(session_control, "_unserved_model_reason", lambda *_a: "not served here")
    switch = AsyncMock(return_value=web.json_response({"ok": True}))
    monkeypatch.setattr(chat_handlers, "switch_slot_model", switch)
    answered, _answer = await _patch(world, {"llm": "model-a"})
    assert answered == status
    assert [call.args[3] for call in switch.await_args_list] == ["model-a"] * (status == 200)


@pytest.mark.asyncio
async def test_a_language_model_that_is_not_saved_is_not_a_success(world, monkeypatch) -> None:
    world.slot._dirty = False
    with monkeypatch.context() as broken:
        _save_fails(world, broken)
        await _refused(world, {"llm": "model-a"}, 503, "instance_unavailable")
    # The live chat keeps it and still owes it to disk, and a retry saves it.
    assert (world.slot.model, world.slot._dirty) == ("model-a", True)
    status, _answer = await _patch(world, {"llm": "model-a"})
    assert (status, _saved(world)["model"]) == (200, "model-a")


@pytest.mark.asyncio
async def test_two_changes_at_once_leave_the_later_one_live_and_on_disk(world, monkeypatch) -> None:
    """The second change starts while the first is being saved, and waits for that save."""
    write, later = chat_utils_awaits.drained_to_thread, []

    async def _start_the_second(call: Any) -> Any:
        assert world.slot._lock.locked()
        if not later:
            later.append(asyncio.create_task(_patch(world, {"llm": "model-b"})))
        return await write(call)

    monkeypatch.setattr(chat_utils_awaits, "drained_to_thread", _start_the_second)
    status, answer = await _patch(world, {"llm": "model-a"})
    assert (status, answer["crew"]["llm"]) == (200, "model-a")
    status, answer = await later[0]
    assert (status, answer["crew"]["llm"]) == (200, "model-b")
    assert (world.slot.model, _saved(world)["model"]) == ("model-b", "model-b")


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"llm": "model-a"}, {"title": "New"}])
async def test_a_model_another_switch_takes_back_is_neither_saved_nor_answered(
    world, monkeypatch, body
) -> None:
    """Another switch shows its model, and the running session refuses it."""
    slot = world.slot
    slot.model = "model-a"

    def _taken_back() -> None:
        slot.model = "model-a"
        slot._lock.release()

    async def _another_switch_starts(call: Any) -> Any:
        done = await call
        await slot._lock.acquire()
        slot.model = "model-refused"
        asyncio.get_running_loop().call_soon(_taken_back)
        return done

    async def _write_at_once(call: Any) -> Any:
        return call()

    switch, rename = chat_handlers.switch_slot_model, chat_title.apply_manual_title
    monkeypatch.setattr(
        chat_handlers, "switch_slot_model", lambda *a: _another_switch_starts(switch(*a))
    )
    monkeypatch.setattr(
        chat_title, "apply_manual_title", lambda *a, **k: _another_switch_starts(rename(*a, **k))
    )
    monkeypatch.setattr(chat_utils_awaits, "drained_to_thread", _write_at_once)
    status, answer = await _patch(world, body)
    assert (status, answer["crew"]["llm"]) == (200, "model-a")
    assert _saved(world).get("model", "") in ("", "model-a")

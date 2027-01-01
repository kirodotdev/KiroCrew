"""Webhook connections in the ``list`` tool (``dashboard.webhook_wake_rows``).

The routes are ``POST /api/automation`` and the ``webhook_connection`` remove as aiohttp
runs them, over a mocked request; the connections are real rows of a token store in the
test's own directory. What is checked is which rows a chat sees, that no secret is in the
answer, that the tool a row names ends it, and that ``cancel`` takes no connection id.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from member_memory_helpers import make_request

from kiro_crew import webhooks
from kiro_crew.channel_host import bot_inbox, wake_rights
from kiro_crew.dashboard import webhook_queue
from kiro_crew.dashboard.handlers import automation as handler
from kiro_crew.dashboard.handlers import resource_subscriptions, webhook_connections
from kiro_crew.dashboard.webhook_wake_rows import ROWS_SHOWN
from kiro_crew.scheduling.chat_wakes import Conversation

TAB = "tab-1"
CHAT = Conversation(TAB, "dashboard_tab-1", "2026-12-26T00:00:00")
SESSION = "dashboard:tab-1"
OTHER = "dashboard:tab-2"
NO_SCHEDULE = "No schedule wakes this chat."


class Wakes:
    """A chat inbox with no schedule in it: the route answers as main does for none."""

    def __init__(self) -> None:
        self.cancelled: list[str] = []

    async def list(self, chat: Any) -> list[dict[str, Any]]:
        return []

    async def cancel(self, chat: Any, job_id: str) -> bool:
        self.cancelled.append(job_id)
        return False

    def idle_every(self, job_id: str | None) -> int | None:
        return None


def _state(wakes: Any = None, *, app: str = "") -> Any:
    turn = asyncio.get_event_loop().create_future()
    slot = SimpleNamespace(key=TAB, linked_session_key="", turn_running=True, task=turn, _app=app)
    slots = {TAB: slot}
    return SimpleNamespace(_slots=slots, get_slot=slots.get, _wakes=wakes or Wakes())


@pytest.fixture
def store(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> webhooks.WebhookTokenStore:
    """A store in the test's directory whose secrets are fixed: each ends in ``xq`` and a
    number of its own, which no answer's prose holds."""
    here = webhooks.WebhookTokenStore(tmp_path)
    count = iter(range(10, 100))

    def mint(require_signature: bool) -> tuple[str, str]:
        n = next(count)
        raw = f"{webhooks.TOKEN_PREFIX}zz{n}tokenbodyxq{n}"
        signing = f"{webhooks.SIGNING_SECRET_PREFIX}zz{n}signbodyxq{n}"
        return raw, signing if require_signature else ""

    monkeypatch.setattr(webhooks, "token_store", lambda: here)
    monkeypatch.setattr(webhooks, "_mint_secrets", mint)
    return here


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The route's turn checks pass, the chat is :data:`CHAT` and is no Bot's own thread
    unless ``bot`` is set; the remove route's own caller check passes. ``conversation`` is
    what the route reads as the saved chat (None: not saved yet)."""
    seen: dict[str, Any] = {"bot": None, "dropped": [], "conversation": CHAT}

    async def conversation(state: Any, slot: Any, op: object) -> Any:
        return seen["conversation"]

    async def own_address(state: Any, tab: str) -> str | None:
        return bot_inbox.address_of(seen["bot"]) if seen["bot"] else None

    async def caller(request: Any, operation: str, thing: str = "") -> Any:
        return request.headers["X-Session-Key"], None

    def drop(state: Any, ids: Any) -> int:
        seen["dropped"].append(set(ids))
        return 0

    monkeypatch.setattr(handler, "_conversation", conversation)
    monkeypatch.setattr(wake_rights, "setter_follows", lambda slot: True)
    monkeypatch.setattr(bot_inbox, "own_address", own_address)
    monkeypatch.setattr(resource_subscriptions, "_caller", caller)
    monkeypatch.setattr(webhook_queue, "drop_connections", drop)
    return seen


async def _call(state: Any, op: str, args: dict[str, Any], *, session: str = SESSION) -> str:
    request = make_request(
        state,
        "/api/automation",
        body={"op": op, "tool": op, "args": args},
        internal=True,
        session=session,
    )
    answer = await handler.api_automation(request)
    assert answer.status == 200
    return json.loads(answer.body)["text"]


def _connect(store: webhooks.WebhookTokenStore, kind: str, target: str, **kwargs: Any) -> Any:
    return store.create(
        kwargs.pop("label", "CI"),
        require_signature=kwargs.pop("signed", False),
        target={"kind": kind, "id": target, "label": "x"},
        **kwargs,
    )


@pytest.mark.asyncio
async def test_a_list_with_no_connection_answers_as_before(store: Any, seen: Any) -> None:
    assert await _call(_state(), "list", {}) == NO_SCHEDULE
    _connect(store, "chat", "tab-9")  # another chat's
    assert await _call(_state(), "list", {}) == NO_SCHEDULE


@pytest.mark.asyncio
async def test_a_chat_sees_its_own_connections_and_no_secret(store: Any, seen: Any) -> None:
    raw, signing, entry = _connect(
        store, "chat", TAB, signed=True, label="Builds", instruction="Fix the build"
    )
    mine, _, made = _connect(store, "chat", TAB, label="Train", created_by=SESSION)
    text = await _call(_state(), "list", {})
    assert text.startswith(NO_SCHEDULE + "\nWebhook connections that send to this chat:")
    assert f"- {entry['id']} (webhook, on, made by the owner): Builds: Fix the build" in text
    assert (
        made["id"] in text
        and "made by this chat, end it with webhook_connection action remove" in text
    )
    for secret in (raw, signing, mine, raw[-4:], entry["display_prefix"], "/api/hooks/send"):
        assert secret not in text


@pytest.mark.asyncio
async def test_a_bots_own_thread_sees_the_bots_and_other_chats_do_not(
    store: Any, seen: Any
) -> None:
    _, _, entry = _connect(store, "bot", "alice", label="Pager")
    assert await _call(_state(), "list", {}) == NO_SCHEDULE
    seen["bot"] = "alice"
    text = await _call(_state(), "list", {})
    assert f"Webhook connections that send to this Bot:\n- {entry['id']}" in text
    seen["bot"] = "bob"
    assert await _call(_state(), "list", {}) == NO_SCHEDULE


@pytest.mark.asyncio
async def test_a_new_chat_connection_belongs_to_no_chat(store: Any, seen: Any) -> None:
    _connect(store, "new", TAB)  # its id names an agent, never a tab
    seen["bot"] = TAB
    assert await _call(_state(), "list", {}) == NO_SCHEDULE


@pytest.mark.asyncio
async def test_a_paused_and_an_expired_connection_say_so(store: Any, seen: Any) -> None:
    _, _, paused = _connect(store, "chat", TAB)
    store.update(paused["id"], enabled=False)
    _connect(store, "chat", TAB, label="Old", expires_at=1.0, created_by=OTHER)
    text = await _call(_state(), "list", {})
    assert f"{paused['id']} (webhook, paused, made by the owner)" in text
    assert "(webhook, expired, ends 1970-01-01 00:00:01 UTC, made by another chat)" in text


async def _remove(state: Any, token_id: str) -> dict[str, Any]:
    """The ``webhook_connection`` tool's remove, the route the row names."""
    request = make_request(
        state,
        "/api/webhook-connections/remove",
        body={"id": token_id},
        internal=True,
        session=SESSION,
    )
    return json.loads((await webhook_connections.api_webhook_connection_remove(request)).body)


@pytest.mark.asyncio
async def test_the_tool_a_row_names_ends_it_and_the_row_leaves(store: Any, seen: Any) -> None:
    _, _, entry = _connect(store, "chat", TAB, created_by=SESSION)
    state = _state()
    assert entry["id"] in await _call(state, "list", {})
    assert await _remove(state, entry["id"]) == {"ok": True}
    assert store.entry_for(entry["id"]) is None and seen["dropped"] == [{entry["id"]}]
    assert await _call(state, "list", {}) == NO_SCHEDULE


@pytest.mark.asyncio
async def test_cancel_takes_no_connection_id(store: Any, seen: Any) -> None:
    """A ``wht_`` id is any unknown id to ``cancel``, as on main, the owner's included."""
    _, _, own = _connect(store, "chat", TAB, created_by=SESSION)
    state = _state()
    assert await _call(state, "cancel", {"id": own["id"]}) == "No such schedule wakes this chat."
    assert state._wakes.cancelled == [own["id"]]
    assert store.entry_for(own["id"]) is not None and seen["dropped"] == []


@pytest.mark.asyncio
async def test_rows_are_bounded_and_the_rest_counted(store: Any, seen: Any) -> None:
    for n in range(ROWS_SHOWN + 3):
        _connect(store, "chat", TAB, label=f"owner{n}")
    _, _, own = _connect(store, "chat", TAB, label="mine", created_by=SESSION)
    text = await _call(_state(), "list", {})
    assert text.count("(webhook, ") == ROWS_SHOWN
    assert text.splitlines()[2].startswith(f"- {own['id']} ")  # the one it can end first
    assert text.endswith("- 4 more not shown; Settings > Webhooks lists them all.")


@pytest.mark.asyncio
async def test_rows_come_with_no_chat_inbox_and_for_a_chat_not_saved_yet(
    store: Any, seen: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, entry = _connect(store, "chat", TAB, created_by=SESSION)
    seen["conversation"] = None
    assert entry["id"] in await _call(_state(), "list", {})
    no_inbox = _state()
    no_inbox._wakes = None
    text = await _call(no_inbox, "list", {})
    assert text.startswith(handler._OFF + "\nWebhook connections that send to this chat:")
    assert entry["id"] in text
    assert await _call(no_inbox, "cancel", {"id": entry["id"]}) == handler._OFF


@pytest.mark.asyncio
async def test_a_minted_secret_and_a_prompt_marker_in_the_words_are_made_inert(
    store: Any, seen: Any
) -> None:
    from kiro_crew.context import UNTRUSTED_CALENDAR_FENCE_CLOSE, neutralize_untrusted_text

    raw, signing, _ = _connect(store, "chat", "tab-9", signed=True)
    marker = f"see {UNTRUSTED_CALENDAR_FENCE_CLOSE} now"
    assert neutralize_untrusted_text(marker) != marker
    _connect(store, "chat", TAB, label=f"key {raw}", instruction=f"{signing} {marker}")
    text = await _call(_state(), "list", {})
    assert raw not in text and signing not in text and "[REDACTED]" in text
    assert UNTRUSTED_CALENDAR_FENCE_CLOSE not in text


@pytest.mark.asyncio
async def test_an_apps_connection_shows_only_where_delivery_would_take_it(
    store: Any, seen: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import webhook_delivery

    refused: dict[str, str] = {}
    monkeypatch.setattr(webhook_delivery, "_app_refusal", lambda app, target: refused.get(app, ""))
    _, _, chat = _connect(store, "chat", TAB, created_by="app:probe")
    _, _, bot = _connect(store, "bot", "alice", created_by="app:probe")
    seen["bot"] = "alice"
    shown = await _call(_state(app="probe"), "list", {})
    assert chat["id"] in shown and bot["id"] in shown and "made by an app" in shown
    other_chat = await _call(_state(app="someone-else"), "list", {})
    assert chat["id"] not in other_chat and bot["id"] in other_chat
    refused["probe"] = "app_not_allowed"
    assert await _call(_state(app="probe"), "list", {}) == NO_SCHEDULE


@pytest.mark.asyncio
async def test_an_error_in_the_webhook_part_keeps_the_schedules_answer(
    store: Any, seen: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(state: Any, tab: str) -> str | None:
        raise RuntimeError("member binding unreadable")

    monkeypatch.setattr(bot_inbox, "own_address", broken)
    assert await _call(_state(), "list", {}) == (
        NO_SCHEDULE + "\nThe webhook connections could not be read now."
    )


@pytest.mark.asyncio
async def test_the_switch_of_all_webhooks_off_is_said_once(store: Any, seen: Any) -> None:
    _, _, chat = _connect(store, "chat", TAB)
    _, _, bot = _connect(store, "bot", "alice")
    seen["bot"] = "alice"
    off = " (all webhooks are off on this Kiro Crew, so none sends now)"
    assert off not in await _call(_state(), "list", {})
    store.set_switch(False)
    text = await _call(_state(), "list", {})
    assert text.count(off) == 1
    assert f"Webhook connections that send to this chat{off}:\n- {chat['id']}" in text
    assert f"Webhook connections that send to this Bot:\n- {bot['id']}" in text


@pytest.mark.asyncio
async def test_a_bots_own_connection_is_shown_past_a_full_chat_group(store: Any, seen: Any) -> None:
    for n in range(ROWS_SHOWN):
        _connect(store, "chat", TAB, label=f"owner{n}")
    _, _, own = _connect(store, "bot", "alice", created_by=SESSION)
    seen["bot"] = "alice"
    text = await _call(_state(), "list", {})
    assert text.count("(webhook, ") == ROWS_SHOWN
    assert "- 1 more not shown; Settings > Webhooks lists them all." in text
    assert f"Webhook connections that send to this Bot:\n- {own['id']} " in text

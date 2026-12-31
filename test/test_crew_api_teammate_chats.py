"""What a Shared Crew teammate reads of the user's chats through the Crew API.

Two routes (``crew_api_teammate.ROUTES``): the chat list and one chat's items. Each cell
of the rule is one test here: who is a teammate, which chats they are listed, that an
unlisted id answers as an unknown one, that each row is redacted whatever the owner's
setting, and that no other chat route opened, a chat's stream included.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_crew_api_chat_items as items_kit
import test_crew_api_chats as list_kit
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from test_shared_crew_teammate_owner_access import TEAMMATES, _publish
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew import mcp_apps_render, session_directive
from kiro_crew.acp._dispatch_parts.tool_result_events import _build_tool_result_event
from kiro_crew.dashboard import (
    chat_title,
    crew_api_auth,
    crew_api_chat_items,
    crew_api_chat_stream_route,
    crew_api_chats,
    crew_api_instance,
    crew_api_teammate,
)
from kiro_crew.dashboard.chat_turn import host_refusals
from kiro_crew.dashboard.chat_utils import _redact_tool_field
from kiro_crew.dashboard.crew_tool_data import FIELDS
from kiro_crew.security import redact_credentials
from kiro_crew.security.redaction_switch import always_scan, owner_view
from kiro_crew.session_directive import MAX_TOOL_RESULT_CHARS
from kiro_crew.shared_crew import teammate_access
from kiro_crew.shared_crew.contracts import AttributionAvailability, SessionAttribution
from kiro_crew.shared_crew.identity import ssm_principal
from kiro_crew.testing.synthetic_credentials import github_classic, synth

#: Every kind of teammate, the ``tailscale serve`` one included.
EVERY_TEAMMATE = (*TEAMMATES, "tailscale_serve")
#: Dashboard sessions that are neither the owner nor a teammate.
STRANGERS = ("slack", "tailscale_direct")


@pytest.fixture(autouse=True)
def _fresh(_floor_monkeypatch):
    """No place from another test."""
    _floor_monkeypatch.setattr(crew_api_chats, "_served_places", {})
    _floor_monkeypatch.setattr(crew_api_chats, "_teammate_places", {})
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils_slots.slot_history_key",
        lambda slot: f"dashboard:{slot.key}",
    )


def _shared_crew_on(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: True)


@pytest.fixture
def listing(monkeypatch) -> SimpleNamespace:
    """``test_crew_api_chats``' chats, on a Kiro Crew where Shared Crew runs."""
    world = list_kit.world.__wrapped__(monkeypatch)
    _shared_crew_on(monkeypatch)
    return world


@pytest.fixture
def reading(monkeypatch) -> SimpleNamespace:
    """``test_crew_api_chat_items``' chat, on a Kiro Crew where Shared Crew runs."""
    world = items_kit.world.__wrapped__(monkeypatch)
    _shared_crew_on(monkeypatch)
    return world


async def _listed(world, who: str, query: str = "") -> tuple[int, Any]:
    request = list_kit._request(world, query)
    _publish(request, who)
    if who == "owner":
        request["user"] = list_kit.OWNER
    status, body, _ = await list_kit._list(request)
    return status, body


async def _items(world, who: str, chat: str, query: str = "order=asc") -> tuple[int, Any]:
    request = items_kit._request(world, chat, query)
    _publish(request, who)
    if who == "owner":
        request["user"] = items_kit.OWNER
    response = await crew_api_chat_items.api_chat_items(request)
    return response.status, json.loads(response.body)


def _by(world, key: str, subject: str = "f00dfeed0001") -> None:
    """The chat *key* was started by a teammate."""
    world.slots[key]._attribution = SessionAttribution(
        creator=ssm_principal(subject, "Kim"), availability=AttributionAvailability.RECORDED
    )


def _titles(body: Any) -> set[str]:
    return {row["title"] for row in body["data"]}


# ── who, and which chats ─────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("who", EVERY_TEAMMATE)
async def test_a_teammate_lists_every_persons_ordinary_chats(listing, who) -> None:
    # c1 is a teammate's, c2 has no recorded creator, c3 predates attribution.
    _by(listing, "c1")
    listing.slots["c3"]._attribution = SessionAttribution.legacy()
    status, body = await _listed(listing, who)
    assert status == 200
    list_kit._valid(body)
    # The incognito chat and the app's chat stay out.
    assert _titles(body) == {"Plan 1", "Plan 2", "Plan 3"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("row", "slot"),
    [
        ({"memory_mode": "incognito"}, {}),
        ({"memory_mode": "temporary"}, {}),
        ({}, {"_pending_memory_mode": "incognito"}),
        ({"app": "another-app"}, {}),
        ({}, {"channel_origin": True}),
        ({"slack_origin_channel": "C1"}, {}),
        ({}, {"_dashboard_card_exempt": True}),
    ],
)
async def test_a_chat_that_is_not_ordinary_is_neither_listed_nor_read(reading, row, slot) -> None:
    status, _ = await _items(reading, "ssm", reading.chat)
    assert status == 200
    reading.rows[0].update(row)
    vars(reading.slots["c1"]).update(slot)
    answers = [await _items(reading, "ssm", chat) for chat in (reading.chat, "chat_" + "0" * 32)]
    for status, body in answers:
        assert status == 404
        body["error"].pop("request_id")
    # The same answer as an id nobody made.
    assert answers[0] == answers[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("who", STRANGERS)
async def test_a_session_that_is_no_teammate_is_403(listing, reading, who) -> None:
    status, body = await _listed(listing, who)
    assert (status, body["error"]["code"]) == (403, "owner_only")
    status, body = await _items(reading, who, reading.chat)
    assert (status, body["error"]["code"]) == (403, "owner_only")


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["ssm", "tailscale", "tailscale_serve"])
async def test_with_shared_crew_off_nobody_is_a_teammate(listing, monkeypatch, who) -> None:
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    status, body = await _listed(listing, who)
    assert (status, body["error"]["code"]) == (403, "owner_only")


@pytest.mark.asyncio
async def test_the_owners_list_does_not_change(listing) -> None:
    _by(listing, "c1")
    _, before = await _listed(listing, "owner")
    await _listed(listing, "ssm")
    _, after = await _listed(listing, "owner")
    assert before == after
    # With Shared Crew on the owner lists only chats recorded as theirs: none here.
    assert after["data"] == []


@pytest.mark.asyncio
async def test_what_a_teammate_was_served_tells_the_owner_nothing(listing) -> None:
    _by(listing, "c1")
    _, body = await _listed(listing, "ssm", "order=asc")
    first = body["data"][0]["id"]
    status, refused = await _listed(listing, "owner", f"after={first}")
    assert (status, refused["error"]["code"]) == (400, "invalid_request")
    # The teammate pages on from the same id.
    status, page = await _listed(listing, "ssm", f"order=asc&after={first}")
    assert (status, len(page["data"])) == (200, 2)


# ── one chat's items ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("who", EVERY_TEAMMATE)
async def test_a_teammate_reads_a_chat_another_person_started(reading, who) -> None:
    _by(reading, "c1")
    status, body = await _items(reading, who, reading.chat)
    assert status == 200
    items_kit._valid(body)
    assert items_kit._texts(body)[0] == "run the checks"
    # The owner's list leaves this chat out, so their read of it stays 404.
    assert (await _items(reading, "owner", reading.chat))[0] == 404


@pytest.mark.asyncio
async def test_items_are_redacted_and_carry_no_owner_only_detail(reading) -> None:
    token = github_classic()
    reading.slots["c1"].messages = [
        items_kit._msg("user", f"my key is {token}", "m-01"),
        items_kit._tool(
            "m-02",
            "call-1",
            input=f"use {token}",
            output=f"got {token}",
            crew_tool={"kind": "execute", "status": "failed"},
        ),
        items_kit._msg("assistant", f"it is {token}", "m-03"),
    ]
    # The owner's redaction is off. ``always_scan`` is what
    # ``redaction_audience_middleware`` opens for a caller who is not the owner.
    with owner_view(), always_scan():
        status, body = await _items(reading, "ssm", reading.chat)
    assert status == 200
    assert token not in json.dumps(body)
    (call,) = [item for item in body["data"] if item["type"] == "mcp_call"]
    assert call["crew"]["tool_call_id"] == "call-1"
    assert {name: call["crew"][name] for name in FIELDS} == dict.fromkeys(FIELDS)


_APP_MARK = f"[kirocrew-mcp-app:{'a' * 32}] "
_QUOTED_TAG = f"\n{session_directive._REFUSAL_SENTINEL}\n" + "y" * 500
_PRIVATE_KEY = "\n".join(
    ("-----BEGIN RSA PRIVATE" + " KEY-----", *[synth(64)] * 50, "-----END RSA PRIVATE KEY-----\n")
)


def _long_output(head: str = "", tail: str = "", *, redacted_later: bool = False) -> str:
    """What a chat's row keeps of a long tool output, the owner's redaction off, whose cut
    falls inside a credential: *head* before it, *tail* past it."""
    joined = MAX_TOOL_RESULT_CHARS - len(tail)
    text = head + "x" * (joined - len(head) - 21) + " " + github_classic() + "z" * 700 + tail
    content = [{"type": "content", "content": {"type": "text", "text": text}}]
    with owner_view():
        event = _build_tool_result_event(
            {"toolCallId": "c", "status": "completed", "content": content}
        )
        saved = mcp_apps_render.strip_marker(_redact_tool_field(event.tool_output))
    if redacted_later:
        with always_scan():
            saved = _redact_tool_field(saved)
    assert github_classic()[:16] in saved
    return saved


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["order=asc", "order=desc&limit=5"])
@pytest.mark.parametrize(
    "case",
    [
        {},
        {"head": _APP_MARK},
        {"head": _APP_MARK * 12},
        {"tail": _QUOTED_TAG},
        {"head": f"{github_classic(seed=2)} " * 40, "redacted_later": True},
        {"head": _PRIVATE_KEY, "redacted_later": True},
    ],
    ids=["plain", "app-mark", "app-marks", "quoted-tag", "many-tokens", "private-key"],
)
async def test_a_teammate_gets_no_arguments_or_output_and_the_owner_the_saved_ones(
    reading, monkeypatch, case, query
) -> None:
    # The owner started the chat, so both read it.
    _by(reading, "c1")
    creator = reading.slots["c1"]._attribution.creator.id
    monkeypatch.setattr(
        "kiro_crew.shared_crew.owner.owner_principal_ids", lambda _owner="": frozenset({creator})
    )
    saved = _long_output(**case)
    reading.slots["c1"].messages = [
        items_kit._msg("user", "go", "m-01"),
        items_kit._tool("m-02", "c", input="ls", output=saved),
    ]
    with owner_view(), always_scan():
        _, body = await _items(reading, "ssm", reading.chat, query)
    items_kit._valid(body)
    (call,) = [item for item in body["data"] if item["type"] == "mcp_call"]
    assert (call["arguments"], call["output"]) == ("", None)
    assert github_classic()[:16] not in json.dumps(body)
    with owner_view():
        _, body = await _items(reading, "owner", reading.chat, query)
    (call,) = [item for item in body["data"] if item["type"] == "mcp_call"]
    assert (call["arguments"], call["output"]) == ("ls", saved)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["name", "server_label", "title", "error", "tool_call_id"])
async def test_a_text_of_a_call_that_was_cut_is_its_cut_mark_alone(reading, field) -> None:
    limit = 200
    with owner_view():
        cut = _redact_tool_field("x" * (limit - 21) + " " + github_classic(), limit=limit)
    assert github_classic()[:16] in cut
    kept = {"name": "tool_name", "server_label": "mcp_server"}
    call_id = cut if field == "tool_call_id" else "c"
    row = items_kit._tool("m-02", call_id, **({kept[field]: cut} if field in kept else {}))
    if field in ("title", "error"):
        # A sub-agent's row holds its name, then the call's title.
        row["content"] = f"{'Refused' if field == 'error' else 'Tool'}: {cut} · shown"
    reading.slots["c1"].messages = [items_kit._msg("user", "go", "m-01"), row]
    with owner_view(), always_scan():
        _, body = await _items(reading, "ssm", reading.chat)
    items_kit._valid(body)
    (call,) = [item for item in body["data"] if item["type"] == "mcp_call"]
    given = {**call, **call["crew"]}["name" if field == "title" else field]
    # A title is never given as a name, and a refusal's words are never given.
    fixed = {"title": crew_api_teammate.NO_NAME, "error": crew_api_teammate.REFUSED}
    assert given == fixed.get(field, f"… [truncated at {limit:,} bytes]")
    assert github_classic()[:16] not in json.dumps(body)


@pytest.mark.asyncio
@pytest.mark.parametrize("length", [10, 4096], ids=["short", "cut"])
async def test_a_refused_call_gives_a_teammate_neither_its_title_nor_its_reason(
    reading, monkeypatch, length
) -> None:
    # The owner started the chat, so both read it.
    _by(reading, "c1")
    creator = reading.slots["c1"]._attribution.creator.id
    monkeypatch.setattr(
        "kiro_crew.shared_crew.owner.owner_principal_ids", lambda _owner="": frozenset({creator})
    )
    title = ("x" * (length - 21) + " " + github_classic())[:length] if length > 21 else "run"
    rows: list[Any] = []
    turn = SimpleNamespace(
        slot=SimpleNamespace(
            key="c1", append=lambda role, content, cls, **kw: rows.append((role, content, kw))
        ),
        state=SimpleNamespace(broadcast_ws=lambda *_: None),
        _refusal_reasons=[],
        _refusal_causes={},
        _unowed_refusals=[],
    )
    with owner_view():
        host_refusals._take_over_refusal(turn, title, "not allowed", "policy", owed=True)
    ((role, content, extra),) = rows
    # What tells this row: it names no call.
    assert (role, extra) == ("tool", {})
    refused = {"role": role, "content": content, "cls": "msg msg-tool", "ts": "m-02"}
    other = items_kit._tool("m-03", "c")
    other["content"] = "Refused: ls — the rule says no"
    reading.slots["c1"].messages = [items_kit._msg("user", "go", "m-01"), refused, other]
    with owner_view(), always_scan():
        _, body = await _items(reading, "ssm", reading.chat)
    items_kit._valid(body)
    first, second = [item for item in body["data"] if item["type"] == "mcp_call"]
    assert (first["name"], first["error"]) == (
        crew_api_teammate.NO_NAME,
        crew_api_teammate.REFUSED,
    )
    assert second["error"] == crew_api_teammate.REFUSED
    assert github_classic()[:16] not in json.dumps(body)
    assert "the rule says no" not in json.dumps(body)
    with owner_view():
        _, body = await _items(reading, "owner", reading.chat)
    first = [item for item in body["data"] if item["type"] == "mcp_call"][0]
    assert first["error"] == f"{title} — not allowed"


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "limit=2", "order=asc"], ids=["newest", "window", "oldest"])
async def test_a_shell_calls_command_reaches_a_teammate_nowhere(
    reading, monkeypatch, query
) -> None:
    # The owner started the chat, so both read it.
    _by(reading, "c1")
    creator = reading.slots["c1"]._attribution.creator.id
    monkeypatch.setattr(
        "kiro_crew.shared_crew.owner.owner_principal_ids", lambda _owner="": frozenset({creator})
    )
    command = "cat /srv/private-notes.txt"
    # No description and no tool name: the row's title is the command.
    ran = items_kit._tool("m-02", "c", input=command)
    ran["content"] = f"Tool: {command}"
    refused = items_kit._tool("m-03", "d")
    refused["content"] = f"Refused: {command} — not allowed"
    named = items_kit._tool("m-04", "e", tool_name="execute_bash")
    named["content"] = f"Tool: {command}"
    reading.slots["c1"].messages = [items_kit._msg("user", "go", "m-01"), ran, refused, named]
    with owner_view(), always_scan():
        _, body = await _items(reading, "ssm", reading.chat, query)
    items_kit._valid(body)
    assert "private-notes" not in json.dumps(body)
    calls = [item for item in body["data"] if item["type"] == "mcp_call"]
    assert {call["name"] for call in calls} == {"execute_bash", crew_api_teammate.NO_NAME}
    status, listed = await _listed(reading, "ssm")
    assert status == 200
    assert "private-notes" not in json.dumps(listed)
    with owner_view():
        _, body = await _items(reading, "owner", reading.chat, query)
    assert "private-notes" in json.dumps(body)


def _cut_titles() -> dict[str, str]:
    """A chat title from each writer that cuts one, its cut inside a credential, the
    owner's redaction off."""
    token = github_classic()
    with owner_view():
        first = [{"role": "user", "content": f"https://host.example/{'p' * 18}/{token}"}]
        titles = {
            "first message": chat_title._fallback_title_from_messages(first),
            "generated": chat_title._validate_title_reply("Fix " + "y" * 54 + " " + token),
            "typed": ("x" * 179 + " " + token)[:200],
        }
    with always_scan():
        # Cut while redaction was off, then redacted: it is short again.
        whole = "".join(f"{github_classic(seed=n)} " for n in range(2, 6))
        typed = (whole + "z" * 15 + " " + token)[:200]
        titles["typed, then redacted"] = redact_credentials(typed)[0]
    return titles


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["first message", "generated", "typed", "typed, then redacted"])
async def test_a_chat_title_that_may_have_been_cut_is_null(listing, case) -> None:
    title = _cut_titles()[case]
    assert github_classic()[:12] in title
    listing.slots["c1"].title = title
    (row,) = [row for row in listing.rows if row["key"] == "c1"]
    row["title"] = title
    with owner_view(), always_scan():
        status, body = await _listed(listing, "ssm")
    assert status == 200
    list_kit._valid(body)
    assert _titles(body) == {None, "Plan 2", "Plan 3"}
    assert github_classic()[:12] not in json.dumps(body)


# ── off the loop ─────────────────────────────────────────────────────────────


def _recording(threads: list[int], real: Any) -> Any:
    """*real*, adding the thread of each call to *threads*."""

    def recorded(*args: Any) -> Any:
        threads.append(threading.get_ident())
        return real(*args)

    return recorded


@pytest.mark.asyncio
async def test_the_passes_over_a_whole_transcript_run_off_the_loop(reading, monkeypatch) -> None:
    withheld: list[int] = []
    cut: list[int] = []
    monkeypatch.setattr(
        crew_api_teammate, "for_teammate", _recording(withheld, crew_api_teammate.for_teammate)
    )
    monkeypatch.setattr(
        crew_api_chat_items,
        "_within_budget",
        _recording(cut, crew_api_chat_items._within_budget),
    )
    assert (await _items(reading, "ssm", reading.chat, "order=asc&limit=1"))[0] == 200
    assert len(withheld) == len(cut) == 1
    assert threading.get_ident() not in withheld + cut


@pytest.mark.asyncio
async def test_the_whole_lists_validator_is_made_off_the_loop(listing, monkeypatch) -> None:
    hashed: list[int] = []
    monkeypatch.setattr(
        crew_api_chats, "weak_content_etag", _recording(hashed, crew_api_chats.weak_content_etag)
    )
    assert (await _listed(listing, "ssm", "limit=1"))[0] == 200
    assert len(hashed) == 1
    assert threading.get_ident() not in hashed


# ── nothing else opened ──────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("who", EVERY_TEAMMATE)
async def test_a_chats_stream_stays_the_owners(reading, who) -> None:
    request = items_kit._request(reading, reading.chat)
    _publish(request, who)
    # The same chat's items are served to them.
    assert (await _items(reading, who, reading.chat))[0] == 200
    response = await crew_api_chat_stream_route.api_chat_stream(request)
    assert response.status == 403
    assert json.loads(response.body)["error"]["code"] == "owner_only"


def test_a_teammates_routes_are_reads_the_owner_gate_covers() -> None:
    assert crew_api_teammate.ROUTES
    for method, path in crew_api_teammate.ROUTES:
        assert method == "GET" and path in crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES


@pytest.mark.parametrize("path", ["/v1/crew/chats", "/v1/crew/chats/chat_0/items"])
def test_the_chat_reads_are_not_owner_only_for_teammates(path) -> None:
    request = SimpleNamespace(path=path, method="GET")
    assert not teammate_access.is_owner_only_for_teammates(request)


def test_only_the_two_handlers_ask_the_teammate_gate() -> None:
    src = Path(crew_api_teammate.__file__).parent
    asking = {
        path.name
        for path in src.rglob("*.py")
        if "chat_reader_refusal" in path.read_text(encoding="utf-8")
    }
    assert asking == {"crew_api_teammate.py", "crew_api_chats.py", "crew_api_chat_items.py"}


@pytest.mark.asyncio
async def test_capabilities_stay_the_owners(monkeypatch) -> None:
    _shared_crew_on(monkeypatch)
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=list_kit.OWNER)
    request = make_mocked_request("GET", crew_api_instance.CAPABILITIES_PATH, app=app)
    _publish(request, "ssm")
    assert (await crew_api_instance.api_capabilities(request)).status == 403

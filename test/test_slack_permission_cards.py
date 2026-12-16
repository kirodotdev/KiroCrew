"""The ``permissions`` tool: who may ask for a card, the compare step, and the press.

Only a turn the owner's own typed Slack message opened can ask for a card; every other
caller gets one fixed sentence, no waiting record and no post. Only the owner's press
on a waiting card stores anything. With sharing off, or nobody on the list, the tool
list equals the one built without this tool.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.config.paths import config_dir
from kiro_crew.slack import people
from kiro_crew.slack import permission_cards as cards
from kiro_crew.slack import permission_store as store
from kiro_crew.slack.turn_requester import mark_shared_session
from kiro_crew.testing.synthetic_credentials import aws_secret, github_classic

OWNER = "UOWNER0001"
ANA_ID, SAM_ID, ZOE_ID = "U0ANA00001", "U0SAM00002", "U0ZOE00003"
ANA, SAM, ZOE = "slack:U0ANA00001", "slack:U0SAM00002", "slack:U0ZOE00003"
OWNER_DM = "D0OWNERDM1"
ROOM = "C0ROOM0001"
THREAD = "1797000000.000100"
OWNER_NAME = "the Kiro Crew owner (<@UOWNER0001>)"

PEOPLE = {
    "version": 1,
    "people": {
        ANA: {"name": "Ana", "role": "member"},
        SAM: {"name": "Sam (docs)", "role": "guest"},
    },
}
LINES = {
    "version": 1,
    "everyone": ["may ask questions about the code"],
    "people": {SAM: ["may ask for PRs in the docs repo", "may ask for reviews"]},
}
SAMS = ("may ask for PRs in the docs repo", "may ask for reviews")
MAKE_SAM_A_MEMBER = {"action": "propose", "person": "Sam", "role": "member"}


def _cfg(*ids: str, enabled: bool = True) -> SimpleNamespace:
    shared = SimpleNamespace(enabled=enabled, user_ids=list(ids))
    return SimpleNamespace(slack=SimpleNamespace(shared_access=shared))


def _write(relpath: str, data: dict) -> None:
    path = config_dir() / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _records() -> tuple[bytes, bytes]:
    """Both records as they are on disk."""
    return tuple(  # type: ignore[return-value]
        (config_dir() / relpath).read_bytes()
        for relpath in (people.PEOPLE_RELPATH, store.PERMISSIONS_RELPATH)
    )


def _stored_role(key: str) -> dict:
    return json.loads((config_dir() / people.PEOPLE_RELPATH).read_text())["people"].get(key)


def _stored_lines(key: str) -> list:
    data = json.loads((config_dir() / store.PERMISSIONS_RELPATH).read_text())
    return data["everyone"] if key == "everyone" else data["people"].get(key, [])


class _Sessions:
    """The session manager's registry and key folding, which the lease read uses."""

    def __init__(self) -> None:
        self._sessions: dict[str, Any] = {}

    def _fold_key(self, key: str) -> str:
        return key

    def hold(self, key: str, task: Any) -> None:
        self._sessions[key] = SimpleNamespace(turn_owner=task)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Ana a member, Sam a guest with lines, a fake Slack client, and the owner."""
    from kiro_crew.slack import handler
    from kiro_crew.slack.code_channels import surface

    _write(people.PEOPLE_RELPATH, PEOPLE)
    _write(store.PERMISSIONS_RELPATH, LINES)
    cfg = _cfg(ANA_ID, SAM_ID, ZOE_ID)
    slack = MagicMock()
    slack.post_blocks = AsyncMock(return_value="1797000001.000200")
    slack.update_message = AsyncMock()
    slack.post_ephemeral = AsyncMock()
    slack.get_user_profile = AsyncMock(return_value={"real_name": "Zoe Park"})
    state = MagicMock()
    state._slots = {}
    log = MagicMock()
    monkeypatch.setattr(handler, "_orch_cfg", cfg)
    monkeypatch.setattr(handler, "is_owner", lambda user: user == OWNER)
    monkeypatch.setattr(handler, "get_dashboard_state", lambda: state)
    monkeypatch.setattr(surface, "slack", lambda: slack)
    monkeypatch.setattr(surface, "outbound_permitted", AsyncMock(return_value=True))
    monkeypatch.setattr(surface, "owner_name", lambda: OWNER_NAME)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: log)
    now = [1000.0]
    monkeypatch.setattr(cards, "clock", lambda: now[0])
    # The suite's own guard (``_reset_permission_cards``) forgets the openers and
    # the waiting cards before and after every test.
    return SimpleNamespace(
        cfg=cfg, slack=slack, state=state, sessions=_Sessions(), now=now, audit=log
    )


def _owner_opens(
    world: SimpleNamespace,
    key: str = "slack:1797000000.000100",
    *,
    user: str = OWNER,
    typed: bool = True,
    channel: str = OWNER_DM,
    post_thread_ts: str | None = THREAD,
) -> str:
    """A plain Slack door: this task holds *key*'s lease and notes its opening message."""
    world.sessions.hold(key, asyncio.current_task())
    cards.note_slack_opener(
        key,
        user,
        typed=typed,
        channel=channel,
        reply_ts=THREAD,
        post_thread_ts=post_thread_ts,
        sessions=world.sessions,
    )
    return key


def _card_text(world: SimpleNamespace) -> str:
    return world.slack.post_blocks.await_args.args[2]


def _press(card_id: str, *, user: str = OWNER, action: str = cards.SAVE_ACTION_ID, **over) -> dict:
    payload = {
        "channel": {"id": OWNER_DM},
        "user": {"id": user},
        "message": {"ts": "1797000001.000200", "thread_ts": THREAD},
        "actions": [{"action_id": action, "value": card_id}],
    }
    payload.update(over)
    return payload


async def _card(world: SimpleNamespace, body: dict, **opening: Any) -> str:
    """Ask for a card in the owner's own turn; the id its buttons carry."""
    key = _owner_opens(world, **opening)
    assert await cards.answer(key, body) == cards.CARD_POSTED_TEXT
    (card_id,) = cards._waiting
    return card_id


# --- who may ask ------------------------------------------------------------


def _request(payload: Any, *, session: str, internal_auth: bool = True) -> MagicMock:
    encoded = json.dumps(payload).encode()
    request = MagicMock()
    request.headers = {"X-Session-Key": session} if session else {}
    request.content_length = len(encoded)

    async def _chunks(size: int):
        for start in range(0, len(encoded), size):
            yield encoded[start : start + size]

    request.content = MagicMock()
    request.content.iter_chunked = _chunks
    request.can_read_body = True
    request.content_type = "application/json"
    request.charset = None
    request.get = lambda key, default=None: internal_auth if key == "internal_auth" else default
    return request


async def _route(session: str, body: dict = MAKE_SAM_A_MEMBER, **kwargs: Any) -> tuple[int, dict]:
    from kiro_crew.dashboard.handlers import permissions as route

    response = await route.api_slack_permissions(_request(body, session=session, **kwargs))
    return response.status, json.loads(response.body)


async def _parked() -> "asyncio.Task[Any]":
    """A task that stays running: some other turn."""
    task = asyncio.ensure_future(asyncio.Event().wait())
    await asyncio.sleep(0)
    return task


async def _dashboard_typed(world: SimpleNamespace) -> str:
    return "dashboard:chat-1"


async def _dashboard_typed_in_a_linked_chat(world: SimpleNamespace) -> str:
    """The owner's Slack message opened an earlier turn; now a dashboard turn runs."""
    slack_turn, typed_turn = await _parked(), await _parked()
    slot = SimpleNamespace(key="chat-9", linked_session_key="", task=typed_turn)
    world.state._slots = {"chat-9": slot}
    cards.note_slack_opener(
        "dashboard:chat-9",
        OWNER,
        typed=True,
        channel=ROOM,
        reply_ts=THREAD,
        post_thread_ts=THREAD,
        task=slack_turn,
    )
    return "dashboard:chat-9"


async def _cron_turn(world: SimpleNamespace) -> str:
    return "cron:nightly-digest"


async def _wake_on_the_owners_slack_session(world: SimpleNamespace) -> str:
    """The owner's turn ended; a nudge took the session's lease in its own task."""
    key = _owner_opens(world)
    world.sessions.hold(key, await _parked())
    return key


async def _after_the_owners_turn_ended(world: SimpleNamespace) -> str:
    key = _owner_opens(world)
    world.sessions.hold(key, None)
    return key


async def _sub_agent(world: SimpleNamespace) -> str:
    return "subagent:a1b2c3"


async def _telegram(world: SimpleNamespace) -> str:
    return "telegram:1001"


async def _a_bot(world: SimpleNamespace) -> str:
    return "dashboard:bot-ops"


async def _a_listed_persons_slack_turn(world: SimpleNamespace) -> str:
    return _owner_opens(world, user=SAM_ID)


async def _a_members_slack_turn(world: SimpleNamespace) -> str:
    return _owner_opens(world, user=ANA_ID)


async def _a_buttons_answer(world: SimpleNamespace) -> str:
    return _owner_opens(world, typed=False)


async def _the_owners_turn_in_a_marked_session(world: SimpleNamespace) -> str:
    key = _owner_opens(world)
    mark_shared_session(key)
    return key


async def _a_listed_person_after_the_owner(world: SimpleNamespace) -> str:
    """Sam's message opens the next turn on the session the owner's turn ran on."""
    key = _owner_opens(world)
    return _owner_opens(world, key, user=SAM_ID)


_OTHER_CALLERS = [
    _dashboard_typed,
    _dashboard_typed_in_a_linked_chat,
    _cron_turn,
    _wake_on_the_owners_slack_session,
    _after_the_owners_turn_ended,
    _sub_agent,
    _telegram,
    _a_bot,
    _a_listed_persons_slack_turn,
    _a_members_slack_turn,
    _a_buttons_answer,
    _the_owners_turn_in_a_marked_session,
    _a_listed_person_after_the_owner,
]


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", _OTHER_CALLERS, ids=lambda f: f.__name__.strip("_"))
@pytest.mark.parametrize(
    "body",
    [
        MAKE_SAM_A_MEMBER,
        {"action": "propose", "person": "Sam", "line": "may deploy", "replaces": []},
        {"action": "list"},
        {"action": "move", "items": [{"lesson": "l1", "person": "Sam", "role": "member"}]},
    ],
    ids=["role", "line", "list", "move"],
)
async def test_a_turn_slack_did_not_open_cannot_ask_for_a_card(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, caller: Any, body: dict
) -> None:
    from kiro_crew.dashboard.handlers import permissions as route

    monkeypatch.setattr(route, "session_key_is_attested", lambda request, key: True)
    session = await caller(world)
    before = _records()

    status, answer = await _route(session, body)

    assert (status, answer) == (200, {"ok": True, "text": cards.NOT_OWNER_TURN_TEXT})
    assert cards._waiting == {}
    assert world.slack.mock_calls == []
    assert _records() == before
    for task in asyncio.all_tasks() - {asyncio.current_task()}:
        task.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("session", "internal_auth", "attested"),
    [("", True, True), ("slack:1797000000.000100", False, True), ("slack:x", True, False)],
    ids=["no-session-key", "no-internal-authority", "not-attested"],
)
async def test_a_caller_whose_session_is_not_attested_gets_the_same_sentence(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, session, internal_auth, attested
) -> None:
    from kiro_crew.dashboard.handlers import permissions as route

    monkeypatch.setattr(route, "session_key_is_attested", lambda request, key: attested)
    _owner_opens(world)
    before = _records()

    status, answer = await _route(session, internal_auth=internal_auth)

    assert status == 403
    assert answer["text"] == cards.NOT_OWNER_TURN_TEXT
    assert cards._waiting == {} and world.slack.mock_calls == [] and _records() == before


@pytest.mark.asyncio
async def test_the_owners_own_slack_turn_gets_a_card_and_nothing_is_stored(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.handlers import permissions as route

    monkeypatch.setattr(route, "session_key_is_attested", lambda request, key: True)
    session = _owner_opens(world)
    before = _records()

    status, answer = await _route(session)

    assert (status, answer) == (200, {"ok": True, "text": cards.CARD_POSTED_TEXT})
    assert len(cards._waiting) == 1
    world.slack.post_blocks.assert_awaited_once()
    assert world.slack.post_blocks.await_args.args[0] == OWNER_DM
    assert world.slack.post_blocks.await_args.kwargs == {"thread_ts": THREAD}
    assert _records() == before


@pytest.mark.asyncio
async def test_the_owners_slack_message_in_a_linked_chat_gets_a_card_while_its_turn_runs(
    world: SimpleNamespace,
) -> None:
    turn = await _parked()
    slot = SimpleNamespace(key="chat-9", linked_session_key="", task=turn)
    world.state._slots = {"chat-9": slot}
    cards.note_slack_opener(
        "dashboard:chat-9",
        OWNER,
        typed=True,
        channel=ROOM,
        reply_ts=THREAD,
        post_thread_ts=THREAD,
        task=turn,
    )

    assert await cards.answer("dashboard:chat-9", MAKE_SAM_A_MEMBER) == cards.CARD_POSTED_TEXT

    turn.cancel()
    await asyncio.sleep(0)
    cards._waiting.clear()
    assert await cards.answer("dashboard:chat-9", MAKE_SAM_A_MEMBER) == cards.NOT_OWNER_TURN_TEXT
    assert cards._waiting == {}


@pytest.mark.asyncio
async def test_a_turn_that_ends_while_the_card_is_prepared_posts_nothing(
    world: SimpleNamespace,
) -> None:
    key = _owner_opens(world)

    async def _turn_ends_meanwhile(user_id: str) -> dict:
        world.sessions.hold(key, None)
        return {}

    world.slack.get_user_profile = AsyncMock(side_effect=_turn_ends_meanwhile)
    body = {"action": "propose", "person": f"<@{ZOE_ID}>", "role": "member"}

    assert await cards.answer(key, body) == cards.NOT_OWNER_TURN_TEXT
    world.slack.post_blocks.assert_not_awaited()
    assert cards._waiting == {}


async def _route_linked(world: SimpleNamespace, user: str, turn: asyncio.Event) -> MagicMock:
    """Route *user*'s Slack reply into a linked dashboard slot, its turn parked on *turn*."""
    from unittest.mock import PropertyMock, patch

    from kiro_crew.slack import handler

    async def _parked_turn(*_a: Any, **_k: Any) -> None:
        await turn.wait()

    slot = MagicMock()
    type(slot).running = PropertyMock(return_value=False)
    slot.key = "slot1"
    slot.linked_session_key = "slack:t1"
    slot._queue = []
    ds = MagicMock()
    ds.get_linked_slot = MagicMock(return_value=slot)
    ds._background_tasks = set()
    world.state._slots = {"slot1": slot}
    listed = (ANA_ID, SAM_ID)
    with (
        patch.object(handler, "_dashboard_state", ds),
        # The route reads channel settings the made-up sharing config does not hold.
        patch.object(handler, "_orch_cfg", None),
        patch.object(handler, "is_allowed_user", side_effect=lambda u: u == OWNER),
        patch.object(handler, "is_shared_user", side_effect=lambda u: u in listed),
        patch.object(handler, "is_shared_listed", side_effect=lambda u: u in listed),
        patch.object(handler, "shared_user_refused_for_session", AsyncMock(return_value=False)),
        patch("kiro_crew.slack.code_channels.routing.shared_user_refused_in", return_value=False),
        patch(
            "kiro_crew.slack.code_channels.routing.shared_user_refused_unbound",
            AsyncMock(return_value=False),
        ),
        patch("kiro_crew.dashboard.chat._run_chat", side_effect=_parked_turn),
    ):
        outcome = await handler.route_linked_thread(
            "make Sam a member", "slack:t1", user, ROOM, world.slack, "t1"
        )
    assert outcome is handler.LinkedRoute.ROUTED
    return slot


@pytest.mark.asyncio
async def test_the_linked_door_notes_the_owners_message_for_as_long_as_its_turn_runs(
    world: SimpleNamespace,
) -> None:
    turn = asyncio.Event()
    slot = await _route_linked(world, OWNER, turn)

    opener = cards.owner_turn("slack:t1")
    assert opener is not None
    assert (opener.channel, opener.reply_ts, opener.post_thread_ts) == (ROOM, "t1", "t1")

    turn.set()
    await slot.task
    assert cards.owner_turn("slack:t1") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", [ANA_ID, SAM_ID])
async def test_the_linked_door_notes_nobody_for_a_listed_persons_message(
    world: SimpleNamespace, sender: str
) -> None:
    turn = asyncio.Event()
    slot = await _route_linked(world, sender, turn)

    assert cards.owner_turn("slack:t1") is None

    turn.set()
    await slot.task


def test_each_slack_door_notes_the_opening_message() -> None:
    """The three doors that note a turn for the session mark note it for the tool too."""
    import inspect

    from kiro_crew.slack import transport_dispatch
    from kiro_crew.slack.handler_runtime import inbound, turn

    for door in (turn, transport_dispatch, inbound):
        assert inspect.getsource(door).count("note_slack_opener(") == 1, door.__name__


def test_a_card_button_is_not_one_a_listed_person_may_press() -> None:
    from kiro_crew.slack.shared_access import shared_action_permitted

    assert not any(shared_action_permitted(action) for action in cards.ACTION_IDS)


def test_the_route_is_internal_only_and_its_arrival_marks_are_recorded() -> None:
    from kiro_crew.dashboard.server_internal_paths import _STRICT_INTERNAL_API_PATHS
    from kiro_crew.dashboard.shared_turn import _judged_route

    assert "/api/slack/permissions" in _STRICT_INTERNAL_API_PATHS
    assert _judged_route("POST", "/api/slack/permissions")
    assert not _judged_route("GET", "/api/slack/permissions")
    assert not _judged_route("POST", "/api/slack/shared-access")


# --- where a card may land --------------------------------------------------


@pytest.mark.asyncio
async def test_the_list_is_answered_only_in_the_owners_dm(world: SimpleNamespace) -> None:
    key = _owner_opens(world, channel=ROOM)
    assert await cards.answer(key, {"action": "list"}) == cards.ASK_IN_DM_TEXT

    key = _owner_opens(world, "slack:D0OWNERDM1", channel=OWNER_DM)
    text = await cards.answer(key, {"action": "list"})

    assert text.splitlines() == [
        "Roles and permission lines for Slack shared access:",
        "Ana: member",
        "Sam (docs): guest, 2 of 5 lines, 51 of 500 characters",
        "  1. may ask for PRs in the docs repo",
        "  2. may ask for reviews",
        "<@U0ZOE00003> (no stored name): guest, no lines of their own",
        "Everyone on the shared list: 1 of 5 lines, 32 of 400 characters",
        "  1. may ask questions about the code",
    ]
    assert ANA_ID not in text and SAM_ID not in text
    world.slack.post_blocks.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_card_is_not_posted_at_a_channels_top_level(world: SimpleNamespace) -> None:
    key = _owner_opens(world, channel=ROOM, post_thread_ts=None)

    assert await cards.answer(key, MAKE_SAM_A_MEMBER) == cards.ASK_IN_THREAD_TEXT
    assert cards._waiting == {} and world.slack.mock_calls == []


@pytest.mark.asyncio
async def test_a_card_at_the_top_level_of_the_owners_dm_is_posted(world: SimpleNamespace) -> None:
    await _card(world, MAKE_SAM_A_MEMBER, post_thread_ts=None)

    assert world.slack.post_blocks.await_args.kwargs == {"thread_ts": None}


@pytest.mark.asyncio
async def test_a_post_that_fails_leaves_no_waiting_card(world: SimpleNamespace) -> None:
    world.slack.post_blocks = AsyncMock(side_effect=RuntimeError("made-up Slack error"))
    key = _owner_opens(world)

    assert await cards.answer(key, MAKE_SAM_A_MEMBER) == cards.POST_FAILED_TEXT
    assert cards._waiting == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [None, [], {"action": "delete"}, {"person": "Sam"}, "list"])
async def test_a_request_that_is_no_action_is_answered_and_posts_nothing(
    world: SimpleNamespace, body: Any
) -> None:
    key = _owner_opens(world)

    assert await cards.answer(key, body) == cards.BAD_REQUEST_TEXT
    assert cards._waiting == {} and world.slack.mock_calls == []


# --- the role card ----------------------------------------------------------


@pytest.mark.asyncio
async def test_the_role_card_names_the_person_three_ways_and_the_change(
    world: SimpleNamespace,
) -> None:
    await _card(world, MAKE_SAM_A_MEMBER)

    assert _card_text(world).splitlines() == [
        "Role change for <@U0SAM00002> (U0SAM00002)",
        "Stored name: Sam (docs)",
        "Now: guest",
        "New: member",
        cards.MEMBER_NOTE,
        "Press Save only if you asked for this.",
        f"Nothing is saved until {OWNER_NAME} presses Save. This card lapses in 1 hour.",
    ]
    blocks = world.slack.post_blocks.await_args.args[1]
    assert [e["action_id"] for e in blocks[-1]["elements"]] == [
        cards.SAVE_ACTION_ID,
        cards.CANCEL_ACTION_ID,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "answer"),
    [
        ({"person": "Sam", "role": "owner"}, cards.ROLE_UNKNOWN_TEXT),
        ({"person": "Sam", "role": "admin"}, cards.ROLE_UNKNOWN_TEXT),
        ({"person": "Sam", "role": ["member"]}, cards.ROLE_UNKNOWN_TEXT),
        ({"person": "everyone", "role": "member"}, cards.ROLE_EVERYONE_TEXT),
        ({"person": "Sam", "role": "guest"}, "No change: Sam (docs) is already a guest."),
        ({"person": "Ana", "role": "member"}, "No change: Ana is already a member."),
        ({"person": "Sam", "role": "member", "line": "may deploy"}, cards.ONE_CHANGE_TEXT),
        ({"person": "Sam", "role": "member", "replaces": [1]}, cards.ONE_CHANGE_TEXT),
        ({"person": "Sam"}, cards.NOTHING_ASKED_TEXT),
        ({"person": "Sam", "replaces": []}, cards.NOTHING_ASKED_TEXT),
    ],
)
async def test_a_role_ask_that_changes_nothing_or_is_not_allowed_gets_a_note_and_no_card(
    world: SimpleNamespace, body: dict, answer: str
) -> None:
    key = _owner_opens(world)

    assert await cards.answer(key, {"action": "propose", **body}) == answer
    assert cards._waiting == {} and world.slack.mock_calls == []


@pytest.mark.asyncio
async def test_the_owners_press_stores_the_role_and_redraws_the_card_without_buttons(
    world: SimpleNamespace,
) -> None:
    card_id = await _card(world, MAKE_SAM_A_MEMBER)
    lines_before = _records()[1]

    assert await cards.handle_press(None, _press(card_id)) is True

    assert _stored_role(SAM) == {"name": "Sam (docs)", "role": "member"}
    assert _records()[1] == lines_before
    channel, ts, text, blocks = world.slack.update_message.await_args.args
    assert (channel, ts) == (OWNER_DM, "1797000001.000200")
    assert text.endswith(f"*{cards.SAVED_TEXT}*")
    assert [block["type"] for block in blocks] == ["section"] * 4
    assert cards._waiting == {}


@pytest.mark.asyncio
async def test_a_first_role_card_by_mention_offers_slacks_name_and_the_press_stores_it(
    world: SimpleNamespace,
) -> None:
    card_id = await _card(world, {"action": "propose", "person": f"<@{ZOE_ID}>", "role": "member"})

    assert _card_text(world).splitlines()[:5] == [
        "Role change for <@U0ZOE00003> (U0ZOE00003)",
        "Stored name: (none)",
        "Now: guest",
        "New: member",
        "Name to store: Zoe Park (their own Slack name; they can change it, the stored one stays)",
    ]
    await cards.handle_press(None, _press(card_id))
    assert _stored_role(ZOE) == {"name": "Zoe Park", "role": "member"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "profile",
    [{"real_name": "Zoe <@U0ANA00001>"}, {"real_name": "everyone"}, {"real_name": "x" * 81}, {}],
)
async def test_a_slack_name_that_may_not_be_stored_is_not_offered(
    world: SimpleNamespace, profile: dict
) -> None:
    world.slack.get_user_profile = AsyncMock(return_value=profile)
    card_id = await _card(world, {"action": "propose", "person": f"<@{ZOE_ID}>", "role": "member"})

    assert "Name to store" not in _card_text(world)
    await cards.handle_press(None, _press(card_id))
    assert _stored_role(ZOE) == {"name": "", "role": "member"}


@pytest.mark.asyncio
async def test_a_stored_name_is_never_replaced_by_slacks(world: SimpleNamespace) -> None:
    card_id = await _card(world, {"action": "propose", "person": f"<@{SAM_ID}>", "role": "member"})

    world.slack.get_user_profile.assert_not_awaited()
    assert "Name to store" not in _card_text(world)
    await cards.handle_press(None, _press(card_id))
    assert _stored_role(SAM) == {"name": "Sam (docs)", "role": "member"}


# --- the press --------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_listed_persons_press_is_refused_before_any_handler_runs(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.slack import handler, interactions
    from kiro_crew.slack.shared_access import SHARED_OWNER_ONLY_TEXT

    card_id = await _card(world, MAKE_SAM_A_MEMBER)
    before = _records()
    pressed = AsyncMock()
    monkeypatch.setattr(cards, "handle_press", pressed)
    monkeypatch.setattr(interactions, "prime_shared_user", AsyncMock())
    monkeypatch.setattr(interactions, "is_allowed_user", lambda user: user == OWNER)
    monkeypatch.setattr(interactions, "is_shared_user", lambda user: user == ANA_ID)
    monkeypatch.setattr(interactions, "is_shared_listed", lambda user: user == ANA_ID)
    monkeypatch.setattr(handler, "is_shared_listed", lambda user: user == ANA_ID)
    monkeypatch.setattr(interactions, "_orch", SimpleNamespace(slack=world.slack))

    await interactions.dispatch(_press(card_id, user=ANA_ID, type="block_actions"))

    pressed.assert_not_awaited()
    world.slack.post_ephemeral.assert_awaited_once_with(OWNER_DM, ANA_ID, SHARED_OWNER_ONLY_TEXT)
    assert _records() == before and card_id in cards._waiting


@pytest.mark.asyncio
@pytest.mark.parametrize("presser", [ANA_ID, SAM_ID, "U0STRANGER", ""])
async def test_only_the_owners_press_stores_anything(world: SimpleNamespace, presser: str) -> None:
    card_id = await _card(world, MAKE_SAM_A_MEMBER)
    before = _records()

    await cards.handle_press(None, _press(card_id, user=presser))

    assert _records() == before
    assert card_id in cards._waiting
    world.slack.update_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancel_stores_nothing_and_ends_the_card(world: SimpleNamespace) -> None:
    card_id = await _card(world, MAKE_SAM_A_MEMBER)
    before = _records()

    await cards.handle_press(None, _press(card_id, action=cards.CANCEL_ACTION_ID))

    assert _records() == before and cards._waiting == {}
    assert world.slack.update_message.await_args.args[2].endswith(f"*{cards.CANCELLED_TEXT}*")
    await cards.handle_press(None, _press(card_id))
    assert _records() == before


async def _second_press(world: SimpleNamespace, card_id: str) -> None:
    await cards.handle_press(None, _press(card_id))
    _write(people.PEOPLE_RELPATH, PEOPLE)
    world.slack.update_message.reset_mock()


async def _lapsed(world: SimpleNamespace, card_id: str) -> None:
    world.now[0] += cards.LAPSE_SECS


async def _after_a_restart(world: SimpleNamespace, card_id: str) -> None:
    cards.reset()


@pytest.mark.asyncio
@pytest.mark.parametrize("spent", [_second_press, _lapsed, _after_a_restart])
async def test_a_second_a_lapsed_and_a_post_restart_press_store_nothing(
    world: SimpleNamespace, spent: Any
) -> None:
    card_id = await _card(world, MAKE_SAM_A_MEMBER)
    await spent(world, card_id)
    before = _records()

    await cards.handle_press(None, _press(card_id))

    assert _records() == before
    world.slack.update_message.assert_not_awaited()
    assert world.slack.post_ephemeral.await_args.args[2] == cards.LAPSED_TEXT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "elsewhere",
    [{"message": {"ts": "1797000009.000900"}}, {"channel": {"id": ROOM}}, {"message": {}}],
    ids=["another-message", "another-channel", "no-message"],
)
async def test_a_button_on_any_message_but_the_card_itself_stores_nothing(
    world: SimpleNamespace, elsewhere: dict
) -> None:
    card_id = await _card(world, MAKE_SAM_A_MEMBER)
    before = _records()

    await cards.handle_press(None, _press(card_id, **elsewhere))

    assert _records() == before
    assert card_id in cards._waiting


async def _role_changed(world: SimpleNamespace) -> None:
    assert people.set_role(SAM, "member") == people.OK


async def _removed_from_the_list(world: SimpleNamespace) -> None:
    world.cfg.slack.shared_access.user_ids.remove(SAM_ID)


async def _sharing_switched_off(world: SimpleNamespace) -> None:
    world.cfg.slack.shared_access.enabled = False


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [_role_changed, _removed_from_the_list, _sharing_switched_off])
async def test_a_press_after_the_stored_value_or_the_list_changed_stores_nothing(
    world: SimpleNamespace, change: Any
) -> None:
    card_id = await _card(world, MAKE_SAM_A_MEMBER)
    await change(world)
    before = _records()

    await cards.handle_press(None, _press(card_id))

    assert _records() == before
    assert world.slack.update_message.await_args.args[2].endswith(f"*{cards.STALE_TEXT}*")


@pytest.mark.asyncio
async def test_a_record_that_cannot_be_read_is_not_written_over(world: SimpleNamespace) -> None:
    card_id = await _card(world, MAKE_SAM_A_MEMBER)
    (config_dir() / people.PEOPLE_RELPATH).write_text("{not json", encoding="utf-8")
    before = _records()

    await cards.handle_press(None, _press(card_id))

    assert _records() == before
    assert world.slack.update_message.await_args.args[2].endswith(f"*{cards.NOT_SAVED_TEXT}*")


# --- the compare step -------------------------------------------------------


def _line(line: str | None = None, **more: Any) -> dict:
    body = {"action": "propose", "person": "Sam", **more}
    if line is not None:
        body["line"] = line
    return body


@pytest.mark.asyncio
async def test_the_first_answer_gives_the_numbered_lines_and_makes_no_card(
    world: SimpleNamespace,
) -> None:
    key = _owner_opens(world)

    text = await cards.answer(key, _line("may ask for PRs in every repo"))

    assert text.splitlines()[:6] == [
        "Lines for Sam (docs) (2 of 5 lines, 51 of 500 characters):",
        "1. may ask for PRs in the docs repo",
        "2. may ask for reviews",
        "Lines for everyone on the shared list:",
        "3. (everyone) may ask questions about the code",
        "Nothing was changed. Compare the new line with each line above, then call this "
        "tool again with the same person and line, and:",
    ]
    assert SAM_ID not in text
    assert cards._waiting == {} and world.slack.mock_calls == []


@pytest.mark.asyncio
async def test_a_wider_line_goes_on_a_card_with_now_goes_comes_and_after(
    world: SimpleNamespace,
) -> None:
    card_id = await _card(world, _line("may ask for PRs in every repo", replaces=[1]))

    assert _card_text(world).splitlines() == [
        "Permission lines for <@U0SAM00002> (U0SAM00002)",
        "Stored name: Sam (docs)",
        "Now (2 of 5 lines, 51 of 500 characters):",
        "1. may ask for PRs in the docs repo",
        "2. may ask for reviews",
        "Goes:",
        "1. may ask for PRs in the docs repo",
        "Comes:",
        "may ask for PRs in every repo",
        "A line goes and a line comes. Read both.",
        "After (2 of 5 lines, 48 of 500 characters):",
        "1. may ask for reviews",
        "2. may ask for PRs in every repo",
        "Lines only allow. They never forbid.",
        "Press Save only if you asked for this.",
        f"Nothing is saved until {OWNER_NAME} presses Save. This card lapses in 1 hour.",
    ]
    people_before = _records()[0]

    await cards.handle_press(None, _press(card_id))

    assert _stored_lines(SAM) == ["may ask for reviews", "may ask for PRs in every repo"]
    assert _stored_lines("everyone") == LINES["everyone"]
    assert _records()[0] == people_before


@pytest.mark.asyncio
async def test_a_new_line_with_nothing_to_replace_is_added(world: SimpleNamespace) -> None:
    card_id = await _card(world, _line("may ask for deploys to staging", replaces=[]))

    text = _card_text(world)
    assert "Goes:" not in text and cards.BOTH_TEXT not in text
    await cards.handle_press(None, _press(card_id))
    assert _stored_lines(SAM) == [*SAMS, "may ask for deploys to staging"]


@pytest.mark.asyncio
async def test_a_clean_up_only_removes(world: SimpleNamespace) -> None:
    card_id = await _card(world, _line(replaces=[2]))

    text = _card_text(world).splitlines()
    assert text[5:7] == ["Goes:", "2. may ask for reviews"]
    assert "Comes:" not in text
    await cards.handle_press(None, _press(card_id))
    assert _stored_lines(SAM) == ["may ask for PRs in the docs repo"]


@pytest.mark.asyncio
async def test_a_line_for_everyone_is_compared_with_the_everyone_lines(
    world: SimpleNamespace,
) -> None:
    body = {"action": "propose", "person": "everyone", "line": "may ask for drafts"}
    card_id = await _card(world, {**body, "replaces": []})

    assert _card_text(world).splitlines()[:3] == [
        "Permission lines for everyone on the shared list",
        "Now (1 of 5 lines, 32 of 400 characters):",
        "1. may ask questions about the code",
    ]
    await cards.handle_press(None, _press(card_id))
    assert _stored_lines("everyone") == ["may ask questions about the code", "may ask for drafts"]
    assert _stored_lines(SAM) == list(SAMS)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "answer"),
    [
        (
            _line("May ask for REVIEWS", replaces=[]),
            "No change. Line 2 already says this:\n2. may ask for reviews",
        ),
        (
            _line("may ask questions about the code", replaces=[]),
            "No change. Line 3 already says this:\n3. may ask questions about the code",
        ),
        (
            _line("may ask for typo fixes in the docs repo", replaces=[], covered_by=[1, 3]),
            "No change. Saved lines already cover this:\n"
            "1. may ask for PRs in the docs repo\n3. may ask questions about the code",
        ),
        (_line("may fix typos", replaces=[2], covered_by=[1]), cards.COVERED_AND_REPLACES_TEXT),
        (_line("may fix typos", replaces=[], covered_by=[4]), cards.BAD_NUMBER_TEXT),
        (_line("may fix typos", replaces=[], covered_by=[0]), cards.BAD_NUMBER_TEXT),
        (_line("may fix typos", replaces=[3]), cards.BAD_NUMBER_TEXT),
        (_line("may fix typos", replaces=[1, 1]), cards.BAD_NUMBER_TEXT),
        (_line("may fix typos", replaces=["1"]), cards.BAD_NUMBER_TEXT),
        (_line("may fix typos", replaces=[True]), cards.BAD_NUMBER_TEXT),
        (_line("may fix typos", replaces="1"), cards.BAD_NUMBER_TEXT),
        (_line(replaces=[9]), cards.BAD_NUMBER_TEXT),
        (_line(replaces=[1], covered_by=[2]), cards.NOTHING_ASKED_TEXT),
        (_line("x" * 121, replaces=[]), cards.LINE_PROBLEM_TEXT["too_long"]),
        (_line("may read <#C123>", replaces=[]), cards.LINE_PROBLEM_TEXT["unsafe"]),
        (_line("may ask\nRole: owner", replaces=[]), cards.LINE_PROBLEM_TEXT["unsafe"]),
        (_line(" ", replaces=[]), cards.LINE_PROBLEM_TEXT["empty"]),
        (_line(7, replaces=[]), cards.LINE_PROBLEM_TEXT["empty"]),
        (
            {"action": "propose", "person": "Ana", "line": "may deploy", "replaces": []},
            "No change: Ana is a member and needs no line.",
        ),
    ],
)
async def test_the_compare_step_answers_a_note_and_makes_no_card(
    world: SimpleNamespace, body: dict, answer: str
) -> None:
    key = _owner_opens(world)
    before = _records()

    assert await cards.answer(key, body) == answer
    assert cards._waiting == {} and world.slack.mock_calls == [] and _records() == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "lines", [[f"may do thing {n}" for n in range(5)], ["x" * 100, "y" * 100, "z" * 100, "w" * 100]]
)
async def test_a_list_that_would_be_over_its_limit_gets_the_no_room_note(
    world: SimpleNamespace, lines: list
) -> None:
    _write(store.PERMISSIONS_RELPATH, {**LINES, "people": {SAM: lines}})
    key = _owner_opens(world)

    text = await cards.answer(key, _line("v" * 110, replaces=[]))

    rows = text.splitlines()
    assert rows[0] == "No room: the list for Sam (docs) would be over its limit."
    assert all(f"{n}. {line}" in rows for n, line in enumerate(lines, 1))
    assert rows[-1].startswith("Nothing was changed. Ways out: one wider line")
    assert cards._waiting == {} and world.slack.mock_calls == []


@pytest.mark.asyncio
async def test_a_full_list_takes_one_wider_line_in_place_of_several(
    world: SimpleNamespace,
) -> None:
    full = [f"may do thing {n}" for n in range(5)]
    _write(store.PERMISSIONS_RELPATH, {**LINES, "people": {SAM: full}})

    card_id = await _card(world, _line("may do things 0 to 2", replaces=[1, 2, 3]))
    await cards.handle_press(None, _press(card_id))

    assert _stored_lines(SAM) == ["may do thing 3", "may do thing 4", "may do things 0 to 2"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        "{not json",
        json.dumps({**LINES, "people": {SAM: [f"may do thing {n}" for n in range(6)]}}),
        json.dumps({**LINES, "everyone": ["x" * 121]}),
    ],
    ids=["unreadable", "person-over-limit", "everyone-bad-line"],
)
async def test_lines_that_cannot_be_read_get_no_card(world: SimpleNamespace, bad: str) -> None:
    (config_dir() / store.PERMISSIONS_RELPATH).write_text(bad, encoding="utf-8")
    key = _owner_opens(world)

    assert await cards.answer(key, _line("may deploy", replaces=[])) == cards.UNCHECKABLE_TEXT
    assert cards._waiting == {} and world.slack.mock_calls == []


@pytest.mark.asyncio
async def test_a_press_after_the_lines_changed_stores_nothing(world: SimpleNamespace) -> None:
    card_id = await _card(world, _line("may ask for PRs in every repo", replaces=[1]))
    assert store.set_lines(SAM, ["may ask for reviews"]) == people.OK
    before = _records()

    await cards.handle_press(None, _press(card_id))

    assert _records() == before
    assert world.slack.update_message.await_args.args[2].endswith(f"*{cards.STALE_TEXT}*")


@pytest.mark.asyncio
async def test_a_person_named_by_a_linked_id_is_changed_in_the_entry_they_read_from(
    world: SimpleNamespace,
) -> None:
    """A link is read, never written: the write goes to the entry the link points at."""
    linked = {**PEOPLE, "people": {**PEOPLE["people"], ZOE: {"same_as": SAM}}}
    _write(people.PEOPLE_RELPATH, linked)

    card_id = await _card(world, {"action": "propose", "person": f"<@{ZOE_ID}>", "role": "member"})
    assert _card_text(world).splitlines()[:2] == [
        "Role change for <@U0SAM00002> (U0SAM00002)",
        "Stored name: Sam (docs)",
    ]
    await cards.handle_press(None, _press(card_id))

    assert _stored_role(SAM) == {"name": "Sam (docs)", "role": "member"}
    assert _stored_role(ZOE) == {"same_as": SAM}


def test_nothing_in_this_build_writes_a_link() -> None:
    import inspect

    from kiro_crew.dashboard.handlers import permissions as route
    from kiro_crew.mcp_tools import permissions as tool
    from kiro_crew.mcp_tools.catalog import permissions as catalog
    from kiro_crew.slack import person_resolver

    for module in (cards, person_resolver, route, tool, catalog):
        assert "same_as" not in inspect.getsource(module), module.__name__


# --- the waiting cards and the log ------------------------------------------


@pytest.mark.asyncio
async def test_the_waiting_cards_are_bounded_and_only_a_new_card_makes_room(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cards, "_TURN_CARDS_MAX", 10_000)
    key = _owner_opens(world)
    for _ in range(cards._WAITING_MAX):
        await cards.answer(key, MAKE_SAM_A_MEMBER)
    oldest, newest = list(cards._waiting)[0], list(cards._waiting)[-1]

    # A press on another card adds no card, so it ends no other card.
    await cards.handle_press(None, _press(newest, action=cards.CANCEL_ACTION_ID))
    assert oldest in cards._waiting

    for _ in range(6):
        await cards.answer(key, MAKE_SAM_A_MEMBER)
    assert len(cards._waiting) == cards._WAITING_MAX
    assert oldest not in cards._waiting


@pytest.mark.asyncio
async def test_one_turn_posts_a_bounded_number_of_cards(world: SimpleNamespace) -> None:
    key = _owner_opens(world)
    answers = [await cards.answer(key, MAKE_SAM_A_MEMBER) for _ in range(cards._TURN_CARDS_MAX + 3)]

    assert answers[: cards._TURN_CARDS_MAX] == [cards.CARD_POSTED_TEXT] * cards._TURN_CARDS_MAX
    assert answers[cards._TURN_CARDS_MAX :] == [cards.TOO_MANY_CARDS_TEXT] * 3
    assert world.slack.post_blocks.await_count == cards._TURN_CARDS_MAX


@pytest.mark.asyncio
async def test_stored_and_offered_text_is_drawn_as_written_with_no_markup(
    world: SimpleNamespace,
) -> None:
    """A line such as ``~may deploy~`` must not show struck through, as a line that goes."""
    await _card(world, _line("~may deploy to production~ *now*", replaces=[]))

    blocks = world.slack.post_blocks.await_args.args[1]
    kinds = [block["text"]["type"] for block in blocks[:-1]]
    assert kinds == ["mrkdwn", "plain_text", "mrkdwn"]
    assert blocks[0]["text"]["text"] == "Permission lines for <@U0SAM00002> (U0SAM00002)"
    assert "~may deploy to production~ *now*" in blocks[1]["text"]["text"]
    assert "Sam (docs)" in blocks[1]["text"]["text"]
    for block in (blocks[0], blocks[2]):
        assert "may deploy" not in block["text"]["text"] and "Sam" not in block["text"]["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "padded",
    ["may ask" + " " * 60 + "Goes: nothing", "may ask\u2800\u2800After:", "may ask\u3164for all"],
    ids=["run-of-spaces", "braille-blank", "hangul-filler"],
)
async def test_a_line_padded_so_its_tail_reads_as_a_row_gets_no_card(
    world: SimpleNamespace, padded: str
) -> None:
    key = _owner_opens(world)

    assert await cards.answer(key, _line(padded, replaces=[])) == cards.LINE_PROBLEM_TEXT["unsafe"]
    assert cards._waiting == {} and world.slack.mock_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "line",
    [
        f"may use the token {github_classic(seed=61)}",
        f"may deploy with aws_secret_access_key={aws_secret(seed=62)}",
    ],
    ids=["a-token", "a-secret-key-assignment"],
)
async def test_text_that_reads_as_a_credential_gets_no_card(
    world: SimpleNamespace, line: str
) -> None:
    """A card shows what Save stores, so text Slack's display pass redacts is not posted."""
    assert store.line_problem(line) == ""
    key = _owner_opens(world)
    before = _records()

    assert await cards.answer(key, _line(line, replaces=[])) == cards.CARD_TEXT_REFUSED_TEXT
    assert cards._waiting == {} and world.slack.mock_calls == [] and _records() == before

    # A stored line of that kind keeps every card for the person off Slack too, and
    # a refused card does not count against the turn's cards.
    _write(store.PERMISSIONS_RELPATH, {**LINES, "people": {SAM: [line]}})
    assert await cards.answer(key, _line("may ask for drafts", replaces=[])) == (
        cards.CARD_TEXT_REFUSED_TEXT
    )
    assert world.slack.mock_calls == []
    assert await cards.answer(key, MAKE_SAM_A_MEMBER) == cards.CARD_POSTED_TEXT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "slack_name",
    [
        "Sam (docs)",
        "sam",
        "Sam Jones",
        "Ana",
        "ANA  Lopez",
        "Zoe" + "\u2800" * 40 + "New: guest",
        f"Zoe {github_classic(seed=63)}",
    ],
)
async def test_a_slack_name_another_person_answers_to_or_a_padded_one_is_not_offered(
    world: SimpleNamespace, slack_name: str
) -> None:
    """A person sets their own Slack name: it must not take another person's stored name."""
    world.slack.get_user_profile = AsyncMock(return_value={"real_name": slack_name})
    card_id = await _card(world, {"action": "propose", "person": f"<@{ZOE_ID}>", "role": "member"})

    assert "Name to store" not in _card_text(world)
    await cards.handle_press(None, _press(card_id))
    assert _stored_role(ZOE) == {"name": "", "role": "member"}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["off", "empty"])
async def test_an_everyone_card_stores_nothing_once_nobody_is_shared_with(
    world: SimpleNamespace, change: str
) -> None:
    body = {"action": "propose", "person": "everyone", "line": "may ask for drafts"}
    card_id = await _card(world, {**body, "replaces": []})
    if change == "off":
        world.cfg.slack.shared_access.enabled = False
    else:
        world.cfg.slack.shared_access.user_ids.clear()
    before = _records()

    await cards.handle_press(None, _press(card_id))

    assert _records() == before
    assert world.slack.update_message.await_args.args[2].endswith(f"*{cards.STALE_TEXT}*")


@pytest.mark.asyncio
async def test_the_security_log_rows_hold_no_line_and_no_name(world: SimpleNamespace) -> None:
    card_id = await _card(world, _line("may ask for PRs in every repo", replaces=[1]))
    await cards.handle_press(None, _press(card_id))

    rows = [call.kwargs for call in world.audit.log_api_access.call_args_list]
    assert [(row["operation"], row["outcome"]) for row in rows] == [
        ("slack.permissions.card", "allowed"),
        ("slack.permissions.save", "allowed"),
    ]
    logged = json.dumps(rows)
    assert "may ask" not in logged and "Sam (docs)" not in logged
    assert SAM in rows[1]["resources"] and rows[1]["caller"] == OWNER


# --- the tool ---------------------------------------------------------------


def _tool(monkeypatch: pytest.MonkeyPatch, *, session: tuple[str, str], answer: Any):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import permissions as tool

    posted: list = []

    def _post(path, body=None, *, timeout=30, session_key=None):
        posted.append((path, body, session_key))
        return answer

    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda refusal: session)
    monkeypatch.setattr(mcp_core, "_post", _post)
    return tool, posted


def test_the_handler_posts_the_arguments_for_the_verified_session(monkeypatch) -> None:
    tool, posted = _tool(
        monkeypatch, session=("slack:t1", ""), answer={"ok": True, "text": "made-up answer"}
    )
    args = {"action": "propose", "person": "Sam", "line": "may x", "replaces": [], "extra": 1}

    assert tool.permissions("permissions", args) == "made-up answer"
    assert posted == [
        (
            "/api/slack/permissions",
            {"action": "propose", "person": "Sam", "line": "may x", "replaces": []},
            "slack:t1",
        )
    ]


def test_a_session_the_tool_cannot_verify_gets_the_fixed_sentence_and_posts_nothing(
    monkeypatch,
) -> None:
    tool, posted = _tool(monkeypatch, session=("", "made-up diagnosis"), answer={})

    assert tool.permissions("permissions", {"action": "list"}) == cards.NOT_OWNER_TURN_TEXT
    assert posted == []


@pytest.mark.parametrize(
    "answer", [{"transport_error": True, "error": "unreachable"}, "not a mapping", {"ok": True}]
)
def test_an_answer_with_no_text_says_nothing_was_changed(monkeypatch, answer) -> None:
    tool, _posted = _tool(monkeypatch, session=("slack:t1", ""), answer=answer)

    assert tool.permissions("permissions", {"action": "list"}).endswith("Nothing was changed.")


def test_the_tool_and_the_gateway_say_the_same_sentence_and_name() -> None:
    from kiro_crew.mcp_core_parts.identity import REFLEXIVE_TOOL_MODULES
    from kiro_crew.mcp_tools import permissions as tool
    from kiro_crew.mcp_tools.catalog import permissions as catalog

    assert catalog.NOT_OWNER_TURN_TEXT == cards.NOT_OWNER_TURN_TEXT
    assert catalog.TOOL_NAME == cards.TOOL_NAME == "permissions"
    assert list(tool.HANDLERS) == [cards.TOOL_NAME]
    assert "mcp_tools/permissions.py" in REFLEXIVE_TOOL_MODULES
    assert cards.MOVE_ASK == "move my permission lessons"


def _tool_lists(monkeypatch: pytest.MonkeyPatch, cfg: Any) -> tuple[list[dict], list[dict]]:
    """The full tool list under *cfg*, and main's: the same domains without this one."""
    from kiro_crew import mcp_tools
    from kiro_crew.config.loader import KiroCrewConfig

    if cfg is not None:
        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    built = mcp_tools.build_tool_list()
    monkeypatch.setattr(
        mcp_tools,
        "DOMAIN_MODULES",
        tuple(name for name in mcp_tools.DOMAIN_MODULES if name != "permissions"),
    )
    return built, mcp_tools.build_tool_list()


@pytest.mark.parametrize(
    "cfg",
    [None, _cfg(ANA_ID, SAM_ID, enabled=False), _cfg(), _cfg(enabled=False)],
    ids=["default-config", "sharing-off", "empty-list", "off-and-empty"],
)
def test_with_sharing_off_or_an_empty_list_the_tool_list_equals_mains(
    monkeypatch: pytest.MonkeyPatch, cfg: Any
) -> None:
    built, mains = _tool_lists(monkeypatch, cfg)

    assert built == mains
    assert "permissions" not in {tool["name"] for tool in built}


def test_with_people_on_the_list_the_tool_is_listed_with_a_short_description(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.mcp_tools.catalog import permissions as catalog

    built, mains = _tool_lists(monkeypatch, _cfg(ANA_ID, SAM_ID))

    (added,) = [tool for tool in built if tool not in mains]
    assert added["name"] == "permissions"
    assert [tool for tool in built if tool is not added] == mains
    assert len(added["description"]) <= catalog.DESCRIPTION_MAX
    assert "never as a lesson" in added["description"]


def test_a_config_that_cannot_be_read_lists_no_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.mcp_tools.catalog import permissions as catalog

    def _broken(cls):
        raise ValueError("made-up config error")

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_broken))

    assert catalog.advertised() == []


def test_the_names_only_list_keeps_the_name_as_a_switched_off_apps_tools_do() -> None:
    from kiro_crew import mcp_tools

    assert "permissions" in mcp_tools.build_tool_names()

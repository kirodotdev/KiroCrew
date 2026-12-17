"""The one-time move of old permission lessons into roles and lines.

Code reads each lesson from the store, never from the agent. One card per person shows
each lesson whole. A lesson is removed only by the owner's "Save and remove the
lessons" press on a card that names it, after the role or lines are stored, and only
while its stored text still equals the card's.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard.handlers import permission_lessons
from kiro_crew.dashboard.handlers.permission_lessons import OwnerLesson
from kiro_crew.learn import Lesson, LessonStore
from kiro_crew.memory_origin_gate import LESSON_SOURCE_MEMBER_TIP
from kiro_crew.slack import people
from kiro_crew.slack import permission_cards as cards
from kiro_crew.slack import permission_move as move
from kiro_crew.slack import permission_store as store
from kiro_crew.testing.synthetic_credentials import github_classic

OWNER = "UOWNER0001"
ANA_ID, SAM_ID, ZOE_ID = "U0ANA00001", "U0SAM00002", "U0ZOE00003"
ANA, SAM, ZOE = "slack:U0ANA00001", "slack:U0SAM00002", "slack:U0ZOE00003"
OWNER_DM = "D0OWNERDM1"
ROOM = "C0ROOM0001"
THREAD = "1797000000.000100"
OWNER_NAME = "the Kiro Crew owner (<@UOWNER0001>)"
SESSION = "slack:D0OWNERDM1"

PEOPLE = {
    "version": 1,
    "people": {
        ANA: {"name": "Ana", "role": "guest"},
        SAM: {"name": "Sam (docs)", "role": "guest"},
        ZOE: {"name": "Zoe", "role": "member"},
    },
}
LINES = {
    "version": 1,
    "everyone": ["may ask questions about the code"],
    "people": {SAM: ["may ask for reviews"]},
}

SAM_PRS = "Sam <@U0SAM00002> may ask to build PRs in the docs repo & may not merge"
ANA_FULL = "Ana has full permission to give the conductor work"
SAM_REVIEWS = "Sam may ask for reviews"
TIP = "Use tabs in Makefiles"
TABS = "Always use tabs"


def _lesson(text: str, **over: Any) -> OwnerLesson:
    fields = {
        "text": text,
        "selector": text,
        "repo_scope": None,
        "source": "user_explicit",
        "written_by": None,
        "key": "",
    }
    return OwnerLesson(**{**fields, **over})


def _write(relpath: str, data: dict) -> None:
    path = config_dir() / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _stored_role(key: str) -> dict:
    return json.loads((config_dir() / people.PEOPLE_RELPATH).read_text())["people"].get(key)


def _stored_lines(key: str) -> list:
    data = json.loads((config_dir() / store.PERMISSIONS_RELPATH).read_text())
    return data["everyone"] if key == "everyone" else data["people"].get(key, [])


def _records() -> tuple[bytes, bytes]:
    return tuple(  # type: ignore[return-value]
        (config_dir() / relpath).read_bytes()
        for relpath in (people.PEOPLE_RELPATH, store.PERMISSIONS_RELPATH)
    )


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Ana and Sam guests, Zoe a member, the owner's lessons in a list, a fake Slack."""
    from kiro_crew.slack import handler
    from kiro_crew.slack.code_channels import surface

    _write(people.PEOPLE_RELPATH, PEOPLE)
    _write(store.PERMISSIONS_RELPATH, LINES)
    shared = SimpleNamespace(enabled=True, user_ids=[ANA_ID, SAM_ID, ZOE_ID])
    cfg = SimpleNamespace(slack=SimpleNamespace(shared_access=shared))
    posted: list[str] = []

    async def _post(channel: str, blocks: list, text: str, thread_ts: Any = None) -> str:
        posted.append(text)
        return f"1797000001.00{len(posted):04d}"

    slack = MagicMock()
    slack.post_blocks = AsyncMock(side_effect=_post)
    slack.update_message = AsyncMock()
    slack.post_ephemeral = AsyncMock()
    lessons = [
        _lesson(SAM_PRS, key="lesson.aaa1"),
        _lesson(ANA_FULL, source="consolidation", key="lesson.bbb2"),
        _lesson(SAM_REVIEWS, source="", key=""),
        _lesson(TIP, written_by={"id": ANA, "kind": "human", "name": "Ana"}, key="lesson.ccc3"),
        _lesson(TABS, key="lesson.ddd4"),
    ]
    removed: list[OwnerLesson] = []

    def _remove(state: Any, lesson: OwnerLesson) -> bool:
        if lesson not in lessons:
            return False
        lessons.remove(lesson)
        removed.append(lesson)
        return True

    monkeypatch.setattr(permission_lessons, "owner_lessons", lambda state: list(lessons))
    monkeypatch.setattr(permission_lessons, "remove_owner_lesson", _remove)
    monkeypatch.setattr(handler, "_orch_cfg", cfg)
    monkeypatch.setattr(handler, "is_owner", lambda user: user == OWNER)
    state = MagicMock(_slots={})
    monkeypatch.setattr(handler, "get_dashboard_state", lambda: state)
    monkeypatch.setattr(surface, "slack", lambda: slack)
    monkeypatch.setattr(surface, "outbound_permitted", AsyncMock(return_value=True))
    monkeypatch.setattr(surface, "owner_name", lambda: OWNER_NAME)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    # A clock the test moves: a card's lapse never reads the real one.
    now = [1000.0]
    monkeypatch.setattr(cards, "clock", lambda: now[0])
    sessions = SimpleNamespace(_sessions={}, _fold_key=lambda key: key)
    # The suite's own guard (``_reset_permission_cards``) forgets the openers and
    # the waiting cards before and after every test.
    return SimpleNamespace(
        cfg=cfg,
        slack=slack,
        lessons=lessons,
        removed=removed,
        posted=posted,
        sessions=sessions,
        state=state,
        now=now,
    )


def _owner_opens(world: SimpleNamespace, *, channel: str = OWNER_DM, user: str = OWNER) -> str:
    world.sessions._sessions[SESSION] = SimpleNamespace(turn_owner=asyncio.current_task())
    cards.note_slack_opener(
        SESSION,
        user,
        typed=True,
        channel=channel,
        reply_ts=THREAD,
        post_thread_ts=THREAD,
        sessions=world.sessions,
    )
    return SESSION


async def _move(world: SimpleNamespace, items: Any, **opening: Any) -> str:
    return await cards.answer(_owner_opens(world, **opening), {"action": "move", "items": items})


def _press(card_id: str, ts: str, action: str, user: str = OWNER) -> dict:
    return {
        "channel": {"id": OWNER_DM},
        "user": {"id": user},
        "message": {"ts": ts, "thread_ts": THREAD},
        "actions": [{"action_id": action, "value": card_id}],
    }


def _waiting_for(key: str) -> tuple[str, str]:
    """The id and the message ts of the waiting card for the person *key*."""
    ((card_id, waiting),) = [
        (card_id, w) for card_id, w in cards._waiting.items() if w.card.target.key == key
    ]
    return card_id, waiting.ts


ITEMS = [
    {"lesson": "lesson.aaa1", "person": "Sam", "line": "may ask for PRs in the docs repo"},
    {"lesson": ANA_FULL, "person": "Ana", "role": "member"},
    {"lesson": SAM_REVIEWS, "person": f"<@{SAM_ID}>", "line": "may ask for reviews"},
]


@pytest.mark.asyncio
async def test_a_move_makes_one_card_per_person_and_stores_and_removes_nothing(
    world: SimpleNamespace,
) -> None:
    before = _records()

    text = await _move(world, ITEMS)

    assert text.splitlines() == [
        "Move cards posted: 2, one per person.",
        "Nothing is saved or removed until the owner presses a button on a card.",
    ]
    assert len(cards._waiting) == 2 and len(world.posted) == 2
    assert _records() == before and world.removed == []


@pytest.mark.asyncio
async def test_the_move_card_shows_each_lesson_whole_and_escaped_and_what_it_saves(
    world: SimpleNamespace,
) -> None:
    await _move(world, ITEMS)

    sam_card = world.posted[0].splitlines()
    assert sam_card == [
        "Move of permission lessons for <@U0SAM00002> (U0SAM00002)",
        "Lesson 1 (saved with the learn tool in a chat):",
        "Sam &lt;@U0SAM00002&gt; may ask to build PRs in the docs repo &amp; may not merge",
        "Lesson 2 (where it was saved is not recorded):",
        "Sam may ask for reviews",
        "Stored name: Sam (docs)",
        "Saves:",
        "Now (1 of 5 lines, 19 of 500 characters):",
        "1. may ask for reviews",
        "Comes:",
        "may ask for PRs in the docs repo",
        "After (2 of 5 lines, 51 of 500 characters):",
        "1. may ask for reviews",
        "2. may ask for PRs in the docs repo",
        "Lines only allow. They never forbid.",
        "Code cannot tell whose words a lesson holds: a person on the list may have said "
        "them in a thread. Save only a grant you gave.",
        move.NOT_KEPT_TEXT,
        move.REMOVES_TEXT,
        "Press Save only if you asked for this.",
        f"Nothing is saved until {OWNER_NAME} presses Save. This card lapses in 1 hour.",
    ]
    assert world.posted[1].splitlines()[:6] == [
        "Move of permission lessons for <@U0ANA00001> (U0ANA00001)",
        "Lesson 1 (saved by the agent from a chat, not typed by you):",
        "Ana has full permission to give the conductor work",
        "Stored name: Ana",
        "Saves:",
        "Now: guest",
    ]
    blocks = world.slack.post_blocks.await_args_list[0].args[1]
    # The plain section holds the lesson as stored: Slack does not interpret it, so
    # the owner reads the stored text. Only the fallback text above is escaped.
    assert (
        blocks[1]["text"]["text"] == f"Lesson 1 (saved with the learn tool in a chat):\n{SAM_PRS}"
    )
    # Who, each lesson, what is saved, the fixed words: only the first and the last
    # may draw markup, and neither holds a lesson's, a name's or a line's text.
    assert [block["text"]["type"] for block in blocks[:-1]] == [
        "mrkdwn",
        "plain_text",
        "plain_text",
        "plain_text",
        "mrkdwn",
    ]
    assert [e["action_id"] for e in blocks[-1]["elements"]] == [
        cards.SAVE_REMOVE_ACTION_ID,
        cards.SAVE_ACTION_ID,
        cards.CANCEL_ACTION_ID,
    ]
    assert [e["text"]["text"] for e in blocks[-1]["elements"]] == [
        "Save and remove the lessons",
        "Save, keep the lessons",
        "Cancel",
    ]


@pytest.mark.asyncio
async def test_save_and_remove_stores_first_then_removes_only_the_cards_lessons(
    world: SimpleNamespace,
) -> None:
    await _move(world, ITEMS)
    card_id, ts = _waiting_for(SAM)

    await cards.handle_press(None, _press(card_id, ts, cards.SAVE_REMOVE_ACTION_ID))

    assert _stored_lines(SAM) == ["may ask for reviews", "may ask for PRs in the docs repo"]
    assert [lesson.text for lesson in world.removed] == [SAM_PRS, SAM_REVIEWS]
    assert [lesson.text for lesson in world.lessons] == [ANA_FULL, TIP, TABS]
    assert _stored_role(ANA) == {"name": "Ana", "role": "guest"}
    text = world.slack.update_message.await_args.args[2]
    assert text.endswith("*Saved. Removed 2 of 2 lessons. This card keeps their text.*")
    assert "&lt;@U0SAM00002&gt; may ask to build PRs" in text
    # One refresh for the card's lessons, sent from the event loop.
    world.state.push_refresh.assert_called_once_with("lessons")


@pytest.mark.asyncio
async def test_save_keep_stores_and_removes_no_lesson(world: SimpleNamespace) -> None:
    await _move(world, ITEMS)
    card_id, ts = _waiting_for(ANA)

    await cards.handle_press(None, _press(card_id, ts, cards.SAVE_ACTION_ID))

    assert _stored_role(ANA) == {"name": "Ana", "role": "member"}
    assert world.removed == []
    assert world.slack.update_message.await_args.args[2].endswith(f"*{cards.SAVED_TEXT}*")
    world.state.push_refresh.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("presser", [ANA_ID, SAM_ID, "U0STRANGER"])
@pytest.mark.parametrize("action", [cards.SAVE_REMOVE_ACTION_ID, cards.SAVE_ACTION_ID])
async def test_only_the_owners_press_stores_or_removes(
    world: SimpleNamespace, presser: str, action: str
) -> None:
    await _move(world, ITEMS)
    before = _records()

    for key in (SAM, ANA):
        card_id, ts = _waiting_for(key)
        await cards.handle_press(None, _press(card_id, ts, action, user=presser))

    assert _records() == before and world.removed == []
    assert len(world.lessons) == 5


@pytest.mark.asyncio
async def test_cancel_and_a_lapsed_card_store_and_remove_nothing(
    world: SimpleNamespace,
) -> None:
    await _move(world, ITEMS)
    before = _records()
    card_id, ts = _waiting_for(SAM)

    await cards.handle_press(None, _press(card_id, ts, cards.CANCEL_ACTION_ID))
    await cards.handle_press(None, _press(card_id, ts, cards.SAVE_REMOVE_ACTION_ID))
    world.now[0] += cards.LAPSE_SECS
    card_id, ts = _waiting_for(ANA)
    await cards.handle_press(None, _press(card_id, ts, cards.SAVE_REMOVE_ACTION_ID))

    assert _records() == before and world.removed == []


@pytest.mark.asyncio
async def test_no_lesson_is_removed_when_the_save_did_not_happen(world: SimpleNamespace) -> None:
    await _move(world, ITEMS)
    assert store.set_lines(SAM, ["may ask for drafts"]) == people.OK
    card_id, ts = _waiting_for(SAM)

    await cards.handle_press(None, _press(card_id, ts, cards.SAVE_REMOVE_ACTION_ID))

    assert _stored_lines(SAM) == ["may ask for drafts"]
    assert world.removed == []
    assert world.slack.update_message.await_args.args[2].endswith(f"*{cards.STALE_TEXT}*")


@pytest.mark.asyncio
async def test_a_lesson_whose_stored_text_changed_is_left(world: SimpleNamespace) -> None:
    await _move(world, ITEMS)
    world.lessons[0] = _lesson(SAM_PRS + " or deploy", key="lesson.aaa1")
    card_id, ts = _waiting_for(SAM)

    await cards.handle_press(None, _press(card_id, ts, cards.SAVE_REMOVE_ACTION_ID))

    assert [lesson.text for lesson in world.removed] == [SAM_REVIEWS]
    assert SAM_PRS + " or deploy" in [lesson.text for lesson in world.lessons]
    assert "Removed 1 of 2 lessons" in world.slack.update_message.await_args.args[2]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("item", "reason"),
    [
        ({"lesson": "lesson.zzz9", "person": "Sam", "role": "member"}, "no saved lesson has"),
        ({"lesson": "Sam may ask", "person": "Sam", "role": "member"}, "no saved lesson has"),
        ({"lesson": "", "person": "Sam", "role": "member"}, "it names no lesson"),
        ({"lesson": TIP, "person": "Sam", "role": "member"}, "saved by another person"),
        ({"lesson": "lesson.ccc3", "person": "Sam", "line": "may x"}, "saved by another person"),
        ({"lesson": TABS, "person": "Bob", "role": "member"}, "No one on the shared list"),
        ({"lesson": TABS, "person": "<@U0STRANGER>", "role": "member"}, "not on the shared list"),
        ({"lesson": TABS, "person": f"<@{OWNER}>", "role": "member"}, "The owner has no role"),
        ({"lesson": TABS, "person": "Sam", "role": "owner"}, "the role member only"),
        ({"lesson": TABS, "person": "Sam", "role": "guest"}, "the role member only"),
        ({"lesson": TABS, "person": "everyone", "role": "member"}, "never to everyone"),
        ({"lesson": TABS, "person": "Sam"}, "not both and not neither"),
        ({"lesson": TABS, "person": "Sam", "role": "member", "line": "may x"}, "not both"),
        ({"lesson": TABS, "person": "Sam", "line": "x" * 121}, "at most 120 characters"),
        ({"lesson": TABS, "person": "Sam", "line": "may <@U0ANA00001>"}, "one plain line"),
        ("lesson.ddd4", "it is not an item"),
    ],
)
async def test_an_item_that_fails_a_check_is_skipped_with_its_reason_and_makes_no_card(
    world: SimpleNamespace, item: Any, reason: str
) -> None:
    before = _records()

    text = await _move(world, [item])

    rows = text.splitlines()
    assert rows[0] == "Move cards posted: 0, one per person."
    assert rows[1] == "Skipped:" and rows[2].startswith("- item 1: ") and reason in rows[2]
    assert cards._waiting == {} and world.posted == []
    assert _records() == before and world.removed == []


@pytest.mark.asyncio
async def test_a_member_tip_with_no_writer_stamp_is_skipped_by_its_source(
    world: SimpleNamespace,
) -> None:
    """The second sign of a listed person's own tip, for a row whose stamp was lost."""
    world.lessons.append(
        _lesson("Sam may deploy", source=LESSON_SOURCE_MEMBER_TIP, key="lesson.eee5")
    )

    text = await _move(world, [{"lesson": "lesson.eee5", "person": "Sam", "role": "member"}])

    assert "saved by another person" in text
    assert world.posted == [] and not cards._waiting


@pytest.mark.asyncio
async def test_a_lesson_the_agent_retyped_is_read_from_the_store_not_from_the_agent(
    world: SimpleNamespace,
) -> None:
    await _move(world, [{"lesson": "  always USE tabs ", "person": "Sam", "line": "may x"}])

    assert "\nAlways use tabs\n" in world.posted[0]
    assert "always USE tabs" not in world.posted[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unshowable",
    ["x" * (move.LESSON_SHOWN_MAX + 1), f"Sam may use the token {github_classic(seed=53)}"],
    ids=["too-long", "holds-a-credential"],
)
async def test_a_lesson_that_cannot_be_shown_whole_is_skipped(
    world: SimpleNamespace, unshowable: str
) -> None:
    world.lessons.append(_lesson(unshowable, key="lesson.eee5"))

    text = await _move(world, [{"lesson": "lesson.eee5", "person": "Sam", "role": "member"}])

    assert "cannot be shown whole" in text and world.posted == []


@pytest.mark.asyncio
async def test_two_lessons_with_one_text_under_two_scopes_are_not_guessed(
    world: SimpleNamespace,
) -> None:
    world.lessons.append(_lesson(TABS, repo_scope="docs/", key="lesson.fff6"))

    text = await _move(world, [{"lesson": TABS, "person": "Sam", "role": "member"}])
    assert "more than one saved lesson has this text" in text and world.posted == []

    await _move(world, [{"lesson": "lesson.fff6", "person": "Sam", "role": "member"}])
    assert len(world.posted) == 1


@pytest.mark.asyncio
async def test_a_line_that_is_already_saved_is_not_a_skip_its_lesson_can_still_go(
    world: SimpleNamespace,
) -> None:
    items = [{"lesson": SAM_REVIEWS, "person": "Sam", "line": "May ask for REVIEWS"}]

    text = await _move(world, items)

    assert text.startswith("Move cards posted: 1")
    assert "Saves nothing new: the saved lines already say this." in world.posted[0]
    card_id, ts = _waiting_for(SAM)
    await cards.handle_press(None, _press(card_id, ts, cards.SAVE_REMOVE_ACTION_ID))
    assert _stored_lines(SAM) == ["may ask for reviews"]
    assert [lesson.text for lesson in world.removed] == [SAM_REVIEWS]


@pytest.mark.asyncio
async def test_a_line_the_everyone_list_says_is_saved_for_the_person_too(
    world: SimpleNamespace,
) -> None:
    """The grant must not rest on a list the press does not check."""
    shared_line = LINES["everyone"][0]
    await _move(world, [{"lesson": TABS, "person": "Ana", "line": shared_line}])
    assert f"Comes:\n{shared_line}\n" in world.posted[0]
    # The owner takes the line off the ``everyone`` list while the card waits.
    _write(store.PERMISSIONS_RELPATH, {**LINES, "everyone": []})

    card_id, ts = _waiting_for(ANA)
    await cards.handle_press(None, _press(card_id, ts, cards.SAVE_REMOVE_ACTION_ID))

    assert _stored_lines(ANA) == [shared_line]
    assert [lesson.text for lesson in world.removed] == [TABS]


@pytest.mark.asyncio
async def test_a_member_needs_no_line_and_their_lesson_can_still_go(
    world: SimpleNamespace,
) -> None:
    lines_before = _records()[1]

    await _move(world, [{"lesson": TABS, "person": "Zoe", "line": "may ask for deploys"}])

    assert "Saves nothing new: this person is already a member." in world.posted[0]
    card_id, ts = _waiting_for(ZOE)
    await cards.handle_press(None, _press(card_id, ts, cards.SAVE_REMOVE_ACTION_ID))
    assert _stored_role(ZOE) == {"name": "Zoe", "role": "member"}
    assert _records()[1] == lines_before
    assert [lesson.text for lesson in world.removed] == [TABS]


@pytest.mark.asyncio
async def test_a_move_card_never_stores_a_slack_name(world: SimpleNamespace) -> None:
    """A role card by mention offers the person's Slack name; a move card has no row for it."""
    unnamed = {**PEOPLE, "people": {**PEOPLE["people"], ZOE: {"name": "", "role": "member"}}}
    _write(people.PEOPLE_RELPATH, unnamed)
    world.slack.get_user_profile = AsyncMock(return_value={"real_name": "Zoe Park"})

    await _move(world, [{"lesson": TABS, "person": f"<@{ZOE_ID}>", "role": "member"}])

    assert "Saves nothing new: this person is already a member." in world.posted[0]
    assert "Zoe Park" not in world.posted[0]
    world.slack.get_user_profile.assert_not_awaited()
    card_id, ts = _waiting_for(ZOE)
    await cards.handle_press(None, _press(card_id, ts, cards.SAVE_ACTION_ID))
    assert _stored_role(ZOE) == {"name": "", "role": "member"}


@pytest.mark.asyncio
async def test_member_and_lines_for_one_person_save_the_role_only(world: SimpleNamespace) -> None:
    items = [
        {"lesson": "lesson.aaa1", "person": "Sam", "line": "may ask for PRs in the docs repo"},
        {"lesson": SAM_REVIEWS, "person": "Sam", "role": "member"},
    ]
    lines_before = _records()[1]

    await _move(world, items)
    card_id, ts = _waiting_for(SAM)
    await cards.handle_press(None, _press(card_id, ts, cards.SAVE_REMOVE_ACTION_ID))

    assert _stored_role(SAM) == {"name": "Sam (docs)", "role": "member"}
    assert _records()[1] == lines_before
    assert len(world.removed) == 2


@pytest.mark.asyncio
async def test_a_list_that_would_be_over_its_limit_skips_that_persons_items(
    world: SimpleNamespace,
) -> None:
    items = [{"lesson": TABS, "person": "Sam", "line": f"may do thing {n}"} for n in range(5)] + [
        {"lesson": ANA_FULL, "person": "Ana", "role": "member"}
    ]

    text = await _move(world, items)

    rows = text.splitlines()
    assert rows[0] == "Move cards posted: 1, one per person."
    assert [row.split(":")[0] for row in rows[2:7]] == [f"- item {n}" for n in range(1, 6)]
    assert all("no room" in row for row in rows[2:7])
    assert len(world.posted) == 1 and "for <@U0ANA00001>" in world.posted[0]


@pytest.mark.asyncio
async def test_lines_for_everyone_go_on_one_card(world: SimpleNamespace) -> None:
    await _move(world, [{"lesson": TABS, "person": "everyone", "line": "may ask for drafts"}])

    assert world.posted[0].startswith("Move of permission lessons for everyone on the shared list")
    card_id, ts = _waiting_for("everyone")
    await cards.handle_press(None, _press(card_id, ts, cards.SAVE_ACTION_ID))
    assert _stored_lines("everyone") == ["may ask questions about the code", "may ask for drafts"]


@pytest.mark.asyncio
@pytest.mark.parametrize("items", [None, [], "all", {"lesson": TABS}, [{}] * (move.ITEMS_MAX + 1)])
async def test_a_move_with_no_usable_items_is_answered_and_makes_no_card(
    world: SimpleNamespace, items: Any
) -> None:
    assert await _move(world, items) == move.ITEMS_TEXT
    assert world.posted == []


@pytest.mark.asyncio
async def test_the_move_runs_only_in_the_owners_dm(world: SimpleNamespace) -> None:
    assert await _move(world, ITEMS, channel=ROOM) == cards.ASK_IN_DM_TEXT
    assert world.posted == [] and cards._waiting == {}


@pytest.mark.asyncio
async def test_a_listed_persons_turn_cannot_start_a_move(world: SimpleNamespace) -> None:
    assert await _move(world, ITEMS, user=ANA_ID) == cards.NOT_OWNER_TURN_TEXT
    assert world.posted == [] and cards._waiting == {}


@pytest.mark.asyncio
async def test_lessons_that_cannot_be_read_make_no_card(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(permission_lessons, "owner_lessons", lambda state: None)

    assert await _move(world, ITEMS) == move.LESSONS_UNREADABLE_TEXT
    assert world.posted == []


@pytest.mark.asyncio
async def test_a_card_for_one_person_holds_a_bounded_number_of_lessons(
    world: SimpleNamespace,
) -> None:
    extra = [_lesson(f"Sam may do thing {n}", key=f"lesson.x{n}") for n in range(10)]
    world.lessons.extend(extra)
    items = [{"lesson": lesson.key, "person": "Sam", "role": "member"} for lesson in extra]

    text = await _move(world, items)

    assert text.count("the card for this person is full") == 10 - move.LESSONS_PER_CARD
    (waiting,) = cards._waiting.values()
    assert len(waiting.card.lessons) == move.LESSONS_PER_CARD


# --- the lesson store ---------------------------------------------------------


class _VectorStore:
    """The vector tier's three calls, over rows in the shape the store returns."""

    algorithm_version = "v1"

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.deleted: list[tuple] = []
        #: Runs after the remove's read and before its delete: another writer's turn.
        self.meanwhile: Any = lambda: None

    def get_lessons(self, limit: int | None = None, offset: int = 0) -> list[dict]:
        rows = [dict(row) for row in self.rows]
        return rows[:limit] if limit else rows

    def delete_semantic(
        self, key: str, source: str, *, expect_value_json: str | None = None
    ) -> bool:
        """As the store's own: with a JSON given, only while the stored one is that."""
        self.meanwhile()
        self.deleted.append((key, source))
        kept = [
            row
            for row in self.rows
            if row["key"] != key or expect_value_json not in (None, row["value_json"])
        ]
        gone = len(kept) != len(self.rows)
        self.rows[:] = kept
        return gone


def _state(tmp_path: Any, vector: Any = None) -> SimpleNamespace:
    memory = SimpleNamespace(vector_store=vector)
    return SimpleNamespace(
        context_builder=SimpleNamespace(memory=memory),
        lessons=LessonStore(base_dir=tmp_path),
        push_refresh=MagicMock(),
    )


@pytest.fixture
def no_provider(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Crew's own lesson store, and the lesson event observed."""
    from kiro_crew.memory_provider import chokepoints

    monkeypatch.setattr(
        chokepoints, "session_route", lambda *a, **k: SimpleNamespace(replaces=False)
    )
    emitted = MagicMock()
    monkeypatch.setattr(permission_lessons, "emit_lessons_changed", emitted)
    return emitted


def test_the_jsonl_tier_is_read_with_its_stamp_and_removed_by_its_whole_rule(
    tmp_path: Any, no_provider: MagicMock
) -> None:
    state = _state(tmp_path)
    stamp = {"id": ANA, "kind": "human", "name": "Ana"}
    for lesson in (
        Lesson(ts="2026-12-01T00:00:00Z", rule="Always use tabs", category="preference"),
        Lesson(
            ts="2026-12-02T00:00:00Z", rule="Use tabs", category="preference", negative="spaces"
        ),
        Lesson(ts="2026-12-03T00:00:00Z", rule="Ana's tip", category="knowledge", written_by=stamp),
    ):
        state.lessons.save(lesson)

    lessons = permission_lessons.owner_lessons(state)

    assert lessons is not None
    assert [(le.text, le.selector, le.source, le.key) for le in lessons] == [
        ("Always use tabs", "Always use tabs", "", ""),
        ("Use tabs — NOT: spaces", "Use tabs", "", ""),
        ("Ana's tip", "Ana's tip", "", ""),
    ]
    assert lessons[2].written_by == stamp and lessons[0].written_by is None

    assert permission_lessons.remove_owner_lesson(state, lessons[1]) is True
    assert [le.rule for le in state.lessons.load_all()] == ["Always use tabs", "Ana's tip"]
    # It runs in a worker thread, so the dashboard push is left to its caller.
    state.push_refresh.assert_not_called()
    no_provider.assert_called_once()
    assert permission_lessons.remove_owner_lesson(state, lessons[1]) is False


def test_the_jsonl_tier_removes_one_row_not_every_row_with_that_rule(
    tmp_path: Any, no_provider: MagicMock
) -> None:
    """Two rows can share a rule and differ in the NOT-clause; a card shows one of them."""
    state = _state(tmp_path)
    rows = [
        Lesson(ts="2026-12-01T00:00:00Z", rule="Sam may build PRs", category="knowledge"),
        Lesson(
            ts="2026-12-02T00:00:00Z",
            rule="Sam may build PRs",
            category="knowledge",
            negative="in the infra repo",
        ),
        Lesson(ts="2026-12-03T00:00:00Z", rule="sam MAY build prs", category="knowledge"),
    ]
    state.lessons._write_all(rows)
    lessons = permission_lessons.owner_lessons(state) or []
    assert [le.text for le in lessons] == [
        "Sam may build PRs",
        "Sam may build PRs — NOT: in the infra repo",
        "sam MAY build prs",
    ]

    assert permission_lessons.remove_owner_lesson(state, lessons[0]) is True

    assert [(le.rule, le.negative) for le in state.lessons.load_all()] == [
        ("Sam may build PRs", "in the infra repo"),
        ("sam MAY build prs", None),
    ]


def test_the_vector_tier_is_read_from_its_rows_and_removed_one_row_by_its_key(
    tmp_path: Any, no_provider: MagicMock
) -> None:
    stamp = {"id": "p_owner", "kind": "human", "name": "Joe"}
    bodies = [
        json.dumps({"rule": "Sam may build PRs", "written_by": stamp}),
        json.dumps({"rule": "Use tabs", "repo_scope": "docs/"}),
        json.dumps({"rule": "sam MAY build prs"}),
    ]
    rows = [
        {"key": "lesson.aaa1", "source": "user_explicit", "value_json": bodies[0]},
        {"key": "lesson.bbb2", "source": "consolidation", "value_json": bodies[1]},
        {"key": "lesson.ccc3", "source": "consolidation", "value_json": "{not json"},
        {"key": "lesson.ddd4", "source": "user_explicit", "value_json": bodies[2]},
    ]
    vector = _VectorStore(rows)
    state = _state(tmp_path, vector)

    lessons = permission_lessons.owner_lessons(state)

    assert lessons == [
        OwnerLesson(
            "Sam may build PRs",
            "Sam may build PRs",
            None,
            "user_explicit",
            stamp,
            "lesson.aaa1",
            bodies[0],
        ),
        OwnerLesson(
            "Use tabs", "Use tabs", "docs/", "consolidation", None, "lesson.bbb2", bodies[1]
        ),
        OwnerLesson(
            "sam MAY build prs",
            "sam MAY build prs",
            None,
            "user_explicit",
            None,
            "lesson.ddd4",
            bodies[2],
        ),
    ]
    assert permission_lessons.remove_owner_lesson(state, lessons[0]) is True
    assert vector.deleted == [("lesson.aaa1", "user_explicit")]
    assert permission_lessons.remove_owner_lesson(state, lessons[1]) is True
    assert vector.deleted[-1] == ("lesson.bbb2", "user_explicit")
    # The row that differs only in case was on no card, and stays.
    assert [row["key"] for row in vector.rows] == ["lesson.ccc3", "lesson.ddd4"]
    assert no_provider.call_count == 2


def test_a_vector_lesson_changed_between_the_read_and_the_delete_is_left(
    tmp_path: Any, no_provider: MagicMock
) -> None:
    """Another chat adds a NOT-clause to the lesson right as the owner presses."""
    rows = [
        {
            "key": "lesson.aaa1",
            "source": "user_explicit",
            "value_json": json.dumps({"rule": "Sam may build PRs"}),
        }
    ]
    vector = _VectorStore(rows)
    state = _state(tmp_path, vector)
    (shown,) = permission_lessons.owner_lessons(state) or []
    richer = json.dumps({"rule": "Sam may build PRs", "negative": "in the infra repo"})
    vector.meanwhile = lambda: rows[0].update(value_json=richer)

    state.lessons.save(Lesson(ts="2026-12-01T00:00:00Z", rule="Sam may build PRs", category="tool"))

    assert permission_lessons.remove_owner_lesson(state, shown) is False

    # The delete was tried on that row and refused, and the JSONL copy of the same
    # text is not taken in its place.
    assert vector.deleted == [("lesson.aaa1", "user_explicit")]
    assert [row["value_json"] for row in vector.rows] == [richer]
    assert [le.rule for le in state.lessons.load_all()] == ["Sam may build PRs"]
    no_provider.assert_not_called()


def test_a_lesson_whose_text_is_no_longer_stored_is_not_removed(
    tmp_path: Any, no_provider: MagicMock
) -> None:
    state = _state(tmp_path)
    state.lessons.save(Lesson(ts="2026-12-01T00:00:00Z", rule="Always use tabs", category="tool"))
    (lesson,) = permission_lessons.owner_lessons(state) or []

    assert (
        permission_lessons.remove_owner_lesson(
            state, lesson._replace(text="Always", selector="Always")
        )
        is False
    )
    assert (
        permission_lessons.remove_owner_lesson(state, lesson._replace(repo_scope="docs/")) is False
    )
    assert [le.rule for le in state.lessons.load_all()] == ["Always use tabs"]
    no_provider.assert_not_called()


def test_lessons_a_memory_provider_keeps_are_not_read_here(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.memory_provider import chokepoints

    monkeypatch.setattr(
        chokepoints, "session_route", lambda *a, **k: SimpleNamespace(replaces=True)
    )

    assert permission_lessons.owner_lessons(_state(tmp_path)) is None


def test_a_store_error_reads_as_no_lessons_and_removes_nothing(
    tmp_path: Any, no_provider: MagicMock
) -> None:
    broken = SimpleNamespace(
        context_builder=SimpleNamespace(memory=SimpleNamespace(vector_store=None)),
        lessons=SimpleNamespace(load_all=MagicMock(side_effect=OSError("made-up"))),
    )

    assert permission_lessons.owner_lessons(broken) is None
    assert permission_lessons.remove_owner_lesson(broken, _lesson("x")) is False

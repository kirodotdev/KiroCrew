"""A question card's brief: what led here, why the person, what is recommended, what follows.

``ask_question`` takes ``background`` and ``why_you`` (the card's ``brief``), a per
question ``recommended`` and ``recommended_reason``, and a per option ``consequence``.
Pinned here: validation and caps, a recommendation that names no option is dropped,
redaction like the card's other text, the fields through the real open handler to the
``question_card`` frame and the pending read, the legacy POST, the chat-app note, and
that a card with none of them is the frame it always was. Also the ``[OPTIONS:]``
guidance sentence in both smart states, and the chat context the inbox reads.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import inbox_context
from kiro_crew.dashboard import interaction_coordinator as coordinator_mod
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.validation import validate_ask_brief, validate_ask_user_question

SK = "dashboard:chat-1"
NOON = datetime(2026, 12, 20, 12, tzinfo=timezone.utc).timestamp()
SECRET = "sk-ant-api03-" + "abcdefghijklmnopqrstuvwxyz0123456789"

OLD_QUESTIONS = [
    {
        "question": "Which region?",
        "header": "REGION",
        "options": [{"label": "us-east-1"}, {"label": "eu-west-1", "description": "closer"}],
    }
]


def _briefed(**over: Any) -> dict[str, Any]:
    body = {
        "background": "I was moving the build cache; the old bucket is full.",
        "why_you": "Only you know which region the team pays for.",
        "questions": [
            {
                "question": "Which region?",
                "header": "REGION",
                "recommended": "eu-west-1",
                "recommended_reason": "Your other buckets are there.",
                "options": [
                    {"label": "us-east-1", "consequence": "Builds in Europe slow down."},
                    {"label": "eu-west-1", "consequence": "A new bucket bills from today."},
                ],
            }
        ],
    }
    body.update(over)
    return body


@pytest.fixture
def smart(monkeypatch):
    def _set(on: bool) -> None:
        cfg = KiroCrewConfig()
        cfg.dashboard.smart_notification = on
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)

    return _set


# ── validation ───────────────────────────────────────────────────────────────


class TestValidation:
    def test_every_field_is_kept(self):
        (q,) = validate_ask_user_question(_briefed())
        assert q["recommended"] == "eu-west-1"
        assert q["recommended_reason"] == "Your other buckets are there."
        assert [o.get("consequence") for o in q["options"]] == [
            "Builds in Europe slow down.",
            "A new bucket bills from today.",
        ]
        assert validate_ask_brief(_briefed()) == {
            "background": "I was moving the build cache; the old bucket is full.",
            "why_you": "Only you know which region the team pays for.",
        }

    def test_a_recommendation_naming_no_option_is_dropped_with_its_reason(self):
        body = _briefed()
        body["questions"][0]["recommended"] = "ap-south-1"
        (q,) = validate_ask_user_question(body)
        assert "recommended" not in q and "recommended_reason" not in q

    def test_a_recommendation_matches_a_label_spacing_and_case_aside(self):
        body = _briefed()
        body["questions"][0]["recommended"] = "  EU-west-1 "
        assert validate_ask_user_question(body)[0]["recommended"] == "eu-west-1"

    def test_each_field_is_left_whole_within_its_bound_and_refused_past_it(self):
        # The cut to the cap is made after redaction (``test_a_secret_straddling_..``).
        body = _briefed(background="b" * 5000, why_you="w" * 1900)
        body["questions"][0]["recommended_reason"] = "r" * 2100
        body["questions"][0]["options"][0]["consequence"] = "c" * 1900
        brief = validate_ask_brief(body)
        (q,) = validate_ask_user_question(body)
        assert (len(brief["background"]), len(brief["why_you"])) == (5000, 1900)
        assert "recommended_reason" not in q
        assert len(q["options"][0]["consequence"]) == 1900
        assert validate_ask_brief(_briefed(background="b" * 6001)).get("background") is None

    def test_non_strings_and_blanks_are_left_out(self):
        assert validate_ask_brief({"background": 3, "why_you": "  "}) == {}
        body = _briefed()
        body["questions"][0]["options"][0]["consequence"] = ["x"]
        assert "consequence" not in validate_ask_user_question(body)[0]["options"][0]

    def test_an_old_shape_validates_as_before(self):
        assert validate_ask_user_question({"questions": OLD_QUESTIONS}) == [
            {
                "question": "Which region?",
                "header": "REGION",
                "options": [
                    {"label": "us-east-1", "description": ""},
                    {"label": "eu-west-1", "description": "closer"},
                ],
                "multiSelect": False,
            }
        ]
        assert validate_ask_brief({"questions": OLD_QUESTIONS}) == {}


# ── through the real open handler ────────────────────────────────────────────


@pytest.fixture
def state(tmp_path, monkeypatch):
    import kiro_crew.dashboard.handlers.ask_question as h

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(h, "session_key_is_attested", lambda req, sk: sk == SK)
    monkeypatch.setattr(h, "_slot_key_from_session", lambda state, sk: "chat-1")
    monkeypatch.setattr(h, "sel", lambda: MagicMock())
    frames: list[tuple[str, dict]] = []

    async def _deliver(_state, kind, payload):
        frames.append((kind, json.loads(json.dumps(payload))))
        return 1

    monkeypatch.setattr(coordinator_mod, "deliver_to_collaborators", _deliver)
    monkeypatch.setattr(
        coordinator_mod,
        "broadcast_to_collaborators",
        lambda _state, kind, payload: (
            frames.append((kind, json.loads(json.dumps(payload))))
            if kind == "question_card"
            else None
        ),
    )
    st = _make_state(tmp_path)
    st.get_or_create_slot("chat-1", origin=SlotOrigin.USER)
    st.frames = frames
    return st


def _request(st, body: dict, *, internal: bool = True) -> Any:
    claims = {"internal_auth": internal} if internal else {"app": "", "user": "local-app"}
    req = MagicMock()
    req.app = {"state": st}
    req.headers = {"X-Session-Key": SK}
    req.get = lambda k, d=None: claims.get(k, d)
    req.__contains__ = lambda _self, k: k in claims
    req.__getitem__ = lambda _self, k: claims[k]
    req.can_read_body = True
    req.match_info = {}

    async def _json():
        return body

    req.json = _json
    return req


async def _open(st, body: dict) -> dict:
    from kiro_crew.dashboard.handlers.ask_question import api_agent_ask_open

    resp = await api_agent_ask_open(_request(st, body))
    assert resp.status == 200, resp.text
    return st.frames[-1][1]


async def _pending(st) -> list[dict]:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_pending

    resp = await api_ask_question_pending(_request(st, {}, internal=False))
    assert resp.status == 200, resp.text
    return json.loads(resp.text)["pending"]


@pytest.mark.asyncio
async def test_the_fields_reach_the_frame_and_the_pending_read(state):
    frame = await _open(state, _briefed())
    assert frame["brief"] == {
        "background": "I was moving the build cache; the old bucket is full.",
        "why_you": "Only you know which region the team pays for.",
    }
    (q,) = frame["questions"]
    assert (q["recommended"], q["recommended_reason"]) == (
        "eu-west-1",
        "Your other buckets are there.",
    )
    assert q["options"][1]["consequence"] == "A new bucket bills from today."
    (card,) = await _pending(state)
    assert card["brief"] == frame["brief"] and card["questions"] == frame["questions"]


@pytest.mark.asyncio
async def test_a_secret_in_the_background_or_a_consequence_is_redacted(state):
    body = _briefed(background=f"token={SECRET} was rotated")
    body["questions"][0]["options"][0]["consequence"] = f"curl -d token={SECRET}"
    body["questions"][0]["recommended_reason"] = f"token={SECRET}"
    frame = await _open(state, body)
    assert SECRET not in json.dumps(frame)
    assert "[REDACTED" in frame["brief"]["background"]
    assert "[REDACTED" in frame["questions"][0]["options"][0]["consequence"]
    assert SECRET not in json.dumps(await _pending(state))


@pytest.mark.asyncio
async def test_a_secret_straddling_each_cap_is_redacted_before_the_cut(state):
    # Each field holds a connection URL whose ``@`` falls past its cap: a cut first
    # leaves ``user:password`` with no delimiter, which the redactor does not read
    # as a credential, and the password would reach the card.
    url = "postgres://admin:hunter2pass@db.example.com/app"

    def straddle(cap: int) -> str:
        return "x" * (cap - url.index("@")) + url

    body = _briefed(background=straddle(1500), why_you=straddle(500))
    body["questions"][0]["options"][0]["consequence"] = straddle(500)
    body["questions"][0]["recommended_reason"] = straddle(500)
    frame = await _open(state, body)
    stub = "hunter2pass"
    for text in (
        frame["brief"]["background"],
        frame["brief"]["why_you"],
        frame["questions"][0]["options"][0]["consequence"],
        frame["questions"][0].get("recommended_reason", ""),
    ):
        assert stub not in text
    assert len(frame["brief"]["background"]) <= 1500
    assert len(frame["brief"]["why_you"]) <= 500
    assert len(frame["questions"][0]["options"][0]["consequence"]) <= 500


@pytest.mark.asyncio
async def test_an_old_shape_call_produces_the_frame_it_always_did(state):
    frame = await _open(state, {"questions": OLD_QUESTIONS})
    expected = {
        "ask_id": frame["ask_id"],
        "slot": "chat-1",
        "questions": [
            {
                "question": "Which region?",
                "header": "REGION",
                "options": [
                    {"label": "us-east-1", "description": ""},
                    {"label": "eu-west-1", "description": "closer"},
                ],
                "multiSelect": False,
            }
        ],
        "ts": frame["ts"],
    }
    assert json.dumps(frame) == json.dumps(expected)
    (card,) = await _pending(state)
    assert "brief" not in card


@pytest.mark.asyncio
async def test_the_legacy_post_carries_the_brief(state, monkeypatch):
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question

    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.ask_question._slot_key_from_session",
        lambda state, sk: "chat-1",
    )
    req = _request(state, {"session_key": SK, "timeout_secs": 15, **_briefed()}, internal=False)
    task = asyncio.ensure_future(api_ask_question(req))
    for _ in range(200):
        if state.frames:
            break
        await asyncio.sleep(0)
    frame = state.frames[-1][1]
    assert frame["brief"]["why_you"] == "Only you know which region the team pays for."
    assert frame["questions"][0]["recommended"] == "eu-west-1"
    state.resolve_question(frame["ask_id"], {"Which region?": "eu-west-1"})
    assert (await asyncio.wait_for(task, 30)).status == 200


def test_the_chat_app_note_carries_the_brief_and_the_recommendation():
    from kiro_crew.notifications.bridge_question_note import BRIEF_MAX, brief_lines

    (q,) = validate_ask_user_question(_briefed())
    lines = brief_lines({"background": "x" * 900, "why_you": "Only you know."}, q)
    assert sum(map(len, lines)) == BRIEF_MAX and lines[0].endswith("…")
    assert lines[1:] == [
        "Why you: Only you know.",
        "us-east-1: Builds in Europe slow down.\neu-west-1: A new bucket bills from today.",
        "Recommended: eu-west-1 (Your other buckets are there.)",
    ]
    assert brief_lines(None, validate_ask_user_question({"questions": OLD_QUESTIONS})[0]) == []


def test_the_chat_app_note_says_what_each_option_leads_to():
    from kiro_crew.notifications.bridge_question_note import BRIEF_MAX, brief_lines

    question = {
        "recommended": "Wait",
        "options": [
            {"label": "Wait", "consequence": "The release slips a day."},
            {"label": "Ship", "consequence": "The known crash ships."},
            {"label": "Ask me later"},
        ],
    }
    lines = brief_lines({"background": "CI is red.", "why_you": "You own it."}, question)
    assert lines == [
        "CI is red.",
        "Why you: You own it.",
        "Wait: The release slips a day.\nShip: The known crash ships.",
        "Recommended: Wait",
    ]
    # Long ones are each cut, so no option's is missing beside another's.
    for option in question["options"][:2]:
        option["consequence"] = "c" * 500
    lines = brief_lines({"why_you": "w" * 300}, question)
    (leads_to,) = [line for line in lines if line.startswith("Wait: ")]
    assert [row[:7] for row in leads_to.split("\n")] == ["Wait: c", "Ship: c"]
    assert leads_to.count("…") == 2
    assert sum(map(len, lines)) <= BRIEF_MAX


@pytest.mark.parametrize("mark", ["@", "<!"])
def test_the_brief_counts_what_the_display_pass_adds(mark):
    """Each mention mark is sent with one character more than it is written with."""
    from kiro_crew.messaging.renderer import display_safe_for
    from kiro_crew.messaging.transport import TransportCapabilities
    from kiro_crew.notifications.bridge_question_note import BRIEF_MAX, brief_lines, brief_room

    lines = brief_lines({"background": f"{mark}a " * 700, "why_you": f"{mark}b " * 60}, None)
    shown = display_safe_for("".join(lines), TransportCapabilities(mention_grammars=("discord",)))
    assert len(lines) == 2 and lines[0].endswith("…")
    assert BRIEF_MAX - 2 <= len(shown) <= BRIEF_MAX
    assert brief_room("t", "/u", mark * 700, []) < brief_room("t", "/u", "x" * len(mark) * 700, [])


def test_a_brief_text_past_its_limit_ends_in_an_ellipsis():
    from kiro_crew.validation import brief_text_cut

    assert brief_text_cut("w" * 500, 500) == "w" * 500
    assert brief_text_cut("w" * 501, 500) == "w" * 499 + "…"


def test_the_longest_brief_leaves_a_discord_note_its_reply_prompt():
    """A note too long for one message is sent with no way to answer it by reply."""
    from kiro_crew.notifications import bridge_transport
    from kiro_crew.notifications.bridge_question_note import brief_lines

    brief = {"background": "b" * 1500, "why_you": "w" * 500}
    question = {"recommended": "Yes", "recommended_reason": "r" * 500}
    body = "\n\n".join(["q" * 500, *brief_lines(brief, question)])
    head = bridge_transport.render_transport_text(
        {"title": "Question waiting in Release", "body": body, "url": "/chat?sid=chat-1"}
    )
    text = bridge_transport.render_reply_text(
        head, "1. Yes · 2. No", "discord", bridge_transport.QUESTION_PROMPT, whole=True
    )
    assert text.endswith(bridge_transport.QUESTION_PROMPT)
    assert "Why you: " + "w" * 500 in text


# ── the [OPTIONS:] guidance ──────────────────────────────────────────────────


def _guidance(monkeypatch) -> str:
    from kiro_crew import context as ctx
    from kiro_crew.context_assembly.turn import interactive_guidance

    monkeypatch.setattr(ctx, "has_dashboard_surface", lambda _sk: False)
    return interactive_guidance(
        interactive=True, session_key="slack:C1", agent=None, minimal_context=True
    )[0]


def test_the_options_guidance_asks_for_the_brief_only_with_smart_notification_on(
    smart, monkeypatch
):
    """The relation, not a copy of today's paragraph: with the setting on, the brief
    sentence is added inside the same paragraph, and with it off it is absent."""
    from kiro_crew.context_assembly.turn import OPTIONS_BRIEF_SENTENCE

    smart(False)
    off = _guidance(monkeypatch)
    assert OPTIONS_BRIEF_SENTENCE not in off and "[OPTIONS:" in off
    smart(True)
    on = _guidance(monkeypatch)
    assert on == off[:-1] + OPTIONS_BRIEF_SENTENCE + ")"
    for words in ("why the person is needed", "recommend", "leads to later"):
        assert words in on


# ── the chat context ─────────────────────────────────────────────────────────


def _row(role: str, content: str, **meta: Any) -> dict:
    if role == "user":
        meta = {"human": True, **meta}
    return {"role": role, "content": content, "ts": "2026-12-20T10:00:00", "meta": meta}


def _at(second: float) -> str:
    return datetime.fromtimestamp(NOON + second, timezone.utc).isoformat()


def _timed(second: float, role: str, content: str, **meta: Any) -> dict:
    return {**_row(role, content, **meta), "ts": _at(second)}


def _sent(second: float, content: str, entry: str, began: float | None = None) -> dict:
    """A Bot chat's send that waited in the queue, and when the turn that took it began."""
    meta = {} if began is None else {"queuedTurnBeganAt": _at(began)}
    return _timed(second, "user", content, queuedEntryId=entry, **meta)


def _context(rows: list[dict], **kw: Any) -> dict[str, Any]:
    return inbox_context.context_from_rows(inbox_context.in_turn_order(rows), **kw)


def _when_asked(rows: list[dict], asked_at: float, waiting: tuple[str, ...] = ()) -> Any:
    return inbox_context.rows_when_asked(inbox_context.in_turn_order(rows, waiting), asked_at)


#: A runs; B (with a file, so it runs alone) and C are sent while it does. B's turn
#: replies, and C's asks before it has said anything.
def _two_that_ran_apart() -> list[dict]:
    return [
        _timed(1, "user", "Move the build cache"),
        _sent(2, "What does this file say?", "b", began=5),
        _sent(3, "Delete the old bucket", "c", began=8),
        _timed(4, "assistant", "Moved.", turn_stats={"ms": 1}),
        _timed(6, "tool", "read notes.txt"),
        _timed(7, "assistant", "It is a menu.", turn_stats={"ms": 1}),
        _timed(9, "tool", "asks to run rm"),
    ]


class TestContextFromRows:
    def test_the_newest_request_and_reply_are_picked_and_the_tag_is_stripped(self):
        rows = [
            _row("user", "old ask"),
            _row("assistant", "old reply"),
            _row("user", "Move the build cache"),
            _row("tool", "ran ls"),
            _row("assistant", "Done half of it.\n\nPick a region.\n[OPTIONS: us | eu]"),
        ]
        out = _context(rows)
        assert out == {
            "request": {"text": "Move the build cache", "truncated": False},
            "last_reply": {"text": "Done half of it.\n\nPick a region.", "truncated": False},
        }

    def test_a_long_text_is_cut_and_flagged(self):
        rows = [_row("user", "u" * 5000), _row("assistant", "a" * 9000)]
        out = _context(rows)
        assert out["request"]["truncated"] is True
        assert len(out["request"]["text"]) == inbox_context.REQUEST_MAX
        assert len(out["last_reply"]["text"]) == inbox_context.REPLY_MAX
        longer = _context(rows, reply_max=inbox_context.CHOICE_REPLY_MAX)
        assert len(longer["last_reply"]["text"]) == inbox_context.CHOICE_REPLY_MAX

    def test_a_secret_is_redacted(self):
        out = _context([_row("user", f"use token={SECRET}")])
        assert SECRET not in out["request"]["text"]

    def test_a_reply_that_is_only_its_options_line_borrows_no_older_reply(self):
        rows = [
            _row("user", "Ship it?"),
            _row("assistant", "An older answer about something else."),
            _row("user", "And now?"),
            _row("assistant", "[OPTIONS: Yes | No]"),
        ]
        context = _context(rows)
        assert "last_reply" not in context
        assert context["request"]["text"] == "And now?"

    @pytest.mark.parametrize("role", ["user", "nudge"])
    def test_a_turn_that_has_said_nothing_yet_borrows_no_older_reply(self, role):
        rows = [
            _row("user", "Move the build cache"),
            _row("assistant", "Moved."),
            _row(role, "Delete the old bucket"),
            _row("tool", "asks to run rm"),
        ]
        context = _context(rows)
        assert "last_reply" not in context
        # A steer lands inside its turn: what the turn said before it is still its reply.
        steered = [*rows[:2], _row("user", "And the index", steer=True)]
        assert _context(steered)["last_reply"]["text"] == "Moved."

    @pytest.mark.parametrize("asked", [True, False], ids=["its-row-is-written", "no-row-yet"])
    def test_a_waiting_sends_turn_that_has_said_nothing_yet_borrows_no_older_reply(self, asked):
        """Two sends waited and ran apart: the reply between them is the first one's."""
        rows = _two_that_ran_apart()
        shown = _context(rows if asked else rows[:-1])
        assert shown == {"request": {"text": "Delete the old bucket", "truncated": False}}
        said = [*rows, _timed(10, "assistant", "It is gone.")]
        assert _context(said)["last_reply"]["text"] == "It is gone."

    @pytest.mark.parametrize(
        ("role", "meta"),
        [
            ("nudge", {}),
            ("subagent", {}),
            ("inject", {"injectKind": "cron"}),
            # Another session's or an app's message is written as a user row.
            ("user", {"human": None}),
        ],
        ids=["loop", "sub-agent", "scheduled", "not-the-person"],
    )
    def test_a_turn_the_person_did_not_begin_is_given_no_request(self, role, meta):
        """What they asked before it was answered, and is not what this turn asks about."""
        rows = [
            _timed(1, "user", "Move the build cache"),
            _timed(2, "assistant", "Moved.", turn_stats={"ms": 1}),
            _timed(3, role, "Check the old bucket", **meta),
            _timed(4, "assistant", "It is empty."),
            _timed(5, "tool", "asks to run rm"),
        ]
        reply = {"last_reply": {"text": "It is empty.", "truncated": False}}
        assert _context(rows) == reply
        assert _context(_when_asked(rows, NOON + 5.5)[0]) == reply
        # A choice or a note that names its reply is no different.
        assert _context(rows[:4], reply_ts=_at(4)) == reply
        # What they wrote into it is theirs.
        steer = _timed(4.5, "user", "Keep the logs", steer=True)
        assert _context([*rows[:4], steer, rows[4]])["request"]["text"] == "Keep the logs"

    def test_a_send_moved_behind_a_later_one_is_the_request_of_its_own_turn(self):
        """The person reorders the queue; the rows stay where the messages were sent."""
        rows = [
            _timed(1, "user", "Move the build cache"),
            _sent(2, "What does this file say?", "b", began=8),
            _sent(3, "Delete the old bucket", "c", began=5),
            _timed(4, "assistant", "Moved.", turn_stats={"ms": 1}),
            _timed(6, "assistant", "It is gone.", turn_stats={"ms": 1}),
            _timed(9, "tool", "asks to read the file"),
        ]
        file_turn = {"request": {"text": "What does this file say?", "truncated": False}}
        assert _context(rows) == file_turn
        assert _context(_when_asked(rows, NOON + 9.5)[0]) == file_turn
        bucket_turn = _context(_when_asked(rows, NOON + 5.5)[0])
        assert bucket_turn["request"]["text"] == "Delete the old bucket"
        assert bucket_turn["last_reply"]["text"] == "It is gone."

    def test_two_sends_that_ran_in_one_turn_are_answered_by_its_reply(self):
        rows = [
            _timed(1, "user", "Move the build cache"),
            _sent(2, "What is for lunch?", "b", began=5),
            _sent(3, "And dinner?", "c", began=5),
            _timed(4, "assistant", "Moved.", turn_stats={"ms": 1}),
        ]
        dinner = {"request": {"text": "And dinner?", "truncated": False}}
        assert _context(rows) == dinner
        rows.append(_timed(6, "assistant", "Soup, twice.", turn_stats={"ms": 1}))
        assert _context(rows)["last_reply"]["text"] == "Soup, twice."

    def test_a_loops_wake_that_ran_before_a_waiting_send_is_not_its_reply(self):
        rows = [
            _sent(1, "What is for lunch?", "b", began=5),
            _timed(2, "nudge", "Go on"),
            _timed(3, "assistant", "Went on.", turn_stats={"ms": 1}),
            _timed(6, "tool", "menu.txt"),
        ]
        assert "last_reply" not in _context(rows)

    def test_a_send_an_earlier_version_took_off_the_queue_gives_no_context(self):
        """No row says when its turn began, until a later turn opens with a row of its own."""
        rows = [
            _timed(1, "user", "Move the build cache"),
            _sent(2, "What is for lunch?", "b"),
            _timed(4, "assistant", "Moved.", turn_stats={"ms": 1}),
        ]
        assert _context(rows) == {}
        rows += [_timed(8, "user", "And dinner?"), _timed(9, "assistant", "Bread.")]
        assert _context(rows)["last_reply"]["text"] == "Bread."

    def test_a_choice_is_briefed_only_by_the_reply_it_offers(self):
        offered = {**_row("assistant", "Pick a colour\n[OPTIONS: Red | Green]"), "ts": "t1"}
        newer = {**_row("assistant", "A reply that landed after the list was read."), "ts": "t2"}
        rows = [_row("user", "Paint it"), offered, newer]
        # The choice names t1; the newest reply is t2: no other reply's text is its brief.
        assert "last_reply" not in _context(rows, reply_ts="t1")
        named = _context(rows[:2], reply_ts="t1")
        assert named["last_reply"]["text"] == "Pick a colour"

    @pytest.mark.parametrize(
        ("role", "meta", "opens"),
        [
            ("user", {}, True),
            ("nudge", {}, True),
            ("subagent", {}, True),
            ("inject", {"injectKind": "cron"}, True),
            # A note or a refusal notice, a Resume, a replay and a steer begin no turn, and
            # neither does a Bot chat's waiting send while the turn it waits for runs.
            ("inject", {}, False),
            ("inject", {"injectKind": "recovery"}, False),
            ("inject", {"injectKind": "user_replay"}, False),
            ("user", {"steer": True}, False),
            ("user", {"queuedEntryId": "q1"}, False),
        ],
    )
    def test_an_item_keeps_the_rows_there_were_when_it_was_raised(self, role, meta, opens):
        at = "2026-12-20T10:00:0{}+00:00".format
        rows = [
            {**_row("user", "Move the build cache"), "ts": at(1)},
            # Stored just after the item it raised: still that turn's text.
            {**_row("assistant", "The move failed."), "ts": at(3)},
            {**_row(role, "Something else", **meta), "ts": at(5)},
            {**_row("assistant", "The other answer."), "ts": at(6)},
        ]
        second = datetime.fromisoformat(at(0)).timestamp()
        # What the person typed after the item is not what led to it, in any turn.
        same_turn = rows if role != "user" else [*rows[:2], rows[3]]
        expected = (rows[:2], True) if opens else (same_turn, False)
        assert _when_asked(rows, second + 2, ("q1",)) == expected
        # At its own stamp, and with nothing later, every row is the item's, but for a
        # send that still waits.
        held = [*rows[:2], rows[3]] if "queuedEntryId" in meta else rows
        assert _when_asked(rows, second + 5, ("q1",)) == (held, False)
        assert _when_asked(rows[:2], second + 2) == (rows[:2], False)

    @pytest.mark.parametrize(
        ("asked", "request_text", "reply", "moved_on"),
        [
            # The first turn, before and after the two sends that waited for its end.
            (1.5, "Move the build cache", "Moved.", True),
            (3.5, "Move the build cache", "Moved.", True),
            # The first send's turn, before any row of it and once it has one.
            (5.5, "What does this file say?", "It is a menu.", True),
            (6.5, "What does this file say?", "It is a menu.", True),
            # The second one's.
            (8.5, "Delete the old bucket", None, False),
            (9.5, "Delete the old bucket", None, False),
        ],
    )
    def test_an_item_is_given_the_waiting_send_whose_turn_raised_it(
        self, asked, request_text, reply, moved_on
    ):
        """A Bot chat writes a send at once, inside the running turn, and reuses that row
        for the turn it begins."""
        kept, later = _when_asked(_two_that_ran_apart(), NOON + asked)
        assert later is moved_on
        context = _context(kept)
        assert context["request"]["text"] == request_text
        assert context.get("last_reply", {}).get("text") == reply

    def test_an_item_is_not_given_a_send_whose_turn_has_begun_with_no_row_yet(self):
        rows = _two_that_ran_apart()[:-1]
        kept, moved_on = _when_asked(rows, NOON + 6.5)
        assert moved_on is True
        assert [row["content"] for row in kept if row["role"] == "user"] == [
            "Move the build cache",
            "What does this file say?",
        ]

    def test_a_steer_its_turn_never_took_begins_the_turn_it_ran_as(self):
        """It goes back in the queue and keeps its row, which is still marked as a steer."""
        rows = [
            _timed(1, "user", "Move the build cache"),
            _timed(2, "user", "And the index", steer=True, queuedTurnBeganAt=_at(4)),
            _timed(3, "assistant", "Moved.", turn_stats={"ms": 1}),
            _timed(5, "tool", "asks to run mv"),
        ]
        assert _context(rows) == {"request": {"text": "And the index", "truncated": False}}
        assert _when_asked(rows, NOON + 2.5) == ([rows[0], rows[2]], True)

    def test_a_send_with_no_known_start_gives_no_other_turns_request(self):
        """An earlier version took it off the queue and wrote no time on its row."""
        rows = [
            _timed(1, "user", "Move the build cache"),
            _sent(3, "What is for lunch?", "q1"),
            _timed(5, "tool", "menu.txt"),
        ]
        cut = _when_asked
        # Still in the queue: the first turn's item. Out of it: either turn's.
        assert cut(rows, NOON + 6, ("q1",)) == ([rows[0], rows[2]], False)
        assert cut(rows, NOON + 6) == ([], True)
        # An item from before the send is the first turn's, whatever came after.
        assert cut(rows, NOON + 2) == (rows[:1], True)
        # One from a turn that opened later is that turn's.
        later = [*rows, _timed(7, "user", "And dinner?")]
        assert cut(later, NOON + 8) == (later, False)

    def test_a_send_still_in_the_queue_is_not_the_request_of_the_turn_that_ran_first(self):
        """Two waited; the first one's turn asks while the second still waits."""
        rows = [
            _timed(1, "user", "Move the build cache"),
            _sent(2, "What is for lunch?", "q1", began=4.5),
            _sent(3, "And dinner?", "q2"),
            _timed(4, "assistant", "Moved.", turn_stats={"ms": 1}),
            _timed(5, "tool", "menu.txt"),
        ]
        kept, moved_on = _when_asked(rows, NOON + 6, ("q2",))
        assert (kept, moved_on) == ([rows[0], rows[3], rows[1], rows[4]], False)
        assert _context(kept)["request"]["text"] == "What is for lunch?"

    def test_an_item_older_than_the_window_or_beside_an_unplaced_turn_has_no_rows(self):
        first = {**_row("user", "Move the build cache"), "ts": "2026-12-20T10:00:01+00:00"}
        reply = {**_row("assistant", "Done."), "ts": "2026-12-20T10:00:03+00:00"}
        second = datetime.fromisoformat(first["ts"]).timestamp()
        assert _when_asked([first, reply], second - 60) == ([], True)
        assert _when_asked([{**first, "ts": ""}, reply], second) == ([], True)
        # A restored chat's newest rows can start past the row that opened a later turn.
        assert _when_asked([reply], second) == ([], True)

    def test_no_rows_give_no_context(self):
        assert _context([]) == {}
        assert _context([_row("tool", "x")]) == {}


class TestIntent:
    def test_the_newest_live_intent_is_picked(self):
        payload = {
            "intents": [
                {"title": "Dropped", "status": "abandoned", "last_touched_turn": 9},
                {
                    "title": "Move cache",
                    "initial_intent": "The bucket is full",
                    "progress": ["half moved"],
                    "status": "active",
                    "last_touched_turn": 5,
                },
                {"title": "Older", "status": "active", "last_touched_turn": 2},
            ]
        }
        assert inbox_context.newest_live_intent(payload) == {
            "title": {"text": "Move cache", "truncated": False},
            "initial_intent": {"text": "The bucket is full", "truncated": False},
            "progress": {"text": "half moved", "truncated": False},
        }
        assert inbox_context.newest_live_intent({"intents": []}) is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("enabled", "stale", "shown"),
        [(True, False, True), (True, True, False), (False, False, False)],
        ids=["current", "stale", "feature-off"],
    )
    async def test_the_intent_appears_only_when_current(
        self, tmp_path, monkeypatch, enabled, stale, shown
    ):
        cfg = KiroCrewConfig()
        cfg.session_summary.enabled = enabled
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)
        payload = {"intents": [{"title": "Move cache", "status": "active"}]}
        reads: list[Any] = []

        async def _read(log, slot):
            reads.append(slot)
            return payload, stale

        monkeypatch.setattr("kiro_crew.dashboard.chat_summary.read_cached_intent_summary", _read)
        st = _make_state(tmp_path)
        slot = st.get_or_create_slot("chat-9", origin=SlotOrigin.USER)
        slot.append("user", "Move the build cache", "msg msg-u", meta={"human": True})
        out = await inbox_context.slot_context(st, slot)
        assert out is not None and out["request"]["text"] == "Move the build cache"
        assert ("intent" in out) is shown
        assert len(reads) == (1 if enabled else 0)
        # An item raised by that turn, with nothing after it, is given the same.
        asked_at = datetime.fromisoformat(slot.messages[-1]["ts"]).timestamp()
        assert await inbox_context.slot_context(st, slot, asked_at=asked_at) == out
        # A note added to the idle chat begins no turn, so nothing changes.
        slot.append("inject", "For the record: done by hand.", "reconcile-note")
        assert await inbox_context.slot_context(st, slot, asked_at=asked_at) == out
        # The summary describes the chat now, so once a later turn began it says nothing
        # about what the item came from.
        reads.clear()
        slot.append("user", "Another matter", "msg msg-u", meta={"human": True})
        then = await inbox_context.slot_context(st, slot, asked_at=asked_at)
        assert then == {"request": out["request"]}
        assert reads == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("named", [True, False], ids=["names-its-reply", "names-none"])
    async def test_a_restored_chats_newest_rows_are_not_an_older_notes_background(
        self, tmp_path, monkeypatch, named
    ):
        """After a restart a chat gives its newest rows until it is opened: a long later
        turn fills them all, without the row that opened it."""
        cfg = KiroCrewConfig()
        cfg.session_summary.enabled = True
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)

        async def _read(log, slot):
            return {"intents": [{"title": "Lunch", "status": "active"}]}, False

        monkeypatch.setattr("kiro_crew.dashboard.chat_summary.read_cached_intent_summary", _read)
        at = "2026-12-20T10:00:0{}+00:00".format
        tail = [
            {**_row("tool", "menu.txt"), "ts": at(5)},
            {**_row("assistant", "Soup."), "ts": at(7)},
        ]
        slot = SimpleNamespace(window_pending=True, sidebar_messages=lambda: tail)
        # A note that names its reply can be stamped inside the later turn.
        asked_at = datetime.fromisoformat(at(6 if named else 3)).timestamp()
        out = await inbox_context.slot_context(
            _make_state(tmp_path), slot, reply_ts=at(2) if named else None, asked_at=asked_at
        )
        assert out is None

    @pytest.mark.asyncio
    async def test_what_a_chat_waits_for_now_is_not_shown_with_a_send_still_queued(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
        rows = [
            _row("user", "Move the build cache"),
            _row("user", "What is for lunch?", queuedEntryId="q1"),
        ]
        slot = SimpleNamespace(messages=rows, _queue=[{"id": "q1"}, {"content": "no id"}])
        out = await inbox_context.slot_context(_make_state(tmp_path), slot)
        assert out == {"request": {"text": "Move the build cache", "truncated": False}}

    @pytest.mark.asyncio
    async def test_a_restored_chats_long_reply_says_its_middle_was_left_out(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.dashboard.chat_persistence_parts.restore_drivers import _display_tail

        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
        reply_ts = "2026-12-20T10:00:05"
        reply = {**_row("assistant", "word " * 1000 + "[OPTIONS: A | B]"), "ts": reply_ts}
        rows = [_row("user", "Which one?"), reply]
        tail = _display_tail(rows)
        for slot, cut in (
            (SimpleNamespace(window_pending=True, sidebar_messages=lambda: tail), True),
            (SimpleNamespace(messages=rows), False),
        ):
            out = await inbox_context.slot_context(
                _make_state(tmp_path), slot, choice=True, reply_ts=reply_ts
            )
            assert out is not None and out["last_reply"]["truncated"] is cut
            assert out["request"]["truncated"] is False

    @pytest.mark.asyncio
    async def test_a_restored_chat_keeps_where_its_turn_began_past_a_steer(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.dashboard.chat_persistence_parts.restore_drivers import _display_tail

        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
        rows = [
            _row("user", "Move the build cache"),
            _row("assistant", "Which one is paid for?"),
            _row("user", "Never mind", steer=True, human=False),
        ]
        tail = _display_tail(rows)
        restored = SimpleNamespace(window_pending=True, sidebar_messages=lambda: tail)
        out = await inbox_context.slot_context(_make_state(tmp_path), restored)
        assert out == await inbox_context.slot_context(
            _make_state(tmp_path), SimpleNamespace(messages=rows)
        )
        assert out is not None and out["request"]["text"] == "Move the build cache"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("queued", [True, False])
    async def test_the_chats_queue_says_which_sends_still_wait(self, tmp_path, monkeypatch, queued):
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
        at = "2026-12-20T10:00:0{}+00:00".format
        rows = [
            {**_row("user", "Move the build cache"), "ts": at(1)},
            {**_row("user", "What is for lunch?", queuedEntryId="q1"), "ts": at(3)},
            {**_row("tool", "menu.txt"), "ts": at(5)},
        ]
        slot = SimpleNamespace(messages=rows, _queue=[{"id": "q1"}] if queued else [])
        asked_at = datetime.fromisoformat(at(6)).timestamp()
        out = await inbox_context.slot_context(_make_state(tmp_path), slot, asked_at=asked_at)
        shown = {"request": {"text": "Move the build cache", "truncated": False}}
        assert out == (shown if queued else None)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["note", "choice"])
    async def test_a_named_reply_is_shown_with_the_send_it_answers(
        self, tmp_path, monkeypatch, kind
    ):
        """The next send's row is above the reply, for it waited while that turn ran. The
        note is stamped, or the list is read, after the next turn began."""
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
        slot = SimpleNamespace(messages=_two_that_ran_apart(), _queue=[])
        named: dict[str, Any] = {"choice": True} if kind == "choice" else {"asked_at": NOON + 8.5}
        out = await inbox_context.slot_context(
            _make_state(tmp_path), slot, reply_ts=_at(7), **named
        )
        assert out is not None
        assert out["request"]["text"] == "What does this file say?"
        assert out["last_reply"]["text"] == "It is a menu."

    @pytest.mark.asyncio
    async def test_a_named_reply_is_shown_when_nothing_says_which_send_it_answers(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
        rows = [
            _timed(1, "user", "Move the build cache"),
            _sent(2, "What is for lunch?", "q1"),
            _timed(4, "assistant", "Pick one.\n[OPTIONS: Soup | Bread]"),
        ]
        slot = SimpleNamespace(messages=rows, _queue=[])
        out = await inbox_context.slot_context(
            _make_state(tmp_path), slot, choice=True, reply_ts=_at(4)
        )
        assert out == {"last_reply": {"text": "Pick one.", "truncated": False}}

    @pytest.mark.asyncio
    async def test_a_choice_whose_reply_left_the_chat_gives_no_context(self, tmp_path, monkeypatch):
        """An edit of what it answered replaced both while the list was being built."""
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
        st = _make_state(tmp_path)
        slot = st.get_or_create_slot("chat-9", origin=SlotOrigin.USER)
        slot.append("user", "The edited request", "msg msg-u")
        gone = "2026-12-20T10:00:02+00:00"
        assert await inbox_context.slot_context(st, slot, choice=True, reply_ts=gone) is None

    @pytest.mark.asyncio
    async def test_a_slot_with_no_transcript_gives_no_context(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
        st = _make_state(tmp_path)
        slot = st.get_or_create_slot("chat-empty", origin=SlotOrigin.USER)
        assert await inbox_context.slot_context(st, slot) is None


@pytest.mark.parametrize("briefed", [True, False], ids=["briefed", "old-shape"])
def test_the_tool_sends_the_brief_with_the_questions(monkeypatch, briefed):
    import kiro_crew.mcp_core as mcp_core
    import kiro_crew.mcp_tools.control as control

    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: SK)
    monkeypatch.setattr(control, "has_dashboard_surface", lambda sk: True)
    posts: list[tuple[str, dict]] = []

    def _post(path, body=None, **_kw):
        posts.append((path, json.loads(json.dumps(body or {}))))
        return {"ask_id": "", "clients": 0}

    monkeypatch.setattr(mcp_core, "_post", _post)
    args = _briefed() if briefed else {"questions": OLD_QUESTIONS}
    result = mcp_core._call_tool_inner("ask_question", args)
    assert isinstance(result, str) and "no dashboard window" in result
    ((path, body),) = posts
    assert path == "/api/agent-ask/open"
    if briefed:
        assert body["background"].startswith("I was moving")
        assert body["why_you"].startswith("Only you know")
        assert body["questions"][0]["recommended"] == "eu-west-1"
    else:
        assert sorted(body) == ["ask_id", "questions"]


# ── the tool's advertisement ────────────────────────────────────────────────


def _ask_descriptor() -> dict[str, Any]:
    from kiro_crew.mcp_tools.control_parts.schemas import schemas

    (descriptor,) = [d for d in schemas() if d["name"] == "ask_question"]
    return descriptor


def _brief_names(descriptor: dict[str, Any]) -> set[str]:
    props = descriptor["inputSchema"]["properties"]
    question = props["questions"]["items"]["properties"]
    option = question["options"]["items"]["properties"]
    return (set(props) | set(question) | set(option)) & {
        "background",
        "why_you",
        "recommended",
        "recommended_reason",
        "consequence",
    }


@pytest.fixture
def smart_tools(monkeypatch):
    """The setting as the tool list reads it: the config file, fresh per build."""

    def _set(on: bool) -> None:
        cfg = KiroCrewConfig()
        cfg.dashboard.smart_notification = on
        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: cfg))

    return _set


def test_the_tool_asks_for_no_brief_with_smart_notification_off(smart_tools):
    from kiro_crew.mcp_tools.control_parts.schemas import _ASK_BRIEF_SENTENCE

    smart_tools(False)
    descriptor = _ask_descriptor()
    assert _ASK_BRIEF_SENTENCE not in descriptor["description"]
    assert "notification center" not in descriptor["description"]
    assert _brief_names(descriptor) == set()


def test_the_tool_asks_for_the_brief_with_smart_notification_on(smart_tools):
    from kiro_crew.mcp_tools.control_parts.schemas import _ASK_BRIEF_SENTENCE

    smart_tools(True)
    descriptor = _ask_descriptor()
    assert _ASK_BRIEF_SENTENCE in descriptor["description"]
    assert descriptor["description"].count(_ASK_BRIEF_SENTENCE) == 1
    assert _brief_names(descriptor) == {
        "background",
        "why_you",
        "recommended",
        "recommended_reason",
        "consequence",
    }


@pytest.mark.parametrize("on", [False, True])
def test_the_notification_tool_says_what_is_shown_only_with_smart_notification_on(smart_tools, on):
    from kiro_crew.mcp_tools.catalog.messaging import _SMART_PRIORITY_SENTENCE, schemas

    smart_tools(on)
    tool = next(d for d in schemas() if d["name"] == "send_notification")
    text = tool["inputSchema"]["properties"]["priority"]["description"]
    assert text.endswith(_SMART_PRIORITY_SENTENCE) is on
    names = [d["name"] for d in schemas(names_only=True)]
    assert names == [d["name"] for d in schemas()]


def test_a_secret_in_the_summary_intent_is_redacted():
    """The intent is model-written: it is redacted like the chat texts before it is cut."""
    from kiro_crew.dashboard.inbox_context import newest_live_intent

    got = newest_live_intent(
        {"intents": [{"title": f"use token={SECRET}", "progress": "ok", "last_touched_turn": 1}]}
    )
    assert got is not None
    assert SECRET not in str(got)

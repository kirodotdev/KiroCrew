"""A Bot thread's return brief names the Bot's own goal, never the owner's last reply.

A Bot thread is long-lived, so the owner's newest message there is a reply in
passing (often a quote of the Bot's own message), not what the thread is for. The
goal line reads the Bot's Goals tab, and a Bot with no goal gets no goal line and
a caption that names none. A chat that is not a Bot's keeps the newest request.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_warm_task_brief_rotated_goal import _task_starts_now

from kiro_crew import history, member_goals
from kiro_crew import members as members_mod
from kiro_crew.dashboard import warm_task_brief
from kiro_crew.dashboard import warm_task_brief_checking as checking
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.dashboard.warm_task_brief import TaskSnapshot
from kiro_crew.history import ConversationLog

REPLY = "> An award seat you've been waiting for is open.\n\nI don't see it"


def _snapshot(bot_goal: str | None, **ledgers) -> TaskSnapshot:
    return TaskSnapshot(
        slot_key="member-hermes",
        history_key="member-hermes",
        original_request=REPLY,
        fingerprint="f",
        session_state=ledgers.get("session_state", {}),
        conductor=ledgers.get("conductor"),
        work_items=(),
        previous_claim="",
        newest_request=REPLY,
        bot_goal=bot_goal,
    )


@pytest.fixture
def goals(monkeypatch):
    """The Bot ``hermes``'s goal record, as the test sets it."""
    held: list[str] = []
    monkeypatch.setattr(members_mod, "member_slug", lambda name, config=None: name)

    def read_goals(slug, member):
        assert (slug, member) == ("hermes", "hermes")
        return {"goals": [{"text": text} for text in held]}

    monkeypatch.setattr(member_goals, "read_goals", read_goals)
    return held


def _bot_slot():
    return SimpleNamespace(mode=members_mod.DM_SLOT_MODE, agent="hermes")


def test_a_bot_thread_names_the_bots_own_goals(goals):
    goals.extend(["Find cheap rentals", "Watch award seats"])
    snapshot = _snapshot(warm_task_brief._bot_goal(_bot_slot()))
    assert warm_task_brief._goal(snapshot) == "Find cheap rentals; Watch award seats"


def test_the_snapshot_of_a_bot_thread_reads_the_bots_goals(goals, tmp_path, monkeypatch):
    """Through the real snapshot read, not a hand-built snapshot."""
    goals.append("Find cheap rentals")
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", 1 << 20)
    log = ConversationLog(base_dir=tmp_path)
    slot = _ChatSlot("chat-s1")
    slot.mode, slot.agent = members_mod.DM_SLOT_MODE, "hermes"
    key = slot_history_key(slot)
    monkeypatch.setattr(warm_task_brief, "read_state", lambda key: {"phase": "implementing"})
    log.append(key, "user", REPLY)
    _task_starts_now(log, key, monkeypatch)
    snapshot = warm_task_brief._snapshot_sync(SimpleNamespace(conversation_log=log), slot)
    assert snapshot is not None and snapshot.bot_goal == "Find cheap rentals"
    assert warm_task_brief._goal(snapshot) == "Find cheap rentals"


@pytest.mark.parametrize(
    "ledgers",
    [{"conductor": {"goal": "the ledger goal"}}, {"session_state": {"goal": "the ledger goal"}}],
)
def test_a_ledger_goal_wins_over_the_bots_goals(ledgers):
    assert warm_task_brief._goal(_snapshot("Find cheap rentals", **ledgers)) == "the ledger goal"


def test_a_bot_with_no_goal_has_no_goal_line_and_its_caption_names_none(goals):
    snapshot = _snapshot(warm_task_brief._bot_goal(_bot_slot()))
    assert warm_task_brief._goal(snapshot) == ""
    assert checking.checking_text("en", "", 0, 1, 0) == "Checking 1 task."
    assert checking.checking_text("en", "", 0, 0, 0) == "Catching you up."


@pytest.mark.parametrize("broken", ["record", "config"])
def test_an_unreadable_goal_record_or_config_reads_as_no_goal(monkeypatch, broken):
    def unreadable(*_args, **_kwargs):
        raise member_goals.GoalsUnreadable("bad record") if broken == "record" else RuntimeError

    monkeypatch.setattr(members_mod, "member_slug", lambda name, config=None: name)
    monkeypatch.setattr(member_goals, "read_goals", unreadable)
    if broken == "config":
        monkeypatch.setattr(members_mod, "member_slug", unreadable)
    assert warm_task_brief._bot_goal(_bot_slot()) == ""


def test_a_chat_that_is_not_a_bots_keeps_the_newest_request():
    assert warm_task_brief._bot_goal(SimpleNamespace(mode="", agent="")) is None
    assert "I don't see it" in warm_task_brief._goal(_snapshot(None))


@pytest.mark.parametrize("language", sorted(checking._TEXT))
def test_every_caption_language_renders_a_line_without_a_goal(language):
    with_tasks = checking.checking_text(language, "", 0, 1, 0)
    alone = checking.checking_text(language, "", 0, 0, 0)
    assert with_tasks == checking._NO_GOAL[language][0].format(parts=with_tasks_part(language))
    assert alone == checking._NO_GOAL[language][1] and "“" not in alone + with_tasks


def with_tasks_part(language: str) -> str:
    return checking._TEXT[language][3][1][0].format(n=1)

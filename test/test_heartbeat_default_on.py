"""A new Bot's Heartbeat turns on with its first goal; a Bot made before keeps it off.

``member_goals_default.owe_heartbeat_default`` stamps a Bot the create route just made. Its first
goal save spends the stamp: a Goals tab save (no Heartbeat answer) turns the Heartbeat on
and schedules it, a goal card's unticked box keeps it off, and once spent nothing turns it
on again.
"""

from __future__ import annotations

from pathlib import Path

from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _owner,
    _owner_ok,
    _quiet_sel,
    _reminder_state,
    _schedules,
    _seed,
    _slug,
)

from kiro_crew import member_goals, member_goals_default

HB = member_goals.CADENCE_HEARTBEAT


def _save(state, slug: str, text: str, **extra) -> int:
    body = {"member": ORDINARY, "long_term": text, **extra}
    status, _ = _owner(state, "PUT", f"/api/members/{slug}/goals/long-term", body)
    return status


def _rec(slug: str) -> dict:
    return member_goals.read_goals(slug, ORDINARY)


def test_a_new_bots_first_goal_from_the_goals_tab_turns_its_heartbeat_on(tmp_path: Path) -> None:
    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
    member_goals_default.owe_heartbeat_default(slug, ORDINARY)
    assert _rec(slug)["heartbeat_default"] == member_goals.HEARTBEAT_DEFAULT_OWED
    assert _rec(slug)["schedules"][HB] is False
    assert _save(state, slug, "Keep docs current") == 200
    rec = _rec(slug)
    assert rec["schedules"][HB] is True
    assert rec["heartbeat_default"] == member_goals.HEARTBEAT_DEFAULT_SPENT
    assert len(_schedules(state, slug, HB)) == 1


def test_a_bot_made_before_keeps_its_heartbeat_off(tmp_path: Path) -> None:
    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
    assert _save(state, slug, "Keep docs current") == 200
    assert _rec(slug)["schedules"][HB] is False
    assert _rec(slug)["heartbeat_default"] is None
    assert _schedules(state, slug, HB) == []


def test_an_unticked_goal_card_box_keeps_it_off_and_spends_the_default(tmp_path: Path) -> None:
    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
    member_goals_default.owe_heartbeat_default(slug, ORDINARY)
    declined = member_goals.HEARTBEAT_OFFER_DECLINED
    assert _save(state, slug, "Keep docs current", heartbeat_offer=declined) == 200
    rec = _rec(slug)
    assert rec["schedules"][HB] is False
    assert rec["heartbeat_default"] == member_goals.HEARTBEAT_DEFAULT_SPENT


def test_an_owner_who_turns_it_off_keeps_it_off_after_the_goals_come_back(
    tmp_path: Path,
) -> None:
    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
    member_goals_default.owe_heartbeat_default(slug, ORDINARY)
    assert _save(state, slug, "Keep docs current") == 200
    status, _ = _owner(
        state,
        "PUT",
        f"/api/members/{slug}/goals/schedules",
        {"member": ORDINARY, HB: False},
    )
    assert status == 200 and _rec(slug)["schedules"][HB] is False
    gid = _rec(slug)["goals"][0]["id"]
    assert _save(state, slug, "", goal_id=gid) == 200
    assert _save(state, slug, "Keep every doc current") == 200
    assert _rec(slug)["schedules"][HB] is False


def test_a_record_that_already_has_a_goal_is_not_stamped() -> None:
    _seed()
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, "Keep docs current", by="user")
    member_goals_default.owe_heartbeat_default(slug, ORDINARY)
    assert _rec(slug)["heartbeat_default"] is None


def test_an_adopted_record_spends_the_deleted_bots_unused_default(tmp_path: Path) -> None:
    """A kept store's goal record carries the deleted Bot's stamp; the create route spends
    it for the adopting Bot before publishing it, so its first goal leaves the Heartbeat off."""
    from types import SimpleNamespace

    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
    member_goals_default.owe_heartbeat_default(slug, ORDINARY)
    cfg = SimpleNamespace(agents={ORDINARY: SimpleNamespace(member_id=slug)})
    member_goals_default.owe_heartbeat_default_for(cfg, ORDINARY, adopted=True)
    assert _rec(slug)["heartbeat_default"] == member_goals.HEARTBEAT_DEFAULT_SPENT
    assert _save(state, slug, "Keep docs current") == 200
    assert _rec(slug)["schedules"][HB] is False


def test_a_stamp_written_before_publication_names_the_stable_id(tmp_path: Path) -> None:
    """The config on disk cannot confirm the id yet, so the write says it: a Bot of
    another name that adopts the kept record can still save its first goal."""
    from types import SimpleNamespace

    _seed()
    slug = _slug(ORDINARY)
    made = SimpleNamespace(member_id=slug)
    cfg = SimpleNamespace(agents={"Unpublished": made, ORDINARY: made})
    member_goals_default.owe_heartbeat_default_for(cfg, "Unpublished")
    member_goals_default.owe_heartbeat_default_for(cfg, ORDINARY, adopted=True)
    assert _rec(slug)["heartbeat_default"] == member_goals.HEARTBEAT_DEFAULT_SPENT
    member_goals.set_goal(slug, ORDINARY, "Keep docs current", by="user")
    assert _rec(slug)["schedules"][HB] is False


def test_an_adopter_whose_kept_record_cannot_be_read_refuses_the_create(monkeypatch) -> None:
    """A stamp left owed would turn the adopter's Heartbeat on unasked."""
    from types import SimpleNamespace

    import pytest

    def unreadable(*_a) -> None:
        raise member_goals.GoalsUnreadable("torn")

    monkeypatch.setattr(member_goals_default, "spend_heartbeat_default", unreadable)
    cfg = SimpleNamespace(agents={ORDINARY: SimpleNamespace(member_id="scout")})
    with pytest.raises(OSError):
        member_goals_default.owe_heartbeat_default_for(cfg, ORDINARY, adopted=True)
    monkeypatch.setattr(member_goals_default, "owe_heartbeat_default", unreadable)
    member_goals_default.owe_heartbeat_default_for(cfg, ORDINARY)  # a new Bot: logged, not raised


def test_a_first_goal_the_bot_writes_itself_spends_the_default_and_turns_nothing_on() -> None:
    """Its own write schedules nothing, so it turns nothing on; and a later first goal
    the owner saves (after removing every goal) does not either."""
    _seed()
    slug = _slug(ORDINARY)
    member_goals_default.owe_heartbeat_default(slug, ORDINARY)
    result = member_goals.set_goal(slug, ORDINARY, "Keep docs current", by="crewmate")
    assert result["heartbeat_on"] is False
    assert _rec(slug)["schedules"][HB] is False
    assert _rec(slug)["heartbeat_default"] == member_goals.HEARTBEAT_DEFAULT_SPENT
    gid = _rec(slug)["goals"][0]["id"]
    member_goals.set_goal(slug, ORDINARY, "", by="user", goal_id=gid)
    again = member_goals.set_goal(slug, ORDINARY, "Keep every doc current", by="user")
    assert again["heartbeat_on"] is False

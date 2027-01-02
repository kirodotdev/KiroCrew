"""A wake-up set on a crew turn the Shared Crew preview keeps from the chat's mode.

Under the preview, a Bot's message to its worker, a conductor's to its worker, a cron
delivery or a loop opens a turn that does not follow the chat's mode
(``deny_override.turn_opens_in_chat_mode``), yet its ordinary calls take the chat's Trust
and YOLO (``grant_answers.turn_grant``). A wake-up it sets gets that same right,
:data:`wake_rights.LISTED`, and no more; text from outside the crew still gives none.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import wake_rights
from kiro_crew.dashboard import deny_override


def _set_preview(monkeypatch: pytest.MonkeyPatch, preview: bool) -> None:
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: preview)


def _turn(**marks: Any) -> SimpleNamespace:
    """A running turn a peer chat's ``session_send`` opened, with *marks* over it."""
    fields: dict[str, Any] = {
        "_card_origin": False,
        "_crew_log_actor": "crew",
        "_outside_text": False,
        "_turn_provenance_restored": False,
        "_queued_entries": (),
        "_directive_user_origin": False,
        "_directive_owner_origin": False,
        "_directive_channel_origin": False,
        "_directive_teammate_origin": (),
        "_listed_sender": False,
    }
    fields.update(marks)
    return SimpleNamespace(**fields)


def _worker(monkeypatch: pytest.MonkeyPatch, turn: SimpleNamespace, **slot: Any) -> Any:
    """A worker chat running *turn*, opened as the dashboard opens a turn."""
    worker = SimpleNamespace(
        running=True,
        _running_turn=turn,
        _turn_owner_sent=False,
        _turn_teammate_sent=False,
        _turn_contributors=(),
        _turn_channel_origin=False,
        _turn_channel_narrowed=False,
        _turn_foreign_steered=False,
        _turn_run_from_channel=False,
        _turn_job_wake=False,
        _turn_mode_opener=False,
        _others_wrote=False,
        _wake_foreign_wrote=False,
        _app="",
        unattended=False,
    )
    monkeypatch.setattr(deny_override, "mark_others_wrote", lambda s: None)
    monkeypatch.setattr(deny_override, "mark_wake_foreign", lambda s: None)
    deny_override.note_turn_opener(
        worker,
        turn._crew_log_actor,
        turn._directive_owner_origin,
        outside_text=deny_override.opener_is_outside(turn),
    )
    for name, value in slot.items():
        setattr(worker, name, value)
    return worker


@pytest.mark.parametrize("actor", ["crew", "cron", "autonudge", "subagent", "resource"])
def test_under_the_preview_a_crew_turn_gives_its_wake_up_the_chats_grants(
    monkeypatch: pytest.MonkeyPatch, actor: str
) -> None:
    _set_preview(monkeypatch, True)
    worker = _worker(monkeypatch, _turn(_crew_log_actor=actor))
    assert deny_override.turn_follows_chat_mode(worker) is False
    assert wake_rights.setter_follows(worker) == wake_rights.LISTED


def test_with_no_preview_the_same_turn_still_gives_the_chats_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_preview(monkeypatch, False)
    assert wake_rights.setter_follows(_worker(monkeypatch, _turn())) is True


_NO_RIGHT: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "a Dashboard card's reply": ({"_card_origin": True}, {}),
    "an app's turn": ({"_crew_log_actor": "app"}, {}),
    "another dashboard user's": ({"_directive_user_origin": True, "_crew_log_actor": "user"}, {}),
    "a queue entry read back from disk": ({"_turn_provenance_restored": True}, {}),
    "a messaging channel's turn": ({}, {"_turn_channel_origin": True}),
    "a channel steer": ({}, {"_turn_channel_narrowed": True}),
    "an app's or teammate's steer": ({}, {"_turn_foreign_steered": True}),
    "a workflow run channel content started": ({}, {"_turn_run_from_channel": True}),
    "an app's worker": ({}, {"_app": "example-app"}),
    "an unattended worker": ({}, {"unattended": True}),
    "no running turn": ({}, {"running": False}),
}


@pytest.mark.parametrize(("turn_marks", "slot_marks"), _NO_RIGHT.values(), ids=_NO_RIGHT.keys())
def test_text_from_outside_the_crew_still_gives_its_wake_up_no_right(
    monkeypatch: pytest.MonkeyPatch, turn_marks: dict[str, Any], slot_marks: dict[str, Any]
) -> None:
    _set_preview(monkeypatch, True)
    worker = _worker(monkeypatch, _turn(**turn_marks), **slot_marks)
    assert wake_rights.setter_follows(worker) is False


def test_a_job_wake_that_takes_no_grant_gives_its_wake_up_no_right(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import background_tasks

    _set_preview(monkeypatch, True)
    monkeypatch.setattr(background_tasks, "wake_withholds_grants", lambda slot: True)
    worker = _worker(monkeypatch, _turn(), _turn_job_wake=True)
    assert wake_rights.setter_follows(worker) is False


def test_a_teammate_no_longer_admitted_gives_its_wake_up_no_right(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_preview(monkeypatch, True)
    monkeypatch.setattr(deny_override, "contributors_admitted", lambda slot: False)
    assert wake_rights.setter_follows(_worker(monkeypatch, _turn())) is False

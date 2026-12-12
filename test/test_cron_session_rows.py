"""``ScriptContext.list_sessions()`` rows, projected from the slot list's frame."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from kiro_crew.cron_session_rows import SESSION_STATUSES, muted_apps_from_config, session_state_rows

_EPOCH = "2026-11-20T00:00:00+00:00"


def _slot(**fields: object) -> dict:
    row: dict = {
        "key": "chat-1",
        "title": "Fix the build",
        "folder_id": "f1",
        "memory_mode": "persistent",
        "running": False,
        "pending_approval": False,
        "needs_input": False,
        "has_options": False,
        "interrupted": False,
        "last_activity_ts": "2026-11-26T10:00:00+00:00",
        "last_agent_ts": "2026-11-26T09:59:00+00:00",
        "unread_ts": "2026-11-26T09:59:00+00:00",
        "last_read_ts": "2026-11-26T09:59:00+00:00",
        "read_epoch": _EPOCH,
    }
    row.update(fields)
    return row


def test_a_row_carries_the_documented_fields():
    (row,) = session_state_rows([_slot()])

    assert row == {
        "slot": "chat-1",
        "title": "Fix the build",
        "folder_id": "f1",
        "status": "idle",
        "unread": False,
        "last_activity": "2026-11-26T10:00:00+00:00",
        "last_reply": "2026-11-26T09:59:00+00:00",
    }


@pytest.mark.parametrize(
    "fields,status",
    [
        ({"running": True, "pending_approval": True}, "awaiting_approval"),
        ({"running": True, "needs_input": True}, "awaiting_answer"),
        ({"running": True}, "working"),
        ({"has_options": True}, "awaiting_choice"),
        ({"interrupted": True}, "interrupted"),
        ({}, "idle"),
    ],
)
def test_the_most_urgent_state_wins(fields, status):
    (row,) = session_state_rows([_slot(**fields)])

    assert row["status"] == status
    assert status in SESSION_STATUSES


@pytest.mark.parametrize(
    "fields,unread",
    [
        ({"unread_ts": "2026-11-26T11:00:00+00:00"}, True),
        ({"unread_ts": "2026-11-26T11:00:00Z"}, True),
        ({"unread_ts": "2026-11-26T11:00:00+00:00", "last_read_ts": None}, True),
        ({"unread_ts": "2026-11-19T00:00:00+00:00", "last_read_ts": None}, False),
        ({"unread_ts": "2026-11-26T11:00:00+00:00", "read_epoch": None}, None),
        ({"unread_ts": "2026-11-26T11:00:00+00:00", "read_epoch": "not a time"}, None),
        ({"unread_ts": None, "read_epoch": None}, None),
        ({"unread_ts": None}, False),
        ({"unread_ts": "not a time"}, False),
        ({"unread_ts": "2026-11-26T11:00:00+00:00", "muted": True}, False),
    ],
    ids=[
        "newer-reply",
        "z-suffix",
        "never-read",
        "before-epoch",
        "no-epoch",
        "bad-epoch",
        "no-epoch-no-reply",
        "no-reply",
        "bad",
        "muted",
    ],
)
def test_unread_follows_the_sidebar_badge_rule(fields, unread):
    (row,) = session_state_rows([_slot(**fields)])

    assert row["unread"] is unread


@pytest.mark.parametrize(
    "fields",
    [
        {"memory_mode": "incognito"},
        {"memory_mode": "temporary"},
        {"slack_origin_channel": "C123"},
        {"key": ""},
    ],
    ids=["incognito", "temporary", "channel-born", "no-key"],
)
def test_private_and_channel_chats_are_left_out(fields):
    assert session_state_rows([_slot(**fields)]) == []


def test_a_malformed_entry_is_skipped_and_order_is_kept():
    rows = session_state_rows([_slot(key="a"), "junk", _slot(key="b")])

    assert [r["slot"] for r in rows] == ["a", "b"]


_NEW = "2026-11-26T11:00:00+00:00"


def _unread_of(slots: list, key: str, muted_apps=frozenset()) -> bool | None:
    return {r["slot"]: r["unread"] for r in session_state_rows(slots, muted_apps)}[key]


def test_a_worker_its_creator_mutes_is_not_unread():
    conductor = _slot(key="lead", mutes_opened=True)
    middle = _slot(key="mid", created_by="lead")
    worker = _slot(key="w", created_by="mid", unread_ts=_NEW)

    assert _unread_of([conductor, middle, worker], "w") is False
    # The creator itself is not muted by its own flag.
    assert _unread_of([_slot(key="lead", mutes_opened=True, unread_ts=_NEW)], "lead") is True


@pytest.mark.parametrize(
    "slots",
    [
        [_slot(key="w", app="research", unread_ts=_NEW)],
        [
            _slot(key="app-root", app="research"),
            _slot(key="w", created_by="app-root", unread_ts=_NEW),
        ],
    ],
    ids=["own-app", "creator-app"],
)
def test_a_chat_of_a_muted_app_is_not_unread(slots):
    assert _unread_of(slots, "w", frozenset({"research"})) is False
    assert _unread_of(slots, "w", frozenset({"other"})) is True


@pytest.mark.parametrize(
    "fields,muted_apps,unread",
    [
        ({"muted": True}, frozenset(), True),
        ({"app": "research"}, frozenset({"research"}), True),
        ({"app": "research"}, None, False),
        ({}, None, True),
    ],
    ids=["row-muted", "app-muted", "app-mutes-unknown", "unmuted-app-mutes-unknown"],
)
def test_a_failed_turn_badges_a_muted_chat_once_the_app_mutes_are_known(fields, muted_apps, unread):
    """``badgeMissed``: ``isSlotMuted(...) && !(mutedApps && row.unread_failed)``."""
    slots = [_slot(key="w", unread_ts=_NEW, unread_failed=True, **fields)]

    assert _unread_of(slots, "w", muted_apps) is unread


def test_unknown_app_mutes_count_every_listed_app_as_muting():
    slots = [_slot(key="w", app="research", unread_ts=_NEW), _slot(key="plain", unread_ts=_NEW)]

    assert _unread_of(slots, "w", None) is False
    assert _unread_of(slots, "plain", None) is True


def test_a_created_by_cycle_ends_the_walk_unmuted():
    slots = [
        _slot(key="a", created_by="b", unread_ts=_NEW),
        _slot(key="b", created_by="a"),
    ]

    assert _unread_of(slots, "a") is True


def test_a_creator_outside_the_list_ends_the_walk_unmuted():
    assert _unread_of([_slot(key="w", created_by="gone", unread_ts=_NEW)], "w") is True


def test_the_app_mutes_come_from_mute_sessions(monkeypatch):
    from kiro_crew.config import loader

    apps = {"a": SimpleNamespace(mute_sessions=True), "b": SimpleNamespace(mute_sessions=False)}
    monkeypatch.setattr(
        loader.KiroCrewConfig, "load", classmethod(lambda cls: SimpleNamespace(apps=apps))
    )

    assert muted_apps_from_config() == frozenset({"a"})


def test_an_unreadable_config_leaves_the_app_mutes_unknown(monkeypatch):
    from kiro_crew.config import loader

    def broken(cls):
        raise OSError("config.json unreadable")

    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(broken))

    assert muted_apps_from_config() is None


def test_the_real_slot_frame_projects_a_status_unread_and_creator_mute():
    """Fed ``_ChatSlot.to_dict()``, so a rename in ``slot_projection`` fails here."""
    from kiro_crew.dashboard.state import _ChatSlot

    now = datetime.now(timezone.utc).isoformat()  # an old options ending stops waiting

    def frame(key: str, **attrs: object) -> dict:
        slot = _ChatSlot(key)
        for name, value in attrs.items():
            setattr(slot, name, value)
        reply = {"role": "assistant", "content": "Pick one.\n[OPTIONS: A | B]", "ts": now}
        slot.messages.append(reply)
        return {**slot.to_dict(), "read_epoch": _EPOCH, "last_read_ts": None}

    rows = session_state_rows(
        [
            frame("lead", title="Lead", mutes_opened=True),
            frame("worker", title="Worker", _created_by="lead"),
        ]
    )

    assert [(r["slot"], r["title"], r["status"], r["unread"]) for r in rows] == [
        ("lead", "Lead", "awaiting_choice", True),
        ("worker", "Worker", "awaiting_choice", False),
    ]
    assert rows[0]["last_reply"] == now


def test_an_epochless_row_is_unknown_not_read():
    row = _slot(unread_ts=_NEW)
    del row["read_epoch"]

    (projected,) = session_state_rows([row])

    assert projected["unread"] is None


def test_a_member_scoped_list_reads_unread_unknown_on_every_row():
    """``slot_detail`` strips ``PIN_ORDER_FIELDS`` for an app or member caller, so
    the person's read times never reach it and no row may claim to be read."""
    from kiro_crew.dashboard.pinned_session_order import PIN_ORDER_FIELDS

    assert {"read_epoch", "last_read_ts"} <= PIN_ORDER_FIELDS
    full = [
        _slot(key="new", unread_ts=_NEW),
        _slot(key="seen"),
        _slot(key="muted", unread_ts=_NEW, muted=True, unread_failed=True),
    ]
    scoped = [{k: v for k, v in p.items() if k not in PIN_ORDER_FIELDS} for p in full]

    assert [r["unread"] for r in session_state_rows(full)] == [True, False, True]
    assert [r["unread"] for r in session_state_rows(scoped)] == [None, None, None]

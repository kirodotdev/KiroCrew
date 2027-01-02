"""The chat row builder behind ``GET /v1/crew/chats``: one allowlist, one listing rule.

Rows come in as the sidebar's slot rows and leave as ``ChatSummary`` rows. These tests
pin what may leave (the allowlist equals the OpenAPI schema), which chats are never
listed, how ids are made, and how a list is ordered.
"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from yaml_helpers import load_yaml_file

from kiro_crew.dashboard import crew_api_chat_names as names
from kiro_crew.dashboard import crew_api_chat_rows as rows_mod
from kiro_crew.dashboard.state import NEW_SESSION_TITLE
from kiro_crew.shared_crew.contracts import (
    AttributionAvailability,
    Principal,
    PrincipalKind,
    SessionAttribution,
)
from kiro_crew.testing.synthetic_credentials import github_classic

_SPEC = Path(__file__).resolve().parents[1] / "docs/request-for-change/assets/crew-api"
_COMPONENTS = load_yaml_file(_SPEC / "components.yaml")["components"]
KEY = b"k" * 32
OWNER = Principal(id="p_" + "a" * 32, kind=PrincipalKind.HUMAN)
TEAMMATE = Principal(id="p_" + "b" * 32, kind=PrincipalKind.HUMAN)
MODELS = frozenset({"kirocrew", "writer"})


def _is_owner(principal: Principal) -> bool:
    return principal.id == OWNER.id


def _slot(**fields: Any) -> SimpleNamespace:
    base = {
        "_pending_memory_mode": None,
        "_dashboard_card_exempt": False,
        "channel_origin": False,
        "linked_session_key": "",
        "_attribution": None,
    }
    return SimpleNamespace(**{**base, **fields})


def _row(key: str, **fields: Any) -> dict[str, Any]:
    base = {
        "key": key,
        "history_key": f"dashboard:{key}",
        "title": "Plan the week",
        "agent": "kirocrew",
        "memory_mode": "persistent",
        "app": "",
        "created": "2026-12-01T10:00:00+00:00",
        "last_turn_ts": "2026-12-01T10:05:00+00:00",
        "last_activity_ts": "2026-12-01T10:06:00+00:00",
        "running": False,
        "pending_approval": False,
        "needs_input": False,
        "has_options": False,
        "last_conv_role": "assistant",
        # Content a row must never carry.
        "last_message": "the secret plan",
        "prompt_preview": "the user's words",
        "options": ["yes", "no"],
        "project": "/home/someone/work",
    }
    return {**base, **fields}


def _build(rows: list[dict], slots: dict | None = None, **kw: Any) -> list[dict]:
    slots = slots if slots is not None else {row["key"]: _slot() for row in rows}
    return rows_mod.build(
        rows,
        slots,
        id_key_bytes=kw.pop("key", KEY),
        instance=kw.pop("instance", "inst-1"),
        titles=kw.pop("titles", True),
        models=kw.pop("models", MODELS),
        is_owner=_is_owner,
        shared=kw.pop("shared", False),
    )


def test_the_allowlist_is_the_schema() -> None:
    schema = _COMPONENTS["schemas"][names.SCHEMA]
    # ``crew`` is only in the answer to a change of a chat (test_crew_api_chat_edit.py).
    assert set(rows_mod.FIELDS) == set(schema["properties"]) - {"crew"} == set(schema["required"])
    assert schema["additionalProperties"] is False
    assert schema["properties"]["object"]["const"] == names.OBJECT
    assert schema["properties"]["id"]["pattern"].startswith("^" + names.ID_PREFIX)
    assert schema["properties"]["title"]["maxLength"] == rows_mod.TITLE_MAX_CHARS
    assert list(schema["properties"]["status"]["examples"]) == list(rows_mod.STATUSES)


def test_a_row_carries_only_the_allowlist_and_validates() -> None:
    (row,) = _build([_row("chat-1")])
    assert list(row) == list(rows_mod.FIELDS)
    Draft202012Validator(
        {"$ref": f"#/components/schemas/{names.SCHEMA}", "components": _COMPONENTS}
    ).validate(row)
    text = repr(row)
    for content in ("the secret plan", "the user's words", "/home/someone", "chat-1"):
        assert content not in text
    assert row["created_at"] == 1796119200
    assert row["last_activity_at"] == 1796119560
    assert (row["object"], row["instance"], row["model"]) == ("chat", "inst-1", "kirocrew")
    assert (row["status"], row["last_speaker"], row["conductor"]) == ("idle", "agent", False)


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="requires POSIX timezone handling")
@pytest.mark.parametrize(
    ("zone", "offset"),
    [
        ("CST-8", "+08:00"),
        ("UTC0", "+00:00"),
        ("LINT-14", "+14:00"),
        ("NST3:30", "-03:30"),
    ],
)
def test_naive_times_are_local_and_aware_times_keep_their_offset(
    monkeypatch: pytest.MonkeyPatch, zone: str, offset: str
) -> None:
    try:
        with monkeypatch.context() as patch:
            patch.setenv("TZ", zone)
            time.tzset()
            naive = "2026-12-01T10:00:00"
            assert rows_mod.unix_seconds(naive) == rows_mod.unix_seconds(naive + offset)
            assert rows_mod.unix_seconds(naive + "+00:00") == 1796119200
    finally:
        # The context restores TZ before libc refreshes its cached timezone.
        time.tzset()


@pytest.mark.parametrize(
    ("flags", "status"),
    [
        (
            {"pending_approval": True, "needs_input": True, "has_options": True, "running": True},
            "needs_approval",
        ),
        ({"needs_input": True, "has_options": True, "running": True}, "needs_input"),
        ({"has_options": True, "running": True}, "needs_choice"),
        ({"running": True}, "running"),
        ({}, "idle"),
    ],
)
def test_status_takes_the_first_that_holds(flags: dict, status: str) -> None:
    (row,) = _build([_row("c", **flags)])
    assert row["status"] == status


@pytest.mark.parametrize(
    ("role", "speaker"), [("user", "user"), ("assistant", "agent"), ("", None)]
)
def test_last_speaker(role: str, speaker: str | None) -> None:
    (row,) = _build([_row("c", last_conv_role=role)])
    assert row["last_speaker"] == speaker


def test_a_model_no_list_holds_is_null() -> None:
    (row,) = _build([_row("c", agent="retired-agent")])
    assert row["model"] is None


def test_a_title_is_redacted_then_clamped() -> None:
    secret = github_classic(seed=41)
    (row,) = _build([_row("c", title="x" * 70 + secret)])
    assert secret not in row["title"]
    assert len(row["title"]) <= rows_mod.TITLE_MAX_CHARS
    (hidden,) = _build([_row("c")], titles=False)
    assert hidden["title"] is None


def test_an_untitled_chat_has_a_null_title_not_the_placeholder() -> None:
    (row,) = _build([_row("c", title=NEW_SESSION_TITLE)])
    assert row["title"] is None


@pytest.mark.parametrize(
    ("row_fields", "slot_fields"),
    [
        ({"memory_mode": "incognito"}, {}),
        ({"memory_mode": "temporary"}, {}),
        ({"memory_mode": None}, {}),
        ({}, {"_pending_memory_mode": "incognito"}),
        ({"app": "some-app"}, {}),
        ({}, {"channel_origin": True}),
        ({}, {"linked_session_key": "slack:1700000000.000100"}),
        ({"slack_origin_channel": "C1"}, {}),
        ({}, {"_dashboard_card_exempt": True}),
        ({"history_key": ""}, {}),
    ],
)
def test_a_chat_that_must_not_be_listed_is_left_out(row_fields: dict, slot_fields: dict) -> None:
    row = _row("c", **row_fields)
    assert _build([row], {"c": _slot(**slot_fields)}) == []


def test_a_channel_shaped_key_is_left_out() -> None:
    row = _row("slack:1700000000.000100")
    assert _build([row]) == []


@pytest.mark.parametrize(
    ("key", "shown"),
    [
        ("resp-g-" + "0" * 32, False),
        ("dashboard:resp-g-" + "0" * 32, False),
        ("resp-" + "0" * 32, True),
    ],
)
def test_a_reopened_session_of_a_grants_turn_is_left_out(key: str, shown: bool) -> None:
    """History reopens it as an ordinary chat of the owner's: no app, not exempt,
    persistent. Its key still says a local grant's turn ran on it, so its title,
    which may be that app's prompt, is listed to no app. The owner's own API
    session, reopened the same way, is the control."""
    assert bool(_build([_row(key)])) is shown


def test_a_row_without_its_live_slot_is_left_out() -> None:
    assert _build([_row("c")], {}) == []


def _recorded(creator: Principal) -> SessionAttribution:
    return SessionAttribution(creator=creator, availability=AttributionAvailability.RECORDED)


def test_shared_crew_lists_only_the_owners_recorded_chats() -> None:
    slots = {
        "mine": _slot(_attribution=_recorded(OWNER)),
        "theirs": _slot(_attribution=_recorded(TEAMMATE)),
        "legacy": _slot(_attribution=SessionAttribution.legacy()),
        "unstamped": _slot(),
    }
    rows = [_row(key) for key in slots]
    assert [r["id"] for r in _build(rows, slots, shared=True)] == [
        rows_mod.chat_id(KEY, "dashboard:mine")
    ]
    # Without Shared Crew only a teammate's recorded chat is left out.
    kept = _build(rows, slots, shared=False)
    assert rows_mod.chat_id(KEY, "dashboard:theirs") not in {r["id"] for r in kept}
    assert len(kept) == 3


def test_an_id_is_keyed_on_the_history_key_and_the_same_for_every_caller() -> None:
    first = _build([_row("chat-1", history_key="dashboard:abc")])[0]["id"]
    # The same chat back under another slot key after a restart: the same id.
    again = _build([_row("chat-7", history_key="dashboard:abc")])[0]["id"]
    assert first == again == rows_mod.chat_id(KEY, "dashboard:abc")
    assert first.startswith(names.ID_PREFIX) and len(first) == len(names.ID_PREFIX) + 32
    assert _build([_row("chat-1", history_key="dashboard:abc")], key=b"o" * 32)[0]["id"] != first


@pytest.mark.parametrize("origin_live", [False, True])
def test_a_borrowing_result_tab_is_not_a_chat(origin_live: bool) -> None:
    source = [_row("workflow-run", history_key="dashboard:a"), _row("ordinary")]
    slots = {"workflow-run": _slot(linked_session_key="dashboard:a"), "ordinary": _slot()}
    if origin_live:
        source.append(_row("a"))
        slots["a"] = _slot()
    built = _build(source, slots)
    assert {row["id"] for row in built} == {
        rows_mod.chat_id(KEY, f"dashboard:{name}")
        for name in (["ordinary", "a"] if origin_live else ["ordinary"])
    }
    assert len(built) == len({row["id"] for row in built})


@pytest.mark.parametrize(
    ("key", "linked"),
    [
        ("ordinary", ""),
        ("fork", ""),
        ("resumed", "dashboard:resumed"),
        ("workflow-own-chat", "dashboard:workflow-own-chat"),
        ("cron-job", "cron:job"),
    ],
)
def test_a_chat_that_owns_its_transcript_is_listed(key: str, linked: str) -> None:
    source = _row(key, history_key=linked or f"dashboard:{key}")
    assert len(_build([source], {key: _slot(linked_session_key=linked)})) == 1


def test_a_result_tab_cannot_replace_a_listed_parent() -> None:
    source = [
        _row("workflow-run", history_key="dashboard:parent", pending_approval=True),
        _row("parent", title="Parent"),
        _row("child", parent={"key": "parent"}),
    ]
    slots = {row["key"]: _slot() for row in source}
    slots["workflow-run"].linked_session_key = "dashboard:parent"
    built = _build(source, slots)
    parent = next(row for row in built if row["id"] == rows_mod.chat_id(KEY, "dashboard:parent"))
    child = next(row for row in built if row["id"] == rows_mod.chat_id(KEY, "dashboard:child"))
    assert child["parent_id"] == parent["id"]
    assert (parent["title"], parent["status"]) == ("Parent", "idle")
    assert len(built) == len({row["id"] for row in built}) == 2


@pytest.mark.parametrize("ancestor", [False, True])
def test_only_a_listed_creator_is_a_parent(ancestor: bool) -> None:
    parent_edge: dict[str, Any] = {"key": "parent"}
    if ancestor:
        parent_edge["ancestor"] = True
    built = _build([_row("parent"), _row("child", parent=parent_edge)])
    child = next(row for row in built if row["id"] == rows_mod.chat_id(KEY, "dashboard:child"))
    expected = None if ancestor else rows_mod.chat_id(KEY, "dashboard:parent")
    assert child["parent_id"] == expected


def test_a_tab_the_owner_nested_names_no_parent() -> None:
    """``via: "nest"`` is the sidebar's display nesting; the parent created nothing."""
    edge = {"slot": "parent", "key": "parent", "via": "nest"}
    built = _build([_row("parent"), _row("child", parent=edge)])
    child = next(row for row in built if row["id"] == rows_mod.chat_id(KEY, "dashboard:child"))
    assert child["parent_id"] is None


def test_a_parent_the_list_does_not_show_is_null() -> None:
    slots = {"parent": _slot(), "child": _slot(), "orphan": _slot(), "hidden": _slot()}
    rows = [
        _row("parent"),
        _row("child", parent={"key": "parent"}),
        _row("hidden", memory_mode="incognito"),
        _row("orphan", parent={"key": "hidden"}),
    ]
    by_key = {r["id"]: r for r in _build(rows, slots)}
    child = by_key[rows_mod.chat_id(KEY, "dashboard:child")]
    orphan = by_key[rows_mod.chat_id(KEY, "dashboard:orphan")]
    assert child["parent_id"] == rows_mod.chat_id(KEY, "dashboard:parent")
    assert orphan["parent_id"] is None


def test_rows_are_oldest_first_with_id_breaking_time_ties() -> None:
    source = [_row("new", created="2026-12-02T10:00:00+00:00"), _row("a"), _row("b")]
    built = _build(source)
    tied = sorted(rows_mod.chat_id(KEY, f"dashboard:{key}") for key in ("a", "b"))
    assert [row["id"] for row in built] == tied + [rows_mod.chat_id(KEY, "dashboard:new")]


def test_creation_time_is_the_transcripts_not_the_tabs() -> None:
    # A cron tab opened again on its transcript has a new tab time.
    slot = _slot(_disk_meta_created_at="2026-12-01T09:00:00+00:00")
    built = _build([_row("a")], {"a": slot})
    assert built[0]["created_at"] == 1796115600


@pytest.mark.parametrize("created", ["2026-12-01T10:00:00+00:00", "2026-12-02T11:00:00+00:00"])
def test_a_legacy_hydrated_chat_uses_the_slots_creation_time(created: str) -> None:
    slot = _slot(created_at=created, _disk_meta_observed=True, _disk_meta_created_at="")
    (row,) = _build([_row("a", created=created)], {"a": slot})
    assert row["created_at"] == rows_mod.unix_seconds(created)


@pytest.mark.parametrize("created", [None, "", "not-a-time"])
def test_a_row_without_a_valid_creation_time_is_null(created: object) -> None:
    (row,) = _build([_row("a", created=created)])
    assert row["created_at"] is None


def test_a_never_saved_chat_keeps_its_creation_time() -> None:
    created = "2026-12-01T10:00:00+00:00"
    slot = _slot(created_at=created, _disk_meta_observed=False, _disk_meta_created_at="")
    (row,) = _build([_row("a", created=created)], {"a": slot})
    assert row["created_at"] == rows_mod.unix_seconds(created)


def test_a_hydrated_chat_with_a_recorded_creation_time_keeps_it() -> None:
    created = "2026-12-01T10:00:00+00:00"
    slot = _slot(created_at=created, _disk_meta_observed=True, _disk_meta_created_at=created)
    (row,) = _build([_row("a", created=created)], {"a": slot})
    assert row["created_at"] == rows_mod.unix_seconds(created)


def test_redacted_title_never_cuts_through_a_flag():
    stem = "a" * (rows_mod.TITLE_MAX_CHARS - 1)
    assert rows_mod.redacted_title(stem + "\U0001f1fa\U0001f1f8b") == stem


def test_redacted_title_is_none_when_the_first_cluster_is_too_long():
    assert rows_mod.redacted_title("e" + "\u0301" * 100) is None


def _live_slot(key: str, **fields: Any) -> SimpleNamespace:
    return _slot(key=key, memory_mode="persistent", _app="", **fields)


def _live_state(slots: dict[str, Any], **fields: Any) -> SimpleNamespace:
    calls: list[str] = []

    def _serialize_slots(**_kw: Any) -> list[dict]:
        calls.append("serialize_slots")
        return []

    def _serialize_slot(_slot: Any, **_kw: Any) -> dict:
        calls.append("serialize_slot")
        return {}

    return SimpleNamespace(
        _slots=slots,
        _slots_under_construction=set(),
        _ready_workers={},
        serialize_slots=_serialize_slots,
        serialize_slot=_serialize_slot,
        calls=calls,
        **fields,
    )


def test_minimal_rows_serialize_nothing_and_match_the_sidebar_fields() -> None:
    """Finding one chat must not build every chat's sidebar row (#64034)."""
    slots = {f"chat-{n}": _live_slot(f"chat-{n}") for n in range(50)}
    state = _live_state(slots)
    rows = list(rows_mod.live_minimal_rows(state))
    assert state.calls == []
    assert [row for row, _slot in rows] == [
        {
            "key": f"chat-{n}",
            "history_key": f"dashboard:chat-{n}",
            "memory_mode": "persistent",
            "app": "",
        }
        for n in range(50)
    ]
    assert all(
        rows_mod.listed(row, slot, _is_owner, shared=False) for row, slot in rows
    )


@pytest.mark.parametrize(
    "slot_fields",
    [
        {"memory_mode": "incognito"},
        {"memory_mode": "temporary"},
        {"_pending_memory_mode": "incognito"},
        {"_app": "some-app"},
        {"channel_origin": True},
        {"linked_session_key": "slack:1700000000.000100"},
        {"_dashboard_card_exempt": True},
        # A workflow result tab borrowing another chat's transcript.
        {"linked_session_key": "dashboard:chat-1"},
    ],
)
def test_a_minimal_row_refuses_what_a_sidebar_row_refuses(slot_fields: dict) -> None:
    key = "workflow-1" if "dashboard:chat-1" in slot_fields.values() else "chat-1"
    slot = _live_slot(key, **slot_fields)
    state = _live_state({key: slot})
    (row, live), = list(rows_mod.live_minimal_rows(state))
    assert live is slot
    assert not rows_mod.listed(row, slot, _is_owner, shared=False)


def test_a_slack_born_minimal_row_carries_its_origin_and_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The origin only the link projection knows still refuses the chat."""
    from kiro_crew.dashboard.state_parts import slots_frame

    monkeypatch.setattr(
        slots_frame,
        "_slot_link_projection",
        lambda _state, _slot: ([], False, "", "", ("C1", "1700000000.000100")),
    )
    slot = _live_slot(
        "slack_1700000000.000100",
        channel_origin=True,
        linked_session_key="slack:1700000000.000100",
    )
    row = rows_mod.minimal_row(_live_state({slot.key: slot}), slot)
    assert row["slack_origin_channel"] == "C1"
    assert row["slack_origin_thread_ts"] == "1700000000.000100"
    assert not rows_mod.listed(row, slot, _is_owner, shared=False)


def test_minimal_rows_leave_out_what_a_slot_list_pass_leaves_out() -> None:
    shown = _live_slot("chat-1")
    building = _live_slot("chat-2")
    ready = _live_slot("chat-3")
    state = _live_state(
        {"chat-1": shown, "chat-2": building, "chat-3": ready},
        _slots_under_construction={"chat-2"},
        _ready_workers={"conductor": SimpleNamespace(key="chat-3", before=set())},
    )
    assert [row["key"] for row, _slot in rows_mod.live_minimal_rows(state)] == ["chat-1"]


def test_a_minimal_row_judges_the_creator_like_a_sidebar_row() -> None:
    theirs = _live_slot("chat-1", _attribution=_recorded(TEAMMATE))
    mine = _live_slot("chat-2", _attribution=_recorded(OWNER))
    state = _live_state({"chat-1": theirs, "chat-2": mine})
    rows = list(rows_mod.live_minimal_rows(state))
    assert [
        rows_mod.listed(row, slot, _is_owner, shared=False) for row, slot in rows
    ] == [False, True]
    assert [
        rows_mod.listed(row, slot, _is_owner, shared=True) for row, slot in rows
    ] == [False, True]


def test_a_minimal_row_judges_a_grants_own_chat_like_a_sidebar_row() -> None:
    from kiro_crew.dashboard.crew_api_app_chats import own_chat
    from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX

    grant = "grt_" + "a" * 16
    slot = _live_slot("grant_chat_1", _app=LOCAL_GRANT_APP_PREFIX + grant)
    row = rows_mod.minimal_row(_live_state({slot.key: slot}), slot)
    assert own_chat(row, slot, grant)
    assert not own_chat(row, slot, "grt_" + "b" * 16)
    assert not own_chat(row, slot, "")

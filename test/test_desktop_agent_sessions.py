"""The desktop agent's view of the person's sessions: who may read it, what it holds.

``dashboard.desktop_agent_sessions``: the caller check, the policy give, the roster
(the sidebar's door plus the panel's own exclusions), the overview and the open target.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from chat_test_helpers import shown_session

from kiro_crew.dashboard import desktop_agent_sessions as das
from kiro_crew.dashboard import session_activity
from kiro_crew.dashboard.desktop_agent_sessions import slot_identity
from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, SAMPLE_SLACK_BOT_TOKEN
from kiro_crew.testing.wait import async_wait_until


def _slot(key: str, **attrs: Any) -> _ChatSlot:
    slot = _ChatSlot(key)
    for name, value in attrs.items():
        setattr(slot, name, value)
    return slot


def _row(key: str, **fields: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "key": key,
        "title": f"Title {key}",
        "mode": "",
        "surface": "",
        "last_turn_ts": f"2026-12-01T00:00:{len(key):02d}",
        "tags": [],
        "folder_id": None,
        "memory_mode": "persistent",
        "app": "",
        "origin": "user",
    }
    row.update(fields)
    return row


class _State:
    """The few reads the roster makes of a ``DashboardState``."""

    def __init__(self, rows: list[dict[str, Any]], slots: list[_ChatSlot]) -> None:
        self.rows = rows
        self._slots = {s.key: s for s in slots}
        self.conversation_log = None
        self.folders = {"f1": "Work / Web"}
        self._tags: list[dict[str, Any]] = [
            {"id": "3f9a1c0d7e52", "name": "web"},
            {"id": "b81d44e0a9c6", "name": "login"},
        ]

    async def serialize_slots_yielding(self, dashboard_user: bool = False) -> list[dict]:
        assert dashboard_user is True
        ids = {key: slot._dashboard_card_identity for key, slot in self._slots.items()}
        links = {key: slot.linked_session_key for key, slot in self._slots.items()}
        return [
            {"incarnation": ids.get(r["key"]), "linked_session_key": links.get(r["key"]), **r}
            for r in self.rows
        ]

    def get_slot(self, key: str) -> _ChatSlot | None:
        return self._slots.get(key)

    def folder_breadcrumb(self, folder_id: str, sep: str) -> str:
        return self.folders.get(folder_id, "")


def _config(stores: dict[str, Any] | None = None, degraded: set[str] | None = None) -> Any:
    return SimpleNamespace(
        memory_stores=stores or {},
        degraded_sections=frozenset(degraded or ()),
        session_summary=SimpleNamespace(enabled=False),
    )


@pytest.fixture
def config(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.session_control_parts import caller_access

    holder: dict[str, Any] = {"cfg": _config()}
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: holder["cfg"]))
    monkeypatch.setattr(caller_access, "_store_is_member_owned", lambda store: False)
    monkeypatch.setattr(session_activity, "session_activity", lambda state, slot, **_: ())
    return holder


def _read(state: _State) -> das.Roster:
    return asyncio.run(das.read_roster(state))  # type: ignore[arg-type]


def _roster(state: _State) -> list[das.Entry]:
    return _read(state).entries


# ── who may read ──


def test_only_a_desktop_agent_chat_is_its_own_desktop_chat() -> None:
    desk = _slot("desk", _origin="desktop_agent")
    app_desk = _slot("app-desk", _origin="desktop_agent", _app="someapp")
    plain = _slot("plain")
    state = _State([], [desk, app_desk, plain])

    assert das.desktop_chat_of(state, "dashboard:desk") is desk
    assert das.desktop_chat_of(state, "dashboard:app-desk") is None
    assert das.desktop_chat_of(state, "dashboard:plain") is None
    assert das.desktop_chat_of(state, "subagent:desk:1") is None
    assert das.desktop_chat_of(state, "desk") is None
    assert das.desktop_chat_of(state, "dashboard:missing") is None


def test_a_desktop_chat_bound_to_another_session_is_not_the_caller() -> None:
    # The key must be the slot's own session key: a channel-bound slot runs on its
    # channel session, so ``dashboard:<slot>`` names no session that slot runs.
    desk = _slot("desk", _origin="desktop_agent", linked_session_key="slack:1.2")
    assert das.desktop_chat_of(_State([], [desk]), "dashboard:desk") is None


def test_the_policy_gives_the_tools_to_a_desktop_chat_alone() -> None:
    desk = _slot("desk", _origin="desktop_agent")
    agent = {"exclude": ["shell"]}

    # Only the flag is added: the chat keeps its agent's excludes and every other tool.
    assert das.with_desktop_tools(agent, desk) == {"exclude": ["shell"], "desktop_tools": True}
    assert agent == {"exclude": ["shell"]}  # the read policy is not changed in place
    assert das.with_desktop_tools(None, desk) == {"desktop_tools": True}
    assert das.with_desktop_tools({"a": 1}, _slot("plain")) == {"a": 1}
    assert das.with_desktop_tools(None, None) is None
    # An agent's own file does not give them.
    assert das.with_desktop_tools({"a": 1, "desktop_tools": True}, _slot("plain")) == {"a": 1}


# ── what the roster holds ──


def test_the_roster_leaves_out_what_the_panel_never_reads(config) -> None:
    from kiro_crew.config.memory_sections import MemoryStoreConfig

    config["cfg"] = _config({"mate-store": MemoryStoreConfig(owner_member="Mate")})
    slots = [
        _slot("mine"),
        _slot("member-chat", memory_store="mate-store"),
        _slot("app-chat", _app="someapp"),
        _slot("incognito", memory_mode="incognito"),
        _slot("temporary", memory_mode="temporary"),
        _slot("desk", _origin="desktop_agent"),
    ]
    rows = [
        _row("mine"),
        _row("member-chat"),
        _row("app-chat", app="someapp"),
        _row("incognito", memory_mode="incognito"),
        _row("temporary", memory_mode="temporary"),
        _row("desk", origin="desktop_agent"),
    ]

    roster = _read(_State(rows, slots))

    assert [e.slot for e in roster.entries] == ["mine"]
    # Counted, not named: the member's chat and the two ephemeral ones, and the app's.
    # The desktop chat is the asker.
    assert (roster.private, roster.app) == (3, 1)
    say = das.overview(roster)["say"]
    assert say == "1 session: 1 idle. 3 private sessions were not read. 1 app session was not read."


@pytest.mark.parametrize("pending", ["incognito", "temporary", "Incognito"])
def test_a_session_whose_pending_mode_is_ephemeral_is_left_out(config, pending) -> None:
    # A save thread folded the mode stricter; the loop has not applied it to the
    # slot or the row yet.
    slots = [_slot("mine"), _slot("going", _pending_memory_mode=pending)]
    rows = [_row("mine"), _row("going")]

    assert [e.slot for e in _roster(_State(rows, slots))] == ["mine"]


def test_a_row_whose_key_another_session_took_is_left_out(config) -> None:
    # The private session closed while the rows were read, and a plain one has its key now.
    state = _State(
        [_row("a", title="Secret plan", incarnation="closed")], [_slot(k) for k in "abc"]
    )
    # A job took the tab of ``c`` meanwhile.
    state.rows += [_row("b"), _row("c", linked_session_key="cron:nightly")]
    assert [e.slot for e in _roster(state)] == ["b"]


def test_a_session_that_closed_or_became_private_meanwhile_is_dropped(config) -> None:
    state = _State([_row(k) for k in "abcdef"], [_slot(k) for k in "abcdef"])
    entries = _roster(state)
    del state._slots["a"]
    state._slots["b"] = _slot("b")
    state._slots["c"]._pending_memory_mode = "incognito"
    state._slots["e"].memory_store = "mate-store"
    state._slots["f"].linked_session_key = "cron:nightly"
    assert [e.slot for e in asyncio.run(das.still_listed(state, entries))] == ["d"]  # type: ignore[arg-type]


def test_a_summary_is_not_read_of_another_session_with_the_key(config, monkeypatch) -> None:
    from kiro_crew.dashboard import chat_summary

    async def _never(log: Any, slot: Any) -> Any:
        raise AssertionError("another session's summary was read")

    config["cfg"].session_summary.enabled = True
    monkeypatch.setattr(chat_summary, "read_intent_summary_or_busy", _never)
    state = _State([_row("a")], [_slot("a")])
    entries = _roster(state)
    state.conversation_log = object()  # type: ignore[assignment]
    state._slots["a"] = _slot("a")
    (entry,) = asyncio.run(das.with_summaries(state, entries, 60))  # type: ignore[arg-type]
    assert (entry.summary, entry.summary_unread) == ("", False)


def test_a_session_is_read_from_its_own_transcript_alone(config) -> None:
    # ``slack_1.2`` is also the file stem of a Slack chat that this one is not.
    slot = _slot("slack_1784667301.700539")
    (entry,) = _roster(_State([_row(slot.key)], [slot]))
    assert entry.file == f"dashboard_{slot.key}"


@pytest.mark.parametrize("private", ["slack_1784667301.700539", "1784667301.700539", ""])
def test_a_slack_thread_is_read_from_the_one_file_it_has_now(config, tmp_path, private) -> None:
    from kiro_crew.dashboard import desktop_agent_sessions_find as daf
    from kiro_crew.history import ConversationLog

    log = ConversationLog(base_dir=tmp_path)
    old, new = "1784667301.700539", "slack_1784667301.700539"
    slot = _slot("thread", linked_session_key="slack:1784667301.700539")
    state = _State([_row("thread", linked_session_key=slot.linked_session_key)], [slot])
    state.conversation_log = log  # type: ignore[assignment]
    log.append(old, "user", "the login page plan")
    (entry,) = _roster(state)
    assert entry.file == old, "a thread from before the longer names keeps its file"

    log.append(new, "user", "the invoices")
    if private:
        log.update_metadata(private, {"memory_store": "mate-store"})
    entries = _roster(state)
    assert [e.file for e in entries] == ([] if private == new else [new])
    found = {q: asyncio.run(daf.find(log, entries, q))["matches"] for q in ("login", "invoices")}
    assert found["login"] == [], "the older file is not what the tab shows"
    assert bool(found["invoices"]) is (private != new)


def _edition(monkeypatch: pytest.MonkeyPatch, rule: Any) -> None:
    from kiro_crew import search_shown_text

    monkeypatch.setattr(search_shown_text, "rules_added", lambda: True)
    monkeypatch.setattr(search_shown_text, "redact_via_context", rule)


def test_a_title_is_redacted_by_the_core_and_the_editions_rules(config, monkeypatch) -> None:
    # The edition's policy applies its own rules alone.
    _edition(monkeypatch, lambda text: text.replace("s3cret", "[x]"))
    title = f"key s3cret {SAMPLE_SLACK_BOT_TOKEN}"
    (entry,) = _roster(_State([_row("a", title=title)], [_slot("a")]))
    assert entry.title.startswith("key [x] ") and SAMPLE_SLACK_BOT_TOKEN not in entry.title


def test_a_text_the_editions_rules_fail_on_is_withheld(config, monkeypatch) -> None:
    def _fails(_text: str) -> str:
        raise RuntimeError("rule")

    _edition(monkeypatch, _fails)
    (entry,) = _roster(_State([_row("a", title="key s3cret")], [_slot("a")]))
    assert entry.title == "[REDACTED]"


def test_a_kept_store_of_a_deleted_member_stays_private(config) -> None:
    from kiro_crew.config.memory_sections import MemoryStoreConfig

    config["cfg"] = _config(
        {
            "by-id": MemoryStoreConfig(owner_member_id="m-1"),
            "kept": MemoryStoreConfig(former_owner="Old mate"),
            "owners": MemoryStoreConfig(),
        }
    )
    slots = [_slot(k, memory_store=k) for k in ("by-id", "kept", "owners")]
    rows = [_row(k) for k in ("by-id", "kept", "owners")]

    assert [e.slot for e in _roster(_State(rows, slots))] == ["owners"]


def test_a_store_with_no_readable_record_is_private(config) -> None:
    # A record that is no object is skipped by the config loader, which marks nothing degraded.
    slots = [_slot("a", memory_store="mate-store"), _slot("b", memory_store="default"), _slot("c")]
    roster = _read(_State([_row(k) for k in "abc"], slots))
    assert (sorted(e.slot for e in roster.entries), roster.private) == (["b", "c"], 1)


def test_a_session_bound_elsewhere_while_the_rows_are_read_is_dropped(config, monkeypatch) -> None:
    state = _State([_row(k) for k in "ab"], [_slot(k) for k in "ab"])

    def _states(_state: Any, _rows: Any) -> Any:
        # A job takes the tab of ``b`` after its row was checked.
        state._slots["b"].linked_session_key = "cron:nightly"
        return lambda _slot, _row: "idle"

    monkeypatch.setattr(das, "session_states", _states)
    entries = _roster(state)
    assert [e.slot for e in asyncio.run(das.still_listed(state, entries))] == ["a"]  # type: ignore[arg-type]


def test_the_session_control_member_check_is_honoured(config, monkeypatch) -> None:
    from kiro_crew.config.memory_sections import MemoryStoreConfig
    from kiro_crew.dashboard.session_control_parts import caller_access

    config["cfg"] = _config({"live": MemoryStoreConfig(), "plain": MemoryStoreConfig()})
    monkeypatch.setattr(caller_access, "_store_is_member_owned", lambda store: store == "live")
    slots = [_slot("a", memory_store="live"), _slot("b", memory_store="plain")]

    assert [e.slot for e in _roster(_State([_row("a"), _row("b")], slots))] == ["b"]


def test_the_roster_goes_through_the_sidebar_door(config) -> None:
    names = ("chat", "auto", "worker", "cron", "slack-hidden", "slack-asks", "mate", "thread")
    names += ("crew", "crew-child")
    slots = [_slot(k) for k in names]
    rows = [
        _row("chat"),
        _row("auto", surface="orchestrator"),
        _row("worker", surface="worker"),
        _row("cron", surface="cron"),
        _row("slack-hidden", slack_list_hidden=True),
        _row("slack-asks", slack_list_hidden=True, needs_input=True),
        _row("mate", mode="member", surface="member", bot_sessions_listed=False),
        _row("thread", mate_root="mate"),
        _row("crew"),
        _row("crew-child", crew_root="crew"),
    ]

    listed = {e.slot for e in _roster(_State(rows, slots))}

    assert listed == {"chat", "auto", "slack-asks", "crew"}


def test_a_mate_thread_shows_its_sessions_when_it_lists_them(config) -> None:
    slots = [_slot("mate"), _slot("thread")]
    rows = [
        _row("mate", mode="member", surface="member", bot_sessions_listed=True),
        _row("thread", mate_root="mate"),
    ]

    assert [e.slot for e in _roster(_State(rows, slots))] == ["thread"]


@pytest.mark.parametrize("degraded", [{"*"}, {"memory_stores"}])
def test_an_unreadable_store_config_refuses_the_whole_roster(config, degraded) -> None:
    config["cfg"] = _config(degraded=degraded)
    with pytest.raises(das.RosterUnavailable):
        _roster(_State([_row("mine")], [_slot("mine")]))


def test_a_config_that_cannot_load_refuses_the_whole_roster(config, monkeypatch) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    def _broken(cls: Any, *a: Any, **k: Any) -> Any:
        raise OSError("disk")

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_broken))
    with pytest.raises(das.RosterUnavailable):
        _roster(_State([_row("mine")], [_slot("mine")]))


def test_a_slot_list_that_cannot_be_read_refuses_the_roster(config) -> None:
    state = _State([], [])

    async def _broken(dashboard_user: bool = False) -> list[dict]:
        raise RuntimeError("frame")

    state.serialize_slots_yielding = _broken  # type: ignore[method-assign]
    with pytest.raises(das.RosterUnavailable):
        _roster(state)


def test_each_row_carries_its_state_folder_and_tags(config) -> None:
    slots = [
        _slot("run"),
        _slot("ask"),
        _slot("full"),
        _slot("broke"),
        _slot("calm"),
    ]
    rows = [
        _row(
            "run",
            running=True,
            folder_id="f1",
            tags=["3f9a1c0d7e52", "", 3, "gone00000000", "b81d44e0a9c6"],
        ),
        _row("ask", pending_approval=True),
        _row("full", needs_full_chat=True),
        _row("broke", interrupted=True),
        _row("calm"),
    ]

    by_slot = {e.slot: e for e in _roster(_State(rows, slots))}

    assert {k: e.state for k, e in by_slot.items()} == {
        "run": "running",
        "ask": "waiting",
        "full": "waiting",
        "broke": "interrupted",
        "calm": "idle",
    }
    assert by_slot["run"].folder == "Work / Web"
    # The row carries ids; the person sees names, and no chip for an id with no entry.
    assert by_slot["run"].tags == ("web", "login")
    assert by_slot["run"].file == "dashboard_run"


def test_a_worker_the_list_leaves_out_still_counts_for_its_conductor(config, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.edition.EDITION", "oss")
    rows = [
        _row("owed", crew_mode_root=True),
        _row("owed-worker", crew_root="owed", pending_approval=True),
        _row("moving", crew_mode_root=True, has_options=True),
        _row("moving-worker", crew_root="moving", running=True),
    ]
    entries = _roster(_State(rows, [_slot(r["key"]) for r in rows]))
    assert {e.slot: e.state for e in entries} == {"owed": "waiting", "moving": "running"}


def test_a_value_that_one_line_joins_to_its_label_is_redacted() -> None:
    shown = das.clean_text(f"password =\n  {SAMPLE_AWS_SECRET}")
    assert shown.startswith("password = [REDACTED") and SAMPLE_AWS_SECRET not in shown


def test_texts_are_one_line_redacted_and_bounded(config) -> None:
    long_title = "fix\nthe   login " + "x" * 300 + " payroll"
    tags = [f"t{i}" for i in range(20)]
    slots = [_slot("a"), _slot("b")]
    rows = [
        _row("a", title=long_title, tags=tags),
        _row("b", title=f"token {SAMPLE_SLACK_BOT_TOKEN}"),
    ]

    state = _State(rows, slots)
    state._tags = [{"id": t, "name": f"tag {t}"} for t in tags]
    by_slot = {e.slot: e for e in _roster(state)}

    row = by_slot["a"].as_row()
    assert row["title"].startswith("fix the login x") and len(row["title"]) == das.TITLE_MAX_CHARS
    assert row["title"].endswith("…")
    assert len(row["tags"]) == das.TAGS_MAX and row["more_tags"] == 20 - das.TAGS_MAX
    # The cut is the answer's: the find still has the whole text.
    assert by_slot["a"].title.endswith("payroll") and len(by_slot["a"].tags) == 20
    assert SAMPLE_SLACK_BOT_TOKEN not in by_slot["b"].title
    assert "[REDACTED" in by_slot["b"].title


def test_a_title_reads_as_the_sidebar_shows_it(config) -> None:
    # The sidebar shows its untitled label (``sessionDisplayTitle``) for no title, the
    # slot key as the title, and the gateway's placeholder; neither the placeholder nor
    # the key is a title the person ever sees, so neither is one here.
    from kiro_crew.dashboard.state import NEW_SESSION_TITLE

    keys = ("placeholder", "dotted", "blank", "keyed", "named")
    rows = [
        _row("placeholder", title=NEW_SESSION_TITLE),
        _row("dotted", title="New Session..."),
        _row("blank", title="  "),
        _row("keyed", title="keyed"),
        _row("named", title="Fix the login page"),
    ]

    by_slot = {e.slot: e for e in _roster(_State(rows, [_slot(k) for k in keys]))}

    for key in ("placeholder", "dotted", "blank", "keyed"):
        assert by_slot[key].title == "" and by_slot[key].untitled is True
        assert by_slot[key].as_row()["title"] == "" and by_slot[key].as_row()["untitled"] is True
    assert by_slot["named"].title == "Fix the login page"
    assert by_slot["named"].untitled is False
    assert das.sidebar_title({"title": NEW_SESSION_TITLE}, "k") == ""
    assert das.sidebar_title({"title": "New Session Planning"}, "k") == "New Session Planning"


def test_the_roster_is_newest_activity_first(config) -> None:
    slots = [_slot(k) for k in ("old", "new", "mid")]
    rows = [
        _row("old", last_turn_ts="2026-01-01T00:00:00"),
        _row("new", last_turn_ts="2026-12-01T00:00:00"),
        _row("mid", last_turn_ts="2026-06-01T00:00:00"),
    ]
    assert [e.slot for e in _roster(_State(rows, slots))] == ["new", "mid", "old"]


def test_the_roster_orders_instants_whatever_offset_they_are_written_in(config) -> None:
    # A dashboard row is stamped in UTC, a channel row in the host's offset, an old row
    # with none (local time). As text the order would be another one.
    from datetime import UTC, datetime, timedelta, timezone

    base = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    stamps = {
        "utc-3": (base + timedelta(hours=3)).isoformat(),
        "east-2": (base + timedelta(hours=2)).astimezone(timezone(timedelta(hours=9))).isoformat(),
        "naive-1": (base + timedelta(hours=1)).astimezone().replace(tzinfo=None).isoformat(),
        "west-0": base.astimezone(timezone(timedelta(hours=-8))).isoformat(),
        "none": "",
        "odd": "yesterday",
    }
    rows = [_row(k, last_turn_ts=v) for k, v in sorted(stamps.items())]
    listed = [e.slot for e in _roster(_State(rows, [_slot(k) for k in stamps]))]
    assert listed == ["utc-3", "east-2", "naive-1", "west-0", "none", "odd"]


# ── the overview ──


def _entry(slot: str, state: str = "idle", **kw: Any) -> das.Entry:
    kw.setdefault("identity", slot)
    return das.Entry(slot, kw.pop("title", slot), state, kw.pop("last", ""), "", (), **kw)


def test_the_overview_counts_all_and_names_fifty_the_waiting_ones_first() -> None:
    entries = [_entry(f"s{i}", ("running", "waiting", "idle")[i % 3]) for i in range(57)]
    entries.append(_entry("last", "waiting"))

    out = das.overview(das.Roster(entries))

    assert len(out["sessions"]) == das.OVERVIEW_MAX_ROWS == 50
    assert out["more"] == 8
    assert out["counts"] == {"running": 19, "waiting": 20, "interrupted": 0, "idle": 19}
    assert out["say"] == (
        "58 sessions: 19 running, 20 waiting for you, 19 idle. "
        'Waiting for you: "s1", "s4", "s7" and 17 more. '
        "This report names 50 of them, the ones waiting for you first."
    )
    said = [s["state"] for s in out["sessions"]]
    assert said[:20] == ["waiting for you"] * 20 and "waiting for you" not in said[20:]
    assert [shown_session(s) for s in out["sessions"][19:22]] == ["last", "s0", "s2"]
    assert set(out["sessions"][0]) == {
        "target", "title", "untitled", "state", "last_activity", "summary", "folder", "tags",
    }  # fmt: skip


def test_the_overview_fits_a_limit_in_whole_rows_the_waiting_ones_first() -> None:
    entries = [_entry(f"s{i}", title=f"会议 {i} " + "x" * 80) for i in range(30)]
    entries[29] = replace(entries[29], state="waiting")
    entries[20] = replace(entries[20], summary_unread=True)
    whole = das.overview(das.Roster(entries))
    size = len(json.dumps(whole, ensure_ascii=False))
    assert das.overview(das.Roster(entries), size) == whole, "one that fits is not cut"

    out = das.overview(das.Roster(entries), size // 2)

    held = len(out["sessions"])
    assert 0 < held < 30 and len(json.dumps(out, ensure_ascii=False)) <= size // 2
    assert [shown_session(r) for r in out["sessions"]] == [
        "s29",
        *(f"s{i}" for i in range(held - 1)),
    ]
    assert all(row in whole["sessions"] for row in out["sessions"])
    assert out["more"] == 30 - held and out["counts"] == whole["counts"]
    assert f"This report names {held} of them, the ones waiting for you first." in out["say"]
    # The unread summary is of a row it leaves out.
    assert "summary" in whole["say"] and "summary" not in out["say"]


def test_the_spoken_line_names_only_the_states_present() -> None:
    assert das.say_overview({"running": 1, "waiting": 0, "interrupted": 0, "idle": 0}, 1) == (
        "1 session: 1 running."
    )
    assert das.say_overview({"interrupted": 2}, 2) == "2 sessions: 2 interrupted."
    assert das.say_overview({}, 0) == "No open sessions."


def test_the_sessions_that_wait_are_named_right_after_the_counts() -> None:
    long = "Plan the move " * 9
    said = das.say_overview(
        {"waiting": 2, "idle": 1}, 3, waiting=["Fix login page", ""], private=1, app=1
    )
    assert said == (
        "3 sessions, 1 idle. "
        'Waiting for you: "Fix login page", an untitled session. '
        "1 private session was not read. 1 app session was not read."
    )
    assert das.say_overview({"waiting": 1}, 1, waiting=["A"]) == (
        '1 session. Waiting for you: "A".'
    )
    (name,) = das.say_overview({"waiting": 1}, 1, waiting=[long]).split('"')[1:2]
    assert len(name) == 60 and name.endswith("…")


def test_the_spoken_line_counts_the_sessions_left_out() -> None:
    one = "1 private session was not read."
    assert das.say_overview({"idle": 8}, 8, private=1) == f"8 sessions: 8 idle. {one}"
    two = "2 app sessions were not read."
    assert das.say_overview({"idle": 1}, 1, app=2) == f"1 session: 1 idle. {two}"
    assert das.say_overview({}, 0, private=1) == f"No open sessions. {one}"
    unread = "1 session could not be read."
    assert das.say_overview({}, 0, unreadable=1) == unread
    assert das.say_overview({}, 0, unreadable=1, private=1) == f"{unread} {one}"
    assert das.say_overview({}, 0, unreadable=1, opening=True) == f"{unread} {das.STILL_OPENING}"
    assert das.say_overview({"idle": 1}, 1, unreadable=1) == f"1 session: 1 idle. {unread}"


def test_the_summary_is_the_first_open_intent_from_the_cache(monkeypatch) -> None:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import chat_summary

    cfg = SimpleNamespace(session_summary=SimpleNamespace(enabled=True))
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: cfg))
    payloads = {
        "a": {"intents": [{"title": "Ship it", "state": "done"}, {"title": "Fix login page"}]},
        "b": {"intents": [{"title": "All done", "state": "done"}]},
        "c": None,
    }
    calls: list[str] = []

    async def _cached(log: Any, slot: Any) -> tuple[Any, bool]:
        calls.append(slot.key)
        if slot.key == "d":
            raise OSError("sidecar")
        return payloads.get(slot.key), slot.key in "bc"

    monkeypatch.setattr(chat_summary, "read_intent_summary_or_busy", _cached)
    state = _State([], [_slot(k, _dashboard_card_identity="") for k in "abcd"])
    state.conversation_log = object()  # type: ignore[assignment]

    out = asyncio.run(das.with_summaries(state, [_entry(k, identity=slot_identity(_slot(k, _dashboard_card_identity=""))) for k in "abcd"], 60))  # type: ignore[arg-type]

    assert [e.summary for e in out] == ["Fix login page", "All done", "", ""]
    assert out[0].goals == "Ship it / Fix login page"
    assert [e.summary_unread for e in out] == [False, False, False, True]
    # Only a summary that is shown can be out of date.
    assert [e.as_row().get("summary_stale") for e in out] == [None, True, None, None]
    assert sorted(calls) == ["a", "b", "c", "d"]


@pytest.mark.parametrize(
    "damage, unread",
    [("absent", False), ("no json", True), ("a folder", True), ("another shape", True)],
)
def test_a_saved_summary_that_cannot_be_read_is_unread_and_an_absent_one_is_not(
    config, tmp_path, damage, unread
) -> None:
    from kiro_crew.history import ConversationLog

    config["cfg"].session_summary.enabled = True
    log = ConversationLog(base_dir=tmp_path)
    log.append("dashboard:a", "user", "hello")
    path = log._intent_summary_cache_path("dashboard:a")
    if damage != "absent":
        path.parent.mkdir(parents=True, exist_ok=True)
        text = {"no json": "{", "another shape": '{"intents": null}'}.get(damage)
        path.mkdir() if text is None else path.write_text(text, encoding="utf-8")
    state = _State([_row("a")], [_slot("a")])
    state.conversation_log = log  # type: ignore[assignment]
    (entry,) = asyncio.run(das.with_summaries(state, _roster(state), 60))  # type: ignore[arg-type]
    assert entry.summary_unread is unread


def test_summaries_past_the_limit_are_not_read_and_are_marked(monkeypatch) -> None:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import chat_summary

    cfg = SimpleNamespace(session_summary=SimpleNamespace(enabled=True))
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: cfg))
    monkeypatch.setattr(das, "SUMMARY_READS", 2)
    calls: list[str] = []

    async def _cached(log: Any, slot: Any) -> tuple[Any, bool]:
        calls.append(slot.key)
        return None, False

    monkeypatch.setattr(chat_summary, "read_intent_summary_or_busy", _cached)
    state = _State([], [_slot(k, _dashboard_card_identity="") for k in "abc"])
    state.conversation_log = object()  # type: ignore[assignment]

    out = asyncio.run(das.with_summaries(state, [_entry(k, identity=slot_identity(_slot(k, _dashboard_card_identity=""))) for k in "abc"], 60))  # type: ignore[arg-type]

    assert [e.summary_unread for e in out] == [False, False, True]
    assert sorted(calls) == ["a", "b"]


def test_a_report_counts_the_summaries_it_could_not_read() -> None:
    entries = [replace(_entry("a"), summary_unread=True), _entry("b")]
    out = das.overview(das.Roster(entries))
    assert out["say"] == "2 sessions: 2 idle. 1 summary was not read."
    assert [row.get("summary_unread") for row in out["sessions"]] == [True, None]
    two = das.say_overview({"idle": 2}, 2, private=1, unread=2)
    assert two == "2 sessions: 2 idle. 1 private session was not read. 2 summaries were not read."


def test_a_summary_that_is_not_read_in_time_is_said_and_the_others_stay(monkeypatch) -> None:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import chat_summary

    cfg = SimpleNamespace(session_summary=SimpleNamespace(enabled=True))
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: cfg))

    async def _cached(log: Any, slot: Any) -> tuple[Any, bool]:
        if slot.key == "b":
            await asyncio.Event().wait()
        return "Fix login page", False

    monkeypatch.setattr(chat_summary, "read_intent_summary_or_busy", _cached)
    monkeypatch.setattr(das, "_summary_of", lambda payload: (payload, payload))
    state = _State([], [_slot(k, _dashboard_card_identity="") for k in "abc"])
    state.conversation_log = object()  # type: ignore[assignment]

    async def _wait_for_the_rest(reads: Any, timeout: float) -> Any:
        assert timeout == 7
        await async_wait_until(
            lambda: sum(read.done() for read in reads) == 2,
            describe=lambda: f"{sum(read.done() for read in reads)} of 2 summaries were read",
        )

    monkeypatch.setattr(das.asyncio, "wait", _wait_for_the_rest)
    entries = [
        _entry(k, identity=slot_identity(_slot(k, _dashboard_card_identity=""))) for k in "abc"
    ]
    out = asyncio.run(das.with_summaries(state, entries, 7))  # type: ignore[arg-type]

    assert [e.slot for e in out] == ["a", "b", "c"]
    assert [e.summary for e in out] == ["Fix login page", "", "Fix login page"]
    assert [e.summary_unread for e in out] == [False, True, False]


def test_no_summary_is_read_while_summaries_are_off(monkeypatch) -> None:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import chat_summary

    cfg = SimpleNamespace(session_summary=SimpleNamespace(enabled=False))
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: cfg))

    async def _never(log: Any, slot: Any) -> Any:
        raise AssertionError("read while off")

    monkeypatch.setattr(chat_summary, "read_intent_summary_or_busy", _never)
    state = _State([], [_slot("a")])
    state.conversation_log = object()  # type: ignore[assignment]

    out = asyncio.run(das.with_summaries(state, [_entry("a")], 60))  # type: ignore[arg-type]
    assert out[0].summary == ""


# ── the open target ──


def test_a_session_target_must_be_in_the_roster() -> None:
    entries = [_entry("mine", title="Login fix", identity="9f")]

    target = asyncio.run(das.open_target(entries[0].as_row()["target"], entries))
    assert target == das.OpenTarget("/chat?sid=mine&live=9f", "Login fix", entries[0])
    # A key alone does not say which session of that key is meant.
    assert "the target of its row" in str(asyncio.run(das.open_target("session:mine", entries)))
    for gone in ("session:", "session:other", "session:mine@9f"):
        assert asyncio.run(das.open_target(gone, entries)) == das.SESSION_CLOSED, gone
    assert isinstance(asyncio.run(das.open_target("mine", entries)), str)


def test_a_credential_in_a_sessions_key_is_not_answered(config) -> None:
    slot = _slot(f"deploy {SAMPLE_SLACK_BOT_TOKEN}")
    (entry,) = _roster(_State([_row(slot.key, title="Deploy")], [slot]))
    # The stored key has its label folded, so no rule for a text is sure to know it.
    assert "deploy" not in json.dumps(entry.as_row()) and "slot" not in entry.as_row()
    target = asyncio.run(das.open_target(entry.as_row()["target"], [entry]))
    assert isinstance(target, das.OpenTarget) and target.entry is entry


def test_a_location_target_opens_its_dashboard_route(monkeypatch) -> None:
    import kiro_crew.ui_index as ui_index

    idx = SimpleNamespace(
        by_id={
            "settings.row": {"placements": [{"route": "/settings/agent?highlight=key%3Ax"}]},
            "two": {"placements": [{"route": ""}, {"route": "/capabilities?tab=crews"}]},
            "bare": {"placements": [{"route": "chat"}]},
            "none": {"placements": []},
        }
    )
    monkeypatch.setattr(ui_index, "load_index", lambda *a, **k: idx)
    monkeypatch.setattr(ui_index, "_loc_label", lambda i, loc, lang: f"{{{{productName}}}} {loc}")

    row = asyncio.run(das.open_target("location:settings.row", []))
    assert row == das.OpenTarget("/settings/agent?highlight=key%3Ax", "Kiro Crew settings.row")
    two = asyncio.run(das.open_target("location:two", []))
    assert isinstance(two, das.OpenTarget) and two.route == "/capabilities?tab=crews"
    for refused in ("location:bare", "location:none", "location:nope", "location:"):
        assert isinstance(asyncio.run(das.open_target(refused, [])), str), refused

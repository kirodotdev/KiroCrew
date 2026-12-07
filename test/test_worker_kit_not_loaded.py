# SPDX-License-Identifier: Apache-2.0
"""What a bot is told its worker can use follows what the worker's session loaded.

The worker's spec can list a server its running session never loaded (dropped
before ``session/new``, so it is not even reported as failed). Once that
session's MCP report has settled, such a server is named as not loaded on the
hand-off line (``dispatch_summary``), in ``find_capabilities`` and by
``request_capabilities``, which answers ``not_loaded`` for it. While a report
is missing or a server is still starting, nothing is called missing.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from guide_route_helpers import FakeState
from test_mate_capability_catalog import (  # noqa: F401 - fixtures
    FIND,
    MEMBER,
    SLOT,
    WORKER,
    _ask,
    _post,
    _quiet_sel,
    _thread,
    crewmate,
    proposed,
)

from kiro_crew import mate_capability_catalog as cat
from kiro_crew import members as members_mod
from kiro_crew.dashboard import crewmate_dispatch_capabilities as dispatch
from kiro_crew.mate_worker import MATE_WORKER_AGENT

SPEC = {
    "tools": ["@kirocrew-core", "@jira", "@outlook"],
    "mcpServers": {
        "kirocrew-core": {"command": "kirocrew"},
        "jira": {"command": "jira-mcp"},
        "outlook": {"command": "outlook-mcp"},
    },
}


def _report(**over: Any) -> dict[str, Any]:
    """A settled payload: Crew's server and jira ready, outlook named nowhere."""
    base: dict[str, Any] = {
        "configured": ["kirocrew-core"],
        "ready": ["kirocrew-core", "jira"],
        "failed": [],
        "awaiting_auth": [],
        "no_tools": [],
        "sign_in_suspected": [],
        "states": {},
        "states_omitted": 0,
        "failures": {},
    }
    base.update(over)
    return base


# ── the rule: settled, and named nowhere ──


def test_a_server_a_settled_report_names_nowhere_is_not_loaded():
    assert cat.not_loaded(SPEC, _report()) == ["outlook"]


def test_a_server_still_starting_is_never_called_missing():
    starting = _report(states={"connecting": ["jira"]})
    assert cat.not_loaded(SPEC, starting) == []


@pytest.mark.parametrize(
    "report",
    [
        None,
        {},
        # A session began and the host has reported nothing yet.
        _report(configured=[], ready=[]),
        # A list was cut at its bound: an unnamed server may be the one cut.
        _report(states_omitted=1),
    ],
)
def test_no_report_or_an_unsettled_one_claims_nothing(report):
    assert cat.not_loaded(SPEC, report) == []


@pytest.mark.parametrize(
    "over",
    [
        {"failed": ["outlook"]},
        {"awaiting_auth": ["outlook"]},
        {"no_tools": ["outlook"]},
        {"states": {"registry_dropped": ["outlook"]}},
        {"states": {"disabled": ["outlook"]}},
        {"configured": ["kirocrew-core", "outlook"], "ready": ["kirocrew-core", "jira", "outlook"]},
    ],
)
def test_a_server_the_report_names_anywhere_is_not_called_not_loaded(over):
    assert cat.not_loaded(SPEC, _report(**over)) == []


def test_a_name_longer_than_the_report_keeps_is_never_called_not_loaded():
    from kiro_crew.acp.mcp_session_report import NAME_CAP

    longest, too_long = "a" * NAME_CAP, "b" * (NAME_CAP + 1)
    spec = {
        "tools": [f"@{longest}", f"@{too_long}"],
        "mcpServers": {longest: {"command": "x"}, too_long: {"command": "x"}},
    }
    assert cat.not_loaded(spec, _report()) == [longest]


def test_a_server_the_spec_switched_off_is_not_called_not_loaded():
    spec = json.loads(json.dumps(SPEC))
    spec["mcpServers"]["outlook"]["disabled"] = True
    assert cat.not_loaded(spec, _report()) == []


# ── surface 1: the hand-off line ──


def test_the_hand_off_line_moves_a_not_loaded_server_off_the_has_line():
    text = cat.dispatch_summary(SPEC, {}, _report())
    assert "Worker MCP servers: jira, kirocrew-core." in text
    assert "outlook (not loaded in its session)" in text


def test_the_hand_off_line_keeps_a_starting_server_on_the_has_line():
    text = cat.dispatch_summary(SPEC, {}, _report(states={"connecting": ["outlook"]}))
    assert "Worker MCP servers: jira, kirocrew-core, outlook." in text
    assert "not loaded" not in text


# ── which sessions are this bot's live workers ──


def _worker(state: FakeState, key: str, payload: dict[str, Any] | None):
    slot = state.open_slot(key)
    slot.agent = MATE_WORKER_AGENT
    slot._created_by = SLOT
    slot._reports_to_creator = True
    slot._mcp_report = payload
    return slot


def test_only_this_bots_own_workers_with_a_report_are_read():
    state = FakeState()
    _thread(state)
    _worker(state, "chat-w1", _report())
    _worker(state, "chat-w2", None)
    another_bot = state.open_slot("member-someone-else")
    another_bot.mode = members_mod.DM_SLOT_MODE
    another_bot.agent = "someone-else"
    other = _worker(state, "chat-other", _report())
    other._created_by = another_bot.key
    plain = state.open_slot("chat-plain")
    plain._created_by = SLOT
    assert set(dispatch.live_worker_reports(state, MEMBER)) == {"chat-w1"}


# ── surface 2: find_capabilities ──


def _with_outlook(monkeypatch):
    spec = json.loads(json.dumps(WORKER))
    spec["tools"].append("@outlook")
    spec["mcpServers"]["outlook"] = {"command": "outlook-mcp"}
    monkeypatch.setattr(cat, "worker_spec", lambda _m: json.loads(json.dumps(spec)))


def test_find_capabilities_names_a_server_a_live_worker_did_not_load(
    crewmate, monkeypatch  # noqa: F811
):
    _with_outlook(monkeypatch)
    state = FakeState()
    _thread(state)
    _worker(state, "chat-w1", _report())
    status, body = _post(state, FIND, "/api/member/self/capabilities", {})
    assert status == 200, body
    rows = {s["name"]: s for s in body["worker"]["servers"]}
    assert rows["outlook"]["not_loaded_in"] == ["chat-w1"]
    assert "not_loaded_in" not in rows["jira"]
    assert "did not load in its session: outlook." in body["not_loaded"]


def test_find_capabilities_says_nothing_while_the_worker_is_starting(
    crewmate, monkeypatch  # noqa: F811
):
    _with_outlook(monkeypatch)
    state = FakeState()
    _thread(state)
    _worker(state, "chat-w1", _report(states={"connecting": ["outlook"]}))
    status, body = _post(state, FIND, "/api/member/self/capabilities", {})
    assert status == 200, body
    assert "not_loaded" not in body
    assert all("not_loaded_in" not in s for s in body["worker"]["servers"])


def test_the_preview_off_lookup_names_it_too(crewmate, monkeypatch):  # noqa: F811
    _with_outlook(monkeypatch)
    monkeypatch.setattr(
        "kiro_crew.crewmate_dynamic_capabilities.enabled_for", lambda *_a, **_k: False
    )
    state = FakeState()
    _thread(state)
    _worker(state, "chat-w1", _report())
    status, body = _post(state, FIND, "/api/member/self/capabilities", {})
    assert status == 200, body
    assert "outlook" in body["servers"]
    assert "did not load in its session: outlook." in body["not_loaded"]


# ── surface 3: request_capabilities answers not_loaded, not already_has ──


@pytest.mark.parametrize(
    "addition",
    [
        {"server": "outlook", "source": "gateway"},
        {"server": "outlook", "source": "registry", "registry_id": "io.github/outlook"},
    ],
)
def test_asking_for_a_server_the_worker_did_not_load_says_so(
    crewmate, proposed, monkeypatch, addition  # noqa: F811
):
    _with_outlook(monkeypatch)

    async def resolve(name, source, registry_id, *, settings_hint):
        return "outlook", {"command": "outlook-mcp"}, {"source": source}

    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.member_capability_catalog.resolve_server", resolve
    )
    state = FakeState()
    _thread(state)
    _worker(state, "chat-w1", _report())
    status, body = _ask(state, {"additions": [addition]})
    assert (status, body["code"]) == (400, "not_loaded"), body
    assert "outlook is already set up for your worker, but it did not load" in body["error"]
    assert proposed == []


def test_asking_again_while_the_worker_is_starting_still_answers_already_has(
    crewmate, proposed, monkeypatch  # noqa: F811
):
    _with_outlook(monkeypatch)
    state = FakeState()
    _thread(state)
    _worker(state, "chat-w1", _report(states={"connecting": ["outlook"]}))
    status, body = _ask(state, {"additions": [{"server": "outlook", "source": "gateway"}]})
    assert (status, body["code"]) == (400, "already_has"), body


# ── a cached report counts only for the session the worker's next turn runs in ──


class _Sessions:
    def __init__(self, ids: dict[str, str]) -> None:
        self._ids = ids

    def get_provider(self, key: str):
        sid = self._ids.get(key)
        return None if sid is None else type("P", (), {"session_id": sid})()


def _with_identity_check(state: FakeState, live: dict[str, str]) -> FakeState:
    """*state* with the real identity check and these live session ids."""
    import types

    from kiro_crew.dashboard.state_parts import slots_frame

    state.sessions = _Sessions(live)
    state._drop_orphaned_mcp_report = types.MethodType(slots_frame._drop_orphaned_mcp_report, state)
    return state


def _cached(state: FakeState, key: str, session_id: str):
    slot = _worker(state, key, None)
    slot.set_mcp_report(_report(), session_id)
    return slot


def test_a_report_of_a_session_that_has_gone_is_not_read():
    """Row 2: the session ended or was reset while the slot stayed open."""
    state = _with_identity_check(FakeState(), {"dashboard:chat-live": "s1"})
    _thread(state)
    _cached(state, "chat-live", "s1")
    _cached(state, "chat-ended", "s0")  # no live session under this key
    reset = _cached(state, "chat-reset", "s-old")
    state.sessions._ids["dashboard:chat-reset"] = "s-new"  # same key, new session
    assert set(dispatch.live_worker_reports(state, MEMBER)) == {"chat-live"}
    assert dispatch.current_report(state, reset) is None


def test_a_worker_that_owes_a_reload_is_not_read():
    """Row 1: a capability change while the worker had a turn in flight."""
    from kiro_crew.dashboard import crewmate_worker_reload as reload_mod

    state = _with_identity_check(
        FakeState(), {"dashboard:chat-owed": "s1", "dashboard:chat-fresh": "s2"}
    )
    _thread(state)
    owed = _cached(state, "chat-owed", "s1")
    _cached(state, "chat-fresh", "s2")
    reload_mod._mark(state, owed, True)
    assert set(dispatch.live_worker_reports(state, MEMBER)) == {"chat-fresh"}
    assert dispatch.current_report(state, owed) is None


@pytest.mark.parametrize("owed", [True, False])
def test_the_hand_off_line_reads_only_a_current_report(monkeypatch, owed):
    """Rows 1 and 2 on the hand-off path: ``own_worker_note`` hands ``_note`` the report."""
    import asyncio

    from kiro_crew.dashboard import crewmate_worker_reload as reload_mod
    from kiro_crew.dashboard.chat_utils import slot_history_key

    state = _with_identity_check(FakeState(), {"dashboard:chat-w1": "s1"})
    caller = _thread(state)
    target = _cached(state, "chat-w1", "s1")
    if owed:
        reload_mod._mark(state, target, True)
    seen: list[Any] = []
    monkeypatch.setattr(dispatch, "_note", lambda _a, _c, _t, report: seen.append(report) or "")
    asyncio.run(dispatch.own_worker_note(None, state, slot_history_key(caller), target.key))
    assert seen == [None if owed else _report()]


def test_a_server_waiting_for_a_new_session_is_not_called_not_loaded():
    """Row 4: a config write this host does not apply live lists it in ``reload_pending``."""
    assert cat.not_loaded(SPEC, _report(reload_pending=["outlook"])) == []


# ── names: a server is compared only under a spelling every harness keeps ──


def _named_spec(*names: str) -> dict[str, Any]:
    return {"tools": [f"@{n}" for n in names], "mcpServers": {n: {"command": "x"} for n in names}}


def test_a_name_the_report_cleans_differently_is_not_called_not_loaded():
    """N1: the report collapses a doubled space, so the spec key never matches."""
    report = _report(ready=["kirocrew-core", "enterprise search"])
    assert cat.not_loaded(_named_spec("enterprise  search"), report) == []


@pytest.mark.parametrize(
    "spec_name, reported",
    [
        ("npm:@playwright/mcp", "playwright-mcp"),  # N2: mounted under its alias
        ("auto-improvement:auto-improvement", "auto-improvement"),  # N4: a prefixed name
    ],
)
def test_a_name_a_harness_may_respell_is_not_called_not_loaded(spec_name, reported):
    report = _report(ready=["kirocrew-core", reported])
    assert cat.not_loaded(_named_spec(spec_name), report) == []


def test_letter_case_does_not_make_a_server_missing():
    """N3: no host changes case today; one that did must not cause a false missing."""
    report = _report(ready=["kirocrew-core", "outlook"])
    assert cat.not_loaded(_named_spec("Outlook"), report) == []


def test_a_plain_name_the_report_names_nowhere_is_still_not_loaded():
    """The rule still finds the reported bug for a plain name."""
    assert cat.not_loaded(_named_spec("aws-outlook-mcp"), _report()) == ["aws-outlook-mcp"]

# SPDX-License-Identifier: Apache-2.0
"""A server Kiro Crew withholds from a KAS session is recorded, and a bot is told why.

The worker's spec can list a server its running session never got, because the
KAS projection decided not to hand it over. Each such decision is recorded with a
reason code in the session's MCP report (``McpSessionReport.record_withheld``),
right after the report begins, and read back only through
``mate_capability_catalog.session_unusable``. The three places that tell a bot
what its worker can use (the hand-off line, ``find_capabilities``,
``request_capabilities``) then say the server is unusable, and why. Nothing is
inferred from a server being absent: a server with no record is never named.

The same reader also reads two facts the report already held: the host's own
registry drop and a switched-off server.
"""

from __future__ import annotations

import json
from types import MethodType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from codex_session_mcp_helpers import agents_dir  # noqa: F401 - fixture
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
from kiro_crew.acp import kas_agents
from kiro_crew.acp.harness.base import SessionExtras
from kiro_crew.acp.harness.kas_spec_projection import withheld_servers
from kiro_crew.acp.kas_agents import to_client_custom_agent
from kiro_crew.acp.kas_settings_mcp import CREW_SETTINGS_MCP_KEY
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.types import EVENT_MCP_SERVER_INITIALIZED
from kiro_crew.dashboard import crewmate_dispatch_capabilities as dispatch
from kiro_crew.mate_worker import MATE_WORKER_AGENT

# ── the drop points: the KAS projection names each server it does not declare ──


def _project(servers: dict[str, Any], **kw: Any) -> tuple[dict[str, Any], dict[str, str]]:
    dropped: dict[str, str] = {}
    spec = {"tools": ["*"], "mcpServers": {"kirocrew-core": {"command": "x"}, **servers}}
    entry = to_client_custom_agent("a", spec, "p", dropped_out=dropped, **kw)
    return entry.get("mcpServers") or {}, dropped


@pytest.fixture
def registry(monkeypatch):
    def _set(on: bool) -> None:
        monkeypatch.setattr(kas_agents, "_registry_governed", lambda: on)

    _set(False)
    return _set


def test_registry_mode_records_a_server_crew_did_not_author(registry):
    registry(True)
    declared, dropped = _project({"outlook": {"command": "outlook-mcp"}})
    assert "outlook" not in declared
    # Crew's own server is still declared: KAS drops it only on a governed profile,
    # which is the conditional notice and never a record.
    assert dropped == {"outlook": "registry"}


def test_a_marked_entry_outside_registry_mode_is_not_a_registry_record(registry):
    declared, dropped = _project({"outlook": {"command": "o", "type": "registry"}})
    assert "outlook" not in declared
    assert dropped == {}


def test_a_scope_mute_is_recorded_switched_off():
    declared, dropped = _project(
        {"outlook": {"command": "outlook-mcp"}}, scope_muted=frozenset({"outlook"})
    )
    assert "outlook" not in declared
    assert dropped == {"outlook": "switched_off"}


def test_a_closed_feature_gate_is_recorded_feature_off(monkeypatch):
    monkeypatch.setattr(kas_agents, "_gated_off_managed_servers", lambda: {"kirocrew-core"})
    declared, dropped = _project({})
    assert "kirocrew-core" not in declared
    assert dropped == {"kirocrew-core": "feature_off"}


def test_a_url_kas_refuses_is_recorded_though_still_declared():
    declared, dropped = _project({"remote": {"url": "http://mcp.example/v1"}})
    assert "remote" in declared
    assert dropped == {"remote": "insecure_url"}


def test_a_healthy_or_stubbed_server_is_not_recorded():
    declared, dropped = _project(
        {"jira": {"command": "jira-mcp"}, "outlook": {"command": "outlook-mcp"}},
        stub_server_names=frozenset({"outlook"}),
    )
    assert "jira" in declared
    assert dropped == {}


@pytest.fixture
def agent_home(monkeypatch, tmp_path):
    """A user-level agents directory under *tmp_path* holding agent ``shared``."""
    import kiro_crew.agent as agent_mod
    import kiro_crew.config.paths as paths_mod

    user = tmp_path / "home" / "agents"
    user.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    assert paths_mod.kiro_agents_dir().is_relative_to(tmp_path)
    spec = {
        "name": "shared",
        "tools": ["@jira", "@outlook"],
        "mcpServers": {"jira": {"command": "/usr/bin/jira"}, "outlook": {"command": "/usr/bin/o"}},
    }
    (user / "shared.json").write_text(json.dumps(spec), encoding="utf-8")
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    return checkout


@pytest.mark.asyncio
async def test_the_kas_start_carries_its_projections_decisions(agent_home, monkeypatch):
    from kiro_crew import mcp_cleanup
    from kiro_crew.acp.harness.kas import KasHarness

    monkeypatch.setattr(
        mcp_cleanup, "mcp_scope_muted_aliases", lambda *a, **k: frozenset({"outlook"})
    )
    extras = await KasHarness().session_extras("shared", work_dir=str(agent_home))
    assert extras.withheld_servers == (("outlook", "switched_off"),)


@pytest.mark.asyncio
async def test_a_kas_start_with_nothing_withheld_carries_nothing(agent_home):
    from kiro_crew.acp.harness.kas import KasHarness

    extras = await KasHarness().session_extras("shared", work_dir=str(agent_home))
    assert extras.withheld_servers == ()


# ── what the start records: only names no other route delivers ──


def _batch(
    block: dict[str, Any], files: dict[str, Any] | None = None, opted_in: bool = True
) -> list[dict[str, Any]]:
    entry: dict[str, Any] = {"id": "w", "mcpServers": block}
    if files is not None:
        entry[CREW_SETTINGS_MCP_KEY] = {
            "fileServers": files,
            "declared": [],
            "optedIn": opted_in,
            "legacy": False,
        }
    return [entry]


def _held(
    dropped,
    withdrawn=frozenset(),
    *,
    block=None,
    files=None,
    reg_files=(),
    mode=False,
    opted_in=True,
):
    spec = {
        "mcpServers": {
            "outlook": {"command": "o"},
            "muted": {"command": "m", "disabled": True},
            "marked": {"command": "r", "type": "registry"},
        }
    }
    batch = _batch(block or {}, files, opted_in)
    return dict(
        withheld_servers("w", spec, dropped, frozenset(withdrawn), batch, set(reg_files), mode)
    )


def test_a_withdrawn_worker_stub_is_recorded():
    assert _held({}, {"outlook"}) == {"outlook": "stub_withdrawn"}


def test_the_spec_reads_own_code_wins_over_the_withdrawal():
    assert _held({"outlook": "switched_off"}, {"outlook"}) == {"outlook": "switched_off"}


def test_a_withdrawn_stub_the_spec_mutes_is_left_to_the_switched_off_state():
    assert _held({}, {"muted"}) == {}


def test_a_withdrawn_stub_the_spec_marks_registry_governed_is_not_called_withdrawn():
    # Outside registry mode that is a drop for the marker, not a policy or a setting.
    assert _held({}, {"marked"}) == {}


def test_a_name_the_block_still_declares_is_not_recorded():
    # A registry pointer, or an accepted entry of the same name.
    assert _held({"outlook": "registry"}, block={"outlook": {"type": "registry"}}) == {}


def test_a_refused_url_stays_although_its_entry_is_declared():
    assert _held({"remote": "insecure_url"}, block={"remote": {"url": "http://x"}}) == {
        "remote": "insecure_url"
    }


def test_in_registry_mode_an_unmarked_mcp_json_copy_does_not_cancel_the_record():
    files = {"outlook": {}}
    assert _held({"outlook": "registry"}, files=files, mode=True) == {"outlook": "registry"}
    assert _held({"outlook": "registry"}, files=files, reg_files={"outlook"}, mode=True) == {}


def test_outside_registry_mode_an_mcp_json_server_kas_starts_is_delivered():
    assert _held({"outlook": "switched_off"}, files={"outlook": {}}) == {}


def test_an_mcp_json_server_the_agent_does_not_load_delivers_nothing():
    # Not opted in, and the spec does not declare it: KAS excludes the file copy.
    held = _held({"outlook": "switched_off"}, files={"outlook": {}}, opted_in=False)
    assert held == {"outlook": "switched_off"}


# ── the report: written after begin_session, host evidence wins ──


def _report(
    *pairs: tuple[str, str], roster: list[dict[str, Any]] | None = None
) -> McpSessionReport:
    report = McpSessionReport()
    report.begin_session(roster or [])
    report.record_withheld(pairs)
    return report


def test_the_record_lands_in_the_payload_and_a_new_session_clears_it():
    report = _report(("outlook", "switched_off"), ("remote", "insecure_url"))
    assert report.payload()["withheld"] == {"outlook": "switched_off", "remote": "insecure_url"}
    report.begin_session([])
    assert report.payload()["withheld"] == {}


def test_an_unknown_code_or_a_name_the_report_would_respell_is_not_kept():
    report = _report(("outlook", "made_up"), ("two  spaces", "switched_off"))
    assert report.payload()["withheld"] == {}


def test_a_registry_record_waits_until_the_host_has_reported():
    report = _report(("outlook", "registry"))
    assert report.payload()["withheld"] == {}
    report.record_event(EVENT_MCP_SERVER_INITIALIZED, "kirocrew-core")
    assert report.payload()["withheld"] == {"outlook": "registry"}


@pytest.mark.parametrize("how", ["array", "ready", "reload_pending"])
def test_host_evidence_or_a_pending_reload_wins_over_the_record(how):
    roster = [{"name": "outlook", "command": "o"}] if how == "array" else []
    report = _report(("outlook", "switched_off"), roster=roster)
    if how == "ready":
        report.record_event(EVENT_MCP_SERVER_INITIALIZED, "outlook")
    if how == "reload_pending":
        report.mark_restart_to_load(["outlook"])
    assert report.payload()["withheld"] == {}


def test_the_record_is_not_a_not_ready_state():
    report = _report(("outlook", "switched_off"))
    assert "withheld" not in report.not_ready()


def test_a_full_record_is_cut_and_counted_without_making_the_report_partial():
    from kiro_crew.acp.mcp_session_report import STATUS_CAP

    report = _report(*((f"s{i}", "switched_off") for i in range(STATUS_CAP + 3)))
    payload = report.payload()
    assert len(payload["withheld"]) == STATUS_CAP
    assert payload["withheld_omitted"] == 3
    assert report.left_out == 0
    report.begin_session([])
    assert report.payload()["withheld_omitted"] == 0


@pytest.mark.parametrize("extra", [0, -1])
def test_at_or_under_the_bound_nothing_is_counted(extra):
    from kiro_crew.acp.mcp_session_report import STATUS_CAP

    report = _report(*((f"s{i}", "switched_off") for i in range(STATUS_CAP + extra)))
    assert report.payload()["withheld_omitted"] == 0


def test_a_refused_decision_is_counted_too():
    report = _report(("ok", "switched_off"), ("bad", "made_up"), ("two  spaces", "registry"))
    assert report.payload()["withheld_omitted"] == 2


# ── the write path: a shared runtime start records the projection's decisions ──


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["create", "load"])
async def test_a_shared_runtime_session_records_what_its_projection_withheld(
    tmp_path, monkeypatch, agents_dir, path  # noqa: F811
):
    from codex_session_mcp_helpers import _write_spec
    from test_mcp_spec_dropped_session import _shared_runtime

    from kiro_crew import agent as agent_mod
    from kiro_crew.acp_backends import ACP_BACKEND_KIRO

    # The spec is read from this test's own agents directory, never the machine's.
    assert agent_mod.KIRO_AGENTS_DIR == agents_dir and agents_dir.is_relative_to(tmp_path)
    _write_spec(agents_dir, servers={}, tools=[])
    rt = _shared_runtime(tmp_path, monkeypatch, ACP_BACKEND_KIRO)
    extras = SessionExtras(withheld_servers=(("outlook", "switched_off"),))
    monkeypatch.setattr(rt, "_kas_custom_agents", AsyncMock(return_value=extras))
    if path == "load":
        # The load path reads the payload only where KAS takes one.
        monkeypatch.setattr("kiro_crew.acp.runtime.ACP_BACKEND_KAS", rt._acp_backend)
    chat = tmp_path / "chat"
    chat.mkdir()
    if path == "create":
        handle = await rt.create_session(cwd=str(chat), agent="kirocrew")
    else:
        handle = await rt.load_session("", "s-1", cwd=str(chat), agent="kirocrew")
    assert handle.mcp_session_report().payload()["withheld"] == {"outlook": "switched_off"}


# ── the reader: session_unusable, and the hand-off line ──

SPEC = {
    "tools": ["@kirocrew-core", "@jira", "@outlook"],
    "mcpServers": {
        "kirocrew-core": {"command": "kirocrew"},
        "jira": {"command": "jira-mcp"},
        "outlook": {"command": "outlook-mcp"},
    },
}


def _payload(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "ready": ["kirocrew-core", "jira"],
        "failed": [],
        "awaiting_auth": [],
        "no_tools": [],
        "states": {},
        "failures": {},
        "withheld": {},
    }
    base.update(over)
    return base


@pytest.mark.parametrize(
    "over, how",
    [
        ({"withheld": {"outlook": "registry"}}, "kept out by your MCP registry"),
        ({"withheld": {"outlook": "switched_off"}}, "switched off in an MCP config"),
        ({"withheld": {"outlook": "insecure_url"}}, "its url is not https"),
        ({"withheld": {"outlook": "stub_withdrawn"}}, "removed by the worker's latest settings"),
        ({"withheld": {"outlook": "feature_off"}}, "its feature is off"),
        ({"states": {"registry_dropped": ["outlook"]}}, "kept out by your MCP registry"),
        ({"states": {"disabled": ["outlook"]}}, "switched off"),
    ],
)
def test_each_recorded_reason_is_named_in_words(over, how):
    assert cat.session_unusable(_payload(**over)) == {"outlook": how}


def test_a_host_disabled_server_is_named_switched_off_not_failed():
    # The report files a host-disabled server under ``failed`` too.
    report = _payload(failed=["outlook"], states={"disabled": ["outlook"]})
    assert cat.session_unusable(report) == {"outlook": "switched off"}


def test_a_server_with_no_record_is_never_named_whatever_the_other_buckets_hold():
    full = _payload(
        configured=["kirocrew-core"],
        reload_pending=["x"],
        states={"connecting": ["jira"], "needs_sign_in": ["y"]},
        withheld={"other": "registry"},
    )
    assert "outlook" not in cat.session_unusable(full)
    assert cat.session_unusable(_payload()) == {}


def test_the_hand_off_line_moves_a_withheld_server_off_the_has_line():
    text = cat.dispatch_summary(SPEC, {}, _payload(withheld={"outlook": "registry"}))
    assert "Worker MCP servers: jira, kirocrew-core." in text
    assert "outlook (kept out by your MCP registry)" in text


def test_the_fix_link_names_a_place_or_nothing(monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load",
        lambda: SimpleNamespace(dashboard=SimpleNamespace(url="https://crew.example/")),
    )
    assert cat.fix_link("kept out by your MCP registry") == cat.GOVERNANCE_GUIDE_URL
    assert cat.fix_link("switched off") == "https://crew.example/mcp"
    assert cat.fix_link("its feature is off") == ""


def test_a_closed_feature_gate_links_the_settings_row_that_opens_it(monkeypatch):
    """Each managed server with a ``spec_gate`` names a Settings row, and the fix link
    for a server that gate withholds opens that row."""
    from kiro_crew import agent
    from kiro_crew.dashboard import change_cards

    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load",
        lambda: SimpleNamespace(dashboard=SimpleNamespace(url="https://crew.example/")),
    )
    routes = {e["id"]: e.get("route") for e in change_cards.settings_registry()}
    gated = {n: s for n, s in agent._MANAGED_MCP_SERVERS.items() if "spec_gate" in s}
    assert gated
    for name, spec in gated.items():
        route = routes[spec["spec_gate_setting"]]
        assert route.startswith("/settings/"), name
        assert cat.fix_link("its feature is off", name) == f"https://crew.example{route}"
    assert cat.fix_link("its feature is off", "kirocrew-computer") == (
        "https://crew.example/settings/computer-use?highlight=computer-use.enable-computer-use"
    )
    assert cat.fix_link("its feature is off", "outlook") == ""


def test_a_bare_host_port_dashboard_url_still_gives_a_link_that_opens(monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load",
        lambda: SimpleNamespace(dashboard=SimpleNamespace(url="myhost:8080")),
    )
    assert cat.fix_link("switched off") == "http://myhost:8080/mcp"


# ── which reports are read: this bot's live workers, in the session their next turn runs ──


def _worker(state: FakeState, key: str, payload: dict[str, Any] | None):
    slot = state.open_slot(key)
    slot.agent = MATE_WORKER_AGENT
    slot._created_by = SLOT
    slot._reports_to_creator = True
    slot._mcp_report = payload
    return slot


class _Sessions:
    def __init__(
        self,
        ids: dict[str, str],
        reinject: frozenset[str] = frozenset(),
        applying: frozenset[str] = frozenset(),
    ) -> None:
        self._ids = ids
        self._reinject = reinject
        self._applying = applying

    def get_provider(self, key: str):
        from kiro_crew.providers.acp import AcpProvider

        sid = self._ids.get(key)
        if sid is None:
            return None
        # The real outer provider (what ``SessionManager.get_provider`` returns),
        # holding an inner session provider that carries the mark, as
        # ``AcpProvider.mark_mcp_config_changed`` leaves it.
        outer = AcpProvider.__new__(AcpProvider)  # no spawn
        outer._client = SimpleNamespace(
            _session_id=sid,
            _mcp_reinject_pending=key in self._reinject,
            _mcp_reinject_applying=key in self._applying,
        )
        return outer


def _live(
    state: FakeState, ids: dict[str, str], reinject=frozenset(), applying=frozenset()
) -> FakeState:
    from kiro_crew.dashboard.state_parts import slots_frame

    state.sessions = _Sessions(ids, frozenset(reinject), frozenset(applying))
    state._drop_orphaned_mcp_report = MethodType(slots_frame._drop_orphaned_mcp_report, state)
    return state


def _cached(state: FakeState, key: str, session_id: str, payload: dict[str, Any]):
    slot = _worker(state, key, None)
    slot.set_mcp_report(payload, session_id)
    return slot


WITHHELD = _payload(withheld={"outlook": "registry"})


def test_an_ended_worker_is_not_read_its_live_replacement_is():
    state = _live(FakeState(), {"dashboard:chat-live": "s1"})
    _thread(state)
    _cached(state, "chat-live", "s1", WITHHELD)
    ended = _cached(state, "chat-ended", "s0", WITHHELD)
    assert set(dispatch.live_worker_reports(state, MEMBER)) == {"chat-live"}
    assert dispatch.current_report(state, ended) is None


def test_a_worker_that_owes_a_reload_is_not_read():
    from kiro_crew.dashboard import crewmate_worker_reload as reload_mod

    state = _live(FakeState(), {"dashboard:chat-owed": "s1", "dashboard:chat-fresh": "s2"})
    _thread(state)
    owed = _cached(state, "chat-owed", "s1", WITHHELD)
    _cached(state, "chat-fresh", "s2", WITHHELD)
    reload_mod._mark(state, owed, True)
    assert set(dispatch.live_worker_reports(state, MEMBER)) == {"chat-fresh"}


@pytest.mark.parametrize("pending", [True, False])
def test_a_worker_waiting_on_an_mcp_reinject_is_not_read(pending):
    key = "dashboard:chat-w1"
    state = _live(FakeState(), {key: "s1"}, reinject={key} if pending else ())
    _thread(state)
    slot = _cached(state, "chat-w1", "s1", WITHHELD)
    assert (dispatch.current_report(state, slot) is None) is pending


# ── find_capabilities and request_capabilities ──


def _with_outlook(monkeypatch):
    spec = json.loads(json.dumps(WORKER))
    spec["tools"].append("@outlook")
    spec["mcpServers"]["outlook"] = {"command": "outlook-mcp"}
    monkeypatch.setattr(cat, "worker_spec", lambda _m: json.loads(json.dumps(spec)))
    monkeypatch.setattr(
        cat, "fix_link", lambda how, server="": f"https://crew.example/fix/{server}"
    )


def test_find_capabilities_marks_a_server_a_live_worker_cannot_use(
    crewmate, monkeypatch  # noqa: F811
):
    _with_outlook(monkeypatch)
    state = FakeState()
    _thread(state)
    _worker(state, "chat-w1", WITHHELD)
    status, body = _post(state, FIND, "/api/member/self/capabilities", {})
    assert status == 200, body
    rows = {s["name"]: s for s in body["worker"]["servers"]}
    assert rows["outlook"]["unusable_in"] == {"chat-w1": "kept out by your MCP registry"}
    assert rows["outlook"]["fix"] == "https://crew.example/fix/outlook"
    assert "unusable_in" not in rows["jira"]


def test_find_capabilities_says_how_many_a_worker_report_left_out(
    crewmate, monkeypatch  # noqa: F811
):
    _with_outlook(monkeypatch)
    state = FakeState()
    _thread(state)
    _worker(state, "chat-w1", _payload(withheld_omitted=2, states_omitted=1))
    _worker(state, "chat-w2", _payload())
    status, body = _post(state, FIND, "/api/member/self/capabilities", {})
    assert status == 200, body
    assert body["unusable_omitted"] == {"chat-w1": 3}


def test_the_preview_off_lookup_says_how_many_were_left_out(crewmate, monkeypatch):  # noqa: F811
    _with_outlook(monkeypatch)
    monkeypatch.setattr(
        "kiro_crew.crewmate_dynamic_capabilities.enabled_for", lambda *_a, **_k: False
    )
    state = FakeState()
    _thread(state)
    _worker(state, "chat-w1", _payload(withheld_omitted=4))
    status, body = _post(state, FIND, "/api/member/self/capabilities", {})
    assert status == 200, body
    assert body["unusable_omitted"] == {"chat-w1": 4}


def test_two_workers_reasons_and_fixes_are_all_given(monkeypatch):
    monkeypatch.setattr(cat, "fix_link", lambda how, server="": f"https://crew.example/{len(how)}")
    sessions = {"w2": "switched off", "w1": "kept out by your MCP registry", "w3": "switched off"}
    assert cat.joined_how(sessions) == "kept out by your MCP registry; switched off"
    assert cat.fix_links(sessions) == "https://crew.example/29\nhttps://crew.example/12"


def test_find_capabilities_names_nothing_for_a_worker_with_no_record(
    crewmate, monkeypatch  # noqa: F811
):
    _with_outlook(monkeypatch)
    state = FakeState()
    _thread(state)
    _worker(state, "chat-w1", _payload())
    status, body = _post(state, FIND, "/api/member/self/capabilities", {})
    assert status == 200, body
    assert all("unusable_in" not in s for s in body["worker"]["servers"])


def test_the_preview_off_lookup_names_it_too(crewmate, monkeypatch):  # noqa: F811
    _with_outlook(monkeypatch)
    monkeypatch.setattr(
        "kiro_crew.crewmate_dynamic_capabilities.enabled_for", lambda *_a, **_k: False
    )
    state = FakeState()
    _thread(state)
    _worker(state, "chat-w1", WITHHELD)
    status, body = _post(state, FIND, "/api/member/self/capabilities", {})
    assert status == 200, body
    assert body["unusable"]["outlook"]["unusable_in"] == {
        "chat-w1": "kept out by your MCP registry"
    }


def test_asking_for_a_withheld_server_says_why_and_where_to_fix_it(
    crewmate, proposed, monkeypatch  # noqa: F811
):
    _with_outlook(monkeypatch)
    state = FakeState()
    _thread(state)
    _worker(state, "chat-w1", WITHHELD)
    status, body = _ask(state, {"additions": [{"server": "outlook", "source": "gateway"}]})
    assert (status, body["code"]) == (400, "not_loaded"), body
    assert body["error"] == (
        "outlook is in your worker's kit, but its session did not get it "
        "(kept out by your MCP registry). Asking for it again changes nothing. "
        "Tell the user why, and the fix."
    )
    assert body["remediation"] == "https://crew.example/fix/outlook"
    assert proposed == []


def test_asking_for_a_server_with_no_record_still_answers_already_has(
    crewmate, proposed, monkeypatch  # noqa: F811
):
    _with_outlook(monkeypatch)
    state = FakeState()
    _thread(state)
    _worker(state, "chat-w1", _payload())
    status, body = _ask(state, {"additions": [{"server": "outlook", "source": "gateway"}]})
    assert (status, body["code"]) == (400, "already_has"), body
    assert "remediation" not in body


def test_the_fix_link_reaches_the_bots_tool_answer():
    """The HTTP refusal goes through the tools' error decoder, then the bot's tool text."""
    import io
    import urllib.error

    from kiro_crew import mcp_mate
    from kiro_crew.mcp_core_parts.gateway import _http_error_body

    body = {"error": "why", "code": "not_loaded", "remediation": "https://crew.example/mcp"}
    exc = urllib.error.HTTPError(
        "http://127.0.0.1/x", 400, "Bad Request", None, io.BytesIO(json.dumps(body).encode())
    )
    text = mcp_mate._error(_http_error_body(exc))
    assert text == "Error: why (not_loaded)\nhttps://crew.example/mcp"


# ── the worker's spec answers first: no live session is needed to say it ──


def _muted_outlook(monkeypatch, backend: str = "kas") -> None:
    """outlook switched off in an MCP config scope, the way the MCP page's switch does,
    for a bot whose workers run on *backend*."""
    from kiro_crew import mate_worker, mcp_cleanup

    monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset({"outlook"}))
    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda _cfg, _m=None: backend)
    _with_outlook(monkeypatch)


SWITCHED_OFF = "switched off in an MCP config"


def test_the_projection_and_the_spec_reading_record_the_same_route_free_servers(
    registry, monkeypatch
):
    from kiro_crew.acp.kas_agents_mcp_servers import spec_withheld_codes

    registry(True)
    monkeypatch.setattr(kas_agents, "_gated_off_managed_servers", lambda: {"gated"})
    servers = {
        "outlook": {"command": "outlook-mcp"},
        "muted": {"command": "m"},
        "off": {"command": "o", "disabled": True},
        "gated": {"command": "g"},
        "remote": {"url": "http://mcp.example/v1"},
    }
    spec = {"tools": ["*"], "mcpServers": {"kirocrew-core": {"command": "x"}, **servers}}
    muted = frozenset({"muted", "off"})
    _declared, dropped = _project(servers, scope_muted=muted)
    route_free = {n: c for n, c in dropped.items() if c in ("switched_off", "feature_off")}
    assert route_free == {"muted": "switched_off", "gated": "feature_off"}
    assert spec_withheld_codes(spec, scope_muted=muted) == route_free


@pytest.mark.parametrize(
    "entry",
    [
        # A start bridges an http url that carries headers, so the worker gets it.
        {"url": "http://mcp.corp.example/v1", "headers": {"Authorization": "x"}},
        # A start may get it from a marked mcp.json server, or as a registry pointer.
        {"command": "outlook-mcp"},
        {"command": "o", "type": "registry"},
    ],
)
def test_a_decision_that_depends_on_the_start_is_left_to_the_session(registry, entry):
    from kiro_crew.acp.kas_agents_mcp_servers import spec_withheld_codes

    registry(True)
    spec = {"mcpServers": {"outlook": entry}}
    assert spec_withheld_codes(spec, scope_muted=frozenset()) == {}


def test_right_after_session_create_the_hand_off_line_names_it(monkeypatch):
    _muted_outlook(monkeypatch)
    # No session yet, so no report: the spec alone decides the line.
    text = cat.dispatch_summary(cat.worker_spec(MEMBER), {}, None, member=MEMBER)
    assert "Worker MCP servers: jira, kirocrew-core." in text
    assert f"outlook ({SWITCHED_OFF})" in text


def test_a_report_from_the_workers_previous_session_is_not_read(monkeypatch):
    # The live session is not the one the report was taken under, as while a send
    # starts the worker's next session: the report is dropped (slots_frame).
    state = _live(FakeState(), {"dashboard:chat-w1": "s1"})
    _thread(state)
    slot = _cached(state, "chat-w1", "s0", _payload(withheld={"outlook": "switched_off"}))
    assert dispatch.current_report(state, slot) is None


def test_right_after_a_send_the_hand_off_line_still_names_it(monkeypatch):
    _muted_outlook(monkeypatch)
    state = _live(FakeState(), {"dashboard:chat-w1": "s1"})
    _thread(state)
    slot = _cached(state, "chat-w1", "s0", _payload(withheld={"outlook": "switched_off"}))
    text = cat.dispatch_summary(
        cat.worker_spec(MEMBER), {}, dispatch.current_report(state, slot), member=MEMBER
    )
    assert f"outlook ({SWITCHED_OFF})" in text


def test_find_right_after_a_send_still_marks_it(crewmate, monkeypatch):  # noqa: F811
    _muted_outlook(monkeypatch)
    state = _live(FakeState(), {"dashboard:chat-w1": "s1"})
    _thread(state)
    _cached(state, "chat-w1", "s0", _payload(withheld={"outlook": "switched_off"}))
    status, body = _post(state, FIND, "/api/member/self/capabilities", {})
    assert status == 200, body
    rows = {s["name"]: s for s in body["worker"]["servers"]}
    assert rows["outlook"]["unusable_in"] == {cat.SPEC_KEY: SWITCHED_OFF}


@pytest.mark.parametrize("reloading", [False, True])
def test_a_server_turned_back_on_is_not_named_while_the_worker_reloads(
    crewmate, proposed, monkeypatch, reloading  # noqa: F811
):
    # outlook is on again, so the spec names nothing. The slot still holds the report
    # of the session that ran with it off, under the same id the reload keeps, until
    # the reloaded report is handed over (session_provider_mcp_reinject).
    _with_outlook(monkeypatch)
    key = "dashboard:chat-w1"
    state = _live(FakeState(), {key: "s1"}, applying={key} if reloading else ())
    _thread(state)
    _cached(state, "chat-w1", "s1", _payload(withheld={"outlook": "switched_off"}))
    status, body = _post(state, FIND, "/api/member/self/capabilities", {})
    assert status == 200, body
    row = {s["name"]: s for s in body["worker"]["servers"]}["outlook"]
    status, asked = _ask(state, {"additions": [{"server": "outlook", "source": "gateway"}]})
    if reloading:
        assert "unusable_in" not in row
        assert (status, asked["code"]) == (400, "already_has"), asked
    else:
        assert row["unusable_in"] == {"chat-w1": SWITCHED_OFF}
        assert (status, asked["code"]) == (400, "not_loaded"), asked


def test_after_the_bot_closed_its_worker_find_and_request_still_say_why(
    crewmate, proposed, monkeypatch  # noqa: F811
):
    _muted_outlook(monkeypatch)
    state = FakeState()
    _thread(state)  # no worker slot at all
    status, body = _post(state, FIND, "/api/member/self/capabilities", {})
    assert status == 200, body
    rows = {s["name"]: s for s in body["worker"]["servers"]}
    assert rows["outlook"]["unusable_in"] == {cat.SPEC_KEY: SWITCHED_OFF}
    status, body = _ask(state, {"additions": [{"server": "outlook", "source": "gateway"}]})
    assert (status, body["code"]) == (400, "not_loaded"), body
    assert f"({SWITCHED_OFF})" in body["error"]
    assert proposed == []


def test_a_server_that_only_fails_at_start_comes_from_the_live_report(
    crewmate, monkeypatch  # noqa: F811
):
    _with_outlook(monkeypatch)
    state = FakeState()
    _thread(state)
    _worker(state, "chat-w1", _payload(failed=["jira"]))
    status, body = _post(state, FIND, "/api/member/self/capabilities", {})
    assert status == 200, body
    rows = {s["name"]: s for s in body["worker"]["servers"]}
    assert rows["jira"]["unusable_in"] == {"chat-w1": "failed to start"}
    assert "unusable_in" not in rows["outlook"]


def test_a_worker_on_another_harness_is_not_answered_from_the_kas_rule(
    crewmate, proposed, monkeypatch  # noqa: F811
):
    # Another harness mounts by its own rule, so the KAS reading says nothing there.
    _muted_outlook(monkeypatch, backend="claude")
    assert f"outlook ({SWITCHED_OFF})" not in cat.dispatch_summary(
        cat.worker_spec(MEMBER), {}, None, member=MEMBER
    )
    state = FakeState()
    _thread(state)
    status, body = _post(state, FIND, "/api/member/self/capabilities", {})
    assert status == 200, body
    assert all("unusable_in" not in s for s in body["worker"]["servers"])
    status, body = _ask(state, {"additions": [{"server": "outlook", "source": "gateway"}]})
    assert (status, body["code"]) == (400, "already_has"), body


def test_only_session_unusable_reads_a_reports_withheld_key():
    """The surfaces get the withhold from the spec (spec_unusable) or through
    session_unusable; no other product code reads the report's key itself."""
    import pathlib

    import kiro_crew

    root = pathlib.Path(kiro_crew.__file__).parent
    readers = sorted(
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if any(
            needle in path.read_text(encoding="utf-8")
            for needle in ('.get("withheld")', '["withheld"]', ".get('withheld')")
        )
    )
    assert readers == ["cron_script_context.py", "mate_capability_catalog.py"]
    source = (root / "mate_capability_catalog.py").read_text(encoding="utf-8")
    assert source.count('report.get("withheld")') == 1
    body = source.split("def session_unusable", 1)[1].split("\ndef ", 1)[0]
    assert 'report.get("withheld")' in body

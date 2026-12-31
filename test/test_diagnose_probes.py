"""Scenario tests for the read-only symptom probes behind ``diagnose_settings``."""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import change_card_catalog as catalog
from kiro_crew import diagnose_probes as dp
from kiro_crew.cron_service.store import _CRONS_FILE

#: A credential-shaped value the redactor recognises; it must never reach a finding.
SECRET = "xoxb-1234567890" + "-0987654321-AbCdEfGh"
HOUR_MS = 3600 * 1000


class _Status:
    def __init__(self, *, installed: bool = True, authenticated: bool = True) -> None:
        self.installed = installed
        self.authenticated = authenticated
        self.login_command = "kiro-cli login"
        self.docs_url = "https://kiro.dev/docs/cli/"


class _Service:
    def __init__(self, status: _Status, probed: bool = True) -> None:
        self._status = status
        self._has_probed = probed


class _Slot:
    def __init__(self, title: str, running: bool) -> None:
        self.title = title
        self.turn_running = running


class _State:
    def __init__(self, start_time: float, slots: dict[str, _Slot] | None = None) -> None:
        self.start_time = start_time
        self._slots = slots or {}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A private data home, kiro home and config, plus the in-memory seams."""
    from kiro_crew import agent_discovery, model_registry
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.handlers import sessions

    home = tmp_path / "crew"
    kiro = tmp_path / "kiro"
    (kiro / "agents").mkdir(parents=True)
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("KIRO_HOME", str(kiro))
    cfg = KiroCrewConfig()
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    monkeypatch.setattr(model_registry, "advertised_models", lambda ns: ["model-a", "auto"])
    monkeypatch.setattr(agent_discovery, "_LIST_AGENTS_CACHE", {})
    monkeypatch.setattr(sessions, "_usage_cache", {"available": True, "percentage": 10.0})
    units: list[dict[str, Any]] = []
    monkeypatch.setattr(dp, "_crew_log_units", lambda now_ms: list(units))
    state = _State(start_time=time.time() + 60)
    app = {"state": state, "kiro_prerequisite_service": _Service(_Status())}
    return {"home": home, "agents": kiro / "agents", "cfg": cfg, "units": units, "app": app}


def _by_id(findings: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {f["id"]: f for f in findings}


def _run(world: dict[str, Any], topic: str = "") -> dict[str, dict[str, Any]]:
    return _by_id(dp.run_probes(world["app"], topic))


def _unit(slot: str, entries: list[tuple[str, int, dict[str, Any]]]) -> dict[str, Any]:
    return {
        "unit": "u-" + slot,
        "slot": slot,
        "open": True,
        "entries": [{"type": t, "time": ts, "data": d} for t, ts, d in entries],
    }


def _now_ms() -> int:
    return int(time.time() * 1000)


# --------------------------------------------------------------------------- #
# Healthy state
# --------------------------------------------------------------------------- #


def test_a_healthy_install_reports_no_problem_or_warning(world):
    findings = dp.run_probes(world["app"])
    assert [f["id"] for f in sorted(findings, key=lambda f: f["id"])] == sorted(
        pid for pid, _ in dp.PROBES
    )
    assert {f["status"] for f in findings} <= {dp.OK, dp.UNKNOWN}
    assert all("fix" not in f for f in findings)


def test_probe_ids_are_unique_and_name_their_probes():
    ids = [pid for pid, _ in dp.PROBES]
    assert ids and len(ids) == len(set(ids))
    assert "config_unreadable" in ids
    assert {fn.__name__ for _, fn in dp.PROBES} == {f"probe_{pid}" for pid in ids}


# --------------------------------------------------------------------------- #
# One scenario per probe
# --------------------------------------------------------------------------- #


def test_config_file_that_is_not_a_json_object_is_a_problem(world):
    world["cfg"]._base_unreadable = True
    world["cfg"]._overlay_unreadable = True
    f = _run(world)["config_unreadable"]
    assert f["status"] == dp.PROBLEM
    assert f["evidence"] == {"files": ["config.json", "config.local.json"]}
    assert "not in effect" in f["summary"]
    # One flag covers a file that cannot be opened, is not UTF-8 or is not a JSON
    # object, so the steps name each cause rather than only a JSON repair.
    steps = f["fix"]["steps"]
    assert "can read" in steps[0]
    assert "UTF-8" in steps[1]
    assert "Repair the JSON" in steps[2]


def test_an_unreadable_overlay_alone_names_only_that_file(world):
    world["cfg"]._overlay_unreadable = True
    f = _run(world)["config_unreadable"]
    assert f["evidence"] == {"files": ["config.local.json"]}
    assert "defaults" not in f["summary"]


def test_a_repaired_file_is_not_reported_from_the_process_wide_marker(world):
    # A file that failed earlier in the process keeps its marker in
    # ``degraded_sections``; this load read it, so it is not unreadable now.
    world["cfg"]._degraded_sections = frozenset({"*", "*config.json", "dashboard"})
    assert _run(world)["config_unreadable"]["status"] == dp.OK


def test_hidden_model_named_in_the_question_is_a_problem(world):
    world["cfg"].dashboard.model_picker_hidden_models = ["fable-1", "other-2"]
    f = _run(world, "fable")["hidden_models"]
    assert f["status"] == dp.PROBLEM
    assert f["evidence"]["matched"] == ["fable-1"]
    assert f["evidence"]["setting_id"] == "chat.selectable-models"
    # The fix is a card through the Settings page's own one-item unhide.
    assert f["fix"] == {
        "card": {
            "kind": "setting.change",
            "params": {"setting_id": "chat.selectable-models", "op": "remove", "item": "fable-1"},
        }
    }
    assert catalog.validate_params("setting.change", f["fix"]["card"]["params"]) == (
        f["fix"]["card"]["params"]
    )
    unmatched = _run(world)["hidden_models"]
    assert unmatched["status"] == dp.WARN
    assert "op 'remove'" in unmatched["fix"]["steps"][0]


def test_agent_installed_after_gateway_start_is_listed_without_a_restart(world):
    # The agent list re-reads the directory on change, so a spec written after
    # start is offered at once: no problem, and no restart advice.
    world["app"]["state"].start_time = time.time() - 600
    (world["agents"] / "team-helper.json").write_text(json.dumps({"name": "team-helper"}))
    f = _run(world)["agent_picker_stale"]
    assert f["status"] == dp.OK
    assert [s["name"] for s in f["evidence"]["specs"]] == ["team-helper"]
    assert f["evidence"]["specs"][0]["listed"] is True
    assert "restart" not in json.dumps(f).lower()


def test_agent_spec_the_list_cannot_use_is_a_problem_without_restart_advice(world):
    world["app"]["state"].start_time = time.time() - 600
    (world["agents"] / "broken.json").write_text("{not json")
    f = _run(world)["agent_picker_stale"]
    assert f["status"] == dp.PROBLEM
    assert [s["name"] for s in f["evidence"]["specs"] if not s["listed"]] == ["broken"]
    assert not any("Restart" in s for s in f["fix"]["steps"])


def test_agent_picker_is_unknown_without_gateway_state(world):
    world["app"]["state"] = None
    assert _run(world)["agent_picker_stale"]["status"] == dp.UNKNOWN


def test_package_spec_whose_file_name_differs_from_its_name_is_listed(world):
    # A package-installed spec is "{package}-{name}.json" and the list offers it
    # under its declared name, so it must not be reported as one the list rejected.
    world["app"]["state"].start_time = time.time() - 600
    (world["agents"] / "acme-helper.json").write_text(json.dumps({"name": "helper"}))
    f = _run(world)["agent_picker_stale"]
    assert f["status"] == dp.OK
    assert f["evidence"]["specs"] == [
        {"name": "helper", "changed": f["evidence"]["specs"][0]["changed"], "listed": True}
    ]


def test_pinned_model_the_account_does_not_offer(world):
    world["cfg"].agent.model = "model-x"
    f = _run(world)["model_pin_unavailable"]
    assert f["status"] == dp.PROBLEM
    assert f["evidence"]["pins"] == [
        {"holder": "agent.model", "kind": "config", "model": "model-x"}
    ]
    assert f["fix"] == {
        "card": {"kind": "setting.change", "params": {"path": "agent.model", "value": "auto"}}
    }


def test_model_pins_are_unknown_before_any_session_reported_models(world, monkeypatch):
    from kiro_crew import model_registry

    world["cfg"].agent.model = "model-x"
    monkeypatch.setattr(model_registry, "advertised_models", lambda ns: [])
    assert _run(world)["model_pin_unavailable"]["status"] == dp.UNKNOWN


def test_config_naming_a_deprecated_agent_spec(world):
    from kiro_crew.agent import DEPRECATED_AGENT_SPECS

    old, new = next(iter(DEPRECATED_AGENT_SPECS.items()))
    world["cfg"].agent.default_agent = old
    f = _run(world)["deprecated_agent_spec"]
    assert f["status"] == dp.PROBLEM
    assert f["evidence"]["uses"] == [
        {"holder": "agent.default_agent", "name": old, "replacement": new}
    ]
    assert new in f["fix"]["steps"][0]


def test_a_conductor_mode_agent_naming_a_deprecated_spec(world):
    from kiro_crew.agent import DEPRECATED_AGENT_SPECS

    old, new = next(iter(DEPRECATED_AGENT_SPECS.items()))
    world["cfg"].agent.crew_mode_agent = old
    f = _run(world)["deprecated_agent_spec"]
    assert f["status"] == dp.PROBLEM
    assert f["evidence"]["uses"] == [
        {"holder": "agent.crew_mode_agent", "name": old, "replacement": new}
    ]


def test_a_conductor_mode_agent_is_read_as_a_template_beside_a_same_named_crew(world):
    from kiro_crew.agent import DEPRECATED_AGENT_SPECS
    from kiro_crew.config.sections import KiroCrewAgentConfig

    old, new = next(iter(DEPRECATED_AGENT_SPECS.items()))
    world["cfg"].agents = {old: KiroCrewAgentConfig(kiro_agent=new)}
    world["cfg"].agent.crew_mode_agent = old
    f = _run(world)["deprecated_agent_spec"]
    assert [u["holder"] for u in f["evidence"]["uses"]] == ["agent.crew_mode_agent"]


def test_the_shipped_conductor_mode_agent_is_not_a_deprecated_use(world):
    assert _run(world)["deprecated_agent_spec"]["status"] == dp.OK


def _write_crons(home: Path, jobs: list[dict[str, Any]]) -> None:
    (home / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
    (home / _CRONS_FILE).write_text(json.dumps({"jobs": jobs}))


def test_cron_whose_last_run_errored(world):
    when = time.time() - 3600
    _write_crons(
        world["home"],
        [
            {
                "id": "j1",
                "name": "digest",
                "last_status": "error",
                "last_run_ts": when,
                "last_error": "agent not found: helper\nTraceback ...",
            },
            {"id": "j2", "name": "fine", "last_status": "ok"},
            {"id": "j3", "name": "paused by me", "last_status": "error", "user_paused": True},
        ],
    )
    f = _run(world)["cron_failing"]
    assert f["status"] == dp.PROBLEM
    assert f["evidence"]["jobs"] == [
        {
            "id": "j1",
            "name": "digest",
            "error": "agent not found: helper",
            "when": dp._iso(when),
            "auto_paused": False,
        }
    ]
    assert "schedule.update" in f["fix"]["steps"][1]


def test_a_failed_one_shot_its_run_parked_is_reported(world):
    # The park writes the user-pause flags; the run's `last_run_ts` says it is
    # the run's, so the failure is not hidden as a user pause.
    when = time.time() - 60
    at = {"kind": "at", "at_ts": when - 1}
    _write_crons(
        world["home"],
        [
            {
                "id": "fired",
                "name": "remind once",
                "schedule": at,
                "enabled": False,
                "user_paused": True,
                "last_status": "error",
                "last_run_ts": when,
                "last_error": "agent failed",
            },
            {
                "id": "held",
                "name": "paused one-shot",
                "schedule": at,
                "enabled": False,
                "user_paused": True,
                "last_status": "error",
            },
            {
                "id": "held_after_run",
                "name": "paused after its run",
                "schedule": at,
                "enabled": False,
                "user_paused": True,
                "user_pause_requested": True,
                "last_status": "error",
                "last_run_ts": when,
            },
        ],
    )
    f = _run(world)["cron_failing"]
    assert f["status"] == dp.PROBLEM
    assert [j["id"] for j in f["evidence"]["jobs"]] == ["fired"]


def test_cron_failing_on_its_timezone_gets_a_schedule_card(world):
    _write_crons(
        world["home"],
        [
            {
                "id": "j1",
                "name": "tz",
                "last_status": "error",
                "timezone": "Mars/Base",
                "last_error": "unknown timezone 'Mars/Base'",
            }
        ],
    )
    f = _run(world)["cron_failing"]
    assert f["fix"] == {
        "card": {"kind": "schedule.update", "params": {"id": "j1", "fields": {"timezone": ""}}}
    }


def test_unloadable_cron_store_is_a_problem(world):
    (world["home"] / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
    (world["home"] / _CRONS_FILE).write_text("{not json")
    assert _run(world)["cron_failing"]["status"] == dp.PROBLEM


def test_agent_spec_mcp_command_that_no_longer_exists(world, tmp_path):
    gone = str(tmp_path / "removed" / "bin" / "server")
    spec = {"name": "team-helper", "mcpServers": {"team": {"command": gone}}}
    (world["agents"] / "team-helper.json").write_text(json.dumps(spec))
    f = _run(world)["agent_spec_dead_paths"]
    assert f["status"] == dp.PROBLEM
    assert f["evidence"]["dead"] == [
        {
            "spec": "team-helper.json",
            "managed": False,
            "server": "team",
            "where": "command",
            "path": gone,
        }
    ]
    assert "Reinstall" in f["fix"]["steps"][0]


def test_a_stale_side_chat_spec_is_kiro_crews_not_another_tools(world, tmp_path):
    from kiro_crew.dashboard.side_readonly_spec import OWNER_MARKER

    gone = str(tmp_path / "previous-install" / "bin" / "kirocrew")
    spec = {
        "name": "kirocrew--readonly",
        "description": f"{OWNER_MARKER} of 'kirocrew'; generated on every side turn, do not edit.",
        "mcpServers": {"kirocrew-core": {"command": gone}},
    }
    (world["agents"] / "kirocrew--readonly.json").write_text(json.dumps(spec))
    f = _run(world)["agent_spec_dead_paths"]
    assert f["status"] == dp.PROBLEM
    assert f["evidence"]["dead"] == [
        {
            "spec": "kirocrew--readonly.json",
            "managed": False,
            "derived": True,
            "server": "kirocrew-core",
            "where": "command",
            "path": gone,
        }
    ]
    assert f["fix"]["steps"] == [
        "Run `kirocrew doctor`; it removes a stale read-only side chat spec, "
        "and the next side chat turn writes it again."
    ]
    # A probe only reports: the file is still there for doctor or the sweep.
    assert (world["agents"] / "kirocrew--readonly.json").exists()


def test_a_server_the_default_agent_left_out_for_a_missing_program_is_named(world):
    from kiro_crew import mcp_dropped_servers

    assert _run(world)["agent_spec_dead_paths"]["status"] == dp.OK
    mcp_dropped_servers.record_rebuild_drops({"notes": "uvx"})
    f = _run(world)["agent_spec_dead_paths"]
    assert f["status"] == dp.PROBLEM
    assert f["summary"].endswith("program is not on this computer: notes")
    assert f["evidence"]["dropped"] == [{"server": "notes", "program": "uvx"}]
    assert "start a new chat with the default agent" in f["fix"]["steps"][0]


def test_a_left_out_server_switched_off_since_the_rebuild_is_not_named(world):
    """The MCP page's toggle writes ``disabled`` into a scope and runs no rebuild.

    So the record still names the server; the probe leaves it out, as doctor does. The
    record keeps the raw ``npm:`` name and the toggle's stub is keyed by the alias.
    """
    from kiro_crew import mcp_dropped_servers

    mcp_dropped_servers.record_rebuild_drops({"notes": "uvx", "npm:@acme/tasks": "npx"})
    kiro_global = world["agents"].parent / "settings" / "mcp.json"
    kiro_global.parent.mkdir(parents=True)
    kiro_global.write_text(
        json.dumps({"mcpServers": {"notes": {"disabled": True}}}), encoding="utf-8"
    )
    f = _run(world)["agent_spec_dead_paths"]
    assert f["status"] == dp.PROBLEM
    assert f["evidence"]["dropped"] == [{"server": "npm:@acme/tasks", "program": "npx"}]

    store = world["home"] / "mcp.json"
    store.write_text(
        json.dumps({"mcpServers": {"acme-tasks": {"disabled": True}}}), encoding="utf-8"
    )
    assert _run(world)["agent_spec_dead_paths"]["status"] == dp.OK


def test_agent_spec_dead_path_set_in_the_users_mcp_file_names_that_file(world, tmp_path):
    # A restart rewrites the managed spec from this file, so it writes the dead
    # path back: the step must send the user to the file, not to a restart.
    gone = str(tmp_path / "rotated" / "notes_server.py")
    entry = {"command": "python3", "args": [gone]}
    store = world["home"] / "mcp.json"
    store.write_text(json.dumps({"mcpServers": {"notes-tool": entry}}))
    spec = {"name": "kirocrew", "mcpServers": {"notes-tool": entry}}
    (world["agents"] / "kirocrew.json").write_text(json.dumps(spec))
    f = _run(world)["agent_spec_dead_paths"]
    assert f["status"] == dp.PROBLEM
    assert [d.get("source") for d in f["evidence"]["dead"]] == [str(store)]
    assert f["fix"]["steps"] == [
        f"Correct the path in {store}, then restart the gateway.",
        "To stop using the server instead, delete it from that file, then run "
        "`kirocrew setup --agent-only --clean`.",
    ]


def test_signed_out_kiro_cli_explains_failing_turns(world):
    world["app"]["kiro_prerequisite_service"] = _Service(_Status(authenticated=False))
    world["units"].append(
        _unit(
            "dashboard:chat-1",
            [("turn/completed", _now_ms(), {"turn": 1, "stop_reason": "failed"})],
        )
    )
    f = _run(world)["kiro_cli_auth"]
    assert f["status"] == dp.PROBLEM
    assert f["evidence"] == {"installed": True, "authenticated": False, "failed_turns_24h": 1}
    assert f["fix"]["steps"] == [
        "On the gateway host run: kiro-cli login",
        "Send your message again after signing in.",
    ]


def test_kiro_cli_auth_is_unknown_before_the_first_check(world):
    world["app"]["kiro_prerequisite_service"] = _Service(_Status(), probed=False)
    assert _run(world)["kiro_cli_auth"]["status"] == dp.UNKNOWN


def _memory_db(home: Path, blobs: list[bytes | None]) -> None:
    db = sqlite3.connect(home / "memory.db")
    db.execute(
        "CREATE TABLE episodic_memories (id TEXT PRIMARY KEY, text TEXT, embedding BLOB, "
        "is_deleted INTEGER DEFAULT 0)"
    )
    for i, blob in enumerate(blobs):
        db.execute("INSERT INTO episodic_memories VALUES (?, 't', ?, 0)", (str(i), blob))
    db.commit()
    db.close()


def test_stored_vectors_of_a_different_dimension(world):
    world["cfg"].memory.embedding_dim = 1024
    _memory_db(world["home"], [b"\0" * 4096, b"\0" * 1536, None])
    f = _run(world)["embedding_coverage"]
    assert f["status"] == dp.PROBLEM
    table = f["evidence"]["tables"]["episodic_memories"]
    assert {k: table[k] for k in ("rows", "without_embedding", "wrong_dimension")} == {
        "rows": 3,
        "without_embedding": 1,
        "wrong_dimension": 1,
    }
    assert sorted(table["stored_dimensions"]) == [384, 1024]
    assert "Nothing here deletes" in f["fix"]["steps"][0]


def test_rows_without_embeddings_are_a_warning(world):
    _memory_db(world["home"], [None])
    assert _run(world)["embedding_coverage"]["status"] == dp.WARN


def test_rows_still_in_the_write_ahead_log_are_counted(world):
    # The gateway keeps memory.db in WAL mode: a committed row that has not been
    # checkpointed lives only in memory.db-wal while the writer stays open.
    world["cfg"].memory.embedding_dim = 1024
    _memory_db(world["home"], [b"\0" * 4096])
    writer = sqlite3.connect(world["home"] / "memory.db")
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO episodic_memories VALUES ('late', 't', ?, 0)", (b"\0" * 1536,))
        writer.commit()
        assert (world["home"] / "memory.db-wal").stat().st_size > 0
        f = _run(world)["embedding_coverage"]
    finally:
        writer.close()
    table = f["evidence"]["tables"]["episodic_memories"]
    assert (table["rows"], table["wrong_dimension"]) == (2, 1)
    assert f["status"] == dp.PROBLEM


def _closed_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def test_remote_crew_that_does_not_answer(world):
    port = _closed_port()
    instances = {"instances": [{"id": "r1", "name": "lab box", "local_port": port}]}
    (world["home"] / "instances.json").write_text(json.dumps(instances))
    f = _run(world)["remote_crew_unreachable"]
    assert f["status"] == dp.PROBLEM
    assert f["evidence"]["unreachable"] == [{"name": "lab box", "local_port": port}]
    assert "Remote Crew" in f["fix"]["steps"][0]


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
def test_remote_crew_probe_reads_every_encoding_the_registry_accepts(world, encoding):
    # A BOM or UTF-16 file (PowerShell 5.1's default) must not make the check "could not run".
    port = _closed_port()
    instances = {"instances": [{"id": "r1", "name": "lab box", "local_port": port}]}
    (world["home"] / "instances.json").write_bytes(json.dumps(instances).encode(encoding))
    f = _run(world)["remote_crew_unreachable"]
    assert f["status"] == dp.PROBLEM
    assert f["evidence"]["unreachable"] == [{"name": "lab box", "local_port": port}]


def test_remote_crew_file_no_encoding_decodes_is_not_ok(world):
    (world["home"] / "instances.json").write_bytes(b"\xff\xfe\x00\xd8garbage")
    assert _run(world)["remote_crew_unreachable"]["status"] != dp.OK


def test_turn_running_for_half_an_hour(world):
    world["app"]["state"]._slots = {
        "chat-1": _Slot("Release notes", True),
        "chat-2": _Slot("x", False),
    }
    started = _now_ms() - 30 * 60 * 1000
    world["units"].append(_unit("dashboard:chat-1", [("turn/started", started, {"turn": 4})]))
    f = _run(world)["long_running_slot"]
    assert f["status"] == dp.PROBLEM
    assert f["evidence"]["sessions"] == [
        {"session": "Release notes", "key": "chat-1", "minutes": 30}
    ]
    assert any("private window" in s for s in f["fix"]["steps"])


def test_a_finished_turn_is_not_long_running(world):
    world["app"]["state"]._slots = {"chat-1": _Slot("t", True)}
    old = _now_ms() - 30 * 60 * 1000
    world["units"].append(
        _unit(
            "dashboard:chat-1",
            [
                ("turn/started", old, {"turn": 1}),
                ("turn/completed", old + 1, {"turn": 1}),
                ("turn/started", _now_ms(), {"turn": 2}),
            ],
        )
    )
    assert _run(world)["long_running_slot"]["status"] == dp.OK


def test_recent_tool_failures_grouped_by_tool(world):
    now = _now_ms()
    entries = [
        (
            "tool/completed",
            now - i,
            {"name": "tool_search", "server": "builder", "status": "completed", "is_error": True},
        )
        for i in range(3)
    ]
    entries.append(("tool/completed", now, {"name": "read", "server": "", "status": "completed"}))
    entries.append(("turn/refused", now, {"reason": "not_authorized"}))
    entries.append(("tool/completed", now - 30 * HOUR_MS, {"name": "old", "is_error": True}))
    world["units"].append(_unit("dashboard:chat-1", entries))
    f = _run(world)["recent_tool_failures"]
    assert f["status"] == dp.PROBLEM
    assert f["evidence"]["groups"] == [
        {"kind": "tool", "what": "builder/tool_search", "outcome": "completed", "count": 3},
        {"kind": "turn_refused", "what": "", "outcome": "not_authorized", "count": 1},
    ]


def test_used_up_plan_and_unreadable_balance(world, monkeypatch):
    from kiro_crew.dashboard.handlers import sessions

    monkeypatch.setattr(
        sessions,
        "_usage_cache",
        {
            "available": True,
            "percentage": 100.0,
            "credits_used": 50.0,
            "credits_plan": 50.0,
            "credits_overage": 0,
            "email": "someone@example.com",
        },
    )
    f = _run(world)["usage_limit"]
    assert f["status"] == dp.PROBLEM
    assert "email" not in f["evidence"]
    monkeypatch.setattr(sessions, "_usage_cache", {"available": False, "reason": "signed_out"})
    f = _run(world)["usage_limit"]
    assert f["status"] == dp.WARN
    assert f["evidence"]["reason"] == "signed_out"


@pytest.mark.parametrize(
    "percent, resets_in, extra, status",
    [
        (100.0, 3600, {}, dp.PROBLEM),
        (100.0, 3600, {"add_on_credits": {"left": 5.0, "total": 10.0}}, dp.WARN),
        (100.0, -60, {}, dp.OK),  # its reset passed: a new window
        (40.0, 3600, {}, dp.OK),
    ],
)
def test_a_spent_usage_window_is_not_reported_as_usage_left(
    world, monkeypatch, percent, resets_in, extra, status
):
    from kiro_crew.dashboard.handlers import sessions

    window = {"name": "5-hour limit", "percent": percent, "resets_at": time.time() + resets_in}
    monkeypatch.setattr(sessions, "_usage_cache", {"windows": [window], **extra})
    f = _run(world)["usage_limit"]
    assert f["status"] == status
    assert f["evidence"]["windows"] == [window]
    assert ("5-hour limit" in f["summary"]) is (status != dp.OK)


# --------------------------------------------------------------------------- #
# Safety and bounds
# --------------------------------------------------------------------------- #


def _seed_every_problem(world: dict[str, Any], tmp_path: Path) -> None:
    world["cfg"].dashboard.model_picker_hidden_models = ["fable-1"]
    world["cfg"].agent.model = "model-x"
    world["app"]["state"].start_time = time.time() - 600
    spec = {
        "name": "team-helper",
        "model": "model-y",
        "mcpServers": {
            "team": {
                "command": str(tmp_path / "gone" / "server"),
                "env": {"API_TOKEN": str(tmp_path / "gone" / SECRET)},
            }
        },
    }
    (world["agents"] / "team-helper.json").write_text(json.dumps(spec))
    _write_crons(
        world["home"],
        [
            {
                "id": "j1",
                "name": "digest",
                "last_status": "error",
                "last_error": f"key {SECRET} rejected",
            }
        ],
    )
    _memory_db(world["home"], [b"\0" * 8])
    world["app"]["kiro_prerequisite_service"] = _Service(_Status(authenticated=False))


def test_no_finding_carries_a_secret(world, tmp_path):
    _seed_every_problem(world, tmp_path)
    findings = dp.run_probes(world["app"], "fable")
    text = json.dumps(findings)
    assert SECRET not in text
    assert "mcpServers" not in text
    assert sum(f["status"] == dp.PROBLEM for f in findings) >= 6


def test_findings_stay_bounded(world):
    world["cfg"].dashboard.model_picker_hidden_models = [f"m-{i}" * 40 for i in range(50)]
    f = _run(world)["hidden_models"]
    assert len(f["evidence"]["hidden"]) == dp._LIST_MAX
    assert all(len(m) <= dp._TEXT_MAX for m in f["evidence"]["hidden"])


def test_a_slow_or_failing_probe_reports_unknown(world, monkeypatch):
    release = threading.Event()
    finished = threading.Event()

    def slow(ctx):
        try:
            assert release.wait(5), "slow probe was not released"
            return dp.finding("slow", dp.OK, "late")
        finally:
            finished.set()

    def broken(ctx):
        raise RuntimeError("boom " + SECRET)

    monkeypatch.setattr(dp, "PROBES", (("slow", slow), ("broken", broken)))
    try:
        findings = _by_id(dp.run_probes(world["app"], timeout=0.2, total=1.0))
    finally:
        release.set()
        assert finished.wait(5), "slow probe did not finish"
    # A run that waited for the slow probe would carry its OK finding.
    assert findings["slow"]["status"] == dp.UNKNOWN
    assert findings["broken"]["status"] == dp.UNKNOWN
    assert SECRET not in json.dumps(findings)


def _snapshot(*roots: Path) -> dict[str, tuple[int, int]]:
    out = {}
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            for name in dirnames + filenames:
                p = Path(dirpath) / name
                st = p.lstat()
                out[str(p)] = (st.st_mtime_ns, st.st_size)
    return out


def test_no_probe_writes_to_disk(world, tmp_path):
    _seed_every_problem(world, tmp_path)
    # Pin every entry's mtime so a probe that rewrites one moves it. Where
    # utime cannot act on a link itself (Windows), links are left as they are:
    # following one would stamp its target instead, which is already covered.
    no_follow = os.utime in os.supports_follow_symlinks
    for filename in _snapshot(tmp_path):
        if no_follow:
            os.utime(filename, ns=(1_000_000_000, 1_000_000_000), follow_symlinks=False)
        elif not os.path.islink(filename):
            os.utime(filename, ns=(1_000_000_000, 1_000_000_000))
    before = _snapshot(tmp_path)
    findings = dp.run_probes(world["app"], "fable")
    assert sum(f["status"] == dp.PROBLEM for f in findings) >= 6
    assert _snapshot(tmp_path) == before


def test_diagnose_settings_carries_the_findings(world, monkeypatch):
    from kiro_crew import context
    from kiro_crew.dashboard import change_cards as cards

    class _Mem:
        def read_history_entries(self, since=None):
            return []

    monkeypatch.setattr(
        context.ContextBuilder, "get_memory_for", staticmethod(lambda *a, **k: _Mem())
    )
    world["cfg"].dashboard.model_picker_hidden_models = ["fable-1"]
    result = cards.diagnose_settings("fable", world["app"])
    assert result["findings"][0]["id"] == "hidden_models"
    assert result["findings"][0]["status"] == dp.PROBLEM


def test_an_older_unit_left_open_by_a_crash_does_not_age_the_running_turn(world):
    world["app"]["state"]._slots = {"chat-1": _Slot("t", True)}
    # Newest first: the current unit, then an older one a crash left open.
    world["units"].append(_unit("dashboard:chat-1", [("turn/started", _now_ms(), {"turn": 2})]))
    old = _now_ms() - 30 * 60 * 1000
    world["units"].append(_unit("dashboard:chat-1", [("turn/started", old, {"turn": 1})]))
    assert _run(world)["long_running_slot"]["status"] == dp.OK


def test_a_model_pin_is_resolved_for_the_configured_backend(world, monkeypatch):
    from kiro_crew.agent_sdk.drivers import acp as acp_driver

    seen: list[str] = []

    def fake(preferred, advertised, *, backend=""):
        seen.append(backend)
        return preferred

    world["cfg"].agent.model = "model-x"
    world["cfg"].agent.acp_backend = "codex"
    monkeypatch.setattr(acp_driver, "resolve_usable_model", fake)
    assert _run(world)["model_pin_unavailable"]["status"] == dp.OK
    assert seen and set(seen) == {"codex"}


# Neutral ids: the registry knows none of them.
_PAIR_ROWS = ["pairtest-model-7[low]", "pairtest-model-7[max]"]


def _lists(monkeypatch, by_backend: dict[str, list[str]]) -> None:
    """Serve each harness's cached advertised list by its registry namespace."""
    from kiro_crew import model_registry
    from kiro_crew.agent_sdk.backends import model_registry_namespace

    lists = {model_registry_namespace(b): rows for b, rows in by_backend.items()}
    assert len(lists) == len(by_backend), "each harness here needs its own namespace"
    monkeypatch.setattr(model_registry, "advertised_models", lambda ns: list(lists.get(ns, [])))


def _bot(
    world: dict[str, Any], model: str, harness: str = "codex", member_id: str = "mem-reviewer"
) -> None:
    """A crew row named ``reviewer``; a Bot carries a member id, other crew rows none."""
    from kiro_crew.config.loader import KiroCrewAgentConfig

    world["cfg"].agents["reviewer"] = KiroCrewAgentConfig(
        member_id=member_id, kiro_agent="kirocrew", acp_backend=harness, model=model
    )


@pytest.mark.parametrize(
    "pin",
    [
        pytest.param("pairtest-model-7[max]", id="advertised-row"),
        pytest.param("pairtest-model-7", id="bare-model-of-a-pair-row"),
    ],
)
def test_a_bot_pin_its_own_harness_serves_is_ok(world, monkeypatch, pin):
    _lists(monkeypatch, {"kas": ["model-a", "auto"], "codex": _PAIR_ROWS})
    _bot(world, pin)

    f = _run(world)["model_pin_unavailable"]

    assert f["status"] == dp.OK, f
    assert "fix" not in f


def test_a_bot_pin_its_own_harness_does_not_serve_is_a_problem(world, monkeypatch):
    _lists(monkeypatch, {"kas": ["model-a", "auto"], "codex": _PAIR_ROWS})
    _bot(world, "pairtest-model-9")

    f = _run(world)["model_pin_unavailable"]

    assert f["status"] == dp.PROBLEM
    assert f["evidence"]["pins"] == [
        {"holder": "reviewer", "kind": "member", "model": "pairtest-model-9"}
    ]
    assert f["fix"] == {
        "card": {
            "kind": "crewmate.update",
            "params": {"name": "reviewer", "fields": {"model": "auto"}},
        }
    }


def test_an_unpinned_bot_is_judged_on_the_bot_route(world, monkeypatch):
    world["cfg"].agent.acp_backend = "codex"
    world["cfg"].agent.member_acp_backend = "kas"
    _lists(monkeypatch, {"kas": ["model-a", "auto"], "codex": _PAIR_ROWS})
    _bot(world, "model-a", harness="")

    assert _run(world)["model_pin_unavailable"]["status"] == dp.OK


def test_a_bot_pin_with_no_list_for_its_harness_is_skipped(world, monkeypatch):
    _lists(monkeypatch, {"kas": ["model-a", "auto"], "codex": []})
    _bot(world, "pairtest-model-9")

    f = _run(world)["model_pin_unavailable"]

    assert f["status"] == dp.OK
    assert "1 pin(s) on a Bot's or crew's own harness could not be checked" in f["summary"], f


def test_a_bot_pinned_to_a_harness_that_cannot_start_is_skipped(world, monkeypatch):
    from kiro_crew import crewmate_harness

    def _cannot_start(config, crew, acp_backend, *, for_workers=False):
        raise crewmate_harness.CrewmateHarnessUnavailable(crew, "codex")

    _lists(monkeypatch, {"kas": ["model-a", "auto"], "codex": _PAIR_ROWS})
    monkeypatch.setattr(crewmate_harness, "pinned_entitlement_backend", _cannot_start)
    _bot(world, "pairtest-model-9")

    f = _run(world)["model_pin_unavailable"]

    assert f["status"] == dp.OK
    assert "1 pin(s) on a Bot's or crew's own harness could not be checked" in f["summary"], f


@pytest.mark.parametrize(
    ("pin", "status"),
    [
        pytest.param("pairtest-model-9", dp.PROBLEM, id="bot-pin-unserved"),
        pytest.param("pairtest-model-7", dp.OK, id="bot-pin-served"),
    ],
)
def test_no_default_list_neither_hides_nor_invents_a_bot_verdict(world, monkeypatch, pin, status):
    _lists(monkeypatch, {"kas": [], "codex": _PAIR_ROWS})
    _bot(world, pin)

    f = _run(world)["model_pin_unavailable"]

    assert f["status"] == status
    if status == dp.PROBLEM:
        # The count is of the list that judged the pin, the Bot harness's.
        assert f["evidence"]["available_count"] == len(_PAIR_ROWS)


def test_no_default_list_says_which_pins_went_unchecked(world, monkeypatch):
    _lists(monkeypatch, {"kas": [], "codex": _PAIR_ROWS})
    world["cfg"].agent.model = "model-a"
    _bot(world, "pairtest-model-7")

    f = _run(world)["model_pin_unavailable"]

    assert f["status"] == dp.UNKNOWN
    assert f["summary"].startswith(
        "1 pinned model(s) checked are ones this account can run; 1 other"
    ), f


@pytest.mark.parametrize(
    ("pin", "status"),
    [
        pytest.param("pairtest-model-7[max]", dp.OK, id="default-harness-row"),
        pytest.param("model-a", dp.PROBLEM, id="member-route-only-row"),
    ],
)
def test_a_crew_row_with_no_member_id_is_judged_on_the_default_harness(
    world, monkeypatch, pin, status
):
    # Its chats start on agent.acp_backend, not on the Bot route.
    world["cfg"].agent.acp_backend = "codex"
    world["cfg"].agent.member_acp_backend = "kas"
    _lists(monkeypatch, {"kas": ["model-a", "auto"], "codex": _PAIR_ROWS})
    _bot(world, pin, harness="", member_id="")

    assert _run(world)["model_pin_unavailable"]["status"] == status


def test_an_unchecked_crew_row_on_the_default_harness_is_not_counted_as_a_bot_pin(
    world, monkeypatch
):
    from kiro_crew.config.loader import KiroCrewAgentConfig

    _lists(monkeypatch, {"kas": [], "codex": _PAIR_ROWS})
    _bot(world, "pairtest-model-7")
    world["cfg"].agents["plain"] = KiroCrewAgentConfig(kiro_agent="kirocrew", model="whatever-x")

    f = _run(world)["model_pin_unavailable"]

    assert f["status"] == dp.UNKNOWN, f
    assert "1 other pin(s) cannot be checked" in f["summary"], f

"""An MCP server declared only in the default agent spec outlives a missing program.

``kirocrew.json`` is the only copy of such a server, so a rebuild that cannot
find its program keeps it muted (``x-kirocrew-missing``) with its
args/env/disabledTools, records the drop, and mounts it again once the program
is back.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
from mcp_merge_helpers import bundled_defaults, mcp_merge_env

from kiro_crew import mcp_dropped_servers
from kiro_crew.acp.mcp_prune import spec_dropped_servers
from kiro_crew.agent import ensure_agent_materialized, install_agent
from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION
from kiro_crew.mcp_cleanup import mcp_entry_is_muted
from kiro_crew.mcp_provenance import COPIED_KEY, SOURCE_KEY

#: Spelled out, not imported, so this file also collects on a tree without the fix.
MISSING_KEY = "x-kirocrew-missing"

_NAMES = ("notes", "tickets", "wiki")
_REAL_WHICH = shutil.which


def _which(command, **kw):
    # mcp_merge_helpers names Kiro Crew's own servers by a path no host need have.
    return command if command == "/usr/bin/kirocrew" else _REAL_WHICH(command, **kw)


@pytest.fixture(autouse=True)
def _pinned_kiro_cli_version(_floor_monkeypatch):
    _floor_monkeypatch.setattr(
        "kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: SPEC_PERMISSIONS_MIN_VERSION
    )


def _entry(name, *, off=False):
    entry = {
        "command": "agent-only-test-mcp",
        "args": ["--vault", name],
        "env": {"NOTES_REGION": name},
        "disabledTools": [f"delete_{name}"],
    }
    if off:
        entry["disabled"] = True
    return entry


def _put_program(bin_dir: Path) -> None:
    program = bin_dir / ("agent-only-test-mcp" + (".bat" if os.name == "nt" else ""))
    program.write_text("#!/bin/sh\nexit 0\n")
    program.chmod(0o755)


def _servers(spec: Path) -> dict:
    return json.loads(spec.read_text(encoding="utf-8"))["mcpServers"]


def _kept(spec: Path, names, *, muted_too=False):
    servers = _servers(spec)
    return {
        n: {
            "args": servers[n].get("args"),
            "region": servers[n].get("env", {}).get("NOTES_REGION"),
            "disabledTools": servers[n].get("disabledTools"),
        }
        for n in names
        if n in servers and (muted_too or not mcp_entry_is_muted(servers[n]))
    }


def _wanted(names):
    return {
        n: {"args": ["--vault", n], "region": n, "disabledTools": [f"delete_{n}"]} for n in names
    }


def _run_gap(tmp_path, monkeypatch, names, where, *, gaps=1, off=False):
    """Mount *names*, take their program away for *gaps* rebuilds, then put it back.

    Returns ``(during, after, spec_during)``: what the spec kept (muted entries
    included) during the gap, what runs once the program is back, and the raw
    entries the last gap pass wrote.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    _put_program(bin_dir)
    declared = {n: _entry(n, off=off) for n in names}
    with mcp_merge_env(
        tmp_path,
        bundled_defaults(tmp_path),
        cc_servers={},
        kiro_servers=declared if where == "kiro-global" else {},
        which_side_effect=_which,
    ) as kiro_global:
        spec = install_agent()
        if where == "agent-spec":
            cfg = json.loads(spec.read_text(encoding="utf-8"))
            cfg["mcpServers"].update(declared)
            spec.write_text(json.dumps(cfg), encoding="utf-8")
        install_agent()
        assert _kept(spec, names, muted_too=off) == _wanted(names)

        for p in bin_dir.iterdir():
            p.unlink()
        for gap in range(gaps):
            # An unrelated edit triggers the rebuild while the program is away.
            edited = json.loads(kiro_global.read_text(encoding="utf-8"))
            edited["mcpServers"][f"unrelated{gap}"] = {"url": "https://example.invalid/mcp"}
            kiro_global.write_text(json.dumps(edited), encoding="utf-8")
            assert ensure_agent_materialized("kirocrew")
            if not off:
                # Still a drop every pass: the MCP page keeps its "not found" note.
                assert set(names) <= set(mcp_dropped_servers.load_dropped())
        during = _kept(spec, names, muted_too=True)
        spec_during = {n: e for n, e in _servers(spec).items() if n in names}
        dropped_in_session = {s.name for s in spec_dropped_servers("kirocrew", _spec_json(spec))}
        if not off:
            assert set(names) <= dropped_in_session
        else:
            assert not set(names) & dropped_in_session

        _put_program(bin_dir)
        for _ in range(3):
            assert ensure_agent_materialized("kirocrew")
        after = _kept(spec, names, muted_too=off)
        after_raw = {n: e for n, e in _servers(spec).items() if n in names}
        assert not set(names) & set(mcp_dropped_servers.load_dropped())
    return during, after, spec_during, after_raw


def _spec_json(spec: Path) -> dict:
    return json.loads(spec.read_text(encoding="utf-8"))


@pytest.mark.parametrize("count", [1, 3])
@pytest.mark.parametrize("gaps", [1, 2])
def test_an_agent_only_server_comes_back_with_its_program(tmp_path, monkeypatch, count, gaps):
    names = _NAMES[:count]
    during, after, spec_during, after_raw = _run_gap(
        tmp_path, monkeypatch, names, "agent-spec", gaps=gaps
    )
    assert during == _wanted(names)
    assert all(
        e.get("disabled") is True and e.get(MISSING_KEY) is True for e in spec_during.values()
    )
    assert after == _wanted(names)
    assert not any(MISSING_KEY in e or "disabled" in e for e in after_raw.values())


def test_an_agent_only_server_the_user_switched_off_stays_off(tmp_path, monkeypatch):
    during, after, spec_during, after_raw = _run_gap(
        tmp_path, monkeypatch, _NAMES[:1], "agent-spec", off=True
    )
    assert during == after == _wanted(_NAMES[:1])
    # The user's own mute gains no record, so the program's return never lifts it.
    assert not any(MISSING_KEY in e for e in spec_during.values())
    assert all(e.get("disabled") is True and MISSING_KEY not in e for e in after_raw.values())


def test_control_a_kiro_global_server_comes_back(tmp_path, monkeypatch):
    _during, after, _spec, _raw = _run_gap(tmp_path, monkeypatch, _NAMES[:1], "kiro-global")
    assert after == _wanted(_NAMES[:1])


@pytest.mark.parametrize(
    ("entry", "scope_owned", "managed", "kept"),
    [
        ({"command": "x"}, False, False, True),
        ({"command": "x"}, True, False, False),
        ({"command": "x"}, False, True, False),
        ({"command": "x", COPIED_KEY: True}, False, False, False),
        ({"command": "x", SOURCE_KEY: "app:x"}, False, False, False),
    ],
)
def test_only_the_spec_s_own_declaration_is_kept(entry, scope_owned, managed, kept):
    from kiro_crew.mcp_rebuild_mutes import keeps_declaration

    assert keeps_declaration(entry, scope_owned=scope_owned, managed=managed) is kept


_MISSING = {"command": "gone", "args": ["-v"], "disabled": True, MISSING_KEY: True}


def test_the_dashboard_switches_read_the_missing_mute_as_not_the_user_s():
    from kiro_crew.agent_materialization.mcp_sources import entry_as_enabled
    from kiro_crew.dashboard.handlers.mcp_agent_sync import _mark_agent_entries_disabled

    # Switched on while the program is still missing: the mute stays for the rebuild.
    assert entry_as_enabled("srv", dict(_MISSING)) == _MISSING
    cfg = {"mcpServers": {"srv": dict(_MISSING)}}
    # Switched off by the user: the mute is theirs, so the record goes.
    assert _mark_agent_entries_disabled(cfg, ("srv",)) is True
    assert cfg["mcpServers"]["srv"] == {"command": "gone", "args": ["-v"], "disabled": True}


def test_the_session_report_does_not_call_a_missing_program_switched_off():
    from kiro_crew.acp.mcp_session_report import McpSessionReport

    report = McpSessionReport()
    report.record_switched_off(
        {"mcpServers": {"srv": dict(_MISSING), "off": {"command": "x", "disabled": True}}}
    )
    assert list(report.switched_off) == ["off"]


def test_the_mcp_page_lists_a_missing_program_row_as_declared(tmp_path, monkeypatch):
    from kiro_crew.mcp_discovery import list_servers

    agent_dir = tmp_path / "agents"
    agent_dir.mkdir()
    (agent_dir / "defaults.json").write_text(json.dumps({"mcpServers": {"srv": _MISSING}}))
    mcp_json = tmp_path / "mcp.json"
    mcp_json.write_text(json.dumps({"mcpServers": {}}))
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr("kiro_crew.mcp_discovery._MCP_JSON_PATHS", (mcp_json,))
    monkeypatch.setattr("kiro_crew.mcp_discovery.Path.home", lambda: tmp_path)
    rows = [s for s in list_servers() if s.name == "srv"]
    # Listed on, so ``_annotate_agent_drops`` puts the "not found" note on it.
    assert len(rows) == 1 and not rows[0].disabled


def _scenario(tmp_path, kiro_servers, agent_servers):
    """Install with *agent_servers* written into the spec; returns (bin, spec, global)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("agent-only-test-mcp", "other-cmd"):
        _put_named(bin_dir, name)
    env = mcp_merge_env(
        tmp_path,
        bundled_defaults(tmp_path),
        cc_servers={},
        kiro_servers=kiro_servers,
        which_side_effect=_which,
    )
    kiro_global = env.__enter__()
    spec = install_agent()
    cfg = json.loads(spec.read_text(encoding="utf-8"))
    cfg["mcpServers"].update(agent_servers)
    spec.write_text(json.dumps(cfg), encoding="utf-8")
    install_agent()
    return env, bin_dir, spec, kiro_global


def _exe(bin_dir: Path, name: str) -> Path:
    return bin_dir / (name + (".bat" if os.name == "nt" else ""))


def _put_named(bin_dir: Path, name: str) -> None:
    program = _exe(bin_dir, name)
    program.write_text("#!/bin/sh\nexit 0\n")
    program.chmod(0o755)


def _rebuild_after_edit(kiro_global: Path, tag: str) -> None:
    edited = json.loads(kiro_global.read_text(encoding="utf-8"))
    edited["mcpServers"][tag] = {"url": "https://example.invalid/mcp"}
    kiro_global.write_text(json.dumps(edited), encoding="utf-8")
    assert ensure_agent_materialized("kirocrew")


def test_a_same_alias_global_server_does_not_take_the_agent_s_declaration(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    env, bin_dir, spec, kiro_global = _scenario(
        tmp_path, {"team/notes": {"command": "other-cmd"}}, {"team-notes": _entry("notes")}
    )
    try:
        _exe(bin_dir, "agent-only-test-mcp").unlink()
        _rebuild_after_edit(kiro_global, "u1")
        kept = _servers(spec)["team-notes"]
        assert kept["args"] == ["--vault", "notes"] and kept[MISSING_KEY] is True
    finally:
        env.__exit__(None, None, None)


def test_a_tool_settings_placeholder_does_not_lift_the_missing_mute(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    env, bin_dir, spec, kiro_global = _scenario(
        tmp_path, {"notes": {"disabledTools": ["x"]}}, {"notes": _entry("notes")}
    )
    try:
        cfg = json.loads(spec.read_text(encoding="utf-8"))
        cfg["allowedTools"] = [*cfg.get("allowedTools", []), "@notes"]
        spec.write_text(json.dumps(cfg), encoding="utf-8")
        _exe(bin_dir, "agent-only-test-mcp").unlink()
        _rebuild_after_edit(kiro_global, "u1")
        kept = _servers(spec)["notes"]
        assert kept.get("disabled") is True and kept.get(MISSING_KEY) is True
        # The user's grant outlives the gap: nothing re-adds it once the program is back.
        assert "@notes" in _spec_json(spec)["allowedTools"]
    finally:
        env.__exit__(None, None, None)


def test_a_program_reinstalled_elsewhere_reruns_the_rebuild(tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setenv("PATH", os.pathsep.join((str(tmp_path / "bin"), str(elsewhere))))
    env, bin_dir, spec, kiro_global = _scenario(tmp_path, {}, {"notes": _entry("notes")})
    try:
        _exe(bin_dir, "agent-only-test-mcp").unlink()
        _rebuild_after_edit(kiro_global, "u1")
        # The declared command is what the spawn-time check probes, not the old path.
        assert mcp_dropped_servers.load_dropped()["notes"]["command"] == "agent-only-test-mcp"
        _put_named(elsewhere, "agent-only-test-mcp")
        assert ensure_agent_materialized("kirocrew")  # no config edit: the record alone
        assert not mcp_entry_is_muted(_servers(spec)["notes"])
    finally:
        env.__exit__(None, None, None)


def test_a_false_record_does_not_lift_the_user_s_mute():
    from kiro_crew.mcp_rebuild_mutes import lift_missing_mute, mute_missing

    entry = {"command": "x", "disabled": True, MISSING_KEY: False}
    assert lift_missing_mute(entry) == entry
    assert mute_missing(entry) == entry


def test_a_url_written_over_a_missing_entry_lifts_the_mute():
    from kiro_crew.mcp_rebuild_mutes import lift_missing_mute

    assert lift_missing_mute({"url": "https://x.invalid", "disabled": True, MISSING_KEY: True}) == {
        "url": "https://x.invalid"
    }


def test_a_program_back_on_the_entry_s_own_path_reruns_the_rebuild(tmp_path, monkeypatch):
    own = tmp_path / "own"
    own.mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    entry = {**_entry("notes"), "env": {"NOTES_REGION": "notes", "PATH": str(own)}}
    env, bin_dir, spec, kiro_global = _scenario(tmp_path, {}, {"notes": entry})
    try:
        _put_named(own, "agent-only-test-mcp")
        _exe(bin_dir, "agent-only-test-mcp").unlink()
        install_agent()
        assert not mcp_entry_is_muted(_servers(spec)["notes"])
        _exe(own, "agent-only-test-mcp").unlink()
        _rebuild_after_edit(kiro_global, "u1")
        assert _servers(spec)["notes"].get(MISSING_KEY) is True
        _put_named(own, "agent-only-test-mcp")
        assert ensure_agent_materialized("kirocrew")  # no config edit: the record alone
        assert not mcp_entry_is_muted(_servers(spec)["notes"])
    finally:
        env.__exit__(None, None, None)


def test_a_kept_collision_sibling_is_recorded_under_its_own_name(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    env, bin_dir, spec, kiro_global = _scenario(
        tmp_path,
        {},
        {"team-notes": {"command": "other-cmd"}, "team/notes": _entry("notes")},
    )
    try:
        _exe(bin_dir, "agent-only-test-mcp").unlink()
        _rebuild_after_edit(kiro_global, "u1")
        servers = _servers(spec)
        kept = [k for k, e in servers.items() if e.get(MISSING_KEY) is True]
        assert len(kept) == 1 and kept[0] != "team-notes"
        assert not mcp_entry_is_muted(servers["team-notes"])
        assert set(mcp_dropped_servers.load_dropped()) == set(kept)
    finally:
        env.__exit__(None, None, None)


def test_a_dropped_scope_server_keeps_its_own_drop_record(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    env, bin_dir, spec, kiro_global = _scenario(
        tmp_path, {"team/notes": {"command": "other-cmd"}}, {"team-notes": _entry("notes")}
    )
    try:
        _exe(bin_dir, "agent-only-test-mcp").unlink()
        _exe(bin_dir, "other-cmd").unlink()
        _rebuild_after_edit(kiro_global, "u1")
        dropped = mcp_dropped_servers.load_dropped()
        # Each keeps its own command: the scope's never overwrites the agent's.
        assert Path(dropped["team-notes"]["command"]).name.startswith("agent-only-test-mcp")
        assert dropped["team/notes"]["command"] == "other-cmd"
    finally:
        env.__exit__(None, None, None)


def test_a_relocated_program_remounts_beside_a_same_alias_global(tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setenv("PATH", os.pathsep.join((str(tmp_path / "bin"), str(elsewhere))))
    env, bin_dir, spec, kiro_global = _scenario(tmp_path, {}, {"team-notes": _entry("notes")})
    try:
        # The global gains a same-alias server only after the agent's entry is recorded.
        edited = json.loads(kiro_global.read_text(encoding="utf-8"))
        edited["mcpServers"]["team/notes"] = {"command": "other-cmd"}
        kiro_global.write_text(json.dumps(edited), encoding="utf-8")
        assert ensure_agent_materialized("kirocrew")
        _exe(bin_dir, "agent-only-test-mcp").unlink()
        _rebuild_after_edit(kiro_global, "u1")
        assert _servers(spec)["team-notes"].get(MISSING_KEY) is True
        _put_named(elsewhere, "agent-only-test-mcp")
        assert ensure_agent_materialized("kirocrew")
        back = _servers(spec)["team-notes"]
        assert not mcp_entry_is_muted(back) and back["args"] == ["--vault", "notes"]
        assert "team-notes" not in mcp_dropped_servers.load_dropped()
    finally:
        env.__exit__(None, None, None)


def test_a_user_disabled_sibling_does_not_hide_a_kept_entry_s_drop(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    env, bin_dir, spec, kiro_global = _scenario(
        tmp_path,
        {},
        {"team-notes": {"command": "other-cmd", "disabled": True}, "team/notes": _entry("notes")},
    )
    try:
        _exe(bin_dir, "agent-only-test-mcp").unlink()
        _rebuild_after_edit(kiro_global, "u1")
        kept = [k for k, e in _servers(spec).items() if e.get(MISSING_KEY) is True]
        assert len(kept) == 1
        assert set(mcp_dropped_servers.load_dropped()) == set(kept)
    finally:
        env.__exit__(None, None, None)


def test_a_switched_off_same_alias_global_does_not_hide_the_kept_drop(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    env, bin_dir, spec, kiro_global = _scenario(
        tmp_path,
        {"team/notes": {"command": "other-cmd", "disabled": True}},
        {"team-notes": _entry("notes")},
    )
    try:
        _exe(bin_dir, "agent-only-test-mcp").unlink()
        _rebuild_after_edit(kiro_global, "u1")
        assert _servers(spec)["team-notes"].get(MISSING_KEY) is True
        assert "team-notes" in mcp_dropped_servers.load_dropped()
    finally:
        env.__exit__(None, None, None)


def test_a_program_back_at_its_old_path_off_the_gateway_path_reruns_the_rebuild(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    env, bin_dir, spec, kiro_global = _scenario(tmp_path, {}, {"notes": _entry("notes")})
    try:
        old = _exe(bin_dir, "agent-only-test-mcp")
        old.unlink()
        _rebuild_after_edit(kiro_global, "u1")
        assert _servers(spec)["notes"].get(MISSING_KEY) is True
        # The program's directory leaves the gateway's PATH; the program returns there.
        monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
        _put_named(bin_dir, "agent-only-test-mcp")
        assert ensure_agent_materialized("kirocrew")
        assert not mcp_entry_is_muted(_servers(spec)["notes"])
    finally:
        env.__exit__(None, None, None)


def test_a_non_boolean_user_mute_is_written_as_true():
    from kiro_crew.mcp_rebuild_mutes import mute_missing

    assert mute_missing({"command": "x", "disabled": "false"}) == {"command": "x", "disabled": True}


def test_the_mcp_page_keeps_a_hand_edited_mute_off(tmp_path, monkeypatch):
    from kiro_crew.mcp_discovery import list_servers

    agent_dir = tmp_path / "agents"
    agent_dir.mkdir()
    edited = {**_MISSING, "disabled": "true"}
    (agent_dir / "defaults.json").write_text(json.dumps({"mcpServers": {"srv": edited}}))
    mcp_json = tmp_path / "mcp.json"
    mcp_json.write_text(json.dumps({"mcpServers": {}}))
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr("kiro_crew.mcp_discovery._MCP_JSON_PATHS", (mcp_json,))
    monkeypatch.setattr("kiro_crew.mcp_discovery.Path.home", lambda: tmp_path)
    assert not [s for s in list_servers() if s.name == "srv" and not s.disabled]


def test_a_kept_collision_sibling_keeps_its_mount_ref(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    env, bin_dir, spec, kiro_global = _scenario(
        tmp_path,
        {},
        {"team-notes": {"command": "other-cmd"}, "npm:@team/notes": _entry("notes")},
    )
    try:
        live = _servers(spec)
        mounted = next(k for k, e in live.items() if e.get("args") == ["--vault", "notes"])
        cfg = _spec_json(spec)
        cfg["tools"] = [*cfg["tools"], f"@{mounted}"]
        spec.write_text(json.dumps(cfg), encoding="utf-8")
        _exe(bin_dir, "agent-only-test-mcp").unlink()
        _rebuild_after_edit(kiro_global, "u1")
        kept = [k for k, e in _servers(spec).items() if e.get(MISSING_KEY) is True]
        assert len(kept) == 1
        assert f"@{kept[0]}" in _spec_json(spec)["tools"]
    finally:
        env.__exit__(None, None, None)


def test_scope_declares_reads_the_exact_key_only():
    from kiro_crew.mcp_rebuild_mutes import scope_declares

    scopes = (("kiro-global", {"team/notes": {"command": "notes-mcp"}}),)
    assert scope_declares("team/notes", scopes)
    # A same-alias server under another key is a collision sibling, not the owner.
    assert not scope_declares("team-notes", scopes)


def test_a_user_disabled_kept_server_loses_its_unvouched_grant(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    env, bin_dir, spec, kiro_global = _scenario(tmp_path, {}, {"notes": _entry("notes", off=True)})
    try:
        cfg = _spec_json(spec)
        cfg["allowedTools"] = [*cfg.get("allowedTools", []), "@notes"]
        spec.write_text(json.dumps(cfg), encoding="utf-8")
        _exe(bin_dir, "agent-only-test-mcp").unlink()
        _rebuild_after_edit(kiro_global, "u1")
        out = _spec_json(spec)
        assert out["mcpServers"]["notes"].get("disabled") is True
        # Unresolved and vouched by no source: the grant goes, as for a left-out server.
        assert "@notes" not in out["allowedTools"]
    finally:
        env.__exit__(None, None, None)


def test_a_user_disabled_kept_server_is_no_drop(tmp_path, monkeypatch, caplog):
    """The user turned it off, so a missing program is neither WARNed nor recorded."""
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    env, bin_dir, spec, kiro_global = _scenario(tmp_path, {}, {"notes": _entry("notes", off=True)})
    try:
        _exe(bin_dir, "agent-only-test-mcp").unlink()
        with caplog.at_level("WARNING"):
            _rebuild_after_edit(kiro_global, "u1")
        assert _servers(spec)["notes"].get("disabled") is True
        assert "notes" not in mcp_dropped_servers.load_dropped()
        assert not [r for r in caplog.records if "Dropping MCP server 'notes'" in r.getMessage()]
    finally:
        env.__exit__(None, None, None)


def test_a_missing_global_sharing_a_live_server_s_alias_leaves_it_mounted(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    env, bin_dir, spec, kiro_global = _scenario(
        tmp_path, {"kirocrew/core": {"command": "gone-cmd"}}, {}
    )
    try:
        _rebuild_after_edit(kiro_global, "u1")
        core = _servers(spec).get("kirocrew-core")
        assert core is not None and not mcp_entry_is_muted(core)
    finally:
        env.__exit__(None, None, None)


def test_a_user_disabled_kept_server_under_a_collision_suffix_loses_its_unvouched_grant(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    env, bin_dir, spec, kiro_global = _scenario(
        tmp_path, {}, {"team-notes": {"command": "other-cmd"}}
    )
    try:
        # The slashed entry lands while its program is already missing, so this
        # rebuild both keeps it unresolved and moves it to a collision key.
        _exe(bin_dir, "agent-only-test-mcp").unlink()
        cfg = _spec_json(spec)
        cfg["mcpServers"]["team/notes"] = _entry("notes", off=True)
        cfg["allowedTools"] = [*cfg.get("allowedTools", []), "@team/notes"]
        spec.write_text(json.dumps(cfg), encoding="utf-8")
        _rebuild_after_edit(kiro_global, "u1")
        out = _spec_json(spec)
        kept = [k for k, e in out["mcpServers"].items() if e.get("args") == ["--vault", "notes"]]
        assert len(kept) == 1 and kept[0] not in ("team-notes", "team/notes")
        assert out["mcpServers"][kept[0]].get("disabled") is True
        # Unresolved and vouched by no source: the grant goes, as on the plain key.
        assert not [r for r in out["allowedTools"] if r.startswith(f"@{kept[0]}")]
        assert "@team/notes" not in out["allowedTools"]
        assert not mcp_entry_is_muted(out["mcpServers"]["team-notes"])
    finally:
        env.__exit__(None, None, None)


def test_doctor_does_not_call_a_kept_entry_s_path_dead(tmp_path):
    from kiro_crew.doctor_deadpath import spec_dead_paths

    gone = str(tmp_path / "gone" / "notes-mcp")
    data = {"mcpServers": {"notes": {"command": gone, "disabled": True, MISSING_KEY: True}}}
    # The rebuild keeps this path on purpose, so the doctor's own walk skips it.
    assert spec_dead_paths(data, "kirocrew.json", skip_missing=True) == []
    assert spec_dead_paths(data, "kirocrew.json") != []


def test_doctor_does_not_repair_a_user_disabled_kept_entry_s_path(tmp_path):
    """The rebuild keeps it with its last path, so a repair can never clear it."""
    from kiro_crew.doctor_deadpath import check_dead_paths

    gone = str(tmp_path / "gone" / "notes-mcp")
    data = {"mcpServers": {"notes": {"command": gone, "disabled": True}}}
    (tmp_path / "kirocrew.json").write_text(json.dumps(data), encoding="utf-8")
    repairs: list[bool] = []
    report = check_dead_paths(agents_dir=tmp_path, repair=lambda: repairs.append(True))
    assert not repairs
    assert not report.managed_dead and not report.has_findings


def test_doctor_still_calls_a_user_disabled_server_s_path_dead(tmp_path):
    """A custom agent's switched-off server is no kept entry: its dead path shows."""
    from kiro_crew.doctor_deadpath import _walk_spec

    gone = str(tmp_path / "gone" / "script.js")
    spec = tmp_path / "custom.json"
    data = {"mcpServers": {"notes": {"command": "node", "args": [gone], "disabled": True}}}
    spec.write_text(json.dumps(data), encoding="utf-8")
    walked = _walk_spec(spec)
    assert walked is not None and [dp.path for dp in walked.dead] == [gone]

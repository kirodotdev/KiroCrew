"""A stdio server whose source moves its declared ``env.PATH`` runs the program found there.

``install_agent`` resolves a bare ``command`` against the server's own ``env.PATH``
first and writes the absolute result into the agent spec that sessions, Bots and
workers launch. On the NEXT rebuild the merge (``mcp_sources._merge_command_unit``)
keeps that resolved path whenever ``mcp_discovery._commands_diverged`` reads it as
the same program as the source's bare name. Editing the declared ``env.PATH`` (the
way a person points a server at a newer Node: ``.../node/v18/bin`` ->
``.../node/v22/bin``) changes which file that name resolves to, so the entry is
resolved again: a fresh install of the same source already runs the new file.

The install tests drive the real ``install_agent`` twice with real files and the
real ``shutil.which`` and read the command the agent spec holds. No process is
started and nothing waits on a clock.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from pathlib import Path

import pytest
from mcp_discovery_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _passthrough_sandbox,
    _stub_remote_probe_ssrf_vet,
)
from mcp_merge_helpers import bundled_defaults, mcp_merge_env

from conftest import host_abs
from kiro_crew import mcp_discovery, platform_compat
from kiro_crew.agent import install_agent
from kiro_crew.agent_materialization.mcp_sources import _merge_command_unit
from kiro_crew.env import spec_env_path
from kiro_crew.mcp_provenance import record_derived, recorded_source

_REAL_WHICH = shutil.which
_NAME = "kc-probe-mcp-srv"


def _program(path: Path) -> Path:
    """A runnable file at *path* (``.exe`` on Windows, where ``PATHEXT`` decides)."""
    if platform_compat.IS_WINDOWS:
        path = path.with_suffix(".exe")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    path.chmod(0o755)
    return path


def _versions(tmp_path: Path) -> tuple[Path, Path]:
    """The program in an old and a new version directory, both present."""
    old = _program(tmp_path / "nvm" / "v18" / "bin" / _NAME)
    new = _program(tmp_path / "nvm" / "v22" / "bin" / _NAME)
    return old, new


def _command_after(
    tmp_path: Path, monkeypatch, first: dict, second: dict, *, store: bool = False
) -> tuple[dict, dict, list]:
    """Rebuild from *first*, then from *second*; each entry, and what discovery flags."""
    cfg_dir = bundled_defaults(tmp_path)
    scope = "kirocrew_servers" if store else "kiro_servers"
    seeds = {"kiro_servers": {}, scope: {"node": first}}
    with mcp_merge_env(
        tmp_path, cfg_dir, cc_servers={}, which_side_effect=_REAL_WHICH, **seeds
    ) as kiro_mcp:
        written = install_agent()
        before = json.loads(written.read_text(encoding="utf-8"))["mcpServers"]["node"]
        target = tmp_path / "kirocrew_home" / "mcp.json" if store else kiro_mcp
        target.write_text(json.dumps({"mcpServers": {"node": second}}))
        install_agent()
        after = json.loads(written.read_text(encoding="utf-8"))["mcpServers"]["node"]
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.mcp_discovery.kiro_agents_dir", lambda: written.parent)
        monkeypatch.setattr("kiro_crew.mcp_discovery._MCP_JSON_PATHS", (kiro_mcp,))
        flagged = [s.name for s in mcp_discovery.discover_servers_to_sync()]
    return before, after, flagged


def test_a_moved_declared_path_reaches_the_new_program(tmp_path, monkeypatch) -> None:
    old, new = _versions(tmp_path)
    before, after, flagged = _command_after(
        tmp_path,
        monkeypatch,
        {"command": _NAME, "args": ["srv.js"], "env": {"PATH": str(old.parent)}},
        {"command": _NAME, "args": ["srv.js"], "env": {"PATH": str(new.parent)}},
    )
    assert flagged == []
    assert Path(before["command"]) == old
    # The env did move: the entry launches with the new PATH...
    assert after["env"]["PATH"].startswith(str(new.parent))
    # ...so it must launch the program that PATH names, not the old version's.
    assert (
        Path(after["command"]) == new
    ), f"agent spec still launches {after['command']} with PATH {after['env']['PATH'][:60]}..."


def test_the_same_source_twice_keeps_its_command(tmp_path, monkeypatch) -> None:
    """The control: an unchanged source keeps the resolved command it already has."""
    old, _ = _versions(tmp_path)
    spec = {"command": _NAME, "env": {"PATH": str(old.parent)}}
    before, after, flagged = _command_after(tmp_path, monkeypatch, spec, dict(spec))
    assert Path(before["command"]) == old
    assert Path(after["command"]) == old
    assert flagged == []


def test_a_moved_host_path_is_followed_as_install_resolves(tmp_path, monkeypatch) -> None:
    """Same declared PATH, another process PATH: the command follows it, as a fresh install would.

    Install resolves a bare command on the declared PATH plus this process's own PATH
    (``env.mcp_search_path``), and the entry's emitted PATH carries both, so a host
    PATH change alone re-resolves to the program the new host PATH names.
    """
    declared = tmp_path / "shims"
    declared.mkdir()
    old, new = _versions(tmp_path)
    spec = {"command": _NAME, "env": {"PATH": str(declared)}}
    cfg_dir = bundled_defaults(tmp_path)
    seeds = {"kiro_servers": {"node": spec}}
    with mcp_merge_env(
        tmp_path, cfg_dir, cc_servers={}, which_side_effect=_REAL_WHICH, **seeds
    ) as kiro_mcp:
        monkeypatch.setenv("PATH", str(old.parent))
        written = install_agent()
        before = json.loads(written.read_text(encoding="utf-8"))["mcpServers"]["node"]
        monkeypatch.setenv("PATH", str(new.parent))
        install_agent()
        after = json.loads(written.read_text(encoding="utf-8"))["mcpServers"]["node"]
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.mcp_discovery.kiro_agents_dir", lambda: written.parent)
        monkeypatch.setattr("kiro_crew.mcp_discovery._MCP_JSON_PATHS", (kiro_mcp,))
        flagged = [s.name for s in mcp_discovery.discover_servers_to_sync()]
    assert Path(before["command"]) == old
    assert Path(after["command"]) == new
    assert str(new.parent) in after["env"]["PATH"].split(os.pathsep)
    assert flagged == []


def test_a_moved_path_with_no_program_keeps_the_old_one(tmp_path, monkeypatch) -> None:
    """A new PATH where the name does not resolve keeps the server running, as today."""
    old = _program(tmp_path / "nvm" / "v18" / "bin" / _NAME)
    empty = tmp_path / "nvm" / "v22" / "bin"
    empty.mkdir(parents=True)
    moved = {"command": _NAME, "args": ["v2.js"], "env": {"PATH": str(empty), "MODE": "b"}}
    _, after, flagged = _command_after(
        tmp_path,
        monkeypatch,
        {"command": _NAME, "args": ["v1.js"], "env": {"PATH": str(old.parent), "MODE": "a"}},
        moved,
    )
    assert Path(after["command"]) == old
    # The edit itself still lands, so the entry converges: discovery and the next
    # merge both read it as unchanged.
    assert after["args"] == ["v2.js"]
    assert after["env"]["MODE"] == "b"
    assert after["env"]["PATH"].startswith(str(empty))
    assert not mcp_discovery._search_path_moved(_NAME, moved["env"], after["env"])
    assert flagged == []


def test_the_store_scope_already_re_resolves(tmp_path, monkeypatch) -> None:
    """The control for the scope: a store entry's command is written by step 4."""
    old, new = _versions(tmp_path)
    _, after, _ = _command_after(
        tmp_path,
        monkeypatch,
        {"command": _NAME, "env": {"PATH": str(old.parent)}},
        {"command": _NAME, "env": {"PATH": str(new.parent)}},
        store=True,
    )
    assert Path(after["command"]) == new


def test_a_command_with_a_directory_is_not_re_resolved(tmp_path, monkeypatch) -> None:
    """A command naming its own file is not PATH-searched, so a PATH move leaves it."""
    old, new = _versions(tmp_path)
    _, after, _ = _command_after(
        tmp_path,
        monkeypatch,
        {"command": str(old), "env": {"PATH": str(old.parent)}},
        {"command": str(old), "env": {"PATH": str(new.parent)}},
    )
    assert Path(after["command"]) == old


def test_a_windows_spelled_unchanged_path_is_neither_re_resolved_nor_re_synced(
    tmp_path, monkeypatch
) -> None:
    """One PATH rule for the merge and discovery: ``Path`` reads as ``emit_env`` wrote it."""
    old, _ = _versions(tmp_path)
    spec = {"command": _NAME, "env": {"Path": str(old.parent)}}
    before, after, flagged = _command_after(tmp_path, monkeypatch, spec, dict(spec))
    assert Path(after["command"]) == Path(before["command"]) == old
    assert not mcp_discovery._search_path_moved(_NAME, spec["env"], after["env"])
    assert flagged == []


_V18_ENV = {"PATH": spec_env_path(host_abs("opt", "v18"))}
_V22 = host_abs("opt", "v22")  # host-spelled: see test_mcp_discovery_sync_converges


@pytest.mark.parametrize(
    "command, source_env, agent_env",
    [
        pytest.param(_NAME, {"TOKEN_FILE": "/t"}, {"TOKEN_FILE": "/t"}, id="no-declared-path"),
        pytest.param(_NAME, {"PATH": 5}, {}, id="non-string-path"),
        pytest.param(_NAME, {"PATH": 5}, {"PATH": 5}, id="non-string-path-as-emitted"),
        pytest.param(f"/work/proj/{_NAME}", {"PATH": _V22}, _V18_ENV, id="rooted-command"),
        pytest.param(f"bin/{_NAME}", {"PATH": _V22}, _V18_ENV, id="relative-command"),
        # Guards _names_a_location off Windows, where dirname cannot see a backslash.
        pytest.param(
            f"C:\\tools\\{_NAME}.exe", {"PATH": _V22}, _V18_ENV, id="windows-rooted-command"
        ),
    ],
)
def test_what_a_path_move_cannot_change(command, source_env, agent_env) -> None:
    """A server that never declared a string PATH, or a command not PATH-searched: never moved."""
    assert not mcp_discovery._search_path_moved(command, source_env, agent_env)


def _three_passes(
    tmp_path: Path, monkeypatch, caplog, first: dict, second: dict, *, cc=None
) -> list:
    """Rebuild from *first*, then *second* twice; each pass's entry and its warnings.

    *cc* declares the same server in the Claude Code scope.
    """
    cfg_dir = bundled_defaults(tmp_path)
    passes = []
    with mcp_merge_env(
        tmp_path,
        cfg_dir,
        cc_servers={"node": cc} if cc else {},
        which_side_effect=_REAL_WHICH,
        kiro_servers={"node": first},
    ) as kiro_mcp:
        for spec in (first, second, second):
            kiro_mcp.write_text(json.dumps({"mcpServers": {"node": spec}}))
            caplog.clear()
            with caplog.at_level(logging.WARNING):
                written = install_agent()
            entry = json.loads(written.read_text(encoding="utf-8"))["mcpServers"]["node"]
            passes.append(
                (entry, [r.getMessage() for r in caplog.records if "'node'" in r.getMessage()])
            )
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.mcp_discovery.kiro_agents_dir", lambda: written.parent)
        monkeypatch.setattr("kiro_crew.mcp_discovery._MCP_JSON_PATHS", (kiro_mcp,))
        passes.append([s.name for s in mcp_discovery.discover_servers_to_sync()])
    return passes


@pytest.mark.parametrize(
    "second_env",
    [pytest.param({}, id="removed-path"), pytest.param({"PATH": 5}, id="path-made-non-string")],
)
def test_a_declared_path_taken_away_re_resolves_on_the_default_path(
    tmp_path, monkeypatch, caplog, second_env
) -> None:
    """Without a declared string PATH the name is searched on ``mcp_search_path("")``."""
    old, new = _versions(tmp_path)
    # The host's own PATH holds the newer version, so the default search finds it.
    monkeypatch.setenv("PATH", f"{new.parent}{os.pathsep}{os.environ.get('PATH', '')}")
    (first, _), (moved, _), (again, warned), flagged = _three_passes(
        tmp_path,
        monkeypatch,
        caplog,
        {"command": _NAME, "env": {"PATH": str(old.parent)}},
        {"command": _NAME, "env": second_env},
    )
    assert Path(first["command"]) == old
    assert Path(moved["command"]) == new, f"agent spec still launches {moved['command']}"
    assert moved["env"] == second_env
    # Converged: the next pass reads it as not moved, keeps it, and logs nothing.
    assert not mcp_discovery._search_path_moved(_NAME, second_env, moved["env"])
    assert again == moved
    assert warned == []
    assert flagged == []


def test_an_unchanged_home_path_is_not_moved(monkeypatch, tmp_path) -> None:
    """``${HOME}`` is expanded as the rebuild expands it, so an unchanged one stays."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    agent_env = {"PATH": spec_env_path(f"{home}/v18/bin")}
    assert not mcp_discovery._search_path_moved(_NAME, {"PATH": "${HOME}/v18/bin"}, agent_env)
    assert mcp_discovery._search_path_moved(_NAME, {"PATH": "${HOME}/v22/bin"}, agent_env)


def test_an_entry_with_a_provenance_record_keeps_its_program(tmp_path) -> None:
    """A recorded entry is an agent-only declaration: a PATH move does not switch it.

    It keeps its program and takes the source's ``env``, as it does for a source
    naming the same program.
    """
    old, new = _versions(tmp_path)
    existing = record_derived(
        {"command": str(old), "env": {"PATH": spec_env_path(str(old.parent))}}, (_NAME, str(old))
    )
    assert recorded_source(existing) is not None
    spec = {"command": _NAME, "env": {"PATH": str(new.parent)}}
    assert _merge_command_unit(existing, spec) is None
    assert existing["command"] == str(old)
    assert existing["env"] == {"PATH": str(new.parent)}


@pytest.mark.parametrize(
    "keeps_a_path",
    [
        pytest.param(True, id="moved-to-a-path-without-it"),
        pytest.param(False, id="removed-path-not-on-the-default-path"),
    ],
)
def test_a_lower_scope_does_not_take_over_a_moved_path(
    tmp_path, monkeypatch, caplog, keeps_a_path
) -> None:
    """The pin with the edit outranks another scope's unit for the same program."""
    old = _program(tmp_path / "nvm" / "v18" / "bin" / _NAME)
    empty = tmp_path / "nvm" / "v22" / "bin"
    empty.mkdir(parents=True)
    second_env = {"PATH": str(empty)} if keeps_a_path else {}
    # The Claude Code scope declares the same program where it resolves, with its own unit.
    lower = _program(tmp_path / "cc" / "bin" / _NAME)
    cc = {"command": _NAME, "args": ["cc.js"], "env": {"PATH": str(lower.parent), "WHO": "cc"}}
    first = {"command": _NAME, "args": ["a.js"], "env": {"PATH": str(old.parent), "WHO": "kiro1"}}
    second = {"command": _NAME, "args": ["b.js"], "env": {**second_env, "WHO": "kiro2"}}
    (_, w1), (moved, w2), (again, w3), flagged = _three_passes(
        tmp_path, monkeypatch, caplog, first, second, cc=cc
    )
    for entry in (moved, again):
        assert Path(entry["command"]) == old
        assert entry["args"] == ["b.js"], f"the lower scope's unit won: {entry['args']}"
        assert entry["env"]["WHO"] == "kiro2"
    assert len(w1 + w2 + w3) == 1
    assert "did not resolve; keeping" in w2[0]
    assert flagged == []


def test_a_lower_scope_without_a_command_does_not_hide_a_moved_path(
    tmp_path, monkeypatch, caplog
) -> None:
    """A lower entry that only sets env could not have been the fallback: its PATH counts for nothing."""
    old = _program(tmp_path / "nvm" / "v18" / "bin" / _NAME)
    empty = tmp_path / "nvm" / "v22" / "bin"
    empty.mkdir(parents=True)
    first = {"command": _NAME, "args": ["v1.js"], "env": {"PATH": str(old.parent)}}
    second = {"command": _NAME, "args": ["v2.js"], "env": {"PATH": str(empty)}}
    (_, w1), (moved, w2), (_, w3), flagged = _three_passes(
        tmp_path, monkeypatch, caplog, first, second, cc={"env": {"PATH": str(old.parent)}}
    )
    assert Path(moved["command"]) == old
    assert len(w2) == 1 and "did not resolve; keeping" in w2[0], f"the moved PATH was hidden: {w2}"
    assert w1 == w3 == []
    assert flagged == []


def _store_passes(tmp_path: Path, caplog, store: dict) -> tuple[Path, list]:
    """A global on its declared PATH under a commandless *store* entry: four unchanged
    installs, then the global's PATH moved to an empty directory; each entry and its warnings.
    """
    old = _program(tmp_path / "nvm" / "v18" / "bin" / _NAME)
    empty = tmp_path / "nvm" / "v22" / "bin"
    empty.mkdir(parents=True)
    first = {"command": _NAME, "args": ["g.js"], "env": {"PATH": str(old.parent), "MODE": "g"}}
    moved = {**first, "env": {"PATH": str(empty), "MODE": "g"}}
    passes = []
    with mcp_merge_env(
        tmp_path,
        bundled_defaults(tmp_path),
        cc_servers={},
        which_side_effect=_REAL_WHICH,
        kiro_servers={"node": first},
        kirocrew_servers={"node": store},
    ) as kiro_mcp:
        for spec in (first, first, first, first, moved):
            kiro_mcp.write_text(json.dumps({"mcpServers": {"node": spec}}))
            caplog.clear()
            with caplog.at_level(logging.WARNING):
                written = install_agent()
            entry = json.loads(written.read_text(encoding="utf-8"))["mcpServers"]["node"]
            passes.append(
                (entry, [r.getMessage() for r in caplog.records if "'node'" in r.getMessage()])
            )
    return old, passes


def test_a_store_env_overlay_keeps_its_unit_and_stays_quiet(tmp_path, caplog) -> None:
    """A store ``env`` replaces the declared PATH, so the entry keeps its command, as on main."""
    old, passes = _store_passes(tmp_path, caplog, {"args": ["store.js"], "env": {"MODE": "store"}})
    # The first install runs the global's own unit, as on main; each rebuild carries the store's.
    units = [entry for entry, _ in passes[1:]]
    assert units[0] == units[1] == units[2], "an unedited server changed between rebuilds"
    for entry in units:
        assert Path(entry["command"]) == old
        assert entry["args"] == ["store.js"], f"the store's args were dropped: {entry['args']}"
        assert entry["env"] == {"MODE": "store"}, f"the store's env was dropped: {entry['env']}"
    warned = [w for _, w in passes]
    assert warned == [[]] * 5, f"a rebuild logged a fallback warning: {warned}"


def test_a_store_args_overlay_survives_a_moved_path_fallback(tmp_path, caplog) -> None:
    """Store ``args`` alone are laid over the moved PATH's fallback, as over the entry."""
    old, passes = _store_passes(tmp_path, caplog, {"args": ["store.js"]})
    for entry, _ in passes[1:]:
        assert Path(entry["command"]) == old
        assert entry["args"] == ["store.js"], f"the store's args were dropped: {entry['args']}"
    fallback, warned = passes[-1]
    assert fallback["env"]["MODE"] == "g" and fallback["env"]["PATH"].startswith(
        str(Path(old).parent.parent.parent / "v22" / "bin")
    )
    assert [w for _, w in passes[:-1]] == [[]] * 4
    assert len(warned) == 1 and "did not resolve; keeping" in warned[0]


@pytest.mark.parametrize(
    "winner_env",
    [pytest.param({}, id="winner-without-path"), pytest.param(None, id="winner-path-without-it")],
)
def test_a_lower_scope_fallback_is_not_a_path_move(
    tmp_path, monkeypatch, caplog, winner_env
) -> None:
    """An entry on the PATH a lower scope declares came from its fallback, not a PATH edit."""
    lower = _program(tmp_path / "tools" / "bin" / _NAME)
    if winner_env is None:
        empty = tmp_path / "empty" / "bin"
        empty.mkdir(parents=True)
        winner_env = {"PATH": str(empty)}
    cc = {"command": _NAME, "args": ["cc.js"], "env": {"PATH": str(lower.parent), "WHO": "cc"}}
    kiro = {"command": _NAME, "args": ["k.js"], "env": {**winner_env, "WHO": "kiro"}}
    (_, w1), (second, w2), (third, w3), flagged = _three_passes(
        tmp_path, monkeypatch, caplog, kiro, kiro, cc=cc
    )
    assert w1 + w2 + w3 == [], "an unedited server logged a fallback warning"
    assert second == third
    assert flagged == []


@pytest.mark.parametrize(
    "winner_had_a_path",
    [pytest.param(True, id="from-a-path-without-it"), pytest.param(False, id="from-no-path")],
)
def test_a_path_edit_after_a_lower_scope_fallback_is_followed(
    tmp_path, monkeypatch, caplog, winner_had_a_path
) -> None:
    """The edit this PR follows: the winner's new PATH holds the program, so it runs there."""
    lower = _program(tmp_path / "tools" / "bin" / _NAME)
    good = _program(tmp_path / "good" / "bin" / _NAME)
    empty = tmp_path / "empty" / "bin"
    empty.mkdir(parents=True)
    cc = {"command": _NAME, "args": ["cc.js"], "env": {"PATH": str(lower.parent), "WHO": "cc"}}
    first_env = {"PATH": str(empty)} if winner_had_a_path else {}
    first = {"command": _NAME, "args": ["k.js"], "env": first_env}
    edited = {"command": _NAME, "args": ["k.js"], "env": {"PATH": str(good.parent)}}
    (fallback, _), (second, _), (third, _), flagged = _three_passes(
        tmp_path, monkeypatch, caplog, first, edited, cc=cc
    )
    assert Path(fallback["command"]) == lower
    for entry in (second, third):
        assert Path(entry["command"]) == good, f"the edit was not followed: {entry['command']}"
    assert flagged == []

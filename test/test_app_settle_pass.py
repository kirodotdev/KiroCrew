"""The gateway start's one pass over every app leaves what each app on its own would.

``vet_enabled_apps`` shares its reads between the apps, writes the agent config once and
writes no file that already holds what registration derives. Each of those is a way to
leave something different on disk than registering the apps one by one, so homes in every
state an app can be in are settled both ways here and compared byte for byte.
"""

from __future__ import annotations

import json
import os
import random
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from app_bridges_helpers import _stub_venv_probe  # noqa: F401
from app_bridges_helpers import app_env_fixture  # noqa: F401

import kiro_crew.apps.backend as bmod
from kiro_crew import platform_compat, spec_rebuild_memo
from kiro_crew.apps import bridges, bridges_mcp_config
from kiro_crew.apps.manager import app_dir, disable_app, enable_app, install_app, list_apps
from kiro_crew.apps.verdict import app_refusal
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.platform import governance

NAMES = ("ab", "bc", "cd", "de", "ef")


@pytest.fixture
def home(
    app_env: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Path]:
    monkeypatch.setattr(bridges, "_LEGACY_SHARED_MCP_PATH", tmp_path / "shared" / "mcp.json")
    monkeypatch.setattr(bmod, "_reap_stale_app_backends", lambda: 0)
    monkeypatch.setattr(bmod, "_rederive_stale_worker_spec", lambda: None)
    return {
        "crew": app_env["home"],
        "agents": app_env["kiro_agents"],
        "config": tmp_path / "mcp.json",
        "shared": tmp_path / "shared" / "mcp.json",
        "source": tmp_path / "source",
    }


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _install(home: dict[str, Path], name: str, rnd: random.Random) -> None:
    source = home["source"] / name
    manifest: dict[str, Any] = {
        "name": name,
        "version": "1.0.0",
        "displayName": name,
        "description": "An app",
        "author": "tester",
    }
    agents = [f"agents/a{i}.json" for i in range(rnd.randrange(3))]
    for i, path in enumerate(agents):
        spec = {
            "name": rnd.choice([f"helper-{i}", "shared"]),
            "description": f"words {rnd.randrange(9)}",
            "tools": rnd.choice([["*"], [f"@{name}:one", "@nowhere"], ["@kirocrew-core"]]),
            "allowedTools": rnd.choice([[], ["fs_read"], [f"@{name}:one"]]),
        }
        _write_json(source / path, spec)
    skills = sorted({f"skills/{rnd.choice(['guide', name, f'{name}-how'])}" for _ in range(2)})
    skills = skills[: rnd.randrange(3)]
    for path in skills:
        (source / path).mkdir(parents=True)
        (source / path / "SKILL.md").write_text("# A skill\n", encoding="utf-8")
    servers = {
        "one": {"command": "node", "args": ["server.js"]},
        "two": {"url": "https://mcp.example.test/mcp", "autoApprove": ["look"]},
        "three": {"url": "http://localhost:9100/mcp"},
    }
    chosen = {key: servers[key] for key in rnd.sample(sorted(servers), rnd.randrange(4))}
    for key, value in (("agents", agents), ("skills", skills), ("mcpServers", chosen)):
        if value:
            manifest[key] = value
    if rnd.random() < 0.5:
        manifest["backend"] = {"entryPoint": "server.py", "type": "python", "port": "auto"}
        (source / "server.py").parent.mkdir(parents=True, exist_ok=True)
        (source / "server.py").write_text("", encoding="utf-8")
    if rnd.random() < 0.5:
        manifest["crons"] = [{"name": "sweep", "every": 3600, "message": "go"}]
        manifest["permissions"] = {"cron": True}
    _write_json(source / "app.json", manifest)
    installed = install_app(source)
    assert installed.ok, installed.error
    assert enable_app(name).ok
    bridges.register_app(name)


def _edit_manifest(name: str, edit: Callable[[dict[str, Any]], object]) -> None:
    path = app_dir(name) / "app.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    edit(manifest)
    _write_json(path, manifest)


def _specs(home: dict[str, Path], name: str) -> list[Path]:
    return sorted(home["agents"].glob(f"{name}--*.json"))


def _config(home: dict[str, Path], edit: Callable[[dict[str, Any]], object]) -> None:
    path = home["config"]
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data.setdefault("mcpServers", {})
    edit(data)
    _write_json(path, data)


def _states(home: dict[str, Path], banned: list[str]) -> dict[str, Callable[[str], object]]:
    """Every way a start can find an app that is not what its last registration left."""

    def stale_server(name: str) -> None:
        def edit(data: dict[str, Any]) -> None:
            data["mcpServers"][f"{name}:stale"] = {"command": "x"}
            data["tools"] = [*data.get("tools", []), f"@{name}:stale", f"@{name}:ghost"]

        _config(home, edit)

    def legacy_key(name: str) -> None:
        path = home["shared"]
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"mcpServers": {}}
        data["mcpServers"] |= {f"{name}:old": {"command": "x"}, "owners": {"command": "y"}}
        _write_json(path, data)

    def self_managed(name: str) -> None:
        path = app_dir(name) / "installed.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        _write_json(path, record | {"origin": "external", "resources": "app", "lifecycle": "app"})

    def edited_spec(name: str) -> None:
        for path in _specs(home, name)[:1]:
            spec = json.loads(path.read_text(encoding="utf-8"))
            _write_json(path, spec | {"model": "mine", "allowedTools": ["*"], "extra": 1})

    def lost_spec(name: str) -> None:
        for path in _specs(home, name)[:1]:
            path.unlink()

    def stray_spec(name: str) -> None:
        _write_json(home["agents"] / f"{name}--stray.json", {"name": "stray", "tools": ["*"]})

    def dropped_link(name: str) -> None:
        folder = home["crew"] / "skills" / name
        for link in list(folder.iterdir())[:1] if folder.is_dir() else ():
            if platform_compat.is_link_or_junction(link):
                platform_compat.unlink_link_or_junction(link)

    def moved_link(name: str) -> None:
        folder = home["crew"] / "skills" / name
        for link in list(folder.iterdir())[:1] if folder.is_dir() else ():
            if platform_compat.is_link_or_junction(link):
                platform_compat.unlink_link_or_junction(link)
                platform_compat.symlink_or_junction(str(home["source"]), str(link))

    def stray_link(name: str) -> None:
        folder = home["crew"] / "skills" / name
        folder.mkdir(parents=True, exist_ok=True)
        platform_compat.symlink_or_junction(str(app_dir(name)), str(folder / "stray"))

    def damaged_agent(name: str) -> None:
        for path in sorted((app_dir(name) / "agents").glob("*.json"))[:1]:
            path.write_text("{ not json", encoding="utf-8")

    def reworded_agent(name: str) -> None:
        for path in sorted((app_dir(name) / "agents").glob("*.json"))[:1]:
            spec = json.loads(path.read_text(encoding="utf-8"))
            _write_json(path, spec | {"description": "new words"})

    return {
        "as registered": lambda name: None,
        "banned": banned.append,
        "off": disable_app,
        "folder gone": lambda name: shutil.rmtree(app_dir(name)),
        "folder renamed": lambda name: rename_with_retry(
            app_dir(name), app_dir(name).with_name(f"{name}-old")
        ),
        "record gone": lambda name: (app_dir(name) / "installed.json").unlink(),
        "record damaged": lambda name: (app_dir(name) / "installed.json").write_text("{ no"),
        "manifest damaged": lambda name: (app_dir(name) / "app.json").write_text("[]"),
        "agents dropped": lambda name: _edit_manifest(name, lambda m: m.pop("agents", None)),
        "skills dropped": lambda name: _edit_manifest(name, lambda m: m.pop("skills", None)),
        "servers dropped": lambda name: _edit_manifest(name, lambda m: m.pop("mcpServers", None)),
        "server added": lambda name: _edit_manifest(
            name, lambda m: m.setdefault("mcpServers", {}).update(new={"command": "node"})
        ),
        "agent path that leaves": lambda name: _edit_manifest(
            name, lambda m: m.setdefault("agents", []).append("../../config.json")
        ),
        "self-managed": self_managed,
        "agent damaged": damaged_agent,
        "agent reworded": reworded_agent,
        "spec edited": edited_spec,
        "spec lost": lost_spec,
        "spec stray": stray_spec,
        "server stale": stale_server,
        "legacy key": legacy_key,
        "link dropped": dropped_link,
        "link moved": moved_link,
        "link stray": stray_link,
    }


def _one_by_one() -> None:
    """The start's rules for each app, with nothing shared and every file written."""
    apps = list_apps()
    for row in apps:
        if not row["enabled"] and row["manifest"].get("mcpServers"):
            bridges._deregister_mcp_servers(row["name"])
    for row in apps:
        if not row["enabled"]:
            continue
        name = row["name"]
        if app_refusal(name, action="boot", origin=row["origin"]):
            bridges._deregister_agents(name)
            bridges._deregister_skills(name)
            bridges._deregister_mcp_servers(name)
        else:
            manifest, root = bridges._registration_source(name)
            if manifest is not None:
                bridges._prune_stale_app_resources(name, manifest, root)
            bridges.register_app(name)
            bridges.reconcile_app_skills(name)
        bridges._scrub_legacy_shared_mcp(name)


def _on_disk(parts: list[Path]) -> dict[str, bytes]:
    """Everything the pass may touch, but lock files and the audit log: a link's target or
    a file's bytes, by path."""
    found: dict[str, bytes] = {}
    for part in parts:
        for path in [part, *(part.rglob("*") if part.is_dir() else ())]:
            if platform_compat.is_link_or_junction(path):
                found[str(path)] = os.fsencode(os.readlink(path))
            elif path.is_file() and path.suffix not in (".lock", ".jsonl", ".log"):
                found[str(path)] = path.read_bytes()
    return found


def _copy(source: Path, target: Path) -> None:
    """Make *target* what *source* is: a folder with its links, a file, or nothing."""
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink(missing_ok=True)
    if source.is_dir():
        shutil.copytree(source, target, symlinks=True)
    elif source.exists():
        shutil.copy2(source, target)


@pytest.mark.parametrize("seed", range(16))
def test_the_pass_leaves_what_each_app_on_its_own_would(
    home: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    rnd = random.Random(seed)
    for name in NAMES:
        _install(home, name, rnd)
    banned: list[str] = []
    states = _states(home, banned)
    did = {}
    for name in NAMES:
        did[name] = rnd.sample(sorted(states), rnd.choice([1, 1, 2]))
        # A state that takes the app's folder away comes last: the others look in it.
        for state in sorted(did[name], key=lambda s: s.startswith(("folder", "record"))):
            states[state](name)
    _write_json(home["crew"] / "app_admission.json", {"banned": banned})
    copies = {home[part]: tmp_path / f"kept-{part}" for part in ("crew", "agents", "shared")}
    copies[home["config"]] = tmp_path / "kept-config"

    home["shared"].parent.mkdir(exist_ok=True)
    for part, copy in copies.items():
        _copy(part, copy)
    with monkeypatch.context() as patch:
        patch.setattr("kiro_crew.unchanged_file.already_written", lambda *_a: False)
        _one_by_one()
    apart = _on_disk([*copies])
    for part, copy in copies.items():
        _copy(copy, part)

    bmod.vet_enabled_apps()

    together = _on_disk([*copies])
    differ = [path for path in {*together, *apart} if together.get(path) != apart.get(path)]
    assert {path: (apart.get(path), together.get(path)) for path in differ} == {}, did


def _inodes(*roots: Path) -> dict[str, tuple[int, int]]:
    return {
        str(path): (path.lstat().st_ino, path.lstat().st_mtime_ns)
        for root in roots
        for path in [root, *root.rglob("*")]
        if path.suffix not in (".lock", ".jsonl", ".log")
    }


def test_a_start_that_changes_nothing_writes_nothing(home: dict[str, Path]) -> None:
    rnd = random.Random(3)
    for name in NAMES:
        _install(home, name, rnd)
    bmod.vet_enabled_apps()
    before = _inodes(home["agents"], home["crew"] / "apps", home["crew"] / "skills")
    config = home["config"].stat().st_ino

    bmod.vet_enabled_apps()

    assert _inodes(home["agents"], home["crew"] / "apps", home["crew"] / "skills") == before
    assert home["config"].stat().st_ino == config


def test_a_skill_link_to_another_place_is_made_again(home: dict[str, Path]) -> None:
    source = home["source"] / "ab"
    _write_json(
        source / "app.json",
        {
            "name": "ab",
            "version": "1.0.0",
            "displayName": "ab",
            "description": "An app",
            "author": "tester",
            "skills": ["skills/guide"],
        },
    )
    (source / "skills" / "guide").mkdir(parents=True)
    (source / "skills" / "guide" / "SKILL.md").write_text("# A skill\n", encoding="utf-8")
    assert install_app(source).ok
    assert enable_app("ab").ok
    bmod.vet_enabled_apps()
    elsewhere = home["source"] / "elsewhere"
    elsewhere.mkdir()
    skill = app_dir("ab") / "skills" / "guide"
    skills = home["crew"] / "skills"
    links = [skills / "ab" / "guide", skills / "guide"]
    assert [link.resolve() for link in links] == [skill.resolve()] * 2
    for link in links:
        platform_compat.unlink_link_or_junction(link)
        platform_compat.symlink_or_junction(str(elsewhere), str(link))

    bmod.vet_enabled_apps()

    assert [link.resolve() for link in links] == [skill.resolve()] * 2


def _two_apps_with_a_server(home: dict[str, Path]) -> None:
    for name in NAMES[:2]:
        source = home["source"] / name
        manifest = {
            "name": name,
            "version": "1.0.0",
            "displayName": name,
            "description": "An app",
            "author": "tester",
            "agents": ["agents/a.json"],
            "mcpServers": {"one": {"command": "node"}},
        }
        _write_json(source / "app.json", manifest)
        _write_json(source / "agents" / "a.json", {"name": f"{name}-helper", "tools": ["*"]})
        assert install_app(source).ok
        assert enable_app(name).ok


def _servers(home: dict[str, Path]) -> set[str]:
    return set(json.loads(home["config"].read_text(encoding="utf-8"))["mcpServers"])


def test_every_app_s_servers_land_in_one_write(
    home: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file holds every app's servers, so a write per app grows with apps x apps."""
    _two_apps_with_a_server(home)
    _config(home, lambda data: data["mcpServers"].update({"ab:gone": {"command": "x"}}))
    writes: list[set[str]] = []
    write = bridges_mcp_config._write_mcp_json_unlocked

    def _counted(data: dict[str, Any], **how: bool) -> bool:
        landed = write(data, **how)
        writes.append(_servers(home))
        return landed

    monkeypatch.setattr(bridges, "_write_mcp_json_unlocked", _counted)

    bmod.vet_enabled_apps()

    assert writes == [{"ab:one", "bc:one"}]
    # Each app's agent was written with its server, before the file held it.
    spec = json.loads((home["agents"] / "bc--bc-helper.json").read_text(encoding="utf-8"))
    assert set(spec["mcpServers"]) == {"bc:one"}


def test_a_grant_the_policy_takes_back_during_the_pass_reaches_no_later_app(
    home: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass keeps the answer to a grant it has asked about. One kept past a change of the
    ceiling would write a later app's agent with a tool that skips the approval gate."""
    _two_apps_with_a_server(home)
    for name in NAMES[:2]:
        path = app_dir(name) / "agents" / "a.json"
        spec = json.loads(path.read_text(encoding="utf-8"))
        _write_json(path, spec | {"allowedTools": ["fs_read"]})
    policy = {"generation": 1}
    monkeypatch.setattr(spec_rebuild_memo, "grant_inputs", lambda: policy["generation"])
    monkeypatch.setattr(
        governance, "_policy_may_skip_gate_now", lambda _ref: policy["generation"] == 1
    )
    register = bridges.reconcile_enabled_app_resources

    def _then_the_ceiling_moves(name: str) -> Any:
        result = register(name)
        policy["generation"] = 2
        return result

    monkeypatch.setattr(bridges, "reconcile_enabled_app_resources", _then_the_ceiling_moves)

    bmod.vet_enabled_apps()

    granted = {
        name: json.loads(path.read_text(encoding="utf-8"))["allowedTools"]
        for name in NAMES[:2]
        for path in _specs(home, name)
    }
    assert granted == {"ab": ["fs_read"], "bc": []}


def test_a_server_another_process_writes_during_the_pass_is_kept(
    home: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _two_apps_with_a_server(home)
    register = bridges.reconcile_enabled_app_resources

    def _and_the_owner_adds_one(name: str) -> Any:
        result = register(name)
        _config(home, lambda data: data["mcpServers"].update({"owners": {"command": "x"}}))
        return result

    monkeypatch.setattr(bridges, "reconcile_enabled_app_resources", _and_the_owner_adds_one)

    bmod.vet_enabled_apps()

    assert _servers(home) == {"ab:one", "bc:one", "owners"}


def test_an_app_turned_off_during_the_pass_ends_with_nothing_registered(
    home: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``kirocrew app disable`` runs in another process and takes the app's files down; the
    pass, which listed the app as on, must not have put them back when it returns."""
    _two_apps_with_a_server(home)
    register = bridges.reconcile_enabled_app_resources

    def _then_the_owner_turns_it_off(name: str) -> Any:
        if name == "ab":
            assert disable_app(name).ok
        return register(name)

    monkeypatch.setattr(bridges, "reconcile_enabled_app_resources", _then_the_owner_turns_it_off)

    bmod.vet_enabled_apps()

    assert _servers(home) == {"bc:one"}
    assert [path.name for path in home["agents"].glob("*--*.json")] == ["bc--bc-helper.json"]


def test_an_agent_config_that_cannot_be_written_costs_the_apps_their_servers_only(
    home: dict[str, Path], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _two_apps_with_a_server(home)

    def _full(_data: dict[str, Any], **_how: bool) -> bool:
        raise OSError("disk full")

    monkeypatch.setattr(bridges, "_write_mcp_json_unlocked", _full)

    assert [row["name"] for row in bmod.vet_enabled_apps()] == ["ab", "bc"]
    assert "could not be written to the agent config" in caplog.text
    assert len(list(home["agents"].glob("*--*.json"))) == 2


@pytest.mark.parametrize("disk_full", [False, True])
def test_a_denied_app_is_called_revoked_once_its_servers_are_off_the_disk(
    home: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    disk_full: bool,
) -> None:
    """The one write comes at the end of the pass. An operator who reads that an app was
    revoked must not find its servers in the agent config."""
    _two_apps_with_a_server(home)
    bmod.vet_enabled_apps()
    _write_json(home["crew"] / "app_admission.json", {"banned": ["ab"]})
    write = bridges_mcp_config._write_mcp_json_unlocked

    def _write(data: dict[str, Any], **how: bool) -> bool:
        assert "revoked executable resources" not in caplog.text
        if disk_full:
            raise OSError("disk full")
        return write(data, **how)

    monkeypatch.setattr(bridges, "_write_mcp_json_unlocked", _write)
    caplog.clear()

    bmod.vet_enabled_apps()

    revoked = "revoked executable resources for denied app ab" in caplog.text
    assert (revoked, "ab:one" in _servers(home)) == (not disk_full, disk_full)
    assert ("also of the denied app(s) ab: disk full" in caplog.text) is disk_full


def test_a_change_that_fails_leaves_the_other_apps_changes(home: dict[str, Path]) -> None:
    def _put(name: str) -> Callable[[dict[str, Any]], bool]:
        def change(data: dict[str, Any]) -> bool:
            data.setdefault("mcpServers", {})[name] = {"command": "x"}
            if name == "bad":
                raise ValueError("no such command")
            return True

        return change

    with bridges.one_agent_config_write():
        bridges._change_mcp_json(_put("first"))
        with pytest.raises(ValueError, match="no such command"):
            bridges._change_mcp_json(_put("bad"))
        assert set(bridges._read_mcp_json()["mcpServers"]) == {"first"}
        assert not home["config"].exists()
        bridges._change_mcp_json(_put("last"))
    assert _servers(home) == {"first", "last"}

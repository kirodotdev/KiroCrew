"""A spec Crew writes from another source (an app's copy, a fork, a rewrite of a spec the
owner did not save since the seal began) reads as unknown history, so its hooks only
narrow while the file holds the bytes Crew wrote (``host_import_ledger.crew_written``)."""

from __future__ import annotations

import json
import os
import time
import zipfile

import pytest
from app_bridges_helpers import _stub_venv_probe  # noqa: F401
from app_bridges_helpers import app_env_fixture  # noqa: F401
from app_bridges_helpers import _make_app_source

import kiro_crew.sandbox_wrap as sandbox_wrap_mod
from kiro_crew import host_import_ledger as ledger
from kiro_crew.apps import agent_launch, bridges
from kiro_crew.apps.manager import APP_MANIFEST_FILENAME
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import paths
from kiro_crew.testing.clock import ManualClock

_HOOKS = {"preToolUse": [{"command": "/hooks/guard.sh"}]}

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Windows is never sealed")


@pytest.fixture
def agents(app_env, monkeypatch):
    folder = app_env["kiro_agents"]
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: folder)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    return folder


def _owner_saves(path, spec: dict) -> None:
    """The owner saves *path* with bytes of their own (Crew indents its JSON)."""
    path.write_text(json.dumps(spec))


def _crew_copy(agents, name: str = "deploy-fork.json"):
    from kiro_crew.dashboard.agent_admin.template_lineage import _write_spec_file

    copy = agents / name
    _write_spec_file(copy, {"name": copy.stem, "hooks": _HOOKS})
    return copy


def test_an_apps_registered_spec_never_reads_as_the_owners(agents, tmp_path, monkeypatch):
    monkeypatch.setattr(bridges, "_global_mcp_specs", lambda: {})
    src = _make_app_source(tmp_path, name="hooky")
    agent = {"name": "my-agent", "model": "auto", "hooks": _HOOKS}
    (src / "agents" / "my-agent.json").write_text(json.dumps(agent))
    manifest = AppManifest.from_dict(json.loads((src / APP_MANIFEST_FILENAME).read_text()))
    bridges._register_agents("hooky", manifest, src)
    written = agents / "hooky--my-agent.json"
    assert json.loads(written.read_text())["hooks"] == _HOOKS
    assert ledger.recorded_host_imports(written.name) is ledger.UNKNOWN_IMPORTS


def test_an_apps_launch_copy_never_reads_as_the_owners(agents):
    source = {"name": "deploy", "prompt": "p", "hooks": _HOOKS}
    (agents / "pr-bulk-ops--deploy.json").write_text(json.dumps(source))
    target = agents / f"{agent_launch.app_agent_launch_name('pr-bulk-ops', 'deploy')}.json"
    stale = {"name": target.stem, "description": f"{agent_launch.OWNER_MARKER} of an older one"}
    target.write_text(json.dumps(stale))  # saved since the seal, with Crew's mark gone
    agent_launch.publish_app_agent_launch("pr-bulk-ops", "deploy")
    assert ledger.recorded_host_imports(target.name) is ledger.UNKNOWN_IMPORTS


@pytest.mark.parametrize("saved", ["before-the-seal", "since-the-seal"])
def test_a_rewrite_keeps_a_spec_as_unproven_as_it_was(agents, monkeypatch, saved):
    from kiro_crew.agent import _atomic_json_write

    spec = agents / "mine.json"
    spec.write_text(json.dumps({"name": "mine", "hooks": _HOOKS}))
    since = time.time() + (5.0 if saved == "before-the-seal" else -5.0)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: since)
    ManualClock(start=since + 10.0).install(monkeypatch, ledger)
    _atomic_json_write(spec, {"name": "mine", "model": "auto", "hooks": _HOOKS})
    recorded = ledger.recorded_host_imports(spec.name)
    assert (recorded is ledger.UNKNOWN_IMPORTS) is (saved == "before-the-seal")


def _app_registers_a_server(path, spec: dict) -> None:
    from kiro_crew.apps import bridges_mcp_config

    assert bridges_mcp_config._write_mcp_json_unlocked(spec)


def _owner_saves_the_agent_config(path, spec: dict) -> None:
    from kiro_crew.dashboard.handlers.agents import _write_installed_config

    _write_installed_config(path, spec)


def _doctor_fixes_the_tools(path, _spec: dict) -> None:
    from kiro_crew.cli_doctor import _doctor_mcp_tools

    _doctor_mcp_tools(path, [])


@pytest.mark.parametrize("saved", ["before-the-seal", "since-the-seal"])
@pytest.mark.parametrize(
    "writer", [_app_registers_a_server, _owner_saves_the_agent_config, _doctor_fixes_the_tools]
)
def test_a_writer_of_the_main_spec_does_not_make_its_hooks_the_owners(
    agents, monkeypatch, writer, saved
):
    from kiro_crew import cli_doctor
    from kiro_crew.apps import bridges_mcp_config

    async def probed(server):
        server.status, server.tools, server.error = "ok", [], ""
        return server

    spec = agents / "kirocrew.json"
    server = {"command": "/bin/kirocrew", "args": ["mcp-core"]}
    old = {
        "name": "kirocrew",
        "mcpServers": {"kirocrew-core": server},
        "tools": [],
        "hooks": _HOOKS,
    }
    spec.write_text(json.dumps(old))
    monkeypatch.setattr(bridges_mcp_config, "_mcp_json_path", lambda: spec)
    monkeypatch.setattr(cli_doctor, "probe_server", probed)
    since = time.time() + (5.0 if saved == "before-the-seal" else -5.0)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: since)
    ManualClock(start=since + 10.0).install(monkeypatch, ledger)
    before = spec.read_bytes()
    writer(spec, {**old, "model": "auto"})
    assert spec.read_bytes() != before
    recorded = ledger.recorded_host_imports(spec.name)
    assert (recorded is ledger.UNKNOWN_IMPORTS) is (saved == "before-the-seal")


@pytest.mark.parametrize("mode", [0o600, 0o644], ids=["owner-only", "readable"])
@pytest.mark.parametrize("writer", [_app_registers_a_server, _owner_saves_the_agent_config])
def test_a_rewrite_of_the_same_bytes_does_not_make_the_hooks_the_owners(
    agents, monkeypatch, writer, mode
):
    """An app registers the same servers at each start. An owner-only file is left alone, so
    the owner's next save of the same bytes counts; another one is replaced and recorded."""
    from kiro_crew.apps import bridges_mcp_config

    spec = agents / "kirocrew.json"
    data = {"name": "kirocrew", "mcpServers": {}, "hooks": _HOOKS}
    spec.write_bytes((json.dumps(data, indent=2) + "\n").encode())
    spec.chmod(mode)
    monkeypatch.setattr(bridges_mcp_config, "_mcp_json_path", lambda: spec)
    since = time.time() + 5.0
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: since)
    ManualClock(start=since + 10.0).install(monkeypatch, ledger)
    held = spec.read_bytes()
    before = (spec.stat().st_ino, spec.stat().st_ctime_ns)
    writer(spec, data)
    assert spec.read_bytes() == held
    kept = (spec.stat().st_ino, spec.stat().st_ctime_ns) == before
    assert kept is (mode == 0o600)
    recorded = ledger.recorded_host_imports(spec.name)
    assert (recorded is ledger.UNKNOWN_IMPORTS) is (mode == 0o644)


def test_the_owners_next_save_ends_crews_mark(agents):
    from kiro_crew.agent import _atomic_json_write

    spec = agents / "mine.json"
    _atomic_json_write(spec, {"name": "mine", "hooks": _HOOKS})
    assert ledger.recorded_host_imports(spec.name) is ledger.UNKNOWN_IMPORTS
    _owner_saves(spec, {"name": "mine", "hooks": _HOOKS})
    assert ledger.recorded_host_imports(spec.name) is None


def test_a_fork_or_template_copy_never_reads_as_the_owners(agents):
    copy = _crew_copy(agents)
    assert json.loads(copy.read_text())["hooks"] == _HOOKS
    assert ledger.recorded_host_imports(copy.name) is ledger.UNKNOWN_IMPORTS


def test_a_template_imported_from_an_archive_never_reads_as_the_owners(
    agents, tmp_path, monkeypatch
):
    from kiro_crew import portability, portability_templates

    monkeypatch.setattr(portability, "kiro_agents_dir", lambda: agents)
    bundle = tmp_path / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as zf:
        zf.writestr(
            "export/agents/imported.json", json.dumps({"name": "imported", "hooks": _HOOKS})
        )
    summary: dict = {"items": []}
    portability_templates._install_agent_templates(bundle, ["imported"], summary)
    assert summary["agent_templates_installed"] == ["imported"]
    assert ledger.recorded_host_imports("imported.json") is ledger.UNKNOWN_IMPORTS


def test_a_copy_recorded_long_before_it_lands_still_reads_as_crews(agents, monkeypatch):
    ManualClock(start=time.time() - 30.0).install(monkeypatch, ledger)
    copy = _crew_copy(agents)
    assert ledger.recorded_host_imports(copy.name) is ledger.UNKNOWN_IMPORTS


def test_a_copy_moved_out_and_back_or_touched_still_reads_as_crews(agents, tmp_path):
    copy = _crew_copy(agents)
    aside = tmp_path / "aside.json"
    replace_with_retry(copy, aside)
    replace_with_retry(aside, copy)
    os.utime(copy)
    assert ledger.recorded_host_imports(copy.name) is ledger.UNKNOWN_IMPORTS


def test_hooks_read_before_the_owners_save_still_read_as_crews(agents):
    copy = _crew_copy(agents)
    owners = {"preToolUse": [{"command": "/hooks/mine.sh"}]}
    _owner_saves(copy, {"name": copy.stem, "hooks": owners})
    assert ledger.recorded_host_imports(copy.name, _HOOKS) is ledger.UNKNOWN_IMPORTS
    assert ledger.recorded_host_imports(copy.name, owners) is None


def test_a_write_that_never_lands_keeps_the_bytes_it_would_replace(agents):
    copy = _crew_copy(agents)
    with pytest.raises(RuntimeError):
        with ledger.crew_written(copy, _HOOKS, payload=b"{}\n", copied=True):
            raise RuntimeError("stopped before the write")
    assert ledger.recorded_host_imports(copy.name) is ledger.UNKNOWN_IMPORTS
    assert len(ledger._load_ledger(ledger._ledger_path())[3][copy.name]) == 2


def test_an_unchanged_owner_only_app_spec_with_no_record_is_recorded_again(
    agents, tmp_path, monkeypatch
):
    monkeypatch.setattr(bridges, "_global_mcp_specs", lambda: {})
    src = _make_app_source(tmp_path, name="hooky")
    agent = {"name": "my-agent", "model": "auto", "hooks": _HOOKS}
    (src / "agents" / "my-agent.json").write_text(json.dumps(agent))
    manifest = AppManifest.from_dict(json.loads((src / APP_MANIFEST_FILENAME).read_text()))
    bridges._register_agents("hooky", manifest, src)
    written = agents / "hooky--my-agent.json"
    ledger._ledger_path().unlink()  # written by a version that kept no record
    written.chmod(0o600)
    bridges._register_agents("hooky", manifest, src)
    assert ledger.recorded_host_imports(written.name) is ledger.UNKNOWN_IMPORTS


def test_a_fork_written_from_its_parent_never_reads_as_the_owners(agents):
    from kiro_crew.agent_capabilities import _write_fork

    fork = agents / "parent-fork.json"
    _write_fork(fork, {"name": "parent-fork", "hooks": _HOOKS})
    assert ledger.recorded_host_imports(fork.name) is ledger.UNKNOWN_IMPORTS


def test_a_private_copy_put_back_by_the_migration_undo_never_reads_as_the_owners(agents, tmp_path):
    from kiro_crew.mate_config_migration import _put_back

    retired = tmp_path / "retired.json"
    retired.write_text(json.dumps({"name": "mate", "hooks": _HOOKS}))  # from an older version
    copy = agents / "mate.json"
    _put_back(retired, copy)
    assert not retired.exists()
    assert ledger.recorded_host_imports(copy.name) is ledger.UNKNOWN_IMPORTS


def test_a_write_of_no_hooks_or_an_unsealed_host_records_nothing(agents, monkeypatch):
    from kiro_crew.agent import _atomic_json_write

    _atomic_json_write(agents / "plain.json", {"name": "plain"})
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: None)
    _atomic_json_write(agents / "loose.json", {"name": "loose", "hooks": _HOOKS})
    assert not ledger._ledger_path().exists()


_MINE = {"command": "/hooks/mine.sh"}


def test_the_first_template_copy_marks_only_the_hooks_a_spec_already_held(agents):
    """With no record yet, which hooks of a spec Crew wrote were copied in is unknown, so
    all of them stay host hooks; one the owner adds after that is the owner's."""
    from kiro_crew.shell_audit_record import _bundled_audit_entries

    hooks: dict = {}
    for key, index, entry in _bundled_audit_entries():
        slot = hooks.setdefault(key, [])
        slot += [{"command": "true"}] * (index - len(slot)) + [entry]
    hooks.setdefault("preToolUse", []).append(_HOOKS["preToolUse"][0])
    mine = agents / "mine.json"
    _owner_saves(mine, {"name": "mine", "hooks": hooks})
    _crew_copy(agents)
    assert ledger.spec_digests(_HOOKS) <= ledger.recorded_host_imports(mine.name, hooks)
    hooks["preToolUse"].append(_MINE)
    _owner_saves(mine, {"name": "mine", "hooks": hooks})
    recorded = ledger.recorded_host_imports(mine.name, hooks)
    assert ledger.spec_digests(_HOOKS) <= recorded
    assert not ledger.spec_digests({"preToolUse": [_MINE]}) & recorded

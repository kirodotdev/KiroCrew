"""App MCP registration follows the shared agent home's owner.

``_register_mcp_servers`` and ``_deregister_mcp_servers`` write ``kirocrew.json``, the
same shared spec the managed-spec rebuild guards with ``_decline_shared_agent_home``. An
instance on a non-default ``KIROCREW_HOME`` runs the boot reconcile over its own
installed apps and would otherwise rewrite the live gateway's app entries with its own
interpreter (``_targets_gateway_module`` pins ``sys.executable``). The tests pin that
the app MCP writer asks the same guard: a foreign-owned shared spec is left
byte-identical, a default-home instance still writes, and the dedicated
``isolated_agents_dir`` is still accepted. The app agent spec and launch-copy
removals (deregister and the upgrade prune) delete nothing on the same foreign-owned
directory, and a deregistration there is a settled no-op rather than a failure.
The guard's own arms are pinned in ``test_agent_home_isolation*.py``.
"""

from __future__ import annotations

import codecs
import json
import logging
from pathlib import Path

import pytest
from agent_home_isolation_helpers import _capture_sel, _durable_checkout, _spec_pinned_to
from app_bridges_helpers import _stub_venv_probe  # noqa: F401
from app_bridges_helpers import app_env_fixture  # noqa: F401
from app_bridges_helpers import _make_app_source

from kiro_crew.apps.bridges import _deregister_mcp_servers, _register_mcp_servers
from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, install_app
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.config.paths import isolated_agents_dir

_SERVER = {"command": "echo", "args": []}


@pytest.fixture(autouse=True)
def _pin_default_home(_floor_monkeypatch, tmp_path):
    """Keep the default-home resolution off the operator's real ``~/.kiro/crew``.

    The guard compares the ``KIROCREW_HOME`` override against the DEFAULT home, so
    without this pin the comparison would resolve, and create, the real one.
    """
    from kiro_crew.config import paths

    _floor_monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    _floor_monkeypatch.setattr(
        paths, "_resolve_default_home", lambda: tmp_path / "pinned-default-home"
    )
    _floor_monkeypatch.setattr(
        paths, "_write_recovery_breadcrumb", lambda data_home: None, raising=False
    )
    _floor_monkeypatch.delenv("KIRO_HOME", raising=False)
    _floor_monkeypatch.delenv("KIROCREW_POD", raising=False)


def _share(monkeypatch, shared: Path) -> Path:
    """Make *shared* the app MCP write target AND the ambient agents dir.

    ``app_env`` redirects ``_mcp_json_path`` to a private file; the guard admits a
    private target without asking, so the test lines the target up with what the
    ambient environment resolves, which is what makes it shared.
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew.apps import bridges as bridges_mod

    shared.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(bridges_mod, "KIRO_AGENTS_DIR", shared)
    monkeypatch.setattr(bridges_mod, "_mcp_json_path", lambda: shared / "kirocrew.json")
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", shared)
    monkeypatch.setattr(agent_mod, "ambient_agents_dir", lambda: shared)
    _durable_checkout(monkeypatch, agent_mod)
    return shared / "kirocrew.json"


def _installed_manifest(tmp_path, app_env) -> AppManifest:
    install_app(_make_app_source(tmp_path, mcpServers={"srv": _SERVER}))
    return AppManifest.from_json_file(app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME)


def test_a_foreign_owned_shared_spec_is_left_byte_identical_by_app_mcp_registration(
    tmp_path, app_env, monkeypatch, caplog
):
    """The reported shape: a gateway on a scratch ``KIROCREW_HOME`` registers its apps
    at boot and must not touch the live gateway's ``kirocrew.json``. The refusal is
    reported as a refused write, not a refused removal."""
    from kiro_crew import agent as agent_mod

    events = _capture_sel(monkeypatch, agent_mod)
    spec_path = _share(monkeypatch, tmp_path / "agents")
    foreign = _spec_pinned_to(tmp_path / "someone-elses-home")
    spec_path.write_text(foreign, encoding="utf-8")
    manifest = _installed_manifest(tmp_path, app_env)

    with caplog.at_level(logging.WARNING):
        registered = _register_mcp_servers("test-app", manifest)

    assert registered == []
    assert spec_path.read_bytes() == foreign.encode("utf-8")
    denied = [e for e in events if e.get("outcome") == "denied"]
    assert len(denied) == 1 and denied[0]["operation"] == "agent_home_write"
    assert denied[0]["error"] == "data home does not own the shared agent home; write refused"
    assert f"Not writing app entries in {spec_path.parent}" in caplog.text
    assert "Not removing" not in caplog.text


@pytest.mark.parametrize("servers", [True, False], ids=["with-tools", "agents-only"])
def test_registration_says_that_a_foreign_home_kept_the_apps_tools_out(
    tmp_path, app_env, monkeypatch, servers
):
    """Enable and update show ``left_out`` as a warning; an empty list alone read as success."""
    from kiro_crew.apps.bridges import register_app

    spec_path = _share(monkeypatch, tmp_path / "agents")
    spec_path.write_text(_spec_pinned_to(tmp_path / "someone-elses-home"), encoding="utf-8")
    _installed_manifest(tmp_path, app_env)
    if not servers:
        installed = app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME
        data = json.loads(installed.read_text(encoding="utf-8"))
        data.pop("mcpServers", None)
        installed.write_text(json.dumps(data), encoding="utf-8")

    result = register_app("test-app")

    assert (result.mcp_servers, result.agents) == ([], [])
    told = [e for e in result.left_out if "another Kiro Crew data home" in e]
    assert len(told) == 1 and "'test-app'" in told[0]
    assert not any("missing or unreadable" in e for e in result.errors)


def test_boot_keeps_a_denied_apps_foreign_owned_shared_dir_untouched(
    tmp_path, app_env, monkeypatch, caplog
):
    """A denied app leaves foreign-owned shared files unchanged.

    The ownership guard reports that no app entries were removed. Boot keeps its
    normal summary because the guard, rather than a second provenance probe,
    owns the detailed diagnostic.
    """
    import kiro_crew.apps.backend as backend_mod

    spec_path = _share(monkeypatch, tmp_path / "agents")
    spec_path.write_text(_spec_pinned_to(tmp_path / "someone-elses-home"), encoding="utf-8")
    _installed_manifest(tmp_path, app_env)
    files = _app_files(spec_path.parent)
    before = {path: path.read_bytes() for path in [spec_path, *files]}
    monkeypatch.setattr(
        backend_mod,
        "list_apps",
        lambda **_kw: [{"name": "test-app", "enabled": True, "manifest": {}}],
    )
    monkeypatch.setattr(
        "kiro_crew.apps.manager._app_activation_denied", lambda _name, **_kw: "denied"
    )
    monkeypatch.setattr(
        backend_mod, "start_app_backend", lambda *_a, **_k: pytest.fail("denied app started")
    )

    with caplog.at_level(logging.WARNING):
        backend_mod.vet_enabled_apps()

    assert {path: path.read_bytes() for path in before} == before
    assert "its specs belong to another data home" in caplog.text
    assert "revoked executable resources for denied app test-app: denied" in caplog.text


def test_boot_registers_no_app_server_in_a_foreign_owned_shared_spec(
    tmp_path, app_env, monkeypatch, caplog
):
    """The start's pass over every app makes one write at its end; the owner of the file is
    asked before it, so an app is told that its servers were not registered."""
    import kiro_crew.apps.backend as backend_mod
    from kiro_crew.apps.manager import enable_app

    spec_path = _share(monkeypatch, tmp_path / "agents")
    foreign = _spec_pinned_to(tmp_path / "someone-elses-home")
    spec_path.write_text(foreign, encoding="utf-8")
    _installed_manifest(tmp_path, app_env)
    assert enable_app("test-app").ok
    caplog.clear()

    with caplog.at_level(logging.INFO):
        assert [row["name"] for row in backend_mod.vet_enabled_apps()] == ["test-app"]

    assert spec_path.read_bytes() == foreign.encode("utf-8")
    assert "App test-app: MCP server registration skipped" in caplog.text


def test_a_foreign_owned_shared_spec_keeps_its_app_entries_through_deregistration(
    tmp_path, app_env, monkeypatch
):
    """The boot reconcile scrubs every app the INSTANCE has disabled; on a foreign
    home that would remove the owner's live entries."""
    spec_path = _share(monkeypatch, tmp_path / "agents")
    spec = json.loads(_spec_pinned_to(tmp_path / "someone-elses-home"))
    spec["mcpServers"]["test-app:srv"] = dict(_SERVER)
    before = (json.dumps(spec, indent=2) + "\n").encode("utf-8")
    spec_path.write_bytes(before)

    assert _deregister_mcp_servers("test-app") == 0
    assert spec_path.read_bytes() == before


def test_a_relocated_home_can_remove_the_app_entries_it_created(tmp_path, app_env, monkeypatch):
    spec_path = _share(monkeypatch, tmp_path / "agents")
    manifest = _installed_manifest(tmp_path, app_env)

    assert _register_mcp_servers("test-app", manifest) == ["test-app:srv"]
    assert _deregister_mcp_servers("test-app") == 1
    servers = json.loads(spec_path.read_text(encoding="utf-8"))["mcpServers"]
    assert "test-app:srv" not in servers
    assert servers["kirocrew-core"]["env"]["KIROCREW_HOME"] == str(app_env["home"])


def test_a_relocated_home_reports_an_unresolvable_shared_spec_owner_pin(
    tmp_path, app_env, monkeypatch
):
    from kiro_crew import agent as agent_mod

    spec_path = _share(monkeypatch, tmp_path / "agents")
    manifest = _installed_manifest(tmp_path, app_env)
    monkeypatch.setattr(agent_mod, "managed_mcp_spec_entry", lambda name, **kw: None)

    before = spec_path.read_bytes() if spec_path.exists() else None

    with pytest.raises(OSError, match="cannot resolve the owner pin"):
        _register_mcp_servers("test-app", manifest)

    assert (spec_path.read_bytes() if spec_path.exists() else None) == before


def test_unreadable_spec_provenance_reports_disable_cleanup_incomplete(
    tmp_path, app_env, monkeypatch
):
    from kiro_crew.apps.backend_runtime.registration import _drop_disabled_app_resources
    from kiro_crew.apps.bridges import deregister_app

    spec_path = _share(monkeypatch, tmp_path / "agents")
    manifest = _installed_manifest(tmp_path, app_env)
    assert _register_mcp_servers("test-app", manifest) == ["test-app:srv"]
    worker_path = spec_path.parent / "kirocrew-worker.json"
    worker_path.write_text("{", encoding="utf-8")
    files = _app_files(spec_path.parent)
    before = spec_path.read_bytes()

    result = deregister_app("test-app")

    assert any(error.startswith("agent deregistration failed: ") for error in result.errors)
    assert any(error.startswith("MCP server deregistration failed: ") for error in result.errors)
    assert _drop_disabled_app_resources("test-app") is False
    assert spec_path.read_bytes() == before
    assert worker_path.read_bytes() == b"{"
    assert all(path.exists() for path in files)
    assert "test-app:srv" in json.loads(spec_path.read_text(encoding="utf-8"))["mcpServers"]


def test_an_unreadable_shared_removal_records_a_denied_sel_event(tmp_path, app_env, monkeypatch):
    from kiro_crew import agent as agent_mod

    events = _capture_sel(monkeypatch, agent_mod)
    spec_path = _share(monkeypatch, tmp_path / "agents")
    manifest = _installed_manifest(tmp_path, app_env)
    assert _register_mcp_servers("test-app", manifest) == ["test-app:srv"]
    (spec_path.parent / "kirocrew-worker.json").write_text("{", encoding="utf-8")

    with pytest.raises(OSError, match="cannot verify ownership"):
        _deregister_mcp_servers("test-app")

    denied = [event for event in events if event.get("outcome") == "denied"]
    assert denied == [
        {
            "caller": "system",
            "operation": "agent_home_write",
            "outcome": "denied",
            "source": "derived-spec",
            "resources": str(spec_path.parent),
            "error": "ownership of the shared agent home could not be verified; removal refused",
        }
    ]


def test_a_shared_spec_with_only_another_apps_mcp_entry_skips_empty_agent_sweeps(
    tmp_path, app_env, monkeypatch, caplog
):
    """An unreadable ownership answer does not block a sweep with no app files."""
    from kiro_crew import agent as agent_mod
    from kiro_crew.apps.bridges import _prune_stale_app_resources, deregister_app

    events = _capture_sel(monkeypatch, agent_mod)
    spec_path = _share(monkeypatch, tmp_path / "agents")
    spec_path.write_text(
        json.dumps({"name": "kirocrew", "mcpServers": {"other-app:srv": _SERVER}}),
        encoding="utf-8",
    )
    manifest = _installed_manifest(tmp_path, app_env)

    assert agent_mod._spec_provenance(spec_path.parent, app_env["home"].resolve()) == "unreadable"
    assert deregister_app("test-app").errors == []
    assert [event for event in events if event.get("outcome") == "denied"] == []

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        _prune_stale_app_resources("test-app", manifest, app_env["home"] / "apps" / "test-app")

    assert "Could not prune stale agents for test-app" not in caplog.text
    assert [event for event in events if event.get("outcome") == "denied"] == []


def test_an_unreadable_shared_spec_with_an_app_agent_still_refuses_the_sweep(
    tmp_path, app_env, monkeypatch
):
    """An app agent candidate keeps the ownership guard in front of its unlink."""
    from kiro_crew.apps.bridges import _deregister_agents

    spec_path = _share(monkeypatch, tmp_path / "agents")
    spec_path.write_text(
        json.dumps({"name": "kirocrew", "mcpServers": {"other-app:srv": _SERVER}}),
        encoding="utf-8",
    )
    _installed_manifest(tmp_path, app_env)
    (spec_path.parent / "test-app--dropped.json").write_text(
        json.dumps({"name": "dropped"}), encoding="utf-8"
    )

    with pytest.raises(OSError, match="cannot verify ownership"):
        _deregister_agents("test-app")


def test_a_foreign_pin_settles_ownership_beside_an_unreadable_spec(tmp_path, app_env, monkeypatch):
    from kiro_crew import agent as agent_mod
    from kiro_crew.apps.bridges import _deregister_agents

    spec_path = _share(monkeypatch, tmp_path / "agents")
    spec_path.write_text("{", encoding="utf-8")
    worker_path = spec_path.parent / "kirocrew-worker.json"
    worker_path.write_text(_spec_pinned_to(tmp_path / "someone-elses-home"), encoding="utf-8")
    files = _app_files(spec_path.parent)
    before = {path: path.read_bytes() for path in [spec_path, worker_path, *files]}

    assert agent_mod._spec_provenance(spec_path.parent, app_env["home"].resolve()) == "foreign"
    assert _deregister_agents("test-app") == 0
    assert {path: path.read_bytes() for path in before} == before


def test_a_utf8_bom_spec_reads_self_pin_as_mine_and_foreign_pin_as_foreign(
    tmp_path, app_env, monkeypatch
):
    from kiro_crew import agent as agent_mod

    spec_path = _share(monkeypatch, tmp_path / "agents")
    own_home = app_env["home"].resolve()

    spec_path.write_bytes(codecs.BOM_UTF8 + _spec_pinned_to(own_home).encode("utf-8"))
    assert agent_mod._spec_provenance(spec_path.parent, own_home) == "mine"

    spec_path.write_bytes(
        codecs.BOM_UTF8 + _spec_pinned_to(tmp_path / "someone-elses-home").encode("utf-8")
    )
    assert agent_mod._spec_provenance(spec_path.parent, own_home) == "foreign"


def test_a_default_home_spec_settles_a_relocated_homes_removal_as_foreign(
    tmp_path, app_env, monkeypatch
):
    """The default-home writer pins no ``KIROCREW_HOME``; a relocated home reads its
    specs as another home's, so disabling an app there is a settled no-op, not an
    error the health watch retries forever."""
    from kiro_crew.apps.backend_runtime.registration import _drop_disabled_app_resources
    from kiro_crew.apps.bridges import deregister_app

    spec_path = _share(monkeypatch, tmp_path / "agents")
    default_written = {
        "name": "kirocrew",
        "mcpServers": {"kirocrew-core": {"command": "kirocrew"}, "test-app:srv": dict(_SERVER)},
    }
    spec_path.write_text(json.dumps(default_written, indent=2) + "\n", encoding="utf-8")
    _installed_manifest(tmp_path, app_env)
    files = _app_files(spec_path.parent)
    before = {path: path.read_bytes() for path in [spec_path, *files]}

    result = deregister_app("test-app")

    assert result.errors == []
    assert _drop_disabled_app_resources("test-app") is True
    assert {path: path.read_bytes() for path in before} == before


def test_an_unreadable_shared_sibling_leaves_registration_unlanded_and_audited(
    tmp_path, app_env, monkeypatch
):
    import kiro_crew.apps.backend as backend_mod
    from kiro_crew import agent as agent_mod

    spec_path = _share(monkeypatch, tmp_path / "agents")
    manifest = _installed_manifest(tmp_path, app_env)
    assert _register_mcp_servers("test-app", manifest) == ["test-app:srv"]
    events = _capture_sel(monkeypatch, agent_mod)
    worker_path = spec_path.parent / "kirocrew-worker.json"
    worker_path.write_text("{", encoding="utf-8")
    before = {spec_path: spec_path.read_bytes(), worker_path: worker_path.read_bytes()}

    assert backend_mod._gate_mcp_registration("test-app", 9170, healthy=True) is False
    assert {path: path.read_bytes() for path in before} == before
    denied = [event for event in events if event.get("outcome") == "denied"]
    assert len(denied) == 1
    assert denied[0]["operation"] == "agent_home_write"


def test_an_app_only_shared_spec_keeps_disable_cleanup_retryable(tmp_path, app_env, monkeypatch):
    from kiro_crew import agent as agent_mod
    from kiro_crew.apps.backend_runtime.registration import _drop_disabled_app_resources
    from kiro_crew.apps.bridges import deregister_app

    spec_path = _share(monkeypatch, tmp_path / "agents")
    spec_path.write_text(
        json.dumps({"name": "kirocrew", "mcpServers": {"test-app:srv": dict(_SERVER)}}),
        encoding="utf-8",
    )
    _installed_manifest(tmp_path, app_env)
    before = spec_path.read_bytes()

    assert agent_mod._spec_provenance(spec_path.parent, app_env["home"].resolve()) == "unreadable"
    result = deregister_app("test-app")

    assert any(error.startswith("MCP server deregistration failed: ") for error in result.errors)
    assert _drop_disabled_app_resources("test-app") is False
    assert spec_path.read_bytes() == before


@pytest.mark.parametrize("env_value", [[], None, "x"])
def test_a_non_object_managed_env_keeps_disable_cleanup_retryable(
    tmp_path, app_env, monkeypatch, env_value
):
    from kiro_crew import agent as agent_mod
    from kiro_crew.apps.backend_runtime.registration import _drop_disabled_app_resources
    from kiro_crew.apps.bridges import deregister_app

    spec_path = _share(monkeypatch, tmp_path / "agents")
    spec_path.write_text(
        json.dumps(
            {
                "name": "kirocrew",
                "mcpServers": {
                    "kirocrew-core": {"command": "kirocrew", "env": env_value},
                    "test-app:srv": dict(_SERVER),
                },
            }
        ),
        encoding="utf-8",
    )
    _installed_manifest(tmp_path, app_env)
    before = spec_path.read_bytes()

    assert agent_mod._spec_provenance(spec_path.parent, app_env["home"].resolve()) == "unreadable"
    result = deregister_app("test-app")

    assert any(error.startswith("MCP server deregistration failed: ") for error in result.errors)
    assert _drop_disabled_app_resources("test-app") is False
    assert spec_path.read_bytes() == before
    assert "test-app:srv" in json.loads(spec_path.read_text(encoding="utf-8"))["mcpServers"]


def test_a_default_home_instance_still_registers_app_mcp_servers(tmp_path, app_env, monkeypatch):
    from kiro_crew.config import paths

    # An override equal to the default home IS the default-home instance.
    monkeypatch.setattr(paths, "_resolve_default_home", lambda: app_env["home"].resolve())
    spec_path = _share(monkeypatch, tmp_path / "agents")
    spec_path.write_text(json.dumps({"name": "kirocrew"}), encoding="utf-8")
    manifest = _installed_manifest(tmp_path, app_env)

    assert _register_mcp_servers("test-app", manifest) == ["test-app:srv"]
    assert "test-app:srv" in json.loads(spec_path.read_text(encoding="utf-8"))["mcpServers"]


def test_the_isolated_agents_dir_still_accepts_app_mcp_registration(tmp_path, app_env, monkeypatch):
    """``<data home>/kiro/agents`` is the one agents dir a non-default home owns
    outright; the guard exempts it before reading any spec's provenance."""
    spec_path = _share(monkeypatch, isolated_agents_dir(app_env["home"].resolve()))
    spec_path.write_text(_spec_pinned_to(tmp_path / "someone-elses-home"), encoding="utf-8")
    manifest = _installed_manifest(tmp_path, app_env)

    assert _register_mcp_servers("test-app", manifest) == ["test-app:srv"]
    assert "test-app:srv" in json.loads(spec_path.read_text(encoding="utf-8"))["mcpServers"]


def _app_files(agents_dir: Path) -> list[Path]:
    """One stale app agent spec and one stale launch copy for ``test-app``."""
    from kiro_crew.apps import agent_launch
    from kiro_crew.apps.agent_launch import app_agent_launch_name

    spec = agents_dir / "test-app--dropped.json"
    spec.write_text(json.dumps({"name": "dropped"}), encoding="utf-8")
    launch = agents_dir / f"{app_agent_launch_name('test-app', 'dropped')}.json"
    launch.write_text(
        json.dumps({"name": launch.stem, "description": agent_launch.OWNER_MARKER}),
        encoding="utf-8",
    )
    return [spec, launch]


def test_a_foreign_owned_shared_dir_keeps_app_agent_files_through_deregistration(
    tmp_path, app_env, monkeypatch
):
    """The boot reconcile deregisters every app this INSTANCE denies or disabled; on
    a foreign home that would delete the owner's live agent specs."""
    from kiro_crew.apps.bridges import _deregister_agents

    spec_path = _share(monkeypatch, tmp_path / "agents")
    spec_path.write_text(_spec_pinned_to(tmp_path / "someone-elses-home"), encoding="utf-8")
    files = _app_files(spec_path.parent)

    assert _deregister_agents("test-app") == 0
    assert all(f.exists() for f in files)


def test_a_foreign_owned_shared_dir_keeps_app_agent_files_through_the_upgrade_prune(
    tmp_path, app_env, monkeypatch
):
    from kiro_crew.apps.bridges import _prune_stale_app_resources

    spec_path = _share(monkeypatch, tmp_path / "agents")
    spec_path.write_text(_spec_pinned_to(tmp_path / "someone-elses-home"), encoding="utf-8")
    manifest = _installed_manifest(tmp_path, app_env)
    files = _app_files(spec_path.parent)

    _prune_stale_app_resources("test-app", manifest, app_env["home"] / "apps" / "test-app")

    assert all(f.exists() for f in files)


def test_a_default_home_instance_still_prunes_dropped_app_agents(tmp_path, app_env, monkeypatch):
    from kiro_crew.apps.bridges import _prune_stale_app_resources
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "_resolve_default_home", lambda: app_env["home"].resolve())
    spec_path = _share(monkeypatch, tmp_path / "agents")
    spec_path.write_text(json.dumps({"name": "kirocrew"}), encoding="utf-8")
    manifest = _installed_manifest(tmp_path, app_env)
    files = _app_files(spec_path.parent)

    _prune_stale_app_resources("test-app", manifest, app_env["home"] / "apps" / "test-app")

    assert not any(f.exists() for f in files)


def test_disabling_an_app_on_a_foreign_owned_shared_dir_completes_without_deleting(
    tmp_path, app_env, monkeypatch
):
    """This home registered nothing there, so there is nothing of its own to remove:
    the disable completes once instead of failing on every CLI run and watch sweep."""
    from kiro_crew.apps.backend_runtime.registration import _drop_disabled_app_resources
    from kiro_crew.apps.bridges import deregister_app

    spec_path = _share(monkeypatch, tmp_path / "agents")
    spec_path.write_text(_spec_pinned_to(tmp_path / "someone-elses-home"), encoding="utf-8")
    files = _app_files(spec_path.parent)

    result = deregister_app("test-app")

    assert result.errors == []
    assert result.agents == ["removed 0 agent(s)"]
    assert _drop_disabled_app_resources("test-app") is True
    assert all(f.exists() for f in files)


def test_the_ownership_check_and_every_delete_of_a_deregistration_share_the_spec_lock(
    tmp_path, app_env, monkeypatch
):
    """Ownership must not change between the guard's answer and an unlink."""
    import contextlib

    from kiro_crew import agent as agent_mod
    from kiro_crew.apps import agent_launch
    from kiro_crew.apps.bridges import _deregister_agents
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "_resolve_default_home", lambda: app_env["home"].resolve())
    spec_path = _share(monkeypatch, tmp_path / "agents")
    spec_path.write_text(json.dumps({"name": "kirocrew"}), encoding="utf-8")
    files = _app_files(spec_path.parent)

    held = []
    seen = []
    real_lock = agent_mod.agents_spec_lock
    real_guard = agent_mod._declined_foreign_spec_removal
    real_remove = agent_launch.remove_app_agent_launches

    @contextlib.contextmanager
    def recording_lock(agents_dir):
        with real_lock(agents_dir):
            held.append(True)
            try:
                yield
            finally:
                held.pop()

    def recording_guard(path):
        seen.append(("guard", bool(held)))
        return real_guard(path)

    def recording_remove(*args, **kwargs):
        seen.append(("launches", bool(held)))
        return real_remove(*args, **kwargs)

    monkeypatch.setattr(agent_mod, "agents_spec_lock", recording_lock)
    monkeypatch.setattr(agent_mod, "_declined_foreign_spec_removal", recording_guard)
    monkeypatch.setattr(agent_launch, "remove_app_agent_launches", recording_remove)

    assert _deregister_agents("test-app") == 2

    assert seen == [("guard", True), ("launches", True)]
    assert not any(f.exists() for f in files)


def test_an_agent_spec_lock_that_cannot_be_taken_still_lets_boot_revoke_a_denied_apps_skills(
    tmp_path, app_env, monkeypatch
):
    """A lock the sweep cannot open raises, but must not stop the boot reconcile
    from revoking the denied app's other resources."""
    import contextlib

    import kiro_crew.apps.backend as backend_mod
    from kiro_crew import agent as agent_mod
    from kiro_crew.apps.bridges import _deregister_agents, _register_skills

    manifest = _installed_manifest(tmp_path, app_env)
    _register_skills("test-app", manifest, app_env["home"] / "apps" / "test-app")
    assert _register_mcp_servers("test-app", manifest) == ["test-app:srv"]
    skill_link = app_env["home"] / "skills" / "test-app" / "my-skill"
    assert skill_link.exists()
    assert (
        "test-app:srv"
        in json.loads((tmp_path / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    )
    files = _app_files(app_env["kiro_agents"])

    @contextlib.contextmanager
    def unopenable_lock(agents_dir):
        raise PermissionError(
            13,
            "Permission denied",
            str(agents_dir / ".kirocrew-agents.lock"),
        )
        yield  # pragma: no cover

    monkeypatch.setattr(agent_mod, "agents_spec_lock", unopenable_lock)
    with pytest.raises(PermissionError, match="Permission denied"):
        _deregister_agents("test-app")

    monkeypatch.setattr(
        backend_mod,
        "list_apps",
        lambda **_kw: [{"name": "test-app", "enabled": True, "manifest": {}}],
    )
    monkeypatch.setattr(
        "kiro_crew.apps.manager._app_activation_denied", lambda _name, **_kw: "denied"
    )
    monkeypatch.setattr(
        backend_mod, "start_app_backend", lambda *_a, **_k: pytest.fail("denied app started")
    )

    backend_mod.vet_enabled_apps()

    assert not skill_link.exists()
    assert (
        "test-app:srv"
        not in json.loads((tmp_path / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    )
    assert all(f.exists() for f in files)


def test_an_unavailable_agent_spec_lock_does_not_block_disable_without_agent_files(
    app_env, monkeypatch
):
    """A no-op agent sweep skips a lock that another process cannot open."""
    import contextlib

    from kiro_crew import agent as agent_mod
    from kiro_crew.apps.bridges import _deregister_agents, deregister_app

    @contextlib.contextmanager
    def unopenable_lock(agents_dir):
        raise PermissionError(
            13,
            "Permission denied",
            str(agents_dir / ".kirocrew-agents.lock"),
        )
        yield  # pragma: no cover

    monkeypatch.setattr(agent_mod, "agents_spec_lock", unopenable_lock)

    assert _deregister_agents("test-app") == 0
    assert deregister_app("test-app").errors == []


def test_an_unavailable_agent_spec_lock_reports_disable_cleanup_incomplete(app_env, monkeypatch):
    import contextlib

    from kiro_crew import agent as agent_mod
    from kiro_crew.apps.backend_runtime.registration import _drop_disabled_app_resources
    from kiro_crew.apps.bridges import deregister_app

    _app_files(app_env["kiro_agents"])

    @contextlib.contextmanager
    def unopenable_lock(agents_dir):
        raise PermissionError(
            13,
            "Permission denied",
            str(agents_dir / ".kirocrew-agents.lock"),
        )
        yield  # pragma: no cover

    monkeypatch.setattr(agent_mod, "agents_spec_lock", unopenable_lock)

    result = deregister_app("test-app")

    assert len(result.errors) == 1
    assert result.errors[0].startswith("agent deregistration failed: ")
    assert _drop_disabled_app_resources("test-app") is False


def test_an_unavailable_agent_spec_lock_does_not_skip_the_stale_mcp_prune(
    tmp_path, app_env, monkeypatch, caplog
):
    import contextlib

    from kiro_crew import agent as agent_mod
    from kiro_crew.apps.bridges import _prune_stale_app_resources

    manifest = _installed_manifest(tmp_path, app_env)
    assert _register_mcp_servers("test-app", manifest) == ["test-app:srv"]
    manifest.mcpServers = {}
    (app_env["kiro_agents"] / "test-app--dropped.json").write_text("{}", encoding="utf-8")

    @contextlib.contextmanager
    def unopenable_lock(agents_dir):
        raise PermissionError(
            13,
            "Permission denied",
            str(agents_dir / ".kirocrew-agents.lock"),
        )
        yield  # pragma: no cover

    monkeypatch.setattr(agent_mod, "agents_spec_lock", unopenable_lock)

    _prune_stale_app_resources("test-app", manifest, app_env["home"] / "apps" / "test-app")

    servers = json.loads((tmp_path / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert "test-app:srv" not in servers
    assert "Could not prune stale agents for test-app" in caplog.text


def _default_home_in_a_linked_worktree(tmp_path, app_env, monkeypatch) -> tuple[Path, list[Path]]:
    """A default-home gateway run from a linked worktree, with ``test-app`` registered.

    The shared spec carries the app's MCP entry and no ``KIROCREW_HOME`` pin (the
    default-home writer's signature), and the agents dir holds the app's agent spec,
    its launch copy and its template record.
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "_resolve_default_home", lambda: app_env["home"].resolve())
    spec_path = _share(monkeypatch, tmp_path / "agents")
    monkeypatch.setattr(agent_mod, "_in_linked_git_worktree", lambda _checkout: True)
    _installed_manifest(tmp_path, app_env)
    spec = {"name": "kirocrew", "mcpServers": {"test-app:srv": dict(_SERVER)}}
    spec_path.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
    template = spec_path.parent / "test-app--dropped.template"
    template.write_text("{}", encoding="utf-8")
    return spec_path, [*_app_files(spec_path.parent), template]


def test_a_default_home_gateway_in_a_linked_worktree_revokes_a_denied_app(
    tmp_path, app_env, monkeypatch
):
    """The boot revocation of a denied app removes this home's own entries even from
    a linked worktree: a removal pins nothing of the worktree into the shared specs."""
    import kiro_crew.apps.backend as backend_mod

    spec_path, files = _default_home_in_a_linked_worktree(tmp_path, app_env, monkeypatch)
    monkeypatch.setattr(
        backend_mod,
        "list_apps",
        lambda **_kw: [{"name": "test-app", "enabled": True, "manifest": {}}],
    )
    monkeypatch.setattr(
        "kiro_crew.apps.manager._app_activation_denied", lambda _name, **_kw: "denied"
    )
    monkeypatch.setattr(
        backend_mod, "start_app_backend", lambda *_a, **_k: pytest.fail("denied app started")
    )

    backend_mod.vet_enabled_apps()

    assert not any(f.exists() for f in files)
    assert "test-app:srv" not in json.loads(spec_path.read_text(encoding="utf-8"))["mcpServers"]


def test_a_default_home_gateway_in_a_linked_worktree_writes_app_entries(
    tmp_path, app_env, monkeypatch
):
    """The app MCP writer asks only ownership, so a default-home worktree keeps
    mainline behavior and writes the app's entry into its shared spec."""
    spec_path, _files = _default_home_in_a_linked_worktree(tmp_path, app_env, monkeypatch)
    manifest = AppManifest.from_json_file(
        app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME
    )

    assert _register_mcp_servers("test-app", manifest) == ["test-app:srv"]
    assert "test-app:srv" in json.loads(spec_path.read_text(encoding="utf-8"))["mcpServers"]


def test_a_default_home_worktree_scrubs_a_dead_http_entry_on_health_demotion(
    tmp_path, app_env, monkeypatch
):
    import kiro_crew.apps.backend as backend_mod
    import kiro_crew.apps.bridges as bridges_mod
    from kiro_crew import agent as agent_mod
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "_resolve_default_home", lambda: app_env["home"].resolve())
    spec_path = _share(monkeypatch, tmp_path / "agents")
    monkeypatch.setattr(agent_mod, "_in_linked_git_worktree", lambda _checkout: True)
    install_app(
        _make_app_source(
            tmp_path,
            mcpServers={"srv": {"url": "http://127.0.0.1:9100/mcp"}},
            backend={"entryPoint": "backend.py", "port": "auto"},
        )
    )
    surviving = {"command": "echo", "args": ["still-live"]}
    spec_path.write_text(
        json.dumps(
            {
                "name": "kirocrew",
                "mcpServers": {
                    "test-app:srv": {"url": "http://127.0.0.1:9100/mcp"},
                    "other:survives": surviving,
                },
                "tools": ["@test-app:srv", "@other:survives"],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(backend_mod, "_app_enabled_state", lambda _name: True)
    monkeypatch.setattr(bridges_mod, "refresh_app_agents", lambda *_args, **_kwargs: [])

    assert backend_mod._gate_mcp_registration("test-app", 9100, healthy=False) is True

    written = json.loads(spec_path.read_text(encoding="utf-8"))
    assert "test-app:srv" not in written["mcpServers"]
    assert written["mcpServers"]["other:survives"] == surviving
    assert written["tools"] == ["@other:survives"]


def test_a_default_home_worktree_health_scrub_rewrites_the_remaining_stdio_entry(
    tmp_path, app_env, monkeypatch
):
    import kiro_crew.apps.backend as backend_mod
    import kiro_crew.apps.bridges as bridges_mod
    from kiro_crew import agent as agent_mod
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "_resolve_default_home", lambda: app_env["home"].resolve())
    spec_path = _share(monkeypatch, tmp_path / "agents")
    monkeypatch.setattr(agent_mod, "_in_linked_git_worktree", lambda _checkout: True)
    install_app(
        _make_app_source(
            tmp_path,
            mcpServers={
                "http": {"url": "http://127.0.0.1:9100/mcp"},
                "stdio": {"command": "python3", "args": ["-m", "server"]},
            },
            backend={"entryPoint": "backend.py", "port": "auto"},
        )
    )
    on_disk_stdio = {
        "command": "/owner/bin/python",
        "args": ["-m", "owner_server"],
        "env": {"OWNER": "main"},
    }
    spec_path.write_text(
        json.dumps(
            {
                "name": "kirocrew",
                "mcpServers": {
                    "test-app:http": {"url": "http://127.0.0.1:9100/mcp"},
                    "test-app:stdio": on_disk_stdio,
                },
                "tools": ["@test-app:http", "@test-app:stdio"],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(backend_mod, "_app_enabled_state", lambda _name: True)
    monkeypatch.setattr(bridges_mod, "refresh_app_agents", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(
        bridges_mod,
        "resolve_stdio_command",
        lambda cfg, app_root=None: {**cfg, "command": "/worktree/bin/python"},
    )

    assert backend_mod._gate_mcp_registration("test-app", 9100, healthy=False) is True

    written = json.loads(spec_path.read_text(encoding="utf-8"))
    assert "test-app:http" not in written["mcpServers"]
    assert written["mcpServers"]["test-app:stdio"]["command"] == "/worktree/bin/python"
    assert written["mcpServers"]["test-app:stdio"]["args"] == ["-m", "server"]
    assert written["mcpServers"]["test-app:stdio"]["x-kirocrew-app-source"] == "test-app:stdio"
    assert written["tools"] == ["@test-app:stdio"]


def test_an_admitted_removal_from_the_shared_dir_is_audited_as_allowed(
    tmp_path, app_env, monkeypatch
):
    """Every admitted shared-home permission decision leaves a SEL record, removals too:
    a default-home gateway's deregistration records one ``allowed`` event per sweep."""
    from kiro_crew import agent as agent_mod
    from kiro_crew.apps.bridges_agents import _deregister_agents

    spec_path, _files = _default_home_in_a_linked_worktree(tmp_path, app_env, monkeypatch)
    events = _capture_sel(monkeypatch, agent_mod)

    assert _deregister_mcp_servers("test-app") == 1
    assert _deregister_agents("test-app") > 0

    writes = [e for e in events if e.get("operation") == "agent_home_write"]
    assert [e["outcome"] for e in writes] == ["allowed", "allowed"]
    assert all(e["resources"] == str(spec_path.parent) for e in writes)

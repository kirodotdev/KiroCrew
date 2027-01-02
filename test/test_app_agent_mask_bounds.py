"""The bounds of an app agent's masks: what they never widen, and where they must hold.

Each case pins one rule of ``acp.launch_app_masks`` and the plan layer it feeds
(``sandbox_app_layer``):

* writes open only where the operator's read-only layer, as the plan applies it (the
  deepest accepted rule decides), and the app's ``agentWritableDirs`` both allow them;
  another app's ``data/`` opens only inside a listed folder, and the session's scratch
  window stays writable on Seatbelt under the app's read-only home;
* a listed writable folder is created without following a link, and never where the
  operator keeps the tree read-only;
* a tier exposure inside a folder a caller hides is not handed back;
* a hidden socket, and the gateway's ssh-agent socket wherever it sits, is denied by
  the backend's socket control;
* a hidden file with a second hard link, a named pipe, or a hide entry that resolves
  over the data home or a policy file, refuses the spawn, and a host that cannot mask
  refuses before any path is compared;
* a scheduled run binds the app whose registration writes the spec that runs, keeps it
  when the manifest is unreadable, and lets it go when its claim fails; a name two
  unpinned files claim refuses the run only when one of them is an app's; the per-test
  reset clears it;
* an app-masked process is judged confined for the shared MCP servers, and the sharing
  check reads no manifest while the provider is built;
* the edition's masks are judged at the tier the app raises the spawn to.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.apps import agent_home_masks, agent_launch
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.platform.interfaces import SpawnIdentity

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")


def _app(**keys: object) -> AppManifest:
    return AppManifest.from_dict({"name": "demo", "version": "1.0.0", **keys})


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    home = (tmp_path / "home").resolve()
    (home / "work").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    monkeypatch.delenv("KIROCREW_SECURITY_POLICY", raising=False)
    monkeypatch.delenv("KIROCREW_ADMISSION_POLICY", raising=False)
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: True)
    return home


@pytest.fixture
def served(monkeypatch):
    """Bind ``app-sess`` to app ``demo``'s agent; ``served["manifest"]`` is its manifest."""
    box: dict[str, object] = {}
    monkeypatch.setattr(agent_home_masks, "_registration_manifest", lambda app: box["manifest"])
    agent_launch.bind_session_app_agent("app-sess", "demo", "builder")
    yield box
    agent_launch.unbind_session_app_agent("app-sess")


def _resolve(project_folder: str = ""):
    from kiro_crew.acp.launch_app_masks import resolve_app_home_masks

    return resolve_app_home_masks(SpawnIdentity("app-sess"), "off", project_folder)


def _plan(backend: str, **kwargs):
    from kiro_crew import sandbox_argv, sandbox_plan

    return sandbox_argv._spawn_plan(
        getattr(sandbox_plan, f"BACKEND_{backend.upper()}"), "standard", **kwargs
    )


class TestTheTwoWritePolicies:
    @pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
    def test_an_app_folder_under_an_operator_read_only_folder_stays_read_only(
        self, home, backend, monkeypatch
    ):
        from kiro_crew import sandbox
        from kiro_crew.sandbox_app_layer import AppLayer

        projects = home / "projects"
        (projects / "cache").mkdir(parents=True)
        monkeypatch.setattr(sandbox, "configured_readonly_layer", lambda: ((str(projects),), ()))
        plan = _plan(backend, app_layer=AppLayer(write_dirs=(str(projects / "cache"),)))
        assert str(projects) in plan.operator_readonly
        assert str(projects / "cache") not in plan.operator_writable

    @pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
    def test_an_operator_exception_opens_only_what_the_app_also_lists(
        self, home, backend, monkeypatch
    ):
        from kiro_crew import sandbox
        from kiro_crew.sandbox_app_layer import AppLayer

        data = home / "data"
        (data / "open").mkdir(parents=True)
        monkeypatch.setattr(
            sandbox,
            "configured_readonly_layer",
            lambda: ((str(data),), (str(data / "open"),)),
        )
        work = str(home / "work")
        plan = _plan(backend, app_layer=AppLayer(write_dirs=(work,)))
        assert str(data / "open") not in plan.operator_writable
        assert work in plan.operator_writable
        listed = _plan(backend, app_layer=AppLayer(write_dirs=(work, str(data / "open"))))
        assert str(data / "open") in listed.operator_writable
        # A spawn that is not an app agent's keeps the operator's exception.
        assert str(data / "open") in _plan(backend).operator_writable

    def test_the_scratch_window_stays_writable_on_seatbelt(self, home):
        from kiro_crew.sandbox_app_layer import AppLayer

        window = home / ".kiro" / "crew" / "scratch" / "app-sess-window"
        window.mkdir(parents=True)
        plan = _plan(
            "seatbelt",
            app_layer=AppLayer(write_dirs=(str(home / "work"),)),
            extra_private_dirs=(str(window),),
        )
        assert str(home) in plan.operator_readonly
        assert str(window) in plan.operator_writable
        # Without the app's read-only home, the window needs no write exception.
        assert (
            str(window)
            not in _plan("seatbelt", extra_private_dirs=(str(window),)).operator_writable
        )

    @pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
    def test_a_read_only_folder_nested_in_an_operator_exception_stays_read_only(
        self, home, backend, monkeypatch
    ):
        from kiro_crew import sandbox
        from kiro_crew.sandbox_app_layer import AppLayer

        projects = home / "projects"
        build = projects / "build"
        releases = build / "releases"
        (releases / "cache").mkdir(parents=True)
        (build / "cache").mkdir()
        monkeypatch.setattr(
            sandbox,
            "configured_readonly_layer",
            lambda: ((str(projects), str(releases)), (str(build),)),
        )
        listed = (str(releases / "cache"), str(build / "cache"))
        plan = _plan(backend, app_layer=AppLayer(write_dirs=listed))
        assert str(releases / "cache") not in plan.operator_writable
        assert str(build / "cache") in plan.operator_writable

    @pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
    def test_an_exception_the_plan_refuses_opens_no_app_folder(self, home, backend, monkeypatch):
        from kiro_crew import sandbox
        from kiro_crew.sandbox_app_layer import AppLayer

        projects = home / "projects"
        (projects / "cache").mkdir(parents=True)
        # An exception equal to its read-only entry is refused by the plan.
        monkeypatch.setattr(
            sandbox, "configured_readonly_layer", lambda: ((str(projects),), (str(projects),))
        )
        plan = _plan(backend, app_layer=AppLayer(write_dirs=(str(projects / "cache"),)))
        assert str(projects / "cache") not in plan.operator_writable

    @pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
    def test_an_exception_the_crew_guards_refuse_opens_no_app_folder(
        self, home, backend, monkeypatch
    ):
        from kiro_crew import sandbox
        from kiro_crew.sandbox_app_layer import AppLayer

        (home / ".config" / "gh").mkdir(parents=True)
        (home / ".config" / "build").mkdir()
        # ``.config`` holds the strict tier's hidden ``.config/gh``: the plan refuses it.
        monkeypatch.setattr(
            sandbox, "configured_readonly_layer", lambda: ((str(home),), (str(home / ".config"),))
        )
        assert str(home / ".config") not in _plan_at(backend, "strict").operator_writable
        build = str(home / ".config" / "build")
        plan = _plan_at(backend, "strict", app_layer=AppLayer(write_dirs=(build,)))
        assert build not in plan.operator_writable

    def test_another_apps_data_folder_opens_only_inside_a_listed_folder(self, home):
        from kiro_crew.sandbox_app_layer import AppLayer, joint_write_layer

        data = str(home / ".kiro" / "crew" / "apps" / "other" / "data")
        work = str(home / "work")

        def joint(layer):
            return joint_write_layer(
                layer,
                (),
                (data,),
                held=lambda path, roots: any(
                    path == r or path.startswith(r.rstrip("/") + "/") for r in roots
                ),
                operator_allows=lambda path: True,
                app_roots=(),
            )

        assert joint(AppLayer(write_dirs=(work,))).app_exceptions == ()
        listed = joint(AppLayer(write_dirs=(work, str(home / ".kiro" / "crew" / "apps"))))
        assert listed.app_exceptions == (data,)
        assert joint(AppLayer()).app_exceptions == (data,)

    def test_a_listed_folder_inside_an_apps_data_folder_is_writable(self, home):
        from kiro_crew.sandbox_app_layer import AppLayer, joint_write_layer

        app = str(home / ".kiro" / "crew" / "apps" / "other")
        data = app + "/data"

        def held(path, roots):
            return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)

        joint = joint_write_layer(
            AppLayer(write_dirs=(data + "/cache", app + "/code")),
            (),
            (data,),
            held=held,
            operator_allows=lambda path: True,
            app_roots=(app,),
        )
        # The app's code stays read-only; its writable ``data/`` still opens the folder.
        assert joint.app_writes == (data + "/cache",)
        _install("other")
        (home / ".kiro" / "crew" / "apps" / "other" / "data" / "cache").mkdir(parents=True)
        for backend in ("namespace", "seatbelt"):
            plan = _plan(backend, app_layer=AppLayer(write_dirs=(data + "/cache",)))
            assert app in plan.operator_readonly
            assert data + "/cache" in plan.operator_writable


class TestExposures:
    def test_an_app_hidden_folder_takes_the_tiers_exposure_inside_it(self, home):
        (home / ".aws").mkdir()
        (home / ".aws" / "config").write_text("[default]\n")
        exposed = str(home / ".aws" / "config")
        plain = _plan_at("namespace", "cc")
        assert exposed in [path for path, _name in plain.expose]
        hidden = _plan_at("namespace", "cc", extra_hidden_dirs=(str(home / ".aws"),))
        assert exposed not in [path for path, _name in hidden.expose]

    def test_an_app_hidden_folder_takes_the_adapters_exposure_inside_it(self, home, served):
        from kiro_crew.acp.launch import LaunchRequest
        from kiro_crew.acp.launch_app_masks import apply_app_home_masks

        (home / ".aws").mkdir()
        (home / ".aws" / "config").write_text("[default]\n")
        kept = str(home / ".ssh" / "known_hosts")

        async def _env(env, binary):
            return env

        request = LaunchRequest(
            argv=["agent"],
            backend="codex",
            sandbox_mode="cc",
            extra_env={},
            scratch_label="app-sess",
            env_before_scrub=_env,
            # The adapter hides ``.aws`` itself and exposes its config: only the app's
            # own ``hide`` entry takes that exposure away.
            extra_hidden_dirs=(str(home / ".aws"),),
            extra_expose_files=(str(home / ".aws" / "config"), kept),
            identity=SpawnIdentity("app-sess"),
        )
        served["manifest"] = _app(agentHomeMasks={"hide": [".cache"]})
        (home / ".cache").mkdir()
        unmasked, _masks = asyncio.run(apply_app_home_masks(request, False))
        assert unmasked.extra_expose_files == request.extra_expose_files
        served["manifest"] = _app(agentHomeMasks={"hide": [".aws"]})
        masked, _masks = asyncio.run(apply_app_home_masks(request, False))
        assert masked.extra_expose_files == (kept,)


def _plan_at(backend: str, tier: str, **kwargs):
    from kiro_crew import sandbox_argv, sandbox_plan

    return sandbox_argv._spawn_plan(
        getattr(sandbox_plan, f"BACKEND_{backend.upper()}"), tier, **kwargs
    )


class TestTheWriteFolders:
    def test_a_listed_folder_behind_a_link_out_of_the_home_is_never_created(
        self, home, served, tmp_path
    ):
        external = tmp_path / "external"
        external.mkdir()
        (home / ".cache").symlink_to(external)
        served["manifest"] = _app(agentWritableDirs=[".cache/tool"])
        masks = _resolve(str(home / "work"))
        assert not (external / "tool").exists()
        assert masks.write_dirs == (str(home / "work"),)

    def test_a_listed_folder_behind_a_link_to_a_sibling_is_not_writable(self, home, served):
        (home / "sibling").mkdir()
        (home / ".cache").symlink_to(home / "sibling")
        served["manifest"] = _app(agentWritableDirs=[".cache/tool"])
        masks = _resolve(str(home / "work"))
        assert not (home / "sibling" / "tool").exists()
        assert masks.write_dirs == (str(home / "work"),)

    def test_a_listed_folder_in_an_operator_read_only_folder_is_not_created(
        self, home, served, monkeypatch
    ):
        from kiro_crew import sandbox

        (home / "projects").mkdir()
        monkeypatch.setattr(
            sandbox, "configured_readonly_layer", lambda: ((str(home / "projects"),), ())
        )
        served["manifest"] = _app(agentWritableDirs=["projects/cache"])
        masks = _resolve(str(home / "work"))
        assert not (home / "projects" / "cache").exists()
        assert masks.write_dirs == (str(home / "work"),)

    def test_a_listed_folder_in_an_exception_the_plan_refuses_is_not_created(
        self, home, served, monkeypatch
    ):
        from kiro_crew import sandbox

        (home / ".config" / "gh").mkdir(parents=True)
        monkeypatch.setattr(
            sandbox, "configured_readonly_layer", lambda: ((str(home),), (str(home / ".config"),))
        )
        served["manifest"] = _app(agentWritableDirs=[".config/build"])
        from kiro_crew.acp.launch_app_masks import resolve_app_home_masks

        masks = resolve_app_home_masks(SpawnIdentity("app-sess"), "strict", str(home / "work"))
        assert not (home / ".config" / "build").exists()
        assert masks.write_dirs == (str(home / "work"),)

    def test_a_plain_listed_folder_is_created_and_writable(self, home, served):
        served["manifest"] = _app(agentWritableDirs=[".cache/tool"])
        masks = _resolve(str(home / "work"))
        assert (home / ".cache" / "tool").is_dir()
        assert masks.write_dirs == (str(home / "work"), str(home / ".cache" / "tool"))


@pytest.fixture
def short_home(short_sock_dir, monkeypatch) -> Path:
    """A home short enough to bind a socket in, set up as :func:`home` is."""
    home = (short_sock_dir / "h").resolve()
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: True)
    return home


def _listen(path: Path) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(path))
    return sock


class TestSockets:
    def test_a_declared_home_socket_is_masked_as_a_socket(self, short_home, served):
        sock = _listen(short_home / "agent.sock")
        try:
            served["manifest"] = _app(agentHomeMasks={"hide": ["agent.sock"]})
            masks = _resolve()
            assert masks.hidden_sockets == (str(short_home / "agent.sock"),)
            assert masks.hidden_files == ()
            assert masks.wrap_options()["extra_hidden_sockets"] == masks.hidden_sockets
        finally:
            sock.close()

    def test_a_gateway_socket_in_a_shared_temp_folder_is_masked_itself(
        self, short_home, served, short_sock_dir, monkeypatch
    ):
        from kiro_crew import platform_compat_native

        shared = short_sock_dir / "t"
        shared.mkdir()
        monkeypatch.setattr(platform_compat_native, "SHARED_TEMP_DIRS", (str(shared),))
        sock = _listen(shared / "a.1")
        try:
            monkeypatch.setenv("SSH_AUTH_SOCK", str(shared / "a.1"))
            served["manifest"] = _app(agentHomeMasks={"hide": [".netrc"]})
            masks = _resolve()
            assert str(shared.resolve()) not in masks.hidden_dirs
            assert masks.hidden_sockets == (str((shared / "a.1").resolve()),)
        finally:
            sock.close()

    def test_a_gateway_socket_in_its_own_folder_is_masked_both_ways(
        self, short_home, served, short_sock_dir, monkeypatch
    ):
        folder = short_sock_dir / "s"
        folder.mkdir()
        sock = _listen(folder / "a.1")
        try:
            monkeypatch.setenv("SSH_AUTH_SOCK", str(folder / "a.1"))
            served["manifest"] = _app(agentHomeMasks={"hide": [".netrc"]})
            masks = _resolve()
            assert str(folder.resolve()) in masks.hidden_dirs
            assert masks.hidden_sockets == (str((folder / "a.1").resolve()),)
        finally:
            sock.close()

    def test_the_plans_deny_the_socket_with_the_backends_socket_control(self, home):
        from kiro_crew.sandbox_app_layer import AppLayer

        path = str(home / "agent.sock")
        layer = AppLayer(hidden_sockets=(path,))
        assert path in _plan("namespace", app_layer=layer).bus_sockets
        seatbelt = _plan("seatbelt", app_layer=layer)
        for patterns in (seatbelt.denied_socket_patterns, seatbelt.sealed_socket_patterns):
            assert any(re.fullmatch(p, path) for p in patterns), patterns
        assert path not in _plan("namespace").bus_sockets


class TestRefusals:
    def test_a_hidden_file_with_a_second_hard_link_refuses_the_spawn(self, home, served):
        from kiro_crew.acp.launch import SessionMaskRefused

        (home / ".netrc").write_text("machine example.invalid password stand-in\n")
        os.link(home / ".netrc", home / "netrc.bak")
        served["manifest"] = _app(agentHomeMasks={"hide": [".netrc"]})
        with pytest.raises(SessionMaskRefused, match="hard link"):
            _resolve()

    def test_a_hide_entry_linked_to_the_policy_file_refuses_the_spawn(self, home, served):
        from kiro_crew.acp.launch import SessionMaskRefused

        crew = home / ".kiro" / "crew"
        crew.mkdir(parents=True)
        (crew / "security_policy.json").write_text('{"version": 1}\n')
        (home / ".config").mkdir()
        (home / ".config" / "policy").symlink_to(crew / "security_policy.json")
        served["manifest"] = _app(agentHomeMasks={"hide": [".config/policy"]})
        with pytest.raises(SessionMaskRefused, match="Kiro Crew"):
            _resolve()

    def test_a_hide_entry_over_a_relocated_data_home_refuses_the_spawn(
        self, home, served, monkeypatch
    ):
        from kiro_crew.acp.launch import SessionMaskRefused

        data_home = home / ".local" / "share" / "crew"
        data_home.mkdir(parents=True)
        monkeypatch.setenv("KIROCREW_HOME", str(data_home))
        served["manifest"] = _app(agentHomeMasks={"hide": [".local"]})
        with pytest.raises(SessionMaskRefused, match="Kiro Crew"):
            _resolve()

    def test_a_hide_entry_over_a_policy_file_named_by_the_environment_refuses(
        self, home, served, monkeypatch
    ):
        from kiro_crew.acp.launch import SessionMaskRefused

        (home / "policies").mkdir()
        (home / "policies" / "policy.json").write_text('{"version": 1}\n')
        monkeypatch.setenv("KIROCREW_SECURITY_POLICY", str(home / "policies" / "policy.json"))
        served["manifest"] = _app(agentHomeMasks={"hide": ["policies"]})
        with pytest.raises(SessionMaskRefused, match="Kiro Crew"):
            _resolve()

    def test_a_declared_named_pipe_refuses_the_spawn(self, home, served):
        from kiro_crew.acp.launch import SessionMaskRefused

        os.mkfifo(home / "agent.pipe")
        served["manifest"] = _app(agentHomeMasks={"hide": ["agent.pipe"]})
        with pytest.raises(SessionMaskRefused, match="cannot mask"):
            _resolve()

    def test_a_host_that_cannot_mask_refuses_before_any_path_is_compared(
        self, home, served, monkeypatch
    ):
        from kiro_crew.acp import launch_app_masks
        from kiro_crew.acp.launch import SessionMaskRefused

        def other_drive(path, root):
            raise ValueError("Paths don't have the same drive")

        (home / ".netrc").write_text("stand-in\n")
        monkeypatch.setattr(launch_app_masks, "_within", other_drive)
        monkeypatch.setattr(launch_app_masks.sys, "platform", "win32")
        served["manifest"] = _app(agentHomeMasks={"hide": [".netrc"]})
        with pytest.raises(SessionMaskRefused, match="cannot hide them"):
            _resolve()


def _install(app: str, *agents: str) -> None:
    """Record *app* as installed, its manifest declaring *agents*: its registration."""
    from kiro_crew.apps import manager as manager_mod
    from kiro_crew.apps.manager import InstalledApp, _write_installed

    root = manager_mod.app_dir(app)
    (root / "agents").mkdir(parents=True)
    for agent in agents:
        (root / "agents" / f"{agent}.json").write_text(json.dumps({"name": agent}))
    manifest = {"name": app, "version": "1.0.0", "agents": [f"agents/{a}.json" for a in agents]}
    (root / manager_mod.APP_MANIFEST_FILENAME).write_text(json.dumps(manifest))
    _write_installed(app, InstalledApp(name=app, version="1.0.0", enabled=True))


class TestScheduledRuns:
    @pytest.fixture
    def runs(self, home, monkeypatch):
        """``runs[name]`` is the spec file a session of *name* runs (``None``: none)."""
        from kiro_crew import agent
        from kiro_crew.config.paths import kiro_agents_dir

        files: dict[str, object] = {}
        monkeypatch.setattr(agent, "session_agent_spec_path", lambda name: files.get(name))
        agents = kiro_agents_dir()
        agents.mkdir(parents=True, exist_ok=True)
        return files, agents

    def test_a_scheduled_run_of_an_apps_agent_carries_its_masks(self, home, runs, monkeypatch):
        files, agents = runs
        _install("demo", "builder")
        files["builder"] = agents / "demo--builder.json"
        (home / ".netrc").write_text("stand-in\n")
        monkeypatch.setattr(
            agent_home_masks,
            "_registration_manifest",
            lambda app: _app(agentHomeMasks={"hide": [".netrc"]}) if app == "demo" else None,
        )
        assert agent_launch.bind_scheduled_run("cron:job-1", "builder") is True
        try:
            assert agent_home_masks.session_declares_masks("cron:job-1") is True
            masks = _resolve_key("cron:job-1")
            assert masks.hidden_files == (str(home / ".netrc"),)
        finally:
            agent_launch.release_scheduled_run("cron:job-1")
        assert agent_home_masks.session_declares_masks("cron:job-1") is False
        # An agent no app registered binds nothing.
        files["plain"] = agents / "plain.json"
        assert agent_launch.bind_scheduled_run("cron:job-2", "plain") is False
        assert agent_home_masks.session_declares_masks("cron:job-2") is False

    def test_the_app_bound_is_the_owner_of_the_spec_that_runs(self, home, runs, monkeypatch):
        from kiro_crew.apps import manager_lookup

        files, agents = runs
        _install("zeta", "builder")
        files["builder"] = agents / "zeta--builder.json"
        # A name match would answer the alphabetically first app, here a disabled one.
        monkeypatch.setattr(
            manager_lookup,
            "owning_app_for_agent",
            lambda agent, **_: manager_lookup.AgentOwner("alpha", "Alpha", False),
        )
        assert agent_launch.bind_scheduled_run("cron:job-3", "builder") is True
        assert agent_launch.bound_app("cron:job-3") == "zeta"

    def test_an_unreadable_manifest_keeps_the_binding_and_refuses(self, home, runs, monkeypatch):
        from kiro_crew.acp.launch import SessionMaskRefused

        files, agents = runs
        _install("demo", "builder")
        files["builder"] = agents / "demo--builder.json"
        monkeypatch.setattr(agent_home_masks, "_registration_manifest", lambda app: None)
        assert agent_launch.bind_scheduled_run("cron:job-4", "builder") is True
        with pytest.raises(SessionMaskRefused, match="could not read"):
            _resolve_key("cron:job-4")

    @pytest.mark.asyncio
    async def test_a_failed_claim_with_no_session_releases_the_binding(self, runs, monkeypatch):
        from unittest.mock import AsyncMock, MagicMock

        from cron_gateway_integration_helpers import _make_llm_job

        from kiro_crew import execution_context, mate_worker
        from kiro_crew.slack.gateway import GatewayOrchestrator

        files, agents = runs
        _install("demo", "builder")
        files["builder"] = agents / "demo--builder.json"
        monkeypatch.setattr(execution_context, "bind_session_execution", MagicMock())
        monkeypatch.setattr(mate_worker, "note_worker_session", MagicMock())
        gw = SimpleNamespace(sessions=MagicMock(), ctx_builder=SimpleNamespace(), _cfg=MagicMock())
        gw.sessions.get_or_create = AsyncMock(side_effect=RuntimeError("host cannot mask"))
        gw.sessions.get_provider = MagicMock(return_value=None)
        key = "cron:job-5:0f0f0f0f"
        with pytest.raises(RuntimeError, match="host cannot mask"):
            await GatewayOrchestrator._acquire_with_model_fallback(
                gw, _make_llm_job(model=""), MagicMock(), key, "builder"
            )
        assert agent_launch.bound_app(key) == ""

    @staticmethod
    def _two_builders(agents, monkeypatch) -> None:
        """Two app files that both declare the agent ``builder``, with different prompts."""
        # The spec readers resolve this folder, as the gateway's own agents folder.
        monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", agents)
        for app in ("alpha", "zeta"):
            _install(app, "builder")
            (agents / f"{app}--builder.json").write_text(
                json.dumps({"name": "builder", "prompt": f"{app} builder"}), encoding="utf-8"
            )

    def test_the_owner_comes_from_the_registration_not_the_file_name(self, home, runs):
        files, agents = runs
        _install("factory", "builder")
        # Selected by the file's own stem: still the registered file of ``factory/builder``.
        files["factory--builder"] = agents / "factory--builder.json"
        assert agent_launch.bind_scheduled_run("cron:job-8", "factory--builder") is True
        assert agent_launch.bound_app("cron:job-8") == "factory"
        agent_launch.release_scheduled_run("cron:job-8")
        # A file named like an app's that no installed app registered binds nothing.
        files["builder"] = agents / "team--builder.json"
        assert agent_launch.bind_scheduled_run("cron:job-9", "builder") is False
        assert agent_launch.bound_app("cron:job-9") == ""

    def test_identical_plain_files_for_one_name_leave_the_run_unbound(self, home, monkeypatch):
        from kiro_crew import agent_spec_pins
        from kiro_crew.config.paths import kiro_agents_dir

        agents = kiro_agents_dir()
        agents.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", agents)
        monkeypatch.setattr(agent_spec_pins, "spec_pins", lambda: {})
        spec = json.dumps({"name": "builder", "prompt": "same"})
        for stem in ("one", "two"):
            (agents / f"{stem}.json").write_text(spec, encoding="utf-8")
        assert agent_launch.bind_scheduled_run("cron:job-10", "builder") is False
        assert agent_launch.bound_app("cron:job-10") == ""
        # One app-registered claimant among them refuses the run.
        _install("alpha", "builder")
        (agents / "alpha--builder.json").write_text(spec, encoding="utf-8")
        with pytest.raises(agent_launch.ScheduledRunRefused, match="alpha--builder.json"):
            agent_launch.bind_scheduled_run("cron:job-11", "builder")

    @pytest.mark.asyncio
    async def test_two_unpinned_app_files_for_one_name_refuse_the_cron_run(
        self, home, monkeypatch, caplog
    ):
        from unittest.mock import AsyncMock, MagicMock

        from cron_gateway_integration_helpers import _make_llm_job

        from kiro_crew import agent_spec_pins, execution_context, mate_worker
        from kiro_crew.config.paths import kiro_agents_dir
        from kiro_crew.slack.gateway import GatewayOrchestrator

        agents = kiro_agents_dir()
        agents.mkdir(parents=True, exist_ok=True)
        self._two_builders(agents, monkeypatch)
        monkeypatch.setattr(agent_spec_pins, "spec_pins", lambda: {})
        monkeypatch.setattr(execution_context, "bind_session_execution", MagicMock())
        monkeypatch.setattr(mate_worker, "note_worker_session", MagicMock())
        gw = SimpleNamespace(sessions=MagicMock(), ctx_builder=SimpleNamespace(), _cfg=MagicMock())
        gw.sessions.get_or_create = AsyncMock()
        key = "cron:job-6:0f0f0f0f"
        with caplog.at_level("ERROR", logger="kiro_crew.apps.agent_launch"):
            with pytest.raises(agent_launch.ScheduledRunRefused) as refused:
                await GatewayOrchestrator._acquire_with_model_fallback(
                    gw, _make_llm_job(model=""), MagicMock(), key, "builder"
                )
        # The run never starts, and it never runs without its app's rules.
        gw.sessions.get_or_create.assert_not_called()
        assert agent_launch.bound_app(key) == ""
        for text in (str(refused.value), caplog.text):
            assert "alpha--builder.json" in text and "zeta--builder.json" in text

    def test_a_pinned_app_file_binds_its_app(self, home, monkeypatch):
        from kiro_crew import agent_spec_pins
        from kiro_crew.config.paths import kiro_agents_dir

        agents = kiro_agents_dir()
        agents.mkdir(parents=True, exist_ok=True)
        self._two_builders(agents, monkeypatch)
        monkeypatch.setattr(agent_spec_pins, "spec_pins", lambda: {"builder": "zeta--builder.json"})
        try:
            assert agent_launch.bind_scheduled_run("cron:job-7", "builder") is True
            assert agent_launch.bound_app("cron:job-7") == "zeta"
        finally:
            agent_launch.release_scheduled_run("cron:job-7")

    def test_the_per_test_reset_clears_the_scheduled_bindings(self):
        from conftest_resets_agent_turn_pool import _fresh_app_agent_bindings

        with agent_launch._KAS_BINDING_LOCK:
            agent_launch._SCHEDULED_APPS["cron:left-over"] = "demo"
        guard = _fresh_app_agent_bindings()
        next(guard)
        assert agent_launch.bound_app("cron:left-over") == ""
        with pytest.raises(StopIteration):
            next(guard)


def _resolve_key(key: str):
    from kiro_crew.acp.launch_app_masks import resolve_app_home_masks

    return resolve_app_home_masks(SpawnIdentity(key), "off")


class TestSharedMcpServers:
    def test_an_app_masked_process_is_judged_confined(self):
        from kiro_crew.mcp_gateway.runtime_confinement import confinement_mode, runtime_confined

        plain = SimpleNamespace(_spawn_sandbox_tier="standard")
        masked = SimpleNamespace(_spawn_sandbox_tier="standard", _spawn_app_masked=True)
        assert not runtime_confined("kiro", confinement_mode(plain))
        assert runtime_confined("kiro", confinement_mode(masked))

    def test_an_app_masked_session_takes_its_servers_per_chat(self, home, served):
        from kiro_crew.mcp_gateway.session_confinement import session_uses_shared_backends

        served["manifest"] = _app(agentHomeMasks={"hide": [".netrc"]})
        assert session_uses_shared_backends("kiro", "standard", "other-sess") is True
        assert session_uses_shared_backends("kiro", "standard", "app-sess") is False

    def test_the_sharing_check_reads_no_manifest(self, home, served, monkeypatch):
        from kiro_crew.mcp_gateway import session_confinement

        def no_read(app):
            raise AssertionError("the manifest was read while the provider was built")

        monkeypatch.setattr(agent_home_masks, "_registration_manifest", no_read)
        shared = session_confinement.session_uses_shared_backends
        # Bound, with no answer read off the loop: per chat, without a read.
        assert shared("kiro", "standard", "app-sess") is False
        with session_confinement.app_masks_held("app-sess", False):
            assert shared("kiro", "standard", "app-sess") is True
        with session_confinement.app_masks_held("app-sess", True):
            assert shared("kiro", "standard", "app-sess") is False
        assert shared("kiro", "standard", "other-sess") is True

    @pytest.mark.asyncio
    async def test_the_allocation_reads_the_answer_off_the_loop(self, home, served):
        from kiro_crew.mcp_gateway import session_confinement

        served["manifest"] = _app(agentHomeMasks={"hide": [".netrc"]})
        assert await session_confinement.read_app_masks("app-sess") is True
        assert await session_confinement.read_app_masks("other-sess") is False


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no mask-capable backend")
def test_the_editions_masks_are_judged_at_the_tier_the_app_raises_to(
    home, served, monkeypatch, tmp_path
):
    """Configured ``off``, an edition mask and an app's masks: the spawn starts at
    ``standard`` with both, instead of the edition's check refusing ``off`` first."""
    import test_acp_launch_goldens as goldens

    from kiro_crew.platform import context as context_mod
    from kiro_crew.platform.interfaces import SessionMasks

    state = tmp_path.resolve() / "edition-sessions"
    state.mkdir()
    policy = SimpleNamespace(session_masks=lambda identity: SessionMasks(hidden_dirs=(str(state),)))
    monkeypatch.setattr(context_mod, "current_context", lambda: SimpleNamespace(sandbox=policy))
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: mode != "off")
    (home / ".netrc").write_text("stand-in\n")
    served["manifest"] = _app(agentHomeMasks={"hide": [".netrc"]})
    goldens._launch_env(monkeypatch)
    rec = goldens._Recording()
    host = goldens._FakeHost(tmp_path)
    goldens._run_launch(
        host,
        goldens._request(sandbox_mode="off", identity=SpawnIdentity("app-sess")),
        goldens._launch_tools(rec, scratch=goldens._Scratch(tmp_path / "scratch")),
    )
    assert str(state) in rec.wrap_kwargs["extra_hidden_dirs"]
    assert rec.wrap_kwargs["extra_hidden_files"] == (str(home / ".netrc"),)
    assert host._spawn_app_masked is True


def test_the_app_kit_level_names_the_enforcing_host():
    from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL, LEVEL_DIR

    assert APP_SDK_LEVEL >= 132
    text = (LEVEL_DIR / "132.txt").read_text()
    assert "agentHomeMasks" in text and "agentWritableDirs" in text
    _ = asyncio  # the launch helper above runs its own loop

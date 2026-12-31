"""The bounds of an app agent's masks: what they never widen, and where they must hold.

Each case pins one rule of ``acp.launch_app_masks`` and the plan layer it feeds
(``sandbox_app_layer``):

* writes open only where the operator's read-only layer and the app's
  ``agentWritableDirs`` both allow them, and the session's scratch window stays writable
  on Seatbelt under the app's read-only home;
* a listed writable folder is created without following a link;
* a hidden socket, and the gateway's ssh-agent socket wherever it sits, is denied by
  the backend's socket control;
* a hidden file with a second hard link, or a hide entry that resolves over the data
  home or a policy file, refuses the spawn;
* a scheduled run of an app's agent carries the app's masks, and an app-masked process
  is judged confined for the shared MCP servers;
* the edition's masks are judged at the tier the app raises the spawn to.
"""

from __future__ import annotations

import asyncio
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
        from kiro_crew import sandbox_argv
        from kiro_crew.sandbox_app_layer import AppLayer

        projects = home / "projects"
        (projects / "cache").mkdir(parents=True)
        monkeypatch.setattr(
            sandbox_argv, "configured_readonly_layer", lambda: ((str(projects),), ())
        )
        plan = _plan(backend, app_layer=AppLayer(write_dirs=(str(projects / "cache"),)))
        assert str(projects) in plan.operator_readonly
        assert str(projects / "cache") not in plan.operator_writable

    @pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
    def test_an_operator_exception_opens_only_what_the_app_also_lists(
        self, home, backend, monkeypatch
    ):
        from kiro_crew import sandbox_argv
        from kiro_crew.sandbox_app_layer import AppLayer

        data = home / "data"
        (data / "open").mkdir(parents=True)
        monkeypatch.setattr(
            sandbox_argv,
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


class TestScheduledRuns:
    def test_a_scheduled_run_of_an_apps_agent_carries_its_masks(self, home, monkeypatch):
        from kiro_crew.apps import manager_lookup

        (home / ".netrc").write_text("stand-in\n")
        monkeypatch.setattr(
            agent_home_masks,
            "_registration_manifest",
            lambda app: _app(agentHomeMasks={"hide": [".netrc"]}),
        )
        monkeypatch.setattr(
            manager_lookup,
            "owning_app_for_agent",
            lambda agent, **_: (
                manager_lookup.AgentOwner("demo", "Demo", True) if agent == "builder" else None
            ),
        )
        assert agent_launch.bind_scheduled_run("cron:job-1", "builder") is True
        try:
            assert agent_home_masks.session_declares_masks("cron:job-1") is True
            masks = _resolve_key("cron:job-1")
            assert masks.hidden_files == (str(home / ".netrc"),)
        finally:
            agent_launch.release_scheduled_run("cron:job-1")
        assert agent_home_masks.session_declares_masks("cron:job-1") is False
        # An agent no app declares binds nothing.
        assert agent_launch.bind_scheduled_run("cron:job-2", "plain") is False
        assert agent_home_masks.session_declares_masks("cron:job-2") is False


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

    assert APP_SDK_LEVEL >= 130
    text = (LEVEL_DIR / "130.txt").read_text()
    assert "agentHomeMasks" in text and "agentWritableDirs" in text
    _ = asyncio  # the launch helper above runs its own loop

"""An app's own agents: no ssh-agent socket, and writes only where the app says.

Two parts of the app-agent launch (``acp.launch_app_masks``):

* An app agent whose app declares ``agentHomeMasks`` or ``agentWritableDirs`` starts
  without the ssh-agent socket: no ``SSH_AUTH_SOCK``, ``SSH_AGENT_PID`` or
  ``GPG_AGENT_INFO``, whatever the operator's forward consent says, and the folder that
  holds the gateway's own socket is hidden. ``.ssh`` is an accepted ``hide`` entry.
* ``agentWritableDirs`` (opt-in) lists the ``$HOME``-relative folders the app's agents
  may write. With it, the home folder, ``/tmp`` and ``/var/tmp`` are read-only for those
  agents except the session's working folder and the listed folders; the scratch folder
  (``TMPDIR``) stays writable as before. Without it nothing changes.

The real-kernel proof is ``test_app_agent_home_masks_real_sandbox.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
from pathlib import Path

import pytest

from kiro_crew.apps import agent_home_masks, agent_launch
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.platform.interfaces import SpawnIdentity

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    home = (tmp_path / "home").resolve()
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_ed25519").write_text("stand-in key\n")
    (home / "work").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    # A host that can apply the masks, so these tests do not need a working sandbox;
    # the real-sandbox file runs them on one.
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


def _app(**keys: object) -> AppManifest:
    return AppManifest.from_dict({"name": "demo", "version": "1.0.0", **keys})


def _request(key: str):
    from kiro_crew.acp.launch import LaunchRequest

    async def _env(env, binary):
        return env

    return LaunchRequest(
        argv=["agent"],
        backend="kiro",
        sandbox_mode="off",
        extra_env={},
        scratch_label=key,
        env_before_scrub=_env,
        identity=SpawnIdentity(key),
    )


class TestTheAgentSocket:
    def test_ssh_is_an_accepted_hide_entry(self, home, served):
        from kiro_crew.acp.launch_app_masks import resolve_app_home_masks

        served["manifest"] = _app(agentHomeMasks={"hide": [".ssh"]})
        assert not [e for e in served["manifest"].validate() if "agentHomeMasks" in e]
        masks = resolve_app_home_masks(SpawnIdentity("app-sess"), "off")
        assert str(home / ".ssh") in masks.hidden_dirs

    def test_a_masked_app_agent_never_forwards_the_socket(self, home, served):
        from kiro_crew.acp.launch_app_masks import apply_app_home_masks

        served["manifest"] = _app(agentHomeMasks={"hide": [".netrc"]})
        (home / ".netrc").write_text("stand-in\n")
        request, masks = asyncio.run(apply_app_home_masks(_request("app-sess"), False))
        assert request.forward_ssh_auth_sock_override is False
        other, _ = asyncio.run(apply_app_home_masks(_request("other-sess"), False))
        assert other.forward_ssh_auth_sock_override is None

    def test_the_gateway_socket_folder_is_hidden(self, home, served, short_sock_dir, monkeypatch):
        from kiro_crew.acp.launch_app_masks import resolve_app_home_masks

        folder = short_sock_dir / "ssh-agent-folder"
        folder.mkdir()
        sock = socket.socket(socket.AF_UNIX)
        sock.bind(str(folder / "agent.1"))
        try:
            monkeypatch.setenv("SSH_AUTH_SOCK", str(folder / "agent.1"))
            served["manifest"] = _app(agentHomeMasks={"hide": [".ssh"]})
            masks = resolve_app_home_masks(SpawnIdentity("app-sess"), "off")
            assert str(folder.resolve()) in masks.hidden_dirs
            # A session that is not an app's agent hides nothing for it.
            other = resolve_app_home_masks(SpawnIdentity("other-sess"), "off")
            assert other.hidden_dirs == ()
        finally:
            sock.close()

    def test_a_socket_in_a_shared_temp_folder_hides_nothing(self, tmp_path, monkeypatch):
        from kiro_crew import platform_compat_native
        from kiro_crew.acp.launch_app_masks import _agent_socket_folder

        shared = tmp_path / "shared"
        shared.mkdir()
        monkeypatch.setenv("SSH_AUTH_SOCK", str(shared / "agent.1"))
        monkeypatch.setattr(platform_compat_native, "SHARED_TEMP_DIRS", (str(shared),))
        assert _agent_socket_folder(str(tmp_path / "home")) == ""

    def test_a_host_with_no_uid_hides_no_socket_folder(self, tmp_path, monkeypatch):
        from kiro_crew import platform_compat_identity
        from kiro_crew.acp.launch_app_masks import _agent_socket_folder

        folder = tmp_path / "ssh-agent-folder"
        folder.mkdir()
        monkeypatch.setenv("SSH_AUTH_SOCK", str(folder / "agent.1"))
        # Windows: no os.getuid, and platform_compat has no uid to compare.
        monkeypatch.delattr(os, "getuid", raising=False)
        monkeypatch.setattr(platform_compat_identity, "effective_uid", lambda: None)
        assert _agent_socket_folder(str(tmp_path / "home")) == ""

    def test_the_agent_env_drops_every_agent_socket_variable(self, home, served):
        from kiro_crew.acp.launch_app_masks import AppHomeMasks, app_agent_env

        class _Host:
            _scratch_dir = None

            async def _to_thread_guarding_sandbox(self, fn, *args):
                return fn(*args)

        names = ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "GPG_AGENT_INFO")
        env = {name: "x" for name in names}
        asyncio.run(app_agent_env(_Host(), env, AppHomeMasks("standard", hidden_dirs=("/h",))))
        assert not set(names) & set(env)
        plain = {name: "x" for name in names}
        asyncio.run(app_agent_env(_Host(), plain, AppHomeMasks("off")))
        assert set(plain) == set(names)


class TestTheWritableDirsKey:
    def test_it_round_trips_validates_and_is_signed(self):
        manifest = _app(agentWritableDirs=[".cache/tool", ".local/state/tool"])
        assert not [e for e in manifest.validate() if "agentWritableDirs" in e]
        assert manifest.agentWritableDirs == [".cache/tool", ".local/state/tool"]
        assert manifest.to_dict()["agentWritableDirs"] == [".cache/tool", ".local/state/tool"]
        payload = json.loads(manifest.signing_payload())
        assert payload["agentWritableDirs"] == [".cache/tool", ".local/state/tool"]
        # An empty list is on (only the session's own folders stay writable) and signed.
        empty = _app(agentWritableDirs=[])
        assert empty.agentWritableDirs == []
        assert json.loads(empty.signing_payload())["agentWritableDirs"] == []
        plain = _app()
        assert plain.agentWritableDirs is None
        assert b"agentWritableDirs" not in plain.signing_payload()

    @pytest.mark.parametrize(
        "entry", ["/tmp/x", "../x", "", ".", "a/../b", "a\\b", "a//b", "a/", "./a"]
    )
    def test_an_entry_outside_the_home_refuses_the_manifest(self, entry):
        manifest = _app(agentWritableDirs=[entry, ".cache/tool"])
        assert manifest.agentWritableDirs == [".cache/tool"]
        assert any("agentWritableDirs[0]" in e for e in manifest.validate())

    def test_a_non_list_refuses_the_manifest(self):
        assert (
            "agentWritableDirs must be a list of paths"
            in _app(agentWritableDirs=".cache").validate()
        )


class TestTheWriteLayer:
    def test_the_working_folder_and_listed_dirs_are_writable(self, home, served):
        from kiro_crew.acp.launch_app_masks import resolve_app_home_masks

        served["manifest"] = _app(agentWritableDirs=[".cache/tool"])
        masks = resolve_app_home_masks(
            SpawnIdentity("app-sess"), "off", project_folder=str(home / "work")
        )
        assert masks.mode == "standard"
        # A listed folder that is absent is created, so the tool can write it later.
        assert (home / ".cache" / "tool").is_dir()
        assert masks.write_dirs == (str(home / "work"), str(home / ".cache" / "tool"))
        assert masks.wrap_options()["app_write_dirs"] == masks.write_dirs

    def test_the_read_only_roots_are_the_home_and_the_shared_temp_folders(
        self, home, tmp_path, monkeypatch
    ):
        from kiro_crew import platform_compat_native
        from kiro_crew.sandbox_app_layer import AppLayer

        shared = tmp_path / "shared"
        shared.mkdir()
        monkeypatch.setattr(platform_compat_native, "SHARED_TEMP_DIRS", (str(shared),))
        assert AppLayer(write_dirs=()).readonly_roots() == (str(home), str(shared.resolve()))
        # Windows has no shared temp folder: only the home folder is read-only.
        monkeypatch.setattr(platform_compat_native, "SHARED_TEMP_DIRS", ())
        assert AppLayer(write_dirs=()).readonly_roots() == (str(home),)

    def test_without_the_key_nothing_is_read_only(self, home, served):
        from kiro_crew.acp.launch_app_masks import resolve_app_home_masks

        served["manifest"] = _app(agentHomeMasks={"hide": [".ssh"]})
        masks = resolve_app_home_masks(SpawnIdentity("app-sess"), "off", project_folder="/x")
        assert masks.write_dirs is None
        assert "app_write_dirs" not in masks.wrap_options()

    def test_a_session_not_bound_to_an_app_is_unchanged(self, home, served):
        from kiro_crew.acp.launch_app_masks import resolve_app_home_masks

        served["manifest"] = _app(agentWritableDirs=[])
        masks = resolve_app_home_masks(SpawnIdentity("other-sess"), "off", project_folder="/x")
        assert masks.mode == "off" and masks.write_dirs is None and masks.wrap_options() == {}

    @pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
    def test_the_plan_makes_the_home_read_only_but_the_listed_dirs(self, home, backend):
        from kiro_crew import sandbox_argv, sandbox_plan
        from kiro_crew.sandbox_app_layer import AppLayer

        work = str(home / "work")
        plan = sandbox_argv._spawn_plan(
            getattr(sandbox_plan, f"BACKEND_{backend.upper()}"),
            "standard",
            app_layer=AppLayer(write_dirs=(work,)),
        )
        assert str(home) in plan.operator_readonly
        assert work in plan.operator_writable
        plain = sandbox_argv._spawn_plan(
            getattr(sandbox_plan, f"BACKEND_{backend.upper()}"), "standard"
        )
        assert str(home) not in plain.operator_readonly
        assert work not in plain.operator_writable


def test_the_writable_key_alone_keeps_the_session_out_of_shared_processes(home, served):
    served["manifest"] = _app(agentWritableDirs=[])
    assert agent_home_masks.session_declares_masks("app-sess") is True
    assert os.path.isdir(home)

"""``POST /api/acp-backends/recheck`` over HTTP, with a real binary appearing on disk.

The unit tests in ``test_agent_sdk_backend_install.py`` stub the resolvers, which is
right for pinning the contract and wrong for answering "does the whole path work".
This file answers that: the real route table is mounted on an in-process aiohttp
server and driven over HTTP, so the router, the owner gate, the JSON body, the install
probe, the resolution ladder and the spawn path's own cache all take part.

The install is REAL -- an executable file that does not exist at the first probe and
does exist at the second. That is what makes the sequence evidence rather than a
restatement of the stubs: the first verdict is a miss because the file is absent.

What this does NOT cover: a human pressing the button in a browser against a live
gateway, because starting a listening gateway is refused by the sandbox this was written
in. That is a property of one environment rather than of this code, so it is stated in
the pull request and deliberately NOT pinned here -- an assertion about the host running
the suite would either never fail or fail for a reason that has nothing to do with the
subject.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_agent_sdk_backend_install import _npm_copilot

from kiro_crew.acp.harness.pi import PI_INSTALL_COMMAND, PI_MIN_VERSION, PI_NPM_PKG
from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_KAS,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
)
from kiro_crew.agent_sdk import INSTALLED, MISSING
from kiro_crew.agent_sdk import backend_install as probe
from kiro_crew.agent_sdk.backends import COPILOT_VERIFIED_VERSION
from kiro_crew.dashboard.routes import agent_config as agent_config_routes

pytestmark = pytest.mark.asyncio

_OWNER = "owner-e2e"

#: The oldest pi every chat start accepts, as the row names it.
_PI_FLOOR = ".".join(map(str, PI_MIN_VERSION))

#: The harness under test, chosen because its binary is absent on the hosts this suite
#: runs on -- ``opencode`` and ``goose`` resolve through mise shims, so their "before"
#: state could never be a real miss. deepseek is also the build-excluded harness, so
#: this doubles as coverage that a described-but-not-offered row still re-probes.
#: If a host ever ships ``dsh``, the first assertion fails loudly rather than passing
#: for the wrong reason.


class _State:
    """The owner the dashboard gate compares against."""

    owner_id = _OWNER


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """Both caches cleared on both sides, so no test inherits a verdict."""
    from kiro_crew.acp import client

    probe.clear_probe_cache()
    monkeypatch.setattr(client, "_self_served_bin_caches", {})
    yield
    probe.clear_probe_cache()


@pytest.fixture(autouse=True)
def _no_host_saved_path(_floor_monkeypatch, tmp_path, tmp_path_factory):
    """A Windows host's registry PATH, npm folder and working directory stay out of the search."""
    # ``shutil.which`` looks here first on Windows. Not ``tmp_path``: it goes before the undo.
    _floor_monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))
    _floor_monkeypatch.setattr("kiro_crew.env_windows_path.persisted_path_additions", lambda: ())
    # Not ``tmp_path`` itself: its ``npm`` is a test's saved folder, found only through PATH.
    _floor_monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    _floor_monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")


@pytest.fixture
def owner_middleware():
    """Stamp every request as the owner, the way the real auth layer would.

    The gate reads ``request["app"]`` present-and-EMPTY plus ``request["user"]``
    equal to ``state.owner_id``; a non-owner path is covered by the unit tests, so
    this fixture exists to get past the gate rather than to test it.
    """

    @web.middleware
    async def _mw(request, handler):
        request["app"] = ""
        request["user"] = _OWNER
        return await handler(request)

    return _mw


async def _client(owner_middleware) -> TestClient:
    app = web.Application(middlewares=[owner_middleware])
    app["state"] = _State()
    agent_config_routes.register(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


def _bin_dir(tmp_path: Path) -> Path:
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    return d


def _binary_name() -> str:
    """The binary the ladder actually searches for, from the harness's own record.

    Read rather than written down: a literal here could drift from what
    ``_resolve_self_served_bin`` looks up, and the test would then install a file
    nothing resolves and still pass its first assertion for the wrong reason.
    """
    from kiro_crew.agent_sdk.backends import launch_for

    return launch_for(ACP_BACKEND_DEEPSEEK).binary


def _install(directory: Path, name: str) -> Path:
    """Write a real executable the PLATFORM'S OWN resolver will find.

    ``shutil.which`` needs an execute bit on POSIX and a ``PATHEXT`` suffix on Windows,
    so Windows gets ``dsh.cmd``, which ``which("dsh")`` resolves.
    """
    if os.name == "nt":
        target = directory / f"{name}.cmd"
        target.write_text("@echo off\r\nexit /b 0\r\n", encoding="utf-8")
    else:
        target = directory / name
        target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    # The install is not done until the resolver can find it. Asserted HERE so a
    # platform whose rules this helper gets wrong fails on the helper's own line,
    # naming the file it wrote, instead of as a MISSING verdict further down.
    assert shutil.which(name, path=str(directory)), (
        f"{target.name} is not resolvable as {name!r} in {directory} -- the helper "
        f"wrote a file this platform does not treat as executable"
    )
    return target


def _npm_pi(prefix: Path, version: str, package: str = PI_NPM_PKG) -> Path:
    """Lay down an npm global install of pi under *prefix*; return its ``bin/pi`` link."""
    package_dir = prefix / "lib" / "node_modules" / package
    package_dir.mkdir(parents=True)
    manifest = json.dumps({"name": package, "version": version})
    (package_dir / "package.json").write_text(manifest, encoding="utf-8")
    (prefix / "bin").mkdir(exist_ok=True)
    link = prefix / "bin" / "pi"
    link.symlink_to(_install(package_dir, "pi"))
    return link


def _inert_adapter(tmp_path: Path, monkeypatch) -> None:
    """Name an adapter file nothing runs in ``PI_ACP_BIN``, the adapter's own override."""
    from kiro_crew.acp import client as acp_client

    adapter_dir = tmp_path / "adapter"
    adapter_dir.mkdir()
    monkeypatch.setenv(acp_client._ENV_PI_ACP_BIN, str(_install(adapter_dir, "pi-acp")))


async def _row(client: TestClient, backend: str) -> dict:
    resp = await client.get("/api/acp-backends")
    assert resp.status == 200
    body = await resp.json()
    rows = {r["id"]: r for r in body["backends"]}
    assert backend in rows
    return rows[backend]


@pytest.fixture
def no_agent_on_host(tmp_path, monkeypatch):
    """A temporary home, no agent the host has, and no version folder scanned yet."""
    from kiro_crew import env as env_mod
    from kiro_crew.acp import client as acp_client
    from kiro_crew.agent_sdk.backends import launch_for

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(_bin_dir(tmp_path)))
    for var in ("MISE_DATA_DIR", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "KIROCREW_NODE_BIN_DIR"):
        monkeypatch.delenv(var, raising=False)
    for var in (
        acp_client._ENV_PI_ACP_BIN,
        acp_client._ENV_PI_ACP_PI_COMMAND,
        launch_for(ACP_BACKEND_COPILOT).bin_env_var,
    ):
        monkeypatch.delenv(var, raising=False)
    # The host's own tool dirs and Homebrew kegs could hold an agent already.
    monkeypatch.setattr(env_mod, "_EXTRA_PATH_DIRS", ())
    monkeypatch.setattr(env_mod, "_HOMEBREW_NODE_KEG_ROOT", str(tmp_path / "no-kegs"))
    monkeypatch.setattr(env_mod, "_interpreter_script_dirs", lambda: [])
    monkeypatch.setattr(env_mod, "_own_kirocrew_dirs", lambda: [])
    monkeypatch.setattr(acp_client, "_mise_which", lambda _tool: None)
    monkeypatch.setattr(acp_client, "_vendored_acp_roots", lambda *_a, **_kw: [])
    monkeypatch.setattr(acp_client, "_pi_acp_argv_cache", acp_client._UNRESOLVED)
    monkeypatch.setattr(acp_client, "_pi_bin_cache", acp_client._UNRESOLVED)
    env_mod._node_all_bin_dirs.cache_clear()
    yield
    env_mod._node_all_bin_dirs.cache_clear()


class TestRecheckOverHttp:
    """The operator's sequence, driven through the real endpoints."""

    async def test_install_then_recheck_makes_the_harness_usable(
        self, tmp_path, monkeypatch, owner_middleware
    ):
        """missing -> a spawn caches it -> install -> re-check -> usable, no restart.

        Every step goes over HTTP. The only thing stubbed is PATH, and that is the
        subject: the binary genuinely is not there and then genuinely is.
        """
        from kiro_crew.acp import client as acp_client

        bindir = _bin_dir(tmp_path)
        monkeypatch.setenv("PATH", str(bindir))
        # A clean process cache: nothing has resolved this harness yet.
        monkeypatch.setattr(acp_client, "_self_served_bin_caches", {})

        client = await _client(owner_middleware)
        try:
            # 1. Absent on disk, and the GET says so with the component named.
            row = await _row(client, ACP_BACKEND_DEEPSEEK)
            assert row["independent_setup"] is True
            assert (await _row(client, ACP_BACKEND_CLAUDE))["independent_setup"] is True
            assert (await _row(client, ACP_BACKEND_KAS))["independent_setup"] is False
            assert row["installed"] == MISSING
            assert _binary_name() in row["missing_components"]
            assert row["install_command"]

            # 2. A spawn tried and cached the absence for the life of the process.
            #    This is the state that made a fresh install read as unusable.
            acp_client._self_served_bin_caches[ACP_BACKEND_DEEPSEEK] = (None, str(bindir))

            # 3. The operator runs the install command. The file now exists.
            _install(bindir, _binary_name())

            # The GET can only REPORT the divergence: installed on disk, and this
            # process still holds the miss.
            probe.clear_probe_cache()
            row = await _row(client, ACP_BACKEND_DEEPSEEK)
            assert row["installed"] == INSTALLED
            assert row["restart_required"] is True

            # 4. The re-check, which is allowed to clear.
            resp = await client.post(
                "/api/acp-backends/recheck",
                data=json.dumps({"backend": ACP_BACKEND_DEEPSEEK}),
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 200
            rechecked = (await resp.json())["backend"]

            assert rechecked["id"] == ACP_BACKEND_DEEPSEEK
            assert rechecked["independent_setup"] is True
            assert rechecked["installed"] == INSTALLED
            # The claim the button exists to make good on: usable WITHOUT a restart.
            assert rechecked["restart_required"] is False
            # And the spawn path really was cleared, so the next session resolves the
            # binary the operator installed rather than the absence this process
            # remembered. Without this assertion the row above could be a re-read that
            # merely looks green.
            assert ACP_BACKEND_DEEPSEEK not in acp_client._self_served_bin_caches

            # 5. The answer survives a fresh GET -- it is the server's state now, not a
            #    value only the POST's response carried.
            probe.clear_probe_cache()
            row = await _row(client, ACP_BACKEND_DEEPSEEK)
            assert row["installed"] == INSTALLED
            assert row["restart_required"] is False
        finally:
            await client.close()

    async def test_a_recheck_on_a_still_absent_component_stays_missing(
        self, tmp_path, monkeypatch, owner_middleware
    ):
        """The same path, without the install: no parameter fakes a green."""
        from kiro_crew.acp import client as acp_client

        bindir = _bin_dir(tmp_path)
        monkeypatch.setenv("PATH", str(bindir))
        monkeypatch.setattr(acp_client, "_self_served_bin_caches", {})

        client = await _client(owner_middleware)
        try:
            resp = await client.post(
                "/api/acp-backends/recheck",
                data=json.dumps({"backend": ACP_BACKEND_DEEPSEEK}),
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 200
            row = (await resp.json())["backend"]
            assert row["installed"] == MISSING
            assert _binary_name() in row["missing_components"]
            assert row["restart_required"] is False
        finally:
            await client.close()

    async def test_opencode_from_its_own_installer_is_found_on_recheck(
        self, tmp_path, monkeypatch, owner_middleware
    ):
        """OpenCode's installer writes ``~/.opencode/bin`` and puts it on PATH for new
        shells only, so the gateway's PATH never has it. Check again finds it.

        The augmented PATH and mise are pinned to an empty directory and to nothing:
        either could find the host's own opencode, and the first verdict would then not
        be a real miss.
        """
        from kiro_crew.acp import client as acp_client
        from kiro_crew.agent_sdk.backends import launch_for

        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.delenv(launch_for(ACP_BACKEND_OPENCODE).bin_env_var, raising=False)
        monkeypatch.setattr(acp_client, "_mise_which", lambda _tool: None)
        monkeypatch.setattr(acp_client, "augmented_path", lambda _path: str(_bin_dir(tmp_path)))

        client = await _client(owner_middleware)
        try:
            assert (await _row(client, ACP_BACKEND_OPENCODE))["installed"] == MISSING

            install_dir = tmp_path / ".opencode" / "bin"
            install_dir.mkdir(parents=True)
            _install(install_dir, launch_for(ACP_BACKEND_OPENCODE).binary)

            resp = await client.post(
                "/api/acp-backends/recheck",
                data=json.dumps({"backend": ACP_BACKEND_OPENCODE}),
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 200
            rechecked = (await resp.json())["backend"]
            assert rechecked["installed"] == INSTALLED
            assert rechecked["restart_required"] is False
        finally:
            await client.close()

    @pytest.mark.skipif(os.name == "nt", reason="nvm's versions/node/*/bin layout is POSIX")
    async def test_pi_under_a_new_nvm_folder_reads_installed_and_needs_a_restart(
        self, tmp_path, monkeypatch, owner_middleware, no_agent_on_host
    ):
        """The first probe remembers an empty version-folder scan; Node and both pi
        programs land afterwards. A press finds them and moves no launch's PATH."""
        from kiro_crew import env as env_mod

        client = await _client(owner_middleware)
        try:
            assert (await _row(client, ACP_BACKEND_PI))["installed"] == MISSING
            searched = env_mod.augmented_path()

            versions = tmp_path / ".nvm" / "versions" / "node"
            for version in ("v22.0.0", f"v23{os.pathsep}x"):  # the second would split a PATH
                (versions / version / "bin").mkdir(parents=True)
            for name in ("node", "pi", "pi-acp"):
                _install(versions / "v22.0.0" / "bin", name)

            resp = await client.post("/api/acp-backends/recheck", json={"backend": ACP_BACKEND_PI})
            assert resp.status == 200
            rechecked = (await resp.json())["backend"]
            assert (rechecked["installed"], rechecked["restart_required"]) == (INSTALLED, True)
            assert env_mod._RESCANNED_NODE_DIRS == (str(versions / "v22.0.0" / "bin"),)

            probe.clear_probe_cache()  # a later poll takes its own reading
            row = await _row(client, ACP_BACKEND_PI)
            assert (row["installed"], row["restart_required"]) == (INSTALLED, True)
            assert not probe.startable_now(probe.probe_backend(ACP_BACKEND_PI))
            assert env_mod.augmented_path() == searched
            with env_mod.searching_rescanned_node_dirs():
                checked = env_mod.augmented_path("/opt/tools/bin")

            # A restart: nothing rescanned, and the version folders scanned afresh.
            (versions / f"v23{os.pathsep}x" / "bin").rmdir()
            monkeypatch.setattr(env_mod, "_RESCANNED_NODE_DIRS", ())
            env_mod._node_all_bin_dirs.cache_clear()
            # The check searched in a restart's order: ahead of an inherited old copy.
            assert env_mod.augmented_path("/opt/tools/bin") == checked
            probe.clear_probe_cache()
            row = await _row(client, ACP_BACKEND_PI)
            assert (row["installed"], row["restart_required"]) == (INSTALLED, False)
        finally:
            await client.close()

    @pytest.mark.skipif(os.name == "nt", reason="nvm's versions/node/*/bin layout is POSIX")
    @pytest.mark.parametrize(
        "backend, missing, found_version, present",
        [
            (ACP_BACKEND_COPILOT, f"copilot {COPILOT_VERIFIED_VERSION}", "1.0.103", []),
            (ACP_BACKEND_PI, probe.COMPONENT_PI_ACP_ADAPTER, "", [probe.COMPONENT_PI_CLI]),
        ],
        ids=["another-release", "no-adapter"],
    )
    async def test_an_unusable_install_under_a_new_nvm_folder_says_what_is_wrong(
        self, tmp_path, owner_middleware, no_agent_on_host, backend, missing, found_version, present
    ):
        """What a restart would show: the release found, or the part still missing."""
        client = await _client(owner_middleware)
        try:
            before = await _row(client, backend)
            assert (before["installed"], before["found_version"]) == (MISSING, "")

            version_dir = tmp_path / ".nvm" / "versions" / "node" / "v22.0.0"
            if backend == ACP_BACKEND_COPILOT:
                Path(_npm_copilot(version_dir, found_version)).chmod(0o755)
            else:
                (version_dir / "bin").mkdir(parents=True)
                _install(version_dir / "bin", "pi")
            _install(version_dir / "bin", "node")

            resp = await client.post("/api/acp-backends/recheck", json={"backend": backend})
            assert resp.status == 200
            row = (await resp.json())["backend"]
            assert (row["installed"], row["restart_required"]) == (MISSING, False)
            assert row["missing_components"] == [missing]
            assert row["found_version"] == found_version
            assert row["present_components"] == present
        finally:
            await client.close()

    @pytest.mark.skipif(os.name == "nt", reason="nvm's versions/node/*/bin layout is POSIX")
    @pytest.mark.parametrize(
        "package, version, programs, missing",
        [
            (PI_NPM_PKG, "0.99.1", ("node", "pi-acp"), ["pi 0.99.2"]),
            ("@mariozechner/pi-coding-agent", "0.73.1", ("node",), ["pi-acp", "pi 0.99.2"]),
        ],
    )
    async def test_a_pi_the_launch_refuses_never_asks_for_a_restart(
        self, tmp_path, owner_middleware, no_agent_on_host, package, version, programs, missing
    ):
        """Every chat start refuses a pi below the floor, so a restart cannot help."""
        client = await _client(owner_middleware)
        try:
            assert (await _row(client, ACP_BACKEND_PI))["installed"] == MISSING
            version_dir = tmp_path / ".nvm" / "versions" / "node" / "v22.0.0"
            package_dir = version_dir / "lib" / "node_modules" / package
            package_dir.mkdir(parents=True)
            manifest = json.dumps({"name": package, "version": version})
            (package_dir / "package.json").write_text(manifest, encoding="utf-8")
            (version_dir / "bin").mkdir()
            for name in programs:
                _install(version_dir / "bin", name)
            (version_dir / "bin" / "pi").symlink_to(_install(package_dir, "pi"))

            resp = await client.post("/api/acp-backends/recheck", json={"backend": ACP_BACKEND_PI})
            assert resp.status == 200
            row = (await resp.json())["backend"]
            assert (row["installed"], row["restart_required"]) == (MISSING, False)
            assert (row["found_version"], row["missing_components"]) == (version, missing)
            assert (row["install_command"], row["install_instructions"]) == ("", "")
        finally:
            await client.close()

    @pytest.mark.skipif(os.name == "nt", reason="an npm bin link is a symlink on POSIX")
    @pytest.mark.parametrize(
        "package, version, expected",
        [
            (PI_NPM_PKG, "0.90.0", (MISSING, [f"pi {_PI_FLOOR}"], "0.90.0", PI_INSTALL_COMMAND)),
            (
                "@mariozechner/pi-coding-agent",
                "0.73.1",
                (MISSING, [f"pi {_PI_FLOOR}"], "0.73.1", ""),
            ),
            (PI_NPM_PKG, _PI_FLOOR, (INSTALLED, [], "", "")),
        ],
        ids=["below-the-floor", "old-npm-name", "at-the-floor"],
    )
    async def test_a_pi_on_the_path_reads_as_every_chat_start_treats_it(
        self, tmp_path, monkeypatch, owner_middleware, no_agent_on_host, package, version, expected
    ):
        """The first reading, with no Check again: a pi the launch refuses is not ready."""
        _inert_adapter(tmp_path, monkeypatch)
        _npm_pi(tmp_path, version, package)  # ``tmp_path / "bin"`` is the whole PATH

        client = await _client(owner_middleware)
        try:
            row = await _row(client, ACP_BACKEND_PI)
        finally:
            await client.close()
        fields = ("installed", "missing_components", "found_version", "install_command")
        assert tuple(row[field] for field in fields) == expected
        # Under the old name, the session start's own steps: npm refuses the new ``pi`` beside it.
        remove_first = f"run 'npm rm -g {package}', then 'npm i -g {PI_NPM_PKG}'"
        assert (remove_first in row["install_instructions"]) is (package != PI_NPM_PKG)
        assert bool(row["install_instructions"]) is (package != PI_NPM_PKG)
        startable = probe.startable_now(probe.probe_backend(ACP_BACKEND_PI))
        assert startable is (expected[0] == INSTALLED)

    @pytest.mark.skipif(os.name == "nt", reason="an npm bin link is a symlink on POSIX")
    async def test_an_old_name_pi_with_no_adapter_gets_steps_that_install_both(
        self, tmp_path, owner_middleware, no_agent_on_host
    ):
        """The session start's steps, with the one command that installs the adapter too."""
        _npm_pi(tmp_path, "0.73.1", "@mariozechner/pi-coding-agent")  # and no ``pi-acp``

        client = await _client(owner_middleware)
        try:
            row = await _row(client, ACP_BACKEND_PI)
        finally:
            await client.close()
        assert row["missing_components"] == [probe.COMPONENT_PI_ACP_ADAPTER, f"pi {_PI_FLOOR}"]
        assert row["install_command"] == ""
        remove_then_both = (
            f"run 'npm rm -g @mariozechner/pi-coding-agent', then '{PI_INSTALL_COMMAND}'"
        )
        assert remove_then_both in row["install_instructions"]

    @pytest.mark.skipif(os.name == "nt", reason="nvm's versions/node/*/bin layout is POSIX")
    async def test_a_rescan_reads_the_pi_a_restart_would_run(
        self, tmp_path, monkeypatch, owner_middleware, no_agent_on_host
    ):
        """Check again on another harness finds pi-acp and an old pi in a new Node folder while
        the gateway holds a pi at the floor: a restart runs the old one, so none is promised."""
        from kiro_crew.acp import client as acp_client

        monkeypatch.setattr(
            acp_client, "_pi_bin_cache", (str(_npm_pi(tmp_path / "held", _PI_FLOOR)), "")
        )
        client = await _client(owner_middleware)
        try:
            assert (await _row(client, ACP_BACKEND_PI))["installed"] == MISSING
            version_dir = tmp_path / ".nvm" / "versions" / "node" / "v22.0.0"
            _npm_pi(version_dir, "0.90.0")
            for name in ("node", "pi-acp"):
                _install(version_dir / "bin", name)

            resp = await client.post(
                "/api/acp-backends/recheck", json={"backend": ACP_BACKEND_OPENCODE}
            )
            assert resp.status == 200
            probe.clear_probe_cache()  # the next poll of the pi row takes its own reading
            row = await _row(client, ACP_BACKEND_PI)
            fields = ("installed", "restart_required", "missing_components", "found_version")
            assert tuple(row[field] for field in fields) == (
                MISSING,
                False,
                [f"pi {_PI_FLOOR}"],
                "0.90.0",
            )
        finally:
            await client.close()

    async def test_a_failed_second_check_keeps_the_first_answer(self, monkeypatch):
        """A check that failed says nothing, so it does not turn "missing" into "unknown"."""
        first = probe.BackendInstallState(ACP_BACKEND_PI, "pi", MISSING, ("pi",))
        check = Mock(side_effect=[first, OSError("unreadable")])
        monkeypatch.setattr("kiro_crew.env._RESCANNED_NODE_DIRS", ("/opt/node/bin",))
        monkeypatch.setitem(probe._PROBES, ACP_BACKEND_PI, check)
        assert probe.probe_backend(ACP_BACKEND_PI) == first
        assert check.call_count == 2

    @pytest.mark.skipif(os.name == "nt", reason="the rescan does nothing on Windows")
    async def test_an_older_scan_does_not_overwrite_a_newer_one(
        self, tmp_path, monkeypatch, no_agent_on_host
    ):
        """A version lands after one press scanned nvm's root, and a second press overlaps."""
        from kiro_crew import env as env_mod

        env_mod.node_all_bin_dirs()  # the gateway's own scan: nothing there
        new_bin = tmp_path / ".nvm" / "versions" / "node" / "v22.0.0" / "bin"
        lock, second_waits = threading.Lock(), threading.Event()
        second = threading.Thread(target=env_mod.rescan_node_all_bin_dirs)

        class _Lock:
            def __enter__(self):
                if threading.current_thread() is second:
                    second_waits.set()
                lock.acquire()

            def __exit__(self, *_exc):
                lock.release()

        def after_the_nvm_root() -> list:
            if threading.current_thread() is not second:
                new_bin.mkdir(parents=True)
                second.start()
                assert second_waits.wait(30), "the second scan did not wait for the first"
            return []

        monkeypatch.setattr(env_mod, "_rescan_lock", _Lock())
        monkeypatch.setattr(env_mod, "_homebrew_keg_node_bin_dirs", after_the_nvm_root)
        try:
            env_mod.rescan_node_all_bin_dirs()
        finally:
            if second.ident is not None:
                second.join(30)
        assert not second.is_alive()
        assert env_mod._RESCANNED_NODE_DIRS == (str(new_bin),)

    async def test_a_folder_saved_on_the_windows_path_after_start_is_found_on_recheck(
        self, tmp_path, monkeypatch, owner_middleware, caplog
    ):
        """An installer added a folder to the PATH Windows saved, not to this process's.

        The registry read is stubbed (this host may have none). A failed read fails only a
        check that found nothing; a good one appends the new folder before the re-probe.
        """
        from kiro_crew import env_windows_path
        from kiro_crew.acp import client as acp_client
        from kiro_crew.agent_sdk.backends import launch_for

        started = _bin_dir(tmp_path)
        saved = tmp_path / "npm"
        saved.mkdir()
        reads = [None, (str(started), str(saved)), None]
        monkeypatch.setenv("PATH", str(started))
        monkeypatch.setattr(env_windows_path, "persisted_path_additions", lambda: reads.pop(0))
        # Only the temp folders may resolve the binary: the host's own install dirs,
        # mise and the explicit override could find a real ``dsh`` and flip the verdict.
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.setattr(acp_client, "augmented_path", lambda path: path)
        monkeypatch.setattr(acp_client, "_mise_which", lambda _tool: None)
        monkeypatch.delenv(launch_for(ACP_BACKEND_DEEPSEEK).bin_env_var, raising=False)

        client = await _client(owner_middleware)
        try:
            url, body = "/api/acp-backends/recheck", {"backend": ACP_BACKEND_DEEPSEEK}
            resp = await client.post(url, json=body)
            assert resp.status == 503
            failed = await resp.json()
            assert failed["code"] == "saved_path_read_failed"
            assert "Quit the terminal or desktop app" in failed["error"]
            assert "Quit the terminal or desktop app" in caplog.text
            assert os.environ["PATH"] == str(started)

            _install(saved, _binary_name())
            for _ in range(2):  # the good read, then a failed one that hides nothing
                resp = await client.post(url, json=body)
                assert resp.status == 200
                rechecked = (await resp.json())["backend"]
                assert rechecked["installed"] == INSTALLED
                assert rechecked["restart_required"] is False
                assert os.environ["PATH"].split(os.pathsep) == [str(started), str(saved)]
        finally:
            await client.close()

    async def test_an_unknown_backend_is_refused_over_http(self, monkeypatch, owner_middleware):
        """The id validation, through the router rather than the handler alone."""
        client = await _client(owner_middleware)
        try:
            resp = await client.post(
                "/api/acp-backends/recheck",
                data=json.dumps({"backend": "not-a-backend"}),
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "unknown_agent_backend"
        finally:
            await client.close()

    async def test_the_recheck_route_rejects_a_GET(self, owner_middleware):
        """The verb is the contract: a replayable read may not clear the cache."""
        client = await _client(owner_middleware)
        try:
            resp = await client.get("/api/acp-backends/recheck")
            assert resp.status == 405
        finally:
            await client.close()


class TestGenerationFence:
    """A resolution already in flight cannot undo a re-check's clear.

    Every publish site checks the sentinel, awaits its resolver, then assigns, so a stale
    miss could land after the clear. The resolver blocks on an event until the clear lands.
    """

    async def test_a_pre_clear_resolution_does_not_revive_the_stale_miss(self, monkeypatch):
        """The race, driven deterministically through the shipped publish shape.

        The resolver blocks until this test releases it, so the clear is guaranteed to
        land mid-flight rather than by luck.
        """
        from kiro_crew.acp import client

        monkeypatch.setattr(client, "_self_served_bin_caches", {})
        monkeypatch.setattr(client, "_resolution_generation", {})

        release = threading.Event()
        started = threading.Event()

        def _pre_install_answer(backend: str):
            """The answer from before the install, held open by the test."""
            started.set()
            release.wait(5)
            return (None, "/usr/bin")

        monkeypatch.setattr(client, "_resolve_self_served_bin", _pre_install_answer)

        async def _publish_like_the_spawn_path() -> tuple:
            """The shipped fence: capture the epoch, await, publish only if current."""
            epoch = client._resolution_epoch(ACP_BACKEND_OPENCODE)
            resolved = await asyncio.to_thread(
                client._resolve_self_served_bin, ACP_BACKEND_OPENCODE
            )
            if client._resolution_epoch(ACP_BACKEND_OPENCODE) == epoch:
                client._self_served_bin_caches[ACP_BACKEND_OPENCODE] = resolved
            return resolved

        spawn = asyncio.create_task(_publish_like_the_spawn_path())
        await asyncio.to_thread(started.wait, 5)

        # The operator installs the component and presses Re-check WHILE that resolve
        # is still in flight.
        from kiro_crew.agent_sdk.drivers import acp as driver

        driver.forget_cached_resolution(ACP_BACKEND_OPENCODE)

        release.set()
        stale = await spawn

        # It used its own pre-install answer for its own session, and did NOT write it
        # back over the clear -- so the next spawn still resolves fresh.
        assert stale == (None, "/usr/bin")
        assert ACP_BACKEND_OPENCODE not in client._self_served_bin_caches

    async def test_removing_the_fence_would_revive_it(self, monkeypatch):
        """Mutation check: the same interleaving WITHOUT the generation comparison.

        Asserts the test above is load-bearing. If this did not revive the miss, the
        fence would be guarding nothing and the case above would pass either way.
        """
        from kiro_crew.acp import client

        monkeypatch.setattr(client, "_self_served_bin_caches", {})
        monkeypatch.setattr(client, "_resolution_generation", {})

        async def _unfenced() -> tuple:
            resolved = (None, "/usr/bin")
            await asyncio.sleep(0)
            # No epoch comparison -- the pre-fence shape.
            client._self_served_bin_caches[ACP_BACKEND_OPENCODE] = resolved
            return resolved

        client.bump_resolution_generation(ACP_BACKEND_OPENCODE)
        await _unfenced()
        assert ACP_BACKEND_OPENCODE in client._self_served_bin_caches

    async def test_a_clear_bumps_the_generation(self, monkeypatch):
        """The wiring, so the fence cannot be left un-armed by the clear."""
        from kiro_crew.acp import client
        from kiro_crew.agent_sdk.drivers import acp as driver

        monkeypatch.setattr(client, "_resolution_generation", {})
        monkeypatch.setattr(client, "_self_served_bin_caches", {})
        before = client._resolution_epoch(ACP_BACKEND_OPENCODE)
        driver.forget_cached_resolution(ACP_BACKEND_OPENCODE)
        assert client._resolution_epoch(ACP_BACKEND_OPENCODE) == before + 1

    async def test_both_pi_caches_share_one_generation(self, monkeypatch):
        """pi keeps two caches under one id, so one bump has to fence both."""
        from kiro_crew.acp import client
        from kiro_crew.agent_sdk.drivers import acp as driver

        monkeypatch.setattr(client, "_resolution_generation", {})
        monkeypatch.setattr(client, "_pi_acp_argv_cache", (None, "/usr/bin"), raising=False)
        monkeypatch.setattr(client, "_pi_bin_cache", (None, "/usr/bin"), raising=False)
        before = client._resolution_epoch(ACP_BACKEND_PI)
        driver.forget_cached_resolution(ACP_BACKEND_PI)
        assert client._resolution_epoch(ACP_BACKEND_PI) == before + 1
        assert client._pi_acp_argv_cache is client._UNRESOLVED
        assert client._pi_bin_cache is client._UNRESOLVED

    async def test_one_backends_bump_does_not_fence_another(self, monkeypatch):
        """A re-check of one harness must not make another re-resolve."""
        from kiro_crew.acp import client
        from kiro_crew.agent_sdk.drivers import acp as driver

        monkeypatch.setattr(client, "_resolution_generation", {})
        monkeypatch.setattr(client, "_self_served_bin_caches", {})
        driver.forget_cached_resolution(ACP_BACKEND_OPENCODE)
        assert client._resolution_epoch(ACP_BACKEND_CLAUDE) == 0


class TestAMovedHarnessStartsFromItsNewPath:
    """A row that reads installed is one the next session can start, with no re-check."""

    @pytest.mark.parametrize("bare_override", [False, True])
    async def test_a_self_served_harness(self, tmp_path, monkeypatch, bare_override):
        from kiro_crew import env_node_windows
        from kiro_crew.acp import client, launch
        from kiro_crew.agent_sdk.backends import launch_for

        old_dir, new_dir = tmp_path / "a", tmp_path / "b"
        old_dir.mkdir()
        new_dir.mkdir()
        monkeypatch.setenv("PATH", os.pathsep.join([str(old_dir), str(new_dir)]))
        monkeypatch.setattr(client, "augmented_path", lambda path: path)
        # The host's own override, mise and npm folder could each answer for the fixture.
        override_env = launch_for(ACP_BACKEND_DEEPSEEK).bin_env_var
        monkeypatch.delenv(override_env, raising=False)
        monkeypatch.setattr(client, "_mise_which", lambda _tool: None)
        monkeypatch.setattr(env_node_windows, "npm_global_dirs", lambda _home: [])
        old = _install(old_dir, "custom" if bare_override else _binary_name())
        if bare_override:
            # A name relative to the gateway's directory, not one PATH answers.
            monkeypatch.chdir(old_dir)
            monkeypatch.setenv(override_env, old.name)
        first = (await launch.resolve_self_served_launch(ACP_BACKEND_DEEPSEEK))[0]
        assert Path(first).samefile(old)

        old.unlink()
        # Gone everywhere: refused, and the miss is not cached, so a reinstall just works.
        with pytest.raises(client.AcpError, match="not found"):
            await launch.resolve_self_served_launch(ACP_BACKEND_DEEPSEEK)
        new = _install(new_dir, _binary_name())

        row = probe.probe_backend(ACP_BACKEND_DEEPSEEK)
        assert row.installed == INSTALLED and probe.startable_now(row)
        binary, argv, _label, _stderr = await launch.resolve_self_served_launch(
            ACP_BACKEND_DEEPSEEK
        )
        assert argv[0] == binary and Path(binary).samefile(new)
        assert launch._self_served_bin_caches[ACP_BACKEND_DEEPSEEK][0] == binary

    async def test_the_claude_adapter(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client
        from kiro_crew.acp.harness import claude
        from kiro_crew.agent_sdk.drivers import acp as driver

        stale = ([str(tmp_path / "gone" / "index.js")], "")
        moved = tmp_path / "index.js"
        moved.write_text("", encoding="utf-8")
        monkeypatch.setattr(claude, "_claude_acp_argv_cache", stale)
        monkeypatch.setattr(claude, "_resolve_claude_acp_bin", lambda: (None, "/searched"))
        with pytest.raises(client.AcpError, match="not found"):
            await claude._resolve_claude_argv()
        assert claude._claude_acp_argv_cache is stale

        monkeypatch.setattr(claude, "_resolve_claude_acp_bin", lambda: ([str(moved)], ""))
        read = []
        monkeypatch.setattr(
            client, "_claude_adapter_known_version", lambda argv: read.append(argv) or "999.0.0"
        )
        assert driver.claude_adapter_honours_session_options() is True
        assert read == [[str(moved)]]
        assert await claude._resolve_claude_argv() == [str(moved)]
        assert claude._claude_acp_argv_cache == ([str(moved)], "")

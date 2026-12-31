"""Shared autouse fixtures and helpers for the app registry suites.

``test_apps_registry.py`` and its topic siblings (``test_apps_registry_timeout_reaping.py``,
``test_apps_registry_identity_admission.py``, ``test_apps_registry_git_transport.py`` and
``test_apps_registry_desktop_layout.py``) import the three module-wide autouse fixtures from
here, so every registry test keeps the same pins: registry execution is admitted, the
official catalog answers "app absent", and the sandbox wrapper does not depend on this
host's namespace support. ``_identity_harness`` drives ``install_from_registry`` to the
identity gate, ``refused_update_git_argvs`` records the git commands that roll a refused
update back, and ``git_words`` reads a git argv without its leading ``-c`` overrides.
This is a plain module, not a conftest.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew.apps import registry


class _CommunicatedStdout(asyncio.StreamReader):
    """A real reader carrying its double's ``communicate()`` stdout, then EOF.

    The double's ``communicate()`` runs on the first read, so whatever it does
    (make the clone's tree, set an event, hang until cancelled) happens while the
    clone waits on the child's output.
    """

    def __init__(self, proc: Any) -> None:
        super().__init__()
        self._proc = proc
        self._fed = False

    async def read(self, n: int = -1) -> bytes:
        if not self._fed:
            self._fed = True
            out, _ = await self._proc.communicate()
            if out:
                self.feed_data(out)
            self.feed_eof()
        return await super().read(n)


class CommunicatedProc:
    """Base for a spawn double whose ``communicate()`` answers for the child.

    An app install or update reads its download's output from a real process's
    ``stdout`` as it arrives and then awaits ``wait()``. This gives a double both:
    ``stdout`` is a real :class:`asyncio.StreamReader` carrying what its
    ``communicate()`` returns, and ``wait()`` returns ``returncode``. A double that
    defines its own ``wait`` keeps it, and ``communicate()`` still answers every
    other spawn.
    """

    returncode: int | None

    @property
    def stdout(self) -> asyncio.StreamReader:
        reader = self.__dict__.get("_communicated_stdout")
        if reader is None:
            reader = self.__dict__["_communicated_stdout"] = _CommunicatedStdout(self)
        return reader

    async def wait(self) -> int | None:
        return self.returncode


@pytest.fixture(autouse=True)
def _explicit_registry_execution_admission(_floor_monkeypatch):
    """These tests must reach admitted registry subprocess paths."""
    _floor_monkeypatch.setattr(
        "kiro_crew.apps.execution.third_party_execution_allowed", lambda: True
    )


@pytest.fixture(autouse=True)
def _catalog_absent(_floor_monkeypatch):
    """Pin "official catalog reachable, app absent" for the whole module.

    ``get_registry_app`` (patched to a stub in most tests here) is, in its real
    implementation, upstream of ``official_catalog.inventory_for_install``, whose
    real lookup performs a fresh uncached HTTPS fetch on every call. A test that
    exercises the real ``get_registry_app``/catalog path (rather than stubbing it
    directly) would otherwise depend on the runner's live network being up. A
    test that wants a different catalog answer overrides this by monkeypatching
    the same seam itself (see ``TestCatalogAppsIncludesExternalRegistries``).
    """
    _floor_monkeypatch.setattr(
        "kiro_crew.apps.official_catalog.inventory_for_install",
        lambda name: None,
    )


@pytest.fixture(autouse=True)
def unsandboxed_spawn(_floor_monkeypatch):
    """Decouple this module's timeout/reap tests from the host's sandbox capability.

    Every test here asserts process-group signalling and reaping, and they mock
    ``create_subprocess_exec``, so no child process ever actually runs. What they
    must not depend on is whether THIS host can build a namespace sandbox: a CI
    runner with ``kernel.apparmor_restrict_unprivileged_userns=1`` legitimately
    cannot, and ``wrap_argv`` then fail-closes by design. Without this fixture the
    tests pass only when the capability probe returns a false positive on such
    hosts. Autouse because the coupling is a property of the whole module, not of
    individual tests. Sandbox construction is covered by ``test_sandbox_*.py``.
    """
    from kiro_crew import sandbox

    _floor_monkeypatch.setattr(sandbox, "_allow_unsandboxed_exec", lambda: True)


@pytest.fixture(autouse=True)
def _install_script_runs_on_this_host(_floor_monkeypatch):
    """Let ``setup.onInstall`` reach its (mocked) spawn on every host.

    On native Windows the install transaction refuses ``onInstall`` before any
    spawn, because the hook runs through ``/bin/bash``. These suites drive the
    POSIX script path with a faked subprocess and assert what follows it, so
    they pin the platform refusal off; the refusal itself is covered by its own
    tests in ``test_apps_registry_timeout_reaping.py``, which put it back.
    """
    _floor_monkeypatch.setattr(registry, "_install_script_platform_refusal", lambda: None)
    _floor_monkeypatch.setattr(registry, "hook_bash", lambda: "/bin/bash")


def _identity_harness(monkeypatch, src, *, cloned_manifest, prefetched=None):
    """Common monkeypatch set for driving install_from_registry to the identity gate."""
    entry = {"name": "demoapp", "repo": "https://example.com/demo.git", "branch": "main"}
    monkeypatch.setattr(registry, "get_registry_app", lambda n: entry)
    monkeypatch.setattr(registry, "_entry_git_url", lambda e: "https://example.com/demo.git")

    async def _fake_manifest(*args, **kwargs):
        return prefetched or {}

    monkeypatch.setattr(registry, "_fetch_app_manifest", _fake_manifest)
    monkeypatch.setattr(registry, "app_admission_denied", lambda *a, **k: None)
    monkeypatch.setattr(registry, "sel", lambda: MagicMock())
    monkeypatch.setattr(registry, "app_source_dir", lambda n: src)

    async def _fake_build(git_url, name, log_lines, branch="main", **kwargs):
        # Capture BEFORE materializing, mirroring production's pre-clone
        # snapshot (and its effective-fresh reset after a move-aside).
        preexisted = (src / ".git").is_dir()
        src.mkdir(parents=True, exist_ok=True)
        (src / "app.json").write_text(json.dumps(cloned_manifest), encoding="utf-8")
        return {
            "ok": True,
            "pkg_dir": src,
            "_checkout_preexisted": preexisted,
            "_pre_pull_commit": "",
        }

    monkeypatch.setattr(registry, "_clone_build_app", _fake_build)


def git_words(argv) -> list[str]:
    """*argv* without the ``-c KEY=VALUE`` pairs spliced in right after the executable,
    and with git, which the registry runs by its absolute path, named ``git``."""
    rest = list(argv[1:])
    while rest[:1] == ["-c"]:
        del rest[:2]
    return ["git" if Path(argv[0]).stem == "git" else argv[0], *rest]


async def refused_update_git_argvs(monkeypatch, src, git_url: str) -> list[list[str]]:
    """The argv of each git command the rollback of a refused update spawns, unwrapped.

    *src* becomes a pre-existing checkout whose pull lands a manifest the admission
    policy refuses, so ``_clone_build_app`` (cloning *git_url*) rolls it back with
    ``git reset --keep`` and, with no manifest snapshot, a ``git checkout`` of the
    manifest. Each spawned child exits 0 at once.
    """
    (src / ".git").mkdir(parents=True)
    monkeypatch.setattr(registry, "app_source_dir", lambda n: src)
    monkeypatch.setattr(registry, "sel", lambda: MagicMock())
    monkeypatch.setattr(registry, "_resolved_clone_commit", lambda root: "b" * 40)

    async def _pull(url, branch, dest, log_lines, **kwargs):
        (dest / "app.json").write_text(json.dumps({"name": "demoapp"}), encoding="utf-8")

    monkeypatch.setattr(registry, "_git_clone_or_pull", _pull)
    monkeypatch.setattr(registry, "app_admission_denied", lambda *a, **k: "unsigned under policy")
    spawned: list[list[str]] = []

    class _Exited:
        returncode = 0
        # Above every supported platform's pid_max: a stray signal reaches no process.
        pid = 99_999_999_999

        async def communicate(self):
            return b"", b""

    async def _spawn(*argv, **kwargs):
        spawned.append(list(argv))
        return _Exited()

    monkeypatch.setattr(registry, "create_subprocess_limited", _spawn)
    monkeypatch.setattr(registry, "wrap_argv", lambda cmd, mode="", **_kwargs: (cmd, None))
    monkeypatch.setattr(registry, "cgroup_scope_argv", lambda cmd: cmd)
    result = await registry._clone_build_app(git_url, "demoapp", [])
    assert result["ok"] is False, result
    assert [git_words(argv)[1:3] for argv in spawned] == [
        ["reset", "--keep"],
        ["--literal-pathspecs", "checkout"],
    ], spawned
    return spawned

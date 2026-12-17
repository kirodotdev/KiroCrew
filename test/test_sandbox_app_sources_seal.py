"""``app-sources`` is read-only inside the sandbox; the installer re-opens one checkout.

The checkouts under ``app-sources`` are what an install or update builds and copies an app
from, and a self-managed app's ``openCommand`` may start code from one. The agent file
tools already refuse to write there, so a sandboxed shell must not be able to either. The
registry installer (git clone, checkout, install script) runs inside the sandbox too, so it
names the one checkout it writes as a write carve-out and every other checkout stays sealed.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from apps_registry_coverage_helpers import pip_importable_fixture  # noqa: F401
from test_sandbox_launcher_program import RecordingLibc, launch, refusal

from kiro_crew import sandbox, sandbox_launcher_program, sandbox_plan
from kiro_crew.apps import registry
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.registry_pipeline import checkout, recovery
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_LEAF = "app-sources"
_MODES = ("standard", "cc", "strict")
_CREW_PREFIXES = (".kiro/crew", ".kirocrew")
_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX launcher only")
_LINUX_ONLY = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace launcher is Linux-only"
)

_MS_BIND = 4096
_MS_REMOUNT = 32
_MS_RDONLY = 1


@pytest.fixture(autouse=True)
def _no_host_ssh_probe(_floor_monkeypatch):
    """A namespace plan asks the host's ``ssh -V``; the answer does not move any seal."""
    _floor_monkeypatch.setattr(sandbox, "_ssh_supports_accept_new", lambda: True)


@pytest.fixture
def data_home(monkeypatch, tmp_path) -> Path:
    """One relocated data home for the sandbox's seals and the installer's paths."""
    home = tmp_path / "crew-home"
    (home / _LEAF).mkdir(parents=True)
    monkeypatch.setattr(sandbox, "config_dir", lambda: home)
    monkeypatch.setattr(recovery, "config_dir", lambda: home)
    return home


def _crew_path(prefix: str, leaf: str) -> str:
    return os.path.join(os.path.expanduser("~"), f"{prefix}/{leaf}")


def test_the_leaf_is_read_only_not_hidden_and_pre_created() -> None:
    assert _LEAF in sandbox._CREW_READONLY_LEAVES
    assert _LEAF not in sandbox._CREW_HIDDEN_LEAVES
    assert _LEAF not in sandbox._CREW_SANDBOX_VISIBLE_LEAVES
    # Absent, the seal is skipped and a shell could create the root and plant a checkout.
    assert _LEAF in sandbox._CREW_PRECREATE_READONLY_DIR_LEAVES


@_POSIX_ONLY
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("prefix", _CREW_PREFIXES)
def test_linux_seals_the_checkout_root_read_only(mode: str, prefix: str) -> None:
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, mode)
    assert _crew_path(prefix, _LEAF) in set(
        plan.readonly
    ), f"app-sources is writable through the {mode} sandbox"
    assert _crew_path(prefix, _LEAF) not in set(plan.sensitive_dirs)


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("prefix", _CREW_PREFIXES)
def test_macos_denies_writes_but_not_reads(mode: str, prefix: str) -> None:
    profile = sandbox._build_seatbelt_profile(mode)
    target = _crew_path(prefix, _LEAF)
    assert f'(deny file-write* (subpath "{target}"))' in profile
    assert f'(deny file-read* (subpath "{target}"))' not in profile


@_LINUX_ONLY
@pytest.mark.parametrize("mode", _MODES)
def test_an_in_sandbox_write_is_refused_by_a_read_only_bind(
    mode: str, tmp_path, monkeypatch
) -> None:
    """Drive the launcher's seal stage: the root is bound over itself, then remounted RO."""
    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / ".kiro" / "crew" / _LEAF
    root.mkdir(parents=True)
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, mode)
    assert str(root) in plan.readonly
    libc = RecordingLibc()
    run = launch(tmp_path, sandbox_plan.namespace_payload(plan), libc=libc)

    assert refusal(sandbox_launcher_program.seal_readonly, run) is None
    on_root = [c for c in libc.calls if c.target_path == os.path.realpath(root)]
    assert len(on_root) == 2, "app-sources was not bound and sealed"
    bind, seal = on_root
    assert bind.flags == _MS_BIND
    sealing = _MS_REMOUNT | _MS_BIND | _MS_RDONLY
    assert seal.flags & sealing == sealing


@_POSIX_ONLY
class TestTheInstallerReOpensOneCheckout:
    @pytest.mark.parametrize(
        "backend", [sandbox_plan.BACKEND_NAMESPACE, sandbox_plan.BACKEND_SEATBELT]
    )
    def test_a_checkout_directly_under_the_root_is_approved(self, backend, data_home) -> None:
        mine = data_home / _LEAF / "mine"
        mine.mkdir()
        plan = sandbox._spawn_plan(backend, "standard", extra_writable_dirs=(str(mine),))
        assert os.path.normpath(str(mine)) in plan.writable
        assert plan.refusals == ()
        # The siblings and the root itself stay sealed.
        assert os.path.normpath(str(data_home / _LEAF)) in plan.readonly

    @pytest.mark.parametrize(
        "backend", [sandbox_plan.BACKEND_NAMESPACE, sandbox_plan.BACKEND_SEATBELT]
    )
    def test_the_root_itself_is_refused(self, backend, data_home) -> None:
        root = data_home / _LEAF
        plan = sandbox._spawn_plan(backend, "standard", extra_writable_dirs=(str(root),))
        assert os.path.normpath(str(root)) not in plan.writable
        assert plan.refusals

    @pytest.mark.parametrize(
        "backend", [sandbox_plan.BACKEND_NAMESPACE, sandbox_plan.BACKEND_SEATBELT]
    )
    def test_no_other_read_only_leaf_gains_a_carve_out(self, backend, data_home) -> None:
        """``models`` is sealed like ``app-sources`` and stays closed to a carve-out."""
        inside = data_home / "models" / "x"
        inside.mkdir(parents=True)
        plan = sandbox._spawn_plan(backend, "standard", extra_writable_dirs=(str(inside),))
        assert os.path.normpath(str(inside)) not in plan.writable

    def test_the_run_directory_keeps_its_carve_outs(self, data_home) -> None:
        own = data_home / "run" / "t" / "probe"
        own.mkdir(parents=True)
        plan = sandbox._spawn_plan(
            sandbox_plan.BACKEND_NAMESPACE, "standard", extra_writable_dirs=(str(own),)
        )
        assert os.path.normpath(str(own)) in plan.writable


class TestTheCarveoutTheInstallerAsks:
    def test_an_existing_checkout_under_the_root_is_named(self, data_home) -> None:
        mine = data_home / _LEAF / "mine"
        mine.mkdir()
        assert recovery.checkout_write_carveout(mine) == (str(mine),)

    def test_an_absent_checkout_is_not_named(self, data_home) -> None:
        assert recovery.checkout_write_carveout(data_home / _LEAF / "absent") == ()

    def test_a_path_outside_the_root_needs_none(self, data_home, tmp_path) -> None:
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        assert recovery.checkout_write_carveout(scratch) == ()
        assert recovery.checkout_write_carveout(data_home / "models") == ()

    @_POSIX_ONLY
    def test_a_link_in_place_of_the_checkout_is_not_named(self, data_home, tmp_path) -> None:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        link = data_home / _LEAF / "mine"
        link.symlink_to(elsewhere)
        assert recovery.checkout_write_carveout(link) == ()

    def test_a_directory_inside_the_checkout_names_the_checkout(self, data_home) -> None:
        """A build in a subdirectory still re-opens the checkout, never the subdirectory."""
        mine = data_home / _LEAF / "mine"
        nested = mine / "packages" / "web"
        nested.mkdir(parents=True)
        assert recovery.checkout_write_carveout(nested) == (str(mine),)
        assert recovery.checkout_write_carveout(data_home / _LEAF) == ()

    def test_a_clone_gets_an_empty_directory_made_by_the_gateway(self, data_home) -> None:
        dest = data_home / _LEAF / "fresh"
        assert checkout._clone_carveout(dest) == (str(dest),)
        assert dest.is_dir() and not any(dest.iterdir())

    def test_a_clone_outside_the_root_is_left_alone(self, data_home, tmp_path) -> None:
        dest = tmp_path / "scratch" / "clone"
        assert checkout._clone_carveout(dest) == ()
        assert not dest.exists()


def _seatbelt_runner(profile: str):
    def run(*cmd: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            ["/usr/bin/sandbox-exec", "-p", profile, *cmd],
            capture_output=True,
            check=False,
            timeout=FALLBACK_TIMEOUT_SECS,
        )

    return run


def _require_sandbox_exec() -> None:
    if sys.platform != "darwin":
        pytest.skip("needs macOS sandbox-exec")
    # On a GitHub macOS runner a missing or refused sandbox-exec fails the test, so a
    # green shard means the kernel ran it and not that it was skipped.
    on_ci = os.environ.get("GITHUB_ACTIONS") == "true"
    if not os.path.exists("/usr/bin/sandbox-exec"):
        if on_ci:
            pytest.fail("the macOS runner has no /usr/bin/sandbox-exec")
        pytest.skip("needs macOS sandbox-exec")
    probe = subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"],
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        if on_ci:
            pytest.fail(f"sandbox-exec cannot apply a profile on the runner: {probe.stderr!r}")
        pytest.skip("already inside a sandbox: sandbox_apply is refused")


def test_the_kernel_refuses_a_write_into_app_sources_except_the_named_checkout(
    monkeypatch, tmp_path
) -> None:
    """Run the rendered profile under the real ``sandbox-exec`` (macOS only).

    A shell may read every checkout but write none; the one checkout the installer names
    takes writes, renames and new files, and its sibling still refuses them. Only a
    temporary HOME is used.
    """
    _require_sandbox_exec()
    # Seatbelt matches the resolved path, and macOS temp dirs sit behind a symlink.
    home = (tmp_path / "home").resolve()
    root = home / ".kiro" / "crew" / _LEAF
    mine, other = root / "mine", root / "other"
    mine.mkdir(parents=True)
    other.mkdir()
    (other / "app.py").write_text("print('original')")
    monkeypatch.setenv("HOME", str(home))
    run = _seatbelt_runner(sandbox._build_seatbelt_profile("standard"))

    assert run("/bin/cat", str(other / "app.py")).returncode == 0
    for target in (other / "app.py", other / "new.py", root / "planted"):
        wrote = run("/bin/sh", "-c", f": > '{target}'")
        assert wrote.returncode != 0, f"a sandboxed shell wrote {target}"
    assert (other / "app.py").read_text() == "print('original')"
    assert not (other / "new.py").exists() and not (root / "planted").exists()
    assert run("/bin/mv", str(other), str(root / "moved")).returncode != 0
    assert other.is_dir()

    run = _seatbelt_runner(
        sandbox._build_seatbelt_profile("standard", extra_writable_dirs=(str(mine),))
    )
    wrote = run(
        "/bin/sh",
        "-c",
        f"mkdir '{mine}/pkg' && : > '{mine}/pkg/f' && mv '{mine}/pkg/f' '{mine}/g'",
    )
    assert wrote.returncode == 0, wrote.stderr
    assert (mine / "g").exists()
    assert run("/bin/sh", "-c", f": > '{other}/new.py'").returncode != 0
    assert not (other / "new.py").exists()


@pytest.mark.asyncio
async def test_the_app_build_re_opens_its_checkout(
    monkeypatch, data_home, pip_importable: None
) -> None:
    """``npm install`` and ``pip install`` write into the checkout, so the build names it."""
    mine = data_home / _LEAF / "mine"
    build_dir = mine / "sub"
    build_dir.mkdir(parents=True)
    (build_dir / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    seen: list[dict] = []

    async def _wrap(argv, **kwargs):
        seen.append(kwargs)
        raise RuntimeError("stop before spawning")

    monkeypatch.setattr(registry, "wrap_argv_async", _wrap)

    with pytest.raises(RuntimeError, match="stop before spawning"):
        await registry._run_app_build(
            build_dir, "demo", [], manifest=AppManifest.from_dict({}), self_managed=False
        )

    assert [kw.get("extra_writable_dirs") for kw in seen] == [(str(mine),)]


@_POSIX_ONLY
class TestASymlinkedDataHome:
    """A data home reached through a link: the build directory arrives resolved."""

    @pytest.fixture
    def linked_home(self, monkeypatch, tmp_path) -> tuple[Path, Path]:
        real = tmp_path / "real"
        (real / "crew-home" / _LEAF / "mine" / "sub").mkdir(parents=True)
        link = tmp_path / "link"
        link.symlink_to(real)
        home = link / "crew-home"
        monkeypatch.setattr(sandbox, "config_dir", lambda: home)
        monkeypatch.setattr(recovery, "config_dir", lambda: home)
        return home, real / "crew-home"

    def test_a_resolved_build_directory_still_names_its_checkout(self, linked_home) -> None:
        home, real = linked_home
        assert recovery.checkout_write_carveout(real / _LEAF / "mine" / "sub") == (
            str(home / _LEAF / "mine"),
        )

    @pytest.mark.parametrize(
        "backend", [sandbox_plan.BACKEND_NAMESPACE, sandbox_plan.BACKEND_SEATBELT]
    )
    def test_the_plan_places_the_carve_out_under_both_spellings(self, backend, linked_home) -> None:
        home, real = linked_home
        mine = str(home / _LEAF / "mine")
        plan = sandbox._spawn_plan(backend, "standard", extra_writable_dirs=(mine,))
        assert plan.refusals == ()
        assert os.path.realpath(mine) in plan.writable


def test_a_delegated_workspace_inside_a_checkout_is_refused(data_home, monkeypatch) -> None:
    """kiro-cli's own sandbox treats the workspace as writable, so the spawn is refused."""
    mine = data_home / _LEAF / "mine"
    mine.mkdir()
    monkeypatch.setattr(sandbox, "_resolved_kiro_agents_targets", lambda: [])
    monkeypatch.setattr(sandbox.sys, "platform", "win32")  # a delegated platform
    reason = sandbox.delegated_workspace_exposes_sealed_target(str(mine))
    assert reason is not None and "sealed app source checkouts" in reason, reason


@pytest.mark.asyncio
async def test_a_cancel_during_the_clone_hop_leaves_no_empty_checkout(
    data_home, monkeypatch
) -> None:
    """The worker that makes the directory is settled before the cancel propagates."""
    import asyncio

    dest = data_home / _LEAF / "fresh"
    loop = asyncio.get_running_loop()
    real = checkout._clone_carveout
    task: asyncio.Future | None = None

    def _cancelled_mid_hop(path):
        # The cancel lands while the worker is still making the directory.
        assert task is not None
        loop.call_soon_threadsafe(task.cancel)
        return real(path)

    monkeypatch.setattr(checkout, "_clone_carveout", _cancelled_mid_hop)
    task = asyncio.ensure_future(checkout._clone_carveout_settled(dest))
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not dest.exists()


@pytest.mark.asyncio
async def test_a_refused_clone_wrap_leaves_no_empty_checkout(data_home, monkeypatch) -> None:
    """The gateway made the destination; a sandbox that refuses the clone removes it."""
    dest = data_home / _LEAF / "fresh"
    made: list[bool] = []

    def _refuse(cmd, mode="", **kwargs):
        made.append(dest.is_dir())
        raise RuntimeError("no sandbox backend")

    monkeypatch.setattr(registry, "is_clone_host_trusted", lambda _url: True)
    monkeypatch.setattr(registry, "wrap_argv", _refuse)

    with pytest.raises(RuntimeError, match="no sandbox backend"):
        await registry._git_clone_or_pull("https://github.com/o/demo.git", "main", dest, [])

    assert made == [True], "the clone never reached the sandbox wrap with its directory made"
    assert not dest.exists()


@pytest.mark.parametrize(
    "module, function, needle",
    [
        (
            "kiro_crew.apps.registry_pipeline.checkout",
            "_local_checkout",
            "extra_writable_dirs=await asyncio.to_thread(checkout_write_carveout, dest)",
        ),
        (
            "kiro_crew.apps.registry_pipeline.checkout",
            "_git_fetch_ref",
            "extra_writable_dirs=await asyncio.to_thread(checkout_write_carveout, dest)",
        ),
        (
            "kiro_crew.apps.registry_pipeline.checkout",
            "_git_clone_or_pull",
            "extra_writable_dirs=await _clone_carveout_settled(dest)",
        ),
        (
            "kiro_crew.apps.registry_pipeline.install",
            "install_from_registry",
            "checkout_write_carveout, clone_root",
        ),
        (
            "kiro_crew.apps.registry_pipeline.install_rollback",
            "_unpoison_rejected_checkout",
            "checkout_write_carveout, pkg_dir",
        ),
    ],
)
def test_every_sandboxed_installer_step_names_its_checkout(module, function, needle) -> None:
    """Each sandboxed installer spawn that writes the checkout passes the carve-out."""
    import importlib
    import inspect

    source = inspect.getsource(getattr(importlib.import_module(module), function))
    assert needle in source, f"{module}.{function} spawns without the checkout carve-out"

"""An empty legacy installation and all later restores share one fixed sandbox root."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys

import pytest

from kiro_crew import sandbox, sandbox_plan, sandbox_seatbelt, security
from kiro_crew.sandbox_memory_generation import pinned_generation_parent
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.fixture
def homes(tmp_path, monkeypatch):
    home, stable = tmp_path / "user", tmp_path / "crew"
    home.mkdir()
    stable.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(stable))
    monkeypatch.delenv("KIROCREW_POD", raising=False)
    monkeypatch.setattr(sandbox, "_ssh_supports_accept_new", lambda: True)
    return home, stable


def test_file_gate_covers_fixed_parent_and_future_files(homes):
    home, stable = homes
    for root in (stable, home / ".kiro" / "crew", home / ".kirocrew"):
        target = root / "memory-generation"
        for path in (
            target,
            target / "pending/future/state",
            target / "active/member/memory.db-wal",
        ):
            assert security.is_sensitive_path(str(path))
            assert security.is_sensitive_write_path(str(path))
        assert str(target) in security.sandbox_credential_targets()
        assert not security.is_sensitive_path(str(root / "memory-generation-notes" / "draft"))
    assert security.is_sensitive_write_path(str(stable / "memory_cloud_sync" / "restore.json"))


@pytest.mark.skipif(os.name != "posix", reason="POSIX sandbox plans")
@pytest.mark.parametrize("tier", ["standard", "cc", "strict"])
@pytest.mark.parametrize("backend", [sandbox_plan.BACKEND_NAMESPACE, sandbox_plan.BACKEND_SEATBELT])
def test_legacy_plan_masks_one_permanent_parent(homes, tier, backend):
    home, stable = homes
    generation = stable / "memory-generation"
    assert not generation.exists()
    if backend == sandbox_plan.BACKEND_NAMESPACE:
        established = []
        sandbox._materialize_maskable_dirs(established)
        assert str(generation) in established
        assert stat.S_IMODE(generation.stat().st_mode) == 0o700
        assert list(generation.iterdir()) == []
        plan = sandbox._spawn_plan(backend, tier, required_mask_targets=tuple(established))
        payload = sandbox_plan.namespace_payload(plan)
        assert str(generation) in payload["required_mask_targets"]
        assert str(generation) in payload["seal_windowed_masks"]
    else:
        plan = sandbox._spawn_plan(backend, tier)
        profile = sandbox_seatbelt.render_seatbelt_profile(plan)
        assert not generation.exists()  # Seatbelt denies the name before the first publication.
    for root in (stable, home / ".kiro" / "crew", home / ".kirocrew"):
        target = str(root / "memory-generation")
        assert target in plan.sensitive_dirs
        assert not any(p.startswith(target + "/") for p in plan.sensitive_dirs)
        if backend == sandbox_plan.BACKEND_SEATBELT:
            for op in ("file-read*", "file-write*", "file-link"):
                assert f'(deny {op} (subpath "{target}"))' in profile
            assert f'(deny file-write* (literal "{root}"))' in profile


@pytest.mark.skipif(os.name != "posix", reason="POSIX sandbox plans")
@pytest.mark.parametrize(
    "option",
    [
        "extra_visible_dirs",
        "extra_private_dirs",
        "extra_readonly_windows",
        "extra_writable_dirs",
        "extra_expose_files",
    ],
)
def test_no_explicit_window_to_generation_even_through_alias(homes, tmp_path, option):
    _, stable = homes
    alias = tmp_path / "alias"
    alias.symlink_to(stable, target_is_directory=True)
    target = alias / "memory-generation" / "pending"
    for backend in (sandbox_plan.BACKEND_NAMESPACE, sandbox_plan.BACKEND_SEATBELT):
        with pytest.raises(
            sandbox.SandboxCeilingUnsealable, match="window onto the memory generation"
        ):
            sandbox._spawn_plan(backend, "standard", **{option: (str(target),)})


@pytest.mark.parametrize(
    "platform,delegated,mask",
    [
        ("win32", False, True),
        ("darwin", True, True),
        ("linux", False, False),
    ],
)
def test_unavailable_publication_does_not_create_a_parent(
    homes, monkeypatch, platform, delegated, mask
):
    _, stable = homes
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sandbox, "spawn_delegates_masking", lambda: delegated)
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "standard")
    monkeypatch.setattr(sandbox, "credential_mask_applies", lambda _: mask)
    with pytest.raises(sandbox.SandboxCeilingUnsealable), pinned_generation_parent():
        pytest.fail("could stage without the fixed mask")
    assert not (stable / "memory-generation").exists()


def _unmasked_launch(monkeypatch, platform: str) -> None:
    """Make ``wrap_argv`` take a branch that hands back an unwrapped child."""
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr(sandbox, "_warn_mode_off_unconfined", lambda *_: None)
    monkeypatch.setattr(sandbox, "enclosing_sandbox_tier", lambda: None)
    monkeypatch.setattr(sandbox, "warn_readonly_layer_unenforced", lambda *_: None)
    monkeypatch.setattr(sandbox, "kiro_internal_sandbox_enabled", lambda: True)
    monkeypatch.setattr(sandbox, "_warn_aliased_strict_leaves", lambda: None)
    monkeypatch.setattr(
        sandbox, "_delegate_to_kiro_internal_sandbox", lambda *_a, **_k: (["kiro-cli"], None)
    )


@pytest.mark.parametrize("name", ["active", "pending"])
@pytest.mark.parametrize("platform,mode", [("linux", "off"), ("darwin", "standard")])
def test_a_home_that_loaded_memory_still_launches_without_the_mask(
    homes, monkeypatch, name, platform, mode
):
    """Turning the sandbox off after a load must not stop the Crew: an unmasked agent
    can already read the whole home, so a refusal here would protect nothing."""
    _, stable = homes
    generation = stable / "memory-generation" / name
    generation.mkdir(mode=0o700, parents=True)
    _unmasked_launch(monkeypatch, platform)
    assert sandbox.wrap_argv(["kiro-cli"], mode=mode, is_kiro_cli=True) == (["kiro-cli"], None)
    assert [entry.name for entry in (stable / "memory-generation").iterdir()] == [name]
    assert list(generation.iterdir()) == []


@pytest.mark.parametrize("platform,mode", [("linux", "off"), ("darwin", "standard")])
def test_an_unmasked_launch_writes_nothing_into_a_home_that_never_loaded(
    homes, monkeypatch, platform, mode
):
    _, stable = homes
    _unmasked_launch(monkeypatch, platform)
    assert sandbox.wrap_argv(["kiro-cli"], mode=mode, is_kiro_cli=True) == (["kiro-cli"], None)
    assert list(stable.iterdir()) == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory publication")
def test_a_load_can_start_after_an_unmasked_launch(homes, monkeypatch):
    """Admission reads the host as it is now. No earlier launch is on record."""
    from kiro_crew import sandbox_memory_generation as gen

    _, stable = homes
    _unmasked_launch(monkeypatch, "linux")
    assert sandbox.wrap_argv(["kiro-cli"], mode="off", is_kiro_cli=True) == (["kiro-cli"], None)
    monkeypatch.setattr(gen, "require_generation_publication_platform", lambda: None)
    with gen.pinned_generation_parent() as fd:
        assert os.listdir(fd) == []
    assert [entry.name for entry in stable.iterdir()] == ["memory-generation"]


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="native Crew sandbox required")
def test_publisher_and_sandbox_share_parent_without_selecting_a_generation(homes, monkeypatch):
    from kiro_crew import sandbox_memory_generation

    monkeypatch.setattr(
        sandbox_memory_generation, "require_generation_publication_platform", lambda: None
    )
    _, stable = homes
    root = stable / "memory-generation"
    with pinned_generation_parent() as fd:
        assert os.listdir(fd) == []
        identity = os.fstat(fd)
    assert stat.S_IMODE(identity.st_mode) == 0o700
    assert str(root) not in sandbox._materialize_maskable_dirs()  # Already present.
    with pinned_generation_parent() as fd:
        assert os.path.samestat(os.fstat(fd), identity)
        assert not (root / "active").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory mode")
def test_publication_accepts_empty_existing_parent_but_not_untrusted_contents(homes, monkeypatch):
    from kiro_crew import sandbox_memory_generation

    # Exercise only filesystem preparation; the capability gate has its own tests.
    monkeypatch.setattr(
        sandbox_memory_generation, "require_generation_publication_platform", lambda: None
    )
    _, home = homes
    parent = home / "memory-generation"
    parent.mkdir()
    parent.chmod(0o755)
    identity = parent.stat()
    with pinned_generation_parent() as fd:
        assert os.path.samestat(os.fstat(fd), identity)
        assert stat.S_IMODE(os.fstat(fd).st_mode) == 0o700
    (parent / "pending").mkdir(mode=0o700)
    parent.chmod(0o755)
    with pytest.raises(PermissionError, match="non-private"), pinned_generation_parent():
        pytest.fail("adopted a populated non-private directory")


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="native Crew sandbox required")
@pytest.mark.parametrize("kind", ["file", "directory-link"])
def test_malformed_parent_is_refused_in_place(homes, tmp_path, monkeypatch, kind):
    from kiro_crew import sandbox_memory_generation

    monkeypatch.setattr(
        sandbox_memory_generation, "require_generation_publication_platform", lambda: None
    )
    _, stable = homes
    target = stable / "memory-generation"
    if kind == "file":
        target.touch()
    else:
        target.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(sandbox.SandboxCeilingUnsealable):
        sandbox._materialize_maskable_dirs()
    with pytest.raises(OSError), pinned_generation_parent():
        pytest.fail("accepted a malformed publication parent")
    assert os.path.lexists(target)


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="native Crew sandbox required")
def test_running_legacy_sandbox_never_sees_a_later_publication(homes):
    import select

    _, stable = homes
    if sys.platform == "linux" and not sandbox.userns_available():
        pytest.skip("unprivileged user and mount namespaces are unavailable")
    if sys.platform == "darwin" and not shutil.which("sandbox-exec"):
        pytest.skip("sandbox-exec is unavailable")
    child = """
import os, sys
from pathlib import Path
home = Path(sys.argv[1]); root = home / 'memory-generation'
if sys.platform == 'linux':
    assert os.readlink('/proc/self/ns/mnt') != sys.argv[2]
for phase in ('pending', 'active'):
    assert (home / 'ordinary').read_text() == phase
    try:
        (root / phase / 'sentinel').read_bytes()
    except (PermissionError, FileNotFoundError):
        pass
    else:
        raise AssertionError(f'{phase} data is visible')
    try:
        (root / 'write-probe').touch()
    except OSError as exc:
        import errno
        assert exc.errno in (errno.EPERM, errno.EROFS, errno.EACCES)
    else:
        raise AssertionError('generation write was allowed')
    if phase == 'pending':
        print('ready', flush=True)
        assert sys.stdin.readline() == 'published\\n'
"""
    args = [sys.executable, "-I", "-c", child, str(stable)]
    if sys.platform == "linux":
        argv = sandbox.namespace_argv([*args, os.readlink("/proc/self/ns/mnt")], "standard")
        assert list((stable / "memory-generation").iterdir()) == []
    else:
        argv, _ = sandbox.sandbox_exec_argv(args, "standard")
    with pinned_generation_parent() as fd:
        root = stable / "memory-generation"
        os.mkdir("pending", 0o700, dir_fd=fd)
        (root / "pending/sentinel").write_bytes(b"synthetic")
        (stable / "ordinary").write_text("pending", encoding="utf-8")
        with subprocess.Popen(
            argv,
            cwd=stable,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        ) as proc:
            try:
                assert (
                    proc.stdout and select.select([proc.stdout], [], [], FALLBACK_TIMEOUT_SECS)[0]
                )
                if proc.stdout.readline().strip() != "ready":
                    _, error = proc.communicate(timeout=FALLBACK_TIMEOUT_SECS)
                    pytest.fail(f"sandbox did not reach publication barrier: {error}")
                os.rename("pending", "active", src_dir_fd=fd, dst_dir_fd=fd)
                (stable / "ordinary").write_text("active", encoding="utf-8")
                _, error = proc.communicate("published\n", timeout=FALLBACK_TIMEOUT_SECS)
                assert proc.returncode == 0, error
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
        assert os.path.samestat(os.fstat(fd), root.stat())
        assert (root / "active/sentinel").read_bytes() == b"synthetic"
        assert not (root / "write-probe").exists()

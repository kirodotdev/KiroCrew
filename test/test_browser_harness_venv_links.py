"""The Browser Harness and Strands venvs on a data home that cannot hold symlinks.

``os.symlink`` answers EPERM, as the Linux FAT and exFAT drivers do. One child runs the
real ``venv``; the installers' own steps run against a fake that fails as it does.
"""

from __future__ import annotations

import errno
import os
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew.acp.harness import strands as strands_mod
from kiro_crew.agent_sdk import strands_python_env as env_mod
from kiro_crew.browser_harness import build_deps, install, venv_links
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import default_timeout

linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux") or sys.maxsize <= 2**32,
    reason="venv links lib64 on 64-bit Linux",
)

#: The real ``venv``, as the installers create one, with symlinks refused; the child then
#: becomes the venv's own interpreter.
_REAL_VENV = """
import errno, os, sys
def refuse(src, dst, *args, **kwargs):
    raise OSError(errno.EPERM, os.strerror(errno.EPERM), str(dst))
os.symlink = refuse
target, script = sys.argv[1:]
sys.argv = ["-c", "--without-pip", target]
exec(script)
print("created", flush=True)
python = os.path.join(target, "bin", "python")
os.execv(python, [python, "-I", "-c", "import sys; print(sys.prefix != sys.base_prefix)"])
"""


def _refuse(src, dst, *args, **kwargs) -> None:
    raise OSError(errno.EPERM, os.strerror(errno.EPERM), str(dst))


def _run(argv: list[str], timeout: float = 0, **_kwargs) -> subprocess.CompletedProcess[str]:
    """``venv`` without symlinks, faked: a plain ``-m venv`` fails, as it has no ``lib64``."""
    if argv[3:4] == ["venv"]:
        return subprocess.CompletedProcess(argv, 1, "", f"not permitted: '{argv[-1]}/lib64'")
    if argv[3:4] == [venv_links._LINKLESS_VENV]:
        venv = Path(argv[-1])
        (venv / "bin").mkdir(parents=True, exist_ok=True)
        (venv / "bin" / "python").write_text("new copy", encoding="utf-8")
        (venv / "lib" / "python3.12" / "site-packages" / "pip").mkdir(parents=True, exist_ok=True)
        (venv / "pyvenv.cfg").write_text(f"executable = {sys.executable}\n", encoding="utf-8")
    return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.fixture(scope="module")
def real_venv(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[str]]:
    """A venv the real module made, and the verdict lines of the one child that made it."""
    root = tmp_path_factory.mktemp("no_symlinks")
    venv = root / "venv"
    (venv / "stale").mkdir(parents=True)
    (venv / "stale" / "file").write_text("", encoding="utf-8")
    (venv / "stale.txt").write_text("", encoding="utf-8")
    kept = venv.stat().st_ino
    done = subprocess.run(
        [sys.executable, "-I", "-c", _REAL_VENV, str(venv), venv_links._LINKLESS_VENV],
        cwd=root,
        capture_output=True,
        timeout=default_timeout(),
        **UTF8_TEXT,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert venv.stat().st_ino == kept, "a mount point cannot be removed, so it is only emptied"
    return venv, done.stdout.split()


@linux_only
@pytest.mark.xdist_group(name="browser_harness_venv_links_real_child")
def test_the_real_venv_is_created_without_symlinks(real_venv) -> None:
    venv, verdicts = real_venv
    assert verdicts == ["created", "True"]
    assert (venv / "lib64").is_dir() and not (venv / "lib64").is_symlink()
    assert not list(venv.glob("stale*")), "the old venv is cleared"


def test_a_shared_libpython_is_in_place_before_venv_runs(tmp_path: Path, monkeypatch) -> None:
    """A build that loads it from ``$ORIGIN/../lib`` needs it at the copy's first start."""
    shared = tmp_path / "base" / "lib" / "libpython3.12.so.1.0"
    shared.parent.mkdir(parents=True)
    shared.write_text("library", encoding="utf-8")
    copied = tmp_path / "venv" / "lib" / shared.name
    seen: list[str] = []
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "base"))
    monkeypatch.setattr(sys, "argv", ["-c", str(tmp_path / "venv")])
    monkeypatch.setattr("venv.main", lambda: seen.append(copied.read_text(encoding="utf-8")))
    exec(venv_links._LINKLESS_VENV, {})
    assert seen == ["library"]


@pytest.fixture
def no_symlinks(monkeypatch) -> None:
    monkeypatch.setattr(os, "symlink", _refuse)
    monkeypatch.setattr(build_deps, "refusal_for_this_host", lambda: None)
    monkeypatch.setattr(install.sdk_extras, "_configured_index_env", lambda *a, **k: {})
    monkeypatch.setattr(install, "_has_module", lambda name, run: name == "pip")


def _install(home: Path) -> install.InstallState:
    return install.install_sync(home, runner=_run, components=(install.COMPONENT_HARNESS,))


@linux_only
@pytest.mark.parametrize("runtime_copy", [False, True])
def test_the_browser_harness_venv_is_created_without_symlinks(
    tmp_path: Path, monkeypatch, no_symlinks, runtime_copy: bool
) -> None:
    files: list | None = [] if runtime_copy else None
    monkeypatch.setattr(install, "_runtime_harness_files", lambda: files)
    assert _install(tmp_path).installed is True
    prefix = install.harness_prefix(tmp_path)
    assert [p.name for p in prefix.iterdir() if p.name.startswith(".link-probe-")] == []


@linux_only
def test_a_copied_interpreter_whose_base_is_gone_is_rebuilt(
    tmp_path: Path, monkeypatch, no_symlinks
) -> None:
    monkeypatch.setattr(install, "_runtime_harness_files", lambda: None)
    _install(tmp_path)
    venv = install.venv_dir(install.harness_prefix(tmp_path))
    cfg = venv / "pyvenv.cfg"
    gone = tmp_path / "pruned"
    version = ".".join(str(n) for n in sys.version_info[:3])
    cfg.write_text(
        f"home = {gone}\nversion = {version}\nexecutable = {gone / 'python3'}\n", encoding="utf-8"
    )
    (venv / "bin" / "python").write_text("old copy", encoding="utf-8")
    assert install.install_state(tmp_path).python is None
    assert install.harness_current(tmp_path) is False
    assert _install(tmp_path).installed is True
    assert (venv / "bin" / "python").read_text(encoding="utf-8") == "new copy"


@linux_only
def test_the_strands_environment_is_created_without_symlinks(
    tmp_path: Path, monkeypatch, no_symlinks
) -> None:
    monkeypatch.setattr(env_mod, "strands_project_dir", lambda: str(tmp_path))
    monkeypatch.setattr(install, "_run", _run)
    venv = Path(env_mod.install_strands_python_env())
    assert (venv / "bin" / "python").is_file()
    # A platform library directory of ``lib64`` is searched as well, after ``lib``.
    site = venv / "lib64" / "python3.12" / "site-packages"
    site.mkdir(parents=True)
    assert strands_mod._site_packages(str(tmp_path))[-1] == site


@requires_symlinks
def test_a_filesystem_with_symlinks_keeps_clear(tmp_path: Path) -> None:
    assert venv_links.fresh_venv_args(tmp_path / "venv") == ["-m", "venv", "--clear"]
    assert list(tmp_path.iterdir()) == []


@linux_only
def test_a_path_venv_refuses_is_not_emptied_first(tmp_path: Path, no_symlinks) -> None:
    venv = tmp_path / "a:b" / "venv"
    venv.mkdir(parents=True)
    assert venv_links.fresh_venv_args(venv) == ["-m", "venv", "--clear"]


def test_another_link_error_is_left_to_venv(tmp_path: Path, monkeypatch) -> None:
    def full(src, dst) -> None:
        raise OSError(errno.ENOSPC, "no space")

    monkeypatch.setattr(os, "symlink", full)
    assert venv_links.fresh_venv_args(tmp_path / "venv") == ["-m", "venv", "--clear"]


def test_only_a_copy_with_a_named_missing_base_is_orphaned(tmp_path: Path) -> None:
    missing = venv_links.copied_python_base_missing
    assert not missing(tmp_path), "no interpreter at all"
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "python").write_text("", encoding="utf-8")
    assert not missing(tmp_path), "no pyvenv.cfg"
    cfg = tmp_path / "pyvenv.cfg"
    base = tmp_path / "base"
    cfg.write_text(f"home = {base}\n", encoding="utf-8")
    assert not missing(tmp_path), "no version named"
    cfg.write_text(f"home = {base}\nversion = 3.10.12\n", encoding="utf-8")
    assert missing(tmp_path), "Python 3.10 names no executable"
    # The gateway that made it was itself a copy, and its own venv is gone.
    gateway = tmp_path / "gateway" / "bin" / "python"
    cfg.write_text(f"home = {base}\nversion = 3.12.4\nexecutable = {gateway}\n", encoding="utf-8")
    assert missing(tmp_path)
    # Still there, or put back by an upgrade: it is no base either.
    gateway.parent.mkdir(parents=True)
    gateway.write_text("", encoding="utf-8")
    assert not missing(tmp_path), "an interpreter outside a venv is a base"
    (tmp_path / "gateway" / "pyvenv.cfg").write_text("", encoding="utf-8")
    assert missing(tmp_path)
    base.mkdir()
    (base / "python3.12").write_text("", encoding="utf-8")
    assert not missing(tmp_path), "home still serves it"


@requires_symlinks
def test_a_dangling_link_in_home_does_not_serve_the_base(tmp_path: Path) -> None:
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "python").write_text("", encoding="utf-8")
    base = tmp_path / "real" / "python3.12"
    (tmp_path / "python3.12").symlink_to(base)
    cfg = f"home = {tmp_path}\nversion = 3.12.4\nexecutable = {base}\n"
    (tmp_path / "pyvenv.cfg").write_text(cfg, encoding="utf-8")
    assert venv_links.copied_python_base_missing(tmp_path)


def test_the_locked_pillow_is_found_in_a_separate_lib64(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(install, "IS_WINDOWS", False)
    site = install.venv_dir(tmp_path) / "lib64" / "python3.12" / "site-packages"
    (site / f"pillow-{build_deps.LOCKED_PILLOW}.dist-info").mkdir(parents=True)
    assert install._venv_has_locked_pillow(tmp_path)

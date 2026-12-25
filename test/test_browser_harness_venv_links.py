"""Browser Harness and Strands venvs on a data home that refuses symlinks (FAT, exFAT).

On 64-bit Linux ``python -m venv`` links ``lib64`` to ``lib`` with no fallback, so on
such a filesystem every venv step failed. Here the refusal is simulated: the parent's
``os.symlink`` (the installers' probe) and the venv child's raise ``EPERM``, and the
real standard-library ``venv`` builds the environment in the child.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew import sdk_extras
from kiro_crew.acp.harness import strands as strands_mod
from kiro_crew.agent_sdk import strands_python_env as env_mod
from kiro_crew.browser_harness import HARNESS_VERSION, build_deps, install
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: Only where the standard library's ``venv`` links ``lib64``.
pytestmark = pytest.mark.skipif(
    not (sys.maxsize > 2**32 and os.name == "posix" and sys.platform != "darwin"),
    reason="venv links lib64 only on 64-bit POSIX other than macOS",
)

#: Prepended to a ``-c`` venv child: every ``symlink()`` is refused, as on vfat.
_REFUSE_IN_CHILD = (
    "import errno, os\n"
    "def _refused(*a, **k):\n"
    "    raise OSError(errno.EPERM, 'Operation not permitted (FAT stub)')\n"
    "os.symlink = _refused\n"
)

#: ``python -m venv`` as a ``-c`` program, so the stub above can run first.
_RUN_VENV_MODULE = (
    "import runpy, sys\nsys.argv[0] = 'venv'\nrunpy.run_module('venv', run_name='__main__')\n"
)


def _refuse_symlinks_here(monkeypatch) -> None:
    def refused(*args, **kwargs):
        raise OSError(errno.EPERM, "Operation not permitted (FAT stub)")

    monkeypatch.setattr(os, "symlink", refused)


def _run_venv_without_symlinks(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a venv step for real in a child whose ``symlink()`` is refused, in the venv's
    parent folder (never the checkout)."""
    python, isolated, mode, *rest = argv
    assert isolated == "-I"
    if mode == "-m":
        assert rest[0] == "venv"
        program, rest = _RUN_VENV_MODULE, rest[1:]
    else:
        assert mode == "-c"
        program, rest = rest[0], rest[1:]
    return subprocess.run(
        [python, "-I", "-c", _REFUSE_IN_CHILD + program, *rest],
        cwd=os.path.dirname(rest[-1]),
        capture_output=True,
        **UTF8_TEXT,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )


def _is_venv_step(argv: list[str]) -> bool:
    return argv[1:4] == ["-I", "-m", "venv"] or (argv[2:3] == ["-c"] and "venv" in argv[3])


def _starts(python: Path) -> bool:
    done = subprocess.run(
        [str(python), "-I", "-c", "import sys; print(sys.prefix != sys.base_prefix)"],
        capture_output=True,
        **UTF8_TEXT,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    return done.returncode == 0 and done.stdout.strip() == "True"


@pytest.fixture(autouse=True)
def _no_old_glibc(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(build_deps, "refusal_for_this_host", lambda: None)


@pytest.fixture(autouse=True)
def _no_pip_index_settings(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reads the host's own pip settings, which would pass ``env=`` to pip."""
    _floor_monkeypatch.setattr(sdk_extras, "_configured_index_env", lambda *a, **k: {})


@pytest.fixture(autouse=True)
def _no_runtime_copy(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The pip arm, never a copy of a runtime that ships the harness."""
    _floor_monkeypatch.setattr(install, "_runtime_harness_files", lambda: None)


@pytest.mark.parametrize("gateway_has", ["pip", "ensurepip"])
def test_the_harness_venv_is_created_where_symlinks_are_refused(
    tmp_path: Path, monkeypatch, gateway_has: str
) -> None:
    """The whole venv step runs for real; pip is answered, never run."""
    monkeypatch.setattr(install, "_has_module", lambda name, run: name == gateway_has)
    prefix = tmp_path / install.PREFIX_LEAF
    # An old venv the rebuild must replace, as ``--clear`` would.
    (install.venv_dir(prefix) / "stale").mkdir(parents=True)
    _refuse_symlinks_here(monkeypatch)
    calls: list[list[str]] = []

    def runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if _is_venv_step(argv):
            # Without ensurepip's network-free wheel step: pip itself is not under test.
            return _run_venv_without_symlinks([*argv[:-1], "--without-pip", argv[-1]])
        return subprocess.CompletedProcess(argv, 0, "", "")

    install.install_sync(tmp_path, runner=runner, components=(install.COMPONENT_HARNESS,))
    venv = install.venv_dir(prefix)
    assert not (venv / "stale").exists()
    assert (venv / "lib64").is_dir() and not (venv / "lib64").is_symlink()
    python = install.venv_python(prefix)
    assert python.is_file() and not python.is_symlink()
    assert _starts(python)
    state = install.install_state(tmp_path)
    assert state.installed is True and state.version == HARNESS_VERSION


def test_a_filesystem_with_symlinks_keeps_venv_clear(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(install, "_has_module", lambda name, run: name == "pip")
    from kiro_crew.browser_harness import venv_links

    # The probe's answer, so the test does not depend on what tmp_path's filesystem holds.
    monkeypatch.setattr(venv_links, "refuses_symlinks", lambda directory: False)
    calls: list[list[str]] = []

    def runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if _is_venv_step(argv):
            python = install.venv_python(Path(argv[-1]).parent)
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "", "")

    install.install_sync(tmp_path, runner=runner, components=(install.COMPONENT_HARNESS,))
    venv = str(install.venv_dir(tmp_path / install.PREFIX_LEAF))
    assert calls[0] == [sys.executable, "-I", "-m", "venv", "--clear", "--without-pip", venv]


def test_a_link_error_that_is_not_a_missing_feature_keeps_venv_clear(
    tmp_path: Path, monkeypatch
) -> None:
    """No write access is ``venv``'s own error to report, not a reason to skip ``--clear``."""
    from kiro_crew.browser_harness import venv_links

    def denied(*args, **kwargs):
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(os, "symlink", denied)
    assert venv_links.fresh_venv_args(tmp_path / "a" / "venv") == ["-m", "venv", "--clear"]


def test_a_venv_path_venv_refuses_keeps_venv_clear(tmp_path: Path, monkeypatch) -> None:
    """``venv`` refuses a path holding ``os.pathsep`` before ``--clear`` empties it; the
    linkless child would empty it first, so such a path keeps the plain command."""
    from kiro_crew.browser_harness import venv_links

    _refuse_symlinks_here(monkeypatch)
    assert venv_links.fresh_venv_args(tmp_path / "venv") == ["-c", venv_links._LINKLESS_VENV]
    spelled = tmp_path / f"a{os.pathsep}b" / "venv"
    assert venv_links.fresh_venv_args(spelled) == ["-m", "venv", "--clear"]


def _copied_install(prefix: Path, home: Path, executable: Path | None = None) -> Path:
    """A finished install on a data home without symlinks: ``bin/python*`` are copies."""
    venv = install.venv_dir(prefix)
    minor = f"3.{sys.version_info[1]}"
    site = venv / "lib" / f"python{minor}" / "site-packages"
    (site / "pip").mkdir(parents=True)
    (venv / "lib64").mkdir()
    sentinel = site / "kept.txt"
    sentinel.write_text("", encoding="utf-8")
    cfg = f"home = {home}\nversion = {minor}.4\n"
    if executable is not None:
        cfg += f"executable = {executable}\n"
    (venv / "pyvenv.cfg").write_text(cfg, encoding="utf-8")
    bindir = install.venv_python(prefix).parent
    bindir.mkdir(parents=True)
    for name in ("python", "python3", f"python{minor}"):
        (bindir / name).write_bytes(b"old copy")
    (prefix / install.MARKER_FILE).write_text(
        json.dumps({"version": HARNESS_VERSION, "lock_sha256": install.lock_digest()}),
        encoding="utf-8",
    )
    return sentinel


def test_a_copied_interpreter_whose_base_python_is_gone_is_repaired_in_place(
    tmp_path: Path, monkeypatch
) -> None:
    """A copy stays a file after its base Python is pruned, so ``home`` is asked; the
    repair drops the old copies (``venv --upgrade`` keeps an entry that exists) and
    keeps site-packages."""
    monkeypatch.setattr(install, "_has_module", lambda name, run: name == "pip")
    prefix = tmp_path / install.PREFIX_LEAF
    home = tmp_path / "pruned-base" / "bin"
    sentinel = _copied_install(prefix, home)
    assert install.install_state(tmp_path).installed is False
    assert install.broke_after_install(tmp_path) is True
    calls: list[list[str]] = []
    seen: list[list[str]] = []

    def runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if _is_venv_step(argv):
            seen.append(sorted(p.name for p in install.venv_python(prefix).parent.iterdir()))
        return subprocess.CompletedProcess(argv, 0, "", "")

    install.install_sync(tmp_path, runner=runner, components=(install.COMPONENT_HARNESS,))
    # The linkless child, so the venv's ``libpython`` copy is refreshed with it.
    assert calls[0][:3] == [sys.executable, "-I", "-c"]
    assert "--upgrade" in calls[0][3:-2]
    assert calls[0][-2:] == ["--without-pip", str(install.venv_dir(prefix))]
    assert seen == [[]]
    assert sentinel.is_file()


def test_a_copied_interpreter_whose_base_python_is_there_stays_installed(tmp_path: Path) -> None:
    home = tmp_path / "base" / "bin"
    home.mkdir(parents=True)
    (home / f"python3.{sys.version_info[1]}").write_bytes(b"")
    _copied_install(tmp_path / install.PREFIX_LEAF, home)
    assert install.install_state(tmp_path).installed is True


@requires_symlinks
def test_a_dangling_base_link_in_home_reads_as_missing(tmp_path: Path) -> None:
    """Removing a base Python can leave its ``python3.X`` link behind in ``home``."""
    home = tmp_path / "base" / "bin"
    home.mkdir(parents=True)
    (home / f"python3.{sys.version_info[1]}").symlink_to(tmp_path / "removed" / "python3")
    _copied_install(tmp_path / install.PREFIX_LEAF, home)
    assert install.install_state(tmp_path).installed is False


def test_a_base_started_through_an_alias_folder_is_found_by_its_executable(
    tmp_path: Path,
) -> None:
    """``home`` is the folder the base was started from, which can hold only a
    ``python3`` alias; ``executable`` names the resolved interpreter."""
    real = tmp_path / "real" / "bin" / f"python3.{sys.version_info[1]}"
    real.parent.mkdir(parents=True)
    real.write_bytes(b"")
    alias = tmp_path / "alias"
    alias.mkdir()
    (alias / "python3").write_bytes(b"")
    _copied_install(tmp_path / install.PREFIX_LEAF, alias, executable=real)
    assert install.install_state(tmp_path).installed is True
    real.unlink()
    assert install.install_state(tmp_path).installed is False


def test_a_gateway_copy_named_as_executable_does_not_stand_in_for_a_removed_base(
    tmp_path: Path,
) -> None:
    """A gateway in a ``--copies`` venv is recorded as ``executable``; that copy stays a
    file after the base Python it runs on is removed, so only the base itself counts."""
    gateway = tmp_path / "gateway-venv"
    (gateway / "bin").mkdir(parents=True)
    (gateway / "pyvenv.cfg").write_text("home = /gone\n", encoding="utf-8")
    copy = gateway / "bin" / f"python3.{sys.version_info[1]}"
    copy.write_bytes(b"")
    _copied_install(tmp_path / install.PREFIX_LEAF, tmp_path / "removed" / "bin", copy)
    assert install.install_state(tmp_path).installed is False


def test_a_retry_after_a_failed_repair_still_refreshes_through_the_linkless_child(
    tmp_path: Path, monkeypatch
) -> None:
    """A repair that failed after unlinking ``bin/python`` leaves no copy to read; on a
    filesystem without symlinks the retry still takes the child that refreshes
    ``libpython``."""
    monkeypatch.setattr(install, "_has_module", lambda name, run: name == "pip")
    prefix = tmp_path / install.PREFIX_LEAF
    _copied_install(prefix, tmp_path / "pruned-base" / "bin")
    for entry in install.venv_python(prefix).parent.iterdir():
        entry.unlink()
    _refuse_symlinks_here(monkeypatch)
    calls: list[list[str]] = []

    def runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    install.install_sync(tmp_path, runner=runner, components=(install.COMPONENT_HARNESS,))
    assert calls[0][:3] == [sys.executable, "-I", "-c"]
    assert "--upgrade" in calls[0][3:-2]


def test_another_python_minor_in_home_does_not_stand_in_for_the_base(tmp_path: Path) -> None:
    """A distribution upgrade can leave ``python3`` and a newer ``python3.Y`` where the
    venv's own minor was removed: only ``python3.<its minor>`` counts."""
    home = tmp_path / "base" / "bin"
    home.mkdir(parents=True)
    (home / "python3").write_bytes(b"")
    (home / f"python3.{sys.version_info[1] + 1}").write_bytes(b"")
    _copied_install(tmp_path / install.PREFIX_LEAF, home)
    assert install.install_state(tmp_path).installed is False


def test_the_strands_venv_is_created_where_symlinks_are_refused(
    tmp_path: Path, monkeypatch
) -> None:
    """The Strands "Set up" job's venv step, for real; the pip steps are answered."""
    monkeypatch.setattr(env_mod, "strands_project_dir", lambda: str(tmp_path))
    monkeypatch.setattr(env_mod, "_gateway_has_pip", lambda cwd: True)
    _refuse_symlinks_here(monkeypatch)
    calls: list[list[str]] = []

    def fake_run(argv, timeout=None, *, cwd=None, **kwargs):
        calls.append(list(argv))
        if _is_venv_step(list(argv)):
            return _run_venv_without_symlinks(list(argv))
        if "--target" in argv:
            Path(argv[argv.index("--target") + 1], "pip").mkdir(parents=True, exist_ok=True)
        return subprocess.CompletedProcess(argv, 0, stdout="")

    monkeypatch.setattr(env_mod.harness_install, "_run", fake_run)
    venv = Path(env_mod.install_strands_python_env())
    assert (venv / "lib64").is_dir() and not (venv / "lib64").is_symlink()
    python = Path(strands_mod.strands_python(str(tmp_path)))
    assert python.is_file() and not python.is_symlink()
    assert _starts(python)
    assert not strands_mod.strands_venv_base_missing(str(tmp_path))


def _shared_libpython() -> Path | None:
    """This interpreter's own ``libpython`` beside its base, when it is a shared build."""
    import sysconfig

    name = sysconfig.get_config_var("INSTSONAME")
    if not sysconfig.get_config_var("Py_ENABLE_SHARED") or not name:
        return None
    base = Path(os.path.realpath(sys._base_executable)).parent.parent
    found = base / "lib" / name
    return found if found.is_file() else None


@pytest.mark.skipif(_shared_libpython() is None, reason="not a shared build with lib/ beside it")
def test_a_shared_builds_libpython_is_copied_and_refreshed_by_the_repair(tmp_path: Path) -> None:
    """A copy found through ``$ORIGIN/../lib`` needs the library in the venv's ``lib``;
    the repair child copies it again with the interpreter."""
    from kiro_crew.browser_harness import venv_links

    shared = _shared_libpython()
    assert shared is not None
    venv = tmp_path / "venv"
    made = _run_venv_without_symlinks(
        [sys.executable, "-I", "-c", venv_links._LINKLESS_VENV, "--without-pip", str(venv)]
    )
    assert made.returncode == 0, made.stderr
    copied = venv / "lib" / shared.name
    assert copied.read_bytes() == shared.read_bytes()
    copied.write_bytes(b"stale")
    # A worker with the old copy open keeps reading it: the refresh is a rename over
    # it, never a write in place.
    held = copied.open("rb")
    old_inode = os.fstat(held.fileno()).st_ino
    upgrade = venv_links.upgrade_venv_args(venv)
    assert upgrade == ["-c", venv_links._LINKLESS_VENV, "--upgrade"]
    repaired = _run_venv_without_symlinks(
        [sys.executable, "-I", *upgrade, "--without-pip", str(venv)]
    )
    assert repaired.returncode == 0, repaired.stderr
    assert copied.read_bytes() == shared.read_bytes()
    with held:
        assert held.read() == b"stale"
    assert os.stat(copied).st_ino != old_inode
    assert not list((venv / "lib").glob(".*.tmp"))
    assert _starts(venv / "bin" / "python")


def _base_home(tmp_path: Path) -> Path:
    home = tmp_path / "base" / "bin"
    home.mkdir(parents=True)
    (home / f"python3.{sys.version_info[1]}").write_bytes(b"")
    return home


def test_a_repair_whose_copy_was_cut_short_leaves_the_harness_not_current(
    tmp_path: Path, monkeypatch
) -> None:
    """A full disk can cut the interpreter copy short after ``pyvenv.cfg`` is rewritten:
    the marker is gone until the repaired interpreter starts, so the next start
    installs again."""
    monkeypatch.setattr(install, "_has_module", lambda name, run: name == "pip")
    prefix = tmp_path / install.PREFIX_LEAF
    _copied_install(prefix, tmp_path / "pruned-base" / "bin")
    home = _base_home(tmp_path)
    _refuse_symlinks_here(monkeypatch)
    python = install.venv_python(prefix)

    def runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        if _is_venv_step(argv):
            cfg = install.venv_dir(prefix) / "pyvenv.cfg"
            cfg.write_text(f"home = {home}\nversion = 3.{sys.version_info[1]}.4\n", "utf-8")
            python.write_bytes(b"\x7fEL")  # the copy, cut short
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[0] == str(python):
            return subprocess.CompletedProcess(argv, 1, "", "cannot execute binary file")
        return subprocess.CompletedProcess(argv, 0, "", "")

    with pytest.raises(install.InstallError):
        install.install_sync(tmp_path, runner=runner, components=(install.COMPONENT_HARNESS,))
    assert not (prefix / install.MARKER_FILE).exists()
    assert install.harness_current(tmp_path) is False
    assert install.install_state(tmp_path).installed is False


def test_a_strands_copy_that_does_not_start_is_made_again(tmp_path: Path, monkeypatch) -> None:
    """A copied interpreter beside a valid ``pyvenv.cfg`` that cannot start (a copy cut
    short) is not trusted: **Set up** makes the environment again."""
    monkeypatch.setattr(env_mod, "strands_project_dir", lambda: str(tmp_path))
    monkeypatch.setattr(env_mod, "_gateway_has_pip", lambda cwd: True)
    venv = tmp_path / ".venv"
    python = Path(strands_mod.strands_python(str(tmp_path)))
    python.parent.mkdir(parents=True)
    python.write_bytes(b"\x7fEL")
    minor = f"3.{sys.version_info[1]}"
    (venv / "lib" / f"python{minor}" / "site-packages" / "pip").mkdir(parents=True)
    home = _base_home(tmp_path)
    (venv / "pyvenv.cfg").write_text(f"home = {home}\nversion = {minor}.4\n", "utf-8")
    _refuse_symlinks_here(monkeypatch)
    calls: list[list[str]] = []

    def fake_run(argv, timeout=None, *, cwd=None, **kwargs):
        calls.append(list(argv))
        if list(argv)[:4] == [str(python), "-I", "-c", "import sys"]:
            return subprocess.CompletedProcess(argv, 1, stdout="")
        return subprocess.CompletedProcess(argv, 0, stdout="")

    monkeypatch.setattr(env_mod.harness_install, "_run", fake_run)
    env_mod.install_strands_python_env()
    assert any(_is_venv_step(argv) and argv[-1] == str(venv) for argv in calls)

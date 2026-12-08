"""``dep_sync.venv_not_mapped_to`` refuses a venv this process cannot write.

The sandbox keeps the gateway's own ``site-packages`` read-only to every sandboxed
child, so a sync run from one into that venv would fetch and merge, then fail at pip.
Every caller asks ``venv_not_mapped_to`` before anything runs, so the refusal comes
first. A read-only directory is simulated by refusing the probe file in it: a real
read-only mount needs the sandbox, and a ``chmod`` does not hold for root.
"""

from __future__ import annotations

import errno
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from kiro_crew import dep_sync

_REAL_MKSTEMP = tempfile.mkstemp


def _checkout_with_venv(tmp_path: Path) -> tuple[Path, Path, str]:
    repo = tmp_path / "main"
    site = repo / ".venv" / "lib" / "python3.12" / "site-packages"
    site.mkdir(parents=True)
    windows_site = repo / ".venv" / "Lib" / "site-packages"
    if not windows_site.is_dir():
        windows_site.mkdir(parents=True)
    origin = str(repo / "src" / "kiro_crew" / "__init__.py")
    return repo, site, origin


def _read_only(*dirs: Path):
    blocked = {os.path.normcase(str(d)) for d in dirs}

    def mkstemp(*args, dir=None, **kwargs):
        if dir is not None and os.path.normcase(str(dir)) in blocked:
            raise OSError(errno.EROFS, os.strerror(errno.EROFS), str(dir))
        return _REAL_MKSTEMP(*args, dir=dir, **kwargs)

    return patch.object(dep_sync.tempfile, "mkstemp", side_effect=mkstemp)


def _files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def test_a_writable_venv_serving_this_checkout_passes_and_keeps_no_probe(tmp_path):
    repo, _, origin = _checkout_with_venv(tmp_path)
    before = _files(repo)

    assert dep_sync.venv_not_mapped_to(origin, repo) is None
    assert _files(repo) == before


def test_a_read_only_venv_is_refused_with_the_supported_route(tmp_path):
    repo, site, origin = _checkout_with_venv(tmp_path)
    windows_site = repo / ".venv" / "Lib" / "site-packages"

    with _read_only(site, windows_site):
        reason = dep_sync.venv_not_mapped_to(origin, repo)

    assert reason is not None
    assert "cannot write the target venv" in reason
    assert "read-only to sandboxed steps" in reason
    assert "your own terminal" in reason
    assert "gateway's own updater" in reason


def test_a_checkout_without_a_venv_is_left_to_the_callers_own_checks(tmp_path):
    repo = tmp_path / "main"
    origin = str(repo / "src" / "kiro_crew" / "__init__.py")

    with _read_only():
        assert dep_sync.venv_site_packages_unwritable(repo) is None
        assert dep_sync.venv_not_mapped_to(origin, repo) is None


def test_sync_refuses_a_read_only_venv_before_pip_runs(tmp_path):
    """The module-run path asks the same question before it installs anything."""
    repo, site, origin = _checkout_with_venv(tmp_path)
    windows_site = repo / ".venv" / "Lib" / "site-packages"
    messages: list[str] = []

    with (
        _read_only(site, windows_site),
        patch.object(dep_sync, "installed_package_origin", return_value=origin),
        patch.object(dep_sync.subprocess, "run") as run,
    ):
        code = dep_sync.sync(
            repo,
            dep_sync.project_venv_python(repo),
            emit=lambda message, error: messages.append(message),
        )

    assert code != 0
    assert any("read-only to sandboxed steps" in m for m in messages)
    run.assert_not_called()

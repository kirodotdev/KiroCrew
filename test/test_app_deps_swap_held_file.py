"""A file a running process holds in the outgoing deps tree must not block a requirements change.

Windows cannot delete a loaded ``.pyd``, so the removal after a swap leaves part of the
old tree behind. A hold is simulated by refusing to unlink or rename an entry whose
identity is held, on both arms of ``_PinnedDir``: the by-path arm is the one Windows
takes, and on Windows both cases run it.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import kiro_crew.apps.backend as bmod


def _fake_pip(argv: Any, **_kwargs: Any) -> SimpleNamespace:
    """Install ``fakepkg`` with a compiled extension; its ``__init__`` holds the requirements."""
    argv = [str(a) for a in argv]
    target = Path(argv[argv.index("--target") + 1])
    requirements = Path(argv[argv.index("-r") + 1]).read_text(encoding="utf-8")
    (target / "fakepkg").mkdir()
    (target / "fakepkg" / "__init__.py").write_text(requirements, encoding="utf-8")
    (target / "fakepkg" / "ext1.pyd").write_bytes(b"MZ")
    return SimpleNamespace(returncode=0)


def _identity(path: Path) -> tuple[int, int]:
    st = path.lstat()
    return st.st_dev, st.st_ino


def _refuse_held(
    monkeypatch: pytest.MonkeyPatch, name: str, fd_keyword: str, held: set[tuple[int, int]]
) -> None:
    """Make ``os.<name>`` refuse an entry whose identity is in *held*, as Windows does."""
    real = getattr(os, name)

    def _call(path: Any, *args: Any, **kwargs: Any) -> None:
        dir_fd = kwargs.get(fd_keyword)
        assert dir_fd is not None or os.path.isabs(path), path
        try:
            st = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
        except OSError:
            st = None
        if st is not None and (st.st_dev, st.st_ino) in held:
            raise PermissionError(errno.EACCES, "Access is denied", os.fspath(path))
        real(path, *args, **kwargs)

    monkeypatch.setattr(os, name, _call)


@pytest.fixture(params=[True, False], ids=["pinned-walk", "by-path"])
def held(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> set[tuple[int, int]]:
    """The identities a running process holds; pip is a stub that installs ``fakepkg``."""
    if not request.param:
        monkeypatch.setattr(bmod.pinned_fs, "supports_pinned_walk", lambda: False)
    monkeypatch.setattr(bmod, "wrap_argv", lambda argv, **_kw: (list(argv), None))
    monkeypatch.setattr(bmod, "cgroup_scope_argv", list)
    monkeypatch.setattr(bmod, "run_limited", _fake_pip)
    entries: set[tuple[int, int]] = set()
    _refuse_held(monkeypatch, "unlink", "dir_fd", entries)
    _refuse_held(monkeypatch, "rename", "src_dir_fd", entries)
    return entries


def _provision(root: Path, version: int) -> str:
    (root / "requirements.txt").write_text(f"fakepkg=={version}\n", encoding="utf-8")
    return bmod.provision_app_deps("app", root)


def test_a_held_file_in_the_old_tree_does_not_block_the_next_requirements_change(
    tmp_path: Path, held: set[tuple[int, int]]
) -> None:
    root = tmp_path / "app"
    root.mkdir()
    live = bmod.app_deps_dir(root)
    assert _provision(root, 1) == ""
    first_install = sorted(p.name for p in live.parent.iterdir())
    held.add(_identity(live / "fakepkg" / "ext1.pyd"))

    assert _provision(root, 2) == ""
    left = [p.name for p in live.parent.rglob("*") if _identity(p) in held]
    assert left == ["ext1.pyd"], "the simulated hold must keep the file through the removal"

    assert _provision(root, 3) == ""
    assert (live / "fakepkg" / "__init__.py").read_text(encoding="utf-8") == "fakepkg==3\n"

    held.clear()
    assert _provision(root, 4) == ""
    assert (live / "fakepkg" / "__init__.py").read_text(encoding="utf-8") == "fakepkg==4\n"
    assert sorted(p.name for p in live.parent.iterdir()) == first_install


def test_a_held_prior_tree_does_not_block_publishing_to_a_free_live_name(
    tmp_path: Path, held: set[tuple[int, int]]
) -> None:
    """An interrupted swap left only the prior tree, and a holder keeps it where it is."""
    root = tmp_path / "app"
    live = bmod.app_deps_dir(root)
    prior = live.parent / bmod._DEPS_PRIOR_NAME
    (prior / "fakepkg").mkdir(parents=True)
    (prior / "fakepkg" / "ext1.pyd").write_bytes(b"MZ")
    held.update({_identity(prior), _identity(prior / "fakepkg" / "ext1.pyd")})

    assert _provision(root, 2) == ""
    assert (live / "fakepkg" / "__init__.py").read_text(encoding="utf-8") == "fakepkg==2\n"

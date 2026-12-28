"""The registry checkout probes stat the destination off the event loop.

``_git_fetch_ref`` and ``_git_clone_or_pull`` ask "is there a checkout here?"
before they touch a destination. Those are blocking ``stat`` calls, so they run
in ``asyncio.to_thread``. These tests pin that, pin that a fresh checkout
creates its parent directory off the loop too, and pin that ``_is_checkout``
answers exactly what ``dest.is_dir() and (dest / ".git").is_dir()`` answers.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest
from test_apps_registry_checkout_cancel_restore import (
    _COMMIT,
    _URL,
    _dest,
    _existing_checkout,
    _install_git,
    _origin,
)

import kiro_crew.apps.registry as registry
from kiro_crew.apps.registry_pipeline import checkout


def test_is_checkout_needs_a_git_directory(tmp_path):
    missing = tmp_path / "missing"
    plain = tmp_path / "plain"
    plain.mkdir()
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / ".git").write_text("gitdir: elsewhere\n")
    real = tmp_path / "real"
    (real / ".git").mkdir(parents=True)

    assert not checkout._is_checkout(missing)
    assert not checkout._is_checkout(plain)
    assert not checkout._is_checkout(linked)
    assert checkout._is_checkout(real)


@pytest.mark.asyncio
async def test_fetch_ref_refusal_probes_dest_off_loop(monkeypatch, tmp_path):
    dest = tmp_path / "demo"
    dest.mkdir()  # exists but is not a checkout: the refusal path
    on_loop: list[str] = []
    real_is_dir, real_exists = Path.is_dir, Path.exists

    def _is_dir(self, *args, **kwargs):
        if self == dest / ".git" and threading.current_thread() is threading.main_thread():
            on_loop.append("is_dir")
        return real_is_dir(self, *args, **kwargs)

    def _exists(self, *args, **kwargs):
        if self == dest and threading.current_thread() is threading.main_thread():
            on_loop.append("exists")
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_dir", _is_dir)
    monkeypatch.setattr(Path, "exists", _exists)

    result = await checkout._git_fetch_ref(
        "https://github.com/o/demo.git",
        "main",
        dest,
        [],
        clone_env={},
        sandbox_mode="off",
    )

    assert result is not None and result["code"] == "destination_not_a_checkout"
    assert on_loop == []
    assert real_is_dir(dest)  # refused, never deleted


@pytest.mark.asyncio
async def test_update_in_place_probes_dest_off_loop(monkeypatch, tmp_path):
    """All three ``_is_checkout`` probes in ``_git_clone_or_pull`` leave the loop."""
    dest = _dest(tmp_path)
    _existing_checkout(dest)
    git = _install_git(monkeypatch, dest)
    _origin(monkeypatch, _URL, "main")  # same origin and branch: pull in place
    probed = {os.path.realpath(dest), os.path.realpath(dest / ".git")}
    threads: list[tuple[str, bool]] = []
    real_is_dir, real_exists = Path.is_dir, Path.exists

    def _note(path: Path, method: str) -> None:
        if os.path.realpath(path) in probed:
            threads.append((method, threading.current_thread() is threading.main_thread()))

    def _is_dir(self, *args, **kwargs):
        _note(self, "is_dir")
        return real_is_dir(self, *args, **kwargs)

    def _exists(self, *args, **kwargs):
        _note(self, "exists")
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_dir", _is_dir)
    monkeypatch.setattr(Path, "exists", _exists)

    assert await registry._git_clone_or_pull(_URL, "main", dest, []) is None

    # An update re-clones at the checked URL instead of pulling in place.
    assert any("clone" in argv for argv in git.spawned)
    assert not any("pull" in argv for argv in git.spawned)
    assert len([m for m, _ in threads if m == "is_dir"]) >= 6  # 3 probes, 2 stats each
    assert [m for m, on_loop in threads if on_loop] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("commit", ["", _COMMIT], ids=["plain-clone", "fetch-ref"])
async def test_fresh_checkout_makes_its_parent_off_loop(monkeypatch, tmp_path, commit):
    dest = _dest(tmp_path)
    _install_git(monkeypatch, dest)
    callers: list[bool] = []
    real_ensure = checkout._ensure_directory

    def _ensure(path):
        callers.append(threading.current_thread() is threading.main_thread())
        real_ensure(path)

    monkeypatch.setattr(checkout, "_ensure_directory", _ensure)

    await registry._git_clone_or_pull(_URL, "main", dest, [], commit=commit)

    assert callers == [False]

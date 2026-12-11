"""The Kiro Files helper argv is sealed read-only, and its seal never refuses a spawn.

A Kiro Files client runs the command ``kiro-files/credential-helper.json`` names, outside
any sandbox, so a sandboxed process must not be able to write it. Before this seal existed
every spawn ran without it, so a seal that cannot be set up (the file replaced or removed
while the sandbox starts) is skipped with a warning, never a refused spawn. The gateway
rewrites the file in place, so a running sandbox's seal stays on it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from sandbox_absent_ceiling_seal_helpers import _POSIX_ONLY, crew_home_fixture  # noqa: F401
from test_sandbox_launcher_program import RecordingLibc, launch, payload, refusal

from kiro_crew import kiro_files_helper as helper
from kiro_crew import sandbox, sandbox_launcher_program, sandbox_plan
from kiro_crew.testing.wait import default_timeout

_LEAF = "/".join(helper.HELPER_FILE_PARTS)
_LINUX_ONLY = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace launcher is Linux-only"
)
_MS_BIND = 4096
_MS_RDONLY = 1


@pytest.fixture(autouse=True)
def _no_host_ssh_probe(_floor_monkeypatch):
    """A namespace plan asks the host's ``ssh -V``; the answer does not move any seal."""
    _floor_monkeypatch.setattr(sandbox, "_ssh_supports_accept_new", lambda: True)


def _helper_file(home: Path) -> Path:
    path = home / ".kiro" / "crew" / _LEAF
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('["python", "-m", "kiro_crew.kiro_files_helper"]\n', encoding="utf-8")
    return path


def test_the_leaf_is_the_one_optional_seal():
    assert sandbox._CREW_OPTIONAL_SEAL_LEAVES == (_LEAF,)
    assert set(sandbox._CREW_OPTIONAL_SEAL_LEAVES) <= set(sandbox._CREW_READONLY_LEAVES)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX launcher only")
def test_the_plan_seals_it_and_marks_only_it_optional(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = _helper_file(tmp_path)

    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, "standard")
    payload_ = sandbox_plan.namespace_payload(plan)

    assert str(path) in plan.readonly
    assert str(path) in plan.optional_seals
    assert all(p.endswith("/" + _LEAF) for p in plan.optional_seals)
    assert payload_["optional_seals"] == list(plan.optional_seals)


@_LINUX_ONLY
def test_the_launcher_binds_and_seals_it(tmp_path):
    path = _helper_file(tmp_path)
    libc = RecordingLibc()
    run = launch(
        tmp_path, payload(readonly_dirs=[str(path)], optional_seals=[str(path)]), libc=libc
    )

    assert refusal(sandbox_launcher_program.seal_readonly, run) is None

    on_leaf = [c for c in libc.calls if c.target_path == os.path.realpath(path)]
    assert [c.flags & (_MS_BIND | _MS_RDONLY) for c in on_leaf] == [
        _MS_BIND,
        _MS_BIND | _MS_RDONLY,
    ]


class _SwapAfterBind(RecordingLibc):
    """Replace the file by rename right after its bind, before the sealing remount."""

    def __init__(self, path: Path, replacement: Path) -> None:
        super().__init__()
        self.path = path
        self.replacement = replacement
        self.fired = False

    def bound(self, source, target, fstype, flags):  # noqa: ANN001, ANN201
        if flags == _MS_BIND and not self.fired:
            self.fired = True
            os.replace(self.replacement, self.path)
        return 0


@_LINUX_ONLY
def test_a_file_replaced_mid_start_skips_its_seal_and_the_spawn_goes_on(tmp_path, capsys):
    path = _helper_file(tmp_path)
    replacement = path.with_name("replacement.json")
    replacement.write_text("[]\n", encoding="utf-8")
    libc = _SwapAfterBind(path, replacement)
    run = launch(
        tmp_path, payload(readonly_dirs=[str(path)], optional_seals=[str(path)]), libc=libc
    )

    assert refusal(sandbox_launcher_program.seal_readonly, run) is None

    assert libc.fired, "the swap never ran, so this test proved nothing"
    err = capsys.readouterr().err
    assert "sandbox: WARNING" in err and str(path) in err
    assert not [c for c in libc.calls if c.flags & _MS_RDONLY], "the old file was sealed"


@_LINUX_ONLY
def test_the_same_race_on_any_other_seal_still_refuses(tmp_path):
    path = _helper_file(tmp_path)
    replacement = path.with_name("replacement.json")
    replacement.write_text("[]\n", encoding="utf-8")
    run = launch(
        tmp_path, payload(readonly_dirs=[str(path)]), libc=_SwapAfterBind(path, replacement)
    )

    assert refusal(sandbox_launcher_program.seal_readonly, run) is not None


@_LINUX_ONLY
def test_an_absent_file_is_skipped_without_a_refusal(tmp_path, capsys):
    path = tmp_path / ".kiro" / "crew" / _LEAF
    libc = RecordingLibc()
    run = launch(
        tmp_path, payload(readonly_dirs=[str(path)], optional_seals=[str(path)]), libc=libc
    )

    assert refusal(sandbox_launcher_program.seal_readonly, run) is None
    assert libc.calls == []


class _SwapWhilePinned(RecordingLibc):
    """Rename the folder aside right after its pin's bind, before the pin is re-checked."""

    def __init__(self, folder: Path) -> None:
        super().__init__()
        self.folder = folder
        self.fired = False

    def bound(self, source, target, fstype, flags):  # noqa: ANN001, ANN201
        if not self.fired:
            self.fired = True
            os.rename(self.folder, self.folder.with_name("aside"))
            self.folder.mkdir()
        return 0


@_LINUX_ONLY
def test_a_folder_moved_while_its_pin_is_placed_skips_only_that_pin(tmp_path, capsys):
    path = _helper_file(tmp_path)
    libc = _SwapWhilePinned(path.parent)
    run = launch(
        tmp_path,
        payload(
            readonly_dirs=[str(path)], optional_seals=[str(path)], parent_pins=[str(path.parent)]
        ),
        libc=libc,
    )

    assert refusal(sandbox_launcher_program.pin_seal_parents, run) is None
    assert libc.fired
    assert "sandbox: WARNING" in capsys.readouterr().err


@_LINUX_ONLY
def test_a_pin_another_seal_needs_still_refuses(tmp_path):
    path = _helper_file(tmp_path)
    other = path.parent / "other.json"
    other.write_text("{}\n", encoding="utf-8")
    run = launch(
        tmp_path,
        payload(
            readonly_dirs=[str(path), str(other)],
            optional_seals=[str(path)],
            parent_pins=[str(path.parent)],
        ),
        libc=_SwapWhilePinned(path.parent),
    )

    assert refusal(sandbox_launcher_program.pin_seal_parents, run) is not None


@pytest.mark.skipif(os.name != "posix", reason="inode identity is POSIX")
def test_a_republish_keeps_the_inode_a_live_seal_is_on(monkeypatch):
    from kiro_crew.config.paths import data_home

    helper.publish_helper_argv()
    path = data_home().joinpath(*helper.HELPER_FILE_PARTS)
    before = path.stat()
    monkeypatch.setattr(helper, "_interpreter", lambda: "/moved/install/bin/python3")

    helper.publish_helper_argv()

    after = path.stat()
    assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
    assert '"/moved/install/bin/python3"' in path.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_the_startup_hook_returns_before_the_publish_finishes(monkeypatch):
    import asyncio
    import threading

    release = threading.Event()
    published: list[bool] = []

    def _slow_publish() -> None:
        assert release.wait(timeout=default_timeout()), "the test never released the publish"
        published.append(True)

    monkeypatch.setattr(helper, "_publish_quietly", _slow_publish)

    await helper.startup_publish()

    assert published == [], "the hook waited for the publish"
    tasks = list(helper._PUBLISH_TASKS)
    assert len(tasks) == 1
    release.set()
    await asyncio.gather(*tasks)
    assert published == [True]
    assert not helper._PUBLISH_TASKS


@_POSIX_ONLY
def test_the_leaf_is_pre_created_owner_only_and_a_publish_keeps_its_inode(crew_home, monkeypatch):
    import json
    import stat

    from kiro_crew import sandbox_precreate
    from kiro_crew.config import paths

    assert _LEAF in sandbox_precreate._CREW_PRECREATE_READONLY_FILE_LEAVES
    path = crew_home.joinpath(*helper.HELPER_FILE_PARTS)
    assert not path.exists()

    created = sandbox._materialize_sealable_ceilings()

    assert str(path) in created
    assert json.loads(path.read_text(encoding="utf-8")) == {}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    before = path.stat()
    monkeypatch.setattr(paths, "data_home", lambda: crew_home)
    helper.publish_helper_argv()
    after = path.stat()
    assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
    assert json.loads(path.read_text(encoding="utf-8"))[0] == helper._interpreter()


@_POSIX_ONLY
def test_a_pre_create_that_cannot_happen_never_refuses_the_spawn(crew_home):
    folder = crew_home / helper.HELPER_FILE_PARTS[0]
    folder.write_text("not a folder", encoding="utf-8")

    created = sandbox._materialize_sealable_ceilings()

    assert not [c for c in created if c.endswith(_LEAF)]
    assert folder.read_text(encoding="utf-8") == "not a folder"

"""A destination the build cannot write to ends in the builder's refusal, not a traceback.

``main`` turns an ``ExportRefused`` into ``refused: ...`` on stderr and exit status 2. Two
destination steps each name one ``OSError`` subclass, and every other failure must reach the
operator as that refusal rather than as a traceback:

* creating ``<out>.staging`` (a parent this user cannot write to);
* moving an existing ``--out`` aside before it is replaced (a directory that cannot be moved).

Each case runs once with a real permission change (skipped for a user who ignores modes) and
once with the ``OSError`` forced, so the path also runs as root and on every platform.
"""

from __future__ import annotations

import errno
import os
import pathlib
import stat
import sys
from typing import Callable, Iterator

import pytest

from kiro_crew.testing.clock import ManualClock

from .test_producer import load_build, make_crew, sign_plan

pytestmark = pytest.mark.skipif(
    os.name != "posix",
    reason="the crew bundle builder is POSIX-only; guarded off on platforms without an "
    "atomic no-follow primitive (Windows). See the POSIX-only entry guard.",
)

_modes_enforced = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="a user who ignores file modes can write to a read-only directory",
)


def _argv(home: pathlib.Path, plan: pathlib.Path, out: pathlib.Path) -> list[str]:
    return [
        "build",
        "--crew",
        "frontdesk",
        "--source",
        str(home),
        "--allow",
        str(plan),
        "--out",
        str(out),
    ]


class _Setup:
    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.mod = load_build()
        self.home = make_crew(tmp_path / "home", skills={"faq": {"SKILL.md": "# FAQ\n"}})
        crew = self.mod.resolve_crew("frontdesk", self.home)
        spec = self.mod.read_agent_spec(crew)
        self.plan = sign_plan(self.mod, crew, spec, tmp_path / "plan", select={"skills": {"faq"}})

    def build(self, out: pathlib.Path) -> int:
        try:
            return self.mod.main(_argv(self.home, self.plan, out))
        except OSError as exc:
            pytest.fail(f"the build left main as a traceback instead of a refusal: {exc!r}")


@pytest.fixture
def setup(tmp_path: pathlib.Path) -> _Setup:
    return _Setup(tmp_path)


@pytest.fixture
def readonly() -> Iterator[Callable[[pathlib.Path], None]]:
    """Clear a directory's write bits; its own mode is put back when the test ends.

    The mode ``stat`` reported is restored, not a literal, so the test re-grants nothing
    the directory did not have, and ``tmp_path`` can be removed.
    """
    held: list[tuple[pathlib.Path, int]] = []

    def _deny_writes(directory: pathlib.Path) -> None:
        original = stat.S_IMODE(os.stat(directory).st_mode)
        held.append((directory, original))
        os.chmod(directory, original & ~0o222)

    yield _deny_writes
    for directory, original in held:
        os.chmod(directory, original)


def _tree(root: pathlib.Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _refusal_line(capsys: pytest.CaptureFixture[str]) -> str:
    err = capsys.readouterr().err
    assert err.startswith("refused: "), err
    assert "Traceback" not in err
    return err


# --- the staging directory cannot be created -----------------------------------------------


@_modes_enforced
def test_a_parent_that_cannot_be_written_refuses_the_build(
    setup: _Setup,
    tmp_path: pathlib.Path,
    readonly: Callable[[pathlib.Path], None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    parent = tmp_path / "locked"
    parent.mkdir()
    readonly(parent)

    assert setup.build(parent / "bundle") == 2

    err = _refusal_line(capsys)
    assert f"{parent / 'bundle.staging'}" in err
    assert "--out" in err
    assert list(parent.iterdir()) == [], "the refusal left something beside --out"


def test_a_forced_oserror_creating_staging_refuses_the_build(
    setup: _Setup,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out = tmp_path / "dest" / "bundle"
    out.parent.mkdir()
    real_mkdir = pathlib.Path.mkdir

    def mkdir(self: pathlib.Path, *args: object, **kwargs: object) -> None:
        if self.name == "bundle.staging":
            raise OSError(errno.EROFS, "Read-only file system", str(self))
        real_mkdir(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(pathlib.Path, "mkdir", mkdir)

    assert setup.build(out) == 2

    err = _refusal_line(capsys)
    assert "bundle.staging" in err
    assert "Read-only file system" in err
    assert list(out.parent.iterdir()) == []


def test_a_writable_destination_still_builds(
    setup: _Setup, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "dest" / "bundle"
    out.parent.mkdir()

    assert setup.build(out) == 0

    assert "refused" not in capsys.readouterr().err
    assert sorted(p.name for p in out.parent.iterdir()) == ["bundle", "bundle.smc-bundle.json"]


# --- the previous bundle cannot be moved aside ---------------------------------------------


def _first_build(setup: _Setup, tmp_path: pathlib.Path) -> tuple[pathlib.Path, dict, bytes]:
    work = tmp_path / "work"
    work.mkdir()
    out = work / "bundle"
    assert setup.build(out) == 0
    return out, _tree(out), (work / "bundle.smc-bundle.json").read_bytes()


def _assert_previous_bundle_untouched(
    out: pathlib.Path, tree: dict[str, bytes], report: bytes
) -> None:
    assert _tree(out) == tree, "the previous bundle changed"
    assert (out.parent / "bundle.smc-bundle.json").read_bytes() == report
    assert sorted(p.name for p in out.parent.iterdir()) == [
        "bundle",
        "bundle.smc-bundle.json",
    ], "a staging tree, a marker or a private directory was left behind"


@_modes_enforced
def test_a_previous_bundle_that_cannot_be_moved_refuses_the_rebuild(
    setup: _Setup,
    tmp_path: pathlib.Path,
    readonly: Callable[[pathlib.Path], None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    out, tree, report = _first_build(setup, tmp_path)
    capsys.readouterr()
    readonly(out)

    assert setup.build(out) == 2

    err = _refusal_line(capsys)
    assert f"cannot move {out} aside" in err
    _assert_previous_bundle_untouched(out, tree, report)


def test_a_forced_oserror_moving_the_previous_bundle_aside_refuses_the_rebuild(
    setup: _Setup,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out, tree, report = _first_build(setup, tmp_path)
    capsys.readouterr()
    real_rename = os.rename

    def rename(src: object, dst: object, *args: object, **kwargs: object) -> None:
        if src == "bundle" and str(dst).startswith(".smc-purge-"):
            raise OSError(errno.EBUSY, "Device or resource busy")
        real_rename(src, dst, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "rename", rename)

    assert setup.build(out) == 2

    err = _refusal_line(capsys)
    assert f"cannot move {out} aside" in err
    assert "Device or resource busy" in err
    _assert_previous_bundle_untouched(out, tree, report)


def test_a_rebuild_over_a_writable_previous_bundle_still_succeeds(
    setup: _Setup,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    manual_clock: ManualClock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # manifest.json stamps created_at to the second: both builds read one frozen clock.
    transaction = sys.modules[f"{setup.mod.__package__}.pipeline.transaction"]
    manual_clock.install(monkeypatch, transaction, time=False, datetime=True)
    out, tree, _ = _first_build(setup, tmp_path)
    capsys.readouterr()

    assert setup.build(out) == 0

    assert "refused" not in capsys.readouterr().err
    assert _tree(out) == tree
    assert sorted(p.name for p in out.parent.iterdir()) == ["bundle", "bundle.smc-bundle.json"]

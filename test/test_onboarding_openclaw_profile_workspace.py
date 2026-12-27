"""An OpenClaw profile's default workspace is looked up where OpenClaw keeps it.

With ``OPENCLAW_PROFILE`` set, OpenClaw's default workspace for that profile is
``.openclaw/workspace-<profile>`` in the home OpenClaw uses: ``$OPENCLAW_HOME``
when set (the adapter already reads the state root there), else the user's home.
These tests build such homes on a scratch folder, drive the real
``preview_import`` and read the memory count and the Not-imported rows.
"""

from __future__ import annotations

import errno
import importlib
import json
import stat
from pathlib import Path
from types import SimpleNamespace

from onboarding_import_helpers import _categories  # noqa: F401 -- registers the autouse fixture

DEPLOYS = "The deploy window is Tuesday mornings."


def _preview(home: Path, env: dict[str, str]) -> dict:
    return importlib.import_module("kiro_crew.onboarding_import").preview_import(
        ["openclaw"], home=home, env=env
    )


def _openclaw_rows(plan: dict) -> list[tuple[str, str, bool]]:
    return [
        (row["category_id"], row["reason"], bool(row.get("failed")))
        for row in plan["skipped"]
        if row["source_id"] == "openclaw"
    ]


def test_openclaw_home_holds_the_profile_workspace(tmp_path: Path) -> None:
    home = tmp_path / "home"
    openclaw_home = tmp_path / "srv"
    (openclaw_home / ".openclaw-work").mkdir(parents=True)
    (openclaw_home / ".openclaw-work" / "openclaw.json").write_text("{}", encoding="utf-8")
    workspace = openclaw_home / ".openclaw" / "workspace-work"
    workspace.mkdir(parents=True)
    (workspace / "MEMORY.md").write_text(f"{DEPLOYS}\n", encoding="utf-8")
    home.mkdir()

    plan = _preview(home, {"OPENCLAW_HOME": str(openclaw_home), "OPENCLAW_PROFILE": "work"})

    assert _categories(plan, "openclaw").get("memories", 0) == 1
    assert ("workspaces", "workspace_unavailable", True) not in _openclaw_rows(plan)


def test_an_absent_profile_workspace_is_not_reported_as_a_failure(tmp_path: Path) -> None:
    # The profile keeps its workspace where its config says; nothing was ever at
    # ``~/.openclaw/workspace-work``, so there is nothing that failed to read.
    home = tmp_path / "home"
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "MEMORY.md").write_text(f"{DEPLOYS}\n", encoding="utf-8")
    state = home / ".openclaw-work"
    state.mkdir(parents=True)
    (state / "openclaw.json").write_text(
        json.dumps({"agents": {"defaults": {"workspace": str(notes)}}}), encoding="utf-8"
    )

    plan = _preview(home, {"OPENCLAW_PROFILE": "work"})

    assert _categories(plan, "openclaw").get("memories", 0) == 1
    assert ("workspaces", "workspace_unavailable", True) not in _openclaw_rows(plan)


def test_a_missing_workspace_override_is_still_reported(tmp_path: Path) -> None:
    # Left as on the pin: a workspace the person named that is not there is an error row.
    home = tmp_path / "home"
    (home / ".openclaw").mkdir(parents=True)
    (home / ".openclaw" / "openclaw.json").write_text("{}", encoding="utf-8")

    plan = _preview(home, {"OPENCLAW_WORKSPACE_DIR": str(tmp_path / "gone")})

    assert ("workspaces", "workspace_unavailable", True) in _openclaw_rows(plan)


def test_the_profile_workspace_in_the_user_home_is_read(tmp_path: Path) -> None:
    # Left as on the pin: with no ``OPENCLAW_HOME`` it is in the user's own ``.openclaw``.
    home = tmp_path / "home"
    (home / ".openclaw-work").mkdir(parents=True)
    (home / ".openclaw-work" / "openclaw.json").write_text("{}", encoding="utf-8")
    workspace = home / ".openclaw" / "workspace-work"
    workspace.mkdir(parents=True)
    (workspace / "MEMORY.md").write_text(f"{DEPLOYS}\n", encoding="utf-8")

    plan = _preview(home, {"OPENCLAW_PROFILE": "work"})

    assert _categories(plan, "openclaw").get("memories", 0) == 1
    assert _openclaw_rows(plan) == []


def test_an_unstattable_profile_workspace_does_not_fail_the_scan(tmp_path: Path) -> None:
    # A component past the filesystem's name limit makes a stat raise
    # ENAMETOOLONG on POSIX; the other sources' content is still offered.
    home = tmp_path / "home"
    state = tmp_path / "state"
    state.mkdir()
    (state / "openclaw.json").write_text("{}", encoding="utf-8")
    (state / "workspace").mkdir()
    (state / "workspace" / "MEMORY.md").write_text(f"{DEPLOYS}\n", encoding="utf-8")
    home.mkdir()

    plan = _preview(
        home,
        {
            "OPENCLAW_STATE_DIR": str(state),
            "OPENCLAW_HOME": str(tmp_path / ("x" * 300)),
            "OPENCLAW_PROFILE": "work",
        },
    )

    assert _categories(plan, "openclaw").get("memories", 0) == 1


class _Probe:
    """A path stand-in: ``stat`` and ``lstat`` answer or raise as set, ``is_dir`` is False."""

    def __init__(self, outcome: object) -> None:
        self._outcome = outcome

    def _answer(self) -> object:
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return self._outcome

    def is_dir(self) -> bool:
        return False

    def stat(self) -> object:
        return self._answer()

    def lstat(self) -> object:
        return self._answer()


def _helper(name: str):
    return getattr(importlib.import_module("kiro_crew.onboarding_sources.openclaw"), name)


def test_a_default_workspace_that_cannot_be_stat_ed_is_offered_for_its_failed_row() -> None:
    # ``workspace/`` and ``workspace-main/`` are offered when they are folders, and when
    # their stat fails other than for absence or a loop, so the scan reports the failed read.
    present = _helper("_openclaw_default_workspace_present")

    assert present(_Probe(PermissionError(13, "Permission denied")))
    assert present(_Probe(SimpleNamespace(st_mode=stat.S_IFDIR)))
    assert not present(_Probe(SimpleNamespace(st_mode=stat.S_IFREG)))
    assert not present(_Probe(FileNotFoundError(2, "No such file or directory")))
    assert not present(_Probe(OSError(errno.ELOOP, "Too many levels of symbolic links")))
    junction_loop = OSError(22, "The name of the file cannot be resolved by the system")
    junction_loop.winerror = 1921  # how Windows answers a stat of a junction loop
    assert not present(_Probe(junction_loop))
    assert not present(_Probe(ValueError("embedded null byte")))


def test_only_a_profile_workspace_with_nothing_there_is_skipped() -> None:
    # Anything at the path, a broken link included, still reaches the scan's
    # resolve and its failed row; only absence is skipped.
    present = _helper("_openclaw_profile_workspace_present")

    assert present(_Probe(object()))
    assert present(_Probe(PermissionError(13, "Permission denied")))
    assert present(_Probe(OSError(40, "Too many levels of symbolic links")))
    assert not present(_Probe(FileNotFoundError(2, "No such file or directory")))
    assert not present(_Probe(NotADirectoryError(20, "Not a directory")))
    assert not present(_Probe(ValueError("embedded null byte")))

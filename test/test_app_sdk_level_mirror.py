"""The App Kit seam level is one number on both sides of the host.

``AppContext.sdk_level`` (Python) and ``APP_SDK_LEVEL`` from ``@kirocrew/app-sdk``
(the dashboard) describe the same seam set, so an app that reads either must get the
same answer. Both are the highest ``<N>.txt``: the gateway reads
``src/kiro_crew/apps/sdk_levels/`` at import and the website build reads
``website/src/app-sdk/levels/``, and the two folders hold the same files byte for byte.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from kiro_crew.apps import app_sdk_level
from kiro_crew.apps.app_sdk_level import (
    APP_SDK_LEVEL,
    LEVEL_DIR,
    LEVEL_FILE_RE,
    LEVEL_FLOOR,
    level_from_names,
)

_ROOT = Path(__file__).resolve().parents[1]
_WEBSITE = _ROOT / "website"
_TS = _WEBSITE / "src" / "app-sdk" / "sdkLevel.ts"
_WEB_LEVEL_DIR = _WEBSITE / "src" / "app-sdk" / "levels"
_REF_RE = re.compile(r"#[1-9][0-9]*")
_F0, _F1, _F2 = (f"{LEVEL_FLOOR + step}.txt" for step in range(3))


def _folder_problems(names: list[str]) -> list[str]:
    """What is wrong with a level folder holding *names*; empty when it is sound."""
    problems = [
        f"{name}: not <N>.txt with no leading zero"
        for name in names
        if not LEVEL_FILE_RE.fullmatch(name)
    ]
    numbers = sorted(
        int(match.group(1)) for name in names if (match := LEVEL_FILE_RE.fullmatch(name))
    )
    if not numbers or numbers[0] != LEVEL_FLOOR:
        problems.append(f"the folder must start at {LEVEL_FLOOR}")
    elif numbers != list(range(LEVEL_FLOOR, numbers[-1] + 1)):
        missing = sorted(set(range(LEVEL_FLOOR, numbers[-1] + 1)) - set(numbers))
        problems.append(f"levels missing: {missing}")
    return problems


def test_the_level_is_the_highest_file_and_the_folder_has_no_gap() -> None:
    names = sorted(path.name for path in LEVEL_DIR.iterdir())
    assert _folder_problems(names) == []
    assert APP_SDK_LEVEL == max(int(name.removesuffix(".txt")) for name in names)


def test_every_level_file_names_its_change_in_two_lines() -> None:
    for path in sorted(LEVEL_DIR.iterdir()):
        lines = path.read_text(encoding="utf-8").splitlines()
        assert (
            len(lines) == 2
        ), f"{path.name}: line 1 the #PR or #issue, line 2 what the level gives an app"
        assert _REF_RE.fullmatch(
            lines[0]
        ), f"{path.name}: line 1 must be a reference such as #50601"
        assert lines[1].strip(), f"{path.name}: line 2 must say what the level gives an app"


@pytest.mark.parametrize(
    ("names", "problem"),
    [
        ([_F0, _F2], f"levels missing: [{LEVEL_FLOOR + 1}]"),
        ([_F1, _F2], f"the folder must start at {LEVEL_FLOOR}"),
        ([_F0, f"0{_F1}"], f"0{_F1}: not <N>.txt with no leading zero"),
        ([_F0, "notes.md"], "notes.md: not <N>.txt with no leading zero"),
    ],
)
def test_the_folder_check_refuses_a_gap_a_bad_name_and_a_missing_floor(
    names: list[str], problem: str
) -> None:
    assert problem in _folder_problems(names)


def test_the_level_does_not_depend_on_listing_order() -> None:
    assert level_from_names([_F2, _F0, _F1]) == LEVEL_FLOOR + 2
    assert level_from_names([_F1, _F2, _F0]) == LEVEL_FLOOR + 2
    assert level_from_names([f"0{_F2}", "notes.txt"]) == LEVEL_FLOOR


def test_an_unreadable_folder_reads_the_floor_and_warns(monkeypatch, tmp_path, caplog) -> None:
    monkeypatch.setattr(app_sdk_level, "LEVEL_DIR", tmp_path / "absent")
    with caplog.at_level(logging.WARNING, logger=app_sdk_level.__name__):
        assert app_sdk_level._read_level() == LEVEL_FLOOR
    # The capture handler sits on the root logger, so keep only this module's records.
    records = [record for record in caplog.records if record.name == app_sdk_level.logger.name]
    assert [record.levelno for record in records] == [logging.WARNING]
    assert "unreadable" in records[0].getMessage()


def test_the_folder_ships_in_the_wheel_and_the_sdist() -> None:
    # The sdist is built from MANIFEST.in and the wheel from the sdist, so both lines
    # are needed; without them an install reads the floor level whatever the build carries.
    assert "    apps/sdk_levels/*.txt\n" in (_ROOT / "setup.cfg").read_text(encoding="utf-8")
    assert "include src/kiro_crew/apps/sdk_levels/*.txt\n" in (_ROOT / "MANIFEST.in").read_text(
        encoding="utf-8"
    )


def _pair_problems(python: dict[str, bytes], website: dict[str, bytes]) -> list[str]:
    """Where the two level folders differ; empty when they hold the same files."""
    problems = [
        f"{name}: only in src/kiro_crew/apps/sdk_levels/"
        for name in sorted(python.keys() - website.keys())
    ]
    problems += [
        f"{name}: only in website/src/app-sdk/levels/"
        for name in sorted(website.keys() - python.keys())
    ]
    problems += [
        f"{name}: the two copies differ"
        for name in sorted(python.keys() & website.keys())
        if python[name] != website[name]
    ]
    return problems


def _folder_bytes(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in folder.iterdir()}


def test_the_two_level_folders_hold_the_same_files() -> None:
    # The website copy is what changes the website tree id on every level, so a built
    # bundle that predates a level is seen as stale by the checks that compare that id.
    assert _pair_problems(_folder_bytes(LEVEL_DIR), _folder_bytes(_WEB_LEVEL_DIR)) == []


@pytest.mark.parametrize(
    ("python", "website", "problem"),
    [
        ({_F0: b"a", _F1: b"b"}, {_F0: b"a"}, f"{_F1}: only in src/kiro_crew/apps/sdk_levels/"),
        ({_F0: b"a"}, {_F0: b"a", _F1: b"b"}, f"{_F1}: only in website/src/app-sdk/levels/"),
        ({_F0: b"a"}, {_F0: b"a\n"}, f"{_F0}: the two copies differ"),
    ],
)
def test_the_pair_check_refuses_a_missing_or_different_copy(
    python: dict[str, bytes], website: dict[str, bytes], problem: str
) -> None:
    assert problem in _pair_problems(python, website)


def test_the_website_reads_its_own_folder_from_the_same_floor() -> None:
    ts = _TS.read_text(encoding="utf-8")
    assert re.search(r"^const LEVEL_FLOOR = (\d+)$", ts, re.MULTILINE).group(1) == str(LEVEL_FLOOR)
    assert "import.meta.glob('./levels/*.txt'" in ts
    assert LEVEL_FILE_RE.pattern in ts


def test_the_level_is_a_positive_int() -> None:
    assert isinstance(APP_SDK_LEVEL, int) and not isinstance(APP_SDK_LEVEL, bool)
    assert APP_SDK_LEVEL >= LEVEL_FLOOR

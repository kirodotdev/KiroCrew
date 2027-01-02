"""The theme list sorts on ``created_at`` without trusting its type.

A theme file is plain JSON a person or a pack can edit, so ``created_at`` can be
a number, ``null``, a list or an object. One such file must leave the list whole,
sorted with the other stamps that are missing, never raise out of the sort.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.dashboard.handlers import themes as th

OLD = "2026-01-01T00:00:00+00:00"
NEW = "2026-06-01T00:00:00+00:00"
NOT_STRINGS = [1700000000, None, [1], {"a": 1}]


@pytest.fixture(autouse=True)
def _no_official_packs(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests list the person's own themes; ``test_official_themes.py`` lists ours."""
    _floor_monkeypatch.setattr(th, "_OFFICIAL_THEME_SLUGS", ())


@pytest.fixture
def themes_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "crew-home"
    (home / "themes").mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    return home / "themes"


def _custom(d: Path, slug: str, **fields: Any) -> None:
    (d / f"{slug}.json").write_text(json.dumps({"name": slug, **fields}), encoding="utf-8")


def _installed(d: Path, slug: str, **fields: Any) -> None:
    (d / slug).mkdir()
    (d / slug / "theme.json").write_text(json.dumps({"name": slug, **fields}), encoding="utf-8")


def _slugs() -> list[str]:
    return [row["slug"] for row in th._list_themes_sync()]


@pytest.mark.parametrize("stamp", NOT_STRINGS)
def test_a_stamp_that_is_not_a_string_does_not_empty_the_list(
    themes_dir: Path, stamp: object
) -> None:
    _custom(themes_dir, "new", created_at=NEW)
    _custom(themes_dir, "odd", created_at=stamp)
    _custom(themes_dir, "old", created_at=OLD)
    assert _slugs() == ["old", "new", "odd"]


def test_stamps_that_are_not_strings_keep_their_read_order_after_the_strings(
    themes_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for slug, stamp in zip("abcd", NOT_STRINGS, strict=True):
        _custom(themes_dir, slug, created_at=stamp)
    _custom(themes_dir, "z", created_at=NEW)
    read: list[str] = []
    real = th._read_listed_theme

    def spy(path: Path, slug: str) -> Any:
        read.append(slug)
        return real(path, slug)

    monkeypatch.setattr(th, "_read_listed_theme", spy)
    assert _slugs() == ["z"] + [slug for slug in read if slug != "z"]
    assert sorted(read) == ["a", "b", "c", "d", "z"]


def test_the_row_keeps_the_stamp_as_it_was_read(themes_dir: Path) -> None:
    for slug, stamp in zip("abcd", NOT_STRINGS, strict=True):
        _custom(themes_dir, slug, created_at=stamp)
    rows = {row["slug"]: row for row in th._list_themes_sync()}
    assert [rows[slug]["created_at"] for slug in "abcd"] == NOT_STRINGS


def test_string_stamps_are_listed_oldest_first(themes_dir: Path) -> None:
    _custom(themes_dir, "c", created_at="2026-09-01T00:00:00+00:00")
    _custom(themes_dir, "a", created_at=OLD)
    _custom(themes_dir, "b", created_at=NEW)
    assert _slugs() == ["a", "b", "c"]


def test_a_missing_or_empty_stamp_still_sorts_last(themes_dir: Path) -> None:
    _custom(themes_dir, "gone")
    _custom(themes_dir, "blank", created_at="")
    _custom(themes_dir, "dated", created_at=NEW)
    assert _slugs()[0] == "dated"
    assert sorted(_slugs()[1:]) == ["blank", "gone"]


def test_installed_and_custom_themes_are_sorted_together(themes_dir: Path) -> None:
    _custom(themes_dir, "custom-new", created_at=NEW)
    _installed(themes_dir, "pack-old", created_at=OLD)
    _installed(themes_dir, "pack-odd", created_at=1700000000)
    assert _slugs() == ["pack-old", "custom-new", "pack-odd"]


def test_each_row_keeps_the_values_it_was_read_with(themes_dir: Path) -> None:
    _custom(themes_dir, "mine", emoji="🌊", created_at=OLD)
    _installed(themes_dir, "pack", emoji="🚀", created_at=NEW, level=3)
    rows = {row["slug"]: row for row in th._list_themes_sync()}
    assert rows["mine"] == {"slug": "mine", "name": "mine", "emoji": "🌊", "created_at": OLD}
    assert rows["pack"] == {
        "slug": "pack",
        "name": "pack",
        "emoji": "🚀",
        "created_at": NEW,
        "source": "installed",
        "level": 3,
        # No source record (installed by hand, not through install): not refreshable.
        "refreshable": False,
        "install_source": None,
    }

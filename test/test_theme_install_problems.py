"""A refused theme pack says where each part belongs and lists every problem at once."""

from __future__ import annotations

from pathlib import Path

import pytest
from theme_install_helpers import _VALID_MP3, _make_theme, _make_tiered, _write

from kiro_crew.dashboard import theme_validate
from kiro_crew.dashboard.theme_validate import (
    _THEME_LAYOUT_HINT,
    _theme_entry_hint,
    _validate_theme_dir,
)


def test_sounds_folder_names_audio(tmp_path: Path) -> None:
    d = _make_tiered(tmp_path, level=2, extra={"sounds/notify.mp3": _VALID_MP3})
    summary, err = _validate_theme_dir(d, installing=True)
    assert summary is None and err is not None
    assert "unexpected directory in theme: 'sounds'" in err
    assert "sounds go in audio/ (level 2)" in err
    # The folder's contents are not reported again, one by one.
    assert "sounds/notify.mp3" not in err


def test_every_refused_part_is_reported_at_once(tmp_path: Path) -> None:
    d = _make_tiered(
        tmp_path,
        level=2,
        extra={
            "sounds/notify.mp3": _VALID_MP3,
            "assets/glow.html": "<div></div>",
            "branding/loader.svg": "<svg></svg>",
        },
    )
    summary, err = _validate_theme_dir(d, installing=True)
    assert summary is None and err is not None
    assert "'sounds'" in err and "'assets'" in err
    assert "unexpected file in theme: 'branding/loader.svg'" in err
    assert "HTML overlays go in overlays/" in err
    assert "loader art goes in loader/ (level 1)" in err


def test_manifest_and_layout_problems_reported_together(tmp_path: Path) -> None:
    fonts = [{"family": "A", "role": "x"}, {"family": "B", "role": "y"}]
    overlays = [{"id": "fx", "src": "fx.html", "position": []}]
    manifest = {"formatVersion": 0, "name": "P", "level": 2, "fonts": fonts, "overlays": overlays}
    d = tmp_path / "pack"
    _write(d / "theme.json", manifest)
    (d / "sounds").mkdir()
    (d / "overlays").mkdir()
    (d / "overlays" / "fx.html").write_text("<div>x</div>", encoding="utf-8")
    summary, err = _validate_theme_dir(d, installing=True)
    assert summary is None and err is not None
    assert "must be a positive integer" in err and "missing variables.json" in err
    assert "font entry 'A'" in err and "font entry 'B'" in err
    assert "'sounds'" in err and "overlay 'fx' has invalid position: []" in err


def test_level_gated_folder_and_later_check_reported_together(tmp_path: Path) -> None:
    d = _make_theme(tmp_path)
    (d / "audio").mkdir()
    (d / "audio" / "notify.mp3").write_bytes(_VALID_MP3)
    (d / "notes.txt").write_text("x", encoding="utf-8")
    summary, err = _validate_theme_dir(d)
    assert summary is None and err is not None
    assert "'audio/' requires level 2; theme declares level 0" in err
    assert "audio/notify.mp3" not in err
    assert "unexpected file in theme: 'notes.txt'" in err


def test_content_error_does_not_hide_layout_problems(tmp_path: Path) -> None:
    d = tmp_path / "pack"
    _write(d / "theme.json", {"name": "Pack", "level": 2})
    (d / "audio").mkdir()
    (d / "audio" / "notify.mp3").write_bytes(b"not audio at all")
    (d / "zz-extra.txt").write_text("x", encoding="utf-8")
    summary, err = _validate_theme_dir(d, installing=True)
    assert summary is None and err is not None
    assert 'must declare "formatVersion"' in err
    assert "'audio/notify.mp3' is not a valid audio file" in err
    assert "unexpected file in theme: 'zz-extra.txt'" in err
    assert "missing variables.json" in err


def test_manifest_schema_errors_do_not_hide_layout_problems(tmp_path: Path) -> None:
    d = _make_theme(tmp_path)
    _write(d / "theme.json", {"formatVersion": 1, "level": 3, "name": " ", "emoji": 5})
    (d / "sounds").mkdir()
    summary, err = _validate_theme_dir(d)
    assert summary is None and err is not None
    assert "'level' must be 0, 1, or 2 (got 3)" in err
    assert "'name' is required" in err and "'emoji' must be a string" in err
    assert "unexpected directory in theme: 'sounds'" in err
    # The bad level walks as the top level: no tier-gate noise is added.
    assert "requires level" not in err


def test_valid_pack_still_installs(tmp_path: Path) -> None:
    d = _make_tiered(tmp_path, level=2, extra={"audio/notify.mp3": _VALID_MP3})
    summary, err = _validate_theme_dir(d, installing=True)
    assert err is None and summary is not None


@pytest.mark.parametrize(
    ("rel", "is_dir", "where"),
    [
        ("fonts", True, "fonts go in styles/fonts/"),
        ("topbar/main.html", False, "topbar/ holds only dark.html and light.html"),
        ("chime.wav", False, "sounds go in audio/"),
        ("overlay.html", False, "HTML overlays go in overlays/"),
        ("face.woff2", False, "fonts go in styles/fonts/"),
        ("branding/banner.png", False, "branding/ holds logo"),
    ],
)
def test_hint_names_where_a_part_belongs(rel: str, is_dir: bool, where: str) -> None:
    assert _theme_entry_hint(rel, is_dir).startswith(where)


def test_unknown_part_gets_no_folder_hint() -> None:
    assert _theme_entry_hint("misc", True) == ""
    assert _theme_entry_hint("loader/loader.bmp", False) == ""


def test_allowed_layout_is_listed_once(tmp_path: Path) -> None:
    d = _make_theme(tmp_path)
    for i in range(3):
        (d / f"extra{i}.txt").write_text("x", encoding="utf-8")
    _summary, err = _validate_theme_dir(d)
    assert err is not None
    assert err.count(_THEME_LAYOUT_HINT) == 1
    assert err.endswith(_THEME_LAYOUT_HINT)


def test_refused_folder_contents_count_toward_entry_cap(tmp_path: Path) -> None:
    d = _make_theme(tmp_path)
    (d / "sounds").mkdir()
    for i in range(40):  # level 0 caps a pack at 32 entries
        (d / "sounds" / f"s{i}.mp3").write_bytes(_VALID_MP3)
    _summary, err = _validate_theme_dir(d)
    assert err is not None
    assert "too many files in theme (max 32)" in err
    assert "unexpected directory in theme: 'sounds'" in err


def test_oversized_variables_is_refused_by_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = _make_theme(tmp_path)
    (d / "variables.json").write_text(" " * (64 * 1024 + 1), encoding="utf-8")
    real, read = theme_validate._read_json_file, []

    def spy(p: Path, cap: int) -> tuple[object, str | None]:
        read.append(p.name)
        return real(p, cap)

    monkeypatch.setattr(theme_validate, "_read_json_file", spy)
    _summary, err = _validate_theme_dir(d)
    assert "variables.json" not in read  # never read once its size is refused
    assert err is not None and "'variables.json' too large" in err


def test_manifest_problem_does_not_hide_bad_variables(tmp_path: Path) -> None:
    d = _make_theme(tmp_path, variables={"dark": [], "light": {}})
    _write(d / "theme.json", {"name": "Pack", "level": 0})
    _summary, err = _validate_theme_dir(d)
    assert err is not None
    assert 'must declare "formatVersion"' in err
    assert "'dark' must be a JSON object" in err

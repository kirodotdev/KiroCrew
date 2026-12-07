"""A desktop channel file's ``releaseNotes`` is the published version's CHANGELOG.md section."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from yaml_helpers import load_with

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "feed_release_notes.py"

_SECTION = '### Fixed\n- version: 9.9.9 is "quoted" \\ — and: colons'
_CHANGELOG = f"""# Changelog

## [0.4.0] — 2026-08-25

{_SECTION}

## [0.3.0] — 2026-08-17

- older
"""


@pytest.fixture(scope="module")
def notes() -> ModuleType:
    spec = importlib.util.spec_from_file_location("feed_release_notes", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("version", ["0.4.0", "0.4.0-insider.14", "0.4.0-rc.2"])
def test_a_release_and_its_prereleases_get_its_section(notes: ModuleType, version: str) -> None:
    assert notes.release_notes(_CHANGELOG, version) == _SECTION


@pytest.mark.parametrize("version", ["0.5.0-nightly.20261105t010203", "0.5.0", ""])
def test_a_version_with_no_section_gets_empty_notes(notes: ModuleType, version: str) -> None:
    assert notes.release_notes(_CHANGELOG, version) == ""


def test_printed_notes_are_one_yaml_value_in_the_channel_file(
    notes: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "CHANGELOG.md").write_text(_CHANGELOG, encoding="utf-8")
    monkeypatch.setattr(notes, "ROOT", tmp_path)
    assert notes.main(["feed_release_notes.py", "0.4.0-insider.14"]) == 0
    printed = capsys.readouterr().out
    assert printed.isascii() and printed.count("\n") == 1
    feed = yaml.safe_load(f"version: 0.4.0-insider.14\nreleaseNotes: {printed}")
    assert feed == {"version": "0.4.0-insider.14", "releaseNotes": _SECTION}


# libyaml, which PyYAML wraps as CSafeLoader, is the strict parser behind
# Homebrew's livecheck; like go-yaml (yq) it refuses an escaped surrogate.
_LOADERS = [yaml.SafeLoader] + ([yaml.CSafeLoader] if yaml.__with_libyaml__ else [])

_ASTRAL_SECTIONS = {
    "astral": "- \U0001f9f5 threads",
    "zwj": "- \U0001f469\u200d\U0001f4bb at work",
}
_BMP_SECTIONS = {
    "bmp": "- caf\u00e9 \u2014 na\u00efve",
    "combining": "- e\u0301 combining",
    "unprintable": "- \u00a0nbsp, \ufeff bom, \x7f del, \x9f c1",
    "quotes": '- "quoted" \\ back\\slash \\ud83e',
    "colon": ": colon at line start\nversion: 9.9.9",
    "empty": "",
}
_SECTIONS = {**_ASTRAL_SECTIONS, **_BMP_SECTIONS}


@pytest.mark.parametrize("loader", _LOADERS, ids=lambda loader: loader.__name__)
@pytest.mark.parametrize("section", _SECTIONS.values(), ids=_SECTIONS.keys())
def test_any_section_text_reads_back_from_the_channel_file(
    notes: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    section: str,
    loader: type,
) -> None:
    changelog = f"# Changelog\n\n## [0.4.0] — 2026-08-25\n\n{section}\n\n## [0.3.0]\n\n- older\n"
    (tmp_path / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    monkeypatch.setattr(notes, "ROOT", tmp_path)
    assert notes.main(["feed_release_notes.py", "0.4.0"]) == 0
    printed = capsys.readouterr().out
    assert printed.isascii() and printed.count("\n") == 1
    feed = load_with(loader, f"version: 0.4.0\nreleaseNotes: {printed}")
    assert feed == {"version": "0.4.0", "releaseNotes": section}


@pytest.mark.parametrize("section", _BMP_SECTIONS.values(), ids=_BMP_SECTIONS.keys())
def test_text_within_the_bmp_prints_as_the_same_json_string(
    notes: ModuleType, section: str
) -> None:
    assert notes.yaml_scalar(section) == json.dumps(section)
    assert json.loads(notes.yaml_scalar(section)) == section

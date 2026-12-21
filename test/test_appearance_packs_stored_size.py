"""``save_pack`` caps the bytes it stores, not the text it was handed.

Faked: ``Path.write_text`` with Windows' newline translation, a byte more per newline.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.appearance_packs import store as ap

_LINE = "x" * 82 + "\n"


@pytest.fixture
def windows_newlines(monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path.write_text

    def write_text(self, data, encoding=None, errors=None, newline=None):  # type: ignore[no-untyped-def]
        return real(self, data, encoding, errors, "\r\n" if newline is None else newline)

    # save_pack reaches the write through Path itself, so no module seam exists to rebind.
    monkeypatch.setattr(Path, "write_text", write_text)


@pytest.fixture
def store(tmp_path: Path) -> ap.AppearanceStore:
    s = ap.AppearanceStore(tmp_path)
    s.load()
    return s


def _manifest(**meta: object) -> dict:
    return {
        "meta": {"id": "big", "format": "svg", "type": "custom", **meta},
        "states": {"idle": "idle.svg", "thinking": "thinking.svg"},
    }


def _near_cap_art() -> str:
    # 8,300,000 UTF-8 bytes and 100,000 newlines: under the cap as text, over it with CRLF.
    art = _LINE * 100_000
    assert (
        len(art.encode("utf-8")) <= ap.MAX_FILE_BYTES < len(art.encode("utf-8")) + art.count("\n")
    )
    return art


@pytest.mark.parametrize("translated", [True, False], ids=["windows", "posix"])
def test_art_under_the_cap_is_stored_as_checked_and_draws(
    store: ap.AppearanceStore, request: pytest.FixtureRequest, translated: bool
) -> None:
    if translated:
        request.getfixturevalue("windows_newlines")
    art = _near_cap_art()

    assert store.save_pack("big", _manifest(), {"idle.svg": art, "thinking.svg": "<svg/>"})

    stored = store._root / "big" / "idle.svg"
    assert stored.stat().st_size == len(art.encode("utf-8"))
    detail = store.pack_detail("big")
    assert detail is not None
    assert sorted(detail["animations"]) == ["idle", "thinking"]


@pytest.mark.usefixtures("windows_newlines")
def test_a_manifest_under_the_cap_is_stored_as_checked(store: ap.AppearanceStore) -> None:
    # Every list entry is its own indented line, so the manifest gains a byte per entry.
    tags = ["a"] * 200_000
    text = json.dumps(_manifest(tags=tags, description=""), indent=2)
    pad = ap.MAX_FILE_BYTES - len(text.encode("utf-8"))
    manifest = _manifest(tags=tags, description="d" * pad)
    size = len(json.dumps(manifest, indent=2).encode("utf-8"))
    assert size == ap.MAX_FILE_BYTES

    assert store.save_pack("big", manifest, {"idle.svg": "<svg/>", "thinking.svg": "<svg/>"})

    assert (store._root / "big" / "manifest.json").stat().st_size == size
    assert store.pack_detail("big") is not None


@pytest.mark.usefixtures("windows_newlines")
def test_art_over_the_cap_is_still_refused(store: ap.AppearanceStore) -> None:
    art = "x" * ap.MAX_FILE_BYTES + "\n"

    assert not store.save_pack("big", _manifest(), {"idle.svg": art, "thinking.svg": "<svg/>"})
    assert store.pack_detail("big") is None

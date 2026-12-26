#!/usr/bin/env python3
"""Rewrite each note-offer parity case's ``label`` and ``wire`` from its hand-written ``rows``.

Run it after adding a case or changing the gateway's note rules, and commit the fixture
with that change: its diff shows a reviewer which answers moved. The pytest side is
read-only and fails on a stale fixture. Exit codes: 0 written (or already matching).
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "test"))

import note_offer_parity  # noqa: E402


def main() -> int:
    data = note_offer_parity.derive_fixture(note_offer_parity.read_fixture())
    text = note_offer_parity.render_fixture(data)
    if note_offer_parity.FIXTURE.read_text(encoding="utf-8") != text:
        note_offer_parity.FIXTURE.write_text(text, encoding="utf-8")
        print(f"wrote {note_offer_parity.FIXTURE}")
    else:
        print("already matching")
    return 0


if __name__ == "__main__":
    sys.exit(main())

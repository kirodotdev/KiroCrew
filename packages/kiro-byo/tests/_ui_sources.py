"""Shared helper: read the union of all ui/*.mjs sources.

After the index.mjs modularisation (2026-12-13) the UI is split across
page modules. Tests that assert on textual content should read the union
of every ui/*.mjs file so assertions remain valid regardless of which
module a piece of code lives in.
"""
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
UI_DIR = CORE / 'ui'


def read_all_ui() -> str:
    """Return the concatenated text of every .mjs file under ui/."""
    return ''.join(
        p.read_text(encoding='utf-8')
        for p in sorted(UI_DIR.glob('*.mjs'))
    )

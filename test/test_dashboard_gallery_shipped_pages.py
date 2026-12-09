"""The dashboard skill's gallery lists the dashboard pages that ship, and only those.

``builtin_skills/dashboard/GALLERY.md`` has a "Pages that shipped" table that sends
an agent to read a built-in page before it writes one. The pages are the template
directories under ``dashboard_templates/builtin/`` (each with a ``manifest.json``),
so a page added or removed there leaves the table wrong with nothing failing. This
compares the table's names with the directories.
"""

from __future__ import annotations

import re
from pathlib import Path

import kiro_crew

PKG = Path(kiro_crew.__file__).resolve().parent
GALLERY = PKG / "builtin_skills" / "dashboard" / "GALLERY.md"
TEMPLATES = PKG / "dashboard_templates" / "builtin"

# Shrink-only: shipped pages the table leaves out on main today. Adding the row
# to GALLERY.md means deleting the name here.
UNLISTED_BASELINE = frozenset({"kirocrew-conductor"})


def _shipped() -> set[str]:
    return {p.parent.name for p in TEMPLATES.glob("*/manifest.json")}


def _listed(text: str) -> set[str]:
    section = text.split("## Pages that shipped", 1)[1].split("\n## ", 1)[0]
    return set(re.findall(r"^\|\s*`([a-z0-9-]+)`\s*\|", section, re.M))


def test_gallery_lists_the_shipped_pages() -> None:
    shipped = _shipped()
    listed = _listed(GALLERY.read_text(encoding="utf-8"))
    assert len(shipped) >= 10 and len(listed) >= 10, (shipped, listed)
    gone = sorted(listed - shipped)
    assert not gone, f"GALLERY.md lists pages that do not ship (no {TEMPLATES.name}/<id>): {gone}"
    unlisted = shipped - listed
    new = sorted(unlisted - UNLISTED_BASELINE)
    assert not new, f"shipped pages missing from GALLERY.md's 'Pages that shipped': {new}"
    added = sorted(UNLISTED_BASELINE - unlisted)
    assert not added, f"now listed or removed; delete from UNLISTED_BASELINE: {added}"


def test_listed_reads_only_that_table() -> None:
    text = (
        "## Pages that shipped\n\n| page | q |\n|---|---|\n| `office` | a |\n| `pr-watch` | b |\n"
        "\n## Crew drawer boards\n\n| `not-a-page` | c |\n"
    )
    assert _listed(text) == {"office", "pr-watch"}

"""Pin the ``widgets`` skill's facts to the code that owns them.

The skill tells the model what the widget frame provides and refuses and leaves
the design to it. Each check reads the owner of one fact and the skill that
states it, so a change to either side that makes the skill wrong fails here.
None of them pins wording of taste.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "src" / "kiro_crew" / "builtin_skills" / "widgets"
SRCDOC = ROOT / "website" / "src" / "lib" / "widgetSrcdoc.ts"


def _skill() -> str:
    return " ".join((SKILL / "SKILL.md").read_text(encoding="utf-8").split())


def _srcdoc() -> str:
    return SRCDOC.read_text(encoding="utf-8")


def _find(pattern: str, text: str, flags: int = 0) -> str:
    """The first group of *pattern* in *text*; fails the test when the owner moved."""
    found = re.search(pattern, text, flags)
    assert found, f"{pattern!r} no longer matches its owner; update this test"
    return found.group(1)


def test_the_variable_table_holds_exactly_the_names_that_reach_the_frame() -> None:
    src = _srcdoc()
    block = re.search(r"THEME_VAR_NAMES = \[(.*?)\] as const", src, re.S)
    assert block, "THEME_VAR_NAMES moved; update this test"
    names = set(re.findall(r"'(--[a-z-]+)'", block.group(1)))
    assert len(names) > 15
    rows = [
        line
        for line in (SKILL / "SKILL.md").read_text("utf-8").splitlines()
        if line.startswith("| `--")
    ]
    table = {name for row in rows for name in re.findall(r"`(--[a-z-]+)`", row.split("|")[1])}
    assert (
        table == names
    ), f"missing {sorted(names - table)}, not in the frame {sorted(table - names)}"


def test_the_aliases_are_the_frames() -> None:
    src = _srcdoc()
    assert "'--surface-secondary': '--bg-elevated'" in src
    skill = _skill()
    assert "`--surface` is an alias of `--card`" in skill
    assert "`--surface-secondary` of `--bg-elevated`" in skill


def test_every_refusal_the_skill_names_is_in_the_frames_policy() -> None:
    src = _srcdoc()
    skill = _skill()
    for directive in (
        "default-src 'none'",
        "connect-src 'none'",
        "img-src data: blob:",
        "font-src data:",
        "form-action 'none'",
    ):
        assert directive in src, f"the frame's policy no longer has {directive}"
        assert f"`{directive}`" in skill, f"the skill does not name {directive}"
    assert "unsafe-eval" not in _find(r"(const cspFor = .*?\n\n)", src, re.S)
    for host in ("cdn.jsdelivr.net", "cdnjs.cloudflare.com"):
        assert f"https://{host}" in src and f"`{host}`" in skill


def test_the_sandbox_keeps_storage_and_native_browser_grants_out() -> None:
    grants = _find(r"export const AGENT_PAGE_SANDBOX = '([^']*)'", _srcdoc()).split()
    assert grants == ["allow-scripts"]
    assert "allow-same-origin" not in grants
    skill = _skill()
    for fact in ("opaque origin", "localStorage", "sessionStorage", "cookies", "IndexedDB"):
        assert fact in skill
    assert "state lives in script variables and is gone on reload" in skill
    for refusal in ("alert", "confirm", "prompt", "downloads", "native popups"):
        assert refusal in skill
    assert "top navigation or parent DOM access" in skill


def test_same_widget_fragments_stay_in_the_frame() -> None:
    fragment = (ROOT / "website" / "src" / "lib" / "widgetFragmentScroll.ts").read_text(
        encoding="utf-8"
    )
    assert "u.href.split('#')[0] !== here()" in fragment
    assert "if (t === null)" in fragment
    assert "if (t && t !== '_self') return;" in fragment
    assert "if (!e.defaultPrevented) report(hash);" in fragment
    bridge = _find(r"const LINK_BRIDGE_SHIM_BODY = `(.*?)`;?\n", _srcdoc(), re.S)
    assert "if (!middle && target === '_self') return null;" in bridge
    assert "if (!middle && !target && !url) return null;" in bridge
    skill = _skill()
    assert 'Links that leave the page use `target="_blank"`' in skill
    assert "a link to `#id` in the same widget has no `target` and scrolls" in skill


def test_the_frames_height_is_not_claimed_unlimited() -> None:
    heights = (ROOT / "website" / "src" / "utils" / "widgetHeights.ts").read_text(encoding="utf-8")
    assert "Math.min(" in heights and "MAX_REPORTED_FRAME_HEIGHT" in heights
    skill = _skill()
    assert "The frame grows to the height of its content." in skill
    assert "no height limit" not in skill


def test_the_lints_light_pass_needs_picture_inspection() -> None:
    lint = (SKILL / "scripts" / "lint.py").read_text(encoding="utf-8")
    passes = _find(r"PASSES:.*?= \((.*?)\n\)", lint, re.S)
    assert '("light", 800, {"geom": True, "overflow": True}, "light.png")' in passes
    assert '("dark", 800, {"contrast": True}, "dark.png")' in passes
    assert '("light", 390, {"narrow": True, "overflow": True}, "390.png")' in passes
    skill = _skill()
    assert "open all three pictures and fix anything missing or unreadable" in skill
    assert "even when the list is empty" in skill
    assert "contrast is measured only in dark palettes" in skill


def test_the_body_style_and_mode_are_the_frames() -> None:
    src = _srcdoc()
    assert "padding: 16px" in src
    assert "@custom-variant dark (&:where([data-mode=dark]" in src
    skill = _skill()
    assert "`padding:16px`" in skill
    assert '`data-mode="light"` or `data-mode="dark"`' in skill


def test_the_tailwind_major_version_is_the_bundled_one() -> None:
    pkg = json.loads((ROOT / "website" / "package.json").read_text(encoding="utf-8"))
    version = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}[
        "@tailwindcss/browser"
    ]
    major = _find(r"^\D*(\d+)", version)
    assert f"Tailwind CSS v{major}" in _skill()


def test_the_prune_cap_is_the_stores() -> None:
    src = (ROOT / "src" / "kiro_crew" / "artifacts_disk.py").read_text(encoding="utf-8")
    cap = _find(r"^MAX_AUTO_WIDGET_ARTIFACTS = (\d+)", src, re.M)
    assert f"past {cap} are pruned" in _skill()


def test_the_small_text_threshold_is_the_lints() -> None:
    lint = (SKILL / "scripts" / "lint.py").read_text(encoding="utf-8")
    limit = _find(r"if \(eff < ([\d.]+)\) out\.push\(\{ kind: 'tiny-text-390'", lint)
    assert f"below {limit} px" in _skill()


def test_the_exit_codes_are_the_lints() -> None:
    lint = (SKILL / "scripts" / "lint.py").read_text(encoding="utf-8")
    doc = " ".join(lint.split('"""')[1].split())
    assert "Exit codes: 0 the list was printed" in doc
    assert "2 BODY.html could not be read" in doc
    assert "3 nothing could draw it" in doc
    skill = _skill()
    assert "Exit codes: 0, the list was printed" in skill
    assert "2, the file could not be read" in skill
    assert "3, no browser could draw it" in skill


def test_the_design_is_left_to_the_model() -> None:
    """The skill hands over the design; the old house rules stay out."""
    skill = _skill()
    for rule in ("No sentences inside boxes", "text-xs py-1.5", "text-[11px]", "data-lucide"):
        assert rule not in skill, f"the skill prescribes {rule!r} again"

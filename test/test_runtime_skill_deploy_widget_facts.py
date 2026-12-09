"""Pin runtime skill text to the code facts it describes.

Each check reads the code that owns a fact and the skill that states it, so a
change to either side that makes the skill wrong fails here.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEPLOY_SKILL = ROOT / "src/kiro_crew/deploy/skills/artifact-deploy/SKILL.md"
DEPLOY_WEB_SKILL = ROOT / "src/kiro_crew/deploy/skills/deploy-web/SKILL.md"
DETACH = ROOT / "src/kiro_crew/deploy/skills/artifact-deploy/scripts/detach_backend.py"
HANDLERS = ROOT / "src/kiro_crew/deploy/handlers.py"
HANDLERS_SITES = ROOT / "src/kiro_crew/deploy/handlers_sites.py"
WIDGETS_SKILL = ROOT / "src/kiro_crew/builtin_skills/widgets/SKILL.md"
ARTIFACTS_SKILL = ROOT / "src/kiro_crew/builtin_skills/artifacts/SKILL.md"
WIDGET_SRCDOC = ROOT / "website/src/lib/widgetSrcdoc.ts"
WIDGET_HEIGHT_REPORTER = ROOT / "website/src/lib/widgetHeightReporter.ts"


def _required_flags(path: Path) -> set[str]:
    """Flags passed to ``add_argument`` with ``required=True``."""
    flags: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not (isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_argument"):
            continue
        if any(
            k.arg == "required" and getattr(k.value, "value", False) is True for k in node.keywords
        ):
            flags.update(a.value for a in node.args if isinstance(a, ast.Constant))
    return flags


def test_detach_usage_names_every_required_flag():
    required = _required_flags(DETACH)
    assert required, "detach_backend.py has no required flags; update this test"
    line = next(
        ln
        for ln in DEPLOY_SKILL.read_text(encoding="utf-8").splitlines()
        if ln.startswith("- **Lifecycle**")
    )
    usage = line[line.index("detach_backend.py") :]
    for flag in required:
        assert flag in usage, f"Lifecycle usage omits required {flag}"


def test_verify_is_denied_to_agents_and_skill_does_not_tell_them_to_call_it():
    src = HANDLERS.read_text(encoding="utf-8")
    assert re.search(r"@_internal_denied\s*\nasync def _handle_verify\b", src)
    skill = DEPLOY_SKILL.read_text(encoding="utf-8")
    assert "Verify access" in skill
    assert not re.search(r"confirm reachability via the core verify endpoint", skill, re.I)


# A sentence saying deploy_artifact refuses a webapp slug, in any spelling the
# skills use: `kind="webapp"` is rejected, a `kind=webapp` slug is rejected.
_WEBAPP_REFUSED = re.compile(
    r'kind\s*=\s*"?webapp"?`?(\s+slug)?\s+(is|are)\s+(rejected|refused)', re.I
)

# Shrink-only: skills that still say a webapp slug is refused on main today.
# Correcting the sentence means deleting the row.
WEBAPP_REFUSED_BASELINE = frozenset({"builtin_skills/artifacts/SKILL.md"})


def test_webapp_slug_refusal_code_matches_both_skills():
    assert '"webapp_root_unavailable"' in HANDLERS_SITES.read_text(encoding="utf-8")
    for skill in (DEPLOY_SKILL, DEPLOY_WEB_SKILL):
        text = skill.read_text(encoding="utf-8")
        assert "webapp_root_unavailable" in text, skill


def test_no_skill_says_a_webapp_slug_is_refused():
    """deploy_artifact deploys a webapp's static root (handlers_sites.py), so no
    skill that names the tool may tell an agent the slug is refused."""
    pkg = ROOT / "src/kiro_crew"
    roots = [
        pkg / "builtin_skills",
        pkg / "deploy/skills",
        *(pkg / "apps/builtins").glob("*/skills"),
    ]
    files = [p for root in roots for p in sorted(root.rglob("*.md"))]
    assert {DEPLOY_SKILL, DEPLOY_WEB_SKILL, ARTIFACTS_SKILL} <= set(files)
    saying = {
        p.relative_to(pkg).as_posix()
        for p in files
        if _WEBAPP_REFUSED.search(" ".join(p.read_text("utf-8").split()))
    }
    new = sorted(saying - WEBAPP_REFUSED_BASELINE)
    assert not new, f"says deploy_artifact refuses a webapp slug; it deploys one: {new}"
    fixed = sorted(WEBAPP_REFUSED_BASELINE - saying)
    assert not fixed, f"corrected; delete from WEBAPP_REFUSED_BASELINE: {fixed}"


def test_webapp_refused_pattern():
    assert _WEBAPP_REFUSED.search('`kind="webapp"` is rejected')
    assert _WEBAPP_REFUSED.search("a `kind=webapp` slug is rejected")
    assert not _WEBAPP_REFUSED.search("a `kind=webapp` artifact deploys its app's static root")


def test_widget_action_prefills_and_form_keys_match_collector():
    skill = WIDGETS_SKILL.read_text(encoding="utf-8")
    assert "auto-submits" not in skill
    assert "PRE-FILLS" in skill
    # The widget-action collector lives in the height-reporter script, which was
    # split out of widgetSrcdoc.ts into widgetHeightReporter.ts for the line cap;
    # read both so the check follows the collector wherever it lives.
    collector = WIDGET_SRCDOC.read_text(encoding="utf-8") + WIDGET_HEIGHT_REPORTER.read_text(
        encoding="utf-8"
    )
    assert "inp.name || inp.id || inp.getAttribute('data-field')" in collector
    for key in ("`name`", "`id`", "`data-field`"):
        assert key in skill, f"widgets skill omits form key {key}"

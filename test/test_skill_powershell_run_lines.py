"""Skill run lines that set a script path must have a PowerShell form.

In PowerShell a bash ``NAME="..."`` assignment is an unknown command and a
``${VAR:-default}`` expands to an empty string, so the script path a bash-only
line builds starts with ``/``.
"""

from __future__ import annotations

from pathlib import Path

_SKILLS = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "builtin_skills"
_PREPARE_PR = _SKILLS / "kirocrew-dev" / "kirocrew-prepare-pr" / "SKILL.md"
_PROFILE = _PREPARE_PR.parent / "references" / "profile.md"
_WEB_VERIFY = _SKILLS / "web-verify" / "SKILL.md"


def _fences(path: Path, lang: str) -> list[str]:
    """Return the body of every ``lang`` fence, with any ``> `` quote stripped."""
    bodies: list[str] = []
    current: list[str] | None = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.lstrip()
        if line.startswith(">"):
            line = line[1:].lstrip()
        if current is None:
            if line == "```" + lang:
                current = []
        elif line == "```":
            bodies.append("\n".join(current))
            current = None
        else:
            current.append(line)
    return bodies


def test_prepare_pr_sets_skill_dir_in_both_shells() -> None:
    path = '"$HOME/.kiro/crew/skills/kirocrew-dev/kirocrew-prepare-pr"'
    assert "SKILL_DIR=" + path in _fences(_PREPARE_PR, "bash")
    assert "$SKILL_DIR = " + path in _fences(_PREPARE_PR, "powershell")
    assert "echo $env:KIROCREW_HOME" in _PREPARE_PR.read_text(encoding="utf-8")
    profile = [body for body in _fences(_PROFILE, "powershell") if "resolve_profile.py" in body]
    assert profile
    for body in profile:
        assert "/tmp/" not in body
        assert '"$env:TEMP/pp-profile.json"' in body
        assert body.startswith("& $env:KIROCREW_RUNTIME_PYTHON ")


def test_web_verify_downscale_has_a_powershell_line() -> None:
    runs = [body for body in _fences(_WEB_VERIFY, "powershell") if "downscale_image.py" in body]
    assert runs
    for body in runs:
        assert "${" not in body
        assert ":-" not in body
        assert '"$HOME/.kiro/crew/skills/web-verify/scripts/downscale_image.py"' in body

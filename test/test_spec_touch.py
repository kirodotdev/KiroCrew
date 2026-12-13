"""``.github/scripts/spec_touch.py`` against the real "Read before you touch" table.

The table in ``AGENTS.md`` is the data the check reads, so these tests use it as
it is: if the ``hooks.py`` row stops reading as code paths and specs, they fail.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest
from skill_script_helpers import load_skill_script

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / "AGENTS.md"
st = load_skill_script("spec_touch_under_test", ROOT / ".github" / "scripts" / "spec_touch.py")

HOOKS = "src/kiro_crew/hooks.py"
SECURITY_SPEC = "docs/system-specs/modules/security.md"


def _run(monkeypatch, capsys, changed: list[str], body: str = "") -> tuple[int, list[str]]:
    monkeypatch.setenv("PR_BODY", body)
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(f"{p}\n" for p in changed)))
    code = st.main([str(AGENTS)])
    out = capsys.readouterr().out.splitlines()
    return code, [line for line in out if line.startswith("::warning::")]


def test_code_changed_without_its_spec_warns_once_and_passes(monkeypatch, capsys):
    code, warned = _run(monkeypatch, capsys, [HOOKS])
    assert code == 0
    assert len(warned) == 1, warned
    assert HOOKS in warned[0] and SECURITY_SPEC in warned[0]


@pytest.mark.parametrize(
    "changed",
    [
        pytest.param([HOOKS, SECURITY_SPEC], id="spec-changed-too"),
        pytest.param([SECURITY_SPEC, "test/test_hooks.py"], id="doc-and-test-only"),
    ],
)
def test_no_warning_when_the_spec_changed_or_no_owned_code_did(monkeypatch, capsys, changed):
    assert _run(monkeypatch, capsys, changed) == (0, [])


def test_a_reasoned_body_line_silences_it_and_a_bare_one_does_not(monkeypatch, capsys):
    body = "## Tests\r\n**Spec not affected:** only a log line changed\r\n"
    assert _run(monkeypatch, capsys, [HOOKS], body) == (0, [])
    code, warned = _run(monkeypatch, capsys, [HOOKS], "**Spec not affected:**\n")
    assert code == 0 and len(warned) == 1, warned

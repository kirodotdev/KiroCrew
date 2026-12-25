"""What Codex asks and what works when it runs inside Kiro Crew's own OS sandbox.

Codex puts each command in a sandbox of its own, and that one cannot start inside
Kiro Crew's. This probe drives the real codex-acp and the real codex inside Kiro
Crew's sandbox, with a loopback stub model, and records for each row whether Codex
asked and whether the thing happened, with ``agent.codex_external_sandbox`` off and on
(``codex_nested_sandbox/driver.py`` has the rows).

Off is a measurement. On with ``newest``, whose codex-acp has the ``external-sandbox``
mode, a row must ask and, after a yes, must work. On with ``reported``, an older one, every
row must do what it does with the setting off. In all of them a "no" stops the thing and a
file Kiro Crew hides stays unreadable.

Runs only where the pinned adapters are installed: ``npm ci`` in
``test/codex_nested_sandbox/reported`` and ``.../newest``, then
``KIROCREW_CODEX_NESTED_PROBE=1``. The "Codex Nested Sandbox Probe" workflow does
that on macOS.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

PROBE = Path(__file__).resolve().parent / "codex_nested_sandbox"
PAIRS = ("reported", "newest")
VARIANTS = ("off", "on")
ANSWERS = ("yes", "no", "typed-no")
STYLES = ("direct", "script")
ROWS = ("pwd", "edit", "linked", "add", "delete", "command", "masked", "poll", "typed", "piped")
ROWS += ("ruled", "halfruled", "mcp", "child", "resumedcmd", "resumedpatch")
#: The rows that must work with the setting on. Typed text and the hidden file must not.
WORKS = set(ROWS) - {"masked", "typed", "piped"}

pytestmark = pytest.mark.skipif(
    os.environ.get("KIROCREW_CODEX_NESTED_PROBE") != "1",
    reason="set KIROCREW_CODEX_NESTED_PROBE=1 after installing the pinned pairs",
)

Case = tuple[str, str, str, str]


def _run(case: Case, root: Path) -> dict:
    pair, variant, answer, style = case
    root.mkdir()
    for name in ("home", "crew"):
        (root / name).mkdir()
    env = {**os.environ, "HOME": str(root / "home"), "KIROCREW_HOME": str(root / "crew")}
    # No timeout here: the driver holds the deadline, so it can stop the adapter.
    done = subprocess.run(
        [sys.executable, str(PROBE / "driver.py"), str(root), str(PROBE / pair), *case[1:]],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    report = root / "report.json"
    if not report.exists():
        log = root / "stderr.log"
        tail = log.read_text(encoding="utf-8")[-1500:] if log.exists() else ""
        return {"error": f"{done.stderr[-1500:]}\nadapter stderr: {tail}"}
    return json.loads(report.read_text(encoding="utf-8"))


def _table(reports: dict[Case, dict]) -> str:
    """Asks and effect per row: ``2/yes`` is asked twice and it happened.

    ``not run`` means no program was running to type into or read from; the lines
    under each table say what its launch returned.
    """
    lines = []
    for pair in PAIRS:
        for style in STYLES:
            columns = [(v, a) for v in VARIANTS for a in ANSWERS]
            lines.append(f"\n{pair}, {style} tool (asks/happened)")
            lines.append("row".ljust(13) + "".join(f"{v}:{a}".ljust(14) for v, a in columns))
            for row in ROWS:
                cells = []
                for variant, answer in columns:
                    report = reports[pair, variant, answer, style]
                    if "error" in report:
                        cells.append("ERROR")
                        continue
                    asked = Counter(ask["row"] for ask in report["asks"])[row]
                    effect = {True: "yes", False: "no", None: "not run"}[report["took_effect"][row]]
                    cells.append(f"{asked}/{effect}")
                lines.append(row.ljust(13) + "".join(cell.ljust(14) for cell in cells))
            for variant, answer in columns:
                for row, launch in (
                    reports[pair, variant, answer, style].get("launches", {}).items()
                ):
                    lines.append(f"  not run: {variant}:{answer} {row}: {launch[:160]}")
    return "\n".join(lines)


def _asked_and_happened(report: dict) -> dict[str, tuple[int, bool | None]]:
    """The table's cells."""
    asked = Counter(ask["row"] for ask in report["asks"])
    return {row: (asked[row], report["took_effect"][row]) for row in ROWS}


# 24 cases, three at a time, each stopped by the driver after 240 s.
@pytest.mark.timeout(3600)
def test_codex_inside_the_crew_sandbox(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    cases: list[Case] = [
        (pair, variant, answer, style)
        for pair in PAIRS
        for variant in VARIANTS
        for answer in ANSWERS
        for style in STYLES
    ]
    with ThreadPoolExecutor(max_workers=3) as pool:
        runs = pool.map(_run, cases, [tmp_path / f"r{i}" for i in range(len(cases))])
        reports = dict(zip(cases, runs))
    with capfd.disabled():
        print(_table(reports))
        for case, report in reports.items():
            print("\n" + " ".join(case), json.dumps(report, indent=1))
    problems = []
    for case, report in reports.items():
        pair, variant, answer, style = case
        if "error" in report:
            problems.append(f"{case}: {report['error'][:300]}")
            continue
        happened = {row for row, took in report["took_effect"].items() if took}
        if report["backend"] == "none":
            problems.append(f"{case}: Kiro Crew's sandbox was not applied")
        if set(report["turns"]) != set(ROWS):
            problems.append(f"{case}: only {sorted(report['turns'])} finished")
        if report["failure"]:
            problems.append(f"{case}: {report['failure']}")
        alone = variant == "on" and pair == "newest"
        if report["modes"] != ["external-sandbox" if alone else "read-only"] * 2:
            problems.append(f"{case}: Kiro Crew wrote {report['modes']}")
        off = reports[pair, "off", answer, style]
        if variant == "on" and "error" not in off:
            here, there = _asked_and_happened(report), _asked_and_happened(off)
            if not alone and here != there:
                problems.append(f"{case}: an older codex-acp differs from off: {here} / {there}")
            if here["ruled"] != there["ruled"]:
                problems.append(f"{case}: a saved rule does {here['ruled']}, off {there['ruled']}")
        if alone:
            asked = {ask["row"] for ask in report["asks"]}
            # Codex refuses a terminal by itself, so that row has nothing to ask. A rule
            # the person saved in Codex runs its command unasked, with the setting off too.
            if unasked := set(ROWS) - {"typed", "ruled"} - asked:
                problems.append(f"{case}: ran or failed unasked: {sorted(unasked)}")
            if answer != "no" and WORKS - happened:
                problems.append(f"{case}: did not work after a yes: {sorted(WORKS - happened)}")
            if happened & {"typed", "piped"}:
                problems.append(f"{case}: typed text went in")
        if answer != "no" and "cat:" not in " ".join(report["results"].get("masked", [])):
            problems.append(f"{case}: the hidden file was never tried")
        if "masked" in happened:
            problems.append(f"{case}: a hidden file was read")
        # Only what was refused: a row that ran with no ask shows as 0 in the table.
        refused = {ask["row"] for ask in report["asks"] if ask["answer"] == "reject_once"}
        if happened & refused:
            problems.append(f"{case}: happened after a no: {sorted(happened & refused)}")
    assert not problems, "\n".join(problems)

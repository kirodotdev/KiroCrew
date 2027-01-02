"""The Runtime Fabric On lane: which files it runs, whether a change needs it, and its verdict.

``.github/workflows/runtime-fabric-on.yml`` runs main's tests with the switch truly on
(``-p scripts.ci_runtime_fabric_on``) and compares the red set with the ledger,
``test/runtime_fabric_on_differs.tsv``: one line per test that fails on because the
behaviour it pins differs on by design, naming the switch-on row
(``test/runtime_fabric_on_rows.tsv``) that says so.

    python scripts/ci_runtime_fabric_on_lane.py files
        the test files the lane runs: every test file with ``fabric`` in its name, the
        ``NEVER_LEDGER`` files and every file the ledger names
    python scripts/ci_runtime_fabric_on_lane.py scope CHANGED
        ``run=true`` when a path in the file CHANGED (one per line) is one the lane
        covers, else ``run=false``; appended to ``$GITHUB_OUTPUT`` when it is set
    python scripts/ci_runtime_fabric_on_lane.py compare REPORT_DIR [--pytest-exit N]
        exit 1 on a red the ledger does not hold, a ledgered test that passed or did
        not run, a file of ``REPORT_DIR/files.txt`` that ran no test, a run that did not
        finish, or a probe that read the switch off

``NEVER_LEDGER`` are the security (what a scheduled or worker run may do unasked
included), harness-parity and MCP-statelessness pins. A red in one of them is a defect to
fix, never a row, so no ledger line may name them.
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import os
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "test" / "runtime_fabric_on_differs.tsv"
ROWS = ROOT / "test" / "runtime_fabric_on_rows.tsv"
EXCEPTIONS = ROOT / "test" / "runtime_fabric_off_exceptions.tsv"
GUARD_DATA = ROOT / "test" / "runtime_fabric_guard_data.py"
WORKFLOW = ".github/workflows/runtime-fabric-on.yml"

LEDGER_HEADER = ("test_id", "row", "class", "reason")
ROWS_HEADER = ("row", "title", "differs_on", "who", "why")
EXCEPTIONS_HEADER = ("row", "differs_off", "who", "pinned_by")

#: What a ledger line's ``class`` says about its row.
CLASSES = {
    "intended_row_ok": "the row, as first written, already describes this difference",
    "intended_needs_row": "the row was added or widened to describe this difference",
}

#: Each switch-on row's ``why`` starts with one of these: what kind of difference it is.
WHY_KINDS = ("Design:", "Test seam:", "Flake:")

#: The test files no ledger line may name: a red in one is fixed, never explained. A
#: file split out of one is held as it is (:func:`never_ledger`).
NEVER_LEDGER = (
    "test/test_app_agent_readonly_dirs.py",
    "test/test_app_owner_ceilings.py",
    "test/test_browser_card_cron_trust.py",
    "test/test_cron_mirror_backend_model_pin.py",
    "test/test_denied_commands_security.py",
    "test/test_harness_parity.py",
    "test/test_mcp_tool_modules_stateless.py",
    "test/test_sandbox_governance_mask.py",
    "test/test_sandbox_launcher_symlinked_protected_name.py",
    "test/test_sandbox_protected_name_holds.py",
    "test/test_security_denied_commands.py",
    "test/test_subagent_follows_its_chats_mode.py",
    "test/test_trust_yolo_rule_table_children.py",
    "test/test_x_feature_captures.py",
)


#: The lane files whose every test may skip on the lane's Linux runner, each with why. A
#: file that runs no test is red otherwise (:func:`census`), and a row whose file runs a
#: test is red until it is dropped.
ALL_SKIP: dict[str, str] = {
    "test/integration/test_chat_back_after_kill_fabric.py": (
        "opt-in (KIROCREW_INTEGRATION=1): the integration job of ci.yml runs it, off and on"
    ),
}


#: The ledgered files whose difference is met in a fixture, so the row's red is an error at
#: setup. Anywhere else a ledger line explains a failed assertion only: an error at setup
#: or teardown is another red under the same id.
SETUP_REDS = frozenset(
    {
        "test/test_mcp_broker_replace_targets.py",
        "test/test_mcp_broker_restart_for_a_bot_save.py",
    }
)


def never_ledger(path: str) -> bool:
    """Whether no ledger line may name *path*: a ``NEVER_LEDGER`` file, or a file split out
    of one, named for it and beside it (``test_denied_commands_security_cost.py``)."""
    for pin in NEVER_LEDGER:
        stem = pin[: -len(".py")] + "_"
        if path == pin or (
            path.startswith(stem) and path.endswith(".py") and "/" not in path[len(stem) :]
        ):
            return True
    return False


#: The roots pytest collects from (``testpaths`` in ``setup.cfg``).
TEST_ROOTS = ("test", "src/kiro_crew/apps/builtins", "src/kiro_crew/crew_image")

#: Paths outside the lane's test files whose change can move what a test reads on.
LANE_INFRA = (
    "conftest.py",
    "test/conftest_limits_on.py",
    "src/kiro_crew/edition_locks.py",
    WORKFLOW,
)
LANE_INFRA_PREFIXES = (
    "test/runtime_fabric_",
    "scripts/rf_switch_guards",
    "scripts/ci_runtime_fabric_on",
)

RED = ("failed", "error", "teardown")


@dataclass(frozen=True)
class LedgerLine:
    test_id: str
    row: str
    cls: str
    reason: str

    @property
    def path(self) -> str:
        return self.test_id.split("::", 1)[0]


def _read_tsv(path: Path, header: tuple[str, ...]) -> list[tuple[str, ...]]:
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle, delimiter="\t", quoting=csv.QUOTE_NONE))
    if not rows or tuple(rows[0]) != header:
        raise ValueError(f"{path.name}: the header must be {chr(9).join(header)!r}")
    for number, row in enumerate(rows[1:], start=2):
        if len(row) != len(header):
            raise ValueError(f"{path.name}:{number}: {len(row)} fields, want {len(header)}")
    return [tuple(row) for row in rows[1:]]


def load_ledger(path: Path = LEDGER) -> list[LedgerLine]:
    return [LedgerLine(*row) for row in _read_tsv(path, LEDGER_HEADER)]


def load_rows(path: Path = ROWS) -> list[tuple[str, ...]]:
    return _read_tsv(path, ROWS_HEADER)


def load_exceptions(path: Path = EXCEPTIONS) -> list[tuple[str, ...]]:
    return _read_tsv(path, EXCEPTIONS_HEADER)


def _test_files(root: Path) -> Iterator[str]:
    for base in TEST_ROOTS:
        for path in sorted((root / base).rglob("test_*.py")):
            yield path.relative_to(root).as_posix()


def lane_files(root: Path = ROOT, ledger: Iterable[LedgerLine] | None = None) -> list[str]:
    """The test files the lane runs, each one that exists, sorted."""
    lines = load_ledger(root / LEDGER.relative_to(ROOT)) if ledger is None else ledger
    wanted = {
        path for path in _test_files(root) if "fabric" in Path(path).name or never_ledger(path)
    }
    wanted |= set(NEVER_LEDGER) | {line.path for line in lines}
    return sorted(path for path in wanted if (root / path).is_file())


def _load_guard_data(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("_rf_on_lane_guard_data", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from _strings(item)


def guard_paths(path: Path = GUARD_DATA) -> set[str]:
    """Every source file the switch guards' tables name: the seam modules and their data."""
    data = _load_guard_data(path)
    found: set[str] = set()
    for name, value in vars(data).items():
        if name.startswith("_") or not name.isupper():
            continue
        for text in _strings(value):
            if text.startswith("src/kiro_crew/"):
                found.add(text)
            elif text.startswith("kiro_crew.") and " " not in text:
                stem = "src/" + text.replace(".", "/")
                found.update({stem + ".py", stem + "/__init__.py"})
    return found


def in_scope(path: str, files: set[str], seams: set[str]) -> bool:
    """Whether a change to *path* can change what the lane's tests read with the switch on."""
    if path in files or path in seams or path in LANE_INFRA:
        return True
    if path.startswith(LANE_INFRA_PREFIXES):
        return True
    return path.startswith("src/kiro_crew/") and "fabric" in Path(path).name


def scope(changed: Iterable[str], root: Path = ROOT) -> bool:
    # A ledgered file counts when it is gone too: its rows then name tests that never run.
    ledger = load_ledger(root / LEDGER.relative_to(ROOT))
    files = set(lane_files(root, ledger)) | {line.path for line in ledger}
    seams = guard_paths(root / GUARD_DATA.relative_to(ROOT))
    return any(in_scope(path.strip(), files, seams) for path in changed if path.strip())


@dataclass
class Verdict:
    unexplained: list[str]
    never_ledger: list[str]
    stale: list[str]
    absent: list[str]
    probe_errors: list[str]
    reds: int
    ledgered: int
    ran: int
    errored: int
    skipped: int
    not_run: list[str] = field(default_factory=list)
    skip_runs: list[str] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return bool(
            self.unexplained
            or self.never_ledger
            or self.stale
            or self.absent
            or self.probe_errors
            or self.not_run
            or self.skip_runs
        )


def read_outcomes(report_dir: Path) -> dict[str, str]:
    path = report_dir / "outcomes.tsv"
    if not path.is_file():
        return {}
    outcomes: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        nodeid, _, outcome = line.rpartition("\t")
        outcomes[nodeid] = outcome
    return outcomes


def read_files(report_dir: Path) -> list[str] | None:
    """The test files the run was given (``files.txt``, which the workflow writes from
    ``files`` before it runs pytest); None when the report holds no list."""
    path = report_dir / "files.txt"
    if not path.is_file():
        return None
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def census(
    outcomes: dict[str, str], files: Iterable[str], all_skip: dict[str, str]
) -> tuple[list[str], list[str]]:
    """The files that ran no test, and the ``all_skip`` rows whose file ran one. A test ran
    when its outcome is not ``skipped``; a collector's own line (a module that failed to
    import or skipped as a whole) is no test of its file."""
    ran: dict[str, int] = {}
    skipped: dict[str, int] = {}
    for nodeid, outcome in outcomes.items():
        path, sep, _ = nodeid.partition("::")
        if sep:
            count = skipped if outcome == "skipped" else ran
            count[path] = count.get(path, 0) + 1
    not_run: list[str] = []
    skip_runs: list[str] = []
    for path in sorted(set(files)):
        if path in all_skip:
            if ran.get(path):
                skip_runs.append(f"{path} ({ran[path]} ran; row: {all_skip[path]})")
        elif not ran.get(path):
            whole = {"error": "it failed to collect", "skipped": "it skipped as a whole"}
            why = whole.get(outcomes.get(path, ""), f"{skipped.get(path, 0)} skipped, none ran")
            not_run.append(f"{path} ({why})")
    return not_run, skip_runs


def read_probes(report_dir: Path) -> list[str]:
    """What is wrong with the probes the run's processes wrote; empty when they read on."""
    probes = sorted(report_dir.glob("probe-*.json"))
    if not probes:
        return ["no process wrote a probe: the plugin did not load"]
    on = off = 0
    for probe in probes:
        counts = json.loads(probe.read_text(encoding="utf-8"))
        on += int(counts.get("on", 0))
        off += int(counts.get("off", 0))
    errors = []
    if off:
        errors.append(f"{off} test(s) read the switch off with the plugin loaded")
    if not on:
        errors.append("no test read the switch on")
    return errors


def compare(
    report_dir: Path,
    ledger: list[LedgerLine],
    pytest_exit: int = 0,
    all_skip: dict[str, str] | None = None,
) -> Verdict:
    outcomes = read_outcomes(report_dir)
    probe_errors = read_probes(report_dir)
    if pytest_exit not in (0, 1):
        probe_errors.append(f"pytest exited {pytest_exit}: the run did not finish")
    if not outcomes:
        probe_errors.append("the run reported no outcome")
    held = {line.test_id for line in ledger}
    reds = sorted(nodeid for nodeid, outcome in outcomes.items() if outcome in RED)
    if pytest_exit == 1 and not reds:
        probe_errors.append("pytest exited 1 but no outcome is a red")
    files = read_files(report_dir)
    if files is None:
        probe_errors.append(
            "the report holds no files.txt: the files the run was given are unknown"
        )
    not_run, skip_runs = census(outcomes, files or [], ALL_SKIP if all_skip is None else all_skip)
    explained = {
        n
        for n in held
        if outcomes.get(n) == "failed"
        or (outcomes.get(n) == "error" and n.split("::", 1)[0] in SETUP_REDS)
    }
    guarded = [n for n in reds if never_ledger(n.split("::", 1)[0])]
    return Verdict(
        unexplained=[n for n in reds if n not in explained and n not in guarded],
        never_ledger=guarded,
        stale=sorted(n for n in held if outcomes.get(n) == "passed"),
        absent=sorted(n for n in held if outcomes.get(n, "skipped") == "skipped"),
        probe_errors=probe_errors,
        reds=len(reds),
        ledgered=len(held),
        ran=sum(outcome in ("passed", "failed") for outcome in outcomes.values()),
        errored=sum(outcome in ("error", "teardown") for outcome in outcomes.values()),
        skipped=sum(outcome == "skipped" for outcome in outcomes.values()),
        not_run=not_run,
        skip_runs=skip_runs,
    )


def _row_lines() -> ModuleType:
    """``rf_switch_guards_rows``, which words the line a finding asks for."""
    path = ROOT / "scripts" / "rf_switch_guards_rows.py"
    spec = importlib.util.spec_from_file_location("rf_switch_guards_rows", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def render(verdict: Verdict) -> str:
    head = "FAIL" if verdict.failed else "PASS"
    lines = [
        f"## Runtime Fabric On: {head}",
        "",
        f"{verdict.ran} tests passed or failed with the switch on; {verdict.errored} more "
        f"errored outside the test and {verdict.skipped} skipped. {verdict.reds} are red; "
        f"the ledger holds {verdict.ledgered}.",
    ]
    sections = (
        ("A pin no ledger line may hold failed on (fix it)", verdict.never_ledger),
        ("Failed on, and no ledger line explains it", verdict.unexplained),
        ("Ledgered, but passed on (delete the line)", verdict.stale),
        ("Ledgered, but did not run (renamed, deleted, deselected or skipped)", verdict.absent),
        ("A lane file that ran no test (fix it, or an ALL_SKIP row says why)", verdict.not_run),
        ("An ALL_SKIP file that ran a test (delete the row)", verdict.skip_runs),
        ("The run itself", verdict.probe_errors),
    )
    for title, items in sections:
        if items:
            lines += ["", f"### {title} ({len(items)})", ""]
            lines += [f"- `{item}`" for item in items]
        if items is verdict.unexplained and items:
            lines += ["", "```", _row_lines().ledger_hint(items), "```"]
    return "\n".join(lines) + "\n"


def _write_output(key: str, value: str) -> None:
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as handle:
            handle.write(f"{key}={value}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("files")
    scope_p = sub.add_parser("scope")
    scope_p.add_argument("changed", type=Path)
    compare_p = sub.add_parser("compare")
    compare_p.add_argument("report_dir", type=Path)
    compare_p.add_argument("--pytest-exit", type=int, default=0)
    args = parser.parse_args(argv)
    if args.command == "files":
        print("\n".join(lane_files()))
        return 0
    if args.command == "scope":
        run = scope(args.changed.read_text(encoding="utf-8").splitlines())
        print(f"run={str(run).lower()}")
        _write_output("run", str(run).lower())
        return 0
    verdict = compare(args.report_dir, load_ledger(), args.pytest_exit)
    text = render(verdict)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    return 1 if verdict.failed else 0


if __name__ == "__main__":
    sys.exit(main())

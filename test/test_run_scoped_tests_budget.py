"""The local gate's budget: which selected tests run here, in what order, and what is left.

``scripts/run_scoped_tests_budget.py`` orders a selection by how likely each test is to
fail and keeps what fits a CPU budget. ``scripts/run_scoped_tests.py`` feeds it the ties
between changed files and tests, and ``scripts/local_gate_failures.py`` writes the failure
history it reads.
"""

from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import local_gate_failures  # noqa: E402
import run_scoped_tests  # noqa: E402
import run_scoped_tests_budget as budget  # noqa: E402


@pytest.fixture
def records(tmp_path, monkeypatch):
    """Write the two data files; the real ones change with every refresh."""

    def write(seconds: dict[str, float], failures: dict[str, int] | None = None) -> None:
        weights, history = tmp_path / "weights.txt", tmp_path / "failures.txt"
        weights.write_text(
            "# header\n" + "".join(f"{n} {rel}\n" for rel, n in seconds.items()), encoding="utf-8"
        )
        history.write_text(
            "".join(f"{n} {rel}\n" for rel, n in (failures or {}).items()), encoding="utf-8"
        )
        monkeypatch.setattr(budget, "WEIGHTS_FILE", weights)
        monkeypatch.setattr(budget, "FAILURES_FILE", history)
        budget._numbers.cache_clear()

    yield write
    budget._numbers.cache_clear()


def _links(**ties: list[str]) -> dict[tuple[str, str], set[str]]:
    return {("src/a.py", kind): set(tests) for kind, tests in ties.items()}


def test_a_close_tie_runs_before_a_word_match_and_a_cheap_test_before_a_dear_one(records) -> None:
    records({"named": 10, "worded": 10, "cheap": 1, "dear": 100})
    chosen = budget.choose(
        "backend",
        ["dear", "worded", "named", "cheap"],
        _links(name=["named", "cheap", "dear"], word=["worded"]),
        60,
    )
    assert chosen.run == ["cheap", "named", "worded", "dear"]
    assert chosen.left == []


def test_a_tie_shared_by_many_tests_is_worth_less(records) -> None:
    crowd = [f"crowd{i}" for i in range(40)]
    records(dict.fromkeys(["only", *crowd], 1.0))
    links = {("src/a.py", "path"): set(crowd), ("src/b.py", "path"): {"only"}}
    assert budget.choose("backend", [*crowd, "only"], links, 60).run[0] == "only"


def test_what_does_not_fit_is_left_and_a_later_cheaper_test_still_runs(records) -> None:
    records({"big": 50, "small": 5}, {"big": 100})
    chosen = budget.choose("backend", ["big", "small"], _links(word=["small"]), 0.5)
    assert (chosen.run, chosen.left) == (["small"], ["big"])
    assert "1 left to CI" in chosen.note()


def test_an_edited_test_goes_first_and_is_named_when_it_does_not_fit(records) -> None:
    records({"edited": 20, "tied": 1, "huge": 5000})
    chosen = budget.choose(
        "backend", ["tied", "edited", "huge"], _links(name=["tied"]), 1, edited=["edited", "huge"]
    )
    assert chosen.run == ["edited", "tied"]
    assert chosen.edited_left == ["huge"]
    note = run_scoped_tests.edited_left_note(chosen)
    assert note and "huge" in note and "NOT run here" in note


def test_a_recent_failure_raises_a_test_the_diff_barely_touches(records) -> None:
    records({"flaky": 5, "tied": 5}, {"flaky": 9})
    assert budget.choose("backend", ["tied", "flaky"], _links(word=["tied"]), 60).run[0] == "flaky"


def test_every_worker_pays_to_collect_every_file(records) -> None:
    """A thousand near-free tests are not free: each xdist worker imports all of them."""
    records(dict.fromkeys(map(str, range(1000)), 0.01))
    few = budget.choose("backend", list(map(str, range(1000))), {}, 1, workers=2)
    many = budget.choose("backend", list(map(str, range(1000))), {}, 1, workers=12)
    assert len(few.run) > 3 * len(many.run) > 0


def test_no_limit_keeps_the_given_order_and_everything(records) -> None:
    records({"b": 9000, "a": 1})
    chosen = budget.choose("backend", ["b", "a"], {}, budget.budget_minutes("0"))
    assert (chosen.run, chosen.left) == (["b", "a"], [])


def test_missing_records_cost_order_never_a_test(tmp_path, monkeypatch) -> None:
    for name in ("WEIGHTS_FILE", "FAILURES_FILE"):
        monkeypatch.setattr(budget, name, tmp_path / "absent.txt")
    budget._numbers.cache_clear()
    assert budget.choose("backend", ["x", "y"], {}, 5).run == ["x", "y"]
    budget._numbers.cache_clear()


def test_the_budget_comes_from_the_option_then_the_environment_then_the_default(
    monkeypatch,
) -> None:
    monkeypatch.delenv(budget.BUDGET_ENV, raising=False)
    assert budget.budget_minutes() == budget.DEFAULT_MINUTES
    monkeypatch.setenv(budget.BUDGET_ENV, "7")
    assert budget.budget_minutes() == 7
    assert budget.budget_minutes("3.5") == 3.5
    assert budget.budget_minutes("0") == float("inf")


@pytest.mark.parametrize("bad", ["ten", "-1", "nan", "inf"])
def test_a_budget_that_is_no_number_of_minutes_is_an_error(bad) -> None:
    with pytest.raises(ValueError, match="CPU minutes"):
        budget.budget_minutes(bad)


@pytest.mark.parametrize(
    ("frontend_only", "needs", "expected"),
    [
        (False, {"backend": 1e6, "frontend": 1e6}, {"backend": 15, "frontend": 5}),
        (True, {"backend": 1e6, "frontend": 1e6}, {"backend": 5, "frontend": 15}),
        (False, {"backend": 1e6, "frontend": 60}, {"backend": 19, "frontend": 5}),
        (False, {"backend": 120, "frontend": 1e6}, {"backend": 2, "frontend": 18}),
    ],
)
def test_two_surfaces_share_one_budget(frontend_only, needs, expected) -> None:
    shares = budget.split_minutes(20, frontend_only=frontend_only, seconds=needs)
    assert shares == pytest.approx(expected)


@pytest.mark.parametrize("minutes", [20, 60])
def test_a_surface_that_fits_the_budget_runs_whole_after_the_split(records, minutes) -> None:
    """The share is ``20 - (20 - need)``, which can be a rounding step below ``need``."""
    dropped = []
    for tenths in range(1, 2000):
        records({"test/test_a.py": tenths / 10})
        need = sum(budget.seconds_of("backend", ["test/test_a.py"], 10).values())
        shares = budget.split_minutes(
            minutes, frontend_only=False, seconds={"backend": need, "frontend": 1e6}
        )
        choice = budget.choose(
            "backend",
            ["test/test_a.py"],
            {},
            shares["backend"],
            workers=10,
            edited=["test/test_a.py"],
        )
        dropped += choice.left
    assert dropped == []


def test_a_file_that_is_not_utf8_costs_order_not_the_run(records) -> None:
    records({"test/test_a.py": 5})
    with budget.WEIGHTS_FILE.open("ab") as handle:
        handle.write(b"7 test/test_\xe9.py\n")
    assert budget.seconds_of("backend", ["test/test_a.py"], 0) == {"test/test_a.py": 5.0}


def _tree(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def test_each_way_a_backend_test_reaches_a_module_is_its_own_tie(tmp_path) -> None:
    tests = {
        "test/test_ledger_rows.py": "",
        "test/test_dotted.py": "import kiro_crew.money.ledger\n",
        "test/test_package_import.py": "from kiro_crew.money import (\n    cash,\n    ledger,\n)\n",
        "test/test_word.py": "# the ledger is elsewhere\n",
        "test/test_other.py": "ledgers = 1\n",
    }
    _tree(tmp_path, tests)
    path = "src/kiro_crew/money/ledger.py"
    links = run_scoped_tests.links_to("backend", [path], list(tests), tmp_path)
    assert links[path, "name"] == {"test/test_ledger_rows.py"}
    assert links[path, "path"] == {"test/test_dotted.py", "test/test_package_import.py"}
    assert "test/test_word.py" in links[path, "word"]
    assert not any("test/test_other.py" in tied for tied in links.values())


def test_a_test_that_uses_a_moved_name_through_its_old_module_has_a_tie(tmp_path) -> None:
    """Without one these had no weight, so the budget cut them first on every diff."""
    path = "src/kiro_crew/money/ledger.py"
    old = "src/kiro_crew/bank.py"
    tests = {"test/test_old.py": "from kiro_crew import bank\nassert bank.BALANCE\n"}
    source = {
        path: "BALANCE = 1\n",
        old: "from kiro_crew.money.ledger import BALANCE  # noqa: F401\n",
        "src/kiro_crew/money/__init__.py": "",
    }
    _tree(tmp_path, {**source, **tests})
    links = run_scoped_tests.links_to("backend", [path], list(tests), tmp_path)
    assert links[old, "facade"] == set(tests)
    assert "facade" in budget.LINK_WEIGHTS


_WEBSITE = {
    "website/src/components/Money.tsx": "export const Money = 1\n",
    "website/src/pages/Bank.tsx": "import { Money } from '../components/Money'\n",
    "website/src/pages/Town.tsx": "import { Bank } from './Bank'\n",
    "website/src/test/direct.test.tsx": "import { Money } from '@/components/Money'\n",
    "website/src/test/viaPage.test.tsx": "import { Bank } from '../pages/Bank'\n",
    "website/src/test/tooFar.test.tsx": "import { Town } from '../pages/Town'\n",
}


def test_a_spec_that_imports_a_changed_component_is_related(tmp_path) -> None:
    """An import names no extension, so looking for ``Money.tsx`` never found these."""
    _tree(tmp_path, _WEBSITE)
    targets, verdict = run_scoped_tests.related_targets(
        "frontend", ["website/src/components/Money.tsx"], tmp_path
    )
    assert targets == ["src/test/direct.test.tsx", "src/test/viaPage.test.tsx"]
    assert "2 importing a changed module" in verdict


def test_a_direct_import_is_a_closer_tie_than_one_step_away(tmp_path) -> None:
    _tree(tmp_path, _WEBSITE)
    path = "website/src/components/Money.tsx"
    targets = ["src/test/direct.test.tsx", "src/test/viaPage.test.tsx"]
    links = run_scoped_tests.links_to("frontend", [path], targets, tmp_path)
    assert links[path, "import"] == {"src/test/direct.test.tsx"}
    assert links[path, "indirect"] == {"src/test/viaPage.test.tsx"}


def test_the_plan_cuts_at_the_budget_and_says_so(monkeypatch, records) -> None:
    records(dict.fromkeys(("test/test_a.py", "test/test_b.py"), 40.0))
    monkeypatch.setattr(run_scoped_tests, "resolve_base", lambda base: base)
    monkeypatch.setattr(run_scoped_tests, "changed_files", lambda _base: ["src/kiro_crew/x.py"])
    monkeypatch.setattr(
        run_scoped_tests, "related_targets", lambda *_a: (["test/test_a.py", "test/test_b.py"], "v")
    )
    monkeypatch.setattr(
        run_scoped_tests, "links_to", lambda *_a: {("x", "name"): {"test/test_b.py"}}
    )
    targets, verdict = run_scoped_tests.plan("backend", "base", minutes=1)
    assert targets == ["test/test_b.py"]
    assert "1 left to CI" in verdict


def test_a_past_failure_joins_the_pre_push_tier_while_its_file_exists(monkeypatch, records) -> None:
    here = "test/test_run_scoped_tests_budget.py"
    records({}, {here: 3, "test/test_renamed_away.py": 8})
    monkeypatch.setattr(run_scoped_tests, "tree_scan_targets", lambda: [])
    tier, _note = run_scoped_tests.tree_scan_tier(["src/kiro_crew/x.py"], [])
    assert tier == [here]
    assert run_scoped_tests.tree_scan_tier(["website/src/App.tsx"], [])[0] == []


def test_the_checked_in_history_is_readable_and_covers_both_surfaces() -> None:
    budget._numbers.cache_clear()
    for surface, keep in local_gate_failures.KEEP.items():
        # Fewer tests than that can fail in a quiet week.
        assert 0 < len(budget.past_failures(surface)) <= keep


def test_the_ledger_counts_heads_and_drops_what_the_diff_did_not_cause(tmp_path) -> None:
    def row(run: int, head: str, file: str, **more: object) -> dict[str, object]:
        return {"kind": "failure", "run": run, "head": head, "file": file, **more}

    rows = [
        row(1, "h1", "test/test_a.py"),
        row(2, "h1", "test/test_a.py"),
        row(3, "h2", "test/test_a.py"),
        row(4, "h3", "test/test_b.py", main_red=True),
        row(5, "h3", "test/test_b.py", rerun_green=True),
        *(row(6, "h4", f"test/test_many{i}.py") for i in range(local_gate_failures.MANY + 1)),
        {"kind": "run", "run": 7},
    ]
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    assert local_gate_failures.backend_failures(ledger) == {"test/test_a.py": 2}


def test_failing_specs_are_read_from_a_coloured_vitest_log() -> None:
    log = (
        "\x1b[31m FAIL \x1b[39m src/test/a.test.tsx > shows it\n"
        " FAIL  src/test/a.test.tsx > hides it\n PASS  src/test/b.test.tsx\n"
    )
    assert local_gate_failures.failed_specs(log) == {"website/src/test/a.test.tsx"}


def test_only_the_diffs_own_red_frontend_test_jobs_are_read(tmp_path) -> None:
    census = tmp_path / "red-jobs.csv"
    census.write_text(
        "run_id,job_id,workflow,job,event,head_sha,pr,cause,evidence\n"
        "1,11,CI,Frontend Tests (2),pull_request,h1,,diff,x\n"
        "1,12,CI,Frontend Tests (3),pull_request,h1,,infrastructure,x\n"
        "1,13,CI,Backend Tests (3),pull_request,h1,,diff,x\n"
        "1,14,CI,Frontend Tests (1),push,h2,,diff,x\n",
        encoding="utf-8",
    )
    assert local_gate_failures.red_frontend_jobs(census) == {"11": "h1"}


def test_the_history_file_round_trips_through_the_reader(tmp_path, monkeypatch) -> None:
    counts = {
        "backend": collections.Counter({"test/test_a.py": 2, "test/test_b.py": 5}),
        "frontend": collections.Counter({"website/src/test/a.test.tsx": 3}),
    }
    path = tmp_path / "failures.txt"
    path.write_text(local_gate_failures.render(counts), encoding="utf-8")
    monkeypatch.setattr(budget, "FAILURES_FILE", path)
    budget._numbers.cache_clear()
    assert list(budget.past_failures("backend").items()) == [
        ("test/test_b.py", 5.0),
        ("test/test_a.py", 2.0),
    ]
    assert budget.past_failures("frontend") == {"src/test/a.test.tsx": 3.0}
    budget._numbers.cache_clear()


@pytest.mark.parametrize(
    "actions, cpus, expected", [("true", 4, 4), ("true", 64, 12), ("", 4, 2), ("", 48, 12)]
)
def test_a_ci_runner_uses_every_processor_and_a_shared_machine_a_third(
    monkeypatch, actions, cpus, expected
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", actions)
    monkeypatch.setattr(run_scoped_tests.os, "cpu_count", lambda: cpus)
    assert run_scoped_tests.local_gate_workers() == expected


@pytest.mark.parametrize(
    "usage, flags",
    [("  --allow-escape-sequences  print them\n", ("--allow-escape-sequences",)), ("", ())],
)
def test_the_log_read_asks_for_colour_codes_only_where_gh_knows_the_flag(
    monkeypatch, usage, flags
) -> None:
    monkeypatch.setattr(local_gate_failures, "_gh", lambda *_args: usage)
    local_gate_failures._log_flags.cache_clear()
    assert local_gate_failures._log_flags() == flags
    local_gate_failures._log_flags.cache_clear()

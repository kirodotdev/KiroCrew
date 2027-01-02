"""Tests for the change-scoped local gate (``scripts/local-gate.py``).

The gate runs the tests a diff is RELATED to, on both surfaces, and leaves the
full suite to CI. These tests pin the contracts that make it safe:

1. **No automatic full run**: no diff shape -- meta, both surfaces, evidence
   only, a large related set -- ever produces the full plan. Only ``--full``
   does, and it is for a human who asks.
2. **Fail closed, not open**: an unreadable diff or an untrustworthy selection
   raises ``GateCannotSee`` (exit 2, run nothing) instead of running everything.
3. **CI parity**: the bucket prefixes here are the SAME ones ci.yml's
   ``changes`` job uses, asserted against the workflow text so the two cannot
   drift apart silently.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from gate_checkout_helpers import gate_checkout, git

from kiro_crew.testing.wait import default_timeout

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO_ROOT / "scripts" / "local-gate.py"
_CI_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "ci.yml"


def _load_gate():
    spec = importlib.util.spec_from_file_location("local_gate", _SCRIPT)
    assert spec and spec.loader, "could not build an import spec for the gate"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def gate():
    return _load_gate()


@pytest.fixture(autouse=True)
def _a_host_like_any_other(gate, _floor_monkeypatch):
    """A plan under test must not depend on whether this host has Node or ran ``npm ci``,
    nor on the record of the suite this clone keeps, which it would look up on GitHub."""
    _floor_monkeypatch.setattr(gate, "record_folder", lambda: None)
    _floor_monkeypatch.setattr(gate, "frontend_install_problem", lambda: None)
    _floor_monkeypatch.setattr(
        importlib.import_module("run_scoped_tests"),
        "_node_launcher",
        lambda name: f"/usr/bin/{name}",
    )


def _args(**overrides):
    defaults = {
        "base": "origin/main",
        "dry_run": True,
        "full": False,
        "tree_scans": False,
        "no_record": False,
        "budget_minutes": "0",
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def test_script_exists(gate) -> None:
    assert _SCRIPT.is_file()


# classify(): the three-bucket rules


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("website/src/App.tsx", (True, False, False)),
        ("website/electron/main.js", (True, False, False)),
        (".github/workflows/ci.yml", (False, True, False)),
        ("scripts/local-gate.py", (False, True, False)),
        ("src/kiro_crew/gateway.py", (False, False, True)),
        ("test/test_gatewayd_diag.py", (False, False, True)),
        ("docs/README.md", (False, False, True)),  # catch-all: unrecognised = backend
        ("newtoplevel.cfg", (False, False, True)),
        ("websites/evil.py", (False, False, True)),  # prefix, not substring
        # Evidence media matches NO bucket -- mirrors ci.yml's
        # '!temp-screenshots/**' backend negation.
        ("temp-screenshots/feature/shot.png", (False, False, False)),
        ("temp-screenshotsx/evil.py", (False, False, True)),  # prefix, not substring
    ],
)
def test_classify_buckets(gate, path: str, expected) -> None:
    assert gate.classify([path]) == expected


def test_classify_evidence_does_not_flip_frontend_only(gate) -> None:
    """A screenshots+frontend diff stays frontend-only."""
    frontend, meta, backend = gate.classify(
        ["website/src/App.tsx", "temp-screenshots/feature/shot.png"]
    )
    assert frontend and not meta and not backend


class _GitProc:
    """A finished git call; *raw* answers in bytes, as a ``-z`` read is captured."""

    def __init__(self, stdout: str = "", returncode: int = 0, *, raw: bool = False) -> None:
        self.returncode = returncode
        self.stdout: str | bytes = stdout.encode("utf-8") if raw else stdout
        self.stderr: str | bytes = b"" if raw else ""


_BASE_LOOKUPS = (["git", "merge-base"], ["git", "rev-parse"])


def test_changed_files_keeps_both_rename_endpoints(gate, monkeypatch) -> None:
    """Renaming a real file INTO temp-screenshots/ must not hide the old
    path's bucket: ``--no-renames`` splits a rename into delete + add (the
    same contract run_scoped_tests.py and CI's dorny/paths-filter apply).
    """

    def fake_run(argv, **_kwargs):
        if argv[:2] in _BASE_LOOKUPS:
            return _GitProc("abc123\n")
        assert "--no-renames" in argv, "neither git read may fold renames"
        if argv[:2] == ["git", "diff"]:
            return _GitProc("src/kiro_crew/gateway.py\0", raw=True)
        return _GitProc("D  src/kiro_crew/moved.py\0A  temp-screenshots/f/moved.png\0", raw=True)

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    paths = gate.changed_files("main")
    assert paths is not None
    assert "src/kiro_crew/moved.py" in paths
    assert "temp-screenshots/f/moved.png" in paths
    # And the classification consequence: the old backend path still counts.
    assert gate.classify(paths) == (False, False, True)


def test_changed_files_reads_non_ascii_frontend_paths_verbatim(gate, monkeypatch) -> None:
    """Git C-quotes a non-ASCII path in line output (``"website/src/f\\303\\251e.tsx"``)
    and prints it verbatim only under ``-z``. A quoted name misses the
    ``website/`` prefix, so a frontend-only diff would classify as backend.
    The fake answers each read the way git does, with or without ``-z``.
    """
    committed, untracked = "website/src/fée.tsx", "website/src/née.test.tsx"

    def c_quoted(path: str) -> str:
        escaped = "".join(
            ch if ch.isascii() else "".join(f"\\{byte:03o}" for byte in ch.encode()) for ch in path
        )
        return f'"{escaped}"'

    def fake_run(argv, **_kwargs):
        nul = "-z" in argv
        if argv[:2] in _BASE_LOOKUPS:
            return _GitProc("abc123\n")
        if argv[:2] == ["git", "diff"]:
            return _GitProc(f"{committed}\0" if nul else f"{c_quoted(committed)}\n", raw=nul)
        return _GitProc(f"?? {untracked}\0" if nul else f"?? {c_quoted(untracked)}\n", raw=nul)

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    paths = gate.changed_files("main")
    assert paths is not None
    assert sorted(paths) == sorted([committed, untracked])
    assert gate.classify(paths) == (True, False, False)


@pytest.mark.parametrize("base", ["", "   ", "--output=evil", "no-such-ref"])
def test_changed_files_refuses_a_base_that_is_not_a_commit(gate, monkeypatch, base: str) -> None:
    """An empty base would diff ``...HEAD`` (HEAD against itself) and report
    nothing changed; an option-shaped one would reach ``git diff`` as a flag.
    Either must be "cannot tell" (exit 2), and no diff may run."""
    diffs: list[list[str]] = []

    def fake_run(argv, **_kwargs):
        if argv[:2] in _BASE_LOOKUPS:
            return _GitProc("", returncode=1)
        diffs.append(argv)
        return _GitProc("")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    assert gate.changed_files(base) is None
    assert not [argv for argv in diffs if argv[:2] == ["git", "diff"]]


def test_classify_mixed_diff_sets_both_flags(gate) -> None:
    frontend, meta, backend = gate.classify(["website/src/App.tsx", "src/kiro_crew/gateway.py"])
    assert frontend and backend and not meta


def test_classify_windows_separators(gate) -> None:
    assert gate.classify(["website\\src\\App.tsx"]) == (True, False, False)


def test_classify_ignores_blank_lines(gate) -> None:
    assert gate.classify(["", "  "]) == (False, False, False)


# CI parity: the buckets MUST be the ones ci.yml uses


def test_bucket_prefixes_match_ci_changes_job(gate) -> None:
    """The bucket rules must be exactly ci.yml's — in BOTH directions.

    A one-directional substring pin would catch a local prefix missing from
    ci.yml but not a bucket CI adds (a new frontend tree, a path moved into
    meta): the local gate would misclassify it into the backend catch-all and
    report the wrong surface. Parse the workflow's ``filters:`` block and
    assert set equality, so any divergence — either direction — fails here.
    """
    import yaml

    workflow = yaml.safe_load(_CI_WORKFLOW.read_text(encoding="utf-8"))
    filter_step = next(
        step
        for step in workflow["jobs"]["changes"]["steps"]
        if "paths-filter" in str(step.get("uses", ""))
    )
    filters = yaml.safe_load(filter_step["with"]["filters"])

    def _prefixes(patterns: list[str]) -> set[str]:
        # ci.yml expresses buckets as '<prefix>**' globs; anything else in a
        # bucket the local gate mirrors would need new classify() logic, so
        # fail loudly rather than approximating.
        out = set()
        for pattern in patterns:
            assert pattern.endswith("**") and not pattern.startswith("!"), (
                f"ci.yml bucket pattern {pattern!r} is not a plain '<prefix>**' "
                "glob -- update scripts/local-gate.py classify() to match it, "
                "then update this parser"
            )
            out.add(pattern[:-2])
        return out

    assert set(gate._FRONTEND_PREFIXES) == _prefixes(filters["frontend"]), (
        "frontend bucket drifted between scripts/local-gate.py and ci.yml -- "
        "update _FRONTEND_PREFIXES and ci.yml together"
    )
    assert set(gate._META_PREFIXES) == _prefixes(filters["meta"]), (
        "meta bucket drifted between scripts/local-gate.py and ci.yml -- "
        "update _META_PREFIXES and ci.yml together"
    )
    # The backend bucket must stay the exact complement of the other two:
    # positive '**' plus a negation for every frontend/meta pattern. A bucket
    # added to frontend/meta without its matching backend negation would make
    # some paths land in TWO buckets, breaking "only_X means only X changed".
    positives = [p for p in filters["backend"] if not p.startswith("!")]
    negations = {p[1:] for p in filters["backend"] if p.startswith("!")}
    assert positives == ["**"], (
        "ci.yml's backend bucket is no longer a pure '**' catch-all -- "
        "scripts/local-gate.py classify() must be reworked to match"
    )
    ignored = {f"{prefix}**" for prefix in gate._IGNORED_PREFIXES}
    assert negations == set(filters["frontend"]) | set(filters["meta"]) | ignored, (
        "ci.yml's backend negations no longer mirror frontend+meta plus the "
        "ignored evidence prefixes -- re-derive the bucket rules in "
        "scripts/local-gate.py (_FRONTEND_PREFIXES / _META_PREFIXES / "
        "_IGNORED_PREFIXES)"
    )
    # classify() tests the ignored prefixes FIRST, so an entry overlapping a
    # real bucket would silently shadow it while the set-union above still
    # passed. Keep the carve-out disjoint from the buckets it is carved from.
    assert not (
        set(gate._IGNORED_PREFIXES) & (set(gate._FRONTEND_PREFIXES) | set(gate._META_PREFIXES))
    ), "_IGNORED_PREFIXES must not overlap the frontend/meta bucket prefixes"


def test_electron_filter_is_still_mirrored_from_ci(gate) -> None:
    """The cross-surface set the gate hands vitest (via
    ``run_scoped_tests.cross_surface_targets``) strips ``website/electron/``
    guards the same way ci.yml's frontend-test scope step does. That step is
    bash, so full structural parity isn't parseable — pin the observable
    contract instead: the frontend-test job still strips electron specs with
    ``grep -v '^electron/'`` after re-rooting to cwd=website. If this
    disappears, CI stopped partitioning electron from vitest specs and the
    local filter needs a fresh look."""
    workflow = _CI_WORKFLOW.read_text(encoding="utf-8")
    assert "frontend-test:" in workflow
    frontend_job = workflow.split("frontend-test:", 1)[1]
    # Bound the search to this job: cut at the next top-level job key.
    next_job = re.search(r"\n  [a-z][a-z0-9-]*:\n", frontend_job)
    if next_job:
        frontend_job = frontend_job[: next_job.start()]
    assert "grep -v '^electron/'" in frontend_job, (
        "ci.yml's frontend-test job no longer filters electron specs from the "
        "vitest hand-off -- re-examine the electron filtering in "
        "scripts/run_scoped_tests.py cross_surface_targets()"
    )


# build_plan(): never a full suite unless asked; fail closed on doubt


def _plan_labels(plan) -> list[str]:
    return [label for label, _cmd, _cwd in plan.commands]


def _is_full(plan) -> bool:
    return _plan_labels(plan) == ["backend (full)", "frontend (full)"]


def _related(monkeypatch, gate, table: dict[str, list[str]]) -> None:
    """Stub the selection so build_plan is tested on shape, not on repo content.

    Targets still pass through the real ``backend_argv`` / ``frontend_argv``
    and therefore the real ``validated_targets`` admission check.
    """

    def fake_related(surface, paths, root=None):
        targets = table.get(surface, [])
        return targets, f"related: {len(targets)} test file(s) (full suite deferred to CI)"

    monkeypatch.setattr(gate, "related_targets", fake_related)


def test_full_flag_forces_full_gate(gate) -> None:
    plan = gate.build_plan(_args(full=True))
    assert _is_full(plan)
    assert "--full requested" in plan.reason


def test_full_flag_runs_the_budgeted_auto_with_a_capped_env(gate, monkeypatch) -> None:
    """Even the human-requested full run must not own the whole box -- and the
    bound goes through xdist_budget's knob, not an explicit -n that would bypass
    the budget's memory clamp."""
    _label, cmd, _cwd = gate.build_plan(_args(full=True)).commands[0]
    assert cmd[cmd.index("-n") + 1] == "auto"
    assert cmd[cmd.index("--dist") + 1] == "loadgroup"
    monkeypatch.delenv("PYTEST_XDIST_AUTO_NUM_WORKERS", raising=False)
    env = gate.pytest_worker_env()
    cap = int(env["PYTEST_XDIST_AUTO_NUM_WORKERS"])
    assert 2 <= cap <= 12


def test_an_inherited_tighter_cap_is_never_raised(gate, monkeypatch) -> None:
    """Kiro Crew seeds PYTEST_XDIST_AUTO_NUM_WORKERS at every agent spawn; the
    gate must not hand a run more workers than its parent asked for."""
    monkeypatch.setenv("PYTEST_XDIST_AUTO_NUM_WORKERS", "1")
    assert gate.pytest_worker_env()["PYTEST_XDIST_AUTO_NUM_WORKERS"] == "1"
    monkeypatch.setenv("PYTEST_XDIST_AUTO_NUM_WORKERS", "200")
    assert int(gate.pytest_worker_env()["PYTEST_XDIST_AUTO_NUM_WORKERS"]) <= 12


def test_main_passes_the_capped_env_to_every_command(gate, monkeypatch) -> None:
    plan = gate.Plan("test plan")
    plan.add(
        "backend (related)", [gate.sys.executable, "-m", "pytest", "-n", "auto"], gate._REPO_ROOT
    )
    monkeypatch.setattr(gate, "build_plan", lambda _args: plan)
    monkeypatch.delenv("PYTEST_XDIST_AUTO_NUM_WORKERS", raising=False)
    seen: list[dict] = []

    def fake_run(cmd, cwd, env=None, **_kwargs):
        if cmd[0] != "git":
            seen.append(env or {})
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    assert gate.main([]) == 0
    assert seen and 2 <= int(seen[0]["PYTEST_XDIST_AUTO_NUM_WORKERS"]) <= 12


def test_gate_env_supplies_the_i18n_base_ref(gate, monkeypatch) -> None:
    """Without I18N_BASE_REF the [changed-values] style tests skip green, so a
    local run passed catalog values CI failed. The gate supplies the merge-base."""
    monkeypatch.delenv("I18N_BASE_REF", raising=False)
    # The cap assertion below is about the bound the gate COMPUTES, and
    # `pytest_worker_env` keeps a tighter inherited one on purpose, so an ambient
    # value -- which Kiro Crew seeds at every agent spawn -- would decide it.
    monkeypatch.delenv("PYTEST_XDIST_AUTO_NUM_WORKERS", raising=False)
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="abc123\n", stderr="")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    env = gate.gate_env("origin/main")
    assert env["I18N_BASE_REF"] == "abc123"
    assert calls == [["git", "merge-base", "HEAD", "origin/main"]]
    assert 2 <= int(env["PYTEST_XDIST_AUTO_NUM_WORKERS"]) <= 12


def test_gate_env_keeps_an_explicit_i18n_base_ref(gate, monkeypatch) -> None:
    monkeypatch.setenv("I18N_BASE_REF", "deadbeef")

    def fail_run(*_a, **_k):
        raise AssertionError("must not resolve a base the caller already set")

    monkeypatch.setattr(gate.subprocess, "run", fail_run)
    assert gate.gate_env("origin/main")["I18N_BASE_REF"] == "deadbeef"


def test_gate_env_leaves_the_ref_unset_when_the_base_cannot_resolve(gate, monkeypatch) -> None:
    monkeypatch.delenv("I18N_BASE_REF", raising=False)
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda cmd, **_k: subprocess.CompletedProcess(cmd, 128, stdout="", stderr="bad"),
    )
    assert "I18N_BASE_REF" not in gate.gate_env("origin/nope")


def test_gate_env_keeps_what_the_guards_know_in_the_clone(gate, monkeypatch, tmp_path) -> None:
    """`test/file_facts.py` answers again for the files the diff left alone."""
    monkeypatch.setenv("I18N_BASE_REF", "deadbeef")
    monkeypatch.delenv("KIROCREW_FILE_FACTS", raising=False)
    assert "KIROCREW_FILE_FACTS" not in gate.gate_env("origin/main")
    monkeypatch.setattr(gate, "record_folder", lambda: tmp_path)
    assert gate.gate_env("origin/main")["KIROCREW_FILE_FACTS"] == str(tmp_path / "file-facts")
    monkeypatch.setenv("KIROCREW_FILE_FACTS", "elsewhere")
    assert gate.gate_env("origin/main")["KIROCREW_FILE_FACTS"] == "elsewhere"


def test_the_record_is_kept_where_every_worktree_finds_it(monkeypatch) -> None:
    gate = _load_gate()  # with its own `record_folder`
    shared = gate._REPO_ROOT.parent / "clone" / ".git"
    monkeypatch.setattr(
        gate, "_git", lambda *args: str(shared) if "--git-common-dir" in args else None
    )
    assert gate.record_folder() == shared / "test-selection"
    monkeypatch.setattr(gate, "_git", lambda *args: None)
    assert gate.record_folder() is None


def test_unreadable_diff_fails_closed(gate, monkeypatch) -> None:
    monkeypatch.setattr(gate, "changed_files", lambda base: None)
    with pytest.raises(gate.GateCannotSee, match="running nothing"):
        gate.build_plan(_args())


def test_unreadable_diff_exits_two_from_main(gate, monkeypatch, capsys) -> None:
    monkeypatch.setattr(gate, "changed_files", lambda base: None)
    assert gate.main(["--dry-run"]) == 2
    assert "running nothing" in capsys.readouterr().err


def test_empty_diff_runs_nothing(gate, monkeypatch) -> None:
    monkeypatch.setattr(gate, "changed_files", lambda base: [])
    plan = gate.build_plan(_args())
    assert plan.commands == []
    assert "CI" in plan.reason


def test_empty_diff_dry_run_defers_full_suite_to_ci(gate, monkeypatch, capsys) -> None:
    monkeypatch.setattr(gate, "changed_files", lambda base: [])
    rc = gate.main(["--dry-run"])
    err = capsys.readouterr().err
    assert rc == 0
    assert "(full)" not in err
    assert "deferred to CI" in err


def test_meta_diff_does_not_run_full(gate, monkeypatch) -> None:
    """A scripts/ (meta) change gets its related set, not the full gate."""
    monkeypatch.setattr(gate, "changed_files", lambda base: ["scripts/clean.sh"])
    _related(monkeypatch, gate, {"backend": ["test/test_local_gate.py"]})
    plan = gate.build_plan(_args())
    assert not _is_full(plan)
    assert _plan_labels(plan) == ["backend (related)"]
    assert "meta=True" in plan.reason and "deferred to CI" in plan.reason


def test_evidence_only_diff_runs_nothing(gate, monkeypatch) -> None:
    """A screenshots-only diff matches no bucket in CI, which runs its full
    matrix. Locally there is nothing related to run and the full suite stays
    CI's."""
    monkeypatch.setattr(
        gate,
        "changed_files",
        lambda base: ["temp-screenshots/feature/shot.png"],
    )
    plan = gate.build_plan(_args())
    assert plan.commands == []
    assert "deferred to CI" in plan.reason


def test_both_surfaces_does_not_run_full(gate, monkeypatch) -> None:
    """One backend file plus one frontend file: each surface gets its related
    set; neither surface, and not the pair, is a reason for the full suite."""
    monkeypatch.setattr(
        gate,
        "changed_files",
        lambda base: ["website/src/App.tsx", "src/kiro_crew/gateway.py"],
    )
    _related(
        monkeypatch,
        gate,
        {
            "backend": ["test/test_gatewayd_diag.py"],
            "frontend": ["src/test/App.deployRoute.test.tsx"],
        },
    )
    plan = gate.build_plan(_args())
    assert not _is_full(plan)
    assert _plan_labels(plan) == ["backend (related)", "frontend (related)"]


def test_no_env_var_selects_full(gate, monkeypatch) -> None:
    """Only the flag reaches the full suite. An env var must not."""
    monkeypatch.setenv("KIROCREW_LOCAL_GATE_FULL", "1")
    monkeypatch.setattr(gate, "changed_files", lambda base: ["src/kiro_crew/gateway.py"])
    _related(monkeypatch, gate, {"backend": ["test/test_gatewayd_diag.py"]})
    assert not _is_full(gate.build_plan(_args()))


def test_large_related_set_still_runs_as_related(gate, monkeypatch) -> None:
    """Size is printed, never used as a reason to switch to the full suite."""
    monkeypatch.setattr(gate, "changed_files", lambda base: ["src/kiro_crew/context.py"])
    many = [f"test/test_m{i}.py" for i in range(500)]
    _related(monkeypatch, gate, {"backend": many})
    monkeypatch.setattr(gate, "backend_argv", lambda targets: ["pytest", "--", *targets])
    plan = gate.build_plan(_args())
    labels = _plan_labels(plan)
    assert labels and all(label.startswith("backend (related)") for label in labels)
    assert not any("(full)" in label for label in labels)
    covered = [t for _l, cmd, _c in plan.commands for t in cmd[cmd.index("--") + 1 :]]
    assert covered == many


def test_related_set_is_batched_under_the_windows_argv_limit(gate, monkeypatch) -> None:
    """1,000+ targets must never reach one CreateProcess call.

    Windows caps a command line at 32,767 chars; a `session.py` change selects
    ~1,045 files (~36K chars) and the gate died with WinError 206 before pytest
    ran. Each batch's joined argv stays under `ARGV_CHAR_LIMIT`, every target
    lands in exactly one batch in order, and the labels number the batches.
    """
    monkeypatch.setattr(gate, "changed_files", lambda base: ["src/kiro_crew/session.py"])
    many = [f"test/test_widely_referenced_module_{i:04d}.py" for i in range(1100)]
    _related(monkeypatch, gate, {"backend": many})
    monkeypatch.setattr(
        gate,
        "backend_argv",
        lambda targets: ["python", "-m", "pytest", "-q", "-n", "12", "--no-cov", "--", *targets],
    )
    plan = gate.build_plan(_args())
    cmds = [cmd for _l, cmd, _c in plan.commands]
    assert len(cmds) > 1
    limit = importlib.import_module("run_scoped_tests").ARGV_CHAR_LIMIT
    assert all(len(" ".join(cmd)) <= limit for cmd in cmds)
    covered = [t for cmd in cmds for t in cmd[cmd.index("--") + 1 :]]
    assert covered == many
    labels = _plan_labels(plan)
    assert labels[0] == f"backend (related) 1/{len(cmds)}"
    assert labels[-1] == f"backend (related) {len(cmds)}/{len(cmds)}"


def test_selector_failure_fails_closed(gate, monkeypatch) -> None:
    monkeypatch.setattr(gate, "changed_files", lambda base: ["website/src/App.tsx"])

    def boom(surface, paths, root=None):
        raise gate.SelectionUntrustworthy("cross-surface selector failed")

    monkeypatch.setattr(gate, "related_targets", boom)
    with pytest.raises(gate.GateCannotSee, match="cannot select related tests"):
        gate.build_plan(_args())


# build_plan(): the related shapes


def test_frontend_only_diff_runs_related_on_both_surfaces(gate, monkeypatch) -> None:
    monkeypatch.setattr(gate, "changed_files", lambda base: ["website/src/App.tsx"])
    _related(
        monkeypatch,
        gate,
        {
            "backend": ["test/test_redaction_mirror_parity.py"],
            "frontend": ["src/test/App.deployRoute.test.tsx"],
        },
    )
    plan = gate.build_plan(_args())
    labels = _plan_labels(plan)
    assert labels == ["backend (related)", "frontend (related)"]
    _label, cmd, _cwd = plan.commands[0]
    assert cmd[-1] == "test/test_redaction_mirror_parity.py"
    assert not any("(full)" in label for label in labels)


def test_surface_with_nothing_related_is_skipped_with_a_note(gate, monkeypatch) -> None:
    monkeypatch.setattr(gate, "changed_files", lambda base: ["website/src/App.tsx"])
    _related(monkeypatch, gate, {"frontend": ["src/test/App.deployRoute.test.tsx"]})
    plan = gate.build_plan(_args())
    assert _plan_labels(plan) == ["frontend (related)"]
    assert any(note.startswith("backend: related: 0") for note in plan.notes)


def test_missing_node_does_not_discard_the_backend_plan(gate, monkeypatch, capsys) -> None:
    """A box without Node still runs the backend related set.

    The frontend related set is non-empty for a backend diff (it carries CI's
    cross-surface specs), so ``frontend_argv`` is reached and cannot find ``npx``.
    That is an environment gap, not an untrustworthy selection: the plan keeps the
    backend command, notes the skipped surface, and exits 0 with a loud line
    saying CI runs those specs. It must NOT surface as ``GateCannotSee``.
    """
    monkeypatch.setattr(gate, "changed_files", lambda base: ["src/kiro_crew/gateway.py"])
    _related(
        monkeypatch,
        gate,
        {
            "backend": ["test/test_gatewayd_diag.py"],
            "frontend": ["src/test/AcpAdapter.defaults.test.ts"],
        },
    )

    def no_node(targets):
        raise gate.LauncherMissing("npx is not on PATH, so the frontend suite cannot be launched")

    monkeypatch.setattr(gate, "frontend_argv", no_node)
    plan = gate.build_plan(_args())
    assert _plan_labels(plan) == ["backend (related)"]
    assert plan.skipped == ["frontend"]
    assert any("NOT RUN HERE" in note and "CI runs them" in note for note in plan.notes)

    monkeypatch.setattr(gate, "build_plan", lambda _args: plan)
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda *_a, **_k: subprocess.CompletedProcess([], 0),
    )
    assert gate.main([]) == 0
    err = capsys.readouterr().err
    assert "frontend related set NOT run here" in err


def test_a_missing_runner_is_a_selection_error_everywhere_else(gate) -> None:
    """``LauncherMissing`` stays a ``SelectionUntrustworthy`` so single-surface
    callers (the profile's per-surface gates) still exit 2 on it."""
    assert issubclass(gate.LauncherMissing, gate.SelectionUntrustworthy)


def test_installed_website_packages_keep_the_cross_surface_set_without_fetching(
    gate, monkeypatch
) -> None:
    """With ``npm ci`` done, a backend diff still runs CI's cross-surface specs,
    through node and the vitest entry point the lockfile installed, from website/."""
    monkeypatch.setattr(gate, "changed_files", lambda base: ["src/kiro_crew/gateway.py"])
    _related(
        monkeypatch,
        gate,
        {
            "backend": ["test/test_gatewayd_diag.py"],
            "frontend": ["src/test/AcpAdapter.defaults.test.ts"],
        },
    )
    plan = gate.build_plan(_args())
    assert _plan_labels(plan) == ["backend (related)", "frontend (related)"]
    _label, fe_cmd, cwd = plan.commands[1]
    assert fe_cmd[:3] == ["/usr/bin/node", "./node_modules/vitest/vitest.mjs", "run"]
    assert cwd == gate._REPO_ROOT / "website"


def test_only_websites_own_vitest_counts_as_installed(gate, tmp_path, monkeypatch) -> None:
    """A ``node_modules`` without vitest is not an install, whatever else is on PATH.

    ``npx --no-install vitest`` runs a globally installed vitest when the local
    tree lacks one, so a guard that only saw the directory would let a partial
    install run a vitest the lockfile never pinned. The guard reads the one file
    the runner starts.
    """
    real_gate = _load_gate()
    website = tmp_path / "website"
    (website / "node_modules").mkdir(parents=True)
    global_bin = tmp_path / "global" / "bin"
    global_bin.mkdir(parents=True)
    (global_bin / "vitest").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (global_bin / "vitest").chmod(0o755)
    monkeypatch.setenv("PATH", f"{global_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setattr(real_gate, "_REPO_ROOT", tmp_path)
    assert real_gate.frontend_install_problem() == real_gate._NO_NODE_MODULES

    entry = website / real_gate.VITEST_ENTRY
    entry.parent.mkdir(parents=True)
    entry.write_text("", encoding="utf-8")
    _write_website_lockfiles(website, locked={"vitest": "4.0.0"}, installed={"vitest": "4.0.0"})
    assert real_gate.frontend_install_problem() is None


def _write_website_lockfiles(
    website: Path, *, locked: dict[str, str], installed: dict[str, str]
) -> None:
    """``package-lock.json`` and the ``node_modules/.package-lock.json`` npm writes on install."""

    def entries(packages: dict[str, str]) -> dict[str, dict[str, str]]:
        return {f"node_modules/{name}": {"version": version} for name, version in packages.items()}

    root = {"": {"name": "website"}}
    for path, packages in (
        (website / "package-lock.json", {**root, **entries(locked)}),
        (website / "node_modules" / ".package-lock.json", entries(installed)),
    ):
        path.write_text(json.dumps({"lockfileVersion": 3, "packages": packages}), encoding="utf-8")


def _no_repeated_names(monkeypatch) -> None:
    """The selector lists the checkout's files with git, which these tests stub out."""
    selector = importlib.import_module("run_scoped_tests")
    monkeypatch.setattr(selector, "_repeated_names", frozenset)


@pytest.fixture
def worktree_install(tmp_path, monkeypatch):
    """A worktree whose website has the locked vitest entry point, checked by the real gate."""
    real_gate = _load_gate()
    entry = tmp_path / "website" / real_gate.VITEST_ENTRY
    entry.parent.mkdir(parents=True)
    entry.write_text("", encoding="utf-8")
    monkeypatch.setattr(real_gate, "_REPO_ROOT", tmp_path)
    return tmp_path / "website", real_gate.frontend_install_problem


def test_an_install_older_than_the_lockfile_stops_a_frontend_diff(
    gate, monkeypatch, capsys, worktree_install
) -> None:
    """A reused worktree installed before main added a package fails that import in
    every spec, which would read as a branch failure. The gate runs nothing and says
    to reinstall."""
    website, frontend_install_problem = worktree_install
    _write_website_lockfiles(
        website,
        locked={"vitest": "4.0.0", "@cosmos.gl/graph": "2.6.4"},
        installed={"vitest": "4.0.0"},
    )
    monkeypatch.setattr(gate, "frontend_install_problem", frontend_install_problem)
    monkeypatch.setattr(gate, "changed_files", lambda base: ["website/src/App.tsx"])
    _related(monkeypatch, gate, {"frontend": ["src/test/MemberMemoryPanel.test.tsx"]})
    _no_repeated_names(monkeypatch)
    ran: list[list[str]] = []
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda cmd, *_a, **_k: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0),
    )

    assert gate.main([]) == 2
    assert not [cmd for cmd in ran if cmd and cmd[0] != "git"]
    err = capsys.readouterr().err
    assert "does not match website/package-lock.json" in err
    assert "@cosmos.gl/graph" in err
    assert "run `npm ci` in website/" in err

    with pytest.raises(gate.GateCannotSee, match="run `npm ci` in website/"):
        gate.build_plan(_args(full=True))


def test_an_install_matching_the_lockfile_still_runs_the_frontend_set(
    gate, monkeypatch, worktree_install
) -> None:
    website, frontend_install_problem = worktree_install
    _write_website_lockfiles(
        website,
        locked={"vitest": "4.0.0", "@cosmos.gl/graph": "2.6.4"},
        installed={"vitest": "4.0.0", "@cosmos.gl/graph": "2.6.4"},
    )
    monkeypatch.setattr(gate, "frontend_install_problem", frontend_install_problem)
    monkeypatch.setattr(gate, "changed_files", lambda base: ["website/src/App.tsx"])
    _related(monkeypatch, gate, {"frontend": ["src/test/MemberMemoryPanel.test.tsx"]})

    plan = gate.build_plan(_args())
    assert _plan_labels(plan) == ["frontend (related)"]
    assert plan.skipped == []


def test_missing_website_packages_skip_the_cross_surface_set_on_a_backend_diff(
    gate, monkeypatch, capsys
) -> None:
    """A fresh worktree has Node but no ``website/node_modules``. A diff that
    touched no frontend file keeps its backend run and exits 0, naming the fix."""
    monkeypatch.setattr(gate, "frontend_install_problem", lambda: gate._NO_NODE_MODULES)
    monkeypatch.setattr(gate, "changed_files", lambda base: ["src/kiro_crew/gateway.py"])
    _related(
        monkeypatch,
        gate,
        {
            "backend": ["test/test_gatewayd_diag.py"],
            "frontend": ["src/test/AcpAdapter.defaults.test.ts"],
        },
    )
    plan = gate.build_plan(_args())
    assert _plan_labels(plan) == ["backend (related)"]
    assert plan.skipped == ["frontend"]
    assert any(
        "NOT RUN HERE" in note and "npm ci" in note and "CI runs them" in note
        for note in plan.notes
    )

    monkeypatch.setattr(gate, "build_plan", lambda _args: plan)
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda *_a, **_k: subprocess.CompletedProcess([], 0),
    )
    assert gate.main([]) == 0
    assert "frontend related set NOT run here" in capsys.readouterr().err


def test_missing_website_packages_fail_closed_on_a_frontend_diff(gate, monkeypatch, capsys) -> None:
    """A frontend change with nothing installed to test it runs nothing and
    exits 2: a skip here would pass a frontend diff no spec ever ran on."""
    monkeypatch.setattr(gate, "frontend_install_problem", lambda: gate._NO_NODE_MODULES)
    monkeypatch.setattr(gate, "changed_files", lambda base: ["website/src/App.tsx"])
    _related(
        monkeypatch,
        gate,
        {
            "backend": ["test/test_gatewayd_diag.py"],
            "frontend": ["src/test/App.deployRoute.test.tsx"],
        },
    )
    _no_repeated_names(monkeypatch)
    ran: list[list[str]] = []

    def record_run(cmd, *_a, **_k):
        ran.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(gate.subprocess, "run", record_run)
    assert gate.main([]) == 2
    assert not [cmd for cmd in ran if cmd and cmd[0] != "git"]
    assert "npm ci" in capsys.readouterr().err


def test_a_website_that_cannot_run_leaves_its_minutes_to_the_backend(gate, monkeypatch) -> None:
    """A checkout without npm ci spent half of the budget on specs it then skipped."""
    # Each plan reads the host's free memory, which moves between the two plans.
    monkeypatch.setattr(gate, "gate_workers", lambda: 4)
    monkeypatch.setattr(gate, "changed_files", lambda base: ["src/kiro_crew/gateway.py"])
    _related(
        monkeypatch,
        gate,
        {
            "backend": ["test/test_gatewayd_diag.py"],
            "frontend": ["src/test/AcpAdapter.defaults.test.ts"],
        },
    )
    seen: list[dict[str, float]] = []

    def split(minutes, *, frontend_only, seconds):
        seen.append(dict(seconds))
        return {"backend": minutes, "frontend": minutes}

    monkeypatch.setattr(gate, "split_minutes", split)
    # Which tests fit is another question, and its answer reads the whole source tree.
    monkeypatch.setattr(gate.run_scoped_tests, "links_to", lambda *_args: {})
    gate.build_plan(_args(budget_minutes="5"))
    monkeypatch.setattr(gate, "frontend_install_problem", lambda: gate._NO_NODE_MODULES)
    gate.build_plan(_args(budget_minutes="5"))
    assert seen[0]["frontend"] > 0 and seen[1]["frontend"] == 0
    assert seen[0]["backend"] == seen[1]["backend"]


def test_a_plan_reads_free_memory_once(gate, monkeypatch) -> None:
    """Free memory moves between reads. A plan that read it for each surface's seconds and
    again for each cut split the budget on one worker count and cut it on another."""
    reads: list[int] = []
    monkeypatch.setattr(
        importlib.import_module("xdist_budget"),
        "_host_available_mib",
        lambda: reads.append(1) or 64 * 1024,
    )
    monkeypatch.setattr(gate, "changed_files", lambda base: ["src/kiro_crew/gateway.py"])
    _related(
        monkeypatch,
        gate,
        {
            "backend": ["test/test_gatewayd_diag.py"],
            "frontend": ["src/test/AcpAdapter.defaults.test.ts"],
        },
    )
    gate.build_plan(_args())
    assert len(reads) == 1


@pytest.mark.parametrize(
    ("options", "code", "result"),
    [
        ([], 5, 5),
        (["--pytest-args", "-p x -m 'not slow'"], 5, 0),
        (["--pytest-args", "-p x -m 'not slow'"], 1, 1),
    ],
)
def test_more_pytest_options_reach_the_backend_runs_only(
    gate, monkeypatch, options, code, result
) -> None:
    """CI's shards deselect some tests; a run that keeps them fails where they would not."""
    plan = gate.Plan("test plan")
    plan.add("backend", [sys.executable, "-m", "pytest", "--", "test/test_a.py"], gate._REPO_ROOT)
    plan.add("frontend", ["node", "vitest"], gate._REPO_ROOT / "website")
    monkeypatch.setattr(gate, "build_plan", lambda _args: plan)
    ran: list[list[str]] = []

    def fake_run(cmd, *_a, **_k):
        if cmd[0] == "git":
            return subprocess.CompletedProcess(cmd, 1, "", "")
        ran.append(cmd)
        return subprocess.CompletedProcess(cmd, code if "pytest" in cmd else 0)

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    assert gate.main(options) == result
    more = ["-p", "x", "-m", "not slow"] if options else []
    assert ran[0] == [sys.executable, "-m", "pytest", *more, "--", "test/test_a.py"]
    assert ran[1][1:] == ["vitest"]


def test_backend_only_diff_runs_related_not_full(gate, monkeypatch) -> None:
    monkeypatch.setattr(gate, "changed_files", lambda base: ["src/kiro_crew/gateway.py"])
    _related(
        monkeypatch,
        gate,
        {
            "backend": ["test/test_gatewayd_diag.py"],
            "frontend": ["src/test/AcpAdapter.defaults.test.ts"],
        },
    )
    plan = gate.build_plan(_args())
    assert _plan_labels(plan) == ["backend (related)", "frontend (related)"]
    _label, be_cmd, be_cwd = plan.commands[0]
    assert be_cwd == gate._REPO_ROOT
    assert be_cmd[be_cmd.index("-n") + 1] == "auto"  # budgeted; the cap rides in the env
    _label, fe_cmd, fe_cwd = plan.commands[1]
    assert fe_cwd == gate._REPO_ROOT / "website"
    assert fe_cmd[-1] == "src/test/AcpAdapter.defaults.test.ts"


# the backend, by CI's record of what each test uses

_GUARD, _REACHED = "test/test_denied_commands_security.py", "test/test_gatewayd_diag.py"
_NAMED = "test/test_gatewayd_self_exit.py"


def _recorded(monkeypatch, gate, tmp_path: Path, ask) -> None:
    """A change to one module, in a clone whose record of the suite answers with *ask*."""
    monkeypatch.setattr(gate, "changed_files", lambda base: ["src/kiro_crew/gateway.py"])
    _related(monkeypatch, gate, {"backend": [_NAMED]})
    monkeypatch.setattr(gate, "record_folder", lambda: tmp_path)
    monkeypatch.setattr(gate, "tree_id", lambda: "tree")
    monkeypatch.setattr(
        gate, "_git", lambda *args: " ".join(args) if args[0] == "merge-base" else str(tmp_path)
    )
    monkeypatch.setattr(gate.run_scoped_tests, "resolve_base", lambda base: f"{base}'s commit")
    monkeypatch.setattr(gate.run_scoped_tests, "tree_scan_targets", lambda: [_GUARD])
    monkeypatch.setattr(gate.local_gate_record, "ask", ask)


def _named_files(cmd: list[str], option: str) -> str:
    word = next(word for word in cmd if word.startswith(f"{option}="))
    return Path(word.partition("=")[2]).read_text(encoding="utf-8")


@pytest.mark.parametrize("tree_scans", [False, True])
def test_the_backend_runs_what_the_diff_reaches(gate, monkeypatch, tmp_path, tree_scans) -> None:
    part = {"share": 0.25, "skip": ["test_other"]}
    asked = []

    def ask(*question, named):
        asked.append((*question, named()))
        return gate.local_gate_record.Answer((_GUARD, _REACHED), {_REACHED: part})

    _recorded(monkeypatch, gate, tmp_path, ask)
    plan = gate.build_plan(_args(tree_scans=tree_scans))

    # What main got since the branch left it is not part of the diff.
    fork = "merge-base HEAD origin/main's commit"
    assert asked == [(gate._REPO_ROOT, tmp_path, fork, "tree", [_NAMED])]
    labels = ["backend (related)", "backend (tree scans)"] if tree_scans else ["backend (related)"]
    assert _plan_labels(plan) == labels
    named = [_named_files(cmd, "--file-shard-targets") for _label, cmd, _cwd in plan.commands]
    assert named == [f"{rel}\n" for rel in (_REACHED, _GUARD)][: len(labels)]
    assert json.loads(_named_files(plan.commands[0][1], "--file-shard-skips")) == {_REACHED: part}
    assert ("--tree-scans adds the 1 whole-tree guards" in " ".join(plan.notes)) != tree_scans


def test_a_guard_that_the_diff_edits_runs_without_being_asked_for(
    gate, monkeypatch, tmp_path
) -> None:
    answer = gate.local_gate_record.Answer((_GUARD, _REACHED), {})
    _recorded(monkeypatch, gate, tmp_path, lambda *_question, named: answer)
    monkeypatch.setattr(gate, "changed_files", lambda base: [_GUARD])
    plan = gate.build_plan(_args(tree_scans=False))
    assert _plan_labels(plan) == ["backend (related)"]
    named = _named_files(plan.commands[0][1], "--file-shard-targets")
    assert sorted(named.split()) == sorted((_GUARD, _REACHED))


@pytest.mark.parametrize("name", ["test/test_no_such_file.py", "--config=test/test_evil.py"])
def test_a_name_from_the_record_passes_the_same_check_as_any_target(
    gate, monkeypatch, tmp_path, name
) -> None:
    answer = gate.local_gate_record.Answer((_REACHED, name), {})
    _recorded(monkeypatch, gate, tmp_path, lambda *_question, named: answer)
    with pytest.raises(gate.GateCannotSee, match="target"):
        gate.build_plan(_args(tree_scans=False))


def test_part_of_a_file_costs_that_part_of_its_seconds(gate, monkeypatch, tmp_path) -> None:
    def cost(share: float) -> float:
        answer = gate.local_gate_record.Answer((_REACHED,), {_REACHED: {"share": share}})
        return gate.Selection("backend", [], False, answer).seconds(1)

    monkeypatch.setattr(gate.run_scoped_tests, "tree_scan_targets", lambda: [])
    fixed = cost(0.0)
    assert cost(1.0) - fixed == pytest.approx(4 * (cost(0.25) - fixed))
    assert cost(1.0) > fixed > 0


@pytest.mark.parametrize("no_record", [False, True])
def test_without_an_answer_the_backend_runs_its_related_set(
    gate, monkeypatch, tmp_path, no_record
) -> None:
    def ask(*_question, named):
        assert not no_record, "the caller asked for the related set"
        raise gate.local_gate_record.NoAnswer("the record is too old")

    _recorded(monkeypatch, gate, tmp_path, ask)
    plan = gate.build_plan(_args(no_record=no_record))
    assert plan.commands[0][1][-1] == _NAMED
    told = "backend: the related set, because the record is too old" in plan.notes
    assert told != no_record


# admission: a selected target must never reach a runner as an option

HOSTILE_TARGETS = [
    "--config=evil.ini",  # reaches pytest as an OPTION, not a path
    "-p=no:randomly",
    "../outside.py",  # escapes the tree
    "test/does_not_exist.py",  # named but absent: the selection is stale
]


@pytest.mark.parametrize("hostile", HOSTILE_TARGETS)
def test_hostile_backend_target_fails_closed(gate, monkeypatch, hostile: str) -> None:
    """A target that could act as an option or escape the tree runs NOTHING.

    The selection's output is spliced straight into a pytest argv, so a file
    named ``--config=evil.ini`` would be read as a FLAG rather than a path.
    There is no shell (argv is always a list), so the exposure is argument
    injection -- and a test runner's own flags are quite enough to do damage.

    The old contract fell OPEN to the full suite here. Now the gate exits 2:
    a selection it cannot explain is not one it may run, and the full suite is
    not a hiding place for that.
    """
    monkeypatch.setattr(gate, "changed_files", lambda base: ["website/src/App.tsx"])
    _related(monkeypatch, gate, {"backend": [hostile]})
    with pytest.raises(gate.GateCannotSee, match="cannot select related tests"):
        gate.build_plan(_args())


@pytest.mark.parametrize("hostile", ["--reporter=evil", "../outside.test.ts"])
def test_hostile_frontend_target_fails_closed(gate, monkeypatch, hostile: str) -> None:
    """Same admission on the vitest hand-off.

    Checked separately because the frontend path re-roots each target to
    ``cwd=website`` first, so it validates against a different root and a
    single shared assertion would not prove both.
    """
    monkeypatch.setattr(gate, "changed_files", lambda base: ["src/kiro_crew/gateway.py"])
    _related(monkeypatch, gate, {"frontend": [hostile]})
    with pytest.raises(gate.GateCannotSee):
        gate.build_plan(_args())


def test_one_hostile_target_condemns_the_whole_selection(gate, monkeypatch) -> None:
    """A good target beside a bad one must not be run as a partial plan.

    Dropping the bad entry and keeping the rest would be the tempting
    behaviour and the wrong one: a selection containing something the gate
    cannot explain is not a selection it can justify running.
    """
    monkeypatch.setattr(gate, "changed_files", lambda base: ["website/src/App.tsx"])
    _related(monkeypatch, gate, {"backend": ["test/test_local_gate.py", "--config=evil.ini"]})
    with pytest.raises(gate.GateCannotSee):
        gate.build_plan(_args())


def test_backend_targets_are_preceded_by_a_double_dash(gate, monkeypatch) -> None:
    """pytest gets ``--``; vitest deliberately does not.

    ``run_scoped_tests.frontend_argv`` carries the measurement for the
    asymmetry: ``vitest run -- <paths>`` stops treating the positionals as
    filters and runs the whole suite, so the report would claim a narrow
    scope while everything ran.
    """
    monkeypatch.setattr(gate, "changed_files", lambda base: ["website/src/App.tsx"])
    _related(monkeypatch, gate, {"backend": ["test/test_local_gate.py"]})
    _label, cmd, _cwd = gate.build_plan(_args()).commands[0]
    assert cmd[-2] == "--" and cmd[-1] == "test/test_local_gate.py"


def test_vitest_targets_are_not_preceded_by_a_double_dash(gate, monkeypatch) -> None:
    monkeypatch.setattr(gate, "changed_files", lambda base: ["src/kiro_crew/gateway.py"])
    _related(monkeypatch, gate, {"frontend": ["src/test/AcpAdapter.defaults.test.ts"]})
    _label, cmd, _cwd = gate.build_plan(_args()).commands[0]
    assert "--" not in cmd


# execution: Node's Windows launchers are .cmd shims


@pytest.mark.parametrize("name", ["npm", "npx"])
def test_node_command_resolves_platform_launcher(gate, monkeypatch, name: str) -> None:
    launcher = rf"C:\Program Files\nodejs\{name}.CMD"
    monkeypatch.setattr(gate.shutil, "which", lambda candidate: launcher)

    assert gate._resolve_command([name, "vitest", "run"]) == [
        launcher,
        "vitest",
        "run",
    ]


def test_non_node_command_is_unchanged(gate) -> None:
    cmd = [gate.sys.executable, "-m", "pytest"]
    assert gate._resolve_command(cmd) is cmd


def test_missing_node_launcher_fails_cleanly(gate, monkeypatch, capsys) -> None:
    plan = gate.Plan("test plan")
    plan.add("frontend", ["npx", "vitest", "run"], gate._REPO_ROOT / "website")
    monkeypatch.setattr(gate, "build_plan", lambda _args: plan)
    monkeypatch.setattr(gate.shutil, "which", lambda _candidate: None)
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0),
    )

    assert gate.main([]) == 127
    err = capsys.readouterr().err
    assert "FAILED to start" in err
    assert "not found on PATH" in err


def _three_batch_plan(gate):
    plan = gate.Plan("test plan")
    for index in (1, 2, 3):
        plan.add(
            f"backend (related) {index}/3",
            [gate.sys.executable, "-m", "pytest", f"t{index}"],
            gate._REPO_ROOT,
        )
    return plan


def _fake_batch_runs(gate, monkeypatch, exit_codes: dict[str, int]) -> list[str]:
    """Answer each batch's pytest run with its exit code and record which ran."""
    ran: list[str] = []

    def fake_run(cmd, **_kwargs):
        if cmd[0] == "git":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        ran.append(cmd[-1])
        return subprocess.CompletedProcess(cmd, exit_codes.get(cmd[-1], 0))

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    monkeypatch.setattr(gate, "open_proofs", lambda _env: None)
    return ran


def test_a_failing_batch_does_not_stop_the_later_ones(gate, monkeypatch, capsys) -> None:
    """A host where the first batch always fails must still run the rest, and the
    summary names every failing batch so one run shows them all."""
    monkeypatch.setattr(gate, "build_plan", lambda _args: _three_batch_plan(gate))
    ran = _fake_batch_runs(gate, monkeypatch, {"t1": 1, "t3": 5})

    assert gate.main([]) == 1
    assert ran == ["t1", "t2", "t3"]
    err = capsys.readouterr().err
    assert (
        "2 of 3 command(s) failed: [backend (related) 1/3] rc=1, [backend (related) 3/3] rc=5"
        in err
    )


def test_fail_fast_stops_at_the_first_failing_batch(gate, monkeypatch) -> None:
    monkeypatch.setattr(gate, "build_plan", lambda _args: _three_batch_plan(gate))
    ran = _fake_batch_runs(gate, monkeypatch, {"t1": 1})

    assert gate.main(["--fail-fast"]) == 1
    assert ran == ["t1"]


def test_scoped_runner_runs_every_batch_after_a_failure(monkeypatch, capsys) -> None:
    """``run_scoped_tests.py --surface`` is the profile's per-surface gate; it must
    not stop at the first red batch either."""
    scoped = importlib.import_module("run_scoped_tests")
    monkeypatch.setattr(
        scoped, "plan", lambda _surface, _base, **_tiers: (["t1", "t2", "t3"], "related")
    )
    monkeypatch.setattr(
        scoped, "argv_batches", lambda _build, targets: [["pytest", t] for t in targets]
    )
    ran: list[str] = []

    def fake_batch(cmd, _cwd):
        ran.append(cmd[-1])
        return 2 if cmd[-1] == "t2" else 0

    monkeypatch.setattr(scoped, "_run_batch", fake_batch)
    assert scoped.main(["--surface", "backend"]) == 2
    assert ran == ["t1", "t2", "t3"]
    assert "1 of 3 batch(es) failed: batch 2 rc=2" in capsys.readouterr().err


# End-to-end dry run against the real repo (no tests executed)


def test_dry_run_full_exits_zero_and_prints_plan(gate, capsys) -> None:
    rc = gate.main(["--dry-run", "--full"])
    assert rc == 0
    err = capsys.readouterr().err
    assert "local-gate:" in err
    assert "backend (full)" in err
    assert "frontend (full)" in err


def test_a_dry_run_end_to_end_never_plans_a_full_suite(tmp_path: Path) -> None:
    """Whatever the diff looks like, the default plan run END TO END is related-only.

    The selection is real: the script scans the tests of the checkout it stands in for the
    changed files, which is what the stubbed-``_related`` tests above never exercise. Only a
    ``(full)`` surface label -- the ``--full`` plan's own marker -- would break the invariant.
    """
    module, page = "src/kiro_crew/gateway.py", "website/src/App.tsx"
    lock = '{"packages": {}}'
    root = gate_checkout(
        tmp_path / "checkout",
        {
            module: "",
            page: "",
            "test/test_gateway.py": "from kiro_crew import gateway\n",
            "website/src/test/App.test.tsx": "import App from '../App'\n",
            # The install the frontend plan asks for.
            "website/package-lock.json": lock,
            "website/node_modules/.package-lock.json": lock,
            "website/node_modules/vitest/vitest.mjs": "",
        },
    )
    for name in (module, page):
        (root / name).write_text("// changed\n", encoding="utf-8")
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("node", "node.cmd"):
        (tools / name).touch(mode=0o755)
    done = subprocess.run(
        [
            sys.executable,
            str(root / "scripts" / "local-gate.py"),
            "--dry-run",
            "--no-record",
            "--base",
            git(root, "rev-parse", "HEAD"),
        ],
        cwd=root,
        env={**os.environ, "PATH": os.pathsep.join([str(tools), os.environ.get("PATH", "")])},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert done.returncode == 0, done.stderr
    for surface in ("backend", "frontend"):
        assert f"{surface}: related: 1 test file(s)" in done.stderr
        assert f"[{surface} (related)]" in done.stderr
    assert "(full)" not in done.stderr and "full suite deferred to CI" in done.stderr


def test_the_reference_scan_reads_each_test_file_once_and_drops_it(gate) -> None:
    """The selector streams the test tree; it must not memoise what it read.

    ``related_targets`` reads every collectable test file once per call to match
    it against the diff's tokens. An earlier revision wrapped that read in
    ``functools.lru_cache(maxsize=None)``, so the whole tree -- ~3,200 files,
    ~100 MB of ``str`` -- stayed resident for the life of whichever process had
    imported the selector: the gate itself, or the pytest worker running the
    end-to-end dry run above (+190 MiB high-water, outliving the test). The
    re-read it saved is 0.4 s. Pinned by shape: the read seam is a plain function.
    """
    selector = importlib.import_module("run_scoped_tests")
    assert not hasattr(selector._read_text, "cache_info"), (
        "run_scoped_tests._read_text is memoised again; the reference scan must "
        "read each file once and drop it, not retain the test tree's text"
    )


# selection: a platform's collect-ignore list reaches the related set

_LISTED = "test_posix_only_suite.py"


def _mini_repo(tmp_path: Path) -> Path:
    """A checkout with the listed name at every reach the hook distinguishes.

    ``test/<name>`` is what the hook ignores; the same name under a subdirectory
    and under the apps-builtins root is collected on every platform, so the
    selector must keep both. The module under ``src/`` gives the name-matched
    and referencing sources something to find.
    """
    root = tmp_path / "repo"
    (root / "src" / "kiro_crew").mkdir(parents=True)
    (root / "src" / "kiro_crew" / "posix_only_suite.py").write_text("X = 1\n", encoding="utf-8")
    for rel in (
        f"test/{_LISTED}",
        "test/test_other.py",
        f"test/fixtures/{_LISTED}",
        f"src/kiro_crew/apps/builtins/demo/{_LISTED}",
    ):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("from kiro_crew import posix_only_suite\n", encoding="utf-8")
    return root


@pytest.fixture
def collect_ignore_helpers():
    return importlib.import_module("platform_collect_ignore_helpers")


def test_a_listed_suite_is_dropped_only_at_the_hooks_reach(
    gate, tmp_path, monkeypatch, collect_ignore_helpers
) -> None:
    """Named on the pytest command line, a file bypasses ``pytest_ignore_collect``;
    the selector therefore applies the hook's list itself, and no wider.

    The list is installed the way ``test_platform_collect_ignore.py`` installs
    it, so the Windows branch is proven on every host.
    """
    selector = importlib.import_module("run_scoped_tests")
    root = _mini_repo(tmp_path)
    monkeypatch.setattr(collect_ignore_helpers, "PLATFORM_IGNORED", frozenset({_LISTED}))
    diff = [f"test/{_LISTED}", "src/kiro_crew/posix_only_suite.py"]
    targets, verdict = selector.related_targets("backend", diff, root=root)
    assert f"test/{_LISTED}" not in targets
    assert f"test/fixtures/{_LISTED}" in targets
    assert f"src/kiro_crew/apps/builtins/demo/{_LISTED}" in targets
    assert "test/test_other.py" in targets
    assert "1 not collected on this platform" in verdict


def test_an_empty_platform_list_drops_nothing(
    gate, tmp_path, monkeypatch, collect_ignore_helpers
) -> None:
    """Linux lists nothing, so the related set is the plain union there."""
    selector = importlib.import_module("run_scoped_tests")
    root = _mini_repo(tmp_path)
    monkeypatch.setattr(collect_ignore_helpers, "PLATFORM_IGNORED", frozenset())
    targets, verdict = selector.related_targets("backend", [f"test/{_LISTED}"], root=root)
    assert f"test/{_LISTED}" in targets
    assert "not collected" not in verdict


# selection: a fixture tree is read from disk, never from a walk kept by its path


def test_a_second_tree_at_the_same_path_is_walked_afresh(
    tmp_path, monkeypatch, collect_ignore_helpers
) -> None:
    """pytest hands a passing test's removed ``tmp_path`` to a later test whose name
    shares its first 30 characters, so one path holds two trees in one worker. Both
    readers of the test-tree walk must answer the second tree from its own files."""
    selector = importlib.import_module("run_scoped_tests")
    monkeypatch.setattr(collect_ignore_helpers, "PLATFORM_IGNORED", frozenset())
    root = tmp_path / "repo"
    (root / "src" / "kiro_crew").mkdir(parents=True)
    (root / "src" / "kiro_crew" / "widget.py").write_text("X = 1\n", encoding="utf-8")
    (root / "test").mkdir()
    guard_text = "from source_corpus import iter_source_texts\n"
    diff = ["src/kiro_crew/widget.py"]
    (root / "test" / "test_widget.py").write_text(guard_text, encoding="utf-8")
    assert selector.related_targets("backend", diff, root=root)[0] == ["test/test_widget.py"]
    assert selector.tree_scan_targets(root) == ["test/test_widget.py"]

    (root / "test" / "test_widget_extra.py").write_text(guard_text, encoding="utf-8")
    both = ["test/test_widget.py", "test/test_widget_extra.py"]
    assert selector.related_targets("backend", diff, root=root)[0] == both
    assert selector.tree_scan_targets(root) == both


def test_a_python_change_reaches_a_vitest_spec_only_through_its_path(tmp_path, monkeypatch) -> None:
    """A vitest spec cannot import a Python module, so a ``.py`` file's bare stem
    selects no spec, by name or by text: ``render.py`` once selected every spec
    that calls ``render(``. A spec that reads the file names its path."""
    selector = importlib.import_module("run_scoped_tests")
    monkeypatch.setattr(selector, "cross_surface_targets", lambda surface: ())
    root = tmp_path / "repo"
    specs = root / "website" / "src" / "test"
    specs.mkdir(parents=True)
    (specs / "Widget.test.tsx").write_text("render(<Widget />)\n", encoding="utf-8")
    (specs / "render.labels.test.ts").write_text("it('labels', () => {})\n", encoding="utf-8")
    (specs / "doctorSource.test.ts").write_text(
        "read('src/kiro_crew/doctor_checks/render.py')\n", encoding="utf-8"
    )
    targets, _verdict = selector.related_targets(
        "frontend", ["src/kiro_crew/doctor_checks/render.py"], root=root
    )
    assert targets == ["src/test/doctorSource.test.ts"]


def test_a_changed_spec_outside_vitests_roots_is_not_handed_to_vitest(
    tmp_path, monkeypatch
) -> None:
    """A Playwright or Electron spec the diff touches is not a vitest test: handed to
    vitest as a filter it collects nothing, and vitest fails the run."""
    selector = importlib.import_module("run_scoped_tests")
    monkeypatch.setattr(selector, "cross_surface_targets", lambda surface: ())
    website = tmp_path / "repo" / "website"
    diff = []
    for rel in (
        "src/test/Widget.test.tsx",
        "playwright/widget.spec.ts",
        "electron/test/app.test.js",
    ):
        (website / rel).parent.mkdir(parents=True, exist_ok=True)
        (website / rel).write_text("it('runs', () => {})\n", encoding="utf-8")
        diff.append(f"website/{rel}")
    targets, _verdict = selector.related_targets("frontend", diff, root=tmp_path / "repo")
    assert targets == ["src/test/Widget.test.tsx"]


def test_frontend_spec_roots_are_vitests_include_roots() -> None:
    """The selector's frontend roots are the roots of ``vite.config.ts``'s
    ``test.include``; a root added there and not here would go unselected."""
    selector = importlib.import_module("run_scoped_tests")
    config = (_REPO_ROOT / "website" / "vite.config.ts").read_text(encoding="utf-8")
    match = re.search(r"^\s*include: \[([^\]]*\.test\.[^\]]*)\]", config, re.MULTILINE)
    assert match, "vite.config.ts's test.include line was not found"
    globs = re.findall(r"'([^']+)'", match.group(1))
    roots = {f"website/{glob.split('/')[0]}" for glob in globs}
    assert roots == set(selector._FRONTEND_SPEC_ROOTS)


_BARE_INTERPRETER_GROUP = "local_gate_bare_interpreter"

# Every case that needs an interpreter without site-packages is answered by this
# one probe, so a single child is started for all of them. Each case records its
# own verdict and a failure in one never hides another.
_BARE_INTERPRETER_PROBE = """\
import json, sys, traceback
sys.path.insert(0, 'scripts')
verdicts = {}
try:
    import leaf_test_scope
    assert 'platform_collect_ignore_helpers' not in sys.modules
    verdicts['leaf_import'] = {'error': ''}
except BaseException:
    verdicts['leaf_import'] = {'error': traceback.format_exc()}
try:
    import run_scoped_tests as selector
    try:
        selector.platform_uncollected_targets()
    except selector.SelectionUntrustworthy as exc:
        verdicts['fail_closed'] = {'message': str(exc), 'error': ''}
    else:
        verdicts['fail_closed'] = {
            'message': '',
            'error': 'the selector loaded the helper without pytest',
        }
except BaseException:
    verdicts['fail_closed'] = {'message': '', 'error': traceback.format_exc()}
print(json.dumps(verdicts))
"""


@pytest.fixture(scope="module")
def bare_interpreter_verdicts() -> dict[str, dict[str, str]]:
    # -S: no site-packages, so neither pytest nor an installed kiro_crew is importable.
    result = subprocess.run(
        [sys.executable, "-S", "-c", _BARE_INTERPRETER_PROBE],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.xdist_group(name=_BARE_INTERPRETER_GROUP)
def test_the_leaf_selector_imports_without_pytest_or_kiro_crew(bare_interpreter_verdicts) -> None:
    """CI's ``changes`` job runs ``leaf_test_scope.py`` with no dependencies
    installed, and it imports this selector; the collector helper (which needs
    pytest and kiro_crew) must load on first use, not at import."""
    assert bare_interpreter_verdicts["leaf_import"]["error"] == ""


@pytest.mark.xdist_group(name=_BARE_INTERPRETER_GROUP)
def test_an_interpreter_without_pytest_fails_closed_with_its_name(
    bare_interpreter_verdicts,
) -> None:
    """A fresh worktree with no virtualenv runs the gate under a bare python3.
    Backend selection needs the collector helper, which needs pytest, so the gate
    must stop at exit 2 naming the interpreter, not crash with a traceback."""
    verdict = bare_interpreter_verdicts["fail_closed"]
    assert verdict["error"] == ""
    assert sys.executable in verdict["message"]
    assert "cannot import pytest" in verdict["message"]
    assert ".venv" in verdict["message"]


def test_the_selector_subtracts_exactly_what_the_hook_ignores(
    gate, request, monkeypatch, collect_ignore_helpers
) -> None:
    """One list, one platform rule: the selector's subtraction is the hook's verdict.

    Every path the selector would drop is one the real hook chain ignores at
    ``test/``, and every listed name is dropped -- asked through the conftest's
    registered hook rather than by re-reading the file, so the two readers cannot
    drift apart without this failing.
    """
    selector = importlib.import_module("run_scoped_tests")
    names = collect_ignore_helpers.platform_ignore_names("win32")
    assert names, "the Windows ignore list parsed to nothing"
    monkeypatch.setattr(collect_ignore_helpers, "PLATFORM_IGNORED", names)
    # Under CI's --file-shard-targets every unlisted path is skipped by design,
    # which would answer for the platform list here; lift it for this question.
    shards = request.config.pluginmanager.get_plugin("ci-file-shards")
    if shards is not None:
        monkeypatch.setattr(shards, "keep", None)
    test_dir = collect_ignore_helpers.TEST_DIR
    ihook = request.session.gethookproxy(test_dir)
    dropped = selector.platform_uncollected_targets()
    assert dropped == {f"test/{name}" for name in names}
    for rel in sorted(dropped):
        path = test_dir / rel[len("test/") :]
        assert ihook.pytest_ignore_collect(collection_path=path, config=request.config), rel
    assert not ihook.pytest_ignore_collect(collection_path=Path(__file__), config=request.config)


def test_a_windows_excluded_suite_is_not_re_enabled_by_the_related_set(
    gate, monkeypatch, collect_ignore_helpers, tmp_path: Path
) -> None:
    """The reported shape, with the real list: a suite the Windows list keeps out
    of every shard reaches pytest anyway when a change names it, matches its
    name, or references it, because the related set hands pytest explicit paths.
    Under the Windows list it must be absent; with no list it is selected.
    """
    selector = importlib.import_module("run_scoped_tests")
    names = collect_ignore_helpers.platform_ignore_names("win32")
    rel = f"test/{sorted(names)[0]}"
    assert (_REPO_ROOT / rel).is_file()
    (tmp_path / "test").mkdir()
    (tmp_path / rel).write_text("", encoding="utf-8")
    monkeypatch.setattr(collect_ignore_helpers, "PLATFORM_IGNORED", names)
    targets, verdict = selector.related_targets("backend", [rel], root=tmp_path)
    assert rel not in targets
    assert "not collected on this platform" in verdict
    monkeypatch.setattr(collect_ignore_helpers, "PLATFORM_IGNORED", frozenset())
    targets, _verdict = selector.related_targets("backend", [rel], root=tmp_path)
    assert rel in targets


# selection: a test that reaches a changed module through a facade
# (the re-export parser these reach is scripts/run_scoped_tests_facades.py)


def _facade_repo(tmp_path: Path) -> Path:
    """An owner module, a facade re-offering two of its names, and four tests.

    The facade uses both re-export spellings of this tree: an import kept with
    ``noqa: F401`` and an ``_EXPORTS_BY_OWNER`` table. ``plain`` is imported for
    the facade's own use, so a test naming it does not reach the owner.
    """
    root = tmp_path / "repo"
    pkg = root / "src" / "kiro_crew" / "parts"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "owner.py").write_text("HEADER_RE = 1\nLAZY = 2\nplain = 3\n", encoding="utf-8")
    (root / "src" / "kiro_crew" / "surface.py").write_text(
        "from kiro_crew.parts.owner import HEADER_RE  # noqa: F401\n"
        "from kiro_crew.parts.owner import plain\n"
        "from kiro_crew.parts import owner  # noqa: F401\n"
        "_EXPORTS_BY_OWNER = {'kiro_crew.parts.owner': ('LAZY',)}\n"
        "VALUE = plain\n",
        encoding="utf-8",
    )
    tests = {
        "test/test_pins_static.py": "from kiro_crew import surface\nPINNED = {'HEADER_RE': 'digest'}\n",
        "test/test_pins_lazy.py": "from kiro_crew import surface\nassert surface.LAZY\n",
        "test/test_uses_plain.py": "from kiro_crew import surface\nassert surface.plain\n",
        "test/test_other_name.py": "from kiro_crew import surface\nassert surface.VALUE\n",
    }
    for rel, text in tests.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


def test_a_test_pinning_a_re_exported_name_is_selected_for_its_owner(
    gate, tmp_path, monkeypatch, collect_ignore_helpers
) -> None:
    """A change to the owner selects the tests that name a name the facade
    re-offers from it, by either spelling, and not a test that only imports the
    facade or names what the facade merely uses."""
    selector = importlib.import_module("run_scoped_tests")
    monkeypatch.setattr(collect_ignore_helpers, "PLATFORM_IGNORED", frozenset())
    root = _facade_repo(tmp_path)
    targets, verdict = selector.related_targets(
        "backend", ["src/kiro_crew/parts/owner.py"], root=root
    )
    assert "test/test_pins_static.py" in targets
    assert "test/test_pins_lazy.py" in targets
    assert "test/test_uses_plain.py" not in targets
    assert "test/test_other_name.py" not in targets
    assert "2 reaching a changed module through a facade" in verdict


def test_a_re_exported_submodule_is_not_a_name_the_package_defines(tmp_path) -> None:
    """``from kiro_crew.parts import owner`` binds a submodule, so a change to the
    package's ``__init__.py`` makes ``surface`` no facade of it."""
    selector = importlib.import_module("run_scoped_tests")
    root = _facade_repo(tmp_path)
    assert selector.facade_reexports(["src/kiro_crew/parts/__init__.py"], root) == {}


_OWNER = "src/kiro_crew/parts/owner.py"
_PACKAGE = "src/kiro_crew/parts/__init__.py"
_SURFACE = "src/kiro_crew/surface.py"
_RUNNER = "src/kiro_crew/parts/sub/runner.py"
_OWNER_DEFINES = {"HEADER_RE", "helper", "Store", "LAZY"}
_KEPT = "from kiro_crew.parts.owner import HEADER_RE"
_FILE_WIDE_F401 = {
    "setup.cfg": "[flake8]\nper-file-ignores =\n    src/kiro_crew/surface.py: E402,F401\n"
}
_LISTED_WITH_ANOTHER_FILE = {
    "setup.cfg": "[flake8]\nper-file-ignores =\n    src/kiro_crew/other.py, src/kiro_crew/surface.py: F401\n"
}
_COMPOSING_PACKAGE = {
    _PACKAGE: "from kiro_crew._facade_compose import compose as _compose\n"
    "def compose(namespace, owners):\n"
    "    _compose(namespace, owners)\n"
}


@pytest.mark.parametrize(
    ("facade", "source", "changed", "extra", "offered"),
    [
        pytest.param(
            _SURFACE, f"{_KEPT}  # noqa: F401\n", _OWNER, {}, {"HEADER_RE"}, id="noqa-f401"
        ),
        pytest.param(
            _SURFACE,
            f"{_KEPT}  # noqa: E402,F401\n",
            _OWNER,
            {},
            {"HEADER_RE"},
            id="f401-after-a-code",
        ),
        pytest.param(
            _SURFACE,
            f"{_KEPT}  # noqa: E402, F401\n",
            _OWNER,
            {},
            {"HEADER_RE"},
            id="f401-after-a-space",
        ),
        pytest.param(_SURFACE, f"{_KEPT}  # noqa\n", _OWNER, {}, {"HEADER_RE"}, id="bare-noqa"),
        pytest.param(
            _SURFACE, f"{_KEPT}  # noqa: F4\n", _OWNER, {}, {"HEADER_RE"}, id="code-prefix"
        ),
        pytest.param(
            _SURFACE, f"{_KEPT}  # noqa: E402\n", _OWNER, {}, set(), id="noqa-without-f401"
        ),
        pytest.param(
            _SURFACE, f"{_KEPT}\n", _OWNER, _FILE_WIDE_F401, {"HEADER_RE"}, id="per-file-ignores"
        ),
        pytest.param(
            _SURFACE,
            f"{_KEPT}\n",
            _OWNER,
            _LISTED_WITH_ANOTHER_FILE,
            {"HEADER_RE"},
            id="per-file-list",
        ),
        pytest.param(
            _SURFACE,
            f"{_KEPT}\n__all__ = ['HEADER_RE']\n",
            _OWNER,
            {},
            {"HEADER_RE"},
            id="listed-in-all",
        ),
        pytest.param(
            _SURFACE,
            "_FORWARDS_BY_OWNER = {'kiro_crew.parts.owner': ('LAZY',)}\n",
            _OWNER,
            {},
            {"LAZY"},
            id="owner-keyed-table",
        ),
        pytest.param(
            _SURFACE,
            "from kiro_crew import _facade_mirror\n_OWNERS = ('kiro_crew.parts.owner',)\n",
            _OWNER,
            {},
            _OWNER_DEFINES,
            id="mirror-facade",
        ),
        pytest.param(
            _SURFACE,
            "from kiro_crew._facade_compose import compose\n"
            "from kiro_crew.parts import owner as _owner\n"
            "compose(globals(), (_owner,))\n",
            _OWNER,
            {},
            _OWNER_DEFINES,
            id="compose-facade",
        ),
        pytest.param(
            "src/kiro_crew/parts/mirror.py",
            "from kiro_crew import _facade_mirror\n_OWNERS = (f'{__package__}.owner',)\n",
            _OWNER,
            {},
            _OWNER_DEFINES,
            id="mirror-owner-f-string",
        ),
        pytest.param(
            _SURFACE,
            "from kiro_crew._facade_compose import compose\n"
            "from kiro_crew.parts import owner as _owner\n"
            "from kiro_crew import other as _other\n"
            "compose(globals(), (_other,))\n",
            _OWNER,
            {},
            set(),
            id="imported-but-not-an-owner",
        ),
        pytest.param(
            _SURFACE,
            "from kiro_crew import parts as _parts\n_parts.compose(globals(), ())\n",
            _OWNER,
            _COMPOSING_PACKAGE,
            _OWNER_DEFINES,
            id="composing-package",
        ),
        pytest.param(
            _SURFACE,
            "from kiro_crew import parts as _parts\nCOMPOSE = _parts.compose\n",
            _OWNER,
            _COMPOSING_PACKAGE,
            set(),
            id="composing-package-unused",
        ),
        pytest.param(
            _SURFACE,
            "from kiro_crew.parts import owner as _owner\n",
            _OWNER,
            {},
            set(),
            id="no-helper",
        ),
        pytest.param(
            _RUNNER,
            "from ..owner import HEADER_RE  # noqa: F401\n",
            _OWNER,
            {},
            {"HEADER_RE"},
            id="ancestor",
        ),
        pytest.param(
            _RUNNER,
            "from .. import HEADER_RE  # noqa: F401\n",
            _PACKAGE,
            {},
            {"HEADER_RE"},
            id="package",
        ),
    ],
)
def test_each_way_a_module_offers_a_changed_module_name_is_read(
    tmp_path, facade, source, changed, extra, offered
) -> None:
    """Every spelling of an offer this tree uses is read, an import the module only
    uses is not an offer, and a mirror or compose facade serves what its owner
    defines (not what the owner imports)."""
    selector = importlib.import_module("run_scoped_tests")
    files = {
        "src/kiro_crew/__init__.py": "",
        _PACKAGE: "HEADER_RE = 1\n",
        "src/kiro_crew/parts/sub/__init__.py": "",
        _OWNER: (
            "import os\n"
            "HEADER_RE = 1\n"
            "def helper():\n"
            "    return HEADER_RE\n"
            "class Store:\n"
            "    pass\n"
            "if os.name:\n"
            "    LAZY = 2\n"
        ),
        **extra,
        facade: source,
    }
    for rel, text in files.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    assert selector.facade_reexports([changed], tmp_path).get(facade, set()) == offered


def test_a_test_importing_from_a_package_facade_is_selected(
    gate, tmp_path, monkeypatch, collect_ignore_helpers
) -> None:
    """A package offers names through its ``__init__.py``, and a test reaches them by
    the package's own name, never by ``__init__``."""
    selector = importlib.import_module("run_scoped_tests")
    monkeypatch.setattr(collect_ignore_helpers, "PLATFORM_IGNORED", frozenset())
    root = tmp_path / "repo"
    files = {
        "src/kiro_crew/__init__.py": "",
        _PACKAGE: f"{_KEPT}  # noqa: F401\n",
        _OWNER: "HEADER_RE = 1\n",
        "test/test_by_dotted_name.py": "from kiro_crew.parts import HEADER_RE\n",
        "test/test_by_package_name.py": "from kiro_crew import parts\nassert parts.HEADER_RE\n",
    }
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    targets, _verdict = selector.related_targets("backend", [_OWNER], root=root)
    assert "test/test_by_dotted_name.py" in targets
    assert "test/test_by_package_name.py" in targets


def test_a_hook_module_change_selects_the_agent_surface_contract(
    gate, monkeypatch, collect_ignore_helpers, tmp_path: Path
) -> None:
    """The reported shape, on the real files: ``test_agent_refactor_contracts.py``
    pins the digest of ``_HOOK_HEADER_RE`` through ``kiro_crew.agent``, which
    re-offers it from ``agent_materialization/kiro_hooks.py``. An edit to that
    owner must select the contract test, or the local gate passes and CI fails."""
    selector = importlib.import_module("run_scoped_tests")
    monkeypatch.setattr(collect_ignore_helpers, "PLATFORM_IGNORED", frozenset())
    owner = "src/kiro_crew/agent_materialization/kiro_hooks.py"
    contract = "test/test_agent_refactor_contracts.py"
    for name in (owner, "src/kiro_crew/agent.py", contract, "setup.cfg"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_REPO_ROOT / name, tmp_path / name)
    targets, _verdict = selector.related_targets("backend", [owner], root=tmp_path)
    assert contract in targets

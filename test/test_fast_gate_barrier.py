"""The Fast Gate barrier: what `await-fast-gate` must guarantee for the split to be safe.

The cheap blocking gates live in ``.github/workflows/fast-gate.yml`` so that
two consumers can key on them before the expensive work starts: ci.yml's heavy jobs
wait through ``await-fast-gate``, and the five fork reviewers trigger on the
workflow's completion. A ``needs:`` edge cannot cross a workflow file, so that
barrier is a job that READS the other workflow's run -- and everything that makes a
read trustworthy has to be asserted, because none of it is enforced by GitHub.

Three properties, each of which fails silently rather than loudly if it regresses:

1. The barrier identifies the run by the full identity triple. A head SHA is not a
   unique key: two pull requests can carry the same head commit, and each gets its
   own Fast Gate run on it. Keyed on the SHA alone the barrier reads whichever run
   is newest -- possibly another PR's -- and releases this PR's matrix on a gate
   that never ran against its base. Raised as a blocking finding by GPT 5.6 on the
   commit that introduced the barrier.

2. The barrier fails CLOSED in every direction. A barrier that passes when it could
   not read its subject is worse than no barrier, because the matrix runs anyway
   and the log claims it was cleared to.

3. Every job that costs real runner time waits on it, and the jobs that must NOT
   wait on it still do not -- `changes` because it produces the outputs the gating
   conditions read, and the two coverage reporters because a skipped required check
   reads to GitHub as satisfied.
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from test_docs_gate_table_matches_fast_gate import fast_gate_source_gate_scripts

from kiro_crew.subprocess_utf8 import UTF8_TEXT

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CI = _REPO_ROOT / ".github" / "workflows" / "ci.yml"
_FAST_GATE = _REPO_ROOT / ".github" / "workflows" / "fast-gate.yml"
_BUILD = _REPO_ROOT / ".github" / "workflows" / "build.yml"

# The stdlib-only gates, each one step of the `source-gates` job, named by the
# script the step runs. Named explicitly rather than derived from the file, so
# a gate silently DROPPED during a future edit fails here. scrub-lint is gone:
# its replacement is the internal-content-scan check, which runs in its own
# workflow because it needs OIDC and a private ruleset, not a repo script.
_SOURCE_GATE_SCRIPTS = (
    "scripts/verify_vendor_manifest.py",
    "scripts/check_brand_name.py",
    "scripts/check_comment_history.py",
    "scripts/check_focus_cue.py",
    "scripts/check_emoji_icons.py",
    "scripts/check_feature_map.py",
    "scripts/check_changelog_history.py",
    "scripts/check_decisions_history.py",
    "scripts/check_builtin_skill_scope.py",
    "scripts/check_loop_bound_locks.py",
    "scripts/check_testpaths_coverage.py",
    "scripts/check_cwd_relative_repo_reads.py",
    "scripts/check_harness_parity.py",
    "scripts/check_memory_store_seam.py",
    "scripts/docs-lint.sh",
)
#: The one job that runs every stdlib-only gate as consecutive steps.
_SOURCE_GATES_JOB = "source-gates"
#: Run steps of that job which are not themselves a gate: the docs linter's
#: self-test, which fires its rules at planted defects in a throwaway tree and
#: so needs a step of its own. Every other gate self-tests inside its own step.
_SOURCE_GATE_SELF_TEST_STEPS = 1
# Every job in fast-gate.yml, in file order: the stdlib gates share one job so
# a push holds one runner slot for all fifteen instead of fifteen; the two
# pytest-backed ratchets keep their own because each installs the package.
# Explicit for the same reason as _SOURCE_GATE_SCRIPTS -- a job added without
# the push/variable clause would be the one job left running on a queue-landed
# push, and a file-derived list would admit it silently.
_FAST_GATE_JOBS = (
    _SOURCE_GATES_JOB,
    "static-ratchets",
    "flake-pattern-ratchet",
)
#: The condition every gate step carries so one red gate does not hide the
#: verdicts of the gates after it (the job still fails; see the workflow header).
_GATE_STEP_CONDITION = "${{ !cancelled() }}"

#: The actor GitHub records on the push the merge queue makes when it lands a group.
_QUEUE_ACTOR = "github.actor == 'github-merge-queue[bot]'"
#: The exact `if` clause that trims a job off the push path only on a queue-landed
#: push (the repository variable MERGE_QUEUE_ENABLED 'true' AND the queue as the
#: actor), and keeps it on every other push.
_PUSH_SKIP_CLAUSE = (
    "github.event_name != 'push' || vars.MERGE_QUEUE_ENABLED != 'true' "
    "|| github.actor != 'github-merge-queue[bot]'"
)
#: The exact clause under which the boot leg admits a push with no needs to lean on.
_PUSH_ADMIT_CLAUSE = (
    "github.event_name == 'push' && vars.MERGE_QUEUE_ENABLED == 'true' && " + _QUEUE_ACTOR
)
#: The exact run-level concurrency group of every workflow a push to main runs:
#: a group per COMMIT only on the queue-landed push, the per-ref group otherwise.
_PUSH_GROUP_EXPR = (
    "${{ " + _PUSH_ADMIT_CLAUSE + " && format('{0}-{1}', github.workflow, github.sha)"
    " || format('{0}-{1}', github.workflow, github.ref) }}"
)

#: The lint aggregate the heavy jobs wait for (RFC D2, "lint first").
_LINT_GATE = "lint-gate"
_BARRIER_PASSED = "needs.await-fast-gate.result == 'success'"
#: The two jobs the lint gate aggregates.
_LINT_JOBS = ("backend-lint", "frontend-lint")
#: Cheap jobs that deliberately do NOT wait for lint: lint-first saves the minutes
#: of heavy jobs, and holding a 10-minute check behind an 8-minute lint adds
#: latency to its own verdict for no saving.
_NOT_BEHIND_LINT: dict[str, str] = {
    "lockfile-engines-floor": "10-minute lockfile check; cheaper than the wait",
    "cfn-lint": "10-minute template lint; gives its own early verdict",
    "metrics-schema-history": "stdlib manifest diff against the base; seconds, no install",
    # Runs only when `lint-gate` is skipped on purpose: a docs-only pull
    # request has no code to lint, and this job is its whole test verdict.
    "docs-contract-tests": "docs-only pull requests skip lint-gate; this is their test lane",
    # These two hold the baselined ratchets. They are OFF the gate path
    # deliberately, and the trade is real: a ratchet failure does not SAVE the
    # matrix, it reds the pull request alongside it. What is bought is the
    # gate's wait -- behind `lint-gate`, the slowest ratchet would hold every
    # test shard for a verdict that is not part of the decision the gate makes. The split line is whether a failure makes a test
    # RESULT meaningless: a type error or a malformed import does, an over-cap
    # file or a missing `encoding=` does not.
    "backend-ratchets": "baselined ratchets; a failure reds the PR, not the matrix",
    "frontend-ratchets": "baselined ratchets; a failure reds the PR, not the matrix",
}
#: The ratchet siblings, which must mirror their source lint job's surface
#: condition exactly: a moved gate that stops inheriting it runs on diffs it
#: cannot apply to, or stops running on the diffs it exists for.
_RATCHET_SIBLINGS: dict[str, str] = {
    "backend-ratchets": "backend-lint",
    "frontend-ratchets": "frontend-lint",
}

#: A lint job that needs no job decides its surface in its first step, so its
#: sibling's `if:` is held to the condition that step mirrors.
#: backend_lint_scope.py says `lint=false` on exactly these two outputs' diffs;
#: test_backend_lint_scope.py holds it to `changes`' filters.
_IN_STEP_SURFACE: dict[str, str] = {
    "backend-lint": (
        "needs.changes.outputs.only_frontend != 'true' "
        "&& needs.changes.outputs.docs_only != 'true'"
    ),
}


def _source_surface_if(ci: dict, source: str) -> str:
    if source in _IN_STEP_SURFACE:
        assert "needs" not in ci["jobs"][source], source
        return _IN_STEP_SURFACE[source]
    return ci["jobs"][source]["if"]


_STATUS_FUNCTION = re.compile(r"\b(?:always|cancelled|failure|success)\(\)")


def _reaches_job(jobs: dict, job: str, target: str) -> bool:
    seen: set[str] = set()
    frontier = [job]
    while frontier:
        raw = jobs[frontier.pop()].get("needs") or []
        for parent in [raw] if isinstance(raw, str) else raw:
            if parent == target:
                return True
            if parent not in seen and parent in jobs:
                seen.add(parent)
                frontier.append(parent)
    return False


def _has_status_function(guard: str) -> bool:
    return bool(_STATUS_FUNCTION.search(guard))


def _evaluate_guard(guard: str, values: dict[str, str]) -> bool:
    """Evaluate the subset of GitHub expression syntax ci.yml's job `if:`s use.

    Every context reference (``needs.<job>.result``, ``needs.<job>.outputs.<k>``,
    ``github.<k>``, ``vars.<k>``) is replaced by its value from ``values`` (absent
    means ``''``, as on GitHub), so what is left is constants joined by
    ``&&`` / ``||`` / ``!(...)`` / ``==`` / ``!=`` / ``contains``, walked as a Python AST.
    """
    expr = guard.strip()
    if expr.startswith("${{") and expr.endswith("}}"):
        expr = expr[3:-2]
    expr = re.sub(
        r"\b(?:needs\.[\w-]+\.(?:result|outputs\.\w+)|github(?:\.\w+)+|vars\.\w+)",
        lambda m: repr(values.get(m.group(0), "")),
        expr,
    )
    expr = re.sub(
        r"contains\(fromJSON\('(\[[^\]]*\])'\),\s*('[^']*')\)",
        lambda m: f"({m.group(2)} in {m.group(1)})",
        expr,
    )
    expr = expr.replace("!cancelled()", "True").replace("&&", " and ").replace("||", " or ")
    expr = expr.replace("!(", " not (")

    def walk(node: ast.AST) -> object:
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.List):
            return [walk(item) for item in node.elts]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return not walk(node.operand)
        if isinstance(node, ast.BoolOp):
            parts = [bool(walk(value)) for value in node.values]
            return all(parts) if isinstance(node.op, ast.And) else any(parts)
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            left, right = walk(node.left), walk(node.comparators[0])
            op = node.ops[0]
            if isinstance(op, ast.Eq):
                return left == right
            if isinstance(op, ast.NotEq):
                return left != right
            if isinstance(op, ast.In):
                return left in right  # type: ignore[operator]
        raise AssertionError(f"unsupported expression in {guard!r}: {ast.dump(node)}")

    return bool(walk(ast.parse(f"({expr})", mode="eval")))


def _simulate_pull_request(
    ci: dict,
    surface: dict[str, str],
    forced: dict[str, str] | None = None,
    context: dict[str, str] | None = None,
) -> dict[str, str]:
    """Each job's result on a pull_request run, with GitHub's skip semantics.

    A job whose `if:` has no status function gets the implicit `success()`, which
    is true only when EVERY ancestor (not just each direct need) succeeded. A job
    that runs is taken to succeed unless ``forced`` names its result. ``context``
    adds or replaces context values (a repository variable, a job output).
    """
    jobs = ci["jobs"]
    forced = forced or {}

    def needs(job: str) -> list[str]:
        raw = jobs[job].get("needs") or []
        return [raw] if isinstance(raw, str) else list(raw)

    ancestors: dict[str, set[str]] = {}

    def ancestors_of(job: str) -> set[str]:
        if job not in ancestors:
            ancestors[job] = set()
            for parent in needs(job):
                ancestors[job] |= {parent} | ancestors_of(parent)
        return ancestors[job]

    results: dict[str, str] = {}
    values = {
        "github.event_name": "pull_request",
        "github.ref": "refs/pull/1/merge",
        **{f"needs.changes.outputs.{key}": value for key, value in surface.items()},
        **(context or {}),
    }
    pending = list(jobs)
    while pending:
        job = next(j for j in pending if all(p in results for p in needs(j)))
        pending.remove(job)
        guard = str(jobs[job].get("if") or "")
        runs = all(results[a] == "success" for a in ancestors_of(job))
        if guard:
            seen = {**values, **{f"needs.{p}.result": results[p] for p in needs(job)}}
            explicit = _evaluate_guard(guard, seen)
            runs = explicit if _has_status_function(guard) else runs and explicit
        results[job] = forced.get(job, "success") if runs else "skipped"
    return results


# DENY-BY-DEFAULT: every job in ci.yml must wait for the barrier unless it is
# exempt here for a reason that is not about cost. An enumeration of the jobs that
# MUST carry the edge goes stale the moment someone adds a job -- the new one would
# race the gates while this file stayed green, which is precisely the defect class
# this change harvested. Inverting it makes a new job fail until its author either
# wires the edge or records why it cannot have one.
# Must not reach the barrier at all, by any path.
_MUST_NOT_REACH: dict[str, str] = {
    "changes": (
        "produces the surface outputs every gating `if:` reads; behind the barrier "
        "those outputs are empty strings and each consumer silently flips"
    ),
    "await-fast-gate": "is the barrier",
    "cancel-superseded-run": (
        "cancels a push run whose Fast Gate run was evicted while await-fast-gate is "
        "still waiting; behind the barrier it would start only after the barrier had "
        "failed, and that failed check would stay red on the commit"
    ),
}

# These DO reach the barrier, unavoidably -- they consume the shards' artifacts. What
# protects them is not the absence of the dependency but a guard that still emits a
# verdict when an upstream is skipped, asserted in
# test_the_coverage_reporters_survive_a_gate_skipped_upstream below. Listing them here
# says "reaching the barrier is expected", not "unchecked".
_REACHES_BUT_SURVIVES_A_SKIP: dict[str, str] = {
    "coverage-gate": (
        "runs `if: !cancelled()` so a required check emits a real verdict -- GitHub "
        "reports a SKIPPED required check as satisfied, so a silent skip here would "
        "remove the coverage floor exactly when the barrier skips the shards"
    ),
    "frontend-coverage-merge": (
        "`!cancelled()` plus an explicit `!= 'skipped'` so a FAILED shard set still "
        "gets stitched while a skipped one does not produce an empty merge"
    ),
}

# These run BESIDE the barrier. They are what `lint-gate` aggregates, and
# `lint-gate` itself needs `await-fast-gate`, so every heavy job still waits for
# both verdicts; behind the barrier the two waits added up on the path to every
# test shard. test_the_lint_gate_still_needs_the_barrier pins the other half.
_RUNS_BESIDE_THE_BARRIER: dict[str, str] = {
    "backend-lint": "aggregated by lint-gate, which needs the barrier itself",
    "frontend-lint": "aggregated by lint-gate, which needs the barrier itself",
}

_EDGE_EXEMPT: dict[str, str] = {
    **_MUST_NOT_REACH,
    **_REACHES_BUT_SURVIVES_A_SKIP,
    **_RUNS_BESIDE_THE_BARRIER,
}


def _workflow(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def ci() -> dict:
    return _workflow(_CI)


@pytest.fixture(scope="module")
def fast_gate() -> dict:
    return _workflow(_FAST_GATE)


@pytest.fixture(scope="module")
def barrier_step(ci: dict) -> dict:
    steps = ci["jobs"]["await-fast-gate"]["steps"]
    # The job checks out .github/scripts (so the poll script is on disk) and
    # then runs it: a checkout step followed by the one run step. Pin that
    # shape so neither a dropped checkout nor a smuggled extra run step slips
    # through.
    assert len(steps) == 2, "the barrier is checkout + one run step; update if it grows"
    checkout, run_step = steps
    assert checkout.get("uses", "").startswith(
        "actions/checkout@"
    ), "the barrier must check out the script before running it"
    assert (
        checkout.get("with", {}).get("sparse-checkout") == ".github/scripts"
    ), "the checkout should fetch only .github/scripts"
    # The checkout uses the default ref (the merge ref on a pull_request) so
    # the script this job adds is present. A base-pinned ref would predate the
    # script and fail the step exit 127, and it would not make the barrier
    # fork-safe anyway: on a pull_request the fork supplies this step's run:/env:
    # too, so the real control against a forged barrier is approval + CODEOWNERS
    # (fork-workflow-guard.yml), not a checkout pin.
    ref = checkout.get("with", {}).get("ref", "")
    assert ref == "", (
        "the barrier checkout must use the default merge ref so the newly added "
        "script is present; a base pin predates it and fails exit 127"
    )
    assert "run" in run_step, "the second step runs the poll script"
    return run_step


# The poll body lives in a script so its whole control flow runs against a
# stubbed gh and a fake clock (test_await_fast_gate_poll.py). The step only
# NAMES the script, so the properties below are read out of the script file;
# the step itself owns the identity env and the one-line invocation, asserted
# below.
_SCRIPT = _REPO_ROOT / ".github" / "scripts" / "await-fast-gate.sh"
_CANCEL_SCRIPT = _REPO_ROOT / ".github" / "scripts" / "cancel-superseded-run.sh"

#: The one job allowed to hold actions:write, and the exact condition that keeps
#: it to a push to main the merge queue did not land.
_CANCEL_JOB = "cancel-superseded-run"
_CANCEL_IF = (
    "github.event_name == 'push' && github.ref == 'refs/heads/main' "
    "&& !(vars.MERGE_QUEUE_ENABLED == 'true' && github.actor == 'github-merge-queue[bot]')"
)


@pytest.fixture(scope="module")
def barrier_script() -> str:
    return _SCRIPT.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def cancel_script() -> str:
    return _CANCEL_SCRIPT.read_text(encoding="utf-8")


def _gh_api_calls(script: str) -> list[str]:
    """Every non-comment line of a script that invokes ``gh``.

    Any ``gh`` subcommand counts (``gh run cancel`` writes as surely as ``gh api``),
    so the callers can require each one to be a ``gh api`` with a named method.
    """
    return [
        ln
        for ln in script.splitlines()
        if re.search(r"(^|[\s(\"'$])gh\s", ln) and not ln.lstrip().startswith("#")
    ]


def _assert_push_to_main_reaches_exactly_the_macos_boot_leg(ci: dict) -> None:
    jobs = ci["jobs"]
    skipped_on_push = {
        name for name, spec in jobs.items() if _PUSH_SKIP_CLAUSE in str(spec.get("if", ""))
    }
    assert skipped_on_push == {
        "changes",
        "await-fast-gate",
        # Needs no job, so it carries the skip itself (test_backend_lint_scope.py).
        "backend-lint",
        "coverage-gate",
        "frontend-coverage-merge",
    }
    # A bare `!= 'push'` anywhere else would trim a job off the push path with
    # the variable unset, which is the state this contract keeps at full matrix.
    bare = {
        name
        for name, spec in jobs.items()
        if "github.event_name != 'push'" in str(spec.get("if", ""))
    }
    assert (
        bare == skipped_on_push
    ), f"push-skips not gated on MERGE_QUEUE_ENABLED: {bare - skipped_on_push}"

    for name, spec in jobs.items():
        if name in skipped_on_push or name == "e2e-boot-matrix":
            continue
        if name == _CANCEL_JOB:
            # Needs neither (it runs beside the barrier), so the queue-landed push
            # has to be trimmed by its own condition, which carries the same
            # variable clause the barrier's does.
            assert spec["if"] == _CANCEL_IF, spec.get("if")
            continue
        needs = spec.get("needs") or []
        direct_needs = {needs} if isinstance(needs, str) else set(needs)
        assert direct_needs & {"changes", "await-fast-gate"}, (
            f"{name} does not directly need changes or await-fast-gate, so a push "
            "could reach it after those jobs skip"
        )
        guard = str(spec.get("if", ""))
        if name == _LINT_GATE:
            # `!cancelled()` is what lets the gate run when a lint job is skipped,
            # so it must name the two skipped-on-push needs itself.
            for clause in ("needs.changes.result == 'success'", _BARRIER_PASSED):
                assert clause in guard, f"{name} can run on push without {clause!r}"
            continue
        if "always()" not in guard and "!cancelled()" not in guard:
            continue
        # An override is safe only while it still requires a direct need that the
        # queued push skips: the barrier, or a job behind it (checked by this loop).
        held = [
            parent
            for parent in direct_needs
            if parent in jobs
            and f"needs.{parent}.result == 'success'" in guard
            and (parent == "await-fast-gate" or _reaches_job(jobs, parent, "await-fast-gate"))
        ]
        assert held, f"{name} overrides the skipped dependency with {guard!r} and can run on push"

    boot = jobs["e2e-boot-matrix"]
    boot_guard = str(boot["if"])
    assert _PUSH_ADMIT_CLAUSE in boot_guard
    assert "!cancelled()" in boot_guard
    # Off the push path the boot leg waits for the lint gate like every heavy job.
    assert "needs.lint-gate.result == 'success'" in boot_guard
    # The admission is the whole conjunction, never a bare push: with the
    # variable unset a push must go through the needs like every other event.
    assert boot_guard.count("github.event_name == 'push'") == 1
    assert "(github.event_name == 'push' ||" not in boot_guard

    matrix_os = str(boot["strategy"]["matrix"]["os"])
    sides = matrix_os.split("||")
    assert (
        len(sides) == 3
    ), f"expected non-push / queue-on / queue-off matrix split, got: {matrix_os}"
    non_push_side, queue_on_side, queue_off_side = sides
    assert "github.event_name != 'push'" in non_push_side
    assert "vars.MERGE_QUEUE_ENABLED == 'true' && " + _QUEUE_ACTOR in queue_on_side
    assert "&&" not in queue_off_side, "the fallback literal must be unguarded"

    def platforms(side: str) -> list[str]:
        # The quoted literal, not the first bracket: the queue-landed side's
        # actor check, 'github-merge-queue[bot]', carries one ahead of it.
        start = side.index("'[") + 1
        end = side.index("]", start) + 1
        parsed = json.loads(side[start:end])
        assert isinstance(parsed, list) and all(isinstance(item, str) for item in parsed)
        return parsed

    non_push_platforms = platforms(non_push_side)
    queue_on_platforms = platforms(queue_on_side)
    queue_off_platforms = platforms(queue_off_side)
    assert non_push_platforms == ["ubuntu-latest", "windows-latest"]
    assert queue_on_platforms == ["macos-15"]
    assert queue_off_platforms == ["ubuntu-latest", "macos-15", "windows-latest"]
    assert not any("macos" in platform for platform in non_push_platforms)


class TestTheGatesLiveInTheGateWorkflow:
    @staticmethod
    def _gate_steps(fast_gate: dict) -> list[dict]:
        steps = fast_gate["jobs"][_SOURCE_GATES_JOB]["steps"]
        return [step for step in steps if "run" in step]

    def test_all_gates_are_in_fast_gate_and_none_left_in_ci(
        self, ci: dict, fast_gate: dict
    ) -> None:
        runs = "\n".join(str(step["run"]) for step in self._gate_steps(fast_gate))
        missing = [script for script in _SOURCE_GATE_SCRIPTS if script not in runs]
        assert not missing, f"gate(s) absent from fast-gate.yml's {_SOURCE_GATES_JOB}: {missing}"
        # The other direction matters just as much: a gate re-added to ci.yml would
        # run beside the matrix again, which is the arrangement this split removed.
        ci_runs = "\n".join(
            str(step.get("run", ""))
            for spec in ci["jobs"].values()
            for step in spec.get("steps") or []
        )
        strays = [script for script in _SOURCE_GATE_SCRIPTS if script in ci_runs]
        assert not strays, f"gate(s) back in ci.yml, racing the matrix again: {strays}"

    def test_every_gate_step_runs_unless_the_run_was_cancelled(self, fast_gate: dict) -> None:
        # One job, fifteen gates: without the condition the first red gate ends
        # the job and the author learns about the others one push at a time.
        # Exactly `!cancelled()`, not `always()`: a cancelled run (a superseding
        # push) must not keep spending its runner on gates nobody will read.
        for step in self._gate_steps(fast_gate):
            assert step.get("if") == _GATE_STEP_CONDITION, (
                f"gate step {step.get('name')!r} must carry {_GATE_STEP_CONDITION!r}, "
                f"got {step.get('if')!r}"
            )
            assert (
                "continue-on-error" not in step
            ), f"gate step {step.get('name')!r} is soft; a red gate must red the job"

    def test_the_gates_run_in_one_job(self, fast_gate: dict) -> None:
        # The point of the shared job: one runner slot per push for every
        # stdlib-only gate. A gate that grows back into a job of its own is a
        # slot the whole repository pays for on every push.
        pytest_jobs = [
            job
            for job, spec in fast_gate["jobs"].items()
            if any("pytest" in str(step.get("run", "")) for step in spec["steps"])
        ]
        assert set(pytest_jobs) == set(_FAST_GATE_JOBS) - {_SOURCE_GATES_JOB}, (
            "only the pytest-backed ratchets may hold a job of their own; "
            f"pytest jobs: {pytest_jobs}"
        )
        # The list this counts against is the job's own, so the count cannot be
        # cleared by extending the list: a name added here that the job does not
        # invoke fails the equality first.
        assert set(_SOURCE_GATE_SCRIPTS) == fast_gate_source_gate_scripts(), (
            "pinned gate list is not what source-gates enforces: pinned-only="
            f"{sorted(set(_SOURCE_GATE_SCRIPTS) - fast_gate_source_gate_scripts())} "
            f"job-only={sorted(fast_gate_source_gate_scripts() - set(_SOURCE_GATE_SCRIPTS))}"
        )
        # Exact, never a floor: a `>=` admits a gate smuggled in as one more
        # step of this job, which is the one way a gate can now arrive without
        # a job of its own to notice it.
        steps = len(self._gate_steps(fast_gate))
        expected = len(_SOURCE_GATE_SCRIPTS) + _SOURCE_GATE_SELF_TEST_STEPS
        assert steps == expected, (
            f"{_SOURCE_GATES_JOB} runs one step per gate plus "
            f"{_SOURCE_GATE_SELF_TEST_STEPS} self-test step; expected {expected} run "
            f"steps for {len(_SOURCE_GATE_SCRIPTS)} gates, found {steps}"
        )

    @pytest.mark.parametrize("job", tuple(_workflow(_FAST_GATE)["jobs"]))
    def test_every_gate_skips_only_the_queued_push(self, fast_gate: dict, job: str) -> None:
        # A `needs:` lets a failed sibling skip it and an `if:` lets a diff shape
        # dodge it. The ONE condition a gate may carry is the exact push/variable
        # clause: on a push the merge queue landed while MERGE_QUEUE_ENABLED is
        # 'true' the merge group already ran every gate on this tree, so the push
        # run skips whole -- and then neither this workflow nor ci.yml requests a
        # fleet slot on the queue-landed push path (only fleet-labelled jobs can be
        # orphaned; build.yml's matrix resolver and the heal-exempt ratchet
        # audit are what remain). Equality, not containment: an extra `&&` term is a way
        # to dodge, and `==`/`!=` swapped would skip every PR instead.
        spec = fast_gate["jobs"][job]
        assert "needs" not in spec, f"{job} gained a dependency and can now be skipped"
        assert (
            spec.get("if") == _PUSH_SKIP_CLAUSE
        ), f"{job} must carry exactly the push/variable clause, got {spec.get('if')!r}"

    def test_the_queued_push_run_is_all_skipped_not_failed(self, fast_gate: dict) -> None:
        # Job by job above, and here as a whole: the job list is pinned so a gate
        # ADDED without the clause (which would be the one job left running on the
        # queue-landed push, holding a fleet slot) fails, and so does one dropped.
        assert tuple(fast_gate["jobs"]) == _FAST_GATE_JOBS
        carrying = {
            name for name, spec in fast_gate["jobs"].items() if spec.get("if") == _PUSH_SKIP_CLAUSE
        }
        assert carrying == set(_FAST_GATE_JOBS)
        # No barrier or aggregate job exists to turn a skipped sibling into a
        # failure: nothing in the file has a `needs:` at all.
        assert not any("needs" in spec for spec in fast_gate["jobs"].values())

    def test_the_gate_workflow_matches_ci_triggers(self, ci: dict, fast_gate: dict) -> None:
        """Re-derived stronger: pin both workflows' complete, identical trigger dictionaries."""
        # `on` is a YAML 1.1 boolean, so PyYAML keys the trigger block on True.
        ci_on = dict(ci.get("on", ci.get(True)))
        fg_on = dict(fast_gate.get("on", fast_gate.get(True)))
        expected = {
            "push": {"branches": ["main", "release/**"]},
            "pull_request": {"branches": ["main", "release/**"]},
            "merge_group": {"types": ["checks_requested"]},
        }
        assert ci_on == expected
        # Fast Gate runs on a push too: with MERGE_QUEUE_ENABLED unset, ci.yml's
        # barrier consumes that run before the full push matrix.
        assert fg_on == expected, (
            "Fast Gate's triggers drifted from ci.yml's. A WIDER filter newly reviews "
            "fork PRs on bases CI never tests (the fork reviewers key on this workflow), and "
            "a NARROWER one leaves await-fast-gate waiting for a run that never starts."
        )
        assert list(fg_on) == list(expected), "keep the trigger order matching ci.yml"

    @pytest.mark.parametrize("path", [_CI, _FAST_GATE, _BUILD], ids=lambda p: p.name)
    def test_a_push_is_grouped_per_commit_only_when_the_queue_landed_it(self, path: Path) -> None:
        """Re-derived stronger: the exact concurrency block, on every workflow a push runs.

        With MERGE_QUEUE_ENABLED unset a push runs the FULL matrix, so it must keep
        today's per-ref group: one running plus one pending, later pushes evict the
        pending one. A per-SHA group there would let N concurrent main matrices hold
        2N hosted macOS jobs with nothing evicting or queueing them. Only the trimmed
        queue-landed push (one macOS leg per commit) earns a group per commit.
        """
        assert _workflow(path)["concurrency"] == {
            "group": _PUSH_GROUP_EXPR,
            "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
        }
        # The variable gates the per-SHA arm only; the per-ref fallback is unguarded.
        sha_arm, _, ref_arm = _PUSH_GROUP_EXPR.partition(" || ")
        assert sha_arm.startswith("${{ " + _PUSH_ADMIT_CLAUSE + " && ")
        assert "github.sha" in sha_arm and "github.sha" not in ref_arm
        assert "vars." not in ref_arm and "github.ref" in ref_arm

    @pytest.mark.parametrize("path", [_CI, _FAST_GATE, _BUILD], ids=lambda p: p.name)
    def test_a_push_the_queue_did_not_make_runs_as_if_the_variable_were_unset(
        self, path: Path
    ) -> None:
        """With MERGE_QUEUE_ENABLED 'true', only a commit the merge queue landed was
        proven by a merge group. A direct push, or a merge made while the ruleset has
        the queue off, must take the full-matrix path the variable-unset push takes,
        so every job `if:` and step `env:` reading the variable answers for it exactly
        as for an unset variable, and differently only for the queue's own push."""

        def answer(expr: str, variable: str, actor: str) -> bool:
            return _evaluate_guard(
                expr,
                {
                    "github.event_name": "push",
                    "github.ref": "refs/heads/main",
                    "vars.MERGE_QUEUE_ENABLED": variable,
                    "github.actor": actor,
                },
            )

        reads: list[str] = []
        for job in _workflow(path)["jobs"].values():
            exprs = [job.get("if")] + [
                value
                for step in job.get("steps") or []
                for value in (step.get("env") or {}).values()
            ]
            reads += [str(expr) for expr in exprs if "vars.MERGE_QUEUE_ENABLED" in str(expr)]
        assert reads, f"{path.name} reads MERGE_QUEUE_ENABLED in no job condition"
        for expr in reads:
            person, queue = "a-maintainer", "github-merge-queue[bot]"
            assert answer(expr, "true", person) == answer(expr, "", person), expr
            assert answer(expr, "true", queue) != answer(expr, "", queue), expr

    def test_a_push_to_main_reaches_exactly_the_macos_boot_leg(self, ci: dict) -> None:
        """Re-derived stronger: pin the push path job by job -- trimmed to the mac
        boot leg on a queue-landed push, the full matrix on every other push."""
        _assert_push_to_main_reaches_exactly_the_macos_boot_leg(ci)


class TestFastGatePythonRuntime:
    @staticmethod
    def _assert_runtime(spec: dict) -> None:
        steps = spec["steps"]
        setups = [
            i
            for i, step in enumerate(steps)
            if step.get("uses", "").startswith("actions/setup-python@")
        ]
        assert len(setups) == 1, "expected exactly one Python setup"
        index = setups[0]
        setup = steps[index]
        assert setup["uses"] == (
            "actions/setup-python@5fda3b95a4ea91299a34e894583c3862153e4b97"
        ), "Python setup must use the pinned action"
        assert setup.get("with", {}).get("python-version") == "3.12", "expected Python 3.12"
        assert "if" not in setup, "Python setup must be unconditional"
        assert "continue-on-error" not in setup, "Python setup must be blocking"
        assert "continue-on-error" not in spec, "the runtime failure must fail the job"
        assert index > 0 and steps[index - 1].get("uses", "").startswith(
            "actions/checkout@"
        ), "Python setup must follow checkout"
        runs = [i for i, step in enumerate(steps) if "run" in step]
        assert runs and index < min(runs), "Python setup must precede every run step"

    @pytest.mark.parametrize("job", tuple(_workflow(_FAST_GATE)["jobs"]))
    def test_every_actual_job_sets_up_python_before_running(self, fast_gate: dict, job: str):
        self._assert_runtime(fast_gate["jobs"][job])

    @pytest.mark.parametrize(
        "defect",
        [
            "missing",
            "duplicate",
            "old-version",
            "unpinned",
            "late",
            "conditional",
            "soft-step",
            "soft-job",
        ],
    )
    def test_runtime_contract_rejects_broken_setup(self, defect: str) -> None:
        # Fresh workflow data keeps each mutation independent of the module fixture.
        spec = _workflow(_FAST_GATE)["jobs"][_SOURCE_GATES_JOB]
        self._assert_runtime(spec)
        steps = spec["steps"]
        setup = steps[1]
        if defect == "missing":
            steps.pop(1)
        elif defect == "duplicate":
            steps.insert(2, dict(setup))
        elif defect == "old-version":
            setup["with"]["python-version"] = "3.11"
        elif defect == "unpinned":
            setup["uses"] = "actions/setup-python@v7"
        elif defect == "late":
            steps.append(steps.pop(1))
        elif defect == "conditional":
            setup["if"] = "runner.environment == 'github-hosted'"
        elif defect == "soft-step":
            setup["continue-on-error"] = True
        else:
            spec["continue-on-error"] = True
        with pytest.raises(AssertionError):
            self._assert_runtime(spec)


class TestTheBarrierIdentifiesTheRightRun:
    def test_the_step_invokes_the_extracted_script(self, barrier_step: dict) -> None:
        # The poll is one script, called with the identity env and nothing else.
        # A step that grew an inline body again would defeat the extraction and
        # leave test_await_fast_gate_poll.py running a stale copy.
        assert barrier_step["run"].strip() == "bash .github/scripts/await-fast-gate.sh"

    def test_the_lookup_binds_branch_and_head_repository_not_just_the_sha(
        self, barrier_step: dict, barrier_script: str
    ) -> None:
        env, script = barrier_step["env"], barrier_script

        # The identity triple has to be available to the step at all...
        for var in ("SHA", "EVENT", "BRANCH", "HEAD_REPO"):
            assert var in env, f"the barrier no longer resolves {var}"
        # ...and every part of it has to reach the query or the selection.
        assert "head_sha=$SHA" in script
        assert "event=$EVENT" in script
        assert "branch=$BRANCH" in script, (
            "the run lookup dropped the branch filter: two PRs sharing a head commit "
            "would then read each other's Fast Gate verdict"
        )
        assert ".head_branch == $branch" in script, (
            "the branch match must be re-asserted on the selected run, not left to a "
            "server-side filter that could be ignored"
        )
        assert ".head_repository.full_name == $repo" in script, (
            "without the head-repository match, a fork pushing the same branch name at "
            "the same commit answers for this PR"
        )

    def test_the_sha_is_the_head_not_the_merge_commit(self, barrier_step: dict) -> None:
        # github.sha on a pull_request event is the ephemeral merge commit, which no
        # Fast Gate run is ever keyed to.
        sha = barrier_step["env"]["SHA"]
        assert "github.event.pull_request.head.sha" in sha
        assert "github.sha" in sha, "the push path still needs a sha"

    def test_the_run_is_selected_after_filtering_never_before(self, barrier_script: str) -> None:
        # Scoped to the jq program, not the whole script: the prose above it names
        # max_by(.id) while explaining why the order matters, and searching the raw
        # script would match that comment and "prove" the ordering from a sentence.
        selector = TestTheSelectorBehavesOnRealPayloadShapes._selector(barrier_script)
        select_at = selector.find(".head_repository.full_name == $repo")
        collapse_at = selector.find("max_by(.id)")
        assert select_at != -1, "the selector lost its head-repository match"
        assert collapse_at != -1, "the selector lost its collapse"
        assert select_at < collapse_at, (
            "max_by(.id) runs before the identity filter, so the NEWEST run wins "
            "regardless of whose it is -- the exact collision this guards"
        )


class TestTheBarrierFailsClosed:
    def test_all_three_unreadable_outcomes_exit_non_zero(self, barrier_script: str) -> None:
        script = barrier_script
        # A run that never appears, one that never completes, and one that completed
        # non-success are three distinct paths, and each must be an error exit.
        assert (
            script.count("::error::") >= 3
        ), "one of the barrier's failure paths stopped reporting an error"
        assert script.count("exit 1") >= 3, (
            "one of the barrier's failure paths stopped exiting non-zero -- a barrier "
            "that returns 0 when it could not confirm the gates clears the matrix on "
            "no evidence"
        )
        assert "exit 0" in script, "the success path must still release the matrix"

    def test_the_only_success_path_is_a_successful_conclusion(self, barrier_script: str) -> None:
        script = barrier_script
        head, _, tail = script.partition("success)")
        assert tail, "the conclusion case statement lost its success branch"
        # `exit 0` may appear only under that branch; anything earlier would release
        # the matrix before the conclusion was read.
        assert "exit 0" not in head, "the barrier can exit 0 before reading a conclusion"

    def test_the_budgets_are_bounded_and_the_job_has_a_timeout(
        self, ci: dict, barrier_script: str
    ) -> None:
        script = barrier_script
        assert "APPEAR_BUDGET=" in script and "TOTAL_BUDGET=" in script
        # The default is what a real runner uses (the seam form is
        # `${TOTAL_BUDGET:-720}`), so read the default, not an override. The job cap
        # has to outlast the poll budget, or the step is killed before it can report
        # its own fail-closed verdict and the job reports a timeout instead.
        total = int(script.split("TOTAL_BUDGET:-", 1)[1].split("}", 1)[0].strip())
        # A cancelled gate that never started is re-listed for up to SUPERSEDE_SLACK,
        # and a superseded push then spends up to CANCEL_WAIT more, waiting for
        # cancel-superseded-run to cancel the run.
        slack = int(script.split("\nSUPERSEDE_SLACK=", 1)[1].split("\n", 1)[0].strip())
        wait = int(script.split("\nCANCEL_WAIT=", 1)[1].split("\n", 1)[0].strip())
        cap_seconds = int(ci["jobs"]["await-fast-gate"]["timeout-minutes"]) * 60
        assert cap_seconds > total + slack + wait, (
            f"timeout-minutes ({cap_seconds}s) must exceed TOTAL_BUDGET ({total}s) plus "
            f"SUPERSEDE_SLACK ({slack}s) plus CANCEL_WAIT ({wait}s) so the step reports "
            "the verdict rather than being killed mid-poll"
        )

    def test_reading_another_workflows_runs_is_granted_explicitly(self, ci: dict) -> None:
        # Job-level permissions REPLACE the top-level grant, so actions:read has to be
        # restated here or the API read 404s and the barrier fails closed on every run.
        # Read and nothing more: the barrier runs on pull requests and merge groups, and
        # the one write a superseded push needs lives in the cancel job.
        # checks:read reads the commit's check-runs when the listing answers none.
        perms = ci["jobs"]["await-fast-gate"]["permissions"]
        assert perms == {"actions": "read", "checks": "read", "contents": "read"}

    def test_the_barrier_script_makes_no_write(self, barrier_script: str) -> None:
        # `gh api` with -f fields defaults to POST, so every call names its method,
        # and every one of them is a GET.
        calls = _gh_api_calls(barrier_script)
        assert calls, "found no gh call in the barrier script"
        assert all("gh api --method GET" in ln for ln in calls), calls
        for verb in ("POST", "PUT", "PATCH", "DELETE"):
            assert f"--method {verb}" not in barrier_script, verb
        assert "/cancel" not in barrier_script
        assert "rerun" not in barrier_script
        assert "RUN_ID" not in barrier_script, "the barrier has no use for its own run id"

    def test_the_probe_switch_can_only_end_the_script_non_zero(self, barrier_script: str) -> None:
        # SUPERSEDED_FILE turns a proven supersession into an immediate exit. That
        # exit is the fail-closed one, so a probe switch left set on the barrier
        # could only fail it, never release the matrix.
        body = barrier_script.split("on_superseded() {", 1)[1].split("\n}\n", 1)[0]
        probe = body.split('if [ -n "$SUPERSEDED_FILE" ]; then', 1)[1].split("fi", 1)[0]
        assert "exit 1" in probe and "exit 0" not in probe, probe
        assert "exit 0" not in body


class TestOnlyThePushOnlyCancelJobCanWrite:
    """The actions:write grant sits on one job that only a push to main starts.

    The barrier runs on every event, including same-repository pull requests and
    merge groups, so a write grant on it would reach code a branch can change. The
    cancel job is the only holder, its condition admits nothing but a push to main,
    and its script makes exactly one write: cancelling the run it is part of.
    """

    def test_the_workflow_default_stays_contents_read(self, ci: dict) -> None:
        assert ci["permissions"] == {"contents": "read"}

    def test_the_cancel_job_is_the_only_job_with_actions_write(self, ci: dict) -> None:
        writers = {
            name
            for name, spec in ci["jobs"].items()
            if (spec.get("permissions") or {}).get("actions") == "write"
            or spec.get("permissions") == "write-all"
        }
        assert writers == {_CANCEL_JOB}, writers

    def test_the_cancel_job_holds_exactly_actions_write_checks_and_contents_read(
        self, ci: dict
    ) -> None:
        # checks:read lets the probe make the barrier's own check-runs read.
        assert ci["jobs"][_CANCEL_JOB]["permissions"] == {
            "actions": "write",
            "checks": "read",
            "contents": "read",
        }

    def test_the_cancel_job_runs_only_on_a_push_to_main(self, ci: dict) -> None:
        guard = ci["jobs"][_CANCEL_JOB]["if"]
        assert guard == _CANCEL_IF
        # A conjunction only: one `||` would let a second event through.
        assert "||" not in guard
        # `push` also fires for release branches, so the guard's own
        # `refs/heads/main` test is what keeps this job off a release push.
        # PyYAML reads the bare key `on` as boolean True.
        triggers = ci.get(True) or ci.get("on") or {}
        assert triggers["push"] == {"branches": ["main", "release/**"]}
        assert "github.ref == 'refs/heads/main'" in guard

    def test_the_cancel_job_runs_beside_the_barrier_and_gates_nothing(self, ci: dict) -> None:
        assert "needs" not in ci["jobs"][_CANCEL_JOB]
        dependents = []
        for name, spec in ci["jobs"].items():
            needs = spec.get("needs") or []
            if _CANCEL_JOB in ([needs] if isinstance(needs, str) else needs):
                dependents.append(name)
        assert not dependents, f"{dependents} wait on the cancel job, which must gate nothing"

    def test_the_cancel_step_runs_the_cancel_script_with_its_own_run_id(self, ci: dict) -> None:
        steps = ci["jobs"][_CANCEL_JOB]["steps"]
        assert len(steps) == 2, "the cancel job is checkout + one run step"
        checkout, run_step = steps
        assert checkout["uses"].startswith("actions/checkout@")
        assert checkout["with"]["sparse-checkout"] == ".github/scripts"
        assert checkout["with"]["persist-credentials"] is False
        assert run_step["run"].strip() == "bash .github/scripts/cancel-superseded-run.sh"
        env = run_step["env"]
        assert env["RUN_ID"] == "${{ github.run_id }}"
        assert env["EVENT"] == "${{ github.event_name }}"
        assert env["SHA"] == "${{ github.sha }}"
        assert env["BRANCH"] == "${{ github.ref_name }}"
        assert env["HEAD_REPO"] == "${{ github.repository }}"
        assert "SUPERSEDED_FILE" not in env, "the script sets the probe switch itself"

    def test_the_barrier_step_carries_neither_the_run_id_nor_the_probe_switch(
        self, barrier_step: dict
    ) -> None:
        assert "RUN_ID" not in barrier_step["env"]
        assert "SUPERSEDED_FILE" not in barrier_step["env"]

    def test_the_cancel_script_makes_one_write_and_it_cancels_this_run(
        self, cancel_script: str
    ) -> None:
        calls = _gh_api_calls(cancel_script)
        assert (
            len(calls) == 1
            and 'gh api --method POST "repos/$REPO/actions/runs/$RUN_ID/cancel"' in calls[0]
        ), calls
        for verb in ("PUT", "PATCH", "DELETE"):
            assert f"--method {verb}" not in cancel_script, verb
        assert "rerun" not in cancel_script
        # It refuses to act anywhere but a push to main, whatever the job says.
        assert '"${EVENT:-}" != "push"' in cancel_script
        assert '"${BRANCH:-}" != "main"' in cancel_script

    def test_the_cancel_job_outlasts_the_probe_and_the_landing_wait(
        self, ci: dict, barrier_script: str, cancel_script: str
    ) -> None:
        total = int(barrier_script.split("TOTAL_BUDGET:-", 1)[1].split("}", 1)[0].strip())
        slack = int(barrier_script.split("\nSUPERSEDE_SLACK=", 1)[1].split("\n", 1)[0].strip())
        land = int(cancel_script.split("\nLAND_BUDGET=", 1)[1].split("\n", 1)[0].strip())
        cap_seconds = int(ci["jobs"][_CANCEL_JOB]["timeout-minutes"]) * 60
        assert cap_seconds > total + slack + land, (cap_seconds, total, slack, land)


class TestTheEdgeReachesEveryExpensiveJob:
    @staticmethod
    def _needs(ci: dict, job: str) -> list[str]:
        needs = ci["jobs"][job].get("needs") or []
        return [needs] if isinstance(needs, str) else list(needs)

    @classmethod
    def _waits_for_barrier(cls, ci: dict, job: str) -> bool:
        """Is the barrier reachable from this job through `needs`?

        Reachability, not a direct edge: coverage-combine needs backend-test, which
        carries the edge, so a red gate skips backend-test and coverage-combine skips
        with it. Requiring the edge on its own `needs:` would force either a redundant
        edge or an exemption -- and an exemption granted to a job that is in fact
        gated is how a genuine hole gets waved through later.
        """
        seen: set[str] = set()
        frontier = [job]
        while frontier:
            current = frontier.pop()
            for parent in cls._needs(ci, current):
                if parent == "await-fast-gate":
                    return True
                if parent not in seen and parent in ci["jobs"]:
                    seen.add(parent)
                    frontier.append(parent)
        return False

    def test_every_job_waits_for_the_barrier_unless_it_is_exempt(self, ci: dict) -> None:
        unguarded = [
            job
            for job in ci["jobs"]
            if job not in _EDGE_EXEMPT and not self._waits_for_barrier(ci, job)
        ]
        assert not unguarded, (
            f"job(s) in ci.yml start without the Fast Gate verdict: {sorted(unguarded)}. "
            "Add `await-fast-gate` to their `needs:`, or -- if one genuinely must run "
            "before the gates are known -- add it to _EDGE_EXEMPT with the reason."
        )

    def test_the_exemption_list_measures_something(self, ci: dict) -> None:
        # A stale exemption is how deny-by-default rots back into an allowlist: a
        # renamed job leaves an entry that exempts nothing while the real job goes
        # unchecked.
        stale = sorted(set(_EDGE_EXEMPT) - set(ci["jobs"]))
        assert not stale, f"_EDGE_EXEMPT names job(s) that no longer exist: {stale}"
        # And the inversion only means anything if it is actually guarding jobs.
        guarded = [job for job in ci["jobs"] if job not in _EDGE_EXEMPT]
        assert len(guarded) >= 10, (
            f"only {len(guarded)} job(s) are subject to the edge requirement; the "
            "exemption list has grown until the contract checks almost nothing"
        )

    def test_the_lint_gate_still_needs_the_barrier(self, ci: dict) -> None:
        # The lint jobs may skip the barrier only because the gate the heavy jobs
        # wait for does not: without this edge a Fast Gate red would release the
        # matrix as soon as lint passed.
        gate = ci["jobs"][_LINT_GATE]
        assert "await-fast-gate" in self._needs(ci, _LINT_GATE)
        assert _BARRIER_PASSED in str(gate["if"])
        for job in _RUNS_BESIDE_THE_BARRIER:
            assert job in self._needs(ci, _LINT_GATE), job

    @pytest.mark.parametrize("job", sorted(_MUST_NOT_REACH))
    def test_a_job_that_must_not_reach_the_barrier_does_not(self, ci: dict, job: str) -> None:
        # Load-bearing in the other direction: wiring the edge into `changes` breaks
        # every gating condition in a way that reads as extra safety. Checked
        # transitively, because inheriting the wait through a parent is just as fatal
        # as declaring it.
        assert not self._waits_for_barrier(
            ci, job
        ), f"{job} must not depend on the barrier -- {_MUST_NOT_REACH[job]}"

    @pytest.mark.parametrize("job", sorted(_REACHES_BUT_SURVIVES_A_SKIP))
    def test_a_reporter_that_reaches_the_barrier_can_survive_a_skip(
        self, ci: dict, job: str
    ) -> None:
        # These are allowed to reach it, so the guard is what has to be present: a
        # bare `success()` here turns a red gate into a SKIPPED required check, which
        # GitHub reports as satisfied.
        guard = str(ci["jobs"][job].get("if", ""))
        assert "always()" in guard or "!cancelled()" in guard, (
            f"{job} reaches the barrier but has no always()/!cancelled() guard, so a "
            f"red gate would skip it silently -- {_REACHES_BUT_SURVIVES_A_SKIP[job]}"
        )

    def test_the_coverage_reporters_survive_a_gate_skipped_upstream(self, ci: dict) -> None:
        # coverage-gate runs past a failed or skipped upstream (`!cancelled()`, never
        # the default success()) because GitHub reports a SKIPPED required check as
        # satisfied: without it, a red gate would skip the shards and take the
        # coverage floor with them. Only a cancelled RUN stops it.
        gate_if = str(ci["jobs"]["coverage-gate"]["if"])
        assert "!cancelled()" in gate_if
        assert "success()" not in gate_if
        # frontend-coverage-merge solves the mirror-image problem the other way: it
        # still runs when a shard FAILED (there is a report to stitch) but not when the
        # shards were skipped (there is not), so it cannot go red for a reason
        # unrelated to the gate the author has to fix.
        merge_if = str(ci["jobs"]["frontend-coverage-merge"]["if"])
        assert "!cancelled()" in merge_if
        assert "needs.frontend-test.result != 'skipped'" in merge_if


class TestTheSelectorBehavesOnRealPayloadShapes:
    """The assertions above pin the selector's TEXT. This one runs it.

    A jq program can contain every required clause and still pick the wrong run, so
    the extracted program is executed against payloads shaped like the real
    ``/actions/workflows/{id}/runs`` response.
    """

    _BRANCH = "feature/mine"
    _REPO = "kirodotdev/KiroCrew"

    @staticmethod
    def _selector(script: str) -> str:
        start = script.find("'[(.workflow_runs")
        assert start != -1, "could not locate the selector program in the barrier step"
        end = script.find("'", start + 1)
        assert end != -1
        return script[start + 1 : end]

    @staticmethod
    def _run(rid: int, branch: str, repo: str) -> dict:
        return {
            "id": rid,
            "head_branch": branch,
            "status": "completed",
            "conclusion": "success",
            "html_url": f"https://github.com/x/actions/runs/{rid}",
            "head_repository": {"full_name": repo},
        }

    def _select(self, script: str, payload: dict) -> int | None:
        if shutil.which("jq") is None:  # pragma: no cover - CI images ship jq
            pytest.skip("jq is not installed")
        proc = subprocess.run(
            [
                "jq",
                "-c",
                "--arg",
                "branch",
                self._BRANCH,
                "--arg",
                "repo",
                self._REPO,
                self._selector(script),
            ],
            input=json.dumps(payload),
            capture_output=True,
            check=True,
            # jq emits JSON, which is UTF-8 by specification, so its encoding is
            # knowable and pinning it is correct. Bare `text=True` would decode with
            # the locale code page -- the Windows ANSI page on the windows-latest
            # shard this test also runs on.
            **UTF8_TEXT,
        )
        chosen = json.loads(proc.stdout.strip())
        return chosen["id"] if isinstance(chosen, dict) else None

    def test_a_colliding_run_on_another_branch_is_refused(self, barrier_script: str) -> None:
        payload = {"workflow_runs": [self._run(900, "other/pr", self._REPO)]}
        assert self._select(barrier_script, payload) is None

    def test_a_fork_reusing_the_branch_name_is_refused(self, barrier_script: str) -> None:
        payload = {"workflow_runs": [self._run(901, self._BRANCH, "attacker/KiroCrew")]}
        assert self._select(barrier_script, payload) is None

    def test_a_newer_colliding_run_does_not_outrank_my_older_one(self, barrier_script: str) -> None:
        payload = {
            "workflow_runs": [
                self._run(904, self._BRANCH, self._REPO),
                self._run(999, "other/pr", self._REPO),
            ]
        }
        assert self._select(barrier_script, payload) == 904

    def test_my_own_rerun_collapses_to_the_newest(self, barrier_script: str) -> None:
        payload = {
            "workflow_runs": [
                self._run(905, self._BRANCH, self._REPO),
                self._run(906, self._BRANCH, self._REPO),
            ]
        }
        assert self._select(barrier_script, payload) == 906

    @pytest.mark.parametrize("payload", [{"workflow_runs": []}, {}])
    def test_an_empty_or_absent_list_yields_nothing_rather_than_erroring(
        self, barrier_script: str, payload: dict
    ) -> None:
        # The caller treats null as "keep waiting", so a jq error here would turn a
        # transient empty page into a hard failure on the first poll.
        assert self._select(barrier_script, payload) is None


class TestTheConclusionArmsBehaveOnRealConclusions:
    """The assertions above pin the case statement's TEXT. This one runs it.

    ``action_required`` is what GitHub reports for a fork run that is still awaiting
    maintainer approval, and it arrives with ``status=completed``. An arm order or a
    glob that swallowed it back into the terminal ``*)`` branch would put the matrix
    back at the mercy of which of the two pending runs a maintainer approves first,
    so the extracted arms are executed rather than only read.
    """

    _POLLING = "__barrier_would_poll_again__"
    _STATUS = "__barrier_status__="

    @staticmethod
    def _case(script: str) -> str:
        start = script.find('case "$conclusion" in')
        assert start != -1, "could not locate the conclusion case statement"
        end = script.find("esac", start)
        assert end != -1, "the conclusion case statement lost its esac"
        return script[start : end + len("esac")]

    def _exec(self, script: str, conclusion: str, cwd: Path) -> subprocess.CompletedProcess[str]:
        if shutil.which("sh") is None:  # pragma: no cover - CI images ship sh
            pytest.skip("no POSIX shell available")
        program = (
            "set -eu\n"
            'conclusion="$1"\n'
            'url="https://github.com/x/actions/runs/1"\n'
            # The raw API value at this point in the loop, so a rename is visible.
            'status="completed"\n'
            f"{self._case(script)}\n"
            # Reached only when no arm exited: the loop falls through to its
            # TOTAL_BUDGET check and sleeps for another poll. $status is what the
            # budget-spent message below the case interpolates, so it is reported
            # too rather than inspected as source text.
            f'printf "%s\\n" "{self._POLLING}"\n'
            f'printf "{self._STATUS}%s\\n" "$status"\n'
        )
        return subprocess.run(
            ["sh", "-c", program, "sh", conclusion],
            capture_output=True,
            # The program is shell text sliced out of ci.yml at runtime, so a
            # future arm could carry a relative-path write. Spawning in the
            # checkout would leave that file behind; tmp_path cannot.
            cwd=cwd,
            **UTF8_TEXT,
        )

    def _status_after(self, script: str, conclusion: str, cwd: Path) -> str:
        proc = self._exec(script, conclusion, cwd)
        assert proc.returncode == 0, proc.stderr
        line = [ln for ln in proc.stdout.splitlines() if ln.startswith(self._STATUS)]
        assert len(line) == 1, f"the case did not report a single $status: {proc.stdout!r}"
        return line[0][len(self._STATUS) :]

    def test_a_pending_fork_approval_keeps_polling_rather_than_failing(
        self, barrier_script: str, tmp_path: Path
    ) -> None:
        proc = self._exec(barrier_script, "action_required", tmp_path)
        assert proc.returncode == 0, proc.stderr
        assert self._POLLING in proc.stdout, (
            "action_required left the case with a non-zero exit instead of falling "
            "through to the TOTAL_BUDGET check, so a fork PR still loses its whole "
            "matrix to whichever of the two pending runs is approved first"
        )
        assert "::error::" not in proc.stdout

    def test_a_pending_fork_approval_names_the_state_it_waits_on(
        self, barrier_script: str, tmp_path: Path
    ) -> None:
        # The fail-closed message below the case interpolates $status, whose raw API
        # value here is "completed": left alone it reports a completed run as still
        # waiting and names no pending approval for the reader to act on. Asserted on
        # the value the shell actually leaves behind, not on the arm's source text,
        # so re-assigning the same "completed" back cannot satisfy it.
        status = self._status_after(barrier_script, "action_required", tmp_path)
        assert status != "completed", (
            "the action_required arm no longer renames $status, so the budget-spent "
            "error reads \"still 'completed'\" about a run nobody has judged"
        )
        assert "approval" in status.lower(), (
            "the renamed state does not name the pending approval, which is the one "
            f"thing the reader has to act on: {status!r}"
        )

    def test_success_still_releases_the_matrix(self, barrier_script: str, tmp_path: Path) -> None:
        proc = self._exec(barrier_script, "success", tmp_path)
        assert proc.returncode == 0, proc.stderr
        assert self._POLLING not in proc.stdout, "success no longer leaves the loop"

    @pytest.mark.parametrize(
        "conclusion",
        ["failure", "cancelled", "timed_out", "startup_failure", "neutral", "skipped"],
    )
    def test_every_other_conclusion_is_still_terminal(
        self, barrier_script: str, conclusion: str, tmp_path: Path
    ) -> None:
        proc = self._exec(barrier_script, conclusion, tmp_path)
        assert proc.returncode == 1, f"{conclusion} stopped failing closed"
        assert "::error::" in proc.stdout
        assert self._POLLING not in proc.stdout
        assert self._STATUS not in proc.stdout


class TestLintRunsBeforeTheHeavyJobs:
    """RFC D2: a push that fails lint must not start the heavy jobs."""

    @staticmethod
    def _needs(ci: dict, job: str) -> list[str]:
        needs = ci["jobs"][job].get("needs") or []
        return [needs] if isinstance(needs, str) else list(needs)

    @classmethod
    def _reaches(cls, ci: dict, job: str, target: str) -> bool:
        seen: set[str] = set()
        frontier = [job]
        while frontier:
            for parent in cls._needs(ci, frontier.pop()):
                if parent == target:
                    return True
                if parent not in seen and parent in ci["jobs"]:
                    seen.add(parent)
                    frontier.append(parent)
        return False

    def test_the_gate_aggregates_exactly_the_two_lint_jobs_behind_the_barrier(
        self, ci: dict
    ) -> None:
        gate = ci["jobs"][_LINT_GATE]
        assert gate["name"] == "Lint Gate"
        assert set(self._needs(ci, _LINT_GATE)) == {
            "changes",
            "await-fast-gate",
            *_LINT_JOBS,
        }
        for lint in _LINT_JOBS:
            assert _LINT_GATE not in self._needs(ci, lint), "a lint job cannot wait on its gate"
            assert not self._reaches(ci, lint, _LINT_GATE), lint

    def test_the_gate_runs_only_when_both_lint_jobs_passed_or_were_not_needed(
        self, ci: dict
    ) -> None:
        guard = str(ci["jobs"][_LINT_GATE]["if"])
        for lint in _LINT_JOBS:
            assert (
                f"""contains(fromJSON('["success","skipped"]'), needs.{lint}.result)""" in guard
            ), (lint, guard)
        # A failed or cancelled lint job SKIPS the gate (one red: the lint job),
        # it never turns the gate itself red. The gate's one `exit 1` is the AI
        # review hold's, in the last step, keyed on the hold it read.
        assert "failure" not in guard
        steps = ci["jobs"][_LINT_GATE]["steps"]
        assert "exit 1" not in json.dumps(steps[:-1])
        assert steps[-1]["env"] == {"HOLD": "${{ steps.read.outputs.hold }}"}

    def test_every_heavy_job_waits_for_the_gate(self, ci: dict) -> None:
        # Jobs that must NOT wait: the barrier and surface detection feed the gate,
        # the lint jobs are what it waits for, the cancel job is a push-only helper,
        # and the two cheap checks are named in _NOT_BEHIND_LINT.
        exempt = {
            "changes",
            "await-fast-gate",
            "cancel-superseded-run",
            *_LINT_JOBS,
            *_NOT_BEHIND_LINT,
        }
        # Reporters that consume the shards reach the gate through them.
        reporters = {"coverage-combine", "coverage-gate", "frontend-coverage-merge"}
        unguarded = [
            job
            for job in ci["jobs"]
            if job not in exempt
            and job not in reporters
            and job != _LINT_GATE
            and _LINT_GATE not in self._needs(ci, job)
        ]
        assert not unguarded, (
            f"job(s) start without waiting for the lint gate: {sorted(unguarded)}. Add "
            f"`{_LINT_GATE}` to their `needs:`, or list them in _NOT_BEHIND_LINT with the reason."
        )
        for job in reporters:
            assert self._reaches(ci, job, _LINT_GATE), job
        for job in _NOT_BEHIND_LINT:
            assert job in ci["jobs"], f"_NOT_BEHIND_LINT names a job that is gone: {job}"
            assert _LINT_GATE not in self._needs(ci, job), job

    @pytest.mark.parametrize(("sibling", "source"), sorted(_RATCHET_SIBLINGS.items()))
    def test_a_ratchet_sibling_is_off_the_gate_and_keeps_its_source_condition(
        self, ci: dict, sibling: str, source: str
    ) -> None:
        """The sibling must not feed the gate, and must gate on the same surface.

        Two failures this catches, both silent. Wiring a sibling back into
        `lint-gate` (or behind it) undoes the whole change and nothing else
        would report it. Letting its `if:` drift from its source lint job's is
        worse: the gates it holds read one surface's files, so a sibling that
        runs on the other surface judges a tree it cannot apply to, and one that
        stops running on its own surface goes quiet -- a skipped job still
        writes a green check run, so nothing downstream notices the gate left.
        """
        assert _LINT_GATE not in self._needs(ci, sibling)
        assert not self._reaches(ci, sibling, _LINT_GATE), (
            f"{sibling} reaches {_LINT_GATE}, so the gate still waits on it "
            "transitively and moving its gates bought nothing"
        )
        assert sibling not in self._needs(ci, _LINT_GATE)
        assert ci["jobs"][sibling]["if"] == _source_surface_if(ci, source), (
            f"{sibling} no longer carries {source}'s surface condition; its gates "
            "would run on a diff they cannot apply to, or stop running on the "
            "diff they exist for"
        )
        # The barrier still applies: these are not a way around the Fast Gate.
        assert "await-fast-gate" in self._needs(ci, sibling)

    def test_the_heavy_jobs_do_not_override_the_skip(self, ci: dict) -> None:
        # A heavy job carrying `always()` / `!cancelled()` would run on a skipped
        # gate unless it also requires the gate's success. Only the jobs that fail
        # closed on skips may omit that, and each is checked.
        fail_closed = {_LINT_GATE, "coverage-gate", "frontend-coverage-merge"}
        for job, spec in ci["jobs"].items():
            guard = str(spec.get("if", ""))
            if job in fail_closed or not ("always()" in guard or "!cancelled()" in guard):
                continue
            for parent in self._needs(ci, job):
                if parent == _LINT_GATE or self._reaches(ci, parent, _LINT_GATE):
                    assert (
                        f"needs.{parent}.result == 'success'" in guard
                    ), f"{job} can run behind a skipped {parent}: {guard!r}"

    def test_no_job_behind_a_lint_job_relies_on_the_implicit_success(self, ci: dict) -> None:
        # GitHub's implicit `success()` reads EVERY ancestor, not only the direct
        # needs, so a lint job skipped on a one-surface diff skips the whole chain
        # behind a green gate. Each such job must say which results it needs.
        implicit = [
            job
            for job, spec in ci["jobs"].items()
            if job not in _LINT_JOBS
            and any(self._reaches(ci, job, lint) for lint in _LINT_JOBS)
            and not _has_status_function(str(spec.get("if", "")))
        ]
        assert not implicit, (
            f"job(s) behind a lint job have no status check in `if:`: {sorted(implicit)}. "
            "Add `!cancelled() && needs.<parent>.result == 'success'` for each direct need."
        )

    @pytest.mark.parametrize(
        ("surface", "runs", "skips"),
        [
            (
                {"only_backend": "true", "only_frontend": "false"},
                {
                    "backend-test",
                    "frontend-test",
                    "coverage-combine",
                    "real-adapter-contract",
                    "backend-test-kernel-lock-owner",
                    "backend-test-sandbox",
                    "backend-test-crew-container",
                    "backend-ratchets",
                },
                {"frontend-lint", "frontend-ratchets", "bundle-size", "frontend-coverage-merge"},
            ),
            (
                {"only_backend": "false", "only_frontend": "true"},
                {
                    "backend-test",
                    "frontend-test",
                    "bundle-size",
                    "frontend-coverage-merge",
                    "frontend-ratchets",
                },
                {
                    "backend-ratchets",
                    "coverage-combine",
                    "real-adapter-contract",
                    "backend-test-kernel-lock-owner",
                    "backend-test-sandbox",
                    "backend-test-crew-container",
                },
            ),
            (
                {"only_backend": "false", "only_frontend": "false"},
                {
                    "backend-test",
                    "frontend-test",
                    "coverage-combine",
                    "bundle-size",
                    "backend-ratchets",
                    "frontend-ratchets",
                },
                set(),
            ),
        ],
        ids=["backend-only", "frontend-only", "mixed"],
    )
    def test_each_surface_runs_its_shards_behind_the_gate(
        self, ci: dict, surface: dict[str, str], runs: set[str], skips: set[str]
    ) -> None:
        results = _simulate_pull_request(ci, surface)
        shared = {
            _LINT_GATE,
            # Runs on every surface: on a frontend-only diff its scope step ends it
            # green with no lint step run (test_backend_lint_scope.py).
            "backend-lint",
            "backend-test-windows",
            "backend-test-ipv6",
            "e2e",
            "integration",
            "electron-test",
            "pod-boot-windows",
            "coverage-gate",
        }
        ran = {job for job, result in results.items() if result == "success"}
        assert runs | shared <= ran, sorted((runs | shared) - ran)
        assert not skips & ran, sorted(skips & ran)

    @pytest.mark.parametrize("lint", _LINT_JOBS)
    def test_a_failed_lint_job_still_skips_every_heavy_job(self, ci: dict, lint: str) -> None:
        surface = {"only_backend": "false", "only_frontend": "false"}
        results = _simulate_pull_request(ci, surface, forced={lint: "failure"})
        assert results[_LINT_GATE] == "skipped"
        heavy = [
            job
            for job in ci["jobs"]
            if self._reaches(ci, job, _LINT_GATE) and job not in {"coverage-gate"}
        ]
        assert heavy
        ran = [job for job in heavy if results[job] == "success"]
        assert not ran, f"ran behind a red {lint}: {sorted(ran)}"
        # The one job that reports the red still runs and names lint.
        assert results["coverage-gate"] == "success"

    def test_the_coverage_gate_names_lint_when_lint_is_why_the_shards_are_skipped(
        self, ci: dict
    ) -> None:
        gate = ci["jobs"]["coverage-gate"]
        assert {"backend-lint", "frontend-lint"} <= set(self._needs(ci, "coverage-gate"))
        step = gate["steps"][0]
        assert step["env"]["BACKEND_LINT"] == "${{ needs.backend-lint.result }}"
        assert step["env"]["FRONTEND_LINT"] == "${{ needs.frontend-lint.result }}"
        body = step["run"]
        lint_at = body.index("lint did not pass")
        # The lint message comes before any check that would blame a skipped shard,
        # and after the surface-detection check (a lint result means nothing without it).
        assert body.index("surface detection (changes) never reported") < lint_at
        assert lint_at < body.index("frontend-test=$FE -- failing closed")
        assert lint_at < body.index("backend-test=$BE -- failing closed")
        assert "Backend Lint & Type Check" in body and "Frontend Lint & Type Check" in body


_DOCS_CONTRACT_FIRST_SHARD = "matrix.shard == 1"


def test_docs_contract_tests_always_runs_the_whole_electron_suite(ci: dict) -> None:
    # Electron specs read docs by computed paths the reader selector cannot
    # see, and `electron-test` skips on a docs-only pull request. The job is a
    # backend file-shard matrix; the Electron suite runs on exactly one leg,
    # whatever the selector picked.
    job = ci["jobs"]["docs-contract-tests"]
    assert 1 in job["strategy"]["matrix"]["shard"]
    steps = job["steps"]
    electron = [
        step
        for step in steps
        if step.get("working-directory") == "website/electron" and "npm test" in step.get("run", "")
    ]
    assert electron
    for step in electron:
        assert step.get("if") == _DOCS_CONTRACT_FIRST_SHARD
        assert step["env"]["ELECTRON_SKIP_BINARY_DOWNLOAD"] == "1"
    node = [step for step in steps if str(step.get("uses", "")).startswith("actions/setup-node@")]
    assert node
    for step in node:
        assert step.get("if") == _DOCS_CONTRACT_FIRST_SHARD
        assert "website/electron/package-lock.json" in step["with"]["cache-dependency-path"]
    seed = [step for step in steps if step.get("uses") == "./.github/actions/seed-node-tool-cache"]
    assert seed
    for step in seed:
        assert step.get("if") == _DOCS_CONTRACT_FIRST_SHARD
    vitest = [step for step in steps if "npx vitest run" in step.get("run", "")]
    assert vitest
    for step in vitest:
        assert step["if"].startswith(_DOCS_CONTRACT_FIRST_SHARD + " && ")


def test_docs_contract_tests_shards_the_backend_list_without_argv(ci: dict) -> None:
    # Positional test files bypass collect_ignore and make pytest walk a
    # file's directory once per argument (scripts/ci_file_shards.py), so the
    # selected list reaches pytest only through --file-shard-targets.
    job = ci["jobs"]["docs-contract-tests"]
    assert job["strategy"]["fail-fast"] is False
    shards = job["strategy"]["matrix"]["shard"]
    assert shards == list(range(1, len(shards) + 1))
    assert str(job["env"]["SHARD_COUNT"]) == str(len(shards))
    pytest_steps = [step for step in job["steps"] if "pytest" in step.get("run", "")]
    assert pytest_steps
    for step in pytest_steps:
        body = step["run"]
        assert "-p scripts.ci_file_shards" in body
        assert '--file-shard-targets="$BACKEND_FILE"' in body
        assert '--file-shards "$SHARD_COUNT" --file-shard ${{ matrix.shard }}' in body
        assert "-p scripts.ci_main_red_skip" in body
        assert step["env"]["CI_MAIN_RED_SKIP"] == "${{ needs.changes.outputs.main_red_skip }}"
        assert "mapfile" not in body and "targets[@]" not in body

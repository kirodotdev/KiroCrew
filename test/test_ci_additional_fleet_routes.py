"""Exercise actor/event routing and ensure malformed fleet copies are detected."""

from __future__ import annotations

import ast
import json

import pytest
import test_ci_fleet_routing_expression_parity as parity
import yaml

_REPO = "kirodotdev/KiroCrew"
_FORK = "contributor/KiroCrew"
_ACTORS = '["101", "202"]'
_EXPRESSIONS = {
    "push-pr": parity._CANONICAL_ROUTING_EXPR,
    "push": parity._CANONICAL_PUSH_EXPR,
    "push-dispatch": parity._CANONICAL_DISPATCH_EXPR,
    # Named for its workflow rather than its events, unlike the three above:
    # exactly one workflow uses it. Its non-fleet path takes the larger-runner
    # group, and the condition that makes that safe -- plus the rollback
    # trigger -- is in
    # test_the_ratchet_audit_route_reaches_the_group_on_its_non_fleet_path
    # below. The truth table alone does NOT pin that, since it reads its
    # expectation out of the expression under test, so that separate assertion
    # is what does.
    "ratchet-audit": parity._CANONICAL_DISPATCH_MERGE_GROUP_EXPR,
}


def _evaluate(expression: str, context: dict[str, object]) -> object:
    """Interpret the routing subset without executing expression text as Python.

    These fixtures use concrete strings, booleans, numbers and arrays, not Actions'
    loose numeric coercion. Unknown syntax or context fails, including on a dead branch.
    This is not a general Actions interpreter or remote execution evidence.
    """
    source = expression.removeprefix("${{").removesuffix("}}").strip()
    tree = ast.parse(source.replace("&&", " and ").replace("||", " or "), mode="eval")
    functions = {
        "fromJSON": json.loads,
        "contains": lambda values, value: value in values,
        "format": lambda template, *args: template.format(*args),
        # Actions compares case-insensitively.
        "startsWith": lambda value, prefix: value.lower().startswith(prefix.lower()),
    }

    def context_key(node):
        if isinstance(node, ast.Name):
            return node.id
        assert isinstance(node, ast.Attribute), ast.dump(node)
        return context_key(node.value) + "." + node.attr

    allowed = (
        ast.Expression,
        ast.BoolOp,
        ast.And,
        ast.Or,
        ast.Compare,
        ast.Eq,
        ast.Lt,
        ast.Constant,
        ast.Call,
        ast.Name,
        ast.Attribute,
        ast.Load,
    )
    keys = set(context)
    prefixes = {key.rsplit(".", depth)[0] for key in keys for depth in range(1, key.count(".") + 1)}
    for node in ast.walk(tree):
        assert isinstance(node, allowed), ast.dump(node)
        if isinstance(node, (ast.Attribute, ast.Name)):
            assert context_key(node) in keys | prefixes | functions.keys(), ast.dump(node)
        if isinstance(node, ast.Call):
            assert isinstance(node.func, ast.Name) and node.func.id in functions
            assert not node.keywords
        if isinstance(node, ast.Compare):
            assert len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.Lt))

    def visit(node):
        if isinstance(node, ast.Expression):
            return visit(node.body)
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Attribute):
            return context[context_key(node)]
        if isinstance(node, ast.BoolOp):
            value = visit(node.values[0])
            for operand in node.values[1:]:
                if (isinstance(node.op, ast.And) and not value) or (
                    isinstance(node.op, ast.Or) and value
                ):
                    return value
                value = visit(operand)
            return value
        if isinstance(node, ast.Compare):
            left, right = visit(node.left), visit(node.comparators[0])
            return left < right if isinstance(node.ops[0], ast.Lt) else left == right
        if isinstance(node, ast.Call):
            return functions[node.func.id](*(visit(arg) for arg in node.args))
        raise AssertionError(ast.dump(node))

    return visit(tree)


@pytest.mark.parametrize(
    "expression,expected",
    [
        ("'' || 'hosted'", "hosted"),
        ("'fleet' || fromJSON('invalid')", "fleet"),
        ("'' && fromJSON('invalid')", ""),
        ("'a' == 'b' && 'fleet' || 'hosted'", "hosted"),
        ("contains(fromJSON('[\"123\"]'), '12')", False),
        ("contains(fromJSON('[\"123\"]'), '123')", True),
        ("format('runner-{0}-{1}', '42', '2')", "runner-42-2"),
        ("startsWith('CodeBuild-x', 'codebuild-')", True),
        ("startsWith('ubuntu-latest', 'codebuild-')", False),
        ("99 < 100 && 'fleet' || 'group'", "fleet"),
        ("100 < 100 && 'fleet' || 'group'", "group"),
    ],
)
def test_expression_interpreter_operand_returns_and_short_circuit(expression, expected):
    assert _evaluate(expression, {}) == expected


@pytest.mark.parametrize(
    "expression",
    ["unknown('x')", "'x'.upper()", "[x for x in 'abc']", "'x' + 'y'", "'ok' || runner.os"],
)
def test_expression_interpreter_rejects_unknown_syntax_and_context(expression):
    with pytest.raises(AssertionError):
        _evaluate(expression, {})


@pytest.mark.parametrize("policy", _EXPRESSIONS)
@pytest.mark.parametrize(
    "action",
    ["opened", "synchronize", "edited", "reopened", "labeled", "unlabeled", "ready_for_review", ""],
)
@pytest.mark.parametrize(
    "event,repo,head,actor,actors,eligible_policies",
    [
        ("push", _REPO, "", "101", _ACTORS, {"push-pr", "push", "push-dispatch", "ratchet-audit"}),
        ("push", _REPO, "", "202", _ACTORS, {"push-pr", "push", "push-dispatch", "ratchet-audit"}),
        ("pull_request", _REPO, _REPO, "101", _ACTORS, {"push-pr"}),
        ("workflow_dispatch", _REPO, "", "101", _ACTORS, {"push-dispatch", "ratchet-audit"}),
        ("push", _FORK, "", "101", _ACTORS, set()),
        ("pull_request", _REPO, _FORK, "101", _ACTORS, set()),
        ("pull_request", _REPO, "", "101", _ACTORS, set()),
        ("pull_request", _FORK, _FORK, "101", _ACTORS, set()),
        ("push", _REPO, "", "999", _ACTORS, set()),
        ("pull_request", _REPO, _REPO, "999", _ACTORS, set()),
        ("workflow_dispatch", _REPO, "", "999", _ACTORS, set()),
        ("push", _REPO, "", "10", _ACTORS, set()),
        ("push", _REPO, "", "1010", _ACTORS, set()),
        ("push", _REPO, "", "", _ACTORS, set()),
        ("push", _REPO, "", "101", "", set()),
        ("pull_request", _REPO, _REPO, "101", "", set()),
        ("workflow_dispatch", _REPO, "", "101", "", set()),
        ("push", _REPO, "", "101", "[]", set()),
        ("schedule", _REPO, "", "101", _ACTORS, set()),
        ("issues", _REPO, "", "101", _ACTORS, set()),
        ("issue_comment", _REPO, "", "101", _ACTORS, set()),
        ("pull_request_target", _REPO, _REPO, "101", _ACTORS, set()),
        ("workflow_run", _REPO, _REPO, "101", _ACTORS, set()),
        ("workflow_call", _REPO, "", "101", _ACTORS, set()),
        ("merge_group", _REPO, "", "101", _ACTORS, {"ratchet-audit"}),
    ],
)
def test_actor_and_event_truth_table(
    policy, action, event, repo, head, actor, actors, eligible_policies
):
    context = {
        "github.repository": repo,
        "github.event_name": event,
        "github.event.action": action,
        "github.event.pull_request.head.repo.full_name": head,
        "github.actor_id": actor,
        "vars.CODEBUILD_ACTOR_IDS": actors,
        "github.run_id": "456",
        "github.run_attempt": "3",
    }
    eligible = policy in eligible_policies and (
        event != "pull_request" or action in {"opened", "synchronize"}
    )
    # The non-fleet destination is read off the policy's own expression rather
    # than hardcoded per policy, so a policy that moves to the group later is
    # covered here without touching this line, and one that has not moved still
    # asserts the hosted image. Dropping the fork branch from a moved policy
    # fails this assertion, which is the point: a group label is unreachable
    # from a fork, and a job asking for one there waits until GitHub cancels it.
    moved = parity._GROUP_THEN_HOSTED_TAIL in _EXPRESSIONS[policy]
    if eligible:
        expected = "codebuild-kirocrew-gha-linux-456-3"
    elif moved and repo == _REPO:
        expected = "kirocrew-linux-4-core"
    else:
        expected = "ubuntu-latest"
    assert _evaluate(_EXPRESSIONS[policy], context) == expected


_LINUX_FLEET = "codebuild-kirocrew-gha-linux-456-3"
_WINDOWS_FLEET = "codebuild-kirocrew-gha-windows-456-3 instance-size:large"
_LINUX_GROUP = "kirocrew-linux-4-core"
_WINDOWS_GROUP = "kirocrew-windows-4-core"
# (route, matrix values) -> where an admitted run goes, where every other run in this
# repository goes, and where a run executing in a fork goes. The last two are the
# destinations each job had before it gained the fleet, written out on purpose: a
# route may add the fleet in front of them and change nothing else.
_ROUTES_IN_FRONT_OF_AN_EARLIER_DESTINATION = {
    ("os-matrix", "ubuntu-latest"): (_LINUX_FLEET, _LINUX_GROUP, "ubuntu-latest"),
    ("os-matrix", "windows-latest"): (_WINDOWS_FLEET, _WINDOWS_GROUP, "windows-latest"),
    ("os-matrix", "macos-latest"): ("macos-latest", "macos-latest", "macos-latest"),
    ("hosted", ""): (_LINUX_FLEET, "ubuntu-latest", "ubuntu-latest"),
    ("hosted-22.04", ""): (_LINUX_FLEET, "ubuntu-22.04", "ubuntu-22.04"),
    ("slack-rs", "ubuntu-22.04"): (_LINUX_FLEET, "ubuntu-22.04", "ubuntu-22.04"),
    ("slack-rs", "macos-15"): ("macos-15", "macos-15", "macos-15"),
    ("client-py", "3.10"): (_LINUX_FLEET, "ubuntu-24.04", "ubuntu-24.04"),
    ("client-py", "3.12"): (_LINUX_FLEET, _LINUX_GROUP, "ubuntu-latest"),
}
_ROUTE_EXPRESSIONS = {
    "os-matrix": parity._CANONICAL_OS_MATRIX_EXPR,
    "hosted": parity._CANONICAL_HOSTED_TAIL_EXPR,
    "hosted-22.04": parity._CANONICAL_HOSTED_2204_EXPR,
    "slack-rs": parity._CANONICAL_SLACK_RS_EXPR,
    "client-py": parity._CANONICAL_CLIENT_PY_EXPR,
}


def test_the_route_table_covers_every_job_that_keeps_an_earlier_destination():
    assert set(_ROUTE_EXPRESSIONS.values()) == set(parity._INLINE_EXPRESSION_BY_JOB.values())
    assert {route for route, _ in _ROUTES_IN_FRONT_OF_AN_EARLIER_DESTINATION} == set(
        _ROUTE_EXPRESSIONS
    )


@pytest.mark.parametrize("route,leg", _ROUTES_IN_FRONT_OF_AN_EARLIER_DESTINATION)
@pytest.mark.parametrize(
    "event,action,repo,head,actor,actors,admitted",
    [
        ("pull_request", "opened", _REPO, _REPO, "101", _ACTORS, True),
        ("pull_request", "synchronize", _REPO, _REPO, "202", _ACTORS, True),
        ("push", "", _REPO, "", "101", _ACTORS, True),
        ("pull_request", "reopened", _REPO, _REPO, "101", _ACTORS, False),
        ("pull_request", "ready_for_review", _REPO, _REPO, "101", _ACTORS, False),
        ("pull_request", "labeled", _REPO, _REPO, "101", _ACTORS, False),
        ("pull_request", "opened", _REPO, _FORK, "101", _ACTORS, False),
        ("pull_request", "opened", _FORK, _FORK, "101", _ACTORS, False),
        ("pull_request", "opened", _REPO, _REPO, "999", _ACTORS, False),
        ("pull_request", "opened", _REPO, _REPO, "101", "", False),
        ("push", "", _FORK, "", "101", _ACTORS, False),
        ("schedule", "", _REPO, "", "101", _ACTORS, False),
        ("workflow_dispatch", "", _REPO, "", "101", _ACTORS, False),
        # Only client-py.yml declares the trigger.
        ("merge_group", "checks_requested", _REPO, "", "101", _ACTORS, None),
        ("merge_group", "checks_requested", _REPO, "", "999", _ACTORS, False),
    ],
)
def test_a_new_route_only_adds_the_fleet_for_admitted_runs(
    route, leg, event, action, repo, head, actor, actors, admitted
):
    fleet, here, in_a_fork = _ROUTES_IN_FRONT_OF_AN_EARLIER_DESTINATION[route, leg]
    context = {
        "github.repository": repo,
        "github.event_name": event,
        "github.event.action": action,
        "github.event.pull_request.head.repo.full_name": head,
        "github.actor_id": actor,
        "vars.CODEBUILD_ACTOR_IDS": actors,
        "github.run_id": "456",
        "github.run_attempt": "3",
        "matrix.os": leg,
        "matrix.runner": "ubuntu-24.04" if leg == "3.10" else "",
    }
    if admitted is None:
        admitted = route == "client-py"
    expected = fleet if admitted else here if repo == _REPO else in_a_fork
    assert _evaluate(_ROUTE_EXPRESSIONS[route], context) == expected


@pytest.mark.parametrize(
    "event,repo,pr_head,run_head,actor,actors,eligible",
    [
        # A same-repository PR head from a listed actor uses the fleet.
        ("pull_request_target", _REPO, _REPO, "", "101", _ACTORS, True),
        ("pull_request_target", _REPO, _REPO, "", "202", _ACTORS, True),
        # A fork head misses the fleet and takes the group; the workflow_run
        # field never stands in.
        ("pull_request_target", _REPO, _FORK, "", "101", _ACTORS, False),
        ("pull_request_target", _REPO, "", _REPO, "101", _ACTORS, False),
        # The merge-guard hold path misses the fleet and takes the group,
        # same-repo head or not.
        ("workflow_run", _REPO, "", _REPO, "202", _ACTORS, False),
        ("workflow_run", _REPO, _REPO, _REPO, "101", _ACTORS, False),
        ("workflow_run", _REPO, "", _FORK, "101", _ACTORS, False),
        # No head in the payload: the sweep's dispatch and a manual one.
        ("workflow_dispatch", _REPO, "", "", "101", _ACTORS, False),
        ("workflow_dispatch", _REPO, "", "", "41898282", _ACTORS, False),
        # Unlisted actor, missing or empty list, or another repository.
        ("pull_request_target", _REPO, _REPO, "", "999", _ACTORS, False),
        ("workflow_run", _REPO, "", _REPO, "999", _ACTORS, False),
        ("workflow_run", _REPO, "", _REPO, "101", "", False),
        ("pull_request_target", _REPO, _REPO, "", "101", "[]", False),
        ("pull_request_target", _FORK, _FORK, "", "101", _ACTORS, False),
        ("pull_request", _REPO, _REPO, "", "101", _ACTORS, False),
    ],
)
def test_readiness_route_truth_table(event, repo, pr_head, run_head, actor, actors, eligible):
    context = {
        "github.repository": repo,
        "github.event_name": event,
        "github.event.pull_request.head.repo.full_name": pr_head,
        "github.event.workflow_run.head_repository.full_name": run_head,
        "github.actor_id": actor,
        "vars.CODEBUILD_ACTOR_IDS": actors,
        "github.run_id": "456",
        "github.run_attempt": "3",
    }
    # Pinned here as literals, deliberately NOT read off the expression under
    # test the way the policy table above does it. This lane publishes the
    # repository's one required status and its workflow_run leg carries the
    # merge-guard hold, so moving any of these destinations has to be done on
    # purpose in two places; deriving the expectation from the constant would
    # let a future edit to both carry its own expectation along. Only a run
    # executing OUTSIDE this repository reaches the hosted image, because a
    # fork's own copy cannot reach an organization runner group.
    if eligible:
        expected = "codebuild-kirocrew-gha-linux-456-3"
    elif repo == _REPO:
        expected = "kirocrew-linux-4-core"
    else:
        expected = "ubuntu-latest"
    assert _evaluate(parity._CANONICAL_READINESS_EXPR, context) == expected


def test_readiness_never_checks_out_pr_code():
    """The fleet route rests on this: every checkout is the default branch."""
    workflow = yaml.safe_load(
        (parity._WORKFLOWS_DIR / "pr-readiness.yml").read_text(encoding="utf-8")
    )
    (job,) = workflow["jobs"].values()
    checkouts = [s for s in job["steps"] if "actions/checkout" in s.get("uses", "")]
    assert checkouts, "the disposition evaluator checkout must exist"
    for step in checkouts:
        assert step["with"]["ref"] == (
            "${{ github.event.repository.default_branch || github.ref_name }}"
        )
        assert step["with"]["persist-credentials"] is False


@pytest.mark.parametrize(
    "event,repo,pr_head,actor,actors,admitted",
    [
        # A same-repository head from a listed actor uses the fleet: this
        # policy names no event, so every `pull_request_target` action is in.
        ("pull_request_target", _REPO, _REPO, "101", _ACTORS, True),
        ("pull_request_target", _REPO, _REPO, "202", _ACTORS, True),
        # Executing here but not admitted.
        ("pull_request_target", _REPO, _REPO, "999", _ACTORS, False),
        ("pull_request_target", _REPO, _REPO, "101", "", False),
        ("pull_request_target", _REPO, _REPO, "101", "[]", False),
        # A fork pull request against this repository executes HERE, so the
        # group is reachable even though the head is a fork's.
        ("pull_request_target", _REPO, _FORK, "101", _ACTORS, False),
        # A fork running this workflow in its OWN repository cannot reach an
        # organization group. Dropping the middle branch's repository guard
        # fails this row, which is the point: a job asking there for a label
        # no runner carries waits out GitHub's pending limit.
        ("pull_request_target", _FORK, _FORK, "101", _ACTORS, False),
    ],
)
def test_sensitive_change_review_route_truth_table(event, repo, pr_head, actor, actors, admitted):
    context = {
        "github.repository": repo,
        "github.event_name": event,
        "github.event.pull_request.head.repo.full_name": pr_head,
        "github.actor_id": actor,
        "vars.CODEBUILD_ACTOR_IDS": actors,
        "github.run_id": "456",
        "github.run_attempt": "3",
    }
    # Read off the policy's own expression, the same way the shared truth table
    # above does, so rolling this policy back to the hosted tail needs no edit
    # here -- and so a dropped fork branch still fails the fork rows.
    moved = parity._GROUP_THEN_HOSTED_TAIL in parity._CANONICAL_BASE_ONLY_PR_EXPR
    if admitted:
        expected = "codebuild-kirocrew-gha-linux-456-3"
    elif moved and repo == _REPO:
        expected = "kirocrew-linux-4-core"
    else:
        expected = "ubuntu-latest"
    assert _evaluate(parity._CANONICAL_BASE_ONLY_PR_EXPR, context) == expected


@pytest.mark.parametrize("shape", ["no-actor", "wrong-fork", "literal-array", "folded"])
def test_parity_detector_rejects_corrupted_routes(tmp_path, monkeypatch, shape):
    expression = parity._CANONICAL_ROUTING_EXPR
    if shape == "wrong-fork":
        expression = expression.replace("head.repo.full_name ==", "head.repo.full_name !=")
    else:
        expression = expression.replace(parity._ACTOR_PREDICATE + " && ", "")
    value = ["codebuild-kirocrew-gha-linux-456-3"] if shape == "literal-array" else expression
    path = tmp_path / "fast-gate.yml"
    if shape == "folded":
        path.write_text(f"jobs:\n  gate:\n    runs-on: >-\n      {value}\n", encoding="utf-8")
    else:
        path.write_text(yaml.safe_dump({"jobs": {"gate": {"runs-on": value}}}), encoding="utf-8")
    monkeypatch.setattr(parity, "_all_workflow_files", lambda: [path])
    with pytest.raises(AssertionError, match="fleet routing expression drift"):
        parity.test_every_copy_of_the_routing_expression_matches_the_canonical_one()


@pytest.mark.parametrize(
    "filename,job_id",
    [
        ("code-review.yml", "autosde-rules"),
        ("code-review.yml", "inclusive-language"),
        ("pr-hygiene.yml", "pr-hygiene"),
        ("code-review.yml", "sast"),
        ("pr-merge-conflict-label.yml", "label"),
        ("build-wheel.yml", "build-wheel"),
        ("dependency-vulnerability.yml", "audit-production-dependencies"),
        ("pr-readiness.yml", "readiness"),
        ("codeql.yml", "analyze"),
        ("codeql.yml", "docs-only"),
        ("denial-differential.yml", "denial-differential"),
        ("security-scope-review.yml", "diff"),
        ("security-scope-review.yml", "validate"),
        ("security-scope-review.yml", "adjudicate"),
        ("adoption-pin-verify.yml", "verify"),
        ("client-py.yml", "test"),
        ("python-next.yml", "sweep"),
        ("python-next.yml", "tests"),
        ("crew-sdk.yml", "typescript"),
        ("crew-sdk.yml", "rust"),
        ("crew-ui.yml", "typescript"),
        ("channel-slack-rs.yml", "check"),
        ("channel-slack-rs.yml", "parity"),
        ("merged-readiness-audit.yml", "audit"),
    ],
)
def test_additional_routes_have_no_container_or_cloud_credential_steps(filename, job_id):
    path = parity._WORKFLOWS_DIR / filename
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    job = workflow["jobs"][job_id]
    assert job["runs-on"] == parity._expected_inline_expression(filename, job_id)
    assert "container" not in job
    assert "services" not in job
    assert job.get("permissions", workflow["permissions"]).get("id-token") != "write"
    for step in job["steps"]:
        assert "configure-aws-credentials" not in step.get("uses", "")
        assert "claude-code-action" not in step.get("uses", "")


def test_the_ratchet_audit_route_reaches_the_group_on_its_non_fleet_path():
    """`main-ratchet-audit.yml` takes the group label when the fleet declines it.

    `merge-queue-readiness.yml` polls this workflow and fails a merge group closed when
    a queued run outlasts its budget, so a capped group can hold merges. That is
    acceptable because no ruleset configures a merge queue, `ci.yml`, `fast-gate.yml`
    and `build.yml` already wait on the same cap, and an actor in `CODEBUILD_ACTOR_IDS`
    still takes the fleet. Before enabling a merge queue near the group's cap, restore
    the literal hosted tail on this constant.

    Pinned directly, not via the truth table above, which reads its expected value out
    of the expression under test.
    """
    assert parity._GROUP_THEN_HOSTED_TAIL in parity._CANONICAL_DISPATCH_MERGE_GROUP_EXPR, (
        "main-ratchet-audit.yml's non-fleet path is expected to take the "
        "kirocrew-runners group label, with the hosted image reachable only from a "
        "fork. Restoring the bare hosted tail is a rollback: do it deliberately, and "
        "before the merge queue is enabled rather than after."
    )


@pytest.mark.parametrize("filename", ["build-wheel.yml", "dependency-vulnerability.yml"])
def test_reusable_routes_keep_schedule_callers_off_the_fleet(filename):
    workflow = yaml.safe_load((parity._WORKFLOWS_DIR / filename).read_text(encoding="utf-8"))
    assert "workflow_call" in workflow.get("on", workflow.get(True))
    for caller in ("nightly.yml", "release.yml"):
        parent = yaml.safe_load((parity._WORKFLOWS_DIR / caller).read_text(encoding="utf-8"))
        assert any(
            job.get("uses") == f"./.github/workflows/{filename}" for job in parent["jobs"].values()
        ), f"{caller} must exercise the reusable route"
    for job in workflow["jobs"].values():
        assert job["runs-on"] == parity._CANONICAL_PUSH_EXPR


# The resolver output each consumer tier reads, so a case asserts its own size suffix.
_CONSUMER_OUTPUT = {
    parity._CANONICAL_CONSUMER_EXPR: "linux_runner",
    parity._CANONICAL_CONSUMER_EXPR_LARGE: "linux_runner_large",
    parity._CANONICAL_WINDOWS_CONSUMER_EXPR: "windows_runner",
    parity._CANONICAL_HOSTED_ONLY_CONSUMER_EXPR: "linux_runner",
}


@pytest.fixture(scope="module")
def ci_workflow() -> dict:
    """``ci.yml`` parsed once for the cases below, which only read it."""
    return yaml.safe_load((parity._WORKFLOWS_DIR / "ci.yml").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "job_id,os_leg,output",
    [
        (job_id, "ubuntu-latest", _CONSUMER_OUTPUT[expression])
        for (_, job_id), expression in sorted(parity._EXPECTED_RESOLVER_CONSUMER_JOBS.items())
        if expression in _CONSUMER_OUTPUT
    ]
    + [
        ("e2e-boot-matrix", "ubuntu-latest", "linux_runner_large"),
        ("e2e-boot-matrix", "windows-latest", "windows_runner"),
        ("new-test-stability", "ubuntu-latest", "linux_runner_large"),
        ("new-test-stability", "windows-latest", "windows_runner"),
    ],
)
def test_a_rerun_consumer_asks_for_its_own_attempts_fleet_label(
    ci_workflow, job_id, os_leg, output
):
    """Re-running one job is a new attempt that does not re-run `changes`.

    The resolver's outputs still name an earlier attempt, whose label CodeBuild does
    not reliably serve. At the resolver's own attempt a consumer asks for exactly
    what it emitted, size suffix included; at a later one, only the attempt moves.
    """
    runs_on = ci_workflow["jobs"][job_id]["runs-on"]
    outputs = {
        "linux_runner": "codebuild-kirocrew-gha-linux-456-1",
        "linux_runner_large": "codebuild-kirocrew-gha-linux-456-1 instance-size:large",
        "windows_runner": "codebuild-kirocrew-gha-windows-456-1 instance-size:large",
    }
    context = {f"needs.changes.outputs.{k}": v for k, v in outputs.items()}
    context.update({"github.run_id": "456", "matrix.os": os_leg, "github.repository": _REPO})
    context["github.event.pull_request.changed_files"] = 3
    assert _evaluate(runs_on, {**context, "github.run_attempt": "1"}) == outputs[output]
    assert _evaluate(runs_on, {**context, "github.run_attempt": "3"}) == outputs[output].replace(
        "-456-1", "-456-3"
    )


@pytest.mark.parametrize(
    "repo,resolved,changed_files,linux,windows",
    [
        (_REPO, "fleet", 99, _LINUX_FLEET + " instance-size:large", _WINDOWS_FLEET),
        # The fleet's 60-minute build timeout would cut a run this size.
        (_REPO, "fleet", 100, _LINUX_GROUP, _WINDOWS_GROUP),
        (_REPO, "group", 3, _LINUX_GROUP, _WINDOWS_GROUP),
        (_FORK, "hosted", 3, "ubuntu-latest", "windows-latest"),
    ],
)
def test_new_test_stability_takes_the_fleet_only_when_admitted_and_small(
    ci_workflow, repo, resolved, changed_files, linux, windows
):
    outputs = {
        "fleet": (_LINUX_FLEET + " instance-size:large", _WINDOWS_FLEET),
        "group": (_LINUX_GROUP, _WINDOWS_GROUP),
        "hosted": ("ubuntu-latest", "windows-latest"),
    }[resolved]
    runs_on = ci_workflow["jobs"]["new-test-stability"]["runs-on"]
    for leg, expected in (("ubuntu-latest", linux), ("windows-latest", windows)):
        context = {
            "github.repository": repo,
            "github.event.pull_request.changed_files": changed_files,
            "needs.changes.outputs.linux_runner_large": outputs[0],
            "needs.changes.outputs.windows_runner": outputs[1],
            "github.run_id": "456",
            "github.run_attempt": "3",
            "matrix.os": leg,
        }
        assert _evaluate(runs_on, context) == expected


@pytest.mark.parametrize("resolved", [_LINUX_GROUP, "ubuntu-latest", ""])
def test_the_real_venv_job_stays_hosted_when_the_fleet_declines_it(ci_workflow, resolved):
    """It never took the group, so an admission miss leaves it on ubuntu-latest."""
    context = {
        "needs.changes.outputs.linux_runner": resolved,
        "github.run_id": "456",
        "github.run_attempt": "3",
    }
    runs_on = ci_workflow["jobs"]["wheel-engine-real-venv"]["runs-on"]
    assert _evaluate(runs_on, context) == "ubuntu-latest"

"""Pin every inline fleet route and resolver consumer to its event policy.

Actor admission here is an availability decision: an unlisted actor or missing
repository variable gets a hosted runner, not a queued job the webhook rejects.
AWS webhook filtering remains the security boundary. Fast Gate computes this
inline because its gates must not depend on another job, and the only condition
they carry is the merge-queue push skip pinned below.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[1]
_WORKFLOWS_DIR = _REPO_ROOT / ".github" / "workflows"

# The one `if:` a Fast Gate job carries: skip a push to main only when the merge
# queue made it while the repository variable MERGE_QUEUE_ENABLED is 'true', when
# the merge group already ran the gate on that exact tree.
_FAST_GATE_PUSH_SKIP_CLAUSE = (
    "github.event_name != 'push' || vars.MERGE_QUEUE_ENABLED != 'true' "
    "|| github.actor != 'github-merge-queue[bot]'"
)

_ACTOR_PREDICATE = "contains(fromJSON(vars.CODEBUILD_ACTOR_IDS || '[]'), github.actor_id)"
# A route the fleet did not admit falls back TWICE. In this repository it takes the
# `kirocrew-runners` group label, off the enterprise-shared standard pool. A fork cannot
# reach an org runner group, so it stays hosted; a label no runner carries would queue
# until GitHub cancelled the job. The repository test here is separate from the one in
# fleet eligibility. Resolver-consumer constants skip this tail: an EMPTY resolver
# output means the resolver did not run, and hosted is the only safe answer.
_GROUP_THEN_HOSTED_TAIL = (
    "|| github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' "
    "|| 'ubuntu-latest' }}"
)
_CANONICAL_ROUTING_EXPR = (
    "${{ github.repository == 'kirodotdev/KiroCrew' && "
    + _ACTOR_PREDICATE
    + " && (github.event_name == 'push' || (github.event_name == 'pull_request' && "
    "(github.event.action == 'opened' || github.event.action == 'synchronize') && "
    "github.event.pull_request.head.repo.full_name == github.repository)) && "
    "format('codebuild-kirocrew-gha-linux-{0}-{1}', github.run_id, github.run_attempt) "
    + _GROUP_THEN_HOSTED_TAIL
)
# The same policy at LARGE fleet compute, for a lane the fleet's default would
# not hold. Derived from the expression above by substituting the label alone,
# so the ONLY difference either form can ever carry is the size suffix: a change
# to the shared policy reaches both, and a second hand-written copy cannot drift
# from it. `instance-size:large` is the suffix `ci.yml` and `build.yml` already
# emit from their resolvers, and it selects 8 vCPU / 15 GB against the default
# `BUILD_GENERAL1_MEDIUM`'s 4 vCPU / 7 GB.
_CANONICAL_ROUTING_EXPR_LARGE = _CANONICAL_ROUTING_EXPR.replace(
    "format('codebuild-kirocrew-gha-linux-{0}-{1}'",
    "format('codebuild-kirocrew-gha-linux-{0}-{1} instance-size:large'",
)
# The workflows the merge queue runs. A merge_group run's actor is the person
# who queued the pull request, so the same actor predicate admits it; the event
# is named so a merge group's jobs reach the fleet instead of falling to hosted.
_CANONICAL_MERGE_GROUP_ROUTING_EXPR = (
    "${{ github.repository == 'kirodotdev/KiroCrew' && "
    + _ACTOR_PREDICATE
    + " && (github.event_name == 'push' || github.event_name == 'merge_group' || "
    "(github.event_name == 'pull_request' && "
    "(github.event.action == 'opened' || github.event.action == 'synchronize') && "
    "github.event.pull_request.head.repo.full_name == github.repository)) && "
    "format('codebuild-kirocrew-gha-linux-{0}-{1}', github.run_id, github.run_attempt) "
    + _GROUP_THEN_HOSTED_TAIL
)
_CANONICAL_PUSH_EXPR = (
    "${{ github.repository == 'kirodotdev/KiroCrew' && "
    + _ACTOR_PREDICATE
    + " && github.event_name == 'push' && "
    "format('codebuild-kirocrew-gha-linux-{0}-{1}', github.run_id, github.run_attempt) "
    + _GROUP_THEN_HOSTED_TAIL
)
_CANONICAL_DISPATCH_EXPR = (
    "${{ github.repository == 'kirodotdev/KiroCrew' && "
    + _ACTOR_PREDICATE
    + " && (github.event_name == 'push' || github.event_name == 'workflow_dispatch') && "
    "format('codebuild-kirocrew-gha-linux-{0}-{1}', github.run_id, github.run_attempt) "
    + _GROUP_THEN_HOSTED_TAIL
)
# The sensitive-change gate runs only default-branch scripts, never PR code, so
# every pull_request_target event may use the fleet.
_CANONICAL_BASE_ONLY_PR_EXPR = (
    "${{ github.repository == 'kirodotdev/KiroCrew' && "
    + _ACTOR_PREDICATE
    + " && github.event.pull_request.head.repo.full_name == github.repository && "
    "format('codebuild-kirocrew-gha-linux-{0}-{1}', github.run_id, github.run_attempt) "
    + _GROUP_THEN_HOSTED_TAIL
)
# PR Readiness runs only default-branch code too. Only its pull_request_target
# runs use the fleet: workflow_run carries the in_progress merge-guard hold,
# and workflow_dispatch names no head to check. Both take the group label
# instead, which is what keeps this lane's bursts off the shared standard pool.
_CANONICAL_READINESS_EXPR = (
    "${{ github.repository == 'kirodotdev/KiroCrew' && "
    + _ACTOR_PREDICATE
    + " && github.event_name == 'pull_request_target' && "
    "github.event.pull_request.head.repo.full_name == github.repository && "
    "format('codebuild-kirocrew-gha-linux-{0}-{1}', github.run_id, github.run_attempt) "
    + _GROUP_THEN_HOSTED_TAIL
)
# The ratchet audit: push, manual dispatch, and the merge group, which is the
# integrated tree one step before it lands.
_CANONICAL_DISPATCH_MERGE_GROUP_EXPR = (
    "${{ github.repository == 'kirodotdev/KiroCrew' && "
    + _ACTOR_PREDICATE
    + " && (github.event_name == 'push' || github.event_name == 'workflow_dispatch' || "
    "github.event_name == 'merge_group') && "
    "format('codebuild-kirocrew-gha-linux-{0}-{1}', github.run_id, github.run_attempt) "
    + _GROUP_THEN_HOSTED_TAIL
)


def _admitted(expression: str) -> str:
    """The admission clause of a canonical route: everything before its label."""
    return expression.removeprefix("${{ ").split(" && format(", 1)[0]


_LINUX_ROUTE = "format('codebuild-kirocrew-gha-linux-{0}-{1}', github.run_id, github.run_attempt)"
_WINDOWS_LARGE_ROUTE = (
    "format('codebuild-kirocrew-gha-windows-{0}-{1} instance-size:large', "
    "github.run_id, github.run_attempt)"
)
_ADMITTED = _admitted(_CANONICAL_ROUTING_EXPR)
_GROUP_OR_HOSTED = _GROUP_THEN_HOSTED_TAIL.removeprefix("|| ").removesuffix(" }}")
# Each OS leg's destination off the fleet: its own platform's group label, hosted
# in a fork, and `matrix.os` itself for the macOS leg.
_OFF_FLEET_MATRIX = (
    "matrix.os == 'ubuntu-latest' && "
    "(github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' "
    "|| 'ubuntu-latest') || matrix.os == 'windows-latest' && "
    "(github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-windows-4-core' "
    "|| 'windows-latest') || matrix.os"
)
# The routes below share ci.yml's admission and put the fleet in front of the
# destination the job had before, so a run the fleet does not admit lands where it
# landed. Only that destination differs between them.
_CANONICAL_OS_MATRIX_EXPR = (
    f"${{{{ {_ADMITTED} && (matrix.os == 'ubuntu-latest' && {_LINUX_ROUTE} || "
    f"matrix.os == 'windows-latest' && {_WINDOWS_LARGE_ROUTE}) || {_OFF_FLEET_MATRIX} }}}}"
)
_CANONICAL_HOSTED_TAIL_EXPR = f"${{{{ {_ADMITTED} && {_LINUX_ROUTE} || 'ubuntu-latest' }}}}"
_CANONICAL_HOSTED_2204_EXPR = f"${{{{ {_ADMITTED} && {_LINUX_ROUTE} || 'ubuntu-22.04' }}}}"
_CANONICAL_SLACK_RS_EXPR = (
    f"${{{{ {_ADMITTED} && matrix.os == 'ubuntu-22.04' && {_LINUX_ROUTE} || matrix.os }}}}"
)
_CANONICAL_CLIENT_PY_EXPR = (
    f"${{{{ {_admitted(_CANONICAL_MERGE_GROUP_ROUTING_EXPR)} && {_LINUX_ROUTE} || "
    f"matrix.runner || ({_GROUP_OR_HOSTED}) }}}}"
)
# Jobs whose whole expression is not their workflow's default one.
_INLINE_EXPRESSION_BY_JOB = {
    ("denial-differential.yml", "denial-differential"): _CANONICAL_OS_MATRIX_EXPR,
    ("security-scope-review.yml", "adjudicate"): _CANONICAL_OS_MATRIX_EXPR,
    ("client-py.yml", "test"): _CANONICAL_CLIENT_PY_EXPR,
    ("crew-sdk.yml", "typescript"): _CANONICAL_HOSTED_TAIL_EXPR,
    ("crew-sdk.yml", "rust"): _CANONICAL_HOSTED_TAIL_EXPR,
    ("crew-ui.yml", "typescript"): _CANONICAL_HOSTED_TAIL_EXPR,
    ("codeql.yml", "docs-only"): _CANONICAL_HOSTED_TAIL_EXPR,
    ("merged-readiness-audit.yml", "audit"): _CANONICAL_HOSTED_TAIL_EXPR,
    ("channel-slack-rs.yml", "check"): _CANONICAL_SLACK_RS_EXPR,
    ("channel-slack-rs.yml", "parity"): _CANONICAL_HOSTED_2204_EXPR,
}

# These lanes take no fleet route: untrusted-content model execution,
# schedule/issue triggers, an isolation contract tied to hosted paths, or a
# tag-triggered release job whose capacity must not depend on the tagger. The
# scope-review generate job's action-code Write fence is one such
# path-sensitive contract; the release jobs are the capacity case, since the
# fleet's actor admission leaves any tagger outside CODEBUILD_ACTOR_IDS on the
# shared standard pool and the tagger rotates with the on-call.
_PERMANENT_EXCEPTIONS = {
    ("security-scope-review.yml", "generate"),
    ("security-scope-review.yml", "publish"),
    ("issue-summary.yml", "summarize"),
    ("issue-triage.yml", "triage"),
    ("ai-review-human-override.yml", "record"),
    ("disposition-deferral-check.yml", "validate-deferral"),
    ("nightly.yml", "version"),
    ("connections-l0.yml", "probe"),
    ("memory-benchmark.yml", "accept"),
    ("deferred-findings-audit.yml", "audit"),
    ("add-contributor.yml", "add"),
    ("ship-report.yml", "report"),
    ("first-principles-review.yml", "first-principles-review"),
    ("ux-review.yml", "ux-review"),
    ("design-review.yml", "design-review"),
    ("ci-runner-watchdog.yml", "watchdog"),
    ("release.yml", "version"),
    ("release.yml", "resolve-promotion"),
    ("release.yml", "stable-gate"),
    ("release.yml", "github-release"),
    ("release.yml", "record-promotion"),
    # Fork helpers. Fork work cannot reach the fleet at all: the `workflow_job`
    # webhook payload carries no fork indicator, so the AWS side cannot admit
    # it. None of these materializes fork code, and each one's `if` requires
    # head repo != github.repository, so a personal fork -- which cannot reach
    # an org runner group either -- never starts them.
    ("fork-internal-content-scan.yml", "fork-internal-content-scan"),
    ("fork-pr-description.yml", "describe"),
    ("fork-workflow-guard.yml", "guard"),
    ("fork-workflow-guard.yml", "strip-stale-override"),
    # The merge-path utility lanes (with `disposition-deferral-check` above): seconds of
    # work where a human waits to merge, so they run on the larger-runner group for
    # queue position. A runner may only be pinned for a job this set names.
    ("issue-gate.yml", "issue-gate"),
    ("issue-gate-retrigger.yml", "retrigger"),
    ("pr-size-override.yml", "record"),
    ("sensitive-change-review-comment.yml", "rerun"),
    # Scheduled lanes whose schedule event carries no live collaborator actor for
    # the AWS webhook allowlist to check, so a fleet dispatch would queue until it
    # was rejected. Neither fires on a pull request or declares merge_group.
    ("merge-queue-ruleset.yml", "check"),
    # The same no-actor reason, reached by a workflow_run completion rather than a
    # schedule: the event names the finished run, never a collaborator. It takes
    # the group by LABEL, not `group:`, because the trigger carries no
    # head-repository guard and a fork's own watched workflows fire it in the fork.
    ("scheduled-failure-watch.yml", "surface"),
    # Dispatch-only, and never fleet-routed. The allowlist reason above does not
    # apply: a workflow_dispatch does carry an actor, which is why pages.yml can
    # route one to the fleet through the same actor predicate.
    ("test-durations.yml", "refresh"),
    # Release and publish carve off the shared standard pool for latency, not
    # for an isolation contract: they are human-blocking and low-volume, and a
    # release cannot wait on a pool nobody here can expedite. Every one is
    # workflow_call, a v* tag push, workflow_dispatch, a published release
    # (publish-helm), or (publish-installer) a path-filtered push to main, so none
    # adds pull-request volume to the group.
    ("publish-cli.yml", "publish-cli"),
    ("publish-docker.yml", "publish-docker"),
    ("publish-helm.yml", "publish-helm"),
    ("publish-installer.yml", "publish-installer"),
    ("publish-linux.yml", "publish-linux"),
    ("publish-windows.yml", "publish-windows"),
    ("release.yml", "release-candidate-tests"),
    ("release.yml", "record-stable-promotion"),
}

# A permanent exception stays OFF the CodeBuild fleet but may run on the
# `kirocrew-runners` group: GitHub-hosted Ubuntu VMs with no fleet credentials, so the
# isolation contracts above hold. Pinned per job so drift to a third runner fails.
#
# `group:` resolves only inside the org, so a fork's copy waits forever; the LABEL
# spelling carries a fork fallback in its `||` leg. A lane a fork never runs may use either.
_GROUP_LABEL_EXPR = (
    "${{ github.repository == 'kirodotdev/KiroCrew' && "
    "'kirocrew-linux-4-core' || 'ubuntu-latest' }}"
)
_HOSTED_EXCEPTION_RUNNERS: dict[tuple[str, str], object] = {
    ("first-principles-review.yml", "first-principles-review"): {"group": "kirocrew-runners"},
    ("ux-review.yml", "ux-review"): {"group": "kirocrew-runners"},
    ("design-review.yml", "design-review"): {"group": "kirocrew-runners"},
    ("release.yml", "version"): {"group": "kirocrew-runners"},
    ("release.yml", "resolve-promotion"): {"group": "kirocrew-runners"},
    ("release.yml", "stable-gate"): {"group": "kirocrew-runners"},
    ("release.yml", "github-release"): {"group": "kirocrew-runners"},
    ("release.yml", "record-promotion"): {"group": "kirocrew-runners"},
    ("fork-internal-content-scan.yml", "fork-internal-content-scan"): {"group": "kirocrew-runners"},
    ("fork-pr-description.yml", "describe"): {"group": "kirocrew-runners"},
    ("fork-workflow-guard.yml", "guard"): {"group": "kirocrew-runners"},
    ("fork-workflow-guard.yml", "strip-stale-override"): {"group": "kirocrew-runners"},
    ("issue-summary.yml", "summarize"): _GROUP_LABEL_EXPR,
    ("issue-triage.yml", "triage"): _GROUP_LABEL_EXPR,
    # The AI-review override handler: same `issue_comment` trigger and the same
    # actor-allowlist reason for staying off the fleet as the two above.
    ("ai-review-human-override.yml", "record"): _GROUP_LABEL_EXPR,
    ("nightly.yml", "version"): _GROUP_LABEL_EXPR,
    ("ci-runner-watchdog.yml", "watchdog"): {"group": "kirocrew-runners"},
    ("merge-queue-ruleset.yml", "check"): {"group": "kirocrew-runners"},
    ("scheduled-failure-watch.yml", "surface"): _GROUP_LABEL_EXPR,
    # The publish lanes a fork can start (two nightly callees, and the chart
    # publish on a fork's own release or dispatch) take the LABEL spelling, for the
    # fork-fallback reason given above; the rest are repository-only.
    ("publish-cli.yml", "publish-cli"): _GROUP_LABEL_EXPR,
    ("publish-docker.yml", "publish-docker"): _GROUP_LABEL_EXPR,
    ("publish-helm.yml", "publish-helm"): _GROUP_LABEL_EXPR,
    ("publish-installer.yml", "publish-installer"): {"group": "kirocrew-runners"},
    ("publish-linux.yml", "publish-linux"): {"group": "kirocrew-runners"},
    ("publish-windows.yml", "publish-windows"): {"group": "kirocrew-runners"},
    ("release.yml", "release-candidate-tests"): {"group": "kirocrew-runners"},
    ("release.yml", "record-stable-promotion"): {"group": "kirocrew-runners"},
    # These dispatchable jobs use the group label upstream, but a personal
    # fork cannot reach the org group and must retain the hosted fallback.
    ("memory-benchmark.yml", "accept"): (
        "${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' || 'ubuntu-latest' }}"
    ),
    ("add-contributor.yml", "add"): (
        "${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' || 'ubuntu-latest' }}"
    ),
    ("connections-l0.yml", "probe"): (
        "${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' || 'ubuntu-latest' }}"
    ),
    ("deferred-findings-audit.yml", "audit"): (
        "${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' || 'ubuntu-latest' }}"
    ),
    ("ship-report.yml", "report"): (
        "${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' || 'ubuntu-latest' }}"
    ),
    ("test-durations.yml", "refresh"): (
        "${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' || 'ubuntu-latest' }}"
    ),
    # A personal fork cannot reach the org group; preserve its hosted fallback.
    ("issue-gate.yml", "issue-gate"): (
        "${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' "
        "|| 'ubuntu-latest' }}"
    ),
    ("issue-gate-retrigger.yml", "retrigger"): _GROUP_LABEL_EXPR,
    ("pr-size-override.yml", "record"): (
        "${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' "
        "|| 'ubuntu-latest' }}"
    ),
    ("disposition-deferral-check.yml", "validate-deferral"): (
        "${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' "
        "|| 'ubuntu-latest' }}"
    ),
    ("sensitive-change-review-comment.yml", "rerun"): (
        "${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' "
        "|| 'ubuntu-latest' }}"
    ),
    # The same-repo scope lane's credentialed job and its commenting one: a group
    # label is not a fleet route. The label form, not `group:`, because the workflow
    # fires on `pull_request` and a contributor's fork cannot reach an org group.
    ("security-scope-review.yml", "generate"): (
        "${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' || 'ubuntu-latest' }}"
    ),
    ("security-scope-review.yml", "publish"): (
        "${{ github.repository == 'kirodotdev/KiroCrew' && 'kirocrew-linux-4-core' || 'ubuntu-latest' }}"
    ),
}
_DEFAULT_HOSTED_EXCEPTION_RUNNER = "ubuntu-latest"

# Fixed expectations, never inferred from the workflow contents: a route
# silently removed or a new unreviewed fleet job must fail the inventory check.
_EXPECTED_ROUTED_JOBS = {
    ("fast-gate.yml", "source-gates"),
    ("fast-gate.yml", "static-ratchets"),
    ("fast-gate.yml", "flake-pattern-ratchet"),
    ("build.yml", "build-wheel"),
    ("build.yml", "desktop-matrix"),
    ("main-ratchet-audit.yml", "ratchet-gates"),
    ("main-ratchet-audit.yml", "frontend-ceiling"),
    ("main-ratchet-audit.yml", "bundle-ceiling"),
    ("main-ratchet-audit.yml", "report"),
    ("pages.yml", "build"),
    ("pages.yml", "deploy"),
    # PR Size, PR Scope, Cross-Platform Portability, Spec Touch and Screenshot
    # Evidence: read-only policies, one job, one fleet route. The licence gate keeps
    # its own job because it needs a write token.
    ("pr-policy.yml", "pr-policy"),
    ("dependency-review.yml", "license-gate"),
    ("macos-on-demand.yml", "decide"),
    ("ci.yml", "changes"),
    # Backend Lint needs no job, so it routes itself: the `changes` route at large
    # compute (_INLINE_LARGE_JOBS), not `changes`' resolver output.
    ("ci.yml", "backend-lint"),
    ("ci.yml", "await-fast-gate"),
    ("ci.yml", "cancel-superseded-run"),
    ("code-review.yml", "autosde-rules"),
    ("code-review.yml", "inclusive-language"),
    ("pr-hygiene.yml", "pr-hygiene"),
    ("code-review.yml", "sast"),
    ("pr-merge-conflict-label.yml", "label"),
    ("build-wheel.yml", "build-wheel"),
    ("dependency-vulnerability.yml", "audit-production-dependencies"),
    ("sensitive-change-review.yml", "sensitive-change-review"),
    ("pr-readiness.yml", "readiness"),
    # The reusable OIDC content scan. Its caller carries no `runs-on` of its
    # own, so this route is the whole lane's destination.
    ("internal-content-scan.yml", "scan"),
    ("codeql.yml", "analyze"),
    ("codeql.yml", "docs-only"),
    # The OS-matrix lanes: the Linux and Windows legs, never the macOS one.
    ("denial-differential.yml", "denial-differential"),
    ("security-scope-review.yml", "adjudicate"),
    # The scope lane's two other jobs that hold a read-only token.
    ("security-scope-review.yml", "diff"),
    ("security-scope-review.yml", "validate"),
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
}
_PUSH_ONLY_WORKFLOWS = {
    "release.yml",
    "pr-merge-conflict-label.yml",
    "build-wheel.yml",
    "dependency-vulnerability.yml",
}
_LARGE_INSTANCE_WORKFLOWS = {"codeql.yml"}
_DISPATCH_WORKFLOWS = {"pages.yml"}
_BASE_ONLY_PR_WORKFLOWS = {"sensitive-change-review.yml"}
_READINESS_WORKFLOWS = {"pr-readiness.yml"}
_DISPATCH_MERGE_GROUP_WORKFLOWS = {"main-ratchet-audit.yml"}
# The fleet-routed workflows that declare a `merge_group` trigger.
_MERGE_GROUP_WORKFLOWS = {"ci.yml", "fast-gate.yml", "build.yml", "client-py.yml"}
# Inline routes at LARGE compute in a workflow whose other inline routes are not:
# the workflow's own expression with the size suffix and nothing else changed.
_INLINE_LARGE_JOBS = {("ci.yml", "backend-lint"), ("python-next.yml", "tests")}
# Fleet-routed `workflow_call` callees that take the merge-group expression: a callee's
# `github.event_name` is its caller's. Kept apart because the trigger-parity check reads
# declared triggers, and a callee declares none.
_MERGE_GROUP_CALLEE_WORKFLOWS = {"internal-content-scan.yml"}
# merge_group-triggered workflows with no fleet route IN THIS FILE; a group label does
# not remove an entry. The content scan's caller is a bare `uses:` job; its route lives
# in the callee, which _MERGE_GROUP_CALLEE_WORKFLOWS pins.
_MERGE_GROUP_HOSTED_WORKFLOWS = {
    "merge-queue-readiness.yml",
    "internal-content-scan-gate.yml",
}


# Resolver consumers pin their complete expressions, including hosted fallbacks.
# Backend shards, backend lint, frontend tests and bundle size use large Linux
# compute; Windows and boot-matrix consumers pin their respective OS mappings.
# A literal fleet label must never bypass the shared actor/event/fork admission:
# a consumer spells one only when the resolver's output says the run was admitted.
# It spells it rather than reading the output because a one-job re-run is a new
# attempt that does not re-run `changes`, whose output names an earlier attempt.
def _fleet_or_resolved(output: str, label: str, hosted: str) -> str:
    return (
        f"startsWith({output}, 'codebuild-') && "
        f"format('{label}', github.run_id, github.run_attempt) || {output} || '{hosted}'"
    )


_LINUX_LABEL = "codebuild-kirocrew-gha-linux-{0}-{1}"
_LINUX_LARGE_LABEL = _LINUX_LABEL + " instance-size:large"
_WINDOWS_LARGE_LABEL = "codebuild-kirocrew-gha-windows-{0}-{1} instance-size:large"
_LINUX_CONSUMER = _fleet_or_resolved(
    "needs.changes.outputs.linux_runner", _LINUX_LABEL, "ubuntu-latest"
)
_LINUX_LARGE_CONSUMER = _fleet_or_resolved(
    "needs.changes.outputs.linux_runner_large", _LINUX_LARGE_LABEL, "ubuntu-latest"
)
_WINDOWS_CONSUMER = _fleet_or_resolved(
    "needs.changes.outputs.windows_runner", _WINDOWS_LARGE_LABEL, "windows-latest"
)
_CANONICAL_CONSUMER_EXPR = "${{ " + _LINUX_CONSUMER + " }}"
_CANONICAL_CONSUMER_EXPR_LARGE = "${{ " + _LINUX_LARGE_CONSUMER + " }}"
_CANONICAL_WINDOWS_CONSUMER_EXPR = "${{ " + _WINDOWS_CONSUMER + " }}"
_CANONICAL_BOOT_MATRIX_EXPR = (
    f"${{{{ matrix.os == 'ubuntu-latest' && ({_LINUX_LARGE_CONSUMER}) || "
    f"matrix.os == 'windows-latest' && ({_WINDOWS_CONSUMER}) || matrix.os }}}}"
)
# New-test stability reads both resolvers. The file bound keeps a run the fleet's
# 60-minute build timeout would cut on the group, so its off-fleet destination is
# spelled out rather than read from an output that names the fleet.
_CANONICAL_NEW_TEST_STABILITY_EXPR = (
    "${{ github.event.pull_request.changed_files < 100 && ("
    "matrix.os == 'ubuntu-latest' && "
    "startsWith(needs.changes.outputs.linux_runner_large, 'codebuild-') && "
    f"format('{_LINUX_LARGE_LABEL}', github.run_id, github.run_attempt) || "
    "matrix.os == 'windows-latest' && "
    "startsWith(needs.changes.outputs.windows_runner, 'codebuild-') && "
    f"format('{_WINDOWS_LARGE_LABEL}', github.run_id, github.run_attempt)) || "
    f"{_OFF_FLEET_MATRIX} }}}}"
)
# The fleet when admitted, else the hosted image this job always had, not the group.
_CANONICAL_HOSTED_ONLY_CONSUMER_EXPR = (
    "${{ startsWith(needs.changes.outputs.linux_runner, 'codebuild-') && "
    f"format('{_LINUX_LABEL}', github.run_id, github.run_attempt) || 'ubuntu-latest' }}}}"
)
_CANONICAL_DESKTOP_X64_EXPR = (
    "${{ matrix.os == 'ubuntu-22.04' && ("
    + _fleet_or_resolved(
        "needs.desktop-matrix.outputs.linux_x64_runner", _LINUX_LARGE_LABEL, "ubuntu-22.04"
    )
    + ") || matrix.os }}"
)
_EXPECTED_RESOLVER_CONSUMER_JOBS = {
    ("ci.yml", "lint-gate"): _CANONICAL_CONSUMER_EXPR,
    # Default Linux, not large: black is the only backend gate that needs the
    # large fleet for its process pool, and it runs in backend-lint.
    ("ci.yml", "backend-ratchets"): _CANONICAL_CONSUMER_EXPR,
    ("ci.yml", "frontend-ratchets"): _CANONICAL_CONSUMER_EXPR,
    ("ci.yml", "backend-test"): _CANONICAL_CONSUMER_EXPR_LARGE,
    ("ci.yml", "backend-test-windows"): _CANONICAL_WINDOWS_CONSUMER_EXPR,
    ("ci.yml", "backend-test-windows-fail-closed"): _CANONICAL_WINDOWS_CONSUMER_EXPR,
    ("ci.yml", "backend-test-crew-container"): _CANONICAL_CONSUMER_EXPR,
    ("ci.yml", "coverage-combine"): _CANONICAL_CONSUMER_EXPR,
    ("ci.yml", "coverage-gate"): _CANONICAL_CONSUMER_EXPR,
    ("ci.yml", "frontend-lint"): _CANONICAL_CONSUMER_EXPR,
    ("ci.yml", "lockfile-engines-floor"): _CANONICAL_CONSUMER_EXPR,
    ("ci.yml", "cfn-lint"): _CANONICAL_CONSUMER_EXPR,
    # Large: the docs-only pull request's test lane can select over a thousand files.
    ("ci.yml", "docs-contract-tests"): _CANONICAL_CONSUMER_EXPR_LARGE,
    # Default Linux: a stdlib manifest diff, no install.
    ("ci.yml", "metrics-schema-history"): _CANONICAL_CONSUMER_EXPR,
    # Needs the Rust toolchain step it carries: the fleet image has no `cargo`.
    ("ci.yml", "native-redaction-gate"): _CANONICAL_CONSUMER_EXPR,
    ("ci.yml", "electron-test"): _CANONICAL_CONSUMER_EXPR,
    ("ci.yml", "electron-test-windows"): _CANONICAL_WINDOWS_CONSUMER_EXPR,
    ("ci.yml", "frontend-test"): _CANONICAL_CONSUMER_EXPR_LARGE,
    ("ci.yml", "frontend-coverage-merge"): _CANONICAL_CONSUMER_EXPR,
    ("ci.yml", "bundle-size"): _CANONICAL_CONSUMER_EXPR_LARGE,
    ("ci.yml", "i18n-render"): _CANONICAL_CONSUMER_EXPR,
    ("ci.yml", "e2e"): _CANONICAL_CONSUMER_EXPR_LARGE,
    ("ci.yml", "integration"): _CANONICAL_CONSUMER_EXPR_LARGE,
    ("ci.yml", "e2e-boot-matrix"): _CANONICAL_BOOT_MATRIX_EXPR,
    ("ci.yml", "real-adapter-contract"): _CANONICAL_CONSUMER_EXPR,
    # Default Linux: `pip download` only, so neither tier binds.
    ("ci.yml", "wheel-closure"): _CANONICAL_CONSUMER_EXPR,
    ("ci.yml", "new-test-stability"): _CANONICAL_NEW_TEST_STABILITY_EXPR,
    ("ci.yml", "wheel-engine-real-venv"): _CANONICAL_HOSTED_ONLY_CONSUMER_EXPR,
}
# Jobs that spell a fleet label behind a resolver's admission rather than carry
# the inline policy; each one's whole expression is pinned where it is listed.
_RESOLVER_CONSUMERS = set(_EXPECTED_RESOLVER_CONSUMER_JOBS) | {("build.yml", "build-desktop")}


def _all_workflow_files() -> list[Path]:
    return sorted(_WORKFLOWS_DIR.glob("*.yml"))


def _expected_inline_expression(workflow_name: str, job_id: str = "") -> str:
    if (workflow_name, job_id) in _INLINE_EXPRESSION_BY_JOB:
        return _INLINE_EXPRESSION_BY_JOB[(workflow_name, job_id)]
    if (workflow_name, job_id) in _INLINE_LARGE_JOBS:
        return _expected_inline_expression(workflow_name).replace(
            "format('codebuild-kirocrew-gha-linux-{0}-{1}'",
            "format('codebuild-kirocrew-gha-linux-{0}-{1} instance-size:large'",
        )
    if workflow_name in _PUSH_ONLY_WORKFLOWS:
        return _CANONICAL_PUSH_EXPR
    if workflow_name in _BASE_ONLY_PR_WORKFLOWS:
        return _CANONICAL_BASE_ONLY_PR_EXPR
    if workflow_name in _READINESS_WORKFLOWS:
        return _CANONICAL_READINESS_EXPR
    if workflow_name in _DISPATCH_WORKFLOWS:
        return _CANONICAL_DISPATCH_EXPR
    if workflow_name in _DISPATCH_MERGE_GROUP_WORKFLOWS:
        return _CANONICAL_DISPATCH_MERGE_GROUP_EXPR
    if workflow_name in _MERGE_GROUP_WORKFLOWS | _MERGE_GROUP_CALLEE_WORKFLOWS:
        return _CANONICAL_MERGE_GROUP_ROUTING_EXPR
    if workflow_name in _LARGE_INSTANCE_WORKFLOWS:
        return _CANONICAL_ROUTING_EXPR_LARGE
    return _CANONICAL_ROUTING_EXPR


def test_merge_group_trigger_parity() -> None:
    """A workflow names merge_group in its routing iff it is triggered by it.

    The routing expression admits `merge_group` only where the event can occur;
    a workflow triggered by merge_group but routed with the plain expression
    would send every merge group's jobs to hosted runners, and one routed for
    merge_group without the trigger claims an event it never receives.
    """
    triggered: set[str] = set()
    for path in _all_workflow_files():
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        triggers = workflow.get(True, workflow.get("on"))
        if isinstance(triggers, dict) and "merge_group" in triggers:
            triggered.add(path.name)
    assert triggered == (
        _MERGE_GROUP_WORKFLOWS | _DISPATCH_MERGE_GROUP_WORKFLOWS | _MERGE_GROUP_HOSTED_WORKFLOWS
    )


def test_merge_queue_readiness_polls_every_merge_group_workflow() -> None:
    """The queue's required check waits on exactly the workflows the queue runs.

    A workflow that gains the `merge_group` trigger without joining the poll
    would run on the group and still be ignored by its verdict; one polled
    without the trigger would never appear and fail every group at the appear
    window. The env is the one place the list lives in code, so it is pinned
    to the trigger set here rather than restated.
    """
    workflow = yaml.safe_load(
        (_WORKFLOWS_DIR / "merge-queue-readiness.yml").read_text(encoding="utf-8")
    )
    (job,) = workflow["jobs"].values()
    assert job["name"] == "PR Readiness", "the job name is the ruleset's required check"
    (step,) = job["steps"]
    polled = set(step["env"]["WORKFLOWS"].split())
    triggered = {
        path.name
        for path in _all_workflow_files()
        if "merge_group"
        in (
            (lambda w: w.get(True, w.get("on")) or {})(
                yaml.safe_load(path.read_text(encoding="utf-8"))
            )
        )
    }
    assert polled == triggered - {"merge-queue-readiness.yml"}


def test_every_copy_of_the_routing_expression_matches_the_canonical_one() -> None:
    drifted: list[str] = []
    found_any = False
    for path in _all_workflow_files():
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job_id, spec in workflow["jobs"].items():
            value = spec.get("runs-on")
            # Parse the value, not a line regex: folded YAML and label arrays
            # must not hide a fleet route from this check. Anchor on the fleet
            # prefix, never on the predicate whose correctness we are checking.
            if "codebuild-" not in str(value) or (path.name, job_id) in _RESOLVER_CONSUMERS:
                continue
            found_any = True
            if value != _expected_inline_expression(path.name, job_id):
                drifted.append(f"{path.name}:{job_id}: {value}")
    assert found_any, "no fleet routes found; the inventory must not pass vacuously"
    assert not drifted, "fleet routing expression drift:\n" + "\n".join(drifted)


def test_every_job_using_the_routing_expression_is_accounted_for() -> None:
    """Both removed routes and unreviewed additions fail, as do missing exceptions."""
    routed: set[tuple[str, str]] = set()
    exception_runs_on: dict[tuple[str, str], object] = {}
    for path in _all_workflow_files():
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job_id, spec in workflow["jobs"].items():
            key = (path.name, job_id)
            runs_on = spec.get("runs-on")
            if "codebuild-" in str(runs_on) and key not in _RESOLVER_CONSUMERS:
                routed.add(key)
            if key in _PERMANENT_EXCEPTIONS:
                exception_runs_on[key] = runs_on

    assert routed == _EXPECTED_ROUTED_JOBS, (
        f"missing routes: {_EXPECTED_ROUTED_JOBS - routed}; "
        f"unexpected routes: {routed - _EXPECTED_ROUTED_JOBS}"
    )
    assert (
        set(exception_runs_on) == _PERMANENT_EXCEPTIONS
    ), f"missing hosted exceptions: {_PERMANENT_EXCEPTIONS - set(exception_runs_on)}"
    # A key that names no exception pins nothing, so a rename would silently
    # fall back to the default and read as a pass.
    assert not set(_HOSTED_EXCEPTION_RUNNERS) - _PERMANENT_EXCEPTIONS, (
        "pinned runners name jobs that are not exceptions: "
        f"{set(_HOSTED_EXCEPTION_RUNNERS) - _PERMANENT_EXCEPTIONS}"
    )
    wrong_runner = {
        key: value
        for key, value in exception_runs_on.items()
        if value != _HOSTED_EXCEPTION_RUNNERS.get(key, _DEFAULT_HOSTED_EXCEPTION_RUNNER)
    }
    assert not wrong_runner, f"hosted exception changed runner: {wrong_runner}"


def test_every_ci_yml_resolver_consumer_reads_the_resolver_not_a_literal() -> None:
    """Pin the complete Linux/Windows consumer set, tiers and empty-output fallback."""
    workflow = yaml.safe_load((_WORKFLOWS_DIR / "ci.yml").read_text(encoding="utf-8"))
    observed_consumers = {
        ("ci.yml", job_id): spec["runs-on"]
        for job_id, spec in workflow["jobs"].items()
        if any(
            f"needs.changes.outputs.{os_name}_runner" in str(spec.get("runs-on"))
            for os_name in ("linux", "windows")
        )
    }
    assert observed_consumers == _EXPECTED_RESOLVER_CONSUMER_JOBS


def test_all_fast_gates_skip_only_the_queued_push() -> None:
    """Every gate keeps the fleet route and carries exactly one condition.

    The one `if:` a gate may carry is the push/variable clause: a push the merge
    queue landed already had every gate run on its merge group, so
    the push run skips whole and holds no fleet job an orphan could sit on. Pinned
    by equality so an extra term cannot dodge a gate on a PR or a merge group.
    """
    workflow = yaml.safe_load((_WORKFLOWS_DIR / "fast-gate.yml").read_text(encoding="utf-8"))
    assert workflow["jobs"]
    for job_id, spec in workflow["jobs"].items():
        assert "needs" not in spec, job_id
        assert spec.get("if") == _FAST_GATE_PUSH_SKIP_CLAUSE, job_id
        assert spec["runs-on"] == _CANONICAL_MERGE_GROUP_ROUTING_EXPR, job_id


def test_ci_resolvers_share_actor_policy_and_emit_large_labels() -> None:
    workflow = yaml.safe_load((_WORKFLOWS_DIR / "ci.yml").read_text(encoding="utf-8"))
    changes = workflow["jobs"]["changes"]
    expected_eligibility = _CANONICAL_MERGE_GROUP_ROUTING_EXPR.split(" && format(", 1)[0] + " }}"
    steps = {step.get("id"): step for step in changes["steps"]}
    for step_id, output, os_name in (
        ("runner", "linux_runner_large", "linux"),
        ("windows-runner", "windows_runner", "windows"),
    ):
        step = steps[step_id]
        assert step["env"]["ELIGIBLE"] == expected_eligibility
        assert changes["outputs"][output] == f"${{{{ steps.{step_id}.outputs.{output} }}}}"
        assert step["env"]["LABEL"] == (
            f"codebuild-kirocrew-gha-{os_name}-${{{{ github.run_id }}}}-"
            "${{ github.run_attempt }}"
        )
        script = step["run"]
        assert 'if [ "$ELIGIBLE" = "true" ]; then' in script
        assert f'echo "{output}=$LABEL instance-size:large"' in script
        # Both resolvers carry the same three branches: fleet, in-repo group label,
        # hosted. A fork cannot reach an org group, so dropping the hosted branch
        # strands every consumer in every fork. Each platform names its OWN group by
        # LABEL: a bare `group:` dispatches to any member, so a mixed group could put
        # a Linux consumer on Windows.
        group_label, hosted = {
            "linux": ("kirocrew-linux-4-core", "ubuntu-latest"),
            "windows": ("kirocrew-windows-4-core", "windows-latest"),
        }[os_name]
        assert step["env"]["IN_REPO"] == "${{ github.repository == 'kirodotdev/KiroCrew' }}"
        assert 'elif [ "$IN_REPO" = "true" ]; then' in script
        assert f'echo "{output}={group_label}"' in script
        assert f'echo "{output}={hosted}"' in script


def test_build_desktop_routes_only_the_x64_leg_through_the_shared_policy() -> None:
    """The PR-time x64 desktop leg uses the fleet under ci.yml's admission.

    The arm64 and macOS legs keep their hosted images, `matrix.os` (the
    required job name) stays `ubuntu-22.04`, and an ineligible run falls back
    to hosted ubuntu-22.04 -- the same image family whose glibc the AppImage
    links against.
    """
    workflow = yaml.safe_load((_WORKFLOWS_DIR / "build.yml").read_text(encoding="utf-8"))
    resolver = workflow["jobs"]["desktop-matrix"]
    expected_eligibility = _CANONICAL_MERGE_GROUP_ROUTING_EXPR.split(" && format(", 1)[0] + " }}"
    step = {s.get("id"): s for s in resolver["steps"]}["runner"]
    assert step["env"]["ELIGIBLE"] == expected_eligibility
    assert step["env"]["LABEL"] == (
        "codebuild-kirocrew-gha-linux-${{ github.run_id }}-${{ github.run_attempt }}"
    )
    assert resolver["outputs"]["linux_x64_runner"] == "${{ steps.runner.outputs.linux_x64_runner }}"
    script = step["run"]
    assert 'if [ "$ELIGIBLE" = "true" ]; then' in script
    assert 'echo "linux_x64_runner=$LABEL instance-size:large"' in script
    assert 'echo "linux_x64_runner=ubuntu-22.04"' in script

    desktop = workflow["jobs"]["build-desktop"]
    assert desktop["name"] == "Build Desktop (${{ matrix.os }})"
    assert desktop["runs-on"] == _CANONICAL_DESKTOP_X64_EXPR

    # The release matrix (nightly/release) builds the shipped bytes on hosted.
    release = yaml.safe_load((_WORKFLOWS_DIR / "build-desktop.yml").read_text(encoding="utf-8"))
    assert release["jobs"]["build-desktop"]["runs-on"] == "${{ matrix.os }}"


def test_both_ci_label_matrix_lanes_route_each_leg_to_its_own_group() -> None:
    """`backend-test-ipv6` and `new-test-stability` share ONE off-fleet routing string.

    Both reach the larger-runner groups by LABEL inside a `github.repository`
    conditional, so a fork degrades to hosted instead of queueing until the 24-hour
    cancel. The trailing `|| matrix.os` makes a dropped arm quiet. `backend-test-ipv6`
    needs an IPv6 stack the fleet's containers lack, so that string is its whole
    route; `new-test-stability` has the fleet in front of it.
    """
    workflow = yaml.safe_load((_WORKFLOWS_DIR / "ci.yml").read_text(encoding="utf-8"))
    for job_name, expected, rendered in (
        (
            "backend-test-ipv6",
            f"${{{{ {_OFF_FLEET_MATRIX} }}}}",
            "Backend Tests (IPv6, ${{ matrix.os }})",
        ),
        (
            "new-test-stability",
            _CANONICAL_NEW_TEST_STABILITY_EXPR,
            "New-test stability (${{ matrix.os }})",
        ),
    ):
        job = workflow["jobs"][job_name]
        assert job["runs-on"] == expected, job_name
        # `matrix.os` itself must stay the hosted image names: the rendered
        # check name interpolates it, so changing a value renames the context
        # branch protection and the readiness poll look for.
        matrix = job["strategy"]["matrix"]
        legs = matrix["os"] if "os" in matrix else [e["os"] for e in matrix["include"]]
        assert legs == ["ubuntu-latest", "windows-latest"], job_name
        assert job["name"] == rendered, job_name


def test_merge_queue_readiness_budget_covers_ci_critical_path() -> None:
    """The poll's TOTAL_BUDGET must outlast the slowest chain of ci.yml job caps.

    The budget is a ceiling on how long a green merge group may take before the
    queue's required check gives up on it. ci.yml's longest `needs` chain of
    `timeout-minutes` is that ceiling's floor: raise a shard cap without raising
    the budget and a slow-but-green group is dequeued. The job's own
    `timeout-minutes` must in turn exceed the budget, so the step's error -- not
    the job cap -- is what names the lane still pending.
    """
    readiness = yaml.safe_load(
        (_WORKFLOWS_DIR / "merge-queue-readiness.yml").read_text(encoding="utf-8")
    )
    (job,) = readiness["jobs"].values()
    (step,) = job["steps"]
    match = re.search(r"^\s*TOTAL_BUDGET=(\d+)\s*$", step["run"], re.MULTILINE)
    assert match, "TOTAL_BUDGET must be a literal integer assignment in the poll"
    budget_minutes = int(match.group(1)) / 60

    ci = yaml.safe_load((_WORKFLOWS_DIR / "ci.yml").read_text(encoding="utf-8"))
    jobs = ci["jobs"]

    def rounds(spec: dict) -> int:
        # A matrix capped by max-parallel runs its legs in rounds, so its
        # worst case is that many back-to-back timeout-minutes, not one.
        strategy = spec.get("strategy") or {}
        matrix = strategy.get("matrix")
        cap = strategy.get("max-parallel")
        # A CodeBuild-routed cap is a conditional; use its hosted `|| N` fallback,
        # the worst case.
        if isinstance(cap, str):
            m = re.search(r"\|\|\s*(\d+)\s*\}\}", cap)
            cap = int(m.group(1)) if m else None
        if not isinstance(matrix, dict) or not isinstance(cap, int):
            return 1
        axes = [v for k, v in matrix.items() if k not in ("include", "exclude")]
        if not axes or not all(isinstance(v, list) for v in axes):
            return 1
        legs = 1
        for values in axes:
            legs *= len(values)
        legs -= len(matrix.get("exclude") or [])
        return max(1, -(-legs // cap))

    def cap_minutes(spec: dict) -> int:
        # Like max-parallel, timeout-minutes may be a CodeBuild-routed
        # conditional; on the hosted/off-CodeBuild fallback it evaluates to the
        # `|| N` value. A `matrix.<key> || N` cap is set per leg, so its worst
        # case is the largest of N and every leg's own value.
        value = spec["timeout-minutes"]
        if isinstance(value, str):
            m = re.search(r"\|\|\s*(\d+)\s*\}\}", value)
            assert m, f"unparseable timeout-minutes expression: {value!r}"
            caps = [int(m.group(1))]
            key = re.search(r"matrix\.(\w+)\s*\|\|", value)
            if key:
                legs = ((spec.get("strategy") or {}).get("matrix") or {}).get("include") or []
                caps += [int(leg[key.group(1)]) for leg in legs if key.group(1) in leg]
            return max(caps)
        return int(value)

    def longest_path(job_id: str) -> int:
        spec = jobs[job_id]
        needs = spec.get("needs", [])
        needs = [needs] if isinstance(needs, str) else list(needs)
        upstream = max((longest_path(n) for n in needs), default=0)
        return upstream + rounds(spec) * cap_minutes(spec)

    critical_path = max(longest_path(job_id) for job_id in jobs)
    assert budget_minutes >= critical_path, (
        f"TOTAL_BUDGET is {budget_minutes:.0f} min but ci.yml's longest needs-chain "
        f"of timeout-minutes is {critical_path} min; raise the budget with the cap"
    )
    assert int(job["timeout-minutes"]) > budget_minutes


def test_new_test_stability_sets_each_legs_own_limit() -> None:
    """Each leg of New-test stability fits three passes over a large test PR.

    One Windows pass over about 400 files takes about 32 minutes, and one pass
    on a slow Ubuntu runner takes 22-24 (about 15 of them collecting), so
    neither leg may fall back to the shared 60-minute default.
    """
    job = yaml.safe_load((_WORKFLOWS_DIR / "ci.yml").read_text(encoding="utf-8"))["jobs"][
        "new-test-stability"
    ]
    assert job["timeout-minutes"] == "${{ matrix.timeout_minutes || 60 }}"
    caps = {leg["os"]: leg.get("timeout_minutes") for leg in job["strategy"]["matrix"]["include"]}
    assert caps == {"ubuntu-latest": 90, "windows-latest": 150}


def test_new_test_stability_collects_its_files_without_the_sibling_walk() -> None:
    """Each pass names its files on argv and loads ``scripts.explicit_file_targets``.

    pytest walks ``test/`` once per file argument, so a few hundred files spend
    most of a pass collecting; the plugin skips that walk and keeps argv's node
    ids and order.
    """
    job = yaml.safe_load((_WORKFLOWS_DIR / "ci.yml").read_text(encoding="utf-8"))["jobs"][
        "new-test-stability"
    ]
    run = next(s["run"] for s in job["steps"] if s.get("name", "").startswith("Run test files"))
    (call,) = [line.strip() for line in run.splitlines() if line.strip().startswith("pytest ")]
    assert call.startswith("pytest -p scripts.explicit_file_targets -q -n auto ")
    assert '${TARGETS[@]+"${TARGETS[@]}"}' in run
    assert "--file-shard-targets" not in run


def _readiness_job() -> dict:
    workflow = yaml.safe_load(
        (_WORKFLOWS_DIR / "merge-queue-readiness.yml").read_text(encoding="utf-8")
    )
    (job,) = workflow["jobs"].values()
    return job


def test_merge_queue_readiness_rollout_values() -> None:
    """The poll's budget and job cap are the rollout's numbers.

    The ruleset's status-check timeout (240 minutes) is set from these, so a
    change here is a change to the documented rollout and must move with it.
    The poll has no rerun cap because it never reruns: a rerun inside the queue
    holds every group behind this one for the rerun's whole duration.
    """
    job = _readiness_job()
    (step,) = job["steps"]
    values = dict(re.findall(r"^\s*(TOTAL_BUDGET|MAX_RERUNS)=(\d+)\s*$", step["run"], re.MULTILINE))
    assert values == {"TOTAL_BUDGET": "13200"}
    assert job["timeout-minutes"] == 225


def test_merge_queue_readiness_reads_runs_and_never_reruns_them() -> None:
    """The poll holds read scope only and issues no rerun.

    A rerun's whole duration is time the groups queued behind this one spend
    waiting, so a failed lane is a verdict, not a retry. With no rerun to issue
    the job needs no write scope on Actions.
    """
    job = _readiness_job()
    assert job["permissions"] == {"actions": "read", "checks": "read", "contents": "read"}
    (step,) = job["steps"]
    assert "gh run rerun" not in step["run"], "the poll must not rerun a failed run"


_FAKE_GH = r"""
import json, sys, time
from pathlib import Path

root = Path(sys.argv[1])
args = sys.argv[2:]
scenario = json.loads((root / "scenario.json").read_text())
options = scenario.pop("_options", {})
state_file = root / "state.json"
state = json.loads(state_file.read_text()) if state_file.exists() else {}
ids = {wf: 1000 + i for i, wf in enumerate(sorted(scenario))}
with (root / "calls.log").open("a") as log:
    log.write(" ".join(args) + "\n")

def save():
    state_file.write_text(json.dumps(state))

def wf_state(wf):
    # `running_ticks` lists the lane as in_progress for that many listings
    # before its first conclusion is shown.
    return state.setdefault(
        wf, {"attempt": 1, "running": scenario[wf].get("running_ticks", 0)}
    )

if args[:2] == ["api", "rate_limit"]:
    print(int(time.time()) + options.get("reset_in", 5))
    sys.exit(0)

if args[:2] == ["run", "rerun"]:
    # The poll must never issue one; the log is the evidence that it did not.
    with (root / "reruns.log").open("a") as log:
        log.write(" ".join(args) + "\n")
    sys.exit(0)

if args[-1].startswith("repos/kirodotdev/KiroCrew/actions/runs/"):
    # A run the commit's check-runs named; `unreadable_runs` fails that
    # many of these reads first.
    failed = state.get("_failed_run_reads", 0)
    run = state.get("_named", {}).get(args[-1].rsplit("/", 1)[1])
    if run is None or failed < options.get("unreadable_runs", 0):
        state["_failed_run_reads"] = failed + 1
        save()
        print("gh: Server Error (HTTP 502)", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({**run, "event": "merge_group", "head_sha": "abc"}))
    sys.exit(0)

is_check_runs = "/check-runs?" in args[-1]
if not is_check_runs:
    listed = state.get("_listings", 0)
    state["_listings"] = listed + 1
    if listed < options.get("rate_limited_listings", 0):
        save()
        print("gh: API rate limit exceeded for installation. (HTTP 403)", file=sys.stderr)
        sys.exit(1)
    if options.get("empty_listing"):
        # The filtered search answering no runs for a commit whose runs exist.
        save()
        print(json.dumps({"total_count": 0, "workflow_runs": []}))
        sys.exit(0)
runs = []
for wf in scenario:
    st = wf_state(wf)
    status = "completed"
    if st["running"] > 0:
        status, st["running"] = "in_progress", st["running"] - 1
    runs.append({
        "id": ids[wf], "path": f".github/workflows/{wf}",
        "head_branch": "gh-readonly-queue/main/pr-1-abc-as-the-api-spells-it",
        "status": status, "run_attempt": st["attempt"],
        "conclusion": scenario[wf]["conclusion"] if status == "completed" else None,
        "html_url": f"https://example.invalid/runs/{ids[wf]}",
    })
if is_check_runs:
    # Each run named by one of its jobs, the way Actions links a job's
    # check-run to its run; the run reads above answer from `_named`.
    state["_named"] = {str(r["id"]): r for r in runs}
    save()
    base = "https://github.com/kirodotdev/KiroCrew/actions/runs"
    rows = [{"details_url": f"{base}/{r['id']}/job/{r['id'] + 1}"} for r in runs]
    print(json.dumps({"check_runs": rows}))
    sys.exit(0)
save()
print(json.dumps({"workflow_runs": runs}))
"""


def _run_readiness(
    tmp_path: Path,
    scenario: dict[str, dict],
    options: dict | None = None,
    appear_budget: int | None = None,
) -> tuple[int, str, list[str]]:
    """Run the real poll step against a fake `gh` that plays out `scenario`.

    Each workflow names the conclusion its one attempt reaches and how many
    listings it is shown in_progress first; `sleep` is a no-op so the ticks run
    back to back. The appear window is real seconds, which those ticks never
    reach: `appear_budget` replaces it, so a run still absent fails the group
    on the tick that reads it.
    """
    import json
    import subprocess
    import sys

    job = _readiness_job()
    (step,) = job["steps"]
    run = step["run"]
    if appear_budget is not None:
        assert "APPEAR_BUDGET=300\n" in run
        run = run.replace("APPEAR_BUDGET=300\n", f"APPEAR_BUDGET={appear_budget}\n")
    workflows = step["env"]["WORKFLOWS"].split()
    full: dict = {wf: scenario.get(wf, {"conclusion": "success"}) for wf in workflows}
    full["_options"] = options or {}
    (tmp_path / "scenario.json").write_text(json.dumps(full))
    (tmp_path / "fake_gh.py").write_text(_FAKE_GH)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(
        f'#!/bin/sh\nexec "{sys.executable}" "{tmp_path / "fake_gh.py"}" "{tmp_path}" "$@"\n'
    )
    (bin_dir / "sleep").write_text(f'#!/bin/sh\necho "$1" >> "{tmp_path / "sleeps.log"}"\n')
    for tool in ("gh", "sleep"):
        (bin_dir / tool).chmod(0o755)
    # cwd, TMPDIR and HOME inside tmp_path, so nothing the step writes (its
    # mktemp error file, a gh config, a relative path a later edit adds) lands
    # outside the test's own directory.
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "TMPDIR": str(tmp_path),
        "HOME": str(tmp_path),
        "REPO": "kirodotdev/KiroCrew",
        "SHA": "abc",
        "BRANCH": "gh-readonly-queue/main/pr-1-abc",
        "WORKFLOWS": step["env"]["WORKFLOWS"],
    }
    proc = subprocess.run(
        ["bash", "-c", run],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    log = tmp_path / "reruns.log"
    reruns = log.read_text().splitlines() if log.exists() else []
    return proc.returncode, proc.stdout + proc.stderr, reruns


_needs_bash_and_jq = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None or shutil.which("jq") is None,
    reason="executes the poll step; needs a POSIX bash and jq on PATH",
)


@_needs_bash_and_jq
def test_a_failed_lane_fails_the_group_on_the_tick_that_reads_it(tmp_path: Path) -> None:
    code, out, reruns = _run_readiness(tmp_path, {"ci.yml": {"conclusion": "failure"}})
    assert code == 1, out
    assert reruns == [], reruns
    assert "::error::ci.yml concluded 'failure'" in out and "not cleared to merge" in out
    assert "re-queue the pull request" in out
    # One listing: the verdict was final on the first tick, so nothing slept.
    calls = (tmp_path / "calls.log").read_text().splitlines()
    assert len([c for c in calls if "actions/runs" in c]) == 1, calls
    assert not (tmp_path / "sleeps.log").exists()


@_needs_bash_and_jq
def test_a_failed_lane_does_not_wait_for_the_lanes_still_running(tmp_path: Path) -> None:
    """A group with one red lane is ejected while its other lanes still run.

    Every tick the group stays queued is a tick every group behind it waits,
    so the first verdict is reported without awaiting the rest.
    """
    code, out, reruns = _run_readiness(
        tmp_path,
        {
            "build.yml": {"conclusion": "timed_out"},
            "ci.yml": {"conclusion": "success", "running_ticks": 5},
        },
    )
    assert code == 1, out
    assert reruns == [], reruns
    assert "::error::build.yml concluded 'timed_out'" in out
    assert "t+" not in out, "the poll ticked on after reading a verdict"


@_needs_bash_and_jq
def test_a_failed_fast_gate_is_its_own_verdict(tmp_path: Path) -> None:
    """A red Fast Gate fails the group at once; CI's dependent failure is not awaited."""
    code, out, reruns = _run_readiness(
        tmp_path,
        {
            "fast-gate.yml": {"conclusion": "failure"},
            "ci.yml": {"conclusion": "failure", "running_ticks": 3},
        },
    )
    assert code == 1, out
    assert reruns == [], reruns
    assert "::error::fast-gate.yml concluded 'failure'" in out
    assert "after-fast-gate" not in out


@_needs_bash_and_jq
def test_a_slow_green_group_is_cleared(tmp_path: Path) -> None:
    code, out, reruns = _run_readiness(
        tmp_path, {"ci.yml": {"conclusion": "success", "running_ticks": 2}}
    )
    assert code == 0, out
    assert reruns == [], reruns
    assert "Every polled workflow succeeded" in out


def test_merge_queue_readiness_reads_one_listing_per_tick() -> None:
    """One combined runs listing serves every polled workflow.

    The installation token is shared by every workflow in the repository, and
    40 queued groups each listing six workflows on their own would starve it.
    """
    job = _readiness_job()
    (step,) = job["steps"]
    run = step["run"]
    assert "actions/workflows/" not in run, "a per-workflow runs listing is back"
    assert len(re.findall(r'gh api --method GET "repos/\$REPO/actions/runs"', run)) == 1
    ticks = dict(
        re.findall(r"^\s*(APPEAR_TICK|SEEN_TICK|APPEAR_BUDGET)=(\d+)\s*$", run, re.MULTILINE)
    )
    assert ticks == {"APPEAR_TICK": "60", "SEEN_TICK": "180", "APPEAR_BUDGET": "300"}


@_needs_bash_and_jq
def test_a_green_group_costs_one_listing_per_tick(tmp_path: Path) -> None:
    code, out, _ = _run_readiness(
        tmp_path, {"ci.yml": {"conclusion": "success", "running_ticks": 1}}
    )
    assert code == 0, out
    calls = (tmp_path / "calls.log").read_text().splitlines()
    listings = [c for c in calls if "actions/runs" in c]
    ticks = (tmp_path / "sleeps.log").read_text().split()
    # Every tick but the last sleeps, and each tick read exactly one listing.
    assert len(listings) == len(ticks) + 1, (calls, ticks)
    assert set(ticks) == {"180"}, ticks


@_needs_bash_and_jq
def test_a_rate_limited_listing_backs_off_until_the_reset(tmp_path: Path) -> None:
    code, out, reruns = _run_readiness(tmp_path, {}, {"rate_limited_listings": 2, "reset_in": 400})
    assert code == 0, out
    assert reruns == []
    assert out.count("::warning::API rate limit hit; it resets at epoch") == 2, out
    sleeps = [int(x) for x in (tmp_path / "sleeps.log").read_text().split()]
    # Two backoffs to the reset plus at most 30 s of jitter; neither is a verdict.
    assert len(sleeps) == 2 and all(399 <= s <= 431 for s in sleeps), sleeps


@_needs_bash_and_jq
def test_an_empty_listing_is_read_through_the_commits_check_runs(tmp_path: Path) -> None:
    """The listing answers no runs every tick while the commit's check-runs
    name all six: the poll still reads each lane's run and clears the group."""
    code, out, reruns = _run_readiness(
        tmp_path,
        {"ci.yml": {"conclusion": "success", "running_ticks": 1}},
        {"empty_listing": True},
        appear_budget=0,
    )
    assert code == 0, out
    assert reruns == []
    assert "Every polled workflow succeeded" in out


@_needs_bash_and_jq
def test_a_named_run_that_cannot_be_read_is_an_api_error_not_a_missing_run(
    tmp_path: Path,
) -> None:
    code, out, _ = _run_readiness(
        tmp_path, {}, {"empty_listing": True, "unreadable_runs": 1}, appear_budget=0
    )
    assert code == 0, out
    assert "could not read its runs on abc" in out, out

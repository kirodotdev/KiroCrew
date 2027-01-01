"""Whether a cron job's recent runs keep giving the same answer: one rule, two readers.

``cron_list`` with ``json=true`` folds each job's recent runs into counts for the
cron-cost-optimize skill (``mcp_cron_list_render``), and the cron service folds only
the successful rows of the same window after each agent run to decide whether to offer
a script job (``cron_service.script_offer``). The skill's scan script applies the
verdict half itself (``cron_cost_scan.Evidence.says_idle``), because it runs as a
standalone stdlib script; ``test_cron_repeat_runs.py`` pins its constants and its
verdict to :func:`repeated_runs`.

Deterministic on purpose: no model reads the runs, so the same history always gets
the same answer.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

#: Recent runs read per job. The window the cron-cost-optimize skill reasons over.
RUN_WINDOW = 40

#: Folded runs the window must hold before they count as evidence: the skill's
#: ``--min-runs`` default.
MIN_RUNS = 5

#: Share of the folded runs that must have found nothing to do before a job
#: counts as idle: the skill's ``NOOP_THRESHOLD``.
NOOP_SHARE = 0.8

#: The run result recorded when a paused Bot's schedule skips without running.
PAUSED_SKIP = "skipped: the Bot is paused"

#: Result text that means a run found nothing to do. Matched against a run's own
#: summary, so it describes what the job SAID, not what its prompt asked for.
NOOP_RE = re.compile(
    r"("
    r"nothing to do|nothing new|nothing to report|nothing changed|"
    r"no new |no change|no changes|unchanged|no update|no action|"
    r"none found|no matches|no results|no failures|no errors|no issues|"
    r"all clear|all good|all healthy|clean run|looks healthy|is healthy|"
    r"up to date|already (done|handled|posted|processed|triaged)|"
    r"skipped|no-op|idle|\b0 found|\b0 new|\bzero new"
    r")",
    re.IGNORECASE,
)


def normalize_summary(text: str) -> str:
    """Collapse a run summary so two runs that said the same thing compare equal.

    Digits become ``#`` because a timestamp, a count or a percentage changing is
    exactly the case that reads as different while meaning the same thing: "tmp
    1%, home 19%" and "tmp 4%, home 22%" are one result, not two.
    """
    lowered = re.sub(r"\d+", "#", text.strip().lower())
    return re.sub(r"\s+", " ", lowered)


def fold_runs(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Reduce a job's run records to the counts a cost audit needs.

    ``cron-history`` is bind-masked from every sandboxed agent shell
    (``sandbox._CREW_HIDDEN_LEAVES``), so a skill script cannot read run history
    itself; it has to come from the gateway. What crosses that boundary should be
    COUNTS rather than the run text they came from -- a count cannot carry a
    credential, and folding here keeps a many-job payload well under the ceiling.

    ``records`` are history rows as the store serializes them, so each carries at
    least ``status`` and ``summary``. Any other row whose status is present and not
    ``success`` counts as a failure and contributes to no other tally: a run that
    crashed says nothing about whether the job had work to do. A ``held`` row, a run
    that waits for the usage limit, is neither a failure nor a run and counts nowhere.
    Nor does a ``skipped`` or ``stopped`` row: its summary says why nothing was done,
    which is no result that two runs could share. A paused Bot's skip row counts nowhere
    even when it is stored as ``success``, because nothing ran.

    ``same_every_run`` needs more than one run and a non-blank stored summary to
    mean anything. A single run or an all-blank window reports False.
    """
    runs = 0
    failures = 0
    noop_runs = 0
    seen: set[str] = set()
    for rec in records:
        status = str(rec.get("status") or "")
        if status in ("held", "skipped", "stopped"):
            continue
        if status == "success" and rec.get("summary") == PAUSED_SKIP:
            continue
        if status and status != "success":
            failures += 1
            continue
        runs += 1
        summary = str(rec.get("summary") or "")
        seen.add(normalize_summary(summary))
        if NOOP_RE.search(summary):
            noop_runs += 1
    return {
        "runs": runs,
        "failures": failures,
        "distinct_summaries": len(seen),
        "noop_runs": noop_runs,
        "same_every_run": runs > 1 and len(seen) == 1 and "" not in seen,
    }


def repeated_runs(fold: dict[str, Any]) -> int:
    """How many of the folded runs repeated, or 0 when the runs do not repeat.

    The runs repeat when at least :data:`MIN_RUNS` are folded and either
    every one gave the same answer or at least :data:`NOOP_SHARE` of them found
    nothing to do. The count is the runs that repeated: all of them in the first
    case, the ones that found nothing to do in the second.
    """
    runs = int(fold.get("runs") or 0)
    if runs < MIN_RUNS:
        return 0
    if fold.get("same_every_run"):
        return runs
    noop_runs = int(fold.get("noop_runs") or 0)
    return noop_runs if noop_runs / runs >= NOOP_SHARE else 0

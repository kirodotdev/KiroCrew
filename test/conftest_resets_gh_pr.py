"""Per-test reset of the run-to-workflow answers the pull-request probe remembers.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_gh_pr_run_workflows():
    """Start each test with no remembered run-to-workflow answers from the PR probe.

    ``probes.gh_pr`` keeps every resolved run's workflow for the process, keyed on
    host, repo and run id. Tests reuse the same scripted run ids with different
    workflows, so an answer one test left would stand in for the next test's lookup.
    """

    def clear():
        module = sys.modules.get("kiro_crew.probes.gh_pr")
        if module is not None:
            module._RUN_WORKFLOWS.clear()
            module._RUN_ASK_AGAIN.clear()

    clear()
    try:
        yield
    finally:
        clear()

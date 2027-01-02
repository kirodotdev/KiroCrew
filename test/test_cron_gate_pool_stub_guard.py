"""A test that stubs the fire-time check must also stub the gate pool it queues on.

Patching ``vet_job_at_fire_time`` on the gateway replaces the check but not the
wait for a worker on the shared cron gate pool, so such a test still fails
whenever that pool is busy (see ``cron_gate_pool_stub``). Every test file that
patches the check also stands in the pool, except the files listed below, whose
subject is the pool or a path that never reaches it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import source_corpus

pytestmark = pytest.mark.xdist_group(name="tree_scan_cron_gate_pool_stub_guard")

_TEST_ROOT = Path(__file__).resolve().parent

#: The check named as a patch target or attribute: the name directly followed by
#: a closing quote. A call (``vet_job_at_fire_time(job)``) or a mention in prose
#: (``vet_job_at_fire_time``) is not a patch.
_PATCHES_THE_CHECK = re.compile(r"vet_job_at_fire_time[\"']")
_STUBS_THE_POOL = re.compile(r"\b(?:inline_cron_gate_pool|run_gate_inline)\b")

_ALLOWED = {
    "test_cron_gateway_integration_run_lifecycle.py": (
        "its subject is the gate pool: it holds every worker or stalls the pool call"
    ),
    "test_slack_gateway_composition_contract.py": (
        "it drives the claim-time vet, which calls the check directly, not through the pool"
    ),
}


def _patching_files() -> dict[str, str]:
    """``{file: text}`` of every other test module that patches the check."""
    return {
        path.relative_to(_TEST_ROOT).as_posix(): text
        for path, text in source_corpus.texts_with("vet_job_at_fire_time", under="test")
        if _PATCHES_THE_CHECK.search(text) and path != Path(__file__).resolve()
    }


def _patches_without_pool_stub() -> set[str]:
    return {name for name, text in _patching_files().items() if not _STUBS_THE_POOL.search(text)}


def test_the_pattern_tells_a_patch_from_a_call() -> None:
    assert _PATCHES_THE_CHECK.search('patch("kiro_crew.slack.gateway.vet_job_at_fire_time", x)')
    assert _PATCHES_THE_CHECK.search("patch.object(gw, 'vet_job_at_fire_time', _vet)")
    assert not _PATCHES_THE_CHECK.search("assert mcp_cron.vet_job_at_fire_time(job) is None")
    assert not _PATCHES_THE_CHECK.search("``vet_job_at_fire_time`` does not run the values")


def test_the_scan_sees_the_files_that_patch_the_check() -> None:
    # Positive control: an empty scan would pass the guard below for nothing.
    assert {*_ALLOWED, "cron_gateway_integration_helpers.py"} <= set(_patching_files())


def test_every_file_that_patches_the_check_stubs_the_gate_pool() -> None:
    unguarded = _patches_without_pool_stub() - set(_ALLOWED)
    assert not unguarded, (
        "these files patch vet_job_at_fire_time but leave the shared cron gate pool "
        "real; wrap the callback in cron_gate_pool_stub.inline_cron_gate_pool(): "
        f"{sorted(unguarded)}"
    )


def test_every_allowed_file_still_needs_its_exemption() -> None:
    stale = set(_ALLOWED) - _patches_without_pool_stub()
    assert not stale, f"remove these from _ALLOWED, they no longer need it: {sorted(stale)}"

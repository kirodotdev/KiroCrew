"""Per-test resets of process-global ``kiro_crew.shared_crew`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_ssm_invite_store():
    """Start each test with the SSM invite store unread.

    ``kiro_crew.shared_crew.ssm_invites`` keeps the parsed ``invites.json`` in ``_cache``,
    and whether reading it failed in ``_unreadable``, filled from the data home of the
    test that read it, so a later test would verify against, or refuse to write over,
    an earlier test's store. Reset only when the module is already imported.
    """

    def reset():
        module = sys.modules.get("kiro_crew.shared_crew.ssm_invites")
        if module is not None:
            module._reset_for_tests()

    reset()
    try:
        yield
    finally:
        reset()


@per_test_guard
def _forget_shared_crew_boot_snapshot():
    """Start each test with no Shared Crew boot snapshot taken.

    ``kiro_crew.shared_crew.preview`` reads the stored switch once and keeps it for the
    process (``_boot_stored``), with whether that home was a personal one
    (``_boot_personal``), both from the data home of the test that first asked. Account
    memory sync and restore refuse a home the snapshot does not call personal, so a
    later test of them on the same worker was refused as a Shared Crew whenever the
    first test to ask had a home without a directory, or one with invite stores.
    Reset only when the module is already imported.
    """

    def reset():
        module = sys.modules.get("kiro_crew.shared_crew.preview")
        if module is not None:
            module.reset_for_tests()

    reset()
    try:
        yield
    finally:
        reset()


@per_test_guard
def _forget_shared_crew_access_set():
    """Start each test with no Shared Crew access set and no owner login.

    ``kiro_crew.shared_crew.access_set`` keeps the loaded set in ``_STATE``, its seed limits in
    ``_SEED_LIMIT`` and ``_LIVE_LIMIT`` and this machine's Tailscale login in ``_OWNER``, and
    ``owner.owner_principal_ids`` counts that login as the owner. A listener test of
    ``test_shared_crew_tailnet_direct.py`` sets it to ``owner@example.com``, and
    ``test_teammate_restart_paths.py`` on the same worker then read a stranger under that
    login as the owner. Reset only when the module is already imported.
    """
    module = sys.modules.get("kiro_crew.shared_crew.access_set")
    if module is not None:
        module.reset_for_tests()
    yield


@per_test_guard
def _restore_tailnet_access_answer():
    """Put back the tailnet answer ``kiro_crew.shared_crew.access`` held before each test.

    ``access._tailnet_answer`` and ``access._proof_gap`` hold what a gateway's start
    recorded of the tailnet path, and a settings change while it runs records it again
    from them (``access.renote_tailnet``). One a test recorded would be the next test's
    start. Nothing is imported: a module first imported during the test is put back to
    nothing recorded.
    """
    before = sys.modules.get("kiro_crew.shared_crew.access")
    saved = (None, None) if before is None else (before._tailnet_answer, before._proof_gap)
    try:
        yield
    finally:
        module = sys.modules.get("kiro_crew.shared_crew.access")
        if module is not None:
            with module._LOCK:
                module._tailnet_answer, module._proof_gap = saved


@per_test_guard
def _forget_unadmitted_turns():
    """End each test with no turn left in ``turn_gate._UNADMITTED_RUNNING``.

    A turn running outside admitted work registers its task there and removes it in a
    ``finally``. A test whose event loop closes with that task still pending never runs the
    ``finally``, so without this the entry, its task and the task's context (the chat slot
    and its mocks) would stay alive for the rest of the worker.
    """
    yield
    module = sys.modules.get("kiro_crew.shared_crew.turn_gate")
    if module is not None:
        module._UNADMITTED_RUNNING.clear()

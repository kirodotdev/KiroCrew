"""The disk half of a batch start cut before its seed: the worker comes back unseeded.

``test_batch_restart_reseed`` hands the orphan sweep a restore double. This file
pins what that double stands for against the real code: ``sc.create_session``
writes the worker's birth metadata, so a next boot (a fresh state over the same
conversation log, with nothing in its slot table) restores the worker through
``rehydrate_slot_from_history_async``, and ``worker_orphans._never_seeded``
reads it as never seeded, which is the branch ``carry_on`` sends the seed on.
"""

from __future__ import annotations

import asyncio

from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew import session_ledger
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import worker_orphans
from kiro_crew.dashboard.chat_persistence import rehydrate_slot_from_history_async
from kiro_crew.dashboard.state import load_window_off_loop


def _born_worker(tmp_path) -> str:
    """The worker a batch start creates, as the ledger binds it (its ledger key)."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    created = asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))
    return session_ledger.ledger_key(str(created["target"]))


def test_a_worker_born_before_the_kill_is_restored_unseeded_at_the_next_boot(tmp_path):
    worker = _born_worker(tmp_path)
    boot = _make_state(tmp_path)
    assert worker not in boot._slots, "a fresh process starts with an empty slot table"

    async def restore():
        slot = await rehydrate_slot_from_history_async(boot, worker)
        if slot is not None:
            await load_window_off_loop(slot)
        return slot

    slot = asyncio.run(restore())
    assert slot is not None, "the birth metadata must be enough to restore the worker"
    assert worker_orphans._never_seeded(
        slot
    ), "a worker whose seed never landed must read as unseeded"


def test_a_worker_with_no_record_on_disk_is_not_restored(tmp_path):
    """The case ``carry_on`` keeps the report for: nothing on disk to restore from."""
    _born_worker(tmp_path)
    boot = _make_state(tmp_path)
    slot = asyncio.run(rehydrate_slot_from_history_async(boot, "chat-never-born"))
    assert slot is None

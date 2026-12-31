"""Ordering of truncating history rewrites against same-key slot takeover.

The defect these pin: a truncating rewrite (rewind / edit-resend / regenerate /
switch-variant) decides its window on one slot object and commits on a worker
thread, while a same-name close-and-recreate pops ``state._slots[name]`` and
republishes through ``SlotRegistry.put_slot`` on the event loop — with no lock
between the two layers. The save's recreate-won map recheck runs at the locked
commit boundary, but it can only see replacements already PUBLISHED: a takeover
that begins after the recheck is invisible to any map re-read, and because the
save holds the per-session lock across its whole read-modify-write, the
replacement's own transcript read is simply blocked until the save releases —
after which it reads the truncated file and adopts a window missing the rows
the truncation dropped. Shrinking the recheck-to-write gap changes nothing:
the harm is the read landing after the replace, not the publication landing
before the recheck.

The contract under test is the truncation claim (``TruncationClaim``,
``slot_registry.py``): every truncating save registers a claim on its map key
for the whole write, every same-key takeover marks it (``put_slot`` and the
start of a resume's transcript read), and one mutex-guarded transition at the
save's commit gate decides the winner. A takeover that begins first makes the
save refuse with nothing written, so the takeover's read — serialized behind
the per-session lock — finds the transcript the truncation never touched. A
save that commits first leaves the claim ``committed``, and a later takeover
knowingly resumes the post-rewrite transcript. The interleaved schedules
therefore collapse onto the two sequential histories, which is what the race
tests below assert from both sides.

The interleaving is staged the way the sibling close-race suite stages its
teardown windows: a seam only the save's own progress reaches — here the
metadata-line build (``slot_persistence.metadata_line.build_full_line``), which
runs INSIDE the per-session lock, after the recreate-won recheck and before the
commit gate — parks the worker on a ``threading.Event`` so the takeover can be
minted at an instant the map recheck has no way to observe. The
park is bounded on the test side so a save that never reaches the seam names
itself instead of running into the suite timeout.
"""

from __future__ import annotations

import asyncio
import threading

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_persistence
from kiro_crew.dashboard.chat_persistence import (
    rehydrate_slot_from_history_async,
    save_slot_off_loop,
)
from kiro_crew.dashboard.chat_utils import slot_history_key, slot_transcript_key
from kiro_crew.dashboard.slot_persistence import metadata_line, transcript_merge
from kiro_crew.dashboard.slot_registry import SlotRegistry, TruncationClaim
from kiro_crew.testing.wait import async_wait_until, await_until

NAME = "chat-1-1785"

#: Bounded waits for cross-thread coordination. Orders of magnitude more than
#: the single lock hop each needs, far under the suite's 120s ceiling, so a
#: miss fails the owning test with a named assertion rather than parking the
#: whole run (and on Windows, killing the xdist worker).
_WAIT = 5.0


async def _event_fired(event: threading.Event, bound: float) -> bool:
    """Whether *event* fires within *bound*, polled from the loop.

    Parking ``event.wait`` on the default executor would hold a pool thread the
    code under test may itself need to make the event fire, so the wait would
    starve on a one-thread pool; polling ``is_set`` holds none.
    """
    try:
        await async_wait_until(event.is_set, timeout=bound, describe=lambda: "")
    except AssertionError:
        return event.is_set()
    return True


def _hold_until_released(release: threading.Event) -> None:
    """Park the worker on *release*; an expiry is a staging defect, not a schedule.

    Every parked double here is released by the test at a chosen instant, so a
    park that runs out its bound means the test never reached its release
    point — most often because it awaited something that could only complete
    after the release. Raising makes that a named failure on the parked
    save/drain rather than a test that passes late, on the expiry.
    """
    if not release.wait(_WAIT):
        raise AssertionError(
            f"the parked worker was not released within {_WAIT}s: the test's own "
            "staging never reached its release point"
        )


def _observe_ordering_wait(monkeypatch) -> threading.Event:
    """A marker set when a resume enters the takeover-ordering wait.

    The wait is the state several tests assert against (a resume parked behind
    an unsettled save), so it is observed directly: the wrapper records the
    entry and delegates. Waiting on this marker is what lets a test release
    the parked save only once the resume is provably held by it.
    """
    waiting = threading.Event()
    real_wait = chat_persistence._await_takeover_ordering_settled

    async def _observed_wait(owner, name):
        waiting.set()
        return await real_wait(owner, name)

    monkeypatch.setattr(chat_persistence, "_await_takeover_ordering_settled", _observed_wait)
    return waiting


def _state_with_saved_transcript(tmp_path):
    """A state whose slot has a four-row transcript already durable on disk."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(NAME)
    slot.append("user", "first question")
    slot.append("assistant", "first answer")
    slot.append("user", "second question")
    slot.append("assistant", "second answer")
    slot.drain()
    return state, slot


async def _persist_baseline(state, slot) -> None:
    assert await save_slot_off_loop(state, slot, force=True)
    on_disk = state.conversation_log.read_messages_chained(slot_transcript_key(NAME))
    assert len(on_disk) == 4


def _park_save_inside_lock(monkeypatch):
    """Park the truncating save between the map recheck and the commit gate.

    The metadata-line build runs inside ``_locked``, after the recreate-won
    recheck and before the commit gate — the exact stretch no map re-read can
    cover. The wrapper signals ``entered``, holds the worker on ``release``,
    then delegates to the real function so the line under test is unchanged.
    The wait is bounded so a test that never releases (its own assertion
    failed first) frees the worker instead of leaking a parked thread into the
    next test. Patched on the owner module, which is where the save reads it.
    """
    entered = threading.Event()
    release = threading.Event()
    real = metadata_line.build_full_line

    def _parked(*args, **kwargs):
        entered.set()
        _hold_until_released(release)
        return real(*args, **kwargs)

    monkeypatch.setattr(metadata_line, "build_full_line", _parked)

    # A refusal must leave no trace: the dropped-line archive runs only on the
    # winning side of the commit gate, because an archive written before a
    # refusal would record still-live rows as dropped. Recording the calls is
    # what lets the race tests assert that. The payload composer reads the
    # archive helper from its own module, so the recorder is installed there.
    archived: list = []
    real_archive = transcript_merge._archive_dropped_lines

    def _recording_archive(*args, **kwargs):
        archived.append(args)
        return real_archive(*args, **kwargs)

    monkeypatch.setattr(transcript_merge, "_archive_dropped_lines", _recording_archive)
    return entered, release, archived


def _dispatch_truncating_save(state, slot) -> asyncio.Task:
    """Start a guarded truncating save, shaped like the regenerate call site."""
    truncated = list(slot.messages)[:2]
    return asyncio.create_task(
        save_slot_off_loop(
            state,
            slot,
            truncated,
            expected_history_key=slot_history_key(slot),
            expected_slot_name=NAME,
        )
    )


async def _save_reached_park(entered: threading.Event, save: asyncio.Task) -> None:
    """Wait for the save to reach the in-lock seam, named on a miss."""
    if not await _event_fired(entered, _WAIT):
        save.cancel()
        raise AssertionError(
            "the truncating save never reached its in-lock park seam: it refused or "
            "blocked before the in-lock stretch, so the takeover could not be staged "
            "inside the window under test"
        )


def _sole_claim(state) -> TruncationClaim:
    claims = [claim for held in state._truncation_claims.values() for claim in held]
    assert len(claims) == 1, claims
    return claims[0]


@pytest.mark.asyncio
async def test_resume_beginning_mid_write_makes_the_truncating_save_refuse(tmp_path, monkeypatch):
    """A resume that begins while the write holds the lock reads the full transcript.

    This is the schedule the recreate-won map recheck cannot cover: the save is
    already past it (parked at the archive seam) when the close pops the key and
    the resume begins. Without the claim the resume's read blocks behind the
    per-session lock, the save replaces the file, and the replacement adopts the
    truncated window. With it, the resume's takeover note marks the claim before
    the read is dispatched, the commit gate loses, and nothing is written.
    """
    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    entered, release, archived = _park_save_inside_lock(monkeypatch)

    save = _dispatch_truncating_save(state, slot)
    await _save_reached_park(entered, save)
    # The map recheck already passed (the seam sits after it), so from here on
    # the claim is the only guard that can still see the takeover.
    state._slots.pop(NAME)

    resume = asyncio.create_task(rehydrate_slot_from_history_async(state, NAME))
    # One scheduling of the coroutine runs everything up to its first await —
    # including the takeover note — so after this hop the claim is provably
    # marked while the save still holds the lock.
    await asyncio.sleep(0)
    assert _sole_claim(state).outcome == "overtaken"
    release.set()

    assert await save is False
    replacement = await resume
    assert replacement is not None
    assert [m["content"] for m in replacement.messages] == [
        "first question",
        "first answer",
        "second question",
        "second answer",
    ]
    on_disk = state.conversation_log.read_messages_chained(slot_transcript_key(NAME))
    assert len(on_disk) == 4
    # A refused rewrite leaves no trace: no archive sidecar recorded rows as
    # dropped that the transcript still holds.
    assert archived == []
    # The claim scope retires its registration on every exit, refusal included,
    # and the dispatcher closes its watch the same way.
    assert state._truncation_claims == {}
    assert state._takeover_watches == {}


@pytest.mark.asyncio
async def test_publication_mid_write_makes_the_truncating_save_refuse(tmp_path, monkeypatch):
    """``put_slot`` itself marks the claim, for takeovers that publish without a read."""
    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    entered, release, archived = _park_save_inside_lock(monkeypatch)

    save = _dispatch_truncating_save(state, slot)
    await _save_reached_park(entered, save)
    state._slots.pop(NAME)

    replacement = state.get_or_create_slot(NAME)
    assert _sole_claim(state).outcome == "overtaken"
    release.set()

    assert await save is False
    assert state._slots[NAME] is replacement
    on_disk = state.conversation_log.read_messages_chained(slot_transcript_key(NAME))
    assert len(on_disk) == 4
    assert archived == []
    assert state._truncation_claims == {}


@pytest.mark.asyncio
async def test_truncating_save_commits_when_no_takeover_interleaves(tmp_path, monkeypatch):
    """The claim never refuses a race-free rewrite, and leaves no residue behind."""
    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)

    assert await save_slot_off_loop(
        state,
        slot,
        list(slot.messages)[:2],
        expected_history_key=slot_history_key(slot),
        expected_slot_name=NAME,
    )
    on_disk = state.conversation_log.read_messages_chained(slot_transcript_key(NAME))
    assert [m["content"] for m in on_disk] == ["first question", "first answer"]
    assert state._truncation_claims == {}


@pytest.mark.asyncio
async def test_takeover_after_commit_reads_the_rewritten_transcript(tmp_path, monkeypatch):
    """A takeover with no claim in flight resumes the post-rewrite transcript.

    The other half of the ordering contract: once the rewrite is durable, a
    later close-and-resume is the sequential history "rewrite, then reopen",
    and the takeover note against an empty claim table must change nothing.
    """
    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    assert await save_slot_off_loop(
        state,
        slot,
        list(slot.messages)[:2],
        expected_history_key=slot_history_key(slot),
        expected_slot_name=NAME,
    )

    state._slots.pop(NAME)
    replacement = await rehydrate_slot_from_history_async(state, NAME)
    assert replacement is not None
    assert [m["content"] for m in replacement.messages] == ["first question", "first answer"]


@pytest.mark.asyncio
async def test_takeover_during_dispatch_makes_an_unguarded_truncating_save_refuse(
    tmp_path, monkeypatch
):
    """A takeover landing before the claim exists is observed through the generation.

    A pending-rewrite retry dispatched by the periodic flush carries no
    ``expected_slot_name``, so the map recheck never runs for it — and a
    takeover firing between its dispatch and the worker's claim registration
    has no claim to mark. The dispatch-time takeover generation is the guard:
    the registration compares it and a moved value leaves the claim born
    overtaken, so the commit gate refuses. Staged by parking the worker at the
    registration itself, after the basis was read on the loop, and running a
    full resume in the gap.
    """
    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)

    entered = threading.Event()
    release = threading.Event()
    real_begin = SlotRegistry.begin_truncation_claim

    def _parked_begin(owner, name, *, basis=None, **kwargs):
        entered.set()
        _hold_until_released(release)
        return real_begin(owner, name, basis=basis, **kwargs)

    monkeypatch.setattr(SlotRegistry, "begin_truncation_claim", staticmethod(_parked_begin))

    waiting = _observe_ordering_wait(monkeypatch)

    # No ``expected_slot_name``: the flush-shaped dispatch, guarded only by the
    # claim. The basis is read inside ``save_slot_off_loop`` before the hop.
    save = asyncio.create_task(save_slot_off_loop(state, slot, list(slot.messages)[:2]))
    if not await _event_fired(entered, _WAIT):
        save.cancel()
        raise AssertionError(
            "the truncating save never reached its claim registration, so the takeover "
            "could not be staged inside the dispatch window under test"
        )

    # The takeover lands in the gap: the resume's note bumps the open watch,
    # and its read then waits for that watch to retire — which only the parked
    # save's settlement can do. So the resume is observed INSIDE that wait
    # before the save is released, and read only after it; awaiting the resume
    # first would hold the loop until the park's own bound expired.
    state._slots.pop(NAME)
    resume = asyncio.create_task(rehydrate_slot_from_history_async(state, NAME))
    await async_wait_until(
        waiting.is_set,
        timeout=_WAIT,
        describe=lambda: f"resume done={resume.done()} watches={state._takeover_watches}",
    )
    assert not resume.done()
    release.set()

    assert await save is False
    replacement = await resume
    assert replacement is not None
    assert len(replacement.messages) == 4
    on_disk = state.conversation_log.read_messages_chained(slot_transcript_key(NAME))
    assert len(on_disk) == 4
    assert state._truncation_claims == {}


@pytest.mark.asyncio
async def test_cancelled_dispatch_keeps_the_watch_open_for_its_running_worker(
    tmp_path, monkeypatch
):
    """A cancelled await does not retire the watch under a worker still saving.

    The executor cannot be interrupted: a client disconnect cancels the awaiting
    task while the worker runs on, and a watch retired at that moment would let
    a takeover in the still-open dispatch gap go unobserved. Ownership of the
    close therefore rides with the worker — the loop side releases the holder
    only when the worker provably never ran — so the takeover staged below is
    observed and the orphaned write still refuses.
    """
    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)

    entered = threading.Event()
    release = threading.Event()
    real_begin = SlotRegistry.begin_truncation_claim

    def _parked_begin(owner, name, *, basis=None, **kwargs):
        entered.set()
        _hold_until_released(release)
        return real_begin(owner, name, basis=basis, **kwargs)

    monkeypatch.setattr(SlotRegistry, "begin_truncation_claim", staticmethod(_parked_begin))

    save = asyncio.create_task(save_slot_off_loop(state, slot, list(slot.messages)[:2]))
    if not await _event_fired(entered, _WAIT):
        save.cancel()
        raise AssertionError("the truncating save never reached its claim registration")

    save.cancel()
    with pytest.raises(asyncio.CancelledError):
        await save
    # The worker still runs under its watch: the cancelled await released
    # nothing, so the takeover below has something to move.
    assert NAME in state._takeover_watches

    state._slots.pop(NAME)
    replacement = state.get_or_create_slot(NAME)
    release.set()

    # The worker settles on its own schedule; the watch drains when it closes
    # its basis, and the orphaned truncation never reaches the file.
    await async_wait_until(
        lambda: state._takeover_watches == {},
        timeout=_WAIT,
        describe=lambda: f"watches={state._takeover_watches}",
    )
    on_disk = state.conversation_log.read_messages_chained(slot_transcript_key(NAME))
    assert len(on_disk) == 4
    assert state._slots[NAME] is replacement
    assert state._truncation_claims == {}


def test_flush_pass_skips_a_slot_whose_key_changed_owner_mid_pass(tmp_path):
    """The periodic flush never saves a snapshot entry the map has stopped backing.

    The pass snapshots the slot table once and then pays real disk time per
    slot, so a same-key takeover can land between the snapshot and a later
    slot's turn — after the basis for that slot would be read, where the
    generation alone cannot help. The pass re-reads the live occupant at each
    slot's turn and skips a stale entry: the close flow that popped it owns
    its tail, and its window must not land on the replacement's transcript.
    """
    state = _make_state(tmp_path)
    decoy = state.get_or_create_slot("chat-2-1786")
    decoy.append("user", "decoy row")
    decoy.drain()
    victim = state.get_or_create_slot(NAME)
    victim.append("user", "victim row")
    victim.drain()

    flushed: list[str] = []
    real_flush = type(state).flush_slot_now

    def _swapping_flush(slot, takeover_basis=None):
        flushed.append(slot.key)
        if slot is decoy:
            # The takeover lands while the pass is busy with an earlier slot:
            # the victim's snapshot entry is stale from here on.
            state._slots.pop(NAME)
            state.get_or_create_slot(NAME)
        return real_flush(state, slot, takeover_basis=takeover_basis)

    state.flush_slot_now = _swapping_flush
    state._flush_dirty_slots()

    assert flushed == [decoy.key]
    on_disk = state.conversation_log.read_messages_chained(slot_transcript_key(NAME))
    assert on_disk == []


@pytest.mark.asyncio
async def test_a_resume_behind_a_saturated_executor_still_settles(tmp_path, monkeypatch):
    """The ordering wait holds no executor thread, so it cannot starve the save it waits for.

    Two default-executor threads. A truncating save takes one and parks inside
    its lock; a resume notes the takeover and waits for the ordering to settle.
    A waiter parked on the pool would take the other thread, and a probe job
    submitted then could not run -- the shape in which a burst of resumes holds
    every thread the saves they wait for need, and all of them time out. The
    loop-side wait leaves the pool alone: the probe runs at once, and once the
    save is released it refuses at its commit gate, retires, and the resume
    settles within the bound.
    """
    from concurrent.futures import ThreadPoolExecutor

    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="two-lane")
    asyncio.get_running_loop().set_default_executor(pool)
    entered, release, _archived = _park_save_inside_lock(monkeypatch)
    waiting = _observe_ordering_wait(monkeypatch)
    save = asyncio.create_task(save_slot_off_loop(state, slot, list(slot.messages)[:2]))
    await _save_reached_park(entered, save)
    # One pool thread is inside the parked save. The resume's note moves the
    # watch; its wait must not take the other.
    state._slots.pop(NAME)
    resume = asyncio.create_task(rehydrate_slot_from_history_async(state, NAME))
    assert await _event_fired(waiting, _WAIT), "the resume never reached its wait"
    assert not resume.done()
    # The discriminating probe: a job submitted to the saturated pool now runs
    # only if the resume's wait is not itself occupying a pool thread.
    probe = asyncio.get_running_loop().run_in_executor(None, lambda: "ran")
    assert (
        await await_until(probe, what="the probe on the pool") == "ran"
    ), "the ordering wait held the pool thread"
    release.set()
    assert await save is False
    replacement = await await_until(resume, what="the resume settling")
    assert replacement is not None
    assert [m["content"] for m in replacement.messages] == [
        "first question",
        "first answer",
        "second question",
        "second answer",
    ]
    assert state._takeover_watches == {}
    assert state._takeover_settle_waiters == {}


@pytest.mark.asyncio
async def test_an_append_shaped_save_does_not_make_the_ordering_pending(tmp_path, monkeypatch):
    """A resume beside a plain append reads without waiting; beside a rewrite it waits.

    An append-shaped save holds the key's watch (so a takeover in its dispatch
    gap is still recorded should it turn truncating) but it registers no claim
    and is never refused, so there is no fallback append for a reader to wait
    behind. Only a truncating holder, or an overtaken claim, makes the key's
    ordering pending.
    """
    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    plain = SlotRegistry.open_takeover_basis(state, NAME, truncating=False)
    try:
        assert SlotRegistry.takeover_ordering_pending(state, NAME) is False
        SlotRegistry.note_same_key_takeover(state, NAME, transcript=f"dashboard:{NAME}")
        assert SlotRegistry.takeover_ordering_pending(state, NAME) is False
        truncating = SlotRegistry.open_takeover_basis(state, NAME, truncating=True)
        try:
            assert SlotRegistry.takeover_ordering_pending(state, NAME) is True
        finally:
            SlotRegistry.close_takeover_basis(state, truncating)
        assert SlotRegistry.takeover_ordering_pending(state, NAME) is False
        # The dispatcher's shape is what the live dispatcher states: a plain
        # append does not open a truncating basis.
        slot.append("user", "a fifth row")
        slot.drain()
        opened: list = []
        real_open = SlotRegistry.open_takeover_basis

        def _recording_open(owner, name, **kwargs):
            opened.append(kwargs.get("truncating"))
            return real_open(owner, name, **kwargs)

        monkeypatch.setattr(SlotRegistry, "open_takeover_basis", staticmethod(_recording_open))
        assert await save_slot_off_loop(state, slot)
        assert opened == [False]
        slot._pending_rewrite = True
        assert await save_slot_off_loop(state, slot)
        assert opened == [False, True]
    finally:
        SlotRegistry.close_takeover_basis(state, plain)
    assert state._takeover_watches == {}


@pytest.mark.asyncio
async def test_a_dispatch_that_turns_truncating_raises_its_basis_before_its_claim(
    tmp_path, monkeypatch
):
    """An append-shaped dispatch that finds ``_pending_rewrite`` set makes the key pending.

    The worker reads the slot's shape itself, so a regenerate whose inline save
    failed between the dispatch and the worker can turn a plain append into a
    rewrite. The basis the dispatcher opened as append-shaped is raised to
    truncating on the worker BEFORE the claim is registered: from that instant
    a reader asking whether the ordering is pending counts this save, and the
    claim it then registers is born overtaken by the note that landed in the
    gap. Staged by parking the worker at its entry, after the dispatcher read
    the slot's shape and before the worker does.
    """
    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    entered = threading.Event()
    release = threading.Event()
    real_save = chat_persistence._save_slot_to_history

    def _parked_entry(*args, **kwargs):
        entered.set()
        _hold_until_released(release)
        return real_save(*args, **kwargs)

    monkeypatch.setattr(chat_persistence, "_save_slot_to_history", _parked_entry)
    seen: dict = {}
    real_begin = SlotRegistry.begin_truncation_claim

    def _recording_begin(owner, name, *, basis=None, **kwargs):
        seen["pending_at_claim"] = SlotRegistry.takeover_ordering_pending(owner, name)
        seen["basis_truncating"] = basis.truncating if basis is not None else None
        return real_begin(owner, name, basis=basis, **kwargs)

    monkeypatch.setattr(SlotRegistry, "begin_truncation_claim", staticmethod(_recording_begin))
    opened: list = []
    real_open = SlotRegistry.open_takeover_basis

    def _recording_open(owner, name, **kwargs):
        opened.append(kwargs.get("truncating"))
        return real_open(owner, name, **kwargs)

    monkeypatch.setattr(SlotRegistry, "open_takeover_basis", staticmethod(_recording_open))
    # Dispatched append-shaped: the slot carries no rewrite and no snapshot.
    assert slot._pending_rewrite is False
    save = asyncio.create_task(save_slot_off_loop(state, slot))
    assert await _event_fired(entered, _WAIT), "the save never reached its worker"
    assert opened == [False]
    assert SlotRegistry.takeover_ordering_pending(state, NAME) is False
    # The gap: a takeover note lands, and a regenerate's failed inline save
    # leaves the slot owing a rewrite, before the worker reads the slot.
    SlotRegistry.note_same_key_takeover(state, NAME, transcript=f"dashboard:{NAME}")
    assert SlotRegistry.takeover_ordering_pending(state, NAME) is False
    slot.messages = list(slot.messages)[:2]
    slot._pending_rewrite = True
    release.set()
    # Born overtaken by the note that preceded the claim: the rewrite refuses,
    # the transcript is untouched, the retry stays owed.
    assert await save is False
    assert seen["basis_truncating"] is True, "the worker did not raise its append-shaped basis"
    assert seen["pending_at_claim"] is True
    on_disk = state.conversation_log.read_messages_chained(slot_transcript_key(NAME))
    assert len(on_disk) == 4
    assert slot._pending_rewrite is True
    assert state._takeover_watches == {}


def test_takeover_note_marks_every_undecided_claim_and_only_those(tmp_path):
    """Two claims can be live for one key; a takeover loses both, once decided stays."""
    state = _make_state(tmp_path)
    first = SlotRegistry.begin_truncation_claim(state, NAME)
    second = SlotRegistry.begin_truncation_claim(state, NAME)
    assert SlotRegistry.commit_truncation_claim(state, first)

    SlotRegistry.note_same_key_takeover(state, NAME)
    # A committed decision is final in both directions: the takeover cannot
    # revoke it, and re-asking answers the same way.
    assert first.outcome == "committed"
    assert SlotRegistry.commit_truncation_claim(state, first)
    assert second.outcome == "overtaken"
    assert not SlotRegistry.commit_truncation_claim(state, second)

    SlotRegistry.retire_truncation_claim(state, NAME, first)
    assert state._truncation_claims == {NAME: [second]}
    SlotRegistry.retire_truncation_claim(state, NAME, second)
    assert state._truncation_claims == {}
    # Retiring an already-retired claim is harmless, mirroring construction marks.
    SlotRegistry.retire_truncation_claim(state, NAME, second)


def test_a_stale_basis_leaves_the_claim_born_overtaken(tmp_path):
    """The open watch bridges takeovers that fire before any claim exists."""
    state = _make_state(tmp_path)
    basis = SlotRegistry.open_takeover_basis(state, NAME)
    assert basis is not None
    SlotRegistry.note_same_key_takeover(state, NAME)

    stale = SlotRegistry.begin_truncation_claim(state, NAME, basis=basis)
    assert stale is not None
    assert stale.outcome == "overtaken"
    assert not SlotRegistry.commit_truncation_claim(state, stale)
    SlotRegistry.retire_truncation_claim(state, NAME, stale)
    SlotRegistry.close_takeover_basis(state, basis)

    # A basis opened after the takeover is current again: the next save is a
    # new dispatch that saw the post-takeover world, and it must not be
    # refused for history it never raced.
    fresh_basis = SlotRegistry.open_takeover_basis(state, NAME)
    fresh = SlotRegistry.begin_truncation_claim(state, NAME, basis=fresh_basis)
    assert fresh is not None
    assert fresh.outcome == ""
    assert SlotRegistry.commit_truncation_claim(state, fresh)
    SlotRegistry.retire_truncation_claim(state, NAME, fresh)
    SlotRegistry.close_takeover_basis(state, fresh_basis)
    assert state._truncation_claims == {}
    # The last holder out retires the key's watch: the table is bounded by
    # in-flight saves, not by the keys the process has published.
    assert state._takeover_watches == {}


def test_takeovers_of_unwatched_keys_leave_no_record(tmp_path):
    """The watch table stays empty for publications with no save in flight."""
    state = _make_state(tmp_path)
    state.get_or_create_slot(NAME)
    state.get_or_create_slot("chat-2-1786")
    state._slots.pop(NAME)
    state.get_or_create_slot(NAME)
    SlotRegistry.note_same_key_takeover(state, "chat-3-1787")
    assert state._takeover_watches == {}


@pytest.mark.asyncio
async def test_a_watch_admits_a_bounded_number_of_declared_transcripts(tmp_path):
    """The transcript names one teardown watch retains stop at a stated limit.

    A resume's declared read target is request-controlled, so the set it lands
    in is bounded at admission: the note that would exceed the limit records
    nothing -- no count bump, no claim marked -- and the resume behind it is
    refused with the retryable lock-contention error rather than read.
    """
    from kiro_crew.dashboard.slot_registry import _MAX_NOTED_TRANSCRIPTS_PER_WATCH

    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    limit = _MAX_NOTED_TRANSCRIPTS_PER_WATCH
    basis = SlotRegistry.open_takeover_basis(state, NAME)
    try:
        claim = SlotRegistry.begin_truncation_claim(state, NAME, basis=basis)
        for i in range(limit):
            assert SlotRegistry.note_same_key_takeover(state, NAME, transcript=f"t-{i}") is True
        watch = state._takeover_watches[NAME]
        assert len(watch.noted_transcripts) == limit
        assert watch.count == limit
        # One past the limit: refused, and nothing about it is recorded.
        fresh_claim = SlotRegistry.begin_truncation_claim(state, NAME)
        assert SlotRegistry.note_same_key_takeover(state, NAME, transcript="t-overflow") is False
        assert len(watch.noted_transcripts) == limit
        assert watch.count == limit
        assert fresh_claim is not None and fresh_claim.outcome == ""
        assert claim is not None and claim.outcome == "overtaken"
        # A name the watch already holds, and a bare publication, stay admitted.
        assert SlotRegistry.note_same_key_takeover(state, NAME, transcript="t-0") is True
        assert SlotRegistry.note_same_key_takeover(state, NAME) is True
        assert watch.count == limit + 2
        assert fresh_claim.outcome == "overtaken"
        SlotRegistry.retire_truncation_claim(state, NAME, claim)
        SlotRegistry.retire_truncation_claim(state, NAME, fresh_claim)

        # End to end: the resume whose note is refused does not read.
        state._slots.pop(NAME)
        with pytest.raises(chat_persistence.HistoryLockTimeout):
            await rehydrate_slot_from_history_async(state, NAME)
        assert NAME not in state._slots
    finally:
        SlotRegistry.close_takeover_basis(state, basis)
    assert state._takeover_watches == {}


def test_archive_dedup_resolves_the_physical_stem_of_a_legacy_transcript(tmp_path) -> None:
    """A pre-migration Slack transcript's rotation archives are found by its FILE stem.

    The bare ``<ts>.jsonl`` a thread logged under before the canonical
    ``slack:<ts>`` key is still the file that key resolves to, and rotation
    names its archives after that file: ``<ts>__*``. An absence check that
    derived the archive stem from the logical key would look for
    ``slack_<ts>__*``, find nothing, and append an archived row a second time.
    """
    from kiro_crew.history import ConversationLog, _archive_lines

    log = ConversationLog(base_dir=tmp_path)
    ts = "1700000000.000100"
    key = f"slack:{ts}"
    # The legacy file, addressed through the canonical key.
    bare = tmp_path / f"{ts}.jsonl"
    bare.write_text(
        '{"_type": "metadata", "created_at": "2026-01-01T00:00:00+00:00", "last_consolidated": 0}\n'
        '{"role": "user", "content": "live-row", "ts": "2026-01-01T00:00:02+00:00"}\n',
        encoding="utf-8",
    )
    assert log._path(key) == bare, "the canonical key must resolve to the legacy file"
    # A row size rotation moved out of that file, archived under the file's stem.
    archived_row = (
        '{"role": "assistant", "content": "archived-row", '
        '"ts": "2026-01-01T00:00:01+00:00", "meta": {"mid": "m-archived"}}\n'
    )
    _archive_lines(bare.stem, [archived_row], reason="rotate", base=tmp_path)
    assert list(
        (tmp_path / "archive").glob(f"{ts}__*.jsonl")
    ), "the archive is named by the file stem"

    appended = log.append_if_absent(
        key, "assistant", "archived-row", mid="m-archived", include_rotated=True
    )
    assert appended is False, "an archived identity read as absent and was appended again"
    contents = [m["content"] for m in log.read_messages(key)]
    assert contents == ["live-row"], contents
    # The live-file check is unchanged: a genuinely new row still lands.
    assert log.append_if_absent(key, "assistant", "new-row", mid="m-new", include_rotated=True)


@pytest.mark.asyncio
async def test_a_save_that_becomes_truncating_after_dispatch_still_loses_to_a_takeover(
    tmp_path, monkeypatch
):
    """An append-shaped dispatch whose worker adopts ``_pending_rewrite`` is still ordered.

    ``_save_slot_to_history`` reads ``slot._pending_rewrite`` on the worker, so a
    save dispatched append-shaped (a metadata edit, a transfer's pre-read flush
    -- no ``expected_slot_name``) can become a truncating rewrite in the gap
    between its dispatch and the worker's read: a regenerate truncates the
    window and its own inline save fails, leaving the flag set. A takeover that
    lands in that same gap has no claim to mark yet, and a claim registered
    with no basis observes nothing before its own registration -- so the
    orphaned truncation would commit over the transcript the resume reads. The
    dispatcher opens a watch for every save its worker could adopt a truncation
    on, and the claim is born overtaken.
    """
    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    # The dispatch happens while the save is append-shaped: the slot is not
    # pending a rewrite and no snapshot is supplied. The worker parks before it
    # reads the slot's state.
    assert slot._pending_rewrite is False
    entered = threading.Event()
    release = threading.Event()
    real_save = chat_persistence._save_slot_to_history

    def _parked_save(*args, **kwargs):
        entered.set()
        _hold_until_released(release)
        return real_save(*args, **kwargs)

    monkeypatch.setattr(chat_persistence, "_save_slot_to_history", _parked_save)
    save = asyncio.create_task(save_slot_off_loop(state, slot, force=True))
    if not await _event_fired(entered, _WAIT):
        save.cancel()
        raise AssertionError("the save never reached its worker")

    # In the gap: a regenerate truncates the live window and its inline save
    # fails, leaving the slot pending a rewrite (the shape chat_regenerate
    # leaves behind); then a same-key takeover announces itself.
    slot.messages = list(slot.messages)[:2]
    slot._pending_rewrite = True
    slot._dirty = True
    state._slots.pop(NAME)
    SlotRegistry.note_same_key_takeover(state, NAME, transcript=slot_transcript_key(NAME))
    release.set()

    assert await save is False, "the orphaned truncation committed over the takeover's transcript"
    on_disk = state.conversation_log.read_messages_chained(slot_transcript_key(NAME))
    assert len(on_disk) == 4, "the refused save must leave the transcript untouched"
    assert state._takeover_watches == {}
    assert state._truncation_claims == {}


def test_claim_helpers_tolerate_owners_without_a_claim_table():
    """Partial test doubles get the pre-contract shape, never an AttributeError.

    Owners are built attribute by attribute across the suite (the same reason
    ``_slots_under_construction`` is read through getattr), so every helper
    no-ops — and the commit gate fails OPEN, because an unguarded save is the
    established behavior for a state that carries no claim table.
    """
    owner = object()
    assert SlotRegistry.begin_truncation_claim(owner, NAME) is None
    assert SlotRegistry.open_takeover_basis(owner, NAME) is None
    SlotRegistry.close_takeover_basis(owner, None)
    SlotRegistry.note_same_key_takeover(owner, NAME)
    SlotRegistry.retire_truncation_claim(owner, NAME, None)
    assert SlotRegistry.commit_truncation_claim(owner, TruncationClaim())


@pytest.mark.asyncio
async def test_shutdown_saves_the_occupant_that_won_a_refused_key(tmp_path, monkeypatch):
    """A shutdown save refused by a takeover revisits and saves the winner.

    Shutdown has no later pass to lean on — the process exits after it — so a
    refusal must not leave the key's CURRENT occupant unsaved: its window is
    what the next startup restores.
    """
    state, slot = _state_with_saved_transcript(tmp_path)
    successor = object.__new__(type(slot))
    successor._answers_kept = {}

    saved: list = []

    def _refusing_first(_state, target, **kwargs):
        saved.append(target)
        if target is slot:
            # The takeover lands during the save: the original's write loses
            # its key and the map now holds the winner.
            state._slots[NAME] = successor
            return False
        return True

    monkeypatch.setattr(chat_persistence, "_save_slot_to_history", _refusing_first)
    chat_persistence.save_all_slots_to_history(state)

    assert saved == [slot, successor]
    assert state._takeover_watches == {}


def _stage_pending_rewrite_with_tail(slot) -> None:
    """A rewind that never committed, then more conversation on top of it.

    The window shape the hand-over hazard needs: the truncation makes the
    save rewrite-shaped (``_pending_rewrite``), and the appended tail is real
    conversation the transcript does not hold yet — rows whose only remaining
    writer is the save under test.
    """
    slot.messages = list(slot.messages)[:2]
    slot._pending_rewrite = True
    slot.append("user", "TAIL-after-failed-rewrite")
    slot.drain()
    slot._dirty = True


@pytest.mark.asyncio
async def test_refused_handover_save_lands_the_tail_ahead_of_the_takeover_read(
    tmp_path, monkeypatch
):
    """A takeover read queued behind a refused hand-over save hydrates WITH the tail.

    The ordering hazard: a ``_pending_rewrite`` hand-over save is refused at
    the commit gate while the takeover's transcript read waits on the same
    per-session lock. An append deferred to the loop-side drain arm runs after
    that read acquires the lock, so the replacement publishes a window without
    the tail rows — and its own later truncating rewrite rebuilds the file
    without collecting foreign appends, dropping them for good. The commit
    gate's append-safe fallback closes it: the refused save lands the tail
    id-deduped BEFORE releasing the lock, so the queued read finds a transcript
    that already carries the rows and the replacement's window includes them.
    """
    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    _stage_pending_rewrite_with_tail(slot)
    entered, release, archived = _park_save_inside_lock(monkeypatch)

    # Shaped like the hand-over drain's dispatch: no explicit snapshot, the
    # rewrite shape comes from ``_pending_rewrite`` alone.
    save = asyncio.create_task(
        save_slot_off_loop(
            state,
            slot,
            closed=False,
            best_effort=False,
            expected_history_key=slot_history_key(slot),
            rows_only=True,
        )
    )
    await _save_reached_park(entered, save)
    state._slots.pop(NAME)

    resume = asyncio.create_task(rehydrate_slot_from_history_async(state, NAME))
    # One scheduling runs the resume up to its first await — the takeover note
    # marks the claim, and the read is dispatched to queue behind the lock the
    # parked save still holds.
    await asyncio.sleep(0)
    assert _sole_claim(state).outcome == "overtaken"
    release.set()

    # The truncation still loses: nothing rebuilt, no archive residue.
    assert await save is False
    assert archived == []

    # The core of the contract: the read that was queued behind the refused
    # save observes the tail rows the fallback appended under its lock, so
    # the replacement's OWN WINDOW carries them — a later truncating rewrite
    # by the replacement keeps them as window rows.
    replacement = await resume
    assert replacement is not None
    contents = [m["content"] for m in replacement.messages]
    assert "TAIL-after-failed-rewrite" in contents, (
        "the replacement hydrated a window without the tail rows the refused "
        "save owed: the append-safe fallback did not run ahead of the read"
    )
    for expected in ("first question", "first answer", "second question", "second answer"):
        assert expected in contents, "the lost truncation must not drop on-disk rows"
    on_disk = [
        m["content"]
        for m in state.conversation_log.read_messages_chained(slot_transcript_key(NAME))
    ]
    assert "TAIL-after-failed-rewrite" in on_disk
    assert len(on_disk) == 5
    assert state._truncation_claims == {}


@pytest.mark.asyncio
async def test_commit_gate_fallback_lands_private_rows_under_a_restricted_line(
    tmp_path, monkeypatch
):
    """The gate's own append-safe fallback settles the header before its rows.

    Same contract as the drain arm, at the other half of the pair: a refused
    hand-over save of an incognito slot appends its tail under the lock it
    still holds, onto a line a persistent replacement published. The line is
    tightened first — mode, cleared store, carried execution record — with the
    replacement's own fields kept, so the takeover's read finds a transcript
    the derivation seam already withholds.
    """
    from kiro_crew.execution_context import EXECUTION_CONTEXT_KEY, ExecutionContext, MemoryStoreRef
    from kiro_crew.history import transcript_withholds_derivation

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(NAME, memory_mode="incognito")
    slot.append("user", "off the record")
    slot.drain()
    _stage_pending_rewrite_with_tail(slot)
    history_key = slot_transcript_key(NAME)
    record = ExecutionContext(None, MemoryStoreRef("default"), "template", "").to_record()
    assert await asyncio.to_thread(
        state.conversation_log.update_metadata_if,
        history_key,
        {
            "memory_mode": "persistent",
            "memory_store": "default",
            "title": "Replacement title",
            EXECUTION_CONTEXT_KEY: record,
        },
        lambda _meta: True,
    )
    entered, release, archived = _park_save_inside_lock(monkeypatch)

    save = asyncio.create_task(
        save_slot_off_loop(
            state,
            slot,
            closed=False,
            best_effort=False,
            expected_history_key=slot_history_key(slot),
            rows_only=True,
        )
    )
    await _save_reached_park(entered, save)
    state._slots.pop(NAME)
    SlotRegistry.note_same_key_takeover(state, NAME, transcript=history_key)
    assert _sole_claim(state).outcome == "overtaken"
    release.set()
    assert await save is False
    assert archived == []

    meta = state.conversation_log.get_metadata(history_key)
    assert meta.get("memory_mode") == "incognito", meta
    assert not meta.get("memory_store"), "a restricted line names no store"
    assert meta[EXECUTION_CONTEXT_KEY]["memory_mode"] == "incognito"
    assert meta.get("title") == "Replacement title", "the replacement's own fields stay"
    assert transcript_withholds_derivation(state.conversation_log, history_key) is True
    on_disk = [m["content"] for m in state.conversation_log.read_messages_chained(history_key)]
    assert "TAIL-after-failed-rewrite" in on_disk, "the fallback still lands the tail"
    assert state._truncation_claims == {}


@pytest.mark.asyncio
async def test_a_refused_claim_keeps_the_window_owed_through_the_flush(tmp_path, monkeypatch):
    """A flush whose save lost its claim, and whose fallback did not land, stays dirty.

    ``flush_slot_now`` clears ``_dirty`` on any return that did not raise unless
    the dirty generation moved under it. A claim refusal that returned without
    re-arming would let the pass clear the flag over a tail it never wrote: the
    unsaved rows sit within ``_disk_window_len`` of a pending-rewrite window,
    so nothing else counts them as unsaved, and the hand-over would then report
    them persisted. The refusal keeps the state owed like every other
    retryable refusal in the save, and the fallback's own refusal -- a header
    whose contract could not be confirmed -- appends nothing.
    """
    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    _stage_pending_rewrite_with_tail(slot)
    entered, release, archived = _park_save_inside_lock(monkeypatch)
    # The fallback cannot confirm the header: nothing may be appended.
    monkeypatch.setattr(metadata_line, "tighten_line_for_appends", lambda *a, **k: None)

    # The periodic pass itself, off the loop as the flush loop runs it: it
    # captures the dirty generation, saves, and clears the flag unless the
    # generation moved.
    flush = asyncio.create_task(asyncio.to_thread(state.flush_slot_now, slot))
    if not await _event_fired(entered, _WAIT):
        flush.cancel()
        raise AssertionError("the flush save never reached its in-lock park seam")
    state._slots.pop(NAME)
    SlotRegistry.note_same_key_takeover(state, NAME, transcript=slot_transcript_key(NAME))
    assert _sole_claim(state).outcome == "overtaken"
    release.set()
    await flush

    assert slot._dirty is True, "the refused save let the flush clear the dirty flag"
    assert archived == []
    on_disk = [
        m["content"]
        for m in state.conversation_log.read_messages_chained(slot_transcript_key(NAME))
    ]
    assert "TAIL-after-failed-rewrite" not in on_disk, "an unconfirmed header admits no row"
    assert len(on_disk) == 4, "the refused truncation left the transcript untouched"
    assert state._truncation_claims == {}


@pytest.mark.asyncio
async def test_commit_gate_fallback_does_not_duplicate_rows_rotated_into_archives(
    tmp_path, monkeypatch
):
    """The gate's own replay judges absence against archives and the live file alike.

    Same hazard as the drain arm, at the other half of the pair: a refused
    hand-over save lands its window under the lock it still holds, and a
    window reaching past the live file's rotation cut would otherwise re-land
    every archived row.
    """
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 1200)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 3)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(NAME)
    for i in range(12):
        slot.append("user" if i % 2 == 0 else "assistant", f"ROW-{i:02d} " + "x" * 40)
    slot.drain()
    history_key = slot_transcript_key(NAME)
    assert await save_slot_off_loop(state, slot, force=True)
    await asyncio.to_thread(
        state.conversation_log.append, history_key, "assistant", "FOREIGN " + "y" * 40
    )
    rotated = state.conversation_log.read_rotated_messages_chained(history_key)
    live = state.conversation_log.read_messages_chained(history_key)
    assert rotated and len(live) < 12

    def identities(rows):
        return [(m.get("role"), (m.get("meta") or {}).get("mid"), m.get("content")) for m in rows]

    before = identities(rotated + live)

    slot._pending_rewrite = True
    slot.append("user", "TAIL-after-failed-rewrite")
    slot.drain()
    slot._dirty = True
    entered, release, archived = _park_save_inside_lock(monkeypatch)
    save = asyncio.create_task(
        save_slot_off_loop(
            state,
            slot,
            closed=False,
            best_effort=False,
            expected_history_key=slot_history_key(slot),
            rows_only=True,
        )
    )
    await _save_reached_park(entered, save)
    state._slots.pop(NAME)
    SlotRegistry.note_same_key_takeover(state, NAME, transcript=history_key)
    assert _sole_claim(state).outcome == "overtaken"
    release.set()
    assert await save is False

    rotated = state.conversation_log.read_rotated_messages_chained(history_key)
    live = state.conversation_log.read_messages_chained(history_key)
    after = identities(rotated + live)
    assert len(after) == len(set(after)), "a window row was appended a second time"
    assert after[: len(before)] == before, "existing indices moved"
    assert [c for _, _, c in after[len(before) :]] == ["TAIL-after-failed-rewrite"]


@pytest.mark.asyncio
async def test_drain_reports_a_mid_save_takeover_refusal_as_the_append_it_becomes(
    tmp_path, monkeypatch
):
    """A drain whose save loses to a MID-SAVE takeover verifies the rows, not the loss.

    The basis check at the drain's dispatch can only see takeovers that already
    moved the watch; one that fires while the rows-only save is in flight
    refuses at the commit gate instead. That refusal is not a loss — the gate's
    fallback landed the rows under its lock — so the drain must route it to the
    append-safe arm (idempotent, verifying) rather than report the close's tail
    as unrecoverable.
    """
    from kiro_crew.dashboard import chat_handlers as handlers

    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    _stage_pending_rewrite_with_tail(slot)
    entered, release, archived = _park_save_inside_lock(monkeypatch)

    basis = SlotRegistry.open_takeover_basis(state, NAME)
    try:
        drain = asyncio.create_task(
            handlers._persist_handover_tail(state, NAME, slot, takeover_basis=basis)
        )
        await _save_reached_park(entered, drain)
        # The takeover publishes while the drain's save holds the lock: the
        # claim is marked, the watch moves, and the dispatch-time basis check
        # is already behind us.
        state._slots.pop(NAME)
        replacement = state.get_or_create_slot(NAME)
        assert _sole_claim(state).outcome == "overtaken"
        release.set()

        drained = await drain
    finally:
        SlotRegistry.close_takeover_basis(state, basis)

    assert drained.rows_committed is True, (
        "a takeover-refused drain save whose rows the commit gate landed "
        "append-safely must not be reported as a lost tail"
    )
    assert state._slots[NAME] is replacement
    assert archived == []
    on_disk = [
        m["content"]
        for m in state.conversation_log.read_messages_chained(slot_transcript_key(NAME))
    ]
    assert "TAIL-after-failed-rewrite" in on_disk
    assert len(on_disk) == 5
    assert state._truncation_claims == {}


@pytest.mark.asyncio
async def test_resume_waits_for_a_save_still_in_dispatch_under_an_open_watch(tmp_path, monkeypatch):
    """A resume cannot outrun a takeover-losing save whose claim does not exist yet.

    The dispatch gap: a teardown opens its watch, submits the save, and the
    takeover note bumps the watch before the worker registers its claim — so a
    claims-only wait sees nothing pending, the resume reads, and the born-
    overtaken claim's refused save appends the tail behind the hydrated
    window. The barrier therefore waits on the WATCH through retirement:
    staged by parking the worker at the claim registration itself, with the
    resume dispatched mid-park.
    """
    from kiro_crew.dashboard import chat_handlers as handlers

    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    _stage_pending_rewrite_with_tail(slot)

    entered = threading.Event()
    release = threading.Event()
    real_begin = SlotRegistry.begin_truncation_claim

    def _parked_begin(owner, name, **kwargs):
        entered.set()
        _hold_until_released(release)
        return real_begin(owner, name, **kwargs)

    monkeypatch.setattr(SlotRegistry, "begin_truncation_claim", staticmethod(_parked_begin))

    # The resume's ordering wait is the state under test, so the negative
    # below is asserted against a resume that is provably parked in it rather
    # than one that has not been scheduled yet.
    waiting = _observe_ordering_wait(monkeypatch)

    basis = SlotRegistry.open_takeover_basis(state, NAME)
    try:
        drain = asyncio.create_task(
            handlers._persist_handover_tail(state, NAME, slot, takeover_basis=basis)
        )
        if not await _event_fired(entered, _WAIT):
            drain.cancel()
            raise AssertionError("the drain save never reached its claim registration")
        # The save is parked BEFORE its claim exists. The takeover lands now:
        # the note bumps the open watch (nothing else records it), and the
        # resume's read is dispatched while the claim table is still empty.
        state._slots.pop(NAME)
        resume = asyncio.create_task(rehydrate_slot_from_history_async(state, NAME))
        await async_wait_until(
            waiting.is_set,
            timeout=_WAIT,
            describe=lambda: f"resume done={resume.done()} watches={state._takeover_watches}",
        )
        assert not resume.done(), (
            "the resume read proceeded while a takeover-losing save was still in "
            "dispatch under an open watch: the barrier must wait for the watch, "
            "not only for registered claims"
        )
        release.set()
        drained = await drain
        # The dispatcher's close, exactly where the teardown call sites put
        # it: once the save's outcome is in hand. The watch retiring is what
        # frees the waiting resume — which is the assertion: the read was
        # held through the whole dispatch-to-retirement span.
        SlotRegistry.close_takeover_basis(state, basis)
        replacement = await resume
    finally:
        release.set()
        SlotRegistry.close_takeover_basis(state, basis)

    assert drained.rows_committed is True
    assert replacement is not None
    contents = [m["content"] for m in replacement.messages]
    assert "TAIL-after-failed-rewrite" in contents, (
        "the replacement hydrated a window without the tail the born-overtaken " "save appended"
    )
    assert state._truncation_claims == {}


@pytest.mark.asyncio
async def test_cancelled_caller_leaves_its_watch_open_for_the_running_worker(tmp_path, monkeypatch):
    """Cancellation after submission transfers the caller's basis to the worker.

    The caller's unwind reaches its ``finally`` close immediately, while the
    shielded worker may still be pre-registration under the watch — retiring
    it there leaves a takeover in that gap unrecorded, and the orphaned
    truncation commits over the takeover's transcript. Ownership transfers
    instead: the caller's close is a no-op and the watch retires only when
    the worker settles.
    """
    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    _stage_pending_rewrite_with_tail(slot)

    entered = threading.Event()
    release = threading.Event()
    real_save = chat_persistence._save_slot_to_history

    def _parked_save(*args, **kwargs):
        entered.set()
        _hold_until_released(release)
        return real_save(*args, **kwargs)

    monkeypatch.setattr(chat_persistence, "_save_slot_to_history", _parked_save)

    basis = SlotRegistry.open_takeover_basis(state, NAME)

    async def _caller() -> bool:
        try:
            return await save_slot_off_loop(
                state,
                slot,
                closed=False,
                best_effort=False,
                expected_history_key=slot_history_key(slot),
                rows_only=True,
                takeover_basis=basis,
            )
        finally:
            # The dispatcher's own unwind close, exactly as the teardown
            # call sites are shaped.
            SlotRegistry.close_takeover_basis(state, basis)

    caller = asyncio.create_task(_caller())
    assert await _event_fired(entered, _WAIT), "the worker never started"
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller

    # The caller is gone, its finally ran — and the watch MUST still be open,
    # because the worker is still pre-completion under it. A takeover arriving
    # now is recorded through this watch.
    assert NAME in state._takeover_watches, (
        "the cancelled caller retired its watch while the shielded worker was "
        "still running: a takeover in this window goes unrecorded"
    )
    state._slots.pop(NAME)
    state.get_or_create_slot(NAME)

    release.set()
    # The worker settles, its future's done-callback releases the transferred
    # basis, and the watch retires. Bounded wait on the loop, named on a miss.
    await async_wait_until(
        lambda: NAME not in state._takeover_watches,
        timeout=_WAIT,
        describe=lambda: (
            "the transferred basis was never released after the worker settled; "
            f"watches={state._takeover_watches}"
        ),
    )
    # The takeover was recorded: the save refused rather than committing an
    # orphaned truncation over the replacement's transcript.
    on_disk = [
        m["content"]
        for m in state.conversation_log.read_messages_chained(slot_transcript_key(NAME))
    ]
    for expected in ("first question", "first answer", "second question", "second answer"):
        assert expected in on_disk, "the orphaned truncation must not have committed"


@pytest.mark.asyncio
async def test_append_safe_fallback_persists_the_complete_row(tmp_path, monkeypatch):
    """The refused save's fallback appends the row the save would have written.

    A (role, content) reconstruction drops the row's ``ts``, provenance,
    ``variants`` and ``meta`` from its only durable copy. The fallback rides
    the fully built entries instead, so the appended tail is byte-shaped like
    the committed payload would have been.
    """
    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    slot.messages = list(slot.messages)[:2]
    slot._pending_rewrite = True
    slot.append("assistant", "TAIL-primary")
    tail = slot.messages[-1]
    tail["variants"] = [{"content": "TAIL-primary"}, {"content": "TAIL-alternate"}]
    tail["variant_idx"] = 0
    tail_ts = tail.get("ts")
    slot.drain()
    slot._dirty = True

    entered, release, archived = _park_save_inside_lock(monkeypatch)
    save = asyncio.create_task(
        save_slot_off_loop(
            state,
            slot,
            closed=False,
            best_effort=False,
            expected_history_key=slot_history_key(slot),
            rows_only=True,
        )
    )
    await _save_reached_park(entered, save)
    state._slots.pop(NAME)
    resume = asyncio.create_task(rehydrate_slot_from_history_async(state, NAME))
    await asyncio.sleep(0)
    assert _sole_claim(state).outcome == "overtaken"
    release.set()

    assert await save is False
    replacement = await resume
    assert replacement is not None

    on_disk = state.conversation_log.read_messages_chained(slot_transcript_key(NAME))
    appended = [m for m in on_disk if m.get("content") == "TAIL-primary"]
    assert len(appended) == 1
    row = appended[0]
    assert [v.get("content") for v in row.get("variants", [])] == [
        "TAIL-primary",
        "TAIL-alternate",
    ], "the appended row must carry the variants the save would have written"
    assert row.get("variant_idx") == 0
    if tail_ts:
        assert row.get("ts") == tail_ts, "the appended row must keep its own ts"
    # The hydrated replacement carries the full row too, variants included.
    hydrated = [m for m in replacement.messages if m.get("content") == "TAIL-primary"]
    assert hydrated and hydrated[0].get(
        "variants"
    ), "the replacement's window must hydrate the appended row with its variants"


@pytest.mark.asyncio
async def test_append_safe_fallback_never_lands_a_row_that_sorts_before_the_one_it_follows(
    tmp_path, monkeypatch
):
    """A fallback row stamped before the rows already on disk is moved past them.

    The prebuilt entry carries the ``ts`` the row got when it entered the
    window. Rows another writer landed after that stamp -- here an append that
    reached the transcript while the rewrite was still queued -- sit on disk
    ahead of it, and a reader ordering by ``ts`` (``transcript_sort_key``, the
    replay) would place the fallback's row before the row it was appended
    after. ``append`` stamps a prebuilt entry by the same monotonic rule as a
    clock-stamped one: kept when it already falls after the last row, else one
    microsecond past it.
    """
    from kiro_crew.history_schema import transcript_sort_key

    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    key = slot_transcript_key(NAME)
    on_disk_before = state.conversation_log.read_messages_chained(key)
    assert len(on_disk_before) >= 2
    # A stamp from before every row already on disk: the shape of a row that
    # entered the window before another writer landed rows behind it.
    stale_ts = "2000-01-01T00:00:00+00:00"
    assert transcript_sort_key(stale_ts) < transcript_sort_key(on_disk_before[-1]["ts"])
    slot.messages = list(slot.messages)[:2]
    slot._pending_rewrite = True
    slot.append("assistant", "TAIL-stale-stamp")
    slot.messages[-1]["ts"] = stale_ts
    slot.drain()
    slot._dirty = True

    entered, release, archived = _park_save_inside_lock(monkeypatch)
    save = asyncio.create_task(
        save_slot_off_loop(
            state,
            slot,
            closed=False,
            best_effort=False,
            expected_history_key=slot_history_key(slot),
            rows_only=True,
        )
    )
    await _save_reached_park(entered, save)
    state._slots.pop(NAME)
    resume = asyncio.create_task(rehydrate_slot_from_history_async(state, NAME))
    await asyncio.sleep(0)
    assert _sole_claim(state).outcome == "overtaken"
    release.set()

    assert await save is False
    assert await resume is not None

    on_disk = state.conversation_log.read_messages_chained(key)
    assert [m.get("content") for m in on_disk][-1] == "TAIL-stale-stamp"
    row = on_disk[-1]
    assert row["ts"] != stale_ts, "the stale stamp must not be written as the row's order"
    assert transcript_sort_key(row["ts"]) > transcript_sort_key(
        on_disk[-2]["ts"]
    ), "the fallback's row must sort after the row it was appended behind"
    assert [m["content"] for m in sorted(on_disk, key=lambda m: transcript_sort_key(m["ts"]))] == [
        m["content"] for m in on_disk
    ], "ordering by ts must agree with the file order"


@pytest.mark.asyncio
async def test_resume_refuses_rather_than_reading_unsettled_history_on_timeout(
    tmp_path, monkeypatch
):
    """An expired ordering wait fails CLOSED: retryable error, not a stale hydrate.

    A wait that expires with the ordering still unsettled must not read anyway:
    the hydrated window would be missing the tail a refused save appends behind
    it, and a later truncating rewrite by the hydrated replacement deletes that
    tail silently. The resume raises the retryable lock-contention error the
    read layer already speaks, and succeeds normally once the ordering settles.
    """
    state, slot = _state_with_saved_transcript(tmp_path)
    await _persist_baseline(state, slot)
    # Collapse the wait deadline to "already expired" so the refusal is
    # observed without holding the suite for the real contention budget.
    monkeypatch.setattr(chat_persistence, "_FLOCK_ACQUIRE_TIMEOUT_S", -2.0)

    # A truncating save "in dispatch" that never settles within the deadline:
    # its open watch is exactly the unsettled ordering the barrier reports.
    basis = SlotRegistry.open_takeover_basis(state, NAME)
    try:
        state._slots.pop(NAME)
        with pytest.raises(chat_persistence.HistoryLockTimeout):
            await rehydrate_slot_from_history_async(state, NAME)
        assert NAME not in state._slots, "a refused resume must publish nothing"
    finally:
        SlotRegistry.close_takeover_basis(state, basis)

    # Settled: the same resume now hydrates normally.
    replacement = await rehydrate_slot_from_history_async(state, NAME)
    assert replacement is not None
    assert [m["content"] for m in replacement.messages] == [
        "first question",
        "first answer",
        "second question",
        "second answer",
    ]

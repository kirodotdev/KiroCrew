"""Dashboard slot and context-snapshot persistence coordination.

The dashboard facade owns every mutable field used here.  This component
deliberately retains no slot map, dirty flag, lock, or task reference: each
operation reads the current value from its owner, so direct access, test
replacement, and shutdown ordering all stay valid.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from kiro_crew.dashboard import slot_window_release
from kiro_crew.dashboard.ready_worker import unlisted as unlisted_ready_workers
from kiro_crew.dashboard.slot_registry import SlotRegistry, TakeoverBasis
from kiro_crew.history_locks import HistoryLockBusy, lock_no_wait

AtomicWriter = Callable[..., None]
JsonCodecProvider = Callable[[], Any]
# Keyword-accepting: the periodic writer passes ``expected_slot_name`` so the
# save's in-lock ownership guard can refuse a write whose slot was replaced, and
# ``takeover_basis`` so a truncating retry's ordering claim is anchored to the
# instant this pass vouched for the slot.
SlotSaver = Callable[..., Any]


def _current_shutdown_event() -> Any:
    """Resolve the process shutdown event when a flush loop actually starts."""
    from kiro_crew import shutdown_event

    return shutdown_event


def _current_slot_saver() -> SlotSaver:
    """Resolve the re-export patched by existing flush characterizations."""
    from kiro_crew.dashboard.chat import _save_slot_to_history

    return _save_slot_to_history


def persistent_tabs(owner: Any) -> list[tuple[str, Any]]:
    """The open tabs a restart brings back, as ``(slot key, slot)``. Any thread."""
    from kiro_crew.dashboard.crew_api_app_chats import door_grant

    slots = list(owner._slots.items())
    # After the copy: one that is made meanwhile is on record before its slot is there.
    ready = unlisted_ready_workers(owner)
    return [
        (name, slot)
        for name, slot in slots
        # Incognito, temporary, and future non-persistent modes must never
        # be resurrected by a later gateway process, except an app's own chat:
        # its memory setting governs what memory learns, not whether it stays.
        if (getattr(slot, "memory_mode", "persistent") == "persistent" or bool(door_grant(slot)))
        # A slot still under construction is not yet a session; leaving it
        # out of the restart-restore set means a crash mid-build does not
        # resurrect a half-hydrated slot. Its constructor adds it on the
        # normal flush once construction ends.
        and name not in getattr(owner, "_slots_under_construction", ())
        # An untaken ready worker is no tab yet: a restart does not reopen it. Nor one
        # that was closed, and so left the record, since the copy.
        and name not in ready and owner._slots.get(name) is slot
    ]


def _still_restoring(owner: Any) -> bool:
    """Whether a tab with no slot may still be open: the open-tab restore has not read every
    one (it runs, it was stopped, or its registry could not be read). Any thread."""
    return bool(owner.restoring_open_slots) or not getattr(owner, "open_slots_restored", False)


def _owes_first_stamp(log: Any, slot: Any) -> bool:
    """Whether an append found *slot*'s file over the size cap and no save has stamped it.

    Only a full save stamps the file, and a tab that is merely read never owes one, so
    its file would grow with every append. Taken once: the caller marks the rotation
    owed, which lasts until a save runs. A tab whose window is not loaded waits, since
    its save writes only metadata.
    """
    stems = getattr(log, "unstamped_tab_files", None)
    if not stems or not slot.loaded_messages():
        return False
    # circular import: state -> dashboard_persistence -> chat_utils_slots -> state
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    stem = log._path(slot_history_key(slot)).stem
    if stem not in stems:
        return False
    stems.discard(stem)
    return True


class DashboardPersistenceCoordinator:
    """Coordinate durable dashboard state while the facade owns its data."""

    def __init__(
        self,
        *,
        config_dir_provider: Callable[[], Path],
        atomic_write_provider: Callable[[], AtomicWriter],
        logger_provider: Callable[[], logging.Logger],
        json_codec_provider: JsonCodecProvider,
        wall_time_provider: Callable[[], float],
        slot_saver_provider: Callable[[], SlotSaver] = _current_slot_saver,
        shutdown_event_provider: Callable[[], Any] = _current_shutdown_event,
    ) -> None:
        self._config_dir_provider = config_dir_provider
        self._atomic_write_provider = atomic_write_provider
        self._logger_provider = logger_provider
        self._json_codec_provider = json_codec_provider
        self._wall_time_provider = wall_time_provider
        self._slot_saver_provider = slot_saver_provider
        self._shutdown_event_provider = shutdown_event_provider
        # The open-tab key SET this coordinator last wrote, with the path it wrote
        # it to. The open-tab write now fsyncs the file and its directory, which is
        # far from free on a 5s cadence -- and almost every one of those writes is
        # byte-identical to the file already there, because the set only changes when
        # a tab is opened, closed or restored. Remembering what landed is what keeps
        # the durable write rare instead of periodic.
        #
        # Keyed on the path as well as the set: a test (or a home switch) can repoint
        # ``config_dir`` under a live coordinator, where an unchanged set must not
        # suppress the first write to the NEW file.
        self._open_slots_written: (
            tuple[Path, frozenset[str], str, tuple[str, ...], tuple[tuple[str, str], ...]] | None
        ) = None
        # Guards the whole sample-compare-rotate-write-publish sequence above. A
        # plain Lock rather than an RLock: nothing inside that sequence re-enters it,
        # and an RLock would quietly permit a future caller that does.
        self._open_slots_lock = threading.Lock()

    @staticmethod
    def _owner_method(
        owner: Any,
        name: str,
        fallback: Callable[..., Any],
    ) -> Callable[..., Any]:
        """Resolve an instance-replaceable facade method for this call."""
        try:
            return getattr(owner, name)
        except AttributeError:
            return partial(fallback, owner)

    def start_flush_loop(self, owner: Any) -> None:
        """Start the five-second dirty-state flush loop once."""
        if owner._flush_task is None:
            flush_loop = self._owner_method(owner, "_flush_loop", self._flush_loop)
            owner._flush_task = asyncio.ensure_future(flush_loop())

    async def _flush_loop(self, owner: Any) -> None:
        """Periodically save dirty slots so a crash loses at most one interval."""
        from kiro_crew.edition_locks import runtime_fabric_on

        shutdown_event = self._shutdown_event_provider()
        last_release = time.monotonic()
        while not shutdown_event.is_set():
            try:
                if runtime_fabric_on():
                    from kiro_crew.poll_clock_fabric import next_look  # noqa: PLC0415 -- on only

                    secs = next_look(owner._FLUSH_INTERVAL)
                    await asyncio.wait_for(shutdown_event.wait(), timeout=secs)
                    return
                await asyncio.wait_for(shutdown_event.wait(), timeout=owner._FLUSH_INTERVAL)
                return
            except asyncio.TimeoutError:
                pass
            # Resolve after every timeout. Tests and callers replace this facade
            # seam while a long-lived loop is already running.
            flush_dirty = self._owner_method(owner, "_flush_dirty_slots", self._flush_dirty_slots)
            await asyncio.get_running_loop().run_in_executor(None, flush_dirty)
            # circular import: state -> dashboard_persistence -> chat_utils -> state
            from kiro_crew.dashboard.chat_utils import apply_pending_slot_memory_mode

            for slot in list(owner._slots.values()):
                apply_pending_slot_memory_mode(owner, slot)
            # After the flush, so a window it just saved can be released now.
            if time.monotonic() - last_release >= slot_window_release.RELEASE_INTERVAL_SECS:
                last_release = time.monotonic()
                try:
                    slot_window_release.release_idle_windows(owner, now=time.time())
                except Exception:
                    self._logger_provider().warning(
                        "Releasing idle chat windows failed", exc_info=True
                    )

    def flush_slot_now(
        self, owner: Any, slot: Any, takeover_basis: TakeoverBasis | None = None
    ) -> bool:
        """Write one dirty slot and clear only the generation that was saved.

        Returns True only when the window is on disk or this writer owed nothing;
        False when the write raised, was refused, or was put off (a guarded save in
        flight, a close in progress), so the window is not yet durable here.

        ``takeover_basis`` is the slot key's open takeover watch, opened and
        closed by the caller around this call (``_flush_dirty_slots`` opens it
        while it can still vouch the slot came out of the live table). A
        truncating retry (``_pending_rewrite``) carries it into the save's
        publication-ordering claim, so a same-key takeover landing between
        that instant and the claim registration still refuses the write.
        ``None`` means the caller anchored to no earlier instant and the claim
        observes takeovers from its registration on.
        """
        # Endpoint metadata is applied to the live slot before its guarded
        # history write.  Do not let this unpinned periodic writer make that
        # provisional value durable while the guarded writer is still waiting.
        if getattr(slot, "_metadata_persist_inflight", 0):
            return False
        # Nor while the slot's NAME is being retracted. A fenced slot is still
        # the occupant of its name until the pop, so this 5-second pass still
        # visits it, and this write carries no ``expected_slot_name`` -- so the
        # in-lock recreate-won guard is skipped and the retraction's wait, which
        # only drains REGISTERED guarded writes, cannot see it either. A tick
        # landing between the fence and the pop would then overwrite whatever
        # adopts the name next. ``_dirty`` is deliberately left armed: the next
        # pass writes it if the close is abandoned, and a close that completes
        # persists the window itself through its own archival save.
        if getattr(slot, "is_closing", False):
            return False
        if not owner.conversation_log:
            return True
        # A queued user prompt is persisted by the metadata line, not by a row,
        # so an enqueue does not make the transcript dirty. Save on either
        # signal: ``_dirty`` for the window, queue drift for the queue. A clean slot
        # whose file is due for rotation is saved too, once its turn has ended.
        if _owes_first_stamp(owner.conversation_log, slot):
            slot._rotation_owed = True
        rotation_due = (
            getattr(slot, "_rotation_owed", False)
            and time.monotonic() >= getattr(slot, "_rotation_retry_at", 0.0)
            and not (slot.running or slot.linked_turn_running)
        )
        if (
            not slot._dirty
            and not getattr(slot, "queue_persist_pending", False)
            and not rotation_due
        ):
            return True
        # A message-less slot has no window to write, but it can still owe a
        # metadata edit: a newborn from ``session_create`` has a birth line, and
        # a sidebar color, title or similar edit made before its first message
        # only marks it dirty. The forced save takes the empty-window merge for
        # it, which writes into an existing line only, so a plain empty tab
        # still gets no file. Queue drift alone (an enqueue or a cancel) is saved
        # too. A line-less tab writes nothing, and the merge credits the queue
        # witness for it, so the drift does not re-run the save on every tick.
        # The window as held in memory: a restored row whose window is still
        # pending is message-less here too, and reading ``messages`` would load
        # its whole transcript in this thread for a metadata-only save.
        loaded = getattr(slot, "loaded_messages", None)
        force = not (loaded() if callable(loaded) else slot.messages)
        save_slot_to_history = self._slot_saver_provider()

        # Keep the dirty bit true for the whole save. chat_fork treats it as
        # "unpersisted state exists", and the history writer's resumed-slot
        # guard also reads it during the write. A generation comparison avoids
        # erasing a new dirty mark set concurrently by the event loop.
        generation = slot._dirty_gen
        try:
            # The fence read above happens on this executor thread while the
            # retraction runs on the loop, and the write does not reach the
            # transcript lock until after the snapshot, routing and retention
            # stretch -- so the fence is necessary but cannot be sufficient, in
            # exactly the shape of the defect this ordering exists to close:
            # event-loop state read from a worker thread decides a commit that is
            # still ahead. ``expected_slot_name`` closes it at the only place that
            # can decide, INSIDE the lock with no await before the write: the save
            # refuses when the map holds a different slot under this name. That
            # matters here more than elsewhere, because a periodic save is a full
            # metadata rebuild -- it does not request the ``rows_only`` deferral
            # that keeps another holder's folder, title and tag.
            if force:
                slot._rotation_owed = False  # No window here, so no prefix to move.
                saved = save_slot_to_history(
                    owner,
                    slot,
                    expected_slot_name=slot.key,
                    force=True,
                    refuse_stale_empty_merge=True,
                    takeover_basis=takeover_basis,
                )
            else:
                saved = save_slot_to_history(
                    owner, slot, expected_slot_name=slot.key, takeover_basis=takeover_basis
                )
        except HistoryLockBusy:
            # Another holder has the chat right now (the periodic pass does not
            # wait, see ``_flush_dirty_slots``); still owed to the next pass.
            self._logger_provider().debug("Flush skipped for slot %s: transcript busy", slot.key)
            return False
        except Exception:
            # A failed write remains owed to the next periodic pass.
            self._logger_provider().warning("Flush failed for slot %s", slot.key, exc_info=True)
            return False
        if slot._dirty_gen == generation:
            slot._dirty = False
        # A refused save wrote nothing; a caller that needs the window on disk
        # re-marks the slot and tries again.
        return saved is not False

    def _flush_dirty_slots(self, owner: Any) -> None:
        """Persist dirty transcripts, open tabs, then context snapshots."""
        if not owner.conversation_log:
            return
        from kiro_crew.dashboard import late_results  # circular: reads through state

        for slot in list(owner._slots.values()):
            # Skip a slot still under construction: its transcript is
            # mid-hydration and its constructor persists it at its own tail
            # (import saves after joining Layer B). A background flush landing
            # here would write a half-built transcript and, worse, could win the
            # race against the constructor's own save. The slot stays registered
            # for resume dedup; it is simply not persisted by anyone but its
            # constructor until construction ends.
            if slot.key in getattr(owner, "_slots_under_construction", ()):
                continue
            # The takeover watch opens HERE, while this pass can still vouch
            # that ``slot`` came out of the live table: the per-slot saves
            # below take real disk time each, so a same-key close-and-recreate
            # can replace a later slot long before its turn comes. The re-read
            # below is the vouch itself, checked AFTER the open: a takeover
            # before the open changes the occupant (skip), one after it moves
            # the watch count past the basis (a truncating retry's claim is
            # born overtaken), so no arrival instant lands the popped slot's
            # window on the replacement's transcript. A skipped slot is not
            # flushed by anyone again — the close flow that popped it owns its
            # tail, exactly as it does for every slot it pops.
            basis = SlotRegistry.open_takeover_basis(owner, slot.key)
            try:
                if owner._slots.get(slot.key) is not slot:
                    self._logger_provider().debug(
                        "Flush skipped for slot %s: the key changed owner after this "
                        "pass snapshotted the slot table",
                        slot.key,
                    )
                    continue
                flush_slot_now = self._owner_method(owner, "flush_slot_now", self.flush_slot_now)
                # No wait on a busy transcript: a chat another holder keeps
                # busy is skipped, still dirty, for the pass 5 s later, rather
                # than holding up every chat after it for the acquire bound.
                # And a tool's result may wait for a row to be saved on.
                with lock_no_wait(), late_results.may_wait():
                    flush_slot_now(slot, takeover_basis=basis)
            finally:
                SlotRegistry.close_takeover_basis(owner, basis)

        # Preserve the original ordering. Open tabs are the authoritative set
        # used to prune context snapshots, and both disk writes stay off-loop.
        persist_open_slots = self._owner_method(
            owner, "_persist_open_slots", self._persist_open_slots
        )
        persist_open_slots()
        # The same tabs' last rows, for a page opened before the next start has
        # rebuilt them.
        from kiro_crew.dashboard import short_list

        short_list.save(owner)
        persist_context_snapshots = self._owner_method(
            owner,
            "_persist_context_snapshots",
            self._persist_context_snapshots,
        )
        persist_context_snapshots()
        # Which chats hold an approval mode, so a crash still ends in the restart
        # notice. Off the loop with the writes above.
        from kiro_crew.dashboard import chat_trust_restart

        chat_trust_restart.record(owner)

    def _read_persisted_open_slots(self, path: Path) -> tuple[list[str], dict[str, str]] | None:
        """Return the keys and transcript map already on disk, from one read.

        ``None`` means the live generation exists but could not be read this instant.
        The caller must skip its write: treating an unreadable seed or transcript map
        as empty would shrink an intact registry. Damage and absence fall back to the
        previous generation through the same reader the restore uses.
        """
        from kiro_crew.dashboard.slot_persistence.restore_inputs import (
            read_open_slot_snapshot,
        )

        keys, transcripts, known = read_open_slot_snapshot(path.parent)
        if not known:
            self._logger_provider().debug("open_slots.json unreadable; skipping pre-restore write")
            return None
        return [key for key in keys if isinstance(key, str)], transcripts

    def _rotate_open_slots_generation(self, path: Path) -> None:
        """Keep the generation currently on disk as ``open_slots.json.prev``.

        Only a USABLE generation is kept: the aside is the answer the restore falls
        back to, so copying a zero-length or truncated file over it would overwrite
        the last good open-tab set with the damage this whole mechanism exists to
        survive. A file that holds no answer is left where it is and the aside keeps
        whatever older set it already held.

        Best effort by construction. The caller's own write is what matters, and a
        rotation that could not be made is a lost fallback rather than a lost tab.
        """
        from kiro_crew.dashboard.slot_persistence.restore_inputs import (
            OPEN_SLOTS_PREV_FILE,
            open_slot_keys_usable,
        )

        try:
            # ONE read, screened and then copied. Reading twice -- once to judge the
            # generation, once to copy it -- could judge one generation and copy the
            # next, which is how an aside ends up holding bytes nothing screened.
            #
            # A read that fails here leaves the aside alone, which is the safe side:
            # the aside keeps whatever older set it held, and the caller's own write
            # still lands.
            text = path.read_text(encoding="utf-8")
            if not open_slot_keys_usable(text):
                return
            self._atomic_write_provider()(
                path.with_name(OPEN_SLOTS_PREV_FILE),
                text,
                mode=0o600,
                fsync=True,
            )
        except Exception:
            self._logger_provider().debug(
                "Failed to keep the previous open_slots.json generation", exc_info=True
            )

    def _persist_open_slots(self, owner: Any) -> None:
        """Atomically snapshot the current persistent open-slot keys.

        SERIALIZED end to end: sampling the live keys, comparing them against what
        this coordinator last wrote, rotating the aside, writing, fsyncing the
        directory and publishing the new cache value are one critical section.

        ``atomic_write`` makes each write atomic against a READER, which says nothing
        about two writers. Both callers run off the event loop -- the periodic flush
        on its executor and the pre-restart save on its own thread -- so they really
        do interleave, and unserialized the interleaving corrupts the CACHE rather
        than the file: the writer that sampled ``[A, B]`` can publish that as "what
        is on disk" after the writer that sampled ``[A]`` has already landed. Every
        later flush then compares against ``[A, B]``, matches, and skips the write
        that would have repaired the file, so B is gone at the next boot -- a lost
        tab from a cache line, with the file itself never corrupt at any instant.
        """
        with self._open_slots_lock:
            self._persist_open_slots_locked(owner)

    def _persist_open_slots_locked(self, owner: Any) -> None:
        """The body of :meth:`_persist_open_slots`, with its lock already held."""
        try:
            path = self._config_dir_provider() / "open_slots.json"
            # Until the startup restore has read the last tab, ``_slots`` is not the
            # open-tab set: it is empty, or holds the tabs built so far and those
            # opened since the listener bound. Pruning the file down to it would drop
            # every tab still to come, so the NEXT restart would place them in "older
            # sessions". So the write MERGES: the keys on disk stay, and a tab opened
            # meanwhile joins them, whatever ends this process. Asked BEFORE the live
            # keys are sampled: a restore that ends in between must not have a sample
            # taken half-way through it written as the whole set.
            merging = _still_restoring(owner)
            # In order, each once. A transient read failure during restore must not
            # let a live-slot snapshot erase the unread key, so those stay in too.
            keys = list(
                dict.fromkeys(
                    [
                        *(name for name, _slot in persistent_tabs(owner)),
                        *tuple(getattr(owner, "unrestored_slot_keys", ())),
                    ]
                )
            )
            persisted_transcripts: dict[str, str] | None = None
            if merging:
                seed = self._read_persisted_open_slots(path)
                if seed is None:
                    # The seed exists but could not be read this instant (a
                    # transient failure such as a Windows sharing violation).
                    # Merging an empty read would shrink the file and lose the
                    # tabs the seed holds, so skip the whole write and let the
                    # next flush retry against the intact on-disk seed.
                    self._logger_provider().debug(
                        "open_slots snapshot skipped: pre-restore seed unreadable"
                    )
                    return
                seed_keys, persisted_transcripts = seed
                keys = list(dict.fromkeys([*keys, *seed_keys]))
            transcripts = self._open_slot_transcripts(
                owner, keys, path, persisted_transcripts=persisted_transcripts
            )
            if transcripts is None:
                self._logger_provider().debug(
                    "open_slots snapshot skipped: transcript map unreadable"
                )
                return
            # Nothing to make durable when the set is the one already on disk, and
            # the flush asks this question every 5s for the life of the process. The
            # SET is what the file records -- order carries no meaning to any reader
            # of it -- so a reordered ``_slots`` is not a change. ``ts`` moves on
            # every write and is deliberately not part of the comparison: rewriting
            # the file to advance a timestamp nothing reads would make the skip
            # unreachable.
            written = frozenset(keys)
            # The focus and visible keys order the next restore. They are part of the
            # comparison so a focus change alone reaches the disk.
            focus = str(getattr(owner, "last_focused_slot", "") or "")
            visible = [str(k) for k in getattr(owner, "last_visible_slots", ())]
            if not focus:
                # No dashboard has reported a focus in this process (a flush before the
                # restore, an unattended gateway, the shutdown flush): the saved focus
                # stays until a live report replaces it.
                from kiro_crew.dashboard.slot_persistence.restore_inputs import (
                    read_open_slot_focus,
                )

                focus, visible = read_open_slot_focus(path.parent)
            marker = (path, written, focus, tuple(visible), tuple(sorted(transcripts.items())))
            if self._open_slots_written == marker and path.exists():
                return
            # The generation about to be replaced becomes the fallback, BEFORE the
            # replacement starts. Ordered this way because the window the fallback
            # covers is the replacement itself.
            self._rotate_open_slots_generation(path)
            payload = self._json_codec_provider().dumps(
                {
                    "keys": keys,
                    "ts": self._wall_time_provider(),
                    "focus": focus,
                    "visible": visible,
                    "transcripts": transcripts,
                }
            )
            # The canonical writer uses a unique temporary file, which avoids
            # collisions between the periodic and shutdown flush threads.
            #
            # ``fsync=True`` plus the directory fsync below is what makes the open-tab
            # registry survive an unclean reboot. ``atomic_write`` is atomic against a
            # CONCURRENT READER -- the rename publishes the whole file or none of it --
            # which is a different property from surviving a power loss: without the
            # file fsync the data blocks may not have reached the disk when the rename
            # does, and without the directory fsync the rename itself may not have. A
            # filesystem that commits metadata ahead of data then brings the file back
            # present and zero-length, which reads as "no tab was open" and prunes the
            # user's whole working set on the next flush.
            self._atomic_write_provider()(path, payload, mode=0o600, fsync=True)
            self._fsync_dir(path.parent)
            self._open_slots_written = marker
        except Exception:
            # Including a failed write: what landed is unknown, so forget what this
            # coordinator believes is on disk rather than letting the skip above
            # suppress the retry.
            self._open_slots_written = None
            self._logger_provider().debug("Failed to persist open_slots.json", exc_info=True)

    def _open_slot_transcripts(
        self,
        owner: Any,
        keys: list[str],
        path: Path,
        *,
        persisted_transcripts: dict[str, str] | None = None,
    ) -> dict[str, str] | None:
        """The transcript key of each Task Runner result tab among *keys*.

        Live tabs supply their own link. A carried tab uses the mapping read with
        the persisted keys. If this steady-state write has no seed read yet, it reads
        both together now; an unreadable snapshot returns ``None`` so the caller
        preserves the intact registry instead of clearing the mapping.
        """
        from kiro_crew.dashboard.slot_ownership import TASK_REVIEW_SLOT_PREFIX, task_review_own_key
        from kiro_crew.dashboard.slot_persistence.restore_inputs import (
            read_open_slot_snapshot,
        )

        found: dict[str, str] = {}
        carried = persisted_transcripts
        for name in keys:
            if not name.startswith(TASK_REVIEW_SLOT_PREFIX):
                continue
            slot = owner._slots.get(name)
            if slot is not None:
                linked = str(getattr(slot, "linked_session_key", "") or "")
                key = task_review_own_key(name, linked)
            else:
                if carried is None:
                    _keys, carried, known = read_open_slot_snapshot(path.parent)
                    if not known:
                        return None
                key = carried.get(name, "")
            if key:
                found[name] = key
        return found

    def _fsync_dir(self, directory: Path) -> None:
        """Commit *directory*'s own entries, so the rename that published the file lasts.

        Raising, not ``best_effort``. The helper is already quiet exactly where a
        directory sync cannot be EXPRESSED -- Windows has no directory descriptor,
        and a filesystem that rejects the call reports it through the errno set the
        helper screens -- so what ``best_effort`` would additionally swallow is an
        ``EIO``: the device declining the write. This caller's next statement
        publishes ``_open_slots_written``, which makes every later flush skip the
        write while the set is unchanged, so a swallowed ``EIO`` would suppress the
        retry of the one write it just failed to make durable. Raised, it lands in
        the caller's ``except``, which forgets the cache and leaves the write
        retryable. ``best_effort`` is for a caller past its point of no return; this
        one is one statement short of it.
        """
        from kiro_crew.atomic_write import fsync_dir

        fsync_dir(directory)

    def broadcast_context_usage(
        self,
        owner: Any,
        slot_key: str,
        payload: dict,
    ) -> None:
        """Broadcast one context reading and record its durable snapshot.

        The snapshot carries ``at``, the wall-clock time this reading was first
        recorded. An unchanged reading keeps its first ``at``: context grows with every
        request, so a repeat measures no new one. The context cap reads it as the end
        of the chat's last turn once the session that took the reading is gone.
        """
        owner.broadcast_ws("context_usage", payload)
        slot = owner.get_slot(slot_key)
        if slot is None:
            return

        # WebSocket broadcast is invisible to SSE-only consumers. Feed the
        # identical payload to the slot queue as a wire-only frame before any
        # persistence eligibility checks.
        try:
            encoded = self._json_codec_provider().dumps(payload)
            slot.push_wire_frame("context_usage", encoded)
        except (TypeError, ValueError):
            pass

        if getattr(slot, "memory_mode", "persistent") != "persistent":
            return
        pct = payload.get("pct")
        if not isinstance(pct, (int, float)) or isinstance(pct, bool):
            return
        snapshot: dict[str, Any] = {"pct": pct, "model": slot.model}
        window = payload.get("window_tokens") or 0
        if window:
            snapshot["window_tokens"] = window
            snapshot["used_tokens"] = payload.get("used_tokens", 0)
        with owner._context_snapshots_lock:
            previous = owner._context_snapshots.get(slot_key)
            if (
                isinstance(previous, dict)
                and {key: value for key, value in previous.items() if key != "at"} == snapshot
            ):
                return
            snapshot["at"] = self._wall_time_provider()
            owner._context_snapshots[slot_key] = snapshot
            owner._context_snapshots_dirty = True

    def ensure_context_snapshots_loaded(self, owner: Any) -> bool:
        """Merge earlier-process snapshots into memory without overwriting live data.

        Returns ``True`` once the disk copy is merged (or was merged earlier).
        Returns ``False`` when the file exists but could not be READ this
        instant (an ``OSError`` such as a Windows sharing violation): its
        content is unknown and may be intact, so the loaded flag stays unset
        and the next call retries. Latching an empty map here would let the
        next flush replace the file with only the live readings and destroy
        every other tab's saved reading. Content that was read but does not
        parse (undecodable bytes, truncated or non-object JSON) holds nothing
        recoverable, so it is treated as empty and latched, and the next write
        repairs the file.
        """
        with owner._context_snapshots_lock:
            if owner._context_snapshots_loaded:
                return True
        try:
            text = (self._config_dir_provider() / "context_snapshots.json").read_text(
                encoding="utf-8"
            )
        except FileNotFoundError:
            text = None
        except UnicodeDecodeError:
            # Read, but not text: damage, like content that does not parse, so it
            # is merged as empty below and the next write repairs the file. Caught
            # by name because it is a ``ValueError`` the OSError clause cannot see,
            # and a raise here ends the periodic flush loop.
            self._logger_provider().debug(
                "context_snapshots.json is not valid text; starting empty",
                exc_info=True,
            )
            text = "{}"
        except OSError:
            self._logger_provider().debug(
                "context_snapshots.json unreadable; not latching, will retry",
                exc_info=True,
            )
            return False
        raw: Any = {}
        if text is not None:
            try:
                raw = self._json_codec_provider().loads(text)
            except Exception:
                self._logger_provider().debug(
                    "context_snapshots.json corrupt; starting empty",
                    exc_info=True,
                )
                raw = {}
        if not isinstance(raw, dict):
            raw = {}
        with owner._context_snapshots_lock:
            if owner._context_snapshots_loaded:
                return True
            for key, value in raw.items():
                if isinstance(key, str) and isinstance(value, dict):
                    owner._context_snapshots.setdefault(key, value)
            # Publish the loaded flag only after the merge, under the same lock.
            owner._context_snapshots_loaded = True
        return True

    @staticmethod
    def context_snapshot_for(owner: Any, slot_key: str) -> dict | None:
        """Return a detached copy of a slot's recorded context reading."""
        with owner._context_snapshots_lock:
            snapshot = owner._context_snapshots.get(slot_key)
            return dict(snapshot) if isinstance(snapshot, dict) else None

    def _persist_context_snapshots(self, owner: Any) -> None:
        """Prune and atomically write the current context-snapshot map."""
        # As in _persist_open_slots: until the restore has read the last tab, pruning
        # to ``set(owner._slots)`` would delete the reading of every tab still to come.
        # ``ensure_loaded()`` below folds the disk snapshots into memory, so the write
        # is then the union of disk and live readings.
        prune = not _still_restoring(owner)
        with owner._context_snapshots_lock:
            if not owner._context_snapshots_dirty:
                return

        # Disk is merged before pruning so a new reading cannot overwrite
        # still-live readings left by an earlier process.
        ensure_loaded = self._owner_method(
            owner,
            "ensure_context_snapshots_loaded",
            self.ensure_context_snapshots_loaded,
        )
        if ensure_loaded() is False:
            # The file exists but could not be read this instant, so its
            # readings are not in memory. Writing now would replace them with
            # only the live readings: before restore that is every tab the
            # restore has yet to rebuild, after restore every open tab with no
            # fresh reading in this process. Skip the write and keep the map
            # dirty; the next flush retries the read against the intact file.
            # Same rule as the pre-restore open_slots.json seed read.
            self._logger_provider().debug(
                "context snapshot flush skipped: existing snapshots unreadable"
            )
            return

        # Serialize complete flushes. The data lock intentionally excludes IO,
        # but the flush lock prevents an older stalled write from landing after
        # a newer one and rolling the file back.
        with owner._context_snapshots_flush_lock:
            try:
                with owner._context_snapshots_lock:
                    owner._context_snapshots_dirty = False
                    if prune:
                        # A tab the restore could not read is still open.
                        live_keys = {*owner._slots, *getattr(owner, "unrestored_slot_keys", ())}
                        for key in [
                            key for key in owner._context_snapshots if key not in live_keys
                        ]:
                            del owner._context_snapshots[key]
                    payload = self._json_codec_provider().dumps(owner._context_snapshots)
                self._atomic_write_provider()(
                    self._config_dir_provider() / "context_snapshots.json",
                    payload,
                    mode=0o600,
                )
            except Exception:
                self._logger_provider().debug(
                    "Failed to persist context_snapshots.json", exc_info=True
                )
                with owner._context_snapshots_lock:
                    owner._context_snapshots_dirty = True

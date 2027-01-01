"""Continuation behavior for the SubagentManager facade."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Callable

from .. import subagent_persistence as persistence
from ._component import ManagerComponent
from .pid_record import is_recorded_process

#: How long an async continuation waits for a finished run's shared KAS session
#: to leave the parent's process before answering ``conversation_busy``: the
#: run's turn cancel and its ``session/close`` are each bounded at 5 s.
_SHARED_CLOSE_WAIT_SECS = 15.0

#: How long it waits for the boot sweep to judge the orphans' processes before the same answer.
_ORPHANS_JUDGED_WAIT_SECS = 15.0

#: Where a pid's start time is read (``is_recorded_process``); absent, no
#: recorded pid can be told apart from a later process that reused it.
_PROC_ROOT = Path("/proc")


def _run_silent(original, recorded) -> bool:
    """The run's resolved completion-notification opt-out, live else recorded.

    The live record wins whole, as for ``backend`` and ``depth``: a run still
    in memory carries the flag admission resolved; a run absent from the
    manager's map answers from the ``silent`` its durable row recorded.
    """
    if original is not None:
        return bool(getattr(original, "silent", False))
    return isinstance(recorded, dict) and recorded.get("silent") is True


def _run_require(original, recorded) -> tuple[str, ...]:
    """The harness guarantees the run requires, live else recorded; ``()`` for none.

    The live record wins whole, as for ``backend``. A recorded value that is not a
    list of strings is kept as written, so the cold-start check refuses it
    (``unknown_requirement``) rather than continuing the run unchecked.
    """
    if original is not None:
        return tuple(getattr(original, "require", ()) or ())
    raw = recorded.get("require") if isinstance(recorded, dict) else None
    if raw is None:
        return ()
    if isinstance(raw, list):
        return tuple(r if isinstance(r, str) else repr(r) for r in raw)
    return (repr(raw),)


def _not_running(agent_id: str) -> str:
    """The refusal of a steer or follow-up on a finished run, naming the call that works.

    The ``not_running:`` prefix is the contract: the steer route answers 409 with
    ``code: not_running`` when the detail starts with it.
    """
    return (
        f"not_running: run {agent_id} has finished; to give it more work call "
        f'spawn_continue(conversation="{agent_id}", task=<your message>)'
    )


class QueuedFollowUp(str):
    """A follow-up message waiting for its run to end, with whether who asked for it follows
    the chat's mode (``deny_override.SPAWN_FOLLOWS_CHAT_MODE`` as the steer route set it).

    Carried by the message itself, so no slice, clear or join of the queue can hand one
    asker's answer to another's message. A plain ``str`` in the queue follows no mode.
    """

    follows_chat_mode: bool = False
    #: Whether it follows the chat's approve-for-me too (``deny_override.SPAWN_APPROVE_FOR_ME``).
    #: ``None``: as the run it was written to does when this is sent.
    approve_for_me: bool | None = False
    #: The teammates whose words the asker's turn ran (``deny_override.SPAWN_SENDERS``).
    senders: tuple[str, ...] = ()
    #: Where the live card of the run that carries it out stands: the row it was asked at.
    live_place: "list[str] | None" = None

    @classmethod
    def asked_now(cls, message: str) -> QueuedFollowUp:
        from kiro_crew.dashboard import deny_override

        queued = cls(message)
        queued.follows_chat_mode = deny_override.SPAWN_FOLLOWS_CHAT_MODE.get()
        queued.approve_for_me = deny_override.SPAWN_APPROVE_FOR_ME.get()
        queued.senders = deny_override.SPAWN_SENDERS.get()
        return queued


if TYPE_CHECKING:
    from ..subagent import (
        _CONVERSATION_TTL_SECS,
        _STEER_STARTUP_POLL_SECS,
        _STEER_STARTUP_WAIT_SECS,
        CONTEXT_GROUP_LESSONS,
        CONTEXT_GROUP_MEMORY,
        CONTEXT_GROUP_PROJECT,
        PROVIDER_LABEL_DEFAULT,
        Any,
        SubagentInfo,
        _redact,
        _subagents_dir,
        agent_dir_for_display,
        asyncio,
        logger,
        read_state,
        sel,
        time,
        update_state,
    )


class ContinuationCoordinator(ManagerComponent):
    """Own continuation transitions while state remains facade-owned."""

    _persistence = persistence
    __slots__ = ()

    def _record_crew_log_steer(self, info: SubagentInfo, mode: str) -> None:
        """Record a correction sent into *info*'s run, in the PARENT's crew log.

        Called only where the steer SUCCEEDED -- after the provider accepted an
        interrupt, or after a follow-up was queued and its watcher armed. A refused
        steer sent nothing and is not a fact about the run.

        ``mode`` separates the two, because they are different events: an interrupt
        lands inside the running turn, a follow-up is delivered as a continuation
        after it ends.

        The parent is read from the origin pinned at the dispatch rather than
        resolved again -- the parent has almost certainly moved on to another turn,
        and this entry belongs to the session, not to whatever it is doing now. An
        unrecorded dispatch yields an empty session id and the emitter writes
        nothing, so a steer cannot appear without the spawn that preceded it.

        Every name is imported inside the body: this method does not end in
        ``_impl``, so it keeps this module's globals, where the facade's imports
        exist only under ``TYPE_CHECKING``.
        """
        from kiro_crew.crew_log import emit as crew_log_emit
        from kiro_crew.subagent import logger as _logger

        try:
            if not crew_log_emit.enabled():
                return
            sid, _asking_turn = crew_log_emit.child_origin(info.id)
            if not sid:
                return
            crew_log_emit.on_subagent_steered(sid, agent_id=info.id, mode=mode)
        except Exception:
            _logger.debug("crew log: recording a subagent steer failed", exc_info=True)

    def _pin_followup_crew_log_origin(self, info: SubagentInfo) -> None:
        """Remember which parent turn asked for *info*'s queued follow-up.

        A follow-up is DISPATCHED by the watcher, after the run it continues has
        finished. By then the parent's turn has ended and it may well be running a
        different one, so the dispatch site cannot read the asking turn -- reading
        it there would file the continuation under a turn that did not ask for it.
        This site can: ``spawn_steer`` arrives as a tool call inside the asking
        turn, so the ordinal is live right here.

        Carried on the record rather than in the emitter's origin map because the
        continuation is a DIFFERENT child with an id that does not exist yet; the
        watcher reads it back off ``info`` and hands it to the dispatch, the same
        way ``_preassigned_id`` and the context triple already ride that call.

        Best-effort: an absent pin makes the continuation's dispatch record nothing,
        which is the honest outcome rather than a guessed turn.
        """
        from kiro_crew.crew_log import emit as crew_log_emit
        from kiro_crew.crew_log.resolve import unit_for_session_key
        from kiro_crew.subagent import logger as _logger

        try:
            if not crew_log_emit.enabled():
                return
            sid = unit_for_session_key(self._manager._sessions, info.parent_session_key)
            if not sid:
                return
            setattr(info, "_crew_log_followup_asked", (sid, *crew_log_emit.asking_turn(sid)))
        except Exception:
            _logger.debug("crew log: pinning a follow-up origin failed", exc_info=True)

    def _conversation_busy_impl(self, conv_key: str) -> SubagentInfo | None:
        """Return the live or QUEUED run on *conv_key*, or None.

        Queued members matter: a continuation waiting
        in the spawn queue is not in ``_agents`` yet — missing it would let
        ``spawn_release`` delete the session files it needs (the accepted run
        would then die with ``resume_failed``), or let a second continue race
        the same conversation.

        A FINISHED run also holds its conversation while its id is a key of
        ``_abandoned_state_writers``: a worker of that run (a drain that expired,
        or the final cap of a run already ``done``) is still live, and its stale
        whole-file rewrite would roll back the ``keep`` that this gate's two
        callers write on the loop. Holding defers those writes past the worker
        instead of letting it undo them. That record lives on the manager rather
        than on the run, because ``evict_completed_agents`` prunes completed runs
        out of ``_agents`` and an eviction must not release the hold; each
        worker's own done-callback removes that worker, and the id goes with the
        run's LAST live worker, so the hold lasts exactly as long as the danger.

        A FINISHED run whose teardown could not confirm its process stopped
        (``SubagentInfo.process_stop_unconfirmed``) holds its conversation too: a
        continuation would start a second process on it. shortcut: the hold ends
        when the run is evicted from ``_agents``; record it on the manager like
        ``_abandoned_state_writers`` if evictions are seen releasing a live process.
        """
        for a in self._manager._agents.values():
            if (
                (a.conversation_key or f"subagent:{a.id}") == conv_key
                or (a.done and f"subagent:{a.id}" == conv_key)
            ) and (not a.done or self._shared_close_pending(a) or a.process_stop_unconfirmed):
                return a
        for p in self._manager._queue:
            # UNSTARTED entries only, the class every other ``_queue`` scan
            # separates out (the pump's grant loop, the refill census, the
            # eviction, the child reserve). A ``_resume_id`` entry is a RESIDENT
            # run asking for the lane slot it yielded: it carries no
            # ``conversation_key``, so the synthetic key below is its RUN id --
            # which IS the conversation id of a first-generation continuable
            # run. A live parked run is answered by the ``_agents`` loop above,
            # so what this skips is a leftover entry whose run has ENDED: only
            # ``_withdraw_resume``'s give-up arm drops one, and the queued-stop
            # path deliberately leaves it alone rather than publishing a "never
            # started" terminal over a live run. Counting it here answers "run X
            # is in flight — use spawn_steer" (which then says ``not_running``)
            # for as long as the pool stays full, because the pump returns above
            # its resume loop with no free slot -- and it also refuses
            # ``release_conversation`` and makes the TTL sweep keep refreshing a
            # conversation nothing holds.
            if p.get("_resume_id"):
                continue
            pkey = str(p.get("conversation_key") or "") or (
                f"subagent:{p.get('_preassigned_id', '')}"
            )
            if pkey == conv_key:
                return SubagentInfo(
                    id=str(p.get("_preassigned_id") or "queued"),
                    task="",
                    queued=True,
                )
        # Checked last: a live or queued run gives the caller a better message.
        # Same synthetic-marker shape as the queued branch above — the run may
        # already have been evicted from _agents, which is exactly why this record
        # is not kept there.
        if conv_key.startswith("subagent:"):
            held = conv_key[len("subagent:") :]
            if held in self._manager._abandoned_state_writers:
                return SubagentInfo(id=held, task="", _state_writer_abandoned=True)
        return None

    @staticmethod
    def _shared_kas_runtime(run: SubagentInfo) -> object | None:
        """The KAS parent process a shared run's session lives on, or None.

        Dedicated and non-KAS runs: None.
        """
        if not run._session_sharing:
            return None
        runtime = getattr(run._shared_provider, "_runtime", None)
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

        return runtime if getattr(runtime, "acp_backend", None) == ACP_BACKEND_KAS else None

    def _shared_close_pending(self, run: SubagentInfo) -> bool:
        """Whether a FINISHED run is still closing its session on its KAS parent's process.

        ``done`` is set before the run's ``finally`` closes its shared session. A
        continuation runs on a dedicated process (it is ``keep``) and loads the
        same id, and KAS refuses every turn of a session another live process
        holds (``SessionHeldElsewhereError``). So the conversation stays held while
        the run's task or its teardown gate is live: both end on their own. A close
        that ended unconfirmed is judged only by the async continuation
        (:meth:`_await_shared_close`), the one caller that sends it again; holding
        it here would refuse ``release_conversation``, keep the TTL sweep
        refreshing the conversation and stall ``claim_retry`` for as long as the
        parent's process lives.
        """
        if self._shared_kas_runtime(run) is None:
            return False
        gate = self._manager._teardown_gates.get(run.id)
        return run.id in self._manager._tasks or (gate is not None and not gate.is_set())

    def _shared_close_unconfirmed(self, run: SubagentInfo) -> bool:
        """Whether a FINISHED shared KAS run's close is listed unconfirmed by its parent's runtime."""
        runtime = self._shared_kas_runtime(run)
        sid = getattr(getattr(run._shared_provider, "_handle", None), "session_id", None)
        return bool(sid) and sid in getattr(runtime, "_unconfirmed_teardowns", ())

    async def _await_late_kill(self, conv_key: str) -> None:
        """Wait, up to the teardown's kill bound, for a finished run's kill that runs on.

        The bound let the run's report go while its kill kept signalling. A parent
        continuing right after that completion waits for the kill here rather than
        meeting ``conversation_busy`` for a process the kill is about to end. Not an
        ``_impl``, so it keeps this module's globals: imported here.
        """
        import asyncio

        from ..subagent import _TEARDOWN_KILL_TIMEOUT

        pending = [
            a._late_kill
            for a in self._manager._agents.values()
            if a.done
            and (
                (a.conversation_key or f"subagent:{a.id}") == conv_key
                or f"subagent:{a.id}" == conv_key
            )
            and a._late_kill is not None
            and not a._late_kill.done()
        ]
        if pending:
            await asyncio.wait(pending, timeout=_TEARDOWN_KILL_TIMEOUT)

    def _leaked_process_holding(self, conv_key: str) -> str | None:
        """The run on *conv_key* whose tombstone says its process outlived its kill and still runs.

        ``_kill_unconfirmed`` holds the conversation only in the gateway run whose
        kill failed; after a restart the record of that is the tombstone's
        ``leaked_process`` mark (:func:`list_leaked_processes`), which this reads,
        with the orphans this start's sweep holds (``_held_orphans``). Those are judged
        by what the sweep read, so a record unreadable since then frees nothing.
        The recorded process holds the conversation while its pid is alive and not
        shown to be a later process: the identity check the startup sweep uses
        (``is_recorded_process``), so a reused pid frees it and one whose
        identity cannot be read holds. Without ``/proc`` that
        check cannot tell the two apart, so a live pid holds; the startup sweep
        drops such a mark. A mark that names no pid holds nothing, and with
        ``/proc`` neither does one with no identity field and no usable time.
        Reads the disk: callers run it off the loop.
        """
        verifiable = _PROC_ROOT.is_dir()
        held = self._manager._held_orphans
        for state in [*held.values(), *self._persistence.list_leaked_processes()]:
            run_id = str(state.get("id") or "")
            own_key = f"subagent:{run_id}"
            if not run_id or conv_key not in (
                str(state.get("conversation_key") or own_key),
                own_key,
            ):
                continue
            pid = state.get("pid")
            if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
                continue
            if not self._manager._is_pid_alive(pid):
                held.pop(run_id, None)
                continue
            is_own = is_recorded_process(state, pid, self._manager._is_orphan_process)
            if not verifiable or is_own is not False:
                return run_id
        return None

    async def _await_shared_close(self, conv_key: str) -> SubagentInfo | None:
        """Wait, bounded, for a finished run's shared session to leave its parent's process.

        The ordinary case is a parent continuing the moment the completion lands,
        a few seconds before the close returns: waiting turns that into a normal
        start instead of a refusal. Past ``_SHARED_CLOSE_WAIT_SECS`` the caller's
        busy check answers ``conversation_busy`` (retryable).

        A close left unconfirmed is sent once more (``evict_session``), and its
        answer is the judge: confirmed when the host acknowledged it or said it
        does not hold the session, or when the process exited and its whole tree
        is confirmed dead. A dead transport alone confirms nothing (a stdin stall
        leaves the child running). Returns the run whose close is still
        unconfirmed, for the caller to refuse, else None. Not an ``_impl``, so it
        keeps this module's globals: imported here.
        """
        import asyncio

        loop = asyncio.get_running_loop()
        deadline = loop.time() + _SHARED_CLOSE_WAIT_SECS
        while True:
            closing = next(
                (
                    a
                    for a in self._manager._agents.values()
                    if a.done
                    and (
                        (a.conversation_key or f"subagent:{a.id}") == conv_key
                        or f"subagent:{a.id}" == conv_key
                    )
                    and (self._shared_close_pending(a) or self._shared_close_unconfirmed(a))
                ),
                None,
            )
            remaining = deadline - loop.time()
            if closing is None:
                return None
            if self._shared_close_pending(closing):
                if remaining <= 0:
                    return None
                gate = self._manager._teardown_gates.get(closing.id)
                if gate is not None and not gate.is_set():
                    try:
                        await asyncio.wait_for(gate.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        # Judged again: the teardown may have ended unconfirmed
                        # just as the wait ran out.
                        pass
                else:
                    await asyncio.sleep(min(0.05, remaining))
                continue
            if remaining <= 0:
                return closing
            # Only the parent's unconfirmed close is left. A close the host
            # finished after Crew's request timed out is never re-answered on its
            # own, so ask once more.
            provider = closing._shared_provider
            runtime = getattr(provider, "_runtime", None)
            sid = getattr(getattr(provider, "_handle", None), "session_id", None)
            try:
                # ``session/close``: frees the resident copy, keeps the record.
                confirmed = await asyncio.wait_for(
                    runtime.evict_session(sid), timeout=remaining  # type: ignore[union-attr]
                )
            except Exception:
                return closing
            return None if confirmed is True else closing

    def _keep_recorded_on_disk_impl(self, key: str) -> bool:
        """Retention guard for subagent conversations without loop-side disk probes.

        Readable ``state.json`` remains the persisted retention authority. If
        state is unreadable, the session-acquisition/tombstone path's synchronous
        in-memory identity publication fails safe without reading ``tombstone.json``
        on the gateway event loop.
        """
        conv_id = self._persistence.subagent_id_from_conversation_key(key)
        if conv_id is None:
            return False
        try:
            state = read_state(conv_id)
        except OSError:
            state = None
        if isinstance(state, dict):
            return state.get("keep") is True
        return self._persistence.has_live_cleanup_identity(conv_id)

    def _promote_conversation_impl(
        self,
        conv_id: str,
        conv_key: str,
        last_used: float | None = None,
    ) -> Any:
        """Atomically promote all retention surfaces for a conversation."""
        try:
            result = self._persistence.promote_retention(conv_id, state_writer=update_state)
        except OSError:
            logger.debug("promote: failed to persist keep for %s", conv_id, exc_info=True)
            # Preserve the established fail-safe marker for direct callers, but
            # report retryable failure so continue_conversation rolls it back.
            self._manager._sessions.mark_continuable(conv_key)
            self._manager._conversations[conv_key] = (
                last_used if last_used is not None else time.monotonic()
            )
            return self._persistence.RetentionPromotionResult.RETRYABLE
        if result is not self._persistence.RetentionPromotionResult.PROMOTED:
            return result
        self._manager._sessions.mark_continuable(conv_key)
        self._manager._conversations[conv_key] = (
            last_used if last_used is not None else time.monotonic()
        )
        return result

    def _scan_keep_states_impl(self) -> list[tuple[str, str, str, str, str, float]]:
        """Blocking scan for keep runs: read every ``state.json``
        under the subagents dir and collect the promoted conversations.

        Returns ``(conv_id, conv_key, sid, provider, cwd, last_used)`` tuples.
        Runs in an executor — no event-loop work here.
        """
        out: list[tuple[str, str, str, str, str, float]] = []
        try:
            base = _subagents_dir()
            entries = list(base.iterdir()) if base.is_dir() else []
        except Exception:
            return out
        for d in entries:
            try:
                if not d.is_dir():
                    continue
                state = read_state(d.name)
                if not isinstance(state, dict):
                    tombstone = self._persistence.read_tombstone(d.name) or {}
                    sid = str(tombstone.get("session_id") or "")
                    if sid:
                        # Agent-folder tombstones can preserve retention/exemption
                        # hints, never provider-deletion authority.
                        self._persistence.publish_live_cleanup_hint(d.name)
                    continue
                if state.get("keep") is not True:
                    continue
                conv_key = str(state.get("conversation_key") or "") or f"subagent:{d.name}"
                conv_id = self._persistence.subagent_id_from_conversation_key(conv_key)
                if conv_id is None:
                    continue
                sid = str(state.get("session_id") or "")
                trusted_identity = self._persistence.trusted_cleanup_identity_record(
                    d.name,
                    sid,
                    conv_key,
                )
                if trusted_identity is None:
                    # The canonical disk reader consumes agent-writable state and
                    # must match protected authority. Tests/embedders may inject a
                    # different reader as their own trusted authority; retaining
                    # that established seam does not make on-disk state trusted.
                    if read_state is self._persistence.read_state:
                        continue
                    trusted_identity = {
                        "provider": state.get("provider"),
                        "cwd": state.get("cwd"),
                    }
                # state.json is agent-writable, so a stamp that is not a finite
                # number reads as absent (age 0) rather than skipping the run
                # or, as -inf, aging it past its TTL on the first sweep.
                last_used = self._persistence._finite_time(
                    state.get("updated_at")
                ) or self._persistence._finite_time(state.get("started"))
                out.append(
                    (
                        conv_id,
                        conv_key,
                        sid,
                        str(trusted_identity.get("provider") or PROVIDER_LABEL_DEFAULT),
                        str(trusted_identity.get("cwd") or ""),
                        last_used,
                    )
                )
            except Exception:
                logger.debug("registry rebuild: skipping %s", d, exc_info=True)
        return out

    async def _rebuild_conversation_registry_impl(self) -> None:
        """Re-seed the conversation TTL registry from disk after a restart.

        The registry (``_conversations`` + the SessionManager continuable
        cache + session map) is in-memory; without this, a gateway restart
        orphans promoted conversations — the TTL sweep does not know them,
        and nothing else deletes their session files (the tombstone pruner
        skips keep runs by design). Runs on the reaper's first pass (retried
        until it succeeds); entries already past TTL are released by the
        very next sweep.

        Threading contract: ONLY the pure-read
        ``_scan_keep_states`` runs in the executor. All ``SessionMap``
        access (``resumable_sid`` self-prune, ``seed_conversation`` writes)
        stays on the event loop — the map is an unlocked dict with
        whole-file saves, concurrently mutated by ``get_or_create`` /
        ``close_all``, so touching it from a worker thread races restart
        cold-starts (lost mappings / dict-changed-size errors). Per-entry
        work is small and bounded by the keep-run count, and the loop
        yields between entries so a large batch cannot stall chat turns.
        """
        loop = asyncio.get_running_loop()
        found = await loop.run_in_executor(None, self._manager._scan_keep_states)
        # Newest record wins: a conversation appears once per run that
        # touched it (original + each continuation). The first record kept
        # for a conv_key wins the `in self._conversations` guard below, so
        # iterate newest-first — an oldest-first order would seed a stale
        # last_used and let the SAME pass's sweep expire (and delete) a
        # conversation whose real last-use is recent.
        found.sort(key=lambda t: t[5], reverse=True)
        seeded = 0
        for _conv_id, conv_key, sid, provider, cwd, last_used in found:
            if conv_key in self._manager._conversations:
                continue  # live registration wins over the disk snapshot
            # Same on-demand seeding as continue_conversation (also on-loop):
            # the map entry is what makes release_conversation able to find
            # and delete files.
            if sid and not self._manager._sessions.resumable_sid(conv_key):
                self._manager._sessions.seed_conversation(conv_key, sid, provider=provider, cwd=cwd)
            # Resumability gate: SessionMap.get self-prunes entries whose
            # session files are missing, so this also rejects RELEASED
            # conversations whose continuation runs still carry a stale
            # keep=True in their own state.json — their files are gone, and
            # re-owning them would resurrect a released conversation.
            if not self._manager._sessions.resumable_sid(conv_key):
                continue
            self._manager._sessions.mark_continuable(conv_key)
            # The stored stamp is wall-clock and the registry is monotonic, so
            # the conversation's AGE is carried across. A stamp in the future
            # (the clock stepped back after it was written) reads as age 0: it
            # can neither release the conversation early nor keep it past its TTL.
            age = max(0.0, time.time() - last_used) if last_used else 0.0
            self._manager._conversations[conv_key] = time.monotonic() - age
            seeded += 1
            # Cooperative yield: keep restart cold-start turns responsive
            # while a large keep batch seeds (one small file write each).
            await asyncio.sleep(0)
        if seeded:
            logger.info("Rebuilt conversation TTL registry from disk: %d conversation(s)", seeded)

    def native_child_resume_refusal(self, conversation_id: str) -> str | None:
        """The typed ``native_child_not_resumable`` reason when *conversation_id*
        is a harness-native child of a LIVE session, else None.

        Asks every live session's provider ``client``: an ``AcpSessionHandle`` on
        the runtime path, the ``AcpClient`` itself on the claude backend. A client
        without the method, or a session manager without a registry, answers
        nothing. Read-only: no session is created.
        """
        sessions = getattr(self._manager._sessions, "_sessions", None)
        if not isinstance(sessions, dict):
            return None
        for sess in list(sessions.values()):
            provider = getattr(sess, "provider", None)
            handle = getattr(provider, "client", None) or provider
            probe = getattr(handle, "native_child_resume_refusal", None)
            if not callable(probe):
                continue
            try:
                reason = probe(conversation_id)
            except Exception:  # noqa: BLE001 - a broken handle is not a child
                continue
            if reason:
                return str(reason)
        return None

    def _busy_key_for_requested_run(self, conv_id: str) -> str:
        """Return the conversation key to check for an in-flight run when *conv_id* is named.

        A running continuation executes on its owner's conversation, so naming
        its own id checks that conversation. Any other id, including a finished
        continuation, checks ``subagent:<conv_id>``, the key a chained
        continuation runs under.
        """
        conv_key = f"subagent:{conv_id}"
        requested = self._manager._agents.get(conv_id)
        if requested is None or requested.done:
            return conv_key
        owner_id = self._persistence.subagent_id_from_conversation_key(
            str(requested.conversation_key or "")
        )
        return f"subagent:{owner_id}" if owner_id is not None else conv_key

    def continue_conversation_impl(
        self,
        conv_id: str,
        task: str,
        parent_session_key: str = "",
        agent: str = "",
        model: str | None = None,
        max_turns: int = 0,
        cwd: str = "",
        _preassigned_id: str = "",
        _memory_mode: str | None = None,
        _crew_log_asked: "tuple[str, int, int] | None" = None,
    ) -> SubagentInfo | None:
        """Dispatch a follow-up *task* into conversation *conv_id* (sync callers).

        Every check and every bookkeeping step lives in
        :meth:`_continue_prelude_impl`; this wrapper only hands the resolved
        spawn arguments to the sync ``spawn``. Event-loop callers use
        ``continue_conversation_async`` so the durable row is written off-loop.

        That is a hard requirement, not a preference. The prelude itself takes
        no store call at all, but the sync ``spawn`` takes TWO ``BEGIN
        IMMEDIATE`` transactions on the CALLING thread -- ``taskq_accept``'s row
        write and ``taskq_claim`` -- and each of them waits on
        ``TaskStore._lock``, which the store's own writer thread holds across a
        query. Measured on this path against a 1s hold: a coroutine caller's
        loop serves 0 of the ~95 10ms heartbeat ticks due in that window, where
        ``continue_conversation_async`` serves 91. Neither write can be posted
        instead (``_post_store_write``): the accept's error is what REFUSES the
        spawn, so its value has to be awaited -- which is exactly what the async
        entry does.
        """
        prelude = self._manager._continue_prelude(
            conv_id,
            task,
            parent_session_key,
            agent,
            model,
            max_turns,
            cwd,
            _preassigned_id,
            _memory_mode,
            _crew_log_asked,
        )
        if not isinstance(prelude, dict):
            return prelude
        return self._manager.spawn(**prelude)

    async def continue_conversation_async_impl(
        self,
        conv_id: str,
        task: str,
        parent_session_key: str = "",
        agent: str = "",
        model: str | None = None,
        max_turns: int = 0,
        cwd: str = "",
        _preassigned_id: str = "",
        _memory_mode: str | None = None,
        _crew_log_asked: "tuple[str, int, int] | None" = None,
        *,
        approval_mode: str | None = None,
        silent: bool = False,
        _settings_from: str = "",
        _before_accept: Any = None,
        _live_place: "list[str] | None" = None,
    ) -> SubagentInfo | None:
        """:meth:`continue_conversation_impl` for event-loop callers: the same
        prelude, then ``spawn_async`` (write-before-ack with the store write on
        its writer thread).

        ``approval_mode`` and ``silent`` are the follow-up run's own, as on
        ``spawn``: an app continuing its unattended run has no user to approve a
        tool call, so it passes ``"auto"`` the way its first spawn did.

        ``_settings_from`` names the run whose launch record the new run takes
        its settings from, when that is not *conv_id* itself: a restart resuming
        a cut continuation starts it again exactly as it was launched, while
        *conv_id* still names the conversation it loads.

        ``_live_place`` is where the new run's live card stands, for a message that was
        accepted earlier than this call."""
        # Keep map/busy/promotion mutations on-loop. Only the missing owner's
        # immutable record is read by the worker, then the prelude rechecks busy.
        from kiro_crew.execution_context import stricter_memory_mode
        from kiro_crew.subagent_manager.continuation import _ORPHANS_JUDGED_WAIT_SECS

        conv_key = f"subagent:{conv_id}"
        busy_key = self._busy_key_for_requested_run(conv_id)
        # Until then an orphan's live process is in neither place the gate below reads.
        try:
            await asyncio.wait_for(
                self._manager._orphans_judged.wait(), timeout=_ORPHANS_JUDGED_WAIT_SECS
            )
        except asyncio.TimeoutError:
            return SubagentInfo(
                id=self._manager._mint_agent_id(),
                task=_redact(task),
                done=True,
                parent_session_key=parent_session_key,
                error="conversation_busy: the restart cleanup is still running — retry shortly",
            )
        unconfirmed = await self._await_shared_close(busy_key)
        await self._await_late_kill(busy_key)
        if self._manager._conversation_busy(busy_key) is not None:
            busy_result = self._manager._continue_prelude(
                conv_id,
                task,
                parent_session_key,
                agent,
                model,
                max_turns,
                cwd,
                _preassigned_id,
                _memory_mode,
            )
            assert not isinstance(busy_result, dict)
            return busy_result
        if unconfirmed is not None:
            return SubagentInfo(
                id=self._manager._mint_agent_id(),
                task=_redact(task),
                done=True,
                parent_session_key=parent_session_key,
                error=(
                    f"conversation_busy: run {unconfirmed.id} is still closing its session "
                    "on the parent's process — retry shortly"
                ),
            )
        # A continuation the gate deferred is accepted work held only by the task
        # store, which ``_conversation_busy`` cannot see; it holds the conversation
        # the same way, so it is read here, off the loop. The caller's
        # ``_claim_continuation`` spans this read and the accept below, so no other
        # continuation of *conv_id* is accepted between them. A store that cannot
        # be read refuses as the release does.
        from kiro_crew.subagent_manager.admission import QueuedReadUnavailable

        busy_error = ""
        try:
            queued = await self._manager._admission.taskq_conversation_pending_id_async(busy_key)
        except QueuedReadUnavailable:
            busy_error = "conversation_busy: the task queue is unreadable; retry shortly"
        else:
            if queued:
                busy_error = (
                    f"conversation_busy: run {queued} is in flight on this "
                    "conversation — use spawn_steer to inject into it, or wait "
                    "for its completion event"
                )
        if not busy_error:
            leaked = await asyncio.to_thread(self._leaked_process_holding, busy_key)
            if leaked:
                busy_error = (
                    f"conversation_busy: run {leaked}'s process was not confirmed "
                    "stopped and may still hold this conversation — retry shortly"
                )
        if busy_error:
            return SubagentInfo(
                id=self._manager._mint_agent_id(),
                task=_redact(task),
                done=True,
                parent_session_key=parent_session_key,
                error=busy_error,
            )
        # Nothing else holds the conversation now, and the caller's claim keeps it so.
        if _before_accept is not None and (refused := await _before_accept()):
            return SubagentInfo(
                id=self._manager._mint_agent_id(),
                task=_redact(task),
                done=True,
                parent_session_key=parent_session_key,
                error=refused,
            )
        settings_id = _settings_from or conv_id
        original = self._manager._agents.get(settings_id)
        execution = original.execution_context if original is not None else None
        state = ...
        try:
            if _memory_mode is None:
                resolver = self._manager._memory_mode_for_session
                _memory_mode = (
                    resolver(parent_session_key) if resolver is not None else "persistent"
                )
            if execution is None or not self._manager._sessions.resumable_sid(conv_key):

                def read_snapshot():
                    row = self._persistence.read_state(settings_id)
                    captured = (
                        self._persistence.read_run_execution(settings_id, state=row)
                        if row is not None
                        else None
                    )
                    return row or {}, captured

                state, restored = await asyncio.to_thread(read_snapshot)
                execution = execution or restored
            if execution is not None:
                execution = self._manager._admission.resolve_spawn_execution(
                    conversation_key=conv_key,
                    agent=agent,
                    _memory_mode=stricter_memory_mode(execution.memory_mode, _memory_mode),
                    _record=execution,
                )
        except (OSError, ValueError) as exc:
            return SubagentInfo(
                id=_preassigned_id or self._manager._mint_agent_id(),
                task=_redact(task),
                done=True,
                parent_session_key=parent_session_key,
                error=f"memory_unavailable: {exc}",
            )
        prelude = self._manager._continue_prelude(
            conv_id,
            task,
            parent_session_key,
            agent,
            model,
            max_turns,
            cwd,
            _preassigned_id,
            _memory_mode,
            _crew_log_asked,
            _execution_context=execution,
            _captured_state=state,
            **({"_settings_from": _settings_from} if _settings_from else {}),
        )
        if not isinstance(prelude, dict):
            return prelude
        if approval_mode is not None:
            prelude["approval_mode"] = approval_mode
        if silent:
            prelude["silent"] = True
        if _live_place is not None:
            prelude["_live_place"] = _live_place
        return await self._manager.spawn_async(**prelude)

    def _continue_prelude_impl(
        self,
        conv_id: str,
        task: str,
        parent_session_key: str = "",
        agent: str = "",
        model: str | None = None,
        max_turns: int = 0,
        cwd: str = "",
        _preassigned_id: str = "",
        _memory_mode: str | None = None,
        _crew_log_asked: "tuple[str, int, int] | None" = None,
        *,
        _execution_context=None,
        _captured_state=...,
        _settings_from: str = "",
    ) -> "SubagentInfo | dict[str, Any] | None":
        """Dispatch a follow-up *task* into conversation *conv_id*.

        With ``_settings_from``, the launch settings (model, effort, task kind,
        app, delegation, backend, depth, silence, context groups) come from that
        run's live record; after eviction, the persisted settings come from that
        run's recorded row instead. The caller passes that row as
        ``_captured_state``.

        ``_preassigned_id`` mirrors ``spawn``: a caller that must persist the
        dispatch identity BEFORE the side effect (so a crash in between is
        recoverable rather than ambiguous) supplies the id it already wrote
        down, instead of discovering the minted one only on return.

        Retain-by-default: works on ANY completed run whose session files are
        still on disk — no keep flag needed at spawn time. Every run's sid /
        provider / cwd are already recorded in its ``state.json``; this seeds
        the session map on demand, so ``get_or_create`` finds the sid and arms
        ``session/load``. Continuing a run PROMOTES it: retention extends from
        the tombstone-prune window (~1h) to the conversation TTL, until
        ``spawn_release``.

        Mints a NEW run (new id, own state.json / result.txt / completion
        event) on the SAME session key, so the follow-up executes with the
        conversation's accumulated context.

        Typed failures (returned as a done SubagentInfo with ``error``):
        - ``conversation_busy`` — a run is in flight; use spawn_steer.
        - ``conversation_gone`` — no resumable session files remain.
        """
        conv_key = f"subagent:{conv_id}"
        settings_id = _settings_from or conv_id
        busy_key = self._busy_key_for_requested_run(conv_id)
        busy = self._manager._conversation_busy(busy_key)
        if busy is not None:
            if busy._state_writer_abandoned:
                busy_error = (
                    f"conversation_busy: run {busy.id} is still settling a state "
                    "write on this conversation — retry shortly"
                )
            elif busy.done and busy.process_stop_unconfirmed:
                busy_error = (
                    f"conversation_busy: run {busy.id}'s process was not confirmed "
                    "stopped and may still hold this conversation — retry shortly"
                )
            elif busy.done:
                busy_error = (
                    f"conversation_busy: run {busy.id} is still closing its session "
                    "on the parent's process — retry shortly"
                )
            else:
                busy_error = (
                    f"conversation_busy: run {busy.id} is in flight on this "
                    "conversation — use spawn_steer to inject into it, or wait "
                    "for its completion event"
                )
            info = SubagentInfo(
                id=self._manager._mint_agent_id(),
                task=_redact(task),
                done=True,
                parent_session_key=parent_session_key,
                error=busy_error,
            )
            return info
        # Seed the session map from the run's state.json when no mapping
        # exists yet (default runs never write one at spawn; the map is also
        # in-memory-lost across gateway restarts while state.json persists).
        if not self._manager._sessions.resumable_sid(conv_key):
            state = (read_state(conv_id) or {}) if _captured_state is ... else _captured_state
            sid = str(state.get("session_id") or "")
            if sid:
                self._manager._sessions.seed_conversation(
                    conv_key,
                    sid,
                    provider=str(state.get("provider") or PROVIDER_LABEL_DEFAULT),
                    cwd=str(state.get("cwd") or ""),
                )
        # Re-check: SessionMap.get self-prunes entries whose session files
        # are missing, so a surviving mapping == resumable files on disk.
        if not self._manager._sessions.resumable_sid(conv_key):
            # A harness-native child (kiro-cli ``use_subagent``, a KAS
            # subtask) has no conversation of its own: the typed refusal
            # names the parent instead of the generic lookup miss.
            native_refusal = self.native_child_resume_refusal(conv_id)
            if native_refusal is not None:
                return SubagentInfo(
                    id=self._manager._mint_agent_id(),
                    task=_redact(task),
                    done=True,
                    parent_session_key=parent_session_key,
                    error=native_refusal,
                )
            # Point the caller at the prior result if the run folder survives
            # (result.txt outlives the session under the tombstone TTL).
            result_hint = ""
            try:
                _rp = agent_dir_for_display(conv_id) / "result.txt"
                if _rp.exists():
                    result_hint = f" Prior result still readable at: {_rp}"
            except Exception:
                # The hint is optional; the follow-up is dispatched without it.
                pass
            info = SubagentInfo(
                id=self._manager._mint_agent_id(),
                task=_redact(task),
                done=True,
                parent_session_key=parent_session_key,
                error=(
                    "conversation_gone: no resumable session remains for "
                    f"{conv_id} (expired, released, or files pruned)."
                    + result_hint
                    + " Re-spawn with a fresh task carrying a summary."
                ),
            )
            return info
        try:
            if _execution_context is not None:
                memory_store = _execution_context.store.legacy_name
            elif _captured_state is not ...:
                raise ValueError("run record is unavailable")
            else:
                memory_store = self._manager._inherited_memory_store(settings_id)
        except (OSError, ValueError) as exc:
            return SubagentInfo(
                id=_preassigned_id or self._manager._mint_agent_id(),
                task=_redact(task),
                done=True,
                parent_session_key=parent_session_key,
                error=f"memory_unavailable: {exc}",
            )
        # The old registry record can disappear after eviction or restart. A
        # follow-up must retain its app profile before admission and before it
        # can establish the canonical HTTP caller. Writable state is not proof
        # that a legacy run belonged to the dashboard user.
        try:
            original = self._manager._agents.get(settings_id)
            if _execution_context is not None:
                app = _execution_context.app
            elif original is not None:
                app = original.app
            else:
                app = self._persistence.read_run_app(settings_id)
            if not isinstance(app, str):
                raise ValueError("protected app ownership unavailable; start a new conversation")
        except (OSError, ValueError) as exc:
            return SubagentInfo(
                id=_preassigned_id or self._manager._mint_agent_id(),
                task=_redact(task),
                done=True,
                parent_session_key=parent_session_key,
                error=f"resume_failed: {exc}",
            )
        # Promote the run's retention through the single choke point:
        # state.json keep=True (tombstone pruner skips deletion),
        # the SessionManager continuable cache, and the TTL registry entry.
        # The conversation TTL sweep / spawn_release owns deletion from here.
        # Snapshot existing ownership: a retryable promotion attempt must undo
        # only state it introduced, never erase an earlier keep/continuation.
        was_continuable = self._manager._sessions.is_continuable(conv_key)
        had_previous_last_used = conv_key in self._manager._conversations
        previous_last_used = self._manager._conversations.get(conv_key, 0.0)
        # The facade forwards the enum result directly. Legacy tests and external
        # monkeypatches that return None/non-enum retain the historical promoted
        # behavior; only an explicit RETRYABLE outcome alters dispatch.
        promotion = self._manager._promote_conversation(  # type: ignore[func-returns-value]
            conv_id, conv_key
        )
        if promotion is self._persistence.RetentionPromotionResult.RETRYABLE:
            if not was_continuable:
                self._manager._sessions.unmark_continuable(conv_key)
            if not had_previous_last_used:
                self._manager._conversations.pop(conv_key, None)
            else:
                self._manager._conversations[conv_key] = previous_last_used
            return SubagentInfo(
                id=self._manager._mint_agent_id(),
                task=_redact(task),
                done=True,
                parent_session_key=parent_session_key,
                error=(
                    "conversation_busy: retention promotion is temporarily "
                    f"unavailable for {conv_id}; retry the continuation"
                ),
            )
        inc_memory, inc_lessons, inc_project = (
            self._manager._inherited_context_groups(settings_id)
            if _captured_state is ...
            else self._inherited_context_groups_impl(settings_id, state=_captured_state)
        )
        # A continuation is another turn of the SAME run, so it keeps the model
        # the caller pinned at spawn and the effort that went with it, unless the
        # caller names a model. Only the caller's own pin is kept: a model the run
        # took from ``agent.role_models['subagent']`` or from a ``model.route``
        # tier is not one (``requested_model`` records the effective requested
        # model and also holds a kind pin, role pin or routed tier), so it
        # resolves again, as it does for a run still in memory. After
        # a gateway restart the run is gone from memory and state.json holds what
        # the spawn recorded.
        #
        # The model, effort, task kind, delegation, backend, depth and silence
        # below each take the live record whole when there is one, and the run's
        # recorded state.json row otherwise where that field is persisted. The
        # persisted fields share one fetch of that row, made here (or taken from
        # the caller's off-loop capture when it passed one) and only when the live
        # record is absent, so none of them costs a sync state.json read on the
        # loop for a run still in memory.
        recorded_row: dict[str, Any] = {}
        if original is not None:
            run_model, run_effort = original.model or "", original.reasoning_effort
            run_task_kind = original.task_kind
        else:
            recorded_row = (
                (read_state(settings_id) or {}) if _captured_state is ... else _captured_state
            )
            run_model = str(recorded_row.get("pinned_model") or "")
            run_effort = str(recorded_row.get("reasoning_effort") or "")
            from kiro_crew.config.sections import TASK_KINDS

            run_task_kind = str(recorded_row.get("task_kind") or "")
            if run_task_kind not in TASK_KINDS:
                run_task_kind = ""
        # Effort follows the model (rfc-worker-model-inheritance, rule 4): the
        # run's effort was chosen for the run's model, so a caller who names a
        # model gets that model's own effort resolution instead.
        named_model = bool(model)
        if not named_model and run_model:
            model = run_model
        delegation = (
            original.delegation if original is not None else recorded_row.get("delegation", {})
        )
        # The conversation lives on the harness its first run started on: a
        # follow-up on another backend could not load it, and would start over.
        backend = original.backend if original is not None else recorded_row.get("backend")
        if not isinstance(backend, str):
            backend = None
        # A required run's guarantees go with its conversation: the cold start
        # re-checks that harness against them (``required_harness``) and never
        # moves the conversation. A row with no field is not required.
        run_require = _run_require(original, recorded_row)
        from kiro_crew.subagent_backend_guards import recorded_consent

        # Another turn of the same run sits at the same place in its tree.
        # Admission keeps the deeper of this and what the parent proves now,
        # so a run whose parent's record is gone cannot restart the count.
        run_depth = original.depth if original is not None else recorded_row.get("depth")
        if type(run_depth) is not int:
            run_depth = None
        # Another turn of the same run keeps its silence: a silent cron's kept
        # child stays off the bell when continued (even after a restart, from
        # the row the spawn recorded), so the chain the admission rule built is
        # not broken by a follow-up turn. A caller's own silent=True still ORs
        # in after the prelude; loud never overrides a silent run.
        run_silent = _run_silent(original, recorded_row)
        # A continuation has to run WHERE THE RUN RAN. `spawn` resolves an empty
        # cwd to the pool project before it validates the agent name, so a run
        # spawned against a project-local agent (defined under that project's
        # .kiro/agents/) came back "unknown agent" here — and the caller reads any
        # non-busy error as unresumable and respawns from the digest alone,
        # silently dropping the conversation this call exists to preserve.
        #
        # The cwd must come from the CALLER, not be discovered here. This method is
        # synchronous and runs on the gateway's event loop, so probing the recorded
        # path (`is_dir()`) would freeze the gateway for as long as a stalled
        # network mount takes to answer. Async callers resolve it off-loop instead:
        # crew passes its slot project, and `recorded_cwd()` gives the others the
        # run's own recorded path to hand back in.
        return dict(
            task=task,
            _preassigned_id=_preassigned_id,
            _crew_log_asked=_crew_log_asked,
            parent_session_key=parent_session_key,
            agent=agent,
            model=model,
            reasoning_effort="" if named_model else run_effort,
            **({"task_kind": run_task_kind} if run_task_kind else {}),
            max_turns=max_turns,
            keep=True,
            cwd=cwd,
            conversation_key=conv_key,
            delegation=dict(delegation or {}),
            backend=backend,
            **({"require": run_require} if run_require else {}),
            silent=run_silent,
            include_memory=inc_memory,
            include_lessons=inc_lessons,
            include_project=inc_project,
            # Inherited for the same reason as the context groups above: a
            # continuation is another turn of the SAME run. Without it a crew
            # topic's first message reads the crew's silo and every routed
            # follow-up reads the global store -- a split nothing reports.
            memory_store=memory_store,
            _memory_mode=_memory_mode,
            _depth=run_depth,
            _root_session_key=(
                original.root_session_key
                if original is not None and original.parent_session_key == parent_session_key
                else None
            ),
            app=app,
            **(
                {"_execution_context": _execution_context.to_record()}
                if _execution_context is not None
                else {}
            ),
            # What a person approved for the run's backend (``subagent_backend_guards``),
            # from the record the backend came from.
            _guard_consent=(
                original.guard_consent
                if original is not None
                else recorded_consent(recorded_row.get("guard_consent"))
            ),
        )

    def _inherited_memory_store_impl(self, conv_id: str) -> str:
        """Restore this run's identity from live state or the protected record."""
        live = self._manager._agents.get(conv_id)
        if live is not None:
            return live.memory_store
        from kiro_crew.subagent_persistence import read_run_memory_store

        return read_run_memory_store(conv_id)

    def recorded_cwd_impl(self, conv_id: str) -> str:
        """The cwd run *conv_id* executed in, or "" if it never had one.

        `continue_conversation` deliberately does NOT discover this itself: it is
        synchronous and runs on the gateway's event loop, where the state read would
        block for as long as a stalled network mount takes to answer. This helper
        does the blocking work in one place so an async caller can hand it to
        `asyncio.to_thread` and pass the result in.

        A path that does not exist is returned ANYWAY, so `spawn` refuses it.
        Filtering it to "" would keep such a continuation working but is unsafe:
        an empty cwd resolves to the POOL project, so a follow-up
        whose task names relative files would have edited an unrelated project's
        working tree. A loud refusal is recoverable; a silent write to the wrong
        repository is not. A recorded directory matching the current pool default
        returns "" too: omitting the override selects that exact directory without
        requesting an override-policy exception. A changed pool keeps the recorded
        path explicit, so current directory policy still applies.

        The one missing path that returns "" is the run's OWN per-run scratch
        directory (``workspace_root()/<its session key>``), which only a run
        spawned without a cwd records and which is reclaimed when the run ends. It
        was never a project, so omitting it puts the follow-up exactly where a
        spawn without a cwd goes, which is where the run itself went.
        """
        import os

        state = read_state(conv_id) or {}
        recorded = str(state.get("cwd") or "")
        if recorded and not os.path.isdir(recorded):
            from kiro_crew.config.loader_locations import workspace_root
            from kiro_crew.config.paths import _safe_dir_name

            keys = {f"subagent:{conv_id}", str(state.get("conversation_key") or "")}
            root = workspace_root(create=False)
            own = {os.path.realpath(root / _safe_dir_name(k)) for k in keys if k}
            if os.path.realpath(recorded) in own:
                return ""
        pool_cwd = getattr(self._manager._sessions, "_pool_cwd", "")
        if recorded and isinstance(pool_cwd, str) and pool_cwd:
            if os.path.realpath(recorded) == os.path.realpath(pool_cwd):
                # This is the directory an omitted override already selects.
                # Keep that path rather than subjecting it to override policy.
                return ""
        return recorded

    def _inherited_context_groups_impl(self, conv_id: str, *, state=...) -> tuple[bool, bool, bool]:
        """Recover the context scope of the run being continued.

        A continuation DOES rebuild session context: ``get_or_create`` reports
        ``is_new=True`` even when it restores the session via ``session/load``
        (``resumed`` is the separate flag, and it gates only thread history), so
        ``build_message`` runs the full session-context path for the follow-up
        turn. Without inheriting the scope here, a run the parent deliberately
        spawned without memory would silently regain it on continuation.

        Prefers the live record; falls back to the scope persisted in the run's
        ``state.json``. A run that predates the field records no scope at all,
        which is distinguishable from "every group withheld" (an empty string)
        and defaults to all-on.
        """
        live = self._manager._agents.get(conv_id)
        if live is not None:
            return live.include_memory, live.include_lessons, live.include_project
        raw = ((read_state(conv_id) or {}) if state is ... else state).get("context_groups")
        if raw is None:
            return True, True, True
        groups = {g for g in str(raw).split(",") if g}
        return (
            CONTEXT_GROUP_MEMORY in groups,
            CONTEXT_GROUP_LESSONS in groups,
            CONTEXT_GROUP_PROJECT in groups,
        )

    async def steer_run_impl(
        self, agent_id: str, message: str, before_delivery: Callable[[], None] | None = None
    ) -> tuple[bool, str]:
        """Inject *message* into the RUNNING turn of run *agent_id*.

        Returns ``(ok, detail)``. Typed detail values on refusal:
        ``not_found`` (unknown id), ``not_running`` (run finished — use
        spawn_continue), ``session_starting`` (run alive but its session has
        not registered yet — retry shortly), ``no_session`` (session not
        reachable), or the provider's failure reason.

        Startup grace: the window between spawn-return and session
        registration is precisely when a parent most wants to steer (it just
        realized the task text was wrong), so a missing provider on a live
        run polls for up to ``_STEER_STARTUP_WAIT_SECS`` instead of failing
        immediately with a bare ``no_session``.
        """
        info = self._manager._agents.get(agent_id)
        if info is None:
            return False, "not_found"
        if info.done:
            return False, _not_running(agent_id)

        def _resolve_provider() -> Any:
            if info._session_sharing and info._shared_provider is not None:  # type: ignore[union-attr]
                return info._shared_provider  # type: ignore[union-attr]
            session_key = info.conversation_key or f"subagent:{info.id}"  # type: ignore[union-attr]
            return self._manager._sessions.get_provider(session_key)

        provider: Any = _resolve_provider()
        if provider is None or not hasattr(provider, "steer"):
            # Bounded wait for session registration on a run that is still
            # alive. Re-checks done-ness each tick: a run finishing while we
            # wait flips the answer to not_running, never a stale inject.
            deadline = time.monotonic() + _STEER_STARTUP_WAIT_SECS
            while time.monotonic() < deadline:
                await asyncio.sleep(_STEER_STARTUP_POLL_SECS)
                if info.done:
                    return False, _not_running(agent_id)
                provider = _resolve_provider()
                if provider is not None and hasattr(provider, "steer"):
                    break
            else:
                return False, (
                    "session_starting: the run is alive but its session has "
                    f"not registered within {_STEER_STARTUP_WAIT_SECS}s — "
                    "retry in a few seconds"
                )
        if provider.steer_needs_loss_recovery is True:
            # codex can drop a steer it reported delivered when a later approval
            # in the turn is denied, and a subagent run keeps no pending-steer
            # record to requeue it from. Refuse so the caller queues instead.
            return False, (
                "steer_unsupported: this run's backend cannot guarantee a mid-turn "
                "steer — use mode='follow_up'"
            )
        if before_delivery is not None:
            before_delivery()  # every refusal that leaves the run untouched is past
        try:
            ok = await provider.steer(message)
        except Exception as exc:  # pragma: no cover - provider-specific
            logger.warning("steer_run %s failed", agent_id, exc_info=True)
            return False, f"steer failed: {exc}"
        if ok:
            self._record_crew_log_steer(info, "interrupt")
            try:
                sel().log_tool_invocation(
                    session_key=info.parent_session_key or "",
                    source="subagent",
                    tool_name="spawn_steer",
                    outcome="ok",
                    metadata={"subagent_id": agent_id},
                )
            except Exception:
                logger.debug("steer_run: SEL audit failed", exc_info=True)
        return ok, "ok" if ok else "steer rejected by provider"

    async def follow_up_run_impl(self, agent_id: str, message: str) -> tuple[bool, str]:
        """Queue *message* for delivery AFTER run *agent_id*'s turn completes.

        The non-interrupting sibling of :meth:`steer_run` (spawn_steer
        ``mode="follow_up"``): instead of injecting into the running turn —
        which can derail critical work mid-execution — the message waits for
        the run to finish and is then dispatched as a CONTINUATION on the
        run's own conversation (``continue_conversation``), executing with its
        accumulated context. The continuation is a new run whose result
        arrives as a normal completion event on the same parent session.

        Multiple queued follow-ups drain as ONE continuation (joined in
        arrival order), so three corrections cost one run, not three.

        Returns ``(ok, detail)``. Typed refusals mirror ``steer_run``:
        ``not_found`` (unknown id) and ``not_running`` (already finished —
        ``spawn_continue`` is the direct tool for that case). Queued
        follow-ups are best-effort by design: if the conversation is gone by
        the time the run ends, the failure is logged and audited, not raised.
        """
        info = self._manager._agents.get(agent_id)
        if info is None:
            return False, "not_found"
        if info.done:
            return False, _not_running(agent_id)
        if self._manager._shutting_down:
            # Refuse rather than accept-and-drop: an accepted follow-up
            # promises a completion event, and a shutting-down gateway can
            # keep neither the watcher nor the continuation alive.
            return False, "shutting_down: the gateway is stopping — re-send after restart"
        # A restart's admission pause: its last count of the work it may not cut
        # is taken, so a follow-up accepted now could be lost with the process.
        if getattr(self._manager._sessions, "admission_closed", False) is True:
            return False, "shutting_down: the gateway is restarting — re-send after restart"
        from kiro_crew.subagent_manager.continuation import QueuedFollowUp

        queued = QueuedFollowUp.asked_now(message)
        if self._manager.spawn_place is not None:
            queued.live_place = self._manager.spawn_place(
                info.parent_session_key, info.root_session_key
            )
        info.pending_followups.append(queued)
        if not info._followup_watcher:
            self._manager._arm_followup_watcher(info)
        self._record_crew_log_steer(info, "follow_up")
        self._pin_followup_crew_log_origin(info)
        # A point span in the run's open turn; an interrupt gets its own from the provider.
        from kiro_crew.tracing import steps as trace_steps

        trace_steps.steered(trace_steps.STEER_FOLLOW_UP, subagent_id=info.id)
        try:
            sel().log_tool_invocation(
                session_key=info.parent_session_key or "",
                source="subagent",
                tool_name="spawn_steer",
                outcome="followup_queued",
                metadata={"subagent_id": agent_id, "queued": len(info.pending_followups)},
            )
        except Exception:
            logger.debug("follow_up_run: SEL audit failed", exc_info=True)
        return True, "queued"

    def _arm_followup_watcher_impl(self, info: SubagentInfo) -> None:
        """Arm the (single) follow-up watcher for *info*'s run.

        The done-callback resets the one-watcher latch AND re-arms when
        messages are still pending: a follow-up can be accepted while the
        previous watcher is inside its final awaits (announcing an expiry) —
        it sees the latch still true and arms nothing, so without the re-arm
        that accepted message would be stranded with no dispatch and no event.
        Not re-armed during shutdown or once the run record is
        gone (removal drops any leftovers deliberately).
        """
        info._followup_watcher = True
        run_id = info.id
        run_info = info  # narrowed local: mypy loses the None-narrow in closure defaults
        task = asyncio.create_task(self._manager._deliver_followups(info))
        self._manager._followup_watchers[run_id] = task
        self._manager._followup_watcher_parents[run_id] = info.parent_session_key
        self._manager._followup_watcher_infos[run_id] = info

        def _done(t: "asyncio.Task", _id: str = run_id, _info: SubagentInfo = run_info) -> None:
            self._manager._followup_watchers.pop(_id, None)
            self._manager._followup_watcher_parents.pop(_id, None)
            self._manager._followup_watcher_infos.pop(_id, None)
            _info._followup_watcher = False
            if not t.cancelled() and t.exception() is not None:
                logger.warning("follow_up watcher for %s failed", _id, exc_info=t.exception())
                return
            if (
                not t.cancelled()
                and _info.pending_followups
                and not self._manager._shutting_down
                and _id in self._manager._agents
            ):
                self._manager._arm_followup_watcher(_info)

        task.add_done_callback(_done)

    async def _deliver_followups_impl(self, info: SubagentInfo) -> None:
        """Watch run *info* until its turn completes, then dispatch the queue.

        DELIBERATELY a per-run poller rather than a hook in ``_run``'s
        finalization: completion is reached from many terminal paths (normal,
        error, timeout, cancel-recovery, reaper), all guarded by a carefully
        ordered 3-guard finally — a watcher observes the outcome without
        adding a new obligation to any of them. Waits for the run's task to be
        popped from ``self._tasks`` too, so teardown (session release) has
        finished before the continuation tries to reuse the conversation; any
        residual ``conversation_busy`` gets a bounded retry.

        OUTCOME-AWARE: a run the user explicitly STOPPED does not get its
        follow-ups dispatched — resurrecting work the user killed is the
        opposite of "the correction can wait" (``followup_suppressed`` audit).
        Other non-success terminals (error, timeout) still dispatch: the
        continuation runs with the conversation's context, so "fix what just
        broke" is a legitimate follow-up.

        NEVER SILENT: the spawn_steer reply promised the parent a completion
        event, so every path that cannot deliver one from a real continuation
        (suppressed, expired, dispatch failure) announces a SYNTHETIC failure
        completion event through the normal ``_on_done`` path — the parent
        must not wait forever on an event that is not coming.

        Hard-bounded and manager-owned: gives up at the run's captured timeout
        plus a margin, and the task is registered in ``_followup_watchers`` so
        ``cancel_all()`` cancels it — a watcher must never dispatch a fresh
        run into a shutting-down gateway.
        """
        # A follow-up can be queued before `_run_impl` captures this run's
        # deadline, while spawn approval or a queued start still holds the run.
        # Timing from the manager default at that point starts this clock ahead
        # of the run's own and can expire the message while the run is still
        # inside its deadline. Polling is already this watcher's ownership
        # model; shutdown cancels the manager-owned task, and a terminal run
        # needs no capture to dispatch.
        # A captured deadline can be 0 (none), so the capture's own mark is read beside
        # the value: waiting on a nonzero value alone would start this clock at once
        # while the default is 0, ahead of a run that captures a deadline set meanwhile.
        while not (info._deadline_captured or info.timeout_secs) and not info.done:
            await asyncio.sleep(self._manager._FOLLOWUP_POLL_SECS)
        # Re-read each poll: a wait for a usage limit's reset moves ``timeout_secs`` out.
        started = time.monotonic()
        finished_at: float | None = None
        expired = False
        while True:
            if info.done and info.id not in self._manager._tasks:
                break
            now = time.monotonic()
            grace = self._manager._FOLLOWUP_TEARDOWN_GRACE_SECS
            if info.done and finished_at is None:
                finished_at = now
            # A run with a deadline is given it plus the grace. A run with none is
            # waited for as long as it runs (the watcher is manager-owned and
            # ``cancel_all()`` ends it); once it is done its teardown gets the same
            # grace, so a task entry that is never popped cannot keep the watcher.
            window = info.timeout_secs
            if window:
                expired = now >= started + window + grace
            elif finished_at is not None:
                expired = now >= finished_at + grace
            if expired:
                break
            await asyncio.sleep(self._manager._FOLLOWUP_POLL_SECS)
        if expired:
            dropped = list(info.pending_followups)
            logger.warning(
                "follow_up watcher for %s timed out before the run completed — "
                "%d queued message(s) dropped",
                info.id,
                len(dropped),
            )
            self._manager._audit_followup(info, "followup_expired")
            await self._manager._announce_followup_failure(
                info,
                "follow_up expired: the run never completed within its timeout "
                "window; the queued follow-up message(s) were dropped",
                messages=dropped,
            )
            # Drop ONLY what was just reported dropped, and only AFTER the
            # announce settled — clearing first meant a shutdown cancelling
            # this task mid-announce left the queue empty for cancel_all()'s
            # sweep, so the messages vanished with no event. The slice keeps
            # anything queued while we were announcing (the done-callback
            # re-arms for it).
            info.pending_followups = info.pending_followups[len(dropped) :]
            return
        # SNAPSHOT, do not drain: messages stay in ``pending_followups`` until
        # their outcome is SETTLED (dispatched, or their failure announced).
        # An eager drain lost messages when shutdown landed mid-await — e.g.
        # during a conversation_busy retry sleep — because cancel_all() saw an
        # empty queue, cancelled this task, and nothing was ever announced.
        # Appends only ever happen at the tail, so removing the first
        # ``len(messages)`` entries at settlement drops exactly this snapshot
        # and preserves anything queued while we were dispatching.
        messages = list(info.pending_followups)
        if not messages:
            return

        def _settle() -> None:
            info.pending_followups = info.pending_followups[len(messages) :]

        if info.user_stopped:
            logger.info("follow_up for %s suppressed — the user stopped the run", info.id)
            self._manager._audit_followup(info, "followup_suppressed")
            _settle()
            await self._manager._announce_followup_failure(
                info,
                "follow_up suppressed: the user stopped this run, so its queued "
                "follow-up message(s) were NOT dispatched",
                messages=messages,
            )
            return
        if self._manager._shutting_down:
            # Leave the queue intact: cancel_all()'s shutdown sweep owns the
            # announce-and-drop for pending messages.
            return
        # Where the run ran, as every other continuation caller passes it: an empty
        # cwd resolves to the pool project. Read off the loop (state.json, a probe).
        from asyncio import to_thread

        cwd = await to_thread(self._manager.recorded_cwd, info.id)
        if self._manager._shutting_down:
            return
        task = "\n\n---\n\n".join(messages)
        # The one continuation runs every message, so it follows the chat's mode only when the
        # run and each asker did. The state is the one the steer route's context named.
        from kiro_crew.dashboard import deny_override

        follows = all(getattr(m, "follows_chat_mode", False) is True for m in messages)
        asked = [getattr(m, "approve_for_me", False) for m in messages]
        afm = info._approve_for_me and all(on is None or on is True for on in asked)
        from kiro_crew.shared_crew.turn_sender import of_follow_ups

        senders = of_follow_ups(info, messages)
        chat_state = deny_override.SPAWN_DASHBOARD_STATE.get()
        # A continuation run executes on its root conversation, so the follow-up is a
        # continuation of the root: dispatched by the root id, it shares the root's busy
        # check and claim instead of keying its own.
        conversation_id = (
            self._persistence.subagent_id_from_conversation_key(info.conversation_key or "")
            or info.id
        )
        # By the root id the dispatch would not claim the run it follows up, and a
        # dashboard retry of that run checks only that run's own claim (claim_retry).
        # So the follow-up claims it as well, as a continuation by its id does, and
        # settles it with the dispatch's outcome: a retry and a follow-up of one run
        # stay mutually exclusive whichever comes first.
        followed: SubagentInfo | None = None
        child: SubagentInfo | None = None
        err = ""
        if conversation_id != info.id and self._manager._agents.get(info.id) is info:
            followed, child = self._manager._claim_continuation(
                info.id, task, info.parent_session_key
            )
            if child is not None:
                followed = None  # refused: the claim belongs to whoever holds it
                err = str(child.error or "")
        attempts = self._manager._FOLLOWUP_BUSY_RETRIES if child is None else 0
        # Only a dispatch in flight counts as a start of unknown outcome. A cancel in the
        # sleep between busy attempts settles with the last refusal, which releases the
        # claim, so a later retry of the followed-up run is not refused for nothing.
        raised = False
        from kiro_crew.messaging import owner_grants

        # A follow-up a non-owner's turn steered in keeps the run's mark.
        withheld = owner_grants.DISPATCH_WITHHELD.set(owner_grants.withheld_of(info))
        try:
            # Finalization may hold the conversation for a beat after the task is
            # popped (shielded report); retry a bounded number of times.
            for _attempt in range(attempts):
                raised = True
                with deny_override.spawn_mode(
                    chat_state,
                    follows,
                    senders,
                    approve_for_me=afm,
                    askers=info._approve_for_me_askers,
                ):
                    child = await self._manager.continue_conversation_async(
                        conversation_id,
                        task,
                        parent_session_key=info.parent_session_key,
                        agent=info.agent,
                        cwd=cwd,
                        # The run's own turn budget, as a restart resume and a retry pass it.
                        max_turns=info.max_turns,
                        # The turn that asked for this follow-up, pinned when it was
                        # queued. This dispatch runs after the continued run finished, so
                        # the asking ordinal is not readable here. Several queued messages
                        # merge into one continuation, and the pin holds one turn, so for
                        # a merged dispatch this is the turn that asked LAST; each
                        # individual ask is recorded at its own turn as `subagent/steered`.
                        _crew_log_asked=getattr(info, "_crew_log_followup_asked", None),
                        # Dispatched by the root id, it is still another turn of THIS run:
                        # its launch settings (model, effort, silence) are this run's, not
                        # the root's.
                        _settings_from=info.id if conversation_id != info.id else "",
                        # As the pin above: the place of the one that asked last.
                        _live_place=getattr(messages[-1], "live_place", None),
                    )
                raised = False
                err = "spawn_failed" if child is None else str(getattr(child, "error", "") or "")
                if not err.startswith("conversation_busy"):
                    break
                await asyncio.sleep(self._manager._FOLLOWUP_BUSY_RETRY_SECS)
        finally:
            owner_grants.DISPATCH_WITHHELD.reset(withheld)
            if followed is not None:
                # Held only when the claim above was granted; a refused claim is its holder's.
                self._manager._settle_continuation(info.id, followed, child, raised=raised)
        if err:
            logger.warning("follow_up delivery for %s failed: %s", info.id, err.split(":", 1)[0])
            self._manager._audit_followup(info, "followup_failed")
            _settle()
            # continue_conversation's typed failures are already done
            # SubagentInfo records — announce the real one when we have it.
            if child is not None:
                await self._manager._announce_followup_failure(info, "", failure_info=child)
            else:
                await self._manager._announce_followup_failure(
                    info, f"follow_up dispatch failed: {err}"
                )
        else:
            self._manager._audit_followup(info, "followup_dispatched")
            _settle()

    async def _announce_followup_failure_impl(
        self,
        info: SubagentInfo,
        reason: str,
        failure_info: SubagentInfo | None = None,
        messages: list | None = None,
    ) -> None:
        """Deliver a SYNTHETIC failure completion event for an undeliverable
        follow-up, through the same ``_on_done`` path as real completions.

        Best-effort by design (a notification about a failure must not itself
        take anything down), but never silent-by-default: without this the
        parent — told by spawn_steer that a completion event would arrive —
        blocks its plan on an event that only ever existed in SEL logs.
        ``messages`` labels the synthetic event when the queue was already
        drained by the caller (the expiry path clears before announcing so a
        later watcher cannot resurrect messages reported dead).
        """
        if self._manager._on_done is None:
            return
        label_msgs = messages if messages is not None else info.pending_followups
        # The label joins the RAW messages and redacts the JOIN before any
        # bound: bounding first can split a credential at a cut into fragments
        # no redaction regex matches, and redacting per message would blind the
        # multi-line PEM pattern to a key whose header and footer sit in
        # DIFFERENT messages. The budget scales with the message count,
        # matching the former 120-chars-per-message cap.
        followup_label = _redact("; ".join(label_msgs))[: 120 * len(label_msgs)]
        synthetic = failure_info or SubagentInfo(
            id=self._manager._mint_agent_id(),
            task=f"[follow_up of run {info.id}] " + (followup_label or "queued follow-up"),
            done=True,
            parent_session_key=info.parent_session_key,
            error=reason,
        )
        try:
            await self._manager._on_done(synthetic)
        except Exception:
            logger.warning("follow_up failure announce for %s failed", info.id, exc_info=True)

    def _audit_followup_impl(self, info: SubagentInfo, outcome: str) -> None:
        try:
            sel().log_tool_invocation(
                session_key=info.parent_session_key or "",
                source="subagent",
                tool_name="spawn_steer",
                outcome=outcome,
                metadata={"subagent_id": info.id},
            )
        except Exception:
            logger.debug("follow_up audit failed", exc_info=True)

    def _release_prefix(self, conv_id: str) -> Any:
        """The on-loop half of a release, shared by both entry points.

        Returns ``(False, detail)`` when the release is refused, otherwise
        ``(sid, provider_label, original)`` after the ``SessionMap`` and TTL
        registry have forgotten the conversation. No await happens inside it, so
        the busy check and ``forget_conversation`` commit together, BEFORE the disk
        demote (the ``SessionMap`` must only be touched on the loop).
        """
        # Not an ``_impl``, so it keeps this module's globals: import here.
        from ..subagent import PROVIDER_LABEL_DEFAULT

        conv_key = f"subagent:{conv_id}"
        busy = self._manager._conversation_busy(conv_key)
        if busy is not None:
            if busy._state_writer_abandoned:
                return (
                    False,
                    f"conversation_busy: run {busy.id} is still settling a state write",
                )
            if busy.done and busy.process_stop_unconfirmed:
                return (
                    False,
                    f"conversation_busy: run {busy.id}'s process was not confirmed stopped",
                )
            if busy.done:
                return False, f"conversation_busy: run {busy.id} is still closing its session"
            return False, f"conversation_busy: run {busy.id} is in flight"
        provider_label = (
            self._manager._sessions.conversation_provider(conv_key) or PROVIDER_LABEL_DEFAULT
        )
        sid = self._manager._sessions.forget_conversation(conv_key)
        self._manager._conversations.pop(conv_key, None)
        original = self._manager._agents.get(conv_id)
        if original is None:
            original = next(
                (info for info in self._manager._report_owners.values() if info.id == conv_id),
                None,
            )
        return sid or "", provider_label, original

    def _release_forget_live_state(self, conv_id: str, original: SubagentInfo | None) -> None:
        # After the demote, never before: while a live-state entry exists
        # ``update_state`` writes into it, so forgetting it first would send the
        # demote to disk instead.
        if original is not None:
            self._manager._run_events._forget_finished_live_state(original)
        else:
            self._persistence.forget_live_run_state(conv_id)

    @staticmethod
    def _release_answer(sid: str, provider_label: str, disposed: bool) -> tuple[bool, str]:
        """What a release answers once both halves have run.

        ``not_disposed`` keeps ``ok`` true: Crew did forget the conversation and
        demote ``keep``. It only says the backend's session was not deleted, so
        a later continue may still resume it. Nothing here deletes a store that
        Crew does not own.
        """
        if not sid:
            return False, "conversation_gone: nothing to release"
        if not disposed:
            return True, (
                f"not_disposed: Crew forgot this conversation, but its {provider_label} "
                "session was not deleted, so a later continue may still resume it"
            )
        return True, "released"

    @staticmethod
    def _release_disk_sync(conv_id: str, sid: str, provider_label: str) -> bool:
        """The disk half of a release: demote ``keep``, then delete session files.

        Returns whether the session files were disposed (``True`` when there
        was no sid to dispose). A backend whose store has no delete route here,
        a Claude session with no trusted recorded cwd, or a Codex session with no
        trusted recorded store answers ``False`` and the caller reports
        ``not_disposed`` instead of ``released``. A KAS session answers
        ``False`` too: its delete is queued by the prune, not here. So does a
        session another run folder holds, which a continue of that run resumes:
        the prune of the last folder recording it deletes it.

        Demoting the persisted source of truth matters: with the disk fallback in
        place, a stale ``keep=True`` would re-warm the continuable cache after
        release and resurrect the conversation on the next restart's registry
        rebuild. Each step is best-effort. On a worker thread (the event-loop
        entry, :meth:`release_conversation_async_impl`) ``update_state`` takes the
        per-agent state lock like every other pool writer.
        """
        # Not an ``_impl``, so it keeps this module's globals: import at call
        # time, which also keeps ``patch.object(subagent, ...)`` effective.
        from ..agent_sdk.backends import ACP_BACKEND_KAS
        from ..agent_sdk.claude_transcripts import is_claude_provider_label
        from ..agent_sdk.codex_transcripts import is_codex_provider_label
        from ..subagent import _cleanup_session_files_sync, logger, update_state

        try:
            update_state(conv_id, keep=False)
        except Exception:
            logger.debug("release: failed to demote state for %s", conv_id, exc_info=True)
        if not sid:
            return True
        try:
            if provider_label == ACP_BACKEND_KAS:
                # A KAS record is deleted on a later cleanup tick, not here, and a
                # continue may still resume it until then. The prune queues that
                # delete once no other run folder holds it back, as any could resume it.
                return False
            from ..subagent_persistence import (
                _CleanupIdentitySweepReader,
                _held_elsewhere,
                _subagents_dir,
                trusted_cleanup_identity_record,
            )

            # Claude Code files a transcript under its working directory, and
            # codex under the CODEX_HOME its child ran with, so each delete, and
            # which store another folder must name to hold it, needs what the
            # gateway recorded for this session.
            record = trusted_cleanup_identity_record(conv_id, sid, f"subagent:{conv_id}")
            cwd = str((record or {}).get("cwd") or "")
            codex_home = str((record or {}).get("codex_home") or "")
            root = _subagents_dir()
            reader = _CleanupIdentitySweepReader(root)
            identity = (sid, provider_label, cwd, codex_home)
            # With no run folder at all, none holds it.
            if root.is_dir() and _held_elsewhere(identity, reader.agent_dir(conv_id), reader):
                return False
            if is_claude_provider_label(provider_label) or is_codex_provider_label(provider_label):
                return bool(
                    _cleanup_session_files_sync(sid, provider_label, cwd=cwd, codex_home=codex_home)
                )
            return bool(_cleanup_session_files_sync(sid, provider_label))
        except Exception:
            logger.debug("release_conversation: file cleanup failed", exc_info=True)
            return False

    def release_conversation_impl(self, conv_id: str) -> tuple[bool, str]:
        """Release conversation *conv_id*: forget the sid and delete files.

        Refuses (``conversation_busy``) while a run is in flight. Returns
        ``(ok, detail)``. Runs its disk I/O on the CALLING thread, so event-loop
        callers use :meth:`release_conversation_async_impl` instead.
        """
        prefix = self._release_prefix(conv_id)
        if prefix[0] is False:
            return prefix
        sid, provider_label, original = prefix
        disposed = self._release_disk_sync(conv_id, sid, provider_label)
        self._release_forget_live_state(conv_id, original)
        return self._release_answer(sid, provider_label, disposed)

    async def release_conversation_async_impl(self, conv_id: str) -> tuple[bool, str]:
        """:meth:`release_conversation_impl` for event-loop callers.

        The on-loop half (:meth:`_release_prefix`) runs first; the ``keep``
        demote and the session-file unlink loop then run on a worker thread.

        The conversation is HELD until that worker lands, through the same
        ``_abandoned_state_writers`` record a run's detached writers use: while it
        is held, ``_conversation_busy`` answers ``conversation_busy`` (retryable).
        Without the hold a continuation arriving mid-release would re-seed the sid
        from ``state.json`` (still ``keep=True``), promote it, and then have its
        session files deleted under it. The worker is shielded, so cancelling the
        caller (an aiohttp client disconnect, reaper shutdown) neither stops nor
        un-holds it: the release already committed on the loop, it finishes, and
        the worker's own done-callback releases the hold.

        A continuation the gate deferred is accepted work held only by the task
        store (no ``_agents`` record, no ``_queue`` entry), which
        ``_conversation_busy`` cannot see; it holds the conversation the same way,
        so it is read here, off the loop, before the on-loop half commits. A store
        that cannot be read refuses too: the release cannot be undone. The same
        hold covers that read, so a continuation arriving while it awaits is told
        ``conversation_busy`` instead of being promoted and then released; it is
        dropped right before the on-loop half, which then sees only other holders.
        """
        from kiro_crew.subagent_manager.admission import QueuedReadUnavailable

        writers = self._manager._abandoned_state_writers
        probe_hold: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        writers.setdefault(conv_id, set()).add(probe_hold)
        try:
            queued = await self._manager._admission.taskq_conversation_pending_id_async(
                f"subagent:{conv_id}"
            )
        except QueuedReadUnavailable:
            return False, "conversation_busy: the task queue is unreadable; retry shortly"
        finally:
            probe_hold.set_result(None)
            held = writers.get(conv_id)
            if held is not None:
                held.discard(probe_hold)
                if not held:
                    del writers[conv_id]
        if queued:
            return False, f"conversation_busy: run {queued} is in flight"
        prefix = self._release_prefix(conv_id)
        if prefix[0] is False:
            return prefix
        sid, provider_label, original = prefix
        worker: asyncio.Future[Any] = asyncio.ensure_future(
            asyncio.to_thread(self._release_disk_sync, conv_id, sid, provider_label)
        )
        self._manager._abandoned_state_writers.setdefault(conv_id, set()).add(worker)

        def _settled(fut: "asyncio.Future[Any]", _mgr: Any = self._manager) -> None:
            writers = _mgr._abandoned_state_writers.get(conv_id)
            if writers is not None:
                writers.discard(fut)
                if not writers:
                    del _mgr._abandoned_state_writers[conv_id]
            self._release_forget_live_state(conv_id, original)
            # Retrieve it so a failure never surfaces as "exception was never
            # retrieved"; the disk half already logs its own best-effort misses.
            if not fut.cancelled() and fut.exception() is not None:
                logger.debug("release: disk half failed for %s: %r", conv_id, fut.exception())

        worker.add_done_callback(_settled)
        disposed = await asyncio.shield(worker)
        return self._release_answer(sid, provider_label, disposed)

    async def _sweep_conversations_async_impl(self, now: float) -> None:
        """Reaper hook: expire continuable conversations idle past TTL.

        Each expired conversation is released through
        :meth:`release_conversation_async_impl`, so its disk I/O is off-loop.

        Every release awaits, and a conversation can be continued or released
        while it does, so each entry's timestamp is re-read from the live
        registry right before its expiry check rather than taken from a snapshot.
        The reaper passes a ``time.monotonic()`` reading, the clock the registry
        holds, so a wall-clock step cannot expire every conversation at once.
        """
        for conv_key in list(self._manager._conversations):
            last_used = self._manager._conversations.get(conv_key)
            if last_used is None or now - last_used < _CONVERSATION_TTL_SECS:
                continue
            if self._manager._conversation_busy(conv_key) is not None:
                self._manager._conversations[conv_key] = now  # active — refresh
                continue
            conv_id = self._persistence.subagent_id_from_conversation_key(conv_key)
            if conv_id is None:
                logger.warning("Dropping malformed conversation registry key %r", conv_key)
                self._manager._conversations.pop(conv_key, None)
                continue
            _ok, detail = await self._manager.release_conversation_async(conv_id)
            if detail.startswith("conversation_busy"):
                # A concurrent release may have dropped the key while this one
                # awaited; refresh only a conversation that is still registered.
                if conv_key in self._manager._conversations:
                    self._manager._conversations[conv_key] = now
                continue
            logger.info(
                "Conversation %s expired after %ds idle: %s",
                conv_id,
                _CONVERSATION_TTL_SECS,
                detail,
            )

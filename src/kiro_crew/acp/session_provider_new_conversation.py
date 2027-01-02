"""A fresh conversation on the same warm runtime: ``AcpSessionProvider.new_conversation``.

Each function here whose first parameter is ``self`` is an ``AcpSessionProvider``
method: the class binds it by name, so it reads and writes the provider's own
state on the instance, and a patch of the method on the class or on an instance
reaches every caller.

Instance fields written: ``_handle``, ``_resumed_flag``.

Instance fields read: ``_handle``, ``_harness_options``, ``_runtime``,
``_session_agent``, ``_session_crew_agent``, ``_session_key``,
``_session_member_context``, ``_shared_runtime``, ``kas_memory_mode``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from kiro_crew.acp.client import DEFAULT_MODEL, AcpError, AcpProcessDied
from kiro_crew.acp.session_provider_shared import teardown_confirmed
from kiro_crew.acp.types import ACP_BACKEND_KAS, ACP_BACKENDS_SESSION_EVICTION
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.kas_registry_loopback import host_is_registry_governed

if TYPE_CHECKING:
    from kiro_crew.acp.session_provider import AcpSessionProvider

#: The provider's logger, so this method's records stay under the provider's name.
logger = logging.getLogger("kiro_crew.acp.session_provider")


async def new_conversation(
    self: AcpSessionProvider,
    *,
    member_session_key: str = "",
    channel_id: str = "",
    end_old_in_background: bool = False,
) -> None:
    """Reset to a fresh conversation on the SAME warm runtime (kiro path).

    The cheap clean-slate reuse primitive a warm worker pool relies on for a
    backend on the shared runtime; a backend on its own ``AcpClient`` has
    ``AcpClient.new_conversation`` instead. Create a brand-new ``session/new``
    on the *already-running* kiro-cli process (paying only session/new + the
    MCP-init drain), then destroy the old session so its context/transcript
    and MCP children are freed on the shared process. This SKIPS the expensive
    parts of a cold start — subprocess spawn + the ACP ``initialize`` handshake
    — which is exactly what makes pooled reuse faster than teardown+respawn.

    If the runtime is dead there is nothing warm to reuse; the caller (pool)
    detects that via ``is_alive()``/``is_process_alive()`` and replaces the
    worker, so this raises rather than silently respawning a new process here
    (the runtime is owned by this provider's lifecycle, not recreated in place).

    Reuse is only cheap where the old session actually GOES AWAY, so this is
    gated on ``ACP_BACKENDS_SESSION_EVICTION``. The whole primitive rests on
    the ``old.destroy()`` below reclaiming the previous session's context and
    MCP children on the shared process; on a backend whose teardown does not
    evict, that call returns having freed nothing and each reset leaves one
    more resident session behind. Nothing downstream collects them: such a
    backend is off the eviction path by construction, and a recycle rule that
    measures a narrower scope than where the sessions live never sees the
    growth, so only the age ceiling ever reaps it. Refusing BEFORE creating
    anything is what makes this safe --
    ``WorkerPool.reset`` already treats an exception here as "no cheap path"
    and falls back to a hard ``SessionManager.reset``, which is slower but
    correct for every backend.

    ``end_old_in_background`` (a workflow pool worker) returns once the fresh
    session is committed and ends the old one in a task: the fresh handle's queue
    is its own session id, so nothing the old session answers reaches the next
    task, and the next task does not wait for the engine to answer
    ``_kiro/session/delete``, which a busy shared engine timed out at 5 s, 75
    times in one 1000-step run. Every other caller waits for the end, as before.
    """
    # A plain membership test, with no sentinel handling: kiro's own backend
    # id IS the empty string (``ACP_BACKEND_KIRO = ""``), so an unset
    # ``acp_backend`` is not a value awaiting resolution -- it already reads as
    # the member this set admits. Every other value, including one no harness
    # registered, is refused, which is the fail-closed direction.
    if self.backend not in ACP_BACKENDS_SESSION_EVICTION:
        # Raise before the fresh session/new: the caller's hard-reset
        # fallback is the correct path, and creating a session first would
        # leak the very session this refusal exists to prevent.
        raise AcpError(
            f"backend {self.backend!r} does not evict sessions on teardown, so "
            "warm conversation reuse would accumulate resident sessions -- "
            "use the hard-reset path instead"
        )
    from kiro_crew.ssh_auth_sock_consent import refuse_outdated_coder_env

    await refuse_outdated_coder_env(self._runtime)
    if self.close_leaves_mcp_servers:
        # Every caller turns this refusal into a kill and respawn, which ends
        # the closed sessions' MCP servers with the process.
        raise NotImplementedError(
            "codex leaves a closed session's MCP servers running, so a fresh "
            "conversation needs a new process"
        )
    if self.backend == ACP_BACKEND_KAS and host_is_registry_governed():
        # The fresh session would sit beside the old one on this process, and the
        # registry loopback site refuses a process that hosts two sessions.
        raise NotImplementedError(
            "under an MCP registry a KAS process hosts one session, so a fresh "
            "conversation needs a new process"
        )
    if not self._runtime.is_alive():
        raise AcpProcessDied("Runtime is not alive — cannot start a new conversation")
    old = self._handle
    # Create the fresh session BEFORE destroying the old one so a failure
    # leaves the provider still pointing at a usable handle (no window where
    # self._handle references a terminated session).
    # A member DM's dispatch mount and a channel session's channel ride every
    # session start (``AcpProvider._member_session_key`` / ``_owning_channel_id``),
    # so a chat's fresh conversation carries the ones its cold start passed.
    # The fresh session keeps the batch kind the old one was projected for.
    from kiro_crew.agent_sdk.kas_project_hooks import person_turn_claim

    with person_turn_claim(getattr(old, "kas_folder_hooks_projected", False) is True):
        new_handle = await self._runtime.create_session(
            # On, the session's own folder; off, the runtime's, as on main.
            cwd=self._work_dir if runtime_fabric_on() else self._runtime._work_dir,
            agent=getattr(self, "_session_agent", "") or self._runtime._agent or None,
            crew_agent=getattr(self, "_session_crew_agent", None),
            member_context=getattr(self, "_session_member_context", None),
            harness_options=self._harness_options,
            memory_mode=self.memory_mode,
            kas_memory_mode=self.kas_memory_mode,
            session_key=self._session_key,
            member_session_key=member_session_key,
            channel_id=channel_id,
        )
    # Re-apply the configured non-default model to the fresh session. A new
    # session/new reverts to the agent-config default model, so a warm worker
    # configured with a non-default model (via the cold-start set_model in
    # AcpProvider._start_kiro_runtime_impl, recorded on the old handle) would
    # silently run every reused task on the wrong model without this. Mirrors
    # that cold-start handshake: skip the "auto" sentinel (let kiro pick).
    #
    # If the re-apply FAILS we must NOT commit the fresh handle — a
    # wrong-model session would silently run every subsequent pooled step on
    # the default model. Tear the fresh session down and raise so the caller
    # (WorkerPool) performs its hard-reset fallback and the old, correctly
    # configured handle is not destroyed below.
    prior_model = getattr(old, "model", "")
    if isinstance(prior_model, str) and prior_model and prior_model != DEFAULT_MODEL:
        try:
            await new_handle.set_model(prior_model)
        except Exception as exc:
            logger.warning(
                "new_conversation: failed to re-apply model %s to fresh session; "
                "tearing it down and signalling reset",
                prior_model,
                exc_info=True,
            )
            _new_destroy_failed = False
            try:
                await new_handle.destroy()
            except Exception:
                logger.debug(
                    "new_conversation: fresh-session teardown after model "
                    "re-apply failure also failed",
                    exc_info=True,
                )
                _new_destroy_failed = True
            # A destroy that raised or returned with the close unconfirmed
            # (``teardown_confirmed``) leaves the rejected session possibly resident.
            new_sid = getattr(new_handle, "session_id", None)
            if _new_destroy_failed or not teardown_confirmed(self._runtime, new_sid, killed=False):
                # The rejected replacement session may still be resident on KAS.
                # Register it so the pending-close drain loop can close it.
                try:
                    from kiro_crew.bot_chat_app_tools import note_unconfirmed_close

                    note_unconfirmed_close(self._session_key, self._runtime, new_sid)
                except Exception:  # noqa: BLE001
                    logger.warning(
                        "new_conversation: note_unconfirmed_close failed for rejected replacement %s",
                        new_sid,
                        exc_info=True,
                    )
            raise AcpError(f"failed to re-apply model {prior_model} to fresh session") from exc
    elif isinstance(inherited := getattr(old, "inherited_model", ""), str) and inherited:
        # An unpinned KAS session inherits kiro-cli's chat.defaultModel; the
        # fresh session/new is back on KAS's own default, so re-apply it the
        # same way. Not a pin, so a refusal leaves the default and is not fatal.
        try:
            await new_handle.set_model(inherited, inherit=True)
        except Exception:
            logger.warning(
                "new_conversation: failed to re-apply inherited model %s",
                inherited,
                exc_info=True,
            )
    # Accumulated across the swap: the old session's KAS launch snapshots are
    # removed by this provider's shutdown, like the new one's.
    new_handle.kas_launch_snapshots = [
        *getattr(old, "kas_launch_snapshots", []),
        *getattr(new_handle, "kas_launch_snapshots", []),
    ]
    # The fresh conversation is the same worker's, so its record waits as long as
    # the previous one's did.
    new_handle.delete_delay_secs = getattr(old, "delete_delay_secs", 0.0)
    # Still the session the keepalive route's registry holds, if it was.
    new_handle.keepalive_routed = getattr(old, "keepalive_routed", False) is True
    self._handle = new_handle
    self._rewatch_agent_turns()
    old.mcp_session_report().hand_over(new_handle.mcp_session_report())  # its reader follows
    # The fresh session/new restored nothing: a session/load observation from
    # the old handle would make the next turn skip its history replay
    # (``turn_dispatch_gates``) and run on an empty conversation. Same as
    # ``AcpClient.new_conversation``; cleared only once the swap is committed.
    self._resumed_flag = False
    if getattr(self, "_shared_runtime", False):
        new_handle.chat_shared = True
    # The fresh session launched fresh stubs carrying a fresh token, and
    # nothing has named it: an unnamed token is refused, not resolved from
    # the shared runtime's tree. Claim it now, against the session this
    # provider already serves (empty on a worker no session has claimed yet,
    # where rekey() does the naming instead).
    self.reclaim()
    if self.backend == ACP_BACKEND_KAS:
        # KAS's teardown verb deletes the record, and that delete reads the engine's
        # whole session store first: on a large store it outlasts the teardown bound,
        # on the process this provider's next turn runs on. The old session is closed
        # instead and its delete goes to the ``released_sessions`` sweep, due at once
        # (``_release_ending``; an incognito or temporary one is still deleted here).
        old.defer_record_delete = True
    # Awaited (every switch-off call): key and runtime are read after destroy, as on main.
    captured = (self._session_key, self._runtime) if end_old_in_background else None
    ending = _end_replaced_session(self, old, captured)
    if not end_old_in_background:
        await ending
        return
    task = asyncio.ensure_future(ending)
    _ENDING.add(task)
    task.add_done_callback(_ENDING.discard)


#: Replaced sessions still being ended, held so a pending task is not collected.
_ENDING: set[asyncio.Future[None]] = set()


async def _end_replaced_session(
    owner: AcpSessionProvider, old: object, captured: tuple[str, object] | None
) -> None:
    """End *old* on its shared process so its context does not linger (RSS growth).

    Best-effort: a destroy that raised or returned with the close unconfirmed
    (``teardown_confirmed``, the judge every Bot-chat teardown uses) is
    registered for retry, so a later trust revocation finds and closes it.
    """
    _destroy_failed = False
    try:
        await old.destroy()  # type: ignore[attr-defined]
    except Exception:
        logger.debug("new_conversation: old session destroy failed", exc_info=True)
        _destroy_failed = True
    session_key, runtime = captured or (owner._session_key, owner._runtime)
    old_sid = getattr(old, "session_id", None)
    if _destroy_failed or not teardown_confirmed(runtime, old_sid, killed=False):  # type: ignore[arg-type]
        try:
            from kiro_crew.bot_chat_app_tools import note_unconfirmed_close

            note_unconfirmed_close(session_key, runtime, old_sid)
        except Exception:  # noqa: BLE001
            logger.warning(
                "new_conversation: note_unconfirmed_close failed for replaced session %s",
                old_sid,
                exc_info=True,
            )

"""Start a fresh ``AcpClient`` conversation on the live process: ``new_conversation``.

The base client's arm of the fresh-conversation reset (``ClaudeAcpClient`` binds its own,
from :mod:`kiro_crew.acp.client_new_conversation`). Only a member of
``ACP_BACKENDS_CLIENT_NEW_CONVERSATION`` has it; every other backend on its own client
raises ``NotImplementedError`` and is reset by kill and respawn.

Each function here whose first parameter is ``self`` is an ``AcpClient`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_background_launches``, ``_between_turn_credits``,
``_session_id``, ``prompt_unanswered``.

Instance fields read: ``_turn_done``, ``last_prompt_stats``.

The stale compaction-status state is cleared through
:mod:`kiro_crew.acp.stale_compaction`, which owns those fields.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from kiro_crew.acp._dispatch import BackgroundLaunchRecord
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.stale_compaction import clear_stale_compaction_state
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.agent_sdk.backends import (
    ACP_BACKENDS_CLIENT_NEW_CONVERSATION,
    POLICY_ID_BY_BACKEND,
)

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient

logger = logging.getLogger("kiro_crew.acp.client")


async def new_conversation(self: AcpClient) -> None:
    """Replace this idle session with an empty one on the SAME process.

    The new session goes through every start step except ``initialize``, then the old
    one is ended with the harness's teardown verb: on kiro-cli,
    ``_kiro.dev/session/terminate``, after which only the new id answers
    (``kiro/new-conversation-live.jsonl``). The ended session's kiro-cli transcript
    is then deleted, as the runtime deletes a torn-down session's.

    Raises ``NotImplementedError`` outside ``ACP_BACKENDS_CLIENT_NEW_CONVERSATION``,
    whose backends are reset by kill and respawn. A failure while opening the new
    session or ending the old one ends the process, as a failed start does, so the
    next ``ensure_ready`` starts afresh.
    """
    if self.backend not in ACP_BACKENDS_CLIENT_NEW_CONVERSATION:
        backend = POLICY_ID_BY_BACKEND.get(self.backend, self.backend)
        raise NotImplementedError(
            f"the {backend!r} backend has no fresh-conversation reset on its live "
            "process; it is reset by kill and respawn"
        )
    from kiro_crew.ssh_auth_sock_consent import refuse_outdated_coder_env

    await refuse_outdated_coder_env(self)
    old_sid = self._session_id
    if not self.is_ready or not old_sid or not self._turn_done.is_set():
        raise AcpError("no idle session to replace")
    # Lazy: both modules import kiro_crew.acp.client, which imports this module.
    from kiro_crew.acp.runtime import _TERMINATE_TIMEOUT
    from kiro_crew.acp.session_handle_lifecycle import cleanup_transcript_files

    # What the old session left on the client, reset as ``ClaudeAcpClient`` resets it.
    self.last_prompt_stats.reset_context_state()
    self._between_turn_credits = 0.0
    self._background_launches = BackgroundLaunchRecord()
    clear_stale_compaction_state(self)
    self._forget_sent_images()
    self._session_id = None
    try:
        await self._initialize_session(new_session_only=True)
        policy = harness_for(self.backend).teardown
        teardown_id = await self._send_request(policy.method, {"sessionId": old_sid})
        await self._wait_for_response(teardown_id, timeout=_TERMINATE_TIMEOUT)
        self.prompt_unanswered = False
    except BaseException:
        try:
            await self._cleanup_failed_live_spawn()
        finally:
            self._reset_state()
        raise
    await asyncio.to_thread(cleanup_transcript_files, old_sid)
    logger.info("ACP session %s replaced by a fresh conversation %s", old_sid, self._session_id)

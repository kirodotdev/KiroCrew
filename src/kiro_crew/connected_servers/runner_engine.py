"""Attach a runtime to the agent a server runner hosts for its chat.

Called by the start path (``providers.acp_runtime_start``) when the chat's
environment is a server runner pool (:func:`.runner_session.prepare_runner_session`
answered a :class:`~.runner_session.PreparedRunnerSession`): a
:class:`~.runner_session.RunnerSessionRelay` is opened for the runtime, its spawn
starts the pipe to it instead of the harness
(:mod:`kiro_crew.acp.remote_engine`), and it closes once the runtime ends.
Closing it ends only this computer's side: the harness and a turn it runs go on
on the runner.

Approval asks reach this runtime like a local harness's while it is attached.
The chat's approval mode is sent as ``ask``, so an ask that comes while no client
of the person is attached waits for them rather than being answered for them.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from kiro_crew.connected_servers import runner_crew
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.connected_servers.runner_session import PreparedRunnerSession, RunnerSessionRelay

logger = logging.getLogger(__name__)

_END_POLL_SECONDS = 2.0
_SPAWN_WAIT_SECONDS = 900.0
_WATCHERS: set["asyncio.Future[Any]"] = set()
#: Session key -> ``id`` of the runtime piping it to a runner, while that runtime lives,
#: and the runner session it pipes to.
#: A runner chat has no remote workspace on this computer, so this is how the chat's
#: environment read (``attached``) tells a chat already talking to its runner from one
#: still setting up.
_ATTACHED: dict[str, tuple[int, PreparedRunnerSession]] = {}


def attached(session_key: str) -> bool:
    """Whether ``session_key``'s runtime is piped to the agent its runner hosts."""
    return session_key in _ATTACHED


def attached_session(session_key: str) -> PreparedRunnerSession | None:
    """The runner session ``session_key``'s live runtime is piped to, if any."""
    found = _ATTACHED.get(session_key)
    return found[1] if found is not None else None


async def attach_runner_engine(
    runtime: Any, prepared: PreparedRunnerSession, session_key: str
) -> None:
    from kiro_crew.acp.remote_engine import set_remote_engine
    from kiro_crew.agent_sdk.backends import backend_to_stored
    from kiro_crew.session_environment import report_start_stage

    report_start_stage(session_key, "connecting")
    harness = backend_to_stored(str(getattr(runtime, "acp_backend", "") or ""))
    relay = RunnerSessionRelay(prepared, harness, contract.MODE_ASK)
    if not prepared.wire_key:
        # A shared folder's sessions keep their tools on this computer: one Kiro Crew
        # per lease would hold several people's work and sign-ins.
        if await runner_crew.tools_stay_here(session_key, prepared.server_id, prepared.lease_id):
            relay.tools_here = True
        else:
            relay.policy = await asyncio.to_thread(runner_crew.policy_files)
    await relay.start()
    set_remote_engine(runtime, relay)
    _ATTACHED[session_key] = (id(runtime), prepared)
    report_start_stage(session_key, "starting_agent")

    async def close_when_ended() -> None:
        # Started before the spawn: wait for the process to exist (a spawn that
        # never happens closes it after a while), then for it to end.
        waited = 0.0
        while getattr(runtime, "_process", None) is None and waited < _SPAWN_WAIT_SECONDS:
            await asyncio.sleep(_END_POLL_SECONDS)
            waited += _END_POLL_SECONDS
        while runtime.is_alive():
            await asyncio.sleep(_END_POLL_SECONDS)
        if _ATTACHED.get(session_key, (None,))[0] == id(runtime):
            del _ATTACHED[session_key]
        with contextlib.suppress(Exception):
            await relay.close()

    watcher = asyncio.ensure_future(close_when_ended())
    _WATCHERS.add(watcher)
    watcher.add_done_callback(_WATCHERS.discard)


__all__ = ["attach_runner_engine", "attached", "attached_session"]

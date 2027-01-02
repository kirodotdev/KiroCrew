"""The switch-on half of :mod:`kiro_crew.mcp_gateway.stub_fallback`.

With the runtime fabric on, one engine process hosts several sessions, so the pid
mapping cannot name the session of a control plane the stub runs itself: only the
session token can. The gateway's own launch drops every inherited loader and
interpreter key (``daemon/launch.py`` ``env_target_resolver``) before it judges the
launch. The direct launch does the same, so an inherited ``LD_LIBRARY_PATH`` or
``PYTHONHASHSEED`` does not cost the session its token.

An install whose Python starts only with one of those keys (a shared ``libpython``
found through ``LD_LIBRARY_PATH``) keeps them all and runs without the token, as
main does: the token never enters an env that holds an inherited one.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import subprocess
from typing import Awaitable, Callable, Mapping, Sequence

from kiro_crew import platform_compat
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV

#: How long the trial start may take. One that is still running then has loaded its
#: interpreter, so a slow host is not read as a start that fails.
_TRIAL_START_SECS = 10.0


def pooled_launch_env(
    server: str, env: Mapping[str, str], declared: Mapping[str, str]
) -> dict[str, str]:
    """*env* as the gateway would start *server*: no inherited loader or interpreter key.

    A key the server's own config declares stays, and still costs the token. Kiro
    Crew's UTF-8 pinning holds its pinned value, as the gateway sets it on every
    backend. A server that is not Kiro Crew's own keeps *env* unchanged.
    """
    # Deferred: every stub loads this module, and few of them launch their server.
    from kiro_crew.env import _SPEC_ENV_DENIED_PREFIXES
    from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS

    if server not in KIROCREW_BIN_MCP_SERVERS:
        return dict(env)
    pinned = platform_compat._UTF8_PROCESS_ENV
    return {
        key: value if key in declared else pinned.get(key, value)
        for key, value in env.items()
        if key in declared or key in pinned or not key.upper().startswith(_SPEC_ENV_DENIED_PREFIXES)
    }


class TrialDue(Exception):
    """``fallback_exec`` needs a trial start first (:func:`startable_env`)."""

    def __init__(self, args: argparse.Namespace, argv: list[str], env: dict[str, str]) -> None:
        super().__init__(argv[0])
        self.stub_args, self.argv, self.env = args, argv, env


async def serve(amain: Callable[[], Awaitable[int]]) -> int:
    """Run the stub (*amain*); a fallback whose launch needs a trial is tried here, on the
    running loop, and then started, unless the stub was told to stop meanwhile."""
    try:
        return await amain()
    except TrialDue as raised:
        due = raised
    stop_event = getattr(due.stub_args, "stop_event", None) or asyncio.Event()
    due.stub_args.trial_status = await _trial_status(due.argv, due.env, stop_event)
    if stop_event.is_set():
        return 0
    from kiro_crew.mcp_gateway import stub_fallback

    stub_fallback.fallback_exec(due.stub_args)
    return 1  # unreachable


async def _trial_status(
    argv: list[str], env: dict[str, str], stop_event: asyncio.Event
) -> int | None:
    """The exit status of the trial *argv*. ``None``: not run at all (no such file), which
    no dropped key changes, or still running at the bound or when *stop_event* is set."""
    try:
        trial = await asyncio.create_subprocess_exec(  # nosemgrep: python.lang.security.audit.dangerous-asyncio-create-exec-audit.dangerous-asyncio-create-exec-audit
            *argv,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=platform_compat._SUBPROCESS_NO_WINDOW,
        )
    except OSError:
        return None
    ends = [asyncio.ensure_future(trial.wait()), asyncio.ensure_future(stop_event.wait())]
    await asyncio.wait(ends, timeout=_TRIAL_START_SECS, return_when=asyncio.FIRST_COMPLETED)
    ends[1].cancel()
    if ends[0].done():
        return trial.returncode
    with contextlib.suppress(ProcessLookupError):
        trial.kill()
    await ends[0]
    return None


def startable_env(
    args: argparse.Namespace,
    argv: Sequence[str],
    clean: dict[str, str],
    inherited: dict[str, str],
    logger: logging.Logger,
) -> dict[str, str]:
    """*clean*, or *inherited* when the server does not start without the keys *clean* lacks.

    *clean* holds the session token and *inherited* does not. Asked only for a server
    the vetting accepted. The trial runs the server's own command with ``--help``,
    which loads the interpreter and every module the servers need and serves nothing;
    it gets no token. ``PYTHONUNBUFFERED`` alone starts no trial: no start needs it.
    It takes seconds, so it is not run here, on the stub's event loop: the first call
    raises :class:`TrialDue`, and :func:`serve` runs it and calls again with its status
    on *args*. *logger* is the stub's, whose name follows how the stub was started.
    """
    dropped = sorted(inherited.keys() - clean.keys() - {"PYTHONUNBUFFERED"})
    if not dropped:
        return clean
    if not hasattr(args, "trial_status"):
        trial_env = {k: v for k, v in clean.items() if k != STUB_SESSION_TOKEN_ENV}
        raise TrialDue(args, [*argv, "--help"], trial_env)
    status = args.trial_status
    if not status:
        return clean
    logger.warning(
        "fallback: %r does not start without the inherited %s (status %s), so it keeps "
        "them and runs without the session token; every tool that reads the session's "
        "policy will answer identity_unattested",
        argv[-1],
        ", ".join(dropped),
        status,
    )
    return inherited

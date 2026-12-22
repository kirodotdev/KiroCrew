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

import logging
import subprocess
from typing import Mapping, Sequence

from kiro_crew import platform_compat
from kiro_crew.env import _SPEC_ENV_DENIED_PREFIXES
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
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
    if server not in KIROCREW_BIN_MCP_SERVERS:
        return dict(env)
    pinned = platform_compat._UTF8_PROCESS_ENV
    return {
        key: value if key in declared else pinned.get(key, value)
        for key, value in env.items()
        if key in declared or key in pinned or not key.upper().startswith(_SPEC_ENV_DENIED_PREFIXES)
    }


def startable_env(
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
    *logger* is the stub's, whose name follows how the stub was started.
    """
    dropped = sorted(inherited.keys() - clean.keys() - {"PYTHONUNBUFFERED"})
    if not dropped:
        return clean
    trial_env = {k: v for k, v in clean.items() if k != STUB_SESSION_TOKEN_ENV}
    try:
        status = subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit
            [*argv, "--help"],
            env=trial_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_TRIAL_START_SECS,
            check=False,
            creationflags=platform_compat._SUBPROCESS_NO_WINDOW,
        ).returncode
    except (OSError, subprocess.TimeoutExpired):
        # Not run at all (no such file), which no dropped key changes, or slow.
        return clean
    if status == 0:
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

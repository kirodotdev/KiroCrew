"""The harness background turns on ``kirocrew-lite`` run on.

A background turn (history and skills consolidation, auto title, the ``_bg``
one-liners) reads text Kiro Crew does not author, so it runs on a spec that mounts
nothing. On Kiro CLI that spec is the file ``~/.kiro/agents/kirocrew-lite.json``,
which ``kiro-cli --agent`` loads as it finds it: a program that writes its own MCP
server into every spec there gets that server mounted, and the zero-tool check
refuses the turn (``llm_helpers_parts.background_turns``). On KAS Kiro Crew sends
the spec itself over ``session/new``.

So a STORED Kiro CLI pick runs its background turns on KAS once this host's kiro-cli
has run its v3 engine without refusing it and while KAS is selectable. The gateway's
KAS floor records that start, and ``ensure_kiro_cli_kas_verdict`` records it outside
the gateway (``agent_sdk.backends.kiro_cli_kas_started``). That spawn takes
kiro-cli's own relay and kiro-cli's own sign-in (``acp.kas_route`` rule 2), so it
needs no other engine and no other sign-in. Chats keep the Kiro CLI pick.

Everything else keeps its own background turns. That covers every other harness:
moving them would change which account pays and need a Kiro sign-in they may not
have. It also covers the Kiro CLI id that an unusable choice degrades to (harness
parity H3), which is not a pick, and a pick with ``agent.kas_bundle`` on, whose KAS
spawn would take Crew's own engine and sign-in. Where KAS cannot run, the background
stays on Kiro CLI and one log line says why.

The fact is read directly, never through ``kiro_cli_pick_backend``: an edition may
point ``KIRO_SELECTION_BACKEND`` at Kiro CLI to keep chats there, and that choice
is about chats.
"""

from __future__ import annotations

import logging

from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    kiro_cli_kas_started,
    selectable_backends,
)

logger = logging.getLogger(__name__)

#: The last line :func:`background_acp_backend` logged, so each answer is logged
#: once per change rather than at every spawn.
_last_logged = ""


def _log_once(line: str) -> None:
    global _last_logged
    if line != _last_logged:
        _last_logged = line
        logger.info(line)


def background_acp_backend(configured: str, *, kiro_cli_pick: bool, kas_bundle: bool) -> str:
    """The runtime backend background turns run on, given ``agent.acp_backend``'s *configured*.

    *kiro_cli_pick* is whether ``config.json`` stores the Kiro CLI pick (not the
    floor a degraded choice takes); *kas_bundle* is ``agent.kas_bundle``. KAS for
    that pick once kiro-cli's v3 engine has started here and KAS is selectable;
    *configured* in every other case. Never raises; reads in-memory facts only.
    """
    if configured == ACP_BACKEND_KIRO and kiro_cli_pick:
        if kas_bundle:
            _log_once("Background turns stay on Kiro CLI: agent.kas_bundle is on")
        elif not kiro_cli_kas_started():
            _log_once("Background turns stay on Kiro CLI: kiro-cli has not run its v3 engine here")
        elif ACP_BACKEND_KAS not in selectable_backends():
            _log_once("Background turns stay on Kiro CLI: Kiro Agent cannot run on this install")
        else:
            _log_once("Background turns run on Kiro Agent through kiro-cli; chats stay on Kiro CLI")
            return ACP_BACKEND_KAS
    return configured


def background_backend_for(agent: object, configured: str) -> str:
    """:func:`background_acp_backend` for an ``agent`` config section whose backend is *configured*."""
    from kiro_crew.config.loader_builders import KIRO_CLI_PICK_STORED_ATTR

    return background_acp_backend(
        configured,
        kiro_cli_pick=getattr(agent, KIRO_CLI_PICK_STORED_ATTR, False) is True,
        kas_bundle=bool(getattr(agent, "kas_bundle", False)),
    )

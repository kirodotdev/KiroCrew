"""What a runner chat's signed-out error row carries so its card can sign in again.

A chat on a connected Kiro Crew Server's runner (a pool or a shared folder) runs its
harness on the sign-in this computer shared with that server
(``connected_servers.harness_sign_ins``), if any. A turn that ends because that harness
is signed out needs a sign-in here shared with the server, whatever the harness: its row
takes the ``sign_in_required`` kind, never the Kiro sign-in card or kiro-cli's commands,
which would fix this computer's own sign-in and not the server's, and its prose says so.
It names the harness (``harness``, its stored id) and the server (``server``,
``serverName``). A chat on this machine keeps the row it had.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from kiro_crew.dashboard.chat_utils_injected_rows import (
    AUTH_REQUIRED_KIND,
    KIRO_CLI_SIGN_IN_KIND,
    SIGN_IN_REQUIRED_KIND,
)

_sign_in_log = logging.getLogger(__name__)

#: What Claude Code says of a shared token that does not sign in, which the error
#: classifier does not read as a sign-in stop.
_CLAUDE_SIGNED_OUT = re.compile(
    r"oauth\s+token\s+(?:has\s+)?(?:expired|been\s+revoked|was\s+revoked)|please\s+run\s+/login\b",
    re.IGNORECASE,
)
#: Every row kind that says the harness is signed out.
SIGN_IN_KINDS = (AUTH_REQUIRED_KIND, KIRO_CLI_SIGN_IN_KIND, SIGN_IN_REQUIRED_KIND)


def chat_harness(session_key: str) -> Optional[str]:
    """The stored id of the harness *session_key* runs on, or ``None`` when unreadable.

    Asked of the one selection gate, as the slash-command reader asks it: the
    session's own pick, else its Bot's pin, else the member route or the default.
    """
    from kiro_crew.acp_backends import backend_to_stored
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.crewmate_harness import crewmate_backend_pin
    from kiro_crew.members import select_provider_backend, session_backend_pick

    try:
        cfg = KiroCrewConfig.load()
        pick = session_backend_pick(session_key)
        backend = select_provider_backend(
            session_key,
            cfg.agent.member_acp_backend,
            cfg.agent.acp_backend,
            backend_override=pick,
            crew_backend=crewmate_backend_pin(cfg, session_key) if pick is None else None,
            required_pick=None,
        )
    except Exception:  # noqa: BLE001 - the row must still be written
        _sign_in_log.debug("Reading %s's harness failed", session_key, exc_info=True)
        return None
    return backend_to_stored(backend)


def runner_server(session_key: str) -> Optional[tuple[str, str]]:
    """``(server id, server name)`` when *session_key* runs on a connected server's runner.

    Read from the chat's recorded environment choice: a server pool's or a shared
    folder's choice id names its server. ``None`` for a chat on this machine or on
    any other environment, and when the choice cannot be read.
    """
    from kiro_crew.connected_servers import folder_choices, pool_choices, store
    from kiro_crew.session_environment import _choices

    try:
        resolved = _choices().resolve_choice(session_key)
    except Exception:  # noqa: BLE001 - an unreadable choice keeps the plain row
        _sign_in_log.debug("Reading %s's environment failed", session_key, exc_info=True)
        return None
    if resolved is None:
        return None
    choice = resolved[0]
    parsed = pool_choices.parse_choice_id(choice) or folder_choices.parse_choice_id(choice)
    if parsed is None:
        return None
    server_id = parsed[0]
    try:
        row = store.server(server_id)
    except Exception:  # noqa: BLE001 - the id alone still lets the card share again
        row = None
    name = str(row.get("name") or "") if row else ""
    return server_id, name or server_id


def runner_signed_out_text(harness_label: str, server_name: str) -> str:
    """The row's prose for a harness that ran signed out on a server's runner.

    True whether the sign-in shared with the server stopped working or none ever was:
    the harness reports both the same way.
    """
    return (
        f"{harness_label} is signed out on {server_name}: it has no working sign-in "
        f"from you there. Sign in on this computer, share the sign-in with "
        f"{server_name}, then resume."
    )


def sign_in_row(
    session_key: str, text: str, meta: Optional[dict[str, Any]]
) -> tuple[str, Optional[dict[str, Any]]]:
    """``(text, meta)`` for an error row; a runner chat's sign-in row names its server.

    Any other row is returned as it is. Blocking (it reads config and the environment
    choices), so an async caller runs it off the loop.
    """
    kind = (meta or {}).get("kind")
    if kind not in SIGN_IN_KINDS and (kind or not _CLAUDE_SIGNED_OUT.search(text)):
        return text, meta
    server = runner_server(session_key)
    if server is None:
        return text, meta
    from kiro_crew.crewmate_harness import harness_label

    server_id, server_name = server
    out: dict[str, Any] = {
        "kind": SIGN_IN_REQUIRED_KIND,
        "server": server_id,
        "serverName": server_name,
    }
    harness = chat_harness(session_key)
    if harness:
        out["harness"] = harness
    label = harness_label(harness) if harness else "The coding agent"
    return runner_signed_out_text(label, server_name), out


__all__ = [
    "SIGN_IN_KINDS",
    "chat_harness",
    "runner_server",
    "runner_signed_out_text",
    "sign_in_row",
]

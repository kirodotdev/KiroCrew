"""``kirocrew app update`` for a new version that adds permissions.

The gateway answers such an update with what is new instead of doing it
(``apps.update_ask``). This lists it, asks, and sends the same request again with the
answer. ``--approve-permissions`` stands for the yes where nobody can type one. A
command run inside the agent's sandbox gets the list and a refusal: the yes is the
person's. With the sandbox off, a command cannot be told from the person's own.
"""

from __future__ import annotations

import sys
from typing import Any

from kiro_crew import app_lifecycle_client, sandbox_launch_mark
from kiro_crew.apps.update_ask import ASK_CODE, added_lines
from kiro_crew.sandbox_unavailable import agent_confinement_evidence
from kiro_crew.terminal_safe import hidden_as_markers, safe_terminal_line

#: A new version can be published between two answers; after this many the command stops.
_ASKS = 3
#: Characters of a line printed in one part, few enough that ``safe_terminal_line`` keeps
#: all of them when each is written out as an escape.
_PART = 400


def update(
    app_name: str, payload: dict[str, object] | None, *, approved: bool
) -> dict[str, object] | None:
    """The gateway's answer to the update, after the person allowed what it adds.

    Exits when they do not. Otherwise as ``app_lifecycle_client.toggle_app``.
    """
    for asked in range(_ASKS + 1):
        try:
            return app_lifecycle_client.toggle_app(app_name, "update", payload=payload)
        except app_lifecycle_client.AppGatewayError as exc:
            consent = exc.asks.get("consent")
            if exc.code != ASK_CODE or not isinstance(consent, str):
                raise
            if asked == _ASKS:
                break
            _list(app_name, exc.asks)
            if not _allowed(approved):
                sys.exit(1)
            payload = {**(payload or {}), "permissionsConsent": consent}
    raise app_lifecycle_client.AppGatewayError(
        "the app's new version kept changing while this ran; nothing was updated"
    )


def _list(app_name: str, asks: dict[str, Any]) -> None:
    version = hidden_as_markers(safe_terminal_line(str(asks.get("version", ""))))
    print(f"{safe_terminal_line(app_name)} {version} can also:")
    added = asks.get("added")
    for line in added_lines(added if isinstance(added, dict) else {}):
        # A line that starts with a space goes on with the entry above it. A long one is
        # printed in parts: the yes covers all of it, and one part is never cut.
        dash = "   " if line.startswith(" ") else "  -"
        for part in range(0, len(line), _PART):
            text = hidden_as_markers(safe_terminal_line(line[part : part + _PART]))
            print(f"{dash if part == 0 else '     '} {text}")


def _allowed(approved: bool) -> bool:
    if sandbox_launch_mark.launched_in_sandbox() or agent_confinement_evidence() is not None:
        print(
            "❌ Nothing was updated. An agent cannot allow this: press Update on the app's "
            "page in the dashboard, or run this command in your own terminal.",
            file=sys.stderr,
        )
        return False
    if approved:
        return True
    if not sys.stdin.isatty():
        print(
            "❌ Nothing was updated. Run this in a terminal to answer, or add "
            "--approve-permissions.",
            file=sys.stderr,
        )
        return False
    try:
        typed = input("Allow this and update? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        typed = ""
        print()
    if typed.strip().lower() in ("y", "yes"):
        return True
    print("Nothing was updated.")
    return False

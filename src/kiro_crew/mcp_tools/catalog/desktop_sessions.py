"""Tool declarations of the ``desktop_sessions`` domain of ``kirocrew-core``.

The desktop agent's chat reads the person's sessions and opens a session or a place in
the app through these three tools. The gateway gives them to that chat alone, through
the session's tool policy (``GET /api/session-tool-policy`` answers ``desktop_tools``, and
``mcp_shared_listing.within_policy`` adds them to the list). No other session lists
them, and the full list leaves the module unloaded (``mcp_tools.GIVEN_DOMAINS``). When to use them, and not the
``computer_*`` tools, is said once: in the request entry every ask seats
(``DESKTOP_AGENT_SESSIONS_ROUTING``). They read and open the
sessions the person's sidebar lists; the chat keeps every tool a plain chat has, and
``search_chat_history`` finds a closed chat.

The handlers are in :mod:`kiro_crew.mcp_tools.desktop_sessions`, which reads every name
here as its own. This module imports none of them (see the package docstring).
"""

from __future__ import annotations

from typing import Any, Final

from kiro_crew.mcp_tools import GIVEN_DOMAINS
from kiro_crew.validation_parts.input_bounds import MAX_OPEN_IN_APP_TARGET as TARGET_MAX_CHARS
from kiro_crew.validation_parts.input_bounds import MAX_SESSIONS_FIND_QUERY as QUERY_MAX_CHARS

#: Every tool of the domain, in the order a desktop chat lists them.
TOOL_NAMES: Final = GIVEN_DOMAINS["desktop_sessions"]
OVERVIEW_TOOL, FIND_TOOL, OPEN_TOOL = TOOL_NAMES

#: How a spoken line names a session the sidebar shows as untitled.
NO_TITLE_WORDS: Final = "an untitled session"

#: The shortest query ``sessions_find`` takes: one Chinese character can be a whole word.
QUERY_MIN_CHARS: Final = 1


def schemas() -> list[dict[str, Any]]:
    """The three tools, as a desktop agent chat lists them."""
    return [
        {
            "name": OVERVIEW_TOOL,
            "description": (
                "List the person's open Kiro Crew sessions as their sidebar shows them: "
                "title (empty, with `untitled` true, for one the sidebar shows as untitled), "
                "state (running, waiting for you, interrupted, idle), last activity, "
                "the saved one-line summary (`summary_stale` true when the session moved on since "
                "it was made), folder and tags, newest first. Of more than 50 it "
                "names 50, the ones that wait for the person first, and `more` counts the rest. "
                "Reply with what the result's `say` line says, in the person's language with "
                "titles unchanged, and in its order: the count, the sessions "
                "that wait for the person by name, and last the count of the private and app "
                "sessions this tool does not read. Keep each part. Put each "
                "title in quotes. When you name several sessions, put each on its own line with a blank line between them, or the "
                "panel runs them together."
            ),
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": FIND_TOOL,
            "description": (
                "Find the person's open session that matches what they remember about it "
                "(words of its title, its summary, folder or tags, or what was said in "
                "it). Answers the 5 best matches, best first. A `reason`, a whole sentence, "
                "says what matched when the title does not show it. To take the person to the best match, call open_in_app with "
                "its `target`; when `say` calls it only the nearest, say so and ask "
                "first. `more` counts the matches it leaves out, and `summary_stale` marks an outdated summary. "
                "Follow a `hint` in the answer before you say there is no such chat."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "minLength": QUERY_MIN_CHARS,
                        "maxLength": QUERY_MAX_CHARS,
                        "description": "What the person remembers of the session, in their words and language, without "
                        "the words that only ask for it: login page, not open the login page session.",
                    }
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
        {
            "name": OPEN_TOOL,
            "description": (
                "Bring the Kiro Crew main window forward on a session or a place in the "
                "app. It only navigates: it sends nothing to a session and changes no "
                "setting. The `target` of a row of sessions_overview or "
                "sessions_find opens that session, not a closed chat; `location:<id>` opens a dashboard location id that "
                "find_ui answered. Refused while the person has paused or stopped you. Answers that "
                "the window was asked to show it, or why it could not: a page there with "
                "unsaved work asks the person before it leaves."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "maxLength": TARGET_MAX_CHARS,
                        "description": "A row's `target` as it is, or `location:<id>`.",
                    }
                },
                "required": ["target"],
                "additionalProperties": False,
            },
        },
    ]

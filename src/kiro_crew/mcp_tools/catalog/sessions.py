"""Tool declarations of the ``sessions`` domain of ``kirocrew-core``.

The handlers are in :mod:`kiro_crew.mcp_tools.sessions`, which reads every name here as
its own. This module imports none of them (see the package docstring).
"""

from __future__ import annotations

from typing import Any

from kiro_crew.config.sections_limits import SEARCH_WINDOW_INDEX_MAX

#: The most of one stored tool output ``get_chat_session(tool_call_id=...)`` returns.
TOOL_CALL_OUTPUT_MAX_CHARS = 8_000


def schemas() -> list[dict[str, Any]]:
    """Descriptors for the sessions tools."""
    return [
        {
            "name": "search_chat_history",
            "description": (
                "Keyword search over your own past conversation transcripts: ranked hits "
                "with metadata and a short snippet per session (NOT full transcripts). Use "
                "it for exact words (an error message, a name, number or path mentioned "
                "earlier, the verbatim evidence behind a memory_recall answer); for what "
                "was decided or learned call memory_recall first. If the first hit is "
                "wrong, re-search with other keywords; with meaning search on you may "
                "describe the thread in your own words, and a hit marked meaning match "
                "need not contain them. Read a promising thread with get_chat_session and "
                "its session_key. Read-only; current workspace by default."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Keyword(s).",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max results (default 10, max 50).",
                        "default": 10,
                    },
                    "before": {
                        "type": "string",
                        "description": "ISO date (YYYY-MM-DD): sessions modified before this day.",
                    },
                    "after": {
                        "type": "string",
                        "description": "ISO date (YYYY-MM-DD): sessions modified on or after this day.",
                    },
                    "all_workspaces": {
                        "type": "boolean",
                        "description": "Search every workspace, not just the current one (default false).",
                        "default": False,
                    },
                    "crew": {
                        "type": "string",
                        "description": (
                            "A remote crew (instance id or name from the crew switcher) "
                            "whose own sessions to search over the tunnel instead of local "
                            "history; it must be connected, and before/after/all_workspaces "
                            "do not apply."
                        ),
                    },
                    "window": {
                        "type": "integer",
                        "description": (
                            "Optional: which batch of older sessions to search (default 0, "
                            "the newest). A reply that left sessions out names the next one."
                        ),
                        "default": 0,
                        "minimum": 0,
                        "maximum": SEARCH_WINDOW_INDEX_MAX,
                    },
                },
                "required": ["query"],
            },
        },
        {
            "name": "get_chat_session",
            "description": (
                "Read the full message transcript of one past conversation, "
                "identified by a session_key returned from search_chat_history. "
                "Returns the messages as role/content pairs, tail-capped at "
                "max_messages. Use after search_chat_history when a snippet hit "
                "looks like the thread you need. With tool_call_id, returns that one "
                "tool call's stored output instead. Refuses incognito/temporary "
                "sessions. This is a READ — it never modifies memory or history."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_key": {
                        "type": "string",
                        "description": "The session_key from a search_chat_history result.",
                    },
                    "max_messages": {
                        "type": "integer",
                        "description": "Max (most recent) messages to return (default 50, max 200).",
                        "default": 50,
                    },
                    "all_workspaces": {
                        "type": "boolean",
                        "description": "Allow reading a session from a different workspace than the caller's (default false — deny cross-workspace).",
                        "default": False,
                    },
                    "crew": {
                        "type": "string",
                        "description": (
                            "Optional: read the full transcript from a remote crew (its "
                            "instance id or name) instead of local history. Pair with a "
                            "session_key returned by search_chat_history/list_sessions run "
                            "with the same crew. The crew must be connected."
                        ),
                    },
                    "tool_call_id": {
                        "type": "string",
                        "description": (
                            "Optional: return only the stored output (up to "
                            f"{TOOL_CALL_OUTPUT_MAX_CHARS:,} "
                            "chars) of the tool call with this id in that session, as "
                            "listed after a context trim. Local transcripts only."
                        ),
                    },
                },
                "required": ["session_key"],
            },
        },
        {
            "name": "list_sessions",
            "description": (
                "List your recent conversation sessions in this workspace so you "
                "can see the work in flight and what you've been doing — titles, "
                "owning agent, approximate message volume, last-active and created times, "
                "ordered by newest activity first. Use this when the user asks 'what are you working on?', "
                "'what sessions are open?', 'what have we been doing?', or when you "
                "need a bird's-eye view of your own workspace before acting. This "
                "is a READ — it never modifies memory or history. It complements "
                "search_chat_history (which finds a specific past thread by "
                "keyword): list_sessions is the browse/overview, search is the "
                "lookup. Scoped to your current workspace by default; "
                "incognito/temporary sessions are never listed."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Max sessions to return, newest first (default 20, max 100).",
                        "default": 20,
                    },
                    "all_workspaces": {
                        "type": "boolean",
                        "description": "List sessions across all workspaces instead of just the current one (default false).",
                        "default": False,
                    },
                    "summarize": {
                        "type": "boolean",
                        "description": (
                            "When true, generate a fresh one-line LLM summary for the top "
                            "sessions (bounded, best-effort — costs tokens + latency, so it's "
                            "opt-in). When false (default), the existing session title is used "
                            "with zero cost."
                        ),
                        "default": False,
                    },
                    "crew": {
                        "type": "string",
                        "description": (
                            "Optional: list a remote crew's sessions (its instance id or "
                            "name) instead of local ones, over the tunnel. The crew must be "
                            "connected. 'summarize' does not apply in crew mode."
                        ),
                    },
                },
            },
        },
    ]

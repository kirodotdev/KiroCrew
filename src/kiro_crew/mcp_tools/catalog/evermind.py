"""Tool declarations of the ``evermind`` domain of ``kirocrew-core``.

The handlers are in :mod:`kiro_crew.mcp_tools.evermind`, which reads every name here as
its own. This module imports none of them (see the package docstring).
"""

from __future__ import annotations

from typing import Any

from kiro_crew.mcp_tools.catalog import loaded_binding


def schemas() -> list[dict[str, Any]]:
    return [
        {
            "name": "evermind_zoom",
            "description": (
                "Evermind session only. Open line id+n of the Evermind memory view "
                "into the two lines of n/2 messages it was made from; n = 1 gives "
                "message id whole. A long message comes in pages from character `at`, "
                "saying where to go on. Zoom whenever a summary only mentions "
                "something you need, before you act, guess or ask."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "First message of the line.",
                    },
                    "n": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Messages the line covers (a power of 2).",
                    },
                    "at": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Character to start a page at.",
                    },
                },
                "required": ["id"],
            },
        },
        {
            "name": "evermind_date",
            "description": "Evermind session only. The date and time of Evermind message id.",
            "inputSchema": {
                "type": "object",
                "properties": {"id": {"type": "integer", "minimum": 0}},
                "required": ["id"],
            },
        },
    ]


#: ``evermind.constants.EVERMIND_DIR_NAME`` and ``ENABLED_FILE``.
_EVERMIND_DIR = "evermind"
_ENABLED_FILE = "enabled"


def evermind_on() -> bool:
    """Whether Evermind is on: its switch file, read by this MCP process.

    The path is spelled here rather than read from ``kiro_crew.evermind``: a
    listing must not load that package (``test_mcp_listing_import_budget``).
    ``test_evermind_service`` holds the two spellings equal."""
    from kiro_crew.config.loader import config_dir

    return (config_dir() / _EVERMIND_DIR / _ENABLED_FILE).exists()


def advertised() -> list[dict[str, Any]]:
    """``schemas()`` while Evermind is on, else nothing. Each Evermind turn
    starts a fresh session, so a switch reaches the next turn's tool list."""
    on = loaded_binding("kiro_crew.mcp_tools.evermind", "evermind_on", evermind_on)
    return schemas() if on() else []

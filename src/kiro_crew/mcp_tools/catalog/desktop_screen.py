"""Tool declarations of the ``desktop_screen`` domain of ``kirocrew-core``.

The desktop agent's chat writes and draws on the Mac's screen with these two tools. They
are given as the session tools are (:mod:`.desktop_sessions`): to that chat alone, through
its tool policy, and on a Mac only (``mcp_tools.given_domains``). They are no
``computer_*`` tool: they read no app and send no input.

The closed lists here are those of ``computer_use.drawing_items``, which judges every item
(a test holds them equal). This module does not import it: a chat's helper would keep it.
"""

from __future__ import annotations

from typing import Any, Final

from kiro_crew.mcp_tools import GIVEN_DOMAINS
from kiro_crew.validation_parts.input_bounds import (
    MAX_SCREEN_CLEAR_IDS,
    MAX_SCREEN_DRAW_ITEMS,
)

TOOL_NAMES: Final = GIVEN_DOMAINS["desktop_screen"]
DRAW_TOOL, CLEAR_TOOL = TOOL_NAMES

KINDS: Final = ("text", "line", "arrow", "circle", "box", "path", "ring")
COLORS: Final = ("blue", "red", "orange", "yellow", "green", "purple", "black", "white")
WIDTHS: Final = ("thin", "medium", "thick")
SIZES: Final = ("small", "medium", "large")


def _enum(values: tuple[str, ...], text: str) -> dict[str, Any]:
    return {"type": "string", "enum": list(values), "description": text}


def schemas() -> list[dict[str, Any]]:
    """The two tools, as a desktop agent chat lists them."""
    item = {
        "type": "object",
        "properties": {
            "kind": _enum(KINDS, "What to draw."),
            "text": {
                "type": "string",
                "description": "For text: at most 3 lines of 80 characters, in the person's language.",
            },
            "points": {
                "type": "array",
                "items": {
                    "type": "array",
                    "items": {"type": "number", "minimum": 0, "maximum": 1},
                    "minItems": 2,
                    "maxItems": 2,
                },
                "maxItems": 200,
                "description": "[x, y] pairs, each a fraction from 0 to 1: 0,0 is top left, 1,1 "
                "bottom right. text: 1, its top left. line, arrow: start and end. circle, box: two "
                "opposite corners. path: 2 to 200, a freehand curve that keeps sharp corners. With an "
                "element: none, or an arrow's start. A display is wider than high, so a square is "
                "larger in y than in x (`displays` in the answer has the sizes). Keep strokes "
                "0.01 or more from the edge of the display.",
            },
            "element": {
                "type": "integer",
                "minimum": 0,
                "description": "An element index of your last computer_get_state of `app`. A ring, "
                "circle or box goes around it, a line under it, an arrow points at it, a text stands "
                "beside it.",
            },
            "from": {
                "type": "integer",
                "minimum": 0,
                "description": "The element an arrow to `element` starts at, in place of points.",
            },
            "in": _enum(
                ("display", "window"),
                "What the fractions of `points` count from. The window of `app` when app is given, "
                "else the display. An item at an element is on that element's window either way.",
            ),
            "color": _enum(COLORS, "Default blue."),
            "width": _enum(WIDTHS, "The stroke. Default medium."),
            "size": _enum(SIZES, "The text. Default medium."),
        },
        "required": ["kind"],
        "additionalProperties": False,
    }
    return [
        {
            "name": DRAW_TOOL,
            "description": (
                "Write and draw on the person's screen, over every app: text, lines, arrows, "
                "circles, boxes, freehand paths, and a ring around an element. Use it only when "
                "the person asks you to write, draw, mark or point, or asks where something is or "
                "how to find it on the screen. Items appear one after another, as drawn by hand. "
                "The person's clicks go through, and your screenshots do not show it. It stays "
                "until you clear it: no click, scroll, action of yours, other chat or end of a turn "
                "ends it. Besides screen_clear only these do: the person's Stop, Computer Use or "
                "Ask Kiro Crew turned off, this chat closed, Kiro Crew quit, `seconds` if given, "
                "and for an item on a display that display unplugged. Promise no more than that. "
                "What is on an app's window moves with it, but not with a scroll in it, and is "
                "hidden while the window is away or covered there. All is hidden while a password "
                "field has the focus or a macOS permission window is open, and comes back (`hidden` "
                "in the answer). Text is not written over System Settings. The answer gives the "
                "`ids` of the new items, and says which were cut or refused and why. A "
                "call adds to what is shown."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": MAX_SCREEN_DRAW_ITEMS,
                        "items": item,
                    },
                    "app": {
                        "type": "string",
                        "description": "The app whose window or elements the items are placed on, "
                        "named as for computer_get_state.",
                    },
                    "display": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 16,
                        "description": "The display, 1 is the main one. Default: the one with the "
                        "app the person asked about.",
                    },
                    "seconds": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Leave it out, and the items stay until cleared. Give it only "
                        "when the person asked for a time, or for a short pointer of no use later, "
                        "and then tell them the time.",
                    },
                },
                "required": ["items"],
                "additionalProperties": False,
            },
        },
        {
            "name": CLEAR_TOOL,
            "description": (
                "Take what you drew off the screen now, all of it or the items in `ids`. Do it when "
                "the person says so. One they gave a time, or asked to keep, stays until then or "
                "until they say otherwise. Clear the others by your own judgement when they no "
                "longer help: the marked step is done, the marked thing is gone or moved, or a new "
                "drawing replaces it. Nothing else takes them away, so when a new request begins, "
                "think of what you drew before (your answers have the ids) and clear what does not "
                "help any more. Not merely because a turn or an action begins. If you clear sooner "
                "than you said, say so. It never touches another chat's drawing."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "ids": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": MAX_SCREEN_CLEAR_IDS,
                        "items": {"type": "string"},
                        "description": "Item ids from screen_draw's answer. Without it, all.",
                    },
                },
                "additionalProperties": False,
            },
        },
    ]

"""The computer-use tools' argument vocabulary, and the readers that turn a payload into values.

A validated tool payload is a mapping keyed by the MCP wire names below. This module
reads it: the optional int, bool and coordinate arguments, and the ``computer_click``
and ``computer_drag`` payloads resolved into frozen :class:`ClickRequest` and
:class:`DragRequest` values whose ``click_method`` is concrete. ``auto`` is resolved
here, upstream of the gate and the driver, and never onto the pointer-moving method.

It reads nothing from the desktop and makes no decision of its own beyond the
``policy`` refusals it calls, so every refusal it returns names only the caller's own
arguments. :mod:`kiro_crew.computer_use.tools` stays the import path and the patch
surface for every name here (a ``_facade_mirror`` facade over this module).
"""

from __future__ import annotations

from typing import Any, Mapping

from kiro_crew.computer_use import policy
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_AUTO,
    CLICK_METHODS,
    DEFAULT_CLICK_COUNT,
    DEFAULT_CLICK_METHOD,
    DEFAULT_DRAG_PATH,
    DEFAULT_DRAG_STEPS,
    DEFAULT_MOUSE_BUTTON,
    DRAG_PATHS,
    ERR_UNKNOWN_CLICK_METHOD,
    ERR_UNKNOWN_DRAG_PATH,
    TOOL_GET_STATE,
    ClickRequest,
    DragRequest,
)
from kiro_crew.validation import ValidationError

# ── Argument names (the MCP wire vocabulary) ──
# Shared with ``mcp_computer._list_tools`` and ``validation.MCP_COMPUTER_SCHEMAS``;
# a drifted spelling here would be rejected by the schema as an unknown field
# rather than silently ignored, which is why the schemas are mandatory.
ARG_APP = "app"
ARG_ELEMENT_INDEX = "element_index"
ARG_TEXT = "text"
ARG_KEY = "key"
ARG_VALUE = "value"
ARG_ACTION = "action"
ARG_DIRECTION = "direction"
ARG_PAGES = "pages"
ARG_SCREENSHOT = "screenshot"
ARG_INLINE = "inline"
ARG_TEXT_LIMIT = "text_limit"
ARG_MAX_TREE_NODES = "max_tree_nodes"
ARG_MAX_TREE_DEPTH = "max_tree_depth"
ARG_X = "x"
ARG_Y = "y"
ARG_CLICK_COUNT = "click_count"
ARG_MOUSE_BUTTON = "mouse_button"
ARG_CLICK_METHOD = "click_method"
ARG_FROM_X = "from_x"
ARG_FROM_Y = "from_y"
ARG_TO_X = "to_x"
ARG_TO_Y = "to_y"
ARG_DRAG_STEPS = "steps"
ARG_DRAG_PATH = "path"


def _opt_int(args: Mapping[str, Any], name: str) -> "int | None":
    """A validated optional int argument, or ``None`` when absent."""
    value = args.get(name)
    # ``bool`` is an ``int`` subclass; the schema already rejects it, but this
    # helper is also reached from the in-process entry point.
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _opt_bool(args: Mapping[str, Any], name: str) -> "bool | None":
    """A validated optional bool argument, or ``None`` when absent."""
    value = args.get(name)
    return value if isinstance(value, bool) else None


def _asks_inline(tool_name: str, args: Mapping[str, Any]) -> bool:
    """Whether this is a ``computer_get_state`` call asking for an inline image."""
    return tool_name == TOOL_GET_STATE and args.get(ARG_INLINE) is True


# ── Pointer-request construction ──


def _build_click_request(clean: Mapping[str, Any]) -> "ClickRequest | str":
    """Resolve a validated ``computer_click`` payload, or return a refusal string.

    Returns a :class:`ClickRequest` whose ``method`` is CONCRETE: ``auto`` is
    resolved here, upstream of both the gate and the driver, which is what lets the
    pointer permit be demanded for exactly the right calls and stops any backend
    re-deciding the method afterwards.

    A ``str`` return is a refusal (the caller prefixes it). Refusals are returned
    rather than raised so the argument-shape errors read as ordinary tool results;
    they name the caller's own arguments and disclose nothing about the desktop,
    which is why they are exempt from the egress pass of ``tools._refusal``.

    Order: one-of(target) first, then the method/target match, then the button.
    Target first because the method rules are stated in terms of which target was
    given, so reporting "accessibility needs an element_index" for a call that also
    passed coordinates would name the wrong problem.
    """
    element_index = _opt_int(clean, ARG_ELEMENT_INDEX)
    point = _opt_point(clean, ARG_X, ARG_Y)
    refusal = policy.check_click_target(element_index, point)
    if refusal:
        return refusal
    method = str(clean.get(ARG_CLICK_METHOD) or DEFAULT_CLICK_METHOD)
    refusal = policy.check_click_method(method, element_index=element_index, point=point)
    if refusal:
        return refusal
    button = str(clean.get(ARG_MOUSE_BUTTON) or DEFAULT_MOUSE_BUTTON)
    refusal = policy.check_mouse_button(button)
    if refusal:
        return refusal
    resolved = policy.resolve_click_method(method, element_index=element_index, point=point)
    # Checked on the RESOLVED method, not the requested one: ``auto`` carries no
    # button constraint of its own, and it never resolves to ``sky_click`` anyway,
    # but checking the request would let a future ``auto`` mapping slip a
    # right-button request onto a left-only recipe. Checked after resolution and
    # before the request is built, so no incompatible pair can reach a driver.
    refusal = policy.check_method_button(resolved, button)
    if refusal:
        return refusal
    count = _opt_int(clean, ARG_CLICK_COUNT)
    return ClickRequest(
        method=resolved,
        # Dropped for the accessibility path: an AXPress has no location, and
        # carrying a stale point would make the driver's "which form is this?" test
        # ambiguous. Only reachable when the caller gave an index, since
        # ``check_click_method`` refuses ``accessibility`` without one.
        point=None if resolved == CLICK_METHOD_ACCESSIBILITY else point,
        button=button,
        count=DEFAULT_CLICK_COUNT if count is None else count,
        requested_method=method,
    )


def _build_drag_request(clean: Mapping[str, Any]) -> "DragRequest | str":
    """Resolve a validated ``computer_drag`` payload, or return a refusal string.

    All four coordinates are schema-required, so the shapes left to police are the
    button, the method, and the path. ``auto`` resolves to ``app_post`` (the
    app-scoped mouse path) because a drag is coordinate-only and
    ``resolve_click_method``'s accessibility preference cannot apply; the same
    invariant holds as for a click: **``auto`` never resolves to the pointer-moving
    method.**

    ``steps`` / ``path`` shape the motion. An unknown ``path`` is REFUSED rather than
    defaulted to straight, for the reason ``check_mouse_button`` refuses an unknown
    button: a substituted shape performs a different gesture than the one asked for,
    and a straightened stroke is a wrong drawing rather than a slightly worse one.
    """
    button = str(clean.get(ARG_MOUSE_BUTTON) or DEFAULT_MOUSE_BUTTON)
    refusal = policy.check_mouse_button(button)
    if refusal:
        return refusal
    start = _opt_point(clean, ARG_FROM_X, ARG_FROM_Y)
    end = _opt_point(clean, ARG_TO_X, ARG_TO_Y)
    if start is None or end is None:
        # Unreachable through the MCP path (all four are schema-required), but this
        # module is also the in-process entry point for an app backend.
        raise ValidationError(ARG_FROM_X, "from_x, from_y, to_x and to_y are all required")
    method = str(clean.get(ARG_CLICK_METHOD) or DEFAULT_CLICK_METHOD)
    if method not in CLICK_METHODS:
        return ERR_UNKNOWN_CLICK_METHOD.format(method=method)
    if method == CLICK_METHOD_ACCESSIBILITY:
        # Named explicitly rather than silently downgraded: no accessibility action
        # expresses a sweep between two points, so honouring the request is
        # impossible and substituting a different method would perform a gesture the
        # caller did not ask for.
        return ERR_UNKNOWN_CLICK_METHOD.format(method=method)
    resolved = CLICK_METHOD_APP_POST if method == CLICK_METHOD_AUTO else method
    shape = str(clean.get(ARG_DRAG_PATH) or DEFAULT_DRAG_PATH)
    if shape not in DRAG_PATHS:
        return ERR_UNKNOWN_DRAG_PATH.format(path=shape, supported=", ".join(DRAG_PATHS))
    steps = _opt_int(clean, ARG_DRAG_STEPS)
    return DragRequest(
        start=start,
        end=end,
        method=resolved,
        button=button,
        steps=DEFAULT_DRAG_STEPS if steps is None else steps,
        path=shape,
    )


def _opt_point(args: Mapping[str, Any], x_name: str, y_name: str) -> "tuple[float, float] | None":
    """A coordinate pair, or ``None`` when EITHER half is absent.

    Both-or-neither on purpose: a lone ``x`` is not a target, and treating it as
    ``(x, 0)`` would click the top edge of the screen. The caller then reports the
    missing half through the ordinary one-of / point-required refusals rather than
    acting on a coordinate the model never wrote.
    """
    raw_x = args.get(x_name)
    raw_y = args.get(y_name)
    # ``bool`` is excluded explicitly because it is an ``int`` subclass, so
    # ``x: true`` would otherwise become the coordinate 1. The schema already
    # rejects it on the MCP path; this is the belt for the in-process entry point.
    # Inlined rather than delegated to a predicate so mypy can narrow the types.
    if not isinstance(raw_x, (int, float)) or isinstance(raw_x, bool):
        return None
    if not isinstance(raw_y, (int, float)) or isinstance(raw_y, bool):
        return None
    return float(raw_x), float(raw_y)

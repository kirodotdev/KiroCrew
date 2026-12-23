"""Route the existing write tools through the automation model (``routing.core`` part
``automation``).

Off (and shadow, which only also reads the request): the tool's body runs as
today. On: the tool's arguments become an :class:`AutomationRequest`
(``automation_model.requests.request_for``) and :class:`AutomationWrites`
applies it through the tool's own body as the store adapter, so the store's
bytes, the answer and every error are the body's own.

Used as ``@routed("<tool>")`` on a tool function ``f(name, args) -> str``.
Stateless: nothing here is kept between calls.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from kiro_crew import routing_core
from kiro_crew.automation_model.requests import request_for
from kiro_crew.automation_model.service import AutomationWrites

logger = logging.getLogger(__name__)

PART = "automation"

F = TypeVar("F", bound=Callable[..., Any])


def _mode() -> str:
    """This part's mode. A tool write runs in a stdio MCP server with no config
    watcher, so it reads the file when no live snapshot exists; unreadable is off."""
    from kiro_crew.config import live

    try:
        cfg = live.snapshot()
        if cfg is None:
            from kiro_crew.config.loader import KiroCrewConfig

            cfg = KiroCrewConfig.load()
    except Exception:
        return "off"
    return routing_core.mode(PART, cfg)


def route(tool: str, args: Mapping[str, Any], write: Callable[[Mapping[str, Any]], Any]) -> Any:
    """*write(args)*, through the automation model when the part is on."""
    mode = _mode()
    if mode == "on":
        request = request_for(tool, args)
        return AutomationWrites({tool: lambda a: write(args)}).apply(request)
    if mode == "shadow":
        try:
            request_for(tool, args)
        except Exception:
            logger.warning("automation shadow: %s did not read as a request", tool, exc_info=True)
    return write(args)


def routed(tool: str) -> Callable[[F], F]:
    """Decorate tool function *tool* ``(name, args)`` so its write goes through :func:`route`."""

    def wrap(fn: F) -> F:
        @functools.wraps(fn)
        def inner(name: str, args: dict[str, Any], *rest: Any, **kw: Any) -> Any:
            return route(tool, args, lambda a: fn(name, args, *rest, **kw))

        return inner  # type: ignore[return-value]

    return wrap

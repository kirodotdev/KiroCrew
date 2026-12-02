"""The layouts a Bot's empty Dashboard tab can show the person before they ask for one.

Two reads:

* ``GET /api/members/{slug}/dashboard/layouts?member=<name>`` lists the pages the catalog
  can serve -- the built-in ones and the operator's own -- as a person reads them: a name,
  the one question each page answers, and whether it has a demo.
* ``GET /api/members/{slug}/dashboard/layouts/{template_id}/demo?member=<name>`` is one
  built-in page composed over its own INVENTED example read (``example.json`` beside its
  manifest), through :func:`dashboard_frame.compose_body`, the builder the tab's own
  page goes through. No record is read: the demo carries none of this Bot's values, so
  it shows a full page even on a Bot that has done nothing yet. An operator page has no
  example and no demo; its card shows its name and question only.

Both are READS and nothing else. Nothing here
applies, stages or loads a page: the tab's "Use as-is" and "Ask for one like it" only put
a prompt in the Bot's chat box, and the Bot applies a page the way it always has, with
``dashboard_apply`` and a ``template_id``
(``docs/request-for-change/rfc-crewmate-dynamic-dashboard.md``).

The agents' own listing, ``GET /api/agent-panel/dashboard/templates``, stays where it is:
it is strict-internal (MCP only), and its body also says which page THIS Bot runs. This
route carries neither the page markup nor that state, only what a chooser draws.

The gate is the dashboard read's own (:func:`member_dashboard._resolve`, then the owner
or a relay teammate), so whoever can open the tab can list what it could show, and no
one else.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard_templates import catalog

logger = logging.getLogger(__name__)

#: The audit operations these routes name, beside the read's ``members.dashboard``.
OPERATION: Final[str] = "members.dashboard.layouts"
DEMO_OPERATION: Final[str] = "members.dashboard.layout_demo"

#: The two paths, registered by :func:`register_layout_routes` and restated for the
#: gateway's deferred binder in ``server_runtime/mcp_routes.py``.
LAYOUTS_PATH: Final[str] = "/api/members/{slug}/dashboard/layouts"
DEMO_PATH: Final[str] = "/api/members/{slug}/dashboard/layouts/{template_id}/demo"

#: The longest question a card draws. A manifest's description is written for the
#: agent that maintains the page, and its first sentence can run on; a card shows one.
QUESTION_MAX: Final[int] = 200

_SENTENCE_END: Final[re.Pattern[str]] = re.compile(r"(?<=[.!?])\s")

#: The invented read a built-in page's demo runs over, beside its ``manifest.json``.
EXAMPLE_FILENAME: Final[str] = "example.json"

#: The one timestamp spelling the examples use, which is the one the folds write.
_STAMP: Final[re.Pattern[str]] = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_STAMP_FORMAT: Final[str] = "%Y-%m-%dT%H:%M:%SZ"


class NoDemo(LookupError):
    """The id names no built-in page with an example."""


def question_of(description: str) -> str:
    """The first sentence of *description*, at most :data:`QUESTION_MAX` characters.

    The fallback for a page with no example (an operator page): its description is
    written for the agent that maintains it, so only the first sentence is a card's line.
    """
    text = " ".join(description.split())
    first = _SENTENCE_END.split(text, maxsplit=1)[0]
    if len(first) <= QUESTION_MAX:
        return first
    cut = first[: QUESTION_MAX - 1].rsplit(" ", 1)[0].rstrip(",;:")
    return cut + "\u2026"


def example_path(directory: Path) -> Path:
    return directory / EXAMPLE_FILENAME


def _shift(value: Any, by: timedelta, ms_keys: frozenset[str], key: str = "") -> Any:
    """*value* with every timestamp moved by *by*, so "12m ago" stays 12m ago.

    A timestamp is an ISO string, or a whole number under a key the example names in
    ``epoch_ms_keys`` (epoch milliseconds). A number under any other key is a count or
    a duration and stays as written.
    """
    if isinstance(value, str):
        if _STAMP.fullmatch(value):
            moved = datetime.strptime(value, _STAMP_FORMAT).replace(tzinfo=UTC) + by
            return moved.strftime(_STAMP_FORMAT)
        return value
    if isinstance(value, int) and not isinstance(value, bool) and key in ms_keys:
        return value + int(by.total_seconds() * 1000)
    if isinstance(value, dict):
        return {k: _shift(v, by, ms_keys, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_shift(v, by, ms_keys, key) for v in value]
    return value


def load_example(directory: Path, now: datetime | None = None) -> dict[str, Any]:
    """The example read in *directory*, its times re-anchored to *now*.

    An example is written at one moment (its ``anchor``) and read for years, and a page
    that draws "12m ago" or "since you last looked" from those times would otherwise age
    with the file. Every stamp moves by the same amount, so the gaps between them, which
    are what a page draws, stay as written.
    """
    raw = json.loads(example_path(directory).read_text(encoding="utf-8"))
    anchor = datetime.strptime(raw["anchor"], _STAMP_FORMAT).replace(tzinfo=UTC)
    ms_keys = frozenset(raw.get("epoch_ms_keys") or ())
    by = (now or datetime.now(UTC)).replace(microsecond=0) - anchor
    moved = _shift(raw, by, ms_keys)
    for meta in ("anchor", "question", "epoch_ms_keys"):
        moved.pop(meta, None)
    return moved


def example_question(directory: Path) -> str:
    """The example's ``question``: the one line a card shows, written for a reader.

    English, like the manifest's ``title`` beside it. ``""`` when there is none.
    """
    raw = json.loads(example_path(directory).read_text(encoding="utf-8"))
    question = raw.get("question")
    return question.strip()[:QUESTION_MAX] if isinstance(question, str) else ""


def demo_body(template_id: str, locale: str = "") -> str:
    """The built-in page *template_id* composed over its example read, or :class:`NoDemo`."""
    from kiro_crew import dashboard_frame
    from kiro_crew.dashboard.handlers.member_dashboard import _template_text_safe

    entry = catalog.list_templates().by_id.get(template_id)
    if entry is None or entry.origin != catalog.BUILTIN_SOURCE:
        raise NoDemo(template_id)
    if not example_path(entry.directory).is_file():
        raise NoDemo(template_id)
    example = load_example(entry.directory)
    manifest = entry.manifest
    payload = dashboard_frame.read_payload(
        example["fields"],
        agentic=[name for name, spec in manifest.fields.items() if spec.agentic],
        written_at=example.get("written_at") or {},
        locale=locale,
        last_user_at=example.get("last_user_at", ""),
    )
    return dashboard_frame.compose_body(_template_text_safe(entry.html), payload)


def list_layouts() -> list[dict[str, Any]]:
    """Every page the catalog serves, as a card draws it, in the catalog's order.

    A directory the scan could not load is left out: the agents' listing reports it as
    a problem, and a person browsing layouts can do nothing about one.
    """
    rows: list[dict[str, Any]] = []
    for entry in catalog.list_templates().entries:
        demo = entry.origin == catalog.BUILTIN_SOURCE and example_path(entry.directory).is_file()
        question = example_question(entry.directory) if demo else ""
        rows.append(
            {
                "id": entry.id,
                "title": entry.manifest.title,
                "question": question or question_of(entry.manifest.description),
                "source": entry.origin,
                "demo": demo,
            }
        )
    return rows


async def api_member_dashboard_layouts(request: web.Request) -> web.Response:
    """GET /api/members/{slug}/dashboard/layouts?member=<name> -- what the tab can show."""
    # At call time: ``member_dashboard`` imports this module to register the route, and
    # a test that stubs its owner gate must reach this caller too.
    from kiro_crew.dashboard.handlers.member_dashboard import (
        _resolve,
        _teammate_reader,
        require_owner_dashboard_request,
    )

    resolved = await _resolve(request)
    if isinstance(resolved, web.Response):
        return resolved
    slug, _member = resolved
    if not await _teammate_reader(request, slug, OPERATION):
        denied = await require_owner_dashboard_request(request, OPERATION)
        if denied is not None:
            return denied
    try:
        layouts = await asyncio.to_thread(list_layouts)
    except Exception:
        logger.warning("dashboard: the layout list could not be read", exc_info=True)
        return web.json_response(
            {"error": "the layout list could not be read", "code": "layouts_unavailable"},
            status=503,
        )
    return web.json_response({"layouts": layouts})


async def api_member_dashboard_layout_demo(request: web.Request) -> web.Response:
    """GET .../dashboard/layouts/{template_id}/demo?member=<name> -- one page's demo."""
    from kiro_crew.dashboard.handlers.member_dashboard import (
        _resolve,
        _teammate_reader,
        require_owner_dashboard_request,
    )

    resolved = await _resolve(request)
    if isinstance(resolved, web.Response):
        return resolved
    slug, _member = resolved
    if not await _teammate_reader(request, slug, DEMO_OPERATION):
        denied = await require_owner_dashboard_request(request, DEMO_OPERATION)
        if denied is not None:
            return denied
    template_id = request.match_info.get("template_id", "")
    locale = str(request.query.get("locale") or "")[:32]
    try:
        html = await asyncio.to_thread(demo_body, template_id, locale)
    except NoDemo:
        return web.json_response(
            {"error": "this layout has no demo", "code": "no_demo"}, status=404
        )
    except Exception:
        logger.warning(
            "dashboard: the demo of %r could not be composed", template_id, exc_info=True
        )
        return web.json_response(
            {"error": "the demo could not be composed", "code": "demo_unavailable"},
            status=503,
        )
    return web.json_response({"template_id": template_id, "html": html})


def register_layout_routes(app: web.Application) -> None:
    """Both reads. Called from ``member_dashboard.register_member_dashboard_routes``."""
    app.router.add_get(LAYOUTS_PATH, api_member_dashboard_layouts)
    app.router.add_get(DEMO_PATH, api_member_dashboard_layout_demo)

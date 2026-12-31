"""The read door: ``GET /api/agent-panel/dashboard/read``.

A script cron bound to a crewmate reads back the crewmate's applied Dashboard page and the
values it shows, in one answer: the page markup, the layout version, each declared field's
type, and the same ``read`` the tab's first frame carries. The record door
(:mod:`kiro_crew.dashboard.handlers.agent_panel_record`) lets that cron write; this lets
it read what the crewmate can already read, with no new audience.

WHO MAY READ is the record door's own :func:`_resolve_record_writer`, called unchanged:
the internal secret, the crew panel switch, an app-token caller turned away, an attested
``cron:<job>`` key, and the member taken from the job's captured execution context. Nothing
about the Bot is read from the request, so a cron can read only the page of the Bot it is
bound to.

THE READ IS THE TAB'S OWN, one-shot. The page in force is chosen by the tab's own
``package_for_reader`` and checked by its own ``_load_package``; the values come from a
:class:`~kiro_crew.dashboard.handlers.member_dashboard_fields.LivePage` armed and
disarmed in one worker call, as the teammate read in ``member_dashboard._serve_package``
does. It never touches the owner's armed pages, so a closed tab or a restarted gateway
still answers with real values and an open tab's version counter does not move.

A BOT ON A TEMPLATE INSTANCE takes the tab's template branch: the instance record (or the
default instance, as ``_serve`` picks it), read through
``member_dashboard_render._template_read``, the read ``_render`` composes from. A package
page's theme style is the first thing in ``page_html``, as in the tab.

A FIELD THAT DID NOT PRIME IS MISSING, NEVER A DEFAULT. ``DashboardFeed.read`` leaves a
field whose fold has no value out of ``fields`` and names it in ``missing``; this door
passes both through as they are.

:mod:`kiro_crew.dashboard.handlers.agent_panel` is this module's facade, like the record
door's. This module never imports the facade.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard.handlers import member_dashboard, member_dashboard_fields
from kiro_crew.dashboard.handlers.agent_panel_record import _refuse, _resolve_record_writer
from kiro_crew.dashboard.handlers.member_dashboard_page_safe import page_safe_for
from kiro_crew.sel import sel

logger = logging.getLogger("kiro_crew.dashboard.handlers.agent_panel")

_READ_OPERATION: Final[str] = "dashboard_read"

#: The ``read`` keys a script is given. ``version``, ``generation`` and ``seq`` count one
#: armed page's frames and mean nothing to a one-shot read; ``subject`` and
#: ``last_user_at`` describe the tab.
_READ_KEYS: Final[tuple[str, ...]] = (
    "fields",
    "agentic",
    "written_at",
    "missing",
    "stale_after",
    "locale",
)


def _empty_body() -> dict[str, Any]:
    """What a Bot with no page in force answers: the one empty shape ``cron preview`` returns.

    Imported here, not at module level, so the facade's name census (``agent_panel``)
    does not gain a name for a helper only this door uses.
    """
    from kiro_crew.cron_script import empty_dashboard_read

    return empty_dashboard_read()


def _body(page_html: str, version: int, types: dict[str, str], read: Mapping[str, Any]) -> dict:
    """The answer: *read* cut to :data:`_READ_KEYS`, over the empty read's own shape.

    Every key is always present, so a script indexing ``["read"]["missing"]`` never
    meets a gap; ``stale_after`` is ``{}`` where the read leaves it out (an LTS build).
    """
    body = _empty_body()
    body.update(page_html=page_html, page_version=version, fields=types)
    body["read"].update({key: read[key] for key in _READ_KEYS if key in read})
    return body


def _field_types(package: Mapping[str, Any]) -> dict[str, str]:
    """Each declared field's name and type, scrubbed as the tab scrubs the model."""
    types = (package.get("model") or {}).get("types")
    if not isinstance(types, Mapping):
        return {}
    named = {
        str(name): str(spec.get("type") or "")
        for name, spec in types.items()
        if isinstance(spec, Mapping)
    }
    return dict(member_dashboard._manifest_text_safe(named))


def _read_once(
    state: Any,
    slug: str,
    member: str,
    package: Mapping[str, Any],
    version: int,
) -> tuple[dict[str, Any], str, dict[str, str]]:
    """Arm a page of its own, read it, disarm it. Blocking IO: runs in a worker thread.

    ``(read, page_html, field types)``. Disarmed in the same call that armed it, so
    neither a raise inside ``arm`` nor a cancelled request leaves the page subscribed.
    The arm waits at most the feed's prime wait (30 s) for a cold fold.
    """
    slot = member_dashboard._dashboard_slot(member, slug)
    page = member_dashboard_fields.LivePage(
        slug,
        slot,
        package,
        lambda _frame: None,
        session_unit=member_dashboard._live_or_newest_unit(state, slot),
        layout_version=version,
        locale=member_dashboard_fields._persisted_locale(),
        redact=page_safe_for(state, slot),
        read_panel=member_dashboard_fields.owned_panel_reader(slot, slug, member),
    )
    try:
        read = page.arm()
    finally:
        page.disarm()
    # The theme's style ahead of the markup, as the tab draws the page
    # (``render_package_page``); ``_theme_style`` validates and scrubs it.
    theme = member_dashboard_fields._theme_style(package)
    html = member_dashboard._template_text_safe((package.get("view") or {}).get("html") or "")
    return read, theme + html, _field_types(package)


def _read_template(
    state: Any, slug: str, member: str, record: Any
) -> tuple[dict[str, Any], str, dict[str, str]] | None:
    """The tab's own template read of *record*, scrubbed. Blocking IO: runs in a thread.

    ``(read, page_html, field types)``, or ``None`` when the catalog will not serve it.
    """
    from kiro_crew.dashboard.handlers.member_dashboard_render import _template_read

    # ``slot=None``, as ``_serve`` passes it for a crewmate: ``read_fields`` then resolves
    # the DM slot itself AND reads the Bot's published panel (an explicit slot skips it).
    got = _template_read(
        slug,
        member,
        record,
        member_dashboard_fields._persisted_locale(),
        slot=None,
        state=state,
    )
    if got is None:
        return None
    page, payload, manifest = got
    types = {str(name): str(spec.type or "") for name, spec in manifest.fields.items()}
    return (
        payload,
        member_dashboard._template_text_safe(page),
        dict(member_dashboard._manifest_text_safe(types)),
    )


async def _template_record(slug: str) -> Any | None:
    """The template instance the tab serves a Bot with no package, as ``_serve`` picks it.

    The instance record, or ``default_instance`` when the record is empty. ``None`` when
    there is none: no page in force. A record in the ``error`` state (its stored schema
    is not supported) is returned too, for the caller to refuse: the tab shows that
    state, so the door must not answer it as an empty page. A store refusal raises, for
    the caller to answer as the tab does.
    """
    run = member_dashboard._run
    instance = member_dashboard.instance
    record = await run(lambda: instance.read(slug))
    if record.state == instance.STATE_EMPTY:
        record = await run(lambda: instance.default_instance(slug))
    return record


async def api_dashboard_read(request: web.Request) -> web.Response:
    """GET /api/agent-panel/dashboard/read -- the bound Bot's applied page and its values.

    ``{page_html, page_version, fields: {name: type}, read: {fields, agentic, written_at,
    missing, stale_after, locale}}``. ``page_html`` is the page as the tab draws it: a
    package's theme ``<style>`` comes FIRST in it (as ``render_package_page`` prepends
    it), then the markup, both scrubbed. A Bot on a template instance (or its default)
    answers that page, its ``instance_version`` and the template read the tab uses; only
    a Bot with no page in force answers 200 with an empty ``page_html`` and the same keys
    (``empty_dashboard_read``). A page that cannot be served (a package bound elsewhere,
    one that does not load, a template instance in the ``error`` state) answers a
    refusal: the tab's own, or 409 ``dashboard_refused`` with the instance's reason.
    """
    resolved, refusal = await _resolve_record_writer(request, _READ_OPERATION)
    if refusal is not None:
        return refusal
    assert resolved is not None
    slug, member = resolved.slug, resolved.crew_name
    sk = request.headers.get("X-Session-Key", "")

    def _ok(body: dict[str, Any]) -> web.Response:
        sel().log_api_access(
            caller=sk,
            operation=_READ_OPERATION,
            outcome="ok",
            source="dashboard",
            resources=request.path,
        )
        return web.json_response(body)

    try:
        package_slug, pinned = await member_dashboard.package_for_reader(slug, member)
    except Exception as exc:
        failed = member_dashboard._refusal(exc)
        return _passed_on(request, sk, failed)
    state = request.app["state"]
    if not package_slug or member_dashboard._name_unsafe(package_slug):
        # NO PACKAGE: the tab's own template branch (``_serve``), so a Bot on a template
        # instance reads that page. Only a Bot with no page in force answers empty.
        try:
            record = await _template_record(slug)
        except Exception as exc:
            return _passed_on(request, sk, member_dashboard._refusal(exc))
        if record is None:
            return _ok(_empty_body())
        if record.state == member_dashboard.instance.STATE_ERROR:
            # The tab draws this state with its reason; a script gets a refusal, not an
            # empty page that reads as "nothing here".
            reason = member_dashboard._template_text_safe(str(record.state_reason or ""))
            return _refuse(
                request,
                sk,
                "dashboard_refused",
                reason or "the stored dashboard page cannot be served",
                409,
                operation=_READ_OPERATION,
            )
        try:
            got = await asyncio.to_thread(_read_template, state, slug, member, record)
        except Exception:
            return _read_failed(request, sk, slug)
        if got is None:
            return _read_failed(request, sk, slug)
        read, html, types = got
        return _ok(_body(html, int(record.instance_version), types, read))
    loaded = await member_dashboard._load_package(
        slug, member, package_slug, asked_for=False, pinned=pinned
    )
    if isinstance(loaded, web.Response):
        # A 200 here is the tab's "nothing to serve" (no applied version); anything else
        # is a refusal the tab would show.
        return _ok(_empty_body()) if loaded.status == 200 else _passed_on(request, sk, loaded)
    package, version = loaded
    try:
        read, html, types = await asyncio.to_thread(
            _read_once, state, slug, member, package, version
        )
    except Exception:
        return _read_failed(request, sk, slug)
    return _ok(_body(html, version, types, read))


def _read_failed(request: web.Request, sk: str, slug: str) -> web.Response:
    logger.warning("dashboard read: %r's page could not be read", slug, exc_info=True)
    return _refuse(
        request,
        sk,
        "dashboard_read_failed",
        "the dashboard values could not be read",
        500,
        operation=_READ_OPERATION,
    )


def _passed_on(request: web.Request, sk: str, failed: web.Response) -> web.Response:
    """The tab's own refusal, audited as this door's and returned unchanged."""
    try:
        body = json.loads(failed.text or "{}")
    except ValueError:
        body = {}
    return _refuse(
        request,
        sk,
        str(body.get("code") or "dashboard_failed"),
        str(body.get("error") or "the dashboard could not be served"),
        failed.status,
        operation=_READ_OPERATION,
    )

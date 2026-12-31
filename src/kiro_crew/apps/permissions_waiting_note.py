"""One bell note when an update leaves an enabled app with permissions waiting.

An update that declares new permissions holds them back until the owner
approves them on the app's page (``update_app``'s ``widened_grants``). The app's
page, its Library tile and its sidebar row say so; this adds a note to the bell
for an owner who is not looking at any of them. The note opens the app's page
and approves nothing: approving stays there, where each entry is shown with what
it lets the app do.

An update reads :func:`snapshot` before it writes the app and passes it to
:func:`publish` after: the update route (``POST /api/apps/{name}/update``), both
store install routes over an installed app, and a self-managed app's
re-registration (``POST /api/apps/register``, sent on every launch). Only an
entry waiting after the write that the snapshot lacks rings, so an update that
adds nothing, and what an install or a first registration left waiting, ring
nothing. A ring first removes a stored note, so the new one rings instead of
replacing it quietly (``mcp_share_paused_note`` does the same). The snapshot is
``None`` when the app had no installed manifest, and a call with none never rings.

The other callers pass no snapshot, so their call never rings: it removes the
stored note once nothing waits (the app not installed, disabled, or nothing left
to approve) and otherwise keeps it as it is. They are the enable route's approval
(``grantsConsent``, an approval whose ``setup.onEnable`` rolls the app back
included), the disable and uninstall routes, and the owner's site change on the
app's page (``POST /api/apps/{name}/browser-sites``). A Disconnect of a Connection does
the same for every app with a note (:func:`settle`). An app disabled another way
keeps its note until the next call for it. While a Crew API record or the owner's
browser sites cannot be read, its page offers none of those entries, so a call that
finds nothing waiting keeps the note rather than removing it over a failed read. A
snapshot is ``None``, so nothing rings, only while a Crew API record cannot be read.

Which entries wait is the backend's own held-back computation, the one an update
uses to decide whether it widened the app (``_widening_entries``), read against
the stored approved set, less what the page does not offer in its approval: a
watch recipe's separate yes (``browser_recipes.WATCH_FAMILY``), a site or a Crew API
entry its grant row does not stage (a site the owner removed, turned off or added
there; every Crew API entry while what the owner approved cannot be read), and a
framed-origin or link declaration that fails validation, which its row offers
none of (a re-registration is not validated). Connection tools are the ones the
page can approve now (``connection_call_grants.connection_calls_waiting``): a tool
approved under an older sign-in waits again, and one whose Connection has no
readable sign-in does not wait, since the owner has to connect it first.

The app listing reads the same set (:func:`has_permissions_waiting`), so a script
can find every app waiting for approval without opening each page. So does the audit
row of an approval, to say whether the owner approved everything (:func:`waiting_entries`).

Total: a note or snapshot that cannot be worked out or stored is logged, never
raised, so the update or approval it rides on never fails over it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.apps import (
    browser_recipes,
    browser_sites,
    crew_api_grant,
    frame_sources,
    link_open_grants,
    link_preview_grants,
)
from kiro_crew.apps.manager import (
    _effective_approved_grants,
    _read_installed,
    _widening_entries,
    app_enabled_state,
    get_app_manifest,
)
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.apps.update_notify import NOTE_CHANNEL

logger = logging.getLogger(__name__)

I18N_ID = "app_permissions_waiting"


def _key(name: str) -> str:
    """One keyed note per app, so the bell holds one for it."""
    return f"app-permissions-waiting:{name}"


def waiting_permissions(name: str) -> dict[str, list[str]] | None:
    """Family -> entries waiting for the owner on *name*'s page.

    ``None`` when *name* is not installed (no record, or no manifest), ``{}`` when
    it is disabled. BLOCKING: reads the app's record, manifest and approved set.
    """
    record = _read_installed(name)
    manifest = get_app_manifest(name) if record is not None else None
    if manifest is None:
        return None
    if app_enabled_state(name) is not True:
        return {}
    return waiting_entries(name, _effective_approved_grants(name, record), manifest)


def waiting_entries(
    name: str, approved: dict[str, list[str]] | None, manifest: Any
) -> dict[str, list[str]]:
    """Family -> entries of *manifest* that *name*'s page still offers beside *approved*.

    The one answer to "is anything left to approve": the app listing's mark, the bell
    note and the audit row of an approval (``enable_app``) all read it, enabled or not.
    *approved* is the stored set: some families ask their grant row, which reads it.
    An update or adoption gate reads ``manager_records._held_back_entries`` instead: it
    compares two sets, before what the owner removed is left out.
    BLOCKING.
    """
    from kiro_crew.apps.app_agent_tools import tool_approval  # noqa: PLC0415 - facade cycle

    held = _widening_entries(
        name,
        approved,
        grant_source(manifest),
        tools=tool_approval(name, manifest, live=True),
    )
    # Only what the page's approval offers: it gives the watch yes on its own, and its
    # sites row stages no site the owner ruled on.
    held.pop(browser_recipes.WATCH_FAMILY, None)
    # Connection tools wait per sign-in, which the stored names do not show. Deferred:
    # it reaches crew_oauth, which the MCP listing path must not load.
    from kiro_crew.apps import connection_call_grants  # noqa: PLC0415

    held[connection_call_grants.GRANT_FAMILY] = connection_call_grants.connection_calls_waiting(
        name, manifest
    )
    if sites := held.get(browser_sites.GRANT_FAMILY):
        row = browser_sites.browser_sites_grant_row(name, manifest).get("browserSitesGrant", {})
        held[browser_sites.GRANT_FAMILY] = [s for s in sites if s in row.get("staged", ())]
    # Its Crew API row stages nothing while the approvals are unread.
    if held.get(crew_api_grant.GRANT_FAMILY):
        row = crew_api_grant.crew_api_grant_row(name, manifest).get("crewApiGrant", {})
        held[crew_api_grant.GRANT_FAMILY] = list(row.get("staged", ()))
    # A declaration that fails validation gets a row that stages none of it, or no row.
    for families, offers in (
        (
            (frame_sources.GRANT_FAMILY,),
            lambda: frame_sources.frame_sources_grant_row(name, manifest)
            .get("frameSourcesGrant", {})
            .get("staged"),
        ),
        (
            link_open_grants.LINK_OPEN_GRANT_FAMILIES,
            lambda: link_open_grants.link_open_grant_row(name, manifest),
        ),
        (
            link_preview_grants.LINK_PREVIEW_GRANT_FAMILIES,
            lambda: link_preview_grants.link_preview_grant_row(name, manifest),
        ),
    ):
        if any(held.get(family) for family in families) and not offers():
            for family in families:
                held.pop(family, None)
    return {family: sorted(entries) for family, entries in sorted(held.items()) if entries}


def has_permissions_waiting(name: str) -> bool | None:
    """Whether anything waits for the owner on *name*'s page. BLOCKING; total.

    A ``GET /api/apps`` row's ``permissionsWaiting`` and the PERMISSIONS column of
    ``kirocrew app list``. ``None`` when the read raises (logged), or when nothing is
    found but a record cannot be read, so a listing neither fails over it nor reports a
    guess.
    """
    try:
        waiting = waiting_permissions(name)
        if not waiting and _unread(name):
            return None
        return bool(waiting)
    except Exception:
        logger.warning("could not read what waits on app %r", name, exc_info=True)
        return None


def _unread(name: str) -> bool:
    """Whether an enabled *name*'s entries are left out because a record cannot be read,
    so that nothing waiting is no answer. BLOCKING."""
    if app_enabled_state(name) is not True:
        return False
    manifest = get_app_manifest(name)
    # An installed App whose manifest cannot be read is unknown, not uninstalled.
    return manifest is None or approval_unread(name, manifest)


def approval_unread(name: str, manifest: Any) -> bool:
    """Whether a record *name*'s approval needs cannot be read, enabled or not. BLOCKING."""
    if manifest is None:
        return False
    if _crew_api_unread(name, manifest):
        return True
    sites = browser_sites.browser_sites_grant_row(name, manifest).get("browserSitesGrant", {})
    declared = browser_sites.browser_site_grant_entries(manifest.permissions)
    if set(declared[browser_sites.GRANT_FAMILY]) <= set(sites.get("approved", ())):
        return False
    try:
        browser_sites._owner_record(name)
    except (OSError, ValueError):
        return True
    return False


def _crew_api_unread(name: str, manifest: Any) -> bool:
    row = crew_api_grant.crew_api_grant_row(name, manifest)
    return row.get("crewApiGrant", {}).get("unknown") is True


def _snapshot(name: str) -> dict[str, list[str]] | None:
    # Only the Crew API record drops the whole snapshot. Unread browser sites leave out
    # their own entries alone, so another family an update adds still rings.
    waiting = waiting_permissions(name)
    if waiting is None or app_enabled_state(name) is not True:
        return waiting
    if _crew_api_unread(name, get_app_manifest(name)):
        return None
    return waiting


async def snapshot(name: str) -> dict[str, list[str]] | None:
    """What waits on *name* before an update writes it. ON the loop; total.

    ``None`` when *name* is not installed, so the write is an install or a first
    registration, or when it cannot be read (an unsafe name included).
    """
    try:
        return await asyncio.to_thread(_snapshot, name)
    except Exception:
        logger.warning("could not read what waits on app %r", name, exc_info=True)
        return None


def _stored(state: Any, name: str) -> list[dict[str, Any]]:
    return [
        n
        for n in getattr(state, "_notification_log", ())
        if n.get("source") == "system" and n.get("key") == _key(name)
    ]


async def publish(state: Any, name: str, before: dict[str, list[str]] | None = None) -> bool:
    """Bring *name*'s note in line with what waits. ON the loop; True when a note was pushed.

    *before* is :func:`snapshot`'s answer, read before an update wrote the app.
    """
    try:
        return await _publish(state, name, before)
    except Exception:
        logger.warning(
            "could not update the permissions-waiting note of app %r", name, exc_info=True
        )
        return False


async def settle(state: Any) -> None:
    """Remove each stored note whose app has nothing left to approve. ON the loop; total.

    For a change that is not one app's own: a Disconnect ends the approval that a
    waiting Connection tool offered. It never rings.
    """
    prefix = _key("")
    keys = [str(n.get("key") or "") for n in getattr(state, "_notification_log", ())]
    for key in dict.fromkeys(k for k in keys if k.startswith(prefix)):
        await publish(state, key[len(prefix) :])


async def _publish(state: Any, name: str, before: dict[str, list[str]] | None) -> bool:
    from kiro_crew.notifications.bus import NotificationPayload  # noqa: PLC0415

    waiting = await asyncio.to_thread(waiting_permissions, name)
    stored = _stored(state, name)
    if not waiting:
        if stored and not await asyncio.to_thread(_unread, name):
            _removed, persisted = await state.dismiss_notification(source="system", key=_key(name))
            if not persisted:
                logger.warning("permissions-waiting note: could not remove the resolved note")
        return False
    if before is None or all(
        set(entries) <= set(before.get(family) or ()) for family, entries in waiting.items()
    ):
        # No update, or nothing waits that did not wait before it: no new ring.
        return False
    if stored:
        # A same-key push at the same priority replaces the old note quietly, so a
        # new request would ring nothing. Remove the old note first.
        _removed, persisted = await state.dismiss_notification(source="system", key=_key(name))
        if not persisted:
            logger.warning("permissions-waiting note: could not remove the earlier note")
            return False
    # Named by the app's NAME, the trust-keyed identifier its link resolves, never
    # a display name an outside author controls (``update_notify._note``).
    state.notification_bus.push(
        NotificationPayload(
            source="system",
            channel=NOTE_CHANNEL,
            title=f"{name} has new permissions waiting",
            body=(
                "An update asks for new permissions. They stay off until you "
                "review and approve them on the app's page."
            ),
            url=f"/apps/detail/{name}",
            key=_key(name),
            i18n={"id": I18N_ID, "params": {"name": name}},
            waits_on_person=True,
        )
    )
    persisted = getattr(state, "last_notification_persist", None)
    if persisted is not None and not await persisted:
        logger.warning("permissions-waiting note: the note was not stored")
        return False
    return True

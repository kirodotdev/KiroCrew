"""An installed App's Crew API grant, kept in step with the App's own lifecycle.

An App lists the Crew API scopes it wants in ``permissions.crewApi``. It is a staged
grant family (``point_grants``): an install approves the scopes it declares, and one an
update adds waits for the owner on the App's page. When the owner turns the App on, the
gateway gives it a grant of kind ``installed``
(:mod:`kiro_crew.dashboard.local_authorization_installed`) holding the approved scopes
it may hold and, for ``bots:chat`` and ``bots:read``, the Bots ticked on its page.

The hooks here are called by the App lifecycle, never by a request:

* :func:`after_enable` from an owner's enable, the one place a grant is made or resumed;
* :func:`after_record_write` from every write of the App's record, which may only pause
  or narrow: the boot re-registration that runs it reads an ``installed.json`` a
  sandboxed shell can forge, so it never makes, widens or resumes a grant;
* :func:`after_uninstall` from the uninstall.

All of it sits behind the ``installed_app_crew_api`` feature preview
(:data:`PREVIEW_NAME`, off by default). While it is off nothing is made, resumed or
widened: :func:`after_enable` does nothing, a pause or a
revoke still happens, the token exchange reads no body and answers the App Kit token
as it did before this preview existed, and
``LocalAuthorization.verify`` answers an existing grant's token as paused. An App's own
App Kit paths do not read the preview.

Each failure is logged by type and swallowed: the App's own lifecycle goes on, and the
grant fails closed (no grant gives no token; an App that is off is refused by
``LocalAuthorization.verify`` whatever this wrote).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import threading
from collections.abc import Iterable, Iterator, Mapping
from contextlib import AsyncExitStack, contextmanager
from types import MappingProxyType
from typing import Any, Final

logger = logging.getLogger(__name__)

#: The scopes an installed App's grant may hold: those a local grant may hold
#: (``local_authorization.SCOPES``) whose routes serve an app credential today and that
#: need no entitlement. ``bots:wake`` is left out because its own route does not serve
#: an app credential yet, and the chat list scope because it reaches the owner's own
#: chats, which the install does not show. Kept here, with no import of the grant
#: record, so parsing a manifest stays light. The last ones are the
#: :data:`INSTALLED_ONLY_SCOPES`.
INSTALLED_SCOPES: Final[tuple[str, ...]] = (
    "responses:write",
    "conversations:read",
    "instance:read",
    "bots:chat",
    "bots:read",
    "artifacts:read",
    "artifacts:write",
    "github:run",
)
#: The scopes only an installed App's grant may hold, each with the entitlement the
#: grant holds exactly while it holds the scope (the Crew API RFC, "Installed Apps").
#: Local authorization never offers either, so no other grant can be given one.
INSTALLED_ONLY_SCOPES: Final[Mapping[str, str]] = MappingProxyType({"github:run": "github.run"})

#: The manifest key, ``permissions.crewApi``, and the grant family it is staged under.
GRANT_FAMILY: Final = "crewApi"
#: The feature preview everything here sits behind (``dashboard.feature_previews``).
PREVIEW_NAME: Final = "installed_app_crew_api"
#: The subjects the grant's audit rows name for a change the App lifecycle made.
_ENABLE_CALLER: Final = "app_enable"
_LIFECYCLE_CALLER: Final = "app_lifecycle"


def declared_scopes(value: Any) -> list[str]:
    """The scopes an installed App's grant may hold in a raw ``permissions.crewApi``
    value, each once, in a fixed order. Anything but a list declares nothing, and a scope
    an installed App's grant may not hold is dropped, so a malformed value grants less."""
    if not isinstance(value, list):
        return []
    return installed_scopes(value)


def installed_scopes(declared: Iterable[Any]) -> list[str]:
    """The *declared* scopes an installed App's grant may hold, in :data:`INSTALLED_SCOPES` order."""
    wanted = {s for s in declared if isinstance(s, str)}
    return [s for s in INSTALLED_SCOPES if s in wanted]


def _declared(permissions: Any) -> list[str]:
    if isinstance(permissions, dict):
        return declared_scopes(permissions.get(GRANT_FAMILY))
    return declared_scopes(getattr(permissions, GRANT_FAMILY, None))


def crew_api_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return {GRANT_FAMILY: _declared(permissions)}


def _approved(app: str, declared: list[str]) -> list[str] | None:
    """The *declared* scopes the owner approved, ``None`` when the approval cannot be
    read (``manager._known_app_grants``)."""
    if not declared:
        return []
    # Deferred: the facade's family imports ``point_grants``, which imports this module.
    from kiro_crew.apps.manager import _known_app_grants  # noqa: PLC0415

    found = _known_app_grants(app, GRANT_FAMILY, lambda: declared)
    if found is None:
        return None
    approved = set(found)
    return [s for s in declared if s in approved]


def crew_api_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``crewApiGrant`` key of an App row, absent when nothing is declared:
    ``approved`` the declared scopes the owner approved, ``staged`` the ones waiting."""
    permissions = (
        manifest.get("permissions")
        if isinstance(manifest, dict)
        else getattr(manifest, "permissions", None)
    )
    declared = _declared(permissions)
    if not declared:
        return {}
    approved = _approved(name, declared) or []
    return {
        "crewApiGrant": {
            "approved": approved,
            "staged": [s for s in declared if s not in approved],
        }
    }


def _store() -> Any:
    from kiro_crew.dashboard import local_authorization

    return local_authorization.gateway_local_authorization()


def _approved_now(name: str) -> tuple[list[str], str] | None:
    """The approved scopes of *name*'s live manifest and its name as shown, or ``None``
    when the manifest or its declared scopes' approval cannot be read, or an update
    swapped the App's files during the read: until it commits it can still roll back,
    a manifest that declares no scope included."""
    from kiro_crew.apps import protected_app_state  # noqa: PLC0415
    from kiro_crew.apps.manager import (  # noqa: PLC0415
        _tree_swap_spanned,
        _tree_swap_state,
        get_app_manifest,
    )

    swap_before = _tree_swap_state(name)
    manifest = get_app_manifest(name)
    if manifest is None:
        return None
    declared = _declared(manifest.permissions)
    if declared:
        try:
            text = protected_app_state.read_grants_text(name)
            if text is not None:
                json.loads(text)
        except (OSError, UnicodeDecodeError, ValueError):
            # Unavailable approval is not an owner's withdrawal: leave the stored
            # grant alone, while request-time enforcement gives it no scopes.
            return None
    approved = _approved(name, declared)
    if approved is None or _tree_swap_spanned(swap_before, _tree_swap_state(name)):
        return None
    display = str(getattr(manifest, "displayName", "") or name)
    return approved, display


def install_digest(secret: str) -> str:
    """The install identity of an App's gateway secret. Never log or return it to a caller."""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()[:32]


def install_of(name: str) -> str | None:
    """Which install of *name* this is, or ``None`` when it is not installed.

    A digest of the App's gateway secret, which no sandbox can read or write
    (``apps.protected_app_state``). A store install and a first registration write a new
    one; an update, a re-registration over the same record and a built-in's boot keep it. The install record's ``installedAt`` is not enough:
    a sandboxed shell can rewrite it, and two installs within one second share it.
    Read on every request with an installed grant's token, so a grant made for an
    earlier install of the name is refused whatever else the uninstall could not
    write."""
    from kiro_crew.apps import protected_app_state  # noqa: PLC0415

    try:
        secret = protected_app_state.read_secret(name)
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not secret:
        return None
    return install_digest(secret)


def same_install_digest(recorded: object, now: object) -> bool:
    """Whether two install identities (:func:`install_of`) are equal, compared in
    constant time. Anything but two strings, or an empty *now*, is not the same."""
    return (
        isinstance(recorded, str)
        and isinstance(now, str)
        and bool(now)
        and hmac.compare_digest(recorded.encode(), now.encode())
    )


def same_install(grant_install: object, app: str) -> bool:
    """Whether a grant's recorded install is *app*'s install now, compared in constant
    time. Neither value is ever logged or returned by a route."""
    return same_install_digest(grant_install, install_of(app))


def ticked_bot_names(name: str, now_is: Mapping[str, str | None]) -> list[str]:
    """The Bots ticked on *name*'s page now, by the names a turn uses, in the owner's order.

    The page stores each Bot's member id (``bot_grant_store``); *now_is* is
    ``local_authorization.bot_identities`` of the config read now. A Bot with no member
    id, or one deleted since, is not among them. Read on every request, so a Bot the
    owner unticks is out of the grant's range at once. Fails closed to none."""
    from kiro_crew.apps.bot_grants import app_granted_bots  # noqa: PLC0415

    by_id = {mid: bot for bot, mid in now_is.items() if isinstance(mid, str) and mid}
    return [by_id[slug] for slug in app_granted_bots(name) if slug in by_id]


def after_enable(name: str) -> None:
    """The owner turned *name* on: make, resume or update its grant to what is approved.

    Nothing while the preview is off."""
    from kiro_crew import edition_locks
    from kiro_crew.dashboard import local_authorization_installed as installed

    if not edition_locks.preview_on(PREVIEW_NAME):
        return
    try:
        found = _approved_now(name)
        if found is None:
            return
        scopes, display = found
        install = install_of(name)
        if install is None:
            return
        installed.turn_on(
            _store(),
            name,
            installed.InstalledTerms(display, scopes, install),
            caller=_ENABLE_CALLER,
        )
    except Exception as exc:  # noqa: BLE001 - the enable stands; no grant gives no token
        logger.warning("could not give %s its Crew API grant (%s)", name, type(exc).__name__)


#: Apps whose record is being rewritten by a change that can still roll back.
_HELD: set[str] = set()
#: Counts every hold and release, so a read can tell one happened while it ran.
_HELD_SEQ = 0
_HELD_LOCK = threading.Lock()


@contextmanager
def held_until_commit(name: str) -> Iterator[None]:
    """Leave *name*'s grant alone while a change that can roll back writes its record.

    A re-registration writes the record, the approved set and the manifest one after
    the other, and puts all three back when a later write fails. A grant narrowed or
    paused from the state between them would stay so after the rollback, so the
    caller holds the grant here and calls :func:`after_record_write` once the change
    has committed; a change that rolls back leaves the grant as it was."""
    global _HELD_SEQ
    with _HELD_LOCK:
        _HELD.add(name)
        _HELD_SEQ += 1
    try:
        yield
    finally:
        with _HELD_LOCK:
            _HELD.discard(name)
            _HELD_SEQ += 1


def _hold_mark(name: str) -> tuple[bool, int]:
    with _HELD_LOCK:
        return name in _HELD, _HELD_SEQ


def settled_scopes(name: str) -> list[str] | None:
    """The scopes the owner approves for *name* now, or ``None`` when that cannot be
    told: :func:`_approved_now` cannot read it, an update of the App runs in any process,
    or a change that can still roll back holds the App (:func:`held_until_commit`) at
    any time during the read."""
    from kiro_crew.apps.manager import _update_in_progress  # noqa: PLC0415

    before = _hold_mark(name)
    try:
        found = None if _update_in_progress(name) else _approved_now(name)
        if found is None or _update_in_progress(name):
            return None
    except Exception:  # noqa: BLE001 - an approval that cannot be read withdraws nothing
        return None
    if before[0] or _hold_mark(name) != before:
        return None
    return found[0]


def after_record_write(name: str, enabled: bool) -> None:
    """*name*'s record was written: pause its grant when it is off, else only narrow it."""
    from kiro_crew.dashboard import local_authorization_installed as installed

    with _HELD_LOCK:
        if name in _HELD:
            return
    try:
        store = _store()
        if installed.grant_id_of(store, name) is None:
            return
        if not enabled:
            installed.turn_off(store, name, caller=_LIFECYCLE_CALLER)
            return
        # Deferred: the facade's family imports this module.
        from kiro_crew.apps.manager import _tree_swap_state  # noqa: PLC0415

        if _tree_swap_state(name)[0]:
            # An update's swap is open: the approved set reads as empty until it
            # closes, so narrowing now would revoke the grant. ``update_app`` calls
            # this again once the swap has closed, on the manifest then live.
            return
        found = _approved_now(name)
        if found is not None:
            installed.narrow(store, name, found[0], caller=_LIFECYCLE_CALLER)
    except Exception as exc:  # noqa: BLE001 - verify refuses an App that is off anyway
        logger.warning("could not update %s's Crew API grant (%s)", name, type(exc).__name__)


def after_uninstall(name: str) -> None:
    """*name* was removed: revoke its grant.

    A revoke that fails does not stop the uninstall: the owner can always remove an App.
    It is audited. The token is refused anyway, because the owner-enable marker the
    uninstall removed is read on every request; the App's next install gets a new grant
    (``turn_on`` never keeps an earlier install's); and the next gateway start revokes it
    (:func:`reconcile_at_start`)."""
    from kiro_crew.dashboard import local_authorization_installed as installed
    from kiro_crew.sel import sel

    try:
        installed.remove(_store(), name, caller=_LIFECYCLE_CALLER)
    except Exception as exc:  # noqa: BLE001 - the uninstall goes on; see above
        grant_id = installed_grant_id(name) or "unknown"
        logger.warning("could not revoke %s's Crew API grant (%s)", name, type(exc).__name__)
        try:
            sel().log_api_access(
                caller=_LIFECYCLE_CALLER,
                operation="local_auth.installed.revoke",
                outcome="failed",
                source="local-authorization",
                resources=f"grant={grant_id} app={name}",
                error=type(exc).__name__,
                critical=True,
            )
        except Exception:  # noqa: BLE001 - the audit row must never change the outcome
            logger.warning("no audit row for the failed revoke of %s's grant", name)


async def reconcile_after_listen() -> None:
    """Run :func:`reconcile_at_start` after the listener serves, off the event loop.

    It holds every listed App's ``app_lifecycle_lock`` while it reads and writes, so an
    enable, disable or uninstall made in the first moments after the bind cannot be
    overtaken by a pause or revoke read before it. Nothing waits on it: ``verify``
    already refuses an App that is off, removed or reinstalled. Never raises.
    """
    from kiro_crew.apps.manager import app_lifecycle_lock, list_apps  # noqa: PLC0415

    try:
        apps = await asyncio.to_thread(list_apps)
        async with AsyncExitStack() as held:
            for name in sorted({str(app.get("name", "")) for app in apps} - {""}):
                await held.enter_async_context(app_lifecycle_lock(name))
            await asyncio.to_thread(reconcile_at_start, apps)
    except Exception as exc:  # noqa: BLE001 - verify refuses an App with no enable marker
        logger.warning("could not reconcile installed Crew API grants (%s)", type(exc).__name__)


def reconcile_at_start(apps: list[dict[str, Any]]) -> None:
    """At gateway start: revoke the installed grants whose App is gone or was
    reinstalled, and pause those whose App is off. Never makes or resumes a grant, so it runs
    whatever the preview says. *apps* is ``list_apps()``. Blocking."""
    from kiro_crew.apps.host_exec_grants import host_exec_granted
    from kiro_crew.dashboard import local_authorization_installed as installed

    try:
        installs = {}
        for app in apps:
            name = str(app.get("name", ""))
            try:
                install = install_of(name) if name else None
            except Exception:  # noqa: BLE001 - an unreadable record is not an install
                install = None
            if install is not None:
                installs[name] = install
        enabled = [name for name in installs if host_exec_granted(name)]
        installed.reconcile(
            _store(), installs, enabled, caller=_LIFECYCLE_CALLER, still_there=_tree_may_exist
        )
    except Exception as exc:  # noqa: BLE001 - verify refuses an App with no enable marker
        logger.warning("could not reconcile installed Crew API grants (%s)", type(exc).__name__)


def _tree_may_exist(name: str) -> bool:
    """Whether *name*'s App folder may still be on disk: only a folder confirmed absent
    says the App is gone. An unreadable record or secret alone never ends its grant."""
    from kiro_crew.apps.manager import app_dir  # noqa: PLC0415

    try:
        app_dir(name).lstat()
    except FileNotFoundError:
        return False
    except ValueError:
        return False  # not an App folder name, so no App of that name can exist
    except OSError:
        return True
    return True


def installed_grant_id(name: str) -> str | None:
    """The id of *name*'s live grant, or ``None`` (also when the record cannot be read)."""
    from kiro_crew.dashboard import local_authorization_installed as installed

    try:
        return installed.grant_id_of(_store(), name)
    except Exception:  # noqa: BLE001
        return None


__all__ = [
    "GRANT_FAMILY",
    "INSTALLED_ONLY_SCOPES",
    "INSTALLED_SCOPES",
    "PREVIEW_NAME",
    "after_enable",
    "after_record_write",
    "after_uninstall",
    "crew_api_grant_entries",
    "crew_api_grant_row",
    "declared_scopes",
    "held_until_commit",
    "installed_grant_id",
    "install_digest",
    "install_of",
    "same_install",
    "same_install_digest",
    "installed_scopes",
    "reconcile_at_start",
    "settled_scopes",
    "ticked_bot_names",
]

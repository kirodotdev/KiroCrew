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
(:data:`PREVIEW_NAME`, on by default; the owner can turn it off). While it is off
nothing is made, resumed or
widened: :func:`after_enable` does nothing, a pause or a
revoke still happens, the token exchange reads no body and answers the App Kit token
as it did before this preview existed, and
``LocalAuthorization.verify`` answers an existing grant's token as paused. An App's own
App Kit paths do not read the preview.

Each failure is logged by type and swallowed: the App's own lifecycle goes on, and the
grant fails closed (no grant gives no token; an App that is off is refused by
``LocalAuthorization.verify`` whatever this wrote). One is not: an enable whose grant
record cannot be locked fails (:func:`after_enable`).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import threading
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from types import MappingProxyType
from typing import Any, Final, NamedTuple

logger = logging.getLogger(__name__)

#: The scopes an installed App's grant may hold: those a local grant may hold
#: (``local_authorization.SCOPES``) whose routes serve an app credential today and that
#: need no entitlement. ``bots:wake`` is left out because its route wakes no Bot for an
#: installed App's grant (an App wakes its Bots with the App SDK), and the chat list
#: scope because it reaches the owner's own
#: chats, which the install does not show. ``chats:write`` (``crew_api_app_chats``) is
#: not a local grant's: local authorization refuses it, and the install dialog leaves it
#: unticked, so only an owner who ticks it gives it. Kept here, with no import of the
#: grant record, so parsing a manifest stays light. The last ones are the
#: :data:`INSTALLED_ONLY_SCOPES`.
INSTALLED_SCOPES: Final[tuple[str, ...]] = (
    "responses:write",
    "conversations:read",
    "instance:read",
    "bots:chat",
    "bots:read",
    "artifacts:read",
    "artifacts:write",
    "chats:write",
    "github:run",
    "bots:create",
)
#: The scopes only an installed App's grant may hold, each with the entitlement the
#: grant holds exactly while it holds the scope (the Crew API RFC, "Installed Apps").
#: Local authorization never offers any of them, so no other grant can be given one.
#: ``bots:create`` makes a Bot from one of the App's own agents, which only an installed
#: App has (``crew_api_bot_create``).
INSTALLED_ONLY_SCOPES: Final[Mapping[str, str]] = MappingProxyType(
    {"github:run": "github.run", "bots:create": "bots.create"}
)
#: The entitlement of unattended turns (the Crew API RFC, "Installed Apps", 10.3 item
#: 2). Only an installed App's grant holds it, while the owner approved at least one
#: tool for it; local authorization never offers it.
UNATTENDED_ENTITLEMENT: Final = "turns.unattended"
#: A ``permissions.crewApi`` entry that names one tool a turn of the App's grant runs
#: without asking: this prefix, then the tool exactly as the existing App Kit allowlist
#: spells it (``agent_turn_limits.parse_allowlist``): a built-in under Crew's name
#: (``fs_read``, one of :data:`UNATTENDED_BUILTINS`) or one MCP tool (``@server/tool``).
#: A whole server, a wildcard or a spelling the allowlist would rewrite declares nothing.
UNATTENDED_ENTRY_PREFIX: Final = UNATTENDED_ENTITLEMENT + ":"
#: The approval of one unattended tool for the turns an App runs on its own Bots
#: (``ctx.members.run``): this prefix, then the tool. An App never writes it: the host
#: derives one from each :data:`UNATTENDED_ENTRY_PREFIX` entry of an App that declares
#: ``permissions.members`` (:func:`own_bot_entries`). An approval stored before it
#: existed names only the App's own chats, so this entry waits for the owner.
OWN_BOTS_ENTRY_PREFIX: Final = UNATTENDED_ENTITLEMENT + ".bots:"
#: The scopes the install dialog shows unticked: an install approves one only when the
#: owner ticked it there (:func:`without_unshown_bot_entries`); otherwise it waits on the
#: app's page.
TICKED_ONLY_SCOPES: Final = frozenset({"chats:write"})
#: The ``grantsConsent`` key an install card sends the :data:`TICKED_ONLY_SCOPES` it
#: showed a box for under, ticked or not. An install approves such a scope only where
#: that list and ``crewApi`` both name it, and records it declined only where this list
#: names it and ``crewApi`` does not; one this list does not name waits on the app's page.
#: A card from before the boxes sends no list, so its ``crewApi`` approves none of them.
CARD_BOXES_KEY: Final = "crewApiBoxes"
#: A scope an App can use only beside another it declares: ``chats:write`` opens a chat
#: with a Bot ``bots:chat`` lets the App run (``local_authorization.bots_a_turn_may_run``),
#: so without that scope it is neither offered nor approved.
NEEDS_SCOPE: Final = {"chats:write": "bots:chat"}
#: The most tools one App may declare for unattended turns: the allowlist's own bound.
MAX_UNATTENDED_TOOLS: Final = 64
#: The built-ins an App may list, each one the owner can be told about in plain words
#: (the trust prompt's ``website/src/components/appstore/crewApiScopes.tsx`` and the CLI
#: summary's ``apps/permissions.py`` say what each does). Any other built-in name
#: declares nothing: another spelling of one of these (``run_command`` is the shell,
#: ``execute_pwsh`` is what every shell call also answers to) would grant it under a
#: name the owner does not read as that tool.
UNATTENDED_BUILTINS: Final = frozenset(
    {
        "fs_read",
        "fs_write",
        "execute_bash",
        "grep",
        "glob",
        "web_fetch",
        "web_search",
        "use_aws",
        "code",
        "use_subagent",
        "knowledge",
    }
)

#: The manifest key, ``permissions.crewApi``, and the grant family it is staged under.
GRANT_FAMILY: Final = "crewApi"
#: The feature preview everything here sits behind (``dashboard.feature_previews``).
PREVIEW_NAME: Final = "installed_app_crew_api"
#: The subjects the grant's audit rows name for a change the App lifecycle made.
_ENABLE_CALLER: Final = "app_enable"
_LIFECYCLE_CALLER: Final = "app_lifecycle"


def declared_scopes(value: Any) -> list[str]:
    """The entries an installed App's grant may hold in a raw ``permissions.crewApi``
    value, each once: the scopes in a fixed order, then the unattended tool entries
    (:func:`unattended_entries`) in the manifest's order. Anything but a list declares
    nothing, and an entry an installed App's grant may not hold is dropped, so a
    malformed value grants less."""
    if not isinstance(value, list):
        return []
    return installed_scopes(value) + unattended_entries(value)


def _unattended_tool(entry: object) -> str:
    """The tool an unattended entry names, or ``""`` when *entry* is not one.

    Exact: the tool must already be the allowlist's own spelling of one built-in or one
    MCP tool, so the approved entry is the string matched at use."""
    if not isinstance(entry, str) or not entry.startswith(UNATTENDED_ENTRY_PREFIX):
        return ""
    tool = entry[len(UNATTENDED_ENTRY_PREFIX) :]
    # Deferred: parsing a manifest stays light.
    from kiro_crew.apps.agent_turn_limits import parse_allowlist  # noqa: PLC0415

    try:
        parsed = parse_allowlist([tool])
    except ValueError:
        return ""
    # ``@server`` alone is the whole server, which no owner sees tool by tool.
    if parsed != (tool,) or (tool.startswith("@") and "/" not in tool):
        return ""
    if not tool.startswith("@") and tool not in UNATTENDED_BUILTINS:
        return ""
    return tool


def unattended_entries(declared: Iterable[Any]) -> list[str]:
    """The unattended tool entries in *declared*, each once, in order, at most
    :data:`MAX_UNATTENDED_TOOLS`."""
    out: list[str] = []
    for entry in declared:
        if _unattended_tool(entry) and entry not in out:
            out.append(entry)
    return out[:MAX_UNATTENDED_TOOLS]


def unattended_tools(entries: Iterable[Any]) -> tuple[str, ...]:
    """The tools the unattended entries among *entries* name, in order."""
    return tuple(_unattended_tool(e) for e in unattended_entries(entries))


def own_bot_entries(entries: Iterable[Any]) -> list[str]:
    """The :data:`OWN_BOTS_ENTRY_PREFIX` entry of each unattended tool in *entries*."""
    return [OWN_BOTS_ENTRY_PREFIX + tool for tool in unattended_tools(entries)]


def asked_by_manifest(held: Mapping[str, Iterable[str]]) -> list[str]:
    """The families of *held* with an entry the manifest itself asks for: not one the host
    derived (:data:`OWN_BOTS_ENTRY_PREFIX`), which can wait with no new App version."""
    return [
        family
        for family, entries in held.items()
        if any(not entry.startswith(OWN_BOTS_ENTRY_PREFIX) for entry in entries)
    ]


def names_own_bots(entries: Iterable[str]) -> bool:
    """Whether *entries* hold one for the turns an App runs on its own Bots."""
    return any(entry.startswith(OWN_BOTS_ENTRY_PREFIX) for entry in entries)


def own_bot_tools(approved: Iterable[Any]) -> tuple[str, ...]:
    """The tools *approved* lets the App's turns on its own Bots run unasked, in order."""
    approved = set(approved)
    # Listed for the App's own chats too: the range only ever adds to that approval.
    return tuple(
        tool
        for tool in unattended_tools(sorted(approved))
        if OWN_BOTS_ENTRY_PREFIX + tool in approved
    )


def installed_scopes(declared: Iterable[Any]) -> list[str]:
    """The *declared* scopes an installed App's grant may hold, in :data:`INSTALLED_SCOPES` order."""
    wanted = {s for s in declared if isinstance(s, str)}
    return [s for s in INSTALLED_SCOPES if s in wanted]


def _declared(permissions: Any) -> list[str]:
    """What *permissions* asks the owner to approve: the declared entries, then, for an
    App that may run Bots of its own, the same tools for those Bots' turns. A scope whose
    :data:`NEEDS_SCOPE` is not declared beside it asks for nothing."""
    if isinstance(permissions, dict):
        declared = declared_scopes(permissions.get(GRANT_FAMILY))
        members = permissions.get("members")
    else:
        declared = declared_scopes(getattr(permissions, GRANT_FAMILY, None))
        members = getattr(permissions, "members", None)
    declared = [s for s in declared if NEEDS_SCOPE.get(s, s) in declared]
    return declared + own_bot_entries(declared) if members is True else declared


def card_consent(sent: object) -> list[str]:
    """The :data:`GRANT_FAMILY` entries a request's ``grantsConsent`` names: what its trust
    card listed. A missing list, or one holding anything but strings, names none."""
    listed = sent.get(GRANT_FAMILY) if isinstance(sent, Mapping) else None
    if not isinstance(listed, list) or not all(isinstance(e, str) for e in listed):
        return []
    return list(listed)


def _card_boxes(sent: object) -> frozenset[str]:
    """The :data:`TICKED_ONLY_SCOPES` an install request's card showed a box for."""
    listed = sent.get(CARD_BOXES_KEY) if isinstance(sent, Mapping) else None
    if not isinstance(listed, list):
        return frozenset()
    return frozenset(e for e in listed if isinstance(e, str) and e in TICKED_ONLY_SCOPES)


def install_card_consent(sent: object) -> list[str]:
    """The ``crewApi`` entries an install request's ``grantsConsent`` approves:
    :func:`card_consent`, less each :data:`TICKED_ONLY_SCOPES` scope its card showed no
    box for (:data:`CARD_BOXES_KEY`)."""
    boxes = _card_boxes(sent)
    return [e for e in card_consent(sent) if e not in TICKED_ONLY_SCOPES or e in boxes]


def install_card_declined(sent: object) -> list[str]:
    """The :data:`TICKED_ONLY_SCOPES` an install request's card showed a box for and the
    owner left unticked, sorted."""
    named = set(card_consent(sent))
    return sorted(s for s in _card_boxes(sent) if s not in named)


def install_card_decisions(sent: object) -> dict[str, list[str]]:
    """``install_app``'s and ``register_external_app``'s ``crew_api_consent`` and
    ``crew_api_declined`` for an install request's ``grantsConsent`` *sent*."""
    return {
        "crew_api_consent": install_card_consent(sent),
        "crew_api_declined": install_card_declined(sent),
    }


def holds_malformed_value(raw: Any, families: Sequence[str]) -> bool:
    """Whether the stored approved set *raw* holds a value parsing would drop."""
    return not (
        isinstance(raw, dict)
        and all(
            isinstance(entries := raw.get(family, []), list)
            and all(isinstance(entry, str) for entry in entries)
            for family in families
        )
    )


def without_unshown_bot_entries(grants: dict[str, list[str]], shown: Any) -> dict[str, list[str]]:
    """*grants* less each :data:`OWN_BOTS_ENTRY_PREFIX` entry and each
    :data:`TICKED_ONLY_SCOPES` scope that *shown* does not name.

    *shown* is what the owner's trust card listed and sent back, or ``None`` where no card
    was shown. Only those entries wait for that card; the other entries of the app's own
    chats are approved as before. A list holding anything but strings names none
    (:func:`card_consent`)."""
    entries = grants.get(GRANT_FAMILY) or []
    if not any(_waits_for_card(e) for e in entries):
        return grants
    named = card_consent(shown)
    return {
        **grants,
        GRANT_FAMILY: [e for e in entries if not _waits_for_card(e) or e in named],
    }


def _waits_for_card(entry: str) -> bool:
    return entry.startswith(OWN_BOTS_ENTRY_PREFIX) or entry in TICKED_ONLY_SCOPES


def declined_on_card(permissions: Any, crew_api_declined: Sequence[str]) -> list[str]:
    """The :data:`TICKED_ONLY_SCOPES` scopes *permissions* declare that an install card
    showed a box for and the owner left unticked. *crew_api_declined* is what that card
    sent as left unticked (:func:`install_card_declined`); an install no card was shown
    for (the CLI's) sends none, so nothing there is declined: the App's page lists it as
    waiting instead."""
    left = {e for e in crew_api_declined if isinstance(e, str)}
    return [s for s in _declared(permissions) if s in TICKED_ONLY_SCOPES and s in left]


def still_declined(name: str, held: dict[str, list[str]]) -> dict[str, list[str]]:
    """*held*, the entries an update or re-registration holds back, less each
    :data:`GRANT_FAMILY` entry the owner left unticked (``protected_app_declines.read_declined``):
    not given by the owner's choice, so it asks for nothing new. It is not approved."""
    entries = held.get(GRANT_FAMILY)
    if not entries:
        return held
    from kiro_crew.apps import protected_app_declines  # noqa: PLC0415

    left_off = protected_app_declines.read_declined(name)
    if not left_off:
        return held
    return {**held, GRANT_FAMILY: [e for e in entries if e not in left_off]}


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
    ``approved`` the declared scopes the owner approved, ``staged`` the ones waiting, and
    ``declined``, only when there is one, those the owner left unticked on the install card
    (``protected_app_declines.read_declined``): not given, and not asked again. An
    own Bots' entry adds to its tool's approval for the App's chats, so while that one
    waits it is neither approved nor offered alone. ``unknown`` is True while the approval
    cannot be read: nothing is then listed as waiting, since that would offer an approval
    of something unread. Blocking."""
    permissions = (
        manifest.get("permissions")
        if isinstance(manifest, dict)
        else getattr(manifest, "permissions", None)
    )
    declared = _declared(permissions)
    if not declared:
        return {}
    known = _approved(name, declared)
    works = own_bot_entries(known or [])
    approved = [s for s in known or [] if not names_own_bots([s]) or s in works]
    if known is None:
        return {"crewApiGrant": {"approved": approved, "staged": [], "unknown": True}}
    from kiro_crew.apps import protected_app_declines  # noqa: PLC0415

    waiting = [s for s in declared if s not in approved]
    left_off = protected_app_declines.read_declined(name) if waiting else frozenset()
    row: dict[str, Any] = {
        "approved": approved,
        "staged": [s for s in waiting if s not in left_off],
    }
    if declined := [s for s in waiting if s in left_off]:
        # Left unticked on the install card: the owner's choice, not a new ask.
        row["declined"] = declined
    return {"crewApiGrant": row}


def holds_own_bots(row: dict[str, Any]) -> bool:
    """Whether *row*, an App row, holds an entry for the App's own Bots, approved or not."""
    grant = row.get("crewApiGrant") or {}
    return names_own_bots(e for k in ("approved", "staged") for e in grant.get(k, ()))


def with_own_bots_named(name: str, row: dict[str, Any]) -> dict[str, Any]:
    """*row*, an App row, with ``crewApiGrant.ownBots``: the Bots an approval for the App's
    own Bots covers now, as the owner knows them, or None when the roster cannot be read.
    For a row that ``holds_own_bots``, and a request that passes the owner check: the
    caller has checked both. Blocking."""
    from kiro_crew.apps.app_members_sdk import own_bot_labels  # noqa: PLC0415

    return {**row, "crewApiGrant": {**row["crewApiGrant"], "ownBots": own_bot_labels(name)}}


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


def own_bot_names(name: str, config: Any, now_is: Mapping[str, str | None]) -> list[str]:
    """The Bots App *name* made (``ctx.members`` or ``POST /v1/crew/bots``), in roster order.

    A Bot is the App's own while its roster record names the App as its ``source``, the
    value only the host writes (``app_members_sdk``), and it still holds the member id
    *now_is* (``local_authorization.bot_identities`` of *config*) reads for its name.
    None while the App may not use ``ctx.members`` (``app_members_sdk.grant_refusal``):
    the owner took back the grant, turned the App off, or the App is named like a source
    core writes on a person's Bot."""
    from kiro_crew.apps.app_members_sdk import grant_refusal  # noqa: PLC0415

    if not name or grant_refusal(name):
        return []
    return [
        bot
        for bot, agent in config.agents.items()
        if getattr(agent, "source", "") == name
        and isinstance(now_is.get(bot), str)
        and now_is.get(bot)
        and getattr(agent, "member_id", "") == now_is.get(bot)
    ]


def bots_it_made(name: str) -> list[str]:
    """The Bots App *name*'s grant reaches now because the App made them, ticked or
    not: what the App's page names beside the ticks. None while the grant does not work
    or holds no Bot scope, or when it cannot be read."""
    from kiro_crew.dashboard import local_authorization_installed as installed  # noqa: PLC0415

    try:
        return installed.made_bots_of(_store(), name)
    except Exception:  # noqa: BLE001 - an unreadable record shows no Bot
        return []


class GrantUnwritten(NamedTuple):
    """Why an enable could not write its App's grant, and when trying again can work, both
    as words of the owner's error."""

    why: str
    when: str


def after_enable(name: str, *, create: bool = True) -> GrantUnwritten | None:
    """The owner turned *name* on: make, resume or update its grant to what is approved.
    *create* is false for an approval on an App already on: it only updates a grant that is
    there, so a grant the owner revoked stays revoked (:func:`missing_grant` tells).

    An answer means the grant record could not be locked, so the enable must not report
    success. Nothing while the preview is off."""
    from kiro_crew import edition_locks
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.dashboard import local_authorization_installed as installed

    if not edition_locks.preview_on(PREVIEW_NAME):
        return None
    try:
        found = _approved_now(name)
        if found is None:
            return None
        scopes, display = found
        install = install_of(name)
        if install is None:
            return None
        store = _store()
        if not installed.earns_grant(scopes) and installed.grant_id_of(store, name) is None:
            return None  # nothing to give or to end, so nothing to wait for
        installed.turn_on(
            store,
            name,
            installed.InstalledTerms(display, scopes, install),
            caller=_ENABLE_CALLER,
            create=create,
        )
    except la.RecordNotLocked as exc:
        logger.warning("could not give %s its Crew API grant (%s)", name, type(exc).__name__)
        _audit_failed("enable", name, exc)
        if isinstance(exc, la.RecordBusy):
            return GrantUnwritten("in time", "in a moment")
        return GrantUnwritten(f"because {exc}", "once that is fixed")
    except Exception as exc:  # noqa: BLE001 - the enable stands; no grant gives no token
        logger.warning("could not give %s its Crew API grant (%s)", name, type(exc).__name__)
    return None


def missing_grant(name: str) -> list[str] | None:
    """The approved entries a grant for *name* would be made from, where they need one and
    it holds none; empty when they cannot be read. ``None`` when no grant is missing, and
    while the preview is off."""
    from kiro_crew import edition_locks
    from kiro_crew.dashboard import local_authorization_installed as installed

    if not edition_locks.preview_on(PREVIEW_NAME) or installed_grant_id(name) is not None:
        return None
    try:
        found = _approved_now(name)
    except Exception:  # noqa: BLE001 - unknown is never reported as in effect
        return []
    if found is None:
        return []
    return found[0] if installed.earns_grant(found[0]) else None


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


#: Per App, how many times its record was written or removed in this process. Read in
#: memory by the last check of an unattended call (``crew_api_unattended``): a write
#: between that call's last read and its approval may have turned the App off or taken
#: a tool back, so the approval is withdrawn.
_RECORD_WRITES: dict[str, int] = {}


def record_writes(name: str) -> int:
    """How many times *name*'s record was written or removed in this process. No file."""
    return _RECORD_WRITES.get(name, 0)


#: Per App, how many writers hold its record lock now, in this process. A writer
#: between its lock and its last write (a disable has removed the App's execution
#: grant but not yet written its record) is in flight: an unattended call's last check
#: withdraws while any is.
_RECORD_WRITERS: dict[str, int] = {}


def record_writer_began(name: str) -> None:
    """A writer took *name*'s record lock (``manager_records.hold_app_record_lock``)."""
    note_record_write(name)
    with _HELD_LOCK:
        _RECORD_WRITERS[name] = _RECORD_WRITERS.get(name, 0) + 1


def record_writer_ended(name: str) -> None:
    """The writer that took *name*'s record lock let it go."""
    with _HELD_LOCK:
        left = _RECORD_WRITERS.get(name, 0) - 1
        if left > 0:
            _RECORD_WRITERS[name] = left
        else:
            _RECORD_WRITERS.pop(name, None)


def record_writer_active(name: str) -> bool:
    """Whether a writer holds *name*'s record lock now, in this process. No file."""
    return _RECORD_WRITERS.get(name, 0) > 0


def note_record_write(name: str) -> None:
    """Count one write of *name*'s record: taken by a writer's record lock, and again
    once the write is done (:func:`after_record_write`, :func:`after_uninstall`)."""
    with _HELD_LOCK:
        _RECORD_WRITES[name] = _RECORD_WRITES.get(name, 0) + 1


def after_record_write(name: str, enabled: bool) -> None:
    """*name*'s record was written: pause its grant when it is off, else only narrow it."""
    from kiro_crew.dashboard import local_authorization_installed as installed

    note_record_write(name)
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
        _audit_failed("narrow" if enabled else "pause", name, exc)


def _audit_failed(verb: str, name: str, exc: Exception) -> None:
    """The audit row of a change of *name*'s grant that failed. It names what is wrong with
    a lock file that cannot be used. None when the record holds the change, whose own row
    says so (``local_authorization_audit``). Never raises."""
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.sel import sel

    if isinstance(exc, la.RecordNotSynced):
        return

    grant_id = installed_grant_id(name) or "unknown"
    broken = isinstance(exc, la.RecordNotLocked) and not isinstance(exc, la.RecordBusy)
    cause = exc.__cause__ if broken else exc
    try:
        sel().log_api_access(
            caller=_ENABLE_CALLER if verb == "enable" else _LIFECYCLE_CALLER,
            operation=f"local_auth.installed.{verb}",
            outcome="failed",
            source="local-authorization",
            resources=f"grant={grant_id} app={name}",
            error=type(cause).__name__,
            critical=True,
        )
    except Exception:  # noqa: BLE001 - the audit row must never change the outcome
        logger.warning("no audit row for the failed %s of %s's grant", verb, name)


def after_uninstall(name: str) -> None:
    """*name* was removed: revoke its grant.

    A revoke that fails does not stop the uninstall: the owner can always remove an App.
    It is audited. The token is refused anyway, because the owner-enable marker the
    uninstall removed is read on every request; the App's next install gets a new grant
    (``turn_on`` never keeps an earlier install's); and the next gateway start revokes it
    (:func:`reconcile_after_listen`)."""
    note_record_write(name)
    _end_grant(name)


def _end_grant(name: str, *, other_than: str | None = None) -> bool:
    """Revoke *name*'s grant, unless it is of the install *other_than*. ``False`` when that
    failed, which is audited."""
    from kiro_crew.dashboard import local_authorization_installed as installed

    try:
        installed.remove(_store(), name, caller=_LIFECYCLE_CALLER, install=other_than)
    except Exception as exc:  # noqa: BLE001 - the caller goes on; see after_uninstall
        logger.warning("could not revoke %s's Crew API grant (%s)", name, type(exc).__name__)
        _audit_failed("revoke", name, exc)
        return False
    return True


async def reconcile_after_listen() -> None:
    """After the listener serves, off the event loop: revoke the installed grants whose App
    is gone or was reinstalled, pause those whose App is off, and narrow the others to what
    is approved: what an uninstall, a disable or an update could not write. It never makes
    or resumes a grant, so it runs whatever the preview says.

    The Apps that have a grant are judged one at a time (:func:`reconcile_app`), each under
    its own ``app_lifecycle_lock``, let go before the next: an enable, disable or uninstall
    made in the first moments after the bind cannot be overtaken by a pause or revoke read
    before it, and one of another App does not wait for this one's own locks. Nothing waits
    on it: ``verify`` already refuses an App that is off, removed or reinstalled. Never raises.
    """
    from kiro_crew.apps.manager import app_lifecycle_lock  # noqa: PLC0415
    from kiro_crew.dashboard import local_authorization_installed as installed

    try:
        names = await asyncio.to_thread(lambda: installed.apps_with_grant(_store()))
    except Exception as exc:  # noqa: BLE001 - verify refuses an App with no enable marker
        logger.warning("could not reconcile installed Crew API grants (%s)", type(exc).__name__)
        return
    for name in names:
        async with app_lifecycle_lock(name):
            await asyncio.to_thread(reconcile_app, name)


def reconcile_app(name: str) -> None:
    """Judge *name*'s grant at the start (:func:`reconcile_after_listen`). Blocking. Never
    raises, so an App that fails stops no other.

    The App's record lock, taken before the grant record's as an enable does, covers both
    what is read of the App and the write: a change another process makes in between would
    be undone. It is waited for as long as a change waits for the grant record's
    (``RECORD_LOCK_SECS``): some holders change no grant. When one keeps it longer, the
    grant is left to the App's next record write or a later start: until then the checks of
    each request refuse an App that is gone or off and bound the others by the approval."""
    from kiro_crew.apps.manager import app_record_lock  # noqa: PLC0415
    from kiro_crew.dashboard import local_authorization as la

    try:
        with app_record_lock(name, timeout=la.RECORD_LOCK_SECS):
            _reconcile_app(name)
    except Exception as exc:  # noqa: BLE001 - see above
        logger.warning("left %s's Crew API grant as it is (%s)", name, type(exc).__name__)


def _reconcile_app(name: str) -> None:
    """:func:`reconcile_app` for *name*, whose record lock the caller holds."""
    from kiro_crew.apps.host_exec_grants import host_exec_granted
    from kiro_crew.apps.manager import _read_installed  # noqa: PLC0415

    if not _may_be_installed(name):
        _end_grant(name)
        return
    install = install_of(name)
    if install is None or _read_installed(name) is None:
        return  # still on disk but not readable: the grant is there when it reads again
    if not _end_grant(name, other_than=install):
        return
    enabled = host_exec_granted(name)
    if not enabled or settled_scopes(name) is not None:
        after_record_write(name, enabled)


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


def _may_be_installed(name: str) -> bool:
    """:func:`_tree_may_exist`, but ``False`` for a folder that holds only the ``data/`` an
    uninstall kept. A folder that cannot be listed is ``True``. So is one with an update's
    marker: a killed update leaves the marker and no lock, and what it moved aside can
    still be put back."""
    from kiro_crew.apps.manager import _update_in_progress, app_dir  # noqa: PLC0415

    if not _tree_may_exist(name):
        return False
    try:
        left = {entry.name for entry in app_dir(name).iterdir()}
    except OSError:
        return True
    return left != {"data"} or _update_in_progress(name)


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
    "MAX_UNATTENDED_TOOLS",
    "OWN_BOTS_ENTRY_PREFIX",
    "PREVIEW_NAME",
    "UNATTENDED_BUILTINS",
    "UNATTENDED_ENTITLEMENT",
    "UNATTENDED_ENTRY_PREFIX",
    "after_enable",
    "own_bot_names",
    "bots_it_made",
    "after_record_write",
    "after_uninstall",
    "asked_by_manifest",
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
    "reconcile_after_listen",
    "reconcile_app",
    "note_record_write",
    "holds_own_bots",
    "names_own_bots",
    "own_bot_entries",
    "own_bot_tools",
    "with_own_bots_named",
    "record_writer_active",
    "record_writer_began",
    "record_writer_ended",
    "record_writes",
    "settled_scopes",
    "ticked_bot_names",
    "unattended_entries",
    "unattended_tools",
]

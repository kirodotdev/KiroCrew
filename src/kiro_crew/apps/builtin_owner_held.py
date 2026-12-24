"""Which of a built-in's stored ``pods``, held ``api`` and frozen ``agentTools`` entries
are its owner's approval.

The ``agentTools`` entries are those equal to a tool of the ceiling the wheel holds the
app to: the set stores them by shipping, which an adopted record never needs (its
ceiling lists with no grant), and a copy that is not adopted lists them only once
the owner approved them.

``manager.builtin_approved_grants`` keeps a built-in's ``permissions.pods`` entry, and the
``api`` entries its host-grants row holds for its owner
(``builtin_host_grants.held_api_entries``), only where the record's stored set holds
them. A build from before that hold stored both with everything else the copy shipped,
and the set itself cannot tell such an entry from the owner's approval. Nor can it tell
one the one-time carry from the app tree wrote (``manager_records._import_app_tree_grants``)
or a set that defers to the manifest fixed (``manager_records._freeze_declared``), and
an adoption carries whatever the set holds (``builtin_adoption_baseline.no_copy_baseline``).

So the owner's approval on the app's page also names each such entry in a record beside
the set (``protected_app_state.add_owner_held_consent``), and so does a fresh install for
the entries its trust card listed and the owner's click sent back (:func:`card_consent`),
whose record replaces any earlier one under the name. Every read of the set
(``manager_records._approved_grants``) counts one only where that record names it
(:func:`without_unconsented`). Each entry another writer stored reads as waiting for the
owner, and the next write of the set leaves it out. A record that cannot be read names
nothing.

Only a built-in's set is read this way: a name a pin row names, or one whose shipped
host-grants row holds an entry for its owner. A third-party app's install and update
consent write its set themselves.
``unattended`` is not among them: the build before already held it for the owner, so
its stored entry is theirs.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence

from kiro_crew.apps import protected_app_state

logger = logging.getLogger(__name__)

API = "api"
AGENT_TOOLS = "agentTools"


def _built_in(name: str) -> bool:
    """Whether a pin row names app *name* or its shipped host-grants row holds an entry.

    Read from wheel data alone, never from a record the app can write. A pin table that
    cannot be read could name it.
    """
    # Deferred: the store's readers run on the MCP servers' listing path.
    from kiro_crew.apps.builtin_host_grants import owner_held_api_entries  # noqa: PLC0415

    if owner_held_api_entries(name):
        return True
    try:
        from kiro_crew.apps.builtin_adoption_pins import adoption_pin_names  # noqa: PLC0415

        return name in adoption_pin_names()
    except Exception:  # noqa: BLE001 - a table that cannot be read could name it
        return True


def _held(name: str, grants: Mapping[str, Sequence[str]]) -> dict[str, frozenset[str]]:
    """The entries of *grants* only app *name*'s owner approves, by family.

    Every ``pods`` entry, every ``agentTools`` entry equal to a tool of the ceiling the
    wheel holds the app to (``app_agent_tools.frozen_entries``: a built-in's set stores
    those by shipping, so on a copy that is not adopted they count only once the
    owner approves them), and every ``api`` entry its live or frozen host-grants row
    holds (``builtin_host_grants.held_api_entries``). While the pin rows cannot be read,
    a shipped row's entries, or with no shipped row every ``api`` entry of the app's own
    namespace, where a frozen row's entries are (``builtin_host_grants.in_own_namespace``).
    """
    # Deferred, as the rest: only a set that holds such an entry reads them.
    from kiro_crew.apps.builtin_host_grants import (  # noqa: PLC0415
        held_api_entries,
        in_own_namespace,
        owner_held_api_entries,
    )
    from kiro_crew.apps.pods_grant import GRANT_FAMILY as PODS  # noqa: PLC0415

    pods = frozenset(grants.get(PODS, ()))
    own = frozenset(e for e in grants.get(API, ()) if in_own_namespace(name, e.removeprefix("=")))
    tools = frozenset(grants.get(AGENT_TOOLS, ()))
    if tools:
        from kiro_crew.apps.app_agent_tools import frozen_entries  # noqa: PLC0415

        frozen = frozen_entries(name)
        if frozen is None:
            # A ceiling that cannot be verified holds every entry back for the owner, the
            # pin table that would say whether *name* is a built-in included.
            return {AGENT_TOOLS: tools, **_held_without_tools(name, grants)}
        tools &= frozen
    if not (pods or own or tools) or not _built_in(name):
        return {}
    held_api = held_api_entries(name)
    if held_api is None:
        held_api = owner_held_api_entries(name) or own
    held = {PODS: pods, API: own & held_api}
    if tools:
        held[AGENT_TOOLS] = tools
    return held


def _held_without_tools(
    name: str, grants: Mapping[str, Sequence[str]]
) -> dict[str, frozenset[str]]:
    """:func:`_held` for every family but ``agentTools``."""
    return {f: e for f, e in _held(name, {**grants, AGENT_TOOLS: []}).items() if f != AGENT_TOOLS}


def without_unconsented(name: str, grants: dict[str, list[str]]) -> dict[str, list[str]]:
    """*grants*, app *name*'s stored set, less each held entry its owner has not approved."""
    held = _held(name, grants)
    if not any(held.values()):
        return grants
    try:
        approved = protected_app_state.read_owner_held_consent(name)
    except (OSError, ValueError):
        # A constant line: the name derives from stored data.
        logger.warning("Could not read an app's owner-held approvals; its held entries wait")
        approved = {}
    return {
        family: [
            e
            for e in entries
            if e not in held.get(family, frozenset()) or e in approved.get(family, frozenset())
        ]
        for family, entries in grants.items()
    }


def record_consent(
    name: str,
    approved: Mapping[str, Sequence[str]],
    shown: Mapping[str, object],
    *,
    replace: bool = False,
) -> None:
    """Name each held entry of *approved* the owner was *shown* as their approval.

    Every ``agentTools`` entry the owner approved is named, held or not, so an approval
    still counts when a later read cannot verify the ceiling (:func:`_held`).

    *approved* is the set the owner's approval on app *name*'s page, or its install,
    stores, *shown* the entries that page or the install's trust card put in front of
    them. ``replace`` (a fresh install) makes those the whole record, so an earlier
    install's approval does not count for this one. Raises ``OSError``/``ValueError``
    when the record cannot be written, so the approval is not saved.
    """
    added: dict[str, frozenset[str]] = {}
    held = {**_held(name, approved), AGENT_TOOLS: frozenset(approved.get(AGENT_TOOLS, ()))}
    for family, entries in held.items():
        offered = shown.get(family)
        names = {e for e in offered if isinstance(e, str)} if isinstance(offered, list) else set()
        if entries & names:
            added[family] = entries & names
    if added or replace:
        # Only the agent tools the set now stores keep their record: each approved
        # revision of a tool is a new entry, so the record never outgrows the set.
        protected_app_state.add_owner_held_consent(
            name, added, replace=replace, keep={AGENT_TOOLS: held[AGENT_TOOLS]}
        )


def card_consent(name: str, row: Mapping[str, object], sent: object) -> dict[str, list[str]]:
    """The ``pods`` and ``api`` entries registry *row*'s trust card listed that *sent* names.

    *row* is the row the install resolved, whose ``manifest.permissions`` the card renders;
    *sent* is the request's ``grantsConsent``, which can only narrow what the card lists.
    The card lists both ``pods`` entries when the flag is ``true`` (``trustGrants``),
    and each ``api`` entry but one of the app's own namespace written plain
    (``hostApiPaths`` in ``TrustAppModal.tsx``), so an exact ``=`` entry of it is listed.
    """
    from kiro_crew.apps.pods_grant import GRANT_ENTRIES  # noqa: PLC0415
    from kiro_crew.apps.pods_grant import GRANT_FAMILY as PODS  # noqa: PLC0415

    manifest = row.get("manifest")
    permissions = manifest.get("permissions") if isinstance(manifest, Mapping) else None
    if not isinstance(permissions, Mapping) or not isinstance(sent, Mapping):
        return {}
    own = (f"/apps/{name}", f"/api/apps/{name}")
    api = permissions.get(API)
    listed = {
        PODS: list(GRANT_ENTRIES) if permissions.get(PODS) is True else [],
        API: [
            e.strip()
            for e in (api if isinstance(api, list) else [])
            if isinstance(e, str)
            and e.strip()
            and not any(e.strip() == b or e.strip().startswith(b + "/") for b in own)
        ],
    }
    named = {
        family: {e for e in entries if isinstance(e, str)}
        for family, entries in sent.items()
        if isinstance(entries, list)
    }
    return {
        family: [e for e in entries if e in named.get(family, ())]
        for family, entries in listed.items()
    }

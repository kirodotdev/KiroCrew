"""``permissions.hosts`` (App Kit level 105): shown at install, held back on an update.

An app that declares it may list, launch and remove remote hosts through core's cloud
launcher, through ``ctx.hosts`` (``apps/hosts_sdk.py``), each only for a host the app
itself launched, inside the owner's ``app_hosts`` limits. It spends the owner's money, so
an install approves it only when the install's trust card showed it
(:func:`card_hosts_consent`, :func:`approved_on_install`): every install path, the store
card, a folder, a registry entry or the CLI, otherwise installs it held, and the owner
approves it on the app's page. An update that adds it waits for the owner too (the
reading is ``flag_grant.FlagGrant``'s, which every ``permissions`` flag grant shares).
Every call through the seam reads it again.

Kept apart from the seam so the app list and the grant registry import nothing of it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kiro_crew.apps.flag_grant import FlagGrant

#: The grant family in the app's approved-grants file, and its one entry.
GRANT_FAMILY = "hosts"
GRANT_ENTRY = "ownLaunches"

HOSTS = FlagGrant(GRANT_FAMILY, GRANT_ENTRY, "hostsGrant")


def hosts_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return HOSTS.entries(permissions)


def card_hosts_consent(card_permissions: Any, sent: object) -> list[str]:
    """The hosts entries a trust card rendered from *card_permissions* listed and the
    owner's click sent back (*sent*, the request's ``grantsConsent``).

    *card_permissions* is what the card read (a registry row's ``manifest.permissions``),
    not the manifest the install then fetches, so a manifest that gains ``hosts`` between
    the two is not covered by a card that never showed it.
    """
    listed = HOSTS.entries(card_permissions)[GRANT_FAMILY]
    named = sent.get(GRANT_FAMILY) if isinstance(sent, Mapping) else None
    names = {e for e in named if isinstance(e, str)} if isinstance(named, list) else set()
    return [e for e in listed if e in names]


def row_hosts_consent(row: Any, sent: object) -> list[str]:
    """:func:`card_hosts_consent` for registry *row*, whose ``manifest.permissions`` its
    trust card renders. Blocking.

    An external index row carries no manifest: its card showed the ``app.json`` the
    listing fetched and cached for it, so that is what is read here.
    """
    manifest = row.get("manifest") if isinstance(row, Mapping) else None
    if manifest is None and isinstance(row, Mapping) and not row.get("_catalog"):
        from kiro_crew.apps.registry_pipeline.catalog import _stale_manifest_row  # noqa: PLC0415

        manifest = _stale_manifest_row(dict(row)).get("manifest")
    permissions = manifest.get("permissions") if isinstance(manifest, Mapping) else None
    return card_hosts_consent(permissions, sent)


def approved_on_install(declared: Any, hosts_consent: object) -> list[str]:
    """The hosts entries a fresh install approves: what the manifest it installs declares,
    only when *hosts_consent* (what its card showed) is exactly that; else none, held."""
    listed = declared.get(GRANT_FAMILY) if isinstance(declared, Mapping) else None
    entries = [e for e in listed if isinstance(e, str)] if isinstance(listed, list) else []
    shown = (
        {e for e in hosts_consent if isinstance(e, str)}
        if isinstance(hosts_consent, (list, tuple))
        else set()
    )
    return entries if entries and shown == set(entries) else []


def hosts_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``hostsGrant`` key of an app row, absent when it is undeclared."""
    return HOSTS.row(name, manifest)


__all__ = [
    "GRANT_ENTRY",
    "GRANT_FAMILY",
    "HOSTS",
    "approved_on_install",
    "card_hosts_consent",
    "hosts_grant_entries",
    "row_hosts_consent",
    "hosts_grant_row",
]

"""How a save of an app's record writes its pending session-approval consent."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

from kiro_crew.apps.manifest import AppManifest


def _session_approval_save_rule(
    root: Path,
    *,
    pending: bool,
    consented: bool,
    meta_filename: str,
    manifest_filename: str,
    key: str,
    read_manifest: Callable[[], AppManifest | None],
) -> str:
    """How a save of the app in *root* writes ``sessionApprovalConsentPending``.

    ``"as_is"`` writes the caller's value, ``"pending"`` writes True and
    ``"unrecorded"`` leaves the key out. One read of the record ON DISK and one
    look for the manifest decide it, so two observations can never disagree.

    When the disk copy has no consent key (it never had a consent moment) or
    already says pending, a save may record "no consent needed" only when the
    owner just consented, or when the live manifest is readable and does not
    declare the grant. A manifest that cannot be read keeps it pending. With no
    manifest at all a pending record stays pending and a key-less one stays
    key-less, so a manifest that returns with the grant still asks for consent.
    So an unreadable or missing manifest, an early save, a stale copy written
    back by a rollback, or two writers overlapping never record a consent that
    was not given.
    """
    if pending or consented:
        return "as_is"
    try:
        raw = json.loads((root / meta_filename).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "as_is"  # a new record; its writer decides from the manifest
    except (OSError, ValueError):
        return "pending"
    if not isinstance(raw, dict):
        return "pending"
    on_disk = raw.get(key, None)
    if key in raw and on_disk is not True:
        return "as_is"
    if not os.path.lexists(root / manifest_filename):
        return "pending" if on_disk is True else "unrecorded"
    manifest = read_manifest()
    if manifest is None or manifest.permissions.sessionApproval:
        return "pending"
    return "as_is"

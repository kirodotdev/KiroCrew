"""A restart-surviving record of which cron opened which dashboard slot.

A cron's chat route stamps a slot it opens with ``_created_by = "cron:<job id>"``
(``chat_api.chat_send`` and ``chat_api.slot_create``). That stamp lives on the
slot's transcript metadata line, which a sandboxed shell can write, so on a
restart ``metadata_codec._read_created_by`` cannot trust it on its own: a forged
``cron:<id>`` stamp planted on the OWNER's own tab would otherwise be restored as
that cron's slot, and the cron could then set its approval mode and send turns to
the owner's conversation (finding R6-2).

A claim naming a session is corroborated against the crew log's creation records,
which no sandboxed process can write. A plain cron stamp names no session, so the
crew log holds no edge to check it against. This module is the second witness for
it: one small file per cron-opened slot, written by the unsandboxed gateway at the
moment it stamps the slot, saying which slot key and which cron key. On restart,
``_read_created_by`` keeps a ``cron:`` claim only when this record names the same
cron for that slot; otherwise it fences the claim exactly as it fences an
unconfirmed session claim.

The leaf is ``cron-slot-creators/`` under the data home, modelled on
``_durable_vouch``: NOT under ``trust/`` (which sandboxes keep read-write for the
SEL log). It is on ``security._CREW_SECRET_LEAVES`` (agent file tools refuse it)
AND on ``sandbox._CREW_HIDDEN_LEAVES`` (every sandbox bind-masks it, so a spawned
shell cannot open it either) and ``sandbox._CREW_PRECREATE_HIDDEN_DIR_LEAVES`` (so
a sandbox spawned before the first cron slot still finds the mask's target). Only
the unsandboxed gateway reads or writes it, so a session that rewrites its own
transcript record cannot write here, and a record naming a slot this store does
not name gets nothing.

One file per slot, named by the slot key's SHA-256, so writers never
read-modify-write a shared object. Every reader is TOTAL: a missing, unreadable or
malformed file reads as "not recorded", the refusing answer.

Migration. A slot a cron opened BEFORE this fix shipped has a genuine ``cron:``
stamp but no witness here, and fencing it would stop a running cron from reaching
its own tab. So the first gateway start after the upgrade runs a one-time window:
while it is open, the startup restore records a witness for each ``cron:``-stamped
slot it restores (trust on first use), and keeps the claim. ``session_restore``
closes the window once the startup restore finishes, by writing the marker file;
every later start finds the marker and trusts only stamps this store recorded.
A stamp forged before that first start is vouched by the migration — the same
accepted limit a first-start vouch always carries.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.paths import data_home

logger = logging.getLogger(__name__)

CRON_SLOT_WITNESS_DIR_NAME = "cron-slot-creators"

#: The marker whose presence means the first-start migration has already run, so a
#: ``cron:`` stamp with no witness is a forgery, not a pre-upgrade slot. A dotfile
#: inside the leaf, which the precreate step leaves empty, so its absence is the
#: clean "never bootstrapped" signal.
_MIGRATION_MARKER_NAME = ".bootstrapped"

# Every writer is in the one gateway process, so a process lock suffices.
_WRITE_LOCK = threading.Lock()


def cron_slot_witness_dir() -> Path:
    """Gateway-owned home of the witnesses, a direct child of the data home."""
    return data_home() / CRON_SLOT_WITNESS_DIR_NAME


def _witness_path(slot_key: str) -> Path:
    digest = hashlib.sha256(slot_key.encode("utf-8")).hexdigest()
    return cron_slot_witness_dir() / f"{digest}.json"


def record_cron_slot_creator(slot_key: str, cron_key: str) -> None:
    """Persist that *cron_key* opened *slot_key*.

    Best effort: a failed write leaves the live slot's in-memory ``_created_by``
    standing and only loses the restart corroboration, which is the fail-closed
    direction — a slot with no witness is fenced on the next restart, not trusted.
    """
    if not slot_key or not cron_key:
        return
    path = _witness_path(slot_key)
    try:
        with _WRITE_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                platform_compat.restrict_dir_to_owner(path.parent)
            except OSError:
                logger.debug("could not tighten mode on %s", path.parent, exc_info=True)
            atomic_write(
                path,
                json.dumps({"slot_key": slot_key, "cron_key": cron_key}),
                fsync=True,
                restrict_to_owner=True,
            )
    except OSError:
        logger.warning("could not persist the cron creator of slot %r", slot_key, exc_info=True)


def witnessed_cron_creator(slot_key: str) -> str:
    """The cron key this store records for *slot_key*, or ``""`` when none is recorded."""
    if not slot_key:
        return ""
    try:
        raw = json.loads(_witness_path(slot_key).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return ""
    if not isinstance(raw, dict) or raw.get("slot_key") != slot_key:
        # The digest names the file, the payload names the key: a file whose key
        # differs is not this slot's, whatever produced it.
        return ""
    cron_key = raw.get("cron_key")
    return cron_key if isinstance(cron_key, str) else ""


def forget_cron_slot_creator(slot_key: str) -> None:
    """Drop *slot_key*'s witness, once its transcript is deleted.

    Keeps the store tracking live slots rather than every one ever opened, and
    stops a witness from outliving its slot into a later reuse of the same key.
    """
    if not slot_key:
        return
    with _WRITE_LOCK:
        try:
            _witness_path(slot_key).unlink(missing_ok=True)
        except OSError:
            logger.warning("could not forget the cron creator of slot %r", slot_key, exc_info=True)


def _migration_marker_path() -> Path:
    return cron_slot_witness_dir() / _MIGRATION_MARKER_NAME


def migration_window_open() -> bool:
    """Whether this is still the first gateway start after the fix shipped.

    A pure read of the marker file, never a cached process global: the data home
    is per-test in the suite and the marker is per-home, so a stale cache would
    bleed one test's verdict into the next. While the marker is absent the startup
    restore vouches a pre-upgrade ``cron:`` stamp on first use; once
    :func:`close_migration_window` writes it, every later start trusts only stamps
    this store recorded.
    """
    return not _migration_marker_path().exists()


def close_migration_window() -> None:
    """Record that the first-start migration has run, closing the window.

    Called by ``session_restore`` once the startup restore finishes. Idempotent:
    a later start finds the marker and never reopens the window. Best effort — a
    failed marker write leaves the window open for one more start, which re-vouches
    the same existing stamps, never a new forgery of a slot that did not exist.
    """
    marker = _migration_marker_path()
    try:
        with _WRITE_LOCK:
            marker.parent.mkdir(parents=True, exist_ok=True)
            try:
                platform_compat.restrict_dir_to_owner(marker.parent)
            except OSError:
                logger.debug("could not tighten mode on %s", marker.parent, exc_info=True)
            atomic_write(marker, "1", fsync=True, restrict_to_owner=True)
    except OSError:
        logger.warning("could not record the cron-slot-witness migration marker", exc_info=True)

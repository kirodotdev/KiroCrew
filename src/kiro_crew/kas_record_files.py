"""Delete a released KAS session's record from disk, when that is the same as the engine's delete.

The ``released_sessions`` sweep deletes a KAS record by sending ``_kiro/session/delete``
to the background engine. That delete reads the engine's whole session store before
it answers (KAS 0.66.157, ``deleteSubagentSessionsOwnedBy`` -> ``listAllSessions``),
about 20 s and 20-30 CPU seconds a delete on a store of 30,000 workspace buckets.
For a record no engine holds, the engine's delete ends in the same place as removing
the session's own directory: the engine removes ``<bucket>/<id>/`` and then the row
in the bucket's ``.index/index.json``, and an engine that next lists the bucket sees
that its directory changed and walks it again. So this module removes the directory
itself when every one of these holds, and otherwise leaves the record to the engine:

1. The id is ``sess_<uuid>`` and the directory resolves to exactly
   ``<kiro home>/sessions/<16 hex>/<id>``, a real directory, not a link.
2. No live engine on this host holds the session: ``<kiro home>/session-leases/
   <id>.lease`` is absent, or names this host and a process that has exited.
3. Nothing else depends on it: its bucket has no ``workflows/`` directory, and no row of
   the bucket's index names it as the owner of a subagent session.

Nothing else is touched: not ``.index/``, ``session-index/`` or ``session-leases/``.
The engine repairs its own indexes.

This reads a layout private to KAS, written against 0.66.157. A layout this module does
not recognise (no bucket directories, an index it cannot read) is never acted on: the
record goes to the engine's delete, as before.
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
from collections.abc import Collection
from pathlib import Path

from kiro_crew.config.paths import kiro_home
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.platform_compat_files import rmtree_force
from kiro_crew.platform_compat_liveness import pid_exists

logger = logging.getLogger(__name__)

_SESSION_ID_RE = re.compile(r"sess_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_BUCKET_RE = re.compile(r"[0-9a-f]{16}")

#: The answers of :func:`delete_unheld`, per session id.
DELETED = "deleted"  # the directory was removed
ABSENT = "absent"  # no bucket holds it: nothing to delete
ENGINE = "engine"  # a condition did not hold: the engine's delete is needed
LATER = "later"  # runtime fabric only: held, or a file of it is open; asked again, never the engine


def _sessions_root() -> Path:
    return kiro_home() / "sessions"


def _leases_dir() -> Path:
    return kiro_home() / "session-leases"


def _held(session_id: str) -> bool:
    """Whether a live engine on this host may hold *session_id*, from its lease file.

    Anything this cannot prove free reads as held: a lease it cannot read, one from
    another host, or one whose process is still there.
    """
    lease = _leases_dir() / f"{session_id}.lease"
    if runtime_fabric_on():
        from kiro_crew.kas_session_end_fabric import left_behind  # noqa: PLC0415 -- on only

        if left_behind(lease):
            return False
    try:
        data = json.loads(lease.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    if not isinstance(data, dict):
        return True
    pid = data.get("pid")
    if data.get("hostId") != socket.gethostname() or not isinstance(pid, int) or pid <= 0:
        return True
    return pid_exists(pid)


def _owns_dependents(bucket: Path, session_id: str) -> bool:
    """Whether the bucket holds something the engine's delete would cascade to.

    A ``workflows/`` directory, or an index row whose ``ownerSessionId`` is this id.
    An index it cannot read counts as one: only the engine can tell then.
    """
    if (bucket / "workflows").exists():
        return True
    if runtime_fabric_on():
        # No index says nothing: with the fabric on a bucket has one only if another
        # program, or an engine's own delete, made it.
        from kiro_crew.kas_session_end_fabric import may_have_children  # noqa: PLC0415 -- on only

        if may_have_children(bucket / session_id):
            return True
    index = bucket / ".index" / "index.json"
    try:
        data = json.loads(index.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return True
    return any(_names_owner(entry, session_id) for entry in entries)


def _names_owner(node: object, session_id: str) -> bool:
    """Whether an ``ownerSessionId`` anywhere in *node* is *session_id*."""
    if isinstance(node, dict):
        if node.get("ownerSessionId") == session_id:
            return True
        return any(_names_owner(v, session_id) for v in node.values())
    if isinstance(node, list):
        return any(_names_owner(v, session_id) for v in node)
    return False


def _locate(root: Path, wanted: Collection[str]) -> tuple[dict[str, Path], set[str]] | None:
    """Map each wanted id to its bucket. ``None`` when the store's layout is not known.

    The second item names the ids some bucket could not be searched for: only a
    bucket that answers "no such entry" proves a record is not there.
    """
    found: dict[str, Path] = {}
    unsure: set[str] = set()
    buckets = 0
    with os.scandir(root) as it:
        for bucket in it:
            # A bucket behind a link is still searched, so a record there is found and
            # then refused by the resolved-path check, never taken for absent.
            if not _BUCKET_RE.fullmatch(bucket.name) or not bucket.is_dir():
                continue
            buckets += 1
            for sid in wanted:
                if sid in found:
                    continue
                try:
                    os.lstat(os.path.join(bucket.path, sid))
                except FileNotFoundError:
                    continue
                except OSError:
                    unsure.add(sid)
                    continue
                found[sid] = Path(bucket.path)
    return (found, unsure) if buckets else None


def delete_unheld(session_ids: Collection[str]) -> dict[str, str]:
    """Delete from disk the records of *session_ids* that meet every condition above.

    Answers ``DELETED``, ``ABSENT`` or ``ENGINE`` for each id. Blocking: call it off
    the event loop. Never raises ``OSError``: a store it cannot read answers
    ``ENGINE`` for every id.
    """
    answers = {sid: ENGINE for sid in session_ids}
    wanted = [sid for sid in session_ids if isinstance(sid, str) and _SESSION_ID_RE.fullmatch(sid)]
    if not wanted:
        return answers
    root = _sessions_root()
    try:
        real_root = root.resolve(strict=True)
        located = _locate(real_root, wanted)
    except FileNotFoundError:
        return answers
    except OSError:
        logger.warning("kas record files: the session store cannot be read", exc_info=True)
        return answers
    if located is None:
        return answers
    found, unsure = located
    for sid in wanted:
        try:
            if _held(sid):
                if runtime_fabric_on():
                    answers[sid] = LATER
                continue
            bucket = found.get(sid)
            if bucket is None:
                if sid in unsure:
                    continue
                answers[sid] = ABSENT
                continue
            target = bucket / sid
            if target.is_symlink() or not target.is_dir():
                continue
            # The path the engine uses, after every link is resolved, and nothing else.
            if target.resolve(strict=True).parent != real_root / bucket.name:
                continue
            if bucket.resolve(strict=True).parent != real_root:
                continue
            if _owns_dependents(bucket, sid):
                continue
            checked = target.lstat()
            # ``expect``: the directory checked above, not one put at its path since.
            if rmtree_force(target, expect=(checked.st_dev, checked.st_ino)):
                answers[sid] = DELETED
            elif runtime_fabric_on():
                answers[sid] = LATER
        except Exception:  # noqa: BLE001 - one record never stops the rest of the sweep
            # Its answer stays ENGINE, so the engine's delete still runs for it.
            logger.warning("kas record files: could not delete one record", exc_info=True)
    return answers

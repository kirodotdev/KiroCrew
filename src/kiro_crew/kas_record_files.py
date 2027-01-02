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

One call parses a bucket's index once, however many of its records are due, and again
only when the file on disk is another one (``_IndexOwners``).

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


def _owns_dependents(bucket: Path, session_id: str, owners: _IndexOwners) -> bool:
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
    named = owners.of(bucket)
    return named is None or session_id in named


class _IndexOwners:
    """The ids of one :func:`delete_unheld` call that each bucket's index names as an owner.

    A bucket's index holds a row for every session of its workspace, and each row
    carries that session's whole agent configuration. The index of a workspace that
    scheduled jobs run in is hundreds of megabytes and takes seconds to parse, with
    the interpreter held for all of it. The due records of one sweep mostly share a
    bucket, so its index is parsed once and each of them is answered from the owners
    found in it.

    Every answer opens the index, and parses it again when the open file is not the
    one that was parsed: another inode, size or modification time. KAS replaces its
    index by a rename (0.66.179), so a new index is another file, and an answer is as
    current as one parsed for that record alone. An index that cannot be opened or
    read leaves its record to the engine, and that failure is not kept: the next
    record asks the disk again.

    Only owners among the call's own ids are kept. No answer needs another, and what
    one call holds then does not grow with the owners an index names.
    """

    def __init__(self, wanted: Collection[str]) -> None:
        self._wanted = frozenset(wanted)
        self._parsed: dict[Path, tuple[tuple[int, int, int], frozenset[str] | None]] = {}

    def of(self, bucket: Path) -> frozenset[str] | None:
        """Its owners among the call's ids: none without an index, ``None`` when unreadable."""
        try:
            with (bucket / ".index" / "index.json").open(encoding="utf-8") as index:
                found = os.fstat(index.fileno())
                stamp = (found.st_ino, found.st_size, found.st_mtime_ns)
                kept = self._parsed.get(bucket)
                if kept is not None and kept[0] == stamp:
                    return kept[1]
                text = index.read()
        except FileNotFoundError:
            return frozenset()
        except (OSError, UnicodeDecodeError):
            return None
        # Parsed with the file closed: an open file cannot be renamed over on Windows,
        # and a parse takes seconds. Kept under the stamp the open file had before the
        # read, so a file rewritten while it was read is parsed again for the next record.
        owners = _parse_owners(text, self._wanted)
        self._parsed[bucket] = (stamp, owners)
        return owners


def _parse_owners(text: str, wanted: frozenset[str]) -> frozenset[str] | None:
    """The ids of *wanted* that an ``ownerSessionId`` anywhere in an index's rows names.

    ``None`` when the text is not the layout this module knows.
    """
    try:
        data = json.loads(text)
    except ValueError:
        return None
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return None
    owners: set[str] = set()
    pending: list[object] = [entries]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            owner = node.get("ownerSessionId")
            # A session id is a string, so a value of another type names no session.
            if isinstance(owner, str) and owner in wanted:
                owners.add(owner)
            pending.extend(v for v in node.values() if isinstance(v, (dict, list)))
        elif isinstance(node, list):
            pending.extend(v for v in node if isinstance(v, (dict, list)))
    return frozenset(owners)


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
    owners = _IndexOwners(wanted)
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
            if _owns_dependents(bucket, sid, owners):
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

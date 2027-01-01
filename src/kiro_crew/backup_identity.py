"""Identity hashes: what two homes must agree on after a restore.

Each function reduces one kind of item to a sha256 over fields that survive a restore, and
leaves out run state a restore changes on purpose (a cron's ``enabled``/``paused``, next
and last run times, a transcript segment's ``retain`` flag, a cron ``env`` value that was
blanked). The same functions run over the staged copies at backup and over the restored
home, so a mismatch means content changed, not bookkeeping.

Every value is length-prefixed before it is hashed, so no two different rows can share a
byte stream by moving a boundary.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

#: What a session header's ``project`` hashes as when the path is outside the home anchor
#: or absent. Restore drops a path outside the home that the target does not have, so both
#: sides read as dropped (the R2 rule).
DROPPED = "<dropped>"

#: The anchor-relative form of a project path inside the home anchor.
_HOME_TOKEN = "<home>"


def _feed(h: Any, *parts: str | bytes) -> None:
    for part in parts:
        raw = part if isinstance(part, bytes) else part.encode("utf-8")
        h.update(len(raw).to_bytes(8, "big"))
        h.update(raw)


def _digest(rows: Iterable[tuple[str | bytes, ...]]) -> str:
    h = hashlib.sha256()
    for row in sorted(rows, key=lambda r: [x if isinstance(x, bytes) else x.encode() for x in r]):
        _feed(h, *row)
        h.update(b"\n")
    return h.hexdigest()


def memory_identity(rows: Iterable[Mapping[str, Any]]) -> str:
    """(id, content, kind, tags, store name) per memory row; tag order is not identity."""
    return _digest(
        (
            str(r["id"]),
            str(r["content"]),
            str(r["kind"]),
            "\x1f".join(sorted(str(t) for t in r.get("tags") or [])),
            str(r["store"]),
        )
        for r in rows
    )


def pin_identity(memory_ids: Iterable[str]) -> str:
    return _digest((str(i),) for i in memory_ids)


def lesson_identity(rows: Iterable[tuple[str, str]]) -> str:
    return _digest((str(i), str(text)) for i, text in rows)


def _project_token(project: object, home_anchor: str) -> str:
    """The header ``project`` as both sides can compare it."""
    if not isinstance(project, str) or not project or project == DROPPED:
        return DROPPED
    anchor = home_anchor.rstrip("/\\")
    norm = project.replace("\\", "/")
    base = anchor.replace("\\", "/")
    if norm == base:
        return _HOME_TOKEN
    if norm.startswith(base + "/"):
        return _HOME_TOKEN + norm[len(base) :]
    return DROPPED


def session_identity(
    key: str,
    header: Mapping[str, Any],
    message_rows: Sequence[bytes],
    *,
    home_anchor: str,
) -> str:
    """(key, sha256 of the message rows in order, the header without its volatile fields).

    The header's ``project`` is normalized by *home_anchor* and reads :data:`DROPPED` when
    it lies outside it; ``retain`` is ignored because restore sets it on archive segments.
    """
    rows = hashlib.sha256()
    for row in message_rows:
        _feed(rows, row)
    fixed = {k: v for k, v in header.items() if k not in {"project", "retain", "key"}}
    head = "\x1f".join(f"{k}={fixed[k]!r}" for k in sorted(fixed))
    project = _project_token(header.get("project"), home_anchor)
    return _digest([(key, rows.hexdigest(), head, project)])


def _canonical(value: Any) -> Any:
    """*value* with every mapping key-sorted and every null member dropped, for hashing."""
    if isinstance(value, Mapping):
        return {str(k): _canonical(v) for k, v in sorted(value.items()) if v is not None}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    return value


def _schedule_token(schedule: Any) -> str:
    """The schedule as one string that two equivalent spellings share.

    A mapping is encoded as JSON with sorted keys, so key order and an explicit null
    are not identity; a plain string is used as it is.
    """
    if not schedule:
        return ""
    if isinstance(schedule, str):
        return schedule
    return json.dumps(_canonical(schedule), sort_keys=True, separators=(",", ":"))


def _script_token(script: Any) -> str:
    """A ``<config_dir>/crons/x.py:func`` reference without the host's config dir.

    The function selector stays: two jobs over one file that call different functions
    run different code. Backslashes read as separators and the directory above
    ``crons/`` is dropped, so the same job on two homes compares equal.
    """
    ref = str(script or "").strip()
    if not ref:
        return ""
    path, _, selector = ref.rpartition(":")
    if not path or len(path) == 1 or "/" in selector or "\\" in selector:
        path, selector = ref, ""  # no selector (or a Windows drive letter)
    path = path.replace("\\", "/")
    _, sep, tail = path.rpartition("/crons/")
    path = "crons/" + tail if sep else path
    return f"{path}:{selector}" if selector else path


def cron_identity(jobs: Iterable[Mapping[str, Any]]) -> str:
    """(id, schedule, message, command, script ref and sha256, dispatch agents, env KEYS).

    The dispatch target is part of identity: the persisted ``agent_id``, the ordered
    ``agent_sequence`` and the script reference with its function selector. Run state is
    not.
    """
    return _digest(
        (
            str(j["id"]),
            _schedule_token(j.get("schedule")),
            str(j.get("message") or ""),
            str(j.get("command") or ""),
            str(j.get("script_sha256") or ""),
            _script_token(j.get("script")),
            str(j.get("agent_id") or j.get("agent") or ""),
            json.dumps([str(a) for a in (j.get("agent_sequence") or [])]),
            "\x1f".join(sorted(str(k) for k in (j.get("env") or {}))),
        )
        for j in jobs
    )


def _raise(exc: OSError) -> None:
    raise exc


def tree_identity(root: Path) -> str:
    """sha256 over every file's relative path and bytes under *root*, in path order.

    A directory that cannot be listed or a file that cannot be read raises: a digest over
    a partial tree would read as a valid identity.
    """
    h = hashlib.sha256()
    base = Path(root)
    for dirpath, dirnames, filenames in os.walk(base, onerror=_raise):
        dirnames.sort()
        for name in sorted(filenames):
            path = Path(dirpath) / name
            _feed(h, path.relative_to(base).as_posix())
            _feed(h, hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def skill_identity(name: str, skill_root: Path) -> str:
    """(name, sha256 of the skill tree)."""
    return _digest([(name, tree_identity(skill_root))])

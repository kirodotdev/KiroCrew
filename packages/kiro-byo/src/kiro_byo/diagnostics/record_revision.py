"""Read-only retained-record revision marker, independent of dashboard projections."""
import hashlib
import json

from ..paths import app_home

def records_revision_snapshot() -> dict[str, str]:
    """Cheap cross-process activity marker for an *open* Records view.

    No JSON decoding, no directory enumeration, no periodic background task.
    The ACP writes runs atomically, so the directory timestamp captures new
    and replaced Run files; trace/telemetry use their own file timestamps.
    The marker is only an invalidation hint, never recovery or audit evidence.
    """
    home = app_home()
    paths = (home / "data" / "telemetry" / "turns.jsonl",
             home / "data" / "runtime_trace" / "events.jsonl",
             home / "data" / "runs")
    changes = []
    for path in paths:
        try:
            stat = path.stat()
            changes.append((stat.st_mtime_ns, stat.st_size))
        except FileNotFoundError:
            changes.append((0, 0))
        except OSError:
            # Never return a falsely stable marker if the storage is unreadable.
            return {"revision": "unavailable"}
    payload = json.dumps(changes, separators=(",", ":")).encode("ascii")
    return {"revision": hashlib.sha256(payload).hexdigest()[:24]}

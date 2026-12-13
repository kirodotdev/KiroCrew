"""Short-lived cross-process connection availability observations, never quality or trust.

Only hashes of connection identities and Crew-turn IDs are persisted. This file
is not a permission cache, backoff scheduler, or a reason to replay requests.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Sequence

from ..paths import app_home
from ..state_io import _atomic_json_write, _file_transaction_lock

_MAX_BYTES = 64 * 1024
_WINDOW = 120.0


def _location() -> Path:
    home = app_home()
    target = home / "data" / "connection_health.json"
    for entry in (home, target.parent, target):
        if entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction()):
            raise PermissionError("redirected connection health store")
    return target


def _fingerprint(provider: Any) -> str:
    # Advisory scope only, not an authentication fingerprint. The versioned
    # structured input avoids sharing cooldown across different effective
    # request settings (including credentials supplied as secret headers).
    # Old keys simply expire under the existing short retention window.
    identity = {
        "scope": "byo-connection-health-v2",
        "id": str(provider.id), "endpoint": str(provider.base_url),
        "api_key": str(provider.api_key),
        "revision": str(getattr(provider, "connection_revision", "")),
        "transport": str(getattr(provider, "type", "")),
        "path": str(getattr(provider, "chat_completions_path", "")),
        "credential_ref": str(getattr(provider, "credential_ref", "")),
        "headers": getattr(provider, "headers", {}),
        "extra_body": getattr(provider, "extra_body", {}),
        "platform": str(getattr(provider, "platform_id", "")),
        "product": str(getattr(provider, "product_id", "")),
        "profile": str(getattr(provider, "profile_id", "")),
    }
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True).encode()).hexdigest()


def _load_state(path: Path, now: float) -> tuple[dict[str, dict[str, Any]], bool]:
    """Return validated observations and whether stale fields need pruning."""
    try:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("oversized health state")
        data = json.loads(raw)
    except FileNotFoundError:
        return {}, False
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("connections"), dict):
        raise ValueError("malformed connection health state")
    safe = {}
    for key, item in data["connections"].items():
        if (not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key) or not isinstance(item, dict)
                or type(item.get("failures")) is not int or not 0 <= item["failures"] <= 100
                or type(item.get("last")) not in {float, int}
                or type(item.get("until")) not in {float, int}
                or not isinstance(item.get("request", ""), str)
                or (item.get("request", "") and not re.fullmatch(r"[0-9a-f]{64}", item["request"]))):
            continue
        # Drop expired and clock-skewed observations, not a lasting blacklist.
        if not (now - _WINDOW <= item["last"] <= now + 5
                and 0 <= item["until"] <= item["last"] + _WINDOW):
            continue
        safe[key] = {"failures": item["failures"], "last": item["last"],
                     "until": item["until"], "request": item.get("request", "")}
        if len(safe) >= 256:
            break
    return safe, safe != data["connections"]


def _load(path: Path, now: float) -> dict[str, dict[str, Any]]:
    return _load_state(path, now)[0]


def _transaction(provider: Any | None, action: str, *, request_id: str = "",
                 lock_timeout: float = 15.0) -> float:
    path = _location()
    now = time.time()
    with _file_transaction_lock(path, timeout=lock_timeout):
        records, needs_prune = _load_state(path, now)
        if action == "clear":
            records.clear()
        else:
            assert provider is not None
            key = _fingerprint(provider)
            if action == "success":
                if records.pop(key, None) is None and not needs_prune:
                    return 0.0
            elif action == "failure":
                item = records.get(key, {"failures": 0, "last": 0.0, "until": 0.0, "request": ""})
                request_digest = hashlib.sha256(request_id.encode()).hexdigest() if request_id else ""
                if not request_digest or item.get("request") != request_digest:
                    item["failures"] = min(100, int(item["failures"]) + 1) if now - float(item["last"]) <= _WINDOW else 1
                    item["last"] = now
                    item["request"] = request_digest
                    if item["failures"] >= 2:
                        delay = min(120.0, 30.0 * 2 ** min(item["failures"] - 2, 2))
                        item["until"] = max(float(item["until"]), now + delay)
                    records[key] = item
                else:
                    return max(0.0, min(120.0, float(item["until"]) - now))
            elif action != "remaining":
                raise ValueError("unsupported health operation")
        if action in {"failure", "success", "clear"}:
            if len(records) > 256:
                records = dict(list(records.items())[-256:])
            _atomic_json_write(path, {"version": 1, "connections": records})
        if action in {"clear", "success"}:
            return 0.0
        item = records.get(key, {})
        return max(0.0, min(120.0, float(item.get("until", 0.0)) - now))


def remaining(provider: Any, *, lock_timeout: float = 15.0) -> float:
    return _transaction(provider, "remaining", lock_timeout=lock_timeout)


def failure(provider: Any, *, request_id: str = "") -> float:
    return _transaction(provider, "failure", request_id=request_id)


def success(provider: Any) -> None:
    _transaction(provider, "success")


def clear() -> None:
    _transaction(None, "clear")


def remaining_many(providers: Sequence[Any], *, lock_timeout: float = 15.0) -> tuple[float, ...]:
    """One coherent, route-local read of the existing advisory ledger.

    No cached data survives this call; later execution boundaries still recheck.
    Keep identical connection fingerprints, validation and lock policy.
    """
    if not providers:
        return ()
    path = _location()
    with _file_transaction_lock(path, timeout=lock_timeout):
        now = time.time()
        records = _load(path, now)
        return tuple(max(0.0, min(120.0, float(records.get(_fingerprint(provider), {}).get("until", 0.0)) - now))
                     for provider in providers)

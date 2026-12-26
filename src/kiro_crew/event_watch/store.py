"""Where watches live: the owner's settings, and what each watch has seen.

Both sit in the webhook store's directory (``webhooks.SECRETS_DIRNAME``) because they need
what it already has: the OS sandbox hides it from every spawned command, and the tool gate
refuses its paths. An agent that could write here would choose a command the gateway runs
and the instruction a wake carries. ``watches.json`` holds the settings; each watch's state
has a file of its own under ``watch-state/``, so a poll rewrites only its own memory.
Reads, locks and writes are the webhook store's: a file that cannot be read is an error,
never an empty list, and every write is atomic and owner-only.
"""

from __future__ import annotations

import re
import secrets
import time
from dataclasses import asdict, fields
from pathlib import Path
from typing import Any

from kiro_crew import webhooks
from kiro_crew.event_watch.engine import WatchState
from kiro_crew.owner_only_files import mkdirs_owner_only

WATCHES_FILENAME = "watches.json"
STATE_DIRNAME = "watch-state"
MAX_WATCHES = 50

#: A watch paused by the owner; any other reason is the failure's code.
PAUSED_BY_OWNER = "owner"
WATCH_ID_PREFIX = "wat_"
_ID_RE = re.compile(rf"{WATCH_ID_PREFIX}[0-9a-f]{{8}}")


def _uncut(row: dict[str, Any], polled: dict[str, Any]) -> bool:
    """Whether *row* is the watch *polled* was, not turned off since."""
    return row["id"] == polled["id"] and row.get("cut_at") == polled.get("cut_at")


class WatchStore:
    def __init__(self, base_dir: Path | None = None) -> None:
        self._dir = (base_dir or webhooks.config_dir()) / webhooks.SECRETS_DIRNAME

    @property
    def path(self) -> Path:
        return self._dir / WATCHES_FILENAME

    def exists(self) -> bool:
        return self.path.exists()

    def watches(self) -> list[dict[str, Any]]:
        raw = webhooks._read_json(self.path, {"watches": []})
        rows = raw.get("watches") if isinstance(raw, dict) else None
        if not isinstance(rows, list) or not all(
            isinstance(row, dict)
            and isinstance(row.get("id"), str)
            and isinstance(row.get("params"), dict)
            and isinstance(row.get("target"), dict)
            for row in rows
        ):
            raise webhooks.WebhookStoreUnreadable(
                f"webhook store at {self.path.name} has an unexpected shape; "
                "refusing to overwrite it"
            )
        return rows

    def get(self, watch_id: str) -> dict[str, Any] | None:
        return next((row for row in self.watches() if row["id"] == watch_id), None)

    def _write(self, rows: list[dict[str, Any]]) -> None:
        webhooks.write_json_atomic(self.path, {"watches": rows})

    def create(
        self,
        *,
        label: str,
        source: str,
        params: dict[str, str],
        target: dict[str, str],
        instruction: str,
        interval: int,
    ) -> dict[str, Any]:
        """Store a new watch, enabled. Raises ``WebhookError`` at the cap or a bad label."""
        row = {
            "id": f"{WATCH_ID_PREFIX}{secrets.token_hex(4)}",
            "label": webhooks.sanitize_label(label),
            "source": source,
            "params": dict(params),
            "target": dict(target),
            "instruction": instruction,
            "interval_seconds": interval,
            "enabled": True,
            "paused_reason": "",
            "created_at": time.time(),
        }
        with webhooks.locked(self.path):
            rows = self.watches()
            if len(rows) >= MAX_WATCHES:
                raise webhooks.WebhookError(f"watch limit reached ({MAX_WATCHES})")
            self._write([*rows, row])
        return row

    def update(self, watch_id: str, **changes: Any) -> dict[str, Any] | None:
        """Set *changes* on one watch; None when it is gone.

        Turning it off stamps ``cut_at``, so what it still has queued never runs.
        """
        with webhooks.locked(self.path):
            rows = self.watches()
            row = next((r for r in rows if r["id"] == watch_id), None)
            if row is None:
                return None
            row.update(changes)
            if changes.get("enabled") is False:
                row["cut_at"] = time.time()
            self._write(rows)
        return row

    def pause_failed(self, polled: dict[str, Any], code: str) -> bool:
        """Pause a watch whose polls keep failing, unless the owner turned it off since
        *polled* was read. Whether it did.

        No ``cut_at``: what it found before still reaches its chat.
        """
        with webhooks.locked(self.path):
            rows = self.watches()
            for row in rows:
                if _uncut(row, polled) and row.get("enabled") is True:
                    row.update(enabled=False, paused_reason=code)
                    self._write(rows)
                    return True
        return False

    def delete(self, watch_id: str) -> bool:
        with webhooks.locked(self.path):
            rows = self.watches()
            kept = [row for row in rows if row["id"] != watch_id]
            if len(kept) == len(rows):
                return False
            self._write(kept)
            self._state_path(watch_id).unlink(missing_ok=True)
        return True

    # -- what a watch has seen --

    def _state_path(self, watch_id: str) -> Path:
        if _ID_RE.fullmatch(watch_id) is None:
            raise webhooks.WebhookError("invalid watch id")
        return self._dir / STATE_DIRNAME / f"{watch_id}.json"

    def load_state(self, watch_id: str) -> WatchState:
        raw = webhooks._read_json(self._state_path(watch_id), {})
        if not isinstance(raw, dict):
            raise webhooks.WebhookStoreUnreadable("a watch's state file has an unexpected shape")
        known = {f.name for f in fields(WatchState)}
        return WatchState(**{key: value for key, value in raw.items() if key in known})

    def saved_at(self, watch_id: str) -> float | None:
        """When a check last saved something, None before the first one."""
        try:
            return self._state_path(watch_id).stat().st_mtime
        except OSError:
            return None

    def save_state(self, polled: dict[str, Any], state: WatchState) -> bool:
        """Write *state*, unless the watch was deleted (its file stays gone) or turned off
        since *polled* was read: a watch turned on again starts with no memory. Whether it
        did."""
        with webhooks.locked(self.path):
            if not any(_uncut(row, polled) for row in self.watches()):
                return False
            path = self._state_path(polled["id"])
            mkdirs_owner_only(path.parent)
            webhooks.write_json_atomic(path, asdict(state))
        return True

    def forget(self, watch_id: str) -> None:
        """Drop what a watch has seen, so its next poll only records what is there."""
        with webhooks.locked(self.path):
            self._state_path(watch_id).unlink(missing_ok=True)

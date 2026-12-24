"""Records for settings saved in the portal: section documents, sealed secrets, setup.

* ``settings``: one JSON document per settings section
  (:mod:`~kiro_crew.kirocrew_server.settings` names the sections), with who saved
  it and when. A section with no row reads from ``server.json``.
* ``vault``: secrets typed into the portal, each sealed by
  :class:`~kiro_crew.kirocrew_server.secret_box.SecretBox` under the context
  ``vault:<name>``, with a hint of its last characters for the portal to show.
  The plain value never reaches this table, a log or an answer.
* ``meta.setup_code``: the sealed one-time code that claims a server with no
  admin (:mod:`~kiro_crew.kirocrew_server.setup`), dropped when setup completes.

Mixed into :class:`~kiro_crew.kirocrew_server.store.Store`; every method runs under
the store's lock like the rest of it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    import sqlite3

    from kiro_crew.kirocrew_server.store import _Transaction

SETTINGS_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    section TEXT PRIMARY KEY,
    doc_json TEXT NOT NULL,
    updated_at REAL NOT NULL,
    updated_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vault (
    name TEXT PRIMARY KEY,
    sealed TEXT NOT NULL,
    hint TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    updated_by TEXT NOT NULL
);
"""
SETUP_CODE_KEY = "setup_code"


@dataclass(frozen=True)
class SavedSection:
    section: str
    doc: dict[str, Any]
    updated_at: float
    updated_by: str


@dataclass(frozen=True)
class VaultEntry:
    """A stored secret's public facts; never its value."""

    name: str
    hint: str
    updated_at: float
    updated_by: str

    def to_public(self) -> dict[str, Any]:
        return {"name": self.name, "hint": self.hint, "updated_at": self.updated_at}


class SettingsRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _tx(self) -> _Transaction: ...

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

    # -- section documents ------------------------------------------------------------
    def saved_sections(self) -> dict[str, SavedSection]:
        out: dict[str, SavedSection] = {}
        for row in self._all("SELECT * FROM settings ORDER BY section"):
            try:
                doc = json.loads(row["doc_json"])
            except ValueError:
                continue
            if isinstance(doc, dict):
                out[row["section"]] = SavedSection(
                    row["section"], doc, row["updated_at"], row["updated_by"]
                )
        return out

    def save_section(
        self,
        section: str,
        doc: dict[str, Any],
        actor: str,
        *,
        secrets: Optional[dict[str, tuple[str, str]]] = None,
        drop_secrets: tuple[str, ...] = (),
    ) -> None:
        """Save one section's document and its secrets in one transaction.

        ``secrets`` maps a vault name to ``(sealed, hint)``; ``drop_secrets`` are
        names the saved document does not refer to.
        """
        now = self.clock()
        with self._tx() as db:
            for name, (sealed, hint) in (secrets or {}).items():
                db.execute(
                    "INSERT OR REPLACE INTO vault (name, sealed, hint, updated_at, updated_by)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (name, sealed, hint, now, actor),
                )
            for name in drop_secrets:
                db.execute("DELETE FROM vault WHERE name = ?", (name,))
            db.execute(
                "INSERT OR REPLACE INTO settings (section, doc_json, updated_at, updated_by)"
                " VALUES (?, ?, ?, ?)",
                (section, json.dumps(doc, sort_keys=True), now, actor),
            )

    def forget_section(self, section: str, drop_secrets: tuple[str, ...] = ()) -> bool:
        """Drop a section's saved document (and the secrets only it named)."""
        with self._tx() as db:
            for name in drop_secrets:
                db.execute("DELETE FROM vault WHERE name = ?", (name,))
            return db.execute("DELETE FROM settings WHERE section = ?", (section,)).rowcount > 0

    # -- the vault -------------------------------------------------------------------
    def vault_entries(self) -> dict[str, VaultEntry]:
        rows = self._all("SELECT name, hint, updated_at, updated_by FROM vault ORDER BY name")
        return {
            r["name"]: VaultEntry(r["name"], r["hint"], r["updated_at"], r["updated_by"])
            for r in rows
        }

    def vault_sealed(self, name: str) -> Optional[str]:
        row = self._one("SELECT sealed FROM vault WHERE name = ?", (name,))
        return str(row["sealed"]) if row is not None else None

    # -- the setup code --------------------------------------------------------------
    def setup_code_sealed(self) -> Optional[str]:
        row = self._one("SELECT value FROM meta WHERE key = ?", (SETUP_CODE_KEY,))
        return str(row["value"]) if row is not None else None

    def keep_setup_code(self, sealed: str) -> str:
        """Store ``sealed`` unless a code is stored already; the one stored."""
        with self._tx() as db:
            db.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)", (SETUP_CODE_KEY, sealed)
            )
            row = db.execute("SELECT value FROM meta WHERE key = ?", (SETUP_CODE_KEY,)).fetchone()
        return str(row["value"])

    def drop_setup_code(self) -> None:
        self._run("DELETE FROM meta WHERE key = ?", (SETUP_CODE_KEY,))

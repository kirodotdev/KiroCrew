"""One chat's transcript as a change first found it, so the change never starts the file.

A metadata write starts the file of a chat that has none. For a chat that was permanently
deleted, that would leave a file with a metadata line and no messages, and nothing tells such
a chat from one that was never saved: another gateway on the same folder can have deleted it.
A caller that passes a :class:`TranscriptWitness` along has every write judged inside the lock
the write takes, the one a delete unlinks under, and none of them starts a file.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog


class TranscriptWitness:
    """*key*'s file, which every write must find again. Its methods block: call them off the
    event loop."""

    def __init__(self, key: str, *, created_at: str = "") -> None:
        self.key = key
        self.created_at = created_at
        #: There is no file, or another one is in its place.
        self.gone = False

    @classmethod
    def read(cls, log: ConversationLog, key: str) -> TranscriptWitness:
        metadata, _readable = log.get_metadata_status(key)
        witness = cls(key, created_at=str(metadata.get("created_at") or ""))
        witness.gone = not log._path(key).exists()
        return witness

    def _another(self, metadata: Mapping[str, Any]) -> bool:
        # A line without a time is a legacy one, no evidence of another file.
        found = str(metadata.get("created_at") or "")
        return bool(self.created_at and found and found != self.created_at)

    def update_metadata_if(
        self,
        log: ConversationLog,
        key: str,
        fields: dict,
        guard: Callable[[dict], bool],
        **options: Any,
    ) -> bool:
        """``log.update_metadata_if`` that refuses once the file is gone, and says so."""
        if key != self.key or self.gone:
            return False

        def _same_file(metadata: dict) -> bool:
            if self._another(metadata):
                self.gone = True
                return False
            return guard(metadata)

        saved = log.update_metadata_if(key, fields, _same_file, require_existing=True, **options)
        if not saved and not log._path(key).exists():
            self.gone = True
        return saved

    def deleted(self, log: ConversationLog) -> bool:
        """Whether the file is gone now. A permanent delete stays, so no lock is needed."""
        if not self.gone:
            metadata, _readable = log.get_metadata_status(self.key)
            self.gone = self._another(metadata) or not log._path(self.key).exists()
        return self.gone

"""The three reads that take a session's metadata line back onto a slot.

Each read is a frozen record of what its caller hands the metadata codec
(``metadata_codec.apply`` and ``metadata_codec.slot_args``): the open-tab
restore and a targeted rehydrate (:class:`Restore`), the boot restore of recent
sessions (:class:`Recent`), and a History resume or a transfer import
(:class:`Resume`). The codec's field table names, per row, which of these
purposes takes the value back. ``metadata_codec`` re-exports every name here,
and callers keep importing them from it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar

from kiro_crew.dashboard.chat_utils import slot_transcript_key

RESTORE = "restore"
RECENT = "recent"
RESUME = "resume"
PURPOSES: frozenset[str] = frozenset({RESTORE, RECENT, RESUME})
_STARTUP = frozenset({RESTORE, RECENT})


@dataclass(frozen=True)
class Restore:
    """A read for the open-tab restore or a targeted rehydrate.

    *name* is the slot name the reader restores under. *member* is the dm.json
    identity ``(member, mode)`` for a member key, or ``None``; a member binding
    pins the agent and the mode, so the line's are not read. *agent* is the
    committed agent choice (``_restored_agent_name``) an async reader prefetched
    off the loop; ``None`` reads it inline at the agent's row. *cfg*, *model_map*
    and *effort_marker* feed the model restore: the restore config, the agent-to-model map
    for a legacy line with no ``model``, and the off-loop validated-effort marker read.
    *first_row_at*, prefetched as *agent* is, is a line with no ``created_at``'s first row time.
    *transcript_key* is the file read when *name* does not lead to it (a result tab).
    """

    purpose: ClassVar[str] = RESTORE

    name: str
    member: tuple[str, str] | None = None
    agent: str | None = None
    cfg: Any = None
    model_map: Mapping[str, str] = field(default_factory=dict)
    effort_marker: bool = False
    first_row_at: str | None = None
    transcript_key: str = ""

    def own_transcript_key(self) -> str:
        return self.transcript_key or slot_transcript_key(self.name)


@dataclass(frozen=True)
class Recent(Restore):
    """A read for the boot restore of recent sessions.

    Everything :class:`Restore` takes, plus the session-list row it restores:
    *listing* supplies the title this restore shows (``list_sessions`` derives
    one for an untitled session), and *history_key* is that row's key.
    """

    purpose: ClassVar[str] = RECENT

    listing: Mapping[str, object] = field(default_factory=dict)
    history_key: str = ""


@dataclass(frozen=True)
class Resume:
    """A read for a History resume or a transfer import.

    *member* is the dm.json identity the resume verified, or ``None``.
    *request_title* names a session the line leaves untitled. *folder_unhidden*
    and *folder_checked_id* are the folder un-hide's verdict and the folder it is
    about. *disk_meta_observed* is whether the line was read off disk (an import
    synthesises it). *app* and *history_key* are construction inputs: the
    requesting app and the transcript being adopted; *first_row_at* is as on :class:`Restore`.
    """

    purpose: ClassVar[str] = RESUME

    member: tuple[str, str] | None = None
    request_title: str = ""
    folder_unhidden: bool = True
    folder_checked_id: str = ""
    disk_meta_observed: bool = True
    app: str = ""
    history_key: str = ""
    #: Whether a non-plain mode the line carries is kept, decided off the loop by the
    #: caller (``apps.hidden_sessions.resume_keeps_mode``); otherwise it resumes plain.
    keeps_mode: bool = True
    first_row_at: str | None = None


Purpose = Restore | Resume

"""This gateway's dashboard chats and their Kiro Agent session ids, as the session map records them.

A run's parent (``parentSessionId``) is the chat's Kiro Agent session when the run started,
and Kiro Agent keeps that parent after the chat moves to another session (a rewind forks
it). The router learns a chat's session on each of its turns
(:meth:`~kiro_crew.kas_workflows.router.KasWorkflowRouter.note_chat_session`); after a
gateway restart, until a chat's first turn, only the session map knows which chat a session
is. It keeps each chat's mapped session, the earlier ones (``previous_sids``,
:mod:`kiro_crew.session_map_sids`) and the chat's folder. :func:`read_chat_sessions` copies
that from a read-only ``SessionMap``; the router reads it once, off the loop.
"""

from __future__ import annotations

from collections.abc import Mapping

from kiro_crew.kas_workflows.chat import _chat_id, is_chat_session_key


class ChatSessions:
    """Each dashboard chat's Kiro Agent session ids, newest first, and its folder.

    *chats* maps a chat's slot key to ``(session ids newest first, folder)``. A session
    id listed under two chats belongs to the one it is the newest id of, else to the
    first chat that lists it.
    """

    def __init__(
        self,
        chats: Mapping[str, tuple[tuple[str, ...], str]] | None = None,
        *,
        other_folders: Mapping[str, str] | None = None,
        other_newest: Mapping[str, str] | None = None,
    ) -> None:
        self._chats = dict(chats or {})
        # A merged chat's second folder (:meth:`with_chats`), listed right after its own.
        self._other_folders = dict(other_folders or {})
        # A merged chat's own newest id, which stays its newest as on the unmerged map.
        self._other_newest = dict(other_newest or {})
        self._by_session: dict[str, str] = {}
        for slot_key, (sids, _folder) in self._chats.items():
            newest = (*sids[:1], self._other_newest.get(slot_key, ""))
            for sid in filter(None, newest):
                self._by_session.setdefault(sid, slot_key)
        for slot_key, (sids, _folder) in self._chats.items():
            for sid in sids[1:]:
                self._by_session.setdefault(sid, slot_key)

    def chat_of(self, session_id: str) -> str | None:
        """The slot key of the chat *session_id* is, or was, the session of."""
        return self._by_session.get(session_id)

    def sessions_of(self, slot_key: str) -> tuple[str, ...]:
        """*slot_key*'s session ids, newest first; empty for a chat the map does not hold."""
        held = self._chats.get(slot_key)
        return held[0] if held else ()

    def folders(self) -> list[str]:
        """Every chat's folder, once each, in the map's order."""
        listed = (
            folder
            for slot_key, (_sids, own) in self._chats.items()
            for folder in (own, self._other_folders.get(slot_key, ""))
        )
        return list(dict.fromkeys(folder for folder in listed if folder))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ChatSessions):
            return NotImplemented
        mine = (self._chats, self._other_folders, self._other_newest)
        return mine == (other._chats, other._other_folders, other._other_newest)

    __hash__ = None  # type: ignore[assignment]

    def with_chats(self, extra: Mapping[str, tuple[tuple[str, ...], str]]) -> ChatSessions:
        """A copy that also lists *extra*'s chats.

        *extra* holds a tab's bound channel session, which its turns and runs use now,
        so a chat in both lists *extra*'s ids first; both folders stay in :meth:`folders`.
        """
        chats = dict(self._chats)
        others = dict(self._other_folders)
        newest = dict(self._other_newest)
        for slot_key, (sids, folder) in extra.items():
            held_sids, held_folder = chats.get(slot_key, ((), ""))
            chats[slot_key] = (tuple(dict.fromkeys((*sids, *held_sids))), folder or held_folder)
            if held_folder and folder and held_folder != folder:
                others[slot_key] = held_folder
            if held_sids and sids and held_sids[0] != sids[0]:
                newest[slot_key] = held_sids[0]
        return ChatSessions(chats, other_folders=others, other_newest=newest)


def read_chat_sessions() -> ChatSessions:
    """The session map's dashboard chats. Reads the map file: call it off the loop.

    A throwaway ``SessionMap`` only reads (the class's threading contract), so the
    gateway's live map is never written from here.
    """
    from kiro_crew.session_map import SessionMap

    session_map = SessionMap()
    return ChatSessions(
        {
            _chat_id(key): (sids, session_map.get_cwd(key))
            for key, sids in session_map.sids_by_key().items()
            if is_chat_session_key(key)
        }
    )


def read_channel_chats(tabs: Mapping[str, str]) -> dict[str, tuple[tuple[str, ...], str]]:
    """The session map's ids and folder for each channel session in *tabs*, by its tab.

    *tabs* maps a channel session key (``slack:<ts>``) to the slot key of the open tab
    BOUND to it (its ``linked_session_key``): a chat born on a channel runs its turns,
    and the runs it launches, on that session, which the map holds under the channel
    key, not under the tab. Reads the map file: call it off the loop.
    """
    from kiro_crew.session_map import SessionMap

    session_map = SessionMap()
    by_key = session_map.sids_by_key()
    return {
        slot_key: (by_key[key], session_map.get_cwd(key))
        for key, slot_key in tabs.items()
        if by_key.get(key)
    }

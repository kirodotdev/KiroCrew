"""``ctx.chat_launch``: an app prepares the person's chat its page is about to open.

An app that declares ``permissions.chatLaunch`` lets its page open one shape of the
person's chat (``useChatLauncher().createChat``, gated by
``dashboard/app_chat_launch.py``). Two things that chat may need happen before the
create, on the app's backend, and before this seam (App Kit level 33) were reached by
private name: the declared folder found or made, and the conversation the app's own
agent had armed as the chat's first resume. :meth:`ChatLaunchSDK.prepare` does both,
for one key under the declared prefix:

* **The folder.** When the declaration names a ``folder``, the folder of that name is
  found (a hidden one is shown again) or created, in one ``mutate_folders``
  transaction so two prepares never make two. A folder inside a Bot's home is never
  taken. Its id is answered for the create's ``folder_id``.
* **The resume, only of the app's own turn** (the owner's ruling D6, option A). With
  ``resume=<id>``, the id must name a record the gateway wrote when one of this app's
  pooled turns kept its transcript (``app_turn_transcripts``); a missing, expired,
  unreadable or corrupt record refuses. The record's agent must be one the
  declaration names, and its transcript must still be on disk. The chat's session is
  then armed with the record's session id, provider and directory in one step under
  the session map's own lock (``SessionManager.seed_conversation_if_unmapped``), unless
  that chat already carries a conversation, which is never replaced. The write is
  awaited outside the lock, and one that fails withdraws the seed and refuses.

The key is checked as the create checks it: the declared prefix and a key id, in
slot-key form, not reserved by the core, held by no app-owned or non-chat slot, and
with no saved transcript owned by an app or opened by another one. Every refusal
raises :class:`ChatLaunchRefused` after one Security Event Log denial row
(``chat_launch``, the launch gate's operation), and an armed resume writes one
allowed row. The chat itself stays the person's: the page still creates it, and the
create gate still holds it to the declaration. Nothing here names an app.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: The SEL operation, the one ``dashboard/app_chat_launch.py`` records refusals under.
OPERATION = "chat_launch"

#: :attr:`ChatLaunchRefused.code` values.
NOT_DECLARED = "not_declared"
PREFIX_SHARED = "prefix_shared"
BAD_KEY = "bad_key"
KEY_TAKEN = "key_taken"
GATEWAY_UNAVAILABLE = "gateway_unavailable"
AGENT_NOT_DECLARED = "agent_not_declared"
TRANSCRIPT_GONE = "transcript_gone"
RESUME_NOT_SAVED = "resume_not_saved"


#: session key -> the outcome of the seed whose write is in flight for that chat: ``""``
#: once it is saved, else the refusal code. A later prepare of the same chat, from any
#: app context, waits for it instead of reading the seed's in-memory mapping as saved.
#: Event-loop only; each entry is removed by the prepare that put it, in a ``finally``.
_SEEDING: dict[str, asyncio.Future[str]] = {}


async def _wait_for_seed(pending: asyncio.Future[str]) -> str:
    """The outcome of another prepare's seed of the same chat, once its write settled."""
    return await asyncio.shield(pending)


class ChatLaunchRefused(PermissionError):
    """:meth:`ChatLaunchSDK.prepare` refused; :attr:`code` says why."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PreparedLaunch:
    """What the page's create carries: the key, the folder id, the resumed agent.

    ``resume_armed`` is True only when the chat's first turn will load the recorded
    transcript: this prepare's seed was saved, or the chat already maps that very
    transcript. It is False for a chat that keeps a conversation of its own, which a
    resume never replaces, and when no resume was asked.
    """

    key: str
    folder_id: str = ""
    agent: str = ""
    resume_armed: bool = False


def _audit(app: str, resource: str, reason: str = "") -> None:
    from kiro_crew.dashboard.handlers.sessions import _audit_app_allow, _audit_app_denial

    if reason:
        _audit_app_denial(app, OPERATION, resource, reason)
    else:
        _audit_app_allow(app, OPERATION, resource)


def _folder_mutation(name: str) -> Any:
    """The ``mutate_folders`` callback that finds or creates the folder *name*."""
    from kiro_crew.dashboard.chat_folder_order import next_folder_order
    from kiro_crew.dashboard.mate_folders import home_owner_of

    def _create_or_adopt(folders: list[dict]) -> tuple[bool, str]:
        for folder in folders:
            if str(folder.get("name", "")).strip() != name:
                continue
            # A Bot's home, or a folder inside one, holds only that Bot's sessions.
            if home_owner_of(folders, str(folder.get("id") or "")):
                continue
            if folder.get("hidden"):
                folder["hidden"] = False
                return True, str(folder.get("id", ""))
            return False, str(folder.get("id", ""))
        created = {
            "id": uuid.uuid4().hex[:12],
            "name": name,
            "order": next_folder_order(folders),
            "collapsed": False,
            "hidden": False,
            "parent_id": "",
            "project_dir": "",
            "created_at": time.time(),
        }
        folders.append(created)
        return True, str(created["id"])

    return _create_or_adopt


class ChatLaunchSDK:
    """``ctx.chat_launch`` for one app, whose name the gateway gave its context."""

    __slots__ = ("_app", "_http_app")

    def __init__(self, app_name: str, *, http_app: Any = None) -> None:
        if not isinstance(app_name, str) or not app_name:
            raise ValueError("a chat launch SDK needs the app's name")
        self._app = app_name
        self._http_app = http_app

    def _refuse(self, code: str, resource: str, reason: str) -> ChatLaunchRefused:
        _audit(self._app, resource, reason)
        return ChatLaunchRefused(code, f"chat launch for app {self._app!r} refused: {reason}")

    def _state(self) -> Any:
        getter = getattr(self._http_app, "get", None)
        return getter("state") if callable(getter) else None

    async def prepare(self, key: str, *, resume: str = "") -> PreparedLaunch:
        """Ready the chat *key* for the page's create: its folder and, with *resume*, its resume.

        *resume* is the id a pooled turn answered (``PooledTurn.resume``). Raises
        :class:`ChatLaunchRefused` (a ``PermissionError``) after a denial row. Must be
        awaited on the gateway's event loop.
        """
        from kiro_crew.dashboard import app_chat_launch
        from kiro_crew.dashboard.chat_utils_slots import _history_key_for
        from kiro_crew.dashboard.slot_ownership import app_reserved_key_reason
        from kiro_crew.dashboard.state import _normalize_slot_key

        app = self._app
        resource = f"session={key if isinstance(key, str) else '?'}"
        try:
            launch, holders = await asyncio.to_thread(app_chat_launch._declaration, app)
        except OSError:
            raise self._refuse(NOT_DECLARED, resource, "the installed apps could not be read")
        if launch is None:
            raise self._refuse(
                NOT_DECLARED, resource, "the app is not enabled or declares no chatLaunch"
            )
        if holders:
            raise self._refuse(
                PREFIX_SHARED, resource, "another installed app declares an overlapping key prefix"
            )
        if (
            not isinstance(key, str)
            or _normalize_slot_key(key) != key
            or not launch.covers_key(key)
        ):
            raise self._refuse(BAD_KEY, resource, "the key is outside the declared prefix")
        history_key = _history_key_for(key)
        reserved = app_reserved_key_reason(key, history_key)
        if reserved:
            raise self._refuse(BAD_KEY, resource, reserved)
        state = self._state()
        if state is None:
            raise self._refuse(GATEWAY_UNAVAILABLE, resource, "the dashboard state is not ready")
        taken = app_chat_launch._live_slot_reason(state, key)
        log = getattr(state, "conversation_log", None)
        if not taken and log is not None:
            taken = await asyncio.to_thread(
                app_chat_launch._transcript_reason, log, history_key, app
            )
        if taken:
            raise self._refuse(KEY_TAKEN, resource, taken)
        agent = ""
        armed = False
        if resume:
            agent, armed = await self._arm_resume(state, key, resume, launch, resource)
        folder_id = ""
        mutate = getattr(state, "mutate_folders", None)
        if launch.folder and callable(mutate):
            try:
                folder_id = str(await mutate(_folder_mutation(launch.folder)))
            except Exception:  # noqa: BLE001 - filing is a nicety, the chat is not
                logger.warning("app %s: the declared chat folder was not written", app)
        return PreparedLaunch(key=key, folder_id=folder_id, agent=agent, resume_armed=armed)

    async def _arm_resume(
        self, state: Any, key: str, resume: str, launch: Any, resource: str
    ) -> tuple[str, bool]:
        """Seed the chat *key* from the record *resume*; the record's agent, and whether armed."""
        from kiro_crew.apps import app_turn_transcripts

        try:
            recorded = await asyncio.to_thread(app_turn_transcripts.lookup, self._app, resume)
        except app_turn_transcripts.OwnershipUnknown as exc:
            raise self._refuse(
                exc.code, resource, f"the resume is not a turn recorded for this app ({exc.code})"
            ) from None
        if recorded.agent not in launch.agents:
            raise self._refuse(
                AGENT_NOT_DECLARED, resource, "the recorded turn's agent is not declared"
            )
        sessions = getattr(state, "sessions", None)
        if (
            sessions is None
            or not callable(getattr(sessions, "seed_conversation_if_unmapped", None))
            or not callable(getattr(sessions, "undo_seeded_conversation", None))
        ):
            raise self._refuse(GATEWAY_UNAVAILABLE, resource, "sessions are not available")
        from kiro_crew.session_map import session_files_resumable

        # Off the loop and before any lock: the transcript the record names is still on
        # disk, by the rule the map's own read applies before it hands an id out.
        if not await asyncio.to_thread(session_files_resumable, recorded.sid, recorded.provider):
            raise self._refuse(
                TRANSCRIPT_GONE, resource, "the recorded transcript is no longer on disk"
            )
        session_key = f"dashboard:{key}"
        # A seed of this chat whose write has not settled is not yet a conversation the
        # chat keeps: wait for its outcome, and refuse with it when its write failed.
        while (pending := _SEEDING.get(session_key)) is not None:
            earlier = await _wait_for_seed(pending)
            if earlier:
                raise self._refuse(
                    earlier, resource, "the resume armed on this chat meanwhile was not saved"
                )
        # One step under the map's own lock, in memory, with no await since the check
        # above: no binding, the person's first turn included, lands between the check
        # and the seed, and a chat that already maps a conversation keeps it. The write
        # is deferred, never made under the lock.
        armed, undo = sessions.seed_conversation_if_unmapped(
            session_key, recorded.sid, provider=recorded.provider, cwd=recorded.cwd
        )
        if undo is None:
            if not armed:
                raise self._refuse(KEY_TAKEN, resource, "the chat's mapping could not be read")
            # The chat holds a live conversation and keeps it: armed only when that is the
            # recorded transcript already, never reported armed for another one.
            return recorded.agent, armed == recorded.sid
        # Published to the other prepares of this chat in the same loop step as the seed,
        # so none reads the unsaved mapping as armed; settled on every path below.
        outcome: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        _SEEDING[session_key] = outcome
        code = RESUME_NOT_SAVED
        try:
            await sessions.aflush()
            code = ""
        except Exception:  # noqa: BLE001 - an unsaved resume is withdrawn, not reported armed
            logger.warning("app %s: a chat resume could not be saved", self._app)
        finally:
            if code:
                # Failed or cancelled: the seed is withdrawn, so no chat opens on an
                # unsaved resume, and every prepare waiting on it is refused alike. Only
                # what the seed changed goes back: an entry it found keeps its other
                # fields (its Slack binding among them), one it created is removed, and
                # an entry another write changed since is left alone.
                sessions.undo_seeded_conversation(undo)
            if _SEEDING.get(session_key) is outcome:
                del _SEEDING[session_key]
            if not outcome.done():
                outcome.set_result(code)
        if code:
            raise self._refuse(code, resource, "the chat's resume could not be saved")
        _audit(self._app, f"{resource} resume={resume}")
        return recorded.agent, True


__all__ = [
    "AGENT_NOT_DECLARED",
    "BAD_KEY",
    "GATEWAY_UNAVAILABLE",
    "KEY_TAKEN",
    "NOT_DECLARED",
    "OPERATION",
    "PREFIX_SHARED",
    "RESUME_NOT_SAVED",
    "TRANSCRIPT_GONE",
    "ChatLaunchRefused",
    "ChatLaunchSDK",
    "PreparedLaunch",
]

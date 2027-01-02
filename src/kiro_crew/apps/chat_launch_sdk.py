"""``ctx.chat_launch``: an app prepares the person's chat its page is about to open.

An app that declares ``permissions.chatLaunch`` lets its page open one shape of the
person's chat (``useChatLauncher().createChat``, gated by
``dashboard/app_chat_launch.py``). Two things that chat may need happen before the
create, on the app's backend, and before this seam (App Kit level 40) were reached by
private name: the declared folder found or made, and the check of the conversation the
app's own agent left as the chat's first resume. :meth:`ChatLaunchSDK.prepare` does both,
for one key under the declared prefix:

* **The folder.** When the declaration names a ``folder``, the folder of that name is
  found (a hidden one is shown again) or created, in one ``mutate_folders``
  transaction so two prepares never make two. A folder inside a Bot's home is never
  taken. Its id is answered for the create's ``folder_id``.
* **The resume, only of the app's own turn** (the owner's ruling D6, option A). With
  ``resume=<id>``, the id must name a record the gateway wrote when one of this app's
  pooled turns kept its transcript (``app_turn_transcripts``); a missing, expired,
  unreadable or corrupt record refuses. The record's agent must be one the
  declaration names, its transcript must still be on disk, and the key must be a new
  chat: no slot, saved conversation, session map entry or live or starting session
  under it. Nothing is written: the id is answered for the page's create, which checks
  it again and is the only step that seeds the chat it makes, and only once that
  chat and its first record line exist; it takes the record, so a record resumes one
  chat (``dashboard/app_chat_launch_resume.py``).

The key is checked as the create checks it: the declared prefix and a key id, in
slot-key form, not reserved by the core, held by no app-owned or non-chat slot, and
with no saved transcript owned by an app or opened by another one. Every refusal
raises :class:`ChatLaunchRefused` after one Security Event Log denial row
(``chat_launch``, the launch gate's operation); the create writes the allowed row of
the resume it seeds. The chat itself stays the person's: the page still creates it,
and the create gate still holds it to the declaration. Nothing here names an app.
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
HARNESS_DIFFERS = "harness_differs"


class ChatLaunchRefused(PermissionError):
    """:meth:`ChatLaunchSDK.prepare` refused; :attr:`code` says why."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PreparedLaunch:
    """What the page's create carries: the key, the folder id, the agent and the resume.

    ``agent`` and ``resume`` are the checked record's agent and id when a resume was
    asked (the create's ``agent`` and ``resume``), else ``""``.
    """

    key: str
    folder_id: str = ""
    agent: str = ""
    resume: str = ""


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
        if resume:
            agent = await self._check_resume(state, key, resume, launch, resource)
        folder_id = ""
        mutate = getattr(state, "mutate_folders", None)
        if launch.folder and callable(mutate):
            try:
                folder_id = str(await mutate(_folder_mutation(launch.folder)))
            except Exception:  # noqa: BLE001 - filing is a nicety, the chat is not
                logger.warning("app %s: the declared chat folder was not written", app)
        return PreparedLaunch(
            key=key, folder_id=folder_id, agent=agent, resume=resume if agent else ""
        )

    async def _check_resume(
        self, state: Any, key: str, resume: str, launch: Any, resource: str
    ) -> str:
        """The agent of the record *resume*, once it may start the new chat *key*. Writes nothing."""
        from kiro_crew.dashboard.app_chat_launch_resume import (
            fresh_key_reason,
            other_harness_reason,
            resolve_resume,
            sessions_reason,
        )

        if unavailable := sessions_reason(state):
            raise self._refuse(GATEWAY_UNAVAILABLE, resource, unavailable)
        recorded, code, reason = await resolve_resume(self._app, launch, resume)
        if recorded is None:
            raise self._refuse(code, resource, reason)
        # A resume starts a new chat only, never one that exists (the create asks again).
        taken = fresh_key_reason(state, key)
        log = getattr(state, "conversation_log", None)
        if not taken and log is not None:
            from kiro_crew.dashboard.chat_utils_slots import _history_key_for

            if await asyncio.to_thread(log.has_log, _history_key_for(key)):
                taken = "the key already has a saved conversation"
        if taken:
            raise self._refuse(KEY_TAKEN, resource, taken)
        if reason := await other_harness_reason(state, key, recorded):
            raise self._refuse(HARNESS_DIFFERS, resource, reason)
        return recorded.agent


__all__ = [
    "AGENT_NOT_DECLARED",
    "BAD_KEY",
    "GATEWAY_UNAVAILABLE",
    "HARNESS_DIFFERS",
    "KEY_TAKEN",
    "NOT_DECLARED",
    "OPERATION",
    "PREFIX_SHARED",
    "TRANSCRIPT_GONE",
    "ChatLaunchRefused",
    "ChatLaunchSDK",
    "PreparedLaunch",
]

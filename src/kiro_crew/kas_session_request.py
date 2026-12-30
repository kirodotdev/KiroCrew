"""The KAS mode and session settings an app asks for on one of its own chats.

An app creating its chat (``POST /api/chat/slots``) may send ``kas_session``:
``{"mode": "spec", "settings": {"_specWorkflowTasks": {"enabled": true}}}``. The
settings are KAS's own ``_meta.kiro.settings`` entries, sent as they are on that chat's
every ``session/new`` and ``session/load`` beneath Kiro Crew's own settings, which
always win. The mode is switched to right after the chat's agent is activated, and
only when the session lists it. KAS validates the values; this module bounds the
shape, keeps each chat's request in the data home and keeps the keys Kiro Crew sets
itself (:func:`crew_owned_settings`) out of every request.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import threading
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

logger = logging.getLogger(__name__)

#: The request body field and the stored file, under the data home.
BODY_KEY = "kas_session"
FILE_NAME = "kas_session_requests.json"

MAX_SETTINGS = 32
MAX_SETTINGS_JSON_BYTES = 8192
#: The most chats the file keeps; the oldest request goes first.
MAX_CHATS = 4096
#: A settings key or mode id: KAS spells both as identifiers (``_specWorkflowTasks``).
_KEY_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
_MODE_RE = re.compile(r"\A[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}\Z")

_LOCK = threading.Lock()


@lru_cache(maxsize=1)
def crew_owned_settings() -> frozenset[str]:
    """The ``_meta.kiro.settings`` keys Kiro Crew sets itself, which no app may ask for.

    Each is the constant of the code that sends it; ``sandbox`` is KAS's own sandbox
    switch, which Kiro Crew's sandbox decides. A new ``with_client_meta_settings``
    caller adds its key here (``test_kas_session_request`` lists the callers).
    """
    from kiro_crew.acp.kas_background_jobs import SETTING_KEY as JOBS_SETTING
    from kiro_crew.acp.kas_cli_settings import CODE_INTELLIGENCE_SETTING, KNOWLEDGE_SETTING
    from kiro_crew.acp.kas_memory import MEMORY_SETTING
    from kiro_crew.agent_sdk.tool_search import TOOL_SEARCH_SETTING
    from kiro_crew.kas_workflows.chat import WORKFLOWS_SETTING
    from kiro_crew.memory_provider.harness_pin import USER_MEMORY_SETTING

    return frozenset(
        {
            JOBS_SETTING,
            CODE_INTELLIGENCE_SETTING,
            KNOWLEDGE_SETTING,
            MEMORY_SETTING,
            TOOL_SEARCH_SETTING,
            WORKFLOWS_SETTING,
            USER_MEMORY_SETTING,
            "sandbox",
        }
    )


def valid_setting_key(key: Any) -> bool:
    """Whether *key* is a settings key an app may declare and ask for."""
    return isinstance(key, str) and bool(_KEY_RE.match(key)) and key not in crew_owned_settings()


def valid_mode_id(mode: Any) -> bool:
    """Whether *mode* has the shape of a KAS mode id."""
    return isinstance(mode, str) and bool(_MODE_RE.match(mode))


@dataclass(frozen=True)
class KasSessionRequest:
    """One chat's requested KAS mode (``""`` for the default) and session settings."""

    mode: str = ""
    settings: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"mode": self.mode, "settings": copy.deepcopy(self.settings)}


def parse_request(raw: Any) -> KasSessionRequest | str:
    """*raw* (the ``kas_session`` body field) as a request, or why it is refused."""
    if not isinstance(raw, dict) or set(raw) - {"mode", "settings"}:
        return "kas_session must be an object with only mode and settings"
    mode = raw.get("mode", "")
    if mode is None:
        mode = ""
    if mode and not valid_mode_id(mode):
        return "kas_session.mode must be a KAS mode id"
    settings = raw.get("settings", {})
    if settings is None:
        settings = {}
    if not isinstance(settings, dict):
        return "kas_session.settings must be an object"
    if len(settings) > MAX_SETTINGS:
        return f"kas_session.settings may hold at most {MAX_SETTINGS} keys"
    for key, value in settings.items():
        if not isinstance(key, str) or not _KEY_RE.match(key):
            return "kas_session.settings keys must be KAS setting names"
        if key in crew_owned_settings():
            return f"kas_session.settings.{key} is set by Kiro Crew itself"
        if not isinstance(value, dict):
            return f"kas_session.settings.{key} must be an object"
    try:
        size = len(json.dumps(settings, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError):
        return "kas_session.settings must be plain JSON"
    if size > MAX_SETTINGS_JSON_BYTES:
        return f"kas_session.settings must be at most {MAX_SETTINGS_JSON_BYTES} bytes of JSON"
    return KasSessionRequest(mode=mode, settings=copy.deepcopy(settings))


def grant_entries(request: KasSessionRequest) -> list[str]:
    """The ``permissions.kasSession`` grant entries *request* needs approved."""
    from kiro_crew.apps.kas_session_grant import mode_entry, setting_entry

    return [
        *([mode_entry(request.mode)] if request.mode else []),
        *(setting_entry(key) for key in request.settings),
    ]


def _chat_id(session_key: str) -> str:
    return (session_key or "").removeprefix("dashboard:")


def _file() -> Path:
    from kiro_crew.config.paths import data_home

    return data_home() / FILE_NAME


def _read_all() -> dict[str, KasSessionRequest]:
    try:
        saved = json.loads(_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        logger.warning("%s is unreadable; chats start without their KAS requests", FILE_NAME)
        return {}
    out: dict[str, KasSessionRequest] = {}
    for key, raw in (saved if isinstance(saved, dict) else {}).items():
        parsed = parse_request(raw)
        if isinstance(key, str) and isinstance(parsed, KasSessionRequest):
            out[key] = parsed
    return out


def _write_all(requests: dict[str, KasSessionRequest]) -> None:
    from kiro_crew.atomic_write import atomic_write

    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {key: request.to_dict() for key, request in requests.items()}
    atomic_write(path, json.dumps(payload, sort_keys=True), restrict_to_owner=True)


def remember(session_key: str, request: KasSessionRequest) -> None:
    """Keep *request* for the chat *session_key* names, replacing any earlier one. Blocking.

    An empty request (no mode, no settings) forgets the chat's earlier one.
    """
    chat = _chat_id(session_key)
    if not chat:
        return
    with _LOCK:
        requests = _read_all()
        requests.pop(chat, None)
        if request.mode or request.settings:
            requests[chat] = request
            while len(requests) > MAX_CHATS:
                requests.pop(next(iter(requests)))
        _write_all(requests)


def forget(session_keys: Iterable[str]) -> None:
    """Drop the requests of the deleted chats *session_keys* name. Blocking; never raises."""
    chats = {_chat_id(key) for key in session_keys if isinstance(key, str)}
    try:
        with _LOCK:
            requests = _read_all()
            if not chats & set(requests):
                return
            _write_all({k: v for k, v in requests.items() if k not in chats})
    except Exception:  # noqa: BLE001 - a delete must not fail on this file
        logger.warning("%s may still name a deleted chat", FILE_NAME, exc_info=True)


def request_for(session_key: str) -> KasSessionRequest | None:
    """The request kept for the chat *session_key* names, or ``None``. Blocking."""
    chat = _chat_id(session_key)
    if not chat:
        return None
    with _LOCK:
        return _read_all().get(chat)


def under_settings(params: dict[str, Any], request: KasSessionRequest | None) -> dict[str, Any]:
    """*params* with *request*'s settings beneath its ``_meta.kiro.settings``.

    A copy; every key *params* already sets, and every Kiro Crew-owned key, keeps
    Kiro Crew's value.
    """
    if request is None or not request.settings:
        return params
    owned = crew_owned_settings()
    merged = copy.deepcopy(params)
    kiro = merged.setdefault("_meta", {}).setdefault("kiro", {})
    existing = kiro.get("settings")
    app = {k: copy.deepcopy(v) for k, v in request.settings.items() if k not in owned}
    kiro["settings"] = {**app, **(existing if isinstance(existing, dict) else {})}
    return merged


def mode_notice(mode: str, advertised: list[str]) -> str:
    """The chat notice for a requested *mode* the session did not switch to."""
    offered = ", ".join(advertised) if advertised else "none"
    return (
        f"ℹ This chat's app asked for the KAS mode {mode!r}, which this session does not "
        f"offer (modes: {offered}), so the chat runs in its default mode."
    )


async def switch_to_requested_mode(
    runtime: Any,
    handle: Any,
    session_id: str,
    request: KasSessionRequest | None,
    resp: Any,
    budget: float,
) -> bool:
    """Switch a started KAS session to *request*'s mode when the session lists it.

    Returns whether the switch was made. A mode the ``session/new`` or
    ``session/load`` answer (*resp*) does not list, and a switch KAS refuses, leave
    the session in its activated agent and put :func:`mode_notice` on the handle
    (``kas_session_mode_notice``), which the chat shows.
    """
    if request is None or not request.mode:
        return False
    from kiro_crew.acp._dispatch import parse_session_modes
    from kiro_crew.acp.types import METHOD_SET_MODE

    ids, _current, _advertised = parse_session_modes(resp if isinstance(resp, dict) else {})
    if request.mode not in ids:
        logger.warning(
            "KAS session %s: the requested mode %r is not offered (modes: %s)",
            session_id,
            request.mode,
            ids,
        )
        handle.kas_session_mode_notice = mode_notice(request.mode, ids)
        return False
    try:
        await runtime._send_and_await(
            METHOD_SET_MODE, {"sessionId": session_id, "modeId": request.mode}, timeout=budget
        )
    except Exception as exc:  # noqa: BLE001 - the chat runs on in its own agent
        logger.warning(
            "KAS session %s: switching to the requested mode %r failed: %s",
            session_id,
            request.mode,
            exc,
        )
        handle.kas_session_mode_notice = mode_notice(request.mode, ids)
        return False
    handle.kas_session_mode_notice = ""
    return True


__all__ = [
    "BODY_KEY",
    "FILE_NAME",
    "KasSessionRequest",
    "crew_owned_settings",
    "forget",
    "grant_entries",
    "mode_notice",
    "parse_request",
    "remember",
    "request_for",
    "switch_to_requested_mode",
    "under_settings",
    "valid_mode_id",
    "valid_setting_key",
]

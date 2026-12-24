"""What a session's harness answered when its conversation was opened, kept current.

A client that comes back to a live conversation sends ``session/load``, or
``session/resume`` where that is what its harness serves. The session
host answers it without asking the harness, so the answer has to be the one the
harness would give: its ``modes`` (without which a client reads the load as failed
and starts a new conversation), ``models`` and ``configOptions``, with the choices
made since the conversation was opened.
"""

from __future__ import annotations

import copy
from typing import Any, Optional

from kiro_crew.agent_sdk.backends import ACP_BACKENDS_RESUME_WITHOUT_LOAD, backend_from_stored

#: Requests whose success changes what an open answer states.
SETTING_METHODS = ("session/set_mode", "session/set_model", "session/set_config_option")

#: The two ways a client asks for a conversation back. A harness serves one of them.
RESTORING_METHODS = ("session/load", "session/resume")
OPENING_METHODS = ("session/new", *RESTORING_METHODS)


def restoring_method(harness: str) -> str:
    """What ``harness`` (a stored backend id) restores a conversation with."""
    resumes = backend_from_stored(harness) in ACP_BACKENDS_RESUME_WITHOUT_LOAD
    return "session/resume" if resumes else "session/load"


def opened(result: Any) -> Optional[dict[str, Any]]:
    """The state a ``session/new`` or ``session/load`` result states, without its id."""
    if not isinstance(result, dict):
        return None
    return {k: copy.deepcopy(v) for k, v in result.items() if k != "sessionId"}


def _choose(state: dict[str, Any], block: str, name: str, value: Any) -> None:
    current = state.get(block)
    if isinstance(current, dict) and isinstance(value, str) and value:
        current[name] = value


def _options(state: dict[str, Any], source: Any) -> None:
    options = source.get("configOptions") if isinstance(source, dict) else None
    if isinstance(options, list):
        state["configOptions"] = options


def note_answer(state: dict[str, Any], request: dict[str, Any], answer: dict[str, Any]) -> None:
    """Take a setting ``request`` the harness accepted into ``state``."""
    if "error" in answer:
        return
    params = request.get("params")
    params = params if isinstance(params, dict) else {}
    method = request.get("method")
    if method == "session/set_mode":
        _choose(state, "modes", "currentModeId", params.get("modeId"))
    elif method == "session/set_model":
        _choose(state, "models", "currentModelId", params.get("modelId"))
    _options(state, answer.get("result"))


def note_update(state: dict[str, Any], msg: dict[str, Any]) -> None:
    """Take a setting the harness changed by itself (a ``session/update``) into ``state``."""
    params = msg.get("params")
    update = params.get("update") if isinstance(params, dict) else None
    if msg.get("method") != "session/update" or not isinstance(update, dict):
        return
    kind = update.get("sessionUpdate")
    if kind == "current_mode_update":
        _choose(state, "modes", "currentModeId", update.get("currentModeId"))
    elif kind == "config_option_update":
        _options(state, update)

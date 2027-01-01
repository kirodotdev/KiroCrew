"""How much of a stored conversation a Kiro Agent ``session/load`` replays (fabric-only).

The engine reads the whole record whatever a load asks for, and the model gets the same
conversation. What it replays to this client is dropped frame by frame on the event loop:
the page shows Kiro Crew's own history. So a load asks for the last turn alone.

What it must still prove is that the history came back. A frame of that turn arrived, or the
answer counts entries before it; an emptied, cut away or deleted history has neither. An
engine that knows no limit replays everything, and its frames prove it as they always did.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.acp_backends import ACP_BACKEND_KAS


def last_turn_only(
    backend: str, load: dict[str, Any], parking: dict[str, Any] | None, *, must_exist: bool
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """*load*, and *parking* when one goes before it, asking for the last turn only.

    *must_exist* also makes the engine refuse an id it has no record of (:func:`no_record`);
    without it the engine makes a new, empty record under that id. Another host's request
    comes back as it is. The caller's dicts are not mutated.
    """
    if backend == ACP_BACKEND_KAS:
        asked: dict[str, Any] = {"replayLimit": 1}
        if must_exist:
            asked["requireExisting"] = True
        load, parking = _with_kiro(load, asked), parking and _with_kiro(parking, asked)
    return load, parking


def _with_kiro(load: dict[str, Any], asked: dict[str, Any]) -> dict[str, Any]:
    meta = load.get("_meta") or {}
    return {**load, "_meta": {**meta, "kiro": {**(meta.get("kiro") or {}), **asked}}}


def older_entries(answer: dict[str, Any]) -> int:
    """How many entries *answer* counts before the turn it replayed; 0 when it counts none."""
    meta = answer.get("_meta")
    window = meta.get("replayWindow") if isinstance(meta, dict) else None
    older = window.get("remainingOlder") if isinstance(window, dict) else None
    return older if isinstance(older, int) and older is not True and older > 0 else 0


def no_record(error: BaseException, session_id: str) -> bool:
    """Whether *error* is the engine's answer that it has no record of *session_id*."""
    answer = getattr(error, "rpc_error", None)
    return isinstance(answer, dict) and f"'{session_id}' not found" in str(answer.get("message"))

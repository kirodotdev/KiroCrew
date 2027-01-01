"""How much of a stored conversation a Kiro Agent ``session/load`` replays (fabric-only).

The engine reads the whole record whatever a load asks for, and the model gets the same
conversation. What it replays to this client is dropped frame by frame on the event loop:
the page shows Kiro Crew's own history. So ``AcpRuntime.load_session`` asks for the last
turn alone.

A frame of that turn still proves that the history came back: the engine replays from where a
turn starts, a prompt or its own turn start, and shows both. An emptied or deleted history
shows none. An engine that knows no limit replays everything, and its frames prove it as they
always did.

Nothing else is asked for. With ``requireExisting`` the engine refuses a conversation whose
session file is lost though every message of it is there, which comes back without it.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.acp_backends import ACP_BACKEND_KAS


def last_turn_only(
    backend: str, load: dict[str, Any], parking: dict[str, Any] | None
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """*load*, and *parking* when one goes before it, asking for the last turn only.

    Another host's request comes back as it is. The caller's dicts are not mutated.
    """
    if backend == ACP_BACKEND_KAS:
        load, parking = _limited(load), parking and _limited(parking)
    return load, parking


def _limited(load: dict[str, Any]) -> dict[str, Any]:
    meta = load.get("_meta") or {}
    return {**load, "_meta": {**meta, "kiro": {**(meta.get("kiro") or {}), "replayLimit": 1}}}

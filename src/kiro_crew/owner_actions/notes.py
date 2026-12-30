"""What the asking chat is told when the owner's yes arrives after its tool stopped waiting.

A card pressed late is told through the card store's own results block on the chat's next
turn. A yes given on a messaging channel, or one core acts on for an app after the tool
gave up, has no card, so :func:`leave` writes the same kind of record for it: a notice row
in the chat's transcript, which the dashboard shows where the chat is open, and the same
line queued for the chat's next turn (``_pending_subagent_failures``, the queue both a
dashboard turn and a channel turn read before they build their prompt). The line names
what was done and how it ended, so the next turn reads it without calling a status tool.

A yes that restarts the gateway (:data:`ENDS_TURN`) ends the turn that asked, and the
queue lives in memory, so its line is also kept on disk before the action runs
(:func:`keep`) and queued again on the gateway's next start (:func:`take_kept`,
:func:`queue_kept`, from ``dashboard.restart_resume``), before the cut chats resume.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PREFIX = "[Owner action]"


def text_for(req: Any, answer: dict[str, Any], actor: Any) -> str:
    """The one line the asking chat reads about a yes that ended after its tool's wait."""
    from kiro_crew.owner_actions.request_kinds import shown

    state = str(answer.get("state") or "")
    result = answer.get("result")
    cutover = req.kind == "gateway.cutover"
    if (
        state == "done"
        and cutover
        and isinstance(result, dict)
        and result.get("staged_only") is True
    ):
        # A cutover that could only stage the new checkout: nothing restarted yet. Only
        # core's cutover stages a checkout: any other kind's result is app data.
        restart = shown(result.get("manual_restart"))
        tail = (
            "The new checkout was staged and the gateway was not restarted; "
            f"restart it by hand: {restart}."
        )
    elif state == "done":
        tail = "It was done."
    elif state == "approved":
        tail = "Whether it was done is not known; check it before asking again."
    else:
        code = str(answer.get("code") or "refused")
        tail = f"It was not done ({code})."
    line = req.line or req.kind
    return (
        f"{PREFIX} {said_yes(actor)}, and it ended after the tool stopped waiting "
        f"(request {req.id}): {line} {tail}"
    )


def said_yes(actor: Any) -> str:
    """Who said yes and how, from *actor* (an ``Actor``): the person who pressed or clicked,
    or the way a yes came on the turn its sender sent."""
    from kiro_crew.owner_actions.model import Answerer

    who = Answerer(caller=actor.caller, host_owner=actor.host_owner).said_yes()
    via = str(actor.via or "")
    if via.startswith("channel:"):
        return f"{who} said yes on {via.split(':', 1)[1]}"
    if via in ("card", "page"):
        return f"{who} said yes on the dashboard"
    if via.startswith("mode:"):
        how = f"the chat's {via.split(':', 1)[1]} mode"
    elif via.startswith("grant:"):
        how = f"standing grant {via.split(':', 1)[1]}"
    else:
        how = "no question"
    return f"{how[0].upper()}{how[1:]} said yes on a turn sent by {who[0].lower()}{who[1:]}"


def _slot(state: Any, slot_key: str, session_key: str) -> Any:
    from kiro_crew.dashboard.state import _displaying_slot

    slot: Any = state.get_slot(slot_key) if slot_key else None
    if slot is None and session_key:
        slot = _displaying_slot(state, session_key)
    return slot


def _queue(state: Any, slot_key: str, session_key: str, text: str, *, row: bool = True) -> bool:
    slot = _slot(state, slot_key, session_key)
    if slot is None:
        return False
    if row:
        from kiro_crew.dashboard.state import append_and_surface

        try:
            append_and_surface(state, slot, "notice", f"ℹ {text}", "msg msg-info")
        except Exception:  # noqa: BLE001 - the queued line still reaches the next turn
            logger.debug("owner action notice row not shown", exc_info=True)
    pending = getattr(slot, "_pending_subagent_failures", None)
    if isinstance(pending, list):
        pending.append(text)
    return True


# ── a session no open tab shows ──

#: The most lines kept for one session, and the most sessions with lines kept.
_HELD_LINES = 32
_HELD_SESSIONS = 256


def _held(state: Any) -> dict[str, list[str]]:
    held = getattr(state, "owner_action_held_notes", None)
    if not isinstance(held, dict):
        held = state.owner_action_held_notes = {}
    return held


def hold(state: Any, session_key: str, text: str) -> bool:
    """Keep *text*, once, for the next turn of *session_key*; ``False`` for no session. Memory
    only, as a tab's own queue is."""
    if not session_key:
        return False
    held = _held(state)
    lines = held.setdefault(session_key, [])
    if text in lines:
        return True
    lines.append(text)
    del lines[:-_HELD_LINES]
    while len(held) > _HELD_SESSIONS:
        held.pop(next(iter(held)))
    return True


def adopt(state: Any, slot: Any, session_key: str) -> None:
    """Move the lines kept for *session_key* into *slot*'s queue: a tab shows it again."""
    pending = getattr(slot, "_pending_subagent_failures", None)
    if isinstance(pending, list):
        pending.extend(_held(state).pop(session_key, []))


def take_held(state: Any, keys: list[str]) -> tuple[list[str], Callable[[bool], None]] | None:
    """The lines kept for any of *keys*, for a turn no tab shows, and the call its settle
    makes: they are dropped once the turn landed. ``None`` when nothing is kept."""
    held = _held(state)
    taken = [(key, list(held[key])) for key in keys if held.get(key)]
    if not taken:
        return None

    def _settle(landed: bool) -> None:
        for key, lines in taken:
            if landed and held.get(key, [])[: len(lines)] == lines:
                del held[key][: len(lines)]
                if not held[key]:
                    del held[key]

    return [line for _key, lines in taken for line in lines], _settle


def leave(state: Any, req: Any, text: str) -> bool:
    """Write *text* into the chat that asked *req*; with no tab showing it, keep it for the
    asking session's next turn. ``False`` when there is neither."""
    slot_key = str(getattr(req, "slot_key", "") or "")
    session_key = str(getattr(req, "session_key", "") or "")
    if not _queue(state, slot_key, session_key, text):
        logger.info("owner action %s: no open chat; kept for its session's next turn", req.id)
        return hold(state, session_key, text)
    return True


# ── a yes that restarts the gateway ──

#: The kinds whose action restarts the gateway, and so ends the turn that asked.
ENDS_TURN = frozenset({"gateway.restart", "gateway.cutover"})

KEPT_NAME = "owner-action-notes.json"
KEPT_MAC_PURPOSE = "owner-action-notes"
#: A kept line older than this is not this restart's: it is dropped unread.
KEPT_MAX_AGE_SECS = 1800.0
_KEPT_MAX = 32


def restart_text(req: Any, actor: Any) -> str:
    """The line the asking chat reads after a yes that restarts the gateway."""
    return (
        f"{PREFIX} {said_yes(actor)} (request {req.id}): "
        f"{req.line or req.kind} The gateway restarted, which ended the turn that asked."
    )


def _kept_path() -> Path:
    from kiro_crew.config.loader import config_dir

    return Path(config_dir()) / KEPT_NAME


def _kept_key(path: Path) -> bytes:
    from kiro_crew.secrets import SecretVault

    key = SecretVault(path.parent).derive_subkey(KEPT_MAC_PURPOSE)
    if not isinstance(key, bytes) or len(key) < 16:
        raise ValueError("owner action note key unavailable")
    return key


def _kept_mac(key: bytes, rec: dict[str, Any]) -> str:
    body = json.dumps({k: v for k, v in rec.items() if k != "mac"}, sort_keys=True)
    return hmac.new(key, body.encode("utf-8"), hashlib.sha256).hexdigest()


def _read_kept(path: Path, key: bytes) -> list[dict[str, Any]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        logger.warning("kept owner action notes unreadable; none are read")
        return []
    now = time.time()
    kept = []
    for rec in raw if isinstance(raw, list) else []:
        if not isinstance(rec, dict) or not hmac.compare_digest(
            str(rec.get("mac") or ""), _kept_mac(key, rec)
        ):
            logger.warning("an owner action note the gateway did not write was dropped")
            continue
        if now - float(rec.get("at") or 0) <= KEPT_MAX_AGE_SECS:
            kept.append(rec)
    return kept


def _write_kept(path: Path, recs: list[dict[str, Any]]) -> None:
    from kiro_crew.atomic_write import atomic_write

    if not recs:
        path.unlink(missing_ok=True)
        return
    atomic_write(path, json.dumps(recs[-_KEPT_MAX:], sort_keys=True), restrict_to_owner=True)


def keep(req: Any, text: str) -> None:
    """Keep *text* for the chat that asked *req* across the restart its yes starts. Blocking.

    The gateway reads the line back on its next start (:func:`take_kept`) and queues it for
    that chat's resumed turn, as :func:`leave` does in a running gateway. The record
    carries a keyed MAC under a vault subkey, so a line the gateway did not write is
    dropped.
    """
    path = _kept_path()
    key = _kept_key(path)
    recs = [r for r in _read_kept(path, key) if r.get("request_id") != req.id]
    rec = {
        "request_id": req.id,
        "slot_key": str(getattr(req, "slot_key", "") or ""),
        "session_key": str(getattr(req, "session_key", "") or ""),
        "text": text,
        "at": time.time(),
    }
    rec["mac"] = _kept_mac(key, rec)
    _write_kept(path, recs + [rec])


def forget_kept(request_id: str) -> None:
    """Drop the kept line of *request_id*: its action did not restart anything. Blocking."""
    path = _kept_path()
    if not path.exists():
        # Nothing kept: no vault key is derived, so no vault folder is made for nothing.
        return
    try:
        recs = _read_kept(path, _kept_key(path))
    except ValueError:
        return
    left = [r for r in recs if r.get("request_id") != request_id]
    if len(left) != len(recs):
        _write_kept(path, left)


def take_kept() -> list[dict[str, Any]]:
    """The kept lines, deleted as they are read (a line is told once). Blocking."""
    path = _kept_path()
    if not path.exists():
        # Every start reads here: with nothing kept, no vault folder is made for nothing.
        return []
    try:
        recs = _read_kept(path, _kept_key(path))
    except ValueError:
        recs = []
    path.unlink(missing_ok=True)
    return recs


def queue_kept(state: Any, rec: dict[str, Any]) -> bool:
    """Queue one kept line (from :func:`take_kept`) for its chat's next turn, on the start.

    The row was written before the restart; only the in-memory queue was lost with it.
    """
    slot_key = str(rec.get("slot_key") or "")
    session_key = str(rec.get("session_key") or "")
    text = str(rec.get("text") or "")
    return _queue(state, slot_key, session_key, text, row=False) or hold(state, session_key, text)


__all__ = [
    "ENDS_TURN",
    "KEPT_NAME",
    "PREFIX",
    "adopt",
    "forget_kept",
    "keep",
    "leave",
    "queue_kept",
    "restart_text",
    "said_yes",
    "take_held",
    "take_kept",
    "text_for",
]

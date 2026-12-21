"""What the owner's Bot page shows of the turns an app woke (``crew_api_bot_wake``).

A wake turn runs on a session of its own that nobody views and that is dropped when
the turn ends, so the Bot's own thread neither runs nor lists it. This module keeps a
display record of each wake turn, in memory only, as the wake counts are kept:

* the Bot's Sessions list (``GET .../crew-workers``, owner only) lists it under the
  app's name the Bot was shown: while it runs from its live row, after it ends with
  its result and the start of its reply (:func:`rows_for`). The app's name is in that
  owner-only answer alone; the slot frame every dashboard reader gets carries none.

Nothing here changes the wake session: it stays card-exempt, keeps its memory mode,
and is dropped at turn end. A restart forgets every record.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

#: The list-row field that names the app a wake turn ran for.
WOKEN_BY_FIELD: Final = "woken_by"

#: Ended wakes kept per Bot, newest first. Guards memory: one caller may wake 120
#: times an hour for the life of the process, and every record holds a reply.
ENDED_KEPT: Final = 20
#: The longest reply a record keeps, for the same memory reason. The app reads the
#: whole reply from its own session; the page shows its start.
REPLY_PREVIEW_MAX: Final = 600


@dataclass
class WakeView:
    """One wake turn as the Bot page shows it."""

    key: str
    bot: str
    label: str
    started: str
    started_ms: int
    ended: str = ""
    result: str = ""
    reply: str = ""


_LOCK = threading.Lock()
_LIVE: dict[str, WakeView] = {}
_ENDED: dict[str, deque[WakeView]] = {}
#: Ended wakes past each Bot's newest :data:`ENDED_KEPT`, counted and not kept.
_EVICTED: dict[str, int] = {}


def _iso_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def started(key: str, bot: str, label: str) -> None:
    """Record that the wake turn on slot *key* runs for *bot*, sent by *label*."""
    view = WakeView(key, bot, label, _iso_now(), int(time.time() * 1000))
    with _LOCK:
        _LIVE[key] = view


def _reply_of(slot: Any) -> str:
    """The start of the wake turn's reply in *slot*, display-redacted, or ``""``.

    A wake session holds one turn, so its reply is every assistant row in order: a
    tool call cuts the text before it into a row of its own.
    """
    # circular import: chat_utils_display imports dashboard.state.
    from kiro_crew.dashboard.chat_utils_display import _cut_preview, _redact_for_display
    from kiro_crew.dashboard.system_notices import is_system_notice
    from kiro_crew.platform import redact_via_context
    from kiro_crew.security.redaction_switch import always_scan

    parts: list[str] = []
    for message in list(getattr(slot, "messages", None) or []):
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        if is_system_notice("assistant", message.get("meta")):
            continue
        text = message.get("content")
        if isinstance(text, str) and text.strip():
            parts.append(text.strip())
    if not parts:
        return ""
    # The active credential policy and display scanner redact the whole reply
    # before it is kept or cut, whatever the owner's redaction setting. The text
    # keeps its markdown, so a fenced result is shown, not folded away.
    with always_scan():
        return _cut_preview(
            _redact_for_display(redact_via_context("\n\n".join(parts))), REPLY_PREVIEW_MAX
        )


def ended(slot: Any, result: str) -> None:
    """Move the wake on *slot* to its Bot's ended list with *result* and its reply.

    A second call for the same slot changes nothing, so the driver's clean-up paths
    may each call it. Never raises: the page's record never fails a turn's end.
    """
    key = str(getattr(slot, "key", "") or "")
    with _LOCK:
        if key not in _LIVE:
            return
    try:
        reply = _reply_of(slot)
    except Exception:  # noqa: BLE001 - the row is listed without its reply
        reply = ""
    with _LOCK:
        # Taken only now: a record :func:`forget_bot` dropped meanwhile stays dropped.
        view = _LIVE.pop(key, None)
        if view is None:
            return
        view.ended, view.result, view.reply = _iso_now(), result, reply
        kept = _ENDED.setdefault(view.bot, deque(maxlen=ENDED_KEPT))
        if len(kept) == ENDED_KEPT:
            _EVICTED[view.bot] = _EVICTED.get(view.bot, 0) + 1
        kept.appendleft(view)


def forget_bot(bot: str) -> None:
    """Drop *bot*'s running and ended wake records so a Bot made later under the same
    name lists none. A running wake whose record is gone writes none when it ends
    (:func:`ended`).
    """
    with _LOCK:
        _ENDED.pop(bot, None)
        _EVICTED.pop(bot, None)
        for key in [k for k, v in _LIVE.items() if v.bot == bot]:
            del _LIVE[key]


def evicted(bot: str) -> int:
    """How many of *bot*'s ended wakes are past the ones its list keeps."""
    with _LOCK:
        return _EVICTED.get(bot, 0)


def live_keys(bot: str) -> frozenset[str]:
    """The slot keys of *bot*'s running wake turns."""
    with _LOCK:
        return frozenset(k for k, v in _LIVE.items() if v.bot == bot)


def rows_for(
    bot: str, live_rows: dict[str, tuple[str, str, str]], root: str
) -> list[dict[str, Any]]:
    """*bot*'s wake turns as worker-list rows of the Bot thread *root*: the running
    ones first, then the ended ones, newest first.

    *live_rows* maps each live wake row's key to its ``(status, group, last_activity)``
    reading; a running wake not in it (its slot not in this read) is left out.
    """
    with _LOCK:
        live = [v for v in _LIVE.values() if v.bot == bot]
        done = list(_ENDED.get(bot, ()))
    out: list[dict[str, Any]] = []
    for view in sorted(live, key=lambda v: v.started_ms, reverse=True):
        reading = live_rows.get(view.key)
        if reading is not None:
            out.append(_row(view, root, *reading))
    for view in done:
        out.append(_row(view, root, "closed", "done", view.ended))
    return out


def _row(view: WakeView, root: str, status: str, group: str, last_activity: str) -> dict[str, Any]:
    return {
        "key": view.key,
        "title": view.label,
        "agent": view.bot,
        "status": status,
        "group": group,
        "last_activity": last_activity or view.started,
        "created_at": view.started_ms,
        "ledger_item": "",
        "summary": view.reply,
        "created_by": root,
        "dispatched_by": root,
        WOKEN_BY_FIELD: view.label,
        "wake_result": view.result,
    }


def _reset_for_tests() -> None:
    with _LOCK:
        _LIVE.clear()
        _ENDED.clear()
        _EVICTED.clear()

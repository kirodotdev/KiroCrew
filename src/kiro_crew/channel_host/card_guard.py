"""Which posts are permission cards the gateway drew on a Bot's own chat app.

A permissions card on a Bot's own Slack app is posted through that app's channel
server (``slack.bot_card_poster``). The model must never edit one: an edit would
replace its Save and Cancel buttons. The Python server keeps its own registry in
its state folder (``kirocrew_channel_slack.server``), but a regroup of the app's
entries moves the server to another folder, and the Rust server keeps none. So the
gateway keeps this one too, in the channel host's own folder, by conversation and
message id alone: a regroup or a server switch does not change either. The facade
every model call to a channel server passes through
(``facade_bridge.ChannelBridge``) refuses an edit of a post listed here, whichever
server runs. A file that exists but cannot be read refuses every edit, and no card
is recorded over it, until it reads again.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

#: The registry's file name in the channel host's state folder.
FILE = "cards.json"
#: How long a card stays guarded whatever the cap: twice the hour a card waits for
#: its press, as the Python server keeps it (``CARD_GUARD_SECS`` there).
GUARD_SECS = 2 * 3600
#: The most older cards kept as well, newest first.
KEPT = 256
#: The tool that edits a post, on every chat app server.
EDIT_TOOL = "update_message"

_lock = threading.Lock()


def _path() -> Path:
    from kiro_crew.channel_host.boot import STATE_DIRNAME
    from kiro_crew.config.paths import config_dir

    return config_dir() / STATE_DIRNAME / FILE


def _load(path: Path) -> dict[tuple[str, str], float] | None:
    """The guards on disk; ``{}`` with no file, ``None`` when it cannot be read."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError):
        return None
    try:
        rows = json.loads(raw)
        if not isinstance(rows, list):
            return None
        return {(str(c), str(m)): float(at) for c, m, at in rows}
    except (ValueError, TypeError):
        return None


def remember(conversation: str, message_id: str) -> bool:
    """Guard a card the gateway just posted. False when the guard is not on disk."""
    from kiro_crew.atomic_write import atomic_write

    with _lock:
        path = _path()
        cards = _load(path)
        if cards is None:
            logger.warning("channel host: %s cannot be read; card not recorded", path)
            return False
        now = time.time()
        cards[(conversation, message_id)] = now
        young = {k: at for k, at in cards.items() if now - at < GUARD_SECS}
        old = sorted((at, k) for k, at in cards.items() if k not in young)[-KEPT:]
        young.update({k: at for at, k in old})
        try:
            atomic_write(path, json.dumps([[c, m, at] for (c, m), at in young.items()]))
        except OSError:
            logger.warning("channel host: card guard not saved", exc_info=True)
            return False
        return True


def edit_refusal(tool: str, arguments: dict[str, object]) -> str | None:
    """Why the model's *tool* call may not run, or ``None``: only an edit of a card."""
    if tool != EDIT_TOOL:
        return None
    cards = _load(_path())
    if cards is None:
        return "edits are off: Kiro Crew could not read which posts are its cards"
    key = (str(arguments.get("conversation") or ""), str(arguments.get("message_id") or ""))
    if key in cards:
        return "a card Kiro Crew posted is redrawn by Kiro Crew only"
    return None

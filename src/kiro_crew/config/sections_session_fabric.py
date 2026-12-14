"""The runtime fabric's help for the settings of ``config/sections_session.py`` whose behaviour
it changes. Imported only with the fabric on; with it off each key shows main's help."""

from __future__ import annotations

#: Settings key -> its help with the runtime fabric on.
HELP: dict[str, str] = {
    "session.max_per_creator": (
        "How many live sessions one creator may hold: a Bot's own chat, a "
        "conductor, or any session that opens other sessions (10-450). Left at "
        "50, the runtime_fabric feature preview on lifts it where this gateway's "
        "chats share engines or are refused them for a structural reason, and the"
        " new session runs on Kiro Agent. Another number you set holds "
        "everywhere. A creator that holds this many cannot open another until it "
        "closes one. The chats you open yourself do not count. All sessions "
        "together still stop at 500, except where that preview lifts that ceiling"
        " too, whatever number is set here. Read at each session create, so a "
        "change needs no restart."
    ),
}

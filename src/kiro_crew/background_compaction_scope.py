"""Which chats background compaction covers (``rfc-background-compaction.md``).

With ``session.background_compaction`` on (the default), a KAS dashboard chat that
is not a cron chat swaps Crew's own threshold compaction for background
compaction: the summary is written on the background session while the chat keeps
working, and the chat moves to a new session seeded with it between two turns
(``dashboard/chat_turn/background_compaction.py``). This module holds only the
scope and the two lines, so the compaction gate (``session_compaction.py``) can
ask without importing the dashboard.
"""

from __future__ import annotations

from typing import Any

#: The only harness background compaction runs on: Crew owns a switch on it (the
#: context cap's discard-and-seed), and it summarizes on its own at this share.
BACKGROUND_COMPACTION_BACKEND = "kas"
#: KAS's own summary line, in percent of the window. The switch line never sits
#: above it, so the switch is reached at a turn start before KAS stops a turn.
KAS_OWN_COMPACTION_PCT = 80.0
#: A model whose context window is under this, in tokens, keeps today's compaction.
#: On a 200K window ten points is 20K tokens, about one large tool output, and a seed
#: capped at half the switch line sits close to the fixed size of a session's start.
MIN_WINDOW_TOKENS = 400_000
#: Points between the start and switch lines. Also the growth a switched session
#: needs before its next attempt, so a chat cannot compact on every turn.
GAP_PCT = 10.0
#: A chat whose autocompact setting is under this keeps today's compaction: its
#: switch line would leave too little room between a switch's landing and the next.
MIN_SETTING_PCT = 50.0
#: The new seed (summary plus the rows after its snapshot) may hold at most this
#: share of the switch line, so a switch lands well under the line it fired at.
SEED_SHARE_OF_SWITCH = 0.5
#: Chars per token for sizing the seed. The context cap's low estimate (mixed
#: Chinese and English text), so a seed sized with it lands at or under its tokens.
SEED_CHARS_PER_TOKEN = 1.6

#: Dashboard chats only: their turn start is where the switch runs. A cron chat's
#: session key is ``cron:...``, or ``dashboard:cron-...`` for a cron tab slot with no
#: linked session; neither is covered.
_DASHBOARD_KEY_PREFIX = "dashboard:"
_CRON_SLOT_PREFIXES = ("cron:", "cron_", "cron-")
#: Chats remembered at once in each of background compaction's tables; past it the
#: oldest goes.
MAX_KEYS = 256


def enabled(cfg: Any = None) -> bool:
    """Whether ``session.background_compaction`` is on. On when unreadable, as its default.

    *cfg* is a loaded configuration; ``None`` reads the live snapshot, else the config
    file (a CLI process has no watcher). Never raises.
    """
    try:
        if cfg is None:
            from kiro_crew.config import live

            cfg = live.snapshot()
            if cfg is None:
                from kiro_crew.config.loader import KiroCrewConfig

                cfg = KiroCrewConfig.load()
        value = cfg.session.background_compaction
    except Exception:  # noqa: BLE001 -- unread means the default
        return True
    return value if isinstance(value, bool) else True


def key_in_scope(session_key: str) -> bool:
    """Whether *session_key* names a dashboard chat that is not a cron chat."""
    return (
        isinstance(session_key, str)
        and session_key.startswith(_DASHBOARD_KEY_PREFIX)
        and not session_key[len(_DASHBOARD_KEY_PREFIX) :].startswith(_CRON_SLOT_PREFIXES)
    )


def provider_in_scope(provider: Any) -> bool:
    """Whether *provider* is a KAS session. Only a literal ``"kas"`` counts."""
    backend = getattr(provider, "harness_managed_compaction_backend", None)
    return backend == BACKGROUND_COMPACTION_BACKEND


def window_in_scope(provider: Any) -> bool:
    """Whether *provider*'s model window, as the context meter reads it, is large enough.

    An unknown window keeps today's compaction.
    """
    from kiro_crew.context import window_for_provider_client

    try:
        window = window_for_provider_client(provider)
    except Exception:  # noqa: BLE001 -- unread means unknown
        return False
    return (
        isinstance(window, int) and not isinstance(window, bool) and (window >= MIN_WINDOW_TOKENS)
    )


def eligible(session_key: str, provider: Any, autocompact_pct: float, cfg: Any = None) -> bool:
    """Whether background compaction may run on this chat's session.

    *autocompact_pct* is the chat's effective setting (session, agent, global). On
    only at ``MIN_SETTING_PCT`` or more and a window of ``MIN_WINDOW_TOKENS`` or more.
    The dashboard's turn end also checks what only it can see (a private chat) and
    then :func:`cover` the session.
    """
    return (
        key_in_scope(session_key)
        and provider_in_scope(provider)
        and setting_in_scope(autocompact_pct)
        and window_in_scope(provider)
        and enabled(cfg)
        and not fell_back(session_key, provider)
    )


def applies(session_key: str, provider: Any, autocompact_pct: float, cfg: Any = None) -> bool:
    """Whether background compaction replaces Crew's threshold compaction for this chat.

    :func:`eligible`, and the dashboard's turn end has taken this session on
    (:func:`cover`): until then, and for a chat it refused (an Incognito or
    Temporary chat), Crew's own compaction runs as before.
    """
    return covered(session_key, provider) and eligible(session_key, provider, autocompact_pct, cfg)


#: Session key -> the provider session id the dashboard's turn end took on.
_COVERED: dict[str, str] = {}


def _provider_sid(provider: Any) -> str:
    return str(getattr(provider, "session_id", "") or "")


def cover(session_key: str, provider: Any) -> None:
    """The dashboard's turn end took *provider*'s session on *session_key* on."""
    sid = _provider_sid(provider)
    if not sid:
        return
    _COVERED.pop(session_key, None)
    while len(_COVERED) >= MAX_KEYS:
        _COVERED.pop(next(iter(_COVERED)))
    _COVERED[session_key] = sid


def covered(session_key: str, provider: Any) -> bool:
    """Whether *provider*'s session on *session_key* is one :func:`cover` took on."""
    sid = _provider_sid(provider)
    return bool(sid) and _COVERED.get(session_key) == sid


def lines(autocompact_pct: float) -> tuple[float, float]:
    """``(start, switch)`` in percent, from the chat's own autocompact setting.

    The switch line is the setting (session, then agent, then global), held at or
    under KAS's own line; the summary starts ``GAP_PCT`` below it: 70 gives (60, 70),
    85 gives (70, 80). Only read for a setting of ``MIN_SETTING_PCT`` or more.
    """
    switch = min(float(autocompact_pct), KAS_OWN_COMPACTION_PCT)
    return switch - GAP_PCT, switch


def setting_in_scope(autocompact_pct: float) -> bool:
    """Whether a chat at this autocompact setting gets background compaction."""
    return float(autocompact_pct) >= MIN_SETTING_PCT


def seed_budget_chars(switch_pct: float, window: int | None) -> int:
    """The most chars the new seed (summary plus delta) may hold: half the switch line.

    ``0`` when the window is unknown, which no seed fits.
    """
    if not window or window <= 0:
        return 0
    return int(window * switch_pct / 100 * SEED_SHARE_OF_SWITCH * SEED_CHARS_PER_TOKEN)


#: Session key -> (session id, monotonic deadline or ``None`` for good) of a session
#: that left the background path and gets today's compaction back: its rows outgrew
#: the seed or the summary's input (for good), or its summary failed (until the
#: cooldown ends). A new session on the key is covered again.
_FALLBACK: dict[str, tuple[str, float | None]] = {}


def fall_back(session_key: str, session_id: str, secs: float | None = None) -> None:
    """Return *session_key*'s session *session_id* to today's compaction.

    For *secs* seconds when given, else for as long as that session lives.
    """
    import time

    _FALLBACK.pop(session_key, None)
    while len(_FALLBACK) >= MAX_KEYS:
        _FALLBACK.pop(next(iter(_FALLBACK)))
    _FALLBACK[session_key] = (session_id, None if secs is None else time.monotonic() + secs)


def fell_back(session_key: str, provider: Any) -> bool:
    """Whether *provider*'s session on *session_key* is back on today's compaction."""
    import time

    held = _FALLBACK.get(session_key)
    if held is None:
        return False
    sid = str(getattr(provider, "session_id", "") or "")
    held_sid, until = held
    if sid and sid == held_sid and (until is None or time.monotonic() < until):
        return True
    _FALLBACK.pop(session_key, None)
    return False

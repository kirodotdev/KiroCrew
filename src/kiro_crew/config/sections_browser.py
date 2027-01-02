"""The ``browser`` section: which browser the agent drives, and the live view in chat.

Settings -> Browser writes every key here through ``PATCH /api/config/kirocrew``;
``browser_harness`` (the supervisor and the screencast) reads them with these
defaults. ``dashboard.browser_local_origins`` lives on the ``dashboard`` section;
it is the Preview tab's allowlist AND the loopback exception of the agent's
``browser`` navigate gate (``mcp_tools/browser.py``), so an entry there widens
what the agent may open, not only what the person previews.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from kiro_crew.config.fields import _meta, _safe_bool, _safe_int
from kiro_crew.config.sections_defaults import SectionReader

logger = logging.getLogger("kiro_crew.config.loader")


#: Which browser the agent drives. ``auto`` is the discovery order the RFC fixes
#: (the user's Chrome, then Edge on Windows, then Kiro's headless Chromium when
#: there is no display or the Chrome policy forbids remote debugging). The other
#: values are hand picks that each pin one rung of that ladder; ``edge`` pins Edge
#: on any desktop and fails instead of falling back, and ``headless`` is Kiro's
#: Chromium with no window even on a desktop.
BROWSER_CHOICE_AUTO = "auto"
BROWSER_CHOICES = (BROWSER_CHOICE_AUTO, "user_chrome", "edge", "kiro_chromium", "headless")

#: How chats share the browser's sign-ins. ``shared``: every chat's tabs live in the
#: browser's default context, with the person's own cookies. ``per_session``: each
#: chat gets its own in-memory browser context (``browser_harness.session_contexts``),
#: so two chats can be signed in to two accounts of one site at once.
BROWSER_ISOLATION_SHARED = "shared"
BROWSER_ISOLATION_PER_SESSION = "per_session"
BROWSER_ISOLATIONS = (BROWSER_ISOLATION_SHARED, BROWSER_ISOLATION_PER_SESSION)

#: Stream quality of the live view. ``auto`` lets the adaptive ladder in
#: ``browser_harness/screencast.py`` pick a rung from the measured link; a fixed
#: value pins the JPEG quality and scale and leaves only the frame rate adaptive.
#: ``auto`` and ``high`` also send one sharp settle frame when the page goes still.
LIVE_QUALITY_AUTO = "auto"
LIVE_QUALITIES = (LIVE_QUALITY_AUTO, "high", "medium", "low")

#: Frame-rate ceilings the card can be asked for. 60 is the ladder's top rung; the
#: machine's own limit is lower on a slow link, and the ladder never exceeds this.
LIVE_MAX_FPS_CHOICES = (15, 30, 60)
LIVE_MAX_FPS_DEFAULT = 60

# Values already warned about in this process, keyed on ``repr`` because they
# arrive from ``config.json`` and may be unhashable. The gateway loads config
# repeatedly, so an unusable stored value is per-install information, not
# per-load. Exposed for tests to reset.
_WARNED_BROWSER_VALUES: set[str] = set()


def _warn_once(key: str, value: object, resolved: object, choices: tuple) -> None:
    seen = f"{key}={value!r}"
    if seen in _WARNED_BROWSER_VALUES:
        return
    _WARNED_BROWSER_VALUES.add(seen)
    logger.warning(
        "Unusable %s %r; using %r instead. Choices: %s. Run 'kirocrew config set %s "
        "<value>' to choose one, or 'kirocrew config defaults --adopt %s' to drop the "
        "stored value and this notice.",
        key,
        value,
        resolved,
        ", ".join(str(c) for c in choices),
        key,
        key,
    )


def browser_choice_resolution(value: object) -> str:
    """The browser ``browser.choice`` of *value* selects. Pure; never logs.

    A JSON ``null`` is the absent key and takes the default. Any value outside
    :data:`BROWSER_CHOICES` degrades to ``auto``: that is the only value that can
    never leave the agent without a browser, since the discovery order falls
    through to Kiro's own Chromium.
    """
    if value in BROWSER_CHOICES:
        return str(value)
    return BROWSER_CHOICE_AUTO


def browser_isolation_resolution(value: object) -> str:
    """The isolation ``browser.isolation`` of *value* selects. Pure; never logs.

    Anything outside :data:`BROWSER_ISOLATIONS` is ``shared``: every chat's tabs in
    the browser's default context.
    """
    if value in BROWSER_ISOLATIONS:
        return str(value)
    return BROWSER_ISOLATION_SHARED


def live_quality_resolution(value: object) -> str:
    """The quality ``browser.live.quality`` of *value* selects. Pure; never logs."""
    if value in LIVE_QUALITIES:
        return str(value)
    return LIVE_QUALITY_AUTO


def _spelled_int(value: object) -> int | None:
    """The int a digit string spells, else None.

    ``str.isdigit`` also passes ``"\u00b2"`` and a run past Python's integer-string
    limit, which ``int`` refuses; both read as no number, so the caller falls back.
    """
    if not isinstance(value, str) or not value.strip().isdigit():
        return None
    try:
        return int(value.strip())
    except ValueError:
        return None


def live_max_fps_resolution(value: object) -> int:
    """The ceiling ``browser.live.max_fps`` of *value* selects. Pure; never logs.

    A digit string is an accepted spelling (``"30"``), so a value typed at the
    CLI reads back as the int. A bool is NOT a frame rate even though it is an
    int in Python; it degrades like any other junk, to the top rung, which is
    what the ladder would have reached anyway.
    """
    if isinstance(value, bool):
        return LIVE_MAX_FPS_DEFAULT
    spelled = _spelled_int(value)
    if spelled is not None:
        value = spelled
    if isinstance(value, int) and value in LIVE_MAX_FPS_CHOICES:
        return value
    return LIVE_MAX_FPS_DEFAULT


def _validated_choice(value: object) -> str:
    resolved = browser_choice_resolution(value)
    if value is not None and value not in BROWSER_CHOICES:
        _warn_once("browser.choice", value, resolved, BROWSER_CHOICES)
    return resolved


def _validated_isolation(value: object) -> str:
    resolved = browser_isolation_resolution(value)
    if value is not None and value not in BROWSER_ISOLATIONS:
        _warn_once("browser.isolation", value, resolved, BROWSER_ISOLATIONS)
    return resolved


def _validated_quality(value: object) -> str:
    resolved = live_quality_resolution(value)
    if value is not None and value not in LIVE_QUALITIES:
        _warn_once("browser.live.quality", value, resolved, LIVE_QUALITIES)
    return resolved


def _validated_max_fps(value: object) -> int:
    resolved = live_max_fps_resolution(value)
    number = _spelled_int(value)
    spelled = value if number is None else number
    if value is not None and not (
        isinstance(spelled, int) and not isinstance(spelled, bool) and spelled == resolved
    ):
        _warn_once("browser.live.max_fps", value, resolved, LIVE_MAX_FPS_CHOICES)
    return resolved


@dataclass
class BrowserLiveConfig:
    """``browser.live``: the live view of the agent's browser in chat."""

    enabled: bool = field(
        default=True,
        metadata=_meta(
            "Show live view in chat",
            "When the agent uses the browser, the turn shows a live card of the page "
            "in the chat. Click the picture to take over. Off hides the card; the "
            "agent still browses.",
        ),
    )
    quality: str = field(
        default=LIVE_QUALITY_AUTO,
        metadata=_meta(
            "Quality",
            "`auto` adapts frame rate and picture quality to your link, lowering the "
            "frame rate first and the picture only when even the lowest frame rate "
            "does not fit; a still page gets one sharp frame. A fixed value pins the "
            "picture quality and leaves only the frame rate adaptive.",
            enum=list(LIVE_QUALITIES),
        ),
    )
    max_fps: int = field(
        default=LIVE_MAX_FPS_DEFAULT,
        metadata=_meta(
            "Max frame rate",
            "Frames per second the live view never exceeds: 15, 30 or 60. 60 is the "
            "most this machine streams. No frames are sent while the card is off "
            "screen.",
            enum=list(LIVE_MAX_FPS_CHOICES),
        ),
    )
    mask_passwords: bool = field(
        default=True,
        metadata=_meta(
            "Mask password fields",
            "Cover password boxes in the live picture. Passwords are only ever typed "
            "by you, during a takeover; they never pass through the agent and, with "
            "this on, never appear in a frame.",
        ),
    )

    @classmethod
    def from_raw(cls, section: object) -> "BrowserLiveConfig":
        """Build from a raw ``browser.live`` dict; a non-dict builds the defaults."""
        if not isinstance(section, dict):
            return cls()
        reader = SectionReader(cls, section)
        return cls(
            enabled=reader.read("enabled", _safe_bool),
            quality=_validated_quality(reader.get("quality")),
            max_fps=_validated_max_fps(reader.get("max_fps")),
            mask_passwords=reader.read("mask_passwords", _safe_bool),
        )


#: ``browser.recording`` byte caps, in MB. The defaults hold minutes of steady
#: change per chat; the bounds keep a hand-edited value from meaning "no cap".
RECORDING_SESSION_MB_DEFAULT = 200
RECORDING_TOTAL_MB_DEFAULT = 1024
RECORDING_MB_MIN = 1
RECORDING_MB_MAX = 100_000


@dataclass
class BrowserRecordingConfig:
    """``browser.recording``: the per-turn replay of what the agent did in the browser."""

    enabled: bool = field(
        default=True,
        metadata=_meta(
            "Record browser turns for replay",
            "Keep a replay of each turn the agent browses: masked pictures of the page "
            "and the clicks, typing and scrolls, so you can play the turn back later. "
            "Password fields are covered before a picture is kept, and typed secrets "
            "are kept as a length only. Kept only on this machine, and removed with "
            "the chat.",
        ),
    )
    max_session_mb: int = field(
        default=RECORDING_SESSION_MB_DEFAULT,
        metadata=_meta(
            "Replay space per chat (MB)",
            "The most replay one chat keeps. Past it the chat's oldest turns are removed first.",
        ),
    )
    max_total_mb: int = field(
        default=RECORDING_TOTAL_MB_DEFAULT,
        metadata=_meta(
            "Replay space in total (MB)",
            "The most replay all chats keep together. Past it the oldest turns are "
            "removed first, whichever chat they belong to.",
        ),
    )

    @classmethod
    def from_raw(cls, section: object) -> "BrowserRecordingConfig":
        if not isinstance(section, dict):
            return cls()
        reader = SectionReader(cls, section)
        return cls(
            enabled=reader.read("enabled", _safe_bool),
            max_session_mb=reader.read(
                "max_session_mb", _safe_int, RECORDING_MB_MIN, RECORDING_MB_MAX
            ),
            max_total_mb=reader.read("max_total_mb", _safe_int, RECORDING_MB_MIN, RECORDING_MB_MAX),
        )


#: ``browser.run`` ceilings. 0 is off; the bounds keep a hand-edited value sane.
RUN_MAX_OPS_CAP = 1_000_000
RUN_MAX_REPEATS_CAP = 10_000
RUN_MAX_MINUTES_CAP = 1_440


@dataclass
class BrowserRunConfig:
    """``browser.run``: a stop for a browser task that runs on or goes round in circles."""

    max_ops: int = field(
        default=0,
        metadata=_meta(
            "Most browser steps per chat",
            "After this many browser steps in one chat, the next one is not run and "
            "the agent is told why. Taking over the browser or starting a new chat "
            "counts again from zero. 0 (the default) sets no limit.",
        ),
    )
    max_repeats: int = field(
        default=0,
        metadata=_meta(
            "Most repeats of one step",
            "After this many times in a row of the same browser step with the same "
            "details (the same click on the same element, the same scroll), the next "
            "one is not run and the agent is told to try something else. Any "
            "different step starts the count again. 0 (the default) sets no limit.",
        ),
    )
    max_minutes: int = field(
        default=0,
        metadata=_meta(
            "Most minutes of one browser run",
            "Once a chat's browser run has lasted this many minutes since its first "
            "step, the next step is not run and the agent is told why. Time between "
            "turns counts, as the step count does. Taking over the browser or starting "
            "a new chat starts the clock again. 0 (the default) sets no limit.",
        ),
    )

    @classmethod
    def from_raw(cls, section: object) -> "BrowserRunConfig":
        if not isinstance(section, dict):
            return cls()
        reader = SectionReader(cls, section)
        return cls(
            max_ops=reader.read("max_ops", _safe_int, 0, RUN_MAX_OPS_CAP),
            max_repeats=reader.read("max_repeats", _safe_int, 0, RUN_MAX_REPEATS_CAP),
            max_minutes=reader.read("max_minutes", _safe_int, 0, RUN_MAX_MINUTES_CAP),
        )


#: The range ``browser.windows.max_open`` is held to.
WINDOWS_MAX_OPEN_CAP = 16
#: The range ``browser.windows.idle_minutes`` is held to: a day.
WINDOWS_IDLE_MINUTES_CAP = 24 * 60


def _idle_minutes(raw: object) -> int | None:
    """The owner's idle time in range, or ``None`` for none: unset, 0, or no number.

    Kept as ``None``, never written as 0: a build before this reads 0 as one minute, and
    ``null`` as its own default.
    """
    value = _safe_int(raw, 0, 0, WINDOWS_IDLE_MINUTES_CAP)
    return value or None


@dataclass
class BrowserWindowsConfig:
    """``browser.windows``: how many chats browse at once, each in a window of its own."""

    max_open: int = field(
        default=12,
        metadata=_meta(
            "Most chat windows at once",
            "Each chat browses in a browser window of its own, and chats in different "
            "windows browse at the same time. This is how many such windows may be "
            "open at once. A chat that needs one more takes the place of a window that nobody "
            "needs: the longest unused one that nothing was typed or chosen in, or else one "
            "whose page shows nothing unsent. A window that is in use, plays something or was "
            "taken over by you is never closed for it, nor is one on your own screen that had a "
            "step in the last 15 minutes or shows something unsent. With none to close, the chat "
            "waits up to about two minutes, then is told the browser is busy. Each window costs "
            "memory, about as much as one open tab. While your computer is short of memory and "
            "this is left at its default, a window past the fourth opens only for one that "
            "closes.",
        ),
    )
    idle_minutes: int | None = field(
        default=None,
        metadata=_meta(
            "Close an idle chat window after (minutes)",
            "Unset (the default), a chat's browser window stays open until the chat ends, "
            "and closes earlier only when another chat needs its place or the computer is "
            "short of memory. With a number, it also closes after that many minutes "
            "without a browser step, whatever it holds. The chat's next step "
            "opens a new one; shared sign-ins stay, a separate chat's own cookies "
            "do not.",
            nullable=True,
            min=1,
            max=WINDOWS_IDLE_MINUTES_CAP,
        ),
    )

    @classmethod
    def from_raw(cls, section: object) -> "BrowserWindowsConfig":
        if not isinstance(section, dict):
            return cls()
        reader = SectionReader(cls, section)
        return cls(
            max_open=reader.read("max_open", _safe_int, 1, WINDOWS_MAX_OPEN_CAP),
            idle_minutes=_idle_minutes(section.get("idle_minutes")),
        )


#: Most ``browser.credentials.domains`` entries kept; an allowlist is a handful of
#: company domains, and the rest of a longer list is dropped with one warning.
CREDENTIAL_DOMAINS_CAP = 64
#: One ``browser.credentials.domains`` entry as the Settings write accepts it: two
#: or more lowercase DNS labels, no port, wildcard or leading dot. The seam
#: (``browser_harness.credentials``) compiles this same pattern for what a provider
#: declares, and also refuses an all-digit IP literal.
CREDENTIAL_DOMAIN_PATTERN = r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}"


def coerce_credential_domains(raw: object) -> list[str]:
    """``browser.credentials.domains`` as lowercase host names; ``[]`` when unset.

    An empty list is meaningful: it lets the edition's provider supply the
    default. Anything that is not a list is unset too. Entries
    keep only what can name a host (a leading dot is dropped); the precise check,
    which refuses a single label, an IP or a wildcard, is the seam's own
    (``browser_harness.credentials.normalize_declared_domains``).
    """
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        host = item.strip().lower().lstrip(".")
        if host and host not in out:
            out.append(host)
    if len(out) > CREDENTIAL_DOMAINS_CAP:
        _warn_once("browser.credentials.domains", f"{len(out)} entries", "the first 64", ())
        out = out[:CREDENTIAL_DOMAINS_CAP]
    return out


@dataclass
class BrowserCredentialsConfig:
    """``browser.credentials``: whether an edition's sign-in reaches Kiro's Chromium."""

    enabled: bool | None = field(
        default=None,
        metadata=_meta(
            "Use your organisation's sign-in",
            "Let Kiro's own Chromium start signed in to the sites below, using the "
            "sign-in your edition of Kiro Crew provides. Unset follows the edition's "
            "default; with no edition provider it does nothing. Your own Chrome is "
            "never changed.",
        ),
    )
    domains: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Sign-in domains",
            "The sites that sign-in may be used for, such as `example.com` (which "
            "covers its subdomains). Only a domain both listed here and served by "
            "the edition is used. Empty follows the edition's default.",
        ),
    )

    @classmethod
    def from_raw(cls, section: object) -> "BrowserCredentialsConfig":
        if not isinstance(section, dict):
            return cls()
        enabled = section.get("enabled")
        return cls(
            enabled=enabled if isinstance(enabled, bool) else None,
            domains=coerce_credential_domains(section.get("domains")),
        )


@dataclass
class BrowserConfig:
    """``browser``: the browser the agent drives, and the live view in chat.

    Every field is hot-applied: the supervisor reads ``choice`` when it next
    launches or attaches a browser, and the screencast reads ``live`` when it
    next starts a stream.
    """

    choice: str = field(
        default=BROWSER_CHOICE_AUTO,
        metadata=_meta(
            "Browser",
            "Which browser the agent drives. `auto` picks your Chrome (with your "
            "logins, once you allow remote debugging in it), then Edge on Windows, "
            "then Kiro's own Chromium without a window on a machine with no display. "
            "`user_chrome` and `kiro_chromium` pin one of those; `headless` runs "
            "Kiro's Chromium without a window even on a desktop. `edge` attaches to "
            "your Edge on any desktop and fails, never falling back, when Edge is "
            "missing, refuses debugging connections, or Windows policy forbids it.",
            enum=list(BROWSER_CHOICES),
        ),
    )
    isolation: str = field(
        default=BROWSER_ISOLATION_SHARED,
        metadata=_meta(
            "Browser isolation",
            "`per_session` gives each chat its own browser container: separate "
            "cookies, site storage and cache that no other chat can see, discarded "
            "when the chat ends; on a desktop its tabs open in their own window. "
            "`shared` lets every chat use the one browser as it is.",
            enum=list(BROWSER_ISOLATIONS),
        ),
    )
    report_changes: bool = field(
        default=False,
        metadata=_meta(
            "Report what a step changed",
            "After a click, a typed entry or a choice in a list, the browser's answer "
            "also says what the page did: a new address or title, a dialog that "
            "opened or closed, new alert or status text, the names of fields that "
            "failed validation, and the controls that appeared or went away. The "
            "agent then needs fewer page reads between steps. Each step takes a "
            "fraction of a second longer, and the report covers the page's own "
            "document, not what is inside frames. Off by default.",
        ),
    )
    task_judge: bool = field(
        default=False,
        metadata=_meta(
            "Judge fast loops and keep site notes",
            "When the browser's fast loop (`reflex`) ends, the decision model also "
            "judges whether the goal was reached, whether the site blocked the "
            "automated browser, and why it failed. Up to five short notes per site "
            "about steps that failed or did nothing are kept on this computer, and "
            "the next fast loop or page open on that site gets them. Notes never hold "
            "the goal, typed values, links, e-mail addresses or long numbers. Works "
            "only while the decision model may help the browser. Off by default.",
        ),
    )
    local_network_access: bool = field(
        default=True,
        metadata=_meta(
            "Let the agent's browser reach your local network",
            "Kiro's Chromium lets every page it opens send requests to private-network "
            "addresses this machine can reach (such as 10.x or 192.168.x), which some "
            "internal sites need to load, including services on this machine that "
            "listen on a network address. Loopback (127.0.0.1, localhost) and the "
            "cloud metadata services (such as 169.254.169.254) stay blocked either "
            "way. Off leaves Chromium's own default: blocked when it "
            "runs with no window, a prompt when it has one. Takes effect the next "
            "time the browser starts.",
        ),
    )
    live: BrowserLiveConfig = field(
        default_factory=BrowserLiveConfig,
        metadata=_meta("Live view", "The live view of the agent's browser in chat."),
    )
    credentials: BrowserCredentialsConfig = field(
        default_factory=BrowserCredentialsConfig,
        metadata=_meta(
            "Sign-in for Kiro's Chromium",
            "Whether the edition's sign-in is put into Kiro's own Chromium, and for "
            "which domains.",
        ),
    )
    recording: BrowserRecordingConfig = field(
        default_factory=BrowserRecordingConfig,
        metadata=_meta(
            "Turn replay",
            "The per-turn replay of the agent's browsing, and how much of it is kept.",
        ),
    )

    run: BrowserRunConfig = field(
        default_factory=BrowserRunConfig,
        metadata=_meta(
            "Run limits",
            "An optional stop for a long browser task: a most number of repeats of one "
            "step. Off by default.",
        ),
    )
    windows: BrowserWindowsConfig = field(
        default_factory=BrowserWindowsConfig,
        metadata=_meta(
            "Chat windows",
            "Each chat browses in a window of its own, at the same time as other "
            "chats: how many such windows may be open, and when an idle one closes.",
        ),
    )

    @classmethod
    def from_raw(cls, section: object) -> "BrowserConfig":
        """Build from a raw ``browser`` dict -- the ONE parse site.

        Every value is NORMALIZED rather than validated-and-rejected, like
        :meth:`DecisionsConfig.from_raw`: a hand-edited ``config.json`` must not
        stop the gateway booting, and every key here has a value that cannot make
        things worse (``auto`` finds a browser; the ladder's top rung is what it
        would reach anyway). Accepts whatever ``json.loads`` produced, ``None`` and
        a non-dict included.
        """
        # Imported here, not at module level: every module-level name an owner binds
        # is served by the ``config.sections`` facade, whose import list is frozen.
        from kiro_crew.config.fields import _coerce_bool

        if not isinstance(section, dict):
            return cls()
        reader = SectionReader(cls, section)
        return cls(
            choice=_validated_choice(reader.get("choice")),
            isolation=_validated_isolation(reader.get("isolation")),
            report_changes=reader.read("report_changes", _safe_bool),
            task_judge=reader.read("task_judge", _safe_bool),
            # ``_coerce_bool`` with an OFF fallback, as ``auto_update`` does: a
            # hand-written ``"false"`` must stay off, and a value nobody can
            # read must not widen what pages reach. Only an ABSENT key is on.
            local_network_access=(
                reader.default("local_network_access")
                if "local_network_access" not in section
                else _coerce_bool(section.get("local_network_access"), False)
            ),
            live=BrowserLiveConfig.from_raw(section.get("live")),
            credentials=BrowserCredentialsConfig.from_raw(section.get("credentials")),
            recording=BrowserRecordingConfig.from_raw(section.get("recording")),
            run=BrowserRunConfig.from_raw(section.get("run")),
            windows=BrowserWindowsConfig.from_raw(section.get("windows")),
        )

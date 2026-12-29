"""The user agent Kiro's Chromium sends when it runs headless.

Headless Chromium names itself in every request: its user agent reads
``HeadlessChrome/<major>.0.0.0`` where a windowed one reads ``Chrome/<major>.0.0.0``,
and nothing else differs. Some sites filter that token and answer 403 to any
request carrying it, their own sign-in script included, so the page never leaves
its loading screen. The headless launch therefore passes ``--user-agent`` with the
string the same build sends with a window.

``--user-agent`` covers every request and ``navigator.userAgent`` in every browser
context, tab, popup and worker, from the first request on, which a per-tab CDP
override cannot promise. The switch does not set the client hint brands. On the
full build they need nothing: its ``Sec-CH-UA`` list names ``Chromium`` and a
GREASE brand, never a headless one, and with the switch set Chromium leaves the
high-entropy ``fullVersionList`` hint empty. ``chrome-headless-shell`` (the build
of a host with an old libcups) still lists a ``HeadlessChrome`` brand.
shortcut: the shell's brands stay as they are; a CDP ``userAgentMetadata``
override on every agent tab would set them, when a site is found that filters them.

The string is built the way Chromium builds its reduced user agent: one frozen
platform token per OS (the same on every CPU) and the major version with three
zeros. The major comes from the build the supervisor is launching
(:attr:`~kiro_crew.browser_harness.chromium.ChromiumState.version`), so a
version bump moves it with no edit here.
"""

from __future__ import annotations

from kiro_crew.browser_harness.chromium import ChromiumState

#: Chromium's frozen platform token (``GetUnifiedPlatform`` of its reduced user
#: agent), by Chrome for Testing platform key. Linux and macOS read the same on
#: arm64 as on x86_64.
_UNIFIED_PLATFORM: dict[str, str] = {
    "linux64": "X11; Linux x86_64",
    "linux-arm64": "X11; Linux x86_64",
    "mac-x64": "Macintosh; Intel Mac OS X 10_15_7",
    "mac-arm64": "Macintosh; Intel Mac OS X 10_15_7",
    "win64": "Windows NT 10.0; Win64; x64",
    "win32": "Windows NT 10.0; Win64; x64",
}

_TEMPLATE = (
    "Mozilla/5.0 ({platform}) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/{major}.0.0.0 Safari/537.36"
)

USER_AGENT_SWITCH = "--user-agent="


def windowed_user_agent(state: ChromiumState) -> str | None:
    """The user agent *state*'s build sends with a window, or ``None`` when unknown.

    Unknown is a platform with no frozen token or a version whose major is not a
    number; the launch then adds no switch and Chromium keeps its own string.
    """
    platform = _UNIFIED_PLATFORM.get(state.platform or "")
    major = state.version.split(".", 1)[0]
    if platform is None or not major.isdigit():
        return None
    return _TEMPLATE.format(platform=platform, major=int(major))


def headless_launch_args(state: ChromiumState) -> list[str]:
    """The switch a headless launch adds so no request says ``HeadlessChrome``."""
    agent = windowed_user_agent(state)
    return [] if agent is None else [USER_AGENT_SWITCH + agent]

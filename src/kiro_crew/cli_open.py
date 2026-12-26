"""``kirocrew open``: hand the desktop app a ``kirocrew://`` deep link.

The desktop app registers the ``kirocrew`` URL scheme (``website/electron/
deep-link.js`` owns the grammar and the allowlist; the Electron shell routes an
accepted URL to the dashboard's own ``/chat?sid=`` page). This command is the
CLI face of that scheme, so a script, a Raycast action or another local app can
say "open this session in Kiro Crew" without knowing the URL shape.

The slot-key grammar is duplicated here on purpose and pinned by a test against
the JavaScript module: the two must agree, and a Python caller cannot import the
Electron side. Nothing here makes a network call. Opening goes through
:func:`kiro_crew.platform_compat_trust.open_with_default_app` on macOS and Linux
(the same launcher the dashboard's "open file" uses) and ``os.startfile`` on
Windows, where that helper refuses; either way the OS dispatches to whatever
registered the scheme. ``--print`` skips the OS step.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from urllib.parse import quote, unquote

from kiro_crew.computer_use import windows_desktop
from kiro_crew.platform_compat import startfile_with_user_lookup
from kiro_crew.platform_compat_trust import desktop_launcher_available, open_with_default_app

SCHEME = "kirocrew"

#: Mirrors ``SLOT_KEY_RE`` in website/electron/deep-link.js. Checked with
#: ``fullmatch``: under ``re.match`` a trailing ``$`` also matches before a final
#: newline, which the JavaScript regex (no ``m`` flag) does not.
_SLOT_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$")

#: Mirrors ``CREW_SLOT_KEY_RE`` in website/electron/deep-link.js: a crew link's key
#: is also stored as that crew's last-chat hint, which holds at most 128 characters.
_CREW_SLOT_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

#: How long ``open_url`` waits for ``open`` / ``xdg-open`` to report whether an
#: application took the URL.
_LAUNCHER_WAIT_SECS = 2.0


class DeepLinkError(ValueError):
    """A target the desktop app's resolver would refuse."""


def build_deep_link(*, session: str | None = None, crew: str | None = None) -> str:
    """Return the ``kirocrew://`` URL for *session* on the hub or on *crew*.

    With no session the URL is the bare scheme, which brings the app forward.
    Raises :class:`DeepLinkError` for a key or crew id the desktop resolver would
    refuse, so the CLI fails here with a reason instead of launching the app onto
    a URL it then drops.
    """
    if not session:
        if crew is not None:
            raise DeepLinkError(
                "--crew needs a session key: the link opens one session on that crew"
            )
        return f"{SCHEME}://"
    if "%" in session:
        # The help points at the dashboard URL's ``?sid=`` value, which the dashboard
        # writes percent-encoded. ``%`` is outside the key grammar, so decoding once
        # changes nothing a valid key could mean; decoded junk still fails below.
        session = unquote(session)
    if crew is None:
        if not _SLOT_KEY_RE.fullmatch(session):
            raise DeepLinkError(
                "session key may contain letters, digits, '.', '_', ':' and '-', "
                "must start with a letter or digit, and be at most 200 characters"
            )
        return f"{SCHEME}://chat?sid={quote(session, safe='')}"
    # The registry's own crew id rule; imported here so a hub link does not load it.
    from kiro_crew.instances.registry import _ID_RE as crew_id_re

    if not crew_id_re.fullmatch(crew):
        raise DeepLinkError(
            "crew id is the crew's key in instances.json (lowercase letters, digits "
            "and '-', at most 63 characters), not its display name"
        )
    if not _CREW_SLOT_KEY_RE.fullmatch(session):
        raise DeepLinkError(
            "session key on a crew may contain letters, digits, '.', '_', ':' and '-', "
            "must start with a letter or digit, and be at most 128 characters"
        )
    return f"{SCHEME}://chat?crew={crew}&sid={quote(session, safe='')}"


def open_url(url: str, platform: str = sys.platform) -> tuple[bool, str]:
    """Hand *url* to the OS. Returns ``(ok, detail)``; never raises.

    On macOS and Linux the shared launcher starts ``/usr/bin/open`` or
    ``xdg-open`` (from ``/usr/bin``, or on NixOS from its system profile) with
    ``PATH`` pinned to trusted directories and waits
    up to :data:`_LAUNCHER_WAIT_SECS` for it to exit. A non-zero exit means no
    application took the scheme, which is the case this command must report. A
    launcher still running at the deadline counts as opened, so an ``xdg-open``
    that runs the app in the foreground cannot hold the command open. Windows
    uses ``os.startfile``, because the shared launcher refuses Windows by design,
    and only from a signed-in desktop session: in Session 0 (a service, an SSH
    login) nothing it starts reaches a screen, so the reason is returned instead.
    """
    if platform.startswith("win"):
        no_desktop = windows_desktop.refusal_reason(windows_desktop.session_id())
        if no_desktop:
            return False, no_desktop
        try:
            startfile_with_user_lookup(os.startfile, url)  # type: ignore[attr-defined]
            return True, "os.startfile"
        except OSError as exc:  # no handler registered, or a refused launch
            return False, str(exc)
    if not desktop_launcher_available():
        # The shared launcher answers False here without trying, which is not
        # "no app registered": an SSH or headless host has no desktop to open into.
        return False, "no desktop session or URL opener on this host"
    if open_with_default_app(url, wait_for_exit=_LAUNCHER_WAIT_SECS):
        return True, "open_with_default_app"
    return False, f"no application is registered for {SCHEME}://"


def cmd_open(args: argparse.Namespace) -> int:
    """Entry point for ``kirocrew open``."""
    try:
        url = build_deep_link(
            session=getattr(args, "session", None), crew=getattr(args, "crew", None)
        )
    except DeepLinkError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 2
    if getattr(args, "print_url", False):
        print(url)
        return 0
    ok, detail = open_url(url)
    if ok:
        return 0
    print(
        f"❌ Could not open {url} ({detail}). The kirocrew:// scheme is registered by the "
        "Kiro Crew desktop app's installer; with no desktop app installed, open the dashboard "
        "in a browser instead (`kirocrew token`).",
        file=sys.stderr,
    )
    return 1

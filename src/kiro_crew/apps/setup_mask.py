"""Paths hidden from the setup steps of an app backend: install, build and probe.

An npm install, a pip source build and the interpreter probe run app-controlled code
before the backend starts. That code needs neither the gateway's secret files nor the
audit signing key (``trust/sel_hmac.key``): a backend with the gateway route writes its
rows through the gateway, and a backend without it signs in its own process later, never
in a setup step. So every setup step hides the key, whether or not the backend will have
the route.
"""

from __future__ import annotations

from kiro_crew.sandbox_tiers import app_backend_secret_mask_targets
from kiro_crew.sel import sel_hmac_key_path

_KEY_NAME = "sel_hmac.key"


def sel_key_locations() -> tuple[str, ...]:
    """The key at ``trust/`` and the legacy leaf beside the log, whichever one is live.

    Before the log is built, ``sel_hmac_key_path()`` names the ``trust/`` path without
    looking for a legacy key that has not moved yet, and after a failed move it names the
    legacy path. A setup step runs before either is settled, so it hides both.
    """
    live = sel_hmac_key_path()
    home = live.parent.parent if live.parent.name == "trust" else live.parent
    return str(home / "trust" / _KEY_NAME), str(home / _KEY_NAME)


def app_setup_mask_targets() -> tuple[str, ...]:
    """The gateway secret files and both locations of the audit signing key."""
    return (*app_backend_secret_mask_targets(), *sel_key_locations())

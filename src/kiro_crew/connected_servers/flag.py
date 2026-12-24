"""Whether runner pools are on: they are part of Session Environments.

A connected Kiro Crew Server's runner pools and shared folders are an
option inside Session Environments, not a preview of their own, so they follow
Session Environments' two switches:

* its developer flag
  (:func:`kiro_crew.session_environment.session_environments_enabled`), which a
  gateway reads once at start; and
* its preview, ``dashboard.feature_previews.session_environments`` (Settings >
  Developer > Feature Previews), read per call, so turning it on or off needs no
  restart.

While either is off the picker offers no server pool or folder. A chat already on
a server runner keeps running there (its files are there).
"""

from __future__ import annotations

from typing import Any, Final, Optional

#: The ``dashboard.feature_previews`` switch runner pools follow: Session
#: Environments' own (``mc-preview-session-environments`` in
#: ``website/src/utils/previewFlags.ts``).
PREVIEW_NAME: Final[str] = "session_environments"

#: Why runner pools are off when the preview switch is the one that is off.
DISABLED_REASON: Final[str] = (
    "Session Environments is turned off on this gateway; turn it on in "
    "Settings > Developer > Feature Previews"
)
#: Why runner pools are off when the gateway started without the developer flag.
DEVELOPER_GATE_REASON: Final[str] = (
    "Runner pools needs Session Environments on this gateway: restart it "
    "with KIROCREW_DEV_MODE=1"
)


def refusal(cfg: Any = None) -> Optional[str]:
    """Why runner pools may not be used on this gateway now, or None when they may."""
    from kiro_crew.edition_locks import preview_on
    from kiro_crew.session_environment import session_environments_enabled

    if not session_environments_enabled():
        return DEVELOPER_GATE_REASON
    if not preview_on(PREVIEW_NAME, cfg):
        return DISABLED_REASON
    return None


def runner_pools_enabled(cfg: Any = None) -> bool:
    """Whether this gateway places chats on a server's runner pools."""
    return refusal(cfg) is None

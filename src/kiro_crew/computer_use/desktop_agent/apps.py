"""The apps a fast desktop run may find named in a request: the open ones and the installed."""

from __future__ import annotations

import logging

from kiro_crew import platform_compat
from kiro_crew.computer_use import enable_state, policy, service
from kiro_crew.computer_use.desktop_agent.moves import AppName

logger = logging.getLogger(__name__)


def known() -> "tuple[AppName, ...]":
    """BLOCKING. Open apps first, then installed ones that are not open.

    Empty while Computer Use is off, without a desktop session, or when the windows cannot
    be listed. An app the target policy refuses is left out.
    """
    state = enable_state.load_state()
    svc = service.get_shared_service()
    if not enable_state.is_enabled(state) or svc.session_refusal() is not None:
        return ()
    cfg = enable_state.load_policy_config(state)
    verify = svc.anchor_verifier()
    out = [
        AppName(ref.name, ref.bundle_id, running=True, pid=ref.pid)
        for ref in svc.list_apps()
        if ref.name and policy.check_app(ref, cfg, verify_anchor=verify) is None
    ]
    open_names = {app.name.casefold() for app in out}
    out += [AppName(name) for name in _installed() if name.casefold() not in open_names]
    return tuple(out)


def _installed() -> "tuple[str, ...]":
    if not platform_compat.IS_MACOS:
        return ()
    from kiro_crew.computer_use import launch_macos

    return tuple(app.name for app in launch_macos.installed_apps())


__all__ = ["known"]

"""The apps a fast desktop run may find named in a request: the open ones and the installed."""

from __future__ import annotations

import logging

from kiro_crew import platform_compat
from kiro_crew.computer_use import enable_state, policy, service
from kiro_crew.computer_use.desktop_agent.moves import AppName
from kiro_crew.computer_use.types import AppRef

logger = logging.getLogger(__name__)


def known() -> "tuple[AppName, ...]":
    """BLOCKING. Open apps first, then installed ones that are not open.

    Empty while Computer Use is off, without a desktop session, or when the windows cannot
    be listed. An app the target policy refuses is left out.
    """
    return all_known()[0]


def all_known() -> "tuple[tuple[AppName, ...], tuple[AppName, ...]]":
    """BLOCKING. :func:`known`, and the apps that the target policy refuses, never to be told: a
    file manager can show those too."""
    state = enable_state.load_state()
    svc = service.get_shared_service()
    if not enable_state.is_enabled(state) or svc.session_refusal() is not None:
        return (), ()
    cfg = enable_state.load_policy_config(state)
    verify = svc.anchor_verifier()
    listed = [ref for ref in svc.list_apps() if ref.name]
    out: "tuple[list[AppName], list[AppName]]" = ([], [])
    for ref in listed:
        refused = policy.check_app(ref, cfg, verify_anchor=verify) is not None
        out[refused].append(AppName(ref.name, ref.bundle_id, running=True, pid=ref.pid))
    open_names = {ref.name.casefold() for ref in listed}  # one left out above is not named here
    for name, bundle_id in _installed(bool(cfg.allowed_apps or cfg.extra_denied_apps)):
        # By its id, and by its name alone as the start of an app that does not run is judged.
        refs = [AppRef(name, 0, one or name, window_title=name) for one in (bundle_id, "")]
        if name.casefold() in open_names:
            continue
        refused = any(policy.check_app(ref, cfg, verify_anchor=verify) for ref in refs)
        out[refused].append(AppName(name))
    return tuple(out[0]), tuple(out[1])


def _installed(ids: bool) -> "tuple[tuple[str, str], ...]":
    """The name of each installed app, and with *ids* its bundle id, which takes a file read each."""
    if not platform_compat.IS_MACOS:
        return ()
    from kiro_crew.computer_use import apps_macos, launch_macos

    return tuple(
        (app.name, apps_macos.bundle_identity_at(app.path)[0] if ids else "")
        for app in launch_macos.installed_apps()
    )


__all__ = ["all_known", "known"]

"""Which of an app's windows a call may list, pin to, or count.

An owner of :mod:`kiro_crew.computer_use.tools`: callers and tests import and patch
these names through that facade, which mirrors a patch into every module of the family
that holds the name (:mod:`kiro_crew._facade_mirror`). Owners never import the facade.

* :func:`_permitted_windows`: the windows ``computer_list_windows`` shows, each held to
  the target policy on its own title;
* :func:`_pinned_target`: an app narrowed to the window a ``window_id`` names, or the
  refusal to defer;
* :func:`_multi_window_note`: the "this app has N windows" note a snapshot carries.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Sequence

from kiro_crew.computer_use import policy
from kiro_crew.computer_use.tools_shape import _shape_windows
from kiro_crew.computer_use.types import (
    TOOL_LIST_WINDOWS,
    AppRef,
    ComputerUseError,
    PolicyConfig,
    WindowRef,
)
from kiro_crew.computer_use.window_pin import ERR_WINDOW_NOT_FOUND, MULTI_WINDOW_NOTE

if TYPE_CHECKING:
    from kiro_crew.computer_use import app_identity, service

logger = logging.getLogger("kiro_crew.computer_use.tools")


def _permitted_windows(
    windows: "Sequence[WindowRef]",
    target: AppRef,
    cfg: PolicyConfig,
    *,
    verify_anchor: "app_identity.AnchorVerifier | None",
) -> "tuple[WindowRef, ...]":
    """The windows of *target* in *windows* the target policy lets the model see.

    Each window is judged by its own identity (``WindowRef.app``, else *target*'s) and
    its own title, by the same ``policy.check_app``, with the same identity check, that
    ``computer_list_apps`` applies, so a window the operator denies is left out and an
    allowed-apps entry covers the windows it covers there.
    The multi-window note counts the same set, so it never counts a window the listing
    hides: a count that included a denied window would disclose that it exists and
    point the model at a list that contradicts it.
    """
    return tuple(
        win
        for win in windows
        if policy.check_app(
            replace(
                target if win.app is None else win.app,
                window_id=win.window_id,
                window_title=win.title,
            ),
            cfg,
            verify_anchor=verify_anchor,
        )
        is None
    )


def _pinned_target(
    svc: "service.ComputerUseService",
    app: AppRef,
    window_id: int,
    cfg: PolicyConfig,
    *,
    verify_anchor: "app_identity.AnchorVerifier | None",
) -> "tuple[AppRef, ComputerUseError | None]":
    """*app* narrowed to its window *window_id*, or *app* and the refusal to defer.

    A live window the target policy refuses gets the SAME refusal as an id that names
    no live window of the app, the one the driver gives. ``computer_list_windows``
    leaves such a window out, so a policy refusal naming it would tell a caller
    probing ids that the hidden window exists. Both refusals are deferred, and the
    call goes on to the target policy with *app*, so an app the policy refuses
    answers with its own refusal whichever id was named.

    A macOS process with a denied window answers with that window, unpinned (see
    ``apps_macos.resolve_window``). It becomes the target, so the target policy
    refuses the whole process.
    """
    try:
        pinned = svc.resolve_window(app, window_id)
    except ComputerUseError as exc:
        return app, exc
    if (
        pinned.pinned_window
        and policy.check_app(pinned, cfg, verify_anchor=verify_anchor) is not None
    ):
        return app, ComputerUseError(
            ERR_WINDOW_NOT_FOUND.format(window_id=window_id, app=app.name, tool=TOOL_LIST_WINDOWS)
        )
    return pinned, None


def _multi_window_note(
    svc: "service.ComputerUseService",
    walked: AppRef,
    cfg: PolicyConfig,
    *,
    verify_anchor: "app_identity.AnchorVerifier | None",
    session_key: str,
    agent: str,
    app: str,
) -> str:
    """The "this app has N windows" note for a snapshot, or ``""``.

    Without it a model has no reason to suspect a second window exists, so a small
    helper window in front of the main one would keep the main one out of reach. Advisory:
    a failed window-list read drops the note rather than failing a snapshot that
    already succeeded. Counts only the windows ``computer_list_windows`` would show:
    those :func:`_permitted_windows` keeps, after the same observation ceiling
    (:func:`_shape_windows`).
    """
    try:
        shown, _ = _shape_windows(
            _permitted_windows(
                svc.list_windows_noted(walked)[0], walked, cfg, verify_anchor=verify_anchor
            ),
            session_key=session_key,
            agent=agent,
            app=app,
        )
        count = len(shown)
    except Exception:
        logger.debug("window count for the multi-window note failed", exc_info=True)
        return ""
    if count <= 1:
        return ""
    # The app label comes from the desktop (a process name, a bundle id, or on
    # Windows a window title), and the note joins the reply after the tree's
    # redaction pass, so it is redacted here.
    return policy.redact_result(
        MULTI_WINDOW_NOTE.format(
            app=walked.bundle_id or walked.name,
            count=count,
            window_id=walked.window_id,
            tool=TOOL_LIST_WINDOWS,
        )
    )

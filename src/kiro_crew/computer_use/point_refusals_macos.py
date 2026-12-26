"""The refusals a macOS coordinate gesture gets before anything is posted.

:mod:`kiro_crew.computer_use.macos_driver` asks these from ``click`` and ``drag``, in
the order its comments give, and returns the first refusal with nothing sent:

* :func:`outside_target_window`: an ``app_post`` or ``sky_click`` point outside the
  live rect of the window the call names, or a rect that cannot be read, which
  :func:`modal_dialog` words for an app-modal dialog;
* :func:`window_moved`: that rect changed between the driver's first read and its
  last one;
* :func:`under_own_window`: an ``app_post`` point another window of the same app
  covers (``apps_macos.window_above_target``);
* :func:`point_not_owned`: the wording of a ``global`` gesture the real-pointer guard
  refused, built from the guard's own verdict (``apps_macos.point_verdict``).

Every read goes through :mod:`apps_macos`, whose window reads never raise. The first
three answer ``None`` when the gesture may go on, so the driver chains them with
``or``; :func:`point_not_owned` is asked only once the guard has refused, and always
answers its text. :func:`modal_dialog` is also the driver's
``window_bounds_refusal``, which ``service.check_point_frame`` asks before the driver
is called.
"""

from __future__ import annotations

from typing import Sequence

from kiro_crew.computer_use import apps_macos, floors
from kiro_crew.computer_use.types import ERR_POINT_NOT_OWNED, AppRef

# A point on an app-modal dialog. ``list_apps`` hands such a dialog over as its app's
# window, but it sits on the modal-panel layer, where no route reads a rect to aim a
# point at, so the model is sent to the element route. Another ``computer_get_state``
# would hand back the same dialog.
ERR_POINT_ON_MODAL_DIALOG = (
    "the '{app}' window computer_get_state read is a dialog the app is running modally, "
    "and no click or drag at a point reaches it, whatever the click_method. Nothing was "
    "sent; press the dialog's buttons and fill its fields by element_index"
)


# An app- or window-routed point outside the window the call names. The event would
# still reach the app, at a place no snapshot of that window shows: another of its
# windows, or nothing at all, while the result said the click was sent.
ERR_POINT_OUTSIDE_TARGET_WINDOW = (
    "the point ({x}, {y}) is outside the '{app}' window this call targets, so "
    "click_method '{method}' would deliver it to the app somewhere no snapshot shows. "
    "Nothing was sent; aim inside the window computer_get_state read"
)


def outside_target_window(
    app: AppRef,
    bounds: "tuple[float, float, float, float] | None",
    points: "Sequence[tuple[float, float]]",
    method: str,
) -> "str | None":
    """Refusal for an ``app_post`` or ``sky_click`` point outside *app*'s window, or ``None``.

    Both routes deliver to the target and never ask the window server what is drawn at
    the point, so ownership is not the question here: the window is. *bounds* is the
    live rect of the window the call names, read by window id and verified against the
    pid (``apps_macos.window_bounds``); unknown bounds refuse (fail closed), as a dialog
    when the window is one (:func:`modal_dialog`). Every point counts, so a drag whose
    path leaves the window is refused with nothing sent.
    """
    if bounds is None:
        return modal_dialog(app) or floors.ERR_POINT_UNCONFINED.format(app=app.name)
    for point in points:
        if not floors.point_in_bounds(bounds, point):
            return ERR_POINT_OUTSIDE_TARGET_WINDOW.format(
                x=int(point[0]), y=int(point[1]), app=app.name, method=method
            )
    return None


def modal_dialog(app: AppRef) -> "str | None":
    """Refusal for a point on *app*'s window when that window is an app-modal dialog.

    ``None`` for any other window, so the caller keeps its own refusal. Asked only once
    the window's rect could not be read: ``apps_macos.window_bounds`` reads a layer-0
    window alone, and the dialog sits on the modal-panel layer
    (``apps_macos.is_modal_dialog``).
    """
    if apps_macos.is_modal_dialog(app.window_id, app.pid):
        return ERR_POINT_ON_MODAL_DIALOG.format(app=app.name)
    return None


# An app-routed point that another window of the same app covers: the app hands a
# posted click to its own topmost window at the point, so a popup it opened over the
# window the call names (an address-bar dropdown, a popover) would take it.
ERR_POINT_UNDER_OWN_WINDOW = (
    "the point ({x}, {y}) was not sent to the '{app}' window this call targets with "
    "click_method '{method}': {reason}. The app gives a posted click to its topmost "
    "window at the point. Nothing was sent; close that window first, or address an "
    "element_index from computer_get_state"
)


def window_moved(
    app: AppRef,
    bounds: "tuple[float, float, float, float] | None",
    point: "tuple[float, float]",
) -> "str | None":
    """Refusal when *app*'s window rect differs from *bounds*, or ``None``.

    *bounds* is the rect read before the driver's toolkit read, right after the service
    checked the same rect against the snapshot. Read again by window id against the pid
    (``apps_macos.window_bounds``), any difference refuses as a window that moved since
    its snapshot (``floors.ERR_WINDOW_MOVED``), naming *point*, with nothing sent.
    """
    if apps_macos.window_bounds(app.window_id, app.pid) == bounds:
        return None
    return floors.ERR_WINDOW_MOVED.format(app=app.name, x=int(point[0]), y=int(point[1]))


def under_own_window(
    app: AppRef, points: "Sequence[tuple[float, float]]", method: str
) -> "str | None":
    """Refusal for an ``app_post`` point another window of the app covers, or ``None``.

    ``apps_macos.window_above_target`` reads the window list down to the window the
    call names, so the refusal names the window that would take the click.
    """
    verdict = apps_macos.window_above_target(app.pid, app.window_id, points)
    if verdict.granted:
        return None
    x, y = verdict.point if verdict.point is not None else points[0]
    return ERR_POINT_UNDER_OWN_WINDOW.format(
        x=int(x), y=int(y), app=app.name, method=method, reason=verdict.label
    )


def point_not_owned(
    app: AppRef, verdict: "apps_macos.PointVerdict", fallback: "tuple[float, float]"
) -> str:
    """Refusal text for a ``global`` gesture the real-pointer guard refused.

    Built from the verdict itself, so the text cannot drift from the decision:
    ``verdict.point`` is the point that was refused, and ``verdict.label`` is why (the
    window that decided the walk, what accessibility named there, a held button, a
    display corner, a fact that could not be read there), which lets the operator tell
    a covered point from a disagreement without reimplementing the guard from the tool
    result. *fallback* is the point named when the verdict names none (no points, or
    points the guard could not read), and an empty label collapses the ``{winner}``
    slot to nothing.
    """
    x, y = verdict.point if verdict.point is not None else fallback
    winner = f"; {verdict.label}" if verdict.label else ""
    return ERR_POINT_NOT_OWNED.format(app=app.name, x=int(x), y=int(y), winner=winner)


__all__ = [
    "ERR_POINT_ON_MODAL_DIALOG",
    "ERR_POINT_OUTSIDE_TARGET_WINDOW",
    "ERR_POINT_UNDER_OWN_WINDOW",
    "modal_dialog",
    "outside_target_window",
    "point_not_owned",
    "under_own_window",
    "window_moved",
]

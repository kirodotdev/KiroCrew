"""Bring a macOS app that runs to the front, for a person who asked to see it.

No tool call does this: it is for a run whose person said so (``structured.comes_forward``).
"""

from __future__ import annotations

from kiro_crew.computer_use import (
    apps_macos,
    effect,
    macos_ffi,
    structured,
    window_state_macos,
)
from kiro_crew.computer_use.types import AppRef, DriverResult


def bring_forward(app: AppRef) -> DriverResult:
    """The app's own ``AXFrontmost``, set as a click on its Dock icon has macOS do, once its
    window is out of the Dock. BLOCKING."""
    shown = not app.off_screen or window_state_macos.bring_out(app)
    with macos_ffi.ax_application(app.pid) as element:
        structured.gate()  # they can have stopped it while its window was looked for
        err, timed_out = macos_ffi.ax_set_true_bounded(element, apps_macos.AX_FRONTMOST)
    came = err == macos_ffi.AX_ERR_SUCCESS or (
        timed_out and apps_macos.reads_as_frontmost(app.pid) is True
    )
    if came and shown:
        text = f"'{app.name}' is in front now"
        return DriverResult(ok=True, text=text, app=app, took_focus=True)
    if came or timed_out:
        asked = f"'{app.name}' was asked to come to the front. "
        text = asked + effect.line(effect.TIMED_OUT)
        return DriverResult(ok=True, text=text, app=app, took_focus=None)
    return DriverResult(ok=False, text=f"'{app.name}' did not come to the front")

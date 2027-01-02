"""Every reply text of the macOS driver, and the results it builds from them.

What a press, a sent accessibility action and a coordinate click say, the caveat on a
Cmd shortcut sent to a background app, and the refusals for a failed focus and a failed
accessibility action. ``macos_driver`` is the import path: it imports every name here,
so ``macos_driver.<name>`` resolves to the same object. That is a plain re-export, safe
because no test patches through ``macos_driver`` a name this module reads, which
``test/test_computer_use_macos_driver_facade.py`` pins.
"""

from __future__ import annotations

from kiro_crew.computer_use import effect, macos_ffi
from kiro_crew.computer_use.types import (
    AX_PRESS_ACTION,
    ERR_ACTION_FAILED,
    TOOL_GET_STATE,
    AppRef,
    ClickRequest,
    DriverResult,
    ElementRec,
)

_REASON_UNSUPPORTED_TARGET = "element advertises no {action} action and none succeeded"
_REASON_AX_ERROR = "accessibility error {code}"
_REASON_NO_WINDOW_OPEN = (
    "'{app}' is running and has no window open, so there is nothing to read or to act on. "
    "computer_launch_app opens one in most apps; else ask the user to open the window"
)
#: Ends the answer to a launch of an app that is open and not in front.
LAUNCH_STAYED = (
    " It was not brought to the front. If the user asked to open it, to see it or to go back to "
    "it, run AXRaise on its window with computer_perform_action."
)
# Keyboard input whose addressed element could not be focused. ACTIONABLE on purpose
# (it names the fix) because the alternative — typing into whatever the app happened
# to have focused — is how a keystroke reaches a password field that
# ``policy.check_input_target`` already refused.
_REASON_FOCUS_FAILED = (
    "could not focus element {index} of '{app}' (accessibility error {code}), so the "
    "keystrokes were NOT sent — they would have gone to whatever that app currently "
    "has focused, which is not the target you named. Call computer_get_state again "
    "and address a focusable control, or click it first"
)


def _pressed_text(index: int, action: str) -> str:
    """Result prose that NAMES the winning action.

    The verb is included so a model that needed ``AXOpen`` on a Finder row learns
    that from the result instead of rediscovering the ladder on the next element of
    the same kind.
    """
    verb = "pressed" if action == AX_PRESS_ACTION else f"activated via {action}"
    return f"{verb} element {index}"


def _ancestor_pressed_text(index: int) -> str:
    """Result prose for the ancestor fallback — SAYS that it was the container.

    Not reported as a plain "pressed element N". The model has to know the press
    landed on the enclosing control rather than the node it addressed, because that
    is the difference between "my click worked" and "something near my click
    worked": if the observable outcome is wrong, this sentence is the only clue as
    to why, and without it the model would re-try an action that already succeeded
    on the wrong target.
    """
    return (
        f"element {index} could not be activated directly; pressed its enclosing "
        "control instead — verify the result is what you intended"
    )


def _sent_text(index: int, action: str) -> str:
    """Result prose for a ladder action that got no answer: what was SENT, and to what.

    Not :func:`_pressed_text`, which reports an action the app answered. The verb is
    named for the same reason, and the Effect line says what the missing answer means.
    """
    return f"sent {action} to element {index}"


def _ancestor_sent_text(index: int) -> str:
    """:func:`_sent_text` for the enclosing-control rung, which says it was the container."""
    return (
        f"element {index} could not be activated directly, so {AX_PRESS_ACTION} was sent "
        "to its enclosing control instead"
    )


def _timed_out_press(app: AppRef, text: str) -> DriverResult:
    """The ok result of a ladder action that ran out its messaging timeout.

    Ok rather than a refusal: the action was sent and may have landed, so an
    ``Error:`` would invite a second press. ``effect.TIMED_OUT`` carries that to the
    Effect line, and *text* says what was sent.
    """
    return DriverResult(ok=True, text=text, app=app, effect=effect.TIMED_OUT)


def _click_text(req: ClickRequest, app: AppRef) -> str:
    """Confirmation prose for a coordinate click, naming the method it used.

    The METHOD is in the text on purpose: a model that asked for ``auto`` needs to
    know which path actually ran, because that determines whether a follow-up
    should re-aim (an accessibility press landed on a control) or re-measure (a
    coordinate click landed on a pixel). It is also the string the operator sees in
    a transcript when the agent took their mouse.
    """
    point = req.point or (0.0, 0.0)
    times = "" if req.count == 1 else f" x{req.count}"
    return (
        f"{req.button} click{times} at ({point[0]:.0f}, {point[1]:.0f}) "
        f"in '{app.name}' ({req.method})"
    )


#: After an ``app_post`` click on an app that is not known to be in front.
_POSTED_BEHIND = (
    ". Some apps, Office pages among them, ignore this click while another app is in front. If "
    'nothing changed, click the same point with click_method "sky_click"'
)

#: After an ``auto`` click that found no control to press and went to the app as an event. It says
#: nothing of the last state: an app that did not answer in time was not looked at.
_POSTED_NO_CONTROL = (
    ". No single control to press was found at that point, so the click was sent to the app as an "
    "event, and many apps ignore one. If nothing changed, click the same point with click_method "
    '"sky_click"'
)

#: After an ``auto`` click that went on to its second step.
_SECOND_STEP = (
    ". Nothing at that point can be pressed as a control, so the click was made with sky_click"
)

#: Where a control is that changed since: no way to press it before it is read.
_POSTED_ANOTHER = (
    ". The control at that point is not as the last computer_get_state showed it: it appeared, "
    "moved or changed since. So the click was sent to the app as an event, and many apps ignore "
    "one. Call computer_get_state before you click there again"
)


def _background_shortcut_note(app: AppRef, frontmost: "bool | None") -> str:
    """Caveat for a Cmd shortcut posted to *app* while it is not frontmost.

    *frontmost* is the probe read before the post, so the caveat says it of that
    moment: the app can come to the front afterwards, which the same reply then says
    too. An app that cannot be read as frontmost (``apps_macos.is_frontmost`` answers
    ``None``) gets the caveat too, worded as a possibility: without it the reply would
    claim a key landed when it may have been ignored, and stating it as fact would
    contradict the possible focus take the same reply carries.
    """
    state = "may not have been" if frontmost is None else "was not"
    return (
        f", but '{app.name}' {state} the frontmost app when the shortcut was sent, and "
        "macOS may ignore a Cmd shortcut sent to a background app. Check the refreshed "
        "state before relying on it; if nothing changed, use computer_click, "
        "computer_set_value or computer_perform_action on an element instead, move with the "
        'arrow keys, `home` or `end`, or click the place with click_method "sky_click"'
    )


def _shortcut_text(app: AppRef, key: str, item: str) -> str:
    """What a menu shortcut sent into the window of a background app came to: it was sent."""
    return (
        f"sent {key}, the shortcut for \"{item}\", to the window of '{app.name}'. What it did there "
        f"is not checked: see the window with {TOOL_GET_STATE}, or the file for a save"
    )


def _focus_failed(app: AppRef, rec: ElementRec, err: int) -> DriverResult:
    """Refusal for keyboard input whose target could not be focused.

    Fail-CLOSED rather than best-effort. ``check_input_target`` validated the element
    the model ADDRESSED — ``ElementRec.secure`` is read from that element — so falling
    through to app-scoped ``post_text``/``post_key`` after a failed focus delivers the
    input to the app's EXISTING focus, which the policy layer never inspected and
    which can be the secure field it just refused. Some elements genuinely are not
    focusable and did accept typed input before this refusal; that legitimate case is
    the cost, and it is recoverable (click the control, then type) whereas a
    credential typed into the wrong field is not.
    """
    return DriverResult(
        ok=False,
        text=_REASON_FOCUS_FAILED.format(index=rec.index, app=app.bundle_id or app.name, code=err),
    )


#: After a press on a page of an app that never confirmed that its pages take one.
_DELIVERY_UNCONFIRMED = (
    ". Whether the page took it is not confirmed, because this app does not say whether its "
    "pages take presses. Check the result before you do anything else, and do not press again "
    "only because the window looks the same"
)
_REFUSAL_PAGE_TAKES_NO_PRESS = (
    "nothing was sent to element {index} of '{app}': the web page it is on does not offer a "
    "press on it, and a browser reports success for one it drops. Address the button, link or "
    'check box itself, or click it at its point with click_method "sky_click"'
)


_REFUSAL_PAGE_NEVER_DRAWN = (
    "nothing was sent to element {index} of '{app}': it is on a web page whose window is on "
    "another desktop, and the page takes a press by element only once it was on the user's "
    'screen. Click it at its point with click_method "sky_click", which works there, as '
    "typing and computer_set_value do"
)


def _page_never_drawn(app: AppRef, rec: ElementRec) -> DriverResult:
    """Refusal for a press on a Chromium page on another Space that drops it."""
    return DriverResult(
        ok=False,
        text=_REFUSAL_PAGE_NEVER_DRAWN.format(index=rec.index, app=app.bundle_id or app.name),
        unsupported=True,
    )


def _page_takes_no_press(app: AppRef, rec: ElementRec) -> DriverResult:
    """Refusal for a press on an element of a Chromium page that does not list one."""
    return DriverResult(
        ok=False,
        text=_REFUSAL_PAGE_TAKES_NO_PRESS.format(index=rec.index, app=app.bundle_id or app.name),
        unsupported=True,
    )


def _action_failed(app: AppRef, rec: ElementRec, action: str, err: int) -> DriverResult:
    """Refusal for an accessibility action that returned a non-zero code.

    The RAW AX code is included. ``-25205`` in a support thread is immediately
    diagnosable ("the element refused an action it advertised"); "the click
    failed" is not.
    """
    detail = (
        _REASON_UNSUPPORTED_TARGET.format(action=action)
        if err == macos_ffi.AX_ERR_ACTION_UNSUPPORTED
        else _REASON_AX_ERROR.format(code=err)
    )
    return DriverResult(
        ok=False,
        text=ERR_ACTION_FAILED.format(
            action=action,
            index=rec.index,
            app=app.bundle_id or app.name,
            detail=detail,
        ),
        unsupported=err
        in (macos_ffi.AX_ERR_ACTION_UNSUPPORTED, macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED),
    )

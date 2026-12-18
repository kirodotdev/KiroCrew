"""A disabled Windows control: the live read before a call, and the answer after one.

Two moments, two texts, because only one of them can say that nothing was sent:

* **Before the call** (:func:`before`). The control's live ``IsEnabled``
  (``windows_ffi.UIA_IsEnabledPropertyId``, read with ``prop_value_ex``, not the value the
  walk cached) is read on the element the call is about to go to, and an explicit False
  refuses with the shared disabled text (:mod:`disabled_target`), which says nothing was
  sent, as macOS does with ``AXEnabled``. The provider's own answer cannot carry that
  claim: a Windows host measured a WinForms ``RadioButton`` that answered
  ``SelectionItem.Select`` with ``UIA_E_ELEMENTNOTENABLED`` after it had checked itself,
  and refused WinForms calls that left the disabled control with keyboard focus. So the
  read goes first for every call that changes the control's state: each rung of the
  press ladder (``Invoke``, ``Toggle``, ``SelectionItem.Select``,
  ``LegacyIAccessible.DoDefaultAction``), ``ExpandCollapse.Expand`` and ``Collapse``,
  ``Value.SetValue`` and the first ``ScrollPattern.Scroll`` page, on the scroller that
  page goes to.

  It fails open, as on macOS: only a live, supported ``VT_BOOL`` False refuses. A read
  that fails or raises, the not-supported sentinel and any other type say nothing about
  the control, so the call is sent and the provider's answer below still applies. A
  control that turned enabled after the walk is sent the call, not refused. The one
  read that is not passed over is one that times out (``windows_ffi.UiaTimedOut``):
  the window is not answering, so it leaves to the caller's checks
  (``snapshot_windows._answering``), which refuse the call as not responding with
  nothing sent.

* **After the call** (:func:`refusal`). ``UIA_E_ELEMENTNOTENABLED`` (0x80040200) is the
  provider answering that the control is disabled. The call was sent, and some providers
  act on it anyway, so :data:`ERR_ANSWERED_DISABLED` says exactly that and sends the
  model to read the state again rather than claiming nothing happened. It is reached
  when the read above failed, or answered enabled for a control the provider then
  calls disabled.

This module is the one reader of that HRESULT. Each caller names the call, and both
texts name it. No pointer moves on any branch, and nothing here raises a window.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.computer_use import disabled_target, windows_ffi
from kiro_crew.computer_use.types import AppRef, DriverResult, ElementRec

logger = logging.getLogger(__name__)

#: The call reached the control and the control answered that it is disabled. Does not
#: claim nothing happened: a provider can act before it answers, so the state is read
#: again before anything is retried.
ERR_ANSWERED_DISABLED = (
    "{action} was sent to {target} of '{app}', and the control answered that it "
    "is disabled (0x80040200). Some apps act on such a call anyway, or move keyboard "
    "focus to the control, so call computer_get_state again to see what changed before "
    "you try again. If it shows (disabled), do the step that enables it first"
)


def reports_disabled(element: Any) -> bool:
    """Whether *element*'s live ``IsEnabled`` is an explicit False.

    ``prop_value_ex`` decodes a value only from an ``S_OK`` read, and only a ``VT_BOOL``
    decodes to a ``bool``, so ``False`` here is a supported, live False. Everything else,
    the read raising included, is not evidence that the control is disabled. The one
    exception it raises is ``windows_ffi.UiaTimedOut``, for a read that got no answer:
    the caller's checks refuse the call as not responding.
    """
    try:
        _hr, _vt, value = windows_ffi.prop_value_ex(element, windows_ffi.UIA_IsEnabledPropertyId)
    except windows_ffi.UiaTimedOut:
        raise
    except Exception:
        logger.debug("IsEnabled read raised; sending the call", exc_info=True)
        return False
    return value is False


def before(
    app: AppRef, rec: ElementRec, element: Any, action: str, *, target: "str | None" = None
) -> "DriverResult | None":
    """The shared disabled refusal when *element* reads disabled now, else ``None``.

    *element* is the live element *action* is about to be sent to, and *rec* the record
    the model addressed. The text names *rec*, or *target* when the element is another
    control: a scroll names the container it goes to, as its own result does.
    """
    if not reports_disabled(element):
        return None
    return disabled_target.refusal(app, rec, action, target=target)


def refusal(
    app: AppRef, rec: ElementRec, action: str, hr: int, *, target: "str | None" = None
) -> "DriverResult | None":
    """:data:`ERR_ANSWERED_DISABLED` for *action* on *rec* when *hr* is that answer.

    *hr* is the HRESULT the pattern call returned, and *action* names that call as the
    text shows it (``Invoke``, ``Value.SetValue``). *target* names
    the control the call went to when that is not *rec*, as for :func:`before`.
    ``None`` leaves every other HRESULT to the caller's own wording.
    """
    if hr != windows_ffi.UIA_E_ELEMENTNOTENABLED:
        return None
    return DriverResult(
        ok=False,
        text=ERR_ANSWERED_DISABLED.format(
            action=action, target=target or f"element {rec.index}", app=app.bundle_id or app.name
        ),
    )


__all__ = ["ERR_ANSWERED_DISABLED", "before", "refusal", "reports_disabled"]

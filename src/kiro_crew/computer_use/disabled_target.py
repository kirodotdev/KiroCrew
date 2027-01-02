"""The refusal for an action on a control that reports disabled right now.

A native driver reads the addressed control's enabled state on the live element,
right before an action that operates the control (a press, an increment), and
refuses when the control says it is disabled. The snapshot's ``(disabled)`` marker is
not enough: it was read when the tree was walked, and a control can turn disabled (or
enabled) before the action arrives. Acting anyway is worse than refusing, because the
accessibility API answers success for a press that a disabled control ignores, and
the model then reports a change that never happened. An action that does not operate
the control, such as scrolling it into view, is not refused.

This module owns only the wording, so every driver that makes the check refuses in
the same words. Each driver owns its own read, because "enabled" is an OS attribute
(``AXEnabled`` on macOS, the live ``IsEnabled`` on Windows, :mod:`disabled_windows`, the
states ENABLED and SENSITIVE on Linux, ``atspi_actions.refuse_disabled``).
Only an explicit false refuses: many elements carry no enabled attribute at all, and an
unreadable one is not evidence that the control is disabled. The text says nothing was
sent, so it is only for a refusal made before the action.

The rule follows the open-source cua-driver (Cua AI, Inc., MIT License), which reads
``AXEnabled`` right before it dispatches an action. No code is taken from it.
"""

from __future__ import annotations

from kiro_crew.computer_use.types import AppRef, DriverResult, ElementRec

#: Says that nothing was sent, so the model does not go looking for a change. The
#: stale-state sentence is there because the driver never brings a window forward on
#: its own, so a control that is disabled only while its app is in the background
#: needs the user.
ERR_TARGET_DISABLED = (
    "refusing {action} on {target} of '{app}': the control reports that it is "
    "disabled right now, so nothing was sent. Call computer_get_state again. If it still "
    "shows (disabled), do the step that enables it first. If it should be enabled, the "
    "app may report a stale state while it is in the background: ask the user to bring "
    "the app to the front."
)


def refusal(
    app: AppRef, rec: ElementRec, action: str, *, target: "str | None" = None
) -> DriverResult:
    """The failed result for *action* on *rec*, whose control reports disabled now.

    *target* names the control that reported it when that is not *rec* itself (the
    container a scroll goes to); by default the text names ``element <rec.index>``.
    """
    return DriverResult(
        ok=False,
        text=ERR_TARGET_DISABLED.format(
            action=action,
            target=target or f"element {rec.index}",
            app=app.bundle_id or app.name,
        ),
    )


__all__ = ["ERR_TARGET_DISABLED", "refusal"]

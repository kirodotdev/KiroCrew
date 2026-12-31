"""Whether a mutating action opened or closed a window of the app it acted on.

Every mutating action is followed by a walk of the window it acted on (``tools``).
Two outcomes of an action do not show in that walk:

* the action closed that window: an OK, Save or Cancel button in a dialog, or a close
  shortcut. The walk then finds nothing to read, and the reply could only say that the
  refresh failed;
* the action opened another window of the same app: a dialog, an inspector, a second
  document. The walk reads the old window, so the reply looks as if nothing happened.

:func:`compare` reads the app's top-level windows from before and after the action and
says both. The backend owns what "the app's windows" are
(``ComputerUseBackend.app_windows``): on Windows the windows of the same program, never
of the same pid, because one system host process fronts unrelated apps; on macOS the
windows of the pid. Both list windows on screen, front to back. On Windows a window that
was minimized or hidden is not listed, so it reads as gone and the words say so; on
macOS the window acted on is kept when it leaves the screen, so only a window that left
the app's ``AXWindows`` reads as closed.

A closed window is said in place of the refreshed tree, and the cached state of that
window is dropped. A new window is named in one line after the action's own text: it is
not read, a window the target policy refuses is left out, and its title is redacted
with the rest of that text. Backends that cannot list windows answer "unknown", and the
reply is unchanged.

A third outcome does not show in a walk either, since the walk reads only the window it
names: the window read is disabled behind a modal dialog of its own app (Save As, a
message box), so a click on it is refused until the dialog closes. :func:`blocker` asks
the backend for that dialog (``ComputerUseBackend.blocking_window``) and
:func:`blocked_line` names it, on ``computer_get_state`` and after an action, under the
same rules as a new window: it is not read, the target is not switched, and a dialog the
target policy refuses is not named.

:func:`held_notes` and :func:`with_named` are what ``tools._run`` calls, with the target
policy (``policy.check_app``) as the test of which windows a reply may name.

Platform-free.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Callable

from kiro_crew.computer_use import policy
from kiro_crew.computer_use.types import TOOL_GET_STATE, AppRef, PolicyConfig

if TYPE_CHECKING:
    from kiro_crew.computer_use.app_identity import AnchorVerifier
    from kiro_crew.computer_use.service import ComputerUseService

logger = logging.getLogger(__name__)

#: At most this many new windows are named; any more are counted.
MAX_NAMED = 3
#: A new window's title is clipped to this many characters.
TITLE_LIMIT = 120

#: Stands in for the refreshed tree when the window acted on left the screen.
WINDOW_CLOSED = (
    "not read. The window this acted on is no longer on screen: the action closed it, or "
    "minimized or hid it. The line above did happen, so call "
    + TOOL_GET_STATE
    + " to read what this app shows now before acting again."
)
NEW_WINDOW = "New window of this app: {title}, {where} the window acted on."
IN_FRONT = "in front of"
BEHIND = "behind"
UNTITLED = "an untitled window"
MORE_WINDOWS = "And {count} more new windows of this app."
#: Follows the lines above: the new windows were named, not read.
NOT_READ = "A new window is not read: the refreshed state below is the window acted on."
#: Said when the window read is disabled while a dialog of its app is open.
BLOCKED_BY = (
    "This window is disabled while its dialog {title} is open, and a click on it is refused "
    "until the dialog closes. The dialog is not in this tree: call "
    + TOOL_GET_STATE
    + " with its title as app to read it."
)


@dataclass(frozen=True)
class WindowChange:
    """What one action did to its app's windows: closed the target, opened others, or neither.

    ``opened`` holds each new window with whether it is in front of the window acted on.
    """

    closed: bool = False
    opened: "tuple[tuple[AppRef, bool], ...]" = ()


NO_CHANGE = WindowChange()


def read(
    svc: "ComputerUseService", app: AppRef, *, max_secs: "float | None" = None
) -> "tuple[AppRef, ...] | None":
    """*app*'s windows on screen, front to back, or ``None`` when they cannot be read, in
    *max_secs* when that is given.

    ``None`` for a window with no id, since nothing could then be compared. Never raises:
    the read after an action runs once the action has landed, and an exception there
    would turn an action that happened into an error the model retries.
    """
    if app.window_id <= 0:
        return None
    try:
        return svc.app_windows(app, max_secs=max_secs)
    except Exception:
        logger.warning("computer-use window list read failed", exc_info=True)
        return None


def compare(
    target: AppRef,
    before: "tuple[AppRef, ...] | None",
    after: "tuple[AppRef, ...] | None",
) -> WindowChange:
    """What the action did to *target*'s app, from the windows *before* and *after* it.

    Closed only when the window acted on was listed before and is not listed after.
    Opened: every window listed after whose id was not listed before, front to back,
    with whether it is in front of the window acted on. Nothing when either read is
    unknown or the window acted on was not listed before, because then a missing window
    says nothing about this action.
    """
    if before is None or after is None or target.window_id <= 0:
        return NO_CHANGE
    known = {ref.window_id for ref in before}
    if target.window_id not in known:
        return NO_CHANGE
    ids = [ref.window_id for ref in after]
    if target.window_id not in ids:
        return WindowChange(closed=True)
    at = ids.index(target.window_id)
    return WindowChange(
        opened=tuple((ref, i < at) for i, ref in enumerate(after) if ref.window_id not in known)
    )


def with_opened(detail: str, change: WindowChange, *, allowed: Callable[[AppRef], bool]) -> str:
    """*detail* followed by one line per new window *allowed* passes, or *detail* unchanged.

    *allowed* is the target policy on each new window, so a window the operator denied is
    not named at all, as ``computer_list_apps`` leaves it out.
    """
    shown = [(ref, front) for ref, front in change.opened if allowed(ref)]
    if not shown:
        return detail
    lines = [
        NEW_WINDOW.format(title=_title(ref), where=IN_FRONT if front else BEHIND)
        for ref, front in shown[:MAX_NAMED]
    ]
    if len(shown) > MAX_NAMED:
        lines.append(MORE_WINDOWS.format(count=len(shown) - MAX_NAMED))
    lines.append(NOT_READ)
    return "\n".join((detail, *lines))


def blocker(
    svc: "ComputerUseService", target: AppRef, *, allowed: Callable[[AppRef], bool]
) -> "AppRef | None":
    """The dialog holding *target*'s input that *allowed* passes, or ``None``.

    ``None`` too for a read that fails. Never raises, for the reason :func:`read` gives:
    after an action it runs once the action has landed.
    """
    try:
        ref = svc.blocking_window(target)
    except Exception:
        logger.warning("computer-use blocking window read failed", exc_info=True)
        return None
    if ref is None or ref.window_id == target.window_id or not allowed(ref):
        return None
    return ref


def blocked_line(ref: AppRef) -> str:
    """The line naming *ref* as the dialog that holds the window's input."""
    return BLOCKED_BY.format(title=_title(ref))


def with_blocker(detail: str, change: WindowChange, held: "AppRef | None") -> str:
    """*detail* followed by :func:`blocked_line` for *held*, unless *change* named it already.

    An action that opened the dialog has it named as a new window above, and saying it
    twice adds only tokens.
    """
    if held is None or any(ref.window_id == held.window_id for ref, _front in change.opened):
        return detail
    return "\n".join((detail, blocked_line(held)))


def held_notes(
    svc: "ComputerUseService",
    target: AppRef,
    cfg: PolicyConfig,
    verify_anchor: "AnchorVerifier | None",
) -> "tuple[str, ...]":
    """The ``computer_get_state`` note naming the dialog that holds *target*'s input, if any.

    Redacted here: a dialog title is desktop text, and the notes are appended unredacted.
    """
    held = blocker(svc, target, allowed=_allowed(cfg, verify_anchor))
    return () if held is None else (policy.redact_result(blocked_line(held)),)


def with_named(
    detail: str,
    change: WindowChange,
    svc: "ComputerUseService",
    target: AppRef,
    cfg: PolicyConfig,
    verify_anchor: "AnchorVerifier | None",
) -> str:
    """*detail* followed by the new windows *change* found and the dialog holding *target*.

    The caller redacts *detail* with these lines, so they are not redacted here.
    """
    allowed = _allowed(cfg, verify_anchor)
    if change.opened:
        change = _with_names(svc, target, change)
    detail = with_opened(detail, change, allowed=allowed)
    return with_blocker(detail, change, blocker(svc, target, allowed=allowed))


def _with_names(svc: "ComputerUseService", target: AppRef, change: WindowChange) -> WindowChange:
    """*change* with the name that ``computer_list_apps`` would give each new window, if any."""
    try:
        names = svc.window_names(target)
    except Exception:
        logger.warning("computer-use window names could not be read", exc_info=True)
        return change
    return replace(
        change,
        opened=tuple(
            (replace(ref, named=names.get(ref.window_id, "")), front)
            for ref, front in change.opened
        ),
    )


def _allowed(cfg: PolicyConfig, verify_anchor: "AnchorVerifier | None") -> Callable[[AppRef], bool]:
    """Whether the target policy lets a reply name a window.

    The policy test ``computer_list_apps`` applies to each row. Its other filter,
    ``gate.app_is_disclosable``, drops a row with no identity and is not a policy.
    """

    def allowed(ref: AppRef) -> bool:
        return policy.check_app(ref, cfg, verify_anchor=verify_anchor) is None

    return allowed


def _title(ref: AppRef) -> str:
    """The window's title in single quotes, clipped, or the untitled placeholder."""
    title = " ".join(ref.window_title.split())
    named = f' (app="{ref.named}")' if ref.named else ""
    if not title:
        return UNTITLED + named
    if len(title) > TITLE_LIMIT:
        title = title[: TITLE_LIMIT - 1] + "…"
    return f"'{title}'{named}"

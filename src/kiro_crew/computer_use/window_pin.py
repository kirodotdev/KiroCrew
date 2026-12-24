"""The constants a call pinned to one window (``window_id``) uses.

``computer_get_state`` and the action tools take an optional ``window_id`` from
``computer_list_windows``; the drivers, the service and the dispatcher answer such a
call with the notes and refusals here. Kept beside :mod:`.types`, which holds every
other constant, and like it dependency-free and platform-free.
"""

from __future__ import annotations

#: Upper bound of a ``window_id`` argument. A CoreGraphics window number is a
#: ``uint32``, and a top-level HWND is a 32-bit value even in a 64-bit process, so
#: both platforms' handles fit. The bound only keeps nonsense out of the driver:
#: what makes an id valid is that the driver finds it among the app's live windows.
MAX_WINDOW_ID = 0xFFFFFFFF
# The window an element belongs to. Read off the focused element to tell whether
# the app's caret is inside the window a pinned snapshot observes.
AX_WINDOW = "AXWindow"
# The application's focused (key) window, the one its keystrokes go to. Read right
# before keystrokes are posted to a pinned window.
AX_FOCUSED_WINDOW = "AXFocusedWindow"
#: The id of the window a snapshot walked. Printed on every snapshot so the model
#: can pass it back as ``window_id`` and keep acting on THIS window after the user
#: focuses another one of the same app.
WINDOW_ID_NOTE = "Window id: {window_id}."
#: Appended by the dispatcher when the app has more than one window, because a
#: model that does not know a second window exists has no reason to look for it —
#: a 66x20 helper window in front of the main one would then hide it for good.
MULTI_WINDOW_NOTE = (
    "'{app}' has {count} windows; this is window_id {window_id}. Call {tool} to see "
    "the others, and pass the same window_id to every action on this window."
)
#: The no-state refusal, sharpened for the case the window selector creates: the
#: session DID snapshot this app, but a different window of it than the one this
#: call resolved to. Naming the window the indices belong to is what keeps the model
#: from re-snapshotting the default window and acting on the wrong one.
ERR_OTHER_WINDOW_STATE = (
    "no state for this window of '{app}'. Your last {tool} of '{app}' was window_id "
    "{window_id}: pass window_id={window_id} to act on that window, or call {tool} again."
)
#: A ``window_id`` that names no live window of the resolved application — closed,
#: never existed, or (window ids are recycled) now owned by another process.
ERR_WINDOW_NOT_FOUND = (
    "window_id {window_id} is not an on-screen window of '{app}'. Call {tool} to see "
    "its windows."
)
#: A scroll on a pinned window whose element refused the accessibility scroll action.
#: The only fallback is a wheel event posted to the process at the element's centre,
#: which the app hands to whichever of its windows is under that point, so it is
#: refused rather than reported as a scroll of the window the caller named. A key such as pagedown reaches the window
#: only once it is the app's focused front window (``ERR_PINNED_KEYS_NOT_FRONT``), so
#: the advice raises the window first: the walk records the window itself as element
#: 0 with the actions it advertises, and macOS windows advertise ``AXRaise``.
ERR_PINNED_SCROLL_FALLBACK = (
    "element {index} refused the accessibility scroll action, and the wheel-event "
    "fallback cannot be confined to window_id {window_id} of '{app}': the app may "
    "deliver it to another of its windows. Scroll a different element of this window, "
    "or bring the window to the front with {action_tool} action 'AXRaise' on its "
    "window element (index 0 of its {tool} tree, when that line lists AXRaise) and "
    "then use {key_tool} (for example pagedown) on an element of it."
)
#: A keyboard verb on a pinned window that is not the app's focused front window.
#: Keystrokes are posted to the whole process, which hands them to its focused (key)
#: window, so they would land in a sibling (possibly one the operator denies) rather
#: than the named window.
ERR_PINNED_KEYS_NOT_FRONT = (
    "window_id {window_id} is not the focused front window of '{app}', and keystrokes "
    "go to the app's focused window, not to the one named. Use {set_value_tool} to "
    "write a field of this window, or bring it to the front with {action_tool} action "
    "'AXRaise' on its window element (index 0 of its {tool} tree, when that line lists "
    "AXRaise) and send the keystrokes again."
)

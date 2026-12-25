# Listing an app's windows

When the tree is not the window you meant (a tiny helper, a palette, the wrong
document), list the app's windows. `computer_get_state` walks the app's default
window; `computer_list_windows` shows the app's other on-screen windows too, with
each one's title and screen rect, front to back. On a Wayland desktop the order is
not the stacking order and there is no rect. Windows the target policy blocks are
left out, and the listing ends with a note that says so. A listing that could not
read every window adds a note that some may be missing:

```
computer_list_windows(app="Notes")
  -> - window_id 71 "Window" @ x=10,y=10 66x20
     - window_id 72 "All on My Mac" @ x=0,y=25 1200x800
```

The `window_id` only identifies a window in this listing; no tool accepts it as an
argument. On Windows, passing a listed window's title as `app` can reach that
window, but `app` is matched against application names and bundle ids first (exact,
then the `.exe` stem, then a substring) and against window titles only after that.
So a short title can land in a different application: `Window` reaches
`WindowsTerminal` before any window titled "Window". Among titles, `app` matches a
fragment, so a title contained in another window's title (`a.txt - Notepad` inside
`data.txt - Notepad`) or shared by two windows can reach the other window, and a
title longer than 200 characters is clipped in the listing. So before you act, check
both the `App=` line and the `Window:` line of the tree you get back; if either is
not the app and window you listed, do not act on that tree. On macOS,
`computer_get_state` still walks the default window, so tell the user which window
you need and that it is not the one you can reach. Call the listing when the window
you got is wrong, not before every snapshot.

# Choosing one of an app's windows

The trailer of every tree carries a `Window id: N.` line naming the window the tree
came from, and when the app has several windows the snapshot says so
(`'Notes' has 2 windows; this is window_id 71 …`). If the tree you got is not the
window you meant (a tiny helper, a palette, the wrong document), list them and pick.
`computer_list_windows` shows the app's on-screen windows with each one's title and
screen rect, front to back. On a Wayland desktop the order is not the stacking order
and there is no rect. Windows the target policy blocks are left out, and the listing
ends with a note that says so. A listing that could not read every window adds a
note that some may be missing:

```
computer_list_windows(app="Notes")
  -> - window_id 71 "Window" @ x=10,y=10 66x20
     - window_id 72 "All on My Mac" @ x=0,y=25 1200x800
computer_get_state(app="Notes", window_id=72, screenshot=True)
```

Then pass the **same `window_id` on every action** that uses those indices. An
action without it goes to the app's default window, and is refused with the
window_id to pass when your indices belong to another window. A `window_id` that is
closed or belongs to another process is refused, never swapped for a different
window. When the action itself closes the window you named (the OK button of a
dialog), the reply says the window this acted on is no longer on screen and carries
no refreshed tree: the action ran, so do not repeat it. Call `computer_list_windows`
to see what is left.

Prefer `window_id` to a title. On Windows, passing a listed window's title as `app`
can reach that window, but `app` is matched against application names and bundle
ids first (exact, then the `.exe` stem, then a substring) and against window titles
only after that. So a short title can land in a different application: `Window`
reaches `WindowsTerminal` before any window titled "Window". Among titles, `app`
matches a fragment, so a title contained in another window's title (`a.txt - Notepad`
inside `data.txt - Notepad`) or shared by two windows can reach the other window, and
a title longer than 200 characters is clipped in the listing. `window_id` names
exactly one window of the app you named, so it is how you reach one of several
same-titled windows. Whichever you pass, check both the `App=` line and the
`Window:` line of the tree you get back before you act; if either is not the app and
window you listed, do not act on that tree. Call the listing when the window you got
is wrong, not before every snapshot.

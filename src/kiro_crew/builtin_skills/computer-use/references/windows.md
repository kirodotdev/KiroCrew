# Listing an app's windows

When the tree is not the window you meant (a tiny helper, a palette, the wrong
document), list the app's windows. `computer_get_state` walks the app's default
window; `computer_list_windows` shows the app's other on-screen windows too, with
each one's title and screen rect, front to back. Windows the target policy blocks are
left out, and the listing ends with a note that says so. A listing that could not
read every window adds a note that some may be missing:

```
computer_list_windows(app="Notes")
  -> - window_id 71 "Window" @ x=10,y=10 66x20
     - window_id 72 "All on My Mac" @ x=0,y=25 1200x800
```

The `window_id` only identifies a window in this listing; no tool accepts it as an
argument. On macOS,
`computer_get_state` still walks the default window, so tell the user which window
you need and that it is not the one you can reach. Call the listing when the window
you got is wrong, not before every snapshot.

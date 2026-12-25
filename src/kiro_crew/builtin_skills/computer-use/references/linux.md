# Linux

Moved verbatim from the computer-use `SKILL.md` core ("Which driver runs").

- **Linux**: with the built-in Linux driver (the default) on X11, coordinate
  clicks are posted and unconfirmed, and key presses and text-field clicks take
  keyboard focus. While a menu is open, keys and `global` clicks are refused: pick
  the item by its `element_index`. An error that says selected text was removed
  means that text is gone from the field: read the field with `computer_get_state`
  before you retry.
- **Open-source driver on Linux**: X11 apps only, which on a Wayland desktop are
  the apps running under XWayland; native Wayland windows are not visible. Without
  a virtual input device, background key presses, scrolls and coordinate gestures
  are refused (element clicks, typing and value changes still work), and this
  driver has no foreground route to fall back on.
- **Built-in driver on a Wayland desktop**: windows are read through
  accessibility alone: native Wayland windows, and with `DISPLAY` set or on
  XWayland the apps running under XWayland too. Address every control by its
  `element_index`: `computer_click` presses it, `computer_type_text` and
  `computer_set_value` write into a text field, and `computer_scroll` and
  `computer_perform_action` act on it. A click on a text field takes keyboard
  focus, as on X11, and the result says so: relay it. Coordinate clicks, drags,
  middle clicks, right clicks on a control with no menu action, key presses and
  typing outside a text field are refused, and no screenshot is taken, with or
  without `screenshot: false` and with a password field in the window or not: the
  tree is complete, so do not snapshot again to get one. Element positions are
  measured from the window's corner, not the screen's. An XWayland app that
  publishes no accessibility tree (Tk, Java, Wine) is listed but cannot be used
  there: say so once rather than retrying.
- **An app started with `NO_AT_BRIDGE`**: with the built-in Linux driver, a window
  whose app publishes no tree and whose process was started with `NO_AT_BRIDGE`
  set is refused with a reason that names the switch, on X11 and on a Wayland
  desktop alike. Pass it on once; the app has to be closed and started again.
  `computer_launch_app` always starts an app without that switch.
- **A display or accessibility bus you start yourself**: with the built-in Linux
  driver, an X server, a Wayland compositor or an accessibility bus started from
  your own shell is never used; computer use keeps to the desktop the user's own
  session runs, and when the one it found is such a server, the refusal says no
  desktop display was used and why. Start apps there with `computer_launch_app`
  rather than starting a display server of your own, and do not retry a refusal
  that says so.
- **A Linux computer with no desktop session (the private desktop)**: on a gateway
  that runs with no screen attached, such as one reached over SSH or run as a
  service, the owner can start a private desktop in Settings > Computer Use. Only
  the owner turns it on or off; you never start it, and you never start a display
  server of your own in its place. While it is off, every call through the
  built-in driver answers that no screen is attached: tell the user once that they
  can start it in Settings > Computer Use (or install the programs it needs
  first), and do not retry. While it is on, every call drives apps on the private
  desktop and on no other display. Open apps there with `computer_launch_app`:
  they are placed in the four quarters of its screen, at most 12 at once, and a
  Flatpak or Snap app is refused, so open one installed from the system's own
  packages. Its apps run outside your sandbox, nobody watches its screen, and each
  start gives them an empty home folder, so an app keeps no settings between
  starts. When it stops, every app on it closes: call `computer_list_apps` before
  you assume a window is still there.

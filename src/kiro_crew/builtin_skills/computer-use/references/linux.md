# Linux

Moved verbatim from the computer-use `SKILL.md` core ("Which driver runs").

- **Linux**: X11, or apps running under XWayland on a Wayland desktop. Native
  Wayland windows are not visible. Without a virtual input device, background key
  presses, scrolls and coordinate gestures are refused (element clicks, typing and
  value changes still work), and there is no foreground route to fall back on.
  With the built-in Linux driver (`driver: native`, X11 only), coordinate clicks
  are posted and unconfirmed, and key presses and text-field clicks take keyboard
  focus. While a menu is open, keys and `global` clicks are refused: pick the item
  by its `element_index`.
  An error that says selected text was removed means that text is gone from the
  field: read the field with `computer_get_state` before you retry.

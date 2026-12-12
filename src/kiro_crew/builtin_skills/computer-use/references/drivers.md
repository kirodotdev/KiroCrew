# Which driver runs

Moved verbatim from the computer-use `SKILL.md` core.

- **Windows, own driver**: no per-process input, so a keystroke takes the user's
  keyboard focus; relay it. An `auto` left click at a point presses a control by
  element, as `click_method` describes, or is refused; check the control the result
  names. Only `global` moves their real cursor.
- **Open-source driver** (Linux, Windows; not offered on macOS yet): `sky_click`
  and `app_post` do not exist here; coordinate clicks and drags run in the
  background, and `global` is refused for both, because it would send the input to
  whatever window is on top at that point. A field whose password status cannot be proven
  is treated as a password field (`<secure>`): you cannot type into it.

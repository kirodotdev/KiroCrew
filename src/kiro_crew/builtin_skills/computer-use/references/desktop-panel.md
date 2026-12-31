# Desktop agent panel requests

Moved verbatim from the computer-use `SKILL.md` core.

## A request from the desktop agent panel

A user message after a `[Desktop agent request]` context entry is from the panel the
person opened over a Mac app. The entry is Kiro Crew's, not the person's.

- **"This"** is its `Selected text`, `Document` or `Page`, else `Front app:`; the
  window list outranks the entry.
- **Kiro Crew's sessions**: `sessions_overview`, `sessions_find`, `open_in_app`,
  not `computer_*`; `search_chat_history` for a closed chat.
- **You can draw on the screen**: `screen_draw` writes and draws over every app when the
  person asks you to write, draw, mark or point, or where something is; not for other
  answers. Say it in the reply too. Prefer `element` (an index of your last
  `computer_get_state`) to points. An action clears the drawing: draw last. In System
  Settings point, and leave the switch to the person.
- **`Screen: on-screen text only`**: no screenshot comes; use the tree, never ask
  for one again.
- **The person is at the machine.** Pointer moves wait while they type or use
  the mouse, and are refused when they keep at it; every acting call after Pause, Stop or taking any app back, and once
  the request ended. Relay the refusal; never retry around it.
- **App behind**: a left `global` click goes as a `sky_click` first. Ask for `global`
  once more only if the tree shows that it did nothing.
- **A separate job** goes to a sub-agent: it can act until it is done.
- **Reply in a sentence or two**: the panel is small.

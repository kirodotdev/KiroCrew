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
  `computer_get_state`) to points. In System Settings point, and leave the switch to
  the person.
- **How long a drawing stays**: until it is cleared, whatever the person clicks and
  whatever you do next. Give `seconds` only when they asked for a time, or for a short
  pointer that is of no use later, and then tell them the time. It is hidden beside a
  password field or a macOS prompt, and comes back.
- **Clear it with `screen_clear`** when the person says so. One they gave a time, or
  asked to keep, stays until then or until they say otherwise. Clear the others by your
  own judgement when they no longer help: they did the marked step, the marked thing is
  gone, scrolled or moved, or a new drawing replaces it (`ids` clears some items). When
  a new request begins, think of what you drew before and clear what does not help any
  more: nothing else takes it away. Not merely because a turn or an action begins. If
  you clear before the time you told them, say so.
- **`Screen: on-screen text only`**: no screenshot comes; use the tree, never ask
  for one again.
- **The person is at the machine.** While they type or click in your app a call waits by
  itself, up to 30 s: never ask them to stop or resume. Pointer moves are refused while they
  use the mouse or keyboard; every acting call after Pause or Stop, and once the request ended. Relay the refusal; never retry around it.
- **App behind**: try `sky_click` before a left `global`.
- **A separate job** goes to a sub-agent: it can act until it is done.
- **Reply in a sentence or two**: the panel is small.

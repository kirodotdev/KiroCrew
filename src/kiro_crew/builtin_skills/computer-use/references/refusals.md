# Reading the refusals correctly

Moved verbatim from the computer-use `SKILL.md` core.

| You see | What it means | What to do |
|---|---|---|
| a value ending in `…` | the text was cut at `text_limit`, not truncated by the app | re-snapshot with a larger `text_limit`; do NOT read the screenshot to recover it, and do not tell the user the content is missing |
| `[tree truncated at N nodes]` | the window has more controls than the budget | raise `max_tree_nodes`, or scroll to bring your target into range — the rest of the window is real, you just have not been shown it |
| `Screenshot suppressed: the accessibility tree was truncated …` | a cut-off walk cannot prove the window holds no password field, so no pixels were captured. Routine for a browser or an Electron app at the default budget | if you actually need the image, re-snapshot with a higher `max_tree_nodes` / `max_tree_depth`; otherwise work from the tree and do not re-request the screenshot |
| `no state for 'X'. Call computer_get_state first.` | you acted without a snapshot | snapshot, then act |
| `state for 'X' is 214s old. Call computer_get_state again.` | the snapshot expired (90s) | snapshot again |
| `no state for this window of 'X'. Your last computer_get_state of 'X' was window_id N …` | your indices belong to window N, and this call resolved to the default window | repeat the action with `window_id=N` |
| `window_id N is not an on-screen window of 'X'.` | that window closed, or the id is not one of this app's | call `computer_list_windows` and pick a live one |
| `(x, y) is not on window_id N of 'X': another window of the same app is on top there …` | a coordinate gesture on a pinned window, at a point another window of the app covers or outside that window | use an `element_index`, or snapshot the window that is in front |
| `element N refused the accessibility scroll action, and the wheel-event fallback cannot be confined to window_id N …` | the only fallback would post a wheel event the app may deliver to another of its windows | scroll a different element, press a key such as pagedown on an element of this window, or drop `window_id` when this is the app's front window |
| `window_id N is not the front window of 'X', and keystrokes go to the app's front window …` | keystrokes reach only the front window, not the one you named | use `computer_set_value` on a field of this window, or bring the window to the front and snapshot again |
| `element_index 7 changed since the last computer_get_state (was 'AXButton "Save"', now 'AXButton "Delete"')` | the UI moved under you — this refusal is what stopped you clicking the wrong thing | snapshot again and re-locate the element by its label, not its old number |
| `'…' is a blocked target for computer use (…)` | Kiro Crew's own dashboard is permanently refused — driving it would let you change your own security settings | do the task another way; tell the user why |
| `refusing to type this text into 'X': …` | the text looked like a sensitive command or credential | do not rephrase to get around it; explain and stop |
| `refusing to send input to a secure (password) field …` | the target is a password field | ask the user to type it themselves |
| `computer use is disabled …` | the primary switch is off | tell the user to enable it in Settings → Computer Use; do not retry |
| `computer use is not supported on this platform (…)` | no usable driver here: not installed, a session with no desktop (Windows Session 0, Wayland with no XWayland), or an OS with no driver | say so once; installing the driver is the user's step in Settings |
| `this desktop cannot deliver the … in the background (…)` | the background route is unavailable for this action here | for a coordinate click, address the control by `element_index`; a drag, key press or scroll has no other route on this driver, so report it |
| `click_method 'global' is refused on the open-source driver …` | `global` would send the click or drag to a point on the screen, where a window kept on top (Kiro Crew's own included) could take it | for a click, use an `element_index` or leave `click_method` at its default; for a drag, leave `click_method` at its default. Do not retry `global` |
| `… could not confirm its effect; re-read the state …` | the action was sent but not confirmed | read the refreshed tree for the change before repeating |
| `the open-source driver … restarted; whether the action happened is unknown` | the driver stopped mid-action and was restarted | call `computer_get_state` and check before acting again; never assume it did or did not happen |
| `click_method 'app_post' is macOS-only …` / `'sky_click' is macOS-only …` | a macOS-only click method on Windows | use an `element_index` (no pointer moves), or name `click_method: "global"` to accept the cursor move |
| `click_method 'sky_click' supports only the left mouse button (…)` | `sky_click` is a left-button-only recipe | use `left`, or switch to `app_post` for a right/middle click — the refusal names it |
| `click_method 'auto' with coordinates cannot be served on Windows` | `auto` + x/y, where the only coordinate route moves the real cursor | pass an `element_index`, or name `global` explicitly — `auto` never takes the pointer on its own |
| `element N … advertises no action this platform can perform` | the element implements no invoke / toggle / select / legacy default action | try its parent or a child from `computer_get_state` |
| `dragging on Windows moves the operator's real cursor …` | a drag with the default `click_method` (the macOS app-scoped route) | pass `click_method: "global"` explicitly — Windows has no pointer-free drag, so the opt-in is the whole point. There is no element form of a drag |
| `a right-button click cannot be delivered to element N …` | a non-left button on the element path, where UIA has no context-menu pattern | name `click_method: "global"` with coordinates, or address the menu command directly if `computer_get_state` already lists it |
| `moving the real mouse pointer is switched off for this caller` | you asked for `click_method: "global"` on a leg that refuses it | use an element index — it moves no pointer on either platform. (`app_post` also avoids the pointer, but only on macOS; it is refused on Windows) |
| `sent cmd+..., but 'X' is not the frontmost app and macOS may ignore ...` | the Cmd shortcut was sent, but macOS often drops a Cmd shortcut sent to a background app | read the refreshed tree: if nothing changed, the key was ignored, so do the same thing through an element (`computer_click` a menu or toolbar control, `computer_set_value`, `computer_perform_action`), or ask the user to bring the app to the front. Do not retry the key |
| `give either element_index or both x and y, not both forms` | you supplied two different targets in one call | pick one — the element index if the outline has the control |
| `no installed application matches 'X'` | `computer_launch_app` resolves names against the OS's own list of installed apps | try the name as it appears in the Start menu / Applications folder. Do NOT retry with a path — a path is never accepted |
| `'X' already has a window on screen` | the app you asked to launch is already running | call `computer_get_state` on it; launching again would open a second copy |
| `launched X, but no window appeared within 30s` | this is a SUCCESS — the process started and may still be loading | call `computer_list_apps` to check. Do **not** launch it again |
| `'X' matches N installed applications` | an ambiguous name | name one exactly; launching the wrong app is not undoable |
| `unknown drag path 'X'` | a `path` value that is neither `straight` nor `curved` | use one of those — the value is refused rather than straightened, because a straightened stroke is a wrong drawing |

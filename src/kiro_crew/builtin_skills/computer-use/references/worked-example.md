# Worked example

Moved verbatim from the computer-use `SKILL.md` core.

## Worked example

> "Rename the top file in my Documents Finder window to notes-2026.md"

```
computer_get_state(app="Finder", screenshot=True)    # screenshot=True opens the live view
  → 0 window "Documents"
      12 row "draft.md"
      ...
computer_click(app="Finder", element_index=12)       # select the row
computer_press_key(app="Finder", element_index=12, key="return")   # rename shortcut
computer_get_state(app="Finder", screenshot=True)     # rename mode = a visible change
  → 13 textfield "draft.md"
computer_set_value(app="Finder", element_index=13, value="notes-2026.md")
computer_press_key(app="Finder", element_index=13, key="return")   # commit
computer_get_state(app="Finder", screenshot=True)     # show the user the renamed file
```

Two things to copy from this:

- **Take the new index from the refreshed tree after the keypress**: entering rename
  mode changed the tree, so the old index for the row is no longer the index of the
  field. Never carry an index across a UI change. The `computer_get_state` call is
  there for the screenshot (a visible change), not to re-read indices.
- **Three screenshots, not seven.** One to open the live view, one when the row turned
  into a field, one to show the result. The `click`, `set_value` and the first
  `press_key` produced no separate frame — they are steps toward one visible change,
  and their refreshed trees already told me what I needed.

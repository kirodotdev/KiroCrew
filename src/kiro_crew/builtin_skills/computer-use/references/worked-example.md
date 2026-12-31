# Worked example

Moved verbatim from the computer-use `SKILL.md` core.

## Worked example

> "Rename the top file in my Documents Finder window to notes-2026.md"

```
computer_get_state(app="Finder")
  → 0 window "Documents"
      12 row "draft.md"
      ...
computer_click(app="Finder", element_index=12)       # select the row
computer_press_key(app="Finder", element_index=12, key="return")   # rename shortcut
  → 13 textfield "draft.md"
computer_set_value(app="Finder", element_index=13, value="notes-2026.md")
computer_press_key(app="Finder", element_index=13, key="return")   # commit
  → 12 row "notes-2026.md"
```

What to copy from this: one read, then every index from the tree the last action
returned. Entering rename mode changed the tree, so the field has an index of its own, and
the last reply already shows the renamed file. No screenshot was needed to see that.

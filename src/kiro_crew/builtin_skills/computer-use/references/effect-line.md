# What the Effect line means

Moved verbatim from the computer-use `SKILL.md` core.

The `Effect:` line comes after the action's own line and its notes and before
`Refreshed state:`. A line naming a window the action opened, or the dialog holding
its window, comes after the Effect line.

| Line | What to do |
|---|---|
| `Effect: confirmed (read back from the element).` | The element holds what you wrote, or a scroll moved its scroll position. Move on. |
| `Effect: no change seen (the element reads back as before).` | The action did not change the element. Do not repeat the same call. After a scroll, the area is already at that end (the result names it) or the app ignored the scroll, so look for the target in the tree or scroll the other way; after anything else, read the tree and go down the ladder. |
| `Effect: the window changed: …` | What is different from the state you had before the action: a switch that is on now, a menu that opened or closed, a text that reads otherwise, a caret that moved. It is what the window shows, not proof that your action did it, so check that it is what you wanted. Then move on. |
| `Effect: no change seen in this window…: the action did nothing yet, or something that does not show here.` | The window reads as before, on macOS also a moment after a click, an action or a key. In brackets stands what a switch still is. It can have worked where this window does not show it (a form that was sent, a sound, a file, another app), or come a moment later, as the first click in a browser that has just started can on Windows. Do not repeat it at once: read the window again, or go down the ladder. |
| `Effect: could not confirm (no readback for this action); …` | Nothing was read back and the window could not be compared. Read the tree for the change. |
| `Effect: could not confirm (the value cannot be read back); …` | The read failed, showed neither the old value nor the one written, or a scroll area reports no position. Read the tree for the change. |
| `Effect: could not confirm (web content echoes writes); …` | A web page shows whatever was written, whether or not it took it. If the page did not react (no new results, a button still disabled), click the field with `computer_click` and enter the text with `computer_type_text`. |
| `Effect: could not confirm (the document edit is not registered); …` | The text is in the document, but the app may not save or undo it. To edit a document, click into it and use `computer_type_text`. A box in the toolbar or Excel's name box can drop a set value on `return` too: type into it. Typing adds at the caret, so select the old text first if yours replaces it. |
| `Effect: could not confirm (the app did not answer in time; the action may have landed); …` | The action was sent, but the app did not answer before its time ran out, so it may have happened. Read the refreshed tree for the change before you repeat it. If the refreshed state is unavailable, wait a few seconds, then call `computer_get_state`. On macOS a click that opens an alert or a menu can read this way: it is not a failure, so look for what it opened instead of clicking again. |

A `computer_set_value` that the element proves did not apply is refused instead: the
field still holds its old value, so nothing changed. Click the field, then use
`computer_type_text`. On Windows that is also said of a drop-down list that keeps its
choice, as one in a web page does: open it with the action `expand`, then press the choice.

On macOS `computer_type_text` can add that nothing there changed, or that the whole text
could not be read back. Look first whether the text is there, in a screenshot if you can.
Only if it is not, put the insertion point there and type again: in an app that is not in
front, a slide or a sheet (PowerPoint, Excel) takes only a `click_method: "sky_click"` click.
In Excel, once you typed a cell name into the name box and pressed `return`, read the name
box before you type the value: it names the cell the value will go to.

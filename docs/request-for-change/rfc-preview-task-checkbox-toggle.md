---
title: Preview task checkboxes — click a GFM task-list checkbox in the file viewer to toggle and save it
summary: "Nothing built; it changes no code. Answers [#46962](https://github.com/kirodotdev/KiroCrew/issues/46962) and proposes that a click on a task checkbox in the file viewer's Preview flips that line and saves it when the file has no other unsaved edits, and only joins the edits when it has some; chat, artifacts, diff, read-only and partial views stay unchanged."
status: draft
author: KobayashiKosuke
created: 2026-12-04
last-audited: 2026-12-04
audited-at: 430165e386
doc-pr: null
implementation-prs: []
tracking-issues: [46962]
supersedes: []
superseded-by: []
---

# RFC: Preview task checkboxes — click to toggle and save in the file viewer

Status: draft. Nothing is on main. Answers [#46962](https://github.com/kirodotdev/KiroCrew/issues/46962) (`tier:T3`, parked); acceptance requested from a maintainer. The contributor has a working local build of this design; it is not pushed or opened as a pull request. Verified at `430165e386`.

A Markdown file opened in the file viewer renders `- [ ]` / `- [x]` items as
checkboxes, but they are always disabled. To tick one, the user switches to
Edit, finds the line, changes one character, saves, and switches back. This
RFC proposes making those checkboxes clickable in Preview, in the file viewer
only, with the click written to the file through the existing save path.

## Summary

In `MarkdownPanel`'s Preview, a click on a task-list checkbox flips that item's
`[ ]` / `[x]` in the source text. If the file has no other unsaved edits, the
panel saves the new text at once through the host's existing `onSave`. If the
file already has unsaved edits, the toggle joins them as one more edit and
does not save. Every other place that renders Markdown (chat, artifact pages,
read-only diff views, partial copies) keeps today's disabled checkbox.

## Motivation

- Task lists are a common shape for the files agents and users keep in a
  workspace (TODO.md, tasks.md, plans). Ticking one item today costs a mode
  switch, a search, an edit and a save.
- GitHub, VS Code's Markdown preview (with extensions), Obsidian and similar
  tools let the user tick a rendered checkbox. Users expect it.
- Preview already knows each block's source line: `MarkdownRenderer` passes
  `sourcePos` and `MdBlockStartCtx` for inline comments
  (`MarkdownBlock` in `components/MarkdownRenderer.tsx`, the context in
  `components/markdown/contexts.ts`). The feature needs no new parser.

### The decision this records

Today Preview never writes the file. Every save goes through `MarkdownPanel`'s
`handleSave`, which the Save button, Cmd+S and Snapshot call
after the user edits. This change makes Preview write the file too: one
click both edits and saves. That changes what Preview is, so it needs this
record.

## Goals

1. A click on a task checkbox in the file viewer's Preview toggles that item
   in the file and leaves the file saved, when it was saved before the click.
2. A click never saves edits the user has not chosen to save.
3. No flash of the unsaved-changes bar on a direct save, including rapid
   clicks.
4. Rapid clicks on several items all land, in order, and the disk ends equal
   to the screen.
5. Line endings and every other byte of the file stay as they were.

## Non-goals

- Clickable checkboxes in chat messages, artifact pages, or any Markdown that
  is not a file open in `MarkdownPanel`.
- Toggling in a read-only view (`readOnly`, the worktree diff view), in diff
  mode, or in a partial copy (`partial`).
- A new undo stack for toggles. (See Open questions.)
- Any backend or API change.

## Design

### Where it is enabled

`MarkdownPanel` computes
`enabled = isMarkdown && !readOnly && !diffMode && !partial` and passes an
`onToggleTask(line)` callback to `ContentRenderer`, which provides it through
a new context, `MdTaskToggleCtx`, around the Preview's `MarkdownRenderer`
(rendered with `sourcePos` in `ContentRenderer`). When the callback is null, or outside that
provider, the checkbox renders exactly as today.

The two hosts that mount `MarkdownPanel` for files are
`FileTabBody` (`pages/chat/SidePanelTabBodies.tsx`) and `FilePopoutFrame`
(`pages/FilePopoutFrame.tsx`).
Both already pass `onSave` and `savedBaseline`. `ArtifactPanel` does not mount
`MarkdownPanel`, so artifact pages are untouched.

### Finding the source line

The `li` renderer (`components/markdown/elements.tsx`) already detects
`task-list-item`. For a task item it now provides the item's source line,
`MdBlockStartCtx + node.position.start.line - 1`, through `MdTaskLineCtx`.
The `input` override reads that line and, when `MdTaskToggleCtx` holds a
callback, renders the checkbox enabled with an `onChange` that calls it.

`toggleTaskLine(source, line)` (new, `components/useMarkdownPanelTaskToggle.ts`)
splits the text keeping each line ending (LF, CRLF or CR), checks the line
against a task-marker pattern (list bullet or number, optional blockquote
`>`, then `[ ]` / `[x]` / `[X]`), flips the one character and joins the text
back. If the line holds no marker, it returns null and nothing happens.

### Saving

- **Clean file.** The panel replaces its text with the toggled text and saves
  it through a new `saveText(text)` helper. `handleSave` becomes
  `saveText(content)`, so the button, Cmd+S and the toggle share one code
  path. The text never passes through the dirty
  state, so the unsaved bar does not appear.
- **In-flight marker.** Hosts that pass `savedBaseline` derive `dirty` from
  `content !== savedBaseline` (the `savedBaseline` effect in `MarkdownPanel`).
  Between the
  replace and the host's baseline update, that check would flash the bar. The
  panel keeps the text being saved in `savingTaskRef` and treats
  `content === savingTaskRef.current` as clean. On success the baseline
  catches up and the marker clears. On failure the marker clears, the file is
  marked dirty, and the existing save-error notice shows.
- **Ordered saves.** Saves run one after another through a promise chain. A
  ref holds the newest text, so a second click before the first save returns
  toggles on top of the first, not on the stale `content`.
- **Dirty file.** When `dirtyRef.current` is true, the toggle calls the normal
  edit handler only. The user's existing Save, Discard and close guard then
  apply to all edits together.

## Migration plan

One phase.

- **Phase 1: file viewer toggle.** Land the context, renderer, hook and panel
  wiring with unit tests for `toggleTaskLine` (bullets, numbers, nested and
  quoted items, CRLF, non-task lines) and panel tests for clean save, dirty
  join, failed save, and rapid clicks.
  Exit criteria: the tests pass; on a running Crew, eight rapid clicks on a
  clean file leave the unsaved bar at zero height throughout and the file on
  disk equal to the screen; a toggle on a dirty file does not write to disk.

No flag. The behavior is limited to a surface where the user can already edit
and save the same file with two more clicks.

## Backward compatibility

Files are written in the same format: one character changes, line endings are
kept. Chat, artifact and read-only rendering are unchanged. Hosts need no
change. No stored state or API changes.

## Security considerations

- The sanitizer already allows `input` only as a GFM task checkbox and resets
  its properties to `type`, `checked` and `disabled: true`
  (`rehypeSanitize` in `components/markdown/sanitize.ts`). This RFC does not change the sanitizer.
  The checkbox is enabled later, in the React renderer, only inside the file
  viewer's provider. Markdown from chat or agents cannot reach that provider.
- The write goes through the host's existing `onSave`, with the same
  authorization and path handling as the Save button. No new endpoint.
- The edit is a fixed one-character change at a line the renderer derives
  from the parsed tree. A crafted file can at most cause a toggle on a line
  the user clicked; a line with no task marker is left alone.

## Alternatives considered

1. **Toggle only, never auto-save.** Simpler, but every click shows the
   unsaved bar and needs a save, which is most of today's cost.
2. **Toggle in Edit mode only** (a shortcut on the current line). Keeps Preview
   read-only, but does not answer the request, which is about Preview.
3. **Always save, even with other unsaved edits.** One click would silently
   save edits the user had not chosen to keep. Rejected by Goal 2.
4. **Enable checkboxes in the sanitizer.** Would make every Markdown surface
   interactive, including chat. Rejected; the gate belongs in the file
   viewer's renderer context.

## Open questions

1. **Undo.** A direct save has no undo except clicking again. Is that enough,
   or should a toggle be undoable with Cmd+Z in Preview?
2. **External changes.** If the file changed on disk and the panel has not
   caught up, a direct save overwrites it with the panel's text plus the
   toggle, as the Save button would. Should the toggle instead re-read and
   refuse when the disk differs?
3. **Live-watched files.** When an agent is writing the file (`liveWatch`),
   should toggles be disabled?
4. **Accessibility.** The fork build enables the native checkbox and adds no
   label of its own. Should it get an accessible name from the item's text, a
   visible focus ring, or a tooltip ("Click to toggle and save")?

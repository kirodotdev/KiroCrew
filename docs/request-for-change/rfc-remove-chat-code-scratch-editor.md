---
title: Remove the pencil and scratch editor from chat code blocks
status: in-progress
author: amadsalmon, with Kiro Crew
created: 2026-11-30
last-audited: 2026-12-02
audited-at: 51ff75c81b
doc-pr: 44906
implementation-prs: [44702]
tracking-issues: [44643]
supersedes: []
superseded-by: []
---

# RFC: Remove the pencil and scratch editor from chat code blocks

**Status:** in-progress. A maintainer's approval of this document's pull request is
the design sign-off [#44643](https://github.com/kirodotdev/KiroCrew/issues/44643)
(`tier:T3`) waits for. The removal is built in
[#44702](https://github.com/kirodotdev/KiroCrew/pull/44702), which is open; nothing
of it is on main. It removes a user-facing control, so the First Principles lane
needs this decision on the base branch before #44702 lands. Every symbol below was
read at `51ff75c81b`.

## Summary

Chat code blocks lose the pencil and the scratch editor it opens. Every block keeps
Copy, shell blocks keep Run in terminal, and a `run-yourself` fence still draws as
`RunYourselfCard`. Nothing else about a code block changes.

## Motivation

### Current state

- Every code block that `MarkdownRenderer` draws without `readOnlyCode` or
  `ReadOnlyCodeCtx` is an `EditableCodeBlock`
  (`BlockRenderer` in `website/src/components/MarkdownRenderer.tsx`). That covers agent replies,
  artifact pages and the Raw view of a markdown card (`MarkdownContentCard`).
- Its header carries a pencil, and a block taller than `TALL_CODE_BLOCK_PX` (480px, in
  `website/src/components/CodeBlock.tsx`) shows it again in its bottom row
  (`footerActions = editBtn` in `website/src/components/EditableCodeBlock.tsx`).
- The pencil swaps the block for a `PierreEditor` over a local copy. The header then holds X and Copy only, so Run in
  terminal is gone while the editor is open. Once closed, the block's Run in terminal
  runs the original `code`, never the edit.
- The only notice is an 11px grey line, `monacoCodeBlock.not_saved_hint`: "Not saved
  back to the chat. Closing discards edits." X discards
  the edit without asking.
- Code in your own message is already Copy only:
  [#44647](https://github.com/kirodotdev/KiroCrew/pull/44647) wraps
  `renderUserContent` (`website/src/pages/chat/ChatPageMessageContent.tsx`) in
  `ReadOnlyCodeCtx`.

### Problems

A pencil promises an edit. This one opens an editor with no Save and no Run, and it
cannot send the change to the agent. Copy is its only exit, and Copy is already on
the block. [#13735](https://github.com/kirodotdev/KiroCrew/pull/13735) describes
the editor as a place to "tweak, then Copy or Run", but only Copy is wired to it.
Someone who tries it loses the edit and stops trusting the buttons around it.

## Goals

- No chat code block shows a control that suggests an edit it cannot keep.
- Copy, Run in terminal and `RunYourselfCard` behave exactly as today.

## Non-goals

- Editing code in your own message. That is
  [RFC #44691](https://github.com/kirodotdev/KiroCrew/pull/44691)
  (`rfc-edit-code-in-own-message.md`), built in
  [#44709](https://github.com/kirodotdev/KiroCrew/pull/44709), where the edit is
  resent through Edit & resend.
- The repeated bottom row on tall blocks
  ([#44644](https://github.com/kirodotdev/KiroCrew/issues/44644)). After this change
  that row holds Copy only; whether it stays is decided there.
- `PierreEditor` itself, which the file editor keeps using.

## Design

`EditableCodeBlock` goes, along with its editing state and the pencil. What it adds
to `CodeBlock` besides the editor is Run in terminal on a completed shell fence and
the `RunYourselfCard` dispatch, so that part moves unchanged into a smaller
component. The Raw view of a markdown card draws a plain `CodeBlock`.

| Control | Before | After |
|---|---|---|
| Pencil in the header | every editable block | gone |
| Pencil in a tall block's bottom row | every editable block | gone |
| Copy | header, and bottom row when tall | the same |
| Run in terminal | header of a completed shell block | the same |
| `RunYourselfCard` | assistant transcript | the same |

## Migration plan

One phase, built in #44702. Exit criteria:

- No chat code block renders a button labelled `Edit code block`, in the header or
  the bottom row.
- A completed shell block still shows Run in terminal in its header, and a tall
  block's bottom row shows Copy and nothing else.
- `EditableCodeBlock.tsx` and its three strings are gone, and `i18n:check` passes.

## Backward compatibility

The editor kept its edits in component state only, so no stored data, API or setting
reads it. Three i18n keys leave every locale: `monacoCodeBlock.edit_code_block`,
`close_editor` and `not_saved_hint`. `copy` and `copied` stay, because
`RunYourselfCard` uses them. A `git revert` of #44702 brings the editor back.

## Security considerations

None new. Removing the editor also removes the case `readOnlyCode` guards against on
approval cards, where someone could edit a command and then approve the original
(the `readOnlyCode` comment in `BlockRenderer`).

## Alternatives considered

- **Keep the editor and make the warning louder.** The pencil would still promise
  something it cannot do.
- **Wire Run in terminal to the edited code.** That gives shell blocks a second exit
  and leaves every other block with an editor whose only exit is Copy.
- **Replace the pencil with "Edit in composer".** The block would drop into the
  message box as a draft, so the edit reaches the agent. It is a new feature and can
  get its own issue if people ask for it.

## Open questions

None.

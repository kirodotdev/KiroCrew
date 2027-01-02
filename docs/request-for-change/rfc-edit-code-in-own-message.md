---
title: Edit a code block in your own message, in a code editor inside Edit & resend
summary: "The one-pager [#44637](https://github.com/kirodotdev/KiroCrew/issues/44637) (`tier:T3`) asks for; accepted by maintainer bolichen97 on [#44691](https://github.com/kirodotdev/KiroCrew/pull/44691). Built in [#44709](https://github.com/kirodotdev/KiroCrew/pull/44709), merged 2026-12-02. Verified at `f6b999609c`: the message's Edit button opens each code block of a message that holds code as a code editor inside Edit & resend (`EditResendCodeView` in `pages/chat/EditResendCodeView.tsx`), with a Code view and Plain text switch back to the single text box; `splitDraft` / `joinDraft` in `pages/chat/editDraftParts.ts` split and rejoin the draft."
status: implemented
author: amadsalmon, with Kiro Crew
created: 2026-11-29
last-audited: 2026-12-03
audited-at: f6b999609c
doc-pr: 44691
implementation-prs: [44709]
tracking-issues: [44637]
supersedes: []
superseded-by: []
---

# RFC: Edit a code block in your own message

**Status:** implemented. The one phase landed in
[#44709](https://github.com/kirodotdev/KiroCrew/pull/44709) (merged 2026-12-02):
Edit & resend opens each code block of a message that holds code in
`EditResendCodeView` (`website/src/pages/chat/EditResendCodeView.tsx`), and
`splitDraft` / `joinDraft` in `website/src/pages/chat/editDraftParts.ts` split and
rejoin the draft (checked at `f6b999609c`). The design sign-off is
[#44637](https://github.com/kirodotdev/KiroCrew/issues/44637) (`tier:T3`). The
Current state section below describes the code before the change, as read at
`51ff75c81b`.

## Summary

When you edit a message you sent, each code block in it opens as a code editor
at the full width of the message, with its language, line numbers and syntax
colours. The text around it stays in ordinary text boxes. The message's Edit
button is the one way in. Send resends the message through the existing rewind
route. The code view is the default for a message that holds code, and a
**Code view | Plain text** switch gives back today's single text box at any
time. A message without code opens today's text box.

## Motivation

### Current state

- Edit & resend is one plain `<textarea>` (`renderEditField` in
  `website/src/pages/chat/UserMessage.tsx`).
  Code in it loses its colours and line numbers and sits between raw fences.
- Code in your own message is copy-only. [#44647](https://github.com/kirodotdev/KiroCrew/pull/44647)
  wraps `renderUserContent`
  (`website/src/pages/chat/ChatPageMessageContent.tsx`) in `ReadOnlyCodeCtx`,
  so `BlockRenderer` (`website/src/components/MarkdownRenderer.tsx`) draws the
  plain `CodeBlock`. It closed
  [#44635](https://github.com/kirodotdev/KiroCrew/issues/44635): the pencil
  there edited a copy that was never saved (the `not_saved_hint` line in
  `website/src/components/EditableCodeBlock.tsx`).
- Send already does the right thing. `submit` in `UserMessage.tsx` trims the
  draft and puts a carried quote back on its head. The host's `onEditResend`
  then rewinds the session through `POST /api/chat/slots/{slot}/rewind`. A
  `false` return keeps the editor open with the draft.

### Problems

People paste code, get feedback, fix one line and resend. In a plain text box
a 40-line block is a wall of characters, and a wrong indent goes unnoticed
until the agent trips on it. The workaround is a new message that repeats the
whole block and clutters the session.

## Goals

1. Edit a code block in your own message in a code editor, then resend.
2. One editor for the whole message, opened from the message's Edit button, so
   the text and its code change in one edit.
3. Send rebuilds the message byte for byte outside the lines you changed.

## Non-goals

- The pencil and scratch editor on agent replies.
  [#44643](https://github.com/kirodotdev/KiroCrew/issues/44643) removes them in
  its own pull request.
- The repeated bottom action row on tall blocks.
  [#44644](https://github.com/kirodotdev/KiroCrew/issues/44644) replaces it
  with one sticky header in its own pull request.
- The scratch editor shrinking inside a message
  ([#44636](https://github.com/kirodotdev/KiroCrew/issues/44636)), which has its
  own fix. The new editor carries its own width rule below.
- Any control on the code block itself. Code in your own message stays
  copy-only, as #44647 made it.
- Editing other people's messages.
- Styling markdown in the text parts ([#42836](https://github.com/kirodotdev/KiroCrew/issues/42836)).
- Fences inside lists or quotes, and `~~~` fences. They already render through
  react-markdown's `code` override in `MarkdownRenderer.tsx` as a plain
  `CodeBlock`, and stay text.
- Any server change.

## Design

![Option A in the dark theme: the message being edited, with its text in text boxes and its Python block in a code editor with line numbers and syntax colours, the Code view and Plain text switch under it beside Cancel and Send](https://github.com/user-attachments/assets/b2141986-9b79-40a5-b120-6192d4b28a65)

The mockup's caption names a block pencil and its editor header shows Copy;
neither is part of the design.

### The editor

Edit & resend splits the draft into parts. Text parts are today's auto-growing
text boxes. Each top-level backtick fence becomes a `PierreEditor`, the editor
`website/src/components/CodeEditor.tsx` uses; diff, Mermaid and Excalidraw
fences count, since they are code in the draft. Each editor sits under a header
that names its language, or "code" when the fence names none. It shows line
numbers and syntax colours and is capped at 480px tall. The header has no Copy
button. A text part of only blank lines between two blocks gets no box and
joins back as it was. The view is `EditResendCodeView`
(`website/src/pages/chat/EditResendCodeView.tsx`).

Long lines follow the chat's one wrap choice (`codeWrap`), the choice the code
blocks in the transcript follow. The editor header carries the same **Wrap
lines** toggle beside the language name: code scrolls sideways until it is
pressed, a prose fence wraps from the start, and a press keeps the edit. The
rule is `useCodeBlockWrap` in `website/src/components/codeBlockProse.ts`.

The code view is what Edit opens whenever the draft holds a fence
(`draftHasCode` in `website/src/pages/chat/editDraftParts.ts`). The **Code view
| Plain text** switch under the bubble turns the draft into today's single text
box and back, for structural edits such as deleting a block or changing its
language. The draft stays one string, so switching loses nothing; back in Code
view the draft is split again.

### Where it opens

The code view follows Edit wherever Edit is offered: the row's `canEditResend`
in `UserMessage.tsx` (`canEdit && onEditResend`). The main chat sets `canEdit`
on the `bubble` renderer in `website/src/pages/chat/page/transcriptRendering.tsx`.
The crew window sets it from `canRewind` in
`website/src/pages/chat/crew-window/crewWindowRenderers.tsx`, and its Send
rewinds on the remote crew through `onRewind`, the same Edit & resend as a
plain text box. Who sees Edit does not change. While a turn runs, `canEdit` is
false, so Edit hides. An editor already open stays open, and Send is refused
with the draft kept (`handleEditResend` in
`website/src/pages/chat/page/messageActions.ts`).

### Opening, Send and Cancel

Edit opens the editor with the caret at the end of the first text box, or on
line 1 of the first code part when the draft starts with code. Coming back from
Plain text focuses nothing. Cmd/Ctrl+Up on an open editor returns focus to the
field last focused in it.

Every edit writes the joined draft into `UserMessage`'s existing draft. Send
therefore calls the existing `onEditResend` with today's trim and carried
quote, and Cancel closes the editor and changes nothing.

### Mapping back to the source

The bubble draws a transformed copy of the text: the knowledge envelope comes
off, folder tokens are rewritten and pastes are re-collapsed into chips
(`renderUserContentInner` in `ChatPageMessageContent.tsx`). The editor
therefore works on the draft, never on what the bubble drew.

- `splitDraft` (`editDraftParts.ts`) runs `parseBlocks`
  (`website/src/hooks/useBlockAssembler.ts`), the parser that drew the bubble,
  over the draft. An empty fence and a fence holding one blank line both give
  `content: ''`; the line after the opener tells them apart, since a blank line
  never closes a fence. `ContentBlock` gets no new field.
- A code part is the lines between its fence lines. The fence lines themselves
  (backtick count, language, info string) sit in no editor and come back byte
  for byte. A part never edited joins back as its own bytes; an edited part is
  rebuilt from its fence lines. Nesting follows the parser: a `markdown` fence
  with a `python` example inside is one part (`NESTABLE_LANGS`). A closing
  fence glued to prose (```` ```**Summary** ````) ends the part at the
  backticks, and the prose opens the next text part. An unclosed fence runs to
  the end of the message, as drawn (`flushCode` marks it `unclosed`), and Send
  adds no closing fence.
- `parseBlocks` folds CRLF and a lone CR into LF before it splits lines. The
  splitter matches the same three endings and keeps each one, and an edited
  block's lines are written with the line ending of its opening fence line.
- Pastes are already expanded into the draft when Edit opens (`startEdit` in
  `UserMessage.tsx`), so a block inside a paste edits like any other. File and
  folder tokens sit in text parts and stay untouched.

### Width rule

While the draft holds code, the editing row and bubble are `w-full`, and one
rule in `website/src/styles/chat-transcript.css` stretches `.chat-message-body`
around a row marked `data-message-editing="code"`. The bubble then fills the
content column that Settings → Chat → Content Width caps. Pierre's scroller has
no width of its own, and every box between the column and today's `w-fit`
bubble, sized by the `.edit-grow` rules, is shrink-to-fit, so without this the
editor would shrink to the width of the prose. A message without code keeps
today's auto-sizing bubble. `website/src/pages/chat/usePinnedPrompt.ts` reads
`data-message-editing` only for its presence, which the `code` value keeps.

### Keyboard and touch

Text boxes keep today's keys: Enter sends, Shift+Enter adds a line, Esc
cancels, and `$` opens the skill menu through one `EditSkillPicker` per text
box. Code parts keep Pierre's keys (`@pierre/diffs` 1.3.5, `editor/command.js`):
Enter adds a line, Tab and Shift+Tab indent.

Cmd/Ctrl+Enter sends from anywhere in the bubble. A capture-phase key handler
on the bubble runs it through the IME guard (`claimEnter` from
`website/src/hooks/useImeGuard.ts`), so it never sends while an input method is
composing, and stops it before Pierre's own Cmd/Ctrl+Enter (`insertBlankLine`).
In code, Esc never cancels, so a stray press cannot drop edited code. Esc then
Tab moves focus out, because the editor never sees that Tab: the composer's
rule (`escapedRef` in `website/src/components/chat-input/keyboard.ts`).

On phones, Return adds a line, as today, and the Send button sends. Where
Pierre cannot start, `PierreEditor` falls back to its own text box.

![Option A on a 390px phone screen: the code editor scrolls sideways inside the full-width bubble, the Cancel and Send row wraps under the switch](https://github.com/user-attachments/assets/3c841c23-1ae6-47d2-9c20-51e84f78fcc4)

### Accessibility and strings

Each code part is a region named by the existing
`components.codeBlock.code_region` string, or `code_label` when the fence names
no language, and the bubble's accent outline stays the focus cue. Four new
strings, in `en.json`, every locale file and the generated `en-XA.json`: "Code
view", "Plain text", the switch's name "Editor view", and the Send tooltip
"Send (Enter, or {{shortcut}} in code)" (`send_enter_code`), where the shortcut
is ⌘Enter on macOS and Ctrl+Enter elsewhere.

![Option A in the light theme](https://github.com/user-attachments/assets/48b3cb71-6a7a-4cbc-9ae9-bd2e01e2052a)

## Migration plan

One phase, one pull request after this document:
[#44709](https://github.com/kirodotdev/KiroCrew/pull/44709), merged 2026-12-02,
which closed #44637. It needs #44647, which is on main. It does not wait for #44643 or
#44644, which change only the code block outside the editor. If the editor
takes `first-load-0` past its ceiling in `website/scripts/check-bundle-size.mjs`,
#44709 raises that ceiling by the file's own 5% rule and states the measured
bytes.

Exit criteria:

- Opening the editor and sending with no edit returns the exact draft for 22
  fixtures in `website/src/test/editDraftParts.test.ts`: LF, CRLF, lone-CR and
  mixed endings, an empty fence, a fence of one blank line, an info string,
  spaces after a closing fence, a four-backtick fence around a three-backtick
  line, a nested markdown fence, a glued closing fence, an unclosed fence, a
  fence in a list or a quote, a `~~~` fence, and twin and adjacent blocks. One
  edit changes only its own lines.
- Edit opens code parts between prose text boxes. Send passes the joined text,
  and a `false` return keeps the editor open
  (`website/src/test/UserMessage.editCode.test.tsx`).
- Cmd/Ctrl+Enter sends from code, Esc in code does not cancel, Esc then Tab
  leaves it, and Cmd/Ctrl+Up refocuses the field last focused.
- In a browser on the real chat page, the editor opened from Edit is as wide as
  the block it replaced, and the rewind body holds only the edited line. #44709
  records this from a scripted Playwright run.
- `npm run i18n:check` and the i18n render gate pass.

## Backward compatibility

Nothing persisted changes. The editor is client-only, the resent message is the
same string Edit & resend sends today, and no route, setting or stored format
is added. `ContentBlock` is unchanged. A `git revert` of #44709 restores
today's behaviour.

## Security considerations

No trust boundary moves. The editor opens only where Edit already opens. Send
goes through the existing rewind route and its existing checks: app ownership,
read-only relay archives and the running-turn refusal. The resent text is what
the person typed, as with Edit & resend today.

## Alternatives considered

**A pencil on each code block.** A pencil in the block's header would open the
same editor focused on that block. It was dropped in favour of the single Edit
entry point: a second way in needs its own targeting of twin blocks and its own
rules for quoted copies, for no edit Edit cannot already make.

**B. Edit one block in place.** A pencil turns only that block into an editor
and Send splices it back into the message. It is smaller, but a message then
has two editors that can disagree, and the text around the block cannot change
in the same edit.

![Option B: only the Python block is an editor, the text above and below it stays as sent](https://github.com/user-attachments/assets/8433f643-48f2-494e-97f6-bacd482149e8)

**C. One styled text box.** Edit & resend stays one field that styles fences,
like Style Markdown While Typing. That needs the Lexical composer, which only
the composer uses today, and the parked #42836. It gives no line numbers, no
syntax colours and no Tab indent.

![Option C: one text field with the fence in a monospace band and dimmed backticks, no line numbers or colours](https://github.com/user-attachments/assets/05eb458e-8078-4793-9e50-68833ac3f5eb)

**A Resend button on the scratch editor.** It brings back two editors for one
message, and the trust problem #44647 removed.

## Open questions

1. **Feature Preview.** Proposed and built in #44709: none. The change stores
   nothing, a revert undoes it, and Plain text keeps today's editor one click
   away.

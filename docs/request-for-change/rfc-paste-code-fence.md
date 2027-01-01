---
title: Fence pasted code with its language in the chat composer
summary: "Answers [#45150](https://github.com/kirodotdev/KiroCrew/issues/45150); acceptance requested from a maintainer. Built on the branch `feat/fence-pasted-code`, whose pull request is not open yet; nothing of it is on main. Verified at `d5c026312f`: a paste of 3 lines or more becomes a chip whose `PasteBlock.content` is the raw text (`usePasteTokens` in `chat-core/composer/pasteEditor.ts`, `PASTE_COMMAND` in `components/LexicalComposerInput.tsx`), the agent receives it unfenced through `expandAll`, and an opened sent chip renders it as markdown prose (`components/PastedChip.tsx`). Proposes fencing a code paste at paste time with its language tag, from the editor's `vscode-editor-data` mode or from exact rules for JSON, diffs, stack traces, Python, JavaScript/TypeScript and prompted shell; everything else stays plain, and Cmd/Ctrl+Shift+V pastes plain."
status: in-progress
author: amadsalmon, with Kiro Crew
created: 2026-11-30
last-audited: 2026-12-02
audited-at: 38515703db
doc-pr: 45155
implementation-prs: [45232]
tracking-issues: [45150]
supersedes: []
superseded-by: []
---

# RFC: Fence pasted code with its language in the chat composer

**Status:** in-progress. A maintainer's approval of this document's pull request is
the design sign-off [#45150](https://github.com/kirodotdev/KiroCrew/issues/45150)
waits for. The change is built in
[#45232](https://github.com/kirodotdev/KiroCrew/pull/45232); nothing of it is on
main. It changes what a paste does by default in every standard composer, so the
First Principles lane needs this decision on the base branch before that pull
request lands. Every symbol below was read at `38515703db`.

## Summary

When a paste in the chat composer is code, the composer stores it inside a
markdown code fence tagged with its language: a pasted Python class goes in as
```` ```python ```` … ```` ``` ````. The agent receives the fence, and the sent
message shows the code as a code block with its indentation, colours, language
label and Copy button. Prose pastes do not change. The detector fences only what
it is sure of and leaves everything else plain, so a miss gives today's behaviour.
Cmd/Ctrl+Shift+V pastes plain for one paste, and Settings › Chat › Paste Code as a
Code Block (on by default) turns fencing off; one undo removes the paste.

## Motivation

### Current state

- The default composer is a textarea; Settings › Chat › Style Markdown While
  Typing switches to the Lexical editor. The textarea's paste goes through
  `usePasteTokens().handlePaste` (`website/src/chat-core/composer/pasteEditor.ts`),
  Lexical's through its `PASTE_COMMAND` handler
  (`website/src/components/LexicalComposerInput.tsx`).
- A paste of 3 lines or more, or 200 characters or more (`shouldCollapse` and
  `PASTE_THRESHOLD_CHARS` in `website/src/utils/pasteTokens.ts`), becomes a
  `PasteBlock` and a `[ Paste #1 · 14 lines ]` chip. Its `content` is the pasted
  text with trailing blank lines stripped. With "Show Pasted Text in Full" on, the
  text goes into the draft instead.
- On send, `expandAll` replaces each chip with its `content`, and that string is
  what the agent receives. After a reload, `recollapsePastes` folds each block back
  into its chip by an exact match of `content`.
- An opened chip in a sent message renders `content` through `MarkdownRenderer`
  up to `PASTE_MARKDOWN_MAX_CHARS` (50,000 characters) and as raw monospace above
  that (`website/src/components/PastedChip.tsx`).
- Cmd/Ctrl+Shift+V, and Cmd+Option+Shift+V on macOS, arms one raw paste:
  no chip and no blank-line strip (`isRawPasteChord` in
  `website/src/components/composerPastePolicy.ts`). The description of "Show Pasted
  Text in Full" names that chord (`show_pasted_text_in_full_desc`).

### Problems

People paste code into the chat to ask about it. The chip holds the raw text, so
the agent gets code with no fence: when the paste sits between two sentences,
nothing marks where the code starts and ends or which language it is. In the sent
message, opening the chip renders the code as prose. Indented lines fold into the
line above, so Python loses its indentation; a `# comment` line becomes a heading;
and `__init__` turns bold. There are no colours and no Copy button, so the
transcript no longer shows what the agent was given. The
[screenshot](https://github.com/user-attachments/assets/cd341018-6f67-4f85-8a53-b3d5649375bc)
in #45150 shows the chip. To get it right today, the sender types
```` ```python ```` before every paste and ```` ``` ```` after it.

## Goals

- A code paste reaches the agent inside a fence, with the language tag when the
  language is known.
- The sent message shows that code through the code block the transcript already
  draws: indentation, highlighting, language label and Copy.
- No prose paste is ever fenced. A missed code paste is acceptable; a fenced prose
  paste is not.
- Plain paste stays one chord away, and one undo removes a fenced paste.

## Non-goals

- Detecting code in messages already sent, or in text typed by hand.
- Styling fences inside the composer while typing. That is
  [#42836](https://github.com/kirodotdev/KiroCrew/issues/42836).
- Changing when a paste becomes a chip, or how a chip looks. The chip decision is
  recorded in [#12627](https://github.com/kirodotdev/KiroCrew/pull/12627)
  (`rfc-inline-paste-composer.md`).
- Edit & resend, queued-message edit, and Slack, Telegram and other channel
  inputs. They keep plain paste.

## Design

### Where the fence is added

The fence is added once, at paste time, and becomes the paste itself. For a chip,
the fenced text is the block's `content`; with "Show Pasted Text in Full" on, or
under the chip threshold, the fenced text is what goes into the draft. Send,
reload, drafts, Copy, Quote and Edit & resend already treat `content` as markdown,
so they carry the fence with no new state and no new field. The chip still counts
the pasted lines, not the two fence lines. Windows line endings become `\n` inside
the fence.

The paste event is the only point that knows exactly which text is the code and
the only one that can read the source editor's language.

### What gets fenced

The rules run in this order, and the first one that decides wins.

1. **Raw paste or setting off.** After Cmd/Ctrl+Shift+V, or while Paste Code as a
   Code Block (`fencePastedCode`) is off, the detector does not run.
2. **Too short.** A paste of fewer than 3 non-blank lines stays plain.
3. **Already inside a fence.** If the draft before the caret leaves a fence open,
   the paste stays plain. The scan follows CommonMark's marker and run-length
   rules through quote and list prefixes, and accepts any indentation, so an
   indented fence counts as open. Reading too much as a fence only costs a miss.
4. **Already fenced.** A paste that holds a fence line of its own stays plain. The
   composer never wraps a fence, so the paste cannot close the wrapper early.
5. **Editor hint.** VS Code's editor, which Code-OSS builds such as Kiro IDE and
   Cursor share, puts the source language on the clipboard as `vscode-editor-data`
   ([`clipboardUtils.ts`](https://github.com/microsoft/vscode/blob/main/src/vs/editor/browser/controller/editContext/clipboardUtils.ts)).
   Chromium and the desktop app expose it to the page. A `markdown` or `mdx` mode
   stays plain. A mode in an explicit table of 57 editor languages is fenced with
   that language's tag, for example `typescriptreact` as `tsx` and `shellscript`
   as `bash`. Any other mode, `plaintext` included, and missing or malformed data
   leave the decision to the content rules.
6. **Markdown.** A paste with a markdown link or image, or a table delimiter row,
   stays plain.
7. **Exact formats.** Text that starts with `{` or `[` and parses as JSON is
   fenced as `json`. A unified diff is fenced as `diff`. A Python traceback and a
   Java or Node stack trace are fenced without a tag.
8. **Python and JavaScript/TypeScript.** A paste is fenced as `python`,
   `javascript` or `typescript` only when it carries lines that belong to that
   language, such as `def name(...):` or `from x import y` for Python and
   `import … from '…'` or `export const` for JavaScript, and when the whole paste
   is shaped like code in that language: at least 60% of its non-blank lines read
   as code and at most 20% read as prose. Each language is scored on its own; the
   anchors of two languages are never added together. A TypeScript-only line, such
   as `interface X {`, turns `javascript` into `typescript`.
9. **Shell.** A paste is fenced as `bash` only when it opens with a shebang or
   holds at least two `$ ` prompt lines.
10. Everything else stays plain.

Python is the language of the paste in the issue, and JavaScript/TypeScript is
the dashboard's own ecosystem. Other languages get an exact tag only through the
editor hint. Java, C#, Go, Rust, C/C++, SQL, HTML, CSS and YAML pasted from a
browser or a terminal stay plain. Rules that guessed those languages from the
text alone fenced `project:` / `owner:` / `status:` notes as YAML and tagged a
C# record as Java in review, so they are left out. A guess that changes what the
agent reads costs more than a miss, which only gives today's behaviour.

The detector is one dependency-free module that runs synchronously inside the
paste event. It scores at most the first 400 lines and wraps the whole paste. Its
patterns are single-line and linear, in the style of `looksLikeMarkdown`
(`website/src/components/markdown/markdownSniff.ts`). It imports no highlighter
and no part of Pierre, so the lazily loaded code view stays out of the first
load.

### Escape hatches

- **Paste Code as a Code Block**, in Settings › Chat › Composer beside "Show
  Pasted Text in Full", on by default. Turned off, a code paste goes in as plain
  text, exactly as before this change. The composer reads it when the paste
  happens, so a change applies to the next paste.
- **Cmd/Ctrl+Shift+V** (Cmd+Option+Shift+V on macOS) pastes one paste as plain
  text: no chip and no fence. The help text of Paste Code as a Code Block names
  this chord, in every locale.
- **Undo.** One Ctrl/Cmd+Z removes the whole paste, fence included, in both
  composer engines.
- **Expanding the chip** shows the fence lines, which can be deleted by hand.

### Where it applies

| Composer | Paste |
|---|---|
| Main chat, side chat, split pane, crew window, a Bot's chat | fenced, in both the textarea and the Lexical editor |
| App SDK `ChatEmbed` | fenced, through the same `usePasteTokens` |
| Edit & resend | plain; chips are expanded before the edit, so an earlier fence is there as text |
| Queued-message edit (`QueueStack`) | plain; it binds `usePasteTokens` for chip keys only, not its paste handler |
| Slack, Telegram and other channels | plain; no browser composer runs |

## Migration plan

One phase, one implementation pull request (`Closes #45150`), opened from
`feat/fence-pasted-code` and rebased onto main after this document merges. Exit
criteria:

- The detector's table test runs every sample of both corpora used to design it,
  plus the review's cases: nested lowercase `key:` notes, a C# record, a fence
  opened inside a list item, a four-space fence, a quoted fence, a mismatched
  marker, a short closer, and an all-blank paste. No non-code sample is fenced and
  no code sample gets a wrong tag. Misses are allowed.
- Textarea, Lexical and `ChatEmbed` tests show a chip whose `content` is fenced
  and a send text that carries the fence; with "Show Pasted Text in Full" on, a
  clean paste and one with trailing blank lines both insert the fenced text; an
  all-blank paste is left to the browser; Cmd/Ctrl+Shift+V gives plain text; one
  undo restores the draft as it was before the paste; and a paste inside an open
  fence, with a forward or a reversed selection, stays plain.
- With Paste Code as a Code Block off, a code paste goes in as plain text, as a
  chip and in full, in the textarea and Lexical composers.
- A fenced block survives a draft save and restore, and an `expandAll` followed by
  `recollapsePastes` returns the chip.
- An opened sent chip with fenced `python` content draws a read-only code block
  labelled `python`.
- Every tag in the editor-language table resolves to a highlighted language in the
  code view.
- The analyze build passes `check-bundle-size.mjs`, and the first load gains only
  the detector, with no highlighter or Pierre chunk.
- The pull request carries a recording of paste, chip preview, send and the opened
  code block, plus stills of the chip and the sent block in light and dark and at
  375 px.

## Backward compatibility

Messages sent before this change keep their plain chips. The fence lives in the
existing `PasteBlock.content` string, so drafts, stored transcripts and the
backend's paste metadata check (`src/kiro_crew/dashboard/chat_paste_meta.py`,
which only requires each block's content to appear in the message) read it as
before. One chat setting is added, `fencePastedCode` in `mc-chat-config`; an absent
value reads as on. Two i18n strings are added and none changes. No API changes. A
`git revert` of the implementation pull request restores plain paste.

## Security considerations

None new. The detector reads the paste and the draft before the caret in the
browser, and its output is markdown text the user sends, as if typed by hand. It
reads one more clipboard type, `vscode-editor-data`, only for its `mode` field.

## Alternatives considered

- **B. Fence when the chip expands at send.** The block would keep plain text and
  gain a language field. The stored `content` would then differ from the sent text,
  so `recollapsePastes` would miss after a reload and a long paste would come back
  unfolded; copying from the composer would hand out the unfenced text. It adds a
  persisted field for the same result as the chosen design.
- **C. Detect code when the message renders.** The agent would still get unfenced
  text and Copy would copy it unfenced. Detection would run on every render of
  every user message, a typed message that mixes prose and code has no boundary to
  find, and the sender could not avoid a wrong guess.
- **D. The chosen design plus render-time detection for old chips.** It doubles
  the detection surface to restyle messages the agent has already answered.
- **highlight.js auto-detection.** Only the 12 bundled grammars compete. Its
  regexes can run for hundreds of milliseconds, so it runs in a worker
  (`website/src/utils/hljsWorker.ts`), and the synchronous paste handler cannot
  wait for it.
- **VS Code's language-detection model** (`@vscode/vscode-languagedetection`).
  About 4 MB and about 400 ms per run, for a guess that still needs the same
  prose veto.

## Open questions

1. **On by default, with a setting.** Settled: a maintainer asked for a Chat
   setting that is on by default, beside "Show Pasted Text in Full", and the
   implementation adds it as Paste Code as a Code Block.

---
title: Keep link URLs when pasting rich text into the chat composer
summary: "Nothing built on main. Answers the link part of [#41800](https://github.com/kirodotdev/KiroCrew/issues/41800). Accepted 2026-12-15 by maintainer iamwhatever, who [approved](https://github.com/kirodotdev/KiroCrew/pull/49662#pullrequestreview-6347263508) and merged [#49662](https://github.com/kirodotdev/KiroCrew/pull/49662) and [assigned the implementation](https://github.com/kirodotdev/KiroCrew/issues/41800#issuecomment-7728967182). Verified at `762b933c0e`: the textarea and Lexical paste handlers read only the plain-text copy (`pasteEditor.ts`, `LexicalComposerInput.tsx`), so a pasted link loses its URL. Decides writing each `http(s)` or `mailto` link's text as `[text](url)` at paste time, leaving the rest of the paste unchanged; raw paste and code fences stay plain."
status: accepted
author: smeyffret, with Kiro Crew
created: 2026-12-08
last-audited: 2026-12-21
audited-at: 762b933c0e
doc-pr: 49662
implementation-prs: []
tracking-issues: [41800, 46841]
supersedes: []
superseded-by: []
---

# RFC: Keep link URLs when pasting rich text into the chat composer

**Status:** accepted. Maintainer iamwhatever accepted this design on 2026-12-15
by [approving](https://github.com/kirodotdev/KiroCrew/pull/49662#pullrequestreview-6347263508) and merging this document's pull request,
[#49662](https://github.com/kirodotdev/KiroCrew/pull/49662), and
[assigned the implementation](https://github.com/kirodotdev/KiroCrew/issues/41800#issuecomment-7728967182) of the link part of
[#41800](https://github.com/kirodotdev/KiroCrew/issues/41800). It covers only the
link part of #41800; bold, lists and other formatting stay out. Nothing of it is on
main yet. Every symbol below was read at `f8e25d96e1`.

## Summary

When a paste in the chat composer comes from an email, a web page or a document,
each link keeps its target: the link text goes into the message as a markdown
`[text](url)`. The text outside the links stays as it is today. A link
whose visible text already is its URL stays as it is, and so does a paste that
already carries the URL in markdown. Cmd/Ctrl+Shift+V pastes plain text with no
links, and a code paste that becomes a fence is not touched.

## Motivation

### Current state

- The textarea composer reads only the plain-text copy of the clipboard:
  `e.clipboardData.getData('text')` in `usePasteTokens().handlePaste`
  (`website/src/chat-core/composer/pasteEditor.ts`). The Lexical composer reads
  `data.getData('text/plain')` in its `PASTE_COMMAND` handler
  (`website/src/components/LexicalComposerInput.tsx`).
- Email clients, browsers and office tools put a link's target only in the
  `text/html` copy. The `text/plain` copy carries the link text alone.
- A paste of 3 lines or more, or 200 characters or more, becomes a
  `[ Paste #N · M lines ]` chip whose `PasteBlock.content` is what the agent
  receives (`shouldCollapse` in `website/src/utils/pasteTokens.ts`).
- A code paste becomes a fenced block (`rfc-paste-code-fence.md`), and
  Cmd/Ctrl+Shift+V pastes one paste raw (`isRawPasteChord` in
  `website/src/components/composerPastePolicy.ts`).

### Problems

People paste emails and pages into a chat because the agent needs their content,
and the links are often the part that matters: a ticket, a code review, a design
doc. Today "Please review the PR and read the runbook" reaches the agent with no
URL in it. The sender has to find each link again and paste it by hand, or the
agent works without it. The same text pasted into Slack, GitHub or most markdown
editors keeps its links.

## Goals

- A link in a rich-text paste reaches the agent with its target, as markdown the
  transcript already renders.
- The text outside the links does not change: no bold, list, table or heading
  conversion.
- A paste with no links, or with no rich-text copy, behaves exactly as today.
- Plain paste stays one chord away.

## Non-goals

- Converting other formatting to markdown. That is the rest of #41800, and it stays
  parked.
- Unwrapping redirect links such as Outlook Safe Links. The link keeps the URL the
  source wrote; deciding which redirectors to trust is a separate question.
- Changing when a paste becomes a chip, or how a chip looks.
- Edit & resend, queued-message edit, and channel inputs (Slack, Telegram). They
  keep plain paste.

## Design

### Where the links are added

At paste time, once, in both composer engines, before the chip decision. One pure
module, `website/src/chat-core/composer/pasteLinks.ts`, exports
`keepPastedLinks(plain, html)`, and both paste handlers call it. Its result is the
paste itself: the chip's `content`, or the text that goes into the draft. Send,
reload, drafts and Copy already treat that text as markdown, so no new state or
field is added. The chip's line count stays the count of the pasted lines.

### What gets rewritten

1. **Raw paste, code fence or no rich text.** After Cmd/Ctrl+Shift+V, for a paste
   that becomes a code fence, and when the clipboard has no `text/html` or the HTML
   has no `<a` tag, the paste is the plain text, unchanged.
2. **Kept links.** Only anchors whose `href` uses `http:`, `https:` or `mailto:`
   are kept. Any other scheme (`javascript:`, `data:`, `file:`, a relative path, a
   `#fragment`) leaves its text plain.
3. **Link already readable.** No rewrite when the visible text already is the
   whole target: a web address that differs from the `href` only by a missing
   `http://` or `https://` or a trailing slash (`www.example.org` linked to
   `http://www.example.org/`), or an email address linked to `mailto:` that
   address with no query. A `mailto:` link with a `?subject=` or `?body=` is
   rewritten, so the agent gets the subject the author wrote. No rewrite either
   when the plain copy
   already follows the text with the URL as `text <url>`, `text (url)` or a
   markdown `[text](url)`. The last case covers Kiro Crew's own Copy as rich text,
   which puts markdown in the plain copy.
4. **Matching.** The HTML is parsed into a `DOMParser` document, never the live
   page (Security considerations says why that loads nothing). Its text is walked in order, with a line break after each block
   element and `<br>`, and each link's text is matched in the plain copy in document
   order. A repeated phrase links the occurrence the HTML links, by counting the
   earlier occurrences between the previous link and this one. Whitespace runs,
   non-breaking spaces and line breaks match each other. A link whose text is not
   found is left out, never placed elsewhere.
5. **Output.** The matched text becomes `[text](url)`. Inside the brackets, a run
   of whitespace becomes one space, so a link whose text wraps across a line break
   becomes one link on one line; a markdown link's text cannot hold a paragraph
   break. That is the one change to characters the plain copy had. `[`, `]` and
   `\` in the text are escaped; in the URL, spaces and parentheses are
   percent-encoded.
6. **Size.** HTML over 500,000 characters is not parsed, because parsing runs on the
   main thread during the paste event; the paste keeps its plain text.

Starting from the plain copy, rather than converting the HTML, is what keeps the
text outside the links as it is today. A miss gives today's behaviour.

### A paste full of links

A page with many links gains one URL per link, so the agent reads a longer message
and the chip's content grows. That is the point of the change: the URLs are the
content the sender lost. Links whose text is the URL, the common case in an email
signature or a link list, add nothing. A paste that should go in without links is
one Cmd/Ctrl+Shift+V away.

### Where it applies

| Composer | Paste |
|---|---|
| Main chat, side chat, split pane, crew window, a Bot's chat | links kept, in both the textarea and the Lexical editor |
| App SDK `ChatEmbed` | links kept, through the same `usePasteTokens` |
| Edit & resend, queued-message edit | plain, as today |
| Slack, Telegram and other channels | plain; no browser composer runs |

## Migration plan

One phase, one implementation pull request (`Part of #41800`), opened from
`feat/paste-keep-links` and rebased onto main after this document merges. Exit
criteria:

- Unit tests for `keepPastedLinks` cover Outlook-style and Gmail-style HTML, a link
  whose text is its URL, `mailto:` with and without a `?subject=`, each refused
  scheme, a repeated phrase, a
  phrase split across paragraphs, text a `<br>` splits, link text missing from the
  plain copy, whitespace and nbsp differences, escaping, an existing markdown link,
  and a check that the pasted HTML never reaches the live document.
- Textarea and Lexical tests show an inline paste with a link, a chip whose content
  keeps the link, raw paste giving plain text, and a paste without HTML unchanged.
- With every new test reverted against the old helper, the link tests fail.
- The pull request carries before and after screenshots of the composer holding the
  same pasted email, taken in an isolated pod.

## Backward compatibility

Messages sent before the change are unchanged. The links live in the existing
`PasteBlock.content` string and the draft text, so drafts, stored transcripts and
the backend's paste metadata check read them as before. No setting, API or i18n
string is added. A `git revert` of the implementation pull request restores plain
paste.

## Security considerations

The HTML is parsed with `DOMParser.parseFromString(html, 'text/html')` and never
inserted into the page. A document made that way has no browsing context, so its
scripts do not run and it fetches nothing: the HTML standard loads an image only
when the element's node document is fully active, and creates a frame's content
only for an element connected to a document with a browsing context. A pasted
`<img src>`, `<img onerror>`, `<iframe>` or `<script>` therefore makes no request
and runs no code; a unit test pins that the pasted markup never reaches the live
document. Only `http:`, `https:` and
`mailto:` targets are written; a `javascript:` or `data:` link stays plain text.
The output is markdown the user sends, as if typed by hand, and the transcript's
existing link rendering and link-safety checks apply to it.

## Alternatives considered

- **Convert the whole HTML to markdown** (a Turndown-style converter, #41800 as
  written). It changes every formatted paste, adds a dependency, and turns email
  chrome (tables used for layout, signatures, tracking pixels) into noise. It stays
  parked with #41800; this document takes only the part with a clear cost of
  absence.
- **Append the URLs as a list after the paste.** Keeps the text untouched, but the
  agent has to guess which link text each URL belongs to, and a repeated phrase is
  ambiguous.
- **Rewrite at send time.** The chip would keep plain text and gain a links field.
  The stored content would differ from the sent text, which breaks
  `recollapsePastes` after a reload, the same reason `rfc-paste-code-fence.md`
  rejected send-time fencing.

## Open questions

1. **A setting, or only the raw-paste chord?** This design adds no setting:
   Cmd/Ctrl+Shift+V is the opt-out for one paste. If a maintainer wants a standing
   opt-out, the implementation adds "Keep Links When Pasting" in Settings › Chat ›
   Composer, on by default, beside "Paste Code as a Code Block", at the cost of one
   setting and two i18n strings. A maintainer decides.

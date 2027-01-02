---
title: Show a change or issue title when hovering its source chip
summary: "Accepted 2026-12-12 by maintainer bolichen97 in [the design sign-off on #49995](https://github.com/kirodotdev/KiroCrew/pull/49995#issuecomment-7656732679). Answers [#49562](https://github.com/kirodotdev/KiroCrew/issues/49562). Built in [#49773](https://github.com/kirodotdev/KiroCrew/pull/49773); nothing of it is on main. Verified at `7033525f3c`: every source chip in `MdAnchorBody` (`MarkdownRenderer.tsx`) sets `title={href}`, so its hover shows the address. #49773 (head `be24bf1e69`) replaces that with an `InstantTip` bubble that shows `<label>: <title>`, read on first hover through owner-only `POST /api/source/title`, with the address as the fallback."
status: accepted
author: smeyffret, with Kiro Crew
created: 2026-12-09
last-audited: 2026-12-09
audited-at: 7033525f3c
doc-pr: 49995
implementation-prs: [49773]
tracking-issues: [49562]
supersedes: []
superseded-by: []
---

# RFC: Show a change or issue title when hovering its source chip

**Status:** accepted. Maintainer bolichen97 accepted this design on 2026-12-12
in [the sign-off on #49995](https://github.com/kirodotdev/KiroCrew/pull/49995#issuecomment-7656732679):
once a title is known the hover shows it, and the URL stays the fallback while
loading, on an empty answer and on failure. Its build,
[#49773](https://github.com/kirodotdev/KiroCrew/pull/49773), follows it for
[#49562](https://github.com/kirodotdev/KiroCrew/issues/49562). Nothing of it is on main. Code read at main `7033525f3c` and at
`be24bf1e69`, the head of #49773. Where this document and the code differ, the
code wins.

## 1. Summary

A link in a message that points at a pull request, merge request, change or
issue renders as a source chip: the provider's mark and the text the author
wrote. Hovering the chip shows its address today. This RFC changes the hover to
show the chip's reference and the item's title, for example
`kirodotdev/KiroCrew#49773: feat: show a change or issue title when hovering its
source chip`. The title is read from
the provider the first time a person hovers or focuses the chip. Until it
arrives, and whenever the provider gives no title, the hover shows the address
exactly as today.

## 2. Problem

- A chat that drives work collects many links: PRs, merge requests, issues,
  Jira tickets. The chip text is usually a number (`#49773`, `PROJ-12`) or the
  URL itself, so a reader cannot tell the links apart without opening each one.
- The hover is the cheap place to answer "which one is this?", but on main it
  repeats the address the person can already see. In `MdAnchorBody`
  (`website/src/components/MarkdownRenderer.tsx`) every source chip sets
  `title={href}`, a native tooltip with the URL.
- The title is already known to the gateway for an item whose side panel was
  opened, but not for the many chips nobody opened. #49562 asks for the title
  on hover for every source the chips recognise.

## 3. Design

| Part | Behaviour at `be24bf1e69` |
|---|---|
| Hover bubble | The source chip uses the dashboard's `InstantTip` bubble, as other links do, instead of the native `title`. It shows `<label>: <title>` once a title is known, and the address while loading, after an empty answer, or after a failure (`SourceTitleTip` in `website/src/components/markdown/sourceTitleTip.tsx`). The label is the chip's reference: `owner/repo#N` for GitHub, `group/project!N` for a GitLab merge request and `group/project#N` for a GitLab issue, or a registered provider's own chip label (`forgeChipLabel` in `website/src/utils/pullRequestLinks.ts`), and the issue key for Jira (`jiraLabel` in `MdAnchorBody`). |
| When the title is read | When the bubble opens on hover or keyboard focus, never on render. A transcript full of chips costs no provider read until a person asks. |
| Route | Owner-only `POST /api/source/title` with `{url}` answers `{"title": str}`, empty when there is none (`api_source_title` in `src/kiro_crew/dashboard/handlers/source_providers.py`). It uses the same owner gate as the other source reads. |
| Provider read | GitHub and GitLab answer through one title-sized CLI read (`gh pr view` or `gh issue view` with `--json title`, `glab api`). Jira and any registered provider answer through the side panel's full read (`fetch_pull_request` or `fetch_issue` in `src/kiro_crew/dashboard/source_providers/cache.py`), one hover at a time, so hovers never take more than one slot of the capacity pool the side panel uses (`_FULL_READ_LOCK` in `src/kiro_crew/dashboard/source_providers/titles.py`). |
| Server cache | In memory only: a found title for 10 minutes, an empty answer for 60 seconds, at most 512 entries, each title cut to one line of at most 300 characters. A failed read (a signed-out CLI, a timeout) is not cached. Two hovers on the same item share one read. Titles are never written to disk or logged. |
| Client cache | A found title is kept for the life of the page, keyed by the chip's canonical URL. An empty or failed answer is asked again on the next hover. |
| Accessibility | A known title is also the link's accessible description (`aria-describedby`), rendered outside the message text so inline comment anchors do not move. |
| Other users | A dashboard user who is not the owner gets a 403 with `code: "owner_only"`, which the client treats as "no title" and does not report as an error. An app token and a stale owner session get the same refusals as on the other source reads. |

A link the author labelled with their own text keeps that text, as today. A
link an app's preview card answers keeps the preview card instead of the title
bubble.

## 4. What does not change

- The chip's text, its provider mark, its `href` and the side panel it opens.
- The address stays one step away: it is what the bubble shows until the title
  arrives and whenever there is none, and the browser's status bar still shows
  the `href` on hover.
- No setting, no stored data, no new provider credential and no new outbound
  host. Every read goes through the provider CLIs and hosts the side panel
  already uses.

A `git revert` of #49773 restores today's hover fully: nothing is persisted and
no other code builds on the new route.

## 5. Security and cost

- The route is owner-only, as every other source read is. Titles go through the
  same redaction as the side panel's text before the handler returns them.
- A hover costs at most one provider read per item per 10 minutes on the
  gateway, and once per page on the client. Repeated hovers on an item with no
  title cost one read a minute at most. An item whose read fails, for example
  because the provider CLI is signed out, costs one read per hover until a read
  succeeds.
- Full reads for hovers run one at a time, so they hold at most one slot of the
  full-read capacity pool and a panel the person opens on another item finds a
  free slot. A panel opened on the item being hovered joins that hover's read
  instead of starting its own, so it waits for the same provider answer it
  would have waited for anyway.
- GitHub and GitLab title reads are not serialized. They share the provider
  CLI limit of 4 concurrent commands (`_PROVIDER_CONCURRENCY` in
  `src/kiro_crew/dashboard/source_providers/runner.py`) with the side panel's
  CLI calls, so a pointer that sweeps over several chips while `gh` is slow can
  make a panel opened at that moment wait, by up to 30 seconds (the command
  timeout) for each command queued behind them.

## 6. Alternatives considered

- **Read the title for every chip when the message renders.** Rejected: a long
  transcript would start a provider read per chip that nobody looks at, and full
  reads would compete with the side panel. Reopen if providers offer a cheap
  batch title read.
- **A title-only plugin hook for providers.** Built in an early revision of
  #49773 and removed after review: no provider in this repository needed it,
  because the side panel's full read already carries the title. Reopen when a registered
  provider's full read is too slow for a hover.
- **Keep the address in the hover.** This is today's behaviour, and the bubble
  still falls back to it. Showing only the address leaves #49562 unanswered.

## 7. Decision requested

Approve the change of the source chip hover from the address to
`<label>: <title>`, read on first hover, with the address as the fallback.

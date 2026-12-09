---
title: A session can close itself once its tracked changes merge
status: draft
author: smeyffret, with kirocrew
created: 2026-12-08
last-audited: 2026-12-08
audited-at: 69552e8910
doc-pr: null
implementation-prs: []
tracking-issues: [49560]
supersedes: []
superseded-by: []
---

# RFC: A session can close itself once its tracked changes merge

- Status: `draft`. Acceptance is requested from a maintainer; the status flips to `accepted` when one records it on this line with the date.
- Tracking issue: [#49560](https://github.com/kirodotdev/KiroCrew/issues/49560)
- Implementation: built on the branch `feat/close-when-merged`; its pull request opens once this document is accepted.

## Problem

An agent opens a pull request and the person is done with the chat. They would close it, but a reviewer may still ask for changes, and the session holds the context to make them. So the session stays open in case, and when the change merges nobody closes it. Open sessions pile up until a manual cleanup or the idle sweep. The sweep archives a session past its folder's Chat expiry time, and otherwise only once 450 or more sessions are open (`SWEEP_HIGH_WATER` in `dashboard/slot_retention.py`). Neither knows the change merged.

A "close in N days" timer does not fit. It cannot see the review: it closes a session that still has work, and keeps a session open for days after a fast merge.

## Current behavior

Verified at `69552e8910`:

1. A session tracks the pull and merge requests its transcript links to as source-link chips, up to 64 links (`_MAX_SOURCE_LINKS_PER_SLOT` in `dashboard/state_parts/source_links.py`). The card shows 3 (`_SERIALIZED_SOURCE_LINKS_PER_SLOT`).
2. The chip refresher reads each shown chip's state from its provider, including `merged`, which is terminal. It runs while an owner dashboard is connected (`_refresh_check_loop` in `dashboard/ws.py`).
3. Nothing closes a session because its changes merged. The person closes it by hand, from the ✕, the session menu or Cmd/Ctrl+W.

## Decision

A session menu row, **Close when merged**, arms the session. An armed session closes itself once every pull or merge request it tracks has merged.

| Tracked changes | Armed session |
|---|---|
| every one `merged` | closes, moves to History, one notification names it |
| any one open, or closed without merging | stays open |
| any one with no known state yet | stays open |
| none (no PR or MR link, or the session's chips are switched off) | the row is not offered, and an armed session stays open |

- **Off by default, per session.** Only the person arms it, from the dashboard. No agent tool, app route or channel command can set it.
- **The close is the normal close.** It runs through `close_slot` (`dashboard/chat_api/slot_lifecycle.py`), so the session moves to History and can be resumed. It never closes a session the idle sweep keeps open (`select_idle_slot_keys` in `dashboard/slot_retention.py`). That covers a running turn, a waiting question or approval, attached sub-agent work, a session shown in a dashboard's foreground, a pinned session, a loop, a resource subscription, an app-owned session and a crew worker tab. A pinned armed session says under the menu row that pinned sessions stay open.
- **Resuming disarms.** The close turns the setting off, so a session resumed to answer a comment after the merge stays open.
- **It sees merges without a dashboard open.** A gateway pass runs every 60 s. It first submits every tracked change of each armed session, not only the 3 shown chips, to the existing idle refresh (`schedule_idle_check_refresh` in `dashboard/source_providers/chip_refresh.py`). That refresh is fire-and-forget, so the pass closes on the states already cached, and a read it started is acted on by a later pass.
- **Close latency is best effort, with no fixed bound.** An open change becomes due for a re-read 15 minutes after its last read (`_IDLE_CHECK_TTL_SECS`). The idle tier then starts at most 2 due re-reads per 60 s across the gateway (`_IDLE_CHECK_PER_ROUND`), and the next pass acts on the result. So the delay after the last merge is up to 15 minutes, plus about N / 2 minutes, plus one pass, where N counts every due change on idle sessions gateway-wide, sidebar chips included. For example, 30 changes read at the same moment close about 30 minutes after they merge. A change the 512-entry status cache evicted is read again only when free pending capacity allows. This document accepts that delay for a session nobody is using; a separate budget for armed sessions is listed below.
- **Limits.** A session at the 64-link limit never closes, since older links may have dropped out of tracking; the limit counts issue links too. A merged change is re-read only every 6 hours, so a merge that is later reverted does not reopen anything.

The reason is that "merged" is the moment the person's "in case" ends, and the session already knows it. This is not the agent-offered close chip that [the 2026-12-04 decision](../decisions/2026-12-04-the-dashboard-offers-no-agent-close-session-chip.md) removed: that chip added no ability and closed with no undo. This row adds a close the person cannot do today, waits for a condition, and moves the session to History.

## Not decided here

- A fallback timer for changes that are abandoned without merging.
- Letting an agent arm the setting, for example right after it opens a pull request.
- A sidebar marker on armed sessions.
- Closing on states other than `merged`, or on issues rather than pull and merge requests.
- A refresh budget for armed sessions separate from the sidebar chips' budget, if the shared budget proves too slow.

## Alternatives considered

- **Close after N days unless something happens.** Rejected for the reason in Problem: the timer cannot see the review. It would reopen only as the fallback listed above.
- **Act on each status change instead of a periodic pass.** A change that merged before the session was armed sends no further update. A session refused while in the foreground needs a retry. So a pass is needed anyway. One pass covers arming, merges and retries.

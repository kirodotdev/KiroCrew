# Background compaction is on by default, with its switch in Settings > Chat

Summary: Background compaction is on by default now, before the RFC's bar, on every channel with LTS builds included, as `session.background_compaction`, a switch in Settings > Chat > Advanced below Auto-compact; an old Feature Preview value is not carried over, and an unreadable value reads as on. Supersedes decision 8 of rfc-background-compaction.md.
Decided by: zejiangg (maintainer, @iamwhatever)
Date: 2026-12-25
Supersedes: rfc-background-compaction.md (decision 8 only)

## Decision

Background compaction is on by default now, before the RFC's section 5 "Default on
when" bar is met. It leaves Settings > Developer > Feature previews: its switch is the
config key `session.background_compaction` (default `true`), drawn in Settings > Chat >
Advanced, Context card, below the Auto-compact threshold. The same default holds on
every channel, LTS builds included, with no LTS-specific gate. Which chats it covers
does not change: a KAS dashboard chat that is not a cron, Incognito or Temporary chat,
at an autocompact setting of 50% or more and a model window of 400K tokens or more. A
`dashboard.feature_previews.background_compaction` value an older build saved is not
carried over: the new key simply defaults on. An unreadable value reads as the default,
on.

## Why

- The owner ruled on 2026-12-25 to turn it on without waiting for the RFC's two-week bar.
- Auto-compact and background compaction both decide how a long chat's history is
  shortened, so the switch sits beside the threshold that sets its lines.
- An LTS build read every preview as off, and the RFC's decision 8 never named LTS. The
  owner ruled that LTS builds are on by default too.
- The owner first ruled the old preview value carried over once, then dropped that on
  2026-12-26: the carry-over drew new edge-case findings on five review rounds in a
  row, and dropping it is the smaller path.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/59524#issuecomment-8076858626 -- the owner's ruling: on by default, switch in Settings > Chat.
- https://github.com/kirodotdev/KiroCrew/pull/59524#issuecomment-8077531460 -- the owner's ruling that LTS builds are on by default too.
- https://github.com/kirodotdev/KiroCrew/pull/59524#issuecomment-8082596907 -- the owner's 2026-12-26 update: the old preview value is not carried over; it supersedes the "carried over once" line of 8076858626.
- `docs/request-for-change/rfc-background-compaction.md`, section 7, decision 9.

# A stored `agent.session_control: false` still lets the Conductor in the owner's own tab drive the workers it created

Summary: A stored `agent.session_control: false` keeps letting the Conductor in the owner's own dashboard tab drive only the workers it created, as a Bot's DM session already could; `agent.member_dispatch: false` withdraws that too, and the stale-default notice for a stored `false` says so.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-06

## Decision

A stored `agent.session_control: false` keeps letting the Conductor in the
owner's own dashboard tab drive only the workers it created, as a Bot's DM
session already could; `agent.member_dispatch: false` withdraws that too, and
the stale-default notice for a stored `false` says so.

## Why

- A stale old default and a deliberate `false` are the same value on disk, so
  making `false` a full withdrawal again would break the Conductor on every
  install that still stores the old default.
- The bypass is narrow: only a tab the person opened, running the Conductor,
  fenced to the workers it created, and under the same `agent.member_dispatch`
  ceiling a Bot's DM session already had.
- An operator who set `false` on purpose had no notice that the Conductor still
  dispatches, so the stale-default notice for that key names it and the switch
  that turns it off.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/25930#issuecomment-6694252257 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/25930 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/24653 -- the change that gave the
  owner-tab Conductor the creator-fenced bypass.

# A guide tour goes straight to a next stop on the same page

Summary: A guide tour whose next stop is on the page the person is on goes straight to it on Next or a press of the highlighted place, with no Continue card; a next stop on another page, a press that moved the page and a confirm on a destructive stop keep Continue, and a reload works as before.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-18

## Decision

A guide tour whose next stop is on the page the person is on goes straight to it when they
press Next or the highlighted place, with no Continue card; a next stop on another page, a
press that moved the page and a confirm on a destructive stop keep Continue, and a reload
works as before.

## Why

- A tour took two presses per stop (Next, then Continue); #55237 asked for one.
- Deciding at the press, only for a next stop on the same page and with no navigation at
  all, removes the races listed in #55237 that came from moving on when the gateway's
  answer landed.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/55237#issuecomment-7843611037 -- the
  maintainer decision.
- https://github.com/kirodotdev/KiroCrew/issues/55237 -- Zezhen Xu's request.

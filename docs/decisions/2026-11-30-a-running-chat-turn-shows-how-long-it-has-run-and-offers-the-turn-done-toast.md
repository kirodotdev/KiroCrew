# A running chat turn shows how long it has run and offers the turn-done toast

Summary: Superseded by the 2026-12-04 running-turn clock entry. While a dashboard chat turn runs, a "Running for {elapsed}" chip above the composer shows how long it has taken; past one minute (or the turn-done toast's longer minimum) with that toast off, it offers to turn the toast on in one click, and "Don't offer again" is kept per device.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-30

## Decision

While a dashboard chat turn runs, a "Running for {elapsed}" chip above the
composer shows how long it has taken, and once the turn passes one minute (or
the turn-done toast's longer minimum-turn-length setting) while that toast is
off, the chip offers to turn the toast on in one click, with a "Don't offer
again" control kept per device.

## Why

- The issue asks for a way to decide whether to wait or walk away from a long
  turn, and to be pulled back when it ends; the clock and the offer meet that
  need on their own.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43204#issuecomment-7286407097 -- the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/43204 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/43262 -- the draft this builds on.

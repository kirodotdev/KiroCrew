# `kirocrew security events --by-type` reports count and stored bytes per event type, read-only; the rotation record is unchanged

Summary: `kirocrew security events --by-type` prints the count and stored bytes of each event type in the window, from the live log and the closed segments, with the oldest and newest timestamp counted; it is read-only and the rotation record is unchanged.
Decided by: Bolin Chen (@bolichen97), maintainer
Date: 2026-12-06

## Decision

`kirocrew security events` gets a read-only `--by-type` option that prints, for the
chosen `--since`/`--until` window, the event count and stored bytes of each
`event_type` across the live log and the closed segments, with the oldest and newest
timestamp it counted; the rotation record stays as it is, and nothing is sampled or
dropped.

## Why

- The issue asks which event types produce the security event log's write volume,
  and nothing the log prints says so.
- A read-only summary answers it for any window, the live log included, without
  changing what the log records.
- Per-type totals in the rotation record were not chosen: that record is covered by
  the log's integrity chain, it would add bytes to the log whose volume is the
  problem, several processes append to one log so a writer's own counter would miss
  rows, and it covers closed segments only.
- Pointing at the jsonl export was not chosen: an unfiltered export stops at the
  newest 50,000 rows and gives no bytes.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/47970#issuecomment-7452129324
- https://github.com/kirodotdev/KiroCrew/issues/47970

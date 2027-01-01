# The low-battery note is opt-in and has its own source

Summary: `power.low_battery_pct` (default 0, off) sends one note on the "Host battery" source (`system.battery`) when the host is on battery at or below that level, and again after it has been back on wall power or after Kiro Crew restarts; no system battery, no readable power state or macOS sends nothing.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-20

## Decision

`power.low_battery_pct` (default 0, which is off; a level such as 20 turns it on)
makes the gateway check the host battery once a minute and send one note on a new
"Host battery" notification source (`system.battery`) when the host is on battery
at or below that level; it sends again after the host has been back on wall power,
or after Kiro Crew restarts. A host with no system battery or no readable power
state, and macOS until a reader is verified on a Mac, sends nothing. The battery
reading in `/api/system` and the desktop metrics card are a second, separate
change, and a phone line for the host battery is not part of this decision: it
changes the rule that the phone shows no resource readout, so it needs its own
design sign-off.

## Why

The note is the part that warns the owner with no dashboard open, so it ships
first and on its own switch. A source of its own keeps muting another kind of note
from silencing it.

## Evidence

- Maintainer decision on the issue: https://github.com/kirodotdev/KiroCrew/issues/56177#issuecomment-7895083750
- Request: https://github.com/kirodotdev/KiroCrew/issues/56177

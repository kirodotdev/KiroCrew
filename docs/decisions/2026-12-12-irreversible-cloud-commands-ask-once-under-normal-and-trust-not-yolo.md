# Irreversible cloud commands ask a person once under Normal and Trust, never under YOLO

Summary: In Normal and Trust modes a cloud CLI command from the soft-confirm catalog (one that cannot be undone) waits on a card with Allow once, Reject and, on the owner's own chat, Always allow, which turns that row off in Settings > Security > Irreversible cloud commands; YOLO draws no card, a run with nobody to ask runs it and writes a security log entry, and Denied commands are unchanged (supersedes, for these rows only, the 2026-12-08 YOLO and Trust entry and the 2026-12-09 built-in rules entry).
Decided by: Bolin Chen (bolichen97), maintainer and tech lead
Date: 2026-12-12
Supersedes: 2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md (for soft-confirm rows only: "Trust all tools" no longer answers their card)
Supersedes: 2026-12-09-built-in-denied-command-rules-ship-off-and-owners-turn-them-on.md (for soft-confirm rows only: they ship on and ask, while every deny rule still ships off)

## Decision
In Normal and Trust modes a shell call that runs a cloud CLI command from the shipped soft-confirm catalog (a command whose effect cannot be reversed) is held for a person on a card that says it is high risk and cannot be undone, with Allow once, Reject and, on the owner's own dashboard chat only, Always allow, which turns that one row off for good in the new Settings > Security > Irreversible cloud commands section; under YOLO no card is drawn and the call runs, a card already open when YOLO is turned on stays open, a surface with nobody to ask runs the call as before and writes a security log entry, and Denied commands are unchanged.

## Why
The owner's words, restated on the issue: an irreversible cloud command shows a card in Normal and Trust modes whose allow is one-time, Always allow turns that one row off and the card links to the Settings section where the owner manages the list, and "YOLO is true YOLO: it allows everything except the pinned denied commands". The rows are held, not refused, so nothing an owner runs today is blocked: a person answers, or the owner turns the row off.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/50546#issuecomment-7659821608 (this ruling)
- https://github.com/kirodotdev/KiroCrew/issues/50546#issuecomment-7576674293 (the 2026-12-09 ruling this narrows)
- https://github.com/kirodotdev/KiroCrew/issues/49727 (the Trust and YOLO decision this narrows)

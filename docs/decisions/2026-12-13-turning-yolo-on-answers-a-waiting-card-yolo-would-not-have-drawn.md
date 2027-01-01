# Turning YOLO on answers a waiting soft-confirm or override card that YOLO would not have drawn

Summary: When YOLO is turned on and reaches a dashboard chat, a waiting soft-confirm card is approved and a waiting deny-rule override card is answered Allow once, only where a live YOLO would have drawn no card; floors, pins, MCP forms that ask for values, the first AWS account confirmation and cards on a turn YOLO would not have answered stay open (supersedes, in part, the 2026-12-12 irreversible cloud commands entry's line that such a card stays open).
Decided by: Bolin Chen (bolichen97), maintainer and tech lead
Date: 2026-12-13
Supersedes: 2026-12-12-irreversible-cloud-commands-ask-once-under-normal-and-trust-not-yolo.md (in part: its line that a card already open when YOLO is turned on stays open)

## Decision

When YOLO is turned on and reaches a dashboard chat, a waiting soft-confirm card is approved and a waiting deny-rule override card is answered Allow once (judged again with only that rule waived), but only when a live YOLO would have drawn no card for that call; floors, pinned rules, an MCP form that asks for values, the first AWS account confirmation and a card on a turn YOLO would not have answered stay open.

## Why

- The owner's words, restated on the issue: "YOLO is true YOLO."
- A real-machine run found that turning Trust on answers an open ordinary card while turning YOLO on left an open soft-confirm card waiting, so a person who turned YOLO on to get past the card still had to click it.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/50546#issuecomment-7680043072 (this ruling)
- `docs/decisions/2026-12-12-irreversible-cloud-commands-ask-once-under-normal-and-trust-not-yolo.md` (the line this narrows)

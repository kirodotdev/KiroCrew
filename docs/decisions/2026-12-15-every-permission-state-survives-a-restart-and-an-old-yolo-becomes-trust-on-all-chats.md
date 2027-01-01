# Every permission state survives an exit the user did not choose, and an old YOLO becomes Trust on all chats

Summary: A restart, update, crash, `kill -9` or reboot keeps every permission state (Approve for me, the owner's Trust marker, own picks, All chats, YOLO scope and per-chat timers); only a user stop clears; an old picker YOLO becomes Trust on all chats with an honest one-time notice (supersedes the 2026-11-18 entry).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-15
Supersedes: 2026-11-18-yolo-and-chat-trust-survive-every-exit-the-user-did-not-choose.md

## Decision

A restart, an update, a crash, `kill -9` and a host reboot keep every permission state: each chat's mode including Approve for me, the owner's own Trust with its owner marker (so it answers the cards it answered before), a chat's own-pick bit, the All chats mode, and YOLO with its scope and each chat's own timer; only a stop the user chose clears what it cleared before; and a live YOLO kept by a release from before YOLO moved to Settings becomes Trust on all chats with a one-time notice that says Trust still shows cards (held rules, irreversible cloud commands, sub-agent cards, deny rules the owner turned on), that the old 6 hour timer no longer applies and that the new YOLO in Settings approves everything.

## Why

- The owner's rulings for the security-modes redesign, restated on the public issue: every permission state survives every exit the user did not choose.
- The team chose Trust on all chats as the move for an old YOLO; the notice must not say nothing changed, because Trust shows cards that YOLO did not.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/50546#issuecomment-7758521847 -- the maintainer's ruling.
- `docs/decisions/2026-11-18-yolo-and-chat-trust-survive-every-exit-the-user-did-not-choose.md`: the rule this extends.

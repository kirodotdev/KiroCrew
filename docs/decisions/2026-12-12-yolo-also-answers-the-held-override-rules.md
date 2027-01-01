# A live YOLO also answers the override cards of the rules held for a person; "Trust all tools" still leaves them to a person

Summary: On a person's dashboard chat, on a turn they sent, a live YOLO also answers the override card of a held rule (a disk or home wipe, `mkfs`, `dd` onto a device, a protected-branch push, a reverse shell) with no card, allowing it once with the same second judgement, hooks, transport floor and audit; "Trust all tools" still leaves those rules to a person, and a refusal with no override card stays refused in every mode (supersedes, in part, the 2026-12-08 entry's held-rule exception for YOLO).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-12
Supersedes: 2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md (in part: its exception that a wipe of the whole disk or home folder, a push the protected-branch rules refuse and a reverse shell keep their card under YOLO; under "Trust all tools" they still keep it)

## Decision

On a dashboard chat the owner drives, on a turn the owner sent, a live YOLO that reaches the chat answers the override card of every held rule (a wipe of the whole disk or home folder, `mkfs`, `dd` onto a device, a push the protected-branch rules refuse, a reverse shell) like any other rule with an override card, allowing the call once with no card and with the same second judgement, PreToolUse hooks, transport floor and audit row naming YOLO, while the chat's own "Trust all tools" still leaves those held rules to a person and every refusal with no override card (a self-guard floor, a governance pin) stays refused in every mode.

## Why

- The owner's words, on 2026-12-12: "YOLO is true YOLO: it allows everything and needs no person, except the pinned denied commands." At 13:22 PST: "YOLO also opens the held list."
- The held set was the one place a live YOLO still stopped a long unattended run for a person.
- Trust stays as the 2026-12-08 entry records it; only YOLO's exception is removed.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/49727#issuecomment-7660343331 -- the maintainer's ruling, restated on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/49727 -- the issue.
- `docs/decisions/2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md`: the exception this narrows.

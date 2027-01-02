# Each deny rule has a scope stop from Normal to YOLO, and by default Trust shows its card

Summary: Each denied-command rule with an override card has a scope stop (Off, Normal, Approve for me, Trust, YOLO): it applies, and its card shows, from Normal up to the stop, and a mode above the stop answers it; Reads counts as Normal; a rule turned on with no stop stops at Trust, so only YOLO skips it; "Set all rules" moves every rule that is on and has a stop after a count confirm; rules with no card, cron, app, channel and teammate turns are unchanged (supersedes, in part, the 2026-12-08, 2026-12-09 and 2026-12-12 entries).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-15
Supersedes: 2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md (its clause that "Trust all tools" answers a deny-rule override card); 2026-12-12-yolo-also-answers-the-held-override-rules.md (YOLO answers a rule only below its stop); 2026-12-09-built-in-denied-command-rules-ship-off-and-owners-turn-them-on.md (a rule's on/off switch becomes its scope slider; built-in rules still ship off)

## Decision

Each denied-command rule that has an override card gets a scope slider in Settings > Security > Denied commands with five stops, Off, Normal, Approve for me, Trust and YOLO: the rule applies in every chat mode from Normal up to its stop, which means its override card shows in that mode and the mode does not answer it, and in a mode above its stop the rule is skipped, which means the mode answers the card as a live YOLO did, with the same second judgement, transport floor and audit row; Reads has no stop of its own and counts as Normal; a rule turned on with no stop of its own stops at Trust (held rules too), so Normal, Approve for me and Trust show its card and only YOLO skips it, and every rule already on reads as Trust; "Set all rules" moves every rule that is on and has a stop at once (a rule left off stays off, except that Off turns them all off), after a confirm that states how many rules change; the collapsed row shows the stop as a short chip and the slider shows when the row is open.

## Why

- The maintainer's ruling for the security-modes redesign: "Deny rules default to the Trust stop: with a rule on, Trust shows its card and no longer answers it. Only YOLO skips it." and "YOLO is true YOLO: it approves everything with no card, deny rules the owner turned on included. The only exceptions are rules set to the YOLO stop and the hard floors."
- Trust users get more cards than before: under the 2026-12-08 entry Trust answered every override card on the owner's own turn except the held rules. An owner who wants the old behaviour moves the rule's stop to Approve for me.
- Unchanged: a rule with no override card (an always-on floor, a governance pin, a self-protection or credential-exfiltration rule, an overlay pattern) has no stop, refuses in every mode and is skipped by "Set all rules"; a cron, app, channel, Slack-linked or teammate turn keeps refusing whatever the stop (the 2026-12-13 cron entry stands); Trust and Approve for me answer only the agent's own call on the owner's own turn, and YOLO every call that follows the chat's mode, as the 2026-12-13 entry on the chat's mode says.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/50546#issuecomment-7758521847 -- the maintainer's ruling on the redesign, Deny rules and YOLO.
- https://github.com/kirodotdev/KiroCrew/issues/50546 -- the issue.
- `docs/decisions/2026-12-13-a-deny-rule-refusal-follows-the-mode-of-the-chat-it-came-from.md`: which turns and calls a mode reaches, unchanged.
- `docs/decisions/2026-12-13-a-refused-cron-run-tells-the-owner-who-can-allow-the-rule-for-that-job.md`: cron, unchanged.

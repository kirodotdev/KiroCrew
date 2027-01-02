# A refusal by an unlocked deny rule follows the mode of the chat it came from, for sub-agents and background turns too

Summary: On a person's dashboard chat, a refusal by an unlocked deny rule follows the chat's mode for the agent, its sub-agents and the chat's background turns: a live YOLO passes it with the same second judgement, transport floor and audit, Normal and Trust show the override card in the chat that started the work, and floors, pins, self-guard rules, app-, channel- and teammate-sent turns and cron are unchanged (supersedes, in part, the 2026-12-08 and 2026-12-12 entries' owner-sent-turn condition).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-13
Supersedes: 2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md (in part: its condition that a live YOLO answers an override card only on a turn the owner sent and only for the agent's own call), 2026-12-12-yolo-also-answers-the-held-override-rules.md (in part: the same condition, restated)

## Decision

When a shell command hits an unlocked deny rule (one with an override card: not a floor, a governance pin, a self-protection or credential-exfiltration rule, or the rm floor on the root or home directory) in a dashboard chat the owner drives, the refusal follows that chat's mode for the main agent, its sub-agents (spawn_run, spawn_sub_agents, native engine sub-agents, ACP sub-sessions) and the chat's background turns (loop and auto-nudge wakes, sub-agent completion turns, work-ledger wakes): under a live YOLO the call runs with the same second judgement, transport floor and audit row as the YOLO pass on the owner's own turn; under Normal and Trust the existing override card shows in the chat that started the work; a backend that cannot tell a child's call from its parent's follows the same rule; and floors, pins, self-guard rules, the rm floor, app-owned, Slack- and channel-linked chats, turns a teammate sent and cron are unchanged.

## Why

- The owner's ruling on 2026-12-13: a child now follows its parent chat's mode, so the child-versus-parent distinction no longer decides anything.
- Under the earlier entries a YOLO chat still stopped on a silent refusal whenever a sub-agent or a background wake hit a rule the owner had turned on, which is the long unattended work YOLO is for.
- "Trust all tools" still answers an override card with no card only for the agent's own call on the owner's own turn; every other call under Trust gets the card.
- Cron is out of scope because a separate owner decision on it is pending.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/50546#issuecomment-7679923706 -- the maintainer's ruling, restated on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/52120 -- the follow-up that brings the card to a spawned sub-agent's hit under Normal and Trust.

# The owner may start every new dashboard chat in Trust, and that Trust counts as owner-set

Summary: Approval Mode for New Chats (`dashboard.default_approval_mode`) offers Trust beside Normal and Reads, still defaults to Normal, reaches only the owner's own plain dashboard chat, and that Trust counts as owner-set (`_trust_owner_set`); other creation paths keep how they start and the policy can still hold Normal.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-12

## Decision

Settings > Chat > Sessions > **Approval Mode for New Chats** (`dashboard.default_approval_mode`) offers **Trust** beside Normal and Reads, still defaults to Normal, and reaches only a plain chat the machine owner starts from the dashboard; a Trust start from it counts as owner-set Trust (`_trust_owner_set`) for that chat, while Bots' chats, Shared Crew teammates, channels including Slack, schedules, apps and agent-opened sessions keep how they start and never get the marker from it, and the `approval_modes` policy can still keep the chat on Normal.

## Why

- The owner's words, on 2026-12-12: "add a default every chat to Trust, because many people use YOLO as this; you look at where it fits best."
- People who turn on YOLO only to stop the per-tool prompts keep the denied commands, held cards and confirm cards that Trust still shows when Trust is their start mode.
- The setting already existed for Normal and Reads, and its RFC planned Trust as a third value of the same key (phase 4), so no new setting or surface is added.
- The owner chose the mode for their own chats, so it answers override cards as the owner's own Trust press does; this changes only the starting mode and adds no limit or power to Trust.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/51728 -- the maintainer's ruling.
- `docs/request-for-change/rfc-default-approval-mode.md`, section 6 and phase 4.
- `docs/decisions/2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md`: the owner-set Trust this start mode counts as.

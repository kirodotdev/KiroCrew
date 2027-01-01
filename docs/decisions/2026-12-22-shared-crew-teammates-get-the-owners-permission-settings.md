# In a session, a Shared Crew teammate gets the owner's permission settings and turn rights; a Bot's chats stay as they are

Summary: While roles are off, in a session (a plain dashboard chat or a conductor chat) an admitted Shared Crew teammate gets the owner's permission settings and turn rights: their turns count as the owner's for YOLO, Trust, Always allow, Approve for me and deny-rule override cards, and they see the All chats pills, the per-chat YOLO row and the trust-default tip; a Bot's chats (`background_tasks.is_bot_slot`), apps, internal callers, remote sessions and cron, channel or app turns are unchanged, and a teammate's actions stay audited as their own (supersedes the 2026-12-12 teammate-turn entry and the 2026-12-08, 2026-12-13 and 2026-12-15 entries, each in part).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-22
Supersedes: 2026-12-12-a-shared-crew-teammates-own-turn-is-not-the-owners-turn.md (in part: for a session only; a Bot's chats keep it, and the crew-scoped session read and the `crew=` dispatch stay the owner's everywhere); 2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md (in part: in a session, "a turn the owner sent" also covers a turn an admitted Shared Crew teammate sent); 2026-12-13-a-deny-rule-refusal-follows-the-mode-of-the-chat-it-came-from.md (in part: a Shared Crew teammate's turn in a session, which now follows the chat's mode as the owner's does); 2026-12-15-each-deny-rule-has-a-scope-stop-and-trust-shows-its-card-by-default.md (in part: a Shared Crew teammate's turn in a session, which now gets the rule's stop as the owner's does)

## Decision

While Shared Crew roles are off, in a session (a plain dashboard chat or a conductor chat) an admitted Shared Crew teammate gets the same permission settings and turn rights as the machine owner: a turn the teammate sends, queues, steers, edits, regenerates or rewinds there counts as the owner's turn for every grant given on the owner's turn, so a live YOLO and the chat's "Trust all tools" answer its deny-rule override cards and confirm-only MCP asks, "Always allow" is offered on its confirm cards, Approve for me stays on and answers it, and a deny rule's scope stop applies to it; the teammate also sees and uses the approval menu's Approve for me row, the "Set all chats" pills, the per-chat YOLO row and the trust-default tip; a Bot's chats keep exactly what they have today (a Bot's own chat, its workers, an app's turn for it, its channels and Bot messaging), what a teammate does is still recorded under the teammate's own identity, and every caller that is not a teammate (an app token, an internal-secret caller, a relayed instance pane, a remote session, and a cron, channel, Slack-linked, app or workflow turn) keeps exactly what it has today.

## Scope: session or Bot

A slot is a Bot's when `kiro_crew.dashboard.background_tasks.is_bot_slot` says so: its mode is `member`, or its session key is a Bot's own thread (`member-<slug>`), an app's turn for a Bot, or a Bot's worker session. A slot that cannot be read counts as a Bot's. Every other slot a person drives from the dashboard (`deny_override.slot_is_owners`) is a session, a conductor chat included. A channel-, Slack-, cron-, app- or workflow-bound slot is neither and is unchanged.

In a session a teammate's "Set all chats" press also sets the owner's new-chat default (`dashboard.default_approval_mode`), as the owner's press does. That default still starts only a plain chat the machine owner starts (`2026-12-12-the-owner-may-start-every-new-chat-in-trust.md`), and a background job's wake (`2026-12-20-a-workers-job-wake-keeps-trust-when-only-its-creator-wrote.md`) keeps what that entry says.

## Why

- The maintainer's ruling, on #56814: "Teammates get the same permission settings as the owner in sessions, including Approve for me."
- The approval menu is meant to look and work the same for everyone in a session. Today a teammate sees an Approve for me row that turns off on their own turns, has no "Set all chats" pills, and gets no card answer from YOLO or Trust (#56814).
- The ruling names sessions, so a Bot's chats keep what they have today.
- The maintainer's request on the code change, verbatim: In a session, a teammate's "Set all chats" press also sets the owner's new-chat default (dashboard.default_approval_mode), as for the owner.
- Identity and audit do not change: a teammate's sends, picks and card answers keep their own principal in the security event log.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/56814#issuecomment-7932962214 -- the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/pull/56894#issuecomment-7941171157 -- the maintainer's request on "Set all chats".
- https://github.com/kirodotdev/KiroCrew/issues/56814 -- the report.
- `docs/decisions/2026-12-12-a-shared-crew-teammates-own-turn-is-not-the-owners-turn.md`: the narrowing this reverses for sessions.
- `docs/decisions/2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md`: the "turn the owner sent" clause this widens in sessions.
- `AUTOSDE.yaml` rule `yolo-and-trust-stay-unbound`: its "a grant that reaches ... a non-owner" finding reads, after this entry, as "a caller who is neither the owner nor, in a session, an admitted Shared Crew teammate". That rule text and the matching line in the root `AGENTS.md` security invariants change with the code, not in this entry's pull request.

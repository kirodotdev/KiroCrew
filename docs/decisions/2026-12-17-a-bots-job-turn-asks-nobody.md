# A Bot's thread gets background jobs, and a turn a job starts there asks nobody

Summary: With the `kas_background_jobs` preview on, a Bot's own thread on its conductor gets KAS background jobs; a turn a job starts there, or a typed turn that reads one, declines every card and elicitation unasked with a notice in the chat and the linked Slack thread, opens no agent question, and takes no Trust, YOLO or Approve for me (supersedes, in part, 2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md and 2026-12-13-a-deny-rule-refusal-follows-the-mode-of-the-chat-it-came-from.md); a plain chat's job turn keeps its card.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-17
Supersedes: 2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md; 2026-12-13-a-deny-rule-refusal-follows-the-mode-of-the-chat-it-came-from.md (each in part: a Bot's job turn, and a typed turn in a Bot's thread that reads one)

## Decision

With the `kas_background_jobs` Feature Preview on, a Bot's own `member-<slug>` thread on its conductor agent gets KAS background jobs; an app's turn for a Bot, a Bot's worker and a Bot on another agent do not. A job starts only from a call that passed the thread's normal approval. A turn KAS starts for a job in a Bot's chat, and a typed turn in that thread whose stream reads such a turn (the owner's own included), asks nobody: every permission card, deny-rule override card and MCP elicitation it would raise is declined, with a notice in the chat and in the Bot's linked Slack thread; an agent question or browser card it would open opens nothing, as when no client is there; and Trust, YOLO and Approve for me do not answer in it. A call the Bot runs without a card runs as usual. A plain chat's job turn keeps its card, and every other turn keeps the superseded entries' rules.

## Why

- Other people write in a Bot's thread, and only a typed message names who may answer a turn's cards. A turn a job starts was typed by nobody, so its cards could only be answered by the owner, for work someone else asked for.
- A typed turn that reads a queued job turn carries that turn's calls, so it takes the same rule; this is the one place where the superseded entries' YOLO and Trust answers no longer apply.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/54950#issuecomment-7822636920 -- the maintainer ruling, stated on the pull request that builds it.
- https://github.com/kirodotdev/KiroCrew/pull/54950#issuecomment-7825354249 -- its correction, naming the entries it supersedes in part.
- `docs/request-for-change/rfc-crew-background-jobs.md` (Revision 2) -- the background-jobs design.

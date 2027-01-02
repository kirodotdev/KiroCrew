# Sub-agents follow their chat's Approve for me

Summary: A sub-agent follows its chat's Approve for me: Kiro Agent judges each of its calls, so a safe call runs without a card, unless it deletes, uploads, sends or stops something or cannot be read, and a call it finds unsafe or is not sure of shows its card; it starts without a card on every harness; on a harness other than Kiro Agent a call that asks shows its card; the judge is a model and can be wrong (supersedes, in part, the two 2026-12-28 entries on a sub-agent's card).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-30
Supersedes: 2026-12-28-a-sub-agent-asks-by-its-open-chats-own-mode-after-a-restart.md and 2026-12-28-a-sub-agent-of-a-sub-agent-asks-by-the-mode-of-the-open-chat-it-started-from.md (in part: only that under Approve for me a sub-agent's call shows a card whatever Kiro Agent says of it)

## Decision

A sub-agent follows its chat's Approve for me. Kiro Agent judges each of its calls. A call it judges safe runs without a card after every check of Kiro Crew, except one that deletes, uploads, sends or stops something and a command that Kiro Crew cannot read. Those calls, and a call it finds unsafe or is not sure of, show their card. Such a sub-agent also starts without a card, on every harness. On a harness other than Kiro Agent nothing judges a call yet, so a call that asks there shows its card.

The judge is a model and can be wrong, as it can be for the chat's own calls. Kiro Crew does not see a step inside a script file, so such a step can run without a card.

Pull request #63039 sets for which starts this holds. Everything that it does not name stays as it was.

## Why

- A user asked why a sub-agent does not take the Approve for me of the agent that started it, and wanted one mode for the main agent and all its sub-agents. The owner's words, 2026-12-30: "It is a miss. will follow up on this."
- Shown that the start card would go away on Kiro Agent only, the owner answered, 2026-12-30 (translated): "The other harnesses must match too."
- The person picked Approve for me so that they do not have to watch the chat. A sub-agent that waits for a card stops the work until they come back, and Trust, the only way around it, checks less than they want.
- Shown two forms, the owner chose this one on 2026-12-31. The other one lets only a call that Kiro Crew knows is harmless run without a card, and shows about three times as many cards.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63046#issuecomment-8236635202 -- the owner's words, with the question they answer. An agent posted this record from the owner's account and says so in it; the owner did not write the comment. The quoted words reached this entry through that agent.
- https://github.com/kirodotdev/KiroCrew/pull/63046#issuecomment-8263213376 -- the two forms and the owner's choice, posted by an agent in the same way.
- https://github.com/kirodotdev/KiroCrew/issues/62995#issuecomment-8234998966 -- the first record of the same words, on the issue.
- https://github.com/kirodotdev/KiroCrew/pull/63039 -- the pull request that builds it.
- https://github.com/kirodotdev/KiroCrew/issues/62995 -- the request.
- https://github.com/kirodotdev/KiroCrew/issues/62776 -- the open request to judge calls on the other harnesses.

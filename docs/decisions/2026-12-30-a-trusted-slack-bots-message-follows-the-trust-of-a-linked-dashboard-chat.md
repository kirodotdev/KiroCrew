# A trusted Slack bot's message follows the Trust of a linked dashboard chat

Summary: In a dashboard chat linked to a Slack thread, a message from a bot on `slack.trusted_bot_ids` starts a turn that follows the chat's Trust, and so does the turn at the end of a background job it started, with no approval card added; it covers those bots in a linked dashboard chat and nothing else, and with the Shared Crew preview on the job-end turn takes no grant, as before.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-30

## Decision

In a dashboard chat that is linked to a Slack thread, a message from a bot on `slack.trusted_bot_ids` starts a turn that follows the chat's Trust. The turn at the end of a background job which that turn started follows it too. No approval card is added.

It covers a bot on that list in a linked dashboard chat and nothing else. No other Slack sender gets a grant from it. With the Shared Crew preview on, the turn at a job's end takes no grant after someone other than the owner wrote in the chat, as before. A Slack thread without a linked chat stays as it is: while a job there may be left from a turn that someone other than the owner opened, the turn at the job's end takes no grant.

The cost the owner accepts: whoever controls such a bot can run ordinary calls in that chat without the owner's click.

## Why

- The owner puts a bot on the list by hand, links the thread to the chat and switches Trust on for that chat.
- The chat works this way today, with the Shared Crew preview off. A review asked for a stricter rule in the job-end turn of the chat alone, which would refuse there what the bot's own turn a moment before was allowed to do.
- Only the owner adds an approval card (`2026-12-22-only-the-owner-adds-an-approval-card.md`), and the owner chose to add none here.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/62259#issuecomment-8216732142 -- the decision. The owner answered the question on a card of their own dashboard. An agent posted this record in English from the owner's account and labelled it as an agent's; the owner did not write the comment.
- https://github.com/kirodotdev/KiroCrew/pull/62259 -- the pull request whose review raised the question.
- `docs/decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md` -- what Trust answers in every kind of session.

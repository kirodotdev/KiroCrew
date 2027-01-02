# A wake-up that a listed Slack sender's turn sets follows the chat's Trust

Summary: On a Bot connected to Slack through a channel server, a wake-up the Bot sets for its own chat in a turn that a listed sender's proven live message started follows the chat's Trust when it runs, as that turn did, with no card for an ordinary call; a sender the 2026-12-18 to 2026-12-23 entries keep untrusted still sets a wake-up that asks.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-28

## Decision

On a Bot connected to Slack through a channel server, a wake-up that the Bot sets for its own chat, in a turn that a listed sender's proven live message started, follows the chat's Trust when it runs, as that turn did, so its ordinary tool calls show no approval card.

How the pull request applies it, which the owner was not asked about in detail: the wake-up gets what that turn has and no more. It follows the chat's Trust, a live YOLO and the saved "Always allow" patterns as they are when it runs. Override cards, confirm-only asks and Approve for me are not answered on it. A sender whom the decisions of 2026-12-18 to 2026-12-23 keep untrusted sets a wake-up that asks, and under the `--approval yolo` launch grant every such wake-up asks.

## Why

- The Slack turn ran on the chat's Trust with no card. The wake-up it set came one minute later as an untrusted turn, and its card showed only in the dashboard, so a person in Slack saw nothing happen.
- The 2026-12-18 entry says which Slack messages follow the chat's approval settings. No entry said what a wake-up of such a turn does. This entry adds that and replaces none of them.
- An MCP event wake carries text that a server wrote, so it stays untrusted, as the 2026-12-18 entry says.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/61811#issuecomment-8171151327 -- the decision. The owner made it in a chat with an agent. The agent posted this record in English from the owner's account and labelled it as an agent's; the owner did not write the comment.
- https://github.com/kirodotdev/KiroCrew/issues/61811 -- the bug it answers.
- `docs/decisions/2026-12-18-a-listed-senders-live-slack-message-to-a-channel-server-bot-follows-the-chats-approval-settings.md` -- the decision it extends.

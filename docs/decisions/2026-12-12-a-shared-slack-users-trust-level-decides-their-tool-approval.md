# A shared Slack user's trust level decides their tool approval

Decided by: Jacob Largent (repository owner's delegate, @JLargent42); to be restated by a maintainer on this pull request
Date: 2026-12-12
Supersedes: `docs/decisions/2026-11-28-a-conductor-thread-admits-every-shared-slack-user.md`, for the `chat` level only

## Decision

The owner sets a trust level for each Slack shared user (`slack.shared_access.trust`
for everyone on the list, `slack.shared_access.trust_by_user` per person):

- `prompt`, the default: on a turn Slack answers itself (a DM, a mention or a
  plain thread), every tool call asks for approval, even under
  `agent.approval_mode` `auto` or the owner's `!yolo`, and the shared user answers
  their own prompt. Their own `!trust` covers only their own turns in that thread.
- `owner`: they run under the owner's approval mode, as before this decision.
- `chat`: no tools; their turn is tool-less, with a minimal prompt, in a session of
  their own.

A Slack thread stays open to every shared user at `owner` and `prompt`, whether a
Conductor runs it or a Bot answers it, exactly as the 2026-11-28 entry records:
their message there runs in that thread's chat under the chat's own approval
settings, so the 2026-11-28 entry's "known and kept" clause holds at both levels
(once the owner puts such a thread on Trust, a shared user's turn in it runs
without asking). The `prompt` rule above does not reach those turns. At
`chat`, a shared user's message in such a thread does not reach that thread's chat,
which runs tools; it is answered by their own tool-less turn instead. A `chat` user
opens no code channel or Conductor thread.

## Why

- With the earlier shape, a listed shared user's tool calls ran without a prompt on
  a default install (`auto`) or under the owner's `!yolo`. The owner chose to make
  that a per-person setting with a default that asks.
- A thread's chat runs the owner's tools under that chat's own approval settings, so
  routing a `chat` user's message there would give tools to a person set to have
  none. Answering them with their own tool-less turn keeps the thread open to them.
- Unchanged: the owner's Trust on a Slack session never covers a shared user's own
  turn there (a thread run by a dashboard chat follows that chat, as above), and a
  shared user cannot change `!yolo` or the approval mode. Trusted bots are not
  shared users.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/51438 -- the pull request that makes
  the change and amends `docs/request-for-change/rfc-slack-shared-access.md`.
- This pull request: a maintainer restates the decision here before it merges.

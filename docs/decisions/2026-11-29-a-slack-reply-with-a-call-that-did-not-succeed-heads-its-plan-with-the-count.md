# A Slack reply message with a tool call that did not succeed heads its plan with how many calls succeeded

Summary: A Slack reply message whose tool-call plan has a call that failed, was refused or was cancelled is titled "`<s> of <n> tool calls succeeded`", sent once right before its stream stops; a message whose calls all succeeded keeps Slack's header. Transport path only.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29

## Decision

On the transport renderer (the default path), when a tool call on a Slack reply
message ends `failed`, `refused`, `cancelled` or `canceled`, that message's
plan is titled "`<s> of <n> tool calls succeeded`" ("tool call" when `n` is 1),
counting the tool-call cards that closed on that message. The title is sent
once, as the last chunk before that message's stream stops. A message whose
calls all succeeded keeps Slack's own header. Outcomes are not relabelled: the
header never says "failed" for a refused or cancelled call, and each card keeps
naming its own outcome. The native path (`messaging.use_transport` set to
false), the dashboard mirror and the code-channel board's own plan are not
covered.

## Why

- The issue asked for per-call accounting in the collapsed group. Since the
  2026-11-24 entry a failed call no longer turns the header red, but it then
  sits under a neutral header until the group is expanded.
- A title sent only when the message stops never shows a finished-sounding
  count over a message that is still streaming.
- A message whose calls all succeeded sends exactly what it sent before.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/21596#issuecomment-7251101413 --
  the maintainer's decision.
- https://docs.slack.dev/reference/methods/chat.appendStream -- the
  `plan_update` chunk retitles a plan.
- https://github.com/kirodotdev/KiroCrew/pull/40302 -- a live measurement that a
  `plan_update` title sent last before the stop outlives the stream.

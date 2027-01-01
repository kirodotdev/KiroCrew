# A Bot's own chat gets the conductor context cap, on by default, and a Bot's worker follows the worker cap

Summary: A Bot's own chat (`kirocrew-mate-conductor`) is trimmed by the conductor context cap under `session.context_cap`, on by default, its wakes included; a Bot's worker (`kirocrew-mate-worker`) follows `session.worker_context_cap`; `reset_conversation` stays refused on a Bot's gateway-started turns.
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-13

## Decision

A Bot's own KAS chat (`kirocrew-mate-conductor`) is trimmed by the conductor context cap exactly as a goal conductor's is, under `session.context_cap` (on by default, 200K tokens, cold cache only), on every dashboard turn in that chat, its Heartbeat, check-ins and worker reports included; a Bot's worker (`kirocrew-mate-worker`) follows `session.worker_context_cap` exactly as a plain worker does; this stands beside `2026-11-22-a-bots-heartbeat-cannot-reset-its-conversation.md`, which is unchanged: the model's `reset_conversation` stays refused on a turn the gateway starts in a Bot's chat.

## Why

- A Bot's chat was outside every cap and grew to a median of 565K tokens (max 794K) at about 8.7 credits a turn, against 169K and 3.2 for a plain conductor, over four days of one install's token records.
- The trim is the gateway's action at a turn start, on a cold cache only, when the next request writes the whole cache again anyway; the model does not choose it, and it keeps a seed (the trim note, the session-ledger snapshot, tool-result pointers and the newest messages) where a reset keeps nothing.
- Everything a Bot's owner set lives outside the KAS conversation (its Soul, rules, goals, memory store, schedules and linked thread) and is read again into the new session, as on any cold start.
- The owner chose on by default over the opt-in switch RFC #50378 proposed, so no install has to find a setting to stop paying for it.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/52118#issuecomment-7679967232 -- the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/52083 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/50378 -- the opt-in RFC this replaces, whose risk analysis the PR reuses.

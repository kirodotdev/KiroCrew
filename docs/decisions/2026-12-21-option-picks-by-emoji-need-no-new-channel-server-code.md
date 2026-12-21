# Option picks by emoji need no new channel-server code

Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2026-12-21

## Decision

No new code is added for picking a Bot's offered choice by emoji. The Bot adds the option emoji to its own message with its reaction tool, and a person's pick reaches it as a reaction event (an inbound `(reaction)` line).

## Why

- Said at the time: the existing reaction tool and reaction intake already cover it.

## Evidence

- Slack, channel `C0CL25BP882`, message `1797824462.305719` (Zezhen Xu, 2026-12-21).
- Slack, channel `C0CL25BP882`, message `1797824785.365619` (Zezhen Xu): the request to record these rulings.
- The pull request that adds this entry, where a maintainer restates the decision (README rule 4).

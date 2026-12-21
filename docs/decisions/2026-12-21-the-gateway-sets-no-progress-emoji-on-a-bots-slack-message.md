# The gateway sets no progress emoji on a Bot's Slack message

Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2026-12-21

## Decision

The gateway adds no automatic progress reactions (taken, running, done) to a Slack message a Bot is working on. The Bot shows progress itself: by reacting on the person's message, or in plain words. A person can also ask the Bot how the work is going.

## Why

- The maintainer's words: "this is not how human works". Progress is the Bot's own act, as a person would show it.

## Evidence

- Slack, channel `C0CL25BP882`, message `1797824506.580779` (Zezhen Xu, 2026-12-21).
- Slack, channel `C0CL25BP882`, message `1797824196.087179` (Zezhen Xu): "this is not how human works".
- Slack, channel `C0CL25BP882`, message `1797824943.216699` (Zezhen Xu): the Bot shows progress itself, by a reaction or in words.
- Slack, channel `C0CL25BP882`, message `1797824785.365619` (Zezhen Xu): the request to record these rulings.
- The pull request that adds this entry, where a maintainer restates the decision (README rule 4).

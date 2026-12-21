# A Bot on a Slack channel server gets no bot-to-bot setting

Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-20

## Decision

No per-Bot setting for messages from other bots (deny, allow or ask the owner, with a hop limit) is built. What another bot's post does stays as the channel server already handles it.

## Why

- Said at the time: the maintainer dropped the setting after it was proposed on 2026-12-20.

## Evidence

- Slack, channel `C0CL25BP882`, message `1797792269.684879` (Joe Guo, 2026-12-20).
- Slack, channel `C0CL25BP882`, message `1797824785.365619` (Zezhen Xu): the request to record these rulings.
- The pull request that adds this entry, where a maintainer restates the decision (README rule 4).

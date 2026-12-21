# A Bot on a Slack channel server receives every message its server gets, with no mention-only filter by default

Decided by: Zezhen Xu (maintainer, @CrysisDeu), after a call with Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-21

## Decision

A Bot connected to Slack through a channel server receives every message the Slack MCP server gets from a sender its `allow_senders` hears, unfiltered: there is no mention-only default. Mention-only intake may come later only as an opt-in option per Bot. How much control to offer (an admin's Slack app scopes, per-Bot delivery) and whether Bots subscribe through MCP events are left to a later design talk with Joe Guo and Bolin Chen.

## Why

- Said at the time: the maintainers chose to keep every message reaching the Bot and leave filtering to a later, opt-in design, rather than make mention-only the default. A request to make mention-only the default was dropped.

## Evidence

- Slack, channel `C0CL25BP882`, message `1797822435.271279` (Zezhen Xu, 2026-12-21): the decision after the call with Joe Guo.
- Slack, channel `C0CL25BP882`, message `1797820972.116159` (Zezhen Xu): mention-only only as a later opt-in per Bot.
- Slack, channel `C0CL25BP882`, message `1797824785.365619` (Zezhen Xu): the request to record these rulings.
- The pull request that adds this entry, where a maintainer restates the decision (README rule 4).

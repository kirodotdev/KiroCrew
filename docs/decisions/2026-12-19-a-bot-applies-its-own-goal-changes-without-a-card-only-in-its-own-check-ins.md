# A Bot applies its own goal changes without a card only in its own check-ins

Summary: A Bot applies its own goal text or milestone change without the owner's card only when the owner lists `goal` or `key_results` in `agents.<name>.self_apply` in `config.json`, and only in one of its own check-ins (the Heartbeat, or a daily, weekly or monthly check-in) that no other text was steered into; every other turn keeps the card, and `capabilities.bot_self_apply` (on outside LTS, off in the LTS baseline) can turn it off.
Decided by: Ray Xu (maintainer, @buluoray)
Date: 2026-12-19

## Decision

A Bot applies its own goal text or milestone change without the owner's card
only when its owner lists `goal` or `key_results` in `agents.<name>.self_apply`
in `config.json`, and only in one of its own check-in turns (the Heartbeat, or
a daily, weekly or monthly check-in) that no other text was steered into. Every
other turn keeps the card: one a person sent, a sub-agent result, a goal-setup
nudge, an app's wake, or a steered check-in. The owner's config entry is the
consent; no route, card or Bot tool writes it. The policy row
`capabilities.bot_self_apply` is on by default outside LTS and off in the LTS
baseline, so an organisation policy can turn it off for every Bot.

## Why

The maintainer ruled on 2026-12-19, in answer to the review of the pull request
below, that the skip is limited to the Bot's own check-ins and that the owner's
opt-in in `config.json` is the consent, and restated it on the pull request.

## Evidence

- Maintainer ruling on the pull request: https://github.com/kirodotdev/KiroCrew/pull/55617#issuecomment-7871831926
- Pull request: https://github.com/kirodotdev/KiroCrew/pull/55617
- Issue: https://github.com/kirodotdev/KiroCrew/issues/55594

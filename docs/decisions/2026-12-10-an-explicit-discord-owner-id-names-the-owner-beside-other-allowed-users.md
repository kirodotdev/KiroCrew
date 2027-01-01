# An explicit `discord.owner_id` that is also allow-listed names the Discord owner beside other allowed users

Summary: A channel's explicit owner setting (for Discord, an opt-in `discord.owner_id` that is also in `discord.allowed_user_ids`) names its owner beside other allowed users, read through `owner_direct_target`; with no setting `sole_direct_target` holds unchanged, and a set owner who is not allow-listed names nobody. Supersedes the 2026-11-08 owner entry in part
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-10
Supersedes: 2026-11-08-a-channel-names-its-owner-only-from-one-configured-dm.md (in part: a channel with an explicit owner setting; with none set, that entry holds unchanged)

## Decision

A channel's explicit owner setting, read through `messaging.transport.owner_direct_target` (for Discord, an opt-in `discord.owner_id` that is also in `discord.allowed_user_ids`), names that channel's owner even when other users are allowed; with no setting, `sole_direct_target` names the owner exactly as before, and a set `owner_id` that is not allow-listed names nobody.

## Why

- The maintainer's words on the pull request: "An explicit, opt-in
  `discord.owner_id` that is also in `discord.allowed_user_ids` names the
  Discord channel's owner, beside other allowed users. With `owner_id` unset,
  the rule recorded in
  `docs/decisions/2026-11-08-a-channel-names-its-owner-only-from-one-configured-dm.md`
  holds unchanged."
- The same comment: "This ruling also covers the widening of the owner-only
  gates that follows from it: `!sessions` / `!bot`, the session-control
  owner-DM check, the proactive owner DM and bridged-approval replies accept
  the named owner."
- The 2026-11-08 entry is about inference: availability must not pick the
  owner, and owner inference lives in one shared place. An explicit setting
  infers nothing, admits nobody who is not already allowed, and is read in
  that same shared helper. Slack already names its owner this way with
  `owner_id`.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/42770#issuecomment-7599983477 --
  the maintainer ruling.
- https://github.com/kirodotdev/KiroCrew/pull/42770 -- the pull request that
  adds `discord.owner_id` and `owner_direct_target`.

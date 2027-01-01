# The chat's "Sign in to Kiro Crew once" card shows only when the next chat needs a Kiro Crew sign-in

Summary: The chat's "Sign in to Kiro Crew once" card shows only when the next chat would fail without a Kiro Crew sign-in; while chats run on the Kiro CLI sign-in the chat shows no card, and Settings keeps offering the sign-in that moves new chats to the built-in engine (supersedes, in part, 2026-11-25-the-kiro-account-tab-says-when-a-sign-in-moves-new-chats-to-the-built-in-engine.md: its Settings sentence stands).
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-02
Supersedes: 2026-11-25-the-kiro-account-tab-says-when-a-sign-in-moves-new-chats-to-the-built-in-engine.md (in part: "the chat's "Sign in to Kiro Crew once" card is unchanged", for a host whose chats run on the Kiro CLI sign-in; the Settings sentence stands as written)

## Decision

The "Sign in to Kiro Crew once" card above the chat box shows only when the next chat would fail without a Kiro Crew sign-in; while chats run on the Kiro CLI sign-in and a Kiro Crew sign-in would only move new chats to the built-in engine, the chat shows no card, and Settings > Kiro account and Settings > Agent Harness keep offering that sign-in.

## Why

- The maintainer said: "I don't think the card shall always stays (Here we are saying the login card, right?), and it shall only appear when we really need users to login."
- On stable 0.14.0 a person signed in through Kiro CLI, whose chats worked, saw the card on every chat, could not tell what it wanted, and had no way to dismiss it short of a sign-in or a saved Engine choice.
- For some of them the sign-in the card opens then failed, so the card led a working setup into an error.
- The card still shows when the next chat would run on the built-in engine with no usable Kiro Crew sign-in, because that chat would fail.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/46160 -- the pull request that adds this entry and makes the change; its description, opened from the maintainer's account by his agent on his order, quotes the ruling.
- https://github.com/kirodotdev/KiroCrew/issues/46071 -- the report from stable 0.14.0, and the maintainer answer that hiding the card needs a maintainer's design sign-off.
- https://github.com/kirodotdev/KiroCrew/issues/42267#issuecomment-7163440005 -- the maintainer decision the replaced clause records.
- https://github.com/kirodotdev/KiroCrew/pull/39998 -- the pull request that added the card.

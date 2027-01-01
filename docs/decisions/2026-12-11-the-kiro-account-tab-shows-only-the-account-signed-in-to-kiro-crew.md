# Settings > Kiro account shows only the account signed in to Kiro Crew

Summary: On any harness but Kiro CLI, Settings > Kiro account is about the account signed in to Kiro Crew only: with none stored it shows the plain "Sign in to Kiro" chooser, with no Kiro CLI account in the header, no "Using your Kiro CLI sign-in" note and no Credits card; a `KIRO_API_KEY` the built-in engine signs in with counts as Kiro Crew's sign-in (supersedes the Settings sentence of the 2026-11-25 Kiro account tab entry).
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-11
Supersedes: 2026-11-25-the-kiro-account-tab-says-when-a-sign-in-moves-new-chats-to-the-built-in-engine.md (the Settings sentence, which the 2026-12-02 chat sign-in card entry left standing: the "Using your Kiro CLI sign-in" line, its "You don't need to sign in here" and its sentence that a sign-in moves new chats to the built-in engine)

## Decision

On any harness but Kiro CLI, Settings > Kiro account is about the account signed in to Kiro Crew only: with no sign-in stored in Kiro Crew it shows the plain "Sign in to Kiro" chooser, with no Kiro CLI account in the header, no "Using your Kiro CLI sign-in" note and no Credits card, and a `KIRO_API_KEY` the built-in engine signs in with counts as Kiro Crew's sign-in, so its Credits still show.

## Why

- The maintainer's comment: "the page reads as if Crew were signed in when it is not, and mixes two accounts on one page."
- Asked for by Kyle in Slack on 2026-12-10 after a mockup of the page with and without the Kiro CLI account.
- Unchanged, in the maintainer's words: "which sign-in a session uses (chats in this state still run on the Kiro CLI sign-in and spend its credits); the corner avatar, the top-bar credits chip and the Kiro Agent row on Settings > Agent Harness; and the Kiro CLI harness page."
- `2026-11-29-a-kiro-api-key-sign-in-shows-the-balance-of-the-keys-account.md` is not changed: the key account's balance still shows on this page.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/50886#issuecomment-7604921471 -- the maintainer's decision on the pull request that adds this entry, posted from his account by his agent on his order.
- https://github.com/kirodotdev/KiroCrew/pull/50886 -- the pull request that adds this entry and makes the change.
- https://github.com/kirodotdev/KiroCrew/pull/50881 -- the pull request that took the two-accounts notice off the same card.
- https://github.com/kirodotdev/KiroCrew/issues/50870 -- the issue.
- https://github.com/kirodotdev/KiroCrew/issues/42267#issuecomment-7163440005 -- the maintainer decision the replaced entry records.

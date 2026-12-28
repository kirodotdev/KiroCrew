# Kiro Crew copies the kiro-cli sign-in into its own once per install

Decided by: buluoray (maintainer)
Date: 2026-12-27
Supersedes: 2026-12-17-kiro-crew-runs-only-its-own-kas-engine-and-drops-kiro-cli.md (in part: "a user who only signed in to kiro-cli signs in to Kiro Crew once"); 2026-12-02-the-chat-sign-in-card-shows-only-when-the-next-chat-needs-a-kiro-crew-sign-in.md (in part: the card's title, now "Sign in to Kiro Crew to chat"; when it shows stands, and it shows only in a chat that runs on Kiro Agent)

## Decision

At gateway start, once per install, Kiro Crew copies the renewable AWS sign-in that kiro-cli on the same computer signs in with into its own sign-in, with no button and no browser: only while Kiro Crew's sign-in store has never held a sign-in (the store file never existed and no sign-in or sign-out was ever recorded), only on the default data home, only where a new Kiro Agent chat would otherwise need a sign-in, and never for a portal an edition manages; after a sign-out, or once it has copied, it never copies again; the machine owner then sees one closable banner, "Signed in with your Kiro CLI account (<company host or AWS Builder ID>).", with **Switch account**, which never comes back once closed; and the chat's sign-in card is titled "Sign in to Kiro Crew to chat" and shows only in a chat that runs on Kiro Agent.

## Why

- A user who reaches the dashboard only from a phone cannot finish the browser sign-in, so since the engine change they cannot chat at all (#59304). The upgrade is a restart, so the copy reaches them with no step.
- kiro-cli on that computer often already holds a renewable sign-in for the same person.
- Once, keyed to the store's own history, so a sign-out in Kiro Crew is never undone and kiro-cli's later account switches never move Kiro Crew's account.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/59342 -- the pull request that adds this entry and implements it.
- https://github.com/kirodotdev/KiroCrew/issues/59304 -- the report.

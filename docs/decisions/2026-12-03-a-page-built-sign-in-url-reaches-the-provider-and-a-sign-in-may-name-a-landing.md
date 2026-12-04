# A page-built sign-in URL reaches the provider, and a sign-in may name a landing URL

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-03
Supersedes: 2026-12-02-the-agent-browser-signs-in-without-a-domain-list.md, 2026-12-02-a-page-that-moves-itself-signs-the-listed-host-it-lands-on.md, 2026-12-01-a-page-request-signs-the-listed-origin-it-names.md

## Decision

When a page, or a host off both domain lists, built the sign-in URL, an edition's `sign_in_for_origin` gets that URL with `target.reason == "page_request"` instead of an empty one, and runs it only when its redirect names that same origin, otherwise starting at the origin as before; and for a sign-in whose result is a one-time value in the URL (an `id_token` or an OAuth `code`), an `ok` answer may name a `landing` URL, which the tab opens only on the origin's host or a host the agent's op asked for, through the caller's URL gate, with its `id_token`, `code` and `state` values masked in what the op returns (the value still lands in the tab's address bar and history, as in any browser). Kept as they are: the browser never opens the sign-in hosts itself, no domain list is restored, and no cookie is copied from the person's own sign-in into the browser.

## Why

- It replaces, in part, the superseded entries' rule that a page-built sign-in URL is never handed to the provider and that only a listed host's own 3xx URL is; the rest of each stands.
- Consoles whose page script starts its own sign-in, or whose sign-in result is a one-time value in the URL with no server cookie, never opened signed in for the agent.
- The owner approved both changes and accepted the security change they make.

## Evidence

- The owner's ruling, on record: [#46774](https://github.com/kirodotdev/KiroCrew/issues/46774#issuecomment-7389394114) (2026-12-03, @bolichen97).

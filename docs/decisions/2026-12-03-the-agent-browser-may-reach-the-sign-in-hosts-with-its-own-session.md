# The agent's browser may reach the sign-in hosts with its own sign-in session

Summary: Requests to an edition's sign-in hosts go on in Kiro's own Chromium and its bulk `cookies()` may seed the person's own sign-in session there; the background signer goes first, a site it cannot sign falls back to the browser's own session, an unusable session shows a static page naming the site and what to do, once, and a site behind a sign-in proxy on the same host gets a second, different sign-in in the window and one more re-open. Supersedes the 2026-12-02 no-domain-list entry's rule that the sign-in host is never reached, and the 2026-12-01 page-request and 2026-12-02 page-move entries' rule that a page's own request to a sign-in host is failed, and the page-move entry's rule that a navigate re-opens again only for a new host.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-03
Supersedes: 2026-12-02-the-agent-browser-signs-in-without-a-domain-list.md, 2026-12-01-a-page-request-signs-the-listed-origin-it-names.md, 2026-12-02-a-page-that-moves-itself-signs-the-listed-host-it-lands-on.md

## Decision

In Kiro's own Chromium, requests to an edition's declared sign-in hosts go on instead of being failed, and the edition's bulk `cookies()` may seed the person's own sign-in session there (both domain lists still apply; the person's own browser is never touched; no cookie value is printed, logged or audited). The background signer still takes a main-frame bounce first. When it cannot sign a site, the page opens once more and that tab's bounces go on, so the browser signs in with its own session. When this machine's own session is not usable, the tab shows a static page naming the site and what to do, and the agent gets the same note, once per window. A site whose own sign-in sits behind a sign-in proxy on the same host is signed twice inside the 30 s re-sign window, once for each different sign-in (another sign-in host, path, `client_id` or `redirect_uri`), at most two a window, and the agent's `navigate` opens the page once more for the second; the same sign-in again is still a loop, and the re-open cap still holds. Everything else of the superseded entry stands: no domain list narrows which host the signer signs, the signer starts at the host's own origin, its cookies are host-only, and the switch, the caller's URL gate and the governance ceiling are read before and after it answers.

## Why

- Sites the background signer cannot sign stopped on the browser's own "blocked" error page, with no way to sign in at all.
- It replaces only the rule that the sign-in host is never reached and that the sign-in session never enters the browser, and with it the rule of the 2026-12-01 page-request and 2026-12-02 page-move entries that a page's own request to a sign-in host is failed (it now goes on; its named origin is still signed as before); the rest of each superseded entry stands.
- The owner accepted that the agent's browser holds the person's own sign-in session, as it did before the per-origin signer.
- The second sign-in per window replaces the 2026-12-02 page-move entry's rule that a `navigate` re-opens again only when a host not signed before the last re-open signed during it: without it, a site behind a sign-in proxy loops on its own second sign-in.

## Evidence

- The owner's ruling, on record: [#46774](https://github.com/kirodotdev/KiroCrew/issues/46774#issuecomment-7392877603) (2026-12-03, @bolichen97).
- The owner's ruling on the second sign-in per window, on record: [#46774](https://github.com/kirodotdev/KiroCrew/issues/46774#issuecomment-7403104694) (2026-12-03, @bolichen97).

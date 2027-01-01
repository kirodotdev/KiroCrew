# A page that moves itself signs the listed host it lands on

Summary: A tab's main frame that moves itself to a host the agent did not name and is sent to sign in there is signed for that host, when the edition has `page_request_origin` and the host passes both domain lists, the URL gate and the ceiling, starting at the origin with no page-built sign-in URL; a page request's sign during the agent's `navigate` re-runs it, again only after a re-open during which a new host signed, at most three times within the sign-in budget, and the request itself is never re-sent. Its domain-list condition is superseded by the 2026-12-02 no-domain-list entry.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-02

## Decision

In the agent's browser, when a tab's main frame moves by itself (a script, a meta refresh, a `location` change, a link) to a host the agent did not ask for, and that host sends it to a sign-in host, an edition that has the optional `page_request_origin` provider method may sign that host for itself. The host must be `https`, in the edition's domain list and in `browser.credentials.domains`, not a sign-in host, and pass the caller's URL gate and the governance ceiling. The provider gets the sign-in URL only when that host's own HTTP redirect named it; when the page itself went to the sign-in host, the page built that URL, so the provider gets none and starts its own sign-in at the origin. A frame that moves itself is still blocked only. The public default build has no such method, so nothing changes there.

A page's own request to a sign-in host is still failed and never re-sent. When the sign it starts lands while the agent's `navigate` runs, that navigate opens its page again, through the same judged re-open (URL gate, commit wait) a document sign already uses. A navigate re-opens again only when a host not signed before the last re-open signed during it, at most three times, and only within the route's existing sign-in time budget, so a chain such as a host, the host its page moves to, and that page's API host loads in one navigate and never loops. A sign the re-opened page starts within 3 s of its load still counts.

## Why

- A console that the agent opened on one listed host moved itself to another listed host and stayed on its sign-in screen, because only the hosts the agent named, or an HTTP redirect of its own request led to, were signed.
- A console that asks for its user once at start, and never again, showed default data whenever its API host was signed after that first call.
- Re-sending the page's request was tried and rejected: after its cross-origin redirect to the sign-in host, Chromium sends the replayed request with `Origin: null`, which the console's API refuses.
- The owner accepted that a page in the agent's browser can choose which listed host is signed, the trust the 2026-12-01 page-request decision already gives a page's own request.

## Evidence

- The owner's ruling, on record: [#46287](https://github.com/kirodotdev/KiroCrew/issues/46287#issuecomment-7359995716) (2026-12-02, @bolichen97), item 1, and item 2 as replaced in [the follow-up](https://github.com/kirodotdev/KiroCrew/issues/46287#issuecomment-7360710919), both refined in [the next one](https://github.com/kirodotdev/KiroCrew/issues/46287#issuecomment-7362464201).
- Extends [2026-12-01](2026-12-01-a-page-request-signs-the-listed-origin-it-names.md).

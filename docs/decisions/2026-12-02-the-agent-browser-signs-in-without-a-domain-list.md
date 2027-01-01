# The agent's browser signs a site in without a domain list

Summary: A per-origin sign in the agent's browser is not narrowed by the edition's `domains()` or `browser.credentials.domains`; the sign-in host stays unreachable, the provider starts at the host's own origin with no page-built sign-in URL, cookies stay host-only, and the switch, URL gate and ceiling still apply; the lists still scope the bulk cookie pull and the sweep. Supersedes the domain-list condition of the 2026-12-01 page-request entry and of the 2026-12-02 page-move entry.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-02
Supersedes: 2026-12-01-a-page-request-signs-the-listed-origin-it-names.md, 2026-12-02-a-page-that-moves-itself-signs-the-listed-host-it-lands-on.md

## Decision

When the agent's browser signs one origin in through an edition's `sign_in_for_origin` (a host that sends the tab to a sign-in host, a host the page moved to by itself, or the origin a page's own request names), no domain list narrows which host may be signed: neither the edition's `domains()` nor `browser.credentials.domains`. These stay: the sign-in host is never reached; the host must be `https`; the provider starts at the host's own origin and is never handed a sign-in URL the page built; each cookie is written host-only for that origin; and the sign-in switch, the caller's URL gate and the governance ceiling are read before the provider is asked and again once it answers. The two lists still scope the bulk cookie pull and the sign-in-host sweep, and decide whether a host's own HTTP redirect to the sign-in host is handed to the provider as it is: for a host off both lists, that host wrote the URL itself, so the provider gets none and starts at the origin, and a provider that cannot start at an origin signs no such host. The public default build has no sign-in provider, so nothing changes there.

## Why

- It replaces only the domain-list condition of both superseded entries; the rest of each stands.
- On real consoles no host was ever refused by the domain lists; every refusal came from hosts the guard did not follow, so the lists added friction without stopping anything observed.
- The provider starts at the host's own origin, and its sign-in service answers only for the sites it serves, so a host that is not one of them gets nothing.
- The owner accepted that a page in the agent's browser can choose which host is signed for itself.

## Evidence

- The owner's ruling, on record: [#46287](https://github.com/kirodotdev/KiroCrew/issues/46287#issuecomment-7359995716) (2026-12-02, @bolichen97), item 3.

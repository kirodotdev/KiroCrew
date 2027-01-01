# The edition may answer the browser's own step at its sign-in service

Summary: When the signer cannot sign a tab's step to a sign-in host (one a sign-in host's redirect named, or the site's own move), an edition with `sign_in_hop` may answer it and the browser finishes the chain itself; with `sign_in_fetch` it may answer a page's own request for a result issued to that page's host; any other answer lets the request go on
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-05

## Decision

In Kiro's own Chromium, an edition whose provider has the optional `sign_in_hop(hop_url)` may answer a tab's main-frame `GET` to a sign-in host that the background signer did not sign, and the tab is redirected to the callback it returns; the browser finishes the rest of the chain itself. That covers a step a sign-in host's own server redirect named (an identity provider's authorize step, or its own login page when the browser holds no session it accepts) and a move the site made itself, by its own redirect or its page's script. A step a sign-in host named may return to a sign-in host, a host whose own redirect led the tab there, the page it showed before or a host its op asked for; a move the site made may return only to that site. Never a posted form, a tab the person holds or one no chat owns, and only with the sign-in switch on and the ceiling allowing browsing; the callback must be `https` and pass the caller's URL gate, read again after the answer. At most six steps per tab in 30 s, so a sign-in that passes an identity provider twice and then its app finishes.

An edition whose provider also has the optional `sign_in_fetch(url, origin)` may answer a page's own `fetch` or XHR `GET` to a sign-in host, which the browser's own session would have answered. It is asked only when the request's `Origin` is the page the tab shows, its URL carries exactly one `https` `redirect_uri` on that page's own host, the caller's URL gate allows that page and the person does not hold the tab; the answer is served `200`, readable by that origin only, and the gate and the shown page are read again after it answers. The provider must answer only a result issued to that host. A page therefore gets only what its own signed-in session would have given it.

Any other answer, or none, lets the request go on as the 2026-12-04 entry says. The background signer's 30 s re-sign window for a site host is kept per tab and op, not per host alone: a second bounce of the site in the same op goes on to the browser's own sign-in, while the agent's next `navigate` of the site, or another tab, is asked again, at most three tabs' ops per host a window. No request is refused and no domain list narrows it. The public default build has no provider, so nothing changes there.

## Why

- The owner's principle: every site that works on 0.13 must work on 0.14, and the edition signs when it can, else the browser's own session. On machines whose sign-in session is no longer accepted from the browser's seeded cookie, sites the background signer cannot sign stopped at the identity provider's own sign-in page.
- The owner ruled the step a general rule with no site names: any main-frame landing on the sign-in service without a session it accepts may be answered, including a site's direct move there. Single-page sites that ask the sign-in host for their token from script stopped the same way, so their request is covered too, bound to the page's own host.
- A site the signer was asked about once was skipped for every later open within 30 s, from any tab, so a repeat open also ended at the identity provider's page.
- It adds to `2026-12-04-the-agent-browser-sign-in-guard-assists-and-never-refuses.md` and replaces none of it: the bounce still goes on to the sign-in host, and only the later step or the page's own request may be answered by the edition instead of the seeded session.

## Evidence

- The owner's rulings, on record: [#48006](https://github.com/kirodotdev/KiroCrew/issues/48006).

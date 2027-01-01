# A page-built sign-in URL may start its own origin's sign-in, and a sign-in may land the tab on its result

Summary: A sign-in URL a page (or a host off both lists) built reaches `sign_in_for_origin` marked `page_request`, run only as that origin's own sign-in; an `ok` answer may name a `landing` URL the tab opens only on the origin's host, a host the op asked for or the page the tab showed, through the URL gate and only in the tab that started a shared sign, its one-time value shown to the agent like any URL, never masked, and never written to the audit log; a page's own request still gets an empty URL. Supersedes the page-built-URL rule of the 2026-12-02 no-domain-list and page-move entries.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-03
Supersedes: 2026-12-02-the-agent-browser-signs-in-without-a-domain-list.md, 2026-12-02-a-page-that-moves-itself-signs-the-listed-host-it-lands-on.md

## Decision

In the agent's browser, when a page (or a host off both domain lists) built the sign-in URL a sign starts from, the edition's `sign_in_for_origin` gets that URL with `target.reason == "page_request"` instead of an empty one, and runs it only as that origin's own sign-in; otherwise it starts at the origin as before. An `ok` answer may also name a `landing` URL for a sign-in whose result is a one-time value in the URL: the tab opens it at the re-open only on the origin's host, a host the agent's op asked for or the page the tab showed before it moved, through the caller's URL gate, and only in the tab whose bounce started a shared sign. Its one-time value is shown to the agent like any page URL, never masked, and the landing URL is never written to the audit or security log. Everything else of both superseded entries stands: no domain list narrows which host is signed, and each cookie is host-only for its origin. A page's own `fetch` or XHR still hands the provider an empty URL. The public default build has no sign-in provider, so nothing changes there.

## Why

- Consoles whose page script builds its own sign-in URL, and apps that read their sign-in result from their own URL, never signed in, because the provider could only start at the origin's root and could only answer cookies.
- It replaces only the rule that a page-built sign-in URL is never handed to the provider (and that only a listed host's own 3xx URL is); the rest of each superseded entry stands.
- The owner accepted that a page may pick its own origin's sign-in, and that a one-time value lands in the tab's address bar and history.
- Masking that value from the agent was tried and dropped: the value is the page's own, it is in the tab's address bar and history anyway, and the site redeems it when the page loads, so masking would only hide what is in plain view.

## Evidence

- The owner's ruling, on record: [#46774](https://github.com/kirodotdev/KiroCrew/issues/46774#issuecomment-7389394114) (2026-12-03, @bolichen97), with its masking part replaced by [the follow-up](https://github.com/kirodotdev/KiroCrew/issues/46774#issuecomment-7392334459).

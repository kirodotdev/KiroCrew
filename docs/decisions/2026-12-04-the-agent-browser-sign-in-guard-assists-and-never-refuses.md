# The agent browser's sign-in guard only assists, and the request-stage navigation guard is removed

Summary: In Kiro's own Chromium no request is refused on account of sign-in: a bounce the background signer signs is opened again, any other goes on to the sign-in host with the edition's seeded session (re-pulled first when its source changed); the request-stage navigation guard is removed
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-04
Supersedes: 2026-12-02-the-agent-browser-signs-in-without-a-domain-list.md, 2026-12-02-a-page-that-moves-itself-signs-the-listed-host-it-lands-on.md, 2026-12-03-a-page-built-sign-in-url-may-start-its-own-origins-sign-in.md, 2026-12-03-the-agent-browser-may-reach-the-sign-in-hosts-with-its-own-session.md

## Decision

In Kiro's own Chromium no request is refused on account of sign-in: a main-frame bounce to an edition's sign-in host is held while the background signer is asked for the site the tab is leaving; when it signs, the page opens again (the re-open cap stays), and when it cannot, for any reason, the request goes on to the sign-in host so the browser signs in with the session the edition seeds, which is re-pulled first (and on a main-frame 401) when the edition's source changed. The request-stage navigation guard is removed; the post-commit landing check stays.

## Why

- The owner's principle: every site that works on 0.13 must work on 0.14. On 0.13 the browser carried the seeded session and signed in by itself.
- The refusals the superseded entries kept (a site the agent did not open, a page-built sign-in URL marked `page_request`, the page-move checks, the 30 s no-re-sign refusal, the failure page) and the request-stage hop check left sites that work on 0.13 on a blocked page.
- Kept from the superseded entries: no domain list narrows which host the signer signs, its cookies are host-only for that origin, the switch, the caller's URL gate and the governance ceiling are read before and after it answers, a page's own `fetch` or XHR still signs the origin it names, the landing rules, and no cookie value or landing URL is logged.

## Evidence

- The owner's ruling, on record: [#47562](https://github.com/kirodotdev/KiroCrew/issues/47562#issuecomment-7429134600) (2026-12-04, @bolichen97).

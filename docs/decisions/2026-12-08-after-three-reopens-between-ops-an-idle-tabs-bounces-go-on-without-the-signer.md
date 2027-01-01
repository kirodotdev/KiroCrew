# After three re-opens between ops, an idle tab's bounces go on without the signer

Summary: Once the sign-in guard has re-opened a tab's page three times after renewals, with no op that can move the page since, that tab's bounces go on to the sign-in host without the signer (or to the edition's `sign_in_hop` answer); the tab's next such op is asked again; nothing is refused (adds to the 2026-12-04 and 2026-12-05 entries).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-08

## Decision

In Kiro's own Chromium, once the sign-in guard has re-opened a tab's page three times after signs between ops (renewals), with no op that can move the page started on that tab since, that tab's bounces are not put to the signer, as a bounce inside the 30 s re-sign window already is not. They go on to the sign-in host, so the browser signs in with its own session, or, on an edition with `sign_in_hop`, the edition may answer them as the 2026-12-05 entry says, at most six per tab in 30 s. The tab's next op that can move the page is asked again. Nothing is refused. It adds to the 2026-12-04 and 2026-12-05 entries and replaces neither.

## Why

- A site that sent the re-opened page back to sign in more than 30 s later had an idle tab signed and re-opened again without end: one provider call, one security event row and one page load each time.
- Three is the most re-opens one `navigate` makes.
- Accepted: past the third, the tab signs in with the browser's own session (or the edition's answer to its step) until its next op that can move the page, and a read-only op (a snapshot, a screenshot, a wait) does not start a new count, as it does not for the 30 s window. On an edition without `sign_in_hop`, on a machine whose seeded session the sign-in host no longer takes, the tab can stop at the identity provider's page until then.

## Evidence

- The maintainer decision, on record: [#46530](https://github.com/kirodotdev/KiroCrew/issues/46530#issuecomment-7525493015) (2026-12-08, @bolichen97).

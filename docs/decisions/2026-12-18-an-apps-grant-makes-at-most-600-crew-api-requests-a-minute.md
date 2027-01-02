# An app's grant makes at most 600 Crew API requests a minute

Summary: One app grant may make at most 600 Crew API requests in any 60 seconds, the Bot wake left out; past that a request is `429 rate_limited` with `Retry-After`, `GET /v1/crew/capabilities` tells the app the number, and the owner's own requests are not counted.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-18

## Decision

One grant may make at most 600 requests in any 60 seconds across the Crew API routes that
serve an app credential, the Bot wake left out (it keeps its own hourly limits); past that a
request is `429 rate_limited` with `Retry-After`, `GET /v1/crew/capabilities` tells the app
the number, and the knowledge and memory consent text says "Under this approval the app can
search at most 600 times a minute." instead of "Kiro Crew does not yet limit how often an app
searches."

## Why

- An app given knowledge search could call it in a loop, and each search also queries the
  owner's remote sources, which can be billed to the owner's cloud account.
- The Crew API RFC already defines `429 rate_limited` with `Retry-After`, and leaves when to
  limit to the gateway.
- 600 a minute is a proposal well above what an ordinary client does (its event stream
  reconnects after 3 seconds or more, a wait lasts up to 30 seconds), so no working app is
  refused; the owner's own requests are not counted.
- Showing the limit on the grant and letting the owner lower it is a later change.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/53104#issuecomment-7826051098 -- the
  maintainer decision.
- https://github.com/kirodotdev/KiroCrew/issues/53104 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/54414 -- the Bot wake's own limits and headers,
  which stay as they are.

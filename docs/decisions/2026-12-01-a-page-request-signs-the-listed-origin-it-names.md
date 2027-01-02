# A page's own request to a sign-in host signs the listed origin it names

Summary: A page's own `fetch` or XHR to a sign-in host stays failed, but an edition with `page_request_origin` signs the bare `https` origin it names, from any page with no count limit, only when that origin is in both domain lists and passes the URL gate and the ceiling; the page-built sign-in URL is never handed to `sign_in_for_origin`, and the public default build is unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-01

## Decision

In the agent's browser, a page's own `fetch` or XHR to a sign-in host is still failed. An edition that has the optional `page_request_origin` provider method may sign the bare `https` origin that request names, for itself only. Any page may name one, and there is no limit on how many. The named origin must be in the edition's domain list and in `browser.credentials.domains`, and pass the caller's URL gate and the governance ceiling. The sign-in URL the page built is read only by `page_request_origin`, for the origin it names, and is never handed to `sign_in_for_origin`. The public default build has no such method, so nothing changes there.

## Why

- Consoles that load their shell and then call an API host on another origin showed no data, because nothing ever signed that API host.
- It replaces the owner's earlier ruling on the same issue that such a request stays blocked and signs nothing; no entry recorded that ruling.
- The owner accepted that a script on any page in the agent's browser can choose which listed origin is signed.

## Evidence

- The owner's ruling, on record: [#45769](https://github.com/kirodotdev/KiroCrew/issues/45769#issuecomment-7333977263) (2026-12-01, @bolichen97).

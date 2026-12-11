# A browser step asks on the chat's live browser view, with Allow once, Trust this site and Deny

Decided by: buluoray
Date: 2026-12-11
Supersedes: 2026-11-19-the-browser-tool-runs-harness-js-cdp-and-http-get.md
Supersedes: 2026-11-20-browser-upload-takes-folders-globs-pickers-and-drops.md

## Decision

When `js`, `cdp`, `http_get` or `upload` must ask a person, the op route puts the step on the chat's own live browser view, not on an Allow / Deny question card on the caller's dashboard slot. The step shows the whole call and three buttons: Allow once, Trust this site, and Deny. There is no answer box, so typed words never answer a step. With the live view turned off (`browser.live.enabled: false`), the chat shows the same step panel by itself, with no picture. Trust is offered only where an `act` site grant already covers the step: an `upload`, and a `js` in the current tab. It is never offered for `cdp`, for `http_get`, for a `js` that names a `target_id`, for a file in a folder the strict sandbox hides, when an operator `confirm_tools` pattern names the tool, or in a Dashboard card's turn. Every other rule of the 2026-11-19 entry still holds: one answer runs one call, nothing the agent can do answers the step, and a session with nobody to ask refuses the call (`needs_person`). The same holds for `upload`, whose card the 2026-11-20 entry describes.

## Why

- The question card had an answer box, so typed words could reach a step's answer; it offered no Trust for `js`; and nothing outside the chat said a step was waiting.
- The step belongs where the browser is: the live view is the surface the browser's own quick asks already use.
- With the live view off, the steps must still be askable: a display setting must not stop them.

## Evidence

- The pull request that builds it: https://github.com/kirodotdev/KiroCrew/pull/51102
- The Opus 5.5 review of `20e457ae6d13` on that pull request, which asks for this entry under `recorded-decisions-are-not-regressions`.
- Decision comment: <added after it is posted>

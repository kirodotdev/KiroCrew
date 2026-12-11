# A browser step asks on the chat's live browser view, with Allow once, Trust this site and Deny

Decided by: @buluoray (maintainer)
Date: 2026-12-11
Supersedes: 2026-11-19-the-browser-tool-runs-harness-js-cdp-and-http-get.md (in part: where the ask shows, the Allow / Deny card on the caller's dashboard slot, and the choices it offers)
Supersedes: 2026-11-20-browser-upload-takes-folders-globs-pickers-and-drops.md (in part: the upload's card and the choices it offers)
Supersedes: 2026-11-25-browser-js-runs-with-no-card-under-yolo-trust-or-site-trust.md (in part: where the ask shows)
Supersedes: 2026-12-07-browser-steps-need-no-card-under-yolo-or-trust-all-tools.md (in part: where the ask shows)

## Decision

When `js`, `cdp`, `http_get` or `upload` must ask a person, the step shows on the chat's own live browser view, not on an Allow / Deny question card on the caller's dashboard slot. The step shows the whole call and three choices: Allow once, Trust this site where it is offered, and Deny. There is no answer box, so typed words never answer a step. With the live view turned off (`browser.live.enabled: false`), the chat shows the same step panel by itself, with no picture. Allow once runs that one call. Trust this site runs it too and stores an `act` site grant for that site in the chat's session, so later `upload` steps and current-tab `js` steps on that site run without asking. Trust is offered only for an `upload` or a `js` in the current tab, and not when an operator `confirm_tools` pattern names the tool or in a Dashboard card's turn. An upload that lists a file in a folder the strict sandbox hides is never offered Trust, and still asks when a grant covers its site. Nothing the agent can do answers a step. A session with nobody to ask refuses the call (`needs_person`).

## Why

- The question card had an answer box, so typed words could reach a step's answer; it offered no Trust for `js`; and nothing outside the chat said a step was waiting.
- The step belongs where the browser is: the live view is the surface the browser's own quick asks already use.
- With the live view off, the steps must still be askable: a display setting must not stop them.

## Evidence

- The pull request that builds it: https://github.com/kirodotdev/KiroCrew/pull/51102
- The Opus 5.5 review of `20e457ae6d13` on that pull request, which asks for this entry under `recorded-decisions-are-not-regressions`.
- The maintainer's decision comment on the pull request that adds this entry: https://github.com/kirodotdev/KiroCrew/pull/51300#issuecomment-7634530338

# `kirocrew token` prints its URL lines last, after the gateway id line

Summary: `kirocrew token` prints its URL lines last, after the stderr line that names the gateway id (supersedes, in part, the 2026-12-03 entry on the short gateway id: only the order of these lines).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-29
Supersedes: 2026-12-03-the-cli-and-the-sign-in-refusal-name-the-gateway-by-a-short-id.md (in part: only "on stderr after its URL lines")

## Decision

`kirocrew token` prints its URL lines last: the stderr line with the first 8 characters of the gateway id comes before them.

## Why

- The maintainer's comment says: "A maintainer accepts the new print order (URL lines last)."
- The pull request that asked for it says that people run this command to copy the URL, and that with the id line last, copying the end of the terminal output picks up that line too.
- The rest of the 2026-12-03 entry stands: the id line and its text, the sign-in banner's sentence, the URL and its token, and `kirocrew token --bearer`.

## Evidence

- [#61541 (comment)](https://github.com/kirodotdev/KiroCrew/pull/61541#issuecomment-8176962586) -- the decision, sent from the maintainer's account by the Bolin Review bot and marked "AI-assisted".
- [#61541](https://github.com/kirodotdev/KiroCrew/pull/61541) -- the pull request that builds it.
- [#61516](https://github.com/kirodotdev/KiroCrew/issues/61516) -- the report.
- `docs/decisions/2026-12-03-the-cli-and-the-sign-in-refusal-name-the-gateway-by-a-short-id.md` -- the decision it changes in part.

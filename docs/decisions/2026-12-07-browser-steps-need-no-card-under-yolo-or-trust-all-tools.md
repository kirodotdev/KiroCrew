# Every browser step runs with no card under YOLO or "Trust all tools"

Summary: On a person's chat that trusts all tools or that YOLO reaches, the browser `js`, `cdp`, `http_get` and `upload` run with no card; an act grant still lifts only `upload` and a current-tab `js`, and an upload still sends nothing from a strict-hidden folder without its card (supersedes, under that trust, the 2026-11-19 and 2026-11-20 entries' cards and the 2026-11-25 entry's `cdp`/`http_get` clause).
Decided by: @bolichen97 (maintainer)
Date: 2026-12-07
Supersedes: 2026-11-19-the-browser-tool-runs-harness-js-cdp-and-http-get.md (its card on every `cdp` and `http_get` call, under YOLO and "Trust all tools" only), 2026-11-20-browser-upload-takes-folders-globs-pickers-and-drops.md (its card on every `upload`, under YOLO and "Trust all tools" only), 2026-11-25-browser-js-runs-with-no-card-under-yolo-trust-or-site-trust.md (its "`cdp` and `http_get` still ask every call" clause only)

## Decision

On a person's dashboard chat that trusts all tools, or that a live YOLO reaches, the browser tool's `js`, `cdp`, `http_get` and `upload` run with no card, the same as every other browser op. Everything else stays as it was: with no such trust they ask on their card; a site's `act` grant still lifts the card from `upload` and a current-tab `js` only, never from `cdp` or `http_get`; a read grant, trust-reads, an app's slot and a Dashboard card's turn keep the card; and an `upload` with no card still sends nothing from a folder the strict sandbox hides from the agent, which goes on the card instead.

## Why

- The owner's words, on 2026-12-07 at 17:59 PST: "remove any approval when session is in trust or yolo for browser use. open a pr".
- Under YOLO or "Trust all tools" every other tool call already runs unasked, so these four cards were the only approval left on a chat the person had told not to ask.
- The strict-sandbox folder fence is kept because it is a sandbox boundary, not an approval: the gateway copies an upload from outside the agent's sandbox, so without it YOLO would hand a page files the agent itself cannot read.

## Evidence

- The ruling is on record in the issue @bolichen97 opened for it, which quotes it verbatim under "Ruling": https://github.com/kirodotdev/KiroCrew/issues/49022
- `docs/decisions/2026-11-25-browser-js-runs-with-no-card-under-yolo-trust-or-site-trust.md`: the earlier ruling that lifted the card from `js` alone under the same trust.

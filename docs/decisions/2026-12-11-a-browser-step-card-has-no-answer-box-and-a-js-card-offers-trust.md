# A browser step's card has no answer box, and a current-tab js card offers the site's Trust choice

Summary: A browser step keeps asking on its question card, which draws no answer box, so only a choice answers it; a current-tab `js` on a person's chat also offers the `upload` card's "Trust <host> for this chat" choice where the Trust menu would, which runs the script and stores that `act` site grant; `cdp`, `http_get` and a `js` naming a `target_id` never offer it (supersedes, in part, the 2026-11-19 entry's Allow / Deny card for a current-tab `js` and the 2026-11-25 entry's "asks on its card as before" for that card's choices).
Decided by: @buluoray (maintainer)
Date: 2026-12-11
Supersedes: 2026-11-19-the-browser-tool-runs-harness-js-cdp-and-http-get.md (its Allow / Deny card that runs a `js` only on an Allow, for a current-tab `js` only)
Supersedes: 2026-11-25-browser-js-runs-with-no-card-under-yolo-trust-or-site-trust.md (its "asks on its card as before", for the choices that card offers only)

## Decision

A browser step (`js`, `cdp`, `http_get`, `upload`) keeps asking on the question card it uses today, and that card draws no box to type an answer in, so only one of its choices answers it; every other question card keeps its box. A `js` in the current tab, on a person's own chat, also offers the choice the `upload` card offers, "Trust <host> for this chat: read, click, type, upload and run scripts", where the Trust menu would offer one: it runs the script like Allow and, once the script ran on that host, stores the same `act` site grant, so later current-tab `js` and `upload` steps on that site run with no card. `cdp`, `http_get` and a `js` that names a `target_id` never offer it, and no grant covers more than it did.

## Why

- The owner's words, on 2026-12-11 at about 14:06 PST: "我觉得我们还是不要改浏览器approval的UI了，不然当前用户又complain" (let's not change the browser approval UI after all, or current users will complain again), and "但是我们还是要去掉那个custom answer和允许信任site，只是通过之前的UI做" (but we still remove that custom answer and allow trusting the site, only through the previous UI).
- A Slack report (2026-12-10): a typed approval on a browser upload card was read as a refusal, and the card offered no Trust.

## Evidence

- The maintainer's decision comment on the pull request that adds this entry: https://github.com/kirodotdev/KiroCrew/pull/51372#issuecomment-7638813469

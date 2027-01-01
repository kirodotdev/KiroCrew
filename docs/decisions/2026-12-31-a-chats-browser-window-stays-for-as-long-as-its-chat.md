# A chat's browser window stays open for as long as its chat, and gives up its place only when another needs it

Summary: By default a chat's browser window stays open for as long as its chat instead of closing after 15 idle minutes, and gives up its place only when another chat needs one past the cap or memory is short, never while it is in use or, as far as its page shows it, holds something not sent yet (supersedes, in part, the 2026-12-13 entry on one window for each chat: the idle close).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-31
Supersedes: 2026-12-13-each-chat-browses-in-its-own-window-at-the-same-time.md (in part: the idle close; one window for each chat, many at once, one sign-in profile and the cap on open windows stand)

## Decision

By default a chat's browser window no longer closes after 15 idle minutes but stays open for as long as its chat, and gives up its place only when another chat needs one while `browser.windows.max_open` are open, or while the computer is short of memory: then the window that was unused for the longest time goes, never one that is in use and, as far as its page shows it, never one that holds something not sent yet.

## Why

- The owner's answer, 2026-12-31: "都同意" (I agree to all of them), to a list whose point on the browser starts: "浏览器窗口不再闲置 15 分钟就关" (browser windows no longer close after 15 idle minutes).
- The owner on such rules in general, 2026-12-30: "我们不需要这么多人为的workflow去阻碍用户流畅体验" (we do not need so many artificial workflows that get in the way of a smooth experience).
- The close after 15 minutes took a half-filled form, and a sign-in that a site keeps in its tab, from a person who was reading or had gone for a coffee.
- The idle close was there to bound memory. The cap bounds it still, and a window also goes where memory is short.
- Told to the owner before the answer, and accepted with it: when such a window goes, typed text, choices and chosen files are not lost, since a window that holds them stays. What can be lost is text in a canvas, sound without a player element, a sign-in kept for the open window alone, a checkbox that a page made itself, and progress inside a page. It is not known for a download that is running. All of this was lost after 15 minutes before, too.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63328#issuecomment-8264470581 -- the point, the owner's answer, and what was told with it. An agent posted it for the owner, as it says itself.
- https://github.com/kirodotdev/KiroCrew/pull/63328 -- the pull request that builds it.
- `docs/decisions/2026-12-13-each-chat-browses-in-its-own-window-at-the-same-time.md` -- the decision it changes in part.

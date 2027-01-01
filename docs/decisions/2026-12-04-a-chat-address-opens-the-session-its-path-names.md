# A chat address opens the session its path names

Summary: A chat page that mounts on a sid-less `/chat/<segment>` opens what it names: a key or short name is that `?sid=` link; any other segment is read by the first pick as a listed key, else a title slug under the Shared Crew creator rule, else the usual pick with a notice saying why; links, embeds, popouts, the hub crew address, `?new=1` and in-app navigation are unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-04

## Decision

When the dashboard chat page mounts on `/chat/<segment>` with no `sid`, `slot`, `new=1` or hub crew param (a sign-in `token` does not stop it), it reads the segment once:

- A segment shaped as a session key (`chat-<n>-<ts>`) or short name (`chat-<n>`) is written into the address as `?sid=<it>` and is that `?sid=` link in every respect: the exact open, the short-name lookup, the 5-second deadline, the closed-session Resume and the late-frame recovery.
- Any other segment is read only by the page's own first pick, once the list has landed, after the bound chat and the hub's hint and before this browser's remembered chat: a listed session with that exact key opens, whoever started it; else the sessions whose address slug equals the segment's, the rows the page may open on its own first, then the Bot, crew-member and Slack-list-hidden rows only when the Shared Crew creator rule keeps none of those; else the page makes its usual pick and says why, with the existing not-found notice, or one new sentence when every session with that title was started by another person. The notice is withdrawn when a later frame lists a session the step would open; the person is not moved.

`?sid=` and `?slot=` links (they win over the path), `/embed/chat/`, popouts, the hub crew address, `?new=1`, bare `/chat`, in-app navigation while the page is open, an in-app click on a sid-less `/chat/<segment>` (still bare `/chat`), clicks, the landing after a close, every later pick and the 2026-12-03 entry are unchanged.

## Why

- An address that names a session opens it, or says why it did not, and the title match never puts a person in another person's session on its own.
- It is the smallest complete change: a key becomes the `?sid=` it stands for, and the rest is one value captured at mount and read inside the existing first pick.
- The residuals (a closed or renamed session reached by title, a title that slugs to another key's shape, a list still being restored) are stated in the decision comment.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/44943 -- the report.
- https://github.com/kirodotdev/KiroCrew/issues/44943#issuecomment-7419232173 -- the maintainer decision (A9), its scope and residuals.

# A chat's YOLO also reaches the chats its agent creates or forks

Summary: A chat's own YOLO also reaches the chats its agent creates or forks, and theirs, waiting cards included, until it is turned off, expires, or the creating chat is closed. Supersedes the 2026-12-15 YOLO entry in part.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-27
Supersedes: 2026-12-15-yolo-lives-in-settings-and-applies-to-the-whole-gateway-or-per-chat.md (in part: "turns on YOLO for that chat only" and "answers only that chat's waiting cards" now take in the chats that chat's agent created or forked; everything else in that entry is unchanged)

## Decision

A chat's own YOLO also reaches the chats its agent creates or forks, and the chats those create in turn, a Bot's workers over their Profile mode included, with their waiting cards, and it stops reaching them when YOLO is turned off, expires, or the creating chat is closed.

## Why

- The owner turned YOLO on in a chat, and the background chats it created still stopped on approval cards that nobody was watching.
- The maintainer accepted the scope change as it was proposed on the pull request.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/60971#issuecomment-8142241199 -- the maintainer's ruling, posted from the maintainer's account and marked as sent by an AI assistant.
- https://github.com/kirodotdev/KiroCrew/pull/60971#issuecomment-8137656111 -- the question it answers.
- https://github.com/kirodotdev/KiroCrew/issues/60961 -- the issue.
- docs/request-for-change/rfc-yolo-reaches-created-chats.md -- the design and its limits.

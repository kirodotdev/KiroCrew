# A hub lists, reads and posts in a connected crew's rooms, and nothing else under Channels

Summary: A hub lists, reads and posts in a connected crew's rooms through three exact remote crew proxy routes (`GET api/channels`, `GET api/channels/<id>`, `POST api/channels/<id>/messages`) and nothing else under Channels; with the Chat on a crew preview on, the hub's Channels page shows each connected crew's rooms in a section of its own under the crew's name, below the local rooms.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-17

## Decision

A hub lists a connected crew's rooms, reads one room and posts a top-level message in it through three exact routes of the remote crew proxy (`GET api/channels`, `GET api/channels/<id>`, `POST api/channels/<id>/messages`), one method and one path shape each, and reaches nothing else under Channels; with the Chat on a crew preview on, the hub's Channels page shows each connected crew's rooms in a section of its own under the crew's name, below the local rooms, never mixed into them.

## Why

- It is the scope the reporter asked for: reading and posting in a crew's rooms from the hub, without opening the crew's own tab.
- Exact routes rather than a prefix: a room read needs the room's id and a post needs POST, while closing a room, member changes, answering a room approval and the WhatsApp and Weixin setup routes stay on the crew's own dashboard.
- The placement follows the Bots page's section for bots on other crews: one section per crew under its name, below the local list.
- Room rows in the Sessions list follow in a later pull request.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/52817#issuecomment-7822367925 -- the maintainer's decision comment.
- https://github.com/kirodotdev/KiroCrew/issues/52817 -- the request this decision answers.
- https://github.com/kirodotdev/KiroCrew/issues/52817#issuecomment-7714032582 -- the holder's question on the scope.
- https://github.com/kirodotdev/KiroCrew/issues/52817#issuecomment-7796006876 -- the reporter's answer.

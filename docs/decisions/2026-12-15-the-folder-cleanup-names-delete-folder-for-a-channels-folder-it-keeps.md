# The folder cleanup keeps a channel's folder and names Delete folder as the way to remove it

Summary: **Close sessions and delete…** on a folder a channel files into still closes the folder's sessions and keeps the folder, and the line that says why it stays also says that **Delete folder** in the folder's menu removes it and that the channel can make it again later.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-15

## Decision

**Close sessions and delete…** on a folder a channel files into still closes the folder's sessions and keeps the folder, and the line that says why it stays also says that **Delete folder** in the folder's menu removes it and that the channel can make it again later.

## Why

- The cleanup keeps a channel's folder on purpose: the channel files its later chats into it by name, so deleting it in a sweep would leave them unfiled.
- With no session open, the dialog said only why the folder stays and offered Cancel, so a person who picked the folder to remove it was left with no way forward.
- **Delete folder** is the one way to remove a channel's folder. Clearing the channel's folder setting deletes no folder.
- The line covers the channel reason only, because the report was about a channel's folder.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/53605#issuecomment-7743606032 -- the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/53605 -- the report.

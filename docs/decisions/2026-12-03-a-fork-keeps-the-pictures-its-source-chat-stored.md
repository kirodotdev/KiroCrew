# A fork keeps its own copy of the pictures its source chat stored, so deleting the source leaves them

Summary: A fork keeps its own copy of each picture a copied user message names in the attachments store of the chat the fork copies from, whoever wrote the reference, so deleting that chat leaves them; any other path, a picture stored for a different chat included, is left as written (supersedes, in part, the 2026-11-06 entry's "a path the user typed is never copied" for that one case).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-03
Supersedes: 2026-11-06-a-channel-picture-is-kept-with-its-session.md (in part: "a path the user typed is never copied", for a fork's copy of a file already in its source chat's attachments store only)

## Decision

When a chat is forked, each picture a copied user message names in the
attachments store of a transcript the fork copies from (the source chat's own
transcript or an earlier file of its chain) is copied into the fork's own
store, whoever wrote the reference. Every other path a copied user message
names, a picture stored for a different chat included, is left as written.

## Why

- A channel picture is stored in its session's attachments store and the user
  message names that copy. A fork copied the message as it was, so deleting the
  source chat purged the only copy and the fork showed a missing-file chip.
- This decision reads the 2026-11-06 rule on typed paths as keeping a
  person's own files out of storage. A file in the source chat's attachments
  store is the gateway's stored copy, which the fork already shows, and the
  stored copy cannot be told apart from a typed path to the same file. Copying
  it keeps the picture with the transcript that shows it, the rest of the
  2026-11-06 rule applied to the fork. Everywhere else a typed path is still
  never copied.
- A reference into any other session's store is not copied, so deleting that
  session still removes its pictures.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/44769#issuecomment-7367136785 --
  the maintainer decision on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/44769 -- the report and its
  reproduction.
- https://github.com/kirodotdev/KiroCrew/pull/44779 -- the first fix, which
  copied pictures from any session's store.

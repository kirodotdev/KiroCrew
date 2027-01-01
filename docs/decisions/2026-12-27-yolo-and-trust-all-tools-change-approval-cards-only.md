# YOLO and "Trust all tools" answer approval cards only and tell the model nothing

Summary: YOLO and "Trust all tools" answer approval cards only and add nothing to the model's context. Supersedes the 2026-12-09 entry.
Decided by: Bolin Chen (bolichen97), maintainer and tech lead
Date: 2026-12-27
Supersedes: 2026-12-09-yolo-and-trust-all-tools-chats-do-not-ask-for-confirmation-in-prose.md

## Decision
YOLO and "Trust all tools" answer a chat's tool approvals and add nothing to the model's context, so when the model stops to check with the person stays up to the person's own instructions, skills and steering.

## Why
We should not change how the AI behaves: a person may have their own idea of when it should stop and ask. The note the earlier entry required outranked the "wait for my OK" steps people wrote in their skills and steering files. A person who wants a run that never stops can write that in their own instructions.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/60631 (the report)
- https://github.com/kirodotdev/KiroCrew/pull/60796#issuecomment-8129283905 (this ruling)

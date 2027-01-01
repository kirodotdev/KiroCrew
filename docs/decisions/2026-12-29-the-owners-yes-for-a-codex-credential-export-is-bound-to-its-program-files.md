# The owner's yes for a Codex credential export is bound to its program files

Summary: The owner's yes for a Codex credential export is given on the owner card and is bound to the command, the account and role, and the SHA-256 of the program file and its file arguments; a changed file asks again, and the program's folder is not sealed.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-29

## Decision

When the gateway runs the owner's Codex credential export outside the mask, the owner gives the first yes on the owner card, and the stored yes holds the command, the account and role, and the SHA-256 of the program file and of each argument that names an existing file; the program's folder is not sealed.

- Which call asks: Crew running the credential command that the owner set for Codex.
- In which mode: every mode. Trust, YOLO and the approval modes never answer it; only the owner's Allow on the card does.
- How often: the first time, and again when the command, the identity or the program files change.

## Why

- The owner's words: "I accept points 6 and 7 as written at head `9d9302151c`. The program's folder is not sealed (point 6). The owner's yes is bound to the command, the account and role, and the SHA-256 of the program file and its file arguments, and a changed file asks again (point 7)."
- Sealing the program's folder would break a launcher that updates itself in place. Binding the yes to the program files narrows the same gap without breaking it.
- A changed program or file argument runs nothing and hands out no cached credential until the owner presses Allow again. The cost is that a tool that updates itself asks again after each update: one Allow, no other prompt.
- Files the program loads by itself, and a swap between the check and the start, stay open, as section 6.2 of the RFC states.

## Evidence

- The owner's decision, on the pull request that adds this entry: https://github.com/kirodotdev/KiroCrew/pull/62078#issuecomment-8197122999
- The design and its open points 6 and 7: `docs/request-for-change/rfc-codex-bedrock-builder-creds.md`.

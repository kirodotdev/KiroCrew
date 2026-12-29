# The owner's yes for a Codex credential export is bound to its program files

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-29

## Decision

When the gateway runs the owner's Codex credential export outside the mask, the owner gives the first yes on the owner card, and the stored yes holds the command, the account and role, and the SHA-256 of the program file and of each argument that names an existing file; the program's folder is not sealed.

## Why

- Sealing the program's folder would break a launcher that updates itself in place. Binding the yes to the program files narrows the same gap without breaking it.
- A changed program or file argument runs nothing and hands out no cached credential until the owner presses Allow again. The cost is that a tool that updates itself asks again after each update: one Allow, no other prompt.
- Files the program loads by itself, and a swap between the check and the start, stay open, as section 6.2 of the RFC states.

## Evidence

- The design and its open points 6 and 7: `docs/request-for-change/rfc-codex-bedrock-builder-creds.md`.
- The review that asked for the binding, and the maintainer's yes, on the pull request that adds this entry: https://github.com/kirodotdev/KiroCrew/pull/62078

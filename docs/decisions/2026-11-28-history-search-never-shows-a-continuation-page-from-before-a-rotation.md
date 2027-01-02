# History search never shows a continuation page from before a rotation, rewind or regenerate of the chat

Summary: The chat's history search panel never adds a "Show earlier" / "Show later" page or a resumed result page read from another row layout than the one it extends, so a rotation, rewind or regenerate cannot show newer rows as earlier or a hit twice.
Decided by: bolichen97 (maintainer)
Date: 2026-11-28

## Decision
The chat's history search panel never adds a "Show earlier" / "Show later" page or a resumed result page that was read from another row layout than the one it extends.

## Why
A held "Show earlier" or a resumed search used to show newer rows as earlier or a hit twice after a rotation; the panel now drops such a page.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/42474#issuecomment-7246399138
- https://github.com/kirodotdev/KiroCrew/issues/42474

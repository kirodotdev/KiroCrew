# An app update that asks for more lists what is new and asks once

Summary: When a person updates an app and the new version adds permissions that work at once, the update lists them and asks once before anything changes. An update that adds nothing asks nothing.
Decided by: Bolin Chen (bolichen97), maintainer and tech lead
Date: 2026-12-27

## Decision
When a person updates an app and the new version adds permissions that work at once, the update lists them and asks once before anything changes, wherever it is started. An update that adds nothing asks nothing. Permissions that already wait for approval on the app's page keep that approval and are not asked twice.

## Why
Pressing Update installed the new version at once and named none of its new permissions, windows or shortcuts, before or after the press. Only an automatic update waited for the person.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/26967#issuecomment-8143774616 (the owner's answer, quoted)

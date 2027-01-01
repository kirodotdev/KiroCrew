# An app page refused by a changed startup approval names the approve and revoke commands

Summary: The per-file startup-approval check on an approved app's `ui/` stays; when it refuses the file an app's page or side-panel tab loads first, the dashboard says the files changed since the startup approval and names `kirocrew app startup <name>` and `kirocrew app startup <name> --revoke`, then a page reload, instead of a raw import error.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-01

## Decision

The startup-approval check stays on every file under `ui/` of an app that holds
a startup approval, and when it refuses the file an app's page or side-panel tab
loads first, the dashboard says the app's files changed since its startup module
was approved and names `kirocrew app startup <name>` (approve the current code)
and `kirocrew app startup <name> --revoke` (withdraw the approval), then reload
the page, instead of a raw import error.

## Why

- An approval covers every file the approved startup module can load, so serving
  the app's other `ui/` files unchecked would change what the owner approved.
- The gateway already sends this remedy with its 409 refusal, and the dashboard
  dropped it: a rejected module import carries no status or body.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/45551#issuecomment-7320409919 --
  the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/45551 -- the issue.

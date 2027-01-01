# The desktop app restarts the gateway it started, once idle, when its window shows the fallback page

Summary: When the desktop app's main window shows the gateway's "Dashboard HTML not found" page, the app restarts that gateway only if it started it and nothing is running (the gateway's idle check, then its commit, never forced), asks again on a capped backoff while work runs, and restarts at most once per incident (supersedes, in part, the 2026-11-10 updates entry for this one case).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-04
Supersedes: 2026-11-10-updates-never-restart-a-running-gateway.md (in part, for its rule that no unattended path restarts a running gateway, and only for the restart below; every other rule of that entry stands, and no update path restarts a running gateway)

## Decision

When the desktop app's main window shows the gateway's "Dashboard HTML not found" page, the app restarts that gateway only if the app itself started it and nothing is running (the gateway's own idle check, then its committing ask, never forced), asks again on a capped backoff while work runs, and restarts at most once per incident.

## Why

- An update can prune the files of the running install. The gateway then serves its fallback page, which cannot show the "update ready, restart to use it" notice, so the window stays on a page with no way out and a desktop user may have no terminal (#46885).
- The maintainer, as owner of the 2026-11-10 rule, agreed to this one exception on the pull request, under three conditions, all required: the window shows the fallback page, the app started this gateway, and no turn is running.
- It keeps the aim of the 2026-11-10 entry: a running turn is never cut. It is the same shape as the 2026-11-25 entry: one restart once idle, for one case only.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46885 -- the issue recording the problem.
- https://github.com/kirodotdev/KiroCrew/pull/46987#issuecomment-7400888654 -- the maintainer's comment restating the decision on the pull request that adds this entry.

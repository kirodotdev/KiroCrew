# A gateway route in an app's namespace answers before the app's own hook route, and the gateway warns at load

Summary: A route the gateway mounts in an app's namespace (`kiro` from level 12) answers before an app's own `backend.hooks.routes` route at the same path and method; the gateway logs one warning per such route when it wires the app up, and does not mark the app degraded.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision

When a route the gateway mounts under `/api/apps/<name>/` (such as `POST /api/apps/{name}/kiro/{operation}`, from SDK level 12) also matches a route an app registers through `backend.hooks.routes`, the gateway's route answers and the app's route is not reached at that path for that method; when the gateway wires the app up it logs one warning per such route, naming the gateway route, and it does not mark the app degraded.

## Why

- The path segments the gateway uses in an app's namespace are reserved so that no app can answer for a gateway route there; letting the app's route win would undo that.
- An app that broke this way after an upgrade had no sign of it: nothing in the log and no degraded mark. A warning at load names the cause without changing what is allowed.
- A degraded mark from route registration counts as a wiring failure, which runs the app's shutdown and re-enables it on every reconcile, so it would take down an app whose other routes and tools still work.
- Options not chosen: let the app's route win (reopens the reserved segments); warn about every route under a reserved segment whatever its method (also warns about a route that still works, such as a `GET /kiro/status`, for as long as the app keeps it); mark the app degraded (tears down a working app); documentation only (the next break would be silent again).

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43796#issuecomment-7239682149 -- the decision, as a maintainer listed in `MAINTAINERS.md`.
- https://github.com/kirodotdev/KiroCrew/issues/43796 -- the report.

# An app module that ends the process in its body fails that app's load

Summary: An app backend module that the app loader (`load_app_module`) runs whose body ends the process (`sys.exit()`, `raise SystemExit`, or a helper it imports doing either) is a failed load of that app: the loader rolls back its modules and raises the same `ImportError` as for any other error in the body, naming the exception type; `KeyboardInterrupt` and cancellation still propagate.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-16

## Decision

An app backend module that the app loader runs (`load_app_module`: every app's routes module
and an installed app's lifecycle hooks) whose body ends the process (`sys.exit()`,
`raise SystemExit`, or a helper it imports doing either) is a failed load of that app: the loader
rolls back the app's modules and raises the same `ImportError` as for any other error in the
body, with a reason that names the exception type, so each caller treats it as it treats any
other failed load; `KeyboardInterrupt` and cancellation still propagate.

## Why

- An error raised in the same body was already contained (rolled back, logged, the app
  marked degraded by a routes or startup load), while an exit left the loader, kept the
  half-run module in `sys.modules` and ended gateway startup.
- One app's code ending the gateway is not a choice that app gets to make; containing it is
  the smallest change, made in the one loader every caller shares.
- `kirocrew cron preview` already reports a script that ends the process as a failed run.
- The reason names the exception type because a bare `sys.exit()` carries no message.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/51990#issuecomment-7783038688 -- the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/51990 -- the report and its measured rows.
- https://github.com/kirodotdev/KiroCrew/pull/51926 -- cron preview's module load counting an exit as a failed run.

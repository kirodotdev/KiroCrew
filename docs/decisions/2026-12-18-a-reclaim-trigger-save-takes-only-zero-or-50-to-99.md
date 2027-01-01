# A save of the slice reclaim trigger takes only 0 or 50 to 99

Summary: A save of `resource_limits.slice_reclaim_trigger_pct` takes only `0` (off) or 50 to 99, the values the page-cache reclaim runs as written; any other value is refused with `must be between 50 and 99, or 0`, and a value written into the file by hand reads back as unset (the reclaim runs it as 95).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-18

## Decision

`kirocrew config set` and the Settings save of `resource_limits.slice_reclaim_trigger_pct` take only `0` (off) or 50 to 99, the values the page-cache reclaim runs as written; any other value is refused with `must be between 50 and 99, or 0` and nothing is written, and a value written into the config file by hand reads back as unset, which the reclaim runs as 95.

## Why

- A value from 1 to 49 was saved and read back as written while the reclaim ran at 95, so the setting had no effect and nothing showed it.
- Refusing at save closes the same class #55010 closed: a field declares the range its reader runs, here with its one off value beside it, because a single range cannot hold both `0` and 50 to 99.
- Making the loader drop 1 to 49 alone was rejected: the save would still answer success. Leaving the behaviour and documenting it was rejected for the same reason.
- Nothing changes for an unset key, `0` or 50 to 99.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/55125#issuecomment-7832792825 -- the maintainer decision, stated on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/55125 -- the report.
- https://github.com/kirodotdev/KiroCrew/pull/55010 -- the declared bound this extends.

# An environment variable, `KIROCREW_HEARTBEAT_TASKS`, turns HEARTBEAT.md task turns off and the heartbeat's upkeep keeps running

Summary: `KIROCREW_HEARTBEAT_TASKS=0` (or `false`, `no`) in the gateway's environment starts no turn for the tasks in `HEARTBEAT.md` while the heartbeat's backup, search index rebuild, retention and idle consolidation keep running; the tasks stay in the file, it is on when unset, and there is no config key or Settings field for it.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-15

## Decision

`KIROCREW_HEARTBEAT_TASKS=0` (or `false`, `no`), set in the gateway's environment, stops the heartbeat from starting any turn for the tasks in the workspace's `HEARTBEAT.md`, while the heartbeat's memory backup, search index rebuild, history and security event log retention and idle-session consolidation run as before; the tasks stay in the file, the gateway logs once at start that they are off, it is on when unset, and there is no config key or Settings field for it.

## Why

- A gateway where every turn must be started by a person could turn off crons (`--no-crons`) and AutoNudge (`KIROCREW_AUTONUDGE=0`) but not HEARTBEAT.md task turns; the only way was not to start the heartbeat, which also stopped backups, search indexing and retention.
- An environment variable in `KIROCREW_AUTONUDGE`'s form matches that switch, is set by whatever starts the gateway before any config is read, and is the smallest change that meets the request; nothing changes for anyone who does not set it.
- Options not chosen: a `heartbeat.*` config key shown in Settings, or both (more surface for no need the request named; a key can still be added later without breaking the variable); leaving it as it is.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/53202#issuecomment-7735485226 -- the decision, as a maintainer listed in `MAINTAINERS.md`.
- https://github.com/kirodotdev/KiroCrew/issues/53202 -- the request.

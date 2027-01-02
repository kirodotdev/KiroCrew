# A Mac that cannot grow its swap stops its heaviest background jobs

Summary: On macOS, while the kernel reports memory pressure CRITICAL and swap cannot grow (under 4 GiB of room in the swap files and on their volume), a thread that does not wait for the event loop stops the heaviest background jobs, several in one pass, until there is enough room, each with a notice in its chat; while swap can grow this rule stops nothing (supersedes the 2026-12-20 Mac memory-reading entry in part).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-27
Supersedes: 2026-12-20-with-the-runtime-fabric-on-a-mac-holds-no-work-back-for-a-memory-reading.md (in part: "holds back or refuses no work for a memory reading", only while the macOS kernel reports memory pressure CRITICAL and swap cannot grow)

## Decision

On macOS, while the kernel reports memory pressure CRITICAL and swap cannot grow
(less than 4 GiB of room left in the swap files and on their volume), Kiro Crew stops
KAS background jobs itself. A thread that does not wait for the gateway's event loop
reads the two conditions once a second. It stops several jobs in one pass, the job
whose processes hold the most `phys_footprint` first, until the jobs it stopped give
back about 8 GiB of room, twice the 4 GiB margin. Each stopped job gets a notice in
its chat that says why. There is no trigger on how fast the room falls. While swap can
grow, this rule stops nothing.

The cost is accepted: one pass can stop a few more jobs than the room strictly
needed. The stop ends background jobs only, so when other work fills the memory it can
end every running job and still not bring the room back.

## Why

- macOS does not end a background job or the engine when swap runs out. On a 24 GB
  M2 Mac (macOS 26.2) with 6 GB of disk free, 20 jobs of 1.6 GB took the kernel to
  CRITICAL in 30 s. It could not grow its swap ("vnode_setsize for swap files failed:
  28", then "low swap: failed to create swapfile"), its health check said "System is
  unhealthy", and its no-paging-space action found no process it may end. The Mac
  stopped answering, and 7 minutes later its watchdog panicked it ("no checkins from
  watchdogd in 92 seconds") and it restarted. Every job, the engine, the gateway and
  every other chat on that Mac were lost.
- The same 20 jobs with 95 GB of disk free swapped 17.6 GB, nothing was ended and all
  finished. On a 128 GB M1 Ultra Mac (macOS 26.7), 20 jobs of 8 GB swapped 57 GB, and
  jetsam ended only idle daemons. The kernel read CRITICAL in every one of these runs,
  so CRITICAL alone is no reason to stop a job. The reason is a swap that cannot grow.
- A stop that waits for the event loop comes too late. Between CRITICAL and a full
  swap there were about 25 s, and the loop stalled on paging for 16 to 45 s at a time.
  A stop on the loop, one job each 10 s, hung the Mac in 2 of 2 runs of 20 jobs.
- One job at a time frees too little when many jobs of a like size fill the room. The
  thread frees about 8 GiB of room in one pass, so the jobs that are left can keep
  running.
- The 2026-10-09 Decision stands: this stop is a reaper that races the growth, not a
  memory ceiling for the agent tree.
- The 2026-12-20 Decision rests on macOS reporting little available memory while its
  compressor and file cache still have room. A Mac that cannot grow its swap has no
  such room, so that reason does not hold there; everywhere else it stands.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/60734 -- Bolin's decision. The stop
  ships in the pull request that closes it.
- Measurements: PR 60385 macOS study, 2026-12-26 and 2026-12-27, on a 24 GB CodeBuild
  M2 Mac and a 128 GB EC2 Mac; samples, kernel log and panic
  report are kept with the study.
- Runs on the 24 GB Mac with about 8.6 GB of disk and swap room, 20 jobs growing to
  1.6 GB each unless noted:

  | Stop | Runs | Jobs stopped | Room at first stop | Result |
  |---|---|---|---|---|
  | On the loop, one job each 10 s (#60385) | 2 | 0 and 1 | 1.7 GB | Mac hung both times |
  | On the loop, several per pass, rate trigger | 1 | 0 | none | Mac hung |
  | Thread, several per pass, rate trigger | 3 | 8 each | 7.7 to 7.8 GB | everything else lived |
  | Thread, several per pass, rate trigger, 3.5 GB of disk free | 1 | 10 | 3.0 GB | everything else lived |
  | Thread, several per pass, 4 GiB margin only (this Decision) | 2 | 6 each | 3.7 to 3.9 GB | everything else lived |
  | Thread, margin only, one job growing to 20 GB beside ten of 300 MB | 1 | 1, the big one | 3.9 GB | everything else lived |
  | Thread, rate trigger, 98 GB of disk free | 1 | 0 | none | all finished |

  The rate trigger stopped jobs earlier but stopped more of them. The margin alone was
  enough, and it is the rule chosen here.

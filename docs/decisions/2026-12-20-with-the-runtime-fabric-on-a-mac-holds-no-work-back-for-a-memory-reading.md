# With the Runtime Fabric on, a Mac holds no work back for a memory reading

Summary: While the Runtime Fabric feature preview is on and the gateway's chats share engines, a Mac holds no work back for a memory reading: the best-effort macOS memory guards are lifted (supersedes the 2026-10-09 macOS agent-tree memory entry in part).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-20
Supersedes: 2026-10-09-macos-has-no-agent-tree-memory-ceiling.md (in part: "Keep `resource_limits.xdist_auto_cap` at its default (`-1`), so pytest-xdist `-n auto` inside an agent turn sizes itself to available memory", and the best-effort guards that entry leaves on macOS, only while the Runtime Fabric feature preview is on and the gateway's chats share engines)

## Decision

With the Runtime Fabric feature preview on and the gateway's chats sharing engines,
a gateway on macOS holds back or refuses no work for a memory reading: the sub-agent
memory floor, the macOS memory-pressure hold, the automatic pytest-xdist worker cap
that an agent's children get and the refusal of background work at a critical
reading are lifted, the agent budget sized by the machine (about 48 active sessions
on 8 GB, 112 on 16 GB) bounds active work, a stored `resource_limits.xdist_auto_cap`
and a stored `agent.spawn_min_memory_gb` other than its default keep their meaning,
and with the preview off, or where the chats do not share engines, main's guards
apply as before.

## Why

- macOS reports little available memory while its compressor and file cache still
  have room, so these guards held work back on a Mac that had memory to spare.
- The preview is off by default.
- The 2026-10-09 Decision stands unchanged: macOS has no agent-tree memory ceiling,
  and no macOS ceiling is built. Only its advice on `xdist_auto_cap` is replaced, and
  only while the preview is on and chats share engines. There `-1` sets no cap, and
  an explicit `-n N` or a stored `N` still bounds a suite. Its advice on
  `session.watchdog_rss_max_mb` stays.
- A stored `agent.spawn_min_memory_gb` equal to its default reads as no choice, so
  only another value brings the floor back. The pressure hold and the
  critical-reading refusal have no setting of their own.
- Measured on a 48 GB Mac (macOS 25.6) with a stand-in engine shaped like KAS: while
  swap stayed at 38 to 39 GB (kernel level WARN), the gateway reported `ample`, a
  person's chat answered in 0.36 to 0.37 s, and 10 of 10 workers were accepted and
  done in 44.4 s, with nothing held.
- Measured on 2026-12-21 on a 24 GB Apple M2 Mac (macOS 26.2) with the real KAS engine,
  at commit `aaa31691293` of the pull request's work, with memory filled until the
  kernel reported WARN and then CRITICAL and 8 sub-agents asked for: main, and the
  preview off, started none in 150 s and finished all 8 within 10 s of the memory being
  freed; the preview on started all 8 at once and finished them in 10 s. A person's
  chat answered in 0.7 to 1.7 s in all three. One run each, not on a smaller Mac.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56311#issuecomment-7933934901 --
  the maintainer's decision, restated on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/pull/51476 -- the pull request whose
  behaviour this entry records.
- `docs/architecture/resource-protection.md` -- the `macOS memory (none)` mechanism
  row.

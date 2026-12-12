---
title: Kiro Crew on a small machine — use less memory on 16 GiB or less, and give memory back when it runs short
status: draft
author: buluoray (drafted with an agent session)
created: 2026-12-10
last-audited: 2026-12-10
audited-at: d4411dc328
doc-pr: null
implementation-prs: []
tracking-issues: [20217, 37383, 42391]
supersedes: []
superseded-by: []
---

# RFC: Kiro Crew on a small machine

Status: draft. The repository owner asked for one document that covers every change
that makes Kiro Crew lighter on a 16 GB machine (2026-12-10). Each of 3.1, 3.3, 3.4 and 3.5 is
built and merged on its own PR against main (section 5).

- Section 3.2 (Crew's own MCP servers shared by default) is **measured, not proposed as
  a default yet**. The accepted `rfc-python-rust-hybrid-backend.md` (#19611, tracking
  issue #20217) decided it in its Phase 1. An implementation was built and measured on
  2026-12-10 and is not merged: with few live runtimes the share costs memory instead of
  saving it, which is the small machine's usual case (3.2 has the numbers).
- Sections 3.4 and 3.5 change choices other maintainers recorded: goal 2 of
  `rfc-host-memory-guard.md` (zejiangg) and #26950 (bolichen97). The repository owner
  decided both on 2026-12-10. Each section names the line it changes and the
  measurement behind the decision.

Code references were read at `d4411dc328` (main, 2026-12-10). Measurements are from one
Linux host (32 CPUs, 247 GiB) on 2026-12-10, with throwaway test gateways from a clone
of main at `64603eed46`, the bundled KAS engine 0.66.157, no Kiro sign-in and no message
sent, so no runtime in them ever ran a turn. Memory is the sum of PSS from
`/proc/<pid>/smaps_rollup`, so a page two processes share is counted once. Every
Windows and macOS number is NOT measured yet; section 9 lists what those runs must show.

## 1. Problem

A person on a 16 GB Windows laptop (about 11.7 GB of it usable) reported that Kiro
Crew ran 40 processes and held about 5.8 GB with three chats open, and that bots
stopped starting work with a message about virtual memory. A first measurement of main
on this host (2026-12-10, the "earlier run") found where the memory goes on Linux. The
3.2 table is a later run on the same host with the same steps; 3.7 uses the later run.

| State (Linux, defaults) | Processes | PSS MiB |
|---|---:|---:|
| Fresh gateway, no chat | 29 | 897-941 |
| 1 chat open | 35 | 1,329 |
| 3 chats open, no message | 47 | 2,103 |
| 5 chats open (pre-starts capped at 3) | 47 | 2,106 |

Where it goes (measured unless marked):

| Holder | Cost | Why it is there |
|---|---|---|
| Each chat's agent runtime (KAS `node`) | ~180 MiB PSS | one per chat; up to 3 started ahead of the first message (`PREWARM_MAX_LIVE` in `resource_status.py`) |
| Kiro Crew's own MCP servers, per runtime (`mcp-core`, `mcp-cron`, `mcp-guide`, `mcp-mate` in a plain chat) | ~205 MiB PSS per chat | each runtime starts its own copy; auto-share (`mcp_gateway/auto_share.py`, `candidates`) shares every other undecided stdio server and leaves the `kirocrew-*` servers to their own roster, which is empty |
| Warm headless browser (Linux, headless Chromium) | 457 MiB, 15 processes | warmed at gateway start (`_warm_wanted` in `dashboard/handlers/browser_harness_status.py`), no idle stop |
| The gateway itself | 265-280 MiB | |
| Embedding model, once loaded (not on this host: it used Ollama) | 944 MB private, 1,568 MB VmRSS on Linux, from `rfc-small-machine-embedding-release.md` §1 | loaded on first embed; 600 s idle unload on 16 GiB or less |

So one open chat costs about 385 MiB before any turn runs, and three are kept up
whether or not the person sends a message. The Windows report is about 2.6-2.8 times
the Linux total at three chats (the report does not say GB or GiB); the gap is not explained yet (section 10). On Windows each
Python or node process carries more private memory than on Linux, and the desktop app
adds Electron, but neither has been measured.

Today, when memory runs short, Kiro Crew holds new subagent starts, defers crons, and
shows the person a memory note (`notifications/resource_pressure.py`: sustained tight,
critical, recovery). It does not give back what it already holds: an idle chat's
runtime stays for 3600 s (`DEFAULT_SESSION_TIMEOUT` in `config/sections_defaults.py`),
its MCP servers stay with it, the loaded embedding model stays until its idle timer, and
the warm browser stays for the gateway's life.

## 2. Goals and non-goals

Goals:

1. On a machine with 16 GiB of physical memory or less, a default install holds less
   memory with the same chats open, with no setting for the person to touch. Target on
   Linux with three chats open and no message: from 2,090 MiB to about 860 MiB once
   3.1 and 3.5 are in (projection in 3.7).
2. When available memory runs short, Kiro Crew gives back memory it holds but is not
   using, by itself, cheapest for the person first. When memory is free again, it goes
   back to normal.
3. A machine with more than 16 GiB keeps today's behaviour, except where a change is
   right on every machine (the idle stop in 3.5), and the steps of 3.3 part 2 and 3.4
   part 2, which run only at `tight` / `critical`.
4. Nothing a person is using is released: a running turn, a chat with children or with
   processes it started, unsaved work.

Non-goals:

- No new setting and no new switch. Each change ships on by default. The existing
  opt-outs stay as they are.
- No new limit message. The memory notes that exist today stay; section 3.8 says what
  they offer after each phase.
- Turning a feature off is not a fix here. `session.eager_spawn: false` saves the most
  (3 open chats: 2,103 → 865 MiB, measured) but makes every chat's first message wait
  for a cold start. Where a section below does give up a speed-up on a small machine
  (3.1, 3.3 part 1, 3.5), the loss is listed as a cost with its size.
- Bug fixes under low memory, built separately without an RFC: an unclaimed pre-start
  is released only at the next chat open; a pre-start can be started and then killed
  3 s later when its own cost pushes free memory under the critical line; the held-start
  text sends the person to "close other apps" when Crew's own chats hold the memory.
- Releasing #48401 (idle path-resolver children stop) in a 0.14 build. It is on main; a
  release pick is not a design question.
- Sharing one agent process across chats. The `chat_runtime_sharing` feature preview
  (`acp/chat_runtime_sharing.py`, off by default) targets the largest per-chat holder,
  the `node` runtime. It has its own owner and preview path; this RFC does not change
  it. Each section says whether it counts chats or runtimes when the preview is on.
- The background-turn ceiling sized from memory: open PR #42610 owns it.
- Windows committed-memory reading: open PR #25800 owns it.

### 2.1 One rule for "small machine"

There is already one: `small_memory_host()` in `src/kiro_crew/embeddings_settings.py`.
It reads physical memory once per process through `platform_compat.host_total_mib`
(`sysconf` on Linux and macOS, `GlobalMemoryStatusEx` on Windows) and answers true at
16,384 MiB or less. A machine whose size cannot be read is not small. A container's own
limit is not part of it; the available-memory postures below handle a container.
Every section here uses this function and no other test. It stays where it is; an
importer that cannot afford to import `embeddings_settings` imports it at call time, as
`config/superseded_defaults.py` already does. A value derived from it is read through
a function at use, never frozen into a module constant at import, so tests can patch it.

"Available memory runs short" also has one rule already: the postures in
`resource_status.py` (`tight` at `agent.resource_pressure_gb` 4.0 GB available or less,
`critical` at `agent.resource_critical_gb` 2.0 GB or less), read from `MemAvailable`
clamped by cgroup headroom on Linux, the kernel figure on macOS, and
`min(ullAvailPhys, ullAvailPageFile)` on Windows. The resource-pressure notifier samples
it every 5 s while `tight` or `critical`. Sections 3.3 and 3.4 use these postures and
add no new threshold.

## 3. Design

| § | Change | Saves (source) | Small machine loses | Large machine | Decided by |
|---|---|---|---|---|---|
| 3.1 | Pre-start ceiling follows total RAM: 1 at 16 GiB or less, 3 above | ~770 MiB with 3+ chats open (estimate from measured parts) | 2nd and 3rd chat opened in a row: first message 11.1 s instead of 3.5 s (p50) | keeps 3 | this RFC |
| 3.2 | Crew's own MCP servers shared across chats: **measured, not proposed as a default yet** | ~130 MiB per live runtime minus ~285 MiB once (measured, Linux): −116 MiB at 3 chats, +174 MiB at 1 | at one runtime, 174 MiB more | same | not proposed; owner, 2026-12-10 |
| 3.3 | Embedding model: no repacked copy on a small machine; unload at `tight` | ~450 MB while loaded (setting text, not measured); ~610 MB more at `tight` (estimate) | slower background embedding; a reload wait after an unload | keeps both | this RFC |
| 3.4 | Idle chats: shorter idle timeout on a small machine; at `critical`, end idle chat runtimes, oldest first | ~385 MiB per idle chat (measured parts) | coming back costs a cold start and a resume | keeps 3600 s | owner, 2026-12-10 |
| 3.5 | Warm headless browser: not warmed at start on a small machine; stopped when idle everywhere | 457 MiB, 15 processes (measured, Linux headless) | the first `browser` call waits for Chromium to start | keeps warm start | owner, 2026-12-10 |
| 3.6 | The memory guard on macOS and Windows | a runaway tree | nothing | nothing | rfc-host-memory-guard §9 |

### 3.1 The pre-start ceiling follows total RAM

**Change.** The pre-start ceiling is read through one function (for example
`prewarm_ceiling()` in `resource_status.py`): 1 when `small_memory_host()`, 3 elsewhere.
The three places that use the fixed `PREWARM_MAX_LIVE` today read it instead:
`_PREWARM_BY_POSTURE` (3 at `ample` and `unknown`, 1 at `tight`, 0 at `critical`), and
`_RESUME_PREFETCH_MAX_LIVE` with the default argument of `_cap_armed_prefetches` in
`dashboard/chat_turn/eager_spawn.py`. All three are bound at import today, so the change
moves them to call time.

**Saves.** A pre-start holds one runtime (~180 MiB) and one set of Crew's MCP servers
(~205 MiB). With three or more chats opened, 2 fewer pre-starts save ~770 MiB, an
estimate from the measured parts (a whole run at 3 chats measured 2,090 MiB on main). With `chat_runtime_sharing` on, the
ceiling counts runtimes the pre-starts would start, as the comment over
`PREWARM_MAX_LIVE` already asks.

**Small machine loses.** The chat opened last still gets its first message on a warm
runtime. Opening a second and a third chat in a row and writing in the first of them
costs a cold start there: send to first token p50 11.1 s instead of 3.5 s
(`rfc-adaptive-warm-pool.md`, its timing table, n 5; not measured again here). With a
ceiling of 1, every chat open also replaces the previous unclaimed pre-start; row 6 of
section 4 counts how often that happens, and a pre-start younger than its own start time
is not evicted.

**Large machine.** Keeps 3.

**When.** Built after the low-memory pre-start bug fixes (section 2, non-goals), in the same
code after its fix.

**Relation to `rfc-adaptive-warm-pool.md`** (draft, #23831, author iamwhatever). Its
claimable pool takes its size from what `prewarm_allowance()` leaves after the live
pre-starts. A ceiling of 1 therefore also shrinks that pool on a small machine, to 0
whenever one pre-start is live. That is the intended result on a small machine; the
warm-pool RFC should say so when it is revised.

### 3.2 Crew's own MCP servers shared across chats (measured, not proposed as a default yet)

**Status: measured, not proposed as a default yet.** The repository owner decided on
2026-12-10, from the measurements below, not to merge the default. The share pays only
while many runtimes are live. After 3.1 a small machine with a few chats open holds one
runtime, and at one runtime the share costs about 174 MiB more than no share. Two things
would change that answer: a cheaper stub (the hybrid RFC's Phase 3, a native stub at an
estimated 3-5 MB instead of ~20 MB), or sharing only while enough runtimes are live
(open question 10.7). This RFC proposes neither; the section records the design and the
numbers so either can start from them.

**The decision this builds on.** `rfc-python-rust-hybrid-backend.md` (status
`accepted`, #19611, maintainer iamwhatever) Phase 1: "Stub and share all ten managed
Kiro Crew MCP servers by default", tracked by #20217 and not built. Its default, its
isolation prerequisites and its kill criterion ("any cross-session leak reverts the
roster default") stand and are not repeated here.

**The design that was built and measured** (implementation kept unmerged):

1. **Which servers.** `kirocrew-core` and the servers that already follow it
   (`MANAGED_STUB_FOLLOWERS` in `config/integration_sections.py`: cron, guide, mate,
   panel, dashboard, work, crew-log, debug). `kirocrew-computer` (tenant-nonce gated) and
   `kirocrew-secrets` (credential-bearing) stay out, as the followers list already
   leaves them out. This is narrower than the hybrid RFC's ten.
2. **Where the default lives.** `_resolve_stub_base` treats the leader as stubbed unless
   `stub_overrides["kirocrew-core"]` is `false`, when `mcp_gateway.enabled` is true. It is
   not done through the `stub_servers` field default: the loader builds that field from
   the file (`_resolve_stub_roster`), never from the dataclass default, and every install
   stores `[]` from its first save. With `enabled` false a stub would add a process
   without sharing, so the leader keeps today's answer there.
3. **Existing installs.** Every install would get the new default with no migration
   step. MCP Management always stores an off (`_record_stub_decisions`), so a person who
   turned `kirocrew-core` off keeps it off. The hybrid RFC's opt-out table says
   `stub_servers: []` means "no stubs, no broker"; on main that is already untrue (auto-
   share writes `true` overrides for third-party servers, so the broker runs with `[]`).
4. **The sharing switch.** Turning `mcp_gateway.enabled` on or off moves Crew's stubs
   too, so the in-process apply (`_apply_mcp_gateway_enabled`) must serve that move at
   once rather than wait for a gateway start.

**It would change the choice recorded in `docs/architecture/design-notes/mcp-stub-decoupling.md`**
(bolichen97). The note keeps the stub roster opt-in: "A topology change belongs behind a
choice rather than in a default", from 166 stub processes at ~15.3 MB PSS each on one
developer machine. Since 0.15.0 the note's own "Defaults since" bullet records that
auto-share stubs every other undecided stdio server, so Crew's servers are the one
stdio family still left per chat. For them the measurement gives the other answer:

| Per chat, Linux, measured parts (2026-12-10) | Not shared | Shared |
|---|---:|---:|
| Crew's 4 MCP servers in a plain chat | ~205 MiB (core 76, cron 50, guide 44, mate 44) | 4 stubs, ~80 MiB (~20 each) |
| Once per gateway | 0 | one shared set ~213 MiB + `gatewayd` 72 MiB |

So the share costs ~285 MiB once and saves ~125 MiB per runtime: it breaks even
at about the third runtime and saves ~1.2 GiB at 12 (estimate). An unmerged branch
was measured in whole runs on this host, main against the branch head, same steps (no message
sent, so no turn ran):

| Open chats | main: processes / PSS MiB | share-on branch: processes / PSS MiB |
|---|---:|---:|
| 0 (fresh) | 29 / 859 | 30 / 946 |
| 1 | 35 / 1,327 | 40 / 1,501 |
| 3 | 47 / 2,090 | 52 / 1,974 |
| 5 (3 runtimes, pre-start ceiling) | 47 / 2,103 | 52 / 2,087 |

All three runtimes came up with the share on.
With the pre-start ceiling at 3, a default install with a few chats open holds at most
3 runtimes, so the share alone saves little there (−116 MiB at 3 chats), costs 174 MiB
at one chat, and adds 5 processes (gatewayd and 4 shared backends). The saving grows with
the number of live runtimes: chats that were used and are still inside their idle
timeout, subagents, and bot workers, each of which otherwise starts its own four Crew
servers. 3.1 and 3.4 cut the live runtimes, so on a small machine the share pays
only where many stay live anyway (bot workers, subagents); this is the case the hybrid RFC measured (38-44 per-session server
processes on one host). The process COUNT per chat does
not fall (four stubs replace four servers); only memory does, and the hybrid RFC's
Phase 3 (a native stub) is meant to cut the stubs further. A Python stub idles at 27-35
MB elsewhere (#20640; hybrid RFC §2.4). At 35 MB the per-chat saving falls to ~65 MiB
and break-even moves to about the fifth chat. On Windows each stub is a private
`python.exe`, so the Windows saving is a merge criterion (section 5), not an inference.

If the default is proposed later, its PR edits that note to say why Crew's servers are
the exception.

**Opt-outs, unchanged:** `stub_overrides: {"kirocrew-core": false}` (what MCP Management
writes when the person turns it off) puts all of Crew's servers back per chat; one
follower can be turned off the same way; `mcp_gateway.enabled: false` keeps every server
per chat.

**Where no shared sandbox can be built.** On Linux and macOS gatewayd starts a shared
backend inside the one global `standard` sandbox, and refuses the share where none can
be built; the server then runs per chat (`docs/architecture/mcp.md`, "Stub launch
approval"). If the stub cannot reach gatewayd, its breaker runs the server itself
(`mcp_gateway/stub_fallback.py`, `fallback_exec`). Both give today's topology, not a
broken chat; a later default's PR must test the first.

**Risks a later default must clear.**

1. In the earlier run, with the share on, the third chat's runtime did not come up
   within 100 s. The later run did not repeat it: all runtimes came up. Stubs fall
   back to running their server per chat when the gateway's code fingerprint differs
   from theirs (a checkout changed under a running gateway), which a run must rule out.
2. #45945 (open): with `kirocrew-work` and `kirocrew-dashboard` stubbed, a long bot
   chat's calls flip between working and "identity could not be verified strictly".
   Sharing by default puts every bot on that path. A later default's PR reproduces it or
   rules it out on main.
3. The hybrid RFC's Phase 1 prerequisites: no tool on a shared backend reads session
   identity or defaults from its process environment, and a two-caller isolation test
   per server. `kirocrew-guide`, `-mate`, `-panel`, `-work`, `-crew-log` and `-debug`
   have no such test yet.
4. A shared backend is one failure domain: a slow call queues others, and a crash hits
   every chat until the breaker falls back.
5. On Windows a shared backend runs outside the global sandbox (the `mcp_gateway.enabled`
   row in `config/superseded_defaults.py`: "outside it on Windows"), so Crew's servers
   leave each chat's Job and its memory ceiling there. Section 7 covers it.

### 3.3 The embedding model on a small machine

**Change, two parts.**

1. `memory.embedding_weight_repack` resolves to off on a small machine. It is a `bool`
   field today (`config/memory_sections.py`). Like `embedding_idle_evict_secs` it gains
   an `"auto"` value as the shipped default: off when `small_memory_host()`, on
   elsewhere. A stored `true` or `false` is kept, and a stored `true` on a small machine
   gets a report-only `SupersededDefault` row, as the idle-evict row does. The cost of
   `"auto"` (a union type in the Settings widget, `config set` and the schema baseline) is
   accepted: a load-time default cannot tell a stored `true` from the shipped one, which
   is the reason `embedding_idle_evict_secs` took the same shape.
2. At `tight`, the loaded model is unloaded unless an embed is running or the model was
   loaded in the last 10 minutes. The next embed loads it again. The 10-minute hold stops
   a load-unload loop: on a small machine a person showing up loads the model
   (`embeddings_shared.warm_embedder_for_person`), and a host that stays `tight` (a 4 GB
   container is always `tight`, since `resource_pressure_gb` is a fixed 4.0) would
   otherwise unload it on the next sample.

**Saves.** Part 1: about 450 MB while the model is loaded (the setting's own text; NOT
measured). Part 2, with part 1 in: the rest of the loaded model, ~610 MB by the model
file's size (estimate; whether the 944 MB private figure includes the repacked copy is
not measured).

**Small machine loses.** Part 1: background embedding gets slower (not measured; row 9),
and new vectors differ very slightly from stored ones (row 10). Part 2: a search right
after an unload waits for the load (1.53 s on Linux aarch64 with the file in the page
cache, from #26348; a cold Windows disk is not measured).

**Large machine.** Keeps the repacked copy. Part 2 fires only at `tight`.

**Relation.** This extends `rfc-small-machine-embedding-release.md` (implemented,
#37128), and the hybrid RFC's "Considered and not proposed" table, which left out
"Unload the embedder when idle" for reload cost. Part 2 is narrower: only under
pressure, and never in the 10 minutes after a load. Its implementation PR edits the
embedding RFC in the same PR. Part 1 is blocked on rows 9 and 10.

### 3.4 Idle chats on a small machine

**Change, two parts.**

1. `session.timeout_secs` gains an `"auto"` value as the shipped default: 900 s when
   `small_memory_host()`, 3600 s elsewhere. A stored number is kept, with a report-only
   `SupersededDefault` row on a small machine. `session.automated_idle_timeout_secs`
   (0, off) is not changed; it still applies only when shorter.
2. At `critical`, on the notifier's sample, end the runtime of one idle chat: no turn
   running, no children (subagents, workers), no live process the chat started (a shell
   job, a dev server, a monitor or a `wait`), not a bot's own session, and not started in
   the last minute. Oldest first, one per sample, until the posture leaves `critical`.
   It goes through the same session end the idle timeout uses: the transcript stays, and
   the next message resumes the chat on a new runtime. Nothing is shown to the person.
   With `chat_runtime_sharing` on, a shared runtime is ended only when every chat on it
   qualifies.

**Saves.** ~385 MiB per idle chat (runtime plus its MCP servers; measured parts; a
runtime after a turn is larger and not measured, row 12).

**Small machine loses.** Coming back to a chat after 15 minutes costs a cold start and a
resume on the first message (at least the 11.1 s p50 cold start of 3.1; the resume is
not measured, row 3). The 900 s figure is proposed, not derived; row 3 decides it.

**Large machine.** Keeps 3600 s. Part 2 only fires at `critical`.

**What it changes, and who decided.** `rfc-host-memory-guard.md` (implemented, author
zejiangg, doc PR #39188) §3 goal 2: "Never stop the gateway, a session host, an MCP
server, or any process outside Crew's session trees." Part 2 ends a session host's
runtime under pressure, through the session's own end path rather than the guard's kill.
The repository owner decided on 2026-12-10 that an idle session, as defined above, may be
ended at `critical`. The reason is the measurement: at `critical` (2.0 GB available or
less) each idle chat holds ~385 MiB nobody is using, the guard may otherwise stop only a
test or tool tree, and nothing else gives memory back until the 3600 s timer. The
implementation PR amends goal 2 in the same PR. `rfc-leaked-runtime-reclaim.md` (draft,
iamwhatever) proposes one reconciler as the only arm that reclaims leaked runtimes; part
2 ends live, owned runtimes, not leaked ones, so it does not add a second reclaim arm.

### 3.5 The warm headless browser

**Change.** On a small machine, the headless Kiro Chromium is not warmed at gateway
start; it starts at the first `browser` call. On every machine, a browser with no page
in use and no call for 30 minutes is stopped, and the next call starts it again. The 30
minutes is proposed, not derived.

**Saves.** 457 MiB and 15 processes (measured, Linux headless). It does not apply to the
reported Windows case: with Edge as the browser, `_warm_wanted` does not warm it.

**Small machine loses.** The first `browser` call waits for Chromium to start (not
measured, row 11).

**Large machine.** Keeps the warm start; gains only the idle stop.

**What it changes, and who decided.** #26950 (author bolichen97, merged 2026-11-03)
warms the browser at gateway start so a headless Chromium is connected before anyone asks
for it. The repository owner decided on 2026-12-10 that a small machine does not warm it.
The reason is the measurement: the warm browser is the largest single holder
at a fresh start (457 of 941 MiB, 15 of 29 processes, Linux), held whether or not any chat
ever browses, while skipping it costs one wait on the first `browser` call.

### 3.6 The memory guard on macOS and Windows

`rfc-host-memory-guard.md` stops a tree only on Linux, and defers macOS and Windows
(its §4.6 and §9). `kill_process_tree_pinned` exists in `platform_compat_kill.py`. This
RFC builds nothing for it; it is listed so the small-machine work has the whole picture,
and it is built under that RFC.

Considered and dropped: the watchdog RSS limit by RAM. `DEFAULT_WATCHDOG_RSS_MAX_MB`
(4096, `config/sections_defaults.py`) was raised from 1536 because healthy workflow trees
read 2.4-2.6 GB (its own comment); any lower small-machine value recycles healthy
sessions after a heavy turn.

### 3.7 Projected total

Linux, three chats open, no message, small machine:

| After | PSS MiB | Source |
|---|---:|---|
| Today | 2,090 | measured (main) |
| 3.2 | 1,974 | measured (share-on branch) |
| 3.1 | ~1,320 | estimate: two fewer runtimes at ~385 MiB |
| 3.1 + 3.2 | ~1,500 | estimate: one runtime with the share on measured 1,501 |
| 3.1 + 3.5 | ~860 | estimate; the proposed end state (3.2 is not proposed) |

With 3.1 in, three open chats hold one runtime, and at one runtime the share costs
memory instead of saving it. That is why 3.2 is measured, not proposed as a default
yet: it helps only once several runtimes are live (used chats inside their idle
timeout, subagents, bot workers), until a cheaper stub or open question 10.7 changes
that.

### 3.8 What the person sees

The memory notes stay as they are (`notifications/resource_pressure.py`). Their "Reduce
memory use" button (`notifications/memory_sharing_hint.py`) appears while MCP sharing can
be turned on (`mcp_sharing_can_turn_on` in `dashboard/handlers/mcp_gateway_routes.py`).
No phase adds a note, a banner or a button.

## 4. Measurement plan

One table for the whole RFC. Each row is taken on main before the change and on the
change's PR head, on the same machine with the same steps.

| # | Measure | Sections | Linux host, today | 16 GB Windows | 16 GB macOS | 64 GB host |
|---|---|---|---|---|---|---|
| 1 | Process count, fresh start and with 1, 3, 5 chats open (no message) | all | measured, defaults and the 3.2 build (3.2's table) | needed, by image name (`KiroCrew.exe`, `node.exe`, `python.exe`) | needed | needed |
| 2 | Summed memory at the same points: PSS on Linux; private working set and system commit charge on Windows; footprint on macOS | all | measured (PSS) | needed | needed | needed |
| 3 | Time to first token of a chat after 0, 15 and 60 idle minutes | 3.1, 3.4 | NOT measured (no sign-in) | needed | needed | needed |
| 4 | Time of a chat's first message right after it is opened, with and without a pre-start | 3.1 | NOT measured; 11.1 s vs 3.5 s p50 quoted from `rfc-adaptive-warm-pool.md` | needed | needed | needed |
| 5 | Time of the first Crew tool call in a new chat | 3.2 | NOT measured (no sign-in); time until a new chat's Crew servers or stubs were up: 1.6-2.8 s main, 1.8-3.4 s with the share | needed | needed | needed |
| 6 | Pre-starts started and killed per hour of normal use | 3.1 | NOT measured | needed | needed | needed |
| 7 | Rows 1-2 with memory made short (Linux: the gateway in its own `systemd-run --user --scope -p MemoryMax=3G`; Windows and macOS: another app holding memory to ~2.3 GB available; a 4 GB container) | 3.1, 3.3, 3.4 | measured for defaults at 3 GiB | needed | needed | not needed |
| 8 | Gateway memory before and after the first memory search, repack on and off | 3.3 | NOT measured (this host used Ollama) | needed | needed | needed |
| 9 | Background embedding throughput, repack on and off | 3.3 | NOT measured | needed | needed | needed |
| 10 | Recall ranking on an existing store after vectors are written without repack | 3.3 | NOT measured | not needed | not needed | needed once |
| 11 | First `browser` call time, cold vs warm | 3.5 | NOT measured | needed if Chromium is the browser | needed | needed |
| 12 | Memory per chat after one turn, then after 15 idle minutes | 3.4 | NOT measured | needed | needed | needed |

A change merges only when its rows show it saves what this document says on the small
machine and costs the large machine nothing measurable (rows 3-6 within run-to-run noise
there). Rows marked needed for Windows are merge criteria, not release criteria: insider
builds are cut from main.

## 5. Migration plan

Each phase is one PR against main, independent of the others and abandonable.

| Phase | PR | Exit criteria |
|---|---|---|
| 1 | 3.1, pre-start ceiling | Rows 1, 2, 4 and 6 on a small machine; a 64 GB host still pre-starts 3. Built after the pre-start bug fix. |
| 2 | 3.3 part 2, unload at `tight` | Row 7 shows the model released within one notifier sample of `tight`, never in the 10 minutes after a load, and no embed in flight stopped. |
| 3 | 3.3 part 1, repack auto | Rows 8-10. |
| 4 | 3.4 | Rows 3, 7 and 12; tests that a chat with a running turn, children or a live process it started is never ended; `rfc-host-memory-guard.md` goal 2 amended in the same PR. |
| 5 | 3.5 | Rows 1, 2 and 11; a large machine still warms at start. |

3.2 has no phase. If a cheaper stub or an answer to 10.7 makes it pay with one runtime,
its PR needs: rows 1, 2 and 5 on Linux and Windows showing a saving at one and at three
runtimes; #45945 reproduced or ruled out; a two-caller isolation test per follower; and
the hybrid RFC's opt-out row and the stub-decoupling note corrected in the same PR.

This document's row in the index in `docs/request-for-change/README.md` lands in the same PR as the document.

## 6. Backward compatibility

- No setting is removed or renamed. Each new `"auto"` value is the shipped default; a
  stored number or boolean is kept as the person's choice, and `kirocrew config defaults`
  names the new default.
- 3.2 is not proposed, so nothing changes for MCP stubs. If it is proposed later, it
  rewrites no stored value, and a stored off for `kirocrew-core` is kept.
- A large machine keeps every value it has today except the browser idle stop in 3.5
  and the steps of 3.3 part 2 and 3.4 part 2, which run only at `tight` / `critical`.

## 7. Security considerations

- If 3.2 is proposed later: it widens sharing to Crew servers that hold per-user state (cron, work, crew-log). The
  guard is the caller block gatewayd verifies and injects, not the backend's process
  environment. The hybrid RFC's §6 makes the environment-read removal and the per-server
  isolation tests prerequisites; this RFC keeps them so. Crew's servers are launched from
  Kiro Crew's own install, so their launch needs no approval (`_is_managed_launch` in
  `mcp_gateway/rewriter_launch.py`), as today when the leader is stubbed.
- If 3.2 is proposed later: on Linux and macOS a shared backend runs in the one global `standard` sandbox; where
  none can be built the share is refused and the server runs per chat. On Windows a
  shared backend runs outside the sandbox. Crew's servers there leave the per-chat Job
  and its memory ceiling, the same as every auto-shared server already does. They are
  Kiro Crew's own code, launched from its install, and reach only what the verified caller
  block allows; the Windows run (section 9) confirms no Crew server's memory grows
  unbounded without that ceiling.
- 3.4 ends a runtime only through the session's own end path; it never stops a process
  tree the session did not start, and never a chat with a running turn, children or a
  live process it started.
- 3.3 and 3.5 change when memory is released, not what can be reached.

## 8. Alternatives considered

| Alternative | Why not |
|---|---|
| `session.eager_spawn: false` on a small machine | Saves the most (measured 2,103 → 865 MiB at 3 chats) but makes every first message a cold start (11.1 s p50). 3.1 keeps one pre-start. |
| A "low memory mode" switch in Settings | A new switch a person has to find. The machine's size and the posture already say when to act. |
| `chat_runtime_sharing` on by default instead | It removes the largest holder (`node` per chat) but is a preview with its own open work; this RFC leaves its default to its owner and keeps each section correct when it is on. |
| Count limits ("at most N chats open") | A limit a person hits. Releasing idle holders (3.4) gets the memory without one. |
| A native stub first (hybrid RFC Phase 3) | Cuts each stub from ~20-35 MB to an estimated 3-5 MB, but needs a native package on five platforms. It is one of the two things that would let 3.2 pay with one runtime. |
| A lower watchdog RSS limit on a small machine | Recycles healthy sessions; see 3.6. |

## 9. What only the Windows and macOS runs can show

On a real 16 GB Windows 11 machine (and the reporter's ~11.7 GB usable size if
possible), and on a 16 GB Mac, desktop app, default config, signed in, at main and at
each phase's PR head:

1. Rows 1 and 2 of section 4: by image name, private working set and commit charge per
   process (Windows) or footprint (macOS), at fresh start, 1, 3 and 5 chats (no message),
   one message in each, and after 15 and 65 idle minutes.
2. Windows: system commit charge, commit limit, and `ullAvailPhys` against
   `ullAvailPageFile` at each step (the posture reads the smaller).
3. For a later 3.2 default, row 5 with 3.2 on and off: `python.exe` count and private bytes per stub and per
   shared backend, and the first Crew tool call's time.
4. Row 7: with about 2.3 GB available, open 4 chats; count `node.exe`; read the gateway
   log for `runtime kill`.
5. Row 8 with repack on and off.
6. A subagent start below 3 GB available: the exact held text and what the dashboard
   offers.

## 10. Open questions

| Question | Blocks |
|---|---|
| Whether #45945's identity flip happens on main with Crew's servers stubbed | a later 3.2 default |
| Why the Windows report is about 2.6-2.8 times the Linux total at three chats | the Windows targets of every phase |
| Background embedding speed and recall ranking without the repacked copy | Phase 3 |
| Is 900 s the right small-machine idle timeout, or should idle chats be ended by the posture alone? | Phase 4 |
| How long a browser may sit idle before it is stopped (30 minutes proposed) | Phase 5 |
| 10.7: should Crew's servers be shared only while enough runtimes are live, since one runtime with the share on measured +174 MiB? | a later 3.2 default |

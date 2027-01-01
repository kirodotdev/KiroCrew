---
title: Small machines release the embedding model sooner, and nothing waits for it
summary: "Asked for 2026-11-13 and accepted 2026-11-14 by the repository owner in the conductor chat; implemented by [#37128](https://github.com/kirodotdev/KiroCrew/pull/37128) (`small_memory_host()` and the `\"auto\"` resolution in `src/kiro_crew/embeddings_settings.py`, `keep_warm()` in `embeddings_llama.py`, the warm-up at dashboard focus and send and at channel admission); the shipped behaviour is owned by `docs/system-specs/modules/memory-skills-hooks.md`. Before it, verified at `911bde870d`: `_DEFAULT_IDLE_EVICT_SECS = 3600.0` in `src/kiro_crew/embeddings_settings.py`, `embedding_idle_evict_secs` is an `int` field in `src/kiro_crew/config/memory_sections.py`, and nothing unloads the embedding model sooner on a small machine or loads it at channel admission."
status: implemented
author: kirocrew agent session, directed by the repository owner
created: 2026-11-13
last-audited: 2026-12-08
audited-at: 06f8576bda
doc-pr: null
implementation-prs: [37128]
tracking-issues: [26319, 37556]
supersedes: []
superseded-by: []
---

# RFC: Small machines release the embedding model sooner, and nothing waits for it

Status: implemented. The repository owner asked for this change in the conductor chat on
2026-11-13 and accepted this document on 2026-11-14. It is implemented by
[#37128](https://github.com/kirodotdev/KiroCrew/pull/37128). Section 2.6 holds the
rows. Its first half is what #37128 measured: Windows on a real 16 GiB machine, and
macOS simulated on a 24 GB Mac. Its second half was taken later for
[#37556](https://github.com/kirodotdev/KiroCrew/issues/37556), on real machines with
8 GiB and nothing patched: a Mac, four Linux machines, and the channel row on Windows
(Limit 2). This document
landed first because it changes a shipped default (`memory.embedding_idle_evict_secs`),
and the First Principles lane reads that decision off the base branch. The code
references of sections 1 to 2.5 were read at `911bde870d`, before the implementation;
the first half of section 2.6 was measured at `52a3af8267a3`, a commit of #37128, and
the second half at `06f8576bdaa0` (macOS) and on the 0.14.3 release (Linux, Windows).

## 1. Problem

The local embedding model (the bundled Qwen3 0.6B GGUF, run in process by llama.cpp)
is the largest single part of a gateway's memory. Measured on Linux in one process
with the real `LlamaCppEmbedder`:

| State | VmRSS | RssAnon (private) |
|---|---:|---:|
| Before the first load | 48 MB | 36 MB |
| Loaded | 1,568 MB | 944 MB |
| After the idle unload | 74 MB | 51 MB |

The model stays loaded for `memory.embedding_idle_evict_secs` after the last embed:
3600 s by default (`_DEFAULT_IDLE_EVICT_SECS` in `src/kiro_crew/embeddings_settings.py`).
A 2-hour soak in [#26319](https://github.com/kirodotdev/KiroCrew/issues/26319) showed
the gateway at 1,773 MB until exactly 3,600 s after its last embed, then 297 MB. On a
16 GiB laptop that is about 9% of all memory, on 8 GiB about 18%, held for an hour in
which a browser, an editor and the agent engines compete for the same memory.

[#26319](https://github.com/kirodotdev/KiroCrew/issues/26319) and
[#26348](https://github.com/kirodotdev/KiroCrew/pull/26348) propose 600 s for every
machine. The data posted on #26348 puts the cost at about 35 more reloads a day and
about 66 s a day of added waiting at its measured usage, and the reload at 1.53 s
(Linux aarch64, model file in the page cache). That proposal changes larger machines
that do not need it, and a person whose context build needs a vector during a reload
waits for it. This RFC narrows it to small machines and removes the wait.

Two side effects must not come with it:

1. **A person waiting for the reload.** The first turn that needs a vector after an
   unload waits for the load inside its build.
2. **An operator's choice read as the default.** `config.json` is a full
   materialization of the schema: every field is written whether or not anyone set it,
   and the config layer has no per-key provenance (`docs/system-specs/modules/config.md`,
   "Superseded Defaults"). A stored 3600 cannot be told apart from the shipped default,
   so reading it as the default would override an operator who chose an hour on purpose.

## 2. Proposal

### 2.1 Which machines are small

Physical memory of 16 GiB or less (`platform_compat.host_total_mib`: `sysconf` on Linux
and macOS, `GlobalMemoryStatusEx` on Windows), read once per process. 16 GiB exactly,
because a 16 GB machine reports at most 16,384 MiB on every platform (macOS exactly
that, Linux and Windows a little less) and the next common size reports over
30,000 MiB. A machine whose size cannot be read is not small, so it keeps today's
behaviour. A container's own memory limit is not part of this rule.

### 2.2 A new `"auto"` value: no stored number is ever guessed at

`memory.embedding_idle_evict_secs` becomes `int | str` with the default `"auto"`, the
same shape as `agent.session_start_concurrency`:

| Stored value | Small machine | Any other machine |
|---|---|---|
| `"auto"`, missing, or not a number | 600 s | 3600 s |
| any number of seconds >= 0, 3600 included | that number | that number |
| `0` | never unload | never unload |

600 s is the idle release the local speech model already uses (`stt.idle_evict_secs`).

A fresh install writes `"auto"`. An existing install keeps the number it has, 3600
included, so nothing changes under anyone who did not ask for it. The change is
announced through the existing superseded-default registry
(`config/superseded_defaults.py`): one report-only row,
`memory.embedding_idle_evict_secs` `3600 -> "auto"`, whose `applies` predicate is "this
is a small machine" (elsewhere `"auto"` is 3600, so a stored 3600 is not drift).
`kirocrew doctor` and `kirocrew config defaults` show it; `--adopt` takes `"auto"`,
`--keep` keeps the hour. It is report-only, not auto-adopt: an hour is something an
operator sets on purpose, which is the line `config.md` draws for auto-adoption.

### 2.3 The model is loaded again as soon as a person shows up

`keep_warm()` on the embedding backend restarts a loaded model's idle clock, or starts
the background load. It never blocks its caller and never builds an embedder the
process had not built. It runs off the event loop, on a small machine only, at:

| Signal | Where |
|---|---|
| A person opens, focuses or types in a dashboard chat | `dashboard/ws.py` `_handle_slot_focused` |
| A dashboard message is received, with or without a focus frame | the dashboard chat-send handler |
| Any channel message (Slack, Discord, Telegram, Teams and the rest) | `messaging/dispatch_admission.py`: `admit_inbound_callback` and `hold_inbound_callback`, after a granted reservation, for a routed message |

Channel admission is the one seam every channel's dispatch callback passes, after the
transport has authorized the sender, so a stranger's message never reaches it. The raw
Slack envelope admission in `slack/events.py` and Discord's monitor completions pass no
route and do not warm.

### 2.4 Measured: no channel message waits

A real gateway with its real Telegram channel, pointed with `TELEGRAM_API_BASE_URL` at a
loopback stand-in for the Bot API, on Linux x86_64, every turn through the product's
admission, session start, context build and model turn. The operator timeout was 45 s
so the model unloaded between rows. The first build had no early load; the second had
the admission early load of 2.3. Load wait is the time the context build waited for
the model:

| Case | Without the early load | With it |
|---|---|---|
| New conversation, model unloaded | 1,235 to 1,308 ms, median 1,262 (n = 7) | 0 ms (n = 5) |
| New conversation, model loaded | 0 ms | 0 ms (n = 5) |
| Follow-up in a live conversation, model unloaded | 0 ms (n = 6) | 0 ms (n = 5) |
| Follow-up in a live conversation, model loaded | 0 ms (n = 4) | 0 ms (n = 5) |
| Message received to first reply text, new conversation, median | unloaded 8,233 ms, loaded 6,981 ms | unloaded 6,978 ms, loaded 7,425 ms |

Why it holds: the build that embeds is a new conversation's session-start build
(`build_message` sets the embedding deadline only around `build_session_context`), and
it starts about 2 s after admission, behind the ACP session start. The reload took
1.3 s every time. A follow-up's build does not embed, so it never waits for the model.

### 2.5 The model is never unloaded under work

The evictor refuses while an embed is between its entry and its vector (a build, a
recall, a write), while a background sweep pauses between two texts, while a job is
queued, while inference holds the lock, and while a load is running. These refusals
come with [#36612](https://github.com/kirodotdev/KiroCrew/pull/36612); the
implementation of this RFC builds on them and changes none of them.

### 2.6 Measured on Windows, macOS and Linux

Windows and macOS each ran two packaged builds, n = 3, one gateway at a time: "before" is the
merge-base `e5d20ea7417e`, "after" is the implementation at `52a3af8267a3`. The later
heads of #37128 carry the same `src/` and `test/` change, rebased.

**Windows: a real 16 GiB machine, nothing patched.** One Windows Server 2025 cloud
virtual machine, run at 16 GiB (15,996 MiB reported, 4 CPUs) and at 32 GiB (32,124 MiB
reported, 8 CPUs). "Memory part" is the `memory=` share of the turn's context build,
the part that waits for the model.

| Row | Before | After |
|---|---|---|
| 16 GiB: `small_memory_host()` | not in this build | true |
| 16 GiB: `"auto"` and a missing value resolve to | 3600 s | 600 s |
| 16 GiB: new dashboard chat, model unloaded, sent about 10.1 s after the open: the model loads | at the send (10.839, 10.711, 10.695 s after the open) | at the open (0.645, 0.715, 0.744 s after it) |
| 16 GiB: that chat's memory part | 515, 578, 563 ms | 62, 172, 125 ms |
| 16 GiB: send to a chat that was never opened, model unloaded: memory part | under 1 ms, 3 of 3 | under 1, 15, under 1 ms |
| 16 GiB: `"auto"`, unload line after the turn ended | | 610.1, 593.3, 593.7 s (under 600 s where the turn's last embed came a few seconds before its end) |
| 16 GiB: gateway working set just before the unload, and 20 s after it | | 1,359.8, 1,349.6, 1,350.9 MiB, then 304.7, 308.0, 308.4 MiB |
| 16 GiB: stored 3600 read as; report row of 2.2 | 3600; none | 3600; shown |
| 32 GiB: `small_memory_host()`; `"auto"` resolves to | not in this build; 3600 s | false; 3600 s |
| 32 GiB: new dashboard chat, model unloaded: the model loads | | at the send, 3 of 3 |
| 32 GiB: stored 3600 read as; report row of 2.2 | 3600; none | 3600; none |

The Windows run took the dashboard paths only. It did not run a channel message.

**macOS: simulated small machine.** A 24 GB Mac (`hw.memsize` 24,576 MiB). No Mac with
16 GB or less was available, so for the last column `platform_compat.host_total_mib`
was patched to return 16,384; `small_memory_host()` and its threshold ran as shipped.
"Load wait" is the measure of 2.4, taken with the same loopback Telegram stand-in and
read from a logging-only line added to every build in the table.

| Row | Before | After, size reading untouched (24 GB) | After, reading set to 16,384 MiB |
|---|---|---|---|
| `host_total_mib()`; `small_memory_host()` | 24,576; not in this build | 24,576; false | 16,384; true |
| `"auto"` resolves to | 3600 s | 3600 s | 600 s |
| New channel conversation, model unloaded: load wait | 674, 696, 730 ms | 665, 677, 715 ms | 0, 0, 0 ms |
| New dashboard chat opened as the UI opens it, model unloaded: load wait | 829, 1,281, 864 ms | 753, 957, 896 ms | 0, 0, 0 ms |
| Dashboard send with no focus frame, model unloaded: load wait | 675, 681, 682 ms | 675, 681, 682 ms (675, 697, 687 ms in an earlier run) | 625, 623, 634 ms (640, 645, 952 ms in an earlier run) |
| Follow-up in a live conversation: load wait | 0 ms | 0 ms | 0 ms |
| Stored 3600: the model 660 s after the last turn | | | still loaded |
| Then switched to `"auto"` | | | `Unloaded the embedding model after 600 s idle`; gateway RSS 1,837 MB, then 384 MB |
| Stored 3600 read as; report row of 2.2 | 3600; none | 3600; none | 3600; shown |

The middle column shows the macOS memory reading returns the machine's real size
and a larger Mac is unchanged. The last column shows the small path behaves as it does
on Linux once the machine counts as small. It does not show a real small Mac counting
as small; the real Mac further down does.

The dashboard send with no focus frame can still wait (Limit 5): its load starts at
the send, and on this Mac the dashboard's own build started before the load finished.

**Linux, larger machine.** On a 30 GB Linux machine (31,560 MiB reported) the after
build answered `small_memory_host()` false, resolved `"auto"` and a missing value to
3600 s, kept a stored 1800, 3600 and 0, showed no report row, and ran `keep_warm` 0
times across 3 gateways and 6 dashboard sends.

**Real machines with 8 GiB, nothing patched.** The rows from here on were taken for
[#37556](https://github.com/kirodotdev/KiroCrew/issues/37556). The load-wait line of 2.4
is not in a shipped build, so they report what an unpatched gateway logs at `INFO`: the
`Loaded embedding model` and `Unloaded the embedding model` lines, and the `memory=` part
of the build's `Context timings [build_session_context]` line ("memory part"). The
channel is the gateway's Telegram channel on a loopback stand-in, as in 2.4. Unless a row
says otherwise the instance was not signed in to Kiro, so each turn ran admission,
session start and the session-start context build and stopped at the model call.

**macOS: a real Mac with 8 GB.** MacBook Neo, Apple A18 Pro, `hw.memsize` 8,192 MiB,
macOS 27.2.1, `main` at `06f8576bdaa0` from a source checkout, n = 3 unless shown. The
machine was in daily use and swapping (5.9 to 11.4 GB of swap in use).

| Row | Result |
|---|---|
| `host_total_mib()`; `small_memory_host()` | 8,192; true |
| `"auto"`: unload line after the last use | 599, 599, 600 s |
| Gateway footprint before the unload, and after | 1,078, 1,072, 1,071 MB, then 320, 313, 340 MB |
| Gateway RSS through the same runs | 31 to 134 MiB before and after: most of the process was compressed or swapped |
| New dashboard chat opened in the UI, model unloaded: the model loads | at the open, 3 of 3 (1.4 to 2.5 s, finished about 9 s before the send) |
| That chat's memory part; with the model loaded throughout | 560, 701, 644 ms; 560, 532, 669 ms |
| New channel conversation, model unloaded: the model loads | at admission, 4 of 4 (1.6 to 1.8 s, finished about 4 s before the build) |
| That conversation's memory part; with the model loaded | 820, 762, 1,297, 900 ms; 650, 665, 597 ms |
| Signed in, channel: memory part unloaded; loaded | 1,020, 787, 861, 1,396 ms; 838, 684, 761 ms |
| Signed in, channel: message received to first reply text, unloaded; loaded | 10.1 (first turn after the sign-in), 5.0, 6.1, 5.9 s; 5.0, 4.9, 4.7 s |
| Signed in, dashboard: memory part unloaded; loaded | 638, 973 and 6 ms; 799, 798, 1,019 ms |
| Stored 3600: the model 666 s after the last use | still loaded (footprint 1,079 MB) |
| Then switched to `"auto"` | unload line about 112 s later; footprint 379 MB |
| Stored 3600: report row of 2.2 | shown |

**Linux: four real machines with 8 GiB.** Cloud virtual machines with 2 CPUs and no
swap, Kiro Crew 0.14.3 from the one-line installer. On Amazon Linux and Debian the rows
are from a gateway that had been restarted once (Limit 7), except the stored-3600 rows,
which are from the first process. "After the last use" counts from the build's
`Context timings` line. Memory is the gateway's `VmRSS` and `RssAnon`.

| Row | Amazon Linux 2023 | Ubuntu 24.04 | Debian 12 | Rocky Linux 9.9 |
|---|---|---|---|---|
| `host_total_mib()`; `small_memory_host()` | 7,819; true | 7,816; true | 7,851; true | 7,559; true |
| `"auto"`: unload line after the last use | 598 s (n = 1) | 599, 598, 598 s | 599, 598, 599 s | 598, 599, 598 s |
| `VmRSS`, `RssAnon` just after a use | 1,267, 620 MiB | about 1,260, 610 to 617 | 1,244 to 1,257, 606 | 1,246 to 1,287, 607 to 649 |
| From 120 s idle to the unload | 663, 621 MiB | 653 to 660, 610 to 617 | 650 to 682, 616 to 648 | 648 to 683, 613 to 649 |
| After the unload | 309, 266 MiB | 315 to 318, 272 to 275 | 304 to 315, 270 to 280 | 300 to 302, 266 to 267 |
| New channel conversation, model unloaded: the model loads | at admission, 3 of 3 | at admission, 3 of 3 | at admission, 3 of 3 | at admission, 3 of 3 |
| That conversation's memory part | 1,690, 1,679, 1,664 ms | 1,609, 1,630, 1,642 ms | 1,548, 1,551, 1,606 ms | 1,570, 1,576, 1,580 ms |
| The same with the model loaded | 1,725, 1,830, 1,758 ms | 1,617, 1,651, 1,635 ms | 1,576, 1,578, 1,867 ms | 1,677, 1,609, 1,727 ms |
| Stored 3600: unload lines 670 to 682 s after the last use | 0 | 0 | 0 | 0 |
| Then switched to `"auto"`: the unload line follows after | 98 s | 102 s | 96 s | 101 s |

On Linux the release has two steps. After 120 s idle the gateway logs `Embedding model
idle for 120 s: gave back its weight pages` and `RssFile` falls by about 600 MiB,
whatever `memory.embedding_idle_evict_secs` holds. The unload then frees 340 to 380 MiB
of `RssAnon`. A stored 3600 therefore keeps the model loaded at about half its size
(`VmRSS` 638 to 682 MiB at 670 s).

**Windows: the channel row, on a real machine with 8 GiB.** One Windows Server 2025
cloud virtual machine (7,974 MiB reported, 2 CPUs), Kiro Crew 0.14.3 from the signed
desktop installer, the gateway run from the bundled shim with no desktop window and
started from a scheduled task. "Normal" is task priority 4; "background" is the Task
Scheduler default, priority 7, which gives the process low I/O priority and memory
priority 2.

| Row | Normal priority | Background priority |
|---|---|---|
| `host_total_mib()`; `small_memory_host()` | 7,974; true | |
| `"auto"`: unload line after the last use | 597, 643, 644 s | 626, 642, 640 s |
| Gateway working set before the unload, and after | 1,243, 1,243, 1,244 MiB, then 307, 311, 311 MiB | 59, 69, 79 MiB, then 62, 64, 79 MiB (already trimmed) |
| Gateway private bytes before the unload, and after | 731, 733, 733 MiB, then 289, 293, 291 MiB | 732, 733, 735 MiB, then 289, 291, 295 MiB |
| New channel conversation, model unloaded: the model loads | at admission, 6 of 6 (1.3 to 1.4 s, finished 8 to 12 s before the session starts) | at admission, 9 of 9 (1.4 to 1.8 s, finished 9 to 12 s before the session starts) |
| That conversation's memory part | 2,188, 2,500, 2,469, 2,188, 2,313 and 14,172 ms | 10,578, 11,297, 11,860, 2,750, 2,594, 2,282, 11,281, 11,359, 12,172 ms |
| The same with the model loaded | 2,031, 1,906, 2,500, 2,219, 2,453, 2,453 ms | 1,922 to 4,453 ms (n = 9) |
| Stored 3600: unload lines 670 s after the last use | 0 | 0 |
| Then switched to `"auto"`: the unload line follows after | 90 s | 88 s |

What the real machines add to the rows above:

- The size rule and the 600 s release hold on every machine, unpatched.
- On Linux a new conversation's build takes the same time with or without the reload,
  as the simulated macOS row said it would.
- On the Mac the channel build ran 0.1 to 0.65 s longer after a reload, and the reply
  came about a second later. On Windows the build ran 10.6 to 14.2 s in 1 of 6 samples
  at normal priority and 6 of 9 at background priority. In every one of those samples
  the load had finished seconds before the build (Limit 6).
- Every test conversation of the Linux and Windows runs left its agent runtime
  running, ten or more per machine, and that is what used the memory there
  ([#49716](https://github.com/kirodotdev/KiroCrew/issues/49716)).

## 3. Guarantees

1. A machine that is not small behaves exactly as today, for every stored value, and
   runs no early load.
2. A stored number is always honoured; only `"auto"` (or no value) picks by size.
3. No dashboard turn and no channel message waits for a reload that the early load
   could have started first. A dashboard send with no earlier signal is Limit 5. Off
   Linux a build can still be slow after the load has finished; that is Limit 6.
4. The model is never unloaded while an embed, a sweep or a load is in flight or queued.
5. Vectors are byte-identical: only when the model is resident changes.

## 4. Limits

1. The headroom is the gap between admission and the session-start build minus the
   reload: about 0.7 to 1.7 s on the measured host. A machine whose page cache has
   dropped the model file reloads more slowly (#26319 measured 14.7 s cold against
   2.2 s warm), and a new conversation then waits for the rest. That happens today
   after an hour idle; a 10-minute timer makes it more likely only if the page cache
   drops the file within those minutes.
2. The first half of 2.6 has one real small machine, the Windows one. The Linux rows
   of 2.4 come from a host with more than 16 GiB running a prototype build whose
   admission early load was always on; they measure the early load, not the size rule.
   The first macOS table of 2.6 is simulated: a 24 GB Mac with the total-memory reading
   set to 16,384 MiB. The second half of 2.6 closes
   [#37556](https://github.com/kirodotdev/KiroCrew/issues/37556) with real machines of
   8 GiB on all three platforms, nothing patched. What it leaves unmeasured: a
   before-and-after comparison on a real small Mac (the simulated table stays as that
   comparison, and Limit 5 still rests on it), the dashboard rows on Linux, and a
   signed-in reply on Linux and Windows. An unpatched build cannot report the load wait
   of 2.4, so the real-machine rows give the memory part of the build, which includes
   the embed itself.
3. The early load also fires on a follow-up, which does not need it, so a busy channel
   keeps the model loaded. That costs some of the memory saving, never time.
4. Unattended turns (cron, heartbeat, conductor workers) get no early signal. Their
   first embed after an unload waits for the reload, with no person waiting on it.
5. A dashboard send that arrives with no focus frame before it gets no head start: the
   load starts at the send, so its build can wait for the reload. On the simulated
   macOS small path of 2.6 it waited 623 to 952 ms over two runs of three (675, 681,
   682 ms before). On Windows the same send did not wait before or after the change
   (memory part under 1 ms before; under 1, 15 and under 1 ms after), so the row shows
   no change there; why the two platforms differ was not measured. The dashboard UI
   sends the focus frame whenever a chat opens.
6. Off Linux a build can be slow after a reload although the load finished first. On
   Windows the load line adds about 285 MiB to the gateway, and its working set grows
   by about 650 MiB more during the build's first embed, with about 168,000 page
   faults. While the system still holds the model file's pages that costs nothing
   measurable. When it has dropped them, 593 to 606 MB is read from disk inside the
   build: 10.6 to 14.2 s on the 8 GiB Windows machine, in 1 of 6 samples at normal
   priority and 6 of 9 with the gateway at background priority (2.6). On the 8 GB Mac
   the channel build ran 0.1 to 0.65 s longer after a reload. On the four Linux
   machines it did not. Why the platforms differ was not traced. `embeddings_rest.py`
   has a Linux-only helper that maps weight pages back in, but it runs after the
   120 s idle rest of a model that is still loaded, not after a load. Tracked in
   [#49717](https://github.com/kirodotdev/KiroCrew/issues/49717).
7. Fixed by [#49999](https://github.com/kirodotdev/KiroCrew/pull/49999); the rows of
   2.6 that cite this limit were measured before it. A gateway that started before the
   model file existed, as the first start after an install does, ranked session-start
   memory by keyword although the download finished within seconds. The session-start
   reads do not bind the store's embed function, and nothing else was sure to. In the
   signed-in run the conversation after the first completed turn embedded again: a
   turn writes a row without a vector, and the repair loop binds a store that has such
   a row. Until then the builds embedded nothing (a memory part of 1 to 27 ms), yet
   admission still loaded the model. #49999 binds every open store when the model
   arrives, at the end of the first-start download and from the dashboard's Enable
   action. On the 8 GB Mac the first two conversations after the download had a memory
   part of 21 and 33 ms without #49999, with nothing embedded, and of 0.74 to 4.4 s in
   the two runs recorded on #49999, with the query embedded. Reported as
   [#49718](https://github.com/kirodotdev/KiroCrew/issues/49718).

## 5. Rollback

- Per install: `kirocrew config set memory.embedding_idle_evict_secs 3600`.
- Per release: revert the implementation. An older build reads `"auto"` through
  `_safe_int` as its default 3600, and its next save writes 3600: the downgrade lands on
  today's behaviour, and a later upgrade keeps that 3600 as an operator value, with the
  report row only.

## 6. Implementation

One pull request after this document is accepted and #36612 has merged:
`small_memory_host()` and the `"auto"` resolution in `embeddings_settings.py`; the
`int | str` field and its builder in `config/`; the report-only superseded-default
row; `keep_warm()` on the backends and its two helpers in `embeddings_shared.py`; the
three call sites of 2.3; `config-baseline.json`; tests for the resolution table on both
machine sizes, the unchanged answers on a larger machine, the admission warm-up for a
routed message only, and the superseded-default row; the owning specs
(`memory-skills-hooks.md`, `config.md`, `messaging.md`) and the user docs
(`memory-and-learning.md`, `configuration.md`) in the same commit. This document moves
to `implemented` in that pull request.

## 7. Not in this RFC

- A container's cgroup memory limit as "small".
- A faster reload (turning weight repacking off saves memory but slows every embed,
  per the data on #26348).

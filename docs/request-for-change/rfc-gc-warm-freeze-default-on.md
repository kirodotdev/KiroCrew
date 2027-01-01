---
title: The gateway's higher full-collection threshold is on by default on Windows; the GC warm freeze stays opt-in
summary: "Nothing built; it changes no code. Proposes the gateway's higher full-collection GC threshold (`gc_tuning.py`, today opt-in through `KIROCREW_GC_WARM_FREEZE`) on by default on Windows, with that variable as the opt-out, from soak measurements on Linux, macOS and Windows; the warm freeze stays opt-in. Answers [#47513](https://github.com/kirodotdev/KiroCrew/issues/47513); the change is [#47514](https://github.com/kirodotdev/KiroCrew/pull/47514)."
status: draft
author: unstablebrainiac
created: 2026-12-04
last-audited: 2026-12-09
audited-at: 5ec632e45f
doc-pr: null
implementation-prs: [47514]
tracking-issues: [47513]
supersedes: []
superseded-by: []
---

# RFC: higher full-collection threshold on by default on Windows

**Status:** draft. This document changes no code. It answers
[#47513](https://github.com/kirodotdev/KiroCrew/issues/47513), and the change it
describes is [#47514](https://github.com/kirodotdev/KiroCrew/pull/47514).
Acceptance requested from a maintainer. Every claim about the code was checked at
`origin/main` `5ec632e45f`.

It lands on its own because it changes a default for every Windows gateway,
which CONTRIBUTING.md lists as a product-shape decision.

## 1. Problem

A full (generation 2) collection stops every thread, the gateway's event loop
included, for as long as it takes to walk every long-lived tracked object. A
gateway that has run for some hours stalls its loop for 1 s or more at a time,
and every request that waits on the loop (Dashboard reads, session sends, tool
calls) waits through the stall.

[#34317](https://github.com/kirodotdev/KiroCrew/pull/34317) added two pieces of
tuning in `kiro_crew/gc_tuning.py`, both behind one opt-in switch,
`KIROCREW_GC_WARM_FREEZE` (`gc_tuning.enabled()` is true only for `1`, `true`,
`yes` or `on`):

- **The threshold.** `apply_threshold` sets the generation-2 threshold to 100
  instead of CPython's 10, so a full pass needs 100 generation-1 collections.
- **The warm freeze.** `freeze_when_warm` calls `gc.freeze()` once
  `startup_tabs_rebuilt` is set (wired in `slack/gateway_runtime/service_boot.py`).

The gateway also calls `gc.freeze()` unconditionally once the dashboard has
started (same file, just before `gc.enable()`), with or without the switch. By
then the dashboard has restored its own chats, so they are under that startup
freeze. What the warm freeze adds is only what is built between the startup
freeze and `startup_tabs_rebuilt`. With `dashboard.surface_channel_sessions` on
(the default), `startup_tabs_rebuilt` is set after the channel reconciler's first
complete pass (`channel_slot_reconciler` in `dashboard/channel_slots.py`), which
turns Slack, Discord and other channel conversations active within the restore
window into tabs. A pass that fails or lists sessions incompletely is retried
every 30 s. So the warm freeze differs from the startup freeze when channel
conversations are active at boot, or when that first complete pass comes late;
then it also freezes whatever the gateway allocated until the pass completed.
Otherwise the two freezes run milliseconds apart on the same heap.

## 2. Measured effect

The soak measurements in sections 2.2 and 2.3 are, in effect, of the threshold
alone. In every soak run
the warm freeze ran 0 to 57 ms after the startup freeze, and no run had channel
conversations. Section 2.1 does not record whether its gateway surfaced
channel tabs at the start it measured. The warm freeze's own
memory cost, on a gateway that surfaces channel tabs at boot or completes its
first channel pass late, is not measured here.

### 2.1 One long-running gateway

I measured one long-running gateway over the same span of uptime, the first
4 hours 20 minutes after a start, with the switch off and then on:

- With the switch off, every minute whose loop lag reached 1 s had 3 to 5 full
  collections, and no minute with 2 or fewer reached 1 s.
- With the switch on, full collections ran at one per 100 generation-1
  collections, against one per 35 with it off. Per minute they fell to about a
  quarter.
- With the switch on, no minute had more than 2 full collections (almost half
  the minutes had 3 or more with it off), and no minute reached 1 s of loop lag.
  The share of minutes at 300 ms or more fell to about a quarter.
- The switch-on build also carried other fixes that take work off the loop, and
  its load was lighter, so I do not credit the whole lag drop to the switch. The
  full-collection count is the part that belongs to it, and every 1 s stall
  needed 3 or more of them.
- Stalls of 0.3 to 0.7 s remain in about 3% of minutes. They come with 0 to 2
  full collections, so the switch does not explain or remove them.

That run was one machine and one platform, with the two arms at different
times. Section 2.2 measures the switch alone, on each platform, with both arms
at the same time.

### 2.2 Side by side on Linux, macOS and Windows

**Method.** Each run starts two real gateways from the same checkout on one
GitHub-hosted runner, one after the other (4 to 23 s apart), and runs them side
by side: one with `KIROCREW_GC_WARM_FREEZE=0`, one with `=1`. Nothing else
differs. The agent binary is the packaged fake ACP backend
(`kiro_crew.testing.fake_acp_backend`), so every turn is a real gateway turn
(session spawn, prompt, streamed reply, persisted history) with no model behind
it. Both gateways first restore the same 41 chats from one home built for the
purpose. Then one seeded plan of steps drives both gateways for 150 minutes, the
two meeting at a barrier every 20 steps: open a chat, send a turn of 200 to 6,000
characters and wait for the reply, close a chat (40 of the 41 restored ones
included), or read the chat list and status the way an open Dashboard does. Both
arms did the same steps in every run. One step failed: in Windows run 2 one chat
close in the off arm returned HTTP 500, so that arm closed 2,087 chats against
the on arm's 2,088. Odd-numbered runs start the off arm first, even-numbered runs
the on arm, so each three-run set starts off first twice.

Inside each gateway a `gc.callbacks` hook times every collection, and a sampler
records RSS (and private bytes on Windows), process CPU and the collector
counters every 15 s. The table reads the window from the first workload step to
one minute after the last. "RSS gap" pairs each on-arm sample with the off-arm
sample nearest in time and takes the median of on minus off, over the first
and the last 30 minutes of the workload. Collection counts and pause sums come
from counters and are exact. The per-pass list behind medians, longest passes
and the counts of long passes dropped 3 to 17 passes from some off arms (of up
to 2,611); no on arm lost any.

Runners: `ubuntu-24.04` (3 runs), `windows-2025` (3 runs), `macos-15-intel`
(2 runs) and `macos-15` on Apple Silicon (1 run; GitHub cancelled the other
Apple Silicon jobs three times for want of a runner). CPython 3.12. The
harness and analysis script are at commit
[`db5379a61d`](https://github.com/unstablebrainiac/KiroCrew/tree/db5379a61d6f3725304421e678f6830ec518dbf3/bench/gc_soak);
the first round ran at `f21bb5affa`, with the same harness and an earlier
workflow matrix. The raw samples are the artifacts of runs
[48270080549](https://github.com/unstablebrainiac/KiroCrew/actions/runs/48270080549)
and [48302256672](https://github.com/unstablebrainiac/KiroCrew/actions/runs/48302256672).

**Results.** Median over runs, with the range in brackets. "On minus off" is
taken within each run, then summarised.

| Platform (runs) | RSS gap, first 30 min | RSS gap, last 30 min | Full collections, off to on | Total full-collection pause, off to on | Median full pause, off to on | Longest full pause, off to on | CPU per 1,000 turns, on minus off |
|---|---|---|---|---|---|---|---|
| Linux (3) | +12.5 MB (12.2 to 13.1) | +13.1 MB (-3.5 to 35.2) | 1,055 to 117 | 115 s to 18 s | 110 ms to 154 ms | 262 ms to 260 ms | -1.3 s (-1.5 to 0.2) |
| Windows (3) | +6.4 MB (6.2 to 6.5) | +5.3 MB (4.3 to 6.1) | 1,396 to 201 | 86 s to 18 s | 64 ms to 93 ms | 460 ms to 399 ms | -8.4 s (-11.5 to -4.3) |
| macOS (3) | +10.2 MB (9.0 to 13.2) | +9.5 MB (9.3 to 33.7) | 189 to 19 | 28 s to 7 s | 97 ms to 392 ms | 630 ms to 1,007 ms | -1.0 s (-9.1 to 9.7) |

Per macOS run, the longest full pause went from 630 to 1,007 ms and from 609 to
755 ms on the two Intel runs, and from 1,563 to 1,399 ms on the Apple Silicon
run. The macOS on arm ran only 16 to 34 full passes per run, so its 99th
percentile is its longest pass; I count passes instead. Passes of 1 s or more,
off arm against on arm: 0 and 1, 0 and 0 on the Intel runs, 4 and 4 on Apple
Silicon. Passes of 0.5 s or more: 5 and 5, 2 and 4, 45 and 17. On Linux and
Windows the longest pause fell in four of six runs and rose in two, by 8 ms
(270 to 279) and 73 ms (460 to 533); no Linux or Windows on arm had a pass of
1 s or more.

**What it shows.**

- **Memory.** In the first half hour the on arm holds 6 to 13 MB more than the
  off arm. The RSS gap per half hour of the workload, per run, in MB:

  | Run | 0 to 30 min | 30 to 60 | 60 to 90 | 90 to 120 | 120 to 150 |
  |---|---|---|---|---|---|
  | Windows 1 | 6.2 | 6.2 | 4.6 | 5.2 | 5.3 |
  | Windows 2 | 6.5 | 6.4 | 5.7 | 5.9 | 4.3 |
  | Windows 3 | 6.4 | 6.0 | 5.5 | 5.1 | 6.2 |
  | macOS Intel 1 | 9.0 | 10.8 | 9.7 | 10.0 | 9.5 |
  | macOS Intel 2 | 10.2 | 10.3 | 11.1 | 10.2 | 9.3 |
  | macOS Apple Silicon | 13.2 | 36.4 | 34.6 | 32.7 | 33.7 |
  | Linux 1 | 13.1 | 9.0 | 10.2 | -1.9 | -3.5 |
  | Linux 2 | 12.5 | 16.8 | 22.9 | 37.6 | 35.2 |
  | Linux 3 | 12.2 | -0.4 | -1.0 | 27.6 | 13.1 |

  On Windows and Intel macOS the gap is flat to within 2.2 MB for 2.5 hours, and
  the RSS slopes of the two arms differ by under 1 MB per hour. Private bytes on
  Windows agree: the on arm's private-byte slope was 0.04 to 1.2 MB per hour
  lower than the off arm's. On Apple Silicon the gap steps up once, by about
  23 MB in the second half hour, and is flat after that. **On Linux these runs do
  not settle it.** Both arms grow 60 to 76 MB per hour on their own. Against
  that, the on arm grew faster in two runs (by 9.8 and 10.7 MB per hour) and
  slower in one (by 8.1 MB per hour), and the half-hour gap rose three times in a
  row in Linux run 2 (12.5 to 37.6 MB) while it fell to -3.5 MB in Linux run 1.
  The largest half-hour gap in these runs, 37.6 MB, is 7% of that gateway's RSS.
  Section 2.3 runs Linux longer.
- **The threshold removes most full-collection work everywhere.** Full
  collections fall 6 to 10 times per run, total full-collection pause 3.5 to 6.6
  times, and CPU is unchanged.
- **On macOS each full pass gets much longer.** The fewer passes each walk more
  objects, and on macOS that makes the median pass 2.6 to 4 times longer, and it
  does not reduce the passes of 1 s or more (4 with it off, 5 with it on, over
  three runs). On Linux and Windows the median pass grows by 29 to 45 ms, the
  longest pass never grew by more than 73 ms, and no pass reached 1 s with it on.
  Fewer 1 s stalls is the point of this change, so the measurement does not
  support turning it on for macOS. The Intel macOS runners were also slow (3.5
  to 4.2 times the CPU per turn of the Linux runner), but one Windows run was as
  slow and its median pass grew only 29 ms, so I do not put the macOS result
  down to the runner.

### 2.3 Longer runs on Linux

To settle Linux I ran the same harness three more times on `ubuntu-24.04` with
a 320-minute workload (5.35 hours sampled per run), at commit
[`cea662030d`](https://github.com/unstablebrainiac/KiroCrew/tree/cea662030d3c1dde4a31069f4f9566b7cbb8a235/bench/gc_soak),
run [48343481692](https://github.com/unstablebrainiac/KiroCrew/actions/runs/48343481692).
Each run did 32,225 to 53,402 turns per arm with 0 errors on either arm.

| Linux long run | RSS growth, off arm | RSS growth, on arm | On minus off | RSS gap, first and last 30 min | Full collections, off to on | Longest full pause, off to on |
|---|---|---|---|---|---|---|
| 1 | 26.8 MB/h | 31.9 MB/h | +5.1 MB/h | 12.0 to 23.6 MB | 1,251 to 142 | 360 to 331 ms |
| 2 | 32.0 MB/h | 33.4 MB/h | +1.3 MB/h | 13.7 to 22.8 MB | 2,611 to 320 | 394 to 371 ms |
| 3 | 33.2 MB/h | 28.2 MB/h | -4.9 MB/h | 13.6 to 4.7 MB | 1,815 to 215 | 380 to 379 ms |

The half-hour gap moves a lot within each run (run 3 went from 48.2 MB to
-10.0 MB and back to 4.7 MB), so the first and last half hours are only a guide.
Over the six Linux runs, the on arm grew faster than the off arm in four. The
difference is small against the gateway's own growth (under 11 MB per hour
against 27 to 76), and nothing here shows a leak, but it does not show the
absence of one either. The pause result holds over the longer runs: full
collections fall 8 to 9 times, total full-collection pause about 7 times, and the
longest pause fell in all three.

## 3. Decision

The default changes only for the piece that was measured, and only where the
measurement shows both the pause benefit and no memory growth against the off
arm. That is the threshold, on Windows. On Linux the on arm grew faster than the
off arm in four of six runs, so Linux stays opt-in until a measurement settles
it. On macOS the passes get longer. The warm freeze was not measured where it
differs from the startup freeze, so it stays opt-in everywhere.

1. On Windows (`sys.platform == "win32"`) `apply_threshold` runs by default.
   `KIROCREW_GC_WARM_FREEZE` set to `0`, `false`, `no` or `off` (any case,
   surrounding spaces ignored) turns it off, and then nothing in `gc_tuning.py`
   touches the collector, as today.
2. The warm freeze runs only when the variable is `1`, `true`, `yes` or `on`, on
   every platform, as today.
3. On Linux, macOS and every other platform nothing changes: both pieces run only
   when the variable is `1`, `true`, `yes` or `on`.
4. So the two pieces read two predicates. `apply_threshold` reads a new
   `threshold_enabled()`: on Windows, true unless the variable is `0`, `false`,
   `no` or `off`; elsewhere, the same as `enabled()`. `freeze_after_warm_up` keeps
   `enabled()` (true only for `1`, `true`, `yes` or `on`), and the boot starts the
   warm-freeze task on `enabled()` instead of on `apply_threshold()`'s return. On
   Windows that gives: unset or any unrecognised value, the threshold only; a
   truthy value, both; a falsy value, neither.
5. A gateway that sets a truthy or falsy value today keeps what it has. Only a
   Windows gateway whose value is neither, unset included, changes: it gets the
   threshold.
6. `GEN2_THRESHOLD` and `freeze_when_warm` stay as #34317 built them. The
   variable keeps its name although it now also opts out of the threshold on
   Windows; it predates the split, and renaming it would break every gateway
   that sets it.
7. The Cyclic GC section of `docs/system-specs/modules/slack-gateway.md`, the
   module docstring and the boot comment state the default per platform and per
   piece, and why.

## 4. Risks

- **Memory.** With the threshold, garbage that only a full pass can collect
  stays longer. Section 2.2 measures 6 to 13 MB more at the start, flat over
  2.5 hours on Windows, where it now applies by default. 2.5 hours is not days of
  uptime: a slow leak below that noise would not show. Linux stays opt-in because
  sections 2.2 and 2.3 do not settle whether its gap grows.
- **The warm freeze, unchanged.** A frozen object is never collected by the
  cyclic collector, and finalizers on a frozen cycle never run. The warm freeze
  stays opt-in, so this risk is the same as today. Its extra exposure over the
  startup freeze is the channel tabs surfaced at boot, plus what is allocated
  before a late first channel pass completes, which is unmeasured.
- **Longer single passes.** A full pass still grows with the heap over hours
  ([#33842](https://github.com/kirodotdev/KiroCrew/issues/33842)). With the
  threshold at 100 there are fewer passes, not shorter ones, and section 2.2
  shows each pass is longer. On Windows the longest pass grew by at most 73 ms.
- **Workload.** The fake backend makes turns cheaper than real ones, so a run
  does more turns per hour than a real gateway and has no model client or tool
  output in its heap. The side-by-side design cancels most of that, since both
  arms carry the same work, but a real heap can be larger, and a larger heap makes
  each pass longer on every platform.
- **Python versions.** On a CPython whose collector ignores the third threshold,
  `apply_threshold` has no effect. Nothing breaks.
- **Tests.** Once the default flips, a test that drives the gateway's `run()` on
  a Windows runner would raise its worker's threshold for every later test. So
  the change must also turn the tuning off suite-wide: #47514 makes the guard
  that already stops such a test from freezing the worker's heap
  (`_no_boot_heap_freeze` in `test/conftest_resets.py`) set the switch to `0` as
  well, and the tests of the tuning set or clear it themselves.

## 5. Rollout

- One PR, [#47514](https://github.com/kirodotdev/KiroCrew/pull/47514), flips the
  threshold's default on Windows; it waits for this RFC's acceptance, and it will
  be revised to this scope (threshold only, Windows only) before it merges.
- No migration and no config change: the variable keeps its name. An owner who
  wants today's behaviour on Windows sets `KIROCREW_GC_WARM_FREEZE=0`, and an
  owner who wants the warm freeze, or the threshold on Linux or macOS, sets it to
  `1`, as today.
- Undo is a revert of #47514, or the opt-out on one gateway.

## 6. Not covered

- The warm freeze's memory cost on a gateway with channel conversations active
  at boot, or whose first channel pass completes late, which is what it would
  need before it could default on.
- Making a single full pass shorter (#33842), which is what macOS would need
  before the threshold could default on there.
- A Linux measurement long or large enough to tell a small memory difference
  from noise, which is what Linux would need before the threshold could default
  on there.
- The 0.3 to 0.7 s stalls that come with 0 to 2 full collections.
- Removing the variable.

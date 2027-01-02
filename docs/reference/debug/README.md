# Debugging a running gateway

**Local page, not a mirror.** This page is Kiro Crew's own documentation and has
no upstream source, so a re-fetch of the `kiro-cli/` mirror must leave it alone.

The `kirocrew-debug` MCP server answers five questions about a live Kiro Crew
gateway. Each tool is one question plus a time window, answered by the process that
owns the truth. Every tool is read-only, and the set is ratcheted to exactly five
names by `test/test_mcp_debug.py` — a write tool cannot be added without that test
changing.

Grant the set by adding the `mcpServers` entry and a `@kirocrew-debug` reference to
an agent's `tools`. It is opt-in: kiro-cli reads `tools/list` once per session, so a
tool listed in core would spend context in every request of every session forever.

## The five questions

| Question | Tool |
|---|---|
| Which code is actually running? | `debug_gateway` |
| Why was I refused? | `debug_refusals` |
| Is the interpreter contended, and by what? | `debug_threads` |
| What is running on this host, and what leaked? | `debug_processes` |
| What happened around a moment that has passed? | `debug_snapshots` |

## Symptom to tool

| Symptom | Tool | What it tells you |
|---|---|---|
| A fix seems not to have landed | `debug_gateway` | Gateway start time against HEAD's commit time, plus `gateway_predates_head` computed for you |
| A directive tool reports success but the gateway logs `not_derivable` | `debug_gateway` | Whether the MCP gateway daemon runs a different fingerprint; it outlived a code change and is serving old backends |
| "User denied tool execution" on a call nobody cancelled | `debug_refusals` | The real class. `unverifiable_path` means retry; `sensitive_path_match` means stop |
| Calls are refused at random, several per hour | `debug_refusals` | The `by_class` histogram. A pile of `unverifiable_path` is resolver contention, not policy |
| Everything is slow and nothing is obviously wrong | `debug_threads` mode=`now` | Run-queue wait against GIL wait. High run-queue wait is a busy host; low run-queue wait beside high GIL wait is GIL contention. On Windows each thread carries `cpu_delta_ms` from the second read on, and run-queue wait is null, so the interpretation reads `not measured` |
| One process is holding a lot of memory | `debug_processes` | On Linux, rss, thread states, fds and cwd per node, plus `cpu_pct` and `runq_wait_pct`. The rates are deltas against a baseline the route holds, so they arrive from the second read onward; a first read, or a gap under 1 s or over 300 s, returns them null with the reason in `degraded`. `gil_saturated_hint` is gated on `cpu_pct`. On macOS the snapshot carries pid and ppid only: state, threads, fds, cwd and cpu are null and every non-gateway node is `other`. `rss_kb` there is the libproc `phys_footprint`, which counts compressed and swapped pages and so reads higher than `ps` RSS; it is null for a node whose footprint could not be read. Read `roster.degraded` before concluding anything |
| Sessions closed but processes are still alive | `debug_processes` `orphan_only=true` | The reaper's own orphan verdict, computed by the same function the reaper uses. Not run on macOS, where `orphans: 0` means unmeasured (`roster.degraded` says so) |
| A hot path needs a profile, not a snapshot | `debug_threads` mode=`sample` `seconds=<n> hz=<n>` | Folded stacks over the window (at most 60 s, one sampling run at a time, and only when the gateway runs with `KIROCREW_DEBUG=1`; otherwise the answer is a `refused` reason); `deep=true` returns the py-spy `--gil` command for an operator to run outside the gateway, when py-spy is on PATH; it does not run it |
| The loop stalled and a dump was written | `debug_threads` mode=`dumps` | Lists the watchdog's faulthandler dumps; `read=<name>` returns one, scrubbed |
| A file changed at a timestamp and nobody knows why | `debug_snapshots` `around=<ts> radius=5m` | The recorded series and event rows around that second |

## Sandbox traps

These are the readings that look like facts and are not. An agent that trusts them
reaches confident wrong conclusions, which is most of why this server exists.

**Empty placeholder mounts.** The agent sandbox mounts empty, zero-size
placeholders over Kiro Crew's fenced paths — the crew log, the ledgers, `.env`, the
vault. A shell `ls` there shows 0 entries whatever the host actually holds, and
they share one mount mtime. Emptiness proves nothing. A zero-byte `.env` seen from a
sandbox is not a lost credential. Read such a store through a credentialed route —
these tools, the dashboard, or a pod — never from a shell.

**"User denied tool execution."** On kiro-cli this is the wording for a *policy*
refusal. The user did not cancel anything. `debug_refusals` is what separates the
cases, into six classes: `sensitive_path_match`, `unverifiable_path`,
`denied_rule` (carrying its refusal-diagnostic id), `governance` (a profile
ceiling), `tool_policy_timeout` and `batch_guard`. A row that fits none of them is
reported as `unclassified`. On Claude Code the same reject reads "User refused
permission".

**A batch-guard refusal is no policy refusal.** The batch write guard declines a
write that quotes a value no call had returned yet when it shares a parallel batch
with a read. Nothing ran and nothing was judged. Send the call again on its own once
that batch's other calls have returned. `debug_refusals` lists it as `batch_guard`
with its reason and marks it `retryable`.

**Which refusals are listed.** Beside the rows whose outcome is `denied` or
`rejected`, `debug_refusals` reads the rows a refuser writes under an outcome of its
own: one call refused in a running turn (a dashboard chat's PreToolUse
hook block `hook_blocked`, hook failure `hook_error` and Reject once `rejected_once`,
a workflow step's `auto_rejected`, and an eval run's `rejected_sensitive` and
`rejected_no_path`; each is `unclassified`, and `hook_blocked`,
`hook_error` and `auto_rejected` are listed with no reason, as a hook's own text can
be in them),
the batch write guard's, the transport floor's, the Agent-Channels loop's
(`rejected_hook_deny` and `rejected_spec_hook`, each classed by the reason its row
keeps, and `rejected_blocked_tool` and `rejected_over_bound_title`), sub-agent admission's (`rejected_spawn`, `rejected_depth_cap`,
`rejected_batch_owner`, `rejected_empty_task`, `rejected_invalid_isolate`,
`rejected_invalid_cwd`, `rejected_card_origin_turn`, and `refused_task_store` when
the task store could not take the run, under the parent session), the MCP server
policy's at dispatch (`rejected_policy_unresolved`, `rejected_excluded`,
`rejected_not_included`) and the session tools' (`rejected_bad_key`,
`rejected_create`, `refused_incognito`, `denied_cross_workspace`,
`denied_private_memory`). Each refusal is listed once, under the refused caller's
session, with its reason where the row has one. The subsystems' rows are listed
`unclassified`: their reason can quote a path, an allowed root or a store error,
which says nothing about a gate, so read the `outcome` and the `reason`. An
approval still pending when its session is cancelled (`rejected_on_cancel`) is no
refusal and is not listed.

**A refusal is not a match.** The path gate resolves symlinks before comparing a
path to the protected list, and that resolution has a time budget. When the budget
runs out the call is refused fail-closed *without the path having been judged*. It
is transient, it is not about your spelling, and a different reader or a different
spelling meets the same budget. Wait as long as the refusal says (a stalled prefix
is refused for 30 s, doubling on each repeat stall up to 30 minutes) and retry the
identical call. A pathless
MCP tool such as `monitor_inspect` can be refused this way too, so a failed
inspect call says nothing about a monitor's state. `debug_refusals` classes these as
`unverifiable_path` and marks them `retryable`.

**`/proc/<pid>/environ` is unreadable from the sandbox.** The gateway can read
same-uid environs and your shell cannot, which is why `debug_processes
include_env=true` can answer at all — and why it returns only four allow-listed keys
(`KIROCREW_HOME`, `KIROCREW_POD_ROOT`, `TMPDIR`, `KIROCREW_SCRATCH`) and never the
rest.

## Authorization

Authorization lives in the routes (`dashboard/handlers/debug.py`), not in the
server, because the server is a process the agent's own session starts.

The four host-wide views — `gateway`, `threads`, `processes`, `snapshots` — are for
the **owner at a dashboard tab** and nobody else. They carry cross-session metadata
by construction: another session's title as a process owner, Python frames from a
shared interpreter. This is stricter than the crew-log door, which lets a conductor
read the logs of sessions it dispatched, and deliberately so — a dispatch tree
bounds whose *conversation* you may read, but the host is not inside anyone's
dispatch tree.

`debug_refusals` is the one per-session view and takes the crew-log scope: your own
rows, the rows of any session you spawned at any depth, and anything at all for the
owner's tab. A caller in one of the classes below still reads its own rows: `self`
narrows to them instead of widening to its spawn tree.

Unattended (`cron:`, `taskrunner:`), app-scoped, incognito, temporary, and
channel-linked or channel-mirrored callers get no host-wide view — including an
owner's own tab that is mirrored, because a mirrored tab republishes every turn.
The exclusions are about where an answer *lands*, not about how much a session is
trusted.

Redaction: every string leaves through `redact_via_context` and `sel._redact_text`;
command lines are redacted; `.env`, the vault and the trust directories are never
read or reported, and the recorder stats only `config.json` and `config.local.json`
(metadata, never bytes); faulthandler dumps are written by C code and cannot
be redacted at write time, so they stay in the fenced directory and are scrubbed on
read-back. Output is capped at 64 KB with a cursor.

## Diagnostic recorder

The gateway runs a diagnostic recorder that `debug_snapshots` reads back. It is on
by default; `KIROCREW_DIAG_RECORDER=0` (or `false`, `no`, `off`) turns it off.

| Variable | Default | Range |
|---|---|---|
| `KIROCREW_DIAG_SAMPLE_SECS` | 30 | 1 to 3600 seconds between samples |
| `KIROCREW_DIAG_RETAIN_DAYS` | 7 | 1 to 365 days of day files kept |

Rows land in `diag/snapshots-YYYYMMDD.jsonl` under the crew data home, one file per
day. After three consecutive samples that each take over 200 ms, the cadence drops
to one sample every 60 s. Event rows use a closed set of kinds: `gateway_start`,
`gateway_stop`, `loop_stall`, `adaptive_cap_lowered`, `memory_posture_change`,
`config_rewritten`, `threshold_crossed`, `proc_burst` and `orphan_appeared`.
The dashboard's cleanup hook writes the `gateway_stop` row on an orderly stop. An
in-place restart (Restart in the app, an applied update) and an exit after a graceful
shutdown that ran out of time skip that hook; the pre-exec stops write it instead, and
give up on it after 2 s. The owner's `/kirocrew restart` on a managed service, which
exits for the service manager to start a new gateway, writes none; on any other gateway it
is an in-place restart.

With Runtime Fabric on, the GIL probe looks about fifty times a second while the gateway
has work (an agent turn, a connected page or client, a `debug_threads` read) and twice a
second the rest of the time. `gil_wait.samples` counts the looks: about 1,500 in a sample
row of a busy 30 s, about 60 in one of a quiet 30 s. A look at rest weighs as many looks as
the rest had room for, so `p50_ms`, `p95_ms` and `frac_over_5ms`, and the `interpretation`
that reads `p95_ms`, describe the whole 30 s, also when the gateway worked for a part of
them. A lock held for less than half a second can fall between two looks at rest; one held
longer is in `max_ms`, up to half a second short. A loop that stands still is recorded as
`loop_stall` as soon as at the full rate. `top_cpu`, `top_runqueue_wait` and
`runqueue_wait_pct` cover the probe's own thread like any other, so they follow its rate. No
other field of a row depends on how often the probe looks. `debug_threads` mode=`now`
answers from the last 30 s and keeps the full rate for the next 30 s, so ask twice for a
dense reading of a quiet gateway; mode=`sample` has the full rate for its whole window.

On Windows, where `mem_available_mb`, `mem_total_mb` and the `swap_*` fields are null,
each sample row also carries `commit_used_mb` and `commit_limit_mb`: the host's commit
charge and commit limit from `GlobalMemoryStatusEx` (both null when that call fails). A
Windows host can reach its commit limit with physical memory still free, and new threads
and processes then fail to start. `kirocrew doctor` prints the same figures on a `commit:`
line in its Memory Pressure section. Read from inside a Job object with a lower commit
limit, such as an agent's shell, they are that job's. Rows on other platforms carry
neither field.

When the memory posture turns `critical`, the recorder also writes a plain-text
memory snapshot to `diag/memory-critical/memory-critical-<UTC stamp>.txt`
(`kiro_crew.diag.memory_snapshot`): host total and available memory, the 15
biggest processes on the host by RSS, and Kiro Crew's own processes grouped by
kind (gateway, chat, mcp-server, ...). It writes at most one per 10 minutes and
keeps the newest 5. A process is recorded by pid, its short kernel name
(`/proc/<pid>/comm`) and RSS only, never its arguments or environment. The host
list is Linux only. The diagnostics bundle carries a fresh snapshot as
`memory.txt` and the newest 3 critical ones under `memory-critical/`.

The `diag/` directory is masked inside the agent sandbox in every mode. Read it
through the debug tools, which redact on the way out.

## What these tools do not answer

<!-- docs-lint: wrong-on-purpose path_gate_stats -->
Live path-gate counters (probes, cache hits, budget timeouts, current TTL) are not
exposed: there is no `path_gate_stats()` accessor for the recorder to register as a
source, so `debug_refusals` classifies budget timeouts after the fact from the
security event log and reports `live.available: false`. That block becomes real when
the accessor exists.

A build that does not carry `kiro_crew.diag` cannot answer `debug_threads`,
`debug_processes` or `debug_snapshots` at all. Those routes answer HTTP 501 with
`{"error": "diag not available in this build", "code": "diag_unavailable"}` and the
tools relay that message verbatim under the code `diag_unavailable`, so
"this build cannot answer" stays distinguishable from "the answer is nothing".
`debug_gateway` reports the same absence in its `recorder` block, and it and
`debug_refusals` answer on every build.

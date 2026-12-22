---
title: Runtime Fabric for background workers
status: draft
author: bolichen97
created: 2026-12-10
last-audited: 2026-12-11
audited-at: 453701a7521
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Runtime Fabric for background workers

Status: proposal for maintainer review. Implementation head `453701a7521` merges the Stop documentation correction (`d8f04ef18cb`) and the MCP relay correction (`afce240fcf9`). The commit ids in this document name development commits; the implementation is pushed as one squashed commit, so they do not resolve on GitHub. An agent drafted this RFC.

## Summary

Let a person keep chatting while a conductor assigns work and checks the results. Runtime Fabric lets compatible conversations share an engine, the process that runs them. Each worker keeps its own conversation and board item. The proposal uses one Runtime Fabric switch, off by default. With it off, the goal is to match main. The decision for maintainer review is whether Runtime Fabric should replace the old ACP runtime sharing preview. Bolin chose named grants plus the tools needed for work. Bolin chose automatic resume with an off switch. These choices do not approve a release.

## Motivation

On the main build used for comparison, each independently opened Kiro Agent chat normally starts an engine. Each engine repeats setup and uses memory. On the earlier implementation `78b586c1c48`, a 32 GB gateway accepted all 1,000 worker results without a kernel kill. That capacity test had no reply-time limit. A separate test asked how long a person waited when workers returned from tools.

## Goals

- Fit 1,000 automated workers on a 32 GB gateway without losing work.
- Keep idle workers from starting tools they do not need.
- Keep a person's chat responsive under load and check ordinary use against main.
- Resume interrupted workers and let the operator turn automatic recovery off.

## Non-goals

The target excludes 1,000 chats opened by hand. Sharing does not raise the model account's capacity or promise a reply time from the model service. Recovery does not promise that an outside action runs only once.

## Design

The gateway keeps the board and admits work against a memory budget. For eligible top-level chats, compatible foreground sessions can share an engine. Background workers can share a separate engine. With Fabric on, Kiro Agent is the only harness that shares top-level chats by default. Ordinary top-level sharing requires matching startup settings, app scope and class, and room on the engine. With person isolation on, only sessions for the same known person can share. With isolation off, compatible chats can share across people.

A lean board worker starts with the core and work tool servers. A dispatch may also name permitted servers. For its own open item bound to a live local worker, the conductor can grant a permitted server by name. The worker's harness must support per-session selection. The grant takes effect at a turn boundary. Over HTTP, the local tool daemon checks the session grant for the named server. Other paths can retain a relay or refuse service. A grant does not waive tool approval. With Fabric on, the gateway can resume a worker from saved board state, with bounded retries. `work_ledger.auto_resume` is on by default and controls new automatic recovery turns. Turning it off does not disable a retry within the same turn. With Fabric off, the gateway ignores the new worker selection and does not start these new recovery turns.

**Switch-on limits and tool listings (`8a55c406e71`).** A creator holding 50 slots was refused on main and off, but got a 51st slot on, where the cap is 256. A stored `session.max_per_creator` override was not tested. A broadcast to 51 targets was refused on main and delivered on: the operation's bound was 50 on main and off, 256 on. The head's schema cap was 256 in both states.

With Fabric on at `8a55c406e71`, the dashboard advertised 44 tools, including `work_grant_mcp`; main and off advertised 43. On also advertised `session_create.mcp_servers`, `work_dispatch.items`, `work_dispatch.retry_unbound` and `work_dispatch.mcp_servers`, and changed the dispatch description. A create that supplied `mcp_servers` with `crew` or `work_item` was refused on (`mcp_servers_with_crew`). The head test ran both ways. On main, code inspection showed that the request ignored `mcp_servers` and took the crew path. The security section covers daemon replacement on a switch change and the bounds of the grant tool.

### What the tests establish

| Test | Build | Result |
|---|---|---|
| 1,000 workers returning from tools (F-1/B1r) | `78b586c1c48` | FAIL on time from send to first visible text. All 1,000 results were accepted. During tool returns and the next two minutes, 3 of 5 replies exceeded the limit. Later, 5 of 8 did. |
| 1,000 workers returning from tools (F-1/B1r) | `b2b1b6a1a0e` | FAIL on time from send to first visible text. All 1,000 results were accepted. During tool returns and the next two minutes, 3 of 5 exceeded twice the median time alone. Later, 3 of 8 exceeded 1.5 times that median. |
| Request for 32 sub-agents under load on 16 GB (X4-16c A) | `b2b1b6a1a0e` | Unstable. Worst loaded reply divided by median reply alone: 1.34 alongside other runs. The isolated readings, 1.57 and 1.71, failed the 1.5 limit. |
| Same request under load on 16 GB (X4-16c A) | `78b586c1c48` | Earlier readings were 1.38 and 1.17. On December 10, one of three probes on this build exceeded the limit at 2.36. The other two were 1.02 and 1.04. Neither build was reliably under 1.5. |
| Send to first visible text after restart (T1) | `78b586c1c48` | FAIL against main. In the isolated run, the cold median was 0.17 s slower and the reopen median was 0.19 s slower. |
| Send to first visible text after restart (T1) | `b2b1b6a1a0e` | Reading only, this build vs main `3d92e74ebc5`: cold 3.52 vs 3.58 s; reopen 3.45 vs 3.34 s; new chat 2.49 vs 3.72 s. |
| Old chat-sharing preview off (N10) | `78b586c1c48` | FAIL against the four-engine requirement. Four chats answered on each side: one engine on this build, four on main. |
| New chat beside workers (P1c) | `b2b1b6a1a0e` | FAIL: 10.07 and 4.92 s against 2.70 s. The earlier build `78b586c1c48` gave 27.91 and 2.33 s. |
| Worker results accepted by the deadline (X4-32b) | `b2b1b6a1a0e` | Run 2 missed the settle deadline: 531/600 conductor items and 8/200 Bot items accepted. Run 3 alone passed the three-part test: all accepted by the +10-minute read, not at the deadline. Run 2 had one memory-group kill and run 3 had two, including a worker engine. Neither had a host-wide kill. |
| 64 sub-agents (LAD64) | `b2b1b6a1a0e` | Ratios beside other runs: 2.84/5.61/2.75 (main: 2.47/3.36/0.96). Alone: 2.06/1.43/1.48 (main: 1.93/1.46/1.11). Readings only. |
| File-tool requests (f7r) | `b2b1b6a1a0e` | Run 1 made no file-tool calls. Run B accepted 20 workers, with no sensitive-path refusals and 15 write-protected refusals on relative edits. The counts disagree: the first count reported 84/98 relative edits allowed. The recount found 0/15 and identified a mislabelled column. No run on the earlier `78b586c1c48` build. |
| Recovery after a usage limit (B2) | `bd1a11486bb` | The usage-limit test met its own requirements but failed the common requirement that no worker give up (“0 gave up”). The usage-limit wait change was not merged. |

No machine row ran on `8a55c406e71`, `d8f04ef18cb` or the current head, `453701a7521`. Machine test cases 1 through 13 ran on `b2b1b6a1a0e`; only the switch-off comparison (case 14) ran on `2d7ae21ef7d`.

**Stop with Fabric on (probes, not machine runs).** At `49f7ce11eed`, the resume sender did not resume or restart a bound worker turn ended by Stop. A crash before the Stop was recorded could still resume the turn. A crash after the save but before the notification left it stopped without notice.
At `72181e5f680`, Stop during a held turn made no call, sent no notification, filed no report and left the item unchanged. Behavior on a healthy running turn came from code inspection, not a test. At `b65d5b2e8e9`, a successful new turn before the stopped event could leave the first death unreported. Stop on an idle, unbound chat produced only the final retry record.
At `72de70e7beb`, a person's unbound chat was idle and waiting to retry after its turn ended under throttling. Pressing Stop then immediately saved the record that it had given up. The `8a55c406e71` check found no resume after simulated restart before the next flush. No real gateway crash or concurrent save was tested.
At `8a55c406e71`, an injected disk-full error in the inner writer left the slot dirty. Both Stop paths sent one notification and filed one blocked report each. Neither resumed after restart in that run; the check did not establish which write persisted the mark or whether it survives a full disk. A person's later throttled turn could still resume, with `auto_resume = 2`.

**Wide run on `8a55c406e71` only.** Across 1,022 files, Fabric off gave 36,101 passes and 30 failures. Forcing Fabric on in the tests gave 35,934 passes and 197 failures. This differs from running a probe with the actual switch on. Each run also had 55 skips and two expected failures. All failures repeated in isolation. The 197 comprised 53 known failures, 78 tests that expect Fabric to be off, 30 relay cases and 36 switch-on differences. Those 36 passed off: 23 daemon cases, one creator cap, five broadcasts, six tool listings and one create refusal. Another 1,453 selected files did not run on this build.

**Relay and merge checks.** On `afce240fcf9`, the independent run of `test_mcp_listing_relay.py` passed all 153 cases off and all 153 with Fabric forced on in the tests. A separate probe used the actual switch. Across 60 related files, 3,300 tests passed off; the 40 failures with Fabric forced on were the same tests expecting off behavior that failed on `56ae5b68acb`. On `d8f04ef18cb`, the merge author saw the same 30 relay cases fail off and forced on. On `453701a7521`, the merge author's runs of `test_mcp_listing_relay.py` passed 153 off and 153 forced on. Against main `1626585a402` with Fabric off, none of 18 permission queue cases or 16 routing cases differed. Across seven related files, 421 passed off; 411 passed and ten failed forced on. All ten were known tests expecting off behavior. Formatting, type, docs, history, brand and line-cap checks passed on the touched files.

Only the merge author ran checks on `453701a7521`. No independent check ran there, and nobody repeated the relay probe with the actual switch on. The rest of the 1,022-file set, the two related files outside it (`test_app_agent_tools_third_party.py` and `test_kas_policy_hidden_readiness.py`), the full suite and the frontend did not run there. No engine, gateway or machine ran there.

The old-preview test did not turn Runtime Fabric off. The separate machine check with Fabric unset (T14) passed on `2d7ae21ef7d`, against main `3d92e74ebc5`. Both answered the chat, refused the same relative file read and accepted the worker. Neither could call either test folder's sub-agent. That last step shows matching refusals only. It does not show that a callable folder agent ran. The test did not force a stall or exercise folder creation on join.

## Migration plan

| Step | Exit criterion | Status |
|---|---|---|
| Review the proposal separately | The implementation's base contains an RFC recording the maintainer's agreement to replace ACP runtime sharing with the opt-in Runtime Fabric preview. | Replacement: undecided, awaits Bolin. |
| Land code with Fabric off | Check the off path against main and compare gateway startup. If split, each piece must stand alone and pass its own tests. | Blocked on delivery choice. Neither trial cut passed its own tests. |
| Trial on owner machines | No lost item, repeated outside step or new error class. Meet the named reply limits. Meet each paired ordinary-use check's criterion against comparison main. | Which reply rule governs promotion: undecided, awaits Bolin. |
| Opt-in insider release | Keep the switch off by default. The plan calls for a release-candidate cycle without data loss or a highest-priority issue. | Promotion: undecided, awaits Bolin. |
| Change the default or ship stable | The plan calls for a maintainer decision, affected-reader tests and a full run on the merge head. Stable follows a successful prerelease on that commit and a clean insider cycle. | Default change and release: undecided, awaits Bolin. |

Against merge base `7c8d101d998`, head `2d7ae21ef7d` changes 1,170 files: +125,964/-7,993 lines. The review diff is 7,979,928 bytes. At that merge base, Design Review and Security Scope Review each capped it at 1,000,000 bytes. A trial split put 11 pieces below that cap. Main has since raised the cap to 2,500,000 bytes, and the split has not been redone against it. Both cuts tested failed their own tests. Nineteen product areas form one import cycle. The proposed series has a serial chain: pieces 1 through 8 depend on their predecessors; pieces 9 and 10 both need 8. One PR or a series: undecided, awaits Bolin.

To stop new Fabric pairing, turn off Runtime Fabric and restart the gateway. Restart does not undo a file write or a remote action.

## Backward compatibility

Settings > Developer > Feature previews replaces ACP runtime sharing with Runtime Fabric. The gateway reads `dashboard.feature_previews.runtime_fabric` at startup. The old `chat_runtime_sharing` preview is retired. The command palette and Guide no longer have the old settings target. A stored `true` no longer selects sharing or the bundled engine. The counter `kirocrew.chat_runtime_share.toggled` stops moving. The gauge `preview_chat_runtime_sharing` now reports the Fabric setting under its old name.

The check of components that use the old preview or metrics found the changes above on `2d7ae21ef7d`. No repeat of that check is recorded for the merge. The `453701a7521` inventory counts 32 switch-off notes and 31 entries for changes behind the switch, including subrows. One of the 32 notes, A28, records the relay difference removed by B31. The table names the evidence build or the scope checked.

| Area | Difference recorded with Fabric off | Evidence build or scope |
|---|---|---|
| A1. Work routes | Brief, ledger read and rebuild wait up to 55 s; a write gets up to 30 s per post within a 55 s deadline. | `939aaa0c0a0`; documented at `8a55c406e71` |
| A1a. Main's waits | The sources disagree on the rebuild timeout. An earlier report gave 10 s; the checked POST default was 30 s, which the current documentation uses. Brief and ledger read each get up to 30 s. Writes get up to 30 s per post within a 65 s deadline. | `939aaa0c0a0` check; `17a153d1d0b` doc |
| A2. Session tables | Evicting a live entry logs no line. In the folder and token tables, when a dead entry is newer than a live one, the kept set can differ. The size bound matches main. | `939aaa0c0a0` |
| A3. Newest entry dead | All three tables drop the new dead entry and keep the older live entry; main keeps the new one. | Same session-table check as A2, with a dead entry written last |
| A4. In-flight reports | Non-core servers lose `reports_inflight` off. Only core declared it on main, so no shipped server differs. Main's declaration test passed on the earlier head and failed after the gate. | `2d7ae21ef7d` vs `939aaa0c0a0` |
| A5. Spawn warnings | A creator without a session ID can arm extra warnings on create and fork. Only logging differs. | Code inspection only; no run |
| A6. Registry writes | The daemon writes a temporary file and renames it; main writes in place. | Search for registry writes on `b2b1b6a1a0e` |
| A6a. Registry contents and mode | Ten inputs gave identical bytes and parsed records. Replacing a `0640` file gave `0644` under the probe's umask; main kept `0640`. Code reading found a new inode, broken hard links, the old file kept on a failed write, and UTF-8 rather than local encoding. | `6dbb8a06a02` |
| A6b. Write-search limits | The search excluded `os.open` with write flags, `shutil`, `Path.touch` and code moved between existing files. | Same registry-write search as A6 |
| A7. Patrol text | The guard accepts two texts armed with Fabric on but fires main's text off. New patrols store main's text. The recorded counts were 10 texts on base and 12 on head; no separate count was reported outside the log. | `2d7ae21ef7d` |
| A8. Old grant | After an on-run, the next off install removes the conductor's stored `work_grant_mcp` auto-approval and records its revocation. A clean install writes main's 30 grants. | `2d7ae21ef7d` |
| A9. Skill text | The conductor skill and four references changed by +81/-14. The writing-tests memory reference changed by +1/-1, for +82/-15 across all six files. Dispatch now says one prompt per call rather than per item. The check searched for on-only terms. Every hit was in a sentence or section that names the preview. The check did not inspect all 82 lines word by word. | `2d7ae21ef7d` vs `7c8d101d998` |
| A10. Sharing cap | With sharing enabled and a configured cap of zero, the helper returns 1 on base and 1,000,000 on head. Its only caller cannot reach it off. | `2d7ae21ef7d` |
| A11. Broadcast targets | The schema cap rose from 50 to 256. Off, 51 targets pass the schema but the operation refuses more than 50. | `2d7ae21ef7d`; schema run, operation code read |
| A12. KAS parent | A parent serving other chats can host a sub-agent where main would not allow it. Off, no parent is chat-shared. | `2d7ae21ef7d`; merge resolution `6bc841f6963` |
| A13. Memory repair | Background-spec repair resets eight consolidation lanes rather than one. The seven extra sessions do not exist off. | `2d7ae21ef7d` |
| A14. Test constants | A patched retention budget above 256 MiB reads as 256 MiB off; base reads the patched value. No product path writes it. The sharing-floor, retained-byte and parked-call constants keep their on values. | Check with a patched retention budget |
| A15. Relay below floor | Main's test for a dedicated KAS runtime below the sharing floor passed before the gate and failed after. | Below-floor relay test, before and after `93996ac232f` |
| A16. Prompt | One line differs: the memory-pressure clause changed and the prompt explains waiting starts. The diff shows the change. Only the log records the earlier decision. | `8a55c406e71` vs `1626585a402` |
| A16a. Text claim | The MCP documentation says “every text a model reads is main's”; the prompt diff on the same commit shows otherwise. The two disagree. | `8a55c406e71` |
| A17. Scratch index | The index prunes less often than main and reuses the parse while the file is unchanged. Main prunes on each write and reparses. Neither returns a stale row. | `91972697725`; not re-measured |
| A18. Monitor wake | Head reads the conversation generation when the monitor holds the session; main reads it only on recovery. A `/new` before the first build can drop a replay that main would run. | `91972697725`; code read, not run |
| A19. KAS batch | Grouping runs on the event loop after projection instead of on the build thread. Order and result match. | `91972697725`; code read, not re-measured |
| A20. App owner | The app-owner cache also runs with Fabric off. | `91972697725`; not re-measured |
| A21. Watchdog | A second switch read in `check()` is unguarded. With every read forced to fail, each check raised and logged no warning; main logged one. The real read uses constants and the environment. | `a30dc586380`; not re-measured |
| A22. Stall log | `describe_loop_thread` defaults to including callers. Its only product caller passes the switch, so the extra lines are absent off. A new caller using the default would include them. | `a30dc586380`; code read |
| A23. Bound functions | The list adds `grant`, `restore`, `_clear` and `_bind_step`; main's list test fails off. The three grant functions grant nothing off. Seven comparable inputs bound matching shared fields; two raised the same errors. | `9d1c27f38b6` function-list and workflow binding checks |
| A24. Close and bind | Off, `_clear` returns before binding when the ledger closes or binds. Main makes no such call. | `9d1c27f38b6` bind-step check |
| A25. Switch flip | A report reads the switch when it arrives. A timer already armed before an on-to-off flip still sends the slot update it owes. | Switch-change case; not run |
| A26. Spawn flags | Setting both incomplete and over-cap flags off made no difference to any answer in the eviction probe. The code remains. | Eviction test on `17a153d1d0b` |
| A27. Preview retirement | A person who enabled the old preview on main loses that sharing with Fabric off. The implementation PR needs a breaking-change note. | `91972697725` retirement check; callers checked on `2d7ae21ef7d` |
| A28. Relayed MCP initialize | The relayed MCP initialization reply advertised `kirocrew.inflight-report` for six extra Crew servers: cron, dashboard, guide, mate, panel and work. With Fabric off, only `kirocrew-core` should advertise it, as in the server-built reply on main. B31 removed the extra advertisement. | `8a55c406e71`: 30 relay cases failed off, as on `56ae5b68acb`; main: 153 passed. Correction merged in `453701a7521`. |

Examples from the 31 entries for changes behind the switch, including subrows. Each commit below introduced the change unless the table names the build tested.

| Class | Off behavior restored to main | Evidence |
|---|---|---|
| Paths and folder placement | The off path check restores main's answer for a KAS built-in's relative path. Missing joined folders follow main's creation rules. | Path probe `b2b1b6a1a0e`; join check `748978eb853` |
| Stalls and process lifetime | Busy-loop and Windows paging delays require Fabric on; failed session load no longer adds a close off. | Watchdog probe `b2b1b6a1a0e` (Windows simulated on Linux); load gate `4861c52b2d9` |
| Limits and queues | A busy tool thread queues main's 32 calls and serves them in arrival order. | Gates `0082a691cff`, `939aaa0c0a0` |
| Ledger and notifications | `accept_eval` evaluates the ledger in one call; work-row updates send at once. | Gates `0d79cc70666`, `9a8c957a308` |
| History and spawn trees | Incomplete tree reads count as unknown and spawns leave the projection oldest first. | Gates `31bf24ebfdb`, `eab0f231571` |
| Workflow requests | Off, the merged request route matches main, including refusal or drop of step approvals and frames. | Test after the merge at `23cb9f29f96` |
| B31. Relayed tool capabilities | The relay now takes its in-flight capability from `StdioServer.inflight()`. On `afce240fcf9`, an independent 56-row probe matched `7c8d101d998` byte for byte off and matched `56ae5b68acb` with Fabric actually on. Off, the match was to the merge base, not to later main: guide instructions and tool-list fields differed. Reverting the relay change reproduced the 30 failures. | `afce240fcf9` before merge; the independent trial merge was `40f2cd3c7af`, not `453701a7521`. |

Who reads the relay's old capability field remains disputed. One prediction was that pooled non-core servers would get a shorter timeout. Nobody traced or tested that prediction. A code inspection found that gatewayd reads the server-built reply and the relay sends its reply to the agent engine. An independent code inspection agreed. Nobody traced whether Kiro CLI or KAS reads the field.

The gate studies did not run on Windows or macOS, start a real KAS engine or gateway, exercise real KAS `session/close`, or run the frontend, full suite, local gate or CI. The docs-only commit `d8f04ef18cb` describes what happened when a Stop was saved on `8a55c406e71`: the best-effort save did not raise on the injected I/O error. Stop during a turn and Stop on an idle chat each sent one notification and filed one blocked report. Persistence across a full disk remains unproven. The documentation author ran only repository checks for this edit. The Stop probe was not repeated, and nobody independently checked the revised wording.

Other gate paths not exercised: the failed-load wire on real KAS, default reachability for the tool-free loader, and the file-send open-folder case. No run covered a real stuck turn, a turn observed by `watch_agent_turns` with Fabric on, or a prompt with stale frames.
The Stop checks did not cover HTTP send after Stop, the sign-in poll loop or runtime-death notes through a full turn. The 68 tests specific to Fabric on have no separate checks for Fabric off. No test checked outside apps calling the sharing SDK helper. The authors could not run the repository's Black formatting script. Independent checks of the switch-off changes passed it.

Repeating tests removed since main on `2d7ae21ef7d` with Fabric off gave 45 failures and 68 passes. That comparison did not settle which failures count as exceptions. The pause-exit test failed once with Fabric on there but did not fail in 12 repeat runs across that build and `b2b1b6a1a0e`.

A `docs/decisions/` entry for replacing the old preview must name the maintainer who agrees to the replacement and link that decision. This draft does not record such agreement.

## Security considerations

Sessions in a shared process have no separate OS boundary. A tool grant does not confine files or all outbound traffic. A local connection to the tool daemon grants no authority by itself. The daemon checks the live session and the requested server.

**Sharing scope (`2d7ae21ef7d`).** With Fabric on, one person's Kiro Agent chats can share a KAS process across Bots and memory stores. The placement check passed 3/3 on base and off, but failed 3/3 on against main's old isolation rule. With `agent.chat_runtime_sharing_isolate_people` unset, Shared Crew on isolates by known person; unknown, system and app callers each stay alone. Unset on a one-person gateway pools callers, including an unknown caller. Explicit true isolates; explicit false permits compatible sessions from different people to share. When unset, an unreadable Shared Crew setting isolates. The owner can change this setting live.

**File-hook decisions (`2d7ae21ef7d` vs `7c8d101d998`).** With Fabric on, six of 67 inputs changed from refusal to allowance: one absolute edit and five reads. Ten changed from allowance to refusal: six edits and four reads. The other 51 kept the same action. An earlier count said none of the six newly allowed requests was an edit. Its table disagrees, and the independent recount found one edit. Main's rules did not protect that edit's named file. Of 18 added absolute edits, ten were allowed and eight refused on; every refused request targeted a protected file directly or through a link. Of the original inputs, none of the 67 differed between head on and trunk on. Off matched main on 85/85 after normalizing the per-run home path. These were hook decisions, not writes. The recheck did not run the transport hop, separate edit-denial check, other scenarios for the added edits, relative symlinks, Windows or non-KAS harnesses.

**Spawn history (`939aaa0c0a0`; eviction check `31bf24ebfdb`).** With Fabric on, a spawn read cut only by evicted spawns still admits release and adopt for a chain still held in the spawn-history projection. The on path keeps the trunk's eviction order, removing self-parented spawns first. Off returns to main. The six differing cells in the 75-input eviction check compared off *before* `eab0f231571` with base; they do not count on-versus-base differences.

**Workflow approvals (`b65d5b2e8e9`). With Fabric on, the run's parent chat decides a KAS workflow step's approval. In Normal mode a read-only step request is allowed with no card.** Main refuses the step's request. The check's built-in, governance and hook refusals still held. A Normal-mode write waited for the person's card. The maintainer's review covers this retained approval behavior.

**Workflow hooks (`b65d5b2e8e9`).** Code reading placed the step's hooks on the parent's side: global hooks, the parent turn's agent-spec hooks and folder, and KAS folder hooks at the provider's working directory. In runs with real hooks, head on between turns versus main off in a turn differed in 0 of 36 cells. Deny, error and timeout all rejected the request. This on behavior stays.

**Inherited from main.** In the same hook check, when `hooks.json` could not be read, no hook ran. A read-only request was allowed. In Normal mode a write was not auto-allowed: the request waited for the person's card, and nothing was written back. With Fabric off, relative KAS paths are checked as on main; this proposal does not change that check.

Two weaknesses of main found during this work are unchanged by this proposal and were reported to the maintainer privately. Reporting them does not waive the risk.

**Daemon replacement on a switch change (`8a55c406e71` vs main `1626585a402`).** When gateway and daemon have different Fabric settings, an accepted request to stand down ends the daemon and writes an audit record (SEL). The on gateway's same-code health check treats a reply without the Fabric setting as a mismatch: it replaces the daemon rather than adopting it. An on daemon includes `runtime_fabric: true` in its reply. When both ends use the same setting, the refusals match main.

The test sent requests from the daemon's owner to a daemon that supported PDF. Without a Fabric field, the on daemon stood down if the request named PDF, omitted the needed capabilities or listed none. Main and the off daemon refused those requests. All three rejected a needed capability given in the wrong type. Only an on gateway sends `caller_runtime_fabric` set to true. With that field, the old off daemon stood down when the request named PDF or omitted the needed capabilities. Main and the on daemon refused both. A stand-down on a switch mismatch records that the daemon “was started with the other Runtime Fabric value”.

The sender check did not change. Main, head off and head on refused all three requests from a non-owner and recorded `denied` in the audit log. The sender was neither the daemon's owner nor the program that replaced that owner via `exec`. Main already permits its owner to end a daemon when the caller's fingerprint differs. These tests did not use a live gatewayd or socket, a real gateway or any engine.

**Authority to grant a tool server (`8a55c406e71`).** The authorization tool `work_grant_mcp` exists only with Fabric on. It grants servers to the worker for a named work item, never to a caller-supplied session. The `POST /api/work-ledger/grant-mcp` route uses `mcp_grant_record.grant` to enforce the grant limits. Code reading found that the caller must own the ledger and the item must be open and bound to an open local session. Another conductor's item reads as `item_not_found`. The route also refuses `no_ledger`, `item_not_open` and `item_not_bound`.

Each server must be in the worker's own spec and in the conductor's selection without its grants. A grant cannot pass on. A backend outside `SELECTION_BACKENDS` gets `mcp_selection_unsupported`; a server outside those bounds gets `unknown_mcp_server`. The grant adds no `allowedTools` or `autoApprove` entry. Closing or rebinding the item clears it; children, forks and sub-agent runs do not inherit it. With Fabric forced on in the grant tests, 54 work-grant tests and 13 grant tests passed, including caller, argument, backend, server-name and denial-audit checks. No real gateway or engine ran. The rest of the on tool list and the full suite were not tested in this check.

**Maintainer decision on the old preview.** Replacing the old preview requires the maintainer's recorded agreement. First Principles needs a covering RFC on main or a maintainer's recorded decision for the implementation head. These security notes do not approve a release.

## Alternatives considered

Keeping main's placement limits the effect of an engine failure, but repeats setup and memory use. Starting every tool server for every worker also charges workers for servers they never call. Named grants let a worker request a missing server.

## Open questions

- Which switch-off differences may remain? Beyond the recorded notes: undecided, awaits Bolin.
- Which failed checks, if any, may a release carry? Undecided, awaits Bolin.
- When should the code be submitted, and in what units? Undecided, awaits Bolin.

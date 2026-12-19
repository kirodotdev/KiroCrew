# Signed-in test: Kiro engine memory, session-less calls

For the person who runs the signed-in test. Answers RFC §9 items 1 and 9 (on kiro-cli's v3 engine), 2, 4, 5, 7, 10 and 11,
and gives the §7 numbers for list, get and the engine half of each write round trip. Items 3, 6, 8 and 12, and items 1 and 9 on Crew's own bundle process, are at the end.

Script: `kiro_memory_probe.py` (stdlib Python 3, one file). With no flag it does nothing. Unknown
flags are refused (exit 2). It refuses to run unless `KC_TEST_POD=1` is set and `HOME` is not
a home that holds Kiro Crew's own data (exit 1). It talks to no gateway and needs no port or token.

## What it does

1. Starts its own engine: `kiro-cli acp --agent-engine v3`, under the pod's HOME.
2. Sends `initialize`. `--init` picks the settings:
   - `crew` (default): `_meta.kiro.settings.memory = {"mode": "disabled", "reflection": false}`.
     This is what Crew sends on every local KAS process. The Kiro Memory switch does not change it
     (`kas_memory.runtime_memory_mode`, PR #46180).
   - `optout`: the same plus `userMemoryOptIn: {"enabled": false}`, which Crew adds while a memory
     provider replaces its memory (`harness_pin`). The control.
   - `bare`: no settings.
3. Sends, with no `sessionId`: `_kiro/memory/getSyncStatus`, `_kiro/memory/list` (`limit` 100,
   then every page), and `_kiro/memory/get` on one made-up memory. Each is repeated `--repeat`
   times (default 20) and timed.
4. Writes one JSON file under `./results/` and prints only its path. The file's `methods_sent`
   counts every method the run sent, and `write_methods_sent` lists the writes among them
   (`import` on a `--seed` run; `create`, `update` and `delete` on a `--write-pass` run), so a
   file says what the run did to the account.

The file holds answer shapes (field names, types, lengths), totals, counts by type, counts by
scope, timings (p50, p95, max), the sync status, the error code and text (text only when it is a
known engine string with no memory data), the `_kiro/memory/*` notices seen, and the made-up
memories as they are. A memory whose title does not start with `kc-test-` is recorded as its
shape only. Its text is never printed or stored. Any key that is data rather than an engine field
name (a scope name, a metadata key, an id) is stored as a short sha256 hash, except `Global`,
`UNKNOWN` and the made-up repo. A status or count value is kept only when it is a number, a
boolean or one word; other text is stored as its shape.

It writes to the account only with one of two flags, both off by default:

- `--seed N` imports N made-up `kc-test-` memories (at most 1,000; the pinned engine refuses a
  store past 1,000).
- `--write-pass` creates up to 10 made-up `kc-test-write-` memories one by one, edits each, deletes
  each, and times every step (§9 items 9 and 11). It then sends made-up inputs that each write
  refusal should answer and records each answer in full (§9 item 10). An input the engine accepts
  is deleted again. It edits and deletes only ids it created in that run.

Without them the probe sends only `initialize`, `list`, `get` and `getSyncStatus`.

## Why there is no switch on / switch off run here

The Kiro Memory switch changes what Crew states for a session (`session/new`, `session/load`).
A process's `initialize` states `disabled` either way. So a probe that starts its own process
sends the same thing with the switch on or off, and a run "with the switch off" would only
repeat the `crew` run. The `crew` run is the switch-off case for item 1.

The real on/off check needs Crew's own bundle process, which only the pod's gateway starts. It is
not in this kit, and the Phase 1 GETs do not observe it either: it stays pending until a procedure
that captures it is written.

## Before you start

- A throwaway TEST pod. kiro-cli is signed in inside it, as a TEST Kiro account that holds
  made-up memories only. Crew's sign-in alone is not enough: the probe drives kiro-cli, which
  signs in by itself.
- On that account, Memory is on (`/memories` in Kiro CLI) and memory sync is OFF from the start
  (steps 0 to 5). Step 6 turns it on, for items 4, 5 and 11; seeding with sync on would upload the
  1,000 made-up memories, and turning sync on later could pull deleted ones back.
- For item 5, a second device signed in to the same account, to change one memory on.
- To get from 1,000 to 100 memories at step 4, delete in Kiro CLI's `/memories` view, or delete
  the test account's memories and seed 100 again with `--seed 100` (sync still off).
- Copy this folder into the pod. Run every step from it, in the pod's own shell.

## Steps

```bash
export KC_TEST_POD=1
python3 kiro_memory_probe.py --help                       # does nothing
kiro-cli --version                                        # item 7: write it down

# 0. Made-up memories (writes, once): 1,000 by import.
python3 kiro_memory_probe.py --run --label seed --seed 1000 --repeat 1

# 1. Crew's initialize, 1,000 memories: item 1 (kiro-cli v3), item 2, the 1,000 row.
python3 kiro_memory_probe.py --run --label n1000 --init crew

# 2. Control. Expect list and get to answer -32602 "Memory is not enabled.".
#    getSyncStatus still answers: it skips that check in the engine.
python3 kiro_memory_probe.py --run --label optout --init optout --repeat 3

# 3. storeFull (item 10): one create at 1,000. The engine should refuse it.
python3 kiro_memory_probe.py --run --label store-full --write-pass --repeat 1

# 4. The 100 row: with memory sync OFF, in Kiro CLI delete made-up memories down to 100, then:
python3 kiro_memory_probe.py --run --label n100

# 5. Write pass below capacity, sync off (items 9, 10, 11). The file records the sync status.
python3 kiro_memory_probe.py --run --label write-sync-off --write-pass --repeat 10

# 6. Turn memory sync ON, change a memory in Kiro on another device, then the first call
#    (item 5: every run starts a new engine, whose first list waits for the cloud pull)
#    and the same write pass with sync on (item 11; item 4 from its sync status).
python3 kiro_memory_probe.py --run --label first-call --repeat 1
python3 kiro_memory_probe.py --run --label write-sync-on --write-pass --repeat 10
```

## One run that fills §9

`run_section9.sh` runs the steps above in order and ends with `fill_section9.py`, which prints a
draft line per §9 item: what each run observed (outcomes, counts, the evidence fields), and
`not run` or `not in this kit` where the files hold no answer. Read each line before pasting it
into the RFC. The script does not set `KC_TEST_POD`; export it yourself, on a throwaway TEST
account. With no flag it only prints the steps.

```bash
export KC_TEST_POD=1       # you, on a TEST account
./run_section9.sh          # prints the steps, sends nothing
./run_section9.sh --run    # runs them; stops twice for the steps that need you
python3 fill_section9.py results --kiro-cli-version "$(kiro-cli --version)"   # again, any time
```

Then, on the same machine, Phase 1's route check: with the Phase 1 build, open these in the owner's
own dashboard tab, the switch off, then on with one new chat started:

- `/api/memory/kiro`, `/api/memory/kiro/items/<an id from that list>`, `/api/memory/kiro/sync`.
- On main the same three answer 404.

These GETs show what Phase 1 itself promises: the switch off answers `available: false` with no
engine call, and the switch on reads list, get and sync status through a live engine. They do not
answer §9 items 1, 6, 8 or 9 on Crew's own process: the switch-off answer never reaches the
engine, and no GET sends a write or observes a `_kiro/memory/changed` notice. Those four stay
pending until a procedure that captures them is written.

## Reading the results

| RFC question | Where in the file |
|---|---|
| §9.1 (kiro-cli v3) session-less list | `n1000` → `probe.list_first.outcome` and `total` |
| §9.2 entry shape | `probe.list_first.entry_shape`, `made_up_entries` |
| §9.4 sync status | `write-sync-on` (or `first-call`) → `probe.sync_status_first.value` |
| §9.5 first call wait | `first-call` → `probe.list_first.ms` |
| §9.7 engine version and methods | `kiro-cli --version`; `probe.engine_info`; `probe.engine_memory_methods` |
| §7 list at 100 and 1,000 | `probe.timings_ms.list_100` and `list_all_pages` in `n100` and `n1000` |
| §7 list at 1,200 | not measurable with this engine (store stops at 1,000); record that |
| §7 open one memory | `probe.timings_ms.get` |
| §9.9 session-less writes (kiro-cli v3) | `write-sync-off` → `probe.write_pass.round_trips`: a `create` key appears only when create failed; `update` and `delete` each carry their own outcome |
| §9.10 each write refusal | `probe.write_pass.refusals` |
| §9.10 `storeFull` | `store-full` → `probe.write_pass.round_trips[0].create` |
| §9.11 does a write wait for the cloud | compare `probe.write_pass.timings_ms` in `write-sync-off` and `write-sync-on` |
| §6.6 does `updatedAt` move on an edit | `probe.write_pass.round_trips[].updatedAt_moved` |

## Not in this kit

- §9.3 metadata keys: they appear only in `export`. Run Kiro CLI's `/memories` export on the test
  account and look at one line.
- §9.12, a second device showing a change: needs a second machine signed in to the same account.
- §9.1 and §9.9 on Crew's own bundle process, with the switch on and off; §9.6 (does a
  `_kiro/memory/changed` notice reach Crew's reader); §9.8 (does Crew's bundle launch open the
  per-user store): these need the pod's gateway to start its own engine, and the Phase 1 GETs do
  not observe them (see "One run that fills §9"). They stay pending until a procedure that
  captures them is written.

## After

- Delete the made-up memories on the test account, or the test account itself.
- Delete the pod.

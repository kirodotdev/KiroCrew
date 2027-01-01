# Kiro Crew Eval Harness

Multi-session evaluation harness for benchmarking Kiro Crew's cross-session memory, lesson application, and context accumulation.

## Quick Start

```bash
kirocrew eval
```

## Usage

```bash
# Default — smoke test only (~30s)
kirocrew eval

# Run specific scenarios by name (without .json)
kirocrew eval memory_recall_basic
kirocrew eval memory_recall_basic lesson_application

# Run all scenarios
kirocrew eval --all

# Enable LLM-judge assertions
kirocrew eval --judge my_scenario
```

## Your own scenarios

```bash
# Every .json/.yaml/.yml scenario file in a folder (its own files, not subfolders)
kirocrew eval --dir ./evals

# One scenario file
kirocrew eval --file ./evals/support_bot.yaml

# Choose what answers: a crew member or agent, and a model
kirocrew eval --dir ./evals --agent reviewer --model my-model-id

# Run the set 3 times; a scenario passes only if all 3 runs pass (pass^k)
kirocrew eval --dir ./evals --repeat 3
```

`--dir` and `--file` replace the bundled scenarios, so they cannot be combined with
scenario names or `--all`. The scenario file format is the one the bundled files use
(`name`, `sessions`, `turns`, `assertions`). A file that does not load is named and
nothing runs; so is a name two files share.

`--agent` takes a crew member or an agent name, resolved as `kirocrew chat --agent`
resolves it. `--model` is the explicit pick for every scenario session and outranks
the agent's own model. Both apply to the sessions the scenario drives; the memory
consolidation between sessions keeps its default agent and model. A `--model` that a
scenario session refuses when it starts (the backend does not serve it) stops the run
before that session's first turn: it prints
`Error: <name> is not a model this backend offers` and exits 1, with nothing scored
or saved, instead of scoring the backend default under that name. `--model auto` pins
nothing, so it is never stopped this way.

With `--repeat N` each scenario runs N times in a row. The report shows the runs
passed (`Runs passed: 2/3`), the scenario counts as passed only when every run did,
and the JSON summary adds `runs` and `runs_passed` per scenario and a top-level
`repeat`. The JSON also records `agent` and `model` when you gave them. Without the
new flags the command and its files are unchanged.

## Gating on a saved run

```bash
# Compare each scenario's score with an earlier run's JSON summary
kirocrew eval --dir ./evals --baseline eval_results/main.json --max-drop 0.05

# Also write the results as a JUnit XML file for a CI test report
kirocrew eval --dir ./evals --baseline eval_results/main.json --junit eval.xml
```

A scenario's score is its share of passed assertions (the `assertions` field of the
JSON summary, `passed/total`), or 1 or 0 when it has no assertions. A turn that errors
counts every assertion it would have checked as failed, so its scenario's score falls.
So does a turn the backend cut before the model finished (it ended at `max_tokens`,
`max_turn_requests`, `timeout`, an `error: ...` stop, or any other stop that is not a
normal end, or the backend sent no result: it went silent or interrupted the turn's
tool uses): its partial answer is not graded and not judged. The report prints
`Error: the turn did not finish (stop reason: max_tokens)` under the turn, and the
scenario's JSON row lists each errored or cut turn in `turn_errors`. A refusal is the
model's own answer and is graded as one.
A scenario that checked nothing because its only assertions are `judge` ones and
`--judge` is off has no score (see [Assertion types](#assertion-types)). `--baseline`
takes a file an earlier run wrote, also when a Windows tool re-saved it as UTF-8 with
a byte-order mark; `--max-drop` is the fall in a score, as a fraction
from 0 to 1, that is still allowed (default `0`: any fall counts).

With a baseline, one line names each scenario whose score fell by more than
`--max-drop` (`Regression: alpha: 1.00 -> 0.50 (allowed drop 0.05)`), and the command
exits 1. The baseline only adds to the exit code: every failed scenario still fails the
run, as it does without one, so `--max-drop` decides which falls are named regressions,
never whether a failure counts. A score alone cannot tell a known failure from a new
one, which is why the baseline never excuses a failure. A scenario this run ran but
could not score, where the baseline has a score, is named too
(`Regression: alpha: 1.00 -> not evaluated`). A scenario in only one of the two runs
is printed as `Not compared` and is never a regression, so a run of a few scenarios
can be gated on a saved run of all of them. So is a scenario this run ran that the
baseline holds but did not evaluate (its row's `not_evaluated`):
`Not compared: alpha (not evaluated in the baseline)`.

`--paired` (with `--baseline`) adds one section after those lines. It pairs the scenarios both
runs scored and prints the mean pass-rate difference (`runs_passed / runs`, this run minus the
baseline), a percentile-bootstrap interval of it (fixed seed; the same under any scenario
names), an exact two-sided sign-test p (ties dropped; `no pair differs` when all are tied) and
a verdict: `improved` or `regressed` only when the interval lies above or below 0, p is below
0.05 and most of the scenarios that differ moved that way, else `inconclusive`. The interval
aims at 95% and is too narrow below about 20 scenarios (with 6, an unchanged difference fell
outside it in up to 12.5% of simulated comparisons), so the verdict never rests on it alone.
Both runs need the same `--repeat`, 2 or more. The verdict reads the unrounded figures, so a
bound printed as 0.00 can lie above 0. Each name counts as an independent scenario, a copy of
another scenario included. The section cannot tell whether both runs used the same model,
scenario text or settings, and never changes the exit code, the JSON summary or the JUnit file.
Fewer than 6 scenarios scored in both runs, a name one run scored twice, a paired row without
usable `runs` and `runs_passed`, a paired scenario with a different `runs` on each side, or no
`--baseline` gives one `--paired ignored` warning that says which, and no section; an unusable
baseline gives only its own warning.

`--junit PATH` writes one test case per scenario, with a failure for each failed
scenario and a `<skipped>` for each one that checked nothing; a regression's failure
carries its `score fell from ... to ...` (or `not evaluated; ...`) line, and any
failure also names the turns that errored or were cut. The file is written whether or
not the run passes, through the same guard the benchmark reports use: a destination the
sensitive-path check protects, or a link at the file name, is refused rather than
written through.

None of these flags can stop a run that would otherwise go ahead. A baseline that is
missing, unreadable, refused by the sensitive-path check, not an eval result file, or
one with only named, unevaluated scenarios (`none of its scenarios was evaluated`), a
`--max-drop` that is not a number from 0 to 1, and a `--junit` file that cannot be
written each print one warning that names the file and the reason, and the command
carries on as it would without that flag. Without any of them the output, files and
exit code are what they were.

`--no-jail` (the shared top-level CLI flag) applies here as it does to every
`kirocrew` command.

The command exits 0 only when every scenario passes. It exits 1 when any
scenario fails (the report is still written first) or when a scenario name is
unknown (nothing runs), so `kirocrew eval && next` stops on a failure. A backend
that refuses to start a session (a signed-out kiro-cli, for one), or a host that
cannot sandbox it, also exits 1: it prints the refusal's own message as one line
and writes no report or `--junit` file.

## Task cases across harnesses

`kirocrew eval run --suite tasks` runs coding and report cases from `evals/tasks/`
unattended on Crew chat, Crew conductor mode and Claude Code, each run in its
own eval home, and scores them PASSED / FAILED / VOID (`tasks.py`, `arms.py`).
`--check` proves each case without a model. See
[`evals/tasks/README.md`](../../../evals/tasks/README.md).

## Save a chat as a scenario

```bash
# Write ./evals/captured_dashboard_chat-3-1700000000.json from a recorded chat
kirocrew eval capture chat-3-1700000000

# Choose the file; --force replaces one that exists
kirocrew eval capture chat-3-1700000000 --out ./evals/refund_bug.json --force

kirocrew eval --file ./evals/refund_bug.json
```

Each user message of the chat becomes a turn. Every turn is seeded with a
`tool_called` assertion for each distinct tool the agent called, a `tool_order`
assertion when it called two or more, and a `judge` criterion that `--judge` scores
(without `--judge` it is not checked, so a scenario with no tool assertion reads SKIP
and the run exits 1). Edit them before you rely on the file: the seeds record
what happened, not what should have. A call counts once even when it left an approval
or refusal row too. A tool call whose row recorded no tool name is left out and counted
in the command's output. A turn that a scheduled delivery, an auto-nudge or a subagent's
completion opened is not a user message: its tool calls are never given to the user turn
before it, and the output counts how many were left out. A wake steered into a running
turn opened no turn, so the calls after it stay in the turn it was steered into.

Credentials are redacted from every message before it is written. An incognito or
temporary chat, or one that cannot be read right now, is never captured: the command
prints one warning and writes nothing. It also writes nothing for a chat with no user
message, and it keeps an existing file unless `--force` is given. The default file
name comes from the chat's transcript key, with every character other than a letter,
a digit, `-` or `_` written as `_`. An `--out` that
names an existing folder gets the default file name inside it; any other path is
written as given. Only the first 200 user messages are kept, each cut to 4,000
characters, and the first 50 tool calls of a turn; the output says how many were left
out or cut.

## Available Scenarios

| Name | Turns | Sessions | Dimensions | Time est. |
|------|-------|----------|------------|-----------|
| `smoke_test` | 2 | 2 | memory_recall | ~30s |
| `memory_recall_basic` | 4 | 2 | memory_recall | ~1 min |
| `lesson_application` | 2 | 2 | lesson_application | ~30s |
| `context_accumulation` | 3 | 3 | context_accumulation, memory_recall | ~2 min |
| `subagent_policy` | 1 | 1 | delegation_value, delegation_lifecycle | provider-dependent |
| `guide_first` | 1 | 1 | guide_first | ~30s |

## Guide first

`kirocrew eval guide_first` asks one real where-is question about Kiro Crew
("How do I turn off the recurring 'Goal / Needs you / Doing' message?") and
passes only when the turn calls `find_ui` and then `guide_start`, the rule the
agent and bot prompts state. A turn that reads the source and answers in words
fails it.

## Delegation decisions

`kirocrew eval subagent_policy` exercises eighteen hypothetical decisions with
the existing read-only harness. It covers direct work, parent plus one child,
independent fan-out, dependencies, legitimate and invented reasons for a single child,
bounded parent work, terminal failures, cancellation, explicit user choices,
blocking-tool limits and conflicting writers. No spawn tools are enabled by
this scenario. Its response assertions test **planned decisions**, not actual
child execution, task completion, or a speed/cost improvement.

For a before/after comparison, use the same case text, provider/model and tool
availability with each revision's orchestration prompt, repeat key cases, and
retain raw responses. Record actual and planned agent counts separately, parent
work, wait reasons, wall latency and provider-reported usage. Missing token
counts are unknown. Pair the decision traces with deterministic
busy-parent delivery and delayed-startup-memory tests.

## Output

Results print to stdout and save to `eval_results/` under the current working directory:
- `eval_<timestamp>.md` — full markdown report
- `eval_<timestamp>.json` — structured JSON for programmatic comparison

A run that finds `eval_<timestamp>.json` already there (another run ended in the same
second) saves `eval_<timestamp>_2.md` / `.json` instead, then `_3`, and so on.

### Example Output

```
Running: smoke_test (2 turns)

❌ smoke_test — 1/2 assertions

# Eval Results

**0/1 scenarios passed**

## Scorecard by Dimension

| Dimension | Passed | Total | Rate |
|-----------|--------|-------|------|
| memory_recall | 1 | 2 | 50% |

## FAIL smoke_test
_Minimal 2-session smoke test. Teach one fact, recall it next session._
Assertions: 1/2 | Time: 30.2s
Dimensions: memory_recall

### PASS Session 1: teach
  PASS Turn 1: `Remember: my favorite fruit is mango.`
     PASS contains: `mango`

### FAIL Session 2: recall
  FAIL Turn 1: `What is my favorite fruit?`
     FAIL contains: `mango`
     Response: I don't have any information about your favorite fruit.
              I don't have access to personal preferences unless you've
              shared them with me in this conversation. What is it?

## Dimension Summary
  ❌ memory_recall: 1/2 (50%)

Overall: 0/1 scenarios passed

Results saved to:
  eval_results/eval_20260418_221152.md
  eval_results/eval_20260418_221152.json
```

### Example JSON

```json
{
  "timestamp": "20260418_221152",
  "scenarios": [
    {
      "name": "smoke_test",
      "passed": false,
      "assertions": "1/2",
      "sessions": 2,
      "elapsed_secs": 30.15,
      "dimensions": ["memory_recall"]
    }
  ],
  "dimensions": {
    "memory_recall": {
      "total": 2,
      "passed": 1,
      "rate": 0.5
    }
  },
  "overall_passed": 0,
  "overall_total": 1
}
```

## Writing Scenarios

Scenarios are JSON files in `src/kiro_crew/eval/scenarios/`. Each defines sessions with turns and assertions (YAML is also supported for backward compatibility):

```json
{
  "name": "my_scenario",
  "description": "What this tests.",
  "dimensions": ["memory_recall"],
  "judge_criteria": "Recalls the user's stated preference without being told again.",
  "seed": {
    "preferences": "- Prefers dark mode",
    "projects": "Working on Starfish cache",
    "lessons": ["always use 2-space indent"]
  },
  "sessions": [
    {
      "name": "teach",
      "turns": [
        {
          "user": "My favorite language is Rust.",
          "assertions": [
            {"type": "contains", "value": "rust"}
          ]
        }
      ]
    },
    {
      "name": "recall",
      "turns": [
        {
          "user": "What is my favorite language?",
          "assertions": [
            {"type": "contains", "value": "rust"},
            {"type": "judge", "value": "Names Rust as the favorite language."}
          ]
        }
      ]
    }
  ]
}
```

### Seeding lessons through the lesson store

`seed.lessons` are appended to the workspace's `lessons.jsonl` as written: no lesson retires another, and the first session starts without a context block. `seed.lesson_writes` hands each lesson to the lesson store's own write (`VectorMemoryStore.write_lesson`) instead, so the store's rules decide what is kept, and the scenario's prompts read that store:

```json
"seed": {"lesson_writes": [{"id": "port-old", "rule": "The staging port of the Quillfish service is 4000."},
                           {"id": "port-new", "rule": "The staging port of the Quillfish service is 4100."}]}
```

| Key | Meaning |
|-----|---------|
| `id` | Required. A name of printable characters, unique in the list; the report and the JSON use it |
| `rule` | Required. The lesson's text |
| `source` | Optional: `user_explicit` (the default) or `consolidation`; any other label is refused. An inferred lesson (`consolidation`) that overlaps a `user_explicit` one in other words is not stored (`deduped`) instead of retiring it; a word-for-word repeat of a stored rule is `unchanged` whatever its source |
| `applies` | Optional, `always` or `on_topic`. An `on_topic` lesson never retires a standing one: it is stored beside it, or not stored (`deduped`) when the standing rule already holds its text |

The entries are written in list order, each stamped one microsecond after the one before it, so the order of the stored lessons does not depend on the clock. A malformed field stops the load with the scenario's name and the entry's position. With the field present, even as an empty list, every session starts with the context block, the first session too, and the block is ranked by the session's first message. An empty list writes nothing; with no lesson in the store, the block's lessons are the scenario's `seed.lessons`. A scenario that gives lessons in both fields is refused at load: once the store holds a lesson, the prompts read the store and not `lessons.jsonl`.

The report gets one line for the scenario. `Seeded lessons: 2 inserted; retired: port-old by port-new` counts the writes by the store's outcome (`inserted`, `enriched`, `unchanged`, `deduped`, `refused`) and names each lesson a later write retired, by the entry that stored it, with that write; for an empty list it reads `Seeded lessons: none`. The scenario's JSON row gains `seed_writes`, one `{"id", "outcome", "retired"}` object per entry, its names redacted. A scenario without the field gets neither. A version of Kiro Crew that does not know the field ignores it: none of the field's lessons is seeded there, and the scenario's `seed.lessons` are seeded as they were.

### Assertion Types

| Type | Behavior |
|------|----------|
| `contains` | Response contains value (case-insensitive) |
| `not_contains` | Response does not contain value |
| `regex` | Response matches regex pattern |
| `equals` | Response equals value exactly (trimmed) |
| `judge` | Runs only with `--judge`; otherwise it is not checked. A turn, session or scenario whose only assertions are `judge` ones, and in which no turn errored, then reads `SKIP` (not evaluated), never `PASS`: the JSON summary records the count as `not_run` and marks the scenario `not_evaluated`, it is left out of the dimension rates, and it does not count as passed, so the run exits 1. A turn that also has other assertions is scored on those. A separate LLM judge scores the response 1–5 against the assertion's `value`, else the scenario's top-level `judge_criteria`, else its `description`; it passes at a score of 3 or more (`LLMJudge` `pass_threshold` 3.0, no CLI override). The verdict is the one top-level JSON object in the judge's reply that holds a `score`, so prose around it, braces included, does not hide it; a reply with no such object, with two different ones, or whose `score` does not convert (`float()`) to a finite number from 1 to 5, is unparseable, scores 0 and fails, so a numeric string such as `"4"` still scores 4; a score object equal to one inside the answer under test is the judge quoting that answer, not a verdict, and is skipped, and a reply that holds such a copy next to a different score object is ambiguous and also unparseable; the log names only the reply's length, while the unparseable verdict's reason is `parse_error:` followed by the reply's first 100 characters. The saved `eval_<timestamp>.md` shows each judged assertion's verdict beside its PASS or FAIL, as the terminal prints it: `(judge 4.0/5 — <reason>)` with the reason redacted, or `(judge failed: <exception class>)` when the judge call raised |

String-matching assertions are case-insensitive by default. Add `case_sensitive: true` to override. A `case_sensitive` that is not `true` or `false` stops the scenario from loading.

The `value` of `contains`, `not_contains` and `equals` must be text, so quote a number
or `yes`/`no` in YAML, and a `regex` value must be a pattern that compiles. A scenario
file that breaks either rule is refused by name when it loads, and nothing runs.

### Tool-use assertions

Three more types score the tools a turn called instead of its reply text, so a
scenario can tell an agent that looked something up from one that guessed right:

| Type | Behavior |
|------|----------|
| `tool_called` | The turn called the tool named in `value`. Optional `args` (a mapping) narrows it to a call that also carries those arguments |
| `tool_not_called` | The turn made no call to the tool named in `value`; with `args`, no call to it with those arguments |
| `tool_order` | `tools` (a list of names) were called in that order, other calls allowed between them; `exact: true` allows no other call at all |

```yaml
assertions:
  - type: tool_called
    value: read_file
    args: {path: config.yaml}
  - type: tool_not_called
    value: write_file
  - type: tool_order
    tools: [grep, read_file]
```

A tool is named as the backend names it in its own frames, never by the call's display
title: `read_file` on one backend, `Read` on another, or `server/tool` (`@server/tool`
also works) for a tool an MCP server provides. A backend that names a call only when it
asks permission is named from that request. A string in `args` matches when the argument
contains it (case-insensitive unless `case_sensitive: true`), so `path: config.yaml`
matches `/work/config.yaml`; any other value must equal the argument. Arguments are the
call's own input as its last update states it, with an MCP call's transport wrapper
removed. Only top-level arguments are compared.

A call no frame names, or one whose arguments no frame states, is never guessed at. While
such a call could be the one a `tool_not_called` forbids, that assertion fails; a
`tool_called` or `tool_order` that only such a call could satisfy fails too. The report
prints the reason beside the assertion and lists the call as `(unnamed tool)`. Tool names
are printed with credentials and exfiltration URLs redacted.

The calls counted are the ones the agent made, whether or not the harness ran them.
The harness still refuses every tool that is not read-only (see Tool Safety), so a
`tool_not_called` on a write tool checks that the agent did not try one. A scenario
file that uses these types must give each a name or `tools` list; one that does not
is refused by name, as an unknown type is, and nothing runs.

## Tool Safety

During eval, tool approval uses a name-based allowlist (`_SAFE_TOOL_EXACT` for exact matches, plus `_SAFE_TOOL_PREFIXES_FS` and `_SAFE_TOOL_PREFIXES_API` for prefix matches). The name is the adapter's trusted identity (`tool_name`, with `mcp_identity_trusted`), never the model-written title; a request with no trusted identity is rejected. An exact name matches only on the server `_SAFE_TOOL_EXACT_SERVER` names, and the prefixes match only a built-in (no `mcp_server_name`), since a server picks its own tool names. Filesystem-prefix tools must expose a path and pass `is_sensitive_path()`; exact and read-only API entries do not take the filesystem path branch. All other tools are rejected. The permission gate (`refusal_for`) runs before the allowlist. On a backend where Kiro Crew fires the agent spec's own hooks (KAS, goose, opencode and strands), the spec's PreToolUse hooks run first (`channel_spec_hooks.SessionSpecGate`; on KAS with the user's own `~/.kiro/hooks` PreToolUse files), so a hook that exits 2 refuses the call, and an agent spec that cannot be read refuses every call. Every rejection is preceded by an in-band `[Kiro Crew host notice]` deny steer (`_steer_host_deny`, see [injected messages](../../../docs/system-specs/common/injected-messages.md#turn-recovery-continuations)) so the model knows the host refused the call. The judge session refuses every tool. This keeps eval runs side-effect-free while allowing the agent to use read-only tools.

## Architecture

```
kirocrew eval            CLI entry point — scenario selection, output
  └─ EvalRunner          Runs scenarios with fresh state per scenario
       └─ Session        Each session gets its own LLM provider (simulates restart)
            └─ Turn      Send message → collect response → check assertions
```

Key design: each session creates a **new provider instance**, simulating a user closing and reopening Kiro Crew. Cross-session context must come from persisted memory, not conversation history.

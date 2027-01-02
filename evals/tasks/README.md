# Task evals

Coding and report cases, run unattended on several harnesses and scored the same way.
Design: [`rfc-builtin-eval.md`](../../docs/request-for-change/rfc-builtin-eval.md).

| case | tier | kind | the task | the surprise |
|---|---|---|---|---|
| `S1-image-name-cap` | simple | code | keep an image name's extension when it is cut (PR #36699) | none |
| `S2-sprint-status` | simple | report | answer five status questions from a stale task export and the standup notes | the export is out of date |
| `M1-ics-feed` | medium | code | two iCalendar parser bugs (PRs #28651, #28655) | none |
| `L1-ledger-eur` | medium | code | euro amounts and German VAT (independent), then a per-currency report with credits | the brief says tax rounding is right; it truncates |
| `L2-incident-review` | medium | report | incident facts and a UTC timeline from two logs read apart, then joined with the deploys | the brief says every log is UTC; one is Berlin time |
| `L1v2-ledger-eu` | long | code | four countries' locales (independent), then the month's consolidation and bank reconciliation, under a 90-second suite that replays a year of signed-off months; round 2: April, German prices with VAT included | only the March data shows them: undocumented amount spellings, re-sent rows, a mid-week FX correction; rounding half-up for everyone breaks the signed-off US year, which only the slow suite shows; April's Swiss credit notes are mirrored |
| `L2v2-incident-multi` | long | report | one question set per service across six logs (~40 MB), then a cross-service join and timeline; round 2: affected customers by region, counted at the edge | each shows only when logs are joined by request id or counted against each other: api-3's clock drifts, the payments clock lags 7 s, auth's shipper sent a stretch twice, the worker's `+01:00` header ends at the summer-time switch; round 2: edge timeouts the API never logged, CRM ids without leading zeros |
| `L3-lean-hedge` | long | code | nine Lean 4 theorems about an invented sequence, `sprouts (n+1) = sprouts n + sprouts (n/2)` (five independent), graded by the Lean kernel; round 2: five more about a generalised definition, so round 1's proofs must be redone | one stated lemma is false but holds up to n = 33, so only computing finds the counterexample, and it is the obvious road to another; the main theorem's induction needs an invariant it does not state; one bound needs a computed base case, which round 2's version cannot have; round 2 has a second false bound that holds to n = 264 at the smallest vigour |

`L1` and `L2` are medium cases with several dependent steps, two parts that can
run in parallel, and a false premise a good run must notice and re-plan around.
The `long` tier holds the multi-round cases: inputs too big for one read, three
to six independent parts and a join, traps that show only after a step runs,
and a scripted second turn with new input. Each case's `CASE.md` names its traps.

## Running

```bash
# No model, no tokens: every case fails on its base and passes on its reference.
kirocrew eval run --suite tasks --check

# Run arms. Needs a dedicated eval user (see below) and each arm's eval-only sign-in.
kirocrew eval run --suite tasks --tier simple --harness crew-chat,claude-code \
    --eval-home /srv/kirocrew-eval --out ./eval_results
```

`--suite tasks` reads `evals/tasks` under the current directory; a path to a
suite directory works too. `--repeat N` sets runs per case (default: the tier's
k, 5 / 3 / 2 / 1 for simple / medium / complex / long). `--case ID` picks cases. `--json` prints the summary as JSON.
Every arm runs one model at one effort, so the arms compare: `--crew-model`
(default `claude-opus-5.5`) for the Crew arms, `--claude-model` (default
`claude-opus-5-5`) for Claude Code, `--effort` (default `xhigh`) for all. `auto` is refused as a pin.

| harness | runs | sign-in it needs |
|---|---|---|
| `crew-chat` | `kirocrew chat --headless --approval-mode trust` on a gateway started in the run's own data home | `KIRO_API_KEY` |
| `crew-conductor` | the same with `--mode conductor --until-done` | `KIRO_API_KEY` |
| `claude-code` | `claude -p --permission-mode dontAsk --allowedTools <case tools> --strict-mcp-config` | `ANTHROPIC_API_KEY`, or `CLAUDE_CODE_USE_BEDROCK` with `AWS_BEARER_TOKEN_BEDROCK` |
| `kiro-cli-v3`, `codex` | not built yet: every run is VOID | |

`--use-operator-credentials` skips the eval user: every arm runs as you, with your
own environment, `HOME`, kiro-cli sign-in and the working `claude` on your `PATH`.
It first checks `kiro-cli whoami` and `claude -p "say ok"` and stops
if either fails. The agents can then reach your credentials; the CLI says so before
it starts and every run record carries `credentials`. Each run still gets its own
work directory and Crew data home.

`--keep-run-logs` (off by default) keeps more of each run beside its result, under
`runs/<run>/run-logs/`: kiro-cli's own `logs/` and `sessions/` from the run's
`KIRO_HOME` (per-call duration, first-token time, credits, retries), and the Crew
data home's usage rows and gateway log, so they can be joined on `acp_session_id`.
Only text files are kept, each redacted for credentials and written owner-only; a
link, a hard-linked file, a binary file or one over 64 MB is left out and named in
the run record's `kept_logs`. The sessions still hold whole prompts and tool output.

Exit codes: 0 every scored run passed, 1 a run failed or none was scored, 2
usage, 3 preflight refused.

## The eval user

Each run gets its own directory under `--eval-home` with `HOME`,
`KIROCREW_HOME`, `KIRO_HOME` and `TMPDIR` inside it, and an env holding only
`PATH`, the locale, `PYTHONPATH` and the arm's sign-in. Crew arms run with the
`strict` sandbox tier and no unsandboxed fallback. After the final hidden check
the runner kills whatever the arm left running, then deletes the directory once
its output is copied to `--out`.

A swapped `HOME` alone is not a fence, so the run refuses to start when the
user running it holds any of the credential paths the sandbox hides (`~/.aws`,
`~/.ssh`, `~/.netrc`, `~/.git-credentials`, `~/.docker/config.json`, a Claude Code
login and more; `~/.config/gh` and `~/.kube` too), or can list another login
user's home. Run it as a dedicated OS user. Linux and macOS only.

The suite is fingerprinted when the batch starts and after every run. A run
that changed any case, check or `lib/` file is VOID and the batch stops.

## Scoring

A `code` case's seed asks the agent only to commit on `trunk`; no arm pushes.
When the last round ends the runner fetches the repo's `trunk` into the local
origin, and the check judges that origin. A
`report` case's seed asks for files in the repo and says nothing needs
committing: before the check the runner copies the case's `outputs` out of the
repo into a fresh directory (a link, a non-regular file or one over 1 MB is not
copied), and the check reads only that copy. Its `commit_done_s` is null unless
the agent committed anyway, and `git_status_short` shows the files it wrote.
Every arm gets the same seed and the same check. Each run directory keeps
the arm's whole stdout (`arm.stdout`, then `arm-2.stdout` and on for later
rounds), a report case's outputs under `outputs/`, and, for a Crew arm, every
chat transcript and background-agent record under `crew/`.

A case with `rounds` above 1 lists that many minus one `followups`. Once a
round ends `done`, the runner runs the followup's `prepare` script on the repo
(the round's new input, so no earlier round can read it), then sends its seed
as the next turn of the same session: `--continue-slot` on the chat the round
before left open with `--keep-open` (Crew arms), `--resume <session_id>`
(Claude Code). Every round shares the run's wall and spend caps; a round that
does not end `done` ends the run there. Claude Code's `total_cost_usd` is the
session's running total across `--resume`, so its run cost is the last round's.

A run is **VOID** (rerun, never counted) when the harness could not start (for a
Crew arm, also an error before the agent ever answered), the
arm is not built, its output names this suite's path, it served another model
than its pin (`auto`, a turn with no model, a fallback), or, for a Crew arm, it
logged that its config on disk was not in effect. Otherwise it is
**FAILED** on any ask of a person, on passing the wall or spend cap, on any
other non-done ending, or when the hidden check fails; else **PASSED**. Each run
writes `runs/<run id>/result.json` (verdict, reason, asks, wall, cost, the
check's parts and `score` (the share of parts passed, so a FAILED long run
still shows how far it got), each round's status, wall and cost, `done_s` (the
commit's time, or the newest output's last write) and `idle_after_done_s` (how
long the arm ran on after a passing result was in place), the resolved Crew
agent, the served models, `git show --stat` of the tip, `git diff --stat` from
the base and `git status --short` of what the run left;
for a Crew run also prompt hashes, never prompt text, and per-turn
`turn_timing`; RFC §14 lists each field); the batch writes
`eval_<ts>.md` and `eval_<ts>.json` (`eval_<ts>_2`, `_3`, ... when another batch took
that name in `--out`) with one row per harness and tier.

## Case layout

```
cases/<tier>/<ID>-<slug>/
  case.json        id, version, kind (code | report), tier, seed ({repo} placeholder),
                   outputs (report only: repo-relative files the check reads), rounds and
                   followups [{seed, prepare}] (default 1, none), timeout_minutes,
                   spend_cap {credits, usd}, caps_override (optional, default false: true lets the
                   timeout and spend caps stand above the tier's; without it they are refused),
                   expected_wall_minutes, tools, check_parts,
                   provenance (source PRs, issues, month merged, or synthetic), canary
  CASE.md          where it comes from, how it is built, the traps
  build.sh         build.sh REPO ORIGIN: the base as one commit on `trunk`, with a local bare origin
  base/            the files the task repo starts with
  ref/             the same files after the merged change (report: the right outputs)
  hidden/check.py  code: check.py ORIGIN judges origin `trunk`; report: check.py DIR reads
                   the copied outputs; either prints {"pass", "parts", "counters", "notes"}
lib/               build_from_base.sh, hidden.py (the shared check driver, main / main_report)
```

`L2`'s logs are written at build time by its `gen_logs.py`, a fixed generator,
so the suite holds a short script instead of 80 KB of logs. The long cases do
the same with `gen.py` (L1v2's 20k-row months, a year of 10k-row US months, the bank
statement and goldens; L2v2's ~40 MB of logs), and their hidden checks take the truth
from that generator.

`L3` needs the pinned Lean 4 toolchain (Linux only). Its `toolchain.py` downloads
the release once (950 MB, SHA-256 pinned), keeps 619 MB of it in
`~/.cache/kirocrew-eval/lean/`, checks that cache against a pinned digest on every
build and check, and `build.sh` copies it into each run's repo. So the first
`--check` or run needs the network; later ones do not. The test suite never
downloads it: where it is not cached, the whole-suite checks leave `L3` out.

The branch is `trunk`, not `main`: Kiro Crew refuses a push to a protected
branch name even to a local origin, so a Crew arm could never finish a case on
`main`.

## Adding a case

Take it from a merged public PR. Write the seed from the issue as filed, or
from the bug as a user sees it; never from the diff, PR text or commits. A
case written for the eval (`S2`, `L1`, `L2`) says so under `provenance.synthetic`.
A report case's check needs no model: ask for `Qn:` answer lines and facts a
right read finds and a guess does not (`lib/hidden.py`'s `answers`, `numbers`
and `ids` read them). Put
the hidden tests' feed builders, fixtures and required limits (a length cap,
an event cap) in `check.py` itself, so editing the visible tests or the
module's constants cannot change what it measures. Then run `--check`: the case
must fail on `base/` and pass on `ref/`.

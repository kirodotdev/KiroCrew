# The denial-differential gate

`Denial Differential` (`.github/workflows/denial-differential.yml`) fails a PR
that makes a deny rule refuse an operation the product depends on.

## Why it exists

A security fix is almost always a rule made stricter, and "stricter" has no upper
bound a reviewer can see. The author reads the pattern and the attack it now
catches. Nobody reads the set of ordinary commands that pattern *also* newly
matches — a read-only `gh` query, a feature-branch push, a chat start, an
installed cron. So the failure mode of a security fix is not a missed
vulnerability: it is a gate that quietly starts refusing legitimate work, and the
symptom surfaces days later as an agent that stopped working, reporting a pattern
instead of a cause.

That question is a bad fit for a model review, which would have to simulate a
17,000-line matcher over a corpus of commands nobody wrote down. It is a good fit
for a deterministic before/after classification.

## How it answers

`scripts/deny_diff.py` takes a base ref, a head ref, and a corpus of golden
paths. For each `shell` row whose platform matches the runner, it classifies the
command **twice** — once with the deny composite as it exists at the base ref,
once as it exists at the head ref — and diffs the two verdicts:

| Base | Head | Verdict |
|---|---|---|
| allowed | refused | **regression** — fails the job |
| refused | allowed | loosening — reported, informational |
| same | same | unchanged — counted only |

A loosening does not fail, because loosening is what a revert or a
false-positive fix looks like.

In CI the base ref is the head's **fork point**: the merge-base of the head and
the base branch as the job's checkout fetched it. The pull request's `base.sha`
can sit before or after that commit, and every base commit in between would read
as this pull request's change. The corpus is read at that branch's tip instead:
each row's verdict still compares only the fork point and the head, so reading
the tip's rows charges no base commit to this pull request, and the tip holds
every row the base has added. Both scope lanes' adjudication legs classify at the same fork point, and
all three lanes fall back to `base.sha` when the checkout has no such branch. A
branch that still carries commits the base has since squash-merged is charged
with them until it is rebased.

### "Refused" means the whole composite, not just the rule catalog

A shell command at `hooks.on_tool_call` is refused by three checks, and this gate
runs all three in the same order, reporting which one decided:

| Tier | Check | Lives in |
|---|---|---|
| `sensitive-bash` | `is_sensitive_bash_command` — scan ceiling, IMDS reach, env-credential detector | `security/paths.py` |
| `exfil` | `audit_bash_exfiltration` — egress and reverse-shell shapes | `security/exfil_bash.py` |
| `deny-rules` | `is_denied` — the rule catalog and the argv-structural floors | `security/deny_gate.py` |

Measuring only the last one would be the specific way this gate could ship a
meaningless green: its trigger paths cover `paths.py` and `exfil_bash.py`, so a
tightening there would run it, come back empty, and leave the green badge
standing as evidence the question had been asked. The tier is reported because
"the bash scan refused it" and "a catalog rule matched it" need different fixes.

There is no path tier. The path fence (`sensitive_path_refusal`) reads a path,
and a shell command is command text: `hooks.on_tool_call` does not match paths
in shell command text, because the OS sandbox keeps the credential stores away
from the shell. Measuring the path fence here would refuse golden commands the
tool gate allows.

The list is **read, not restated**: the script measures the gate's own
`hooks.SHELL_DENY_TIERS` — the shell checks of its tier table, `hooks.GATE_TIERS`,
written out as a literal — which it reads with `ast.literal_eval` from the tree the
harness runs from, never from a tree it classifies. `test/test_gate_tiers.py` pins
that literal equal to the table's shell projection, pins that every per-target rule
but the path rule names its shell check, and reds on any added row, so a check
added to the gate is measured on the next run instead of silently escaping it.

Every check is called with its default enabled set, which fails closed to every
built-in rule enabled — the strictest posture an operator can be running, and the
only one that needs no config on the runner.

### A PR that ADDS a deny check

That is the gate's primary use case, and it needs one rule to work at all. The
table is the harness's (in this lane the change's own checkout, so head's), and the
script hands that one table to the child for both trees, so the base tree of a
check-adding PR lacks the `kiro_crew.security` attribute the new row names.
Treating that as an error would exit 2 on exactly the tightening the gate exists to
measure.

So a tier absent at **base** is skipped: a check that did not exist there refused
nothing there, which is the truth, and the new check's refusals at head then
surface as regressions — the answer the reviewer wanted. The report names the added
tiers, because a whole tier's worth of rows appearing at once otherwise looks like
the differential misfiring.

A tier absent at **head** is the opposite: coverage silently lost. That stays an
exit-2 error.

### Why the verdicts can be trusted

Both sides are the **real** code: each ref is materialized with `git archive`
into its own directory, and a child process classifies against it with
`PYTHONPATH` pointed there. Three properties keep that honest:

- **The parent never imports the product.** The composite is the thing under
  test, so importing it in the harness would pin the comparison to one side.
- **Each child proves which tree answered.** It re-reports the file
  `kiro_crew.security` resolved to and exits 2 when that sits outside the
  checkout it was given. Without the check, an installed copy of the package
  shadowing the path would serve *both* refs from one tree and every differential
  would come back empty — a false green with no symptom.
- **Each child is hermetic.** Every `KIROCREW_*` variable is stripped, and both
  the OS home (`HOME` / `USERPROFILE`) and `KIROCREW_HOME` are repointed at a
  throwaway directory. `KIRO_HOME` and the agent harnesses' declared credential
  home overrides are also stripped. The sensitive-path target set therefore
  never probes an inherited operator home, the verdict depends on the checkout
  alone, and the best-effort audit writes never reach a real security log.

Exit codes: `0` no regressions, `1` regressions, `2` corpus or ref error. A `2`
fails the job — a differential that could not run is not a pass.

### What a green does not cover

The gate calls the three `security.*` checks directly, so it measures the **rules**,
not the hooks gate's own composition of them. That composition lives in
`hooks.py` and `src/kiro_crew/hook_runtime/`: how the targets are built
(`hook_runtime/search_targets.py` builds the search target), the effective
denied set (`hook_runtime/denied_commands.py`), the context-derived enabled set, and
the tier bodies themselves (`hook_runtime/gate_tiers.py`, and
`hook_runtime/gate_spec_tiers.py` for the rows that read the agent spec).
A tightening implemented in `hooks.py` or `hook_runtime/` runs this gate — both
are in its trigger paths — and comes back empty, because none of the three
functions changed.

The tier pin narrows this but does not close it: it catches a check *added* to the
gate, not a behavioural change in how the gate assembles what it checks. Closing it
properly means driving commands through the gate's own target construction, which is
async and needs a session context — a larger change than this gate, and worth doing
separately if hooks-internal tightenings turn out to be a real source of false
denials. Until then: a green here means "no golden path is newly refused by the three
rule checks", and that is narrower than "no golden path is newly refused".

## The corpus

The corpus is `src/kiro_crew/builtin_skills/security-conductor/golden-paths.json`, the
security-conductor's committed golden-paths seed, whose rows each name an operation
that is legitimate **by decision** plus the reason it is:

```json
{ "kind": "shell", "surface": "gh-read",
  "command_or_flow": "gh pr view 9332 --json state,mergeStateStatus,statusCheckRollup",
  "platform": "any", "reason": "Read-only PR status query." }
```

That file is also what the security-conductor's `verify_fix.py` reads, so the
fixer's acceptance gate and this one judge a change against **one** corpus. Two
corpora could drift into disagreeing about what a golden path is.

`surface` groups rows for a reader and is ignored by the gate.

`kind` is `shell`, `test`, `flow` or `cron`; `platform` is `any`, `posix` or
`windows`. Only `shell` rows are classified here. A `test` row is a pytest
selector consumed by the security-conductor's `verify_fix.py`, while a flow and a
cron have no single command line to hand a matcher. The other three kinds are
reported as skipped rather than dropped. They stay in the file on purpose: the
corpus is a contract document as
well as a gate input, and one that listed only shell rows would read as "these are
all the golden paths", which is false. Reporting them as skipped is the honest form,
and it also means a corpus that is mostly unclassifiable says so instead of
reporting a confident zero. A row that spells its command under any other key is a malformed
corpus (exit 2), not a tolerated variant: silently classifying nothing is the
false green this gate exists to prevent.

### It is read from the base ref, not the head checkout

The corpus **is** the contract the change is judged against, so the change must
not be able to edit it. A head-owned corpus would let the same PR that tightens a
rule delete the row that rule breaks — removing it from *both* sides of the
differential and passing.

Two consequences worth knowing. A row **added** by the PR is not classified,
because the base corpus does not have it — the pinned corpus test (below) is what
covers a newly-added row, since it reads the head file. And when neither corpus
exists at the base ref (the gate or the corpus is being introduced) the head file
is used and the report says so: with no base contract there is no row a PR could
withdraw to escape one.

The reason a row belongs in the corpus is the reason a reviewer needs when the gate
goes red, so a row without one is not much use.

The corpus path stays a **named line** in the workflow rather than a lookup, which
is what made adopting the seed an explicit PR instead of an automatic preference
for whichever file exists. A gate that changed contracts the moment another file
appeared would hand coverage over with nobody's diff showing the handover, and rows
the old corpus carried could drop out silently. The script itself takes any corpus
path, so a future move is a one-line change plus the same obligation: show that the
new file covers the rows the old one carried.

## Why a three-platform matrix

The rules read argv **shape**, and argv shape differs per platform: Windows has
its own tokenizer and separators. A Linux-only gate would pass a tightening that
breaks every operator on another OS. That is the same class of defect the
[Cross-Platform Portability](ci-and-reviews.md) gate exists for and cannot see,
because that one reads added lines rather than behaviour.

Legs do not `fail-fast`: one platform's regression is not evidence about
another's, and a cancelled leg hides rows only that runner can produce.

## When it goes red

Read the job summary. Each listed row is an operation the corpus records as
legitimate that this change newly refuses, with the reason it is legitimate, the
tier that refused it, and the refusal text. There are exactly two answers.

**Narrow the rule.** The usual one: the tightening is catching more than it meant
to, and the row is the evidence of what.

**Withdraw the row, in its own pull request, first.** When the row should no
longer be a golden path, remove it from the corpus in a PR that changes no rule.
This gate is green on that PR — nothing is newly refused — and once it lands, this
PR's base no longer carries the row.

There is deliberately **no approval label**. Unlike the [Cross-Platform
Portability](ci-and-reviews.md) gate, whose finding is a line of code with nothing
to edit but the code, this gate's finding is a row in a file that is already
reviewable — so the base-owned corpus is itself the escape, and it is a better
one. A withdrawal in its own PR is reviewed on its own merits, with the removed
row and its stated reason as the whole diff, instead of riding along inside a
security change behind a label. It also leaves no waiver mechanism to keep honest:
a label that survives a push, or a scoping comment anyone can author, is a bypass
of the gate rather than a use of it.

## Its relationship to the pinned corpus test

`test/test_deny_diff.py` also pins every corpus row as allowed at `HEAD`, and
that test runs in the ordinary suite on Linux and Windows for every PR. The two
are complementary, and the differential earns its place on attribution: the
pinned test says "a corpus row is refused", the differential says "*this change*
newly refuses it". When `main` drifts into refusing a row, the pinned test goes
red on every subsequent PR and blames whichever one happens to be open, while the
differential reads base-red plus head-red as unchanged and stays green. It also
reports loosenings — how a false-positive fix demonstrates it fixed something. In
the other direction the pinned test covers what the differential deliberately
cannot: a row the PR *adds*, which the base-owned corpus does not contain.

## Running it locally

```
python3 scripts/deny_diff.py --base origin/main --head HEAD \
    --corpus src/kiro_crew/builtin_skills/security-conductor/golden-paths.json
```

Add `--json` for machine-readable rows, or `--platform posix|windows` to classify
another platform's rows than the host's. Stdlib only, no install required.

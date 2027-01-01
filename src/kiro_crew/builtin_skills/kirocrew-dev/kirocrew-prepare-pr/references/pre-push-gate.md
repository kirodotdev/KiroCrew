# The pre-push gate

`scripts/pre_push_gate.py` runs the CI checks your diff can fail and your machine can run,
prints every failure at once, and records a proof for the exact tree it checked. It is the
Kiro Crew profile's `gates[]`, and what `AGENTS.md` tells every contributor to run.

It is **advisory**. Nothing refuses a push because of it: no hook, no `require`
mode in `push_guard.py`, no CI job that fails when its line is missing. CI stays the
authority. A local run cannot reproduce CI on every machine (a tool that is not
installed, another operating system, no network), so a mandatory check would refuse
correct pushes and stall an unattended loop for a cause the author cannot fix there.

## Run it

```bash
gate="src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/pre_push_gate.py"
python3 $gate                        # after the commit: writes the proof
python3 $gate --working-tree         # before the commit: your edits too, no proof
python3 $gate --working-tree --only GATE   # one gate again, after a fix
python3 $gate --no-reuse                   # also the slow gates that passed on this same content
python3 $gate --skip GATE=CODE       # do not run one, say why
python3 $gate --list                 # every gate's command
python3 $gate --verify               # is there a proof for HEAD's tree?
```

- **Run the checkout's copy, not the installed skill's.** The list of checks belongs to the
  commit it checks, and an installed copy can be weeks older.
- **`python3` is the Python with the development tools**, on Windows
  `.venv\Scripts\python.exe` or whatever your environment has. With another one the
  linters and tests are missing, and the gates that need them are `CANNOT RUN` (exit 51).
- **In a tool with a time limit, start it in the background**, send the output to a file and
  read the exit code. One gate is stopped after 30 minutes.
- **Before or after the commit costs one run, not two.** A gate that passed is not repeated
  on the same content, so a run after the commit only adds the checks that read commits.

**Fix everything it prints, then run it again.** One fix per run is the loop it is there to
end. `--only` does not run a gate that reads commits before the commit exists (it says so and
exits 51): amend first, then `--only GATE` without `--working-tree`. A failed gate prints
the tests it names and its last lines; the whole output is in
`<git-dir>/prepare-pr-gate-logs/<gate>.log`.

**What it costs.** On a 32-core machine: under 2 minutes for the checks of a backend
change with a warm mypy cache, and up to 5 more for the related tests, which have a
budget of 20 CPU minutes (`references/gate-floor.md`, *A test gate runs the RELATED
set*). A first mypy run in a new worktree takes about 5 to 8 minutes; the gate copies the
cache of the newest sibling worktree when there is one. `--jobs N` changes how many
processors the checks may keep busy.

## What runs, and beside what

The gates are in `scripts/gate_map.json`: one entry per CI step it mirrors, with the CI
file and the text of the step. A fast gate runs on every diff. A path filter that misses
one input of a checker gives a false green proof, and three such misses (config files, a
diff with no merge base, a fixtures directory) showed that guessing the inputs does not
hold. Only a gate that took more than about 10 s when measured has a `slow` note and a
`paths` filter, and so has one that needs the website install. That filter is the
checker's real inputs: the directories and files it opens, its tool config
(`pyproject.toml`, `setup.cfg`), its baseline file and its own script. A test reads those
back from the script with `ast` and fails when the script names a path the filter does not
match. Measure a new gate; if it is fast, leave `paths` out.

`scripts/_gate_runs.py` starts a gate when it fits, so the machine stays usable:

| Field | What it says |
|---|---|
| `mem_mb`, `threads` | the memory and the processors it needs. The gates together stay within 80% of the free memory and half of the processors (2 to 8). A gate that does not fit even alone is skipped as `low-memory`. Where the free memory cannot be read, the runner plans with 6,000 MB: use `--jobs 2` on a small machine. A tool that starts workers is told `threads`: with `{threads}` in its `cmd`, or by the variables in `_WORKER_CAPS` (pytest, black, vitest) |
| `needs` | a gate that must pass first. When that one fails, this one is `BLOCKED`, since it would only repeat the failure |
| `alone` | it starts when everything else has ended (the related tests, which start their own workers: `--jobs N` caps those too), except a `background` gate |
| `background` | a long gate that takes one processor and writes only its own cache (mypy), so the related tests start beside it when 10 GB more than it needs are free. With less they would get one worker and take longer |
| `files` | run on the changed files only, unless a file in its `whole` list changed. flake8 takes 20 CPU minutes on the whole tree and a second on a few files |
| `seed` | a cache copied from a sibling worktree when this one has none |
| `module` | the Python package it runs. Missing means `CANNOT RUN`, not a skip: the usual cause is the wrong Python, which has none of the tools |
| `pinned` | the tool must be the version `pyproject.toml` pins. A newer or older one finds other things than CI does, so the gate is `CANNOT RUN` and names the install command |
| `probe` | a command that shows the tool can start, for a tool that `uv` downloads: with no network `uv` exits with the same code as a finding |
| `os`, `arch` | the systems and processors it runs on; elsewhere it is skipped as `unsupported-os` |
| `base_env`, `reads_base` | it compares with the merge base: through the variable CI sets, or by finding the base itself. With no merge base it is `CANNOT RUN` |
| `finding_rc` | the one exit code that is a finding. Any other means that the tool itself failed |
| `committed` | it reads commits, so `--working-tree` leaves it for the run after the commit |
| `own_index` | it adds a git worktree for its baseline, which writes the index it is given; it gets its own index and its own temporary folder, and no worktree is left when it is stopped |
| `shows` | a pattern: the lines of a passing gate that the runner prints, because they say what it did not check |
| `own_reuse` | it decides itself what a second run on the same content repeats (the related tests, whose set also depends on the budget and on `node_modules`); the runner keeps no pass of it and hands `--no-reuse` on |
| `online` | it reads its rules from the network on every run. They can change while the content does not, so no pass of it is kept |
| `timeout_s` | how long it may take, when 30 minutes are not enough: the related tests follow the budget you give them, and each test in them has its own limit |
| `partial` | what it leaves to CI. Its pass does not predict that CI step's |

In a `--working-tree` run the gates see new files as if they were added: they get a copy
of the index (`GIT_INDEX_FILE`), and your own index is never touched. Without that, a scan
that lists files with git passes a new file here and fails it in CI.

The runner reads every path from git with `-z` and as bytes, so a name with a space, a newline or non-ASCII characters matches the filters, and a git command that fails stops the run (exit 2) instead of reading as an empty answer. The answers do not depend on the user's git config or on the directory the runner starts in, and they do not rest on a list of keys. Every git call runs `git -C <toplevel>`, so `diff.relative` cannot strip a subdirectory from the paths. The changed paths come from `diff-tree` (plumbing, which reads no display config) and the dirty check from `status --porcelain=v1 -z` (a fixed format). The `-c` overrides on the command line cover the keys that still reach those commands, and the variables that retarget git (`GIT_DIR`, `GIT_INDEX_FILE` and the like, which a pre-push hook sets) are dropped. A test sets the `diff.*`, `status.*` and `core.*` keys that can change the output to their most hostile values and runs the runner from a subdirectory. `core.autocrlf` is left as the user set it, and `.git/info/exclude` cannot be overridden. A gate with `base_env` receives the merge base, as CI does. The
`ci_only` entries are checks the runner leaves to CI, each with its reason (needs
the network, reads a full test run, takes a browser and 9 minutes).
`test/test_gate_map_covers_ci.py` pins the map to the workflows.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | every gate that ran passed. A proof is written for a committed tree (or `--verify` found one); `--working-tree` and `--only` write none |
| 50 | a gate failed; no proof is written |
| 51 | this Python is older than the `python` of the map (an older one cannot parse the code), or a gate could not run and no skip covers it (a Python tool that is missing or of another version included), a gate named with `--only` was skipped, or the working tree has uncommitted changes without `--working-tree`, or HEAD or the tree changed during the run; no proof is written |
| 52 | `--verify` found no proof for this tree |
| 2 | not a git repository, a bad `--skip`, or an unreadable map |

`diff_signals.py --check-body` returns **25** only when a `Gate proof:` line is in the
body and the recorded proof contradicts it, or no proof backs it. A body with no line
never returns 25.

## Skips carry a code

| Code | Written by |
|---|---|
| `tool-missing:<tool>` | the runner, when a gate's tool or Python module is not installed |
| `unsupported-os` | the runner, when a gate does not run on this system |
| `low-memory` | the runner, when a gate needs more memory than is free |
| `no-network` | you, with `--skip` |
| `red-on-base:<sha>` | you: the gate is already red on the base commit. For the related tests: each test that failed here also fails on the base, run by its node id |
| `other:<30 or more characters>` | you: say what stops the gate here |

A skipped gate is listed in the proof and in the `Gate proof:` line, so a reader sees
it. Failing a gate cannot be skipped away: `--skip` means the gate does not run.

## The proof and its line

Commit first: the gates check the working tree and a proof names a committed tree, so the runner refuses to write one while `git status --porcelain` is not empty. Without a merge base with `origin/<base>` it runs every gate, not only those the diff touches.

The proof is `<git-dir>/prepare-pr-gate-proof.json`: `version`, `tree` (HEAD's tree),
`base`, `ran`, `skipped`. It is written only when nothing failed and every gate that did
not run has a code. Any change to the tree, a rebase or an amend included, leaves the
old proof naming a tree that is no longer HEAD's, so it stops counting. Run the tool
again.

The runner prints the line for the PR body, in `## Tests`:

```
Gate proof: tree 3fa91c0d2b7e; ran 38; skipped cfn-lint=tool-missing:uv
```

## Changing the map

Measure it first: wall time, memory at the peak and processors, which become `slow`,
`mem_mb` and `threads`. Add a gate when CI adds a check the runner can run on any checkout; add a `ci_only`
entry, with a reason, when it cannot. The pin test fails for a check CI runs that the
map neither runs nor lists, and for a gate whose CI text is gone.

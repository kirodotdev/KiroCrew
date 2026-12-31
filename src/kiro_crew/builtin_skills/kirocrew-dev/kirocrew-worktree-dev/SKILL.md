---
name: kirocrew-worktree-dev
description: "HARD RULE for developing the Kiro Crew source repo ITSELF (not users' projects): develop, build and verify in a git worktree, never against the live gateway. Covers env setup, main-clone sync, build/dist ordering, flags, previews, cleanup, publish authorization; kirocrew-prepare-pr owns PRs."
triggers: kirocrew worktree, kirocrew main clone sync, kirocrew build gate, kirocrew dev, kirocrew source, contribute to kirocrew, kirocrew repo
---

# Kiro Crew worktree development

This skill applies ONLY to the Kiro Crew source repository or a worktree of it.
One feature uses one dedicated worktree containing
both `src/kiro_crew/` and `website/`, including backend-only changes.
Never edit the live checkout or start/stop the live gateway from a feature session.

## Worktree and environment

```bash
# From the main clone; skip creation when already in the assigned worktree.
git fetch origin main
git worktree add --no-track ../kirocrew-wt-<name> -b feat/<name> origin/main
# A pod worktree never goes under $KIROCREW_SCRATCH: pod_up can't see it.
cd ../kirocrew-wt-<name>
python3 -m venv .venv
.venv/bin/pip install -e ".[voice]" --group dev
cd website && npm ci && cd ..
git worktree list
```

To bring the main clone itself current (the first path `git worktree list`
prints), fast-forward it and nothing else:

```bash
git -C <main clone> symbolic-ref --short HEAD   # must print main
git -C <main clone> fetch origin main
git -C <main clone> merge --ff-only --no-autostash --no-overwrite-ignore origin/main
```
It refuses, changing nothing, when local `main` has diverged or a local change
would be overwritten; then stop and report, because that state belongs to whoever
left it. Before any rebase, checkout, switch, merge, pull or reset in a clone,
run `python3 <this skill>/scripts/live_checkout_guard.py <clone>`. Exit 30 (or 2):
a running gateway runs from it, so make a worktree; the operator's dashboard
Update syncs that clone. Never overlay a whole tree with `git checkout <ref> -- .`
or `git restore --source <ref> .`: neither moves HEAD, both overwrite local edits
without asking, and the checkout form keeps every file upstream deleted. Never
`git stash`: every worktree shares one stash list, so a pop can apply another
session's work.

Working from several worktrees? A `uv` venv shares one copy-on-write cache;
see [references/uv-venv.md](references/uv-venv.md).

`dev` is a PEP 735 dependency group, not an extra. `--group` needs pip >= 25.1;
if unsupported, upgrade the worktree's pip with `.venv/bin/pip install -U pip`.
On Windows use `.venv\Scripts\` in place of `.venv/bin/`.

Making a worktree live swaps code behind the same URL and REAL data home,
including DB and sessions. Only one can be live at a time. This is not preview
isolation: get explicit authorization for a live cutover or migration, and return
to the clean baseline afterwards. The default home is `~/.kiro/crew`;
`KIROCREW_HOME` overrides it. A legacy `~/.kirocrew` does not auto-migrate.

## Verification

Read `.github/workflows/ci.yml` AND `.github/workflows/fast-gate.yml` for the
canonical blocking gates; CI wins over prose. Never weaken or skip a check to
make it green. For test authoring, flakes, isolation or suite speed, load
`writing-tests` and the owning section of
`docs/system-specs/common/testing-conventions.md` before fixing the test.

During iteration, run `python3 scripts/local-gate.py` from the worktree. It
runs the tests RELATED to the diff on both surfaces with a bounded worker count
and never escalates to a full suite -- meta, mixed and large diffs all get a
related set; an unreadable diff exits 2 and runs nothing. The full suite is CI's
job; `--full` exists for a human who asks. `--dry-run` prints the plan,
`--base REF` selects a base. Never run a bare `npx vitest run` or `npm run test`: each is
a full suite.

When the change is ready, run every CI check the diff can fail and this machine can run.
The related tests are among them, so `local-gate.py` is not needed on that tree. Do not run
it here when you go on to `kirocrew-prepare-pr`: that skill rebases first and then runs it.
Otherwise fetch, rebase and run:

```bash
python3 src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/pre_push_gate.py --working-tree
```

Before publication, MUST load
[kirocrew-prepare-pr](../kirocrew-prepare-pr/SKILL.md) and run its complete resolved `gates[]`
floor from the base-ref profile. That skill alone owns PR preparation, local
reviewers, history, dispositions and push-to-green steps.

- Rebuild and stage frontend dist BEFORE backend tests that read static assets.
- A bare `python -m pytest` is the full suite: never run it unless a human asks. It uses
  `setup.cfg`'s `-n auto --dist loadgroup` and `--max-worker-restart=2`. Keep
  grouping for `xdist_group` serialization. The root conftest budgets workers by
  free memory and concurrent runs; explicit `-n <N>` only shares slots. Check host
  headroom before a full suite. The gate scripts pass their own bounded `-n`.
  A scoped subagent may use serial targeted tests; the parent owns aggregate gates.
- Coverage is off by default (`setup.cfg` addopts carries no `--cov`), so no
  `--override-ini` is needed to skip it. An override REPLACES the whole addopts
  list; if you must use one for a multi-test run, keep `--ignore=build/private
  -p no:platformdirs -n auto --dist loadgroup --max-worker-restart=2
  --timeout=120`. Never a bare
  `--override-ini=addopts=` for the multi-test gate.
- Capture logs under `$KIROCREW_SCRATCH`; check the command's exit code, not a
  pipe's last command. A green `tail` does not mean a green test.
- Reproduce a failure on a clean `origin/main` worktree before calling it
  pre-existing or flaky. A branch-only failure is yours. Never fix a flake with
  a retry, longer sleep, relaxed assertion or skip; use `writing-tests`.
- To rank suspected flakes, start from the flake ledger: the open issues titled
  `Flaky: <test name> ...`, labelled `area: tests`
  (`gh issue list --state open --search "flaky in:title"`), where a red confirmed as a
  flake is recorded before any rerun (`kirocrew-prepare-pr`, *Before you rerun a red
  test*). For a test not on it, mine CI rather than guessing from a local pass:

  ```bash
  gh run list --workflow=ci.yml --limit 250 --json databaseId,conclusion \
    --jq '.[]|select(.conclusion=="failure")|.databaseId' > "$KIROCREW_SCRATCH/ci-ids"
  ```

  Read candidate runs with `gh run view <id> --log-failed`, rank recurring test
  names, then compare each against main. A ratchet failing on feature branches
  may be a true positive. Check Windows timing/process causes as well as Linux.
- Match mypy's version to the dev-group pin in `pyproject.toml`; install the same
  `.[voice,voice-codex]` plus `--group dev` dependencies as CI. A venv with `faiss-cpu`
  makes imports typed where CI sees `Any`, so it is not a CI mirror.

A reusable mypy-only environment can be provisioned from the repo root:

```bash
python3 -m venv ~/.kiro/crew/venvs/mypy-ci
~/.kiro/crew/venvs/mypy-ci/bin/pip install -e ".[voice,voice-codex]" --group dev
# Never add faiss. Run from the worktree, which supplies mypy's config.
~/.kiro/crew/venvs/mypy-ci/bin/mypy src/kiro_crew/
```

## The served frontend is built dist

The gateway serves `src/kiro_crew/static/dist/`, not source TSX or a Vite server.
After creating a worktree or changing frontend code, build and stage:

```bash
cd website && npm ci && npm run build && cd ..
PYTHONPATH=src python -m kiro_crew.frontend stage .
```

Every Vite build publishes into `website/dist` atomically
(`website/scripts/publish-dist.mjs`). The stager points `static/dist` at it (the
dev link), or for an edition at a fresh private copy, and a running gateway
follows either on its next request. Never `rm -rf` + `cp -R` `static/dist`:
that deletes the tree a running gateway serves. `make build` builds, installs
and stages. Dist is gitignored and does not transfer with a fetch or new
worktree. To inspect a minified bundle, search surviving route,
API or label strings, not React component names.

## Flags and isolated preview

Read [references/isolated-preview.md](references/isolated-preview.md) before you set
a flag, preview a change or run a pod, or when debugging a change that does not show.
Flags go in the running instance's
`$KIROCREW_HOME/config.json`, not in code. Never use the live gateway as a preview.
A preview does not exercise `mcp-core`, `mcp-cron` or `mcp-computer` changes: do not
bypass that with `KIRO_HOME`, and changing the real spec needs explicit user
authorization and restoration afterwards.

## Review repair and publication authorization

For Kiro Crew PR CI AI comments, MUST load
[kirocrew-prepare-pr: Review repair routing](../kirocrew-prepare-pr/SKILL.md#review-repair-routing)
BEFORE any repair. Follow that canonical model-pinned delegation procedure;
parent self-fixing is not a substitute. This pointer does not change the profile's
read-only local-review gate.

Committing, pushing and opening a PR each require explicit user authorization.
Permission to commit is not permission to push, and green gates grant neither.
A fix-and-push monitoring scope must be explicit; absent it, confirm each push.
Never push to a protected base branch. For authorized publication, follow
kirocrew-prepare-pr's SHA-pinned force-with-lease protocol and `single_commit` handling,
and AGENTS.md's one-logical-change-per-commit rule; never use an implicit lease or
interactive git. No direct merge: hand back review-ready work, or let kirocrew-prepare-pr's
Phase 4 arm auto-merge as its Mode table decides. Any hold turns that off,
including "don't merge", "review only", or a conductor's or work brief's hold.
Auto-merge still waits for the required approval and every check.

## Cleanup and comments

Keep scratch, PR bodies, logs and QA media under `$KIROCREW_SCRATCH`, not the
worktree. Capture scripts' gitignored `temp-screenshots/` is also permitted;
evidence is uploaded as attachments, never committed — with write access, which
this agent has. (A fork contributor, whose `--attach` upload GitHub refuses, may
instead `git add -f` the media there; see kirocrew-prepare-pr's *Screenshots*.) A directory
that must survive your own processes so a later run can advance it is not scratch
and not `/tmp`: report that you need one instead of choosing a path. Before
ending:

```bash
git status --porcelain
git diff -- <regenerated-file>
```

Inspect every change. Restore/remove only residue YOU produced, not user changes
or another agent's work. Discarding uncommitted content is unrecoverable: ask if
ownership is unclear. Leave requested uncommitted implementation intact and report
it; cleanup is not permission to commit or discard it. A merged worktree must be
clean, including untracked files, before Dev Fleet's `Prune merged` can reap it.
After merge and cleanup: `git worktree remove ../kirocrew-wt-<name>`.
Add a genuinely needed ignored scratch pattern to `.gitignore` only within scope.

Comments and docstrings state current behavior and the non-obvious why: invariants,
edge cases, units and security constraints. No task log, PR/CR numbers, review-round
markers, incident dates, milestone tags, SHAs or historical narration. Do not
paraphrase adjacent code. Leave `_vendor/` and semantic pragmas (`type: ignore`,
`noqa`, `pragma`, TypeScript/eslint directives) untouched.

# Writing, checking and publishing the PR body

Moved verbatim from the kirocrew-prepare-pr `SKILL.md` core (Phase 1 step 5, Phase 3 step 2).

## Phase 1 step 5: reconcile code and description

5. **Reconcile code and description.** Run `python3 $SKILL_DIR/scripts/diff_signals.py` and `git diff refs/remotes/origin/<base>...HEAD`. **First read *Writing register: Age 5* below** — the body says what changed and why; the diff is the evidence, and the body never restates it. Make the body **complete** (covers every flagged `!` signal), **accurate** (no claim the diff does not support: run *Check the text against the diff* in `references/pr-body-rules.md`), **current** (real-machine After, screenshot captions and RFC `status:` per *Evidence names this head* there), and shaped to the PR description contract. **Scaffold it from the template:** `cat "$(git rev-parse --show-toplevel)/.github/PULL_REQUEST_TEMPLATE.md"`, fill every section, never from memory; drop the CLA placeholder. A `fix`/`revert` PR fills `## Pattern harvest`; a `fix:` PR runs `prove.py` and pastes the `Proof:` line it prints under `## Tests`; a diff that takes something away lists one `Reader:` line per reader — PR Hygiene checks both; `--check-body` checks only the `Proof:` line. **A tightening diff makes `## Backwards compatibility` a `Breaking:` line with a writer sweep re-run on fresh `origin/<base>` before the final push.** Write the body to `$(git rev-parse --absolute-git-dir)/prepare-pr-body.md` — the one file the check reads, never committed — then run `python3 $SKILL_DIR/scripts/diff_signals.py --check-body`: **20** names a changed area the body never mentions — name it or drop it from the diff, never pad the prose to hide it. **21** means `What changed` has too many words or table rows — cut the recital, not the facts. **22**: add the template sections it names. **24**: fix or re-run `prove.py` for the `Proof:` line it prints. **27**: the `## Real-machine verification` section is missing, empty or a "Not run" note — run the loop in testing-conventions (Real-machine verification) and record `Machine:`/`Before (...):`/`After (...):`/`Cleanup:`, or write `N/A -- <why>`; no machine to run it on is a question for the user, not a "Not run" line. **28**: PR Hygiene's adopted-app check fails; do what its message says: land the change in the app repository first and add the `App repo:` line, add the `Wheel-copy base:` line a pin row change needs, or drop files added to a deleted wheel copy. If the diff itself is wrong, fix it and amend by name: `push_guard.py --amend -- <path>...`.

   **Cold reader.** Once `--check-body` exits 0, hand ONLY the `What changed` text to one tool-less subagent (`spawn_run`, agent `kirocrew-lite`) and ask: *"In two sentences, what does this PR change for a user, and why?"* No answer, or one that leads with a mechanism the section does not, means rewrite and re-check. One round, nothing recorded.

## Phase 3 step 2: create or update the PR

2. **Create/update the PR** from Phase 1 step 5's body. Run `diff_signals.py --check-body` on the finished file **before** `gh` reads it. `<body>` below is the checked file, `$(git rev-parse --absolute-git-dir)/prepare-pr-body.md` — never a second copy. New → `gh pr create --base <base> --head <branch> --title "$(git log -1 --no-show-signature --format=%s)" --body-file <body>` (with `single_commit`; otherwise one title for the whole PR, written as `"<CC title>"`), plus one `--attach <path>` per evidence file (see *Screenshots*). Existing → **regenerate the whole body from the current diff**, then `gh pr edit --body-file <body>` — **BEFORE step 1's push**, and **only when it differs from the published body**. Read that back byte-exact with `gh pr view <n> --json body --template '{{.body}}'`, never `--jq .body`. Why both conditions, and which lanes each one is about: `references/rationale.md`. If `gh` fails (a GraphQL error or rate limit), use the REST fallback in `references/ci.md`. Verify the body landed.

## The title

When the profile sets `single_commit` (Kiro Crew does), the PR title is the commit's
subject, word for word: the commit-subject gate checked that text, and PR Hygiene
checks the title the same way. With `single_commit`, on an open PR, read the title
(`gh pr view <n> --json title`) before every push and run
`gh pr edit <n> --title "$(git log -1 --no-show-signature --format=%s)"` when it
differs, whether or not the body changed. Pass the subject from git, never retyped: a
backtick in it would run as a command. Without `single_commit`, keep one title for the
whole PR.

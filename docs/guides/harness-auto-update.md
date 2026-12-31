# Harness auto update

When a harness pin falls behind its releases, one upgrade pull request for it opens with
nobody starting it. This page is the brief of the agent that does the upgrade, and the
text of the weekly job that starts that agent.

It covers the rows in `AUTO` in `.github/scripts/kas_node_watch.py`: the harnesses whose
recordings are taken again with no sign-in. Where a recording turns out to need one,
that upgrade stops as a draft and says which. The other rows of that script are still
watched and still moved by a person.

## The parts

| Part | Runs | Does |
|---|---|---|
| Harness Smoke Weekly, `.github/workflows/harness-smoke-weekly.yml` | Mondays 12:00 UTC, on GitHub | Runs the probe's smoke checks (turn, tool call, permission denied, cancel, close then resume, close) at the pins and at latest (the release the KAS Node Watch row below would move each pin to: the highest one 7 days old or more), against the loopback stub model. A harness red at latest only gets one issue under its `harness-watch-<id>` label, updated each week and closed once latest passes. Changes no code. |
| KAS Node Watch, `.github/workflows/kas-node-watch.yml` | Mondays 15:00 UTC, on GitHub | Files one issue per harness whose pin is behind a release 7 days old; leaves the smoke's issues under the same label alone. Changes no code. |
| The weekly job | Mondays 16:00 UTC, on a maintainer's Kiro Crew | Lists the harnesses due an upgrade and starts one chat for each. |
| The upgrade chat | Once per harness due | Moves every file a bump moves, opens the pull request and arms auto-merge. |

The pull request is opened under the maintainer's GitHub account, because this
repository does not let a workflow open one, and because the recordings can only be
taken again by an agent. It lands like any other: every required check and the required
review still apply, and nothing here may skip them.

A harness has one upgrade pull request at a time, from the branch
`chore/auto-update-<harness>`. Dependabot opens no version pull request for
`test/real_adapters` and `packaging/acp-adapters` (`open-pull-requests-limit: 0` in
`.github/dependabot.yml`), so it does not open a second one; its security updates still
arrive.

## The weekly job

Add it once, on the Kiro Crew that should do the work. A maintainer adds the job; until
one does, nothing opens an upgrade and the watch's issue is the only signal. An idle
week costs one short turn; each harness due costs one upgrade chat.

```bash
kirocrew cron add "harness-auto-update" "<the message below>" --cron "0 16 * * 1" --timezone UTC
```

The message:

> In the Kiro Crew source clone, run `git fetch origin main`. Read
> `docs/guides/harness-auto-update.md` as `origin/main` has it and do its section "What
> the weekly run does". Answer with one line per harness: started, held, or nothing due.

## What the weekly run does

1. Make a throwaway worktree of `origin/main` and, inside it, read the watch's open
   issues and the branches of the open pull requests:

   ```bash
   gh api --paginate "repos/kirodotdev/KiroCrew/issues?state=open&creator=github-actions%5Bbot%5D&per_page=100" \
     --jq '.[] | select(.pull_request == null) | {number, title, state, login: .user.login} | tojson' > issues.jsonl \
   && gh api --paginate "repos/kirodotdev/KiroCrew/pulls?state=open&per_page=100" \
     --jq '.[] | select(.head.repo.full_name == "kirodotdev/KiroCrew") | .head.ref' > heads.txt \
   && python3 .github/scripts/kas_node_watch.py --bumps --issues issues.jsonl --heads heads.txt
   ```

   The `&&` matters: a read that fails leaves an empty or short file, and a short list
   of open pull requests would start a second upgrade for a harness that has one. If the
   command fails, stop. Only this repository's own branches count, so a fork's pull
   request cannot hold a harness.
2. Each line printed is one harness due: its name, its watch issue and its branch. No
   line means nothing is due. A harness is due while the watch's issue for today's pins
   is open and no pull request is open from its branch.
3. For each line, look for the branch: `git ls-remote --heads origin <branch>`. If it is
   there, an earlier try left it with no pull request: start nothing, and answer "held:
   `<branch>` is on origin with no pull request; finish it or delete it". Otherwise
   start one new chat and send it: "Upgrade the `<harness>` harness as
   `docs/guides/harness-auto-update.md` on `origin/main` says. Watch issue `#<issue>`,
   branch `<branch>`."
4. Remove the throwaway worktree.

## The upgrade, step by step

1. **Worktree.** Make a fresh worktree of `origin/main` on the branch, as the
   `kirocrew-worktree-dev` skill says. If the branch is already on `origin`, or a pull
   request is open from it, stop and say so: an upgrade is under way. Installs, caches
   and throwaway homes go in a folder of the worktree whose own `.gitignore` holds `*`.
   Pytest's temp root goes in a folder beside the worktree, not inside it and not in
   `/tmp`: some tests fail when their temp folder sits in a git checkout. Nothing runs
   against a live Kiro Crew or its data home.
2. **Target.** The watch's own rule picks it: the highest release above the pin that is
   at least 7 days old. `kas_node_watch.py --rows` prints the harness's release lists.
   Fetch each as the workflow does, then give `--index` once per list, in the order
   printed (pi has two):

   ```bash
   python3 .github/scripts/kas_node_watch.py --row <harness> --index <list> \
     --issues /dev/null --body-out body.md --close-out close.txt
   ```

   `body.md` names the target of each pin and the files a bump moves. No output means
   the pins are current: stop, there is nothing to do. A pin never moves down.
3. **Pins.** Move each pin and file `body.md` lists, and the tested range beside a pin
   that has one. For an npm adapter, edit the exact version in
   `test/real_adapters/package.json` and run `npm install --package-lock-only` there.
   The lockfile is what that command writes: it may move packages the harness shares
   with others, and the pull request text names them. For goose, set the version, URL
   and sha256 in `test/real_adapters/goose.json` from the release's own asset digest.
4. **Lane.** Do what the `real-adapter-contract` job of `.github/workflows/ci.yml` does,
   from its `npm ci` through the contract tests: the goose binary, the Strands
   environment, the contract tests with the job's variables (`KIROCREW_E2E_REQUIRE=1`
   among them). Put the goose binary and the Strands environment in the scratch folder
   and point `GOOSE_BIN` and `STRANDS_PROBE_VENV` there. `goose.json` names the x86_64
   build CI runs; on another machine run the same release's build for that machine,
   checked against the release's own digest.
5. **Recordings.** Take every `*.jsonl` under `test/fixtures/acp_frames/<harness>/`
   again on the new release, by the kind of drive its `_meta.note` names. Most drives
   are not in the repo: rebuild each from the note and from the `README.md` in that
   folder, and keep the old file's request ids. Write each note for the drive you ran.
   Add to that `README.md` any fact you had to find out, so the next upgrade has it.
   Then run `scripts/update_acp_frame_snapshots.py`,
   `scripts/update_turn_golden_snapshots.py` and `scripts/check_acp_frame_host_data.py`,
   and read each new file as "Redaction" in `test/fixtures/acp_frames/README.md` says.
6. **Lines that name the release.** `git grep -n -F '<old release>'`, and the same for
   each id or number of an old recording that its new one replaces. Change a line about
   this harness that states the tested or pinned release, or such a value. Leave a line
   that says what an older release did, and a measurement you did not take again.
7. **Tests.** The [gate before you commit](../../AGENTS.md#the-gate-before-you-commit),
   which runs the related tests, and the lane once more on the final tree.
   Run the lane's fixture-pin step (`test/test_real_adapter_fixture_pins.py`) here,
   after the recordings are re-taken: it is red until then.
   The frontend half is not needed: an upgrade changes no file under `website/`.
8. **Pull request.** Follow the `kirocrew-prepare-pr` skill. The text has
   `Closes #<issue>` on a line of its own and says what moved, the lane's result on the
   new release, what each recording was driven on, and what was not run. Arm squash
   auto-merge as soon as it is open, and drive it to green.

## What an upgrade may change, and when it stops

It may change the pins, the lockfile, the recordings, the snapshots and goldens made from
them, the `README.md` beside the recordings, and the lines that name the release. In a
test it changes a line only value for value: the release the
test names, or an id or a number read from a new recording. In
`test/real_adapters/harness_probe/expectations.json` it changes only a measured size
that a note quotes.

It never:

- removes, skips, xfails or loosens a test;
- moves a ceiling, a guard list or a cell the probe asserts, such as the ceilings in
  `expectations.json` or `_STALE` in `test/test_real_adapter_fixture_pins.py`;
- changes product logic;
- takes a recording on another kind of drive than its note names, or uses a sign-in, a
  key or a cloud credential to take one;
- posts an `/ai-review override` or any other comment that speaks for a maintainer,
  whatever the `kirocrew-prepare-pr` skill allows a person's own chat;
- opens a second pull request. A red `main` is not its to fix: it leaves its pull
  request open and says so in its answer.

A test that is red the same way on the unchanged base, on the same machine, is the
machine's and not the release's: the pull request text names it, and CI's own run of
the lane decides.

When the upgrade needs one of these, or a lane test is red on the new release, or a
review lane blocks on something only one of these would answer, it stops. It pushes
what it has and opens the pull request as a **draft**, with no auto-merge; one already
open goes back to draft with auto-merge off. The first lines of the text say what failed
and where: the test, the file, the release. It posts those lines once on the watch
issue. The open draft holds the branch, so later weekly runs start nothing and post
nothing for that harness.

A person then decides:

| To | Do |
|---|---|
| finish it by hand | push to the pull request's branch and mark it ready |
| have the next weekly run try again | close the pull request and delete its branch |
| leave this release out | close the watch issue; the watch stays quiet until the pin moves |

A watch issue a week old with no pull request means one of two things. The weekly job
is not set up on any Kiro Crew: add it, or move the pins by hand. Or an earlier try left
the branch on `origin` with no pull request, which the weekly run reports as "held":
finish that branch or delete it.

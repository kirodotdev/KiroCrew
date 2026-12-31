# Contributing to Kiro Crew

Thanks for your interest in contributing! Kiro Crew is an open-source project and
we welcome issues and pull requests.

## Reporting Bugs and Requesting Features

Open a [GitHub issue](https://github.com/kirodotdev/KiroCrew/issues). Before you
do, search the open issues, because the fastest resolution is often a thread that
already exists.

For a bug, what actually helps is a way to reproduce it, the version you are on,
your operating system, and anything unusual about how Kiro Crew is installed or
where it runs. A stack trace beats a description of a stack trace. If it only
happens on one surface, say which one, because the dashboard, the CLI, and a chat
channel take different paths through the code.

For a feature, lead with the problem rather than the design. What you were trying
to do and what stopped you tells a maintainer more than a proposed solution, and
it leaves room for an answer nobody had thought of.

## Finding Something to Work On

Start with the [open issues](https://github.com/kirodotdev/KiroCrew/issues). Issues
carry an `area:` label naming the subsystem they land in — `area: dashboard`,
`area: agents`, `area: cron` and so on — so you can filter to the part of the
codebase you want to work in, and a type label (`bug`, `enhancement`,
`documentation`) telling you what kind of change it is.

Before starting anything substantial, check whether someone is already on it. For a
large change, open an issue first and get a reaction to the approach. Nobody
enjoys declining a finished pull request that went the wrong direction, and a
maintainer can usually tell you in a paragraph.

### Claiming an issue

To tell us you are working on a `tier:T1` or `tier:T2` issue, comment `/claim` on it
as the first line of your comment. If nobody holds it, the maintainers' automation
assigns it to you and labels it `claimed`, and our own fix pipelines leave it
alone while your claim lasts.

| Comment | What it does |
|---|---|
| `/claim` | claims an open, unassigned `tier:T1` or `tier:T2` issue for 7 days |
| `/claim extend` | adds 7 more days, once per claim |
| `/unclaim` | hands the issue back |

- An open pull request that links the issue (`Closes #N`, a draft is fine) keeps
  the claim for as long as it stays open, so you can push a draft and keep
  reviewing your own work before you mark it ready.
- With no linked pull request, you get a reminder after 7 days, and the claim ends
  3 days later. A linked pull request closed without merging ends it 3 days after
  the close. The issue is then open for anyone again.
- You can hold 2 claims at a time.
- `tier:T3` and `tier:T4` issues are design work and cannot be claimed; comment on
  them instead. Security reports go through [SECURITY.md](SECURITY.md), never an
  issue.
- The reply to your `/claim` comes from the daily triage run, so allow up to a day.

## Prerequisites

- macOS, Linux, or Windows — Windows builds and runs natively from source, with
  the documented feature limits in the [Windows guide](docs/guides/windows-install.md)

## First-Time Setup

The root build target owns frontend dependency installation, SPA staging,
virtualenv creation, and the editable backend install. Do not duplicate those
steps manually.

How you clone depends on your access. If you have push access (members of
[`kirocrew-active-contributors`](https://github.com/orgs/kirodotdev/teams/kirocrew-active-contributors)
and maintainers), clone this repository directly rather than forking: a branch
here reaches the CodeBuild runner fleet, which a fork's branches cannot, so a
fork pull request runs on the shared GitHub-hosted pool and queues behind
everything else. The second remote points at the same repository on purpose, so
that every `upstream` command in this guide reads the same whichever way you
cloned.

```bash
# With push access: clone this repository
git clone --filter=blob:none https://github.com/kirodotdev/KiroCrew.git
cd KiroCrew
git remote add upstream https://github.com/kirodotdev/KiroCrew.git
```

Without push access, fork first:

```bash
# Fork the repo on GitHub, then clone your fork
git clone --filter=blob:none https://github.com/<your-username>/KiroCrew.git
cd KiroCrew
git remote add upstream https://github.com/kirodotdev/KiroCrew.git
```

`--filter=blob:none` makes a blobless clone: it downloads about 140 MiB instead
of the full ~7 GiB history, keeps every commit, and fetches an old file version
only when a command needs it. Dev Fleet's release worktree fails on such a
checkout, because it does not fetch a missing file on demand. If you need it,
clone without the flag.

## Development Skills (agents and humans)

The contributor workflow is codified as agent-loadable skills in
[`src/kiro_crew/builtin_skills/kirocrew-dev/`](src/kiro_crew/builtin_skills/kirocrew-dev/)
— the canonical definition of how code gets written, tested, and reviewed here:

- **`kirocrew-worktree-dev`** — the HARD RULE workflow: every change in a git
  worktree, the blocking build gates, the built-dist gotcha, preview paths.
- **`kirocrew-prepare-pr`** — drives working-tree changes to a review-ready PR
  (commit → sync → squash → open → poll CI/review bots → fix findings).
- **`babysit`** — same-session monitoring loop that keeps a PR moving through
  CI and review rounds.
- **`writing-tests`** — writing and fixing backend tests that are side-effect
  free and not flaky.
- **`dashboard-template`** — adding a dashboard page with its contract,
  provider, and parity test.

An agent contributing to Kiro Crew loads this suite and follows the same
worktree → build gate → kirocrew-prepare-pr → review loop human contributors use, so
the PR process stays consistent regardless of who is writing the code. If you
change the workflow, change it THERE. The checked-in workflows and
[CI and review guide](docs/ci/ci-and-reviews.md) are canonical for the gate list;
do not copy a gate count into another document.

## Building

Use `make build` for the reproducible frontend + backend build. The
[install guide](docs/guides/install.md#build-targets) owns each target, dependency
choice, optional extra, and platform-specific command; use the narrower target
listed there only when you intentionally need one surface.

## Dev Mode (Isolated Data Directory)

Run a dev gateway alongside production without data or port conflicts.
`./dev-fullstack.sh` starts the dev backend, the Vite dev server, and a dashboard
token in one terminal; `./dev-backend.sh` starts the dev backend alone from live
source.

| Env var | Purpose | Default |
|---------|---------|---------|
| `KIROCREW_ALLOWED_LOOPBACK_PORTS` | Extra loopback ports trusted as browser origins (comma-separated), e.g. `3000` for the Vite dev server. Every page served on a listed port can act as you in the dashboard | none |

### Full-Stack Dev Setup (Backend + Frontend Hot-Reload)

**Key points:**

- The gateway trusts `localhost:3000` only because `KIROCREW_ALLOWED_LOOPBACK_PORTS=3000` says so. Do
  not leave that set on a gateway you use while another app serves `:3000`: any page on a trusted
  port can act as you in the dashboard, terminal included. The variable is inherited by everything
  that gateway starts, its dashboard terminal included, so a gateway started from there trusts the
  port too

## Releasing New Versions

The release-branch, candidate, stable, hot-patch, version-stamping, artifact,
and recovery procedures are maintained in the
[release runbook](docs/build/release.md). Follow that runbook rather than copying
commands from this guide; these details are coupled to the current workflows.

Release changes land through normal pull requests—never push directly to
`main` or a release branch. The release PR updates `CHANGELOG.md` according to
the [changelog format](docs/build/changelog.md).

## Code Style

The canonical Python, TypeScript, naming, comment, formatting, and lint rules are
in [Code style](docs/system-specs/common/code-style.md). `AGENTS.md` routes each
subsystem to any additional spec that must be read before editing it.

## Documentation (required with every behavior change)

**A change that alters documented behavior must update the docs in the same
commit.** A PR that changes behavior and leaves its doc stale will be sent back:
a doc nobody updated is worse than no doc, because readers still trust it.

The five steps — find the one owning doc, edit rather than add, update every
index, no changelog narration, run `./scripts/docs-lint.sh` — plus the
`src/kiro_crew/docs/` filenames-are-an-API caveat are in
[The rule for changing docs](docs/README.md#the-rule-for-changing-docs).

## Extending Kiro Crew

- **Skills** — a skill is a directory holding a `SKILL.md`. See [skills/README.md](skills/README.md) for the format and where skills are installed
- **MCP tools** — see [MCP](docs/architecture/mcp.md#a-kirocrew-core-tool-has-two-halves). Every LLM-facing command must have an MCP tool
- **Hooks** — see [Steering files, prompts and hooks](src/kiro_crew/docs/steering-and-hooks.md)
- **Lessons** — self-learned from corrections and stored in the memory store (`lessons.jsonl` is a legacy fallback); see [Memory & Learning](src/kiro_crew/docs/memory-and-learning.md#lessons)

## Tests

Use targeted tests while iterating. The
[gate before you commit](AGENTS.md#the-gate-before-you-commit) runs the tests related to
your diff, within a budget of 20 CPU minutes. To run those tests alone:

```bash
python3 scripts/local-gate.py
```

Do not run the full suites on your computer. CI runs them.

Test structure, isolation, worker limits, frontend commands, and platform traps are
canonical in [Testing conventions](docs/system-specs/common/testing-conventions.md)
and [Frontend testing](website/docs/testing.md).

## Using AI Tools

Most of us build with coding agents, and you are welcome to. This project exists
because of that kind of work.

You are still the author of your pull request. Before you open it, make sure you
understand the change well enough to explain why it works, defend the design, and
fix it when something breaks later. If you could not walk a reviewer through it
line by line, it is not ready, and a reviewer will find that out faster than you
expect.

Three things make agent-assisted contributions land:

Keep the change small and focused on one thing. A large diff that touches many
areas is harder to review than the same work split into three, and it is the most
common reason a well-intentioned pull request stalls. The exception is a change a
tool made rather than one you decided, such as a formatter run or a trimmed baseline
file: there is nothing per-file to review and every pull request pays CI's full
fixed cost, so group these into one pull request per directory. A change that has
to land all at once, such as a rename, stays in one pull request even when it spans
directories. Flake fixes are not in this group, so keep each in its own pull request,
because it unblocks other people's work.

Open an issue first for anything significant, so the approach is agreed before you
or your agent spend real time on it.

Read every line before you send it. Delete what is not needed, simplify what is
over-built, and check that the tests exercise the behaviour rather than merely
passing. Trimming your own diff is the single highest-leverage thing you can do to
get it merged.

When your change is ready, the workflow is already codified rather than left to
taste. See Development Skills above: `kirocrew-worktree-dev` covers building and
verifying in a worktree, and `kirocrew-prepare-pr` takes it from there, driving the change
to a review-ready pull request by committing, syncing onto the base, squashing,
opening or updating the PR, then polling CI
and the review bots and fixing what they find. An agent that loads it follows the
same route a maintainer would, which is why the process holds regardless of who or
what wrote the code. If you are contributing with an agent, point it at that skill
instead of describing the steps yourself. From a fork, `origin` is your fork and the
skill reads the base from `origin/main`, so bring your fork's `main` level with
upstream before each run (`gh repo sync <your-username>/KiroCrew`, then
`git fetch origin`); otherwise its diff, review briefs and squash all measure
against your fork's older `main`.

PRs are squash-merged by default, and PR Hygiene does not count a branch's
commits. It does check the PR title and each commit subject on the branch against
`<type>: <summary>`: a known type, a summary of at most 72 characters that does
not start with a capital letter, and no final period (see
[Commit Messages](#commit-messages)). If your branch falls behind the base while the PR is open, **Update branch**,
a local `git merge main` or a rebase all work.

## Pull Request Workflow

1. **Fork** the repository on GitHub, unless you have push access, in which
   case branch on this repository directly as in First-Time Setup above. Your
   branches then reach the CodeBuild runner fleet, which a fork's cannot.
2. **Branch** from `main` in a git worktree, never in the main clone (the
   `kirocrew-worktree-dev` skill owns this rule):
   ```bash
   git fetch upstream main
   git worktree add ../kirocrew-wt-my-feature -b feat/my-feature upstream/main
   ```
3. **Start from an issue.** Every PR must name an issue of this repository
   that has been given a tier, on a line of its own in the description: `Closes #N`
   closes the issue when the PR merges; `Part of #N` leaves it open for the
   rest of the work. The `Issue Gate` check enforces it once the Captain's
   triage scan is running (it is paused until then). No issue yet? Open one
   and let it be tiered first -- see
   [Reporting Bugs and Requesting Features](#reporting-bugs-and-requesting-features).
4. **Reproduce it on a real machine first.** Show the bug on `main`, on a real
   machine, with one command, before you write the fix; a bug nobody can reproduce
   is not confirmed yet. After the PR opens, run the same command on your branch on
   the same machine. Use your own computer, or an AWS account: a maintainer may ask
   you on the PR for a role in your account to launch a short-lived verification
   machine (never access keys). Paste the commands and outputs, before and after,
   into the PR's `## Real-machine verification` section; see
   [Real-machine verification](docs/system-specs/common/testing-conventions.md#real-machine-verification).
5. **Make your change** and add tests (new functions/components should be tested).
6. **Run the [gate before you commit](AGENTS.md#the-gate-before-you-commit)**
   before opening a PR. One command runs the CI checks your diff can fail and your
   computer can run, the related tests included. It compares your branch with the newer
   `main` of the remotes `origin` and `upstream`, so fetch first. Run it with the Python that has the dev tools
   (`.venv/bin/python` when that environment is not active):
   ```bash
   python3 src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/pre_push_gate.py --working-tree
   ```
7. **Commit** using [Conventional Commits](https://www.conventionalcommits.org/)
   (see below), and run the gate once more without `--working-tree`: it checks the commit
   itself and reuses the slow checks that passed. Then push your branch and open a
   **Pull Request against `main`**.
8. **Fill the PR template.** Keep every heading of
   [.github/PULL_REQUEST_TEMPLATE.md](.github/PULL_REQUEST_TEMPLATE.md) and fill the
   **Goal:** line under Problem / Motivation. The `pr-hygiene` check fails a body
   that is missing them; see the
   [pre-gate rules](docs/ci/ci-and-reviews.md#code-reviewyml-the-deterministic-pre-gate).
9. A maintainer will review. Address feedback with new commits or by amending;
   after a rewrite, force-push with `--force-with-lease`.

Two things are worth knowing before you start something large.
[GOVERNANCE.md](GOVERNANCE.md) covers who decides what lands and how a
disagreement gets resolved, and [MAINTAINERS.md](MAINTAINERS.md) lists the
people doing it.

Large changes get written up as an RFC first, in
[docs/request-for-change/](docs/request-for-change/), as their own pull request,
so the design can be argued over before anyone writes the code. This is the
one list of what counts as large; other documents point here. A change is
large when it does any of these:

- alters a contract other code or people depend on (a public interface,
  something other parts of the project build around);
- moves a security, data or trust boundary;
- is a one-way door: a later pull request cannot simply undo it, such as a
  persisted data, file or config format on users' machines that would need a
  migration, a public API or config key others already depend on, or deleting
  user data. A change a `git revert` fully undoes is a two-way door and does
  not count, however much work it was;
- makes a product-shape decision that needs a maintainer's sign-off (a
  changed default, a removed or replaced user-facing capability).

Everything else is one pull request: if the change makes an RFC or
other design doc stale, update that doc in the same diff. A bug fix should
never wait on a design document. If you are unsure which side of the line your
change falls on, open an issue and ask.

### CI checks on your PR

The workflow graph, fork approval path, required and advisory review lanes,
ratchet behavior, and inherited-red guidance are canonical in
[CI and reviews](docs/ci/ci-and-reviews.md). Read that guide before changing a
workflow or reacting to a red baseline gate; do not widen a ceiling or baseline
to hide drift from `main`.

## Commit Messages

[Conventional Commits](https://www.conventionalcommits.org/):

```
<type>: <summary>

<body — what and why, not how>
```

Types the PR-title gate accepts: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`,
`test`, `chore`, `ci`, `build`, `revert`.

Rules: imperative mood, lowercase summary of at most 72 chars, no trailing period,
wrap the body at 72 chars, and one logical change per commit.

## Recognizing Contributions

Superseding another contributor's PR: when you open a replacement PR that takes
over someone else's work, keep their commits authored as-is (cherry-pick, do not
re-author) and add `Co-authored-by: <login> <id+login@users.noreply.github.com>`
to every commit you write. The daily job reads those trailers, so the original
author is credited even though the replacement PR is authored by you.


## Questions?

Open a [GitHub issue](https://github.com/kirodotdev/KiroCrew/issues) or start a
discussion in the repository.

## Security Issues

**Do not** report security vulnerabilities through public GitHub issues. See
[SECURITY.md](SECURITY.md) for responsible disclosure instructions.

## Code of Conduct

This project has adopted a [Code of Conduct](CODE_OF_CONDUCT.md). Participating
means following it and the open source code of conduct and FAQ it links.

## Licensing

Kiro Crew is licensed under the Apache License 2.0. See [LICENSE](LICENSE) for the
full text and [NOTICE](NOTICE) for attribution. Third-party components carry their
own licenses, recorded in [THIRD-PARTY-NOTICES](THIRD-PARTY-NOTICES).

Contributions are accepted under the same license as the project. If your change
adds or updates a third-party dependency, say so in the pull request, because it
affects what has to be recorded in the notices file. The notices file's npm
section is generated from the dashboard's production packages: after a change to
`website/package-lock.json`, run `npm ci` in `website/`, then
`python3 scripts/npm_notices.py`, and commit the result. CI fails when the section
is stale.

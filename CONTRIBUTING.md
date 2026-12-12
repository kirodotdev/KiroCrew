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
- Python ≥ 3.12
- Node.js ≥ 22.12.0 (24 LTS recommended) and npm (for the frontend); the
  [install guide](docs/guides/install.md#prerequisites) owns the floors
- An authenticated ACP backend. Fresh setups use `kiro-cli` on `PATH` after
  `kiro-cli login`; other verified harnesses are selected with `agent.acp_backend`
  and have backend-specific prerequisites in the [install guide](docs/guides/install.md)
- Nothing extra for embeddings — memory and the knowledge library embed in-process, so no daemon to install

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
only when a command needs it. Two tools fail on such a checkout, because neither
fetches a missing file on demand: `kirocrew update` (update the clone with
`git pull` instead) and Dev Fleet's release worktree. If you need either, clone
without the flag.

Then, either way:

```bash
make build
source .venv/bin/activate
kirocrew setup               # configure the data home and default agent
kirocrew doctor              # verify the install and backend
kirocrew gateway             # start the dashboard and messaging gateway
```

The dashboard is at `http://localhost:5476`. The [install guide](docs/guides/install.md)
owns the build targets, optional extras, and failure recovery.

On Windows, `.\make.ps1 build` builds the frontend and backend; activate
`.venv\Scripts\Activate.ps1` instead. Read the
[Windows guide](docs/guides/windows-install.md) first because some execution
paths require an explicit opt-in.

**Messaging channels are optional**: the default `kirocrew setup` configures
none, and the dashboard + CLI work without channel credentials. Connect a
channel later from the dashboard, or run `kirocrew setup --slack` for the guided
Slack path.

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
source. The manual steps:

```bash
# Copy your whole data home into .kirocrew-dev/ (optional; re-running replaces it)
./dev-seed.sh

# Start the dev backend (port 6777, isolated data)
KIROCREW_HOME=.kirocrew-dev KIROCREW_PORT=6777 kirocrew gateway
```

Browse at `http://localhost:6777`. The backend serves the built frontend assets directly.
When `src/kiro_crew/static/dist` links to `website/dist` (what `make build` and the
gateway set up for a stock checkout), a hand-run `npm run build` is live as soon as it
finishes, on a running gateway too; under an edition `static/dist` links to a private
copy, which only the next stage replaces. See the runtime dist resolution notes in
[learn-cron-dashboard](docs/system-specs/modules/learn-cron-dashboard.md).

| Env var | Purpose | Default |
|---------|---------|---------|
| `KIROCREW_HOME` | Config/data directory override. Some folders stay under `~/.kiro` whatever it is set to (see [Folders beside the data home](docs/guides/install.md#folders-beside-the-data-home)) | `~/.kiro/crew` |
| `KIROCREW_PORT` | Dashboard port override | `5476` |
| `KIROCREW_KIRO_BIN` | Explicit path to the `kiro-cli` binary (overrides PATH auto-detection) | auto-detected |
| `KIROCREW_ALLOWED_LOOPBACK_PORTS` | Extra loopback ports trusted as browser origins (comma-separated), e.g. `3000` for the Vite dev server. Every page served on a listed port can act as you in the dashboard | none |

If you don't need to run production and dev side by side, omit `KIROCREW_PORT` —
just stop your production gateway first.

### Full-Stack Dev Setup (Backend + Frontend Hot-Reload)

When working on frontend changes, run the Vite dev server alongside the backend
for instant hot-reload without rebuilding:

```bash
# Terminal 1: start the backend, trusting the Vite port as a browser origin
KIROCREW_HOME=.kirocrew-dev KIROCREW_PORT=6777 KIROCREW_ALLOWED_LOOPBACK_PORTS=3000 kirocrew gateway

# Terminal 2 — start the frontend dev server (hot-reloads .tsx changes)
cd website
KIROCREW_PORT=6777 npm run dev
# → Vite starts at http://localhost:3000, proxies /api/* and /v1/crew/* to backend on port 6777

# Terminal 3 — generate an auth token
KIROCREW_HOME=.kirocrew-dev KIROCREW_PORT=6777 kirocrew token
# → Outputs: http://localhost:6777?token=eyJ...

# Open in browser — replace :6777 with :3000:
# http://localhost:3000?token=eyJ...
# Vite's token proxy plugin handles the auth handshake.
```

**Key points:**

- The editable backend must be restarted after Python source changes
- The frontend hot-reloads automatically — no rebuild for `.tsx`/`.ts`/`.css` changes
- Always access via `localhost:3000` (Vite) during frontend dev, not `localhost:6777` directly
- The gateway trusts `localhost:3000` only because `KIROCREW_ALLOWED_LOOPBACK_PORTS=3000` says so. Do
  not leave that set on a gateway you use while another app serves `:3000`: any page on a trusted
  port can act as you in the dashboard, terminal included. The variable is inherited by everything
  that gateway starts, its dashboard terminal included, so a gateway started from there trusts the
  port too
- If the backend restarts, you may need a new token (sessions expire with the process)

## Releasing New Versions

The release-branch, candidate, stable, hot-patch, version-stamping, artifact,
and recovery procedures are maintained in the
[release runbook](docs/build/release.md). Follow that runbook rather than copying
commands from this guide; these details are coupled to the current workflows.

Release changes land through normal pull requests—never push directly to
`main` or a release branch. The release PR updates `CHANGELOG.md` according to
the [changelog format](docs/build/changelog.md).

## Project Structure

Key entry points:

| File | Purpose |
|------|---------|
| `src/kiro_crew/cli.py` | CLI entrypoint (argparse) |
| `src/kiro_crew/session.py` | Conversation session management |
| `src/kiro_crew/providers/` | LLM provider layer. ACP only — `agent.provider` is fixed to `acp` |
| `src/kiro_crew/acp/client.py` | ACP JSON-RPC client (stdio) |
| `src/kiro_crew/slack/gateway.py` | Slack Socket Mode gateway |
| `src/kiro_crew/slack/handler.py` | Message handling, tool approval |
| `src/kiro_crew/dashboard/` | Web dashboard (aiohttp backend) |
| `src/kiro_crew/mcp_core.py` | `kirocrew-core` MCP server: answers `tools/list` and dispatches calls |
| `src/kiro_crew/mcp_tools/` | `kirocrew-core` tools, one module per domain (`schemas()` + `HANDLERS`) |
| `src/kiro_crew/mcp_cron.py` | MCP tools: cron scheduling |
| `src/kiro_crew/context.py` | Context builder (memory, skills, history) |
| `src/kiro_crew/subagent.py` | Subagent lifecycle and timeout |
| `src/kiro_crew/autonudge.py` | Reactive same-session self-nudge service |
| `src/kiro_crew/snapshot.py` | Portable snapshot and restore |
| `src/kiro_crew/apps/` | App Kit platform (manifest, manager, registry, routes) |
| `src/kiro_crew/eval/` | Multi-session eval harness |
| `src/kiro_crew/config/` | Shipped agent config (`defaults.json`) and default system prompt (`prompt.md`); overrides are in [Agent Config Files](src/kiro_crew/docs/agents.md#agent-config-files) |
| `skills/` | On-demand skill definitions (see [skills/README.md](skills/README.md)) |
| `website/` | React + Vite frontend SPA |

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
- **MCP tools** — a `kirocrew-core` tool is a `schemas()` descriptor plus a `HANDLERS` entry in `src/kiro_crew/mcp_tools/<domain>.py`; cron tools live in `mcp_cron.py` (their bodies) and `mcp_cron_tool_list.py` (their schemas). See [MCP](docs/architecture/mcp.md#a-kirocrew-core-tool-has-two-halves). Every LLM-facing command must have an MCP tool
- **Hooks** — see [Steering files, prompts and hooks](src/kiro_crew/docs/steering-and-hooks.md)
- **Lessons** — self-learned from corrections and stored in the memory store (`lessons.jsonl` is a legacy fallback); see [Memory & Learning](src/kiro_crew/docs/memory-and-learning.md#lessons)

## Tests

Use targeted tests while iterating, then run the change-scoped local test gate
before a commit:

```bash
python3 scripts/local-gate.py
```

This is the test portion of the [gate before you commit](AGENTS.md#the-gate-before-you-commit),
not a replacement for its static checks. The full test suite is CI's job unless
a human explicitly requests `python3 scripts/local-gate.py --full`. Test
structure, isolation, worker limits, frontend commands, and platform traps are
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
commits. If your branch falls behind the base while the PR is open, **Update branch**,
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
   before opening a PR; its test step is:
   ```bash
   python3 scripts/local-gate.py
   ```
7. **Commit** using [Conventional Commits](https://www.conventionalcommits.org/)
   (see below), push your branch, and open a **Pull Request against `main`**.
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

There is one contributor list, the Contributors block in [README.md](README.md).
Deliberately one: a second table for "other" contributions would rank one kind of
help above another, and split recognition across two places nobody reads twice.

Two things are credited automatically by a daily job: authoring a merged pull
request, and reporting an issue that a merged pull request closed. The job also
credits the linked authors and co-authors of a merged PR's commits, so work that
lands under someone else's PR still reaches its real author. You do not need to
ask for any of these.

Superseding another contributor's PR: when you open a replacement PR that takes
over someone else's work, keep their commits authored as-is (cherry-pick, do not
re-author) and add `Co-authored-by: <login> <id+login@users.noreply.github.com>`
to every commit you write. The daily job reads those trailers, so the original
author is credited even though the replacement PR is authored by you.

The second rule is deliberately about outcome, not volume. Credit follows a report
that changed the product, which is why the job reads each merged PR's closing
references rather than listing every issue — that keeps duplicates, invalid
reports, and issues opened to farm a credit out of the list. It undercounts on
purpose: if a pull request fixed your report without writing a closing keyword,
the link does not exist and the job cannot see it. Ask, and it gets added by hand.

Everything else is credited in the same block on request: a code review, a
translation, an idea, a design, a private security report. Open an issue naming
the person (yourself is fine), and a maintainer records it:

```sh
python3 scripts/update_contributors.py --login <github-login> --name "Display Name"
```

The daily job re-derives the full contributor set and rebuilds its branch
from scratch, but it never rewrites or drops an existing line, so a
manually-added entry survives every later run. A login listed in
`.github/contributors-optout.txt` is never added by the job, which is how a
removal request stays honored.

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

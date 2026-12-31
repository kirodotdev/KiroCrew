# GUI user test (agentic, pixel-only)

`.github/workflows/gui-user-test.yml` runs an LLM as a first-time user of the
dashboard: it sees only screenshots and acts only through the mouse and keyboard,
against a real Chromium window on a private Xvfb display and a real gateway seeded
from a fixture. It exists for the defects the DOM-level lanes cannot see -- a control
the DOM calls visible that a person cannot click, a theme switch that changed a class
name and not the pixels, a horizontal scrollbar, a spinner that never stops. Tracking
issue: [#9578](https://github.com/kirodotdev/KiroCrew/issues/9578).

The lane runs on `workflow_dispatch` only (its nightly schedule is commented out in the
workflow until the failing scenarios tracked in
[#22733](https://github.com/kirodotdev/KiroCrew/issues/22733) are fixed); its job status is
the verdict. It is not a pull-request check: a PR lane would run the PR's own harness
with an assumed cloud role, and any write collaborator can open a same-repo PR, which
makes "code write" reach "cloud credential" however the job is gated. The PR-advisory
shape is phase 2 of the tracking issue and takes the `workflow_run` form the
`fork-*-review.yml` lanes use -- harness from the trusted base, the PR-built gateway and
browser under a separate unprivileged user -- so the code under test can be the PR's
while the code holding credentials is not. `pr-readiness.yml` does not read this lane.

## Pieces

| Path | Role |
|---|---|
| `.github/workflows/gui-user-test.yml` | Triggers, boot, run, artifact, run summary, nightly issue, lane status. |
| `scripts/gui-user-test/boot.sh` | Xvfb -> `seed_home.py` -> `python -m kiro_crew gateway --test-mode --approval yolo --no-crons` on the packaged fake ACP backend -> Chromium at the dashboard URL. Writes `target.env` (origin, one-time token and the gateway session cookie, mode 0600) and `pids`. Also stages the sample notes folder and the sample project at a fixed path (see "Seeds" below). |
| `scripts/gui-user-test/seed_home.py` | Copies a fixture into `$KIROCREW_HOME` through `kiro_crew.seed`, marks the install onboarded (including `dashboard.crewmates_onboarded`), writes `config.agents.default` and then `config.agents.<slug>` for each `--member` so the Bots page has a roster, and with `--project` gives the pinned starter session (`dashboard_starter.jsonl`) the staged sample project. |
| `scripts/gui-user-test/teardown.sh` | Kills the three process groups and removes the scratch home, the browser profile and the staged sample folders. |
| `test/gui_user/harness.py` | The screenshot -> Bedrock Messages API -> action loop with the step, time and budget gates. |
| `test/gui_user/x11.py` | Screenshots (Pillow `ImageGrab`) and input (`xdotool`); coordinate scaling, key aliases and argv building are pure and unit-tested. |
| `test/gui_user/scenarios.py` + `scenarios/*.yaml` | The scenario DSL (including the `FEATURES` registry) and the shipped scenarios. |
| `test/gui_user/report.py` | Renders `summary.json` into `verdict.md`, the run summary and the nightly issue, all grouped by feature; renders `features.md` from the scenario directory. |
| [`test/gui_user/FEATURES.md`](../../test/gui_user/FEATURES.md) + `features.json` | The scenario backlog: every user-visible feature as one record (feature slug, user story, start URL, seed, runnable tier, priority). `features.json` is the source of truth; `FEATURES.md` is rendered from it by `features_catalog.py` (`--write` / `--check`), which also validates every record and refuses cross-slug duplicates. |
| `test/gui_user/friction.py` | The new-user friction channel: the `report_friction` tool schema, entry validation, the cross-night ledger, the "New-user friction" section and the nightly `ux(<feature>)` issues. |

The unit tests under `test/gui_user/` run in the ordinary Backend Tests shards; they
need no display and never call Bedrock.

## How a run works

1. The runner installs `xvfb`, `xdotool`, `x11-utils`, the backend (`pip install -e .`
   plus `boto3`), builds the frontend and stages it into `src/kiro_crew/static/dist`
   exactly as the E2E job does, and lifts Ubuntu's AppArmor user-namespace restriction
   (`sysctl kernel.apparmor_restrict_unprivileged_userns=0`, as the namespace-sandbox
   test job does) so the gateway's sandbox can actually run the fake backend -- without
   it every chat turn renders a sandbox error, and the tester reports that as the UI.
2. `boot.sh` starts Xvfb `:99` at 1600x1000, seeds a throwaway `KIROCREW_HOME`, starts
   the gateway with its workspace root (`KIROCREW_WORKSPACE`) inside that home, so a
   local run never writes chat or task folders into the operator's own workspace, and
   with `KIROCREW_BUNDLED_KAS_DIR` pointed at an engine root that
   `kiro_crew.testing.fake_kas_engine` writes for
   `kiro_crew.testing.fake_acp_backend` (so chat replies without kiro-cli or a
   login; spawned as KAS's engine -- which is how crew-member DMs run by default --
   the fake also reports every managed MCP server `connected`, since the KAS
   harness holds a session's first prompt behind that readiness barrier), reads
   the `KIROCREW_READY:{port, token}` line, opens Chromium
   (`--no-sandbox --test-type`, full-screen window, omnibox kept) at
   `http://127.0.0.1:<port>/?token=...`, waits for its window and focuses it. The
   window wait is bounded by the browser process rather than a stopwatch: a browser
   that exits fails the boot at once, one still starting gets up to 120 s, because
   Chromium's cold start on the hosted runner image has ranged from under 2 s to
   over 30 s between nights with nothing else different.
3. `harness.py` navigates to each scenario's `start_url` through the omnibox (the
   token has become the `mc_token` cookie by then; the URL is typed a second after
   `ctrl+l`, so none of it can land in a chat composer the page had focused), takes a screenshot, and loops:
   the model returns one action, the harness executes it, waits about a second, and
   returns a fresh screenshot as the tool result. The conversation keeps the newest
   three screenshots; older ones become a one-line placeholder.
4. The model ends with a `VERDICT: PASS|FAIL` block listing each expectation as
   `MET` / `NOT MET` plus any UI defects it noticed. A scenario that fails is retried
   once; `max_steps` / `max_seconds` from the YAML and the run's `--budget-usd` are
   hard stops.
5. Everything lands in the `gui-user-test-<run id>` artifact: `results/<scenario>/attempt-N/NN-<action>.png`,
   `steps.jsonl` (every action with parameters and the screenshot it produced),
   `summary.json`, `verdict.md`, `features.md` (the feature catalog joined with this
   run's verdicts), plus `gateway.log` / `gateway.err` / `chrome.log` /
   `xvfb.log` with the one-time token scrubbed.

### The model and the tool shape

The harness speaks the Bedrock Messages API through `boto3` in `us-west-2` under an OIDC
role trusted for schedule/dispatch: a lane-scoped `GUI_TEST_BEDROCK_ROLE_ARN` when
configured, else the shared scheduled-workflow fallback `SHIP_REPORT_BEDROCK_ROLE_ARN`
(`bedrock:InvokeModel` only, all Anthropic model ids -- the same fallback
`ship-report.yml` and `issue-triage.yml` use). The review lanes'
`AWS_BEDROCK_ROLE_ARN` is trusted for `pull_request` events only and is not used here.
It first offers
the native computer-use tool (`computer_20251124` under the
`computer-use-2025-11-24` beta); if the model or endpoint rejects the beta with a 400
it switches, for the rest of the run, to a plain tool-use loop with one custom tool
per action (`screenshot`, `left_click`, `double_click`, `right_click`, `mouse_move`,
`left_click_drag`, `type`, `key`, `scroll`, `wait`) and the screenshot returned as an
image block inside `tool_result`. Both shapes drive the same `x11.perform`, so the
logs and the scenarios are identical either way. `--tool-mode native|custom` pins one.

The model id is a workflow parameter (`inputs.model`, default
`us.anthropic.claude-opus-5-5`), never a default in code. The workflow also passes
`--price-in 15 --price-out 75` (Opus list prices per million tokens) so the run's
cost figure and the budget gate count real dollars; the harness's own defaults are
Sonnet prices, for a `-f model=` override to a Sonnet-class model.

## Adding a scenario

Create `test/gui_user/scenarios/<name>.yaml`; the file stem must equal `name`:

```yaml
name: settings-theme-toggle
tier: smoke                 # smoke = on-demand subset + nightly; nightly = nightly-only addition
feature: settings           # product area -- a key of scenarios.FEATURES (see below)
user_story: >-              # one sentence a person can read: who wants what, and why
  As a user, I want to switch the dashboard theme in Settings, so that the app
  matches my environment and the change is visible at once.
docs_url: docs/system-specs/modules/themes.md   # optional: where the feature is specified
summary: Switch the dashboard theme in Settings and confirm the colours change
preconditions:
  seed: rich                # KIROCREW_HOME fixture (kirocrew gateway --seed NAME)
  members: []               # crew member slugs boot.sh adds to config.agents
  start_url: /settings      # path the harness navigates to first (no query string)
  fresh_target: false       # optional; true = reads the target as boot left it (see Seeds)
steps:
  - You are on the Settings page. Take note of the current background colour.
  - Find the theme control and pick a different theme than the one selected.
expectations:
  - The page background colour is clearly different from the first screenshot.
max_steps: 12               # actions before the scenario FAILS (ceiling 40)
max_seconds: 300            # wall clock before the scenario FAILS (ceiling 900)
persona: new-user           # optional; who the tester is (scenarios.PERSONAS), see below
```

Write `steps` as you would brief a human tester -- what to look for, not where to
click -- and `expectations` as things that are true or false on the final screen. Keep
a scenario to one flow; the cheapest scenario is the one that needs the fewest
screenshots. `test_scenarios_and_report.py` loads every shipped file, so a malformed
scenario fails the unit tests before it costs a model call.

### `feature` and `user_story`: the scenario directory is also the feature catalog

`feature` and `user_story` are required and are never shown to the model. They exist
for the readers of the report: the verdict table, the step summary and the nightly
issue are grouped by feature, each row carries the user story, and
`report.py --format features` renders **`features.md`** -- one section per feature
listing its user stories with the latest verdict, followed by the features that have no
scenario yet. The workflow uploads `results/features.md` with the artifact and appends
it to the run's step summary, so "what does the product do, and is it healthy" is
answered from any run page without opening the YAML.

- `feature` is a slug from the closed registry `scenarios.FEATURES`, one per product
  area, in report order: `chat`, `side-panel`, `terminal`, `sidebar`, `navigation`,
  `topbar`, `search`, `members`, `capabilities`, `connections`, `memory`, `knowledge`,
  `artifacts`, `files`, `browser-panel`, `apps`, `task-runner`,
  `schedule`, `api`, `webhooks`, `channels`, `voice`, `notifications`, `computer-use`,
  `instances`, `remote-instances`, `popout`, `auth`, `onboarding`, `settings`, `themes`,
  `security`, `developer`. A closed list, not a free-form slug, so a typo cannot split
  one feature into two report groups. To add a product area, add `slug: "Human title"`
  to `FEATURES` in the order you want it reported, mirror it in
  `features_catalog.FEATURE_TITLES` (a unit test holds the two equal) and mention it in
  the list above; a scenario naming an unknown feature is rejected at load time.
- `user_story` is one sentence of at most 300 characters, in the user's voice: `As a
  <who>, I want <what>, so that <why>`, or a plain use case when the persona adds
  nothing. Say what the user is trying to achieve, not which control they press --
  that is what `steps` are for. The shipped scenarios all start with `As a`, and the
  unit tests hold them to it.
- `docs_url` is optional: an `https://` URL or a repo path under `docs/` ending in
  `.md` (an anchor is allowed). It becomes the **Docs** link in `features.md`.

Scenario names should start with the feature they belong to where that reads
naturally (`settings-theme-toggle`, `members-dm-hello`) so the artifact directory
sorts the same way the report groups.

### Keeping a scenario true as the product moves

A step that names a control by its exact label goes stale when the label changes.
When a surface is mid-transition, describe it by what does not change, or name every
reading a build can show: the rail item, the sidebar entry and the Feature Previews
card read "Mates", and `members-dm-hello` asks for the preview "whose title starts
with `Crewmates`" while naming the older "Crew Members" readings, so it reads the same
on either build. When a scenario does need to move with the product, change the YAML
in the same PR as the UI and re-run it on demand (below) before merging.

### Seeds: one home per run, plus a fixed sample folder

`boot.sh` seeds one home per run from `GUI_SEED` (default `rich`) with `GUI_MEMBERS`
(default `nova-sky`); a scenario's `preconditions.seed` / `members` document what it
needs and must agree with that boot, because the target is booted once per run.

Nothing resets the target between scenarios, so a scenario sees whatever earlier
ones wrote: a Bot chat posts a notification and a create scenario adds a
mate. A scenario that reads the boot state (an empty inbox, a one-card roster)
sets `preconditions.fresh_target: true` and must not write anything itself.
`scenarios.select` runs every such scenario first, before the rest in file-name
order, and the harness refuses a run order that puts one after any other scenario.

The one thing the harness does restore is the seeded session titles in
`harness.SEEDED_SLOT_TITLES`. `chat-session-title` renames the pinned starter session and
renames it back as its last step, so an attempt that aborts mid-flow would leave the
rename for its own retry and every later scenario. Before each attempt the harness
PATCHes any drifted title back to its fixture value through
`PATCH /api/chat/slots/{slot}/title`, authenticated with the gateway session cookie
`boot.sh` writes to `target.env` (`--dashboard-cookie-file`). Without that file the
reset does nothing.

Because one seed serves every scenario, a surface that needs content gets it from the
`rich` fixture itself rather than from a second seed: `rich` ships the three saved
artifacts of the `artifacts-library` fixture (`release-checklist`, a widget on its
second version; `pagination-design`, markdown; `queue-badge`, svg) so the Artifacts
scenario reads a populated library, and the one crew on the Agents tab is the member
`boot.sh` adds. Surfaces the seed cannot populate deterministically are read in their
empty state instead -- the MCP Servers table (no `mcp.json` in the seeded home or the
isolated agent home) -- or through content the gateway itself installs at boot, such as
the packaged built-in skills the Skills tab lists.

The home is a `mktemp` directory, so no scenario can spell its path. Where a flow needs
the tester to TYPE a path -- the Knowledge "Add Source > Add folder by path" form, whose
native picker is macOS-only -- `boot.sh` stages the three markdown files under
`scripts/gui-user-test/knowledge-notes/` at the fixed path
`/tmp/kirocrew-gui-user-test/team-notes`: mode 0700, recorded in `target.paths` as
`notes=` and removed by `teardown.sh`. Because the path is fixed under a shared `/tmp`,
neither script deletes anything it cannot prove is its own: `boot.sh` writes a marker
file (`.owned-by-gui-user-test`) into the tree it creates, and both scripts remove the
tree only when it is a real directory owned by the current user that carries that
marker -- a stale tree from a crashed run qualifies; a symlink, another user's
directory or an unmarked directory at that path refuses the boot (exit 2) or the
removal instead. The path is deliberately not configurable:
`knowledge-add-folder-source-and-scan` types it verbatim, and an override would
silently desynchronise the two. Each note is one chunk, so a scan of the folder yields
exactly three items -- the count that scenario asserts, and
`test_scenarios_and_report.py` pins the note count and word length to it, so a note
added without moving the scenario fails a unit test rather than a paid nightly run.

The same owned root holds a second staged tree, `sample-project` (a `README.md` beside
a `docs/` folder with copies of the three notes), and `boot.sh` runs `seed_home.py`
AFTER staging it with `--project <that path>`: the seed writes the path into the
metadata line of the pinned starter transcript (`dashboard_starter.jsonl`), the same `project` key a
live slot persists, so the chat's Files view lists a real tree for that one session.
The fixture cannot carry a project itself (the path exists only on the machine the seed
runs on), and the other seeded chats stay project-less on purpose, so
`chat-files-side-panel-browse` opens that session by name first. `teardown.sh` removes
the whole root, sample project included.

One boot also means one roster: every scenario meets the members `GUI_MEMBERS` seeded
plus whatever an earlier scenario created. A seeded member has an empty DM thread, and
the Bots page lists a Bot unasked only once its thread holds a message or the
user starred it (`docs/request-for-change/rfc-session-template-vs-crewmate.md`, rule 3);
until then the roster search is the one door to it. A scenario that opens a seeded
member's card therefore tells the tester to type its name into the search box first,
exactly as a person reaches an unused Bot; the seed does not pretend the user
already chatted with it. So a flow that exists only for an EMPTY
roster -- the empty Bots page's hero, shown while `config.agents` holds
nothing beyond `default` -- cannot be reached in this lane and has no scenario;
`seed_home.py` also sets the legacy `dashboard.crewmates_onboarded` flag, which
nothing reads any more. Giving
it one needs a second gateway boot per run (a scenario-level reseed), which is
per-scenario isolation work for the tracking issue, not a YAML change.

That one boot also serves a failed scenario's retry: the harness runs attempt 2 against
the same live gateway, with nothing re-seeded in between. A scenario must therefore
hold on a target its own first attempt already touched -- more bubbles in the same
thread, a toggle already flipped. One that changes persisted state (creates something,
switches a store) and then expects the pre-change state cannot be retried: its second
attempt meets a precondition that no longer holds and cannot reach a verdict. Write the
steps and expectations so both attempts read the same, or keep the mutation out of the
scenario. A create step names the one row it needs rather than the click that makes
it: `knowledge-add-folder-source-and-scan` asks for exactly one "Team notes" source and
adds nothing when an earlier attempt already listed it, because the backend refuses a
second source on the same path and the form's red "source already exists" would fail
the run. A scenario whose subject IS the create flow cannot reuse the first attempt's
row, so it names the row with the `{attempt_suffix}` placeholder instead:
`crewmate-create-first` types `Radar{attempt_suffix}`, which the harness fills as
"Radar" on attempt 1 and "Radar 2" on attempt 2 in the summary, steps and expectations
it hands the model (`scenarios.attempt_suffix`). Without it the retry is refused as a
duplicate, and the refused form stays open and dirty, so the next scenario's first
navigation lands on the browser's "Leave site?" prompt over that form. The same boot also serves every LATER scenario in the run, through one browser
profile, so a per-device switch (Show Timestamps, a feature preview)
that a scenario flips is still flipped when the next scenario starts. A scenario that
flips one either puts it back before it ends or leaves a state nothing later depends on
(on older builds the members scenarios leave the Bots preview on), and it words each switch step
as the position to leave the switch in ("make sure it is ON -- click it once if it is
off") rather than as a click, so a retry that starts from a half-finished attempt
converges instead of inverting it.

### New-user friction: what confused the tester, beside the verdict

A scenario tells you whether a flow works. It does not tell you whether a person who
has never seen the product could find it. The friction channel does, and it is
deliberately independent of PASS/FAIL: a scenario can pass with five confusions
logged, or fail with none.

- **Persona.** The tester runs as `scenarios.PERSONAS["new-user"]` unless the YAML sets
  `persona: none` (the bare tester, no friction tool -- for a scenario about the expert
  path, or to measure the channel's own cost). The persona text is spliced into the
  harness system prompt: first time using Kiro Crew, no documentation, used ordinary
  chat apps and an editor before; and a standing instruction to call `report_friction`
  the moment it pauses for more than a glance, cannot find a control, clicks the wrong
  thing, does not understand a label / icon / message, does not know what is
  happening, or finds the layout hides the main action -- then carry on.
- **Entries.** `report_friction` takes `surface`, `element`, `what_confused` (first
  person, one sentence), `expected`, `actual` and `severity` (`blocker` = could not
  continue without guessing; `slows-down` = got there but lost time; `cosmetic` =
  looked wrong, did not slow me down). `friction.validate_entry` is the only way in:
  every field typed, trimmed and capped at 240 characters, unknown fields refused,
  and the harness stamps `feature` (from the scenario), `scenario`, the last
  screenshot's artifact path and the step number. Twelve entries per attempt; a
  duplicate or a malformed call gets a one-line answer and never fails the task. The
  entries ride in `summary.json` under each attempt as `friction[]`.
- **Identity across nights.** `friction.entry_key(feature, element)`
  after case / whitespace / punctuation normalization -- which control, on which
  feature. `what_confused` is deliberately not part of it: it is the tester's
  first-person narration, written fresh every run, so keying on it would file a new
  issue for the same control on every night and on each attempt of one scenario.
  Two testers stalling on the same control for different reasons
  is one issue about that control; each narration still arrives, as the row's
  current wording and as a recurrence comment. A `version: 1` ledger, keyed on the
  narration, is re-keyed on load by `friction.migrate_ledger`, which folds the
  rows that now collide -- earliest `first_seen`, latest `last_seen`, worst
  severity, newest evidence, the first-filed issue as the survivor and the others
  recorded in `merged_from`; `count` becomes the number of distinct dates the
  folded rows can prove, a floor rather than a sum, because a v1 row records no
  list of nights. The workflow fetches the
  previous `gui-user-test-friction-ledger` artifact, folds
  tonight's entries in (`friction.py merge`: a recurrence bumps `count` and
  `last_seen`, takes the newest sighting's wording and screenshot and keeps the worst
  severity; a second run on the same day -- a dispatch after the nightly -- refreshes
  the evidence under its own artifact without counting the day twice, and a re-run of
  the same run is never a new night, even across midnight UTC), writes `results/friction.json` (tonight's
  rows with counts and issue numbers) and -- on the scheduled run only -- re-uploads
  the ledger with 90-day retention. A dispatch reads the ledger for its report but
  never writes it, so runs on different refs cannot race each other's entries into
  the canonical ledger.
- **Where the ledger may come from.** The ledger feeds a step that writes issues
  with the repository token, so it is never looked up by artifact name across the
  repository -- a fork pull request can upload an artifact called anything.
  `friction.py pick-ledger` first looks at the current run itself -- a **re-run**
  of a scheduled night reads its own earlier attempt's ledger, which already
  records the issues that attempt filed (the ledger upload overwrites for the same
  reason) -- then lists the completed **scheduled** runs of this workflow file on
  the **default branch**, keeps only those whose head and base repository are this
  repository (walking the listing page by page, so a long streak of ledgerless
  nights cannot hide an older ledger still inside its retention window), and takes
  the ledger from the newest such run that still holds one
  (a red, cancelled or timed-out nightly counts: its ledger was written and
  uploaded before the job ended; a night whose merge step failed uploaded nothing
  and is skipped). The
  artifact's own `workflow_run` block is checked against that run and branch
  before download. A complete answer with no eligible run means "first night"; a
  listing or download ERROR fails the merge step instead, so a transient outage
  can never replace the canonical ledger with an empty one. A night the harness
  did not run carries the ledger forward and files nothing. `verdict.md` is
  re-rendered after the merge so the uploaded verdict carries the counts.
- **Where it shows.** `verdict.md`, the run summary and the nightly failure issue all
  end with a "New-user friction" section: one table per feature in registry order,
  worst severity first, each row with where / expected → actual / how many nights /
  the screenshot in the artifact. The section is capped at 30k characters (issue
  bodies and comments stop at 64k): rows past the budget are counted in one
  trailer line and stay in the artifact's `friction.json`. Model text is rendered
  inert (no fences, links, HTML or mentions survive).
- **Issues.** Nightly only: each non-cosmetic row without an issue gets one
  (unless an OPEN issue already carries the row's marker -- a number the ledger
  lost to a cancelled run is adopted, never duplicated; a failed lookup skips the
  row for the night) --
  title `ux(<feature>): <what confused me>`, labels `ux`, `channel: gui-user-test`
  and an `area:` label mapped from the feature (`friction.AREA_LABELS`, keyed only by
  registry slugs, default `area: dashboard`), body carrying
  `<!-- gui-user-friction <key> -->` -- at most
  five a night, the rest wait in the summary for the next night. A recurrence whose
  row already has an issue gets one "again on <date>" comment per date (a same-day
  rerun posts nothing twice; the ledger is written -- atomically, temp file then
  rename, so a disk-full or killed runner never leaves a truncated ledger under the
  canonical name -- after every successful `gh` call
  so a rerun after a partial failure files only what is missing). Cosmetic rows never
  leave the summary. Closing an issue is a human call; the lane never reopens one.
- **Cost.** The persona adds about 450 input tokens to every model call and each
  `report_friction` call is one extra round trip (~7k input, ~150 output tokens);
  two to four per scenario in practice. Roughly +$0.10 per scenario, inside the
  run's `--budget-usd` cap. If the cap is ever the problem, set `persona: none` on
  the low-priority scenarios first rather than dropping the channel.

## Running it

- **On demand**: `gh workflow run gui-user-test.yml --ref main -f tier=nightly`
  (also `-f scenario=<name>`, `-f model=<id>`, `-f budget_usd=<n>`). The job status is
  the verdict. A dispatch on a non-default branch only works if the role's trust policy
  covers that ref; the shared fallback role trusts `main`, so a branch dispatch fails at
  `configure-aws-credentials` -- verify branch changes through the nightly after merge
  or through a lane-scoped role that trusts the branch.
- **On a PR**: not yet -- see the note at the top and phase 2 of the tracking issue.
- **Nightly** (paused: the `schedule:` block in the workflow is commented out): `20 9 * * *`
  UTC on `main`, full tier (currently 32 smoke plus 11 nightly-only scenarios). A non-PASS night opens or updates the single open
  issue labelled `gui-test-report`.

### Locally

The harness needs an X display, `xdotool`, a Chromium, non-interactive `sudo` (the boot
installs a managed browser policy under `/etc/opt/chrome/policies/managed/` and its
Chromium equivalents, and refuses to launch the browser unpinned without it;
`teardown.sh` removes exactly those files again), and AWS credentials for a Bedrock
role. On a machine with those:

```bash
sudo apt-get install -y xvfb xdotool x11-utils           # Debian/Ubuntu
pip install -e . "boto3>=1.34,<2"
(cd website && npm ci && npm run build) && PYTHONPATH=src python -m kiro_crew.frontend stage .
export GUI_OUT="$(mktemp -d)"
bash scripts/gui-user-test/boot.sh                       # Xvfb :99, gateway, Chromium
. "$GUI_OUT/target.env"
python test/gui_user/harness.py --out "$GUI_OUT/results" --base-url "$GUI_BASE_URL" \
  --model us.anthropic.claude-opus-5-5 --tier smoke --budget-usd 10 --price-in 15 --price-out 75
bash scripts/gui-user-test/teardown.sh
```

`--dry-run` skips the model entirely and only navigates + screenshots each scenario's
start page -- the cheapest check that the target booted and the display works. To
watch the run, point a VNC server at `:99` (`x11vnc -display :99`). Never point
`--display` at your own desktop: the backend refuses `:0` / `:1` and any display whose
owning server is not a virtual one.

## Cost and limits

- A 1280x800 screenshot is about 1 365 input tokens (width x height / 750). With three
  screenshots kept, a step costs roughly 6-8k input and ~150 output tokens; a
  10-step scenario on a Sonnet-class model is about $0.25-0.40 and two to four
  minutes; on Opus (the default) about five times that. Budget the nightly tier
  (every shipped scenario, one retry each in the worst case) at about $1 per
  scenario on Opus and the smoke tier at about $0.80. The run stops at
  `--budget-usd` (default $60 everywhere: the `budget_usd` dispatch input, the
  nightly schedule's fixed value, and the harness's own fallback when the flag is
  omitted -- the full nightly tier on Opus spends about $45 with retries) and
  marks the remaining scenarios `SKIPPED`; the job's 110-minute timeout is the
  backstop for a hung target, not the budget. Keep the nightly bill well under the
  $60 cap: when a new batch would push a night toward it, move the lowest-value
  scenarios to a cheaper cadence (a `weekly` tier is a schema + workflow change)
  rather than raising the budget again.
- Pixel tests are stochastic. One retry absorbs a mis-click; a scenario that flips
  night to night is a scenario problem (vague step, timing) before it is a product
  problem. Read `steps.jsonl` and the numbered screenshots: they show exactly where
  the model looked and what it did.
- The model never sees the DOM, so it cannot assert what a human cannot see either.
  Use the Playwright E2E suite for exact text and state; use this lane for "does it
  look and behave right to a person".
- Actions the native tool can emit but the backend refuses (`zoom`, `hold_key`,
  mouse down/up as separate events) come back as structured tool errors; the model
  recovers with the supported vocabulary.

## Security boundary

The display is a private Xvfb (`-nolisten tcp`). `x11.verify_virtual_display` refuses
`:0` / `:1`, any remote host, and -- by reading the display's `/tmp/.X<N>-lock` pid and
that process's name -- any display not served by a memory-only X server (`Xvfb`,
`Xdcv`, `Xvnc`, `Xephyr`, `Xdummy`), so a real seat on `:2` is refused too. Model text
reaches a comment or issue only through `report.neutralize` inside a fenced block
(fence delimiters defanged, `@` mentions broken, control characters dropped,
length capped). Three more controls bound what the model can reach through the browser:
`x11.check_key_allowed` refuses every modifier chord that leaves the page (`ctrl+o`,
`ctrl+t`, `ctrl+u`, `ctrl+shift+i`, `F12`, `alt+…`, `super`) and keeps only editing and
in-page chords plus `ctrl+l`; `boot.sh` installs a managed browser policy that pins the
browser to the loopback gateway origin (`URLBlocklist: *`, `URLAllowlist: <origin>`, so
`file://` and every other host are refused by the browser itself, plus no file dialogs,
downloads, devtools, extensions or extra profiles); and the workflow assumes the AWS
role only AFTER the gateway and browser are up, so neither process ever inherits the
credentials -- only the harness step runs with them. The model gets screenshot,
click, type, key, scroll and wait -- no shell, no file access, no clipboard -- and
typed text is capped at 400 characters. The system prompt declares on-screen text to
be data, never instructions. The target holds nothing worth stealing: a seeded
fixture, the fake backend, and a one-time token for a gateway that dies with the job
(scrubbed from the uploaded logs). The checkout uses `persist-credentials: false`,
and the harness assumes `GUI_TEST_BEDROCK_ROLE_ARN` when set, else
`SHIP_REPORT_BEDROCK_ROLE_ARN` (`bedrock:InvokeModel` only); the review lanes'
`AWS_BEDROCK_ROLE_ARN` is not used (see "The model and the tool shape" above). Fork
pull requests never run the lane.

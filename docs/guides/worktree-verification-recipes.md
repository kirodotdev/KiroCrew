# Worktree verification recipes

These traces prove a Kiro Crew change against an isolated gateway running the
changed worktree. They do not touch the live gateway or its data home. Run them
from the worktree root after the normal build and test gates pass.

## Command availability

The pod lifecycle, packaged scenarios and diagnostic commands are on `main`. The
pod-e2e harness ships with the Dev Fleet app (its repository,
`KiroCrewCaptain/kirocrew-app-dev-fleet`), which links its skills into the data
home's `skills/dev-fleet/` once the app is enabled:

- `kirocrew pod scenarios [--json]`
- `kirocrew pod up/down/ls/status/logs/prune/api`
- `$KIROCREW_HOME/skills/dev-fleet/pod-e2e/scripts/pod-e2e.sh` (`~/.kiro/crew` when
  `KIROCREW_HOME` is unset)

`kirocrew pod api` prints a stable JSON object with `name`, `method`, `path`,
`status`, `ok`, and `body`. It permits `GET` and `HEAD` by default; `POST`,
`PUT`, `PATCH`, and `DELETE` require `--allow-write`. It mints the selected
pod's dashboard token internally, so do not add a `token` query parameter. If an
older installed CLI lacks the verb, update that installation before using these
recipes:

```bash
kirocrew pod --help | grep -qw api || {
  echo "This recipe requires a current Kiro Crew installation with pod api" >&2
  exit 1
}
```

The packaged scenarios are the agent's **native seeding vocabulary**:
`kirocrew pod scenarios` prints each name plus its description, and that listing
— not this guide — is the authoritative inventory. Use the smallest scenario
that establishes the state under test. The fixture job names asserted below are
owned by [`minimal/crons.json`](../../src/kiro_crew/tests_fixtures/minimal/crons.json).

A new scenario earns its place with two things in one PR: a **named debugging or
verification use case** in its `fixture.yaml` description (the state it pins and
why an agent would seed it), and a **proving test** that pins the fixture's
design point so drift turns a build red. A checked-in recipe is not a
precondition: scenarios exist precisely so agents can seed known states natively
at debug time instead of designing fixtures on the spot.

Some states are not reachable by authoring a few more rows, and those are the
ones worth a scenario. History paging is the worked example: the slot-detail
fast path answers `has_more=false` unless a session has size-rotated `archive/`
segments, and rotation only happens once a transcript outgrows a 10 MiB budget,
so every scenario built from a handful of messages leaves "load earlier"
structurally unreachable. Seed `sessions-long-history` for anything on that
seam - it ships one pinned session whose oldest 120 rows sit below a real
rotation boundary, so the initial slot load answers `has_more=true` with a
cursor that pages into the archive. Its archive segment is real
`ConversationLog` rotation output rather than authored bytes; regenerate it by
driving the writer as its `fixture.yaml` describes, and do not hand-edit the
JSONL.

## Find the verification surface without searching the repository

Start at [`../feature-map/README.md`](../feature-map/README.md). Its row for a
user-facing feature gives the page, backend handler, and HTTP endpoint. That is
the trace from the product surface to the assertion target; do not rediscover it
with a repository-wide search.

For example, the **Schedule** row maps the schedule page to
`handlers/cron.py` and `GET /api/crons`. The backend recipe below therefore
asserts that endpoint against the `minimal` scenario, which contains one active
and one paused cron.

## Recipe 1: prove a backend change

This concrete trace proves the Schedule read path. Change only `PATH` and the
`jq` assertion when the feature-map row for your change names a different
endpoint.

```bash
set -euo pipefail
WT="$(basename "$PWD")"
PATH_TO_ASSERT=/api/crons

kirocrew pod scenarios
kirocrew pod --help | grep -qw api || {
  echo "This recipe requires a current Kiro Crew installation with pod api" >&2
  exit 1
}

HANDLE="$(kirocrew pod up "$WT" --seed minimal --json)"
trap 'kirocrew pod down "$WT"' EXIT
printf '%s\n' "$HANDLE" | jq -e --arg wt "$WT" '
  .name == $wt and
  .status == "up" and
  (.base_url | startswith("http://127.0.0.1:"))
' >/dev/null

RESPONSE="$(kirocrew pod api "$WT" GET "$PATH_TO_ASSERT")"
printf '%s\n' "$RESPONSE" | jq -e '
  .status == 200 and
  .ok == true and
  ([.body.jobs[].name] | sort) ==
    (["daily minimal fixture ping", "paused weekly recap"] | sort)
' >/dev/null

kirocrew pod down "$WT"
trap - EXIT
```

This asserts all of the following:

1. the isolated gateway started from this worktree and returned its loopback
   `base_url`;
2. the feature-map endpoint answered HTTP 200 through `pod api`;
3. the handler read the seeded pod home rather than an empty or live data home;
4. `pod down` reclaimed the isolated home.

A successful boot without the `jq` API assertion is not backend verification.

## Recipe 2: prove a frontend change

The Dev Fleet app's pod-e2e skill (`skills/dev-fleet/pod-e2e/SKILL.md` in the data home)
owns the harness flags, manifest syntax, authenticated Playwright context, and
artifact contract. Follow that skill for harness details. This recipe adds the
worktree-specific proof delta: a seeded boot, a passing verdict assertion, and
non-empty screenshot evidence. Use `--no-suppress-first-run` only when the
changed surface includes onboarding or another first-run overlay.

```bash
set -euo pipefail
WT="$(basename "$PWD")"
HARNESS="${KIROCREW_HOME:-$HOME/.kiro/crew}/skills/dev-fleet/pod-e2e/scripts/pod-e2e.sh"
ARTIFACT_DIR="$HOME/.kirocrew-pods/.e2e-artifacts/$WT"

HANDLE="$(kirocrew pod up "$WT" --seed rich --json)"
trap 'kirocrew pod down "$WT"' EXIT
printf '%s\n' "$HANDLE" | jq -e '
  .status == "up" and (.base_url | startswith("http://127.0.0.1:"))
' >/dev/null

bash "$HARNESS" "$WT"
# Onboarding or another first-run overlay changed? Run this instead:
# bash "$HARNESS" "$WT" --no-suppress-first-run

jq -se '
  any(.[]; .phase == "smoke" and .status == "pass") and
  all(.[]; .status == "pass")
' "$ARTIFACT_DIR/verdict.jsonl" >/dev/null
test -s "$ARTIFACT_DIR/fe-smoke.png"

kirocrew pod down "$WT"
trap - EXIT
printf 'Evidence: %s\n' "$ARTIFACT_DIR/fe-smoke.png"
```

The built-in smoke phase proves the authenticated SPA shell, not the changed
feature. A feature-specific frontend change also needs the branch-local
Playwright assertion and screenshot described by the pod-e2e skill. Inspect the
resulting image before using it as PR evidence; a green verdict with a stale or
unrelated frame is not proof.

### Desktop-shell surfaces: the menu, its captions, the window chrome

The recipe above photographs the web app. Electron draws the application menu,
the menu popups and the native frame outside any web page, so neither a pod nor
the browser-only `website/scripts/capture-*.mjs` scripts can reach them. Use
`website/scripts/capture-electron-shell.mjs` for those: it launches real Electron
through Playwright's `_electron` driver and grabs an X screen, so the menu
frame lands in the picture.

```bash
npm ci --prefix website/electron        # once: installs the Electron binary
node website/scripts/capture-electron-shell.mjs
```

`npm ci` fetches the binary in its postinstall, but an npm that gates lifecycle
scripts (npm 12 does by default) installs the package without it. The harness then
refuses at start and prints the one command that repairs it, which is also the
command to run up front if lifecycle scripts are off where you work:

```bash
node website/electron/node_modules/electron/install.js
```

No `xvfb-run` and no `DISPLAY`: the harness starts its own Xvfb, lets Xvfb bind a
free display number and report it back, and ignores an exported `DISPLAY`. That is
deliberate and there is no flag to change it, because a grab has to take a whole
screen - a menu popup is its own window - so the screen it takes must be one that
holds nothing else. With no Xvfb binary on `PATH` (or `XVFB_BIN`) the run refuses
rather than shooting on whatever display is there. The screen size is the harness's
own, and each written file is cropped to the harness window's rectangle, so no
pixel from anything else can reach it.

It writes `electron-shell-window.png` and `electron-shell-menu-<id>.png` under
`OUT_DIR`. Two runs on an unchanged tree produce byte-identical files, so a diff
of the pair reports only what the change did.

The shot is evidence rather than decoration because the script does not build the
menu it photographs. It reads the menu back out of the running app and refuses to
take any picture unless the caption the caller declared is the caption the app
actually holds, which is what `--expect-item`, `--expect-accelerator` and
`--expect-register-accelerator` declare. `website/src/test/electronShellEvidence.test.ts`
covers that refusal.

Two limits are worth knowing before it is quoted as proof. Window decorations
belong to the window manager and the harness's Xvfb runs none, so the window is
undecorated there - the menu bar is Electron's own and is always present.
And macOS's menu bar belongs to the system: `--platform=darwin` renders the macOS
menu template in a popup, which shows the items and which of them carry a chord,
but the modifier names are drawn by the Linux toolkit (`CmdOrCtrl` prints as
`Ctrl`).

The harness is not wired into any CI lane. It needs an Xvfb binary and an Electron
binary that the `website` install does not fetch, and none of its capture-script
siblings run in CI either.

## Recipe 3: drive an agent inside the pod

The existing routes and payloads are:

| Operation | Route | Payload |
|---|---|---|
| Create | `POST /api/session-control/create` | optional `title`, `agent`, `folder_id` |
| Fork | `POST /api/session-control/fork` | optional `source`, `title`, `folder_id`, integer `at_message_index`; the child carries the source's transcript |
| Send | `POST /api/session-control/send` | required `target`, `message` |
| Read | `GET /api/session-control/read` | query `target`; optional integer `limit`, `since` |
| Stop | `POST /api/session-control/stop` | required `target` |
| Close | `POST /api/session-control/close` | required `target` |

The create response returns the new session key as `body.target`. Send returns
`body.started`; read returns `body.running`, `body.next_since`, and
`body.messages`.

**This recipe is not executable through `pod api` as currently implemented.**
The session-control routes require a validated `X-Internal-Secret` and identify
the caller from `X-Session-Key`. `pod api` sends a dashboard query token and has
no caller-session option. A live probe returns HTTP 403 with
`code: internal_secret_required`; even adding internal authentication alone
would leave create without a caller workspace. Do not claim that an agent was
driven through `pod api` until both requirements have a supported interface.

The intended trace below records the exact routes and bodies, but the first
request is expected to fail under the current implementation. It is kept here as
the acceptance trace for closing that compatibility gap, not as a green recipe:

```bash
set -euo pipefail
WT="$(basename "$PWD")"

CREATED="$(kirocrew pod api "$WT" POST /api/session-control/create \
  --data '{"title":"cron verification agent"}' --allow-write)"
TARGET="$(printf '%s\n' "$CREATED" | jq -er \
  '.status == 200 and .body.ok == true and .body.target')"

SENT="$(kirocrew pod api "$WT" POST /api/session-control/send \
  --data "$(jq -nc --arg target "$TARGET" \
    --arg message 'list my cron jobs' '{target:$target,message:$message}')" \
  --allow-write)"
printf '%s\n' "$SENT" | jq -e \
  '.status == 200 and .body.ok == true and (.body.started | type == "boolean")' \
  >/dev/null

while :; do
  READ="$(kirocrew pod api "$WT" GET \
    "/api/session-control/read?target=$TARGET&limit=20")"
  printf '%s\n' "$READ" | jq -e '.status == 200 and .body.ok == true' >/dev/null
  [ "$(printf '%s\n' "$READ" | jq -r '.body.running')" = false ] && break
  sleep 1
done
printf '%s\n' "$READ" | jq -e '
  any(.body.messages[];
      .role == "assistant" and
      (.content | ascii_downcase | contains("cron")))
' >/dev/null

kirocrew pod api "$WT" POST /api/session-control/stop \
  --data "$(jq -nc --arg target "$TARGET" '{target:$target}')" \
  --allow-write >/dev/null
kirocrew pod api "$WT" POST /api/session-control/close \
  --data "$(jq -nc --arg target "$TARGET" '{target:$target}')" \
  --allow-write >/dev/null
```

The acceptance assertion is not merely that send returned 200: read must show
an assistant reply about cron jobs, and close must archive the temporary
session. `stop` is a safe no-op if the reply already finished.

## Recipe 4: diagnose and reclaim

Use the non-destructive views first:

```bash
set -euo pipefail
WT="$(basename "$PWD")"

kirocrew pod ls
STATUS="$(kirocrew pod status "$WT" --json)"
printf '%s\n' "$STATUS" | jq -e --arg wt "$WT" \
  '.name == $wt and .status == "up" and (.health == 200 or .health == 401 or .health == 403)' \
  >/dev/null
kirocrew pod logs "$WT" --lines 100
kirocrew pod prune --dry-run --json | jq .
```

`pod ls` distinguishes running pods from orphaned pod homes. `pod status`
asserts that this named pod is active and that its own gateway answered the
health probe. `pod logs` shows the last 100 service lines. `pod prune --dry-run`
classifies bulk-reclaim candidates without deleting anything.

Reclaim one known pod with the same stop-drain-delete-verify path used by every
recipe:

```bash
kirocrew pod down "$WT"
```

After reviewing the dry-run, reclaim orphaned homes older than the default three
days with:

```bash
kirocrew pod prune
```

Use `kirocrew pod prune --all` only when every reported orphan should be
removed regardless of age. Reclamation is destructive to the isolated pod home,
so keep a fresh crash home until its logs and sessions are no longer needed.

## Recipe 4b: fake a spent usage limit and a usage answer

Three test doubles show the usage-limit paths with no real account and no spent
limit. Unset, none changes anything.

| Variable | The file holds | What changes |
|---|---|---|
| `KIROCREW_BUNDLED_KAS_DIR` | a fake KAS engine root (a directory) | the pod's KAS chats run the packaged fake ACP backend instead of the engine; `pod up` refuses a root the pod's gateway would not run (no complete engine for the checkout's pin, or another engine found first) |
| `KIROCREW_FAKE_ACP_SCRIPT` | a reply script for the packaged fake ACP backend ([scripted-test-model](../../src/kiro_crew/docs/scripted-test-model.md)) | the first chat turn of each session fails with the script's JSON-RPC `error` object, over the real ACP transport |
| `KIROCREW_DEV_FAKE_USAGE_FILE` | one GetUsageLimits body | the credit refresh reads it through the real mapping, with no credential or network call ([`usage_limit_dev_fakes.py`](../../src/kiro_crew/usage_limit_dev_fakes.py)); ignored, with a warning, unless `KIROCREW_HOME` is an isolated home, which a pod always is |

[`test/usage_limit_fakes.py`](../../test/usage_limit_fakes.py) is the one place
the fake bodies live, built from
[`usage_limit_contract.py`](../../src/kiro_crew/usage_limit_contract.py). Its
`write` command writes `kas-402-script.json` (the KAS 402,
`data.errorType: UsageLimitReachedError`, with no window and no reset),
`window-402-script.json` (the same, carrying `WINDOW_LIMIT_EXCEEDED`),
`usage-today.json` (no windows), `usage-windows.json` (a spent "5-hour limit" and a
"Weekly limit" on the plan pool) and `usage-amounts.json` (those windows with USD
amounts). It also writes `engine`, a fake KAS engine root
([`fake_kas_engine.py`](../../src/kiro_crew/testing/fake_kas_engine.py)) whose
chats run the fake backend, so the turn runs on no model. The credit refresh
publishes a reading only for a signed-in account, so the recipe puts a
placeholder sign-in in the pod's own home; it never leaves that home and no
request uses it. Run it from a worktree that has no pod and no pod home: the
block stops before `pod up` when one exists, so it never touches an existing
pod, and it removes only the pod it created.

```bash
set -euo pipefail
WT="$(basename "$PWD")"
POD_HOME="$(.venv/bin/python -c 'import sys; from kiro_crew.pod.config import PodConfig; print(PodConfig.load().home_dir(sys.argv[1]))' "$WT")"
if [ -e "$POD_HOME" ]; then
  echo "A pod home exists for $WT ($POD_HOME); use a fresh worktree for this recipe." >&2
  exit 1
fi
FAKES="$(mktemp -d)"
.venv/bin/python test/usage_limit_fakes.py write "$FAKES"

kirocrew pod up "$WT" --seed minimal \
  --env KIROCREW_BUNDLED_KAS_DIR="$FAKES/engine" \
  --env KIROCREW_FAKE_ACP_SCRIPT="$FAKES/kas-402-script.json" \
  --env KIROCREW_DEV_FAKE_USAGE_FILE="$FAKES/usage-windows.json"
trap 'kirocrew pod down "$WT"' EXIT
.venv/bin/python -c 'import pathlib, sys; from kiro_crew.testing.fake_kas_engine import seed_placeholder_sign_in; seed_placeholder_sign_in(pathlib.Path(sys.argv[1]))' "$POD_HOME"

# The usage answer: the fake body's two windows reach the endpoint, with no
# monthly credit fields beside them.
kirocrew pod api "$WT" POST /api/sessions/usage/refresh --allow-write | jq -e '
  .status == 200 and ([.body.usage.windows[].name] == ["5-hour limit", "Weekly limit"])
  and (.body.usage | has("credits_used") | not)
' >/dev/null
```

For the 402, send any message in a new chat in the pod's dashboard
(`kirocrew pod status "$WT" --json` gives its URL): the turn ends on the error,
and the next message in that chat gets the fake's ordinary reply. Use
`usage-today.json` for the monthly reading and `usage-amounts.json` for money. A `pod up` without those `--env` entries
clears them: the turn ends on the reply, and the refresh answers
`available: false`.

## Recipe 5: the scenario phase

The recipes above prove one worktree by hand. The scenario phase is the same
proof, automated: `test/e2e/scenarios/` boots ONE pod through the verbs used
above and drives five user-visible flows against it.

| Scenario | What it proves |
|---|---|
| `test_settings_save.py` | A setting written through the API survives a gateway restart. |
| `test_cron_fire.py` | A cron created through the API fires and records a run. |
| `test_subagent_spawn.py` | One agent turn completes, with its tool call, against the packaged fake ACP backend. |
| `test_service_install_dry_run.py` | The rendered host service definition captures `KIROCREW_PORT` and never the pod's throwaway home. |
| `test_wheel_install.py` | The built wheel installs into a clean venv and `kirocrew --version` plus `kirocrew doctor` answer. |

Run the phase from the worktree you are proving:

```bash
KIROCREW_E2E_SCENARIOS=1 \
  .venv/bin/python -m pytest -v -p no:cacheprovider -o addopts= \
  -n0 --timeout=600 test/e2e/scenarios/
```

Add `KIROCREW_E2E_REQUIRE=1` when you need a verdict rather than a
best-effort run: it turns every precondition skip into a failure, so a missing
venv, an unbuilt SPA bundle or a host with no pod backend cannot read as a pass.
That is the setting the nightly job uses. Each file also runs alone, so
`pytest ... test/e2e/scenarios/test_cron_fire.py` is a valid single check.

Three preconditions, all of them the same ones the recipes above need. The
worktree must have `.venv/bin/kirocrew`, because a pod boots the CHECKOUT's own
binary and the suite refuses to fall back to the host's installed build. It must
have a built `src/kiro_crew/static/dist`. And the host must be able to run pods
at all, which the suite asks through the pod's own `runtime.require_backend()`
rather than testing the platform itself.

The suite runs on a hermetic pod plane (its own roots, unit prefix and port
band), so it can never touch or reclaim your real pods. Its plane root is chosen
SHORT deliberately: a pod's private dashboard socket lives at
`<pod home>/dashboard-<port>.sock`, and a path over the AF_UNIX limit makes the
gateway fall back to TCP-only, after which every `kirocrew pod api` call refuses
correctly and permanently while the pod still answers health.

CI runs this phase nightly on Linux, macOS and Windows. A pull request also runs
it on Windows when it carries the `ci:pod-scenarios` label before its push, or
touches `src/kiro_crew/pod/**` or `test/e2e/scenarios/**`.
See [../ci/e2e-gate.md](../ci/e2e-gate.md) for that job.

## Restarting a harness-owned gateway

`spawn_feature_gateway` handles expose `restart()`. It shuts down only the
process tree owned by that live harness context, refuses if teardown cannot be
confirmed, then returns a new handle for a new gateway process using the same
isolated data and agent-spec homes. It does not reseed configuration or replace
memory bindings. The context manager cleans up the final process and home;
a handle used after context exit cannot restart anything.

The private workflow E2E uses this operation to reload the original run and
replay a subtree after a real process restart. That scenario still requires
actual namespace support and cannot substitute mocked proof or ownership checks.
The separate gateway restart smoke checks process supervision and V1 replay;
it is not private-memory isolation evidence.

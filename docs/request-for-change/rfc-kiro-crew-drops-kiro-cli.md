---
title: Kiro Crew runs only its own KAS engine and drops kiro-cli
summary: "Nothing built; it changes no code. Records the maintainer decision of 2026-12-17 that every Kiro session runs Kiro Crew's own KAS engine and sign-in and the Kiro CLI harness is removed, in four phases (bundle route stops calling kiro-cli, images stop installing it, no relay fallback, harness removed). Decision entry: [2026-12-17](../decisions/2026-12-17-kiro-crew-runs-only-its-own-kas-engine-and-drops-kiro-cli.md). Tracks [#21843](https://github.com/kirodotdev/KiroCrew/issues/21843). Verified at `b7ea2d9db8`."
status: accepted
author: bolichen97
created: 2026-12-17
last-audited: 2026-12-17
audited-at: b7ea2d9db8
doc-pr: null              # filled when the doc PR opens
implementation-prs: []
tracking-issues: [21843]
supersedes: []
superseded-by: []
---

# RFC: Kiro Crew runs only its own KAS engine and drops kiro-cli

- Status: accepted. This records the maintainer decision of 2026-12-17
  (@bolichen97) that Kiro Crew stops depending on kiro-cli: every Kiro session
  runs Kiro Crew's own KAS engine with Kiro Crew's own sign-in, and the Kiro CLI
  harness is removed. The decision record is
  [2026-12-17](../decisions/2026-12-17-kiro-crew-runs-only-its-own-kas-engine-and-drops-kiro-cli.md).
  Nothing is built yet; this document changes no code.
- Audit: every claim about main below was checked at `b7ea2d9db8`.

## Summary

Kiro Crew today carries two ways to run Kiro: its own KAS engine (the bundle
route) and kiro-cli (the Kiro CLI harness, plus the KAS relay
`kiro-cli acp --agent-engine v3`). This RFC removes the second. The work is four
changes, shipped in order: stop the remaining kiro-cli calls on the bundle route,
stop installing kiro-cli in every image and cloud recipe, stop falling back from
KAS to the kiro-cli relay, then delete the Kiro CLI harness. A config that saved
`agent.acp_backend: "kiro"` keeps working: it resolves to KAS and the user is
told once.

## Motivation

### Two engines, two sign-ins

`src/kiro_crew/acp/kas_route.py` (module docstring, `resolve_kas_route`) picks a
route per KAS spawn from seven ordered rules. Three of them exist only because
kiro-cli might be present: rule 2 keeps a stored Kiro CLI pick on the relay,
rule 4 moves off the relay only when kiro-cli's own sign-in is proven absent,
and rule 5 makes the relay the default. `src/kiro_crew/acp/kas_build_default.py`
(module docstring) states the consequence: "kiro-cli's sign-in is never copied:
a host signed in to kiro-cli and not to Kiro Crew stays on kiro-cli until
someone signs in to Kiro Crew." The same user can therefore be signed in to one
engine and not the other, and the dashboard, `kirocrew doctor` and the sign-in
prompts each have to say which one a given chat used.

The Kiro CLI harness itself is a second, parallel launch path. On main it is
`src/kiro_crew/acp/harness/kiro.py` (296 lines) plus four top-level modules,
`src/kiro_crew/kiro_cli.py` (1358 lines), `kiro_cli_bundle.py` (271),
`kiro_cli_path_probe.py` (218) and `kiro_cli_workspace_trust.py` (351): 2494
lines (`wc -l`). Its runtime id `ACP_BACKEND_KIRO` (`""`, defined in
`src/kiro_crew/agent_sdk/backends.py`) is referenced 273 times across 86 files
under `src/kiro_crew/` (`grep -rn 'ACP_BACKEND_KIRO\b'`).

### kiro-cli releases break Kiro Crew

Kiro Crew does not control when kiro-cli changes. The 2026-10-28 decision
(`docs/decisions/2026-10-28-a-kiro-cli-choice-runs-on-kas.md`) exists because
kiro-cli switched a bare `kiro-cli acp` to its v3 engine and removed v2, while
Kiro Crew was still driving it as the v2 harness. `KIRO_SELECTION_BACKEND` in
`src/kiro_crew/agent_sdk/backends.py` and `confirm_kiro_cli_offers_kas` carry
the probe that decides at runtime which engine a stored Kiro CLI pick gets.
The KAS engine, by contrast, is pinned by Kiro Crew: `KAS_PIN_VERSION` in
`src/kiro_crew/acp/kas_pin.py` names one engine release and its Node, verified
by sha256 before install, and moves only when Kiro Crew moves it.

### Payload

`docs/build/desktop-app.md` ("bundling is off") records kiro-cli as "the largest
single payload: ~250 MB of the macOS universal update zip, within ~50 MiB of the
1 GiB Squirrel cliff, 100-200 MB on every other platform" when a desktop build
opts in with `BUNDLE_KIRO_CLI=1`. The same page gives the download sizes the
build fetches: ~375 MB macOS DMG, ~165 MB Linux zip, ~385 MB Windows MSI for
kiro-cli 2.37.1 (`packaging/kiro-cli-version`). Every image and cloud recipe
still installs kiro-cli unconditionally: `docker/Dockerfile` (the kiro-cli step),
`src/kiro_crew/crew_image/runtime/Dockerfile` (`kirocli-${KIRO_ARCH}-linux.tar.xz`),
and `src/kiro_crew/cloud/templates/kirocrew-ec2.yaml` (UserData, "installing
kiro-cli", the 2.37.1 musl zip).

### Remaining kiro-cli calls on the bundle route

Issue [#21843](https://github.com/kirodotdev/KiroCrew/issues/21843) lists the
calls that still spawn kiro-cli even when the session runs Kiro Crew's engine.
On `b7ea2d9db8` they are:

| kiro-cli call | Site on main |
|---|---|
| `whoami` (credit pill identity) | `src/kiro_crew/dashboard/handlers/sessions_parts/usage_scrape.py` (module docstring, the `whoami` fetch) |
| `whoami` (cloud login target) | `src/kiro_crew/cloud/login_target.py` (`parse_whoami_output` and its fetch) |
| `whoami` (doctor) | `src/kiro_crew/cli_doctor_parts/host_probes.py` (`_kiro_cli_signed_in`) |
| `--list-models` (model picker) | `src/kiro_crew/dashboard/handlers/agents.py` (the `--list-models` catalog and its sandbox wrap) |
| `update` | `src/kiro_crew/cli_server_update.py` (the optional kiro-cli update step, `kiro_cli_runs_anywhere`) |
| `--version` probes | `src/kiro_crew/kiro_cli.py`, `src/kiro_crew/diagnostics.py` |

## Goals

1. Every Kiro session runs Kiro Crew's own KAS engine, signed in with Kiro
   Crew's own sign-in. No code path spawns kiro-cli.
2. No image, chart or cloud recipe installs kiro-cli.
3. A saved `agent.acp_backend: "kiro"`, a Bot pin `agents.<name>.acp_backend:
   "kiro"` and a workflow step `backend="kiro"` keep starting sessions: they
   resolve to KAS, and the user is told once.
4. The Kiro CLI harness and its build paths are deleted, not left dormant.

## Non-goals

- The internal edition's central-policy ceiling fetch. It ships from a separate
  package and is changed there.
- Live validation of the Builder ID, IAM Identity Center and External IdP
  sign-ins through Kiro Crew's own sign-in. `docs/system-specs/modules/kas-auth.md`
  ("Validation status") tracks it; it needs real accounts and is a precondition
  of phase 4, not part of this document.
- The other harnesses (Claude, Codex, OpenCode and the rest). They are untouched.
- Porting KAS to hosts its pin does not publish (see "Known cost").
- The engine pin itself, which is already in place (`acp/kas_pin.py`).

## Design

Four phases, each its own pull request, in this order. Each phase leaves main
releasable.

### Phase 1: the bundle route stops shelling out to kiro-cli

Each site in the table above answers from what Kiro Crew already owns:

- Identity (`whoami`): Kiro Crew's sign-in, read through
  `src/kiro_crew/acp/kas_host_auth.py` and `kirocrew kas whoami`
  (`_whoami` in `src/kiro_crew/cli_kas_login.py`), and
  `vault_identity` in `src/kiro_crew/agent_sdk/kas_model_catalog.py`.
- Models (`--list-models`): the engine's ACP `session/new` reply, read by
  `catalog_rows_from_session` in `src/kiro_crew/agent_sdk/kas_model_catalog.py`.
- Update: nothing to update; the engine moves with `KAS_PIN_VERSION`.
- Version probes: the installed engine and Node versions the pin records.

Exit criteria: with no `kiro-cli` on `PATH` and Kiro Crew signed in, the
dashboard shows the identity, the credit pill and the model list, `kirocrew
doctor` names the engine version, and `kirocrew server update` prints nothing
about kiro-cli. A test asserts no subprocess argv on those paths names
`kiro-cli`.

### Phase 2: images and cloud recipes stop installing kiro-cli

`docker/Dockerfile`, `docker/compose.yaml`, `docker/entrypoint.sh`, the Helm
chart under `deploy/helm/kiro-crew/`, the cloud recipes
(`src/kiro_crew/cloud/ec2.py`, `cloud/templates/kirocrew-ec2.yaml`,
`cloud/fargate/taskdef.py`, `cloud/microvm/recipe.py`) and the crew image
(`src/kiro_crew/crew_image/runtime/Dockerfile`,
`crew_image/scripts/build_crew_base_image.sh`, the supervisor's
`kiro_login.py`) install and sign in to the KAS engine instead. The images stage
the engine (today opt-in behind `BUNDLE_KAS`, "adds about 370 MB" per
`docker/Dockerfile`), so the kiro-cli download they drop is replaced, not
added to.

The remote sign-in in `src/kiro_crew/cloud/login.py` drives
`kirocrew kas login|whoami|logout` only on the bundle route and
`kiro-cli login|whoami|logout` on every other route; the choice is made on the
box by `route_prelude` in `src/kiro_crew/cloud/login_vault.py`. Its kiro-cli
branch goes in this phase.

Exit criteria: each image builds with no `kirocli-*` download, starts a chat and
signs in with `kirocrew kas login`; the cloud sign-in flow in
`src/kiro_crew/cloud/login.py` writes Kiro Crew's sign-in, not kiro-cli's.

### Phase 3: KAS never falls back to the kiro-cli relay

`resolve_kas_route` returns the bundle route on every spawn. Rules 2, 4 and 5
and the relay half of rule 1b are removed, as is the first-switch fallback in
`src/kiro_crew/acp/kas_build_default.py` (`ENGINE_FALLBACK_NOTICE`, the
"runs on kiro-cli once" path). A host with no usable Kiro Crew sign-in gets the
Kiro sign-in prompt, never `kiro-cli login`. `agent.kas_bundle` stops being a
route switch; a saved value is read and ignored, so no config is refused.

Exit criteria: on a host where kiro-cli is installed and signed in and Kiro
Crew is not, a KAS chat asks for the Kiro sign-in and does not start kiro-cli.

### Phase 4: the Kiro CLI harness is removed

Deleted: `src/kiro_crew/acp/harness/kiro.py`, the `kiro_cli*.py` modules, the
`BUNDLE_KIRO_CLI` desktop path and its `packaging/kiro-cli-version` and
`packaging/kiro-cli-sha256` pins, the skill-view aliases and `cli.json` effort
overlay the 2026-10-28 decision kept for the v2 harness, and Kiro CLI as a
selectable row in Settings, Agent Harness. `ACP_BACKEND_KIRO` stops being a
launchable backend. Harness identity stays positive throughout
(`is_kiro_backend`, `== ACP_BACKEND_KAS`); no call site may express "Kiro" as
the absence of another harness while the references are removed
([harness-parity](../system-specs/modules/harness-parity.md)).

Entry condition: phases 1 to 3 are on main and the sign-in validation named
under Non-goals has passed for all four identity types.

Phase 4 lands in two parts. 4a makes the harness unreachable: Kiro CLI leaves
the selectable set and the governance floor, every stored or requested
`"kiro"` resolves to KAS, the policy id is aliased, the gateway's kiro-cli
start-up probe and the CLI's verdict probe are gone, and the Agent Harness
panel lists no Kiro CLI row. 4b deletes the code 4a leaves unreachable
(`acp/harness/kiro.py`, the client's kiro-cli launch arm, `kiro_cli*.py`, the
`KIROCREW_KIRO_BIN` test seam the offline tests and the scripted test model
still use) together with the tests that drive it; the exit criteria below are
4b's.

Exit criteria: `git grep -n 'kiro-cli' src/kiro_crew` returns only the
migration notice and the stored-value reader; no subprocess argv names
`kiro-cli`.

## Migration

- **Stored Kiro CLI picks.** `backend_from_stored` in
  `src/kiro_crew/agent_sdk/backends.py` keeps reading `"kiro"` and resolves it
  to KAS, for `agent.acp_backend`, a Bot's `agents.<name>.acp_backend` and a
  workflow step's `backend=`. The config file is not rewritten. The dashboard
  shows a one-time notice. (Superseded: the one-click save of `kas` was removed in
  the removal PR. `agent.sandbox` is not carried over from kiro-cli's sandbox
  either: an `off` session stays `off` on a Mac with kiro-cli installed
  (`2026-12-19-a-macos-sandbox-off-stays-off-on-kas.md` in `docs/decisions/`).)
- **kiro-cli sign-in.** It is not copied, as today. A user who only signed in
  to kiro-cli signs in to Kiro Crew once; the sign-in prompt says so.
- **kiro-cli state.** Kiro Crew stops reading and writing kiro-cli's files
  (`~/.kiro/agents` specs it wrote for the v2 harness, `cli.json`). It deletes
  nothing the user owns.
- **Governance.** A policy that names the backend `"kiro"` (`POLICY_ID_KIRO`)
  is read as naming `"kas"` (open question 1, settled). KAS is the floor in
  every build; outside LTS an explicit deny of it removes it.

## Known cost

KAS runs where its pin publishes a build. `KAS_PIN_ENGINE_PLATFORMS` and
`KAS_PIN_NODE_BUILDS` in `src/kiro_crew/acp/kas_pin.py` list `linux-x64`,
`linux-arm64`, macOS and `win32-x64`; `_host_arch` in
`src/kiro_crew/acp/kas_bundle.py` raises `KasHostUnsupported` for any other
architecture, and `KAS_PIN_GLIBC_FLOORS` holds Linux to glibc 2.26 (the AL2 pin)
or 2.28. kiro-cli ships a musl build that the EC2 template and the arm64 image
install today. After phase 4 these hosts have no Kiro harness:

- Alpine and other musl Linux.
- Windows on ARM (no `win32-arm64` Node build in the pin).
- Linux with glibc below 2.26.

They keep every other harness. `kirocrew doctor` and the install error
(`host_unsupported_message` in `src/kiro_crew/acp/kas_engine_install.py`)
already name the reason and offer no retry.

## Backward compatibility

A saved config, Bot or workflow that names `"kiro"` keeps starting sessions
(Migration). What changes for the user: the session runs Kiro Crew's engine
instead of kiro-cli, a Kiro sign-in kept only by kiro-cli must be redone once,
kiro-cli `--agent` specs and MCP settings kept only in kiro-cli's own files stop
applying, and the hosts under Known cost lose Kiro.

Two carry-overs keep an install that used Kiro CLI signed in. A `KIRO_API_KEY`
the gateway starts with signs Kiro Crew's engine in while
`agent.kas_api_key_sign_in` is not set in `config.json`; a saved value wins
(`2026-12-19-a-kiro-api-key-signs-in-an-install-that-used-kiro-cli.md` in `docs/decisions/`).
The remote MCP sign-ins kiro-cli's v2 engine kept are copied once into Kiro
Crew's MCP sign-in vault, for each configured server it holds no sign-in for: a
server of the main agent spec, of the global mcp.json files or of an agent spec, not
one only a workspace's mcp.json names
(`2026-12-19-kiro-crew-copies-the-mcp-sign-ins-the-kiro-cli-harness-kept.md` in `docs/decisions/`).
Whether the install used Kiro CLI is the saved `"kiro"` harness choice or Bot
pin, remembered at the first gateway start in `<data_home>/kas/used-kiro-cli`
(`src/kiro_crew/kiro_cli_install.py`).

## Security considerations

One sign-in store instead of two: credentials live only in Kiro Crew's sign-in
(`kas-auth.md`), and nothing reads kiro-cli's store. The one read of kiro-cli's
files is the once-per-install copy of its MCP sign-ins
(`src/kiro_crew/mcp_grant_import.py`): the token and registration pair is read
without following a link, each read is an SEL audit-only read event, the source
is never changed, no value is logged, and kiro-cli 3.x's `~/.kiro/secrets.json`
is not read. The sandbox's `is_kiro_cli`
argv classification in `src/kiro_crew/dashboard/handlers/agents.py` and the
kiro-cli handling in the `sandbox*.py` modules (for example `sandbox_argv.py`
and `sandbox_leaves.py`) are removed with the call sites they guard,
never before: a mask is dropped only in the same change that deletes its last
reader. No sandbox seal is widened.

## Alternatives considered

- **Keep the Kiro CLI harness as an opt-in.** Keeps Alpine, Windows ARM and old
  Linux on Kiro. Rejected: it keeps both sign-ins, the relay rules and the
  kiro-cli release coupling for a minority of hosts, and every future harness
  change has to be proven on both paths.
- **Only flip the route default (the original #21843 plan).** Smaller, and
  already mostly done by `kas_build_default.py`. Rejected as the end state: the
  relay and the harness remain, so the coupling and the second sign-in remain.
- **Bundle kiro-cli in every artifact.** Pins the version Kiro Crew runs, but
  adds the payload above and still leaves two engines.

## Other recorded decisions the phases touch

The decision entry for this RFC supersedes only the two entries that set the
route and harness choice. Other entries in `docs/decisions/` record kiro-cli
or relay behaviour that a later phase may reverse. The list is not exhaustive;
each phase PR greps `docs/decisions/` for what it changes. At `b7ea2d9db8` it
includes
`2026-11-14-the-kiro-cli-setup-card-does-not-name-a-default-agent.md`,
`2026-11-18-signed-out-sign-in-prompts-do-not-name-the-engine-route.md`,
`2026-11-24-first-run-asks-for-a-harness-when-the-built-in-engine-is-on.md`,
`2026-11-25-the-kiro-account-tab-says-when-a-sign-in-moves-new-chats-to-the-built-in-engine.md`,
`2026-11-16-a-signed-out-kiro-cli-gets-the-connect-cards-sign-in-message.md`,
`2026-11-23-agents-ask-before-changing-kiro-cli-project-and-app-mcp-files.md`,
`2026-11-29-a-hook-kiro-crew-runs-in-kiro-clis-place-gets-its-tool-output-uncut.md`,
`2026-11-30-a-hook-kiro-crew-runs-in-kiro-clis-place-gets-a-cut-result-up-to-30000-characters.md`
and `2026-12-07-agent-harness-shows-no-separate-kiro-cli-row-while-kiro-agent-is-offered.md`.
The phase PR that changes one of those behaviours checks the entry first and,
where it reverses it, ships a superseding entry in its own pull request, as
`docs/decisions/README.md` requires.

## Open questions

1. A governance policy that names backend `"kiro"`. Settled by the maintainer
   ruling at
   https://github.com/kirodotdev/KiroCrew/issues/21843#issuecomment-7812521302:
   `"kiro"` names KAS for allow and deny alike: a deny of either id denies
   KAS, asked through the scope's own matcher and logged, and the policy file
   is never rewritten. A policy that allows `"kiro"` and denies `"kas"`
   therefore denies KAS.
2. Should `kirocrew doctor` offer to uninstall kiro-cli? Recommended: no; it
   names kiro-cli as unused and leaves it.
3. How long does the one-time notice for a stored `"kiro"` stay before the
   reader drops the alias? Recommended: keep the alias until the next major
   version.

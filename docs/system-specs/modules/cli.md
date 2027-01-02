# CLI Module

<!-- docs-lint: defines captured_dashboard_chat -->

## Overview

The CLI module (`kiro_crew/cli.py`) provides the `kirocrew` command using stdlib `argparse`.

## Module layout

`kiro_crew/cli.py` is the entry point and the one import path callers and tests use.
`main()` keeps the top-level parser with the internal `mcp-*` server verbs, the boot
steps of every command but `gateway`, and the dispatch chain. The
rest lives in sibling modules, and new work for each part goes to its module:

| Module | Owns |
|---|---|
| `cli_parser_gateway.py` | the argparse registrars of the `Start here`, `Run the gateway` and `Set it up` commands, all but `gateway` |
| `cli_parser_agent.py` | the registrars of the `Work with the agent`, `Memory and knowledge` and `Extend it` commands |
| `cli_parser_admin.py` | the registrars of the `Security and privacy`, `Move it and back it up` and `Develop Kiro Crew itself` commands, but `bench`, `perf`, `desktop` and `connected-computer`, which register from `cli_bench.py`, `cli_perf.py`, `cli_desktop.py` and `connected_computers/cli.py` |
| `cli_gateway_arguments.py` | the `gateway` command's arguments, and a parser of them alone that never prints (`gateway_parser`). `main()`, `gateway_entry`, the restart and `pod.runtime_boot.target_supports_flag`, which reads this file's text, take them from here |
| `cli_logging.py` | console and `gateway.log` logging: `_setup_cli_logging`, the log queue listener and its drains |
| `console_streams.py` | the running gateway's queued `sys.stdout` and `sys.stderr` |
| `cli_jail.py` | the process-isolation jail gate: `_JAILED_COMMANDS`, `_jail_reexec_gate` |
| `cli_prologue.py` | what every command does around its arguments: the UTF-8 console, the inherited sandbox marker and the port check before them (`before_arguments`), the ASCII symbols of a captured Windows stdout (`console_ascii.py`), the root refusal and the project folder after them (`after_arguments`), and the one-line refusals of a save and of a platform that cannot be composed |
| `gateway_entry.py` | every step of a gateway start ahead of its event loop, in one function, `start` ([A plain gateway start](#a-plain-gateway-start)), and the sign-in screen an LTS build shows instead |
| `cli_gateway_boot.py` | what `gateway_entry.start` prepares before `asyncio.run`: `_resolve_gateway_args`, `_install_child_watcher`, the Node check and install (`_node_ok`, `_ensure_node`), the lock-refusal diagnostics, and `_refuse_unpersistable_data_home`, the start's first refusal, which exits 1 when the data home cannot hold files, with one `Cannot persist state` line plus the ownership notice when another account owns files there, or, on Windows, when another account owns the relocated home folder itself or this account cannot open the cron store folder |
| `cli_knowledge.py` | the `knowledge` and `consolidate` handlers |

A registrar is one `register_<command>_parser(sub)` function per command (`chat`,
`run`, `eval` and `consolidate` also take the shared `--no-jail` parent parser), in
the module of the command's `cli_help.COMMAND_GROUPS` section. `main()` calls every
registrar in registration order between the parser preamble and
`cli_help.hide_internal_commands`, so a new command gets a registrar, a call in
`main()` and its section row. The registrars build parsers only and read no name a
test patches through `kiro_crew.cli`. `bench`, `perf` and `desktop` keep their
registrars in `cli_bench.py`, `cli_perf.py` and `cli_desktop.py`, beside their
handlers. The owner-only log file handlers that the slim `mcp-*` entry
(`kiro_crew.mcp_entry`) shares stay in `cli_log_files.py`; the wiring that attaches them
for a command goes in `cli_logging.py`. That entry also answers a server's `initialize`
and `tools/list` before it imports the server's tool handlers: with the answers its
gateway built, before it loads its configuration or the platform, or with its own once
the platform has booted (mcp.md, "A server lists its tools before it loads its
handlers").

`kiro_crew.cli` is a mirror facade (`kiro_crew._facade_mirror`) over `cli_logging.py` and
the modules below it in the table but `console_streams.py`, its owners. Every name `cli.py` held before the split still resolves as
`kiro_crew.cli.<name>` and is the same object, and a patch through it
(`monkeypatch.setattr`, `mock.patch`) reaches every owner that binds the name. No
owner imports `kiro_crew.cli`, and only `gateway_entry` imports other owners; the owners
log as `kiro_crew.cli`, and the facade declares no exclusion. A gateway runs without
`kiro_crew.cli`, so what it needs of an owner while it runs (the log drains of its exits,
the Node check) it imports from that owner, inside the function that uses it. `test/test_cli_split_facade.py` pins the
contract.

### `cli_commands.py` and its owners

The handlers of `cron`, `spawn`, `learn`, `artifact`, `memory`, `app`, `eval`,
`security`, `policy`, `tailnet`, `telemetry`, `secrets`, `pod`, `agent`, `workspace` and
`usage` each live in a
`cli_commands_<command>.py` module beside `kiro_crew/cli_commands.py`. `main()` imports
each one from its module through a function-local import (see
[Import Weight Contract](#import-weight-contract)), so a command loads its own module,
and any owner above it that the module imports, instead of every owner. New work for a
command goes to its module:

| Module | Owns |
|---|---|
| `cli_commands_workspace.py` | `workspace`, and `_locked_config_write`, the locked `config.json` write that `workspace` and `agent delete` share |
| `cli_commands_memory.py` | `memory`, and `_finding_store_suffix`, the named-store label `security audit` prints too |
| `cli_commands_gateway_api.py` | `spawn` and `artifact`, which call the running gateway's internal API with the local secret |
| `cli_commands_app.py` | `app` |
| `cli_commands_agent.py` | `agent` |
| `cli_commands_cron.py` | `cron` |
| `cli_commands_security.py` | `security` and `policy` |
| `cli_commands_eval.py` | `eval` |
| `cli_commands_learn.py` | `learn` |
| `cli_commands_secrets.py` | `secrets`: `import`, which moves the data-home `.env` secrets into the vault, and `authorize`, the owner-signed binding of a Custom secret to one https origin |
| `cli_commands_usage.py` | `usage`: the terminal spend report (see [Usage Command](#usage-command)) |
| `cli_commands_tailnet.py` | `tailnet`, and the config-shape guards it runs before anything loads the config |
| `cli_commands_telemetry.py` | `telemetry`: local metric recording and the anonymous beacon |
| `cli_commands_pod.py` | `pod`, which hands each verb to `pod/cli.py` |

`kiro_crew.cli_commands` is a mirror facade (`kiro_crew._facade_mirror`) over the
owners its `_OWNERS` lists, lowest layer first in the order of the table. It holds no
handler and keeps its whole import block, so every name it held before the split still
resolves as
`kiro_crew.cli_commands.<name>` and is the same object, and a patch through it reaches
every owner that binds the name. An owner never imports the facade, and imports
another owner only from a row above its own: `agent` takes the locked write from
`workspace`, and `security` takes `_finding_store_suffix` from `memory`. The moved
handlers log as `kiro_crew.cli_commands`, `_CliConflict` keeps that module name, and
the facade declares no exclusion. `test/test_cli_commands_split_facade.py` pins the
contract and freezes the facade's import block, so a new import goes in the owner that
reads it. A new command's handler goes in a new `cli_commands_<command>.py` owner, added
to the facade's `_OWNERS` and to `_BANNED_AFTER_CLI_IMPORT` in
`test/test_cli_lazy_imports.py`.

`kiro_crew/cli_server.py` holds the server-lifecycle commands `main()` dispatches to. It
keeps `gateway` and `run`; the gateway peer proof, the owner requests (`token`, `logout`,
`update approve`), `status`, `stop`, `restart`, `update`, `service`, `sandbox` and `logs`
live in its owners, and new work for each goes to its module:

| Module | Owns |
|---|---|
| `cli_server_peer.py` | the proven route to the gateway every local-secret send takes: `_owner_verified_secret_urlopen` and its connected-peer proofs, and the dial host `loopback_dial_host(port)` / `loopback_url_host(port)` from `loopback_http.py` |
| `cli_server_requests.py` | the commands that make one owner request of the running dashboard with the local secret: `token` (with the session URLs it prints), `logout`, `update approve` |
| `cli_server_status.py` | `status`: one `/api/status` read of the running gateway, printed |
| `cli_server_stop.py` | finding and stopping this home's gateway (`stop`, `gateway-pid`): the authenticated shutdown, the pid verification, and the service-alias and lock-holder refusals `restart` shares |
| `cli_server_restart.py` | `restart`: the line naming the cron runs a restart interrupts, printed before either path signals or refuses anything and so worded as what a restart does (`_print_running_cron_runs`: each in-flight marker under `cron-running/` whose writer is alive and whose run is past its jitter wait, with the UTC time the run started; the stop files such a run `cancelled` and does not retry it, and each job then gets the line its stored schedule earns, read best-effort from `crons.json` by `cron_service.readers.job_schedules_from_disk`: a `delete_after_run` job (the one-shot an `--at` schedule makes) may be removed or kept, depending on how far its run got, which the marker alone does not tell, so the line says to check Schedule and its run history before scheduling it again; a one-shot that keeps its row runs again at its set time, at once when the gateway is back if that time has passed; a recurring job runs again at its next scheduled time, and on a cron expression at once when the gateway is back within the minute that run was due; a paused job, or one with no readable row, is named with no next-run promise, see [learn-cron-dashboard](learn-cron-dashboard.md)), the wait for the incumbent to exit, the detached spawn, the readiness probe and its deadline, the `gateway.log` relay, the printed sign-in URL |
| `cli_server_update.py` | `update`: the git, wheel and managed-venv paths, the memory snapshot taken first, the agent-config refresh after |
| `cli_server_service.py` | the installed service unit: `service` and `sandbox` (install, remove, status through `service.controller`, each change audited) and `logs` (the journal, the launchd log or `gateway.log`) |

`kiro_crew.cli_server` is a mirror facade over those seven owners, lowest layer first. The
`token`, `status`, `service`, `sandbox` and `logs` branches of `main()` import their owner,
not the facade, so they run without the facade's session, context and vector-memory imports.
`restart --when-idle` lives outside it, in `cli_restart_idle.py`: the gateway's idle
check, the wait while it is busy, and the exits that restart nothing. It reaches the
facade's `_restart` through `kiro_crew.cli_server` and imports the peer proof from
`cli_server_peer`.
The in-place restart of a supervised POSIX gateway lives outside it too, in
`cli_restart_in_place.py`: `_restart` imports it when it runs, and it reads every name
it shares with `cli_server_restart.py` from that owner at call time, so a patch through
the facade reaches it.
Every name `cli_server.py` held before the split still resolves as
`kiro_crew.cli_server.<name>` and is the same object, and a patch through it reaches every
owner that binds the name. An owner imports only the owners listed before it, never the
facade, and the owners log as `kiro_crew.cli_server`. `test/test_cli_server_facade.py` pins
the contract.

## Member memory commands

`kirocrew agent create --name <name>` explicitly creates a stable member identity
and its empty member-scoped V2 SQLite database, and a workspace of the member's own
(`member-<slug>`, printed as `Workspace: …`). `--workspace <name>` instead binds the
member to that workspace as given, sharing it. A member cannot share or rebind its
store through a template, display-name change or arbitrary database path. This
development-stage V2 contract has no old V2 data migration or compatibility mode.
Global and named V1 memory retain their existing behavior independently.

`--kiro-agent` on `agent create` names the starting template and accepts only
`kirocrew`, the built-in worker and the default. Any other value exits 1 with
"Mates start from the built-in worker; create it, then add abilities from that
agent in its editor." before anything is written
(`mate_config.start_template_refusal`, the rule `POST /api/agents` answers
`400 mate_template_unsupported` with). A value equal to the crew's own key is
refused as a template of the same name.

`--model <id>` on `agent create` and `agent update` writes the member's
`agents.<name>.model`, the field `_session_model` reads first. Omitted, `update`
leaves the pin alone; `""` or `auto` stores `""` (inherit), through
`normalize_agent_model`. An update publishes only the fields it was given
(`persist_member_config(changed_fields=...)`), so a concurrent edit to another
field survives. An `agent update` given no `--kiro-agent`, `--workspace` (a blank one
counts as none), `--display-name`, `--model` or `--backend`, and a `workspace update` given
no `--dir`, change nothing, so each warns `nothing to update` on stderr, writes
nothing, logs no success event, and exits 0 as it did before. The value is judged on shape (`validation._MODEL_NAME_RE`, as
the cron job `--model` flag is), then, unless the provider is `claude_code`, refused
when `model_registry.acp_id_correction` maps it to another served id or when
`_model_rejected_reason` finds it display-only for the harness
`_pin_entitlement_backend` picks, or, when that harness shares kiro-cli's `acp`
namespace, when `model_registry.lacks_acp_id` finds a registered model with no
kiro id. These are the three checks the crew editor's `_model_pin_rejected`
runs: the first two before entitlement, the third in its place when it has no
live catalog, so a canonical key the harness translates is accepted here as it
is there. Entitlement
needs a live session's advertised list, which the offline CLI does not have, so an
unknown id is accepted, as `_validate_role_model` accepts with no evidence.
`agent list` prints a `MODEL` column: the pin, or `(inherit)`.

`--backend <id>` on `agent create` and `agent update` writes the member's harness
pin, `agents.<name>.acp_backend`, under the crew editor's `harness_pin_rejected`
rule; `--backend=` clears it. A `--model` given with it is judged on that harness. The
rules are in [crew-mode](crew-mode.md) ("A Bot's own harness").

`kirocrew doctor` reports the configured member, store and integrity failures
without provisioning, repairing or replacing databases. A missing, corrupt or
wrong-member database requires explicit recovery; ordinary opening never creates
an empty replacement or falls back to Global. SQLite reads can create transient
WAL coordination files without changing learning records. See the
[memory contract](memory-skills-hooks.md).

## Import Weight Contract

`cli.py` is the shared dispatcher for every subcommand — including the
long-lived MCP stdio servers (for example `kirocrew mcp-core` / `mcp-cron` /
`mcp-computer`; `mcp-dashboard`, `mcp-work`, `mcp-crew-log`, `mcp-debug`, `mcp-panel`,
`mcp-guide`, `mcp-mate` (a Bot changing its own record: `update_self` and the
card-backed asks) and `mcp-secrets` (the opt-in mediated-secret request tool for
an agent granted `@kirocrew-secrets`) are dispatched the same way), which hold its module-scope imports resident for their whole
lifetime. Its module scope therefore stays light: the facade's `cli_commands_<command>.py`
owners, `cli_server` (which pulls `slack.gateway`) and `dashboard.state` (which pulls
`vector_memory` → `numpy`) are imported inside the one `main()` dispatch
branch that uses each name, never at module scope, and no branch imports the
`cli_commands` facade, which loads every owner. Deferring them cuts a
fresh `import kiro_crew.cli` from ~1.3 s / ~112 MB to ~0.5 s / ~54 MB, paid
per CLI invocation and per MCP backend process.
`test/test_cli_lazy_imports.py` ratchets the contract: after
`import kiro_crew.cli` in a fresh interpreter, none of those modules may be
present in `sys.modules`, and every deferred dispatch import must resolve.

Bare `kirocrew --version` (exactly one argv entry) is answered by pre-dispatch
fast-path guards — `_bootstrap.main` (which then skips importing `cli` on the
console-script path) and `__main__` (same for the `python -m` path, which also
covers the desktop launchers) — printing `kiro_crew.version_line()` and exiting 0.
It never reaches `cli.main()`: no platform boot, no
sandbox hygiene, no project-dir resolution, no logging or data-home setup, and
no editable-install self-heal (a broken checkout answers `--version` instead
of healing or exiting 1).
Only the bare form fast-paths — `artifact show --version N` reuses the flag
name for an artifact version int, so every other argv shape falls through to
argparse unchanged.

The entry point itself is not negotiable: every command invocation but a plain gateway
start (`kirocrew <sub>`, `python -m kiro_crew <sub>`, and the frozen desktop
binary) lands in `cli.main()`, whose prelude runs `boot_platform()`
(fail-closed for non-standalone profiles), sandbox env hygiene, and
`KIROCREW_PROJECT_DIR` resolution before any dispatch.
The exception is an unusable `KIROCREW_PORT` (not an integer, or outside 1-65535): importing `kiro_crew.cli` reads it with `int()`, so both entries refuse it before that import (a slim MCP start declines it first), with the text and exit 1 of `cli.main()`'s own check, `port_env.refuse_unusable_port`.

`_bootstrap.run_cli` runs the port refusal, the bare `--version` answer and the CLI. A write there that fails as the reader left (`kirocrew doctor | head -1`) ends quietly with exit 141 (128 + SIGPIPE), no signal handler, if stdout's own flush fails too or `poll()` says its reader left (on Windows a no-byte write alone decides): stdout, and stderr if that holds for it, go to `os.devnull`. On Windows stderr gets that no-byte write only if a second flush of it fails too, as a reader still there may take it as the end.

If only stderr's reader left, stdout keeps its output and stderr goes to `os.devnull`: one gone before the command starts, or a command that reached its exit, keeps the command's own status, and a stderr write that fails midway ends it with 141. On Windows that holds only once a write to stderr has failed. Started with stdout closed (`>&-`, not Windows), a command that printed something and would have succeeded says on stderr that the output was lost and exits 1; one that printed nothing, or failed, keeps its status. One that asks a question with `input()` is refused with exit 1 before stdin is read, as nobody could see the question.

### A plain gateway start

Reading `gateway` with the whole command line's parser loads every other command and
builds each one's parser first. So for `kirocrew gateway` with options of its own,
`_bootstrap._import_cli` (both entry points) takes `gateway_entry.slim_gateway(argv)`
instead of `kiro_crew.cli.main`: it parses the same arguments
(`cli_gateway_arguments`), then runs the same prologue (`cli_prologue`) and the same steps
(`gateway_entry.start`) that `main()` runs. Anything else on the command line, `--help`, a
mistyped or incomplete option and an option before `gateway` included, answers `None` and
goes to `main()`, whose text the person then reads. `main()` calls `gateway_entry.start`
too, so a distribution that wraps the start and calls `cli.main` itself takes the same
steps in the same order. `test/test_gateway_entry.py` runs both ways and compares them.

Three things load only for a start that needs them: the service package for one with a live
target (a pointer that is missing or says `{"checkout": null}`, which the Linux sandbox
leaves in every home, is none), the stall watchdog for one that inherited an alarm across
an exec, and the sign-in screen for an LTS build. `service.live_target` is loaded again by
the time the gateway is ready (`update_overnight` imports it), because the end of a night
reads it after an installer may have removed the files the gateway runs from.

A start through `slim_gateway` can be a staged one: the page and the session list are
answered before the two big imports ([slack-gateway](slack-gateway.md#the-staged-start)).
`start` gets `began` from there and nowhere else, so a start through `main()` never is.
`KIROCREW_BOOT_IMAGE=0` keeps the order below: without the boot image a start has no order to
import by.

## Gateway mise environment

`mise env --json` is asked for before the gateway's two big imports (in a staged start,
behind its page) and its answer is
set as the first step of `cli_server._gateway()`, so the wait overlaps the imports:
`gateway_entry.start` calls `gateway_early_start.start_early()`, which runs
`env.mise_env_changes()` on a daemon thread over a copy of the environment, and
`_gateway` waits for that future off the event loop, sets the changes in `os.environ`
on the main thread, and only then starts any other child of its own. The same call
starts `git rev-parse` for the build's branch and commit (`env.git_build_info`, one
child), joined before `dashboard.state.set_build_info`. `start_early` runs only after
the malloc arena cap and the one-thread numpy load, which need a process with one
thread and no child, and after the inherited Crashpad port and stall alarm are cleared.
Right after the mise step `_gateway` builds the path resolver pool
(`executors.path_resolve_executor`), whose own thread starts the resolver children while
`slack.gateway` is imported, so the path gate's first check, made on the loop, finds one
running. A resolver child reads no environment variable.

`env.activate_mise()` is the same merge in one call.
It loads the user's global mise environment even when a daemon starts without
shell startup files. Binary lookup prefers the inherited `PATH`, then
`~/.local/bin/mise`. On macOS it next checks `/opt/homebrew/bin/mise` and
`/usr/local/bin/mise`, in that order. Each fallback must resolve to an executable
file; the Homebrew paths are not probed on other platforms. No shell is started,
and locating mise does not add any directory to the gateway's `PATH`.

Before that, `env_mise._pin_mise_dirs` sets `MISE_DATA_DIR`, `MISE_CONFIG_DIR`
and `MISE_STATE_DIR` to the values mise derives from the user's home (each `XDG_*`
fallback honoured), each only when the environment does not already set it, only
when that data dir has a `shims` folder, and not on Windows. A child that runs with
another `HOME` then keeps working mise shims: without the pin, mise 2025.x no longer
sees the shims folder first on `PATH` as its own and a shim (`node`, `npm`,
`python`) execs itself forever. Such a child shares the user's mise state
(trusted configs) and global `config.toml`; mise's global config root
(`~/.tool-versions`, `~/.mise.toml`) still follows its `HOME`.

The selected binary runs `mise env --json` from the user's home with a ten-second
timeout. Returned string values are merged into the gateway environment for
later child processes. `KIROCREW_NO_MISE` skips discovery and activation. Missing
mise or a failed invocation remains non-fatal, and so does a candidate whose
probe raises (`env._mise_bin` skips a path whose `stat` or access check raises
`OSError`, such as `EACCES`, like a missing one). Registered MCP search directories
remain separate from the runtime `PATH`; this lookup does not change that contract.

The start also finds or installs the Node that MCP servers, app backends and frontend
builds run on (`cli_server._ensure_supported_node`). Its `node -v` runs on the PATH mise
just set, beside the config load and the `slack.gateway` import, and
`cli_server.run_gateway` waits for it right after that import, before the gateway starts
anything: a usable Node costs no wait, and an install (`ensure-node.sh`, on a source
checkout with no Node of the supported major) ends before the specs, the MCP probe and the
app backends resolve Node. After an install the two process-lifetime lookups
(`env.node_bin_dirs`, `env.node_all_bin_dirs`) are searched again. A start cancelled while
`ensure-node.sh` runs sets its stop event and waits for the worker, so the script's tree is
stopped first.

Nothing waits for `_repair_launchd_launcher`, so `_gateway` hands it to
`run_gateway(after_ready=...)`, which starts it once every saved chat is back
(`slack/gateway_runtime/after_ready.py`).

## Source Checkout Launcher

The POSIX wrapper at `bin/kirocrew` resolves symlinks to find the real checkout,
sets `KIROCREW_PROJECT_DIR` to that checkout unless the caller already supplied
one, and delegates every argument to `.venv/bin/kirocrew`. The virtualenv entry
point comes from the editable install created by the setup scripts, so it makes
`src/kiro_crew` importable without adding the source tree to `PYTHONPATH`. Any
caller-provided `PYTHONPATH` is inherited unchanged.

If `.venv/bin/kirocrew` is unavailable, the wrapper exits with source-install
guidance instead of falling through to a different Python environment.

## Standalone Wheel Installer Trust Contract

`cli.sh` installs channel or pinned-version wheels only from an authenticated
manifest. This distribution trust boundary is independent of the runtime CLI
and of macOS signing/notarization.

- Schema: `kirocrew-cli-artifact-manifest-v1`.
- Algorithm: `RSASSA_PKCS1_V1_5_SHA_256`.
- Key identity: `sha256:` plus the lowercase SHA-256 digest of the public
  SubjectPublicKeyInfo DER bytes.
- Signed fields: `algorithm`, `channel`, `key_id`, `pub_date`,
  `python_requires`, `schema`, `sha256`, `version`, and `wheel_url`.
- Optional signed field: `min_version` — the forced-update floor for a
  breaking release, declared in `packaging/MIN_VERSION` at publish time. Must
  be a bare release (`0.6.0`, no prerelease suffix) and must not exceed the
  manifest's own `version`; both are enforced by
  `packaging/signing/cli-manifest.py` before signing. The installer verifies
  its format but does not act on it (it always installs the signed version);
  running gateways read it from the channel feed and mark the update
  REQUIRED when their own version sits below the floor — but only after
  `platform/feed_trust.py` verifies the manifest signature against the same
  pinned key, because the floor coerces the dashboard UI and an unverified
  one must degrade to the ordinary dismissible prompt. That module's
  verification core is shared: the hosted feature-video manifest is signed by
  the SAME offline key and verified through `verify_document_signature`, which
  differs only in allowing a nested payload and its own size cap. One trust
  root, and the two documents stay non-interchangeable because each carries a
  distinct `schema` inside the signed payload that its consumer requires. Absent means no
  floor, and the canonical payload omits the key entirely so no-floor
  manifests stay byte-identical to the pre-floor format.
- Signature field: base64 RSA signature over sorted, compact UTF-8 JSON of all
  signed fields; `signature` itself is excluded.
- Channel source: `feed/<channel>/latest-cli.json`. Pinned-version source:
  `cli/<channel>/<version>/cli-manifest.json`; pinned installs do not resolve
  through the mutable channel feed.

The installer embeds the public key and expected key id. Before any network
request, it requires OpenSSL, rejects an unconfigured pin, materializes the key,
and verifies its DER fingerprint. It then applies bounded input/object sizes,
duplicate-key and exact-field-set rejection, printable-ASCII/string checks,
canonical URL and digest validation, requested channel/version matching, and
pinned-key signature verification. Artifact fields are not consumed and wheel
bytes are not fetched until the signature succeeds. The downloaded wheel must
then match the authenticated SHA-256 digest before `pipx install` runs.

Any unavailable trust root, malformed or unsigned legacy feed, unknown field,
wrong schema/algorithm/key id, signature failure, metadata mismatch, network
failure, or wheel digest mismatch terminates installation. There is no unsigned,
`SHA256SUMS`, or trust-on-first-use fallback. Until the operational public key is
pinned, the repository's explicit `UNCONFIGURED` state therefore makes stock
`cli.sh` non-installing by design. Provisioning and rollout are specified in
`packaging/signing/README.md`.

The publication gate in `.github/workflows/publish-installer.yml` checks every
live channel feed with `packaging/signing/cli-manifest.py verify` before it
replaces the live `cli.sh`. That is a second implementation of the contract
above, so what holds between them is a direction rather than equality:
**whatever the gate accepts, the installer must also accept.** The gate is
deliberately stricter in three places — a 16 KiB payload cap against the
installer's 64 KiB, a 2048-character cap per field, and refusing a
`min_version` above the version the manifest ships — because rejecting a feed
the installer would have taken costs a publisher one loud failure, while the
opposite direction publishes a feed that bricks installs and reports success
while doing it. Both sides therefore normalize the artifact base identically,
stripping at most ONE trailing slash (`${ARTIFACT_BASE%/}` in `cli.sh`), and the
gate refuses a base with repeated trailing slashes instead of normalizing to a
URL no installer reproduces. `test/test_cli_manifest_signature.py` holds the
direction by driving one shared fixture set — valid, wrong-channel, wrong-host,
tampered, legacy — through the gate and through a real `cli.sh` run.

## Project Directory Detection

At startup, `main()` auto-detects the project root and sets `KIROCREW_PROJECT_DIR`:

1. If `KIROCREW_PROJECT_DIR` env var is already set, use it
2. Walk up from CWD looking for a directory with both `skills/` and `src/kiro_crew/` (`_PROJECT_MARKERS`). Agent config lives under `src/kiro_crew/config/`, so `_PROJECT_MARKERS` requires only those two directories and not a project-level `agents/` one.
3. Read saved path from `~/.kiro/crew/project_dir` (written by `kirocrew setup`); the saved path is re-validated against the same markers. A data home that cannot be created holds no saved path, so detection finds none and leaves the error to the command (for `gateway`, its one-line persistence preflight)

This allows `kirocrew` to find project-level agent config and skills from any directory.

## Commands

### Top-level help

`kirocrew --help` (and a bare `kirocrew`, which prints the banner first) does NOT
use argparse's own subcommand block. With ~40 commands that block is one flat
list in registration order, so the three commands a new install needs — `gateway`,
`service`, `doctor` — land in the middle of it, and the `{chat,doctor,gateway,…}`
choice blob makes the usage line unreadable.

`cli_help.py` owns the taxonomy instead:

- `COMMAND_GROUPS` is an ordered list of sections, each an ordered list of
  `(command, one-line summary)`. It is the single source of truth for what the
  top-level help lists and in what order; `Start here` is first and holds exactly
  `gateway`, `service`, `doctor`.
- Its notes answer the two questions the flat list never did: how `gateway`
  (foreground, dies with the terminal) differs from `service install` (systemd
  unit / launchd agent, detached, restarts on crash, starts at boot, only one at
  a time), and that the dashboard on loopback `5476` is the **only** port opened
  — messaging channels connect outbound.
- `cli.py` sets `help=argparse.SUPPRESS` on the subparsers action to hide
  argparse's listing, passes `cli_help.TOP_USAGE` as the top-level `usage=`
  (the suppressed action would otherwise drop the placeholder), and pins
  `prog="kirocrew"` on the action so each subcommand's own usage line is
  `usage: kirocrew <cmd> …` rather than the whole top-level usage string.
- Every user-facing command is registered with `cli_help.add_command(sub, name)`,
  which raises `KeyError` for a name that is in no section — a new command cannot
  be added without appearing in the help. The section summary becomes the
  subparser's `description`, which is what `kirocrew <cmd> --help` prints, so the
  sentence is not duplicated. A caller may pass its own longer `description`
  (`bench` does).
- Internal `mcp-*` servers call `sub.add_parser(name)` with no `help`, which keeps
  them out of both listings. They are also kept out of argparse's
  `invalid choice: 'x' (choose from …)` message: `cli_help.hide_internal_commands`
  swaps the subparsers action's `choices` for a live Mapping view over the same
  parser map that ITERATES only user-facing commands, in the help's section order.
  Membership is unfiltered and `_name_parser_map` is untouched, so `kirocrew
  mcp-core` still dispatches — the filter changes what argparse prints, never what
  it accepts. It must be installed after the last `add_parser` and before
  `parse_args`.
- `test/test_cli_help.py` pins offered-vs-listed parity by reading that same
  message, and pins that a hidden command still resolves.

| Command | Description |
|---------|-------------|
| `kirocrew chat -m "msg"` | Send a single message (`--message`), print streaming response. An empty one (`-m ""`) is refused with one stderr line and exit 2 before any backend starts, rather than opening interactive chat. On a harness other than kiro-cli and KAS the message opens a new session, so it carries Kiro Crew's session context (see [Session context](#session-context)) |
| `kirocrew chat -m -` | Read that single message from stdin to end of file (`cli_chat_stdin.py`), e.g. `git diff \| kirocrew chat -m -`, so a long prompt needs no shell quoting and stays out of the process list. The turn is the same non-interactive `-m` turn. Refused with one stderr line and exit 1, before any backend starts: a terminal stdin (it never waits on a keyboard), an empty or whitespace-only stdin, more than 1 MiB, and bytes that are not UTF-8. Not read under `--headless`, which takes `--message-file`: `--headless -m -` exits 2 before any run starts, rather than seeding the run with `-` |
| `kirocrew chat -m "msg" --json` | The same turn, with nothing printed on stdout while it streams; after the backend is shut down, one ASCII-only JSON line (`cli_chat_result.py`, decision [2026-11-14](../../decisions/2026-11-14-kirocrew-chat-m-json-prints-one-result-object.md)): `schema` (1; an added field keeps it), `ok`, `text` (the reply chunks as plain mode prints them, without its final newline; on a failure the chunks that arrived before it), `model` (what the session reports it served, after an engine fallback the model it moved to; `null` when it reports none or the failure came before the turn; never `--model`), `usage` (the last completion's `input_tokens`, `output_tokens`, `cache_creation_tokens`, `cache_read_tokens`, `credits`, `cost_usd`, `duration_ms`, `num_turns`; zeros when none arrived, `null` for a value that is not finite) and `error` (`null`, or `{kind, message}`). `ok` is true exactly when the completion's stop reason classifies as succeeded (`classify_stop_reason`) and it is neither synthetic nor after the interrupted-tool-use marker; a denied permission request does not decide it. `kind` is where the failure happened: `timeout` (the prompt timeout, an unfinished-turn or synthetic completion, a stream with no completion), `sandbox` (either sandbox refusal), `backend` (everything else the command handles: the interrupted marker, a stop reason that is not a success, a backend that does not start or times out starting, an unusable `--agent` memory store or a member that cannot be bound, a refused `--model` pin); a caller treats an unknown kind as a failure. `text` and `message` pass `redact_via_context`. Notices stay on stderr. Ctrl-C prints no object (`Bye!` on stderr, exit 0), a crash keeps its traceback, and the refusals before the command runs (stdin, `--continue`, usage) are unchanged, so empty stdout is a failure. Without `--headless`, `--json` with no `-m` or an empty one exits 2; the other headless-only flags still need `--headless` |
| `kirocrew chat` | Interactive chat mode (readline, exit with Ctrl+D). The start text names the folder the agent works in (`Working directory:`, the workspace's `cli_chat`), whatever folder the command was started in; a character stdout cannot encode is shown as an escape. On a harness other than kiro-cli and KAS the first message of each session carries Kiro Crew's session context (see [Session context](#session-context)) |
| `kirocrew chat --model X` | Override model for this session. With a named model, a pin the session refuses at start (its `model_pin_refused`: the `--model` value, or an agent's own pin that outranks it) is printed as not offered, pointing to `kirocrew models`, and the command exits 1 before any turn is sent; `--model auto` pins nothing and is not judged. |
| `kirocrew chat --list` | Print the recorded terminal chats (see [Recorded terminal chats](#recorded-terminal-chats)), newest first: session id, last message time, the directory the command was started in, `--agent <name>` when one was given, and the first prompt line. Starts no backend |
| `kirocrew chat --continue` | Reopen the newest recorded chat started in the current directory with the same `--agent` (no `--agent` matches only chats started without one) through the backend's own session restore, on KAS only. It exits 1, sending nothing and starting no new chat (unless `--or-new`), when no chat matches, when that chat's run is still open in another terminal (where the platform gives a reboot-unique process token; `--continue` claims the entry for its own process as it picks it), on any other harness, or when the backend comes back on a session other than the one asked for; a restored chat is named on stderr (its time and first prompt line). With `-m` it answers one message and exits; `--model` changes the continued session's model. `--list`, `--continue` and `--resume` exclude each other; they and `--or-new` are refused with `--headless` (exit 2) |
| `kirocrew chat --resume <id>` | Reopen the recorded chat with that session id (the id `--list` prints), from any directory, as `--continue` does: claimed for this process, refused while its run is still open, KAS and Kiro CLI only, exit 1 with nothing sent when it does not come back. An id no recorded terminal chat has exits 1 (`--resume` loads only ids in the record, so a dashboard session's id is not opened from the terminal), and so does a chat recorded with another `--agent` (or none): the error names the one it was started with. After its next completed turn the entry is recorded under the directory it was resumed in, which is where a later `--continue` finds it |
| `kirocrew chat --continue --or-new` | With `--continue` or `--resume`: when the chat cannot be reopened, for any reason those exit 1 for, print that reason and `Starting a new chat instead.` on stderr, hand back the claim on a chat it picked, and go on as a plain `kirocrew chat` (with `-m`, one message and exit), so a script can run `kirocrew chat --continue --or-new -m <step>` each time. A chat that is reopened is unchanged. Without `--continue` or `--resume` it exits 2 |
| `kirocrew chat --headless -m "seed"` | One unattended run on the running gateway of this data home (`cli_chat_headless.py`, design in `docs/request-for-change/rfc-builtin-eval.md` §12): signs in as the owner (and signs in again once when the session lapses: a 401, or a 403 carrying `X-Auth-Required: true`), opens one chat, sends the seed as an unattended turn (the gateway opens it with `[headless run cli:<run_id>]`, a nobody-typed marker the conductor's plan gate honours; a typed copy is defanged), polls until done, and never reads the terminal. `--mode conductor` opens it in conductor mode on the agent the gateway's `crew_mode_agent` resolves; `--approval-mode trust` opens that chat on Trust through the create's `start_mode: "trust"`, seeded as the owner's start mode is, so a declared YOLO grant stays on (audited; workers inherit it; a chat the `approval_modes` policy holds below Trust ends the run with exit 1 naming the policy); `--until-done` stays through patrol and worker wakes until every ledger item is terminal or `--idle-grace` passes; `--cwd` (the chat's own project, no folder), `--folder ID|PATH` (files the new chat in that sidebar folder through the create's `folder_id`; a path resolves read-only through the folder tools' `_resolve_chat_folder_ref`, as `session_create`'s `folder` does, but is never created, so an unknown, ambiguous or top-level reference exits 1 before any chat opens; it applies with `--cwd` too), `--title TEXT` (the new chat's title instead of `headless <UTC time>`; empty, over 200 characters or with a control character exits 2, as an empty or control-character `--folder` does), `--timeout` (default 6 hours; `0` turns the cap off), `--budget` (credits: the chats' saved turns plus their finished background agents, each counted when it ends), `--message-file` (sensitive paths refused), `--json`. `--keep-open`: on a done run, the chats are disarmed and stopped but not closed. `--detach`: the run waits only until the seed's turn has started (the agent wrote a row for it, an answer, its answer still streaming, a tool step, a tool approval request or an MCP elicitation, or its slot read carries live thinking; a chat that only reads as running does not count, because a turn can still fail in the backend spawn, the sign-in or the MCP readiness wait and write its error row later), prints the result with `status: detached` (exit 0) and exits without stopping or closing anything, so the chat runs on the gateway as one opened from the dashboard does and is stopped from there; a seed that is refused (an error or system row once the chat is idle) or whose turn has not started within 180 s after seed submission by default (`KIROCREW_HEADLESS_DETACH_START_SECS` sets a positive finite override; an invalid value exits 2 before sign-in), or a Ctrl-C, or on POSIX a hangup or SIGTERM, before it starts, still stops and closes the chat. It takes no `--until-done`, `--idle-grace`, `--timeout`, `--budget`, `--keep-open` or `--continue-slot` (exit 2, a supplied `0` included): nothing is left to enforce them. It is not refused by `work_ledger.remote_dispatch`, since it stops no worker. Right after a gateway start the run waits for the saved chats it needs: the session list is answered once every chat is back (`_LIST_TIMEOUT_SECS`, 300 s), and any other `409 session_loading` is asked again for up to 60 s. `--continue-slot KEY`: the seed goes to that open chat as its next turn (no new chat; `--agent`, `--cwd`, `--model`, `--approval-mode`, `--folder`, `--title` exit 2, the chat keeps its own); only a turn after the newest user row carrying this run's marker counts as its answer, spend counts from this run's start with already-finished background agents set aside, and a conductor is done only once this turn added or reopened an item and none is open. A background agent that finished in the last 60 s keeps the run open, because the gateway can hold its result that long before it reaches the parent. Work the run's own chat still owns past its turn holds its quiet exits too (done, incomplete): its slot read's `activity`, read as `session_status` reads it (execution, an unreadable probe, or a queued agent; a loop between its checks, `automation`, does not count). It does not hold the exit of an error or system row, which the run reads past the text-less row a turn's file changes ride on (to the row that ended its turn, unless a later turn's row comes first). With `work_ledger.remote_dispatch` on, a run exits 1 before opening a chat, because a remote crew's worker could not be stopped. A seed that opens with `/` or `@` exits 2: the marker opens the turn, so a command or saved prompt would not run. A pending approval, a question card, an `[OPTIONS:]` list or a ledger ask stops the run (with `--until-done`, a list of one choice such as `[OPTIONS: Keep going]` does not while the run has background work or conductor items: it leaves nothing to decide, so it stops the run as asked only when `--idle-grace` passes with nothing moving); on POSIX a closed terminal (SIGHUP) or a SIGTERM ends the run as Ctrl-C does (`interrupted`, exit 130 even when the result can no longer be written to the closed terminal), unless it was inherited as ignored (`nohup`); on Windows a SIGTERM sent with `TerminateProcess` ends the process without the stop; every exit stops the run's chats and their background subagents (`POST /api/spawn/stop-all`) and closes them (history kept); a chat the gateway refuses to close is named in `unclosed`, and after `--approval-mode trust` `error` says it was left in Trust. Exit codes: 0 done (or detached), 1 error, 2 usage, 3 asked, 4 timeout, 5 budget, 6 not signed in, 7 sandbox refused, 8 no gateway, 9 incomplete (a conductor quiet with items still open), 130 interrupted. A headless-only flag without `--headless` exits 2, a zero (`--timeout 0`) included, and so does a negative or non-finite (`nan`, `inf`) `--timeout`, `--budget` or `--idle-grace`, because a NaN cap never fires. Inside an agent session (`cloud.aws._in_agent_session`: an agent spawn marker or sandbox confinement) the run exits 2 before signing in, because it would open an owner chat outside that session's approval mode |
| `kirocrew chat --agent <name>` | Chat as a crew member or a kiro agent. A `config.agents` key is a crew member and is resolved first through `resolve_agent_bindings`, as the dashboard and cron do: the session starts the member's bound kiro agent (the built-in `kirocrew` when it binds none) under the member's crew identity, with `--model` first and then the member's model pin. A member whose memory store is unusable is refused with a one-line error before anything spawns. Any other name is passed to kiro-cli as a kiro agent, unchanged. `agent.default_agent` is a template name and is never member-resolved. The tool gate keeps the name typed. A member bound to a named store runs under a session key of its own, `cli_chat:<id>`, bound to the member's execution just before the backend starts (`cli_chat_run_session.py`), so its memory and lesson tools read and write that store; the key's record is deleted when the run ends, since the record is all that lets the memory routes recognize the key. Only the memory, lesson and recall routes recognize it, by passing `memory_route=True` to the shared session gate `_recognize_session`; every other route behind that gate (the session and work ledgers, resource subscriptions, the agent panel publish, an app's session check) answers it 400 `unknown_session`, as it answers any key no session owns. A cron job the run creates is owned by that key and runs as the member, and no later run presents the key, so `cron_add`'s answer says a later terminal chat cannot manage the job and names the dashboard's Schedule page and `kirocrew cron adopt <id> --session-of <session>` (`mcp_cron._owner_unusable_caveat`). A member that cannot be bound is refused with a one-line error before anything spawns. Every other run keeps the shared `cli_chat` key, and every run, its own key or not, works in the `cli_chat` session directory (see [Session context](#session-context)). |
| `kirocrew gateway` | Start the Kiro Crew server (dashboard + messaging channels) |
| `kirocrew gateway --seed <fixture> [--seed-replace]` | Dev tool: seed `$KIROCREW_HOME` from a fixture under `src/kiro_crew/tests_fixtures/` before starting, with `--no-tunnel` forced on. Refused when the home is the main `~/.kiro/crew`, holds it (where it resolves to, or a link on its own path), or is not empty; `--seed-replace` wipes the home first (never the main one). The seed holds the home's gateway lock from before any wipe until the copy ends, so a home another gateway holds is refused with that lock's refusal, exit 2, and nothing is deleted. A home inside it that a gateway holds when the seed starts is refused too, exit 2 |
| `kirocrew gateway --slack-only` | Start without dashboard or SSH tunnel instructions |
| `kirocrew gateway --headless` | Start the whole gateway (sessions, crons, channels and registered HTTP services) with no built-in dashboard. The headless middleware, after app and relay web-origin dispatch but before dashboard host canonicalization, refuses the dashboard shell, its PWA entries and the other explicit resources in `DASHBOARD_RESOURCES` in `dashboard/headless.py`, plus not-found system routes that `_is_spa_shell_request` identifies as shell navigations, with 404 `headless` before any page fallback or sign-in redirect. Shared public build directories `/assets/`, `/fonts/` and `/vendor/` stay served, with the ordinary authentication and file confinement unchanged. `/logo.png`, `/favicon.ico`, `/static`, `/sprites/`, `/app-assets/` and `/feature-videos/` remain refused: they can serve files outside the frontend build or require authentication on an ordinary gateway. Method-not-allowed responses and unmatched `/api/` and `/v1/` paths continue through the normal chain. The SPA fallback never serves the dashboard shell in headless mode, including when a kept handler raises 404. Token auth and the LTS gate receive no shell callback; their sign-in fallbacks serve no page. Authentication refusals, including navigation requests without a valid credential, use JSON with unchanged status and authentication checks. Every other registered route keeps its own authentication and handler, including `/api/`, `/v1/`, local authorization, app routes and app-window pages. Known limit: the embed pages (`/embed/chat/*`, `/embed/sessions`, `/embed/settings`) are routes inside the dashboard page, not routes the gateway registers, so a headless gateway answers them 404 `headless` and embed does not work there. No browser is opened and no sign-in link is printed; the boot prints the API address and names `kirocrew token --bearer`. The listener binds `127.0.0.1` whatever `dashboard.url` or `KIROCREW_BIND` names (`headless.bind_address`, read where `start_dashboard` creates the socket), and no direct tailnet listener is started; with the Shared Crew preview on it still installs the derived access set that judges `tailscale serve` logins, as the other start paths do. Unlike `--slack-only`, which starts the reduced `start_api_server()`, this is `start_dashboard()` with its full route table and middleware chain. Combining `--headless` with `--slack-only` is refused with exit 2 before gateway startup; the orchestrator also rejects `headless=True, no_dashboard=True` before initialization for non-CLI callers. An LTS headless start that needs sign-in exits with the normal sign-in refusal instead of starting the browser-only sign-in server. |
| `kirocrew gateway --no-crons` | Start without cron scheduler (use when another instance handles crons) |
| `kirocrew gateway --no-tunnel` | Never publish a tunnel: refuses to start or provision one for the life of the process, whatever `tunnel.enabled` says. SCOPED TO TUNNELS — it does not change where the dashboard binds, so a config that widens `dashboard.url` off loopback still does, with token auth as the control there; do not read `publish_disabled()` as "no published surface of any kind". Reach the instance on the loopback port it binds (`ssh -L` from another host). A Dev Fleet pod boots with this whenever its own checkout declares the flag — the pod's argv is built by the control plane but executed by the target worktree's gateway, so `pod.runtime_boot.target_supports_flag` probes that checkout first and DROPS the flag when it is absent (passing it would make argparse exit 2, which the unit's `Restart=on-failure`/`RestartSec=5` turns into a 5s restart loop). Such a checkout keeps the tunnel behaviour it had before this flag existed and is not given the guarantee — see `security.md` for why no config-side substitute is applied. |
| `kirocrew setup` | Install agent config, save project dir, configure credentials |
| `kirocrew setup --agent-only` | Only install agent config (skip credentials) |
| `kirocrew setup --electron-only` | Only install the Kiro Crew desktop app (macOS), skip the rest of setup |
| `kirocrew setup --slack` | Run the guided Slack credential + slash-command setup (opt-in) |
| `kirocrew setup --whatsapp` | Run the guided WhatsApp opt-in: report the optional `whatsapp` extra and the pairing state, then enable the channel (opt-in) |
| `kirocrew doctor` | Verify kiro-cli is installed and config is valid. MCP counts are host-probe results, not confirmation of session tool loading; strict-identity routing is reported as configuration, not a verified live channel. |
| `kirocrew ledger-sweep` | List the session and conductor-work ledgers that look finished — kind, store directory, ledger key, phase or item counts, age and why each qualified. A DRY RUN: it deletes nothing. A report that lists nothing names the idle window that applied and `--older-than-days`, which changes it, and the summary counts the ledgers left alone by reason: not finished, or used within the window. |
| `kirocrew ledger-sweep --purge [--older-than-days N] [--purge-unreadable]` | Delete the ledgers the dry run listed. Irreversible, explicit, and never automatic — no gateway hook, no history-delete path and no MCP tool reaches it. Each delete is re-decided under the store's own lock and refused if the ledger came back to life. Default idle window 30 days, which must be a finite non-negative number (`nan` and `inf` are refused, because every comparison against `nan` is false and would admit every ledger). An unreadable record is listed but kept unless `--purge-unreadable` is given, and a store is never purged when its `slot_key` breadcrumb is absent or names a key that resolves to a different directory — a copied store is reported for a human instead of aiming the delete at the canonical ledger. The sweep infers nothing about sessions: an in-flight session ledger and a conductor holding no items are kept at any age. A ledger's age is its last write, not its terminal stamp alone, so a finished record that was written to recently is left alone too. Its own command rather than a `doctor` mode: `doctor` is read-only by contract, and a flag that belongs to this command is an argparse error under `doctor`, so `kirocrew doctor --purge` cannot look like a purge that found nothing. For the same reason `--purge-unreadable` without `--purge` is refused with exit 2 on stderr, not run as a dry run. A delete that fails does not stop the others: the sweep finishes, names each store it could not delete on stderr, and exits 1. Rules and rationale: [session-work-ledger](session-work-ledger.md#cleanup). |
| `kirocrew slack-posts [--days N] [--channel ID] [--sender S] [--json]` | List the Slack posts this install's app made, oldest first, from the local record `slack/sent_log.py` writes: UTC time, channel, ts (a file id for an upload), thread_ts, kind (`message`, `stream`, `file`) and sender (`cron:<job id>`, a session key, `bot:<channel server>` for a post a Bot's channel server relayed, `slack-turn`, or empty when unknown). One row per post Slack accepted; a refused post, an edit, a delete and an ephemeral message write none, and no row holds message text. `--days` (default 7) counts UTC days with today, `--channel` keeps one channel id, `--sender` keeps senders starting with the value. Reads files only; no gateway is needed. |
| `kirocrew tmp reclaim PATH... [--dry-run]` | Remove each named file or directory directly in `/tmp` or `/var/tmp`, never a deeper path and never a mount point or a directory holding one, only when it is owned by you, unchanged for 30 minutes (the later of `mtime` and `ctime`, so a tree `tar` or `mv` just put there with old mtimes counts as new), holds no git repository (a top-level `.cache/uv` is skipped), and no running process of yours names it as a working directory, root, executable, open or mapped file, command-line argument, or `TMPDIR`/`TMP`/`TEMP` value (every thread's working directory, root and open files count, because a thread that called `unshare(CLONE_FS)` or `unshare(CLONE_FILES)` has its own), no argument or other environment value mentions its path anywhere in its text (`--directory=/tmp/site`, `PATH=/tmp/venv/bin:...`), no absolute `:`-separated part of such an environment value is inside it as written, normalized or resolved (so a `PATH` entry that is a link into the tree keeps it), and none has a `HOME`, `PYTHONPATH` entry, `XDG_*` or `*_CACHE_DIR` directory, or the directory of a file an argument names or of an absolute argument that names nothing any more (a script unlinked after it started), inside it or above it, and none has a working directory, root or open directory that is the temp root itself (`/tmp` for `/tmp/site`). A relative argument is read against the main thread's current working directory, so a script started by a relative name without a shell (`python main.py` in `/tmp/job`), which then left that directory, does not keep its tree. A thread in another mount namespace, such as one of a rootless container, is also matched by the device and inode of its working directory, root and open files and its process's mapped files (against the tree's entries, and against the temp root for a working directory, root or open directory there), and a mount any thread sees, whatever its uid, of the tree or of a directory inside it keeps the tree. A mount in another mount namespace of the temp root or of a directory above it keeps every path in that temp root while that namespace runs, because it can reach them under names of its own: snap apps and containers started with `-v /tmp:/tmp` delay reclaim this way. When that namespace's `/` is the same mount as here (same point, device and root), as a systemd service's own namespace has, a mount it shares with this one does not count, because it sees the entries under the same names; a container with a root of its own still counts, even for a `/tmp` mount identical to this one. A second mount of the temp root or of a directory above it in your own namespace, such as a bind of `/tmp` on `/var/tmp`, gives each path a second name that is checked like its own, so a process working in `/var/tmp/site` keeps `/tmp/site`. A directory that holds a socket file is always kept. One of your processes whose `/proc` entries cannot be read, or that has a relative `PYTHONPATH`, `HOME`, `TMPDIR` or `*_CACHE_DIR` value or an empty `PYTHONPATH` entry, keeps every path as `unprovable` (`PIP_NO_CACHE_DIR` is a switch, not a directory), so run it from your own terminal, not an agent sandbox. A `/proc` mounted with `hidepid` or `subset=pid` hides other users' processes and their mounts, so it keeps every path as `unprovable` too. The exception is a process the kernel marks not dumpable, such as `ssh-agent`: like another user's process it is skipped, and it is named on stderr; only its command line counts, so a path such a process has open or works in can still be removed. One that still holds a capability, such as a `setcap` server or `gnome-keyring-daemon`, is counted as unreadable instead, so it keeps every path, and so is one whose main thread exited while its other threads still run. A process that has exited, including a zombie its parent has not reaped yet, holds nothing and is skipped without being named, also when it exits during the check. The removal is pinned to the inode the checks saw (`temp_reclaim`, `pinned_fs.remove_tree_pinned`). Exit 0 when every path was removed (or would be, with `--dry-run`), 1 when any was kept, 2 off Linux. |
| `kirocrew mcp reload <server>` | Recycle one MCP server's pooled backends on the running MCP gateway daemon, so the next session to use it starts a fresh process. Idle backends stop at once; in-use ones finish their in-flight calls and are stopped within the 60 s blue-green drain deadline; connection-private ones end with their session. Sent as the `recycle-server` control frame on the daemon's existing uid-gated socket (`daemon_control.recycle_server`) and SEL-audited. For a boot-time input the pool key cannot see (a token read from a file at start-up); `mcp.json` edits already apply without it. Exits 1 when no daemon is running or it refuses. Rules: [mcp-gateway-daemon-lifecycle](mcp-gateway-daemon-lifecycle.md#recycling-one-server). |
| `kirocrew cron add/list/remove` | Manage cron jobs. `add` registers every job kind the store accepts — an agent prompt, `--script FILE.py:FUNC` (a zero-token Python function that must already live under `<config_dir>/crons/`; the CLI registers, it does not copy) or `--command SHELL` — on exactly one of `--every`, `--cron` or one-shot `--at` (`--timezone` applies to `--cron` and `--at`, and is refused with `--every`), plus `--channel ID` (the Slack channel results post to), `--silent` (no auto-delivery; the agent sends its own notifications), `--timeout`/`--timeout-secs`, `--auto-pause-after N` (consecutive failures before auto-pause, `0` = never, which, once the job keeps failing, waits 5 minutes before each further run, doubling per failure up to one hour; also on `cron update`), `--alert-after N` (consecutive failures before the failure message is sent, default 1; the bell still records every failure; also on `cron update`), `--model`, `--[no-]persistent-session`, `--[no-]minimal-context`, `--hide-in-chat`, `--strict-schedule` (no jitter, [learn-cron-dashboard.md § Strict Schedule](learn-cron-dashboard.md#strict-schedule-strict_schedule); also on `cron update`, where `--no-strict-schedule` turns the jitter back on), `--on-tab-close resume|fresh` (what the job's tab shows when a run reopens it after the person closed it, [learn-cron-dashboard.md § Fresh Tab After a Close](learn-cron-dashboard.md#fresh-tab-after-a-close-on_tab_close); also on `cron update`) and `--project-path DIR` (the agent session's project directory, see [learn-cron-dashboard.md § Project Directory](learn-cron-dashboard.md#project-directory-project_path); also on `cron update`, where `--project-path=` clears it; `cron list` prints it). `--header TEXT` sets the caption the job's result posts start with in place of `⏰ *Cron: <name>*`, and `--no-header` posts none ([learn-cron-dashboard.md § Result Caption](learn-cron-dashboard.md#result-caption-header); also on `cron update`, where `--header=` goes back to the default; `cron list` prints it). `--agent NAME` sits outside the kind group: with `--script` it must resolve to a Bot through `split_cron_agent_member`, and the job is bound to it (`member_id`), the binding the record door reads, so the script's `ctx.crew_log_append` feeds that Bot's page; a template name with `--script`, and any `--agent` with `--command`, are refused with exit 1, and `cron list` prints the binding as `bot: <id>`. `cron list` and `cron add` name a job's zone by its IANA name (`At 9:00 AM Asia/Seoul`), as the Schedule page does, not by an abbreviation. Every field is forwarded into ONE locked `CronService.add_job` (no post-create mutation + second `_save()`), a script body or command is vetted at registration by the same `_vet_script_file`/`_vet_shell_command` gates `cron_add` uses, and any refusal prints on stderr and exits non-zero with nothing written (2 for an argparse flag-combination error, 1 for a validation, security or store refusal) — the headless contract an installer relies on. The `capabilities.cron` governance gate is applied at authoring (`_vet_cron_capability_governance`, keyed `cron:cli_add`) as `cron_add` does, so a job authored under a disabled capability is refused rather than stored unrunnable. Session-shape defaults are `CronService.add_job`'s own (`persistent_session=True`, `minimal_context=False`); pass `--no-persistent-session --minimal-context` for a script/command job. `--managed-by KEY` records an installer's provenance key on the job (`CronJob.managed_by`, ASCII `[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}`, create-only, persisted only when set so an unmanaged store keeps its bytes). The key is unique: `CronService.add_managed_job` checks it through the shared locked check-then-append core (`_persist_add_if_absent_locked` with a key predicate) and refuses a second `add` under it, so an installer that re-runs never duplicates its job. An explicit empty `--managed-by ""` is refused, never read as "unmanaged", so an installer whose key variable is unset cannot store a keyless job on every run. `remove --managed-by KEY` is the matching uninstall; it validates the key first (every unmanaged job carries an empty key, so `--managed-by ""` must never match) and probes `raise_if_store_unreadable` so an unreadable store refuses instead of reporting nothing to remove. A re-install is remove then add, which mints a fresh id. There is deliberately no replace-in-place: every run-driven removal (a script raising `Done`, a one-shot consumed on completion, a deferred removal) deletes its row by id with no record of the definition the run started from, so a same-id replacement would be deleted by the run it replaced. Replace-in-place needs a definition-generation fence on those removals first. `update` also takes `--name`, `--message`, `--channel` (`--channel=` clears it), `--agent` (`--agent=` resets it to the default agent), and `--model`, `--timezone`, `--[no-]persistent-session`, `--[no-]minimal-context`, `--[no-]hide-in-chat`, `--[no-]strict-schedule` and `--[no-]silent`, with `add`'s meanings, through the same one locked `CronService.update_job` as its other flags, so the job keeps its id and run history; a flag left out leaves its setting alone, `--model=` clears the override and `--timezone=` resets the job to the configured zone. It has no `--timeout`: argparse already reads `update --timeout N` as an abbreviation of `--timeout-secs`, and a new flag would change what that command line does. `--every` on `add` and `update` takes seconds or a number with an `s`, `m`, `h` or `d` unit (`1h`, as `cron list` prints it back), through `cli_arg_types.interval_secs`; any other value exits 2 with a reason naming seconds and an example. `add --every N` below the store's 60 s minimum (`build_job` raises it, where `update` refuses it) is still stored at that minimum, with a `Warning:` on stderr from `cron_service.schedule.raised_interval_warning` naming the interval the job runs at (`POST /api/crons` returns the same line in its `warnings` list). `add --every 0` and a blank `--cron` are refused with a reason naming that flag (the parser already refuses two schedule flags together, exit 2); on `update` they name no schedule, so it warns on stderr, leaves the schedule unchanged and applies any other field, and an unknown id still fails `Job not found` (an unreadable store refuses on `raise_if_store_unreadable` first, so it never reads as a missing id). `add` also refuses a job name that is empty once edge whitespace and hidden characters are removed (`sanitize_string`; `Error: name is required`, exit 1, nothing written), as `cron_add` and `POST /api/crons` do. `remove <id>` with an unknown id writes `Job not found: <id>` to stderr and exits 1, so `cron remove x && next` stops. Run by a person at a terminal with a gateway up, `remove` first ends the job's run in progress through the gateway's Cancel run, as the Schedule page's delete ends it, and prints `Cancelled the run in progress: <id>`; agents and jobs use the cron tools, which end runs themselves (learn-cron-dashboard.md, *Deleting a running job ends its run*). An `update` with no field to change or with both `--every` and `--cron` (its parser takes both), an unknown id on `update`, `pause` or `resume`, any failed `trigger` request, and a script `preview` refuses before running it write their line to stderr the same way and exit 1. `remove --managed-by KEY` that matches no job prints `No job is managed by: KEY` and exits 0: an uninstall with nothing left to remove has done its job. `--folder NAME|ID` on `add` and `update` resolves through the same `mcp_cron._resolve_cron_folder_via` the `cron_add`/`cron_update` tools use (empty ungroups on `update`; exact id, then case-insensitive name; an ambiguous name, an unreadable `cron_folders.json` or an id-shaped miss is refused). A missing name is created by POSTing to the running gateway's `/api/cron-folders` (`cli_commands_gateway_api._create_cron_folder`, peer-verified with `X-Internal-Secret`), so the create runs under the dashboard's folder lock and `DashboardState.create_cron_folder`; the CLI never writes `cron_folders.json`, and with no gateway only an existing folder resolves. The job is then filed by the same locked `add_job`/`update_job`, after every vet so a refused job creates no folder. `cron list` prints each job's folder and takes a read-only `--folder NAME|ID` filter (`-` or `--folder=` for ungrouped; an unknown or ambiguous reference exits 1). `cron list --json` prints `{"jobs": [...]}` instead, one object per job with `id`, `name`, `enabled`, `schedule` (the `CronSchedule` fields), `last_run_ts` and `last_status`, read from the job store that an agent's sandbox seals read-only rather than from the run history it hides, so a script cron can see when each job last ran (`test/test_cron_list_json.py`). The text listing marks a job whose run is in flight `[running since HH:MM UTC]` from that run's `cron-running/` marker (`cron_inflight.running_since_by_job`, which the `cron_list` tool and the channel `cron list` share), counting only a marker whose writer is alive here (`owner_alive() is True`), so one a crashed gateway left marks nothing. The row's icon reflects the job's health as `kirocrew doctor` reads it: a job `CronJob.health()` classifies (the one classifier; the doctor asks it of the job it builds from each stored record, so the two commands cannot disagree) shows ❌ in place of ✅ with a line under the row, `last run failed (<n> in a row): <last_error>` for a still-scheduled failure (no streak count for a single failure) or `auto-paused after <n> failures in a row: <last_error>  Fix: \`kirocrew cron resume <id>\` once the cause is fixed` for an auto-pause (`after a failed run` for one failure; no cause when nothing was counted, as after a gateway hard exit, where `last_error` names it), so an auto-paused job reads differently from one the person paused, which keeps ⏸ and gets no note; `last_error` is a run's free text and goes through the list's cell cleaning and escape-aware clip (`_cron_list_cell`, `_cron_list_clip`, capped at `_CRON_LIST_ERROR_CHARS`), so it cannot break the row or reach the terminal live. Healthy (✅), paused (⏸) and never-runs (⚠) jobs keep their icons. Pinned by `test/test_cron_list_failing_jobs.py`. On `add` and `update`, `--model` on an agent job that names no crew member is checked against the running gateway's `/api/models` list (`cli_models.unoffered_model_error`): a name the list does not hold exits 1 naming the closest names, with nothing written. A name passes when it folds to a listed name, or the id a session is sent for it folds to the id sent for a listed name (`KiroCrewConfig.acp_effective_model`, so a registry key such as `opus-4.8-1m` goes to kiro as `claude-opus-4.8`), the way the session's explicit-pick guard folds it (letter case, the catalog spelling, a pair-id harness's bare model id). The check is skipped with no gateway, a degraded or cold answer, an empty or auto-only list, or a list whose only other row is the configured default the gateway adds while the backend has advertised none (Strands never does; the others until their first session), and for a `--script`/`--command` job or a member job (a member may run on its own harness). |
| `kirocrew spawn run/list` | Manage background subagents (`run --async` returns without waiting for the result); `list` shows only runs no session started, such as the CLI's own and an app's (it sends no session key, so a chat-started run is not listed) and also shows accepted spawns that have not started (🕒, with why they wait) or wait to resume |
| `kirocrew models [NAME] [--json] [--port N]` | List the model names `--model` accepts for the configured backend: each row's exact `--model` string, its label, and `*` on the configured `agent.model` (unset reads as `auto`). The list is the running gateway's own `GET /api/models` answer, the one the dashboard picker shows, read through the owner-verified secret send `kirocrew spawn` uses (`cli_models.py`), so the CLI never spawns `kiro-cli` itself. `/api/models` is on `_MIXED_INTERNAL_API_PATHS` for that send: loopback plus `X-Internal-Secret` is admitted beside the picker's cookie, and a non-loopback request still needs the cookie. With `NAME` it says whether the name is listed (`auto` always is) and, when not, up to three closest names (case-insensitive), exiting 1. A degraded answer (signed out, list unavailable) or no reachable gateway prints the reason and exits 1. So does a cold answer, the lone `auto` row marked `"cold": true` that a route starting no probe serves until a session records the account's list: it prints `model list not recorded yet for this account; start a chat, then try again` (`{"error": ...}` with `--json`) and judges no name against that row, as the picker keeps a pinned name while cold. `--json` prints `{default, models: [{name, label, description, default}]}`, or `{name, valid, closest}` with `NAME`. It cannot say a cached list is stale: the endpoint does not report the list's age. A human and script command: the model picks models through `session_set_model` and `set_model`, so it has no MCP twin. |
| `kirocrew app install/list/enable/disable/update/uninstall` | Manage App Kit apps. Uninstall preserves `apps/<name>/data/` by default. `list` reads the files and prints NAME, VERSION, STATUS, PERMISSIONS and DISPLAY NAME on stdout, one row per app; PERMISSIONS is `waiting` for an enabled app whose page asks the owner to approve permissions (the `permissionsWaiting` field of a `GET /api/apps` row), `-` otherwise, and `?` when it cannot tell: in an agent's sandboxed shell (the launch mark, or `agent_confinement_evidence`), whose mask hides the approved set and would make every declared entry read as waiting, or when the read raises an error. When any row reads `waiting`, one line on stderr says those permissions stay off until approved on the app's page in the dashboard, and when any reads `?`, one says the dashboard's Library shows them. `install`, `enable`, `disable`, `update` and `uninstall` are sent to a running gateway over its owner-only dashboard socket (`app_lifecycle_client`), so the change is live at once; `install` sends the source directory as an absolute path. A refusal from that gateway exits 1 with the gateway's reason and the dashboard control for the same verb (`_DASHBOARD_REMEDY_BY_ACTION`): the app's toggle for `enable` and `disable`, Update (or Sync) on the app's page for `update`, and Uninstall on that page for `uninstall`. For an `install` or `update`, the CLI first reads the serving gateway's `GET /api/version` over the same socket, right after minting the two-minute credential, and then prints which gateway decided and its version, plus the CLI's own when they differ; a refusal from a gateway on a different version adds `kirocrew restart`. A gateway that does not name its version gets the plain answer. A `minKiroCrewVersion` refusal from the install route carries `code: kirocrew_version_too_old`. An `install` source that is a git URL (`https://`, `ssh://` or `user@host:path`, refused when it is plaintext, carries a password or token, or has a query or fragment) is first cloned by the CLI with the operator's own git credentials into a new folder of its own under `<data home>/app-git-checkouts/`, and the folder holding its `app.json` (the repository root, its one top-level folder holding one, or `--subdirectory`) is what is installed; `--ref` picks a branch or tag ([app-kit-platform §38](app-kit-platform.md#38-a-git-url-install-is-a-folder-install-of-the-operators-own-clone)). With no gateway reachable, `install`, `enable`, `disable` and `uninstall` edit the files alone and the change lands at the next gateway start, except that a gateway already running (the CLI cannot reach one on Windows or from a sandboxed shell) re-reads an app's crons and hooks from those files within a minute; the app's backend process still starts or stops only at that next start, and the file-only `enable`/`disable` message says so, except that a file-only `enable` of a backend that start refuses on this host (an exec, shell-launcher, backend on native Windows) prints `exec_backend_platform_refusal`'s reason in place of the restart advice, as the dashboard enable's `backend_refused` does. A file-only `enable` or `disable` of a shipped built-in that has no record yet (a data home no gateway has started in) first writes the built-in records a gateway start writes, so `kirocrew app enable workflows` works before the first start. `enable` and `disable` of a built-in that folded into a core setting (`_FOLDED_BUILTIN_SWITCHES`: `command-bar`, `projects`, `channels`) write that setting instead and ask no gateway (`builtin_fold.set_folded_switch`), unless an app a user installed holds the name. `kirocrew app import --install` stays file-only on purpose: it leaves the converted app off and unregistered, and the later `app enable` is the step that reaches the gateway. `disable` and `uninstall` check the name first: an empty name, `.`, or one holding `..`, `/` or `\` exits 1 before the gateway is asked and before any cleanup runs. A deregistration that reports errors prints each one and exits 1. `uninstall` still removes the app's files first, since it has no `--force` and stopping would leave such an app impossible to remove. A bare `kirocrew app` (no sub-action, the subparser is not `required`) or an unknown one prints its usage line to stderr and exits 2, the argparse convention, so a script does not read 0 after a typo. |
| `kirocrew app update NAME [--source DIR] [--approve-permissions]` | Update an installed app in place: what the dashboard's Sync does, from a terminal. The gateway stops the app's backend, replaces its files from `--source` (made absolute by the CLI, since the gateway resolves paths against its own working directory) or, without the flag, from the app's recorded source (where it was installed or last updated from; a `--source` update moves it), keeps `data/`, the app secret and the enabled state, re-registers the new manifest and restarts the backend. A version that newly asks for `permissions.sessionApproval` is left disabled for re-consent in the dashboard; the printed message says so. A version that gains something at once is listed and asked for first (`apps/update_ask.py`); `--approve-permissions` answers yes where nobody can type it, and a command run inside the agent's sandbox (the launch mark, or `agent_confinement_evidence`) is refused with or without it. Unlike its siblings it has NO file-only path: with no gateway reachable it exits 1 having changed nothing, because swapping the files while a gateway serves the old tree is the half-updated state the route exists to prevent (and fails outright on Windows while the backend holds files open). On native Windows (no `socket.AF_UNIX`, so no dashboard socket) it refuses before reading any secret, saying the verb is not available there and pointing at the app page's Update (or Sync) button; `--help` names the limit. An empty `--source` (an unset shell variable) is refused rather than read as the current directory or as the recorded source. |
| `kirocrew app config NAME [get \| set KEY VALUE]` | Read or set an installed app's config from a terminal. `get` (also the bare form) prints whatever JSON the gateway's `GET /api/apps/<name>/config` answers, indented, with control and non-ASCII characters escaped; on an app with no config yet the generic handler seeds `data/config.json` with `{}`. `set` reads that config, sets ONE top-level KEY to VALUE and PUTs the whole object back. KEY is literal (no dot-paths, unlike `kirocrew config set`: `a.b` is one key); VALUE is typed the way `kirocrew config set` types it (`cli_config_values._parse_value`), so a JSON string literal (`'"0123"'`) keeps text such as `0123` as typed, and `set KEY <object>` replaces that key's whole value. `set` writes only where the host's generic config handler answers, which it knows by the `ETag` that handler's GET sends (an app that serves its own config route, or a gateway older than this command, sends none, and is refused with nothing set); it reports success only when the PUT's answer carries `ok: true`. A config that is not a JSON object or would hold NaN or Infinity is refused with nothing set too. A timeout says the value may or may not have been set, and every other failure after the PUT is sent prints the gateway's reason and the `get` to run, claiming no write. `set` runs none of an app's own checks, so a value the app's own settings page would refuse can be stored; for such an app, prefer that page. The PUT sends the GET's `ETag` back as `If-Match`, so a change in between (another `set`, the dashboard, the app) is refused with 412 `config_changed` and nothing set, and running it again applies it to the new config. The app sees the value the next time it reads its config. Gateway only, like `update`: the CLI writes no file, and with no gateway reachable it exits 1 with nothing set, saying to start the gateway. On native Windows (no `socket.AF_UNIX`) it refuses before reading any secret and names the app's `apps/<name>/data/config.json` under the data home. No MCP twin: `set` is an owner-only write the gate refuses to MCP and internal-secret callers and to sandboxed shells (like `kirocrew config pending`), and `get` is a read like `kirocrew app list` and `app info`, which have none either. |
| `kirocrew app uninstall NAME --purge-data` | Explicitly uninstall an app and permanently delete its app data. |
| `kirocrew app dev <name> [--off] [--confirm-out-of-install-root]` | Toggle an installed app into/out of dev mode (no-store UI serving + live reload on file change). See [App Dev Mode](#app-dev-mode). |
| `kirocrew app import <package-dir> [--out DIR] [--name NAME] [--install]` | Convert a manifest-declared plugin package into an app directory, reporting every kind that has no target. Reads and copies only; nothing in the package is executed. See [plugin-import.md](plugin-import.md). |
| `kirocrew app info <name>` | Show app details |
| `kirocrew app startup <name> [--revoke]` | Approve (or withdraw) an app's `ui.startup` module at its current version and the SHA-256 of its `ui/` scripts, so the owner's dashboard mounts it on every load. Writes `member-records/app-startup/<name>.json` (`apps.protected_app_state`), which the agent sandbox hides in every mode, and refuses a process that shows agent confinement. It is an operator verb with no MCP tool on purpose: an agent must not approve code that runs in the owner's dashboard. See [`ui.startup`](../../app-kit/manifest-reference.md#uistartup--code-that-runs-while-the-dashboard-is-open). |
| `kirocrew app init <name> [--dir DIR] [--backend] [--ui] [--cron]` | Scaffold a new app (name in kebab-case) into `--dir` (default: current directory). `--backend` includes a backend stub, `--ui` a UI frontend (ESM + Vite), `--cron` a sample cron job. The scaffolded `README.md` names the main `contributes` keys and permissions and links the App Kit docs and the manifest reference; `app init --help` links both pages |
| `kirocrew learn add/list/remove` | Manage learned corrections. `add` takes `--category` (default `knowledge`) and `--negative` (the thing to avoid, without "do not"). `remove --repo-scope SCOPE` removes only lessons carrying that repo scope (`--repo-scope=` targets only unscoped ones); without it a matching substring removes the lesson at every scope. `add --applies always\|on_topic` states the lesson's tier with the same two values, the same `LEARN_ADD_SCHEMA` check and the same origin gate as the `learn_add` tool's `applies` field; omitted, the row is unstated. `remove <query>` that matches no lesson writes `No lessons match: <query>` to stderr and exits 1, so a script can tell a miss from a delete. `add` refused because `memory.persistence_enabled` or `memory.writes_enabled` is off writes `Lesson NOT saved: ...` to stderr and exits 1, like a store refusal. `list` prints a lesson's repo scope with terminal controls stripped, and prints ` (scope: unusable)` instead when the credential redactor would change the scope either as stored or as printed. `add` that removes stored lessons prints each removed rule redacted, stripped of terminal controls and redacted again; a rule on which that order and strip-then-redact disagree is printed as the redaction tag alone. A SQLite error from `memory.db` is one `Error: <message>` line on stderr and exit 1, as for `kirocrew memory`; when SQLite reports the file damaged, the gateway's copy-and-rename advice naming it follows; the verb moves and renames nothing. |
| `kirocrew skills list/show` | Read-only inspection of skills (`cli_skills.py`). `list` prints pending candidates by default (`--live` for the live catalog, `--all` for both, `--json`), at most 500 rows per section. A cold live-catalog read waits up to 30 seconds for discovery; if it is still incomplete, the output says to keep the gateway running and retry. `show <slug>` prints one pending candidate through `SkillsLoader.get_pending_skill`, the dashboard detail read, whole or refused as `candidate_unreadable`. Approval and dismissal stay in the dashboard. |
| `kirocrew run TASK.md` | Run an autonomous task from a spec file. `--fresh` ignores the checkpoint and starts over; `--no-test` skips the build/test verification after each step. A host that cannot sandbox the run's planning session (`SandboxUnavailableError`, `SandboxCeilingUnsealable`) prints `❌ Task failed (<name>): ` and the refusal's own text as one stderr line and exits 1; the traceback is logged at DEBUG only |
| `kirocrew token` | Print a dashboard access URL with auth token. The link must be opened within 5 minutes (`LINK_WINDOW_SECS`, or `--ttl` when that is shorter); `--ttl` sets the lifetime of the credential the link is exchanged for (default `20h`), which is not how long the browser stays signed in: the dashboard's refresh cookie renews the session, and each renewal gives the refresh cookie another 30 days (`MAX_REFRESH_TTL_SECS`), so the browser stays signed in until `kirocrew logout` unless it goes unused for 30 days; `--port` the dashboard port (default from `KIROCREW_PORT` or `dashboard.url`), and `--embed-parent-port` names a parent dashboard port whose loopback origins may frame this dashboard (multi-instance embed). After the URL lines it prints one line on stderr naming the Kiro Crew the URL is for by the first 8 characters of its gateway id (`This sign-in URL is for the Kiro Crew with id <id>.`), read from that gateway's `GET /api/health` over loopback with a 2 s budget; see Token Command Output Streams |
| `kirocrew token --bearer` | Print a session credential alone on stdout, for a client to send in `Authorization: Bearer` to the Crew API paths under `/v1/`. `POST /v1/chat/completions` does not read that header; it keeps `?token=` and the cookie. It asks `/api/token/local?kind=session` over the same peer-verified connection as `kirocrew token`, honours `--ttl`, and prints no URL. See [dashboard-token-auth](dashboard-token-auth.md), "Crew API paths". |
| `kirocrew grants requests [--json]` / `show <request_id> [--json]` / `approve <request_id>` / `deny <request_id> [-y]` | The machine owner answers an app's local grant request from a terminal, with no dashboard open (`cli_grants.py`, `test_cli_grants.py`). `requests` lists what waits (`GET /v1/crew/owner/grant-requests`), `show` prints one request, and `approve` and `deny` answer one (`POST /v1/crew/owner/grant-requests/{request_id}/decision`). The commands hold no authority of their own: each call mints a two-minute owner credential through `/api/token/local?kind=session` over the same peer-verified connection as `kirocrew token`, sends it as `Authorization: Bearer`, and never prints, logs or stores it; the gateway's host-owner gate decides. `show` and `approve` print all the request carries (the app's name and `client_id`, each marked as reported by the app and not verified, the scopes, Bots and entitlements asked for, the scope notices and the sample chat titles), with every such text confined to one line with no control or format character. No command prints the request's `user_code`, as text or with `--json`: the owner reads it on the app's own screen, so a typed code shows that the owner looked at that app. `approve` gives what the route gives when the flags are left out (every scope asked for except `bots:chat`, no Bot, memory `read`, the Global memory switch off); `--scope`, `--bot`, `--entitlement`, `--memory`, `--no-chat-titles` and `--memory-global` choose otherwise, and a value the app did not ask for is refused before the prompt. `approve` refuses to run from an agent session's shell (`mcp_caller.resolve_own_identity()` names a session or cannot answer) and without an interactive terminal, both before anything is sent, and then asks the owner to type the request's `user_code`, the code the app shows on its own screen; there is no flag that stands in for the person. Those three keep an agent or a script from running the verb and authorize nothing. Every approval that is asked for and known not to be given writes one `denied` SEL row (`cli_grants.approve`), whether the command refused it or the gateway did; its `error` is the reason: `agent-session`, `no-terminal`, `bad-request-id`, `already-answered`, `not-requested`, `not-confirmed`, `code-mismatch`, `interrupted`, `gateway-refused`, `gateway-error`, `gateway-not-verified` or `gateway-unavailable`. A row that cannot be written is a warning on stderr. A decision answered with a server error, another HTTP status not proven to precede the write (including 3xx and 429), an unusable success body, or no answer (a connection that dropped, a timeout, the owner's Ctrl-C while the gateway answers) writes no row: the command says the outcome is unknown and how to check it, and the gateway's own row is the record. The deny rules `self-protection-grants-approve` and `self-protection-grants-approve-argv` refuse the verb to an agent's shell as well, and the `grants` parser and each of its verbs take no abbreviated flag (`allow_abbrev=False`): `kirocrew grants --po 8080 requests` is a usage error (exit 2), so only a spelling the deny floor reads runs. `deny` only refuses, so it runs anywhere; without a terminal it needs `--yes`. `--json` prints the route's own answer without `user_code`, for a script. Exit code 0 when the command did what was asked, else 1 with one line on stderr (`{"error": ...}` on stdout with `--json`) |
| `kirocrew grants resume-bot BOT [-y]` | The machine owner resumes one paused Bot and its workers from a terminal, with no dashboard open (`cli_grants_held._resume_bot`), such as a Bot that the end of a remote credential paused (`dashboard/remote_woken.py`). It calls the route that Resume on the Bot's profile calls (`POST /api/chat/slots/{slot}/crew-workers/resume`) with the two-minute owner credential of the row above, after the person check of `approve` and a question that `--yes` skips. One that is known not to be done writes one `denied` SEL row (`cli_grants.resume-bot`, `resources` `bot=<name>`). It exits 1 when a part of the work could not go on yet. Both deny rules for `approve` name this verb too |
| `kirocrew grants create-remote NAME --scope SCOPE [--scope SCOPE ...] [--days N]` | The machine owner makes a credential for their own program on another machine (`cli_grants_held._create_remote`; `POST /v1/crew/owner/grants` with `kind: owner_remote`; "Remote owner credential" in [dashboard-token-auth](dashboard-token-auth.md)). `--scope` takes `responses:write`, `approvals:answer`, `bots:manage`, `owner:read` and `bots:restart` (refused without `bots:manage`, before the owner is asked); `--days` is 1 to 90, 30 when left out. It uses the credential, the calls and the person check of `approve`: it refuses an agent session's shell and a run without an interactive terminal before anything is sent. It prints what each scope allows, that `responses:write` alone reaches, without asking, every tool the owner approved in advance (the agent's settings, a hook, Trust, which a Bot with no approval mode set is on), that whoever has the secret can use nearly every tool while YOLO is on, so what a Bot can read may be sent out and the credential should have the fewest scopes and days and be revoked when unused, that any other tool waits for an answer, that its turns start no Crew sub-agent, job or other session, that what the engine starts ends with the turn, that an allowed shell command can do what the owner's shell can, and, with `responses:write` and `approvals:answer` together, that the program can allow its own turns' tools. It then asks for the name typed again; there is no `--yes`. The secret is printed once. A credential that is known not to be made writes one `denied` SEL row (`cli_grants.create-remote`, `resources` `name=<name>`); one whose answer was lost writes none and says to check `kirocrew grants list`. Both deny rules for `approve` name this verb too |
| `kirocrew grants renew-remote GRANT_ID [--days N]` | The machine owner gives a credential made with `create-remote` a new secret and a new end (`cli_grants_held._renew_remote`; `POST /v1/crew/owner/grants/{grant_id}/renew`). It runs through the same function as `create-remote` (`_issue_remote`), so the checks, the name typed again, the secret printed once and the audit are the same. Before it mints the owner token that looks the credential up, the owner types its id again; the audit row is `cli_grants.renew-remote` with `grant=<id>`. It shows the name, the scopes and the new end, and says that the old secret stops working. The id, name and scopes stay. An expired credential can be renewed; a revoked one cannot. Both deny rules for `approve` name this verb too |
| `kirocrew grants list [--status active\|paused] [--json]` / `pause <grant_id>` / `resume <grant_id> [-y]` / `revoke <grant_id> [-y]` | The machine owner manages the grants apps already hold from a terminal, with no dashboard open (`cli_grants_held.py`, `test_cli_grants_held.py`). Each command is a client of one Owner route and uses the credential, the calls and the checks of the commands in the row above; the gateway does the work and writes its own SEL rows (`local_auth.pause`, `local_auth.resume`, `local_auth.revoke`: `requested`, then the outcome once the change is made), so there is no second copy of a pause, a resume or a revoke. `list` reads `GET /v1/crew/owner/grants` page after page (`limit=100`, then `after`) and prints one row for each grant that works now, active or paused: a grant an app asked for through local authorization (`kind` `local`) and the grant of each App the owner turned on (`kind` `installed`). The row shows the kind; an installed App's grant has no expiry (`expires_at` null) and shows `never`. A revoked or expired grant is not listed, except a remote owner credential past its end, which can be renewed: it shows the status `ended`, and `pause` and `resume` of it send nothing, say how to renew it and write one `denied` row (`ended`). `--json` prints the rows as the route answers them, so there it keeps its recorded `status` and `expires_at` tells it apart. A row carries no token and no code. It only reads, so like `requests` and `show` it runs from a pipe and from an agent session. `pause` sends `PATCH /v1/crew/owner/grants/{grant_id}` with `{"status": "paused"}` and nothing else, `resume` sends `POST /v1/crew/owner/grants/{grant_id}/resume`, and `revoke` sends `DELETE /v1/crew/owner/grants/{grant_id}`. These three change what an app may do, so each refuses to run from an agent session's shell and without an interactive terminal, both before anything is sent and with or without `--yes` (`cli_grants._refuse_without_a_person`, the check `approve` uses). `resume` gives access back and `revoke` cannot be undone, so each prints the grant, its kind included, and asks `[y/N]`; a local grant's app name and client id are marked as reported by the app and not verified, and an installed App's are not, because the gateway set them (its manifest's name and its installed name); `--yes` skips only that question. `pause` asks nothing; for an installed App's grant it says that pausing does not turn the App off and that only `kirocrew grants resume` ends the pause (an enable keeps a pause the owner made). A grant that is already paused (`pause`) or already active (`resume`) is said to be so, exit 0, with nothing sent; an installed App's grant that the App's disable paused (`pause.by` `app_off`) is also said to resume when the App is enabled while the preview is on. For an id the list does not hold, `resume` and `revoke` still ask, then send, and the route's own refusal is printed. After a revoke the command says it cannot be undone and what gives access again: a local grant's app has to ask again; for an installed App's grant it says that revoking does not turn the App on or off, and that the App gets a new grant the next time it is enabled while the feature preview "Let installed Apps chat with your Bots" (`installed_app_crew_api`) is on: Enable on the App's page, after Disable when the App is on, or `kirocrew app enable <name>`, which also works on an App that is already on (a gateway start makes none). `revoke` says the same in the summary before its question. The grant's row says neither whether its App is on nor whether the preview is on, so no line the commands print says either, and each line holds in every such state (`test_revoke_of_an_installed_grant_claims_no_state_of_its_app`, `test_pause_of_an_installed_grant_claims_no_state_of_its_app`). For a grant the App's disable paused (`pause.by` `app_off`), `pause` and `resume` say that it resumes when the App is enabled while the preview is on; for an id the list did not hold, whose kind is not known, it says only that it cannot be undone. A resume of an installed App's grant that the App's disable paused is refused by the route (409 `app_off`, before anything is written), and the command prints that refusal. Every change that is asked for and known not to be done writes one `denied` SEL row (`cli_grants.pause`, `cli_grants.resume` or `cli_grants.revoke`, `resources` `grant=<id>`), whose `error` is the reason: `agent-session`, `no-terminal`, `bad-grant-id`, `not-confirmed`, `interrupted`, `gateway-refused`, `gateway-error` (the list of grants or the credential, read before the change is sent, was answered with a status not proven to be a refusal), `gateway-not-verified` or `gateway-unavailable`. A change whose answer is a server error or is lost writes no row: the command says the outcome is unknown and to check with `kirocrew grants list`. The two deny rules name `resume`, which gives access back, and not `pause` or `revoke`, which only take it away: for those two the command's own check is the one that refuses an agent session. Not served here: the route's `bots` and `entitlements` fields (dropping a Bot or an entitlement) and the grant's decisions. Exit code 0 when the command did what was asked, else 1 with one line on stderr (`{"error": ...}` on stdout with `--json`) |
| `kirocrew open [SESSION] [--print]` | Open the Kiro Crew desktop app on a session through its `kirocrew://chat?sid=<key>` URL scheme, or bring the app forward with no session. `--print` writes the URL and opens nothing. The key is checked against the same `sid` grammar as the desktop resolver (`website/electron/deep-link.js`) and a refused key exits 2; a percent-encoded key, as the dashboard URL's `?sid=` shows it, is decoded once first. That resolver accepts three further shapes the verb does not build, `kirocrew://apps/detail/<name>` (one app's detail page; `<name>` in the manifest's kebab-case app-name grammar, no query), `kirocrew://remote-crew/add?host=…` (Settings → Remote Crew's add form, filled in; see [instances § Adding a crew from a link](instances.md#adding-a-crew-from-a-link)) and `kirocrew://members[?member=<name>]` (the Bots page, on the Bot whose roster `name`, its config key, is `<name>`): a program that wants one opens the URL itself. On macOS and Linux the URL goes to `/usr/bin/open` / `/usr/bin/xdg-open` and the command exits 1 when the launcher reports that no application handles the scheme, or, without asking it, when the host has no desktop session or launcher (a headless or SSH host); Windows uses `os.startfile`, and from Session 0 (a service or an SSH login, which have no desktop) exits 1 with the Session 0 reason without starting anything. The scheme is registered by the desktop app's installer, or for a Linux AppImage by the user launcher the app writes at startup (`website/electron/linux-desktop-integration.js`). That launcher's `Exec` sets `FUSERMOUNT_PROG` through `/usr/bin/env` when the app ran with the variable set to the absolute path, without control characters, of a regular file the user can execute, and later starts without a usable value keep it while that file stays executable, so a link also starts the AppImage on a host whose `fusermount3` is not on the `PATH`. |
| `kirocrew logout` | Revoke all active dashboard sessions, refresh chains included. A refusal (no gateway, a busy gateway, an ownership-proof refusal, an HTTP error, a not-ok body) prints its reason to stderr and exits 1, like `token`; only the success line prints to stdout, so `kirocrew logout >/dev/null` still shows a failure and a script reading stdout never parses a refusal as a result. `update approve` follows the same split. |
| `kirocrew manifest [--alias A] [-o FILE] [--url]` | Generate Slack manifest with user alias auto-populated (`--alias` overrides the detected alias, which comes from `$USER`, then the login name, then a prompt; with none of them and nothing on stdin to answer the prompt, it prints the one-line "Cannot determine username" error and exits 1; `-o` writes a file instead of stdout; `--url` prints a one-click Slack app creation URL, and given with `-o` it still prints the link and writes no file, after one stderr line saying the file was not written; the exit code is the link's) |
| `kirocrew update` | Update to latest version (git fetch, pin the upstream commit, refuse a revision whose `requires-python` this venv fails, hard reset to the pinned commit + rebuild; a diverged checkout is refused — `--force` discards its local commits, and one detached at a release tag gets a text that names the release, `--release` and `--force` instead of local commits; a successful update ends with the restart hint on every install layout). A checkout on no branch follows the first of `main`, `mainline`, `master` origin has; `--release VERSION` changes only a checkout detached exactly at a release tag (a tag at HEAD that `release_channel.release_refs` produces): it moves to the first of `release_refs(VERSION)` origin has, fetching that one tag (`--no-tags`, plus `--depth 1` on a shallow clone so a complete one stays complete; never overwriting a local tag of that name), is a no-op (exit 0) when that tag is not newer than every release tag at HEAD, and exits 1 touching nothing when no tag maps onto VERSION or origin has none. While HEAD is still the commit the update started from the divergence guard reads it as fast-forward, or as up to date when the release tag is on that same commit (a depth-1 history cannot be counted); once HEAD moves it is counted, and refused as diverged. VERSION is a plain string, so the option never exits 2 (the hub's "predates `--release`" signal); every other install ignores it | <!-- wokeignore:rule=master -->
| `kirocrew status` | Show runtime stats from running gateway |
| `kirocrew usage [--days N \| --since YYYY-MM-DD] [--by model\|agent\|channel\|session\|effort] [--json]` | Print the install's recent spend (credits, turns, and cost / tokens where reported) per day or per bucket, read from the usage store with no gateway; see [Usage Command](#usage-command) |
| `kirocrew gateway-pid [--port N]` | Print the pid of this home's gateway; see [Gateway PID Command](#gateway-pid-command) |
| `kirocrew secrets import/authorize` | The vault's `.env` importer and the owner's per-origin authorization of a Custom secret; see [Secrets Command](#secrets-command) |
| `kirocrew bench lesson-effect [--fill N] [--seed S] [--knowledge]` | The `lesson-effect` action of `kirocrew bench` (`cli_bench.py`, report built by `eval/bench/lesson_effect.py`): teaches a throwaway store made-up lessons (after `--fill` filler lessons, `--seed`) and reports for each labelled task whether the lesson it needs is stored and reaches the prompt. `--knowledge` also teaches a stale rule and a contradicting one and adds a section on the lessons the file labels as related: whether a correction's write retired its stale rule, how many wordings carry the stale rule or both rules of a contradictory pair, how many rows a rule taught twice leaves, and each lesson a write retired that no label pairs with it. |
| `kirocrew bench list/fetch/retrieval/compare/kb-retrieval/lesson-recall/lesson-budget/session-recall` | Measure the memory layer against benchmark corpora and golden sets (`cli_bench.py`): `retrieval` scores episodic recall/nDCG on a fetched corpus; `kb-retrieval`, `lesson-recall` and `session-recall` score the Knowledge Library, lesson ranking and session search; `lesson-budget` counts what the session-start lesson budget carries on a seeded made-up store (`--size`, `--seed`) and which path brings a left-out rule back; `compare` diffs two saved JSON reports. `retrieval` takes `--instances` and `--queries` (head slices for smoke runs), `--granularity` (one fragment per utterance, the default, or per session), `--timeline`, `--no-mmr`, `--no-dedup`, `--toy-embedder`, `--out-dir` and `--stem` for the report. Deterministic by default (a toy embedder); `--real-embedder` uses the configured one, and `kb-retrieval --external` adds the BEIR NFCorpus set; `session-recall --meaning` also embeds the set with this host's in-process model and scores the meaning-search leg, its routed rows, partial coverage and the leg's cost |
| `kirocrew stop` | Stop a running gateway (service-aware: stops the systemd/launchd service if active, otherwise terminates the gateway found by a cross-platform port lookup — lsof on POSIX, netstat on Windows). A service stop leaves the unit or plist enabled, so its success line says the gateway starts again at the next boot or login and names `kirocrew service disable` (the lasting stop that keeps it installed) beside `kirocrew service uninstall`. When systemd refuses the stop in any scope that runs the unit (`systemctl stop` exits non-zero: sudo or polkit denied), it reports no stop — exit 1, no port fallback, since `Restart=always` would bring a signalled gateway back — prints that scope's command to run by hand (`sudo systemctl stop kirocrew` or `systemctl --user stop kirocrew`), and audits `reason=service_stop_refused`. When no managed unit is active but `kirocrew.service` resolves to a RUNNING alias of another unit (a systemd `Alias=` an operator declared on their own unit), it refuses before the foreground path — exit 1, nothing signalled — printing that unit, its scope, and the scope-correct remedy (`systemctl --user stop <unit>` for a user-scope alias, `sudo systemctl stop <unit>` for system), and audits `reason=service_name_is_alias`. A stopped (`inactive`/`failed`) alias is not refused, since its down target cannot be the thing to stop. Pass `--port N` to bypass the service short-circuit AND the alias refusal and target a specific gateway. When the desktop app supervises this home's gateway (the `gateway.lock` holder runs from the app's `backend-dist` bundle and its first ancestor outside the bundle runs from the same app install; on Windows, where the lock hides the holder's pid, the holder is the pid in this port's fresh `run/gateway-<port>.pid` record), it refuses before the port lookup — exit 1, nothing signalled — says to quit the app, and audits `reason=desktop_app_supervised`; with `--port N` this applies only when that gateway listens on N, and `--expect-pid` alone (the app's stop of its own gateway) is never refused, while `--expect-pid` with `--keeps-grants` (the app's Stop and restart of an older gateway on Linux) is refused the same way. Any probe miss keeps the existing path. |
| `kirocrew restart` | Restart a running gateway (service-aware: restarts the systemd/launchd service if active — on Linux in whichever scope runs the unit, confirming it stays up afterwards and reporting a unit that lands in `activating (auto-restart)` as a failed restart — otherwise terminates the foreground gateway and respawns it detached; on Linux and macOS a gateway a supervisor runs, inside the supervisor's process group with no terminal on stdin, restarts itself in place with the same pid instead, so its supervisor keeps its child: the gateway decides, and every other gateway refuses and gets the terminate and respawn, with the same output and exit code). When no managed unit is active but `kirocrew.service` resolves to a RUNNING alias of another unit, it refuses before the foreground path — exit 1, nothing signalled or spawned — printing that unit, its scope, and the scope-correct remedy (`restart` verb), and audits `reason=service_name_is_alias`. A stopped alias is not refused. When our own unit (the manager's canonical `Id` is `kirocrew.service`, so a stopped alias does not count, and a system-scope alias does not hide our per-user unit beside it) or launchd agent is installed but not running (after `kirocrew stop`, or a failed unit) AND no gateway is running (nothing listens on the port and `gateway.lock` is free), it refuses the same way — exit 1, nothing spawned, audit `reason=service_installed_not_running` — and prints one hint naming the unit file and its scope (`system`, `user` or `launchd`) with "start it with your service manager"; no exact command is printed, since each one fails in some shell (no sudo, no user bus, the wrong launchd domain). The crew page's remote Restart and Update pass `stdout_tail=True`, so this hint reaches the dashboard, because a detached gateway would run outside the unit. A foreground gateway already running beside a stopped unit is restarted as before. Pass `--port N` to bypass the service short-circuit AND both refusals and target a specific gateway. A gateway the desktop app supervises is refused the same way `stop` refuses it (nothing signalled or spawned, `reason=desktop_app_supervised`), naming the in-app restart (Settings → About → Restart gateway) or quitting the app first. An in-place restart prints `✅ Restarted the gateway in place (pid N)` and audits `via=in_place`; one the gateway accepted but that does not come back within the stop plus readiness timeouts (90 s by default, longer while a boot-time update applies) exits 1 and starts nothing (the rule, its limits and the wait are in the Restart Command section below). Before the detached path stops anything, it reads the command line of this home's live gateway and repeats its `--headless`, `--no-open`, `--no-tunnel` and `--no-crons` (the rule and its decision table are under Restart Command below); a live gateway whose arguments cannot be established is restarted without the flags after one warning line on stderr, the way a restart that reads no mode restarts it. A successful headless restart prints the same API address (`http://127.0.0.1:<port>/v1`) and `kirocrew token --bearer` instruction as headless boot, on a terminal and redirected stdout; it mints no credential and prints no dashboard sign-in link. The service path reads no process: after the manager restarts the unit it reads the start command of each scope it restarted (`service.controller.restarted_headless`), never one that was not started, and prints the API address when that command carries `--headless`, the ordinary sign-in line otherwise. When a start command cannot be read or two restarted scopes disagree, it first prints `mode: unknown (the service's start command could not be read)`, then the ordinary sign-in line. Ordinary restarts keep their sign-in output. A headless readiness timeout names the API rather than the dashboard. The command resumes no chat itself (the boot does when the restart lands on another build): after a successful restart, when the stop during this restart wrote the stop's record (its mtime is at or after the restart began) and it names any, it prints "N chat(s) were cut by the stop. To resume them, run: kirocrew resume", with `--port N` appended when `--port N` was passed; when another build wrote that record (an update), it says instead that they resume by themselves and names the command for one that does not; an older record (a crash, or no gateway running) prints nothing. |
| `kirocrew resume [SESSION...] [--all] [--port N]` | Resume chats on the running gateway. With no argument, the chats the last graceful stop cut (a stop records them, and a boot resumes them on its own only after an update), through the Resume-all route; the record is never cleared here, since the route skips a chat that is not interrupted and idle, and the next stop rewrites it; `--all` resumes every interrupted session through the same route, as the sidebar's button. Both print how many started and how many asked for were left alone. `SESSION...` presses each session's own tab Resume (`POST /api/chat/slots/{slot}/continue`, no body), so the bulk route's window on old interruptions does not apply and, like the button, a chat that finished cleanly is carried on, and prints one line per session: resuming, or left alone with the route's HTTP status, `code` and `error`. Every form presses only once the gateway reports ready (`/api/ready`), waiting up to 15 s for one still booting, and asks again for up to 60 s while the gateway answers `session_loading` (the chats are still coming back). Nothing recorded prints that and exits 0; no gateway, one that never becomes ready, or a refused Resume-all request exits 1; with `SESSION...`, a per-session refusal exits 0 and a request the gateway never answered exits 1. See [learn-cron-dashboard](learn-cron-dashboard.md) ("A stop records the chats it cuts"). |
| `kirocrew service install` | Install gateway as a system-level systemd service (Linux, requires sudo for stock system programs only — `install`, `systemctl`, `loginctl` and the others named in `service/linux.py`'s module docstring) or launchd LaunchAgent (macOS, no sudo). Auto-restarts on crash, auto-starts on boot. On a Linux host that systemd did not boot (`/run/systemd/system` absent: a container whose PID 1 is something else, WSL without systemd) it refuses before any `sudo` or write, exit 1, and says to run `kirocrew gateway` under the host's own supervisor or boot script. The unit's `User=` is `$SUDO_USER` when it names a non-root account, else `$USER`, else `$LOGNAME`, else the passwd entry of the process's uid (so a non-interactive `ssh host kirocrew service install` with neither variable set still resolves the account); it refuses when none resolves, and refuses an account that resolves to `root`. After those refusals and before the first write or `sudo` call it asks the account's own manager about `kirocrew.service` (an unprivileged `systemctl --user show`, which also reads `UnitFileState`): a unit of ours there that is running (under any load state: a gateway kept running after a runtime mask or after its file was removed holds the lock all the same), or a LOADED one that is enabled (`enabled`, or `enabled-runtime` until the next reboot), would start a second gateway for the same data home beside the system unit and contend for the gateway lock whenever both run (the loser exits with the live-holder refusal, and a user unit without this build's `RestartPreventExitStatus=` relaunches into it every `RestartSec`), so the install refuses, exit 1, nothing written, and prints the cleanup to run as that account: `systemctl --user stop kirocrew.service`, `systemctl --user disable kirocrew.service` (two commands: systemd 219 has no `--now`, and a running unit that is not enabled gives `disable` nothing to remove), `mv -i <the loaded unit's FragmentPath> <that account's home>/kirocrew.service.user-unit.bak` when that file lies under the account's home (`-i`, so an earlier backup is never overwritten unasked), otherwise `systemctl --user mask kirocrew.service` (a file under `/etc/systemd/user`, `/usr/lib/systemd/user` or `/run`, or no reported `FragmentPath`, is one the account cannot move and whose global enablement `--user disable` cannot undo; the mask is written under the account's own unit directory, needs no root, and a masked unit is not `loaded`, so the next install proceeds; a later `kirocrew service uninstall` run as the account unlinks that mask, as its row says), `systemctl --user daemon-reload` (`service.linux.user_unit_cleanup`). The refusal also says how to keep the user unit instead (leave the system unit alone; `status` and `restart` reach the user scope) and that `kirocrew service uninstall` is not that way, since it removes our unit in both scopes. It never disables or moves the user unit itself: it may be the gateway the operator chose on a host where the system unit cannot start. A user scope this shell cannot reach (a root shell, no session bus), a user unit that is disabled and stopped, a stopped mask and an alias of another unit change nothing, and the install proceeds as before. On both platforms the install then asks `gateway_lock.lock_holder` who holds the lock of the data home the service would use (`service/running_gateway.py`; the service account's home, not root's, under `sudo`): a live gateway outside the service is refused, exit 1, nothing written, with its pid and Ctrl+C or `kirocrew stop --port <port>` as the step to take first (without `--port`, `stop` would stop a managed service that serves another home). A `--seed` still copying holds the same lock, so the text says to let it finish first. A `KIROCREW_HOME` in a system directory counts as the default home, as in `config_dir()`. The service's own gateway never refuses a re-install: on Linux a holder in the `kirocrew.service` cgroup of the system manager, in any slice, on macOS the pid `launchctl print` reports for the agent (or its child). A holder nothing can name, one whose owner cannot be read, an overrides file that names `KIROCREW_HOME` or `HOME` outside a comment (or cannot be read), and a drop-in that does so, resets `Environment=`, sets `EnvironmentFile=`, `User=` or `ExecStart=`, or changes the mounts the unit sees (`BindPaths=`, `BindReadOnlyPaths=`, `Root…=`, `MountImages=`, `TemporaryFileSystem=`, `ProtectHome=tmpfs`) (or cannot be read) do not refuse; one that sets only other variables, such as a proxy, is still checked. On Linux, after the start, the unit must also stay up for the settle window `kirocrew restart` uses (`linux.confirm_installed_unit`, 2 seconds): one that does not exits 1 with its state and the journal command, after the linger step (the unit is enabled), and never prints `installed and started`; when the manager stops answering, the headline says the state could not be read. |
| `kirocrew service install --headless` / `--no-headless` | `--headless` installs the service so every start by the manager (boot, crash restart, `kirocrew restart`) runs `gateway --no-open --headless`: no dashboard, loopback only, as the `kirocrew gateway --headless` row describes. The mode is kept in one place, the installed definition's own command line (the unit's `ExecStart`, the plist's `ProgramArguments`); there is no config setting or environment variable for it, so nothing in the data home can change what the owner installed. `service.controller.installed_headless` reads it back and parses the words after `gateway` with the gateway command's own parser (`cli_restart_headless.argv_headless`). On Linux no unit file is parsed: the service manager is asked for the start command it has loaded, through `gateway_restart._systemd_show` (`systemctl show`, read-only, no sudo), so a drop-in that replaces `ExecStart` is already counted. The mode is one that cannot be read when the manager cannot be asked or does not answer in time, when `kirocrew.service` is not our own loaded unit there, when it reports no start command or more than one, and when the command holds a `$` (the manager prints a variable as written and expands it at start). Known limit: `systemctl show` prints the words joined by spaces, so a word that holds a space reads as several words. On macOS the plist's `ProgramArguments` are read. Known limit: launchd is not asked, so a plist edited by hand and not loaded again reads as the edited mode while the loaded job still runs the old one; `service install` writes and loads the plist together. With neither flag, `service install` keeps the mode of the service already installed, so the `service install` that doctor and the updater ask for never turns a headless gateway's dashboard on; a first install is ordinary. `--no-headless` installs the ordinary service again. When a definition is installed and its start command cannot be read (the cases above, an ambiguous abbreviation, a malformed plist), an install with neither flag installs the ordinary service, as it does without this option, and prints one warning line on stderr that names the definition, says the service was installed with the dashboard, and names `kirocrew service install --headless`; the exit code is unchanged. With either flag the flag decides and nothing is warned. The install prints `mode: headless (no dashboard; listens on loopback only)`, adding `; kept from the installed service` when no flag chose it, and its closing hint names `kirocrew token --bearer` in place of the sign-in link. After a headless install the start command is read back; when it does not read back as headless (a drop-in replaces it, which the install leaves in place, or it cannot be read), the mode line is `mode: unknown (headless was installed, but the service's start command does not read back as headless)` and the closing hint is the ordinary sign-in one. The SELinux refusal prints the per-user unit in the same mode. The audit row carries `headless=1`, `0` or `keep`. Known limits: on Linux, the live-target cutover (Dev Fleet's Make live) writes a drop-in for the per-user unit that replaces `ExecStart` with `gateway --no-open` (`gateway_cutover/service._dropin_content`). A headless per-user unit that has been cut over therefore starts with the dashboard again, on every start, for as long as that drop-in exists; the owner sees the dashboard pages served and the listener following `dashboard.url` / `KIROCREW_BIND` again. `service status` and the restart line then follow the command the manager has loaded, which is the ordinary one. `service install` does not remove the drop-in. A system unit is not affected (make-live refuses it), nor is the launchd agent (make-live rewrites the launcher, not `ProgramArguments`). Also on Linux, when the system unit file is absent and the per-user manager cannot be reached from the installing shell (under `sudo`), a per-user unit's mode is not read and the install is ordinary. |
| `kirocrew service uninstall` | Stop and remove the systemd unit / launchd plist. On Linux this covers both systemd scopes — the system unit (sudo) and a per-user unit (`systemctl --user`, never sudo) — and prints one line per scope saying `removed (<unit file>)`, `not installed`, `left in place (…)` (an alias, a unit running under any load state but `loaded`, or a definition that is not ours is never acted on), or `not reachable from this shell (…)`; nothing installed in either scope exits 0 with that report. In either scope the order is stop → disable → verify inactive → unlink → `daemon-reload`; a step the manager refuses (or a unit still running after `stop` returned 0) leaves the file in place and the line reads `left in place (\`… stop kirocrew.service\` failed: …; the unit file was not removed)`; a closing `daemon-reload` the manager rejects (exit non-zero) leaves the scope unfinished and out of `removed` (exit 1, so the headline never reads `stopped and removed` while the manager still holds the old definition), its line reading `removed (<path>), but \`sudo systemctl daemon-reload\` failed: …; run it by hand` (user scope: `systemctl --user daemon-reload`) — except on a host not booted with systemd, where there is no system manager to hold it; a system unit on a host without `sudo` reads `left in place (privilege unavailable: …)` while the user unit is still torn down. An alias, and a unit that is running under any load state but `loaded` (a runtime mask, an unparseable edit, a file removed under it), are refused whole before any verb: `left in place (an active unit whose load state is masked: unmask and stop it first, then run \`kirocrew service uninstall\` again)`. Every verb rests on one ownership decision: the unit is Kiro Crew's when the file holding its definition (the reported `FragmentPath`, followed through a symlink to its source) is the file the installer writes for that scope or carries the installer's marker line `Environment="KIROCREW_SERVICE_MANAGED=1"`; anything else under our name — a distribution's unit under `/usr/lib`, an operator's unit `systemctl --user link`ed under our name, a definition under another name — reads `left untouched (not installed by Kiro Crew: …)` with nothing stopped, disabled or unlinked, and exits 0. A unit of ours reached through a link loses only its link entries — `removed (the link to <source>; the linked unit file <source> itself was kept)` — and a direct file of ours is unlinked. A unit file of ours at the installer's path that the manager does not have loaded and that is not running (a file dropped without a `daemon-reload`, an unparseable edit) is removed without those verbs, in either scope; a mask of the unit name at that path (`systemctl mask`'s symlink to `/dev/null`, placed by name at exactly the path the installer writes) is ours by name and is unlinked, `removed (the mask …; kirocrew.service is unmasked)`, while a mask elsewhere (`systemctl mask --runtime`, under `/run`) is `left in place (load state masked, …)`; a system manager the shell cannot reach removes the file only on a host not booted with systemd (`/run/systemd/system` absent), and otherwise reads `left in place (the system manager is not reachable from this shell: …)`. The system scope is decided by the manager, not by the unit file: with no file at `/etc/systemd/system/kirocrew.service` the manager is still asked (an unprivileged `show`, no password prompt), so a unit of ours still loaded and running after its file was deleted under it is stopped and `daemon-reload`ed (`stopped (its unit file … was already gone, so nothing was disabled or unlinked; daemon-reload run)` — the unit is gone, so the headline reads `kirocrew service stopped and removed.`), a loaded unit that is not ours (a vendor unit with no file of ours shadowing it) is left untouched and not stopped, one a `daemon-reload` left `not-found` but running is refused whole like the user scope's, and an unreachable manager on a systemd host reads `not reachable from this shell (…)` rather than `not installed`. The headline (`… stopped and removed.` / `Note: No kirocrew service was removed.`) follows the report's `removed` set, never a line's wording. Those `left in place` lines (exit 1 whenever a unit may still be running, or the module's own file stays at `/etc/systemd/system/kirocrew.service`; a system refusal with no file there and nothing running — an inactive alias provided from another directory — exits 0 like the user scope's), or a unit file that cannot be removed after a successful stop, are marked `Warning:` on their own scope line, the AppArmor profile is still removed, and the exit code is 1. Linger is left as it is, with nothing printed; `sudo loginctl disable-linger <uid>` turns it off. |
| `kirocrew service status` | Show service status. No sudo required. When the service's start command carries `--headless`, the first line is `mode: headless (no dashboard; the gateway listens on loopback only)`; when the start command cannot be read, `mode: unknown (the service's start command could not be read)`; an ordinary service prints no mode line. The start command is read as the `service install --headless` row describes: on Linux from what the service manager has loaded, drop-ins included, and on macOS from the plist. Each scope is read on its own, and with a definition in both systemd scopes each line names its scope (`mode (user unit): …`). A mode that could not be read is never printed as headless or left out, in `service status`, in the install's mode line and closing hint, or after a restart, and none of the three commands fails because of it. On Linux it names both scopes: `system scope: …` then `user scope: …`, each `not installed`, `not reachable from this shell (…)`, or the unit's `ActiveState (SubState)`, followed by the `systemctl status` block for every scope that has a unit — a scope with no unit never reads `inactive (dead)`. Exit 0 only when the unit is UP in either scope — `ActiveState` `active` (or `reloading`), what `systemctl is-active` exits 0 for; a crash-looping unit in `activating (auto-restart)` and a `failed` one exit 1 while the headline prints that state, so a script gating on the exit code reads a gateway that never started as down. macOS: prints `launchctl list`, and exits 0 only when that output carries a numeric `PID` (`macos.is_up`); a loaded agent with no PID (crashed, or throttled by `KeepAlive`) exits 1, while `macos.is_active`, which `stop` / `restart` read, still counts it as loaded. Under each Linux scope that has our unit, and under the macOS block when the plist is installed, one line says whether it starts at the next boot (system scope) or login (user scope, macOS) — `yes` naming `kirocrew service disable`, `no (disabled)` naming `kirocrew service enable`, or `unknown` with what `systemctl is-enabled` / `launchctl print-disabled gui/<uid>` answered. |
| `kirocrew service disable` | Writes the user-stop mark before stopping and keeps a newly written mark only when a stop ended a running gateway: a `systemctl stop` accepted on a unit that was running, or a `launchctl bootout` accepted for a loaded job, in some scope or domain, whatever the exit code. Otherwise it is withdrawn, so a gateway left running keeps its grants: exit 2 or 3, a refused disable or stop, a unit or agent that was already stopped, and an interrupt (Ctrl+C at the sudo prompt) before any stop was sent. On Linux an interrupt inside `systemctl stop` reads the unit again: it counts as not sent only when the unit reads as before with no job queued (the stop's own sudo prompt), and as sent otherwise, a failed read included. An interrupt after a stop was sent (a blocking `systemctl stop`, the bootout's settle wait) keeps the mark, since that stop still lands. An earlier mark is never withdrawn. After a stop that ran, on systemd and on launchd (whose bootout is waited out), a live `gateway.lock` holder means a gateway the stop did not end, such as a foreground one beside a crash-looping agent: a mark this call wrote is withdrawn and the command exits 1 naming the holder. Stop the service and keep it from starting at boot or login, leaving it installed (`kirocrew stop` leaves the unit enabled, so the manager starts it again at the next boot or login, and its success line says so). Linux: `systemctl disable` then `stop` (two calls, since systemd 219 has no `--now`) in every scope whose manager has OUR unit loaded, sudo for the system scope exactly as `stop`; an alias is never touched, a running unit that is not `loaded` (masked) is reported with its state, and so is a stopped one (`masked`: unmask first), except that disable leaves a stopped masked unit alone since it cannot start; a linked unit (`systemctl link`) is not disabled, because `systemctl disable` would remove the link and uninstall it, and the line names its `.wants/` entry to remove by hand instead; and a refused step prints it and every later step as the commands to run by hand, with the stop as `kirocrew stop` (which writes the user-stop mark) rather than the manager's own stop, and the error says to run `kirocrew service disable` again once the refused step can run. On macOS the by-hand lines are `launchctl disable` for `gui/<uid>` and `user/<uid>` and then `kirocrew stop`; each printed line pastes into a shell as it is (labels are `#` comment lines). A scope this shell cannot reach (a sudo shell beside a per-user unit) is named: with no unit found anywhere it fails (exit 1) instead of reading "not installed", and beside a scope that changed it follows the success line as a `Warning:`. macOS: `launchctl disable` in `gui/<uid>` and `user/<uid>`, then a `bootout` that is waited out; a refusal in a domain that exists, or an agent still loaded afterwards, fails. With nobody at the desktop (SSH) `gui/<uid>` does not exist and cannot take the disable, so launchd would load the plist there at the next desktop login: the agent is still stopped, but the command fails (exit 1), names `gui/<uid>`, and says to run it again from the desktop. When the service's gateway is up (Linux: `ActiveState` `active` in either scope; macOS: a `pid` in `launchctl print` for `gui/<uid>` or `user/<uid>`, each named so SSH sees a desktop agent, an unreadable probe counting as up; a crash-looping unit or agent has no listener, so every scope disable stops is also read for its home, up or not: on Linux the `Environment` the manager has loaded (`systemctl show`, drop-ins merged), then its `EnvironmentFiles`, and last its `UnsetEnvironment` (a home the unit unsets is not proven, so it is refused), for each scope with our unit `loaded` (a masked unit or an alias is skipped, as disable skips it); on macOS the plist's `EnvironmentVariables`; never this shell's environment, nor the systemd manager's own environment (`systemctl set-environment`, `environment.d`), an accepted limit of the proof. A definition that cannot be read, an `EnvironmentFiles` entry with a wildcard, or one that runs on another data home is refused with both homes named, and a matching home still lets a crash-looping unit be disabled), it first proves the gateway uses this data home (`kept_grants.port_in_this_home`: this user's gateway holds the port this home's `run/` records); without that proof (under `sudo`, another `KIROCREW_HOME`, a home set in the unit's overrides file) it refuses before any mark or stop, since the mark would miss the gateway it stops: exit 1, nothing stopped, naming this data home and saying to run it as the service's account with its `KIROCREW_HOME`, audited `reason=home_unconfirmed`. Exit 0 done, 1 a step did not take, 3 no service installed, 2 off systemd/launchd. Audited as `service_disable`. |
| `kirocrew service enable` | Undo `service disable`: Linux `systemctl enable` then `start` in every scope that has our unit, except that with our unit in both scopes it starts neither and prints both scopes' commands (exit 1), the same rule `restart` keeps, and a unit that does not stay up for the settle window `restart` uses fails (exit 1) naming its journal; macOS `launchctl enable` in both domains (a refusal fails; a `gui/<uid>` that does not exist follows the success line as a `Warning:`), then `bootstrap` unless a strict `launchctl print` probe answers loaded, an indeterminate probe failing the command; the agent must then show a `pid` in `launchctl print` within 2 s, or the command fails and names the agent's stderr log. Same exit codes; audited as `service_enable`. `service install` also clears a disabled launchd label in both domains before `bootstrap`, which a disabled label refuses, logging a refused `enable` and a `gui/<uid>` it could not reach. |
| `kirocrew logs` | Tail gateway logs from the systemd journal (the user journal, `journalctl --user`, when the gateway is the per-user unit), launchd stdout file, or `~/.kiro/crew/gateway.log`. Hosts without systemd/launchd, including Windows, read the UTF-8 fallback file in Python without requiring `tail`. Read failures exit with file-access/retry guidance instead of an exception traceback. |
| `kirocrew logs -n N` | Show the last N lines (`--lines`, default 100; `0` shows none, useful with `-f`) |
| `kirocrew logs -f` | Follow logs live (`--follow`). On a host with systemd or launchd `gateway.log` is followed by name (`tail -F`), so its rotation does not end the output. The Python fallback reopens the log by name on each poll, permits Windows rename-based rotation even during reads, streams appended UTF-8 text, and stops on Ctrl+C. A replacement file or detected truncation resets the read offset; a temporary missing path during rotation is retried on the next poll. Rotated backup files are not replayed. |
| `kirocrew cloud launch/list/status/connect/tunnel/login/logout/stop/start/destroy/iam-policy/iam-boundary/doctor` | Provision, connect to, and manage a Kiro Crew EC2 instance in the user's AWS account. `iam-boundary` is the one-time admin step that pre-creates the immutable EC2 and Fargate crew permissions boundaries — see [cloud.md](cloud.md). |
| `kirocrew crew-bundle [build\|plan] --crew NAME --out DIR [--allow PLAN]... [--source DIR]` | The crew bundle builder (`kiro_crew/crew_packaging/`, [cloud.md, "The crew bundle builder"](cloud.md#the-crew-bundle-builder)). Its registrar (`cli_parser_admin.register_crew_bundle_parser`) declares `+` as its only prefix character and collects every argument after the command name, so `main()` hands the whole line, option-first and `--help` included, to the builder's own parser with `prog` `kirocrew crew-bundle`, and exits with its status. `build`, the default verb, writes the reviewed bundle and prints `SMC_BUNDLE_JSON=<report>` last; `plan` writes the deny-by-default review template. A refusal is `refused: <reason>`, exit 2. An operator command, not an LLM-facing one, so it has no MCP twin |
| `kirocrew security events` | Show recent SEL audit events (`-n N` for count, default 20; N must be 1 or more, so 0 or a negative exits 2 rather than reporting an empty log; `--until` keeps only entries before a relative age such as `2h` or an ISO 8601 instant). `--operation`, `--outcome`, `--source` and `--caller` keep only rows whose field equals the value; the order is time window, then field filters over at most the newest 50,000 rows, then `-n`. `--format jsonl\|csv` with `--out FILE` writes an export and a `FILE.manifest.json` holding the first and last chain hash. `--by-type` prints the count and stored bytes of each event type in the window instead of the events. See [sel.md](sel.md) |
| `kirocrew security verify` | Verify SEL HMAC chain integrity |
| `kirocrew security report [--out FILE]` | Write one point-in-time evidence file of the security facts (`cli_security_report.py`): the policy source and signature state, retention limits, the audit-chain state (`empty`, `intact`, `tampered` or `unverifiable`), the denied-rule counts and the trusted third-party apps, with a one-line summary per fact and an unkeyed SHA-256 manifest that shows an accidental change, not a deliberate one. An unreadable fact reads `unavailable` with the error's class (`config-defaults` when defaults stood in for its config section). It changes no security setting, makes no network call and records no audit event of its own (the platform boot each CLI command runs still records its agent-backend governance decisions); loading the config can still apply a pending migration to `config.json`, and opening the audit log creates its key on a home that never had one. Without `--out` it prints the JSON; `--out FILE` creates the file owner-only, refuses an existing name and removes a file it could not lock. It skips the member-store repair the other commands run first ([config.md](config.md)). An operator command with no MCP tool |
| `kirocrew security deny-list` | Show active deny patterns. The built-in half follows the opt-out in `denied_commands.json` (`disable_all`, `disabled_ids`), read the same way as Settings > Security: enabled rules are listed as enforced, turned-off rules under their own heading as not enforced, and once anything is turned off a rule kept on by a floor or a governance-ceiling pin says so, and a turned-off rule kept on only by a profile pin is listed in its own section, since the gate enforces it only for sessions bound to that profile; with no opt-out every built-in rule is listed as enforced. The user-configured half lists only what the gate enforces: the text entries of `hooks.auto_deny_tools` (a non-list value enforces none, and the command says so; non-text entries are counted, not listed). The deny planes those patterns feed: [security.md](security.md) |
| `kirocrew security ssh-ports [list\|add PORT\|remove PORT]` | The machine owner's loopback tunnel ports (`ssh_self_forwarded_ports` in `denied_commands.json`), which `sandbox-escape-ssh-self` lets through when every port an ssh-family call to `localhost`, `127.0.0.1` or `::1` names is listed. `add` and `remove` take an integer 1-65535 other than 22, write through the Settings route's endorsing writer, audit `security.ssh_forwarded_ports.<verb>`, and refuse (exit 1, nothing written) inside the agent sandbox or under any agent-confinement signal. Owner-only and deliberately not an MCP tool, since a listed port widens what an agent's ssh can reach: [security.md](security.md) |
| `kirocrew snapshot [output_dir]` | Create a .tar.gz snapshot of the data home's state except chat history (no component carries `sessions/`; a bundle carrying `config` prints one notice saying so), into `output_dir` or the data home's snapshots dir. A bare `list` or `ls` as `output_dir` is refused (exit 1, nothing written, a hint naming `--list`) unless a directory of that name already exists; a path spelling such as `./list` is taken as written. The bundle carries credentials, so every output folder the command creates is `0700` on POSIX (`mkdirs_owner_only`) and the `.tar.gz.tmp` it writes is created `0600` and exclusive before its first byte (`owner_only_opener`), then locked down owner-only again before the rename. Pinned by `test_the_temp_and_a_new_folder_are_owner_only_while_the_archive_is_written` |
| `kirocrew snapshot --keep N` | Auto-prune to N most recent snapshots (default 7). Recency is the UTC stamp in the bundle name (`snapshot_order.newest_first`), not the file mtime, so an older bundle copied back in does not outrank the one just written; a name without a stamp falls back to its mtime. The bundle the run just wrote always holds the first kept slot, so a clock set back after a future-stamped run cannot prune it. A run whose bundle omits entries prunes only older bundles that record the same omission; see the retention note below. A run whose bundle carries no data (no file in the data home belongs to the selected components, as when a scheduled run reads a data home nobody has used) prunes nothing and, in place of the `✅ Snapshot created` line, says so and names the data home it read; it still exits 0 (`snapshot_archive._bundle_carries_data`) |
| `kirocrew snapshot --strict` | Exit 3 (not 0) when the written bundle omits entries it was asked to carry; see the retention note below |
| `kirocrew snapshot --purpose backup\|share` | `backup` (the default) keeps credential-bearing components for a host you control; `share` carries only components certified free of credential material, and since none is certified it refuses rather than writing a bundle |
| `kirocrew snapshot --list` | List existing snapshots, newest first by the same order as `--keep` |
| `kirocrew restore <file>` | Restore from a snapshot; with no `--mode` it asks on a terminal and refuses off one, and never defaults to replace |
| `kirocrew restore <file> --mode replace\|merge` | Force restore mode; merge skips malformed incoming or local cron JSON with a file-specific warning, and never overwrites a `config` file the destination already has -- it names each settings file it kept (`↩️ <file>: kept the existing file ...`, pointing at `--mode replace --components config --include-config`) instead of printing `✅ config`, while host state keeps this machine's copy silently; neither mode installs `session_map.json`, `workspace_dir` or the archive's `project_dir`, even where the destination has none, and a replace says so (`↩ <file>: not restored ...`; a restore on the same machine does not bring back the bundle's session resume bindings); a bundle `ui-prefs.json` / `notification_settings.json` its own reader would refuse stops a replace before anything is installed, and stops a merge only where the destination has no such file (otherwise the destination's file is kept); a bundle's `config.local.json` is never installed even where the destination has none (`↩️ config.local.json: not applied ...`), since that overlay outranks `config.json` |
| `kirocrew restore <file> --mode replace --include-config` | Also overwrite this install's `config.json`, `config.local.json` and `hooks.json` with the bundle's (a Replace keeps them otherwise; a file that does not exist yet is still installed, except `config.local.json` while `config.json` is kept). The pick prints a second line that the bundle may not come from this install |
| `kirocrew restore <file> --components X,Y` | Selective component restore |
| `kirocrew restore <file> --dry-run` | Preview restore without writing |
| `kirocrew restore --list-components` | Show available component names |
| `kirocrew snapshot --allow-unpinned-staging` | Stage by path name where a directory cannot be pinned by descriptor |
| `kirocrew restore <file> --allow-unpinned-staging` | Same, for the restore side |
| `kirocrew snapshot --max-archive-gib N` | Set the bound on a bundle's uncompressed content to N GiB (1-1024; default 4) for this run. Without it, a selection whose staged content is past the bound is refused before any tarball is written, nothing is pruned, and the message names the largest entry, `--components` and this flag. A selection past the 200,000-entry bound, which no flag moves, is refused the same way, and before staging copies anything when the size estimate's walk already counts that many entries of what staging would carry (`snapshot_build._estimate_selected_bytes`); its message names the biggest folders two levels deep and any package install or tool cache folder of a workspace tree among them, as safe to delete (`snapshot_archive._refuse_oversized_tree`) |
| `kirocrew restore <file> --max-archive-gib N` | Restore a bundle written with `--max-archive-gib` M, for any N >= M. The member-header walk still refuses an archive that declares more than N GiB, or more than the free space of the extraction directory, before anything is extracted |
| `kirocrew acceptance-check --json <check> <ref>` | Answer a goal acceptance check (the goal conductor's `edition_check`) through the installed edition's `acceptance_checks` adapter, which prints the JSON report and picks the exit code. The public build knows no check and exits 2. Contract: [platform-context.md](platform-context.md#acceptance-check-command-edition_check). |
| `kirocrew trace show <key>` | Print the most recent trace holding `<key>` (a turn id, a session key or id, an ACP session id or a trace id) as a waterfall: one row per span with its start and duration, a time bar, and a `gap` row for each stretch where nothing under a parent ran. Reads `<data home>/traces/spans-*.jsonl` only (`tracing/render.py`): no gateway, no SDK, no writes, and it prints a span's name, timing and `error.type`, never another attribute. A bad line is skipped with one warning per shard; an unreadable shard stops the run; no match prints one line. |
| `kirocrew trace list [--limit N] [--json]` | Print one row per trace in the same span files, newest start first, then by trace id: start, duration, span count (one per span id, as `trace show` counts), the trace id `trace show` accepts, the root span name (the earliest span with no parent, else the earliest whose parent is not in the files, else `-`) through the same terminal-safe cut as a waterfall row, and `!` when any span ended in error. `--limit` defaults to 20 and the table ends with the number not shown; `--json` prints the same rows. No span file prints `No traces.` (`[]` with `--json`) and exits 0. Same bounded reads as `trace show` (`tracing/render.py`). |
| `kirocrew agent list/create/update/delete/pin/validate/reset-model` | Manage Kiro Crew agent definitions (`kiro_agent`, `workspace`, `memory_store` bindings). `create --memory-store` defaults to `default`, a fresh member store; `update --memory-store` accepts only the member's existing store identity and refuses any other value. `update --display-name` relabels a crew without moving its key (see the members routes in [learn-cron-dashboard.md](learn-cron-dashboard.md)). `pin <name> <file>` / `pin <name> --clear` / `pin` sets, clears or lists `agent.spec_pins`, the file a name several specs declare runs (`cli_agent_pin.py`; see [agent-host-contract.md](agent-host-contract.md), "One name, several files"). `validate [path] [--allow-unknown-fields] [--print-schema]` checks spec files offline and prints one line per problem, exiting 1 on any (`cli_agent_validate.py`, `agent_spec_schema.py`; no config load). `reset-model` clears a spec's pinned model, the narrow way back to the shipped default — see [providers.md](providers.md). A bare `kirocrew agent` or an unknown sub-action prints its usage line to stderr and exits 2. |
| `kirocrew artifact list/show/save/update/versions/delete` | Manage saved artifacts (LLM-generated UI). `list --tag`/`-q` (`--q`) filter by tag or name substring; `show --meta` prints metadata as JSON instead of the body; `show --docx FILE` writes a markdown or text artifact to a new Word file; `show --xlsx FILE` writes its tables to a new workbook, one text-only sheet each; `save` and `update` take `--content` or `--content-file`, `--description` and `--tags`, and `save --slug` sets an explicit slug, refused rather than renamed when taken or malformed. Same store the MCP tools and dashboard use — see [artifacts.md](artifacts.md). |
| `kirocrew consolidate [session_key] [--all]` | Force history consolidation, which triggers skill extraction. The pass is handed the default vector memory store and the `memory.migrated` flag the gateway's pass gets, so the lessons and structured facts it extracts are stored there; it embeds them when the embedding model is on disk and loads in time, and the gateway's re-embed sweep fills any vector left missing after it next starts. Consolidation drains in bounded passes, so a large backlog can end with `partially consolidated, N message(s) remain` instead of done; run it again for the rest (see [history](history.md)). A key that fails, stops part-way or records no completed pass gets one stderr line (an error shows only its type), and the command then exits 1; finished keys and skipped ones (nothing to consolidate, or a sensitive session) keep exit 0. When another Kiro Crew process (the dashboard, a second run) holds the session's consolidation lease, the command says so and waits for it; a key that process drained exits 0 with `consolidated by another Kiro Crew process, nothing left to do`, and a key it left part-done gets another pass, which is handled the same way if it loses to a peer too. Omit the key to list sessions with unconsolidated messages. |
| `kirocrew eval [scenarios…] [--all] [--judge] [--dir PATH \| --file PATH] [--agent NAME] [--model ID] [--repeat N] [--baseline PATH] [--max-drop FRACTION] [--junit PATH]`, `kirocrew eval capture KEY [--out FILE] [--force]` | Run multi-session evaluation scenarios; a bare invocation is the ~30s smoke test — see [knowledge.md](knowledge.md). `--dir`/`--file` run the project's own scenario files instead of the bundled ones (not combinable with names or `--all`); `--agent`/`--model` choose what answers the scenario sessions, and a `--model` a scenario session refuses at start (the backend does not serve it: the session's `model_pin_refused`) stops the run before that session's first turn with `<name> is not a model this backend offers` and exit 1, nothing scored or saved (`auto`, a configured default or a crew member's own pin is not judged); `--repeat N` runs the set N times (default 1) and a scenario passes only when every run does (pass^k). `--baseline PATH` compares each scenario's score with a saved `eval_<timestamp>.json` (one leading UTF-8 byte-order mark is read past) and exits 1 on a score that fell by more than `--max-drop` (a fraction 0–1, default 0); `--junit PATH` also writes the results as JUnit XML (`eval/baseline.py`, see `src/kiro_crew/eval/README.md`). An unknown scenario name runs nothing: it prints the error and the available names to stderr and exits 1. Any failed scenario also exits 1, after the report and JSON summary are written (`eval_<timestamp>.md` / `.json` in `./eval_results`, or `eval_<timestamp>_2`, `_3`, ... when a run that ended in the same second took that name), and so does one that checked nothing (its only assertions are `judge` ones and `--judge` is off: it reads `SKIP`, never `PASS`); a turn whose stop reason is neither a normal end nor a refusal (`max_tokens`, `max_turn_requests`, `timeout`, `error: ...`) was cut, so it fails with that reason and its partial answer is neither graded nor judged, and so does a turn the backend sent no result for (`synthetic_completion`, `tool_interrupted`), whatever its stop reason; exit 0 means every scenario passed. A backend that refuses to start a scenario or `--judge` session (an `AcpError` such as a signed-out kiro-cli, or an `AcpRuntimeError` such as a KAS engine that cannot be installed) prints that refusal's own text as one stderr line and exits 1 with no report or JUnit file, and so does a host that cannot sandbox one (`SandboxUnavailableError`, `SandboxCeilingUnsealable`); the traceback is logged at DEBUG, so it shows (in `gateway.log`, and on stderr) only under `kirocrew -vv eval` or `agent.log_level` DEBUG. `capture KEY` runs nothing and instead writes the recorded chat KEY as a scenario file (`eval/capture.py`): the transcript is read through the derivation seam, each user turn and tool name is redacted, and the file goes to `./evals/captured_<transcript key>.json` (for example `captured_dashboard_chat-3-1700000000.json`) unless `--out` names a file, or an existing folder that then gets that file name inside it. The first 200 user turns are kept, each cut to 4,000 characters, with the first 50 tool calls of each turn, and the output says how many were left out or cut. Tool calls made in a turn that a scheduled delivery, an auto-nudge or a subagent's completion opened are not given to the user turn before it; the output counts them; a wake steered into a running turn opened none, so the calls after it stay in that turn. It writes nothing for an incognito or temporary chat, a chat that turns private or is busy at the write, or an existing file without `--force`; then it prints one line to stderr and exits 1. Exit 0 means the file was written. |
| `kirocrew eval run --suite tasks\|DIR [--tier simple\|medium\|complex\|long\|all] [--harness LIST] [--case ID] [--repeat N] [--eval-home DIR] [--out DIR] [--crew-model ID] [--claude-model ID] [--effort LEVEL] [--json] [--check] [--use-operator-credentials] [--keep-run-logs]` | Run the `evals/tasks` coding and report cases unattended on each harness and score every run PASSED, FAILED or VOID (`eval/tasks.py`, `eval/arms.py`, `cli_commands_eval._run_eval_tasks`; design in `docs/request-for-change/rfc-builtin-eval.md` §3-§5, v1 scope in §14.1). `crew-chat` and `crew-conductor` drive `kirocrew chat --headless --approval-mode trust` (conductor: `--mode conductor --until-done`) on a gateway the runner starts in the run's own data home and stops only after the final hidden check; `claude-code` drives `claude -p --permission-mode dontAsk --strict-mcp-config`; `kiro-cli-v3` and `codex` are VOID ("not available"). A Crew run that ends in `error` with `started: false` in the headless `--json` (the agent never answered: the chat was refused, the agent was missing) is VOID too. Each run gets its own `HOME`, `KIROCREW_HOME`, `KIRO_HOME` (`<KIROCREW_HOME>/kiro`, the one agents dir a gateway running from a linked git worktree may write its specs into), `TMPDIR` under `--eval-home`, an env with only the arm's eval sign-in, and the strict sandbox tier; preflight refuses (exit 3) when the running user has credential directories, can list another login user's home, lacks a sandbox backend for a Crew arm, or lacks an arm's sign-in. `--use-operator-credentials` instead runs every arm as the running user with their own env, `HOME`, kiro-cli and Claude Code sign-ins (each run still gets its own data home, `KIRO_HOME` and `TMPDIR`): preflight skips the eval-user checks and refuses (exit 3) unless `kiro-cli whoami` and `claude -p "say ok"` exit 0, the CLI prints a risk line, and every run record carries `credentials`. Every arm runs one model at one effort: `--crew-model` (default `claude-opus-5.5`; the Crew arms' `--model` and the run config's `agent.model`), `--claude-model` (default `claude-opus-5-5`), `--effort` (default `xhigh`; the run config's `agent.reasoning_effort`, Claude Code's `--effort`); `--model` is refused, and so is `auto` as a pin. A run that served another model than its pin (`auto`, a turn with no model, a fallback), or no model at all (Claude Code's init frame names the model asked for, not one that answered), is VOID, and so is a Crew run whose gateway or CLI logged that a config file on disk is not the gateway's own write. `--repeat` defaults to the tier's k. A case with `rounds` above 1 gets each of its `followups` once the round before ended done: its `prepare` script writes that round's input into the repo, then the seed goes to the same session (Crew: `--keep-open`, then `--continue-slot`; Claude Code: `--resume <session_id>`), all rounds sharing the run's caps. No arm pushes: a `code` case's seed asks only for a commit on `trunk`, and before the hidden check the runner fetches that branch into the run's local origin (hooks off), which the check judges; a `report` case's seed asks for files in the repo, and the check reads only the case's `outputs`, copied out without following a link. Writes `runs/<id>/result.json` per run (with each round's status, the check's part `score`, `done_s`, `idle_after_done_s` and `git_diff_stat`), next to the arm's whole stdout per round, a report case's `outputs/` and, for a Crew arm, every chat transcript and background-agent record under `crew/` and `eval_<ts>.md` / `.json` (`eval_<ts>_2`, `_3`, ... when the name is taken in `--out`) with one row per harness and tier. `--keep-run-logs` (off by default) also keeps, under `runs/<id>/run-logs/`, the run's kiro-cli `KIRO_HOME/logs/` and `sessions/`, its data home's `usage/` rows and `gateway.log` (and rollovers): text files only, each through `security.redact`, written `0600` in `0700` directories; a link, a hard-linked file, a non-UTF-8 file or one over 64 MB is left out and named in the record's `kept_logs.skipped`. `--check` needs no model and skips preflight but for its Windows refusal (exit 3): every case must fail on its base and pass on its reference. Scenario names or scenario-only flags with `run`, or a run-only flag without it, exit 2. Exit 0 every scored run passed, 1 a failure or nothing scored, 2 usage, 3 refused. POSIX only |
| `kirocrew eval --baseline PATH --paired` | Adds one section after the baseline comparison lines (`eval/paired.py`, printed by `eval/baseline.py`): the scenarios both runs scored are paired by name, each side's pass rate is `runs_passed / runs` (both runs need the same `--repeat`, 2 or more), and the section gives the mean difference (this run minus the baseline), a bootstrap interval of it (the outer bounds of two fixed-seed percentile bootstraps, of the sorted differences and of their negation, so names do not change it; it aims at 95% and is too narrow below about 20 scenarios, so the verdict never rests on it alone), the exact two-sided sign-test p (ties dropped) and a verdict: `improved` or `regressed` only when the interval lies on that side of 0, p is below 0.05 and most of the scenarios that differ moved that way, else `inconclusive`; the printed figures are rounded and the verdict reads the unrounded ones. It compares the two sets of rows it is given, counts each name as an independent scenario (a copy of another scenario included) and cannot tell whether both runs used the same model, scenario text or settings; it never changes the exit code, the JSON summary or the JUnit file. Fewer than 6 scenarios scored in both runs, a scenario name one run scored twice, a paired row without usable `runs` and `runs_passed`, a paired scenario with a different `runs` on each side, or no `--baseline` gives one `--paired ignored` warning and no section; an unusable baseline gives only its own warning. `kirocrew eval run` does not take it. |
| `kirocrew perf sample [--seconds N] [--interval S] [--pid PID] [--call MODULE:CALLABLE] [--output PATH]` | Sample stacks into a folded-stack profile. Debug-only: requires `KIROCREW_DEBUG=1`. With no `--call` it attaches to the running gateway (or `--pid`) using py-spy; with `--call` it profiles that callable in this process. Writes `./kirocrew-profile.folded` by default |
| `kirocrew sandbox install-profile/status/remove-profile` | Manage the AppArmor profile the agent sandbox needs (Linux) — see [security.md](security.md). |
| `kirocrew kas install/status/remove` | Install, inspect or delete Kiro Crew's own KAS engine bundle (`<data home>/engines/kas/<version>/`: a sha256-pinned `@kiro/agent` build plus its Node runtime). `install` installs this release's pinned version (`acp/kas_pin.py`) and refuses a manifest that does not hash to the pin; it takes `--version` and `--unpinned` (another version, for testing), `--url` (an https base; default `agent.kas_bundle_url`), `--from DIR` (a local manifest and its artifacts, for offline installs) and `--force`. A version the data home already holds, or one a platform wheel carries inside the package (`kirocrew-<v>-py3-none-<tag>.whl`, #39623), is a success with no fetch, so re-running an installer passes (`cli.sh` and `install.sh` run `kirocrew kas install` by default once Kiro Crew is installed and print this command when it fails; `cli.sh` then fails a first install with exit 1, the engine guarantee, while a re-run over an existing install keeps 0 and the gateway installs the engine when it starts; `install.sh` exits 1 after its next steps on every run; `make build` and `.\make.ps1 build` end with `kas install --if-in-use` and fail on its exit 1, and `setup.sh` and `minimal_install.sh` run it after pip and fail on it as their last statement; `--no-kas` skips the step and leaves the engine to that start; neither writes `agent.kas_bundle`, which is ignored). `--force` replaces it. A host that cannot run the engine at all (no build for its OS or architecture, or glibc below the floor: `KasHostUnsupported`) exits 3 (`cli_kas.HOST_UNSUPPORTED_EXIT`) instead of 1, and both installers then say the host cannot run it without the retry advice (`cli.sh` also replaces its next steps with what that means for the default agent, and a first install exits 3; a re-run over an existing install keeps 0, because every released `kirocrew update` re-runs the live `cli.sh` on a pipx install and reads any non-zero as a failed update); an `--if-in-use` step exits 0 there with that line, since no retry can install it, and also exits 0 inside an agent sandbox without installing anything, since the sandbox seals the `engines` leaf (an engine the sandbox can see, such as a pod's shared host copy, counts as there) and the gateway installs a missing one when it starts. That check is by version name only: a copy an earlier `--unpinned` install laid down under the pin's name also counts, and `--force` is how to swap it for the pinned manifest's engine. `--if-in-use` installs the pin whatever `agent.kas_bundle` says, and any failure exits 1, which fails the update (the engine guarantee, #39623); every update runs it from the new release (see [The release is the unit of install](#the-release-is-the-unit-of-install)). `status` shows the pin, the version that runs, every version on disk and `(built into the wheel)` for a packaged engine, and exits 1 when the pin is not installed on a host that can run it, whatever `agent.kas_bundle` says; `remove --version V` deletes one. Operator-facing like `doctor`: it runs outside the sandbox, which is the only place the `engines` leaf is writable. The route itself is `agent.kas_bundle` — see [acp-client.md](acp-client.md) § KAS bundle route. |
| `kirocrew kas login/whoami/logout/route` | Crew's own Kiro sign-in from a shell (`cli_kas_login.py`), for a host with no browser and no dashboard session -- the remote crew signed in over SSM by `kirocrew cloud login`, a headless host reached by ssh. `login --api-key-stdin` signs the engine in with a Kiro API key read from standard input (one line, never echoed; `--api-key-receive` / `--api-key-sealed` are the cloud launcher's sealed hand-over of the same save). `login [--provider builder_id\|idc\|google\|github\|external_idp] [--start-url U] [--email E] [--region R]` runs the device-code flow and prints `Open <URL>` + `code: XXXX-XXXX`, polling until approved (exit 0 once the vault holds the credential; `already signed in`, exit 0, over a usable stored identity). `whoami [--format json]` exits 0 with the identity (the `kiro-cli whoami --format json` document, never a token) or 1 when signed out. `logout` removes every stored identity; a gateway on the host retires its agent processes on its next turn. `route` prints `kas-bundle` for any config it can read, whatever the main harness, because Crew owns the Kiro sign-in on every host (`auth/whoami.agent_owns_sign_in`); a config it cannot read is an error naming the path, exit 1 -- the remote sign-in scripts read it on the box. Not an MCP tool: a sign-in moves a credential and the agent must never choose whose. [kas-auth.md](kas-auth.md) § Sign-in from a shell. |
| `kirocrew tailnet status/up/down` | Publish the dashboard on your tailnet (Tailscale) and trust its origin, or stop publishing — see [remote-and-mobile](../../guides/remote-and-mobile.md). |
| `kirocrew remote-control [status [--json] \| on \| off]` | The terminal side of the personal Remote Control setting (`remote_control/cli.py`); a bare `remote-control` is `status`. `off` writes an explicit `tunnel.relay_enabled: false`, and a running gateway stops the relay within a few seconds without a restart. `on` takes effect after Kiro Crew restarts and names `kirocrew restart`, and on a build that locks the tunnel it is refused (exit 1, nothing written). Each `on`/`off` leaves a SEL `remote_control` event. `status` adds a line when it is on only by default (unset, on a Crew with a personal sign-in, a team key or a workload identity), and `--json` carries `by_default`. For a personal Crew on only by default whose stored sign-in cannot own one (none, Builder ID, social, or no Kiro profile; `lease_signin.stored_sign_in_can_host`, a vault read with no refresh), `status` prints "Remote Control: no hosting sign-in found" in place of "on", and `--json` adds `hosting_sign_in_found: false`; this reads the stored sign-in only, not what a running relay is connected to. |
| `kirocrew telemetry status/disable/enable` | Inspect exactly what the anonymous beacon sends, or turn it off permanently — see [metrics.md](metrics.md) and [governance.md](governance.md). |

### Staging is descriptor-pinned, and refuses rather than degrading silently

Snapshot and restore stage through `kiro_crew.pinned_fs`: the parent chain is resolved
once, pinned component by component with `openat` + `O_NOFOLLOW`, and everything
downstream is addressed through the descriptor already held. A validated path and the
inode later opened are otherwise not the same thing, and anything running as the user
— which in this product includes an agent — can plant the swap between the two.

`pinned_fs.py` stays the import path. It keeps the tree operations -- `stage_tree_pinned`
and the verified scan, removal and put-back of a tree -- the two openers under a pinned
parent (`open_in_pinned_parent`, `open_dir_pinned`) and its hand-written `__all__`, and is
a `kiro_crew._facade_mirror` facade over three owners: `pinned_fs_primitives.py` (the
refusal type, skip reasons, platform probes, pinning a parent, a descriptor's real path),
`pinned_fs_dirs.py` (creating and opening directories under a pinned ancestor) and
`pinned_fs_files.py` (copying, writing, reading and unlinking one file). New work goes to
the owner of its responsibility.

`os.supports_dir_fd` is empty and `O_NOFOLLOW` does not exist on Windows, so pinning
is unavailable there. The decision, recorded here rather than only in the pull request
that made it: staging is **refused** on such a platform unless
`--allow-unpinned-staging` is passed, and when it is, the archive's `MANIFEST.json`
carries `"staging": "unpinned"` and `kirocrew restore --dry-run` prints that the
archive was staged by name. The refusal is the default because a by-name walk is not a
slightly weaker version of a pinned one; it is the mechanism whose failure closed two
earlier attempts at this change. The flag is a permission for a platform that cannot
pin, **not** a switch that turns pinning off where it works.

`MANIFEST.json` also carries `"skipped"`: any file omitted during staging (a hardlink
alias, a symlink, an entry that vanished mid-walk, an entry present but refused for
permission -- `unreadable_entry` -- or a component tree a sandboxed run cannot see --
`masked_by_sandbox`) with its reason, so an incomplete archive says so in its own record
instead of only in the console output of whoever ran the command.

The `📋 Snapshot info:` lines a restore prints count `Workspace files`, `Skills`,
`Plan memory files` and `Named memory stores` from the extracted bundle, never from
its manifest's `contents`, so a hand-built or edited bundle shows what it holds. The
export writes those manifest counts with the same rule
(`snapshot_archive._count_bundle_trees`), so a bundle it wrote prints the same numbers.

`masked_by_sandbox` is recorded when the snapshot runs inside Kiro Crew's own sandbox
(`sandbox_launch_mark.launched_in_sandbox()`: a command cron, which always runs in the
`cc` tier, or an agent's shell) and a selected tree is, or sits under, an entry of
`sandbox_leaves._CREW_HIDDEN_LEAVES`. Today that is `crew-teams`. The Linux namespace and macOS Seatbelt backends mask those
leaves at every tier, so what such a run sees there is the mask -- an empty stand-in directory on
Linux, a denied read on macOS -- and never the operator's data. The tree is therefore not
read at all, and the run prints one line naming it and saying that a run from the
operator's own terminal carries it. Staging that view instead would ship the empty
stand-in as the team list on Linux, and record a tree the run can never read as
`unreadable_entry` on macOS.

`unreadable_entry` is the one reason that is a TOLERANCE rather than a screen, and it is
narrow in three ways. It belongs to snapshot creation only -- restore and merge still
stop, because there the unreadable name is the archive's own content and skipping it
would drop data the operator asked to have put back. It covers only the permission
class, so a failing device still ends the command instead of producing a backup that
quietly omits whatever the disk refused. And it covers only reads of the operator's
own file: a refusal to WRITE the staged copy is never recorded as the source being
unreadable. A data home can hold a platform-protected path that no retry will make
readable, and refusing to produce any backup over one file is worse than a bundle whose
manifest names the gap. Files a component DECLARES are not covered: those are
product-owned state, and a bundle that silently shipped without `config.json` would be
worse than a refusal, so that loop still fails hard.

Retention reads those reasons as a **class**, not by name, through one predicate,
`pinned_fs.omits_wanted_data()`. `symlink` and `not_regular` are screened on every run by
design, so a bundle that screened one is complete. `not_regular` means a non-regular file
or a hardlink (more than one link), never a file with no link left: that is a source a
writer renamed over after `copy_file_pinned` opened it, so the copy opens the name again
(at most three opens in all, every check, `expected_src_ident` included, re-run on the
new file) and reports `identity_changed` when it is still replaced, or when a caller's
own `src_fd` was renamed over. Everything else means the archive
may lack data or a consistent database copy it was asked to carry. After a run in the
second class, `--keep` prunes an older bundle only when that bundle is known to lack
every path this run omitted (`snapshot_archive._bundle_lacks_all`): its manifest is
readable with a `skipped` list, and the archive holds no regular file at or under any
omitted path. A skip record alone does not prove absence: `db_unpinned_source` records
a database whose staged byte copy still rides in the archive. Pruning a bundle with
none of the omitted data loses no copy of that data, and a schedule that can never
carry a path still keeps its count: consecutive cron bundles with no files under
`crew-teams` prune each other. Every other older bundle past `--keep` -- one that holds
a file under an omitted path, or whose archive or manifest cannot be read, or whose
manifest has no `skipped` list -- is kept. The run prints how many, which reasons
applied, and their names. A reason code the split does not know
counts as incomplete, because the alternative is pruning the operator's last complete
backup on the strength of a code nobody has classified yet.

A replace restore reads the manifest's record too (`snapshot_archive._recorded_skips`). A
bundle with no `teams.json` under `crew-teams` normally removes the live team document
(the bundle says the source had none), but when the bundle's `skipped` lists that
document or `crew-teams` itself, the bundle never read it, so the restore keeps the live
document, prints `↩️  crew-teams: kept the live teams.json ...` and no `✅ crew-teams`
tick. The writer records data-home-relative skip paths with forward slashes on every
host. The reader also accepts Windows backslashes, so a Windows bundle's omission
preserves the live team document during a POSIX restore. It reads the manifest whole,
without the prune's size bound, because the restore has already parsed it whole
(`_manifest_components`), and a read error fails the replace into its rollback: a record
it could not take in never reads as "the source had none".

The exit status follows the same predicate, but only on request. By default a run that
wrote a bundle exits 0 whether or not it is complete, because existing unattended
callers (the AWS Control app's off-host backup among them) treat any non-zero exit as a
failed backup and would stop uploading a bundle that is written and restorable.
`kirocrew snapshot --strict` exits `3` instead when `omits_wanted_data()` is true for any
`skipped` entry; the bundle is still kept and the prune follows the rule above. Exit `1`
keeps meaning no usable bundle was produced.

SQLite databases are **out of scope** for the pinned staging described here: they keep the
`sqlite3.backup()` path they already had, which reopens the live name. Capturing a live
database without reopening its name is a genuine conflict of requirements — SQLite accepts
only a path and cannot be pointed at a held descriptor — so it is tracked separately rather
than solved alongside the tree walk. The exposure is unchanged from before this staging
work, not introduced by it.

A refusal to stage is a permission decision and is written to the SEL audit log —
`snapshot_rejected` or `state_restore_rejected`, both with `reason=unpinnable_staging`.
A `PermissionError` (EACCES or EPERM) that ends `kirocrew snapshot` is reported the same
way: a directory on the way to the data home that grants search but not read (a
root-owned `0711` parent, a Seatbelt metadata-only ancestor) cannot be pinned, because
`pin_parent` opens each component for reading. The run prints one `❌` line naming the
entry, writes `snapshot_rejected` with `reason=permission_denied`, prunes nothing and
exits 1, instead of ending in a traceback with no audit entry. `pin_parent` itself keeps
raising the `PermissionError`: the staging walk's `unreadable_entry` tolerance relies on
that type, so only the command boundary turns it into a refusal.

The restore's notification merge (`_merge_notifications`) resolves each name **once**:
where the platform can pin, source and destination are each opened through
`pinned_fs.open_in_pinned_parent` (the parent chain walked with `O_NOFOLLOW` from a
caller-resolved root, so an ancestor swap is refused too), the descriptor is judged with
`fstat` (`S_ISREG`) plus `pinned_fs.refuse_hardlink_alias` — a hardlinked alias is a
regular file that no link screen can see, only the inode's link count — and the
validation pass and the copy loop read that same held descriptor — the source rewound
with `seek(0)`, the destination one `O_RDWR|O_APPEND` handle for both its scan and the
append. Validating a name and then re-opening it are two resolutions of the same string,
and the staging tree can be agent-writable (a restore the sandbox launched extracts into
the visible `staging` leaf, `snapshot_scratch`), so a swap between them would append the link
target's bytes into the live `notifications.jsonl` under a validation that had vouched
for a different file. `O_NONBLOCK` is load-bearing, not hygiene: without it a name that
became a FIFO blocks the open forever, converting a refused restore into a hung one.
Where the platform has no `O_NOFOLLOW` (no atomic no-reparse open for the
`O_RDWR|O_APPEND` destination handle), the merge raises `NotificationCopyUnsupported` —
the same type `_install_notifications` raises there — which both merge call sites catch
and degrade to a loud SKIP of that one component, exactly as the copy branch does, rather
than aborting the whole restore. A by-name reparse check followed by a by-name open is a
check-to-open window, and `fstat`/`S_ISREG` does not close it because a reparse point to a
regular file passes it; a link, FIFO or hardlink refusal on a *capable* platform still
raises `OSError` and aborts, because that is a hostile or corrupt source.

The merge's core-file installs resolve each name once as well. `memory.db`,
`memory_index.db` and `crons.json` (and, on the dashboard import, `hooks.json`) are
installed only where the data home has none, through
`snapshot_merge._install_core_file_if_absent` — `pinned_fs.copy_file_pinned` with
`skip_existing=True`, the config component's existing install path. The source is
opened once with `O_NOFOLLOW` (where the platform has none, through
`platform_compat.open_file_no_reparse`, handed over as `src_fd`) and judged on its
descriptor (regular, one link); the destination is created `O_CREAT|O_EXCL|O_NOFOLLOW`. A by-name `is_file()` followed by
`shutil.copy2` was two resolutions: a dangling link at the live name passed the check and
was then followed out of the data home, and a hardlink alias in the staging tree was
installed as the core file. A skipped install is printed and the component loses its tick;
the line names which cause it was (an occupied live name, or a refused bundle copy already
reported above), via `snapshot_merge._core_file_not_installed`. An existing
`memory_index.db` beside a freshly installed `memory.db` is kept, never overwritten, and
reported as `memory_index.db: existing index kept, not replaced; the gateway rebuilds it
on its next start` (the dashboard import lists `memory search index (kept the existing
one; rebuilt when the gateway restarts)` in `items`, an opener the Portability tab counts
as not applied, and adds `memory_index` to `refused_merges`), because until the gateway's
startup `rebuild_index` runs that index does not match the imported memory and search
misses its rows.
The cron merge (`_merge_crons`) opens each store once, judges and reads the descriptor
(regular, one link; the live store's parent pinned where the platform can), and rewrites
the live store with an atomic replace in that same pinned directory, carrying its mode
and access-control xattrs from the still-open read descriptor, only after re-checking
the name still holds that regular inode; a mismatch imports nothing. Holding the
descriptor keeps the inode alive, so its number cannot be reused by a planted entry.
The replace stages a temporary by name inside the data home, as the cron store's own
save does, so a same-UID writer that can replace that temporary is not stopped. A
rename replaces the entry and never follows it. Where the store can be pinned but the
xattr API is absent (macOS: `atomic_write.ACCESS_CONTROL_XATTRS_SUPPORTED` is False),
`_cron_rewrite_in_place` makes the merge open the live store read-write and truncate and
rewrite that same validated inode instead, after the same identity re-check, so a
hand-set ACL survives exactly as it did when the merge wrote by name. `atomic_write`
itself carries a macOS extended ACL from a passed descriptor, so the ACL does not need
this rewrite; the merge keeps it until it is moved back to the atomic replace. Residual, macOS
only: that rewrite is not atomic, so a crash or a full disk mid-write can leave a torn
`crons.json`. The memory merge (`_merge_memory`) opens the staged `memory.db` once,
through its `ATTACH`, and runs `PRAGMA src.integrity_check` on that attached database, so
a database swapped in at the name after the check is not the one imported. SQLite takes
only a path, so that open is by name: unlike the core-file installs it does not judge the
file's type or link count, and it reads only the four allowlisted memory tables.

The dashboard's import path (`portability.apply_import_zip`) is the **exception**, and
deliberately: it has no flag and no consent surface, so refusing there would not mean
"ask the user", it would mean deleting import on that platform. It therefore proceeds with
a by-name traversal where pinning is unavailable and records `"staging": "unpinned"` in its
returned summary, with a logged warning. Snapshot and restore keep refusing, because
`--allow-unpinned-staging` lets them ask. The per-entry screens apply on both paths — the
copy opens `O_NOFOLLOW` and the walk rejects links and reparse points — so what the import
path gives up is ancestor-swap resistance, not link resistance.

The import's cron sanitizer (`portability._sanitize_imported_crons`) resolves the staged
`crons.json` once in the same way: its parent is pinned where the platform can, the
store is opened `O_NOFOLLOW|O_NONBLOCK` (through `platform_compat.open_file_no_reparse`
where there is no pinning) and read through that descriptor, and anything that is not
one regular file — a link, a FIFO, a hardlink alias — is reported as an unreadable store
and replaced with an empty one. A Replace takes that one out of the staged archive, so it
leaves this install's jobs as they are. Every rewrite is an `atomic_write` into the pinned
directory, so a link or hardlink alias swapped in after the read is replaced, never
written through. A missing store, or a directory at that name, is left alone as before.
The staged `notification_settings.json` in the same directory is rewritten by
`atomic_write` too, for the same reason.
The merge that consumes the sanitized store reads it again by name; closing that second
resolution is the merge's job, not the sanitizer's.

`kirocrew restore` applies the same rule to its staged bundle before either mode reads
it (`snapshot._hold_back_executables`), so a bundle restored from the CLI cannot start
running commands on the next gateway start: a `command` or `script` cron is restored
paused (`user_paused`, `enabled` false) and a `command` failing `_vet_shell_command` is
dropped, through `_sanitize_imported_crons(..., drop_malformed=False)` — the restore
keeps its own shape handling (merge skips an unusable store, replace validates it), so
only the per-job rules apply: the vet, the pause, and the grant and creator rules below.
When the bundle's store is installed whole (replace, or a merge into a home with none), a
job the scheduler cannot load is also taken out and named (`unloadable`).
A hook in the staged `hooks.json` that has a `command` is restored with `enabled` false by
`portability_vetting._disable_imported_script_hooks`, which parses the file's bytes the
way the hook store does, keeps every other top-level key (webhook resume contexts) and
leaves skill-only hooks alone; the dashboard import
calls it too and lists the names in `disabled_hooks`. The dashboard import leaves out a
`hooks.json` that the hook store cannot load and names it in `refused_merges`, so this
install's file stays. Where a Replace would put it over a file that loads whole, one entry that
the store leaves out, or two with one id, is enough for that (`portability._hooks_left_out`, the
rule of `persisted_hook_store`), and so is an enabled PreToolUse hook whose matcher or
command is not text or whose `run_count` is not a number, which blocks every tool call. The import's answer names up to five such entries. A file that it takes is
written as UTF-8, the one encoding the webhook readers take. A server in the staged data-home
`mcp.json` that is not already muted and carries any key but `timeout` and `timeoutMs` (an
entry with no launch of its own is merged over a same-named server another file declares,
so its `args`, `env`, `autoApprove`, `disabled` or `disabledTools` would change that server) gets `disabled` true from
`portability_vetting._disable_imported_mcp_servers`, which parses the bytes the way
`user_json.read_user_json_object` does (comments and trailing commas allowed) and keeps
every other entry and key, refusing a rewrite that would discard comments or trailing
commas. An entry that this install has under the same name with equal settings
(`portability_vetting._same_mcp_settings`) takes this install's on or off state instead, off
when any spelling of its name is muted here (`mcp_server_alias`). Both the restore and
the dashboard import hold the MCP writers' lock from that comparison until the swap is done. The
restore may still replace a file that such a server runs, so each one that is on is named as
still on, with that risk (`mcp_servers_left_on` in the dashboard import). An entry that is
off in a commented archive and on here stays off and is named, because switching it on would
need a rewrite. The record of the servers "All on" may
switch on (`x-kirocrew-switched-off`) stays this install's, except in a commented archive that
brings its own. The server is named when the file is installed (a replace, or a merge
into a home with none), and the dashboard import, where only a replace installs it, lists
the names in `disabled_mcp_servers`. The restore prints the paused,
disabled and dropped names, and where to switch each back on (Schedules, Hooks, MCP
Servers). A paused
`command` cron the platform can never run (native Windows,
`mcp_cron_vet._command_cron_platform_refusal`) is kept and paused the same way, but the
sanitizer returns it in a third list, `unrunnable`, audited with that refusal: the restore
prints it in its own group with the advice to recreate it as a script or message cron, and
the dashboard import lists it in `unrunnable_crons` instead of `paused_crons`. The jobs the
dashboard import drops are in `rejected_crons`, which the import card names as an error. A merge
into a home that already has a `hooks.json` keeps that file, so no bundle hook is named.
Message-only crons are restored enabled, but never with a carried approval: the import drops
each job's `owner_approval_mode`, `person_owner_key` and `approval_mode`, and keeps
`owner_member_id`. A same-install `kirocrew restore` drops them too, so a Bot's job asks
again after a restore. A message-only cron also loses its `env`: those variables would be
set on the scheduled agent's own process (`cron_fire._cron_extra_env`), so the job runs
with this install's environment. That includes an app's message cron: one its app's
manifest declares gets the manifest's `env` back when the app is disabled and enabled
again, and one the app made at run time does not. A `command` or `script` cron keeps
its `env`, because it is restored paused and a person starts it. A `created_by` that is a
Slack user id (it has no `:`) is replaced
with `import:settings`, so a channel-less job sends its result and failure alerts to this
install's owner (`delivery._cron_dm_user`), not to the user the archive names. That holds
for every such id, a teammate's included: their restored channel-less jobs report to the
owner. A tagged creator (`app:<name>`, `import:<source>`) is kept, so an app's schedules
restore as the app's own. The fields that name where a job runs and posts are kept as
written: `session_key`, `member_id`, `memory_store` and `execution_context` name this
install's own sessions, Bots and memory stores, and `channel` and `thread_ts` name a Slack
channel, where the bot posts only if it is already a member.
`mcp.json`, the MCP Servers page's store in the `config` component,
is restored like the other settings documents, with the servers that are new here or differ
from this install's switched off, as above. The
launch approvals that let a stubbed server run outside the session sandbox
(`mcp-launch-approvals/`) ride in no component, so such a server runs inside the
sandbox until it is approved again in MCP Servers.

The same staging step holds back the bundle's agent config under `workspace/`
(`snapshot_agent_config._hold_back_agent_config`, re-exported by `snapshot`; names in
`_AGENT_CONFIG_NAMES`: `.claude`,
`.mcp.json`, `.kiro`, `.codex`, `.goose`, `.goosehints`, `.opencode`, `opencode.json(c)`,
`.pi`, `.mimocode`, `mimocode.json(c)`), at any depth and matched ignoring case. It covers
every `workspace/` tree the selected components install, read from the component table
(`_restored_workspace_trees`): the whole tree for `workspace`, and `workspace/memory` and
`workspace/knowledge` for `memory` on its own. The
archive's copy is removed from the staged tree, so Merge installs none of them; Replace
also copies the live tree's own copies into the staged tree, so the live config survives
the swap and a name the live tree lacks ends up absent. The restore names each held path
as kept or absent. Notes (`CLAUDE.md`, `AGENTS.md`) restore as usual and are named; Merge
keeps a note the live tree already has. The dashboard import applies the same rule and
lists the paths in `held_agent_config`.

The dashboard import's Merge follows the same never-overwrite rule as
`kirocrew restore --mode merge` for the settings documents (`config.json`,
`config.local.json`, `ui-prefs.json`, `notification_settings.json`): it installs one
only where the destination has none, never installs the `config.local.json` overlay,
and names each document it kept in the summary (`settings_kept`). Its Replace restores
`ui-prefs.json` and `notification_settings.json`, and replaces an existing `config.json`,
`config.local.json` or `hooks.json` only when the request carries `include_settings=1`
(the dialog's checkbox, off by default; `SETTINGS_PICK_FILES`), backing up the replaced
documents into `pre-restore-<ts>/` first. A missing live file is installed either way,
except `config.local.json` while `config.json` is kept (named in `settings_not_installed`),
and the files kept are named in `settings_kept`. `kirocrew restore --mode replace` follows the
same rule with `--include-config`, prints one notice naming the three files (also under
`--dry-run`) and, when picked, a second line that the archive may not come from this install.
The rule and its writers are in [config](config.md#settings-import-dashboard-merge). A
`config.json` or `config.local.json` either tool installs keeps the archive's approval,
hook and sandbox settings, so restore only a bundle you made; that section also says
when a Merge installs `config.json`.

Each rule above has one owner. `kiro_crew.snapshot` is the command and API facade: it
holds `snapshot_main` and `restore_main` and the outbound redaction seam.
`restore_main` sequences extraction and the bundle-shape refusals, and writes their
`state_restore_rejected` audits. The facade re-exports the owners' names, so every existing
import keeps resolving. The owners read the helpers, drivers and limits a test replaces
(`_copytree_safe`, `_do_replace_mutations`, `sqlite3`, `_MAX_ARCHIVE_MEMBERS` and the rest
of `LATE_BOUND` in `test/test_snapshot_refactor_seams.py`) through `kiro_crew.snapshot` when
they use them, via `snapshot_components._facade()`, so a patch of one of those names on the
facade reaches the owners' call sites too, and the facade stays a plain module. Every other
name an owner uses resolves in that owner's own globals, so a test patches it on the owner
module. The same test file scans `test/` and every `tests` package under `src/kiro_crew` and
fails on a patch no call site sees: a facade patch of a name an owner reads from its own
globals, an owner patch of a `LATE_BOUND` name, and a patch of either whose name it cannot
resolve outside the sites it lists. No owner imports the facade: `_facade()` reads it from
`sys.modules`, since the facade imports every owner and is loaded before any of them runs.
`test_snapshot_refactor_ownership.py` pins both halves: no owner imports the facade, and no
module outside the snapshot family imports an owner.

- `kiro_crew.snapshot_components` owns the component table, the never-ship and host-local
  rules, and the tree-root check `safe_tree_root`.
- `kiro_crew.snapshot_archive` owns staging and the bundle format. That covers the pinned
  tree copy with its refusal (`_staging_is_pinned`), the consistent SQLite capture, the
  extraction filter, the archive bound and the manifest readers.
- `kiro_crew.snapshot_restore` supplies the bundle predicates those refusals rest on
  (`_component_payload_absent`, `_components_absent_from_bundle`,
  `_trees_absent_from_bundle`), the content-soundness refusal
  (`_refuse_corrupt_source_databases`), the destination guards, and the replace transaction
  with its rollback.
- `kiro_crew.snapshot_merge` owns the merge algorithms: memory rows, cron jobs,
  notification records and no-overwrite trees.
- `kiro_crew.snapshot_scratch` owns where a build or a restore holds its tree in the clear
  (`scratch_tree`): a per-call directory under the masked `transfer-staging` root, or the
  `staging` leaf for a run the sandbox launched ([security](security.md), `staging`).
- `kiro_crew.snapshot_build` builds a bundle: the size estimate
  (`_estimate_selected_bytes`) and the `MANIFEST.json` writer (`_build_snapshot`), which
  stages the selected components and publishes the owner-only tarball.
- `kiro_crew.snapshot_merge_driver` owns the merge-mode driver (`_do_merge`), which runs
  each selected component through those algorithms, and the notification copy
  (`_copy_notifications`).

| `kirocrew config get [key]` | Print full config or a dot-path value; where the security policy's `mcp_registry_mode` is on, `agent.mcp_registry_mode` reads as on (`True`; `true` in the full JSON) and stderr says the policy sets it ([governance](governance.md)) |
| `kirocrew config set <key> <val>` | Set a config value (auto type detection). A key the loaded config does not hold and the schema does not declare exits 1 with `Unknown key`, on `--local` too. Both forms also accept the slack keys `to_dict()` writes from outside the section (`slack.dm_activation`), stored or not, type-checked against the field they come from (`null` included), and refuse that field's top-level spelling (`observe_ttl_hours`, exit 1, naming `slack.observe_ttl_hours`), which the loader never reads, and a key under `slack_channels` (exit 1, nothing reads it). A `--local` write of a whole object (or a scalar) over an overlay section replaces it; when that removes keys the section held, a stderr hint after the write names each dropped dotted key and the dotted-leaf form that keeps siblings (`_overlay_keys_dropped`). The write itself is unchanged. A base (non-`--local`) write of a key `config.local.json` also sets still writes `config.json` and exits 0, and a stderr warning names each written leaf the overlay overrides (so the saved value does not load) without printing the overlay's value; an unmodelled key outside `OVERLAY_READ_UNMODELLED_KEYS`, at the top level or directly inside a modelled section or a named record, is not named, since no reader takes the overlay's value for it; for a shadowed `agent.bot_name` the sanitizer's "will load as" line is left out. A value that parses as a non-finite number (`nan`, `inf`, an overflowing `1e999`) is still saved, as `NaN`/`Infinity`, with a stderr warning naming each such key: the loader's number reader (`config.fields._safe_float` / `_safe_int`) loads it as the key's default, so it will not take effect. A key whose schema declares an enum refuses a value outside it on every write, by dotted key or as a leaf inside an object written at a key above it (exit 1, naming the selectable values and the leaf's dotted key; a `null` leaf inside an object is not checked and is saved as before), because the load path answers such a value by degrading it with a warning rather than rejecting it; the write is the last point where the mistake is still attributable to the command. What is written is the enum's own spelling: a case variant is canonicalised (`agent.log_level debug` stores `DEBUG`), and a key with a loader-side alias table (`stt.model`, through `stt.models.canonical_name`) stores the row the alias names (`turbo` stores `large-v3-turbo`). Only declared enums on concrete registry paths are checked; a wildcard path (`slack_channels.*.activation`) keeps reaching the loader's own degrade rule. Type is checked only on a declared leaf's first write (`_declared_type_error`); the enum check has no stored value to stand in for it. `knowledge.extraction_model` and `decisions.nudge_wake.llm_model`, set by the dotted key or inside an object above it, are held to the Settings spec's type, length bound and pattern (exit 1, nothing written; a `null` passes, as it does on a stored leaf), because the installer copies the first into the knowledge agent's spec as written and the decision gate scrubs the second from every judge decision when it is not a bare id; the other model pins take any id, and `agent.role_models.<role>` and `agents.<name>.model` refuse a value that is neither text nor `null` (exit 1), since the loader would read it as unset. An integer or number key is held to the range of its Settings PATCH rule, and `timezone` to the Settings check for that key, and `agents.<name>.approval_mode` to `MEMBER_APPROVAL_MODES` or unset (`""`, `null`) with the dashboard's `invalid_approval_mode` wording, by dotted key or inside an object (exit 1, nothing written, on `--local` too), because the loader clamps or replaces such a number, falls back to UTC for such a zone, or reads such a mode as unset (which opens the Bot in `trust`, kirodotdev/KiroCrew#53340); a rule with a clamp function is unchanged. `memory.history_max_days` and `memory.history_idle_hours`, which have no PATCH rule, are held the same way to the lowest value the loader keeps (`0` and `0.5`), with no ceiling. A number Settings shows read-only, so it has no PATCH rule (`agent.tool_approval_timeout_secs`, `agent.subagent_auto_max`, `agent.max_subagents`, `agent.subagent_timeout_secs`), is held the same way to the range the loader clamps it to (`_loader_range_error`; `0` stays writable for the last two); the loader's own cap of the approval wait below the turn ceiling depends on a second key and is not checked here. An effort pin that declares no enum (`agents.<name>.reasoning_effort`, `agents.<name>.worker_reasoning_effort`, `agent.role_efforts.<role>`, `slack.code_channel_defaults.reasoning_effort`) is held to a level the loader keeps (`coerce_effort`) or unset (`null` or a blank string), and a name inside an `agent.role_models` or `agent.role_efforts` object to the roles the loader reads for that map (`ROLE_MODEL_KEYS`, and `bot_background` for efforts): any other value or name exits 1 and is not stored, by dotted key or inside an object, on `--local` too, because the loader reads such a level as unset and reads no pin under such a role, so the Bot, the role or the channel runs at what it inherits. `decisions.nudge_wake.provider` is held to a name its reader keeps (`auto`, `jev` or `llm`, after trimming outer spaces and folding case) or unset (`null` or a blank string): any other value exits 1 and is not stored, by dotted key or inside an object, on `--local` too, because the reader takes such a name as `auto`, so the wake judge runs on the lane `auto` picks, whatever name was written. `dashboard.user_role` and `dashboard.user_technical_level` are held the same way to a slug the profile block matches (as written: one it has a phrase for, or `other` for the role), or unset: the loader keeps any text there, and the profile block a session starts with names nothing for a slug it does not know. A **list-typed** key (declared `array` in the registry, wildcard paths matched segment by segment) never goes through the scalar parser: `_parse_list_value` accepts a JSON array and nothing else, and otherwise exits 1 before anything is written, on `--local` too; an array with a control character in an item exits 1 the same way, because shells pass the backslashes of a typed Windows path through unchanged and JSON reads the `\t` and `\b` of `["C:\tools\bin"]` as a tab and a backspace; its retry forms double each backslash and name `--value-base64`, and a last line says a value that needs a tab or a newline is saved in `config.json` with `kirocrew config edit`. A value that is no JSON but becomes an accepted array once each backslash is doubled (`["C:\Tools\bin"]`) gets the same retry forms and is shown as typed. The case it exists for is Windows PowerShell 5.1, which strips the inner quotes of `'["a","b"]'` so the CLI receives `[a,b]`; the scalar parser stored that as a string and the loader then dropped the whole list field to its default (`agent.apps_trusted` un-trusting its apps). No comma-list spelling is accepted, because a list field's item type (`list[int]` or `list[str]`) is not known at the write. The refusal prints retry forms that survive PowerShell 7.3+, Windows PowerShell 5.1 and sh. Any other value that JSON reads (an object, or a string typed in quotes) is refused the same way, exit 1 and nothing written, when one of its strings, an object's keys included, holds a control character (`_escaped_control_error`, right after the parse, before the config is read or any key check runs), with retry forms shaped as an object or a JSON string; text that is not JSON is kept as typed. The loader is unchanged. **`--value-base64=<token>`** carries the value as standard Base64 of its UTF-8 text, as ONE attached argument, in place of the positional `VALUE`. After a strict decode (`base64.b64decode(validate=True)`, then UTF-8) the text goes through the same list/scalar parser and the same writer as a positional value, so the stored config is identical. It exists because Windows PowerShell 5.1 drops a separate empty-string argument before a `.cmd` shim and rewrites quotes, so no positional spelling is safe in every shell; an attached token has no quotes and no empty argument. The empty token (`--value-base64=`) is the empty string, detected with `is not None` (never truthiness) and so is a value, not a missing one: a scalar key stores empty text, and a list key refuses it as not a JSON array (an empty list is the token `W10=`, the text `[]`). Combined with a positional `VALUE` or with `--file` it exits 1 before any write; a malformed alphabet, bad padding or non-UTF-8 bytes exit 1 with a `--value-base64:` message and write nothing. `--local` and the key argument work as before. The Settings command rows (see learn-cron-dashboard) generate only this form. Setting `mcp_gateway.stub_servers` (keyed, on `--local`, or inside a `--file` document) names on stderr, after the write, each listed server the launch-approval store holds no approved launch for, because the next gateway start refuses it until it is approved in **MCP Servers**; a reserved `kirocrew-*` server and a never-pooled one are not named, and the write is unchanged. |
| `kirocrew config set --file <path>` | Replace config from a JSON file. Refused when the file has none of the Bots, or none of the named memory stores, that `config.json` holds (`config/bot_loss.py`; `kirocrew config edit` may remove them). After the install it prints the keyed `config set` restart notice for the leaves the document changed or dropped that need a gateway restart (`restart=True`) or restart one part alone (named with what that interrupts, `cli_config_restart_hint.restart_notice`), and for `channel_servers.servers` under `slack.transport` `relay`, which waits for a gateway restart (`waits_over_relay`) (on `config.json`, leaves `config.local.json` shadows are skipped; with `--local`, the value that loads is compared), and no line when none moved or the install was refused |
| `kirocrew config set decisions.model_route '<object>'` | An object written at the route map, or at `decisions` above it, is held to the tiers the loader reads (`DECISION_MODEL_ROUTE_TIERS`: `simple`, `medium`, `complex`). A name outside them exits 1 with `not a tier the loader reads` and the three tiers, and the object is not stored, on `--local` too, whatever the name holds (`null` included); a name that holds a dot (`a.b`) is one name and is refused like any other (`cli_config_settings_checks._unread_tier_error`). The loader drops such a name, so a stored one would route nothing. The check reads names only, so it refuses no tier for its value, and the dotted key of a name that is not a tier answers `Unknown key`. |
| `kirocrew config set agent.child_env_defaults '<object>'` | An object written at the map, or at `agent` above it, is held to the names the loader reads (`CHILD_ENV_DEFAULT_NAMES`: `RAYON_NUM_THREADS`, `TOKIO_WORKER_THREADS`). A name outside them exits 1 with `not a name the loader reads` and the two names, and the object is not stored, on `--local` too, whatever the name holds (`null` included); a case variant, a padded name and a name that holds a dot are refused like any other (`cli_config_settings_checks._unread_env_name_error`). The loader drops such a name, so a stored one would reach no child. The check reads names only, so it refuses no accepted name for its value, and the dotted key of another name answers `Unknown key`. |
| `kirocrew config edit` | Open config in `$EDITOR` |
| `kirocrew config set <key> '<object>'` | An object written at a key above its leaves (`config set agent '{"sandbox": "auto"}'`). Each leaf is held to the checks of its dotted key before anything is written (`_checked_leaves`): the declared enum (see `config set <key> <val>`), the declared type, the `stt.threads` rule (the count is what is stored, `auto` as `0`), the `agent.acp_failover` block check and, for the slack keys `to_dict()` writes from outside the section, the type of the field they come from and the activation names of `slack.dm_activation`. A refused leaf exits 1 naming its dotted key and nothing is written, on `--local` too; a `null` leaf is not checked and is saved as before. A member whose name holds a dot is one name and not a path (`{"terminal.shell": 7}` under `dashboard` does not set `dashboard.terminal.shell`): these checks and the two pin refusals below leave it alone, and the Settings checks that run after them hold it to no number range, which is looked up by the joined key (`memory '{"provider.timeout_secs": -1}'` is saved as written). The Settings checks that read a key's parts still apply under such a name (`agents '{"a.b": {"approval_mode": "zzz"}}'` is refused). The loader answers a leaf these checks refuse with another value (the key's default, failover off, `mention`) or keeps it in a type its readers do not expect (a number under `dashboard.terminal.shell`), so the write is the last point where the mistake is still attributable to the command. Only a leaf on a concrete registry path is type-checked, and the retry lines a string or list key prints for a bare word are not printed for a leaf. A `true` for `telemetry.beacon_enabled`, or for a path that opens the dashboard to the tailnet (`TAILNET_OPENING_PATHS`), is refused while an administrator's policy pins that capability off, by dotted key or inside an object (`_paths_set_true`; exit 1, nothing written, on `--local` too); `false` stays writable. |
| `kirocrew config defaults [keys…] [--adopt \| --keep]` | Review stored values that still hold a superseded default, limited to the named dotted keys when given. `--adopt` removes the stored keys so the current defaults apply; `--keep` records the stored values as intentional and stops reporting them. See [config.md](config.md) |
| `kirocrew config restore [--all] [ID]` | List the newest 20 kept earlier versions of `config.json` (`--all`: every one), newest first, with the time each took effect, its Bots and named memory stores, and its id; then ask for a number (Enter changes nothing). Without a terminal it only lists. With an id it puts that version back at once. It prints the command that undoes it (or, when the config writer would refuse that version, such as one with a provider key in plain text, its file and what to change first) and the restart line `config set` prints, and never a setting. It also works when no copy of the current file can be kept, or that file cannot be read or does not parse (it is set aside, not deleted, and the output says where), and over an outside edit held for review (kept, and named in the output). Exits 1 and changes nothing for an unknown id, when the new file cannot be written, when the current one can be neither kept nor set aside, when `config-history` is not a folder your account owns, when `config.json` is no regular file or a link to a missing one, when its endorsed copy cannot be made readable, and inside a Kiro Crew sandbox. See [config.md](config.md) |
| `kirocrew config pending [list \| apply <file> <signature> \| discard <file> <signature>]` | Where the Linux sandbox seals the settings files, list each one changed outside Kiro Crew (its changed keys, credential-bearing values withheld, every key and value JSON-quoted) with the exact Discard command for the version shown, and the Apply command when the file is valid JSON; Apply and Discard run the Settings > Security writer for that version and exit 1 when the file has changed since. For a gateway without the dashboard. Apply and Discard are refused inside a Kiro Crew sandbox, and none of it is an MCP tool: it is the owner's decision. See [config.md](config.md) |
| `kirocrew memory list/search` | Inspect vector memory (entries, semantic search). `search --layer vector\|history\|all` picks episodic semantic recall, keyword search over the markdown preferences, projects and daily history, or both (the default). Both take `--store <name>` (default: the default store), admitted as `export --store` is: an undeclared name, or a named store with no database, is refused on stderr with exit 1 and nothing is created. The markdown layer is the default store's only, so `search --store <named>` searches that store's episodes alone, and with `--layer history` it is refused |
| `kirocrew memory stats [--store <name>]` | Print one store's counts (default: the default store, admitted as `list --store` is): active and deleted semantic and episodic rows, how many episodes are embedded (with a note when rows wait for the gateway's re-embed sweep), the FAISS index size or the stdlib cosine fallback, audit events, and this process's read counters. The gateway's own totals are `GET /api/memory/observability` |
| `kirocrew memory audit` | Scan every declared memory store for suspicious content (`security.scan_memory`): the default store first, then each named store, covering facts, directives, episodes, metadata, revisions, learned history, consolidation receipts and V1's lessons file. Prints each finding with its type, key, store and warning, or a clean line. It takes no flags |
| `kirocrew memory show [preferences\|projects\|history]` | Read the markdown memory layer (all three when no target given); `--format md\|json`, `--since YYYY-MM-DD` for history |
| `kirocrew memory export [--output <file>] [--store <name>] [--include-markdown]` / `kirocrew memory import <file> [--store <name>]` / `kirocrew memory migrate` | Export one store's rows to JSON (`--output`/`-o`, default stdout; on Linux and macOS a new output file is created with POSIX mode `0600` from its first byte (on Windows it keeps the folder's inherited ACL), an existing one is truncated in place and keeps its mode, and a link at the name is followed), import an export file back, or migrate legacy markdown memory into the vector store. Both `export` and `import` take `--store <name>` (default: the default store), so a named store's rows are reachable in either direction as they already are for `backups`, `restore` and `carve`. `--include-markdown` adds the markdown layer and is DEFAULT-STORE ONLY: a named store's markdown root is under the fenced `memory_stores/` subtree, whose refusal `markdown_snapshot` cannot distinguish from an empty file, so the combination is refused on stderr with exit 1 rather than reported as empty. `export` writes at most 10,000 episodes and 1,000 events (`_EXPORT_EPISODIC_LIMIT`, `_EXPORT_EVENTS_LIMIT`) and warns on stderr when it stops at a cap. A semantic row's stored vector ships as base64 of its float32 bytes; when any ships, the payload ends with `embedding_space_sig` and `embedding_model` (`{"model_id", "dim"}`, or `null` when this process cannot name the model). `import` keeps such a vector only on a store with no embedder (the CLI's) whose recorded space, the active backend's space and the payload's declared model all give the same signature; any other row lands without a vector for the gateway's re-embed sweep. `import` checks its input before any store opens: a missing argument, an absent file, a file that is not JSON, a payload that is not an export object (including an object with neither a `semantic` nor an `episodic` key), or a `semantic` / `episodic` collection that is not a list writes one line to stderr and exits 1, with nothing imported. An `import` into a private V2 store is refused the same way, because it cannot carry the rows' facets. An `import` that created a named store's database and landed no row removes that database (or says it could not) and exits 1. When rows are skipped, `import` names on stderr the rules they broke (the store's allowed key prefixes and confidence threshold, a non-empty value, an episode's text length bounds and content screen, and an episode the store already holds) and points to `kirocrew -v memory import` for each semantic row's reason (`_import_skip_hint`); when the file held rows and none landed it also exits 1 |
| `kirocrew memory import-text <file> [--store <name>] [--yes \| --dry-run]` | Offer the facts in a plain text or Markdown file (one per line or bullet; headings, fences, lines ending in `:` and lines with no letter or digit, such as a rule or a table divider, are skipped) and save the ones the owner confirms into the default store, or the store `--store` names (`memory_import_text.run`). `--store` is admitted the way `memory import --store` admits it (`_admitted_store_path`, then `_refuse_v2_import_destination`): an undeclared store exits 1, a private Bot (V2) store exits 1 before anything opens, and a named store with no database yet is created only when a fact is saved. The file may be at most 256 KiB, one fact at most 500 characters, and one run proposes at most 200. It lists only facts the store does not hold (compared with whitespace collapsed and case folded, and by the fact's `user.imported_<digest>` key, so an imported fact the owner has since edited counts as already known) and the owner has not forgotten, then asks which numbers to save (`all`, or Enter for none). `--yes` saves every listed fact, `--dry-run` saves none, and with no terminal it saves none and says to re-run with `--yes`. Each fact is written with `set_semantic_if_absent` under `user.imported_<digest>` with source `import`, so it never replaces a stored fact and a second run is a no-op. No network or model call |
| `kirocrew memory backup/backups/restore` | Take hot copies of Global, declared named V1 and actively owned V2 stores (`--keep <n>`), list a store's copies newest-first (`--store`), or stage a restore (`--store`, `--from <file>`, defaulting to that store's newest). Both V1 and V2 activate restoration at gateway restart. Archived V2 stores are excluded from routine backups. `restore --store <member-store> --cancel-pending` cancels a staged intent while preserving current memory and its backup; it is mutually exclusive with `--from`. `restore --store <member-store> --merge-from <memory.db>` adds back only the rows that copy has and the live store lacks, without a restart; it is a dry run unless `--apply`, and it is mutually exclusive with `--from` and `--cancel-pending` (see [memory-skills-hooks](memory-skills-hooks.md#automatic-backups-memory_backuppy)). A failed activation still requires restart after cancellation. All three dispatch BEFORE the shared vector store is opened, because opening it raises on exactly the corrupt file these verbs recover. `backup` exits 1 when any store failed to copy (a skipped store is not a failure). `backup --store <name>` copies only that store, so its exit code answers for that store alone. `backup --store` and `backups --store` exit 1 for a name that is not a declared store. See [memory-skills-hooks](memory-skills-hooks.md#automatic-backups-memory_backuppy) |
| `kirocrew memory retired` | List the episodes a semantic write superseded and restore one (`--restore <id>`, `--limit`, default 20 and at least 1: SQLite would read `LIMIT -1` as no limit). `--restore` exits 1 when the id is not a retired episode. Default store only — it has no `--store`, so restoring a retirement inside a silo is a dashboard action. See [memory-skills-hooks](memory-skills-hooks.md#supersession-retirement-and-why-it-is-bounded) |
| `kirocrew memory forget <key>` | Delete one semantic key from the default store. It prints the value, asks you to type the key again, then sends `DELETE /api/memory/semantic/{key}` to the running gateway over its owner-only dashboard socket with a credential from `/api/token/local`. Both connections send nothing unless the kernel-reported peer pid is the gateway pid recorded for that port, with its recorded start identity. So the delete passes the same owner gate as a dashboard delete (`_memory_write_gate`); with no gateway reachable it deletes nothing. The request carries the shown value as `expect_value_json`, so a value that changed after it was shown is kept. `--superseded-by <key>` records the winner and is refused when it is not live or is the key itself. An absent key exits 1. Before any store opens the verb also refuses from an agent session's shell (`mcp_caller.resolve_own_identity()` names a session or cannot answer) and without an interactive terminal. Those two keep an agent from running the verb; they do not authorize the delete. Not on Windows (no dashboard socket): use the dashboard Memory page |
| `kirocrew memory forget --file <path>` | Delete every key a file lists, one per line (surrounding whitespace stripped, blank lines skipped, a repeated key counted once; `pref.*` and `lesson.*` keys alike, as `kirocrew memory list` prints them). It prints each live key once with a one-line preview of its value (at most 80 characters) and each absent key as not found, then asks once: type the number of live keys shown. Any other answer forgets nothing and exits 1; with no live key it asks nothing. Each key then goes through the same gateway delete as the single-key form, carrying the value shown as `expect_value_json`, so a key whose value changed after the list was shown is kept and reported as failed with its reason. One credential from `/api/token/local` serves up to a minute of deletes (`CREDENTIAL_REUSE_SECS`, half its two-minute lifetime): each mint registers a one-time link nonce and the gateway keeps only the newest 50, so a mint per key would push out sign-in links nobody has opened yet. It ends with `Forgotten: N. Not found: N. Failed: N.` and exits 0 only when every listed key was forgotten. The key argument and `--file` are exclusive, `--superseded-by` is refused with `--file`, and the same refusals run first |
| `kirocrew memory create-store <name>` | Create the directory of a named V1 store declared in `memory_stores` (`memory_stores.create_declared_store`). This is the only creator of such a directory: use never creates one, because `require_memory_store` refuses a missing directory before `ensure_memory_store_dir` is reached, so a deleted store stays missing rather than coming back empty. An existing directory is left untouched. Refuses the default store, an undeclared name and a V2 member store (provisioned with its member). `kirocrew doctor` names this command for a declared V1 binding whose only defect is the missing directory. It does not move a pre-`memory_stores/` tree; that stays a manual step |
| `kirocrew memory carve --store <name>` | Filter or count a crew store's rows by their carve facets: one flag per facet (`--scope/--surface/--crew/--session-key/--derived-from`), `--kind`, `--count-by <axis>` for grouped counts, `--limit`/`--offset`. Facets exist only on a crew memory store, so the default store answers with a named refusal rather than an empty list. See [memory-skills-hooks](memory-skills-hooks.md#who-reads-a-facet) |
| `kirocrew memory dream run` / `kirocrew memory dream list [--store <name>] [--json]` | Dreaming, `memory.dream: propose` only (`memory_dream.py`). `run` refuses with exit 1 while the flag is `off`; otherwise it writes the request file `memory-dream.request` under the data home and exits; the gateway's next memory repair visit runs every open store once, under the host lock `memory-dream.lock` and only while no chat turn is running, skipping only the 24-hour, new-rows and once-a-day gates. `list` opens the store file read-only (`mode=ro`, never `init()`) and prints the approval list (`memory_dream:proposals`) and the newest run receipt; a cluster entry (`topic_cluster`, `skillify`) also prints its size, mean cosine, how it was checked, the script-or-skill suggestion for `skillify`, `needs owner approval:` with its L1 and L2 rows, and `keeps its NOT-clause, not changed:` with its clause-bearing rows; a missing file or table prints "No Dreaming proposals." Nothing is applied. See [memory-skills-hooks](memory-skills-hooks.md) |
| `kirocrew memory dream label [--store <name>] [--per-kind N] [--kind K] [--seed N] [--list \| --mark ID VERDICT ... \| --report] [--json]` | Owner labels for Dreaming proposals (`memory_dream_eval.py`). Reads the store file read-only and draws up to `--per-kind` (default 10) open proposals of each kind with no label yet, by seed; on a terminal it shows each proposal's rows and asks agree / disagree / skip / quit. `--list` prints the draw with ids, source rows and any merged sentence (terminal-sanitized in text mode), and asks nothing; `--mark` stores verdicts (`agree` or `disagree`) for open proposal ids, refusing an unknown id or verdict with exit 1 before writing; `--report` prints precision per kind. Labels (id, kind, verdict, time; never row text) go to `<data home>/usage/dream-labels/<store>.json`, mode 0600, at most 5,000, never into the store; writes hold an exclusive owner-only lock file beside it across the read, merge and atomic replace. A write reads the file strictly: only a missing file reads as empty, so a label file that cannot be read, does not parse or has no `labels` list is left untouched and the command exits 1 naming it, and rows this build does not understand (another verdict, a non-string kind) are kept as stored. A proposal's id hashes its kind, sorted keys, sorted changes and text when present, so a later run listing the same recommendation keeps the label while a different recommendation gets a new id |
| `kirocrew memory shadow report [--stage <name>] [--since YYYY-MM-DD\|<n>d] [--store <name>] [--json]` | Read-only scorecard of the memory stages (`memory_shadow_report.py`). The write stages (`lesson_tier_policy`, `pref_kind_routing`, `dream`) read only the `counts:*`, `rules_changed_at` and `rules_version` keys of the store's `memory_meta` families through a `mode=ro` connection (never `init()`), so no sample, id row or proposal text is read. Only `shadow` counters count; Dreaming keeps `propose`. A write stage's window opens on its first day with such counters, or later at its `rules_changed_at` (written only by `lesson_tier_policy`, with its first counter write under a new rules version; the other write stages record none). A non-midnight window start rounds up to the next UTC midnight for counter days, sums and session starts; `window_start` reports that effective start. Excluding the partial day conservatively undercounts readiness by at most one day. Per stage: the flag, policy version, window start, days with counters, session starts (`phase == "session_start"` receipt lines of that store since the window start), items seen, would-change count and rate, and `off`, `waiting` or `enough data` (14 days and 200 session starts). `lesson_tier_policy` also carries `quotes` (`{absent, fail, pass, backed, unmeasured, support: {bucket: n}, calls, call_failed, cut}` from its counters) once its recorded rules version is 2 or more; `quotes` is `null` otherwise and on every other stage. Measured quotes print as one `quotes lesson_tier_policy:` line under the table; an older tier-policy window keeps the upper-bound note because its counters predate quote measurement. `kind_routing`, `lesson_fold`, `rule_authority_order`, `relevance_rule`, `lesson_origin_gate`, `fact_origin_gate` and `member_lesson_dedup` have no shadow mode and are not listed. Preference kind routing seen is `facts` and changed is `state`. Dreaming prints one card per proposal kind, `dream:<kind>`: this build's `memory_dream.KINDS`, then any other kind its counters, `ids:` trace or open list name. Each card shares the runs' rows seen, but its window starts at the later of the shared start and the kind's first listing instant among its units; days count only counter dates on or after that UTC date, and sessions and outcome lines count only from that instant. A kind with no units keeps the shared window; changed is that kind's `proposed_<kind>` sum, and JSON `detail` holds only counters ending in `_<kind>` (plus `held_*` on `dream:retire_unused`, printed as one `held` line). Its units are the rows each proposal of the kind would change, from the `memory_dream:ids:<day>` trace and the open list's `changes` and `seen` (read with `json_each`; a merged sentence never leaves the database); its control is every live `lesson.` or `project.` row of the units' key families that no proposal or trace entry names, placed at the units' median time. `_dream_verdict` is `_verdict` plus: `wait` (`changes no row: labels only`) for `numbered_family`, and `wait` until each side has at least 300 items (rule of three at the 1% bar) before a `pass`; a would-be pass instead waits with `outcome receipts incomplete` when JSON `outcomes_incomplete` is true: the stage log counts more outcome lines on a UTC date on or after the kind's window start than the shards hold across all stores, or an outcome line of this store inside that window reaches the per-line id cap (fail verdicts remain fail). JSON `labels` is `{agree, disagree, precision}` from the owner's label file (`kirocrew memory dream label`), printed as one `labels` line per labelled kind. Outcome scorecard per stage (`miss`, `control`, `verdict`, `verdict_reason`): `read_trace` pulls only `key`, `path`, `sk`, `at`, `ts` and `trace` out of the `ids:*` and `control:*` rows with SQLite `json_each` (an entry's value never leaves the database), and the receipt shards add the `recall` / `learn_add` outcome lines. Only outcome lines whose `policy` is the current `memory_shadow_trace.TRACE_VERSION` (2) and control entries whose `trace` is that version count, and every card's window opens no earlier than the earlier of the stage's own start under that version (a write stage's `<prefix>trace_started_at`, stamped by `memory_shadow_trace.open_window` when it reopens its 14-day sample window once per version; a store-counted receipt stage's stage-log `started_at` once its entry carries `trace`) and that version's first outcome line (the stage log's `stages.recall` / `stages.learn_add` `started_at`, else the earliest such line read; JSON `trace_start`, text header `trace_start=`), rounded up to UTC midnight like any window start, so an older trace's counts are never merged in and samples taken before the first recall still count; with neither, a traced card scores nothing and waits (`no outcome trace of this version`). A dropped item (an id entry, keyed by key; tier: only `path == "consolidation"`) is missed when a later outcome line of the store names it as used: a `recall` line ranks its leading `lessons` keys as the lesson block and the rest as the fact block, each in the order the recall returned it, and names only the first `USED_RANK` (2) of each block; a `learn_add` line names every key. Rank is a proxy for use: every returned row reaches the model. An entry with no `at` sits at the end of its row's day, and a key the stage also drops leaves the control. `miss` and `control` are `{items, missed, rate}`; the verdict is `off`, `wait` (bar not met, no control sample, no outcome line in the window), `pass` (miss rate <= 1/100 and <= the control's, compared as exact fractions) or `fail`; text adds `miss` and `ctrl` columns as `missed/items`. JSON adds `bar.miss`, `bar.used_rank` and `outcomes` (current-version outcome line counts). `inject_lessons_per_turn` records on the receipts, not in the store: its policy, days, seen (`turns`, the turns it checked, first messages included) and changed (`lessons`, would-add keys) come from the receipts' `stage-log.json` (in the data home's injections folder): the stage's `shadow` day counters, which count lines by memory store (`stores.<store>.lines` / `would_add`) and keep counting past the sample caps and after the 14-day sample window closes, read for the named store only; its window opens on the first such day or, when a day was counted on a UTC date before the stage's stage-log `started_at` (restarted on a policy or trace version change), at that instant rounded up to UTC midnight, and its rate is the share of sampled lines of the store that would get a block. Its units are each sampled line's `would_add` keys, keyed by session tag; its control is `control_keys` over each `session_start` line's `lessons`, keyed the same way; both are scored only against outcome lines of the same session. Its verdict is reversed (`_add_verdict`): `wait` until the bar, a control sample, an outcome line and one would-add lesson exist, then `fail` (`no would-add lesson was needed`) when none was named, `fail` when its rate is below the control's, else `pass`. JSON adds `would_inject` (`turns`, `turns_with_block`, `chars`, `tiers`, `sources`, `legacy_user_explicit`), printed as one `would inject` line under the table. `lesson_topic_index` reads the same counters with the same window (seen = session starts with an index, changed = indexed rules); its units are each sampled `session_start` line's topic `members` tags, its control `control_keys` over that line's `lessons` mapped to the same tag, scored against same-session outcome keys mapped to tags, with `_add_verdict`. JSON adds `would_index` (`starts`, `topics`, `rules`, `chars`, `recalled`, `retaught`), printed as one `would index` line. A missing or unreadable source prints "no data"; `--stage` adds counts by day. Writes nothing |
| `kirocrew memory shown [--since YYYY-MM-DD\|<n>d] [--store <name>] [--limit N] [--json]` | Read-only report of which stored lessons the recorded prompts carried (`memory_lesson_exposure.py`). It counts, per group (standing rules a person taught, the other standing rules as inferred, findings), the lessons stored, the lessons a lesson block of some receipt under `usage/injections/` names and the lessons none names, then lists up to `--limit` (default 20) of the last under "In no recorded prompt", taught first and newest first. Each counted prompt line also carries how many standing rules and how many findings its block left out (`lessons_omitted`, `findings_omitted`: those over the block's size budget, or every finding when the block withheld the findings as unrelated to the request); one line after the table, `Left out of those prompts' lesson blocks`, says for each of the two how many of those lines left some out and the largest count in one, also under the `left_out` key of `--json`, and it is a count, not which lessons; a prompt line that names no lesson stays skipped with its counts. A `learn_add` outcome line is counted, for each lesson it names, as taught again (the `again` column and the `Taught again` list, most often first and also capped at `--limit`); with no `--since` the header's date is that of the earliest prompt or `learn_add` line that names a lesson, and a window that holds a re-teach of a stored lesson but no prompt line still prints the table and that list; a `memory_recall` outcome line names no block, so it is no prompt line and is counted only as `recalled Nx` on the row of a never-shown lesson it names and in the `recalled` key of `--json`: it names lessons the recall ranked, not the ones its reply held, and with no `--since` every retained recall line is counted, also one older than the header's date; the re-teach count counts similarity matches, neither a floor nor exact: a `learn_add` line names every stored lesson within the re-teach bar in any scope (`memory_shadow_trace.reteach_neighbours`), so one taught lesson can count for both a global and a repository copy, and it is written only while a memory stage observes, within a per-day budget, naming a bounded number of lessons. Prompt receipts come from dashboard turns only (a `learn_add` line is also written for a lesson saved with no chat turn), so a listed lesson is not proven unused, and no serving filter is applied, so a live row no prompt can serve is listed too. The store's file opens `mode=ro` (never `init()`), a line for another store or without a readable time is skipped, and `--json` prints the report mapping with every lesson's count. Writes nothing. |
| `kirocrew policy show/validate/explain/profile` | Inspect the effective enterprise security policy, load-check it and all profiles, explain one tool/scope decision for a surface (`--app SLUG` for an app's), or print a profile. `validate` and `profile` name why a profile did not load, and `show` and `profile` print each control in words (see [governance.md](governance.md#cli)). `explain` with a scope not in the catalog lists the known scopes on stderr and exits 1. `explain --json` prints the answer as one JSON object, and `explain --batch FILE` (`-` = stdin) answers one JSON Lines request per line in one boot, exiting 1 at the end if any line was unreadable or named an unknown scope; the fields are in [governance.md](governance.md#cli). `show`, `validate` and `explain` read the policy themselves, so in words (not with `--json` or `--batch`) they add that a gateway already running keeps its own until it is restarted or refreshes from a central source, and that some controls, such as `agent_backend`, change only at a restart, even after a refresh. `show` also summarizes the built-in denied-command catalog as grouped counts (`--ids` lists each category's rule ids), on every install regardless of whether an enterprise policy is active — the one place an agent can learn a class of work is hard-denied before planning around it. |
| `kirocrew policy source` | Show whether this host fetches its policy from a central source. See [governance.md](governance.md) and the [enterprise governance guide](../../guides/enterprise-mcp-governance.md) |
| `kirocrew policy fetch [--force]` | Fetch the central policy now and apply it if it is usable. `--force` ignores the cached validators and re-downloads the whole document. See [governance.md](governance.md) |
| `kirocrew pod up/down/ls/prune/status/token/url/scenarios/api/logs/exec/install/provision` | Isolated worktree test gateways. `pod prune` reclaims orphaned pod HOMEs in bulk (`--older-than`, default `3d`; `--all`; `--dry-run`; `--json`); see `src/kiro_crew/pod/README.md` → Mechanism. `pod up --provision` builds the venv and SPA dist first when needed (`pod provision --venv-only` builds only the venv); `--ttl` is the member token lifetime (default `2h`, also on `pod token`); `--crons` runs the pod's cron scheduler, off by default; `--memory` and `--cpu` (also on `pod restart`) set the pod's ceilings, default `4G` and `200%`, persisted per pod; `pod logs --lines` defaults to 50. Every read verb prints one JSON document with `--json`: `pod ls`, `pod status`, `pod prune`, `pod scenarios`, `pod url` (`{name, port, base_url}`) and `pod logs` (`{name, lines, log}`, the tail read whole on every backend rather than streamed), and `pod status --json` also names the pod's service unit (the systemd unit, launchd label, scheduled task or, for a detached pod, its run record's path) and isolated home (`pod/read_json.py`), so an app that drives the CLI reads no pod internals (App Kit seam level 31). From level 49 each `pod ls --json` row names its `unit` and `home` too, and `pod status --json` adds `pin` (`absent`, `unset`, `pinned` or `unreadable`) with `checkout`, the checkout the pod's env file pins, read fail-closed through a no-follow open of the env file's own name (a link there, wherever it points, a hardlink or any read error is `unreadable`, names no checkout and writes a `pod.status` denial row), and `build`, `{checkout, venv, venv_present, dist}` for the checkout `pod up` would boot, or `null` (app-kit-platform.md §40, "Pod CLI read JSON"). From level 56 `pod down --expect-checkout <path>` stops and reclaims the pod only when that pin names `<path>`, read under the pod's lock so the check and the stop are one step; any other pin, none, or one that cannot be read refuses, writes a `pod.down` denial row and stops nothing; `pod restart --expect-checkout <path>` makes the same compare under the same lock before it writes a ceiling or stops the pod (`ctx.pods.cli` passes it, level 107). From level 73 `pod status --json` adds `backend_present`, `false` only when the backend gate proves no pod can be started on the host (the pod's status is still read, so one already running reads `up`; a gate that could not answer still refuses), `pod ls --json --orphans` prints `{pods, orphans}`, the bare `pod ls --json` array unchanged as `pods` and one `{name, home, age, unused}` row per pod HOME left behind (`age` in seconds or `null`; `unused` true for the HOMEs `pod ls` lists and `pod prune` reclaims), and `pod up --checkout <path>` boots `<path>` resolved once to its real path, pinned under the pod's lock; a path that does not resolve to a directory, or a pod pinned to another checkout or whose pin cannot be read, refuses, writes a `pod.up` denial row for a pin refusal, and starts nothing. From level 76 `pod down --json` prints one `{name, outcome, pin, checkout, was_up, had_home, refused, error}` object and nothing else on stdout (the teardown's own diagnostics go to stderr), `outcome` one of `stopped`, `reclaimed`, `handed_over` (the stop finished but a new pod claimed the name mid-teardown, its state left untouched) or `failed` (a guard refused before anything was stopped, `refused` naming it, or the stop did not complete, which on Linux includes the failed stop of a name that was not running and left no home, the case the text form calls nothing to stop); the exit status is 0 only for `stopped` and `reclaimed`, 1 for `failed` and `handed_over` (the object on stdout, the `pod:` line on stderr) and for a refusal before the pod is judged (an invalid name, an unreachable backend; no object), and 2 for a usage error. `pod down --expect-checkout <path> --expect-missing` also refuses while anything, a link included, is at `<path>` (`pod/cli_down.py` `missing_refusal`, an `os.lstat` of the path as spelled and normalized, so a trailing separator cannot follow a link there; an error other than not-found refuses), judged under the same lock after the pin compare and before anything is stopped, with the same `pod.down` denial row; `--expect-missing` alone is a usage error. Each `pod ls --json` row adds `provisioned`, `{venv, dist}` (`provision.has_venv` and `has_dist`, the checks `pod up` makes) on the checkout the pod's env file pins, or `null` when the pin is not `pinned`, the checkout is not a directory or a probe raises, and `pod ls --json --usage` adds `usage`, `{memory_current, memory_max, cpu_usage_nsec, tasks_current, invocation_id}` from one `systemctl --user show` on Linux, or `null` on macOS, on Windows, for a detached pod, for a pod the query printed nothing for, and when the query fails; the bare form stays an array and `--orphans` keeps its `{pods, orphans}` document. The text forms of both verbs are unchanged. Four per-user, no-elevation backends: Linux `systemd --user`, macOS `launchd`, Windows Task Scheduler (`schtasks.exe`), and on a Linux host not booted with systemd a detached process the pod CLI starts and tracks by a run record, which enforces no memory, CPU or task ceiling and restarts nothing, so `pod status --json` there adds `"backend": "detached"`, `"not_enforced"` and `"process"` (`running`, `died` for a pod whose process went away without a `down`, `none` for one never started or stopped, `unknown`) and each `pod ls --json` row there carries `backend` and `not_enforced` too; `pod up` starts a `died` pod again, as `systemctl start` starts a failed unit. On a host with none of them every service-manager-touching verb refuses with a one-line message. `pod api` is additionally Linux + macOS only, because its authenticated request goes over an AF_UNIX socket with no TCP fallback and CPython on Windows has none. See `src/kiro_crew/pod/README.md` → Platform for the per-backend capability table and the two ceilings (memory/CPU, crash restart) that only systemd enforces. |
| `kirocrew pod scenarios [--json]` | List packaged seed scenarios in deterministic name order. Human output shortens each description to the last complete sentence that fits, cutting between words with an ellipsis when none does; `--json` emits an array of `{name, description}` rows with each fixture manifest's complete `description:` scalar; literal (`|`) blocks preserve newlines, while folded (`>`) blocks normalize to one paragraph. Extraction stays dependency-free without requiring PyYAML at runtime. An empty registry returns success with `[]` in JSON mode or an explicit human diagnostic. |
| `kirocrew pod api` | `api <wt> <METHOD> <path> [--data JSON] [--allow-write]` makes one authenticated request and prints `{name, method, path, status, ok, body}`; GET/HEAD are the default surface and other methods require `--allow-write`. It refuses caller-supplied `token` query parameters without echoing them, authenticates with the dashboard's query-token contract, caps response reads, and mints only after the pod PID record agrees with systemd MainPID (listener tools are optional corroboration). The authenticated request goes over the pod's private `dashboard-<port>.sock` in the pod's own home with no TCP fallback, so the minted token cannot reach a process that took the pod's port; an absent socket refuses through the envelope before minting. See `src/kiro_crew/pod/README.md`. |
| `kirocrew pod up --seed <scenario\|dir>` | Pre-populate the isolated home. A bare name is a packaged fixture and populates the whole home; a path contributes only its sanitized `config.json`. Unknown names are refused with the available list. Named fixtures copy directly into the final home through pinned source/destination directory descriptors; config/workspace setup uses the same held home, and the manifest lands last as the completion marker. Populated homes are never overwritten: a named-seed request against one refuses before start even when its marker matches; use plain `pod up` to restart it unchanged. Seeded config disables channel enablement and restores the sandbox floor. A per-instance systemd drop-in runs the checkout's own venv binary, post-health marker readback detects a seed that did not land, and `pod down` removes the drop-in with the home. Pod homes provide operational/state isolation, not protection from arbitrary same-UID host processes; Controller v1 invokes seeding from the host control plane and does not support nested pod control. |
| `kirocrew pod up --no-token` | Boot the pod without minting its member token: the `pod.token` audit row records `skipped` with `reason=no-token`, and `--json` reports an empty token. |
| `kirocrew pod up --no-embeddings` | Boot the pod without the embedding model. Records `EMBEDDINGS='0'` in the per-pod env file, which makes `boot` export `KIROCREW_SKIP_MODEL_DOWNLOAD=1` **into the pod's env only** — never the operator's shell, profile or real data home, which keep whatever model they already had. The pod downloads no GGUF and computes no vector; memory and knowledge search answer through the documented keyword fallback, so the instance stays usable rather than degraded. Exists for load-testing ingestion, which embeds per chunk: without the model, chunk count grows while embed compute does not, so a bundle that previously hit a 30-minute wall is drivable and any residual slowness is attributable elsewhere. The setting reaches `pod exec` through the same `pod_context` seam, so a command run against an embedding-light pod cannot start the download either; `build_pod_env` also drops any inherited `KIROCREW_EMBED_MODEL_PATH` / `KIROCREW_EMBED_MODEL_URL` alongside the switch, since the switch gates only the download and a custom model path would otherwise load and embed anyway. `boot` announces the mode in the journal from the env the pod actually runs with (an inherited `KIROCREW_SKIP_MODEL_DOWNLOAD=1` is announced as such), and the `pod.up` audit row keys `embeddings=off` on the merged env file plus that inherited switch, not on the flag alone. The switch is subsystem-wide, so the pod skips its speech-to-text (whisper) model download too. Read once at boot (recording it against a live pod applies on the next one, and `pod up` says so) and re-validated from the hand-editable env file, where an unrecognised value leaves embeddings ON — the pre-existing behavior. Because that file is hand-editable, a pod kept around for other work can be flipped persistently by editing its `EMBEDDINGS=` line and bringing it up again. Deliberately NOT an unreachable `KIROCREW_EMBED_MODEL_URL`: that spends the downloader's whole attempt budget on requests chosen to fail, and a non-`https://` value is ignored in favour of the real CDN, so a malformed sentinel downloads the model the option exists to avoid. |
| `kirocrew pod up --env KEY=VALUE` | Set an environment variable in one pod's gateway, to point it at a test double. Repeatable; only the keys in `pod/env_overrides.py` `ALLOWED_KEYS` are accepted, today `KIROCREW_BUNDLED_KAS_DIR` (a fake KAS engine root from `python -m kiro_crew.testing.fake_kas_engine DIR`, an absolute directory; `env_overrides.engine_root_refusal` then asks the pod checkout's own interpreter which engine its resolver picks with the pod's home and that root set, so a root with no complete engine for the checkout's pin, or one an engine in the package or the pod home shadows, is refused at `up` before anything changes, asked with the service's engine pins rather than the caller shell's, from the one source `env_overrides.service_engine_env` that `pod up`, `boot` and `pod exec` all use (a caller's `KIROCREW_KAS_VERSION` and engine root dropped; for `up` and `exec` the pins the service manager holds are read by `pod/manager_env.py` (`systemctl --user show-environment` then the plane, then the unit's `Environment=` and `UnsetEnvironment=` with drop-ins, or `launchctl getenv` under the plane; for `exec`, a loaded unit or the installed plist's `EnvironmentVariables` supplies the engine pins instead of the caller's plane, and `up` runs `daemon-reload` first when the unit needs it; not `EnvironmentFile=`, not Windows), then the host engine share applied, then the pod data home's `.env` pins where the service env holds none, as the gateway's credential load gives them; `pod exec` runs its command with that env, and `boot` probes with it but leaves the `.env` line for the gateway to load), and refused when the selected launcher is empty; a recorded root that no longer resolves stops `boot` and `pod exec` with a refusal naming how to clear it, and the line stays recorded) and two data files for test doubles, `KIROCREW_FAKE_ACP_SCRIPT` (the fake ACP backend's reply script) and `KIROCREW_DEV_FAKE_USAGE_FILE` (the fake usage answer, `usage_limit_dev_fakes.py`), each an absolute path to a file. Each key names a test seam, never a credential, so the `build_pod_env` scrub still holds for everything else. Recorded in the per-pod env file under the same name; every `pod up` rewrites all allowed keys, so an `up` without `--env` clears them, and `pod restart` keeps them. `boot` re-checks the hand-editable values, drops one that fails with a journal line, and applies the rest after the scrub, in `boot` and in `pod_context` (so `pod exec` sees them too). `KIROCREW_KIRO_BIN` is refused with that migration in its message, since no chat runs kiro-cli; a line of it left in a pod's env file is named by the boot and cleared by the next `pod up`. The `pod.up` audit row names the keys, not the values. The Dev Fleet `pod_up` tool's `env` field takes the same keys. |
| `kirocrew pod up --wait-secs <SECS>` | Readiness budget in seconds before `pod up` gives up (default 90 — a first boot does config migration, CLI staging and `.local_secret` minting on top of serving, so the default carries margin for a loaded host). Ready means serving **and** credentialled: a gateway publishes its internal-API credential only after its listener is bound, so an answering `/api/health` is not yet a usable pod, and `up` mints immediately after this wait — one budget covers both, so this flag still bounds the whole thing. Once a pod this command started is ready, `up` also waits, inside the same budget, for the mint's own ownership proof (`port_owner` answers `OWNER_POD`): that proof reads the gateway's pid record, which the gateway writes before its credential, best-effort; when that early write is skipped (the lock was busy or the write failed), `write_marker` may write it after READY, so it can still land after the credential. That holds under `--no-token` too, and for `pod restart`, because the agent pod surface runs both and mints as soon as they exit. The proof wait only delays a ready pod: one whose ownership is still unproven when the budget is spent comes up as before, and the mint says why. A pod that was just started must publish a credential that is not the one found on disk beforehand, because a crashed pod's home keeps its predecessor's secret (nothing clears it) and that stale value would otherwise satisfy the wait on its first poll; an already-active pod is not a new generation, so its current credential is accepted as is. Resolution is flag > `KIROCREW_POD_HEALTH_SECS` env var > default; a malformed env value warns on stderr and falls back to the default rather than making `pod up` unbootable, and values are clamped to the 5..3600 range so a misconfigured tiny budget cannot fail every boot instantly and an absurd one cannot wedge `pod up` for hours. Exhaustion is attributed from the LAST observation, not from anything seen once, and the credential verdict additionally requires the serving state to have survived a contiguous poll interval so a gateway that bound in the final second is not blamed for a write it never had time to attempt: still serving with no credential reports that the gateway published none and names BOTH remedies — the journal for a write error, `--wait-secs` / the env var for a publish that merely landed late; alive but not yet answering says `gateway still starting after Ns` and names both raise paths — and a gateway that WAS serving on the final poll but for less than that contiguous interval reports the same slow boot, carried as its own verdict rather than as a bare status, since a bare 0 also means "nothing ever answered" and would be resolved from the unit, whose cumulative restart count is non-zero for every pod that ever auto-restarted; and the `never became healthy` verdict stays reserved for a gateway that actually died. A failed readiness wait has three outcomes, keyed on whether this invocation's own `start_pod` succeeded and whether the home held state beforehand: started here on a fresh home, the pod is torn down (`stop_pod`, which deletes the isolated home); started here on a populated home, it is halted — the service stops and the home is KEPT, because `pod down`'s cleanup would delete state nothing restores; not started here, it is left alone. Deliberately not keyed on a liveness probe — `is-active` is false for a unit in `activating` or restart backoff, so a pre-existing crash-looping pod would read as one this command created — and such a pod is reported and left for `pod down` to retire deliberately. Every verdict says so, not just the credential one: the teardown is verdict-independent, so announcing it on one exit would leave the operator of a foreign-port, crashed or slow-booting pod believing `up` had cleaned up after itself. The notice says which of the three happened — torn down, stopped with its home kept, or NOT stopped — and never that a spared pod is running, because a spared pod whose unit has genuinely failed is not. Both teardown calls have their return code inspected, because the notice is the only evidence for what they did: a stop or a keep-the-home halt that failed leaves the gateway possibly still holding the port, and an operator told it was handled would rerun against a port they believe is free. |
| `kirocrew knowledge dedup [--apply]` | Collapse cross-source duplicate knowledge documents. Without `--apply` it is a dry run that lists the collapses and writes nothing: it opens the database with SQLite `mode=ro` (`KnowledgeStore.open_read_only`), so the constructor's schema migration and orphan sweep do not run, and a library behind the schema is reported (SEL `schema_behind`), not migrated. `--apply` takes the ordinary migrating open and performs the deletes. Exit status is the headless contract: 0 on a completed dry run or apply (including "no duplicates"), 1 when the library is not configured, its schema is behind this build, or SQLite reports the file damaged (each prints an error; a damaged file is named with the steps to set it aside, and nothing moves it), and 2 for an unknown sub-action — so a script reading an error line is not handed a 0. |
| `kirocrew knowledge stats [--json]` | Count the knowledge library: sources, documents and items in total and per source. Read-only: it opens the database with SQLite `mode=ro` (`KnowledgeStore.open_read_only`), so it never runs the constructor's schema migration or orphan sweep, and a library behind the schema is reported, not migrated. There is deliberately no flush/rebuild/repair verb beside it. Exit status: 0 on a successful count, 1 when the library is not configured, its schema is behind this build, or SQLite reports the file damaged (the error path prints `not_configured` / `schema_behind` / `damaged`, so a `kirocrew knowledge stats && …` chain stops instead of acting on empty output; a damaged file is named with the steps to set it aside; the verb moves nothing). Any other SQLite error is raised. Its LLM-facing twin is `knowledge_list_sources`, which renders the same `aggregate_stats()` call (see [knowledge](knowledge.md) §6 and [mcp](../../architecture/mcp.md) § The MCP-first rule) |
| `kirocrew desktop metrics/tunnel` | Desktop-app helpers. `metrics` prints the app's recorded per-process CPU and memory metrics (`--json`, `--top`, and `--path` to read a specific artifact; a leading `~` in it is expanded, and an unreadable path or unknown `~user` is reported as not found, a file that is not valid JSON, including one nested past the parser's limit, exits 5 with one line, and a metric value that is not a finite number a float can hold, such as an integer past float range, prints as `-`). `tunnel --host --local-port --remote-port` keeps the app's SSH forward to a remote crew alive in client-only mode; the app spawns it, it exits 2 on a refused host or ports and 0 on SIGTERM, SIGINT or stdin EOF. Stdin also carries `forward <port>` and `drop <port>` lines, which hold or release a forward of that Remote Crew pane port with the same number on both ends, reported as `tunnel: pane <port> connected`, `down` or `refused` ([instances](instances.md) §4). |
| `kirocrew cron pause/resume/trigger <id>` | Pause, resume or immediately run one job. `pause` and `resume` exit 1 with `Job not found` for an unknown id; `trigger` exits 1 when the request to the running gateway fails or is refused. |
| `kirocrew cron history <id> \| --all [-n N] [--status S] [--run RUN] [--json]` | Read-only view of a job's past runs, or every job's with `--all` (`cli_cron_history.py`). It reads `CronService.get_history()` through the three public `CronHistoryStore` readers the dashboard routes use (`get_job_history`, `get_all_history`, `get_run_detail`) and redacts `job_name`, `summary`, `error` and `trace` as those routes do, so it shows nothing the Schedule page hides. One line per run, newest first: start time, status, duration, `run=<id>` and the first line of the error, else the summary; every untrusted text passes `safe_terminal_line`. `--status` (`success`, `failure`, `timeout`, `cancelled`, `held` for a run that waits for the usage limit, `skipped` for one that did not start, `stopped` for one the person stopped, or `error` for every run that went wrong) filters before `-n` (default 20) is applied, so `total` in `--json` (`{"runs": [...], "total": N}`) counts the filtered runs. `--run RUN` prints that run's full record, trace included. Exit 0, including when no run is recorded; 1 when the store is not readable from this process (the store is disabled, a denial disabled it during the read, or the read came back empty in a process with agent-confinement evidence (`cron_history._sandbox_confined`): the sandbox masks `cron-history`, on Linux with an empty writable directory the store accepts, so "no runs" there would be false; a confined process that does see runs prints them), when the read fails with any other `OSError` (`EIO`, `EMFILE`, ...: the store stays enabled, so `CronHistoryStore.last_error`, which `_degrade` sets, is what tells it from an empty history), for an unknown `--run`, a job id that resolves outside the store, or `--run` with `--all`; 2 for an argparse error. |
| `kirocrew cron adopt <id> --session-of SESSION \| --release` | Give a job an owning chat session (a dashboard slot name or a full session key), so that session can manage it and receives its results; `--release` clears the owner, back to CLI/dashboard-only management |
| `kirocrew cron preview <script> [-m MSG] [-e K=V]` | Run a script cron locally with real MCP tools; notifications are printed instead of delivered, and the session calls and `crew_log_append()` are printed, redacted, instead of made and return stand-ins of production's shape. The preview context keeps every public `ScriptContext` method with production's parameter names, kinds and defaults, pinned by `test/test_cron_preview_cmd.py` |
| `kirocrew resource-subs list/remove <id>` | The operator's view of MCP resource subscriptions ([rfc-mcp-resource-subscriptions](../../request-for-change/rfc-mcp-resource-subscriptions.md) §4.9.3), in `cli_resource_subs.py` and dispatched through a function-local import. `list` reads the store under the data home, which every change is written to before it is published, so it works with no gateway running. `remove` asks the running gateway's operator route first, so the holder lets go of the URI; it edits the store directly only after a refused connection or an explicit `running: false`, then sends the request once more, holding no store lock, so a service that started and loaded the subscription before the edit lets it go too. A service still starting is asked again within the command's 30 s bound, and a second answer that cannot confirm no service holds the subscription exits non-zero. A starting service refuses with retry guidance. A running service whose removal does not commit returns `gateway_unavailable` with retry guidance, and the CLI exits non-zero without claiming removal. So does a removal that cannot start within 20 s because another subscription change holds one of the service's locks: it is refused rather than queued past the CLI's 30 s timeout, with nothing in memory, on disk or on the holder changed. A timeout, HTTP failure, unreadable reply or a peer the [owner-verified send](#owner-verified-secret-sends) cannot prove also exits non-zero without editing the store. The operator route acts across sessions, so the secret and a missing `X-Session-Key` are not enough: the gateway also verifies the process on the other end of the connection as the host owner from the kernel's peer identity (`member_memory_auth.local_owner_bootstrap_provenance`, the check `/api/token/local` mints on; this route also refuses an app backend, which the mint admits). Run from an agent's shell or a sandbox, it answers 403 `operator_unverified`, and the CLI prints that code and exits 1 without editing the store. A running service whose start could not read the store refuses with `store_unavailable`, and the CLI exits 1 without editing the store. Exits 1 for an unknown id. |
| `kirocrew workspace list/delete <name>` | `list` prints each workspace's name and directory, the default one marked `*`. `delete` removes only the `workspaces` entry from `config.json`, never its directory, and refuses (exit 1, SEL `denied`) a name that does not exist, the default workspace, or one an agent still binds; the default and agent checks run again inside the config lock. `update` and `delete` write `config.json` only; when `config.local.json` still decides the result (it sets the entry's `dir` or replaces the entry with a non-object, or for `delete` declares the name, or its `workspaces` is not an object), they print one `Warning:` line on stderr after the success line and keep exit 0, as `config set` does for a key the overlay shadows. A `config.json` that does not parse inside the lock is refused as one `Error:` line, exit 1, with nothing written; this holds for every writer that shares the locked write (`workspace create`, `update`, `delete` and `agent delete`). |
| `kirocrew workspace create/update --dir <name>` | `--dir` is a directory NAME that must resolve to a **strict descendant of the data home** (`~` is expanded first); anything landing outside — and the home **root itself**, in any spelling — is refused with a SEL `denied` audit event. Containment, not an absolute-path ban: an absolute path *under* the home resolves where the relative form would and is accepted. The strict-descendant test is what closes the root case for tilde paths, since the per-call-site root-equality checks compare un-expanded `config_dir() / ws_dir`. A symlink or junction at the final directory name is refused (CLI exit 1; dashboard 409 `workspace_dir_not_a_directory`), while linked parent directories are followed. Deliberately stricter than the dashboard's `POST /api/workspaces`, which accepts an absolute `dir` anywhere, screened by `is_sensitive_path`. A bare `kirocrew workspace` or an unknown sub-action prints its usage line to stderr and exits 2. |
| Workspace directory materialization | The declared directory is materialized before its configuration entry is committed. **Create** does this with one atomic `mkdir` immediately before the config write, in the same locked section, made relative to the **pinned** parent (`pinned_fs` discipline: each parent component is opened `O_NOFOLLOW` from the path as validation resolved it, so a component swapped for a link between validation and the mkdir is refused rather than followed; where the platform cannot pin, Windows, the create is by name). An existing **directory** is adopted (pointing a new workspace at a folder the owner already keeps is supported, and is the normal case for an absolute `dir`); a path that exists and is **not** a directory is refused, as is a missing **parent**, rather than fabricating a tree. The by-name create also checks that a directory is there once its `mkdir` returns, because a device name (Windows `NUL`) takes the `mkdir` without making one; that is refused the same way (`workspace_dir_not_a_directory`). The created directory is **not** rolled back when the config write fails: it is reachable only through the entry written in that same section, so a failure leaves an empty directory nothing references, and deleting it would race a concurrent create that has adopted and registered the same path. The same rule holds for a `--copy-from` create whose config write fails after the copied tree was installed: the tree is left in place and its path is reported (CLI stderr note; handler warning log), because a concurrent create can already have adopted and registered it and deleting it would leave that workspace declared with no directory. A `--copy-from` staging copy that was never installed (the copy failed, the in-lock check or the publish was refused, or the config write failed before the install) is removed with `platform_compat.rmtree_force`, since it keeps the source's `.git`; when a file another program holds open keeps it, the CLI prints `Note: could not remove the partial copy at '<path>'; delete it by hand.` to stderr and the handler logs a warning naming the folder. The copy itself (`workspace_copy.copy_workspace_tree`, shared by the CLI and the handler) never walks a Windows directory junction inside the source: it is left out and named, because a junction keeps an absolute target into the source (CLI stderr `Warning: left '<path>' out of the copy (a directory junction)`; handler warning log); one the sensitive filter already drops stays dropped without a line, as every sensitive entry is. Symbolic links are recreated as the walk reaches their folder, before that folder gets its own mode and flags, with the type the source link has, so a directory link stays one whatever the sort order, and with the times, extended attributes, mode and flags of the source link, under `shutil.copystat`'s error rules; one the account cannot create (WinError 1314) is left out and named the same way while the rest of the tree copies. Past the first 200 entries left out, one more line counts the rest (`Warning: left N more entries out of the copy (junctions or links not named)`). **Update** does the opposite half: it REFUSES a `dir` that is missing or is not a directory (`workspace_dir_unusable`; CLI exit 1) instead of creating one, because it names a destination the owner already chose and its transaction carries no rollback. Consequence: "rebind first, create the folder after" is not a valid sequence — create makes its own directory, update binds one that exists. Residual gap: writers that reach the `workspaces` section without going through these two commands (`config edit`, keyed `config set workspaces.<name>.dir`, a backup restore) can still commit an entry naming a missing directory; `config set --file` refuses a new or changed one (`ConfigWriteRefused`, exit 1). |
| `kirocrew computer doctor [--json]` | Report computer-use availability: platform support, the keystone primary-enable state, a `Chat backend:` line when the configured chat backend will not load the tools, the **advisory** macOS Accessibility / Screen Recording probe with the app macOS holds responsible for the grants, and on Linux with no desktop session the private desktop's setting and missing programs. See [Computer Use Commands](#computer-use-commands). |
| `kirocrew computer apps` | List on-screen applications the accessibility layer can address (human-facing twin of the `computer_list_apps` MCP tool). Gated by the same chokepoint as `call` — refused while the feature is off or the session is unattended. |
| `kirocrew computer call <tool> [k=v ...]` | Run ONE computer-use tool through the same gated chokepoint the agent uses, and print its reply (debug / reproduction) |
| `kirocrew computer call --calls '[…]'` | Run a JSON array of tool calls in a SINGLE process, so `element_index` values from an earlier `computer_get_state` are still resolvable |
| `kirocrew computer call --calls-file <path>` | The same batch read from a UTF-8 file (`-` reads standard input); the form to use on Windows, whose shells do not pass the `--calls` JSON quoting through |
| `kirocrew mcp-cron` | MCP server for cron tools (spawned by kiro-cli) |
| `kirocrew mcp-core` | MCP server for spawn, learn, task tools (spawned by kiro-cli) |
| `kirocrew mcp-computer` | MCP server for computer-use tools (spawned by kiro-cli; hidden — registered with no `help`, so it is in neither listing). A **thin shim** — it forwards to the gateway over loopback and does no accessibility work itself. |
| `kirocrew --version` | Print version. Every entry (both fast paths and argparse) prints `kiro_crew.version_line()`: `kirocrew <version>`, followed by `(source checkout, not a release build)` when the package resolves inside `<repo>/src/kiro_crew` (a `setup.cfg` two levels up) and carries no `BUILD_VERSION` stamp. There the number is the tree's own literal, which no release lane rewrote, so the note travels with it into a pasted bug report. |

## Memory Store Refusals

A `kirocrew memory` verb that refuses a store writes one line to stderr and
exits 1, so a script chaining it with `&&` cannot read the refusal as a
success. This covers the store admission that `export`, `import` and `carve`
share (an undeclared or malformed store, a path that is not the store's own
file, a named store whose database is missing on a read), and the two `carve`
refusals: a store that cannot record facets, and an unknown `--kind`. Nothing
is read or written on any of these paths.

## Token Command Output Streams

`kirocrew token` has a **machine-readable stdout contract**: stdout carries only
the dashboard URL(s), and every failure reason (invalid TTL, gateway not running,
gateway not verified on this port, gateway unreachable, gateway refused, empty
token) goes to **stderr**. "Gateway not verified on this port" means the listener
on the resolved port could not be proven to be this install's gateway, so the
token-minting secret is withheld — distinct from "gateway not running", which
means no listener was reachable at all.

On success, after the URL lines, stderr carries one more line naming the Kiro
Crew the URL is for by the first 8 characters of its gateway id: `This sign-in URL
is for the Kiro Crew with id <id>.` (`_print_gateway_id_line`). The sign-in
banner names the gateway serving the page the same way when it refuses a pasted
URL it cannot verify ([dashboard-token-auth](dashboard-token-auth.md)), so the
two can be compared. The id comes from a cookieless `GET /api/health` to the
minting gateway's loopback port with a 2 s budget (not the 20 s mint budget), and
is printed only when the reply carries a `gateway_id` of exactly 32 lowercase hex
characters; no reply, an error, a timeout, an older gateway without the field or
a malformed value prints no line and changes nothing else. The read is
display-only: it is not the peer-verified channel the mint uses, and the CLI never
mints an id. stdout is unchanged, and `kirocrew token --bearer` prints no such
line.

A gateway that ANSWERS with an HTTP error is reported as a refusal carrying the
gateway's own reason (`Gateway refused the token request (HTTP 403): <error
body>`), never as `Could not reach gateway`: the 403 `/api/token/local` returns
when it cannot prove the caller's host provenance (a sandboxed caller, an
unresolvable peer pid, a different namespace on Linux — see
[security](security.md)) names its remedy in the body, and reporting it as a
network failure sent the operator to the wrong fix.

`/api/token/local` refuses at three gates and names the one that refused in a
`code` beside the `error`. When the code is one the CLI knows, a second stderr
line names it and the remedy for that gate (`_TOKEN_REFUSAL_REMEDIES`):
`loopback_only` -> run on the gateway host as the user that runs the gateway,
where the gateway can confirm that user on its socket; `invalid_secret` -> the
secret read is stale, so re-run, and if refused again a second gateway shares
the data home: stop it or restart this one; `member_owner_token_refused` -> run
inside the gateway's own host or container (for example `docker exec`), not from
an agent's shell or a sandbox. The gateway's own text for that last gate gives
the same remedy rather than pointing back to the command that was refused, so a remote mint, which keeps
only the first 300 characters of stderr, still carries that remedy on the first line;
the other two remedies are short enough that both lines fit in it.
An unknown, missing or non-string `code` adds no line: the CLI does not guess
which gate refused.

A gateway that takes the request but does not answer within the 20 s budget
(`_TOKEN_REQUEST_TIMEOUT`) is reported as busy (`Gateway on port N is up but did
not answer within 20 s (busy)`), also never as `Could not reach gateway`. A read
timeout and a `URLError` wrapping a timeout both count as busy; a refused
connection stays `Could not reach gateway`, followed by a second line naming the
remedy (`kirocrew gateway` for this login, `kirocrew service install` for a
gateway that survives logout) — nothing is listening, and on a host an installer
provisioned without starting a gateway this line, carried back by a remote mint,
is the first thing the operator sees. Only the refused class carries it: a
gateway that answered 403 or is busy is running. A loop thread starved of the GIL
answers in 12-14 s while healthy, and calling that unreachable sends the
operator to restart a gateway that works.
The pod token mint (`kirocrew pod up`, `pod token`, `pod api`) gives a pod's
gateway the same 20 s to answer, on both of its transports.

The same busy-vs-unreachable split applies to the other CLI calls that reach the
local gateway (`TimeoutError` is an `OSError`, so a timeout must be told apart
from a refused connection or a slow live gateway reads as down). `kirocrew spawn
list`/`spawn run`, `kirocrew logout`, `kirocrew update` approve, `kirocrew cron trigger` and `kirocrew status` classify a
timeout through the one public `loopback_http.deadline_expired` seam (beside
`loopback_urlopen`): a read timeout or a `URLError` wrapping a connect timeout
reports the gateway as up but busy, and only a refused connection keeps the
not-running remedy. `kirocrew resume` takes the seam in its `/api/ready` wait: a
probe that timed out keeps waiting like a not-ready answer, and only a refused
connection fails at once. `kirocrew artifact` and `spawn run`'s result poll take the
same seam for their busy line only. `kirocrew artifact` also reports a refused
connection as `gateway not running (cannot reach dashboard on port N)`, as
`spawn list` does; any other failure keeps its own text (the raw error, or
`lost connection to gateway`). The two `kirocrew doctor` gateway
reads — the Connectivity gateway row and the adaptive-controller row — use a
short 2 s timeout, which on
native Windows coincides with the SYN-retry delay before a closed loopback port
reports a refusal; so they count only a bare read `TimeoutError` (the connection
was accepted and the gateway then stalled) as busy and report a connect-phase
timeout as not running, rather than reading a stopped gateway as busy. A call
whose request is not idempotent does not advise a blind retry: `spawn run`,
`cron trigger` and an `artifact` save, update or delete carry a request the
gateway may act on after the client times out (spawn points at `kirocrew spawn
list`, artifact at `kirocrew artifact list`), and `update` approve carries a
single-use nonce the gateway may already have consumed, so its busy line points
at the dashboard rather than inviting a re-run.

A gateway that answers with an error status is running, and its JSON body says
why. `kirocrew logout` and `kirocrew cron trigger` read that reason through
`loopback_http.http_error_reason`: at most 4096 bytes of the body, its `error`
string (or its `code` string when `error` is missing or blank), with control
characters dropped and a 200-character cap. The line becomes `HTTP <code>:
<reason>`, for example `❌ Failed to revoke sessions: HTTP 500: could not persist
session revocation; logout not completed`, so a revocation the gateway could not
persist is not mistaken for a refused secret. An HTML, empty or non-JSON body
keeps the bare `HTTP <code>`.

The contract exists because stdout is parsed, not just read by a human. The
remote-mint path (`kiro_crew.instances.token_mint.mint_remote_token`) runs
`kirocrew token` on a remote host over SSH and regex-extracts the JWT from its
stdout. Error prose on stdout would both break the Unix convention and hide the
reason from a caller that captures stderr.

**Legacy remote handling.** Older remotes predate this split and still print
their failure reasons to stdout, which made a stderr-only error message degrade
to a bare `<no stderr>`. `mint_remote_token` therefore also carries a bounded,
redacted **stdout tail** in `TokenMintError` — appended only when stdout was
non-empty, so a current remote keeps the single-stream message shape. Because
stdout is the one stream that legitimately carries a token, the tail is
token-scrubbed (URL-borne and bare forms) before the generic credential and
exfiltration redactors run.

## Setup Command

`kirocrew setup` performs:

1. Prints a `Prerequisites` notice for `node` or `kiro-cli` missing from PATH
   (`_ensure_prerequisites`: no install, never blocks). On the KAS bundle route a
   missing `node` reads `not needed`, naming the installed bundle's own Node, as
   doctor's node row does; elsewhere it is the install-Node advice
2. Saves `KIROCREW_PROJECT_DIR` to `~/.kiro/crew/project_dir`
3. Asks for the workspace folder and saves it to `~/.kiro/crew/workspace_dir`
   (skipped with `--agent-only`). A refused typed answer (a relative path, a
   folder that cannot be created) is asked again at a terminal; off one, the
   folder shown is kept and named. Enter on a folder shown that cannot be
   created prints the platform-default line. This folder holds per-session work
   directories and task output (`workspace_root()`); it does not move where
   dashboard chats start, so the step also names that folder by the rule slot
   creation applies (`cli_setup_chat_folder.py`): a folder of its own under
   `dashboard.session_folder_root` when that is set, then
   `dashboard.default_project` when
   `chat_default_project.usable_default_project()` accepts it, else the
   default workspace's `workspaces.<name>.dir` as `default_project_dir()`
   answers it; the base workspace folder not created yet (a fresh data home;
   the gateway creates it) is named by its path, and no project for any other
   folder that is missing or refused; with the setting that changes it and the
   session-folder project that overrides it. A config this cannot load prints
   that it could not, and setup goes on
4. Installs agent config to `~/.kiro/agents/kirocrew.json`
5. Prompts for Slack credentials and the slash-command name only when `--slack`
   is passed; the default wizard configures no messaging channels and prints a
   pointer to connect them later
6. Prints the localhost address the dashboard opens at while Kiro Crew runs, that
   `kirocrew gateway` starts it and prints a sign-in link, and the optional
   `kirocrew.localhost` alias. It does not check whether a gateway is running

The saved project dir enables running `kirocrew` from any directory.

### A closed stdin names what setup did not finish

The wizard's prompts read stdin through `cli_setup._input_or_skip`, which raises
`_SetupAborted` on EOF (Ctrl+D, `< /dev/null`) or on a stdin the locale cannot
decode, rather than taking an empty answer and failing at the next prompt. The
workspace, sandbox, slash-command, WhatsApp, timezone, dashboard URL and macOS
desktop-app prompts all go through it; the AWS launch offer takes its default on
EOF instead, and the `--slack` token prompts still read `input()` directly.

On a Windows console Ctrl+D then Enter is not EOF: `input()` returns U+0004,
which `strip()` keeps. The dashboard URL prompt refuses an answer holding a
control character (below U+0020, or U+007F), prints that it was not saved, and
then keeps the current URL or skips, as for a blank answer.

`_setup_impl` records the run's planned steps in order, in a
`cli_setup_progress.SetupProgress`, and marks each one as it starts. On
`_SetupAborted`, `_setup` prints the reason, `Not finished:` with the running
step and every step after it, and the `kirocrew setup` command to run again,
carrying the `--agent-only`, `--clean`, `--slack` and `--whatsapp` flags this run
was given, then exits with code 1, so a script running `kirocrew setup < /dev/null`
sees that setup did not finish.

### Slack credentials are checked before they are stored

`kirocrew setup --slack` asks Slack about each value as it is pasted, so a typo,
a revoked token, or a channel ID pasted where the member ID belongs is reported
at the prompt instead of surfacing later as a "Slack disabled" line in the
gateway log. The app-level token is checked with `apps.connections.open` (the
call the gateway itself makes at startup) and the bot token with `auth.test`,
which also names the workspace — the same two calls, and the same rules, as the
dashboard's Slack credential save. The member ID is format-checked against
`validation.USER_ID_RE` first (so `C…`/`B…` is refused with no network, and
Enterprise Grid's `W…` is admitted) and then confirmed with `users.info`; only
`user_not_found` / `users_not_found` (`cli_setup._SLACK_OWNER_REJECTIONS`) indict
the ID, because any other Slack error (a missing `users:read` scope, a rate
limit) indicts the check.

Three verdicts, and only one of them refuses a value:

- **Accepted** — saved, with the workspace or member name printed.
- **Rejected by Slack** — reported with Slack's own error code and re-asked, up
  to three times; if all three are refused the step writes **nothing**, so a
  working credential already in `.env` is never replaced by a broken one.
- **Unverifiable** (Slack unreachable, transport error) — a warning, and the
  value is saved as typed. Being offline never costs the operator the
  credentials they just typed.

The check runs only when stdin and stdout are both a terminal. Off one, nobody
can see a verdict and re-asking would consume the next line of a piped answer
file and misassign every remaining answer, so an automated run (`kirocrew
update` re-runs setup with its output captured and stdin on `/dev/null`) behaves
exactly as it did before the check existed. After a successful write the step
PRINTS `Restart the gateway to pick them up: kirocrew restart`, since Slack
credentials are read once at startup and tokens written here stay inert until a
running gateway restarts. It deliberately does not offer to perform the restart:
doing so would drop every in-flight session, and probing whether a gateway is up
in order to decide costs a service-manager query and a port probe that can each
fail in ways the wizard then has to degrade around — all to save one command the
line already names.

The step reads each name it writes as one `os.environ` entry
(`cli_setup._fold_env_spellings`, matched with `_env_name_key` in
`config/loader_credentials.py`): every spelling folds into the canonical name,
carrying the value in force, so the prompt shows that value and the save
replaces it. On Windows `os.environ` is case-insensitive and boot keeps the
first non-empty spelling in file order, so an older `slack_bot_token` line would
otherwise stay ahead of the new `SLACK_BOT_TOKEN` and keep the old token in
force. On POSIX the spellings are separate variables and are left alone.

### First-run Kiro CLI prerequisite onboarding

KiroCrew exposes the same two-step readiness contract on every supported
platform: an executable candidate must answer `kiro-cli --version`, then
`kiro-cli whoami` must confirm authentication. Candidate discovery includes
supported fixed locations in addition to inherited `PATH`; unusable candidates
are reported for repair. Setup probes the same first executable candidate ACP
will launch, so a stale earlier candidate cannot produce a false-ready result
from a different later installation.

- Missing CLI: the setup page offers an explicit install action on macOS,
  Linux, and Windows. macOS/Linux download the fixed
  `https://cli.kiro.dev/install`; Windows downloads the fixed
  `https://cli.kiro.dev/install.ps1`. Every redirect and the final response
  must remain on the exact `cli.kiro.dev:443` endpoint and expected path, with
  no userinfo, query, or fragment. Redirect destinations are resolved and
  validated before any request is sent, and the chain is limited to three
  redirects. Responses are size-bounded and must match a release-pinned
  SHA-256 digest plus the platform-specific official installer marker. A
  changed upstream script therefore fails closed until a KiroCrew release
  updates the pin; the manual official guide remains available. The exact
  validated bytes stay in memory and run through the fixed system interpreter's
  standard input. The installer receives a system-only `PATH` plus explicit
  HTTP(S) proxy variables, never user-writable executable directories or
  ambient application credentials. The official installer additionally
  verifies its downloaded package manifest and artifact checksum.
- Unusable CLI candidates: the same page identifies that Kiro CLI needs repair
  instead of treating a spawn failure as a signed-out session. If the upstream
  POSIX installer would require an interactive `/dev/tty` replacement prompt
  (an existing macOS app bundle or Linux `~/.local/bin/kiro-cli`), automatic
  repair is disabled and the user is directed to the official guide.
  A candidate that already runs is directly usable for sign-in regardless of
  install source; the post-installer attestation file is now write-only
  bookkeeping and does not gate credential access.
- Installed but signed out: the setup page names the commands the USER runs and
  runs nothing itself — `kiro-cli login` for a personal account (Builder ID,
  Google, or GitHub), or `kiro-cli login --use-device-flow --license pro` for
  organization SSO, which prompts for the organization's start URL and region.
  Both are backend code constants rendered verbatim in a `<code>`, never catalog
  values, because a translated command cannot be typed. Both tiers are named
  because the browser portal the bare command opens presents a free Builder ID
  as a peer of organization SSO; Kiro Crew does not detect which tier applies,
  so the gate describes the choice and the user makes it. Sign-in completion is
  observed only through the read-only `kiro-cli whoami` probe.
- Browser dashboard: the authenticated SPA gate operates on the **gateway
  host**, not the browser host. This covers native Windows source installs,
  Linux gateways, and browsers connected to another machine.
- Desktop shell: the shell starts or reuses the gateway first, then displays the
  same gateway-served setup gate as a browser. Remote gateways are therefore
  checked on the remote host rather than the desktop host.
- Offline test harness: the explicit `gateway --test-mode` bundle injects a
  ready prerequisite state so deterministic fake-ACP smoke and Playwright
  suites do not depend on a developer machine's Kiro installation, identity, or
  Linux sandbox capabilities. Ordinary gateway invocations always use the real
  probe/install/login service.

The setup client cannot supply a command, URL, argument, or output path. The web
API exposes only fixed install/login mutations to the configured owner (or the
signed `local-app` / `local-startup` identities before an owner exists).
Authenticated non-owner dashboard users receive only a redacted readiness bit:
they enter the dashboard once ready but cannot see host state/output or operate
setup. App tokens remain denied. Electron has no separate installer/login IPC
or subprocess implementation. Filesystem discovery runs off the event loop.
Version probes use a minimal noninteractive environment with no proxy
credentials or desktop-session IPC. They use the strict OS sandbox and
additionally hide the configured data home, `~/.kiro/crew`, `~/.kirocrew`, and
every known Kiro identity store. Any candidate that runs `--version` is eligible
for `whoami` and device login — trust is "it runs, and it has a valid login",
not install source, owner, or fixed path (KiroCrew is not the authority on where
Kiro CLI is installed, and its self-updater rewrites its own bytes as the user).
Auth calls execute the user's installed binary IN PLACE, never a private copy of
its bytes — a multi-call Kiro CLI resolves its sibling subcommand executable
relative to its own path, so a copy strands it (see security.md).
Sign-in itself is delegated to Kiro CLI: `login --use-device-flow` runs in the
standard sandbox against the user's real home, with only the Kiro Crew data
homes hidden, and the CLI writes its own credential store exactly as it does
from a terminal. KiroCrew stages nothing and publishes nothing, so no staged
state has to be reconciled after a failure, timeout, or cancellation. The
credential-minimal temporary home populated only with Kiro identity JSON and
SQLite files survives as an opt-in read-only mode — one that also hides
unrelated AWS, SSH, GitHub, and Kubernetes state — and its temporary directory
is removed on every exit path. Any allowlisted live identity artifact that is a
symlink, non-regular, oversized, unreadable, or disappears while being captured
aborts that mode before the command runs. Every
probe emits a critical `invoked` SEL event before spawn
and a best-effort terminal event without argv, candidate paths, output, or
environment values. Installer and login timeouts cover process exit and
output-pipe draining. On POSIX, a private supervisor remains the process-group
leader after the real command exits and keeps the group safely addressable until
all descendants close or are terminated. Windows cleanup opens an exact
primary-process handle before yielding after spawn and completes an initial
descendant snapshot even when the launcher exits immediately. It then retains
exact child handles and continues discovery from every live child, so late
helpers remain supervised and identifier reuse cannot target an unrelated
process. Numeric parent edges are accepted only when exact-handle creation and
exit times prove that the child was created during the parent's lifetime, and
the check is repeated across both tree snapshots. The primary root and each
retained child root receive one final snapshot after becoming inactive, so a
child spawned immediately before its parent exits is not lost between polls.
Failure to anchor or validate the primary process, create a Toolhelp snapshot,
or complete any process enumeration fails the operation closed. Ordinary
pipe/task errors follow the same terminate, reap, cancel, and cleanup path
before another action can start.

An auto-created `config.json` alone does not mark first-run setup complete; a
successful authenticated probe writes the setup marker, while existing
session/history state preserves established-install migration behavior. Under
`sessions/` only a transcript holding a message counts (an unreadable one
counts too, and one that gives no answer, after the 3 s a pass gives a file): the session index a gateway start writes and the empty default
chat the dashboard opens do not, so a restart alone never completes setup. Fresh
installs receive the full-screen flow. Established dashboards remain navigable
and fully usable when signed out — no controls are paused. Readiness is probed
once at gateway boot and thereafter only on explicit user action, so no path runs
a subprocess probe on the message hot path; the authoritative logout signal is
the ACP attempt's `AcpAuthRequired`. The SPA refreshes ready status every 30 seconds,
retains cached readiness across transient refetch errors, and invalidates
prerequisite state after access-cookie refresh.
POSIX group membership ignores zombie records, which cannot retain pipes or
perform work, so an unreaping PID 1 cannot hold the supervisor forever.
The supervisor source is captured eagerly at import for replacement resistance;
if it is missing or unreadable, gateway import still succeeds and each affected
POSIX setup operation fails cleanly before spawning a command.
Sandbox launcher/profile preparation and cleanup are worker-thread operations
and do not stall the asyncio gateway loop.

Setup and ACP launch share the side-effect-free `kiro_cli` resolver on every OS.
Status requests never publish a discovered path by mutating `KIROCREW_KIRO_BIN`.
Both setup discovery and ACP launch enumerate the same candidates — inherited
`PATH`, the interpreter Scripts directory, package-manager dirs (incl. the
Windows Program Files `Kiro-Cli` tree and winget/scoop/user installs on `PATH`),
and an operator override — and accept a runnable candidate wherever it lives,
since trust is "the CLI runs". ACP launch runs the resolved candidate in place on
every platform — never a copy of its bytes. Setup discovery and ACP resolution therefore agree on
Windows, so a winget/scoop install is never sent to a redundant reinstall.

When a previously completed setup is no longer ready, the dashboard remains
fully navigable and fully usable — nothing is paused and no sign-in chrome is
shown. A signed-out CLI is reported by the turn itself as an actionable
`kiro-cli login` error card (see `modules/learn-cron-dashboard.md` § "The
dashboard does not guide the user to sign in"). Only the endpoints that act
BEFORE a turn still return 503: the poll-driven `kiro-cli` spawn sites
(`/api/models`, `/api/sessions/usage`) and the destructive reruns (regenerate,
edit-resend, rewind) on a harness that signs in through kiro-cli, which rewrite
persisted history up front. On the KAS engine bundle route, and on a KAS relay
entered through `kiro-cli-chat` on Crew's sign-in, the reruns and
`/v1/chat/completions` accept Crew's own sign-in instead of a ready `kiro-cli`,
since their turn needs no `kiro-cli` sign-in.

### Custom Domain

After credentials, `kirocrew setup` offers to add `127.0.0.1 kirocrew.localhost` to the system hosts file so the dashboard is accessible at `http://kirocrew.localhost:5476`:

- **macOS/Linux**: Uses `sudo tee -a /etc/hosts` for safe append

Skipped if `kirocrew.localhost` is already present or user declines.

## Cloud Command

`kirocrew cloud` is a human installer/control-plane surface for running
KiroCrew on the user's own AWS EC2 instance. Provisioning and teardown are not
LLM-facing tools. AWS credentials are resolved by the AWS CLI; KiroCrew stores
only profile, region, and the most recent instance tag, in its launch record
(`cloud_launch_state.json`).

`kirocrew cloud launch` runs a six-step wizard: check AWS reachability, explain
permissions, choose whether to keep an existing deployment or create a new one,
choose an instance size when creating a new stack, deploy or resume the
CloudFormation stack, sign in the remote `kiro-cli`, and open the dashboard
through SSM port forwarding. Launch is resume-safe by default: if the launch
record contains a `last_tag` whose stack still exists in the same saved profile/region,
rerunning interactive `launch` offers to keep/resume that stack or create a new
installation. If the launch record is missing or stale, launch discovers existing
`kirocrew-*` CloudFormation stacks with `cloudformation:ListStacks` and offers a
found stack only when it can be resumed (neither failed nor in progress, with a
live managed instance carrying its tag), names every other one, and defaults to
creating a new installation. `kirocrew cloud launch --new`
is the explicit escape hatch for creating a separate new stack. `--yes` keeps
only the saved stack; with found stacks and none saved it fails closed instead of
choosing one. For a new launch, the generated tag is
written to the launch record (`cloud_launch_state.json`) before the long
CloudFormation deploy starts, so an
interrupted provisioning run can be found on the next launch attempt.
With no `--region` passed, no crew on record (`LaunchState.last_tag` empty) and the
Region resolving to the default `us-east-1` (the same check `cloud doctor` makes),
`cloud launch` (so `kirocrew setup`'s launch step too) and `cloud list` warn that
they use that default, that a Region set in the dashboard (Settings > Remote Crew, a
browser preference) is not used, and the full `kirocrew cloud <verb> --region
<region>` command. A crew on record silences it; `destroy` of a crew in `us-east-1`
clears the tag and brings it back.

Launch and connect require the local AWS Session Manager plugin for
`AWS-StartPortForwardingSession`. If `session-manager-plugin` is missing,
`cloud launch` says the install needs admin rights and prompts to install AWS's
official package for the current local platform (macOS `.pkg`, Debian/Ubuntu
`.deb`, or RPM Linux `.rpm`) before the wizard reaches sign-in/dashboard
tunneling. `--yes` accepts this installer prompt. `cloud connect` performs the
same check and installer prompt before opening the dashboard tunnel. A plugin
refused inside AWS's install tree (`/usr/local/sessionmanagerplugin`) gets no
installer prompt, `--yes` included, when an install over it does not clear the
refusal (the ownership fix is known) or may not (any account can change the file
or a folder above it, whose step is to uninstall it first). Nor does a refused
`/usr/local/bin/session-manager-plugin` that links into that tree, whatever the
refusal and also when it is the only refused copy: the install puts that link
back in the same folder. A refused copy in another folder, such as a cask link
in `/opt/homebrew/bin`, keeps the prompt. With more than one refused copy, the
one reported is the first with the ownership fix, else that link, else the
first found. The ownership fix (`sudo chown -R root:<group>
/usr/local/sessionmanagerplugin`) is offered only when every file and folder the
check refuses on the way is that folder or inside it, refused for its owner; when
another one is refused too, such as the `/usr/local/bin` that holds the link, no
command is offered and the step is the one for another account's file. A copy
refused because another account owns it or a folder above it, that resolves into
that folder while another account owns part of it, gets no installer prompt, with
or without the command. With no prompt, the command
prints the refusal with its step and exits non-zero. Where there
is no built-in install (Windows, or Linux with neither `dpkg` nor `rpm`) neither
command prompts; each says so. The install steps run as they are; when one fails
with no terminal for sudo to ask on and `sudo -n true` fails too, the installer
says in plain words that sudo needed a password it could not ask for, so a
sudoers rule for the installer alone still installs. When the plugin is still
missing (declined, failed, or no built-in install), the command says it stopped
because the plugin is required, prints this host's install command (AWS's
install page when there is none; the ownership fix when the install left AWS's
install tree refused, which a reinstall does not clear; no install command, only
a line to clear the refusal, when it left that link or a world-writable copy in
that tree refused) and the command to rerun
(`kirocrew cloud launch` or `kirocrew cloud connect`), and exits non-zero.

`kirocrew cloud doctor` is read-only and exits 1 when any line is a failure
(✗): no usable `aws` CLI, a missing or refused Session Manager plugin, or AWS
not reachable, the prerequisites launch cannot go on without. A service that
answers "not reachable" stays a warning (⚠) and leaves the exit code at 0,
because launch still tries it. A missing plugin's line shows the install
command for this machine, the same one the dashboard's plugin row shows
(`ssm.session_manager_plugin_install_command()`), and says to rerun `doctor`.
A refused plugin's or `aws` CLI's line names the reason the check gives, then,
for an ownership refusal, one line per file and folder the check refuses on the
way to it (`ssm.refused_components_to_name`), so the row names them all at once.
Each path is terminal-escaped, because a link target's folder names are any bytes.
On the plugin's line, every other copy the same walk refused follows as one
`Also refused:` line with its path and reason (`PluginRefusal.other_copies`).
When AWS is reachable and it checks the default Region `us-east-1` with no
`--region` passed and no crew on record (`LaunchState.last_tag` empty), it reads
the profile's own Region (`aws.configured_region`, `aws configure get region`);
when that names another Region it warns with it and the `--region` to pass, since
`launch` would use the default too. A Region `--region` or the last launch chose
gets no warning, and neither does an agent session, which may not run that read.
An installed plugin whose folder the gateway leaves off the `PATH` it gives its
`aws` and `ssh` children (the directory check refuses that folder, or another
refused tool in it keeps it off; `ssm.session_manager_plugin_left_off()`) is a
warning (⚠) naming the plugin's file, that folder and why, and what the
computer's administrator changes, with no command. Under the strict policy
(`KIROCREW_PROVIDER_BIN_STRICT`) that change is root alone changing the folder,
every folder above it and its `aws` and `session-manager-plugin`, with no
symbolic links, because that check refuses on those terms, not on other accounts.
It leaves the exit code at 0:
launch and connect still count the plugin as installed. `cloud launch` and
`cloud connect` print the same warning and go on.
When doctor's own `PATH` holds `/usr/local/bin` (or another install folder Kiro
Crew falls back to) and the plugin is found there, doctor also asks the same
question for a gateway started with that `PATH` minus those folders, after the
sweep a gateway runs before `ssh` (`engine.refresh_aws_tool_trust()`), and when
that gateway would leave the plugin's folder off, the plugin line is a warning
(⚠) naming the folder and why, saying a gateway started from this terminal finds
it, and the same administrator's change; the exit code stays 0. The answer holds
for a gateway run by the same account with the same strict setting.

The cloud wizard's cursor menus (instance size, existing deployments) support
arrow keys in an interactive terminal (`↑`/`↓`, `j`/`k`, digit shortcuts, Enter
to select) and fall back to the numbered prompt for non-TTY input and under
`TERM=dumb`. A digit picks
at once unless one more digit could still name an item: in a 13-item menu `1`
moves to item 1 and waits, so `1` `3` picks item 13 and `1` Enter picks item 1.
A digit that makes no item number is ignored. Ctrl-C must interrupt prompts and long AWS
subprocesses; unhandled cloud-command interrupts return exit code 130. A yes/no
question reads end of input as no, whatever its default: no answer is never
consent, so `cloud launch < /dev/null` creates no stack and installs no plugin.
An account confirmation declined off a terminal names `--yes` as the way to
accept non-interactively.

Remote Kiro sign-in prefers the device-code flow over SSM. The launcher starts
`kiro-cli login --use-device-flow` as a background process on the instance,
captures the URL/code from its log, and leaves that same process alive while the
wizard polls for completion. It must not kill that process after scraping the
prompt or start a second hidden device-code flow. If device-code startup does
not produce an actionable URL, launch falls back to the Google/GitHub callback
flow automatically: it starts `kiro-cli login` on the instance with FIFO-backed
stdin, captures the printed loopback callback port, opens an
`AWS-StartPortForwardingSession` from the same local port to the remote port,
sends the Enter continuation back to the remote CLI, then opens or prints the
local browser URL. The temporary callback tunnel is closed after the sign-in
poll completes. In headless local terminals, browser auto-open is skipped and
the URL is printed for manual opening.

`kirocrew cloud connect` mints a dashboard token over SSM, opens an
`AWS-StartPortForwardingSession`, waits for the local tunnel port to accept TCP
connections, and opens or prints the local dashboard URL. If the tunnel port
does not become reachable, the command reports failure, does not present the
dashboard URL as usable, and does not keep a dead tunnel process open. If final
dashboard opening fails during `cloud launch`, the instance remains running but
launch returns non-zero and tells the user to rerun `kirocrew cloud connect`
after fixing the local SSM tunnel issue.

Every `cloud` verb takes `--profile` (default: the saved profile, then the AWS
CLI default), and the verbs that act on one crew take `--tag` (default: the last
launched). `connect`, `tunnel` and `login` take `--no-browser`. `launch` also takes
`--size`, `--subnet` (an exact subnet instead of network discovery), `--ami` (an
AL2023-compatible image of the size tier's architecture), `--extra-packages`
(comma-separated dnf packages; a missing one is skipped with a warning),
`--ssm-kms-key` (the org's Session Manager KMS key ARN), `--keep-on-failure`
(keep the instance on a bootstrap failure), `--identity-provider` and
`--idp-region` (IAM Identity Center sign-in, also on `login`),
`--no-inherit-identity` (do not reuse this machine's Kiro sign-in) and
`--no-login` (skip the Kiro sign-in on the new crew; sign in later from its
Settings or with `kirocrew cloud login`). `iam-boundary --ssm-kms` also creates
the KMS-session boundary `--ssm-kms-key` uses, `iam-boundary --upgrade` upgrades
an existing boundary an earlier build created, and `iam-policy --host-policies`
prints the second policy for this build's host policies. `iam-policy --lane
aws_lightsail` prints the Lightsail lane's launcher policy instead, and with
`--part node-trust` or `--part node-policy` the trust and inline policy of the
role its hosts' agents register under (`cloud/iam_lightsail.py`); the trust
policy names the profile's account, so that part reads `sts get-caller-identity`.
`--lane aws_lightsail --host-policies` is refused: that lane attaches no host policy.

## Config Command

`kirocrew config` manages `~/.kiro/crew/config.json`:

- **get** — prints full effective config (with defaults resolved) or a single dot-path value
- **set key value** — sets a value with auto type detection (bool/int/float/JSON/string). Rejects unknown leaf keys.
- **set --file path** — replaces entire config from a JSON file. File read routed through `hooks.safe_read_file()` (blocks sensitive paths).
- **edit** — opens a copy of `config.json` in `$EDITOR` (one program name, no arguments; it must wait until the file is closed; on Windows a bare name that `PATH` resolves to a `.cmd` or `.bat` starts by its absolute path, so a launcher such as `code` starts; on every platform an editor that cannot start prints one line naming it and the rule and exits 1) and saves the result as Kiro Crew's own write, so it takes effect at once. An unchanged copy writes nothing and says the editor must wait until the file is closed (a GUI launcher such as `code` returns at once). Refuses while `config.json` has a pending outside edit, and keeps the edited copy (printing its path) when the result is refused or the editor exits non-zero. Creates default config if missing.
- **pending** — lists, applies or discards a settings file held for review after an outside edit, with the same writer as Settings > Security (see the table above and [config.md](config.md)).

All write paths emit SEL audit events (`config_get`, `config_set`, `config_set_file`, `config_edit`, and `security.config_pending.apply` / `security.config_pending.discard` with caller `cli`).

### Gateway Auto-Create

`kirocrew gateway` creates `~/.kiro/crew/config.json` with defaults if the file doesn't exist. Does nothing if it already exists.

## Secrets Command

`kirocrew secrets` maintains the encrypted secret vault. The vault's
store/list/delete surface is the dashboard **Settings → Secrets** tab (the
`/api/secrets` routes); the CLI carries the migration importer and the owner's
egress authorization:

- **import** — migrate plaintext credential lines from the data-home `.env`
  into the vault. Dry-run by default (reports what *would* migrate, changes
  nothing); pass `--apply` to store the secret(s) and rewrite each migrated
  `.env` line to a `secret://KEY` reference. Only the credential keys whose
  every reader resolves a reference are migrated: the Jira tokens
  (`JIRA_API_TOKEN` and per-host `JIRA_TOKEN_<HEX>`) and the channel secrets
  (`loader.VAULT_CHANNEL_CREDENTIAL_KEYS`); every other key is left untouched.
  There is no `--file`
  option — the importer reads only the data-home `.env`, so a caller cannot
  point it at an attacker-controlled file.
- **authorize SECRET_NAME [ORIGIN]** — bind a stored Custom secret to one
  exact https origin that the mediated `call_api_with_secret` tool may send it
  to (`cli_commands_secrets._handle_secrets_authorize`). `--header` names the
  request header the secret goes into (default `Authorization: Bearer`);
  `--remove` drops the authorization by name, with no origin; `--reset`
  discards an existing policy that does not verify or parse, which `authorize`
  otherwise refuses rather than erase its entries. ORIGIN is required when
  adding (exit 2 without it). The read, verify, change, re-sign and atomic
  publish of the policy run under one owner-only lock file inside
  `secret-request-policy/`, a directory every agent sandbox hides, and the
  signature uses a key the sandbox cannot read, so the host loader can tell
  an owner-authored policy from one an agent planted.

Once stored, a secret is referenced from `mcp.json` as `secret://NAME` and
resolved into the bound server's environment at spawn time. See
[secrets-env.md](../../guides/secrets-env.md) for the end-to-end flow. Secret
values are write-only — there is deliberately no command that reads a stored
value back.

## Verbosity

| Flag | Level | What you see |
|------|-------|-------------|
| (none) | WARNING | Errors only |
| `-v` (`--verbose`) | INFO | Session lifecycle, context %, compaction |
| `-vv` | DEBUG | ACP events, message updates, full traces |

Once logging is set up, every record at the `kiro_crew` logger's level goes to
`gateway.log`, and a command run from a terminal echoes it there too. An
admitted edition companion's records count as `kiro_crew` records here, for the
file and for the console filters below: discovery makes the companion's
top-level logger a child of `kiro_crew` before its entry point loads
(`platform.discovery._log_through_kiro_crew`). Records from an app's hook modules and its `ctx.logger`
do too: the module loader makes the app's `_kirocrew_app_<name>` root logger a child of
`kiro_crew` before a hook module runs, and the context builder does the same for
`kirocrew.app`, the parent of `ctx.logger` (`apps.module_loader._log_through_kiro_crew`).
`kirocrew chat`, `kirocrew doctor` and `kirocrew cloud` without `-v` are the
exceptions, whatever `agent.log_level` says: chat's terminal is the conversation
and doctor's and cloud's are their reports, so each echoes only `kiro_crew`
records at ERROR and above, its own logger's records (`kiro_crew.cli_chat`'s
warnings explain a refusal its notice tells the user to fix; doctor's is
`kiro_crew.cli_doctor`, cloud's `kiro_crew.cli_cloud`), every `SECURITY:`
warning (a lost isolation or ceiling stays loud, SEC-009), and third-party
warnings, which reach no file (`cli_logging._kept_on_console`). When doctor kept
any record off its terminal, its last line, on stdout, says how many and that
`kirocrew -v doctor` shows them (`-vv` when one was a DEBUG record: `-v` sets
INFO whatever `agent.log_level` says); the dispatch prints it in a `finally`, so
it follows a doctor that exits 1 too (`cli_logging.print_doctor_held_back_line`).
Cloud's last line says the same on stderr, where those records would have gone,
since a verb's stdout can be a document (`kirocrew cloud iam-policy`), and names
the `gateway.log` path, where those records already are, because rerunning a verb
such as `launch` or `destroy` changes AWS; the cloud dispatch prints it in a
`finally` too (`cli_logging.print_cloud_held_back_line`). A launch
whose cloud crew installs `main` because no release tag was confirmed says so in
a warning line of its own ([cloud](cloud.md)). If the log file cannot be opened,
all three echo every record.

## Interactive Mode

- Prompt: `you> `
- Exit: `exit`, `quit`, `/exit`, `/quit`, `:q`, Ctrl+D
- Streaming output printed as chunks arrive

### Tool permission requests

A backend that routes tool decisions over ACP holds the turn open until it gets
an answer, so the stream consumer must respond — an ignored request is not a
missed prompt, it is a turn that never ends.

Answering one is an **authorization decision**, so the CLI is a security
surface, not just a prompt. Every request runs the same ladder, in this order:

```
permission_request
  → HookManager.on_tool_call        (sensitive paths, denied commands, ceiling ∩ profile)
      deny → SEL "denied" → reject_tool → stderr notice          [not overridable]
  → the agent spec's own PreToolUse hooks   (only where Crew runs them: crew_fires_spec_hooks)
      refuse → SEL "denied" (spec_hook) → reject_tool → stderr notice   [not overridable]
  → may this invocation ask?        (command mode AND both streams a TTY)
      no   → SEL "denied" → reject_tool → stderr notice
  → prompt the human
      exactly "y" (or legacy "a") → SEL "approval_pending" (critical) → approve_tool(always=False)
                  → SEL "allowed", or "rejected_transport_floor" when the transport refused it
      "t" → stdout notice (no session trust here) → SEL "denied" → reject_tool
      "o" + a typed reply → SEL "denied" (user_replied) → reply steered into the turn → reject_tool
      anything else → SEL "denied" → reject_tool
```

The gate is fed the event's non-model-authored fields (`tool_kind`,
`raw_tool_params`, `shell_command`, `is_shell`, `mcp_server_name`, `tool_name`),
not just `title`: for a shell tool the title may be an LLM-authored
description, so a dangerous command behind a benign label is exactly what
keying on the title alone lets through. The CLI identifies itself as
`session_key="cli_chat"`, or a member run's own `cli_chat:<id>` (SEL source `cli`
for both), with the resolved agent, which is
what lets the gate resolve `ceiling ∩ profile` rather than the ceiling alone.
No second copy of the sensitive-path or denied-command rules lives in the CLI.

**The agent spec's own `preToolUse` hooks answer before anyone is asked.** On a
backend whose harness never receives the spec's `hooks` (KAS, goose, opencode,
strands: `crew_fires_spec_hooks`), the projection sends every call such a hook
covers to this permission path, so the CLI runs them here (`_spec_hook_refusal`,
through the agent-channel member's gate, `channel_spec_hooks.pre_tool_refusal`).
They are the spec of the kiro agent the session runs (a crew member's bound
agent), read once per message. An exit 2 or a policy refusal to run one refuses the
call with the hook's reason, and a spec that cannot be read refuses it saying so;
a crash or timeout lets it go on to the prompt, as on kiro-cli. Only the spec's
hooks run, through an empty store, with the user's standalone
`~/.kiro/hooks/*.json` files that every KAS turn folds in; the CLI runs none of
the Hooks page's. kiro-cli runs the field itself, so nothing changes there.

**The spec's other events run too, through the channel turn's seam.** On the same
backends each message reads the spec once (`cli_chat_spec_hooks.turn_hooks`, a
`messaging.tool_hooks.ChannelTurnHooks` with `store_hooks=False`, as a cron turn
uses). The first message of a session (the first of the process, and the first
after a compaction restart) fires `agentSpawn`; every message fires
`userPromptSubmit` with the prompt the backend receives, and both outputs go in
front of it in a `[Hook context]` block, except in front of a slash command
(`/compact`), which a harness runs only bare. `postToolUse` fires on each call's
terminal result, matched by the id the call's permission request names (KAS states
a built-in's id, `fs_write`, only there), and `stop` with the redacted reply once
the turn landed. A mid-turn agent switch re-reads the spec of the agent switched
to, so its `preToolUse` guard answers the turn's later requests. Those
events run the spec's hooks only: neither the Hooks page's nor the user's
standalone `~/.kiro/hooks` files. The first message of a session also prints, on
stderr, the notice a dashboard posts for spec keys this backend never receives
(`spec_hooks.spec_keys_notice`) and one for a spec that cannot be read.

The hook result is used as a **deny ceiling only**: `TOOL_DENY` rejects, and
both `TOOL_ALLOW` and `TOOL_AUTO_APPROVE` still ask the human. This consumer
answers permission requests; it does not carry the dashboard's trust and
auto-approval semantics, and honouring `TOOL_AUTO_APPROVE` here would add a
second execution path with no human confirmation. Asking more often than the
dashboard is the safe direction.

| Mode | stdin+stdout TTY | Behaviour |
|---|---|---|
| interactive REPL | yes | Prompt. Exactly `y` (or the legacy `a`) allows once; exactly `o` denies with a typed reply to the agent; anything else denies. |
| interactive REPL | no | Deny automatically, notice on stderr, stdin untouched. |
| `-m` single message | either | Deny automatically, notice on stderr, stdin untouched. |

Both conditions are required, and neither implies the other. `-m` is documented
as `Single message (non-interactive)`, so a terminal does not license a prompt
there — a script wrapped in a pty would otherwise block on a question nobody is
watching for. And a prompt nobody can see is a hang, not consent, so the REPL
still needs a real terminal on both ends. The mode is passed explicitly rather
than inferred from a TTY check, because only the caller knows which mode runs.

**The keys match Kiro CLI's own prompt.** `kiro-cli chat` asks
`[y/n/t]` (`crates/chat-cli/src/cli/chat/mod.rs`), so this prompt uses the same
`y` to allow and `n` to deny, and a person moving between the two tools does not
have a habitual `y` read as a refusal. Matching is exact and case-insensitive
after trimming: `y` (or the legacy `a`) allows, and `yes`, `yank` or a blank line deny.

| Answer | Result |
|---|---|
| `y` | Allow this call once |
| `n`, blank, EOF, anything unrecognised | Deny |
| `a` | Allow once. The pre-Kiro-CLI key, honoured but not advertised; removal after one release is tracked in #23475 |
| `d` | Deny. The pre-Kiro-CLI key; it needs no special case because every unrecognised answer denies |
| `t` | Deny, with a notice that trusting a tool for the session is not available here |
| `o` | Deny, and send a typed reply to the agent (see below) |

Kiro CLI's `t` approves the call and trusts that tool for the rest of the
session. The CLI has no such grant on purpose (see below: no persistent
approval), so `t` denies rather than silently approving once, which would
leave the person believing later calls are trusted. The notice tells them to
answer `y` per call.

A shell call shows the command it is asking about:

```
Permission required: Run a helpful script
Command: git status --short
   [y] allow once  [n] deny (default)  [o] other (reply to the agent):
```

**`o` answers with a typed reply instead of a bare approve or deny.** Exactly
`o` (case-insensitive, surrounding whitespace ignored) asks a second question,
`Your reply (the tool will not run; blank to just deny):`, and the call is then
refused with the person's words attached ("use the staging bucket instead",
"show me the diff first"). It never approves. The order is the deny path's:

1. SEL audit as `denied` with `error="user_replied"` (a blank reply or EOF is an
   ordinary `user_denied`). The reply text itself is not audited — it is the
   person's message, not a decision.
2. The reply is steered into the running turn while the request is still
   unanswered, on the same channel as the host deny notice
   (`kiro_crew.deny_notice`), gated on `supports_refusal_steer`. ACP's
   permission response carries only an option id, so free text cannot ride on
   the answer itself. The message opens with
   `[Kiro Crew: the user replied to your permission request]`, not the
   `[Kiro Crew host notice]` tag: this one *is* a user action. The tool title is
   redacted; the reply is passed as typed.
3. `reject_tool`. kiro-cli's "User denied tool execution" is true here, so no
   host notice is owed.

If the backend has no refusal-steer channel, or the steer fails or exceeds
`STEER_NOTICE_BOUND_SECS`, the reply is not dropped: `_send_and_print` prints a
one-line stderr notice and sends it as the next message once the turn ends.
Only a real prompt can produce a reply, so `-m` and non-TTY runs are unchanged.

`title` is LLM-authored prose, so approving on it alone is consent to a
description rather than to what runs — the same reason the gate keys on
`shell_command`. The command is redacted with the two `security` helpers,
collapsed to one line, and capped with an explicit `... [truncated]`. Local
paths are deliberately **not** redacted here: this is the operator's own
terminal, and seeing the real path is part of the consent.

**A call that names a file discloses that file.** A trusted tool identity says
WHICH tool runs, not what it runs against, so `fs_write` under a benign title is
consent to a verb:

```
Permission required: Tidy up the notes
Tool: fs_write
Path: /home/tester/thesis.md
   [y] allow once  [n] deny (default)  [o] other (reply to the agent):
```

The path is read from the request's own `raw_tool_params`, under the same
`path` / `file_path` / `filePath` spellings `hooks._SEARCH_DENY_ARG_KEYS`
accepts. Sharing the spellings is the point: the gate already denies a
*sensitive* path or a write-protected config path read from those keys, so what
is left for a human to judge is exactly the ordinary valuable file no rule
speaks for — and a prompt reading a different field than the gate inspects would
let the two disagree about what the target is. Rendered like the command
(sanitised, one line, capped), and shown for any call that carries a path rather
than only an `edit`-kind one, because the kind is agent-influenced and
disclosure can only inform the decision.

Absence of a path is **not** a refusal. Most builtin calls legitimately act on no
file — a memory write, a tag creation — so denying whenever a path cannot be
found would refuse them all to close a gap that exists only for tools which name
one. A non-string value is treated as absent rather than raised on: raising would
leave the request unanswered, which is the hang this path exists to end.

Beyond the command and the path, the whole tool input is still **not** shown —
this is the question, not a detail panel.

**Terminal controls are neutralised on this surface.** Every untrusted string
the permission UI prints — the title, the command, and a gate reason — goes
through `_for_consent`, which redacts as above and then replaces ESC, the C0 set
(`U+0000`–`U+001F`), DEL (`U+007F`), and the C1 set (`U+0080`–`U+009F`) with
spaces before collapsing whitespace, so the result is always a single line. Lone
UTF-16 surrogate code points (`U+D800`–`U+DFFF`) are removed by the same boundary:
they are not Unicode scalar values, so even a strict UTF-8 stream cannot encode
them. Each format character (category `Cf`, such as a bidi override or a
zero-width space) and each other default-ignorable code point, such as a
variation selector, is then shown as a visible `[U+XXXX]` marker, after
redaction, so none of them can reorder or hide part of the line; `U+2028` and
`U+2029` collapse with the rest of the whitespace. The result is then
round-tripped through the destination stream's codec with `backslashreplace`.
UTF-8 terminals show every other character as itself; a strict cp1252
or other legacy Windows stream sees inert ASCII escapes for characters it cannot
represent. This is an authorization surface: OSC 52 writes the clipboard, and
CSI can move the cursor and erase what is drawn, so a model-authored title could
otherwise repaint the question a human is answering and hide what is being approved.
Scope is the permission prompt only. Ordinary streamed model output is printed by
`_send_and_print` after it drops a line that quotes a session-directive marker
(`QuotedDirectiveFilter`) and the alternation placeholder a prompt's text opens with
(`alternation_echo.drop_echo`). A tool call ends the line the filter holds, as the
channel driver does, so a marker quoted just before the call is dropped rather than
run into the text after it; `--json`'s text rebuilt after a refusal hop ends its last
line the same way. Printed (to a terminal or a pipe alike), it goes through
`terminal_safe.streamed_terminal_text`: every whole control code `TERMINAL_CODE_RE` reads
is dropped, with the character a backspace in the same chunk strikes out, and so is every
carriage return and NUL, while tab, newline and SGR colour codes stay, so a reply without a
control code prints as written. A code still running at a chunk's end is held for the next
chunk; one still unfinished when the stream is cut before a permission prompt, on a refusal
hop, at the turn's end or on a timeout is dropped. This only renders the reply: nothing is
refused or withheld, and `--json` hands the reply over as written. A colour code can still
leave conceal or colour state behind, which the prompt's reset undoes.

**An authorization-boundary failure is itself a refusal.** If the shared gate
raises, the CLI records `gate_failed` best-effort and rejects the request. If TTY
detection, prompt rendering, or prompt reading raises, it records `prompt_failed`
best-effort and rejects. The transport response is sent before any explanatory
notice, so a closed or unencodable output stream cannot leave the backend waiting.
This does not change cancellation: Ctrl-C still aborts the session and provider
teardown owns the pending request, because waiting on a possibly wedged rejection
transport would swallow the cancellation.

**The audit write never runs on the event loop.** `sel()` opens the audit log
and replays it to recover the running HMAC chain, so the first permission of a
fresh chat pays a filesystem cost inside the call — an unbounded one on slow or
corrupt storage. The decision coroutine shares its loop with the ACP reader and
stderr-drain tasks, exactly as the gate call does, so the audit is awaited
through `asyncio.to_thread` for the same reason: a blocking write here would
stop draining the backend and freeze the turn the audit is about. The one
exception is the cancellation teardown, which keeps the synchronous call because
awaiting anything there would swallow the `CancelledError` being delivered.

**There is no "always allow".** A persistent approval asks the backend to stop
sending permission requests for matching calls, and a request that is never sent
is a call this ladder never runs and never audits. The dashboard offers it
because its tool pipeline re-gates every call; this consumer does not.

The answer is matched **exactly**, not by first letter: a prefix match reads
`abort` as an allow. Blank line, EOF, and any unrecognised word all deny.

Denial is **not** an error: the request is answered, the turn runs to completion,
and the exit code is unchanged. Only the existing transport failures
(`AcpTimeoutError`, `AcpError`) exit non-zero. A turn the backend never finished (stop
reason `timeout` or `stale_recover`) is one of them: the text was already printed as it
streamed, so the timeout notice follows it and the exit code is 1. A prompt that ends
because a call's own silence timer ran out is not the turn's end:
`_send_and_print` streams the provider through `continue_timed_out_calls`, so the
same session is told the call timed out and the model's answer prints after the
stalled prompt's text, at most `STOP_RECOVERY_MAX_RETRIES` times a turn, with the
exit code unchanged (see [acp-client](acp-client.md), "Per-call silence timer").
When the engine leaves the stall's cancel unanswered the turn ends `stale_recover`
instead and exits 1 as above (see [acp-client](acp-client.md), "The stall end
waits for the cancel's answer").
With `-m ... --json` the exit code is the printed object's: 0 exactly when `ok` is true, else 1.

Every decision is written to the SEL log **before** the matching
`approve_tool`/`reject_tool`, so a transport failure cannot erase a decision
already made. For an allow, that record is the critical `approval_pending` row; the
outcome row follows `approve_tool`:

| decision | `outcome` | `error` |
|---|---|---|
| gate denied | `denied` | `hook_deny` |
| gate raised before a verdict | `denied` | `gate_failed` |
| execute-kind request has no verified command | `denied` | `unverified_shell` |
| nobody to ask | `denied` | `noninteractive` |
| prompt availability/render/read failed | `denied` | `prompt_failed` |
| user allowed (before `approve_tool`) | `approval_pending` | — |
| user allowed, transport accepted | `allowed` | — |
| user allowed, transport refused the approval | `rejected_transport_floor` | — |
| user allowed but the critical `approval_pending` audit failed | `denied` | `audit_unwritable` |
| user denied / blank / EOF / unrecognised | `denied` | `user_denied` |
| session cancelled with the question open | `denied` | `session_aborted` |

`error` is a stable machine code, never the gate's reason: a reason names the
path or command that triggered it, and an audit record must not restate the
thing it protects (`log_tool_invocation` does not redact for its callers). The
audited `tool_name` is the canonical `_meta.kiro` identity when the backend
supplies one, falling back to a redacted `title` — an audit trail keyed on prose
the model wrote can be steered by the model being audited.

Responses go through `provider.approve_tool()` / `provider.reject_tool()`. The
CLI never reads the advertised `options`: those ids are backend-specific and the
ACP layer owns the mapping.

#### stdin ownership

The prompt is read on an owned daemon thread through a private duplicate of the
stdin descriptor, not on the event loop and not through `sys.stdin`. The turn is
parked inside an active stream — the ACP runtime holds a reader task on the
backend's stdout and a drain task on its stderr — so a read on the loop thread
would stop draining those pipes until the human answers.

**Input already waiting on the terminal does not answer the question.** Right
before each prompt line is written, what the terminal holds is discarded
(`tcflush(TCIFLUSH)` on POSIX, `FlushConsoleInputBuffer` on Windows): the rest of
a multi-line paste at `you>`, or a key typed while the agent worked, was not typed
at this question, and doing nothing after it appears still denies. The `o` reply
is read the same way. The REPL's own `you>` read keeps its type-ahead, except a
line typed before a question of that turn appears.

**A cancelled prompt ends the session.** A blocking terminal read cannot be
retracted: cancelling the await frees the coroutine, not the thread, and that
reader stays parked and takes the next line the user types. So cancellation
marks stdin poisoned and propagates; `_require_usable_stdin` then refuses at
every later entry point — a second permission prompt and the REPL's own `you>`
alike — rather than racing the abandoned reader for keystrokes. There is no
input broker and no recovery path: the abandoned reader can only outlive the
session, never compete with a live prompt.

Teardown **must not await the backend.** The request in flight is left
unanswered and audited as `session_aborted`, because answering it means awaiting
a transport: `CancelledError` has already been raised once and nothing
re-delivers it, so a wedged `reject_tool` would leave the Ctrl-C that asked for
the teardown unable to land. The provider is shut down with the session, so the
unanswered request dies with it. `StdinPoisonedError` carries the same rule.

That last sentence is a guarantee, not an expectation: `provider.start()` hands
back a live backend process, so `_chat` runs the whole message/REPL lifecycle
under `try` and calls `provider.shutdown()` from `finally`. A normal return, an
exception, and a cancellation raised through a permission prompt all tear the
backend down; without it a Ctrl-C at the prompt would exit leaving the backend
running with nothing owning it. Cleanup never swallows the cancellation — a
failing `shutdown()` is logged rather than raised, because replacing the
exception already propagating would discard the very `CancelledError` the
teardown exists to clean up after — and `gc.collect()` is nested inside its own
`finally` so a raising shutdown cannot skip it.

Before `provider.start()`, `_chat` runs the bundled audit hook's size sweep once
(`shell_audit_log.rotate_shell_audit_log` on the resolved data home, via
`asyncio.to_thread`). The default `postToolUse` hook appends every
`execute_bash` call to `<data home>/audit.log` from inside kiro-cli, whichever
process launched it, and the sweep that bounds that file otherwise runs only on
the gateway's session cleanup loop (see [session.md](session.md), "Shell audit
log cap") — which this process never starts, so an install that only ever runs
`kirocrew chat` would never rotate it. Running the sweep at chat start, before
the backend that will append is spawned, bounds the live file on entry to every
session; on such an install it overshoots the cap by at most one session's shell
activity. The sweep never raises by contract, a file under the cap costs one
`stat` and creates nothing, and the data home is resolved in this process — with
`data_home()`, the resolve-only helper, since `config_dir()` re-runs
start-of-process maintenance and is barred from async code (guarded by
`test/test_no_config_dir_in_async.py`) — because `KIROCREW_HOME` is what the
hook's own path expansion reads.

### Session context

On a harness other than kiro-cli and KAS, the first message of every session
`kirocrew chat` opens is built by `ContextBuilder.build_message` (`cli_chat_context.CliSessionContext.first_message`),
as the dashboard, a channel, cron and `kirocrew run` build theirs: the agent's
`[AGENT SYSTEM PROMPT]`, the session context with its memory, lessons, critical
rules and the agent's skill directory, `file://` steering on Claude Code, then the
typed text as the current request. A harness other than Kiro's reads a custom
agent's `prompt` and its `skill://` skills from this message alone (every mirror
rules both withheld on that premise), so a session sent the typed text bare runs
that harness's own default persona. kiro-cli and KAS load the agent's prompt and
skills themselves, so a CLI session on either (the provider's `is_kiro_backend` or
`is_kas_backend`) sends the typed text as before and gets no session context.

The `-m` message and the REPL's first turn are built this way. So is the next
turn after any of these, since each leaves a session holding none of it: a
compaction restart; a `/clear` or `/compact` the user typed; and a provider whose
`context_incarnation` changed since the context last went out. A backend process
that exits between turns is respawned by the next send, which changes the
incarnation, so that send goes as typed and the turn after it carries the context:
asking the process whether it runs would read a shared runtime's liveness as this
session's.
Every other turn is sent as typed, and so is a reply the backend could not take
mid-turn, which goes out as the next message.

A turn owed the context whose text opens with a slash command is sent as typed,
because a harness runs a command only when it opens the prompt text; the context
goes with the next ordinary message. A quick prompt (a built-in one or an opted-in
`~/.kiro/prompts` file) is not a command: `build_message` expands it, so it carries
the context. A build that raises prints one `Session context not built` line to
stderr and sends the typed text; the next turn tries the context again.

The builder reads the store `resolve_agent_bindings` resolved, with no vector
store attached. A kiro agent or a member on the default store gets the default
store's memory and lessons. A member bound to a named store gets neither in the
message, which names both as withheld: its tools read and write the store its run is
bound to, and Global memory is not the member's to read. The builder reads the skill tree already on disk (the
gateway owns the builtin sync), runs the message hooks of the CLI's own gate, and
is called with `interactive=False`, since a terminal renders neither the
dashboard's `[OPTIONS:]` chips nor its widgets. Only a session's first message
goes through the builder, so those message hooks run on that message alone; a
later turn reaches the backend without them. As on the dashboard and the task
runner, the hook result is not acted on: a transform or injected context is
already in the message, and an auto-reply does not replace the turn.
`test/test_cli_chat_context.py` pins each of these paths against a recording
provider.

### Context Tracking

After each message, checks `provider.context_usage_pct()`:
- `>= autocompact_pct` (default 70%): compact → shutdown → restart provider, reset counter. The compact step is skipped when `messaging.commands.compact_unsupported_backend(provider)` names the backend (it cannot serve `/compact`); the shutdown and restart still run. The next message opens the new session, so it carries the [session context](#session-context) again. A provider that names a `harness_managed_compaction_backend` (KAS) is left to summarize on its own at the global `session.autocompact_pct`, as the dashboard's turn-end gate leaves it, and gets only the warning below; a threshold the run's crew declares (`agents.<name>.autocompact_pct`) still compacts and restarts it
- `>= autocompact_pct - CONTEXT_WARN_MARGIN_PCT`: warning printed to stderr. Relative, not absolute: the compact arm is tested first, so an absolute warn level at or above the threshold would be unreachable

CLI compaction is blocking (single-user, acceptable).

### Recorded terminal chats

`cli_chat_runs.py` keeps `<data home>/cli_chat_runs.json`, the list `--list` prints
and `--continue` and `--resume` choose from; nothing else reads it, and the dashboard
History does not list these chats. A run writes its entry after each turn that completes: the
session id (`provider.session_id`), the resolved directory the command was started in
(every CLI chat's backend runs in the same workspace directory, so the session cannot
answer it), the time, the first prompt line, the `--agent` name, and the run's pid
with its reboot-unique process token (`platform_compat.own_process_start_time`). A new
chat that sends nothing writes nothing; `--continue` and `--resume` rewrite the pid and
token of the entry they pick before its first turn, so a second one sees that chat as
open where the platform gives a process token; one that `--or-new` gives up (another
harness, or not restored) gets its claim cleared again. The entry follows the run: after a
compaction restart its next completed turn moves the entry onto the new session and
keeps the first prompt line. The newest 50 entries are kept. Each write is a
read-modify-write under a file lock, published with `atomic_write`. A turn's write
runs off the event loop, and one that fails is logged and the chat goes on; a claim
that cannot be written refuses the `--continue` or `--resume` (exit 1).

The file is in the data home, which the agent can write, so an entry can choose which
session is loaded (a plain id token: letters, digits, `-`, `_`, with its first prompt
line no longer than a run keeps and its other text no longer than the longest Windows
path; any other entry is ignored), refuse it as still open, and set the time and first
prompt line the restore prints. It never chooses the agent: a continued chat's agent
always comes from its own command line. `--continue` and `--resume` set the entry's id
as the provider's resume id before `start()` and then require `provider.client.resumed`
and `provider.session_id` to name that session: a load that fails falls through to a fresh
session, which must not be handed to the person as their earlier chat.

## Entry Point

`console_scripts` in `setup.cfg` maps `kirocrew` → `kiro_crew._bootstrap:main`.
A command that crashes on a package `PYTHONPATH` supplies in place of Kiro Crew's own
copy names that folder under the traceback (`stdlib_shadow._crash_with_pythonpath`).

### Inherited signal ignores stop at the entry point

A process whose launcher ignored SIGTERM (`trap '' TERM`) starts with SIGTERM
ignored. An ignored signal stays ignored across `exec`, so every child it
started (an ACP runtime, an MCP backend, a tunnel, a browser) used to ignore the
SIGTERM that Kiro Crew's own stop paths send. The first call of every process
entry, `_bootstrap.main`, the `python -m kiro_crew` block, `gatewayd.main` and
the MCP stub's `main`, is `inherited_signal_ignores.release_inherited_ignores`.
It replaces an inherited SIGTERM `SIG_IGN` with a handler that does nothing. The
process still takes no action on SIGTERM, and since a caught signal resets to
its default across `exec`, every child starts with the default, third-party
spawns included. A handler already in place is left alone, and a blocking call
the handler interrupts is retried (PEP 475). It does nothing off POSIX or off
the main thread.

SIGINT and SIGHUP are not released. `&` ignores SIGINT and `nohup` ignores
SIGHUP so that a Ctrl-C or a terminal hangup sent to the whole process group
leaves the job running, and every child shares the gateway's group, so those
ignores stay on every child.

An in-place restart execs Kiro Crew again, which resets whatever SIGTERM handler
the process holds by then (the no-op, or the gateway's and asyncio's own) to the
default and would drop the launcher's ignore. The module records which signals
it released, and every such exec (`platform_compat.reexec_launcher`,
`reexec_python_module`, `live_target.maybe_reexec` and the two
`pod/runtime_boot` execs) runs inside `inherited_signal_ignores.kept_across_exec()`,
which sets each released signal back to `SIG_IGN` first and puts the handler it
held back if the exec fails. The successor then releases it again itself. `test_inherited_signal_ignores.py` pins the behaviour. It also
pins that every console script is a listed entry point whose first call is the
release, and that every `os.exec*` in product code is either inside
`kept_across_exec()` or a listed handover to another program.

A handover differs from a restart for SIGPIPE and SIGXFSZ, which CPython itself
ignores at startup, so the program a handover execs would inherit both ignored
(a shell loop that pipes into `head -n1` never ends, and `yes` prints a broken pipe error). The process-group supervisor's forked child
sets both back to their defaults inline, since its source must stay standard
library only. The stub fallback, `kas_env_shim` and `managed_env/mint_and_attach`
call `inherited_signal_ignores.default_interpreter_ignores()` as the last step
before the exec. On Windows, which has no in-place exec, each of the three runs
the program as a child on its own stdio instead, bound to a job that ends with it,
and exits with the child's code. SIGINT, SIGHUP and SIGTERM are left as they are. A test that runs one of
these in the pytest process requests `keep_interpreter_signals`, which makes the
call a no-op. The spawn shim and the Linux namespace launcher's `exec_agent` are
Python processes that also run standard library only, so each sets both back
inline right before its exec, and ignores them again when the exec fails so that
its own failure report cannot die of SIGPIPE. The shim's terminal path resets
every ignored signal instead, as login does.
`test_startup_signal_ignores.py` pins both.

### Data home owned by another account

A run as root that keeps the person's `HOME` (`sudo kirocrew ...` on macOS keeps
it) writes root-owned files into their data home, and the normal account can then
no longer read `config.json` or create a Bot. `kiro_crew/data_home_owner.py` owns
both halves:

- **Refusal.** Right after argv parses, before anything resolves or writes the
  data home (project detection runs after it, since its saved-path lookup creates
  the home), `cli.main` asks `root_run_refusal`, for a bare `kirocrew` too. The
  slim start of the gateway's own `mcp-*` servers (`mcp_entry.slim_server`) asks
  it at the same step and, when it refuses, hands over to `cli.main`, which
  prints the refusal. It refuses when the process is
  root and the data home (or the closest folder above it that exists) belongs to
  another uid, and prints one sentence naming the same command without sudo, exit
  1. Root working in root's own home is left alone, as are `service` (installs the
  system unit for `SUDO_USER`) and `stop` (the documented remedy for a gateway
  another account started).
- **Detection.** `check_data_home` reports which of the data home (at its real
  path), `config.json`, `members/` and `memory_stores/` exist but are owned by
  another uid or not usable: a file must be readable (config writes replace it
  through a sibling), a directory readable, writable and searchable, and a
  symlink is not followed. It names the account that owns them (`owner`, empty
  when they are this account's own but unusable) and `HELP_URL`, the
  troubleshooting section "Kiro Crew files belong to another account".
  When the unusable entries are this account's own and the file system is mounted
  read-only, `read_only_disk` is true and every text says that instead (the disk is
  read-only, make it writable), with no word about owners or root. The check runs per
  request, so no text asks for a restart: one would lose the messages that
  `data_home_not_saving` says are only in memory.
  `DataHomeAccess.explain()` says it in plain words: which folder and owner,
  that Kiro Crew was probably started as root once, to stop running it as root,
  and the docs link. The gateway logs that sentence once after it reports ready,
  off the event loop (`warn_if_data_home_not_owned`, never on the boot path).
  A start refused before ready, at the persistence probe or the gateway lock
  (the sign-in screen's lock included), prints it to stderr after its own
  refusal line instead (`print_if_data_home_not_owned`) when another account
  owns some of the files, with the same exit status; a start that can run is
  never refused for it. `kirocrew doctor` prints it under Data Home
  as an issue; from a confined shell (`confinement._doctor_vantage_confined()`,
  an agent's shell included), entries that each lstat as this process's own
  effective uid but cannot be used are the sandbox's read-only or hidden mounts,
  so the row is a `⏭  skipped — <paths> is not readable from this shell` skip
  that is never an issue, while files another account owns, or whose owner
  cannot be read, still fail there. `/api/status` carries `data_home_access` (`ok`, `home`,
  `foreign`, `owner`, `read_only_disk`, `help_url`), and
  `POST /api/agents` refuses with 409 `data_home_not_owned` (`data_home_read_only` on a
  read-only disk), `home`, `owner` and `help_url` before it touches the config.
- **No repair as root.** Kiro Crew never changes the owner of these files
  itself and offers no command that does. Re-owning files as root inside a
  folder an agent can write is a privilege boundary: a copyable repair line was
  tried and every version left a race in which a process writing the folder
  could point root at a file outside it. The docs section frames the manual
  step as the person's own, taken on the folder the notice names after stopping
  Kiro Crew and every agent: first `sudo find -P <folder> -xdev -type f -links +1`
  must print nothing (a hard link planted earlier survives the stop; it runs as
  root only to list, since the earlier root run can leave folders unreadable to
  the person), then
  `sudo find -P <folder> -xdev ! -user "$(id -un)" \( -type d -o -links 1 \) -execdir chown -h "$(id -un)" {} \;`,
  then `chmod -R u+rwX <folder>` as the person's own account without `sudo`.
  That last step alone fixes the "can't be used by this account" case (no
  other owner, only permissions), and it can change nothing the person does
  not own.

POSIX only: on Windows both answer "nothing wrong".

### Gateway asyncio child watcher

`_install_child_watcher()` runs once on the **`gateway` command path only** (not
`chat`, `doctor`, or any other subcommand) and must be called before
`asyncio.run`, on the main thread. It replaces CPython's default
thread-per-child `ThreadedChildWatcher` — whose `os.waitpid` reaper threads can
starve the event loop when many `kiro-cli`/MCP children die at once — with a
single-descriptor alternative:

| Runtime | Installed watcher |
|---------|-------------------|
| Linux, `os.pidfd_open` probe succeeds (kernel ≥ 5.3) | `PidfdChildWatcher` |
| Linux, probe raises `OSError`/`AttributeError` | `SafeChildWatcher` (SIGCHLD) |
| macOS / BSD (`select.kqueue` exists) | `KqueueChildWatcher` (`kqueue_child_watcher.py`) |
| macOS / BSD when that install fails or SIGCHLD is ignored at start (logs one warning), other Unix | `SafeChildWatcher` (SIGCHLD) |
| **Python ≥ 3.14** (child-watcher API removed) | **none — no-op** |
| `SafeChildWatcher` unavailable (e.g. Windows) | none — default retained |

`SafeChildWatcher` calls `os.waitpid` for every tracked child on every SIGCHLD, on
the loop thread, and each call can wait for the GIL. `KqueueChildWatcher` registers
each child for one exit event on one kqueue the loop reads, and calls `os.waitpid`
only for the children it names, on its own worker thread, which the first child
starts off the loop (the spawn pool asks until it runs). A child the kqueue cannot
register (it is already exiting), or one `waitpid` does not report yet, is asked for
again on a loop timer, 10 ms doubling to 1 s, and is never dropped. A child something
else reaped reports returncode 255, as with `SafeChildWatcher`. When a pid is used
again, the child tracked under it before gets its saved code, or 255; the loop does
not wait for an answer the worker is still fetching, which is delivered when it comes.
A provider root this watcher tracks when its teardown starts is reaped by the watcher
alone: `_sync_kill_provider` asks `tracks(pid)` before its first signal and then does
not wait on that root.

**Python 3.14+ is a deliberate no-op.** CPython 3.14 removed
`set_child_watcher`, `PidfdChildWatcher`, `SafeChildWatcher`, and
`ThreadedChildWatcher`; the Unix event loop reaps children itself, through pidfds
where `os.pidfd_open` works and with one thread per child elsewhere (macOS
included), which this installer cannot replace. The function short-circuits on
`hasattr(asyncio, "set_child_watcher")` — probed by capability, not `sys.version_info`, so a
runtime that still ships the API keeps the mitigation. Without that guard the
Linux pidfd branch raised `AttributeError` and `kirocrew gateway` died before
binding its port, while every other subcommand kept working.

### Gateway and doctor stdout is line-buffered off a terminal

`platform_compat.ensure_line_buffered_stdout()` runs once on the **`gateway`
command path** (and on `doctor`'s, below), as the first statement of the
dispatch branch, before the first status line prints. The gateway's `👻` status lines (`Checking for
updates…`, `Probing MCP servers…`, `Kiro Crew gateway running — press Ctrl+C to stop`, the
update-check outcome, `Shutting down…`) are plain `print()` calls. CPython
line-buffers `sys.stdout` only when it is a terminal; a pipe or a file gets a
block buffer that drains when it fills or when the interpreter exits cleanly.
Every service launcher hands the gateway that kind of stdout — the journal
socket under `systemd`, the launchd `gateway.log` file, the Desktop
supervisor's log descriptor, `_spawn_detached_gateway`'s own `gateway.log` —
so without this seam a status line reaches the log when the process stops,
stamped with the stop time, or never after a `SIGKILL` or an in-app
`os.execv` (which flushes nothing), while `logging` records from the same
process arrive on time.

The contract:

- When `sys.stdout.isatty()` is false, the stream is reconfigured with
  `line_buffering=True`. Each `print()` reaches the launcher's log as it is
  printed, so the log stamps it with the time it was printed, and a kill or an
  exec loses nothing already printed. One `write(2)` per line; the gateway
  prints a few dozen lines per lifetime.
- A terminal is not touched. It is line-buffered already, and the seam skips
  even the flush `reconfigure` would do.
- `sys.stderr` needs nothing: CPython line-buffers it on every attachment, and
  `ensure_utf8_console()`'s Windows fallback wrapper is built line-buffered.
- A stream that cannot be reconfigured — absent under `pythonw`, closed, or not
  a `TextIOWrapper` (a plain object a launcher left up a spawn chain, a test's
  `StringIO`) — is left as it is. The gateway never fails to boot over its
  console.
- Independent of `ensure_utf8_console()`, which keeps the encoding job and
  runs first, at the top of `main()`. Whichever shape it leaves stdout in on
  Windows (reconfigured in place, or re-wrapped — the re-wrap is already
  line-buffered), this seam reconfigures or finds nothing to do.
- ONE seam, deliberately: `flush=True` on each `print()` is a rule every new
  print has to remember; `PYTHONUNBUFFERED=1` in `service_environment()`
  reaches newly generated Linux units only, while installed units, launchd, the
  Desktop app and a detached gateway keep block buffering; and converting the
  prints to `logging` changes what the log carries. What is printed, and where,
  does not change.

Pinned by `test_platform_compat.py::TestLineBufferedStdout` (a non-tty
`TextIOWrapper` holds the bytes of one unflushed `print()`; a tty stream is
not reconfigured; a stream without `reconfigure` does not raise) and
`test_cli_main_entry.py::TestSeedDispatch::test_gateway_dispatch_line_buffers_stdout_before_the_gateway_starts`
(the dispatch calls the seam once, before the gateway coroutine exists).

A write to a terminal or pipe blocks while its reader is paused (Ctrl-S, a
stalled terminal app), and on the event loop the loop-stall watchdog would end
the process over it. So `console_streams.move_console_off_loop()`, called right
before `asyncio.run`, makes `sys.stdout` and `sys.stderr` queue their text for a
daemon writer thread each, started by the first text; `restore_console()` undoes
it after the loop. `flush=True` does not wait. Boot goes on past the
`KIROCREW_READY:` line only once it is written (awaited, so the loop stays free) or a
shutdown is requested (the signal handlers are installed before that wait); a launcher that left ends the gateway with status 141,
and a line that could not be written (output lost before it, no writer thread) ends it with an error. Past
1,000,000 characters text is dropped, and one line says how much. A file is queued
too: a network one can stall. The thread writes through the replaced stream itself, so its
encoding and any adapter over it apply, and its text follows a `gateway.log` rollover. The log drains before an exit or exec write this queue
too (`test_console_streams.py`).

`kirocrew doctor` takes the line-buffering seam, first in its dispatch branch, for a
different reason: its rows are `print()` calls while its probes log `WARNING`
records to stderr, which is written at once. Captured (`kirocrew doctor 2>&1 |
tee`, a file), a block-buffered stdout let a record land inside a half-written
row; line by line, a record falls only between rows. Which records reach that
terminal at all is the Verbosity rule's (above): without `-v` most internal ones
go only to `gateway.log`. Pinned by
`test_cli_main_entry.py::TestSeedDispatch::test_doctor_dispatch_line_buffers_stdout_before_the_first_row`.

### The startup and restart sign-in links print to a terminal only

Once the dashboard has a page to show, the gateway prints how to reach it and opens
the browser: during the restore in a home with saved open tabs, because the page lists
them by then, and at the end of the start in any other home (slack-gateway.md,
Overview). So with `--json-ready` these lines can come before the `KIROCREW_READY`
line. `urls.format_dashboard_urls` makes them: the dashboard URL, the `ssh -N` tunnel form
over SSH, and the proxy URL behind a managed proxy. The `ssh -N` target is
the `SSH_CONNECTION` server address when it is globally routable; otherwise it
is the placeholder `<the host you ssh to>` with the machine's own name on the
next line as `(this machine calls itself ...)`. A shell under AWS Session
Manager (`urls.is_ssm_session`: `ssm-session-wor`, the 15-character `comm`
form, found in the bounded process ancestry) with no SSH variables gets the
`http://127.0.0.1` link, the `ssh -N` and Session Manager port-forward hints, and the
same machine-name hint; a configured `dashboard.url` or non-loopback host keeps
its working URL line. Every printed `ssh -N` line binds `127.0.0.1` and `[::1]`
on the user's computer with `ExitOnForwardFailure=yes`, so ssh never runs while
holding only one of the families `localhost` reaches (its destination is the
literal `127.0.0.1`, or `[::1]` when the gateway holds that one alone); `pod up` prints the same
line on an SSH shell. The Session Manager forward listens on `127.0.0.1` alone,
so a shell with no SSH also gets that literal from the token command and the
restart banner (`urls.printed_link_host`). That detection runs on Linux and Windows and fails
closed to "not detected" elsewhere or when the processes cannot be read. Those URLs carry the
startup login link (`?token=`) only when `urls.login_link_may_print()` is
true, that is when `sys.stdout.isatty()` is. Any other stdout is a log
something keeps (the journal under `systemd`, the launchd `gateway.log` file,
the Desktop supervisor's log, the `gateway.log` of `_spawn_detached_gateway`),
and whoever reads the log inside the link's click window can redeem it for a
dashboard session. That boot prints every URL
without its query string (`with_token=False`), followed by
`Sign in:   run kirocrew token for a sign-in link`.

- The test is stdout's terminal state, not a service marker. `JOURNAL_STREAM`
  and `INVOCATION_ID` pass to every descendant of a unit, a terminal emulator
  that a user session runs as a unit included, so keying on them could strip
  the link from a real terminal, and no service launcher hands the gateway a
  terminal.
- Auto-open is skipped on a headless remote session (SSH or SSM, no `DISPLAY` or
  `WAYLAND_DISPLAY`, not macOS; `urls.is_remote_session`) and the boot prints a
  skip line instead. The signed-out sign-in screen and the login install shape
  (`auth.shape.detect_shape`) read the same `is_remote_session`.
- A stdout that is absent (`pythonw`) or has no `isatty` counts as not a
  terminal.
- Browser auto-open still gets the link directly: the link is what signs the
  opened browser in with no step from the user. On Linux that puts it in the
  launcher's process arguments, an accepted residual bounded by the link window
  ([dashboard-token-auth.md](dashboard-token-auth.md#link-re-exchange-is-deliberately-allowed-the-link-is-not-single-use)). When the browser takes
  longer than 5 s to open, `start_announcement.open_in_browser` prints a URL to open by hand,
  and that print follows the same one decision (`print_link`): the link on a
  terminal, the bare URL on any other stdout. A generated unit or plist passes
  `--no-open`, so nothing opens there. `dashboard.auto_open_browser` defaults to
  on, and `_spawn_detached_gateway` repeats the `--no-open` of the gateway it
  replaces.
- `kirocrew restart` asks the same question before it prints the restarted
  gateway's link (`_print_token_url`). Off a terminal it mints nothing and
  prints `🔑 Sign in: run kirocrew token for a sign-in link`. Dev Fleet's
  detached restart (`default_detached_spawn`) appends that command's stdout to
  the same `gateway.log` the replacement gateway writes, so neither leaves a
  link there.
- The opt-in `--json-ready` `KIROCREW_READY` line and `kirocrew token` keep
  their token: the caller asked for it.
- A terminal's lines do not change.

Pinned by `test_dashboard_origin.py::TestFormatDashboardUrls`
(`test_without_token_*`: the plain, SSH and proxy forms carry no `token=`, and
the hint is printed; `test_login_link_may_print_only_to_a_terminal`: the check
itself, an absent stdout included),
`test_slack_gateway_run.py::TestBgSessionDashboardBranch::test_the_login_link_is_printed_to_a_terminal_only`
(a real boot whose browser open times out prints the link twice to a terminal
stdout, in the announcement and the fallback, and to any other stdout the bare
URL twice with the hint, while the browser still gets the link) and
`test_cli_token.py::TestPrintTokenUrlOffATerminal` (a restart whose stdout is
a log file prints the hint and sends no mint request).

### Linux gateway heap reclamation

The event-loop heartbeat offers a self-gating maintenance object a tick every
five seconds. At most once every ten minutes on Linux, it reads current RSS
directly from procfs. When RSS is at least 1.5 GiB, it asks glibc
`malloc_trim(0)` to return wholly-free heap pages to the OS and logs reductions
of at least 16 MiB. The probe and allocator call run in a worker thread, after
the dashboard socket has bound, so maintenance cannot delay readiness or block
the event loop. Healthy gateways remain below the threshold and do no
allocator-wide work.

The heartbeat waits at most two seconds for a pass. A timed-out worker keeps the
single in-flight slot until it exits, preventing repeated submissions or a
watchdog-triggering wait when the executor is saturated. Missing `ctypes`,
non-glibc libc, failed current-RSS probes, and rejected trim calls are
best-effort no-ops: reclamation must never stop the liveness heartbeat or make
the gateway unavailable. macOS and Windows are unchanged.

### The gateway runs numpy on one BLAS thread

numpy's bundled OpenBLAS starts its worker pool when the library loads, one
thread per core, and every worker spins for a while after each product. The
gateway's vector scoring is small matrix-vector products run many times, so a
per-core pool keeps one core per worker busy and makes each product slower on
a loaded host. The `gateway` command therefore loads numpy itself
(`numpy_blas_pool.load_numpy_single_threaded`), right after the live-target
re-exec, with `OPENBLAS_NUM_THREADS=1` set for the duration of that import
only. The pool is sized at load, so every later `import numpy` in the process
gets the one-thread pool.

The variable is removed again before anything else runs, so it is not an
environment default: agents, MCP servers and shells the gateway starts do not
inherit it, and a numpy workload a person runs through an agent keeps its own
pool size. The call sits where the process still has one thread and no child,
and before the dispatch imports `cli_server`, whose imports reach numpy
through `dashboard.state`. An operator who sets `OPENBLAS_NUM_THREADS`, `GOTO_NUM_THREADS`
or `OMP_NUM_THREADS` (the three names OpenBLAS reads) keeps that value: the
loader sets nothing, and children inherit the operator's variable as before.
`OMP_NUM_THREADS` is never set here, because the vendored llama.cpp runtime
runs its embedding threads through OpenMP (`libgomp`). The `mcp-*` servers keep
their environment default of one thread. `test/test_gateway_blas_pool.py` runs
the real entry point and pins the thread count, the order and the environment.

### Live-target bootstrap

On the `gateway` command path only, right after the persistence preflight
(`_refuse_unpersistable_data_home`) and before the `--seed` handler:

```python
_refuse_unpersistable_data_home()
live_target_exec = maybe_reexec(sys.argv[1:])
```

The preflight runs `probe_file_persistence` on the data home (created through
`config_dir()` when missing) and, when the home cannot hold files, prints one
`❌ Cannot persist state: …` line (then the ownership notice when another account
owns files there) and exits 1, so a read-only home, a missing home
under a read-only parent or a read-only mount never reaches a traceback. When
no valid `KIROCREW_HOME` chose the home, the line ends with
`(from HOME=<value>; set KIROCREW_HOME to use another folder)` (`USERPROFILE`
on Windows), so `HOME=/` for a non-root container user is named as the cause.
Every other command gets the same line and exit 1 from `main()`'s
`ensure_data_home()` call when the home cannot be created
(`_refuse_uncreatable_data_home`); it adds no probe to them. On
Windows it then exits 1, before `maybe_reexec`, with one `❌ Kiro Crew will not
start on …` line when the home is not the default `~/.kiro/crew`, sits on a local
volume, and its folder is owned by neither this account nor the local
Administrators group or its owner cannot be read
(`data_home_owner.foreign_owner_refusal`); a FAT/exFAT volume (owner `Everyone`,
no DACL) or a network share starts as before. The files inside are not refused:
on the same homes the after-ready warning (`warn_if_data_home_not_owned`) logs
one WARNING per trust-root entry (`data_home_owner.foreign_trust_roots`, the
entries `repair_trust_root_acls` judges) owned by neither this account nor SYSTEM,
Administrators or TrustedInstaller, or whose owner cannot be read, with the same
"move your data" advice, and `kirocrew doctor`'s Windows owner row adds a
non-fatal `⚠️` line naming each one. The start also exits 1 with such a refusal
when `<home>/cron-store` exists and listing it is denied, as a run as administrator
of a build from before that folder named its user leaves it: the line names the
folder, and the next line holds only the command to run once from an elevated
terminal, `icacls "<folder>" /grant "*<SID>:(OI)(CI)F" /T`
(`data_home_owner.locked_cron_store_refusal`). Without it the cron service's first
read raised access denied, or, with the layout marker gone, the marker write
waited without end. A missing folder starts as before.

`maybe_reexec` reads the live-target pointer (`config_dir() / "live_target.json"`)
and, when it names a different checkout, `os.execve`s into that checkout's own
`kirocrew` binary. Windows has no exec (CPython's `os.execve` there spawns the
target and ends the caller with status 0), so on Windows it runs the target as a
child with the same argv, env and standard streams, waits through Ctrl+C, and exits with the
child's status; the pid a restart records is then the wrapper's, not that of the
process that binds the port. This runs before anything but the preflight's probe file (removed
before it returns) is written to `$KIROCREW_HOME`,
before the gateway lock is acquired, and before any socket is bound — so exec'ing
away leaves nothing half-done. It is **fail-safe**: an absent, unreadable,
malformed, or stale pointer (missing binary, or same image already running), or
one naming a checkout it cannot stat, causes the function to return, and the
currently-installed build boots normally. A bad pointer can never leave the
host with no gateway. With the `KIROCREW_LIVE_EXECED` marker already in env it
returns too, without reading the pointer: this process is the image the exec
started. The exec'd image removes the marker from its own environment
as it returns, so any gateway it later starts or re-execs into (an in-app restart,
or the replacement of a detached `kirocrew restart`, which is how Dev Fleet's
foreground Make live restarts) reads the pointer again instead of booting the
image that restarted it. Popping it is also how that image knows it was handed
over: `maybe_reexec` returns True there (False in every other case), and the
gateway logs `live target in use; handed over by exec` at INFO right after it
takes the gateway lock and rotates `gateway.log`, so the line lands in this
boot's log. Like every INFO line it shows only at `agent.log_level` INFO or
lower; the default WARNING drops it. The executed path stays on stderr only,
written by the launching image before the exec.

Gateway only — a plain CLI invocation (`kirocrew doctor`, `kirocrew chat`, etc.)
keeps running the install the user typed, not a worktree someone made live.

## Environment Variables

| Variable | Purpose |
|----------|---------|
| `KIROCREW_HOME` | Override config/data directory (default `~/.kiro/crew`) |
| `KIROCREW_PORT` | Override dashboard port (default `5476`, validated as int at CLI startup) |
| `KIROCREW_PROJECT_DIR` | Override agent config/skills directory |
| `KIROCREW_WORKSPACE` | Override workspace root directory |

For local dev:
- **macOS/Linux**: `bin/kirocrew` (POSIX shell wrapper); `source setup.sh` adds `bin/` to PATH

The wrapper sets `KIROCREW_PROJECT_DIR` and routes to the right runtime based on install type:

- **One-liner install** (`install.sh` clones the repo into `~/.kirocrew-app/`): if a sibling `.venv/bin/kirocrew` exists, the wrapper execs it directly.
- **pip editable install** (`pip install -e .`): the console_scripts entry point resolves directly.

## Setup Scripts (First-Time Bootstrap)

`setup.sh` (macOS/Linux) auto-installs all dependencies from scratch using public tooling only.

> **Note:** Windows is not supported.

**Install order:**
1. Node.js (via `ensure-node.sh`)
2. Optional tools (git-lfs, ffmpeg for voice)
3. The optional Claude ACP adapter (`npm i -g`) and the default agent's sign-in
   hint (`kirocrew kas login`)
4. Frontend build (`npm install && npm run build`) and backend build
   (`pip install -e .`), then the built-in KAS engine (`kirocrew kas install`)
5. PATH setup + shell profile persistence
6. `kirocrew setup --agent-only` (install the agent config)

Each step checks if the tool is already installed and skips if present.

## Doctor Checks

The list below is an index of what doctor checks, not its print order; the print
order is the one `test_cli_doctor_refactor_report.py` freezes.

1. `kiro-cli` binary in PATH. With KAS selected for a configured role and Kiro CLI for none (`agent_sdk.kas_bundle.kas_selected_for_a_role()`; every KAS spawn runs Kiro Crew's own engine, `acp/kas_route.py`, so a Claude main beside KAS crewmates gets the same rows and the KAS backend section) an absent kiro-cli is `⏭ not installed; not needed` with no install hint, and not an issue unless the Bot role is on Kiro CLI (below), because nothing else on that route spawns it; the engine the route runs is reported in the **KAS backend** section (`_report_kas_bundle`: version, `pin:` against this release's `KAS_PIN_VERSION` -- `⚠️` only when `KIROCREW_KAS_VERSION` picked another, other installed versions listed for rollback -- the `install.json` path and its two entry points, the spawn argv, the vault as the only auth owner with Crew's own sign-in remedy). A pinned engine not on disk yet is a `⚠` row; on the automatic switch it is not an issue when this host can run the pin the gateway installs at the first chat (`backend_install._engine_installable_here`; an offline host still fails then), and with `agent.kas_bundle` on it stays one. The per-harness `kas auth:` row (`doctor_checks/agents._doctor_agent_auth`) follows the same route: the vault's state decides it and it never falls through to the kiro-cli store, so a bundle host without kiro-cli reads `⏹ Kiro Crew vault; not signed in` plus that remedy rather than `could not check`. Under `agent.kas_api_key_sign_in` with an empty vault and `KIRO_API_KEY` set (`auth.bridge.api_key_sign_in_applies`, [kas-auth.md](kas-auth.md)) both rows name the key instead: `auth owner:  KIRO_API_KEY (agent.kas_api_key_sign_in; no Kiro Crew sign-in)` and `kas auth:    ✅ KIRO_API_KEY (agent.kas_api_key_sign_in)`, with no sign-in remedy. The relay route keeps every kiro-cli row unchanged. On any route, a host with no kiro-cli gets `⏭ kiro-cli's own sign-in; kiro-cli not installed` on the `kiro auth:` row, with no remedy: there is no kiro-cli to ask, and the `kiro-cli` row already reports the install. Where nothing runs kiro-cli (`crewmate_harness.kiro_cli_outside_installation`, [acp-client.md](acp-client.md) § KAS bundle route) an installed kiro-cli is not asked either: the row reads `⏭ kiro-cli's own sign-in; not checked (no selected harness runs kiro-cli)` and no `whoami` runs. Whatever the route, an absent kiro-cli is `❌ not found (a selected backend runs it)` and the `kiro-cli not found` issue when the Kiro CLI backend is selected for the main or the Bot role (`cli_doctor._selected_roles_run_kiro_cli`), because every session on that role fails to spawn; off the bundle route it is otherwise `⏭ not found` with the install hint. Relay KAS does not count: with no kiro-cli its spawn takes Crew's own engine (`acp/kas_route.py`).
2. **Node.js**: `node` on PATH at or above `MIN_NODE_VERSION` (22.12.0, `constants.py`); below it doctor prints `❌` with the remedy and records the `node` issue, so doctor exits 1. When every configured role (`crewmate_harness.configured_harness_choices`: `agent.acp_backend`, `agent.member_acp_backend`, the harness each Bot runs on, the knowledge extraction pool's pick where it runs and an enabled failover chain) runs KAS on the bundle route, a `node` absent from PATH is `⏭ not on PATH; not needed` naming the installed bundle's own Node version, with no install advice, because the engine spawns the Node its bundle ships; a `node` that is on PATH is still judged against the floor, since other tools run on it, but one below it is a `⚠` naming the bundle's Node and noting that tools run from PATH (MCP servers started with `npx`) may still need the floor, and it is not an issue, since no selected role runs it. A role on a harness whose `ACP_BACKEND_LAUNCH` row sets `ships_native` (OpenCode, goose) and whose binary resolves to an ELF, Mach-O or PE file, its four header bytes read only through `hooks.safe_read_prefix` (which screens a Windows network share before touching it and opens without blocking, so a named pipe reads as empty), also runs no Node from PATH (`cli_doctor._selected_roles_need_path_node`, each harness judged once). When every configured role is one of those or KAS on the bundle route, but not all are KAS, an absent `node` is `⏭ not on PATH; not needed (no selected harness uses Node from PATH)` and a `node` below the floor is a `⚠` with that same reason; both print the PATH-tools note, and neither is an issue. Any other role (a Bot role on Claude's Node adapter, Strands or Copilot behind any launcher), or a native harness whose binary is missing, a script launcher (an npm or pnpm shim, a `.cmd`/`.ps1` wrapper), a file with no native header, or refused by the read gate, spawns on PATH's Node, so then both rows keep their relay form and an old Node stays `❌` and an issue. A native harness whose executable override (`launch.bin_env_var`) is on a Windows network share the read gate would refuse keeps that form too, judged lexically before the resolver stats the override, so doctor opens no connection to that share. The relay route keeps the `⚠ not found` row and its remedy. A `node` whose `node -v` does not run (a non-zero exit, as an official build on a glibc below its floor gives, a hang past 5 s, or a launch failure) is a `⚠️` naming the failure in the kiro-cli row's wording, on either route, and not an issue; `cli_gateway_boot._node_ok` reads such a run (no version printed, a hang, a launch failure) as no usable Node at start-up; a `node -v` that exits 0 with output that does not parse keeps the bare `✅`.
3. Source directory (Kiro Crew checkout) and git repo. A missing `git` binary is an issue only when `derive_capability()` says git updates this install; a wheel updates by re-running its installer, so there it prints `⏭`
4. Agent config installed. A missing `kirocrew.json` prints `⏭` only when `gateway_lock.lock_holder` positively reports that no gateway holds the lock, because the gateway writes the spec at start; a running gateway, or a lock probe that cannot answer, keeps it an issue
5. Config values (provider, model, approval mode, dashboard port), and the credentials read every channel row uses. A denied read is a `⏭ skipped — … is not readable from this shell` row when `confinement._doctor_vantage_confined` says doctor runs inside a sandbox, and an issue otherwise. Inside a sandbox a SUCCESSFUL read that found nothing beyond the environment's values gets the same skip row: the agent sandbox masks `.env` with an empty stand-in, so such a read is no evidence that a credential is absent. A read that found keys of its own came from a real file (a sandbox that does not mask it) and is reported as read. With either skip the binding carries `creds_unreadable`, and a channel whose credential is absent prints `credentials ⏭ unknown` instead of `enabled but missing` for it
6. **MCP tools**: `@kirocrew-cron` and `@kirocrew-core` in `tools`, `allowedTools`, and `mcpServers` — auto-fixes missing entries, except from an instance that must not own the shared agent home (`_decline_shared_agent_home`), which writes nothing and reports the skipped repairs and any ceiling-forbidden grant as issues
7. **Python environment**: verifies the running interpreter (the venv interpreter for a `pip install -e .` install) and that the gateway's core dependencies (`websockets`, `slack_sdk`, `aiohttp`) import; the supported interpreter floor is `pyproject.toml`'s `requires-python`. Every install command this step prints names the RUNNING interpreter and is gated the same way as step 8's (`extras.pip_install_command_for` behind `extras.pip_install_channel_available`), because each one is for a module this process imports, so a bare `pip` can resolve to an interpreter the gateway never imports from. The `sqlite fts5` remedy is the one place the gate hides only part of the message: the pip command is withheld where it cannot run, while "use a Python whose SQLite was built with FTS5" always prints, since that is the only remaining fix in exactly those environments. That pip command, like the two in `_sqlite_compat.FTS5_UNAVAILABLE_HINT`, installs `_sqlite_compat.PYSQLITE3_REQUIREMENT`, the `pysqlite3-binary` spec `setup.cfg` declares (pinned to it by `test/test_sqlite_compat.py`), never the bare name, which can resolve to a wheel `setup.cfg` excludes. The `import path` row reports whether the standard library resolves from the interpreter's own tree: `stdlib_shadow.find_shadowed_stdlib()` locates each probed stdlib name with `find_spec` (never an import) and reports one that a launch-directory, `PYTHONPATH` or site-packages entry supplied — a `~/concurrent/` directory in the home the service unit runs from, an unpacked backport on `PYTHONPATH`, a stdlib-named pip package. A shadow IS an issue and names the module, the resolved file and the `sys.path` entry with its class, because the failure it otherwise produces is a `TypeError` from deep inside asyncio with nothing pointing at the directory. The same probe runs at both process entries (`python -m kiro_crew` and the `kirocrew` console script) BEFORE the CLI is imported and refuses to start with exit 2 on a shadow, so doctor normally reaches this row only clean; the row then says whether the launch entry is on `sys.path` at all (`-P` / `PYTHONSAFEPATH` keeps it off, and every bundled launcher passes `-P`), which is the note that tells an operator why the same stray directory is harmless from one cwd and fatal from another. Detection is fail-closed towards "not shadowed": an entry the classifier does not recognise as one of those three roots is never reported, so an unusual layout can only escape the check, never be refused by it. The `tz data` row reads the timezone rules behaviourally, because a system zoneinfo tree exposes no version the stdlib can read: it resolves America/Vancouver (a sample zone, named as one on the row, never the configured zone) with `ZoneInfo.no_cache` at a December 2026 instant, where IANA tzdb 2026b and later give UTC-7 and older data gives UTC-8. Older data is an issue (cron expressions and clock-time `at_time` values in that zone resolve an hour late, and nothing else notices, since every zone name still resolves); missing data is an issue too. The remedy names the data source in use: a zone file on `zoneinfo.TZPATH` means the operating system's updates (on Linux, its `tzdata` package), otherwise the `tzdata` Python package (`setup.cfg` declares `tzdata>=2026.2` on every platform, the first release built from 2026b), and it ends with a gateway restart because a running gateway keeps every zone it already loaded. On Windows only, a `long paths` row reads `LongPathsEnabled` under `HKLM\SYSTEM\CurrentControlSet\Control\FileSystem` (a missing value reads as 0, the Windows default). At a DWORD of 1 the row is clean; the reader keeps the registry type, because a QWORD of 1 reads back as the same int while Windows reads only a DWORD. Any other value, a string or a QWORD of 1 (shown as `1, not a DWORD`) included, is a warning that shows the value as read, never an issue, because the default setting is not a fault this install made: it says a file whose full path passes 259 characters can fail to open or read as missing, prints the administrator PowerShell command that sets the value to 1, and says the fix is partial, since Windows lifts the limit only for a program whose manifest opts in. Python 3.6 and later from python.org does. Other programs may still stop at 259 characters, and git also needs its own `core.longpaths`. A value it cannot read, or a Python without `winreg`, is a warning that says so. The row is absent off Windows
8. **Vector memory (in-process embeddings)**: vendored llama-cpp-python runtime importable, embedding model file present (downloads in background on gateway start; when absent, a light HTTPS-reachability probe of the resolved model URL runs); embeddings are always-on (`embeddings:  ✅ always-on`). With `memory.embedding_provider: "ollama_http"` (`embeddings.ollama_backend_selected()`) neither the runtime nor the model file is used, so the section keeps its title but loads, judges and fetches neither: its `runtime:` and `model:` rows print `⏹ not used: memory.embedding_provider is ollama_http`, no `lib path:` note is printed, no `embedding runtime` or custom-model issue is counted and no model URL is probed. It says nothing about the Ollama server itself, which a refused config or a down server leaves without vectors. On platforms with no vendored native libs (`_platform_libs_dirname()` returns None, e.g. linux/armv7l or win32/arm64 — Intel Macs are supported via `macos_x86_64`), the runtime line reports `⏹ unsupported platform … — memory uses keyword search` and is NOT counted as an issue (designed degradation per `embeddings_native.py`); only a load failure on a supported platform flags `embedding runtime`. When that failure is an INCOMPLETE shipped payload, doctor additionally names the absent files (`Missing native libs for <platform>: …`, from `embeddings.verify_vendored_libs()`) and says it is a packaging defect rather than an unsupported platform — the two are indistinguishable in ctypes' own `Shared library with base name 'llama' not found`, which reads as an architecture problem and misdirects diagnosis. When `LLAMA_CPP_LIB_PATH` holds an operator override (`embeddings.operator_lib_path_override()` — set, non-empty, and not shaped like a Kiro Crew install's bundled directory), doctor reports THAT directory as the thing to check instead (mirroring the loader's exemption): the libs load from there, so blaming the bundled tree would send the operator to reinstall a package they are deliberately not loading from. Any other refusal (a CPU feature the bundled runtime needs, the missing Visual C++ runtime, an import failure) is named under the row with the loader's own WARNING text, which doctor holds for that one `_load_llama_class()` call; the loader still returns only `None`. Under an `agent.log_level` of `ERROR`, which would drop that WARNING before it is made, doctor lets the loader's logger make it for this buffer alone, so no log gains the line. A bundled-shaped value is one inherited from another Kiro Crew process, so the entry prelude removes and records it before any thread or child exists. Doctor reports the bundled tree and adds a `lib path:` note naming the value (likewise for an empty value) with the remedy "point it at a directory of your own" — a note, never an issue. It reads the live environment first and falls back to `dropped_inherited_lib_path()` when the prelude has already removed the variable; a process that skips the prelude leaves the value in the environment, where the loader ignores it without writing the environment. A `faiss:` line reports whether the optional FAISS accelerator is importable — never an issue on any platform (episodic recall falls back to the stdlib cosine scan); when absent it suggests installing `faiss-cpu` and prints an `Install:` line naming the RUNNING interpreter (`extras.pip_install_command_for`), because a bare `pip` on a packaged or minimal install resolves to an interpreter the gateway never imports from, so the wheel lands out of reach and the next run repeats the same advice. That line is printed only where the command can actually run (`extras.pip_install_channel_available`, shared with the dashboard's install card): on the bundled desktop interpreter, on an interpreter with no `pip` module, and on a PEP 668 externally-managed interpreter outside a venv, doctor names no command at all, because a pip install into the code-signed bundle breaks later launches and is discarded on the next app update
9. **Speech-to-Text (optional)**: recognizer, selected model and audio-decoder presence when STT is enabled. Supported desktop releases bundle and build-gate the recognizer plus the pinned audio-only FFmpeg executable; a missing decoder there is a corrupt payload whose remedy is reinstalling Kiro Crew, never Homebrew/Winget/Apt. The macOS Intel release bundles no decoder, so `stt.decoder.bundle_carries_decoder()` is false there and doctor prints the `brew install ffmpeg` hint a source install gets. Source installs use the `voice` extra for the recognizer and a fixed system FFmpeg path for compressed audio. STT is enabled by default and a CLI or source install does not pull in the voice extra or a system FFmpeg, so a recognizer that is not installed (`stt_extra_missing`, `stt_no_wheel_for_platform`) or a missing decoder there is a non-fatal `⚠️` note with its install hint (the `stt_no_wheel_for_platform` note names another provider or turning voice off first, and the source build for a pip install) and does not change doctor's exit code. A recognizer that is installed but cannot import, load or run on this CPU stays an issue on macOS/Linux. Only a macOS/Linux desktop release whose payload ships both parts (`bundle_carries_decoder()`) treats a missing one as an issue, because that is a damaged install. On macOS, a decoder not found from a confined shell (`confinement._doctor_vantage_confined()`, an agent's shell included) is a `⏭ not checkable from this shell` row that is never an issue: every macOS decoder but a fixed system one runs from a snapshot staged under the agent-denied `run/` root, so there a miss cannot be told apart from the sandbox's denial, and the row says to run `kirocrew doctor` from the user's own terminal. Linux stages into a memfd, so a miss there keeps its verdict. Windows keeps the non-fatal `⚠️` marker in every case.
10. Slack credentials (optional)
11. **Discord (optional)**: the channel's enabled flag, whether a bot token is present (never any part of its value), the three allow-lists, the privileged Message Content intent, the live connection (`GET /api/discord/config`, read as the owner through `cli_server._owner_get` like the relay-keys row: a one-minute owner token over the peer-proven loopback transport, which ignores any configured proxy; only `connected` and `connect_error` are kept), and the install URL. Blocking issues are enabled-without-a-token, an empty `discord.allowed_user_ids` (the transport fails closed, so every message is denied while it is empty), a thread or channel allow-list with Message Content OFF, and a reachable gateway whose Discord connection recorded a `connect_error`. The intent state comes from `discord/intent_probe.py`: one read-only `GET /oauth2/applications/@me` that decodes Discord's application-flags bitfield as a tri-state per intent PAIR (`enabled` / `limited` / `disabled`, since a limited grant still delivers the data) and degrades to `unknown` on any failure rather than aborting the report. Granted-but-unused Server Members / Presence intents are hardening notes, never issues. The install URL comes from `discord/install_url.py`, the OAuth-authorize analogue of Slack's app manifest: named permission bits OR'd to `309237711936` for a thread-capable install (the number [`discord-integration.md`](../../../src/kiro_crew/docs/discord-integration.md) publishes), and none at all for the recommended DM-only install
12. **WhatsApp (optional)**: printed whether or not the channel is enabled, because a channel that is invisible in the preflight is the failure this section exists to catch. When enabled it reports the optional `neonize` extra, checked with `find_spec` and never imported (importing it loads a ~19 MB ctypes CDLL plus protobuf descriptors, and a health check must not initialize the subsystem it inspects, nor construct a client), and whether the linked-device session store at `<data home>/whatsapp/session.db` holds a paired device, resolved from the same expression the channel opens it with so the two can never describe different files. "Paired" means the store has the device row whatsmeow writes on a successful pairing, read through a read-only sqlite open by `store_has_paired_device()`, the check the channel and `kirocrew setup` also use: the gateway creates the store on its first start, before any pairing, so a file on disk is not a pairing. A store that exists with no device row is the same `⚠️` "not paired yet" note as an absent one, and a store sqlite cannot read is a `could not read the session store` note, never an issue. A missing extra IS an issue: the channel is enabled, cannot start, and the fix is one offline `pip install`. An absent store is a `⚠️` note and never an issue, because pairing is a QR scan served BY the running gateway, so failing here would break the documented `kirocrew doctor && kirocrew gateway` chain at the one moment the operator has to start the gateway to make progress. A store the host refuses to `stat` (the macOS agent sandbox hides `whatsapp/` that way, and so does a folder this user lacks permission on) is a `could not check the session store (<reason>)` note naming the path, also never an issue. The Linux agent sandbox binds one of its own stand-ins (a source the launcher names `kirocrew_sb_<pid>_<suffix>`) over `whatsapp/` instead, so there an absent store whose visible mount in `/proc/self/mountinfo` is that stand-in is the same note with the reason `hidden from this shell`, not "not paired yet": a never-paired channel checked from that shell reads the same, and doctor from the operator's own terminal tells the two apart. The check is the one the cron vault uses for its own stand-in (`cron_script._vault_is_masked`). Confinement evidence alone is not enough: a shell in the agents cgroup slice with the sandbox off masks nothing, so there, over a plain folder or under a mount of the operator's own (even from a folder whose name only shares that prefix), an absent store is still "not paired yet". Only when the mount table cannot be read does a confined Linux shell read as masked, since it cannot prove the folder is real. The probe is `render._probe_file`, shared with the Credentials section's `~/.aws` check, because `Path.exists()` raises that refusal on Python 3.12 and 3.13, which ended the report, and returns `False` on 3.14, which told a paired operator to pair again. `kirocrew setup --whatsapp` reads the store with the same probe and the same stand-in check, so from such a shell its WhatsApp step prints `Could not check the session store (<reason>)` and names the path instead of `Not paired yet`; only a refused `stat` adds the ownership-and-permissions hint. Group membership is not knowable offline, so the section reports the configured count and the gateway logs the unmatched JIDs on connect
13. kiro-cli connectivity (`kiro-cli --version`, 5 s; on timeout the launched tree is killed, so a `.cmd` or exe shim's child cannot hold the row past it on Windows). A version that parses is followed by the tested range (`KIRO_CLI_TESTED_RANGE`); when a selected role runs KAS through kiro-cli's relay, by a `KAS engine:` row naming the engine that kiro-cli unpacked for it (a disk read, printed as its parsed numbers, `version not read` when there is none; when kiro-cli holds several extracts for one version the row names the oldest, as the relay spawn's own read does); and, outside the range, by a `⚠` row carrying the notice a new chat shows (`untested_version_issue`). Doctor reads all three through `agent_sdk.kiro_cli_release`. That row is a warning, never an issue: sessions still start on such a release. A version that does not parse keeps the bare row. On the KAS bundle route the row is `engine:` instead -- the installed engine's version and Node (`agent_sdk.kas_bundle.installed_engine_label()`, the same spelling the diagnostics bundle's `versions.txt` `kas_engine:` line uses) -- and kiro-cli is not spawned, present or not. Off that route the launcher is asked only when a selected role runs Kiro CLI (`_selected_roles_run_kiro_cli`); an installed one no role runs reads `⏭  not probed (no selected backend runs it)` and is never spawned, so a stale launcher that hangs cannot hold doctor for the timeout.
14. Gateway running status. The `gateway:` row probes `GET /api/status` through `loopback_http.loopback_urlopen`, so a configured proxy cannot divert it. When the gateway answers, a `running:` row prints the version the gateway process serves next to the on-disk version, `live_target.selected_version()`: the same reading `kirocrew status` prints on its `Version:` line, so the two commands never disagree (the pinned Dev Fleet checkout when one is set, else the installed package read from disk). The running version comes from token-exempt `GET /api/health`, read through `loopback_http.loopback_urlopen` so a configured proxy cannot divert it, whose `version` field `handlers.core._liveness_payload` adds for a direct-local caller with a served `Host` (the doctor's `127.0.0.1:<port>` request); `/api/status` cannot supply it because it requires the dashboard token. A mismatch is an issue (`gateway restart needed`) with `kirocrew restart` as the remedy; an absent or unreadable `version` on either side prints that side as unknown and is not an issue. On a remote shell (SSH, or Session Manager as `urls.is_ssm_session` finds it) a `💡 Remote access` hint follows (`services._doctor_remote_access_hint`), by the boot line's rule (`urls.format_dashboard_urls`): `ssh -N` (`urls.ssh_forward_args`) to the `SSH_CONNECTION` server address when it is globally routable, otherwise to a placeholder with `(this machine calls itself ...)` beside it, and on a Session Manager shell with no SSH variables also the port-forward document line
15. **Loop-stall crash dump attribution**: when a dump with thread stacks is less than 7 days old, the section prints the wedged main-thread frames (`crash_dump_store._wedged_thread_block`: faulthandler's own block (`Current thread` or `Thread`) for the same thread as the watchdog's `Loop thread` block, else the `Loop thread` block, else a `Current thread` block, else the last block; when faulthandler cut the dump at its 100-thread limit and neither marker is there, it prints that the event-loop thread is not in the dump instead of naming the 100th thread, and the boot replay opens with the same line) and then an `attribution:` block from `stall_attribution.attribute_dump(dump, config_dir())`, read from disk with no gateway involved: the surface the loop was serving (named by the OUTERMOST recognised frame of the wedged stack, so a cron turn that passes through the Slack gateway module still reads as `cron`), the gate frame when the stall is inside the permission gate, and — for a cron surface — the job, joined by PID to the in-flight markers under `<data home>/cron-running/` (`cron_inflight`: written when a run starts executing, cleared on every `finally`, so a surviving marker whose PID is dead is a run a hard exit interrupted). Markers are counted per JOB, not per file (the newest start is kept for each job): markers of exactly one job matching the dump's `# PID:` name that job and yield `recommended: kirocrew cron pause <id>` plus the job's current pause state from `crons.json` (`job_pause_state_from_disk`); markers of several jobs list the candidates and say one cannot be named; none says so; a non-cron surface is named and implicates no job. Every line is evidence or the one action it supports — the check never guesses a job. An attributed job is also added to the issues summary, unless the dump is **superseded** (below).

    A dump is *superseded* when a later LOCAL session's own pre-created, still-header-only file sits after it (`crash_dump_store.dump_superseded`): that session started and has not wedged, so the stall describes a past incident rather than the running gateway. A superseded dump prints its stacks and attribution unchanged and adds one line saying a later session started after it, but contributes NOTHING to the issues summary — neither the dump line nor an attributed job — so one stall stops producing a `❌ Fix these issues` verdict for the following week on a gateway that has been healthy since. Ordering alone does not decide it, because the shipped `Restart=always` unit replaces a wedged gateway within seconds and its successor's header file would supersede every stall almost immediately: the downgrade additionally requires the stall to be at least `_STALL_CURRENT_SECS` (24 h) old and to be the ONLY stack-bearing dump on record (`dumps_with_stacks() < 2`), so a recent stall and a repeating wedge both stay current faults. A successor counts only when it is readable, header-only, and names this PID domain — a newer dump carrying stacks is a second stall, and a shared data home's foreign-domain file says nothing about a local restart.

    Below the stacks, an `unclean:` row counts the header-only dumps whose gateway is confirmed dead and left no clean-exit marker although its header says its build writes one (`crash_dump_store.unexplained_exits`) and names the newest with how long ago it started: a gateway that ended with neither a stall dump nor an orderly shutdown, killed or crashed without the stall alarm firing. It is information only and adds nothing to the issues summary, because a hard kill is an ordinary way to end a gateway; the startup sweep keeps such dumps for this row.
16. **Cron job health**: names cron jobs that auto-paused after repeated failures (`Fix: kirocrew cron resume <id>`) and jobs whose last run errored while still scheduled (`Fix: kirocrew cron trigger <id>`), with an aggregate count each and the named list capped at 5 plus a `+N more` tail. Read-only — doctor never resumes or triggers a job, because an auto-pause after the job's `auto_pause_limit()` consecutive failures (default 5, `0` = never) is usually load-bearing and lifting it silently would hide the problem the run is meant to find. The scan is `cron.unhealthy_jobs_from_disk()`, which builds each record into the job the scheduler would load (`_job_from_record`) and asks `CronJob.health()`, the same test `kirocrew cron list` applies to each loaded job, so the two commands name the same failing jobs (`test/test_cron_list_failing_jobs.py`). It reads `crons.json` directly rather than via the gateway API: the dashboard's per-job `err` badge and the gateway's hourly failure re-alert both run inside the gateway, so neither can report a wedged one, and that out-of-process property is the point of this check. A job the user paused explicitly is never reported (only `auto_paused` is a health signal, and both flags can be set at once since pausing an auto-paused job preserves `auto_paused`). A one-shot its own run parked is stored with the same flags, but without the `user_pause_requested` marker a user's own pause writes and with the `last_run_ts` its run stamped (`_record_parked_by_run`), so it is not a user pause: a failed one is reported as errored, and the stall attribution calls it `parked after its one-shot run`. Silent on a healthy store and on a fresh install with no `crons.json`. A store that EXISTS but yields no readable job list — unparseable, non-UTF-8, wrong shape, or holding no usable record — is reported instead, because the scheduler can load nothing from it and every job has stopped; reporting that as a clean bill of health would reproduce the silence this check exists to break. Before either, the section names every copy gateway startup moved aside (`cron.cron_store_quarantine_copies()`, the `crons.json.corrupt-<stamp>` files under `cron-history/quarantine/`) as a `quarantine:` row with the restore steps (fix the copy, `kirocrew stop`, move it back over `crons.json`, which replaces tasks added since, start again), and counts it as an issue. No corruption aborts the run
17. **Pod user-bus reachability (optional)**: on Linux, runs the same `systemctl --user is-system-running` probe used by `runtime.require_backend()` at pod verb entry. Low-level unit queries do not re-run the probe. Probe and unit operations resolve `systemctl` through `platform_compat.trusted_system_bin()` and spawn only that absolute path; a PATH executable is ignored, and no trusted executable is an unclassified fail-closed error. A provably absent bus address returns no user session bus without spawning systemctl; this pre-spawn check is the only source of backend absence. Every spawned failure is an unclassified operational error except a positive permission-denied match, which reports sandboxed away. Neither may become `PodBackendAbsent`. The row retains any raw systemctl diagnostic. Permission denied names a generic outer sandbox and tells the operator to run pod commands from a host shell. The check is advisory and never changes doctor's exit code because pods are an optional development feature. On macOS, Windows, or a host without `systemctl`, the row is not applicable. Before the probe, doctor asks the SYSTEM manager whether `user@<uid>.service` can load (`runtime.user_manager_unit`: `systemctl show --property=LoadState`, no user bus); `not-found` or `masked` makes the row not applicable with the `./dev-backend.sh` remedy, and only when that call cannot answer does a walk of systemd's documented load path decide.
18. **Live-target pointer (Linux only, silent when fit)**: reports a `live_target.json` that will make the launcher REFUSE every agent spawn — a symlink (dangling or resolving), a non-regular file, or a second hard link. `sandbox._materialize_live_target_mask_target` is fail-closed on those shapes because a bind mask covers a NAME rather than an inode, so any of them leaves a writable path to the bytes the gateway `execve`s into inside every agent namespace (the full contract is in [security](security.md), *Live-target pointer*). This section exists because that refusal is correct but arrives too late and in the wrong place: the operator's only notice was a failed spawn plus a `logger.warning` in the gateway log, and the shapes are ORDINARY operation for something else on the host — `cp -al`, rsnapshot and other hard-link snapshot tools raise link counts on config files, and a dotfile manager may keep the pointer as a link into its own tree — so nobody did anything wrong and the first symptom is that every agent stops starting. The read is `sandbox.live_target_pointer_unfitness()`, which classifies the pointer the way a spawn would WITHOUT spawning, and doctor prints that function's own sentence rather than a paraphrase, so an operator who sees this line and later hits the refusal reads one diagnosis instead of two (pinned by the drift guard in `test_live_target_pointer_visibility.py`). An unfit pointer IS an issue and changes doctor's exit code — but only on a host that actually confines a spawn: `_materialize_live_target_mask_target` runs on the launcher path, which `wrap_argv` reaches only when it WRAPS the child, so on a host that hands back an unwrapped command the pointer is unfit and NOTHING is currently refused. The question is asked with `sandbox.credential_mask_applies`, which lives beside those branches so a caller whose argument depends on the mask cannot drift from them, and which counts BOTH unwrapped outcomes — the `off` tier and a host with no available backend — where reading the configured mode alone sees only the first. Doctor still reports the pointer there, as a latent outage that begins the moment the host starts confining spawns, but drops the "spawns will be REFUSED" wording, says only that this pointer is not what stops a spawn here and points at the *Sandbox* section for whether agents start at all — the predicate answers False for a host that hands the command over unwrapped AND for one with no backend, which may be refusing every spawn for its own reason, so claiming "nothing is refused" would be a second false statement in place of the first — and does not count it as an issue; claiming a current outage there would be the same false promise as reporting this on macOS, and confinement is simply the second axis of that one rule. A predicate this process cannot evaluate fails towards reporting the refusal. A probe that itself fails reports `could not check` and is not an issue, because doctor must not turn its own failure into a verdict about the host — that includes a pointer that EXISTS but cannot be `lstat`'d, whose `OSError` propagates out of the probe rather than reading as fit, so an unclassifiable pointer is never rendered as silence the operator would read as a clean bill of health. Every value doctor prints in this section is terminal-escaped by the formatter that built it (see [security](security.md), *Live-target pointer*), because a symlink target is attacker-chosen bytes. Linux only: a macOS Seatbelt profile denies by path rule and needs no mount target, so naming it there would promise a spawn outage that cannot happen. Absent is fit — the launcher publishes the absent-equivalent stub for it.
19. **Masked credential leaves (Linux and macOS, silent when clean)**: reports a masked leaf whose bytes are a credential and which carries a second HARD LINK, because the launcher refuses every agent spawn on that shape — a mask binds a PATH rather than an inode, so the second name reaches the same bytes unmasked for reading and for writing (the full contract is in [security](security.md), *the masked-leaf alias pass*). It exists for the same reason as the *Live-target pointer* section above and answers the same objection: `cp -al`, rsnapshot and other hard-link snapshot tools raise link counts on files in the home as ordinary operation, so the condition arrives without anybody doing anything wrong and the first symptom is that agents stop starting. The read is `sandbox.masked_credential_leaf_aliases()`, which stats the leaves without spawning and reports a data home it cannot resolve as nothing rather than as a fault. A leaf whose every other name was LOCATED is masked for each spawn and nothing is refused, so doctor prints the `find -samefile` remedy alone (`sandbox._masked_leaf_alias_search_hint`); a leaf with a name the pass could not locate is the one a spawn refuses on, and doctor prints that leaf's own refusal sentence from `sandbox._masked_leaf_multilink_detail` rather than a paraphrase, so an operator who reads this line and later meets the refusal reads one diagnosis instead of two. Both go through `_print_wrapped` with the leaf's path and the data home it was found under kept whole, so neither path in the remedy is split across lines, even when the data home holds a space. An aliased leaf IS an issue and changes doctor's exit code only on a host that actually confines a spawn (`sandbox.credential_mask_applies`, which counts both unwrapped outcomes — the `off` tier and a host with no backend — exactly as the pointer's section does) AND only for an unlocated name in the live data home; elsewhere it is reported as a latent outage that begins the moment the host starts confining spawns, without the "will be REFUSED" wording and without counting as an issue. An unreadable mode reports the leaf rather than hiding it. A probe that itself fails prints `could not check` and is not an issue, because doctor must not turn its own failure into a verdict about the host. Linux and macOS, because both launch paths run the refusal: a Seatbelt profile denies by PATH rule, which says nothing about a second hard link to the same inode, so `sandbox_exec_argv` calls the same pass the namespace launcher does and a macOS operator meets the same refusal. Windows has no confining launcher, so the probe is skipped there rather than promising an outage that cannot happen.
20. **Agents directory**: reports the aged orphaned atomic-write temps and stale backups a sweep would reclaim in the shared kiro agents directory, plus the skill-view census (`doctor_checks/resources._doctor_agents_janitor`; see [acp-client](acp-client.md)). Report only: deletion is left to the gateway's boot and hourly sweeps, and backups are counted only when `agent.sweep_agents_backups` is on. The numbered copies kiro-cli keeps of Crew's own specs (`<owned spec>.json.bak.<digits>`, `agents_janitor._OWN_COPY_PATTERN`) are always counted and swept, at any age: a tool that changes every spec at each session start adds one per spec per start, and tens of thousands of them leave the agent engine unable to start an MCP server (`spawn EBADF`). On macOS the same section also counts the `.kiro` subdirectories the agent engine watches in the kiro home (`kas_watch_census.KAS_WATCHED_DIRS`: agents, hooks, powers, prompts, settings, skills, steering, workflows) and warns about any that holds `kas_watch_census.WATCH_ENTRY_WARN` (5,000) or more entries, naming a nested directory only when it holds more than half of the watched root (`_doctor_kas_watched_trees`). The count is incremental and bounded; capped or unreadable counts are lower bounds, suppress majority claims, and produce an inconclusive warning rather than an all-clear. Only regular numbered copies directly in the agents directory resolved by `kiro_agents_dir()` are excluded, because that is the directory the boot janitor actually sweeps; matching workspace files and non-regular entries are counted. On macOS the engine keeps one descriptor per watched entry and cannot spawn a child past `OPEN_MAX` (10,240) descriptors, so a build tree such as a `node_modules` under `~/.kiro/prompts` has the same effect, and a restart does not clear it. Those files are the person's: the row names them and moves nothing. When the census names a watched root rather than a nested directory, the advice is to inspect that root and move only unrelated contents, never the watched root itself. A `spawn EBADF` start failure runs the same census over the kiro home and the session cwd's `.kiro`, and names the largest such directory instead of saying to restart (`acp/session_handle_mcp._spawn_ebadf_hint`). Doctor's all-clear is explicitly limited to the kiro home because it does not inspect a workspace `.kiro`; on other platforms doctor marks this diagnosis not measured and the startup failure keeps the general restart advice because inotify does not consume one process descriptor per watched entry.
21. **Installed skill currency**: names installed skills that are behind the source tree the sync selects for them, edited locally, or unverifiable (`doctor_checks/install._doctor_skill_currency`). It makes no network call, so "behind" means out of step with this install's own source, never with a remote revision. Bytecode caches (`__pycache__`) are left out of that comparison, so a copy synced by a source checkout and checked by an app build of the same sources reads in step. POSIX only; on Windows the check does not run.
22. **Cron script sources (silent when nothing deployed has a source)**: for each `crons/*.py` that an installed skill ships under `scripts/` by the same name, reports whether the deployed copy agrees with that asset, diverged from it, or could not be compared (`doctor_checks/install._doctor_cron_script_sources` over `skills_builtin_provenance.deployed_cron_script_sources`). A deployed script with no asset of its name is left out: most script crons are authored in place, and whether one ought to have a source is not a doctor finding. Divergence is an issue but has no direction, since a stale deploy and a deliberate local edit look the same on disk, so doctor overwrites neither side and the hint says what each side is (the path printed after DIVERGED is the installed skill's copy, whichever installed skill it came from, and the `crons/` file is what the cron runs) rather than naming a copy recipe, which no built-in skill documents. When several skills ship the name, agreement with any of them is in sync. Names and paths print through `_safe_display`.
23. **Hook auto-approve platform scope**: reports whether a name-based auto-approve can be satisfied on this host, read off the same `name_grant.platform_scope_notice` and `name_grant.environment_refusal` helpers `name_grant.name_grant_refusal` consults, so the row cannot describe a posture the check does not hold. Three answers, all printed with the source explanation because the only other trace is a decline line in `gateway.log` per invocation and what a user would have to read to tell the states apart is the source of `name_grant`: `⏹ declined on this host (windows_lookup_not_modelled)` when `platform_scope_notice` names the one Windows host state the model cannot run in — Windows could not report where the user's Documents folder is, so whether a PowerShell profile runs before the command cannot be established, a property of the host and not the user's configuration; `⚠ declined by this environment (<code>)` when `environment_refusal` names an environment state that decides what a name runs, printed with its detail so the user can act on it: on Windows a per-user PowerShell profile present at one of the paths derived from Documents (`inherited_env_can_redefine_programs`; a shell started without `-NoProfile` runs that profile before every command and a function it defines resolves ahead of any program on `PATH`), on every platform an empty or relative `PATH` entry (`search_path_has_a_relative_entry`), and on POSIX an inherited `BASH_ENV` or exported shell function, where the row also names each exported function whose name is a plain shell identifier (the refusal detail names only the family `BASH_FUNC_*`, since it reaches the log and the card, and a name the environment chose with any other character is not printed) and, for `which`, the stock `/etc/profile.d/which2.sh` that exports it into every login shell on RHEL-family systems such as Rocky Linux 9 and Amazon Linux 2023, with `unset -f which` in the shell that starts Kiro Crew as the way out; and `✅ name grants can be satisfied on this platform` otherwise. Both Windows answers are host-level: a session whose engine is one measured to start its shell without loading a profile is refused for neither. Never an issue and never part of the exit code: each fail-closed answer is the intended posture, since the POSIX tokenizer does not preserve a backslash path and `cmd.exe` searches the command's own directory before `PATH`, so resolving names loosely there is the planted-shim attack the refusal exists to stop. The same platform-scope classification bounds the log on the surfaces that consult it: `name_grant.should_log_decline` gates the human-facing warning to once per session, for a code that describes the platform rather than the command, at the agent hook webhook, the dashboard chat runner, `llm_helpers`, the messaging driver, the Slack handler, the shared `tool_permission` ladder that the subagent runner and the task runner go through, and the Slack gateway's reads-mode and heartbeat auto-approve (`slack/gateway_runtime/turn_approvals.py`). `channel` writes no warning line, only the audit row. `name_grant.log_decline` itself writes the SEL audit row for every decline on every surface, because declining is a security decision and only the human-facing line is ever deduplicated.
24. **ACP runtimes (Linux only, advisory)**: how many ACP runtimes are alive, whether the running gateway owns them, and what their backends cost in CPU, so a runtime that outlives its session and keeps a core busy is named in the health pass instead of found with `ps` once the host is overloaded (`doctor_checks/resources._doctor_acp_runtimes`). A runtime is a root `kiro_session_pids.txt` records (`session_pid.tracked_session_roots`), counted only while a process with that pid and the recorded start identity is alive, plus a harness outside every recorded root that the reaper's own report calls untracked (`session_pid._is_untracked_managed_agent_orphan` against both pid files) and that names this data home in `KIROCREW_SPAWN_HOME`, the pairing the leaked-runtime reclaim makes, so a pod's or a second install's runtimes and a user's own `kiro-cli` are left out. An untracked runtime the running gateway is still an ancestor of counts as that gateway's. Its backend is the root plus each path from it down through wrappers into a run of harness processes (`session_pid._cmdline_names_a_harness`): the sandbox launcher and the `kiro-cli`/`kiro-cli-chat` pair, never the tool commands or MCP servers below the harness, so a session running a build does not read as a spinning backend. CPU is the change in each backend's `stat` utime+stime (`ProcStat.cpu_ticks`) across a one-second window, and a process that exits or is replaced inside the window adds nothing. Owner is the running gateway when it recorded the runtime; another live process when the recorder is not the gateway but is still the runtime's ancestor (`kirocrew chat` records its own runtime under its own pid, and asking the tree rather than whether the pid exists keeps a recycled recorder pid from reading as an owner); and nobody when the recorder is not an ancestor, or for an untracked runtime the running gateway does not parent. A backend at or above 25% of a core is named by pid, share, age and owner; one nobody owns is also named on a `no owner:` row, because no turn can be in flight on it. Doctor cannot see whether a turn is in flight on a runtime the running gateway owns, and says so. No command line is printed, since argv can carry a token. The census reads at most 65,536 processes from the host table and walks at most 4,096 per runtime, the tree cap checked at every insertion; anything past either cap is counted on a `read cap:` or `tree cap:` row, and a process a capped walk refused is still recognised as inside its runtime by its parent edges. A `kept scopes:` row then names, by unit, every `kirocrew-rt-*` scope in this install's agent slice or a Shared Crew per-principal slice inside it (the set the scope reaper sweeps) that the reaper keeps for good (`session_scope_reap.kept_scopes`): no member is a tracked pid, it is past the reaper's 600-second floor, and either no agent runtime is left in it or a member is not attributable to this install. Each line gives its age, memory, task count and its `systemctl --user stop <unit>` command; the gateway does not stop these itself (see [session.md §Reaping abandoned agent scopes](session.md#reaping-abandoned-agent-scopes)). Doctor sees no live-provider set, which is why only `kirocrew-rt-*` scopes are judged: a live runtime in one is in the pid files. A directory whose name `sandbox_slice.scope_unit_name` could not have minted is skipped, because the name is printed inside a command. Never an issue and never part of the exit code; an unreadable registry or process table, or a probe that raises, prints a skipped line. Off Linux the row says it was not measured.
25. **Ledgers (advisory)**: one count of every entry `kirocrew ledger-sweep` lists with its default 30-day window (`ledger_sweep.DEFAULT_OLDER_THAN_DAYS`): finished stores plus unreadable, linked or unaddressable stores listed for a human. The `ledgers:` row says the command lists N ledgers (or nothing), without claiming every entry is finished or idle, and names the command to review them (`doctor_checks/workload._doctor_ledger_backlog`). It calls the read-only `ledger_sweep.scan()`, never purges and prints no per-ledger detail, which stays in the dry run. It takes no `issues` list, so a listed ledger never fails doctor, and a ledger root that cannot be read prints one `could not check` row instead of ending the run.
26. **Service launch (advisory)**: the `service runs:` row follows the installed service definition (`service.controller.installed_unit_path`) to the program it finally executes, the first word of the systemd unit file's last `ExecStart=` (an operator's drop-in is not read) or, on macOS, the `exec` target of the launcher the plist's `ProgramArguments[0]` runs, and prints its resolved path (`doctor_checks/install._doctor_service_launch`). A definition whose program is, or leads through, the shared `~/.local/bin/kirocrew` launcher follows whatever a source clone's `install.sh` or `kirocrew setup` repoints it at, so the service runs that clone from its next restart. When the resolved program lies in a Kiro Crew source checkout (a directory with both `.git` and `src/kiro_crew`) and the host also has the managed wheel install (`crew-venv-current/bin/kirocrew`, or the legacy `crew-venv`, from `wheel_engine_layout.managed_venv_layout`), the row warns, names both paths and says to run `service install` with the wheel install's `kirocrew`, or to use Dev Fleet's Make live for a deliberate checkout. A checkout with the Dev Fleet live-target pointer set is reported as one and not warned on, and so is a checkout on a host with no managed wheel install, which is a development host. Silent when no service is installed; a definition whose program cannot be read prints a `could not read` row, and a program that is no longer there prints `⚠ <path> (not found)`. Read-only, never an issue and never part of the exit code.
27. **Agent spec `allowedCommands` (silent when every entry reads)**: when the main or the Bot role runs KAS or claude, where Kiro Crew's own gate answers a spec's `toolsSettings` shell `allowedCommands` and refuses what they do not match under `denyByDefault`, one `allowed cmd:` row per entry its reader (`platform/allowed_commands.py`) refuses, in the user-level specs and the project's, naming the agent, the entry and why (`doctor_checks/agents._doctor_unreadable_allowed_commands`). Each such entry allows nothing, so a scheduled job refuses a command kiro-cli would run; the row is an issue. The agent and the entry are spec text, shown through `_safe_display`. On kiro-cli alone the row is not printed: kiro-cli reads the entries itself.
28. **Managed service (silent when no service is installed)**: the `watchdog:` row says whether the installed definition carries the managed-service marker (`service.controller.installed_service_has_managed_marker`), and one `unit:` row per way a loaded systemd unit lags this build's unit, each naming its scope and remedy (`service.controller.stale_unit_notes`, the lines `kirocrew service status` prints; see Service Management); on macOS the row is the launcher line `service.macos.launcher_notes` gives. A definition without the marker is one issue, and any lagging unit is one more (`doctor_checks/services._doctor_managed_service_policy`). A `restart:` row per scope whose loaded unit's `Restart=` is not `always` warns and names the remedy (`service.controller.restart_policy_notes`) but is not an issue: such a unit runs, it just does not relaunch the gateway after every exit. A `scopes:` row fires only when BOTH systemd scopes hold a unit of ours that is running or enabled (`service.controller.two_scope_unit_note`, the same predicate as the install refusal, applied to each scope; the state `service install` now refuses to create): it names the user unit's file and state, says the two contend for the gateway lock whenever both are started, and prints the same cleanup commands as the install refusal, indented under the row; it is one issue, and nothing is disabled or moved. It never names `kirocrew service uninstall` as the way to keep the user unit: that verb removes our unit in both scopes. A unit in either scope that is disabled and stopped, an unreachable user scope, or one scope alone prints no row.
29. **Agent spec paths**: stats every absolute `command`, path-like arg and path-like env value in each agent spec's `mcpServers` (`doctor_deadpath.doctor_dead_paths`). On Windows an arg or env value is absolute only with a drive letter or a UNC share, on every Python version, so a `cmd /c` switch (`/c`, `/d`, `/s`) is not stat-ed (`provider_check_settings.is_fully_qualified`); a `command` is no switch and is stat-ed when `os.path.isabs` says it is absolute, as before. Two launchers' args resolve elsewhere and are not stat-ed: every arg of the WSL launcher (`wsl`, `wsl.exe`), whose paths are the distro's, and the args a `docker run` or `podman run` (`container run` too) hands its container, whose paths are the container's: those after the image and, before it, the values of `-w`, `--workdir`, `--entrypoint` and a lone `-v`/`--volume` path; the other options' values (`--env-file`) are this host's and are still stat-ed, and an option before the image that the walk's literal tables do not name, other than one `--name=value` arg, leaves every arg stat-ed (`doctor_deadpath._container_side_args`). A dead path in a spec Kiro Crew writes triggers one rebuild and a re-check; a spec the rebuild cleared prints `✅` and is not an issue. A path that survives because the user's own MCP file sets it (the rebuild copies `args` and `env` as written, `--clean` included) is listed once under that file, `~/.kiro/crew/mcp.json`, `~/.kiro/settings/mcp.json` or an edition's provider global, in the rebuild's precedence (`mcp_sources.user_mcp_files`), with the fix: correct the path there, then `kirocrew setup --agent-only`; to drop the server, delete it there, then `kirocrew setup --agent-only --clean`, because a plain rebuild keeps a server its file no longer lists. Each such file is one issue. A surviving path no user file sets keeps the `rebuild did not clear` row and is one issue per spec. The side chat's derived `<agent>--readonly.json` (recognised by its owner marker, `side.md` § Orphaned derived specs are reaped, never by its name) is Kiro Crew's but is not rebuilt: after the managed rebuild, one with a dead path its base does not carry is removed (`side_readonly_spec.remove_stale_readonly_spec`, which re-reads the file and judges the marker and the staleness again before unlinking), prints `✅` and is not an issue, because the next side chat turn writes it again from the current install; one whose dead paths its base still carries is kept and printed as such when that base's row in the same scan carries them, the base's row being the finding; one whose base is a project agent outside the scan is one issue with its rows, naming the base; one a side turn rewrote healthy meanwhile prints `✅`; one the removal refused is one issue. Another tool's spec is report-only and one issue. The settings assistant's `agent_spec_dead_paths` probe reads the same check without the rebuild (a stale derived spec is reported, marked `derived`, and kept) and carries the file in each dead path's `source`.
30. **Codex allowlists (silent when no spec sets one)**: when the main or the Bot role runs Codex, one `allowlists:` row per agent spec, user-level or the project's, whose `toolsSettings` sets the shell `denyByDefault` or the write `fallbackAction: "deny"` (`doctor_checks/agents._doctor_codex_unenforced_allowlists`). Neither Codex nor Kiro Crew's gate applies those lists on a Codex session: Codex is outside `ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS`, because no codex-acp mode makes every shell command and edit raise a permission request. A new chat says so in its session-start notice; scheduled jobs and crewmate workers get none, so the row is an issue. The agent name is spec text, shown through `_safe_display`. Silent once Codex joins that set.
31. **PATH launcher (advisory)**: the `kirocrew CLI:` row (`doctor_checks/install._doctor_path_launcher`) names which install the `kirocrew` on PATH belongs to. For the crew home's `kirocrew-bin\kirocrew.exe` on Windows it reads the interpreter the launcher's `#!` line names and compares it with the running interpreter, printing that interpreter; for the `kirocrew-bin\kirocrew.cmd` fallback, and for a `kirocrew.cmd` beside the `.exe`, which the `.exe` runs instead, it reads the launcher the forwarder names. When that `kirocrew` is a `.cmd` or `.bat` file (on Windows, the `kirocrew.cmd` fallback or one the `.exe` runs), it adds a `launcher kind: batch file` line saying that cmd.exe parses the arguments first: an unquoted `&`, `|` or `^` splits or drops one, and `%NAME%` expands even inside quotes, so such a value goes in a file or on standard input. POSIX output has no such line. With no `kirocrew` on PATH the row is `⏹ not on PATH`, an informational state: on POSIX it says to run `kirocrew setup`, which links the launcher; on Windows, where setup links none, it names the running interpreter's scripts folder on its own unwrapped line as the folder to add to PATH when a `kirocrew.exe` is there, and names no folder and no command when none is or the interpreter is the desktop bundle's.

One flag is a MODE rather than a check and short-circuits before the list above runs, because it does not answer "is this install healthy": `--bundle` collects the redacted diagnostics zip and prints no health report. Where the bundle scrub left the OS login in a member (`diagnostics_login.count_logins`: a login that ends at the home collapse's `_PREFIX_BOUNDARY` but does not start a word of its own, as in `dev-<login>`; never a sibling such as `<login>2` or `<login>.doe`, nor the `<user>` placeholder), `BundleResult.login_residuals` holds the per-member count, and both this command and the issue form's `context` field print one warning naming the total and the members; the member text is left as written. A `KIRO_CHAT_LOG_FILE` the collector refuses because it is a sensitive path (`diagnostics.refused_chat_log_override`) is named on a `left out:` line under the bundle path. It ends with a prefilled `Open a GitHub issue` link whose `version`, `channel` dropdown answer and create-time `channel:` label all come from ONE resolver, `release_channel.provenance()` (shared with the dashboard's Report-a-problem link, which prints the same fields plus the free-form ones): the version is the PUBLIC release version — a repackager's four-part `BUILD_VERSION` stamp such as `0.7.0.5` is folded onto `0.7.0` (`changelog.release_of_build`), while the release pipeline's own spellings (`0.7.0-insider.4`, `0.7.0rc7`, a nightly stamp) are the public identity and stay — and the channel is the lane the build can PROVE from three sources that must agree: the `$KIROCREW_HOME/channel` record when it names a lane, a prerelease marker in the installed distribution's metadata version when it describes the same release (a repackaged insider build keeps its `rc` marker there after the stamp has removed it from `__version__`; PLAIN metadata proves nothing, because the desktop lanes pip-install the checkout and stamp only `__version__`, leaving `pyproject.toml`'s bare version in the dist-info of every lane), and `__version__` itself unless it is a build stamp, which says nothing about its lane. No claim, or claims that disagree (a stable record over a promoted `rc` build, a lane switch not yet updated onto), prefills the form's own `Not sure` and attaches NO `channel:` label, because a create-time label outlives whatever the reporter later picks and a guessed Stable mislabels a packaged insider report. The raw stamp, the distribution version and the record are recorded in the bundle's private `versions.txt` and `manifest.json` instead. `versions.txt` also carries a `version_alignment:` line: in a bundle `--bundle` collects, the running gateway's version from token-exempt `/api/health` (through `doctor_checks.services._running_gateway_version`, the `running:` row's reading, on the port `resolve_client_port` finds) against `live_target.selected_version()`, as the text `cli_server._format_version_line` prints on `kirocrew status`'s `Version:` line (`aligned (<v>)`, `version_skew: the gateway runs <running>, <selected> is selected; restart the gateway to run it`, or `unknown (...)` naming the side it could not read). `/api/health` carries no start time, so only when the two differ is `/api/status` read as the owner (`cli_server._owner_status`, as `kirocrew status` reads it) for the mismatch age (`version_skew for at least <age>: ...`); when that sign-in fails the line has no age, as on status. A bundle the dashboard collects runs inside the gateway, whose own files are not the selected package of a side-by-side install (an update promoted from the CLI, a desktop update), so there the line reads `not checked` rather than a comparison that would say aligned, except for an update the gateway staged itself: while the restart-ready note names it, no live-target pointer is set and `wheel_apply.restart_reaches` confirms a restart still runs it, the line compares the running version with it, aged from the note. `--reconcile-memory` is the one repair mode: it runs the full memory metadata pass over the default memory store at once (`memory_record_metadata.reconcile(full=True)`, the pass a start skips while its marker is intact; see [memory-skills-hooks](memory-skills-hooks.md)), prints how many rows it journaled, and returns before the health report; given with `--bundle` it still runs alone, after one stderr line saying no diagnostics zip is written, and the exit code is the reconcile's. Doctor is otherwise read-only, which is why the ledger cleanup sweep is its own command (`kirocrew ledger-sweep`, see the command table and [session-work-ledger](session-work-ledger.md#cleanup)) rather than a second mode here.

**Where each row lives.** `cli_doctor._doctor` is the orchestrator: it prints its sections in one fixed order, threads one `issues` list through every section, and turns that list into the closing `❌ Fix these issues:` line with exit status 1, or `✅ Kiro Crew is ready!`. Sections print as they run rather than being collected first, so on an interactive terminal a probe that hangs still leaves every earlier row on screen. Most rows live in `kiro_crew.doctor_checks`, one module per family: `render` (the escaping, indent and wrapping helpers the sections share), `agents`, `mcp`, `confinement` (the sandbox verdict and the shapes that refuse a spawn), `access` (session signing, hook auto-approve, credentials), `install`, `services`, `resources`, `workload`, `channels` and `features` (vector memory, speech-to-text). `cli_doctor.py` keeps the rows the orchestrator composes itself (Platform, and the Dependencies, Agent, Runtime and Connectivity rows built from the values it threads onward, among them the venv-interpreter and `kiro-cli --version` probes `test/test_spawn_audit.py` keys by `cli_doctor.py::_doctor`), the embedding-model URL probe the redactor registry names, the constants the rows share, and every import they read, the ACP imports the agent-sdk boundary baseline counts among them. The Model section and the model-pin audit live in `cli_doctor_parts/model_section.py`, MCP Tools and MCP Governance in `cli_doctor_parts/mcp_sections.py`, the host probes the families and the orchestrator call in `cli_doctor_parts/host_probes.py`, and the KAS relay rows in `cli_doctor_parts/kas_relay.py`; new work for each goes to its module, and the spawn-audit keys and the hardened-reads inventory name the owner file that holds each probe and read. `kiro_crew._facade_compose.compose` runs every function those owners define on `cli_doctor`'s module globals, so its `__module__` stays `kiro_crew.cli_doctor` and a patch of `cli_doctor.<name>` reaches it; an owner imports the facade only for type checking, holds no module-level value and carries no agent-sdk boundary edge, and `test/test_cli_doctor_parts.py` pins the composition. `kiro_crew.cli_doctor` stays the one import path and patch target: a family reads every function, class, value and project module the facade binds through the facade at call time (a family binds no project module by name but `cli_doctor` and its sibling families either: it loads on its first read through the facade, which can fall inside a test's rebind of that module, and `test/test_cli_doctor_refactor_family_reads.py` pins it; a section that imported a name inside its own body keeps doing so), every name the module held before the move still resolves on the facade (a moved one as the family's own object, with a write there forwarded to the family, so `mock.patch(..., create=True)` must not target one), and a section this move extracted from `_doctor` is patched on its own family module. The families load only when a health report runs, never on `import kiro_crew.cli`, and `--bundle` loads `services`, with the `render` helpers it imports, for that `version_alignment:` reading; the `cli_doctor_parts` owners load, composed, with the facade.

## Update Command

`kirocrew update` pulls the latest source and rebuilds:

1. `git fetch`, then `git reset --hard <oid>` from `KIROCREW_PROJECT_DIR`, or, when
   it is unset (run outside the clone with no saved project dir), from the checkout
   the running package loads from (`_bootstrap._source_checkout_root()`), where
   `<oid>` is `origin/<branch>` resolved ONCE right after the fetch (`git
   rev-parse --verify origin/<branch>^{commit}`). Every later judgment — "already
   up to date", the divergence counts, the interpreter floor below — and the
   reset itself name that pinned commit rather than the ref, so a fetch run
   concurrently from another terminal can move the ref but never what this
   command checked and applies. A pin that cannot be resolved (or times out)
   is refused with a non-zero exit before anything else is judged.
   The fetch (`UPDATE_FETCH_TIMEOUT_S`, 300 s) and the `git ls-remote` a checkout
   on no branch or a `--release` update asks first (60 s) run through
   `platform_compat.run_killing_tree_on_timeout`, so on Windows a timeout also
   ends the real `git.exe` behind Git for Windows' `cmd\git.exe` launcher, and
   the update exits with its timed-out message instead of waiting for that child.
   In a partial clone (`git clone --filter=blob:none`) that fetch brings no file
   contents, and every other git call of the update runs with git's on-demand
   download off. So before the interpreter floor and the reset read any file,
   `platform/update_partial_clone.fetch_missing_objects` lists what the pinned
   commit needs and the clone lacks, and fetches those objects by id from `origin`
   under the first fetch's environment, after judging the source pin and the
   checkout's git config again right before each download. When it cannot, the
   update exits non-zero with the checkout unchanged. A complete clone skips this
   step.
   "Already up to date" is about the code: git does not track the built dashboard,
   so a `git pull`, or an update whose build failed or was skipped, leaves it
   behind. `platform/update_stale_dashboard.dashboard_is_stale` compares the tree
   recorded in `static/dist` with `HEAD:website`; a build that recorded no tree is
   not judged. When HEAD's files are the pinned commit's and the dashboard is
   stale, the update runs its build and install steps (`_build_and_install`, after
   the memory snapshot), as it would after a reset. With uncommitted changes to
   tracked files, or on an ahead-only checkout, it names `make build` instead,
   since the build would run files that are not upstream's. An update whose build
   was skipped (no npm) over a stale dashboard exits 0 and, in place of the success
   line, says the dashboard is still the previous version and names `make build`: a
   plain `kirocrew update` would move a release-tag checkout to a branch.
   The reset itself has no timeout: a kill lands mid-checkout, after git has
   removed the old revision's files and before it writes the new ones, which
   leaves HEAD where it was, `.git/index.lock` behind and a package that fails
   to import, so `kirocrew update` cannot even start again to repair it. The
   env pins and the driver refusal leave the reset no program of the
   repository's to run, so it waits only on the disk, and a reset that stalls
   there is the operator's to interrupt with Ctrl-C.
   The reset only runs for a FAST-FORWARDABLE checkout — behind its upstream
   and not ahead of it (`git rev-list --count --left-right
   HEAD...<oid>` shows behind > 0, ahead = 0) — mirroring the
   dashboard check's verdict, because the hard reset discards committed local
   work and the uncommitted-changes prompt does not cover it. A DIVERGED
   checkout (both sides non-zero) is refused with a non-zero exit and a
   rebase-or-merge instruction; `--force` is the explicit opt-in that lets the
   reset discard the local commits. An ahead-only checkout has nothing to pull
   and is reported as up to date without resetting (even under `--force` — the
   flag lets a real update discard diverged work, it does not delete commits
   when there is nothing to update to). An unreadable comparison refuses
   (fail closed). Uncommitted tracked changes still prompt before being
   discarded: the prompt counts the changed files, lists the first ten, says
   that answering N keeps them, and names the way to keep them and still
   update (`git stash`, the same `kirocrew update` command with its `--release`
   and `--force`, `git stash pop`,
   run in the checkout, whose folder it prints on a line of its own);
   only an explicit `y` resets them away (with no terminal to answer on, stdin at EOF,
   the prompt counts as N: it prints the Aborted line and exits 0, changing nothing) — and because that prompt makes the gap to the reset unbounded,
   the divergence count is re-taken immediately before the reset and refuses
   commits that appeared while the update was waiting (committing the listed
   edits in another terminal to rescue them is the natural response to the
   prompt, and is exactly what would otherwise be reset away). Only `HEAD` can
   move in that window, so the re-check needs no second fetch.

   **Interpreter floor of the pinned revision, judged before the tree moves.**
   After the fast-forwardable verdict and before the uncommitted-changes prompt,
   `dep_sync.incoming_python_floor_breach()` reads `requires-python` out of the
   pinned commit itself (`git show <oid>:pyproject.toml`, then `setup.cfg` —
   never the working tree, which is still the OLD revision) and compares it to
   the interpreter this command runs under. A floor the venv does not meet
   refuses with a non-zero exit and a remedy naming the venv, the interpreter
   the revision wants (`uv venv --python <floor> --seed <venv>`) and the
   reinstall command, and the checkout is left where it was. Step 3's `pip
   install -e .` enforces the same floor, but by then the reset has already
   moved the tree to code this interpreter cannot import — the running gateway
   keeps serving the old revision from memory while every lazy import reads
   the new files, and every later run repeats the reset and the refusal. A
   revision with no floor file does not fire; a floor file git could not READ
   (`IncomingFloorUnreadable`: unresolvable ref, git failing, timeout) refuses
   too, because on a pinned revision "could not read" is the one way left for
   that stranded state to be re-admitted. An update `POST /api/update` arms is
   applied by this command at the next start, so the same gate guards it.
2. Rebuilds the dashboard via `build_frontend_sync()` (npm), which returns a
   `FrontendBuildResult`: `built`, `skipped` (no `website/`, no `npm`, or edition
   sources absent -- non-fatal, the shipped bundle stays) or `failed` (a build was
   attempted and `static/dist` still serves the previous bundle: the install
   failed or timed out, `npm run build` failed or timed out, it published no new
   `index.html`, staging failed, or the staging lock could not be taken). Before
   it, the update runs `ensure-node.sh` (`cli_gateway_boot._ensure_node`) and then puts
   `env.node_bin_dirs()` first on its own `PATH` (the `KIROCREW_NODE_BIN_DIR`
   override, the `<data home>/node-bin-dir` marker the script writes, then the
   version-manager, shim and standalone-tree dirs), so the `npm` lookup and
   npm's own `node` find that toolchain when the shell's `PATH` does not carry
   it. `cli_gateway_boot._ensure_node`, the gateway-start `cli_gateway_boot._node_ok` probe and
   `env.ensure_node` run their child through
   `platform_compat.run_stopping_own_tree_on_timeout`: the child stays in the
   caller's process group, so a Ctrl-C or a terminal hang-up still reaches it,
   and a timeout (120 s for `cli_gateway_boot._ensure_node`'s script, 180 s by default for
   `env.ensure_node`'s, 5 s for `node -v`) ends the child and everything it
   started, not only the direct child. At gateway start the two probes run on
   worker threads, and a cancelled start (the first Ctrl-C) sets the helper's
   `stop` event, which ends the running probe's tree the same way and skips
   `cli_gateway_boot._ensure_node`'s fallback probe. The install and build
   output goes to `<data home>/logs/frontend-build.log`
   (`0600`, overwritten per run; a file, not a pipe, so a timed-out build's
   survivors cannot block the reap). While the install or `npm run build` runs,
   the terminal shows `Still running <step>: <m>m<ss>s so far` every
   `step_progress.PROGRESS_SECS` (30 s), ending `(output in <log>)` when a log is
   open; the wait is taken in slices of the same budget, so the timeouts are
   unchanged. A `failed` result does not skip the install:
   the tree has already moved and nothing retries the update, so its
   dependencies must still land or any later restart dies at import. After the
   install the update prints the failure, the log path and the log's last lines
   (redacted), and exits 1 without the restart hint, because a restart would pair
   the new backend with the stale bundle. Where no log is opened (no pinned walk,
   so always on Windows, or a refused log destination) the output is discarded;
   the failure then says no build log was written and to run `npm ci` and
   `npm run build` in `website/` to see it, and the CLI's "see the log above"
   prints only when a tail was printed. An update `POST /api/update` arms runs
   this same command at the next start (`update_boot_apply`), so it takes this
   path too.
   A failed install is also non-destructive: `npm ci` deletes `node_modules` before it
   installs, so the tree is moved aside and restored unless the install succeeds
   (`node_modules_txn.NodeModulesBackup`). A failed install therefore costs the
   rebuild, not the dependency tree -- which matters because the registry needed
   to rebuild one is usually what was unavailable.
   Before the rebuild, the optional kiro-cli backend is self-updated (`kiro-cli
   update`, pinned to a known install directory, best-effort) -- except on the
   KAS bundle route (`agent_sdk.kas_bundle.kas_bundle_route()`: KAS is the selected
   harness, whatever `agent.kas_bundle` says), where kiro-cli is not part of what runs, so the
   step is skipped and the printed line says so. The engine is Kiro Crew's own
   install, which step 3 lays down for the new release's pin, and the
   gateway's boot-time "kiro-cli is outdated" warning (`_warn_if_kiro_cli_outdated`) is skipped
   for the same reason whenever nothing this installation runs spawns kiro-cli
   (`crewmate_harness.kiro_cli_outside_installation`, every role's harness). The step is also skipped, the printed line
   saying so, when no configured harness choice runs kiro-cli
   (`crewmate_harness.kiro_cli_runs_anywhere`: `agent.acp_backend`,
   `agent.member_acp_backend`, a Bot's `agents.<name>.acp_backend` pin and the
   members of an enabled `agent.acp_failover` chain; each is Kiro CLI, or KAS
   on the relay), so a Claude or Codex install does not wait up to 120 s on a
   self-update with the gateway down; an unreadable config keeps the
   step. The relay route and a selection that runs kiro-cli keep the step as it
   was. A kiro-cli that cannot be started (`OSError`: a truncated or
   wrong-architecture binary, a script whose interpreter is gone) prints one warning
   naming `kiro-cli update`, like the timeout, and the update goes on: the checkout
   has already moved.
3. Installs the release through `platform/release_apply.apply_release`: the
   backend via `pip install -e .` (`dep_sync.sync_or_reinstall`), then the KAS
   engine the new revision pins (see [The release is the unit of
   install](#the-release-is-the-unit-of-install)). Either failing exits 1
   without the restart hint.
4. Refreshes the agent config, then, best-effort, asks a running gateway to
   re-check for updates (`POST /api/update/revalidate`) so its update badge
   reconciles at once. The local secret rides `_owner_verified_secret_urlopen`
   (see [Owner-verified secret sends](#owner-verified-secret-sends)), so it is
   written only after the connected peer is proven to be this install's
   recorded gateway; there is no separate port-ownership pre-check. This runs
   on every platform, Windows included (TCP arm). No gateway, a refused peer
   (`_GatewayPeerRefused`), a refusal or an error prints at most one line and
   never changes the exit code.

A wheel install (no git checkout) takes a different path by install shape
(`cli_server._update_wheel`): a managed venv updates through its own engine; a
pipx install re-runs the installer (not supported on Windows); a plain `pip
install` in an environment the user manages is refused with exit 1 and the
in-place upgrade command plus a gateway-restart command to run instead, or a note
when no signed upgrade command can be named
(`platform/update_layout.non_managed_pip_update_hint`), because re-running the
installer would add a second copy. Both rebuilds of a managed venv, this update
and a `cli.sh` re-run (which moves `crew-venv` aside to `crew-venv.pre-rebuild.<pid>`
and builds it fresh), carry the declared optional extras and name what else they
did not carry: see step 1 below.

On the managed venv, an update that finds the update lock held exits 1 and says
to wait and run it again, unless the holder is this home's running gateway.
`wheel_engine.update_lock_holder_pid` names the holder from the kernel's flock
record on Linux, and elsewhere from the pid an engine holder writes into the lock
file while it holds it and clears on release (`cli.sh` writes none). When that pid
is the gateway lock's holder, `kirocrew update` says the gateway is already
installing an update and that, since the gateway never restarts itself, a
`kirocrew restart` once it finishes switches to the new version, and exits 0.

On any wheel install, when the feed's version is not newer than the installed
one, `kirocrew update` reads the running gateway's version the way `kirocrew
doctor`'s `running:` row does (`GET /api/health`). A gateway older than the
installed version gets "installed, but the running gateway is still <version>"
and the `kirocrew restart` step instead of "Already on the latest version!";
exit 0 either way.

### The release is the unit of install

Each release pins exactly one KAS engine version (`acp/kas_pin.py`), and
`installed_bundle()` finds that version only, so a release whose pin moved
starts with no engine. An update therefore installs the RELEASE (its code and
the engine it pins), and `platform/release_apply.apply_release` is the one
function every update path goes through: `kirocrew update` on a git checkout
(`GitRelease`) and on the managed venv (`WheelRelease`), an update `POST
/api/update` arms (applied by that command at the next start), `POST
/api/update/approve` (wheel, through `wheel_apply.run_wheel_apply`), and the
gateway's update loop on a managed venv (`slack/gateway_runtime/update_apply.py`,
through `run_wheel_apply`, which builds and stages beside the running install). Nothing
else in an update route calls `dep_sync.sync_or_reinstall` or
`wheel_engine.apply_wheel_update` (`test_release_apply` pins it).

1. The code goes in: `dep_sync.sync_or_reinstall` into the checkout's venv, or
   the shadow tree the wheel engine builds and verifies beside the running one.
   A wheel or manifest download that ends before its `Content-Length` fails as
   `could not fetch <url>`, with the bytes that came, never as a digest mismatch.
   The shadow tree is installed with every optional extra the running tree has
   (each `kiro_crew.extras.REQUIREMENTS` entry whose distributions are all
   installed, as `<wheel>[extra,...]` in the one pip command); a carried extra
   that cannot be installed fails the update. An update that finds its release
   already promoted (the unattended update built it earlier, before an extra
   reached the running tree) and that tree lacking a package a carried extra
   needs, or holding it at a version outside its pin
   (`wheel_engine_extras.missing_from_tree`, read off that tree's own pins)
   rebuilds that release like any update, with the carried extras in the one pip
   command, after pointing the stable link back at the running tree before
   anything else that update does, so a failed update leaves the running tree as
   the restart target and
   `wheel_apply.run_wheel_apply` drops the staged note (`update_restart_ready`
   `staged`) once `wheel_apply.restart_reaches` is false for its version.
   Once the tree is promoted,
   `release_apply._apply_wheel` names, as a `Note:` progress line and a log
   warning, every top-level distribution of the running tree the new one lacks
   (`kiro_crew.extras.uncarried_note`), with a `pip install` command for the
   stable link's `crew-venv-current/bin/python`, and a distribution installed
   from a local path or a URL without one; it installs nothing. A `cli.sh`
   re-run over a managed venv does the same: it reads the carried extras with the
   live tree's own interpreter (`crew-venv-current`'s target, else `crew-venv`)
   before the move-aside, installs `<wheel>[extra,...]`, adds one line naming the
   carried extras when that pip step fails (the previous install is restored),
   and after the commit prints the same note with `crew-venv/bin/python` in the
   command (`python -I -m kiro_crew.extras`). A pipx install reinstalls into its
   own venv and keeps its packages.
2. The NEW release's `kirocrew kas install --if-in-use` runs on the new code's
   interpreter (`<python> -I -P -m kiro_crew kas install --if-in-use`), so the pin
   it installs is the new release's, never the one the updating process
   imported. Every update needs the pinned engine, whether anything runs it or
   not (owner decision, 2026-11-18: install the engine by default everywhere;
   with `agent.kas_bundle` off it is simply not used), and any failure fails the
   update whatever the switch says: no update switches to a release without its
   engine (the engine guarantee, #39623, owner ruling 2026-11-20). There is no
   optional outcome any more: a refused fetch, a full disk or a timeout at
   `ENGINE_INSTALL_TIMEOUT_SECS` is an `EngineInstallError`, and the running
   version keeps running. A platform wheel (`kirocrew-<v>-py3-none-<tag>.whl`)
   carries the pin inside the package (`kas_bundle.packaged_kas_root()`), so on
   that route the child finds it and downloads nothing: code and engine arrive in
   one wheel and switch together. On a host that can never run the engine
   (`kas_bundle.host_unsupported_reason()` names a glibc floor or a missing
   build), the child tries nothing and exits 0 with that reason and no retry
   line, since every retry there is refused. A
   target release that predates the step (a channel move or rollback to an older
   build: argparse's usage exit for no `kas` command or no `--if-in-use`) counts
   as nothing to install. It runs through the update's one child spawn
   (`wheel_engine_build_child._spawn_build_child`: own process group, the
   gateway's trusted `PATH` inside the gateway, the full shell environment for
   `kirocrew update`, killed on cancel or after `ENGINE_INSTALL_TIMEOUT_SECS`,
   900 s). Its output goes to anonymous files, so while it runs both routes'
   progress lines say `Still running the KAS engine install: <m>m<ss>s so far`
   every 30 s (the build context's `progress`, called from the spawn's poll loop).
   The child runs in `/`, so a `KIROCREW_HOME` override reaches it as the
   absolute data home this process resolved, never as a relative spelling.
3. On the wheel route the new tree then does what its first start would make a
   person wait for (`release_apply._prepare_first_start`, `<python> -I -P -m
   kiro_crew.first_start_prep`), while the old version keeps serving. It imports the
   gateway's modules once, in the order a start needs them, and writes the boot image with
   that order in it ([slack-gateway: Boot image](slack-gateway.md#boot-image)), so the first
   start of the new version is a staged one. macOS checks a compiled
   library (Gatekeeper with XProtect) the first time a process maps that very file,
   0.1 s or more each and one after another, and keeps the answer with the file, so
   the check of the 45 libraries a gateway loads falls here too. It starts no gateway,
   and its imports see an empty temporary data home. It takes about 13 s on an M2 Mac.
   A failure, a timeout (`FIRST_START_TIMEOUT_SECS`, 300 s) or a target release
   without the module is logged and the update goes on; a cancel stops the update as
   in every other step, and the image build ends with it, since it stays in the
   preparation's process group. Measured on that Mac with 20 chats, the first start of a new
   tree: page after 6.6 s without this step, 1.2 s with it.
4. On the wheel route the new tree is then put on disk
   (`release_apply._sync_new_tree`, `apps.tree_sync.sync_tree`, eight files at a time).
   A file system can keep the stable link and the names of the new files long before
   their bytes, so without this a power cut within about half a minute of an update left
   an empty `bin/kirocrew` or a cut-off engine, and `kirocrew update` called that version
   the latest. A disk that refuses the sync fails the update and the running version
   stays; a file system that has no sync at all is no failure. A cancel stops the sync
   between two batches of files. `cli.sh` has the new tree's own interpreter do the same
   (`_drop_backup`) before it removes the previous install, for pipx as for the managed
   venv; if that fails it says so and keeps the previous install beside the new one.
5. Only then is the release switched to. On the wheel route the engine step and the
   preparation run inside the update lock after `verify_shadow_venv` and before the
   memory snapshot and `promote`; a failure is an `EngineInstallError` (a
   `WheelUpdateError`, classified `failed`) and the stable link never flips. On
   the git route the checkout has already moved, so the switch is the restart:
   a failed engine install returns `ENGINE_FAILED` (3, distinct from pip's 1 and
   `dep_sync.REFUSED`), the caller refuses the restart and skips the core-dep
   repair, and the message names `kirocrew kas install` as the step to run
   before restarting. A restart that happens anyway (a reboot, a manual
   restart) runs the new pin with its engine missing; the gateway's install on
   first need (`acp/kas_engine_install.py`) then downloads it at the first KAS
   spawn, and an offline host's spawn is refused naming the same command.

The engine install never deletes another version, so the previous release's
engine stays on disk and a rollback to that release needs no download. The
pipx and externally managed layouts do not go through this step; their
installers own the update.

## Client Port Resolution

`kirocrew token` / `status` / `logout` / `stop` / `restart` / `spawn` /
`artifact` must find the port the gateway is actually bound to. `port_resolution.resolve_client_port()`
(re-exported by `cli_server`) resolves it
in this order, first hit wins. The MCP stdio servers (`mcp_core` /
`mcp_computer`) resolve their gateway API base through the same helper —
lazily, on the first gateway call, and cached for the process lifetime — so a
loopback callback and a client CLI command always agree on which gateway they
are talking to:

1. An explicit `--port N` flag (`0` counts — the check is `is not None`).
2. `KIROCREW_PORT`, when it parses as an int. Deliberately above the bound
   export: an explicitly-set `KIROCREW_PORT` is how a caller retargets a
   child at a DIFFERENT gateway — `pod exec` builds a client env with
   `KIROCREW_PORT=<pod-port>` while the inherited `KIROCREW_BOUND_PORT`
   still names the spawning live gateway, and the bound value outranking it
   would walk pod `token`/`status`/`logout` into the live plane.
   (`build_pod_env` additionally scrubs `KIROCREW_BOUND_PORT` outright, and
   drops every inherited temp or scratch key that points under the caller's
   scratch root, `agent_scratch.drop_inherited_scratch_env`.)
3. `KIROCREW_BOUND_PORT`, when it parses as an int — the port the parent
   gateway actually bound, exported once, the moment the port is reserved
   (`dashboard.server._reserve_dashboard_port`); only the headless
   `start_api_server` path exports it after listening. Never persisted —
   `service_environment()` deliberately does not capture it.
4. A port **explicitly written** in `dashboard.url`. A portless URL
   (`http://my.host`) is *not* a port choice: `parse_dashboard_url()`
   substitutes `5476` for the server's benefit, so the client re-splits the URL
   and only accepts the port when it was actually named.
5. The sole **gateway-owned run-marker**. A running gateway records
   `<data-home>/run/gateway-<port>.bin` (see
   `kiro_crew.instances.run_marker`, written for the SSH token-mint), so its
   filename already advertises the port. A client with nothing configured reads
   the marker names — never the file contents — and uses that port. Two guards
   keep it from being a guess:
   - **Ownership, not reachability** — `clear_marker()` only runs on graceful
     shutdown, so a crash leaves a stale marker behind and an unrelated process
     may since have bound that port. Discovery only picks the port; the
     secret-bearing sends then prove the connected peer on their own
     ([Owner-verified secret sends](#owner-verified-secret-sends)), so this
     guard is not what keeps the local secret from a squatter. It keeps
     discovery from naming a port that a squatter now holds, which a bare "is
     something listening" probe would do. A command-line check is not
     enough either — argv is attacker-chosen, so a listener started as
     `/tmp/kirocrew gateway` would pass it. `_gateway_owns_port()` therefore
     requires three things, none sufficient alone:
     1. the pid recorded in `run/gateway-<port>.pid` (written `0600` inside the
        `0700` `run/` dir, which is on the `is_sensitive_path` floor, so neither
        another local user nor an agent file tool can write it);
     2. that pid must itself hold a LISTEN socket on the port, on any address
        (`platform_compat.process_owns_port_listener`; boot's marker prune and
        sibling-port check read it as "that gateway is alive", so a gateway
        bound to one interface or to `::1` alone still passes), which is
        what makes a stale recorded pid harmless. The question is asked of the
        recorded pid alone, not by listing every listener: a pooled
        control-plane backend runs this proof on every call that posts back,
        and a system-wide `lsof` pass costs 115-275 ms on a busy host;
     3. that pid must be owned by the calling uid
        (`platform_compat.process_owner_uid`) and look like a KiroCrew process.
        The uid check is what closes pid *recycling* into a foreign user's
        process; argv is retained only as defense in depth.

     It **fails closed** at every step: no sidecar, an unparseable pid, a pid
     that does not hold the port, an unresolvable uid, a host that cannot make
     the per-pid observation (`None`), or a throwing lookup all deny, and discovery is skipped. A
     same-user attacker is out of scope by construction — they can already read
     `.local_secret` under their own uid.

     **On non-POSIX platforms the step denies outright.** `process_owner_uid`
     cannot report an owner on Windows, and a `KIROCREW_HOME` writable by another
     user would let them replace both the marker and the sidecar with a forged
     listener — the file-permission argument that carries requirement 1 stops
     holding there. So discovery is skipped rather than approximated: Windows
     users keep `--port` / `KIROCREW_PORT`, exactly where they were before this
     fallback existed, so nothing regresses.
   - **Ambiguity** — with several gateways up there is no basis to pick one, so
     the step refuses, prints the candidate ports and the `--port` /
     `KIROCREW_PORT` hint to stderr, and falls through.
6. `_DEFAULT_PORT` (`5476`).

Steps 3 and 5 are what make a single gateway started on a non-default port
(`kirocrew gateway --port 6776`) reachable from a bare `kirocrew token` with
zero configuration; before it existed, the client hit a dead 5476 while the
marker naming the live gateway sat unread. Config-load, URL-parse (including a
non-string `dashboard.url`, which raises `TypeError` rather than `ValueError`),
and discovery failures all degrade to the next step — a client command never
dies on a bad config or an unreadable data home.

Because `restart` resolves a port and then polls it for readiness, it passes the
resolved port to the detached replacement (`_spawn_detached_gateway(port)`). The
child re-resolves independently, so without that the replacement could bind 5476
while the parent waited on the discovered port.

The detached replacement outlives the CLI, so `_spawn_detached_gateway` starts the
launcher it resolved (`_own_console_script` or `which`) from the tree a restart now
runs: a launcher inside the managed venv layout is swapped for the same-named file in
the tree `respawn_executable()` returns (`_launcher_in_current_tree`), as the dashboard
restart does. Without it an agent shell's `kirocrew-bin` link, or the run-marker
launcher a remote crew's update uses, brought back the superseded tree after an update.
Any launcher outside the layout is spawned as given. A CLI that runs as
`python -m kiro_crew` (`_ran_as_module`; the desktop app's own `kirocrew` command does)
is started again the same way, from `respawn_executable()`: `PATH` is not asked, since
another Kiro Crew may come first there.

The marker is written for **every** dashboard-serving gateway, including a
source-tree `python -m kiro_crew` launch with no console script beside
`sys.executable`: in that case the `.bin` file is written empty, which is inert
for the token mint (its shell clause requires a non-empty executable path) but
still advertises the port for discovery. The pid always goes to the separate
`.pid` sidecar — never into the marker, whose contents mint `cat`s and execs. A
`--slack-only` gateway serves no dashboard, so it writes no marker — there is no
client port to discover.

Writing a marker also **prunes** markers naming other ports. A gateway is a
singleton per data home (`gateway.lock`), so any other port's marker is residue
from a run that crashed before `clear_marker()` could fire. Unpruned, they
accumulate one per port ever used and each costs every client command an extra
listener lookup, making discovery slower the longer a dev box churns ports. The
live gateway is the only writer and knows which port is current, so it is the
right place to reap them; pruning is best-effort, and the ownership check still
rejects anything it misses.

CLI→gateway requests are built against the literal `127.0.0.1`, never the name
`localhost`. On a dual-stack host `localhost` can resolve to `::1` first, and the
listener verification is address-agnostic (`lsof -ti TCP:<port>` cannot tell an
IPv6 squatter from the real IPv4 gateway), so a name-based URL could deliver
`X-Local-Secret` to a socket other than the one that was verified. The URL
*printed* for the browser still uses `resolve_dashboard_host()` (`localhost`) —
that must not change, because the SPA's per-origin `localStorage` is keyed on it.

## Owner-verified secret sends

Six CLI sends carry `X-Local-Secret`: `kirocrew token` (`_token`), the
post-restart token URL (`_print_token_url`), `kirocrew logout` (`_logout`),
`kirocrew update approve` (`_update_approve`), the `stop` API fallback
(`_request_gateway_shutdown`) and the post-update badge poke
(`_revalidate_gateway_update_check`). All six go through
`cli_server._owner_verified_secret_urlopen`. It runs a `verify_peer` hook on
the CONNECTED socket, after connect and before the first byte is written, so
the proof and the send share one connection. A peer cannot be swapped between
the check and the send, which a port snapshot taken on a separate connection
(the old `_gateway_owns_port` pre-check) could not rule out.

Both arms start from the same record: `_recorded_gateway_pid(port)` reads
`run/gateway-<port>.pid` and its `.start` token, and returns the pid only when
the token still matches the live pid's (`run_marker.pid_start_token`). A
missing record, an empty token or a recycled pid gives no pid, and the send is
refused.

- **Unix arm** — taken whenever `dashboard_socket_path(port)` exists. The send
  uses `unix_socket_urlopen`, which has no TCP handler. The hook requires
  `check_peer_is_self` to return `MATCH` (`SO_PEERCRED` on Linux,
  `LOCAL_PEERCRED` on macOS; `UNVERIFIABLE` refuses) AND the socket's peer pid
  (`get_peer_pid`) to equal the recorded pid
  (`_connected_unix_peer_is_recorded_gateway`). By default any failure on
  this arm raises and is never retried over TCP; `kirocrew update approve`,
  `logout`, `stop` and the other sends keep that default, so the approval
  nonce never leaves the owner-only socket. Only `kirocrew token` (`_token`)
  passes `tcp_after_stale_socket=True`, which opts in to one exception: a
  stale socket file (one that refuses or has vanished at `connect()`, which
  `loopback_http.stale_socket_refused` recognises) fails before the hook runs
  and before any byte is written, so that send falls through to the TCP arm.
  A socket that connects but fails the hook raises `_GatewayPeerRefused` and
  is never retried over TCP. Any other `URLError` is raised as-is.
- **TCP arm** — taken when there is no socket (a TCP-only gateway, native
  Windows, which has no `AF_UNIX`) or, for `kirocrew token` only, after a
  stale socket file in the Unix
  arm. The secret is still written only on a `MATCH`. If the arm was reached
  from a stale socket and TCP refuses too, the `URLError` keeps a
  `ConnectionRefusedError` reason (callers read that type as "nothing is
  running") whose message names the stale socket path and the port; other TCP
  errors are raised unchanged. The send uses `tcp_verified_urlopen`
  (`ProxyHandler({})`, so no proxy is consulted), and the hook runs inside
  `connect()`; on any exception the fd is closed. `_connected_peer_verdict`
  resolves the pid that owns the GATEWAY's end of this exact 4-tuple via
  `platform_compat.get_tcp_peer_pid` (`/proc` on Linux, `lsof` on macOS,
  `GetExtendedTcpTable` on Windows), retrying for up to 1 s while the
  connection is still in the accept queue. That pid must equal the recorded
  pid and be owned by this account: uid on POSIX, access-token owner SID on
  Windows. Every other outcome, including any exception, is `MISMATCH`.

**Refusal on mismatch.** A failed proof emits a SEL `denied` event and raises
`_GatewayPeerRefused` before the secret is written; a passed proof emits SEL
`allowed`. `_GatewayPeerRefused` is not an `OSError`, so urllib does not wrap
it into `URLError` and the caller never reports a live-but-refused gateway as
"not running". Each refusal message ends with the remedy to restart the
gateway so it re-publishes `run/gateway-<port>.pid`. Callers:

| Caller | On refusal |
|---|---|
| `_token`, `_logout`, `_update_approve` | ownership message on stderr, exit 1 |
| `_print_token_url` | caught in its retry loop, then the `kirocrew token` hint |
| `_request_gateway_shutdown` | returns `False`; `stop` keeps its no-target diagnostic |
| `_revalidate_gateway_update_check` | prints its one fallback line |

**Fails closed.** These all refuse rather than send: no socket on Windows plus
an unresolvable TCP peer; a missing pid record or start token (for example, the
marker lock was busy at boot); `get_peer_pid` returning `None` (FreeBSD and
other platforms); macOS with no trusted `lsof`; `/proc` restricted by
`hidepid`, or a socket inode held by more than one process; a failed SID read;
a peer still in the accept queue after 1 s.

**Gateway side.** `/api/logout`, `/api/shutdown` and `/api/update/revalidate`
admit a kernel-attested same-user unix peer (`_unix_peer_is_self`, kernel
`MATCH` only), as `/api/token/local` already did. The `X-Local-Secret`
comparison is unchanged.

**Upgrade window.** A gateway still running pre-change code admits only
loopback peers on those three routes, and a unix request has no remote
address. Until it restarts, a new CLI gets `HTTP 403` from `logout`, the `stop`
API fallback reports its no-target diagnostic, and the badge poke prints its
fallback line. This fails closed and ends at the next gateway restart.

**Internal-secret senders.** The same value is also the gateway's
`X-Internal-Secret`. The CLI senders below prove their peer before the first
byte:

| Sender | Transport and proof | On refusal |
|---|---|---|
| `kirocrew spawn list` / `spawn run`, `kirocrew artifact` (`cli_commands_gateway_api._gateway_send`) | `_owner_verified_secret_urlopen`, both arms | `Error: gateway ownership not verified: …` on stderr, exit 1 |
| `kirocrew models` (`cli_models._fetch`, `_gateway_send`, operation `cli_models_list`) | `_owner_verified_secret_urlopen`, both arms | `Error: gateway ownership not verified: …` on stderr, exit 1 |
| `kirocrew resource-subs remove` (`cli_resource_subs._ask_gateway`, `_gateway_send`, operation `cli_resource_subs_remove`) | `_owner_verified_secret_urlopen`, both arms | `Error: gateway ownership not verified: …` on stderr, exit 1 |
| `spawn run`'s result poll (`_gateway_send`, operation `cli_spawn_poll`) | `_owner_verified_secret_urlopen`, both arms; every poll is audited | the same message on stderr, exit 1 |
| `kirocrew doctor` adaptive-controller read (`doctor_checks.workload._gateway_adaptive_state`) | `_owner_verified_secret_urlopen`, both arms | one `not read` line naming the unproven peer |
| `app_lifecycle_client` (mint and action: the lifecycle POSTs, and `kirocrew app config`'s GET and PUT of `/api/apps/<name>/config`) | owner-only unix socket only; `verify_peer` requires `_connected_unix_peer_is_recorded_gateway` | `AppGatewayError` (not an `OSError`), so the CLI never drops to its file-only path |
| `memory_forget_client` (mint and delete) | owner-only unix socket only; `_gateway_peer_verifier` wraps `_connected_unix_peer_is_recorded_gateway` and refuses up front when `_recorded_gateway_pid` has no pid | `ForgetRefused` |
| `pod/runtime_client.mint_token` on Windows | `tcp_verified_urlopen`; `_attested_gateway_tcp_verifier` requires `_connected_tcp_peer_pid` (the 4-tuple resolver `_connected_peer_verdict` also uses) to equal the pod's attested gateway pid | `PodError` |

The pod check reads the pod's own pid record, not this home's, which is why it
shares the resolver rather than `_recorded_gateway_pid`. The app-lifecycle,
memory-forget and pod hooks emit the same SEL `allowed` / `denied` events
(`_audit_peer_allowed`, `_audit_peer_denied`) as the proof above, under the
operations `app_lifecycle`, `memory_forget` and `pod_token_mint`.

**Not covered.** `cron_trigger.trigger_cron_job` sends the value over plain
`loopback_urlopen`. It serves both `kirocrew cron trigger` and the agent-side
`mcp_cron` tool, which runs inside the sandbox, so it is one of the agent-side
senders. By maintainer decision they do not get the pid proof.

## Gateway PID Command

`kirocrew gateway-pid` is a read-only probe that prints who holds this home's
`gateway.lock` as one line of JSON on stdout. It resolves the holder through
`gateway_lock.lock_holder`, the same non-destructive oracle `stop --expect-pid`
and `restart` use, so the answer does not depend on the listener socket: it
names a draining gateway that has released its socket but still holds the lock.
The desktop app runs it during liveness and adopt-time drain recovery when its
socket lookup names no incumbent (see
`website/electron/runtime/gateway/home-lock.js`, `probeLockHolderPid`). It
sends no signal, starts nothing and takes no lock.

| stdout | exit | meaning | desktop verdict |
|---|---|---|---|
| `{"holder": "process", "pid": N, "alive": true, "source": "flock_owner"\|"recorded_pid"\|"home_anchor"\|"run_record"}` | 0 | a live process holds the lock | `captured`: wait for pid N to exit |
| `{"holder": "nobody"}` | 0 | the lock is free, or its recorded holder is dead | `released`: spawn |
| `{"holder": "held", "reason": "..."}` | 0 | the lock is positively held and its stamped pid is unreadable (a gateway under a Windows mandatory lock) | `held`: poll until the lock is released |
| `{"holder": "indeterminate", "reason": "..."}` | 2 | the lock state could not be established, or a forked inheritor holds it | `refused`: show the probe-failed error |

`gateway-pid --port N` names that `held` shape (the Windows mandatory lock
hiding the stamp) from the gateway's own run record for port N instead:
`run/gateway-<N>.pid` whose `.start` token still matches the live process,
the same fallback `stop` takes, as `source: "run_record"`. No record, or a
stale one, still prints `held`; without `--port` no record is read. The
desktop passes `--port` only when it proves a Windows holder for its port
(`provenWindowsHomeGateway`); the drain path keeps the lock-only question.

`held` is reported only for the `LockProbeError.held` shape. Every other
`LockProbeError` (an unopenable lock file, an unmeasurable filesystem, a dead
kernel-named acquirer, a readable stamp naming a dead pid, a home anchor the
lock file does not name) is `indeterminate`, because nothing guarantees that
lock is ever released.

The desktop caller treats a probe that produces no JSON by how it ended. A
probe killed at its timeout (or reporting `ETIMEDOUT`) is `unverified` and is
retried on the recovery backoff. A probe that could not be started (a spawn
error code such as `ENOENT` or `EACCES`) or that exited without printing JSON
is `refused`, since every later attempt gets the same result.

## Stop Command

`kirocrew stop [--port PORT]` stops a running gateway:

`kirocrew stop --port PORT --expect-pid PID` is a narrower stop for a caller
that already identified the gateway (the desktop app's stuck-gateway restart).
It skips the steps below: it opens a pidfd on `PID`, checks that `PID` is the
sole listener on `PORT`, looks like a Kiro Crew gateway and is the live holder
of this home's `gateway.lock`, re-checks the listener, then sends SIGTERM
through the pidfd. A Python built without `os.pidfd_open` and
`signal.pidfd_send_signal` makes the raw syscalls instead
(`_process_group_supervisor`). Any failed check, any host but Linux, and a
pidfd open or send the kernel refuses (the refusal names its error) refuse with
no signal and exit 1.

`kirocrew stop --port PORT --expect-pid PID --keeps-grants` is the desktop
app's Stop and restart, and its replace with no dialog, of an older gateway on
Linux. Before the pinned stop it makes two refusals of the port stop below: a
gateway another running desktop app supervises (`_refuse_desktop_supervised`
with an explicit port, exit 1) and a worktree removal or a cutover in progress
(`_refuse_if_held_off`, exit 75). Where a pidfd opens and `PID` looks like a
Kiro Crew gateway, the stop is the pinned stop above. Where no pidfd can be
opened or signalled through (off Linux, or the call fails) or the command line is
not recognised, it does not refuse: after the same listener and lock checks it
ends `PID` through the authenticated shutdown
(`POST /api/shutdown`), whose connection-bound peer check requires the
connected peer to be `PID` as well as the gateway recorded for the port (pid
and start token), audited `via=api reason=expect_pid_no_pidfd` or
`reason=expect_pid_not_kirocrew` with `expect_pid=PID`. A shutdown the gateway
does not accept is a refusal (`reason=shutdown_refused`, exit 1, nothing
signalled). Nothing on this path falls back to the port.

A plain `kirocrew stop` is a stop the user chose, so it ends the YOLO and chat
Trust grants kept across other exits ([security](security.md), "Grants kept
across an exit the user did not choose"): `kept_grants.run_user_stop` writes the
user-stop mark before anything is signalled, and the next boot restores nothing.
A stop that exits non-zero stopped nothing, so it takes back a mark it wrote. The
mark lands in this data home; with `--port` naming a gateway this home cannot
prove is its own (`kept_grants.port_in_this_home`), the command prints a note that
such a gateway's kept grants stay on. `--expect-pid` and the hidden
`--keeps-grants` (the desktop app's "Stop and restart" of an older gateway) are
not stops the user chose and write no mark.

Without `--expect-pid` the command is unchanged:

1. If a systemd/launchd service is active **and** the caller did not pass
   `--port` explicitly (see Service Management), stop it via the service
   manager and return — without this branch, SIGTERM-by-port would be
   racing the manager's auto-restart. On systemd, whose `systemctl stop`
   returns once the unit's processes are gone, it then reads `gateway.lock`:
   a live holder (a gateway started by hand beside a crash-looping unit)
   prints `Stopped kirocrew service, but pid N still holds <lock>`, names
   `kirocrew stop` again and the manual command, leaves that process and
   the MCP gateway daemon running and exits 1. An indeterminate lock probe
   makes no claim. launchd is not checked: `bootout` returns before the
   agent's gateway exits, so its lock may still be that gateway's.
   When the stop stands, the unit or agent is still enabled, so the
   success line says that an enabled service starts again at the next
   boot or login and names `kirocrew service uninstall` as the way to
   keep it stopped.
   Then, with or without `--port`, refuse a gateway the desktop app
   supervises (`_refuse_desktop_supervised`): the app is another manager
   and starts its gateway again after a stop. Exit 1, nothing signalled,
   `reason=desktop_app_supervised`. With `--port N` it applies only when
   this home's gateway listens on N; any probe miss continues below.
   The holder is the `gateway.lock` holder, except when the lock probe
   answers "held, holder unnameable" (`LockProbeError.held`, the Windows
   mandatory lock that hides the pid stamp): then it is the pid the
   gateway recorded for this port (`run/gateway-<port>.pid` whose start
   token still matches the live process). No record, or a stale one, is a
   probe miss.
2. Otherwise (no service active, or `--port` was passed explicitly to
   target a non-default dev gateway): `platform_compat.find_listening_pids(port)`
   to find PIDs — `lsof -ti TCP:{port} -sTCP:LISTEN` on POSIX, `netstat -ano`
   parsing on Windows (there is no `lsof` there). Both binaries are resolved through
   `platform_compat.trusted_system_bin()` — the fixed system directories, never
   `PATH`, which on a gateway can lead with same-uid-writable dirs — and a name
   that does not resolve there counts as absent rather than falling back.
   `listening_pid_tool_available()` performs the same pinned resolution, so it
   distinguishes "no listener" from "lookup tool missing" without disagreeing
   with the lookup it describes. The pinned set is the FHS directories plus
   `/run/current-system/sw/bin`, which is root-owned and rewritten only by a
   system rebuild. A tool installed anywhere else — a Homebrew or conda prefix —
   still reads as absent, and deliberately so: those prefixes are writable by the
   invoking user, which is the exposure the pin exists to close.
   `trusted_system_bin()` logs a warning once per name when the tool is on
   `PATH` but not resolvable under the pin, and `tool_outside_trusted_dirs()`
   lets `stop` name where the tool actually is rather than tell an operator who
   already has it to install it. That case carries SEL
   `reason=<tool>_outside_trusted_dirs`, distinct from `<tool>_not_found`, so
   the two are separable in the audit log.
   When the trusted lookup tool exists but returns no pid, stop makes one
   `POST /api/shutdown` request carrying the gateway generation's local secret,
   through `_owner_verified_secret_urlopen`
   ([Owner-verified secret sends](#owner-verified-secret-sends)). It prefers the
   gateway's owner-only unix socket with the connected-peer proof, which needs
   no port tool; with no socket it falls back to loopback TCP with the
   connected-peer proof. A peer that cannot be proven gets nothing and the
   request returns `False`. The handler independently requires a same-machine
   peer (a loopback address, or a kernel-attested same-user unix peer via
   `_unix_peer_is_self`) and a constant-time secret match, then triggers the
   same graceful shutdown event as SIGTERM. The acknowledgement body is capped at 4 KiB before JSON parsing;
   excessive nesting is treated as malformed input. A successful acknowledgement
   ends the stop command; a missing secret, refusal, malformed response, or
   transport failure retains the ordinary no-gateway diagnostic. This fallback never converts the pid sidecar into
   authority to signal a process. On Linux the no-gateway diagnostic first asks the
   kernel (`_linux_loopback_listener_inodes`), as `lsof` lists nothing of another
   account: where something listens on the port, `stop` says that a program it cannot
   see holds it, still exits 1 and signals nothing.
3. `_is_kirocrew_process(pid)` verifies it's a Kiro Crew process from its arguments:
   `platform_compat.process_argv(pid)` on Linux (`/proc/<pid>/cmdline` split on its
   NULs) and macOS (`KERN_PROCARGS2`, same user or root only), and on Windows the
   command-line string from `process_command_line(pid)` (`NtQueryInformationProcess`
   through `windows_command_line`, then `Win32_Process.CommandLine` when that read
   fails: WMI answers `""` for a standard user's own processes in an SSH logon), split by the
   Microsoft C runtime's argv rules (`windows_command_line.split_command_line`). The Windows venv
   `kirocrew.exe` re-execs `python.exe`, so the match is on the arguments
   (`-m kiro_crew gateway` / `\Scripts\kirocrew.exe gateway`), not the image name.
   `_argv_look_like_kirocrew` matches only the program being run: a `kirocrew`
   argv[0] followed by a server subcommand, or a Python argv[0] whose own options lead
   to `-m <module> <subcommand>` or to a `kirocrew` script and a server subcommand
   (`-c` or `-` means not a gateway). The same words later in another program's
   arguments (`ssh -L ... host kirocrew gateway`) never match. A dynamic loader at
   argv[0] (`ld-linux-*.so.* --library-path <dirs> <python> ...`) is skipped with its
   options by `session_pid_harness._without_dynamic_loader`. The module name is
   matched against `port_resolution._gateway_module_roots()`: always `kiro_crew`, plus
   the top-level module of every installed `kirocrew.plugins` entry point, so a composed
   edition whose launcher execs its own module with `-m` classifies without the core
   knowing any edition's name. The desktop launcher's own port-owner matcher
   (`isKirocrewCommand` in `website/electron/gateway-stop.js`) has no view of the
   Python environment's entry points, so it matches the companion naming convention
   instead — `-m kiro_crew` or an exact top-level `-m kirocrew_<edition>`, each followed
   by one of the same server subcommands — which is
   what lets the app reuse a composed edition's gateway rather than refuse it as a
   foreign holder. The legacy dotted spawn (`-m kiro_crew.gateway`) is recognised by
   `stop` only; the desktop launcher does not match it and never has, so a service
   unit spelled that way reads as a foreign holder on the desktop.
   `test/test_cli_stop.py::TestDesktopGatewayIdentityParity` pins the desktop copy of the
   subcommand set and module pattern to the Python side, so widening one without the
   other fails a test instead of a user. When a listener exists but none of the pids classify,
   `stop` names the pid(s) — with the cmdline basename when cheap — and exits 1 with SEL
   `reason=unrecognized_listener`, rather than reporting "no gateway running" for a port
   that is occupied.
   Before that refusal, the authenticated shutdown is tried once more, with SEL
   `reason=argv_declined_listener` (the empty-lookup attempt above carries
   `reason=listener_lookup_empty`, so the two paths stay separable). argv is the
   weakest identity a gateway has — every spawn shape has to be taught to the
   patterns, and the desktop app's is not among them — while the per-generation
   secret is published by the gateway at startup whatever its command line reads.
   Answering the request shuts down the answerer, so no pid is guessed or
   signalled on that path, and a listener that does not answer keeps the
   `unrecognized_listener` refusal exactly as before.
   The request is made only once the process that will RECEIVE the secret is
   proven to be this port's gateway (`_verified_loopback_gateway_pids`), because
   the secret mints owner tokens and reachability is not identity. The proof is
   the one `port_resolution._gateway_owns_port` documents, minus its argv step —
   which that contract itself keeps as defense in depth rather than proof —
   plus the start identity and the address: the pid and `.start` token recorded
   in `run/gateway-<port>.pid` (0600 inside the 0700 `run/` dir, on the
   `is_sensitive_path` floor), that token still matching the live pid's, that pid
   among the ones a `127.0.0.1` connect actually reaches
   (`platform_compat.loopback_owner_pids`, which mirrors the kernel's
   most-specific-bind dispatch, so a gateway bound to another address cannot
   vouch for a process squatting loopback), and the pid owned by this account.
   Every step fails closed, and the path denies outright off POSIX where
   `process_owner_uid` reports no owner — the same boundary `_gateway_owns_port`
   draws. `restart` reuses that proof: when a listener was found but the argv
   filter named no incumbent, it resolves the answering pid BEFORE the stop
   (afterwards the identity is gone) and waits for it, since who must release the
   port before a replacement can bind is answered by who answered, not by argv.
4. Terminate each verified PID: `os.kill(SIGTERM)` on POSIX, then SIGCONT
   while the pid still has the start id read before the SIGTERM (through a pidfd on
   Linux; by number only where none can be had), because a gateway
   suspended with Ctrl+Z keeps the SIGTERM pending until it runs again (a running
   one ignores it; `--expect-pid` sends SIGTERM alone). Windows has no
   SIGTERM, and `taskkill /T /F` ends the gateway before its own shutdown
   sequence runs, so there `_stop` first makes the same authenticated
   `POST /api/shutdown` request as the empty-lookup arm, through
   `_report_authenticated_shutdown` with SEL `via=api reason=windows_found_listener`
   and the `Requested graceful shutdown` line. When the gateway accepts it,
   `_stop` waits up to `gateway_shutdown_budget.TOTAL_SHUTDOWN_BUDGET_SECS` for
   the verified pids to exit (`_wait_for_pids_exit`, shared with `restart`).
   A refused request, or a pid still alive after that wait and classified again as
   a gateway (its number may have passed to another process), gets `taskkill /T /F`
   (via `platform_compat.kill_process_tree`) so the gateway's detached
   children are reaped too; its SEL row carries `via=tree_kill`. That walk is bounded by `_STOP_TREE_TIMEOUT_SECS`
   (600 s), not the helper's 5 s default: a tree of about 1,500 processes took
   11.9 s and one of about 2,300 took 158.8 s. A walk past the bound raises
   `TimeoutError`, as does the exact-handle drain after taskkill when it gives up
   while the gateway itself still runs; the command prints that error, never
   reports that pid as "No permission", and exits 1, saying the stop did not
   finish unless another pid was refused. `taskkill /T` exits 128 when any
   process of the tree is gone by the time it reaches it, the gateway itself
   included, so a pid that was alive just before the kill and answers 128 counts
   as stopped. A `PermissionError`
   from the tree kill always reports "No permission" (exit 1). Any other
   `OSError` from it, such as one naming descendants that outlived it, is
   printed when the gateway pid is gone afterwards; that pid counts as stopped
   when it was alive just before the kill.
   Liveness is probed with `platform_compat.pid_exists`
   (a raw `os.kill(pid, 0)` would *terminate* the process on Windows).
5. Waits up to 1s for a signalled or tree-killed pid to exit.
6. SEL audit event logged. On Windows the permission-denied row
   (`pids=[...] port=...`, no `reason=`) also carries `taskkill_exit=[...]`: the
   code taskkill returned for each denied pid, in `pids` order, `None` when it
   gave none.

A worktree removal or a cutover's writes in progress hold the stop off, as they hold
off every restart inside the gateway (see [app-kit-platform](app-kit-platform.md)
§ 52). Right before step 4's SIGTERM on POSIX, and before every authenticated
shutdown request (`_report_authenticated_shutdown`: the empty-lookup arm, the
argv-declined retry and Windows' graceful request), `_refuse_if_held_off` sends the
plain `POST /api/restart/when-idle` read with the local secret over the
owner-verified transport, bounded by `_HELD_OFF_ASK_TIMEOUT_SECS` (5 s). When the
answer carries `held_off` (`removal_in_progress`, or `cutover_in_progress` while
`_MAKE_LIVE_LOCK` is held; a committed cutover has finished its writes and is not
reported) it prints `❌ Not stopping the gateway on port N: a worktree removal is in
progress. Try again once it has finished.` (`a cutover` for the other code), then,
when the gateway's fresh run record names its pid, `To stop it anyway, run: kill
-TERM <pid>` (`taskkill /PID <pid> /T` on Windows), audits `reason=<code>`, signals
nothing and exits 75 (`EXIT_HELD_OFF`). Every other outcome stops the gateway as
before: no local secret, no answer within the bound, a refused peer, an unreadable
answer, or an older gateway whose answer has no `held_off`, so a gateway that no
longer answers is still stopped. The desktop app's "Stop and restart" of an older
gateway runs `kirocrew stop --port N --keeps-grants` (on Linux with `--expect-pid`)
and is held off the same way; `--expect-pid` alone and the service-manager stop of
step 1 do not ask.

## Restart Command

`kirocrew restart --when-idle [--max-wait SECONDS]` restarts only once nothing
is in flight (`cli_restart_idle.py`). It asks the gateway's host-only
`POST /api/restart/when-idle`, sending the local secret only over the
owner-verified transport `update approve` uses. That route READS the quiescence
census (see [slack-gateway](slack-gateway.md), "The restart idle check is a read,
until its last ask"). While the gateway is busy the command prints the counts and
asks again every 10s, for up to `--max-wait` (default 600s; `0` checks once).
When its stdout is a terminal and the gateway names the work (`holders` in the
answer), it adds the sessions and jobs the counts are, for example
`(nightly-sync script (21 s))`, cleaned and redacted again on this side. A
captured run prints the counts alone in its sentences, and so does the busy
marker line. On a busy exit whose stdout is not a terminal, from a process that
is not one Kiro Crew started for an agent (`cloud.aws._in_agent_session`: the
session key, the runtime-agent and sandbox-launch markers, the agent cgroup),
and only when the gateway named holders, the command prints one more line, on
stdout only and immediately before the marker:
`kirocrew-restart-holders {"holders":[...],"holders_more":N}` (compact JSON,
the gateway's `{kind, name, since_secs, count}` entries; `holders_more` counts
the holders left out). Its budget is the Remote Crew hub's stdout handling, as
this build has it: entries are dropped from the end, each added to
`holders_more`, until `instances.token_mint._redacted_output_tail` of that line
and the marker returns them unchanged, which covers the hub's 300-character tail
and its credential redaction (an armour-shaped job name would otherwise redact
the marker away) on a hub of the same build. When no entry passes, no line is
printed. The hub reads it best-effort (see
[instances](instances.md), `GET /api/instances/{id}/update`).
An idle answer is asked a second time at once, before the restart, with `commit`: the
gateway then pauses and fences new turns like the dashboard restart, so a turn admitted
after the first answer reads busy on the second and is waited on (or, past `--max-wait`,
exits busy), and one that would start after it is spooled, not cut. If the restart then
fails, the command asks the gateway to release the pause. A gateway that predates the
two-step check answers the `commit` ask with HTTP 400 or 404; the command then releases
any hold and falls back to the one-step restart on the first idle answer.

`kirocrew restart` (with or without `--when-idle`), Slack `/kirocrew restart` and
`!restart` are explicit commands a person types, so they are the exception to "no
path restarts a running gateway": they stay, and an armed update applies at the
boot after them, like the dashboard and desktop Restart buttons. On an idle answer, or when the connection is refused and no
kirocrew service is running (or `--port` names the gateway), it runs the
restart below. Exits that restart nothing: 75 while still busy, with
`kirocrew-restart-busy {"turns":N,"background":M}` on stderr and as the last stdout
line (a remote caller keeps the head of stderr and the tail of stdout, and an
SSH banner can fill the former); 69 when the gateway has no such route (an
older build: a 401/403/404/405/503 without the route's own refusal code), with
`kirocrew-restart-gate-unsupported` the same way; 78 with
`kirocrew-restart-gate-refused` the same way when idleness cannot be
established (no answer in time, a reset or other I/O error, a refused peer, or
a refused connection while a service runs, since that service's port may not
be the one asked). Without `--port` it also exits 78 before asking anything
when kirocrew units run in both systemd scopes, because the service restart
restarts both and the check can ask only one gateway. Before asking, it also
runs the two refusals the restart below would hit (`_refuse_desktop_supervised`,
and without `--port` `_refuse_service_alias`) and exits 1 with their message and
audit record, as `kirocrew restart` does, with no gate marker: a remote caller
reads a failed restart, not an idle check a forced restart could get past.
Neither applies without `--port` while a kirocrew service runs, because the
restart then restarts that service first. Asking
first would leave the gateway refusing new turns for the gate's 60s hold with
no restart coming. Without `--port` and with
a service running (judged by the predicate `restart_service` gates on:
`linux.is_active()`, or `macos.is_loaded()`, which also finds a gui/<uid> agent
from SSH), only the service's own gateway may answer:
the command sends `{"service_managed_only": true}`, and the route reports
`service_managed` (`launched_as_managed_service()`, the marker the generated
service definition sets). A unit installed before that marker existed runs
without it, so a gateway without the marker asks the service manager
(`service/gateway_identity.py`: the main pid of OUR running unit in each scope
or domain a service restart reaches, read through `gateway_restart._systemd_show`
on systemd with the alias guard's canonical `Id`, against its own pid or its
parent's) and adds `service_identity`. `"other"` (any of those units runs
another process, so the restart would stop work nobody checked) answers
`idle: false` without asking its gate, so its admission is never paused for a
restart that would go to the service, and the command exits 78 on that answer,
as it does on an older gateway's unmanaged answer with no `service_identity`.
`"service"` (every one runs this process) counts as managed. `"unknown"`
(nothing could be read: no trusted `systemctl`, or the query failed) asks the gate; the
command waits on it like any answer and, once idle, restarts the service,
printing that `kirocrew service install` refreshes the old definition. That
line is a hint: nothing needs it run. Any other
body is `400 invalid_body`. The route requires the secret-verified
`internal_auth` mark, not loopback alone, so a cookie-authenticated loopback
caller cannot pause admission. `--max-wait`
without `--when-idle` exits 2. The Remote Crew Update and Restart actions run
`restart --when-idle --max-wait 0` on the remote ([instances](instances.md)).
Without `--when-idle`, `restart` behaves as below.

`kirocrew restart [--port PORT]` restarts a running gateway. Mirrors
`stop`'s service-aware structure:

1. If a systemd/launchd service is active **and** the caller did not
   pass `--port` explicitly, ask the platform to restart it. On Linux:
   `systemctl restart kirocrew.service` in every scope whose unit is running
   — `sudo systemctl` for the system unit, `systemctl --user` (never sudo) for
   the per-user one (single
   atomic operation, smaller down-window than stop+start, and the
   supervisor stays in charge of the lifecycle the whole time). Each scope
   first runs `systemctl reset-failed kirocrew.service` (best-effort: a failure
   does not stop the restart, and the system scope uses `sudo -n`, so this step
   never asks for a password), because the unit's
   `StartLimitBurst` counts operator-requested starts too, so a few planned
   restarts in a row would otherwise leave it stopped with `start-limit-hit`.
   A crash loop after the restart is still capped. The exit
   code of `systemctl restart` is not the verdict: the unit is `Type=simple`,
   whose start job completes the moment the process is forked, so a gateway
   that exits on start still gets exit 0. `service.linux.restart()` therefore
   re-reads the unit (`systemctl show`) for `_RESTART_SETTLE_SECS` (2 s, one
   read per 0.25 s; each read also carries `ExecMainStartTimestampMonotonic`,
   and a stamp that changes inside the window is a death and re-exec the reads
   fell between — a `RestartSec` shorter than the read interval — reported as
   NOT UP; a manager answering `0` or no stamp leaves that check off) and
   returns a per-scope `RestartReport`: a scope is
   restarted only if the unit is `active` at the end of the window; one seen
   in `activating (auto-restart)`, `failed`, `inactive` or `deactivating`
   inside it is reported at once with that state and its `Result` (`exit-code`,
   `start-limit-hit`, …); `activating (start)` is waited for until the
   deadline. A non-zero `systemctl restart` is classified by the unit's state
   right after it — still up or unreadable: a REFUSAL (the manager did not run
   the job), reported with the manager's diagnostic and the restart command
   for THAT scope (`common.system_restart_command_hint()` /
   `common.user_restart_command_hint()`, `sudo systemctl restart kirocrew` /
   `systemctl --user restart kirocrew`); otherwise the job ran and failed
   (`failed`, `activating (auto-restart)`), reported as NOT UP with that scope's
   journal command. The shared `common.restart_command_hint()` the update path,
   the Slack restart-failure hint and the install-time credential warning print
   picks the same way, by two stats and no spawn: only the system unit file
   present → the system command; only the per-user unit file at the remedy's
   location → the user command; neither, or both (a file says nothing about
   which scope runs) → the service-aware `kirocrew restart`. The gateway's
   async update-failure handler awaits it in a worker thread
   (`asyncio.to_thread`): the per-user location is under the account's home,
   which can be a network mount whose stat blocks for as long as the mount is
   disconnected, and on the loop thread that wait would freeze chat and the
   liveness heartbeat together.
   `controller.manual_restart_hint()` stays the unconditional system command on
   systemd (it must never answer the `kirocrew restart` that just failed).
   When the report is not ok
   and a unit is still there, the command exits 1 with one line per scope
   acted on — a scope that restarted reads `restarted`, a refusal names its
   hint, a unit that did not stay up names that scope's journal command — and
   never falls through to the listener path. The headline is per scope too:
   with a unit in both scopes (a stale crash-looping system unit beside the
   working per-user one) it reads `Restarted kirocrew service in the user
   scope; the restart did not take in the system scope`, never "the gateway
   was NOT restarted", which is false for the gateway the operator uses; the
   exit code is still 1 because a scope needs a hand, the shape
   `service uninstall` gives a teardown that finished in one scope. On
   macOS: `launchctl kickstart -k <domain>/<label>` over `gui/<uid>`
   then `user/<uid>` (`service.macos.restart`), so launchd performs the
   kill and the respawn itself and the call is safe from inside the
   gateway being restarted. `launchctl unload` + `load` is not used:
   run from the gateway its `unload` half SIGTERMs the caller before
   `load` runs, leaving the agent down. The deprecated `launchctl
   restart` behaves like `stop` under `KeepAlive` (SIGTERM then
   immediate respawn of the loaded job) and never re-reads the plist.
2. Otherwise (foreground gateway, no service, or `--port` passed
   explicitly to target a non-default dev gateway):
   - First refuse a gateway the desktop app supervises, as `stop` does
     (nothing signalled or spawned, exit 1, `reason=desktop_app_supervised`),
     naming the in-app restart. Dev Fleet's foreground restart asks the same
     check (`desktop_app_supervisor`) before it spawns, so it never reports a
     restart that is then refused.
   - On Linux and macOS (`platform_compat.IS_POSIX`), ask the gateway to restart
     itself in place first (`cli_restart_in_place.py`): `{"restart": true}` to its
     host-only `POST /api/restart/when-idle` with the local secret, sent only over
     the owner-verified transport (see [slack-gateway](slack-gateway.md), "The
     restart idle check is a read, until its last ask"). The gateway decides, and
     only a supervised gateway accepts: it re-execs its own command line with
     `os.execv`, as the dashboard Restart button does, so it keeps its pid, its
     arguments (and so its `--headless`) and its parent, and a supervisor that
     relaunches it keeps its child, which a stop and a detached spawn would hand
     to nobody. Supervised means all three of: no generated unit or plist
     launched it (`launched_as_managed_service()` is false; such a gateway
     reaches this path only with `--port`, and keeps the stop and spawn); stdin
     is not its controlling terminal (`os.tcgetpgrp(0)` raises); and it does
     not lead its process group while its parent is in that group
     (`platform_compat.supervision_shape_failure`). A non-interactive
     shell-script loop and a runit or daemontools-style supervisor pass. A
     gateway started at an interactive prompt (in the foreground, or with `&` or
     `nohup … &`: job control gives each job a group of its own, and a job with
     no redirect also has the terminal on stdin), a detached gateway, one
     started with `setsid`, a systemd unit's main process and an orphan whose
     parent died fail, and the gateway answers
     `403 restart_in_place_unsupervised`, which the CLI answers with the stop
     and spawn below, silently, with the same output and exit code as a restart
     of a gateway that cannot restart in place. That path starts the new gateway
     with the calling shell's environment and the install it runs. The refused
     ask writes one SEL row, and a gateway that does not answer it costs up to
     15 s (`_ASK_TIMEOUT_SECS`) before that path starts.
     Known misses, which keep the stop and spawn: a supervisor that gives the
     gateway a controlling terminal (a loop in tmux or screen without
     `< /dev/null`), a loop typed at an interactive prompt, and supervisors that
     put the child in a group or session of its own (supervisord, s6, tini or
     dumb-init running the gateway directly, a hand-written systemd unit whose
     `ExecStart` is the gateway, a container whose PID 1 is the gateway). Known
     false positive, restarted in place: a same-group parent with no terminal
     that never relaunches the gateway (a script that runs it once and waits, a
     script that starts it with `&` or `nohup … &` and keeps running, since a
     shell without job control gives that job the script's group and the null
     device on stdin, an IDE run configuration, a launcher that does not exec,
     such as `uv run` backgrounded with stdin redirected); the gateway keeps
     running under that parent with its own environment. For a supervised gateway, the pid and the
     run marker do not change on exec, so the command waits for the new
     generation instead: the local secret it reads is non-empty and differs from
     the one the request carried (every boot mints one and writes it after it
     binds) and `/api/ready` answers 200, and where the port's listener can be
     looked up, the process the run marker names holds the port
     (`_gateway_owns_port`, the check the spawn path makes), so a gateway that
     died after writing its secret is never reported by whatever binds the port
     next. It polls every 0.5 s within a budget of the stop timeout plus the
     readiness timeout (30 s + 60 s, 90 s by default), prints the same "still
     starting" line as the spawn path, and waits out a boot-time update apply
     the restarted gateway reports, which makes the wait longer: both waits run
     the one poll loop `cli_server_restart._poll_until_serving`, each with its
     own serving test and the pid its apply check asks about. Success prints
     `✅ Restarted the gateway in place (pid N). Logs: kirocrew logs -f` with the
     pid the run marker names after the restart, then the sign-in or API lines as
     below, and audits `via=in_place`. A gateway that accepted and did not come
     back is reported, never replaced, because a supervisor may be starting it:
     exit 1, "accepted the restart but did not come back within N s", where N is
     the seconds it waited, pointing at `kirocrew logs -f` and `kirocrew status`,
     and audit `reason=in_place_not_back_within=Ns`. A worktree removal or a
     cutover in progress stops the command too: on `409 removal_in_progress` or
     `409 cutover_in_progress` (`cli_restart_in_place.HELD_OFF_CODES`) it prints
     `❌ The gateway refused to restart: <the gateway's sentence>. Nothing was
     stopped.`, audits `reason=<code>`, stops nothing and exits 75 (`EXIT_HELD_OFF`),
     because a stop and spawn would cut that work all the same (see
     [app-kit-platform](app-kit-platform.md) § 52). With `--when-idle` the refusal
     releases the committed hold, as any restart that did not happen does, and exits
     75 without the busy marker, which a Remote Crew hub reads as refused. Nothing
     waits for the work to finish. `409 restart_policy_unusable` (the policy file
     cannot be read) stops the command the same way: the spawned gateway would exit
     on that file. Every other answer falls
     back to the stop and spawn below, unchanged: any other 409 (the gateway names
     its reason in one line first), a 400 from an older gateway that does not know
     the key, a 401/403/404/405/503 (the gateway answers 403 to an unsupervised
     gateway's restart, and to a caller its host-owner check does not verify:
     another user, another namespace, or an agent's sandboxed shell), a refused
     connection, a timeout or reset, a refused ownership proof, an unreadable
     answer, or no local secret to send. The CLI
     also skips the in-place attempt, before it sends anything, when its own
     parent is the gateway it would restart (its parent pid is the pid the run
     marker records): Dev Fleet's foreground restart starts this command from the
     gateway and tells the restart finished by a new gateway pid, which an
     in-place exec keeps.
     Windows,
     whose `execv` starts a new process, always takes the stop and spawn. With
     `--when-idle`, a supervised gateway's restart takes over the committed hold
     on the gateway's side; an unsupervised gateway's refusal leaves the hold in
     place for the stop and spawn.
   - `platform_compat.find_listening_pids(port)` (lsof on POSIX, netstat
     on Windows) to detect a running gateway. If found — OR if the lookup
     tool is absent (`not listening_pid_tool_available()`, so a missing
     tool is not mistaken for a dead gateway) — run the existing `_stop`
     path. When the trusted lookup tool exists but returns no pid, restart
     independently attempts the authenticated shutdown request. An acknowledged
     request always refuses the immediate replacement and tells the operator to
     retry after shutdown completes: neither an absent pid sidecar nor a live
     same-user pid from that sidecar can prove singleton-lock release, because a
     stale pid may be recycled and exit before the incumbent. The second restart
     sees no incumbent and safely starts the replacement.
   - If no incumbent evidence exists (e.g. the user runs `restart` after a
     crash), skip the stop step rather than erroring — the user expects to end
     up with a running gateway either way. The `_stop` call is wrapped in a
     `try / except SystemExit` so a TOCTOU race (gateway exits between the
     listener check and `_stop`'s own lookup → `_stop` calls `sys.exit(1)`)
     does not abort the restart before the spawn. The one exit it passes on is
     `EXIT_HELD_OFF` (75): the stop asks the gateway first, as `kirocrew stop`
     does (see Stop Command), and a worktree removal or a cutover in progress
     ends the restart there with nothing stopped or spawned. The authenticated
     shutdown request of the no-pid branch above asks the same way. This is what
     holds off the restart of a gateway that does not restart in place, such as
     a Windows or an unsupervised POSIX gateway. With `--when-idle` that exit
     releases the committed hold and leaves without the busy marker, as the
     in-place refusal does, so a Remote Crew hub reads it as refused.
   - When a listener IS present but none of the pids classify as a Kiro Crew
     gateway, `_stop` declines it (see step 3 above) and the incumbent list is
     empty, so restart resolves the incumbent through `gateway.lock` instead
     (`_incumbent_from_lock_holder`): a live holder that did not acknowledge the
     shutdown is refused by `_refuse_lock_holder` and no replacement is spawned.
     A gateway booted from a module the classifier does not recognise lands exactly
     there — it holds the lock and `stop` could not signal it — so recognition, not
     the restart path, is what makes the ordinary stop → wait → spawn path run. A
     foreign listener that holds no lock still leaves the spawn to proceed and fail
     on its own bind.
   - Before stopping anything, decide the replacement's mode from this home's
     live gateway (`cli_restart_headless.live_gateway_flags(port)`). The rule:
     a live gateway whose arguments parse with `--headless` is restarted with it.
     The same read keeps `--no-open`, `--no-tunnel` and `--no-crons` (`KEPT_FLAGS`):
     what the person turned off at the start stays off, and a restart opens no
     browser tab. `--approval` is not kept: a launch grant is given by hand at each
     start.
     Whenever a gateway of this data home is alive and the arguments it was
     started with cannot be established, the stop-and-spawn path prints one
     warning line and goes on exactly as a restart that reads no mode does: the
     read never takes a restart away from an ordinary gateway. The in-place
     restart prints no such line, since the exec reuses the gateway's own
     arguments; it reads the mode again from the new generation for its output
     lines and uses this read when that one cannot be made.

     Finding the gateway. `lock_holder(config_dir())` names the holder of this
     home's `gateway.lock`. The gateway takes that lock in `main()` before it runs
     and keeps it until the run ends, so the holder is the gateway process itself.
     When the probe answers held but cannot name the pid (`LockProbeError.held`: a
     Windows mandatory lock hides the pid stamp from every other handle, or a macOS
     lock file has a second hard link, so no stamp is read), the pid comes from the
     gateway's own run record for the restart's port, read with
     `cli_server_peer._recorded_gateway_pid`, the same read `kirocrew stop` uses
     for this case. That record (`run/gateway-<port>.pid` and its `.start` token)
     is written by the gateway process itself (`os.getpid()`), the same process
     that holds the lock, on a background thread after its listener is bound. It
     counts only while fresh: its start token still matches the live pid's. When
     the probe cannot tell whether the lock is held at all (`LockProbeError`
     without `held`), a fresh run record names the gateway in the same way: it is
     the identity the stop acts on when argv names nobody
     (`_verified_loopback_gateway_pids`), so the mode is read from the process the
     stop would end. Only with no fresh record does the restart look at the port:
     a listener that classifies as a Kiro Crew process (`_is_kirocrew_process`,
     the filter the restart applies to its incumbents), or a host where the
     listener lookup tool is unavailable, counts as a live gateway whose
     arguments are unknown.

     A pid stamped in the lock file is weaker than one the kernel names. Where
     `/proc/locks` names no owner (macOS, and Linux on btrfs subvolumes or
     overlayfs), `lock_holder` answers with the stamp (`source="recorded_pid"`),
     which carries no start token: a gateway that could not stamp the file (it
     had a second hard link at the time) leaves an older stamp whose number can
     belong to another live process by now. So for a stamped holder a fresh run
     record, when there is one, names the gateway instead of the stamp. With no
     fresh record the stamped pid is read, and if its command line has no
     `gateway` element nothing shows it is the gateway, so the mode counts as
     unknown. A holder the kernel names (`flock_owner`, `home_anchor`) is read
     as it is, whatever the record says.

     Reading its arguments. Once the pid is known, its argv is read once with
     `platform_compat.process_argv`, which tells a failed read (`None`) from a
     readable argv:
     - Linux: the NUL-separated `/proc/<pid>/cmdline`, element for element. An
       empty one (a zombie) is a failed read.
     - macOS: the `KERN_PROCARGS2` vector (`darwin_process_argv`), in process, with
       no external tool; the kernel answers it for the same user or for root.
       Element for element, empty arguments included: only the exec path's
       8-byte alignment padding is skipped, never an empty argv entry. An argv of
       only empty strings reads as unreadable (`None`), so the callers fall back to
       the executable path.
     - Windows: the command-line string from `process_command_line`: first
       `NtQueryInformationProcess` in process (`windows_command_line`), then the
       `Win32_Process.CommandLine` string from the system PowerShell (10-second
       timeout) when that read fails, split by the Microsoft C runtime's argv
       rules (`windows_command_line.split_command_line`), so without the quotes. The pid
       usually comes from the run record, because the lock hides the stamp. A
       read that answers `""` logs `process command line unread: pid=<pid>
       reason=<reason> elapsed_ms=<ms>` once per pid and reason
       (`process_command_line_log`): WARNING for `no_powershell`, `timeout`,
       `exit_nonzero`, `spawn_error` and `decode_error`, DEBUG for
       `empty_output` (a gone process). It never carries the command line.
       Each reason remembers at most 1024 pids, so gone processes never use up a
       failure's budget; past a reason's cap, the 1st, 2nd, 4th, 8th, ... unlogged
       read still writes its line with `unlogged_past_cap=<n>`.

     The read is not retried: no retry count exists for this probe. The first
     `gateway` element is the subcommand, since every launch shape (`kirocrew`,
     `python -P -m kiro_crew`, a launcher, a Windows `python.exe` started by
     `kirocrew.exe`) puts only the program, interpreter options and top-level
     options before it. The elements after it are parsed by
     `cli_gateway_arguments.gateway_parser()`, which holds exactly the arguments that
     `cli_gateway_arguments.add_gateway_arguments` gives `main()`'s own `gateway` subparser, with
     `parse_known_args`. So an abbreviation such as `--headl` counts, and the text
     `--headless` inside another argument's value (`--seed "x --headless"`) or after
     `--` does not. Arguments this parser does not know are ignored: a gateway
     started by another build may carry a flag this build lacks, and the gateway
     never starts with an argument its own parser rejects. An ambiguous
     abbreviation (`--h`, `--he`) or `--help` is a parse failure; a parse error
     raises inside the helper, and argparse prints nothing and does not exit. A
     quote is an ordinary character of an element: on Windows `process_argv` splits
     the command line as the process itself did, and the installer helper quotes
     every argument of the gateway it starts.

     With `--port` naming the port of another data home's gateway, the mode still
     comes from this home's holder, never from the process on that port: a
     headless gateway of this home keeps `--headless`, and another home's headless
     listener does not make this restart headless. The stop and the later lock
     guards then act as they do without this read.

     No row ends worse than a restart that reads no mode; the row that parses
     `--headless` ends better.

     | This home's gateway | Its command line | Restart | Compared with a restart that reads no mode |
     |---|---|---|---|
     | Pid known (named by the lock, or by the fresh run record), argv cannot be read. Needs: Linux, a restart by another non-root user under a `hidepid=` mount, or a holder that exits between the probe and the read; macOS, a restart by another non-root user; Windows, the system PowerShell (`System32\WindowsPowerShell\v1.0`) missing or WMI silent for 10 seconds | Not read | Warns on stderr, then goes on as a restart that reads no mode | Same: that restart restarts it as an ordinary gateway. Another user under `hidepid=` or on macOS cannot signal it either. A Windows gateway started elevated and restarted from a shell that is not: WMI returns no command line, and the stop refuses that listener as unrecognised |
     | Lock held, pid unreadable, no fresh run record for the port. Needs: Windows before the gateway has written its record (it is written after the listener binds); Windows for the whole life of a gateway whose record was never written or is never fresh (the write failed, the marker lock was unavailable, the record already named another live gateway, or the host reports no start token); Windows for the LTS sign-in screen (`lts_signin_gateway`, which holds the lock and writes no record); Windows when another lock probe (`kirocrew stop`, `kirocrew gateway-pid`, the desktop app's recovery poll) holds the probe byte at that instant while no gateway runs; macOS, and Linux on a filesystem where `/proc/locks` names no owner (btrfs subvolumes, overlayfs), when the lock file has a second hard link and there is no fresh record | Not read | Warns, then goes on | Same: where the stop ends the gateway the lock frees and an ordinary gateway starts; with no gateway running it starts one |
     | Lock held, pid unreadable, and the restart's port is not the one this home's gateway serves (`--port` naming another port, or a gateway started with `--port` while `dashboard.url` names another) | Not read | Warns, then goes on | Same: the restart finds no listener on the port and refuses on the lock it cannot resolve |
     | Lock names a stamped pid (`source="recorded_pid"`), no fresh run record for the port, and that pid's command line has no `gateway` element. Needs: macOS, or Linux where `/proc/locks` names no owner. Either another `kirocrew` command holds the lock for a moment (an app uninstall clearing session pointers), or the stamp is an older one whose number another process now carries | Read, not a gateway start | Warns, then goes on | Same: that restart restarts it as an ordinary gateway; the later lock guards still refuse a holder that stays |
     | Probe cannot tell whether the lock is held, there is no fresh run record for the port, and a Kiro Crew process listens on the port, or the listener lookup tool is unavailable. Needs: `gateway.lock` deleted under a running gateway, on macOS and on Linux where `/proc/locks` names no owner (btrfs subvolumes, overlayfs); a lock file that cannot be opened, on those same hosts and on Windows (on other Linux filesystems `/proc/locks` names the live owner first and this row is not reached); Linux when a forked child holds the lock of an acquirer that is gone while a Kiro Crew process still listens; a host without `lsof` (POSIX) or `netstat` (Windows) in the trusted system directories, in any of these states | Not read | Warns, then goes on | Same. When `gateway.lock` was deleted the restart ends with a fresh ordinary gateway, once the stop frees the home. When the lock file cannot be opened or a forked child holds the lock, the restart stops the gateway and then refuses to start a replacement, leaving nothing running. Without a lookup tool and with no gateway running, the restart refuses on the lock it cannot resolve; with one running, it asks it to shut down over the authenticated endpoint and then refuses to start a replacement, unless the stop freed the home |
     | Alive, ambiguous abbreviation or `--help` after `gateway` | Cannot be parsed | Warns, then goes on | Same: no gateway starts with these |
     | Alive (pid named by the lock or the fresh run record) | Parses with `--headless` | Restarts with `--headless` | Better: that restart drops `--headless` |
     | Alive (pid named by the lock or the fresh run record) | Parses without `--headless`, unknown arguments ignored | Restarts ordinary | Same |
     | Alive, named by the kernel (`flock_owner`, `home_anchor`) | Has no `gateway` element (another `kirocrew` command holding the lock for a moment, such as an app uninstall clearing session pointers) | Restarts ordinary; the later lock guards still refuse a holder that stays | Same |
     | None | Not read | Restarts ordinary | Same |
     | Probe cannot tell whether the lock is held, there is no fresh run record for the port, and no process the argv classifier (`_is_kirocrew_process`) recognises listens on the port | Not read | Goes on as ordinary. With no listener at all nothing is stopped and the lock guard refuses. A listener the classifier does not recognise is not stopped either: the authenticated endpoint is asked only when a fresh run record proves who answers it, and there is none in this row | Same |

     Two states the run record settles, which a read of the lock alone gets wrong:
     - `gateway.lock` deleted under this home's headless gateway whose command
       line the classifier does not recognise (a top-level option before
       `gateway`, as in `kirocrew -v gateway --headless`, or on macOS when `ps`
       does not answer within 2 seconds). The stop ends that gateway through the
       authenticated endpoint on the strength of its fresh run record, and the
       mode is read from that same record's pid, so the replacement keeps
       `--headless`.
     - A lock file that had a second hard link when the gateway started carries
       no stamp for it, and an older stamp can name another live process. The
       fresh run record names the gateway, and its command line is the one read.

     Known gaps, each read from the code and not reproduced on a host:
     - A stamped holder with no fresh run record, when the stamped number now
       belongs to a process whose command line does have a `gateway` element
       (another data home's gateway): that process's mode is read. It needs a
       gateway that wrote neither its lock stamp nor its run record, on a host
       where the kernel names no lock owner, beside a pid reused by another
       gateway.
     - The mode is read once, before the stop. A different gateway that takes the
       home between the read and the stop is restarted in the mode that was read,
       in either direction. A restart that reads no mode has the same race for
       every argument it carries, and closing it needs a stop bound to the
       identity that was read, which `kirocrew stop` does not have on this path.

     The warning line, on stderr, printed before anything is stopped:
     `⚠️  Could not read how the running gateway was started, so this restart starts it with the dashboard. If it was headless, run kirocrew stop --port <port> and then kirocrew gateway --headless --port <port>.`
     `<port>` is the port the restart resolved, so both commands reach this gateway
     when it was started with `--port`.
     The restart then runs and is audited as any other. No refusal comes from
     this read: the replacement is spawned with the flag that was read, so
     nothing reads `--headless` and then fails to carry it.

     Two costs are accepted:
     - A live headless gateway whose arguments cannot be established (the first
       seven rows of the table) is restarted with the dashboard, after the warning.
       On Windows that includes a restart before the gateway has written its run
       record, and a restart when the PowerShell read fails or times out.
     - When the headless gateway has crashed or is stopped, `kirocrew restart`
       starts an ordinary gateway; start it again with `kirocrew gateway --headless`.
       `--no-crons` and `--no-tunnel` are not kept across a restart either.

     What keeps `--headless`, and what does not:
     - Kept: `kirocrew restart` of a foreground gateway (this rule), and the
       in-app restart and the restart after an update, which re-exec with the
       gateway's own arguments (`updates_apply._restart_gateway`).
     - Kept: a gateway installed with `kirocrew service install --headless`.
       The systemd unit and the launchd agent carry `--headless` in their own
       command line, so a start by the service manager, at boot, after a crash
       or from `kirocrew restart` while the service is active, is headless. The
       service path of `kirocrew restart` reads no process: after the manager
       restarts the unit it reads the start command of each scope it restarted
       (`service.controller.restarted_headless`) and prints the API address and
       `kirocrew token --bearer` for a headless one, the ordinary sign-in line
       otherwise, after a `mode: unknown` line when it cannot be read. `kirocrew
       service install` run again without a flag keeps the mode.
     - Not available: a gateway the desktop app supervises, which the app starts
       with its own fixed arguments.
   - Spawn a detached `kirocrew gateway` via `subprocess.Popen`, stdin set
     to `subprocess.DEVNULL`, and stdout + stderr redirected to
     `~/.kiro/crew/gateway.log` (the same file the `kirocrew logs` command
     tails for foreground gateways). Detach is per-platform: POSIX uses
     `start_new_session=True`; Windows uses `creationflags=CREATE_NO_WINDOW
     | CREATE_NEW_PROCESS_GROUP` (there is no setsid) — both via
     `platform_compat`. The replacement owns a hidden console, so the console
     programs it starts inherit it instead of each opening a visible window.
     The spawn returns immediately, the command then waits for readiness
     (next bullet), and the user can follow logs via `kirocrew logs -f`.
   - Report success only once the replacement answers `/api/ready` and its
     run marker records a pid that differs from the previous gateway's pid
     when one is known (`_wait_gateway_ready`). Only this fork path verifies
     readiness before printing success. A replacement that exits prints
     `Replacement gateway (pid N) died immediately (exit status S)` and exits
     1 at once. It says `Nothing is serving port P` only when a probe of
     `/api/ready` gets no HTTP answer; when the port still answers HTTP (even
     a 404 from an unrelated server), it prints `Replacement gateway (pid N)
     exited at once (exit status S). Port P still answers HTTP.` without
     claiming the listener is a gateway, names the live `gateway.lock` holder
     when the lock names one, and calls it the desktop app when it runs from
     the `backend-dist` bundle (`_died_replacement_message`). Exit code and
     audit record are the same in both cases. On Windows a replacement that
     exits with status 0 is not reported this way: a boot-time update apply
     re-execs, and Windows `os.execv` ends the waited process with 0 while a
     successor starts, so the wait keeps probing the port until the deadline
     (`_poll_until_serving`). One still running at the
     deadline prints `Replacement gateway (pid N) did not become ready within
     Ns. It is still running but not serving port P.` and exits 1. When the
     waited process exited with that Windows status 0 and nothing serves by the
     deadline, the second sentence reads `It exited with status 0 to hand off
     to a new process, which is not serving port P.` instead. When the
     last probe before the deadline got a 200 that `_replacement_is_serving`
     could not tie to the replacement (for example the best-effort marker write
     failed, so the marker is missing or still names the old pid), it prints
     `Port P answers /api/ready, but within Ns restart could not confirm that
     replacement gateway (pid N) is the one serving it.` instead, warns that a
     re-run would stop it, names the `run/` directory to check for
     writability, audits `reason=replacement_unconfirmed_within=Ns` and
     exits 1. The readiness deadline is read from the environment each time
     the fork path runs: it defaults to 60 s because a loaded install can take
     25-35 s to
     boot; `KIROCREW_RESTART_READY_TIMEOUT` overrides it, fractional values
     round up to whole seconds, the result is clamped to 15..180 s, and an
     unset, non-numeric, non-finite, zero or negative value falls back to the
     default. A set value that falls back or gets clamped prints one
     `KIROCREW_RESTART_READY_TIMEOUT='V' ...; using Ns.` line to stderr. When
     the deadline exceeds 15 s, the wait prints one `Still starting (Ns
     elapsed), continuing to wait...` line on the first check after 15 s. The
     service path (step 1) does not use this deadline and is unchanged. On
     both paths, the token-URL wait after a successful restart keeps its
     fixed 15 s budget. It runs only when stdout is a terminal
     ([sign-in links print to a terminal only](#the-startup-and-restart-sign-in-links-print-to-a-terminal-only)).
3. SEL audit event logged with `via=service` or `via=fork pid=<n>` so
   the audit trail distinguishes the two paths.

## Service Management

`kirocrew service {install,uninstall,status}` registers the gateway
with the OS service manager so it survives SSH disconnects, restarts
on crash, and starts on boot. Implemented in `src/kiro_crew/service/`.

On Linux, `service/linux.py` keeps the verbs that read and drive an installed unit:
`user_unit_installed`, `user_unit_active`, `user_unit_path`, `is_active`, `is_up`,
`alias_holder`, `stop`, `restart` with its settle window, `confirm_installed_unit` (the same
window after an install), and `status`. The rest lives in
its owners, and new work for each part goes to its module:

| Module | Owns |
|---|---|
| `service/linux_unit.py` | the unit and overrides-file paths (`UNIT_PATH`, `ENV_FILE_PATH`), the `sd_booted(3)` directory (`_SYSTEMD_BOOTED_DIR`) both install and uninstall read, the service account (user, group, uid, home, linger) and `render_unit` |
| `service/linux_systemctl.py` | privilege (`_privilege_prefix`, `_sudo_run`, `ServiceInstallError`), `_systemctl` in either scope, and one scope's unit state (`_UnitState`, `_unit_state`, `_stale_unit_lines`) |
| `service/linux_install.py` | `install`: the root-owned unit and overrides-file writes, the SELinux refusal and its user-unit remedy, the AppArmor profile install and removal, and turning linger on for the unit's account (`enable_service_account_linger`) |
| `service/linux_uninstall.py` | `uninstall`: the ownership decision `_owned_unit`, the per-scope teardown arms and `UninstallReport` |

`kiro_crew.service.linux` is a mirror facade over those four owners, lowest layer first.
Every name `linux.py` held before the split still resolves as
`kiro_crew.service.linux.<name>` and is the same object, and a patch through it reaches
every owner that binds the name. An owner imports only the owners listed before it, never
the facade, and the owners log as `kiro_crew.service.linux`. `test/test_linux_facade.py`
pins the contract.

- **Linux** (`current_platform() == SYSTEMD`):
  - Unit file: `/etc/systemd/system/kirocrew.service` (root-owned).
  - Install: `sudo install` writes the unit, reading it from a pipe
    (`/dev/stdin`), never from a path the user can write, then `sudo systemctl
    daemon-reload && sudo systemctl enable --now kirocrew.service`, then
    `sudo loginctl enable-linger <uid>` unless a case below skips it.
    First, before any `sudo`, `install()` refuses a host that systemd did
    not boot (`sd_booted(3)`'s test, `/run/systemd/system` absent). Such a
    host still has `systemctl` on PATH, which is all `current_platform()`
    reads, but no system manager could ever start the unit, so the refusal
    writes nothing and points at `kirocrew gateway` under the host's own
    supervisor or boot script, with `KIROCREW_SUPERVISED=1` for the managed
    loop-stall budget.
    Privilege is resolved per call: already-root (euid 0) skips `sudo`
    entirely — required on minimal container / `root`-login images that
    ship no `sudo` binary — and a non-root caller with no `sudo` fails
    with a clear `ServiceInstallError` rather than an uncaught
    `FileNotFoundError`. A unit write that `sudo install` refuses ends with
    the no-service fallback: keep `kirocrew gateway` running under tmux or
    screen, or ask an administrator for sudo access. On a host that needs the
    AppArmor profile and has none on disk, neither ours nor one written by hand for
    this launcher, it instead says that agents cannot run in their sandbox without
    one, and prints one command for an administrator that writes and loads it, or why
    there is none (`apparmor.without_sudo_advice`). A write or a load that fails leaves no
    file, so the command can be pasted again.
    `cli.sh`'s Next steps
    mark the `service install` line `asks for sudo on Linux` for the same reason
    (run without `sudo` in front: a root `HOME` would write the installer's venv
    path into the unit again). Where the AppArmor profile is missing, they name
    this line before `kirocrew gateway`, since the install refuses beside a running gateway.
    That refusal names the port the gateway recorded in its data home.
    When `KIROCREW_HOME` is set, those Next steps (and `install.sh`'s, and
    the ending that replaces them on a host that cannot run the KAS engine)
    first name that data home as an absolute path and print the
    `export KIROCREW_HOME="..."` line for the shell profile, since every
    later command resolves the home from it. Both installers first expand
    a leading `~` in `KIROCREW_HOME` against `$HOME`, as every command does.
  - The gateway runs as `User=<account> Group=$(id -gn <account>)`, the
    account being `$SUDO_USER` when it names a non-root account, else
    `$USER`, else `$LOGNAME`, else the passwd entry of the process's uid
    (`_current_user`). Every elevated
    executable is a stock system program, not a kirocrew one; the module
    docstring in `service/linux.py` names the current set for the whole
    family, and records what escalating the AppArmor step's
    interpreter does and does not guarantee. [security](security.md)
    carries the reasoning behind that step's four tools.
  - **Environment**: values are captured from the installer's environment
    into the unit's `Environment=` lines at install time
    (`service_environment()` in `service/common.py`) — this is how
    `KIROCREW_PORT=5477 kirocrew service install` binds a non-default port.
    `KIROCREW_NODE_BIN_DIR` is captured the same way, but only when it names
    one absolute directory with no `:`; any other value is dropped. The
    gateway puts that Node ahead of nvm's on the MCP search path (see
    [mcp](../../architecture/mcp.md)), so without it a service on Amazon
    Linux 2 runs `npx` servers on an nvm Node that does not load.
    `PATH` is the installer's, behind `~/.local/bin`, mise's shims, the nvm
    version bin dirs found on it, and the system dirs (`service_path()`).
    An installer entry that is not absolute (`.`, `node_modules/.bin`), or
    that has a control character, is left out, as the cutover's `PATH` leaves
    it out (`inheritable_path_entry()`). So is an entry inside an AppImage
    mount, as written or resolved (`config.paths._in_ephemeral_tree`), which
    goes away when the app exits.
    Under `sudo`, whose `secure_path` names no nvm dir, entries under root's
    home are dropped and the `SUDO_USER` account's nvm Node is read from its
    passwd home instead: `~/.nvm`, then `~/.config/nvm`, the version
    `alias/default` names (none when it names `system`),
    else the newest installed. Only files are read;
    nothing in that home runs as root.
    Only the keys `service_environment()` names are captured; any other
    variable of the installing shell is absent under the service (see the
    Credentials bullet below for the ones the installer reports).
    The unit also reads `EnvironmentFile=-/etc/kirocrew/kirocrew.env`, an
    operator-editable file the installer seeds create-if-absent (a reinstall
    never clobbers edits). systemd applies the file AFTER — and overriding —
    the baked `Environment=` lines, so editing it and running `sudo systemctl
    restart kirocrew` changes a value (e.g. the port) without reinstalling.
    Uninstall removes the file and its `/etc/kirocrew` directory.
  - **Credentials are deliberately NOT captured.** Both baked locations are
    world-readable — the unit lives in root-owned `/etc/systemd/system` and the
    override file is installed `0644` — so a model credential placed there
    would be readable by every local user on the host. `service_environment()`
    therefore carries no credential — its only installer-derived values are
    `PATH`, `KIROCREW_KIRO_BIN`, `KIROCREW_NODE_BIN_DIR`, `KIROCREW_PORT` and
    `KIROCREW_HOME` (a relative value is joined to the cwd without collapsing
    `..`; a leading `~` is kept for the service to expand against the baked
    `HOME`; never baked when `KIROCREW_POD` is set, since `pod down` deletes a
    pod's home; so the service runs the installer's crew rather than a fresh
    one in `~/.kiro/crew`) (it also returns `HOME`,
    `LANG` and `LC_ALL`) — and a test pins the absence so a future "just
    propagate it" change fails.
    Consequence: a `KIRO_API_KEY` exported in the installing shell does not
    reach the service, the readiness probe (which forwards that variable from
    the *gateway's own* environment) sees no credential, and unless a
    `kiro-cli login` credential store under the baked `HOME` supplies one
    instead, the dashboard reports a signed-out state on a host where `kiro-cli`
    itself is authenticated. `install_service()` prints a warning naming the
    variable and the remedy when it detects that case, and `~/.kiro/crew/.env`
    is the supported home — `load_credentials()` reads every key from that file
    into the gateway environment at boot and forces `0600` on it first. The
    warning is diagnostic only: it is non-fatal by construction, since the unit
    is already written and started by the time it runs. `kirocrew doctor` reports
    the same condition next to its `kiro login` line — the one output where the
    contradiction is visible, since that line runs `whoami` with the inherited
    environment and reports signed in. With `KIROCREW_HOME` set, both reports
    add a caveat to confirm the service's home: a unit installed from a shell
    with another value, or an override file that sets its own, runs a
    different home and reads a different `.env`. Doctor's report is gated on a service
    definition existing (`installed_unit_path()` — the system unit file, or,
    when it is absent, the per-user unit the calling account's own manager
    has loaded, read from the `FragmentPath` it reports via
    `linux.user_unit_path()`, which answers only for a LOADED unit whose
    canonical `Id` is `kirocrew.service` — a blank or malformed `show`
    answer, a mask, an unparseable unit (`bad-setting` / `error`) and an
    alias yield nothing, so doctor never reads as the definition a file the
    manager runs nothing from; the same gate feeds doctor's managed-marker
    check, since `render_unit(user_scope=True)` bakes the same
    `Environment=` lines): without one the gateway runs
    in the foreground and inherits the invoking shell, so the credential does
    reach it and a warning would be a false positive. It is **advisory only** —
    never appended to doctor's `issues`, which is the exit-code channel — since
    that gate establishes a definition on disk, not that the serving gateway
    lacks a credential; a fall-back login store, or a stopped unit beside a
    foreground `kirocrew gateway`, both leave the host healthy while the check
    fires.
    The same holds for the host variables `service/inherited_env.py` lists:
    the AWS SDKs' container credential and region settings
    (`AWS_CONTAINER_CREDENTIALS_FULL_URI`, `AWS_CONTAINER_CREDENTIALS_RELATIVE_URI`,
    `AWS_CONTAINER_AUTHORIZATION_TOKEN`, `AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE`,
    `AWS_REGION`, `AWS_DEFAULT_REGION`, `AWS_EC2_METADATA_DISABLED`) and, under
    systemd only, `SSH_AUTH_SOCK`. None is baked, since the container
    authorization value is a bearer credential. `install_service()` prints the
    names the installing shell sets non-blank that neither
    `service_environment()` nor `.env` (nor, under systemd, the unit's
    `EnvironmentFile=` `/etc/kirocrew/kirocrew.env`) supplies, with the same
    `.env` remedy (`touch` and `chmod 600` first, then `NAME=$NAME` lines for
    the shell to expand), on both platforms and non-fatal by construction;
    `kirocrew doctor` prints the same note under the same installed-definition
    gate, advisory only, and builds the note before it asks that gate. Only
    names are printed, never a value. The inline authorization token
    is left out when `AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE` is also set,
    because the SDKs read the file in preference. `SSH_AUTH_SOCK` is not
    checked under launchd: the session spawn's `_resolve_ssh_auth_sock` finds
    launchd's agent socket itself, and that path changes at each boot, while
    on Linux it finds only per-login sockets, so a fixed socket path is lost
    and only a socket outside the paths it globs is named.
    Both notes check and name the `.env` the service reads
    (`common.service_dotenv()`): under `sudo kirocrew service install` on
    systemd that is the one under the passwd home of `SUDO_USER`, the account
    the unit runs as, not the elevated process's own (root's under `sudo -H`),
    and the note says to run the remedy as that account so it keeps owning the
    file. With `KIROCREW_HOME` set, or on launchd, the installer's own `.env`
    is named.
  - Boot survival of the GATEWAY via `WantedBy=multi-user.target` needs no
    linger — the gateway is a system-level unit, and linger is a user-service
    concept. The AGENT RUNTIMES are a separate matter: the unit bakes
    `XDG_RUNTIME_DIR`/`DBUS_SESSION_BUS_ADDRESS` for the service account, so each
    runtime scope is created under that account's `user@<uid>.service`, which
    logind stops when the account's last login session ends unless linger is on
    — killing in-flight scoped runtimes and dropping later spawns to the
    unscoped path (no cgroup ceilings). `install_service()` therefore turns
    linger on itself (`enable_service_account_linger`), after the unit is up and
    beside the headless-auth warning above, unless `loginctl show-user` reports
    it already on: one `loginctl enable-linger <uid>` through the same privilege
    path, `loginctl` from a trusted system directory, the numeric uid because it
    resolves where root's name lookup may not, and a line naming
    `sudo loginctl disable-linger <uid>` to undo it. An account logind does not
    track (no session and no linger, so `show-user` exits non-zero) is acted on
    too: it is the case with no user manager at all. It runs on every install, a
    re-install included, so linger turned off by hand comes back on at the next
    `service install` and the line says so. A failed call prints a warning
    naming `sudo loginctl enable-linger <uid>`; the install outcome never
    changes. Nothing is done or printed when linger is reported on, when no
    trusted `loginctl` exists, when the account's uid does not resolve (the unit
    then bakes no user bus), or on a host with no per-user manager unit for that
    uid (`pod.runtime.user_manager_unit`, the test `kirocrew doctor` reports by),
    where linger has nothing to keep.
  - An install made before that step existed gets the step once, from the
    gateway (`service/linger_keep.py::catch_up_once`), at gateway start before the
    agents slice limits (`slack/gateway_runtime/process_entry.py`). This applies
    the 2026-11-11 decision to older installs; it extends that decision. A record in
    the account's own home from the password database
    (`~/.local/state/kiro-crew/service-linger-step-<host>.json`, not the data home, so
    a unit pointed at a new data folder still finds it; `<host>` is the host's
    `/etc/machine-id`, else its host name, so a home that several hosts share keeps
    one record per host) says the step ran: `service install`
    writes it after its linger step (`linger_keep.note_install_step`), and the
    catch-up writes it whatever its outcome, so the step never runs twice and
    linger turned off by hand afterwards stays off. With no record the catch-up
    acts only for the account the process runs as, only when `/proc/self/cgroup`
    puts the process in `/system.slice/kirocrew.service`, only when the linger
    probe does not report on, and only when the unit file is older than
    `STEP_SHIPPED_AT` (when the step reached main): a newer or unreadable unit may
    come from an installer that ran the step, so it is recorded and left alone. A
    host with no per-user manager for the uid is skipped, as the install skips it.
    A claim is written before `loginctl` runs, and a record that cannot be written
    leaves linger alone. An install run as root writes no record (that data home is
    not the service account's; the fresh unit file keeps the catch-up away). It
    runs `loginctl enable-linger <own uid>` with no sudo: logind allows an account
    to set its own linger through polkit (`set-self-linger`). It logs one WARNING line,
    with `sudo loginctl disable-linger <uid>` to undo it; without polkit logind
    answers `Access denied` and one WARNING names the sudo remedy. Pinned by
    `test/test_service_linger_keep.py`.
  - Crash-loop safety: `StartLimitBurst=3 StartLimitIntervalSec=300`
    (`linux_unit.START_LIMIT_BURST` / `START_LIMIT_INTERVAL_SECS`), under both
    `[Unit]` and `[Service]`: systemd 219 reads them only from `[Service]`, so a
    unit written before v0.10.0, which carries them under `[Unit]` alone,
    keeps 219's own 5 starts in 10 seconds there, which `RestartSec=10` never
    reaches.
  - No core files: `LimitCORE=0`. With `core_pattern` piped to
    `systemd-coredump`, a crashed gateway cannot exit, or restart, until its
    core has streamed, which can take that service's whole 5-minute cap. It
    sets the hard limit too, so every process the gateway starts inherits it;
    an operator who wants core files sets `LimitCORE=infinity` in a drop-in
    (`systemctl [--user] edit kirocrew`). An installed unit keeps its text
    until `kirocrew service install` re-renders it.
  - No journal level prefix: `SyslogLevelPrefix=no`. stdout and stderr go to
    the journal, where a line that starts with `<N>` would set its own
    priority. The gateway writes no such prefix itself, so one can only come
    from a logged value that holds a line break. With the setting off every
    line is filed at the stream's own priority, its text unchanged. An
    installed unit keeps its text until `kirocrew service install` re-renders
    it.
  - **A Windows and a WSL gateway cannot hold one home together.** File locks do
    not cross between the two systems, so `GatewayLock.acquire` also holds
    `<home>/gateway-system.lock` open (`gateway_system_guard.py`). Windows opens
    it for reading and shares reads only, which refuses WSL's open for writing;
    WSL holds it open for writing, which refuses that open on Windows. The hold ends
    with the process. Windows always takes it. WSL takes it unless the home is
    positively on a local Linux disk. No other host does. A start waits up to 3
    seconds for the file, because another program can have it open for a moment, and
    then exits 1 with the other system's name. A gateway from before this file
    existed does not hold it. Deleting the file while a WSL gateway runs ends its
    protection.
  - **A home another gateway already serves is not retried.** `kirocrew
    gateway` takes `<home>/gateway.lock` before it binds anything. One
    predicate decides whether a refusal is the kind a restart cannot heal:
    `GatewayLock._serving_verdict` in `gateway_lock.py`, the serving-holder
    predicate, asked about the process `/proc/locks` positively identifies as
    the lock's acquirer (of the lock file, or of the home directory when the
    file has been deleted or replaced) and never about the pid the lock file
    merely records. It carries four conjuncts, each measured once: that
    acquirer is alive; it holds the configured dashboard port (one listener
    enumeration, `platform_compat.find_port_listeners`, filtered to the
    owner's own sockets; on a host without `lsof`, where that is always empty,
    and with `127.0.0.1` as the probed address,
    `platform_compat.process_owns_loopback_listener` with `ipv4_only` answers
    this and the next conjunct from `/proc`, counting no `::` socket); it
    holds it AT the address the probe reaches — the address this gateway is
    configured to bind (`KIROCREW_BIND` when it parses as an IP address; an absent override or the IPv4 wildcard `0.0.0.0` is
    probed at `127.0.0.1`, the IPv6 wildcard `::` at `::1` because the
    dashboard binds it `IPV6_V6ONLY` and a v4 connect never reaches it) — with
    the owner's wildcard binds covering that address by family only
    (`0.0.0.0` covers any v4 host, `::` covers v6 hosts and not v4 ones), and
    an unreported address or family counting as unknowable, never as covering;
    and it answers HTTP there. The address conjunct is what ties port ownership
    and HTTP health to ONE process: port ownership alone is address-agnostic,
    so without it a stranger answering at the probe address on the same port
    would be credited to a lock owner bound elsewhere. Only all four make
    `GatewayLockError.live_holder` True — a sibling gateway serving the home,
    which this one can displace on neither front while it lives — and then the
    process exits `gateway_lock.LIVE_HOLDER_EXIT_CODE` (78, `EX_CONFIG`: two
    supervisors pointed at one home is a host configuration, and the remedy is
    to change it); the unit's `RestartPreventExitStatus=` names that code, so
    a `Restart=always` unit goes `failed` once with the refusal in the
    journal instead of relaunching every `RestartSec` against a refusal the
    sibling keeps permanent (bounded by StartLimit* on the shipped unit,
    unbounded on a unit without them). When the lock file's own acquirer is the
    one serving, that refusal is worded for a person who ran `kirocrew gateway`
    a second time, usually after losing the tab or the URL: it leads with
    `Kiro Crew is already running for this home at http://<probed
    address>:<port> (pid N).`, names `kirocrew token --port <port>` for a
    sign-in link when the probed address is `127.0.0.1` (the only address that
    command dials), keeps `kirocrew stop` or another `KIROCREW_HOME` as the way
    to start a separate one, and puts the lock facts on its last line. On an
    LTS start with no sign-in, which refuses both `kirocrew token` and
    `kirocrew stop`, it names neither: it points at the sign-in link the
    running process printed in its terminal or log, and keeps another
    `KIROCREW_HOME`. An acquirer that does not hold this start's port but
    recorded another one in `<home>/run/gateway-<port>.pid` (a second start
    with another `KIROCREW_PORT`, `--port auto` or `--slack-only`) is named
    with `on port <port>` in place of the URL. No command and no sign-in link
    is named for it, signed out or not: the record does not say whether a
    dashboard is served there (`--headless`, `--slack-only`) or whether a
    service would start that gateway again. The refusal still exits 1. The
    deleted-or-replaced lock file refusal keeps its own wording.
    Every other refusal exits 1, which the unit's `Restart=always` relaunches,
    because a later attempt can find it cleared or because the evidence for
    standing down is missing: a lock file replaced faster than it can be
    locked, a `gateway.lock` that is not a regular file (a symbolic link, including one a dotfile manager placed, a
    junction, a directory, a FIFO or a socket; the lock never opens through a
    link, so the refusal says to remove it, and `stop`/`restart` read the same
    entry as indeterminate rather than as nothing running; a regular file with
    another hard link is still locked, but its pid stamp is not written, and a
    stamp is distrusted only while the file has another link: once that link is
    removed the stamp left in it is trusted again, on every platform, until the
    next acquire stamps over it, and a `chmod`, `chown`, xattr or ACL change
    never revokes trust; on Windows a regular file carrying a
    non-link reparse tag, such as a cloud-files placeholder, is locked as
    usual), a lock file that cannot be opened or measured or a home that cannot
    be created (a permission gap, a read-only or full filesystem;
    `kirocrew app uninstall` reports this as a failed pointer clear, never as a
    running gateway), a home the gateway of the other system holds (Windows and
    WSL on one Windows-drive home, below), a home that cannot be opened or
    measured for directory locks, an flock whose acquirer is gone (a wedged
    inheritor holds it until that process dies), a live acquirer that does not
    hold the port (a sibling still starting, or one shutting down that has
    closed its listener and releases the lock next), a live acquirer on the
    port but silent at the probed address — a wedged gateway (a hung process
    keeps its listening socket bound, and a terminal exit would leave the unit
    `failed` with nothing left to relaunch once that process dies) or, the
    **residual row** the predicate leaves unasserted by design, a gateway that
    holds the port only at another address than this one would bind, or whose
    socket addresses the platform could not report (probing the holder's own
    listener address instead is the follow-up tracked in the PR's
    deferred-finding issue, not a guess made here); the message names what was
    measured (`holds port N, not answering HTTP at 127.0.0.1`, or `holds port
    N at ::1, not at 127.0.0.1`) and says the refusal is not treated as
    permanent — and a holder no surface could identify — no `/proc/locks`
    (macOS, Windows), or a Linux filesystem whose device numbers never match
    the lock table (btrfs subvolumes, overlayfs) — where the pid the lock file
    records may be alive and on the port and still be a reused number rather
    than the process that holds the lock; the predicate is never asked about
    it, and that refusal's message says the holder cannot be confirmed and that
    a supervisor, if one manages the gateway, will retry it (the same message
    on every platform, since macOS and Windows reach this branch on every
    refusal). On the identified-acquirer paths one listener enumeration and at
    most one HTTP probe (its own 1.5 s budget) feed both the message and the
    exit status, so they cannot disagree; the orphaned-lock path (a dead
    acquirer, candidate openers) keeps its own per-candidate facts. With no
    port to weigh (`--port auto`, `--slack-only`) the verdict cannot be reached
    and every refusal stays restartable. The constant is defined once, beside the
    refusal in `gateway_lock.py`, and both `cli.py` (the exit) and
    `render_unit()` (the exemption) import it; `test_service.py` pins the
    rendered directive to the constant and the constant to 78, because the
    value is baked into installed units, which `service install` writes once
    and no upgrade re-renders — a unit written by an earlier build keeps
    relaunching on this refusal until it is re-rendered. An existing install
    picks the directive up by re-running `kirocrew service install`, and
    `kirocrew service status` says so: for each scope whose unit is loaded and
    ours it asks the manager for the LOADED value (`systemctl show --all -p
    RestartPreventExitStatus`, so drop-ins count and a file edited without a
    daemon-reload still reads as missing) and, when that value does not name
    78, prints one line under that scope's headline naming the directive and
    the remedy (`kirocrew service install` for the system unit, without `sudo`:
    it asks for sudo itself; for the per-user unit, add it under `[Service]` in
    the reported `FragmentPath` and `systemctl --user daemon-reload`, never
    sudo). An answer with no such
    property line makes no claim, and neither does the placeholder
    `RestartPreventExitStatus=[unprintable]`, which systemd v237 to v241 print
    for this list whatever the unit sets. It is read-only: nothing is rewritten and no
    daemon-reload runs. Rewriting the unit in place is not done. A second read
    asks for the LOADED start-rate cap (`StartLimitBurst` plus
    `StartLimitIntervalUSec`, or 219's `StartLimitInterval` in raw
    microseconds): a cap other than 3 starts in 300 seconds gets its own line
    naming the loaded cap, the unit's and the same remedy (for the per-user
    unit, the two `StartLimit*` lines under `[Service]`), and an answer without
    both properties makes no claim. A third read asks for the LOADED
    `Restart=`: anything but `always` (a unit written before `render_unit`
    emitted it carries `on-failure`, which never relaunches an exit 0) gets an
    advisory line with the same remedy, plus, for the system unit, a drop-in
    under `/etc/systemd/system/kirocrew.service.d/` as the alternative. When
    the LOADED `DropInPaths` names drop-ins, the line first says to change any
    listed drop-in that sets `Restart=` and daemon-reload in the matching scope
    (`sudo systemctl daemon-reload` for system, `systemctl --user daemon-reload`
    for user); the base-unit remedy remains the fallback. With no loaded
    drop-ins, the line is unchanged. A fourth read asks for the LOADED
    `ExecStart`: when its program resolves inside the installer's fixed venv
    (`crew-venv`) while `crew-venv-current` resolves to another managed tree,
    an in-app update installed a version no service start runs, and one line
    names the loaded path, the linked tree and the remedy: the linked tree's own
    `crew-venv-current/bin/kirocrew service install`, its path shell-quoted,
    which writes the unit through the link. It is printed without sudo,
    which drops an operator's `KIROCREW_HOME` and `KIROCREW_VENV`, and the
    re-render would then not know the install's layout. For the per-user unit
    the remedy is to point `ExecStart=` at that path in the reported `FragmentPath`, quoted the way
    systemd reads it (`%` doubled), and `systemctl --user daemon-reload`. A
    link that names the installer's venv itself (no update yet) makes no claim.
    The same `ExecStart` read also names a program inside a Toolbox
    tool-version folder (`~/.toolbox/tools/<tool>/<version>/`), which a unit
    written before `service install` named the Toolbox launcher still starts:
    a later Toolbox update removes that folder and the next start fails with
    `203/EXEC`. The path is read as printed, so a folder already removed is
    still named. The remedy is the re-install for the system unit (it now names
    the launcher) and, for the per-user unit, pointing `ExecStart=` at the
    launcher `~/.toolbox/bin/<name>`, systemd-quoted, then
    `systemctl --user daemon-reload`, `systemctl --user reset-failed
    kirocrew.service` and `systemctl --user restart kirocrew`, since a unit
    that failed to start sits at its start limit. The line is printed only when
    a re-install from the running build would write that launcher
    (`service_exec_path` of the running console script); otherwise this
    build's own unit names the version folder too, and no claim is made.
    `kirocrew doctor` repeats these lines, each
    naming its scope, as `unit:` rows of its Managed Service section
    (`service.controller.stale_unit_notes`; on macOS the launcher line), and the
    `Restart=` one as a `restart:` row that is not an issue
    (`service.controller.restart_policy_notes`). The gateway
    does not print them at start: that would be a manager read before the
    socket binds on every launch.
  - **Two scopes, both visible.** `install` writes the system unit only, but
    the SELinux refusal hands the operator a per-user unit
    (`render_unit(user_scope=True)`, managed with `systemctl --user`), so
    every OTHER verb accounts for both scopes and names the one it reports on:
    `status` prints `system scope: …` then `user scope: …`. `install` itself
    reads the user scope once, before its first write: a user unit of ours that
    is running, or loaded and enabled (`_UnitState.starts_gateway`, which reads
    `UnitFileState` beside the other `show` properties), is refused with the
    cleanup when this shell can reach the user scope (a `sudo` shell cannot), so
    the two scopes never both hold an enabled unit for one data home by the
    installer's hand; `kirocrew doctor` names that state, with the
    same cleanup, where an earlier install left it (`two_scope_unit_note`). One guard is
    shared by every verb that acts on the name (`_UnitState.ours`): the
    canonical `Id` `show` answers must be `kirocrew.service`. An operator's
    `Alias=kirocrew.service` on their own unit makes `show`, `stop`, `restart`,
    `disable` and the unlink on our name act on THAT unit, so an alias is
    refused whole by `uninstall`, is never selected by `stop()` / `restart()`,
    and is not counted by `is_active()` / `is_up()` — the headline still names
    it (`active (running), an alias of shared.service`). Because those
    predicates fail closed on an alias, the `kirocrew stop` / `kirocrew restart`
    CLI commands cannot tell "no managed unit here" apart from "the name is a
    RUNNING alias of another unit's process" — so before their foreground
    fallback (which would SIGTERM, and for restart respawn over, the alias
    target's process) they ask `service_alias_holder()` and, on a hit, REFUSE:
    exit 1, nothing signalled, nothing spawned, printing the resolved unit, its
    scope, and the scope-correct remedy (`systemctl --user` vs `sudo systemctl`,
    `stop` vs `restart`), and auditing the denial with
    `reason=service_name_is_alias`. The holder is reported only for an alias
    whose target is RUNNING (`is_alias and running`); a stopped (`inactive` /
    `failed`) alias has no supervised process to protect and would misdirect the
    remedy, so it is not refused and the fallback proceeds. `kirocrew stop
    --port N` / `kirocrew restart --port N` explicitly target a foreground
    gateway and bypass both the managed-service short-circuit and this alias
    refusal. Two predicates, deliberately distinct: `is_active()` is the REACH predicate — true when
    either scope RUNS our unit, any `ActiveState` but `inactive` / `failed`,
    so a unit crash-looping through `activating (auto-restart)` counts — and
    `stop()` / `restart()` act on each scope that satisfies it, selected
    by the same `systemctl show` the status verbs read rather than an
    `is-active` probe, which answers non-zero for `activating` and would let
    `kirocrew stop` issue nothing at a flapping unit (`kirocrew stop` /
    `kirocrew restart` therefore reach a user-scope gateway through its own
    manager, with no sudo; a stopped unit in the other scope is never started
    on the side, which selecting on "installed" would do). `is_up()` is the
    HEALTH predicate — `ActiveState` `active` or `reloading` in either scope,
    exactly what `systemctl is-active` exits 0 for — and the
    `kirocrew service status` exit code follows it, not `is_active()`: a
    crash-looping unit is one `stop` must reach and one `status` must report
    as down (exit 1, headline `activating (auto-restart)`), because a script
    gating on that exit code would otherwise read a gateway that never
    started as healthy. `restart()` returns a `RestartReport` — per scope,
    `ok` only when the unit is `active` at the end of a 2 s settle window
    (the `Type=simple` start job succeeds at the fork, so `systemctl restart`
    exiting 0 says nothing about the process), a refusal carrying the
    manager's diagnostic and that scope's own restart command; see the
    Restart Command section. `uninstall()`
    tears down the system unit under sudo and the user unit through
    `systemctl --user`, and returns an `UninstallReport`
    naming what each scope got. Every verb in either scope rests on ONE
    decision, `_owned_unit()`: the unit the manager reports under our name is
    Kiro Crew's when the file that holds its definition — the reported
    `FragmentPath`, followed through a symlink to its source — is the file the
    installer writes for that scope (`/etc/systemd/system/kirocrew.service`;
    `~/.config/systemd/user/kirocrew.service`) or carries the installer's own
    marker line, `Environment="KIROCREW_SERVICE_MANAGED=1"` (the line every
    rendered unit has, and the one `kirocrew doctor` reads); a definition under
    another name is never ours. A unit that is not ours — a distribution's
    unit under `/usr/lib` loaded because no file of ours shadows it, an
    operator's own unit `systemctl --user link`ed under our name, a link at the
    installer's path to a file the manager reports by its resolved target —
    reads `left untouched (not installed by Kiro Crew: …)` with nothing
    stopped, disabled or unlinked, and the scope finishes (exit 0). A unit of
    ours reached through a link — the fragment itself a symlink, or the
    installer's path a symlink resolving to it — loses its link entries and
    keeps its definition: `removed (the link to <source>; the linked unit file
    <source> itself was kept)`; a direct file of ours is unlinked. The order
    in either scope is stop → disable → verify inactive (a second `show`) →
    remove → `daemon-reload`, the system scope's removal an `rm -f` under
    sudo (which removes a symlink's entry, never its target) and the user
    scope's an `os.unlink` as the calling user. A closing `daemon-reload`
    the manager rejects (exit non-zero) leaves the scope unfinished and NOT
    in `removed` until the reload takes — the file is gone but the manager
    still holds the old definition — its line reading `removed (<path>), but
    \`sudo systemctl daemon-reload\` failed: <first line>; run it by hand`
    (user scope: `systemctl --user daemon-reload`), and the controller exits
    1; on a host not booted with systemd (`/run/systemd/system` absent) no
    system manager exists to hold it, so that reload failing is not one. A step the manager refuses
    (`RefuseManualStop=yes`, a bus that went away mid-run, a declined
    sudo), or a unit still running after `stop` returned 0, ends that
    scope's teardown before anything is unlinked, its line
    reads `left in place (\`… stop kirocrew.service\` failed: …; the unit
    file was not removed)`, and the controller marks that line and exits 1 —
    deleting the file would leave a unit that is still loaded, possibly
    still running, with no unit to find it by while the report read
    `removed`. Two shapes are refused WHOLE, before any verb: an alias (in
    either scope — `show <name>` answers for the unit the name resolves to,
    so `stop` / `disable` / unlink on our name would act on that unit) and a
    unit that is RUNNING under any load state but `loaded` — masked at
    runtime (`systemctl mask` leaves a running unit running and reports its
    fragment as the mask), edited into an unparseable state, or `not-found`
    with its file removed under it — reported as `left in place (an active
    unit whose load state is masked: unmask and stop it first, then run
    \`kirocrew service uninstall\` again)`. A refusal is unfinished (exit 1)
    when it leaves a running unit or the module's own file at
    `/etc/systemd/system/kirocrew.service` behind; one that leaves neither —
    an inactive alias in the user scope, or in the system scope with no file
    at that path — is a report (exit 0). A system
    unit file the manager answers for but does not have loaded and that is
    NOT running (a file dropped without a `daemon-reload`, an inactive mask,
    an unparseable unit) runs nothing and is removed outright — the mask
    (`systemctl mask`'s symlink to `/dev/null` at exactly that path, a mask
    of OUR name) by unlinking the entry, which unmasks the name. A system
    manager the shell cannot reach is decided by `sd_booted(3)`'s test,
    `/run/systemd/system`: absent, no manager runs on this host (a container
    where systemd is not PID 1; `install()` refuses such a host before writing,
    so a file there is stale, left by an earlier release's install or copied in
    with the image) and the stale file is removed; present, the
    unit may well be running and the line reads `left in place (the system
    manager is not reachable from this shell: …)`. The absence of the unit
    file is not the manager's word either: `uninstall()` asks the system
    manager (an unprivileged `show`) before calling that scope `not
    installed`, so a unit still LOADED and running after `rm
    /etc/systemd/system/kirocrew.service` is stopped (checked) and
    `daemon-reload`ed — with no file there is nothing for `disable` to read
    or for the unlink to remove, and the line reads `stopped (its unit file …
    was already gone, so nothing was disabled or unlinked; daemon-reload
    run)` — one a `daemon-reload` left `not-found` but running is refused
    whole as above, a not-loaded, not-running one with no file (a runtime
    mask) is reported as `left in place (load state …)`, and an unreachable
    manager on a systemd host reads `not reachable from this shell (…)`
    (nothing left behind, so not unfinished). The report carries its outcome
    as structure — `removed`, the scopes whose unit is gone from the manager
    (file unlinked, link removed, or the fileless unit stopped and
    `daemon-reload`ed), and `unfinished` — and the controller's headline
    reads `removed`, never a line's prefix. A host without `sudo` does
    not abort the call: the system line reads `left in place (privilege
    unavailable: …)` and the user scope is still torn down. A unit file that
    cannot be removed after a successful stop is
    reported the same way on its own scope's line. The user-scope teardown
    rests on the same ownership decision: a definition that is neither the
    file at `~/.config/systemd/user/kirocrew.service` nor one carrying the
    marker is `left untouched (not installed by Kiro Crew: …)`, a not-loaded
    file of ours at that path is removed, a mask of the name at that path
    (`systemctl --user mask`) is unlinked — `removed (the mask …;
    kirocrew.service is unmasked)` — and a mask or an unparseable unit
    anywhere else is the operator's to inspect, reported as `left in place
    (…)` with nothing in that scope
    stopped, disabled or deleted. Load state comes from `systemctl show -p
    Id -p LoadState -p ActiveState -p SubState -p FragmentPath -p Result` (parsed as
    `Key=value`, which systemd 219 supports — `--value` does not exist there),
    because `is-active` answers `inactive` both for a stopped unit and for a
    scope with no unit, which is what makes a running user-scope gateway read
    as `inactive (dead)` in a report that asks the system scope alone. Every
    `systemctl --user` the module spawns runs with
    `service.common.systemctl_user_env()`, the one resolver the pod runtime's
    `systemctl --user` spawns also use: it backfills `XDG_RUNTIME_DIR` and,
    when the bus socket exists, `DBUS_SESSION_BUS_ADDRESS` from the account's
    runtime directory (never overriding a value the caller set), so a shell
    descended from a system unit — the gateway's own — reaches the account's
    manager and a `not reachable` reading is a host fact, not a
    missing-variable artifact. A user
    scope this process cannot
    see is reported as `not reachable from this shell (<reason>)`, never as
    inactive, and `uninstall` leaves it alone: a root process whose
    `SUDO_USER` names a human is decided in-process without spawning
    (`systemctl --user` there would answer for root's manager, not the
    human's), and any other failure — no session bus, a stripped environment,
    a sandbox — is systemd's own non-zero exit with no `LoadState` printed,
    reported with its diagnostic and never classified by stderr text.
  - Logs are read from the journal: a per-user unit logs to
    `journalctl --user -u kirocrew`, which `kirocrew logs` prefers; the system
    unit to `sudo journalctl -u kirocrew -f`, or unprivileged if the user is in
    `systemd-journal` / `adm`. See [Logs Command](#logs-command).
- **macOS** (`current_platform() == LAUNCHD`):
  - Plist: `~/Library/LaunchAgents/dev.kirocrew.gateway.plist`
  - Install: `launchctl enable gui/<uid>/<label>` then
    `launchctl bootstrap gui/<uid> <plist>`. `RunAtLoad=true` and
    `KeepAlive` ensure auto-start and crash recovery. `KeepAlive` relaunches
    EVERY exit, including the live-holder refusal (exit 78); the exemption for
    that exit (`RestartPreventExitStatus`) is systemd-only.
  - Stdout and stderr are written to
    `~/Library/Logs/KiroCrew/gateway.{log,err}`.
  - **Environment**: the plist's `EnvironmentVariables` come from the same
    `service_environment()` as the Linux unit. `PATH` is built as on Linux
    (`~/.local/bin`, mise's shims, the nvm version bin dirs found on the
    installer's `PATH`, the system dirs, then the installer's `PATH`), and
    when an nvm dir was promoted `/opt/homebrew/bin` follows it: the MCP search
    path inserts Homebrew's dir right after the shims, so without that entry a
    Homebrew `node` would run the user's Node MCP servers instead of the nvm
    Node their shell selected. There is no `sudo` case. An installed plist
    keeps the `PATH` it was written with until `kirocrew service install` runs
    again.
  - Install, restart, stop and uninstall name the domain explicitly, so an
    install from SSH lands where `restart` and `stop` address it; the legacy
    `load`/`unload` verbs act on the caller's domain (`user/<uid>` from SSH).
    `is_active` and `status` still read the caller's domain with
    `launchctl list`, so from SSH they do not see a `gui/<uid>` job. With
    nobody logged in at the desktop,
    there is no `gui/<uid>` domain: when `bootstrap gui/<uid>` answers
    `125: Domain does not support specified action`, install enables and
    bootstraps into `user/<uid>` instead and logs which domain it used. Any
    other bootstrap refusal fails the install.
    Reinstall first boots out an agent an older `load -w` left in
    `gui/<uid>` or `user/<uid>` and waits for it to leave (`bootout` is
    asynchronous); it does so whether or not the plist is still on disk, so a
    job left loaded by a refused uninstall or a hand-deleted plist does not
    make the bootstrap fail with `5: Input/output error`. `enable` clears the
    persistent disabled override an older `uninstall`'s `unload -w` wrote.
  - Restart, stop and uninstall: `launchctl kickstart -k` / `bootout` on
    `<domain>/<label>`, trying `gui/<uid>` then `user/<uid>`; a domain that
    answers "not found" or `125` holds no job and the next one is tried.
    Removing the job leaves nothing for
    `KeepAlive` to respawn; stop keeps the plist and its enabled state for
    the next login. `stop()` returns whether launchd accepted the bootout
    and `stop_service()` passes that on, so `kirocrew stop` never reports a
    refused bootout as a stop. `stop()` and `disable()` wait for the label to
    leave the domain, for up to the plist's `ExitTimeOut` plus 1 s (21 s),
    the time launchd gives a busy gateway before it kills it, so a `service enable` right after it bootstraps the
    agent instead of reading the departing job as loaded.
  - Uninstall removes the plist and the launcher whatever launchd answers.
    When no bootout was accepted (refused, never loaded, or the plist was
    already gone), `uninstall()` asks `launchctl print <domain>/<label>` over
    `gui/<uid>` then `user/<uid>` and returns the domain that still holds the
    job (exit 0 only). `uninstall_service()` then prints `Error: launchd did not
    unload …` and the `launchctl bootout <domain>/<label>` to run by hand on
    stderr and exits 1, as Linux does for a unit left running. An accepted
    bootout is not probed, since it is asynchronous.
  - `restart_service()` gates on `is_loaded()` (`launchctl print
    <domain>/<label>` over `gui/<uid>` then `user/<uid>`), not on the
    caller-domain `is_active()`, so `kirocrew restart` over SSH kickstarts the
    service job instead of falling to the foreground SIGTERM-and-spawn path
    beside it.
- **Other platforms**: install/uninstall return exit code 2 with a
  message pointing to manual setup. On Windows that message names the
  desktop app and the Windows guide's "Running the gateway without the
  desktop app" section instead of tmux or screen.

Persisted service launch paths follow the managed-venv stable link: the shared
`service.common.kirocrew_bin` resolver rewrites every automatic answer through
`tree_liveness.through_stable_link`. The layout it reads is the service account's
(`service.common.service_venv_layout`): under `sudo -H kirocrew service install` the
process has root's `HOME`, so when `SUDO_USER` names another account,
`KIROCREW_VENV` is not set and the process does not run from a tree of its own
layout, the layout is the one beside the data home the service will use
(`service.common._service_data_home`). That is the `KIROCREW_HOME` baked into the
unit, with `~` or `~/...` read from that account's home; when it is unset, or leads
to a system directory and the service ignores it, it is the account's default data
home. A stable name is written only when it is a symlink to the installer's venv
itself or to a sibling with an exact versioned name that holds an update's ownership
marker, so another install's own venv beside this one, or a tree queued for deletion,
is never started (`ManagedVenvLayout.stable_link_is_ours`).
The unit's `ExecStart`, the service `PATH`, the AppArmor attachment and the status
check all read that one layout. The explicit `KIROCREW_SERVICE_BIN` override
remains operator-owned and is only made absolute. Without it the resolver names
the console script beside the running interpreter — the install performing the
`service install` — before it consults PATH, because `~/.local/bin/kirocrew` is
shared and any other install may repoint it later; a service persisting it would
silently start that other install on its next restart. A script in a linked git
worktree or an AppImage mount is skipped, since either is reaped from under a
persisted path; PATH and then `sys.argv[0]` remain the fallbacks. A PATH match
inside an AppImage mount, as written or resolved, is skipped too, and the next
match on PATH is tried. When only `sys.argv[0]` is left and it
is inside such a mount, the resolver still returns it, and the Linux
`service install` refuses before any `sudo`: the mount goes away when the app
exits, so the unit could not start, and another account could recreate the
folder.
The macOS missing-launcher repair uses that override or the console script beside
the running interpreter, with the same stable-link rewrite for the latter; it
never consults PATH.
On macOS, `service install` and that repair also name a program in the
installer's fixed venv (`crew-venv`) through `crew-venv-current`
(`macos._legacy_through_link`) when the link resolves to a tree of the managed
layout holding the same executable and its `bin/python3`: an in-app update installs beside that venv
and repoints only the link, so a launcher naming the venv itself would keep
starting the installer's version. With no link, a real directory at its name, a
cyclic link, a link leaving the layout, or `KIROCREW_SERVICE_BIN` set, the path
is kept.
The program a service definition starts (`service.common.service_exec_path`) is
that resolver's answer, except that a path inside a Toolbox tool-version folder
(`~/.toolbox/tools/<tool>/<version>/`) is named through the Toolbox launcher
`~/.toolbox/bin/<name>` when that launcher is executable: a later update removes
the version folder. The AppArmor profile is never attached to that launcher,
which is one dispatcher every Toolbox tool shares: `service_attach_path` names
the version's own `bin/<name>` script the launcher execs, and
`apparmor.service_attachment` widens it to `tools/kirocrew/*/bin/kirocrew`, every
version folder of this tool only, when that folder passes the takeover check.
`through_stable_link` reroutes only an engine-built tree, so the Linux unit names
the installer's fixed `crew-venv` launcher through `crew-venv-current` itself
(`linux_unit._unit_program`). It keeps the venv's own launcher under
`KIROCREW_SERVICE_BIN`, when the stable name is not a symlink to a tree of the
layout holding the launcher, and when the userns AppArmor profile will be
attached but cannot also cover the update trees ([security](security.md), "The
service attachment follows updates"). Under `sudo -H` the resolver asks the same
question for an update's launcher: when the profile would not cover every tree the
link can lead to, the installer's `crew-venv` included even when it does not exist
yet, or refuses the one it leads to now, it returns the running launcher, for the unit and the profile
alike, and the profile keeps that launcher's exact path (`service.common.profile_follows_link`). An
unattended update then waits for a new `service install`, unless the link already led to a newer
version when the service was installed. A refused launcher behind the link is not named on a host that
needs no profile either, unless the running one is refused too; one the service account cannot run, by
the mode bits of the script, its interpreter and every folder on the way, or that a third account owns
part of the way to, is never named. A `PATH` entry in a version's
folder and the status line's remedy follow the same answer. `install` asks SELinux about the launcher
the unit starts as well as the resolver's own path. The SELinux context keeps the
resolver's own path, unless the unit names the installer's launcher through the link: then it is asked
about that one. On macOS, gateway start also rewrites a plain launcher that still execs a
Toolbox version folder to the Toolbox launcher, and one that execs the installer's
`crew-venv/bin/kirocrew`, as a service installed by an older version does, to `crew-venv-current`
under the same conditions as `service install`. Its path is compared as text, so a start
looks into no other folder. A Dev Fleet cutover, a hand-edited
launcher and any other target are left alone. This repoint runs on
the desktop bundle's interpreter too, which is what a Toolbox install on macOS
runs, so opening the app or starting a gateway by hand after an update heals the
service; the bundle never restores a missing launcher, since that launcher would
name the bundled executable (`cli_server._launchd_launcher_restore_allowed`).
Once the version folder is gone launchd never starts such a gateway, so
`kirocrew restart` on the default data home runs the same repoint before its
kickstart (`service.macos.repair_dead_launcher`, from
`controller.restart_service`): only for a plain, non-symlinked launcher whose
absolute program cannot be executed or is `crew-venv/bin/kirocrew`, never creating one, and a failure is logged
while the restart goes on.
`kirocrew doctor`'s `service runs:` row names such a launcher as written rather than
the dispatcher it resolves to, and marks a program that is no longer there
`⚠ (not found)`. `kirocrew service status` on macOS ends with the line
`service.macos.launcher_notes` gives when the plist's launcher is missing or execs a
program that is no longer there: launchd then fails every start (exit 126) and the
gateway that would heal it never runs. The line names `kirocrew service install`
(with `--headless` when the plist carries it) and doctor repeats it.

`kirocrew stop` is service-aware: if the service is active it calls
the platform's stop instead of SIGTERM, so the manager does not
immediately restart the gateway under us.

Without a service it returns once the gateway has exited, after at most
`TOTAL_SHUTDOWN_BUDGET_SECS`, so a gateway started right after it finds
`gateway.lock` free. It names a gateway that outlives the wait.

Both this wait and the one `kirocrew restart` makes before it starts a
replacement (`_wait_for_pids_exit`) count a gateway as exited when its pid is
gone, or when it is a zombie with no other thread left (`_pid_exited`). A
container whose pid 1 reaps nothing keeps such a zombie for good, and it holds
no lock. A zombie that still has a second thread is still exiting: Linux shows
the state as soon as the main thread ends, and `gateway.lock` stays held until
the last thread has freed the memory and is gone, about 0.1 s for a gateway of
1.3 GB.

## Logs Command

`kirocrew logs [-n LINES] [-f]` (`LINES` defaults to 100 and must be 0 or
more; `-n 0 -f` shows only new lines, and a negative exits 2) tails the
gateway log from whichever
source is most appropriate:

1. the USER journal (`journalctl --user -u kirocrew.service`) when the
   calling account's own manager has the unit loaded
   (`service.linux.user_unit_installed()`) or still runs it after its unit
   file was removed (`user_unit_active()`, asked when the unit is not
   installed: it counts a `not-found` unit of ours that is running), and it
   is either the only unit or the one running (`user_unit_active()` again
   when a system unit also counts — a stopped system unit left by an earlier
   install must not win over the per-user gateway that replaced it). Read
   without privilege; there is no sudo rung, because the user journal never needs one, so an
   empty probe falls through to the next source. The user probe runs
   `journalctl --user … --quiet -n 1`: a journal with no matching entries
   prints `-- No entries --` on stdout with exit 0 (systemd 252), which is
   not a row and must not exec a tail of nothing — quiet suppresses the
   notice so an empty journal reads empty.
2. systemd journal if the system service is installed on Linux, or if our
   system unit still runs after its unit file was removed and the manager
   reloaded (`LoadState=not-found`,
   `service.linux.system_unit_runs_without_unit_file()`); such a unit reads
   exactly as an installed one, sudo rung included. Tries
   unprivileged `journalctl` first; falls back to `sudo journalctl`
   only if the unprivileged probe returns no rows. This probe passes
   `--quiet` too, so for an operator outside `systemd-journal` / `adm` the
   `-- No entries --` notice does not count as a row and the sudo rung runs
   (a TTY prompt, or the "stdin is not a TTY" refusal). Rows the operator
   can read are exec'd unprivileged.
3. launchd stdout file if a plist exists on macOS and that file is
   non-empty. Both conditions matter: the platform probe reports launchd
   on any macOS host, and an install that never started the agent leaves
   a 0-byte log behind, so either check alone would capture the command
   and tail nothing.
4. `~/.kiro/crew/gateway.log` for foreground gateways, and for a host that has
   `systemctl` but no `journalctl` (a slim container): both journal sources
   are skipped there, the sudo rung included

`gateway.log` itself is opened by `cli_logging._setup_cli_logging`. Only the `gateway`
command rotates it (2 MiB, three backups). At boot it also moves a non-empty
`gateway.log` to `gateway.log.prev` (`_rotate_boot_logs`) in two renames, each into a
name nothing else holds: first the old `.prev` to `logs/gateway-boots/gateway.log.<n>`
(*n* one more than the largest kept, so order never depends on the clock;
`cli_log_files.older_boot_logs`), then `gateway.log` to the freed `.prev`. Boot lists
only that directory, never the data home, so its cost stays fixed. Rotation runs
only once the start holds the gateway lock (`_start_gateway_log_after_lock`, called
right after `GatewayLock.acquire`): logging is set up long before the lock, and a
start the lock refuses must never move, size-roll or prune a running gateway's log.
Until then the start appends to `gateway.log` with the size rollover off, so its own
lines, a refusal's included, land in the running log and the lines a winning start
wrote before the lock stay at the end of the new `.prev`, where the restart relay
reads them. The handler's stream is closed for the rename, since Windows cannot
rename a file this process holds open. Nothing is ever moved back: if either rename fails (a file held open on Windows), boot stops,
leaves every file where it is and appends to `gateway.log`, so a failed boot loses no
kept log and never writes over a `gateway.log` another process recreated. Only after
both succeed are older boots past three, or past 16 MiB in total newest first
(`BOOT_LOG_GENERATIONS_MAX_BYTES`), deleted; `gateway.log.prev` never is. A run's log
therefore survives four restarts, and after a successful rotation `gateway.log.prev`
is the boot just before this one, which the restart relay reads. `kirocrew doctor --bundle` includes every
kept boot. Every other process that logs there —
the `mcp-*` stdio servers, `kirocrew chat`, short CLI verbs — writes through
`_AppendOnlyLogFileHandler`, which opens the file for one record, closes it again
and never rotates. Windows refuses to rename a file while another process holds
it open, so a child that kept its own handle for its lifetime made every gateway
rollover fail. So on Windows every handle Kiro Crew opens to append to
`gateway.log` also shares delete (`owner_only_files.open_append_only(...,
share_delete=True)`): both handlers' streams, a detached gateway's stdout and
stderr (`cli_server_restart._spawn_detached_gateway`, and the restart
`service/gateway_backends.default_detached_spawn` starts), and the fds 1 and 2
`_redirect_fds_to` re-points after each rename. Such a handle never blocks the
rename and its writes follow the renamed file, so a detached gateway, which holds
its own fds 1 and 2 on the file for its whole run, still rotates at its cap. Only a
fallback open, when the append-only one is refused, holds the file the old way.
A size rollover whose rename still fails (`_OwnerOnlyRotatingFileHandler`
in `cli_log_files.py`) reopens the live file in append mode, writes one line into it
naming the failure, and tries again only after `_ROLLOVER_RETRY_SECS` (60 s), so
records keep landing past the 2 MiB cap instead of being dropped. A gateway whose
boot rotation to `gateway.log.prev` fails logs one
warning and keeps appending to the previous run's file. A foreground gateway
whose log file cannot be opened warns and continues with console logging only; a
detached gateway, whose stdout and stderr point at that file, raises instead. If a
size rollover's reopen fails, the detached handler prints its first traceback only,
and on a non-retryable errno (`_LOG_FATAL_ERRNOS`: `ENOSYS`, `EPERM`, `EACCES`,
`EROFS`) or after three consecutive errors (`_LOG_ERROR_STREAK_LIMIT`) it stops
file logging: it writes one line to stderr, drops later records, and points fds 1
and 2 at `os.devnull`. So a `gateway.log` that stopped growing after a rollover
means file logging was stopped, not that the gateway is idle.

A host override of `member_memory_auth.protected_member_session_for_pid` must
return `None` when a binding is missing or unreadable and `""` only for an explicit
invalid or revoked record; `mcp_caller` treats `""`, and an override that raises,
as a hard refusal that never falls through to `KIROCREW_SESSION_KEY`.

Uses `os.execvp` so signals (Ctrl+C) propagate naturally to the
underlying `journalctl`/`tail` process.

## Dashboard Self-Update

The check, the dashboard's Update, the release-channel layout, the auto-update
effect and `kirocrew doctor`'s `git:` row all judge one install root,
`update_capability.default_install_root()`: `KIROCREW_PROJECT_DIR`, or, when it is
unset, the checkout the running package loads from
(`_bootstrap._source_checkout_root()`). It is the same root `kirocrew update` uses
(see "Update Command"), so a gateway started outside its clone still compares the
clone with its upstream, and the badge never offers an update the button refuses.
A test-harness gateway (`testing.harness.harness_environment`) sets
`KIROCREW_UPDATE_NO_CHECKOUT_ROOT=1`, which withholds that checkout fallback: the
harness imports the package from the checkout it tests without being installed
from it, and judging that checkout would fetch its upstream and put "Update
available" over every browser spec once the branch moves.

On gateway startup and every 12 hours, a background task runs `git fetch` and
reports an update when EITHER the checkout can be FAST-FORWARDED
(`git rev-list --count --left-right HEAD...@{u}` shows commits behind and none
ahead) OR the pull already landed and only a restart is missing (`HEAD` equals
its upstream while the on-disk `__version__` outranks the one this process
imported).

**Whose git config the check's fetch reads.** The boot check, the 12-hour poll
and `GET /api/update/check` share one isolated check: every
git call runs under `git_command_env()`, which reads no global config (and,
outside Windows, no system config) and pins `credential.helper` empty, so no
credential helper runs. A machine owner's click in About that runs the check
(**Check for updates**, and, while the update's notes are not loaded, the Update
button or **Show what's in this update**) is `POST /api/update/check`, with its
own single-flight slot (`_manual_check_task`) so the click is never answered by an
isolated run.

- **Its fetch.** On a standalone install the click's FETCH alone runs under
  `git_command_env(human_transport=True)`, paired with
  `repo_exec_config_reason(..., human_transport=True)` as `kirocrew update` pairs
  them, so a private HTTPS remote that signs in through a credential helper can
  be checked; the isolated env's `GIT_ALLOW_PROTOCOL` and `GIT_PROXY_COMMAND`
  still apply. That fetch reads the operator's global config (its credential
  helper and `core.sshCommand` among it), as `kirocrew update`'s own fetch does;
  every other exec-vector pin, `core.hooksPath` included, still holds. Every
  other git call of that check stays isolated, including the URL resolution in
  `fetch_and_pin_upstream`: the fetch applies the operator's
  `url.<base>.insteadOf` rewrites to the URL it is handed, so a URL already
  rewritten under that config would be rewritten twice. A checkout whose own
  config the paired probe refuses (a repository-level `credential.helper`) falls
  back to the isolated fetch. The fetch runs from a scratch git directory outside
  the checkout, where no conditional include on the checkout's path, branch or
  remotes matches, so the global and system `credential.*` entries git resolves
  for the checkout itself are handed to it
  (`update_fetch._scratch_credential_pairs`): a helper that an
  `includeIf "gitdir:"`, `"onbranch:"` or `"hasconfig:remote.*.url:"` selects
  signs in. Which of the operator's conditional includes apply follows the
  checkout's own path, branch and remotes, as for `kirocrew update` and a
  terminal `git fetch` there. The checkout's own `credential.*` entries are never
  handed over.
- **What still fails closed.** Only `credential.*` is handed over, so any other
  setting a conditional include selects for the checkout (a `core.sshCommand`,
  say) does not reach the fetch. The fetch runs under the system `PATH`, so
  outside Windows a helper program git finds only on a `PATH` directory other
  than the system bin directories and git's own exec path does not run: that
  click reports `git_fetch_failed`, and `kirocrew update` is unaffected.
- **Who gets it.** A governed install (a security policy installed, an
  enterprise profile, the LTS edition, or `agent.mcp_registry_mode` turned on)
  always keeps the click isolated, so the operator's config is read only where
  no update source pin is in force; `update_governance.manual_check_operator_transport`
  is the one read, and an unreadable answer is isolated. Any `POST` but the
  machine owner's (`is_host_owner_dashboard_request`), a Shared Crew teammate's
  included, is answered as `GET` is.
- **How long the answer lasts.** The click's verdict is cached like any check's,
  so the Update button arms against it, and the next isolated check replaces it
  with its own result: on such a remote the boot check, the 12-hour poll and a
  channel switch still report `git_fetch_failed`. While the cache still holds
  the verdict of the last successful click whose fetch used the operator's
  config (`_click_verdict`, on any standalone checkout), `GET` answers with it
  and runs no check of its own, instead of replacing it with a failure;
  a later write of a different verdict ends that.

Commit distance is the primary signal because `__version__` is bumped only at a
release: comparing version strings alone reported "you're on the latest version"
to a checkout hundreds of commits behind `main`, for as long as the next bump
took.

Both conditions are narrower than "is it behind", because `available` is also
read by an apply. `kirocrew update` applies `git fetch` + `git reset --hard <oid>`
(run at the next start for an armed update), `<oid>` being
`origin/<branch>` resolved once after the fetch, so what it floor-checks is what it
resets to:

- "Behind" alone is true both for a checkout that is purely behind and for a
  DIVERGED one carrying its own commits, and the second would have those commits
  reset away. Only a fast-forwardable checkout is offered an update.
- The version signal is required to come with `HEAD == @{u}`. A checkout that
  pulled a version bump and then committed on top is ahead, so its upstream
  still reads newer than the imported version; without that requirement the
  same reset would drop those commits.

(The gateway's loop does not reset a checkout; see "What the update switch does on
this install is derived once".)

**One unattended path restarts a running gateway for an update: the overnight
update** ([decision](../../decisions/2026-12-08-updates-install-overnight-and-never-pop-up.md),
in [slack-gateway](slack-gateway.md), "Automatic apply on a managed-venv
install"), which restarts onto a staged managed-venv build shortly after local
midnight, even under running work, and resumes the chats it cut. The other
unattended restarts are the restart once idle that applies a refused bind address
([decision](../../decisions/2026-11-25-a-refused-bind-address-restarts-the-gateway-once-idle.md))
and the desktop app's restart, once idle, of the gateway it started when its
window shows the fallback page
([decision](../../decisions/2026-12-04-the-desktop-app-restarts-its-own-gateway-once-idle-when-its-window-shows-the-fallback-page.md)).
A click on Update ("Update when I restart", `POST /api/update`) only ARMS the
update (`202 {armed: true, version}`; `{"when": "cancel"}` disarms it, a legacy
`force` is ignored), whatever is running. The apply runs at the next start, before
the gateway serves or restores anything (`update_boot_apply`): the policy
`apply_command`, the managed venv or the git route, as `kirocrew update` in a bounded
child, then a re-exec. Nothing runs at shutdown, and a gateway the desktop app hosts
skips it. A failure, or an apply that worked and did not bring the version in, keeps the
old version and shows `pending_apply_error`. The
dashboard and desktop Restart buttons (`POST /api/restart`; the desktop app's own
stop and respawn asks `GET /api/restart` first) are user restarts that
bring an armed update in: they take the pause, drain and fence, warn first while
work is running (`kiro_crew.quiescence`: in-flight turns, queued messages, approval
cards, a chat typed into within 15 minutes; one confirm, `force: true` only after
"Restart anyway"), and a declined warning is a quiet cancel. The approved-wheel path
(`POST /api/update/approve`) installs and stages only
(`kiro_crew.update_restart_ready`). Spec: [slack-gateway](slack-gateway.md) →
"Update arms, the start applies".

**A git update is applied by a person; `version_newer` gates only the restart case.**
The check reports `version_newer` beside `available`. `available` is what the
dashboard shows, and it is `can_fast_forward or restart_pending`
(`dashboard/handlers/updates_check.py`): any fast-forwardable upstream commit
lights it, with or without a version bump. `version_newer` counts only through
`restart_pending`, which also requires `local_sha == remote_sha` (the pull has
landed and this process still runs the code from before it). The gateway's loop does not reset a checkout at all (a reset rewrites
the tree it serves from), so both only decide what the badge and `POST
/api/update` offer. Commit distance without a version bump lights the dashboard
badge, and `POST /api/update` is the non-destructive way to apply it.

**What the update switch (`overnight_update`) does on this install is derived once.**
`update_capability.auto_update_effect()` answers `install` (with the switch on,
an available update is built beside the running install, and the overnight
update restarts onto it), `notify` (the switch cannot
install here, policy turns unattended installs off, or the route replaces the
running tree in place, so it only notifies), or `mandatory` (a policy floor this
build is below stages it whatever the switch says, on the managed venv; on a
git checkout or a policy command it keeps its notice and applies nothing). Only
the managed venv answers `install`: a git reset and a policy `apply_command`
rewrite the tree the process serves from, so they answer `notify` with the route
kept (`manual_only`). It is read from install
shape and policy alone, before any check runs: a policy provider owns the update
and installs only with an `apply_command` it can run; a git checkout installs only
past the unattended git apply's static gates (a trusted `git`, a primary branch,
no repository-named exec driver, tracking `origin/<branch>`, the pinned source);
a managed venv only past the shadow apply's (the pinned source first, as its
preflight reads it, then POSIX, a trusted `openssl`, the managed venv itself, a
safe HTTPS CDN); anything else is updated by its own updater. The
gateway's update loop branches on that answer, and `notify` never pauses
admission, so it is not paused for an update the install will not apply (a
provider with no `apply_command`, a feature-branch checkout).
`notify` is also what a source pin produces, and no badge then points at a
`kirocrew update` the same pin refuses. Any other wheel install the loop only
notifies for (a pip or pipx environment, Windows) gets a log line that ends by
naming `kirocrew update`, which prints the step for that shape. A policy with
`updates.unattended_apply: false` turns every remaining `install` into `notify`
but keeps the route, the path a person's Update takes: the provider path reads
`can_apply` (the Update button) off it, and the status frame's
`update_auto_manual_only` (`AutoUpdateEffect.manual_only`, a `notify` that kept
its route) says a person's Update still installs. About disables the switch and
shows its "use Update" note off either, which a managed venv needs: its Update
is the arm and approve flow, so its `update_can_apply` is false. The loop logs
that notify at INFO, not WARNING, since the policy chose it. A build below the floor
still answers `mandatory`. The effect is derived before the check, so the managed
venv reads the pin again with nothing awaited between that read and the change:
before and after the memory copy at the swap (`run_wheel_apply`'s
`refuse_if_unattended_off`), where a refusal ends `deferred` and the next cycle
notifies.
Dynamic conditions stay with the update itself: the git route still requires
`version_newer`, the managed-venv route a newer build. A voluntary `install` is
also withheld for a version the user put off: the update prompt's "Remind me
tomorrow" (or any dismissal) and "Skip this version" write `dashboard.update_nudge`,
and `update_deferral.user_deferred_update` reads it for the version the check
found, so that version notifies instead of being installed and restarted
unattended. A snooze names one version; every skip also stays in the record's
`skipped_versions` list, which never drops a skip and refuses a new skip past
`MAX_SKIPPED_VERSIONS` with a 409 the popup shows. The gateway owns the list: the popup's verdict
sends no list, and the config PATCH keeps the saved skips in order and adds a
new skip last, under the config lock (`update_deferral.merge_update_nudge_record`),
so snoozing one release, even from a dashboard holding a stale record, never
undoes the skip of another. A write that sends the list, which a change card
and its Undo always do, is stored as sent, so an Undo really removes a skip. When the snooze runs out the prompt opens again, and the deferral
holds for one more window (`REPROMPT_WINDOW_SECS`, the snooze's own 24 h) so
"Later" never becomes a silent install; only a prompt left unanswered for that
window lets it install. The browser writes `snoozed_until` on its own clock, so
the config PATCH also stamps the record with the gateway's `stored_at`, and the
hold runs to the later of `snoozed_until` plus the window and `stored_at` plus
the snooze (`SNOOZE_SECS`) plus the window: a browser clock behind the host
cannot cut it short. A record with no stamp keeps the `snoozed_until` reading alone.
The prompt opens in the same cycle that starts the unattended build, so the
answer usually lands while that build runs. Saving it stops the build at once
(`wheel_apply.stop_put_off_applies`, the dashboard's live subscriber on
`dashboard.update_nudge`, ending `cancelled`), and the swap reads the record
again beside the unattended pin (ending `deferred`), so neither a slow subscriber
nor a click just before the swap lets the put-off version promote. A person's
approve and a policy floor are not stopped.
`dashboard.update_reminders` (Settings → About, "Remind me about updates", on by
default) is a display setting and no part of this decision: off keeps the top-bar
update pill from showing, and the update loop installs, notifies and defers exactly
as it does with the setting on. The pill for a build below the floor shows either
way. The readers are in the config spec, "Update reminders".
The managed-venv route
does not pause admission and does not restart: it builds, promotes and records
"update ready, restart to use it" (`update_restart_ready`), and the new version
starts at the next restart a person chooses. A cycle that finds the staged version
builds nothing. The scheduler has no restart code. The status frame carries the
same answer as `update_auto_effect` (with `update_auto_manual_only` from the same
derivation), re-derived off the loop at most once every
five minutes once the update loop's first cycle has armed that refresh. A frame
served BEFORE that derivation answers for itself wherever no git subprocess is
needed — the packaged shapes from their baked stamp, a policy provider from the
boot-frozen pins, the managed venv from its own layout — so only a checkout
reads `unknown`, its branch and remote being what git alone can report. That
matters on the first boot after an app update, before any check has run. `GET /api/update/check` derives and records it too,
and returns it: the user asked, so its git probes are warranted where a status
frame could not afford them. A policy provider the CHECK resolves after the
derivation (a live policy refresh) downgrades the cycle to notify: a provider
owns the update, so no built-in route applies it.

The frame also carries `update_bundled_by_app`, the baked packaging stamp's
answer to "is this the backend the desktop app bundles and launches"
(`bundled_by_desktop_app`). It is independent of `update_managed_by`, which reads
`command` on that same bundle once a policy `updates` provider is configured,
because the provider is resolved before the desktop deferral. On such a bundle
`update_auto_effect` reports the provider's answer (`mandatory` below a floor,
`notify` otherwise), since the provider is what the
gateway's loop runs; on a bundle with no provider it reports `notify`, the app's
own updater owning the update.

The same stamp answers "is this the gateway a container image ships"
(`runs_in_container`), and the status snapshot carries it as `sign_in_command`:
`docker exec kirocrew kirocrew token` on a container, empty elsewhere. The
dashboard names it in its sign-in sentences in place of `kirocrew token`, which
a container's host does not have ([dashboard-token-auth](dashboard-token-auth.md)).

`update_policy_file` is the path of the security policy file to edit, so About's
"managed by policy" notice can show where it is. It is set only when
`update_managed_by` is `command` and the composed ceiling's top tier is the home
file (`<data home>/security_policy.json`). The update commands come from the top
tier alone, so under a central, `KIROCREW_SECURITY_POLICY` or bundled policy,
editing the home file would change nothing, and the field is empty. The path names
the operator's home directory, so an app socket's `dashboard` frame drops it, as it
drops `branch` and `commit`. The notice keeps its "ask whoever set this up" line
either way: a file in the home directory does not show who wrote it.

**`overnight_update` is validated on read and on write** (it replaced `auto_update`, which no code reads and whose old `false` does not carry over). Validation and the loader
run it through `fields._coerce_bool(..., False)`: a recognized spelling is
honoured (`"false"`/`"off"`/`"0"` read OFF, `"true"`/`"on"`/`"1"` read ON) and
anything else unreadable reads OFF; an absent key also reads OFF, the
default. And `POST /api/update/auto` refuses a non-boolean
`enabled` with 400 `invalid_enabled` (and a non-object body with 400
`invalid_json`) instead of storing it. That endpoint writes `config.json`, which
`config.local.json` deep-merges OVER, so when the overlay sets `overnight_update` it
refuses with 409 `auto_update_overlay_owned` and writes nothing — the same
refusal the trust-settings and MCP writers give an overlay-owned key — rather
than a 200 the next load would undo. A successful response carries the
EFFECTIVE value read back after the merge, the `requested` one beside it, and
`overlay_override`, the flag (and the best-effort read,
`config.loader.overlay_pins`) the telemetry switches share. Beside it,
`overlay_source` says whose entry pins the key: `"user"` for the person's own,
`"policy"` when a downstream edition registered an owner for `overnight_update`
(`config.overlay_owners.register_overlay_owner`, see
[platform-context](platform-context.md#edition-seam-additions-v1-no-contract_version-bump))
and that owner claims the value the overlay holds, and `null` when nothing pins
it. A policy pin also carries `overlay_policy: {label, detail}`, the owner's
words for the policy and where to read about it; any other pin carries `null`.
The 409 carries the same three fields, and for a policy pin its `error` names the
policy and its detail and gives no removal advice, since the edition writes the
entry back. `GET /api/update/check` and the
channel switch carry all three too, since those are where the UI reads
`overnight_update`, and `GET /api/update/auto` returns them with the saved
`overnight_update`, `overnight_update_next_at` and `overnight_update_tz` (no check), which the switch reads on every mount and window focus so a pinned
install shows it held with its note before any click. Settings > About's note
(and the refusal shown under the switch) names the policy and its detail for a
policy pin; for the person's own entry it says to remove the entry, and to apply
that edit in Settings > Security where the gateway holds a hand edit of
`config.local.json` for review. The POST sends a
`refresh` frame so a second open tab stops showing the old position. A check that fails unexpectedly carries `can_arm`
the way the feed-failure paths do, so one transient raise cannot make a managed
venv look notify-only. `test_the_update_loop_acts_on_that_effect`
pins that the update loop takes the action the published effect names, and that
`notify` never pauses admission.

**`POST /api/update` refuses before it arms, and moves no tree itself**
(`dashboard/handlers/updates_apply.py`). An install that is not a git checkout,
the desktop app or a policy provider is 409 `not_git_checkout` (`kirocrew update`
is its path). With no successful check yet, the handler runs the shared check and
waits for it, bounded at 30s: a failed check is 409 `arm_check_failed`, one still
running is 409 `update_check_pending`. No newer version is 409 `no_update`.
Otherwise it arms that version (`202 {ok, armed, version}`), and the next start
applies it as `kirocrew update`, whose git route refuses a diverged checkout
(without `--force`), an incoming interpreter floor the venv fails, and a checkout
git config that names a command git would run, each with the checkout untouched
(see the Update Command above).

- If a newer version is found, the top bar shows the update pill and the
  Settings nav row a dot. Clicking the pill opens Settings > About, which
  holds every update action. No update opens a dialog, a changelog or an
  overlay by itself.
- "Update Now" button: `POST /api/update` arms the update, which the next start
  applies before it serves anything. A 409 renders inline in the modal through
  `ErrorNotice`; on a voluntary update the notice offers "Ask the agent" (the
  hand-off closes the modal for this page session and opens chat with the
  refusal), on a mandatory one it does not (the modal's enforcement is staying
  up) and the installer command remains the way out
- Health indicator shows "Updating…" during the process. A `failed` or `error`
  progress step is terminal for both the modal and the full-screen overlay: the
  modal drops its restarting latch and shows the reason in the same slot a
  synchronous 409 uses; the overlay replaces the spinner with a failure card
  (`ErrorNotice`, "Ask the agent" + Dismiss) instead of stalling until the
  five-minute stuck timer
- SSE auto-reconnects when the new process starts

## Status Command

`kirocrew status` queries the running gateway's `/api/status` endpoint
and prints uptime, sessions, messages, tool calls, subagents, crons, lessons,
and a memory line. Messages and tool calls are the process-wide `Stats` counts
since the gateway started (`messages` and `tool_calls` in the status payload). A
message is a turn a person starts from the dashboard, or an inbound message a
channel receives: Slack and Telegram count at their transports, every other
channel once the shared turn pipeline's governance backstop admits a message a
person sent (before the session claim). The dashboard and the pipeline channels
count under `messages_admitted`, so `messages` is `messages_received` plus
`messages_admitted`. Not counted: a card or app-token send, a Continue or retry
the runner queues, a script cron's send, a Discord or Teams message that reaches
a resumed dashboard session mid-turn, and, on the dashboard and the pipeline
channels, a message folded into a turn already running. Queued messages that
`merge_queued_messages` joins into one turn count once, or not at all when a
channel message is in the batch. A tool call is counted once, when it finishes.
The memory line is the gateway's own resident set (`gateway_rss_mb`) and the
per-session tree ceiling the cleanup watchdog recycles at
(`watchdog_rss_max_mb`, spelled out as disabled when `0`). Both fields are
published by `/api/status` for this line; `kirocrew doctor` prints the same two
readings at the top of its Memory Pressure section, on every platform. On WSL that
section has one more line, which says the figures are read inside the Linux virtual machine
(`resource_status.wsl_memory_note`). While the
session map refuses writes after an unreadable startup read
(`session_map_writes_refused`), a `Session map:` line after `Sessions:` prints the
remedy `/api/status` carries in `session_map_remedy`. A body that parses as JSON but
is not an object (`[]`, `null`, a string, a number) prints
`Kiro Crew gateway is running but returned an unexpected response.` and exits 0,
like any other unexpected answer; on the owner-token read below the same holds,
except that `null` reads as a failed sign-in and prints the token-auth line.

`/api/status` takes only a dashboard token, so a token-auth gateway refuses the
first, credential-less read with `401`/`403`. `kirocrew status` then signs in the
way `kirocrew token` does: it mints a one-minute owner token from
`/api/token/local` with the local secret and reads `/api/status` with it, both
through `_owner_verified_secret_urlopen`, the peer-proven transport. When that
fails for any reason (no local secret, a peer that cannot be proven, a caller the
gateway does not verify as the local owner such as an agent's shell, or a timeout
on either request) it prints `Kiro Crew gateway is running (token auth enabled).`
with a `Version:` line and no stats. Each such read mints one token, and so takes
one of the gateway's bounded pending-link slots (`MAX_CONCURRENT_NONCES`) as
`kirocrew token` does: polling it often enough to keep them all filled with its
one-minute tokens can push out a sign-in link that has not been opened yet. A
liveness check that needs no stats reads the token-exempt `/api/health`.

The last line, `Version:`, compares `/api/status`'s `version` with
`live_target.selected_version()`: the Dev Fleet live-target checkout when one is
pinned, else the package this `kirocrew` runs, read from disk so an in-place
upgrade under a running gateway shows. Both are the string `kirocrew --version`
prints (`__version__` plus any `BUILD_VERSION` stamp): two builds of one release
differ, two source checkouts at one version do not. The desktop app and the CLI
wheel spell one pre-release differently (`0.18.0-rc.3`, `0.18.0rc3`), so the two
are compared with `apps.version.same_release`, here, in `kirocrew doctor`'s
`running:` row and in the version line of an app install or update. It prints `aligned
(<version>)`, `unknown (...)` naming the side that cannot be read (the gateway
did not report its version, pointing at `kirocrew doctor`, or the selected
package's version could not be read, pointing at the install), or, as soon as they
differ and with no threshold, `version_skew for at least <age>: the gateway runs
<running>, <selected> is selected; restart the gateway to run it`. The age runs
from the later of the gateway's `start_time` and the newest change time of the
pointer, `__init__.py` and the stamp, so it is a lower bound. A gateway that
re-imported its package after a git auto-update reports the new `version` until
its restart lands, and reads as aligned meanwhile. When the owner sign-in
fails, `Version:` uses the token-exempt `/api/health` version read by
`kirocrew doctor` and omits the age because that response has no `start_time`.

It exits 1 when nothing answers the resolved port (a refused connection,
printed as "not running"), so a script or health check can gate on `$?`
without parsing stdout. It exits 0 whenever a gateway answers: the stats
view, a failed owner sign-in, another HTTP error, a busy timeout or an
unexpected body.

## Usage Command

`kirocrew usage` prints the install's recent spend from the terminal, for a host with
no browser and for a script. Its population is the whole install's: every billed
turn in the per-turn usage shards, background and subagent turns included, read
through `usage_rows.load_rows()` -- the rows the Usage tab's "Spend over time" chart
reads -- not the Spend panel's narrower session population. It reads the store
directly, needs no running gateway, and writes nothing. `kiro_crew/usage_rows.py` holds
the read path (the shard walk, the row parser, the bounded scan and `build_report`)
outside `kiro_crew.dashboard.handlers`, so no view of the command imports that package,
whose `__init__` alone loads about 1,800 modules; `test/test_usage_rows.py` holds every
view to that in a fresh interpreter. The command reads the data home's shard directory:
the usage facade's `_TOKEN_USAGE_DIR` override, which the dashboard's own reads follow,
is a test seam of the facade the command never loads.

`kirocrew usage models` is a second view of the same shards for one question: what sub-agent runs on each model cost and how they ended. `usage_model_outcomes.model_outcomes` folds the rows whose `surface` is `subagent` into one row per canonical model id. A run is the rows of one `slot` on one model, and it ends as its newest row's `stop_reason` classifies through `classify_stop_reason`: clean (`succeeded`), partial (`stalled`, `recovering`, `cancelled`) or error (`failed`); a newest row with no stop reason counts in runs only. With `--by-effort` the fold gives one row per model and reasoning effort (the row's `reasoning_effort` read as `kirocrew usage --by effort` reads it, a blank one printed `(unattributed)` and sorted last within its model), so a conversation continued at another effort is one run per effort, and the JSON rows carry `effort` only with the flag. With `--by-kind` the fold also splits by the row's `task_kind`, the kind of work the spawn named, kept on the row only when it is one of `config.sections.TASK_KINDS` (a spawn that named none and a row written before the stamp read as blank, printed `(unattributed)` and sorted last), and the JSON rows carry `task_kind` only with the flag. With `--by-tier` the fold also splits by the row's `routed_tier`, the difficulty tier `model.route` put a routed sub-agent start in, kept on the row only when it is one of that point's `TIERS` (a start that was not routed and a row written before the stamp read as blank, printed `(unattributed)`); tiers sort easiest first with the blank one last, and the JSON rows carry `routed_tier` only with the flag. With `--by-tier` each row also carries `limit_stops`, printed as a `Limit` column after `Error`: how many of the row's error runs ended at a limit stop, a newest row whose `stop_reason` is `max_tokens` or `max_turn_requests` (the model ran out of output room, or of requests in one turn). Those are the two endings `model.route`'s escalation reads as a tier set too low (`_JEV_ROUTE_CAPABILITY_STOPS`), so the column tells a tier whose target keeps running out of room from one whose errors are refusals or provider errors. Both are stops the backend reports. A run Kiro Crew itself ends at its own turn limit is not counted here for that: Kiro Crew cancels the prompt (`limit_bail.end_limited_prompt`) and writes its usage row only when the prompt's terminal reports billing. The run ends as its newest stored row's stop reason classifies, as any run does: `Partial` when that is the cancelled prompt's `cancelled` row, the earlier row's ending when the prompt left none, and a run with no stored row is not in the view. The three flags combine and each adds its own column. Each row gives runs, the three endings, credits, credits per clean run (a dash with none; both credit figures are dashes when a model's runs carry zero credits beside a cost, as the report's own cells print dollar billing) and the median of the runs' summed `duration_ms`; the window is the parent's `--days` or `--since` (given before `models`), `--json` works on either side, and the module loads only when the view runs. Clean says how a run's last prompt ended, not whether its result was right.

The window is whole local days ending today: `--days N` (default 7) or `--since
YYYY-MM-DD` (mutually exclusive; both together exit 2), clamped to `[1, WINDOW_DAYS]`
(30, the window the series reader covers). The header names the window it covered. With no
`--by` there is one row per day, oldest first, zero-filled; `--by model|agent|channel|session|effort`
gives one row per bucket, credits descending then key, with every bucket shown and no
top-N fold. `effort` is the row's `reasoning_effort` (see [metrics](metrics.md)), taken
only when it has a level's shape (`effort.EFFORT_LEVEL_SHAPE_RE`, the pattern `chat_persistence` checks a level read back from disk against), since the reading process lacks the gateway's set of levels;
any other value, and a row written before the key, is unattributed. `session` is the report's own dimension (the series route does not offer
it): a row keys by its session slot, and a slot that is not a session in its own right
(a `subagent:*` fragment) keys by its channel, so all subagent turns form one
`subagent` row and stay in the total. A row with no value for the dimension lands in
`__unattributed__`, printed as `(unattributed)`. Every admitted row counts one turn,
a zero-credit turn included.

A figure a cell's harness does not report is not printed as zero: the Daily History
table's per-day rule (see [learn-cron-dashboard](learn-cron-dashboard.md), "Every shard
row records both `credits` and the dollar `cost`") applied to every cell -- each day,
each bucket, and the totals. `credits` is `null` when the cell's credits sum to zero
while its cost is positive, otherwise a number; `cost` and `tokens` (input + output +
cache create + cache read) are `null` when they sum to zero, since kiro-cli and KAS
write both as a hard zero. The table prints `null` as `-` and shows the Cost and
Tokens columns only when some row carries one. The decision is made from the rows,
never from config, because a crew member on another harness writes to the same store.

`--json` prints one JSON document, `usage_rows.build_report`'s payload (`by`, `days`,
`from`, `to`, `totals`, `rows`, `truncated`, `complete_from`), and nothing else. When
the reader's row cap may have shortened this window (`truncated`), the table says the
window may undercount and that every turn from `complete_from` on is counted (no day
is named when even the newest shard was not read whole). Past the cap the shared
reader also logs its own warning on stderr; that line describes the 30-day scan, not
this window.

## App Dev Mode

`kirocrew app dev <name> [--off] [--confirm-out-of-install-root]` toggles an
installed App Kit app into (or, with `--off`, out of) **dev mode**, which speeds
the app-UI edit loop by serving UI files uncached and live-reloading the
dashboard on file change. The command writes the flag out-of-process; the
running gateway's watcher picks it up within one poll interval, so no gateway
restart is needed. Full App Kit developer docs live in
`docs/app-kit/api-reference.md`; the durable contract surfaces this feature
introduces are:

- **Persisted schema — `installed.json` `dev: bool`** (default `false`): a
  per-app flag in each app's `~/.kiro/crew/apps/<name>/installed.json`. Tolerant
  on read (absent ⇒ `false`), reversible, no migration. This field is the
  authoritative source of truth for **watching and no-store serving**; enabling
  also records a gateway-owned **operator grant** binding the ui root's resolved
  path, which is what authorizes serving a ui root outside the install directory
  (see api-reference.md). Builtin apps cannot enter dev mode.
- **Endpoint — `POST /api/apps/{name}/dev`**, body `{"enabled": <bool>}`,
  returns `{"name": <name>, "dev": <bool>}`. Behind standard gateway auth;
  emits an `app_dev_mode` SEL audit event. `400` for a non-boolean body, a
  builtin app, an unsafe app name, or a refused grant (a sensitive ui root is
  never grantable; an out-of-install root always answers `400` over HTTP —
  only the CLI flag, run on the gateway host, supplies the confirmation,
  because a request-body flag from the dashboard origin is app-controllable);
  `404` when the app is not installed. The flag is additionally operator-only
  against agent shells through three tiers: the builtin rule
  `self-protection-dev-mode-out-of-root-confirm` (literal text plus its argv
  floor) refuses any agent shell command carrying it; the flag's consumption
  point performs a runtime human-vs-agent check that refuses a process
  showing evidence of agent-shell confinement
  (`dev_mode_operator_attestation_required`) — closing runtime flag
  synthesis, which no command-text scan can see; and the grant record
  (`~/.kiro/crew/apps/.dev-grants.json`) is sealed read-only inside the agent
  OS sandbox
  (materialized at gateway startup so the seal always has a target), so a
  sandboxed process cannot write a grant at all — any grant-touching toggle
  from such a process is refused up front
  (`dev_mode_grant_record_readonly`; use the dashboard toggle instead). Only
  the operator's own terminal can supply the attestation — and both the
  confirmed grant and each refusal emit a SEL event
  (`dev_mode_out_of_install_grant` for the permission decision,
  `dev_mode_grant_write` for the sealed-record refusal).
- **WebSocket event — `app_reload`**, payload `{"app": <name>, "ts": <float>}`,
  broadcast when a dev-mode app's `ui/` tree changes; the dashboard reloads that
  app so edits appear immediately. A successful `kirocrew app install` or
  `kirocrew app update` through the gateway sends it too
  ([app-kit-platform §18](app-kit-platform.md)).
- **Serving behavior:** while an app is in dev mode the gateway serves its UI
  with `Cache-Control: no-store`; otherwise the standard revalidation header
  applies.

An internal, unstable sentinel cache under `~/.kiro/crew/apps/` mirrors the set of
dev-mode apps so the zero-dev-apps steady state costs one `stat()` per second.
It is a derived cache reconciled from `installed.json` at watcher init (under a
cross-process lock, atomic with concurrent toggles), **not** part of the App Kit
contract — its path and format are internal and may change without notice.

## Connected Computer Commands

`kirocrew connected-computer <command>` (feature preview `connected_computers`;
owner: `connected_computers/cli.py`, spec: [providers.md](providers.md)). None is an
agent tool, and no verb SHARES a folder: a terminal check is passed by any
pseudo-terminal wrapper, so sharing needs the desktop app's native dialog and folder
picker.

| Command | Runs on | Does |
|---|---|---|
| `enroll --stdin` | remote gateway, over SSH | enrolls the calling computer, prints its id and connector credential once; refused while the preview is off there |
| `forget --stdin` | remote gateway, over SSH | atomically revokes only the supplied device/fingerprint/`cgen` enrollment; a stale, duplicate or legacy unscoped request succeeds as already replaced without touching a newer enrollment |
| `devices [--json]`, `revoke <id>`, `remove <id>` | remote gateway | the owner's view; `remove` never touches the computer's files |
| `status [--json]` | local machine | this computer's grants (never a credential) |
| `off` | local machine | revokes every grant, offline and with the keyring locked, waits for the local controller's bounded stop, then tells each reachable remote |
| `reset-protection` | local machine | interactive terminal only: revokes every grant and forgets the protected keys after the OS keyring lost them; deletes nothing |
| `desktop-host` | local machine | the desktop app's local controller on stdin/stdout only; opens no socket |

## Computer Use Commands

`kirocrew computer {doctor [--json] | apps | call}` — hand-rolled dispatch
rather than argparse subparsers, because the parent CLI forwards `REMAINDER`
(see [computer-use.md](computer-use.md)).

**`doctor`** reports, in order: whether the platform is supported, with the driver's
reason when it is not, and also when it is but every call still refuses with that
reason (a Windows session with no desktop, a driver not installed yet: `Supported:
yes, but no call runs until this is fixed: <reason>`, exit code still 0), whether
the keystone primary enable at
`~/.kiro/crew/computer_use.json` is on, a `Chat backend:` line (`withheld_on_backend`
in `--json`) only when chats on the configured `agent.acp_backend` will not load
the tools (see [computer-use.md](computer-use.md) for which remedy it names on which
backend), a `Private desktop:` part on Linux while the `virtual_desktop` key is on, or
while it is off under the built-in driver and no desktop session is found (its setting, the missing programs, the install command
and that the gateway owns it, under `private_desktop` in `--json`), and the macOS TCC
probe (`AXIsProcessTrusted()` + `CGPreflightScreenCaptureAccess()`). The probe is
**advisory and never a gate**: macOS attributes a grant to the process it holds
*responsible* for the tree, so both rows can read `missing` while a
full-fidelity capture succeeds; that was observed live. Both rows are read in the
command's own process, so from a terminal they answer for that terminal's app, not for
the app that started the gateway, and the gateway's send gate never reads them (see
[computer-use.md](computer-use.md), "Permission probes are ADVISORY, never a gate").
`doctor` therefore prints a
`Grant to:` line naming the app a user should actually grant, rendered in English
from `responsible.kind` (the desktop app, the terminal that started a dev gateway,
another app, a program, or, for a `self` answer, the remedy of starting Kiro Crew
from the desktop app or a terminal kept open), and says outright that "not detected" does
not always mean unavailable. The `Grant to:` reading is the running gateway's when one
holds `gateway.lock`, else the command's own; `--json` says which in
`permissions.responsible.subject` (`gateway` or `command`), beside `kind` and
`name`. `permissions.responsible_hint` stays in `--json`, always empty, for one
release. It never calls
`CGRequestScreenCaptureAccess`, which would pop a system dialog from a background
process.

The Settings permission rows do not come from `--json`: the gateway runs the
lighter `python -m kiro_crew.computer_use.permission_probe` child, which asks the
same driver probe and reads the same responsible app without the CLI's start-up.
Either way the native calls run in a short-lived subprocess, so a native fault
cannot take down the gateway and with it cron, Slack and the dashboard WebSocket.

**`apps`** lists on-screen applications resolved from
`CGWindowListCopyWindowInfo` (layer-0 windows only, never `pgrep` — a `pgrep -n`
lookup returns short-lived helper pids whose accessibility tree is empty). It runs
`computer_list_apps` through the SAME gated dispatcher as `call`, so it is refused
while the feature is disabled, in an unattended session, or under a policy that bans
computer use — the agent can run this command with bash, so an ungated version was
an unauthorized read of every window title. While the private desktop's key is on,
`apps` and `call` are refused with "The private desktop belongs to the gateway; run
this call through the gateway.": only the gateway owns that desktop.

**`call`** runs one tool — `call computer_get_state app=Finder` — or a whole
sequence in ONE process: `call --calls '[{"tool":"computer_get_state","args":
{"app":"Finder"}},{"tool":"computer_click","args":{"app":"Finder",
"element_index":12}}]'`. The batch form exists because `element_index` values only
resolve against the per-process snapshot cache that produced them, so two separate
invocations cannot share them. `call --calls-file calls.json` reads the same array
from a file (`-` reads standard input): it is the form to use on Windows, where
PowerShell and `cmd.exe` do not pass the quoted `--calls '<json>'` through
`kirocrew.cmd` intact. `key=value` arguments are JSON-decoded when they can
be (`element_index=3` → int, `screenshot=false` → bool) and kept as text otherwise
(`app=Finder`). `--json` emits `[{tool, text}, …]`; the exit code is non-zero if any
reply carries the `Error: ` prefix, and a batch runs to completion rather than
aborting at the first refusal.

`call` goes through `computer_use.tools.dispatch_tool`, the **same** chokepoint an
agent call traverses, so the primary enable, the target policy and the secure-field
floors all apply — it is a reproduction tool, not a bypass. Its session key is the
attended `cli_chat` surface, which is what the SEL audit records. There is no
separate diagnostics opt-in and no identity proof: the unattended-surface refusal
that made one necessary was removed along with the rest of the computer-use
governance model.

All three are **human-facing**. `apps` has an MCP twin (`computer_list_apps`) per
the MCP-first rule; `doctor` is a permission diagnostic rather than a capability,
so the rule does not bind it; and `call` adds no capability at all — it is a
harness over the eleven existing MCP tools, and deliberately has **no** MCP twin,
because a tool that runs other tools would let a model launder one per-call gate
decision into many. There is deliberately **no** `kirocrew computer state <app>` —
that would be a second, CLI-shaped spelling of an LLM-facing capability and would
have to be an MCP tool instead (it is: `computer_get_state`).

## Gateway Test Harness

Four composable flags let an integration test or eval harness boot a gateway
deterministically, with no model and no developer-machine state:

```bash
kirocrew gateway --test-mode          # bundle: ephemeral port + json-ready + no tunnel + reads approval
kirocrew gateway --port auto          # OS-assigned port, avoiding a collision with a real gateway
kirocrew gateway --json-ready         # print KIROCREW_READY:{port,token,pid,home} once listening
kirocrew gateway --approval reads     # auto-approve read-only tools
kirocrew gateway --approval yolo      # auto-approve ALL tools
```

`--json-ready` is what makes the harness race-free: the caller waits for the
`KIROCREW_READY` line instead of polling a port, and reads the token from it rather
than minting one.

**`--test-mode` and `--seed` imply `--no-tunnel`.** A test or seeded home may hold a
real sign-in or a team key, and a Crew with a team key hosts through the Kiro relay
by default, so without this every such gateway would register with the production
relay. `cli_gateway_boot._resolve_gateway_args` forces `no_tunnel` for both.

**A `--test-mode` gateway on its own data home gets its own Kiro home too.**
`KIROCREW_HOME` moves only the data home; `config.paths.kiro_home()` still names the
real `~/.kiro`, so the Bots a test gateway creates would land in the real
`~/.kiro/mates/agents` and its owner record. Before the platform boot resolves it,
`cli_gateway_boot._isolate_test_mode_kiro_home` sets `KIRO_HOME` to
`<data home>/kiro`, the value a pod gets (`pod.runtime.build_pod_env`). It leaves
alone a run without `--test-mode`, one whose `KIRO_HOME` is already set, and one whose
data home is unset or is a main gateway home (`seed._protected_homes`: `~/.kiro/crew`
or the legacy `~/.kirocrew`), which shares the real Kiro home on purpose.

**`--approval yolo` refuses to start unless `KIROCREW_HOME` is explicitly set to a
non-default path.** The flag disables every per-call approval, so pointing it at the
real data home would let a test drive an operator's live sessions and credentials.
The guard is a startup refusal rather than a warning because a warning in CI output
is not read.

Background turns read the flag on each approval. Dashboard chats read the
process-wide safety override instead, so `start_dashboard` arms it at startup from
the flag (`_apply_startup_yolo`) through the declared grant
`agent.dangerouslySkipPermissions` uses, with source `cli`. Its activation audit is
critical (no audit row, no grant), it has no expiry unless the `yolo_duration`
scope or `yolo_max_seconds` bounds it, and it is refused when an `approval_modes`
policy denies `yolo`. The grant is the dashboard's only (`SafetyOverride.is_cli_launch`):
Slack's `is_yolo_mode` ignores it, and so does a dashboard turn a channel message
started or steered, or one in a channel-linked slot (`DashboardState.yolo_reaches`),
and so does a Kiro Workflows step of a run such a turn started, for the run's whole
life, and of a run the gateway holds no record of starting, such as one recovered after
a restart (`chat_turn/kas_step_mode._kas_step_mode_reader`, the router's record of each
run's origin, [kas-workflows.md](kas-workflows.md)),
and so does the turn that reads the end of a run channel content started, or of
one with no such record, which inherits the run's origin for this grant only, with
the steps of a run its model starts,
and so do dashboard channel agents.
Those keep asking exactly as without the flag. Other channels already auto-approve
under the flag itself. That policy, and picking another mode in the dashboard,
change dashboard chats only: background turns keep following the flag while the
gateway runs. The tool gate's deny list and protected paths still refuse under it.

The desktop shell reads the effective Connected computers switch with
`kirocrew connected-computer preview`. Its JSON answer is
`{"enabled": true|false, "switch": true|false|null}` from the shared flag
authority, including Linux, edition and Shared Crew restrictions. The app
starts a desktop host only on `"enabled": true`. `switch` is
`flag.local_switch`: `null` when the configuration could not be read. It is
not read-only: a `switch` read as `false` runs the local Off in that data home
(every active grant is revoked and the Off generation moves) before it
answers, and `null` revokes nothing. It starts no connector or desktop host.

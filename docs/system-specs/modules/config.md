# Config Module

<!-- docs-lint: wrong-on-purpose crewmate_dynamic_capabilities -->

## Overview

The config package loads runtime configuration from `~/.kiro/crew/config.json`
using stdlib dataclasses with sensible defaults. `config/sections.py` and
`config/loader.py` are the two facades callers import. Each composes the owner
modules below and re-exports their names as the same objects, so an existing
`config.loader.X` or `config.sections.X` import keeps resolving.

`paths.scratch_root_override_path_hint()` reads the scratch override pin without
validation, directory creation or filesystem probes. Before the pin exists it
returns the configured spelling for the security gate's bounded resolver; this
hint does not authorize allocation.

A patch reaches the code that looks the name up in the patched module, and only
that code. `config/loader.py` is a mirrored facade (`kiro_crew._facade_mirror`):
its code lives in the `config/loader_*.py` owners listed below, and a write or
delete of a name through `config.loader` lands in every owner that binds it, so the
names the loader family reads are call-time seams on the loader: `config_path`, `config_dir`, `config_local_path`, `env_path`,
`workspace_root`, `_default_workspace_base`, `write_config_atomically`,
`update_config_locked`, `atomic_write`, `_config_write_lock`,
`_config_fingerprint`, `_validate_config_data`, `_persist_config_migration`,
`_apply_document_migrations`, `_log_config_clamp_event`,
`_DEFAULT_CHAT_TURN_TIMEOUT_SECS`, `DEFAULT_POOL_SIZE`, `unsandboxed_exec_declared`,
`acp_backend_declared`, `publish_config_timezone`, `record_adoptions` (the loader passes it to the
migration transform at call time), each `_build_*` name as `build_config`
calls it, and the published-snapshot globals. A helper or constant read INSIDE a
relocated builder or migration rule is patched on the module that reads it:
`config.section_builders` for the value coercers, the STT, computer-use and
instance bounds, `coerce_runtime_ceiling` (which reads the monitoring bounds in
`monitoring.limits`), the `_resolve_stub_*` roster
readers and the section DTO classes a builder constructs (a replacement must be a
dataclass, and its field defaults are what an omitted key reads); `config.migration` for
`auto_adoptable`, `drop_drifted_keys`, `stored_value_or_none`,
`superseded_default_drift` and `drift_summary` (neither module is a loader owner,
so the loader's mirror does not reach them). The loader facade and
`config.migration` hold the same warn-once set `_REPORTED_SUPERSEDED_KEYS`: clear
it with `.clear()`, never rebind it. `test_config_refactor_contract.py` pins
representative seams of each kind; `test_facade_mirror_guards.py` holds every name
the test trees patch through the loader to reaching every owner that binds it.
`cli_config.py` is not a loader owner, so it does not copy `config_path` or
`config_local_path` at import: its own functions of those names call
`loader.config_path()` / `loader.config_local_path()` at every call. A patch of
the loader therefore reaches `config set`, an undo restores it, and a patch of
`kiro_crew.cli_config.config_path` stays a seam for that module alone
(`test_cli_config_path_lookup.py`).

| Owner | Owns |
|---|---|
| `config/fields.py` | `_meta` field metadata, the `_safe_*` value coercers every section shares, and `field_default`, the one reader of a DTO field's declared default (`SectionReader` reads through it). An integer coercer keeps a legacy numeric string or integral float already in a config file (`"5"` -> 5, `5.0` -> 5) and rejects booleans and non-integral, malformed or non-finite values in favour of the default. A leaf: it imports nothing from `kiro_crew`. |
| `config/sections.py` | The facade other specs and tests name for the section DTOs below and for the three domain owners after them: it re-exports every name they define as the same object, and defines nothing of its own. |
| `config/sections_defaults.py` | `SectionReader`, which resolves a builder's omitted key and coercer fallback to the DTO field's declared default, and the named defaults a DTO field and a load fallback share (`DEFAULT_MODEL`, `DEFAULT_POOL_SIZE`, ...). |
| `config/sections_agent_env.py` | The environment an agent process receives: the `agent.env` name policy and its refusals, `agent.child_env_defaults` and `agent.deepseek_env`, and the keyed dashboard writes of `agent.strands_env` and `agent.deepseek_env` (`DASHBOARD_KEYED_ENV_MAPS`: one validator per map over a shared body, one merge). |
| `config/strands_providers.py` | `agent.strands_providers`, the user's own Strands provider list: type coercion, the entry rules (id, wire, base URL, region, key, extra headers) checked at dashboard save and at spawn, the dashboard's change keyed by entry id and its merge, the plaintext-key and plaintext-header-value check the publish floor runs, and the entry's key-file names. Not on the `sections` facade; consumers import it directly. |
| `config/sections_agent_fields.py` | Field coercion for `agent` and the crew records: model pins, role maps, effort, the context-token map, approval modes, the avatar record and bot-name filter, the jail, ACP-backend, YOLO-duration and completion-keep readers, and the KAS bundle url. |
| `config/sections_agent_capacity.py` | `CAPACITY_META`: the labels and help texts of the `AgentConfig` fields for runtime sharing, sub-agent limits, memory thresholds, admission, start limits and dependency waits. The fields and their defaults stay in `config/sections_agent.py`. |
| `config/sections_agent.py` | `AgentConfig`, and the readers that resolve against its declared defaults. |
| `config/sections_session.py` | `session`, the crew record `KiroCrewAgentConfig`, `workspaces`, `session_environments` (its DTOs; validation lives in `config/session_environments.py`) and a session's `ResolvedBindings`. |
| `config/sections_limits.py` | The bounds constants the loader's clamps and the dashboard's write gate share, and `resource_limits`. |
| `config/sections_tailnet.py`, `config/sections_dashboard.py`, `config/sections_dashboard_hosts.py` | `dashboard`: `TailscaleConfig` and its parser; the DTO with its Jira and link-rule records; the host-list and link-pattern coercers. |
| `config/sections_slack.py`, `config/sections_telegram.py`, `config/sections_channels.py` | The messaging channels: Slack with its per-channel records and the activation modes; Telegram; and the others with the coercers they share. |
| `config/sections_stt.py`, `config/sections_decisions.py`, `config/sections_telemetry.py` | Speech-to-text and its degradation rules; `decisions`; `telemetry` and `wakatime`. |
| `config/sections_computer_use.py` | `computer_use`: `ComputerUseConfig`, the accessibility-walk and screenshot limits and the cursor overlay switch. The enable is not a field here (see [Computer use: no `enabled` field here](#computer-use-no-enabled-field-here)). |
| `config/sections_pods.py` | `pods`: `PodsConfig`, `pods.sign_in` (`host` or `api_key`), how the pods `kirocrew pod up` starts sign in (see [Pod sign-in](#pod-sign-in-podssign_in)). |
| `config/sections_app_hosts.py` | `app_hosts`: the owner's limits on the remote hosts an app launches through `ctx.hosts` (`max_live_per_app`, `lifetime_hours`, `max_attached_per_app`, `sizes`), read by `apps/hosts_sdk.py` at each launch; `fail_closed_app_hosts`, called by `loader_pipeline` before schema validation, reads a malformed value as its tightest one; see [cloud.md](cloud.md#hosts-an-app-launches). |
| `config/sections_files.py` | `files`: the file viewer's on-disk budgets (`files.diff_cache_max_bytes`, read by `dashboard/file_diff/cache.py` at each store; see [file-diff.md](file-diff.md)). |
| `config/memory_sections.py` | `memory`, `knowledge`, `skills`, `session_summary` and the named `memory_stores` records. |
| `config/integration_sections.py` | `mcp`, `mcp_gateway` (with the MCP stub roster readers the gateway seed shares), `instances`, `tunnel`, `publish`, `aws` and the external app `registries`. It imports `ComputerUseConfig` from `sections_computer_use.py`, so `integration_sections.ComputerUseConfig` stays the same class. |
| `config/service_sections.py` | `taskrunner`, `messaging`, `cron`, `cron_history`, `monitoring`, `heartbeat`, `watchdog`, `work_ledger` and `power`. |
| `config/section_builders.py` | The `_build_*` helper of 31 sections (plus `_build_code_channel_defaults` and `_build_shared_access`, which `_build_slack_config` calls), grouped by the module that owns each section's DTO. Each reads its section through `sections.SectionReader`, so an omitted key builds the DTO field's default and a `read()` coercer falls back to it; the values a builder keeps of its own and the deliberate departures are listed under "Defaults come from the DTO fields". Four `_build_*` helpers stay in the loader (agent, session, telemetry, dashboard). Sections with no helper are built inline in the loader's `build_config` (`heartbeat`, the external app `registries`, the added Kiro Space store ids `market_registries` (`loader_builders._market_registry_ids`), `memory_stores`, the `agents` crew roster, `workspaces`) or by their DTO (`DecisionsConfig.from_raw`, `ResourceLimitsConfig.from_raw`, `ChannelConfig.from_dict` for `slack_channels`). |
| `config/migration.py` | The write-back migration ids, the document transform `apply_document_migrations`, the one-shot `connections_ui` marker name and its pre-launch cohort test, the legacy `skills.lazy_load` cohort test, superseded-default reporting, and the in-memory half of an adoption. |
| `config/resolution.py` | Raw overlay merging, top-level section classification, and degraded-input tracking. |
| `config/validation.py`, `config/schema.py` | Schema validation with the validated-data cache, and the JSON schema and restart registry built from the DTOs. |
| `config/paths.py`, `config/live.py`, `config/live_last_good.py`, `config/unstatable.py`, `config/superseded_defaults.py`, `config/unparsed.py` | Pure path primitives, the one live-config watcher and applier registry, the section the watcher keeps while a read cannot read it (`keep_last_good_sections`), the watcher's warn-once for a config file that is listed but cannot be stat'ed, the superseded-default registry with its acknowledgment ledger, and `read_as_defaults`, which a pass that deletes by a setting asks before it acts on a loaded snapshot (the archive retention sweep, and the memory-backup rotation of the heartbeat and of `kirocrew memory backup` without `--keep`). |
| `config/loader.py` and `config/loader_*.py` | The loader facade and its nine owners: `KiroCrewConfig` (load, serialize, save, model and provider resolution) and the load core, one responsibility per owner (see "The loader owners" below). |

Imports run one way: `fields`, then the section owners (the `sections_*`
owners import each other lowest layer first, in the facade's `_OWNERS` order),
then `sections`, then `section_builders` and `migration`, then the loader owners
in the order of the table below, then the `loader` facade. Each module imports
only modules earlier in that order plus the existing leaves (`sections` and
`sections_tailnet` import `resolution`, `migration` imports
`superseded_defaults`, and neither leaf imports back), and none of the section
owners, `section_builders` or `migration` imports `loader`, `schema` or
`validation`; `test_config_module_boundaries.py` pins the graph. Among the section
owners, `integration_sections` imports `sections_computer_use`, which imports only
`fields`, for the `ComputerUseConfig` it hands out. No loader owner
imports the facade. Every module
split out of the loader logs as `kiro_crew.config.loader`, so a relocated warning
keeps the record name operators filter on.

`sections.py` stays the import path because other specs name it for these DTOs:
[messaging](messaging.md) (the channel restart flags), [slack-gateway](slack-gateway.md),
[crew-mode](crew-mode.md), [history](history.md), [stt-streaming](stt-streaming.md),
[metrics](metrics.md), [decisions](decisions.md), [security](security.md),
[model-selection](../common/model-selection.md), [model-fallback](model-fallback.md),
[subagent](subagent.md), [acp-client](acp-client.md) and
[crew-log-projection](crew-log-projection.md). It is a `_facade_mirror` facade: a patch
through it reaches every owner that binds the name, and the STT warn-once markers an
owner rebinds are read from that owner. Four source scans allow a construct only in its
owner: `ResourceLimitsConfig.from_raw` (`sections_limits.py`), `_tailscale_config_from`
(`sections_tailnet.py`), the `_AVATAR_MOTIONS` literal (`sections_agent_fields.py`) and
the `AgentConfig.acp_backend` declaration (`sections_agent.py`).

### The loader owners

`config/loader.py` stays the import path and the patch seam: it keeps every name
it bound before its owners existed, and serves each owner-defined name from the
owner that defines it. Its own code is the effective-model resolution
(`resolve_effective_model`, `resolve_app_spawn_model`, `app_model_pin`, the
kiro-agent reference check) and `build_provider_factory`, the platform seam in
front of `KiroCrewConfig.create_provider_factory`. That method builds
`AcpProvider` through `agent_sdk.drivers.acp.build_acp_provider`, so no config
module imports the ACP layer. The rest lives in one owner per responsibility, lowest layer first:

| Owner | Owns |
|---|---|
| `config/loader_credentials.py` | Credential keys (`CRED_*`, `CREDENTIAL_KEYS`, named by [code-style](../common/code-style.md)), the `.env` reader and its decoder, `secret://` env resolution, the `kiro-cli` API-key injection, the dashboard port. |
| `config/launch_cred_keys.py` | The `.env` credential names a container launch wrote (`.env-launch-keys`, names only), kept across starts so a launch hand-over never sends such a line; Kiro Crew's own `.env` writer drops a name it writes. |
| `config/loader_locations.py` | The data-home and workspace path helpers (`config_path`, `config_local_path`, the per-feature state paths, `workspace_root`, `pending_saved_workspace_root` (the gateway boot's "saved root not there yet" check, see [Workspace Root](#workspace-root)), `workspace_dir_from_entry`, `usable_workspace_dir_from_entry` (the base workspace folder instead of one that is missing, sensitive, or exactly the filesystem root, the owner's home folder or the data home (`_is_broad_root`), for a cron fire and a Slack channel turn; a folder it keeps comes back as the realpath it judged, and one with a link that appeared on it since is refused), `materialize_workspace_dir`), `read_local_secret`, and `read_merged_config_files`, the raw read for a reader that stays off the dataclass graph: it merges `config.local.json` over `config.json` as whole documents, as the loader does, before any section is read. |
| `config/bot_loss.py` | `holdings`: the Bots, named memory stores and adopted apps of a document, names only; `bot_loss` / `bot_loss_refusal`: whether a `config.json` write would drop every Bot or every named memory store, and `bot_loss_refusal` also whether it drops an `adopted` entry of `agent.apps_builtin_adoption` (an owner's write may) |
| `config/config_history.py` | The kept earlier versions of `config.json`: which there are (`copies`), keeping one (`keep`), and why the last one could not be kept (`failure`). See "Earlier versions" below. |
| `config/config_history_writes.py` | When a version is kept: `keep_replaced` and `keep_version` around each write (called by `endorsing` alone), `keep_loaded_config` at each gateway load. Imported only by a write or the gateway, never by a process that just reads settings. |
| `config/loader_document.py` | Document I/O: `_raw_config`, `read_config_for_update`, the publish floor, `write_config_atomically`, `update_config_locked` and its lock, the meta stamp, the unsandboxed-exec policy and `acp_backend_declared` read from the raw document, and the validated-document cache fingerprint. The config-writer scans exempt it with `loader_config.py` (`save`). |
| `config/write_provenance.py` | The record of the latest `config.json` / `config.local.json` / `refresh_chains.json` inode this gateway process published (read from the staged descriptor, held open), vouched for from each file of the bounded run of its own saves that led to it, with its per-process nonce, read by the Linux launcher's pin (security.md). Written by `write_config_atomically` and the refresh-token store; logs under `kiro_crew.config.loader`. |
| `config/loader_builders.py` | The load-time field readers, the security clamp and its SEL event, the agent, session, telemetry and dashboard `_build_*` helpers, the harness-choice mapping (`_read_backend_choice`, `_stored_agent_dict`, `_restore_stored_harness_fields`), and the loop-stall and managed-launch readers. |
| `config/loader_snapshots.py` | Published snapshots (the materialized agents with their scan, refresh, dispatch and default-agent healer; the alias table; the compaction threshold; the timezone, with each value it held since this process first published one) and the resolvers that answer from them. Every `global` it rebinds has its one home here, served through the facade. |
| `config/loader_agents.py` | Agent resolution: `resolve_crew_identity`, `resolve_agent_identity`, `resolve_agent_bindings`. |
| `config/loader_writeback.py` | Write-back persistence: `_persist_config_migration`, the backup (taken only once the write may go ahead: a pending file is refused by `refuse_save_if_pending` before any `.bak` is copied), and the `_apply_document_migrations` seam that passes `record_adoptions` to the transform. |
| `config/loader_config.py` | `KiroCrewConfig`: fields, `load`, `to_dict`, `save`, model, effort and credential resolution, and the provider factory. |
| `config/loader_pipeline.py` | The load pipeline (`ConfigDocument`, `read_config_document`, `build_config`, `persist_write_back`) and the one-call loaders built on the class (`workspace_dir_for`, `default_project_dir`, `load_config_with_content_stamp`, `load_loop_stall_exit_after`). |
| `config/syntax_report.py` | The person-facing report of a `config.json` / `config.local.json` that does not parse: `find_config_syntax_errors` reads each file as it is on disk (read-only, never repaired or moved, a FIFO or device refused through `loosening_provenance.read_regular_with_retry` as the loader refuses it) and returns the path, the line and column the loader stops at (line ends read as `read_config_text` reads them, so a lone CR ends a line; for a file that is not UTF-8, those of the first byte that does not decode), the parser's reason, one fix (a missing comma names the line it belongs at the end of, or its column when the line goes on; a comma is added only before a next value and removed only before a closing bracket, else the fix names the line and column) and the `<path>.bak` migration copy when one exists. It quotes no text of the file, so a credential on the broken line (quoted or not) never reaches the terminal, the log or the bell. A broken `config.local.json` says `config.json` still applies, since the loader drops only the overlay. Where the sandbox seals these files `loosening_provenance.reconcile` serves a parseable endorsed copy instead of the disk bytes (the report asks `reconcile` itself), so the report says the last approved settings are in effect and the fixed edit must be applied in Settings > Security or with `kirocrew config pending`, not that defaults run. The gateway prints it to stderr and the log once it is ready and keeps one critical `system.agent` bell note keyed `config-syntax-error` (`notifications/config_syntax_note.py`): a restart whose stored note carries the same body rings nothing, and the first start that finds the files parse removes it. The report's "will not save over the file" sentence rests on `save()` and `read_config_for_update()` refusing an unparseable file (above), and names the interactive writer that resets the reported file on purpose (`on_corrupt="reset"`): `kirocrew config set --local` for the overlay, `kirocrew config set --file` for `config.json`. |

**Earlier versions of `config.json`.** `config/config_history.py` keeps one file per version in
`<data home>/config-history/<UTC time it took effect>[-<microseconds>us]-<digest>.json`; the
microseconds, how long it was in effect, are added once it is replaced (after the clock was set back they
come from the file's own write time, and a version saved before that counts as settled). `endorsing` keeps the version
a write replaces before the write (the endorsed copy where the seal applies, else the file on disk)
and the version it wrote after it. The config watcher keeps the version it loads
(`keep_loaded_config`, on every load, and always the text that load parsed, not a second read; the
version the gateway booted with comes first, in a worker thread, so it holds up no start; one that was
replaced by then goes by its file's time before the versions that took its place), so what an editor or a script
wrote is held before the next outside write replaces it; an edit still pending is not in effect, so
it is a version only once applied. One that is discarded, or that a restore replaces, is set aside (below)
and never listed. The same goes for the file beside an endorsed copy that is there but cannot be read or
parsed: what was in effect is not known then. The watcher waits up to 2 seconds for the config lock,
in its worker thread, then goes on without it. It takes no lock, and so leaves no `.lock` file, for a
`config.json` that links out of the data home (`_inside_data_home`, as the load's write-back asks); a load
without the lock deletes no version, so there the next save does. A half-written file does not parse, so it is no version
and pushes none out, and the next load keeps the finished one. The digest leaves out `meta`, whose time stamp every
save changes, and content equal to the newest copy is not kept twice; a newest copy
that is damaged (its content no longer matches the digest in its name) is written again under its own name, with its own time. Content that is not a JSON
object is never kept as a version. The snapshot restore, which installs by copy, moves the file it replaces to
its own backup folder instead.

Kept: new versions and older ones are counted apart, so neither takes a place from the other. A count is of
files: going back and forth between two contents makes a new file each time.

- New, up to 200 files: every version written in the last 24 hours, and the 20 newest whatever their age. One
  of these can go only when there are more than 200. Then those that were in effect for less than 10 minutes go
  first, oldest first; the 20 newest, and the ones that the rule below picks among the new ones, stay.
- Older, up to 37 files: all others, and only what this rule picks among them stays: the 10 newest of these older
  ones, the 10 newest that were in effect for 10 minutes or longer, the longest-lived one between each two of
  those, and the last of each of the 7 newest days with a change. So a day of 200 quick saves shrinks to about 30
  to 50 files at the first save after it is over.

Versions are deleted (`config_history.prune`) only once a new `config.json` has landed: at the end of
`endorsing`, and when the gateway loads a file that another program wrote. Before a write there is only keeping.
So a write that fails, is refused or is killed on the way deletes no version, "nothing was changed" holds for the
list too, and more than 237 files can be there until the next write that lands. A write that keeps failing does not
pile up copies: the content it would replace is the newest version already. The copy a gateway start keeps, a load that did
not get the config lock, and a save whose own copy could not be kept delete none either. Nor do two writes that the
program makes on its own (`write_provenance.upkeep`): the load's write-back of an old or emptied file, which
every command does first, `config restore ID` included, and the version stamp at a gateway start. The config
watcher's load is not one of them: it deletes when its write-back lands, also for an upgrade that an earlier load
could not write. Any other write of
the program that lands, such as a one-time repair at a gateway start, counts as a save and deletes as one. A restore
that lands can delete day-old versions that its own list still showed, never the one it puts back or the one it
replaces.

The age is counted from the later of two times: when the copy was written, and when its version took effect,
which is always after the version before it. So an old time from `cp -p`, a clock that was set back, or one that
was behind and is put right does not make a version look old. Two cases are left to the 20 newest: a clock that
jumps ahead by a day or more, which looks like a day without a save, and a clock a day or more behind while no
earlier version was there. A copy holds whatever secret the
file held: the folder is 0700 and the files 0600, every agent sandbox hides it
(`sandbox_leaves._CREW_HIDDEN_LEAVES`), the file tools refuse it, and no log line, note or command
prints a value from one. A secret that the owner removes from `config.json` stays in the versions that
held it until the rules above delete each of them, which has no fixed end. To clear it at once, the owner
saves without it first (that save keeps the version with it) and applies the edit if it is held for review
(Apply keeps that version too), then deletes the files inside `config-history` and `config.json.bak`, the copy
from before the last upgrade, by hand; saves go on, and the earlier versions are gone. A removed key still
works until it is revoked where it was issued.

A copy that cannot be written does not cost the owner the save. The save lands, a warning names the
folder and the system's reason (a terminal command prints it), and the gateway raises one bell note
per run of failures, not per save and not again once deleted
(`notifications/config_history_note.py`), acknowledged once a copy is written again, by any process:
also when the gateway restarted in between and finds a newest copy written after the note rang. A
change of the note that cannot be written to the notification log is written at a later sync.
Only two writes do not go ahead without the version they replace: a restore, and an owner's write
that drops every Bot, a single one included, or whose old file cannot be read to tell. An owner's
write is one with `allow_bot_loss=True` or the Apply or Discard of a held edit. Those and a restore
first set the file itself aside when no copy of it can be kept: it gets a second name,
`set-aside-<time>-<4 hex digits>-config.json` in `config-history`, not listed by `config restore`. After each such
write the 20 newest stay (`drop_old_set_aside`); only regular files of this account with a name of exactly
that form are ever deleted. A hard link needs no room for a second copy; where the
disk gives none, as to another disk, a file that can be read is copied to that name. Nothing is put
beside `config.json`, where a sandbox could read it. This also holds for `config edit` over a file that
does not parse, so that one leaves no `config.json.unreadable`. When the write lands, the log, which a
terminal command prints, says how to use it (paste its text into `config edit`, which also takes a file
with no Bots; `config set --file` refuses both that and a path in this folder), and it is made 0600; when the write fails, the second
name goes and the live file keeps its mode. When the folder takes nothing, those two writes are refused
with `ConfigWriteRefused`, nothing changed: one sentence on what happened, one on what to do. Every
other write goes ahead with the warning.

**The names `config.json` and its endorsed copy are never empty.** No step of a write through
`endorsing` or of `config restore` moves or deletes either file; the only step that takes a name is the rename that puts the new content there. A load that finds
no `config.json` starts with defaults and no Bots, and one that finds no endorsed copy takes an edit
nobody approved. So an endorsed copy that cannot be read is made readable where it is
(`replacing_config`): its mode goes back to 0600 when it is this account's own regular file, no link,
judged and changed through one open handle on Linux. Anything else there refuses the restore, and so
does a folder, a pipe, a link that leads to one, or a link to a file that is not there at `config.json`.
`test_no_restore_leaves_a_name_empty` and `test_no_other_write_leaves_a_name_empty` watch every rename,
unlink and link. A snapshot restore and a **Replace** import do not go through `endorsing`, and keep the
same rule for `config.json` and `config.local.json` (`settings_swap.py`): under the config lock they stage
the new file, copy the old one to their own backup folder (on Windows with its access list and read-only mark), sync both
folders, then rename the new one over it. A failed restore renames the old one back over it and keeps what
it replaces as `<name>.replaced` in the backup folder, because that can hold a save made since. A file that
only fills a free name never replaces one that appears meanwhile. A save that waited for the lock looks
again at which file a symlinked `config.json` leads to (`_locked_target`), since a restore puts a file in
the place of the link. An old file that other accounts may use, or that cannot be copied (unreadable, two names, a full disk), gets a second
name in the backup folder instead, so nobody's access to it changes. A shared one is never copied. On macOS the backup folder's own access list is
cleared before a copy, which would take grants from it. One that can have
neither is kept, and the restore is refused and says
to move it away (`import_path_refused` in the dashboard). A file that another program writes while the old
one is copied is kept, and the restore is refused; one that ignores the config lock and writes after that
check, before the rename, is overwritten, as in every save. A process
killed at any step leaves the old file or the new one, whole
(`test_snapshot_replace_config_never_absent.py`). The one exception is a Windows junction or folder link at
the name: it leads to a folder, so no settings were read through it, and it is moved aside first.

The history folder must be this account's own (`_own_folder`): a real folder, no link or junction, and
on POSIX with this account as its owner; its mode then goes back to 0700. Windows gives no owner id to
ask for, so there a real folder is enough: it takes the owner-only access list of the data home. Only
this folder is judged, never the ones above it. One that is not the owner's counts as a folder that
takes nothing.

`kirocrew config restore` (`cli_config_restore.py`) lists the versions with their time, Bots and
memory stores, and puts one back through `update_config_locked`. It is the way back when other
writers refuse, so it works on a full disk, over a file that is `{}`, cannot be read or does not parse
(one nested too deep to parse included; set aside first; `replacing_config` holds the config lock from the first check to the end), and over an outside edit held for review, which
it keeps and names. A copy whose content does not match its digest is counted as damaged and is neither
listed, restored nor offered as an undo. A save by another process can rename the version it
replaces after the list was read; `config_history.read` then looks for it once under its new name. One that a
save removed after the list was read (`config_history.gone`) is not counted as damaged. A version whose settings are
in effect already is not written again, unless the next load would carry the default Bot's template into
`agent.default_agent` after one of the two and not after the other (`config_put_back.same_template`; for a file
whose `default_agent` names no row, the default Bot is the one the load picks, `migration.resolved_default_row`), or would
give a retired default in the settings in effect its new value and not in that version
(`config_put_back.in_effect_as`). A restore keeps such a value when only the version's older stamp would
retire it: it is acknowledged with the write, as an explicit save does (`ack_explicit_write`). That
acknowledges no false `agent.kas_api_key_sign_in`, a `stamp_bounded` value, so a restore does not keep one. The
digest leaves `meta` out, so a file from before 0.10 and a later one can share an id. When they do and those settings are
in effect, the id names the newest file that would change that, and the list marks as in effect only a file that would not. It prints
the command that undoes it when the replaced version was kept, and the one that uses a held edit when that
is a kept version. When the config writer would refuse that version for what it holds, such as a provider key
in plain text (`loader_document.content_refusal` asks the writer's own rules), it prints no command, but the
version's id, the folder its file is in (the name ends with `<id>.json`: retention can delete one copy and a
save renames the newest), the writer's reason, and to set the settings back by hand with `config edit`, never
copying a refused value. When the two share an id and the next load would carry another template after the
one than after the other, the undo is `config set agent.default_agent` with the template the replaced file
carried, as the load would store it, or `kirocrew` when it carried none; it needs no kept file. A name that
`config set` would read as something other than text, such as a number, is printed as a JSON string, and on Windows, where no
quoting of one works in both shells, as the advice to set it, given as that string, with `config edit`. With no room even for the new file it changes nothing and says how much to
free. It says that a version also brings back the keys and tokens it was saved with. The version's own
`meta` stays, because the one-shot migrations read it. Only settings go back,
never chats, memories or Bot folders. `config.local.json` and the other protected files have no
history. The write itself is `config_put_back.put_back`, which the dashboard card below also uses.

**Bots that something else took out.** `config/bots_missing.py` keeps the Bots the gateway last knew.
The watcher shows it each version it loads (`loaded`), and each save of the gateway's own process shows
it the version the save replaces (`own_save`). Bots missing there were taken by an editor, a script or
another process. Half of them or more, one of one included, is a loss. What the gateway's own save
removes is never one, however many, so an owner who deletes Bots in the dashboard hears nothing; a
**Replace** import is the owner's too (`owner_replaces`). So is `kirocrew restore --mode replace`, which runs
while the gateway is down: a replace that installs `config.json` keeps it as the newest version and ends an
open loss (`owner_restored`), so the next start compares with the restored settings. A Bot is the same when its row, its `member_id`
or else its name is there, so a rename is no loss, and one Bot stands for one other only, two rows with
one `member_id` included. A load that ran beside
a save says nothing, because it may hold the version from before it. At a start the version that was
newest in the history before the gateway's first save is compared with the file (`started`), so a write
made while the gateway was down counts, unless another Kiro Crew process saved over it before the start.
When the file does not parse then, the first load that does is compared, unless the owner was told of that
version or kept it. No version is kept of "no file", so after a deletion the owner was told of or kept, a
newest version from before it (the mark names it) is not compared with at the next start. What the owner
kept counts at a start only while that named version is still the newest; once another version is saved, the
same file is a loss of what that one held. A second loss before the owner answers keeps the way back to the version from before the first.
A loss holds times, counts and version ids, never a name or a setting. It ends when the owner answers, or
when more than half of its Bots are back in a version this process saw, never in a kept one alone. It
opens, and an undo opens it again, only once it is written down; until then each heartbeat tries. The same holds for the end of
one: a card whose record cannot be removed stays until it can. While it is
open it notes each version that takes effect, so a start on that version finds nothing new. The open loss, or the version the owner chose to keep, outlasts
a restart in the `open-loss` mark in `config-history`, which every sandbox hides. It is never read from
the notification log, because an agent can write there.
`notifications/config_loss_notes.py` tells the owner, in the heartbeat's 30-second config sync, on
`system.approval`. Three notes exist: Bots are missing (with a link to the card,
[security](security.md)); a save that would remove every Bot or every named memory store was refused
(once per run, no button, because nothing was lost); and the sandbox is off on a host that can run one
(once each time it goes off, restarts included; not with `agent.sandbox_allow_no_isolation`). The refused
save can be another process's, so `config/owner_marks.py` leaves a one-word file for it in
`config-history`, and another one there remembers that the sandbox note was sent. A mark never fails a save.
Each settings note, those of a held edit and of a copy that could not be kept included, holds the
record a restart knows it by from its first log row on. Only when that row cannot be written is the whole log
written, at once and at each later sync until it lands (`notifications/settings_notes.py`). The refused-save mark goes, and the sandbox mark is
left, only once the note is in the log, so a restart before that rings again. While the sandbox is off, only its
newest note stays open. An ended one is saved as read and resolved in
one row (`ack_notification(ts, fields=...)`) and stays open until that write lands.

**Sandbox-loosening content provenance.** `config/loosening_provenance.py` stores the exact
bytes of every gateway write of `config.json` / `config.local.json` (at
`write_config_atomically`) -- and of `denied_commands.json` and `computer_use.json` at their own
savers -- as the ENDORSED COPY under the sealed `config-provenance` directory. The writer
endorses its OWN payload before the rename publishes it (`endorsing`), never a re-read of the
destination; the leaf is matched by resolved identity (`leaf_for`), so a symlinked
`config.json` resolved by `update_config_locked` / `KiroCrewConfig.save` is still endorsed under
its logical name. `read_config_document` parses `reconcile(leaf, disk_bytes)`, and so does
`read_config_for_update`, the read half of every read-modify-write: where the namespace sandbox
seals these files, both serve the endorsed copy whenever the on-disk bytes differ, PER FILE and
before the merge, so an unrelated save cannot re-endorse a tampered file. They compare their
normalized read (one leading byte-order mark dropped, universal newlines), and a copy equal to the
file once normalized the same way is the same file, so a restored file saved with a byte-order mark
or CRLF is not an outside edit. A read beside a save can pair the old file with the new copy; the
warning "is not the gateway's own write" is then not logged, because the note of the save names those
bytes or a second read agrees (`_own_save_underway`), and the bytes served are the endorsed ones either
way. Under enforcement the
store fails closed: a failed copy write keeps the previous copy and aborts the save before
publishing, a failed publish restores the prior copy (when that restore fails too, the process
keeps answering the prior copy while the file still holds the unpublished bytes, so the next
save is not refused as an outside edit), and an existing but unreadable copy
raises rather than serving disk bytes. It is whole-file, so every key is covered with no key
list to maintain. It runs only where
the per-file bind can detach (`enforcement_active`: a Linux host that can build the namespace
sandbox, decided by host facts so it never reads the file it protects; always on inside a
sandbox; on Linux the gateway probes userns once at start in a worker thread (`prime_host_verdict`) and
the check is on until that answer exists, never probing on the event loop or per read; a process
that is not the gateway probes once off-loop so it agrees); off Linux, and on a Linux host
without user namespaces (a container), the on-disk file is served as written. Every read of a protected file refuses anything but a regular file (a FIFO or
device reads as removed). It is
separate from the sibling `write_provenance.py`: that one pins the INODE
identity for the Linux launcher, this one keeps the CONTENT the loaders parse. The copy is
always a writer's published bytes, with one exception: the gateway's start endorses each
protected file that has no copy yet (`adopt_unendorsed`), once, after the previous run's
sessions are swept and before any session of the run, publishing the copy only while none
exists (a hard link, so a save that endorses the file meanwhile keeps its own copy): only a
regular file holding a JSON object stored as Kiro Crew writes one (no byte-order mark or carriage return). Any other file with no copy is not pending and is served as
written until the gateway's first save of it endorses it or a later start adopts it (the known
limit for such a file is in
[security](../modules/security.md)). The second exception: a `config.json` that differs from its copy is adopted as the new copy
when an older Kiro Crew release wrote it (`adopt_known_writer`, on a load, a save's pending
check or the pending scan, never inside a sandbox, and never while another writer holds the
config lock, which it tries without waiting; one WARNING naming the reason and a
`security.config_pending.adopt_known_writer` security event): its `meta.lastTouchedVersion`
names a release (`major.minor.patch`) OLDER than the running build (a release from before the
endorsed copy saves the file without updating it: an upgrade, a downgrade, or the older build
running beside this one), and every change is on a short allow list (`_OLDER_WRITER_KEYS`:
`meta`, `telemetry.enabled` and `telemetry.beacon_enabled` turned off only, the dashboard privacy and
telemetry acknowledgments (`dashboard.privacy_acked` and the ack versions), and dashboard
look-and-feel keys such as `dashboard.theme_mode` and `dashboard.language`); any other change,
a key added later included, stays pending. The third exception:
a save of any protected file notes the digest of the copy it replaces in
`config-provenance/inflight/<file>.sha256`
before it endorses and removes the note once it is done, so a gateway stopped in between (a
crash, a kill, a restart or an update mid-save) leaves the version endorsed before plus that
note; the next start (`adopt_interrupted_save`, before `cli_server._gateway` checks for or loads the config, and again last in `adopt_unendorsed`) endorses the file again
when its bytes match the note, and drops the note once decided. A save that found no copy (a
file's first save) notes the on-disk file or its absence instead, and the start then endorses the
matching bytes, or removes the copy that save made when the file is missing or not one
`adopt_unendorsed` takes. All of it runs under that file's
writers' lock (`<file>.lock`, which every writer of the four holds; beside a link's target, except
`computer_use.json`, whose save replaces the link) taken without waiting, so a save running beside the start keeps its own note,
and a file that cannot be read, or a recovery or a failed save's rollback that cannot be written, keeps it too. So no restart, update or crash
leaves every save refused. The fourth exception: a pod restart re-floors a pod's copy that its
`config.json` no longer matches (below). Any other content stays pending (the accepted
risk is in [security](../modules/security.md)). Any other file that differs from an existing copy is PENDING (`pending_changes`: leaf, on-disk signature,
a changed-key diff with credential-bearing values withheld): it keeps loading as the endorsed
copy until the owner applies or discards it in Settings > Security, or with `kirocrew config
pending` where the gateway runs without the dashboard
(`dashboard/handlers/config_pending.py`'s `resolve_pending`, which both call; apply re-endorses the on-disk document through
`update_config_locked` / the denied-command saver / `enable_state.save_state`, discard writes
the endorsed document back through the same writer; only these two pass
`resolving_pending=True`). Any OTHER save of a pending file is refused before anything is
endorsed or written (`refuse_save_if_pending`, inside `endorsing`, raising
`PendingEditBlocksSave`, a `ConfigWriteRefused` with code `file_pending_review` and the plain
sentence `PENDING_SAVE_REFUSED`): it would publish the endorsed copy plus its change over the
pending edit, which would then be lost. Saves of the other files are unaffected. The dashboard
save handlers answer that code (a handler with no catch of its own is answered `409` with it by
the chain's `spa_fallback` layer, and one whose broad `except` would catch it hands it there
after that arm's own rollback or audit) and the frontend shows its translation with a link to the
pending card (a screen drawn before the app, or a first-run chapter while first run is owed, names
its own way out instead, `OutsideAppExit`, because a new tab would draw that screen again over the
card); the CLI prints the sentence, which names `kirocrew config pending` for a gateway
without the dashboard, and exits 1 (`cli.main`'s `_exit_on_pending_save`, for every subcommand); the migration write-back each load retries is refused too and logged once per
pending version (`log_writeback_refused_once`); an app uninstall whose grant would need
that save is refused by its precondition (`trust_grant_removal_blocked`) before any destructive
step, as are a trust revoke and turning blanket app trust off (`_preflight_agent_config_mutable`). Restore (`record` / `endorse_installed`) is not an ordinary
save and is not refused. Apply is validated as that file's normal
save is: for `config.json` and `config.local.json` that is the publish floor every config
write lands through (`_refuse_unpublishable`, `_refuse_aws_project_profiles`), whose
"left as it found it" exemption compares against the prior document as the loader reads it
(`_prior_document`: the endorsed copy where the seal applies), so a refused value the pending
edit added answers `409 write_refused` with the floor's own message instead of publishing.
Those routes are owner-gated and CSRF-guarded and never reachable by an agent or MCP tool;
`kirocrew config pending` (`cli_config_pending.py`) lists the same diff, binds Apply and Discard to
the signature it printed, refuses both inside a Kiro Crew sandbox (`sandbox_launch_mark`; the
read-only bind on the endorsed copies refuses the write there anyway) and audits each to SEL; as
it runs no live follow-up, an Apply of `denied_commands.json` or a computer-use on/off flip prints
that a running gateway picks it up at restart, while a `config.json` Apply reaches the config
watcher like a `kirocrew config set`, so only a restart-marked key waits for the restart. A
heartbeat sync raises one bell note per pending version, on the unmutable `system.approval`
channel. Once that version is not pending, the note is saved as read and resolved in one row; until that
write lands it is tried at each sync, and until a restart the note answers for no version, so the same edit
going pending again rings. When a restart leaves two unresolved notes for one leaf and version, the older is
saved as read and resolved. A resolved note that is unread is marked read at the next sync, also while the
same edit is pending again. Every note body ends by naming `kirocrew config pending` in
a terminal on the machine that raised it, or that machine's own Settings > Security, since a hub's
relayed crew window refuses the config-pending routes (`config_pending._REVIEW_HINT`); the scan and the note writes together are bounded
so a stalled disk never holds the heartbeat. A leaf not yet announced counts only once two
scans in a row list it (`config_pending._settled`; a heartbeat sync and the snapshot an Apply
or Discard publishes are both scans): a save endorses its copy before the rename, so a scan
between the two lists a file the next scan does not. Every Kiro Crew writer of these four
files goes through the leaf's endorsing writer, so its own saves take effect at once and are never
pending: the CLI (`config set`, `--local`, `--file`, `config defaults`, setup, workspace and
telemetry commands), the dashboard savers (including the Weixin sign-in and settings save),
and restore and import (`endorse_installed`). `kirocrew config edit` endorses too: it stages a
copy of `config.json` as the loader reads it (`read_endorsed_config_text`, also its re-read under
the lock) in a private directory inside the sealed `config-provenance` directory, runs
`$EDITOR` on that copy, and publishes the result through `update_config_locked`; it refuses
before the editor starts while the file is pending, and refuses (keeping the edited copy) when
the file changed while the editor was open. Like git, it ignores Ctrl-C while it waits for the
editor (started first, so the editor keeps Ctrl-C), so cancelling an editor's shell command does
not discard a saved edit. `kirocrew pod`'s seed and restart rewrite of a
pod's `config.json` runs in the operator's process, so where the seal applies it endorses in the
POD's data home through the held pod-home descriptor (`endorsing_at` / `endorsed_copy_at`): it
floors and publishes the file on every run and endorses the same bytes, except that when the file
differs from the pod's endorsed copy it endorses that copy floored instead, so a plain restart is
never pending, a raw edit made in the pod home stays pending across a restart, and both the file (what
a pod gateway too old to read the copy loads) and the copy carry the floor. A reader outside the load decides that a protected file is absent only through
`read_endorsed_config_text` / `read_config_for_update` (no `is_file()` / `exists()` check
first), so a deleted file whose endorsed copy is in force reads as that copy everywhere. A
reader whose answer is written into an agent spec (the user's `agent.kiro_hooks` and
autoimported scripts in `build_agent_config` and `_refresh_dynamic_fields`, the operator's
OAuth client in `default_spec_commit`, and the operator's `agent.json` overrides in
`build_agent_config`) reads through `spec_build._load_crew_config`: a file that is there and
cannot be read (with no endorsed copy standing in), is not UTF-8, does not parse or is not a
JSON object raises `CrewConfigUnreadable` instead of reading as absent or empty, so the build
fails and the spec on disk is kept. The person is told which file and what to do
(`unusable_agent_settings.py`): `kirocrew setup` prints it (exit 1 when no
`kirocrew.json` exists to keep), `kirocrew doctor` lists it, and for `agent.json`
`notifications/agent_overrides_note.py` keeps one bell note, with no `key` so that no agent can
replace or dismiss it, from the heartbeat's config sync until the file is usable. The model a spec is written with
(`_background_agent_model`, `knowledge_agent_model`) is read through
`live.load_last_valid(live.snapshot())`, so a torn `config.json` keeps the saved
`agent.role_models.background` and `knowledge.extraction_model` pins rather than `auto`;
while a config file cannot be read or does not parse (`_config_settings_unknown`; a
`config.local.json` link whose target is gone is not unknown, since the watcher adopts that
load), the
heartbeat, lite, knowledge, guest and dashboard-manager specs, their `cc_model` sidecars and
the knowledge pool's model
keep what the spec already carries (`_model_kept_while_torn`), which covers a process that
started on such a file and has no earlier settings. A main spec that parses takes
only its model from `agent.json` on a refresh, and a torn `agent.json` leaves that model as it
is and does not hold the refresh; a FIFO or folder in its place,
or a link whose target is gone, raises rather than blocking or reading as absent. Each spec
built from `agent.json` then fails and is kept: a main spec rebuilt from defaults holds, and
`rebuild_agent_config` ends that cycle the way it ends one whose main spec cannot be
read (`_skip_unreadable_main_spec`); a derived spec is held for the maintenance retry. Either
way the sibling installs and the fork pass still run, and every spec Kiro Crew owns that an
installer could not rebuild is kept and re-filtered through the current ceiling in place
(`_refilter_kept_owned_specs`). While `config.json` cannot be read, a fork refresh also
records each fork failed. Every other raw reader of the file keeps its
default, and `test/test_crew_config_unreadable.py` lists each one with what it answers. The
pending diff and Apply compare values type-strictly (`strict_json_equal`: `true` is not `1`),
and an on-disk document nested past `MAX_DOCUMENT_NESTING` (or one the decoder cannot parse
for depth) is listed as `disk_valid: false` and cannot be applied; so is one holding a number
JSON cannot spell (`NaN`, `Infinity`, or a literal such as `1e400` that overflows), which the
browser could not parse, and Discard still resolves it. The diff lists at most 100 changed keys,
those touching a key whose change can loosen confinement (`_SECURITY_KEYS`, the keys the card's
`securityHints` words) first, so `truncated` never hides one; each listed path is cut to 200
characters, and no more rows than that are kept however many keys changed. When the list is
truncated, the card's Apply asks first and says not every change is listed. A publish that
fails after its endorse puts the previous copy back and drops the config cache, so a load
inside that window does not keep serving the attempted values. The Settings list is built
off the event loop. Why, and the threat it closes:
[security](../modules/security.md).

**The harness-choice record.** `agent.acp_backend` and `agent.member_acp_backend` absent or `""` mean no harness choice. `agent.acp_backend` then resolves to its default; `agent.member_acp_backend` follows the resolved `agent.acp_backend` instead (`crewmate_inherited_backend`, `agent_sdk/backends_members.py`): Kiro CLI reads as KAS, and a harness outside `ACP_BACKENDS_MEMBER_CAPABILITIES` ∩ `ACP_BACKENDS_MEMBER_DISPATCH` ∩ `ACP_BACKENDS_MATE_WORKER_KIT` (the Crew bot's workers run on the same backend, `mate_worker.worker_kit_backend_refusal`) gives KAS with a warning (`_note_member_fallback`, [harness-parity](harness-parity.md) H3) and a bell note (`crewmate_harness_notice`). Where a policy denies KAS, Crew bots land instead where a Bot pin to such a harness does (`crewmate_harness.bot_fallback_backend`), not wherever the gate's first selectable harness happens to be, and the warning, logged once per harness and landing, names it; when no selectable harness carries a Bot, the gate's own fallback stays and nothing is logged. A stored `agent.member_acp_backend` is the legacy setting and still wins over `agent.acp_backend`; `member_acp_backend_declared()` tells the two apart for the Settings readout (`crewmate_harness.inherited_harness_source`). A stored `"kiro"` (the removed Kiro CLI harness, [harness-parity](harness-parity.md) H1) reads as KAS in both fields (`backend_from_stored`, logged once per process), so the field and the dashboard response read `"kas"` while `config.json` keeps `"kiro"`; `acp_backend_stored_as_kiro()` (`config/loader_document.py`, overlay first) is the one reader of the stored choice, for the once-only bell note and the Agent Harness panel's save-KAS offer. The loader maps the stored vocabulary to runtime ids on the way in (`_read_backend_choice`), and `to_dict()` maps back (`_stored_agent_dict`), so `config get`, the dashboard response and every full-document writer see `"kiro"` for a Kiro CLI harness that runs as itself, never the runtime `""`. `to_dict()` carries the RESOLVED value; `save()` writes both keys back as `config.json` stores them (`_restore_stored_harness_fields`, read from disk like `unsandboxed_exec_declared`), so it never invents a choice and never replaces a policy-denied pick with the floor. An in-memory change to either key is therefore not persisted by `save()`; the delta writers (`config set`, the dashboard PATCH) are the write path. `acp_backend_declared()` reports a stored choice, overlay first.

**The extraction harness.** `knowledge.extraction_backend` (`KnowledgeConfig`, default `""`) is the Knowledge Library extraction pool's own harness choice, stored in `agent.acp_backend`'s vocabulary and loaded as written (stripped); only that pool reads it, from the raw document ([knowledge](knowledge.md) §3). Its PATCH allowlist is `agent.acp_backend`'s, and `GET /api/config/schema` supplies `""` plus the harnesses the pool can run a pick on now (`extraction_backend.choices`; in the gateway that includes `kas` wherever chats run, through the pool's own KAS process). It applies at the pool's next idle boundary, with no restart.

Two call cycles run through the owners, and each is broken by one function-local
import of the higher owner, the idiom this package already uses for the ACP
provider: the default-agent healer (`reset_dangling_default_agent`,
`_locked_workspace_dir`) loads the `KiroCrewConfig` that dispatches through the
snapshot it heals, and `KiroCrewConfig._load_resolved` runs the pipeline that
builds instances of the class. `test_loader_owners_contract.py` pins each of the
three imports and shows a patch made through the facade reaches it.

Three seams behave differently from the one-module loader:

- The mirror indexes no dunder, so a patch of `config.loader.__version__` reaches the
  facade alone. The meta stamp reads `loader_document`'s own binding.
- `typing.get_type_hints` raises on the seven owner functions that annotate
  `KiroCrewConfig` under `TYPE_CHECKING` (`resolve_crew_identity`, `resolve_agent_bindings`,
  `crew_autocompact_pct`, `_workspace_name_for_dir`, `publish_agent_alias_snapshot`,
  `publish_autocompact_pct`, `publish_config_timezone`): the cycle forbids a runtime import
  there.
- `importlib.reload(config.loader)` re-runs the facade only. Owner bodies run again only when
  the owners are purged and imported with it.

New section constants, including local speech's automatic-language default, are
read from `config.sections` directly; they do not expand that historical facade.

The loader reads `_sections.SessionEnvironmentsConfig` without expanding the
frozen compatibility reexports; schema-property tests resolve each annotation
with `typing.get_type_hints` on its defining class and traverse every child. Its
live applier is `GatewayOrchestrator.session_environments`.

New work goes to the owner of its responsibility, not to a facade: a field to
the module that owns its section's DTO, a new section's DTO to the `sections_*`,
`memory_sections.py`, `integration_sections.py` or `service_sections.py` owner of
its domain, a shared coercer to `config/fields.py`, a section's `_build_*` helper to
`config/section_builders.py`, a migration rule to `config/migration.py`, and
overlay, validation, schema, live-applier and path work to its owner in the
table above. Loader work goes to the `config/loader_*.py` owner of its row;
`config/loader.py` itself takes only facade glue, effective-model resolution and
`build_provider_factory`, and `sections.py` only re-exports what an owner defines.

A feature whose section spends tokens on the user's behalf defaults to off and
documents its knobs in its own spec — `session_summary` is the current example
(see [session-summary.md](session-summary.md)), following the shape
`SkillsConfig` established: every field carries `_meta` label/help for the config
surfaces, out-of-range values are clamped with a warning rather than raising, and
a malformed section degrades to defaults so a hand-edited file cannot prevent the
gateway from starting.

`dashboard.dynamic_dashboard_cards` follows the same cost rule: default false,
hot-applied through the live watcher, with a native control on Dynamic Dashboard
surfaces. It enables event-driven per-session HTML cards without enabling
`session_summary`. Runtime status and native decisions remain available when it
is off. Route and watcher registration do not import or construct the optional
producer. Both server entrypoints activate it in the deferred post-listen watcher
task when enabled, or on the first live enable; later toggles reuse that instance
and its charged budgets. Fixed call, byte, cache and iframe limits and the disable/cancellation
contract are documented in
[learn-cron-dashboard](learn-cron-dashboard.md#automatic-session-status-cards).

Dynamic capabilities has no key: every Bot can ask for its worker's
capabilities on a card. A config that still holds an old
`agents.<name>.dynamic_capabilities` or `dashboard.crewmate_dynamic_capabilities`
key loads unchanged; neither key is read. Owned by
[crew-mode](crew-mode.md#dynamic-capabilities).

`agents.<name>.worker_conducts` (default false) is the same shape: a per-Bot
bool the owner sets on the Bot's Profile card (**Workers can conduct**) or
through `PUT /api/agents/{name}` (a non-bool is refused
with `invalid_worker_conducts`; a non-bool in the file reads as false), shipped
on `GET /api/members`, and read from the Bot's record at each worker's session
start, never cached on the worker; a save that changes it reloads the Bot's
workers so each reads it again soon (an idle one at once, a busy one at its turn
end). On, each worker the Bot's own thread opens may conduct: it gets the
thread's session-control mount, the conductor's ledger grants and rules, and its
own `session_create` opens the Bot's worker. The switch sets no limit of its
own: the Bot's `agents.<name>.max_workers` applies as it does with the switch
off, so 0 sets no limit and a limit the owner set is used as is
([decision](../../decisions/2026-12-22-conducting-bot-no-fixed-worker-cap.md)). Owned by
[crew-mode](crew-mode.md#conductor-and-worker) ("A Bot's worker conducts only
when its owner says so") and
[rfc-bot-workers-conduct](../../request-for-change/rfc-bot-workers-conduct.md).

`agents.<name>.self_apply` (default `[]`) lists the `kirocrew-mate` requests
the Bot applies to itself without a card: only `goal` and `key_results`
(`SELF_APPLY_REQUESTS`, `config/sections_agent_fields.py`). The load keeps
each of those once, in that order, and leaves every other entry out with one
warning naming it; a non-list keeps nothing. The owner sets it in the config
file; no route, change card or `kirocrew-mate` request writes it, and the
general config view leaves it out. A config file the load could not read
grants nothing. The organisation row `capabilities.bot_self_apply` turns it off for
every Bot (default on; off in the LTS baseline). Owned by
`dashboard/handlers/member_self_apply.py`.

## Orchestration prompt contract

`config/prompt.md` guides direct work and delegation using a concrete-value
policy. Parent-plus-child parallelism depends on the spawn receipt's delivery
capability. Runtime checks and compatibility are
owned by [subagent.md](subagent.md), not inferred from prompt wording.

## Embedding rebuild request publication

`memory.embed_rebuild_generation` is an explicit-apply request identity, not a
model label or a completion counter. Model apply commits it with the validated
model settings before invalidating vectors. Managed vector publications hold the
same config sidecar lock while checking that request and committing their SQLite
write. They cannot publish an old result after a newly committed request, even
when the store has not yet been reconciled. Store-local signatures and handled
requests remain checked inside SQLite write admission. Conditional model rollback
preserves the request and unrelated edits, and refuses a competing model/request
change. An untouched upgrade retains the empty request default.

This field is install-local runtime obligation state even though it is published
atomically in the model-settings transaction in `config.json`. It is not a
portable preference or a completed-work flag. Back up and restore the model
settings, this request, and memory databases together. Copying a non-empty request
to a different installation intentionally invalidates stores that have not
acknowledged that request, including aligned ones; do not distribute it in a
fleet configuration template. Clearing/resetting it while keeping existing
memory databases loses the outstanding same-label rebuild obligation. The
ordinary model-space signature check remains, but cannot replace that lost
request. Such a reset is not a supported way to cancel or complete rebuilding:
after a reset or mismatched restore, explicitly apply the intended model again
(`Rebuild memory vectors` for an unchanged path) before relying on vector search.
That publishes a fresh obligation for open and later-opened stores. This design
accepts config/state coupling to retain one atomic publication point; it does
not claim to recover obligations that an operator deletes out of band.

Managed vector publication resolves a symlinked config through `_lock_target`,
exactly as the config writer does, before taking its sidecar lock. Within a
store operation the order is config sidecar, the store's process-local lock,
then SQLite write admission. A writer waiting for the config sidecar therefore
holds no database lock that could stall a concurrent reader. Both locks remain
held through vector validation, commit or rollback. Model apply releases its config mutation before
aligning stores; it never holds that sidecar while waiting for a store lock.
Native inference runs before those publication locks. Store close releases its
SQLite and lifetime handles without saving a vector index or acquiring config
admission again, including when rollback failure closes an uncertain connection.

## Data Home Location

Kiro Crew's data root nests **under kiro-cli's own `~/.kiro/` base** so all
Kiro-family apps share a single directory a user can secure. `config_dir()`
(in `kiro_crew/config/paths.py`, re-exported from `kiro_crew/config/loader.py`)
is the single accessor and resolves to:

1. `$KIROCREW_HOME` when set (expanded and resolved; refuses any filesystem or
   drive root, system directories such as `/usr`, `/System`, `/etc` and the
   macOS-resolved `/private/etc` with everything under them, and on Windows a
   system folder itself), else
2. `~/.kiro/crew` (the default).

The Windows system folders refused are `%SystemRoot%`, `%SystemRoot%\System32`,
`%ProgramData%`, `%ProgramFiles%` and `%ProgramFiles(x86)%`; a folder inside one
stays valid. `KIRO_HOME` and `KIROCREW_OS_HOME` refuse the same values, and the
desktop app's resolver applies the same Windows rule to `KIROCREW_HOME`, without
following links.

The override is resolved and validated once per distinct raw value
(`_override_home_pin`, keyed on the env string): a changed value is resolved
afresh, while a relative or `~` value stays anchored to the cwd and `HOME` of the
first call, and a repoint of the same string's symlink target is not seen until
the value changes or the process restarts.

**No migration — net-new users only.** All supported installs start directly in
`~/.kiro/crew`; there is no `~/.kirocrew` to relocate, so `config_dir()` simply
resolves and `mkdir`s the home above. There is no one-time `~/.kirocrew` → `~/.kiro/crew`
data-home migration (see `docs/system-specs/post-launch-removals.md`). A leftover top-level `~/.kirocrew`
from an old install is never read, migrated, or deleted; it is left in place —
still credential-gated by the `.kirocrew` security-path spelling — and `kirocrew
doctor` reports it, warning rather than advising deletion when it still holds a
virtual environment (`venv`/`.venv`/`venvs`), since that may be the running
interpreter. The same section warns, without failing, when the workspace root or
`KIROCREW_PROJECT_DIR` is the data home or one of its parents (`$HOME` is the
usual case): that puts the managed browser launcher inside the agent-writable
tree, where the launcher fence refuses it, so the one-click browser install
refuses up front (see the browser module).

**Repository-controlled uninstall contract.** Every uninstall path owned by this
repository preserves the Kiro Crew data home by default. `kirocrew service
uninstall` removes only its service definition; the Python/npm packages define
no uninstall lifecycle hook; and the desktop shell's generated NSIS uninstaller
removes only installed program state: its install directory, shortcuts,
channel-scoped updater cache, and any legacy “start with Windows” registry entry
(`deleteAppDataOnUninstall` stays false), without
resolving or removing the Kiro Crew home. App Kit uninstall also preserves the
app's `data/` subtree unless the dedicated `purge_data=true` API action (CLI
`--purge-data`, or an explicit dashboard choice) is supplied. The API checks
for the literal boolean `true`; absent, legacy, or malformed values fail closed
to preservation. A whole-home purge is never coupled to uninstall.

**Uninstaller consideration (external dependency).** Because the data home
lives under `~/.kiro/`, a hypothetical Kiro-family uninstaller that removes
`~/.kiro/` would also remove `~/.kiro/crew` and take Kiro Crew's data — config,
credentials, memory DB, session history, and the SEL audit chain — with it. This
is a persisted-data one-way door, and there is no `~/.kirocrew.archived`
fallback for ANY install (upgrader or fresh), so such a wipe is unrecoverable total data loss.

Any Kiro-family uninstaller spec **MUST** either explicitly exclude
`~/.kiro/crew` from a `~/.kiro/`-wide wipe, or prompt before deleting it.
Independently, a user who wants the data home entirely outside `~/.kiro/` can set
`KIROCREW_HOME` to relocate it.

**Technical hedge — recovery-pointer breadcrumb.** `config_dir()` writes a small,
non-secret `~/.kirocrew.breadcrumb` pointer file at the top-level home
(`RECOVERY_BREADCRUMB_NAME`), deliberately **outside** `~/.kiro/`, recording the
data-home path (see `_write_recovery_breadcrumb`). It is idempotent where the
platform can check safely (on POSIX the prior content is read via `O_NOFOLLOW`
and rewritten only when the recorded path changes; where that flag is missing —
Windows — the check is skipped and the file is atomically rewritten once per
process), best-effort (never blocks startup), and
written only on the default path (a `KIROCREW_HOME` override carries no `~/.kiro/`
wipe risk). It is **not a backup** — just a durable signpost that survives a
`~/.kiro/`-wide uninstaller wipe so a user or support script can find any
surviving data or understand what was removed. This narrows, but does not
eliminate, the one-way-door risk above; what remains is the accepted risk below.

> **Accepted risk (UNINSTALLER-EXCLUDE-CREW).** A Kiro-family uninstaller that
> removes `~/.kiro/` wholesale also removes `~/.kiro/crew`, and with no
> `~/.kirocrew.archived` fallback that is unrecoverable total data loss. The code
> cannot constrain another product's uninstaller, and Kiro Crew holds no written
> confirmation that a Kiro-family uninstaller excludes `~/.kiro/crew` or prompts
> first, so this is a documented accepted risk, not a release gate. The
> protections Kiro Crew owns:
>
> - every uninstall path this repository owns keeps the data home (the
>   repository-controlled uninstall contract above);
> - the `~/.kirocrew.breadcrumb` pointer above, written outside `~/.kiro/`;
> - `KIROCREW_HOME`, which puts the data home outside `~/.kiro/` (the crewmate
>   agent files in `~/.kiro/mates` do not move with it);
> - `snapshot_dir` set outside `~/.kiro/`, so a `kirocrew snapshot` written there
>   survives such a removal; the default, `<data home>/snapshots`, survives it
>   only when the data home itself is outside `~/.kiro/`.
>
> Reopen [issue #355](https://github.com/kirodotdev/KiroCrew/issues/355) if a
> Kiro-family uninstaller is found to remove `~/.kiro/` wholesale.

**Paths are resolved per call, never captured at import.** Because
`config_dir()` re-reads `$KIROCREW_HOME` on every call and resolution/maintenance
is deliberately lazy, the resolved value is only correct at the moment it is
needed. Modules therefore MUST NOT bind a path factory result to a module-level
constant:

```python
_SOME_DIR = config_dir() / "some"        # WRONG -- frozen at import
```

An import-time binding captures whatever home was active when the module was
first imported, which breaks two things at once: pod isolation (a pod exports
its own `KIROCREW_HOME`) and test isolation — `conftest.py`'s autouse `_isolate_kirocrew_home`
fixture runs *after* collection has already imported the module under test, so
it cannot reach a frozen constant, so a test run could write fixture rows into an
operator's real usage store.

The required shape keeps the module-level name as an explicit opt-in override
(`None` = resolve live), so existing `monkeypatch.setattr(mod, "_SOME_DIR", tmp)`
call sites keep working:

```python
_SOME_DIR: Path | None = None

def _some_dir() -> Path:
    return _SOME_DIR if _SOME_DIR is not None else config_dir() / "some"
```

Annotating the override as `Path | None` is load-bearing: any consumer that
still reads the constant directly becomes a **mypy error** rather than a silent
`None` at runtime. This is enforced repo-wide by
`test/test_lazy_data_home_paths.py`, which walks the AST of `src/kiro_crew` for
module-level assignments calling any factory declared in `config/paths.py` and
fails on every hit. The factory list is derived from `paths.py` itself, so a
newly added factory is covered without editing the test.

**`config_dir()` maintains; `data_home()` only resolves.** `config_dir()` is
*resolve + maintain*: besides resolving the home it `mkdir`s it and refreshes the
recovery breadcrumb (a stat + a read). That work belongs to process start —
`ensure_data_home()` is the startup hook — and the distinction did not matter
while callers froze the result in a module constant, because the maintenance
then ran exactly once, at import.

Resolving per call makes it load-bearing: a request handler would otherwise
refresh the breadcrumb **on the event loop** as a side effect of asking where a
directory is. So the accessors above call **`data_home()`**:

| branch | behaviour |
| --- | --- |
| a **valid** `KIROCREW_HOME` override | delegates to `config_dir()` every call, so an override set *after* import is honoured. That branch performs no breadcrumb refresh — only a cheap `mkdir`. |
| default home already resolved | returns the cached `_resolved_home` directly — no `mkdir`, no breadcrumb. |
| not yet resolved | delegates to `config_dir()`, so the **first** resolution in a process creates the home and refreshes the breadcrumb once. |

The first row tests `_valid_override_home()` — the **same predicate `config_dir()`
gates on**, not merely "is the env var set". An override naming a system
directory (`/`, `/usr`, …) is rejected there and resolution falls through to the
default home, so gating on the raw env var would send every call down the
maintenance path for anyone with a bad override. The two predicates must not
drift apart; a regression test pins both directions.

`data_home()` keeps no cache of its own — the override branch must stay live, and
the cached branch reads the same `_resolved_home` that `config_dir()` populates,
so there is one source of truth for the location.

Direct `config_dir()` callers keep the maintenance behaviour; a hot or async path
should call `data_home()` instead.

**A worker thread is handed its home, not left to read the variable.**
`run_with_data_home(home, target, *args)` is a thread's entry: until `target(*args)`
returns, `config_dir()`, `data_home()` and `peek_data_home()` answer *home* on that
thread without reading `KIROCREW_HOME`. Other threads are unaffected, the pin never
enters `config_dir()`'s process-wide memo, and `_valid_override_home()` (the "is an
override in force" predicate) does not see it. The dispatcher resolves the home while
its own override is in force (the metrics consent re-check, `metrics/provider.py`; the
node compile-cache prewarm, `acp/node_compile_cache.py`; the crew-log eager fold worker,
per home of each wake, `crew_log/eager.py`; its cold-cell prime, `crew_log/slot_prime.py`), so
a test that clears the variable before the worker reads (`patch.dict`'s exit, an
empty pin) cannot send that worker to the default home.

## Workspace Root

`workspace_root()` returns the base directory for all LLM working directories (kiro-cli cwd, task runner output, etc.):

Resolution order:
1. `KIROCREW_WORKSPACE` env var — no `kirocrew-workspace` subdirectory appended
2. Saved path in `~/.kiro/crew/workspace_dir` (written by `kirocrew setup`; re-running setup preserves the existing value as the prompt default)
3. Platform default:

| Platform | Path |
|----------|------|
| macOS | `/Volumes/workplace/kirocrew-workspace` (falls back to `~/workplace/kirocrew-workspace` if `/Volumes/workplace` doesn't exist) |
| Linux | `~/workplace/kirocrew-workspace` |
| Windows | `~/workplace/kirocrew-workspace` |

Values from (1) and (2) lose one surrounding quote pair and have `~` expanded; a non-absolute result is logged and replaced by (3).

With neither (1) nor (2), nobody chose a root, so a default (3) that cannot be
created (a `~/workplace` link to a volume that is gone, a file in the way, no
permission, a read-only filesystem: any `OSError`) does not stop the start: it is
replaced by `fallback_workspace_root()`, `<data home>-workspace` (for the default
data home `~/.kiro/crew-workspace`), with one warning that names the default, its
error, the folder used and the fix (run `kirocrew setup` or set
`KIROCREW_WORKSPACE`). The folder sits beside the data home, not inside it, because
the essential-context guard refuses paths under the data home as managed state; it
is one per data home, so `_home_runs_file()` needs no new base. The switch holds for
the rest of the process: a volume that mounts later does not move session folders,
the outbox or run directories, and `workspace_root(create=False)` returns the same
root, so the callers that match paths against it agree. A process that has not
switched answers `create=False` with the default and creates nothing. Nothing is
saved, so the next start uses the default again once it can be created; task runs
started on a fallback start are then listed only on starts that use the fallback, as
runs under a saved root are only on starts that use it. The switch also sets
`KIROCREW_WORKSPACE` to the fallback in the switching process, so every process it
starts afterwards (MCP backends, helpers) resolves the same root and writes to the
same outbox even when the volume mounts later; a process started some other way (a
CLI command in the person's own terminal) resolves the default. An in-app restart
(`reexec_python_module`, `reexec_launcher`) unsets that export before the exec, so
the successor resolves a saved root and the default again and runs the saved-root
boot wait, like any start; a value the person set is kept. A gateway that
`kirocrew restart` spawns (`_spawn_detached_gateway`) drops an inherited value that
names this data home's fallback (`env_without_workspace_fallback`), since a shell
the fallen-back gateway started carries it. Choosing the default
can fail too (the macOS probe of `/Volumes/workplace` raises when `/Volumes` cannot
be searched); that error falls back the same way. When the
fallback cannot be created either, `workspace_root()` raises an `OSError` of the
default's own type that names both. A root that was chosen keeps its error: an
override (1) never falls back, and a saved root (2) falls back only to (3), as below.

A saved root (2) that cannot be created or resolved (a component is a file, a
permission refusal, a volume that is not mounted yet) is replaced by (3), with a
warning that names the saved root, its error and the root used instead. When (3)
cannot be created either, there is no workspace to run in: `workspace_root()`
raises an `OSError` of the default's own type whose message names both roots and
both errors, and the gateway stops at boot. A `workspace_dir` file that exists but
cannot be read counts as no saved path, as one that is not UTF-8 does, with a
warning that names the file and the error. Each call resolves again: a call made
after the saved root's volume mounts returns the saved root. `workspace_root()`
itself never waits, and neither does any caller but one: the gateway's boot waits up
to 15 s (`workspace_boot_wait.SAVED_WORKSPACE_WAIT_SECS`) for a saved root that is not
there yet, because it fixes the task runner's folder from the root before the
dashboard binds. `wait_for_saved_workspace` is started at the top of
`GatewayOrchestrator.run()` and awaited just before `_init_task_runner`; it checks
`pending_saved_workspace_root()` off the event loop about once a second, one check at
a time, and logs one warning when it starts (the saved root, the bound, and the fix:
re-run `kirocrew setup` or set `KIROCREW_WORKSPACE`) and another, naming the saved
root, when the bound passes with it still not there. "Not there yet" means: no
`KIROCREW_WORKSPACE`, an absolute saved root that does not exist and cannot be
created, and nothing on its path is a plain file or a link to an existing
non-directory, so what blocks it is a dangling link (a volume not mounted yet) or an
ancestor that cannot be written (a root-owned mount parent). A file in the way, a
relative saved root, no saved root or an override is not waited for. After the wait,
whether the root appeared or the bound passed, `workspace_root()` resolves exactly as
above. A healthy boot pays one read of `workspace_dir` and one existence check; a
check that hangs on an unresponsive mount is not cut short, as the resolve after it
would hang the same way. `workspace_root(create=False)` only resolves the configured path,
so it returns the saved root even where creating it would fail.

Each session/task gets an isolated subdirectory under this root via `_session_work_dir(key)`:
- Chat sessions: `kirocrew-workspace/cli_chat`, `kirocrew-workspace/{thread_ts}`
- Background: `kirocrew-workspace/_bg`
- Cron: `kirocrew-workspace/cron_{job_id}`
- TaskRunner: the session key `taskrunner:main`. Both `TaskRunner` constructions
  (`cli_server.py` and the gateway boot) pass `_session_work_dir("taskrunner:main")`,
  and `_safe_dir_name` turns the colon into an underscore, so the folder on disk is
  kirocrew-workspace/taskrunner_main. It holds `runs.json` (`runs-<data_home_id>.json`
  for a `KIROCREW_HOME` override; see [taskrunner](taskrunner.md#runs-persistence))
  and one subdirectory per run:
  `<spec stem>` for a spec run, `plan_<task_id>` for a planned one. Setting
  `taskrunner.workspace_dir` makes the runs work in that folder, and the registry
  stays where it is; a run started
  with its own `workspace_dir` works there directly; see [taskrunner](taskrunner.md).
- One-run directories for a subagent, a stateless cron run and the other
  one-shot sessions (memory consolidation, task refine, default hook, workflow
  authoring, judge and Issue Radar calls), such as
  `kirocrew-workspace/subagent_<id>` and `kirocrew-workspace/cron_<job>_<run>`
  (`session_work_dir._DERIVED_SESSION_SHAPES`). These carry a provenance marker and
  are reclaimed when only residue is left, at shutdown and by the predecessor sweep;
  the contract is in [acp-client](acp-client.md).

`workspace_root()` creates the selected root on first call and realpath-normalizes
it before session subdirectories are derived; `workspace_root(create=False)`
resolves it without creating it (the doctor's census uses that). On Windows a root
it creates outside the user profile is made by `platform_compat.mkdir_with_user_entry`,
because a new folder there inherits its parent's grants (a secondary NTFS drive gives
`Authenticated Users: Modify`). On Python 3.12.4 and later that sets the root's own
protected list (SYSTEM, Administrators, its owner and, when a list naming this user can
be built, this user) in the create call, so no list is written by path afterwards; the
session folders and the outbox made in it inherit that list. On an earlier 3.12 it is
a plain mkdir, and the root inherits its parent's grants. A FAT or exFAT drive keeps
no access list, so a root there is open as before. `kirocrew setup` creates
the folder it saves the same way. The folders above the root, a root under the profile
and every POSIX root are created as before.

A root that already exists outside the profile on Windows gets the same list from the
gateway (`workspace_root_lock.start_workspace_root_lock`): once per gateway process, past
`KIROCREW_READY`, in a daemon thread nothing waits for. The root is the one the lookup
resolves (a link configured as the root is followed there). A `\\?\X:\` root is opened as
given, so a long path still opens, and is judged, recorded and logged as `X:\`. The profile
is told apart by folder identity, not by name: a folder whose name differs from it only in
case is not under it. The root is then opened once without
following a link (a link put in its place after that is left alone), and the owner and list
it reads and the list it writes all go through that handle
(`windows_acl.lock_directory_owner_only`). The open's final path must be the resolved root,
so a root reached through a link put above it after the lookup is left as it is, with a
warning. The first time, Windows rewrites the inherited
entries of every object already in the root that takes its parent's list and whose list this
account may change (about 0.24 ms each); an object it has not
reached yet keeps the access it had. A finished pass is recorded in the data home
(`run/workspace-root-lock/`, one record per root, keyed by its path as given with its case
kept, naming that path and the folder's volume serial and file index); the record is removed
before every write, so a pass a stop, a crash or a refused write cut runs again in full at
the next start, and a recorded root whose list
is unchanged costs one read. Left as they are, with one warning: a root another account owns
(an Administrators-owned root on a local volume counts as this user's), a root whose own list
grants another account explicitly, a root whose list denies an account some access or holds
an entry of a kind the check cannot read (a conditional grant; the new list would drop
either), a root this account may not change the list of (an
Administrators-owned root that gives it no Full control, under a gateway that is not
elevated), a recorded root whose list was
changed after its pass (`icacls <root> /reset /t` or a new grant stays), a root on a network
volume, a root with no access list (a FAT or exFAT drive), a drive root or Windows system
folder, a root that is not a plain directory when it is opened (a link put in its place after
the lookup, or a reparse point that is not a link, such as a cloud-files folder), and every
root when this account's SID cannot be read. Without its record (another data home, a lost record,
or a record that could not be written, which logs a warning) a reset root is locked again; a
grant on the root itself is kept either way. A folder deleted and made
again at a recorded path is a new folder, and is locked. A root whose list was set by hand
and grants no other account and denies no account is left as it is, silently. A file or
folder another account made in the root before the first pass stays theirs. A standalone
`kirocrew chat` or `kirocrew run` with no gateway does not lock a root, and a root saved
while the gateway runs is locked at its next start.

## Project Directory Resolution

`KIROCREW_PROJECT_DIR` env var controls where agent config and skills are loaded from:

1. Env var `KIROCREW_PROJECT_DIR` (if set and valid)
2. CWD walk-up — CLI walks up from CWD looking for `skills/` + `src/kiro_crew/`. Agent config ships in `src/kiro_crew/config/`; when a user creates `<project>/agents/defaults.json` or `<project>/agents/prompt.md`, `agent._shipped_defaults` / `_shipped_prompt` prefer those over the bundled copies
3. Saved path in `~/.kiro/crew/project_dir` (written by `kirocrew setup`)
4. Bundled fallback — `config/defaults.json` and `builtin_skills/` inside the package

The CLI (`cli.py:main()`) auto-detects and sets the env var at startup.

## Folder steering directories (`dashboard/chat_folders_paths.py`)

A chat folder record in `folders.json` may carry an optional `steering_dirs`
list of absolute (or `~`-prefixed) directories, alongside its existing
`project_dir`/`default_agent`/`color`/`tags`. Every chat in the folder's subtree
loads each directory's `**/*.md` files whose inclusion is `always` or absent as
steering (`manual`, `auto` and `fileMatch` files are skipped), in addition to global and project
steering. The key is omitted when empty (like `color`/`tags`), so "absent means
none" is the single on-disk representation and a PATCH with `[]` clears it.

- **Validation** (`dashboard/chat_folders_paths.py` `_validate_steering_dirs`) checks
  each entry: at most `MAX_FOLDER_STEERING_DIR_LEN` (4096) characters before and
  after canonicalization; a UNC path refused before resolution; refused outright
  on a platform without a pinned tree walk (`pinned_fs.supports_pinned_tree_walk`);
  canonicalized and screened by `hooks.validate_file_path` (a refusal is
  SEL-logged); refused when the memory-silo fence cannot be computed or the path
  crosses a memory silo; and proven to exist by a pinned, no-follow open rather
  than `isdir`. On top of that come a `MAX_FOLDER_STEERING_DIRS` (16) list cap and
  rejection of duplicates within one folder (compared by resolved path). The
  fence, platform and inclusion rules are specified in
  [providers](providers.md). Failures return
  `400` with code `steering_dirs_invalid`.
- **Principal gate** (`_refuse_principal_steering_dirs`) runs at both write
  sites BEFORE validation touches any path: only the person may declare a
  non-empty list. A `POST`/`PATCH` carrying one from an app or crew-member
  principal is refused `403` with code `steering_dirs_forbidden` and SEL-logged
  as denied, because folder permission is not host-file permission -- the
  gateway reads these files unsandboxed on the folder's behalf, and an app that
  could point its own folder at an arbitrary readable Markdown tree would have
  that read laundered into its own model session with no tool grant and no
  signal. Clearing to `[]` stays allowed for an app or member principal (it
  only removes reads). The person may still declare steering on a folder an app or member
  owns; delivery then routes it to that principal's chats as described below.
  A call on the internal credential every MCP tool call carries
  (`request["internal_auth"]`) is refused the same way, at both write sites.
- **Owner gate** (`require_owner_for_dashboard_caller`) runs next: "the
  person" is the owner or an admitted teammate. A dashboard session that is
  neither (a channel allowlist link) carries the person's empty principal, so
  the principal gate admits it; the owner gate refuses it `403` `owner_only`
  on a create with a non-empty list and on any update that sends
  `steering_dirs`, clearing included, since the folder is the owner's.
- **Agent surface** is a `folder.steering` change card
  (`change_card_catalog.py`): `propose_change(kind="folder.steering",
  params={folder, steering_dirs})` resolves each directory the way the route
  stores it (`_validate_steering_dirs`, refusing what the route would refuse),
  then shows the person the folder, its current list and the resolved new one,
  and the person's own browser applies it as
  `PATCH /api/chat/folders/{id}` `{"steering_dirs": [...]}` through the card
  hook, so the gates above are the only authority. Adding a directory is
  `widen`, only removing is `tighten`; Undo writes the previous list back while
  the folder still holds what the card stored. The card hook arms each Apply
  and Undo step with the list it replaces (a request attribute, never a body
  field), which the route compares under the store lock
  (`409 steering_dirs_changed` when another save landed first).
  `chat_folder_tree` renders each folder's declared list (`steering=[…]`).
  To empty the list the agent passes `{folder, clear: true}`: a client that
  drops empty containers delivers `steering_dirs: []` as a missing key. The
  catalog normalizes `clear` to `steering_dirs: []`, so everything after it
  reads one shape, and refuses it beside a non-empty list.
- **Resolution** (`_resolve_folder_steering_dirs`) is ACCUMULATIVE up the
  `parent_id` chain (root ancestor first, then descendants), unlike the
  nearest-wins `project_dir` resolver: an org-standards folder above a per-repo
  folder contributes both sets. The walk is cycle-guarded, re-validates each
  stored path (never trusting `folders.json`, which can list a directory since
  moved or made sensitive), and dedups by resolved realpath keeping the first
  occurrence.
- **Live resolution, no slot field.** The effective list is never cached on the
  chat slot: `_ChatSlot` carries no steering field, and neither slot create nor
  agent switch resolves one. The dashboard turn's prompt build (`_turn_build_prompt`,
  `dashboard/chat_turn/prompt_assembly.py`) resolves it live from the slot's current
  `folder_id` against the committed folder tree, on every fresh session and
  every post-compaction reinjection turn; a V2 member chat resolves it on every
  turn, because its essentials envelope is rebuilt each turn
  (`dashboard/chat_turn/turn_context.py` `_folder_steering_turn` is the gate). So
  editing a folder's `steering_dirs` reaches a template chat already filed in it at
  its next fresh session and a member chat on its next turn, with no cache to
  invalidate; a slot with no `folder_id` contributes nothing. A
  resolver error logs a warning naming the slot and the turn proceeds with no
  folder steering, and a directory that has since disappeared is skipped at read
  time rather than failing the turn. Delivery is performed once by the context
  builder (`kiro_crew.context.ContextBuilder`) reading through
  `kiro_crew.folder_steering` — the one layer every backend passes through, so
  no provider can silently drop it. See [providers](providers.md).

## Memory provider (`memory.provider`)

`memory.provider` is `{"mode", "id", "timeout_secs", "switched_at",
"stop_learning_ack"}` (`config/memory_sections.MemoryProviderConfig`, normalized by
`from_raw`: an unreadable value is the built-in default). `mode` is `builtin`
(default), `replace` or `augment`; `id` names `app:<app>/<provider>`; `timeout_secs`
(0.5 to 10, default 3) bounds the first message's wait for the provider's context.
`memory_stores.<name>.provider_mode` (`inherit` or `builtin`) keeps one store on Crew's
own memory. The section is live (no restart), and a change applies to new chats only:
each chat is frozen to the choice it started with, store pins included
(`ProviderSnapshot.builtin_stores`; memory-skills-hooks.md, "Memory
providers"). Its one writer is the owner's `PUT /api/memory/provider`, which writes
`switched_at` and keeps `id` across a switch back to `builtin`. The generic settings
editor shows `mode`, `id`, `switched_at` and `stop_learning_ack` read-only
(`config_all_settings.READONLY_REASONS`), so no switch skips that route's checks.
`config.json` is READONLY in the sandbox, so an agent cannot switch it.

Provider benchmarks add no config key. Their reader and judge use the existing
`background` role (`agent.role_models.background`, `"auto"` by default); a run may name
another model only when some role already uses it.

## Named Memory Stores (`memory_stores.py`)

The reserved `agents.default` assistant uses the existing Global Memory **V1**.
Explicit creation of a new Crew Member allocates one **V2** memory store.
Automatic discovery and existing V1 members retain their V1 bindings. Changing
`default_agent` picks the roster's default Bot (the badge, the undeletable
row) with its existing memory version and binding; it never converts member
memory to Global, and it does not change what a session that picked no Bot
reads: that session is a template session on Global Memory V1 (see
`resolve_agent_bindings` below). A materialized provider template which is not a Crew Member
continues to use V1.

### Separate files preserve V1

| Resolver | Global `default` | Member V2 store |
|---|---|---|
| `memory_store_dir_for` | `<home>/workspace/` | `<home>/memory_stores/<name>/` |
| `resolve_store_path` | `<home>/memory.db` | `<home>/memory_stores/<name>/memory.db` |
| `memory_index_path_for` | `<home>/memory_index.db` | `<home>/memory_stores/<name>/memory.db` |

V1 retains its markdown, history and separate index layout. Explicit V2 creation
adds only manual `memory/preferences.md` and `memory/projects.md` beside its
single SQLite database; learned history and search use that database. No path is
renamed and no V1 data is migrated, copied or algorithmically converted on member
creation. Member stores begin empty. Explicit selected-content inheritance and
its provenance are owned by [memory-skills-hooks](memory-skills-hooks.md).

### Member identity and creation

A V2 member has an immutable persisted `member_id`, independent of its editable
config/display label. `MemoryStoreConfig.owner_member_id` and the database's
`member_database` singleton record identify the same owner and store ID.
`memory_version: 2` selects V2; legacy declarations default to V1. `owner_member`
is descriptive display metadata, never execution authority. Templates and
projects cannot select a member's memory.

`bot_id` is a Bot's own id, `bot_` and a UUID v4 as 32 hex characters (#55167), read at each use
(no applier); any other form reads as unknown. It holds no slug, no
`member_id` and no person. `persist_member_config` writes a new one on every create, an
adopt included, so a Bot that adopts a kept store never shares the deleted Bot's, and keeps
the stored value on every update, so a rename or an edit written from a read made before it
keeps it. Two entries holding one `bot_id` (one copied by hand) own nothing until one is
changed. It is not Slack's or WeCom's bot id, nor the Crew API's `{bot_id}` path segment,
which is the Bot's name. A Bot made before `bot_id` gets one from
`channel_host/bot_id.py` at its first MCP event subscription,
only while its entry has none (or the empty one a whole-record save writes) and it owns no
subscription; a value this build did not write is never written over ([bot-subscription-parity](bot-subscription-parity.md)).

The template-picker roster withholds `member_id`; the full configuration view
applies the same credential and exfiltration redaction to this hand-editable
string as other member fields. Stored identity values remain unchanged.

`provision_member_memory(config, member)` allocates an exclusive random directory
and creates a new SQLite database through `create_member_database`, plus the
explicit manual preferences/projects documents. The member/config binding is
published only after initialization succeeds. It never adopts an existing
unidentified database, resets a store, or copies earlier V1/V2 data. An existing
V2 member must retain its ID and store. No manifest, retirement registry, private
payload copy, OS admission gate, or memory provisioning feature flag is involved.

`POST /api/agents` and `kirocrew agent create` allocate new stores automatically.
A supplied named store is rejected; the one exception is `POST /api/agents` naming
a kept store no member owns in `adopt_memory_store`, which binds the new member to
that store's recorded identity (owned by [memory-skills-hooks](memory-skills-hooks.md)).
`MemoryStoreConfig.former_owner` is display-only: the name a deleted member showed,
stamped by the delete and read at request time by the kept-store offer. They also allocate the member's own workspace
(`member_workspace.provision_member_workspace`: `member-<slug>` bound in `agents`,
`workspace-member-<slug>` under the data home declared in `workspaces`) unless a
workspace is named; `persist_member_config(create=True, new_workspace=…)`
publishes the entry and makes the owner-only directory inside the same locked
mutation as the record. Owner edits may echo the current store but
cannot silently rebind it. Legacy members keep their explicit Global or named V1
binding. Member updates and automatic discovery never initialize a V2 database;
only explicit creation of a new member may allocate one. Existing V1 memory
and transcripts remain unchanged.

`persist_member_config` publishes the member and store under `update_config_locked`,
rechecking duplicate creation, immutable member ID, expected binding, and exclusive
store ownership while preserving unrelated concurrent edits. When creation fails
or is cancelled after allocating a store, the creation paths call
`retire_unpublished_allocation`: it re-reads `config.json` under the same lock and
removes the fresh directory only when no member and no store entry references it,
then restores the in-memory binding so a retry allocates fresh. A publication that
landed is kept; pre-existing bindings and stores are never deleted or retired.
A create also purges the member name from the crew-teams record inside the same
locked mutation (`crew_teams.release_for_create`); a purge that cannot be made
(`TeamsUnavailable`) refuses the creation, 409 `teams_unavailable` on the dashboard
and exit 1 from the CLI.
Degraded or unreadable configuration refuses creation instead of guessing defaults.
Non-string `member_id` or `owner_member_id` values refuse allocation with
`UnknownMemoryStore` before forming the reserved-ID set, preserving the raw values,
existing databases and V1 bindings instead of replacing damaged identities.

A `memory_version: 2` record whose `owner_member_id` is empty is a member store
written before identities existed; the loader keeps it verbatim and every
resolver refuses it. `repair_legacy_member_stores()` runs in the `cli.main`
prologue after `boot_platform` for every CLI subcommand except `gateway`,
`doctor`, `slack-posts`, `security report` and the `mcp-*` servers, and for the gateway in its post-readiness
memory preparation worker (never on the boot path), so both
surfaces publish the missing `member_id` / `owner_member_id` pair before any
member is resolved. It writes through `update_config_locked`, skips a config
whose memory section degraded, and never raises. The same repair restores a
member store whose declaration an older build's save stripped back to V1
(`memory_version`, `owner_member_id`, `owner_member` and the member's `member_id`
gone) when its `memory.db` still records a `member_database` identity for that
store and exactly one identity-less member is bound to it. Criteria, refusals and the
database half are owned by
[memory-skills-hooks](memory-skills-hooks.md#pre-identity-member-stores-are-upgraded-at-start).

### Exact resolution and explicit failures

Admission resolves one frozen `ExecutionContext` containing member ID, store ID,
selection namespace, template, app attribution, and privacy mode. The snapshot is
part of the owning session/run/job record, captured before awaiting asynchronous
work. Background workers, continuations, schedules and reruns inherit it directly;
closing the originating chat or editing a display name does not retarget execution.
An explicit `target_member` selects an existing configured member under ordinary
execution permissions. There is no automatic provisioning or fallback to Global.

`resolve_declared_store` and `require_member_memory_store` reject malformed,
missing and contradictory declarations. `resolve_agent_bindings(...,
validate_memory_files=False)` captures configuration identity without opening
learned memory. Persona/project/manual context can therefore load while the
learned database is unavailable. Actual memory operations validate the captured
store's database identity with `open_member_database`; an absent, corrupt or wrong
member database is an explicit error and is never recreated at read time.

Store names use lowercase letters, digits and hyphens, 1–80 characters, with no
leading/trailing hyphen, path separators or Windows device basename. Managed paths
must remain under `memory_stores/` and may not redirect to another store.
`memory_store_version` reads the exact configured declaration; it does not infer
ownership from labels, paths or database contents. V1 opens refuse a database
bearing the explicit V2 identity table rather than treating it as Global memory.

Incognito and Temporary modes are inherited monotonically. New restricted sessions
keep their canonical record in memory and suppress Crew body/checkpoint writes.
Tightening an existing persisted execution updates only retention metadata so a
restart cannot broaden it. Ordinary transport authentication, app/owner permissions,
enterprise governance, host sandbox and credential protection remain independent
of memory routing. Same-host arbitrary-code confidentiality between member stores
is not a goal. See [memory-skills-hooks](memory-skills-hooks.md) and
[security](security.md) for the storage and ordinary host-security contracts.

## Workspace fall-through is logged

`workspace_dir_for(name)` also reads the LOADED config's `workspaces` table rather
than the raw bytes, so it and `resolve_agent_bindings` cannot answer the same
question two ways. An unmapped name falls back to `default_workspace` and then to
`WorkspaceConfig().dir`, and the fall-through is logged: two DISTINCT names both
resolving to `<home>/workspace` warns, because that is how a workspace split becomes
a shared tree nobody notices. An install that simply has no `workspaces` section is
the ordinary fresh state and logs at debug. It **never raises** —
`default_project_dir` and the workspace-identity block are built on it, so a raise
would break a fresh install and take both with it.

A legacy FLAT `{"name": "dir"}` workspaces entry is a schema type mismatch that
the validator keeps (`_is_flat_workspace_string`): `_migrate_workspaces` turns it
into `WorkspaceConfig(dir=...)` in the loaded table, and the `MIGRATE_WORKSPACES`
write-back persists it as `{"dir": ...}`. Both `resolve_agent_bindings` and
`workspace_dir_for` answer from that table.

## Superseded Defaults (reported; a named few adopt themselves once)

`config.json` is a full materialization of the schema -- every field is written to
disk, including fields the operator never set -- and each field is resolved as
`data.get(key, DEFAULT)`. A stored value therefore always beats the dataclass
default, so **changing a shipped default reaches only installs created after the
change**; a pre-existing install keeps whatever value was materialized last.
`tunnel.relay_enabled` relies on that on purpose: its default moved from `false`
to unset (`null`, where a personal sign-in, a team key or a workload identity
hosts, `remote_control/hosting.py`), and an install that stores `false` keeps it,
since a stored `false` cannot be told apart from a deliberate off. `config set`
writes only the keys it names, so an older install may store nothing there; on a
personal sign-in or a team key it hosts after the upgrade. It has no registry row.

`config/superseded_defaults.py` holds an append-only registry
(`SUPERSEDED_DEFAULTS`) of default changes existing installs should be told about,
each entry naming the dotted key, the old default, the new default, and the
release that changed it. `superseded_default_drift(base_data)` returns the entries
whose stored value equals the old default, comparing type as well as value so a
stored `0` is not read as `False`.

Every registered row is listed once, in the table under *Auto-adoption* below,
with its change and the reason it adopts or only reports (a key with two old
defaults has two rows). The rows that carry `auto_adopt` are the ones the table
marks `adopts` -- the chat-turn ceiling, the spawn memory floor, the KAS MCP
sign-in vault, the Windows unsandboxed-exec acknowledgement and the memory index
mode -- and every other row is report-only.
`test_the_spec_table_lists_every_registered_row` keeps that table equal to the
registry.

A row may also carry a `note`: one sentence that `doctor`,
`kirocrew config defaults` and the `--keep` confirmation append to it. It exists
when choosing between `--adopt` and `--keep` needs a fact the old and new values
do not carry. `skills.lazy_load`'s and `agent.session_control`'s say what `false`
means now (below).
`decisions.history_budget_chars` says adopting is bounded by the consented history
ceiling. The two tool-stall windows say they are coupled (see the table).

A row marked `meaning_moved` also puts its note on the one-line load-path
warning. That mark is for a stored value whose MEANING has moved since it was
the default, and two rows carry it. For `skills.lazy_load`, on 0.6.0 and earlier
`false` was the default full skills dump, and today it selects the shorter entry
naming only the eight hottest skills. A 0.6.0 install may hold a materialized
`false`, and an operator who chose `false` there chose the full dump. The row
stays report-only because `false` is also the supported switch to the short
entry. Its note says what `false` means now, on every surface, so keeping it is
never mistaken for keeping the 0.6.0 behaviour, and `--adopt` takes the index.

For `agent.session_control`, a stored `false` withdraws session control from
every ordinary agent, but a Bot's DM session and the Conductor in the owner's own
dashboard tab still drive the workers they created unless `agent.member_dispatch`
is also `false`. An operator who chose `false` to withdraw it from every agent
would otherwise `--keep` it without learning that. Its note names what still
dispatches and the switch that withdraws it
([decision](../../decisions/2026-11-06-a-stored-session-control-off-still-lets-the-owners-conductor-drive-its-own-workers.md)).

A row may also carry `applies`, a predicate that says where the old and new
defaults behave differently; elsewhere the row is not drift. `stt.language_code`
uses it: only the local recogniser auto-detects, and every other provider
resolves `"auto"` to `en-US`, so a stored `en-US` there already behaves like the
default and is not reported. The row's own value is still detected on the base
document alone, but the predicate reads the EFFECTIVE `stt.provider`, with
`config.local.json` merged over the base, because the recogniser that runs is the
effective one.

The subagent turn budget follows 1000 automatically when its key is absent,
including in an existing installation after an update. Every valid stored value
is retained, even 100: a materialized old default and an explicitly selected
100-turn cap are indistinguishable without historical per-key provenance.
The defaults report exposes the change and the existing adopt/keep commands;
it does not claim that ambiguous legacy files can be upgraded without risking
an operator's deliberate cap. The three-hour execution timeout remains separate.

### Auto-adoption, and the line it does not cross

Reporting is the right answer only while the two readings of a stored value are
indistinguishable AND holding the old value is survivable. On the chat-turn ceiling
neither holds: an install carrying `agent.chat_turn_timeout_secs: 7200` cuts a turn at
two hours, below the longest turn the shipped budgets produce, and its operator sees
the agent stop mid-work having never chosen 7200. (The sub-agent deadline adopted
the same way until its default became no deadline at all; a row whose adoption would
remove a limit outright is report-only.) Nor on the spawn
memory floor: a materialized `agent.spawn_min_memory_gb: 4.0` keeps 4 GB free after
every start, which a 16 GB laptop rarely has, so its subagents wait in the queue
and essentially never start. The existing mechanism's
only answer was a CLI command they have no reason to know exists.

So `SupersededDefault.auto_adopt` opts ONE entry into a one-shot rewrite. What keeps
the set small is **not** a judgment about how wide the value's range is. That
criterion was tried and is wrong: `instances.warm_set_cap` is numeric with a range,
and an operator running five crews who types 5 stores exactly the old default. The
line that holds is whether the old value is something an operator sets on purpose.
For four rows another suite pins it as a supported configuration, and the table
names that test; every other report-only row gives its plain reason:

| Key | Change | | Pinned by, or why |
|---|---|---|---|
| `agent.chat_turn_timeout_secs` | 7200 -> 14400, #8949 | adopts | -- |
| `agent.spawn_min_memory_gb` | 4.0 -> 2.0, #15890 | adopts | -- (the 4.0 inputs in the admission tests set a floor, they do not pin a stored 4.0 as supported; the opt-out is `0`, not the old default) |
| `agent.kas_persist_mcp_sign_in` | false -> true, #28630 | adopts | -- (false was the default until this change, so the only value an owner had reason to write was true; a false set back after the one-shot adoption is kept as the opt-out) |
| `agent.kas_api_key_sign_in` | false -> true, #56424 | adopts | -- (v0.14.0 to v0.17.0-rc.3 wrote false on every whole-config save, the first start included, so a stored false in a file a 0.17.0-rc.3 or older build last stamped is almost never the owner's choice; `applies` (`_written_before_key_controls`) keeps a false in a file a 0.18.0 build stamped, whose nightly Stop using key wrote it with no ack, or one with no stamp; a false `config set`, Settings, Stop using key or Remove key writes goes into a file stamped by this build, so it is kept with no ack (`stamp_bounded`; a 0.17 backport still acks it), and a false set after the one-shot adoption is kept as the opt-out; owner decision 2026-12-20) |
| `agent.sandbox_allow_unsandboxed_exec` | false -> true on Windows, #9758 | adopts | -- (Windows outside pods only, owner decision 2026-11-03: with KAS the default a stored false leaves no agent session able to start, whether written unasked by a pre-0.6.0 save or on purpose, and kiro-cli confines no KAS process on Windows; elsewhere false is still the default and the row does not apply. `kirocrew setup`, `config set` and Settings saves ack a false they write, and a false set after the one-shot is kept. A Windows load (outside pods) that finds the key absent or `true` has nothing stale to drop, so `windows_exec_adoption.close_when_nothing_stale` acks `false` once; a false written after that, a hand edit included, is never adopted. The drop first writes the setup grant's critical SEL event (`config/windows_exec_adoption.py`) and keeps the false when that write fails; the row's `note` is appended to the adoption log line and doctor's adopted line) |
| `mcp_gateway.enabled` | false -> true, 0.15.0 | reports | a stored false in a `config.json` a pre-0.15 build last wrote (by its `meta.lastTouchedVersion` stamp) may be the old default a full rewrite wrote out or the owner's own off from the Settings switch; the bytes are the same, so the owner's off is never turned back on. A file a 0.15+ build wrote is not reported |
| `session.autocompact_pct` | 90.0 -> 70.0, #4388 | reports | `test_a_persisted_ceiling_value_is_left_alone` |
| `dashboard.loop_stall_exit_after_secs` | 25 -> unset, #6651 | reports | `test_explicit_desktop_default_is_preserved_for_managed_service` |
| `stt.streaming` | false -> true, 0.5.0 | reports | `test_put_persists_streaming` |
| `mcp_gateway.forward_declared_env` | false -> true, #4566 | reports | `test_a_real_false_still_turns_it_off` |
| `stt.model` | "turbo" -> "base", 0.5.0 | reports | a picker value; adopting changes transcription accuracy |
| `instances.warm_set_cap` | 5 -> 0, #7248 | reports | 5 is an ordinary deliberate cap |
| `agent.subagent_timeout_secs` | 1800 -> 0, #8891 | reports | a stored 1800 adopted onto 10800 until the default became no deadline; adopting it now leaves the run with none, so an unacknowledged 1800 (possibly typed after the ledger was written) is reported. Installs already adopted keep their ledger record |
| `agent.subagent_timeout_secs` | 10800 -> 0, #54932 | reports | a stored 10800 may be a deadline the operator chose; adopting it removes the deadline, which only the operator decides |
| `agent.session_control` | false -> true, #8375 | reports | false is the supported withdrawal of peer-session tools from ordinary agents; crew members and the owner-tab Conductor keep a creator-fenced dispatch bypass unless `agent.member_dispatch` is also false; its `note` reaches the load line too (`meaning_moved`, above) |
| `skills.lazy_load` | false -> true, #12131 | reports | false is the supported switch to the short skill entry; its `note` reaches the load line too (`meaning_moved`, above) |
| `agent.subagent_spawn_stagger_secs` | 2.0 -> 0.25, #12203 | reports | the knob to raise when the host or provider is the bottleneck |
| `session.watchdog_rss_max_mb` | 1536 -> 4096, #16393 | reports | 1536 is an ordinary deliberate ceiling; holding it only recycles idle sessions, which keep their history |
| `stt.language_code` | "en-US" -> "auto", #9246 | reports | a locale picked on purpose; adopting changes what the recogniser listens for. Only where the effective provider, overlay included, is local (`applies`): elsewhere "auto" resolves to en-US |
| `decisions.history_budget_chars` | 0 -> 2000, #12928 | reports | 0 is a supported setting below the consented history ceiling; adopting raises it only up to that ceiling (carries a `note`) |
| `watchdog.stale_window_secs` | 300.0 -> 600.0, #8949 | reports | a tuning knob; holding it probes a live think sooner, which regenerates it |
| `watchdog.tool_stall_suspect_secs` | 3600.0 -> 5400.0, #8949 | reports | a tuning knob; holding it cancels a tool the oracle cannot attest after an hour, with no re-run, so that tool's work is lost. Coupled with the hard cap (`note`): the window is the smaller of the two, so both must be adopted to get 5400 |
| `watchdog.tool_stall_hard_cap_secs` | 3600.0 -> 7200.0, #8949 | reports | a tuning knob; holding it caps the same forbearance at an hour, with the same cost. Coupled with the suspect window (`note`): adopting either one alone leaves the window at an hour |
| `watchdog.model_silent_probe_secs` | 900.0 -> 1800.0, #8949 | reports | a tuning knob; holding it probes a long silent think sooner, which regenerates it |
| `agent.session_start_concurrency` | 2 -> "auto", #17055 | reports | the knob to lower when the host or provider is the bottleneck; holding 2 only serialises a burst of starts |
| `memory.embedding_idle_evict_secs` | 3600 -> "auto", #36969 | reports | an hour is a deliberate idle release; a stored number is always kept, so `"auto"` (600 s on a machine with 16 GiB or less, 3600 elsewhere) reaches a fresh install and an install that adopts it. Only on a small machine (`applies`): elsewhere `"auto"` is 3600 (carries a `note`) |
| `telemetry.retention_days` | 0 -> 30, #22397 | reports | 0 is the documented "no age limit"; adopting prunes metric shards older than 30 days, which cannot be undone (carries a `note`) |
| `telemetry.max_total_mb` | 0 -> 100, #22397 | reports | 0 is the documented "no size limit"; adopting prunes the oldest metric shards past 100 MB, which cannot be undone (carries a `note`) |
| `instances.enabled` | false -> true, #39300 | reports | false is the owner's way to keep this gateway from opening SSH or SSM tunnels to remote crews; adopting would open them without consent. Its `note` says what the setting does and how to turn it on |
| `browser.windows.idle_minutes` | 15 -> unset, #63328 | adopts | -- (only in a `config.json` whose stamp (`applies`) names 0.19.0 or a build before it; every whole-config save of those wrote the 15, and holding it closes a chat's browser window with an unsent form in it; every other number is the owner's and stays, and so does a 15 that `config set` or Settings writes, which acks it, or one set after the one-shot adoption) |
| `browser.windows.max_open` | 4 -> 12, #63591 | adopts | -- (the files and the writes of the row above: the same saves wrote the 4, and holding it tells the fifth chat that the browser is busy, now that no window closes by itself; every other number is the owner's and stays, and so does a 4 that `config set` writes from now on. Replaced once, with the restore command in the load-path warning: a 4 somebody chose before, the same bytes as the materialized default) |
| `memory.index.mode` | "off" -> "on", 0.16.0 | adopts | -- (only in a `config.json` whose `meta.lastTouchedVersion` stamp (`applies`) names a build before 0.16.0, its dev, rc, insider and nightly pre-releases included: those builds materialized the old default (main said 0.16.0 and still shipped `off`), and holding it makes every recall on a large store read the whole store. An `off` that a 0.16.0 release or later wrote, a hand-written one with no stamp, one that `config set`, a Settings save or `kirocrew config defaults --keep` acknowledged, and one set after the one-shot adoption are kept. `config defaults` holds every load it makes before it runs, so they adopt nothing and write nothing back, and `--keep` reaches the stored value. The gateway's stamp refresh keeps the old stamp while the adoption is due; a delta writer or a `save()` that lands between a deferred load and the adoption still restamps the file, and its `off` is then kept. The ledger is written before the config, so a failure after the ledger write (a disk error between the two writes) is not retried; `doctor` and `kirocrew config defaults` still list the drift and `--adopt` applies it. Replaced once, with the restore command in the load-path warning: a pre-0.16 owner's deliberate `off` (the same bytes as the materialized default); a hand edit to `off` on a file still stamped pre-0.16, made before the first load; and, on a pre-release built after this change, an `off` nobody acknowledged. The base `off` is removed even where `config.local.json` supplies `off`; the overlay still runs. A stable 0.16.0 promoted from a candidate's rc-stamped bytes (`release.yml` `promote_mode`) carries the same pre-release limit) |
| `memory.lesson_origin_gate` | "off" -> "enforce", #48470 | reports | `off` is the gate's documented rollback, so a stored `off` may be the owner's choice. No `applies` stamp test: `refresh_config_meta_stamp` restamps `config.json` on every gateway start and holds only for an auto-adopting row, so a stamp-gated report would end before anyone answered it. A stored `off` is reported until `--keep` acknowledges it or the value changes. Its `note` names the rollback and what `off` lets through |
| `memory.fact_origin_gate` | "off" -> "enforce", #53167 | reports | `off` is the gate's documented rollback, so a stored `off` may be the owner's choice. No `applies` stamp test, for the reason of `memory.lesson_origin_gate`. Its `note` says what `off` lets through |
| `memory.member_lesson_dedup` | "off" -> "enforce", #53167 | reports | `off` is the dedup's documented rollback, so a stored `off` may be the owner's choice. No `applies` stamp test, for the reason of `memory.lesson_origin_gate`. Its `note` says what `off` keeps |
| `memory.kind_routing` | "off" -> "enforce", #40085 | reports | `off` is the stage's documented rollback, so a stored `off` may be the owner's choice. No `applies` stamp test, for the reason of `memory.lesson_origin_gate`. Its `note` says what `off` keeps |
| `memory.lesson_fold` | "off" -> "enforce", #40085 | reports | `off` is the stage's documented rollback, so a stored `off` may be the owner's choice. No `applies` stamp test, for the reason of `memory.lesson_origin_gate`. Its `note` says what `off` keeps |
| `memory.rule_authority_order` | "off" -> "enforce", #40085 | reports | `off` is the stage's documented rollback, so a stored `off` may be the owner's choice. No `applies` stamp test, for the reason of `memory.lesson_origin_gate`. Its `note` says what `off` keeps |
| `memory.relevance_rule` | "off" -> "enforce", #43098 | reports | `off` is the stage's documented rollback, so a stored `off` may be the owner's choice. No `applies` stamp test, for the reason of `memory.lesson_origin_gate`. Its `note` says what `off` keeps |

A row whose old value is a supported configuration is not stale noise, whatever
its type. `test_only_unpinned_broken_budgets_adopt_themselves` pins both sets by
name -- the rows that adopt, and the rows that only report -- so a new row has to
be placed in one of them on purpose, and moving a row across edits that test in
the same change. `auto_adopt` defaults to False, so a new row is report-only until
someone states otherwise.

Two further properties make the rewrite safe on the rows that remain, without the
per-key provenance the config layer still lacks:

- **One-shot.** `auto_adoptable()` excludes any key already in the sidecar's
  `adopted` map, so a key is adopted at most once per install and a value the
  operator sets back afterwards is theirs forever. Without that record the loader
  would re-remove a restored value on every load -- the one behaviour worse than
  saying nothing.
- **Marker first, chosen for its worst case.** `record_adoptions` writes the ledger
  entry BEFORE the removal, inside the config write lock, and a failing record aborts
  the whole migration write. `config.json` and the sidecar are two files with no
  shared transaction, so exactly one of two windows exists and the ordering decides
  which one:

  | Ordering | Window | Consequence |
  |---|---|---|
  | marker first (this) | durable marker, failed removal | the operator KEEPS their value and the adoption is not retried. A **missed improvement**, recoverable with `kirocrew config defaults --adopt` and still named by the startup line. |
  | removal first | landed removal, lost marker | nothing suppresses a later adoption, so a value the operator deliberately RESTORES is deleted a second time. A **destroyed choice**, unrecoverable. |

  No retry, rollback, compensating write or two-phase pending/committed scheme removes
  the window -- each only moves it onto another write that can fail the same way, and
  a rollback that fails recreates the hazard it exists to prevent. So the marker goes
  first and the failure lands on the recoverable side.
  `test_a_failed_write_keeps_the_value_and_does_not_re_adopt_later` pins that path
  end to end, including that a later load does not take the value on a retry, and
  `test_the_unapplied_adoption_is_still_reported_so_it_is_recoverable` pins that the
  marker suppresses the retry but not the report.
- **An adoption that did not reach disk drops the validated-data cache.** Only a load
  that READS the base document can decide an adoption (`adoptable` is empty on a cache
  hit, by design), so a read-and-skip that left its document cached would have every
  later load serve the stale value and never retry. A contended lock and an exception
  caught by the best-effort handler both skip the write, so `persist_write_back` tracks
  `adoption_landed` separately from `persisted` (which starts True so the
  `connections_ui` marker still lands on a load that needed no migration) and
  invalidates in a `finally` both share. Both variables are bound before the `try`,
  or an early exception would turn a logged write-back failure into a `NameError`
  out of `load()`. The **degraded-sections branch is deliberately excluded**: its
  retry condition is "the operator fixes the file and restarts the gateway" (a
  degradation observation is sticky for the life of a process), not "the next
  load", so an invalidation there would only re-read and re-parse `config.json` on
  every load for as long as a malformed section coexists with a stored stale
  timeout. After the restart the fixed file's fingerprint misses the cache and the
  adoption retries on that first load
  (`test_a_degraded_load_keeps_its_document_cached_instead_of_re_reading_forever`).
- **An unreadable ledger adopts nothing.** `_read_ack_document_status` returns
  `(document, readable)`, and `auto_adoptable` returns `[]` when a sidecar exists but
  cannot be parsed: reading it as empty would re-arm the one-shot over a value the
  operator restored. The ACK half stays fail-soft, because a missed ack costs one
  report line rather than a deleted setting.

`record_adoptions` takes the sidecar lock **single-shot** (`wait_for_lock=False`),
because the config load path runs on the asyncio event-loop thread in places and a
blocking acquire there stalls the gateway for as long as another writer holds it. A
contended acquire raises `BlockingIOError`, which the migration treats as "defer to
the next load" -- the same deferral `_persist_config_migration` already takes on a
contended config lock. A CLI caller keeps the wait: no loop to stall, no later retry.

An acknowledgment answers the one stored value it was given for (`drift_is_acked`, type
included): a key can have a row per old default, so keeping an old 100 does not affirm a
1000 stored later, in the load line, the listing, `doctor` or a bare `--keep`/`--adopt`.
`--keep` still wins: an acknowledged value is not drift, so affirming a key before
it is adopted keeps it, which is the answer for an operator who did choose 1800.

Adoption is an **un-materialization**, not a write of the new number:
`drop_drifted_keys` removes the stored key, so the field resolves through
`data.get(key, DEFAULT)`. That holds only until the next FULL rewrite of
`config.json` -- any settings save re-materializes the current number, as
`drop_drifted_keys`' own docstring says -- so a later default move on the same key
still needs its own registry row and does not ride along.

It is applied in memory as well, because the gateway reads these budgets once at
startup -- a disk-only fix would leave the run that performed it still holding the
old value, which is exactly the "upgraded and nothing changed" complaint. Two guards
on that half: `_adopt_in_memory` reads the field's OWN dataclass default rather than
the row's `new_default` (on a key whose default moved twice, the matching row's
`new_default` is an intermediate value), and it replaces the value only when the
parsed field still EQUALS `old_default`, so a value the loader clamped or coerced
keeps the loader's correction. A key the `config.local.json` overlay supplies is
cleared on disk but left alone in memory: the overlay is the operator's live choice.

After the config write succeeds, the loader warns at the default log level for each
adopted key, naming the removed value and the `kirocrew config set` command that
restores it. A deferred or failed write emits no adoption notice. The warning
describes the stored value without claiming to know whether the operator chose it.

That warning is one line in one gateway log, so the same two facts are replayed on
demand: `kirocrew doctor`'s `Stored Defaults` section and a bare `kirocrew config
defaults` both render the sidecar's `adopted` map through `adoption_summary` -- one
`adopted:` line per key, naming the value removed from `config.json` and the exact
restore command -- and both render it BEFORE opening `config.json`, so a missing or
unreadable config does not hide what an earlier load removed from it. The line says
"removed from `config.json`", not "the default now applies", because
`config.local.json` may still carry the key; and it allows for the marker-first
window (an entry whose config write failed describes a value that is still stored
and still listed as drift). Both fields come from the sidecar, a file the agent
sandbox can write, so they are untrusted output: every character is rendered
terminal-safe (control characters escaped, never executed), and the pasteable
restore command is built only from `SUPERSEDED_DEFAULTS` literals after matching the
entry by key and exact value -- no quoting scheme is portable across every shell an
operator might paste into, so an entry the registry does not vouch for is shown,
escaped, with no command. An adopted key holds no stored value any more, so it is
neither drift nor an `--adopt`/`--keep` target; naming one there is refused like any
other non-drifted key.

**Downgrade residual.** A build older than the adoption ledger serializes the
sidecar as `{"acked": ...}` only. Running that build's `--keep` or `--adopt` after a
downgrade therefore rewrites the file WITHOUT the `adopted` map, which re-arms the
one-shot: on the next upgrade a value the operator restored to the old default is
adopted a second time. Current builds carry both maps through every write
(`_update_map`) and refuse to rewrite a sidecar they cannot parse, so the window
exists only across that specific downgrade-then-write sequence, and the second
adoption still announces itself at WARNING with the restore command.

`stt.provider` is deliberately absent from `SUPERSEDED_DEFAULTS` even though its
default moved to `local`: `_validated_stt_provider` coerces a retired value at
parse time, so the stored value never wins and there is no *default* for an
operator to adopt. It is instead a **coerced value**, tracked separately in
`COERCED_VALUES` — see below.

Both sides of an entry are **history**, so both are literals: a later change to
the same key APPENDS a new entry rather than editing an existing one, which keeps
the older row a true record of the change it describes. What must stay current is
the END of each key's chain --
`test_every_registered_key_ends_at_the_live_default` asserts the newest entry per
key names the default the loader actually applies, so moving a default without
appending a row fails rather than leaving the report telling operators to adopt a
value that no longer exists.

Two surfaces render it. Neither writes config; the load path's adoption above is
the only thing that does, and a key it adopts is excluded from the warning rather
than pointing the operator at a command for something already fixed:

- The load path emits **one** warning naming every drifted key plus the command to
  resolve it, evaluated on the **stored base document before the
  `config.local.json` merge** -- an overlay value is the operator's live choice and
  says nothing about what the base materialized, so a base drift is still reported
  when an overlay masks it, and an overlay-only value is not reported at all. One
  line rather than one per key: the registry is append-only, so a per-key line
  grows without bound on exactly the long-lived installs with the most real drift.
  The line is said by the gateway, not by every short-lived `kirocrew` command:
  there the once-per-process guard buys nothing because the process IS the
  invocation, so the record carries `migration.GATEWAY_LOG_ONLY` and
  `cli_logging._not_a_terminal_notice` keeps it off the terminal of every command
  but `gateway` unless `-v` is given. `doctor` and `config defaults` render the
  same drift per key on demand.
  The per-key text is still emitted at debug, so `-vv` keeps it in the log. The one
  per-key text the line does carry is the note of a `meaning_moved` row, because
  that stored value now selects a different behaviour from the one its operator
  chose, and the line is what someone who never opens `config defaults` reads
  before running `--keep`.
- `kirocrew doctor` prints a `Stored Defaults` section reading `config.json`
  directly. Drift is informational and does NOT become an issue; an unreadable or
  malformed config does.

### The `connections_ui` launch strip

0.6.x wrote `connections_ui: false` into every `config.json` it saved, when the key
was the gallery's opt-in gate; since 0.7.0 the same `false` is the opt-out. A load
that finds no `connections_ui_migrated.json` removes the base's `false` only when
the base's `meta.lastTouchedVersion` names 0.6.x or older
(`migration.connections_ui_strip_due`, the stamp re-checked inside the write lock), and
that load already serves `true` unless `config.local.json` sets the key. The marker
lands after the first clean write-back either way. Every other `false` is kept on
every load: one a 0.7+ build or `kirocrew config set` stamped, and a hand-written
one with no stamp, so a `false` set on a fresh home before its first load hides the
gallery. So is a 0.6.x `false` whose stamp an earlier 0.7+ build replaced before any
load of it wrote the marker: the stamp no longer names its writer. The gateway's
stamp refresh holds while the strip is due, as below.

### The legacy `skills.lazy_load` rewrite

0.6.x and earlier materialized `skills.lazy_load: false` into every `config.json`
they saved, and `false` was then the default full skills listing. Since 0.7.0
`false` selects the short skill entry and the default is `true`, so an upgraded
install silently runs the narrowest mode. This is NOT an `auto_adopt` row: on a
0.7+ install `false` is the supported switch to the short entry, so value equality
cannot tell noise from a choice. What can is WHEN the value was written, the same
boundary the `connections_ui` launch migration uses.

`migration.legacy_lazy_load_rewrite_due` decides on the BASE document, on a load
that read it (never on a cache hit). It returns the writer's stamp only when all of
these hold; every other case leaves the value exactly as stored:

- the base stores exactly the boolean `false` (an explicit `true`, `0` or a string
  is never touched);
- `meta.lastTouchedVersion` parses as `major.minor.patch` with at most a short
  suffix and names 0.6.x or older. An absent, non-object or unparsable `meta` is an
  unknown writer, not a provable one, and declines;
- `connections_ui_migrated.json` does not exist. It first shipped in
  0.7.0-insider.1 and every clean later load whose write-back completes writes it,
  so its absence proves no 0.7 build has completed such a load in this home;
- the adoption ledger is readable and does not name the key. This keeps the rewrite
  one-shot even if the marker is later deleted; an unreadable ledger declines.

**What stays unmigrated.** The registry's report-only `skills.lazy_load` row
(`meaning_moved`) reports a declined `false`; the loader skips that key in the
superseded-default line only in the load that removes it. The marker
predates the meaning change: 0.7.0-insider.1 to insider.5 wrote it while `false`
still meant the full listing, so an install that ran one of those keeps its
materialized `false`. That is the conservative side of the boundary: the proof
cannot tell those installs from a 0.7 operator who chose the short entry.

The stamp is the proof, so nothing may re-stamp the document before the rewrite
uses it. The load decides before it writes, and `refresh_config_meta_stamp` (the
gateway's post-bind refresh) holds its refresh while the rewrite or the
`connections_ui` launch strip is still due, so a degraded or contended first load
leaves the proof for the next clean one. A writer that runs
before any load and re-stamps -- `kirocrew config set --file`, which replaces the
whole document with the operator's own -- ends the cohort, which is correct for a
document the operator just supplied. So does any other real write by this build
during a degraded session (a settings save, `config set`): those writes are this
build's bytes, and holding the stamp across them would let the rewrite undo a value
set on this build, which the in-lock re-check exists to prevent.

The rewrite then rides `MIGRATE_SKILLS_LAZY_LOAD` through the same write-back as an
adoption: re-detected inside the config write lock (still an exact `false`, still
stamped 0.6.x or older; `kirocrew config set` and every settings save re-stamp, so
a value set since the load's read is never undone), recorded in the adoption
ledger as `{"skills.lazy_load": false}` BEFORE the key is removed, in the SAME
record as any superseded-default adoption of that pass (two records would let a
failed second one strand the first as adopted with nothing removed), the key
un-materialized rather than written as `true`, the in-memory value moved only once
the write is confirmed and only where `config.local.json` does not supply the key,
the validated-data cache dropped when the write did not land, and the
`connections_ui` marker deferred with it. One WARNING per rewrite names the key, the
writer's version, why, which value now applies (the default, or the overlay's when
`config.local.json` sets the key), and the `kirocrew config set skills.lazy_load
false` that chooses the short entry. The `skills.lazy_load` registry row has the
ledger entry's key and old value (`superseded_defaults.LEGACY_LAZY_LOAD_ADOPTION`),
so `adoption_summary` vouches for it and `doctor` and `kirocrew config defaults`
replay it with a restore command (a bool spelled as JSON); the marker-first
residual leaves a stored value that row still lists as drift. A load that declines
on an unreadable ledger or stamp still writes the marker, so that install keeps its
value for good; a degraded or deferred load writes neither and the next clean load
decides again.
`test_config_lazy_load_legacy_migration.py` pins the truth table.

## Acknowledging a superseded default

Value equality alone cannot falsify a report, so without an acknowledgment an
operator who deliberately chose a value equal to a superseded default is told about
it on every load forever, with no way to answer -- and that unanswerable line competed for
attention with the genuine drift on the same install.

`kirocrew config defaults` is the surface that resolves the ambiguity the load path
must not resolve for anyone:

- no flag lists each drifted key with its stored value, the current default, and
  the release that changed it, marking anything already affirmed;
- `--adopt [KEY...]` REMOVES the stored keys, so `data.get(key, DEFAULT)` resolves
  the current default from the next load and the next full rewrite materializes it.
  Rewriting is safe here where it is not on the load path because the operator
  asked by name, and only a key whose stored value IS the superseded default is
  ever removed. Detection runs again inside the write lock, so a value changed
  since it was listed is left alone. It prints each key it removed, and asks for
  a gateway restart only for the keys `requires_restart` marks, the schema's one
  statement of which fields a running gateway cannot adopt (see *`restart=True` is
  the single source of restart truth*). That makes a row whose consumer reads its
  key only at boot a row that must carry the mark:
  `dashboard.loop_stall_exit_after_secs` does, because the gateway sizes its
  loop-stall watchdog from it once at start;
- `--keep [KEY...]` records the stored values as intentional, which suppresses the
  load-path line for exactly those values. A kept row that carries a `note`
  prints it again in the confirmation.

An acknowledgment records `<dotted key> -> the acked VALUE`, not the key alone, so
it covers the choice rather than the key: change the value later and the report
returns. Acks live in `~/.kiro/crew/superseded_acked.json` (`{"acked": {...}}`),
**not** in `config.json` -- a `to_dict()` rewrite carries only schema fields, so
the same materialization behaviour this whole mechanism reports on would silently
drop an ack stored in the config document. Three properties of that file matter:

- **Reads cannot block indefinitely.** The read runs on the config-load path, which
  is an event-loop path, and the file sits at a path the agent can name -- where
  `open()` on a FIFO waits for a writer forever and would wedge the gateway rather
  than merely delay it. `_read_ack_document` therefore `lstat`s and refuses anything
  that is not a REGULAR file (links included) or is over `ACK_MAX_BYTES` (64 KiB),
  opens with `O_NONBLOCK | O_NOFOLLOW` where the platform has them so a leaf swapped
  after the `lstat` fails instead of waiting, re-checks the OPENED object with
  `fstat`, then finishes with one capped `os.read`.
- **Every refusal fails soft.** Missing, non-regular, oversized, unreadable,
  malformed, not an object, a non-string key: an ack suppresses one line and changes
  no runtime behaviour, so the worst consequence of ignoring a broken file is being
  told again. That soft read is also why the file carries no schema version -- any
  shape it cannot understand is already handled, so the field would have no reader.
- **Writes never RESOLVE the leaf.** The config writers deliberately FOLLOW a link,
  because symlinking `config.json` into a dotfiles repo is a supported setup; here
  that would let a link planted at this path redirect the write onto an arbitrary
  file. `_update_acked` refuses a link it can see AND writes through `atomic_write`,
  which renames a fresh temp file OVER the leaf -- so a link swapped in after the
  check is replaced rather than followed. The check reports the condition; the rename
  is what makes it unexploitable.
- **Every mutation is a locked read-modify-write.** `_update_acked` holds the ack
  file's own lock across read, merge and write, so two concurrent `--keep` calls
  cannot both read the same map and have the second replacement drop the first
  operator's acknowledgment.
- **`record_acks` re-reads the config under its lock**, rather than trusting the
  caller's snapshot, and re-checks that each key is still drifted. A value changed
  between the listing and the call would otherwise be acknowledged at its superseded
  snapshot, which then suppresses the report for a value the operator never affirmed.
  The ack write happens inside that same config lock hold; lock order is
  config-then-ack wherever they nest.

A settings save is itself an answer, exactly as `--keep` is. When a config PATCH
writes the old default of an `auto_adopt` row, `api_kirocrew_config_patch` calls
`ack_explicit_write` under the config write lock and BEFORE the write (the same
config-then-ack order). CLI `config set` does the same in its locked mutate
callbacks, for both the base config and `--local` overlay, and for `--file`.
Whole-section and file writes acknowledge each submitted dotted key, not unrelated
values already on disk; `config edit` acknowledges each value its edit changed
against the document it opened, in the same locked mutation. The next load
therefore does not un-materialize the choice
the operator just made. A refused ack raises `OSError` and aborts the write, rather
than persisting a value the next load would delete.
Only `auto_adopt` rows are acked this way; a report-only row loses nothing on
load and is left untouched. Nor is a `stamp_bounded` row (`applies` reads only
`meta.lastTouchedVersion`) whose `applies` is false for this build's stamp: every
`config.json` write that acks stamps this build, and the overlay is never
adopted, so the write keeps the value itself, and a ledger that cannot be read
does not stop it.

`--adopt` also drops the ack for a key it removed, since the acked value is no
longer stored and keeping it would silence a genuinely deliberate choice made
later. On an `auto_adopt` row, `--adopt` also records the key in the adoption
record before removing it, so a value written back by hand later is kept. When
`config.local.json` also carries an adopted key the report says the
overlay still overrides it, because the EFFECTIVE value did not change. Every
filesystem refusal on these paths surfaces as a controlled non-zero CLI error,
never a traceback.

`doctor` LISTS an acknowledged entry rather than hiding it: an ack answers the
unsolicited load-path line, while `doctor` answers "what does this install still
hold?", and hiding an affirmed value would make that answer wrong.

## Coerced values (removable, never affirmable)

`COERCED_VALUES` in the same module tracks a second, distinct kind: a stored value
the loader **replaces** at parse time rather than merely overriding. The difference
decides what an operator may do about it. A superseded default still wins, so it
may be a deliberate choice and must not be rewritten. A coerced value cannot win,
so there is nothing to preserve — which makes removing it unambiguously safe and
makes affirming it meaningless, and `--keep` refuses it by name rather than
promising a setting that never takes effect. When the operator named the key, that
refusal is printed on stderr (the exit code stays 0, so a script that passes keys
keeps working); a bare `--keep` still lists it on stdout. Left in place it is inert bytes that
cost a warning on every load, forever, because a load never writes.

One entry today: `stt.provider`. Its retired values (`whisper`, `mlx`, `parakeet`,
`faster`) degrade to `local`; any other unknown value degrades to `off`, so a
value nobody can account for never selects the in-process native recogniser
(kirodotdev/KiroCrew#13179). Because the two resolutions differ, `resolves_to` is
a callable of the stored value (delegating to `sections.stt_provider_resolution`,
the loader's own pure resolver) and the entry carries the section `default`. `--adopt` uses
both: it REWRITES a coerced key as what it resolves to, or deletes it only when
that resolution IS the default (an absent key resolves to the default). So a
retired name is adopted by removal and runs as `local` before and after, and an
unknown name is adopted as the literal `"off"` and runs as `off` before and after.
Adoption never moves the effective provider — deleting an unknown value would have
made the default `local` apply, handing the incident's user back the engine they
were escaping — and `coercion_summary` names the resolution instead of claiming
removal changes nothing. The `is_coerced` predicate rides on the ENTRY, not in the detector's loop,
so appending a retirement is genuinely sufficient — a detector switching on
`dotted_key` would leave an appended entry silently unreported, with no test red and
an operator stuck with a warning nothing can clear. That predicate delegates to
`sections.stt_provider_is_coerced()` rather than restating a provider list, so the
surface offering to remove a value cannot come to disagree with the loader about
which ones are dispatchable. The retirement notice in `_validated_stt_provider`
names the command, for the same reason the drift line does.

**Why nothing is corrected automatically.** At least one registered key also has a
documented escape hatch (`mcp_gateway.forward_declared_env`, whose stored `false`
is pinned as honoured by `test_a_real_false_still_turns_it_off`). On disk that
escape hatch and a stale materialized default are the same bytes, so a rewrite
cannot correct one without overriding the other. Telling them apart needs per-key
provenance -- a record of which keys the operator actually set -- which this layer
does not have.

## Config Overlay (config.local.json)

User overrides can be placed in `~/.kiro/crew/config.local.json`. This file is
deep-merged on top of `config.json` at load time and is never touched by
`kirocrew setup` or package upgrades. Because `save()` keeps an overlay-owned
leaf OUT of `config.json` -- unless `config.json` already stores that leaf, which
then keeps its own stored value, so dropping the overlay later still finds it --
such a value exists only here, so the overlay rides
the dashboard export and the snapshot `config` component next to `config.json`
(see [Settings import](#settings-import-dashboard-merge)).

A renamed key (`agent.dangerously_skip_permissions`, read also as
`dangerouslySkipPermissions` and `yolo`; `knowledge.auto_add_documents`, read
also as `auto_ingest_doc_links`) is matched under its current name on both sides
(`resolution._canonical_renamed_keys`), with the spelling and value conversion
its reader uses. The load does the same to the overlay before merging it
(`resolution._overlay_under_current_names`), so the overlay wins whichever
spelling either file uses, and `overlay_pins` counts an older spelling as setting
the current name. One exception: an older spelling never turns
`agent.dangerously_skip_permissions` on over what `config.json` holds, so it only
pins auto-approve off. When the overlay owns it and `config.json` stores it only
under an older spelling, `save()` keeps that older spelling and value
(`resolution._restore_stored_renamed_spellings`) instead of migrating it to the
current name: the current name would outrank the overlay's older spelling and
change what loads. The migration to the current name finishes on the first
save after the overlay stops setting the key.

`config.json` is the persistent settings file, not a generated one: no upgrade
or restart regenerates or resets it. The routine writers (dashboard PUTs, keyed
`kirocrew config set`, setup, boot migrations) are locked delta
read-modify-writes of the keys they own (`update_config_locked`), and the
whole-document `KiroCrewConfig.save()` refuses to publish a snapshot of a file
it could not read (see its API entry), and refuses to replace an existing
`config.json` from an instance that was not read from one (`_base_read`; which file is not
recorded, so a link pointed at another file since the load is not detected); it still
creates a missing one. No write through `write_config_atomically` may drop every Bot at once: it
compares the new `config.json` with the Bots and named stores of the prior document (`holdings`,
names only, taken from the caller's read under the lock before the change; a direct write reads the
file there, and one that cannot be read refuses the write) and refuses it when the file has two or more Bots and none is left (a Bot is matched by `member_id`, or by
name while its row has none; the built-in `default`, `kirocrew` and `mate` rows count only with one,
and only the rows the load keeps count, by the load's own rule in `path_component.py`),
or has a named memory store and none of those names is left (`config/bot_loss.py`). It
refuses before the endorsed copy or the file changes, and names a pending outside edit first,
since `config edit` refuses while one is held. `config set --file` runs the same check before it
records any acknowledged choice. Deleting the last Bot is one row,
and its store record stays, so it is written. The writes that may drop them all are
`kirocrew config edit` and the prune of uninstalled package Bots, which pass `allow_bot_loss=True`,
`kirocrew config restore`, and Apply or Discard of a pending change. A **Replace** import and a
snapshot restore install the file directly, so this check does not run on them. Two explicit, user-invoked paths replace
the document instead: `kirocrew config set --file` installs the given file
whole (under the same lock and the same Bot check, with `on_corrupt="reset"`, so it also overwrites a
file that does not parse; one the read cannot open at all, an `OSError`, refuses
instead and is left as it is; the reset keeps the unreadable bytes in `<file>.unreadable`,
owner-only because the file can hold inline credentials and replaced by each later
reset that lands. They are staged beside it and take that name only after the new
document is written, so a write the publish floor refuses leaves the earlier copy
alone and logs nothing; a landed reset logs a WARNING naming the file, the parse
error and the copy, and bytes that cannot be read or staged refuse with the
`ConfigReadError`, which the three CLI writers print as `Error: …` with nothing written —
`.bak` stays the migration's copy of a valid file), and the dashboard import's **Replace** installs the archive's
`config.json`. `--file --local` installs the given file as the overlay
(`config.local.json`), not the base, and is not meta-stamped; like a base
`--file` write it refuses a new or changed workspace `dir` that is not an existing
directory, judged against the base with the current overlay over it (an entry
the base alone already binds to that dir is saved with a warning); a positional
key/value given with `--file` is reported ignored, since `--file` replaces the
whole document. Its **Merge** never overwrites a settings document this install
has (see [Settings import](#settings-import-dashboard-merge)). The overlay is for a
value you want PINNED above whatever those writers later put in the base.

Resolution order:
1. Load `config.json` (the persistent settings file every writer updates)
2. Deep-merge `config.local.json` on top (user-owned, never touched by setup/migration)
3. Return merged result

A reader that parses the files itself rather than loading the config merges them in
the same order: the MCP broker's read limit (`mcp_gateway.read_buffer_limit_bytes`)
and spill threshold (`mcp_gateway.response_spill_threshold_bytes`), the
unattended-turn cap (`dashboard.max_background_turns`) and the xdist worker cap
(`resource_limits.xdist_auto_cap`) merge `config.local.json` over `config.json`,
so a value pinned in the overlay is the one they use.

### CLI Usage

```bash
# Pin a setting in config.local.json (wins over config.json):
kirocrew config set --local agent.log_level debug

# Save to config.json (the persistent settings file):
kirocrew config set agent.log_level debug
```

Both forms check the dotted key (`_refuse_unknown_key`): a key the
loaded config does not hold and the schema does not declare exits 1 with
`Unknown key` before anything is written. The keys code reads from the raw `config.json`
and no section declares (`_SECTION_KEYS_READ_FROM_THE_FILE`: `agent.kiro_hooks`,
`agent.kiro_hooks_autoimport`, `agent.kiro_hooks_dir`) exit 1 too, naming
`kirocrew config edit`, which also endorses the saved file where hand edits wait for review.
The check matters most for `--local`:
`config.local.json` outranks `config.json`, so a key nothing reads stored there
(`memory.enabled`) would look pinned while doing nothing. A key plain
`config set` refuses is refused on `--local` too, such as a field of a map member
not stored yet (`agents.<name>.model`). Both forms also accept a key `to_dict()`
writes from outside its section (`_SECTION_KEYS_EMITTED_ELSEWHERE`, e.g.
`slack.dm_activation`), stored or not, because the loader reads it there. Its
value is still checked, `null` included: against the registry row for the field's
dataclass spelling (`slack_dm_activation`, `observe_max_messages`), and for
`slack.dm_activation` against the activation modes. A write of one of those rows
(`slack_dm_activation`, `slack_channels`, `observe_max_messages`,
`observe_ttl_hours`) exits 1 on both forms and names the `slack.*` key to set,
because the loader never reads the top-level spelling; a write of a key under
`slack_channels` (`slack_channels.C1.activation`) exits 1 too and says nothing reads
it. The enum, beacon and tailnet gates also run before the local/base split, so
they apply to both. So does
the model pin check (`_model_pin_error`): the installer copies
`knowledge.extraction_model` into the knowledge agent's spec as written, and the
decision gate scrubs a `decisions.nudge_wake.llm_model` outside the bare-id grammar
from every judge decision, so a write of either, by its dotted key or inside an
object above it, is held to the Settings PATCH spec's type, length bound and pattern (a
`null` passes, as it does on a stored leaf). The
other model pins take any id here, because an id no catalog claims (a regional
Bedrock profile) reaches the wire unchanged. At `agent.model`, `agent.role_models.*` and
`agents.<name>.model` a value that is neither text nor `null` is refused, and the one
text refused is `auto:jev` (any case, surrounding
spaces ignored), the chat picker's Auto (decision model) entry
(`settings_value_error`, by its dotted key or inside an object above it): no backend
serves it as a model id, so a stored one leaves new chats unrouted.
The same write holds an integer or number key to the range of its Settings PATCH
rule (`_editable_config_spec`: the curated one, else the schema-derived one), and
`timezone` to the reader's check in `config_all_settings._TEXT_CHECKS`
(`cli_config_settings_checks.settings_value_error`, exit 1, nothing written; an
object value is checked leaf by leaf; a rule with a clamp function is unchanged),
because the loader answers such a value by clamping or replacing it, or by falling
back to UTC. `memory.history_max_days` and `memory.history_idle_hours` have no PATCH
rule (the Memory page writes them through its own route), so the same check holds them
to the lowest value the loader keeps: 0 days and `HISTORY_IDLE_HOURS_MIN` (0.5) hours.
A number above the page's ceiling stays writable, because the loader keeps it.
The other `_TEXT_CHECKS` keys and `--file` documents are not checked here.
The time zone check is `cron_service.schedule.timezone_setting_error`, which the
`_TEXT_CHECKS` entry asks too: it lives in the scheduler's module, so
`config set timezone` does not import `kiro_crew.dashboard.handlers`
(`test/test_cli_config_set_timezone_import.py` holds that in a fresh interpreter).

A list-typed key (`agent.apps_trusted`, `slack.allowed_users`, ...) takes a JSON array with
no control character in its items (`kirocrew config set agent.apps_trusted '["a","b"]'`);
anything else is refused with nothing written. Any other value that JSON reads (an object,
or a quoted string) is refused the same way when one of its strings holds a control
character, which only a JSON escape such as the `\t` of a typed `C:\temp` puts there.
Details: [cli](cli.md) (`config set`).

A `--local` dotted-leaf write keeps an overlay section's other keys; a whole-object
write replaces the section and prints a stderr hint naming the keys it dropped (same
`config set` row in [cli](cli.md)).

A base `config set` of a key `config.local.json` also sets still writes `config.json`
and exits 0, then prints a stderr warning per overlay key that decides a written leaf
(`_overlay_shadowing_keys` over `_written_leaf_paths`): a value at the leaf, or a
non-object value at an ancestor, which the deep merge puts in place of the whole
subtree. An empty object written where the overlay holds an object is not named: the
merge keeps the overlay's keys over it, and the write still clears every other key
there (`_written_leaves_overlay_decides`). An unmodelled key outside
`resolution.OVERLAY_READ_UNMODELLED_KEYS` is not named either when it sits at the top level
or directly inside a modelled section or a named record: no reader takes the overlay's value
for it, and where it has a reader, that reader takes `config.json` alone
(`resolution.overlay_keys_not_in_effect`). That rule runs the loader's capture on the model's
shape, each record the overlay names standing in by its map's record type, so it needs no
loaded config. The legacy `wechat` section (`resolution._LEGACY_SECTION_ALIASES`) is still
named when neither file holds `wecom`: the loader then reads it from the merged document. A key deeper inside a modelled
field's own object is not judged by that rule, and neither is whether the loader builds a
record: a modelled field of one it skips (an empty `apps` or `templates` name, an unsafe
`agents` row) is still named. The warning's keys and that
judgement come from one read of the overlay. Paths are segment tuples, so a mapping key with a literal dot (a model id)
stays one segment, and the warning names its parent, the deepest dotted key that can
address it. The overlay is read as the loader reads it (`read_endorsed_config_text`),
shared with the `config defaults --adopt` report through `_read_overlay`. The
warning points at `config get` and
`config set --local`. The overlay's value is not printed. For a shadowed `agent.bot_name` the "will load as" sanitizer warning is
left out, since the typed name does not load at all.

### Who owns an overlay key (`config/overlay_owners.py`)

`overlay_pins(*key_path)` (`loader_locations`) answers only whether the overlay sets
a key, and `overlay_entry(*key_path)` adds the value it holds there, read the same
best-effort way. Both read through the loader's Windows sharing-violation retry
(`atomic_write.retry_read_sharing_window`), so a file another process holds open for
a moment still answers; a hold that outlasts the retry still reads as "not set".
Neither can say who wrote the entry: a person's own `config set
--local` and an edition's boot-time seed go through the same writer. So
`overlay_owners.overlay_pin(*key_path)` also asks the owner a downstream edition
registered for that key (`register_overlay_owner`, an edition seam described in
[platform-context](platform-context.md#edition-seam-additions-v1-no-contract_version-bump))
and reports `overlay_source` `"user"` or `"policy"`, with the policy's label and
detail for the latter. The public core registers no owner, so every pin it reports
is the person's own. The `overnight_update` answers that carry these fields are in
[cli](cli.md).

The Settings save (`core_config_patch`), `PUT /api/computer-use/config`,
`PUT /api/decisions/provider` and `PUT /api/dashboard/config` ask `overlay_pins` for
each key they write and refuse one the overlay sets with
`409 {"code": "config_overlay_owned", "overlay_override": true}`, writing nothing,
since the overlay would keep its own value in force. The decision switch does not
refuse for `timeout_ms`, or for `model` on the `"none"` pick, since neither stops the
pick taking effect ([decisions](decisions.md)).

`PUT /api/teams/config` (`teams.enabled`, both threshold percentages,
`teams.session_folder`) and `PUT /api/whatsapp/config` (`whatsapp.enabled`,
`whatsapp.groups`, `whatsapp.session_folder`) give the same 409 when the overlay
sets the key and the body sends a value other than both the overlay's own and the
one the load gives (`dashboard/channel_overlay.py`): both panels send fields the
person did not change. An overlay the load cannot read sets nothing. Their
credential and access fields are not checked. A WhatsApp save makes or adopts the
sidebar folder the overlay's `whatsapp.session_folder` names, the one new
conversations file into, and renames to it a folder still under the base name; a
sidebar rename is kept.

### `config_local_path() -> Path`
Returns `~/.kiro/crew/config.local.json` (or `$KIROCREW_HOME/config.local.json`).

### `_deep_merge(base: dict, overlay: dict) -> dict`
Recursively merges overlay into base. Dict values merge recursively; all other
types in overlay replace base values.

## Browser UI preferences (ui-prefs.json)

`~/.kiro/crew/ui-prefs.json` is a backup of the dashboard settings that live in
the renderer's `localStorage`, not in `config.json`. It exists because
`localStorage` is keyed by ORIGIN and, in the desktop app, stored inside
Electron's `userData` directory, so a moved dashboard port, a relocated
`userData` directory, a switch between the stable and nightly builds, or a
browser storage eviction wipes every setting the user chose — and reads to the
user as "the upgrade lost my settings".

Owned by `kiro_crew/ui_prefs.py`, served by `GET`/`PUT /api/ui-prefs`, and
consumed by `website/src/lib/uiPrefs.ts`. Deliberately NOT a section of
`config.json`:

- `KiroCrewConfig.save()` re-emits the whole dataclass, so a key the running
  build does not model is dropped on the next save. A bag of client-owned UI
  keys is exactly the shape that loses that fight.
- `config.json` is operator-facing; renderer layout keys do not belong in it.

Contract:

- Values are opaque strings the server never parses. For most keys the value is
  exactly what `localStorage` holds (a UTF-8 string). ONE durable key —
  `mc-chat-config`, a JSON object of ~20 independent chat settings — is the
  exception: it is NOT stored whole. Each of its fields travels under its own
  wire key `mc-chat-config.<hex(field)>`, whose value is that one field's JSON
  fragment, so the server's existing per-KEY merge becomes a per-FIELD merge and
  a profile uploads only the fields it actually changed, and a second origin
  holding one stale field cannot overwrite fields it never touched. The field name is hex-encoded (`[0-9a-f]`,
  4 digits per code unit) for two reasons: a raw name could contain the `.`
  separator, and `showContextTokens` — a real field — contains `token`, which
  the credential denylist below would reject, 400-ing every flush. Hex provably
  contains no denied substring and no separator and reverses exactly. The server
  stays oblivious: it just holds more, smaller opaque keys. The file is
  `{"prefs": {...}}` and nothing else: it carries no `version` or `updated_at`,
  and the loader is tolerant of any shape it does not recognize, so a future reshape needs no version field to be safe.
- A second shape of exception is a key that exists only on the wire. The
  board-view folder collapse overrides live in `localStorage` one key per
  (column, folder) pair under `kc-board-folder-collapsed:`, which keeps two tabs
  from overwriting each other's entries. They are backed up as the single
  durable key `kc-board-folder-collapsed`, a JSON object the client projects
  from the per-key entries at every snapshot, with the pairs in sorted order so
  the same overrides always produce the same value. The projection is
  read-only. The key itself never reaches `localStorage`. The host copy is one
  value a flush replaces whole: a toggle on one origin uploads that origin's
  entire family, including pairs the toggle never touched. Where this contract
  lets the host win for it the restore writes the host value as the per-key
  family: every pair it lists becomes its own entry and every entry it does
  not list is removed. The host wins on a cold restore into a profile with no
  overrides, on the reconcile pass that first adds the key to a profile with
  no overrides, on a Settings import, and on the retry after a failed restore.
  A host value with no usable pair, or one whose writes the quota-safe writer
  refuses, leaves the family as it was and counts as a dropped write like any
  other key: the restore does not count it, the host value is not baselined,
  and a family the profile does not hold stays out of the baseline so the
  first flush never reports it as a deletion. A family the profile does hold
  is baselined as a kept local value, so it goes up on the next toggle and
  replaces the host copy then. One key for the whole family because of the
  key bound below: a board with a few columns and a dozen folders would
  otherwise spend a large share of the 200 keys on its own.
- `PUT` is a merge patch; a `null` value deletes its key. BOTH methods are
  owner-gated: the write so a viewer cannot overwrite the owner's settings, and
  the read because some values name real paths on the host (the file explorer's
  saved state, the cloud launch defaults). Gating the read costs nothing, since a
  non-owner can never have written a backup.
- Keys whose name looks like a credential (`token`, `secret`, `password`,
  `credential`, `api_key`, `apikey`) are refused on write and filtered on read, so the
  dashboard bearer token can never land here. A value holding secret-shaped text
  (one the shared redactors would alter) is likewise not kept on write and dropped
  on read.
- Bounds: 200 keys, 128-char keys, 64 KiB per value, 512 KiB total. A patch that
  would breach them is rejected WHOLE; nothing partial is written. The client
  answers a rejection by retrying the patch one key at a time, so one unstorable
  value cannot discard the valid changes bundled with it.
- An unreadable or malformed file means "no backup", never an error: the client
  falls back to whatever `localStorage` holds.
- The client reads the backup when this profile has never successfully reached
  the host (`mc-ui-prefs-synced` absent) and only fills keys that are absent, so
  it can never clobber a value the running profile already has. Keyed on
  never-synced rather than no-settings-present so a boot whose fetch failed
  retries on the next one instead of forfeiting the restore. Otherwise the client
  is write-only: the backup is a backup, not a live cross-tab sync channel.
- When the restore actually wrote something the page RELOADS instead of
  rendering. Restoring before the first render is not sufficient on its own:
  static imports are evaluated before the entry module's first statement, so a
  store that reads its key at module scope (`hooks/useBottomTerminal.ts`) has
  already captured the pre-restore value and its first write would persist that
  stale copy back over the restored one. The reload is correct for every
  module-scope reader without a per-store re-init hook, costs one extra load on a
  fresh profile, and cannot loop because the synced marker is written first.
- Every key the host holds is baselined with whatever is in `localStorage` for it
  after the restore — including a local value that DIFFERS from the host's and
  was kept. The hydrating origin is by definition the one that has not been
  syncing, so uploading its value on first flush would overwrite the newer backup
  with a possibly months-stale one; baselined, it stays in use locally and is
  uploaded the moment the user changes it. A value the quota-safe writer had to
  drop is NOT baselined, or the first flush would read it as a deletion and null
  out a good host backup.
- A FAILED first restore writes `mc-ui-prefs-hydrate-pending` holding the list of
  durable keys the profile held AT THAT MOMENT. On the next successful restore a
  key in that list — and any change the user made to it since — is the user's,
  so local wins as usual; a key NOT in the list was written after the failure by
  a page that rendered without its settings (a login screen counts; mount-time
  hooks persist defaults), so for it the HOST wins — treating those defaults as
  the user's choice would upload them over the real backup. A repeat failure
  never widens the list. A never-failed first restore keeps the normal rule.
  Letting the host win for every key instead had the mirror-image defect: a
  returning user whose GET failed once and then changed a preference saw the
  stale host value overwrite the change. The marker is cleared only after the
  synced marker is written, so a crash between the two leaves the profile
  pending rather than synced-with-untrusted-locals.
- `mc-ui-prefs-synced` also holds the NAMES this profile last synced, which is
  how a deletion made before a reload is still reported as a `null` while a key
  this profile never synced is never nulled — that is what stops a second browser
  from deleting the first one's settings.
- Which keys are durable is the client's decision (`DURABLE_PREF_KEYS`).
  Session-scoped and derived state (height caches, panel tabs, drafts, touched
  files) is excluded, as are the settings `config.json` already owns (theme
  mode/colour, language, onboarding flags) and keys a migration deliberately
  deletes (`mc-zoom`, `mc-font-scale`), so no setting has two homes and nothing
  resurrects a key a migration removed. The per-surface prefs that would
  otherwise silently reset across origins -- notification sound (`mc-notification-sound`),
  interface mode (`mc-ui`), reading width (`mc-reading-width`), the sessions
  sidebar width and the width to give back when leaving board view
  (`mc-sidebar-width`, `mc-sidebar-width-pre-board`), the board folder
  collapse overrides described above, and the Settings > Display > Sidebar
  Colors palette, intensity, display mode, default for new sessions and
  thread header band (`mc-session-colors-palette`, `mc-session-colors-intensity`,
  `mc-session-colors-mode`, `mc-session-default-color`,
  `mc-session-header-band`) -- are durable, and
  so are the Settings > Shortcuts choices: the on/off switch
  (`mc-keyboard-shortcuts`), the macOS digit modifier (`mc-mac-ctrl-digits`),
  the Search everywhere chord (`mc-quicksearch-shortcut`), and the panel
  toggle chords
  (`mc-panel-toggle-shortcuts`), and the push-to-talk key with the
  message-box hold setting (`mc-ptt-config`) on Settings > Voice. The push-to-talk binding is positional and the
  platform defaults differ, so a client that inherits another machine's
  binding (a Mac client's bare right Option does not arm on most Windows and
  Linux layouts) changes it once; that one change costs less than
  re-recording the key after every destructive upgrade. Two neighboring keys
  are deliberately excluded: the microphone choice (`mc-mic-device-id`) is a
  device id the browser issues for that machine, so a restored one names no
  device, and the rebound-shortcut overrides (`mc-shortcut-overrides`) have
  no writer yet, so the change that adds the writer must also add the key to
  the list.
- A SETTINGS IMPORT rewrites this file under a profile that has already synced,
  which the cold-profile rule above would never re-read. The client therefore
  pauses the sync before sending the import (`pauseUiPrefsSync`: no flush,
  including the `pagehide` one, may land after the import and put this page's
  values back), and when the response says `ui_prefs_restored` it calls
  `adoptHostUiPrefsOnNextLoad` and reloads: that removes `mc-ui-prefs-synced`
  and writes an EMPTY `mc-ui-prefs-hydrate-pending`, so the next load
  cold-hydrates and the HOST wins for every key it holds (by the failed-restore
  rule, a key not in the list is the host's). A key the host does not hold
  keeps its local value. Server side a Merge installs the archive's copy only
  where the host has no `ui-prefs.json` (`ui_prefs.install_imported_ui_prefs`,
  which decides under the module lock that serializes it against the PUT
  handler); a host that keeps one keeps it whole, since the browser adopts the
  host copy on its next load. Either mode holds each entry to the same
  deny-list and bounds as a PUT (an unstorable entry is dropped and counted,
  not fatal).
- GROWING the durable set is guarded by a reconcile pass (growth-gap issue
  9491). A warm profile never runs the cold restore, so a key added to the
  allowlist by an upgrade would otherwise be flushed at its local DEFAULT --
  often written by a hook on mount (`mc-ui` is the live example) -- overwriting
  the value another origin backed up. Before the first flush after an upgrade
  that added keys, the client reads the host copy once for the keys this
  profile has never synced: a key absent locally adopts the host value (with
  the same reload-if-restored rule as the cold path), a key present locally is
  baselined so the first flush does not upload it (it goes up when the user
  next changes it), and a key the host does not hold is seeded from local. A
  host-wins restore the quota-safe writer refuses leaves the local value, when
  there is one, in use and baselined, as the cold path does; with no local
  value the key stays unbaselined, so the first flush neither uploads it nor
  reports it as a deletion. The reconciled roster is recorded as a reserved
  entry inside `mc-ui-prefs-synced` -- deliberately not its own key, so a
  downgraded (pre-roster) build's next
  fingerprint rewrite sheds it and a re-upgrade reconciles again instead of
  trusting a stale roster -- making the pass one GET per allowlist growth, not
  per boot. A profile with no roster predates the mechanism and is baselined
  against the frozen pre-mechanism allowlist, so only genuinely new keys are
  reconciled: a key the profile merely never held is NOT bulk-imported from
  another origin. A failed reconcile suppresses
  the sync for the session -- flushing unreconciled keys is the exact clobber
  the pass exists to prevent -- and the next boot retries; the failed-restore
  marker applies as on the cold path, so a default written by a settings-less
  render between the failure and the retry loses to the host.
- The composite (`mc-chat-config`) rides that SAME reconcile and failed-restore
  machinery at per-FIELD granularity, with four wrinkles worth knowing before
  touching `uiPrefs.ts`:
  - MIGRATION from a host backup written by a pre-split build (one whole-blob
    `mc-chat-config` key): the whole blob is expanded into child wire keys once,
    on both the cold restore and the warm reconcile, so an existing user's chat
    settings are not lost on the first load after upgrade. A field the host
    already holds as a child key wins over the same field inside the legacy
    blob; neither copy is retired (that is more machinery than the issue needs,
    and a child key is authoritative the moment any fixed build writes it).
  - CLEARING a reconciled child: a plain key clears when it is in the synced
    fingerprints OR the reconciled roster. A child gets BOTH — a child the host
    held is fingerprinted; a child the host did NOT hold has nothing to
    fingerprint, so the reconcile records it in the roster regardless of
    outcome. Without the roster entry such a child would read as unreconciled on
    every boot — withheld from flush forever while the first flush of any other
    key fingerprinted it from a value never sent, silently dropping the user's
    choice. The reconcile trigger therefore fires only while a child lacks BOTH
    a fingerprint and a roster entry (or a legacy whole-blob fingerprint is
    still present), so a fully reconciled profile pays no per-boot reconcile GET
    and a transient GET failure cannot cost a whole session's backup.
  - DOWNGRADE: the failed-restore marker records per-field child entries PLUS
    the parent `mc-chat-config` key. A pre-split build iterates the whole-blob
    allowlist and reads ownership by the parent, so the parent entry keeps its
    stale host blob from overwriting local chat settings. A split-aware build
    does NOT treat the parent as a blanket grant over its children — it honours
    the parent only on a legacy marker that carries no child entries at all;
    when child entries are present the exact child key is required, so a default
    a settings-less render wrote AFTER the failure cannot masquerade as owned.
  - DIRTY marker: `saveChatConfig` records the fields the user edited in
    `mc-chat-config-dirty` (`markCompositeFieldsDirty`). A dirty child is never
    withheld and always uploads, even at its default value; it counts as owned
    during restore and reconcile; its marker clears only for a child the host
    acknowledged and only once the synced fingerprints persisted; and host adoption
    (`adoptHostUiPrefsOnNextLoad`) removes the key.
  - PLAIN DIRTY marker: a plain key written only by an explicit user action
    records the save in `mc-ui-prefs-plain-dirty` (`savePrefExplicitly`, which writes the mark first and rolls it back if the value is refused) at its
    writer's save seam: the Shortcuts switches (`components/ShortcutsModal.tsx`),
    the Search everywhere chord, the panel toggle chords and the push-to-talk
    key. Without it a value saved after a failed restore or reconcile is outside
    the frozen owned-at-failure snapshot, and the next successful pass puts the
    host value over the user's choice. A marked key counts as owned on both
    restore paths and is forced into the next upload; its mark clears once that
    upload is baselined; host adoption removes the key. Only allowlisted plain
    keys are accepted.
- Also excluded: any value that GATES A SAFETY CONFIRMATION. `mc-yolo-ack` is the
  instance — its presence makes the approval-mode picker skip the confirmation
  and enable full auto-approval — and the reason is that this file sits in the
  agent-writable data home, so a restorable ack is an ack an agent can forge for
  the user's next fresh origin. Convenience does not outrank a human gate.
  The machine owner's ack is also kept on the gateway in the owner-only
  `yolo_ack.json` keystone (written only by `PUT /api/chat/yolo-ack`), which the
  picker reads beside the browser copy; `PUT /api/chat/yolo-ack
  {"acknowledged": false}` re-arms the confirmation in any browser that does not
  hold its own `mc-yolo-ack` copy.

## Settings import (dashboard Merge)

**Module layout.** `portability.py` is the import path for every `portability` name
this section cites, and it keeps the import itself: `apply_import_zip` and the settings
and session merges it runs (`_vet_archive_settings`, `_merge_settings`,
`_merge_sessions`). It is a `kiro_crew._facade_mirror` facade over four owners, and new
work goes to the one that owns it: `portability_archive.py` (what an archive holds,
member names and limits both ways), `portability_templates.py` (agent templates, bundled
on export and installed on import), `portability_export.py` (what an export reads: the
walk, the SQLite backups, the session planner and writer, the installed apps it
names but leaves out, and, on import, the ones of those a machine has not set up) and
`portability_vetting.py` (`validate_import_zip` and the staged cron and store checks). A patch of
`portability.<name>` reaches every owner holding the name. The archive builders
(`create_export_zip`, `stream_export_zip`, `plan_export`) live in `portability_stream.py`,
which the facade re-exports and which reads these names as `portability.<name>`.
The Knowledge library (`workspace/knowledge/knowledge.db`, a product database inside the
workspace tree) travels as one self-contained file, and its `-wal`, `-shm` and `-journal`
stay behind: the export copies the database and its log through the walk's own
descriptors into a private directory, where SQLite backs the pair up into one file, and
copies the pair again when the log restarted, or the database behind an empty log
changed, in between; after three tries the export fails instead of carrying a library
the import would refuse.
The settings files and the crew teams document take their ZIP header date from
`_zip_date_time`, as the tree and chat members do, so a file dated before 1980 local time
(a home seeded from an image built at the epoch) or after 2107 is exported with the nearest
date ZIP holds instead of failing the download. The import reads no member's header date.

**HTTP refusals** of `/api/portability/*` (`dashboard/handlers/portability.py`)
each carry a machine-readable `code`: `file_field_required` (400),
`invalid_import_mode` (400), `import_archive_invalid` (400, with the validator's
detail; a manifest that is not a JSON object, or not decodable text, is one), `invalid_components` (400, a `?components=` value other than `memory`),
`memory_only_merge_only` (400, a Replace asked for memory only or given a memory
bundle), `import_archive_too_large` (413), `auth_required` (401), a 409 with the
refusal's own code, and `export_failed` / `import_failed` / `preview_failed`
(500, opaque prose). A 4xx carries an actionable detail; a coded 5xx does not, so
the dashboard's `PortabilityTab` `refusalText` shows its own localized fallback for
a coded 5xx and the server's text otherwise.

**Memory only.** `GET /api/portability/export?components=memory` builds an
archive holding only the snapshot `memory` component (`memory.db`,
`memory_index.db`, `workspace/memory/`, `workspace/knowledge/`, `memory_stores/`),
never chats. Its manifest declares `components: ["memory"]` and carries
`portability.MEMORY_EXPORT_MANIFEST_VERSION`, which lies outside the
`1..EXPORT_MANIFEST_VERSION` range a whole-install import accepts, so a reader
that does not know memory bundles refuses one rather than applying it as a whole
install. `POST /api/portability/import?mode=merge&components=memory` extracts and
merges only the memory members of any archive; an archive whose manifest declares
memory only is imported that way without the parameter. The manifest is the one
member at `<prefix>/MANIFEST.json` (`portability._top_manifest`); both the
validator and the import read only that one, so a deeper file with that name is
ordinary content. No top-level manifest, or more than one, is refused; one under
`__MACOSX/`, which the import skips (below), is not counted. Memory is
not redacted: the dashboard shows a confirm step listing what the file holds
before it builds the export.

**Member names.** Because the memory filter reads member NAMES, both
`validate_import_zip` and `apply_import_zip` refuse a name an extractor could
place elsewhere (`portability._unsafe_member_name`): `..`, an absolute name, a
drive prefix (`C:/x`, which Windows `zipfile` strips), and, only on a host where a
backslash is a path separator, a backslash-spelled form of those. On POSIX a
backslash is an ordinary filename character and is kept. After each extract the
import also refuses a member that did not land under its own top directory. The
manifest is capped at `_MAX_SETTINGS_DOCUMENT_BYTES` (8 MiB, the budget the export
sizes its own manifest to, session times included) before it is decoded.

**Size limits and rebuildable folders.** Both `validate_import_zip` and
`apply_import_zip` judge size through one function,
`portability.import_size_problem`. No member may unpack to more than
`_MAX_IMPORT_UNCOMPRESSED` (2 GiB), and a total at or under that is accepted. A
larger total is still accepted while it is at most
`_MAX_IMPORT_COMPRESSION_RATIO` (100) times the archive's own size, stays under
`_MAX_IMPORT_UNCOMPRESSED_CEILING` (64 GiB), and the data home's disk has twice
the total plus `_IMPORT_DISK_RESERVE` (1 GiB) free. A refusal names the biggest
folders and how to make a smaller export. Files inside a `REBUILDABLE_DIRS`
folder (`node_modules`, `.venv`, `venv`, tool caches) under `workspace/` are
left out of the export and skipped by the import, and not counted against these
limits (`portability._in_rebuildable_dir`, read by both sides). Everything under a
top-level `__MACOSX/` folder, where macOS Finder's Compress stores each file's
extended attributes, is skipped and not counted the same way, so a backup someone
unzipped and compressed again with Finder imports like the original. Both rules
are `portability._skipped_on_import`, which the size check, the manifest lookup
and the extraction share.

**Preview counts.** The preview's `contents.workspace_files`, `skill_count`,
`plan_memory_files` and `session_count` are counted from the archive's members, never
read from its manifest, so a hand-built or edited archive previews what it holds
(`portability_vetting._count_import_members`). Each count applies the rule a Merge into
an empty home writes by: `_skipped_on_import`, the memory scope of a memory bundle, the
agent config Merge holds back from `workspace/`, `skills/auto/`, and the dashboard chats
`_merge_sessions` accepts. An SQLite database's `-wal` or hot `-journal` in the memory
trees, and the `-shm` of a WAL-mode one, is not counted either: the import's own
database check folds and deletes it. The preview reads only STORED and DEFLATE members,
whose output `zipfile` bounds; a chat in another codec, or one that cannot be read, is
not counted and does not refuse the archive. A memory
bundle carries `workspace_files` only, and `session_count` stays absent when the archive
has no chat and its manifest claims none.

The dashboard export (`portability.create_export_zip`) carries every document a
Settings choice is persisted in: `config.json`, `config.local.json`,
`ui-prefs.json` and `notification_settings.json`. The snapshot `config`
component carries the same set, and also `mcp.json`, the servers added on the
MCP Servers page, which this export does not carry. A restore installs that file
owner-only and names it when a merge keeps this install's copy.

Every archive settings document is vetted before either mode applies one
(`portability._vet_archive_settings`; `config.json`, `config.local.json` and
`notification_settings.json` are read past one leading byte-order mark, as their
live readers read them): a document that is not its reader's shape
(a config that is not a JSON object, a `ui-prefs.json` that is not
`{"prefs": {...}}`, a `channel_settings` that is not an object) is refused,
removed from the extraction so neither mode can install it, reported
`<label> (skipped: <why>)` and listed in `refused_merges`, which the handler
audits as a `partial` import. `ui-prefs.json` and `notification_settings.json`
are rewritten to their filtered form (`ui_prefs.parse_imported_ui_prefs`,
`notifications.settings.parse_imported_settings`: a credential-shaped key, an
unstorable value, a mute or lowered priority on `system.approval`, an unknown
field is dropped and counted).

The import's **Merge** (the dashboard default) never overwrites, like every
other merge in the product, and it is honest about it
(`portability._merge_settings`):

- A document this install LACKS is installed from the vetted archive copy and
  reported `<label> (restored)`: `config.json` through `update_config_locked`
  (absence re-checked under the lock; owner-only; this install's `meta`
  stamped; the live watcher woken; a Bot the archive's `config.local.json` adds or
  gives another identity is entered, and the store and workspace each Bot names are
  declared as the source ran them, `portability_bots.archive_config_to_install`),
  `ui-prefs.json` through
  `ui_prefs.install_imported_ui_prefs` (see
  [Browser UI preferences](#browser-ui-preferences-ui-prefsjson)),
  `notification_settings.json` through the running gateway's
  `ChannelSettings.install_imported`, so a restored mute applies at once.
- A document this install HAS is left untouched, byte for byte, and reported
  `<label> (kept this install's; import with Replace to restore the archive's)`.
- `config.local.json` is NEVER installed by a Merge, even where this install has
  none: the overlay outranks `config.json` at load, so an installed copy would
  set every key it names over this install's own config. `kirocrew restore
  --mode merge` follows the same rule.
- Every document the archive carried that the Merge kept the destination's copy
  of is named in `settings_kept`; a document the Merge refused is named in
  `refused_merges` instead, and an empty ui-prefs patch is reported as
  `ui-prefs (nothing to restore)` and named in neither -- the plain file names, so the list is bounded by construction
  (at most four) -- and the dashboard shows them in one notice that points at
  Replace. `ui_prefs_restored: true` is set only when `ui-prefs.json` was
  installed; it tells the dashboard to reload and re-read the browser
  preferences.

**Replace** is the path that restores the archive's settings over this install's.
It installs the four documents through `_do_replace`, except that a `config.json`,
`config.local.json` or `hooks.json` already on this install stays unless the restore
picks it (`--include-config`, the import dialog's checkbox); a missing one is still
filled, but `config.local.json` is kept even when absent while `config.json` is kept,
because that overlay outranks `config.json` (`_keeps_live_settings`). What it does
install, it first backs up into a `pre-restore-<ts>/` directory. The staged documents are
owner-only (except `notification_settings.json`, whose live writer uses the
umask), so a replace never installs a config or ui-prefs document wider than its
own writer writes. The swap runs inside `ui_prefs.replacing_file()` and
`ChannelSettings.replacing_file()`, which hold each store's writer lock across the
swap (the notification store also re-reads its file before letting go), so a write
from another tab or channel cannot publish its pre-import copy over the restored
file. It then sets `ui_prefs_restored`, only when the archive carried a vetted
`ui-prefs.json`.

**An installed `config.json` brings the archive's approval, hook and sandbox
settings.** Neither the import nor `kirocrew restore` removes any of them from the
archive's document: the `hooks` section (`auto_approve_sources`,
`auto_approve_tools`, `auto_approve_tool_identities` and the rest), `agent.sandbox`
and `agent.dangerously_skip_permissions` arrive as the archive wrote them, and each
takes effect as a `kirocrew config set` write does: the `hooks` section live,
`agent.sandbox` as its entry under `AgentConfig` says, and
`agent.dangerously_skip_permissions` live too (the declared grant is armed or cleared
at once, `approval_mode_live.follow_declared_grant`; a clear ends the key's grant
before a `--approval yolo` launch's own is armed again, so a refused arm leaves no
grant, never the withdrawn one). Replace also installs the
archive's `config.local.json`, which outranks `config.json` and can carry the same
keys; no Merge installs it. When the archive carries no `config.local.json`, Replace
leaves this install's own overlay in place, and its keys still outrank the restored
`config.json`. Neither tool pauses the archive's message-only crons (the cron
sanitizer pauses only command and script jobs, see [cli](cli.md)), so an enabled one
runs its prompt on schedule under the settings then in effect. Replace installs the
document whenever the archive carries a usable one (for `kirocrew restore`, when it
restores the `config` component). A Merge installs it only into a home with no
`config.json`, which in practice is a home where Kiro Crew has never run:
`kirocrew setup` writes one, and so does the gateway's first start (the first Bot's
roster, `first_crewmate.create_first_crewmate_once`). So `kirocrew restore --mode
merge` installs it only into a data home nothing has set up yet (the installer runs
`kirocrew setup --agent-only`, which writes one), and a dashboard Merge, which runs
on a started gateway, usually keeps this install's copy. Restore only an archive you
made; the dashboard's Replace confirmation says so.

### Bots in a whole-install export and import

A whole-install export (not memory only) carries every roster Bot whole enough to
rebuild it on the destination. `portability_bot_export.export_bots(mc_real)` reads
`config.json` with `config.local.json` merged over it
(`portability_bot_export.read_effective_document`) once per export and returns an
`ExportBots` holding the roster and the Bot manifest fields. The roster is each
`agents` entry of that document except a
reserved name (`portability_bot_types.is_reserved_bot_name`: `default` and the
mate service agent names; the assistant crewmate `mate`, `ASSISTANT_MEMBER_NAME`, is
an ordinary Bot), its slug `members.member_slug(name, config)`; an entry whose slug
cannot be derived, and a later one that derives a slug already listed, are left out
(`portability_bot_export.roster`). Per Bot
`portability_bot_export.iter_bot_store_files`, called from `_build_export_zip` and
`_measure_nonsession_footprint` at the same point after the trees, yields through the
pinned walk:

- under `members/<slug>/`, only the files the allowlist
  `portability_bot_types.carried_member_file` admits (the export opens each of
  `CARRIED_MEMBER_SINGLE_FILES` by name and lists only `dashboard/versions/`): `members/<slug>/dashboard/instance.json`,
  `members/<slug>/dashboard/history.json`, `dashboard/versions/<n>.json` (`n` ASCII
  digits with no leading zero, `version_file_number`),
  `briefing.md` and `welcome_claimed.json`, written into the archive under the top-level
  tree `bot-members/<slug>/` (`portability_bot_types.BOT_MEMBERS_DIR`), never
  `members/<slug>/`: `members` is a whole-tree snapshot component, so an earlier
  release's Replace would clear its whole `members/` for a tree the archive carried there;
- every regular file under the data home's `artifacts/<P>/` that `_keep_for_export`
  admits, written into the archive under the top-level tree `bot-artifacts/<P>/`
  (`portability_bot_types.BOT_ARTIFACTS_DIR`), never `artifacts/<P>/`, where `P`
  is the Bot's carried package: the package of
  `portability_bot_types.carried_pin(record, versions)`, which is the pin of
  `members/<slug>/dashboard/instance.json` when that names a package, and otherwise
  (the record runs its catalog template, as after a rollback to a template version)
  the pin of the highest-numbered of the newest `instance.MAX_RETAINED_VERSIONS`
  `dashboard/versions/<n>.json` that names one, chosen by numeric `n`, the set
  `instance._prune_versions` keeps. For a record that runs its template `P` is carried
  only while its live version is bound to `crewmate:<slug>` on the source
  (`dashboard_package.live_binding_of`). Every record and version file is read
  through `portability_bot_types.read_fd_at_most`, capped at
  `portability_bot_types.MAX_RECORD_BYTES` on export and import alike, and the slug is
  checked with `artifacts.slug_is_well_formed`.

The manifest version is unchanged. An older release importing the archive does
not know `bot-artifacts/` and leaves the Bot stores out, touching nothing on its
install; under `artifacts/<P>/` its Replace would clear and refill `artifacts/`.
The import reads `bot-artifacts/<P>/` and publishes to the data home's
`artifacts/<P>/`.

Nothing under `member-records/`, `crew-panels/` or the Kiro home travels: bindings,
page snapshots and crewmate files are regenerated on import (see
[security: Bots in an instance export and import](security.md#bots-in-an-instance-export-and-import)).
The manifest gains `bot_stores: 1`, `contents.bot_store_files` (the count),
`member_records_not_carried` (slug to the kinds among `member-rules` and
`member-goals` that have a record file on the exporting host, names only, at most 500
slugs sorted, the rest counted in `member_records_not_carried_more`),
`crewmate_files_customised` (the sorted roster Bot names whose crewmate file is not
the minimal shape `portability_bot_types.is_minimal_crewmate_file` accepts, or cannot
be read; at most 500, the rest in `crewmate_files_customised_more`) and
`bots_on_user_agents` (the sorted names in the config's `agents` table that a
user-level agent file declares, `mate_config.user_agent_named`; a name for which
`is_reserved_bot_name` holds or `safe_path_component` does not is left out; at most
500, the rest in `bots_on_user_agents_more`; left out when that folder cannot be
scanned). An install with a Bot whose `members` is a link or a junction
(`platform_compat.is_link_or_junction`; `member_folder` follows one on purpose) also
writes `bot_member_stores_not_carried: "linked_tree_root"`
(`portability_bot_export.linked_members_fields`, the snapshot's own
`SKIP_LINKED_TREE_ROOT` word): the export never follows that root, since the archive
would ship whatever the link names, so no Bot's record, briefing or pinned package is
found below it and none rides, and without the key the import would read such an
archive as one whose Bots had no dashboard. The archive holds no settings file that is
a link, and the loader does read through one. So when `config.json` or
`config.local.json` is a link, the export reads the Bots the two files declare
(`portability_bot_types.declared_identities`) twice. The first reading follows each
link (`portability_bot_export._declared`, the bounded read of the resolved target) and
is what the install runs. The second leaves each linked file out and is what the
archive carries. `bot_declarations_not_carried`
(`portability_bot_export.declarations_not_carried`) lists the sorted names of the
first reading that the second does not hold with the same `member_id` and
`memory_store`, at most 500, the rest counted in `bot_declarations_not_carried_more`.
The export writes the key when the list is not empty, and an install with no linked
settings file makes no second read. When `config.json` itself is the link, the roster
read gives no Bot and the export walks no Bot's stores. If the followed settings
declare a Bot, the export then also writes
`bot_member_stores_not_carried: "linked_config"`, so the import does not read a store
the archive lacks as one the Bot never had.

The import's Bot work lives in `portability_bots.py`, which `apply_import_zip` calls
at fixed points. A memory-only import makes none of these calls, so its archive and
summary are byte-identical to one built without the Bot work.

- Before the mode branch, `before_import(snap, mc, vetted_settings)` returns a
  `PreImport`: the archive's `member-records/member-bindings/<slug>.json` files read
  as claims only (`collect_claims`, never copied), so the Replace strip cannot remove
  them first, and this install's own Bots as they were before the import (name to
  `member_id`, `memory_store` and slug).
- **Replace** passes `portability_bots.INSTANCE_REPLACE_COMPONENTS` (every
  `snapshot_components.COMPONENTS` name except `artifacts`, `uploads`, `members` and
  `dashboard`) to `_do_replace`, so an instance import never clears this install's
  `artifacts/`, `uploads/` or Bot folders under `members/`, and never installs a
  `members/` tree an archive carries (no export writes one; a hand-built one is ignored).
  Every file already in a Bot folder here stays byte-for-byte, and a Bot's folder files
  arrive only from `bot-members/<slug>/`, add-only through the checked Bot stores. The
  CLI snapshot
  restore (`snapshot_restore`) keeps its own whole-tree Replace of `members/`. The
  `dashboard` component (`folders.json`, `tags.json`, `tag_boards.json`,
  `recent_projects.json`) is left out: this install's tags, tag boards and recents stay as
  they are, and the import adds the archive's chat folders to `folders.json` itself,
  add-only (`import_folders`).
- **Replace on an install that has `config.json`** keeps that file unless the settings
  are picked (see above), so the replace does not declare the archive's Bots here. The
  Merge's step of the next item then decides the roster. `replace_roster_step` runs
  `merge_roster_step` right after `_do_replace`, and `stores_added` holds the archive's
  named stores the replace installed. The step adds a free archive Bot, keeps the same
  Bot and names every other one with its reason. The `items` line of a Bot the step
  skipped adds that a Replace which also replaces the settings installs it. The line
  leaves those words out for a Bot the step skipped with `config_rejected`, for a Bot
  whose name the step's scan found held (`RosterStep.held`), and for a Bot whose
  archive entry names a memory store the replace did not install. The scan is the one
  the step runs for every archive name before the config lock. A name is held when the
  scan answers `held_by_other_bot`, `foreign_owner` or `user_agent_named` for it (see
  the next item), or fails. The step gives the scan's answer as the reason when no
  roster check gave one first, so a Bot skipped with `name_taken` can have a held name
  too. A Replace
  with the settings picked installs each archive entry as it stands. A Bot it
  installs as its own agent runs on a file that holds its name, with that file's
  grants, and the Replace installs
  no folder for a store the archive does not carry. When the
  archive carries named stores, the replace clears `memory_stores/` and refills it from
  the archive, so a Bot this install keeps loses a store the archive does not carry.
  `before_import` records which stores of this install's Bots have a folder. A Bot
  whose store had one and has none after the import gets the roster row `skipped` /
  `store_not_carried` and an `items` line that names the place the replace kept the
  folder at, `memory_stores/.member-backups/pre-restore-<time>/<store>`. That holds
  for a version-1 Bot too. The import says nothing of a version-1 Bot whose store had
  no folder before it. A version-2 Bot in that state fails the reader's check on disk
  and gets the row `skipped` / `store_not_carried`, with no place named. When the step
  also skipped an archive Bot under the name of a Bot whose store the replace moved,
  the one row
  carries both reasons. That is the first crewmate's case on an install whose gateway
  has started. There `mate` is this install's own, so the step skips the archive's
  `mate` with `name_taken`, as in a Merge. A Replace with the settings picked brings
  it, and the line says so when this install's `mate` file grants nothing. On a host
  whose user-level Kiro MCP config names servers the default agent keeps, that file is
  not minimal, so the name is held and the line names no way out. A Replace with the
  settings picked, and one on an install with neither config file, installs the
  archive's config and imports every Bot of it. On an install with `config.local.json`
  and no `config.json`, a Replace without the pick installs the archive's
  `config.json` and keeps this install's overlay. It imports every Bot of the
  installed config, and a Bot that the archive's overlay alone declares is not
  installed and gets no row. A
  Replace whose archive holds no `config.json` once the vetting ran (the archive
  carried none, or the vetting refused the file) leaves this install's `config.json`
  as it is, or absent when it has none, and runs no roster step. It imports every Bot
  of the config this install then has. It adds an archive Bot only when the archive's
  `config.local.json` was installed and declares that Bot.
- **Merge into an install that has `config.json`** keeps that config (see above), so
  the archive's Bots are added by `portability_bot_roster.merge_roster`, which runs
  AFTER the named-store merge and takes the set of stores that merge created here
  (`_merge_named_stores` returns the stores it kept and added; the added ones are
  `stores_added`). That merge installs every archive store this install lacks, each
  Bot's private store included, before any Bot is judged. So once the roster is decided
  `portability_bots.merge_roster_step` takes back the private store of each archive Bot
  it skipped (`_withdraw_skipped_stores`): a store goes back out when this import
  created it, a skipped archive Bot names it as its `memory_store`, no imported Bot
  does, its name has the shape of a named store, and this install's config view
  (`_installed_config`, read after the roster write) names it in no `memory_stores`
  entry and no agent. The store is taken out under the store namespace lock, with
  `config.json` read again under its own lock (`_set_aside_unless_named`, with the
  checks of `memory_stores.retire_unpublished_allocation`), and a config that cannot be
  read keeps it. Nothing is deleted: the store is renamed into
  `memory_stores/.member-backups/skipped-<id>/`. The view is then read
  once more, and a store it names by then, or one it cannot judge, is renamed back
  under the store namespace lock with `platform_compat.rename_noreplace`; when
  something is at its name by then, an empty folder included, or the host has no such
  rename, it stays aside and an `items` line names both places. Each store taken back adds
  the `items` line `memory_stores/<store> (not installed: its Bot was not added)` and
  one naming the folder that keeps it. Left in place,
  the store would make the next import of the same archive skip the Bot with
  `store_taken` however the first conflict was cleared, since that import did not
  create the directory.
  The archive's Bots are those its two vetted config files name together
  (`portability_bots.archive_effective_config`, the loader's merge); when its overlay's
  `agents` is not an object, each Bot of its `config.json` is skipped `config_rejected`.
  The reserved `default` agent (`agent_files.RESERVED_DEFAULT_MEMBER`, which
  `portability_bot_types` and `members_roster` import),
  like every name `is_reserved_bot_name` reserves, is never a Bot: it has no row and
  never reaches `refused_merges`, and its member-thread transcripts are imported as
  any chat is (see [history](history.md)). Reserved slugs are `PreImport.reserved_slugs`, filled in by `before_import` from this install's PRE-IMPORT config (`_destination_reserved_slugs`; `default`'s slug is always reserved, unless a non-reserved Bot uses it, since the loader seeds `default` even when the document lists no agents or this install has no readable `config.json`), minus every slug a Bot uses. The slugs of archive Bots the roster step skipped, and of any non-reserved archive entry, are left out of the reserved set, so a skipped Bot's thread at a reserved slug is withheld. An archive Bot that is the
  same Bot as a destination entry
  (`portability_bot_roster.same_bot`: the name matches exactly, and its `member_id`
  and `memory_store`, read by `portability_bot_types.raw_entry_identity` with the
  loader defaults `""` and `"default"`, equal the entry's; a version-1 Bot matches
  with an empty `member_id` on both sides) is kept when the locked mutation judges it
  (three cases judge none, below): nothing is written for it. Once `prepare_bots`
  resolves it (else its roster row is `store_not_owned`, `store_not_carried` or
  `unreadable_record`, as for
  any Bot the roster step names, below), its roster status is `kept`, which is whole,
  and it is an imported Bot for every
  later step, built from the DESTINATION entry, so a DM transcript this install lost
  is restored and its stores and crewmate file follow the same add-only rules. A
  name match that is not the same Bot is skipped whatever the destination Bot looks
  like, with `foreign_owner` (checked first) when the crewmate file at that name is on
  record for another data home and no user-level agent file declares the name, else
  with `_candidate_reason`'s first reason: `name_taken`, unless the archive entry does
  not validate (`config_rejected`) or has no `member_id` (`no_member_id`, checked before
  its store, workspace and other fields). When the locked write judges no Bot (three
  cases, below), it is skipped `write_failed` or `config_rejected` instead. The roster
  merge changes nothing of the destination (no entry replaced, no store entry
  dropped, no workspace reused, no `release_for_create` for that name), and the
  archive Bot's member thread is withheld. It is listed in `bot_transcripts_orphaned`
  unless this install already holds a transcript under its stem, within the list's
  200-row cap ([history](history.md)).
  Any other archive Bot is
  added only when its `memory_store` is in the created set and its name (exact and
  case-folded), slug, non-empty `member_id`, store and non-default workspace name
  are all free here. Its entry is cut back by `portability_bot_roster.merged_entry`
  to what a create path sets: `kiro_agent` is the Bot's own name, only the fields
  `_COPIED_FIELDS` lists are copied (any other, such as `worker_reasoning_effort`,
  takes this install's default, and a key the schema does not model is ignored, as the
  loader never reads one), and every copied value must be of the right type, else the Bot is `config_rejected`.
  `max_workers` is copied when above 0. `approval_mode` is never widened: missing, `""`
  and `trust` are left out (unset reads as `trust`), and any other value that is no mode
  is carried as `normal`. Its store entry is cut back the same way by
  `portability_bot_roster.merged_store_entry`: `owner_member` is the Bot's name,
  `owner_member_id` must equal its `member_id`, `memory_version` must be 2 and every
  other memory store field must be of the right type, else
  `config_rejected`; a key that schema does not model is not copied. Its `agents`, `memory_stores` and `workspaces` entries land in
  one `update_config_locked` mutation that re-checks every condition under the lock
  and never changes an existing key. It judges against each of those sections of
  `config.json` with the `config.local.json` section merged over it, read under the
  overlay's own lock, which it holds until `config.json` is renamed into place; the
  overlay is never written. An overlay that resolves to the file the config lock
  already covers (a `config.local.json` linked to `config.json`) shares that file's
  sidecar lock (`portability_bot_roster._same_lock`): the mutation takes no second
  lock, which would wait on its own thread's until the lock timed out and then skip
  the Bot `write_failed`, and judges the overlay as the document it read under the
  config lock. Inside that mutation, per Bot and once every
  check for it passed, its store's member database is read and must name its
  `member_id` and store (else `store_not_owned`), and `publish_member_workspace` makes
  its workspace directory (a Bot whose workspace directory here holds anything, an
  empty one being free as for a create, or is found by that function among the
  directories the workspaces of either config file name, is skipped
  `workspace_taken`),
  then `crew_teams.release_for_create(name)` runs immediately before the Bot's
  entries are written. A `TeamsUnavailable` skips that Bot with `write_failed` and
  withdraws its workspace entry. `release_for_create` does not run when this import
  installed the archive's crew-teams `teams.json` (`teams_installed`, passed through
  `merge_roster_step`), so an added Bot is on each team that file lists its name on.
  The file lists names and another step installs it, so a Bot this install keeps is
  on a team that lists its name too. Nothing
  is deleted: an empty workspace directory made for a Bot that did not end up added
  stays, free to a later create or import. When `update_config_locked` raises, `merge_roster` re-reads
  `config.json`, and Bots whose entries landed as written stay added (their
  workspace kept). Three cases judge no Bot. Then none is kept or added and every
  archive Bot is skipped (even one that is the same Bot as an entry here): (a) it raises
  before the mutation runs (the lock cannot be taken, for one), with `write_failed`
  for an `OSError`, else `config_rejected`; (b) under the lock no `config.json` exists
  (a symlink there counts, even a dangling one), or its `agents`, `memory_stores` or
  `workspaces` value is neither an object nor null, with `config_rejected`; (c) the
  overlay's lock cannot be taken, with `write_failed`, or a `config.local.json` that
  is there cannot be read as an object or holds such a value, with `config_rejected`:
  a name it may hold cannot be ruled out. An absent overlay, and an absent
  or null section, read as empty, and the Bots are judged as usual. A skipped Bot
  carries its reason: `name_taken`,
  `slug_taken`, `member_id_taken`, `store_taken`, `store_not_carried`, `not_carried`
  (a name the manifest lists in `bot_declarations_not_carried`, a row `restore_bots`
  adds, below),
  `workspace_taken`, `config_rejected`, `write_failed`, `no_member_id` (a V1 Bot),
  `held_by_other_bot` (a crewmate file at the name that is not the Bot's own by the
  rule below, or any file there when the owner record cannot be read,
  `portability_bot_crewmates.crewmate_name_held`), `foreign_owner` (a
  crewmate file whose owner record names another data home,
  `mate_config.crewmate_file_foreign`) or `user_agent_named` (a user-level agent file
  at the name); the user-agent and crewmate-file scans run once, before the config
  lock. A scan that fails for one name, or a roster check that raises for it, rejects
  only that Bot (`config_rejected`; a failed scan counts only when `_candidate_reason`
  finds no earlier reason, and a same Bot is kept whatever its scan gave), so a Bot is
  not added onto grants already at its name when the
  scans run (a kept minimal file grants nothing; a file written at the name after the
  scans is left alone, judged by the own-file rule below, and the added Bot runs on it).
  In a Replace, an existing crewmate file at
  the name of a Bot this install did not have as the same Bot counts as the imported
  Bot's own only when it is minimal, or when this install had neither config file before
  the import and the owner record names this data home; never when the record names
  another data home or cannot be read ([crew-mode](crew-mode.md) has the table); the
  first crewmate's boot-time file is not
  minimal on a host whose user-level Kiro MCP config names servers the default agent
  keeps, so there the
  archive's `mate` is held ([crew-mode](crew-mode.md)). A Replace that installs the
  archive's `config.json` (the settings are picked, or this install has none) takes it as
  given and rewrites nothing in it; a Bot whose crewmate file is held by another Bot
  is reported `crewmate_file` `not_written` / `held_by_other_bot`, with one `items`
  line saying so. When this import installed `config.json` (such a Replace, or a Merge
  into an
  install with none), the imported Bots are every agent of the installed config
  (that file with the `config.local.json` now here over it);
  `portability_bots.merge_roster_step` takes `config_installed`, which `_merge_settings`
  reports only after the write landed, and a Merge that neither kept nor installed
  `config.json` imports no Bots. A Merge whose archive `config.json` failed to
  install reports every archive Bot with roster `skipped` and `config_rejected`.
- After the mode branch the destination config is read once and passed to every
  later step, and `RosterStep.added` is derived from the step's names. The roster's
  locked mutation gets the document `update_config_locked` reads
  (`read_config_for_update`, after it resolves a symlink at `config.json`); the roster
  write's re-read (`_landed`) takes `config.json` as a document
  (`portability_bot_export.read_config_document`, a no-follow open, so a symlink there
  reads as no document), and `portability_bots._destination_document` takes it with
  `config.local.json` merged over it (`read_effective_document`, which reads a linked
  overlay through). None of these builds the
  config or runs its write-back. Every config view a Bot step builds is
  `portability_bots._installed_config()`: the document built
  with the loader's two pure stages (`loader_pipeline.read_config_document`, then
  `build_config`), never `KiroCrewConfig.load`, whose write-back
  (`loader_pipeline.persist_write_back`) would migrate an unmigrated `config.json` on
  disk. The roster step's user-agent scan and the crewmate step's check
  (`mate_config.user_agent_named(name, pins=...)`) take that view's spec pins
  (`portability_bots.spec_pins_of`), and the roster's and the bindings' config
  defaults read the same view. The view differs from a full load only in the
  write-back's in-memory half, which it skips whole: the `default` crew row seeded
  when `agents` is empty, `default_agent`, the star-default template moved into
  `agent.default_agent`, `connections_ui` turned back on, and each confirmed
  superseded-default adoption (the legacy `skills.lazy_load` rewrite among them).
  No Bot step reads any of those. The one load left is the
  dispatchable-name check inside the roster's locked mutation (its redaction reads the
  live config); its write-back declines while `update_config_locked` holds the config
  lock, so it cannot change the file. The roster merge's own locked write is then the
  only `config.json` write a Bot step makes: the added Bots' `agents`, `memory_stores`
  and `workspaces` entries, plus what every `update_config_locked` write of the base
  file carries: the `meta` stamp, the retired-key drop, and the drop of each
  `slack.channels.<id>.shared_agent` that names another agent.
  `prepare_bots(mc, step, pre)` resolves each imported Bot's
  slot (`portability_bot_roster.imported_bots`) and derives `owned_slugs`: the slugs
  of the Bots it resolved (its imported Bots) that this install already had as the same
  Bot (`portability_bots.was_here`, the
  same-Bot rule against the `PreImport` roster, version-1 Bots included, in both
  modes), and `owned_names`, the names of those same Bots. It derives `carried_slugs` by
  the same rule against the archive's own roster
  (`PreImport.archive_roster`, read by `portability_bots._archive_roster` from the
  archive's `config.json` with its overlay merged over it; empty when the archive's
  `config.json` was refused or is absent, since an overlay alone does not say which
  Bot its source ran under a name): the slugs of the imported Bots that the archive's
  config names as the same Bot. When the installed config cannot be read it falls back to the
  step's or the archive config's names, so every Bot is still reported (a row for each
  of the first 200 by name, the rest counted). A Bot whose
  store this install does not own is reported `store_not_owned`. A version-2 Bot
  (one with a `member_id`) is an imported Bot only when its store also passes the
  reader's own check on disk (`memory_stores.require_member_memory_store`: the store
  directory, and in it a member database that names this Bot). One that fails it has
  a roster row and no other part: `store_not_carried` when no entry is at the store's
  path under `memory_stores/`, else `store_not_owned`. Any other
  failure for one Bot becomes a row with `unreadable_record`, never an exception.
- After the chats merge, `restore_bots` runs each part once for all Bots inside one
  guard, with no per-Bot retry: when that call raises, every part that unit owns
  (for `install_bot_stores`, the dashboard and the briefing) is reported not whole
  with `write_failed` for every Bot. A dashboard or briefing the archive does not hold
  for a Bot is `none`, which leaves the Bot whole, since it had none to carry. In two
  cases the archive does not say what the Bot had, and such a store is not `none`. The
  first is a manifest with `bot_member_stores_not_carried`. The exporting install kept
  `members` behind a link or a junction (`linked_tree_root`), or its `config.json` was
  a link (`linked_config`), so its export carried no Bot's member stores. The second
  is a Bot whose name the manifest lists in `bot_declarations_not_carried` and that
  this install did not have as the same Bot before the import (`not_carried_for`). In
  both cases the import reports such a store as one already here when this install
  has it (`kept` when it is the Bot's own, `held_by_other_bot` otherwise) and as
  `not_restored` with `not_carried` when it does not
  (`portability_bot_stores._absent`), so the Bot is not whole and `bots` is in
  `refused_merges`. The archive names a Bot's stores by slug alone
  (`bot-members/<slug>/`), so they are installed only for a Bot whose slug is in
  `carried_slugs`. For any other Bot, one of this install's own that a Replace kept
  because the archive's `config.json` was refused, say, no file of that folder is
  opened: each store it holds is `not_restored` with `carried_for_other_bot`, unless
  this install already has that store, which is then reported as one already here
  (`portability_bot_stores._here_or`). A Bot whose name the manifest lists in
  `bot_declarations_not_carried` gets nothing of the archive's folder at its slug
  either, whether or not it was here as the same Bot (`withheld_for`), and the import
  reports each store that folder holds the same way. The parts are the Bot stores
  (`portability_bot_stores.install_bot_stores`, see
  [artifacts](artifacts.md) and [dashboard instances](dashboard-instances.md)), the
  minimal crewmate files (`portability_bot_crewmates.restore_crewmate_files`, with
  the notices from `crewmate_file_notices`; see [crew-mode](crew-mode.md)), the bindings
  (`portability_bot_bindings.rebuild_bindings`, see [history](history.md)) and the
  orphan transcript list. The stores and binding steps take `owned_slugs`:
  an entry already at a Bot's path (its dashboard, briefing or binding) counts as
  that Bot's own only when its slug is owned. The crewmate step takes `owned_names`
  instead, because a crewmate file and a user-level agent file are found by the Bot's
  name and two names can derive one slug. A crewmate file counts as the Bot's own only by
  `portability_bot_crewmates.restore_crewmate_files`'s own-file rule, never when its
  owner record names another data home (`foreign_owner`) or cannot be read
  (`write_failed`): the Bot's name is in `owned_names`; or the file is
  minimal (`portability_bot_types.is_minimal_crewmate_file`, read through
  `crewmate_file_state`: `name` is the Bot's and every other key holds the empty value
  of its own type (`""`, `[]` or `{}`), so the boot
  migration's shorter file counts too; it grants nothing whoever wrote it); or
  the owner record already names this data home (`mate_config.crewmate_file_recorded_here`,
  a pure read) AND this install had neither config file before the import (`fresh_home`). A
  Bot whose name a user-level agent
  file declares gets no crewmate file: its part is `not_needed` with
  `user_agent_named` when its name is in `owned_names` or the home is fresh (the fresh-home case
  with the notice `runs_on_user_agent`), and `not_written` with `user_agent_named`
  otherwise. One that
  belonged to a different Bot is left alone and reported `held_by_other_bot`
  (dashboard and briefing `not_restored`, the crewmate file `not_written`, the
  binding `not_rebuilt`). Another package already bound to the same Bot is
  `another_package_of_this_bot`, never `held_by_other_bot`; the dashboard part then
  reads `page_not_rebuilt` (see [dashboard instances](dashboard-instances.md)). The binding verdicts the ladder reached before the chat
  merge (`portability_bot_bindings.binding_ladder`) are passed to
  `rebuild_bindings(verdicts=...)` rather than judged again. The manifest's list also
  gives rows and a notice. For each name in it that is not reserved, is not an imported
  Bot, has no row yet and is not an agent of the installed config, `restore_bots` adds
  a roster row `skipped` with `not_carried`. Every import of an archive whose list
  holds a name that is not reserved writes `bot_declarations_not_carried` to the
  summary (those names sorted, the first 200) and one line that counts them all, and
  it copies a `bot_declarations_not_carried_more` count with a line of its own. The
  line does not make the import partial. A row that is not whole does. `restore_bots`
  never raises past `apply_import_zip`: a failure of the whole step sets `bots_failed`
  to the exception class name, and appends `bots` to `refused_merges`.

The summary gains `summary.bots`: at most `MAX_BOT_ROWS` (200) rows; Bots past that,
by name, are only counted, in `bots_more` and one `items` line with that count, and
get no row, notice or line of their own. One
per imported, kept or skipped Bot, each with `part_reasons` (part to reason),
`in_roster` (true when the loaded config actually holds this import's name for
the Bot; false on every row when the installed config cannot be read), `bot`, `slug`, `roster`, `binding`,
`crewmate_file`, `dashboard`, `briefing`, `reasons` and `notices`, from the closed status and
reason vocabulary of `portability_bot_types`. A Bot is whole when no part has a
not-whole status (`skipped`, `not_rebuilt`, `not_written`, `not_restored`,
`page_not_rebuilt`). Each Bot that is not whole adds one `items` line naming what is
missing, and the import appends `bots` to `refused_merges` when any Bot is not whole
(`portability_bots._write_summary`), as `bots_failed` does. That includes an archive
Bot the roster step did not add, whatever its reason (`name_taken`, say, for a name
another Bot has here): the archive held the Bot and it is not here after the import.
So the import is partial and the handler audits it `partial`, as the folder merge
reports `folders` for folders it did not add (`folder_portability.import_folders`).
A Merge between two installs that each have a first crewmate therefore reports
`bots`: the archive's first crewmate is skipped `name_taken`. A notice
(`starting_abilities_only` only when this import wrote the minimal crewmate file,
or when the Bot is new to this install and the crewmate file it kept is minimal
(`_minimal_file_bots`, from the crewmate step's own classification, its
`minimal=` set, not a second read);
`rules_not_carried` or `goals_not_carried` only when this install has no record of
that kind for the slug after the import; `runs_on_user_agent` for a Bot new here,
accepted only because this install had neither config file, that runs on the user-level
agent file of its name (`restore_crewmate_files(notices=...)`, see
[crew-mode](crew-mode.md)); `older_pages_not_restored` when the record's current page
is in place (or it runs its template) and some retained version of the Bot's dashboard
pins a page the import could not rebuild, so a rollback to it shows
the template page (`install_bot_stores(notices=...)`, see
[dashboard instances](dashboard-instances.md)); `page_scripts_off` when the stores
step put in force, with a record or a package the archive carried, a dashboard page
that declares refresh scripts (`install_bot_stores(page_scripts=...)`, see
[dashboard instances](dashboard-instances.md))) adds one `items` line, does not make
the Bot not whole and does not touch `refused_merges`; the steps' notices reach the
row through `_notices_for`, crewmate-file notices first, and `_write_summary` appends
`page_scripts_off` from the stores step's count. That notice's line gives the count
in place of the bare word, its row carries `page_scripts` (the count; no other row
has the key), and the summary's `bot_page_scripts_off` lists each such Bot as
`<Bot> (<count>)`, which the Portability tab shows beside the link to Schedule. A
whole Bot with no notice adds no line. An archive whose manifest lacks `bot_stores`
and whose config names at least one Bot other than `default` sets
`bot_dashboards_not_carried` and adds one line saying Bot dashboards were not
carried, and a manifest with either
`_more` count adds one line with that count. An archive with more binding files than
the import examines (`portability_bot_bindings.MAX_CLAIM_FILES`) sets
`bot_binding_claims_unread` to the number it counted without opening and adds one line
with that count; the line alone does not touch `refused_merges`, and each Bot such a
file may name has its binding `not_rebuilt` / `unreadable_record` (see
[security](security.md)). Archive-authored text is clipped with
`portability_templates._clip`. Every per-Bot report line goes to `summary.items`
AND to `summary.report_items` (`portability_bots.report_lines`); the Portability tab
leaves exactly the `report_items` entries out of its applied count. The tab has no
per-Bot lines yet: it shows a Bot that is not whole, an archive Bot that was not added
included, and a failed Bot step, only through `bots` in `refused_merges` (its
`import_items_refused` line, "left unchanged", inexact for a Bot that was installed),
and nothing for a notice, withheld Bot chats, missing Bot dashboards, the `_more`
counts or the unread binding count. The `items` lines are only in the import's JSON response (`summary`), which
no screen and no CLI command shows yet. The missing-agent-template warning
(`portability_templates.missing_crew_templates`) looks for each agent file in both
`kiro_agents_dir()` and `mate_agents_dir()`, as the loader resolves agent files, so a
Bot running on its crewmate file is not warned about. After an import it leaves out
the crewmate files `PreparedBots.unproven_files` names.

## Shared Crew (`dashboard.shared_crew`)

`config/sections_shared_crew.py` owns the section. Every integer is clamped to
`SHARED_CREW_BOUNDS` and a wrong-typed value reads as its default, so an edit can
narrow or widen a limit but never remove one. The exposure switches `tailnet_direct` and `ssm`
read fail-narrow: each turns on only for a literal `true`. `ssm_port` is 1024 to 65535. `tailnet_direct_https_port` is `0` (off) or 1024 to 65535; any other value leaves the HTTPS listener off at start, with a warning. Its one runtime reader, `load_shared_crew_config`, answers every
value as its default until Shared Crew is turned on in Feature Previews
(`shared_crew.preview`), and every help text says so; the listener fields
(`tailnet_direct`, `tailnet_direct_https_port`, `ssm`, `ssm_port`) are marked
`restart=True`; the section itself is not, since the admission service re-reads its limits
on use (`admission_gate.current_service`, at most every 5 seconds) and `hard_limits_on`
reads fresh, and `typing_idle_seconds` reaches a running lease registry through the
`dashboard.shared_crew.typing_idle_seconds` applier. `effective_limits`
resolves `0` (auto) values against a caller-supplied automatic Crew width and caps
per-person limits at the Crew's. Every switch that changes behaviour is off by
default. Defaults and meanings: [shared-crew.md](shared-crew.md) section 4, Defaults
and API.

## Pod sign-in (`pods.sign_in`)

`config/sections_pods.py` owns the section. `pods.sign_in` is `host` (the default),
`api_key` or `host_login`; any other value reads as `host`. No running gateway reads it: a pod's boot
reads it from the host's `config.json` through `build_config(read_config_document())`
under `run_with_data_home`, without the loader's write-back, so it carries no
`restart=True` mark. The Kiro API key it refers to is not a config value: it is
`POD_KIRO_API_KEY` in the data home's `.env`, the one member of
`loader_credentials.UNEXPORTED_CREDENTIAL_KEYS`, which `load_credentials` and
`apply_env_credential_changes` never write into `os.environ` (they remove it). `POST /api/pods/sign-in` writes the field
under the shared config lock, config first and `.env` second, and refuses with `locked`
or `local_override` when this build or `config.local.json` holds a `pods` key the
request writes, or with 409 `file_pending_review` while
`config.json` has an edit waiting for review. It writes only a value that changes: one already in effect is neither
written nor checked against an override. The writes run under `asyncio.shield`, so a
cancelled request still finishes them (or rolls config back) and writes its audit row.
A key a container launch set is neither replaced nor removed there
(`launch_key`). Settings ->
Advanced shows it read-only (`WHY_SIGN_IN`). What each mode does at boot:
[`pod/README.md`](../../../src/kiro_crew/pod/README.md), "Sign in with a Kiro API key".

## Connected computers (`dashboard.feature_previews.connected_computers`)

A feature preview in `FEATURE_PREVIEW_FLAGS` (`config/sections_dashboard.py`) that,
unlike most previews, has server behaviour. Default off; it turns on only for a literal
`true`, and an unreadable config reads as off (`connected_computers/flag.py`).
The shared `preview_on` reader first refuses a running Shared Crew preview
(`shared_crew.preview.preview_enabled`, imported lazily); a state read that raises
also keeps connected computers off, and `remote_refusal` names the shared-Crew
restriction before the ordinary disabled reason. It then passes the stored switches through
`edition_locks.feature_previews`: an LTS build reads this preview as off even
when its saved value is `true`. Shared Crews also read it as off, through the
same `flag.preview_on` authority, until remote-person ownership is checked.
This applies to the connector token-auth
exemption and route, admission checks, picker, local helpers and the config
watcher's old/new values. The stored configuration is unchanged. Each gateway
reads its OWN copy, so the remote gateway's switch can never turn the local machine's on, or
the other way round:

- **Remote side** (`remote_enabled`): this flag AND the existing Session Environments
  developer gate (`KIROCREW_DEV_MODE`, `session_environment.session_environments_enabled`).
  Off refuses the device list, the connector socket (with the preview off its path is
  unserved, as on a gateway without the feature: the dashboard gate, then the router's
  404, read from the live configuration by `flag.live_preview_on`; with the preview on but
  the developer gate missing, HTTP 503 `connected_computers_disabled`,
  `protocol.REMOTE_OFF_STATUS`, before the upgrade and before any state read, and
  `flag.remote_refusal` names `KIROCREW_DEV_MODE`; the local controller retries every
  unauthenticated answer, so switching the remote back on needs no re-share), SSH enrollment (`kirocrew connected-computer enroll --stdin`, which reads only this
  flag because an SSH session does not carry the gateway's environment: a gateway started
  without `KIROCREW_DEV_MODE` can therefore enroll a computer it then refuses to connect,
  and the remote-crew guide says to start it with that flag), the chat picker's computer
  rows and every session start on a computer. A chat already placed on a connected
  computer runs on this server when either switch is off, as before; its saved
  placement is kept for when both switches are enabled.
- **Local side** (`local_enabled`): this flag alone. Off refuses consent, describe, redeem,
  each connector `open` (and each data frame on an open channel), and the desktop host's
  share. Turning it on is the local opt-in; it grants nothing without native consent. No
  CLI verb shares a folder.
- **Always allowed while off**: revoke, remove, local Off, the local grant list and
  `forget --stdin`, because each one only narrows access.

The live watcher applies a change with no restart (`dashboard/server_runtime/config_watch.py`
calls `connected_computers.disable.apply` whenever `dashboard.feature_previews` is touched):
turning it off closes every connector socket this gateway serves (the tool server
stops; nothing is retried or fabricated) and revokes every active grant this machine holds (one remote revoke
queued per pair) and stops each connector with a bound. Turning it back on revokes any
share still saved (one an Off made while no gateway ran here left behind), then starts the
local controller; no revoked grant comes back. The gateway's shutdown stops connectors and
closes sockets but keeps grants and records. While the switch stays off none of this runs:
the hook returns before scheduling work, startup (`disable.start_if_enabled`) reads only the
live snapshot and creates no controller, and shutdown finds nothing to stop.
The frontend key is `mc-preview-connected-computers` (`website/src/utils/previewFlags.ts`).
For revocation, `flag.local_switch` returns unknown (`None`) if the loaded
configuration reports a degraded `dashboard` or `dashboard.feature_previews`
section in `_read_degraded_sections` (this load only), this read's unreadable base
or overlay flags, or the Shared Crew authority raises. The loader preserves the
existing sticky `degraded_sections` contract separately; manually constructed
snapshots without per-read metadata fall back to its relevant section names.
The live watcher carries per-read metadata when keeping last-valid values during
a torn read. Unrelated sticky section errors and historical whole-file markers do not
turn the preview off. The desktop watcher keeps watching and the config
hook schedules no revoke from an unknown new value. When the new value becomes
authoritative Off, the hook revokes even if the previous value was unknown.
An unchanged known-Off snapshot remains a no-op. Unknown-to-On recovery starts
reconciliation of the saved grants without the revoking off-to-on sweep.
`preview_on` and
`local_enabled` still read unknown as off for new work. The full preview decision
lives only in `local_switch`; `preview_on` is the exact `local_switch(cfg) is True`
projection, shared by every admission reader.
Feature Previews reuses the disabled Settings toggle with a short shared-Crew badge
in `descriptionBadge`, preserving the literal description for settings search,
reading the owner's running `active` state or the existing `shared_crew_preview`
capability for other viewers; it leaves the saved computer switch unchanged.

## Unknown keys are preserved on round-trip

`save()` re-emits the whole dataclass, so anything the running build does not
model is absent from what it writes. Two capture fields stop that from erasing
the operator's settings on an upgrade:

- `_extra_sections` holds unknown TOP-LEVEL sections (an edition-contributed
  section written by a companion), classified against `_KNOWN_CONFIG_SECTIONS`.
- `_extra_keys` holds unknown keys INSIDE a modelled section, `{section: {key:
  value}}`, captured by `resolution.capture_extra_section_keys`. Without it, a
  build that renamed or removed `<section>.<key>` erased the value on the next
  `save()` of any kind (a log-level change, adding a workspace, editing an
  agent), with no backup on that path. The capture names each distinct set of
  unmodelled keys once per process in a DEBUG line, because the gateway rebuilds
  the config several times a second from an unchanged file. It remembers at most
  256 sets, each as a fixed-size digest.

Both restore a key only when the emitted document LACKS it, so a captured copy
can never overwrite a live value or undo a deliberate deletion. `_extra_keys`
has two shapes: `{key: value}` for a dataclass-backed section, and
`{record_name: {key: value}}` for the maps of named records (`agents`,
`workspaces`, `memory_stores`), whose records are parsed field-by-field and
re-emitted with `asdict` and so lose unmodelled keys the same way a section
does. A record map nested inside a section, `slack.channels.<id>` (rebuilt from
`slack_channels` with `asdict`), takes the record shape under its dotted path:
`{"slack.channels": {<id>: {key: value}}}` (`_NESTED_RECORD_MAPS`). `hooks`
needs neither: it is emitted raw and round-trips whole. A record deleted in
memory stays deleted — restore fills into existing records only.

A top-level key the core does not model is captured into `_extra_sections` and
round-tripped, and by default also reported as `Config: unrecognized top-level
keys`. Five exclusions from that warning are named in code:

- `CONFIG_RESERVED_TOP_KEYS` in `resolution.py` (`meta`, retired keys) — stamped
  by `save()` itself or written by an older build; never parsed, never
  captured, dropped on the next save, never warned about.
- `validation._APP_OWNED_TOP_KEYS` — a section a built-in app reads
  from the file directly, declared in that app's own host grants, or in the
  frozen ones its pin row carries once its wheel copy is deleted
  (`config_top_keys`, read once at import through `apps.builtin_host_grants`;
  today Dev Fleet's `dev_fleet`, from its pin row, whose `dev_fleet.repo_path` the
  "no checkout found" banner prescribes). The core spells no member, so the set is
  empty when no builtin or pin row declares one. Captured and round-tripped like any unknown section,
  and NOT reported as unrecognized: the product told the operator to write it.
  Private to the warning that is its only consumer.
- `validation._CORE_OWNED_TOP_KEYS` (`voice_reply`, `connections`, `sel`) — a section this core
  reads but does not model as a field, written by the settings UI or by hand as the docs say. The settings UI persists it
  (`slack/interactions_modals.py`, `dashboard/chat_voice.py`) and the gateway reads it
  back on startup, and again on every live change under `voice_reply`, via
  `load_voice_reply_config` (`slack/handler_runtime/voice.py`,
  and read by `telegram/transport_dispatch.py`). Captured and round-tripped like any unknown
  section, and NOT reported as unrecognized because the product wrote it, or told the
  operator to.
  `connections` is the second member: the Settings → Connections & MCP OAuth app form writes
  `connections.oauth_clients.<slug>.client_id`
  (`dashboard/handlers/connections.py`), which
  `connections/oauth_clients.py` reads back, and
  `agent_materialization/mcp_aliases.py` reads `connections.tool_aliases`.
  `sel` is the third: the operator writes `sel.keep` by hand (the security event log's
  keep count, `configuration.md` "Security event log") and `sel_rotation._read_operator_keep`
  reads it in every process that trims the log.
  A separate set from `_APP_OWNED_TOP_KEYS` because the owner is core, not an
  app: it has no app to declare it through host grants.
- `validation._CORE_OWNED_TOP_LIST_KEYS` (`channel_presets`) — a key this core
  reads as a JSON list: the operator writes the channel preset list by hand
  (`persistent-agent-channels.md`) and `dashboard/handlers_channel.py::_load_presets`
  reads it back for `GET /api/channels/presets`. A separate set from
  `_CORE_OWNED_TOP_KEYS` because its reader keeps a list, not an object.
- `validation._CORE_WRITTEN_TOP_RECORD_KEYS` (`removedTools`) — a record this core
  writes for itself: `PUT /api/agent/config` (`dashboard/agent_admin/agent_config.py`)
  stores the shipped tools the person removed in the Agent Config tab. Captured
  and round-tripped like any unknown section, and NOT reported as unrecognized
  because the product wrote it. A separate set from `_CORE_OWNED_TOP_KEYS`, whose
  members each name a reader.

  Each of the last four sets exempts only the shape its reader (or, for the
  records, its writer) keeps — a JSON object, or a list for
  `_CORE_OWNED_TOP_LIST_KEYS` — so a value of another shape still warns.

A deprecated field is announced only when it holds something: `null` and an
empty map, list or string carry nothing to migrate, so `validation` stays
silent on them (`False` and `0` are chosen values and are still announced). It
is silent too on a field holding its own schema default (`_is_own_default`,
which never equates a bool with a number): that value behaves exactly as an
absent key, and the default-config writer serializes every field, so a config
Kiro Crew has just created carries `agent.provider: "acp"` and the
loader would otherwise warn about its own write on the first launch. A saved
`agent.kas_bundle` is not announced either (`_IGNORED_AND_SELF_WRITTEN`): it changes
nothing, and earlier builds wrote it themselves with an API key. For
each populated field, `validation` warns once per process for each distinct
`repr(value)`. It stores only a SHA-256 digest of that representation in the
warning registry, so configured credentials do not stay there as raw text. A
schema entry that is marked `deprecated=True` therefore accepts that an empty
value of its type gets no notice; a field for which `""` or `[]` is itself a
meaningful choice must not rely on the deprecation notice to surface that
value. `to_dict()` also omits `telegram.accounts` when the map is empty: the
field exists only so an operator's named-account tokens survive a save, and
writing back an empty default materialized a deprecated key into every config,
which every launch then warned about.

Both capture from the BASE view of the document, not the merged one. When
`config.local.json` shadows an unknown key that `config.json` also holds, a
capture of the merged value made `save()` emit the overlay's leaf, which the
overlay subtraction then removed — permanently deleting the base file's own value,
so removing the overlay later revealed nothing. The loader therefore records the
base copy of every top-level section the overlay touches (`_shadowed_base_sections`)
at the last moment both documents exist, and captures against that. `save()`
then emits the base value, the subtraction leaves it (it differs from the overlay
leaf), and the overlay still wins on the next load. The base copy rides in the
validated-data cache's sidecar (`ConfigCache.get_with_sidecar`) so a cache hit — where
the overlay is no longer in scope — captures exactly as the disk read did. A third
capture serves `config get` and `diagnose_settings` only (`KiroCrewConfig.to_dict` below).

A key is NOT captured when it is a field of the section's dataclass, starts with
an underscore, or appears in one of two explicit maps in `resolution.py`:

| map | why the key is excluded |
| --- | --- |
| `_SECTION_KEYS_EMITTED_ELSEWHERE` | `to_dict()` writes it from outside the section dataclass, either conditionally (`slack.channels`, `dm_activation`, `trusted_bot_ids` — absence is a deliberate deletion) or from the top-level object (`slack.observe_max_messages`, `observe_ttl_hours`). |
| `_SECTION_KEYS_DELIBERATELY_DROPPED` | The build chose not to round-trip it. The union of `_SECTION_KEYS_RENAMED` (`knowledge.auto_ingest_doc_links`: still read, so only `save()` drops it, writing the canonical spelling) and `_SECTION_KEYS_RETIRED` (the removed local-STT install paths, the retired `knowledge` folder-discovery keys, `agent.subagent_max_turns` — re-persisting them would keep offering a setting with nothing behind it). Every `update_config_locked` write to `config.json` also drops the RETIRED keys (`drop_retired_section_keys`), and with them the retired entries of a map-valued key in `_MAP_ENTRIES_RETIRED` (`dashboard.feature_previews.layout_harness`, `dashboard.feature_previews.dashboard_stale_wake` and `dashboard.feature_previews.dashboard_stale_fields`), so a raw edit such as `kirocrew config defaults --adopt` keeps the load-time warning's promise. Where a spec or the code says a writer touches only its own keys or installs a file whole (`config set --file`), a retired key, which nothing reads, is the exception. Only `update_config_locked` writes (and `save()`) drop them: `config.local.json`, and a `config.json` written any other way (for example a restore or settings import that copies the file in as it is, or the load-time write-back of a `config.json` outside the data home), keep them until the next such write. A retired key in `_RETIRED_SECTION_KEYS_WARNED` gets one load-time warning (`warn_retired_section_keys`) when its stored value is none of the defaults a build wrote for it, listed per key (`agent.subagent_max_turns`: 0, 100 and 1000; `dashboard.use_builtin_browser`: true; `dashboard.browser_view_port`: 0). A stored written default also warns if the acknowledgment for that key matches both its value and its type. |

A key the schema DOES model but validation rejected also stays dropped, because
re-emitting it would make the bad value permanent and re-warn on every load.

The failure direction is deliberate: forgetting an entry in
`_SECTION_KEYS_DELIBERATELY_DROPPED` preserves a key that could have been
dropped, which is cosmetic. The reverse is the data loss the mechanism exists to
prevent. `test_default_emitted_section_keys_are_all_recognized` guards
`_SECTION_KEYS_EMITTED_ELSEWHERE` against drift.

## APIs

### `KiroCrewConfig.load() -> KiroCrewConfig`
Loads config from disk. Merges `config.local.json` overlay if present.
Returns defaults if file is missing or invalid.

Schema validation runs on `config.schema_check`, an in-house Draft-07 checker
for the keywords `JSON_SCHEMA` uses (`type`, `properties`,
`additionalProperties`, `items`, `enum`, `maxLength`, `pattern`), so no process
imports `jsonschema` to load its config. It yields `jsonschema.Draft7Validator`'s
errors (keyword, path, message and order), which matters because
`validate_config_data` deletes a field per error while it walks them; it refuses
any keyword it does not implement when the validator is built.
`test_config_schema_check_parity.py` compares the two on random documents, so the
package still declares `jsonschema` as a dependency, as that reference.

**Hot-path cache.** `load()` is called per message / per request on several hot
paths. The expensive work — reading `config.json` (+ `config.local.json`),
`json.loads`, `_deep_merge`, and the full JSON Schema validation — is cached as
the validated, merged `data` dict, keyed on a fingerprint of both files
(`st_mtime_ns`, `st_size`, `st_mode`). On a cache miss, validation reuses one
validator per schema object (`validation._schema_validator`), so the fixed
schema is checked against its meta-schema once, not on every load. On a cache hit, `load()` still builds
**fresh dataclasses from a deep copy** (`user_json.copy_json_document`), so the many callers that mutate the
returned config in place (settings handlers, the write-back migration) never
corrupt the shared cache. The cache is mtime-keyed (not a blind TTL), so a
runtime edit is reflected on the next `load()`; `save()` also invalidates it
eagerly via `_invalidate_config_cache()`. The defaults-only path (neither file
present) is not cached, and neither is a load in which a present file could not
be READ whole (the `digestible` flag below is false). That second rule is what
keeps one transient read failure transient: with `config.local.json` present, a
base read that raised (a Windows sharing violation, an EIO) still yields an
overlay-only document, and caching it under the unchanged stat fingerprint made
every later load in the process serve the base settings at their defaults until
a file happened to change. A file whose bytes read fine but would not parse is a
stable fact about those bytes and is still cached. Pinned by
`test_config_overlay.py::TestConfigOverlayLoad::test_a_transient_base_read_failure_is_not_cached`.

**Derived-value memo** (`config/load_memo.py`). The cache above skips the read and
validation, but every `load()` still rebuilds each section dataclass with the GIL
held. A hot path that needs a field or two goes through `load_memo.memoized(name,
load, derive)`, passing the `KiroCrewConfig.load` its own module binds, which reuses
`derive(load())` while the config files' fingerprint and the cache's invalidation
generation are unchanged, and computes afresh whenever that loader is not the
class's own classmethod (a test double on the class or on the caller's binding). A derive that raises is not remembered, and neither is a value from a load
with no content digest: a present file that did not read whole falls back to
defaults under an unchanged fingerprint, so that answer must not outlive the fault
(the document cache declines it for the same reason). Only values derived from the
config files belong there. Users: the turn ceiling and the cancel-ack budget in
`dashboard.turn_dispatch` (read on the event loop at every turn dispatch), the
transport's prompt-timeout inputs in `acp.client_timeouts.resolve_prompt_timeout`
(the turn's own limit stays live), `skills.project_skills_enabled` in
`skill_trust`, and three reads gateway boot repeats: the effective half of the
builtin-app adoption markers (`apps.builtin_adoption_state.read_adoption_markers`,
asked once per builtin app), the operator's `registries` rows in
`apps.registry_pipeline.sources._effective_registries` (asked once per clone-host
check), and the app execution-grant fields (`agent.apps_allow_third_party`,
`apps_trusted`, `apps_trusted_repositories`, `apps_trusted_local`) behind every
decision in `apps.execution` (asked once per enabled app). Each hands every caller
its own copies. Pinned by `test_turn_path_memos.py`.
`work_preview.remote_dispatch` reads `work_ledger.remote_dispatch` through it too:
the work tool server asks on every `work_report`, and the gateway on every report,
ledger write, wake push and patrol tick. `apps.routes_static._ui_stream_timeout_secs`
reads `agent.apps_ui_stream_timeout_secs` through it for every app UI file the
`/apps/<app>/ui/` route streams.
`hook_scope._member_id_for` keeps the loaded config itself in it, because once a scoped
hook exists every tool call asks which bot its session belongs to: it only reads the
`agents` rows, never hands the object out, and reads the session's worker and
execution records afresh on every call, so a record written after a session's first
lookup is seen. Pinned by `test_hook_scope.py`.

**Content provenance on the cache entry.** Beside the `data` dict and its sidecar, each
cache entry carries a third fact: the digest of the bytes that data was parsed from.
`load_config_with_content_stamp()` returns a config together with that digest, and
`config_content_stamp()` reads the live files' digest on its own. The pair lets a caller
that holds a config across other I/O and later writes something derived from it tell
"my copy is still current" from "a save landed while I was working".

The digest must be bound **inside** the load, which is why it lives on the entry rather
than being read around the call. The fingerprint above is stat metadata, and a
replacement presenting the same `(st_mtime_ns, st_size, st_mode)` returns the earlier
cached object — so hashing the files on both sides of `load()` would pair the cached
data with foreign bytes and report a match. An entry carrying its own digest reports
the provenance of the data it holds: a hit answers for the bytes it was parsed from,
a miss for the bytes just read. A change to this cache that drops or re-derives the
digest therefore breaks exactly the case it exists for.

The digest is taken over the decoded document text — BOM stripped, newlines translated,
re-encoded as UTF-8 — not the raw file bytes, so a BOM or CRLF change alone does not
move it. `None` means only that no digest can be bound because a file could not be
read whole. A document that read whole but failed to parse still carries a digest;
whether its content is faithful is what `degraded_sections` reports. A caller must
treat `None` as unknown and
never as a match; two unknown provenances in particular are not equal. The member event
log is the current consumer: see `member-event-log.md` for how a roster read and the
startup sweep each refuse to correct the log from a config they cannot name.

**The load pipeline.** `load()` publishes what `_load_resolved` returns, and that
runs three stages in `config/loader_pipeline.py`, each callable on its own:

| Stage | Does | Never does |
|---|---|---|
| `read_config_document() -> ConfigDocument` | Draws the load-order ticket, takes one fingerprint stat pass of both files, and serves the cache entry that fingerprint names or reads, merges, repairs, validates, clamps and caches the document (a security clamp that fires records a SEL event; a repair that drops the `agents` value or an agents entry sets `agents_repaired`, which marks `agents` degraded for that load only and rides the cache entry, so a crewmate it drops does not read as deleted and a fixed file stops deferring the live appliers). Reports superseded defaults, and on a disk read decides which ones are adoptable and whether the legacy `skills.lazy_load` rewrite is due. | Raise for a missing, unreadable or malformed file, or write a config file. |
| `build_config(doc, config_cls=KiroCrewConfig) -> KiroCrewConfig` | Reads `doc` and the process-wide sticky set of degraded-section observations, and extends that set. Extracts and degrades every section, runs the section builders, assembles the config and captures unknown sections and keys from the base view. Applies the fail-closed overrides for what it finds degraded itself or the sticky set records: Temporary memory mode for a degraded dashboard section or file (a file this read could not open included, `doc.unread_marks`), and publish denial for a malformed narrowing. An unloaded document (neither file read) gives the field defaults plus the seeded default crew, with the project-skills off-switch an unreadable file leaves. | Any filesystem I/O, a read-stage repair (the agent off-switch coercion, validation, the security clamp), or the write-back. |
| `persist_write_back(cfg, doc)` | Returns at once for an unloaded document. Otherwise decides the pending migrations, seeds the default crew and `default_agent` into `cfg`, writes the delta under the lock, moves `cfg` to each confirmed adoption, records the `connections_ui` marker, and drops the cache when an adoption did not land. | Read or write `config.json` for an upgrade on the event loop (below), write after a load that degraded a section, create `config.json` (a home with only `config.local.json` keeps a crew the load seeds in memory), or raise. |

**An upgrade is written only off the event loop.** Many loads run on the loop, and a write
keeps the version it replaces, which lists a folder. There `_persist_config_migration` returns
before it reads or writes a file, and the load gives the upgraded values from memory: the
workspaces, the seeded crew and `default_agent`, the plain-session template,
`verify_with_slack` and `connections_ui`. `skills.lazy_load` and a default adopted on its own keep the stored value there
until a load in a thread has written the change, because memory follows only a confirmed
write. The first load of every command runs before its loop starts, and the gateway's own is in a
thread. A load that could not write, on the loop or because another writer held the lock,
has `live.reread_on_next_tick` make the watcher load again within one poll interval, also when no
file changes, until the upgrade is written.

A `ConfigDocument` carries what the read tells the later stages: the ticket, the
path, `data`, whether a file `loaded`, the content digest, `base_unreadable`, the
overlay's `base_shadow` and `overlay_keys` (its top-level keys, kept on a cache hit
too), the `overlay` as read, the `adoptable` defaults and the
`legacy_lazy_stamp`; the one other input of the build is the process-wide sticky
degraded set. `data` is the read stage's output, not raw file content: the
overlay is merged, the read-stage repairs are applied (a quoted `"false"` on an
agent off-switch reads as `false`; an unreadable source leaves
`skills.project_skills_enabled` off), and the document is validated and clamped.
Any other boolean field holding a quoted boolean (`"false"`, `"on"`, `"1"`) is
still refused and reads as its default; its type-mismatch warning adds that a
quoted boolean is ignored and should be written without quotes.
When nothing loaded it is `{}` or carries only that project-skills marker. A cache
hit carries no adoption and no stamp, because a load that did not read the base
must not decide one. A document is single-use: building normalizes `data` in
place. Tests build one in memory, holding what the read stage would produce, and
call `build_config` with no config file on disk.

**Section construction.** Compound section constructors run in small private
helpers: `config/section_builders.py` holds 31 of them and `config/loader_builders.py`
keeps the agent, session, telemetry and dashboard ones (see the Overview); the
loader facade re-exports all of them. This bounds each construction frame instead of
putting every field expression in one large traced resolver frame. The helpers
preserve field evaluation order, coercion and section-local assignment
expressions. Each call creates fresh dataclasses and mutable defaults; no resolved
configuration or permission value is cached by a helper. Store admission and
workflow identity checks still run at every existing call site.

**Defaults come from the DTO fields.** A builder reads its section through
`sections.SectionReader(DTO, data)`. `get(key)` returns the stored value, `None`
included, or the default declared on the DTO's field when the section omits the
key. `read(key, coerce, *bounds, **options)` calls
`coerce(value, default, *bounds, **options)`, so a `_safe_*` coercer falls back to
that same default. The extra arguments are the coercer's bounds: when a stored
value comes back different from the unbounded coercion, the read logs a WARNING
naming the DTO, the key, the stored value and the value used. `load()` runs the
builders on every call, so each DTO, key and value warns once per disk read of the
config files (`_REPORTED_CLAMPS`, cleared by `read_config_document` beside the
validation that warns on the same read). A builder states a floor or ceiling as
`read`'s bounds rather than as a `max()` or `min()` around the read or a clamp in the
DTO's `__post_init__`, so the warning covers it. A coercer that clamps on its own
passes `unclamped=`, the same reading without its clamp, and the read compares
against that instead: `_clamp_compact_wait_secs`, `_title_refresh_every_turns` and the
one `_crew_autocompact_pct` reads with (each keeps `0` as "use the default"), and the
one for `knowledge.extraction_pool_size`. `_clamp_security_bounds` reports the fields
it lists before the builders run, so those reach their builders in range, and
`_load_background_hold_secs` logs its own clamp. `_history_idle_hours`,
`_work_ledger_max_depth`, `_load_background_hold_secs`, `_load_idle_exempt_keys`,
`_jira_custom_field_list`, `_relay_viewer_targets`, `coerce_runtime_ceiling`,
`_tailscale_config_from`, `shared_crew_config_from`, the `github_hosts`,
`bitbucket_server_hosts` and `gerrit_hosts` coercers, `coerce_child_env_defaults`,
`coerce_agent_env`, `_read_skip_permissions`, `_validated_stt_custom_sha256`,
`_validated_stt_custom_path`, `_validate_tracking_channels`,
`_validate_allowed_users`, `_validate_telegram_activation` and the checks in
`SkillsConfig`, `SessionSummaryConfig`, `InstancesConfig` and `TelemetryConfig`'s
`__post_init__` log their own fallback, floor, clamp or refusal through
`_warn_agent_field_once`, the `agent` coercers' warn-once set, which the same disk read
clears. So do `_coerced_section`'s notice that a whole section is not a JSON object, the
loader's checks of `publish.allowed_destinations`, `workspaces`, the `memory_stores`
names and `default_memory_store`, and its notice that a degraded load skips the
write-back. Readers the build calls from outside the section owners use the same set,
each on its own logger: `resolve_selected_backend` (an `agent.acp_backend` that is not
selectable), `coerce_spec_pins`, `coerce_branch_prefix` (`agent.member_branch_prefix`),
`coerce_project_profiles` and the `session_environments` `load_*` readers.
`resolve_selected_backend`, `coerce_spec_pins` and the `session_environments` readers
also run outside a load (a run-time backend pick, an `AgentConfig` built directly, a
dashboard config write), and the set covers those calls too: a line already logged
since the last disk read is not logged again, and a line with different text is.
A channel's `soft_threshold_pct`/`hard_threshold_pct` report through `read` as well,
the soft read bounded by the hard value (`_threshold_pair`); the `agent` start widths
(`session_start_concurrency` and its two siblings) through `read`'s bounds; and
`messaging.idle_reset_minutes` and `daily_reset_hour` through `unclamped=`, as does
`slack.observe_ttl_hours` (`_observe_ttl_hours`): at least 0, and a value too large to
count in seconds (above about 4.99e304, where the gateway's `int(hours * 3600)` would
raise) loads as the default, 168. A WhatsApp
group's `cooldown_s` is a list entry, not a key, so `_coerce_whatsapp_groups` calls the
same report, `_report_clamp`, keyed by the entry's index (`groups[0].cooldown_s`). A `default_factory` field gives
a fresh value on each read, and a key with no field raises `KeyError`. A DTO's own
`__post_init__`, `from_raw` or `from_dict`, and a reader a builder calls (the MCP
stub-override reader `_resolve_stub_overrides`, `_tailscale_config_from`,
`_read_skip_permissions`, the STT validators and the like), read a fallback that
is the field's default from the field as well: through a `SectionReader` of their
own; through
`fields.field_default(DTO, name)`, which `SectionReader.default` reads through too,
so the rule has one implementation, and which serves a normalizer or single-value
reader with no section mapping to wrap, in `sections` and in the section owners
(which cannot import `sections`); or through the class attribute that holds a
plain default (`DecisionProviderConfig`). Two fallbacks are the exceptions:
`monitoring.max_runtime_secs` and an unrecognised `stt.model` are coerced in
modules the config package imports (`monitoring.limits.coerce_runtime_ceiling`,
`stt.models.resolve`), which cannot import the DTO at module scope, so a
malformed value falls back to `DEFAULT_RUNTIME_CEILING_SECS` or
`stt.models.DEFAULT_MODEL`, the constants the fields' defaults name.

A few readers keep a value of their own that equals the field's default, because
their rule is about the value rather than the default. Apart from the MCP
stub-roster migration (the last item), an omitted key still reads the field; only
a present value the reader cannot use takes the reader's value:

- The empty container or string that a type guard, a shape coercer or a
  fail-closed check returns (`_safe_list`, `_safe_dict`, the id, host,
  link-pattern and session-folder coercers, the Telegram-account parser and the
  Jira-auth row filter, `_safe_color`, `_safe_avatar`, and the effort, bot-name and
  refusal-fallback sanitizers among them), so a malformed `slack.trusted_bot_ids`
  trusts no bot and a malformed `mcp.extra_path_dirs` adds no directory.
- A narrowing or safe value that holds whatever the default is: `mention` for an
  invalid `slack.channels.<id>.activation`, `true` for a non-boolean
  `dashboard.tailscale.bind_refresh_chains`, `false` for a non-boolean
  `slack.show_in_session_list` (a malformed value reads as the default, which
  keeps Slack conversations out of the list), `node` for an unrecognised
  `dashboard.tailscale.pin_scope`, `443` for a `dashboard.tailscale.https_port`
  that is not an integer from 1 to 65535 (with one logged warning, never clamped),
  `auto` for an unknown `agent.jail`, `false` for
  a present non-boolean `agent.dangerously_skip_permissions` (never a grant),
  `per-channel-peer` for an unknown `messaging.dm_scope` (never one session for
  two people's DMs).
- `None` for an out-of-domain `resource_limits` value, and `local` for a retired
  `stt.provider` (the recogniser that user already had).
- The sentinel a clamp lands on, among them automatic for a negative
  `instances.warm_set_cap`; disabled for an out-of-range
  `messaging.daily_reset_hour` and a negative `messaging.idle_reset_minutes` or
  `skills.max_triggered`; and no pruning or cap for a negative
  `telemetry.retention_days` or `max_total_mb`.
- The MCP stub-roster migration (`_resolve_stub_roster`), which reproduces the
  stub set a legacy install was running, whatever the field defaults are. When
  `mcp_gateway` omits `stub_servers`, it reads an omitted or non-boolean `enabled`
  as off and the roster as empty, and with `enabled: true` an omitted
  `poolable_servers` as an empty roster. `_resolve_stub_base` layers
  `MANAGED_STUB_FOLLOWERS` on top of that roster whenever `kirocrew-core` is
  stubbed; `_resolve_stub_servers` applies `stub_overrides` to that base, then
  drops every server `mcp_gateway.cwd_use` answers `uses_cwd` (read by
  `_resolve_cwd_use`). Neither
  the base nor the followers are ever written back to `stub_servers`.
  `mcp_gateway.cwd_use_launch` (read by `_resolve_cwd_use_launch`) records the declared command+args hashes a `not_used` answer was given for; `effective_cwd_answer` reads that answer as unanswered when the name now declares a different launch, and keeps it when no binding exists or the launch cannot be read. The runtime routed set ignores it.

This list describes the build stage. Values that the read stage's schema
validation rejects never reach it. The deliberate departures, all unchanged by the
reader:

- An omitted key that does not read the field default:
  - `agent.sandbox_allow_unsandboxed_exec` folds in the platform default
    (`unsandboxed_exec_platform_default`), except while a present config file
    could not be read: that file may hold the declaration, so it reads `false`.
  - `agent.kas_bundle` is ignored: every KAS spawn runs Kiro Crew's own engine
    ([acp-client](acp-client.md)). It reads `False` when omitted and the saved
    value otherwise, so `save()` writes back what the user saved and never
    rewrites it; the loader logs once that a saved value is ignored.
  - `agent.kas_api_key_sign_in` reads `true` when omitted ([kas-auth](kas-auth.md)),
    and a written `false` turns the key off, so a whole-document save must not
    write the field; a `false` a 0.17.0-rc.3 or older release wrote is removed once on load
    (`superseded_defaults`, `auto_adopt`, bounded by the file's writer stamp).

  `save()` strips these three keys while undeclared
  (`strip_undeclared_resolved_defaults`), so Kiro Crew never writes one the user
  did not save.
  - `session.pool_size` reads `DEFAULT_POOL_SIZE` at call time, a patched seam.
  - An external registry entry that omits `branch` keeps the legacy `mainline`.
  - `dashboard.import_onboarded` and `dashboard.privacy_acked` fall back to
    `dashboard.onboarded` when omitted or malformed (`dashboard.privacy_ack_version`
    deliberately does not: it reads 0 so an existing user with recording on sees
    a changed Privacy notice once; the theme routes report it as current while
    recording is off, so an opted-out user is not asked again),
  - `telemetry.enabled` reads `false` when omitted and `telemetry.beacon_enabled`
    is written `false` (the heartbeat-off rule; see `metrics.md`), and
    `dashboard.model_picker_configured` is inferred from
    `model_picker_hidden_models`.
- A built value that is not the bare dataclass's although the default is:
  `agent.member_acp_backend` passes the selectable-backend gate, and an empty
  `workspaces` or `memory_stores` table gains a `default` entry. While the
  dashboard section or the whole file is degraded, or was observed degraded,
  `dashboard.default_memory_mode` builds `temporary` whatever the section holds:
  `build_config`'s fail-closed override, applied before the reader runs.
- A malformed value that does not fall back to the field default:
  - `overnight_update` reads as off, and `skills.project_skills_enabled` and
    `mcp.honour_auto_approve` honour only a real `true`.
  - An unknown `stt.provider` reads as `off`, an unrecognised
    `dashboard.default_memory_mode` as `temporary`, and an invalid
    `slack.dm_activation` or `telegram.forum_activation` as `mention`: each
    narrows instead.
  - A `telemetry.beacon_endpoint` that is not a usable `https://` URL is cleared,
    which turns the beacon off.
  - `dashboard.loop_stall_exit_after_secs` reads as `LOOP_STALL_EXIT_AFTER_DEFAULT`
    rather than automatic, and `instances.connect_timeout_secs` /
    `mint_timeout_secs` as the transport constants. Validation removes a value of
    the wrong type at these keys and at `mcp.honour_auto_approve`, so through
    `load()` they read their field default.
  - The read stage reads a present non-boolean `overnight_update` as off
    (`fields._coerce_bool`) and a present non-boolean `agent.session_control`,
    `agent.member_dispatch`, `agent.crew_panel`, `agent.kas_persist_mcp_sign_in`,
    `agent.kas_api_key_sign_in`, `agent.kas_repair_kiro_cli_extract` or
    `skills.project_skills_enabled` as `false` before validation can remove it, and
    resolves `stt.provider` and
    `dashboard.default_memory_mode` by the builders' rules, so those keys load as
    above.

`test_config_load_pipeline.py` builds every section from an empty one and compares
each field with the bare dataclass, allowing two declared exceptions: the
platform-resolved `agent.sandbox_allow_unsandboxed_exec` and
`agent.member_acp_backend` (the seeded `workspaces` / `memory_stores` entries are
not part of that comparison). It also checks the inline entry reads and pins the
registry branch, the pool-size seam and the platform fold-in. The top-level reads
use `KiroCrewConfig`'s own field defaults even when `load()` builds a subclass.
`test_config_load_pipeline_field_defaults.py` loads a value of the wrong type for
every section field outside the declared exceptions above and the fields another
suite owns, through the read and build stages, allowing only the read-stage repairs
above; pins what each malformed-value departure builds and loads; and moves field
defaults to show that the builders, the DTO normalizers and the shared readers
follow the field, and that a value a reader keeps of its own, or either constant
above, does not.

### `KiroCrewConfig._resolve_agent_model() -> str`
Reads model from installed agent config (`~/.kiro/agents/kirocrew.json`),
falling back to the bundled `config_package_dir()/defaults.json` (i.e.
`src/kiro_crew/config/defaults.json`), then `DEFAULT_MODEL`.

### `KiroCrewConfig._resolve_named_agent_model(agent, agents_dir=None) -> str`
Returns a named agent's own kiro `model` field, or `""` if none. Used by
`SessionManager.get_or_create` so an explicit global `agent.model` ranks *below*
a per-agent model pin (per-agent pin > global default). Reads only the kiro
`model` slot. `agents_dir` is a dependency-injection seam for tests; defaults to
`kiro_agents_dir()`.

Reads the `agent_discovery.parsed_agent_specs` snapshot (stat-signature
revalidated, the same cache behind `agent_skill_globs`) rather than re-parsing
every spec per call. It runs synchronously on the event loop from the provider
factory — every session start and every background recycle — and a per-call
scan of a ~125-file agents directory was ~125 `realpath` calls plus twice as many
`is_sensitive_path` round trips through the two-worker `mc-pathres` pool; with
the skill scanner's bulk traffic on the same pool those waits queued and their
sum crossed the loop-stall watchdog (eight of eight dumps on the reporting host).
On-loop calls read only the cached snapshot dict and schedule at most one
in-flight revalidation per directory on `mc-discovery`; every `scandir`, stat
and parse stays on that worker. A snapshot that holds rows is served as it
stands, whether or not it names the agent, so a changed directory answers from
the previous rows until the refresh lands. An EMPTY snapshot on the loop (nothing
published yet, or just cleared) is `""` -- no pin -- and is NOT answered from the
named agent's own file: a spec read, however bounded, is filesystem IO on the
event loop, which the `no-blocking-call-on-event-loop` rule forbids regardless of
size. The one caller that resolves a pin against a cold snapshot is the persistent
background session (`_bg`, agent `kirocrew-lite`), created by `_ensure_background`
at gateway start before the first refresh lands; it is async, so it awaits
`agent_discovery.warm_agent_specs()` (labels `ensure_background`/`unknown`) before
the provider factory runs -- the same shape `warm_project_agent_names()` gives the
per-turn project resolver (see `resolve_agent_bindings` below) -- and the factory's
unchanged lookup then finds warm rows, so `_bg` is created on its own pin instead
of `agent.model` for the gateway's lifetime. The warm-up is one awaited
`parsed_agent_specs` parse on `mc-discovery`, no polling and no retry; it never
raises (a failed warm-up costs that session the cold answer), and a
`clear_list_agents_cache()` landing during the parse keeps its rows unpublished
(the generation guard), so the lookup then degrades to the cold answer exactly as
a concurrent agent write does today. A warm worker revalidation costs one
`scandir` and no parses, whereas off-loop callers revalidate and parse inline.
JSON-first
precedence for two live specs of different stems declaring one name is kept by
a stable sort on suffix, and any failure to import, walk or parse is `""`, never
an exception into model resolution.

### `kiro_agents_dir() -> Path` (`config/paths.py`)
Leaf helper returning `~/.kiro/agents` — the **user-level** scope. Lives in the leaf
module so the loader owners (and `_resolve_named_agent_model`'s `agents_dir` DI seam) can
locate installed agent JSONs without importing `kiro_crew.agent` — which imports
`config.loader` and would create an import cycle.

Deliberately **single-valued**: it is the WRITE target as well as a read scope
(`bridges._register_agents` and `agent.rebuild_agent_config` both write here), so it
is never widened into a search path.

A third writer is the side chat's derived read-only spec,
`dashboard/side_readonly_spec.publish_readonly_spec`: `<agent>--readonly.json` (or
`<agent>--readonly-<8 hex of the project path>.json` for a project-scope base, so two
checkouts declaring the same agent never contend for one file), the active agent's
spec with every backend-side grant emptied (`allowedTools: []`, no
`mcpServers.*.autoApprove`, no `toolsSettings.*.allowed*`/`trusted*`/`auto*`,
`includeMcpJson: false`, `autoAllowReadonly: false`, an empty KAS `permissions`) and
the lifecycle `hooks` removed, regenerated from the base spec on every side turn and
written atomically only when its content changed. It is a runtime resource, never
hand-edited (an edit is overwritten on the next turn), and it lives HERE because
kiro-cli discovers selectable agents from nowhere else: this directory and the
session's `<project>/.kiro/agents`, at process start (`acp/runtime.py`). The project
scope is the user's checkout, which Kiro Crew does not write into, so the user-level
registry is the only publishable location. The derived spec declares its own `name`
so no two files declare the base agent's name (`agent.agent_spec_path` refuses that
ambiguity), and its `description` starts with the owner marker
`Kiro Crew derived read-only spec`: the writer refuses — never overwrites — a file at
the derived path without that marker, and refuses to publish at all when another
spec (project scope, or a second user-scope file) declares the derived name, because
kiro-cli would load that one instead. See `side.md`.

### `project_agents_dir(project_dir)` / `project_kiro_dir(project_dir)` (`config/paths.py`)
The **project** scope, read-only: `<project>/.kiro/agents` (kiro-cli's own workspace
agents dir) and `<project>/.kiro` (which holds Kiro Crew's older
`*.agent-spec.json` convention). kiro-cli resolves `--agent` against
`$PWD/.kiro/agents` before the user-level dir with **no upward walk**, and Kiro Crew
spawns kiro-cli with the session's project directory as its cwd, so this is exactly
the directory the backend searches for that session.

Only `.kiro/agents/*.json` is **dispatchable**: kiro-cli does not read
`*.agent-spec.json`, so `agent_discovery.project_agent_files()` excludes it unless
the caller opts in with `include_legacy=True` (only the Slack handler does, for its
own pre-existing listing/resolution). Offering a legacy-only name on a dispatch
surface would have it accepted by the picker and by `spawn_run`, then fail at
`session/set_mode`.

### `resolve_agent_bindings(config, agent_name=None, project_dir=None) -> ResolvedBindings`
Resolves the workspace, memory store and **kiro agent** a session runs under.
Resolution order:

1. `agent_name` is a key in `config.agents` (and the stated namespace is not
   `template`) — use that alias's bindings: template, workspace, memory store
   and model pin.
2. otherwise a **template session**: `default_workspace`, Global Memory
   V1 (`DEFAULT_MEMORY_STORE`), no Bot model pin, `resolved_alias` empty,
   `selection_kind="template"`. The template dispatched is `agent_name` when it
   is a **materialized kiro agent config** — a `*.json` under `~/.kiro/agents/`
   or, when `project_dir` is given, under `<project>/.kiro/agents/` — whose
   **declared `name`** matches (the filename stem only when the config declares
   no name); `kiro-cli agent list` enumerates agents by declared name, so a
   namespaced filename stem such as `mochi--mochi` is NOT a name kiro-cli can
   resolve and must not be treated as dispatchable. Otherwise it is the
   **default template**, `default_template(config)` = `agent.default_agent` or
   `kirocrew`, which always counts as resolved. A non-empty name that matched
   neither reports `requested_resolved=False`.

A plain session — no `agent_name` — is rung 2 with the default template. It is
never the `default` Bot: `config.default_agent` names the roster's default
Bot and is not read here, so that row's workspace, store and model pin stay
its own. There is no "first available alias" fallback.

Before plain sessions were template sessions they ran the template of the
roster default's row (the top-level `default_agent`), and an upgraded document
holds that template only there: the reserved `default` Bot bound to a
template of its own (`default` → `default-2`), a template a ★ enrolled as an
alias, or an existing Bot the ★ pointed at because it already ran the
chosen template. The write-back carries it into `agent.default_agent` once
(`MIGRATE_STAR_DEFAULT_TEMPLATE`, predicate `migration.star_default_template_due`)
when `agent.default_agent` is unset (any stored value, `kirocrew` included, is a
choice the ★ or `config set` already made), the top-level `default_agent` names
a row, and that row's template is not `kirocrew`: the load sets
`agent.default_agent` to that `kiro_agent` (through `dispatch_kiro_agent`) in
memory at once and in `config.json` under the write lock, re-detected there like
every other delta. Only the template is carried, whatever the row is called: its
folder, store and model pin stay the Bot's own, so a plain session runs
that template on the default workspace and Global memory with no Bot model
pin, and a Bot with a store of its own keeps it for its DM thread and
explicit picks. The row and the roster default are left alone. Once per
document: the predicate is false on a `config.json` whose
`meta.lastTouchedVersion` names 0.10.0 or later (its pre-releases included), the
first line where plain sessions run `agent.default_agent`. An LTS build reads
any readable stamp so, since its own releases are numbered from 0.1.0 and all
have that rule. Every gateway start restamps the file (the refresh keeps the old
stamp while `config.json` alone makes the carry due), so a later change to the
roster default's row (a private copy that a capabilities save or a fork binds,
another template, another roster default) is that Bot's own and never becomes
the plain-session template. An absent or unreadable stamp does not stop the
carry. A writer that restamps the file before the carry lands ends it. A
template that only `config.local.json` puts on the roster default's row (a row
only it has, or a `kiro_agent` it sets on a `config.json` row) is carried in
memory only: it never reaches `config.json` and the refresh does not hold for
it, so the first gateway start's restamp ends it in that run. A pre-rule
document an LTS build opens first is not carried. Once the field holds any
value the predicate is false
too, and the ★ writes the field directly, so resetting it to `kirocrew` is never
undone by a later
load. A roster default this load seeded (to `default`, or the first-alias
fallback) is carried like a stored one: it is the row plain sessions read, and
once stored it is indistinguishable from a pick. The
overlay wins where it supplies the field, so the seed is skipped there. The warm
pool resolves a blank `session.pool_agent` through the same path as a plain
session (`pool_kiro_agent`), never through the alias table, so an
`agent.default_agent` that spells a Bot alias binding another template
prewarms what the session runs.

**Two "default agent" settings, two things.** `config.default_agent` (top-level)
is a MATE alias — a key of `config.agents` — naming the roster's default
Bot: the **Default** badge on the Bots page, its DM thread, and the
row the mate-delete guard keeps. No agent-less dispatch path reads it.
`PUT /api/config/default-agent` writes it for `agent_kind: "member"` (or a bare
Bot alias) and writes `agent.default_agent` for `agent_kind: "template"`.
`config.agent.default_agent` is a TEMPLATE name — what a plain chat, a CLI
chat, a warm-pool process, or an agent-less schedule runs when nothing names
one, and the runtime's own `kirocrew` when unset. The Custom agents tab reads
that choice through `GET /api/config/default-agent` (see
[learn-cron-dashboard](learn-cron-dashboard.md)). Its body is
`{default_agent, default_template, default_template_stamp, overridden, override_path?}`:
`default_agent` is the roster's default Bot alias; `default_template` is
the effective template, including the managed-template fallback when a stored
spec is gone; `default_template_stamp` is the name an agent-less slot is
stamped with, that template as its spec declares it (resolved off the event
loop, as the create's own stamp is), which differs when `agent.default_agent`
spells a file stem; `overridden` says whether `config.local.json` pins
`agent.default_agent`; and the absolute `override_path` appears only for the
owner so an open read cannot disclose the owner's home-directory path. The
picker writes the template through `PUT /api/config/default-agent` with
`{agent, agent_kind: "template"}`, implemented by
[agent_admin/default_agent.py](../../../src/kiro_crew/dashboard/agent_admin/default_agent.py).
The template roster reports the setting as a `used_by` reference of kind
`default`; the writer accepts only an installed GLOBAL template, never a
Bot's private copy, a background-only runtime spec, an app's materialized
agent, or a name the browser mask would hide.

`selection_kind="template"` restricts an existing conversation to the materialized
template namespace even if discovery has imported a same-named member.
`selection_kind="member"` requires the configured alias instead of falling back
to a same-named template. Both still report an unavailable explicit selection
through `requested_resolved=False`; neither flag authorizes member memory.
Dashboard callers obtain this choice from the canonical session execution record
described in [session](session.md#agent-selection-provenance).
The session resolver rejects a different agent name when a execution record
exists. Live provider switches publish their validated template choice before
history changes; ordinary resolution cannot replace provenance from metadata.

The materialized half of rung 2 exists because an app's agents are materialized
into `~/.kiro/agents/` by `bridges._register_agents` under a namespaced FILENAME
(`<app>--<agent>.json`) while the config inside keeps the app's own bare `name`,
and **nothing adds them to `config.agents`** — that mapping is authored by setup /
the user. Without it an app-bound session fell through to the default template
while the slot still advertised the requested name, with none of the app's MCP
tools. It is deliberately wider than app agents: **any** parseable config in those
directories dispatches with default bindings, because they *are* the kiro-cli
agent registry and narrowing to app-registered names would require provenance
they do not record.

`project_dir` must be the directory the session actually runs in (the same value
passed as the kiro-cli cwd).

**Neither scope touches the filesystem on the event loop.** The user-level scope is
served from the process-wide materialized snapshot (refreshed off-loop by the
writer); the project scope differs per session, so it is served by
`agent_discovery.project_agent_names()` — a per-project name set revalidated by a
stat-only signature, so a repeat scan costs two `scandir` walks rather than
re-reading every spec. `_project_declares_agent` splits on whether a loop is running:
off-loop it scans, on-loop it reads `cached_project_agent_names()`, which performs
**no syscalls at all** and reports "not declared" on a cold cache so the caller falls
back — exactly as the cold-snapshot user-level path does. Bounding the file *count*
is not the same guarantee as bounding *latency*: this runs on every turn of a
project-bound session, so a network or otherwise slow checkout would become a
recurring gateway stall the loop-stall watchdog blames on chat.

Async callers therefore **warm the cache before resolving**:
`agent_discovery.warm_project_agent_names()` runs the scan on
`executors.discovery_executor()` (the pool `/api/agents/installed` uses), after which
the on-loop read is a hit. The turn's admission phase (`_turn_admit`, in
`dashboard/chat_turn/turn_admission.py`) and the side-turn handler both do this.

`subagent._validate_agent` cannot warm — `spawn()` is synchronous and already on the
loop — so it reads the project scope from `cached_project_agent_names()` only. A
project agent is accepted once that project's cache is warm (any session that
resolved bindings for it has warmed it); a cold cache reports the name unknown, which
is fail-closed and matches that function's existing rule of refusing an unknown name
rather than silently running the default. Widening its pre-existing user-level scan to
a second directory instead would stall the gateway.

`slack/handler._resolve_agent_name` runs on the loop too, so it prefilters on the
**filename** and reads at most the one matching spec — resolving every spec's declared
name would stall Slack on a checkout with many agents.

Dashboard turns and eager allocation offload binding resolution and capture the
canonical execution record before provider work. Learned database availability
is checked by memory operations, not by persona/template admission. Their
`resolve_session_agent_bindings` wrapper converts a resolver's `StopIteration`
into an explicit unavailable-selection error before it crosses the worker
Future: asyncio cannot deliver `StopIteration` through that boundary.

`ResolvedBindings` additionally reports `requested_resolved` (whether the
requested name was honored — False means the default answered) and
`resolved_alias` (the alias key whose bindings were used). `selection_kind`
records whether the explicit selection was a template or member. Callers
persisting a member name use `resolved_alias`, never its `kiro_agent`; dashboard
template conversations retain their requested name together with their recorded
selection namespace so later alias discovery cannot change the selection.
The session resolver also captures `selection_revision` before resolving:
an empty string observes no execution record, while `None` means the caller
did not make an observation. Automatic publication checks that revision under
the writer lock before replacing a record. This transient field guards
publication. The execution record also persists a unique publication revision to
distinguish repeated selections during compare-and-set; neither revision grants
memory access.

#### App-slot cold-snapshot self-heal & fail-loud (`dashboard/chat_turn/turn_admission._turn_admit`)
The one-turn cold fallback above is acceptable for an ordinary session (the next
turn self-heals), but it is **not** acceptable for an **app-owned** slot
(`slot._app` truthy — an App-Kit slot bound to an app's own kiro agent, e.g.
`my-app-agent`). An app agent is never in `config.agents` and is resolvable
*only* through the materialized snapshot, so a cold on-loop read makes
`resolve_agent_bindings` fall back to the default agent with
`requested_resolved=False`. The result is silent: the slot still advertises the
requested name while the generic default agent answers **with none of the app's
MCP tools and no error**, leaving the app unusable until a gateway restart happens
to re-warm the snapshot. `_turn_admit` therefore guards the resolve, strictly behind
`slot._app and not bindings.requested_resolved` (zero extra work / I/O on the
common hot path — an agent that resolved). The first rescan step also
runs for a named non-app slot that did not resolve: the snapshot may lack a spec
written by hand or by kiro-cli after it warmed, or one a scan could not read. If
the re-resolve still misses, that turn fails with `memory_unavailable`. The
refresh's memo makes a miss with nothing new on disk a listing and a stat per
spec.

1. **Self-heal (two escalating steps).** First, **rescan** the snapshot **off the
   loop** with the same pattern the gateway boot uses (`dashboard/server_runtime/app_platform.py`) —
   `await loop.run_in_executor(subprocess_executor(), refresh_materialized_agents)`
   (`refresh_materialized_agents` never raises, so awaiting it via the executor is
   safe) — then **re-resolve once**. This recovers an app slot whose spec is on
   disk but whose snapshot was simply not yet warmed on this loop. If the
   re-resolve *still* misses, the spec was never materialized even though the
   source is intact, so **re-register this app's resources from source** —
   `await loop.run_in_executor(subprocess_executor(), register_app, slot._app)`
   (`register_app`, `apps/bridges_register.py`, registers the app's MCP servers BEFORE its
   agents and publishes the snapshot synchronously; imported via a **local** import
   inside the function to avoid the top-level `apps`↔`dashboard` cycle, mirroring
   `apps/backend_runtime/startup.py`'s local import of `reconcile_enabled_app_resources`. `register_app`
   is used rather than the narrower `refresh_app_agents` because a never-materialized
   app also has unregistered MCP servers, and re-materializing only the agent would
   inline an empty server map — recreating an agent whose own `@<app>:<server>` tool
   refs dangle, i.e. it dispatches but its tools never mount. `register_app` already
   honors the execution-admission gate, and the recovery call is additionally gated
   on `is_app_enabled(slot._app)` held under `app_lifecycle_lock(slot._app)`, so a
   concurrent disable/uninstall cannot race recovery into reactivating a
   deregistered agent — a disabled app simply falls through to the fail-loud) —
   then **re-resolve again** and use the fresh bindings. A recovery-step failure
   only logs a warning; it costs nothing beyond the fail-loud below.
2. **Fail-loud.** If the slot is app-owned and *still* unresolved after the
   from-source re-registration, `_run_chat` does **not** run the default agent. It
   raises `_AppAgentNotLoaded` (naming `slot.agent`, e.g. *"The app agent
   'my-app-agent' isn't loaded yet — try again in a moment, or restart the
   gateway"*) which a dedicated `except` arm beside the terminal turn-error
   handlers (`_on_app_agent_not_loaded`, `chat_turn/app_agent_binding.py`) surfaces
   as a normal `error` card (no `record_failure` — nothing ran). The raise happens
   *before* `get_or_create`, while no session lock is held, so the standard
   `finally` teardown runs without ever creating a session or dispatching an agent.

A chat create, an agent switch and an MCP `session_create`
(`dashboard/chat_api/slot_create.py`, `dashboard/chat_api/agent_switch.py`,
`dashboard/session_control_parts/session_create.py`) refuse a template name that
did not resolve too, and a name-first pick (no `agent_kind`) is refused or stored
unresolved. Before that, each pick that is not `agent_kind: "member"` awaits
`rescan_before_refusal()` (`config/loader_snapshots.py`): one off-loop
`refresh_materialized_agents` on `discovery_executor()`, then one re-resolve. That
finds a spec written outside the in-process writers (by hand, by kiro-cli) after
the snapshot warmed, and one the first scan in a process could not read. A member
pick never rescans: members come from the config the handler loaded. The
refresh's memo makes a miss with nothing moved on disk a listing of the agents
directories and a stat per spec (a revision it cannot prove scans, as a catalog
fetch does), and a failed scan leaves the refusal in place.

The paths that run an agent a chat already holds refresh once the same way
before refusing a name that did not resolve, then resolve again: a thread reply
(`dashboard/chat_threads.py`) awaits `rescan_before_refusal()`, and kiro-cli's own
agent switch inside a turn (`session_agent_selection.record_provider_agent_switch`)
and the Crew Mode migration's target check (`dashboard/crew_mode_migration.py`
`_usable`) call `refresh_materialized_agents` inline, as both already run off the
loop.

The eager-spawn pre-warm path mirrors the **self-heal** step (rescan →
re-register-from-source) only (so the speculative session bakes in the app's own
agent rather than the default, which a first real turn would otherwise have to
discard); the **fail-loud** lives on the real turn alone, since the eager path is
best-effort and tears itself down on any miss.

**Failed background starts back off, then stop.** The signals that schedule an
eager spawn (focus, reconnect, slot create, reset) recur, so a slot whose agent
cannot start would spawn and tear down a fresh process tree on each one. After a
failed background start, `schedule_eager_spawn` skips every signal for a backoff
window: 10s after the first failure, 20s after the second. Nothing is queued for
later, and the first signal after the window starts normally. (The window doubles
up to a 300s ceiling, which only a larger cap would reach.) After 3 failures in a row (`_EAGER_SPAWN_FAILURE_CAP`),
background starts for that slot stay **off until a start succeeds or the gateway
restarts**. `schedule_eager_spawn` refuses the slot, and the stop is logged once
at ERROR and posted once as an error row in the chat (a policy-blocked start,
below, posts none). The row's last-error text
is redacted and bounded to 500 characters. The user's next message still starts
the agent, and its success clears the count. The count lives only on the
in-memory `_ChatSlot`, so a gateway restart starts it at zero.

Only a failure of the agent start itself counts: an exception from the session
allocation in `_spawn_admitted_prefetch`, other than a shutdown
(`SessionClosingError`), a key being ended (`SessionEndingError`), a
speculative-resume refusal, or a capability refusal raised before any process ran
(`CapabilityError`, or a `CapabilityStartupError` code in
`_PRE_SPAWN_CAPABILITY_CODES`). A failed pending-reset consume, binding or
selection write, or admission step spawned no agent and is logged without
counting. A start Windows policy refused (`AcpSpawnBlocked`, read by its
`windows_spawn_blocked` tag) goes to the cap at its first failure, logged at ERROR
and with no stop row of its own: every retry meets the same policy, and the user's next
message shows the policy card itself. A start refused because an update removed the
install the gateway runs from (`AcpInstallRemoved`, read by its `install_removed` tag)
goes to the cap the same way. A start that got no answer from Kiro (`KasStartHung`, read
by its `kiro_gave_no_answer` tag) counts none, since a slow line is no broken agent: the
next one waits for the first window, 10s, each time. One whose engine
could not be ended is counted, where that shows before the start is over, also while a claim waits. Pinned by
`test/test_eager_spawn_start_backoff.py`.

`register_app` (`apps/bridges_register.py`) backs the from-source recovery with a **visible
error**: when a manifest declares agents but `_register_agents` materializes none
(source missing or unreadable) it appends a `"registered 0 of N declared
agent(s)"` entry to `result.errors` — which the boot reconcile in
`vet_enabled_apps` logs as "completed with errors", instead of returning a silent 0-agent success; a partial
registration (some but not all) logs a warning.

### Materialized-agent snapshot (`config/loader_snapshots.py`)
Rung 2's membership test is a process-global `frozenset` — a pure in-memory lookup
with **no filesystem I/O, not even a stat**. It is reached on every turn of an
app-bound session from the gateway event loop (`_run_chat` →
`resolve_agent_bindings`), where a directory scan would stall chat, WebSocket and
heartbeat processing (`no-blocking-call-on-event-loop`).

The snapshot is only ever rebuilt off-loop:

- `refresh_materialized_agents()` — full rescan; **must** run off-loop. Reads each
  config through `hooks.safe_read_file`, so a symlink planted in that
  user-writable directory cannot make a boot refresh read a protected file;
  refused paths are skipped. The read passes `canonical_gate=True`: off the loop
  each spec's resolved path and opened descriptor are judged inline, so a refresh
  sends no resolution to the `mc-pathres` pool, where the bounded gate costs
  about 8 per spec. A stem is trusted only after the file parses as a
  JSON object. A scan that skipped a spec is **incomplete**: the installed
  snapshot keeps the names and stem mappings the previous snapshot held for the
  skipped files (their stem, or the name that stem mapped to), because those
  files are still on disk, and drops everything else the scan no longer sees. A
  failed directory listing keeps the whole previous user-level snapshot. An
  incomplete scan never heals the default agent. `materialized_snapshot_complete()`
  reads the flag, in memory. It returns `True` when its snapshot was installed or
  the installed one was reused, `False` when the scan raised or a later refresh
  had already landed.
- The refresh skips its scan while nothing it reads has moved, for every caller.
  Under one reentrant flight lock it pins both agents directories with
  `agents_dir_revision` (a directory that does not exist has the revision of an
  empty one) plus the publish count, and reuses the installed snapshot while that
  key and the snapshot's refresh ticket still match what its own scan recorded. A
  scan is recorded only when the key was the same before and after it and every
  spec it skipped did not parse, in either directory: the same bytes fail the
  same way, while a failed read or listing can pass a moment later. So one
  unparseable spec keeps the memo on, and a transient failure is read again. A
  key `agents_dir_revision` cannot prove (a symlinked spec, more than 64 entries
  or 8 MiB younger than 2 s, on Windows more than 256 MiB of specs, since there
  every entry is pinned on a digest of its bytes) scans every time. An entry it
  must hash but cannot is logged at WARNING, naming the folder and the
  entry, once until that folder next yields a revision; a spent byte budget is
  not logged. Callers whose inputs
  keep moving scan one after another; readers of the snapshot never wait on the
  flight lock. The key read before a scan is the revision every memo and
  snapshot share (`agent_discovery.shared_agents_dir_revision`): inside an
  `agents_dir_revision_scope` (one resolve that reads a directory more than
  once: the KAS spec resolve, the crewmate worker-spec verdict, a person's-turn
  project-hooks check) the directory is walked once per resolve; outside a
  scope every lookup walks. The scope is keyed on the in-process spec
  generation, so a `clear_list_agents_cache()` is seen at once; any other write
  is seen by the next resolve. On Windows, where a walk reads every spec's bytes,
  the key read before a scan reuses the latest walk's revision for 0.5 s
  (`agent_discovery.recent_agents_dir_revision`) while the spec generation is the
  same, no entry was younger than 2 s at that walk, and the listing's names,
  mtimes and sizes still match it, so a hit opens no spec; a same-size rewrite
  with its mtime set back is seen when the window ends. The key read after a scan is always a fresh walk
  (`fresh_agents_dir_revision`), so a write during the scan is never memoized.
  A reuse heals like a scan, outside the lock, and the agent-catalog
  fetch (`dashboard/handlers/agent_catalog.py`) calls the refresh once and then
  heals for the owner over a complete snapshot. `_MATERIALIZED_SCAN_COUNTS`
  counts reuses and scans, and a declined record is logged once per key.
- `schedule_materialized_agents_refresh()` — safe from anywhere: offloads to the
  default executor when a loop is running, refreshes inline when not.
- `publish_materialized_agents(names)` — pure set union, no I/O, so it is safe on
  the loop. `_register_agents` publishes what it just wrote **before** scheduling
  the rescan, so a slot created before the rescan lands still resolves.
- `_register_agents` / `_deregister_agents` schedule a rescan around their writes
  (unconditionally on the register side: a call that writes nothing may follow a
  prune, and only a rescan drops a name that is gone from disk).

Two guards keep concurrent updates coherent, each with a test that fails when it
is disabled: a **generation counter** bumped by every publish (a scan that globbed
before a write unions rather than replacing, so it cannot erase a just-published
name), and a **monotonic ticket** taken when a refresh starts (a completed scan is
discarded if a refresh that started later already applied, so an older view
finishing second cannot resurrect a deleted agent). A lookup with no snapshot yet
builds one lazily **only** in a synchronous context; on a running loop it falls
back for that turn rather than block.

#### Default-agent healer

`reset_dangling_default_agent` points `default_agent` back at the shipped
`default` crew when the template the current default binds has been REMOVED — an
earlier landed snapshot in this process let it dispatch and the current one does
not. It runs through `refresh_materialized_agents(heal_default=True)` after a
complete scan, and on every owner agent-catalog fetch over a complete snapshot
(`dashboard/handlers/agent_catalog.py`), whether or not that fetch rescanned,
because it reads inputs the catalog's stamp does not cover (`config.local.json`,
the edition's agents, the alias workspace's `.kiro/agents`); the removal evidence is bounded
(`_MATERIALIZED_SEEN_MAX`, 4096 names). It declines on any uncertainty: an unreadable
or degraded config, a missing `default` alias, a default already `default`, a
template the edition still supplies, or a template the row's workspace
`.kiro/agents` still declares. The write is the default-agent PUT's own locked
read-modify-write, and every condition is re-derived inside the lock, so a PUT that
repointed the default in the window wins. The alias row itself is left alone.

### Effective-agent report (`resolve_effective_agent`)
`resolve_agent_bindings` stores the REQUESTED agent verbatim and only logs when
nothing dispatches it, because rewriting the stored name was destructive: the
resolution behind the rewrite can be momentarily stale while the overwrite is
permanent. `resolve_effective_agent(agent_name, project_dir)` is the
non-destructive other half — it names the agent that will actually answer, and
`""` for "nothing to report". The name it reports is the one the runtime
resolver binds an unhonored request to: the **default template**
(`default_template(config)`, published in the alias snapshot at load), never a
Bot alias — a plain or unhonored session is a template session on the
default workspace and Global memory, so a marker naming the `default` Bot
would advertise a store and a model pin the session does not use.

Three properties, all pinned by tests:

- **No filesystem I/O**, for the same reason rung 2 has none: it is called from
  `_ChatSlot.to_dict()` for every slots frame on the event loop. It reads only the
  materialized snapshot, the alias snapshot published by `KiroCrewConfig.load()`
  (`publish_agent_alias_snapshot`), and `cached_project_agent_names` — never a
  scan, stat or config re-read.
- **Fails closed to `""`.** A cold alias snapshot, a cold materialized snapshot
  and a cold project cache all report no divergence. A false "your agent was
  substituted" marker sends the user chasing a substitution that never happened,
  so silence during a boot window is the correct answer, not a guess.
- **Agrees with `resolve_agent_bindings`.** The alias snapshot's fallback slot is
  `default_template(config)`, so the marker and the runtime name the same
  template; the template's own name and every Bot alias report `""`.

Consumers: the sidebar's session-row marker, and `mochi`'s `ensureSlot`, which
refuses to send into a slot whose effective agent is someone else.

Known follow-up: the snapshot makes this module a second home for agent
discovery beside `apps/registry`.

### `KiroCrewConfig.create_provider_factory() -> Callable`
Returns a factory for LLMProvider instances. Resolves `"auto"` model
before creating the provider.

### `KiroCrewConfig.to_dict(*, live=False) -> dict`
Serializes config to the JSON structure used by `config.json`. Uses `_configured_port`
(the file value) instead of `dashboard_port` (which may be overridden by `KIROCREW_PORT`
env var) to avoid clobbering the saved port on write-back. `live=True`, which `config get`
and `diagnose_settings` pass, reports the unmodelled keys whose readers merge
`config.local.json` (`resolution.OVERLAY_READ_UNMODELLED_KEYS`) as they load, not as
`config.json`'s copy `save()` writes back; other unmodelled keys are read from `config.json`.

### `KiroCrewConfig.save() -> None`
Writes current config to `~/.kiro/crew/config.json` via `to_dict()`, through
`write_config_atomically()` (see below). Invalidates the `load()` validated-data
cache so the next load reflects the write immediately.

It **fails closed** and writes nothing (raises `ConfigReadError`) in two cases:

- The instance was built by a load that found `config.json` present but
  unparseable (`_base_unreadable`). Such a snapshot holds defaults rather than
  the user's settings, and that holds even if the file has been repaired since.
- `config.json` exists now and does not parse (read through
  `read_config_for_update()` under the same lock).

It also writes nothing and raises `ConfigWriteRefused` when `config.json` exists and
this object was not read from one, and when the write would remove every Bot or every
named memory store (`config/bot_loss.py`).

A missing file is still created, which is what the create-default callers rely
on.

**No dashboard module calls it.** A dashboard writer publishes the keys it owns
through `run_config_write(update_config_locked, config_path(), mutate=...)`.
`test_config_save_locking.py::TestNoDashboardModuleSavesTheWholeConfig` pins
that over `src/kiro_crew/dashboard`, matching a `.save` REFERENCE handed to an
offloader as well as a call, with an empty baseline. The workspace display PUT
(`PUT /api/config/theme`), which the SPA sends on its own at boot when a defaults
load reports `onboarded=false`, validates the whole body first (a 400 writes nothing), writes only the named
`dashboard.*` keys (skipping the write when they already hold those values),
answers an unreadable file with `500 {"code": "config_unreadable"}` and the bytes
untouched, and builds its response from a fresh load.

`run_config_write` holds the loop-side config lock until its worker thread is done,
through `run_to_completion`: a cancelled caller keeps waiting, and the cancellation is
re-raised afterwards. Its worker is the executor's future (`run_in_executor` with the
caller's context), not a task, so a loop teardown (`asyncio.run` cancelling every task
after a second Ctrl-C) cancels only the caller: the caller ends once the write is done,
a write still queued behind a busy executor still runs, and nothing re-awaits a
cancelled task forever. Pinned by `test/test_run_config_write_loop_teardown.py`.

### Partial config updates: `read_config_for_update()` / `write_config_atomically()`

Many callers do not hold a whole `KiroCrewConfig` — they flip one toggle
(`overnight_update`), persist one channel, or seed one default. That shape is a
**read the whole file → mutate one key → write it all back** cycle, and both
halves of it are data-loss-prone. These two helpers are the required primitives
for it; do not hand-roll the cycle.

**`read_config_for_update(path=None) -> dict` fails CLOSED.** The natural
`try: json.loads(...) except Exception: data = {}` is a bug in this shape,
because the `{}` fallback is indistinguishable from "the user has no settings" —
so the write-back replaces a fully populated config with a single-key one, every
setting the user ever chose is gone, and the endpoint still reports success. So:
an **absent** file returns `{}` (a genuine empty starting point), while an
unreadable or non-JSON-object file raises **`ConfigReadError`**. The read retries
the Windows sharing-violation window (`atomic_write.retry_read_sharing_window`), as
the loader's read does, so a file another process holds open for a moment is read,
not reported unreadable. Callers must let that abort the update; leaving the existing file untouched always beats
overwriting it with defaults. `ConfigReadError` deliberately does **not** inherit
from `OSError`/`ValueError`, so a pre-existing broad `except OSError` around the
write cannot swallow it and resume the clobbering path.

The read fails for mundane reasons, most commonly a **torn read**: a
truncate-then-write config writer leaves a window in which a concurrent reader
observes a half-written file. The window is small, which is exactly what made the
resulting loss so hard to reproduce — it presented as "all my settings reset
themselves".

The voice settings PUT (`PUT /api/voice/config`) persists through
`run_config_write(update_config_locked, ...)`, merging only the keys the request
named into the existing `voice_reply` block, BEFORE it applies them to the live
voice config, so a refused write (`500 config_corrupt` on an unreadable file,
`500 config_write_failed` on an `OSError`) leaves both the file and the running
setting as they were and the panel rolls its optimistic update back.
`test_config_rmw_preserves_settings.py::TestNoRawOpenWriteOfConfig` keeps the
shape out: it fails on `open(p, <writing mode>)` or `p.open(<writing mode>)`
where `p` is `config_path()` / `config_local_path()` or a name bound to one,
with an empty baseline.

**`write_config_atomically(path, data, *, fsync=False)` is atomic AND
mode-preserving.** Atomic (tmp+rename) so no reader ever sees a partial file —
this is what closes the torn-read window for everyone else. Mode-preserving
because tmp+rename creates a NEW inode, so the umask default (typically `0644`)
would silently replace an operator's tightened `0600`; `config.json` can hold
inline credentials, so a settings write must never widen who can read it. An
existing file's mode carries over, minus group/other access when the file is inside the
data home (see security.md "Data Home File Modes"); a newly created one is owner-only. On
Windows it also applies a real owner-only DACL via
`platform_compat.restrict_to_owner` (`restrict_on_error="warn"`, so a DACL that
cannot be applied warns rather than making the config unwritable).

**Off the event loop the file is synced before the rename**, so a power cut leaves the old
or the new file and never an empty one. On the loop it is not, because a slow disk would
stall every chat; `fsync=True` syncs there too. The writers of the other files whose loss
stops chats or loses a person's work follow the same rule (`fsync=not on_event_loop()`):
`agent_model_state.json`, `mcp.json`, agent specs, skills, memory files and lessons. Caches,
markers and UI preferences are written without a sync
(`test_state_files_survive_power_cut.py`).

**On POSIX it records the inode it is about to publish** for `config.json` and
`config.local.json` under the data home (`config/write_provenance.py`,
`staging_hook`, passed to `atomic_write` as `on_staged`), read off the staged file's
descriptor before the rename, in `<data_home>/config-provenance/published`. A Linux sandbox
seals both files and pins them against the identity its pre-spawn pass saw; the
record is how the launcher tells this function's own rename from a substituted
file (security.md, the pin's recreation table). A record that cannot be written is removed before the save goes
ahead, so the pin refuses as it always did; when it can be neither written nor removed, the
save itself is refused rather than leave an older file vouched for.

The DACL is applied in-process through `advapi32` (measured at 0.24 ms per
write), so it costs nothing that matters inside async request
handlers and `save()` (`no-blocking-call-on-event-loop`), and `config.json` --
which can hold inline provider tokens -- does not inherit its parent's DACL.

**Mode preservation is POSIX-only.** `atomic_write`'s `mode` routes through
`fchmod_safe`, a documented no-op on Windows, where access is carried by the DACL
instead. The two guarantees therefore do not collide -- they apply on different
platforms -- which is why the writer branches on `IS_POSIX` rather than passing
both to `atomic_write`, which refuses `restrict_to_owner=True` alongside a wider
explicit `mode`. The three mode/symlink tests in
`test_config_rmw_preserves_settings.py` are `skipif(not IS_POSIX)` for this reason;
its Windows counterpart asserts the DACL by reading the descriptor back, and the
data-loss and AST-guard tests are platform-independent and run everywhere.

**Symlinks are followed, not replaced.** `os.replace` renames over the link
itself, so a symlinked `config.json` would become a regular file and its target
would go stale — the `write_text` this replaced followed the link. The target is
resolved before the stat and the write, so symlinking the config into a dotfiles
repo keeps working.

**Atomicity is not serialization.** `write_config_atomically()` guarantees a
reader never sees a partial file; it does NOT itself serialize a read-modify-write
against another process. The lock that does is `_config_write_lock()` in
`config/loader_document.py`: an advisory lock on the `<path>.lock` sidecar, held
by `update_config_locked()` for the whole read-modify-write and by
`KiroCrewConfig.save`, so two writers (the CLI and the gateway, say) cannot land
between each other's read and write. `TestEveryConfigWriterIsLocked` in
`test/test_config_rmw_preserves_settings.py` keeps every direct
`write_config_atomically(config_path())` caller on that path. A `save` is still
a whole-document publish, so a stale snapshot saved after a locked update
overwrites it: the lock fixes interleaving, not staleness. In-process dashboard
handlers additionally take `_get_config_lock()`, which serializes same-loop
callers only.

One deliberate exception: the interactive `kirocrew config set --local` path
overwrites a corrupt `config.local.json` (one it cannot read is left as it is)
rather than failing closed — the user
typed an explicit command and sees the result on stdout. Pinned by
`test_config_overlay.py::TestCliConfigSetLocal`.

### `config_dir() -> Path`
Returns `~/.kiro/crew/` (nested under kiro-cli's `~/.kiro/` base). Overridden by
`KIROCREW_HOME` env var (refuses system directories like `/`, `/usr`, `/System`,
`/etc`, and on Windows a system folder itself such as `C:\Windows` or
`C:\ProgramData`). It creates the selected home and, on the default path,
refreshes the recovery breadcrumb; it never reads or migrates a leftover
`~/.kirocrew` tree.
Inside `run_with_data_home(home, ...)` it returns *home* on that thread (see above).

### `config_path() -> Path`
Returns `~/.kiro/crew/config.json` (or `$KIROCREW_HOME/config.json` if overridden).

### Agent Bookkeeping Sidecar (`agent_model_state.json`)

A `publish` receipt on a destination entry records the owning member, original
private template and internal source/target digests plus the pinned Parent
identity. It is saved before binding publication and retained after completion
so a same-name retry can distinguish its own publish from an occupied name.
Finalization removes only `private_to` and `forked_from`; model bookkeeping and
the receipt survive. Receipts contain no transport bodies and never appear in
agent specs or API responses. See [crew-mode](crew-mode.md#owner-reviewed-capability-inheritance).

Explicit capability enrollment adds a `capabilities` object to the private
agent's existing sidecar entry, never to its harness JSON. It records schema
version 1, one pinned Parent descriptor, accepted Parent rows, explicit local
operations, the catalog URI snapshot and the saved materialization digest.
`pending` means publication has not been verified; `saved` verifies disk state
only. Neither means a provider loaded that version. Capability responses expose
runtime `status`, `saved_revision`, `sessions` and an optional `error_code`;
Parent errors live in `template.error_code`. There is no duplicate `warnings`
array or constant `runtime.apply_mode`; adoption still requires a new runtime.
Rows expose `managed` for transport ownership, not constant `editable` or
`locked_reason` metadata; managed-server Enabled remains supported.
Schema-v1 reads require
all capability section maps and validate accepted row values and persisted
`set`/`remove` overrides. Present null intent, missing sections and malformed
rows fail closed; they are never dropped or interpreted as legacy mode. The
owner API returns its bounded unavailable response without exposing source
bytes. The pinned Parent requires string name, scope, source, path and project
fields; an empty project remains valid. Optional catalog, revision, materialization
and ordinary-field bookkeeping remain optional, but present values are checked
before a consumer can use them. Publish receipts use the same Parent check;
explicit null receipts are corrupt, not absent. Known MCP transport fields are
checked before accepted or local rows
can be materialized, including string-list contents, string-valued environment
and header maps, boolean `disabled`, and positive finite `timeout`. The same
field validator runs on source transports and editor sets. Source metadata and
policy-only entries remain intact; native `oauth.oauthScopes` arrays are valid
in persisted source rows. The editor's narrower request allowlist and managed
or app transport ownership checks still apply separately. A corrupt persisted
transport refuses cold allocation before reconciliation can publish a new
spec or change a member binding. The owner API and resolver contract is
documented in [crew-mode](crew-mode.md#owner-reviewed-capability-inheritance).

Selected `accept_parent` rows must be genuine pending Parent changes in each
member's pre-operation snapshot. An explicit `inherit` in the same request may
advance that row to the current Parent (including removal) without invalidating
its selected acceptance. `inherit` also works without selected acceptance;
acceptance alone preserves local values and removal overrides. Missing or
unchanged selections still refuse with `parent_change_missing`, including when
paired with `inherit`. Batch acceptance validates every selected member before
publication; local operations apply only to the primary member, and unselected
rows and peers gain no new approvals. Stale revisions and all Parent identity,
managed transport, wildcard and ambient MCP exclusion checks remain enforced.

Capability GET, preview and PUT projections mask every non-empty environment
and header value and native `oauth.clientSecret`, regardless of length or
recognizable token prefix. Credential-bearing argument options are also masked,
including split values (`--api-key VALUE`) and inline values (`--token=VALUE`).
Complete `NAME=VALUE` argument elements also identify credentials when NAME is
an environment-variable identifier with a credential suffix, including assignments
passed after `-e` or `--env`. Values may be short and contain further `=` characters.
A bare name without `=` never consumes the following argument. The whole original
assignment is masked and retained byte for byte, without parsing a shell command.
Native OAuth edits and selected connections retain nested `oauthScopes` lists;
the shared transport validator still requires every scope to be a string.
The basic-auth forms `-u user:password`, `-uuser:password`, `--user user:password`
and `--user=user:password` are masked when the value contains a colon, including
an empty username or password.
No other short aliases or arbitrary positional credentials are inferred, and
option detection stops at `--`. A bare `-u` or a colon-free value stays visible;
another program's colon-bearing `-u` value may be conservatively masked.
Known credential copies in the same transport's strings, argument arrays and
nested metadata are masked too, without changing map/list shapes or rewriting
unrelated rows. Empty credential values remain empty. The original secret stays
on disk; a whole-transport edit retains it only through the existing signed
preview and revision-bound `retain_paths` pointer (for example `/oauth/clientSecret`
or `/args/1`) paired with `[REDACTED]`. An inline option is retained as its entire
original argument, byte for byte. A stale revision or a path to a
non-masked/non-scalar leaf still refuses without writing. Legacy reset and
publish routes also bound
strict capability and publish-receipt reads: unreadable or malformed state
returns `503 capabilities_unavailable` before any mutation. Absent intent and
absent receipts still fall through to legacy handling; owner checks remain
before these reads. Legacy PATCH and binding changes use the same bounded
`503 capabilities_unavailable` response for strict-read failures; an enrolled
legacy write remains a 409 conflict. PATCH checks both the actual file stem and
the declared name, regardless of which spelling resolved the request. It repeats
both checks using the fresh read under the existing spec lock before model
bookkeeping or spec writes, retaining the spec-then-sidecar lock order. A late
binding-check failure preserves the old binding. Legacy publish
may already have staged a private destination at that point and runs its existing
reference-aware rollback; this is rollback, not a claim that no writes occurred.

Each pending generation records only its own `materialized` digest. Failed spec
publication leaves the old generation's bytes intact; a failed final receipt can
be completed without minting another generation. Startup still refuses pending
state until reconciliation succeeds.

With ambient MCP loading enabled (`includeMcpJson` true or absent), resolved
removals of servers, tools or approval entries refuse with
`global_mcp_exclusion_unrepresentable` before publication. The check compares
the saved and final projected rows, so Parent reconciliation, selected acceptance,
per-item inheritance and whole reset cannot bypass the explicit-remove guard.
A final projection with `includeMcpJson: false` can represent these removals.
Under ambient loading an `@server` entry in `allowedTools` whose server the spec
does not declare is kept, because the global `mcp.json` can serve that server;
with `includeMcpJson: false` such an entry is dropped. An entry naming a server
the spec declares `disabled` is dropped in both cases.

Sidecar reads are capped at 8 MiB and require a single-link regular file.
Mutators refuse unreadable state instead of replacing it with an empty map.
The stable sidecar lock refuses non-regular/multiply-linked handles and uses
no-follow opening where supported. Writes use owner-restricted atomic replace.
Capability publication takes the config lock, spec lock and sidecar lock in
that order. Config loading and catalog preparation happen before that hold;
locked publication rechecks the relevant bindings, sources and intent.
Base and config.local locks are acquired in that order before the spec and
sidecar locks. A local member keeps its binding delta in config.local; a
multi-member batch spanning layers commits one overlay delta atomically.
Public capability versions are random identifiers tied to the saved internal
materialization digest, never the digest of secret-bearing source bytes.

Kiro Crew tracks two pieces of per-agent state that are **not** part of the
kiro-cli agent schema: `model_managed` (whether an agent's `model` tracks the
shipped default or is a frozen user pick) and `cc_model` (a per-agent Claude
Code model). kiro-cli validates `~/.kiro/agents/*.json` with serde
`deny_unknown_fields` and rejects the *entire* spec on any unknown key, then
silently falls back to the default agent (`--agent <name>` resolves to default
with only a stderr "no agent with name X found" line). To keep every spec
schema-valid, this state lives in a Kiro Crew-owned sidecar
`~/.kiro/crew/agent_model_state.json` (honoring `KIROCREW_HOME`), keyed by agent
name:

```json
{
  "kirocrew":           {"model_managed": true},
  "kirocrew-heartbeat": {"cc_model": "claude-sonnet-4.6"}
}
```

- Read/written via `kiro_crew/agent_state.py` (atomic, lock-guarded near-leaf
  module: stdlib + `config.paths` + `atomic_write` + `unchanged_file` only). A write whose bytes
  already sit in the file (this user's, mode `0600`, one link) is skipped, and
  `begin_managed_write` records no pending digest for bytes that reproduce the
  finalized one, so a rebuild that changes nothing keeps the file's inode. The
  sandbox pins this file for every spawn and refuses one whose pinned file was
  replaced (security.md, the recreation table).
- `build_agent_config()` is pure (writes no spec key); `rebuild_agent_config()`
  seeds managed-state on a fresh/clean install (never clobbering a frozen pick).
- `_refresh_dynamic_fields()` sources managed-state from the sidecar and strips
  any stray `model_managed`/`cc_model` from the spec (steady-state self-heal).
  A **managed** spec's `model` is set on every refresh to the one in the
  operator's `agent.json` (`"auto"` there counts; a fork skips this step), else to the shipped default,
  else to the `"auto"` sentinel — left as-is only while `agent.json` or the
  sidecar cannot be read. That is what makes the global `agent.model` reversible: the global is
  propagated into the spec when it is a concrete pick, and because a spec pin
  outranks the global in `resolve_effective_model`, returning the global to
  `"auto"` must take the pin back off or `"auto"` is unreachable from the
  configuration surface. The propagated global is read from `config.json` with
  `config.local.json` merged over it (`read_merged_config_files`), as the loader
  reads it, so a default model the overlay sets reaches the spec and a base pin
  the overlay replaced does not. Ownership decides who may clear: `model_managed=false`
  (an explicit user pick) and an **absent** sidecar entry (legacy status, owner
  unknown) both keep their pin untouched. Once a spec write publishes the
  concrete global over a legacy-status spec, `rebuild_agent_config` claims it
  (`model_managed=true`, set only when the entry holds no flag, under the
  sidecar lock), since the published value is the propagation's; a failed
  write claims nothing and an explicit pick is never claimed.
- `migrate_agent_specs()` runs at startup (top of `rebuild_agent_config`): lifts
  the keys out of every `~/.kiro/agents/*.json` into the sidecar and removes
  them (idempotent), fixing installs polluted by older builds. It asks each spec first
  whether it holds one of the keys (`spec_rebuild_memo.holds_none_of`, a no-follow read of a
  regular file that rewrites nothing), and only a spec that does, or that could not be read
  that way, goes through the full path screen and the rewrite.
- The dashboard model PATCH writes the sidecar, never the spec; agent DELETE
  prunes the sidecar entry.
- `agent_state.lift_and_strip_bookkeeping()` is the single shared
  implementation of the lift/strip/no-clobber rule above (with a type guard —
  a non-`bool` `model_managed` or non-`str` `cc_model` is stripped but never
  lifted, since coercing it could silently flip its meaning). Every spec writer
  calls it — among them the dashboard's whole-config `PUT /api/agent/config`
  handler, the per-agent `PATCH /api/agents/detail/{name}` handler,
  `migrate_agent_specs()` and `_refresh_dynamic_fields()`; the function's callers
  are the authoritative list — so none of them can drift from the others.

Note: Kiro Crew uses KiroACP (kiro-cli) only — the deleted `claude_code` provider
was the sole reader of spec `cc_model`, so `cc_model` is now dead config. The
lite/heartbeat installers still write it to the sidecar (harmless bookkeeping)
purely to keep the kiro spec schema-clean; nothing in the fork resolves it.

**Invariant:** `~/.kiro/agents/*.json` must contain only kiro-cli schema keys at
all times — after install, refresh, and any dashboard edit — or kiro-cli drops
the agent and silently falls back to default.

## Monitoring runtime policy

`monitoring.max_runtime_secs` is the finite wall-clock ceiling shared by monitor
MCP tools and API mutations; it is checked when a budget is written, never
against a persisted record on load. It defaults to 604800
seconds; an operator may set up to 2592000 (30 days). Invalid config
values fall back to the shipped ceiling, and `coerce_runtime_ceiling` logs a
warning naming the rejected value and the fallback whenever a configured value
is replaced (an unset key is the ordinary default and is silent). Validation
errors quote the ceiling with a duration gloss, `(7 days)` for the default.
`monitoring.limits` reads the live
snapshot (or the loader in standalone MCP processes). Raising or lowering the
ceiling does not change existing budgets, creation times, deadlines, active
state or the generic four-hour arming default. A PR-specific daily/30-day preference belongs in that
installation's maintenance instructions and explicit new requests.

## Live config: one watcher, one applier registry

`config/live.py` is the single mechanism by which a write to `config.json`
reaches the objects that already copied a value out of it. A long-lived
object built at boot (a session manager's idle timeout, a channel transport's
allow-list, a workflow ceiling) adopts a change through it, so `kirocrew config
set`, a dashboard save and an `$EDITOR` edit all hot-apply the same fields.

Three parts, each deliberately singular:

**One poll.** `ConfigWatch` runs one background task that compares
`loader._config_fingerprint()` (mtime_ns + size + mode of `config.json` and
`config.local.json`) every `DEFAULT_POLL_INTERVAL_SECS` (2s, floored at 0.05).
The same cycle also compares `loader.env_fingerprint()`, the credential twin of
the document fingerprint over `.env`, tracked separately on purpose: the document
fingerprint is the parsed-config cache key, so folding `.env` into it would bust
that cache on every unrelated credential edit. The `stat` calls run in
`asyncio.to_thread`, never on the loop. Nothing else in the gateway polls either
file. The fingerprint folds a failed `stat` into the absent value (or a `"link"`
entry when only `lstat` works), so a file that stays listed but cannot be stat'ed
(a WSL data home under `/mnt/c`) hides every later edit. The poll's two
`asyncio.to_thread` reads go through `config/unstatable.py`'s `polled`, which
re-stats only the entries whose `stat` failed and logs one warning per process,
path and errno when `lstat` or the folder listing still finds the entry and a
second `stat` still fails. The fingerprint value
is unchanged, and the on-loop read in `replay()` does no extra I/O.

**One kick.** An in-process writer does not wait for the tick: it calls
`live.notify_config_written()`, which sets a force flag and wakes the poll
through `call_soon_threadsafe`. The force flag matters independently of the
wake — the fingerprint is mtime-based, and a coarse filesystem clock can make a
write invisible to it, so a kicked cycle reloads whether or not the fingerprint
moved. Safe from any thread and a no-op in a process with no watcher (the CLI).
`live.reread_on_next_tick()` sets the same flag without the wake.

**One reload, one diff, one dispatch.** A cycle performs exactly one
`KiroCrewConfig.load()` off the loop, so the `publish_*` snapshots the loader
maintains ride along rather than needing a second reader. Old and new documents
are flattened to dotted leaf paths (`flatten_config`; lists and empty dicts are
leaves, because every list-typed field is a whole value whose consumers rebuild
from the full list) and diffed (`diff_config_docs`). The new config is adopted
*before* dispatch so an applier reading `live.snapshot()` sees it, and the
PRE-load fingerprint is recorded so a write landing mid-read leaves it unequal to
the file and the next tick reloads. Cycles are serialized by a lock, so the diff
is always old-vs-newer and an applier never sees an out-of-order pair.

### `.env` credential hot-reload

A credential added or rotated in `$KIROCREW_HOME/.env` takes effect without a
gateway restart, like a `config.json` setting, whoever wrote it.

The same cycle that reloads `config.json` also reconciles `.env`. When the
`.env` fingerprint moves, the watcher re-reads the raw credential map
(`loader.read_env_credentials_raw()`, off the loop — literal line values, so a
`secret://NAME` reference stays the reference) and diffs it against the last one
(`loader.changed_env_keys`). The changed keys are pushed into `os.environ`
(`loader.apply_env_credential_changes`, which the watcher hands the previous
baseline so it can tell a value `.env` itself propagated from one the process
inherited): a key present in the new file is set, and a key gone from it is
popped ONLY when the current process value still equals what `.env` last set.
This uses `os.environ[k] = v` / `pop`, not boot's `setdefault` — boot lets an
inherited shell value win (a separate precedence concern), but an operator
editing `.env` on a running gateway *means* the edit, so a live change
overrides. Only keys the operator actually changed are touched; the two boot
carve-outs are kept for every caller (the Docker `_KIROCREW_CREDS_SCRUBBED` skip
for credential keys, and `PATH` extension rather than replacement). Values are
never logged, only key names. A read that could not be decoded — UTF-16/UTF-32,
or a plain invalid byte under the active encoding (both raise
`UnicodeDecodeError`; `read_env_credentials_raw` catches both and marks the
read non-definitive rather than letting either propagate out of the poll
cycle) — is never diffed: an empty map from it would otherwise read as every
credential cleared. Its `.env` fingerprint is also **not advanced**, so a tick
that hit a one-off transient failure (an `OSError`, e.g. a Windows sharing
violation mid-rotation) is retried on the very next cycle instead of being
silently dropped the moment the file's mtime stops moving; a persistently bad
file just pays a harmless repeated re-read (the undecodable warning still
fires only once). Boot's `load_credentials` and the per-key reader
`read_env_file_credential` (a kiro-cli spawn's `KIRO_API_KEY` lookup among its
callers) read an undecodable file of either kind the same way: the same
warning, nothing loaded from it, and a non-definitive answer to a caller that
asks. So such a file stops neither the gateway at boot, a session start, nor
`kirocrew doctor`, while the in-place rewriters still refuse it, so they
never overwrite a file they could not parse. A file it can read, the per-key
reader answers by the same `os.environ` entry boot seeded: keyed by
`_env_name_key` (the name upper-cased on Windows, itself on POSIX), first
non-empty spelling in file order (`_effective_entry_values`). So on Windows a
`jira_api_token=` line answers `read_env_file_credential("JIRA_API_TOKEN")`, and
the Jira source's stale-`.env` check sees it instead of mistaking the seeded
value for an operator override.

The apply itself is the other way the cycle can fail, and it is treated the
same way. `apply_env_credential_changes` is best-effort — a bad apply must not
kill the poll — so it is wrapped and a raise is logged, not propagated. But the
baseline and the `.env` fingerprint advance **only after the apply succeeds**:
on a raise, both are left exactly as they were and nothing is dispatched. If
either advanced on failure, a rotation that never reached `os.environ` would be
recorded as in force, so a later repair that reverts the offending edit would
diff only that edit and never re-apply the rotation — stranding the channel
after the fix. The failing case is a malformed line saved in the same write as
a rotation (an empty-name `=value` parses to the key `""`, which `os.environ`
rejects); left unadvanced, the next tick re-reads and retries the whole diff,
and because nothing dispatched, no channel restart runs against a credential the
apply did not install. That retry means the same bad file re-fails every tick,
so the failure WARNING (with its traceback) fires ONCE per distinct failing
`.env` fingerprint and the retries log at DEBUG — the same warn-once shape the
undecodable path uses — rather than spewing a traceback every poll interval
while a malformed line sits in the file; a successful apply clears the
remembered failure signature so a later failure warns afresh.

The apply is also **atomic across the batch**, not just at the cycle level.
`apply_env_credential_changes` validates every key it would WRITE (a changed key
with a non-empty new value, not one the Docker scrub skips) BEFORE mutating
anything — the key must be a legal environment name (`is_legal_env_name`: not
empty, no `=` or NUL) and the value must carry no embedded NUL, the two things
`os.environ[k] = v` rejects — and raises `ValueError` touching nothing if any is
illegal. Without that, a diff is applied key by key, so a
malformed key midway (the empty name again) would raise only after the keys
iterated before it — in hash order — were already written to `os.environ`. The
caller keeping its baseline does not undo those writes: a later restore of the
old file would then diff to nothing, leave the stray value in the process, and a
subsequent `restart_channel` → `load_credentials()` would prefer that process
value over the restored `.env` line and reconnect with the wrong credential. A
pop is never validated — removing a key cannot raise — but an illegal key in the
diff at all means the file is malformed, so the whole apply is refused and
retried once the operator fixes it.

The watcher's diff baseline must be what `.env` **actually propagated into
`os.environ` at boot**, not a disk read taken when the watcher starts. The
gateway loads credentials (`load_credentials`) well before the watcher's
post-bind `start()`, so a rotation made in that window would, if the baseline
were a fresh disk read at `start()`, be adopted as the baseline the first cycle
re-reads unchanged — no diff, so the new value is never applied and the channel
stays on the revoked credential until the next full restart. To close that, the
FIRST `load_credentials()` of the process records the raw `.env` map it read
(`loader.record_boot_raw_env`, before its own environment-wins override, so the
record equals what `read_env_credentials_raw` returns) and the watcher's
`start(initial=...)` seeds `_creds` from it (`loader.take_boot_raw_env`,
consume-once) rather than reading disk. A window rotation is then a real diff
the first cycle applies; a boot with no window edit sees the baseline equal the
current file and dispatches nothing, so channels do not bounce on every boot.
Only the first load wins — a later dashboard/doctor `load_credentials()` whose
disk read already reflects a window edit cannot overwrite the record and hide
the change. With no record (a test driving the watcher directly), `start()`
falls back to the off-loop `_prime_creds_baseline` read.

The first read on a watcher whose baseline was *properly primed*
(seeded from the boot record, or read `.env` definitively) establishes the same
map again and dispatches nothing, because the process already booted on those
values. But `_creds` is `None` on a watcher whose boot read was **not**
definitive (the file was undecodable or unreadable at boot, so `load_credentials`
also never propagated anything from it) — there, the first later definitive
read diffs against an *empty* baseline and applies/dispatches every key, since
none of them was actually in force yet. Adopting an unprimed first read as a
silent baseline would otherwise drop an `.env` repair on the floor: the
operator fixes a UTF-16 save to UTF-8, and the credential it now holds never
reaches `os.environ` because nothing diffs it in.

A live **removal does not unset an inherited value**, and ownership is decided
by a RECORD of what `.env` propagation actually wrote, not by value equality. A
set `_env_owned_keys` holds the keys `.env` genuinely put in `os.environ`: boot's
propagate loop adds a key only when its `setdefault` finds the name ABSENT and
writes it, and a live apply adds a key when it sets one. A key the process
already holds from its service/shell environment is never recorded, because
`setdefault` was a no-op for it — even when `.env` carried the identical value.
On removal, the key is popped only when `.env` owns it in that record (and the
record drops it); an unowned inherited value is left in place rather than
stranding the channel uncredentialed until the next restart. Value equality is
deliberately NOT the test: an inherited credential that merely equals the `.env`
line would otherwise be deleted when the `.env` line goes away, disabling a
channel whose service-supplied credential should remain. The ownership record is
home-derived boot state, so the integration second-boot harness resets it
between boots, the same as the boot `.env` baseline. Ownership and removal are
keyed by the canonical `os.environ` ENTRY — the name case-folded on Windows,
where `os.environ` is case-insensitive, and the name itself on POSIX. So a
case-only `.env` rename (`https_proxy` -> `HTTPS_PROXY`), which the diff sees as
one key added and one removed, does not let the removal pop the entry the
addition just wrote: a removed key is skipped when another key in the same batch
writes its entry, and ownership follows the entry rather than the exact case. Because an in-app restart
(`os.execv`) keeps `os.environ` but resets this process's Python state, the
record would be empty on the successor and every `.env` key would read as
inherited — so every change to the record hands the owned key names to
`platform_compat.keep_for_reexec` under the `_KIROCREW_ENV_OWNED_KEYS` marker,
the same channel the managed-service launch marker uses. The `reexec_*` seams
write it into the environment only right before the exec, and the successor's
first `load_credentials` reads it back and deletes it
(`adopt_env_owned_keys_from_reexec`), keeping removal correct across a restart. Post-boot credential reads are also
NON-propagating: EVERY gateway-process reader after the one boot seed — the
channel-start section adoption, the channel reconnect, the readiness badge, and
every dashboard settings panel (Slack, Telegram, Discord, WeCom, Teams, Webex,
Weixin, Feishu, Jira, the upload destination) — calls
`load_credentials(propagate=False)`, because a concurrent worker-thread read that
re-ran the `setdefault` propagate loop could restore a credential the live
watcher just popped and silently undo an external `.env` removal. After boot,
`os.environ` credential mutation belongs to the live applier alone. An
AST-based contract test
(`test_only_the_boot_seed_propagates_credentials_into_os_environ`) scans the
WHOLE source tree and fails if any `load_credentials` call omits
`propagate=False`, with a four-entry allowlist for the reads that legitimately
propagate: the gateway boot seed (`process_entry`), the orchestrator-init
fallback, and the standalone `kirocrew` CLI and `doctor` processes (separate
short-lived processes that race no watcher and seed their own children). The key list
is COMMA-joined, not
NUL-joined: `os.environ` rejects a NUL in a value (the same reject the batch
validation enforces), so a NUL separator would raise and silently lose the whole
record the moment two keys are owned; a comma is legal in an env value and never
appears in an env var name. A degraded channel section is handled too: a
`credentials.<KEY>` path for a channel whose section the loader discarded is
DEFERRED alongside that section's own paths (the credential path is in its own
namespace, so it must be added to the deferral explicitly), and the watcher
retries it once the section validates — rather than being dropped and leaving
the transport on the old token. The overwrite **warning fires only on a genuine
collision** — when the
current process value matches neither the new nor the last-propagated `.env`
value, i.e. a foreign/inherited value is being overwritten. A routine rotation
does not warn (boot propagated the old `.env` value, so the environment held
exactly what `.env` last set). In that collision case the warning notes that the
live value will not survive a restart, because boot's `setdefault` rebuilds the
inherited value — the one remaining live-vs-restart divergence, a boot precedence
interaction the live apply does not otherwise alter.
`test_env_credential_hot_reload.py` pins each of these.

The dashboard's channel-credential writer applies its own `.env` changes to
`os.environ` the same way, through `apply_env_credential_changes` (with no
baseline, so a cleared key is popped unconditionally — the dashboard owns no
diff baseline, the watcher does), which is how it inherits the
`_KIROCREW_CREDS_SCRUBBED` skip rather than re-exposing a scrubbed credential in
`/proc/<pid>/environ` through a hand-rolled set/pop loop.

The credential change rides the SAME dispatch as a synthetic `credentials.<KEY>`
path — a namespace no config section owns, so it cannot collide with a real
leaf. The channel-restart applier (`_on_channel_config_change`) maps it onto the
channels whose descriptor names that key in its `credentials` tuple OR its
`restart_credentials` tuple (`registry.changed_credential_keys`, the credential
twin of `changed_boot_keys`) and restarts each one through `restart_channel`,
which re-reads `cfg.load_credentials()` on the way back up — so a rotated
Telegram/WeCom/… token reconnects that channel with the new value,
exactly as a changed `config.json` connection parameter does. A channel whose
descriptor declares `reconnect` (Discord) is offered a credential-only change in
place first, and is restarted only when that reconnect declines or raises (see
[messaging](messaging.md) § Connection fields restart ONE channel). The two tuples are
disjoint by intent: `credentials` names what the channel needs ALL of to connect
(so `channel_readiness` reports a missing one), while `restart_credentials` names
a key that is restart-relevant but not required — Teams' `MICROSOFT_APP_TENANT_ID`
is the case, since a live `TeamsClient` authenticates against a fixed tenant and
cannot adopt a corrected one, yet an unset tenant is the supported multi-tenant
mode and must not read as a missing credential. Folding the tenant into
`credentials` would restart on a tenant edit but wrongly mark Teams un-ready when
no tenant is set; leaving it out of both would leave a tenant-only edit undetected
and the client stuck on the wrong tenant. Slack is the one exception to the
restart: its socket client is host-managed (`_connect_slack`) with no in-process
restart path, so a Slack token changed in `.env` logs a restart-needed notice to
the operator (the honest fallback) rather than being
silently ignored.

`changed_credential_keys` matches by the canonical environment-entry name, the
same case-fold the apply side uses: on Windows a `.env` key whose case differs
from the declared credential constant addresses the same token, so matching the
literal case would miss a rotation and restart nothing; the match canonicalizes
both sides and returns the declared constant the restart path expects. On POSIX
the canonical form is the name itself, so matching is unchanged.

Closing a channel clears what outlives its client. Teams is the case: its
inbound webhook ROUTE is pre-registered once and survives every client close,
dispatching to the late-bound `state.teams_on_activity`. So `_close_channel_locked`
clears that handler when it closes Teams — otherwise a credential removal that
closed the client would leave the route running turns for authenticated,
allow-listed senders; the route handler already answers 503 when the handler is
unset. As defence in depth the `TeamsClient` itself answers 503 from
`on_activity` once closed — both at entry AND rechecked after the
request-processing awaits (JWT verify, body read), immediately before the turn
task is created and registered, since a request already past the entry guard is
not yet in the cancel sweep's `_handler_tasks` and would otherwise start a turn
on a just-closed channel.

The same close clears the channel's `<channel>_connected` flag on `DashboardState`.
The flag describes the client whose start published it, and most clients never
report their own shutdown, so without the reset `GET /api/<channel>/config` and
`DashboardState.channel_status` (System > Services) keep answering `connected` for
a channel a reload turned off. A new start publishes its own value.

### The applier registry

`live.subscribe(*prefixes, callback=..., name=...)` is the only sanctioned place
for work a gateway does in response to a config write. Rules the registry keeps:

- **Prefix-scoped.** An applier fires only when a changed path is one of its
  prefixes or lies under one (whole dotted segments: `agents` is not under
  `agent`). No prefixes means every reload — a catch-all, and a review smell.
- **Registration order is dispatch order**, so an applier may depend on one
  registered before it (a rebuild before the consumer that reads it).
- **Sync or async**, awaited if awaitable.
- **A raising applier cannot starve the rest, and is not left stale.** Each call
  is guarded; the failure is logged at ERROR with the applier's NAME and dispatch
  continues. The watcher remembers the changed paths that applier missed and
  re-dispatches exactly those to it on the next tick (a synthesized change whose
  `old` and `new` are the current snapshot), quietly at DEBUG until it succeeds;
  a real change arriving first carries the missed paths in the same dispatch. So
  a transient failure delays adoption by one poll interval instead of until the
  same fields happen to change again. The missed paths are taken off before the
  applier runs, so a retry it asks for while it runs (`live.redeliver`, from a task
  it started that has failed) stays for the next tick when the applier then returns.
- **An awaitable applier that hangs cannot stall the rest indefinitely either.**
  Appliers dispatch sequentially under one cycle lock, so a call that never
  returns would otherwise block every applier after it and any concurrent
  `refresh_now()` caller. `_apply_one` wraps an awaited result in
  `asyncio.wait_for(..., timeout=APPLIER_TIMEOUT_SECS)` (10s); a timeout is
  logged and staled exactly like a raised exception. This bounds an async
  applier that hangs on an internal `await` — it cannot bound a synchronous
  applier that blocks the loop outright, since nothing suspends until the
  result is awaitable in the first place. Write appliers non-blocking.
- **A bound method is held weakly** (`weakref.WeakMethod`), so a manager
  discarded by a test or a provider reload falls out of the registry on its own.
  A free function or lambda is held strongly — it has no owner to outlive.
- **Values are never logged, only changed paths**: `to_dict()` carries channel
  tokens and the diff sees them.
- **`cancel()` is the removal verb** (there is no `close()`), and is idempotent.

### The three one-line registrations

`subscribe` is the primitive; almost no applier should be written against it
directly. Three shapes on top of it cover every value-adoption site and are what
a new setting registers with, in the owning object's constructor:

| Shape | When | What it does |
|---|---|---|
| `live.watch_section(owner, "wecom", "messaging", target="transport")` | a subsystem owns one top-level section and exposes `reconfigure(section_cfg)` | fires under `wecom` (or `messaging`); resolves `owner.transport` at dispatch time and calls its `reconfigure(change.new.wecom)`; a `None` target (transport not connected yet) is a no-op; **fails closed** on a section the loader marked degraded (`fail_closed=True` by default and mandatory for anything carrying authorization), so an allow-list is never rebuilt from an unparseable document |
| `live.watch_object(owner, "memory", name="VectorMemoryStore")` | an object's settings span sections or are normalized together, and it exposes `reconfigure(cfg)` | fires under any prefix and hands the whole `KiroCrewConfig` over |
| `live.bind("agent.max_channels", mgr.set_max_channels)` | one scalar with an existing setter | calls `setter(value at that path)` when that leaf changes |

All three hold the owner weakly (through the setter's `__self__` for `bind`),
so a discarded object drops out of the registry like a weakly held bound
method. What they remove is the per-site ceremony that would otherwise be copied by
hand — the prefix gate, the `None`-transport guard and, above all, the
degraded-section refusal, which is an authorization safety check and must not
exist as nine hand-written copies. What stays on `subscribe` is orchestration
rather than value adoption: the in-process channel restart, the provider
switch, the SEL-audited approval widening, the Slack section's fan-out.

`ConfigWatch.replay(sub)`, called on a subscription its owner just registered,
closes the registration gap for an owner that applied a config it loaded itself.
A reload adopts its config and only then
snapshots the registry, so one that snapshotted before the owner registered never
reaches it. Run right after registration: when the
watcher's fingerprint still matches the file, it hands the adopted snapshot to the
applier, re-reading it after each apply so a reload landing mid-replay is not undone;
when the file has moved past the snapshot (or nothing is fingerprinted yet), the
snapshot may be older than the owner's own load, so it marks the subscription stale
for its prefixes and the next tick delivers the new document even where it leaves
them unchanged. A deferred, failed or async applier is marked stale the same way.
Unstarted watchers (nothing adopted) make it a no-op. Three owners call it: the Feishu gateway (its dispatcher's `watch_section`
subscription, once the transport is wired), the Remote Control guard (its `"tunnel"`
`subscribe`), and `VectorMemoryStore`, which replays only when it was built with `config=` (a raised
`memory.episodic_max_count` adopted during construction is not lost); a `config=None`
store keeps its constructor defaults at construction. The other `watch_object`
owners that copy caller-loaded config before registering (`cron_history.py`,
`subagent_parts/manager.py`, `history_consolidation.py`, `adaptive/controller.py`,
`slack/gateway_runtime/admission.py`) keep the registration gap; they are out of scope here.

### The point-of-use read

`live.current(fallback, log_prefix=...)` is for a call site that reads a value
mid-turn rather than reacting to a change — every channel dispatcher's per-turn
threshold and DM-scope reads. It returns the watcher's `snapshot()` when armed,
else a disk `KiroCrewConfig.load()`, else *fallback* (with a warning naming
*log_prefix*) when even that raises. `snapshot()` alone is not enough for these
callers: a dispatcher can run before the watcher is primed (see boot ordering
below) or in a process with none at all, and `current` is the one place that
disk-load-then-fallback chain is written, rather than nine copies of it.
`live.section_in_force(name, fallback)` is the same read for one section whose reader
holds a boot copy (the session start gate's width, the idle slot sweep, the restore
window): the snapshot's section, which is the last one a read parsed, and the boot
copy until a snapshot is adopted and while the snapshot holds that section as
defaults no read has replaced (the last good section rule below). The whole-file
marker `*` does not count: the loader keeps it for the process after a repaired tear,
and a document torn as a whole never becomes the snapshot.

A load that raises keeps the previous snapshot's values, marks the snapshot with
`_config_layer_unread=True`, records `last_error`, and dispatches nothing. Default-on
previews therefore read as off until a successful reload clears the unread flag.
The watcher retains the old fingerprint and retries on the next tick.
A file that does not PARSE as a JSON
object right now (`_document_is_torn`, checked on the file itself because the
loader's degradation flag is sticky for the process) also keeps the previous
snapshot's VALUES, with that snapshot's per-read flags (values and flags come
from the same read, so an applier deferred on a section stays deferred) — only
the sticky set and the unreadable marks are taken from the new load, so the gates
that fail closed on `degraded_sections` still see them — and diffs empty, so no
applier and no `current()` reader ever sees the all-defaults document the
loader answers for an unparseable file (a forum activation of `always`, an
empty allow-list, for the length of the tear). Once the file parses again the
load is adopted as it is, still flagged, and a repair to new values diffs and
dispatches them. A caller that loads the files itself instead of reading the
snapshot goes through the same rule with `live.load_last_valid(prev)`, which
also counts the load's own per-read flags (`_base_unreadable`,
`_overlay_unreadable`) as torn, so a save landing between the load and the
probe cannot pass the torn read's defaults off as whole. The MCP
broker's applies (Share / Apply, the sharing switch, Refresh) rebind
`orch._cfg` with it (read off the event loop; a Share / Apply that falls back to
the stop-then-start reads it again under the broker lock, so an Unshare that held
the lock first is not undone by a routed set read before it), and its declaration
watch reads sharing and the routed set
with it, so a tear neither hands the channels the loader's defaults (approval
`auto`, no `slack.channels`) nor reads as sharing turned on with nothing
routed. The person who saved the torn file is told: the WARNING names
each torn file with the parser's line and column, and the watcher hands the same
sentences to `ConfigWatch.tear_reporter`, which the gateway points at
`notifications/config_syntax_note.publish_tear`. The position sentence is
`syntax_report.position_sentence`, the one the start report uses, and the note is
the start report's slot: the one critical `system.agent` bell note keyed
`config-syntax-error`, here saying the settings it has loaded stay and the
saved edit is not applied. The fingerprint is recorded after a torn read, so the
report runs once per distinct save; the same error saved again rings nothing new,
a different one replaces the note, and a read adopted whole removes it. One
exception: a dashboard save that the gateway refuses because the file does not
parse (`config_unreadable`) calls `config_syntax_note.ring_for_refused_save`
after the config lock is released, since the refusal's notice links this note.
When the bell has no note in the slot (dismissed, or pruned), it rings it again,
in the live watcher's words when a watcher runs, else the start report's; a
stored note, whatever it says, is left alone. It never raises: the refusal
answers the same either way. Every
read adopted whole reports, and the report settles the note from the files on disk,
not from the copy the loader served: where the sandbox holds a hand edit for review
the endorsed copy parses while the saved file does not, so the note stays (or rings
for a new error, in the start report's words) until the files on disk parse. That
also removes a note stored before a restart when the file was repaired while no
gateway ran. A report whose bell change
is not stored raises, stays unsent, and is retried on every tick, unchanged ones
included. A gateway that booted on a torn file runs on defaults, not on earlier
settings: the reporter is told so, and rings the start report's note, built from the
files on disk (a body already stored is not rung again, a different error replaces
it), and the watcher's own sentences only for what the start report does not name (a
file that is not a JSON object, or cannot be read). A read adopted whole removes the
note. No text from the file is quoted, and the file is never touched. A
load that *succeeds degraded* with the file parseable (a
section the loader itself discarded, named in `degraded_sections`) does
dispatch: the watcher does not refuse on the applier's behalf, because whether
a default is safe is a property of the consumer. A fail-closed applier — every
channel allow-list — reads `change.new.degraded_sections` and keeps its previous
authorization state; a plain one (a timeout, a log level) adopts the default,
which is the correct answer for it.

A regular config file that cannot be READ (another program holds it open without
sharing, no descriptor is free), or a name with no file whose open fails for such
a reason rather than "not found", is not torn: the probe (`_document_tear`) reads
through the loader's Windows sharing-violation retry and lists a file still
unreadable after it with the unknown ones; a name that is not a regular file (a
FIFO, a device), or that stat cannot resolve, is still torn. A load that fell back
on a file (it could not read it, or the bytes it read do not parse) in a tick whose
probe finds no tear (the probe could not read the file either, or the file changed
between the two reads) is held like a tear above, with the `.env` diff and the
stale retry run as for one, but no fingerprint is kept for it and no tear is
reported for that file. The next tick reads the files again, so an edit saved
during the hold is applied once the file can be read, and the defaults that load
answered are not adopted over the snapshot in force. Meanwhile
`last_error` says so, with one watcher WARNING per hold (the loader logs each read
it cannot make), and a tick that reads nothing new keeps the snapshot object as it
is. A file still unreadable and unchanged after 15 such ticks in a row (about 30 s: a lasting
cause such as a permission, not a hold) settles: the tick is held the same way, the
tear reporter is told "<path> could not be read.", and the fingerprint is kept, so
the file is read again only once its stat changes (an edit, or a permission fix on
POSIX), with 15 ticks again for that change. A read that failed because the host was
short of descriptors or memory never settles: it ends without the file changing, so
every tick reads the file again and no tear is reported. A tear the probe finds in the
same tick takes the tear path above.

A fail-closed refusal is **deferred, never dropped**: the applier raises
`ConfigDeferred(paths)` and the watcher records those paths in the same stale
table an applier exception lands in (logged once at WARNING, then at DEBUG while
the applier keeps deferring). The same exception carries a second meaning for one
applier: the channel-restart applier raises it before the transports have
started, so a boot-window edit waits in the stale table and is applied by the
first tick after they are up — through `_apply_one`, with the degraded check,
rather than by a replay of the boot loop's own. The distinction matters because the watcher adopts the
degraded document as its snapshot — the refused section at DEFAULTS — so a
repair that writes back exactly those defaults diffs EMPTY. Without the deferral a
skip would be a silent success that nothing re-runs, and a revocation written
alongside a malformed field would stay unapplied for good. Every clean
load re-runs the stale appliers against the current document even when it has
nothing to diff (`_retry_stale` on the empty-diff and unchanged-fingerprint
paths), so the roster catches up with the repair. `_section_applier`,
`_object_applier`, the `bind()` leaf applier (a discarded section holds a leaf's
DEFAULT, and a bound setter handed that default would reset a cap or a ceiling),
`_on_slack_config_change`, `_on_default_agent_config_change`,
`_on_channel_config_change` and the session manager's
applier all raise it; the channel applier raises only the DEGRADED channels'
paths after scheduling the healthy channels' restarts, so the retry never
restarts a channel twice.

The refusal keys on the applier's OWN section being among the sections the read
behind the change discarded (`resolution.degraded_now`: the config's
`_read_degraded_sections`, or `degraded_sections` for a config built without a
read), never on `degraded_sections` itself. The loader keeps every degradation it
has observed for the life of the process (`resolution._OBSERVED_DEGRADED_SECTIONS`:
its gates must stay closed after a save has normalized the evidence away; a read
that only ran out of file descriptors or memory is the exception, below), so a
document loaded after a since-repaired tear still carries `*`, and one loaded after
a since-repaired malformed section still carries that section's flag; an applier
that refused on either would defer every tick until a restart while each save
reported applied, so a revocation written after one typo would never land (a login
removed from `dashboard.tailscale.allowed_logins` would stay trusted). A read flags
a section whole only for the fail-closed sections `agent`, `dashboard` (including
`dashboard.tailscale`), `hooks`, `mcp`, `mcp_gateway`, `memory`, `publish` and
`workspaces` (`validation._FAIL_CLOSED_PATHS`; validation removes a malformed
non-object anywhere else before the loader could flag it), and names `agents`,
`channel_servers`, `publish` and `dashboard.tailscale` too when it drops a part of
them and keeps the rest (below). While the file holds the
bad value every read flags the section again, because the loader writes nothing
back over a load that degraded a section; a section the read finds whole is what the
file says now, the value a restart would load, and the read that repairs it applies.

A read discards a section in one of two ways, and the load records which in
`_read_whole_discards` (`resolution.whole_discards`, from the merged
document): whole, when its value is not an object, so the section holds its defaults
or a fail-closed stand-in; or in part, when the loader drops what it cannot read and
keeps the rest: a Bot row whose name or `member_id` is not one path component
(`agents`), a channel server entry that is not an object (`channel_servers`), an
entry or a field it cannot read (`publish.allowed_destinations`,
`dashboard.tailscale`). What loaded in part is the owner's and stays live: the
snapshot takes the section as read, named.

While a section cannot be read, the last good section stays in force: never the
defaults, and never the copy the gateway started with.
`config/live_last_good.py::keep_last_good_sections` is the one place that keeps it,
for the watcher's `_cycle` and `live.load_last_valid`. A read that discards whole a
section the snapshot does not hold as defaults keeps the snapshot's section and drops
the name from the new snapshot's per-read set, so that section diffs empty and no
applier or reader sees the defaults. A section the snapshot holds as defaults too
(discarded on the watcher's baseline and on every read since) has nothing better and
stays named; the names the snapshot gave the section it keeps, and the parts under it
(`dashboard.tailscale`), stay with it, so a tailnet list in force with a blank entry
is still enforced as written. On the snapshot `resolution.held_as_defaults`
therefore names only a section it holds as defaults, and the readers with a fallback
answer:

- `approval_mode_live.live_agent` and `configured_approval_mode` (the approval mode
  every transport reads): the snapshot's `agent`, the last good one; the boot copy
  only while the snapshot holds `agent` as defaults.
- `section_in_force("agent", None)` in `acp/runtime_start.py` (the session start
  width): the last good `agent`; none, so the gate keeps its width, only while the
  snapshot holds it as defaults.
- `section_in_force("dashboard", …)` through `channel_slots.live_dashboard` and
  `slot_retention._live_idle_days`: the last good `dashboard`; the boot copy or the
  start value only while the snapshot holds it as defaults.
- `mcp_subscription_switches.config_in_force` and `_newest` (`mcp_gateway`): the last
  good section; the boot copy only while the snapshot holds it as defaults.
- `tailnet_live._renote_shared_crew` (`dashboard`): the last good section; no new note
  while the snapshot holds it as defaults.

A section named for a dropped part does not hold defaults. The tailnet applier applies
what loaded: the trust it resolves with the section named enforces the logins that
parsed and refuses every other peer, so a login removed in the same save as a blank
entry is refused at once, and the repair applies on the read that makes it. The watch
marks `dashboard.tailscale.allowed_logins` while the read leaves the identity policy
unknown (`resolution.tailnet_identity_unknown`: the file, `dashboard`, or a part of the
tailnet section), or else while the list did not read whole
(`sections_tailnet.allowlist_read_whole`), so a repair that leaves the same logins still
rebuilds the trust and Shared Crew's seed. The tailnet applier waits while a config file
that stood at the read its trust was built from is missing, or a file that stands does not
parse (`tailnet_live._files_read_whole`, which asks `ConfigWatch._document_is_torn`), so
the trust in force and Shared Crew's stored seed hold until every file reads whole. It
also waits when `config.json` stands but the read did not read it (`_base_read`), because
the file was away for the load and came back before the check; a config built in memory
has no read record and counts as read. While a file is missing it logs one warning that
names the file, says a tailnet change waits for it, and says a restart takes the settings
as the files stand; it logs again only when the set of missing files changes. A file
that never stood is not missing: with only `config.local.json`, a change applies at once.
A start that left the
identity policy unknown has its trust paths redelivered (`live.redeliver`), so the first
whole read rebuilds the trust even when it changes no value. The session
manager's applier and the Bot chat follower wait on `agents`, and the channel-server
applier on `channel_servers`: applying the table would read the
dropped row or entry as removed (its server would stop), so the change applies with
the read that loads every row, and meanwhile the snapshot's readers see the rows that
loaded.

None of them can answer looser than the last good section: the fallback is taken only
when no read since the watcher's baseline parsed the section, and the boot copy then
holds either the same defaults or an earlier good read. That includes a writer that replaced
the unreadable section (a `config set` under a non-object `agent` writes an object
with that one key): the section then holds its defaults, as after a restart. The
whole-config marker never stands for a tear on a dispatched change: a document that
is torn NOW never reaches an applier, because the watcher keeps the previous
snapshot while the file does not parse (above), and the one way the two could
disagree (a write landing between the loader's read and the torn-file probe) is
closed in `_cycle`: when the probe finds the file whole but the load carries `*`,
the fingerprint is re-read, and a read the file moved under is treated as torn
(previous snapshot kept, next tick reloads). The appliers that decide on
`degraded_now` are `_section_applier`, `_object_applier`, the `bind()` leaf
applier, the session manager's applier and the Bot chat follower after it, the
tailnet applier and `section_in_force` (which wait only on `held_as_defaults`),
`approval_mode_live.live_agent`, the channel-server
and MCP subscription appliers and the part restarters. The channel appliers
(`_on_slack_config_change`, `_on_default_agent_config_change`,
`_on_channel_config_change`) still decide on `degraded_sections`, and so does every
gate that reads it: those wait for the restart main documents for a malformed
fail-closed section, and a Slack access save says so for `slack`.

A read that fails with `EMFILE`, `ENFILE` or `ENOMEM` says the host was short, not
that the file is damaged, and it saw nothing a save could hide. It degrades only the
load it failed in (`ConfigDocument.unread_marks`: `*` and the file's name, so that load
is Temporary, admits no tailnet login and writes nothing back), and the next load that
reads the file whole is clean. Every other failure (`EIO`, `EACCES`, bytes that are not
UTF-8, text that is not a JSON object) stays until a restart.
`observed_degraded_sections()` still lists a shortage until a restart, because its
callers judge values that do not carry `degraded_sections`: the code-channel dispatch
switch stays refused, since the live Slack config can predate an opt-out written
during the shortage.

Where appliers live: an applier owned by a long-lived object registers in that
object's constructor (session manager, subagent manager, each channel
dispatcher; `WorkflowService` binds `agent.workflow_run_timeout_secs` to its
`set_timeout_secs` and `ChannelManager` binds `agent.max_channels` /
`agent.max_channel_agents` to its cap setters, both with `live.bind`). Only the
ones whose holder is `DashboardState`, that must rebuild agent artifacts, or that set
process-wide registry state
live in `dashboard/server_runtime/config_watch.py::_register_config_watch` —
`agents` (→ `dashboard/bot_chat_follow.py::follow_config_change`: a Bot's changed `model` or
`reasoning_effort` clears its own chat's pick, after the session manager's applier),
`agents`, `agent.acp_backend`, `agent.member_acp_backend` and `agent.default_agent` (→ an
`agents` refresh frame: the agent catalog lists the crewmates and reads those keys, no writer of
them announces itself, and a `turn_end` refresh does not re-read the catalog; `agent.kas_bundle`
takes a restart, and a dashboard re-reads the catalog when its socket reconnects),
`agent.provider`,
`agent.model`, `agent.role_models.background`, `hooks.confirm_tools` and
`mcp.honour_auto_approve` (→ `_apply_tool_grants`: the static grants they withhold or
keep are written at a spec rebuild, so it rebuilds the specs, raising when the rebuild
did not write, then marks the open chats (`mcp_hot_reload.sessions_apply_mcp_live`, the
MCP writers' gate, marks them whatever its answer, since a reset leaves a busy chat alone)
and resets them off the applier unless every one applies an MCP change at its next turn),
`dashboard.surface_channel_sessions` (→ `dashboard/channel_surfacing.py::apply_channel_surfacing`:
starts the channel reconciler, or stops it and releases the list's channel holds as a boot with
surfacing off does; a change saved before the boot restore reaches the reconciler is the
restore's, which reads the live value there),
`tunnel.relay_handle_email_domains` (→ `RelayIngress.set_handle_email_domains`: labels only),
`dashboard.shared_crew.typing_idle_seconds` (→ `shared_crew/typing_lease.py::apply_configured_idle_seconds`,
read through the preview gate off the loop),
`agent.log_level`
(→ `handlers/updates_streams.py::apply_log_level_from_config`),
`dashboard.dynamic_dashboard_cards` (→ `DashboardState.set_dynamic_cards_enabled`),
`dashboard.command_bar_enabled`, `dashboard.channels_enabled`, `dashboard.schedule_enabled`,
`dashboard.bots_enabled`, `overnight_update`, `dashboard.update_reminders`,
`dashboard.note_feedback` and the
sidebar's view settings (`dashboard.folder_sort`, `dashboard.session_sort`,
`dashboard.show_unread_dot`, `dashboard.recent_tint_count`, `dashboard.expand_linked_items`,
`dashboard.unfiled_sessions_above_folders`) (→ a `config` refresh frame, since the shell,
Settings → About, Settings → Notifications, the bell and the sidebar read each from the
shared config query, which never goes stale on its own),
`workspaces` and `default_workspace` (→ a `config` refresh frame, since every Bot's Workspace
list and Settings' Workspaces card read queries that never go stale on their own, so a workspace
made in another dashboard or window, or by the CLI, is offered there only after one),
`agent.sandbox` and `agent.sandbox_allow_unsandboxed_exec` (→ a `config` refresh frame, since
Settings → Security's Process Sandbox row reads the posture answer they decide from a query
no config save invalidates),
`voice_reply` (→ `slack/handler_runtime/voice.py::apply_voice_reply_change`, which reads
config.json once, strictly, off the loop and applies it with config.local.json merged over it
through `_adopt_voice_reply`, the step `load_voice_reply_config` also ends in;
once it is in force the watcher pushes a `voice` refresh frame so open dashboard tabs re-read auto-speak;
a config.json that does not parse leaves the Slack voice state as it was and the applier
raises `ConfigDeferred` for its paths, while an unparseable overlay contributes nothing, as
the loader treats it; the watcher diffs the base view, so an edit to config.local.json alone
reaches it only at restart),
`dashboard.terminal.enabled` (→ `handlers/terminal_lifecycle.py::apply_terminal_enabled`, run
off the cycle like the provider switch below, since ending a shell can outlast the bound), and
`agent.model_context_tokens` (→ `model_registry.apply_operator_windows`, process state of
the model registry rather than of any holder, so it is also installed once from the boot
document: the first tick reports only what changed since boot). The log-level applier
shares `apply_log_level` with the Logs page's `POST /api/logs/level`, and that
one function moves the `kiro_crew` logger only — which is the ONLY level gate
on the way to `gateway.log`: the file handler and the queue handler
`cli._setup_cli_logging` installs carry no level of their own (kiro_crew
records are gated at the kiro_crew logger, an admitted edition companion's
records with them because discovery makes its top-level logger a child of
`kiro_crew` (`platform.discovery._log_through_kiro_crew`), records from an app's hook modules and
its `ctx.logger` the same way (`apps.module_loader._log_through_kiro_crew`), third-party records on the detached
gateway's root-attached handler at the root logger's WARNING), so the runtime
change reaches the file with nothing else to update. A level set on either
handler would be a boot-time copy that nothing updates, so a gateway booted at
WARNING would drop its raised INFO records before the file until a restart while
the live Logs stream showed them; `test_cli_logging.py` pins the contract.
Both model appliers rebuild the installed agent specifications before the
watcher finishes dispatching the change. After a successful `agent.model`
rebuild, its applier emits a refresh frame, so dashboard PATCH responses and
that frame expose the new effective model only after the corresponding
specification is ready, including when the value is cleared back to `auto`.
If the rebuild fails, the applier logs the failure and emits no refresh frame;
the previous specification and effective-model readout remain in force. It also
raises an actionable dashboard notification and remains stale in the watcher,
which retries the rebuild on later ticks until the generated spec catches up.
The first successful retry emits both the refresh frame and a recovery
notification, so the operator is not left with a stale failure message after
the saved model becomes active. A rebuild refused because this instance must not
own the shared agent home (`wrote=False`) takes the same failure path, notify and
defer, rather than reading as applied; a successful rebuild also re-runs
`SessionManager.refresh_defaults` so warm-pool providers minted from the old spec
are reconciled (`dashboard/server_runtime/config_watch.py` `_apply_default_model`).
The `agent.role_models.background` applier raises on a failed or unwritten rebuild,
a shared-home refusal (`wrote=False`) included, so the watcher keeps it stale and
retries it, the same contract as the `agent.model` applier above, without a
dashboard notification (`_apply_background_model`). After a rebuild that wrote, it
resets the open `_bg` and `_consolidate` sessions, which keep the model they
started on across conversations, through `SessionManager.reset_after_turns`: an
idle one at once, one a turn holds when that turn ends, so no running turn is cut.
An idle one leaves the registry before its shutdown starts, so that shutdown runs as a
task the manager owns and finishes even when the watcher's bound cancels the applier.
A job that claims the session between that turn's end and the deferred reset still
runs on the old model. An `agent.env` change resets the same two sessions the same way
(`SessionManager._on_config_change`), since a process reads its environment only at
spawn, and so does a change of `templates.kirocrew-lite.model`, the pin these sessions
start on when it is set. The reset misses a start still in flight, so `background_turn`
also keeps the model it named for each `_consolidate` session it started, with that
session's generation (`_lite_start_models`). Once the session has started, that job
compares it with the model it reads (`background_session_model`), for a save that lands
during the start: that one job runs on the old model and the session is reset as it
ends. The next job on that session compares it again before it takes the session, and
first asks to reset a session started on another model, a reset that waits for a turn
holding the session, as above. Every claim of the session moves its
generation, so the record serves those two checks only; a job cancelled during the first
one leaves it to the second. `_bg` is started by the shared start path (`_ensure_background`), which does not
take that model, so it has no such check: a `_bg` start in flight during a save of
either model leaves `_bg` on the old one until its next reset. A start of either
session in flight during an `agent.env` change keeps the environment it spawned with
until the next reset.
A failed heartbeat spec install is held like a conductor spec, so the hourly maintenance
wake (`retry_held_conductor_specs`) re-runs the rebuild until the heartbeat spec carries
the new model.
The guard writes an `agent_home_write` denied row on every rebuild it refuses, and a
refusal can last the whole process (a linked worktree, a data home beside another
install's specs). So both appliers rebuild through `_rebuild_specs`: a retry of a value
whose rebuild was refused first asks `_decline_shared_agent_home(audit=False)` and skips
the rebuild while the guard still declines, which is one denied row per saved value
rather than one per watcher tick. The retry itself still runs every tick, so a refusal
that clears (an unreadable spec that reads again, foreign specs removed) is applied on
the next one, and a newly saved value is rebuilt and audited at once.
The `wrote=False` refusal is one case of a general ownership guard: every write through
the shared-spec primitive (`agent_parts/spec_files.py` `_atomic_json_write`) is refused with
`SharedAgentHomeRefused` when the data home does not own the shared agents directory. The
derived worker, conductor and service-agent specs and the read-only side spec all take
that refusal, so the worker's stale mirror raises `DerivedSpecStale` rather than
re-deriving, and the dashboard spec editor and the MCP toggle, per-tool toggle, remove,
sync and apply handlers answer HTTP 409 `agent_home_not_owned` (listed in learn-cron-dashboard.md)
instead of recording a change the file never took. The app MCP registry writer
(`apps/bridges_mcp_config.py` `_write_mcp_json_unlocked`, the other writer of
`kirocrew.json`) asks the ownership-only
`_declined_foreign_spec_removal` question for every write and removal. It returns
without writing on settled foreign ownership, while unreadable provenance, an
unresolvable first-write owner pin raise `OSError`.
The lifecycle path records those raised cases as unlanded and retries them. A first
shared-directory write from a relocated home includes the existing `kirocrew-core`
entry, whose `KIROCREW_HOME` pin proves ownership on later app writes. The app agent
spec and launch-copy removals delete nothing in a foreign-owned directory and report
nothing removed (app-kit-platform.md section 1). Every admitted or refused shared-home
write is audited as the SEL `agent_home_write` operation, allowed or denied.
The provider applier only schedules the switch: `reload_provider_factory` clears
the session registry and then shuts the retired providers down concurrently,
each shutdown waiting out its runtime's exit, which can outlast the applier bound, and a timed-out applier is retried on the
next tick — a retried switch would clear the sessions created with the new
provider in between. So the switch runs off the cycle as a task tracked in
`state._background_tasks` (the same shape as a channel reconnect), the applier
returns at once, and the switch runs exactly once per change. Because it runs
later, it installs the watcher's snapshot current at install time rather than
the document it was scheduled with -- a change that landed in between (a
`refresh_defaults` install) must not be reverted -- and falls back to the
scheduled document only when that snapshot is torn, since a torn `agent`
section holds defaults.
That function must be called before `runner.setup()` freezes the signal lists;
the watcher itself starts in `on_startup`, because it needs the running loop, and
stops in `on_cleanup`.

### `restart=True` is the single source of restart truth

`ConfigEntry.requires_restart` in `config/schema.py` is the ONE statement of
which fields a running gateway cannot adopt. It is emitted into the schema API as
`requiresRestart` only when true (absent means hot), and `requires_restart(path)`
resolves it through ancestors, so a marked container covers keys the schema never
enumerates (`mcp_gateway.stub_servers.<name>`, `agent.jail.<key>`).

Consequences, and they are the point:

- A request handler keeps **no list of boot-only keys**. The dashboard's PUT
  computes `restart_required` as
  `_changed_paths_need_restart(changed)` over the schema.
- The hint is computed over paths whose value actually **moved**. The dashboard
  sends every setting on each save, so "was applied" is not "was changed" — an
  untouched `restart=True` field must not make a live edit claim a restart.
  `kirocrew config set` (`cli_config._print_restart_hint`) prints the same hint
  for each marked leaf the write set or dropped whose value moved, leaf by leaf,
  skipping those `config.local.json` shadows; a `--local` write compares the
  value that loads, merged over `config.json`. `config set --file` and
  `config set --local --file` print it after the install through the same code,
  per top-level key of the old and new documents; a refused install prints none.
  A moved leaf that restarts one part alone (`restarts_component`) is named too,
  under the part's label with what restarting it interrupts, the facts a
  `setting.change` card shows (`cli_config_restart_hint.restart_notice`);
  `config defaults --adopt` prints both kinds for the keys it removed.
- Adding a hot-appliable field is a schema change plus an applier, never a
  handler edit. Marking a field `restart=True` is the admission that no applier
  exists for it.
- That admission is enforced, not conventional: `ConfigWatch.subscribe`,
  `watch_section`, `watch_object` and `bind` refuse (`ValueError`) a prefix at
  or under a `restart=True` path at registration time, so an applier for a
  boot-only field cannot be added without first dropping the mark — and the
  owner's own constructor tests trip it. A section-wide registration
  (`"whatsapp"`) stays allowed: its applier adopts the section's live fields
  and ignores the marked leaf. A field some consumers read once at start stays
  marked until every one of them reads it live: `agent.approval_mode` dropped its
  mark only when every channel dispatcher read it per turn
  (`approval_mode_live.LiveApprovalMode`). One deliberate exception: the Remote Control guard's section-wide
  `"tunnel"` applier (`remote_control/guard.py`) reads `tunnel.relay_enabled`, which
  stays `restart=True` because turning it on needs a restart, and acts on its off
  edge live by stopping the relay; it never starts one. It also keeps the relay
  settings config names, so `GET /api/remote-control` reports `restart_needed`
  while a relay that is not connected runs on `tunnel.relay_lease_*` values that
  config has since changed to ones the relay's settings check passes, or whose
  start those values refused once the saved ones pass.
- **Review checklist for a new field.** An unmarked field is a UI-visible
  promise ("this applied live"), and nothing mechanical ties that promise to
  code. So a PR that adds a config field must name, in its description, one of:
  the applier that adopts it — normally one line, `live.watch_section` /
  `live.watch_object` / `live.bind` in the owner's constructor, or a new field
  read inside an existing `reconfigure` — the point-of-use read
  (`live.snapshot()` at the call site) that makes construction-time capture
  irrelevant, or the `restart=True` mark. A field with none of the three is the
  silently-inert bug this design exists to kill, now with the settings UI
  affirming that the value took effect.
- **A reload that can widen approvals is audited.** `HookManager` follows
  `hooks.*` live, and `config.json` — sealed read-only against an in-sandbox agent
  shell — is still written by every settings surface outside the seal (the config
  PATCH, the operator CLI, an unsandboxed spawn), so its applier SEL-logs an
  `auto_approve_tools` / `auto_approve_tool_identities` / `auto_approve_sources` /
  `auto_approve_subagent_*` change (`hook_manager.reconfigure`,
  `auto_approve_changed`, counts and flag names only; `size` counts the same
  tool and identity grants as `added` / `removed`) the way the channel
  transports audit an allow-list reload. Governance still caps the resulting
  set; the audit closes the gap between "widened at a restart" and "widened in
  two seconds, mid-session, with no trace".

The schema is the source of truth: a key needs a restart exactly when
`requires_restart()` over `SCHEMA_REGISTRY` says so, and
`test/test_config_restart_doc_list.py` pins this list to that call in both
directions. Regenerated from that call, every marked path:

- `agent.jail`, `agent.task_store_journal_mode`
- `channel_servers.wakes`, `channel_servers.webhook_inbox`, `channel_servers.loops_on_schedule`, `channel_servers.wake_policy_at_claim`, `channel_servers.webhook_wake_inbox`
- `dashboard.auto_open_browser`, `dashboard.cautious_boot`, `dashboard.entry_port`, `dashboard.loop_stall_exit_after_secs`, `dashboard.restore_sessions`, `dashboard.shared_crew.ssm`, `dashboard.shared_crew.ssm_port`, `dashboard.shared_crew.tailnet_direct`, `dashboard.shared_crew.tailnet_direct_https_port`, `dashboard.url`
- `instances.enabled`, `instances.tunnel_base_port`
- `memory.embed_model_id`, `memory.embed_model_path`, `memory.embedding_dim`, `memory.embedding_provider`, `memory.ollama_allow_remote`, `memory.ollama_auth`, `memory.ollama_aws_profile`, `memory.ollama_aws_region`, `memory.ollama_aws_service`, `memory.ollama_model`, `memory.ollama_url`
- `messaging.dm_scope`
- `slack.transport`
- `tunnel.enabled`, `tunnel.name_mode`, `tunnel.name_override`, `tunnel.relay_enabled`, `tunnel.relay_lease_credential`, `tunnel.relay_lease_region`, `tunnel.relay_lease_token_type`, `tunnel.relay_lease_url`

When the two disagree, the schema wins.

Why some of them are marked: `messaging.dm_scope` names the session-key
namespace whose per-conversation generation counters are seeded at boot, so a live
flip could resume a stale session persisted under the other namespace;
`dashboard.loop_stall_exit_after_secs` is read once at boot to build the loop-stall
watchdog, whose alarm, paging grace and exit decision all derive from it; the
four `dashboard.shared_crew` listener fields bind their listeners at boot; the
`channel_servers` fields are [channel-host.md](channel-host.md)'s.

These marked settings have no part restarter, so they keep the restart card:
`instances.enabled` (the instances manager starts in the boot hook, and the Remote
Crew pages tell the owner to restart), `instances.tunnel_base_port` (live tunnels hold
ports from the old base, so `SshTunnelManager.apply_config` leaves it alone), the eleven `memory.*` embedder fields (the
only live apply, `memory_embeddings._apply_embedding_model`, takes a local model
file; a provider, Ollama or dimension change has no apply path, and a failed one
would clear every stored vector), the seven `tunnel.*` fields other than
`relay_enabled` (the tunnel publishes the dashboard through the middleware, allowed
origins and provider fixed at boot), and `dashboard.entry_port` (its Windows
listener guards and the staged start read it at boot).

The broker's admission keys are fields of the `mcp_broker` part
([below](#a-field-that-restarts-one-part-alone)) and ride the daemon's argv from `GatewayManager._spawn_once`: `spawn_concurrency_initial`
(4), `spawn_concurrency_min` (1) and `spawn_concurrency_max` (8, raised on the
daemon's argv to the subagent ceiling when that is higher --
`mcp_gateway.admission.derive_spawn_gate_ceiling`) size the
daemon-global spawn gate (a fixed count of backend spawn+initialize windows in
flight, FIFO past it; the band is what the adaptive controller later moves the
live value within); `spawn_queue_wait_secs` (600) is the CEILING on how long a
queue-aware stub is held before a `capacity` refusal and matches the DEFAULT of
the stub's own reconnect budget (`stub_link.py` `_RECONNECT_TOTAL_BUDGET_SECS`, a
constant the stub reads no config for, pinned equal by
`test_stub_reconnect_budget.py`); the wait the daemon actually arms is
`min(asked, key)` less `daemon/admission_protocol.py::_QUEUE_REFUSAL_MARGIN_SECS`
([`mcp.md`](../../architecture/mcp.md#admission-before-allocation)), so the
daemon gives up strictly first and raising the key above 600 s buys a queued stub
no extra wait — what the stub asked for caps it before the margin comes off, and
that constant is what has to rise instead. Because the key's help text is the
only statement of this an operator reads, `test_config_baseline.py` pins the
sentence against that arithmetic rather than leaving it to review;
`max_backends` (64) caps the pool, but the broker raises the cap it hands the daemon
to the number of `stub_servers` when that is higher
(`admission.derive_resident_ceiling`) and logs the raise, so a lower value never
leaves a stubbed server without a backend; the key's help text says so and
`test_mcp_gateway_resident_ceiling.py` pins that sentence;
`initialize_timeout_secs` (10) bounds a fresh backend's first
`initialize` and is threaded onto each `Backend` as a constructor field (on every
platform the effective deadline is floored to 90 s by
`_INITIALIZE_TIMEOUT_COLD_START_FLOOR_SECS` through `_effective_initialize_timeout_secs`:
right after a daemon restart several backends cold-start at once and take 13-15 s, a
Windows cold start can overrun 10 s alone, and a first `npx` / `uvx` run resolves and
downloads the server before it answers (a 45 s start was reaped at the old 30 s floor
on every attempt), so the floor is the 90 s a chat itself waits for a starting server
(`agent_sdk.mcp_problems.MCP_SERVER_WAIT_SECS`); a configured value already above the
floor is unchanged; the spawn gate's initialize watcher waits the smaller of that
deadline and `admission.SPAWN_PERMIT_INIT_WINDOW_SECS` (30 s) and its slow-init
fraction is judged against that window;
a pool key whose spawns were reaped at that deadline gets a longer one on its next
spawn, because a reaped backend is killed and its respawn starts cold again:
`Admission.initialize_timeout_for` doubles the effective deadline for each reap in a
row, up to `INIT_DEADLINE_STRETCH_CAP_SECS` (240 s), never lowers a configured value
above that cap, and clears the count once a handshake for that key completes; the
count is kept per SHA-256 digest of the key for at most `INIT_DEADLINE_REAP_KEYS_MAX`
(256) keys, the key reaped longest ago forgotten first);
`host_budget_max_procs` / `host_budget_max_rss_mb` / `host_budget_max_fds` (all
0) cap what the host budget admits across pooled, private and fallback
backends, where `0` means derive processes from the memory the gateway reads at
spawn (host total RAM, clamped to a container memory limit when one is set; 150 MB
per backend) and descriptors from the daemon's soft limit (processes never below
`max_backends`; memory left unbounded). The loader clamps them (floor ≥ 1,
ceiling ≥ floor, budgets ≥ 0). Semantics and the wire protocol they govern:
[`docs/architecture/mcp.md`](../../architecture/mcp.md#admission-before-allocation).

### A field that restarts one part alone

Between a hot field and a `restart=True` one sits a field whose part restarts by
itself: `_meta(..., component="<name>")` names the part, a key of
`config/component_parts.py::PARTS`, which holds its label and what restarting it
interrupts. The rest of Kiro Crew, open chats included, keeps running.

- The schema carries it as `x-meta.component` and `ConfigEntry.restarts_component`;
  `restarts_component(path)` resolves it through ancestors like `requires_restart`.
  A component field is never `restart=True`, so `requires_restart()` is false for it
  and the watcher accepts a subscription on it.
- `GET /api/config/schema` (and `config-baseline.json`) serve `restartsComponent`
  (the part's name) with the entry, only when set. The Settings badge
  (`SchemaRestartBadge`, `AllSettingsList`) reads it and shows the catalog's words
  for that part, "Changing this restarts <part>" with what it interrupts behind it
  (`components.restartRequiredBadge.parts.<name>`), instead of the restart pill;
  `test_every_part_has_dashboard_words` pins the English catalog's name and
  interrupts to the `component_parts.PARTS` entry `kirocrew config` prints. A
  field a part's restarter applies in place (`Part.in_place`, matched as a path
  prefix by `component_parts.applies_in_place`) carries no `restartsComponent`,
  and `restarts_part` answers `None` for it, so no surface shows a restart.
- `find_settings` rows carry `restarts_part` and `interrupts`, and a
  `setting.change` card adds a "Restarts" row and an "Interrupts" row under the
  value change (`component_restart.part_restart_rows`), so the owner sees what the
  press restarts before pressing. Each row carries `field` (`restarts_part`,
  `restart_interrupts`) and `part`, so the dashboard shows the two as one line in
  the reader's language, the badge's catalog words for that part; a part the
  bundle has no words for keeps the two English rows.
- The gateway's constructor registers one restarter per part
  (`part_restarters.register_restarters`): `component_restart.register_component`
  subscribes it on the process watcher for exactly the part's schema fields, named
  `component.<name>`, holding the orchestrator weakly. A restarter checks the change
  at once and returns its work, or `None` when there is none to wait for. The work
  runs on the gateway's `component_restart.PartRestarts` queue
  (`GatewayOrchestrator._part_restarts`), never inside the watcher's
  `APPLIER_TIMEOUT_SECS` bound: a broker stop can drain for longer than the bound,
  and a cancel in the middle of a stop would leave the part down. The queue runs one
  piece of work at a time in the order the changes came, so two quick saves never
  stop and start a part at once, and each task is kept in the orchestrator's
  `_background_tasks`. A restart of a part still waiting behind other work absorbs
  a later change to the same part: `register_component` merges the two changes
  (the first one's old values, the union of changed paths) and `PartRestarts`
  swaps the waiting work for the merged one, so three quick saves run one restart
  and one reset wave; when the merged change leaves the restarter nothing to do
  (a later save put the value back), the waiting restart is dropped
  (`PartRestarts.discard`). A restart that has started is never dropped; a change
  that comes during it queues one more. The MCP subscription switches' applier
  (`_on_mcp_subscription_config_change`) queues its starts and stops there too,
  behind a restart of the same service. A restarter that raises keeps the running
  part as it was; the watcher logs it and retries on its next tick, and
  `ConfigDeferred` retries without an error (a degraded section). Work that fails on
  the queue is logged and its paths are marked stale on the watcher, whose next tick
  runs the restarter again.
  `test/test_config_component_restart.py::test_every_component_field_has_a_registered_restarter`
  pins the schema's part names equal to `part_restarters.RESTARTERS` and each
  subscription's prefixes equal to the part's schema fields.

The parts:

| Part | Fields | What a restart does |
|---|---|---|
| `cron_pool` | `cron.max_workers` | `executors.size_cron_pool_for_gateway` builds a pool of the new size for the next script or command cron, off the event loop (its threads start as it is built); running and queued ones finish on the old pool, which then stops. The new pool is in place before the old one stops, so a cron that read the old pool just before and is refused by it submits once more, to the new one (`executors.run_in_cron_pool`). A new pool that cannot start raises and keeps the old one. `cron_queue_depth()` reads the new pool. |
| `kas_engines` | `agent.kas_api_key_sign_in`, `agent.kas_api_key_first`, `agent.kas_persist_mcp_sign_in`, `agent.kas_auth`, `agent.kas_token_path`, `agent.kas_endpoint`, `agent.kas_control_plane_endpoint`, `agent.kas_region`, `agent.kas_machine_env_drop`, `agent.native_skill_projection` | Each is read from `config.json` when an engine process starts, so the restarter runs the sweep a sign-in kind switch runs: `SessionManager.retire_kiro_identity_sessions(fingerprint=<live>, spare_children=True, defer_sessions=True, settle_flagged=True)`. Every Kiro session is marked for its next turn, so a running turn finishes on its process and no child is cancelled; engine processes take no new chat, and the warm pool and Kiro-backed companions drain. The sweep drops each marked chat's engine session pointer, as it does for an account change, so the successor starts a new engine session and the chat's history is replayed into it: a full restart would reload the engine's saved session instead. A marked chat does not keep the sweep open; any other holdout leaves it pending, and the per-turn account check retries it. With no session manager up nothing runs, and the first engine reads the new values. A degraded `agent` section defers. |
| `mcp_broker` | `mcp.extra_path_dirs` and every `mcp_gateway.*` field the daemon or the overlay rewriter reads when the broker starts: `mcp_gateway.forward_declared_env`, `mcp_gateway.socket_path`, `mcp_gateway.overlay_dir`, `mcp_gateway.idle_timeout_secs`, `mcp_gateway.max_backends`, `mcp_gateway.spawn_concurrency_initial`, `mcp_gateway.spawn_concurrency_min`, `mcp_gateway.spawn_concurrency_max`, `mcp_gateway.spawn_queue_wait_secs`, `mcp_gateway.initialize_timeout_secs`, `mcp_gateway.host_budget_max_procs`, `mcp_gateway.host_budget_max_rss_mb`, `mcp_gateway.host_budget_max_fds`, `mcp_gateway.stub_servers`, `mcp_gateway.poolable_servers`, `mcp_gateway.stub_overrides`, `mcp_gateway.cwd_use`, `mcp_gateway.cwd_use_launch`, `mcp_gateway.pool_identity_env`, `mcp_gateway.prewarm_count`, `mcp_gateway.keep_alive_servers`, `mcp_gateway.read_buffer_limit_bytes`, `mcp_gateway.response_spill_threshold_bytes` | `GatewayOrchestrator._apply_mcp_stub(restart=True)`, the stop-then-start a Share press runs, on the routed set the saved config names: the old daemon gets its drain and stops, a new one is spawned with the new values and the overlays are rewritten. A call a running turn has open to a shared server fails with a retryable error; every open chat is reset through `reset_sessions` (a busy one when its turn ends) and reloads its conversation; resource subscriptions resume from their store; a sign-in a shared server held only in memory is lost, so that server asks for it again. A change to the settings MCP Management writes and applies itself, and to nothing else, is the Share press's own apply (`restart=False`): `stub_servers` and its deprecated alias `poolable_servers`, `stub_overrides` (also written by a declared server's auto-share) and `cwd_use` / `cwd_use_launch`, matched as path prefixes (`Part.in_place`, which `part_restarters._ROUTED` reads). The schema, the card, `find_settings` and `kirocrew config set` show no restart for them. The running daemon takes an added, dropped or changed server in place and resets only the chats that need it (`_replace_mcp_targets`), and a broker already serving the configured set is left as it is, so the press's apply is never followed by a second stop and reset. A `cwd_use` answer or `cwd_use_launch` binding that differs from the one the broker last applied (its start's or in-place pass's rewrite inputs, `part_restarters._folder_answers_not_served`) names its server, which the daemon takes in place or the broker restarts for, as an approved launch does: a hand edit that clears an answer can move a target with the routed set unchanged. An answer a press applied already names nothing. With nothing routed, no broker runs and the next one reads the new values. A start that does not come up is logged and retried by the broker's own start loop, and chats reach their servers per chat meanwhile: one socket holds one daemon, so the old one cannot stay. A daemon this gateway adopted (an operator-run one) is not stopped and keeps its settings, as across a full restart. A degraded `mcp_gateway` or `mcp` section defers. |
| `mcp_subscriptions` | `mcp_gateway.resource_subscriptions.event_service`, `mcp_gateway.resource_subscriptions.remote_enabled` | `mcp_subscription_switches.restart_resource_subscriptions`, on the watcher's snapshot read again once the old service has stopped (a save made while the restart waited, a lower wake limit say, is what the new service starts on): while the switch is on and a broker runs, the resource subscription service stops and starts again on the same broker with the new values (`start_resource_subscriptions` reads `event_service` from the config it is handed, not the boot copy); with no broker up it starts again for remote subscriptions alone when `remote_enabled` is on (`start_remote_only_subscriptions`). Its store stays, so each held subscription resumes; an update still in its wake window is dropped and the next one wakes the chat. No chat is reset. A start that raises is logged and its paths are marked stale, and the watcher's retry starts the service. With the switch off, or no broker and `remote_enabled` off, nothing runs and the next start reads the new values. A degraded `mcp_gateway` section defers. |

### Which write paths kick the watcher

Every door onto `config.json` ends at `notify_config_written()`, so the dashboard,
the CLI and an `$EDITOR` save all reach the hot-apply path identically. A writer
that forgets the kick is one setting that stays silently inert until the poll
happens to notice — which is the bug class this closes.

| Write path | Where |
|---|---|
| `update_config_locked` | `config/loader_document.py` — the required path for new mutations; skips the kick when the mutate returns `None` (no write); an optional `after_write` callback runs inside the lock only after the rename committed, and its exceptions propagate |
| `KiroCrewConfig.save()` | `config/loader_config.py` |
| `_persist_config_migration` | `config/loader_writeback.py` — a boot migration is a config write like any other |
| `refresh_config_meta_stamp` | `config/loader_document.py` — kicks only when the stamp actually moved (no rewrite, no mtime churn) |
| `_atomic_json_write` | `agent_parts/spec_files.py` — via `_notify_if_config_write`, and ONLY when the target resolves to `config_path()`. A safety net rather than a route: no handler writes `config.json` through it — the per-channel savers (`messaging._LockedSectionWrite`), the STT PUT and the MCP gateway-enable toggle all go through `update_config_locked`, and `TestTheAtomicJsonWriteConfigFamilyIsRatcheted` pins that population to an empty baseline so a new saver cannot reopen it |

A handler that must answer only after the new value is in force calls
`ConfigWatch.refresh_now()` (`handlers/core_config_view.py::_hot_apply_after_write`), which
forces one cycle and is a no-op before the watcher is started. The config PUT
and every per-channel saver (the `*_settings.py` owners in `dashboard/messaging_api/`,
the WhatsApp saver in `handlers/whatsapp_setup.py`) do, because their writes carry authorization: a
narrowed allow-list is applied to the running transport before the caller sees
"saved", never one poll interval after it. For a connection field the same
dispatch also drops the old client's mirror registration synchronously and
schedules its reconnect, so a request that follows the response (a WhatsApp QR
start, a mirror send) is never handed the client about to be closed. The per-tool
"Always allow" grant (`dashboard/always_allow_tool.save_grant`, shared by the MCP
tool list's toggle and the approval card) waits the same way, so the next call of
that tool is judged under the new `hooks.auto_approve_tool_identities` list with no restart.

**A two-file save runs under `live.hold()`.** Every channel saver that writes
`config.json` and then `.env` (Slack, Teams, Webex, WeCom, Feishu, Discord,
Telegram) rolls the config back when the credential write fails, through the one
shared `_write_env_or_roll_back` in `messaging_api/channel_config_writes.py`, and wraps the whole
transaction — snapshot through rollback and the `os.environ` sync — in
`with live.hold():`. Without it the
config write's own kick (`_atomic_json_write` → `notify_config_written`) wakes
the watcher while the handler is still awaiting the `.env` write, and a widened
allow-list the committed state never granted is applied to the running transport
for the length of the failing write. Under a hold the cycle records that a
reload is owed and returns without loading; the release wakes it on the
committed (or restored) file. Pinned for WeCom by `test_wecom_config_handlers.py`
(`test_the_config_and_env_writes_run_under_the_live_config_hold`), for Discord,
Telegram and the shared rollback step by `test_channel_env_write_off_loop.py`, and
for the watcher itself by `test_config_live.py`.

Tests: `test/test_config_live.py` (diff, registry, lifecycle, fingerprint,
dispatch order and scope, every write path, the schema/handler agreement), its
parts `test/test_config_live_server_appliers.py` (the
`dashboard/server_runtime/config_watch.py` appliers),
`test/test_config_live_subscriptions.py` (cancellation, the owned-applier shapes
`watch_section` / `watch_object` / `bind`, and replay on registration),
`test/test_config_live_restart_hint.py` (the `restart_required` hint, also over
HTTP) and `test/test_config_live_untrusted_documents.py` (the point-of-use
read's fallbacks and the bounded applier dispatch), and
`test/test_channels_a_hot_reload.py` (every
channel's applier, its fail-closed degrade refusal and its point-of-use reads,
parametrized over the case table in `test/_hot_reload_helpers.py`;
`test_channels_b_hot_reload.py` and `test_channels_c_hot_reload.py` carry the
per-channel claims that are not shared).

## Schema

Selected fields only, not the full schema. The authoritative per-field catalogue is
the owner modules (the `config/sections_*.py` owners, `service_sections.py`,
`memory_sections.py`, `integration_sections.py`) and `GET /api/config/schema`.

```python
@dataclass
class AgentConfig:
    approval_mode: str = "auto"    # "auto" or "interactive"; read per turn
    streaming: bool = True
    model: str = "auto"            # resolved from agent config
    spec_pins: dict[str, str] = {}  # which file an agent NAME runs when two or more specs in ~/.kiro/agents declare it, {"<agent name>": "<bare .json/.md file name>"}; coerce_spec_pins drops a path, `..`, a bad name or suffix with a warning; read at each session start (agent_spec_pins.spec_pins, load_memo); written by `kirocrew agent pin` and PUT /api/agent-spec-pins/{agent} (owner-only); both record SEL agent_spec_pin.write / .clear; see agent-host-contract.md "One name, several files"
    model_context_tokens: dict[str, int] = {}  # operator-declared served context window per EXACT agent.model id, e.g. {"server-a/org/model-7b": 32768}; value an int in [1024, 10000000], first 64 entries read, a warning per dropped entry, logged once per disk read of the config for the same text (coerce_model_context_tokens); live via model_registry.apply_operator_windows
    provider: str = "acp"          # fixed to "acp" (kiro-cli) — the only provider
    bot_name: str = ""             # the name the agent identifies as in conversations (the {bot_name} placeholder in prompts); "" = the provider's default (Kiro). Loaded through _sanitize_bot_name (sections_agent_fields.py): NFC-normalized, capped at 50 code points (_BOT_NAME_MAX), then filtered to Unicode letters (Lu/Ll/Lt/Lm/Lo), the combining marks that attach to them (Mn/Mc), decimal digits (Nd) and letter numbers (Nl, the ideographic zero) in any script, plus the ASCII space, "_", "-" and "." -- the character policy of the artifact tag rule (artifacts.md § Validation & Limits), applied as a filter that drops instead of a validator that refuses. Everything else is dropped: braces (the placeholder must not recurse), other punctuation, symbols and emoji, enclosing marks (the keycap), other numbers (², ½), controls, format characters (zero-width, bidi), the letters and marks that render as nothing (variation selectors, Hangul fillers: terminal_safe._is_invisible, the one shared table), surrogates and private-use. A non-ASCII space (NO-BREAK SPACE, IDEOGRAPHIC SPACE) becomes the plain space; a space run a removal leaves behind folds to one and a leading or trailing one is stripped; a double space the user typed is kept; the result is NFC-normalized again, since a removal can leave a composable pair adjacent. Three tag rules are not applied: compatibility forms (full-width ｋｉｒｏ) are kept as typed because a drop cannot name the plain spelling; a name may open with a separator; and a run of combining marks is not bounded, since the bound guards a chip's width and nothing draws this name. A name that filters to "" takes the default. Nothing is logged when a name changes, and the CLI `config set` echo shows the raw value (#18728 follow-ups). dashboard.bot_name is a separate field and is not filtered.
    sandbox: str = "auto"          # "auto" (default: standard tier -- namespace on Linux, seatbelt on macOS; leaves ~/.aws, ~/.ssh, ~/.kube visible for credential tooling; delegates to kiro-cli's internal sandbox on macOS when enabled) | "strict" (opt-in: also hides ~/.aws incl. sso/cache, ~/.ssh bar known_hosts, ~/.kube, ~/.config/gh and the _CC_FILES credential files; a stricter value restarts each running session under it at its next turn, a looser one applies to sessions started after the change) | "off" (skips Kiro Crew's sandbox). Any other value falls back to "auto"
    sandbox_allow_no_isolation: bool = False  # SEC-009: acknowledge running un-isolated when no sandbox backend exists; false = loud SECURITY warning, true = info-level
    soft_stop_budget_secs: float = 10.0  # seconds to wait for cooperative cancel before hard kill [0.5, 60.0]
    dangerously_skip_permissions: bool = False  # persistent all-tool approval; applied at once
    yolo_duration: str = "6h"      # duration for ad-hoc auto-approval; 30m|1h|6h|12h|24h|until_shutdown
    kas_auto_background: bool = True  # a KAS chat's start and resume state autoMoveToBackground from this (acp/kas_background_jobs.auto_background_on); false keeps a long call in its turn until the person moves it, and a message sent into the turn moves none then (acp/kas_steer_move). A cron run or a spawn_run sub-agent that reads its own jobs keeps it on. Stored false only turns it off; unreadable is on. Settings: Chat → Advanced → Move long commands to the background automatically
    agent_started_turns: bool = True  # a turn the agent starts on its own between a dashboard chat's prompts (claude only) shows as its own reply with its permission cards; read by each turn when it registers its session's watch (chat_turn/agent_started._watch_agent_turns), so a change applies from the next turn with no restart mark and no applier. false = no watch, the client's idle reader never starts, and such a reply shows under the next message as before. See claude-code-provider.md "A turn Claude Code starts on its own"
    max_subagents: int = 0         # 0 = auto: the subagent_auto_max ceiling (3 when host memory cannot be read); memory bounds starts beneath it (spawn_min_memory_gb). With spawn_min_memory_gb <= 0 the floor is off and auto is sized from memory (compute_memory_sized_parallel_cap). Fixed pins load in [3, 64]
    subagent_auto_max: int = 32    # the count ceiling when max_subagents=0 (provider concurrency / fd / PID stand-in; not sized from memory while the spawn floor is on, and capping the memory-sized figure when spawn_min_memory_gb <= 0 disables it); also caps the TaskRunner's memory-sized auto value. Load-time clamped to [3, 64]
    subagent_timeout_secs: int = 0  # per-run wall-clock deadline, captured when the run starts (a reload applies to the next run); 0 is no deadline; a positive value below 60 is raised to 60, with no upper bound
    subagent_max_credits: float = 5000.0  # credits one run may spend before it is stopped with its partial result kept; 0 is off; only a credit-billed harness counts toward it
    subagent_max_depth: int = 4  # DEFAULT_SUBAGENT_MAX_DEPTH (config/sections_agent_capacity.py); deepest sub-agent a spawn may create (a root session's child is depth 1). Range [1, 10]; a value outside it is refused at load (warned, default applies), never clamped. Live: point-of-use read (subagent_parts.run_limits._max_spawn_depth reads live.snapshot() at the admission gate). See modules/subagent.md § admission order
    subagent_result_ttl_secs: int = 3600  # seconds a delivered subagent's result.txt is retained before the reaper prunes it
    chat_turn_timeout_secs: int = 14400  # wall-clock ceiling for one chat turn. Load-time clamped to [300, 86400]; the ACP prompt wait follows it (resolve_prompt_timeout)
    tool_approval_timeout_secs: int = 600  # how long a chat turn waits for a human to answer a tool-approval prompt. Load-time clamped to [30, 7200] AND to 60s below chat_turn_timeout_secs
    deny_override: bool = True     # offer the deny-rule override card (dashboard/deny_override.py). Read on each request (deny_override_enabled), no restart. false = every deny-rules refusal is final at once, session overrides stop applying (they apply again on true, until the slot ends), and a card already showing cannot grant. A present non-bool loads as false; a load whose degraded_sections holds "agent" or the whole-config marker reads as false (sticky until restart, like member_dispatch). See security.md "A person's in-session override"
    apps_builtin_adoption: dict[str, dict] = {}  # gateway-written marker per adopted former built-in: {"state": "granting"|"adopted", "repository", "commit" (40-hex), "addedName", "setRepository", "removedLocal" (bools: what the adoption grant changed, read by its rollback)}. Keys must match execution.APP_NAME_RE, values exactly that shape, else the entry is dropped; capped at 512 (builtin_adoption_markers.coerce_adoption_markers). Read on demand (no restart mark), base UNION effective so an overlay cannot hide an entry; an "adopted" entry is never removed, which keeps an uninstalled adopted app from coming back. Not shown in Settings. See app-kit-platform.md § Former built-in adoption
    apps_builtin_adoption_nav: dict[str, dict] = {}  # gateway-written {"route", "icon"} per adopted former built-in: the pin's legacyNav, recorded when its marker becomes "adopted" (and at APPLY for an adopted record that lacks it), so /api/apps keeps answering legacyNav once no pin row names the app. Held to the pin's legacyNav shape (builtin_adoption_pins.legacy_nav_error) and capped at 512, else the entry is dropped; a key of its own because an older build drops any marker with a seventh key
    apps_never_adopt_backend_listener: bool = False  # opt-in: when true, never adopt or re-bind a healthy app backend listener this gateway did not start in this run; off adopts any healthy listener, and so does a config that fails to load
    apps_ui_stream_timeout_secs: int = 30  # total transfer deadline for one response body on the unauthenticated /apps/<app>/ui/ route. Load-time clamped to [5, 600]; read per request through the config memo, so an edit applies to the next file (live), and no off switch — the route has eight descriptor permits and this deadline is what stops a client that quits reading from holding one indefinitely
    apps_ui_protected_copy: bool = False  # opt-in: the /apps/<app>/ui/ route serves .js/.mjs from the gateway's protected copy (member-records/app-ui/<app>/) instead of the app's folder. Off = main's behaviour; read per request (live). See App Kit platform contracts §18
    task_queue_enabled: bool = True   # persist every accepted subagent spawn to $KIROCREW_HOME/tasks/tasks.db before its id is returned; memory pressure defers instead of refusing, and with false (or no store) a floor miss also queues, in memory. false = the in-memory spawn queue, for one release (tasks.db left in place, unread). See modules/taskq.md
    task_dispatch_window: int = 64    # max queued spawns held in memory; the rest are rows read FIFO as the window drains. Load-time clamped to [1, 4096]. Live: SubagentManager.apply_limits sets the open store's window (TaskStore.set_window) for its next refill; a smaller one drops no row
    task_store_journal_mode: str = "auto"  # tasks.db SQLite journal: "auto" = WAL locally, DELETE when $KIROCREW_HOME is on a network filesystem; "wal" | "delete" force one (RFC overload-resilience §13 Q6 reversal). Unknown -> "auto"; restart=True
    admit_wait_secs: int = 30         # admitted -> queued after this, and the longest a memory-deferred spawn waits before its re-check (a memory event re-checks it sooner). Load-time clamped to [1, 3600]. Live: read at each wait by the subagent pump and the runner admission (SubagentManager.apply_limits, RunnerAdmission.admit_wait_secs)
    subagent_queue_max_wait_secs: int = 1800  # DEFAULT_SUBAGENT_QUEUE_MAX_WAIT_SECS; longest a spawn deferred by spawn_min_memory_gb stays parked (spawns are not gated on the memory posture tier) (time spent eligible, queued for a slot, is not counted) before it ends as 'never started: waiting for memory' (delivered, depth 0). Also the per-start and per-episode bound of the macOS kernel memory-pressure hold. 0 = no bound. Load-time clamped to [0, 86400]. Live (SubagentManager.LIVE_CONFIG_PATHS). See modules/subagent.md § Durable task queue and § macOS: the kernel memory-pressure hold
    start_collect_timeout_secs: int = 300  # how long the session-start gate's StartCollector keeps a timed-out session/new (row `recovering`) to adopt a late answer before the attempt is abandoned. Load-time clamped to [10, 3600]; restart=True
    session_start_concurrency: int | str = "auto"  # ACP session/new requests outstanding per gateway event loop (SessionStartGate; not adaptive). Queue time behind it is not start time. "auto" is sized at boot by session_start_sizing: clamp(min(cpus // 4, available_GB // 3), 2, 16), cpus = affinity capped by cgroup v2 cpu.max, and widened when a later host reading finds more memory available (start_gate_widening; the two cold-start widths below follow); an integer is load-time clamped to [1, 64]; junk falls back to "auto". Live: the gate's next lookup resizes it (acp.runtime_start._follow_live_setting, PrioritySemaphore.resize), a narrower width admitting no new start until fewer hold a permit and cancelling none, a change to "auto" sized from the cached host reading; the two cold-start widths below and the subagent startup bound follow (SessionManager._on_config_change, SubagentManager.LIVE_CONFIG_PATHS)
    child_env_defaults: dict[str, str] = {}  # env vars set on every spawned kiro-cli child (AcpRuntime via KiroHarness/KasHarness.apply_spawn_env, auxiliary AcpClient via _resolve_spawn_env(kiro_api_key=True)) ONLY when the key is absent from the inherited env (ambient or per-session overlay; an explicit empty value wins). Applied before the agent-env scrub. A name left out of this map gets the host-sized default min(cpus, 4) (host_task_sizing.thread_pool_env_defaults) only where the agents slice's task ceiling is in force (host_task_sizing.task_ceiling_in_force, i.e. sandbox._probe_cgroup_scope); elsewhere (macOS, Windows, Linux without the slice) no default is set; a value set here wins, e.g. {"TOKIO_WORKER_THREADS": "8"}. Allowlist only (CHILD_ENV_DEFAULT_NAMES): TOKIO_WORKER_THREADS and RAYON_NUM_THREADS, each a decimal integer string (ASCII digits, nothing stripped) in [1, 1024], stored as str(int) ("04" -> "4"); any other name or value is dropped with a warning (key named, never value). Live (next spawn). See acp/child_env_defaults.py
    env: dict[str, str] = {}  # agent.env: operator env vars laid over the inherited gateway env of EVERY agent child (every backend, both drivers) by the shared launch tail (acp.launch.launch via acp/agent_env.py::agent_env_overlay), so shell tool calls and agent-started MCP servers inherit them. Precedence: gateway env < agent.env < request.extra_env < the driver's env_before_scrub (session identity, credential repair) < scrub_agent_subprocess_env (still removes any denied name) < everything set after the scrub; the set-if-unset defaults (child_env_defaults in env_before_scrub, inject_xdist_auto_cap's PYTEST_XDIST_AUTO_NUM_WORKERS after the scrub) only fill a name agent.env left unset, so agent.env wins over them. For non-sensitive values only (proxy, CA bundle, AWS profile, registry). Refused at SAVE by the config publish floor (config.loader._refuse_agent_env_entries, reached by every writer -- kirocrew config set in each form, every dashboard write, KiroCrewConfig.save): sections.agent_env_write_refusals applies the same per-entry rule as the load path plus the scrub check, and ConfigWriteRefused names each refused key and its reason (never a value) with nothing written; a write that leaves an on-disk mapping holding a refused entry exactly as it found it publishes with a warning, and an unreadable prior file refuses. Dropped with a warning (key named, never value) at load by sections.coerce_agent_env: a non-POSIX-identifier name, a non-string or NUL-bearing value, a name in AGENT_ENV_DENIED_NAMES / AGENT_ENV_DENIED_PREFIXES / AGENT_ENV_DENIED_SUFFIXES unless it is in AGENT_ENV_DATA_ONLY_NAMES (GIT_TERMINAL_PROMPT, GIT_SSL_CAINFO) (upper-cased compare; refused are the names Crew or the sandbox sets and the names known to make the loader, a shell, a runtime or a tool run code the command did not name -- a denylist that narrows that class and cannot close it; toolchain selection such as JAVA_HOME or CC is accepted: process identity and paths Crew/the sandbox sets, LD_ / DYLD_ / GCONV_PATH / GLIBC_TUNABLES / OPENSSL_ / KRB5 loader and C-library hooks, DBUS_*_BUS_ADDRESS and SYSTEMD_ read by the pre-sandbox cgroup scope, shell start-up and option names BASH* / ENV / SHELLOPTS / PS0-PS4 / ZDOTDIR / IFS, runtime hooks PYTHON / PERL / RUBY / GEM_ / LUA_ / NODE_OPTIONS / JAVA_TOOL_OPTIONS / COR_ / CORECLR_, GIT_ / SSH_ / XDG_ namespaces, config files that name a program such as AWS_CONFIG_FILE / KUBECONFIG / DOCKER_CONFIG, and every name ending PATH / LIB / LIBS / MODULE / MODULES / OPT / OPTS / OPTIONS / FLAGS / _PRELOAD / COMMAND / SHELL / EXECUTABLE / EDITOR / PAGER / ASKPASS / BROWSER / _RSH / WRAPPER / RUNNER / CONFIG / CONFIG_DIR / CONFIG_FILE / CONFIG_HOME; KIROCREW_ / KIRO_ / DSH_ / OPENCODE_ namespaces), a harness sign-in home override (every name in agent_sdk.host_auth.home_override_env_vars(), because the credential read gate anchors those from the gateway's own environment), and a credential-shaped name (AGENT_ENV_CREDENTIAL_CLASS: a _-separated name segment that is or ends in KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL, optionally plural or numbered, case-insensitive -- API_KEY, GITHUB_TOKEN, APIKEY are refused, GOPRIVATE and TOKENIZERS_PARALLELISM accepted) because values are plaintext in config.json; dropped at spawn by agent_env_overlay: a name sections.agent_env_scrub_removes() matches (sandbox.agent_env_scrub_prefixes(), upper-cased compare). Unreadable config applies nothing. Live (next agent spawn; a change also parks the shared background runtime, SessionManager._on_config_change -> retire_for_spawn_change).
    cold_start_concurrency: int | str = "auto"   # background cold starts one SessionManager runs at once (_start_sem; a person's start has one more reserved permit). "auto" = the effective session_start_concurrency width clamped to [4, 16] (cold_start_sizing). Integer load-time clamped to [1, 32]; junk -> "auto". Live: SessionManager._on_config_change takes the host reading if none was taken yet (session_start_sizing.host_capacity, off the loop), then resizes _start_sem (PrioritySemaphore.resize; a narrower width cancels no start)
    runtime_spawn_concurrency: int | str = "auto"  # ACP runtime spawn + initialize handshakes per gateway event loop (cold-start admission). "auto" = half the effective session_start_concurrency width clamped to [2, 8]. Integer load-time clamped to [1, 32]; junk -> "auto". Live: SessionManager._on_config_change republishes it and the loop's next spawn lookup resizes the admission (PrioritySemaphore.resize; a narrower width cancels no spawn)
    lane_weights: dict[str, int] = {}    # per-lane weight overrides keyed by root session key or 'system'; unlisted lanes weigh 1, and a weight shapes the share of picks and, while a lane waits for memory, that lane's share of running dedicated subagents, never a hard cap. Each value load-time clamped to [1, 64]; non-string and empty keys dropped. Live
    child_reserve: int = 1               # execution slots a depth-0 task may never take while a nested task is queued or a parent waits on children; also lifts an adaptive squeeze to adaptive_floor + child_reserve while a parent waits (never above max_subagents). 0 disables. Load-time clamped to [0, 8]. Live. See modules/subagent.md § Fairness lanes and the child reserve
    recovery_backoff_base_secs: float = 2.0    # first retry delay of the shared recovery ladder (tool call / backend / ACP runtime) and of a dependency wait; doubles with equal jitter. Put on the process ladder by `recovery.ladder.configure_default_ladder(cfg)` in `GatewayOrchestrator._init_subagents` and again by its `recovery.ladder` applier on each saved change (counts kept), and on the dependency coordinator by `SubagentManager.apply_limits`; the gatewayd supervisor's rung is pinned and does not follow it, and the two import-time readers (`acp/client_timeouts._ACP_RESPAWN_BACKOFF_S`, `taskq/model.recovery_backoff_secs`) keep the static defaults. Load-time clamped to [0.1, 60]; live. See modules/session.md § Recovery ladder
    recovery_backoff_max_secs: float = 120.0   # cap on that delay; a server retry hint is honoured up to it. Same seams and same exclusions as the base. Load-time clamped to [1, 3600], never below the base; live
    adaptive_concurrency: bool = True        # run the adaptive concurrency controller: a runtime execution cap beneath max_subagents (the ceiling, never written; starts AT it; cut only by failing work, never by loop lag or memory) plus the MCP daemon's spawn-gate capacity. false = user cap only. Live. See modules/adaptive-concurrency.md
    adaptive_concurrency_mode: str = "aimd"  # "aimd" | "fixed" ("fixed" pins both caps at their initial values, the execution cap at its ceiling -- the one-flip reversal). Live
    adaptive_floor: int = 1                  # lowest execution cap under sustained work pressure. Load-time clamped to [1, 64]. Live
    adaptive_initial: int = 4                # Inert (not flagged deprecated: every save writes it): the execution cap starts at its ceiling. Load-time clamped to [1, 64] and preserved on save
    adaptive_slow_start: bool = True          # before the first corroborated pressure, double a cap below its ceiling per clear 5 s window instead of +1 per 30 s, bounded by max_subagents. Live
    # AIMD tuning uses fixed constants in adaptive/policy.py.
    controller_sample_secs: int = 5          # adaptive controller sampling interval. Load-time clamped to [1, 300]. Live
    dependency_max_attempts: int = 20          # coordinated probes a dependency scope gets before every waiter is failed. Load-time clamped to [1, 1000]
    dependency_wait_deadline_secs: int = 3600  # wall-clock ceiling on one dependency wait; 0 = attempts cap only. Load-time clamped to [0, 86400]
    dependency_wake_per_tick: int = 0          # waiters released per wake tick after the recovery probe; 0 = the current effective admission capacity. Load-time clamped to [0, 4096]
    dependency_wake_spacing_secs: float = 1.0  # pause between staged wake ticks. Load-time clamped to [0, 60]
    request_limit_gate: bool = True            # on by default (RFC provider-throttle-queue §4.6): one gate paces every Kiro prompt once Kiro sends its per-user limit (USER_REQUEST_RATE_EXCEEDED): one shared cool-down, a learned cap on prompts in flight (halved per throttled window, half as much again per clean 10 s), typed turns first. false = every prompt sent at once. Live. See modules/acp-client.md § Kiro request limit gate
    request_limit_wait_secs: float = 900.0     # how long a chat turn Kiro throttled for that limit keeps re-sending through the gate before the throttle row. Load-time clamped to [0, 86400]. Live
    interactive_command_policy: str = "cancel"  # "cancel" | "wait": what the tool-stall watchdog does when a stalled shell command is classified waiting_input -- cancel that call non-lethally and re-drive with a non-interactive hint, or announce waiting_input once and keep the turn open (bounded by the turn ceiling). Never answers the prompt. An unknown value loads as "cancel". Read by _load_watchdog_settings (new handles + hot-apply). See modules/acp-client.md § Interactive-command policy

@dataclass
class SessionConfig:
    timeout_secs: int = 3600       # 60 min idle timeout (DEFAULT_SESSION_TIMEOUT)
    automated_idle_timeout_secs: int = 0  # idle timeout for a session whose last released turn declared a trigger other than user (session_idle_clock.idle_limit); used only when shorter than timeout_secs; 0 off. Load-time clamped to [SESSION_TIMEOUT_MIN, SESSION_TIMEOUT_MAX]; read at every sweep. See session.md "Idle cleanup".
    idle_exempt_keys: list[str] = []  # session keys the idle sweep never expires on the clock (a dashboard chat is dashboard:<sid>; a tab linked to a cron job or channel thread uses that link's key, e.g. cron:<job>, per chat_utils.session_key_for). Loaded as stripped non-empty strings, at most IDLE_EXEMPT_KEYS_MAX (= POOL_SIZE_MAX, 10: each listed key can keep a whole kiro-cli process tree running, the warm pool's per-entry cost) keys of at most IDLE_EXEMPT_KEY_MAX_CHARS (512) characters each; a longer key is dropped rather than truncated, and one warning is logged per disk read of the config when any key is dropped; a non-list loads as []. Read at every sweep. A listed dashboard or cron-linked session is still reaped when its tab closes (a channel thread's session is channel-owned, so closing its viewer never reaps it), and the RSS recycle, when enabled, still applies. A listed key that never had a tab, such as a cron job run without one, is reaped on neither axis, even after its job is deleted; that recycle or a restart still ends it, and so does the identity sweep (retire_kiro_identity_sessions, which reads no list). Before each session acquire (chat_turn.account_identity._retire_sessions_on_identity_change: the dashboard chat turn runs it, and SessionManager.get_or_create, open_task_session and try_acquire run it before every other acquire) it retires a kiro-backed one once the live Kiro account is no longer the one it was spawned under, except that an acquire other than a dashboard chat turn touches no session when the live fingerprint is empty without proving a sign-out (a social login the reader cannot identify, an unreadable or relocated store); a Kiro sign-out from the dashboard (kas_login._retire_runtimes_after_sign_out) runs it with no live account, which retires every idle kiro-backed session at once, whatever account each signed in with; a busy session is flagged and retired later. See session.md "Idle cleanup".
    empty_response_auto_continue: bool = True  # after TWO consecutive empty model responses, auto-send synthetic "continue" nudges on the same live session (transcript-visible notice; count bounded by empty_response_max_continues; the config gate fails OPEN to the default so a config-load hiccup cannot disable self-healing). See session.md "Empty-response recovery ladder".
    empty_response_max_continues: int = 1  # how many continue nudges may run back to back before the give-up card (EMPTY_RESPONSE_MAX_CONTINUES_MIN/MAX; load-time clamped to [1, 10] so a hand-edited 0 cannot disable recovery and a large value cannot arm an unbounded ladder). Default 1 keeps the pre-knob behavior byte-identical; above 1 the notice numbers each recovery ("recovery 2 of 3").
    autocompact_pct: float = 70.0  # context usage % at which auto-compaction triggers (DEFAULT_AUTOCOMPACT_PCT). Load-time clamped to [5.0, 90.0] (one constant pair shared with the dashboard write gate)
    idle_compaction: bool = False  # compact an idle dashboard chat once, shortly before its backend's prompt cache expires (session.md, "Idle compaction before cache expiry"). Read off the manager's live _cfg at each turn end and each fire; turning it off cancels every pending idle timer (config_apply._on_config_change). Editable from Settings → Chat → Advanced, Context card, as the Compact Idle Chats Before Cache Expiry switch below Auto-Compact Threshold (a bool row of _EDITABLE_CONFIG)
    idle_compaction_min_context_pct: float = 50.0  # context usage % below which an idle chat is left alone; below about 40% on kiro a compaction costs more than the cold resend it saves (rfc-idle-compaction-before-cache-expiry.md, section 2.3). Load-time clamped to its own [40.0, 90.0] pair, IDLE_COMPACTION_MIN_CONTEXT_PCT_MIN and IDLE_COMPACTION_MIN_CONTEXT_PCT_MAX in config/sections_limits.py, so a value below 40 loads as 40. Editable from the Idle Compaction Minimum Context field under that switch, disabled while the switch is off; its _EDITABLE_CONFIG row clamps through the loader's own _safe_float and returns a clamp_notice, so the write stores what a load of the same value produces
    pool_size: int = 0             # pre-warmed kiro-cli processes kept ready for instant session start; 0 (the default) disables. Single source of truth: DEFAULT_POOL_SIZE, read by both the field default and load()'s file-parse fallback. Load-time clamped to [0, 10]
    kas_delete_delay_secs: int = 0  # on kas, seconds a task-runner session's record and a reused workflow worker's previous conversation stay on disk after the session ends, before the released_sessions sweep deletes them; 0 (the default) deletes at once, as does a process the sandbox launched (sandbox_launch_mark). Load-time clamped to [KAS_DELETE_DELAY_SECS_MIN, KAS_DELETE_DELAY_SECS_MAX] = [0, 86400]. Point-of-use reads: open_task_session reads SessionManager._cfg (kept current by the session applier) as each task session opens; the workflow worker reads KiroCrewConfig.load() before each reuse. Needs an engine that advertises sessionCapabilities.close. A record that comes due while another backend is selected waits until kas is selected again. See session.md "Released KAS session records".
    watchdog_rss_max_mb: int = 4096   # DEFAULT_WATCHDOG_RSS_MAX_MB: recycle a session when its process tree RSS exceeds this many MiB; 4096 sits above a fresh tree with up to about 25 local MCP servers (about 0.6 GB plus 0.11 GB per local server, measured on Windows) and still bounds a runaway one; a runtime over it at the watchdog's second reading of its process (many servers, or a first turn that made it large) is held at its own footprint, with no notice, and recycled only past twice that; not one read under it more than two and a half of the cleanup loop's longest ticks (750 s) before, which has grown, and not one whose chat has a recycle record when it is first read, which the rebound rule and the ceiling judge alone; 0 disables; the internal background runtime recycles once it grows past BACKGROUND_RSS_FALLBACK_MB (1536), or past this value when it is lower. Busy sessions (turn in flight) are never recycled, and neither is a parent whose sub-agents are still running, queued, or delivering their results on its runtime. A session that keeps growing back over it is held after three recycles in a row and its chat names this setting (session.md "RSS-threshold recycle").
    pressure_recycle: bool = False  # the idle session pressure recycle (session_pressure_recycle): while the memory guard trigger holds and the guard finds no tree to stop, recycle idle sessions one per pass. Read live from cfg.session each notifier sample, so no applier and no restart.
    pressure_recycle_hold_secs: int = 60  # how long the guard trigger must hold before an episode starts; clamped 10..3600 at load.
    pressure_recycle_min_idle_secs: int = 1800  # the idle floor a candidate session must pass; clamped 300..86400 at load.
    pressure_recycle_stop_psi: float = 5.0  # stall figure at or below which an episode ends, once the posture is neither tight nor critical; clamped 0..10 at load.
    watchdog_end_leftovers_mid_turn: bool = False  # a session over watchdog_rss_max_mb DURING a turn whose memory is held by processes in its runtime's session but outside its process tree (a timed-out shell command's job, reparented to init; on Windows, a member of the runtime's Job object whose parent exited): False logs them and posts one notice per turn; True also ends them then (Linux, pinned pidfd signals). Off by default because such a process can be deliberate background work. Read at the point of use, every cleanup tick (session_cleanup_leftovers.end_mid_turn_enabled), so no applier and no restart.
    harness_background_hold_secs: int = 3600  # DEFAULT_HARNESS_BACKGROUND_HOLD_SECS: how long after a harness (Claude Code) launches background work (a Workflow or backgrounded Bash) the idle sweep and the RSS recycle still keep its session (session_background_hold.background_hold_secs, read every sweep). Load-time clamped to [HARNESS_BACKGROUND_HOLD_SECS_MIN, HARNESS_BACKGROUND_HOLD_SECS_MAX] = [300, 86400] with a warning; non-int loads as the default. Config-file-only (no dashboard write path). An idle-sweep reset past the hold posts the recycle notice naming the launched work. See session.md "Harness background work".
    max_per_creator: int = 50  # DEFAULT_MAX_PER_CREATOR: how many live sessions one creator (a Bot's own chat, a conductor) may hold; the default of `dashboard.state.MAX_SLOTS_PER_CREATOR`. Load-time clamped to [MAX_PER_CREATOR_MIN, MAX_PER_CREATOR_MAX] = [10, 450], one pair shared with the Settings write gate (`_EDITABLE_CONFIG`) and the `_SECURITY_BOUNDED_FIELDS` sweep; a value that is not a whole number loads as 50. The ceiling is `MAX_LIVE_SLOTS` (500) minus a reserve of 50, so one creator can never hold every live session. Read at each create, fork, revive and handoff through `dashboard.state.max_slots_per_creator` (the watcher's snapshot when armed, else a load), so a change needs no restart. Settings > Chat > Sessions > Sessions per creator

@dataclass
class TaskRunnerConfig:
    enabled: bool = False          # Task Runner's switch (Settings > Display > Sidebar): false hides its rail row and refuses every new start; only a literal true is on; off on a new install, an upgraded one keeps its state (stored once at the gateway's start); read at each start (taskrunner.md, app-kit-platform.md "Folding a built-in into core")
    max_parallel_steps: int = 0    # 0 = auto; a positive value only lowers the host-safe cap
    workspace_dir: str = ""       # empty = per-run workspace; otherwise the validated absolute target directory
    test_command: list[str] = []  # argv run after each step, no shell; malformed = []; each run entry adopts a change, a run in flight keeps its own (taskrunner.md "Test verification", "Live config")
    require_verification: bool = False  # only an exit-0 test run lets a step pass; strict `is True`; adopted at each run entry like test_command

@dataclass
class MemoryConfig:
    embed_rebuild_generation: str = ""  # managed explicit-apply request; each store acknowledges after invalidation
    embed_model_stamp: list[int] = field(default_factory=list)  # managed device/inode/size/mtime_ns/ctime_ns; empty means unverified
    embed_model_legacy_ids: list[str] = field(default_factory=list)  # managed compatibility labels retained across restarts; explicit model apply clears them and rebuilds inherited vectors
    history_idle_hours: float = 3.0  # consolidate history after N hours idle
    history_max_days: int = 365      # prune daily history files older than this
    persistence_enabled: bool = True # global switch: off = no automatic memory writes (lessons, consolidation, task-runner) AND no stored memory/lessons injected
    writes_enabled: bool = True      # off = the same automatic writers persistence_enabled stops, while injection and memory_recall continue (read-only memory)
    lesson_extraction_enabled: bool = True  # off = consolidation (default and member stores) and the task runner save no extracted lessons; other writes and learn_add continue
    show_lesson_sweep_notice: bool = False  # on = the saving chat shows a line naming a lesson the contradiction sweep removed; the sweep and the agent's learn_add / learn_list notice run either way
    kind_routing: str = "enforce"    # off | enforce (default enforce since 2026-11-20): whether consolidation tags each project.* write with a kind (fact/event/state) in one separate label call and what it does with it; the consolidation prompt is the same under every mode; off makes no label call and writes every item, enforce labels them before the writes and skips state items; unknown values, including the removed shadow, read as enforce (memory_kind_routing.py)
    pref_kind_routing: str = "off"  # off | shadow | enforce: whether consolidation's pref.* / user.* creates and updates get kind routing's state label (same label call and rules, memory_pref_kind_routing.PREF_KIND_RULES swaps only the "always facts" line); enforce adds PROMPT_RULE to the consolidation prompt and drops a state item before the writes, shadow keeps off's prompt and writes and labels after the writes into a capped log (memory_pref_kind_log:); deletes, user_explicit writes and the preferences file are never routed; unknown values read as off (memory_pref_kind_routing.py)
    extraction_instructions: str = ""  # free text the consolidation prompt carries as one fenced block after the fixed rules (what to keep, what never to store); empty keeps today's prompt byte for byte; non-text reads as empty, a Unicode space separator (Zs) reads as a space and a line or paragraph separator (Zl, Zp) as a newline, every other character str.isprintable() refuses except newline and tab is dropped (control and format characters among them), text past 2000 characters is cut (memory_sections.extraction_instructions_from, history_consolidation_span._extraction_guidance_block)
    lesson_origin_gate: str = "enforce"  # off | enforce (default enforce since 2026-12-07): whether a lesson from a consolidation span with no person-sent turn, or a learn_add an agent or automatic turn triggered, may be a standing rule; enforce stores it on_topic, off keeps the submitted tier; a span with a person-sent turn keeps its tiers (the per-lesson check is lesson_tier_policy); unknown values, including the removed shadow, read as enforce, and config validation maps a stored shadow to enforce before its enum check (memory_sections.SHADOW_RETIRED_STAGES) so it logs no warning (memory_origin_gate.py)
    fact_origin_gate: str = "enforce"  # off | enforce (default enforce since 2026-12-15): whether a pref.* / user.* semantic item (write or delete) or a preferences_update from a consolidation span with no person-sent turn is applied; enforce drops them and keeps daily counts (memory_fact_origin_log:counts:), project.* and episodic items are never gated; off writes them as before; unknown values, including the removed shadow, read as enforce, and config validation maps a stored shadow to enforce before its enum check (memory_sections.SHADOW_RETIRED_STAGES) (memory_fact_origin_gate.py)
    defer_unattended_consolidation: bool = False  # on: an automatic consolidation pass (threshold, idle, session end) over a span no person sent a row of (memory_origin_gate.has_human_turn) returns _CONSOLIDATION_DEFERRED with no model call, unless the span holds 120 rows (DEFER_MAX_ROWS) or its oldest row is 24 h old or has no readable ts (DEFER_MAX_AGE_SECS); consolidate_now, the dashboard trigger, the eval runner and messaging-channel sessions never defer, nor does any pass while fact_origin_gate or lesson_origin_gate is enforce; read live per pass, strict `is True`; off reads nothing new (consolidation_defer.py)
    lesson_tier_policy: str = "off"  # off | shadow | enforce: which tier a new consolidation lesson gets; enforce stores an untagged lesson, and an always lesson whose user_quote is not found in a person's unrelayed turn or does not state the rule (embedding cosine below 0.6), as on_topic, and only its enforce asks the prompt for user_quote; off keeps today's prompt and writes, shadow writes as before, measures quotes with one bounded call after the writes and keeps a bounded log plus a learn_add re-teach count; unknown values read as off (memory_tier_policy.py)
    lesson_fold: str = "enforce"  # off | enforce (default enforce since 2026-11-20): whether the session-start rule block leaves out near-duplicate rules (memory_item_identity.same_item, visited user-taught first then newest first, each row compared only with kept leaders); off keeps every copy, enforce leaves folded rows out, prints a fold line and records the (leader, folded) id pairs in the injection receipt; a folded row is not a budget omission; user_explicit rows are never folded; a row with a NOT-clause its leader lacks stays; unknown values, including the removed shadow, read as enforce (memory_lesson_fold.py)
    pinned_memory: str = "enforce"  # enforce (default) | off: whether each session keeps pinned memory, existing memories of its own store the agent pins and unpins with the pinned_memory tool, each sent again as it reads now after every compaction and right after a mid-turn compaction on a steer-capable dashboard backend (each entry whole; past 30,000 characters together the most recently pinned that fit, the rest named to the agent on the block's last line); off stops sending and changing and keeps each chat's list; unknown values read as enforce; Settings -> Memory switch through /api/memory/settings (pinned_memory.py)
    lesson_topic_index: str = "off"  # off | shadow | enforce: an index of the rules the session-start rule block left out, after its omission line; one line per topic (top 3 distinctive words, rule count), a "more" line and a memory_recall hint, at most 1,500 chars; topics group omitted rules by stored vector (cosine >= 0.6 to the topic leader, rule-block order) or stored category, no model call and no message embedding; shadow: prompt byte-identical to off, records the would-render index (topic ids, counts, hashed members, chars) in the injection receipt; rule block unchanged; unknown values read as off (memory_lesson_topic_index.py)
    rule_authority_order: str = "enforce"  # off | enforce | newest_first (default enforce since 2026-11-20): how the session-start rule block orders its rules; off keeps the relevance order, enforce lists user_explicit rules first then the rest, the authored-before-untagged order and request relevance holding inside each group; newest_first is enforce with the 5 most recently written user_explicit standing rules at the head of the block, newest first, every other row keeping its place; an agent-triggered learn_add is user_explicit while lesson_origin_gate is off; cap and omission line unchanged; unknown values, including the removed shadow, read as enforce (memory_rule_authority.py)
    member_lesson_dedup: str = "enforce"  # off | enforce (default enforce since 2026-12-15): whether a private store folds a consolidation lesson into a live copy of the same rule (memory_item_identity.same_item); off writes every lesson, enforce skips a textual copy and retires a new near-copy with a revision before a dashboard turn receipt names it, when the matched group's leader is user_explicit or newer than it (a match with an older inferred leader keeps both and counts kept_newer), and off restores those rows on the next backfill sweep; user_explicit rows are never folded; unknown values, including the removed shadow, read as enforce, and config validation maps a stored shadow to enforce before its enum check (memory_lesson_dedup.py)
    relevance_rule: str = "enforce"  # off | enforce: which word matches admit session-start findings, task facts and activity sections; enforce counts only 3+ character words and CJK pairs and gives task facts on both stores the private store's relevance_evidence gate, off keeps the old per-block tests; rule block unchanged; unknown values, a stored shadow included, read as enforce (memory_relevance_rule.py)
    dream: str = "off"               # off | propose: Dreaming, an offline pass over stored lesson and project.* rows while no chat turn runs; off schedules and reads nothing, propose writes an approval list and run receipts to memory_meta and applies nothing; L1 (user_explicit) and L2 (user_quote) rows are never proposed for change; unknown values read as off (memory_dream.py)
    consolidation_selection: str = "newest"  # newest | relevance: which semantic rows an over-cap consolidation table shows; newest keeps the newest-first cut and reads no score or rotation cursor, relevance fills the block from the rotation, lessons, newest and relevant pools; unknown values read as newest (history_consolidation_selection.py)
    inject_memory: bool = True       # inject the stored memory block (preferences, activity index, recent-session snippets) into new-session context
    inject_lessons: bool = True      # inject the [Learned corrections] + [USER PROFILE] blocks into new-session context
    inject_lessons_per_turn: str = "off"  # off | shadow | enforce; enforce: on each message (a fresh session's first included, not a slim resume), add up to 3 matching lessons the session was not shown; shadow: add none, record them in the injection receipt; a stored true/false reads as enforce/off; requires inject_lessons
    inject_activity: bool = True     # inject the budgeted [Memory activity] block (projects, daily history (14 full days, then decayed summaries and counts to day 180), task facts, relevant episodes); requires inject_memory
    startup_recall_timeout_secs: float = 1.0  # how long a session-start build waits for a first-message embedding already running (the dashboard starts it early); past it, task facts, episodes and lessons rank by keyword. Any other build keeps context._PROMPT_BUILD_EMBED_TIMEOUT_SECS (5.0); 0 turns the early embedding off, and the early session-start memory reads with it; clamped to [0, 10]

@dataclass
class KnowledgeConfig:
    # Knowledge Library ingestion toggles. Embedding/retrieval settings live
    # under MemoryConfig (shared via create_embedder_from_config).
    auto_add_documents: bool = False                    # opt-in; agent adds documents it reads to the Global library, does not cover a bot's own library (aggregate "Auto-added" source); legacy spelling auto_ingest_doc_links accepted
    folder_ingest_chunk_budget: int = 300               # chunks per sweep for a folder source; per-source chunk_budget overrides; 0 = unbounded
    dedup_every_n_sweeps: int = 12                      # full dedup pass cadence; 0 disables
    auto_ingest_artifacts: bool = False                 # opt-in; ingest local artifacts into the KB (aggregate "Artifacts" source)
    auto_ingest_artifact_kinds: list[str] = ["markdown", "text", "html", "json"]  # reader-extractable kinds (widget/svg excluded)
    embed_timeout_secs: float = 10.0                    # retained for config compatibility; stored on the in-process embedder but bounds no call
    embed_content_budget: int = 0                       # chunk-content fold budget (chars); 0/unset -> built-in _EMBED_CONTENT_BUDGET

@dataclass
class ChannelConfig:
    activation: str = "mention"    # "always", "mention", "observe", "review", or "off"
    agent: str = ""                # per-channel agent override (empty = use default)

@dataclass
class SttConfig:
    enabled: bool = True           # on by default: the default provider needs no account
    provider: str = "local"        # "local" | "apple" | "transcribe" | "off"; a retired value degrades to "local", any other unknown value to "off" (see stt-streaming.md)
    model: str = "base"            # a kiro_crew.stt.models CATALOG name; a superseded name resolves via its alias table
    language_code: str = "auto"    # stored preference; effective_language_code resolves auto to en-US for Apple/Transcribe
    streaming: bool = True         # live partials; every provider produces them
    silence_ms: int = 700          # end-of-phrase pause; clamped to stt.limits MIN_SILENCE_MS (200)..MAX_INTERVAL_MS (5000)
    partial_interval_ms: int = 400 # live-transcript refresh cadence; clamped to MIN_PARTIAL_INTERVAL_MS (100)..MAX_INTERVAL_MS
    idle_evict_secs: int = 600     # release the resident local model after this idle; 0 = at end of recording
    threads: int = 0               # local decode threads; 0/"auto" = half the cores (cgroup cpu.max quota-capped) capped at 16; KIROCREW_STT_THREADS wins
    endpointing: bool = False      # semantic auto-submit on a complete utterance; needs streaming
    submit_on_release: bool = False  # a deliberate stop sends once the transcript settles; any provider
    slide_to_send: bool = False    # phone hold bar: up-right sends or steers; only while submit_on_release is off
    polish: bool = False           # hand the FINISHED transcript (never the audio) to a fast model; off = nothing leaves the machine
    dictation_panel: bool = True   # animated recording panel; falls back to the status bar
    dictation_note: bool = False   # end a message holding dictated words with a note for the agent (website chat-core/composer/dictationProvenance.ts)
    timeout_secs: int = 300
    transcribe_region: str = "us-east-1"   # transcribe provider only
    transcribe_profile: str = ""           # transcribe provider only; empty = default credential chain
    transcribe_vocabulary: str = ""        # transcribe provider only; custom vocabulary name, empty = none; an unusable stored name degrades to none
    transcribe_languages: list[str] = []   # transcribe provider, live stream only; 2-5 candidates (one dialect each) turn on mixed-language detection; an unusable stored list degrades to empty
    custom_model_path: str = ""            # ggml file in models/whisper to run when model == "custom"
    custom_model_sha256: str = ""          # its 64-hex sha256; without both, "custom" degrades to the default

@dataclass
class ComputerUseConfig:          # config/sections_computer_use.py
    # DISPLAY + LIMITS ONLY. There is deliberately NO `enabled` field — see the
    # note under "Computer use: no enabled field here" below.
    max_tree_nodes: int = 1200          # accessibility-tree node budget per snapshot
    max_tree_depth: int = 64            # depth budget (the walk is iterative, so this is a cost bound)
    text_limit: int = 500               # per-element text truncation (chars)
    attach_screenshot: bool = True      # default for the `screenshot` tool param
    screenshot_max_px: int = 1280       # longest-edge downscale (NOT browse's 1920 — the tree is the primary channel)
    screenshot_jpeg_quality: int = 55   # JPEG quality (NOT browse's 70); 1280/q55 measured at ~8.3K tokens vs 41K for a raw PNG
    cursor_motion: bool = False         # macOS and Windows cosmetic overlay; draws a fake cursor and grants no capability
    refresh_diff: bool = False          # an action's refresh may list only the changed rows (macOS, Windows)
    live: ComputerUseLiveConfig         # the owner's live view: enabled=False, max_fps=5
    desktop_agent: ComputerUseDesktopAgentConfig  # the desktop agent panel: speak_replies=False, start_mode="approve_for_me"

@dataclass
class AwsConfig:
    project_profiles: dict[str, str] = {}   # absolute project dir -> AWS named profile; see "Project AWS profiles" below

@dataclass
class MessagingConfig:
    use_transport: bool = True     # route inbound Slack through SlackTransport → TurnDriver → SlackRenderer (the canonical path); false falls back to the native handle_message monolith

@dataclass
class SkillsConfig:
    max_triggered: int = 0         # max skills loaded per message (>=0)
    lazy_load: bool = True         # true (default) = bounded usage-ranked index with paths and a families line; false = short eight-name skill_search entry; neither expands background admission
    # ... auto_create_from_sessions / auto_refine_on_deviation / extra_paths

@dataclass
class BrowserConfig:               # config/sections_browser.py; Settings -> Browser writes it via PATCH /api/config/kirocrew
    choice: str = "auto"           # "auto" | "user_chrome" | "kiro_chromium" | "headless"; any other value reads as "auto" with one warning per process (browser_choice_resolution)
    isolation: str = "shared"      # "shared" | "per_session"; any other value reads as "shared" with one warning per process (browser_isolation_resolution); PATCH-editable as a closed enum, and a change card orders it per_session -> shared (tightest to widest)
    live: BrowserLiveConfig        # enabled=True, quality="auto"|"high"|"medium"|"low", max_fps=60 (15|30|60; a digit string is accepted; a bool or junk reads as 60), mask_passwords=True; the screencast reads them when a stream starts
    credentials: BrowserCredentialsConfig  # enabled: bool | None = None (None follows the edition provider's default), domains: list[str] = [] (lowercase host names, at most 64; [] follows the provider's default); read by the supervisor at each Kiro Chromium start and before each agent navigation
    # The Preview tab's allowlist is dashboard.browser_local_origins (DashboardConfig): PATCH-editable as a str_list of at most BROWSER_LOCAL_ORIGINS_MAX (32) `host:port` entries (a loopback spelling or an owner-typed host name) matching BROWSER_LOCAL_ORIGIN_PATTERN; the loader's coerce_browser_local_origins drops anything else and caps the list at the same count.

@dataclass
class AppHostsConfig:              # config/sections_app_hosts.py; load-only (no Settings control)
    max_live_per_app: int = 2      # DEFAULT_MAX_LIVE_PER_APP; clamped to [0, 20]; 0 refuses every app launch
    max_attached_per_app: int = 3  # DEFAULT_MAX_ATTACHED_PER_APP; clamped to [0, 20]; 0 refuses every attach
    lifetime_hours: int = 4        # DEFAULT_LIFETIME_HOURS; clamped to [1, 72]; stamped on each app launch as expires_at
    sizes: list[str] = ["light", "light-x86"]  # DEFAULT_SIZES, the two cheapest EC2 tiers; unique non-empty keys, at most 32; one list for every lane, so the owner adds another lane's keys (that lane's own size keys) to it

@dataclass
class FilesConfig:                 # config/sections_files.py; load-only (no Settings control)
    snapshot_store_max_bytes: int = 2 GiB  # SNAPSHOT_STORE_MAX_BYTES_DEFAULT; clamped to [0, 1 TiB]; the LRU budget of dashboard/file_diff/blob_store.py (<data home>/file-snapshots/), read at each store write; 0 stores nothing

@dataclass
class TelemetryConfig:
    enabled: bool = True           # main switch for local JSONL metrics and, in the public build, their export to Kiro telemetry; off = metric call sites are no-ops, no metrics written or sent
    local_dir: str = ""            # local JSONL shard dir; empty = ~/.kiro/crew/metrics
    export_interval_seconds: int = 60  # local-exporter flush interval (>=1)

@dataclass
class DashboardConfig:
    url: str = ""                  # public URL for the dashboard (used in Slack links); restart=True
    # ... restore_sessions / bot_name / avatar / widget_density / auto_open_browser / etc.
    default_memory_mode: str = "persistent"  # persistent | incognito | temporary; default for user-created dashboard chats only
    default_approval_mode: str = "off"  # off | normal_all_chats | trust_reads | approve_for_me | trust (ALL_CHATS_VALUES; a Normal press stores `normal_all_chats`, `all_chats_stored`, and the dashboard reads it back as `normal`, `all_chats_choice`); the new-chat default, set in Settings › Chat › Sessions › Default Approval Mode (`DefaultApprovalModeSetting.tsx`; decision 2026-12-22-the-chat-approval-menu-sets-this-chat-and-the-new-chat-default-lives-in-settings.md): the approval mode the machine owner's plain New chat opens on, and the mode `POST /api/chat/all-chats-mode` applies to every open plain chat the owner drives, own picks included (`dashboard/mode_scope.py`; `approve_for_me` reaches only a chat that can hold it and is Normal elsewhere); `off` (Normal chosen in that row) opens new chats on Normal (`chat_default_mode.configured_mode`) and changes no open chat (decision 2026-12-20-the-all-chats-pill-reaches-every-chat-and-turns-off.md) (the row's **Apply to open chats** switch, turned on, sends it through that route; a mode `approval_modes` denies is left out of the choices with the policy reason, and the row is disabled when only Normal is left; the browser announces a `default_mode_refused` reply once per page load, `website/src/lib/defaultModeNotice.ts`). A Reads, Approve for me or Trust written before `off` existed keeps loading as that mode, on; a bare `"normal"` (the old default every full save wrote, `asdict` in `to_dict`) builds "off", so Normal's pill is not lit for a mode nobody pressed; the load check reads it as `off` before its enum check (`validation.validate_config_data`, step 3g), so such a config loads with no enum-violation warning and the file is not rewritten. Any other value, a wrong type or an absent key builds "off". `PUT /api/dashboard/config` takes `off` or a mode name (`ALL_CHATS_CHOICES`) and stores it through `all_chats_stored`, after it cancels a pending old-YOLO move under the All chats lock (`yolo_migration.cancel`; a drop the disk refused answers 503 `mode_not_saved` and writes nothing); the All chats press refuses 409 `all_chats_overlay_owned` while `config.local.json` sets this key; `GET` reports the mode name. Read/written via GET/PUT /api/dashboard/config (rejects values outside `ALL_CHATS_VALUES`, `invalid_default_approval_mode`; only the machine owner may write it, `is_host_owner_dashboard_request`, so a Shared Crew teammate's write, and a relayed pane's, is refused 403 `default_approval_mode_owner_only`). `POST /api/chat/slots` seeds it once, before the new slot's first frame, through `slot_approval_seed.seed_slot_approval` under the SEL caller `chat_default_mode` (`dashboard/chat_default_mode.py`): clamped to the `approval_modes` policy (a refused Reads or Trust answers `default_mode_refused: "policy"` and the chat stays on Normal), never ending a YOLO grant. A Trust start writes `_trust_owner_set` (`seed_slot_approval(owner_set=True)`): the owner chose it, so it is kept as the owner's own Trust press is; no other seeder passes it, and a create relayed through an instance pane (`instance_pane_marker.relayed_by_pane`) never starts on Trust, since a relayed pane gives no standing grant (docs/decisions/2026-12-12-the-owner-may-start-every-new-chat-in-trust.md). Only a create that asks for it (`start_mode_default: true`, which the browser sends from the person's own New chat entry points: those that pass `crewModeDefault`, plus New Incognito / Temporary, the first message on an empty chat page, a template's Chat button, a milestone's chat, and split view's and a scene's New session, through `createSlot`'s `startModeDefault` or `api.createChatSlot`'s last argument; `website/src/store/chat/newChatStartModeCallsites.test.ts` pins every create site to one kind or the other), unnamed, by the machine owner's own browser session and not a crewmate's chat (`crewmate_approval.crewmate_name_for`), an app's, a cron's, an ephemeral helper's, a work item's or an app page's gets it; a Shared Crew teammate, session_create / session_fork, channels and subagents keep how they start (rfc-default-approval-mode section 3.2). `trust` is the rfc's phase 4, accepted on 2026-12-12
    verbosity: str = "answer_only" # "default" | "concise" | "answer_only" (retired "ultra" is read as "answer_only"); anything but "default" injects a [RESPONSE PREFERENCES] block into SESSION CONTEXT for every agent (see "Response verbosity reaches every agent" below). Read/written via GET/PUT /api/dashboard/config (rejects values outside the enum). A fresh install starts at "answer_only"; an existing config keeps the level it already stores, since every full save writes the key. An unrecognized value injects nothing.
    preferred_language: str = ""  # "" (auto: reply in the user's language) | one of PREFERRED_LANGUAGES' codes, the dashboard's UI languages ("en", "zh-CN", "hi", "es", "fr", "bn", "pt", "ru", "de", "ja", "tr", "ko", "it"). A set code adds a "## Reply language" section to the same [RESPONSE PREFERENCES] block, at every verbosity level including "default". The language name in that section comes from the fixed PREFERRED_LANGUAGES table, never from the stored value, so an unrecognized value injects nothing. A set code also picks the language of the gateway-written return brief (session.md, "The four parts"), English where the brief has no row for it. Read/written via GET/PUT /api/dashboard/config (rejects values outside the enum). Independent of `language`, which sets only the dashboard UI.
    theme_mode: str = ""           # "dark" | "light" | "system" | "schedule"; empty = unset (frontend falls back to localStorage or "system")
    theme_schedule_light: str = "" # 24-hour "HH:MM" the "schedule" mode turns light, device time zone; empty = never set (07:00)
    theme_schedule_dark: str = ""  # 24-hour "HH:MM" the "schedule" mode turns dark, device time zone; empty = never set (19:00)
    theme_color: str = ""          # color-theme slug (e.g. "kiro", "emerald", "monokai"); empty = unset
    instance_label: str = ""       # a short name for this gateway: the browser tab title (`<detail> — <label> — <bot>`), a favicon of its initial on the theme accent, and the `origin` of a session transferred to another instance. Run through the bot-name sanitizer at load (letters, digits, space, `_-.`; 50 code points); empty = unset (title and favicon as before, a transfer names the host). Set it in `config.json` or with `kirocrew config set dashboard.instance_label` (not dashboard-editable); the SPA reads it from the authenticated GET /api/dashboard/branding, never /api/theme/boot, so a change shows on the next page load. A pod seed drops it.
    translucent_panels: str = ""   # the Translucent panels (Liquid Glass) switch: "on" | "off"; empty = never chosen on this workspace (the browser's own stored choice holds). See "Dashboard theme persistence" below.
    language: str = ""             # dashboard UI language, BCP-47 (e.g. "en", "zh-CN"); empty = auto-detect from the browser. See "Dashboard UI language" below.
    show_unread_dot: bool = True   # the per-row unread dot on sidebar session cards (Settings → Display → Sidebar); only a literal false hides it. Folder and aggregate unread counts are unaffected. PATCH-able via /api/config/kirocrew
    expand_linked_items: bool = False  # session cards start with their linked pull requests and issues open (Settings → Display, Session Cards section); only a literal true opens it, and pressing a card's count still folds that card. PATCH-able via /api/config/kirocrew
    command_bar_enabled: bool = True  # what the quick-search shortcut opens (Settings → General → Controls): the Command Bar launcher, or with a literal false the search palette. Replaced the former `command-bar` app's enabled state; the boot cleanup carries a record's opt-out here (apps/builtin_fold.py). PATCH-able via /api/config/kirocrew
    channels_enabled: bool = False  # whether Channels (/channels) has a sidebar row and a Search Everywhere result; only a literal true shows them. Replaced the former hidden `channels` app's enabled state; the boot cleanup carries a record's opt-in here (apps/builtin_fold.py), and `kirocrew app enable/disable channels` writes it. The page and /api/channels are served either way. PATCH-able via /api/config/kirocrew
    schedule_enabled: bool = True  # whether Schedule (/schedule) has a sidebar row and a Search Everywhere result; only a literal false hides them. Scheduled jobs run and the page is served either way. PATCH-able via /api/config/kirocrew
    bots_enabled: bool = True  # whether Bots (/members) has a sidebar row and a Search Everywhere result; only a literal false hides them. Bots run and the page is served either way. PATCH-able via /api/config/kirocrew
    folder_sort: str = "custom"    # sidebar folder order: "custom" (stored positions) | "name" (natural, 01. < 02. < 10.) | "created" (newest first). A view preference; never rewrites a folder's stored order. See "Sidebar folder order" below.
    session_sort: str = "date-desc" # sidebar session order: "date-desc" / "date-asc" (last activity), "created-desc" / "created-asc" (creation time), "name-asc" / "name-desc" (title), "manual" (the person's own drag order), "active-then-date" (running sessions first, then the rest, each part by last activity), "unread-then-date" (unread sessions first, then the rest, the same way). A view preference; pinned rows stay on top and follow the selected sort, keeping their own drag order only under "manual". See "Sidebar session order" below.
    unfiled_sessions_above_folders: bool = False  # draw the sessions filed in no folder above the folder list (true) or below it (false), in the list view's folder tree and in each board column. A view preference; the drop that removes a session from its folder works in both layouts. See "Unfiled sessions above folders" below.
    update_reminders: bool = True  # the "Remind me about updates" switch (Settings → About): only a literal false hides the top-bar update pill; a required update is shown either way. See "Update reminders" below.
    note_feedback: bool = False  # the "Let me choose how bots notify me" switch (Settings → Notifications): only a literal true stamps a Bot's note that can teach `learn_bot` and applies its learned rules. Read per delivery from `live.snapshot()`. See "Learning when to ping" below.
    onboarded: bool = False         # whether the "Choose your look" onboarding modal was completed
    import_onboarded: bool = False  # whether foreign-agent import was completed or skipped
    terminal: dict                  # the built-in Terminal tab: shell ("" = $SHELL on macOS and Linux, Windows PowerShell on Windows), max_sessions (12, server-wide ceiling), orphan_timeout_s (43200 = 12 h a shell runs with no browser attached before it and its processes are ended; floor 60), cwd ("" = the home folder), reuse_current (false; true = Run-in-terminal focuses the selected terminal and copies the command, never runs it), external_app ("" = none; one of EXTERNAL_TERMINAL_APPS, desktop app only), completion.enabled (true), plus enabled (true; false hides the panel). PATCH-able via /api/config/kirocrew
    crewmates_onboarded: bool = False  # legacy record of the retired Meet Mates flow; nothing reads it
    tips_enabled: bool = True      # feature-discovery tips (GET /api/tips/next); live-read
    tips_cadence_hours: float = 6.0    # min hours between surfaced tips (server-side gate; clamped >= 0)
    tips_snooze_hours: float = 48.0    # hours before a snoozed tip is eligible again (clamped >= 0)
    tips_recency_decay: float = 0.6    # weighted-random newer-bias decay (clamped to [0, 1])
    tips_model: str = "auto"  # model for tips generation ("auto" inherits the account's governed model)
    tips_explore_ratio: float = 0.2    # probability of random catalog pick vs personalized (clamped to [0, 1])
    tips_rotation: bool = True         # card tips rotate: at most 2 picks per tip, unseen first; 20% of installs (hash of the install id) keep the random pick (tips_rotation.py); live-read
    tips_contextual: bool = False      # contextual tips: a matching trigger picks the tip (tips_context.py); live-read
    tips_generated: bool = False       # model-written tips join the card pool (tips.py api_tips_next); live-read

@dataclass
class TelegramConfig:
    enabled: bool = False              # start the Telegram Bot API channel (long-polling) at gateway startup
    bot_token: str = ""                # @BotFather token; prefer the TELEGRAM_BOT_TOKEN credential
    allowed_user_ids: list[int] = []   # numeric user IDs allowed to drive the bot; empty = deny all (fail closed)
    soft_threshold_pct: int = 80       # prompt to /compact or /new when context passes this %
    allow_forum: bool = False          # serve supergroup forum Topics as per-Topic sessions (Slack-thread style). Fail-closed: also requires the supergroup's chat_id in allowed_forum_chat_ids, and only real Topics (message_thread_id present) are served — ordinary groups and the supergroup General chat are denied
    allowed_forum_chat_ids: list[int] = []  # numeric supergroup chat_ids permitted to run forum-topic sessions; empty = deny all groups (fail closed)
    max_text_inject_kb: int = 50       # KiB of an attached text file or document's text inlined into the prompt (IngestLimits.max_text_inject; a longer one's whole redacted text is handed over as a temp file); min 1; read per turn from the live config

# Additional top-level DTOs (not fully expanded here — see the owner modules in the Overview):
# CronHistoryConfig, TunnelConfig, InstancesConfig, HeartbeatConfig,
# WorkspaceConfig, MemoryStoreConfig, ExternalRegistryConfig,
# KiroCrewAgentConfig, SlackConfig.

@dataclass
class KiroCrewConfig:
    agent: AgentConfig
    session: SessionConfig
    taskrunner: TaskRunnerConfig
    memory: MemoryConfig
    knowledge: KnowledgeConfig
    stt: SttConfig
    computer_use: ComputerUseConfig
    aws: AwsConfig
    hooks: dict                    # raw hooks from config.json; schema-declares hooks.confirm_tools, hooks.batch_write_guard (bool, default on), hooks.batch_write_guard_commands (list, default empty) and hooks.fail_closed_unattended (bool, default off; read on each workflow step and on each sub-agent report turn of a parent no dashboard tab shows by unattended_fail_closed.py, no restart mark, no applier) so each is a recognized config entry with a default
    dashboard: DashboardConfig     # dashboard.url, e.g. "http://my-host.example.com:8080"
    auto_update: bool = True       # retired: read by nothing; an old false does not carry over
    overnight_update: bool = False # opt-in: build beside, restart onto it after local midnight
    snapshot_dir: str = ""         # snapshot output dir (default ~/.kiro/crew/snapshots)
    slack_channels: dict[str, ChannelConfig]  # per-channel config keyed by channel ID
    slack_dm_activation: str = "always"       # activation mode for DMs (D-prefix channels)
```

### Per-crew avatar override (`agents.*.avatar`)

`KiroCrewAgentConfig.avatar` is a sparse override, exactly like the per-crew
`model` and `session_color` fields: absent or `{}` means the face is derived from
the crew's name (zero migration). `_safe_avatar` (`config/sections_agent_fields.py`) is the
total coercer applied on load, in the create/update endpoints and by the roster's
`_roster_avatar`,
and it is deliberately NOT re-exported from `loader.py` — the loader's
`from kiro_crew.config.sections import (...)` list is a frozen pre-split snapshot
(`test_config_module_boundaries`), so post-split internals are reached through the
`sections` module. Four accepted shapes:

- `{"kind": "ghost", "traits": {eyes, brows, mouth, accessory, prop: str; blush,
  flip: bool; tile: "#rrggbb"}}` — string traits are truncated to 32 chars and
  are NOT checked against the frontend's trait vocabulary (the renderer resolves
  an unknown option to "absent", so a new hat needs no backend release);
  booleans must be real JSON booleans (`bool("false")` is `True`, so a
  string-typed value is read as `False`); `tile` is the one pinned value — it is
  interpolated into SVG markup, so it goes through the same `#rrggbb` validator
  as `session_color`. An all-empty trait set drops the `traits` key rather than
  storing a featureless third state, and a ghost override left with nothing but
  `kind` collapses to `{}` (the one canonical "reset" spelling). `traits` is
  therefore optional: `{"kind": "ghost", "sounds": {...}}` is valid and means
  "name-derived face, plus these per-state reactions". The ghost is the ONE tier
  that carries `motions` and `sounds` (below).
- `{"kind": "image", "v": <int>, "file": "<16-hex>.<png|jpg|webp>"}` — the crew
  wears an uploaded picture served from `GET /api/agents/{name}/avatar`; the
  file itself lives under `<data home>/run/avatars/` and the record only marks
  the choice. A picture has no face to move, so it carries no `motions`; it does
  still store and round-trip `sounds`, though the frontend plays a crew-record cue
  only on a ghost (`crewAvatarState.ts` `soundsFrom` is ghost-gated, and
  `retiredCueFrom` reports a picture or pack cue that has gone silent). `v` (a positive real int; `True` is rejected) is the cache-busting
  mtime stamp the frontend appends as `?v=`; `file` pins the exact committed,
  content-addressed variant and must match `^[0-9a-f]{16}\.(png|jpg|webp)$`.
  Wire-only keys (`promote`, `token`) never reach the record.
- `{"kind": "pack", "id": "<pack id>"}` — the crew wears an appearance pack from
  the crew library (`GET /api/appearances`, specified in
  `learn-cron-dashboard.md`, *Crew appearance library*). `id` is validated by
  `appearance_packs.safe_pack_id`, the SAME function the pack store applies to a
  directory name, so a value that persists here can always be looked up; a
  second copy of the character class is what would drift. A junk id collapses the
  whole override to `{}` rather than storing `{"kind": "pack"}`: a pack avatar IS
  its id, so an override naming no art has nothing to render. Whether the pack
  still EXISTS is deliberately not checked — config load must not touch the disk,
  and a pack deleted out of band would otherwise make the whole config unloadable
  instead of making one face fall back — so a dangling id renders as the
  name-derived ghost on the client. A pack carries its own per-state art
  (`GET /api/appearances/{id}/slot/{slot}`) and its own per-state audio
  (`GET /api/appearances/{id}/sound/{state}`), so it needs no `motions` on the
  record. It keeps accepting `sounds` as the picture tier does, so a stored value
  survives a save, though only a ghost plays it.
- `{"kind": "icon", "pose": "pose-N", "bg": "#rrggbb"}` — the crew wears a
  shipped ghost POSE over a solid background. This is the PRIMARY tier new crews
  are built with (the ghost "捏脸" builder and the pack library stay for crews
  already wearing them). The whole override is `pose` + `bg`: `pose` names one of
  the hand-drawn silhouettes in `website/src/lib/avatarPoses.ts` (`POSE_IDS`),
  `bg` is the colour painted behind it. The
  silhouette stays white and the eyes stay black — the background is the whole
  colour model, seeded from the active theme's `--accent` when the builder opens.
  `pose` is a bounded (`_AVATAR_TRAIT_MAX_LEN`), charset-safe (`_AVATAR_POSE_RE`)
  string, NOT a membership test against the shipped pose set: like a ghost trait, an
  unknown-but-well-formed value is the renderer's to resolve (`resolvePose` falls
  back to the default pose), so pinning it here would drop a pose a newer client
  wrote and wipe the face on an unrelated save. A record naming no `pose` (or a
  junk one) collapses to `{}` the way a pack with no id does — a pose IS the
  icon's whole identity. `bg` is pinned to `#rrggbb` by the same `_safe_color`
  validator `tile` uses, because it is interpolated into SVG markup on the
  client; a dropped `bg` renders the art's shipped purple. An icon is a static
  drawing like a picture, so it carries NO reaction keys (`motions`, `sounds`,
  `expressions`).

  **A pack round-trips through the editor.** The crew editor loads a
  pack-wearing crew's draft as `{"kind": "pack", "id": ...}` and sends it back on
  every save, so an unrelated save (a model change, a colour) writes the pack
  the crew already wears; a save that carries no `avatar` key at all leaves the
  record alone. `PUT /api/agents/{name}` therefore applies one rule on every
  tier, pack included: `avatar: null` and `avatar: {}` are resets that take the
  face off, a ghost with no `traits` is the name-derived face plus its
  reactions (a tier change when the crew wears a pack or a picture), and any
  other face replaces the current one. The editor sends `null` for its
  Reset to default, so the wire says the reset was meant.
  **A ghost's `motions` survive a save that does not name them**
  (`dashboard/agent_admin/avatars.py::_carry_motions_through_motionless_save`): the shipped
  editor rebuilds a ghost draft from the axes it can draw and submits exactly
  those, so a `motions` pick set through the API would be erased by the next
  unrelated save with no click that meant it. The rule is the tri-state
  `save_pack` gives a pack's cues — a payload with NO `motions` key leaves the
  stored ones alone, a payload naming the key (`{}` included) replaces them —
  and it applies only when the stored record and the validated save are both
  ghosts: a tier change is a real face replacing the old one and `motions` is the
  ghost's alone, and a reset (`null`, `{}`, the all-empty collapse) means reset.
  It retires with the frontend change that submits `motions` itself.

**Per-state reactions (`motions`, `sounds`).** Where a reaction may be stored
follows from which tier can play it, and the two keys differ. `motions` is the
GHOST's alone: it names a built-in animation of a trait-composed face, so a
picture has nothing to move and a pack animates from its own files. `sounds` is
stored and round-tripped on EVERY tier, but only a ghost plays it: the frontend's
`soundsFrom` is ghost-gated, so a picture or pack cue is silent and `retiredCueFrom`
says so. Both
are keyed on the agent lifecycle state (`working`, `done`, `error` exactly; any other
key is dropped, so a version-skewed caller cannot grow the key set):

- `motions: {"done"?: "none"|"bounce"|"nod"|"sparkle", "error"?: "none"|"shake"|"cross-eyes"|"droop"}`
  — a built-in reaction animation the frontend implements. Each state has its OWN
  vocabulary (`_AVATAR_MOTIONS`) and a value from the other state's list is
  dropped: `{"done": "shake"}` would play a failure animation on success, which is
  not what its author wrote. There is no `working` entry — the ghost's working
  animation is its idle breathing, and a reaction fires on a transition. `"none"`
  is kept as explicit stillness, distinct from an absent state, so one state can
  opt out of a motion the others use.
- `sounds: {"<state>": "none"|"chime"|"ding"|"blip"|"pop"|"pulse"}` — a
  synthesized cue preset. Unlike a trait value this IS pinned to a vocabulary,
  because the name selects a shipped preset rather than an option the renderer can
  resolve to absent. `"none"` is explicit silence, distinct from an absent state
  (also silent). No per-crew audio upload exists: a crew that needs its own audio
  wears a pack, which carries its own.

Either key is omitted from the record when validation leaves it empty, so a
stored avatar never carries `{}` for one, and a key illegal on this tier is
DROPPED rather than refused — `{"kind": "image", "motions": {...}}` loads as a
bare picture. No stored cue is lost by that rule: `sounds` stays legal wherever it
already worked, so an existing picture- or pack-wearing crew keeps the sound its
owner chose. Junk (`motions: "x"`, `sounds: {"working": 5}`, a list) is stripped
silently and never refused: the same forgiveness traits get, so a malformed
reaction costs that reaction and never the crew's whole avatar. `expressions`
(a per-state `eyes`/`mouth` pick, which `motions` supersedes) round-trips on
EVERY tier — `{"<state>": {"eyes"?: str, "mouth"?: str}}`, only those two
axes, 32-char truncation, empty strings dropped — but that round-trip is the
last of it: the picker is gone and no renderer draws it, so the key is carried
only so a record written by the previous release survives the gap until the
validator change that drops it. `sounds` on a picture or a pack is vestigial in
the same way, for the same window. `sounds` stays for the same reason on every tier, and only
`motions` is tier-gated. The roster (`_roster_avatar`) masks the string values of `traits` and
`expressions`, and an icon's `pose`, through `_roster_mask`, and leaves `motions`, `sounds` and `file`
intact — a value pinned to a closed vocabulary is not user-authored text, and
masking it would break the reaction while destroying nothing an attacker could have
put there.

Anything else — a non-dict, an unknown `kind`, a ghost override carrying no
trait, motion or sound that survives validation — collapses to `{}` on load (config.json is hand-editable,
so junk must never crash the load), while the endpoints answer a
non-empty raw value the coercer collapses with 400 `invalid_avatar` — except a
well-formed ghost override whose traits all coerce to absent, which is the
validator's own all-empty → reset rule rather than caller junk and so stores as
the canonical reset. The staging
and commit protocol behind the image tier is specified in
`learn-cron-dashboard.md` (*Crew avatars*).

### Computer use: no `enabled` field here

`ComputerUseConfig` carries display and limits only. The switch for native desktop
GUI automation lives **outside `config.json`**, on the keystone at
`~/.kiro/crew/computer_use.json` (path via `config.loader.computer_use_state_path()`,
leaf on `security._CREW_SECRET_LEAVES`):

```json
{
  "enabled": false,
  "allowed_apps": [],
  "extra_denied_apps": []
}
```

The absence is deliberate. `config.json` is a `READONLY` sandbox leaf, so an
in-sandbox shell cannot write it, but it is an ordinary settings file that every
config writer (the config PATCH, `kirocrew config set`) reaches without an owner
gate. A security ceiling there would be one settings edit away from being
lifted.

- **`enabled`** — the primary enable for full desktop observation plus input
  synthesis. A security ceiling, so it goes on the keystone: the agent's file tools
  cannot read or write it, and its shells can read it but not write it. Read with a strict `is True` identity test, so a truthy string such as
  `"enabled": "false"` does **not** enable desktop control, and the read fails soft
  to `{}` → **off**.
- **`allowed_apps` / `extra_denied_apps`** — the operator's own narrowing. These
  are the ONLY keys `PolicyConfig.from_state` reads; `enabled` is read by
  `computer_use.enable_state`.
- **`virtual_desktop`**: turns on the private desktop of a Linux gateway with no
  desktop session ([computer-use](computer-use.md)). Off by default and read with the
  same strict `is True` test (`enable_state.virtual_desktop`). Only the dashboard's
  Start and Stop setup actions write it; the config PUT refuses it
  (`virtual_desktop_read_only`). The apps Computer Use opens there run outside the
  agent's sandbox, so it is a security key of the keystone
  (`loosening_provenance._SECURITY_KEYS`): the Settings review of a hand edit lists it
  first, and Apply refuses that edit.

**There is no `allow_pointer_move` key, and writing one has no effect.** There is no
second consent switch for `click_method: "global"` (the one path that warps the real
mouse pointer) and no `capabilities.computer_use_pointer` governance row: there are no `computer_use.*` governance scopes at all, and
the state file's only other keys read are `allowed_apps`, `extra_denied_apps`,
`keep_screen_awake` (the screen hold, which grants nothing) and `virtual_desktop`
(the private desktop, above), so a hand-written
`{"enabled": true, "allow_pointer_move": false}` silently grants the pointer path —
the operator would believe they had withheld consent. What actually contains that
path is that the model must NAME the method (`auto` never resolves onto it) and every
use is SEL-audited under its own `tool_kind`. Do not re-document the flag without
re-implementing it. See [security.md](security.md), [governance.md](governance.md)
and [computer-use.md](computer-use.md).

### Project AWS profiles (`aws.project_profiles`)

`aws.project_profiles` is an operator-owned map from an absolute project
directory to an AWS named profile (`aws_project_profiles.py`). It guards against
running a command on the wrong account. It is not isolation: the agent can still
pass `--profile`.

- **Validation.** Keys must be absolute paths, and values must match
  `constants.AWS_PROFILE_NAME_RE`.
  - At load, `coerce_project_profiles` drops a bad entry with a warning that names
    the directory only. It normalizes keys with `os.path.normpath`, and the first
    of two keys naming one directory wins.
  - At save, `write_config_atomically` refuses a write that introduces a bad entry
    (`_refuse_aws_project_profiles` raises `ConfigWriteRefused`), scoped like the
    `deepseek_env` floor: a bad entry already on disk, in a mapping the write leaves
    unchanged, publishes with a warning.
  - The refusal never carries the profile value.
- **Match.** `resolve_project_binding` runs `os.path.realpath` (plus `normcase`)
  on the session cwd and on every key, then compares them component by component.
  The deepest containing key wins. `/a/proj` never matches `/a/project2`, and a
  symlink is judged by its target.
- **Bot worktrees.** A cwd in a Bot's worktree is matched as the same
  path in the repository's own checkout (`crewmate_worktree.source_path`):
  `<workspace>/worktrees/<slug>/app-<hash>/src` matches as `/repos/app/src`, so
  a worker keeps the binding on `/repos/app` and never takes one on its
  workspace. It is asked of git each time, through the sandboxed runner, with
  nothing remembered, so it holds after a restart. It applies only when git's
  work-tree top sits at `worktrees/<slug>/`, carries the name `path_for` gives
  that repository, and is registered by that repository as a worktree. Anything
  else, a repository cloned inside the worktree included, matches as itself. A
  path with no `worktrees` folder in it runs no git, and a git failure leaves the
  path as it is.
- **Injection.** `SessionAllocationService._get_or_create_impl` resolves the binding
  against the final `effective_cwd`. This happens after capability preparation and
  before the warm-pool decision. `bound_profile_env` sets both `AWS_PROFILE` and
  `AWS_DEFAULT_PROFILE` in `extra_env` to the bound name, unless the caller's
  `extra_env` already names either one. Setting both matters because botocore and
  the AWS CLI v1 read `AWS_DEFAULT_PROFILE` first, so an inherited one would
  otherwise outrank the binding.
  - When nothing binds (an empty map, no cwd, or an unmapped directory), the
    caller's `extra_env` object is handed through as-is, so the spawn environment
    and pool decision are unchanged.
  - A bound session takes `bypass_env` rather than a pooled process spawned
    without the profile.
  - `open_task_session` sends a step in a bound directory to `get_or_create`,
    because the run's shared runtime has one environment.
  - The profile the binding set is stamped on the registered `_Session` as
    `aws_project_profile` (`None` when it set none). A subagent run resolves its
    own `cwd`'s binding off the event loop (`SessionManager.project_aws_profile`
    through `asyncio.to_thread`, since `realpath` over the keys can block on a
    stalled mount) and hands it to `_sharing_plan`, which reads
    `SessionManager.aws_profile_differs_from_parent(parent_key, child_profile)`
    (no path) and takes the dedicated arm when the child binds another profile,
    or none, than the binding set on the parent, so `get_or_create` sets the
    child's own profile. A caller-chosen profile on the parent is not stamped, so
    its unbound children keep sharing it. An empty map with an unstamped parent
    (`aws_profile_split_possible` False) resolves no path and takes no thread
    hop. The synchronous admission probe resolves no path either: while a split
    is possible it prices the start dedicated.
  - The applied profile is logged by name only.
  - The name reaches the child only as the `AWS_PROFILE` / `AWS_DEFAULT_PROFILE` value. It is never put in
    an argv or a shell string. `scrub_agent_subprocess_env` still strips
    `AWS_SECRET*` / `AWS_SESSION*`.
- **Sources.** Only `config.json` is read. No file inside the project checkout
  and no credential material is consulted. A repository-supplied binding was
  rejected because it would let a cloned repo choose credentials.
- **Live.** `SessionManager` subscribes to `aws`, so an edit is adopted into
  `_cfg` and reaches the next spawn. A running session keeps its environment.
- **Dashboard.** `GET/PUT /api/aws/project-profile`
  (`dashboard/handlers/aws_project_profile.py`) backs the read-only profile shown
  in the composer's project pill and the AWS profile row of the project picker.
  - Both verbs are owner-only, through the audited
    `require_owner_dashboard_request` gate.
  - The GET returns the binding (`profile`, `boundDir`), the picker's names
    (the deploy profile registry's names plus mapped values, charset-checked) and a health
    word. The health word is `ok`, `expired` (an SSO or `aws login` profile whose
    `aws_consent.probe_identity` fails) or `unavailable`. No account id, ARN or CLI
    text is returned. The pill is not told which of the two sign-ins ran out, so its
    `expired` line names both commands, `aws sso login` and `aws login`.
  - The PUT binds exactly the given directory, or unbinds it with `profile: ""`,
    through `update_config_locked` under `run_config_write`.

### Decisions: no `enabled` field here either

`DecisionsConfig` has no `enabled` field; its fields are listed in
[decisions.md](decisions.md).
Consent to send message text and skill descriptions to Jev lives **outside
`config.json`**, on the keystone `~/.kiro/crew/decisions_consent.json` (path via
`config.loader.decisions_consent_path()`, module `decisions.consent`, leaf on
`security._CREW_SECRET_LEAVES` and `sandbox._CREW_READONLY_LEAVES`):

```json
{
  "enabled": false,
  "endpoint": ""
}
```

`endpoint` is the `provider.endpoint` the owner consented to; the gate sends only
while the configured endpoint still equals it, because that field is in this
same settings file. Same reasoning as `computer_use.json` above: `config.json` is
sealed read-only against an in-sandbox agent shell (`sandbox._CREW_READONLY_LEAVES`;
see security.md) but remains an ordinary settings file every config writer reaches
without an owner gate, and every `decisions.*` field is hot-applied by the live
watcher, so an `enabled` toggle here would be one settings edit away from starting
the egress of the owner's conversation without a restart. Reads fail soft to `{}` → **not
consented**, and only a literal `true` consents. The only writer is the owner-only,
browser-called `PUT /api/decisions/consent` (`dashboard/handlers/decisions.py`);
`PATCH /api/config/kirocrew` refuses `decisions.enabled`, and an `enabled` key written
into the section by hand is inert — the parsed dataclass has no such attribute. See
[decisions.md](decisions.md).

#### `computer_use.cursor_motion` — the one new `config.json` flag

Cursor Motion (the cosmetic fake-cursor desktop overlay) is the exception that
proves the rule above: it belongs in `config.json` precisely *because* it grants no
capability. `computer_use.cursor_motion` is a **display preference, default OFF** —
the overlay draws an image, never moves the pointer, cannot deliver input, and is
invisible to `screencapture`, so an agent flipping it could at most decorate its own
clicks. A keystone flag would imply a security decision that does not exist.

`overlay.cursor_motion_enabled()` reads it through `getattr(section,
"cursor_motion", False)` **even though the field is declared** on
`ComputerUseConfig`, and that stays deliberate: it makes the read
**forward-compatible and fail-OFF**: a build whose `ComputerUseConfig` predates the
field resolves to OFF rather than raising inside a tool call, and a missing field can
only ever mean "no decoration", never "start drawing on the user's screen".

Three consequences for this module: `"computer_use"` MUST be present in
`_KNOWN_CONFIG_SECTIONS` (the guarded invariant that `to_dict()`'s emitted sections
equal that set); the dashboard's `_EDITABLE_CONFIG` exposes only the limits
(`computer_use.max_tree_nodes`, `computer_use.screenshot_max_px`) — never an
`enabled` key; and every numeric knob is clamped to
the same `*_LIMIT` ceiling the MCP tool schemas enforce, so a hand-edited
`config.json` cannot ask for an unbounded accessibility walk or a full-resolution
screenshot.

#### `computer_use.refresh_diff`: a reply shape, not a capability

`computer_use.refresh_diff` (default `false`) lets an action's refreshed tree list only
the rows that changed since the window's last state, on a backend that declares
`diffs_refresh` (the macOS and Windows drivers); the rules and the words are
`computer_use/refresh_diff.py`, described in [computer-use](computer-use.md#a-refresh-that-lists-only-the-changed-rows).
It lives in `config.json` for the same reason as `cursor_motion`: an agent that turns
it on changes how a reply is written, never what it may read or do. The changed rows
are cut from the redacted tree the whole reply would carry, so no line reaches the
model that the whole tree would not, and any rule that does not hold sends the whole
tree. `_build_computer_use_config` reads it with `_safe_bool`, and the reader in
`refresh_diff.on` accepts only a literal `true`, so a missing or malformed value
sends the whole tree.

#### `computer_use.live`: the owner's live view, a display preference

`ComputerUseLiveConfig` (`config/sections_computer_use.py`) nests on
`ComputerUseConfig` as `live`, with `enabled` (default **off**) and `max_fps` (`1`, `2`
or `5`, default `5`). Like `cursor_motion` it is a display preference, not an enable:
it grants no capability, frames reach only the owner's dashboard, and each frame is a
window `computer_get_state` could already capture, under the same floors
([computer-use.md](computer-use.md)). It is never a governance scope, a capability row
or a keystone key. `from_raw` reads only a real `true` as on, so a hand-written `"true"`
stays off, and a frame rate it cannot read is the default ceiling. Settings saves it
through `PUT /api/computer-use/config` as the nested `live` object, merged key by key
into `config.json`; the PUT refuses a non-bool `enabled`, a `max_fps` outside the
choices and an unknown key with `400 invalid_field_type`, and writes nothing.

An agent shell that can write `config.json` can turn it on, so "off by default" does
not mean "nobody gets it without choosing". What it can then cause is bounded by the
stream's own start conditions, not by this setting.

#### `computer_use.desktop_agent`: the desktop agent panel's preferences

`ComputerUseDesktopAgentConfig` (`config/sections_computer_use.py`) nests on
`ComputerUseConfig` as `desktop_agent`, with two fields. `speak_replies` (default
**off**; only a real `true` turns it on) is a preference the panel shows and grants nothing.
`start_mode` (`normal`, `trust_reads` or `approve_for_me`, the default) is the approval mode a new
chat of the panel starts on, where the chat can hold it, and a value nobody can
read is `normal` (`validation.py` step 3h, before the enum check would drop it), also where
`computer_use` or `desktop_agent` is no JSON object. Both apply live, and the desktop agent's switch that does decide what
the agent sees, screenshots, is the keystone's `desktop_agent_screenshots`, not a
field here ([computer-use.md](computer-use.md#the-desktop-agent-macos)).

### Session Environments: configuration only

`session_environments` (`SessionEnvironmentsConfig` in `config/sections_session.py`)
persists what the Settings UI needs to offer remote session environments, and
nothing else: `coder_url`, `profiles`, and the optional `sprites_profiles`,
`boxd_profiles`, `default_profile` and `stop_on_shutdown`. `config/session_environments.py` owns
every rule: its strict `validate_*` functions back the dashboard write gate (a
400, nothing written) and its lenient `load_session_environments` backs
`SessionEnvironmentsConfig.from_raw`, which keeps every valid part of a
hand-edited section (an invalid `coder_url` loads as `""`; each invalid,
duplicate or over-cap profile is dropped with a warning).

- `coder_url`: `""` (not configured) or an `http`/`https` URL with a hostname and
  no username, password, query or fragment.
- `profiles`: at most 20 `{id, name, template, workdir}` records plus the
  optional boolean `compute_survives_stop` (default `true`; `false` marks a
  template whose stop destroys its compute and files, so Kiro Crew never stops
  that workspace, see [providers](providers.md)). `id` is an ASCII letter or
  digit then letters, digits, `_` or `-` (64 max, unique); `name` is 1-128
  characters, `template` 1-255, `workdir` an absolute POSIX path of at most
  1024. Text is whitespace-stripped and may not hold control characters.
- `sprites_profiles` (Fly.io Sprites): at most 20 `{id, name, token_secret,
  workdir}` records. `token_secret` names the Settings > Secrets entry holding
  the Sprites API token (a letter or `_`, then letters, digits or `_`); the token
  itself is never stored here.
- `boxd_profiles`: at most 20 `{id, name, snapshot, vcpu, workdir}` records.
  `snapshot` is `""` or a boxd snapshot name or id, `vcpu` one of 0 (the org
  default), 1, 2, 4 or 8, and a profile naming both is refused (a snapshot keeps
  its own size). `id`, `name` and `workdir` follow the Coder profile rules.
- One id may not name profiles of two providers, since a session's choice
  resolves by id. Leaf and whole-section saves check the final merged section
  under the config write lock; a load keeps such a collision visible (the picker
  omits the id and launch refuses it as ambiguous) and drops each malformed
  entry individually.
- `default_profile`: a saved profile id of any provider or `""` (this machine); a whole-section
  save refuses a default the same save drops, and a `sprites_profiles` or
  `boxd_profiles` leaf write refuses to drop the profile the saved default names
  (`unknown_profile`). A default that no active profile list holds after the
  load loads as `""` (this machine), where new sessions then run: a profile of a
  retired key (below), or an id `kirocrew config set` left behind; a default
  naming a saved profile loads as that id. A whole-section save that submits a
  default naming a profile of its own retired list stores `""`.
- `stop_on_shutdown`: a boolean, default `true`.
- Retired keys (`RETIRED_SECTION_KEYS`): `kiro_cloud_profiles`, the profile
  list of the removed Kiro Cloud Sessions provider. The loader ignores it and a
  whole-section save accepts it and drops it from the result, so a config or an
  older Settings tab that still holds it saves without an error. It has no leaf
  path. The first `session_environments` write after the upgrade removes it from
  disk under the config lock, first setting to `""` a default that names only one
  of its profiles (`core_config_patch._drop_retired_keys`), so a later write or an
  explicit choice of an active profile reusing that id is never mistaken for it.

There is no `enabled` field (the opt-in is the per-device preview flag) and no
credential field, so the masked GET returns the whole section; unknown keys
other than a retired one are refused. An absent or non-object section loads with every key at its default,
and an unmodelled key inside it is preserved by `save()` and omitted from the
GET.

`PATCH /api/config/kirocrew` accepts `session_environments` and the leaf paths
`coder_url`, `sprites_profiles`, `boxd_profiles`, `default_profile` and
`stop_on_shutdown` (`profiles` only through the whole
section), all through the `"normalized"` spec type. Whole-section saves
require the Coder keys; an omitted `SECTION_OPTIONAL_KEYS` key keeps its saved
value under the config lock. After every write to the section, a saved
`default_profile` that no profile list of the merged section still holds is
dropped under the same lock, so a default naming a removed provider's profile
cannot stay dangling. A write goes through `update_config_locked`,
preserves unrelated config and is hot-applied. Saving registers no provider,
checks no connection and provisions nothing.

### Security-Bounded Config Clamp

Resource-limit and timeout knobs are clamped to hard ceilings **at load time**, not
just at the dashboard write gate. The ceilings are owned in `sections_limits.py`
and re-exported by `sections.py` and `loader.py`; the load-time clamp lives in
`config/loader_builders.py`:

| Constant | Value | Field |
|----------|-------|-------|
| `SUBAGENT_AUTO_MAX_CEILING` | 64 | `agent.subagent_auto_max`, `agent.max_subagents` |
| `POOL_SIZE_MAX` | 10 | `session.pool_size` |
| `CHAT_TURN_TIMEOUT_MIN` / `_MAX` | 300 / 86400 | `agent.chat_turn_timeout_secs` |
| `TOOL_APPROVAL_TIMEOUT_MIN` / `_MAX` | 30 / 7200 | `agent.tool_approval_timeout_secs` |

The table names the ceilings; `_SECURITY_BOUNDED_FIELDS` is the authoritative list
of every clamped `(section, key, min, max)` and also covers
`agent.session_start_timeout_secs`, `dashboard.loop_stall_exit_after_secs`,
`dashboard.chat_entry_cache_max_entries`, `dashboard.chat_entry_cache_max_bytes`,
`session.reconcile_max_kills` and `session.max_per_creator`. Each min matches that field's runtime floor, so they
are not uniform (`agent.subagent_auto_max` floors at 3), and a legitimate in-range
value is never altered. `_clamp_security_bounds(data)` runs **once on the disk-read (cache-miss)
path, before the validated dict is cached** — so subsequent cache hits already
serve clamped values. It clamps out-of-range real integers in place (a JSON
`true`/`false` bool or any non-int is skipped and left to dataclass
coercion/defaults), logs a WARNING, and emits a best-effort `config_bounds_clamped`
SEL security event (never fatal — config loading must not raise).

Two **cross-field** clamps run after that generic pass, so both operands are
already in range:

- `agent.max_subagents`: 0 is the auto-size sentinel, so an explicit pin below
  `MAX_SUBAGENTS_FIXED_FLOOR` (3) is raised UP to the floor.
- `agent.tool_approval_timeout_secs` is pulled to `APPROVAL_TURN_MARGIN_SECS`
  (60) below `agent.chat_turn_timeout_secs`. An approval window that reaches the
  turn ceiling can never fire: the turn is cut first and reports itself as a turn
  timeout, so the unanswered approval is never named and an unattended run burns
  the whole ceiling on every prompt. `dashboard/turn_dispatch.py`
  `tool_approval_timeout_secs()` repeats the cap against the **resolved** ceiling,
  which the ACP prompt timeout can lower below the configured one, and then
  against the budget REMAINING in the running turn (`_TURN_DEADLINE`, published by
  `_bounded_turn`). The arm-time bound is the one that makes the invariant hold
  for a prompt arming late in a long turn; with under a margin left it returns
  `0.0` and the runner declines without waiting.

Why load-time (not just the API): the REST API rejects out-of-range writes, but a
direct edit of `config.json` (any process running as the same OS user — including
a prompt-injected agent with file-write access) bypassed that gate entirely. Each
knob controls a resource-consumption dimension (concurrent subagent processes,
per-subagent turn budget, pre-warmed pool processes), so an inflated on-disk value
could exhaust host memory/CPU/the process table (DoS). The dashboard write gate
(`dashboard/handlers/core_config_view.py`) and the runtime pool cap **import these same
constants**, so write-gate / load-clamp / runtime-cap cannot drift apart —
closing the direct-config-edit DoS gap.

### `resource_limits`: one block, three mechanisms, two meanings of `0`

`ResourceLimitsConfig` (`config/sections_limits.py`, re-exported by
`config/loader.py`) carries the kernel confinement ceilings for spawned agent
processes. It is the one config block whose keys are
read by more than one enforcement mechanism, and `0` means
**different things** to two of them:

| Key | POSIX rlimit (`security.apply_resource_limits`) | cgroup v2 scope (`sandbox.cgroup_scope_argv`) | xdist (`resource_status`) |
|---|---|---|---|
| `max_open_files` | `RLIMIT_NOFILE`; `0` = leave inherited | — | — |
| `max_processes` | - | `TasksMax` (counts THREADS); `0` = use default | - |
| `max_user_processes` | `RLIMIT_NPROC` (per UID), opt-in; `0` = leave inherited | - | - |
| `max_memory_mb` | - | `MemoryMax` (resident); `0` = use default | - |
| `max_address_space_mb` | `RLIMIT_AS` (virtual), opt-in; `0` = leave inherited | - | - |
| `max_cpu_seconds` | `RLIMIT_CPU`; `0` = leave inherited | — | — |
| `cpu_weight` | — | `CPUWeight`, 1..10000 | — |
| `max_cpu_percent` | — | `CPUQuota`, opt-in: unset emits no property | — |
| `max_total_memory_mb` | — | slice `MemoryMax` (all trees together) | — |
| `max_total_processes` | — | slice `TasksMax`; unset = host-sized default (`host_task_sizing.size_slice_tasks`) | — |
| `scope_memory_high_pct` | — | per-scope `MemoryHigh` as % of `MemoryMax`, 1..100; unset = 99; `0` = emit none | — |
| `slice_reclaim_trigger_pct` | — | slice page-cache reclaim trigger, % of slice `memory.high`; unset = `95`, `0` = off for this gateway only, `50..99` used; a save of any other value is refused, and one written into the file by hand is ignored with a warning (runs `95`); never inside a pod | — |
| `xdist_auto_cap` | — | — | `-1` auto, `0` off, `N` fixed |

On Windows a fourth mechanism applies: a Job object attached to each agent spawn
(`sandbox.apply_windows_resource_ceiling`) enforces only `max_processes`
(`ActiveProcessLimit`) and `max_memory_mb` (`JobMemoryLimit`, which counts
committed memory rather than resident, so the same value refuses a process that
commits more than it touches sooner than `MemoryMax` would). The other keys
(`cpu_weight`, `max_address_space_mb`, `max_cpu_percent`, `max_cpu_seconds`,
`max_open_files`, `max_total_memory_mb`, `max_total_processes`,
`max_user_processes`, `scope_memory_high_pct`, `slice_reclaim_trigger_pct`) are
accepted but not enforced there, and one warning names the ones that are set
(`sandbox._WINDOWS_INERT_RESOURCE_LIMIT_KEYS`).

`max_memory_mb` sets no rlimit. A resident cap must not also cap the address
space: `RLIMIT_AS` is applied soft == hard to every `tool`-profile child, which
includes every script and command cron, and Node/V8 (kiro-cli, npx MCP servers)
and GraalVM native binaries reserve far more address space than they touch, so
a cap sized like a memory budget stops them from starting. `max_address_space_mb`
is the opt-in `RLIMIT_AS` for fleets that need a virtual cap anyway, and
`kirocrew config set` warns when it is given a positive value. The `extractor`
profile keeps its own fixed `RLIMIT_AS` and reads neither key.

`max_processes` sets no rlimit either. The kernel counts `RLIMIT_NPROC`
against every process and thread of the gateway's real UID, not one spawn's
tree, so a value sized as a scope's task budget stops every tool child from
forking. `max_user_processes` is the opt-in `RLIMIT_NPROC`, for a gateway that
runs as its own dedicated user. Off Linux and Windows nothing reads
`max_processes`.

The slice task default is sized once per process from the host
(`host_task_sizing.host_task_facts`: affinity CPUs, RAM, `kernel.pid_max`,
`kernel.threads-max` and the user slice's `pids.max`). The slice gets 512 tasks
for every 512 MB of the slice `MemoryMax` it is applied with, plus one 8192-task
scope ceiling, so legitimate load reaches `MemoryMax` first. It is capped at half
the tightest host limit, and never set below 32768 unless that limit is itself
lower. A failed host read falls back to the fixed 32768. The per-scope default
stays a fixed 8192. `kirocrew doctor`'s
Task ceilings section prints the values, their source and the live slice usage;
it is advisory and never adds an issue. Its headroom estimate divides by the
observed per-runtime average, so it is left out when that average is 0 (scopes
left behind by exited runtimes) rather than blanking the section.

On macOS no mechanism bounds the agent tree's memory: the cgroup path is a no-op,
and the session host's rlimit profile sets only `RLIMIT_NOFILE`, so `max_memory_mb`
has no effect there, set or unset (see
[`docs/decisions/2026-10-09-macos-has-no-agent-tree-memory-ceiling.md`](../../decisions/2026-10-09-macos-has-no-agent-tree-memory-ceiling.md)).

`0` cannot be normalised away in either direction. On the rlimit path it is a
documented request ("leave the inherited limit unchanged") with existing configs
behind it; on the cgroup path systemd **rejects** a zero property and the scope
never starts, so `0` there has to mean "use the module default" and the ceiling
is never left unset. Every field is therefore `int | None`, and `None` ("not
configured") stays distinct from `0`.

Defaults deliberately do NOT live in the dataclass. Each mechanism keeps its own
(`security._RLIMIT_DEFAULTS`, `sandbox._CGROUP_DEFAULT_*` /
`_default_max_memory_mb()`), because a copy here would be a third default set
that could drift from both.

**Single parse site.** `ResourceLimitsConfig.from_raw()` is the only code that
coerces these keys; `_limit_int` is its rule. One parse site is what keeps the
two meanings of `0` from drifting apart. The rule: bools are not numbers (`True` would become a 1-task
ceiling); a non-integral float truncates toward zero (`512.5` -> `512`, so a
stricter parse can never loosen a ceiling); a value in `(0, 1)` is REFUSED
because `int()` would turn it into the `0` that already means something else;
NaN and `±Infinity` (both producible by `json.loads`) are refused before `int()`
can raise on them; and an out-of-range value is refused rather than clamped, so
a confinement ceiling is never silently moved away from the number in the
operator's file. Every refusal is logged once per key per process.

`test_resource_limits_schema.py::TestSingleParseSite` fails if any other code
reads one of these keys.

### Dashboard theme persistence

`DashboardConfig.theme_mode` / `theme_color` / `translucent_panels` / `onboarded`
are workspace-persistent (shared across ports and devices) rather than
browser-local. The frontend reads them at boot via `GET /api/theme/boot`; empty
`theme_mode`/`theme_color` mean unset (the frontend falls back to `localStorage`
or the built-in default).

`theme_schedule_light` / `theme_schedule_dark` are the two times the `"schedule"`
mode switches at (themes.md, *Mode preference*), surfaced as `schedule_light` /
`schedule_dark` by the boot and theme-config payloads. The PUT accepts `""` or a
24-hour `HH:MM` and refuses anything else (400); the frontend saves both together
and adopts them at boot only when the workspace has saved one, so a browser's own
copy holds on a workspace that never did.
The sunrise and sunset method and its latitude and longitude are browser-local by
design (`mc-theme-schedule` only, never in the config or either payload),
because the boot read needs no sign-in and must not serve a location; unlike
`translucent_panels` below, they are per origin on purpose.

`translucent_panels` is the "Translucent panels" switch (Settings -> Display ->
View; the Liquid Glass primitive). It is a string like `theme_mode`, not a bool,
because `""` carries a meaning a bool cannot: "never chosen on this workspace".
The setting was browser-local (`mc-liquid-glass`) before it was server-backed,
and `localStorage` is per ORIGIN, so a new gateway port, `localhost` against
`127.0.0.1`, a second browser or the desktop app each started from an absent
key and read as "the glass keeps turning itself off". The browser copy stays as
the render cache (`index.html` reads it before hydration so the first paint
matches). At boot `useTheme` adopts `"on"` / `"off"` into the browser
(`adoptServerLiquidGlass` in `website/src/utils/liquidGlass.ts`); on `""` it
leaves the browser copy alone and, when that copy says on, publishes `"on"` once
through `PUT /api/config/theme`, so an existing user's choice survives the
upgrade and reaches their other browsers. An absent (off) browser copy is never
published on `""`: it is also what a fresh browser holds. `useLiquidGlass`
publishes every flip of the switch (and the first-run seed) the same way. The
loader (`_translucent_panels_from`) reads anything outside
`TRANSLUCENT_PANELS_VALUES` (`"", "on", "off"`) as `""`, and the PUT refuses it
(400), so a bool written by hand never persists as a choice. Adopting an
explicit value also writes the browser's `mc-liquid-glass-seeded` marker, so the
first-run "Pick your look" seed (which turns the glass on for a fresh install)
never runs over a workspace that already holds a choice. The change event the
hooks follow carries the new value itself, not a pointer to the store: with
site storage blocked the cache write fails silently, and a listener that re-read
the store would answer the solid default and undo the flip. A failed workspace
write is not surfaced, the same as a failed theme-mode write: the browser copy
holds for the session and nothing the user can act on has happened.

### Sidebar folder order

`DashboardConfig.folder_sort` is the chat sidebar's folder sort mode — `custom`
(the stored per-container `order` positions set by dragging or by the
`chat_folder_move` tool; the default, so an upgrade changes nothing), `name` (an
ASCII-case-insensitive natural order, so `01.` < `02.` < `10.` and `alpha` < `Beta`;
only `A`-`Z` fold, every other letter compares as written, because that is the one
fold both readers perform identically without a Unicode table) or `created` (newest first
on the `created_at` epoch stamp every folder creator writes). It is workspace-
persistent rather than browser-local because two readers must agree on it: the
sidebar (and the folder pickers) through the shared `GET /api/config/kirocrew`
query, and the `kirocrew-dashboard` MCP server's `chat_folder_tree`, which reads the
same `config.json` through the loader (the HTTP route is cookie-only) and lists
folders in the order the sidebar draws them so an agent can pick a `before`/`after`
anchor from it (see `docs/architecture/mcp.md`). One browser-local view sits on
top of that order and the tool cannot see it: **Move folders with unread chats to
the top** (`mc-sidebar-folders-unread-first` in localStorage, off by default) draws
folders holding an unread chat first, newest unread first, and the rest in the
mode's order. It writes no `order` and no `folder_sort`, so the stored order an
agent reads stays the one a drag or `chat_folder_move` writes; the tool's
description says the sidebar may lift unread folders above it. Written only through the
`PATCH /api/config/kirocrew` allowlist (`dashboard.folder_sort`, enum
`FOLDER_SORT_MODES`); the loader reads anything outside that set as `custom`.
Choosing a mode is a VIEW change — no folder's stored `order` is rewritten — so
switching back to `custom` restores the manual arrangement exactly; the sidebar
re-sorts when the save lands (the success write into the shared `kirocrewConfig`
cache), not on the pick, so every reader of that cache switches together. A sidebar
drag among siblings is a write to the stored positions computed against the drawn
order, so it is offered only when the mode is known to be `custom`: outside that
(and while the settings query is still loading or has failed, when the tree draws
the stored order as a fallback) the folder rows stop being reorder targets — their
sortable's droppable side is off, so no slot opens — while dragging a folder into
another still works; before the FIRST read lands no folder drag is offered at all
(both sortable sides off, no grab cursor), since nothing on screen could yet say
why a lift died at the drop. The status line that answers a withdrawn drop carries
a **Switch to Custom** action on the same write path as the menu row. What the UI
keys on is what it KNOWS, never the transient query status (`useFolderSortRead`):
the mode is known when a config body is on hand — fresh, cached, or kept across a
failed background refetch, which react-query retries on its own and which is
therefore silent; a read that failed with no body to fall back on is said on an
`ErrorNotice`, held through the retry's pending phase (`errorUpdatedAt`, so an
observer mounted mid-retry reports it too) so the banner does not unmount and
remount around each automatic retry, and cleared when a body arrives.
One screen says it once: the sidebar's banner over its tree (the plain title leads,
the server's own words sit under it as a smaller line -- they stay the notice's
`message` because that string is the error-journal key the hand-off reads -- then
a plain subline and the hand-off stacked under the text), and, on the screens with
no sidebar, the job form beside its folder picker and the Command Bar above its
folder list. The subline is ONE phrase wherever this failure is said -- *All
folders are shown, in your Custom order; retries automatically* -- because a person
may see it on up to four surfaces at once and two phrasings read as two failures,
and it says that membership is intact, since a picker under a failure notice was
not trusted to still list every folder; where the
notice carries no hand-off of its own (the job form and the Command Bar: unsaved
input beside them) it adds *Open the chat sidebar to ask the agent about it.* The
session menu
and the folder-suggestion card say nothing of their own while the sidebar is on the
screen; when it is not (a phone with the drawer closed, a desktop with the panel
collapsed, embed chat) they say it themselves — the menu in the rule's in-menu form
(passive notice, the picker's subline, a sibling **Ask the agent** item described by
the notice, a separator closing the block), the card as the same notice above it
without a hand-off, with the picker-plus-pointer subline.

The **Folder order** rows (*Custom* / *By name* / *By date created (newest first)* -- the
direction spelled, as the session rows spell theirs, and worded so
that no label mirrors the chat session sort rows in the same menu, whose heading
names its object, **Sort sessions by**, because two orderings in one menu read as
sorting twice; and *Custom*, not *Custom order*, under a heading that already says
"order") are offered in every sidebar lane. The flat lane draws no folder tree and the conductor lane nests
by lineage, but the mode is not idle there: every row menu's **Move to folder**
picker, the history search's folder groups, the Command Bar, the job form and the
MCP tree all list in it, and the menu rows are the only control that writes it -- a
mode a person cannot change from the lane they are in would be a trap. Only the drag
note under the rows (*Folders can be dragged into place in Custom order only*, a
fact about the modes -- not the sidebar hint's "Switch to Custom" sentence, which
sits beside a button that does the switching and would read as an inert action
here) is confined to the lanes that draw a folder row to drag (the tree, and the
board unless flat view empties its columns of folders). In `created` mode a second
fact line joins it whenever a folder in the list has no `created_at` -- a folder
from before the stamp existed -- because the comparator puts such rows after every
stamped one, in the stored order: on a pre-upgrade tree that is the order the person
already had, and the pick looks broken unless the menu says why (*Folders made
before dates were recorded have no date; they come last, in your Custom order*);
`chat_folder_tree` states the same fact in its header for the agent reading the
tree, so neither reader takes that stored-order tail for a date order. On the rows
themselves, in `created` mode each folder name's tooltip (the tree row and the board
column row) leads with the key it was ordered by -- *Created {date and time}*
(`fmtDateTime`), or *No creation date recorded — kept in your Custom order* for a
row with no `created_at` -- above the rename hint where the row offers rename, so
the order can be traced once the menu is closed; outside `created` the tooltip is
the rename hint alone. The hint itself stays until
the person's next interaction away from it -- a pointer or key landing anywhere but
on the line -- a switch back to Custom, or the next drag; never a clock, which took
the action away from under a hand reaching for it. The mode's saves go out ONE at a
time, in pick order (react-query mutation `scope`): two picks inside one round-trip
would be two concurrent `PATCH`es to the same path, and the server persists
whichever arrives last -- a delayed first request would land after the second and
store the earlier pick, and the settle-time refetch would then draw that order as
if chosen. Queued behind an in-flight save, the newer pick's request starts when
the previous one settles, so the last pick is both the last request the server sees
and the persisted one; a refusal behind a newer pick is not reported (the newer
save's own outcome is).

### Unfiled sessions above folders

`DashboardConfig.unfiled_sessions_above_folders` is where the chat sidebar draws
the sessions filed in no folder: below the folder list when false (the default,
so an upgrade changes nothing) or above it when true. New sessions start
unfiled, so with many folders the ones still to sort are below the last folder
and off screen; the setting keeps them at the top. It is gateway config rather
than browser storage so the choice follows the person to every browser and the
desktop app. Written only through the `PATCH /api/config/kirocrew` allowlist
(`dashboard.unfiled_sessions_above_folders`, a boolean). The loader and the
sidebar's reader both read anything but `true` as false, so an older gateway
without the field, or a hand-edited value, draws the default layout.

The setting applies where a folder row is drawn: the list view's folder tree
and the board's columns. The flat lane and the conductor lane draw no folders,
and the flat board draws none in its columns, so it changes nothing there.

In the folder tree, with the setting off, the ungrouped bucket (`root-group`, a
droppable with `folderId: null`) follows the folders and fills the remaining
height, holding the unfiled rows, their dormant section, the Older Sessions hint,
and the crew groups, so the whole empty lower area is the target that removes a
dropped session from its folder. With the setting on, the bucket renders first,
at its natural height, holding only the unfiled rows and their dormant section,
and only while the lane holds at least one unfiled session, a dormant one
included (a search or filter
that matches none removes it). The folders follow in their
order, then a lane tail (`root-lane-tail`, another `folderId: null` droppable)
fills the remaining height and holds the Older Sessions hint and the crew
groups, so the Older Sessions hint stays after the last Local session row and
before the crew groups in both layouts (see
`docs/decisions/2026-09-05-sidebar-lanes-end-with-a-show-all-older-sessions-row.md`).
The tail also shows the "Drop here to remove from folder" hint while a nested
folder drags and, when the lane holds no unfiled session, while a foldered
session drags.
Both the bucket and the tail remove a dropped session from its folder, and
both light their ring while a foldered session or a nested folder drags over
them. The one consequence of the direction: with the setting on, the first
folder block sits directly below the last unfiled row, so a manual reorder
among the unfiled rows that overshoots the last row files the session into
that folder, where the same overshoot with the setting off lands in the
bucket's own empty space. The move undo bar covers it as it covers any
mis-drop. The unfiled rows render inside the bucket's render prop in both
layouts, so their paint-order stamps (`renderSessionRow`) are assigned in the
same sequence as the folder rows' in each layout. In a board column the
unfiled cards render above the folder blocks instead of below them; the unfile
strip at the column foot and the column body's own drop are unchanged.

The control is a checkbox row, **Unfiled sessions above folders**, under the
**Folder order** rows of the sidebar's sort-and-filter menu. It is offered in
the tree lane and the non-flat board (the same lane-mode gate as the folder
drag note, `folderRowsDrawn`), including a tree with no folders yet and a board
whose folder filter conceals every folder, because the setting takes effect the
moment a folder appears. It is hidden in the flat, flat-board, and conductor
lanes. As a checkbox row it reports `aria-checked` and keeps the menu open on a
pick, as the tag and model rows do. The lane redraws on the pick, through the
same optimistic overlay on the shared `kirocrewConfig` cache that the session
sort uses, because nothing outside the dashboard reads the key. The row's
checked state and its toggle both read the shown value, so two picks during one
in-flight save send the opposite values in order and the gateway keeps the last
one (saves go out one at a time, in pick order). A refused save puts the stored
layout back and is said on a notice of its own, titled "Couldn't save this
setting. Nothing changed. Try again." with the gateway's text under it. The next
toggle or a dismiss clears that notice. The `kirocrew-dashboard` MCP server's
`chat_folder_tree` is unaffected: it lists the unfiled group after the folders
in either layout, and its `before`/`after` anchors name folders.

### Update reminders

`DashboardConfig.update_reminders` is the "Remind me about updates" switch in
Settings → About, in the Updates card after the update switches, in a browser and
in the desktop app alike. It defaults to `true`, and a config that never names the
key reads as `true`, so an install that never touches it shows what it showed
before the key existed. The loader coerces the stored value with `_safe_bool`; the
PATCH allowlist accepts only a real boolean (`dashboard.update_reminders`,
`{"type": "bool"}`), and a change card can carry it (`_CANNOT_WIDEN_SETTINGS`).

Only a stored literal `false` turns reminders off. Off hides:

| Surface | Where it is decided |
|---|---|
| the top-bar update pill, its phone menu row and its labelled phone form | `components/UpdatePill.tsx`, and `updatePillShown` in `shell/appShell.tsx`, which also decides whether the top bar makes room for it |
| no desktop update-found system notification: the product has no update pop-up or notification ([2026-12-08 decision](../../decisions/2026-12-08-updates-install-overnight-and-never-pop-up.md)) | nothing under `website/electron` reads the key |

A required update (`update_required` on the status frame: the install is below
the minimum version) is shown whatever the switch says: the pill reads
`useUpdateRemindersShown`, which answers `true` while the update is required;
no update popup or dialog exists to show it. An install that failed
(`installRetryFailed` in the desktop app's update info, or an install error in its
live state) shows in the pill too, whatever the switch says (`useFailedInstall`),
until another version is on offer. Settings → About, its tab's dot, the "What's new" dialog
after an update, an install the person started and its failure are not
reminders and do not read the key. Neither does the update loop: what is
installed is `overnight_update`'s decision.

The readers share `hooks/useUpdateReminders.ts`, which reads the key from the
shared `kirocrewConfig` query; the switch's optimistic save is apart, in
`hooks/useUpdateRemindersSwitch.ts`, so the shell loads only the readers. A reader that has nothing to hide starts no read
(the pill with no update, `components/UpdatePill.tsx`). Nothing hands the value
to the desktop shell: no hook mirrors it and nothing under `website/electron`
reads it. A value written outside the dashboard (the CLI,
`$EDITOR`, a change card) or from another dashboard reaches every open one
through the `config` refresh frame the `dashboard.update_reminders` applier
pushes.

### Learning when to ping

`DashboardConfig.note_feedback` is the "Let me choose how bots notify me" switch in
Settings → Notifications ([RFC](../../request-for-change/rfc-bots-learn-when-to-ping.md)).
It defaults to `false`, and only a stored literal `true` turns it on. The loader coerces the
stored value with `_safe_bool`; the PATCH allowlist accepts only a real boolean
(`dashboard.note_feedback`, `{"type": "bool"}`), and a change card can carry it
(`_CANNOT_WIDEN_SETTINGS`: a rule changes how a note is delivered, never what an agent may
run or reach). It takes no restart: `NotificationCoordinator.deliver` and
`POST /api/notifications/feedback` read it from `live.snapshot()` through
`notifications.bot_rules.feedback_on`, and a gateway whose watcher holds no snapshot yet
reads it as off. The agent sandbox mounts `config.json` read-only, so a Bot cannot turn it on.
Like any PATCH key, an admitted Shared Crew teammate may switch it. The owner or an
admitted teammate may answer and Undo; app tokens, internal callers, other dashboard
subjects and relayed panes cannot teach.

While it is off, no note is stamped `learn_bot`, no learned rule applies, and the answer route
answers 409 `feedback_off`. `notification_bot_rules.json` stays as it is, so turning the switch
on again brings the rules back, and Undo (`DELETE /api/notifications/bot-rules`) works either
way. The bell's answer control and the Settings switch read the key from the shared
`kirocrewConfig` query; a value written outside the dashboard (the CLI, `$EDITOR`, a change
card) or from another dashboard reaches every open one through the `config` refresh frame the
`dashboard.note_feedback` applier pushes. The store, the rules and the routes are in
[app-notifications](app-notifications.md) ("Learned Bot note rules"). The settings export
does not carry the rule file.

### Sidebar session order

`DashboardConfig.session_sort` is the chat sidebar's session sort key: `date-desc`
(last settled activity, newest first; the default) or `date-asc`, `created-desc` /
`created-asc` (the slot's creation time), `name-asc` / `name-desc` (the title),
`manual` (below), `active-then-date` and `unread-then-date`.
It is stored here rather than in the browser so a pick follows the person to every
browser and the desktop app. Written only through the `PATCH /api/config/kirocrew`
allowlist (`dashboard.session_sort`, enum `SESSION_SORT_MODES`). A carry-over PATCH
sets `if_unset: true`: the handler checks raw key presence under the config write
lock and returns 409 with code `already_set`, without writing, if any value is
stored. Menu picks remain unconditional. The loader and the sidebar's reader both
read anything outside the enum as `date-desc`. Unlike the folder order, the sidebar
re-sorts on the pick, through an optimistic overlay on the shared `kirocrewConfig`
cache, because nothing outside the dashboard reads this key; a refused save puts
the stored key back and says why. Pinned rows sort first under every key, in their
own manual order. Earlier builds kept the choice in the browser's local storage
(`mc-session-sort`): once the config body is read, the sidebar carries a valid
non-default browser choice only while the gateway stores no value for the key.
A choice made in another browser, the default included, is never overwritten,
even if it lands between this browser's read and write. The local key is removed
when skipped, saved, or refused as already stored; any other carry-over failure
keeps it for the next load. Settle-time invalidation draws the stored value.

`manual` is the person's own order. The order itself is not config: it lives in
the pinned order's store (`dashboard/pinned_session_order.py`), as a second file,
`chat_manual_order.json`, in the same fenced `pinned-order` directory (which also holds
the session read times, `chat_read_state.json`, and the person's "Use workflows"
pick for new chats, `workflow_launch_pick.json`), and reaches
the browser on every slot row as `manual_rank` / `manual_rev`. Under `manual`,
pinned rows stay on top in their own order, unpinned rows show a drag handle in
the row's left pad, outside the text column, so the agent name, title and folder
name keep one left edge, there are no date headers, and a session with no place
(a new one) shows above the placed ones. A drop between two unpinned rows of one container, in any sort, switches
this key to `manual`, writes the order, and offers "Sorted by hand" with Undo;
under `manual`, Alt+Arrow on a focused unpinned row moves it the same way. A drop
on a folder files the session and changes neither. Every write is one operation of `POST /api/chat/manual-order`:
the first drag (or picking Manual with nothing saved) seeds the order on screen
and lands only while nothing is saved; a later drag moves one row next to
another; and the undo of a first drag clears the order only at the revision that
drag wrote. A chat the gateway is still bringing back after a start takes part like any
other (`owed_tabs.may_come`). Undo, or a drop whose write does not take, also puts the previous
sort back. Picking another sort keeps the order, so picking Manual again
restores it. Only the person's own browser
writes it: the one writer refuses a caller whose origin is not `dashboard` (an
agent or crew member, which reaches the gateway with `X-Internal-Secret`) and an
app or member principal; no MCP tool writes it. A build without `manual` reads
the key as `date-desc` and never touches the second file.

`active-then-date` draws the unpinned sessions the In progress filter chip
matches (the agent's own turn, a live workflow, a running automation, working
sub-agents) above the rest, each part in `date-desc` order. Under `date-desc` a
long turn ranks by when it began, so newer idle chats pass it; here it stays on
top until the turn ends, then drops back to its date position. The running rows
draw without date headers, as pinned rows do; the rest keep the date headers and
the stale-session collapse. A drag in this sort seeds `manual` with the order on
screen, running rows first. The History pane reads the key as `date-desc`. A
build without `active-then-date` reads it as `date-desc`.

`unread-then-date` does the same with the unpinned sessions the Unread filter
chip matches. Opening an unread chat marks it read, but it keeps its place in
the unread part while it is the open chat and settles into its date position
once another chat opens (or on reload). While the pointer is over the list, or
a key or touch press inside it holds, a chat turning unread in the background
does not re-sort the list; it moves up once the hold ends. The unread rows draw
without date headers. A drag seeds `manual` with the order on screen, unread
rows first; the History pane reads the key as `date-desc`, and a build without
it reads it as `date-desc`.

### Interactive model picker visibility

`DashboardConfig.model_picker_hidden_models` is a workspace-persistent list of
model IDs hidden from interactive chat model pickers. The default is `[]`, which
shows the full advertised list. The loader accepts only string arrays, trims and
deduplicates entries, and ignores empty strings and `auto`. The dashboard PUT
endpoint applies the shared model-ID grammar and a bounded list length. Changes
apply to ChatPage and ChatPane without a restart; they do not alter `/api/models`,
entitlement, defaults, role or fallback models, bulk switching, crew editors, or
app-specific selectors. `model_picker_configured` records the first successful
visibility save and is read-only through the dashboard API; the same atomic write
that replaces the hidden list sets it. Existing configurations with a non-empty,
valid hidden list migrate to configured, while an empty or invalid legacy value
does not dismiss the first-use shortcut.

### Dashboard UI language

`DashboardConfig.language` selects the dashboard interface language. It rides the
same two endpoints as the theme fields — surfaced by `GET /api/theme/boot`
(unauthenticated, so the SPA can pick a language before the token flow completes
and avoid an English flash) and written by `PUT /api/config/theme`
(`{"language": "<tag>"}`). Both responses are built by one helper
(`dashboard/page_files.py::_theme_payload`), so every read site returns the same shape.

Resolution precedence, implemented in `website/src/i18n/detect.ts`:

1. this config value (mirrored into `localStorage['mc-lang']` for a synchronous
   first paint),
2. the browser's `navigator.languages`, matched exact-then-primary-subtag
   (so `zh`/`zh-Hans` resolve to `zh-CN`),
3. `en`.

`""` is a first-class value meaning **auto-detect**, not "missing" — the picker's
Auto option writes `""` to clear a previous explicit choice. An explicit choice
always outranks detection, so a user who selects English on a zh-CN machine is
not re-detected back to Chinese on the next load.

A cross-tab `storage` event is also an explicit user choice. Once one arrives,
`LanguageProvider` refuses to adopt the older `/api/theme/boot` response that may
still be in flight, so the UI, local mirror, and workspace write cannot diverge
because of response ordering.

The picker's Auto row is labelled plain **"Auto"**, not "Auto (follow browser)".
The desktop app has no browser preference to follow — its locale comes from the
OS — so naming the browser was wrong on that surface. The row annotates itself
with the language Auto actually resolves to ("Auto — Deutsch"), which answers the
question accurately on every surface.

The backend's **write path** validates **shape only** (`_LANGUAGE_TAG_RE`, a
conservative BCP-47 subset), not membership in the set of shipped catalogs — a
well-formed tag with no catalog stays writable and falls back to detection
client-side. The **agent-injection read path** additionally requires catalog
membership: `context.ui_language_tag()` checks the tag against
`context._UI_LANGUAGE_CATALOGS` (a mirror of the non-dev-only
`SUPPORTED_LANGUAGES` entries) and treats a non-catalog tag exactly like
`""`/Auto — no `[UI LANGUAGE]` steer is emitted, so the agent is never steered
to a language the chrome cannot render. Adding a language is therefore
the frontend edits [website/docs/i18n-catalog.md](../../../website/docs/i18n-catalog.md)
owns **plus one mechanical backend entry** in `_UI_LANGUAGE_CATALOGS`, which the drift gate in
`test/test_context_ui_language.py` names explicitly on failure.

Shipped catalogs (ordered by global speaker count, which is also the picker
order): `en`, `zh-CN`, `hi`, `es`, `fr`, `bn`, `pt`, `ru`, `de`, `ja`, `tr`, `ko`, `it`. Right-to-left
languages are deliberately **not** shipped yet: the catalogs would translate
fine, but the dashboard's layout uses physical-direction utilities (`pl-*`,
`left-*`, `text-left`) and unmirrored directional icons, so an RTL locale would
render correct text in a visibly wrong shell. RTL requires `dir="rtl"` plus a
logical-property conversion first.

English ships with the boot bundle and every other catalog loads lazily, one chunk
per language: `website/src/i18n/lazy.ts` holds one dynamic import per authored
catalog (`AUTHORED_LOADERS`), and `main.tsx` awaits `ensureCatalog` for the active
language before the first render (bounded, so a stalled chunk renders English), so
`t()` stays synchronous. `scripts/check-bundle-size.mjs` budgets each language's
chunk separately (`CATALOG_CHUNK_BUDGETS`).

#### The tag reaches the agent, too

`context_assembly/output_contract.py::_build_ui_language_section` injects the configured tag — after the
catalog-membership gate described above — into session
context as a `[UI LANGUAGE] <tag>` block (next to `[CURRENT AGENT]`/`[RUNTIME]`,
in `minimal_context` mode as well, and on the first turn after a compaction). It
exists for one string: the tool-call
purpose, which the dashboard paints as the tool-call pill label and the
messaging renderers reuse as the task title. Which field carries that string
depends on the harness — the Kiro backend's reserved `__tool_use_purpose`
argument, or the `description` field other backends' shell tool takes beside
`command` (`acp/_dispatch_parts/surfaced_text.py::select_tool_title` reads it first) — so the block
names both; a model on the second kind never sees a field called "purpose" and
would otherwise miss the steer. That is the only piece
of model-generated prose rendered as *chrome*, and without the block the model
has nothing to go on and mirrors the language the user typed in — an inferred
signal that flips mid-session the moment the user pastes an English stack trace,
and one that persists, since purposes are stored in session history.

Reading it back off the wire matches by **shape**, not by a list of literals.
kiro-cli injects the `__tool_use_purpose` property into every tool schema it
exposes, and echoes it back in `rawInput` as either that name or a camelCased
`__toolUsePurpose` — but nothing validates the key, and the model paraphrases
it: `__purpose`, `__thinking_purpose` and `__woohoo_purpose` all appear in real
transcripts. `acp/_dispatch_parts/surfaced_text.py::extract_tool_purpose` prefers the canonical
spellings in `acp/types.py::TOOL_PURPOSE_KEYS`, then accepts any *reserved*
(dunder-prefixed) key whose name ends in `purpose`
(`acp/_dispatch_parts/surfaced_text.py::is_tool_purpose_key`), scanned in sorted order so the reading is
deterministic. It is the single reader for both transports; matching literals
drops the purpose for every paraphrased spelling, and the concise pill silently
falls back to the raw command line while the unrecognized key leaks into the
arguments view as if it were a real parameter. The dunder prefix is what keeps a
tool's own functional `purpose` argument out of the match. A Tool Search
deferred call's `{tool_id, arguments}` envelope is read through to the tool's
own arguments (`session_directive.py::deferred_call_arguments`, also used by the
session-directive digest and the workspace-call gate), so a KAS deferred call
keeps its purpose.
`website/src/utils/toolPurpose.ts` is the frontend mirror of the key match, used by the
pending-approval preview and by the Mochi approval bubble for a permission row
that carries no `tool_purpose` (the bubble prefers that gateway-read field, which
sees through the envelope).

Three properties are load-bearing:

- **`""` injects nothing.** Auto is resolved client-side by `detect.ts`; the
  backend does not know the outcome, so there is no truthful value to inject and
  un-configured installs keep byte-identical context.
- **The raw tag is injected, not a display name.** A backend code→name table
  would be a second list to keep in sync with `SUPPORTED_LANGUAGES` and would
  degrade to the tag for anything missing from it regardless. Raw is not
  unchecked: the builder re-validates the shape (`_UI_LANGUAGE_TAG_RE`, a
  superset-safe local mirror of `_LANGUAGE_TAG_RE`) and drops anything that is
  not tag-shaped. `PUT /api/config/theme` is not the only way a value reaches
  the field — the loader coerces whatever the JSON holds into `str`, so a
  hand-edited `"language": null` arrives as the literal `"None"` — and a value
  that lands in the system prompt should not depend on its writer having
  validated it.
- **Scope is the purpose text only.** The block says so explicitly, because
  widening it would collide with the base prompt's rule to reply in the user's
  language.

It is best-effort steering with no enforcement path: nothing validates the
language a model actually emits.

#### The tag also names the session

Auto-titling (`dashboard/chat_title.py`) asks a background model for the session
name that renders in the chat sidebar, and that name is chrome by the same
argument as the tool-call purpose above: the date group headers, filter labels and
rename menu around it are all in the UI language, and the name is *persisted*, so
one written in the conversation's language leaves two languages on the row for
good. With no directive the model simply mirrors the language of the prompt it was
given, so a fully Chinese conversation gets an English-language title.

The tag reaches the titler through the **prompt**, not the `[UI LANGUAGE]` block:
titling runs on the shared `_bg` session, and that block scopes itself explicitly
to tool-call purpose text. `chat_title._ui_language()` resolves the same tag
through the shared `context.ui_language_tag()`, and `_build_title_prompt()`
interpolates a directive into the prompt's `{language}` slot — outside the
delimited transcript, so a message that quotes the directive cannot restate it.
`""` omits the slot entirely and the prompt stays byte-identical to the one
auto-language workspaces have always sent.

Two consequences fall out of naming in a non-latin script:

- **The prose guard needs a second ceiling.** `label_guard.looks_like_prose`
  (shared by every label path -- the session title, the Slack/Telegram
  conversation name, the nav link chips and the session summary -- and reached
  from `chat_title` through its `_looks_like_prose` alias) rejects a reply that
  is a sentence rather than a name, and its word ceiling counts `str.split()`
  tokens — which is 1 for any length of Chinese, Japanese or Thai.
  `TITLE_MAX_UNSPACED_CHARS` bounds those scripts by character instead, counting
  only unspaced-script characters so latin identifiers in a mixed title stay
  free, and the full-width terminators `。！？` are matched without the ASCII
  rule's trailing-whitespace requirement (those scripts do not space after
  punctuation). Both ceilings are parameters, because the prompts differ: the
  title defaults (12 words / 24 characters) sit above its 3-6 word contract,
  and the 18-word session summary passes its own.
  Korean is spaced, so the word ceiling bounds its long sentences, but a SHORT
  Korean refusal clears every other check -- and Korean puts the refusal verb
  last, so English-style prefix openers cannot catch it. `looks_like_prose`
  therefore also matches Korean sentence shape: the sentence-final polite
  conjugations (`KO_SENTENCE_ENDINGS`, the formal "-nida" family and the
  informal-polite "-yo" family) plus the apology opener (`KO_PROSE_OPENERS`),
  which a title as a noun phrase never carries. A plain-form (banmal) Korean
  refusal remains a documented false negative, and a sentence-form Korean
  title loses to the fallback name -- the deliberate direction of the trade,
  since a fallback name is still the user's own words while a stored refusal
  is the bug. The sentence-shape signals (terminators, Korean conjugation) and
  the narration openers (`PROSE_OPENERS`) are parameters too, for the one path
  whose label IS a descriptive sentence: the session summary runs the guard
  with `sentence_shape=False` and without the conversation-referring openers,
  since "the conversation covers ..." is its legitimate shape and a false
  positive there is re-spent on a model turn at every later list.
  Every other shipped language is covered by one language-neutral rule,
  `label_guard.ends_like_sentence`: a reply that ENDS in a sentence terminator
  of any script (`.` `!` `?`, the danda `।`, the Arabic `؟`, `。` and kin) and
  holds a comma of any script or `SENTENCE_MIN_WORDS` (4) words is a sentence,
  not a name -- the prompts ask for no punctuation, and a name never closes a
  clause. A name of three words or fewer with a stray final period stays a
  name. The danda and the other spaced terminators also count mid-reply, like
  the ASCII ones, so a two-sentence Hindi or Bengali refusal is caught. Paths
  that strip a final period before checking (`chat_title._validate_title_reply`,
  `messaging/auto_title.clean_title`) read this shape from the reply line
  before the strip; the session summary runs with `sentence_shape=False` and
  skips it. A short refusal with NO terminator in a language other than
  English or Korean is the remaining documented false negative: without the
  terminator it has a name's shape.
- **The reveal animation needs characters.** The sidebar types a new title in one
  word at a time; a single-token title skipped the animation entirely, so
  `_title_reveal_prefixes` steps unspaced scripts two characters at a time
  instead, landing in the same step count as an equivalent latin title. Every cut is extended to the end of the grapheme cluster it lands in (`_grapheme_end`), so a frame never shows half a Thai tone mark, flag, skin-tone or ZWJ emoji sequence.

`_clean_title` strips the full-width and CJK quote/period forms (`「」`, `“”`,
`。`) alongside the ASCII ones, since that is what a zh/ja reply wraps a name in.
The set is `label_guard.TITLE_WRAP_CHARS`, which `messaging/auto_title.clean_title`
strips too. A 《》, 「」 or 『』 mark the trim took from one end while its partner stays inside the
title goes back, since it is part of the name (`《三体》读后感` keeps both marks; only a pair
wrapping the whole title, `《三体》`, comes off). It also keeps the reply's first line only -- the rule
`messaging/auto_title.clean_title` states as "Keeps the first line only" -- so a
`SKIP` verdict followed by a reason collapses back to the bare control word.
`_validate_title_reply` treats BOTH taught control words (`SKIP`, `KEEP`) as
no-title sentinels on every path, matched case-insensitively, alone or with a
punctuation-separated reason on one line (`label_guard.is_verdict_reply`, the
same check the messaging namer and the session summary run against their own
taught word) -- while a real title that merely opens with the word ("SKIP and
KEEP handling", "KEEP-ALIVE header bug") survives.

#### The tag also writes a Bot's hidden turns

A Bot's first welcome, its goal check-ins, its `[Worker report]` and
`[User action]` turns, and its upgrade and rebind notices are hidden gateway turns
(`mate_welcome.dispatch_hidden_turn`) with no user text to follow, and the
`[UI LANGUAGE]` block scopes itself to tool-call purpose text, so without a
tag named in the prompt they come back in English. Both preambles
(`welcome.preamble`, `wake.preamble`) and the notice texts (`upgrade_notice`,
`upgrade_notice_kept`, `upgrade_notice_held`, `upgrade_notice_policy`,
`rebind_notice`) carry one language sentence,
`hidden_turn.language_default` ("`[UI LANGUAGE]` when it is shown, else English"),
and `mate_welcome.with_language` swaps it in place for one naming the tag, so a
prompt always holds exactly one language directive. The tag comes from
`mate_welcome.hidden_turn_language()`: the configured tag through
`context.ui_language_tag()`, else -- for the welcome only -- the opening tab's
`X-UI-Lang` header (`activeLocale()`, sent by `api.memberGreet`), validated by
`normalize_ui_language_tag` and used for that request only, never persisted.
`en` and an unusable tag swap nothing, so an English install's prompts stay
byte-identical. The welcome is told to write in the tag
(`hidden_turn.language_first`); a check-in runs in a thread the user has written
in, so it is told to follow the user's language there, falling back to the tag
(`hidden_turn.language_thread_or_tag`). A worker report, a user-action turn and
the upgrade, kept and rebind notices (`mate_thread_wakes._flush`, which reads the
tag off the loop) run in the same thread and get the same sentence. None of these
has a tab behind it, so on a "follow the browser" install they keep the
default sentence.

### Response verbosity reaches every agent

`dashboard.verbosity` describes how the PERSON wants replies to read, so it is
delivered as session-context chrome — the same class as `[CURRENT DATE]` and
`[UI LANGUAGE]` — not as a token an agent prompt has to opt into.
`context_assembly/sections.py::_build_response_preferences_section(cfg)` renders the level's
rules (`_reply_style_rules`) inside a `[RESPONSE PREFERENCES — MANDATORY]` …
`[END RESPONSE PREFERENCES]` frame whose one sentence of preamble states that the
rules bind every reply, on every surface, for every agent, and outrank any
response-style guidance in the agent prompt. `default` and any unknown value
add no style rules.

`dashboard.preferred_language` rides the same frame. A set code appends a
`## Reply language` section (`_reply_language_rule`) after the level's rules, so
it applies at `default` too: reply in that language even when the message mixes
languages, switch only when the user asks in the conversation, keep code and
identifiers verbatim, and leave text written for other readers (commits, PR
text, code comments, public posts) in the project's own language. The section
says it outranks the levels' "user's language" line, which is written for the
auto case. A frame carries one language rule: Answer Only's own "Reply in the
user's language." (`_ANSWER_ONLY_LANGUAGE_LINE`) closes its rules only when no
`## Reply language` section renders, a set code or a stored Auto language
being the more specific rule. Concise keeps its "Preserve the user's language"
bullet, which is about content too. The frame renders `""` only when the level
is `default` AND no language rule applies.

Under Auto (no code set) a chat judges its language once, from the first real
request its person typed that holds enough words (`reply_language.detect`,
script-based), and stores it on the slot (`_ChatSlot.reply_language`, persisted
with it). Every turn then carries the Auto `## Reply language` line
(`_auto_language_rule`): the name from `reply_language.NAMES` for a script one
language owns (Han as "Chinese" in the user's own script, kana as Japanese,
Hangul as Korean), else, on a turn that answers at least three words the person
typed in the composer (`reply_language.OWN_REQUEST`, never stored), "Reply in English. If the user writes in
a different language, follow the user." With no language named, a model
answered English requests in German after a tool result. A line that names a language
goes on with one exception that comes first: a reply language the user asked for, in
the conversation or in a saved preference, the latest request first. Without it the name beat a saved "The user
wants replies in German". It also says to skip a saved line about which language the
assistant replies in: an older memory pass stored such lines from the assistant's own
wrong answers. Every other turn (a wake, a
worker report, a channel's message, a button's label, words too few or not surely the
person's: `dashboard/turn_own_words.py`) says "Reply in the language of the user's
latest request, unless the user asked for another language.", since the English line
beside an English wake turned German and French chats to English.
Cyrillic, Devanagari and Bengali script each belong to several languages, so
they take the follow-user line and give hidden turns no tag. A fixed setting renders
exactly as above and clears the stored value, so a switch back to Auto judges
again. A hidden-turn preamble (`mate_welcome.hidden_turn_language`) uses the
stored named language before the UI language. Detection counts only characters
in the selected script's ranges against letters from all other scripts. It
requires at least two selected-script characters and a weighted count at least
as large as the other-letter count. Han, kana and Hangul count twice; Japanese
includes kana and Han and needs at least as many kana as Han, or hiragana in
two separate runs.
If the selected script does not qualify, three words store the follow-user rule;
shorter requests leave the chat unjudged.

`build_message` mints the frame as its own trusted part on every session-start
turn (full, `minimal_context` cron, and slim resume), placed AFTER the scrubbed
session-context block rather than inside it, so a built-in agent, a custom
agent spec and a cron digest all receive it at the same once-per-session cost.
The placement is load-bearing: both frame markers are in
`_STRUCTURAL_MARKER_RES`, so a forged frame inside memory, channel history or a
peer's message is rewritten to `[marker-removed]`, and a frame that rode inside
the scrubbed block would be rewritten too. The genuine frame is therefore
minted only after the scrub, exactly as the post-compaction skills index is.

Every follow-up turn that is not a post-compaction re-injection also carries a
short frame (`sections.py::reply_language_refresh`): a one-line reminder of a
non-default `dashboard.verbosity` level (`_REPLY_STYLE_REMINDERS`, headed
`## Reply style: <level> (still on)`; none for `default`, none for a Bot whose
Soul sets its voice) and `## Reply language`: when a language is set, the
rule's short form (`_reply_language_reminder`), the Auto line above otherwise.
The short form keeps each instruction of `_reply_language_rule` (that language
whatever messages, tool output or files use, another one only when the user
asks, precedence over the `[UI LANGUAGE]` reply sentence, payload kept as
written, the project's language for other readers) and leaves out its reason
and its "rule above" referent; the session frame, re-sent at resume and after
compaction, keeps the whole rule. Without the style line a Bot's
Slack turns and worker reports after the first carried no style rule and ran
long. Either body keeps the "only when the user
asks" exception: a user who asks for another language mid-conversation is not
overruled by the next turn's reminder. A long session's
later turns -- auto-nudge and monitor cycles, work-ledger wakes, worker reports
via `session_send`, crons -- carry English nudge templates and tool output and
no other copy of the rule, so without it the model drifts to English. The
reminder is minted in `build_message` beside the `[RUNTIME]` refresh, the one
place every follow-up turn is built; the templates and tool output themselves
are never translated. A worker reads the same line, and its prompt tells it to
write `work_report` `summary` (shown on the goal board) in that language.

A `subagent:` session and a workflow run's own (`wf:` and its siblings) are the
kinds that do NOT receive the frame (`_response_preferences_apply` over
`sections.AGENT_READ_SOURCES`, resolved through the same runtime-source seam
as `[RUNTIME]`): the final message goes to a parent agent or to the run's script,
which needs the caveats and edge cases the `answer_only` level tells the writer to
drop. A workflow's result is also shown to the person who started the run, so its
sessions get the reply language as one line outside the frame
(`workflow_language_line`): the set language, or "Reply in the user's language."
under Auto. It is sent at session start and with each later step of a named session.

Session-start context is what compaction drops, so `build_message` re-injects
the block on a continuing turn with `needs_reinjection` set, beside the skills
index, under a `[REINJECTED AFTER COMPACTION — response preferences]` line. It
re-reads the setting at that moment: a level changed mid-session is what comes
back, not the pre-compaction copy. The messaging pipeline
(`messaging/dispatch.py`) consumes and forwards that one-shot flag the way the
dashboard chat runner does, so a channel session's compaction re-injects the
skills index and this block.

There is no `{{VERBOSITY_BLOCK}}` prompt token. No shipped prompt (`config/prompt.md`, the
conductor/worker prompt constants in `agent_parts/spec_prompts.py`) carries the token, and `test/test_verbosity_config.py` pins that;
`_resolve_prompt_templates` still strips a stale token from a spec copied before
the move so the literal never reaches the model. `context_blocks._MARKERS` knows
the frame as `response_preferences`, so the context-breakdown panel attributes
its bytes to their own block rather than to `[UI LANGUAGE]`.

`{{WIDGET_BLOCK}}` deliberately stays a prompt token. `dashboard.widget_density`
is not a preference about the person; it describes what the rendering surface
can show, and `_resolve_prompt_templates` already gates the block on
`has_dashboard_surface(session_key)`, so a session with no chat window gets
none of it whatever the prompt says. There is no author-diligence gap to close.

`{{COMPUTER_USE_BLOCK}}` is a prompt token for the same reason: it describes
what the session's agent spec mounts, not a preference. `_resolve_prompt_templates`
fills it from `agent._computer_use_spec_gate()`, read when the session's backend
spawns (session start and resume); see
[computer-use.md](computer-use.md).

`{{BROWSER_BEGIN}}` and `{{BROWSER_END}}` mark the Browser section in place for
the same reason: whether a session can browse is a property of the host. The
section stays while `browser_harness.ops.browsing_available()` holds, cannot be
read, or finds an install an update broke (the first op repairs it), and becomes
a short pointer otherwise, read at session start; see
[browser.md](browser.md#capability-model).

`{{SLACK_BEGIN}}` and `{{SLACK_END}}`, and each `{{PERSON_CHAT_BEGIN}}` and
`{{PERSON_CHAT_END}}` pair, mark spans that follow who reads the session. Both go for
a session no person reads (`sections.no_person_reads`): a sub-agent's, whose reader is
its parent, and a workflow run's own, whose reader is its script. Slack's Resume can
bind any other listed session to a thread ([slack-gateway](slack-gateway.md)). A key
that a dashboard tab shows keeps the spans: the result tab of a workflow such a session
started runs a person's turns on that key; see
[context management § 3](../../architecture/context-management.md#3-sub-agent-sessions-spawn_run).
The `{{AGENT_READER_BEGIN}}` and `{{AGENT_READER_END}}` pair marks the other reading,
which a session renders exactly where it loses the person-chat spans.
A kept span reads as if the file had no markers, and a marker without its partner
is dropped with its text kept.

The process-lifetime rule of `config/prompt.md` names a one-shot `command` cron
job, which native Windows refuses at create
(`mcp_cron_vet._command_cron_platform_refusal`). On native Windows
`agent_spec._render_contract` swaps that rule for
`sections.WINDOWS_RUNTIME_PROCESS_RULE`, which names a `script` job; every other
platform keeps it word for word.

### Foreign-agent import onboarding state

`DashboardConfig.import_onboarded` is a separate workspace-persistent gate from
`dashboard.onboarded`. The import gate controls the first-run foreign-agent
review; `onboarded` continues to control the existing theme/feature onboarding.
The import gate is evaluated first. Completing or skipping import sets only
`import_onboarded`; it does not silently complete the later onboarding.

For backward compatibility, a config that omits `dashboard.import_onboarded`
is migrated from `dashboard.onboarded`. An already-onboarded user therefore
starts with `import_onboarded=true` and retains legacy status past the new first-run
gate, while a new or not-yet-onboarded workspace sees import before the existing
onboarding. `GET /api/theme/boot` exposes the resolved `import_onboarded` boolean
alongside the existing non-secret theme boot fields.

With the `dashboard.feature_previews.first_run_cards` preview on, first run opens neither
the import nor the tour: the boot answer carries `first_run_cards: true`, and the owner's
first page saves both flags in one `PUT /api/config/theme`. The harness choice and sign-in
before them (`FirstRunSignInHold`) are unchanged, and the save waits until they let the app
go. A page load that left a setup screen for Settings saves nothing. After their Skip or
"Set up later", or when their status cannot be read, both chapters still open on that page
load, as the tour's last card names the sign-in. In a tab that holds "Tell Kiro about you"
answers not saved yet, the tour goes on after a reload. A save that is refused
is said once, and the next page load tries again. A flag that `config.local.json` holds at
`false` is no refusal: it asks for first run on each page load, and this one has no
screens, so nothing is said. `/onboarding` still plays both chapters, and
Settings > General still opens the import alone.

The frontend also recognizes the older browser-only `mc-onboarded` marker when
no `mc-import-onboarded` marker exists. Before applying false server defaults,
it persists both onboarding flags through `PUT /api/config/theme`; an explicit
newer import marker remains a cache only and continues to yield to server state.

Foreign settings are never deep-merged into `config.json`. The importer applies
only its explicit non-security settings allowlist, preserves every existing
Kiro Crew value on collision, and reports unsupported or secret-bearing source
settings without copying them. Foreign credentials, security policy,
approval/sandbox settings, agent/runtime state, hooks, and arbitrary unknown
config sections cannot enter configuration through this path.

### Meet Bots first-run state

`DashboardConfig.crewmates_onboarded` is a legacy completion record of the
retired guided create flow. Nothing reads it to decide what to show: entering
Bots opens Bot's chat or the remembered one, and creating a Bot
happens on the New Bot card (see [crew-mode](crew-mode.md)), which neither
reads nor writes the flag. `GET /api/theme/boot` and `PUT /api/config/theme`
keep carrying it for compatibility; the dashboard neither reads nor writes it.

### `ChannelConfig.from_dict(data: dict) -> ChannelConfig`
Parses a channel config entry from JSON. Invalid activation values fall back to `"mention"`.

### `KiroCrewConfig.channel_config(channel_id: str) -> ChannelConfig`
Returns the effective config for a channel:
1. Explicit entry in `slack_channels` → returned as-is
2. DM channel (`D`-prefix) → `ChannelConfig(activation=slack_dm_activation)`
3. Group/public channel (`C`/`G`-prefix) → `ChannelConfig(activation="mention")`

### `KiroCrewConfig.slack_show_thinking(channel_id: str) -> bool`
Whether a turn in *channel_id* posts the model's thinking: the channel's
`ChannelConfig.show_thinking` when it is `True` or `False`, else `slack.show_thinking`.
`ChannelConfig.from_dict` reads a value that is not a boolean as unset (`None`).

## Environment Variables

| Variable | Purpose | Default |
|----------|---------|---------|
| `KIROCREW_HOME` | Override config/data directory | `~/.kiro/crew` |
| `KIROCREW_PORT` | Operator-selected dashboard port; also persisted by service install | `5476` |
| `KIROCREW_BOUND_PORT` | Gateway-observed bound port exported to child processes after listen | Unset before bind |
| `KIROCREW_BOUND_HOST` | Gateway-exported bound host family, inherited by children: absent for a `127.0.0.1`/`0.0.0.0` bind, `::1` for a `::`/`::1` bind, the address itself for a specific-interface bind (`dashboard/server_runtime/listener.py`); app backends read it to pick their origin host, and pods drop it | Unset before bind |
| `KIROCREW_BIND` | Explicit IP bind-address override for containers/orchestrators | `127.0.0.1` in the public build |
| `KIROCREW_CORS_ORIGINS` | Comma-separated additional browser origins accepted by CSRF/WebSocket checks | Empty |
| `KIROCREW_WORKSPACE` | Override workspace root directory | Platform-dependent |
| `KIROCREW_PROJECT_DIR` | Override agent config/skills directory | Auto-detected |

## Config File Format

```json
{
  "agent": {
    "approval_mode": "auto",
    "streaming": true,
    "provider": "acp"
  },
  "session": {
    "timeout_secs": 3600
  },
  "taskrunner": {
    "max_parallel_steps": 2
  },
  "memory": {
    "history_idle_hours": 3.0,
    "history_max_days": 365,
    "persistence_enabled": true,
    "inject_memory": true,
    "inject_lessons": true,
    "inject_activity": true
  },
  "knowledge": {
    "auto_add_documents": false,
    "auto_ingest_artifacts": false,
    "auto_ingest_artifact_kinds": ["markdown", "text", "html", "json"],
    "embed_timeout_secs": 10.0,
    "embed_content_budget": 0
  },
  "hooks": {},
  "slack": {
    "command": "kirocrew",
    "allowed_users": [],
    "tracking_channels": [],
    "dm_activation": "always",
    "channels": {
      "C0123ONCALL": { "activation": "always", "agent": "ops" },
      "C0456REVIEWS": { "activation": "mention", "agent": "reviewer" },
      "C0789GENERAL": { "activation": "off" }
    }
  },
  "dashboard": {
    "url": "http://my-host.example.com:8080"
  },
  "snapshot_dir": ""
}
```

`dashboard.entry_port` (default `0`, off; restart) is a second port for a reverse
proxy on this machine, bound on both loopback addresses (127.0.0.1 and ::1); the
bind address is not configurable. On Windows each entry listener has a listener
guard. An integer that is neither `0` nor 1024 to 65535, or that
equals the gateway's own port, or that equals `dashboard.shared_crew.ssm_port`
while the SSM listener is configured to run, stops the start of the regular or
the headless `kirocrew gateway` (`EntryPortError`). The API-only server (`--slack-only`) neither checks the value
nor opens the port: it logs a warning and starts.
The shared config validation replaces a wrong-typed value (for example `8443.5`,
`"abc"`, `true`, or `null`) with the default `0`, so the entry port stays off. It
logs `Config: type mismatch at 'dashboard.entry_port': ...; using default`.
Legacy numeric handling coerces a numeric string such as `"8443"` or an integral
float such as `8443.0` to the integer `8443`, so the port opens if it can be bound.
A wrong value stops the start before any app backend is spawned. A port that
cannot be bound also stops the gateway's start. The port opens in the regular and
the headless `kirocrew gateway` only. The proxy must send a `Host` that names loopback
(`127.0.0.1`, `[::1]` or `localhost`); the entry port answers a request to a Crew
API route with any other `Host` with `400`, and many proxies pass the client's `Host` through unless told otherwise. The
value is one per data home, so a second gateway started on the same data home
(another `--port`) finds the entry port held and does not start (`EntryPortError`).
`PATCH /api/config/kirocrew` does not change the key: `READONLY_REASONS` lists it
read-only with reason `reach`, as it does `tunnel.enabled`, so it is set in the config
file or with `kirocrew config set`.
See [dashboard-token-auth.md](dashboard-token-auth.md) (*Entry port*).

The `dashboard.url` field supplies the browser-facing/reverse-proxy origin and,
when present, a candidate port; its origin is added to the CSRF/WebSocket allowlist.
It does **not** widen the TCP bind in the public build, which remains
`127.0.0.1` unless the operator explicitly sets `KIROCREW_BIND` to an IP address
(for example inside a container). When omitted, the dashboard defaults to
`localhost:5476`.

A **malformed** `dashboard.url` (e.g. an unterminated IPv6 literal `http://[::1` or a non-numeric port `http://host:notaport`) does **not** abort startup: `parse_dashboard_url` degrades to the defaults (`""` host, port `5476`) and logs a warning, so a single typo in the config can never take the gateway down on boot. `KIROCREW_PORT` still overrides the port regardless.

The moment the dashboard's port is **reserved** (bound and listening, not yet
accepting — before any app backend spawns), the gateway **exports the
actually-bound port as `KIROCREW_BOUND_PORT`** into its own environment, so
every child it spawns (kiro-cli sessions and their MCP stdio servers) inherits
the truth instead of re-deriving a guess from `dashboard.url` — a portless URL
would otherwise collapse to the default port in the child even when the
gateway is bound elsewhere (including `--port auto`, where the OS assigns the
port and no config field ever names it). It is a **distinct variable from
`KIROCREW_PORT`** on purpose: `KIROCREW_PORT` means operator intent and is
persisted by `service_environment()` into unit files, while
`KIROCREW_BOUND_PORT` is ephemeral observed truth that must never be frozen
into persistent config. Clients read it via `port_resolution.resolve_client_port`,
one precedence step below the operator override.

## Model Resolution Chain

Default-model precedence is owned by [model-selection](../common/model-selection.md),
and `loader.resolve_effective_model` is its single implementation: crew agent
model, then the bound kiro agent's pin, then, for a session an app owns,
`apps.<name>.model`, then `agent.model`, then
`KiroCrewConfig._resolve_agent_model()` (the installed `kirocrew.json`, then the
bundled `config/defaults.json`, then `DEFAULT_MODEL`, the `auto` sentinel that the
ACP client leaves off the wire).

## Load-time Error Handling

Every in-tree reader of `config.json` and `config.local.json` reads the live file
through `loader.read_config_text`, which drops a leading UTF-8 BOM an editor may
add; readers of copies (the pod seed and export bundles) and `agent._load_json` use
`user_json.strip_utf8_bom` directly. Writers emit plain UTF-8, so a locked write
removes the mark. `test/test_config_json_bom.py` walks the source by AST and
allows a direct read of the live files only inside `read_config_text`.

A file nested too deep to parse raises `json.JSONDecodeError` in `read_config_text` and
`read_endorsed_config_text`, not the `RecursionError` of `json.loads`. So every reader gives it the
answer it has for a half-written file (`test/test_config_too_deep_readers.py` compares the two for each),
and a new reader needs nothing of its own. `any_depth=True` returns the text all the same. It is for a
caller that catches `RecursionError` where it parses (the load, the agent spec builder, the governance
scan) or that hands the text to the owner to repair (`kirocrew config edit`); the same test names them all.

A file that is not UTF-8 raises `resolution.ConfigNotUtf8Error` there, a
`UnicodeDecodeError` whose text is the path, the line and column of the first byte
that does not decode, and the fix, and never text of the file. A file saved as UTF-16 or
UTF-32 (Windows PowerShell 5.1's `>`, Notepad's "Unicode"), which
`user_json.wide_encoding` recognises by its byte-order mark or its NUL pattern, is
named as such at line 1, column 1, and the file stays ignored rather than decoded: its
settings would otherwise take effect unreviewed. A refused save and the
live watcher repeat that text. The loader and the agent-spec readers log it through
`resolution.log_unread_config`, once in a process for each such place, and
`syntax_report` reports the file at start as it reports a JSON syntax error. The loader
does not know which settings are in effect, so its notice says only that the file is
ignored, and a gateway's terminal drops it: the start report is the one message there at
start, and the live watcher's warning when the file breaks later (its warning for a
tear the gateway booted on and the start report named goes to `gateway.log` only). The
history-index child drops its own copy. Other failures on the file stay on the terminal,
their tracebacks in `gateway.log` only.

These rules apply to `KiroCrewConfig.load()`; mutation helpers fail closed on a
corrupt existing document as described above.

- Missing file → defaults. Only a path `lstat` does not find is missing: a link at
  `config.json` or `config.local.json` whose target cannot be read, with no endorsed
  copy, loads every setting as for an absent file but sets `_config_layer_unread`, so a
  default-on Feature Preview reads off; the read is not cached, and the next read after
  the target returns is clean.
- Invalid JSON, or a document that is not a JSON object → defaults (warning
  logged), with the base file marked unreadable and its sections degraded (see the
  degraded-sections rules above)
- Missing fields → individual defaults: each is the default declared on its DTO
  field, apart from the departures listed under "Defaults come from the DTO fields"
  above
- An enum value outside its set → that field's default, with a logged line. A
  nullable (`X | None`) enum field's schema `enum` carries `null` as a member, so
  its unset default validates silently; the flattened `ConfigEntry.enum_values`
  leaves `null` out and `nullable` says it instead
- An out-of-range number → clamped (see "Security-Bounded Config Clamp")

### The `path` field

`PATCH /api/config/kirocrew` takes one dotted key as a string. Any other JSON type is a 400
`path must be a string` (`invalid_field_type`), with nothing written.

### Editable choices (`enum`)

`PATCH /api/config/kirocrew` accepts an `enum` entry of `_EDITABLE_CONFIG` when the value equals
one of its `values` (or its `values_fn` result), and stores that member rather than the value
sent. For `browser.live.max_fps` (`[15, 30, 60]`) a JSON `15.0` equals `15`, and the loader reads
only an int, so storing the float would make the route answer 200 while the live view ran the
default rate. Pinned by `test/test_config_browser_section.py::TestPatchRoute::test_an_integral_float_frame_rate_is_stored_as_the_choice`.

### Editable string lists (`str_list`)

`PATCH /api/config/kirocrew` accepts a `str_list` entry of `_EDITABLE_CONFIG` as a JSON list
whose items are all strings, and nothing else (a scalar, `null`, an object or a mixed list is a
400 `must be a list of strings`, with nothing written). Every `str_list` entry declares
`max_items` and `max_item_len`, and a longer list or a longer item is a 400 (`must be at most
<n> items`, `each item must be at most <n> characters`), as every `str` entry has a `max_len`;
`skills.extra_paths` allows 64 items of up to 4096 characters. An entry that also declares
`item_pattern` (`browser.credentials.domains`, `dashboard.browser_local_origins`) refuses a list
with any item that does not fully match it, a 400 `an item has the wrong shape`. All three
checks live in one helper, `_str_list_problem`, which the nested `str_list` keys of a `dict`
entry (`dashboard.update_nudge.skipped_versions`) use too. A refusal records only the key
as its SEL resource, never the value. Without an `item_pattern`, the check within the bounds is
shape only: `[]`, empty items from a non-UI caller, duplicates, relative and non-existent paths
are stored as sent, in order. `skills.extra_paths` is such an entry. It is written through the normal locked
writer, and the `SkillsLoader` watcher applies it live (no restart): the loader's own
screening (expansion, resolution, sensitive-path exclusion, existence) stays the only judge of
a path. Settings → Skills trims each line and drops blank ones before it sends the list; the
same list is what `kirocrew config set skills.extra_paths --value-base64=…` stores.
`dashboard.change_cards.check_setting_value` calls the same `_str_list_problem`, for a card that
could carry the list; none can today: `resolve_setting` refuses a `str_list` key `no_write_path`
before any value is read (see crew-mode).

### Default context discovery

`skills.max_triggered=0` disables per-message trigger injection, not discovery.
The default entry (`lazy_load=true`) is a bounded usage-ranked index carrying each
skill's path, and one line naming the families it leaves out. An install last
written by 0.6.x or earlier has its materialized `false` removed once on upgrade
(see "The legacy `skills.lazy_load` rewrite"). `lazy_load=false`
selects the shorter entry: up to eight names (up to six of them the user's own
skills, the rest the highest-ranked remaining skills) with short purposes plus
`skill_search` guidance for short keywords. An agent with its own `skill://`
mapping gets neither -- those skills arrive as complete instructions. Both preserve pinned instructions, confined project-body
limits and explicit loading. Thread history scales with the model window
independently of the fixed old-activity allowance; no additional config switches
are introduced. The model window also derives the non-configurable protected-content
safety ceiling: `max(3 * 33,000, floor(window_tokens * 4.0 * 0.125))` characters.
Crossing it omits complete lesson entries first and reports their count; preferences,
safety rules, and date/runtime identity stay whole. This does not change the fixed
33,000-character optional-content allowance.

## Settings → Advanced: every key, one validated writer

Settings → Advanced (`website/src/pages/settings/AdvancedPanel.tsx`, rows in
`website/src/components/allSettings/AllSettingsList.tsx`) lists every config key in
one list, so a person can change one without editing `config.json`. The page is
hidden: `SettingsPage.tsx` lists no `advanced` tab, so `/settings/advanced` opens
the first tab, and Settings search has no entry for it. The panel code, the schema
records below and the generic PATCH rule stay in place. A key with a
control of its own elsewhere in Settings is a row with a link to it, never a second
control. The frontend holds no list of keys. `GET /api/config/schema` adds an
`allSettings` record to each entry the page lists, built by
`dashboard/config_all_settings.py`:

| Record | Meaning |
|---|---|
| absent | not listed: a `sensitive` or `deprecated` field, a whole section, a map, a list of non-strings, a `*` path |
| `{"mode": "control", "settingId"}` | a Settings control names the key: its registry `configKey` (`settings-registry.generated.json`), a `PUT /api/dashboard/config` row, or a `PUT /api/config/theme` row; the row links to that control |
| `{"mode": "control", "page": {tab, sub?, highlight?, params?}}` | the key's control lives on a page that does not name it: `_OWNING_PAGES` (each row checked against the page's own writer; `params` is the query that opens the tab holding the control, e.g. `?focus=settings` on Settings → Memory), a channel section (`slack.*`, `teams.*` …, the channel's page writes the whole section), or a preview flag (Feature Previews) |
| `{"mode": "readonly", "reason"}` | shown, never written here; `reason` is a `WHY_*` code the page turns into one plain sentence |
| `{"mode": "edit", "control", "resettable", ...bounds}` | the row offers `control` (`bool`, `enum`, `int`, `float`, `str`, `str_list`) |

A `control` row is never written here: `_blocked` refuses a generic rule for it, and
a curated `_EDITABLE_CONFIG` rule its own page saves through is unchanged. A link
row still shows the key's current value. A key `PUT /api/dashboard/config` writes
(its `_allowed` set) is never an `edit` row: its own page owns the control.
Its control names it with `configKey`, or `DASHBOARD_SETTINGS` lists it, and a test
reads `_allowed` from the route's source to check each key.
The same holds for a key another route writes with its own rule: `_OWNING_PAGES`
links it to that route's page (`memory.history_max_days` and
`memory.history_idle_hours` to Settings → Memory's Settings tab, whose
`PUT /api/memory/settings` keeps at least 7 days and 0.5 hours; `agent.log_level`
to Developer → Logs), so a generic
write cannot skip that rule. A key such a route writes as one step with other keys
and that has no control (`memory.embedding_provider`) is read-only (`owned`).
The two MCP safety switches, `mcp.protect_kiro_permission_rules` and
`mcp.honour_auto_approve`, stay in `READONLY_REASONS` (`safety`) and link to their
Settings → Security → Safety switches controls through the registry `configKey`.
Their only dashboard writer is the owner-gated `GET`/`PUT
/api/security/safety-switches` ([security](security.md), "Owner's MCP safety
switches"), so neither this PATCH nor a change card can write them.

An `edit` row saves when its control changes, with no confirm step. A text,
number or list field saves when it loses focus (or on Enter); a toggle or select
saves on change. Beside the control, a status line reads the row's save mutation
and is announced politely (`role="status"`, `aria-live="polite"`) without moving
focus: before any save it says what will save the value ("Saves when you leave
the field" for a draft field, "Saves as soon as you change it" for a toggle or
select), then "Saving…" while the PATCH and its refetch run, then "Saved". A
Reset is a save and shows the same states. A refused save hides the status line
and shows "Not saved" instead. The line holds no state of its own. A row the
gateway marks `resettable` offers "Reset to default". Clicking it sends nothing:
the row shows an inline prompt with the current value ("Reset to default?
Current: github, slack") and two buttons. The prompt's Reset sends `unset`;
Cancel or Escape closes the prompt and sends nothing. Focus moves to Cancel when
the prompt opens and back to "Reset to default" when it closes. A refused save
offers "Discard my edit", which clears the error and shows the saved value
again; it writes nothing. The
PATCH reply is the same config body every Settings save gets. The masked config
view does not fill every leaf: a sub-key of a stored dict section
(`dashboard.terminal.max_sessions`, `orphan_timeout_s`) is absent when the file
never set it, and its reader uses the default. An `edit` row whose path the view
leaves absent shows its schema default and compares Reset against it, so the field
shows the value in force and Reset is disabled. A `null` on a nullable key is
stored as written (the route stores a null its generic check accepts).

Every row control refuses another write while its save or Reset is pending,
including the refetch. The enum passes `busy` to `SimpleSelect`, and the shared
`send` handler refuses a draft field's late blur while its earlier save runs.
Every save attempt (including Reset) invalidates all queries on the
dashboard's query client, on success or error. Active queries refetch immediately;
inactive queries, such as `tipsStatus` and `tipsAll` while Chat is closed, refetch
when used again despite the default `staleTime: Infinity`. The success handler
awaits the refetch before resetting the draft, so the row shows the gateway's
reread value. Advanced saves are rare, so the extra reads are accepted rather than
maintaining a second list of which queries depend on each config key.

The remaining read-only rows have no control anywhere in Settings. `READONLY_REASONS`
names each one with its reason (`safety`: what the agent may run or skip asking;
`sign_in`: how sign-ins are kept; `reach`: who can reach this machine, the agent or a
session; `share`: activity sent to another service, such as `telemetry.traces_enabled`,
whose reader sends each turn's spans to the collector the config or the gateway's
environment names; `owned`: another step changes it;
`marker`: Kiro Crew sets it itself; `alias`: the top-level `observe_max_messages` /
`observe_ttl_hours`, which the loader reads and `to_dict` saves under `slack.*`). A
listed key is read-only even when it has a curated rule (`browser.live.mask_passwords`,
which the browser spec keeps on with no control): `_blocked` is checked before the
curated branch. A key
is also read-only when it carries a non-channel tag. A tag alone does not mean
that the key sends activity: WakaTime's API address uses `share`, its OAuth client
ID uses the explicit `sign_in` reason, and the publish destination list and artifact
relocation roots fall back to `text`. Other tagged types fall back to `compound`.
A key is also read-only when
`_MOVED_CONFIG_FIELDS` names it, when `edition_locks.config_path_locked` holds it
(`locked`), when it is free text or a list not in `TEXT_EDIT_PATHS` (`text`), or when
its curated rule has no drawable control (`normalized`, `dict`, a `values_fn` enum:
`compound`).

Every other key with a curated rule is edited with that rule. A key with none gets a
schema-derived rule from `generic_spec`: booleans, integers, numbers and enums by
type; free text and string lists only when `TEXT_EDIT_PATHS` names them, since a
path, URL, host or command line is where a careless value does the most harm.
By default, integer and number bounds only keep an absurd value out of the file
(`0` or a negative default up to `10**12`), and the loader clamps the field at
read. An integer listed in `loader_builders._SECURITY_BOUNDED_FIELDS` takes that table's own
range instead (`_security_bounds`): the loader records a clamp of one of those as
possible tampering, so a save from this page must never need one. A curated rule
for such a key already uses the same range, and a test checks every row of the
table. A key that `_clamp_security_bounds` also clamps past the range the page
can state is read-only instead: `agent.subagent_timeout_secs` (`safety`; no table
row, because the rule is 0 or at least `SUBAGENT_TIMEOUT_MIN`, and a non-zero
value below it is raised) and `agent.tool_approval_timeout_secs`
(`compound`; lowered to `chat_turn_timeout_secs` less `APPROVAL_TURN_MARGIN_SECS`).
A number field that declares `min` or `max` in its `_meta` takes that side instead
(`_declared_bounds`): its loader replaces a value past it with the default or an
off value rather than clamp it (a 35-day `monitoring.max_runtime_secs` runs as the
shipped 7 days, a `monitoring.budget_notice_pct` of 100 and a
`messaging.daily_reset_hour` of 24 as off, an `instances.tunnel_base_port` of 0 as
7778), so a save past it would answer 200 and then run as another value. A number
whose loader runs `0` or less as the default but keeps a small value above it
(`work_ledger.remote_dispatch_memory_gb`, `work_ledger.remote_dispatch_disk_gb`,
`work_ledger.remote_dispatch_retire_minutes`, `instances.recover_backoff_max_secs`)
declares `exclusive_min=0` instead, since a declared side is inclusive
(`_declared_exclusive_mins`): its rule and `allSettings` record carry
`exclusive_min` in place of `min`, and a save at or
below it, or above the rule's `max`, is refused as `must be more than 0.0 and at
most ...`. An integer whose off switch lies below its range declares it as
`off_value` beside `min` and `max` (`_declared_off_values`;
`resource_limits.slice_reclaim_trigger_pct`: `0`, then `50..99`): its rule and
`allSettings` record carry it, a save of it is kept and its loader keeps it, and
any other value outside the range is refused as `must be between 50 and 99, or 0`.
Another number the loader clamps to a narrower range than `10**12`
(`session.kas_delete_delay_secs`, for one) still takes the wide bounds; a
save outside the loader's range reads back clamped.
`_SENTINEL_FLOORS` lowers the floor for an integer whose loader takes a negative
value as a mode although its default is not negative (`-1` for
`session.archive_retention_days` and `resource_limits.xdist_auto_cap`), so that
value can be saved.
`_editable_config_spec` asks `_EDITABLE_CONFIG` first and `generic_spec` last, and
`generic_spec` never adds to `_EDITABLE_CONFIG`, so `change_cards_settings.resolve_setting`
cannot offer a generic key to a change card.

`PATCH /api/config/kirocrew` treats a generic rule (`"generic": True`) in two extra
ways. `generic_value_error` checks the value with `kiro_crew config set`'s own
`cli_config._declared_type_error` (no `"3"` or `true` for an integer), plus the
reader's own validator for a free-text key in `_TEXT_CHECKS` (`timezone` must pass
`cron_service.schedule.is_valid_timezone`, or be `""`).
`{"path", "unset": true}` removes the stored leaf, so the field reads its default
again, including a later release's default (the agent's memory line for it says
`reset config <path> to its default`, from `change_card_catalog.describe_manual_change`); it is refused for a curated key, whose
guards a removal could step around, unless its entry sets `resettable` (only
`memory.pinned_memory`; its Advanced row is a link to the Settings -> Memory switch and has no Reset of its own), and together with `if_unset`. Owner gate, SEL
audit, overlay refusal, write lock and hot-apply are the route's own and apply
unchanged.

`test_config_all_settings.py` holds three drift guards: an editable key whose path
contains a security-sounding word fails until it is added to `READONLY_PATHS` or to
the test's reviewed list; an editable key whose help says a plain config write
must not set it fails outright; and an editable top-level key that
`KiroCrewConfig.to_dict` does not save at the top level (an alias of another
section's key) fails too.

### Owner settings over the Crew API

`GET` and `PATCH /v1/crew/owner/settings` (`dashboard/crew_api_owner_settings.py`) let the
machine owner read and change the keys in `SETTINGS`, and no others, on a gateway with no
dashboard. The list is closed: another key is `400 setting_not_available` and its value is
never returned. Do not add a key that concerns sign-in, credentials, listeners, sandboxing,
approval, deny rules, policy, MCP servers or commands, or one that lets an agent do more
without asking.

The read:

- **What `value` says.** It is the value `KiroCrewConfig.load()` gives, so a value the
  loader does not take as written differs from `saved`. A harness this machine's policy
  denies is one: `value` is the harness new sessions use, installed or not. A policy that denies every
  harness leaves KAS selectable as a placeholder that starts no session
  (`policy_denied_placeholder`), and `value` is then null. The policy narrows the harnesses
  at start and rules on no other listed setting.
- **One read, no write.** `value`, `saved`, `source` and `version` all come from one read of
  each file, parsed as the loader parses it, so they cannot disagree. The route calls neither
  `KiroCrewConfig.load()`, which saves an old-format file in the new format, nor
  `read_config_document()`, which gives no stored value and can take over an endorsed copy or
  file a security event. It gives the sections it lists to the loader's own merge, validation
  and `build_config`, and `test_the_value_is_the_one_the_loader_gives` compares the answer
  with `KiroCrewConfig.load()`.
- **Which version of the files.** The one the loader parses: where the sandbox seals the
  files it is the endorsed copy, so a hand edit that waits for the owner's review is in no value
  field (`writable` turns false). A save endorses before it publishes, so while one is on its way the answer may show a
  value that is not saved yet, or one that then fails; read again for the settled one. After a
  save killed in between, the loader and this route both use the copy until the gateway starts
  again. A `config.json` that is no settings file is `500 config_unreadable`; such a
  `config.local.json` is left out, as the loader does. The read takes no lock and never waits.
- **A deeply nested value.** A stored value past the document nesting bound
  (`user_json.MAX_DOCUMENT_NESTING`) is answered as the text
  `(a value nested too deeply to show)`. It fails no other setting.
- **Teammates.** The `gateway_settings.access` owner rule refuses them on every method.
- **What a restart changes.** `cron.max_workers` is read at start
  (`executors.cron_pool_size`). While the files give another number, the read answers
  `restart_pending: true`. A test holds it to be the one listed key with `requires_restart`.
  `agent.max_subagents` is not one: its cap moves at once, and only the MCP gateway's spawn
  ceiling follows at a restart.
- **A replaced section.** A section of `config.local.json` that is not an object replaces the
  whole one of `config.json`, so each setting in it answers `source: local_override`.
- **What can be changed.** `writable` is false when a change is refused whatever its value:
  `config.local.json` decides the setting, this build fixes it (`edition_locks`), its
  section in `config.json` is not an object, an edit of the file waits for review, the file
  holds a value too deep to encode, or it is the harness and no choice passes the sandbox check. `choices` is `_allowed_backends`, the harnesses this
  machine's policy allows.

The change:

- **One check.** `core_config_patch._check_config_value` judges one value for this route and
  for `PATCH /api/config/kirocrew`. `agent.log_level` and `agent.max_subagents` keep the
  rules of their own dashboard controls, the second through `_persisted_subagent_cap` and
  `_max_subagents_problem`, here over both files merged.
- **Policy.** A harness this build has and `_allowed_backends` does not list is `403
  locked_by_policy`. A name that is no harness of this build, the retired `kiro` included,
  is `400 invalid_request`. When the policy denies every harness, any value is the 403,
  since none could be taken.
- **Sandbox.** `_acp_backend_sandbox_refusal` judges the harness the value makes sessions
  run on, so `""` (no choice) is judged as the one the policy leaves, here and on the
  dashboard.
- **One write.** All keys are saved by one `update_config_locked` call through
  `run_config_write`, which holds `_get_config_lock()`, or none is. The document that write
  starts from and one read of `config.local.json`, both inside the lock, give the `version`
  compared with the caller's, the settings the overlay decides, the sub-agent cap and the
  value before. A stale version is `409 settings_changed`; a setting the overlay decides is
  `409 config_overlay_owned`.
- **After the write.** `_hot_apply_after_write()` runs only once the file is on disk. A
  change that names `agent.log_level` also sets the logger, since `-v` can have started it
  at another level than the one stored. Nothing restarts the gateway.
- **Audit.** Every outcome files a SEL row with the caller and the `version` sent. Each
  changed key files two, with the value before and after: `requested`, a critical write made
  inside the lock before the save, and `ok` after it. A `requested` row that cannot be
  written is `503 audit_unavailable` and nothing is saved. A log level that is stored
  already and only moves the running logger files the same two rows, with the level the
  logger ran at as the value before. The keys sent that change nothing file one `ok` row
  together, `changed: false`. A change that is not made files one row, `denied` for a 4xx
  and `error` for a 5xx, with the code, the listed settings the request named (`fields`),
  the number of other keys (`unlisted`) and what refused it (`field`), and no value. A `403
  owner_only` is the owner gate's own row and names no setting, since the body is not read.
  A new outcome adds its row to `OUTCOMES` in `test_crew_api_owner_settings_change.py`.
- **A cancelled request.** Before the body is read, nothing is saved and there is no row.
  After it, `run_to_completion` carries the change to its end. The save, the move of the
  logger and every row of a change that reached the lock are one thread's work (`_commit`),
  which no cancellation stops, and `run_config_write` holds the lock until it is done.
- **A killed process.** `config.json` is the old file or the new one, never half of one, and
  the next start takes back a file whose save stopped before its rename
  (`adopt_interrupted_save`). A kill between the save and its `ok` row leaves a `requested`
  row with no outcome: a read of the settings tells whether the change is on disk.

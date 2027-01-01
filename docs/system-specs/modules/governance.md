# Governance Model (two-level Policy ∩ Profile)

The `kiro_crew.platform.governance` (with its `governance_parts` owners) +
`kiro_crew.platform.governance_profiles` modules implement Kiro Crew's **two-level
security governance model**. Governance
is resolved by a single rule — *the tightest boundary wins*:

- **Level 1 — POLICY** (`GovernanceCeiling`): the enterprise security ceiling,
  loaded once at boot from a trust-root path the agent process does not own.
  Once present, the running app **and its agent cannot weaken it**.
- **Level 2 — PROFILE** (`Profile`): a per-surface / per-app / per-task scope
  that may only *narrow* what policy permits.

The effective permission for any item is `policy ∩ profile`. This spec is the
implementation companion to the design doc (Pippin `kirocrew/MVTDhLpm2SSW`).

> Scope: this governs **Kiro Crew's own** security boundaries — what the host
> performs on behalf of the agent across every surface (CLI, dashboard, Slack,
> cron, heartbeat, sub-agents, apps). The underlying kiro-cli agent config
> (`~/.kiro/agents/*.json`) is **out of scope**: Kiro Crew enforces its own
> ceiling at its own gate even when the kiro side grants more. The one place a
> kiro-cli spec field is READ at a Crew gate is the spawn gate's honouring of
> the parent agent's `toolsSettings.subagent.availableAgents` — an
> intersection with `capabilities.spawn.scopes.agents` that only ever narrows
> (see [subagent](subagent.md) § Parent agent spec allowlist); it is not a
> governance scope and never widens what this model denies.

Subagent admission checks explicit target names. When execution resolves an
omitted name from the original conversation or parent session, the runner also
checks that effective name against the parent's `capabilities.spawn` agent scope
before provider allocation, using the same evaluator and app identity.

When the parent is itself a sub-agent run, both checks name the agents that
`_spawning_agents` returns for it. A profile bound to such a name
(`{"type": "task", "id": "<agent>"}`) decides `capabilities.spawn` ahead of the
`subagent` surface profile. Each spawning run adds names this way:

1. A run started with an explicit agent is judged by that agent's profile.
2. A follow-up with no agent override is judged by the explicit agent of the run
   it continues, while the manager still holds that run.
3. A run with no explicit agent in its lineage is judged by the surface profile
   alone, as its own tool gate is. A template that the run only inherits adds
   no profile.

The run's own tool gate still receives its explicit `agent`. An agent with no
profile leaves the surface profile deciding. When live runs share the same key,
every name must be permitted. The policy ceiling binds in every case.

When the parent is a cron turn (a `cron:` key), its tool gate judges each call
under the job's agent: the capture's `gate_agent`, or a sequence step's alias.
While a scheduled turn streams, it notes that agent for its key
(`cron_turn_agents`), and `_spawning_agents` returns it. So the profile bound
to that agent decides the turn's `capabilities.spawn` ahead of the `cron`
surface profile, as it decides the turn's other calls, and it may allow or
refuse. The note is read by key alone, so every spawn under that key while the
turn streams is judged this way. The note ends with the turn. A child that
registers while a note is held records that agent (`SubagentInfo.parent_agent`),
and the turn that hands the child's report back to the job's session is judged
as it and notes it while it streams, as a scheduled turn does, so the profile
bound to that agent stands in for the `cron` surface profile for that turn too,
and may allow or refuse. When the job shows in chat, that report turn runs as a
queued turn of the job's dashboard tab: the queued completion carries the agent
its child recorded, and the turn drained from it alone (or a verbatim retry of
it) notes that agent while it streams, so its spawns are judged the same way. A
card a person edits loses that agent, a turn whose prompt carries another
sender's words (a cold start's history replay, a stopped turn's request, queued
notes) notes none, and the note
ends once other words reach the running turn (a steer, an answer to its question
or prompt). A spawn under a
`cron:` key with no noted turn streaming, such as one from a person's turn on
the job's tab, is judged by the `cron` surface profile alone. A re-check that
runs after the turn has ended (the
one the gate makes when a child that waited in the queue drains, and the one at
the start of a child that inherits its agent) reads the note of whatever turn
then streams on the key (another scheduled turn, or another child's report
turn), usually none, so it is usually judged by the `cron` surface profile
alone. A child that drains after its turn ended records the note held on the
key when it is registered at its drain, usually none, so its report turn is
usually judged by the `cron` surface profile alone too.

## The four archetypes (one composition algebra each)

Every governed control is exactly one of four shapes. The evaluator dispatches
on archetype, never on a scope *name* — this is what keeps the model decoupled
and extensible (adding a scope is data, not engine code).

| Archetype | Shape | Composition (policy ∘ profile) |
|---|---|---|
| `ScopedRuleset` | `{mode, allow[], deny[]}` | Rule 1 within a level (allow beats deny); Rule 2 across (allow = ∩, deny = ∪) |
| `OrdinalControl` | a single enum value | strictest-of, on an **enforcer-owned** scale |
| `CapabilityGate` | `{enabled, scopes{…ruleset}}` | `enabled` = AND; each scope is a ScopedRuleset |
| `ScopedMap` | `{members: ruleset, posture{…}}` | members = ScopedRuleset; `posture` is policy-only |

**Enforcer-owned registries** (never sourced from a governed file, so no profile
can reorder strictness or redefine matching):

- `_ORDINAL_SCALES`: `approval = yolo < auto < interactive`;
  `sandbox = off < standard < cc < strict` (verified against `sandbox_tiers.py`);
  `command_chains = whole < each`.
- `_MATCHERS` — exactly **eight**: `identifier` (case-insensitive), `command`
  (case-sensitive `fnmatchcase`), `path`, `host`, `mcp` (a `@server` grant covers
  `@server/tool`), `origin` (a `scheme://host[:port]` origin in browser form, used by
  `dashboard_origins`), `ip` (an IP literal compared in canonical form, used by
  `bind_address`) and `mcp_server` (what an MCP server is: its address, package or
  command, used by `mcp_servers`; [below](#which-mcp-servers-may-run--mcp_servers)).
  There is no bundle-id or computer-use-action matcher: naming an
  unregistered matcher in a `ScopedRuleset` raises `PlatformCompositionError: unknown matcher`,
  which under `boot.fail_closed` aborts governance boot — so this list is
  load-bearing, not descriptive. Extend it only through
  `register_matcher`/`register_scope`, which validate the name.
  The `path` matcher normalizes **only the queried item** (`_norm_item`: expand
  `~`/`$VAR` → `os.path.abspath`, which anchors a relative path to the host CWD
  and collapses `.`/`..`) and matches it against the operator's pattern **expanded
  but otherwise verbatim**. This does two jobs and avoids one trap:
  (1) a `..` traversal cannot satisfy an allow-prefix (`/home/u/ws/../.bashrc`
  collapses to `/home/u/.bashrc` and no longer matches `/home/u/ws/**`, which an
  un-normalized `*` would wrongly span); (2) an agent-supplied **relative** item
  is absolutized so it can still match an absolute *deny* glob (`../../etc/passwd`
  cannot dodge `/etc/**` by failing to match). The pattern is **never** run
  through `normpath` — `normpath` treats `*`/`**` as ordinary segments and would
  collapse an adjacent `..` against them (`/a/**/../b` → `/a/b`, silently dropping
  the `**`), widening an allow or shrinking a deny. Normalization is purely
  lexical (no filesystem `resolve()`), so it is mode-safe and adds no I/O; the
  `abspath` anchor cannot reconstruct an ACP backend's actual CWD, so the
  resolved `is_sensitive_path` keystone remains the separate, always-on,
  authoritative block for the trust-root / credential dirs. `_norm_item` also
  collapses a leading `//` to `/` (POSIX leaves a two-slash prefix
  implementation-defined and `normpath` preserves it, so `//etc/passwd` would
  otherwise dodge a `/etc/**` deny while the OS opens `/etc/passwd`).
  On a **Windows** gateway the item comes out of `abspath` with `\` and a drive,
  while a pattern is written with `/` (`~/.ssh/**` even expands to
  `C:\Users\u/.ssh/**`), and a directory usually opens a name whatever its case.
  So there a separator the pattern writes outside a bracket expression also
  meets the other separator (`_match_local_path`, `_windows_glob`), and in a
  **deny** pattern only, an ASCII letter also meets its other case
  (`_match_denied_path`, served to `ScopedRuleset.permits` through
  `_DENY_MATCHERS`). An allow compares case as written: a directory can be case
  sensitive (`fsutil file setCaseSensitiveInfo`, no elevation needed), and there
  `private` and `Private` are two directories, so an allow that folded case
  would admit the one the operator did not name, while a deny that folds case
  refuses at most an extra directory. Nothing else changes: the item is matched as written, and a
  bracket expression, `?` and `*` read it as on POSIX. Rewriting the pattern
  would change what a bracket expression covers (lower-casing turns `[A-z]`,
  which covers `_`, into `[a-z]`; `/` for `\` turns `[\-z]` into `[/-z]`, which
  covers the digits). The case fold is ASCII-only because Unicode simple case
  folding pairs letters NTFS keeps apart (`I`/`İ`, `k`/Kelvin `K`, `s`/`ſ`), so a
  full fold would refuse a name no spelling of the deny opens; a non-ASCII
  letter in another case matches only as written. The pattern is never
  `normpath`'d. Each Windows reading is an OR beside the as-written comparison,
  so no deny loses a path that comparison covers, and a negated class (`[!a-z]`)
  stays as case sensitive as the as-written match. Compared as written only, a `~/.ssh/**` deny matched no path
  at all there. A pattern rooted without a drive (`/data/**`) meets no local
  drive path, which `abspath` always gives a drive, while a remote-workspace
  target still meets it (below): on Windows such a rule binds guest files only.
  A pattern whose first segment is a wildcard (`/**`, `/*`) can also meet a
  local UNC path (`\\host\share\...`), since either separator matches.
  `ScopedRuleset.from_dict` logs one WARNING for each such entry when the
  policy loads ("Filesystem + egress at the host gate" below). A Windows
  gateway may also run with no `HOME`, since Windows keeps the home in
  `USERPROFILE`: a **deny** pattern that starts with `$HOME` or `${HOME}` then
  reads `USERPROFILE`, the twin `env.windows_twin_fills` names
  (`_match_denied_path`). Only that leading name is respelled, never the
  environment, the item or the rest of the pattern (a later `$HOME` or a `$$`
  escape reads as written), and a set `HOME`, even an empty one, still wins. An
  allow pattern keeps the literal, which meets no local path, so it refuses.
  POSIX is unchanged.

  **Path matcher — non-canonical entries.** A normalized item has no trailing
  or repeated separator and no `.` or `..` segment, so an entry spelled with
  one (`~/secret/`, `~/secret//**`, `~/./secret/**`, `~/x/../secret/**`,
  `~/secret/**/`) meets nothing as written. A **deny** is also matched as its
  canonical reading (`_deny_readings`, from `_match_path` when the caller is
  `_match_denied_path`): empty and `.` segments are dropped, each `..` is
  applied to a literal segment before it, and a trailing separator reads as
  the folder and everything under it (`~/secret/` is `~/secret` and
  `~/secret/**`). A `..` after a glob, `~` or `$` segment is kept, since
  collapsing it would drop the glob (`/a/**/../b`), so such an entry stays dead.
  A `..` at the root stays there; on Windows a drive (`C:\`) and a share
  (`\\srv\share`) are roots, so `C:\` and `\\srv\share\` are canonical, and
  a device prefix (`\\.\`) gains no reading. A relative entry gains no reading,
  since an item is always absolute, unless it starts with a glob (`**/x//**`),
  which can still meet one. A reading that leaves only a root is that root and
  nothing under it. A `[` with no closing `]` and a `~` inside a name
  (`PROGRA~1`) are literals. The loader reads a deny's leading `$HOME` as the
  matcher does (`_deny_pattern`), and skips a POSIX `~user` entry, whose
  expansion is an account lookup. A bracket expression is kept whole, never cut at a
  separator inside it, and a remote-workspace target is read with POSIX
  separators on every gateway.
  Each reading only adds matches, so a deny refuses more, never less. An
  **allow** keeps its pattern as written, which refuses, since a reading would
  admit more. `ScopedRuleset.from_dict` logs one WARNING for each such entry in
  either mode (`_path_entry_shape`), naming the shape and whether the entry is
  read in its canonical form or meets nothing. On Windows either separator
  counts and a leading pair is a share root, not a repeated separator.

  **Path matcher — lexical-only contract.** The `path` matcher does **not**
  resolve symlinks (no `realpath`): a symlink lexically inside an allow-prefix
  (`<allow>/link -> <secret>/key`) passes the matcher even though the OS write
  lands outside the allow-list. This is intentional — resolving would add I/O to
  every gate call and refuse writes through operator-placed symlinks. Treat
  allow-mode prefixes as a **lexical scoping aid, not a hardened sandbox against
  symlinks**; the resolved `is_sensitive_path` keystone is the authoritative
  guard for trust-root / credential dirs, and operators must not rely on an
  allow-mode prefix to confine writes in a directory containing untrusted
  symlinks.

  **Path matcher — Windows namespace aliases.** On Windows `_norm_item` first
  folds a namespace or default-stream alias of a local path to its plain
  spelling with `_fold_windows_namespace` (the keystone's `_fold_windows_alias`
  less its loopback step): `\\?\C:\x`, `\\.\C:\x`, `//?/C:/x`, `\??\C:\x` and
  `C:\x::$DATA` all open `C:\x`, so none of them dodges a deny naming `C:\x`.
  An admin share on this machine, named through a loopback host or through
  one of this machine's own names or addresses, in each notation Windows opens
  (`\\localhost\C$\x`, `\\[::1]\C$\x`, `\\;LanmanRedirector\localhost\C$\x`,
  `\\MYHOST\C$\x`), opens `C:\x` too, and a deny meets it as that path:
  `_match_path` folds it before and again after anchoring the item
  (before, because Win32 `abspath` re-roots `\??\UNC\...` under the CWD's
  drive; after, so a relative item under a loopback-share CWD counts). This
  machine's `ADMIN$` share, named the same ways (`\\localhost\ADMIN$\x`), opens
  `%SystemRoot%\x` and is folded to that path while `%SystemRoot%` reads as a
  folder on a drive, so a deny naming `C:\Windows\x` meets it. The
  pattern is matched as written. The anchored item is also
  matched as written, which is the comparison made without the loopback fold, so
  a rule naming the share (`\\localhost\C$\x\**`, `\\*\C$\x\**`,
  `\\localhost\[CD]$\x\**`, `\\?\UNC\localhost\C$\x\**`) meets everything it
  met before: the fold only adds matches. An allow list (`_path_allowed`) does
  not take the loopback fold: each spelling meets an entry as written, as
  before, so `C:\x\**` does not admit `\\localhost\C$\x\y` and a loopback-share
  item is admitted only by an entry naming that share. In a verbatim form
  (`\\?\UNC\`, `\??\UNC\`) a `..` that only removes a name inside the share is
  applied before the fold, and one that climbs past the share root leaves the
  item unfolded: Win32 hands a verbatim path to the redirector as written, so
  such a path does not name a file below `C:\`, where `C:\..` stays on the
  drive. Any other device form (`\\.\UNC\`, `//?/UNC/`) is first normalized
  below its four-character prefix, as Win32 does: `.` and empty names and a
  name's single trailing dot are dropped and each `..` is applied, so
  `\\.\UNC\localhost\C$\..\C$\x` folds as the `C:\x` it opens and
  `\\.\UNC\localhost\C$\..\..\otherhost\C$\x` stays as written. The anchored item
  is folded too, and the share prefix is matched with either separator, so a deny
  can also refuse a device spelling that Win32 opens as no file (such as
  `\\.\UNC\..\localhost\C$\x` or `\\?\UNC/localhost/C$/x`).
  Other UNC, volume GUID and named-stream spellings
  stay as written, as they do in the keystone; off Windows nothing is folded.

  **Path matcher — Windows `%VAR%` readings.** kiro-cli expands `~`, `$VAR`
  and `${VAR}` only, so it writes a `%VAR%` segment as literal text, while this
  host's `ntpath.expandvars` expands it. On Windows `_item_spellings` therefore
  gives two normalized items for such a path: the host's reading and the tool's
  (`paths_resolver._expanded_spellings`). A deny refuses when it meets either.
  An allow list (`_path_allowed`, used by `ScopedRuleset.permits` and by
  enterprise-policy translation's `_admits`) admits only when every reading is
  met by some entry, so separate entries may cover separate readings. The
  sensitive-path keystone's `_candidate_forms` takes both readings' candidates.
  Off Windows the two readings are the same string and nothing changes.

  **Path matcher — remote-workspace targets.** A remote workspace's file tools
  act on a Linux guest, so their targets are matched as the guest's POSIX paths
  on every gateway OS, a Windows one included. The flavour is chosen per call,
  never globally: `build_permission_event` tags the call's arguments with the
  `GuestPathParams` type (`platform/guest_paths.py`) only on a runtime whose own
  remote-workspace binding (`set_remote_workspace`) attached the workspace
  server, for a trusted identity; any tagged object arriving another way is
  stripped back to a plain dict, and a type cannot be forged from JSON. Each
  target becomes a `GuestPath` that `_match_path` normalizes with `guest_norm`:
  a relative path is anchored at the guest workdir (never this gateway's CWD),
  `..` and a leading `//` collapse, and nothing is expanded with this gateway's
  `~` or environment (the guest tool server expands neither). A target carrying
  a `$`, a `~` segment or a backslash is judged as the literal path the guest
  opens and also emits a never-permittable item, so an allow-mode confinement
  refuses it. Patterns are expanded as before, with this gateway's `~` and
  environment, so a `~/.ssh/**` or `$HOME/...` rule names the gateway's home
  and does not bind the guest's: write a rule for guest files with the guest's
  absolute path (the guest home spelled out, not `~`). A call on a remote session the
  builder cannot place for certain (an untrusted identity, or a `workspace` tool
  it does not know) is tagged `also_local` and must pass every rule under both
  the guest's and the gateway's reading. A remote diff-block path is anchored by
  `posixpath.isabs` (`edit_target_candidates`). A local call keeps the gateway's
  own `os.path` reading unchanged.

`SCOPE_CATALOG` is the single place a scope name binds to its archetype +
matcher. `register_scope` / `register_matcher` are append-only extension seams;
the test suite proves a synthetic scope resolves end-to-end with **zero**
evaluator edits.

## LTS built-in baseline (unnamed scopes)

In an `oss` build a scope the policy does not name is ungoverned and permitted (`_PERMIT_NOT_GOVERNED`). In an LTS build (`edition.is_lts()`) it is answered by the built-in baseline policy instead: each scope's minimal set, or off when it has none ([RFC D3](../../request-for-change/rfc-crew-lts-edition.md), appendix "Minimal set"). The table is data in `platform/governance_parts/baseline.py` (`BASELINE_CONTROLS`), parsed by the same per-control parser a remote policy uses, so it obeys the catalog's `always_permitted` floor.

- **Where it applies.** `evaluator._policy_level` fills the POLICY level only, in `resolve`. `_query_level` still permits a `None` control, because it also answers the profile level: a profile that does not name a scope must not impose the baseline again beneath a remote widening. For the same reason no baseline is added when a `Profile` sits in the ceiling slot (`governance_profiles` asks `may_skip_gate` about one profile alone) or when `gate_decision`'s alias-group pass asks the profile layer alone (`resolve(..., baseline=False)`). `policy_level_control` exposes the same lookup to readers that inspect a ceiling directly: `may_skip_gate` and `_ceiling_mentions_mcp_server` use it, so an auto-approve grant cannot skip the gate for an unnamed scope, the policy viewer (`GET /api/governance/policy`) reports the baseline instead of "ungoverned", and the member-dashboard script grant (`member_dashboard._egress_decision`) reads an unnamed `network.egress` as the baseline's off. A `folders.*` query finds the policy's `filesystem.*` rule before the baseline answers, because the parser stores it under the canonical scope.
- **Who may widen.** The remote policy, by naming the scope. A profile only narrows.
- **Not gated.** `BASELINE_UNGATED` lists, each with its reason, the scopes that keep Crew's own default: the three ordinals (`approval_mode`, `sandbox.min_level`, `command_chains`) and the open controls of RFC D3 as amended on 2026-11-02 (`mcp`, `filesystem.read`, `filesystem.write`, `commands`, `tools`, `capabilities.spawn`, `capabilities.cron`, `apps`; appendix "Crew default") and as amended on 2026-11-05 (`capabilities.memory_writes`, `capabilities.theme_persona`, `capabilities.milestones`, `capabilities.decisions_local`), plus `unattended_web_tools`, `external_access.registry_hosts` and `mcp_servers`. Open means permitted, not switched on: a feature's preview flag or user setting, where it has one, keeps its `oss` default, and `capabilities.decisions_local` only narrows `capabilities.decisions`, which the baseline turns on with its `providers` list limited to the non-Jev models (`plumb-4b`, `strands-decider-2b`, `laya`, `sagemaker`, `clef`). `capabilities.app_dev_mode` and `app_versions` stay in `BASELINE_CONTROLS`. `edition_locks.policy_permits` (the process-wide switch milestones read) lets an open scope's `default`-layer permit stand; every other scope it answers still needs a policy-layer permit (`follows_policy`). With the policy silent, an open control answers as in `oss`, ungoverned; a remote policy that names one still decides, and a local tier composed under a silent central policy still narrows it. A scope in neither table (one registered at run time) is denied.
- **Minimal sets that differ from the appendix wording.** `approval_modes` is `normal`, `trust`, `trust_reads` (only `yolo` is off; the catalog floor is `normal` alone, so a remote `permission_mode` rule may narrow it). `updates.source` is not a catalog scope and has no baseline.
- **A proven non-shell call is judged in its own scopes.** `classify_tool_title` reads an unprefixed name as a command body and a tool name both, and kiro-cli titles an MCP call `Running: @server/tool`, so with `commands` off (a remote policy that turns it off) the title alone would refuse every built-in and every MCP call. In an LTS build `GateFacts.governance_own_scopes` proves, from the trusted identity of a call the client did not classify as shell, that the call is MCP-served (`("mcp",)`) or a host built-in whose `BUILTIN_TOOL_SCOPES` row has no `commands` (`("tools", *row)`; a KAS id through its admitting kiro-cli alias only, so `delete_file`, `run_command` and `code` stay unproven). `gate_decision(own_scopes=...)` then keeps every `commands` pair, the title's `tools` pair, an MCP identity's `tools` pair, and a built-in's argument pair outside its row as deny-only: an explicit deny there (a local `curl *` deny) still refuses, an allow-mode miss does not. Each scope in a built-in's row that its arguments name no target in is asked about `_NO_TARGET_ITEM` (in `filesystem.write`, `_NO_WRITE_TARGET_ITEM`: the same item, whose refusal says to make the change as a file edit that names the file's full path), so an allow-mode `filesystem.read` the remote policy names refuses a pathless `grep` or `glob` (it searches a directory the gate cannot see), and an allow-mode `filesystem.write` refuses a write that does not arrive as an edit. A relative path is anchored at the gateway's working directory, as for every `filesystem.*` rule. `oss` never sets `own_scopes`.
- **A shell call is judged on its recovered command.** A harness may title its shell call without the command (KAS titles it `Run Command`), so a `commands` rule read off the title alone would never meet the command, and a policy deny such as `*backdoor*` would let `echo backdoor` through to the `read-only` row's auto-approve. The `governance` row therefore passes the recovered command (`ToolCall.command`, the same command every shell row judges) as `gate_decision(shell_command=...)`, and the call's `commands` items are that whole command plus each command of its chain (`allowed_commands.chain_commands`). A deny on any of them refuses the call before any grant or classify row runs, so a deny glob still meets the whole string. An allow-mode `commands` set admits the call only when it lists every item (the title `Run Command` is on no list, so the title alone would refuse every KAS shell call); the parts matter because `*` in a glob also matches `&&`, `;` and `|`, so `git *` alone would admit `git status && python3 -c x`. A command `chain_commands` cannot split (a quote inside a chain, a redirect, a substitution, a newline, too long) is also asked about a never-permittable marker, an item of its own type (`matching._UnmatchableCommand`) that the command matcher refuses for every pattern (even `*`); a real command is always matched on its text, whatever characters it holds, so an allow-mode set refuses it while a deny-mode or ungoverned scope permits it. Every never-permittable marker (`matching._Marker`) carries a plain refusal that `ScopedRuleset.permits` gives in place of the marker's text when an allow list refuses it, so the reason says why the call could not be checked and what to try, while the denial's audited subject (`Decision.item`) still names the marker; a deny pattern that meets a marker is still reported by name. Every other `commands` pair of the call, the title and a tool name read as a command body, may refuse it only by an explicit deny, as an off-scope pair of a proven non-shell call does. A shell call with no recovered command never reaches this row (`unverifiable-shell` refuses it). This strict reading applies only when the title's own `commands` item is not the recovered command, and only to what the earlier reading refused. The call is first judged as before (the title and `Running: <command>` both judged in full); whatever that admits, such as every command under `allow: ["*"]`, stays admitted, so nothing it permitted is newly refused. Only a call it refused, which under allow mode means a title on no list, is judged on its command, its parts and the marker, since anything admitted there is new permission. A title that carries the command (kiro-cli's `Running: <command>`) is judged on that title exactly as before.
- **`command_chains: "each"` checks each command of every shell chain.** `command_chains` is an ordinal on the scale `whole` < `each` (`"command_chains": "each"` or `{"value": "each"}` in a policy or a profile); `whole`, or leaving the key out, is the reading above. Strictest-of composes it, so either level turns `each` on and neither turns the other's off; a profile `whole` under a policy `each` aborts boot, as a looser `sandbox.min_level` does, and a build without the row refuses a document naming it. Under `each`, once `gate_decision` permits a shell call with a recovered command, whatever its title carries, `hook_runtime/governance_gate._governance_denial` asks `evaluator.command_chain_refusal` on the same ceiling and profile: the whole command and each command of its chain (`chain_commands`), or the never-permittable marker when it does not split, are each asked `commands`, and the first refusal refuses the call with the usual `Blocked by governance policy: ...` reason naming that item (for the marker, its plain refusal, as above). A cron `command` body gets the same check (below). It runs only after the existing decision permits, so it admits nothing `whole` refuses. In deny mode it lets a deny glob meet each command of a chain that splits (`rm *` refuses `git status && rm -rf x`); a command that does not split is still matched whole there, because the marker matches no deny pattern. In allow mode it refuses every command `chain_commands` will not split: a quote, a backslash or a non-ASCII character in a chain, a redirect, a substitution, any `$` (so `$HOME` too), a lone `&`, unquoted `(){}`, a newline, more than 16 commands or over 4096 characters.
- **Inner lists the remote leaves out.** `BASELINE_INNER_LISTS` names inner lists that keep their baseline even when the remote policy names their capability: today `capabilities.publish` `regions`, `audience` and `accounts`, all off, and `capabilities.decisions` `providers`, the non-Jev models. `parsing.with_inner_baseline` fills them into a remote-named gate, in `evaluator._policy_level` and in `tiers._with_lts_baseline` for a central authority, so a local tier cannot supply a list the remote left out.
- **Local policy tiers.** `compose_tier_ladder` first fills the authority tier's unnamed scopes from the baseline (`tiers._with_lts_baseline`), so the tighten-only `_intersect_ceilings` composes a local tier (`env`, `home`, `bundled`) WITH the baseline: a local tier can narrow it and never supply a scope's whole answer. With no central document the authority is itself local, so it is intersected with the baseline scope by scope rather than filled; only a central authority's named scopes replace the baseline. The installed ceiling therefore names every gated scope in an LTS build, and `kirocrew policy show` lists the baseline rows beside the document's own.
- **Not covered here.** The `ceiling is None and profile is None` early returns in `hook_runtime/governance_gate.py`, `mcp_gateway/app_call.py` and `governance_profiles.governance_permits` still permit before `resolve` runs; an enterprise host with no policy at all is the LTS gate's to refuse (RFC Migration plan phase 2).

## Loading + precedence

`load_security_policy()` precedence, highest first. The centrally distributed
document is the **authority**; every tier below it may only **tighten** it:

1. **the centrally distributed document** — fetched from `KIROCREW_POLICY_URL` or
   from the `distribution.source` a lower tier declares, served from the
   last-known-good cache when the endpoint is unreachable. See
   [Central distribution](#central-distribution-distribution--policy-only). An
   LTS build fetches from its build-time source only, and requires it
   ([LTS build](#lts-build-one-source-fixed-at-build-time)).
2. `KIROCREW_SECURITY_POLICY` env path — the local operator channel.
3. companion-bundled resource (the `amazon` edition packages it; the public core
   passes `None`).
4. `~/.kiro/crew/security_policy.json` — standalone operator-authored. On Linux the
   sandbox launcher creates an absent one with a fixed placeholder document
   (`home_policy_placeholder.PLACEHOLDER`), so its read-only mount has a file to land
   on ([security](security.md)). A file with exactly those bytes counts as no file for
   every reader: this loader, the CLI, the dashboard, the update checks and
   `mcp_no_openssl`. Any other content is the operator's policy. Tier 2 naming a file
   that holds the placeholder is refused as a missing file is. The document is also a
   valid policy that names no scope, so an older build that finds it starts.
5. none → `None` → editable secure-defaults (ungoverned ceiling).

**Tiers 2–4 are mutually exclusive** (first present wins among them) and
collectively form the *subordinate*; tier 1 stacks above it. The composed result
is `central ∘ subordinate` under `_intersect_ceilings`, which reuses
`_compose_controls` — the same per-scope AND the profile layer uses (allow∩, deny∪,
ordinal=stricter, gate=AND) — so "a lower tier cannot widen" is a property of the
primitive rather than a rule the loader polices. A scope the subordinate governs
and the authority does not carries through, because an ungoverned scope is
*unrestricted* and adding a restriction to it is a tightening; a scope the
authority governs and the subordinate omits keeps the authority's value, because a
subordinate cannot repeal by omission. One scope inside `controls` has no compose
archetype: the reserved sandbox boot flags (`sandbox.require_isolation`,
`sandbox.env_scrub_prefixes`) ride as a plain mapping under `sandbox._flags`, and
`_intersect_ceilings` merges that mapping per key — the authority's value where both
tiers set one, the subordinate's where the authority was silent — rather than handing
it to `_compose_controls`, which would refuse it as a type mismatch and abort boot on
an ordinary two-tier configuration. The flags are inert (nothing reads them), so
neither direction can widen the ceiling. `channels.posture` folds through
`ScopedMap.compose` leaf by leaf (`_compose_posture`): a leaf both tiers set is the
intersection of the two rulesets, a leaf or member only the subordinate sets is added
(absent posture permits, so adding one restricts), and a leaf only the authority sets
is kept. Over a profile this is a no-op, because a profile cannot carry posture.
Everything outside `controls` stays the
**authority's** — identity, signature state, tier and the `updates` *commands* — so a
subordinate document cannot relabel whose ceiling this is or supply a command the
gateway would run unsandboxed. The `updates` pins that are themselves restrictions
fold instead (`_intersect_update_pins`): `updates.source` is an allowlist,
`updates.min_version` a floor and `updates.unattended_apply` a switch whose `false`
restricts, so a subordinate that sets one the authority left empty narrows the ceiling
and keeps it; where both set one, the authority's source stands, the higher floor
wins, and either tier's `false` stands. Keeping "the authority's" there would have voided a pure
tightening — an empty source pin permits any remote, so a central document silent on
updates plus a local source pin would have composed to "install from anywhere". Two
things follow a declared-wins rule instead, because for them "the authority's" is only
meaningful when the authority actually said something:

- `fallback`: **authority-only**, not declared-wins. An authority that declared
  none means an unusable profile file denies its whole surface, and a subordinate
  supplying a fallback there would REPLACE that floor with something looser — the
  escape hatch widened by the tier that may not widen anything. A subordinate that
  wants a fallback asks the fleet to declare one. (Listed here because it is the
  one out-of-`controls` field a reader expects to be declared-wins and is not.)
- the `distribution` pins: the **highest tier that declared any** supplies them, for
  every tier that takes part in the fold. A lower tier still cannot redirect a
  fetch source its authority chose — that is the property the pins exist for — but
  when no tier above it declared any there is no choice to redirect away from, and
  the fetch source a lower tier declares is exactly the self-refresh case tier 1
  above is defined in terms of. Taking "the authority's" unconditionally instead
  meant an authority silent about distribution **discarded** the pins beneath it,
  switching the central tier off and dropping every centrally supplied restriction.
  `compose_tier_ladder` tracks the effective value as the fold proceeds and
  re-applies it on every exit, so no path that rebuilds a ceiling can drop it.
  An **unusable home file beneath a present authority is skipped, not raised**
  (`_subordinate_ceiling(beneath_authority=True)`, one warning per process) --
  unreadable, not JSON, JSON that `parse_policy` rejects, or bytes on which verifying
  or parsing raises anything at all (the catch is total at this one boundary), one
  path for every shape so JSON validity does not split the behaviour. The home
  `distribution` peek that runs before the central document is known is a lookup for
  a declared source, not a ruling on the file: a malformed block declares no source
  and the peek moves on, leaving skip-or-fatal to `_subordinate_ceiling`, which
  re-parses the home document only when the home tier is the one selected. The
  authority governs unchanged, which is the fail-closed direction, whereas raising
  -- the behaviour when the home file is the only ceiling -- would let whoever owns
  `~/.kiro/crew` refuse boot and freeze every refresh on a fleet host.
  "Declared" is read from the **presence** of the block, not from its values
  (`PolicyDistribution.explicit`, set by `from_dict`, outside `__eq__`): a central
  document that spells out `on_unavailable: fail_closed` -- the default -- has
  expressed a choice, and a value-only test read it as silence, which let a lower
  tier's `degrade` replace the fleet's outage disposition through the ordinary
  two-channel split.

The fold itself is **`compose_tier_ladder`**, the single implementation of
precedence: highest present tier is the authority, and each lower one may only tighten
it. There is deliberately no path by which a lower tier replaces the authority. A
central refresh re-runs that same function through `compose_installed_ceiling` (see
[The live swap](#the-live-swap-and-the-cache-it-invalidates)), so boot and refresh
cannot drift — there is only one implementation of precedence to drift from.

Each distinct composition pair is audited **once per process**
(`security_policy_tier_intersect`, latched on the `(authority, lower)` pair in
`_TierProcessState.tier_intersects_audited`) with the tier NAMES only — module constants this process
authored, never a path or URL from the document, the same rule the distribution
audit follows. Once, because `load_security_policy` runs per app callback and the
pairs it folds do not change between calls; a row per compose was a row per
interaction for a fact that never changed, burying the one-time env-inversion
signal. A tier that appears later (an env document set after boot) is a new pair
and is still recorded.

**Why the env tier does not outrank the central push.** An env tier that outranked it
would make the enterprise ceiling advisory: any account that can set an environment
variable could point it at a permissive file and the fleet's ceiling would never bind.

There is no time-boxed local override (a dated grant an authority document issues to a
lower tier): a channel by which a local document outranks the fleet ceiling is the
override this ladder exists to remove. Recovery from a bad central push is by
re-publishing a good document at the source. Such an override is tracked as issue
[#9106](https://github.com/kirodotdev/KiroCrew/issues/9106).

**The inversion announces itself once.** An upgraded fleet whose runbook still reads
"set `KIROCREW_SECURITY_POLICY` to roll back" would otherwise learn mid-incident that the
file only tightens. So the first time an env document composes **beneath** the
central authority, `_warn_env_beneath_central_once` logs a warning and writes one
best-effort SEL row (`security_policy_env_tightens_only`, `<authority><-env`), latched by
`_TierProcessState.env_beneath_central_warned` for the process lifetime. An env document governing alone,
or a home document beneath an authority, is not an inversion and is not announced.

The home path (step 4) is resolved through the **lazy `_policy_home_path()`
accessor**, never a module-level `config_dir()` capture — so importing
`platform.governance` (or `platform.admission`, whose `_policy_default_path()` /
`_seed_marker_path()` / `_checksum_path()` follow the same pattern) never
triggers `config_dir()` and thus never fires the one-time data-home migration as
an import side effect. The migration runs only at the single chosen point
(`ensure_data_home()` in the CLI prologue, before any `asyncio.run`), keeping the
platform layer side-effect-free load-bearing infrastructure. Tests patch these
accessors, not captured constants.

A **present-but-unreadable / invalid** policy raises `PlatformCompositionError`
(fail-closed to strictest), mirroring `admission.load_admission_policy`. Parsing
is **pure-Python and structural** (it does not depend on `jsonschema`, which is
an optional, possibly-absent dependency) so a malformed policy never silently
degrades to ungoverned. One leading UTF-8 byte-order mark (what Windows editors
and PowerShell 5.1 `Set-Content -Encoding UTF8` write) is not content: the env and
home readers parse through `user_json.loads_user_json`, so such a file loads at its
tier. Any other encoding (UTF-16, a second mark) or invalid JSON still refuses.
`admission.load_admission_policy` and `ProfileStore._reload` parse the same way, so
a marked admission policy or profile loads as authored instead of failing closed.

## Update pins (`updates`) — policy-only

Replacing the running code is the widest privileged action the host performs: a
self-update rewrites every other ceiling in this document, because the deny
catalog, the sensitive-path list and the evaluator are *code*. Two enterprise
pins ride in the policy file for it:

```json
"updates": {
  "source": "https://git.corp.example/platform/*",
  "min_version": "1.4.0"
}
```

- **`source`** — an fnmatch glob over the git remote URL new code may come from
  (a glob so one pin covers a mirror set, and so non-URL remote shapes —
  SCP-style, local path — are pinnable). Empty = unpinned. A checkout whose
  remote cannot be resolved is **denied when a pin exists**: an admin's pin must
  not be satisfied by "we could not tell". A `.` or `..` path component is
  denied too, read after percent-decoding in a `scheme://` URL as git reads it (`%2e%2e`), and as written in a plain or SCP-style path, which git does not decode. The `cli.sh` managed venv's update
  checks the same pin against the feed and download URLs, so a git-only glob
  blocks that install's updates, mandatory ones included.
- **`channel`** — the release channel the fleet follows (`stable`, `insider`
  or `nightly`; any other value fails the load). It replaces the local
  `$KIROCREW_HOME/channel` file as the channel read by
  `update_layout.release_channel`. With no pin the file decides. An
  LTS build follows `lts`, its own channel, whatever the file or the pin
  says (RFC crew-lts-edition D11, appendix row "Update channel"); `lts`
  is not a value this pin accepts, so no policy moves an oss build onto it. `POST /api/update/channel` naming another channel than the
  one required answers 409 `locked_by_policy`, and `POST /api/update/approve`
refuses an update armed on another channel (403 `approve_blocked_by_policy`);
every wheel apply checks the pin again under the update lock before downloading
(`wheel_engine.check_policy_channel`, enforced inside `apply_wheel_update` under the update lock immediately before `promote` swaps the stable link, which the dashboard approve, the scheduled auto-apply and `kirocrew update` all reach; the reads before the download are advisory). Two tiers fold to the
  authority's channel, else the subordinate's. The `cli.sh` installer still
  reads the file directly.
- **`min_version`**: the minimum version the fleet may run. A host below it
  gets a **mandatory** update, overriding the user's `overnight_update=false`
  (user config sits under the enterprise ceiling): the update button shows
  even with "Remind me about updates" off. It never refuses to *boot*: bricking a fleet on a policy typo would
  remove the surface an admin needs to fix it. An unparseable floor imposes none,
  for the same reason. Below the floor, a policy provider's scheduled check that
  does not complete logs the compliance warning with its error and publishes no
  verdict. For the mandatory verdict (`UpdatePins.meets_min_version`)
  a prerelease, nightly or post stamp, on the floor or on the running build,
  reads as its release in either spelling (`0.12.3rc2`, `0.12.3.dev5`,
  `0.12.3.post1` and `0.12.3-insider.2` all as `0.12.3`), with no channel
  consulted, because a stable build can still carry its candidate's stamp
  ([decision](../../decisions/2026-12-02-a-policy-minimum-version-reads-a-prerelease-as-its-release.md)).
  So that verdict compares releases only: a floor cannot ask for "`0.12.3rc13`
  or later" or for the final build over its candidates. Two other readers of a
  floor keep PEP 440 order, folding the stamp of the version they judge only
  on the stable channel: the release feed's own floor (`_feed_requires_update`,
  the running build) and the refusal of a downgrade below the policy floor
  (`_downgrade_target_below_min_version`, its target). Two tiers' floors of
  one release keep the subordinate's where the authority's carries a PEP 440
  stamp (`0.12.3rc13`), else the authority's (a semver stamp such as
  `0.12.3-rc.13` included), so that refusal keeps a subordinate's `0.12.3`
  over an authority's `0.12.3rc13`.
  The gateway never restarts itself for a floor (maintainer
  decision of 2026-11-10,
  [decision](../../decisions/2026-11-10-updates-never-restart-a-running-gateway.md)),
  so what "takes the update" means depends on the install
  (`slack/gateway_runtime/update_schedule.py` `_check_for_updates` and
  `_check_for_updates_via_provider`):
  - **A policy provider** (`check_command` below) only announces: its
    `apply_command` rewrites the running install in place, so a person's Update
    only arms it and the gateway runs it at its next start, before it serves
    anything (`update_boot_apply`; a gateway the desktop app hosts leaves it to
    the app).
  - **A git checkout** only announces: a reset rewrites the tree the gateway
    serves from. A person's Update arms it, the next start applies it, and only toward a build whose
    `__version__` outranks the running one AND that the checkout can take
    cleanly (behind-only, or already pulled and awaiting a restart). Below the
    floor with nothing newer, or with a diverged checkout that a reset would
    strip of local commits, the badge is refreshed and nothing resets. A
    non-primary branch never applies, floor or not.
  - **The `cli.sh` managed venv** builds the newer build the feed offers (that
    `source` permits) beside the running install and stages it ("update ready,
    restart to use it"); the new version starts at the next restart a person
    chooses. With nothing newer it writes a log line and builds nothing; About
    can still read "up to date".
  - **pip and pipx installs** only light the update badge, even when the feed
    has nothing newer.
  - **Docker and the desktop app's bundled gateway** (without a provider) do
    not apply from the backend; a container needs a newer image. In a
    container the update-found prompt opens only once the gateway has
    confirmed it can pull a newer image that reaches the floor: it cannot be
    dismissed and shows the `docker pull` command. The app's own
    updater does not act on the floor: with the app's update switch off, the
    floor only makes the update-found prompt undismissable, and with it on (the
    default) the app downloads the build itself. Either way, once a build that
    reaches the floor is downloaded, the floor also makes the "Update ready"
    dialog (`UpdateModal`) undismissable, on a shell that can set an install
    on quit and only until the person sets it with "Install when I quit".
    After that the dialog can be closed and the build installs on quit. The
    app restarts only when the person presses the restart button.
    The release feed's own floor (`min_version` in `latest-cli.json`, see
    [release.md](../../build/release.md#breaking-releases-the-forced-update-floor))
    reaches both installs the same way, with one difference in the app: while
    the build the app offers is still below the feed floor, and this policy
    floor does not bind, the update-found prompt can be dismissed.
  - No floor forces a restart, however long the update has been waiting.
- **`check_command`** / **`apply_command`** — select the command update
  provider (`platform/update_provider.py` `CommandProvider`), which then owns
  the check, the badge and the Update button, and is resolved before any
  layout's own updater or deferral. `check_command` exits 0 and prints the
  available version on stdout when an update is available, and exits non-zero
  when up to date; exit 0 with empty output is a failed check. `apply_command`
  exits 0 on success; non-zero means the apply failed and the install is intact.
  What a command says is logged redacted, then cut. A check that exits
  non-zero, or exits 0 with no version, and wrote to stderr logs the first 300
  characters of it at INFO, on every such check. An apply that succeeds logs
  the last 300 characters of its stdout at INFO, or only that its stdout
  reached the 64 KiB the gateway keeps.
  An apply that exits non-zero logs the first 500 characters of its stderr at
  ERROR.
  One run may take `_APPLY_TIMEOUT_SECS` (600 s), its exit included: a command
  still running past it, even one that redirects its own output, is stopped and
  the apply reported failed. Both commands are waited for until they exit, not
  until everything they started ends: their stdout and stderr each go to an
  unlinked temporary file, not a pipe, so a command that exits 0 and leaves a
  process running (`sleep 30 &`, an installer helper) gets its exit status as
  the verdict, and
  the process is left running with an output it can still write to.
  Applying needs both. They run unsandboxed as the gateway through a trusted
  `sh -c` with a system-only `PATH`, so name binaries absolutely. On Windows they
  never run (`_shell_exec_args` returns `None`), so a Windows host with a
  provider never updates from the gateway. A packaged desktop app with a provider is
  treated as policy-managed: `_arm_packaged_app` refuses with "updates on this
  host are managed by policy". When the provider can apply on the current platform
  (`can_apply` true, i.e. a trusted shell is available), the Electron desktop
  updater's feed lane also stands down: it emits `not-available` and does not
  contact the feed, so the provider is the one lane that finds and applies
  updates. On Windows (`_shell_exec_args` returns `None`, `can_apply` false) the
  provider runs nothing and the Electron updater continues as the working update
  path. There every provider check, check command or not, reports
  `check_status: deferred` with `unavailable_reason: commands_unsupported`
  rather than a failed check, the scheduled check logs it once per gateway run
  (below `min_version`, the compliance warning on every check), and
  `kirocrew update` prints that reason and exits 1 without falling back to the
  built-in updater.
- **`platform_commands`** — per-platform overrides of those two commands, keyed
  `{sys.platform}-{machine}` (`linux-x86_64`, `darwin-arm64`, `win32-x86_64`;
  an unrecognised machine keeps its raw lowercased name). A matching entry
  overrides each non-empty field it sets. Any command in any entry selects the
  provider on every host, so a host whose platform has no command then never
  checks or applies.
- **`unattended_apply`** — a JSON boolean; absent or `null` reads `true`. `false`
  stops the gateway preparing an update by itself on every install shape,
  whatever the user's `overnight_update` says: the check still runs, the badge still
  lights, and a person's Update applies it. `auto_update_effect` answers `notify`
  but keeps the route, so the provider path still reads `can_apply` off it, the
  status frame's `update_auto_manual_only` is true, and About shows its "use
  Update" note wherever the loop would have installed (see [cli](cli.md)). The
  desktop app's own updater does not read the key: it installs app updates as
  the app's own switch says, unless a policy provider that can apply stands it
  down (`check_command` above). A failed governance read makes this key `false`,
  unlike every other pin (see "an unresolvable pin" below). Each routine install reads
  the pin again at its last step before it changes anything, so a policy
  installed while the update waited still decides. A build below `min_version`
  still gets its mandatory notice (and, on the managed venv, its staged build),
  because the floor is the stronger pin. A
  string such as `"false"` fails the load rather than reading as on.

The bullets above name every key `updates` accepts (`UpdatePins.from_dict`). Any
other key, or a value of the wrong type, **fails closed** (`_reject_unknown_keys`); what
an unparsable file does at boot is in [Loading + precedence](#loading--precedence).
The desktop marker's camelCase names (`checkCommand`, `updateCommand`) are
**not** valid here.

**Not an archetype, by design.** Every archetype answers "is X permitted?"; a
remote URL and a version number are *values the core consumes*. So they ride
outside `controls` — no `SCOPE_CATALOG` row, no matcher, no evaluator change.
What makes them enterprise-*pinnable* is the file they live in: the trust-root
`security_policy.json` is on the `security._SENSITIVE_HOME_DIRS` keystone, so the
agent can neither read nor write its own ceiling. A `config.json` field or an env
var would only be a suggestion.

**Policy-only — rejected in a Level-2 profile** (`parse_profile` raises). A
profile is narrow-only and there is no narrower version of *pointing somewhere
else*; a per-app profile that could redirect the update source would be
privilege escalation.

`platform/update_governance.py` is the one seam the three update paths share
(`POST /api/update`, `kirocrew update`, the gateway's staged apply) so they
cannot drift. It resolves the remote git would *actually* fetch from — reading
`branch.<name>.remote` rather than assuming `origin`, via `ls-remote --get-url`
so `url.<base>.insteadOf` rewriting is applied — and returns a blocking reason or
`""`. Host git run through `git_command_env()` does not read the user's global
config or attributes files, or the system ones outside Windows (a sandboxed
agent can write them), so a `~/.gitconfig` rewrite reaches some fetches and not
others. Each path therefore judges the URL ITS OWN fetch will connect to:
`resolve_remote_url(proj, fetch_env=...)` takes the environment that fetch runs
with, and each caller passes one variable to both the pin check and the fetch,
so the two cannot drift. On Windows the env also sets `core.longpaths=true` as
command-scope config: a user who sets that key in global config would lose it
here, and a checkout path past 260 characters fails without it. That config
entry overrides a deliberate `false`. The gateway auto-update (and the route
check that decides it) passes its
`git_command_env()` result, so an agent-planted `url.<x>.insteadOf` can neither
redirect that fetch nor dress up an unapproved origin for it. `kirocrew update`
and the dashboard update pass `None`: their fetch inherits the process
environment and so applies the operator's own rewrite, and the pin judges that
rewritten URL, as before (a pin written for the `ssh` spelling of an `https`→`ssh`
rewrite still passes there). The owner's dashboard click that runs the update
check is the one fetch that resolves its URL isolated but connects under the
operator's config (cli.md, "Whose git config the check's fetch reads"), so the
operator's rewrite applies at that fetch and no pin judges it; that holds only
because `manual_check_operator_transport()` keeps that click isolated on every
governed install, the only place an update source pin can be in force. A URL the
fetch will not use is never judged. **A pin blocks; an unresolvable pin does not:** if governance cannot be read
at all the update proceeds, because refusing one would strand a host on a build
that may need a patch. `unattended_apply` is the exception and then reads `false`
(`unattended_apply_allowed`): reading it as on would install unattended on a host
whose policy may forbid it, while off stops only the unattended path, so a
person's Update and `kirocrew update` still move the host. These are a routing
constraint for a managed fleet, not a
boundary against a local operator who could edit the checkout directly.

**Roll the build before the pin.** The parser fails closed on an unknown key, so a
build predating `updates` refuses to boot on a pinned policy — which inverts the
`min_version` case, since the stale hosts a floor targets are exactly the ones
that would stop booting. Recovery is a manual `kirocrew update`. The same holds
for a key added later: a build predating `unattended_apply` refuses a policy that
sets it.

## Central distribution (`distribution`) — policy-only

`platform/policy_distribution.py` is how an enterprise IT admin owns **one**
`security_policy.json` and every machine in the fleet follows it. Each host fetches
the document from a central location, keeps the last-known-good copy on disk, and
re-fetches on an interval, so a pushed change binds **without a restart, a
redeploy, or a visit to the host**, without depending on the customer's
config-management tooling to place the file.

`GovernanceCeiling.distribution` is the parsed declaration; the module is the
engine. Like [`updates`](#update-pins-updates--policy-only) it is **not an
archetype** — every archetype answers "is X permitted?", while a URL and an
interval are values the core consumes — so it rides outside `controls` with no
`SCOPE_CATALOG` row, no matcher, and no evaluator change.

```json
"distribution": {
  "source": "https://config.corp.example/kirocrew/policy.json",
  "refresh_interval_secs": 900,
  "max_cache_age_secs": 86400,
  "on_unavailable": "fail_closed"
}
```

**Policy-only — rejected in a Level-2 profile** (`parse_profile` raises). This is a
stronger version of the `updates` argument, not the same one: redirecting where the
ceiling is *fetched from* is not a narrowing at all, it replaces the whole
enforcement document, which is the widest escalation the model has.

### Two source channels, and why the split

| Channel | Where | For |
|---|---|---|
| `KIROCREW_POLICY_URL` (+ the `KIROCREW_POLICY_*` siblings) | per-machine env | The **fleet lever** — the same role `KIROCREW_SECURITY_POLICY` plays. A config-management push sets one variable; no file to place, no package to rebuild. |
| `distribution.source` in a policy any other tier supplies | the policy document | **Self-refresh.** A fleet places one bootstrap policy once (or an edition bundles it) and that document names where its own successors come from. |

The env channel wins **per setting**, so a host can be redirected to a canary
endpoint or have its interval lengthened during an incident without editing — and
re-signing — the published document.

### LTS build: one source, fixed at build time

Decision D2 of the
[Crew LTS Edition RFC](../../request-for-change/rfc-crew-lts-edition.md).
When `kiro_crew.edition.is_lts()` is true, neither channel above applies:

- The source is `ENTERPRISE_POLICY_URL` in `policy_distribution_source.py`.
  `resolve_distribution` ignores `KIROCREW_POLICY_URL`, every other
  `KIROCREW_POLICY_*` distribution setting, and the `source` of whatever block it is
  handed. `host_pinned_source()` answers the constant, so a fetched document whose
  `distribution.source` names another address is neither followed nor refused as a
  migration.
- `load_security_policy` skips the lower-tier peek and always enters the central tier.
  `compose_tier_ladder` never lets a lower tier's `distribution` block fill a gap the
  central one left. The cadence, timeout and staleness bound therefore come from the
  fetched document alone.
- The central policy is required. `on_unavailable` is `fail_closed` whatever any
  document says, so a cold cache and a fetch that cannot complete abort boot. A
  last-known-good cache from the same source within its staleness bound is still served.
- The first load of a signed-in process fetches even when a fresh cache exists
  (`_lts_boot_fetches_first`), and serves the cache only when that fetch fails. The
  cache is in the account-writable data home and nothing authenticates it, so on LTS it
  is the outage fallback, not the boot answer (#52298). That fetch sends no cached
  validators, so an "unchanged" answer cannot install the cached bytes, and a copy
  another process writes during it is discarded rather than adopted. Later loads keep
  the fresh-cache shortcut.
- A cache-only child refuses a cache recorded against any other source.
- `KIROCREW_POLICY_HEADERS` is still read but not sent: the LTS transport
  carries the sign-in's own credential.

The constant is `kirocps://enterprise-management`, served by
`platform/enterprise_policy_fetch.py` (registered for the `kirocps` scheme; it refuses
in an oss build). One fetch is the Kiro control plane's
`GetEffectiveEnterpriseManagementResourceWithToken`, AWS JSON 1.0:

- **Address.** `control_plane_url(profile_region(arn))` from
  `auth/login/control_plane.py`, the region table the IdC login already uses. The URL's
  host part is not an address, and nothing in the environment or config names one.
- **Identity.** The one LTS sign-in (RFC D4, `kiro_crew/lts_sign_in.py`).
  `select()` returns one frozen `Selection` (source, account, problem, token), and the
  start check, the gate, this fetch and the account lock all read it. The only source
  today is Crew's own vault (`kirocrew kas login`). No vault entry is not signed in; a
  lapsed one is not signed in (`sign_in_unusable`, naming `kirocrew kas login --provider
  idc`). `resolve(with_token=True)` refreshes the vault token through `KasAuthProvider`
  with the `KIRO_API_KEY` bypass off. `Authorization:
  Bearer`, plus `TokenType: EXTERNAL_IDP` for an External IdP sign-in. The body names
  the profile ARN and the client surface `CREW`. Each raise records a cause
  (`last_failure_cause()`), and `refuse_policy_boot` picks its fix sentence from it.
- **Trust.** TLS with default verification, redirects refused (`_open`), the pinned
  host, and the reply's `manifest.hash` (SHA-256 of the body) when it carries one.
  There is no signature layer.
- **Answer.** `ENABLED` carries Trust V2 YAML, which
  `platform/enterprise_policy_translate.py` turns into a Crew document, re-read
  every 300 s. Its `MANAGED` rows: `messaging_channel` to `channels.members`,
  `permission_mode` to `approval_modes` with its floor kept, `shell` to `commands`,
  `fs_read` / `fs_write` to `filesystem.read` / `filesystem.write`, `network_egress`
  to `network.egress`, `mcp` to `mcp`, `subagent` to `capabilities.spawn` (its
  `agents` list), and the on/off `messaging`, `cron`, `memory_writes`, `theme_persona`,
  `tailnet_origin`, `browser_use` and `theme_install` to `capabilities.messaging`,
  `.cron`, `.memory_writes`, `.theme_persona`, `.tailnet_origin`, `.browse` and
  `.theme_install`. `harness_use` lands in `agent_backend` over the closed list `kas` /
  `kiro` / `claude` with `kas` as the floor, so no rule shape reaches another
  registered harness and a deny of `kas` has no effect. `app_use` (`<app>@<version>`)
  lands in `app_versions` as written and in `apps` by app name; only a deny of every
  version (`<app>@*`, or a bare name) takes the app away. `script_hook` lands in
  `capabilities.script_hooks` (its `events` list). `embedding_model_use` lands in
  `memory.embedding_sources` over the closed list `bundled` / `custom` / `ollama`
  with no floor; its LTS baseline is `bundled`, and a deny alone narrows that
  baseline. `skill`, `mcp` and `subagent` also
  land in the one `capabilities.extension_install` gate, by kind (`skill:`, `mcp:`,
  `agent:`): a scope-less allow, or an `allow all` / `allow builtin` copied onto them,
  grants install of that kind (D13); an `mcp` grant installs a whole server only
  (`server` or `server/*`); a `skill` rule lands by skill name, and the install seam
  checks every skill a package holds (see "Extensions" below), but a named deny on
  `skill` inside an allowed glob (no one-mode form), or any named deny on `subagent`
  (an agent install id is a package), turns that kind's install off; plugin sync stays off. A row may
  land in more than one key (`Managed.also`).
  `web_fetch` and `web_search` are KAS's to enforce; only an `ask` on either,
  named directly or through `all` / `builtin`, is read, into the open ruleset
  `unattended_web_tools` as a deny of that term (`web_ask_ruleset`). `kiro_crew.web_ask_rule`
  reads it, with KAS's own consent block on the request (`matchedRule.effect: ask`,
  scope `organization` / `administration`), so a KAS `web_fetch` or `remote_web_search`
  request either source asks about reaches the approval card: no session trust, YOLO,
  scoped grant, trust sweep or `tool_permission` grant answers it, on the dashboard,
  Slack, messaging, channel, headless, cron and task-decomposition paths alike; a
  surface with nobody to ask refuses it. A KAS request with no tool id under such a
  policy is treated the same way. KAS's consent block names no capability, so it
  holds any KAS request: one for another tool (a skill load's `disclose_context`, a
  power or context tool) that carries it reaches the card the same way; the
  `unattended_web_tools` record covers the two web terms only. The approval paths
  read it through `kiro_crew.person_ask`, which also holds a Kiro Agent workflow plan
  handoff for a person, in every build, past every rule that is not an approval
  mode: a YOLO, an `auto` mode or a Trust, whoever set it, answers it as it answers
  any other request (`person_ask.held_past_trust`), with two exceptions: the
  dashboard chat turn asks for a plan like any other request, and a workflow step's gate holds it in the
  router. The webhook turn, the eval runner and task decomposition read
  `kiro_crew.web_ask_rule` directly; no plan reaches them, because Kiro Crew starts only a
  dashboard chat with Kiro Agent's workflow tools. A rule on a meta-capability
  (`all`, `builtin`, `filesystem`) reaches the managed capabilities beneath it in
  `acp/kas_permissions.py` `META_CAPABILITY_EXPANSION`; a deny on `all` reaches
  every managed capability, the stricter reading. An
  on/off capability is off on any deny or on a rule shape it does not know (`match`,
  `exclude` or `when`), on on an allow with no deny, and unnamed (baseline) with no
  rule. A shape it does not know is off, not unnamed, because `capabilities.cron`
  is an open control: unnamed, it keeps Crew's default. A capability with a resource
  that any rule names is governed, as the policy language reads it: a deny `exclude`
  or an allow `match` says what is allowed, an allow with no `match` allows everything
  but the deny `match` entries (a deny-list), and nothing granted allows nothing. Each
  row converts a pattern into its Crew matcher's form: a pattern with no exact form is
  dropped from an allowed set and widened in a denied one (a file deny matches either
  case, an MCP tool glob covers its whole server), and a deny that cannot be widened
  refuses the policy. A file pattern is read only when it is canonical: absolute
  (`/`, `~` or `~/...`), one `/` between segments, no trailing `/`, no `.` or `..`
  segment, and no `\`, drive letter, `~user`, `[`, `$` or extended glob
  (`enterprise_policy_translate._non_canonical`, plain string checks); any other
  shape refuses a deny and is dropped from an allow. A `/`-rooted path is
  canonical on every gateway OS, so a Windows gateway neither refuses nor drops
  it: there it binds remote-workspace targets and no local drive path ("Path
  matcher" above). The reply's settings (`body.configuration`, each entry's
  `value` the setting as JSON) are shape-checked and hashed when the reply declares a
  hash, and then a badly shaped entry refuses the reply. With no hash they are read
  leniently, as before, so an entry Crew does not read never refuses a reply, and a
  bad `crew_sandbox_min_level` entry sets no floor. One is applied (RFC D7):
  `crew_sandbox_min_level` becomes the `sandbox.min_level` floor, tighten-only
  (`enterprise_policy_translate.sandbox_floor`). `cc` and `strict` set the floor; `off` and
  `standard` set none, the same as no entry, because Crew's default already runs at
  `standard` and the sandbox enforcer treats any floor as a governed host (the
  first-party no-backend carve-out and the unsandboxed-exec allowance both close).
  It does not refuse a kiro-cli spawn handed to kiro-cli's own sandbox (Windows, and
  macOS with that sandbox on): that spawn is not a no-backend run, so its `delegated`
  SEL record names the floor instead (`security.md`).
  Any other value is not a level the organisation picked, so it sets no floor and
  logs a warning (Crew adds no strictness of its own). The floor is part of the cached
  document, so `UNCHANGED`, a refresh and a cache-only child keep it, and a local
  level stricter than it still wins (the clamp only raises). The etag names the
  translation that wrote the cache (`TRANSLATION_REVISION`), and the cached
  `versionId` is sent only for this build's revision, so an upgraded build gets a
  full reply instead of keeping an older build's document, which has no floor. `DISABLED` answers
  a document that names no scope, so the baseline holds every control. `UNCHANGED`
  keeps the cache. `NOT_ELIGIBLE`, an HTTP error, an unreachable service, a malformed
  answer, a hash mismatch and an untranslatable rule each raise. With no usable cache,
  boot then exits through `lts_boot.refuse_policy_boot` with the reason.
- **One profile's cache.** Every profile shares the one source, so the document records
  a digest of the profile it was read for in `identity.issuer`, and the cache's source
  identity is the source plus that digest (`_source_identity`). A copy is recorded
  against the profile it was READ for, and every read compares it with the profile the
  one sign-in names NOW, so the existing repoint rule refuses another profile's copy on every
  path: the fresh-cache shortcut, the outage fallback, the concurrent-writer handoff, a
  refresh and the posture. The identity also carries
  `enterprise_policy_translate.TRANSLATION_TAG`, a digest of the `MANAGED` table, so a
  copy an older table translated (one that dropped a rule this build maps, such as a
  `memory_writes` deny) is refused on the same paths and refetched; with the service
  unreachable, a boot after such an upgrade has no usable cache and exits. Every other
  source's identity is the source itself.
- **Profile pinned at startup.** An LTS process pins the profile signed in when
  it first resolves the policy (`enterprise_policy_fetch.pinned_scope`) and reads the
  cache as that profile for life. It hands the pin to its cache-only children in
  `KIROCREW_POLICY_PROFILE_PIN` (internal, not a setting); a child adopts only a cache
  with that digest, and a child with no pin adopts nothing. Every install and refresh
  compares the live profile (`signed_in_scope()`: the account `select()` names, so a
  lapsed sign-in still names its account and reaches the fetch as `sign_in_unusable`,
  a refresh failure, never as an account change; an unreadable store or no profile is
  refused with its own cause and does not stop the gateway), and the document's, with
  the pin; a
  process that never pinned is refused with the resolver's own cause, never as an
  account change; each fetch checks
  it before reading the credential, so a sign-out counts as a change. The pin lives in
  the process, so a re-exec'd gateway pins its own sign-in. A mismatch is
  refused with "the signed-in Kiro account changed since Kiro Crew started; restart
  Kiro Crew", audited as a `failed_closed` incident; a running gateway then stops
  itself (SIGTERM), and a boot exits. The owner ruled that a sign-in change while Crew
  runs needs no other handling, so the window between a switch and the next check is
  an accepted residual.
- **Signing in first.** `kirocrew kas login`, `whoami`, `logout` and `route` (the
  read-only lookup a remote sign-in runs first) run when the policy load fails, so the
  sign-in the fetch needs can be created. A `gateway` start whose load failed only
  because nobody is signed in serves the sign-in-only app (platform-context.md,
  "LTS gate"), then exits 0 so the next start loads the rules. Every other command still exits.

A test address needs its own build.

**No credentials in the document, and no provenance flag either.** `distribution`
has no `headers` field on purpose: a document published to the whole fleet must not
carry a per-machine secret, and this one is additionally copied into a local cache
and reported on by the read-only viewer. A request credential comes from
`KIROCREW_POLICY_HEADERS` (a JSON object) instead. There is likewise no
`require_signature` key — a document must not be the authority on whether it has to
be authentic, which is exactly what `_policy_trust_settings` already refuses by name
("an attacker rewriting the policy would simply clear it"). Mandating provenance is
`require_policy_signature` in the admission policy, which is on the keystone and
which a fetched document cannot reach.

The peek runs in the same order the tiers themselves do — the
`KIROCREW_SECURITY_POLICY` document, then bundled, then home — so where a source may be
declared and which declaration wins are one question rather than two. The env document
belongs in that chain because it is tier 2, above bundled and home; its absence from the
chain meant an operator who put `distribution.source` in the file
`KIROCREW_SECURITY_POLICY` names got no central tier at all. That document is read once
and handed down to the subordinate tier, so the peek and the tier cannot disagree about
its bytes.

The peek that resolves a declaration (`_declared_distribution`)
deliberately validates **only** the `distribution` key. A policy whose other keys
are malformed must fail at its own tier with its own message; a malformed
`distribution` block does raise, because a fleet that mistyped where its ceiling
comes from must not silently get none.

### Availability: the cache is the whole point

A ceiling a network can withhold is a ceiling a network can *remove*, so two
failures pull in opposite directions and get opposite answers.

**The endpoint is unreachable.** The cached last-known-good copy is served, and that
is the normal answer — a host does not lose governance because a bucket had a bad
minute. `max_cache_age_secs` is the fleet's staleness bound (0 = none); past it, and
with no cache at all, `on_unavailable` decides:

- `fail_closed` (**the default**) aborts boot. A fleet that pointed a host at a
  central ceiling meant that ceiling to bind, so "we could not tell" must not read
  as "run unbounded". Recovery is `KIROCREW_POLICY_ON_UNAVAILABLE=degrade` or unsetting
  `KIROCREW_POLICY_URL`; a local policy file is not a lever here, since it only tightens
  whatever ceiling ends up in force.
- `degrade` falls through to the next precedence tier and records a
  `mark_governance_incident("degraded", …)` so the dashboard indicator shows it.

A cache recorded against a **different** source is ignored: serving it would let a
retired endpoint keep governing a host that has been repointed, including a repoint
made specifically to replace a compromised source.

**A refused document is not an outage.** `on_unavailable` answers "the ceiling could
not be REACHED"; a document this host read and REFUSED is a different question. It
still yields to a usable cache — that is a ceiling the fleet published and this host
verified — but with no usable cache it **raises regardless of the disposition**,
because falling through to a lower tier would demote the host onto a policy the
administrator superseded.

**The pushed document is bad.** At boot there is nothing to fall back to, so it fails
like any other tier. On a **live refresh it is REJECTED and the running ceiling is
kept** — `apply_ceiling` runs `assert_policy_signature_satisfied` **and**
`assert_profile_floor` on the **composed** candidate (the fetched document folded back
into the tier ladder) before installing it, so a refresh can never install a ceiling
this host would have refused to start under. That asymmetry is what stops one typo
taking down a fleet that is already up. A refused document is **never cached**, so a
rejection does not persist as a poisoned last-known-good after the push is corrected.

### The live swap, and the cache it invalidates

**A local file is never a reason for a refresh to stand down.** `KIROCREW_SECURITY_POLICY` is a subordinate tier that *tightens* the fetched ceiling, so the refresher keeps polling with one present; a poll that installs a tighter central document is composed with the local one, not blocked by it. There is no local channel that outranks the central document (see the precedence section above).

**Validate, then publish, then install** — in that order, and the order is the point. A
cache-only child adopts whatever the cache holds, so installing before publishing leaves a
window where the gateway enforces the new ceiling and a freshly-spawned app backend adopts
the retired one; publishing before validating would hand that child a document this host is
about to refuse. `validate_ceiling` is the check split out of `apply_ceiling` so the refresh
can prove the candidate before it writes anything.

The publish is then **confirmed by reading it back**. `write_cache` is best-effort by
design — a host that cannot write it is still governed by what it fetched — but a
cache-only child inherits the ceiling *from that file*, so a swallowed write failure would
leave the gateway enforcing a tighter ceiling while every app backend spawned afterwards
adopted the looser one. A failed publish keeps the running ceiling and reports `rejected`.

**A refresh recomposes the ladder; it does not install the fetched document alone.**
`apply_ceiling` calls `compose_installed_ceiling(fetched)` first, which re-reads the
subordinate tier and folds both rungs through the same `compose_tier_ladder` the loader
uses. Installing the fetched rung by itself would drop every local restriction **below**
it, so a host a fleet tightened at boot would find that tightening gone at its first successful poll
— a ceiling that loosens itself on a timer. One composition function on both paths is
the invariant: boot and refresh cannot diverge, because there is only one
implementation of precedence to diverge from.

The bundled tier is the one rung a recomposition cannot re-derive — only the edition
that booted the process supplies a `bundled_loader` — so `load_security_policy`
remembers the document it resolved in `_TierProcessState.last_bundled` and
`compose_installed_ceiling` reads it from there. Without that, the bundled tier would silently drop out of the
ladder at the first refresh, loosening a ceiling an edition tightened. The packaged
resource is static for the process lifetime, so caching it is sound.
`bundled_tier_loaded()` reports whether a load resolved one; the gateway sends it to
gatewayd, which never composes that tier, as `ceiling_bundled` on the owner-port
announce (see [mcp-shareability](mcp-shareability.md)).

`apply_ceiling` then validates that **composed** result the way boot does — so the
floor gates judge what will actually govern rather than one rung of it — and installs
it with `set_context(replace(current_context(), governance=…))`. Every enforcement
chokepoint reads `current_context().governance` per decision rather than capturing
it, so the swap binds on the next call.

The validation is `assert_policy_signature_satisfied` plus
**`assert_profile_floor`** — the ordinal half of the boot gate, split out from
`assert_profiles_within_ceiling` so the name says which half a caller gets. The
boot gate's extra unrecoverable-profile refusal is deliberately NOT applied here:
it is about the profile store's state rather than about the ceiling, and honouring
it mid-session would let one unreadable local file block every future fleet policy
change on the host — including a tightening — which is the same global-deny
outcome the runtime disposition above already rejects.

**A `304` re-validates against the trust root.** "Unchanged" is a statement about the
DOCUMENT, and the trust root is a separate input on its own schedule: a fleet turning on
`require_policy_signature` or rotating a trust key makes the running ceiling untrusted
without the endpoint publishing anything, so an unconditional `unchanged` would let it
stand indefinitely. The cached body is re-parsed on every unchanged poll, which is cheap at
one per interval.

**A `304` re-folds the ladder too.** The digest comparison below answers only "is the
central document the one installed"; a subordinate tier can change on its own schedule,
and a tightening landing there between two central publishes would otherwise reach the
running ceiling only when the central body next changed — a host looser than its own
local file for as long as the endpoint stayed quiet. So the unchanged
path calls `_recompose_differs`, which folds the ladder exactly as `apply_ceiling` does
and compares the result **structurally** with the installed ceiling (`GovernanceCeiling`
is a frozen dataclass; no second digest is kept — the installed ceiling is the record of
the last fold). Only when they differ is `apply_ceiling` run; a genuinely unchanged poll
keeps the installed object and its generation untouched, so nothing keyed on the
generation is invalidated for a no-op. gatewayd's per-app-call `load_security_policy`
never had this gap — it re-reads every tier on every call — so the fix closes the
refresher-installed plane, the only one that could go stale.

**A `304` is judged against the installed ceiling, not the cache.** The cache is
written by other processes too (gatewayd's per-app-call reload, an app backend's
boot, `kirocrew policy fetch`), so "the source has nothing newer than the cache"
does not imply "this process is already running it". `refresh_now` keeps the digest
of the document it installed and adopts the cached body when the two differ;
without that, one `policy fetch` would cache a new revision and the poller would
report `unchanged` forever while the gateway kept enforcing the old one. An EMPTY
digest means this process does not know what it installed — a boot that degraded
to ungoverned, or one whose central rung was off — and the cached body is adopted
rather than skipped, so such a host is not left permanently below a ceiling another
process on it had already cached. Adoption cannot loosen the ladder: the
candidate is folded through the loader's ladder in `apply_ceiling` before it is
validated or installed, so every local restriction below it stays in effect.

One cache depends on the swap. `context.set_context` — routed through the single
`_install` writer, so no install site can forget — bumps
`context.governance_generation()`, and `governance_profiles._ceiling_token()` folds
that counter into the `ProfileStore` freshness key alongside the
fallback-declared boolean. The boolean alone could not carry it: swapping one
declared fallback for a **different** one leaves it `True` on both sides, so the
store would keep serving profiles composed against the retired ceiling.

### Transport is a seam

`register_policy_fetcher(scheme, fetcher)` is append-only, mirroring
`register_scope`/`register_matcher`. Built-ins: `https`, `file`, and `http`
**restricted to loopback hosts** (a clear-text ceiling is substitutable in transit
by anyone on the path; a local management relay is a legitimate shape). An edition
that needs request signing for its own object store, or a management channel that is
not HTTP at all, registers a fetcher at import time — exactly where the Amazon
edition already registers its scopes — and inherits the cache, the signature
verification, the refresh loop and every disposition unchanged.

An **unknown scheme raises** rather than reading as unreachable: a typo'd `htps://`
will never start working, so it must not quietly hand the host to the cache. A
**conflicting registration also raises** — `register_scope`'s refusal to let a typo
shadow a built-in matters most in the registry that decides which code fetches the
ceiling — and there is deliberately no override flag, because the precedent has none
either.

**`http` is loopback-only, decided by `ipaddress`** rather than a set of literal
spellings: the whole `127.0.0.0/8` block and every form of IPv6 loopback count, so
a local management relay on `127.0.0.2` works, and a name that is not an address is
never loopback (resolving it would make the decision depend on the network the
check exists to distrust).

Fetching follows the house pattern in `apps/official_catalog.py`: a per-call opener
with a `_NoRedirects` handler (a 3xx that changes origin contradicts "TLS to the
address the operator named", and the scheme guard cannot see it because it validates
the URL we *ask* for), a `MAX_POLICY_BYTES` cap read one byte long so an over-large
body is detected rather than truncated into a document that parses as something
narrower than what was published, and a bounded timeout because a cold cache puts
this on the boot path. Conditional requests (`If-None-Match` / `If-Modified-Since`,
and an mtime validator for `file://`) mean an unchanged document costs no body; a
`304` **restarts the cached copy's age**, since it proves those bytes are the
published document right now.

The `file://` fetcher opens **once** and judges the size on the open handle, requiring
a regular file: stat-then-read is two trips to a path anything sharing the mount can
replace in between, so a swapped-in oversized file would defeat the ceiling and a FIFO
would make the read block forever — a boot that hangs rather than fails. Its validator is
a **content digest**, not `mtime:size`, which a size-preserving replacement with a kept
timestamp (`cp -p`, a restored backup, a deliberate `touch`) slips past — leaving the
previous, potentially looser ceiling enforced while every poll reports "unchanged".

It also **refuses a source the account Kiro Crew runs as can write — the file or any
ancestor directory.** A distribution source
this account can rewrite is one an agent subprocess can rewrite — it runs as the same uid —
and the refresher would then install that ceiling without even a restart. The field manual
already tells operators to distribute to a read-only, root-owned path; this makes it a
precondition rather than advice, and the refusal names
`KIROCREW_SECURITY_POLICY` as the channel designed for a local, editable policy. The
**ancestor walk** is what makes the check mean anything: a `0444` file inside a writable
directory is replaceable by unlink-and-recreate, so a leaf-only check would accept a forged
read-only document. Decided from the mode bits on the already-open handle
(`platform_compat.stat_writable_by_current_user`) plus `path_writable_by_current_user` for
the chain. Both are POSIX-only, since Windows permissions are an ACL and the mode bits
carry no usable answer there — and **off POSIX they answer `True`: "cannot tell" rounds to
writable.** **Two chains are walked, the path as written and the path as resolved.** Resolving first and
walking only the target was a gap: re-pointing a symlink needs no permission on the link and
none on the target — it needs write on the *link's parent*, which the resolved chain never
visits. So a root-owned, read-only document reached through a link in a directory this account
can write is a source this account controls. A symlink's own mode bits are meaningless on Linux
(0777 and ignored), so nothing is judged by them; what matters is the directories, and each
chain contributes some the other does not.

Each component is tested twice — against the mode bits, and against the kernel's own answer
via `os.access(..., effective_ids=True)`. The second is the only one that sees a **POSIX
ACL**: a named-user entry (`user:me:w` on a file owned by someone else) does not appear in
`st_mode` at all, since the group bits show the ACL *mask* rather than that entry, so a
mode-only check called such a source read-only. On POSIX, **ownership alone is enough**,
without the write bit: an owner may
`chmod` its own file, so a `0444` file this account owns is one it can make writable and
then rewrite — the exact move the threat model describes, since the agent subprocess runs
as the same uid. The same reasoning covers a directory in the ancestor walk (owning it
means being able to unlink and recreate what is inside), and running as **root** makes
everything writable whatever the mode says. Group ownership does *not* confer that power —
only the owner and root may `chmod` — so there the write bit is still the question. The
practical effect is that a legitimate source must be owned by a *different* account, which
is what the field manual already tells operators (a read-only, root-owned path). There is no abstaining option for this predicate, because the caller refuses a
writable source: a `False` would not withhold judgement, it would assert the source is
safe and admit every Windows `file://` source unchecked, including one an agent had just
planted. So a Windows operator loses the `file://` channel (`https://` is unaffected)
until the DACL can actually be read. On POSIX the ids compared are the **union of the
real and effective** uid and gid plus the supplementary list, not `os.getgroups()` alone:
POSIX leaves it unspecified whether the effective gid appears in the supplementary list,
so a process that reached its gid through `setegid` — or one in a container built without
`initgroups` — has a primary group that list never mentions, and a membership test alone
would call a group-writable source we *can* replace safe. A **loopback**
request additionally installs an empty `ProxyHandler`: urllib has no implicit loopback
exemption, so with `HTTP_PROXY` set a request to `127.0.0.1` is sent to the proxy in
absolute form *with the request headers*, which would hand the fleet's credential to
the proxy and let it answer with a substituted ceiling. A remote `https` source keeps
the default handler, because there a corporate proxy is the intended path.

### Cache layout, and why it is on the keystone

`<data-home>/policy_cache/` holds `policy.json` (the document verbatim, so its
signature still verifies) and `policy.meta.json` (`source_digest`, `fetched_at`, `etag`,
`last_modified`, `digest`).

**Malformed input is refused, not crashed on.** Two shapes a typo produces made a library
call raise out of the very check meant to reject it. `urlsplit` raises `ValueError` on a
malformed bracketed host (`https://[::1`), so a declared source now yields a composition error
naming the key, and every runtime site in the engine goes through a never-raising `_split_url`
— the redaction one matters most, because a sanitiser that crashes on a malformed source takes
the error *report* down with it and the operator sees a traceback about URL parsing instead of
the problem they have. `SplitResult.port` is a *lazily parsed* property, so guarding `urlsplit` does not cover it — it
raises for a non-numeric or out-of-range port. A declared source with one is a composition error
naming the key; the engine's own identity function falls back to the raw netloc text, since an
identity needs stability rather than a number and two spellings of an unusable port are not a
repoint between them. Every duration is bounded by `MAX_DURATION_SECS`
(`threading.TIMEOUT_MAX`) on **both** channels from one constant, because that is what the
platform can actually *wait* for: the refresher passes the interval to `Event.wait` and a fetch
passes the timeout to a socket, and both raise `OverflowError` above it — silently killing the
poller thread, so the host simply stops receiving policy updates. Not an invented policy limit at
~292 years; it bounds typos rather than intentions. The environment channel needs it as much as the
document does, since a merely *large* finite value (`1e12`) passes the finiteness screen. And
`math.isfinite` converts its argument to a float first, so a JSON integer of 310 digits raised
`OverflowError` inside the finiteness screen; it is asked only of
floats now (an int has no non-finite values), and the value is stored without a `float()`
round-trip, which would have raised three lines later.

A declared `distribution.source` must also be representable as strict UTF-8. JSON accepts a
lone surrogate, but the cache-provenance digest encodes the source during boot; rejecting that
input during composition keeps the failure inside the platform error contract instead of leaking
a `UnicodeEncodeError` from the distribution engine.

**A DECLARED source may not carry a credential.** `PolicyDistribution.from_dict` refuses
userinfo (`https://user:pass@host/…`) and any query string in a `distribution.source` that
comes from a *document*. This block is cached verbatim — the bytes have to be identical for
the signature to verify — and `policy.json` is readable by an app backend, so a credential
placed there would be published to every host and then handed to every app. It is the rule
this module already stated (the per-machine credential travels in
`KIROCREW_POLICY_HEADERS`, which "a published document must not" carry) made enforceable
rather than advisory. The **environment** channel is deliberately unrestricted: that is where
a pre-signed URL belongs, it is set by whatever provisions the host, and it never lands in
the document.

**The recorded identity is what SELECTS the document, not what authenticates the request.** The
fragment and the basic-auth *password* are dropped — but not the username, which names the account:
two tenants at one host and path are two different documents, and collapsing them would leave
tenant A's possibly looser ceiling in force after a repoint to tenant B. Scheme and host are
lowercased, and the query parameters that
carry a *signature* are removed by name — `x-amz-*` and `x-goog-*` for SigV4 and Google's copy of
it, plus Azure Blob's short SAS names (`sig`, `sv`, `sr`, `sp`, …) — those only when the query is
*positively* a SAS, meaning it carries both `sig` and `sv`, since unlike the namespaced families
these names are short enough to be somebody else's selector (`?sp=team-a` reads perfectly well as
"policy = team-a"). A pre-signed URL is the
documented shape for the environment channel and its signature *rotates* by design, so hashing
the whole URL made every rotation look like a repoint: the cache was discarded as a retired
endpoint's copy, and a host that then hit a transient outage had no last-known-good and aborted
startup under the fail-closed default, without anyone having done anything.

Every *other* query parameter stays in, because a query can also select the document.
`?policy=team-a` and `?policy=team-b` are different sources, and collapsing them would let a
repoint to a *stricter* policy keep serving the looser one — indefinitely on a boot-only source,
which never re-fetches once a ceiling is established. Kept parameters are sorted, so a re-issue
that merely reorders them is not a repoint either.

A name list rather than a heuristic on the value, and deliberately small, because the two
mistakes are not symmetric: an unknown presigning scheme stays in the identity, so a rotation
discards the cache and costs one fetch — bounded, and visible. Wrongly dropping a
document-selecting parameter costs a superseded ceiling staying in force.

**The metadata records a DIGEST of the source, never the source.** The URL can *be* the
credential — a pre-signed object-store link carries its signature in the query string —
and this module's rule is that the source is emitted nowhere, so storing it made the cache
the one place that broke that rule. It also matters concretely: the app backend reads this
file. The field's only consumer is an equality test (the repoint rule), and an equality
test does not need the plaintext. A cache that carries the plaintext under
`source` (an older write) is hashed on read rather than discarded, so an upgrade keeps its
last-known-good copy and the next write replaces the file with the digest form. The `digest` is what makes the pair **provably one write**:
two files means two writes, so overlapping writers can leave a NEW document beside OLD
metadata — and that pair is not merely stale, because the metadata's `source` is what the
repoint rule trusts, so a tear could hand a repointed host the retired endpoint's document
under the new endpoint's name. A mismatch reads as no cache at all, and the caller
fetches. Metadata written by a build without the field is still accepted, so an existing
cache does not read as torn. Both are written through the shared
[`atomic_write`](../../../src/kiro_crew/atomic_write.py) — never a hand-rolled temp +
rename, which is how earlier writers here lost the Windows rename retry — and
document-before-metadata, so a process killed mid-write leaves a consistent pair or a
new document with old metadata, never metadata promising a document that is not
there. `write_cache` must not run on the event loop, because `replace_with_retry`
skips its Windows sharing-violation retry when it detects one.

The digest **detects** a tear; a cross-process lock keeps one from being written in the
first place. `write_cache` and `touch_cache` both run under `_cache_write_lock`, an
exclusive lock on `policy_cache/policy.lock`, because two writers is the ordinary case and
not a corner: the gateway's refresher thread polls on its interval while
`kirocrew policy fetch --force` runs from a shell, and a forced write (new document, new
digest) interleaving with a 304 touch (metadata only, carrying the digest read
beforehand) persists NEW bytes against an OLD digest. Readers then discard the pair, so
the cost is the last-known-good copy vanishing during the outage that made the refresh
fail. **Readers are deliberately not locked** — they already revalidate the digest and
retry, so they degrade to one transient miss, and locking them would put a boot behind a
mutex a hung refresher holds. The lock file is opened `O_NOFOLLOW` and required to be a
lone regular inode (the `memory.py` idiom), and a lock that cannot be taken **skips the
write**: proceeding unlocked could destroy a good pair, while skipping preserves it.

**The lock alone is not enough, because `touch_cache` reads before it locks.** Its `meta`
argument was captured by the caller, so a forced write landing in between leaves the touch
about to stamp the OLD digest over metadata describing NEW bytes — the same tear, reached
by a stale read rather than an interleaved write. The metadata is therefore re-read INSIDE
the lock and the touch is a **compare-and-swap**: skipped unless the digest and source
still describe the document this caller validated. Skipping is right rather than merely
safe, because the writer that got there first recorded a fresher fetch of the same source,
so there is no age left to restart.

**A refused install does not leave the rejected bytes as the last-known-good.** The
publish is confirmed before the install, so the new document is on disk before
`apply_ceiling` has had its say — and that step refuses for reasons the earlier
`validate_ceiling` cannot see (a bound profile, the trust root, or a subordinate tier that moved
between the two). `refresh_now` snapshots the prior copy and `_restore_cache` puts it back
on any failure — **invalidating first, then writing** — carrying its original `fetched_at` so a repeatedly-failing refresh cannot
keep resetting the staleness clock. **The rollback is itself a compare-and-swap**, on the
document this refresh published: `apply_ceiling` sits between the publish and the failure,
so another process can publish in that window, and rolling back over it would destroy a
valid newer ceiling nobody asked us to touch. When the digests disagree the newer copy is
left alone — this refresh's document is no longer the one on disk, so there is nothing of
ours to undo.

The invalidate-then-write ordering is what makes a partial failure safe. The bytes on disk
at that moment are the ones this host just *refused*, so a restoring write that fails after
the delete leaves the cache **absent** — a cache-only child fails closed (a disabled app,
loudly) and the next boot re-fetches. Writing over them first and failing halfway would
leave the rejected document as the last-known-good, which is the one outcome this exists to
prevent. The gap is held under the lock, and the gateway's own ceiling is untouched
throughout. A restore that fails outright is reported at ERROR with a `degraded` governance
incident rather than a quiet warning, because `refresh_now` cannot raise (it runs on a
background timer) and that log is the only signal the host has lost its outage fallback. When there is no prior copy to restore — the first
refresh on a host, or a prior copy from a different source, which the repoint rule already
says is not this source's last-known-good — the published bytes are **removed** rather than
left in place. That is not the same trade-off as keeping a stale-but-composable copy: these
are the bytes this host just *refused*. Kept, the next boot serves them from cache instead
of re-fetching, so a source the administrator has since corrected does not reach the host
until the window expires, and a cache-only child adopts the refused ceiling meanwhile. With
no cache, boot fetches and either gets the fix or fails exactly as it would have anyway.

**The publish is a compare-and-swap, and the snapshot is taken BEFORE the fetch.** A fetch
is slow and a refresh is not the only writer: a refresher that fetched v2 over a slow link
while `kirocrew policy fetch --force` published v3 would write v2 over v3 and then *install*
v2 — the ceiling moving backward to a looser document, the one direction this tier must
never move on its own. `write_cache` takes an `expect_pair` checked inside the lock — the
`(body digest, source digest)` the caller observed, `("", "")` for no cache, `None` to
publish unconditionally — and returns whether it published. **The pair, not the body
alone**: identical bytes can be published for a DIFFERENT source (a repoint whose document
did not change), and a body-only comparison would let an in-flight refresh overwrite that
provenance with its own, which the next boot's repoint rule then discards as not belonging
to the source it resolves. The rollback swap and the lost-swap discrimination compare the
same pair.
The ordering is the control: the concurrent write lands *during* the fetch, so a snapshot
taken afterwards already includes it and the swap would pass while overwriting the newer
document. The expectation is the raw on-disk digest, deliberately not filtered by source, so
a legitimate repoint does not look like a lost race.

**Boot takes the same swap**, with the same before-the-fetch snapshot. It is not exempt: a
slow boot fetch of v2 racing a `kirocrew policy fetch --force` that publishes v3 would
otherwise overwrite the cache with v2 and install it, rolling the ceiling backward on the one
path where nothing is running yet to notice. The install is **recorded only once the publish has resolved**, because
`central_ceiling_installed` is what the gateway flags an app backend cache-only on: recording the
fetched bytes earlier meant a lost swap whose winner was then *rejected* left the host degraded
while every child was told to resolve its ceiling from a cache holding the document this host had
just refused. When the swap loses, boot must still install something and the right something is
the **winner** — so it adopts the cache rather than the
bytes it fetched, re-gated through the same parse, source-migration and `validate_ceiling`
sequence **and the repoint rule**, because "another process published it" is not evidence this
host can run under it — and that process may have been configured for a different source, which
is exactly what a lost swap makes reachable.
No further write: the winner is already the cache, and re-publishing it would be the overwrite
this path exists to avoid.

A publish that did not happen has two possible reasons, and `refresh_now` tells them apart
by re-reading — which is honest, since that was the swap's own condition. A **lost swap**
stands down and reports `unchanged`: installing what this call fetched could roll the
ceiling backward, and the next cycle finds the cache differs from what is installed and
adopts it, the path a 304 against a moved-ahead cache already takes. A **failed write** is
reported like the read-back confirmation, because it is the same operator problem.

The publish confirmation checks the recorded **source** as well as the bytes. A repoint
publishing identical bytes alongside a failed metadata write would otherwise pass a
body-only check, and it is the recorded source the next boot's repoint rule judges — so
the refresh would report success on a document a restart then discards.

A refused redirect names only the target's **scheme**, never the target. That URL comes
from the endpoint's `Location` header, so it is neither ours to publish nor covered by
`_redact_source` (which only knows the configured source), and a redirect to a pre-signed
URL would otherwise carry its signature into the boot abort text and the log ring.

**A boot publish that fails does not leave a looser cache behind.** `write_cache` is
best-effort for the *gateway* — it is governed by what it just fetched either way — but a
cache-only app backend resolves its ceiling FROM that file, so an unpublished tightening
would leave a stale, looser document as what every child spawned afterwards adopts: the
failure the cache-only handoff exists to prevent, reached through a swallowed write error.
`_discard_disagreeing_cache` therefore removes a cached pair that is not the document being
installed, so a child finds no cache and fails **closed** (a disabled app, loudly) instead
of starting under a superseded ceiling. An agreeing pair is left alone (an equal document
is not stale), and so is an absent one (there is nothing a child could adopt). If the stale
pair cannot be removed either — usually the same reason the write failed — nothing can make
the cache agree with the ceiling being adopted, and that is a boot refusal rather than
something to log and continue past.

`policy_cache` is on the sandbox's Hides lists (`_STRICT_DIRS`,
`_STANDARD_DIRS`, `_CC_DIRS`) as well as being in `security._SENSITIVE_HOME_DIRS`. Both
are needed and they cover different things: `is_sensitive_path` gates the agent's
in-process TOOL CALLS, but a spawned `python -c` does an OS `open()` that never routes
through it. That distinction matters more for the cache than for the policy FILE it
copies — on a fleet using the environment channel there is no `security_policy.json` on
disk at all, so the cache is the only on-disk copy of the ceiling, and its metadata
records the SOURCE the loader trusts.

The app backend is the ONE spawn that gets a carve-out: it runs in cache-only mode, which
resolves the fleet ceiling from that file and fails closed without it, so
`apps/backend.py` passes the cache in `extra_visible_dirs` — but only when the flag is
actually set, so an ungoverned host is unchanged. Without it the two controls contradict
each other and every app backend on a centrally-governed host exits at boot. Reading the
ceiling it is about to be bound by is not an escalation: the exposure the mask exists to
prevent is the model-driven agent learning the deny patterns, and this is Kiro Crew's own
spawn rather than a tool call.

**That carve-out grants READ only where a sandbox applies, and the seal lives in `sandbox`,
not at the call site.** `extra_visible_dirs` otherwise cancels a target's whole rule set, so a caller
asking to read the cache would get WRITE with it — and an app backend is arbitrary
third-party code, so with the metadata recording the source the next boot trusts, that
would let an app pick the ceiling for every later boot on the host. Deciding it by
directory (`sandbox_plan.is_policy_cache_dir`, matched on the leaf so it holds for the
`$HOME`-relative, legacy `~/.kirocrew`, and relocated spellings alike) means a future
caller cannot re-open the hole by passing the path:

- **Linux** drops it from the hidden list and puts it in `readonly_dirs`, which the
  launcher binds over itself and then **remounts** `MS_RDONLY`. Both mounts are
  load-bearing — `MS_RDONLY` is ignored on the initial `MS_BIND` — and both go through
  `_mount_or_die`, so a seal that does not land refuses the spawn rather than silently
  granting write. The sealing remount also **re-asserts the target's locked mount
  flags** (`nosuid`/`nodev`/`noexec`, read off the fresh bind via `statvfs`): inside an
  unprivileged user namespace the kernel rejects a remount that would drop a locked
  bit, so on hosts whose `/tmp` or `/home` is mounted `nosuid,nodev` the plain
  `MS_RDONLY` remount would get EPERM and refuse every spawn. Re-asserting bits
  already in force only keeps restrictions. `test_sandbox_mount_checked.py` pins all
  six mount sites; `test_sandbox_seal_locked_flags.py` pins the flag re-assertion.
- **macOS** keeps the `file-write*` and `file-link` denies and drops only `file-read*`.

On a host running **unconfined** — no sandbox backend, or `agent.sandbox='off'` with the
`sandbox_allow_no_isolation` opt-in — there is no seal to apply and the argument is inert:
the child has the whole filesystem, so the cache is one of many things it can write, and
singling it out would neither restore the seal nor be the tightest control available. What
bounds a forged cache there is **provenance rather than permissions**: with
`require_policy_signature` set in the admission policy, a document nobody trusted is refused
however it got onto disk — on the boot path, on a 304 revalidation, and in a cache-only child
alike. That is the control to reach for on a host that cannot be sandboxed, and the spawn says
so once: a centrally governed host whose `wrap_argv` was a no-op logs a SECURITY warning naming
that setting.

Refusing to start the app instead would protect nothing. On such a host the backend can rewrite
`security_policy.json`, `admission_policy.json` and the SEL signing key **directly** —
`is_sensitive_path` gates the agent's TOOL CALLS and the other file-access surfaces, not an
arbitrary process's `open()` — so forbidding an app to *read* the ceiling while it can *replace*
the ceiling trades a real capability for no gain. That is also why the answer here is provenance
rather than permissions.

The same `file-write*` deny applies when the cache is hidden outright, because there the
seatbelt rule denies `file-read*` only while the Linux bind blocks both directions. It is
scoped to this directory rather than every entry, because widening the others has its own
blast radius (a write deny on `.aws` would break a legitimate token refresh).

Those dir entries are `$HOME`-relative, so `KIROCREW_HOME` moves the cache out from under
them — a limitation the vault avoids through `_RELOCATED_CREW_HIDDEN_LEAVES`. This one
directory does not inherit it:
`sandbox._relocated_policy_cache_dirs()` additionally masks the data-home path whenever it
differs. Compared with **`normpath`, not `realpath`**: this runs inside the launcher and
seatbelt builders, which run on the event loop for every async spawn, and a link-resolving
syscall on a stalled NFS home would freeze the gateway and its liveness heartbeat — the same
reason the launcher pushes its `isdir` checks into the child. The cost is one-directional:
where the home is a symlink (`/home/u` → `/local/home/u` is ordinary, and `config_dir()`
resolves links internally) the spellings no longer compare equal, so a default layout reports
as relocated and the resolved path is masked *in addition to* the `$HOME`-relative one. That
is a redundant rule for a directory that must be masked either way, never a missing one — the
comparison was only ever de-duplication.

The sensitive-path entry is asserted by `assert_governance_paths_protected()`, and it is load-bearing for a reason the policy
file's own entry does not cover: the metadata records the **source**, and the loader
honours that record when deciding whether the cache is this host's last-known-good.
An agent able to write here would not need to touch `security_policy.json` to replace
its own ceiling — it would publish itself one, with provenance. Read matters as much
as write: the cache is a verbatim copy of the document the trust-root entry exists to
keep unreadable.

### Refresh loop

A daemon thread (`kc-policy-refresh`), started from the gateway's `run`
(`slack/gateway_runtime/service_boot.py`) under the same `if not self._test_mode`
gate as the beacon so the offline E2E gate can never make an
outbound request, and stopped in `_shutdown` with a **0.5s** join budget — it waits
on an `Event`, so an idling refresher wakes immediately, while one mid-fetch must not
eat the `GRACEFUL_SHUTDOWN_SECS` budget that saves active chat slots.

It **waits one full interval before its first poll**: boot has just established the
ceiling from this same source, so an immediate re-fetch would be a redundant round
trip on every host at startup and, across a fleet restarting together, a thundering
herd against the admin's own endpoint. `refresh_interval_secs` is clamped up to
`MIN_REFRESH_INTERVAL_SECS` (60) rather than rejected — refusing would brick a fleet
over a number with a safe reading.

**`refresh_interval_secs: 0` (or omitted) is boot-only, and that binds the loader path
too.** No poller starts, which is the easy half. The subtle half is that
`load_security_policy` is re-run *per app callback* by `mcp_gateway/app_call.py`, and
`_fetch_window` floors a zero interval at 60 s so it never reads as "fetch on every
call" — but a floor is still a cadence, so an operator who asked to freeze the ceiling
for the process lifetime was getting a 60-second poller on that path, one that could
hand an app callback a *loosened* document while the gateway kept the ceiling it booted
on. Once the process has established a central ceiling
(`central_ceiling_installed()`), a boot-only source is served from the cache and never
re-fetched. Boot's own first call still fetches, because nothing is installed yet, and a
boot that degraded without establishing a ceiling retries rather than freezing on one it
never had. `max_cache_age_secs` is a separate bound and still applies, so this is not
"trust bytes of any age", and `refresh_now` does not come through this path — so
`kirocrew policy fetch` stays the operator's explicit lever in this mode.

### Materialised controls, and the one hook that re-derives them

A ceiling swap changes what every LIVE evaluation answers, and most governed controls are
live evaluations: `sandbox.min_level` is re-read per spawn through `governance_floor_ordinal`,
the governance gate runs per tool call. A few are **materialised** once, when an action is
taken, and then outlive the decision — and for those a swap is not enough on its own.

A published tailnet origin is the case that matters. The `capabilities.tailnet_origin` gate
fires when `publish` is *called*; it is a chokepoint on the action, not a condition re-checked
while serving. That was sound while the ceiling could only change at boot. With a live refresh
it is not: a fleet pinning the capability off mid-flight would otherwise leave every
already-published host serving its dashboard on the tailnet until someone restarted it, with
the policy reporting the capability as denied the whole time.

The other case is the agent config's **`allowedTools`**. It is kiro-cli's blanket
auto-approve list, and the five writers of it consult the ceiling when they *write* — after
which kiro-cli reads the FILE. So a ceiling that comes to deny a tool mid-flight does not
narrow a list already on disk, and every session started afterwards keeps auto-approving what
the fleet now forbids: the tool short-circuits inside the harness and never reaches Kiro Crew's
own PreToolUse gate. `agent.reproject_for_ceiling_change` re-derives the file, bounded to an
actual ceiling move by `governance_generation` — hooks run on every confirming poll, so an
unconditional rebuild would rewrite a file kiro-cli watches every refresh interval for nothing.

"The file" is every spec a session can be started on through a crew, not only `kirocrew.json`.
The rebuild re-derives Kiro Crew's own specs, then the fork refresh
(`agent_materialization.fork_refresh`) re-filters `allowedTools` and strips governed
`autoApprove` on every corroborated fork. A **shared template** a crew in `config.json` is
bound to (a spec created on the Agent templates tab, edited on the agent detail page, turned
into a shared template by publish, or installed by a package) is filtered only when one of
those writers writes it, and the rebuild does not rewrite it.

A shared template is a spec Kiro Crew does not own, and the pass never writes one
(the 2026-10-28 owner decision in docs/decisions, every Bot on a user-level agent moves to the conductor):
it is the same file kiro-cli loads for that agent OUTSIDE Kiro Crew, so a rewrite stripped
the user's own sessions too, and a package manager that reinstalls the spec fought it on
every restart. The startup Bot migration moves the rows that would reach such a file
onto their own Bot file (crew-mode.md, "Existing Bots move at startup"), and for a
row still bound to one the ceiling holds two ways. KAS never takes grants from the file:
Crew projects the spec at session start and filters both lists against the live ceiling
there (`acp.kas_agents._ceiling_permitted`, `kas_permissions.merge_user_permissions`).
kiro-cli does read the file's `allowedTools` (it has no `autoApprove` field and ignores the
key), but on kiro-cli a session normally runs a Crew-owned copy of the spec, not the file:
the native skill projection (`acp.skill_projection`) writes each agent's
skill view into the agents directory and hands kiro-cli the view's name on `--agent` and
`session/set_mode`. For every name a crew binding records (either spelling, below) and every
agent a Bot ran on before the migration, the view loses every grant the two governance
passes remove (`agent_materialization.shared_template_view`, over the same
`may_skip_gate_now` predicate the KAS projection filters with), so both hosts withhold the
same grants and the file is never written. The removal is logged and recorded in the SEL as
`mcp_auto_approve_withheld` once per distinct removal per process; the tools stay mounted and
their calls go through the gate. A set of bindings that cannot be known whole governs every
view. After that pass every view, bound or not, gains an `allowedTools` entry for each
`autoApprove` verb governance keeps (`acp.kas_auto_approve.grant_in_skill_view`): the refs the
KAS projection derives, each asked of `may_skip_gate_now` again, recorded once per process as
`mcp_auto_approve_honoured` (or `mcp_auto_approve_withheld` for a ref the ceiling refuses).
The grant lives only in the view, so it goes with the verb. The view is rebuilt from the
file at every spawn and every `set_mode` re-preparation, under a name derived from its
content, so it follows an edit of the file and a change of the ceiling. Broker stubs
injected into a governed agent's session array pass through the same `autoApprove` filter
at `mcp_gateway.session_servers.pooled_session_servers`, before they can override the skill
view's server entry; unbound agents' injected entries remain unchanged.

The start check judges the name kiro-cli is handed. A kiro-cli start on a crew-bound spec Crew
does not own is REFUSED while the two governance passes would remove a grant (an
`allowedTools` entry or a server's `autoApprove` entry; an empty list is no grant) from any
file that claims the agent, or while such a file cannot be read or has a second hard link.
When kiro-cli is handed a skill view, the check independently judges the view file that
kiro-cli reads, even when the authored claimants are within the ceiling; a view that is
absent, does not parse or still carries a denied grant is refused
(`fork_refresh.require_shared_template_within_ceiling` with `launch_name`, called after the
projection by `acp.runtime_spawn_launch._refuse_over_ceiling_launch` and by `AcpClient` for
every host in `ACP_BACKENDS_SPEC_FILE_GRANTS`). An absent view is allowed only when every
spelling of the agent has its own Crew writer or saved capability materialization and its
claimants are within the ceiling. This preserves client construction for managed specs whose
synthetic launch alias has no file, without exempting any existing stale view. With no view
(projection off, a busy alias
lock, an unreadable settings file) kiro-cli reads the file, and the start is refused as
before. The same check runs again when a shared runtime activates another agent at
`session/set_mode` (`acp.runtime_mode_activation._activate_mode_bracketed`, which ends the
session first), on each view name it sends, since that spec is read there and not at the
spawn. A runtime on such a host also checks the session's effective agent before each
`session/new` and `session/load` (`acp.runtime_session_setup._refuse_over_ceiling_start`, on
the name that agent runs under), because a session that names no agent inherits the spawn
agent on a warm runtime, and its spec may have gained a grant since the spawn checked it.
Before the ceiling, the same check refuses handing such a host the AUTHORED name of an
agent two or more user-level specs declare (`fork_refresh.require_launch_resolves_one_file`):
the host would choose the file itself. Differing claimants with no `agent.spec_pins` pin, a
broken pin, or a pin with no skill view built from the pinned file are refused; a skill view,
which the projection builds only from the declared-name resolver's file, passes (see
agent-host-contract.md, "One name, several files"). A binding counts when it records the agent's
name or the file stem kiro-cli is dispatched under its declared name
(`config.loader_snapshots.dispatch_kiro_agent`), and a config load that could not read a
config file whole checks the agent's claimants as if it were bound, because the missing
binding may be this one. So does an agent a Bot ran on before the startup migration
moved it (`mate_config_migration.moved_from_agents`), because a conversation from before
the move keeps the template its own record names; a ledger that cannot be read counts as
naming it. The refusal names the file and the remedy and writes nothing. So the rebuild's pass over shared
templates runs only the capability reconcile (which writes the materialization Crew
owns) and reads no template file.
Kiro Crew's own specs and forks are untouched by any of this: their writers own them.

The start check reads every spec that claims the agent: one whose stem is the name or
that declares it, every JSON claimant when two do, since which one kiro-cli loads is
undefined. That is why it does not resolve through `agent.agent_spec_path`, which prefers a
declared match over a stem match and refuses two declared matches. The exemption for Kiro
Crew's own specs and for forks is per file, not per name: it skips `<name>.json` for an owned
name its installer governs and the file `agent.agent_spec_path` resolves for a fork, and
checks every other file that claims the name. A markdown claimant is skipped, because
kiro-cli does not load the markdown form. Bytes that do not parse as a spec carry no grant
kiro-cli could load. A file the fenced reader refuses (a second hard link, a link count or
path that changed under the read) or one whose read raises refuses the start, since
kiro-cli may read what the check could not; so does a binding or lineage read that raises.

The rebuild still holds for what its shared-template pass does: a capability reconcile that
raised, and a `config.json` or `config.local.json` this load could not read whole (asked of
the load itself, `KiroCrewConfig._base_unreadable` and `_overlay_unreadable`, not of
`degraded_sections`, whose whole-config marker lasts the process). Either is folded into the
rebuild's conductor hold (`_held_out` and `agent._conductor_spec_held`, below), so the
ceiling memo stays behind and the next poll or maintenance wake retries. For an unreadable
config file the pass records the loader's fingerprint of both config files and the
governance answer generation it ran under (`fork_refresh._shared_template_hold_record`), and
the ceiling hook and the maintenance wake skip the rebuild while that answer is current, is
the one the last rebuild derived its grants under (`agent._rebuild_answer_generation`), and a
fresh config load still cannot read a file whole (`fork_refresh.shared_template_hold_unchanged`).
A hold with any other cause is retried as before, because it can clear with nothing on disk
changing: a conductor installer's hold (`agent._conductor_installers_held`), a reconcile that
raised, or a rebuild that raised. The boot, pending and retry warnings name which kind of spec
is held.

A spec no crew is bound to is not checked, whoever wrote it. A template created on the Agent
templates tab and left unbound keeps the grants it was saved with, and a subagent started on
it through `spawn` runs with them. That spawn path is not covered here.

Two details make the generation bound safe rather than merely cheap. The baseline is seeded by
`prime_ceiling_projection` **before the poller starts**, because the first poll can itself
install a new ceiling and a first-call baseline would record that generation and skip the very
rebuild it needed. And the memo advances **only after a confirmed write**: the hook calls
`rebuild_agent_config_reporting()`, which returns `(path, wrote)` from the same single
evaluation that gates the write. A failure still raises through the hook runner, which logs
and moves on — and a **refused** rebuild (an instance the shared-home write guard declines: a
non-default-home or pod instance when the existing shared specs are not pinned to its own
home, or an ephemeral instance — a linked worktree, a temp checkout, a pod — when a shared
spec exists) returns `wrote=False` and holds the
memo the same way, logging the pending projection at WARNING once per generation. So does a
rebuild in which a conductor installer **left its spec on disk unwritten** — because the file
could not be read for a reason that may clear on retry (`conductor_agents._governed_grants`),
or because the installer's write raised and the rebuild logged it rather than propagating it:
that spec's `allowedTools` were not re-derived either, so the installers report whether they
wrote and the rebuild reports the hold through its private `_held_out` out-parameter, which
the hook reads beside `wrote`. The hold is deliberately NOT folded into `wrote=False`:
`kirocrew.json` was written, and the dashboard's default-model applier reads `wrote=False` as
a change that did not land — a held conductor spec would otherwise announce every model
change as failed and retry it forever. An **unreadable** main spec is the third case:
`kirocrew.json` is present but a read still fails after `read_bytes_with_retry` (a Windows
sharing violation that outlasts the retry, `EACCES`/`EPERM`, `EIO`). Writing defaults over it
would erase the user's spec, so the read raises `_AgentSpecUnreadable` and
`_skip_unreadable_main_spec` ends the cycle. The rebuild checks the file before its self-heal
migrations run, and takes the same exit if the load or the alias reconcile inside the write
lock (`mcp_aliases._durable_tool_aliases`, which reports such a file as present, never as
missing) fails later. `kirocrew.json` and the heartbeat and worker specs mirrored from it are
left as they are. The steps that write other files (the service and conductor specs, the fork
refresh, the hook repair) still run, so a moved ceiling still re-filters the forks and the
conductor specs, and a fork refresh that cannot finish still records the failure the fork gate
refuses on. Only a missing file (`FileNotFoundError`) or a read that returns invalid UTF-8 or
JSON (`ValueError`) rebuilds from defaults, and a clean rebuild is the explicit reset that
writes over an unreadable file. A file that was read but is not used as it stands is copied
to `kirocrew.json.damaged` (owner-only, `_set_aside_damaged_main_spec`) before anything is
written over it: one that does not parse or is not a JSON object, and one whose refresh
raises (a wrongly typed `model` or `mcpServers`). When no copy can be made (a spec that is
not a plain file in the agents directory, one the hardened reader refuses, or a copy that
cannot be written) the read raises
`_AgentSpecUnreadable` and the cycle ends as for an unreadable file; `kirocrew setup --clean`
is the reset then. For a refresh that
raises, each top-level field the file has whose type differs from the one
`build_agent_config` gives it (for `tools` and `allowedTools`, a list whatever the default holds, with items that are not names dropped; for `tools` also the scalar `"*"`, kept as `["*"]`) takes the default, every other field is kept and a field the
file leaves out stays out; only when that still cannot be refreshed (a malformed always-on
Kiro Crew server entry, which `managed_mcp` leaves to this fallback on purpose) is the spec
rebuilt from defaults. When the file changes between that copy and the write (a save
or a fix that finished meanwhile), `_carry_concurrent_spec_edits` raises
`_AgentSpecUnreadable` and the rebuild holds rather than writing over it. The skip returns `wrote=False`, reports a hold and sets
`_conductor_spec_held`, so the memo stays pending, the boot baseline stays unseeded, the hourly
maintenance wake retries, the default-model applier reports the change as not landed, and
`kirocrew setup` says the config was left unchanged. It warns once per path and errno, since
the config watcher retries a failed model change every tick, and logs one INFO when a rebuild
writes the file again. For the same reason the sibling steps run on the first skip of an
episode and again only when `governance_answer_generation` has moved since the last pass that
completed with its fork refresh run in-line; a boot rebuild defers that refresh to a thread, so its pass records no generation, and a crew-bound shared template the deferred pass then holds is retried by the next skip. A pass that held a sibling write (an unreadable sibling spec, a held conductor) records its generation and time (`_main_spec_held_pass_at`) and runs again under it only after `HELD_SIBLING_PASS_RETRY_SECS` (30 min) or when the hourly maintenance wake (`retry_held_conductor_specs`) makes it due through `_make_held_sibling_pass_due`, so the config watcher's 2-second retry of a pending model change does not rewrite every sibling spec on each tick. A repeat skip under the same generation otherwise only keeps the flags set. Starts are not gated on the
episode: while the file stays unreadable a start behaves as it would on a host where the
rebuild never ran, and the only change is that the file is no longer overwritten. The open
episode is itself a hold (`_spec_hold_open`): the retry, the profile watch, the ceiling hook and
the boot baseline read the unreadable flag beside `_conductor_spec_held`, and the template-only
skip (`_held_rebuild_would_repeat`) never skips an open episode. A rebuild that wrote the spec
never clears the hold while an overlapping rebuild's skip has the episode open, both flags being
written under one lock. A rebuild closes the episode only if no skip landed since it read the
spec (an episode revision read before the read and compared when it closes), so an older write
never closes a newer episode. The heartbeat and worker specs are derived from the main spec, so a
skip cannot re-derive them; it re-filters their existing grants in place instead
(`_refilter_kept_mirrors`): each spec is read, whatever the current ceiling no longer allows is
dropped from its `allowedTools` and its servers' `autoApprove`, and it is written back. No server is
copied in, and no grant is added. A spec that cannot be re-filtered holds the memo, so the next
rebuild retries. The hourly retry's own warning names the kept file and never
suggests `kirocrew setup --agent-only --clean`, which would write defaults over it. The episode
ends only when an existing rebuild path (the maintenance wake, a config change the watcher
applies, a restart) writes the spec. Either way,
marking the generation synchronised would lose the retry the next poll gives and leave
forbidden auto-approvals on disk for the process lifetime; holding the memo means every later
poll retries and the projection lands the moment the failure or refusal clears. The verdict
comes from inside the rebuild itself, never a separate guard probe, which would race a
concurrent default-home rewrite and record a projection that never landed. An unseeded
baseline rebuilds once rather than skipping — a redundant rewrite costs a file write, a
skipped one costs the tighten. Boot is the one place the hold would otherwise be lost: the
boot rebuild is a bare `rebuild_agent_config()`, and `prime_ceiling_projection` runs after
it, so a conductor spec that rebuild left unwritten still carries the list the *previous*
ceiling wrote while a seeded baseline would say the current generation is projected — and
the hook, skipping an unchanged generation, would never retry it for the process lifetime.
The rebuild therefore records its installers' verdict in a module memo
(`agent._conductor_spec_held`, the last rebuild's `_held_out` kept for the readers that did
not run it), and `prime_ceiling_projection` **seeds nothing while it is set**, logging once
at WARNING: the first poll rebuilds against the unseeded baseline, reports its own hold, and
the memo advances only once every spec is rewritten. A host **without central distribution
has no poll**: `start_refresher` starts nothing unless the active policy names a source and
an interval, the gateway's ceiling there is installed at boot alone (in the gateway,
`set_context` is called by the platform bootstrap and by `apply_ceiling`; nothing watches
`security_policy.json`), and so a local tightening takes effect at the gateway's next boot (a
spawned app backend that runs no boot, on a profile other than standalone, binds it earlier, at
its SDK names' next call: `bootstrap.resolve_context_unbooted`) — and a conductor spec THAT
boot's rebuild
held would keep the previous ceiling's list for the process lifetime, with the hook never
called. `agent.retry_held_conductor_specs` is that host's retry: the gateway's **hourly
maintenance wake** (the loop that already hosts the scratch, work-root and session-dir sweeps
rather than a scheduler of its own) calls it first, off the event loop; it is a no-op unless
the memo is set, otherwise one reporting rebuild, so the memo is rewritten where the four
installers' verdicts settle and clears only when every spec was written — a persistent hold
is retried every wake and warned about each time. The hold itself is reached only after a
**bounded read retry**: the installer attempts a read that failed in the reader's transient
class (a plain `OSError` from the metadata probe or the read) three times, 50 ms and 100 ms
apart (`conductor_agents._TRANSIENT_READ_BACKOFF_SECS`), because the pause costs less than an
hour of the previous ceiling's list; a path shape or bytes that can never be a spec are not
retried, and a failure that outlasts the attempts holds the spec with the attempt count in the
warning.

Inside one rebuild each grant is judged once, not once per spec that lists it
(`spec_rebuild_memo.py`, over `build_reuse.one_rebuild`): a dozen specs
derive from the same base, and each asks `may_skip_gate_now` about the same refs. The answer
is kept only while the ceiling, the profiles, the config files and the watcher's config stand
still. Those inputs are read before the first answer, again before each spec is derived,
governed and written, before each app's agents in the start's pass over the apps, and at each
read of the kept config (`build_reuse.drop_if_moved`), and a move drops every kept answer, so a tightening that lands mid-rebuild reaches every spec
written after it. `test_spec_rebuild_memo.py` holds every such check to every kind of move.
Every spec is filtered in full before it is written, and nothing is kept past the rebuild.
The same block keeps what the rebuild asks about the installed apps (which app owns an MCP
server name, `mcp_sources._app_owned_mcp_keys`, and each app's parsed record and manifest),
each only while the files it came from keep their identity (`build_reuse.reuse_file`,
`once_while_apps_stand`), so an app turned off mid-rebuild is seen at the next ask.

A **governance profile** governs the same lists: the writers ask `may_skip_gate_now`, which
withholds a grant whenever any configured profile could govern the ref, so a profile saved
after the spec was written has to re-derive it exactly as a ceiling move does. These writers
have no session to resolve a profile for; the KAS projection of a spec's `toolsSettings`,
built per session, asks only that session's profiles (below). The memo the
hook compares is therefore `governance_answer_generation()` (ceiling plus profiles), read
after `poll_profiles_fresh` re-stats the profiles directory. Every `rebuild_agent_config`
reads that answer before it derives any grant and publishes it
(`agent._rebuild_answer_generation`) only once it completes; a rebuild that raised (and only that: one
still running does not) sets `agent._rebuild_incomplete` and clears the projection memo under the lock, because such a rebuild may have written grants derived under an older answer before it failed: the seed then leaves the baseline unseeded, and the next poll or watch tick re-projects, whatever a later rebuild's completion does to the flag. Otherwise
`prime_ceiling_projection` seeds the baseline from the published answer: the boot rebuild and the seed are far
apart, and a profile reader between them (a tool-approval check, a dashboard read) re-stats
and publishes an edit, which a seed read at that point would absorb as projected. With no
rebuild recorded, the seed reads the store as it stands, loading it first if nothing has,
because no written grant consulted it. A profile is saved by editing a file, which no
distribution poll observes, and a host without central distribution has no poll at all, so
the gateway runs its own **profile watch**: every `_PROFILE_PROJECTION_POLL_S` (15 s), off
the event loop, `agent.reproject_for_profile_change` re-stats the directory and calls the
hook when the answer differs from the one the memo records. A re-stat that reloads the store to
the snapshot it already holds is not a difference: the profile generation moves only when the
published snapshot differs from the one it replaces (`governance_profiles._publish_snapshot`).
On a fresh data home the directory does not exist at boot and the first sandboxed spawn
creates it empty, so its read-only seal has a target; that reload, a `chmod`, or a rewrite with
the same bytes leaves the answer, and so the watch, alone. Counting that reload as a move would
have the first tick after a fresh start rebuild the agent config for no governance change and
replace the files the sandbox pins under any hook starting in that second
(`test/test_rebuild_keeps_pinned_files.py`). A projection that does not land
(a declined rebuild or a held spec, each of which logs a refusal and an audit event per
attempt) is retried by the watch every `agent._PROFILE_WATCH_RETRY_S` (an hour) rather than
every tick, and one whose rebuild raised after `agent._PROFILE_WATCH_RAISE_RETRY_S` (five
minutes). The hook and the watch run on
different threads, so both hold `agent._REPROJECT_LOCK` across the whole read, rebuild and
record: without it, a rebuild derived under an older answer could finish last and leave its
grants on disk while the memo records the newer answer. The other rebuilds (a dashboard
save, a config change, the maintenance retry) run without that lock, so each one, on
completing, clears the memo when the answer moved since it started
(`agent._invalidate_projection_if_answer_moved`, taken under the lock so it orders after any
projection in flight), and the next poll or watch tick re-projects over its write. The watch starts in its own block
ahead of the seed and `start_refresher`, so a failure in either does not take it down, and
`_shutdown` cancels it beside the refresher, so no re-projection starts into a closing
gateway.

Two MCP server names are never kept by `may_skip_gate`, with or without a ceiling, as a
whole server, one tool or a wildcard: `@workspace` (`session_environment.WORKSPACE_SERVER_NAME`,
a remote workspace's tools, which stand in for the floor-gated built-ins) and every
`@connected-computer-<name>` (`session_environment.CONNECTED_MCP_SERVER_PREFIX`), a local MCP server a
connected computer exposed (providers.md § Connected computers behaviors). Each call on one
acts on a person's own computer, so it always reaches the PreToolUse gate and its approval;
a declined approval means the bridge never writes the call. Any other server name keeps its
answer, including `@computer-use` and any other name that does not start with the whole
prefix. The `@connected-computer-` rule holds only while the `connected_computers` preview
is on, read from the live config snapshot (`_connected_computers_may_run`; no snapshot
keeps the rule): with the preview off no such server is mounted, and a person's own `connected-computer-*` server keeps its
earlier answer.

A builtin can also be governed by a **capability** rather than by its name:
`BUILTIN_TOOL_CAPABILITIES` maps `use_subagent` to `capabilities.spawn`. A capability is not
a `tools` rule, so the name check cannot see it, and an auto-approved spawn raises no
permission request, so the per-spawn check at the gate never runs for it. `may_skip_gate`
therefore also withholds the grant while that capability restricts anything at the level
asked (off, or any scope; an enabled gate with no scopes permits every use). Every writer asks
this one predicate, so the grant is withheld on every backend and channel alike: kiro-cli's
own spec, the KAS wire projection, and the `permissions` block written to disk. With no such
policy nothing changes. On KAS that includes a spec's `toolsSettings.subagent.trustedAgents`,
which travels as a name-scoped `subagent` allow: it goes through the same merge as
an authored allow, so every ref of the sub-agent tool is asked about and one refusal drops
the rule. Its sibling `availableAgents` travels as a `deny` with the listed names in
`exclude`, which only narrows and so travels whatever the ceiling says.

The per-spawn check at the gate runs for a request with a stated target and for one whose
engine or adapter names it its backend's own sub-agent tool, with or without a target
(`hooks.names_subagent_tool`: kiro-cli's `subagent`, KAS's sub-agent `toolId`s, a harness
table's `use_subagent` row). A request with no target cannot be checked against an
`agents` scope, so a scope on the policy or the profile that refuses some agent (a deny list
with entries, or an allow list without `*`) refuses it. With spawning on and no such scope,
`allow: ["*"]` included, it is permitted as before. Claude Code asks about no sub-agent call
by itself, so while the policy, or the profile the session's key and agent resolve to with or
without the app that owns the session, would refuse such a request when it starts, a claude
session's settings carry an `ask` rule for `Agent` and `Task` that brings the call to the gate
(claude-code-provider.md).

The projection is built per session, so the translated merge asks
`may_skip_gate_for_session(session_key, app)` instead of `may_skip_gate_now`, and so does
the spec's own sub-agent allow (`use_subagent` in `allowedTools`, a `subagent` allow in its
`permissions`, `kas_agents._authored_allow_gate`); the spec's other authored allows still
ask `may_skip_gate_now`. The ceiling, `hooks.confirm_tools` and `hooks.auto_deny_tools`
are asked as before. Of the profiles, only those the gate could
resolve for one of that session's calls count
(`governance_profiles.session_profiles_govern`): the one `resolve_active_scope(session_key)`
picks (the surface bind, or the unattended deny-all), every `task` bind (a call's agent may
name any of them), and the `app` bind of the session's governance app. A profile bound to
another surface or another app never judges this session's spawns, so a profile that turns
spawning off for the `subagent` or `cron` surface, or for one app, does not withhold the allow
from an attended dashboard chat; a `subagent:` or `cron:` session, or a chat under that app,
still withholds it. The app is the provider's `owning_app`, handed to its runtime with its session
key (`AcpRuntime(governance_scope=...)`) and down to the projection
(`runtime_session_setup._kas_custom_agents`). An allocation that names no app runs under no
app, which counts no `app` bind, so the projection answers for the gate only when that
`owning_app` is the app the gate judges the session's calls under: a caller that hands its
gate an app names the same app at allocation. A dashboard app slot passes it as `app_name`; a
subagent spawn and an in-process app runner that hands its gate its own app (an app's
`AgentTurnSDK.run`, which every app's agent turn through `ctx.turns` is) pass it as `owning_app`.
Any other session on that process (a subagent on its parent's runtime, a session a pooled
process starts after its claim) and every session of a runtime no provider built (the
background runtime, a review pool) gets the app as not known, which counts every `app`
bind. An unkeyed projection, an unresolved store and a reload between the bind read and the
surface resolution answer as the static writers do; an error withholds. The session-start
notice asks the same predicate with the provider's session key and app
(`spec_keys_without_carrier`). As for every grant the projection records, a profile saved
after the session started does not narrow it.

One grant is made INSIDE the gate rather than by a writer: the KAS `spec-builtin-grant`
row (security.md § KAS spec built-in grant), which approves a built-in the spec granted
after every deny row and governance have judged the real call. It asks
`may_grant_builtin_at_gate(ref, ceiling)` instead of `may_skip_gate`: the same ceiling
question (`_ceiling_has_no_say`), asked of the ceiling and of every configured profile
(`governance_profiles.any_configured_profile_has_say`), minus the floor clause that
refuses `fs_read`/`execute_bash`/... to a static writer because a static grant skips the
floor. The profile half cannot reuse `any_configured_profile_governs`: that asks
`may_skip_gate`, whose floor clause answers for every floor-gated built-in before it
reads the profile, so any profile at all would withhold every such grant. The ceiling is
the one in the gate's own context snapshot, so a ceiling or profile with any opinion on
the tool's scopes keeps the call at the prompt; an unresolved profile store or an error
withholds. The KAS projection asks `may_grant_builtin_at_gate_now` once when it records
the grant; the gate asks again on every call. A spec's `toolsSettings.shell.allowedCommands`
takes the same row and the same question, asked about `execute_bash`: the patterns are
recorded only when it holds, and the row asks it again for every matching command.
One ceiling shape is not an opinion here: a deny-mode `commands` scope whose every
pattern is string-identical to a built-in deny rule (`_commands_only_pin_the_floor`), as
an edition writes when it pins its self-protection rules. The gate force-enables each
such rule in its deny floor, so the deny-rules row has refused a call one names before
this row runs, and the pins say nothing about any other command. Any other pattern beside
them, an allow-mode set or a profile's `commands` scope still withholds the grant. The
static writers (`may_skip_gate`) are unchanged.

What no hook can do is narrow a session **already negotiated**: kiro-cli holds the grants it
was given, and nothing reaches into a running one. That limit has the same shape as an
already-running process keeping its own sandbox — a restart is its only answer, which is also
why *removing* live refresh would not close it. What live refresh plus this hook does close is
every session after the tighten, which without it stayed open indefinitely.

`register_post_install_hook` is the seam. Append-only, like `register_policy_fetcher`, and
deliberately unaware of what it calls — this module must not learn about tailnet or anything
above it, so the gateway registers `tailnet_serve.revoke_if_governance_now_pins_off`,
`origin.withdraw_refused_origins` (an origin in the server's set is asked only when added),
`terminal_lifecycle.end_shells_if_policy_refuses` (a policy that refuses the terminal ends the
shells already open), `credential_redaction.push_switch_moved_by_policy` (a withdrawn
redaction opt-in purges open dashboards) and `agent.reproject_for_ceiling_change` and `bind_refresh.restart_if_bind_refused` (the bind address
is asked only when the server binds) before it starts the poller (`slack/gateway_runtime/service_boot.py`). Hooks run on the refresher thread wherever a poll **confirms** what governs — an install *or*
an `unchanged` result — and best-effort: an exception is logged at ERROR **with a `degraded`
governance incident** and the next hook still runs. The incident is what puts a control the
installed ceiling calls for and the host is not applying onto `security_posture` and the
dashboard, rather than leaving it in a log nobody reads.

It does **not** unwind the install, and that direction is deliberate rather than lazy. Rolling
back would restore the OLD, looser ceiling — strictly less protection than the new one with a
single materialised control stale, since the tightened ceiling still binds every call that
control does not pre-approve. Confirming polls rather than installs alone is what makes the
retry automatic: they are best-effort, so a transient failure (the tailnet daemon busy for one
cycle) would otherwise never be retried — the document does not change, every later poll
returns `unchanged`, and the forbidden control stays materialised until someone restarts the
host. They are cheap and idempotent for it: the tailnet one is a governance evaluation that
returns immediately unless the capability is actually denied, and it asks twice, deliberately.
The first is a **pure read** with no `audit_tool`, because `is_governance_pinned_off`'s own
contract is that auditing a mere inspection appends HMAC-chained SEL rows at a multiple of the
decisions that govern anything. Once there is something to withdraw it asks again **through the
audited seam**, because that is the decision that does something — and an automatic revocation
needs the record more than a human-driven one does: nobody typed it, so the SEL row is the only
place a reviewer can see that the *fleet's policy* took this host off the tailnet. `unpublish`
cannot supply it; withdrawal is deliberately never gated there, so it discards its own
`audit_tool`. One extra evaluation, on the acting path only. The revocation
itself is narrow — it acts only when governance now denies the scope *and* `serve_state`
confirms the handler is ours, so a mapping an operator added by hand is never touched.

**Boot applies the same two gates a refresh does** — the source-migration refusal and
`validate_ceiling` — before it records or caches anything. Otherwise boot would install a
document `refresh_now` refuses, and the refresher would then reject it on every cycle for
the lifetime of the process, logging a rejection forever while the host ran on it. A
refusal here is handled like a parse refusal: salvage from the cache if it can still serve,
else raise. A document read and refused is not an availability failure, so it must not
quietly demote the host onto a lower tier — and it is not cached, so a corrected push is not
shadowed by a poisoned last-known-good.

**A source-less declaration reaches the engine, not just the parser.** Accepting such a block
is only half the job: if `_declared_distribution` discarded it for having no `source`, the
settings would be parsed and thrown away. `on_unavailable` is the one that bites — a fleet that
published `degrade` would silently get the `fail_closed` default and abort startup on the first
outage. It is retained whenever `KIROCREW_POLICY_URL` names the address the settings are for,
and `resolve_distribution` overlays the environment onto it, which is what lets the two
channels combine at all. With no address from either channel the tier stays inert.

**Both guards defer to an environment pin.** `resolve_distribution` lets the environment win
per setting precisely so whatever provisions the host owns the address, and two rules
follow from that. A `distribution` block with settings but no `source` is legitimate when
`KIROCREW_POLICY_URL` supplies one — the ordinary split, where the fleet publishes the cadence
and the staleness bound while the host owns the address — and rejecting it would abort boot on
exactly the configuration the two-channel design intends. And the migration refusal below
only fires when the document's declaration is the one that would actually take effect;
otherwise a canary pinned elsewhere by env would refuse every document the fleet published.

**An unconditional 304 is not success.** `--force` skips the conditional validators
deliberately, so a fetcher that answers "unchanged" anyway has answered nothing — and reporting
that as `unchanged` made `kirocrew policy fetch --force` exit 0 having established nothing, which
is exactly what a config-management run reads as "this host took the change". The loader's own arm
already refused it; the refresh path now does too.

**A live refresh cannot migrate `distribution.source`.** A candidate document that names a
different address is refused rather than installed, because nothing else would notice: the
refresher re-reads the installed ceiling each cycle, so it would start polling the new
address and the migration would look like it worked — until a restart, where the bootstrap
declaration (the environment variable or the placed policy) still names the OLD source and
the cache, recorded against the new one, is discarded by the repoint rule. A fleet that had
retired the old address would then have hosts that run fine and cannot reboot, with nothing
in between to warn them. Migrating a source is a **bootstrap** change: move
`KIROCREW_POLICY_URL` or the placed policy's `distribution.source`, and the new address is
durable at the next boot as well as this one. A document that repeats its own source, or
omits the block, is not a migration and is unaffected.

**A `max_cache_age_secs` the cached document declares for ITSELF is enforced too,
tightest-wins.** The bound is as likely to be set in the published policy as in the
bootstrap declaration — `effective_max_cache_age` already assumes so for the child it
hands the value to — but at boot the resolved `PolicyDistribution` comes from the
environment or a lower tier, so a fleet that set the bound only in its own document had it
applied while the process ran and silently dropped on the next restart: exactly the
restart-during-an-outage case the bound exists for. `_cache_is_too_old` consults both
declarations, and `_cached_max_cache_age` reads the value straight from the cached JSON
because this runs *before* the document has been validated — anything unreadable or not a
positive whole number means "declares no bound of its own", leaving a malformed cache to
be refused by the parse that follows rather than by a staleness pre-check.

It also covers a label passed to code that reports it *elsewhere*, and the split between
the two surfaces is the point. `_audit_policy_signature` puts **which** policy and **why**
in the SEL record — which is on the keystone, so an agent cannot read it — and its
`logger.warning` carries only the state plus a pointer to that record. Neither the label
nor the reason is interpolated into the log line, because the log ring is served by
`GET /api/logs` and the agent's own browser tooling can drive that; the label is whatever
the caller was resolving (for this tier, a URL that may itself be the credential) and the
reason names the issuer the *document* claimed. On top of that,
`parse_distributed_policy` computes one redacted label up front and uses it for the
signature call and for its own error text, so a URL never reaches the audit record either
— rather than teaching the verifier about URLs.

That rule covers **tracebacks, not only messages**: `logger.warning(..., exc_info=True)`
prints the exception's own text, and a parse refusal names the source it refused — which
for a pre-signed URL *is* the credential. So every arm here that logs a
`PlatformCompositionError` logs `_sanitize_detail(str(exc), source)` rather than a
traceback, and the arms that fail before a `dist` exists redact against
`KIROCREW_POLICY_URL` instead. The test reads the FORMATTED traceback rather than
`record.getMessage()`, because the exception text is rendered by the handler — a
message-only assertion would pass while the log ring printed the URL.

**The source URL is emitted nowhere** — not in `RefreshOutcome.detail`, which
`kirocrew policy fetch` prints, and not in a log line either. One rule rather than a
per-surface judgement, because the surfaces are not as separable as they look: the log
ring is served by `GET /api/logs` and rendered in the dashboard, which the agent's own
browser tooling can drive, so "it is only a log line" is not a boundary here. The operator
configured the endpoint and does not need it echoed; the scheme plus the error text is
what diagnoses a failure, and `kirocrew policy source` reports the scheme by design. `_sanitize_detail` also **substitutes the request credential by exact value**, before the
generic pass. `security.redact` recognises credential *shapes*, and
`KIROCREW_POLICY_HEADERS` is deliberately arbitrary — an `X-Fleet-Key` holding an opaque blob
matches no pattern anyone can write, so pattern matching cannot reach it. What makes this
tractable is that the value is not a pattern to us: we sent it, so we can substitute the
string itself, which is strictly stronger than any shape rule for exactly the values at risk.
Values shorter than 8 characters are left alone — not credentials at that length, and
replacing a 1–3 character string would corrupt every message containing those characters.
Longest first, so a value that is a prefix of another does not leave its remainder behind, and
never raising, because a sanitiser that can fail is one that stops sanitising at the worst
moment.

**Every reason this module builds goes through `_sanitize_detail`, not `_redact_source`.**
The difference matters wherever the text includes an exception: `_redact_source` knows only
the *configured* source, while the exception is the ENDPOINT's — an error page, or a proxy
echoing the request back, can carry the `Authorization` header into it, and
`_sanitize_detail` runs `security.redact` over the result as well. Unified even on the arms
that carry no endpoint text, so a later edit that adds some cannot reintroduce the gap. It is
redacted
as a substring (`_redact_source`) rather than by rewording each message, because the
detail is assembled from exceptions raised all over the module and, through the fetcher
seam, from an edition's own transport: a per-message rule is one someone has to remember.
The **hostname alone** is redacted as well as the full URL, since plenty of transport
errors never quote the whole thing — a TLS mismatch says "hostname 'x' doesn't match"
and a DNS failure names the host by itself.

`_sanitize_detail` wraps that in the **shared credential + exfiltration-URL chain**
(`security.redact`), because the source is not the only thing in these messages that
must not be published: a malformed document reaches the text through a parser error, and
`json`'s errors quote the offending bytes — so an endpoint echoing back the request's
`Authorization` header (its own request reflected, a proxy error page) would carry that
credential to both surfaces. Those bytes are not ours, which is why
`platform/policy_distribution_boot.py`, where `_sanitize_detail` lives, is a registered
`_REDACTION_SINKS` entry rather than an allowlisted non-egress use.

`refresh_now()` **never raises**; it returns a `RefreshOutcome` whose `status` is one
of `not_configured` / `unchanged` / `applied` / `rejected` / `unreachable`. Named
states rather than a boolean because the CLI, the viewer and the audit trail all need
to tell "nothing changed" apart from "a push was refused". Only the outcomes that
changed something or failed are audited (`log_governance_decision`, scope
`distribution`) — auditing an unchanged poll would append one HMAC-chained row per
interval per host for a decision that decided nothing — and the record carries the
source's **scheme, not its URL**, because the SEL is readable through surfaces the
agent can reach.

### Signature verification is the same trust root

A fetched document carries `identity.signature` and is verified exactly as a file
tier is, against a trust key in the operator-controlled admission policy — never a
key the fetched document supplies about itself. The opt-in is that policy's
`require_policy_signature`, honoured here like at every other tier; this tier adds no
flag of its own, for the reason above. It is enforced inside
`parse_distributed_policy` as well as at the shared boot gate, so a refused document
never reaches the cache.

**Roll the build before the pin**, the same caveat `updates` carries: the parser fails
closed on an unknown key, so a build predating `distribution` refuses to boot on a
policy that declares one.

### Operator surface

`kirocrew policy source` reports the posture; `kirocrew policy fetch [--force]`
fetches now and applies the result, exiting **non-zero** on a refusal or an
unreachable source so it is usable as a fleet-verification step in a
config-management run. `--force` skips the conditional validators, because a `304`
tells an operator nothing about whether the document they just published reads
correctly. Both inherit the `policy` command's deliberate **non-exposure as an MCP
tool** — it surfaces governance internals the governed subject should not enumerate.

`distribution_posture()` is the read-only projection, carried on
`GET /api/governance/policy` as its `distribution` key (in **both** literals — the
fail-safe branch needs its own, since the frontend reads the key unconditionally).
It reports the source's **scheme and never its URL**, and every value is a number, a
boolean, or a machine-readable enum (`error_code`, `last_refresh_status`) so no
English ships in a JSON body. A fetcher's exception message appears nowhere: it is
prose, and it routinely embeds the endpoint. It reads only the parsed pins, the
on-disk cache and the refresher's in-memory record — **never the network**, because
that GET is browser-triggerable and repolled every 30 seconds. It reads the cache's
metadata only (`read_cache_meta`, which `stat`s the document rather than reading it),
so an open Security tab does not re-read a document of up to `MAX_POLICY_BYTES` every
half minute. The handler's own fail-safe returns an `error_code` rather than a bare
`configured: false`, because the viewer renders the block on
`configured || error_code` and a bare false would hide the row — showing the
reassuring "no enterprise policy in effect" card on a centrally-governed host, the
exact confusion this field exists to remove.

### Bounded re-fetching, and the credential

`load_security_policy` is re-run **per app callback** by `mcp_gateway/app_call.py`, so
the tier bounds itself rather than trusting each caller's discipline: a cache younger
than `_fetch_window` (the fleet's interval, else `MIN_REFRESH_INTERVAL_SECS`)
short-circuits without a fetch, and `_claim_fetch_slot` records the **attempt** so a
down endpoint is not retried by every caller. Numeric settings are additionally required
to be **finite** on both channels: NaN parses as a JSON number and every comparison
against it is false, so it would slip past the range and whole-number checks and raise an
uncaught `ValueError` at `int()` instead of a validation error. `refresh_now` — the CLI and the poller —
bypasses the window, because an operator asking for a fetch should get one.

Every `KIROCREW_POLICY_*` variable is on `sandbox._AGENT_DENIED_ENV_KEYS` — not just
the header. `KIROCREW_POLICY_HEADERS` is a live bearer credential, and with it an agent
could read the document the keystone exists to keep it from reading on disk;
`KIROCREW_POLICY_URL` is credential-bearing in its own right whenever the fleet uses a
pre-signed object URL, and even unsigned it names the control plane that the SEL, the
viewer and `RefreshOutcome.detail` all deliberately withhold.

They are listed as **concrete names, not a `KIROCREW_POLICY_` prefix**, because that
list has consumers with different matching rules: the spawn scrubs use `startswith`,
and `cron_script._clean_cron_env` drops the exact `_CRON_ENV_DENY` names plus any name
that starts with a trailing-underscore entry (`JIRA_TOKEN_`, the per-host Jira tokens),
but the other readers of `_CRON_ENV_DENY` test exact membership (the script cron's MCP
spec `env` overlay in any case on Windows, through `platform_compat.env_key_allowed`)
and `mcp_cron` builds `\b`-anchored regexes from it — so a prefix entry silently
matches nothing there. A
test pins the list against `POLICY_DISTRIBUTION_ENV_VARS` (which owns the set) and
separately drives `_clean_cron_env` to prove the cron scrub really drops them.

`apps/backend.py`, the shared ACP launch tail, managed MCP entries, and the script-cron launcher put child processes in **cache-only mode** (`KIROCREW_POLICY_CACHE_ONLY`)
rather than forwarding the source at all. That resolves a real tension instead of picking
a side: forwarding the settings would hand arbitrary third-party code the fleet's control
plane (the header is a live token, and a pre-signed URL is itself the credential), while
forwarding nothing would drop the child to a lower policy tier — a looser ceiling for
exactly the code that most needs one. In cache-only mode the child needs neither, because
the gateway has already written the last-known-good cache: the cache IS the
administrator's ceiling, and the child adopts it with no URL, no token and no network.
Both markers are on `_AGENT_DENIED_ENV_KEYS`, so a `sandbox.min_level` floor that raises an app
backend to the cc or strict tier would scrub them; the backend therefore also carries
them as assignments to a trusted absolute `env` ahead of its argv
(`mcp_discovery_probe._with_post_scrub_markers`), which apply after that scrub.
The recorded-source check is skipped in that mode, which is sound rather than a
relaxation — there is one cache, the parent wrote it, and the parent applied the repoint
rule when it did. Only `max_cache_age_secs` rides along, because it is the one setting
that decides whether the cached copy is still an acceptable answer — and it is forwarded as
the **effective** value (`effective_max_cache_age()`), not the raw environment variable,
since a fleet is as likely to declare the bound in the published document and reading only
the env would leave the child with no bound at all. In that mode an absent, stale or unusable cache **fails closed**, and the flag is set
only when the gateway's own ceiling came from this tier (`central_ceiling_installed()`).
The two go together: the flag then means "there is a fleet ceiling to inherit", so an
absent cache is not "this host has no central policy" but "the parent had one and could
not pass it on" — which a successful fetch with a failed cache *write* produces. Falling
through there would start arbitrary third-party code under a local or absent ceiling on a
governed host, silently. Gating on the predicate rather than on the variables being set is
what keeps the converse right: a gateway that itself degraded has nothing to pass on, and
flagging that child would refuse to start an app on a host running perfectly well.

`KIROCREW_POLICY_CACHE_ONLY` is also in the tier's **entry** condition in
`load_security_policy`: such a child has no source by design, so gating entry on one would
skip the tier and drop it to a local ceiling — the failure cache-only mode exists to
prevent. The policy parser also permits a source-less `distribution` declaration in this
mode: the child inherits the gateway's verified cache and never starts its own fetch.

### Sandboxed processes in an LTS build

An LTS build always enters the central tier, and that includes a Kiro Crew MCP server kiro-cli starts inside the agent sandbox (`mcp_entry.slim_server` → `boot_platform`). That process cannot reach the Kiro sign-in, so it can never fetch. It runs in cache-only mode instead, with no flag:

| Part | Behaviour | Where |
|---|---|---|
| Child | `cache_only()` is true for any LTS process the sandbox launcher started, so it resolves the ceiling through `_load_cache_only`: no fetch, no sign-in, and a refusal when the cache is missing, torn, for another source, unusable or past the staleness bound. `refresh_now` returns rejected without fetching. | `policy_distribution_source.cache_only` |
| Marker | "Started by the launcher" is `KIROCREW_SANDBOX_ACTIVE`. `cli.main` and `mcp_entry` drop it at start, so they note it first. It picks where the ceiling comes from, never whether one applies: a child that clears it tries to fetch, which the sandbox denies. | `sandbox_launch_mark` |
| Sandbox | Every sandboxed spawn of an LTS build lifts `policy_cache` the way an app backend's spawn does, and the plan keeps a lifted cache read-only (`sandbox_plan.is_policy_cache_dir`). The vault, `kas` and every other credential path stay hidden. `policy_cache` is pre-created, so its seal has a target before the first fetch. | `sandbox_tiers.enterprise_policy_cache_view`, `sandbox_wrap.wrap_argv` |

The cache holds no credential: `policy.json` is the document the agent is already governed by, `policy.meta.json` carries a digest of the build's fixed source plus the fetch validators, and `policy.lock` is empty. A long-running child keeps the ceiling it booted with until its session restarts; an app backend that runs no boot on a profile other than standalone instead recomposes at its next SDK call after the cache document changed (`bootstrap.resolve_context_unbooted`), and a cache-only app backend on the standalone profile reloads its governance alone the same way, with `load_security_policy()` and none of boot's gates. A backend spawned while the gateway's ceiling came from a local tier is not cache-only and keeps its first ceiling until it restarts. An oss build is unchanged: the cache stays hidden and nothing is cache-only without the flag.

## Policy authenticity (`identity.signature`)

Without a signature check, a policy's integrity rests entirely on **filesystem
permissions** — adequate for the single-user host that owns its own ceiling, but
not for a managed fleet where the operator is not the local user and the local
user can edit the file. `load_security_policy` therefore verifies an optional
detached `identity.signature`, mirroring `admission._signature_valid` rather than
inventing a second scheme.

| Piece | Where | Notes |
|---|---|---|
| Canonical payload | `policy_signing_payload()` | Routes through `admission.canonical_signing_bytes` — the **same** sorted-keys/compact-separators/UTF-8 canonicalization `PluginManifest.signing_payload` uses, so the two trust roots cannot drift |
| Primitive | `admission.ed25519_verify` / `admission.hmac_signature` | Ed25519 when the issuer has a public key; otherwise HMAC-SHA256 + `hmac.compare_digest`. `ed25519_verify` never raises: malformed base64, wrong length (32-byte key, 64-byte signature) or a missing `cryptography` wheel is one `False` |
| Trust key | admission policy `trust_public_keys[<issuer>]` (base64 Ed25519 public key), else `trust_keys[<issuer>]` (shared secret) | The **existing** operator-controlled trust root, read once per verification. An issuer **named** in `trust_public_keys` is verified with Ed25519 alone and **never** falls back to its `trust_keys` secret, even when its value is `null`, empty or not base64: such an entry is kept (as `""`) rather than dropped, so a migration placeholder makes every policy from that issuer `unverified` (refused under `require_policy_signature`) instead of silently re-enabling HMAC |
| Opt-in | admission policy `require_policy_signature` | Separate from the plugin-facing `require_signature` |
| Verdict | `GovernanceCeiling.signature_state` | `verified` / `unverified` / `unsigned` / `unchecked` |

**Coverage** is the whole document minus `identity.signature` (a signature cannot
cover itself). `identity.issuer` **is** covered, so a validly-signed policy cannot
be re-labelled as issued by someone else. Signing the raw document rather than a
projection of the parsed ceiling is deliberate: it covers keys *this build does
not know* — a companion-registered scope, a future schema addition — so removing
or editing one is still detected, and it keeps the payload scope-name-agnostic
(adding a scope stays a `SCOPE_CATALOG` data change). Because coverage is
byte-canonical over the *parsed* JSON, re-indenting or reordering keys does not
break a signature while changing any value or key does.

**Why the trust key comes from the admission policy** and not from
`security_policy.json` itself: a document must not be the authority on whether it
has to be authentic. A `require_signature` flag inside the security policy would
be self-referential — an attacker rewriting the policy would simply clear it. The
admission policy is already this package's fleet-controlled trust root, already
carries `trust_keys`, and is already on the `is_sensitive_path` keystone, so the
governance trust root inherits every protection the plugin trust root has.
`_policy_trust_settings()` reads through **`admission.read_policy_trust_root()`**,
a deliberately side-effect-free reader — *not* `load_admission_policy`, which
records the dashboard admission posture and emits a **critical**
`governance_degraded` SEL on an absent policy. That is correct once per process at
boot and wrong here, because `gatewayd` re-loads the security policy **per app
call** (`mcp_gateway/app_call.py`), so reusing the audited loader would flip the
governance indicator to degraded and append a critical audit record on every app
call. It never raises, and on an absent/unreadable admission policy it yields no
keys and a `False` opt-in: an admission-policy problem is already handled loudly
and fail-closed in admission's own domain, and it must not additionally make the
security ceiling unloadable through a second path.

**Advisory by default, fail-closed on opt-in.** With `require_policy_signature`
unset (the default, and the seeded value), an unsigned or unverifiable policy
still loads and still governs — every existing standalone install and every
existing policy file keeps working unchanged, with no key to provision. This is
the compatibility contract: verification adds *reporting*, not a new way for a
working install to stop booting. With the flag set, a non-`verified` verdict
raises `PlatformCompositionError` and **aborts boot** (plus a `failed_closed`
governance-health mark), matching the module's existing fail-closed discipline for
a wrong version, a missing `boot` object, or an unknown governed key.

**Every tier's document is checked; the gate judges the final ceiling.** All four
documents — the fetched document, the env path, the companion bundle and the operator
home file — are verified as they are read, and each parsed
ceiling carries its own `signature_state`. Enforcement is a separate step:
`assert_policy_signature_satisfied` runs once on the **final composed ceiling**, whose
`signature_state` is the **authority's** (`_intersect_ceilings` keeps everything outside
`controls` with the authority). So a subordinate that only tightens is composed in
without its own signature having to verify; what must verify is the document that
governs. When `require_policy_signature` is OFF (the default, and what the `amazon`
edition ships) the verdict is advisory and an unsigned policy still governs, so existing
installs keep working with no key to provision. When it is ON, the final ceiling must
carry a verifying signature or boot aborts.

The companion-bundled tier is **not** exempt: the plugin-admission manifest
signature covers only the manifest fields (`name` / `publisher` / `version` /
`capabilities` — see `admission.PluginManifest.signing_payload`), **not** the bytes
of the packaged `security_policy.json`. So "covered by admission" never actually
protected the resource — a tampered bundled policy would have loaded unchecked. An
edition that opts into `require_policy_signature` therefore signs its bundled policy
like any other governed tier.

And a **missing** policy does not satisfy the requirement: with
`require_policy_signature` ON and no policy present at any tier, boot aborts rather
than returning an ungoverned host — otherwise a mandated-signature fleet that lost
or never shipped its policy file would silently run with no ceiling at all, the
exact failure the flag exists to prevent.

**Load computes the verdict; one gate enforces it.** `_verify_policy_signature`
records each tier's `signature_state` as it loads, and never raises.
`assert_policy_signature_satisfied` is the single enforcement point, called by boot
on the **final composed context** alongside the other governance floor gates. It
rejects both failure shapes: a surviving ceiling whose state is not `verified`, and
no ceiling at all.

The split is what makes tier precedence work. `load_security_policy` composes
central → subordinate (env / companion bundle / operator home) and runs
more than once per boot with different arguments — the core calls it with no `bundled_loader`, a companion
edition re-invokes it with one. A raise inside the loader fires on whichever tier
that particular pass happened to reach, so an enterprise host with an unsigned home
file and a correctly signed companion bundle aborted on the *lower-precedence* tier
the core's pass fell through to, even though the bundle is what the final ceiling
comes from. Only the composed result knows which tier won, so only the composed
result can be judged.

`gatewayd`'s per-app-call reload calls the gate too, on the ceiling that reload
produced, so a policy tampered with *after* boot cannot widen an app callback — boot
verified the original bytes, which says nothing about what the reload just read.

**Residual gap — absence is not decidable in `gatewayd`.** That gate is applied only
when the reload returns a ceiling. The daemon is not the composition process: it
never runs `boot_platform`, so it loads with no `bundled_loader` and cannot see a
companion-bundled ceiling. `None` there is the *normal* result on a bundle-only
enterprise host, not evidence the policy is gone, so refusing on it would deny every
app callback. Deletion is therefore caught at boot but not mid-session; closing that
means handing `gatewayd` the composed ceiling instead of re-reading the file, which
is pre-existing behavior and a separate change.

**A broken trust root reads as no opt-in, on purpose.** An admission file that is
absent, unreadable, or not a JSON object leaves verification advisory rather than
failing closed. That is not a gap: an attacker who can write `admission_policy.json`
is outside this threat model (see below) and would simply set the flag to `false`,
which parses fine — so fail-closing on a *malformed* file would catch only a clumsy
variant of an attack the design already concedes, while turning a non-atomic fleet
push or a hand-edit typo into an unbootable host. Corruption there is a reliability
event: it is logged at WARNING, plugin admission independently fails closed on the
same file, and `kirocrew doctor` reports it. Distinct from a broken FILE: a
well-formed trust root whose `require_policy_signature` is present but not a
real JSON boolean (explicit `null`, `"false"`, `0`) reads fail-closed as
opted-IN — both the enforcement gate and the key store route through the one
strict `admission.AdmissionPolicy.from_dict` reader.


**Threat model.** This detects **offline / at-rest tampering and substitution** of
a policy file by anyone without the issuer's key: a widened ceiling, a stripped
scope, a swapped file, a policy re-labelled to a different issuer. It does **not**
defend against an attacker who holds the trust key, and it is **not** a
confinement boundary for a local process running as the operator — such a process
can edit the admission policy (clearing the opt-in) as easily as the security
policy. The `is_sensitive_path` keystone remains the control that stops the
*agent* from reaching either file; signing is what makes a fleet-pushed ceiling
tamper-**evident** to the host that loads it. Symmetric HMAC also means the
verifier holds a secret capable of *producing* signatures, so anyone who can read
`trust_keys` can mint a document that verifies. `trust_public_keys` removes that:
the host holds only the public half, the private half never sits on a managed
host, and because a public key disables the issuer's symmetric fallback, provisioning
it is what stops an HMAC forgery from verifying. To stop accepting an issuer's
symmetric proof without provisioning a public key, delete its `trust_keys` entry.

`kirocrew policy show` prints the verdict verbatim
(`GovernanceCeiling.signature_summary()`) so an operator can tell an established
issuer from a decorative one, never a bare `issuer` that no check
has established.

## Boot composition

`build_default_context` (the single chokepoint backing both a real boot and the
lazy `current_context` default) calls `load_security_policy()` and stores the
result in the frozen `PlatformContext.governance` field. `CONTRACT_VERSION`
stays **1** (pinned pre-launch — the companion rebuilds in lockstep, so the
mismatch guard always compares `1 == 1`; see `platform-context.md`). Every
enforcement chokepoint reads `current_context().governance`.

## Self-protection (the keystone)

Under *"secure by default, not by mandate"* there is **no compiled-in floor** —
the entire posture is operator-editable. The only invariant is the
**agent-vs-operator split**: the agent cannot edit the policy/profile files.
This is enforced by adding them to `security._SENSITIVE_HOME_DIRS`
(`~/.kiro/crew/security_policy.json`, `~/.kiro/crew/profiles`,
`~/.kiro/crew/admission_policy.json`) — `is_sensitive_path` is the shared
read+write gate across every surface. The file `KIROCREW_SECURITY_POLICY` or
`KIROCREW_ADMISSION_POLICY` names, read as its loader reads it, is fenced with the
home leaf it replaces (`security._POLICY_FILE_ENVS`): the read and write gates cover
its resolved path, a missing file included, while every folder on the loader's own
spelling exists and the value names no folder; while that spelling reaches an existing
regular file (a missing name, a folder, or a `..` the kernel cannot walk, is left out
until a later start finds a file there), an enforced
harness's credential mask covers that path too, and the native sandbox seals it
read-only as the loader spells it and resolved, as a file in the person's own folder:
the entries on its path as written are guarded against rename, and an operator write
exception that holds it stays writable around the seal.
`assert_governance_paths_protected()` is a boot integrity check that fails closed
if a refactor ever drops a home leaf or a variable from those tables.

**`~/.kiro/agents/*.json` and `~/.kiro/settings/mcp.json` are on the WRITE-ONLY
tier of the file-tool floor, and the shell route is open** — the split is
worth stating here because it bounds what the ceiling can claim. Both leaves are in
`_WRITE_PROTECTED_HOME_PATHS`, so `is_sensitive_write_path` refuses an agent
file-edit write to either at every spelling, including the `KIRO_HOME` relocation
and a `$HOME` symlinked further down the path; `is_sensitive_path` still answers
`False` for both, because the gateway's own readers need them. What remains
unfenced is `echo x > ~/.kiro/agents/kirocrew.json`:
`is_sensitive_bash_command` does not match sensitive PATHS in command text — a
documented design choice — so the shell route rests on the OS sandbox, which seals
the agents dir. The registry leaf gets no seal, by maintainer decision: an
`autoApprove` written there is honoured whoever wrote it, until the owner turns
`mcp.honour_auto_approve` off ([security](security.md), "kiro-cli's MCP registry").
kiro-cli's permission rule files (`permissions.yaml` / `permissions.json` under
`~/.kiro/settings` and `~/.kiro/workspace-roots`) join the same tier only when the owner
turns `mcp.protect_kiro_permission_rules` on; it is off by default ([security](security.md),
"kiro-cli's tool auto-approve rules"). The owner changes both keys in Settings → Security →
Safety switches, whose owner-gated route audits each change before it is written
([security](security.md), "Owner's MCP safety switches").

**The Bot folder `~/.kiro/mates/agents` and its state files beside it** (`owners.json`, `revoked-approvals.json`, `tool-access.json`, `migrated.json`) sit on the same write-only tier, also under `KIRO_HOME`. Only gateway handlers write them, directly rather than through the tool gate, so the agent's file-edit tools are refused and reads are unchanged.

**Every other harness's own permission files sit on the same write-only tier**, listed per harness in `agent_sdk.native_allow_stores.NATIVE_ALLOW_STORES`: claude `~/.claude/settings*.json`, `~/.claude.json` and `~/.claude/plugins/`, goose `permission.yaml` and `config.yaml` (in `~/.config/goose`, and on Windows in `%APPDATA%\Block\goose\config`), opencode's global config and its `plugin/`, `plugins/`, `tool/` and `tools/` directories, MiMo Code's global config (`~/.config/mimocode/`; its other relocation, `MIMOCODE_HOME`, is refused at the launch), codex `config.toml`, pi `settings.json`, `extensions/`, `models.json` and `mcp.json`, copilot `mcp-config.json` and `installed-plugins/` (its `config.json`, which carries its permission settings, is already refused both ways as its credential leaf), each also at its harness's own home variable (`GOOSE_PATH_ROOT`, `XDG_CONFIG_HOME`, `APPDATA`, `CLAUDE_CONFIG_DIR` / `CLAUDE_HOME`, `CODEX_HOME`, `PI_CODING_AGENT_DIR`, `COPILOT_HOME`) and through a symlinked config dir, plus a project's own harness config in any directory (`PROJECT_ALLOW_STORES`): `.claude/settings*.json`, codex's `.codex/config.toml`, opencode's `opencode.json` / `opencode.jsonc` and everything under `.opencode/`, MiMo Code's `mimocode.json` / `mimocode.jsonc` and everything under `.mimocode/` (the home directory's own `.mimocode/` included), and pi's `.pi/settings.json`, `.pi/mcp.json` and everything under `.pi/extensions/`; on Windows every store above, home and project, also when a name in its path ends in dots or spaces. goose reads no project file of this kind, and copilot's are not listed: a Copilot session is refused outright where one exists (`acp/harness/copilot.py`). `agent.env` refuses each of those home variables, so a store cannot move for the harness child alone. Only the agent's file-edit tools are refused; a shell write to these files is not fenced yet. `test/test_native_allow_stores.py` fails when a harness has neither a row nor a stated reason.

That residual matters for the same reason the whole gap did. Since
`hooks.on_tool_call` runs **only** from the `EVENT_PERMISSION_REQUEST` branch (the
`EVENT_TOOL_CALL` branch is documented informational-only — "the tool is already
running (auto-approved by kiro-cli). Hook results cannot block execution"), an
agent that writes itself into `allowedTools` makes kiro-cli stop sending
permission requests and **Plane A never runs at all** for that tool. This affects
every governed capability, not just computer use. So a capability whose only
enforcement is Plane A can still be skipped by a shell-capable agent, though not
by its file tools. Computer use does not
rely on either plane — its governance key, `capabilities.computer_use`, is read at the
keystone enable (`enable_state.is_enabled`), not at either plane, and the enable
rests on being agent-unwritable. The separate `capabilities.keep_screen_awake` key
governs only the screen hold (see below). See [computer-use.md](computer-use.md) → "Known limitations".

## Profile resolution + binding

A profile binds to a `surface` (cron/slack/dashboard/subagent/…), an `app` slug,
or a `task` id. `resolve_active_scope(session_key, agent, app)` resolves the
active profile, classifying the session key via `sel._infer_source` (the single
canonical taxonomy parser — never re-implemented). Resolution is:

- **app bind → task/agent bind → surface bind** (most specific first).
- No bound profile on an **attended/proven** surface → `None` (policy alone).
- No bound profile on an **unattended + unproven** surface → `deny_all_profile`
  (fail-closed, never a permissive fall-through), mirroring the dashboard
  `api_session_tool_policy` precedent.

`resolve_task_bound_profile(agent)` reads only the `task` bind for one agent,
with no app or surface fallback (an unloaded store denies). A caller that already
resolved the active profile uses it to narrow that by a second agent's own
profile without re-applying the surface default; its callers are a Bot stub's
app callback (`mcp_gateway/app_call.py`) and a workflow step's tool gate
(`kas_workflows/policy.py`); the messaging, browse and memory-writes asks below also
call it, to find the agents that have a `task` profile.

`capabilities.messaging` at the gateway's send and edit routes combines the two
differently. The first ask resolves the caller's app or surface profile as above;
then each agent the caller's key runs as that has a `task` profile is asked again
under that profile alone, with no `app`, so an app's own profile does not answer
for it (`channel_delivery._vet_caller_messaging`). Both must permit, so an
agent's task profile can turn messaging off for that agent but cannot turn it on
where the surface or app profile turns it off. The agent comes from the gateway:
`_spawning_agents` for a `subagent:` or `cron:` key, else the agent of the open tab
whose turns run on the key (`_displaying_slot`). A key with neither, such as a Slack
thread's with no tab open, gets no second ask. `capabilities.browse` at the start of
every browser op (`browser_ops.run_browser_op`) asks the same agents the same way
(`browser_harness.governance.agents_deny_browse`, fail-closed like every gateway
browse check); a refusal there ends that op only, and the browser goes on serving other
chats. `capabilities.memory_writes` at `POST` and `PATCH /api/lessons` and at
`pinned_memory`'s `remember_and_pin` asks the same agents the same way
(`cron_lesson_agent_profile._agent_memory_writes_refusal`, 403 `policy_denied`),
degrading like the tool's own ask; a person's own write (the Memory page's or the CLI's
`dashboard:ui` key) is not asked. `capabilities.cron` at `cron_add` and a chat's
`schedule` asks the same agents after the surface profile
(`mcp_cron_vet._vet_cron_capability_governance`): `api_cron_tools` stamps them on the
tool call (`cron_creator_agents.creating_agents`: a session no tab or run names, such as a workflow
step or a thread, names both its live template and its selected Bot). A terminal chat uses
its execution record's selection even without a gateway. The job stores the agents it asked
(`creator_agents`); kept pauses can join only with the same creators. Each bound agent's
permit or denial has its own SEL row. Every fire asks each recorded
agent's `task` profile again, keyed `cron:<job>`, so turning cron off for an agent also
stops the jobs it made. A job an earlier build made records no agent, and `kirocrew cron
add`, the Schedule page and an app's `ctx.cron` create jobs for no agent. A terminal chat
with no execution record of its own (an agent template, or a Bot on the shared store) is asked
by its surface alone, for all four of these switches (messaging, browse, memory writes and cron).

`capabilities.script_hooks` (the gate and its `events`, `hooks` and `commands` lists) is asked for the agent the hook belongs to, not the session's. `hook_event_governance.hook_agent` reads it from an agent spec's own hook (`spec_origin` `user` or `project`, id `spec:<agent>:<Event>:<n>`), so a sub-agent's hook names the sub-agent on its parent's key too. A Hooks-page hook, a hook file's hook, and a `hooks.json` entry copying that id shape belong to no agent and are judged by the surface profile alone.

`deciding_agents(agent, spec_origin)` names the profiles a check asks, and any refusal refuses (RFC `rfc-task-profile-script-hooks`, option C). A `task` profile that does not name the row says nothing: the surface, or the deny-all an unattended surface resolves without one, decides. One that names it answers in place of the surface, widening or narrowing, for a `user`-origin spec's hook (skills-only included) while the seal holds, since `spec_hooks._user_dir_origin` trusts the seal. `user_specs_sealed` holds when the host is not Windows, `agent.sandbox` is not `off` after the `sandbox.min_level` clamp, a backend is present, the agents tree is not reached through a link the ledger's writer refuses (`host_import_ledger.agents_dir_linked`, which also keeps `spec_imports` from staging a record there), and `sandbox_wrap.sealed_since` is set. That is this process's start, held in memory, and `None` once an unsealed spawn, here or in another process (the sticky `.sandbox-unsealed` marker in the agents tree, not written on Windows; a cron launch has its spawn shim write it once it starts, before the job runs), may write. An unread setting or an error reads as unsealed. A `user` hook also widens only while the spec file it was read from, not a link, has a `ctime` past `sealed_since` and is unchanged since the `agent_discovery.agents_dir_revision` taken before that read, an entry pinned on its bytes while young hashed again through the hardened reader once only its metadata pins it; when another entry changed, the agent is resolved again and must still read that file (`hook_origin`, resolved off the event loop). A spec Crew writes from another source, an app's copy, a fork, or a rewrite of a spec not saved since `sealed_since`, is stamped in the host-import record (`host_import_ledger.crew_written`, also inside `_atomic_json_write`), and reads as unknown history, so it only narrows, until its `ctime` passes that stamp by more than a second. Every other hook is asked with no agent and then under the `task` profile, so it can only be narrowed. The policy ceiling and the LTS lock bound every answer.

`run_script_hook`, the skills-only path in `ScriptHookStore.fire`, KAS's `executeHook` gates and the sub-agent hook projection (`kas_target_hooks._policy_permitted`) all ask with the same agent and origin. The projection asks a task-profile-decided hook's event too; a surface-decided entry covers a task-profile-decided one, or the reverse, only when each passes its own event check (`kas_target_hooks._covers`). A projection builds and compares its records under one profile snapshot and one spec revision taken before it reads a spec (`kas_target_hooks.one_profile_snapshot`). One hook decision reads one profile snapshot across its checks and worker hops (`HookDecision`, `governance_profiles.profile_pin`); a store unloaded at its first read stays unloaded, which denies. The heartbeat pre-check and the host-wide kiro-cli hook materialization ask with no agent: their hooks belong to none. A copy of a hook folded into another so the command runs once (`ScriptHook.joined`: a second agent's spec or a hook file declaring the same event, command and matcher) is judged as its own too, and any refusal refuses. The audit rows of these checks name the agent.

**`identity_proven` is true for ANY non-empty session key**, so an unattended
surface that *does* carry a key — `cron:<job>`, `subagent:<id>`, `taskrunner` —
resolves to `None` (policy-ceiling-only), **not** `deny_all_profile`; only `_bg`
and `_hb` fall to deny-all. That is correct for every scope that remains.

**Unattended turns at the PreToolUse gate.** A cron turn hands
`stream_and_collect` its own `cron:<job>` session key and the agent's alias or
crew record name (each step's alias on an `agent_sequence`), the name a chat turn
on that agent hands the gate, so the gate resolves that session's profile the
same way it does for a chat turn, including a `task` bind on that name. A
schedule whose capture selected a member runs as that member, so its gate name
is the member's own live alias (the record `member_config_for_id` finds for the
captured `member_id`, the one dispatch resolves through, else the captured
`selection_name`), even when the job's `agent` names a template or another
member; the job's `agent` is the gate name only for a capture that selected no
member. The template the alias collapses to is used only to acquire the session
and build the message. Cron, heartbeat and
Slack-thread nudge turns pass `stream_and_collect(unattended=True)`. A
sub-agent's report turn in its parent's channel or `cron:` session
(`_inject_with_retry`) hands the gate the parent's session key, so the profile
bound to the parent's surface judges it, the same identity the spawn gate gives
that turn's spawns. It also hands the gate the agent the child recorded when it
registered while a cron turn streamed on its parent key; a `task` profile bound
to that name then judges the turn in place of the surface profile, as on the
cron turn itself. A child that registered with no noted turn names none, and a
wave's flush-only record names the agent a held member of its wave recorded. It
passes the marker only under the opt-in below. A
structured monitor wake runs its gate call under the same marker on every
surface: `build_tool_gate(unattended=True)` for a Slack thread and for a
messaging channel's `drive_turn` with a `MonitorWake`, and the wrapped gate call
in the dashboard's `_run_chat(_directive_self_wake=True)`. The marker is
`hooks.unattended_turn`, a ContextVar scoped to the one gate consultation. When the governance tier's own evaluation raises,
`_governance_denial` records it through `audit_governance_degraded` (failed
closed on an unattended turn, failed open otherwise, with the traceback logged)
and then refuses the call on an unattended turn; on an attended turn it keeps
"no governance opinion", so a transient fault never refuses an ordinary user
action.

A native workflow step (both executors, `workflows/agent_exec.build_agent_fn` and
`workflows/agent_pool._run_step`) and a sub-agent's report injected into a parent's
session that no dashboard tab shows (`slack/gateway_runtime/runtime_charge._inject_with_retry`;
a report routed to an open tab runs as that tab's own turn) also run with
`AUTO_APPROVE` and nobody approving their calls, but pass the marker only under the
opt-in `hooks.fail_closed_unattended` (off by default; `unattended_fail_closed.py`,
read on each turn, so a saved change applies to the next one). With it off, a governance
evaluation that raises on such a turn keeps "no governance opinion", as on an attended
turn; with it on, `stream_and_collect(unattended=True)` refuses the call and the
degrade audit records it failed closed. A Kiro Agent workflow step needs no switch:
`kas_workflows/policy._gate_refusal` always judges under the marker.

There is no feature-local unattended refusal in `computer_use.gate` and no shipped
`cu-off` profile bound to the unattended surfaces. Computer use has
only the on/off `capabilities.computer_use` row (see below) — no per-surface row, no
unattended-surface rule, and no shipped profile of that name — so cron, subagent,
taskrunner, webhook, workflow and channel sessions all drive the desktop once the
operator has flipped the keystone. That is the product decision recorded in
[computer-use.md](computer-use.md); the containment is the keystone the agent cannot
write plus the SEL audit trail, not a surface ceiling. Do not re-document the refusal
without re-implementing it.

**`host` surface (in-process host actions).** A governance check that is not
driven by a user-facing surface — app activation
(`apps.manager._app_activation_denied`), Slack workspace admission
(`slack.enterprise`), transport startup
(`slack.gateway._channel_transport_permitted`), and the selectable-ACP-harness
narrowing (`agent_backend_governance.narrow_selectable_backends`) — runs under
the `_host` sentinel session key, which classifies to surface `host`. Operators can bind a
`surface:host` profile to narrow these on top of the policy ceiling (e.g. an
`apps` allowlist that further restricts which apps may activate, or a `channels`
allowlist that narrows which transports may connect below what the ceiling
permits). These callers pass the `_host` sentinel session key, which classifies to
surface `host`, so a `surface:slack` profile does not govern host-side app
activation or transport startup. The two policy-scope
chokepoints (app activation + transport start) audit their decisions via
`sel().log_governance_decision` (`governance_permits` audits only its own
degrade, never a normal permit/deny); Slack workspace admission audits via a
different sink (`log_api_access`, see below). They also differ on the ERROR
disposition:

- **App activation (`apps.manager._app_activation_denied`)** audits a DENY and,
  on an unexpected governance error, **fails open** (degrades to permit + an
  `audit_governance_degraded` record) — the app's own enable guard still applies
  and wedging host boot on a governance hiccup is worse.
- **Inbound message receive (`messaging.identity.channel_inbound_permitted`)**
  gates each transport's per-message dispatch on the SAME `channels` allowlist,
  resolved on the host surface with `fail_closed=True` and run OFF the event loop
  (it walks the ProfileStore). Called on every message by every dispatcher's
  `handle_message` (Slack / Discord / Telegram / Webex / WeCom — Slack is NOT
  exempt), it closes the gap the connect-time gate alone leaves: a host-profile
  deny added AFTER a transport connected would otherwise keep dispatching inbound
  messages until restart. On deny the message is silently dropped
  (no reply), matching how an unauthorized user is ignored; `PlatformCompositionError`
  propagates. Default OSS build (no `channels` policy) permits, so inbound handling
  is byte-identical to today.
  One OUTBOUND send consults this same inbound ceiling:
  `messaging/spawn_approval_delivery.py` checks it before invoking any channel's
  spawn-approval delivery hook, because the press that would answer that prompt is
  inbound and is dropped on a denied channel (only an explicit reject is exempt on
  a channel's callback path). A prompt posted under a deny is unanswerable, so its
  deny-by-default wait elapses and the spawn gate reads the elapsed wait as a
  refusal the operator never made; a deny therefore falls through and leaves the
  spawn answerable on Slack or the dashboard instead. The check sits at that seam,
  not inside each dispatcher, so a channel hook written without it is gated too.
  The same ceiling is consulted a SECOND time for one prompt: the spawn gate holds
  a spawn for as long as its approval takes, so a deny can land while the prompt is
  already pending, and from that moment the press that would answer it is dropped.
  A hook whose wait elapsed with no press therefore asks the seam
  (`unpressed_wait_answer`) what the elapsed wait means, and a deny makes it a
  fall-through rather than a refusal in the operator's name. An explicit reject,
  which this gate exempts from the drop, stays a real denial either way.
  **Audit disposition:** a GOVERNED allow is audit-or-deny (`critical=True` — a SEL
  persistence failure denies the inbound, so a governed channel never receives
  unaudited); every DENY is recorded best-effort. The **ungoverned default-permit
  is deliberately NOT recorded**: this gate is on the per-message hot path of five
  transports (including observe-mode traffic the bot merely sees), so auditing it
  would append one HMAC-chained SEL row per message on every install with no
  governance configured — hot-path write amplification that also drowns real
  governance signal. Nothing was governed, so there is no decision to record.
- **Transport start (`slack.gateway._channel_transport_permitted`)**
  audits BOTH the allowed and the denied decision and **fails closed**: it passes
  `governance_permits(fail_closed=True)`, and its outer error branch also denies
  (`return False` + `audit_governance_degraded(failed_closed=True)`), so a
  transport connects ONLY on a positive permit. One exception: Kiro bot messaging,
  the gateway's built-in chat server for Bots, is a feature rather than a
  transport, so it never asks this gate or any other `channels` rule; its Feature
  Preview (default off) turns it on or off, its tools ask no `capabilities.messaging`
  either (that capability still holds every other agent message), and a policy that
  would have held it, or a `channels` one with an entry matching
  `bot-messaging`, only logs a warning at start ([channel-host](channel-host.md), decision
  [2026-12-28](../../decisions/2026-12-28-bot-messaging-is-an-off-by-default-preview-no-governance-rule-holds.md)).
  This deliberately DIVERGES from
  app-activation and `mcp_core._vet_channel_governance` (both fail open) because a
  transport is an externally-reachable network surface — deny-by-default on any
  error is the safer posture there, and a transport that fails to start leaks
  nothing. `fail_closed=True` is the same disposition the authorization/admission
  chokepoints use (e.g. `capabilities.publish` in `publish_governance.py`,
  `capabilities.theme_install` in `handlers/themes_gates.py`, `capabilities.theme_persona`
  in `chat_turn/prompt_assembly.py`) where a wrong permit lets bytes leave the box or ingests
  untrusted content. The ALLOW audit is disposition-split: a **governed** allow
  (a policy/profile governs `channels`, detected as the Decision's
  `layer ∈ {policy, profile, both}`) is **audit-or-deny** — written
  `critical=True` (synchronous + raising) so a SEL persistence failure propagates
  and DENIES the start (the default background writer swallows disk failures, so
  `critical` is required for the guarantee to be real); an **ungoverned** allow
  (no policy governs `channels` — the default OSS build) is **best-effort** so OSS
  transport availability never depends on SEL disk health. The deny audit is
  best-effort (the transport is not starting either way). The governed check keys
  on `layer`, NOT `rule`: `resolve()` returns `rule="rule2-intersect"` for EVERY
  permit — including the case where a policy exists but does not govern
  `channels` — so a `rule != "default"` test would mis-treat that ungoverned case
  as governed; `layer` names which level actually carried the decision
  (`""` = no policy at all, `"default"` = policy present but this scope
  ungoverned, `policy`/`profile`/`both` = governed).
- **Mid-send outbound re-check (`messaging.identity.channel_outbound_permitted`)**
  evaluates the `channels` scope on the host surface with `fail_closed=True` (its
  audit row names the direction, `outbound:<channel>`), writes a governed allow
  `critical=True`, and fails closed. Discord re-checks it in
  `discord/client_recheck.py` after each REST wait and in
  `discord/transport_dispatch_interactions.py` before the approval-verdict edit, each
  private slash reply and a non-empty autocomplete answer, so a policy installed during
  a send stops it.
  Detail: [messaging.md](messaging.md).
- **Slack workspace admission (`slack.enterprise`)** audits via `log_api_access`
  (not `log_governance_decision`) and its posture probe fails **closed** (returns
  False + `audit_governance_degraded(failed_closed=True)`) on an error, because
  admitting an unverified workspace is the higher-blast-radius mistake.

The Slack posture check itself stays policy-only (a profile cannot carry
`posture`, Rule 6).

Profiles hot-reload via an mtime fingerprint (`ProfileStore`); a schema-invalid
profile falls back to deny-all (Validation rule 5), **not** the ceiling — unless
the policy declares a top-level `fallback` profile (see *Configurable fallback*
below), which is substituted instead. `extends` is monotonic narrowing
(`compose_profiles`), one level deep: a profile may extend only a profile that
extends nothing, and a profile whose parent is missing or itself extends one is
substituted like an invalid file. The substitute carries why it was substituted
(`Profile.fallback_reason`: the file, and that it could not be read, is not a valid
profile, or `extends` a parent that is missing or itself extends one), and a refusal
it makes reads `profile denies: <that reason>` instead of the empty allow-set's
`'<item>' not in allow-set`, so the refusal points at the file to fix rather than at
an allow list. The store's load warnings (a profiles directory it cannot list, an
unreadable or invalid file) name the error in the message and carry no traceback. The same error, in plain words, is kept per
substituted stem (`fallback_profile_cause`) for `kirocrew policy` only, never in
`fallback_reason`: a refusal reaches the agent, and a parse error can quote the file.

**Configurable fallback (policy-only).** By default the substitute for an unusable
profile is the most-restrictive deny-all. A policy MAY declare a top-level
`fallback` object — parsed as a narrow-only profile (same scope validation; an
unknown scope in it fails closed at boot, on both sides of the key-open asymmetry
described below, because it is part of the policy document rather than a profile
file) — which the loader substitutes at all
three unusable-file sites instead of deny-all. Intersected with the ceiling like
any profile, it can only narrow it: it lets an operator keep the basic operational
planes available (subagent/cron/heartbeat/taskrunner) while still denying the
sensitive ones (for example `channels`/`apps`) when a profile file cannot be
loaded. Absent the key the fallback stays deny-all (the default is unchanged).
Because the declared fallback is looser than deny-all, a reload that substitutes it
says so: a warning naming the substituted stems, then `audit_governance_degraded`
records a governance-health incident, so the dashboard's governance indicator
reads Degraded, and a `governance_degraded` SEL record (chokepoint
`fallback_profile`, the stems as its scope). Each process records a set of stems
once (`_note_declared_fallback`): a reload that substitutes the same files again, such
as the one every context install starts, records nothing new, and a set that changes
or clears and comes back is recorded again. It refuses nothing; the deny-all
default records none of the three. A
profile may NOT declare `fallback` (policy-only, rejected at parse). The chosen
fallback is resolved against the composed ceiling, and the profile-store freshness
key folds in whether a fallback is declared, so a store first-touched before the
ceiling composed reloads once it does rather than baking deny-all permanently.

**Unknown `capabilities.*` child in a PROFILE — tolerated ONLY when `enabled: true`.**
An unknown governed key normally fails closed. The one exception is a child of a
*key-open* namespace (`capabilities`) inside a **profile file**, and it is
deliberately **asymmetric**:

- **A payload of exactly `{"enabled": true}` (that one key, boolean identity) →
  tolerated.** `parse_profile` skips it, logs a warning naming the profile and the
  key, and records it on `Profile.unknown_scopes`. Known siblings in the same block
  still parse and still enforce.
- **Anything else → fails closed** exactly as before the tolerance existed
  (`enabled: false`, `enabled` absent, a non-dict value, a non-boolean `enabled`,
  or **any extra key beyond `enabled`** — capability payloads carry inner
  narrowing rulesets like `spawn.agents`, so `{"enabled": true, "agents": {...}}`
  is an enable-plus-narrowing whose narrowing must not be dropped), so the loader
  substitutes the bind-preserving deny-all fallback.

The tolerated side exists because cross-edition data-home sharing is supported: an
edition that `register_scope`s extra capability rows seeds them into `host.json`
with `enabled: true`, and a build without those rows that rejected the whole
profile would degrade the surface to deny-all (every governance row reading "deny
all"). It is safe because a profile is narrow-only and the intersection is applied
by `resolve` (rule-2 intersect of ceiling ∘ profile) — declining to narrow an
unregistered scope cannot change any decision in any build.

The fail-closed side exists because an unknown **narrowing** is indistinguishable
from a typo'd narrowing of a core capability: `{"spwan": {"enabled": false}}` reads
exactly like a failed attempt to disable `spawn`. Tolerating it would silently grant
what the operator tried to deny, so the loud deny-all fallback is the correct
outcome — it surfaces the typo.

**Accepted design consequence.** One residual class is knowingly not caught: a
typo'd capability name that carries `enabled: true` (for example
`{"spwan": {"enabled": true}}`) is tolerated rather than surfaced as an error. This
is inert by the argument above — the declaration could not have changed a decision
whether it was honored or skipped — so the cost is a missed diagnostic, not a
permission change. `Profile.unknown_scopes`, surfaced in the Security page's
governance payload as `unknown_profile_scopes`, is what makes that class visible.

Three things are deliberately unchanged: a **policy** naming an unknown key still
raises regardless of `enabled` (tamper-evidence, Rule 8); the policy's top-level
`fallback` object — parsed as a profile body but not through `parse_profile` — still
fails closed at boot; and an unknown **top-level** governed family in a profile
still fails closed. The tolerance assumes `SCOPE_CATALOG` is **append-only** (a
scope is added or retired, never renamed in place), else a renamed row declared
`enabled: true` would be silently tolerated instead of surfacing as a migration.

**Present-but-unrecoverable profile — governed fleet fails closed, standalone is
lenient.** The reload reads each file's bytes SEPARATELY from parsing and handles
four on-disk states:

- *Parse error with a salvageable bind* (present, readable, but invalid JSON /
  schema, yet the parsed dict carries a valid `bind`): deny-all, binding
  **salvaged from the parsed content** (`_salvage_bind`) so the bound surface
  still resolves to deny-all, not policy-only.
- *Present but unrecoverable* — an `OSError` on `read_text` (bad perms, IO error)
  OR a `UnicodeError`/`UnicodeDecodeError` (invalid encoding) OR a parse error
  with **no** salvageable bind. The file's intended permissions cannot be read, so
  the profile **FAILS CLOSED**: its surface resolves to a **deny-all**, never to
  its last-known-good permissions. This is deliberate — a profile that was just
  *tightened* and then became unreadable must NOT keep its newly-denied operations
  authorized (the fail-open this closes; it also covers a composed child whose
  parent changed). The reload is still per-file (it always publishes the
  successfully-parsed profiles, so a valid *tightening* of any OTHER profile in the
  same reload is still published — no whole-store rollback). To keep the deny-all
  **bound** to its surface (rather than dropping to policy-only, a fail-open of the
  operator's narrowing), the reload recovers the `bind` — from the parsed dict via
  `_salvage_bind` for a parse error, else from the prior snapshot's entry. When
  **no** bind can be recovered (a first-ever unreadable file, no salvageable dict,
  no prior), the disposition splits on whether the fleet is governed:
  - **Governed fleet** (a policy ceiling is present): boot **fails closed** —
    `assert_profiles_within_ceiling` raises `PlatformCompositionError` and aborts
    boot rather than run with a silently-dropped restrictive profile
    (deny-by-default: refuse to run over run-ungoverned).
  - **Standalone / ungoverned** (no ceiling): **lenient** — the file becomes an
    unbound deny-all that drops out of the bind index, so the surface falls to
    policy-only (matches pre-split standalone behavior; a profile blip never
    crashes an ungoverned install). Catching `UnicodeError` alongside `OSError`
    at the read is required: `UnicodeDecodeError` is not an `OSError`, so without
    it a corrupt-encoding file would escape uncaught and crash boot inside
    `assert_profiles_within_ceiling`.
  - The warning for a parse error is written after bind recovery. A recovered bind logs `falling back to deny-all`. If no bind was recovered on this load, the warning says so and names no surface. `kirocrew policy validate` prints `INVALID, unbound (no bind recovered on this load)` for a file in `unrecoverable_files()` and `INVALID→deny-all` for any other fallback. Its failure summary is `⚠  some profiles failed validation`.
- *Directory unenumerable* — `iterdir()` on the profiles dir raises. ONLY a
  `FileNotFoundError` is the NORMAL "no profiles configured" case (a fresh data
  home): publish an EMPTY index (policy-only), no warning. Every other `OSError`
  — EACCES/EIO on an existing dir, OR `NotADirectoryError` (a non-directory at the
  `profiles` path, a MISCONFIG where honouring "empty" would silently drop all
  Level-2 narrowing) — is treated as present-but-unreadable, NOT benign absence:
  if a prior snapshot exists it is **preserved untouched** (a transient blip must
  not drop every active profile to policy-only); if there is **no** prior (a cold
  boot with an unreadable/non-directory path) the reload flags the whole dir
  unrecoverable so a governed fleet boot-aborts rather than silently running with
  zero profiles. `_dir_fingerprint` maps this to a distinct `<unreadable>`
  sentinel (vs `<absent>` for a genuinely missing dir) so a later fix/delete busts
  the cache.
- *Absent* (missing file, or one that vanished between `iterdir()` and read):
  **not** a policy — skipped, no manufactured deny. An attended/host surface with
  no profile at all legitimately falls to the policy ceiling (policy-only), per
  `resolve_active_scope`.

**Runtime unrecoverable escalation.** `assert_profiles_within_ceiling` is the
boot floor and runs **once** — a live ceiling swap runs
`assert_profile_floor` instead, which is the ordinal half without this refusal
(see [Central distribution](#central-distribution-distribution--policy-only)) — so
a governed host that hot-loads a *new*
unrecoverable profile after boot (no prior entry to recover a bind from) gets an
unbound deny-all that never matches its intended surface — that surface silently
falls to policy-only until the file is fixed. The reload makes this **loud and
observable** rather than locking the fleet down: an `ERROR` log plus a
`mark_governance_incident("unrecoverable_profile", …)` governance-health incident
(surfaced by the dashboard indicator), and only when a ceiling is actually present
(an ungoverned standalone host has no narrowing to lose). A global deny is
deliberately **not** the response: one stray unreadable file must not DoS every
working surface over a narrowing that was never in effect. Boot differs precisely
because no prior state proves the fleet is within its ceiling, so boot aborts.

Fingerprint + recovery: the dir fingerprint is `st_mtime_ns + st_size +
st_ctime_ns` per file (ctime included so a POSIX `chmod` that fixes perms — which
changes ctime, not mtime/size — busts the cache). The store **always commits**
the fingerprint after a reload, even one that produced a deny-all for an
unreadable file, so a persistently-unreadable profile does NOT re-run
`iterdir`+`read_text` on every synchronous `resolve_active_scope` (a slow-FS
event-loop wedge). Recovery is the **normal hot-reload path**: because an
unreadable/malformed profile fails CLOSED (a deny-all — there is nothing STALE
being served), the only transition needed is "file fixed". An edit, delete,
atomic-rename or POSIX `chmod` changes `mtime`/`size`/`ctime` and busts the
fingerprint, so the next resolve reloads. A Windows ACL fix changes none of them
(`st_ctime_ns` is the creation time there), so the snapshot also records the files
whose read raised `OSError` (`unreadable_files`), and once every
`_UNREADABLE_PROBE_S` (5 s) a warm resolve tries to `open` each of them; one that
opens forces the reload. That is the only same-metadata retry: a folder with no
such file opens nothing, a file that still fails to open costs one failed `open`
per interval, one that opens but still fails to read costs one reload per
interval, and a file that failed only on its encoding (`UnicodeError`) is not
recorded and not retried.

Freshness picks its reload discipline from **one** condition — has this store ever
loaded? — not from which thread is calling. `_Snapshot.loaded` records that
distinction, and it is load-bearing: a never-loaded snapshot is EMPTY, and an empty
snapshot is indistinguishable from a genuine "no profiles configured" host, so a
caller served one resolves `profile=None` and `governance_permits` returns its
`ungoverned` **default-permit** — a fail-OPEN that `fail_closed=True` cannot catch,
because the default-permit is a normal return rather than an exception.

`_ensure_fresh` **never blocks on the event loop** — it takes the reload lock with
`acquire(blocking=False)` there, because it is reachable on the loop (the
synchronous PreToolUse gate) and waiting there on another thread's filesystem I/O
would wedge the gateway (a slow first profile load in a worker plus a concurrent
dashboard tool approval is exactly that stall). Off the loop, and ONLY while the
store is still unprimed, it waits a bounded `_COLD_LOAD_WAIT_S` for the sibling
that owns the first load, so the loser of a cold-load race authorizes against real
profiles instead of a deny-all. `_on_event_loop()` decides which of the two applies,
and the `and` short-circuits so a loop-thread caller never reaches the timed
acquire. It returns whether the snapshot is
**resolved**, i.e. safe to authorize against, and a caller that loses the lock
does not wait:

- **Warm** (already loaded): serve the current immutable snapshot, resolved
  `True`. Safe because `_snap` is only ever replaced wholesale (an atomic ref
  swap), so a concurrent reader sees a coherent prior-or-next snapshot — and
  because a prior snapshot *exists*, the worst case is authorizing against the
  last committed state for one call; the next access self-heals.
- **Unprimed**: resolved `False`. There is nothing safe to serve, so
  `resolve_active_scope` returns a **deny-all** for that one call (and logs a
  warning) instead of `None`. Concurrent first-touch is the *expected* case, not
  an exotic one: nothing primes the store on the ungoverned / profile-only boot
  path (`assert_profiles_within_ceiling` early-returns when no ceiling is
  present), so a startup burst across the five transports puts several `mc-gov`
  threads on the first load at once. Regression-locked by
  `test_cold_store_contention_never_serves_ungoverned_permit`. Read-only callers
  (the CLI, the boot floor) may ignore the result; the authorization path may not.

A failed first load commits no fingerprint and leaves `loaded` False, so one
transient read error cannot cache a permanent fail-open
(`test_failed_first_load_does_not_cache_a_permissive_state`).

The lock gives the reload transaction a single owner, so concurrent callers don't
each run the full `iterdir`+`read_text` walk and publish competing snapshots. On a
genuine metadata change a warm reload walks the profiles dir exactly **once**: the
warm caller reuses the pre-lock fingerprint it already computed rather than
re-statting under the lock (a second walk on the loop would be a slow-FS stall for
no freshness gain), while an unprimed caller — which has no pre-lock value —
stats once under it. Either way the fingerprint used for the freshness test is the
one committed, so the committed fingerprint always describes the snapshot actually
published.

mtime hot-reload itself is unchanged: an operator edit to a profile is picked up
without a restart. What the store deliberately does **not** have is a per-thread
"always block" discipline for off-loop callers on a **warm** store. There its only
benefit is closing a staleness window one call wide while a reload is concurrently
in flight — not worth a thread-local plus a dual code path, and it invites a future
caller to reach for the blocking path from the event loop, reintroducing the wedge
the non-blocking rule exists to prevent. A surface that needs strict
read-your-writes should add it deliberately, with its own tests.

## Enforcement planes

> **MCP App-originated tool calls.** The MCP Apps callback path
> (`mcp_gateway/app_call.py::handle_app_call`, reached via
> `POST /api/mcp-apps/call`) evaluates the governance ceiling ∩ active
> profile for the canonical `@server/tool` reference (`mcp` scope) before
> forwarding — the same decision Plane A applies to model-originated MCP
> calls, so an enterprise deny binds both invocation authorities. Its
> polarity differs deliberately: evaluation errors DENY (fail-closed),
> because the app path does not traverse the always-on deny floor that
> backstops Plane A's soft fail-open. The spool capability tokens
> themselves sit on the sensitive-path floor (`mcp-apps` in
> `security._SENSITIVE_HOME_DIRS`) so the agent cannot harvest them.
> See [mcp-apps.md](mcp-apps.md).

- **Plane A — the host gate** (`HookManager.on_tool_call`, the primary
  chokepoint). The deny-floor is the *effective* denied-command rule set —
  the enabled subset of `BUILTIN_DENIED_RULES` ∪ the user's `user_added`
  patterns from the keystone `denied_commands.json` opt-out state, resolved by
  `HookManager._effective_denied(ctx)` and passed to `PolicyAuthority.is_denied`
  as `denied_regexes` (see `security.md`). Gate order: **sensitive-path
  keystone → effective deny-floor (`is_denied`) → `gate_decision(ceiling,
  profile, title)` (governance, incl. the `commands` scope, and MCP titles
  `mcp__server__tool` converted to `@server/tool`) → first-party app-own MCP
  server auto-approve → read-only auto-approve →
  user `auto_approve_tools` loop**. **Canonical MCP identity.** For a call
  carrying BOTH trusted `_meta.kiro` fields, the gate reconstructs
  `mcp__<mcp_server_name>__<mcp_tool_name>` once on the common path and runs the
  deny-floor and `gate_decision` against it **in addition to** the display title
  and raw command — never instead of them. `select_tool_title` prefers the
  model's prose `description`, so an ordinary MCP call whose per-tool rule names
  the real tool would otherwise miss the ceiling and reach interactive approval,
  where a human "allow" runs a policy-denied tool. The two are not competing
  spellings of one fact: the canonical name is the trusted, non-model-authored
  statement of WHICH tool is invoked and is what a per-tool rule matches, while
  the title and raw command carry the path/command/content signals that a tool
  identity does not express. Each covers a security dimension the other cannot,
  so a deny on EITHER denies the call: a `~/.aws/credentials` title still denies
  behind a harmless canonical name, and a denied canonical name still denies
  behind benign prose. A title that is exactly that `mcp__<server>__<tool>`
  spelling of a provenance-verified identity (`identity_trusted`) is asked for
  an explicit deny only (`gate_decision(mcp_identity_trusted=True)`): its split
  on the LAST `__` reads a tool named `a__b` as server `<server>__a`, which an
  allow list naming the server would refuse, while a deny written in that
  spelling still binds. **Server-only identity.** When the backend proves the
  server but not the tool (no `_meta.kiro.toolName`, or an uncached permission
  event), `gate_decision` is asked about `mcp__<mcp_server_name>` instead. That
  is a complete question for this plane and only this plane: `mcp_title_to_ref`
  maps it to `@server`, and an `@server` rule is defined to cover every tool
  under that server, so a `deny @github` ceiling binds on a call whose tool
  cannot be named — without it, governance sees only the model-authored title
  and the call reaches a human who can approve a server the policy forbids. It
  is deliberately NOT added to the deny-floor targets: that plane matches raw
  text and operator regexes, where `mcp__<server>` is a different string from
  the canonical identity a rule is written against rather than a broader form of
  it. A server-only identity never satisfies auto-approval. **Stated name.** A
  harness that sends no identity and titles an MCP call `<server>: <tool>`
  (claude-agent-acp 0.115.0) keeps the `mcp__<server>__<tool>` name only on its
  `tool_call` frame. For a call with no server the gate asks about
  that name (`ToolCall.stated_mcp_name`) beside the title, as one more extra
  title, so an `mcp` ceiling binds a server Crew did not place; one more title
  can only refuse. **Several spellings
  of one tool.** A KAS built-in reaches the gate under its raw engine id
  (`str_replace`) while the operator's rule is written under the kiro-cli name
  it governs (`fs_write`); the two are one tool, not two targets, and asking
  them as two targets would demand that an allow-mode rule name a raw id no
  operator wrote. `gate_decision` therefore takes `alias_groups` -- tuples of
  spellings for ONE tool -- and answers each group as one question: DENIED if
  any spelling meets an explicit deny rule at either level (a deny-mode
  `tools.deny: ["str_replace"]` still binds), otherwise PERMITTED when EACH
  governing level permits SOME spelling -- OR within a level, intersection
  across levels, so a ceiling granting `str_replace` beneath a profile granting
  `fs_write` admits the one tool both granted. A group member that is also the
  display title covers the title, which is then not asked again as a lone item
  the allow set would have to carry. `deny_aliases` is the one-way counterpart:
  spellings whose rules may REFUSE the call but never admit it. A KAS
  `delete_file` reads under `fs_write` because an operator who denied writes
  denied deletes, yet kiro-cli's `fs_write` cannot delete, so an allow-mode rule
  naming `fs_write` must not become a deletion grant -- each deny alias is asked
  for an explicit deny only, an allow-mode miss on it is not a refusal, and the
  identity itself still has to be permitted on its own name. Both are empty for
  every first-class harness; `HookManager.on_tool_call` fills them from the KAS
  vocabulary tables (`platform/tool_names.py`, `policy_aliases` /
  `policy_alias_split`) only for a server-less trusted identity those tables
  know, on a permission event the KAS harness built (`kas_builtin_ids`) -- an
  MCP-served call keeps exactly the targets it had, and another harness that
  stamps the same bare id is asked under that id alone. A Side Chat read
  built-in whose seam states `harness_builtin_tool` is one group too when its
  title is that harness's own name for the built-in
  (`HARNESS_READ_POLICY_NAMES`): pi's `read` with `fs_read` once the pi seam
  states it, so an allow list naming either admits it. claude is not grouped:
  its permission title carries the arguments (`Read .env`) and stays its own
  item. This admits more than
  asking the raw id by itself did: an allow-mode `tools: ["fs_write"]` now
  permits a KAS `str_replace` / `fs_append` (and `fs_read` / `grep` / `glob`
  permit the KAS read and search ids), which is the kiro-cli parity the table
  exists for; `delete_file` is not admitted by `fs_write`. Because this
  enforcement is
  on the common path, the first-party app-own auto-approve below does **not**
  repeat it; what remains load-bearing there is the identity requirement itself
  (an absent `mcp_tool_name` leaves the canonical name empty, so the tool cannot
  be identified and is not auto-approved). A governance deny wins over a user
  auto-approve, and the read-only auto-approve fast-path runs strictly AFTER
  both the deny-floor and `gate_decision`, so a read-only classification can
  never re-admit a denied/governed call. **First-party app-own MCP server
  auto-approve** (`_app_owns_mcp_server` ∧ `_is_first_party_app`) sits
  immediately after `gate_decision`, so a ceiling/profile still denies it: a
  **builtin** app agent calling its OWN app-scoped server (registered
  `<app>:<server>`) is intra-app — the app talking to its own gateway-shipped
  code, not a host surface — and is auto-approved without re-widening any host
  grant, independent of the Normal/Read/Trust tier (that tier governs the HOST
  tools an app may reach, not the app talking to itself). It keys on the trusted,
  non-model-authored `mcp_server_name` (the ACP `_meta.kiro.mcpServerName`), NEVER
  the LLM-authored title: kiro-cli sets that field only for a genuine MCP-served
  call, so a prompt-injected agent that titles a Bash call `mcp__<app>:srv__x`
  carries an empty server name and never matches (fail-closed). Restricted to
  builtins on purpose: only a builtin's server is provably first-party. A
  THIRD-PARTY app's own server is arbitrary installed code whose internals the
  gate cannot see, so its own-server calls are NOT auto-approved here — the OS
  sandbox it runs under and the third-party admission gate bound its behavior,
  not this prompt. **First-party app-own tools auto-approve** (`app-own-tools`
  row, `apps/own_agent_tools.py`) is the same grant for the tools a first-party
  app's manifest declares in `agentTools`, listed as `@kirocrew-core/<tool>`: it
  runs after every deny row and governance, and approves only when the run is the
  app's (its slot's app, or a cron job's host-written `created_by`), the agent that
  actually ran is one that app ships, the call's verified identity is a tool that
  same app declares, the app is enabled, and no `confirm_tools` pattern names the
  call. A third-party app's `agentTools` block is not read. **Inside**
  the read-only fast-path the semantic
  `tool_kind` is authoritative and is tested first, as an ALLOW-list: only
  `read`/`fetch` auto-approve, and every other non-empty kind falls through to
  interactive approval before any title-keyed branch (including the computer-use one)
  is consulted — the title is the agent-authored `description`, and `tool_kind`
  itself is a verbatim ACP string, so a denylist of mutating kinds cannot be
  complete. See `security.md`, "Read-only auto-approve". The governance `commands` deny is
  evaluated in `gate_decision` **independently of** the user's keystone
  opt-out state, so a rule the operator disabled in `denied_commands.json` is
  STILL denied when the enterprise ceiling pins the equivalent pattern —
  tightest-wins. The call sites thread `session_key`/`agent` (they default to
  `""`, so non-governed callers are unaffected).
- **Plane B — kiro agent JSON**: out of scope (v1). Kiro Crew does not write
  `deniedCommands` into `~/.kiro/agents/*.json` at all, so the hooks gate
  is the SOLE denied-command enforcement point, not a secondary layer. The gate
  is authoritative; Kiro Crew does not regenerate `~/.kiro/agents/*.json`.
- **Plane C — out-of-band executors**: the cron `command` (runs via `sh -c`
  outside the ACP flow) is gated in `mcp_cron._vet_command_governance` (the
  whole command, folded at authoring and as stored at fire time, and under
  `command_chains: each` each command of its chain, split after line
  continuations are folded, from one ceiling and profile); the
  cron *capability* on/off gate in `mcp_cron._vet_cron_capability_governance`.
  Both run at `cron_add` (authoring) AND again at fire time — for EVERY job
  kind — via the shared `mcp_cron.vet_job_at_fire_time(job)` entry point
  reached through `_await_cron_fire_time_gate` immediately before execution, from
  `_cron_callback` (`slack/gateway_runtime/cron_fire.py`, the message and goal-reminder
  gates) and from `_cron_run_command` / `_cron_run_script` (`cron_exec.py`):
  `command` jobs re-run the capability gate + the `commands` ceiling + the
  command-body COMPOSITION scan (`mcp_cron._vet_shell_command`, audited under
  the `cron_command_body` scope), `script`
  jobs re-run the capability gate + the script-body scan
  (`mcp_cron._vet_script_file`) on the freshly re-resolved path (so a script
  file edited on disk after authoring is re-checked too), and `message` (LLM)
  jobs re-run the capability gate before the session dispatch. A policy
  tightened after a job was scheduled therefore denies that job's next run
  instead of only affecting jobs authored after the change. The same entry
  point also asks, for every job kind, whether the APP that installed the job
  is still enabled (`mcp_cron._vet_app_owner_enabled`, ownership read from the
  `created_by` stamp `apps.cron_sdk.owner_tag` writes, never a name prefix): an
  app's crons are COPIES in the global store, and an app disable removes them
  only when a cron service is reachable at that moment, so a disable that could
  not reach the store left them firing. Only a definite `enabled: true`
  authorizes: app metadata that cannot be READ is no licence to run an app's
  code either, the same closed reading `apps.backend` takes before it spawns
  one, and the gate persists nothing so the next fire re-asks. The same check
  asks whether the governance `apps` scope and the admission policy let that app
  run (`backend_runtime.restart.boot_refusal`): a job of an app that the policy
  excludes is refused and kept. A one-shot job that comes due then is switched off,
  as one of a disabled app is.

  The ceiling and the composition scan are DISTINCT decisions and both are
  re-run: the ceiling authorizes who may run the command, while the scan judges
  what the command COMPOSES at run time, and only the second moves when
  `mcp_cron`'s refusals change. Re-running only the ceiling left a command
  stored before a refusal existed running after it — the case this whole entry
  exists to prevent — so a composition refusal added to `mcp_cron` reaches
  the installed base rather than only jobs authored afterwards. Denial at
  fire time marks the run `last_status="error"`, emits a SEL
  `outcome="denied"` event keyed `cron:<job.id>`, and does not delete or pause
  a RECURRING job — deliberately including the consecutive-failure auto-pause
  counter, which a policy denial must not feed (five denied fires would
  otherwise auto-pause the job permanently) — so a later policy loosening
  lets it resume on its own at its next slot. A denied one-shot `at` job is
  parked DISABLED instead (never deleted, even with `delete_after_run`): its
  due time has passed, so leaving it enabled would refire it on every timer
  tick; the operator re-enables it after loosening; the sandbox
  ordinal floor is clamped in `sandbox.wrap_argv`;
  spawn in `subagent._vet_spawn_governance`; outbound messaging in
  `mcp_core._vet_messaging_governance` plus the per-transport `channels` check
  in `mcp_core._vet_channel_governance`; dashboard cross-surface mirror creation
  in `dashboard.chat_mirror` reuses the fail-closed
  `dashboard.chat_turn/recipient._resolve_channel_target` ladder before opaque target
  resolution and at every outbound send boundary (the pre-resolve call carries
  `check_recipient=False` — its link holds the `user:<id>` configured-target
  spelling, which a recipient predicate over conversation ids can never match —
  and the handler re-decides recipient authorization against the resolved
  conversation id, SEL-audited, immediately after; the `channels` governance
  decision itself always precedes the resolve's network side effect); the
  proactive owner DM in `dashboard.messaging_api.channel_delivery._deliver_channel_dm`
  runs the same two-step on the same ladder; the per-transport **startup** gate in
  `slack.gateway._channel_transport_permitted` (a `channels` deny for a member
  keeps that transport — `slack`/`wecom`/`telegram`/`discord`/`webex` — from
  connecting at boot; resolved under `session_key=HOST_SESSION_KEY` so a
  `surface:host` profile can narrow it; the decisions are computed in an executor
  before any client starts, since the profile-file read is blocking and this runs
  on the gateway loop. **Slack is gated too**, in `_connect_slack` rather than in
  `_start_channel_transports`, because it owns its own socket-client lifecycle: a
  deny must DROP that client, not just skip a start call, so nothing can reconnect
  it later);
  durable memory writes in
  `mcp_core._vet_memory_writes_governance` (at `learn_add`, `learn_update` and
  `pinned_memory`'s `remember_and_pin`; an agent's own `task` profile at the gateway,
  see "Profile resolution + binding"); script-hook
  execution in `hooks._script_hooks_capability_denied` (at `run_script_hook`,
  asking `events:<event>` so the row's inner `events` list can name the trigger
  events a hook may fire on; an unnamed list permits every event; then
  `hooks:<name>` for its inner `hooks` list, where an agent spec's hook is
  `<agent>/<Event>/<n>`, the `#n` of its name, and a Hooks-page hook is its
  name; a spec hook document with a name of its own is also
  `<agent>/<Event>/<name>` (`hook_stable_name`; never the normalizer's
  `<Trigger>-<n>` default, never all digits, never holding `/`, `\`, `*`, `?`
  or `[`, never shared by two of the spec's documents other than a `PreCompact`,
  `PostCompact` or `SubagentStop` one, see `with_stable_names`); an object-form
  entry a Bot's move or repair wrote for such a document is also the name its old
  agent knew it by, kept in the entry's `_crewHookName` key (`CARRIED_NAME_KEY`),
  honoured only on that Bot's worker session and only when the Bot-move ledger's
  rows for that Bot list the name with the entry's event, command and matcher
  (`carried_identity`, `mate_restriction_carry.session_hook_names`; every other
  reader, and every entry the rows do not list, reads by its own number). While the
  ledger is damaged on disk, or the session's record or its member id cannot be
  read, such a `preToolUse` entry blocks the turn's tool calls and one on another
  event does not run. Its old number is not kept.
  Each name is asked once through `vet_and_audit`, so policy and profile
  together, with one audit row per name: an explicit deny of either, or an LTS
  evaluation error on either, refuses, and short of that a permit of either
  admits the hook; a policy that lists only the number beneath a profile that
  lists only the name refuses it; an unnamed list permits every
  hook, a refused PreToolUse hook still
  blocks the tool, and a listed hook still meets the shell deny list and the
  sandbox; `hook_event_governance.hook_refusal`). A hook its names admit is then
  asked as `commands:<command>` for the row's inner `commands` list
  (`_command_refusal`): the list names whole command strings, matched by the
  `exact` matcher (`governance_parts.matching._match_exact`), where the item is
  the string the hook's shell runs. No side is ever respelled: separators, case,
  quotes and arguments are compared as written. On POSIX the one rewrite is a
  leading `~/` on either side, read as `$HOME/` (`matching._expand_home`) as
  `/bin/sh` reads it, with the `HOME` variable itself (`matching._home`, never
  `expanduser` or the account entry), and only when `HOME` is a plain absolute
  path (`_PLAIN_HOME`: starts with `/`, no trailing `/`, only ASCII letters,
  digits, `/`, `.`, `_` and `-`). With any other `HOME` the entry stays as
  written: `~/` is expanded only for a plain absolute `HOME`, otherwise write
  the full path. On Windows nothing is rewritten:
  `cmd /c` expands no `~`, so write the entry exactly as the hook's command is
  written; for an agent spec hook that is the form `_spec_hook_command` writes
  into the spec (a `.sh` script as `<System32>\cmd.exe /d /c call "<bash>"
  "<path>"` when Git for Windows' bash is in its install folder), not the bare
  script path. `~user`, `$HOME`, `%VAR%` and a quoted
  `~` match only as written, any added word, separator, space or newline is
  another command, and `*`, `?` and `[` match themselves. It ANDs with the `hooks` list: neither lifts a refusal of the
  other. `run_script_hook` hands it the command it read once and spawns. The
  refusal names the hook and `capabilities.script_hooks.scopes.commands`, never
  the command. Each command decision writes one audit row
  (`_audit_command_decision`): `commands:<hook name>`, the hook's event, the
  outcome and the rule and layer that decided, never the command, which can
  carry a secret. An unnamed list permits every command, and a hook with no
  command (a skills-only hook, or a command made only of the spaces, tabs and
  newlines `/bin/sh` skips) is not asked, as it runs nothing; any other
  character, a Unicode space or a carriage return included, is a word the shell
  would run, so that command is asked, and so is a hook with a command
  whatever else it carries. In
  `deny` mode the list refuses only the exact strings it names, so it is an
  allow list in practice; it names a command from any hook source on any event,
  so an `events` list beside it keeps it to the events meant. Stated limits: the list
  checks the command, not the bytes of the program it starts, so it names only
  programs the operator trusts; and it matches the string as written, so a hook
  that names the same program by another spelling (a relative path, `$HOME`,
  a resolved symlink) is another command. A core that predates the list parses a profile naming it
  and never asks it, so a profile that turns the row on to list commands is
  shipped only with a core that reads it. Whether a KAS sub-agent with
  `preToolUse` hooks is registered asks the same decision for each of its hooks
  under its own name through `hook_refusal_without_audit`, which writes no
  decision row per hook and reads an answer that cannot be had as a refusal in
  every edition; inbound
  webhook sources in `webhook_sources.source_refusal` (the `webhooks` scope,
  members `agent` for `POST /api/hooks/agent`, `POST /api/hooks/send` and
  the making of a webhook connection by an agent or an app, and, through
  `webhook_sources.app_source_refusal`, the name of each app whose manifest
  declares `permissions.webhookSource` for that app's own route
  (`app-kit-platform.md` section 42); policy layer only, asked before the token or
  signature is checked; with no policy each source keeps its own switch);
  app activation in `apps.manager._app_activation_denied` (at `enable_app`).

Plane A carries **no live ordinal clamp**. The computer-use governance model —
including a `computer_use.approval` row and its clamp — is not present; computer
use has no approval row (see [Computer use has one
on/off row](#computer-use-has-one-onoff-row-deliberately)). The global `approval_mode`
row's live clamp remains reserved (see "Still-reserved in v1").

### Owner capability previews

`sanitize_agent_config_governance(config, audit=False)` uses the same approval
filter as publication without emitting withdrawal logs or SEL events. The
nested MCP filter receives the same flag. All existing writers keep the default
`audit=True`. Capability previews do not maintain a second governance predicate.
Derived native permissions are updated from the filtered allowedTools list;
custom permission policies that cannot be reconciled without changing their
meaning are refused rather than silently retained as an alternate shortcut.

## Foreign-agent import interaction

Foreign-agent import is a data-ingest path, not a third governance level and
not a trusted configuration source. The governing equation remains:

`effective = POLICY ∩ PROFILE`

Import can only narrow its own selectable data projection; it cannot widen what
either level permits. In particular:

- Foreign security policies, profiles, denied-command state, approval/sandbox
  settings, credentials, hooks, native personas/agents, raw instructions, and
  runtime state are never imported.
- The strict settings allowlist excludes governance and security controls.
  Preserving an existing Kiro Crew value on collision cannot be overridden by
  foreign precedence.
- Imported workspace references grant no filesystem permission. Any later tool
  use is evaluated by the ordinary filesystem scopes and sensitive-path
  keystone.
- Imported MCP definitions grant no MCP capability. Managed servers remain
  protected, and later calls still pass the effective `mcp`/`tools` gates.
- Imported memory/skills and closed ConversationLog sessions are passive data;
  provenance records are deduplication evidence, never authorization evidence.
- Imported schedules are created disabled. A later explicit resume uses the
  normal cron capability, command, channel, sandbox, and bound-profile
  chokepoints.

The importer must not write the policy/profile/admission trust-root files or
construct an alternate evaluator. Unsupported or policy-incompatible items are
reported/skipped; import success never implies a governance grant.

### `vet_and_audit` — the audited-decision seam for governed outbound messaging

`governance_profiles.vet_and_audit(scope, item, *, session_key, tool_name,
agent="", app="", fail_closed=False, log_warning=True)` evaluates ONE permission
decision via `governance_permits` AND writes its SEL
`log_governance_decision` record — **grant and denial alike** — from a
single code path, then returns the Decision. Any chokepoint whose outcome
must land in the audit trail with a consistent shape calls this seam
instead of pairing `governance_permits` with hand-rolled SEL writes.
Callers include governed outbound messaging (`mcp_core`, shared by `send_message`
and `send_notification`), beacon telemetry, mobile connect, social share, the
tailnet origin, the upload destination, decisions, feature videos, the inbound
spool, the compaction notice, the chat recipient and channel delivery. Contract details: `fail_closed` passes
through to `governance_permits` unchanged (a degraded evaluation returns a
denying Decision instead of raising); exceptions from evaluation propagate
to the caller so each site keeps its documented degrade posture; SEL write
failures never raise (best-effort audit must not block or unblock the
send). A decision made with an `app` records it in the row's metadata
(`metadata.app`, as `governance_degraded` rows carry it), so an app-owned
chat's rows name the profile that decided. **A new governed caller MUST use this seam** — hand-rolling
`governance_permits` + SEL at a new outbound-messaging chokepoint (e.g. a
future notification delivery-routing fanout) reissues the
record-shape/fail-closed drift this seam exists to prevent.

### Filesystem + egress at the host gate (tool kind + real args)

`filesystem.read` / `filesystem.write` / `network.egress` are enforced at the
**host gate** (`HookManager.on_tool_call` → `gate_decision`), not at a separate
per-call chokepoint, because every tool call already passes through that gate on
every surface. The display *title* is backend-variable and cannot reliably carry
a path or URL, so these scopes are resolved from the tool's **semantic kind +
real arguments** the ACP event carries:

- A `Reading <rest>` title classifies to `filesystem.read` with the rest of the
  title as the item; `classify_tool_args` also maps `tool_kind == "read"` +
  `raw_params["path"]` → `filesystem.read`. When every read target the
  arguments name is anchored (a local path that `tool_paths._is_anchored`
  with `require_drive` calls absolute, so with a drive or UNC share on
  Windows (without it a rooted path with no drive counts too, on every Python
  version, although `ntpath.isabs` rejects one from 3.13), and spelled so that `~` / `$VAR` / `%VAR%` expansion leaves it
  unchanged, since the matcher expands it but the reading tool may not; or a
  guest path its workdir anchors) and every batch `operations` entry names a
  path (an Image entry keeps its title), `gate_decision` judges the read on them and drops the
  title's pair: the title is display text (`Reading a.ts:10-29`, `Reading
  listing workspace`), and a relative item is anchored at the gateway's working
  directory, where an allow-mode `filesystem.read` refuses it. A call whose
  arguments name no read path, a relative local one, or only a marker (no
  target, truncated scan) keeps the title's pair beside them, so a title naming
  a denied file is still refused.
- A batch read's Image files are `filesystem.read` items too
  (`classify_image_reads`): each string under `image_paths` (`paths` in
  kiro-cli's agent engine) in an `operations` entry whose `mode` is `"Image"`,
  through the same bounded walk, whatever the call's kind (kiro-cli's
  permission request for its read built-in states none). Those keys anywhere
  else are another tool's arguments and are not read. `gate_decision` adds the
  items after it has decided the own-scope `_NO_TARGET_ITEM` and whether the
  title's pair is dropped, so they never stand in for either: both are decided
  from `classify_tool_args` alone. Each is matched
  like any read item, a relative one anchored at the gateway's working
  directory, so a deny-mode rule that covers an image refuses the read, and so
  does an allow-mode confinement the image falls outside. A read naming as many
  images as the walk's cap, or more, carries `_TRUNCATED_SCAN_ITEM`, which an
  allow-mode confinement refuses.
- `tool_kind == "edit"` + `raw_params["path"]` → `filesystem.write`.
- `tool_kind == "fetch"` + `raw_params["url"]` → `network.egress` (the host is
  extracted from the URL so the `host` matcher applies).
- The generic path walk (`platform.tool_paths.target_paths`) reads a tool's arguments only under `path`, `file_path`, `filePath` and `targetFile` (`TARGET_PATH_KEYS`), at any depth. The `filesystem.*` ceilings (`classify_tool_args` through `tool_calls._tool_arg_paths`) and the sensitive-path floor (`gate_tiers._tier_param_paths`) read paths through it. Two other readers add targets: an edit's `edit_target_candidates` also takes the file a `patchText` header or the ACP diff block names (`classify_tool_args`, `gate_tiers._tier_write_protected`), and a batch read's Image entries are read as above. Any other argument key is not read, so a tool that names its file only there is not judged by that path.

Because the item under test is that extracted host, a `host`-matcher pattern
that carries a character or shape no host can hold never matches. The checks run
in this order, and the first to hold names the reason: a `/` (a scheme, a path or
a CIDR mask), an `@` (userinfo), IPv6 brackets (the pattern starts with `[` and
`_url_host` of the pattern yields an address holding a `:`, as `[::1]` and
`[::1]:443` both yield `::1`; `_url_host` unwraps them, so the item never has
them), or a port, meaning exactly one colon with a
non-empty text before it and only digits after. Exactly one colon is what tells a
port from an IPv6 literal, which always has two or more, so a bare `::1` or
`2001:db8::1` stays silent and so does a single-label `server`, while `server:443`
warns. The text before the colon must also hold no `*`, `?` or `[`: a glob can
absorb a colon, so `*:443` matches the item `fe80::443` that
`https://[fe80::443]/x` yields, and `*:443` or `web*:443` stays silent. Any other bracket is an fnmatch character class, which `_match_host`
honours, so `[ab].example.com`, `[a:].example.com` or
`web[0-9][0-9].corp.example` is live and stays silent: a colon inside a class
does not make it IPv6, since `_url_host` finds no host in `[a:].example.com`. Otherwise deadness is read off the pattern, not off `_url_host`: that function cuts a
bare IPv6 literal at its last colon (`::1` gives `:`) and a netloc at the first
`?` (`api?.skills.sh` gives `api`), so comparing its output to the pattern would
condemn live rules. The entry is dead: in deny mode the scope permits exactly what
the operator wrote it to block, and in allow mode it refuses it.
`ScopedRuleset.from_dict` therefore logs a warning (beside the Rule-1 dead-deny
one) naming the scope and the entry's position, such as `deny[0]`. It never logs
the pattern itself, because a pasted URL can carry userinfo, a signature or an
`?api_key=` query, and the warning fires on every boot. Only the list the mode
reads is checked: `allow` in allow mode, `deny` in deny mode. The warning names
the dead entry and its reason and offers no replacement host. It warns rather than
raising: refusing the document would turn one stale entry into a boot failure on
upgrade for a policy that loads today.
On a Windows gateway the same loader reports a `path` entry in the list the mode
reads whose expansion starts with exactly one separator (`/data/**`): it meets no
path on a drive letter, so the scope permits (deny mode) or refuses (allow mode)
the local path it names, while a remote-workspace target still meets it ("Path
matcher" above). A drive, a `//` or `\\` share prefix, a `~` or `$VAR`
that expands to a drive, and an unrooted glob stay silent, and matching is unchanged.
The loader also warns about a `path` entry, in the list the mode reads, that holds a one-character `[...]` class such as `[1]`. Such a class equals its one character, so it almost always stands for a folder spelled with brackets: `<w>/app[1]/**` matches `app1`, not the folder `app[1]`, so the scope permits (deny mode) or refuses (allow mode) the path the operator named. The check (`archetypes._names_bracket_folder`) reads the pattern alone and never the file system, as profile loading runs on the event loop; the escapes `[[]`, `[]]`, `[*]`, `[?]` and a negated class are left out, and a class of two or more characters (`app[0-9]`, `build[dev]`) stays silent. The warning names the scope and position, never the pattern, and gives the escape: `[[]` for a literal `[` (`app[[]1]`). Matching is unchanged.
A `host` deny judges two readings of the extracted host: as written, and without its trailing root dots (`_match_denied_host`, served through `_DENY_MATCHERS`). `example.test.` is the fully qualified spelling of `example.test` and a fetch to either reaches the same server, so `deny: [example.test]` refuses `https://example.test./x`, and the same holds for `external_access.registry_hosts`. An allow still compares the host as written, so an allow entry spelled with the dot keeps admitting that spelling. `_url_host` stays the only source of the item, so a URL with no network host (`file:`, `mailto:`) still yields no egress pair.

`on_tool_call(..., tool_kind=, raw_params=)` carries these from the ACP event
(`AcpEvent.tool_kind` / `.raw_tool_params`); the call sites thread them
(`llm_helpers`, `subagent`, `task_executor`, `task_planner`, dashboard
`chat_turn/tool_approval.py`, slack `handler`). **The `EVENT_PERMISSION_REQUEST` event the gate
runs on must carry `raw_tool_params`** — `acp/client_tool_events.py` caches the structured
rawInput at the ToolCall notification (`_tool_call_params`, keyed by
`toolCallId`) and `acp/client_permissions.py` attaches it to the later permission event, because that
message itself carries only a truncated title. Without this the two arg-derived
scopes would be inert in production.

The `kind` field is **spec-optional**: some ACP backends omit it (it arrives
`""`). `classify_tool_args` therefore falls back to the param SHAPE when the kind
is unknown — a `url` (and no shell `command`) → egress; a `path` (and no
`command`) → BOTH `filesystem.read` and `filesystem.write` (it cannot tell read
from write without the kind, so it applies both ceilings; an ungoverned one
permits, and a `command` param routes to the `commands` scope, never filesystem).

This keeps the existing always-on `is_sensitive_path` keystone (the fixed
credential/trust-root block) in force regardless — **and extends it**: the gate
also runs `is_sensitive_path` on the real `raw_params['path']` too, so an edit to
`~/.ssh`, `~/.aws`, or the governance trust-root files is blocked even when the
display title hides the path. The per-policy path/host rulesets compose **on
top** of this keystone.

> **`folders.*` vs `filesystem.*`.** The profile `folders.read`/`folders.write`
> are **aliases** of the policy `filesystem.read`/`filesystem.write` path scopes
> (the profile schema names them `folders`; the policy names them `filesystem`).
> They are normalized to `filesystem.*` at parse time (`_SCOPE_ALIASES`), so a
> profile's `folders.write` actually narrows the `filesystem.write` ceiling the
> gate queries (both present in one file → intersect). Without the alias they
> would land in separate control keys and silently fail to compose.

### Channels posture (per-transport identity ceiling)

`channels.posture.slack.allowed_channel_ids` (policy-only, `identifier` globs such
as `D*` for direct messages) names the Slack channels Crew may use (RFC
crew-lts-edition, appendix row "Slack channels"). `slack.channel_policy.channel_refusal`
reads the installed ceiling only (no file I/O) and is asked where a message comes
in (`slack.events`, after the origin check, audited as a denied `slack.message`)
and before every channel write of the real client (`post_message`, `post_blocks`,
`post_ephemeral`, `upload_file`, `start_stream`, which raise
`SlackChannelRefused`). Default-open with no policy or no leaf in an `oss` build;
an LTS build admits no channel until the policy names the leaf, and
refuses on an evaluation error. Edits and stream appends are checked too, so a
channel withdrawn mid-turn gets no further content, and each refused write is
audited (`slack.write`). A pure `!stop` stays exempt from the inbound check so a
withdrawn channel can still halt its turn; its notices are withheld there.
A code channel's id is unknown until Slack creates it, so before opening one the
code-channel routing asks `channel_policy.new_channel_refusal`, which admits it
only when the policy's patterns admit any id (`*`, `C*`); a list of explicit ids
keeps the request in its thread (audited as a denied `slack.code_channel.create`),
and the created id is checked again before the channel is bound. Every
`agents.conversations.*` write that names a channel (`CodeChannelsClient._call`;
the code-channel workspace's views and context bar) asks `channel_refusal`
before it is sent, as the real client's posts do.

`channels.posture.slack.allowed_enterprise_ids` (policy-only) is enforced in
`slack.enterprise.validate_enterprise`: a workspace must satisfy the governance
posture in ADDITION to the operator's `config.json`
`slack.allowed_enterprise_ids`. The posture is the **agent-unweakenable**
ceiling (the config allowlist is operator-editable; the policy posture is not).
Default-open when no policy posture is configured.

An **empty** id is fail-closed against a *pinned* leaf: Slack returns
`enterprise_id=""` for every non-Enterprise-Grid workspace, and an empty id
cannot satisfy an explicitly-configured allowlist, so it must be DENIED rather
than skipped. `_governance_posture_permits_workspace` distinguishes "leaf is
pinned" from "id is provided" by probing the posture with a sentinel value no
real id can equal: if the leaf is an allow-mode allowlist the sentinel is denied
(pinned → close), otherwise it permits (unpinned → the empty id is fine).

### Channels governance-status surface (read-only) + Settings greying

`GET /api/governance/channels` (`handlers_system.api_governance_channels`,
registered in `dashboard/routes/realtime.py`, behind the same dashboard token auth as the
sibling `/api/*` GETs) returns the effective per-channel `channels` policy
decision as a `{channel_type: bool | null}` map (`true` = permitted, `false` =
denied by policy, `null` = governance evaluation transiently FAILED → the UI shows
"policy status unavailable", NOT "Off by admin"), for example (illustrative, not
the full member list) `{"slack": true, "discord": false, "telegram": false}`. It calls
`governance_permits_each("channels", <members>, session_key=HOST_SESSION_KEY,
fail_closed=True)` once, which resolves the ceiling and profile one time (one read of
the profiles folder, not one per member) and judges each member as
`governance_permits` would, reading `Decision.permitted`
(default-missing-to-`False`); a fail-closed **evaluation-error** Decision (marked
by `rule == "default"` + a "governance error" reason) is surfaced as `null` rather
than `false`, so a transient failure is never mislabeled as an explicit admin
denial. The offload runs on the dedicated `governance_executor` (browser-
triggerable profile-store I/O must not pin the default DNS pool). This mirrors the **connect-time
host-transport gate** (`slack.gateway._channel_transport_permitted`), which uses
the same `_host` surface and also fails closed — so the viewer agrees with what
the gateway actually started. It is deliberately NOT the same surface as the
**outbound** messaging chokepoint (`mcp_core._vet_channel_governance`): that
chokepoint resolves the CALLER's session and app profile, so its per-send
decision is caller-specific and can differ from this host-surface snapshot (a
narrower app/task profile may deny an outbound send on a channel the host is
otherwise permitted to run). The members are derived from
the builtin channel registry (`handlers_system._channel_members()`:
`messaging.registry.governed_members(channels.builtin_channel_descriptors())`, every
builtin channel including host-managed ones), never a hardcoded divergent list. The per-member evaluation runs in a
thread-pool executor (`run_in_executor`) because `governance_permits` can read
profile files off disk — the aiohttp event loop is never blocked.

Read-only and byte-identical by default: with NO policy governing `channels`
(the standard OSS build) `governance_permits` returns `permitted=True` for every
member, so the endpoint returns all-true and the Settings UI is unchanged (every
channel tab fully enabled).

The dashboard Settings UI consumes this map to make the channel tabs
governance-aware: in the single Channels tab (`ChannelsPanel`, a list-detail
view), a policy-denied channel's list row shows an **"Off by admin" chip (greyed,
NOT hidden)** and its detail pane renders a disabled-by-policy state (lock icon +
explanation) instead of the editable bot-token form — so a user isn't confused by
a form that silently does nothing, and cannot save config that would never take
effect. **Slack is governed like every other channel** (it is NOT exempt): its
inbound message + tool-approval + review-action + OPTIONS-choice chokepoints call
`channel_inbound_permitted("slack")`, so a `channels` policy denying `slack`
blocks it and the row is marked "Off by admin" to match. (The direct
cron/heartbeat outbound posts remain a separate follow-up; outbound sends via the
messaging tool already pass `_vet_channel_governance`. Every transport is also gated
at connect time by `slack.gateway._channel_transport_permitted`; Slack calls it from
`_connect_slack` because it owns its socket-client lifecycle.) Default OSS build (no
policy) → every channel permitted → nothing greyed.

**Gate placement — BEFORE side effects, not just before the turn.** The inbound
gate for the native Slack path lives in `slack.events._route_message`, placed
right after the auth / interceptor / activation-off checks and BEFORE the first
observable side effect: display-name lookups, audio transcription, image/file
download, `channel_history.push` (denied content must never be recorded — a later
ALLOWED turn in the channel could otherwise pull it into agent context), the
`!restart` bang alias (a gateway restart), and session queueing/dispatch.
`handle_message` keeps its own gate as defense-in-depth for its OTHER entry points
(interaction re-dispatch, synthetic sends). **`!stop` (cancellation) is the sole
exemption** — a denied channel must still be able to halt a runaway session it
previously started; `!restart` is NOT cancellation and stays gated.

The exemption is **channel-neutral**, not Slack-only. `messaging/dispatch_admission.py`'s
`inbound_permitted(channel_type, *, text, has_attachments)` carries it for every
channel on the shared pipeline, via `is_pure_cancel()`. Two properties make it
safe to state that broadly. The match is whole-message, so `/stop the presses`
is an ordinary sentence rather than a cancel, and an ATTACHMENT-bearing message
is never exempt: a channel that fetches media after authorization would
otherwise let a denied channel trigger a download by attaching a file to the one
word that skips the gate. Both arguments default to the gated behaviour, so a
caller that does not pass them is unchanged. This matters most where the channel
has no widgets: with `max_buttons=0` a typed `/stop` is the only cancel
affordance the operator has. The Discord, Feishu, iMessage, Teams, Telegram, Webex,
WeCom and Weixin dispatchers pass `text` only when their own `parse_command` reads the
message as `stop` (Feishu, Webex and WeCom after removing the bot's @mention, Telegram
after removing its own `@username`; never for a Teams or Webex card press, and never for
drained turn content), so a cancel word another channel spells, such as `!stop`, keeps
the strict gate instead of passing into the busy path's steer. Discord's `/stop` slash
command passes the same gate as `!stop`, and a Telegram stop is never taken as the
answer to a bridged approval note. WhatsApp passes its text as is.

`_CANCEL_ALIASES` is the recognised set, and it is a MIRROR of the per-channel
command tables (`/stop`, `/cancel`, Discord's `!` bang forms, WeCom's `停止`),
which is the one thing about this exemption that has actually gone wrong: WeCom
shipped `停止` in its own table and on its `/help` card while the shared set knew
only the ASCII spellings, leaving a denied WeCom conversation with no reachable
off-switch in the language that channel exists for. Deriving the union in
`messaging/` would invert the dependency — the shared layer importing all nine
channel packages — so the tripwire is a test
(`test_messaging_dispatch.py::test_the_shared_set_covers_the_channel_command_tables`)
which DISCOVERS the channel tables by walking the packages, checks both
directions (an alias no channel accepts is an exemption granted to a dead word),
and fails on a table shape it cannot parse rather than skipping it. An earlier
version named Discord and Telegram by hand and was blind to the three channels
that diverged, which is the same mirror one level up. The OPTIONS
Send / legacy-choice buttons are gated at dispatch BEFORE they edit/post the
selection to the channel (their re-dispatched turn is gated too, but the message
edit precedes it); the spent-marker `_done_` no-op posts nothing and stays exempt.

**Tool-approval REJECT is honored, not dropped.** A `channels` deny blocks
APPROVE/TRUST presses outright, but an explicit REJECT press (Slack transport +
native `reject_tool`, Discord `a:…:0`, Telegram `a:…:0`) is allowed through to
RESOLVE the pending approval as refused (`False`). A reject is itself a denial —
exactly what the policy wants — and silently dropping it would strand the kiro-cli
approval future until it times out (`agent.tool_approval_timeout_secs` on Slack
and Discord, 300 s on Telegram) with the tool neither run nor cleanly refused. So a blocked APPROVE on a governed-off channel also resolves the future
as denied (prompt refusal) rather than returning without resolving.

### Governance policy viewer (`GET /api/governance/policy`)

`GET /api/governance/policy` (`handlers/security_governance_policy.build_governance_policy_snapshot`,
registered in `dashboard/routes/system.py`, same dashboard-token auth) returns the
effective ceiling across ALL scopes on the **host surface**, for the read-only
Settings → Security viewer. It iterates `SCOPE_CATALOG` (so it auto-covers any
scope a release or the companion registers), intersects each boot-frozen POLICY
control with the host-surface PROFILE control using the model's own
`_compose_controls`, and reports
`{scope, archetype, governed, source, scope_note, detail}` per scope plus
`{version, has_policy, profile, surface, other_bound_surfaces, fallback_profiles,
unknown_profile_scopes, distribution, unavailable}`.

**A policy-only scope reads no profile.** For a scope in
`edition_locks.POLICY_ONLY_SCOPES` (the scopes `policy_permits` answers from the
installed ceiling alone, such as `capabilities.computer_use`, `bind_address` and
`dashboard_origins`) the snapshot skips the host profile's control, so the row
reports the policy control or `ungoverned`, which is what is enforced. A host
profile row for such a scope still loads and changes nothing.
`test_governance_policy_viewer_policy_only.py` fails when a scope passed to
`policy_permits` in `src/` is missing from the set (`network.egress` is exempt:
the host gate also resolves it with the profile).

**A row describes ONE surface, and must say which.** The host profile governs
in-process host actions, so it legitimately pins capabilities the host process
never performs — `cron`, `messaging`, `spawn` — OFF, while the surfaces that do
perform them enable them under their own profiles. Rendering such a row as an
unqualified "disabled by policy" therefore reports a *working* feature as
switched off. Two fields keep that honest:

- **`scope_note`** — `host_profile` when the host-surface profile contributes to
  the row (`source` of `profile` or `policy+profile`), so the value is that one
  surface's posture; `policy_wide` when POLICY alone governs, which does apply to
  every surface; `""` when ungoverned. A string enum, not a rendered sentence, so
  the frontend maps it to a translated string and no English ships in a JSON body.
- **`other_bound_surfaces`** — surface ids other than `host` that carry their own
  bound profile (from `governance_profiles.bound_surfaces()`). **Names only**, no
  control, count, or rule from those profiles, so the POSTURE-only boundary below
  is unchanged. This answers the question a host-scoped row provokes: *is cron
  really off, or is that just the host's ceiling?*
- **`fallback_profiles`** — file stems of every profile currently replaced by the
  fallback built-in — deny-all by default, or the policy's declared `fallback`
  profile (from `governance_profiles.fallback_profile_names()`), sorted.
  **Names only**, same exposure contract as `other_bound_surfaces`: a stem is not
  rule content, so the POSTURE-only boundary is unchanged. `_reload` substitutes
  that built-in at three sites — a present-but-unreadable file, a file whose JSON
  or schema does not parse, and a file that parses but `extends` a parent that is
  missing or chained — and enforcement is correct in all three. A profile that
  `extends` a parent substituted at the first two sites is composed over that
  substitute, so it is listed here too (a child of a parent substituted at the
  third site is itself substituted there). What is NOT correct
  without this field is the *display*: the substitute reports `source: "profile"`,
  so an unusable file renders identically to a deliberate operator lockdown, and an
  operator has to read server logs to tell them apart.

  Reported as the whole SET rather than a flag for the host-resolved profile, for
  two reasons. A bound non-host profile deny-alls its own surface just as silently
  while appearing in `other_bound_surfaces` looking healthy. And a flag derived by
  matching a resolved profile's declared `name` against file stems mislabels a
  profile whose name collides with a broken sibling's stem, whereas these ARE the
  stems.

  One documented gap: a first-ever load of an unreadable file has no salvageable
  bind, so it is an UNBOUND deny-all. Its stem appears here, but no surface
  resolves to it — that surface falls back to the ceiling rather than being denied.

**Posture, not contents (security boundary).** The serialized `detail` carries
only POSTURE — set `mode`, entry COUNTS (`allow_count`/`deny_count`),
capability `enabled` + inner scope names, ordinal `floor` — and NEVER the rule
CONTENTS (the allow/deny globs, command patterns). This is deliberate: the
dashboard is reachable by the agent's own browser tooling (the `browser` tool
drives the user's own Chrome through the gateway relay), and `security_policy.json` /
`profiles` are on the `is_sensitive_path` keystone, so the agent's file tools refuse
to read them and no sandbox mode lets the agent write them (they are OS read-only).
They are still OS-readable by design, so posture-only serialization is
defense-in-depth, not a confidentiality boundary: it keeps the exact deny patterns
off one more surface the agent can reach. The human operator reads the authoritative contents from
the policy files directly (outside the sandbox); the viewer shows only which
scopes are governed and how strict they are. The snapshot is **host-surface
scoped** — narrower profiles bound to a specific surface/app/task can tighten a
scope further at runtime, which the viewer states explicitly. Fail-SAFE for
DISPLAY: any resolution error yields a well-formed `unavailable: true` response
(the frontend also treats a fetch error as unavailable) rather than raising or
mislabeling the ceiling as absent — enforcement is server-side and unaffected.

### Audit

Every new chokepoint denial emits a `governance_decision` SEL record (file-
backed, so safe even in the stdio MCP server) via `log_governance_decision`,
matching the host-gate deny path — so cron/script-hook/memory/channel/app
denials leave the same forensic trail.

### Scope boundaries (documented, not gaps)

- **`network.egress` governs the dedicated fetch tool only.** A `fetch`
  tool-kind call is classified to `network.egress` by host. Command-driven
  egress (`curl`/`wget`/`nc` inside a Bash tool) arrives as `tool_kind ==
  "execute"` and is governed by the **`commands`** scope (the command body),
  not `network.egress` — a policy that wants to bound shell egress denies the
  relevant `commands` patterns. This is the same plane split the rest of the
  model uses (a shell command is a `commands` item, never re-parsed into its
  sub-effects).
  [`docs/guides/assets/security-policy.example.json`](../../guides/assets/security-policy.example.json)
  shows both scopes set together, but read it as **egress defense-in-depth,
  not a bounded egress guarantee**: a `commands` deny list is a finite set of
  known patterns, not an allow-shaped ceiling, so it cannot enumerate every
  network-capable tool (`python`, `ssh`, `git`, `pip`, `openssl s_client`, a
  `curl` invocation with no `://` in it, or a piped/absolute-path
  invocation of any of the above), and it says nothing about the web terminal
  PTY, which is an ungoverned plane by design (see below). A deployment that
  needs an actual bound on where the host can reach should treat the example
  as a starting point for defense-in-depth, not as sufficient on its own.
  An ordinary `commands` deny pattern is a case-sensitive `fnmatchcase` over the command text (`matching._match_command`; only a pin-only built-in rule's pattern is judged on the argv instead, `matching._match_denied_command` through `argv_rule_hit`, and a pattern that is not a built-in rule's own pattern pins nothing in the security gate, `denied_rules._resolved_pin_ids`), so it also misses other spellings of a command it names: added quotes (`c''url`, `"curl"`), a wrapper (`env curl`, `cmd /c curl`), a path (`/usr/bin/curl`), a Windows alias (`iwr`, `Invoke-WebRequest`) and a cmd caret (`c^url`). An allow-mode `commands` list refuses command text it does not match, each of those spellings included. It matches the whole command line, so a chain whose text matches an allowed glob passes, unless `command_chains` is `each`, which also asks about each command of the chain (`evaluator.command_chain_refusal`). Neither setting bounds where an allowed command connects: `network.egress` governs the fetch tool only (above).
  One gateway-side egress is governed by host besides the fetch tool: the
  remote session git proxy (`remote_session/git_gateway.py`) asks
  `vet_and_audit("network.egress", <host>, agent=<calling agent>, fail_closed=True)` (`github.com`,
  `gitlab.com`, `bitbucket.org` or `dev.azure.com`) before every request it
  carries upstream on a remote session's behalf, because there the GATEWAY is
  the one reaching out, with its own credential. `AcpProvider` supplies the
  calling agent to proxy startup; the channel keeps it independently of guest
  frames. Missing identity refuses forwarding, and the audited seam passes it
  into the existing task-profile resolution before intersecting the policy ceiling.
  Separately: once a `commands` deny pattern is adopted into policy, it
  becomes a force-pin via `resolve_pinned_commands` (ceiling pins ∪ profile
  pins, union not override) — a user cannot locally opt out of a pinned rule
  the way they can an unpinned one, so an operator copying the example should
  expect its deny rows to be effectively permanent for anyone bound by that
  policy, not something end users can narrow per-rule.
- **`filesystem.read` / `filesystem.write` govern the file tools, not the
  shell.** A `read` tool-kind call is classified to `filesystem.read` by path
  and an `edit` call to `filesystem.write`; a call with no kind (or a kind the
  gate does not know) that carries a path and no `command` is asked in both.
  A shell command (`cat`, `type` or `Get-Content` inside a Bash tool) arrives
  as `tool_kind == "execute"` and is governed by the **`commands`** scope (the
  command body), not `filesystem.*`: the paths its text names are never read
  as `filesystem.*` items, so a `filesystem.read` deny refuses a read-tool
  call whose path matches one of its patterns and is not asked about a shell
  command that names the same path. This is the plane split of the egress
  bullet above (a shell command is a `commands` item, never re-parsed into
  its sub-effects). A policy that wants to bound what a shell reads or writes
  denies the relevant `commands` patterns, as defense-in-depth and not a
  bounded guarantee: a `commands` deny list is a finite set of known
  patterns, not an allow-shaped ceiling. What a shell process can reach at
  runtime rests on the OS sandbox, where one applies, and the sandbox reads
  no `filesystem.*` rule.
- **Per-app profile binding via MCP chokepoints is best-effort.** The managed
  `kirocrew-core` MCP server is spawned by kiro-cli, not by an app backend, so
  `KIROCREW_APP_NAME` is absent there — `learn_add`/`send_message` resolve the
  per-SURFACE profile + policy ceiling (the enforced path), not a per-app
  profile. An app's own in-process tool calls (which carry `KIROCREW_APP_NAME`)
  do bind a per-app profile. App blast-radius is contained today by the `apps`
  activation allowlist + per-surface profiles.
- **A harness whose MCP calls carry no identity is refused before it mounts.** An
  OpenCode-family MCP call carries only its fused `<server>_<tool>` title, so the `mcp`
  scope is never asked about it. `governance.mcp_scope_governed_now()` answers whether
  the ceiling or any configured profile constrains `mcp` at all (scope-level,
  fail-closed; a deny-mode ruleset with no patterns does not count), and a `mimocode`
  session that would mount any server is refused at launch and stopped mid-session
  when the answer turns yes (acp-client.md, MiMo Code). `opencode` does not ask it yet.
- **Shell GUI automation is a `commands` item, never re-parsed.** `osascript`,
  `cliclick`, `xdotool`, `ydotool`, `wtype`, `screencapture`, `scrot`, `grim`,
  `import -window` and `nircmd` inside a Bash tool are governed by the
  **`commands`** scope on the command body — no `computer_use.*` scope applies to
  them, because a shell command is never decomposed into its GUI sub-effects. A
  fleet banning computer use must also deny those `commands` patterns (see the
  copy-pasteable fleet-ban policy below); a deny-mode `commands` pattern also
  becomes an un-opt-out-able force-pin via `resolve_pinned_commands`.
- **The web terminal PTY is an ungoverned plane today.**
  `dashboard/handlers/terminal.py` spawns a real PTY, and neither it nor its
  `terminal_*` owners contain any `is_denied` / `is_sensitive_bash_command` /
  per-command governance call, so
  `screencapture` typed into it is bounded by neither the `commands` scope nor
  any `computer_use.*` scope. It is an operator-only surface. Routing PTY input
  through the same effective-deny floor as `on_tool_call` is tracked as its own
  follow-up; do not describe computer-use governance as covering it. The one
  policy control it has is all-or-nothing: a stated `boot.allow_terminal` that is
  not `true` refuses every terminal route and ends open shells when a refresh
  installs it; a policy that leaves the key out has no say, and so does a
  translated enterprise document, whose stated value is read as left out.
- **Raster capture has two channels and neither is governed.** Computer use has no
  `observations` scope any more, and the `browser` tool's `screenshot` op sits
  behind `capabilities.browse`, not behind computer-use governance. A fleet that
  means "no raster capture" must deny `@kirocrew-computer` via the `mcp` scope
  **and** the browser CLI via the `commands` scope.
- **The `mcp`-scope deny is the only per-tool governance lever over computer use, and
  it is keyed on a renameable alias.** `mcp.deny: ["@kirocrew-computer"]` works on
  unmodified shipped code, but the server key is derived by `mcp_server_alias()` from
  an agent-mutable config: verified `mcp__kirocrew-computer2__click` and
  `mcp__cu__click` both PERMIT under that deny. The authoritative ban
  is the `capabilities.computer_use` row with `enabled: false` (or, in an LTS build, a
  policy that does not name it); treat the alias deny as best-effort. See [Computer use has one
  on/off row](#computer-use-has-one-onoff-row-deliberately).
- **Cursor Motion has no governance row, and deliberately gets none.** The
  fake-cursor desktop overlay (`computer_use/overlay*.py`) grants the agent
  *nothing*: it draws an image, it does not move the pointer, it cannot deliver
  input, and it is invisible to `screencapture` so it cannot even alter what the
  model reads. It is a `config.json` display preference
  (`computer_use.cursor_motion`, default OFF), and adding a scope for it would
  imply an authorization decision where there is no capability to authorize.
  The real pointer path (`click_method: "global"`, which warps the operator's
  physical cursor) has no row either — it is reachable whenever the feature is on,
  and is audited under its own SEL `tool_kind` rather than gated.
- **`kirocrew computer call` is subject to the same checks as an agent call.** The
  CLI harness routes through the same `computer_use.tools.dispatch_tool` chokepoint,
  so the keystone enable and the target policy apply to it, bound to the attended
  `cli` surface (session key `cli_chat`). There is nothing governance-side left for a
  policy author to bind to it.
- **`approval_mode`** — the ordinal is parsed and **boot-floor-checked** (a
  profile looser than the policy mark aborts boot, like `sandbox.min_level`), but
  no approval chokepoint clamps the *live* approval pipeline through it yet: the
  live approval vocabulary (`""`/`auto` in cron; the dashboard trust toggles) is
  not yet reconciled onto the `yolo < auto < interactive` scale. The boot floor
  is the enforced half; the live clamp is the reserved half. Wiring it is the one
  genuinely-architectural follow-up, and it feeds the resolution point that already
  exists rather than adding a second one (see "`approval_modes` is the single
  precedence point" under that scope).

  `approval_mode` is the only row on the `approval` scale (computer use has no
  `approval` row), and its live clamp is the reserved half.
- **Windows has no machine-policy managed tier today, so the central ceiling is
  advisory against a local account.** There is no machine-scoped policy pin on
  Windows, so `resolve_distribution`
  ([`src/kiro_crew/platform/policy_distribution_source.py`](../../../src/kiro_crew/platform/policy_distribution_source.py))
  lets a per-setting environment override stand: a standard user can set the
  `KIROCREW_POLICY_URL` environment variable to a document of their own and
  replace the whole central rung. Read the Windows guidance accordingly —
  central distribution is the **recommended substitute, not a guarantee** that a
  person using the laptop cannot loosen the ceiling. The intended machine-policy
  managed tier (an `HKLM\SOFTWARE\Policies` registry rung read via `winreg`,
  which an environment variable cannot redirect) is design-of-record, not
  shipped; see [the central-governance-ceiling
  RFC](../../request-for-change/rfc-central-governance-ceiling.md) for that step.
- **macOS has no machine-policy managed tier today either, and the intended design
  reads only a Computer-Level / device-channel managed profile as the machine
  rung.** No managed-profile reader exists on main; see [the
  central-governance-ceiling
  RFC](../../request-for-change/rfc-central-governance-ceiling.md) for that step —
  it is design-of-record, not shipped. The design calls for a managed profile to be
  deployed at Computer Level (Jamf) or through the device channel (Intune) to be
  read as the machine tier. A profile deployed at Jamf **User Level** or through
  Intune's **user channel** would land at a per-user path and would **not** be read
  as the machine tier, so once built the host would govern from a local tier
  without raising an error — the same silent-fallback shape as the Windows
  advisory case above. Whether a user-level profile should be deliberately
  ignored or read as a lower-than-machine rung is an open design question tracked
  in that RFC.

> **Capability `profile-absence` semantics (deliberate deviation from spec A.4
> rule 8).** The spec says a profile that OMITS a capability defaults it to
> `false`. Kiro Crew instead treats an omitted scope as *not governed by the
> profile* (truth-table "not-governed" → bounded by policy alone), because the
> stricter reading would turn every minimal profile (e.g. one that governs only
> `tools`) into a near-deny-all of all capabilities. To disable a capability a
> profile sets `enabled: false` explicitly, or uses the deny-all built-in. This
> is intentional and documented here rather than silently divergent.

The **enforced** scopes in v1 are: `tools`, `mcp`, `mcp_servers` (which MCP servers
may be added and started, by address, package or command), `commands` (host gate + cron
command body + the enterprise force-pin for built-in denied-command rules, see
below), `command_chains` (each command of a shell chain, at the host gate and
for a cron command body), `filesystem.read` / `filesystem.write` / `folders.*` and
`network.egress` (host gate via tool kind + args), `channels` (per-transport at
the messaging chokepoint AND at transport startup), `apps` (app
activation), `agent_backend` (which ACP harness a deployment may select —
materialised by narrowing the `acp_backends` registry at each process boot),
`approval_modes` (the `trust_reads`, `trust` and `yolo` modes), `yolo_duration`
(the `permanent` and `until_shutdown` no-expiry choices), `sandbox.min_level`
(ordinal floor at `wrap_argv`), `approval_mode` (boot floor only), and every capability
gate — `capabilities.spawn`, `capabilities.messaging`, `capabilities.cron`,
`capabilities.memory_writes`, `capabilities.script_hooks`,
`capabilities.browse` (default on; one deny turns the whole browser off. It is
asked at the `browser` MCP tool's dispatch chokepoint in the shim, which never
falls back to another driver, and again, fail-closed, in the gateway
(`browser_harness/governance.py`): at every `/api/browser/*` route that drives,
shows or installs the browser (the op route, takeover claim and input, "Open
live", the replay, a quick ask's answer and poll, the hand-back poll, Settings'
status, install and connect, and the startup auto-install), at the engine's own
start and at every helper it runs, so a deny that lands mid-op ends it and stops
the running browser. Only the routes that end something stay open under a deny
(`input/release`, `live/close`, `browser/disconnect`). Every refusal is 403
`policy_denied`; `GET /api/dashboard/config` reports the answer as
`browse_enabled`, and Settings → Browser and the live card then show one policy
line with no install or takeover control. An agent's own `task` profile is asked
once, at an op's start, and its refusal ends that op only, with no stop; see
"Profile resolution + binding"),
`capabilities.publish` (artifact publish chokepoint — see below),
`capabilities.agentcore` (opt-in agent workload identity + Gateway MCP —
see below),
`capabilities.theme_persona` / `capabilities.theme_install`,
`capabilities.mobile_connect` (phone-connection methods: filters the
`GET /api/mobile-connect/methods` listing AND is re-checked fail-closed inside
both credential-mint endpoints — `/api/tailnet/mobile/qr` and
`/api/auth/mobile-link` — via `mint_denied_reason`, because a filtered list is
presentation, never the control. The mint re-check enforces TWO controls
fail-closed: the method must exist in the active `mobile_connect` provider's
set (an edition that removed a method disabled it — a direct POST does not
out-rank the seam), and governance must permit it. Default-allow standalone; a `methods` ruleset
narrows to individual method ids — `methods:tailnet_qr`, `methods:login_link`.
The default methods deliberately use ONE spelling for id and kind
(`tailnet_qr`, `login_link`), so a ruleset written against either binds; an
edition contributing its own method must keep that property or document its
ids. The built-in mint endpoints ARE the built-in methods — an edition adding
a new method ships its own mint endpoint and frontend renderer alongside its
descriptor. Every decision, list and mint alike, is SEL-audited through
`vet_and_audit`. Denying everything hides the dashboard's "Connect your phone"
entry; the method rows themselves come from the `mobile_connect` CPP seam —
see `platform-context.md`), and
`capabilities.telemetry` (the anonymous beacon: send gate + both write
chokepoints — **policy layer only**, see below), `capabilities.tailnet_origin`
(the tailnet CLI/origin derivation, publish action, and enabling config writes —
**policy layer only**, see below), and
`capabilities.social_share` (the dashboard's "Share as image" entry — read
through `GET /api/dashboard/config`, every layer honoured, every decision
audited; see below), and `capabilities.memory_cloud_sync` (copying Crew's saved
memory to the signed-in Kiro account and loading it from there — every entry
point that would send a request plus both write paths of the setting, **policy
layer only**; see below), and `capabilities.feature_videos_download` (fetching the
signed feature-video manifest and its media from the vendor CDN — three
chokepoints, every layer honoured; see below), and `capabilities.decisions` (the
Jev decision seam's paid external egress — the consent PUT plus the gate's own
keystone read, every layer honoured; see below), and
`capabilities.decisions_local` (a local decision-model preset, which only narrows
`capabilities.decisions`; see [the Jev decision seam](#the-jev-decision-seam--capabilitiesdecisions)), and
`capabilities.kiro_cloud_sessions` (retired: the Kiro Cloud Sessions provider it
gated was removed, so nothing reads it. The catalog and baseline rows stay as
inert data so a policy that names it still parses, since an unknown governed key
fails the whole policy closed and the row has no `RETIRED_SCOPES` successor),
and `capabilities.credential_redaction_off` (opt-in, `capability_default=False`; it is the one
credential-redaction row, whatever path the setting reaches: on a host whose policy governs any
scope, credential redaction is ON, whatever the owner stored and whatever the default, unless the
TOP policy tier names this row `enabled: true`.
`security.redaction_switch.owner_may_disable` reads it at the policy layer only
(`policy_level_control`, so an LTS build reads the baseline's off; a profile does not take
part), an unreadable ceiling keeps redaction on, and a folded ceiling (`lower_tier_folded`)
also keeps it on, even when the top tier named the row itself, because the fold does not say
which tier named it. Every reader and writer returns the state in force under this rule; the
PUT refuses OFF with 403 `credential_redaction_locked_by_policy` and a `governance_decision`
row naming the row. What the setting then does is in [security](security.md), "Owner's
credential-redaction setting"). The row governs the one setting on every path, so a policy that
grants it lets the owner turn all credential redaction off.
`capabilities.credential_redaction_seams_off`, the row of the output-seams switch that setting
absorbed, is retired (`governance_parts.catalog.RETIRED_SCOPES`): a policy or profile that still
names it, nested under `capabilities` or as one flat dotted key, loads with a warning; a grant of it grants nothing, and any other value of it is read as
a deny of `capabilities.credential_redaction_off`, so retiring the row never loosens a ceiling.
An administrator's explicit deny of the retired row is never dropped: it denies the setting even
beside a grant of `capabilities.credential_redaction_off`, in either order (tightest wins). The
widening applies to grants only. A policy that names only retired rows still governs the host
(`GovernanceCeiling.retired_rows`): their grant grants nothing, so the setting reads as ON until
the policy grants `capabilities.credential_redaction_off`.
Only the live `approval_mode` clamp remains reserved.

The `commands` scope now **doubles as the enterprise force-pin** for built-in
denied-command rules. A deny-mode `commands` ScopedRuleset's `deny` patterns are
projected as force-pins via `GovernanceCeiling.pinned_command_patterns()` /
`Profile.pinned_command_patterns()`, unioned by `resolve_pinned_commands(ceiling,
profile)` (order-preserving, deduped — deny composes by union, tightest-wins).
`hooks.py` unions these into the effective denied set, so an operator's
`security_policy.json` `commands.deny` patterns are **un-opt-out-able**: they
apply regardless of the user's `denied_commands.json` `disable_all` /
`disabled_ids`, because governance is Level-1 POLICY and the keystone opt-out is
operator-editable (agent-unwritable) state. This is `effective = POLICY ∩ PROFILE`,
tightest-wins, applied to command denials. Only deny-mode entries become pins;
an allow-mode `commands` allowlist is a deny-by-default gate enforced solely by
`gate_decision` and is NOT projected as a pin (the accessor returns `()`).
Because `security_policy.json` is on the `_SENSITIVE_HOME_DIRS` keystone (the
agent cannot write it — `assert_governance_paths_protected`), a pin is
un-opt-out-able by construction. NOTE: the governance `command` matcher is
case-sensitive `fnmatchcase` while the security union matches case-insensitively.
For the pin-only ADA print row, deny-mode command matching resolves the persisted
pattern to its built-in id and uses the same argv predicate as the security gate.
This preserves profile-scoped pins without changing other patterns or allow-mode
matching; unpinned profiles still permit the command.
A pin is an independent ceiling that *covers the same command*, not literally the
same rule string. Double coverage (gate + security union) is intended and
harmless — both only deny. New public surface (reflected in `__all__`):
`COMMANDS_SCOPE`, `resolve_pinned_commands`; purely additive — no new
`SCOPE_CATALOG` row and no change to `resolve`/`gate_decision`/`load_security_policy`.

Two accessors in `security/denied_rules.py` (imported as `kiro_crew.security`) keep enforcement and display correctly scoped:
`pinned_builtin_command_ids()` (ENFORCEMENT) resolves the **active ceiling
only** — the hooks gate force-re-adds these so a user opt-out can't weaken a
*ceiling* pin, but it does NOT union other profiles' pins (a profile-A pin must
not force-enforce for profile B / a no-profile session; per-profile command
enforcement is the gate's bound-profile `_governance_denial` deny plane).
`pinned_builtin_command_ids_for_snapshot()` (DISPLAY) unions the ceiling pins
with **all** loaded profiles' pins (`all_profile_pinned_commands()`) for the
surface-agnostic Settings > Security snapshot + the builtin-toggle 409 check, so
a rule pinned by any profile renders locked and rejects a disable rather than
surfacing a no-op opt-out (UI success while the bound-profile gate still denies).
Display-only union — it does not widen enforcement.

`capabilities.agentcore` is a `CapabilityGate` (opt-in: `capability_default=False`,
like `capabilities.publish` / `capabilities.messaging`). It is a catalog data row
only — the evaluator is untouched. The inner `posture` field is policy data, not
a second scope and not a `CapabilityGate` field (`additionalProperties: false`
stays `enabled` + `scopes`): `workload` or `login`. An `enabled: true` document
with a missing or unknown `posture` fails closed — the row is treated as
disabled, or boot aborts when `boot.fail_closed`. A disabled or omitted row
does not require `posture`.

`CapabilityGate.from_dict` rejects a non-boolean `enabled` the same way
`ScopedRuleset.mode` rejects an unknown mode: `enabled: "false"` is not
coerced with `bool()`, and a present `enabled: null` is not treated as
absent. The default applies only when the key is omitted. The raise is
unconditional (including `boot.fail_closed=false`) and applies to every
capability row, not just `agentcore` — several catalog scopes default ON, so
a stringly-typed or null disable must not turn into a permit.

The composed posture is a **policy-only** ceiling side field
(`GovernanceCeiling.agentcore_identity_posture`, Rule 6 — same shape as Slack
`channels.posture` and `updates`). A profile may enable or disable the
capability (tightest-wins on `enabled`) but cannot carry `posture`,
`gateway_url`, or `workload_name`: those keys are rejected at parse, the same
fail-closed raise as `ScopedMap.posture` / `updates` / `fallback`.
Enable-without-posture is the legal profile shape; it cannot turn the seam on
alone, because an omitted policy has no stored posture. Read the composed
value through the public helper
`agentcore_posture(ceiling) -> "workload" | "login" | None` — do not re-parse
raw policy JSON. The helper returns the stored posture only when the
capability is enabled with a known value; `None` when the ceiling is missing,
the capability is omitted, disabled, or fail-closed-disabled.

`gateway_url` (https MCP URL, no credentials, no fragment, no internal
whitespace) and `workload_name`
(3–255 of `[A-Za-z0-9_.-]`) are the same policy-only shape. Validators live
in `platform/agentcore_schema.py` so policy parse does not import AWS.
Consumption ANDs three conjuncts: the `agent_identity` adapter is on,
governance permits `capabilities.agentcore`, and `agentcore_posture(ceiling)`
is a known value. The public `DefaultAgentIdentityProvider` is disabled, so a
standalone host with no policy is unchanged. Later stack PRs consult this row
at rebuild / Gateway injection; naming it here is what lets a policy pin the
capability before those chokepoints land.

`capabilities.publish` is a `CapabilityGate` (opt-in: `capability_default=False`)
with an inner `destinations` `ScopedRuleset` (`identifier` matcher) bounding
which publish-provider ids are allowed once the capability is on — the direct
analogue of `capabilities.spawn`'s `agents` ruleset. It is enforced at a Plane-C
out-of-band chokepoint — `publish_governance.publish_denied_reason` — NOT at the
host PreToolUse gate: publishing is a user-driven dashboard HTTP action ("NOT LLM
tools"), so the title-gate never sees it. The chokepoint calls
`governance_permits("capabilities.publish", "destinations:<provider_id>", …)`
BEFORE dispatching to the provider, and additionally honours the standalone
operator's `publish.allowed_destinations` config allowlist (default-open,
narrow-only — config can never widen past the ceiling, mirroring the Slack
enterprise allowlist). This scope is distinct from the `git push` deny FLOOR and
from `network.egress`: `capabilities.publish.enabled: true` never re-enables git
publish (the floor is ADD-only and unconditional) nor a fetch host. WHO
implements a destination is the orthogonal CPP `PublishRegistry` seam; governance
decides only WHETHER + to WHERE, and runs first.

Callers (one decision, several surfaces — the helper lives in its own module so a
second surface cannot grow a drifting copy):

| Surface | Destination id | On deny |
|---|---|---|
| `api_artifact_publish` + its sharing/review siblings (`handlers/artifacts_parts/`: `publish_sharing.py`, with the comment, remote and update routes in `artifact_comments.py`, `remote_artifacts.py` and `create_update.py`, via the `_publish_governance_denied` alias in `handlers/artifacts_parts/route_plumbing.py`) | the requested/effective `publication.provider` | 403 |
| `GET /api/publish-providers` (`apps/routes_listing.py`) | `deploy-web-aws` | the row is omitted, so the button never renders |
| `POST /api/deploy/deploy` (`deploy/handlers.py`) | `deploy-web-aws` | 403, audited `deploy/denied` |
| `POST /api/deploy/pending/{id}/confirm` | `deploy-web-aws` | 403 BEFORE `claim_pending`, so a denied confirm does not consume the entry |
| Every artifact send, LTS only (`publish_provider._gate_sends`, deciding in `publish_governance.dispatch_denied_reason`) | the registry key the provider was resolved under | `PublishDeniedError`, 403 |

The artifact rows above decide on the `publication.provider` the handler read from the artifact's `meta.json`, and `publish_sync` reads that file again before it sends. The agent can write that file, so in an LTS build the decision is taken again where the bytes leave. `get_provider` wraps every send method of the provider it builds (`publish`, `push_version`, `update_sharing` and the five comment writes), and each call asks the same ceiling and allowlist for the key the provider serves, which is the destination actually used. The session comes from the request: `_non_owner_refusal`, which every artifact write route calls first, binds its `X-Session-Key` in a context variable. A send with no bound request is refused. Reads and `unpublish` are not gated, so a withdrawal is never refused. The `oss` build does not wrap the provider.

The deploy-path callers are what make the public-web destination genuinely
closable: hiding the provider row alone would be presentation, not a control
(the endpoint is reachable directly, and the `deploy_artifact` MCP preview goes
through `/api/deploy/deploy` too), and gating only the initial deploy would leave
a pending entry created before the ceiling changed still confirmable. Because the
deploy path shares `publish.allowed_destinations`, an operator who had already
narrowed that list for the registry must add `deploy-web-aws` to keep deploying —
intentional: the list states which destinations are permitted, and the core
deploy provider is not exempt from it.

**Regions, audience and accounts.** Three more inner lists (`identifier` matcher) bound where a deploy writes and who may read what is published (RFC [crew-lts-edition](../../request-for-change/rfc-crew-lts-edition.md), appendix rows "Deploy regions", "Publish audiences", "Deploy accounts"). `_do_deploy` (`deploy/handlers_sites.py`) asks `publish_governance.deploy_target_denied_reason` right after the profile resolves, on preview and again on confirm, before any content is staged or uploaded: `audience:public` (a web deploy is world-readable), then `regions:<region>`. While `accounts` restricts anything (`publish_list_unrestricted`), every deploy is refused: each AWS call in a deploy resolves the profile by name again, so an account read once cannot bind the credentials the upload uses. Binding one credential snapshot per deploy is tracked in #24436. A denial is 403 `publish_destination_disabled` with an SEL `governance_decision` row naming the item. Every other destination (artifact publish, sharing, overwrite, comment egress, auto-sync and the drives) is refused while any of the three lists restricts anything (`publish_governance._DEPLOY_ONLY_LISTS`, `publish_list_unrestricted`: open means a deny list with no entries, or an allow list naming `*`). Those paths take their target from the artifact's agent-writable `meta.json`, which `publish_sync` reads again after the check, so a per-value check there waits on binding the decision at the dispatch point (#24436). In an LTS build the baseline turns the lists off, so those paths stay refused until then. With no list, or no policy, every answer is unchanged.

```json
{"version": 1, "capabilities": {"publish": {"enabled": true, "scopes": {
  "destinations": {"mode": "allow", "allow": ["deploy-web-aws"]},
  "regions": {"mode": "allow", "allow": ["us-east-1"]},
  "audience": {"mode": "allow", "allow": ["public"]},
  "accounts": {"mode": "allow", "allow": ["123456789012"]}}}}}
```

Unlike the messaging/cron chokepoints (which degrade-to-permit on a transient
governance-evaluation error so a latent regression can't wedge the surface),
publish is an **authorization** decision whose wrong-permit is a data
exfiltration — so it fails **CLOSED**. Because `governance_permits` catches its
OWN internal errors (and would otherwise return a permissive "no opinion"
Decision), the handler passes `fail_closed=True`: an error raised *inside*
`governance_permits` then returns a DENYING Decision (audited `failed_closed`),
not a permit. The chokepoint also evaluates the **effective** destination — for
an already-published artifact `publish_sync.publish` dispatches to the existing
`publication.provider`, so the gate resolves that provider (not the requested/
default one) before deciding, or a re-publish with no explicit provider could be
gated against the wrong destination.

### Governed capability: theme-pack persona injection

Installed theme packs (see `themes.md`) can carry a `persona.md` that
`_maybe_inject_persona` prepends to the first user turn — the first
user-installed content path that shapes agent behavior. This surface is
**governed by the `capabilities.theme_persona` `SCOPE_CATALOG` capability
row** (`capability_default=True`): standalone it defaults to allow, but an
enterprise POLICY can force-disable **installed-pack persona injection** —
the scope this row enforces today. (It does NOT gate L2 asset serving —
overlays/topbar/audio keep working under a denying policy; if wholesale L2
disablement is wanted it will be its own row or an extension of this one.) The decision is consulted at the
injection site (`_turn_build_prompt` in `chat_turn/prompt_assembly.py`,
via `governance_permits("capabilities.theme_persona",
"", session_key=...)`); a denying policy skips injection silently (info log).
It is a **data row only** — `CONTRACT_VERSION` is unchanged and the evaluator
(`resolve`/`gate_decision`/`load_security_policy`) is untouched, per this
spec's design.

**Companion row — pack installation.** The wider content-ingestion surface
(`POST /api/themes/install`, including a server-side `git clone` of a remote
pack, then serving its sandboxed JS + assets into the dashboard) is governed by
a sibling `capabilities.theme_install` `SCOPE_CATALOG` capability row
(`capability_default=True`, same data-only shape — no `CONTRACT_VERSION` or
evaluator change). Standalone it defaults to allow; a managed-fleet POLICY can
ban pack installation wholesale. Consulted in `api_themes_install`
(`handlers/themes_gates.py` `_theme_install_admission`, via `governance_permits("capabilities.theme_install",
"", fail_closed=True)`) **before any fetch/clone**; a denying policy — or a
governance-evaluation error (admission chokepoint fails closed) — returns `403`
and ingests nothing.

**Bot self-apply row.** `capabilities.bot_self_apply` is a `SCOPE_CATALOG`
capability row of the same data-only shape (`capability_default=True`; off in
the LTS baseline, `BASELINE_CONTROLS`). It governs a Bot applying its own goal
or milestone change without the owner's card, which happens only for a Bot its
owner listed in `agents.<name>.self_apply` and only in one of its own check-in
turns (`handlers/member_self_apply.py`, crew-mode spec). Consulted through
`vet_and_audit(fail_closed=True)` before the write and again under the goal
lock; a denying policy or an evaluation error leaves the card for the owner.

Rationale for the tone-only surface (context, not a reason to leave it
ungoverned):

- The persona is **tone-only by construction**: it is injected as message
  text, not policy — it cannot grant tools, change refusals, alter the deny
  patterns, or move any governance ceiling. Every tool call the persona-styled
  agent makes still passes the full PreToolUse gate, so the Level-1 POLICY
  ceiling continues to bind all agent *actions* regardless of persona.
- Activation requires a locally installed pack (filesystem access to
  `~/.kiro/crew/themes/`) plus a per-content sha grant — an actor with that
  access is already inside the trust boundary the POLICY ceiling models.
- The persona-injection force-disable that a plain in-boundary actor could
  not otherwise get is available to an enterprise POLICY via the
  capability row above.

**Recorded maintainer decision (2026-07-24):** "consent =
surprise-prevention UX, not authorization" is **accepted as the v1
contract** for installed-pack personas, and `capabilities.theme_persona`
ships `capability_default=True`. Rationale: Kiro Crew is a single-user,
self-hosted tool where the pack installer is the machine owner; the persona is
tone-only, content-bound (sha256), and enterprise-disableable via the row
above — while a default-off would make every installed persona silently dead
on arrival. The considered stronger alternatives (server-recorded grants,
default-off until a headless consent story exists) were explicitly declined
for v1; server-side grant persistence is an optional later step and MAY tighten the model without breaking this
contract (a stricter server is backward-compatible with consenting clients).
**Revisit trigger:** this consent model MUST be revisited before any persona-scope
expansion (longer length bound, per-turn injection, or richer pack tiers) —
scope growth without server-recorded grants is not covered by this decision.

### Anonymous telemetry — `capabilities.telemetry`

The anonymous daily heartbeat and official-app install receipt (`beacon.py` and
`apps/install_receipt.py`; full spec in [metrics.md](metrics.md) → "Anonymous
outbound telemetry"), together with the in-app session-pulse survey
(`dashboard/handlers/feedback.py`), are the repo's **only default-on egress
family**. All three gate on the same `beacon.telemetry_permitted` effective-enable
ladder. The heartbeat and install receipt send fixed anonymous payloads; the
survey egresses the user's own submitted answers plus an anonymous per-install
id (`beacon.install_id`), and only once that same ladder permits it. They are governed
by the `capabilities.telemetry` `SCOPE_CATALOG` capability row
(`capability_default=True`, data-only shape — no `CONTRACT_VERSION` or evaluator
change, mirroring the theme rows above).

**Why a governance row when a Settings toggle already exists.** The toggle, the CLI
and the `KIROCREW_TELEMETRY_DISABLED` env var are all *operator* controls: anyone on
the machine can flip them, and the agent can reach the first two. A managed fleet
frequently may not egress to a vendor endpoint at all, which needs a control the
running app cannot undo. Because the row is read from the trust-root
`security_policy.json` — inside `security._SENSITIVE_HOME_DIRS`, so the agent cannot
rewrite its own ceiling in any sandbox mode — this is genuinely un-opt-out-able where a
`config.json` field would only be a suggestion.

Consulted at **four** chokepoints — the send gate plus EVERY write path to
`telemetry.beacon_enabled`; any one alone would be a half-control:

| Chokepoint | Pinned-off behavior |
|---|---|
| `beacon.telemetry_permitted()` | Refuses both heartbeat and receipt egress. Ranked **above** the config flag so the reported reason names the policy, not the (now irrelevant) local value |
| `PATCH /api/config/kirocrew` (`handlers/core_config_patch.py`) | **403** on `telemetry.beacon_enabled=true` |
| `kirocrew telemetry enable` (`cli_commands_telemetry.py`) | Exits **1** without writing config.json |
| `kirocrew config set [--local] …` (`cli_config.py`) | Exits **1** without writing. The *generic* setter reaches the same key, and `--local` writes the overlay that takes PRECEDENCE over the base file |

Writing `false` is **always** permitted at both write chokepoints. The ceiling is a
floor on privacy, so a narrower local choice composes with it (tightest-wins), and
refusing it would leave a user unable to record a stricter preference they already
have in effect — and strand them if the policy were later lifted.

The write refusals exist so a pinned host cannot sit storing `beacon_enabled: true`
behind a control that does nothing: `should_send` already blocks the egress, so
without them the config file and the UI would both claim "on" while nothing is sent.

**Fails CLOSED** (`fail_closed=True`), joining `capabilities.theme_install` /
`capabilities.publish` rather than diverging from them. Failing open on the reasoning
that "a wrong deny only loses a heartbeat" would describe the wrong-DENY and ignore
the wrong-PERMIT, which is an **egress on a fleet that explicitly forbade egress** — the one thing this scope
exists to prevent, on a payload that leaves the machine. `fail_closed` also
promotes the degrade to a critical SEL event, so an unevaluable ceiling is visible
rather than silently permissive.

**Audited at the enforcement call, not on the probe.** `should_send` (the decision
that actually stops an egress) routes through `vet_and_audit` — the existing
audited seam — so a suppressed heartbeat lands a `governance_decision` SEL record
with the same shape as the messaging chokepoints, grant or deny. The **read-only**
path (`status()` → `GET /api/telemetry/beacon`, which the Privacy panel refetches)
passes `audit=False`: auditing an *inspection* would append HMAC-chained rows at a
multiple of the one decision per boot that governs anything. This is the same
disposition the channels gate applies to its hot-path default-permit — audit the
decision that does something, not the question.

The probe is `beacon.is_governance_pinned_off()`, surfaced as
`governance_override` on `GET /api/telemetry/beacon`; the Privacy panel shows it as
the strongest of three pinned-notes (it outranks the env-var and overlay notes,
which would otherwise suggest remedies the ceiling makes pointless).

**POLICY LAYER ONLY — this row is Level-1 in a way the others are not.** The probe
requires `layer == "policy"`, so a **Level-2 profile** setting
`capabilities.telemetry.enabled: false` does **not** suppress the beacon, even
though the read-only viewer will render that row as governed with a `profile`
source. Two reasons, and the narrowing is what makes the control trustworthy
rather than weaker:

- The probe is **process-wide and carries no session**. It runs from the beacon's
  detached boot thread, so `_infer_surface("")` classifies to `unknown` and matches
  no bind — a per-surface ceiling is simply not the question "should this
  installation send a daily heartbeat" asks.
- A bare not-permitted test is **wrong in a way no `except` can catch**:
  `resolve_active_scope` returns a synthetic deny-all *profile*
  (`_deny_all_unloaded:…`) when the profile store is unprimed and another thread
  holds its reload lock and the caller is on the event loop, where it cannot wait. That is a transient race on a host with **no
  policy at all**, and it arrives as an ordinary `Decision`, not an exception — so
  reading it as a pin would make the CLI, the 403, and the UI note all blame an
  administrator who does not exist. `TestGovernancePin` pins both directions.

So the probe reads **three** outcomes, not two: a policy-layer deny is a pin, a
degrade (`reason` prefixed `GOVERNANCE_ERROR_REASON`) is a pin (fail-closed), and a
profile-layer deny is not.

This mirrors the policy-only treatment `ScopedMap.posture` and the Slack posture
check already get. A profile-layer telemetry suppression would need its own
session-bearing chokepoint, not this probe.

The Security panel picks the row up automatically — `api_governance_policy` iterates
`SCOPE_CATALOG` — and labels it **"Anonymous telemetry"** rather than the leaf's
bare "Telemetry", because this scope governs the outbound heartbeat and OTLP export
(below) but NOT the local-only `telemetry.enabled` OTEL collection.

**Which OTLP collectors — the `otlp_hosts` list.** The row also carries an inner `otlp_hosts` ruleset (`host` matcher), so a policy can name the exact collector hosts metrics export may reach (RFC [crew-lts-edition](../../request-for-change/rfc-crew-lts-edition.md), appendix row "Diagnostic telemetry target"). `metrics/otlp_governance.py` holds metrics to it twice. `governed_destinations` asks `otlp_hosts:<host>` for every reading of each OTLP destination's host (`governance_parts.matching.url_policy_hosts`: the host as the standard library, `urllib3` and `yarl` each read it, plain and with the host part percent-decoded, lower-cased, without a root dot or an IPv6 zone; an IP literal in canonical form; a non-ASCII name only in the forms the clients send (Python's `idna` codec for `urllib`, UTS #46 `xn--` for `urllib3` and `yarl`). A URL with no such reading is asked as `""`, which matches no entry: as for `network.egress`, an allow list is the hard bound, entries name ASCII hosts without a root dot and IPs in canonical form (an exact entry in any other form, or a glob with a character no reading holds, fails the policy load, `archetypes._refuse_unmatchable_host_entries`; an IP glob in a non-canonical numeric spelling is a known gap, #23734), and a deny list refuses the spellings it can name), permits it only if every reading is permitted, and drops a refused one before its reader is built (once-per-host WARNING naming the host only). The Privacy panel's `otlp_egress_active`, which also gates enabling collection from the local-only switch, deliberately reads the UNFILTERED set: a host refused today may be permitted by a later policy, so it still counts as egress. `gate_exporter` then asks again before every export of a running reader, so in a process with a platform context a policy installed at runtime (`policy_distribution.apply_ceiling`) stops the next export, the shutdown flush included, with no rebuild. The MCP gateway daemon has no context and receives no runtime policy install: it holds the ceiling its companion was composed with until it restarts. Build decisions and each change of a running reader's answer write a SEL `governance_decision` row (tool `telemetry_otlp_export`); the per-interval exports do not. Policy layer only, for the beacon's reason: the build is process-wide and carries no session. Because an item query checks the gate first, a policy that pins `capabilities.telemetry` off stops OTLP metrics export as well as the beacon. A policy without the ruleset, or no policy, keeps every destination. The MCP gateway daemon boots no context, so `bootstrap.compose_telemetry_provider` wraps the companion's provider in `_PolicyBoundTelemetry`, which carries the companion's ceiling as `governance_ceiling` and its credential redaction as `governance_redact`; `provider._policy_ceiling` reads the first for the build and each export there, and the SEL rows go through the second (`log_governance_decision(redact=...)`), because the SEL's own `redact_via_context` raises in a process with no context. Before composition the daemon has only the no-destination stand-in. A process with no context whose provider carries no ceiling (a standalone daemon whose policy could not be read) refuses every host: a failure to load the policy is not the absence of one.

```json
{"version": 1, "capabilities": {"telemetry": {"scopes": {"otlp_hosts": {"mode": "allow", "allow": ["otel.corp.example"]}}}}}
```

**Which OTLP collector -- `otlp_endpoint` (LTS build only).** In an LTS build the row may also carry a policy-only `otlp_endpoint` string, in either spelling the policy accepts (`capabilities: {telemetry: ...}` or the flat `"capabilities.telemetry"` key; two different values fail the load). It is an `http://` or `https://` URL, checked like a `telemetry.otlp_endpoints` entry; an unusable one fails the load when `boot.fail_closed`. `parse_policy` keeps it on the ceiling as `telemetry_otlp_endpoint`, and `telemetry_otlp_endpoint(ceiling)` returns it only while the composed `capabilities.telemetry` gate is on. A profile that carries the key is refused. Composition keeps the authority's value only, so a lower tier cannot add a collector, and a local tier alone cannot turn the enterprise baseline's telemetry gate on. `metrics.provider` adds it as one destination named `policy` (no process-wide OTel headers), next to whatever the build's provider declares; the local `telemetry.otlp_endpoint` and `otlp_endpoints` are already blank there (`edition_locks`), and the `otlp_hosts` check above still applies to it. A policy refresh that moves or drops the endpoint stops the running reader at its next export (`gate_exporter(named_by=...)` refuses while the policy no longer names that URL), and the endpoint is part of the rebuild fingerprint (`_endpoints_key`), so the consent worker rebuilds the readers within its recheck window. A build reads the ceiling once and takes both its destinations and its recorded fingerprint from that snapshot, so a refresh landing mid-build moves the key the next recheck compares; the fingerprint also carries whether `otlp_hosts` permits the collector, so a policy that only starts permitting its host gets a reader too. The MCP gateway daemon on core defaults (no companion) has no context, so `bootstrap.compose_telemetry_provider` wraps the default provider in `_LivePolicyTelemetry`, whose `governance_ceiling` re-reads `load_security_policy()` (signature mandate checked) at most every 30 seconds and answers `UNEVALUABLE` when the read fails. Its metrics reach the same collector, and a policy that turns telemetry off or moves the collector stops its export too; `_endpoints_key` reads the composed provider there, so its readers are rebuilt as well. No endpoint in the policy means no destination. The `oss` edition does not read the key, so a policy that carries it is refused as an unknown key.

```json
{"version": 1, "capabilities": {"telemetry": {"enabled": true, "otlp_endpoint": "https://otel.corp.example/v1/metrics"}}}
```

### Tailnet origin derivation — `capabilities.tailnet_origin`

`dashboard.tailscale.enabled` lets the gateway ask the local Tailscale daemon for
this machine's MagicDNS name at startup and add `https://<name>` to the CSRF origin
allowlist (`https://<name>:<port>` in its place when `dashboard.tailscale.https_port`
is not 443) and the DNS-rebinding `Host` barrier, so `tailscale serve` reaches the
dashboard without a hand-written `dashboard.url` (`dashboard/tailnet.py`; RFC
`request-for-change/rfc-tailnet-dashboard-access.md`). Governed by the
`capabilities.tailnet_origin` `SCOPE_CATALOG` capability row
(`capability_default=True`, data-only shape — no `CONTRACT_VERSION` or evaluator
change, mirroring the telemetry and theme rows above).

**Why a governance row.** The config switch is an *operator* control that the agent
can reach through the generic config setter. What a managed fleet objects to is not
a preference but two effects it may forbid outright: **running the tailnet CLI on a
managed host**, and **widening the set of origins the gateway accepts
authenticated, state-changing requests from**. Read from the trust-root
`security_policy.json` (inside `security._SENSITIVE_HOME_DIRS`, so the agent cannot
rewrite its own ceiling in any sandbox mode), the row is a control the running app
cannot undo.

Consulted at **four** chokepoints — the derivation, the publish action, and every
write path to a tailnet-opening key (`sections_tailnet.TAILNET_OPENING_PATHS`:
`dashboard.tailscale.enabled`, `dashboard.tailscale.trust_identity` and
`dashboard.shared_crew.tailnet_direct`); any one alone would be a half-control:

| Chokepoint | Pinned-off behavior |
|---|---|
| `tailnet.resolve_tailnet_host()` | Contributes no origin **and does not spawn the CLI**, so the pin closes both halves an administrator objects to. Checked ahead of the daemon call |
| `tailnet_serve.publish()` | Refuses to run `tailscale serve`, so the dashboard is never put on the tailnet in the first place. Checked before the spawn — refusing after publishing would be theatre |
| `PATCH /api/config/kirocrew` (`handlers/core_config_patch.py`) | **403** on any `TAILNET_OPENING_PATHS` key set to `true`, with a `governance_decision` SEL row (`config_patch_dashboard_tailnet`) |
| `kirocrew config set [--local] …` (`cli_config.py`) | Exits **1** without writing. The generic setter reaches the same key, and `--local` writes the overlay that takes PRECEDENCE over the base file |

The prevent-sleep poll asks the same probe, unaudited, before its `tailscale serve status`
read (`server_runtime/prevent_sleep._tailnet_publish_keeps_awake`): while pinned it runs
no CLI and keeps nothing awake for the tailnet, so a stored `enabled: true` does nothing.

`tailnet_serve.unpublish()` is deliberately **not** gated, and the asymmetry is
load-bearing rather than an oversight. `is_governance_pinned_off` returns true both
for a real policy deny and for a ceiling it could not evaluate, so gating withdrawal
would mean a transient policy-read failure leaves a dashboard published on a tailnet
with no supported way to take it down — a fail-closed control failing open in
effect. Removing exposure is always permitted, the same direction that lets a config
write of `false` through while `true` is refused.

Writing `false` is **always** permitted, for the reason the telemetry row gives:
the ceiling is a floor, so a narrower local choice composes with it and refusing it
would strand a user who wants to record a stricter preference already in effect.

The write refusals exist so a pinned host cannot sit storing `enabled: true` behind
a switch that does nothing — the derivation is already suppressed, so without them
the config file and the Security panel card would both claim "on" while no origin is
trusted and `tailscale serve` still fails the Origin check.

**Fails CLOSED** (`fail_closed=True`), joining `capabilities.telemetry` /
`theme_install` / `publish`. The two dispositions are not symmetric: a wrong-DENY
costs a convenience and leaves the explicit-`dashboard.url` path exactly as it is
today, while a wrong-PERMIT **widens a security boundary on a fleet that forbade
it**. `fail_closed` also promotes the degrade to a critical SEL event, so an
unevaluable ceiling is visible rather than silently permissive.

**Audited at the enforcement call, not on the probe** — the same disposition
telemetry documents, for the same reason. `resolve_tailnet_host` and both write
chokepoints pass an `audit_tool`, so a suppressed derivation and a refused write
each leave a `governance_decision` SEL record. `GET /api/tailnet/status`, which the
Security panel's card refetches, passes none: auditing an *inspection* would append
HMAC-chained rows for a question rather than a decision.

**POLICY LAYER ONLY**, and the probe reads **three** outcomes rather than two, both
exactly as the telemetry row above spells out: a policy-layer deny is a pin, a
degrade (`reason` prefixed `GOVERNANCE_ERROR_REASON`) is a pin, and a profile-layer
deny is **not** — because `resolve_active_scope` returns a synthetic deny-all
profile during an unprimed-store race, and reading that as a pin would make the
startup warning, the 403 and the CLI refusal all blame an administrator who does not
exist. The probe also runs once at gateway startup carrying no session, so a
per-surface Level-2 ceiling is not the question it asks.

The Security panel picks the row up automatically (`api_governance_policy` iterates
`SCOPE_CATALOG`), and the tailnet card additionally renders `governance_pinned` as a
distinct `pinned` state — the card must separate "off because the operator left the
switch off" (flippable) from "off because an administrator pinned it" (a config
write returns 403), since offering a working-looking toggle for the second is the
half-control this row exists to avoid.

**One policy boolean in an LTS build.** In an LTS build tailnet access follows `capabilities.tailnet_origin` alone, asked of the policy layer (`tailnet.policy_off`, through `edition_locks.policy_permits`, RFC D3): a policy that permits it turns tailnet on; a silent or denying policy leaves it off. Local config (`dashboard.tailscale.enabled`), a local tier and the environment cannot turn it on. No tailnet list and no Tailscale daemon is read for this answer, so a policy refresh has no daemon read to race. When it is off, every publish (`tailnet_serve.publish`, used by the dashboard card, mobile publish and `kirocrew tailnet up`) is refused first with code `policy_off`, origin derivation (`resolve_tailnet_host`, used by both gateway entry points) and background recovery add no origin, and mobile configure is refused; each of those acting asks writes its answer to SEL. `kirocrew tailnet status` and the setup card (step `policy_off`, "Tailnet is off by policy") read it without auditing and read no daemon. The RFC's inner `tailnets` list (appendix row "Allowed tailnets") is not in the catalog yet; it is tracked separately. An `oss` build is unchanged.

### Remote access — `bind_address`, `dashboard_origins`

Two flat rulesets for the RFC appendix rows "Bind address and tunnel" (`identifier` matcher) and "Dashboard origins" (`origin` matcher: case-insensitive glob, `[` and `]` literal so an IPv6 origin matches its own entry). Both are asked through `edition_locks.policy_permits`: policy layer only (the questions are process-wide and carry no session, as for the tailnet probe), fail-closed, and in an LTS build only a permit the policy layer gave counts. The baseline keeps both at this machine.

- `bind_address`: `dashboard.urls.bind_address_for` asks the canonical IP text of any address other than `127.0.0.1` (`KIROCREW_BIND`, or `0.0.0.0` when `local_only` is false). A refused address binds `127.0.0.1` with a warning.
- `dashboard_origins`: `dashboard.urls.build_allowed_origins` asks each origin outside the loopback origins on the bound port, by its `scheme://host[:port]` text, and drops a refused one. The `Host` barrier derives from the same set, so it narrows too. A connected tunnel's URL is asked the same way before it is trusted (`tunnel.setup._on_tunnel_connect`). The tailnet origin is not asked: it answers to `capabilities.tailnet_origin`. A live refresh asks the running set again (`origin.withdraw_refused_origins`, a post-install hook, for either server entry point): each extra the new ceiling refuses is withdrawn, so the `Origin` check and the `Host` barrier narrow without a restart. The asks run on the refresher thread and only the removal on the event loop. The floor and the tailnet origins (MagicDNS and the direct listener's) are not asked. The first ask is a pure read; only a withdrawn origin is asked again with an audit row. An evaluation error withdraws, fail-closed, as it refuses at start.

Every place an origin becomes trusted, and what decides it:

| Path | Decided by | Audited |
|---|---|---|
| Loopback origins on the bound port (`127.0.0.1`, `localhost`, `[::1]`, `kirocrew.localhost`, also without `:80`) | floor, never asked | no |
| Extra origins at startup (`dashboard.url`, configured host, env lists) | `dashboard_origins` | each one |
| Tunnel URL on connect | `dashboard_origins` | yes |
| Extra origins and the tunnel URL, again on each confirming policy poll | `dashboard_origins`; a refused one is withdrawn | only a withdrawal |
| Tailnet origin (startup, recovery) | `capabilities.tailnet_origin` (LTS: policy layer only) | yes |
| Shared Crew Tailscale invites (invite and credential routes, accept poller) | `capabilities.tailnet_origin`, through `tailnet.is_governance_pinned_off` (`shared-crew.md` §1) | yes, except the status read |
| `check_origin` loopback `Origin == Host` fallback | an allowlisted origin up to case and default port, else `dashboard_origins` | each request |
| `check_origin` with no `Origin` header (loopback or unix socket) | unchanged: not a browser | no |

In an LTS build `dashboard_origins` is an exact-origin allow list. Deny mode is refused at load (`parsing.ALLOW_ONLY_IN_LTS`). Each entry must be a literal lower-case ASCII `scheme://host[:port]`: an entry with a wildcard (`* ? [ ]`), non-ASCII (write the `xn--` form), a path or trailing `/`, userinfo, or a written-out default port is refused at load, naming the key and the entry (`parsing._refuse_inexact_origin_entries`). So is an entry a browser would serialize differently (`parsing._browser_serialized_origin`, the WHATWG host rules): an IPv6 literal not in its shortest hex form (`[2001:0db8::0:1]`, `[::ffff:192.0.2.1]`), an IPv4 host not in four decimal parts (`10.1`), or a port above 65535. The error names the spelling to write instead (`[2001:db8::1]`, `[::ffff:c000:201]`, `10.0.0.1`). Matching is exact set membership on the origin as a browser sends it (`matching._browser_origin`: lower-case, default port dropped), with no IDNA conversion, IP rewriting or glob. An approved origin, the tunnel URL included, is stored in `allowed_origins` in that same form (`urls.stored_origin`: `urls.origin_policy_item`, the item the policy was asked), so a configured `https://Crew.Example.com:443` is trusted as the `https://crew.example.com` a browser sends, and `check_origin` compares a non-loopback `Origin` by exact membership in that set. Six review rounds found spellings that slipped past a matcher; exact membership leaves nothing to normalise. An `oss` build keeps the glob matcher and both modes (`matching._origin_form`); there an item that is not `scheme://host[:port]` is refused while a policy governs the key.

The tunnel half of "Bind address and tunnel" stays an edition lock (`edition_locks.UNKEYED_LOCKS["tunnel"]`). The bind address is decided when the gateway binds. A live refresh that refuses the address the primary listener's bind asked (IPv6 zone included, which the bound socket's name drops), asked once that listener's address is published and never for another listener on the same runner, restarts the gateway through the in-app restart once the gateway is idle (`bind_refresh.restart_if_bind_refused`, a post-install hook, for either server entry point; both wire `restart_admission`), so the new process binds what the ceiling permits. The floor is never asked; the first ask is a pure read and only a refusal is audited; an evaluation error refuses. One restart task per gateway waits on the event loop, not for a later poll (polling stops for good once the ceiling names no source). While an update step or another restart owns the process, or the shared quiescence census (`quiescence`, typing window and settle included) does not read quiescent, it keeps serving and checks again on a backoff that starts at 10 s and doubles to a 60 s cap; it never forces the restart, so a gateway that never goes idle keeps serving the refused address until it does (decision 2026-11-25). Each check first asks again as a pure read and stops if the address is permitted by then; a restart that is still declined goes back to the backoff. When, once idle, the restart cannot run (no usable launcher or interpreter, or an update that declined to restart), the gateway stops with status 77 (`BIND_REFUSED_EXIT_CODE`) rather than keep listening there; a supervisor's relaunch binds the permitted address once the install can start. A refresh that widens the bind address waits for the next start. A refresh that widens `dashboard_origins` adds no origin until the next start either; one that narrows it applies at once (above). `capabilities.tailnet_origin` is asked at each derivation, recovery attempt and publish, the tunnel URL at each connect, and `capabilities.computer_use` at each dispatch, so a refresh applies to those from the next ask. Each acting ask writes the answer it enforced to SEL (`governance_decision`, critical on an evaluation error); a pure read such as the status card does not. No profile is read: the questions are answered from the installed ceiling alone.

### Memory sync with the Kiro account — `capabilities.memory_cloud_sync`

A background pass copies Crew's saved memory to the signed-in person's Kiro account, and a
new Crew can load it from there once
([memory-skills-hooks](memory-skills-hooks.md#memory-cloud-sync-memory_cloud_sync)). Memory
text leaves the machine, so a managed fleet must be able to forbid it from the trust root,
where neither the app nor its agent can lift it. Governed by the
`capabilities.memory_cloud_sync` `SCOPE_CATALOG` capability row (`capability_default=True`,
data-only shape, no `CONTRACT_VERSION` or evaluator change). An LTS build keeps it off until
a policy names it (`BASELINE_CONTROLS`).

**One answer, asked before any request.** `memory_cloud_sync.control.refusal` reads the row
through `edition_locks.policy_permits` (the row is in `POLICY_ONLY_SCOPES`) and then the
owner's own setting `memory.cloud_sync_enabled`. Every entry point of the feature asks it
before it signs or sends anything: the sync round, launch source discovery, and `kirocrew setup --restore-memory`. The setting is off by default. The destination worker of a creation-time load asks the policy alone (`launch_sources._destination_refusal`): the owner chose that one load in the creation wizard, and the new home's own setting stays off. A forbidden
entry point makes no registration, upload, listing or download request. The answer fails
closed: a policy that cannot be evaluated reads as forbidden, and a configuration that
cannot be read is not taken as on.

**Both write paths of the setting refuse an enabling write.** `PATCH /api/config/kirocrew`
answers 403 and `kirocrew config set memory.cloud_sync_enabled true` exits 1 without
writing, so a forbidden host never stores `true` behind a switch that does nothing. Writing
`false` stays allowed at both (tightest-wins).

**The dashboard reads the answer to draw its switch.** `GET /api/dashboard/config` reports
the row as the read-only `memory_cloud_sync_permitted`, named apart from the owner's
setting. `false` makes the Settings → Memory switch show off, disabled, with the policy
line, so the page does not offer a write the PATCH would refuse; the switch stays disabled
until this answer has been read. A setting.change card may propose the key, and one that
turns it on is ranked `widen` (`_SETTING_ORDER`), so it asks for an acknowledgement and is
applied through the same PATCH. Presentation only: the
read is not audited, and every entry point above still asks `control` itself.

**Policy layer only, refusals audited.** A round is process-wide and carries no session, so
no profile is read. An entry point that acts on a refusal writes it to SEL under its own
tool name (`memory_cloud_sync_round`, `memory_cloud_restore_launch`, `memory_restore_cli`,
or the name of the setting write path). A permit
is not written: a round runs every five minutes.

**One entry point asks the policy and not the setting.** Deleting an instance's memory from
the account at its owner's request (`memory_cloud_sync/erase.py`) calls
`control.policy_forbids` before it reads a sign-in and before each request, and writes a
refusal under `memory_cloud_erase`. It sends record IDs and no memory, and the owner's
setting says only whether this Crew sends its memory up.

### Hosted feature-video media — `capabilities.feature_videos_download`

Feature-intro clips are hosted, not bundled: the gateway fetches a signed manifest
from a vendor CloudFront distribution and downloads the media it lists into
`~/.kiro/crew/feature-videos/<release>/` (`feature_videos_manifest.py`,
`feature_videos_cache.py`; user-facing doc `feature-videos.md`). That is outbound
traffic to a vendor endpoint plus third-party bytes landing on disk — two things a
managed fleet frequently may not do at all. Governed by the
`capabilities.feature_videos_download` `SCOPE_CATALOG` capability row
(`capability_default=True`, data-only shape — no `CONTRACT_VERSION` or evaluator
change, mirroring the rows above).

**Three chokepoints, because any one alone is a half-control.** Each manifest
request (the fallback walk re-asks before every candidate url, so no request is
made after a withdrawal and nothing is learned), each clip request in the download pass
(the poster and the clip each take their own audited answer, so no media lands on
disk after a withdrawal), and `POST /api/feature-videos/fetch-all` (refused 403
rather than accepted into a task that would deny itself). All three are server-side,
and that is the whole surface: the BROWSER never reaches the CDN, because the server
never hands it a CDN url. An uncached hosted clip is not offered at all — a remote
`src` would have the browser play bytes the sha256 pin never checked and follow
redirects the gateway's own opener refuses — so `feature_videos.validate_asset_path`
admits only this origin, and the ceiling has no client-side leg to govern.

**Already-cached clips keep playing under a denial.** Withdrawing bytes that are
already on disk is a separate decision this row does not make; a denied install
offers its local entries and nothing else.

**Shape: the social-share read, not the startup probes.** `vet_and_audit` on the
pinned `dashboard:ui` surface key — never a caller-controlled header — and every
denied decision is honoured whichever layer produced it, so a Level-2 profile bound
to the dashboard can withdraw the fetch. The frontend reads the answer as
`download_enabled` on `GET /api/feature-videos/status` (the settings panel) and
`/next` (the modal), so it never guesses and never has to discover the ceiling
through a 403. It is deliberately NOT repeated on `GET /api/dashboard/config`: that
route is fetched on every dashboard load by every install, and an audited
`download_denied()` there would spend a governance decision — and a SEL row — on a
readout nobody consumes.

**Fails CLOSED** (`fail_closed=True`), joining `capabilities.publish` /
`theme_install` / `telemetry` / `tailnet_origin` / `social_share` / `decisions`: a
wrong-DENY withholds an intro clip, a wrong-PERMIT makes a vendor-CDN request on a
fleet that forbade vendor egress. An unevaluable ceiling is audited as the denial it produces.

**No CSP change.** `media-src` stays `'self' blob:`. Every clip the dashboard plays
is served from this origin — a bundled asset or a downloaded, verified one — so the
policy needs no off-origin media host, and a header that admitted one would be
admitting a fetch the server never offers.

**Which hosts — the `hosts` list.** An inner `hosts` ruleset (`host` matcher) names the hosts the manifest and media may come from, a mirror named by `KIROCREW_FEATURE_VIDEOS_MANIFEST_URL` included (RFC [crew-lts-edition](../../request-for-change/rfc-crew-lts-edition.md), appendix row "Feature content hosts"). `feature_videos_manifest.host_denied(url)` asks `hosts:<host>` for every reading of the url's host (`governance_parts.matching.url_policy_hosts`: the host as the standard library, `urllib3` and `yarl` each read it, plain and with the host part percent-decoded, lower-cased, without a root dot or an IPv6 zone; an IP literal in canonical form; a non-ASCII name only in the forms the clients send (Python's `idna` codec for `urllib`, UTS #46 `xn--` for `urllib3` and `yarl`). A URL with no such reading is asked as `""`, which matches no entry: as for `network.egress`, an allow list is the hard bound, entries name ASCII hosts without a root dot and IPs in canonical form (an exact entry in any other form, or a glob with a character no reading holds, fails the policy load, `archetypes._refuse_unmatchable_host_entries`; an IP glob in a non-canonical numeric spelling is a known gap, #23734), and a deny list refuses the spellings it can name) on the same pinned surface, audited and fail-closed, permitting only when every reading is permitted, before each manifest request in the walk and before each poster and each clip request in the download pass (`feature_videos_cache.HOST_DENIED` fails that entry only). The manifest fetch also holds every redirect hop to the list (`asset_downloader.build_opener(redirect_allowed=...)`), since an operator mirror may redirect across hosts; clip and poster transfers already refuse any cross-host hop. It does not touch the `download_denied` memo: one refused host does not report the feature off. A policy without the ruleset permits every host.

### The Jev decision seam — `capabilities.decisions`

An enabled, sampled session sends message excerpts and skill descriptions to an
external, PAID provider endpoint and spends the operator's account to do it
(`docs/system-specs/modules/decisions.md`). The owner's own switch is the keystone
`decisions_consent.json`; this row is the FLEET's, and the two answer different
questions — may my messages be sent, versus may this machine run the seam at all.
An owner on a managed laptop can consent in good faith to an endpoint their fleet
never approved, so the ceiling stands ABOVE the keystone rather than beside it.
Governed by the `capabilities.decisions` `SCOPE_CATALOG` capability row
(`capability_default=True`, data-only shape — no `CONTRACT_VERSION` or evaluator
change, mirroring the rows above).

**A local preset has its own row: `capabilities.decisions_local`.** The row above
exists because the seam's state reaches a paid third party; a local preset model
(`decisions/local_models.py`) answers on this machine and sends nothing off it, so a
fleet that permits hosted Jev may still want to withdraw local models on its own.
The local row only NARROWS: a local preset is permitted only while BOTH
`capabilities.decisions` and `capabilities.decisions_local` permit
(`capability.is_decisions_denied(local=True)` evaluates the hosted row first). Before
this row existed, pinning `capabilities.decisions` off withdrew the whole seam, local
models included, and an upgrade keeps that reach: the hosted row permits while
absent, so a denial there is always an explicit pin (or the fail-closed degrade).
`capabilities.decisions_local` (`capability_default=True`, data only) governs the seam
only while the gateway's own runtime runs the configured preset on its port
(`capability.is_local_preset`, the runtime's attestation: `config.json` has other
writers, so a route-built address there proves nothing about what listens on it). A
hand-written loopback address, which can be a tunnel to hosted Jev, stays under
`capabilities.decisions`. A preset-shaped address the gateway does not run answers
under BOTH rows, denied if either denies, so pinning this row off also stops a server
started by hand on a preset's port from answering. Both
chokepoints select the row from the configured provider and the runtime, never from
the request. `PUT /api/decisions/provider`
refuses a switch to a withdrawn side with `403 decisions_capability_denied`, and its
`GET` reports `hosted_permitted` / `local_permitted` / `sagemaker_permitted`; the
picker hides a refused hosted option and greys out a refused local one, and the
PUT also asks the `endpoints` list for a hosted or SageMaker host, as does an enabling `PUT /api/decisions/consent`, and a refused hosted default reads as `active: "none"` (see decisions.md). `decisions_enabled` is `true` while EITHER side permits, so the card is withheld
only when `capabilities.decisions` is pinned off (which covers both sides) or both
rows are. A fleet that permits hosted Jev but wants no local model pins this row.

**Two chokepoints, because either alone is a half-control.**
`PUT /api/decisions/consent` refuses an ENABLING write with
`403 decisions_capability_denied` and writes nothing, so a denial is visible where
an owner would flip the switch; a DISABLING write still succeeds, because the gate
already reads the seam as off and refusing it would trap an owner with a stale
`"enabled": true` keystone they cannot clear. And `decisions.gate._consented_for` —
the one keystone read every `decide` and `is_enabled` path funnels through — reports
NOT consented under a denial, so a keystone written before the pin is inert rather
than carried over. Without that half a fleet could pin the row and still send from
every machine consented earlier. The ceiling is consulted AFTER the keystone and
inside the same off-loop hop, so an install without consent pays no governance
evaluation, no SEL row and no second `await`; past that line consent IS on, which is
exactly when a denial is a fact an auditor needs recorded.

**The reads are presentation, not the control.**
`GET /api/decisions/consent` folds a denial into `permits` and reports it beside
that as `withdrawn`, so the card tells a refusal from consent given for another
address (the surface a caller acts on is still the 403);
`GET /api/dashboard/config` reports a read-only `decisions_enabled`
(`decisions/capability.py`), and the Decisions card in Settings › Developer ›
Feature Previews draws its controls only when it is `true`. A literal `false` draws
the card's name and one plain notice that the administrator's policy turned decision
models off for this dashboard, with no switch and no picker: a ceiling is not something
the user can act on, so it is stated rather than shown as a disabled control. The notice
claims nothing about other surfaces, which a policy may treat differently, and a failed
refetch shows the read failure rather than the last denial. An absent field draws no
card. The section's other unavailable states (an old gateway, an unreadable config)
fade the card and name the fix, because the user can act on those. The field is dropped
from the `PUT` body (both settings surfaces round-trip the whole `GET`), so it can
never be written. The ceiling viewer needs no i18n key: the humanising fallback
renders the `decisions` leaf as "Decisions".

**Shape: `social_share`, with one deliberate divergence.** The evaluation runs
through `vet_and_audit` and **every denied decision is honoured**, whichever layer
produced it, because this is a per-request question rather than a process-wide startup
one. Unlike `social_share`, the surface key is a PARAMETER rather than a constant,
because this probe has two kinds of caller. The dashboard ones (the config route, the
consent `PUT`) keep the pinned `dashboard:ui` default, for `social_share`'s own reason:
on an HTTP request the equivalent `X-Session-Key` header is caller-controlled, so
honouring it would let a request carrying `slack:x` dodge a profile bound to the
dashboard surface. The gate passes the turn's own session key, which is runtime state
and not caller input — the same value `in_bucket` hashes and the decision log records.
Pinning it there would leave a profile bound to a non-dashboard surface unconsulted on
the one path that actually sends, which is a ceiling bypass rather than a defence. A
caller with no session names no surface, so the default applies and every layer above
the surface still binds.

**Fails CLOSED** (`fail_closed=True`), joining `capabilities.publish` /
`theme_install` / `telemetry` / `tailnet_origin` / `social_share` /
`feature_videos_download`: a wrong-DENY falls back to the shipped word-overlap skill
rule that every unconsented install already runs, a wrong-PERMIT sends message
excerpts to a paid third party on a fleet that forbade it. An unevaluable ceiling is
recorded as `denied` with a `fail-closed` reason.

**Every decision is audited.** Each evaluation leaves a `governance_decision` SEL
row (tool `dashboard_config_decisions`), grant and denial alike, through the shared
seam. A policy pins the seam off MACHINE-WIDE with one object -- every surface, every path. A profile bound to a surface withdraws only turns on that surface, so stopping the seam everywhere means the policy, or a profile per sending surface:

```json
{"version": 1, "capabilities": {"decisions": {"enabled": false}}}
```

**Which models, points and endpoints — three lists.** The row carries inner `models` (`identifier`), `points` (`identifier`) and `endpoints` (`host`) rulesets (RFC [crew-lts-edition](../../request-for-change/rfc-crew-lts-edition.md), appendix rows "Decision models", "Decision kinds" and "Decision endpoints"). `decide` asks `capability.targets_denied` once the lane and model are known and after the scrub (`scrub_reason`), so a model id the scrub refuses never reaches the SEL row: `points:<point>` always, and for the Jev lane, the one that sends to a decision provider, `models:<model id>` and `endpoints:<host>` for every reading of the provider endpoint's host (`governance_parts.matching.url_policy_hosts`: the host as the standard library, `urllib3` and `yarl` each read it, plain and with the host part percent-decoded, lower-cased, without a root dot or an IPv6 zone; an IP literal in canonical form; a non-ASCII name only in the forms the clients send (Python's `idna` codec for `urllib`, UTS #46 `xn--` for `urllib3` and `yarl`). A URL with no such reading is asked as `""`, which matches no entry: as for `network.egress`, an allow list is the hard bound, entries name ASCII hosts without a root dot and IPs in canonical form (an exact entry in any other form, or a glob with a character no reading holds, fails the policy load, `archetypes._refuse_unmatchable_host_entries`; an IP glob in a non-canonical numeric spelling is a known gap, #23734), and a deny list refuses the spellings it can name). The judge's LLM lane sends to the session's own model provider through the session runner, which picks the served model itself, so it is asked about its point only; `models` and `endpoints` do not bind it. Each item is evaluated and audited, never short-circuited (a check whose items all permit records them in one row, a denial in one row per item: [decisions](decisions.md), "Every evaluation is on record"); a refusal returns `None` and writes no decision row, like the capability refusal. The lists bind local presets too, as `capabilities.decisions` already does. A policy without these rulesets permits.

```json
{"version": 1, "capabilities": {"decisions": {"scopes": {"models": {"mode": "allow", "allow": ["jev-latest"]}, "points": {"mode": "deny", "deny": ["compaction.keep"]}}}}}
```

**Which decision models: the `providers` list.** A fourth inner ruleset, `providers` (`identifier`), is the per-model allow list: every decision model the picker offers has its own entry, by its picker id (`decisions/capability.py::provider_id`: `jev` for the hosted provider, each local preset id (`plumb-4b`, `strands-decider-2b`, `laya`), `sagemaker`; "No model" is never asked). Each is an exact check, never a host parse: `jev` is the configured address equal to the hosted default endpoint, a preset is the address the provider route builds for it, `sagemaker` is the `sagemaker://` scheme. The ids are stable policy ids: they are the ids the picker stores, a policy names them, and renaming one would silently turn an allow or deny into a no-op, so `test_decisions_provider_allowlist.py` pins the list. An endpoint the owner wrote by hand has no id and is not governed by the list (the row's `enabled` off switch and the `endpoints` list still apply to it); an LTS build refuses it outright (below). Every check that reads the row for the CONFIGURED provider asks that provider's entry too, inside the same policy-generation bracket (`capability.is_decisions_denied(provider=...)`): the send path (`gate._consented_for`), the consent and provider writes (`403 decisions_capability_denied`), the consent carry, the SageMaker connection test and the local runtime's resume. So a model the list refuses is neither selectable nor used, whichever writer named it in `config.json`, and the recorded consent stays in place but inert. `GET /api/decisions/provider` reports the per-model answer as `provider_permitted`, and the picker draws a refused model greyed with the administrator's wording. Like `models` and `endpoints` it binds the decision provider only, not the judge's LLM lane. A ceiling without the list permits every model. The row's `enabled` stays the full off switch, for which the card draws a plain notice, about this dashboard only, in place of its controls. Detail: [decisions](decisions.md) section 7.2.

Only the exact hosted default endpoint counts as `jev`, so a fleet that wants the hosted host refused however it is spelled names it in the `endpoints` host list as well; the edition snippet carries both:

```json
{"version": 1, "capabilities": {"decisions": {"scopes": {"providers": {"mode": "deny", "deny": ["jev"]}, "endpoints": {"mode": "deny", "deny": ["api.typesafe.ai"]}}}}}
```

In an LTS build (RFC D13) hosted Jev is locked off whatever any tier says, and so are endpoints written by hand: `provider_id` answers `custom` for one, `clef` for Clef's exact documented address and model, and `capability.edition_refuses` refuses `jev` and `custom` before any row is read. `capability.targets_denied` also refuses any endpoint host under Jev's domain. The LTS baseline turns `capabilities.decisions` on with a `providers` allow list of the local presets, `sagemaker` and `clef` (`BASELINE_INNER_LISTS`, so a central policy that names the row but not the list keeps it). The wake judge's endpoint lane is never armed for a refused endpoint, so `auto` falls to the LLM lane and an explicit `jev` sends nothing.

### Extensions, app versions and developer mode — `capabilities.extension_install`, `app_versions`, `capabilities.app_dev_mode`

Three keys from the RFC [crew-lts-edition](../../request-for-change/rfc-crew-lts-edition.md) appendix ("Extension install", "Extension uninstall", "Plugin sync", "App versions", "App developer mode"). `kiro_crew/extension_governance.py` is the one reader: each check asks `governance_permits` on the host key, fail-closed, and writes a SEL `governance_decision` row for a denial or a governed permit, so an ungoverned host records nothing new. In an LTS build an unnamed key answers the baseline, where all three are off; in the `oss` edition an unnamed key permits.

| Key | What it governs | Item asked | Where |
|---|---|---|---|
| `capabilities.extension_install` | Installing MCP servers, skills and agent packages, uninstalling them, and plugin sync, through the edition's `CapabilityManager` | install: `extensions:<kind>:<id>` (`mcp`, `skill`, `agent`, `plugin`); uninstall: the gate only | `platform/capability_bound.py::BoundedCapabilityManager`, the seam every caller of `current_context().capability_manager` goes through; in an LTS build also the Discover installs, `dashboard/handlers/discover.py::api_skills_discover_install` and `mcp_discover.py::registry_install_plan` |
| `app_versions` (ruleset, `identifier`) | Which third-party app versions may be installed and loaded | `<app>@<version>` from the manifest, or the registration's own version when no manifest is sent, or, for an activation (boot, enable, restart) whose manifest names no version, the installed record's version (an install or update never falls back); with no readable (semver) version, such as none or a JSON `null`, any policy that governs the key refuses. The registry install's pre-clone admission skips the version (its manifest can be a stale local checkout); the clone-time admission asks it on the fetched manifest before the build or `onInstall` | `apps/admission.py::app_admission_denied`, run at install, update, boot, restart and enable; builtins stay exempt as for every admission rule |
| `capabilities.app_dev_mode` | App developer mode: the toggle and every dev-mode read | the gate | `apps/dev_mode.py` (`set_dev_mode`, `is_dev_mode`, `is_dev_mode_cached`, `_load_dev_apps`) through `extension_governance.developer_mode_permitted`, which any other developer-mode switch reads too |

The seam runs each check on `governance_executor`, off the event loop, because the profile store stats the profiles directory. The async registry install paths (`registry_pipeline/install.py`, `install_clone.py`) run `app_admission_denied` in a thread for the same reason; the self-managed registration, which runs in a worker, asks `admission.app_version_refusal` and the `apps` activation check (`_app_activation_denied`) first and passes `version_checked=True` and that verdict as `activation_permitted` to `register_external_app`. `is_dev_mode_cached` (the UI hot path) reads only the in-memory set: `_load_dev_apps` and the off-loop cache writers filter it by the key, and the watcher re-reads it on the tick after the key's answer changes. A denial and a governed permit are audited; a permit nothing governs is not. In an LTS build with no ceiling and no profile, where `governance_permits` answers "ungoverned" (left to the LTS gate, see above), `extension_governance` asks `resolve` instead, so these three keys answer the baseline and stay off; other scopes are unchanged.

Plugin sync asks `extensions:plugin:<package>` for each package `plugins_out_of_sync` reports, and refuses the whole sync if any is denied. A package that drifts between that read and the sync is not asked (a known gap). A refused dev-mode toggle answers `locked_by_policy` (409 over HTTP), audited as a denied `app_dev_mode` SEL row.

A skill install in an LTS build is judged by the skills the package holds, not by its package id (RFC D13): the policy's `skill` term names skills, and the install id is a package (`owner/repo`). With install on, the seam asks the edition's optional `skill_names(package)` op before anything is installed, then asks `extensions:skill:<name>` for each name (`extension_governance.skill_package_denied`). One denied name refuses the whole package, and the error names that skill. A package that cannot be listed (no `skill_names` op, an error, a timeout, an empty list or a name that is not a non-empty string) is refused, fail-closed. The `oss` edition still asks `extensions:skill:<package>` and never lists the package.

In an LTS build the Discover installs ask the same key. `/api/skills/-/discover/install` (skills.sh, GitHub and edition providers) refuses with install off before it fetches anything. Otherwise it reads the skill names from the bundle's staged copy, the dot-prefixed folder the loader skips, and asks each one before the publish; a refusal removes the stage, so nothing is installed. The staged copy is read, not the bundle's own paths, so the names are the ones the publish would install (`./AGENTS.md` or `SKILL.md/` land as plain files, and an `AGENTS.md` is copied to `SKILL.md`). Each file named `SKILL.md`, in any case and at any depth, is one skill, named as the loader reads it (byte-order mark stripped): its frontmatter `name`, or else its catalog key (`<provider>/<slug>`, with any nested folders after it). A single-file install is judged on its one file before it is written. A bundle with no skill file is refused. The refusal answers 403 `blocked_by_policy`, its text redacted like other provider text. The registry install plan (`registry_install_plan`, every MCP source but the edition's package manager, read by `/api/mcp/discover/install` and by `resolve_server` for `request_capabilities` and `request_server`) asks `extensions:mcp:<registry id>` before it fetches the entry. The `oss` edition asks neither. A custom MCP server the user writes by hand (`/api/mcp/custom`) is not an install: `mcp_servers` (below) says whether it may be added and run, and `mcp` which of its tools may be called.

```json
{"version": 1, "app_versions": {"mode": "allow", "allow": ["file-explorer@1.*"]}, "capabilities": {"extension_install": {"scopes": {"extensions": {"mode": "allow", "allow": ["mcp:github", "skill:*"]}}}, "app_dev_mode": {"enabled": false}}}
```

### Discovery registries — `external_access.registry_hosts`

The RFC [crew-lts-edition](../../request-for-change/rfc-crew-lts-edition.md) appendix row "Extension sources". A ruleset with the `host` matcher, like `network.egress`, that lists the skill and MCP discovery registries the Discover surfaces may query.

- **Where it is asked.** `dashboard/handlers/_shared_access.admits_registry`, the one gate every registry call site goes through: skills.sh, GitHub and edition-contributed providers in `discover.py`; every MCP source in `mcp_discover._build_registry` (the built-in ones, one the owner added and an edition's; [mcp.md](../../architecture/mcp.md)); and `mcp_sources.py`, which asks before it contacts an address the owner adds and shows a refused source as `blocked`. The edition's package manager is not a registry address and is not asked. The agent's `skill_discover` reaches the registry through the gateway's discover endpoint, so the key binds it too. `extension_governance.registry_host_denied` asks `governance_permits` on the host key and audits like the keys above. Unlike them it fails open: a governance error is logged and written to the SEL as `governance_degraded`, and the registry is admitted, as Discover did before the key existed. The edition's `external_access.admits_registry` is asked only after the key admits, so the stricter of the two wins; the key sits in the shared gate rather than in `DefaultExternalAccessPolicy` because an edition replaces that slot whole. The admission is then audited as before (`external_access:registry:<kind>`).
- **Item asked.** `_url_host(api_base)`: the host of the provider's base URL, never its self-chosen name or the raw URL, so `skills.sh` matches `https://skills.sh/api` and a provider that repoints at another host stops being admitted. A provider with no network host is asked about `""`, which an allow list admits only through a pattern that matches it, such as `*`.
- **One list for both catalogs.** The item is a host and the built-in catalogs are on different hosts, so one list can already admit one catalog and refuse the other. The cost: an allow list that names only skill hosts also refuses every MCP source (`registry.modelcontextprotocol.io`, `api.mcp.github.com`, `desktop.docker.com`).
- **Defaults.** An unnamed key admits every registry, in `oss` and LTS alike: the key is in `BASELINE_UNGATED`, so only a policy that names it narrows Discover. An allow or deny list a policy sets applies on both.
- **When it binds.** Both catalogs build their provider registry once per process, on first use, in a worker thread (`asyncio.to_thread(_get_registry)`), and a refused provider is never registered. A policy change therefore binds at the next gateway start, as for `agent_backend`; a change to the list of MCP sources also builds that registry again.

```json
{"version": 1, "external_access": {"registry_hosts": {"mode": "allow", "allow": ["skills.sh", "api.github.com", "registry.modelcontextprotocol.io"]}}}
```

### Which MCP servers may run — `mcp_servers`

A ruleset with the `mcp_server` matcher. The `mcp` scope judges a tool call by the server's name, which the person who adds the server chooses, so a rename steps around it. `mcp_servers` judges what the server IS (`platform/mcp_identity.mcp_server_identities`), read from the entry that starts it, and never its name. `kiro_crew/mcp_server_policy.py` is the one reader.

| Server | Identity | Rule that matches it |
|---|---|---|
| Remote | its address, without query, fragment or user info: `https://mcp.example.com/mcp` | a URL glob, `https://mcp.example.com/*` |
| Started by `npx`, `uvx` or `docker run` and their siblings | its package: `npm:@playwright/mcp@1.2.3`, `pypi:mcp-server-fetch`, `oci:ghcr.io/acme/tickets@2` | the package glob, with a version or without one, which matches every version |
| Any other local server | its command line with the program's full path: `command:/opt/acme/bin/server --stdio` | a command glob, `command:/opt/acme/bin/*`; the words after the program are matched against the arguments one by one, and a `*` on its own takes any number of them |

A runner call is read as a package only when it is plain. One that adds a second package, names a git or file source, passes an option the module does not know, or points the runner at another registry (`--registry`, `npm_config_*`, `BUN_CONFIG_*`, `UV_*`, `DOCKER_*`) is a `command:` identity, so an allow list that names a package never admits it. A deny list is the weaker form: a server it names can come back as another identity (a wrapper script, a mirror of the image), so a policy that must hold uses `allow`. An address is compared after its `.` and `..` steps are taken, and one that holds a backslash or a placeholder in its host matches no address rule. A rule for a Windows program matches with or without `.exe`, `.cmd` or `.bat`, in any case. A program is read as a runner only when it is the very file this computer starts for that name (`mcp_server_policy._is_host_runner`), looked up as the launcher does, with `${HOME}` and the like filled in. Any other program that is only called `npx` is a `command:` identity: one an entry's own `PATH` leads to, and one in a later folder of the computer's own search path. A bare runner name nothing answers to starts nothing, so it keeps its package identity. An entry with both a `url` and a `command` and no remote `type` is remote to some clients and local to others, so both its identities must be allowed.

- **Where it is asked.** Add and update (`/api/mcp/custom`, `PUT /api/mcp/servers/{name}`, `/api/mcp/project-file`), install (`/api/mcp/discover/install`) and an agent's own request (`member_capability_catalog.resolve_server`) refuse with `403 blocked_by_policy`. A session start leaves the server out: the rebuild writes it into the default agent's spec switched off (`x-kirocrew-withheld: "policy"`), and the session array, the KAS projection, the gateway rewriter and every reader of the shared switches drop it with the withheld code `policy`. A probe does not start it. A tool call is asked again at the PreToolUse gate (`_governance_denial` → `tool_call_refusal`), which covers a policy that changed after the session started for every call that reaches the gate (a server the session started with an [auto-approve grant](#materialised-controls-and-the-one-hook-that-re-derives-them) keeps it until its next start, as under `mcp`), and a call from an MCP app's own page is asked the same way (`mcp_gateway/app_call._governance_denial`). It judges [what was started](#what-a-tool-call-is-judged-by), not what the entry says now. `GET /api/mcp` rows carry the reason in `policyBlocked`, and Add Server results in `blocked`.
- **It lifts by itself.** Every rebuild decides again, so a server comes back once the policy allows it, and one the person switched off stays off. A refused server whose program is also missing carries that reason (`x-kirocrew-missing`), and the pass that finds the program asks the policy again.
- **Not judged.** Kiro Crew's own servers and those of an installed app (`apps` and `app_versions` answer for an app). Kiro Crew's own is known by its launch: the program and arguments Kiro Crew starts under that name (`is_crew_owned_launch`). The same program name in another folder is another server, unless that folder is gone: an upgrade moves the program, and a spec written before it starts nothing. A relative path is never read as gone, since another folder decides what it starts. Another server under one of its names is judged. An app's is known by the stamp the host wrote. A new entry is judged whatever its name or stamp says.
- **Defaults.** Unnamed means no change at all, in `oss` and LTS alike: the scope is in `BASELINE_UNGATED`, and while no policy or profile names it no entry is read. Each server is judged by itself: while the scope is named, an entry that Kiro Crew cannot read is refused with its own reason, at a start and at a tool call, and the servers beside it keep their own answer. An error while the policy itself is read refuses nothing (it is logged and written to the SEL as `governance_degraded`), as the scope is open unless it is named. A profile store that another thread is still loading for the first time is waited for, up to 10 seconds, before a server is started. A refusal is a SEL `governance_decision` row; neither the row nor the reason holds an argument or an address path, because both can hold a key.
- **What it does not reach.** kiro-cli reads a custom agent's own spec file and a project's MCP file itself, so for a server declared only there the tool-call gate is the control: the process may start, its tools are refused, except one that file approves in advance (`allowedTools`), whose calls kiro-cli never asks about. A server no config file holds (a harness's own) has no entry to judge and stays with `mcp`.

#### What a tool call is judged by

A server is read once, when it starts, into a `StartedServers` record: its alias and its identities, or no identity for one that is [not judged](#which-mcp-servers-may-run--mcp_servers) (a session array carries no app stamp, so the entry it was made from says whose it is). Every later call is judged by that record, so an edit of the entry neither lifts a refusal for a server that still runs nor changes whose server it is.

| Who runs the server | Record | Replaced |
|---|---|---|
| A host that is handed its servers at the start (every harness with a session array) | on its client, made when the array is built | with the next process |
| A KAS session, and any other the shared runtime starts | on its handle, made once the host answered the start, load or re-injection (`HarnessAdapter.note_mcp_servers`), from the array and the agents it was given | by the next load the host accepted; an unchanged set keeps the session and its record |
| A process the MCP gateway shares between chats | on `Backend.governed_as`, read before it is spawned (`shared_server`) from the launch and `PATH` as declared (`declared_launch`, taken with the last approval check, so a launch replaced after it does not rename the process), whatever starts it (`node`, for a package Kiro Crew fetched ahead) | with the process |
| kiro-cli | none: it takes a changed agent file by itself, so the file answers, found by the name it declares | |

A chat that takes over a started session takes its record (`bind_session_servers`). A server of Kiro Crew's that a KAS session reaches at a local address (`kas_registry_loopback.WebEntry`) is recorded by the launch behind it, so that address typed by a person is a server like any other. A call an app's page makes, or the gateway makes for a browser tab, is judged by the shared process that serves it. An app's own shared server is exempt while the calling agent's entry carries the app's stamp and still starts what runs. Where one session has two servers under one name, both must be allowed.

The record keeps no environment value and is never logged. It holds at most `_RECORD_CHARS_MAX` characters. A server over that is left out with a warning, and only its own tool calls are refused, with a reason that says so, and only while a policy or profile names the scope. A server the session's record never held (added to the file since) is judged by its entry. A record that cannot be made is logged, and the file answers.

```json
{"version": 1, "boot": {}, "mcp_servers": {"mode": "allow", "allow": ["https://mcp.example.com/*", "npm:@acme/*", "command:/opt/acme/bin/*"]}}
```

### "Share as image" — `capabilities.social_share`

The chat's *More actions → Share as image* turns an assistant reply into a branded
PNG card with a prefilled caption and offers to post it to X or LinkedIn
(`website/src/pages/chat/share/`). The card is rendered and exported **in the
browser** — copy and download never leave the machine, and there is no upload — but
the intent buttons hand the caption text to a third-party site inside a URL. That
makes the entry an egress path for agent output, which a managed fleet may forbid
wholesale. Governed by the `capabilities.social_share` `SCOPE_CATALOG` capability
row (`capability_default=True`, data-only shape — no `CONTRACT_VERSION` or evaluator
change, mirroring the rows above).

**Why the chokepoint is a read.** There is no server-side share action to refuse:
nothing is rendered, stored or posted by the gateway. The control is the dashboard
entry itself, and the only way the dashboard can learn the ceiling's answer is the
endpoint it already fetches — `GET /api/dashboard/config` reports a read-only
`social_share_enabled` (`dashboard/social_share.py`), and the frontend draws the
menu item only when it is `true`. The entry stays hidden until the server has
answered — the endpoint is the authority, the frontend never guesses (the same
posture as the mobile-connect rail row). When Share was the menu's only item (a
loaded window keeps fork/plan as row buttons), the trigger is withdrawn with it
rather than opening an empty menu. A swap that lands while the share dialog is
already open does **not** unmount it: the dialog stays with the user's edited
caption in place, its four share actions are disabled, a notice names the cause and
tells the user to copy their text now (it is not saved on close), and a plain-text
Copy affordance — the caption plus the card's editable text, local clipboard, no
image, no site — stays available so closing
never means silent loss; when the clipboard refuses, the button says so and
selects the caption for a keyboard copy rather than looking like success. The
notice does not name who set the policy (a fleet ceiling and an operator's own
profile pin both land here). In the Security panel's ceiling viewer the scope's row
is labelled after the menu entry it withdraws ("Share as image", translated), so a
user who lost the entry can connect the row to the feature. The field is dropped
from the `PUT` body (both settings surfaces round-trip the whole `GET`), so it can
never be written: governance, not config, owns the answer.

**Shape: the mobile-connect listing, not the startup probes.** The evaluation runs
through `vet_and_audit` on the pinned `dashboard:ui` surface key — never a
caller-controlled header, which would let a request dodge a profile bound to the
dashboard surface — and **every denied decision is honoured**, whichever layer
produced it. This is a per-request dashboard question, so unlike `telemetry` and
`tailnet_origin` (process-wide, session-less, evaluated once at boot) there is no
policy-layer-only carve-out: a Level-2 profile narrowing the dashboard can withdraw
the entry.

**Fails CLOSED** (`fail_closed=True`), joining `capabilities.publish` /
`theme_install` / `telemetry` / `tailnet_origin`: a wrong-DENY hides a convenience
menu item, a wrong-PERMIT offers a "post this to a third-party site" button on a
fleet that forbade it. An unevaluable ceiling is recorded as `denied` with a
`fail-closed` reason.

**Every decision is audited.** Each evaluation the dashboard acts on leaves a
`governance_decision` SEL row (tool `dashboard_config_social_share`), grant and
denial alike, through the shared seam — the read *is* the enforcement here, so it
is not an inspection to leave unrecorded. The endpoint is not polled: the client
fetches it on mount, focus and after its stale window, and otherwise only when the
WS `slots` frame reports a generation change (below).

**Follows a mid-session ceiling swap.** `policy_distribution.apply_ceiling` can
replace the ceiling without a restart. The WS `slots` frame carries the process-local
`governanceGeneration` alongside `gitlabHostsGeneration`; every dashboard-user
socket's existing 5-second status pusher (`ws.py`, `_push_status`) compares the
counter on each tick and asks for a coalesced slots push when it moves — no task of
its own, and deliberately separate from the owner-only credential-refresh driver, so
a fleet that tightened policy while only a non-owner window was open still reaches
that window; the initial frame and the tick's baseline come from one read, so a swap
during connection setup registers as a change. The client invalidates its cached
`dashboardConfig` on a change (and on each connection's first frame, since the
counter restarts with the process) — so a withdrawn entry disappears within one
status tick rather than waiting out the cache's stale window.

**And follows a profile-layer edit.** The value in that frame is
`governance_profiles.governance_answer_generation()`, which is
`context.governance_generation()` plus a module-private `_profile_generation()`
bumped whenever `ProfileStore._ensure_fresh` publishes a snapshot that differs from the one it
replaces (a reload to an equal snapshot decides nothing and moves nothing). The field's
contract is unchanged — it stays an opaque, comparison-only integer, so combining two
monotonic counters is not a change of meaning and no consumer needs to know. This
exists because the ceiling counter alone missed Level-2 edits: a profile file
tightening a capability is enforced on the very next decision (the authorization
path calls `_ensure_fresh`), while the dashboard's cached answer kept the withdrawn
entry until its 30-second stale window, focus, or an unrelated slot mutation.

Detecting the edit needs the profiles directory re-stat'd, and on an idle dashboard
nothing else would touch the store, so the watcher has to be what looks. That walk
lives in a separate `poll_profiles_fresh()`, which the watcher offloads with
`asyncio.to_thread`: `_dir_fingerprint` is an `iterdir` plus a `stat` per file, and
AUTOSDE's `no-blocking-call-on-event-loop` names filesystem walks as the prohibited
class, so a slow or large profile store must delay one socket's tick rather than
stall chat turns and heartbeats for every session. `governance_answer_generation()`
itself is two locked integer reads with no filesystem access, which is why the
synchronous slots broadcast may call it inline. Measured walk cost on one host: 57us
at 5 profile files, 107us at 15, 303us at 50, 1.12ms at 200 — small at a realistic
count and unbounded in principle, hence offloaded rather than defended by the number.

`_profile_generation()` is an OUTPUT of the profile store and must never become an
input to it. Folding it into `_ceiling_token()` — the obvious-looking symmetry with
the ceiling half described below — would make the store reload on every access
forever, because `_ensure_fresh` computes its fingerprint *before* reloading and so
would commit a pre-bump value that the next read can never match.

The Security panel picks the row up automatically (`api_governance_policy` iterates
`SCOPE_CATALOG`; its label is the humanised leaf, "Social share").

**Which sites — the `sites` list.** An inner `sites` ruleset (`identifier` matcher) names the share destinations the dashboard may offer, by id: `x`, `linkedin`, `instagram` (the Instagram link the Wrapped share menu opens) and `native` (the device share panel, which can reach any app) (`social_share.SHARE_SITES`; RFC [crew-lts-edition](../../request-for-change/rfc-crew-lts-edition.md), appendix row "Share to sites"). `GET /api/dashboard/config` reports the permitted ids as the read-only `social_share_sites` (one audited `sites:<id>` row each, skipped when the entry itself is withdrawn). Each destination is offered only while its own id is in that list: the chat "Share as image" dialog draws only the X and LinkedIn buttons it permits, and the Wrapped share sheet draws X, LinkedIn and Instagram the same way and opens the device panel only when `native` and every other id are permitted, because that panel can reach any app (`permitted_sites()` drops `native` otherwise; copy and save stay local and need only the entry itself). Both ask the endpoint again after the card export and before they point the pre-opened tab at the site, so a list tightened while composing closes the tab instead. A failed read offers no site. A policy without the ruleset permits every site; one that lists only `x` and `linkedin` withholds the Instagram link and the device panel, and one that denies `x` withholds the device panel too.

### Bot export and import — `capabilities.bot_share`

A `.kirobot` file carries a Bot's rules, goals, cron jobs with their scripts and the
skills its sender wrote. Exporting one moves that off the machine in a download;
importing one creates an agent, with its rules and cron jobs, from a file the
organisation did not author. Both are owner-only dashboard actions, and before this
row neither was covered by any control. Governed by the `capabilities.bot_share`
`SCOPE_CATALOG` capability row (`capability_default=True`, data-only shape -- no
`CONTRACT_VERSION` or evaluator change). One row covers both directions on purpose:
they move the same file in opposite directions, and a fleet that forbids one almost
never wants the other.

**Where it is enforced.** `dashboard/bot_share.py` resolves the row on the pinned
`dashboard:ui` surface through `vet_and_audit`, FAIL-CLOSED, and every way of
exporting a Bot or of raising or pressing an import card asks it before it does any
work: `POST /api/members/{slug}/export` (preview and download alike, because the
preview already reads what would leave) and its `export/lessons-draft` helper;
`POST /api/members/import`, which raises the `crewmate.import` card; the apply step
of that card, because the ceiling is read at boot and a card lives a day, so a card
raised under one policy can be pressed under another; and `CrewmateSDK.propose`,
the app path to the same card. A denial answers 403 `governance_denied` (an app
gets a `CrewmateProposalError` with the same code) and writes a `governance_decision`
audit row. The export and raise checks happen before the body is read or a copy is
staged, so a refused fleet keeps nothing; a refused press leaves the card pending.
The export check sits in `_owner_member`, after the owner gate, so a non-owner still
gets the owner refusal first.

**Editions.** An absent scope is permitted, so the `oss` edition and an ungoverned
install are unchanged. The enterprise baseline (`BASELINE_CONTROLS`) turns the row
off.

**Not covered.** The dashboard still draws the Export and Import entries when the
ceiling denies them; the user learns of the policy from the refusal. Hiding the
entries is presentation and can follow the way `social_share_enabled` did. Undoing
an import that was already applied is never refused, since leaving is not what the
policy withdraws, and `GET /api/members/import/{sha256}/files` only shows the owner
the copy they uploaded.

### Which ACP harness a deployment may select — `agent_backend`

`agent.acp_backend` chooses the harness a session runs on (kiro-cli, KAS, and
whatever an edition registered — see [harness-parity.md](harness-parity.md)).
Two different questions decide whether a value is usable, and keeping them apart
is what this row is for:

- **Can this build serve it?** `acp_backends.selectable_backends()` — a
  capability fact contributed by the edition that called
  `register_selectable_backend`. Not governable: no policy can conjure a harness
  the build has no code for.
- **May THIS DEPLOYMENT select it?** the `agent_backend` `SCOPE_CATALOG` row
  (a `ScopedRuleset` on the `identifier` matcher; data-only shape — no
  `CONTRACT_VERSION` or evaluator change, mirroring the rows above), so a managed
  fleet can qualify one harness and bound the rest.

**Members are POLICY ids, not the code's spelling** — `kiro` / `kas` / `claude`,
translated by `acp_backends.POLICY_ID_BY_BACKEND`. `ACP_BACKEND_KIRO` is the
empty string internally, which no identifier matcher can carry: an empty
allow/deny entry is indistinguishable from a typo'd blank a JSON linter would
keep. The wire vocabulary is therefore owned in one place rather than translated
at each reader.

**Additive over a floor.**

```json
{"agent_backend": {"mode": "allow", "allow": ["claude"]}}
```

means **also allow claude**, not **only claude**: `kas`, the floor
(`acp_backends.GOVERNANCE_FLOOR_BACKEND`), stays selectable, because an allow
list that omits it does not remove it. The exclusive reading was rejected because
it can empty the selectable set, and an install with **no startable harness cannot
be repaired from the dashboard**: the trust-root `security_policy.json` is the one
file the dashboard may not write (see
[Self-protection](#self-protection-the-keystone)). The runtime half (re-narrowing
the selectable backends when a policy is pushed while the gateway runs) is open in
#19178; only the semantics is settled here.

KAS is the floor in every build, because the Kiro CLI harness is removed
([decision 2026-12-17](../../decisions/2026-12-17-kiro-crew-runs-only-its-own-kas-engine-and-drops-kiro-cli.md)).
A rule that names `kiro` names KAS, for allow and deny alike, per the maintainer
ruling at
https://github.com/kirodotdev/KiroCrew/issues/21843#issuecomment-7812521302. The
one place it can change an answer is the floor's deny check:
`agent_backend_governance._floor_explicitly_denied` asks the scope about both `kas`
and `kiro` through the scope's own matcher, so a rule denies `kiro` in every
spelling and pattern it already matched, logs a warning when `kiro` is the id it
denied, and no policy document is rewritten. An allow of `kiro` changes nothing,
since an allow list that omits the floor keeps it.
Outside an LTS build (`acp_backends.floor_is_deniable`) an EXPLICIT deny of the
floor removes it (`agent_backend_governance._floor_explicitly_denied`, which reads
`Decision.explicit_deny`), so a policy that denied KAS by name before keeps
denying it; an evaluation error keeps the floor. A floor kept although the scope
did not permit it (an allow list that omits it, an evaluation error) is audited
as `allowed` under its own rule `floor-kept` and layer `floor`, with a reason that
says why it was kept, never with the refusing decision's fields; and `apply_selectable_denials`
keeps it in the set whenever nothing else would be left, so every reader still
gets a backend id. A floor kept that way although the policy denied it does not
run: `agent_sdk.backends.floor_denied_by_policy()` is true and the KAS harness
refuses every spawn with `FLOOR_DENIED_REFUSAL`. A choice that lands on a denied floor
takes the first selectable harness in sorted order (`agent_sdk.backends._fallback_backend`).
On a host the engine cannot run on (no build for its platform, a glibc below the
floor) the gateway still starts and KAS stays selectable: a KAS session there is
refused with the cause and the advice to pick another harness
(`acp.kas_engine_install.host_unsupported_message`).

In an LTS build ([rfc-crew-lts-edition](../../request-for-change/rfc-crew-lts-edition.md)
D6) no rule can remove the floor, and the baseline minimal set is `kas`. A KAS
proven unable to start refuses the gateway start when the main backend runs KAS,
and otherwise refuses each gateway session whose resolved backend is KAS
(`lts_boot.require_kas_harness`, `lts_boot.refuse_unstartable_kas`). The
knowledge model pool refuses there before any process exists
(`KnowledgeHarnessUnavailable`). A background runtime whose `agent.acp_backend`
cannot be read takes the build's floor, and refuses that KAS the same way.

**Enforced by RECOMPUTING the registry, not by a per-decision read.** This is the
one scope here whose answer is materialised instead of resolved at each decision.
`agent_backend_governance.narrow_selectable_backends()` iterates the BASELINE
(`registered_backends()`), asks the scope about every non-floor member (and,
outside LTS, whether the floor is explicitly denied), and
assigns `baseline - denied` whole via `apply_selectable_denials`. An error that
stops the whole recompute leaves only the floor selectable when the ceiling or a
loaded profile constrains `agent_backend` (`_scope_governed`, which counts an
unreadable ceiling as governed, and so does any allow list, even `["*"]`), and
leaves the registry as it was when none does (an explicitly denied floor stays
denied, so its spawn still refuses, and each removal is audited under rule
`recompute-error`),
so an install with no such policy keeps every harness. One call site,
**outside** `KiroCrewConfig.load()`:

| Call site | When | Why it is needed |
|---|---|---|
| `platform/bootstrap.py::bootstrap_context` | after `set_context`, and after every edition's `register_acp_backends` | the first session already sees the policy, and nothing an edition registers later escapes it |

**When a policy change binds: the next gateway start.** `apply_ceiling` replaces
`current_context().governance` mid-process — the poll thread reaches it through
`refresh_now()` — and every other scope on this page picks that up on its next
decision. This one does not, deliberately.

Re-deriving the registry there would bind the new ceiling for backend SELECTION only.
Sessions already running the now-denied harness, and providers already in the warm
pool, keep going: nothing in this scope can retire them, because retiring live work is
a session-lifecycle capability that does not exist yet. The operator-visible result
would be the worst of both — the option disappears from the panel while the harness is
still in use, which reads as "it stopped being used". A narrow promise kept beats a
broad one that quietly holds only for new sessions, so the contract is stated plainly
instead: the set is decided at gateway start, and editing policy takes effect on the
next start. The dashboard panel says exactly that
(`set_is_fixed_at_gateway_start`), and
`test_apply_ceiling_does_not_renarrow_the_registry` pins it so the omission cannot be
mistaken for an oversight and quietly "fixed" without the retirement half.

Assigning rather than subtracting still earns its place at one call site: the recompute
is idempotent, order-independent and reversible, so adding the runtime call site once
retirement exists is a one-line change rather than a redesign of the primitive.

**Why it cannot be a per-decision read like every other scope.** Three
harness-parity invariants rule out each of the otherwise-obvious positions:

- **H3** — the single selectability gate `resolve_selected_backend` runs inside
  `KiroCrewConfig.load()` and must never read the platform context:
  `current_context()`'s lazy branch loads config, so resolving a ceiling there
  re-enters the load that called it. The gate cannot ask.
- **H4** — selectability has exactly ONE gate. A second derivation (an
  intersection in the dashboard handler, say) is the drift the registry replaced.
- **H13** — the Kiro construction path gains no conditional in service of an
  adapter, which rules out `create_provider_factory`; a test asserts no governance
  call appears there.

Narrowing the registry satisfies all three: the context is installed at the one call
site (so no re-entrant load), the registry stays the single source, and no call
site changes. Everything downstream inherits the narrowed answer with no code of
its own — `resolve_selected_backend` degrades a now-denied persisted value to the
floor with a logged reason on the next load, and the `PATCH
/api/config/kirocrew` allowlist, `GET /api/config/schema`, `GET /api/acp-backends`
and the provider factory all read the one derivation
(`dashboard/core_config_schema.py::_selectable_acp_backends`). `bootstrap_context` additionally
re-runs that SAME gate over the config instance it is holding — that instance was
normalised before the narrowing — rather than adding a second gate anywhere.

**`GET /api/acp-backends`** is the operator-facing view of the outcome: one
owner-only row per backend in `ACP_BACKENDS_KNOWN`, carrying `selectable` (build
capability ∩ this deployment's policy, from the derivation above) beside
`installed` (is the harness on THIS machine, from `agent_sdk.probe_backends`).
The two facts are deliberately not conflated: a policy-denied harness and an
uninstalled
one need different operator remedies, and the dashboard must not offer an install
instruction for a backend an administrator pinned off.

**Fails CLOSED to the floor, which is what keeps fail-closed from meaning
bricked.** `governance_permits(..., fail_closed=True)` denies for an error raised
inside it, and `_scope_permits` additionally denies for what that helper does not
swallow (an absent platform context, an import failure) — so an unqualified
harness never becomes selectable on an unreadable policy. Without the floor,
closed and bricked would be the same state. `narrow_selectable_backends` itself
never raises: a boot that aborts because a policy could not be evaluated is worse
than one that starts on the floor alone (it leaves the registry as it was, plus a
logged warning).

**Audited in BOTH directions**, unlike the publish gate which audits denials
only. Every decision lands a `governance_decision` SEL record through
`log_governance_decision` with `outcome` `"allowed"` / `"denied"` — the vocabulary
`sel.py` pins and `governance_profiles` emits, so a log query for allowed
decisions cannot miss this scope. The full record is kept because the decision is
materialised: it runs once per process boot (each process that calls
`boot_platform`), not per panel open and not on a pushed ceiling, so its volume
follows process starts (for example each CLI command, MCP server process and
script cron run), not requests — and *which harnesses did this deployment admit* is
the question an operator actually reconstructs afterwards, which a denials-only
log cannot answer. Audit failure is swallowed: an unwritable log must not decide
which harness starts.

Every decision is bound to `HOST_SESSION_KEY` (`_host`), **not** an empty session
key, and that is load-bearing rather than cosmetic: an empty key classifies to
surface `unknown` and matches no profile, so a `surface:host` profile would be
silently ignored and the harness it denies would stay selectable. It is the same
binding app activation and the messaging host gates use — see
[`host` surface](#profile-resolution--binding).

The Security panel picks the row up automatically — `api_governance_policy`
iterates `SCOPE_CATALOG`.

### Auto-approve grant lifetime — `yolo_duration`

`agent.yolo_duration` accepts timed ad-hoc choices (`30m`, `1h`, `6h`, `12h`,
`24h`) plus `until_shutdown`; the timed default is `6h`. The `yolo_duration`
`SCOPE_CATALOG` row is a `ScopedRuleset` on the `identifier` matcher and governs
only the two no-expiry members: `permanent` (the standing
`agent.dangerously_skip_permissions` declaration, and `gateway --approval yolo` for
its launch) and `until_shutdown` (an ad-hoc grant with no timed expiry). Timed
choices remain bounded by the ordinary config and `SafetyOverride` ceilings rather
than this scope.

Both decisions resolve against `HOST_SESSION_KEY` with `fail_closed=True`. Denying
`permanent` makes `grant_declared_yolo()` fall back to the configured ad-hoc
lifetime; denying `until_shutdown` makes `resolve_configured_duration()` fall back
to the default 6-hour TTL. The resolver reads live config on each ad-hoc activation,
so a saved duration change applies to the next grant without a gateway restart.
`/api/status` reports the configured label and whether `until_shutdown` is
permitted; the Settings UI can therefore withhold a no-expiry choice that the
server would refuse.

**`yolo_max_seconds` (policy top level, policy-only).** A positive whole number
of seconds no auto-approve grant may outlast (RFC crew-lts-edition,
appendix row "Auto-approval duration"); any other value fails the load, and a
profile carrying it is rejected. Read through
`safety_override_permits.yolo_ttl_cap`, a memory read of the installed ceiling.
Under a cap `declared_grant_permitted()` and `until_shutdown_permitted()` answer
false, `_commit_activation` installs a permanent or longer grant as a timed grant
of the cap, scoped activations are held to it, a renewal (session-wide or a
task's activity renewal) cannot carry a grant past its activation plus the cap
(`ceiling_reached`), the cap is re-read under the state lock at every commit, and
a ceiling install that sets one (`_push_yolo_policy`) moves the deadline of every
live grant to its activation plus the cap before it publishes the permitting
verdict (the invalidation mask denies until then) (`SafetyOverride.clamp_to_cap`): one
already past it expires on its next read through the TTL-lapse path, and the
inherited trust suspended for it is not restored. With no cap an `oss` build is unchanged and an
LTS build caps at 1800 seconds (`30m`, the shortest choice); the baseline
already denies `yolo` there until a policy permits it. Two tiers fold to the
lower cap.

**`mcp_registry_local_control_plane` (policy top level, policy-only).** A JSON
boolean, `false` when absent; any other value fails the load, and a profile
carrying it is rejected. It is the admin's opt-in for a registry-governed host
(`agent.mcp_registry_mode`): `true` lets `acp.session_mcp.kiro_control_plane_servers`
mount Kiro Crew's per-session identity element for `kirocrew-core` and
`kirocrew-cron`, which launches those two from the local install instead of the
registry catalog's entry. Opt-in Crew servers and builtin app servers stay under the
catalog either way. Off, nothing is mounted under registry mode (unless
`kiro_cli.registry_governance_known_unreachable()` says no admin registry can
govern the sign-in) and identity-scoped calls from those servers are refused
`identity_unattestable`, with text naming this field; a refusal from any other server,
or one made with the field already on, does not name it, since the field cannot fix
it there. Because it widens the host it is in the authority-only class: a lower tier
cannot supply it, and the authority's value stands.

**`mcp_registry_mode` (policy top level, policy-only).** A JSON boolean, `false`
when absent; any other value fails the load, and a profile carrying it is rejected.
`true` puts every host that reads the policy in MCP registry mode whatever its own
`agent.mcp_registry_mode` says, so an admin turns the mode on for a fleet once
instead of on each machine. It is read through `registry_mode_set_by_policy()`, and
every reader of the mode takes `agent.mcp_registry_mode is True or
registry_mode_set_by_policy()`: the agent spec's registry marker and withheld servers
(`managed_mcp._read_mcp_registry_mode`, both its branches), the session readiness
wait (`runtime_session_load._declared_governed`), the registry loopback site
(`registry_loopback_boot.start_if_declared`) and `kirocrew doctor`. A ceiling that
cannot be read answers `False`, so the local value decides, as before the field
existed. The local value is never rewritten: `kirocrew config get` (keyed or whole)
and the `GET /api/config/kirocrew` body show the mode on while the policy sets it, and
`config get` says on stderr that the policy sets it; `config set
agent.mcp_registry_mode false` still writes the local value and changes nothing
while the field is on; taking the field out gives each host its own value back. The
per-session registry notice on KAS, the KAS start warning and `kirocrew doctor`'s
remedies name the policy instead of the local command.
The loopback site binds only when the gateway starts, so the field takes full effect
at the next start. It is in the authority-only class: registry mode also binds that
loopback site and loosens the readiness wait, so it is not a pure narrowing, and a
host's own config can turn it on anyway.

**Minimum deny-rule stop — `deny_rule_min_stop` (policy top level, policy-only).**
An object from a built-in denied-command rule id, or `*` for every rule (custom and
edition rules included), to the lowest stop that rule may sit at while it is on:
`normal`, `approve_for_me`, `trust` or `yolo` (the ladder of
`security.deny_scope`, without `off`; `parsing.DENY_RULE_MIN_STOPS`, pinned equal
to it). Any other key or stop, or a value that is not an object, fails the load,
and a profile carrying it is rejected. Example: `{"deny_rule_min_stop": {"*":
"trust", "iac-teardown-terraform-destroy": "yolo"}}` keeps every rule's
card from being answered by Trust or Approve for me, and that one rule's card
from being answered even by YOLO. This minimum is the only thing that holds an
ordinary rule at `yolo`: a stop the owner saves for one ends at `trust`, and a rule
held for a person (a disk or home wipe, a refused protected-branch push, a reverse
shell) sits at `yolo` with no entry
([2026-12-21](../../decisions/2026-12-21-only-the-class-held-for-a-person-reaches-the-yolo-stop.md)).
Read through `deny_scope.policy_min_stop`, a memory read of the
installed ceiling (the higher of the rule's entry and `*`; `normal`, no minimum,
when it names neither; `yolo` when the ceiling cannot be read). A rule's stop is
the higher of its saved stop and this minimum, everywhere the stop is read.
`PATCH /api/security/denied-commands/scope` refuses a named rule at a lower stop
other than `off` with 409 `policy_min_stop`, Set all rules writes each rule's own
minimum when it is higher, and the snapshot names each row's `scope_min`, which the
Settings slider uses to snap up and show a lock line, and its `scope_after` (the
stop the row shows once Set all rules moved every rule to each stop, the strictest
of every rule with its pattern), which the Set all rules dialog counts by, and its
`scope_after_held` (whether a policy minimum sets that stop, read for every rule the
pattern names), which names the rules the policy holds. It never turns a rule on and
never stops the owner turning one off: a policy that needs a rule on in every chat
pins it with `commands`, which also takes its card away. Two tiers fold key by key
to the higher stop, a key one tier names standing (the restriction class of
`_intersect_ceilings`). No LTS baseline value: with no entry, every edition
keeps the saved stops. RFC crew-lts-edition, appendix row "Minimum deny-rule
stop". Pinned by `test/test_deny_rule_min_stop.py`.

**LTS values under local tiers.** In an LTS build
`tiers._with_lts_value_floors` fills the authority's `updates.channel`
(`stable`), `yolo_max_seconds` (1800) and, when `slack` is a permitted member, an
empty `channels.posture.slack.allowed_channel_ids` before the tiers fold, the same
way the baseline controls are filled. A home or env tier can therefore only narrow
these values, never supply them; a central policy's own values stand, and a local
authority's may only narrow the floors.

### Which tool-approval modes a deployment may select — `approval_modes`

The dashboard approval-mode picker offers four modes: `normal` (interactive:
every tool asks except what the gate's read-only row approves in every mode —
the reads, searches and fetches it proves, and read-only shell commands that
do not run `git`), `trust_reads` (also auto-approve Kiro Crew's own read-only
MCP tools, `hooks._FIRST_PARTY_READ_ONLY_MCP_TOOLS`), `trust` (auto-approve
the active slot), and `yolo` (auto-approve every tool everywhere). The
`approval_modes` `SCOPE_CATALOG` row (a `ScopedRuleset` on the `identifier`
matcher — data-only shape, no evaluator change, mirroring `agent_backend`
above) lets a managed fleet forbid an auto-approve mode and force interactive
approval.

On a KAS chat a person drives from the dashboard, the picker can also offer
**Approve for me** (`approve_for_me`, set through
`POST /api/chat/slots/{slot}/approve-for-me`), where the engine judges each call
(see [security.md](security.md), "KAS approve-for-me"). It is no rung of the
trust ladder and not in `KNOWN_APPROVAL_MODES`; it has a verdict of its own
(`approval_mode_policy.APPROVE_FOR_ME_MODE`), and its default follows the
edition (`edition.is_lts()`, fixed at build time; no config key changes it).
Every build not stamped LTS reports `oss`, source checkouts and downstream
builds of this core included, and gets the `oss` column on purpose
([decision](../../decisions/2026-12-08-approve-for-me-is-on-by-default-where-no-approval-modes-rule-refuses-it.md)):

| Installed `approval_modes` rule | `oss` | `lts` |
|---|---|---|
| none (no policy, or a policy with no `approval_modes` rule) | permitted | denied |
| `allow` list names `approve_for_me` | permitted | permitted |
| `allow` list omits it (even if it allows `trust`) | denied | denied |
| deny-mode rule that names it | denied | denied |
| deny-mode rule that leaves it out | permitted | denied |
| cannot be read | denied | denied |

On `oss` the rule answers it as it answers any mode (`_query_level`), so a
composed rule is still the AND of its tiers and a lower tier can only take it
away. On `lts` only an `allow` list that names it, in either tier of a composed
rule, opts in, and the whole composed rule must still permit it. An `lts`
build's installed ceiling always carries the baseline `approval_modes` row,
whose `allow` list omits it, so it stays off until a deployer lists it.

**The scope governs `trust_reads`, `trust` and `yolo`; `normal` is the floor**
([RFC D9](../../request-for-change/rfc-crew-lts-edition.md)). The KGL term is
`permission_mode`; the translator adds `normal` back to a rule's allow-list and nothing
else, so `match: ["normal", "trust_reads"]` denies `trust`:

```json
{"approval_modes": {"mode": "allow", "allow": ["normal", "trust_reads"]}}
```

This is distinct from the ordinal `approval_mode` scale
(`yolo < auto < interactive`) documented under the archetypes: that clamps a
single ceiling, whereas `approval_modes` denies a named mode.

**`normal` is non-deniable.** It is catalog DATA —
`ScopeSpec(..., always_permitted=("normal",))` — and `_parse_control` refuses any
ruleset that forbids it, directly or by an allow-list that omits it, with
`PlatformCompositionError`. Denying it would leave no selectable mode and brick tool
approval, and the trust-root `security_policy.json` is the one file the dashboard may
not write to repair it (see [Self-protection](#self-protection-the-keystone)). The
refusal happens at parse time, because a policy that misdescribes the posture is worse
than one that fails to load. A mode id Crew does not know (`approval_mode_policy.
KNOWN_APPROVAL_MODES`) is refused by `approval_mode_permitted` and by `api_chat_mode`
(`400`).

**`trust` and `trust_reads` are enforced where they are set and where they are
honoured.** `kiro_crew/approval_mode_policy.py` holds a pushed verdict
(`session_mode_permitted`, `disabled_session_modes`), resolved once per ceiling install
like the `yolo` one below. It is read from the installed ceiling's `approval_modes`
rule alone, in memory with no file read: a governance profile does not narrow these
two modes, and one (or a policy `fallback`) that denies either is refused at load
(`ScopeSpec.profile_always_permitted`). While a ceiling is being installed and when the rule
cannot be read, both are denied only if the installed ceiling
has a rule refusing one of them; with no such rule they stay permitted. Before any
ceiling is installed, a read whose context cannot be composed
(`PlatformCompositionError` on a non-standalone profile, or any other error) denies
both, since the rule cannot be read; the failure is not cached, so the next read
tries again. Set sites
refuse a denied mode before any mutation: `api_chat_mode` and `apply_approval_mode`
(every dashboard, cron `set_session_mode`, crewmate Profile and workflow write), the
approval card's Trust and Trust-reads actions (`api_chat_slot_approve`), the crewmate
record writes (`PUT /api/agents/{name}`, create), a cron job's `approval_mode: "auto"`
(`cron_service.fields`), a spawn's `approval_mode: "auto"` and the config fallback in
the subagent admission gate and `resolve_parent_policy`, a Claude Code session's
requested `auto` (`KIROCREW_CC_PERMISSION_MODE`, whose classifier approves a call
without asking: `_apply_claude_requested_mode` sends no `session/set_mode` `auto`),
and the Trust buttons of the
messaging transports (`messaging.session_trust.add_trusted_session`, the Slack and
Telegram press handlers, the typed Trust reply's grant in `deliver_verdict`, a channel's `trust`
decision): a press there approves the one tool. A crewmate's unset or stored Profile
mode is clamped to the highest permitted mode (`clamp_session_mode`), and so is the
owner's stored start mode for a plain New chat or a fork the owner makes
(`dashboard.default_approval_mode`, seeded by `dashboard/chat_default_mode.py`): a denied Reads or Trust leaves the chat on Normal,
the create still succeeds, and its reply carries `default_mode_refused: "policy"`. A
verdict still being installed is waited out first (`ensure_resolved`), so a passing
deny is never what the chat starts on. Read sites mask
a grant made before the deny: `_ChatSlot._trust` / `._trust_reads` read back only what
the policy permits, `SessionManager.get_approval_policy` returns `""` for a stored
`"auto"` unless a session-wide YOLO grant is live, `is_session_trusted`, a channel's
`trusted`, the messaging driver's `trust` / `trust_reads` ladder, a cron job's
`auto` at fire time, and a requested-`auto` Claude Code session's approving mode at
the end of each start and before each prompt (`_restore_claude_asking_mode_if_due`
moves it to `default`). At the install that resolves a deny, `register_deny_hook`
callbacks drop what the mask hides. The dashboard callback drops slot flags and their
stored `"auto"`; the messaging callback drops the Trust set. The Claude callback walks
a weak registry of requested-`auto` clients whose sessions have callable tools,
captures each live process in an approving
mode and schedules that exact process to stop on its own event loop. Side Chat and
zero-tool sessions are neither followed nor registered, because their reported mode
cannot approve a callable tool. Before the stop,
it settles every current unasked call that has no row yet and builds its
`interrupted_by_policy` SEL row without awaiting; it writes those rows only once the
process is stopped. Every interrupted row is `claude_unattributed` with reason
`claude_unasked_call`, while `permission_mode` keeps the confirmed mode, because a
following permission request may still be unread when the stop lands. Nothing awaits
between a captured-process identity check and the
stop, so a delayed callback cannot stop a replacement session. The callback sends no
`session/set_mode` and reads no stdout, so it can land while startup or a pre-prompt
restore owns the stream. The restore re-reads the denial mark and the current
process's stop task after every wait; a hook that lands during the verdict wait owns
the stop, with no restore audit or mode request. A prompt whose restore is in flight
fails once with the process-exit error, and the next prompt starts a fresh session
whose start reads the denying ceiling and keeps `default`. The stop runs the client's
own teardown (`_claude_stop_session`, `_kill_process_ending_leftovers`, `_kill_process`)
with the process, start identity and child snapshot captured before any await, so the
session read, the tree kill and the bounded wait reach only that process, and the
client's kill-origin and Windows-cleanup marks are written only while it is still the
client's process. On Windows that teardown drains the captured process's tree by its
handle, also once the root has exited. A stop whose teardown raises does not count the
denial as handled. On POSIX the next prompt's restore then moves the session to
`default`, or stops it if that move fails. On Windows the failed drain leaves the cleanup
mark set, so the next prompt's readiness check kills and resets the session before any
restore runs. The denial is recorded once per process, by whichever of the hook and the
restore reaches it first. A deny that finds a client's event loop closed, or open but not
running, cannot run that teardown, so it is recorded with one warning and the captured
process is killed from the installing thread; this path writes no interrupted rows (a
queued stop that runs later writes its own). On POSIX the
root's process group goes first, when `process_identity.isolated_group_of` vouches for it
with the captured start identity: on the default Linux spawn that group holds Crew's sandbox
launcher, the adapter and every tool process that stayed in it. The root is then killed
through its process object. A process that left the group, a group that cannot be vouched
for, and on Windows everything below the root are left to the runtime reapers. An open
loop also gets the normal stop queued, so its teardown finishes if the loop runs again; a
loop that stops after that check and before it runs the queued stop does not run it until the
loop runs again, and never if the loop is closed first; until then nothing kills that
process.
Separately, a mode report read after a requested-`auto` start has settled that puts the
session in a mode it may not hold (`acceptEdits` or `bypassPermissions`, which it never
requested, or an `auto` Crew withdrew, the ceiling does not permit as `trust`, or that a
session on the foreign-`settings.local.json` exclusion path reached, unless the file it
leaves out is another Crew session's seed, both file-ask builds succeeded, and its own
start request carried all of Crew's file ask rules) schedules the same
captured-process stop from the existing reader and waits for it before that reader can
dispatch an agent-started turn. Any other settled `auto`, such as the end of a `plan`
cycle approved with the adapter's "use auto mode" option, schedules nothing; a report read
before the start settles
(the start drain, or a fresh conversation until it returns) still uses the restore. The callback writes the
`mode_change:claude_auto` / `approval_mode_denied_by_policy` SEL row directly on its
installing thread. Requested-mode audit sites reached from the ACP loop use
`asyncio.to_thread`, so first-use SEL initialization never blocks that loop. A later
policy that allows the mode again therefore brings back no grant nobody re-made. A
channel's persisted `trusted` flag is masked, not dropped.

**Enforced at every `yolo` surface**, because a mode is only actually off if every
path that can arm it — and every path that HONOURS an existing grant — refuses:

- `dashboard/chat_api/slot_approval.py::api_chat_mode` — the explicit mode switch. Refuses
  with `403` + `mode_disabled_by_policy` **before any mutation**.
- `safety_override` arming — `_commit_activation` and `activate_scoped`,
  fail-closed, so YOLO stays blocked however it is armed (dashboard, Slack `!yolo`,
  the `/yolo` slash handler, config).
- `safety_override.is_active` / `is_scope_active` / `renew_scoped` — the consult
  points that honour a LIVE grant. Gating only at arming left an already-armed grant
  running to its own TTL, so an admin who denied `yolo` mid-session kept
  auto-approving every tool for up to 24h.
- `safety_override.renew` — the one path that can arm a grant that already LAPSED.
  A deny does not revoke a lapsed grant (there is none to revoke), so its 5-minute
  renew grace window outlives the install. `renew` refuses under a deny, at entry and
  again under the lock before it commits, and answers `reason: not_active`.

**A denial REVOKES the grant; it does not merely mask it.** This matters because the
same predicate answers two different questions. `is_active` is both "may this tool
auto-approve?" and, for every caller that asks "is there a grant to clear?", the
liveness test — Slack's `!yolo off` is `if is_yolo_mode(): disable_yolo()`. An earlier
revision left `_active` set and only reported `False`, so inside a denial window that
branch reported "already off" and cleared nothing, and a later policy relaxation
resurrected auto-approve the operator had explicitly revoked. Tearing the grant down
makes both readings agree. The cost is that a policy which denies and then relaxes
requires a fresh arm, which is the honest outcome anyway.

The teardown runs at the moment the denying ceiling is INSTALLED, not on the next
`is_active()` call — `safety_override.revoke_for_policy` drops the session-wide grant
and every scoped grant, then fires `_on_expired("policy")`. That callback is the rest
of the revocation, and it is not optional: a dashboard grant also writes
`approval_policy="auto"` onto the slots and into the shared channel-trust mapping, and
the parent-trust check in `subagent_manager/admission/gate.py` reads *that policy* rather than any flag in
`safety_override` — so a revocation that stopped at the flag left `spawn_run`
auto-approved. `is_active` / `is_scope_active` / `renew_scoped` keep their policy check
as the fail-closed mask if that teardown was partial.

**Every refusal is SEL-audited.** A governance denial that leaves no trace is
indistinguishable from the request never having been made, which is exactly the
record an operator needs after an attempted escalation. The audit is best-effort at
each site: an SEL write failure never turns a refusal into a grant.

**The verdict is PUSHED at ceiling install, never polled.** Resolving the scope walks
the profiles dir (`iterdir` + per-file `stat`), and every consumer is on a path that
must not do that: `status_snapshot` is emitted on the 5s WebSocket push, `is_active` is
the predicate every transport hands to `TurnDriver` (so it runs per *tool call*), and
arming reaches the module from the event loop through synchronous callers. So
`approval_mode_permitted("yolo")` is resolved **once per ceiling**, by a hook
`safety_override` registers with `platform.context.register_ceiling_install_hook`.
`platform.context._install` is the single writer of the active context — central
distribution (`policy_distribution.apply_ceiling`), boot, the lazy default and the test
reset all go through it — so no ceiling escapes the hook. Every consumer
(`yolo_policy_permits()`, and `cached_disabled_approval_modes()` on top of it) is then a
bare attribute read: no TTL, no lock, no thread.

A governance-evaluation error at install time resolves to **denied**, and a process
that reads the verdict before any ceiling was installed resolves once through
`current_context()` — which composes and installs the standalone default, firing the
same hook. A host whose context refuses to compose (a governed profile whose boot did
not run) leaves the verdict denied, which is the fail-closed direction.

The verdict is pushed rather than pulled from a cache (a TTL plus a
governance-generation stamp, refreshed on a worker thread), and the reason is worth
recording. Polling a value that
only changes on a discrete event needs a freshness key, a third
`unknown` verdict for the window before a refresh lands, and a per-caller rule for
collapsing that third state (approval had to fail closed on it; revocation had to *not*
fire, or an unrelated ceiling install would destroy a live grant permanently). Each of
those is a window in which a permit resolved under a retired ceiling is still served.
Pushing removes those windows instead of shortening them.

The denied set rides the shared `state.status_snapshot()` as
`disabled_approval_modes`. The picker **hides** each denied mode rather than showing
it disabled — a mode that cannot be chosen is simply absent, and `normal` keeps the
list from ever being empty. The one exception is a denied mode that is STILL THE
ACTIVE one: the trigger renders the active mode regardless, so hiding its row too
would put a label on the button with no matching row in the menu. That row stays,
disabled and labelled with the reason, until the user picks something else. The
Security panel lists the scope and its deny-list automatically —
`api_governance_policy` iterates `SCOPE_CATALOG` — so an operator can always see
which modes a policy removed.

**The unattended entry points deliberately do not gate their `auto` on the `yolo`
deny.** Four routes write an `auto` approval policy outside the dashboard mode switch,
and none of them gates it on `yolo_policy_permits()`:

| Entry point | Whose prompts its `auto` skips | What it asks instead |
|---|---|---|
| a cron job's `approval_mode: "auto"` (`cron_service.fields`) | the job's runs | the `trust` deny, when the job is written and when it fires |
| the `approval_mode` field of `POST /api/spawn` (the `spawn_run` tool forwards a cron job's `auto` here; an internal-secret caller keeps `auto` only when its own session already has it: a trusted parent, a cron job set to `auto`, or a sub-agent running `auto`, else the run keeps its session's mode) | the spawned run | the `trust` deny, in the spawn admission gate |
| a spawn's `approval_mode: "auto"` (`subagent_manager/admission/gate.py`; an app's background spawn always passes it) | the spawned run | the `trust` deny |
| config `agent.approval_mode` (default `auto`) | the messaging transports' turns for the owner | nothing; only its subagent fallback asks the `trust` deny |

`yolo` is a person's switch: it auto-approves every tool everywhere, and denying it
takes that switch away. The first three routes have nobody to ask, and the fourth is
the owner's shipped channel default, so gating them on that deny would only turn
shipped defaults into refusals: on a policy that denies `yolo`, every channel would
fall back to interactive (deny-by-default where the channel has no decider), an app's
background spawn would fail, and an owner's `auto` cron job would run with nobody to
approve it. Auto-approve skips the prompt and nothing else: every call still passes
Kiro Crew's own PreToolUse gate, where `POLICY ∩ PROFILE` governs. A policy that
denies `trust` already refuses the first three.

**`approval_modes` is the single precedence point.** Every site that asks governance
whether a mode may be selected or honoured asks `approval_mode_permitted`,
`session_mode_permitted` or `yolo_policy_permits`, and all three answer from the
`approval_modes` scope alone. `approval_mode_permitted` answers `trust` and
`trust_reads` by calling `session_mode_permitted`, so those two modes have one verdict
wherever they are asked. The ordinal `approval_mode` is subordinate to it: only
its boot floor is enforced, its live clamp stays reserved (see its note under "Scope
boundaries"), and it can never permit a mode `approval_modes` denies.

### Computer use has one on/off row (deliberately)

Computer use (see [computer-use.md](computer-use.md)) has **one on/off row,
`capabilities.computer_use`**, for what it may do, and its dispatch path asks nothing else of
governance about the desktop. The one other row it reads, `capabilities.keep_screen_awake`,
governs no action: it is ANDed with the keystone's `keep_screen_awake`
(`enable_state.keep_screen_awake`), so a policy-layer `enabled: false` stops a run from
holding off the screen saver and its lock (a device-management idle lock included) while
Computer Use stays allowed, and the PUT refuses turning the setting on with `409
locked_by_policy`. Default on when named without `enabled`; the LTS baseline keeps it off. The row
(RFC [crew-lts-edition](../../request-for-change/rfc-crew-lts-edition.md),
appendix row "Desktop control") is ANDed with the keystone opt-in in
`enable_state.is_enabled`, policy layer only and fail-closed; the LTS
baseline keeps it off. Nothing finer is governed, as a product decision: there
are no per-action, per-app, observation, target or approval rows under
`computer_use`, and no bundle-id or action matcher; a policy naming such a row or
matcher aborts governance boot (see the `_MATCHERS` note above).

**What replaced it.** One operator opt-in on the keystone `computer_use.json`,
which `security._SENSITIVE_HOME_DIRS` fences the agent away from. The agent cannot
read or write that file, so it cannot enable its own desktop automation — and it
cannot drive Kiro Crew's own window either (`computer_use/policy.py`), so it cannot
click the toggle in the UI. Those two facts, plus the one on/off row, are the boundary.

**What this costs, stated plainly.** There is no way to express "computer use is
allowed but only for Preview", "read-only desktop access", "never type into a
password field" (beyond the always-on floor), or "every action must be approved" as
policy. A fleet that needs any of those should not enable the feature. The
`mcp` scope still works as a blunt instrument: denying `@kirocrew-computer` removes
the tools entirely, which is the one per-tool lever beside the on/off row.

**If finer rows are ever added**, they belong in `SCOPE_CATALOG` (`platform/governance_parts/catalog.py`)
inline (never `register_scope()`d from the feature package): `load_security_policy()`
runs at boot before any feature import, and a policy naming an unregistered scope
raises "unknown governed key … (fail-closed)" — so a lazy registration would abort
boot on every governed host the day a fleet adds the row.

Two things computer use still shares with this module, neither of them a decision:

* `_CU_ACTION_CLASSES` — the code-owned `observe` / `mutate` / `pointer` /
  `keyboard` / `text_entry` / `control` labels. `hooks` reads them for the
  read-only auto-approve — the one live consumer. `gate.is_mutating_action` reads
  them too so "which verbs synthesize input" has one definition, but it currently has
  no caller in the package: it is retained as the accessor an edition would use
  rather than re-deriving the classes, not as a control on the dispatch path;
* `CU_MCP_SERVER`: the server key the read-only auto-approve matches against the
  call's host-stamped identity.

## Audit

`sel.log_governance_decision` records a `governance_decision` event
(`outcome ∈ {allowed, denied}` — the existing permit vocabulary). The SEL writer
applies the baseline credential/exfiltration passes to `metadata` values and the
free-form top-level strings (`operation` / `resources` / `error`) before
persisting, but `redact_via_context` is broader than those passes — so the
operation / item / reason are ALSO redacted via `redact_via_context` **before**
`log`; the writer's pass is a second layer, not a replacement.

## CLI

`kirocrew policy {show [--ids] | validate | explain <scope> <item> [--session-key KEY] [--agent NAME] [--app SLUG] [--json] | explain --batch FILE | profile <name> | source | fetch [--force]}` —
operator diagnostics; `source` and `fetch` are the central-distribution verbs. `show` reports the ceiling's **proven** provenance
(`signed and verified` / `signed but UNVERIFIED` / `unsigned`) rather than a bare
issuer string. `validate` reads the profile store's unrecoverable set before it walks the
profiles directory: a directory it could not list (a file at that path, or `EACCES`, recorded as a
`<dir:...>` entry) prints INVALID and exits 1 under a policy ceiling, as the boot gate
(`assert_profiles_within_ceiling`) would refuse it, and only warns on a standalone host; a missing
directory still prints `(no profiles directory)`. Under each profile the store substituted, `validate`
prints a `cause:` line, and `profile <name>` puts the same cause in its fallback warning
(`fallback_profile_cause`: the read error, the parser's message such as the field it refused, or
the `extends` parent that is missing, chained or failed to load). `show` and `profile` print each
control in words (`allow only: a, b`, `allow all except: x`, `enabled`, an ordinal's value), not as
a dataclass repr; each entry, key and cause goes through `safe_terminal_line`. `explain` traces the rule/layer/reason of `resolve(ceiling, profile, scope, item)` —
the question `gate_decision`'s main loop asks of each pair, though its alias groups, deny-only
aliases and `own_scopes` off-scope pairs refuse on an allow-mode miss less often (an explicit deny
binds in all of them) — and, as `gate verdict`, `gate_decision` over the item read as a display
title with no arguments, which ignores the scope. Both read one item or one display title and do
not model `command_chains: each`. `--json` prints that answer as one object (the
inputs plus `verdict`, `profile`, `rule`, `layer`, `reason`, `explicit_deny`, `gate_verdict`,
`gate_reason`); `--batch FILE` (`-` = stdin, read as bytes and decoded as UTF-8 like a file, not in the console code
page; a path is read through `safe_read_file`) answers one
JSON Lines request per line (`scope`, `item`, optional `session_key`/`agent`/`app` defaulting to the
flags; other keys ignored) in one boot, each record carrying its `line`, writes an error record
`{"line", "error"}` for an unreadable line or unknown scope, and exits 1 at the end if any line
errored. Deliberately **not** exposed as an MCP tool: it surfaces
governance internals that the agent (the governed subject) should not enumerate.

## Companion (separate package, separate CR)

The `amazon` companion contributes the restrictive posture as its
**bundled `security_policy.json`** (precedence step 3) rather than as code;
capability providers (Midway/SigV4/tunnels) and the SharePoint redaction
carve-out stay as code. It expects `CONTRACT_VERSION == 1` (pinned pre-launch).

## Files

- `platform/governance.py` — the governance model's import path and patch surface:
  every name below is imported, and patched, as `kiro_crew.platform.governance.<name>`,
  and its mirror (`_facade_mirror`) carries a patch to every owner holding the name.
  It keeps the auto-approve surface it decides itself (`may_skip_gate` with
  `BUILTIN_TOOL_SCOPES` / `BUILTIN_TOOL_CAPABILITIES`, `strip_ungoverned_auto_approve`,
  the `hooks.confirm_tools` gate, `may_skip_gate_now`, `withheld_by_confirm_tools`,
  `withheld_by_auto_deny_tools` (doctor names the operator's own rule as the cause),
  `mcp_scope_governed_now`, `sanitize_agent_config_governance`) and the two boot checks,
  `assert_governance_floor` and `assert_governance_paths_protected`. Its owners, one
  responsibility each, lowest layer first; new work goes to the owner it belongs to:
  - `platform/governance_parts/matching.py` — the enforcer-owned registries `_MATCHERS` /
    `_ORDINAL_SCALES`, `register_matcher`, `_norm_item`, `_url_host`.
  - `platform/governance_parts/tool_calls.py` — the computer-use action classes
    (`_CU_ACTION_CLASSES`, `computer_use_action_classes`), `classify_tool_title`,
    `classify_tool_args`, `mcp_title_to_ref`.
  - `platform/governance_parts/archetypes.py` — `Decision`, the four archetypes and
    `_compose_controls`.
  - `platform/governance_parts/catalog.py` — `SCOPE_CATALOG` (with the CAPABILITY-DEFAULT
    CONTRACT), `ScopeSpec`, `register_scope`, `COMMANDS_SCOPE`, `_SCOPE_ALIASES`.
  - `platform/governance_parts/carriers.py` — `GovernanceCeiling`, `Profile`, `BootControls`,
    `UpdatePins` (`active_update_pins`), `PolicyDistribution`
    (`active_policy_distribution`), the `capabilities.agentcore` posture,
    `deny_all_profile`, `compose_profiles`.
  - `platform/governance_parts/parsing.py` — `parse_policy`, `parse_profile`, `_parse_controls`.
  - `platform/governance_parts/signature.py` — `policy_signing_payload` + the
    `identity.signature` verification path, `assert_policy_signature_satisfied`.
  - `platform/governance_parts/tiers.py` — the tier ladder (`TIER_CENTRAL` … `TIER_HOME`,
    `_intersect_ceilings`, `_audit_policy_tier`), the single precedence fold
    `compose_tier_ladder` with its refresh entry point `compose_installed_ceiling`
    (+ `_TierProcessState`, the per-process tier state: the remembered bundled tier
    and the two once-per-process latches), and `load_security_policy`.
  - `platform/governance_parts/baseline.py` — the LTS built-in baseline
    (`BASELINE_CONTROLS`, `BASELINE_UNGATED`); data only.
  - `platform/governance_parts/evaluator.py` — `resolve`, `resolve_ordinal`, `gate_decision`,
    `resolve_pinned_commands` + `COMMANDS_SCOPE` force-pins, `policy_level_control`.
- `platform/admission.py` — `canonical_signing_bytes` / `hmac_signature` (shared
  by both trust roots), `ed25519_verify` (policy issuers only),
  `require_policy_signature` / `trust_keys` / `trust_public_keys`, and
  `read_policy_trust_root` (the side-effect-free trust-root reader).
- `platform/update_governance.py` — the shared update seam (`resolve_remote_url`,
  `git_command_env`, `update_blocked_reason`, `update_required`, `min_version`,
  `manual_check_operator_transport`) called by
  the update handler owners (`dashboard/handlers/updates_verdict.py`, `updates_check.py`,
  `updates_apply.py`), `cli_server_update.py` and the gateway's update owners
  (`slack/gateway_runtime/update_schedule.py`, `slack/gateway_runtime/update_apply.py`).
  It also owns the nested-repo driver probe, `nested_repo_exec_driver_reason`, whose
  `run=` the backend SDK's `nested_repo_driver_reason` sets so every probe git runs
  sandboxed, and which the backend SDK's `nested_repo_driver_reason_unsandboxed` calls with
  no `run=`, for a git the caller runs in its own process ([app-kit-platform](app-kit-platform.md)).
  `nested_repo_config_keys` is the same walk answering the nested repositories' own config
  keys instead of a refusal; the dashboard Git panel runs it sandboxed and matches the keys
  against its filter-driver rule ([learn-cron-dashboard](learn-cron-dashboard.md)). Its `env=`
  is the caller's own git environment: the probe pins follow that env's `GIT_CONFIG_*`
  entries instead of replacing them, so a `safe.directory` given there still trusts the
  same repositories. It opens each nested repository the way `status`'s child git does
  (`GIT_DIR=.git` from its folder), so a submodule that `safe.directory` does not name is
  read as that child reads it.
- `platform/update_fetch.py` — `fetch_and_pin_upstream`, the isolated fetch the update
  check and the unattended apply share. It fetches into a throwaway git dir so no hook in
  the checkout's config fires, and every read it makes goes through
  `update_governance`'s guarded probe. The dir is outside the checkout, so no `includeIf`
  scoped to the checkout matches there: when the caller's env leaves `credential.helper`
  unpinned (it reads the operator's own config), the global and system `credential.*`
  entries are resolved against the checkout and forwarded through `GIT_CONFIG_*` behind
  an empty `credential.helper` reset; the isolated default env forwards none, also on
  Windows, where it still reads the system config. A killed fetch keeps none of its
  download, so the check's deadline (`updates_check._GIT_FETCH_TIMEOUT_S`, 300s) must
  cover the whole transfer of a far-behind checkout. In a partial clone the fetch asks
  for the clone's own filter (`blob:none` or `tree:0`, read from any of its remotes):
  without it the server sends new files as changes to files the clone lacks, and the fetch
  fails. The clone then holds the commit without its files, so a caller names the files it
  reads next (`paths=`; the check names the version file and `CHANGELOG.md`) and the
  missing ones (first the folders above them, in a treeless clone) are fetched by id from
  the same URL, with no commit offered as already present, since the server leaves out the
  files of an offered commit; a failure there leaves the commit as the answer. After every
  fetch, timed-out ones included, it reaps stale `tmp_pack_*` from the checkout's object
  store through `git_tmp_packs`. The
  throwaway dir carries no scratch owner record and no allocator name, so the scratch sweep
  leaves it:
  it is removed on every path, including an error while it is built and a cancel that
  lands while the off-loop prepare step is still building it. A cancel does not wait on
  that worker: whichever side sees the other's mark under one lock removes the dir.
- `platform/policy_distribution.py` — central distribution: source resolution
  (env ∘ the policy's `distribution` block), the append-only
  `register_policy_fetcher` transport seam, the last-known-good cache, the
  `refresh_now` / `validate_ceiling` / `apply_ceiling` / `start_refresher`
  live-refresh path. It stays the import path and patch surface, a mirror facade
  (`_facade_mirror`) that keeps the live-refresh path, the refresher thread and
  `distribution_posture`, over three owners:
  - `platform/policy_distribution_source.py` — the `KIROCREW_POLICY_*` settings,
    the fetch records, `register_policy_fetcher` and the built-in transports, and
    `resolve_distribution`;
  - `platform/policy_distribution_cache.py` — the last-known-good cache and the
    tier's process state, with `reset_process_state`;
  - `platform/policy_distribution_boot.py` — `parse_distributed_policy`,
    `load_distributed_policy`, `fetch_once`, `validate_ceiling` and the
    `_sanitize_detail` redaction sink.
- `platform/server_pattern_reach.py` — whether an operator tool pattern can reach a
  call on one MCP server: `may_match_spelling` (the
  literal-prefix test `server_requires_confirmation` runs over `@server`,
  `@server/<tool>` and `Running: @server/<tool>`) and `may_name_server_call`, which
  `_operator_denies` asks for a whole-server grant (`@server`, `@server/q*`). The gate
  judges such a call's `hooks.auto_deny_tools` under `@server`, `@server/<tool>`,
  `Running: @server/<tool>`, `mcp__server__<tool>` and the bare tool name, so every
  pattern that can match one of those withholds the grant, a bare name or wildcard
  (`read_private`, `delete_*`) included. A pattern keeps it only when it begins `@` or
  `mcp__` and names another server (`@other/*`, `mcp__other__*`), or holds whitespace
  and cannot spell `Running: @server/<tool>` (`*rm -rf*`, `Running: @other/*`): only
  that spelling holds whitespace, one space after `running:`. Kiro Crew's own managed
  servers (`mcp_cleanup.KIROCREW_BIN_MCP_SERVERS`) are judged against their real tools
  instead: a pattern withholds such a server's grant only when it matches one of those
  spellings for a tool the server can expose, switched-off ones included
  (`_managed_spellings`, read through `mcp_discovery_managed.managed_tool_names_for_policy`
  once per server per process and imported only then; a list that is empty or cannot be
  read withholds). So `["*curl*"]` or `["web_fetch"]` keeps `@kirocrew-core` and
  withholds a third-party `@ops`, whose tool names are not known here, and `["delete_*"]`
  withholds both, since it names `kirocrew-core`'s `delete_message`. A pattern that
  names one tool keeps an exact grant of another (`read_private` keeps
  `@server/other_tool`).
- `platform/operator_deny_grants.py` — `sibling_tool_grants`: when only the
  operator's `hooks.auto_deny_tools` withholds a plain `@server` grant (the ceiling
  and profiles permit it, `hooks.confirm_tools` does not name it), the `allowedTools`
  writers (`mcp_sources.sync_shared_server_refs`, which grants the user's own
  `mcp.json` servers, and `auto_approve._apply_allowed_tools_ceiling` and
  `auto_approve.final_ceiling_pass`, which a rebuild of an existing spec meets, for the
  spec on disk; `kas_agents._ceiling_permitted` for the KAS projection) put back one exact
  `@server/<tool>` grant for each tool the probe cache lists
  (`kas_hook_mcp.cached_mcp_tool_names`) that the filter's own predicate permits.
  For one of Kiro Crew's own servers the cache holds no list for, the list is the
  tools the server declares (`mcp_discovery_managed._managed_tools_in_process`; a
  spawned probe may list fewer, and the server refuses a switched-off app's tool in
  band), read only after the deny judgment has imported that module
  (`server_pattern_reach._managed_spellings`).
  A tool any deny pattern can name stays without a grant and is refused at the
  gate; a tool the list does not hold, a cached name with any character outside
  `A-Z a-z 0-9 _ . -` (a glob, brace or backslash escape kiro-cli would read, `/`,
  whitespace), and a wildcard grant get none, so they ask. Never wider than the
  `@server` grant it replaces. Without it, `["@playwright/browser_tabs"]` made
  every other playwright tool ask on each call. The probe cache is in memory and the
  spec is built at boot, before the first probe, so a server found with no list is
  remembered and `ensure_agent_materialized` rebuilds the spec at the next start
  once it has one (`newly_listed`). The same check asks for a rebuild when a server
  lists other tools than the spec was written from, as an edited server can, so its new
  tools get their grant before the next chat starts. The list counts as written from
  once the spec is on disk (`spec_written`), so a rebuild that failed is asked for
  again; the KAS projection reads the rebuilt spec. Until
  then the user-server sync (`add_sibling_grants`, the only caller passing
  `remembered=True`) reads the tool names the server's last successful probe listed,
  kept in `mcp-tool-names.json` under the data home (`mcp_tool_names_store`, written
  for `_cache_probe` on a worker when it runs on an event loop, bounded on write and
  on read, a damaged file read as empty), and asks the
  predicate about each name again. Without it the boot rebuild wrote the spec with no grant for
  the server, so every chat started before the probe asked for approval on each call
  to its other tools, on both backends, also on the first restart after the rule was
  added. A server never probed successfully still gets none. A name read there grants
  nothing the `@server` grant would not, and the denied tool stays refused. For a
  third-party server, or one of Kiro Crew's own servers mounted under another name,
  a `@server` grant the spec held only in its own `allowedTools` is gone from the
  list that rebuild reads, so its other tools still ask after a cold boot: a stated
  limit ([#44187](https://github.com/kirodotdev/KiroCrew/issues/44187),
  `docs/decisions/2026-11-29-a-deny-rule-keeps-a-built-in-servers-other-tools-granted-after-a-restart.md`),
  pinned by `test_a_grant_withheld_before_the_probe_still_asks_after_it`. Granting
  those tools one by one is the workaround: an exact grant survives every restart.
  The shipped `@kirocrew-core` grant is not in that case. The
  `mcp_auto_approve_withheld` record each of them emits names the exact grants put
  back (`stand_in_note`), so the trail matches what was written. The other
  `allowedTools` writers (`mcp_agent_sync`, app agents, doctor's auto-fix) still drop
  the whole server.
- `platform/governance_profiles.py` — `ProfileStore` (hot-reload),
  `resolve_active_scope`, `governance_permits`, `governance_permits_each`,
  `governance_floor_ordinal`,
  `GOVERNANCE_ERROR_REASON` (the eval-error marker consumers match on),
  `vet_and_audit`.
- `security/paths_lists.py` — `_SENSITIVE_HOME_DIRS` keystone entries.
- `security/denied_rules.py` — `pinned_builtin_command_ids` and `pinned_builtin_command_ids_for_snapshot`.
- `agent_backend_governance.py` — the `agent_backend` scope: `SCOPE`,
  `narrow_selectable_backends` (the registry recompute, plus its host-bound,
  both-directions audit), driven from `platform/bootstrap.py::bootstrap_context`
  at each process boot. Runtime ceiling installs deliberately leave the registry
  unchanged until the next start.
- `embedding_source_governance.py` — the `memory.embedding_sources` scope:
  `source_permitted` and `egress_permitted`, both `True` on `oss` before any
  policy read. Asked by `embeddings_model.resolve_custom_model`,
  `embeddings_ollama.resolve_ollama_settings`, the embedder factory and its cached
  re-check in `embeddings_shared`, and the dashboard model apply and status routes.
- `acp_backends.py` — the selectable registry the scope narrows:
  `GOVERNANCE_FLOOR_BACKEND`, `POLICY_ID_BY_BACKEND`, the baseline/effective
  split (`registered_backends` / `selectable_backends`) and
  `apply_selectable_denials`.
- `dashboard/handlers/acp_backend_status.py` — `GET /api/acp-backends`
  (selectability ∩ install state, owner-only).
- `hook_runtime/tool_identity.py` — the computer-use read-only auto-approve
  (`_cu_read_only_auto_approve`, which reads the action-class table rather than a
  governance row); the Plane A gate threading is the tool gate's `governance` tier in
  `hook_runtime/gate_tiers.py`.
- `sel.py` — `log_governance_decision`.
- `messaging/identity.py` — `channel_inbound_permitted` (the per-message inbound
  `channels` gate) + its SEL audit disposition.
- `executors.py` — `governance_executor` (`mc-gov`), the bounded pool the
  externally-paced governance checks run on.
- `dashboard/handlers_system.py` — `GET /api/governance/channels`.
- `dashboard/handlers/security_governance_policy.py` — `GET /api/governance/policy`
  (posture-only serialization), served through `dashboard/handlers/security.py`.
- chokepoints: `sandbox.py`, `mcp_cron_vet.py`, `subagent_parts/agent_policy.py`, `mcp_core.py`,
  plus the audit-only seam `computer_use/gate.py` (not a governance chokepoint:
  `require_computer_use` always proceeds and audits, and `apply_observation_ceiling`
  narrows only the screenshot channel, withheld from a desktop agent session while
  the keystone `desktop_agent_screenshots` leaf is not literally `true`; see
  [computer-use: The desktop agent (macOS)](computer-use.md#the-desktop-agent-macos)).
- `cli_parser_admin.py` (its arguments), `cli.py` (dispatch) / `cli_commands_security.py` — the `policy` command.

## Tests

`test_governance_policy.py` (archetypes + loader + evaluator + E1–E13 vectors +
extensibility), `test_governance_policy_signatures.py` (the `identity.signature`
states, the opt-in fail-closed gate, and the `policy show` provenance reporting),
`test_governance_policy_decisions.py` (an unnamed capability is ungoverned, `policy
validate` names the ungoverned rows, and an alias group is one gate question),
`test_governance_lts_baseline.py` (an unnamed scope answers the LTS
baseline, every catalog scope has a baseline row, and `oss` is unchanged),
`test_governance_lts_tools_scope.py` (a proven non-shell call is judged in
its own scope: read-only tools and `@kirocrew-core` pass an empty LTS
policy, writes and shell stay denied, a local `curl` deny still binds, and the
proof's inputs),
`test_governance_tier_ladder.py` (the tier ladder: that the central document
outranks every local one, that a lower tier can only tighten it, that the reserved
sandbox boot flags compose across tiers, that an env document beneath an authority
is announced once, and that a tier intersect is audited once per pair),
`test_platform_admission.py`
(`require_policy_signature` / shared signing primitives),
`test_governance_boot.py` (compose at boot), 
`test_governance_self_protection.py` (keystone), `test_governance_profiles.py`
(resolution + binding + hot-reload + fail-closed reload dispositions),
`test_governance_gate.py` (Plane A enforcement + audit),
`test_governance_chokepoints_scope_gates.py` (sandbox/cron/spawn/helpers + the
per-transport inbound gates + the capability, app and publish chokepoints),
`test_governance_chokepoints.py` (filesystem/egress at the host gate + the
degraded and fail-closed chokepoints), `test_governance_channels_endpoint.py`
(`/api/governance/channels`, incl. the eval-error→`null` distinction),
`test_governance_policy_viewer.py` (`/api/governance/policy` posture-only, incl.
`test_detail_never_leaks_rule_contents` and `TestScopeAttribution` — that a
host-profile pin is reported as surface-scoped, not install-wide),
`test_governance_distribution.py` and its `test_governance_distribution_*.py`
siblings `_fetch_checks`, `_redaction`, `_publish`, `_cache_trust` and `_ladder`
(the `distribution` block, the fetcher seam and
its transport refusals, the cache and its repoint/staleness rules, the
unavailable dispositions, the live-refresh reject-and-keep path — and the three
controls on the cache itself — `TestAnExposedCacheIsStillReadOnly` and
`TestTheCachePairIsWrittenUnderOneLock` in `_cache_trust`, and
`TestAnUnverifiableSourceIsTreatedAsWritable` in `_fetch_checks`),
`test_sandbox_mount_checked.py` (that all six launcher mounts, including the
read-only bind and its sealing remount, refuse the spawn when they fail),
`test_governance_updates.py` (the
`updates` pins, the shared seam's fail-open-on-error disposition, and the
tracked-remote resolution), `test_agent_backend_governance.py` (the
`agent_backend` scope: the additive-over-floor semantics, the registry recompute
and its restore-on-loosening behaviour, the gateway-start binding contract and that
a runtime ceiling install deliberately does not re-derive the set, the
host-session binding, the both-directions audit, the fail-closed disposition, and
that no second gate exists), `test_computer_use_gate.py` (that the
computer-use gate is audit-only and permits — see the section above), and
`test_governance_parts_facade.py` (that a patch through the facade reaches every
owner holding the name, the owner layering, the surface the facade keeps, its one
logger and the trust-root literal of its boot check).

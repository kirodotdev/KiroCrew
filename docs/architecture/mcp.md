# MCP Server Architecture

How MCP (Model Context Protocol) servers are configured, merged, probed and
loaded, plus the two invariants every new Kiro Crew MCP tool must satisfy: it
ships as an MCP tool (not only a CLI command), and it holds no per-caller state.

Async spawn receipts declare supported parent-work delivery
(`dashboard/handlers/messaging.py::parent_work_supported`). See the
[subagent contract](../system-specs/modules/subagent.md) for the enforced limits
and model-only value judgments.

Related: the CPP extension-point seam this doc reads from is
[platform-context](../system-specs/modules/platform-context.md); the governance
ceiling that filters auto-approve is
[governance](../system-specs/modules/governance.md); the computer-use server's
own gate model is [computer-use](../system-specs/modules/computer-use.md).

> **Design invariant: Kiro Crew does NOT write to provider globals.**
> `~/.kiro/settings/mcp.json` is user-owned. Kiro Crew reads it and never mutates
> it. Kiro Crew's own additions go into the per-agent file it fully owns,
> `~/.kiro/agents/kirocrew.json`. That keeps tools scoped to Kiro Crew out of every
> interactive kiro-cli and Kiro IDE session the user runs outside Kiro Crew. If
> `kirocrew-core` / `kirocrew-cron` ever appear in a provider global, that is
> leftover state from an older install: clean it from the dashboard MCP panel,
> or run `kirocrew setup`, whose setup path calls the narrowly scoped
> `mcp_cleanup.clean_stale_managed_mcp()` helper. One key there is not left over:
> the `disabledTools` that `POST /api/mcp/toggle-tool` writes. Setup keeps it.

## Config file hierarchy

| File | Owner | Purpose | Read by |
|------|-------|---------|---------|
| `~/.kiro/agents/kirocrew.json` | Kiro Crew gateway (`agent.rebuild_agent_config`) | The rendered Kiro agent: model + tools + merged `mcpServers` | kiro-cli, when spawned as the `kirocrew` agent |
| `~/.kiro/settings/mcp.json` | User | Kiro global MCP servers | kiro-cli for all agents; merged into Kiro Crew's agent file at render time |
| `~/.kiro/crew/mcp.json` | User, via the dashboard MCP panel | specific to Kiro Crew additions and per-server tool disables | Kiro Crew gateway only |

Kiro Crew reads every MCP config file (`~/.kiro/crew/mcp.json`,
`~/.kiro/settings/mcp.json`, and every seam-contributed scope global) as JSONC:
comments and trailing commas are tolerated (`user_json.loads_user_jsonc`), so a
commented-out server never discards the rest of the file. The dashboard MCP
panel's writers emit plain JSON, so a save over a file that holds comments or
trailing commas is refused with a `409 mcp_config_has_comments`
(`_refuse_commented_config` / `McpConfigHasComments`) rather than rewriting the
file and dropping them; edit such a file by hand, or remove the comments first.
On Linux, ordinary saves of the Kiro Crew and kiro-cli registries keep the inode that
running sandboxes hold read-only. The writer marks an unfinished save at byte zero.
Kiro Crew readers wait for two matching, unmarked reads. An interrupted save that stays
marked blocks new chats until recovery. The MCP page's saves and its server list answer
`409 config_unreadable` with the repair, and `GET /api/mcp/unreadable` names the file.
A snapshot compares pinned copies of the Kiro Crew registry. If it cannot stage a
complete version, the command refuses the backup and keeps the earlier archives.
An editor that saves by rename puts a new file at the path.

`rebuild_agent_config()` writes exactly **one** file, `~/.kiro/agents/kirocrew.json`.
There is no second rendered agent file: Kiro Crew's provider is ACP-only, and
non-kiro ACP harnesses consume projected configuration rather than another Kiro
agent file.

### Provider-global scopes come from the platform seam, not the core

A provider-specific global (Claude Code's `~/.claude.json`, for example) is
**not** read by this build. It is contributed at call time by the CPP
extension point `McpToolingProvider.extra_mcp_scopes()`
(`platform/interfaces.py`), and the public `DefaultMcpToolingProvider`
(`platform/defaults.py`) returns `[]`. So in this repo:

- `agent._extra_mcp_scope_globals()` yields no paths, so the rebuild merges the
  Kiro global only.
- `mcp_discovery._extra_scope_sources()` yields no extra scopes, so discovery
  scans the two core files only.
- `dashboard/handlers/mcp.py`'s apply and uninstall paths (with
  `mcp_config_purge.py`) write the Kiro scope only.

The three stay symmetric on purpose. If discovery scanned a file that apply and
uninstall could not manage, a server would show up in the dashboard that the
dashboard could never remove, and the rebuild would keep re-merging it into
sessions. `agent._CC_MCP_JSON` and `mcp_discovery.SCOPE_CC_GLOBAL` are retained
as the canonical constants for a companion edition and for tests, not as
evidence that the core reads that file.

### Merge order in `rebuild_agent_config()`

The existing `~/.kiro/agents/kirocrew.json` is the merge **base** when one
exists and `clean=False`, so any server the user already customized survives
(`autoApprove` edits, hand-edits, servers added with `kiro-cli mcp add --agent
kirocrew`), except an entry Kiro Crew copied from the Kiro global or the
`~/.kiro/crew/mcp.json` store, which leaves with its source (*A server renamed or
removed in the Kiro global* below; deleting its `x-kirocrew-copied` key keeps it).
A stdio entry that only this file declares stays when its program is not found:
the pass writes it with `disabled: true` and the record `x-kirocrew-missing`
(`mcp_rebuild_mutes.py`), keeping its `args`, `env` and
`disabledTools`, and the first pass that finds the program lifts that mute. An
entry the user switched off there is kept as it is and stays off.
Onto that base:

1. **App-contributed servers** (`_collect_app_mcp_servers()`), keyed
   `{app}:{server}`, are assigned first so an app's namespaced entry outranks a
   same-named leftover in a shared file. Assignment, not `setdefault`: the
   manifests are authoritative and are re-derived on every rebuild, so keeping
   the previous rebuild's entry would preserve an `autoApprove` grant this pass
   had just stripped.
2. **`~/.kiro/settings/mcp.json`** (Kiro global). An absent name is added. A name
   a PREVIOUS rebuild left behind is *reconciled*: the transport-independent keys
   the source owns (`timeout`, `disabled`) are overwritten, and one the source has
   since dropped is removed, so an edit to the source reaches the generated spec
   instead of losing to the value the first rebuild froze. `disabledTools` is
   reconciled the same way when the source entry declares the server (a `command`
   or a `url`, `mcp_cleanup.mcp_entry_names_launch`): a changed list replaces the
   copy, a removed one is removed, and the worker agent file derived from this spec
   follows. A placeholder the dashboard wrote for a server another file declares
   (`{"disabled": true}`, `{"disabledTools": [...]}`) starts nothing, so it leaves
   the entry's list as it is; sessions read its list from the Kiro global itself
   (`session_mcp_disabled_tools`). It is not the user installing the server
   either. An entry installs its server when it declares it or is a registry
   pointer (`mcp_entry_installs_server`), and only such an entry earns the
   `allowedTools` grant: the shared-server sync (`sync_shared_server_refs`) mounts
   and mutes a placeholder's server as for any entry and never adds the grant for
   it. A grant the spec already holds stays, since nothing tells the user's own,
   or one another tool wrote, from one a rebuild added; deleting it from
   `allowedTools` is the user's edit, which the rebuild keeps. The dashboard's
   enable paths (one server, and Enable all, which reaches every entry of that
   file) follow the same rule. For a server the spec already holds they lift its
   mute and add `@server` to `tools` only; for one it does not hold, a placeholder
   is nothing to copy and they leave the spec as it is. A same-named
   `~/.kiro/crew/mcp.json` store entry that installs the server is granted as any
   installed server. A list the store sets (the dashboard's Apply) still wins in
   step 4. Every other key on the entry is the user's and survives by omission,
   `autoApprove` included.
   Reconciling retires the name, so a lower-priority scope cannot reconcile it
   again. `url` and `headers` are reconciled only with the rest of the launch, on
   an entry stamped `x-kirocrew-copied` (below): when the source or the copy is
   remote (`mcp_cleanup.mcp_entry_is_remote`), that copy takes the source's
   `command`, `args`, `env`, `url`, `headers`, `type` and OAuth client (`oauth`,
   `oauthScopes`) as a fresh copy would, and loses the ones the source no longer
   declares, with the rebuild's own withheld mute (`x-kirocrew-withheld`), which the
   pass then decides afresh (`mcp_cleanup.adopt_copied_launch`). An unstamped entry
   (one the user wrote into the spec) keeps its own launch: a `url` never displaces
   its `command`. Neither does a name whose launch the `~/.kiro/crew/mcp.json` store
   declares, nor any name in a pass that could not read the store, which may declare
   it: step 4 decides it.
   A stdio entry's `command`, `args` and `env` are reconciled as one unit: the
   three are written for one program. A source naming the program the entry
   already runs (the discovery module's `_commands_diverged`, which reads the
   entry's resolved `/…/bin/npx` as the source's bare `npx`) keeps the resolved
   command and hands over its `args` and `env`, so a variable added later reaches
   the server. A bare command whose source declares another `env.PATH` than the
   one the entry was resolved on, or no longer declares a string one
   (`_search_path_moved`, which reads the PATH as `_envs_agree` does), is
   resolved again, because that PATH chose the file. The compared PATH is the one
   the rebuild emits (`env.spec_env_path`): the declared entries followed by the
   gateway part (`env.gateway_spec_path`, this process's PATH plus the well-known
   directories, fixed for a running gateway's life). Install's search path
   (`env.mcp_search_path`) ends with that same gateway part, so a change to the
   gateway's PATH alone is followed at the next rebuild. A change to the
   contributed directories (`mcp.extra_path_dirs`) alone is not, since the
   emitted PATH does not carry them (a known limit). An entry on the PATH another
   scope's declaration of the server writes is not moved, because it came from
   that scope's fallback, unless the source's own search path finds another file
   for the name. A resolved-again entry's candidate straight after
   the merged winner, ahead of the other scopes' declarations, is the old command
   with the NEW `args`/`env`, so a PATH that lacks the program keeps the server
   running with the edit applied and logs the warning below once. A crew-store
   entry with no `command` (not an edition-supplied name) lays its `args` over that
   candidate; one with an `env` replaces the declared PATH, so the entry keeps its
   command and the candidate is dropped (`mcp_pin.overlay_store`), as on main. Once that
   fallback is written, a program installed into the new PATH later keeps the old
   command (a known limit), as does an edit away from a PATH a lower scope also
   declares. A server that never declared a string `env.PATH` in any scope is
   not affected. A source that switched programs has its command written too,
   and the unit it replaced becomes the LAST resolution candidate: a new command
   that does not resolve on this host keeps the old command with its own `args`/`env`
   and logs a warning, instead of dropping the server. Two kinds of entry are not
   switched: one carrying a provenance record (an agent-only declaration), and one
   whose command the `~/.kiro/crew/mcp.json` store declares, which step 4 writes as
   before. In a pass that could not read the store, no entry's launch is reconciled
   at all (url or command unit): the store may declare it, so it waits for a read. The unit is projected, not merged: a key the source dropped is removed.
   A name the edition supplies through `extra_mcp_servers()` keeps its whole
   command unit (`command`, `args` and `env`), because that invocation is the
   edition's (`_refresh_dynamic_fields()` refreshes its `command` and `args`, and
   puts back any `env` key the edition ships that the entry lacks, keeping the
   user's value for a key both set); only `timeout`, `disabled` and (from a
   declaring entry) `disabledTools` are reconciled onto it, here and in step 3.
   A declaring entry under that name that runs another program or a `url` is
   therefore never started; the rebuild records it (`ownEntryUnused`, below).
3. **Seam-contributed provider globals**, so they can only fill gaps the Kiro
   global did not: a name step 1 or step 2 already claimed in this pass has been
   retired, so it is left alone. Empty in this build.
4. **`~/.kiro/crew/mcp.json`** via `update()` on an existing entry, so
   Kiro Crew's `command`/`args`/`env` win while user-set fields such as
   `autoApprove` survive. An entry stamped `x-kirocrew-copied` takes a declaring store
   entry's whole launch first (`mcp_cleanup.adopt_copied_launch`, as in step 2),
   so a scope global's `url`, `type` or `headers` never stay beside the store's
   `command`, nor its `command` beside the store's `url`. A name no earlier step claimed in this pass (a server
   only the store declares) is reconciled first by the step 2 rule: `timeout`,
   `disabled` and (from a declaring entry) `disabledTools` follow the store, and
   one the store has since dropped is removed, so a tool switched back on in the
   MCP tab is on for the agent again. A store entry declaring a server under a
   name without a `/` that no app and no scope global declares (a stub that only
   turns tools off declares nothing) has its `command`, `args`, `env`, `url` and
   `headers` projected the same way: deleting the last argument or variable in the
   MCP tab's editor, or switching to another program, to a URL or back to a
   command, reaches the agent too. A name
   with a `/` whose launch was edited is mounted afresh instead (*A raw store
   key adopts its own rendering* below).
   Edition-supplied names are skipped, and so is every name in a pass where a
   scope global file was ignored or held other keys but no `mcpServers` object,
   since that file says nothing about what it declares (an absent file or a
   readable `{}` declares none). A failed lookup of the edition's provider
   globals (step 3) reads as none, so it does not stop the projection.
   A name a scope global claimed keeps that
   global's value for a key the store leaves out. On an edition-supplied name
   the store's `env` is merged over the `env` the edition ships instead of
   replacing it, so the store's keys win and the edition's other keys stay.
   A name the spec lacks is added stamped `x-kirocrew-copied` (below).
   The spec then carries exactly those two sets: a key the store set on an
   earlier build but leaves out of its `env` now is removed, and a key the
   edition ships stays; to turn one off, set it to another value in the store.
   A spec built from
   `build_agent_config` rather than by this rebuild (a Bot's worker, research and
   the team lead among them) gets the same merged `env` on the edition entry it
   is seeded with (`mcp_sources.seed_edition_servers`), emitted as here: `PATH`
   and home names expanded. A store key holding a `secret://` reference is left
   out of it (the shipped value, if any, stands): that reference resolves only
   where the gateway starts the server for a session, and some sessions of such
   a spec are handed no gateway stub.

Kiro global outranks any seam-contributed provider global because Kiro Crew is
kiro-cli-only. Managed servers are skipped by every merge loop: their
`command`/`args` are set by `_refresh_dynamic_fields()` and must not be
overwritten by a stale global entry.

**A server renamed or removed in the Kiro global leaves the spec.** The base keeps
every entry the previous rebuild wrote, so a copy would otherwise outlive the name
it was copied from. An entry Kiro Crew creates in the spec from
`~/.kiro/settings/mcp.json` -- step 2 adding an absent name, or the dashboard's
switch-on copying a server the spec lacks (`mcp_agent_sync`) -- or from the
`~/.kiro/crew/mcp.json` store (step 4 adding a name the spec lacks) is stamped
`x-kirocrew-copied` (`mcp_provenance.COPIED_KEY`), so a store server renamed or
removed by hand leaves too. Step 4 updating an entry the spec already holds keeps
its stamp as it is: one the user wrote stays theirs. `POST /api/mcp/remove` drops
the name from the spec even when no source file still holds it (an unstamped copy
an older build made, say), and answers `removed: true` for that too. After step 4, a stamped entry is
removed, with every ref to it (a dropped grant goes to SEL as
`mcp_auto_approve_revoked`), when no scope global and no `~/.kiro/crew/mcp.json`
entry launches a server (a `command`, a `url` or a registry pointer; a toggle stub
launches nothing) under its alias, or, for a slashed name, under a `-<n>` sibling
of the alias that name mints; managed and edition names are skipped. Nothing is
removed while one of those files is there but was not read as an object holding
an object `mcpServers` in that pass (unreadable, malformed, a dangling link, other
keys under a misspelt one), since it then states nothing about what it declares;
an absent file and a readable `{}` (the store Kiro Crew seeds) declare none
(`user_json.read_user_json_object`). A stamped entry under the alias of a slashed
store name is removed the same way once that store entry no longer launches what
the entry launches (*A raw store key adopts its own rendering* below). The stamp
only ever lets the
rebuild remove an entry or give it the launch a global now declares (step 2):
one the user wrote (a hand edit, `kiro-cli mcp add
--agent kirocrew`) carries none and stays, and so does a copy an older build made,
a slashed name's mount included (a raw key folding onto equal entries leaves the
one it keeps without the stamp when any of them lacks it). A copy from a seam-contributed provider global is not
stamped. The stamp is no launch field: the key dedup and KAS's pooled-server
comparison read entries without it, the dashboard's copy of an entry and an app
agent's grant leave it out, and the native control-plane check reads it as inert.
The worker file mirrors this spec, so it follows.

**A raw slash key's tool list reaches the alias it mounts as.** kiro-cli refuses a
`/` in a server key, so `npm:@playwright/mcp` mounts as `playwright-mcp`, and a
non-clean rebuild finds that rendered alias in its base beside the raw key the merge
adds again. After command resolution and before key normalization,
`mcp_sources.reconcile_raw_key_tool_overrides()` gives the alias the merged raw
entry's `disabledTools`, or removes the alias's list when the merged entry has none.
A list changed after the first rebuild, by the dashboard or by hand in any scope,
therefore updates the one mount instead of mounting the server again as
`playwright-mcp-2`. It applies only when no scope declares the alias itself and the
two entries match apart from `disabledTools`
(`mcp_aliases.raw_tools_project_onto_alias()`); any other pair keeps the normal
collision handling. The merged entry is the one read, so a Kiro global guard on the
raw key survives a store entry that omits the field. `list_servers()` folds the raw
and alias rows into one and applies the same predicate (`_alias_renders_raw`), so
the row's `disabled_tools` is the list this reconcile mounts.

**A raw store key adopts its own rendering.** Switching such a row off writes
`disabled: true` onto the raw store entry, which then differs from the previous
rendering under the alias. Before the store merge, `_adopt_stale_alias_rendering`
moves that rendering back under the raw key, so the server mounts once, switched
off, rather than running beside a muted `playwright-mcp-2`. It adopts only when the
store holds one raw key for the alias, the rendering launches the store entry's own
program, and no app and no scope global declares a server (a `command` or `url`)
under the alias. An edit to the store entry's launch (its command, an argument, an
environment variable, its URL, a header or its transport) leaves a rendering that
no longer launches the store entry's program, so it is not adopted. When that
rendering is Kiro Crew's own copy (stamped `x-kirocrew-copied`) and the only mount
in the alias family (no `playwright-mcp-<n>` sibling, and no other raw key in the
pass that renders as the alias), and no scope file holds the alias key itself, not
even a stub, and the two differ in more than `env.PATH`
(`mcp_aliases.stale_copy`), it is a copy no file
launches any more: the store loop removes it, and the copy cleanup after step 4
drops every ref to it, as for any removed copy. The store entry is then added
fresh and mounts once under the alias, as edited, exactly as after a remove and
add again: nothing written on the old mount (an `autoApprove`, an `oauth` block)
and no grant given to it reaches the edited launch, which gets the `tools` and
`allowedTools` refs a new server gets. This waits for a pass that read every scope
global, since a file that was not read may declare the alias itself, and it skips
an edition-supplied name. An entry without the stamp (a server the agent spec
alone declares under the alias, or a copy an older build made) is never removed,
and neither is a copy with a sibling in the family, whose owner is not
recoverable, or one a scope stub adjusts: the edited server mounts beside those
as `playwright-mcp-2`, until the server is removed and added again. A mount that
differs from the store entry only in `env.PATH` is left alone as well: the mount
holds the expanded `PATH`, whose gateway part moves with the host
(`env.gateway_spec_path`), so that difference alone does not show an edit.
The stub a tool toggle leaves there (`{"disabledTools": [...]}`,
or `{}` once the tool is back on) declares nothing, so it does not block adoption.
The `timeout` and `disabled` it reconciled onto the rendering stay, and a switch
written onto the stub mutes that one mount. The adopted entry is then reconciled as
a slash-free store key's previous rendering is: when no source claimed the alias in
the pass, `timeout` and `disabled` follow the store entry, and one it leaves out is
removed. That includes a `timeout` the agent spec wrote on the alias, since nothing
records which side wrote it. `disabledTools` is decided after that, and dropped only
when `mcp_aliases.raw_tools_project_onto_alias()`, the call the raw-key list
projection above makes, says the entry is the raw key's: no scope holds the alias,
and apart from the launch (already compared) and `disabled` (the shared-server
sync's) the two entries match except for that list. Then a store entry with no list
clears it, and an entry with its own `autoApprove` keeps its list. An app server whose raw key
renders as the same alias claims it, so the store never adopts an app's rendering. A `playwright-mcp-2` that is only a muted copy of the
same rendering, left by an older build, is folded into the one mount, and its
`tools` and `allowedTools` refs (bare and per-tool) move to `playwright-mcp` through
the helpers key normalization uses for a duplicate's refs
(`mcp_aliases.mcp_ref_owner()`, `mcp_aliases.rewrite_mcp_ref()`); the
disabled-server sync then revokes the grants a muted server may not keep.

**Resolution-aware fallback.** The same server can be defined in several sources
with different commands. If the merged winner's `command` does not resolve (a
bare command whose binary is not on the rebuild PATH), the rebuild retries the
same server's spec from the other sources in priority order (kirocrew, then
kiro-global, then provider-global, then the unit a switched source replaced in
step 2) before dropping it. When it falls back to a
different source it adopts that source's `command`, `args` and `env` **as a
unit**, so one source's command is never paired with another's arguments.
Resolution, the dashboard probe, and the `env.PATH` written into the agent
config all go through the same `env.spec_env_path()`, so a server cannot probe
healthy on the dashboard while being silently dropped from the agent config —
or launched from it with a PATH the probe never validated.

A spec's `env` is applied per key by the consumer that spawns the server, so a
declared `PATH` **replaces** the child's inherited one rather than extending it.
A spec that names one directory to add would therefore hand the server a PATH
holding only that directory. `spec_env_path()` expands a declared `env.PATH`
into the full effective PATH — the spec's own entries first, then the augmented
inherited PATH, deduped — before it is written out. A forwarded declared `PATH`
reaches a pooled backend the same way: `gatewayd` composes it through
`env.mcp_search_path`, so the spec's entries LEAD that backend's PATH rather
than being the whole of it. Consequence to know about:
the emitted value is a snapshot of the rebuild-time environment, so it encodes
this host's directories (mise data dir, installed Node version bins, the
running interpreter's bin) and is not portable to another machine.

**Which Node a bare `npx` reaches.** `env.augmented_path` lists every
per-version manager dir (nvm, mise, asdf, fnm), newest first, and does not
check that any of them loads. fnm's is looked for under `XDG_DATA_HOME` when that
is one absolute dir, then under `~/.local/share` and fnm's other defaults. mise's
data dir is `MISE_DATA_DIR` when that is set, else `$XDG_DATA_HOME/mise` when
`XDG_DATA_HOME` is one absolute dir (a relative value is ignored, as the XDG spec
requires), else its own default (`~/.local/share/mise`; on Windows the `mise` folder
under `%LOCALAPPDATA%`, then `~/.local/share/mise`). An explicit or XDG choice is the
only mise dir searched. On
Amazon Linux 2 the official Node 18+ builds need a newer glibc than the host
has, so nvm's newest `node` fails, and an `npx` server, whose
`#!/usr/bin/env node` resolves against the same PATH, never starts.
Two dirs name a Node chosen for the host instead
(`env_node_pins`). The operator's `KIROCREW_NODE_BIN_DIR` comes right after
this install's own `kirocrew` dir, ahead of every guess and of the inherited
PATH, even one that already lists it behind nvm's bin. The glibc-2.17 tree
`ensure-node.sh` unpacks into the data home comes just ahead of the
per-version dirs: it is an unsealed data-home dir, so it never outranks
`~/.local/bin` or the toolbox. Each counts only when it holds an executable
`node`, and a caller that pins another account's home gets neither.
Where a PATH is passed, a Node unpacked by hand into `~/.local/node` or
`~/.local/share/node` comes behind it, also only with an executable `node`: a coding
agent installed with it is found, and nothing in it replaces a program that is found
ahead of it. A gateway looks for the two at its start, which does not wait for it, and
at **Check again**, each in a thread beside the event loop. A launch on the loop only
reads the kept answer, as does any other caller while a look runs; before the first
answer they get neither.
`mcp_search_path`, `mcp_runtime_path` and the agent child's PATH all inherit
this order. `kirocrew service install` bakes the override into the unit
([cli](../system-specs/modules/cli.md)).

**No Windows `npx` from the Node resolver on WSL.** WSL appends the Windows PATH
as `/mnt/<drive>/...` folders, and drvfs marks every extensionless file
executable, so a Windows `npx` or `npm` wrapper resolves wherever no Linux copy
comes first. On a WSL host (`sandbox_probe.is_wsl`) `env.find_node_tool` drops
those folders (`env_wsl.without_windows_drives`) from the inherited PATH it
searches by default, so it returns a Linux `npx`, `npm` or `node`, or nothing.
An explicit `base_path` is searched as given, and every other PATH keeps them:
`node_augmented_path`, the agent child's PATH, the service unit's PATH and the
MCP server PATHs, so a bare-name MCP `npx` can still reach the Windows wrapper.
Only WSL's default `/mnt` automount root is matched. Pinned by
`test/test_env_wsl_windows_drives.py`.

### `includeMcpJson` is pinned false

```json
{
  "includeMcpJson": false,
  "mcpServers": {
    "kirocrew-core":     { "command": "…", "args": ["mcp-core"] },
    "kirocrew-cron":     { "command": "…", "args": ["mcp-cron"] },
    "kirocrew-computer": { "command": "…", "args": ["mcp-computer"] }
  }
}
```

The gateway already merges the Kiro global into the agent file, so the agent
file is the superset. With `includeMcpJson: true` kiro-cli would merge the
global a second time at session start, producing duplicate entries and letting a
stale path in the global shadow the fresh path the gateway just resolved.
Kiro Crew forces `false` on every agent it manages (the primary agent, every
generated agent spec, every recorded fork, and every app agent). Plain kiro-cli
agents outside Kiro Crew keep kiro-cli's own default.

The generated specs and the fork refresh get the pin from one shared step,
`auto_approve.write_governed_spec`, which every spec writer under
`agent_materialization` calls instead of writing the file itself. Besides the
pin it applies the governance ceiling to `allowedTools`, strips an ungoverned
`autoApprove` and sets the KAS `permissions` block. It derives that block for a
generated spec, seeds it on a fork only when the fork has none, and writes none
for a spec that mounts nothing. The research spec, which is built from the
operator's `agent.json` and has always carried its block, gets the derivation
plus that block's `deny` and `ask` rules, so a denial written there still holds;
its `allow` rules are dropped. The pin matters because an operator's
`agent.json` reaches every spec built from `build_agent_config`, and every
filter in the step reads `mcpServers` alone: a server arriving through the
global merge would pass all of them. `test/test_governed_spec_tail.py` fails if
any writer in the package calls the write primitive directly.

A crew's fork of a custom template gets the same pin on every refresh. A server
such a fork reached only through the global `mcp.json` is therefore not loaded
for it: list that server in the fork's own `mcpServers` instead. Setting
`includeMcpJson` back to `true` in the fork does not stick, because the next
refresh sets it to `false` again. Each time a refresh turns the merge off on a
fork whose `includeMcpJson` was `true` or unset, the gateway logs a warning that
names the fork and writes a `fork_mcp_json_merge_disabled` SEL record with the
same text. A fork already at `false` records nothing.

### Managed servers

`agent._MANAGED_MCP_SERVERS` holds the eleven servers the gateway owns end to
end: the always-on `kirocrew-cron`, `kirocrew-core`, `kirocrew-guide` and
`kirocrew-mate`, the gated `kirocrew-computer`, and the opt-in
`kirocrew-dashboard`, `kirocrew-work`, `kirocrew-crew-log`, `kirocrew-debug`,
`kirocrew-panel` and `kirocrew-secrets`. Every emitted or
explicitly granted entry is refreshed on every rebuild by
`_refresh_dynamic_fields()` (through `managed_mcp.refresh_managed_servers`), which
rewrites `command`/`args` from the live `kirocrew` binary, strips stale
remote-transport fields (`url`, `headers`) left by older builds, and keeps the
user's own env keys except Kiro Crew's reserved `KIROCREW_*` namespace, the
loader and interpreter channels, the keys that move the home directory
(`_HOME_DERIVING_ENV_KEYS`) and the keys that pick what the shim executes
(`_LAUNCHER_EXEC_ENV_KEYS`). It then pins `env.KIROCREW_HOME` to the gateway's
override data home when the gateway runs under one (with no override no pin is
written), plus the cache-only policy markers on a centrally governed host
(`_managed_mcp_env`). A reserved key whose value is exactly the pin about to be
written is the last rebuild's own value read back, so `sanitize_spec_env(pinned=)`
drops it without a WARNING; any other reserved key, a different home value
included, is dropped with one. The rewriter, the ACP element, the probe and a
script cron's MCP bridge pass the same `_managed_mcp_env()` pins.
User customizations are preserved, `autoApprove` included: a list in the user's own
MCP config survives the refresh, whoever wrote it, the owner or the agent,
which is what `mcp.honour_auto_approve` (on by default) decides. It is worth
knowing what it costs, because the cost is not obvious from the key's name:
those tools run without a prompt, so Kiro Crew never sees a permission request for
them and its own tool gate does not run. kiro-cli has no `autoApprove` field and
ignores the key. What grants the tools there is the agent's skill view, the copy of
the spec kiro-cli runs, rebuilt at every spawn: it carries each kept verb as an
`@server/tool` entry in its `allowedTools` (`kas_auto_approve.grant_in_skill_view`),
for every agent, a user's own custom agent included. No spec file is written, so
the grant goes as soon as the verb does. A session that runs the authored file
instead (`agent.native_skill_projection` off, or no view could be prepared) and
`kiro-cli` run outside Kiro Crew get no grant and ask for those tools. Turn the
setting off to drop every verb no server spec declares and put those tools back
through the gate. A verb a managed or edition spec declares is unaffected either
way, and a governance ceiling strips the key whatever the setting says.

An app's list and Kiro Crew's own are never honoured.
An app's `<app>:<server>` entry is granted
by its manifest rather than chosen by the owner; an agent config materialized for an
app declines the opt-in for its whole map, since an app's keys arrive from the
manifest, the shipped spec and the per-agent policy and need not be namespaced; and
an entry carrying the `x-kirocrew` provenance marker is Kiro Crew's own. All three
stay on the strict floor, as does a value that is not a `list[str]`, which kiro-cli's
strict parsing would reject with no rebuild able to repair the file. On that app map
a verb a server spec DECLARES still survives.

Ownership is judged by the entry's shape -- its name and provenance marker -- never by
who wrote the file, so a plainly-named entry an agent appended reads as the owner's.

On KAS the key has no slot either, and the projection drops it from the server
entry. The verbs `strip_ungoverned_auto_approve` keeps travel instead as
`@server/tool` entries in the `allowedTools` input the `permissions` block is derived
from (`acp/kas_auto_approve.py`), so they meet the same per-entry ceiling and
PreToolUse-hook withholding as any other grant. The skill view asks the same two
filters, so both runtimes grant the same tools. A verb that is not one literal tool
name prompts on both.
`~/.kiro/settings/mcp.json` is therefore on the write-protected tier of the file-tool
floor: an agent's file-edit tools cannot write it. The shell route is not fenced by
that floor; [governance.md](../system-specs/modules/governance.md#self-protection-the-keystone)
owns that residual.

For KAS native managed servers, session projection supplies the actual gateway
listener port and the allocation-time caller session key. These values come
from the gateway rather than the editable agent environment. Native tools keep
their own session identity and reach the serving instance on a non-default port;
third-party servers receive neither value.

An entry may also carry a **`spec_gate`** — a predicate consulted at spec
EMISSION time. `kirocrew-computer` is the one row that has one, and the
distinction it draws is the difference between a capability that advertises no
tools and one that costs nothing: emitting the entry is what makes kiro-cli spawn
the backend, so an in-process enable check can only ever refuse work in a process
that is already resident (~109 MB, per chat process, including every `spawn_run`
subagent). While the gate is closed the server appears in neither `mcpServers`
nor `tools`, so nothing is spawned at all. Both loops that write specs honour it,
and asymmetrically on purpose:

- `build_agent_config()` withholds the entry **and pops one arriving from the
  user override file** — a platform gate exists because there is no driver on
  this OS, and an override must not smuggle a server past it;
- `_refresh_dynamic_fields()` **retracts** an entry a previous pass wrote while
  the gate was open, because a skip-only refresh would mean turning a feature off
  never reclaims the process turning it on started;

A spec neither loop wrote (a legacy agent file, or one edited by hand) can still
declare the entry. On KAS the session projection
(`kas_agents._project_mcp_servers`) withholds it while the gate is closed, read
with the writers' own fail-closed snapshot (`_gated_off_servers`, so a gate that
raises counts as closed). Declared, the engine would launch a backend that
advertises no tools, and the managed-server readiness barrier
(`session_handle_mcp.wait_mcp_ready`) would wait out its whole budget on it, so
every session on that agent would fail to start. The `@server` ref stays, as
below.

`kirocrew doctor` is a third, read-only consumer: its MCP sections resolve the
same registry gate (`cli_doctor._spec_gate_closed`) so a gated-off server's
absence reads as informational rather than as a missing entry, so doctor never
demands what emission deliberately omits.

A gated entry also names, in `spec_gate_setting`, the settings-registry id of the
Settings row that opens its gate (`computer-use.enable-computer-use`), the id
`find_setting` returns. When the gate withholds the server from a Bot's worker,
`find_capabilities` and `request_capabilities` link that row
(`mate_capability_catalog.fix_link`).

**The `@server` refs in `tools` / `allowedTools` are left exactly as they are.**
Withholding the entry is the whole control: a `@server` ref resolves against the
agent's own `mcpServers` plus the global `mcp.json`, so with no entry in either
there is nothing to launch — the ref names nothing and mounts nothing.

| | |
|---|---|
| **Preserved** | the user's `tools` and `allowedTools` refs, verbatim — including a mount hand-narrowed to a single `@server/tool` |
| **NOT preserved** | the entry's `autoApprove` and user `env` keys. An off/on cycle resets these; the operator re-applies them |

Stripping the refs as well is the tidier-looking design and it is where a whole
class of defects came from. The removed set is not reconstructible from the server
name — a user can narrow `tools` to ONE `@server/tool` ref while the re-enable path
re-adds the BARE ref — so anything that prunes must also stash and restore, and
every way that stash can fail silently **widens** the mount: an unwritable stash, a
stash cleared before the spec write landed, a rebuild path that skipped the
restore. Leaving the refs alone has none of those states, and the only place a stash
could live is a sidecar the agent itself can write.

That last point is why the entry's own fields are still dropped rather than stashed:
a restored `autoApprove` would be an **agent-authored** value that a later rebuild
installs into the spec, and a kept verb runs *without a prompt* (the skill view
grants it in `allowedTools`): no permission request is emitted, so `hooks.on_tool_call` (deny floor,
sensitive-path check, governance ceiling) and the SEL audit are never reached. For
tools that can click and type into an already-authenticated application that is a
self-granted gate bypass. Losing an approval is the safe direction; restoring one
from a file the agent can write is not.

Withholding is recorded to SEL as `mcp_server_withheld`, derived from the gate plus
the shipped template rather than from a config delta — nothing in the spec changes
shape when a gate closes, so there is no delta to observe, and the audit trail would
otherwise have no record that a shipped server was deliberately not emitted.

The gate decision is snapshotted **once per rebuild** and threaded through both emit
loops, so a keystone flip landing mid-rebuild cannot produce a spec that emits one
server's entry under the old decision and another's under the new one.

Under an enterprise MCP registry, `_refresh_dynamic_fields()` also maintains a
`"type": "registry"` marker on these managed entries — added when
`agent.mcp_registry_mode` or the security policy's `mcp_registry_mode` declares
registry mode, and REMOVED when neither does. The marker is
maintained rather than preserved because it tracks the account the gateway is
signed in to, not a user preference, and because the client's filter is
symmetric: outside registry mode a marked entry is the one that gets dropped.
The control plane (`kirocrew-core`, `kirocrew-cron`) is left unmarked, and gets
its per-session identity element on kiro-cli, when
`kiro_cli.registry_governance_known_unreachable()` says no admin registry can
govern the sign-in (no Identity Center rows, no API key in the environment or
the data home's `.env`, and `kiro-cli whoami`
names a personal account); any doubt keeps the marker.
`command`/`args` stay either way, since the registry path is not the only
consumer of this spec (doctor's handshake probe and the CC sidecar sync both
launch from it — though doctor skips the probe for a server whose spec gate is
closed, since no emitted spec defines it). See
[../guides/enterprise-mcp-governance.md](../guides/enterprise-mcp-governance.md).

A user entry that is a **bare registry pointer** — `"type": "registry"` with no
`command` and no `url` in any source, the shape Kiro IDE and kiro-cli write when
a server is installed from the catalog — is carried into the emitted spec
verbatim by `resolve_mcp_servers` instead of taking the generic "no command" drop.
The spec pins `includeMcpJson: false`, so that copy is the only route by
which kiro-cli sees the pointer, and kiro-cli is the only party that can resolve
it. Its `@ref` then goes through `sync_shared_server_refs` and the auto-approve
gate like any other shared server. The readiness probe's structural check
(`kiro_prerequisite._unlaunchable_mcp_servers`) accepts the same pointer as
launchable, since kiro-cli supplies its transport; without that exemption every
governed host would land behind the "agent specs rejected" gate. Nothing else changes: a marked entry with an
unresolvable local `command` is still dropped, and the Claude session array, the
KAS projection and the pooled broker stubs still withhold marked entries. In
discovery, `_server_from_spec` flags the same shape as `registry_pointer`;
`list_servers` and `probe_server` report it as status `registry` — never
spawned, never cached, no quarantine verdict — and the dashboard renders it as
"Not checked", with the organization named as the one that runs it (Claude chats
do not load registry servers).

`kirocrew-computer` carries **no `autoApprove` key and none may ever be added.**
A kept verb runs without a prompt (the skill view grants it in `allowedTools`), so
no permission request is emitted and `hooks.on_tool_call` (the PreToolUse deny floor, sensitive-path
check and governance ceiling) is never reached for it. For a tool that can click
and type into an already-authenticated application, that would be a complete
gate bypass. Its stdio shim answers an empty `tools/list` while the keystone
enable is off — retained as defence in depth for a mid-session disable, on top of
the `spec_gate` above that keeps the process from existing in the first place.

### The final ref reconcile

`tools` and `allowedTools` hold `@server` and `@server/tool` refs, and kiro-cli
mounts only what `mcpServers` declares, so a ref naming a name absent from the
final map mounts nothing. Several passes narrow that map without touching either
list: the resolution pass replaces `mcpServers` wholesale and drops unresolvable
servers by OMISSION, and the locked app re-merge deletes entries whose app is not
confirmed enabled. That re-merge judges a colon-keyed name as an app's only when an
installed app's manifest mints it: a global or Kiro Crew `mcp.json` server keyed
`npm:foo` that no manifest claims is the user's, kept and refreshed from its source. Because the merge base is the previous rendered config, a ref
outlives the server it named — across a rename, an uninstall or a disable.

One `prune_dangling_tool_refs()` pass over the FINAL map therefore runs at the
single funnel every write path goes through, after the passes that mutate
`allowedTools` and before the auto-approve filter below. Reconciling the final
map rather than each narrowing pass is what keeps a pass added later safe by
default.

**The two lists take separate exemption sets, because they fail in opposite
directions.** `declared` names servers whose absence this rebuild EXPECTS a later
pass to reverse and governs `tools`; `declared_grants` governs `allowedTools`.
Keeping a mount ref too long costs one mount attempt against a name that holds
nothing, while dropping one can unmount a server for good, since an existing
config deliberately never re-adds a template ref. Keeping a GRANT too long hands
the next server on that name an auto-approval nobody granted, on the one list
that never reaches the PreToolUse gate, while dropping one costs an approval a
human can give again. So a name this rebuild is UNSURE about is exempted as a
mount and not as a grant: the mount survives the doubt and the grant does not. A
caller with no such doubt passes one set and both lists read it.

Three classes populate the mount set: a server whose `command` did not resolve on
this pass, a gated-off shipped server whose entry is withheld while its ref is
retained by design, and a name some readable source still declares. A `@` name in
`RESERVED_TOOL_NAMESPACES` addresses a kiro namespace rather than a server —
`@builtin` carries the whole built-in tool surface plus the `tool_search` loader
— so it is never in the map and is never a leftover.

An unresolved disabled source deliberately denies grants across its complete alias
family: the canonical alias and every numeric-suffixed sibling whose final dash
segment contains only digits. It removes those refs from `allowedTools` and blocks
the rebuild from adding them again, while leaving `tools` and `mcpServers` intact.
The collision allocator can hand any family alias to a distinct live server, so a
stale grant on that name must not auto-approve the replacement. Prefix-sharing
aliases outside the numeric-suffix family keep their grants.

**App-contributed names are read twice, before and after the rebuild's work.** A
`{app}:{server}` key is minted by an app manifest, so a disabled app's grant must
not outlive it; but an ownership read that FAILED cannot be told from one that
found no owner, and only the second is safe to treat as unowned. An app's
enablement is read as a tri-state so that a metadata read fault is not recorded
as a deliberate disable. Ownership only ever decides the GRANT: the reconcile
never unmounts on an ownership answer, because `mcp_server_alias()` is
many-to-one and a collision is resolved by suffixing, so which claimant a
`base-2` sibling came from is a guess that is unrecoverable by the next rebuild
— dropping its `tools` ref on that guess deletes a server nothing re-adds, while
keeping a ref costs one mount attempt against an empty name. The grant requires
positive evidence a guess cannot supply: a name an app claims EXACTLY keeps its
grant only while its own claimant is readably switched on, and family membership
never lends a sibling an enabled owner's answer. A name a readable source still
declares outranks a switched-off app's claim on it, since the rebuild's own ref
sync would otherwise re-add the pruned per-tool grant as a WHOLE-server one.

**Both outcomes are recorded where an operator can see them.** Revoking a grant
emits `mcp_auto_approve_revoked` to SEL, the same feed as the withhold above,
because it is a permission decision and no config delta records it. Dropping a
mount ref is logged at WARNING, which the shipped `agent.log_level` default
shows: the ref named nothing, so the tool was already unreachable, but a
misclassified absence is unrecoverable and an operator debugging a tool that
stopped being offered should not have to raise the log level first.

### The final auto-approve pass

`allowedTools` is kiro-cli's blanket auto-approve list, and it is the one path
that never reaches the PreToolUse gate. Builtin grants (`fs_read`,
`execute_bash`, …) arrive straight from the shipped agent template, so no
per-writer path re-touches them. The last thing `rebuild_agent_config` does
before writing is filter the whole assembled `allowedTools` list through one
predicate: a ref the governance ceiling has an opinion about loses its blanket
grant and its calls go through the gate, where the per-argument rule actually
applies; a ref the ceiling is silent about is kept. `mcpServers[*].autoApprove`
gets the same treatment on the final map, with one difference: an owner-written
verb is KEPT, because `mcp.honour_auto_approve` is on by default, and only a real
`false` there drops every verb no server spec declares. A kept verb is not added to
the file's `allowedTools`: the skill view grants it at each spawn, so a verb the
owner or the setting later drops leaves no grant behind. `tools` is deliberately left intact,
because mounting a tool is not auto-approving it. Both outcomes are recorded in
SEL, `mcp_auto_approve_withheld` when a grant is taken away and
`mcp_auto_approve_honoured` when an owner-written one is kept, so an operator can
see both why a template tool prompts and which calls are skipping the gate.

### Servers the operator asked to confirm

A user-added server is granted in `allowedTools` as soon as it is mounted, so
steering prose such as "confirm before making changes" is the only thing between
the model and its write tools. `hooks.confirm_tools` in `config.json` is the
structural opt-in: a list of tool patterns in the `auto_approve_tools` spelling
(`@server`, `@server/tool*`, `Running: @server/*`, or `*` for every MCP server
the agent's spec grants, Crew's own `@kirocrew-*` servers included; a builtin
app agent's calls to its own app-scoped server are approved by the gate's
`app-own-server` tier, which runs before this list is read, so `*` does not
reach them). The static side withholds a server's grant whenever a pattern could match any of the gate's identity spellings for a call on it (`@server`, `@server/tool`, `Running: @server/tool`, case-insensitive, wildcards spanning `/`), judged from the pattern's literal prefix, so it errs toward a prompt and never keeps a grant the gate would refuse. A pattern that names a call only by its title acts at the gate alone.
`may_skip_gate_now`, the chokepoint every static grant writer calls (the rebuild's
shared-server sync and final pass, the dashboard enable paths, app-agent
materialization and doctor's repair), answers "no" for any `@server` or
`@server/tool` ref on a server a pattern names. The server stays in `tools`, gets
no `allowedTools` grant and no `autoApprove` from any writer, and each of its
calls raises a permission request that reaches the PreToolUse gate. The writers
record that as their usual `mcp_auto_approve_withheld` event. At the gate a
`confirm_tools` match outranks an `auto_approve_tools` grant, and the read-only
classifier does not settle a confirm-listed MCP call: not from its ACP kind or
title, which are agent-influenced, and not from the bash classifier when kiro-cli
labels an MCP-served frame as shell, since that tool runs outside the agent
sandbox. Deny tiers are unchanged, and a session in Trust or YOLO mode
still approves what the user told it to.

The gate side follows the live `hooks` section. The spec side is decided when a
writer runs, so a saved change to `hooks.confirm_tools` (or to
`mcp.honour_auto_approve`) rebuilds the specs at once
(`dashboard/server_runtime/config_watch.py::_apply_tool_grants`, retried by the
watcher when the rebuild did not write). Then it asks the gate the MCP writers ask
(`mcp_hot_reload.sessions_apply_mcp_live`): when every open and pre-warmed chat
applies an MCP change at its next turn, each is marked and keeps its conversation;
otherwise every chat is reset (`reset_sessions`, off the applier, a busy one when
its turn ends). Either way a withdrawn grant is gone from every chat at its next
message with no restart. With the key unset, both the spec and the gate behave as
before.

When the load could not read the settings (a read that raises, a load that
stood in defaults for an unparseable `config.json` or `config.local.json`, a
`hooks` section that is not an object), its values cannot show the list is empty
or set, so the files on disk decide. If a config file does not read as written
now (it cannot be read, does not parse as an object, or holds a non-object
`hooks`) and some config file names the `confirm_tools` key, or a file cannot
be read at all, the list is unknown. The static writers then withhold every MCP
grant, Crew's own included, and the boot and reload `HooksConfig` carries
`confirm_tools_unknown`, so the gate withholds every `auto_approve_tools` grant
too, whatever list the load kept: a torn overlay can drop its `confirm_tools`
while the base file's grants and list survive the load. A `confirm_tools` that
is present but not a list is unknown as well; validation keeps it
(`_FAIL_CLOSED_PATHS`) rather than repairing it to absent. If no file names the key, the operator never asked for a
prompt, and everything behaves exactly as with the key unset (a trailing comma
in a `config.json` without the key changes nothing). The loader keeps a
degradation flagged for the life of the process; once every file reads as
written again the flag is stale and the loaded values are used, so the next
rebuild or dashboard enable writes the grants back, and the next config reload
that loads and reads both files clears the gate's `confirm_tools_unknown` (one
that carries a `.env` change and leaves `hooks` unchanged does not).

A grant ref is a pattern too. A ref with a wildcard in its server segment, such
as `*`, `@*` or `@ser*`, covers servers the writer cannot list. While any
`confirm_tools` pattern is set (or the list is unknown), every writer
withholds that ref, so the agent gets no namespace-wide `allowedTools` entry.
Refs that cannot begin with `@`, such as `fs_*`, cover no MCP call and are left
to the builtin floor.

### Two writers, one lock

`~/.kiro/agents/kirocrew.json` has two independent writers: this whole-file
regenerator and the app-MCP registration path
(`apps.bridges._register_mcp_servers`), which does a read-modify-write of the
same file under `bridges._mcp_lock`. A register landing between the rebuild's
app-server snapshot and its write would be silently erased by the full-file
regeneration, so the rebuild takes that same lock across a final re-read and
merge of the app-namespaced servers. An app server is dropped only when its app
is confirmed no longer enabled; absence from the on-disk map is not by itself
proof (a clean rebuild starts from an empty map, and dropping on that basis made
an enabled app's tools vanish).

The writers that share `agents_spec_lock` — the agent-detail PATCH, fork and
publish, the background fork refresh — are serialized from the other end, because
the rebuild reads its merge base long before it takes that lock. Under the lock,
just before the write, it reads the file again: identical bytes change nothing,
and otherwise every top-level key the rebuild left as its base had it takes the
file's current value (`_carry_concurrent_spec_edits`), so a save committed mid
rebuild is kept instead of reverted. A key the rebuild derived itself stays as
derived, the `includeMcpJson: false` pin included, a carried `allowedTools`
runs through the final auto-approve pass again, and a carried `toolsSettings`
loses the retired `deniedCommands`/`autoAllowReadonly` again, so carrying can
never widen a grant.

### Servers a connected computer exposes (`connected-computer-<name>`)

A chat bound to a connected computer (feature preview; providers.md § Connected computers
behaviors) can also use local MCP servers the user ticked in that computer's native
consent. None of the merge above runs for them, and the gateway never starts them. The
computer half (the connector that owns this consent and the filter below) is not in this
repository (providers.md § Scope of this repository); the first two items state what the
gateway expects of it, and the gateway itself only checks each exposed name
(`connected_computers/protocol.valid_mcp_name`, at most `MAX_EXPOSED_MCP` = 16 per grant):

- **What can be exposed**: a stdio server configured on
  that computer, snapshotted (command, arguments, environment) at consent, so a later edit
  of the local config cannot widen it. Refused, with the reason the consent shows: a remote
  (HTTP) server, a server whose env reads a `secret://` value, Kiro Crew's own servers, a
  disabled server, and a server whose `disabledTools` is unreadable or longer than 512.
  Nothing ticked means nothing exposed; a plain stdio server the user ticks IS exposed, so
  the feature is never met by refusing them all.
- **Tools turned off locally** (`connected_computers/mcp_filter.py`): a server with
  `disabledTools` is exposed with that list snapshotted, and the connector on the computer
  keeps those tools off whatever the gateway sends. Each entry is read as kiro-cli reads
  it (`mcp_filter.tool_is_turned_off`, the one copy of the rule, which `cron_script_mcp._tool_is_switched_off` also calls):
  exactly, and an entry with `*` or `?` also as an `fnmatchcase` glob, so `delete_*` keeps
  `delete_repo` off; a glob holding `{`, `}` or `\` covers every tool. It forwards each request line
  re-encoded (so a duplicate `name` key cannot smuggle a turned-off tool), answers a
  `tools/call` for a turned-off tool with a tool error instead of forwarding it, drops a
  line that is not JSON or is over 8 MiB, and trims the reply to each `tools/list` it
  forwarded (at most 64 awaited at once; one past is refused). A server with no tool turned
  off is relayed byte for byte.
- **How it is mounted**: one loopback relay and bridge per exposed server
  (`ConnectedComputerLaunch.local_mcp_servers`), named `connected-computer-<name>`
  (`session_environment.CONNECTED_MCP_SERVER_PREFIX`) and appended to the session's
  `mcpServers` after `workspace` (`acp/runtime_remote_workspace._remote_session_servers`,
  which also drops any same-named entry the gateway had). The computer starts it, confined to
  the shared folder like the workspace tools, only when the bridge dials.
- **Who may call it**: the agent's own grants decide, as for any server. An agent granted
  every server (`"*"`) gets it, an agent that names `@connected-computer-<name>` keeps it, and an agent
  that grants neither does not gain it.
- **Approval**: `platform.governance.may_skip_gate` never keeps a `@connected-computer-*` grant, so
  every call reaches the PreToolUse gate (governance.md). In the chat's trust mode it runs
  without asking, like every other tool in that mode.
- **Compatibility**: while the preview is on, a server a person configured with a name
  starting `connected-computer-` is also never auto-approved, on any session (a
  `computer-use` server is not caught). With it off that
  server keeps the answer it had before the preview (`governance._connected_computers_may_run`).

## Discovery and probing

Source: `mcp_discovery.py`, a mirror facade (`kiro_crew._facade_mirror`) over sibling
owner modules, so every name they define still reads and patches as
`mcp_discovery.<name>`. The facade keeps the discovery passes: `probe_all`, with the
quarantine exclusion, and the discover-and-sync step (`sync_discovered_servers`,
`register_servers_for_cc`). New work goes to the owner of its responsibility:

| Owner | Owns |
|---|---|
| `mcp_discovery_server_info.py` | `McpServerInfo`, the scope names and config-source tables, and `redact_mcp_headers` / `redact_mcp_error` (the configured header values are masked first, then the generic credential scanners) |
| `mcp_discovery_probe_state.py` | the protocol revision every client handshake offers and steps down to, `tools/list` paging, the probe timeouts and error cap, the once-only warning ledgers, and the probe-result cache |
| `mcp_discovery_managed.py` | the managed servers' subcommand and tool-module tables, `managed_server_is_session_bound`, the in-process tool read, and stale-command repair |
| `mcp_discovery_config.py` | loading the agent config and the `mcp.json` sources per scope, and `list_servers` |
| `mcp_discovery_remote.py` | `_probe_remote`: the SSRF vet and pinned connection, the HTTP handshake, header expansion, and the authorization checks |
| `mcp_discovery_probe.py` | `probe_server`: refusing a disabled server, and the stdio handshake of a local server spawned in the sandbox on a private loop, with its temp refusals; on a centrally governed host it runs Kiro Crew's own managed server through a trusted absolute `env` that sets the scrub-listed cache-only policy markers as assignments (`_with_post_scrub_markers`), so a `sandbox.min_level` floor that raises the probe to the cc or strict tier, whose launcher scrubs them, still starts the child in the central policy tier |

`list_servers()` reads `~/.kiro/agents/kirocrew.json`, then each scope file with
provenance, re-resolves stale managed commands, and overlays cached probe
results. Every returned `McpServerInfo` carries a `presence` dict so the
dashboard can render per-scope badges. The `kirocrew` badge is the **effective**
state after the merge minus every entry in `~/.kiro/crew/mcp.json` whose
`disabled` is present and anything but a literal `false`
(`mcp_cleanup.mcp_entry_is_muted`, which fails closed); the other badges are raw
membership in that scope's file.

An app reads this inventory only through `ctx.mcp_inventory` (seam level 25,
`apps/mcp_inventory_sdk.py`), declared as `permissions.mcpInventory` and shown at
install: its read answers each row's name and the tool names the probe cache holds,
built field by field so no command, argument, environment value, URL or header
reaches the app, and its probe runs `probe_server` only for a server no scope
switches off, with every scope file read strictly (one that cannot be read refuses
the probe), under `same_process_lock`. Every call leaves one Security Event Log row
under the app (app-kit-platform §49).

Probes run from `POST /api/mcp/probe`. A server is probed as HTTP when
`mcp_cleanup.mcp_transport_is_remote` reads it as remote (a `url` with a `type`
of `http` or `sse`, or a `url` with a blank or absent `command`), the same rule
the sharing rows, the gateway rewriter and the KAS projection use; otherwise it
is stdio. Both probes run on the row `list_servers` built from the probe cache,
so each clears `error` when it starts and only a failing path writes one: a
probe that succeeds answers, and caches, `ok` with no error, even after a failed
one (`test/test_mcp_probe_stale_error.py`).

- **stdio** servers are spawned and driven through an MCP `initialize` handshake
  followed by `tools/list`. One of Kiro Crew's own servers that lists its tools
  before it loads its handlers (`mcp_entry.lists_before_handlers`) is then sent
  one `ping`: its tool list does not show that it can run a tool, and its
  dispatch loop, which runs once the handlers have loaded, answers. A server
  whose list its gateway relayed would answer that `ping` before it boots
  (below, "The entry answers, then loads"), so the probe drops the session
  token from the server's environment and the server never relays. Any answer
  passes; a stream that ends first is the error `the server listed its tools and
  then stopped before it could run one`, with the END of the child's stderr,
  which is where a handler import error shows. A failed probe of any stdio
  server reads that stderr from its first byte until it ends or goes quiet (at
  most 8 reads of 4 KiB), redacts ALL of it, and only then shows its last
  whole lines, at most 500 characters: a server prints its start-up warnings
  first and the reason it stopped last, and the redactors know a private key by
  its first line, so the text is never cut at its start before they run
  (`_stderr_text`, `_last_lines`; `test/test_mcp_probe_past_listing.py`). A
  program that refuses its arguments or setup prints the reason first and its
  usage text after it, so when the cut leaves out the first line that opens with
  `error`, `fatal` or `panic`, that line leads what is shown (`_end_and_cause`). No
  other server is sent the request. A server whose output ends, or whose input
  closes, before it answers gets a second to exit (`_stopped_or`); once it has,
  the error reads `the server stopped before it answered (exit code N)`, after
  `tools/list: ` when `initialize` had answered, ahead of the stdout and stderr
  tails, so a crash reads apart from a hang (`timeout`). One still running then
  keeps `no response`. A command found nowhere is the error
  `command not found: <command> — not in any of the N directories searched (see
  the gateway log for the list)`. For a bare `node`, `npm` or `npx` (a `.cmd` or
  `.exe` suffix included) it goes on to say that the program is part of Node.js
  and to install Node.js `MIN_NODE_VERSION` or later, then restart the gateway:
  the Node version directories on the search path are listed once per process
  (`_unresolved_error`; `test/test_unresolved_command_message.py`).
  When a failed probe's whole redacted stderr holds npm's own `code E401`,
  `E403`, `ENEEDAUTH` or `EAUTHUNKNOWN` line, the error starts with a line saying, in
  plain words, that npm could not download the server because the package
  registry refused its sign-in or access, and what to do
  (`mcp_npm_sign_in.npm_sign_in_hint`): npm prints that code first and
  public-registry advice last, so the shown end alone names neither. The
  registry is named by host: the one npm's stderr prints, or, since npm leaves
  the address out of a refusal with a sign-in challenge, the one npm says its
  settings give the package. That answer comes from `npm config get
  @<scope>:registry registry` (the scope's own registry first, for a scoped
  package), run after the probe's teardown in the sandbox, with the probe's
  secret masks and the server's own environment, bounded to 5 seconds
  (`_NPM_CONFIG_WAIT_SECS`).
  The registry is left unnamed when neither gives a host; npm itself refuses to
  print a registry address that carries a password. Kiro Crew never opens the
  settings holding the registry (`~/.npmrc`), and never a file whose path a
  child printed (`test/test_mcp_probe_npm_sign_in.py`).
  A probe ends its server's whole process group in its own `finally`. The gateway's
  exit and its in-place restart can come first, while a server has yet to answer, so
  `_stop_running_checks` is registered with `pre_exec_stops` for both and ends every
  server a probe still waits on, and one a queued probe starts after that.
- **HTTP** servers get the same two JSON-RPC calls over POST. The configured url
  is first SSRF-vetted off the event loop through `link_unfurl.vet_unfurl_url`
  (the vet the link preview, calendar, WeCom and OAuth-discovery fetches share)
  and the connection is pinned to the vetted address, so a server url resolving to
  a link-local address or the cloud metadata endpoint (`fd00:ec2::254` included)
  is refused before any POST — a configured entry cannot make the gateway reach
  the metadata service the agent's own shell is fenced from and reflect the reply
  onto the row. Two opt-ins fit the vet to a configured endpoint: `allow_any_port`
  (a server on `:8443` / `:8000` / `:3000` probes) and `allow_private` (a loopback
  or LAN server, such as an app backend on `127.0.0.1`, probes, as kiro-cli itself
  connects to it). Redirects are not followed, so a server cannot hand the
  handshake to an address the vet never checked; a redirect reports as its status
  and the target it names (scheme, host, port and path only), so a server whose
  url needs a trailing slash says which url to configure. A server that refuses that
  POST with `400`, `404` or `405` is asked once more over the older HTTP+SSE
  transport (`mcp_discovery_sse.py`), because kiro-cli falls back to it too and
  such a server works in a chat: a GET opens the stream on the same pinned
  connection, its first event names the address the messages go to, and that
  address must have the configured url's own origin, so the entry's headers never
  leave it. No stream, or one that names no address in 5 seconds, keeps the
  POST's status; a `401` or `403` at the stream reads as a sign-in needed. Pinned
  by `test/test_mcp_discovery_probe_sse.py`. On either transport an answer over 8 MB
  (`MAX_STREAM_CHARS`) fails the probe before it is read whole, because the probe
  runs in the gateway's own process. The probe asks for no compression and counts what
  a server compresses anyway as it grows. Only the probe has this limit: the event
  client (`channel_host/mcp_http.py`) shares the parser and not the limit.
  The remote probe
  offers `MCP_CLIENT_PROTOCOL_VERSION` (`2025-06-18`) in `initialize`. A `-32602`
  refusal of that offer whose `data.supported` lists an older revision makes it
  retry once with the newest such revision. Every request after `initialize`
  carries `MCP-Protocol-Version` set to the revision the server answered with.
  The connection L1 smoke test (`connections/l1_smoke.py`) imports the same
  helpers, so both paths negotiate the same way. The stdio probe and the
  gateway's stdio backend handshake (`send_initialize`) offer the same revision
  and take the same one step down.
- **Behind an HTTP proxy** `mcp_remote_route.route_remote_url` picks the way to each
  remote server. It takes the proxy from `http_proxy.resolve_proxy` (the environment,
  else the Windows or macOS settings; never `~/.netrc`). With no proxy, a SOCKS proxy
  only, or a host on the bypass list (`NO_PROXY`), the connection is direct and pinned
  as above, and so is every plain `http` url. For `https` with a proxy the same vet runs
  first, so the same ports, literal addresses and names are refused. Then a name with any address that is not public
  stays direct and pinned, so a server on this computer or in the private network
  never goes through the proxy. A name with public addresses only goes through it, and
  the proxy is asked for one of those checked addresses (IPv4 first, the next one only
  after a 5xx), never for the name. So
  does a name this computer cannot look up within 1.5 seconds, unless it can only be a
  local one (one label, `.localhost`, `.local`, `.internal`), which is refused.
  Only that last kind reaches the proxy as a name, for the proxy to look up. The request
  runs inside a `CONNECT` tunnel with the url's own host as the server name (SNI), the
  certificate's name and the `Host` header. The certificate is checked end to end, so a
  host that cannot prove the name gets a TLS greeting and never the request.
  Known limit: a proxy that allows by name only can refuse the address, on a computer
  whose own DNS answers; the refusal is shown and the name is not tried after it. A host
  whose lookup failed is not looked up again within one sign-in
  (`failed_lookups_once`), so the waits fit in the sign-in's own time limit. Plain `http` has no such check, which is why it stays direct. The error texts name the
  proxy's host and port and never its user name or password. The probe, its older
  HTTP+SSE transport, the OAuth metadata fetch (`mcp_oauth_discovery.py`), the sign-in
  that Crew does itself (`connections/crew_oauth_dcr.py`) and the opencode sign-in probe
  use this route.
  **In a chat** the Kiro agent engine follows the same rule
  (`acp/kas_engine_proxy.py`): Node's `fetch` uses no proxy by itself, so with a proxy
  configured the engine starts with a `--require` preload that routes each request of
  its `fetch`, and each redirect, by these rules. The settings go to the engine in one variable
  that the preload deletes before the engine runs, so the agent's tools get the same
  environment as without it. `NODE_USE_ENV_PROXY` is not set, because every tool would
  inherit it and a local server would go to the proxy. The engine's service client reads
  the proxy variables itself and takes `host:port` for an `https` proxy, so `HTTP_PROXY`,
  `HTTPS_PROXY` and `ALL_PROXY` (either case) written that way are handed to the engine
  with `http://` in front (`http_proxy.with_proxy_scheme`); its tools inherit that, and
  `NO_PROXY` is untouched. Where the operator sets
  `NODE_USE_ENV_PROXY=1`, Node's own proxy support stays in charge and there is no
  preload. A server with headers runs through Crew's bridge, which reads the proxy
  variables itself. Pinned by `test/test_mcp_remote_route.py` and
  `test/test_kas_engine_proxy.py`.
- **Disabled servers are never spawned.** `probe_all()` returns a muted row as
  an unprobed `status: "disabled"` placeholder with no error text, keeping the
  tools of its last real probe, and writes nothing to the probe cache.
- **Names that start the same process are probed one at a time.** One server is
  often configured under several names, and probing them together starts the
  same heavy process several times at once; the copies can each miss the probe
  timeout and build a quarantine streak against a server that works, and a
  server that allows only one copy refuses the second outright.
  Every local row is keyed by `_spawn_fingerprint` (command plus args; env is
  left out, because a different token still starts the same package), and
  `same_process_lock` holds one lock per key for the whole gateway, not per
  call. Every check that spawns a configured server waits on it: `probe_all()`,
  the shareability pre-flight (held across both of its spawns), and the per-row
  Test (`POST /api/mcp/probe/{name}`). So two checks that overlap, such as a
  Probe press during Measure All or two Probe presses, still never start two
  names of one server together. A caller with a fan-out slot takes the lock
  before the slot, so rows with different keys still run in parallel. Remote
  rows get no key. A lock entry exists only while a check holds or waits on it.
  Each name still gets its own probe, env and verdict, and the quarantine rule
  is unchanged. The cost: a pass with *n* names of one slow server takes up to
  *n* full probe durations for that server instead of one, and a check of one
  name waits out a running check of another. One probe of a stdio server can
  last several local waits (below; `initialize` and `tools/list` each get a
  fresh one) plus teardown. The boot gate in
  `service_boot.py` waits `mcp_probe_timeout_secs + 15` for the first pass and
  then starts sessions anyway, so a large alias group of a slow server can
  outlast it; the pass still finishes in the background and fills the cache.
- **A local server gets longer to answer than a remote one.** A stdio probe
  starts the server, so each wait includes its start-up (a package download, an
  interpreter importing its modules, a sign-in), which a session gives 120s.
  Every reply of a stdio probe therefore gets `_get_local_probe_timeout()`:
  four times `dashboard.mcp_probe_timeout_secs` (60s by default), never more
  than that setting's ceiling of 120s. That also covers the first pass after a
  gateway start, when up to `PROBE_MAX_CONCURRENCY` servers start at once on a
  busy host. A timed-out probe is not repeated in the same pass, by
  `probe_all()` or by any other caller (the row's Test button, the
  shareability pre-flight, `doctor`): a server that really hangs costs one local
  wait and logs one `MCP probe failed [name]: timeout after Ns` warning per
  probe. A remote probe keeps the plain timeout.
- **Both calls must succeed for `ok`.** An initialize that answers and a
  `tools/list` that does not (no response, an error reply, a non-200) is a
  server no session can get a tool out of — the badge certifies "tools usable",
  so that combination reports as an error naming `tools/list`, not as `ok` with
  an empty list.
- **A tool list split into pages is read to its end.** While a `tools/list`
  result names a `nextCursor`, the probe asks again with it, so the row counts every tool the
  server lists, a tool on two pages once. All the pages share the one wait a single-page list
  gets, and a later page that fails fails the probe like the first. A cursor that is not a string
  or that the server already named, a list longer than `_MAX_TOOL_PAGES` pages, or pages holding
  more than `_MAX_TOOL_PAGES_CHARS` characters of JSON together, is the error `tools/list:
  incomplete list (...)`, never a partial `ok`, with `probeMode` `refused`, so it does not count
  toward quarantine. Both probes and the connection L1 smoke test use `mcp_discovery_probe_state.list_every_page` (`test/test_mcp_probe_tool_pages.py`).
- Every result carries **`probedAt`** (wall-clock seconds of the probe that
  produced the status) and **`probeMode`** (`handshake` for a real round trip,
  `declared` for the managed in-process fallback below). Both ride the cache
  into the API payload, so the UI can say *when* a status was true — the caches
  legitimately serve results up to their TTL, and an undated "Online" reads as
  "now". A remote result may additionally carry **`authChallenge`** and, when
  the grant lookup produced a verdict, **`authGrantPresent`**. Both ride the
  same cache and are described with `needs_auth` below.
- Timeout is `dashboard.mcp_probe_timeout_secs` (default 15s;
  `_PROBE_TIMEOUT_SECS` is the fallback if config is not loaded yet), widened
  for a local server as described above. Results
  are cached for `_PROBE_TTL_SECS` (1800s), after which status reads as
  "outdated" — with `probedAt` preserved, because *when it was last true* is
  the most useful thing an outdated row can say. A started server that then
  fails is cached the same way, whether it exits, refuses `initialize` or
  fails `tools/list`, so the row reads `error` (with the last good tool list
  beside it) instead of the earlier `ok`.
- The cache is keyed by server name, and each entry also records a fingerprint
  of the config it was probed under (`_probe_identity`: command, args as the
  probe spawns them, and non-secret env for a local server; url and header
  names for a remote one). An entry whose fingerprint does not match the current
  config reads as NOT cached (`unknown`, no tools, no `probedAt`) rather than
  `outdated`: an expired entry was true of this server, a mismatched one
  describes a different target. Every reader that takes an entry by name
  applies that check: `list_servers()` compares the fingerprint for tools and
  `authChallenge`, and the handler-side readers call `cached_probe_is_current`
  (`GET /api/mcp`'s handler-cache overlay, `GET /api/mcp/probe`, and the
  shareability verdict). A failed probe after an edit does not inherit the
  previous target's tools.
- The handshake response is kept, not just the tool names: advertised
  `capabilities`, the `protocolVersion` the server ANSWERED with, `serverInfo`,
  and per-tool `annotations`. These feed the shareability verdict (below); the
  probe already paid for the round-trip, so reading them costs nothing.
- `client_info` overrides the identity sent in the handshake. The shareability
  pre-flight uses it to ask one server under two identities; such a run is
  excluded from the shared per-name probe cache, because a synthetic-identity
  handshake is a diagnostic and not the canonical observation the dashboard
  renders.
- Remote header VALUES may carry `${VAR}`/`${env:VAR}` references — the
  documented config form kiro-cli resolves at session runtime. The probe
  resolves them through the gateway rewriter's declared-env expander
  (`mcp_gateway.rewriter._expand_env_placeholders`): same regex, same
  credential-filtered source view, and an unresolved reference stays literal —
  so the probe presents the credential a session presents instead of sending
  the reference as text and reporting the server's correct rejection as a
  failing row. Probe-error redaction keys on the resolved values the probe
  actually sent.
- A remote entry's `headers` must be an object of header names to values. One
  written as a string (`"Authorization: Bearer ..."`), a list or a number is
  refused before any request, with status `error` and the plain message
  `_HEADERS_NOT_A_MAP_ERROR` instead of Python's own attribute error; an empty
  value (`""`, `[]`, `null`) declares no headers and probes like an entry without
  any. A stdio server's `env` follows the same rule (`_ENV_NOT_A_MAP_ERROR`).
  Pinned by `test/test_mcp_discovery_probe_headers_shape.py`.
- `kirocrew doctor`'s MCP Tools probe reads a managed server's `env` before that
  rule (`cli_doctor_parts.mcp_sections._probe_env`): a list whose every item is a
  pair (`"KEY=VALUE"` with a variable-name key, or `["KEY", "VALUE"]`, two strings
  with a key holding no `=` or NUL) is probed as those keys and values, with a
  warn line giving only their count, because a spec rewrite drops a list `env` and
  a name read out of a list item can be a credential; any other non-object value
  reaches the probe as written and gets its row, so the report never stops there.
  Doctor never prints an env value, escapes surrogates and terminal controls in a
  probe error, and probes a `disabled` entry as disabled, so it starts nothing; a
  non-boolean `disabled` (read as a mute) gets a failing row naming its type and a
  `disabled` issue, and the rebuild's withheld mute (`is_withheld_mute`) gets a
  failing row naming the gateway routing fix, no key, and a `probe` issue. A
  server the running gateway serves (probe status `routed`) gets an info row and
  no issue when its `env` is an object; with a list `env` it gets a failing row
  and an `env` issue, because the gateway rewriter reads only an object `env`, so
  the server never gets its `secret://` value; with the gateway stopped, a list
  `env` holding a `secret://` value gets that same row instead of the refusal that
  names keys. Pinned by `test/test_doctor_mcp_env_not_a_map.py`.
- On Windows a placeholder name matches its variable in any letter case, as the
  platform's environment does: `${SystemRoot}`, `${env:Path}` and `${SYSTEMROOT}`
  all resolve. Every lookup against `_placeholder_source_env()` goes through
  `rewriter_env._placeholder_value` (the declared-env expander, the remote-probe
  headers and the session-start unset notice), so they agree; the notice's kiro-cli
  half looks a name up in `_child_env_names` by the same rule. A credential-filtered
  name is absent from the view in every spelling and still misses, and only that
  miss is logged as credential-filtered. POSIX names stay case-sensitive.
- A stdio server's `command`, `args` and `env` values have their home and
  login-name references (`${HOME}`, `${USER}`, `${LOGNAME}`, `${USERPROFILE}`,
  `${USERNAME}`, also as `${env:NAME}`) resolved by `env.expand_spec_args`,
  both in the emitted agent spec (`agent_materialization/mcp_sources.py`) and
  in the probe's spawn. Any other name stays literal, so no other variable's
  value is written into a spec or put on argv; the source `mcp.json` keeps its
  `${HOME}` text. A set name left literal here (`${SystemRoot}`, `${PATH}`) is
  logged as set but not filled by this expansion (in `env`, the reader that
  launches the server may still resolve it); only a name the filtered view also
  lacks is logged as credential-filtered.
- At session start, a stdio server whose `env` references a variable that is not
  set is named: `acp.mcp_ref_guard.warn_unset_env_placeholders` logs one warning
  listing each such server and variable, and the session's MCP problem summary
  carries the same entries (`McpSessionReport.record_env_placeholder_refs`). Names
  only, never a value: a reference that is not a plain identifier, such as
  `${NAME:-default}`, is skipped. The server still starts as before, with the
  literal text, so the names-only summary a spawned run's prompt gets leaves the
  entry out. "Not set" is judged against the environment that expands the server:
  a spec server kiro-cli starts itself against the names the launch tail put in
  the kiro-cli child's environment (`agent.env` and the scrub included, recorded
  as `_child_env_names`, matched in any letter case on Windows through
  `_placeholder_value`), every other one against `_placeholder_source_env()`,
  which the routed and session-array paths expand from. That view is the gateway's
  environment with the configured `agent.env` map laid over it, the precedence
  the kiro-cli child gets, then the same secret, credential and scrub filters, so
  a variable set only in `agent.env` resolves for a pooled stub's env file, the
  KAS launcher snapshot and the probe as it does for a server kiro-cli starts,
  and a secret-named `agent.env` key stays a literal there. The KAS launcher
  snapshot leaves out a key whose whole value is a reference to that key itself
  (`K: ${K}`) when this view misses it, secret-named or not, so the server keeps
  the engine's own `K`, if it has one (`acp.kas_env_launch._resolved_env`).
  Only servers the session starts are judged: a spec server on kiro-cli (which
  reads the spec itself) when the entry is not muted, a spec server elsewhere
  when the array as sent carries it (a routed server rides there as a stub), and
  any other array element on its own. A server the attempt pruned as
  unstartable is not judged, and neither is a
  KAS spec server off the wire: KAS's projection withholds its env or hands it to
  Crew's launcher, whose expansion logs an unset name itself. A reference in a
  spec server's own env value that goose is sent unchanged is always reported,
  whoever holds the name: goose's mirror puts the reference back to keep the value
  off its disk (`keep_env_references`), and goose hands it to the server as
  written. Its entry and log line say the reference is sent as written, and leave
  out the advice to set the variable. Both composition sites call it, beside the
  remote-header `secret://` guard it mirrors.
- KAS expands only `${VAR}` in the `mcp.json` files it reads itself (global,
  `KIRO_HOME` and workspace), never `${env:VAR}`. A server it starts from one
  whose stdio `env` or remote `headers` holds `${env:` is therefore shadowed in
  the agent's block by Kiro Crew's launcher or header bridge, whose snapshot
  expands both forms against `_placeholder_source_env()` with the miss rule above
  (`acp.kas_settings_mcp_env`; the stamp names it under `envShadows`). A reference
  in such a server's `command`, `args` or `url`, and one in a server with a `cwd`,
  an `oauth` block or a url the bridge cannot dial, stays literal, as it does in
  `powers.mcpServers` and agent-plugin servers. A shadow follows an edit of its
  file at the next session or MCP re-inject, not through the engine's live watch.
- A remote server that answers the handshake with `401` — or with `403` carrying a
  `WWW-Authenticate` challenge — and whose sent headers carry no static
  `Authorization` credential gets status `needs_auth` and an empty `error`, not
  `error`. An `Authorization` value still carrying an unresolved `${VAR}`
  reference (a missing or credential-filtered variable) supplied nothing, so it
  does not count as a static credential here. The probe
  holds no OAuth token, because kiro-cli owns token custody
  ([design-notes/mcp-oauth-ownership.md](design-notes/mcp-oauth-ownership.md)), so
  the status code alone carries no verdict on the server: an unauthorized server
  and one the runtime calls successfully both return it.

  **Two pieces of evidence split that ambiguity**, and the wording follows what
  they support rather than the status code. The probe parses the challenge (a
  Bearer challenge carrying a `scope` list or an https `resource_metadata` URL sets
  `authChallenge`). A `401` with no such challenge gets the spec's fallback
  (`advertises_protected_resource`): the probe reads the protected-resource
  metadata at the server's well-known path (RFC 9728, path-inserted then root)
  with the Connections discovery fetch (`mcp_oauth_discovery._fetch_json`:
  vetted public HTTPS on 443, pinned, no redirects, size-bounded), and a document
  that names an HTTPS authorization server (`l0_probe._read_resource_metadata`)
  and whose `resource` is this endpoint, not just its origin (`tool_aliases.normalized_endpoint`:
  a root document for a sibling path says nothing about this one), sets
  `authChallenge` too. A gateway in front of a server can rename its
  `WWW-Authenticate` header, and without this such a server reads **Not
  checked** with no sign-in. It asks both
  runtimes' grant stores whether they hold a
  grant for the url to set `authGrantPresent`: kiro-cli's cache (a stat of its
  paired grant artifacts) and the KAS grant vault (whether an entry name is
  listed; see below). A server whose sign-in Crew holds (an MCP Servers page
  server whose Crew grant is held and bridged, `crew_oauth.routed_custom_key`,
  read under that owner key even when named for a card's slug; else
  `crew_oauth.owns`: `dashboard.feature_previews.crew_oauth` on KAS) is the
  exception: `authGrantPresent` is
  Crew's vault (`crew_oauth.holds_grant`) and the row carries `authCrewHeld`,
  so the table drops Sign in again and the KAS caveat, both false there because
  Crew serves KAS chats through its proxy. The one exception is a held grant
  the provider refused (#56245): the proxy's `needs_auth` refusal records the
  vault revision of the grant that request sent or could not renew
  (`crew_oauth.access_grant`, `connect_card_raise.note_dead_grant`), and only
  while that revision is still the one stored, so a late refusal of a grant the
  owner already replaced marks nothing. The retry after a 401 names the refused
  revision (`access_grant(refused=...)`), which renews it only while it is still
  the stored one, compared under the refresh lock; a grant stored since is sent
  as it is. If that retry still cannot get a usable grant, the refusal marks the
  newer revision only when the provider's token endpoint rejected its refresh
  token (`CrewOAuthError.rejected`, the dead-grant codes in
  `crew_oauth._refresh`); a newer grant with no refresh token to send stays
  unmarked. While it is stored the row also carries
  `authGrantRefused` (`mcp_discovery_server_info.crew_grant_refused`), reads
  **Sign in needed** and offers **Sign in again**. Custody and the refusal are
  read whatever the handshake answered (`_record_crew_custody`), so a server
  that admits an anonymous handshake and asks for OAuth only on tool calls
  carries both on its `ok` row, which the page then shows as **Sign in
  needed** too. A
  server whose anonymous probe fails for any reason (HTTP 401 or 429 on `tools/list`, a
  refused `initialize`, a timeout) keeps its `error` status and carries both fields
  (`_finish_probe`), so the page reads **Can't
  connect** and offers **Sign in** as the fix. A custody read that raises leaves the fields unset and
  never changes the probe's result. A fresh sign-in writes a new revision, which clears it. The
  record is saved under `connections/refused-grants/` in the data home, one empty file
  named for the grant and its revision (never a token), so it survives a restart. The listing
  reads it for a row no probe has told about too, such as a quarantined one. The refusal itself tells the chat to sign in again on
  the MCP Servers page, or to sign in there when no grant was marked refused.
  With `connections_ui` off it names that page for a card's refused grant too, and the row
  keeps its Sign in again, since no chat can renew it; where no grant is stored it says to
  turn `connections_ui` on first. While ordinary chats run on a harness Crew's sign-in
  does not serve, neither page offers it, so the text first names the harnesses on
  offer that it does serve (`_harness_step`). The listing reads Crew's custody and
  grant live, not from the probe cache: custody through the bridge's own
  routing (`crew_oauth.routed_slug`), and `authGrantPresent` from Crew's vault
  under the key that routing names (the owner key for an MCP Servers page
  server, the slug for a card's own row). A deleted grant, a card taking a
  server over, the flag turned off or chats leaving KAS therefore shows at
  once; a row Crew no longer serves reads Not checked until the next probe.
  Three wordings follow, one per answer
  the pair supports (`mcpAuthState` and `mcpStatusKind` in
  `website/src/pages/overview/mcpServerModel.ts`):

  | Evidence | Status | Why |
  |---|---|---|
  | challenge, `authGrantPresent` false | **Sign in needed** | "Nobody has signed in" is observed in BOTH stores, so the row offers the sign-in, or says where it happens. |
  | challenge, `authGrantPresent` true | **Signed in** (hollow dot) | A grant exists in either store. The word reports THAT, never that the server answers — the probe holds no token, so validity is the one thing it cannot check, and the details say so. A hollow dot, so it reads as neither the green of a server that answered nor the amber of one that needs a person. |
  | no challenge, or `authGrantPresent` absent | **Not checked** | An older gateway, or a bare `401` whose server publishes no metadata naming itself. Naming any state here would assert more than the probe observed. |

  On the KAS harness, a remote row whose own `oauth` block Crew does not send
  (`oauthWithheld`, from `mcp_oauth_projection.oauth_withheld` with no engine
  flag: the block names a `clientSecret`, or keeps nothing Crew sends, such as a
  block with only an `oauth.mode`) and that is neither a Connections
  provider nor Crew-held offers no sign-in at all (`kasCannotSignIn` in
  `mcpKasSignIn.ts`). Neither the chat guidance nor Sign in could ever finish for it. A
  block Crew does send (a public `clientId`) keeps the normal row. A row with no
  `clientId` of its own at the url of a registry provider whose vendor has not
  admitted Kiro yet (`vendor_approval_pending`, matched by url whatever the entry
  is named: `vendorPendingProviderForServer`) is the same case, because the vendor
  refuses the engine's client, so no chat sign-in can finish; its sentence
  names the vendor instead of the server's own settings. It reads **Sign in needed** whether or not a
  Kiro CLI grant is held (a KAS chat does not use one), with no Sign in button,
  and the details say in plain words that the server cannot sign in with this
  engine. The row cannot see the engine version, so an engine older than 0.66.104,
  which drops every block, is left to the chat notice. It offers no harness switch: a Kiro CLI pick runs on KAS wherever
  kiro-cli offers its v3 engine (`kiro_cli_pick_backend`, and the row also reads
  the `kiro_selection_runs_on_kas` probe), so the switch would
  not reach the sign-in either. The row cannot see whether the chat's engine
  announces `mcpOAuthClientSecret` either; an engine that does takes a
  confidential block with a `clientId` (its secret goes through
  `_kiro/mcp/oauth/setClientSecret`, `acp/kas_client_secret.py`), so the row
  reads the block as withheld on every engine. For an `oauthWithheld` server the
  chat says the same at session start, except on an engine that takes the
  secret, in a notice tagged
  `meta.kind: "mcp_sign_in_unsupported"`, which `TurnBlock.isAlwaysVisible` keeps
  out of the turn's folded steps. `oauth.mode` and `oauth.issuer` reach only an
  engine whose version takes them (`kas_engine_features.version_features`), which
  the row cannot see either; a chat whose server then waits for a client secret
  or the organization sign-in says so in its own row
  (`mcp_client_secret_needed`, `mcp_organization_sign_in_needed`). The client
  secret row hedges, as the engine's own message does: the authorization server
  refused the OAuth client, which needs a secret only if it is a confidential
  one (a public PKCE client may just not be allowed the flow). Only a server
  the session sent with `oauth.mode` `client-credentials` (the session MCP
  report's `client_credentials`, read off the sent agent entry by
  `kas_client_secret.client_credentials_names`, so drawing the row reads no
  file) gets the plain "needs a client secret" copy
  (`mcp_client_credentials_secret_needed_*`). The client
  secret row links to the server's MCP Servers row
  (`/capabilities?tab=mcp-servers&server=<name>`), which opens its client secret
  field.

  A remote server whose `oauth` block names a `clientId` carries `clientSecret`
  on its `/api/mcp/servers` row: `config` when its own block names one (that
  copy wins), `vault` when the owner saved one from the row, else `none`
  (drawn as optional, for a confidential client, except on a
  `client-credentials` server, which also carries `clientSecretRequired: true`
  and draws it as not set); but
  `unavailable`, with `clientSecretUnavailable` `storage_off`, while
  `agent.kas_persist_mcp_sign_in` reads off (`mcp_grant_kas.persistence_enabled`,
  the rule that withholds `secretStorage` from the engine), since then no session
  takes a saved secret: the vault is not read for the row, the row offers no
  field and the save route answers 409 `client_secret_unavailable` (a removal is
  always allowed). The field does not depend on `agent.acp_backend`: a Bot's
  Kiro Agent session reads the secret whatever ordinary chats run on. The
  row's masked field posts `{name, target, secret}` to the owner-only
  `POST /api/mcp/client-secret` (and `{name, target}` to
  `/api/mcp/client-secret/clear`); the gateway looks the server up by the row's
  name or, as the probe route does, a raw key some scope file holds (refusing a
  raw key whose row folds several keys and holds none under its own name, or
  whose entry as the rebuild merges it (the highest-priority global, the Kiro
  Crew store's fields on top) names another OAuth client than its row, with 409
  `mcp_server_name_ambiguous`; an alias key under which no scope file installs a
  server, such as one holding only the `disabledTools` a tool toggle writes, does
  not count), and
  takes its url, client id and `oauth.issuer` from config, so a request cannot
  name another client, and `target` (the row's `clientSecretTarget`, a digest of
  the three) must still match them, so a row drawn before the config changed is
  refused with 409 `target_changed`. `mcp_client_secret_store` keeps the secret
  in the KAS MCP sign-in vault under
  `crew.mcp.client-secret.<sha256(url, clientId, issuer)>` (the url as written: a path or query may be case-sensitive), outside the
  engine's `kiro.mcp.*` namespace, so a secret saved for one issuer is never
  sent for another. A removal also deletes the engine's own copy for that
  client first, whatever it holds (an older secret the row replaced must not
  outlive it; a config secret is sent again by the next session), so a removal
  cut short still shows a saved secret to remove; it also leaves `crew.mcp.client-secret-removed.<digest>.<sha256 of the value>`, one marker per removed value that names only a hash (a replacement marks the value it replaces the same way; a value still saved for another configured target that shares the engine's copy (another issuer, as a multi-tenant client has, or a url that differs only in case or surrounding whitespace, both matched by `target_digest`) is neither marked nor taken back from the engine, and only that row's copy goes), and the engine's secret storage (`kas_secret_storage`) refuses to save that value again and, after each such write, deletes its own revision when the marker has appeared meanwhile; the removal writes the marker before it deletes anything, so a hand-off still in flight (a slow or timed-out `setClientSecret`) cannot restore it; saving that value again on the row lifts its marker in the same vault write that saves it (the marker's value goes from `1` to `0`, and `kas_secret_storage` refuses only a `1`), so a failed save leaves it fenced, and a server config that names it lifts it too; "already sent to this engine" also needs the engine's copy to still be that same value; a replacement does not need to, since the next session sends
  the new one over it. A server an agent declares itself has no row and takes
  its secret in that agent's own `oauth.clientSecret`; the notice leaves that
  out to stay within the UI copy cap (`uiCopyLength.test.ts`), and the guide
  says it. The row's field keeps "New sessions on Kiro Agent use it" visible and
  puts where the secret is kept in an `InfoTip`.
  Neither route echoes the secret, and nothing logs or returns it. At session
  start, on an engine that announces `mcpOAuthClientSecret`,
  `kas_client_secret.declared_clients` reads the saved secret for each declared
  confidential client with no config secret, and for each settings-file server the
  agent starts without declaring it (`kas_settings_mcp.inherited_servers`; never a
  project server the person has not approved, which the session holds), under
  exactly the issuer its entry sends or, for an engine too old to be sent one, the
  issuer of its own MCP Servers row (`row_issuer`, matched by name, url and client
  id; never another entry's), and delivers it through
  `setClientSecret` like a config one, with the issuer the secret is bound to (the
  entry's, or the row's it was read under) as `authorizationServer`, so the engine
  stores it for no other authorization server. A secret the agent's own entry names
  in `oauth.clientSecret` goes as before, without `authorizationServer`. A settings-file server is named to the
  engine by the url and client id Crew read, not by its name: the engine reads that
  file itself after Crew did, so an edit in between could point the name at another
  server, and a server with another client then never uses the secret; a failed vault read logs its error class
  and sends nothing. `deliver_prereg_clients` sends saved secrets one at a time
  per engine process (`runtime._mcp_prereg_lock`), each with the vault's value
  at that moment rather than the one the session read, so a removed secret is
  not sent and a replaced one is sent as its newest value. If it changes during
  the send, the engine's fresh copy is deleted while it still holds the value
  sent, and the next session sends the current one. Its "already sent to this
  engine" skip holds for any secret, saved or from config, only while the engine's
  copy is still in the vault and still that secret, so one removed and saved again is sent again. A chat already running picks a new secret up in its next
  session.

  The middle row is what gives the guided sign-in an ending: without it a user who
  followed the instruction landed back on the same word they started from. It is
  deliberately not "Connected" — a stored grant is evidence a sign-in happened, not
  proof it has not since been revoked, and only a probe carrying the runtime's
  token could close that gap.

  Reaching that ending is a VISIBLE instruction, not a hover. The page is served
  from the probe cache for the whole TTL, so a user returning from a completed
  sign-in can meet a row that still reads "Sign in needed". The page checks the
  server again by itself once the sign-in ends, and a line under the approval link
  names the button to press when it does not (`pages.mcpServers.sign_in_after`).

  A cached STATUS answers only for the header or env values it was read with: after a
  key changes, or a server is added again under its name, the row keeps its tools,
  reads as not checked and is checked again. A check that read its setup before the
  one already cached cannot replace it.

  Grant-key derivation, paired artifact paths, and presence checks live in the
  leaf `mcp_grant` module. The probe, connection mint, and persisted connection
  status all consume that shared layout so a kiro-cli cache change cannot make
  those surfaces disagree with one another. Its origin serialization matches
  the Rust URL runtime at the byte boundary: Unicode domain names are
  IDNA-encoded and IPv6 literals retain their brackets before hashing.

  **The KAS backend never writes kiro-cli's cache**, so the probe also consults
  the leaf `mcp_grant_kas` module. With `agent.kas_persist_mcp_sign_in` on, the
  engine's sign-in lands in Crew's dedicated grant vault, and so does a row's own
  Sign in while chats run on KAS, which runs on a KAS engine
  (`connections/mint_kas.py`; see the connections spec). The check parses
  `<data_home>/kas/mcp-grants/.vault/secrets.enc` for its plain-text entry NAMES
  only, looking for `kiro.mcp.<sha256(url.trim().toLowerCase() + "|")>.tokens`.
  The vault also holds the engine's organization (identity provider) sign-in,
  `kiro.mcp.idp.<sha256 hex>.session` (`acp/kas_secret_storage.py`), which no
  server row's check reads. The key file is never opened and nothing is decrypted, so only a boolean
  leaves the module. Both stores are consulted whatever the configured backend,
  since the backend can differ per agent and per route. `_runtime_grant_present`
  combines them: kiro-cli `true` decides it without reading the vault (so no
  second SEL event is written); either side `true` is `true`; `false` needs BOTH
  sides definitively absent; anything else is unanswerable. The KAS side is
  unanswerable for an entry with `headers` (Crew strips them or bridges the
  entry, so the engine's key cannot be derived from the config, and such a row
  reads "Not checked" unless kiro-cli holds the grant), a non-ASCII url, a
  linked `kas`/`mcp-grants`/`.vault` directory, or an envelope that cannot be
  read or parsed. It is a definitive `false` when no envelope exists yet, and
  when `agent.kas_persist_mcp_sign_in` is off: the engine does not use the vault
  then, so it answers without reading the vault or writing an SEL event.

  **Either store reads as Signed in, so the row also says when a KAS chat cannot
  use the grant.** While ordinary chats run on KAS, every MCP list stamps
  `kasChatSignIn` on a row that asked for OAuth and whose sign-in Crew does not
  hold: `chat` when the row's Sign in is not saved for KAS chats (it runs on
  kiro-cli for an `oauth` block, headers, a non-ASCII url or a pre-registered
  provider; with persistence off it runs on a KAS engine process that keeps it
  in memory only), `again` when it is saved for KAS chats but the grant the row
  holds is one the vault lacks. The table shows one line under the row's sign-in control for each: sign
  in from the chat, or sign in again here. Any other row carries no key. The
  vault read behind `again` is the audited `kas_grant_observed`, made only for a
  row that reads Signed in.

  **`grant_presence()` is the single tri-state**, and there is deliberately only
  one spelling of it. Each paired artifact is stat-ed exactly once and classified
  by errno — the ENOENT family is a definitive absence, any other `OSError` is
  "unknowable" — then the pair combines: either artifact definitively absent
  decides it, any remaining failed stat makes it unknowable, otherwise present.
  It is **not** built on `Path.is_file()`, and that is load-bearing rather than
  stylistic: from Python 3.14 that method swallows every `OSError` and answers
  `False`, so a permission error or a stalled mount would be indistinguishable
  from "nothing was ever written". This package declares `requires-python >=
  3.12` with no ceiling, so a build on 3.14 would silently collapse the middle
  answer and tell the owner of an authorized server to sign in again — the exact
  harm the three-valued design exists to prevent. Two spellings over the same
  artifacts is how one of them loses that answer, which is why the probe and the
  status module resolve through this one function.

  **The grant stat is SEL-audited on whichever answer its caller acts on.** The
  mint and the status module poll for a grant to *appear*, so only the positive
  moves anything and only the positive is recorded — auditing each poll would
  write one critical event per iteration of a single flow. The probe reads once
  and renders either answer, and an absent pair is exactly what produces
  "Sign in needed", so it passes `audit_absence=True` and the access leaves a
  trail as `success` or `missing`. Opting in is the caller's, not the default's,
  so a future polling caller cannot silently flood the log. The KAS vault read
  is audited the same way under `mcp_discovery.kas_grant_presence`, on every
  read (`success`, `missing` or `unreadable`), and best-effort for the same
  reason: a failed audit logs a warning naming the connection hash, never the
  url.

  **Absence in the payload is meaningful, and the UI gates on an explicit `false`.**
  `authChallenge` is omitted when the probe learned nothing about authorization.
  `authGrantPresent` is omitted for that reason too, and *also* when the grant
  lookup could not answer at all — a cache home that raises, such as a permission
  error or a broken mount. Reporting an unanswerable lookup as `false` would tell
  the owner of an already-authorized server to sign in again, so the three-valued
  result is preserved to the wire rather than flattened. Each probe clears both
  fields before it runs, and `list_servers()` re-attaches them from the cache only
  when the entry's config fingerprint matches, so a row whose url was edited does
  not inherit the previous endpoint's verdict from either side.

  One degradation is NOT covered by that, and the limit is worth stating. The
  lookup mirrors kiro-cli's own cache-key derivation and artifact layout, both
  undocumented internals. If kiro-cli re-keys them, the stat succeeds against a
  path that is simply absent, so the answer is `false` rather than unanswerable and
  an authorized server reads "Sign in needed". That row does not recover on its
  own: a second sign-in mints artifacts under the NEW key while Crew keeps stat-ing
  the old one, so it goes on asking for a sign-in until the mirror here is
  corrected. The recorded-hash tests pin the mirror only against itself, so the
  drift would not fail in-repo either. Detecting it needs an observation of an
  artifact kiro-cli actually wrote.

  The KAS side has the same limit. Its entry name mirrors the engine's
  undocumented `calculateConnectionHash` (checked against KAS 2.36.0, 2.37.1
  and 3.5.0). If an engine upgrade re-keys it, the name lookup misses, the answer is
  `false`, and a server signed in through KAS reads "Sign in needed" until the
  mirror is corrected. `test/test_mcp_grant_kas.py` pins a recorded hash, so the
  mirror cannot change by accident, but it cannot detect an engine-side change.

  A `401` on an entry that DOES carry a static `Authorization` header stays
  `error`: a supplied credential was rejected, which is a real fault. The
  challenge is still recorded there, because "this server wants OAuth, so no
  static header can satisfy it" is the actionable part of that failure. The GRANT
  is not: `authGrantPresent` is read only by the "Sign in needed" wording, which
  is gated on `needs_auth`, so looking it up on an `error` row would run a stat —
  and let `grant_observed` write a critical SEL event — for an observation nothing
  reads.
- A remote server that refuses the connection reads "Nothing answers at
  `<host:port>`. Check the address and that the server is running, then test again.",
  not the HTTP library's own text. So does a name with several addresses that failed in
  different ways when one of them refused, such as `localhost` in a container without
  IPv6. Any other failed connection keeps the library's text.
- A probed stdio child that ignores a closed stdin costs
  `_PROBE_TEARDOWN_WAIT_SECS` twice (graceful wait, then again after SIGKILL)
  before the process-group reap, which is why that budget is a named constant
  tests can shrink.
- **A probe that could not RUN is reported as a probe limitation, not a server
  fault.** `SandboxUnavailableError` is caught ahead of the generic handler:
  `probe_server` spawns through `sandboxed_spawn_argv(mode="standard")`, which
  fail-closes on a host with no OS sandbox backend (any Windows host, macOS >= 26).
  But kiro-cli launches these servers from the agent config **without going through
  this probe**, so the servers work while the probe cannot spawn them. Reported as
  an ordinary error, every row rendered red with "0 tools" and sent the user
  debugging a server that was fine. `server.error` therefore leads with the
  machine-readable `mcp_probe_sandbox_unavailable:` prefix (mirroring the `code`
  field on dashboard JSON error bodies), states that the server itself may be fine,
  and names the `agent.sandbox_allow_unsandboxed_exec` remedy (on Windows this
  refusal means the key is declared `false` or a governance floor is pinned, since
  the platform default permits the spawn). Because the cause is
  the HOST, it recurs identically for every server on every discovery cycle, so the
  remedy paragraph warns once per server name
  (`_warn_probe_sandbox_unavailable_once`) and demotes repeats to DEBUG.
  - **A managed server FALLS BACK to its declared tool list when — and only when —
    the sandbox refuses.** Every server in
    `mcp_discovery._MANAGED_SERVER_TOOL_MODULES` declares its tools statically in
    this package (the same `_list_tools()` functions the stdio shims answer
    `tools/list` from), so `_managed_tools_in_process` can serve the listing with
    no subprocess at all.
    That is what removes the `agent.sandbox_allow_unsandboxed_exec` opt-in for a
    read-only listing on a backendless host.
    - **Fallback, never primary.** When a backend exists the real spawn still runs,
      because it is the only thing that proves the server can **start**.
      `_fix_stale_managed_command` exists precisely because that invocation goes
      stale ("command not found: kirocrew; the built-in cron/core tools then never
      load"), and the probe is the one surface that catches it. Short-circuiting on
      the server *name* would report `ok` for a managed server that cannot run,
      silently changing what `ok` means in the shared `_cache_probe` store.
    - **Why the import is acceptable here.** Reading the declaration imports
      package code **into the gateway process**, which the gateway does not
      otherwise do (these modules are absent from `sys.modules` at boot). The
      package directory is writable by the same uid the agent runs as and is not on
      the sensitive-path floor, so on a host where the sandbox *works*, importing
      would beat the isolation the spawn provides, which is why this is never the
      primary path. Reaching the fallback means the
      sandbox could not confine anything anyway, so the import concedes nothing the
      refused spawn had not already conceded. Two other readers import it in the
      gateway too: the `hooks.auto_deny_tools` judgment of a managed server
      (`server_pattern_reach._managed_spellings`, for any pattern), and after it the
      per-tool stand-ins for a server that judgment withheld while the probe cache
      holds no list (`operator_deny_grants.sibling_tool_grants`, governance.md).
      For a user's server the stand-ins read the names its last successful probe
      listed before a restart (`mcp_tool_names_store`, `mcp-tool-names.json` under
      the data home). With the Runtime Fabric on, so do two readers a chat asks as it
      begins (`fabric_kas_hook_coverage.known_tool_names`): the grants a PreToolUse
      hook's `ask` holds back (security.md, "Batch-guard grant") and the `neverDefer`
      list below. The tool lists' own look at what runs without a card, and Ask on one
      tool, fall back to these names as well (`dashboard/agent_spec_grants.py`). No
      other reader of the probe cache uses that file.
    - The substitution is logged at **WARNING**, once per server: `ok` here means
      "this package declares these tools", not "the server answered", and the
      default log level is WARNING, so at info it would be invisible on exactly the
      hosts where it always happens. The result also carries
      `probeMode: "declared"` into the cache and the API payload, and the
      dashboard shows it as **Not checked rather than a green
      Connected** — colour carries the distinction, because a scan of a dozen
      rows reads colour long before it reads small print. `kirocrew doctor`'s
      MCP Tools row says the same: `⚠️  N tools (declared list; the server was
      not started to check it)`, advisory, never an issue. Third-party servers
      have no declaration to
      read and keep the honest `mcp_probe_sandbox_unavailable` error.
    - Modules are imported **lazily** (they pull in the validation/artifacts graph,
      which cannot be imported at `mcp_discovery` import time). Any failure returns
      `None` and the original refusal is reported, so a bad read never invents a
      result. An **empty** list is a real result: `mcp_computer._list_tools()`
      returns `[]` by design while the keystone enable is off.
- An MCP command that does not resolve is a **stable** fact, so it warns once
  per `(server, command)` and demotes the repeats to DEBUG. Timeouts and
  handshake errors stay at WARNING every time: a server that newly starts timing
  out is news, one whose binary is absent is not. The ledger self-heals, so the
  warning returns if the command later resolves and then breaks again.

`GET /api/mcp` also kicks off a background re-probe when it sees a server that
is not in the probe cache yet, so a freshly added server does not wait out the
TTL. A background probe that fills the cache (this one, or the one the gateway
runs at startup) pushes an `mcp_servers` refresh frame, and the dashboard
answers it by re-reading `GET /api/mcp` alone: an open MCP Servers tab or
Connections page moves from "Unknown" to the probe's verdict without a reload.
That re-read finds the cache fresh and arms nothing, and a probe that fails
pushes nothing, so the frame cannot start a probe loop. A reconnecting tab
re-reads the list too, for a frame sent while its socket was down.
With the Runtime Fabric on, the startup probe holds its servers while a person
waits for a first word, and `GET /api/mcp` ends that hold
([slack-gateway](../system-specs/modules/slack-gateway.md), "The MCP probe lets a
person go first").
`GET /api/mcp` and `GET /api/mcp/probe` also start that background re-probe for
a server whose config was edited since its last probe, once per edit: the arming
is keyed on the stale entry's fingerprint, so a row the armed pass does not
re-probe cannot re-arm the fan-out on every request. An edit to a quarantined
server's launch is re-probed by that pass
(see [mcp-probe-quarantine](../system-specs/modules/mcp-probe-quarantine.md) §3).

`_fix_stale_managed_command()` rewrites a managed server's `command` and `args`
on every `list_servers()` call, because the stored absolute path goes stale after
an update. The invocation comes from `agent._kirocrew_mcp_invocation`, the one
source of truth for every install layout. It is cached per server and resolved
again only when the cached absolute command no longer exists on disk. The
rewrite is made in memory only, so a stored spec that names another command
(an edition that writes its own `kirocrew-guide`, say) is rewritten again on
every listing. The `Re-resolved <server> invocation` line goes through
`kiro_crew.verdict_log`, keyed by server: INFO the first time in a gateway
process and whenever the rewrite changes, DEBUG while it repeats. A listing that
finds nothing to rewrite ends the key, so a rewrite that comes back is said at
INFO again. Pinned by `test_mcp_discovery_agent_config.py`.

A managed server that keeps running after an update pruned the install it was
imported from checks for that before each `tools/call`, because anything it
imports later would fail. It refuses the call with JSON-RPC error `-32000` and a
SEL `rejected_install_pruned` record. When the gateway pool can respawn it
(`KIROCREW_MCP_POOLED_BACKEND` is set and `KIROCREW_MCP_POOLED_RESPAWN_COMMAND`
still resolves to a file outside the pruned install: neither its folder nor, for
a `bin`/`Scripts` folder, that folder's parent contains the removed package; a
running `python.exe` that Windows would not delete stays behind in it),
the refusal asks for a retry, every queued call gets the same
answer, and the process exits with status `75` so the pool relaunches it from the
current install. Otherwise nothing would bring it back, so it keeps its transport
and refuses each call with a message to restart Kiro Crew.

## Servers that ask the person (MCP elicitation)

An MCP server the agent calls may gate a tool on a human answer -- a confirmation,
a short form, a link to visit -- by sending its agent an `elicitation/create`. Kiro
Crew is the ACP CLIENT of that agent, so the ask reaches it as a server->client
request (`elicitation/create` on a standard harness, `_kiro/mcp/elicitation` on
KAS) and is put to the person as a card. A live YOLO or the chat's Trust
accepts a confirm-only ask (a form with no fields) with no card, for a call it
approved on a turn that follows the chat's mode;
every other ask waits for a person, and a session with no person reachable
declines. The wire shapes, the fail-closed parse, the
consumer opt-in and the dashboard route are in
[acp-client.md, *MCP elicitation*](../system-specs/modules/acp-client.md#mcp-elicitation-acpelicitationpy).
This is distinct from everything else in this document, which is about the MCP
servers Kiro Crew itself SERVES to the agent.

## Shareability verdicts

`GET /api/mcp-gateway/servers` returns a `recommendation` per row: whether the
server looks safe to stub, and separately whether its backend looks safe to
share. The verdict is derived on this host from evidence ranked
observation > measurement > declaration, and a server the gateway has WATCHED
behave per-client while shared is never offered again. Nothing about which
servers a machine runs ships with Kiro Crew and nothing leaves the host.

Full contracts — the two on-disk records, the reason-code vocabulary, what the
pre-flight can and cannot decide, and the seed-once rule — live in
[`docs/system-specs/modules/mcp-shareability.md`](../system-specs/modules/mcp-shareability.md).

## Dashboard MCP management

The Connections page's MCP panel aggregates the scope files into one view with per-scope
badges. Clicking a badge **stages** an intent; the page accumulates staged
changes and exposes Apply / Discard. Only Apply performs writes.

**The Browse search reports every attempted provider.**
`GET /api/mcp/discover` keeps its existing `results` and `providers` fields and
adds `provider_outcomes: [{name, display_name, status, message?}]`, where `status`
is `ok`, `timeout`, `error`, or `unavailable`. The additive field keeps older
clients compatible. A short availability probe attempts no provider and returns
an empty outcome list. The page keeps results from responsive
providers and names each provider that could not search on its own line, with
its reason when it gave one. When every attempted provider fails, those lines
replace the zero-match empty state. Try again runs the whole search again;
per-provider retry and provider-cache refresh are not part of this contract.

**Availability is asked on every search, never frozen.** The provider registry
(`mcp_discover._registry`) is a process singleton, but it always holds the
edition capability provider and `ProviderRegistry` asks each provider's
`is_available()` per request. An edition whose package manager is installed or
reachable only after the dialog first opened is searched from the next request,
without a gateway restart. A registered provider that is not ready and says why
(the optional, I/O-free `unavailable_reason()`, asked only after `is_available()`
returned False, which `CapabilityProvider` reads from the manager's own optional
op) gets an `unavailable` outcome carrying that reason, scrubbed and capped at 300
characters, so the page says which catalog it skipped and how to fix it instead
of "No servers found". A provider that says nothing is left out silently; the
public `DefaultCapabilityManager` has no such op, so a public build never shows
the edition provider at all. Because the provider is registered either way,
`GET /api/mcp/discover/detail?provider=capability` on a build whose manager is
unavailable answers 503 "not available", the same as install, never 400
"unknown provider".

**Browse opens on a featured list.** `GET /api/mcp/discover?featured=1`
with no query answers the bundled rows (`discovery_featured`) of every
available provider, without searching, followed by the rows the edition package
registry marks `featured: true` (`CapabilityProvider.featured`, read from its
unfiltered listing within one `_DETAIL_TIMEOUT_SECS`; a failed or late read adds
none). Every bundled row is an official-registry server, so an edition that
withholds that registry shows only its own featured rows.

**The catalogs are a list of sources.** `mcp_discover._build_registry` registers, in
the order they are searched:

| Source id | Catalog | Provider |
|---|---|---|
| `official` | the official MCP registry, `registry.modelcontextprotocol.io` | `mcp_providers/official.py` |
| `github` | GitHub's MCP registry, `api.mcp.github.com`, the same v0.1 API | `mcp_providers/official.py` |
| `docker` | Docker's catalog, one published YAML file read whole at most once an hour; an entry that needs a folder of this computer or a value only Docker Desktop can fill is left out | `mcp_providers/docker_catalog.py` |
| `custom-<hex>` | a registry the owner added, any address that serves the v0.1 registry API | `mcp_providers/custom.py` |
| `capability` | the edition's package manager, when it has one; named by its optional `registry_name()`, else "Packages" | `mcp_providers/capability.py` |

A source is registered when it is switched on and `admits_registry("mcp", id, address)`
admits it. A search asks all of them and gives each a fair share of the page
(`base._fair_share`), so one that fills it hides no other. An empty query with
`provider=<source id>` browses that source's first page. Each result has `blocked`:
`""`, or why the organization's policy refuses its install
([governance](../system-specs/modules/governance.md#which-mcp-servers-may-run--mcp_servers)).

**`/api/mcp/sources` manages the list.** All four routes are owner-only; a Shared Crew teammate can read the list and not change it.

| Route | Answer |
|---|---|
| `GET /api/mcp/sources` | `{"sources": [Source]}`, each checked at most once a minute, for at most 6 seconds; a registry must answer with a `servers` list |
| `POST /api/mcp/sources` `{name, url, key?}` | `201 {"source": Source}` |
| `PATCH /api/mcp/sources/{id}` `{name?, url?, key?, enabled?}` | `{"source": Source}`; every source can be switched, only an added one edited, all fields in one write; `key: ""` removes the key without asking the address first; the row in the answer is then checked like any other, so it can say `needs_key` |
| `DELETE /api/mcp/sources/{id}` | `{"ok": true}`; an added source only, and servers installed from it stay |

`Source` is `{id, name, url, kind: builtin | custom | edition, enabled, editable,
removable, keyRequired, keySet, status: ok | off | needs_key | unreachable | blocked,
message}`. A refusal is `{"error", "code"}`: `400` `invalid_url`, `url_has_credentials`,
`url_has_query`, `invalid_name`, `invalid_key`, `invalid_enabled` or `not_editable`;
`403` `blocked_by_policy`; `404` `not_found`; `409` `duplicate` (the address),
`name_taken`, `too_many` or `changed` (the source or its key was edited elsewhere while
its new address was checked); `422` when the address did not check out
(`unreachable`, `not_a_registry`, `needs_key`); `503` `store_failed`, with nothing saved.

- **Adding checks the address.** Nothing is saved unless it answers as a v0.1 registry,
  first without the key, which tells a source that needs one from a source that only
  accepts one. A pasted `…/v0.1/servers` is cut to the base address.
- **The fetch.** Each request goes through the vet and the pinned connection of the remote
  probe's direct way (`link_unfurl.vet_unfurl_url`, `pinned_connector`): a link-local or cloud
  metadata address is refused, a private address is allowed, `http` is accepted for a
  private address only, and a redirect is refused and named. No HTTP proxy is used.
- **The status of a built-in source** comes from a request of its own, sent the way its
  searches go, the computer's HTTP proxy included, and not from what a search already
  read: Docker's catalog is downloaded again.
- **The key** is sent as `Authorization: Bearer`. It is kept in the MCP sign-in vault,
  filed under the source id and the address's scheme, host and port, so a new address on
  another host starts without it. The old key goes only after the list is saved, and a
  failed save puts a replaced key back, so it loses nothing. No response, log or audit row holds it.
- **The state** is `mcp-sources.json` in the data home (`mcp_store_sources`): the added
  sources and the ids switched off. It is never written over while it cannot be read. A
  gateway that has not read it yet searches no source, because the file says which ones
  the owner switched off, and reads it again on the next request. One that has read it
  goes on with that list, so a source that was switched off stays off.

`POST /api/mcp/apply` takes a batched payload and applies it in a fixed order:

1. **Uninstalls first.** `_purge_server_config()` removes the entry from
   `~/.kiro/crew/mcp.json`, the Kiro global, every seam-contributed scope, and
   directly from `~/.kiro/agents/kirocrew.json`. That last targeted delete is
   required: the rebuild uses the existing agent file as its merge base, so
   without it the additive merge would resurrect the server. Every step is a
   read-modify-write that no-ops when the entry is already absent, so re-running
   the purge changes nothing.
2. **Kiro Crew's own store**, before any shared file (`_apply_kirocrew_change`). A
   shared entry that the change removes leaves what only it said in
   `~/.kiro/crew/mcp.json` (the **preservation rule**), which is why "I removed it
   from the Kiro global and it came back" is correct behavior. The rebuild lays the
   store's entry over the shared one field by field, so this goes field by field too:
   when no shared entry will launch the server any more (one can hold a tool list and
   nothing else), the store gets every field it
   leaves out, but never an address beside its program or a program beside its
   address. The tools that entry switched off move in any case, and so does its mute
   unless the change sets `kirocrew`. Only the shared entry the rebuild mounts counts,
   which is the first file that holds the server: one further down never applied. If one
   of those stays, it mounts next, so a tool list that the store starts here begins with
   the tools that one switches off. When the store cannot take this (it does not parse,
   cannot be read, or holds the name under several raw keys), no shared file is written.
3. **Scope adds** write the spec into the target scope file, or the pointer to the
   admin's catalog when that is the whole entry. **Scope removes** strip it. Adds go
   first. When a file cannot take one, because no file holds the server any more or the
   name is ambiguous there, the change for that server stops at that file: an add that
   was refused is followed by no removal. The other changes are saved, the answer is
   `409` with `"code": "mcp_change_refused"`, and the page reads the list again.
4. **Per-tool overrides** update `disabledTools` on the entry. A store list
   replaces a provider global's in the rebuild, so a first override starts from
   the list of the entry that is mounted, and stays as `[]` when it empties one.
5. **One rebuild** at the end re-renders the agent file from the new on-disk
   state.

Each change is applied to the one raw config key its row stands for: the row's exact
key, else the single raw key whose alias it is (`npm:@playwright/mcp` for the row
`playwright-mcp`). A name that is the alias of several raw keys is refused with `409`
and `"code": "mcp_server_name_ambiguous"` before any write, by `POST /api/mcp/apply`
(uninstalls included), by `POST /api/mcp/toggle` and by `POST /api/mcp/toggle-tool`.
`POST /api/mcp/probe/{name}` takes the row's name or a raw key some scope file
holds (`rf-t4/slash` probes the row `rf-t4-slash`), and refuses a raw key whose row
folds several raw keys and none under the row's name with the same `409`.
`POST /api/mcp/toggle-tool` writes `disabledTools` onto that key in the Kiro global, so a session also
reads a raw slash key's list under the alias it mounts as
(`session_mcp_disabled_tools`), unless the same file holds the alias or a second raw key
with it, or the Kiro Crew store or a provider global holds the alias as its own key.
When the store or a provider global holds the row's name itself, that entry is the mount
and the raw key mounts beside it as `playwright-mcp-2`, so the route writes the list
under the row's name instead. `POST /api/mcp/toggle` leaves such a raw key as it was
too: a name the store installs (a launch or a registry pointer) is switched in the store, and a name a
provider global declares beside the raw key is refused with `409`
`mcp_server_name_ambiguous`, since a Kiro global stub under the name would sit in front
of the provider's declaration. A store entry that only modifies (`disabledTools` alone)
launches nothing, so the switch goes to the raw key, the server mounted under the name.
The spec sync on an enable copies no raw key into the mount of a name the store
declares. A switch-on of such a name lifts the store's mute and a mute on the one raw
key whose alias it is, since one muted key keeps every server with that alias off; when
several raw keys share the alias and one is muted, it is refused with `409`
`mcp_server_name_ambiguous`. A switch-off mutes a raw key that launches the same server
as the store's entry too: the two mount once, and a mute on one alone would make the
rebuild mount the raw key again as `playwright-mcp-2`. "The same server" is judged in
the form the rebuild compares, each entry emitted as the rebuild emits it (full command
path, `~` and `${HOME}` expanded) and then normalized, so `npx` and `/usr/bin/npx` are
one server. Two entries whose launch (the `STORE_LAUNCH_KEYS` fields) is the same but
whose other fields differ, `disabledTools` aside, are refused with `409`
`mcp_server_name_ambiguous`: the rebuild may carry such fields over (sign-in `scopes`,
`autoApprove`) and mount them once. When such a raw key shares the alias with another raw key, the switch-off is
refused with `409` `mcp_server_name_ambiguous`, since the switch-on of the muted pair
would be refused too.

Per-tool overrides edit that raw key only while it is the server mounted under the
row's name. When the Kiro global or a provider global declares the alias itself
(`playwright-mcp`), that declaration is the mount and the raw key mounts beside it as
`playwright-mcp-2`, so the overrides go on an alias-keyed store entry, which the
rebuild merges onto the declared mount. That entry is seeded from the declaring
scope's own entry, not from the rendered spec, which can still mount the raw key's
program under the alias until the next rebuild. It is not a leftover: from then on
the store declares the alias too, so later switches on that row edit it.

Kiro Crew's always-on servers (`kirocrew-core`, `kirocrew-cron`, `kirocrew-guide`,
`kirocrew-mate`, `kirocrew-computer` while its gate is open, plus edition servers that are
not `opt_in`: the set a fresh spec build emits, `emission_eligible_mcp_servers`) are never turned off or removed. An
`opt_in` set such as `kirocrew-dashboard` or `kirocrew-secrets` is never locked, and a
host whose server set cannot be read locks none, so every route answers as it does without
the lock. An apply change that turns one's `kirocrew` scope off (from on) or
uninstalls one is refused with `409` and `"code": "mcp_server_builtin"` for the
whole batch before any write, as are `POST /api/mcp/toggle` with
`enabled: false`, `POST /api/mcp/remove`, `DELETE /api/mcp/servers/{name}`,
`POST /api/capability/mcp/uninstall`, a `POST /api/mcp/custom` add with
`enable: false` and a registry install under one of those names.
`POST /api/mcp/toggle-all` skips them when it disables. Turning one on, its tool
overrides and its Globals edits are accepted.

An installed app's server (`{app}:{server}`, the key its manifest mints) is never
removed from the list either: `merge_mcp_sources` re-derives every enabled app's
servers from its manifest on each rebuild, and the boot reconcile registers them
again, so a purge was written straight back by the rebuild the apply itself ran and
the row reappeared after the restart (#42615). Ownership
(`_app_owned_mcp_server_apps`) is read from provenance: both writers of app
entries, `merge_mcp_sources` and the app bridge's `_register_mcp_servers`, stamp
each entry they mount with `x-kirocrew-app-source` (`mcp_provenance.SOURCE_KEY`),
whose value is the `{app}:{server}` source key, and the stamp rides to whatever
alias the entry is mounted under. A user's own server never carries it, whatever
its command, url, args or headers, so a global `team-service` and an app's
`team/service` mounted at `team-service-2` with the same url are told apart. The
rewrites the rebuild and the store apply (`command` resolution, `env`,
`disabled`, `disabledTools`, `autoApprove`) leave the stamp in place, so a
server switched off in the store is still owned; the alias dedupe ignores it,
and a copy into the store (`_find_server_spec_anywhere`) drops it. Each rebuild
clears the stamp from every carried-over entry before the app loop stamps the
ones it mounts, so a user's declaration that takes an alias over from an app's
earlier mount is not left stamped. A stamp
counts only while its exact `{app}:{server}` is a declaration of an installed,
enabled app (`_collect_app_mcp_servers(audit=False)`), so a removed or
switched-off app claims nothing, another app's switched-off declaration of the
same name does not unlock this one, and the read writes no audit rows. Until a
rebuild aliases the raw `{app}:@scope/pkg` key the bridge writes, that stamped raw
key answers for `scope-pkg`, the name the list shows, unless another entry holds
that alias; the refusal asks about both the requested name and its alias, the two
spellings the removal would pop. kiro-cli never reads the stamp
(`session_mcp._NATIVE_INERT_KEYS`), so it does not withhold an app server's
per-session identity element. `_app_owned_mcp_servers` reads the agent spec through the hardened
`_read_agent_spec` reader (operation `mcp_app_owned_servers`), so a spec it refuses
(absent, oversize, a sensitive symlink) owns nothing. A spec another process holds
past the read retry (Windows) is not read that way: the reader records it in the
`held` list the refusal passes, and every removal answers `503 mcp_config_busy`
before any write, whichever server it names, until the hold ends. `_app_owned_server_refusal` answers
`409 mcp_server_app_owned`, naming the app in `app`, for an `/api/mcp/apply` change
with `uninstall`, `POST /api/mcp/remove`, `DELETE /api/mcp/servers/{name}` and
`POST /api/capability/mcp/uninstall`, before any write. Switching the server off is
accepted: the store's `disabled: true` on that key is what the rebuild honours, so
that is the control that works, and disabling or uninstalling the app is what
removes the server. The row carries the owning app as `app`
(`_stamp_config_state`), and the MCP Servers tab shows a "From the <app> app" chip
in place of Uninstall.

A server a connection signs in with a stored access token is not added to a shared
config file: the apply answers `409 mcp_server_token_not_shared` before any write,
because its entry names the vault, which only Kiro Crew reads
([connections](../system-specs/modules/connections.md#access-token-instead-of-a-sign-in)).

`POST /api/mcp/toggle` writes `disabled` into the Kiro global `mcp.json` for a
server that file holds or that only another scope (an agent file, a provider
global) holds. A server the Kiro global file does not hold but Kiro Crew's own
store does, such as a custom add, has its flag set in `~/.kiro/crew/mcp.json`
instead, and the Kiro global file is not created or changed; a name that is the
alias of several store keys is refused with the same `409`, a store that does
not parse is refused with `500` and `"code": "config_corrupt"`, and a store that
exists but cannot be read (another program holds it, or no permission) is refused
with `500` and `"code": "config_unreadable"`; the Discover install and the batch
apply answer the same two codes, and the store's bytes stay as they were. A file holding
comments blocks only a toggle that would rewrite it.

A settings file that cannot be written (the disk is full, or the file is read-only)
answers `500` with `"code": "config_write_failed"`. From the batch apply, the custom
add and edit, the Discover install, the sync, `POST /api/mcp/remove`, and `PUT` and `DELETE`
on `/api/mcp/servers/{name}`, `error` names the file (or its folder, when no file could be made there) and the system's own words for the cause, such as
`could not write ~/.kiro/settings/mcp.json (No space left on device)`
(`McpConfigWriteFailed`). An apply stops at that file: `error` lists the changes that
were not saved, and the ones saved before it still go to new sessions.

Each write of a server's `disabled` flag is audited. `POST /api/mcp/toggle` logs one
`mcp_toggle` security event per file it sets the flag in, and `POST /api/mcp/toggle-all`
one `mcp_toggle_all` event per server, each as `<name> file=<path> enabled=<before>-><after>`.
The `mcp_scope_apply` event of `POST /api/mcp/apply` gives each scope's new state and
what its write did, for example `kiro=off(removed)` or `mc=on(noop)`.

Listing and probe rows say why a server is off. `disabledIn` is `"kirocrew"` for a
disable in Kiro Crew's own store, which the Kiro Crew badge plus Apply lifts, and
`"shared"` for a disable in a config this panel does not write, such as the Kiro
global `mcp.json` or a provider global; it is `null` when the row is enabled.
`disabledInFile` names the file to edit when the shared flag is the Kiro-global one.
`disabledReason` is `"invalid"` when the mute comes from a non-boolean `disabled`
value, so the table asks for the value to be repaired rather than toggled.
`disabledToolsShared` lists the tools the Kiro-global file switches off, and they are in
`disabledTools` too. A session adds that file's list to the merged one
(`session_mcp_disabled_tools`), so no change here turns such a tool on: both pages name
the file and offer neither Always allow nor Ask for it.
`builtin` is `true` on a row for one of Kiro Crew's own servers: the table locks
its Kiro Crew switch on and offers no Uninstall. `switchedOffWhileOn` is `true` on a
`"kirocrew"` row that the batch apply switched off while the store did not mute it
and whose store entry still has the launch it had then: the apply records the
entry's launch digest (`project_mcp_approvals.fingerprint`, of the store entry
together with every shared declaration under a key for the row, so an edit in either
file ends the match) in a top-level `x-kirocrew-switched-off` map of
`~/.kiro/crew/mcp.json`, beside `mcpServers` so no rebuild, copy or launch comparison
reads it, never for an installed app's server, and drops it when the server is
switched on or uninstalled.
The table's All on reads it.

`GET /api/mcp` and both `/api/mcp/probe` responses also say when the default
agent does not have a server. After each rebuild that lands the spec,
`mcp_dropped_servers` replaces `mcp-dropped-servers.json` under the data home
with every server that pass left out because its declared command was not found
(name, command, and the reason class `command_not_found`). A server switched off
(`disabled`) in any scope, matched by canonical alias as the listing matches it,
is not a drop: it is not recorded and gets no log WARNING, and its `tools` refs
are kept like any other server whose command did not resolve. Switched back on,
the next rebuild records it. A dropped raw key is
not recorded when its canonical alias survives in the final spec, unless that
entry carries only the rebuild's missing-program mute (`x-kirocrew-missing`,
*Merge order* above): it is still a drop, so the row keeps its note, a session
names it as not found, and the program's return reruns the rebuild. The record is
written immediately after the spec under the same agent-spec lock, so concurrent
rebuilds cannot reorder their reports relative to their spec writes. The log WARNING
for each drop is unchanged. Each response refreshes `agentDropped: {command, reason}`
on the matching row, preferring an exact recorded name before matching aliases
of raw spec keys to canonical row names. A row that is switched off never carries
it, because a toggle runs no rebuild and the record can predate the switch. Cached
notes disappear once the rebuild clears the record. The MCP tab renders the note as a plain line naming the program
and the fix: install it, or put the full path in
the server's command, then restart the gateway from Settings. The record only
reports the rebuild; it never changes what is mounted, and the next rebuild that
finds the program removes it. That rebuild also comes from a default-agent
session start: `ensure_agent_materialized` reruns `rebuild_agent_config` when a
recorded command now resolves on the resolver's search path without the server's
`env.PATH`, so a program that appears on that path after the gateway started is
mounted without a restart. The Node version directories on that path are listed
once per process, so a program under a Node version installed later still needs one.

The same record carries `unused_own`: each edition server name
(`extra_mcp_servers()`) under which one of the user's files declares another
server, which the edition's invocation outranks (steps 2 and 4 above), so the
user's server never starts. `mcp_sources.unused_own_entries` reads it from the
FINAL spec after resolution: when the edition's command does not resolve here,
the fallback runs the user's entry, which is then not reported. Another server
means another program (`_commands_diverged`) or a `url`; the same program with
other `args` is not reported, because the edition's `args` choose its tools. The
file named is the highest-priority one declaring the name (the store, then the
Kiro global, then a provider global), home shown as `~`. Each response stamps
`ownEntryUnused: {file, command}` on that server's row. The MCP tab renders it as
a warning line with the one fix the page can name: give the user's entry a
different name in that file, so both run. Turning the edition's server off so the
user's runs in its place has no control on this page; how to do it is the
edition's to document. The row is matched through `mcp_server_alias`, as
`agentDropped` is, because a `/` name is recorded under its source key and listed
under its alias. `kirocrew doctor` prints the same advisory line per entry in its
MCP Tools section. A `url` is cut to its scheme and host (`asset_downloader.redact_url`)
where the record is stored (`mcp_dropped_servers._shown_command`), because both
`GET /api/mcp` and doctor output, which gets pasted into bug reports, show it as
stored. It changes no precedence.

The same record reaches the session and `kirocrew doctor`. A session on the default agent or `kirocrew-worker` (which mirrors its `mcpServers`) reads it with its spec snapshot (`acp.mcp_prune.spec_dropped_servers`) and records each dropped server as failed on its MCP report, with a reason that names the command and the fix, exactly as the array prune records the servers it leaves out. An `AcpClient` session reads it at spawn and records it on every attempt's report. A session on the shared `AcpRuntime` (kiro, KAS and codex chats, `ACP_BACKENDS_ACP_RUNTIME`, and a chat that shares the runtime) reads it in the off-loop hop that builds its array (`_pooled_session_servers_and_ref_spec`, or a mirrored host's `_mirrored_session_mcp`) and records it with the prune's servers when its report opens, on `session/new`, a late-adopted start and a resume alike. A new chat session then shows one warn notice naming every server Crew left out (these, the array prune's, and pi's registration refusals), each with its own reason (`dashboard/chat_turn/mcp_session._notice_crew_left_out_mcp`), and doctor prints one `mcp servers` row per recorded drop and counts it as an issue, as the settings assistant's `agent_spec_dead_paths` probe lists it. All three readers leave out a server some scope now switches off (`mcp_cleanup.mcp_scope_muted_aliases`), as the MCP tab leaves out its note: a toggle runs no rebuild, so the record can predate the switch, and a `kirocrew-worker` session starts without rebuilding the default agent.

A scheduled job's MCP check (`cron_service/mcp_check.py`) reads the record too: a server a job's runs called that the record names is reported as `program not found` on the job's Schedule row, in the `cron_update` answer (a new job has no runs yet, so `cron_add` names nothing) and in the bell note after an update ("MCP server check" in [learn-cron-dashboard](../system-specs/modules/learn-cron-dashboard.md)).

No scope metadata is persisted. Apply does one-shot edits and forgets; state is
re-read from disk on the next page load, so external edits (`kiro-cli mcp
remove`, hand-edits) are picked up naturally.

The default agent's spec follows those edits at its next session start. Nothing
watches the MCP config files, so each completed `rebuild_agent_config` keeps, in
the process that ran it, the path and SHA-256 of every file it merged, taken
before the merge reads them (`mcp_sources.sources_fingerprint`: the Kiro global
`mcp.json`, each provider global, the `~/.kiro/crew/mcp.json` store).
`ensure_agent_materialized` reruns the rebuild before a default-agent session
when one of those files no longer matches. A file the merge got no answer from,
though it has one right after (another program held it, or it read as cut short
for that moment), is kept as no file's digest, so the next session start rebuilds
once; a file with no answer to give (malformed, say) keeps its own. The digest
(`agent_spec_format.mcp_file_digest`) leaves out the value of a per-launch env
nonce (`agent_spec_format.volatile_env_keys()`): a launcher that re-stamps one
into such a file on every launch has not edited it, so no session start and no
poll of the MCP declaration watch, which takes the same digest, rebuilds for
it. The key itself, every other `env` value and the rest of the file still
count. The launch digest the watch keeps per declared stdio server
(`mcp_gateway.folder_use._launch_digest`, compared through
`auto_share.changed_launch_names` and `edited_launch_names`) leaves that value
out too, through the same helper, so a re-stamped nonce in an agent spec is not
a changed launch and restarts no broker. A server added to
`~/.kiro/settings/mcp.json` by hand or with `kiro-cli mcp add` while the gateway
runs therefore reaches the next new chat without a sync or a restart; on KAS the
projection would otherwise exclude it, because a stale spec does not declare it.
A process that has not completed a rebuild has nothing to compare and keeps the
spec on disk. A session already running, or a warm-pool process started before
the edit, keeps the servers it was started with.

Apply does **not** restart sessions. An open chat whose session applies an MCP
change live gets the new set at its next turn: KAS and Strands sessions are marked
once the spec is rewritten (see *Live reconcile* below), and kiro-cli reconciles its
own file. Any other session takes the change at the next session spawn; the
Connections page header's Apply & Restart calls `POST /api/sessions/restart`
to drain the warm pool of pre-spawned processes carrying the old config, so a
freshly installed server is mounted on the next session rather than the one
after it. The response carries `mcp_sync_ok`, and `RestartButton` READS it: a
reconcile that failed is reported in the danger tint instead of the usual
"sessions restarted, config applied". Honesty that lives only in a JSON body no
user sees is not honesty — the sessions did restart, but against a config that
may not match the sources, and that is the one thing the caller needs told.

A shared (stubbed) server's launch and env are fixed when the MCP gateway broker
starts, so the same route also restarts the broker (a running one, or one that
failed to start) before it resets the sessions: the same stop-then-start as the
sharing switch, on the set the broker already serves. The rewriter then re-reads
the synced specs, writes fresh overlays and env sidecars, and the new daemon
starts each backend with the saved env. That pass records each changed launch it
admits, as any broker start does, and lists one it refuses for review under MCP
Servers > Sharing. Only the owner's dashboard restarts the broker, as the
sharing switch requires; an app token or an internal caller relaunches the chats
only. The response carries `mcp_broker_restarted` (`null` when no shared server
is served or no broker can run here, or for a caller other than the owner's
dashboard; `false` for a broker that failed to start, which the press starts
again; `true` only when the new daemon runs and answers a ping, while each
backend still spawns on its first use and a failed launch reports on that tool
call) and, when it is `false`, `mcp_not_restarted` (the shared servers, none of
whose restart can be confirmed); `RestartButton` names them in the danger tint,
in one sentence with a failed MCP sync, and leaves the names out when the list
is empty. The route answers only once the background relaunch is done, so the
button reads "Restarting…" until then.

### A command inside the desktop app's runtime

The universal macOS app keeps its runtime in `backend-dist/kirocrew-backend-arm64`
(or `-x64`), and it updates onto its host's single-arch build, which keeps it in
`backend-dist/kirocrew-backend`. A server saved with the app's own `python3.12` by
absolute path then names a removed file. `platform_compat.current_bundle_command`
(the rule is in `moved_bundle_command`, which an MCP helper loads only for a missing
absolute path and a gateway loads early, in `late_imports`)
answers the same file in the running runtime, only when the saved path is missing, it
sits in a runtime directory of this app's `backend-dist` (the names in `served_dist`,
the directory compared by file identity), and the running runtime holds an executable
at the same relative path; every other command comes back unchanged. The saved line
(`mcp.json`, `additions.json`) is not rewritten, so each reader of it applies the rule,
after expanding the home and login names a saved command may use (`${HOME}/...`;
`env.spec_launch_command` does both):

- the command step the spec rebuild and the change-card checks share
  (`mcp_sources._resolve_spec_command`), so a card that kept the saved line still
  matches the launch it approves, and the merge of a per-template addition;
- the test that a rendered alias is its store entry's server (`mcp_sources._same_launch`),
  on both sides, so the first rebuild after the update keeps the alias and its grants;
- the `mcp_servers` policy (`mcp_server_policy.server_items`), which judges the file that
  starts: a rule that names only the removed path does not admit its replacement;
- the MCP page's probe, with its per-process lock (`same_process_lock`) and the binary
  fingerprint of a shareability measurement (`evaluate.identity_for`);
- the page's comparison of `mcp.json` with the agent spec, so a followed command does
  not read as out of sync.

### Per-template MCP additions

A server the user approves for an agent template on a change card is recorded in
`template-mcp-additions/additions.json` under the data home
(`src/kiro_crew/template_mcp_additions.py`): owner-only, every write atomic, every
read-modify-write under its own lock. It is kept outside every spec file because a
spec is not where it would survive: the conductor installers rebuild their map to
exactly the Crew servers on every pass, and a third-party installer may rewrite its
own spec. One record keyed by template name.

- **Mount-only for the default agent and the worker.** `kirocrew.json` holds every
  server installed through the MCP page, whose add also approves every tool, and
  `kirocrew-worker` mirrors it. So the record takes a default-agent addition only
  with `mount_only: true`, under `kirocrew`, and refuses a plain one and any
  addition under the worker (`DEFAULT_TEMPLATES`, `DEFAULT_REASON`); a hand-edited
  default entry without the flag is skipped on read. The rebuild merges it with
  `reconcile_default_spec` (stamp, Undo removal) and `sync_shared_server_refs`
  withholds its bare grant (see *Asking for an MCP server mid-chat*). A Bot's own service templates are refused
  (`CREWMATE_REASON`): a Bot's servers change through its own capabilities.
  Every other template Kiro Crew writes (`agent_files.OWNED_KIRO_AGENT_FILES`: the
  heartbeat, which copies a fixed server list, and the background agents) is refused
  with `BUILT_IN_REASON`. A refused template is never merged, even from a
  hand-edited record.
- **No launch line from the agent.** An entry is the gateway-resolved server entry
  (`command`/`args`/`env` or `url`/`headers`, `type`, `timeout`) plus who approved it,
  when, and the card id. The caller builds the entry; the record only stores it.
  For a managed server (such as the Settings sets) the merge launches the current
  invocation instead of the stored one (`with_managed_launch`): the stored line names
  the installed version's runtime, which an upgrade removes. Any other server saved
  with the desktop app's own runtime (its bundled `python3.12`, say) follows a
  renamed runtime directory the same way: see
  [A command inside the desktop app's runtime](#a-command-inside-the-desktop-apps-runtime).
- **No trust.** `autoApprove`, `allowedTools` and every key outside `ENTRY_KEYS` are
  refused on write and skipped on read. A merge adds the server and its `@server`
  mount in `tools`, never a grant, so its tools prompt until the user grants them
  separately and every grant still passes `_filter_auto_approve` (POLICY ∩ PROFILE
  unchanged).
- **One merge, ADD-only.** `merge_into` / `merge_into_spec` is the only path: a name
  the template already declares keeps its own entry. The exception is an entry that
  declares no transport, only a restriction (a checkout's or the dashboard's
  switch-off keys, `RESTRICTION_KEYS`): the approved entry is its launch and the
  restriction is layered on top, so it narrows the server instead of withholding it. It runs in the conductor
  installers, right after `_conductor_mcp_servers` (the deprecated
  `kirocrew-ledger-conductor` alias reads and writes its successor's record), and at
  spawn for every template Kiro Crew does not write (`merge_at_spawn`, never written
  to the file): in every branch of the KAS read (user level, Bot folder, project
  checkout after its key filter, keeping only its switch-off keys for an approved
  server, a bound app agent's attended session) and in the array hosts' read. An app's
  unattended task runs only what the app declared, so its session gets none
  (`agent_launch.read_bound_app_spec`).
- **Where it reaches.** A conductor is supported on every backend that runs a spec's
  servers (`agent_sdk.drivers.acp.backend_delivers_spec_servers`) and refused with
  `NO_SPEC_SERVERS_REASON` on one that does not. A template Kiro
  Crew does not write is reached at spawn only on
  `ACP_BACKENDS_TEMPLATE_ADDITIONS_AT_SPAWN` (KAS, claude, codex). kiro-cli loads such
  a template from its own file with no per-session channel, and Crew never writes a
  spec it does not own, so `addition_support(template, backend)` answers unsupported
  there with `UNSUPPORTED_REASON` and the card refuses.
- **Reach and removal.** `addition_reach` names every template one addition reaches
  (the goal conductor and its deprecated alias share one record; a refused template
  answers `()`). `remove_addition(..., card_id=...)` takes away only that card's
  approval. `kirocrew doctor` lists each template's additions.
- **Applying it.** The record adds no reload path. After a write, the caller
  rebuilds the specs and applies the change to running sessions through the gate
  below (`live_sessions_apply_mcp_live`); a session that cannot apply it live picks it
  up on the next session.

### A Bot's servers over the Crew API

`/v1/crew/owner/bots/{slug}/mcp-servers` (`dashboard/crew_api_owner_bot_mcp.py`) lets the
machine owner list, read, add, change and remove the servers of a Bot's own agent file
(`mates/agents/<id>.json`) with no dashboard. It reads through the service behind the
Bot's Capabilities page and writes through that page's save.

- **A write** (`dashboard/crew_api_owner_bot_mcp_write.py`) is turned into the page's own
  operations and saved by `handlers.agent_capabilities.save_capabilities`, which the page's
  `PUT` calls too. It writes the Bot's agent file and the record of approvals taken back,
  never `mcp.json`. An add or a change writes its `requested` audit row first and is not
  made when that row cannot be written. A removal is made either way, also while the log
  cannot start (`audit_gated(required=False)`). The two reads answer then too, because a
  removal sends the `revision` they give. So a broken log never keeps a program running.
- **When it takes effect.** The answer waits for the reload of the Bot's idle workers
  (`crewmate_worker_running.still_on_old_file`, at most `RELOAD_WAIT_SECS`) and counts in
  `pending_workers` those that still hold the session they had at the save. A removal
  says `stopped` only when the process tree of every worker that ran at the save is confirmed
  dead (`crewmate_worker_running.all_ended`) and the gateway does not share the server, whose
  own process ends after `mcp_gateway.idle_timeout_secs`; otherwise it is a 202.

- **Who gets the server.** The Bot's worker sessions (`kirocrew-mate-worker`). The Bot's
  own chat runs `kirocrew-mate-conductor` and does not get it, and neither does a
  `POST /v1/responses` turn that names the Bot.
- **Values.** A read never gives back the value of an environment variable or a header,
  only whether it is set and where it is kept (`stored_in`): in the vault (`vault`), in
  the Bot's file (`agent_file`), or, for a server an enabled app brought, in the app's
  registration (`app_registration`), since the worker starts that server as the app
  registers it and editing the file would not change the value. A client treats a value
  it does not know as an unknown source.
- **A bad file.** The shown fields of every server in the Bot's file are checked, and
  `autoApprove` must be a list of tool names. One wrong type makes the whole file 409
  `invalid_spec`. A field no read shows (`_meta`, `timeout`, `disabledTools`) is not
  looked at. A file the safe read refuses (a link, broken or not, a hard link, a file
  over the size limit) or one that is not an agent is the same 409. A disk that fails the
  read (no permission, an I/O error, a Windows link that could not be read, a file that
  was seen and then was gone) is 503 `capabilities_unavailable`, and so is an unreadable
  worker template, whose message says the Bot's own file is not at fault. The answer
  comes from one read: nothing opens the file again to guess why. The gates that answer
  before routing (the sign-in lock, the prune hold) match the path as sent, so a server
  name holding `%2F` still gets the contract's error body.
- **Which file is read.** `mate_capabilities._load_spec` judges the file it opened, not
  only the name. It has to be the same file as the one at the Bot's name, by identity and
  not by spelling, and a link at the name is refused, so a link put there after the checks
  is never read. Every caller of `_load_spec` gets this.
- **An app's registration.** The app wrote it, so a wrong type there does not refuse the
  Bot's file. The whole registration is masked first. The row then shows what the launch
  starts, from the launch's own reader (`acp.session_mcp.acp_server_element`, through
  `agent_sdk.agent_specs.started_server`): arguments that are not a list read as `[]`, and
  an `env` that is not a map as `{}`. A `command` that is not text shows no launch line,
  and neither does a list of arguments that holds anything but text: the launch starts
  such an argument as its JSON text, where a credential cannot be told from the rest.
- **Deadline.** Both routes run their read on the Capabilities page's pool
  (`handlers/_bounded_read.py`), so a drive that hangs is answered 503
  `capabilities_unavailable` and holds no thread the rest of the gateway shares.
- **Status.** `disabled`, or `not_checked`: no route tries a server, so an answer never
  says that one works, nor why one does not start.

### Live reconcile: when no restart is needed at all

kiro-cli 2.10.0+ watches `~/.kiro/agents` and `mcp.json` and reconciles a
RUNNING session against an edit: only the changed servers restart, the
conversation is kept, and the change applies at the next turn boundary. That
makes the restart above redundant on that harness — it exists only to make
kiro-cli re-read a file it already watches. `kiro_crew/mcp_hot_reload.py` owns
the gate, and it is keyed to the processes actually running, never to the
binary on disk: every live provider — the registered sessions plus the warm
pool the reset would drain — must declare `LLMProvider.mcp_config_hot_reload`
as a literal `True` (default `False`, harness-parity H14). `AcpProvider`
answers it from membership in `ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD` (kiro-cli
only — KAS gets its servers injected on `session/new` and applies a change by
re-injection, below; claude reads no agent file) AND the `agentInfo.version` its own process reported at `initialize`
being at or above `MCP_HOT_RELOAD_MIN_KIRO_CLI_VERSION`. That floor is
2.21.0 — the release the reconcile semantics were observed on — not 2.10.0,
where the watcher first shipped: a release in between keeps the always-correct
reset until it is verified, because granting the skip to one that reconciles
differently fails invisibly, and lowering the floor later is one line. The
handshake version
is what each process runs; after an in-place kiro-cli upgrade the file on disk
is newer than every process spawned before it, so probing the file would answer
for a version nothing is running. The gate fails CLOSED: one provider that has
not handshaked, is below the floor, sits on another harness, or has not
declared the capability at all resets every session. `POST
/api/mcp/sync` consults it and, when it holds, touches no session —
`sessions_reset: 0` is the observable outcome. With no live process at all
there is nothing a reset could reach, so the answer is also to skip.
`POST /api/sessions/restart` stays the unconditional manual path.

KAS satisfies the same gate by a SECOND mechanism, its own membership
(`ACP_BACKENDS_MCP_WIRE_REINJECT`, declared as `LLMProvider.mcp_config_wire_reinject`
by `AcpSessionProvider`, read through `AcpProvider`): nothing in that engine
watches a file, because its servers travel inside the projected agent
(`_meta.kiro.customAgents`), and the engine registers a session's batch exactly
once -- a `session/set_mode` re-sent with a new batch is answered `{}` and
ignored, and a `session/load` of a session the engine still holds is ignored the
same way. What it does take is `session/close` on the resident session,
`session/load` of the SAME session id carrying the new batch, then
`session/set_mode`: the engine replays the conversation it kept, the
`_kiro/tools/didChange` after the activation lists the added server's tools (and
no longer lists a withdrawn one's), and the model's next turn reaches the new tool
while recalling the earlier turns. Measured on KAS 0.66.62 behind kiro-cli 2.34.0:
`test/fixtures/acp_frames/kas/mcp-live-apply-live.jsonl` (an added server, with
the refused re-injection in the same session) and `mcp-live-remove-live.jsonl` (a
withdrawn one). The bundle route runs the same engine over the same wire. So the
gate is `live_sessions_apply_mcp_live` -- every live provider hot-reloads OR
re-injects -- and `_mcp_hot_reload_active` MARKS each re-injecting
provider (`mark_mcp_config_changed`, a flag, never on the wire) in the same call,
also when the answer is a reset: that one leaves a session alone while its turn or
background job runs. The provider applies the mark at its next turn boundary,
under the shared-turn claim and before the prompt
(`acp/session_provider_mcp_reinject.py`): `AcpRuntime.evict_session` (the
standard `session/close`, which keeps the stored record -- unlike KAS's own
teardown verb `_kiro/session/delete`, which removes it), then
`AcpRuntime.load_session` on the same id, which re-reads the spec, re-projects
the batch, re-declares the broker stubs, hoists the managed servers and activates
the mode with every guard the first load had. The new handle replaces the
provider's first, and a pinned model is re-applied last, as `new_conversation`
does -- a cancel during that round trip leaves a usable session on the engine's
restored model. The mark is
consumed before the first await and never cleared after one, so a Settings write
that lands while the load runs marks the provider again and that mark survives
the apply: the next boundary re-loads from the spec as it is then. Never
mid-turn: a close on a running prompt would cut it, so a mark landing during a
turn waits for the next one. The load runs inside
`AcpRuntime.keep_record_on_teardown`: every failure arm of `load_session` (an
activation refusal, a stale spec, a timed-out `set_mode`) ends the session
through `terminate_session`, whose KAS verb `_kiro/session/delete` removes the
stored record -- the conversation the apply exists to keep -- and inside the
scope that call is the record-keeping `evict_session` instead. A load that KAS answers `A close is in progress` (the close's
own 5 s request budget can end before the close does) is sent again, but only
after this apply sent the close (`_load_after_the_close`). That retry has the
start path's bound for a held session lock: `_RESUME_MAX_ATTEMPTS` (4) tries
with a doubling backoff from `_RESUME_BACKOFF_BASE_S` (1 s), and
`providers/acp_runtime_start.py` lists the same text as a transient lock marker.
A load that still fails takes one of two arms. When nothing was closed yet (the
compose raised before the close), the new set is not known, so nothing shows
the change only adds servers: the mark is restored and the turn is refused with
the restart remedy, so the next boundary retries. Running the turn on the old
set could call a server or tool the change turned off. When
the session was already closed, the mark is not set again, and an `AcpError`
marked `session_unknown` hands the chat to the turn's lost-session recovery,
which starts it again from the spec. A load that timed out there is recorded
(`take_load_timed_out`): the chat's next start on KAS
(`_load_session_with_retry`) skips the native load and opens a fresh session
with Kiro Crew history replay. A close of an id the host does not hold is an
error the evict ignores, which is what makes a half-done apply converge. The close drops the
engine's last hold on each of the session's MCP connections, so every server the
session has restarts, and most marks change nothing the session carries (an app
update that rewrites an identical entry, a server toggled on another agent). So
each start records on its handle a digest of the MCP set its request carried
(`acp/mcp_projection_fingerprint.py`: the request's session-level `mcpServers`
and its `_meta.kiro.customAgents`, plus the Crew-side state only a sent load
applies: the projection before its Crew-only keys are stripped, the agent spec,
the confidential clients' secrets by their secret-free digests, the vault
identity and the member mount, and through the projection's settings stamp a
digest of the mcp.json entries KAS reads itself on load; the per-session stub token and the stub start
priority are normalized out, since both differ on every start without changing
what a server runs, and with the Runtime Fabric on so is the composition's own
HTTP grant token, whose grant a declined load revokes through
`revoke_on_failed_start`; the grant's `servers`, each front-served stub's argv that
no HTTP element shows, are digested in its place, and a session whose grant the
gateway no longer records under its stub token, `http_session.grant_lost`, loads
whatever the digest says and waits for no job). The apply composes its load first and hands `load_session`
a `before_send` hook: an equal digest sends nothing, closes nothing and spends the
mark (the composition's launch-snapshot holds pass to the kept handle and its
stub claim is pushed again); a different one clears the old handle's digest,
evicts the session and sends the load, and from then on the hook sends on every
call, a fallback retry's recompose included. A handle with no recorded digest is evicted before the load, as it always
was. The close also stops every background job the session runs, so one kind of
difference waits for a job (`provider_jobs_held`: it runs, its wake may still come,
or the turn it started is unread): a set that only adds servers the session does not
have (`only_adds_servers`; with the Runtime Fabric on, a server the session's spec
switched off counts as one it does not have, and the front's servers are compared too,
`acp/mcp_projection_fabric.py`). That turn runs on the set the session has and the mark is
set again, so the first turn after the job applies it. Every other difference is
applied at once and ends the job: a server removed, switched off or edited, a tool
switched off, an approval changed, another credential, or anything the comparison
does not know. Comparing the whole of both carriers rather than a list of fields means a
field the digest does not know about makes it differ and reloads the session. The warm pool is marked too: a pre-spawned KAS session applies the
change at its first turn rather than being drained -- and a fill IN FLIGHT,
whose provider sits between its `start()` and its enqueue in neither snapshot,
is reached through `SessionManager.mark_mcp_config_changed`, a generation
fence the gate bumps in the same call and the fill loop compares across its
start, marking that provider at its enqueue re-check. One that cannot apply the
change live (Claude Code) is discarded there instead, and the fill starts another.

The MCP Servers writes that never reset a session mark the same way, through the
same helper (`mcp_hot_reload.mark_sessions_for_mcp_change`): Apply, the server and
per-tool switches, switch-all, remove, `PUT`/`DELETE /api/mcp/servers/{name}`, a
custom add or edit, a capability-manager install or uninstall
(`/api/capability/mcp/install` and `/uninstall`, and discovery's
`provider=capability` install), and an owner server's first Crew sign-in. Each calls it once its
write has landed and before it answers, best effort (`_mark_live_sessions`): every
open and pre-warmed session that applies a change at its next turn is marked, the
pool fence is bumped, and the gateway logs `MCP config changed: N live session(s)
will apply it at their next turn`. An Apply whose spec was not rewritten marks
nothing. So switching a server on or off on the MCP Servers tab reaches an open KAS
chat at its next message, conversation kept. A kiro-cli session picks the file
change up itself; a session that does neither keeps the servers it started with
until it is restarted, because these routes reset nothing.

Strands satisfies the gate by a THIRD mechanism, its own membership
(`ACP_BACKENDS_MCP_RELAUNCH_RELOAD`, declared as
`LLMProvider.mcp_config_relaunch_reload` by `AcpProvider` for its direct
`AcpClient`). The Strands CLI reads its servers once, from the `--mcp-config`
file the adapter writes at each spawn, so a running process cannot take a new
one. Crew relaunches it instead: at the session's next turn boundary, before the
prompt and never while a turn holds the lock, the marked client is replaced
through the disposed-session path (`acp/relaunch_reload.py`): the old process is
killed, the new one launches with a freshly written `--mcp-config`, and
`session/load` of the same id brings the conversation back. Measured on Strands
CLI 0.7.0: `test/fixtures/acp_frames/strands/mcp-relaunch-add-live.jsonl` (an
added server's tool offered and called, the earlier turns kept) and
`mcp-relaunch-remove-live.jsonl` (a withdrawn server's tool no longer offered).
The launch clears the mark right before it reads the spec, so a client still
starting needs no second relaunch, and a mark set after that read survives. A
failed relaunch, or one whose replacement opened a different session, refuses
that turn and leaves the load owed on that client, so no turn runs in a
conversation the chat never had. A spawn refusal that names its own remedy, or a
process that died, reaches the turn unchanged. Any other refusal is marked
`session_unknown`, so the turn's lost-session recovery (`llm_helpers.acp_error_is_session_not_found`)
starts the chat again on a fresh client, as a KAS reload that fails after its
close does: the fresh process reads the MCP set as it is now and loads the saved
id, and when that load fails too it opens a new session and the turn carries the
chat's history.

The skip is inferred from that declaration, not observed: kiro-cli's
`_kiro.dev/mcp/server_initialized` notification is the signal that a reconcile
actually spawned the server, and the gate does not yet consult it. A watcher
that fails at runtime therefore reads as success with nothing red; the
troubleshooting entry below and the manual restart are the recovery, and
confirmation-based hardening is a named follow-up.

What the reconcile keys on shapes what the dashboard writes. An added, removed,
or edited `mcpServers` entry is acted on; `disabled: true` stops the server's
process and `disabledTools` hides a tool. A `@server` ref ADDED to `tools` is
honoured from the next turn — so the sync's write order (entry, then ref) is
fine. But a ref REMOVED while the server keeps running leaves its tools mounted,
so dropping the ref is not a disable. The dashboard's disable path
(`_sync_mcp_to_agent`, single and batch) therefore writes `disabled: true` onto
the agent-file entry as well as removing the ref from `tools` and the ref and every per-tool `@server/tool` grant from `allowedTools` (`mcp_utils.without_mcp_refs`; the `/` boundary keeps a prefix-sharing `@serverx`), and the enable path lifts it.
The `disabled` in the kiro-global file cannot stand in: `includeMcpJson` is
pinned false, so kiro-cli never reads that file. The marker also helps a cold
session — a disabled server is no longer spawned only to sit unmounted.

A probe that FAILS after the sanitizer stripped a declared env key names the key
in its error (`_note_denied_env`). The sanitizer's own WARNING goes to the
gateway log, which is not where someone staring at a red badge is looking: a
Python server configured through `env.PYTHONPATH` fails the probe while working
in a session, and unexplained that reads as a probe bug rather than the
launcher boundary it is.

### Managed servers that follow kirocrew-core

When `kirocrew-core` is in the stub set, Kiro Crew's other caller-aware managed
servers join it (`config.integration_sections.MANAGED_STUB_FOLLOWERS`), so each
is one shared backend instead of one process per session. They already need no
launch approval (managed launch), get the per-session token from gatewayd, and
consume the injected caller block. `kirocrew-cron` is one of them: it keeps no
per-session state in its process and reads the caller, and the caller's channel,
from that block on every call. `kirocrew-computer` stays out (tenant-nonce
gated), and so does the opt-in, credential-bearing `kirocrew-secrets` (outside
what this layer was measured on).
Joining the stub set mounts nothing: only
servers a spec already declares are wrapped. An operator can turn any one off in
MCP Management; that choice is stored as an override and survives later
`kirocrew-core` toggles.

### With the Runtime Fabric off

Kiro Crew's own servers are stubbed by default, served over the loopback HTTP front
on KAS, and a person's servers are scoped per session, the stdio ones launched lazily, only
with the Runtime Fabric feature preview on (`edition_locks.runtime_fabric_on`, frozen at
gateway start). With it off each is main's:

- the stub set is the roster and the operator's overrides
  (`config.integration_sections._resolve_stub_base`). A config load takes the one
  value of its gateway (`runtime_fabric_on(document)`: `KIROCREW_RUNTIME_FABRIC` when
  present, the document only before the freeze). `kirocrew gateway` drops an inherited
  variable before its first config load (`cli.main`), so that load reads the stored
  switch and the freeze is the only setter. The dataclass default is `[]`;
- `crew_placement.crew_spec_side` is empty, so no session keeps Kiro Crew's servers
  in its spec;
- no HTTP listener is handed to gatewayd and every stub stays a stub;
- gatewayd and its manager run main's lines: a forwarded `tools/call` carries no
  `origin` in its caller block and never waits for its server's tool list, the
  binding, folder and claim tables evict as main
  does with main's log lines, the manager waits main's 20 s after SIGTERM, the
  footprint walks `/proc` fresh, every wait uses `select`, the backend record is
  written in place, and the daemon loads no HTTP front, per-chat copy or `live_bound`
  module. Each fabric half sits behind one switch read in the main function
  (`identity_fabric`, `claim_fabric`, `gatewayd_fabric`, `first_list_fabric`);
  `test_mcp_gateway_fabric_off.py` and, for the tool list,
  `test_mcp_first_list_fabric.py` pin main's answers;
- `kas_mcp_list_ask.scoped_current` returns the declarations as written (no
  `KIROCREW_MCP_SESSION_SCOPE`, no lazy launcher), and a `KIROCREW_MCP_LAZY` opt-out
  adds no env entry;
- a dispatched worker, sub-agent or step keeps every server: no default selection
  (`worker_mcp_selection.takes_default`, `automated_mcp_scope.start_default`), a named
  `mcp_servers` reaching a route is ignored (spawn, session_create, the task runner) and
  a workflow step's `ctx.agent(mcp_servers=...)` raises main's `TypeError`, and the gate's
  `mcp-not-given` row refuses nothing; `mcp_selection`, `mcp_granted`, `mcp_granted_for` and `mcp_bare`
  are baggage off: carried and stored exactly as found (a record an on run wrote keeps
  them, whatever process of this build rewrites it), never cleared, dropped or chosen,
  and no off write touches the generation mark beside them. Only the
  readers ignore them (`worker_mcp_selection.selection_of`, `bare_of`, `starter_scope`,
  `starter_ceiling`, and `ExecutionContext.__eq__`, which compares the other fields), and
  main ignores the unknown keys; a durable vouch file is withdrawn by its off form too
  (`_durable_vouch._off_form`);
- a conductor's `[WORKER MCP]` block is main's (`context_assembly.worker_mcp`, the
  `_off_*` functions): the worker's callable servers less Kiro Crew's own, no word about
  `mcp_servers`, and no "not given" block for any session;
- every tool list is main's, byte for byte. Each server reads the switch where it
  builds the list, on every `tools/list`: the `mcp_servers` argument of `spawn_run`,
  `spawn_continue`, `spawn_sub_agents` and `task_run` and the sentences naming it there
  and on `workflow_run` (`spawn_parts/schemas.py`, `control_parts/schemas.py`,
  `catalog/workflows.py`); `session_create`'s `mcp_servers`, `work_dispatch`'s
  `mcp_servers`, `items` and `retry_unbound` and its batch sentence, and the
  `work_grant_mcp` tool (`fabric_fields_on.listed`);
  `work_ledger_read`'s `summary`, `limit` and `after`, `accept_eval`'s `settle` and
  `close_workers`, their two sentences, and `concurrency_cap`'s bound, 32 off and
  1,000,000 on (`fabric_fields_on.listed`, called from `mcp_work_tool_list`). Off, every description is main's
  text; on, the descriptions of `work_ledger_read`, its `compact`, `accept_eval`, its
  `items` and `work_dispatch` are the trunk's whole text (`fabric_texts.ON_TEXTS`,
  chosen by `fabric_texts.text`), not main's with sentences appended. The argument validators are built at import with these
  names, and `validate_tool_args` narrows Crew's own registered schema of each tool per
  call (`kiro_crew.fabric_fields.narrowed`): off, every one is refused as an unknown
  field in main's words, accepted fields included, and `work_ledger_record` bounds
  `concurrency_cap` at main's 32. An app tool's schema is never narrowed, whatever its
  name. `work_grant_mcp` is an unknown tool off (`fabric_fields.tool_off`). The three
  fabric-only gateway routes, `POST /api/work-ledger/dispatch`,
  `POST /api/work-ledger/grant-mcp` and `POST /api/agent-ask/watch`, are registered only
  with the switch on (`server_runtime/mcp_routes.py`), so off a caller gets what main
  answers for a path it does not have; the record route takes the `settle` action only with
  the switch on, and off it refuses that body, and the work-ledger read a `batch` query
  key, as an unknown field, as main does.
- a tool server's loop is main's: off it does not offload (the loop reads the switch once
  when it starts, `mcp_shared_dispatch._run_stdio_dispatch_loop`, and builds the fabric's
  `mcp_shared_dispatch_fabric.LoopFabric` only on), so every call runs in turn
  on the one tool thread, every `tools/list` is answered on the read loop, no ask watch is
  built, the parked table refuses the 65th parked call, main's bound of 64, and a busy
  tool thread queues main's 32 calls and answers "Server busy" from the 33rd, each with
  main's busy error (a lower patched bound still holds). On, the trunk's offload, list
  pool, ask watch and the fabric's bounds (`mcp_shared_calls_fabric`:
  `FABRIC_DEFERRED_PARKED_MAX` 16,384 and `FABRIC_PENDING_CALLS_MAX` 65,536) apply,
  and the queue and the table together hold at most
  `mcp_shared_dispatch_fabric.FABRIC_HELD_ARGS_BYTES_MAX` (two 64 MiB frames, 128 MiB) of
  wire bytes: each frame's length as it was read, carried on the request, then its
  pending record, then the parked call (`LoopFabric._sized_read`, `note_pending`,
  `wrap_call`), with no table beside them and no walk of the parsed value. A call past it
  gets the busy refusal its count bound gives. That is not resident memory: Python holds
  about 27 times the wire bytes for container-dense arguments (measured 27.1), about
  3.4 GB at the bound. Two limits stay. Each admission sums the parked table (O(parked),
  about 1.6 ms a sum at 16,383 parked: one sum for a call parked at once, two for one
  that waited in the queue, three when it met the queue's cap), because a parked call
  leaves that table at many places in main's loop and no one place could keep a running
  total. And a frame read before the loop exists (`relay_before_boot`, the early pump)
  has no size and counts 0: on POSIX that is one carried request, up to one 64 MiB frame
  per backend start; on Windows up to 66 frames (the one carried request, 64 queued in
  the pump and one in hand). An
  `accept_eval` over the caller's own ledger is main's too: one read of the whole board
  and one inline evaluation (`mcp_work._accept_eval`), no `left`; on, it reads with
  `events=0` and is a parked call (`mcp_work_eval`) that evaluates for at most
  `CALL_BUDGET_SECS` (120 s) per call and always answers `left` (with `not_evaluated` when
  it stopped early).
  With `settle` the checks run first and their verdicts go to the record route in one
  write (`action=settle`, at most `SETTLE_ROWS`, 200, in one), which the gateway makes
  under one hold of the board's lock
  ([session-work-ledger](../system-specs/modules/session-work-ledger.md)). Each row names
  the bar it was judged against and the `done` report it was judged for (`judged_report`,
  `ledger_writes_fabric.report_identity` of that report): the store refuses the row under
  the item lock once either was replaced, so an item whose worker withdrew its `done`
  during the check stays open, and the other rows settle. A `done` sent again after a
  lost reply replaces nothing.
  A settle write is posted once per request id (`mcp_work_once.post_once`); when its reply
  stays lost its rows are listed under `write_unknown`, never `write_failed`, since the
  items may be closed.
  A check is ended `CHECKS_END_SECS` (240 s) after the call began, so the write that
  follows ends inside the caller's wait. No step both checks and writes, so a cancel that
  came while the checks ran writes nothing. An item cut short by earlier ones stays in
  `not_evaluated` with nothing written; one that had the whole call is an `error`.
  With `close_workers` the reply counts the chats that close by themselves
  (`worker_closing`) and names those that stay open because the user talks there
  (`worker_open`).
  The items already judged are taken in a new order each call, after the ones with no
  verdict, so a repeated call that runs out of time reaches each of them.
  On, a `pr_checks` bar with no `repo` is `refused` like a relative `file` path: `gh` would
  take the repository from the shared backend's own folder. So is a Windows `git_commit`
  `repo` with no drive, which would be read on the server's own.
  On, a code channel's conductor is refused `settle`, whose bars only the gateway reads,
  with nothing evaluated or recorded.
  A ledger-fed reply over its budget also cuts the lists that name what was left out,
  each counted under `<list>_omitted` (`mcp_work_eval.fit_lists`).
  Queued calls run in arrival order, as on main; on, a person's first,
  then a conductor's, then the rest, oldest first (`mcp_shared_dispatch_queue._take_next_call`).
  Parked steps go to the step pool with no rank and run in arrival order, as on main; on,
  each carries its caller's origin rank (`mcp_shared_dispatch_fabric.step_rank`) on the
  fabric's `RankedStepPool`, a person's first. Off, a buffered call waits as long as its
  caller does on every server; on, `kirocrew-secrets` bounds it at
  `PENDING_CALL_WAIT_MAX_SECONDS` (2560 s).
  A `kirocrew-work` gateway read waits as on main, off and on: the ledger read,
  `work_brief`, `accept_eval`'s read and the rebuild up to `_LEDGER_READ_TIMEOUT_S`
  (30 s). Off, each write (`work_report`, `work_ledger_record`, `work_ask_record`) ends
  inside `mcp_work_once.call_deadline` (65 s, each post at most `POST_TIMEOUT_S`, 30 s).
  On, the call runs on the step pool, so a write ends inside
  `mcp_work_eval.ROUTE_TIMEOUT_SECS` (55 s, `_write_deadline`, 30 s a post), under
  `DEFERRED_STEP_STUCK_SECS` (60 s), past which a step is answered retry while its write
  may still land.
  Off still differs from main in these ways:
  - gatewayd's per-session tables hold their bound but drop as described in
    [mcp-gateway-daemon-lifecycle](../system-specs/modules/mcp-gateway-daemon-lifecycle.md):
    gone entries first, so the kept set can differ from main's, and no line is logged.
  - with `_record_spawn` reporting `True` for a creator with no session id, a withdrawn
    create or fork logs main's "withdrawn after its edge" warning although no edge was
    written (log only).
- a `kind: file` accept bar reads a relative path as main does: its refusal
  (`mcp_work._screen_file_item`) holds only with the switch on, whose shared backends run
  in `<workspace>/_default`; off no Crew server runs on such a backend. The sensitive-path
  check behind it applies in both positions.
- every text a model reads is main's: the conductor, team-lead and worker spec
  prompts, a Bot conductor's rules, the crewmate pieces, the patrol message and the
  wake line. Each block the fabric changes keeps main's text in main's place and the
  fabric's in `kiro_crew/fabric_texts.py` (`crewmate_prompts_fabric.json` for the
  crewmate pieces), and one chooser, `fabric_texts.text` (`sections`, `joined`, `rules`,
  `rules_block` build on it), picks per use from the frozen switch. The
  gateway rewrites every managed spec at start, so an off start replaces a prompt an
  on run wrote. The goal-conductor skill is static: its fabric lines say they need
  the preview on.

Tests: `test_runtime_fabric_mcp_off.py`, `test_runtime_fabric_tools_off.py`,
`test_runtime_fabric_validators_off.py`.

### A confined session runs its servers per chat

A session confined beyond the default `standard` tier, or whose enforced harness
runs under Kiro Crew's credential mask, is marked per chat
(`mcp_gateway/session_confinement.uses_shared_backends`, `PER_CHAT_ENV`): each of
its stubs runs the server inside the session's own sandbox, and gatewayd refuses
a Register from inside a confined runtime (`daemon.identity._caller_confined`),
except Kiro Crew's own attested control plane, which stays on the gateway
(`stub._attested_control_plane`). The rule and its tests are in
[security](../system-specs/modules/security.md) and
[mcp-gateway-daemon-lifecycle](../system-specs/modules/mcp-gateway-daemon-lifecycle.md).
On KAS a confined session's HTTP grant names only the control plane
(`http_session.serve_over_http`), so its user servers stay stubs. That holds for
a runtime confined by its own tier with no per-chat mark too
(`crew_placement.session_confined`): its stubs are then refused at Register and
fall back per chat, as on main.

### Stub launch approval

Sharing has no approval step: the gateway start's rewrite pass admits and
records every stub's launch the first time it sees it and whenever it changes
(`LaunchApprovals.auto`, set by `_init_mcp_gateway`, audited as
`AUTO_AUDIT_REASON`), so a shared backend runs a launch no person looked at.
One exception: a server a crewmate file declares with a `secret://` env
reference is neither auto-shared nor admitted that way
(`FolderDeclarations.mate_vault`, `LaunchApprovals.auto_withheld`). A session
can write a crewmate file, and only the gateway resolves the reference, so it
stays per chat, where the reference refuses to start. The rewrite also marks it
from the crewmate content it admits (`folder_use.withhold_vault_launches`), so
an edit after the start's first read of the folder cannot slip one in. The pass writes the store
once the process is ready; a write that fails stays owed and the declaration
watch retries it each poll, since gatewayd reads the store on disk at every
spawn. On
Linux and macOS gatewayd spawns it inside the one global `standard` sandbox each
chat's agent runs in, and refuses the share (the server then runs per chat)
where none can be built. gatewayd runs no platform boot, so before each wrap it
composes the edition's policy slots through `compose_policy_context_unbooted`
and applies them to that wrap only; it installs no context
(`docs/system-specs/modules/platform-context.md`). The wrap applies the
edition's governed tier; an edition that will not compose refuses the share.
gatewayd's log names a refusal built from another error by that error's class
only (`admission_protocol._target_unknown_log_reason`): a companion package can
have written its message, which stays in the `rejected` reply and its audit row.
On Windows it runs unsandboxed
(`backend._sandboxed_backend_argv`, `docs/system-specs/modules/security.md`). The
rules below are what the store records, and what a pass without `auto` (the
dashboard's resolution, the app-refresh probe) still applies.

A stub roster entry selects routing, while
`~/.kiro/crew/mcp-launch-approvals/approvals.json` authorizes the exact resolved
command and arguments together with the derived effective-environment hash that
gatewayd may run outside a session sandbox. Command and environment hashes are
stored and checked as one pair, so values from two approvals cannot be combined.
The approved fingerprint hashes the declared environment with its `${VAR}`
references unexpanded. When that declared launch is approved and only an
expansion changed, a rewrite pass whose environment sidecars all publish records
the new pair and drops the older expansion of the same launch: the values come
from the gateway environment (the operator's shell and the crew `.env`), which
no agent can write. A sidecar publication failure drops every rebind from that
pass, so gatewayd refuses the changed expansion and the next boot retries. A
changed command, argument or declared env text is still refused, with two
exceptions. First, a command that `env.saved_command_casing` produced from an approved
spelling (the PATHEXT extension case, read from the directory entry) keeps the
approval when the same args and env pair are approved with a stored display. It
is recorded beside the old spelling and audited as
`approved launch, Windows command casing repaired`.
Second, an edition may supply a launch normalizer through
`McpToolingProvider.launch_token_normalizer` (read from
`current_context().mcp_tooling`); the public default returns each token
unchanged, so core folds nothing. The normalizer maps each argument to a spelling with a known
version folder folded; the command is never passed to it and stays literal in
the normalized digest, so a launch whose program changed is still refused. It runs only in the gateway's rewrite pass and in the
operator's approval writer, never in `hashing.hash_command`, so the pool key,
the stub and gatewayd's check stay literal. Each server's `normalized` field in
`approvals.json` holds the normalized digest of each approved pair. An approval
writes it, and so does a pass that admits the pair exactly or as a rebind. A launch that is not
approved keeps the approval when its normalized digest equals an approved
pair's, its declared and derived env are that pair's, and the pair has a stored
display. Its literal fingerprint is recorded and audited as
`approved launch, edition-folded version folder moved`, and the save writes it
only while the store still approves the source pair. A full pass that saw every live launch retires each unused approved pair whose stored or learned normalized digest matches a live pair that remains approved with the same derived env and, when each command has one declared-env fingerprint, the same declared env, and only while the store holds no approved pair or fingerprint for that server that the pass did not load or record; otherwise that server's retirement waits for the next full pass. It drops all fingerprints whose command belonged to a retired pair only when no approved pair retains that command. Pairs without a digest or without a matching live digest remain approved.
Both halves of the fingerprint fold exactly three gateway-computed spellings
(`hashing.install_aliases`), each in the ONE slot the gateway's own writer
(`apps/bridges_mcp.py`) emits it in: `sys.executable` (what the rewriter substitutes
for a manifest's bare `python3` and for the `kirocrew` host CLI) folds only as
the command, the absolute path of the `deps_boot` shim folds only as an argument
(`hashing.launch_token_bytes`, which takes the slot's role from the caller), and
the directory holding the `kiro_crew` package folds only as an `os.pathsep`
segment of the declared `PYTHONPATH` (`hashing.env_value_bytes`, which takes the
key). Each hashes by role rather than by the versioned directory a release places
it in, so the approval survives the upgrade that moves that install. Matching is
raw-string equality -- no containment, no case folding, no path parsing -- so an
agent-written token is folded only when it is byte-identical to a string the
gateway computed from its own interpreter and package location AND sits where
the gateway puts it; any other spelling, including a case variant or a sibling
file under the same prefix, and the same spelling in any other slot (the package
directory as a `--plugin-root` value, or under another env key), hashes
literally and is a changed launch. Every process that hashes a launch (the rewriter, gatewayd, the broker stub) computes the table from itself and they agree because they run from one install; the one spelling they can disagree on is Windows' 8.3 short name, which the stub is launched through when the install path holds a space (`rewriter._cmd_safe_command`), so on Windows each of the three also enters under its long name (`GetLongPathNameW` of the process's own path, never of a token; no link is followed). An approval whose digest was recorded without this encoding
reads as `changed_needs_reapproval` and needs one re-approve in
**MCP Servers** (MCP Management, reachable without developer mode). No digest without
the encoding is accepted. Two installs sharing one data home (the desktop app and a
dev venv, say) therefore admit each other's approvals of a `python3`-pinned
launch, since each reads the alias as its own interpreter; that widens nothing,
because each gateway already runs as the user on that interpreter.
The env half also folds the gateway's own part of a declared `PATH`: the part
`env.spec_env_path` appends after the spec's own entries
(`env.gateway_spec_path`). A `PATH` value that is exactly that composition hashes
as its own entries plus a `gateway-path` alias (`hashing.hash_launch_env`), so a
re-rendered service unit or a package installer that changes the gateway's own
`PATH` pauses no share. The spec's own entries still count, any other `PATH`
hashes as written, and the pool key keeps the real `PATH`. The broker pins the
part when it starts (`launch_approval.pin_gateway_part`), so a live `PATH`
change in the gateway reaches a declared spec `PATH` at the next start, and the
manager hands gatewayd the same part (`KIROCREW_MCP_GATEWAY_PATH`), because the
daemon's own `PATH` is rewritten at spawn. Only that current part folds: a value
saved already expanded (App Kit register writes `emit_env` output into
`mcp.json`) asks for approval once after the part moves, because an earlier part
read as entries after the spec's own would be a search path nobody approved. An
approval stored before the fold holds the literal digests. When the literal
digests of a launch, its command, args and env byte for byte, are the approved
ones, that launch keeps its approval with no prompt and its folded digest
replaces the literal one (`launch_approval_heal.prefold_approval_of`, audited as
`PREFOLD_AUDIT_REASON`); any other launch is refused as before. A server the operator approved with **Always trust changes to this
server** checked keeps a changed launch shared too; see
[security.md](../system-specs/modules/security.md#mcp-launch-authorization-leaves). A daemon's pong reports the part it was handed, and a gateway
pinned to another part treats it as drift and replaces it rather than adopting
it. Security detail:
[security.md](../system-specs/modules/security.md#mcp-launch-authorization-leaves).
An absent, empty, unreadable or undecodable store approves nothing, and a write
refuses to replace a store whose bytes do not decode. A stub
without a matching fingerprint stays on the session's unpooled, sandboxed launch
path. gatewayd's refusal says why (`no target mapping for server '<name>': its
launch is not an approved one; review it in MCP Servers > Sharing`), and the stub
records that reason in `stub_fallback.jsonl`; a server with no target mapping at all
keeps the text that names `KIROCREW_MCP_TARGET_<SERVER>`. A queued cold spawn reloads the store after admission and resolves the same
command and environment identity again immediately before the fork, so revoking
an approval while it waits prevents the process from starting. A stub with no
recorded approval needs one in **MCP Servers** before it pools. Cached recommendation
seeding may add a stub route, but it grants no launch approval; the seeded
row stays on the session-sandboxed path until the operator approves it.
A rewrite pass checks a launch's approval before the per-server launch cap
(`launch_approval._MAX_SERVER_LAUNCHES`), which bounds the distinct launches one
pass retains per name for its refusal record. An approved launch, the exact pair
or a rebind of its changed `${VAR}` expansion, is therefore wrapped however many
other agents, read earlier in file order, declare the same name with launches of
their own. The unapproved launches past the cap are the ones recorded as
`too_many_launches`, and each is logged with the cap's name rather than as
unapproved. Once the cap refuses a name, an unapproved launch read later in the
same pass that the record already holds keeps `too_many_launches` as the name's
reason. An approved pair the refusal record has no room for is still counted
live for its name, so a save does not retire it as an unseen expansion and other
names' stale expansions are retired as usual. The cap still bounds what a rebind
adds to the approved pairs.

The MCP Management toggle resolves the launch at the time of the operator's
choice. Every `stub: true` is a compare-and-set on the launch read at that
moment (`expected_launch`), the first approval of a name included: the UI reads
`GET /api/mcp-gateway/servers/launch?name=<name>`, which returns `name`,
`commands`, `envs`, `complete` and, only when the resolution is complete,
`expected_launch`. A resolution is complete when every launch carries its own
approval identity and its display holds the whole launch. Each command and env
list is shown in full up to 512 entries and 16384 characters; a list past
either bound is cut, ends in a `…(partial)` marker, and leaves the server
unapprovable. An approval covers only a launch the operator can read: a row's
**Details** and the Review dialog show this display beside the button that
pins it (**Share across chats**, or **Approve update** for a changed launch), so a change past a cut would be approved unseen. This scrubbed,
bounded GET follows the other dashboard read routes and does not require owner
identity; the POST that records the choice remains owner-only. The bulk review
reads every candidate at once with the
owner-only `POST /api/mcp-gateway/servers/launch` and a `names` list of up to 200
servers. It resolves the whole list in one rebuild and rewrite pass, plus one more
pass for each extra name sharing a `target_stem` with another (`foo-mcp` and
`FOO_MCP`), because one pass would merge their launches under the stem. It returns
`launches` (the same display per name as the GET, through the shared
`launch_resolve.launch_preview`) and `errors` (a code per name:
`invalid_server_name`, `launch_over_cap` or `launch_unresolved`). `POST /api/mcp-gateway/servers/stub` refuses a missing token
with 409 `expected_launch_required`, a truncated resolution with 409
`launch_display_incomplete`, and a token that no longer matches the resolution
with 409 `launch_changed_since_display`, or, when the name has a stored refusal,
with 409 `launch_display_stale` carrying `launch`, the display the GET would
return now. A batch `stub: true` returns 400
`batch_stub_requires_individual`; batch `stub: false` is accepted. Turning a stub
off revokes the approval first, and restores it when the config write does not
commit. The approval also stores the redacted, bounded display of the approved
launch, so a `changed_needs_reapproval` refusal carries `approved_commands` and
`approved_envs` beside the new `commands` and `envs`; an approval recorded
without a display omits both fields. Beside each display it keeps a keyed digest
of each env value that display names (HMAC-SHA256 under a key derived from
`token_signing.key`, which the sandbox cannot read; each value hashed as the env
fingerprint reads it), so the refusal also carries `changed_env_keys`: the keys
both sides set whose digests differ, names only. An approval recorded without
digests, or under another signing key, omits it. The refusal record carries each command argv
with its redacted declared environment, scrubbed and bounded before they enter it,
and the row's **Details** and the Review dialog display them. A refusal whose
display was cut is stored `complete: false` with no `expected_launch`, so its
row offers no Approve. So is one whose target reached the gateway's last target
filter (`launch_approval.filter_target_env`) without the rewrite pass recording
its launch, such as a kept overlay's. A server whose env holds a `secret://`
reference stays wrapped while its launch is refused, so that filter drops its
target too; the pass already recorded that launch with its display, so a changed
command still offers **Approve update**. A `too_many_launches` refusal reaches the page as display
only: the launches the cap kept, `complete: false`, no `expected_launch`, and
`launch_cap`, the cap itself. Its row reads **Can't share** with **Remove** and one
line naming `launch_cap` and the way back; `kirocrew doctor` names the server and
its cause and points at that row. `share_refused` leaves it out, so the notice above the server list on
**MCP Servers**, which asks for an approval, does not list it. Status polling
only reads that record; it
does not rebuild or resolve agent specs. Every identity serialized into
`expected_launch` has exactly one command and one environment behind it, so an
approval covers the exact launch the gateway resolved, pinned by `expected_launch`,
whether or not **Details** was open. One click on the row -- or a confirm in the
bulk review -- approves the launch read at that moment, sending back the stored
command/effective-environment pair for the row. The handler compares it
with a fresh resolution before any write; a changed launch returns 409 and
preserves both stores. A matching launch replaces the fingerprint and clears the
refusal, even when the stored refusal pins an older launch. Only a gateway start
rewrites a stored refusal, so a launch that moves again while the gateway runs (a
tool update relocating its command) leaves the page showing a refusal no press can
match: that miss is `launch_display_stale`, and its `launch` is what the row and
the bulk review then show and pin in the refusal's place, so the next press
approves it without a restart. A changed command, arguments, or declared
environment requires the same re-approve flow.
`kirocrew config set mcp_gateway.stub_servers` (on `--local` and `--file` too)
writes the list unchanged, then names on stderr each listed server the store
holds no approved launch for: the next gateway start refuses it as
`added_outside_dashboard` until it is approved on **MCP Servers → Sharing**,
and a `secret://` reference in its env resolves only once the
gateway runs it. A reserved `kirocrew-*` server, whose managed launch needs no
approval, and a never-pooled one are not named.
Under `agent.mcp_registry_mode` the gateway serves none of the user's own
servers, so routing cannot resolve such a reference there: the rebuild still
withholds the server, and its `Not starting MCP server` warning names no routing
fix but says no `secret://` reference is resolved while the mode is on
(`secret_uri.unresolved_reference_remedy`).

On the page, the hero card (`id="mcp-sharing"`; `?view=sharing#mcp-sharing`
opens the Sharing view and scrolls to it) holds the page-wide sharing switch,
named "Turn on MCP server sharing", the first-share diagram, and the
measured memory figures (`GET /api/mcp-gateway/footprint`, owner only, PSS read
from `/proc`; both hidden when any process cannot be read). "Using now" shows
whenever it was read, on its own; "with sharing" shows only when it was read
too, so with sharing off, when no stub runs to price it, the row shows "Using
now" alone. A figure under 1 GB shows in MB. The shared backends are asked of the
daemon whether this gateway spawned it or adopted it, as on the Services page
(`live_manager.broker_serving`); an adopted one is pinged first, and one ping reply
says both that it is up and which targets it serves
(`live_manager.adopted_target_stems`). A daemon that is down, whose start failed, or
whose first start since the boot is pending leaves them unread, never zero. With an adopted daemon, a server counts as shared
now only when this gateway routes it and the daemon's ping reply lists its target.
The card sums
PSS and counts the stubs; Pool RAM on the Services page sums the backends' RSS, so
the two are close, not equal. Turning that switch on
asks first and names every server it shares: the ones enabled by hand, and the
shareable ones nobody chose for, each pinned to the launch read for it. It
never enables a server turned off by hand (a `false` entry in
`stub_overrides`), a credential vendor, or a server waiting for approval.

With sharing off no stub runs, so the footprint has no stub to price "with
sharing" by. The gateway then reads one, once per gateway run
(`mcp_gateway/footprint_probe.py`, Linux only): it starts a single idle stub
through the sandbox, has it register on a private unix socket (a fresh `0700`
directory under the gateway's runtime dir, the socket `0600`, no TCP, removed
on every way out, a timeout included), round-trips one `initialize`, reads its
PSS, stops it, and keeps the reading. That probe serves no backend, so no
server starts.

On the **Sharing** view, each row's control is one switch, **Enable MCP sharing**.
Turning it on reads the launch, then sends the stub write carrying that
`expected_launch`. Turning a row's switch off turns a share off. A line above the
rows says that either press can restart open chats. The other views have a line of
their own, because adding, removing or switching a server replaces the broker too; it
describes **Add** and **Apply**. The Sharing line is always there, also while
the status is still read. It describes the row's switch and buttons, the button that
confirms **Enable all shareable**, and **Answer**, whose question can turn a share
off. It describes **Allow sharing (it doesn't use the folder)** on a marked row, and on
a row whose saved answer is `uses_cwd`: that server can still be in `stub_servers`, and
the press then routes it again. On any other row that answer is only saved. A row refused
as `changed_needs_reapproval` reads **Paused · command changed**. It runs
nothing shared, so it draws no switch. It offers two buttons: **Approve
update**, the only control that approves the new launch, pinned to the
refused launch's own `expected_launch` (or to the launch a
`launch_display_stale` answer brought, which Details then shows), and **Don't
share this server**, which takes the mark off and approves nothing. Below
`md`, those buttons take a full-width line under the server's name, so they
cannot squeeze the name column. A `launch_display_stale` answer is a rejected
write, so both surfaces say it through `ErrorNotice` with the agent hand-off:
the page in one notice naming the server and pointing at its Details, and the
Review dialog inside that server's block, above the launch it then shows,
never on the page as well. An answer that brings no launch to show reads as a
changed launch. A row refused as
`added_outside_dashboard` reads **Paused · not approved yet** and behaves the
same with **Share across chats**. A marked row that cannot share (a refusal with no
approvable identity, or an env a shared copy would withhold) has no switch,
only a **Remove** button that takes the mark off. For a credential vendor
(`UNPOOLABLE_SERVERS`), whose launch the rewriter never resolves, **Details**
gives only the reason and reads no launch. Any other row's **Details** shows
the launch in the gateway's display-safe form (argv, env key names), each
distinct command line once, with the approved launch beside the new one for a
changed command. The changed arguments are marked in each column and repeated
in no line above them. The gateway orders each side by its own hash, so
launches are never paired by list position. A column draws one merged key list
only where that cannot hide a change (`mergedEnvRule`): with one launch per
side it lists that launch's added, removed and changed keys (a plain version
bump lists none), unless a value is redacted or cut, since equal displays
could then hide a change; when both sides run the same number of launches and every
launch sets the same env, compared as sets, it lists none. A value the gateway
hid, redacted or cut stands for many values, so a launch carrying one never
counts as the same env. A change in launch
count never counts as the same env; a replaced command with the same count and
env does, as in the one-launch case, because no env key changed. In every other case each column draws every launch
with its own env keys under its command, so a key that moved from one launch
to another shows under a different command. Added and removed key names are
marked, and said once above the columns. In the per-launch view a launch also
marks a key (`markedKeysPerLaunch`): a pair on a launch the other side does
not run whole, when the pair is not set on every launch of both sides. That
marks a key a launch gained and a key that may have moved to another launch,
and leaves a PATH that every launch sets unmarked. It is counted, never
paired, so list order cannot change it. When a launch of a command both sides run changed as well
(`wholeLaunchChanges`), the changed launches are also drawn whole behind
**Show full command**. An env key set on both sides with a new value is said
there too: for a value the gateway shows in clear (PATH, `LD_*`, a `${VAR}`
reference) the list entries added and removed, and otherwise only its key
(`envValueChanges`). A key in the refusal's `changed_env_keys` is named the same
way, so a value the gateway hid, redacted or cut cannot hide a change; in the
per-launch summary below, such a key that no launch's lines name is said once
above the launches. When both sides run the same commands, the summary is per
launch (`mcpLaunchDiff.launchChanges`): each new launch is paired with the
approved launch it most likely replaced (same command, then fewest changed
keys) and diffed against that launch only, so two launches swapping values
show as a change on each; a launch with no partner is named as added or
removed in one line that carries its command. Launches of one command that
changed the same way (the gateway's PATH moving on every launch) are drawn
once (`distinctChanges`). The changed launches, each distinct one once, sit
behind **Show full command**, and a value outside the gateway's clear set is
drawn as its key only.
A `changed_needs_reapproval` refusal that only added a launch, such as a second
agent declaring the same server with its own arguments, reads **Paused · new
launch to approve** instead, and its Details line says the approved launch did
not change. That holds when the refusal is complete and every approved
command/env display pair is still among its live pairs, beside at least one
that is not approved. The rule reads only the refusal's own bounded, redacted
displays (a hidden env value compares by its short hash), so a partial refusal,
one missing either side, or one whose approved launch shows a redaction tag (two
different values read as the same tag) keeps **Paused · command changed**, as
does an approved launch that changed, whatever was added beside it. The control is the
same **Approve update**, and `kirocrew doctor` names such a server `new launch
not approved yet` from the same record (`doctor_checks/mcp.py`, mirroring
`refusalOnlyAddsLaunches` in `mcpManagementModel.ts`).
The hint under a **Paused · command changed** row says what moved
(`changedHintKey`): the command when the approved and the new command lines
differ as a set, otherwise the environment variables. One line is drawn per
launch, so one program listed more often, as when launches differ only in an
expanded `PATH`, is not a changed command. A redaction tag hides the value, so
lines carrying one never read as the same program: a list that differs keeps
the command wording, and an unchanged one gets the general line.
The **Customize** rail row, and the **MCP Servers** tab inside Customize, carry
the count of servers set to share that wait for an approval (the status read's
`share_refused`). The shell and the tab read it through
`pages/overview/mcpShareRefusedQuery.ts`, the same query the servers list's
notice uses. A refusal is recorded when the gateway starts, so the shell
re-reads on each socket connect (`hooks/useWebSocket.ts`) and otherwise only
every five minutes. That poll stops only for a viewer the gateway refuses; it
keeps running while sharing is off, so a tab notices sharing turned on elsewhere.
**Review and approve** opens a dialog over the waiting servers only, one
**Share across chats** per server (and **Don't share**, which writes
nothing), the same pinned write; there is no approve-all. The dialog carries no
explainer of its own: what sharing risks is said once, in the confirm shown when
sharing is turned on (`confirm_will_share`), and the buttons are named by their result.
A block for a changed launch draws no "what changed" hint either, since its diff
says it; a block refused for another reason (never approved here, not
approvable) keeps that reason line, as the row's **Details** does.
A gateway start that pauses a shared server whose launch was approved before
(`changed_needs_reapproval`) publishes one `system.approval` bell note naming
the paused servers (`notifications/mcp_share_paused_note.py`, called once the
start's refusals are saved; a start whose broker fails to start skips it).
Its link, `/mcp?view=sharing&review=1`, opens this dialog when a server waits,
and the page drops `review` either way. The note carries one key, so the bell holds one, and
records the launch each server was refused for. A later start that finds the
same launches paused publishes nothing, read or not; a server refused for
another launch publishes again, after removing the stored note so the new one
rings instead of replacing it quietly. A start that finds nothing paused removes
the note, so the same launches can be announced if they pause again; a start
with no shared server runs this too. Only a stored note stops a repeat: a note
the owner deleted is published again at the next start while the servers stay
paused. A server never approved raises no note.
**Enable all shareable** lists the candidates by name and shares on one more
press. Below the table, **Pre-install npm servers** carries a one-line
description of what it installs (the approved `npx` launches of the servers with
Share on) and of what **Update now** does; that line is also the button's
accessible description. The hero's **Learn more** and the confirm dialog's
**Learn more in the docs** both open
[Sharing MCP servers across chats](../../src/kiro_crew/docs/connections.md#sharing-mcp-servers-across-chats),
the user guide section that explains the page in its own labels.

The gateway-owned `mcp/resolved/`
store is sealed read-only in
session sandboxes because its record chooses the entry point substituted for an
approved npm launcher. Resolve-once therefore gives sandboxed npm a private
prefix below the sealed runtime parent, using the existing validated carve-out
that accepts only self-derived runtime directories. After validating the
completed tree, the gateway process renames it into `mcp/resolved/` before
committing the record. The carve-out cannot cover the sealed store.

### Which `mcp_gateway.*` knobs a config write reaches

Two knobs are resolved per use rather than captured at boot, so a `config.json`
write applies with no broker restart:

- **`resolve_once_refresh_hours`** — `_mcp_resolve_refresh_secs()` reads the live
  snapshot (falling back to a fingerprint-cached load before the watcher has
  primed), so the pre-resolve loop's per-iteration re-read is a real re-read: a
  longer or shorter window takes effect on the next pass. It is read in the
  GATEWAY process, which is where the config watcher runs.
- **`apps_enabled`** — retired as a preference (nothing writes it; see
  [mcp-apps.md](../../src/kiro_crew/docs/mcp-apps.md)), but a stored `false` is
  still an opt-out. The MCP Apps gate reads it on every call through the
  fingerprint-cached `KiroCrewConfig.load()`, so the opt-out applies with no
  daemon restart, and an unreadable config fails closed.

**`enabled`** is neither per-use nor boot-only. `POST /api/mcp-gateway/enable`
writes it and applies it in-process: the broker is stopped and, while any server
is still stubbed, restarted so every stub is re-emitted with or without
`--poolable`, and sessions are relinked. A write that bypasses that endpoint takes
effect at the next gateway start. That restart serves the servers the broker was
already serving, so a server marked since the last start is served only from the
next one. The answer then carries `restart_required: true`, as it does when the
start adopted a daemon that lacks a marked server's target, and the page shows its
restart notice (**Saved. Restart Kiro Crew to use it.**) instead of the
not-running error it shows when `ping_ok` is false for any other reason.

A per-server share (`POST /api/mcp-gateway/servers/stub`) changes just that server
in the running broker (`mcp_broker._apply_mcp_stub`, `_replace_mcp_targets`; the
frame is under "Changing one server in place" in
[mcp-gateway-daemon-lifecycle.md](../system-specs/modules/mcp-gateway-daemon-lifecycle.md)).
Calls on every other server go on, a server switched off takes no new call and one
running on it has `DRAIN_DEADLINE_SECS` to end, and only the chats that need the change are reset, a
busy one when its turn ends. The declaration watch applies a server added to, edited
in or removed from `mcp.json` the same way. A Bot's save whose new routed server the
running broker does not serve yet hands those names to the same in-place change
(`overlay_refresh.restart_broker_after_agent_change` → `_apply_mcp_stub(servers=...)`).
Only a launch the daemon cannot take in place, a second launch of a server it already
serves (`target_replace.launches_not_taken_in_place`), restarts the broker alone, never
the gateway, and only when an owner saw that restart in the preview: the capabilities,
worker-kit and **Add abilities** previews return the `mcp_broker` part rows and a
`restart_scope` row (`agent_capabilities.broker_restart_rows`). A save no owner
previewed, an app's `members.create`, passes `may_restart_broker=False` and stays in
place; a launch it cannot take is answered `gateway_restart_required` and waits for the
next broker start.

When the running broker cannot take the change, it is stopped and started with the
configured set: for the first server and the last, for a changed setting that is
fixed at the broker's start, for more servers than it has backend slots, and when the
daemon refuses the frame. The gateway keeps running. Chats attached to the old
daemon get their in-flight routed calls failed with a retryable error after
`DRAIN_SECS`; a call over the loopback front gets the same drain, then an
error saying it may or may not have executed. Stubs for retained targets reconnect (`stub.py`) unless they have
requested resource subscriptions, which the new daemon cannot recover. A stub for
a removed target reaches the new daemon, is told it has no target for the server,
and fails its outstanding calls saying the server stopped being shared
(`StubSession.target_withdrawn`), not that the gateway stopped responding. With the
runtime fabric on, a server the rewrite took out only because it asked for its
client's roots keeps its target for those stubs
([mcp-shareability](../system-specs/modules/mcp-shareability.md)). Every
broker restart resets open chats through `reset_sessions`, including additions
and approved launches; removing a served target also resets them. Busy chats
reset when their turn ends, and an idle chat with a running KAS background job
when that job's wake turn has been read (`defer_busy=True`, `keep_busy=True`), and the response
reports `sessions_reset`. This applies even when an `mcp.server` card leaves
**Restart open chats to use it** unchecked. Starting the first broker only
refreshes defaults; the card's checked option resets open chats so they pick up
the new toolset.

A gesture that shares several servers at once (turning sharing on from the page,
**Enable all shareable**) batches that apply (`mcpManagementModel.shareMany`).
Each server is still its own write, pinned to the launch read for it, but sent
with `defer_apply: true`: the approval and the config write land, the broker is
left alone, and the answer carries `apply_deferred: true`. After the last write,
and only if one landed, the page sends `{"apply": true}` alone to the same route.
That request writes nothing and runs `_apply_mcp_stub()` under
`_MCP_GATEWAY_APPLY_LOCK`, with no `launch_approved`: it brings the broker to the
saved set, so N servers cost one broker change and one round of chat resets, and
a set the declaration watch already served costs none. If that apply fails, the
page names every server it covered as failed, as it does for a failed write. The
Review dialog's **Share across chats** still applies once per press.

`response_spill_threshold_bytes` is read in the BROKER process
(`gatewayd`), which runs no config watcher — `config.live.snapshot()` is always
`None` there — so a per-use read of the live snapshot would be inert and the
field is read once per broker process (`RESPONSE_SPILL_THRESHOLD_BYTES`, resolved
once at import: env pin `KIROCREW_MCP_SPILL_THRESHOLD` → config key → built-in
256 KiB), and a change restarts the broker like the rest of the section.
`read_buffer_limit_bytes` needs a new broker for a second reason as well: it is handed to asyncio readers as `limit=` when they
are CONSTRUCTED and cannot be changed afterwards. The stub reads no config: the
rewriter resolves the config value (ignoring the environment) and stamps it onto
each stub's argv as `--read-limit`, and the stub resolves its ceiling as
`KIROCREW_MCP_READ_LIMIT`, then the flag, then the config key, then the 64 MiB
default. Because the value rides the overlay, `read_buffer_limit` is an input to the
rewrite fingerprint, so changing the key regenerates the overlays.
`test_mcp_gateway_stub_import_budget.py` pins the module set a running stub holds,
which is what keeps the config package out of it. It also keeps out the Security
Event Log and the module-level imports of `atomic_write`: a stub verifies its session
token's signed mapping with the key path `session_pid_sig` builds from the
`trust_root_path` names, and only the gateway side writes a mapping, a pipe salt or a
cleaned `mcp.json`, so each of those writers imports `atomic_write` where it writes. The
probes set `KIROCREW_HOME`. A stub on the default home still imports `atomic_write` when
`config_dir()` rewrites `~/.kirocrew.breadcrumb`: on Linux and macOS only when it is
missing or stale, on Windows on every start. The Connections page's stdio
discovery probe calls `read_limits.resolve_read_buffer_limit()` each time it spawns
a server, so a server whose `tools/list` the gateway reads does not probe as an
error. `socket_path`, `overlay_dir`,
`idle_timeout_secs`, `max_backends`, `prewarm_count`, `stub_servers`,
`poolable_servers`, `stub_overrides`, `pool_identity_env`,
`forward_declared_env`, `spawn_concurrency_initial`, `spawn_concurrency_min`,
`spawn_concurrency_max`, `spawn_queue_wait_secs`, `initialize_timeout_secs`,
`host_budget_max_procs`, `host_budget_max_rss_mb` and `host_budget_max_fds` ride
the daemon's command line or size structures built once at spawn, so they too
are fields of the `mcp_broker` part
([config](../system-specs/modules/config.md#a-field-that-restarts-one-part-alone)),
with `cwd_use`, `cwd_use_launch`, `keep_alive_servers`, the two buffer sizes and
`mcp.extra_path_dirs`: a change restarts the broker alone, through the
stop-then-start a Share press runs (`_apply_mcp_stub(restart=True)`), and the new
daemon is spawned with it. A change to only what MCP Management writes and
applies itself (`stub_servers`, `poolable_servers`, `stub_overrides`, `cwd_use`,
`cwd_use_launch`) is the Share press's apply itself, so the running daemon takes
the changed servers in place and a press is never followed by a second broker restart. A daemon this gateway
adopted rather than spawned (one an operator runs) is not stopped: it keeps its
settings until it is restarted, as it does across a full restart.

### What partitions the pool, and what deliberately does not

`PoolKey` (`mcp_gateway/pool.py`) is the sharing boundary: two stubs whose keys
hash equal get one backend process. Its rule is that **every attribute which
changes backend behaviour must be a dimension**, or two sessions can see
cross-tenant state. The six dimensions are `server_name`, `command_args_hash`,
`effective_env_hash`, `work_dir`, `binary_version` and `os_uid`.

The rule has a second edge that matters just as much: **an attribute which does
NOT change backend behaviour must stay out.** The hash is injective over every
field, so a difference in one that isolates nothing still forks a process.

Read the cost carefully before tuning the pool from it. A field is only as
expensive as the number of distinct values that reach it, and `agent_name` is
**not** a dimension: the agent never reaches the backend process, so two
agents declaring one server identically asked for the same process and now get
it. What the agent name was still reached for is answered per call or by
content instead — `app_call` governance resolves the acting agent from the
call's own session key and denies when it cannot, and a private backend's
declared-env sidecar is content-addressed by server plus the
`effective_env_hash` the key already carries. `config_snapshot_hash` is not a
dimension either: the stub sends a constant run of zeros for it, so it
partitioned nothing at all.

Four fields a stub reports under a "security boundary" label are in that class
and are **not** dimensions: `sandbox_mode`, `autoapprove_set_hash`,
`approval_mode`, `trust_all_tools`.

- **The sandbox is not applied to a pooled backend at all.** `gatewayd` spawns
  backends outside any mount namespace, as an accepted and documented risk
  (`backend.spawn_backend`'s security-boundary note, and `security.md` under MCP
  Gateway). The per-session sandbox wraps kiro-cli, not a gateway-spawned
  server. Two sessions configured for different sandbox tiers therefore get
  processes confined identically, so splitting them buys a second unsandboxed
  process rather than a second sandbox. The compensating controls that do the
  real work here — the target command coming only from the rewriter's
  `KIROCREW_MCP_TARGET_<SERVER>` vars, credential-env scrubbing before `gatewayd`
  inherits (the one key added back is the gateway's boot-time `SSH_AUTH_SOCK`,
  for the backends an operator names in `ssh_auth_sock_consent.json`), and
  backends running as the invoking user — are all per-host, not per-key.
- **Approval is decided before a call reaches the gateway.** Tool visibility, the
  `allowedTools` grants (a verb a server's `autoApprove` keeps among them, as an
  entry of the agent's skill view: kiro-cli has no `autoApprove` field), the
  approval mode and trust-all are kiro-cli's own per-agent decision, taken against
  that agent's view and overlay entry. What arrives at
  the stub is a `tools/call` kiro-cli has already authorised. A backend never
  receives these values and cannot act on them, so they cannot change its
  behaviour. The rewriter deliberately **preserves `autoApprove` on each wrapped
  entry** (`_build_stub_entry`) so that each agent's own list survives
  pooling; the stub's `--auto-approve` / `--approval-mode` / `--trust-all` flags
  feed only the register payload.

`os_uid` stays a dimension. The cross-OS-user boundary is real, and it is
independently enforced as well (the broker socket is `0600` and the daemon
checks the peer uid), so the dimension costs nothing it does not also deliver.

The four fields are still **accepted on a register payload and ignored** — the
same wire-compat treatment `user_identity` and `channel_id` get. A stub and a
daemon are upgraded separately, and an adopted daemon predating the change runs
a `PoolKey.from_register` that hard-requires all four, so a stub omitting them
would have every register rejected as malformed and the whole install silently
un-pooled. `test_mcp_gateway_poolkey.py` pins both halves: the field set is
asserted explicitly, so adding or removing a dimension is a deliberate test
change, and a payload carrying any value for the four still registers to the
same key.

### Admission before allocation

The daemon bounds how many backend processes it FORKS AND INITIALISES at once,
and how many it is answerable for in total, before anything is allocated. Two
objects, built once in `run_gatewayd` beside the pool (`mcp_gateway/admission.py`,
`mcp_gateway/host_budget.py`) and threaded into every spawn path -- pooled,
connection-private, mid-call respawn and prewarm -- through `_acquire_backend`:

- **`HostBudget`** charges a fixed per-backend estimate (`procs`, `rss_mb`,
  `fds`) BEFORE the fork and releases it only when `process.wait()` returns, so a
  backend that survives SIGKILL stays charged until it is really gone. Pooled,
  private and fallback backends are charged identically: exclusivity is a
  topology property, not a budget exemption, and a stub's per-session exec after
  a `compat`/`isolation` rejection is one more process on the host, charged by
  the daemon when it sends the rejection and released when that connection
  reaches EOF (a new stub keeps the socket inheritable across its exec so EOF is
  the backend exiting). Ceilings come from `mcp_gateway.host_budget_max_*`; `0`
  derives processes from the memory the supervising gateway passes on argv
  (host total RAM clamped to a container memory limit, so the ceiling is the
  same on every start; never below `max_backends`) and descriptors from the daemon's
  own `RLIMIT_NOFILE`, and leaves memory unbounded.
- **`SpawnGate`** is one daemon-wide count of spawn+initialize windows in
  flight, in start order past that (`kiro_crew.start_priority.StartOrder`, the order the gateway's own start queues follow: a spawn a person's session start is waiting on first, FIFO within a priority, a background spawn passed at most four times).
  The priority is the session start's own: `create_session` writes
  `KIROCREW_STUB_START_PRIORITY=fg` onto the stub entries of a start a person is
  waiting on (`session_servers.attach_stub_start_priority`; nothing is written for
  a background start), the stub reports it as `start_priority` on its Register
  frame and removes the variable from its own environment, and the daemon passes
  it to the gate. A Register the HTTP front builds inside gatewayd takes the field
  from the grant instead (`http_front._mark_from_grant`): `fg` when the grant's
  caller `origin` is `person`, never from gatewayd's own environment.
  A frame without the field, as an older stub or a stub launched
  from an agent file sends, is background. It is queue order only: never a
  `PoolKey` dimension, and it moves no capacity. Fixed capacity from `spawn_concurrency_initial`
  (default 4), clamped to `[spawn_concurrency_min, spawn_concurrency_max]`
  (1/8, the ceiling raised on the daemon's argv to the subagent ceiling when that
  is higher, so a fan-out the subagent cap admits is not queued behind eight
  backend initializations); `set_capacity(n)` is the seam the adaptive
  controller plugs into. A
  `Permit` covers the fork and the backend's first `initialize`: `ready` is sent
  to the stub before the handshake arrives (the stub forwards kiro-cli's first
  frame), so the spawn path never awaits it inline -- a detached watcher on
  `_init_done_event`, bounded by the smaller of `Backend.initialize_timeout_secs` (a
  constructor field fed from `mcp_gateway.initialize_timeout_secs`, not a module
  setter, and never below the 90 s cold-start floor) and
  `admission.SPAWN_PERMIT_INIT_WINDOW_SECS` (30 s, so hung starts cannot hold the
  gate for the whole deadline; when that window is shorter than the deadline it is
  the whole hold, and a handshake still in flight at its end settles `neutral`
  while the backend keeps its own deadline), settles the permit `success` (ready), `failure` (handshake failed;
  the permit is then held until the process is reaped) or `neutral` (no
  handshake ever arrived -- an unused prewarm or a client that never
  initialised is not congestion). The watcher also ends, `neutral`, the moment
  the backend process exits with no handshake in flight: a private backend dies
  with its stub, so a stub that left before `initialize` must not hold a slot
  (and the starts queued behind it) for the whole window. `settle` is exactly-once and separate from
  `release`, which is idempotent and settles `neutral` on its own; cancellation
  at any boundary is neutral. Prewarm settles neutral the moment the fork
  returns; it also re-reads the queue depth BEFORE EACH KEY and stands that key
  down while any stub is queued (`_PrewarmStoodDown`, logged and skipped like any
  other prewarm failure), and takes its wait with a `_PREWARM_SPAWN_WAIT_SECS`
  deadline. Both because a pass lasts as long as its spawns: a once-per-pass
  check leaves a stub that arrives during one queued behind the rest of it, and
  the gate has no priority lane, so what bounds a stub sitting behind a prewarm
  that already enqueued is that deadline. An unbounded prewarm wait would also
  park under `_prewarm_lock`, which the credential-rotation re-warm has to take.
- **`BackendPool.reserve_resident_slot`** moves the `max_backends` check in
  front of the fork: a slot is claimed (or `PoolAtCapacity` raised with nothing
  to reap) before `spawn_backend`, and `add` consumes it. Private backends take
  none. The cap the broker puts on the daemon's argv is
  `admission.derive_resident_ceiling`: `max_backends`, raised to the number of
  stubbed servers when that is higher, because every stubbed server needs one
  pooled backend and the ones past the cap lost their tools in every chat.
  The cap counts pool keys without their `binary_version`
  (`PoolKey.without_build`, also the key a `ResidentSlot` carries), so each
  server takes one slot whatever its build. A binary upgrade re-keys a server
  while long-lived stubs stay attached to the old backend, and counting every
  build let those older builds refuse the new one, so new chats lost the
  server's tools. At the cap, `_make_room_locked` admits a new build of a server
  already counted, or another server while fewer than `max_backends` are
  counted, with nothing evicted. Only for a server with no slot at a full count
  does the LRU evict other backends, and only those of the least recently used
  server whose every entry is idle, unreserved and unpinned, with no pending
  slot (`_freeable_server_locked`), since evicting part of a server still in use
  frees nothing. The pool can therefore hold more entries than `max_backends`
  while older builds still serve open chats; `HostBudget` still charges every
  spawn. An older build is reclaimed only as any idle backend is (the idle sweep,
  or the credential drain). For a kept-alive server, `evict_idle` exempts only
  the entry a stub attached to most recently (`Backend.last_attached_at`, 0
  until a stub attaches, so a prewarmed entry never outranks one a chat
  reached) among the entries sharing its build-free key, so after an upgrade
  the older build idles out and frees its `HostBudget` charge once it is
  reaped. The idle sweep and the LRU skip a pinned (prewarmed) entry, so prewarm
  counts a server's builds as one hot key (`HotKeyStore.top_register_payloads`:
  their hits add up and the payload is the build seen last; a resource holder's
  Register, which replays the one its session's stub was accepted with, is not
  recorded or loaded). After an upgrade,
  the next prewarm pass (startup, a top-up every 120 s, a credential re-warm)
  pins the new build and unpins the older one, which then idles out like any
  idle backend. The pool keeps no record of which build is current:
  when a stub attaches to an older build while the newer one has none (a
  transparent respawn, a resource holder's replayed Register, an app callback),
  the newer idle build is the one that idles out, and the next chat cold-starts it.

Acquisition order inside `_acquire_backend`'s spawn closure -- after the per-key
`_spawn_locks` dedup and after `CircuitBreaker.allow`, so a permit is never held
during a breaker cooldown and no pool lock is held while queued -- is
**SpawnGate → HostBudget → resident slot → fork**, released in reverse on any
failure before the fork. Deadlock argument: the budget and the slot never wait
(they succeed or raise), so the only wait is the gate's queue, and a gate waiter
holds nothing another waiter needs; a holder of resource k only ever waits for
resource k+1, so the wait-for graph is acyclic. **That is why the gate is first
and not last.** A charge taken before the wait prices a process that does not
exist for as long as the wait lasts -- up to `spawn_queue_wait_secs`, 600 s by
default -- so a queue of ten reaches the ceiling with nothing running and the
eleventh stub is refused `capacity` on an idle host, a refusal that deliberately
authorises no fallback. Taken after the permit, the budget and the slot are read
against the host as it is at the moment of the fork. The daemon's drain closes
admission FIRST -- queued waiters fail with `SpawnGateClosed` (with the Runtime Fabric
on their stubs wait for the next daemon,
[mcp-gateway-daemon-lifecycle](../system-specs/modules/mcp-gateway-daemon-lifecycle.md)), watchers are
cancelled (releasing their permits neutral), charges are dropped -- then
proceeds with the existing teardown.

**Files a call names.** A shared server serves many chats, so the file a call names is
read by the calling chat's stub, not by the server. `mcp_sent_file.SENT_FILES` lists the
tools that send a file and where their arguments hold the paths. Before the stub forwards
such a call it runs a short-lived child beside itself. The child checks the arguments as
the server does, so both mean the same path, and copies nothing for a call the server will
refuse. It reads each path as the tool does (`_read`) and puts a sealed copy, or a sealed
note that says why there is none, in `<data home>/mcp_spill/`. The tool takes it with
`read_chat_file`.

- Every chat can read and write that folder, so the copy is sealed with AES-GCM. The key
  comes from the connection's tenant nonce: the daemon gives it to the stub as `sent_key`
  on the `registered` reply, and the server derives it from the nonce injected into the
  call.
- The stub draws a token for each call and writes it in the call's `_meta`
  (`kirocrew.sent-file`). The copy is named after the token and the path, and the seal
  covers that name, so a copy serves one path in one call.
- The server opens the folder and the copy without following a link, and reads only a
  regular file with one name, no larger than a sealed `MAX_FILE_BYTES`. It checks the
  same descriptor it reads (`PinnedDirectory._read_bytes`).
- The server removes the copy after reading or refusing it. The daemon's cleanup of
  `mcp_spill/` removes the rest after 24 hours.
- The stub waits up to 20 seconds for the child (a browser op's own budget,
  `budgets.OP_TIMEOUT_S`), and forwards the call either way. A child that took longer is
  stopped, and the call says so (`kirocrew.sent-file-slow`), so the tool can too. It
  notes the request first, so a bridge that ends meanwhile still answers it.
- A file the chat could not open is refused with the advice to ask the user to put it in
  the working folder. With no usable copy (`NotCopiedError`) the tool says the file was not copied.
- A server the chat runs for itself is not shared, and `read_chat_file` opens the path
  directly.
- `task_run` sends its spec's text to the gateway with the file's real path (`content` on
  `POST /api/taskrunner`), so the run uses what the chat read. A spec with another hard
  link is refused, as the Task Runner's own reader does. An inline spec names no file.
- `decision_card` (on `kirocrew-mate`) may name a file in more than one place, so each
  place has a copy of its own. The child stops at a file it cannot give, or past the 20 MB
  one card may hold, as the tool does. A card that names no picture starts no child.
- A browser `upload` ends in the gateway, not in the server, so its copy is a kind of its
  own (`browser_harness/upload_copy.py`): one sealed file with every file the call names,
  under the same token. The `browser` tool passes the token on and removes the copy when
  the call ends. See [browser](../system-specs/modules/browser.md), "Who reads an
  `upload`'s files".
- This covers a chat whose engine starts its `kirocrew-core` stub.
- With the runtime fabric on, a chat served on the shared HTTP front has no stub, and the
  front starts the child (`http_sent_file.naming_sent_file`) with the `sent_key` of that
  chat's own daemon connection, for an `upload` and a card's pictures too. It wraps the child with what the chat's engine was wrapped
  with, which the grant's `launch` names, so the child opens what the chat can open. Where
  Crew's sandbox was on the engine and cannot be put on the child, or the grant names no
  launch, nothing is copied. A relative path is one in the chat's folder: the front makes it
  absolute in the call too. A cancel that arrives during the copy stops the call before the
  server gets it.
- With it on, `kirocrew-core` runs each call on a step thread
  (`mcp_shared_dispatch_fabric.LoopFabric.wrap_call`), which gets the call's `_meta` with it.

**Wire.** The `registered` reply carries the daemon's `code_fingerprint`.
A stub whose `--server` names one of Kiro Crew's own MCP servers and whose
target argv names its managed subcommand also puts its `stub_code_fingerprint`
on the Register frame and requires the two values to match exactly before it
keeps the broker connection. A missing value identifies
a pre-fingerprint daemon; a different value identifies another installed code
generation. Either condition closes that connection. At cold start the stub
takes its normal per-session `fallback_exec`, so a package upgrade cannot leave
current MCP servers consuming stale caller-identity or directive frames. On a
mid-session reconnect no exec remains (`initialize` is long consumed), so the
stub refuses that generation terminally -- the same ending as the `poolable_ack`
and `tenant_nonce` refusals -- rather than retrying a daemon that is up and will
keep answering the same way for the whole reconnect budget. This is a protocol
compatibility check, not an authorization proof. Third-party targets send no
`stub_code_fingerprint` and retain their existing binary-version pooling and
old-daemon compatibility.

**Fallback identity.** `fallback_exec` keeps the stub's session token
(`KIROCREW_STUB_SESSION_TOKEN`) only when the target passes the same
`_spawns_own_control_plane` vetting gatewayd applies before it hands a pooled
backend the token: control-plane name, managed binary by real path, exact args,
no loader or `PYTHON*` overlay in the child env (Kiro Crew's own pinned UTF-8
values excepted), and no import root shadowing `kiro_crew`. The env vetted
there is the one a kept token's child gets: it has no inherited
`PYTHONUNBUFFERED`, which a service manager often exports to the whole runtime
and the pooled resolver removes too, while a declared one stays and still costs
the token. A target that loses the token keeps its env unchanged. A kept token also
gets `PYTHONSAFEPATH` (and `PYTHONNOUSERSITE` unless user-site holds this
package). Every other target has the token removed, so a third-party binary
never inherits it. Without the token a fallback control plane relies on the
kernel peer check alone, which cannot name the session on a runtime hosting
several sessions or over TCP, and every policy read is refused
`identity_unattested`.

With the Runtime Fabric on, an engine hosts several sessions, so an inherited
loader or interpreter key must not cost the token. For a Kiro Crew server name the
fallback drops every inherited `LD_*`, `DYLD_*` and `PYTHON*` key before the same
vetting, as the pooled resolver does (`stub_fallback_fabric.pooled_launch_env`). The
pinned UTF-8 values stay, a key the server's config declares stays and still costs
the token, and the token never enters an env that holds an inherited one. Some
installs start only with such a key, for example a shared `libpython` found through
`LD_LIBRARY_PATH`. So when a key other than `PYTHONUNBUFFERED` was dropped, the stub
first runs the vetted command with `--help`, without the token, for at most 10 s
(`startable_env`). The stub's loop runs meanwhile, so a stop during the trial ends it and
starts no server (`serve`). `--help` imports the whole CLI, which holds what the servers
import, and writes nothing. If it fails, the server starts with its inherited env
and no token, as with the switch off, and a warning names the keys. If it is still
running at 10 s, the host is slow, and the clean start goes ahead. A session left
without the token stays so until its servers start again: nothing restarts a direct
server when the daemon comes up.

`REGISTERED_CAPABILITIES` carries `spawn_queue`. A stub that saw it
sends `{"type": "ensure_backend", "wait_budget_secs": N}` and the daemon queues
the spawn for `min(N, spawn_queue_wait_secs)` LESS
`_QUEUE_REFUSAL_MARGIN_SECS` (capped at half, so the subtraction is strict for
any N), writing
`{"type": "queued", "position": p, "capacity": c, "in_flight": i, "waited_secs": w}`
every 5 s; a stub that did not negotiate it sends the bare frame, never sees
`queued`, and its gate wait is bounded at 20 s so its own 25 s pre-flight timer
still governs. The margin is the same property as that 20 s: **the daemon has to
give up first.** The stub starts its timer before it writes the frame and the
daemon starts its own only after reading it, so equal budgets -- which is what
the shipped defaults are, 600 s on each side -- expire on the stub first, and a
stub whose budget expires runs the per-session `fallback_exec` that a `capacity`
refusal exists to withhold, charged to nothing. Raising `spawn_queue_wait_secs`
above the stub's constant is harmless for the same reason: what the stub asked
for caps the answer before the margin is taken off it. While any acquire or respawn waits, the connection handler keeps
reading (`_await_answering_pings`): bridge pings get their `pong` at once and
any other frame is parked and processed in order afterwards, so the stub's
liveness monitor never declares a queued daemon dead -- bounded in both
dimensions by `_MAX_PENDING_FRAMES` / `_MAX_PENDING_BYTES`, the same guard class
as `backend._STUB_INBOX_MAXSIZE` in the reverse direction, because only the main
loop drains the park and it cannot run until the wait returns; past either bound
the pending acquire is cancelled and that ONE connection is dropped so
co-pooled sessions survive. `rejected` frames carry
`class`: `capacity` (resident pool full, host budget exhausted, wait budget
spent, breaker OPEN, a fork refused for memory/descriptors) with
`retry_after_secs`; `compat` (a pooled target this daemon cannot run or map);
`isolation` (a private target it cannot launch). `fallback: true` rides
`compat`/`isolation` and NOTHING else, on every wire shape: it authorises the
stub's own per-session exec, and a stub that never negotiated `spawn_queue`
closes its socket before exec'ing, so the charge `_reply_rejected` takes is
released at that EOF -- before the process it pays for exists -- and N
simultaneous `capacity` refusals would leave N backends the host budget never
sees, which is the unbounded fan-out admission exists to end.
**The compatibility cost is deliberate and falls on the pre-`spawn_queue` stub
alone.** It cannot read `class`, so it reads the untagged refusal as terminal and
exits 1 with `initialize` unanswered: kiro-cli reports that server as failed and
that ONE session loses its tools until the retry, where before it would have run
an unaccounted copy. **The bound is on the refusal ARRIVING inside that stub's own
pre-flight window**, which is 25 s in the pre-upgrade binary: a refusal later than
that reaches a stub which has already given up waiting and exec'd on a path that
reads no frame, so the exec is unaccounted however the frame is tagged. What keeps
the daemon inside the window is `_LEGACY_SPAWN_WAIT_SECS`, pinned strictly under
25 s. It bounds the GATE wait only, so a refusal raised after the permit — a full
pool or an open breaker, past up to `_MAX_SPAWN_DRAIN_RETRIES` spawn-and-initialize
rounds — can still exceed it; that residual is the reason the pin exists rather
than a claim it removes. The refusal is recorded on both sides -- `_audit_pool_rejected`
on the daemon, a `terminal:` line in `stub_fallback.jsonl` that
`fallback_counts()` keeps separate from real fallbacks in the `stats` reply -- so
the degradation is observable rather than silent. A stub that DID negotiate
`spawn_queue` pays nothing: it keeps its transport and answers `-32001` below.
`compat` is not refused with it, because there the host is fine and the exec is
the topology the connection asked for; refusing it would strand every session
behind a daemon whose target map drifted. The stub (`stub.py`) negotiates
`spawn_queue` on all three of its paths -- cold-start `ensure_backend`, the
`_reconnect` replay (which pre-flights before replaying `initialize`, and
retries a `capacity` answer within its remaining budget) and the bridge (where
a `queued` frame during a respawn counts as proof of life like a `pong`) -- and
renews a 25 s SILENCE timer on `queued`/`keepalive`/`pong` rather than running a
fixed deadline, bounded by its 600 s reconnect budget -- inside which the
daemon's own wait always ends, per the margin above. The `capacity` rejection
that ends the wait is answered to kiro-cli as JSON-RPC error `-32001` with
`data.class` and `data.retry_after_secs` on every request, the stdio transport
left open (`_serve_capacity_refusal`): the session is told the gateway is full,
not that the server crashed, and no exec is run. The `stats` frame carries an
`admission` snapshot (gate capacity/in-flight/queued/outcomes, budget counters).

### Shared servers over loopback HTTP

On KAS (`ACP_BACKENDS_HTTP_CREW_MCP`) a session's broker stubs reach the engine as
`http` elements, not stub processes: Kiro Crew's control-plane servers
(`kirocrew-core` and `MANAGED_STUB_FOLLOWERS`), and every server main's sharing
rule stubbed for the session's agent (a person's server they shared). Which servers
is that rule's alone: the stub entries `pooled_session_servers` hands the session,
so a grant names a person's server only for a session whose own spec declares it,
and a confined session (no overlay, no socket) has none. A `--refuse` stub stays a
stub. `AcpRuntime._own_stub_session` calls
`mcp_gateway.http_session.serve_over_http` after the claim: it mints a per-session
token (never the stub token, which rides an `env` pair), sends an `http_grant`
control frame naming the session's caller, its runtime pid and start token,
each server's stub argv and the session's folder (`work_dir`, as its claim
carries it: a first grant records it like a claim, and the re-grant after a
restart, which replays the frame, only when the session has no folder yet, so a
third-party call is scoped to it even when the claim was not applied), and on `http-granted` replaces each stub element the
answer's `served` list names with
`{"type": "http", "url": "http://127.0.0.1:<port>/mcp/<server>", "headers":
[Authorization: Bearer <token>], "_meta": {"kiro": {"oauth": {"redirectUri":
"http://127.0.0.1:<port>/kiro-mcp/oauth/callback"}}}}` (`http_session.http_element`).
The answer's `running` list names the served servers whose shared process has answered
its `initialize` (`http_front_probes._past_handshake`); what a new chat is told of them
rests on it ([A server that is still starting](#a-server-that-is-still-starting)).
`<server>` is the name percent-encoded as one path segment: a key a person wrote into
their own agent spec reaches the stubs as written (`@org/server`), and the front's
one-segment route hands its handlers the name decoded. A server named `.` or `..`
keeps its stub: every client folds such a segment out of the URL.
The pin is there because KAS binds a loopback OAuth callback listener on port 0 for
every http element it connects and holds it for the connection's life, unless
`oauth.redirectUri` pins it; then it binds only when a browser sign-in starts. While
the gateway lives, such a sign-in cannot listen on the front's own port. The gateway
holds that port for its whole life, and the front answers no client registration, so a
401 fails before any sign-in. Once the gateway and gatewayd are gone, another program
can take the port; what that leaves is in
[security.md](../system-specs/modules/security.md#mcp-http-endpoint-for-a-sessions-shared-servers). Without the pin a session held one listener and one connection
per element: 15 elements a session ran out of Linux's 28232 local ports near 947
sessions. A person's own remote http server, a stdio entry and a stub are not
changed. KAS 0.66.111 and later honour the field (measured on
0.66.111, 0.66.117 and 0.66.119: 0 listeners). 0.66.95 and 0.66.102, the engines
kiro-cli 3.2.0 to 3.3.0 bundle, drop it: their elements still connect and keep one
listener each, as without the pin. Anything short of a grant keeps the stubs, and an
answer with no `served` list (an older daemon) converts the control plane only. A start
that finds no gatewayd, or one whose front is not up yet, asks again for up to 10 s
(`http_session._start_grant`). At the gateway's boot gatewayd is up while the agent files
are still rewritten, and a start that asks before its list of servers is there waits in
gatewayd for that list
([daemon lifecycle](../system-specs/modules/mcp-gateway-daemon-lifecycle.md#with-the-runtime-fabric-on-the-daemon-starts-beside-the-boots-rewrite)).
A stub that finds no gatewayd runs its server under the
engine, and an engine that holds several chats leaves Kiro Crew's own servers no way to
tell which chat calls, so they refuse every call. The starts after one that waited in vain
do not wait until a daemon is spawned again, and none waits when no daemon follows the one
that stopped (`http_listener.next_daemon_due`; `test_mcp_http_grant_waits_for_daemon.py`).
gatewayd always serves the control plane, told by its launch and not by its name: at the
grant a server under one of Kiro Crew's own names is asked the check a spawn makes
(`control_plane._spawns_own_control_plane`, or the answer the running backend already
carries; `http_front_probes._own_servers`). One that fails it is another server and keeps
its stub, which the engine starts or refuses as on main
(`test_mcp_http_front_attested.py`). It serves a person's server when the
shared backend that server's register would attach to is up (`pool.shared_backend_up`; a connection asking for its own backend, or one a
hazard retreat sends to one, is never up). A server kept one copy per chat is served
that copy where the grant carries its engine's launch, and one whose hazard retreat
cannot be told counts as kept per chat.
A backend that is down does not keep a stub by itself. Nothing starts a person's server
before a chat asks for it, so the first chat after a start finds every one of them down. Its
grant serves them all the same and starts none (`http_front_probes._startable`): the
engine's own `initialize` starts the backend, once the session's verdict (below) is named.
When that start is refused, the front does what the stub would
(`http_front_probes._fall_back`). For `compat`/`isolation` the chat gets its own copy, from
the engine's launch in the grant, for as long as the grant lives. For `capacity` the
`initialize` gets the stub's typed error and nothing is started. So "this server cannot be
shared" and "the host is full" stay apart. Any other failure is a `503`, and so is a server
that may not run as a copy, which the next `initialize` asks for shared again.
Where gatewayd refuses every shared start (a host with no sandbox backend), the first chat's
copies list their tools only after that refusal, so its first message can go out without
some of them. Its second has them all, and so has the first message of a later chat.
A server whose backend is down keeps its stub where the front could not do that: gatewayd
has no target to start it from, the grant carries no launch a copy can be made from, or its
declared env opts out of a start at the first call (`per_chat_copy.keeps_its_stub`).
One with a vault secret is served: its stub has no process of the chat's own to run either.
It keeps its stub too while the last verdict named here handed the servers back
(`http_rule.hands_back`), since each such chat has its set sent again before its first turn.
`test_mcp_http_front_first_chat_fabric.py` pins these rules.
A session left on a stub the front could serve, because of one of these or because gatewayd
itself was down, moves once: at the start of a later turn the
gateway asks gatewayd what a grant would serve now (an `http_grant` frame with `ready`,
which grants nothing), and if anything, main's MCP re-injection closes the session and
loads the same id with those servers on the front (`acp.front_upgrade_fabric`). That load
connects every server of the session again, and the engine rebuilds the session's tool list
at each, so a session with more than `SERVERS_AT_A_TURN` (12) servers keeps its stubs, as
on main. Not at the first turn after a start, nor at one sent again because the last got
no answer (a throttle), not while the chat holds live work
(`session_hibernate.holds_live_work`), not on a surface that runs no turn again whose
session was lost (Slack and Discord chats keep their stubs), and once per chat; a
re-injection that found nothing to change does not spend it. A set that cannot be
composed leaves the chat on its stubs and the turn runs: main refuses a turn whose
config change could not be applied, and no config changed here
(`front_upgrade_fabric.given_up`). A config change that lands while the move is being
decided ends the move: the change is applied or the turn refused, and it stays owed, as on
main. A session with no recorded set, which main closes
before it composes, and one the re-injection would take off its shared engine, are not
moved. The move's close ends every MCP
server of the session, so a chat that has called a server which is not Kiro Crew's own
since its start is never moved: an open page or a login there would be gone with nobody
told. It keeps its stubs until its session ends, as on main. The runtime's reader notes
the call from the engine's `tool_call` updates (`front_upgrade_fabric.note_call`,
`test_mcp_http_front_leaves_stubs.py`). gatewayd opens no
person's server only to start it: an open that sends no `initialize` holds a spawn
permit for the gate's whole window (`SPAWN_PERMIT_INIT_WINDOW_SECS`, 30 s), ahead of
Kiro Crew's own servers a session start waits for. A re-grant after a restart (the
frame carries `regrant`) serves every server in it, since that session already holds
http elements, but opens none of them ahead (`_open_ahead`), so the rule above holds
after a restart too.
A server that is not Kiro Crew's gets main's answer under the organization's sandbox
rule: each request on the front waits for the session's verdict (at most 20 s), is
served only when no sandbox is asked for. Where one is, running or not, the engine
decides as on main: the session's entries are sent again as main's before its turn, and
the chat keeps them so across a hibernation. A server that declares `waitForReady` stays
its stub. Under a declared MCP registry the front replaces nothing. Kiro Crew's own servers (every
`KIROCREW_BIN_MCP_SERVERS` name, the set main's rule path serves over its loopback web
entries) never wait and are refused only where the engine could not read the rules,
where main's start stops. The gateway names the verdict from the two rule
frames the engine sends before it answers `session/new` (`http_rule`); the full rule is
in [mcp-gateway-daemon-lifecycle](../system-specs/modules/mcp-gateway-daemon-lifecycle.md#the-organizations-sandbox-rule-on-the-http-front).
The front's listening socket is the gateway's (`mcp_gateway.http_listener`): bound on
`127.0.0.1:0` with neither `SO_REUSEADDR` nor `SO_REUSEPORT`, held open for the
gateway's whole life, and handed to each gatewayd it spawns (`--http-listen-fd`: a
descriptor from `pass_fds`, or on Windows `0`, the socket's duplicate written to the new
process's stdin). So the port is never free while the gateway lives, even with no
gatewayd running (the kernel holds up to the backlog of handshakes until the next one
accepts; where none is to come, sharing being switched off, the gateway takes each
connection and closes it, so a call of a turn that still runs fails at once, and it
answers only the client that asks for the rest of a call the stop cut: that call's
error, "it may or may not have executed"), and a token is only ever honoured on a listener that has been ours since it
was minted. gatewayd adopts the handed socket only as an IPv4 TCP socket bound to
`127.0.0.1` (`http_listener.adopt_handed`, the fence on every platform) and not
inheritable once taken. Where the kernel answers, it must also report the socket
listening, a check on the hand-over; macOS refuses that question (`SO_ACCEPTCONN` fails
with ENOPROTOOPT), so there a bound socket is taken whether or not it listens and the
front's own start puts it in the listening state, accepting nothing before. The one
hand-over (`http_listener.spawn_args`, from `bind_listener`) always listens first. A gatewayd handed no socket runs no front, and the gateway grants nothing
on a daemon that is not the one it spawned with its socket, or that answers on another
port: those sessions keep their stubs. Linux, macOS and Windows
(`http_listener.SUPPORTED`, read where `_own_stub_session` chooses http or stub).

Three things differ on Windows, and none of them shows to an engine:

- **The hand-over.** `socket.share(pid)` makes a duplicate that one process can open, so
  the gateway writes it to the stdin of the gatewayd it just started and closes the pipe
  (`http_listener.hand_over`); gatewayd reads it to its end. No data, or data that is no
  socket, is a gatewayd handed none. Chats that already hold the front's URL would then have
  no tools until the next daemon, so such a gatewayd names `front_missing` in its pong, and
  the gateway answers with an `http_listener` frame holding another duplicate, on that
  pong (within about a minute of the restart) and before it grants its sessions again; a call
  that waited meanwhile is answered then. gatewayd takes the frame from
  its owner only and starts the front on it (`gatewayd_fabric.take_listener`). The pid must be the daemon's own, and a virtual
  environment's `python.exe` is a launcher with the interpreter as its child, so the
  gateway starts that interpreter itself (`http_listener.launch`).
- **The bind.** The socket carries `SO_EXCLUSIVEADDRUSE`: without it Windows lets a socket
  with `SO_REUSEADDR` take a port that is held. Its queue of clients that wait for the next
  gatewayd is 4096 long, as elsewhere, only when asked for with `SOMAXCONN_HINT`; a plain
  `listen()` number gives 200 and the next client is refused.
- **Who accepts.** Every duplicate is the same kernel object, and Windows ties a socket for
  good to the first completion port that uses it. asyncio's loop accepts through one, so
  the second gatewayd could never accept. A thread waits on the listener with `select`,
  accepts, and gives each connection, a socket of its own, to the loop
  (`http_front_accept`). `http_front_stop` starts and stops that site as it does the
  loop's.

A Windows server that is not on the front (a kept stub) still runs a relay process. With
the fabric on, a relay that has started to bridge gives up the console Windows made for
it alone, and with it its `conhost.exe` (`platform_compat.leave_own_console`); before that
it may still have to run the server itself, which shares that console.
gatewayd (`mcp_gateway.http_front`) serves that socket only, accepts a grant
only from the peer the kernel names as its owner (`facade._OWNER_PID`), and
answers `401` with no body for a missing, unknown or revoked token, a `Host` that
is not its own loopback address, or any `Origin`. A grant ends with
`http_revoke`, or when its runtime pid is gone or carries another start token;
gatewayd sweeps for such grants every 30 s (`http_front_stop.sweep_gone`, one
probe per engine process, on a worker thread), since a
virtual session's in-process socket never fails a write, and closes their sessions.
One grant keeps at most the larger of 32 and twice its servers open MCP sessions,
closing the oldest past that.
The front is seven modules. `http_front.py` is the import path and owns the grants, the
state, the virtual session and the request handlers. `http_front_handshakes.py` holds which sessions a grant keeps. `http_front_probes.py` holds what a
grant asks (is a server's backend up or can it be started, is it kept one copy per chat) and
how a shared server's session opens, ahead of any request or at the engine's `initialize`,
with what a refused start gets. `http_front_budget.py` holds the descriptors its
connections and sessions share. `http_front_stop.py` holds what ends things (a
revoke, the sweep, room in a full table, a closed session's socket drain, the front's
two-step stop). `http_front_stream.py` holds the event streams (the GET, and what a held call's POST opens with) and
puts KAS's answer limit in each `tools/call` to one of Kiro Crew's own servers, as a stub does from its environment (`naming_limit`, `mcp_reply_limit`, `test_mcp_http_front_reply_limit.py`). The last four read
every name they share with the front, their own functions included, as
`http_front.<name>` at call time (only `_handle_get` calls its own `_next_event`
directly, and the budget its own counts), so a patch on `http_front` reaches them; new front code goes to the module
whose job it is.
`http_front_accept.py` holds who accepts its connections (above).
The gateway sends `http_revoke` with the session's stub token when the session
unregisters (`runtime_session_registry.unregister_session`), and gatewayd drops
every grant carrying that token, and with them the token's claim and agent bindings
and, unless another live session names its key, its folder
(`identity_fabric.release_session`). A start whose grant went out before `session/new`
and that then fails or is cancelled sends it too (`http_session.revoke_on_failed_start`,
on `create_session` and `load_session`); a start that timed out sends it once its
late-start collector settles, unless the session it adopted holds the grant. The start
notes the grant before gatewayd answers it, so a grant whose answer timed out or was
cancelled is revoked the same way (gatewayd may have applied it after the gateway
stopped waiting). A revoke can reach gatewayd before the grant it names, as when the
start is cancelled while gatewayd still prepares the grant, so gatewayd notes every
stub token it was asked to revoke (at most 65536, the oldest dropped first;
`http_front._REVOKED_STUBS`) and refuses a grant for one of them. Each start attempt
mints its own stub token and a re-grant names only a live session's, so no live grant
is refused; a restarted gatewayd starts with an empty note, as with an empty table. The
gateway sends a revoke without waiting for it, and keeps each one until a gatewayd
answers `http-revoked` (`http_session._UNREVOKED`, by stub token, at most 65536, the oldest
dropped first): a revoke that met a full accept queue, timed out, was refused (the kernel
did not name the gateway as the peer) or found no daemon is sent
again, oldest first, at the start of the next re-grant pass, before any grant, so on that
daemon's next liveness pong or to the next daemon; the first not delivered stops that
resend until the next pass, and the re-grants go on. The pass reads each record again
right before it sends that record's grant, so a session that ended after the pass took
its list is not granted again, and a re-grant whose session ended while it was on the
wire is revoked again, owed the same way. So a stub token's revoke ends every grant of
it whatever order it and a re-grant reach gatewayd in, on every daemon
(`test_mcp_http_revoke_owed.py`). A full table (65536 grants) makes room by dropping
the oldest grant whose MCP sessions were opened and have all closed (one whose runtime is
gone is the sweep's); a grant not opened yet or with an open session is never
dropped, so with every grant live the new grant is refused and that session keeps
its stubs (`http_front_stop._make_room`). A restarted gatewayd has no grant,
while each KAS session keeps the URL and token it was given, so the gateway keeps
every grant it sent (`http_session._GRANTED`, by stub token) and grants each live
session again (`regrant_after_restart`) right after it spawns the next daemon with the
same socket, and on a liveness pong from that daemon; never to another daemon. When
turning sharing off stops gatewayd and starts none (no server left routed), every open
chat that re-sends its MCP projection (KAS) is marked to do so at its next turn
(`mcp_broker._apply_mcp_gateway_enabled`): its `http` elements name a port nothing
serves, and the re-sent projection gets no grant, so it keeps its stubs.
When a served server leaves the set, with others still served or not, KAS chats are marked
the same way, and a session of another harness runs a stub whose every call would fail:
one that relaunches for an MCP change
is marked too, and any other is reset, a busy one when its turn ends
(`mcp_broker_fabric.leave_ended_stubs`).
After a spawn the restarted daemon learns from a session's claim alone the token binding a stub's
identity rests on, the session's confinement and its folder (which a third-party server's
paths are scoped to), while a grant names its own caller and the restarted front holds
requests only for one grant frame's timeout from listen, moved by each re-grant it takes.
So the re-grant pass runs beside the claims, one lane failing logged and never stopping
the other, and a session that may need its claim is granted again right behind that
claim (sent once, by whichever lane reaches it first), never behind another session's.
The other lane sends those claims first, then the rest, then the agent bindings, and hands
over to the passes of `claim_replay.until_delivered` once the daemon refuses a frame or
does not answer one (with no session on the front it is those passes from the start). The
re-grants a daemon refuses for a while are sent again the same way
(`http_session.regrant_until_taken`): its front answers the requests it holds `401` ten
seconds after the last re-grant, and the next pong can come later than that. A
session's re-grant goes ahead of its claim only when the gateway knows nothing reads the
claim before the grant (`http_session.claim_may_wait`, looked up by the stub session
token both are kept under; no record means it may need it): a live grant of a start
that kept no stub, served only Kiro Crew's control plane, and is not confined, by the
start or by the claim (`test_mcp_gateway_claim_order_after_restart.py`,
`test_mcp_gateway_regrant_before_claims.py`, `test_manager_http_regrant_lanes.py`,
`test_mcp_gateway_restart_replay_side_by_side.py`). The pass sends one frame after another, sessions a person waits
on first (the grant's `caller.origin` is `person`), then a conductor's, then the rest,
each group in its old order (`_pass_rank`, `test_mcp_http_regrant_order.py`). A re-grant
that takes longer than `_SLOW_GRANT_SECS` (1 s; gatewayd reads the server's files, which
may be on a mount that hangs) holds no other up: the next starts beside it, at most
`_MAX_SLOW_GRANTS` (8) at once. One that runs out of time stays pending and goes last on
later pongs, where the first to run out again ends the pass. A projection a
person's turn re-sends (`apply_pending_mcp_reinjection`) loads with that turn's priority
(`cpu_lane.PRIORITY`), so the grant its load mints is a person's too. A conductor's own
turn, which its budget claim raises to the person's lane (`session_parts.claims._budget_claim`),
re-sends as a person's, the mark its cold start already mints; a worker's turn stays
background (`test_kas_mcp_reinject_priority.py`). gatewayd's `http grant recorded` line
names the grant's session key, origin and whether it is a re-grant. A record the daemon refuses to grant again on that socket is
dropped, and that session's servers answer `401`; one a daemon answered `no listener` for
(its front not up yet, or stopped) is kept for the next pong. Until that first pass is over the
restarted daemon holds a request no live grant admits (`_authorized_or_held`, on all three
routes), whether or not its body is all in: a body still arriving stays where it is, as
the rest of the connection does (a split POST is held and served like a whole one, and holds
no more than aiohttp's own read-ahead, about 128 KiB, which a whole body under that size
already held). While held, its connection reads nothing
(`transport.pause_reading()`, resumed at every end of the hold, a cancel included, unless the
transport is closing; one aiohttp had already paused is left to aiohttp), so a request
pipelined behind it is parsed and answered only after it, in order, and a client that goes
away during the hold is not seen until the hold ends. It is parked under its bearer's digest
(`_STATE["held"]`, an entry it removes as it leaves) and judged again once parked, when its
own token's grant is recorded (`_wake_held(digest)`: another token's grant wakes nothing, so
held requests cost a grant nothing), when the gateway says the pass is over, each record granted or dropped
(an owner-checked `http_grant` frame with `regrant_done`, sent once per daemon that
answers `http-regrant-done`, and again at the next ping when refused; it carries no grant,
and a frame with both is taken as the marker only), when
`http_session._GRANT_TIMEOUT_SECS` has passed since the front's start or since the last
re-grant it took (`_extend_regrant_window`: only a taken frame with `regrant: true`, past
the owner check, moves that end, never a first grant, so a session start cannot keep the
window open, and none moves it past `_REGRANT_WINDOW_MAX_SECS`, 120 s, from the front's
start, so a pass that never ends holds no request longer than that; a re-grant taken after the window already ran out opens it again,
still within that bound, and none moves it once the marker came; a held connection costs what it did, only for longer; at 275
sessions the pass took about 20 s, `test_mcp_http_front_regrant_window.py`), or at the stop (then
it is let go unanswered, its connection closed, as is every refusal of a stopping front:
see the daemon lifecycle spec), and answers `401` then if still no grant admits it: a connect in that window would otherwise
meet a `401` and the engine would drop that server for the session. A request `_authorized`
refuses for a reason no grant can cure (an `Origin` header, a wrong `Host`, no bearer) is
held the same way and still answered `401`: it costs only the wait.
The listener holds at most half the descriptor limit of connections (1024 where no limit
can be read; a small limit gives half of it, never below 1;
`http_front._connection_cap`). Those connections and the socketpair (2 descriptors) each
virtual session keeps share one budget (`http_front_budget.py`): together at most three
quarters of the limit, and a pair opens only while they stay at five eighths, so an
engine can still connect to the sessions it has; the last quarter is left to the daemon's
stub connections, backend pipes and logs. A pair is reserved in the step that opens it,
opens ahead of a request included, and given back as each end closes, whatever ended the
session (`test_mcp_http_front_budget.py`). With no room a first grant is refused, so that
session keeps its stubs (one descriptor here for each server), and an `initialize` past
that is answered `503`. Backends have their own ceiling (`host_budget`, 60% of the limit),
which this budget does not read, so a daemon full of both can still run out. A chat
of N servers holds about 3N + 1.5 descriptors, so at 65,536 five eighths is about 1,437
chats of 9 servers (5,461 of 2), and at 10,240 / 4,096 / 1,024 about 224 / 89 / 22 of 9.
Where no limit can be read pairs have no bound. A share of each line is kept for the
sessions a person waits on, theirs or their conductor's (the grant's `caller.origin`): a
background session's first grant is refused from nine sixteenths, and keeps its stubs. A
connection names its session only at its first request, so one accepted past seven eighths
of the connections, or past eleven sixteenths of the limit in all, is noted, and closed at
that request when the session is a background one, as one past the cap is
(`http_front_budget.turn_away_late`, `test_mcp_http_front_person_share.py`). A connection
is judged once, so a worker's open one is never cut for a person. With the
switch on gatewayd asks for a soft limit of 65,536 for itself at its front start, capped
at the hard limit (`gatewayd_fabric.start_front`): the gateway and its other children
keep main's 10,240, while every backend gatewayd starts inherits 65,536. A refused
connection is closed before its request is read (the client reads end of stream or a
reset), and gatewayd logs at most one line a minute naming the limit to raise. It runs on
the dashboard's hardened runner (`dashboard.slowloris`: a request's headers within
30 s, an idle keep-alive closed after 75 s), reads at most 24 request headers, each
with a name and a value of at most 2 KiB, and a 2 KiB request line before its token
check (`_MAX_HEADERS`, `_MAX_FIELD_SIZE`, `_MAX_LINE_SIZE`: about 98 KiB of input; at
aiohttp's defaults one connection could buffer about 2 MiB there), and
refuses with `400` a POST body that is not one JSON-RPC 2.0 message or that names a
`type` (the key the daemon's frame loop dispatches control frames on). gatewayd clears
the inheritable flag of the socket it was handed, so none of its children holds it.
Each `Mcp-Session-Id` is one virtual connection on `_handle_connection`
(`virtual=`): no peer check, the grant's caller as its identity, indexed under the
runtime so a claim still reaches it; pooling, admission, caller injection and
respawn are the stub path's. A new grant opens one such connection at once for each
granted server that is Kiro Crew's own or whose backend is up
(`http_front_probes._open_ahead`: register and `ensure_backend`, which starts
the backend), and KAS's first `initialize` of that server takes it: the grant goes
out before `session/new` and KAS asks for its servers only after that answers, so one of
Kiro Crew's own that was not running starts during `session/new` instead of after it.
A grant therefore names only what its session declares: `kirocrew-mate` leaves the list
before it is sent where no tool of it answers the session, and so does each server a
worker's `mcp_servers` selection does not keep (`placed_pooled_servers`).
The backend is told which chat the connection speaks for before it attaches
(`connection_fabric.name_caller`), so a `roots/list` sent before that `initialize` is
answered as for any local chat.
A re-grant after a gatewayd restart opens nothing ahead: the engine connected its
servers before the restart and may never initialize one again, so each session opens
at the engine's own `initialize` instead.
The engine also keeps each session's `Mcp-Session-Id`, which only the daemon before the
restart knew; a `404` for it makes KAS reset that server and tell the model the call may
not have run. So every daemon writes each of its sessions down for the next one before the
session's `initialize` is answered, and a kill right after the answer does not lose it
([the MCP sessions on file](../system-specs/modules/mcp-gateway-daemon-lifecycle.md#the-mcp-sessions-on-file)).
On a grant this daemon took as a re-grant (`_Grant.rejoined`, set only
when the frame's `regrant` built a new grant) a POST or GET naming an id it does not hold,
for a server the grant serves, is served on a session rebuilt under that id when the file
has it (`http_front._rejoin`): opened as an `initialize` would open it (a per-chat server on
the chat's copy), sent the `initialize` the engine opened that session with, then
`notifications/initialized`, then the request (`http_front._rejoin_init`). A shared backend
gets those params with the request's `MCP-Protocol-Version`, the version the engine speaks
on that session. A per-chat copy gets them whole, the engine's own version included (the
request's version only when they name none), as a first start of the copy sends them. The
copy's start records its answer under those params (`PerChatCopy._ensure_started` through
`per_chat_record.note_handshake`), and a later `initialize` on that copy is answered from
the record (`PerChatCopy.answer_from_record`) only when its params are the same. They are
when it comes from the same engine process, which sends one params object from every MCP
client (KAS 0.66.117), as a session load after an MCP change does. An `initialize` with
other params on a running copy finds no record, and the copy does not shake hands again, so
it is answered with an error (`gave no handshake answer`). A backend or a per-chat copy is
so never handed capabilities the engine did not declare, and a server request on a rebuilt
session reaches only that session, as on any other.
A session is not resumed when its server answers the handshake differently now, as a stdio
stub does not on its reconnect (`stub_link._replay_initialize`). Nor is one its client
deleted, or one that asked for a resource subscription, which dies with the daemon (a stub
refuses to reconnect for the same reason). Such an id, one not on file, a request with no
protocol version header, a failed handshake, or a first grant (whose unknown id is one this
daemon ended itself) gets the answer of any unknown id, `404` to a POST and `405` to a GET,
and the engine opens the server again; a DELETE never rebuilds. The session cap and the
grant check are unchanged, and an id is only ever looked up in its own grant's sessions.
There is one rebuild per id (`_Grant.rebuilding`), shielded from the request that started
it: every request naming that id waits for its handshake's answer, with no timeout of its
own, and is then served on it or answered as an unknown id. A per-chat id already in the
chat copy's table (another grant's live session there) is never rebuilt. A grant revoked
while a session of it opened, on this path or a first `initialize`, keeps nothing: the
session is closed and the request answered `401`.

Every shared server's session belongs to its grant from the start of its open, and a chat
copy's from its handshake, until the server answered that handshake or it closes
(`_Grant.opening`, `http_front_handshakes`), whoever waits for it: the first
`initialize` that took one opened ahead, a request opening one of its own, or a rebuild.
Only an answered session takes one of the places a grant keeps (`_session_cap`); one that
is refused, or whose client hung up, is closed. Past those places the oldest session of
the server that holds most is closed, so a server opened over and over costs another
server's only session nothing. That holds over a restart too: the sessions on file are
bounded by the same rule.
So it closes with the grant, at once: one still opening hangs up, and the per-key spawn
lock and the gate place its handler waited in are freed for another chat's stub of that
server. A private backend replaced before any handshake reached it (its agent was bound just
after it started, as after a daemon restart) gives its gate place back before its replacement
queues for one (`connection_fabric.free_start_place`). A session that finds no descriptors
free waits for some up to `ROOM_WAIT_SECS` (25 s, `http_front_budget.pair_when_room`) before
it is refused, because an engine does not ask again for a server that failed to connect. The same holds for a frame taken off a session's queue: before the front waits
for anything, a new frame is queued and each dropped server request's refusal is written,
and an event a dropped stream took and never wrote goes back to the head of the queue,
whose bounds count it from the take to the write (`EventQueue.take`).
A request of a session is its grant's from its arrival until it is sent (`_Grant.arriving`,
keyed by server, session and request id; a handshake names no session, and every server's
is numbered 0 on the one grant, so none is held there): a cancel,
or a session's hard stop, that comes while it waits for its session's rebuild or verdict
withdraws it, so no stop reaches the server ahead of its call. A call its client left or
cancelled may still be answered, so the next call under that id goes to the shared server
under a name of its own (`http_front_events.CallNames`) and never gets the first one's
answer; the record of such ids is bounded, and once one was dropped every later call of the
session does. A per-chat copy keeps a session subscribed to a resource while the server took
a subscribe of it or has yet to answer one, so a refusal that comes after its client hung up
still ends the hold (`http_per_chat.PerChatCopy._subscribing`). A shared server's request
is handed to the client under an id of the session's own, which names that run of the
server (`http_front_events.OpenAsks`): when the server is lost the client is told its
questions are void, whether or not a call still waits for the answer that says so, and a late answer to one never reaches the server that replaced it. A
close answers every question still open, read by the client or not, and the daemon hands a
server's cancel of its own request to the stub it asked (`connection_fabric.note_ask`; the
client's answer drops that route, `note_answered`).
A daemon stop closes a request that waits for its verdict unanswered, as every other
(`test_mcp_http_front_ownership.py`).
Responses return on the POST that asked; notifications
and server requests go out on the session's GET event stream. `server/discover` is
answered `-32601` so KAS initializes. KAS 0.66.117 keeps an http element's headers
in memory only (no file under its homes held the value on a test host).
Measured there, 32 chats calling `kirocrew-core`: 128 Crew MCP processes (8.4 GiB)
became zero per session, four shared backends and the daemon (0.42 GiB).

### Windows target command spelling

A bare Windows command resolved through `shutil.which` has its on-disk basename
restored before it is spawned or persisted. `which` can append uppercase `.EXE`
from `PATHEXT` even when the file is named `demo-mcp.exe`. Windows can open
that path, but a launcher that dispatches by its own basename with a
case-sensitive lookup can reject it. The repair
(`kiro_crew.env.resolved_command_casing`) scans the resolved path's parent
directory and substitutes the unique case-insensitive basename match instead of
canonicalizing the full path.

The three MCP server command resolvers share it, next to the `mcp_search_path`
they already share: the agent-config resolver (`agent._resolve_command`), the
dashboard probe (`mcp_discovery`) and the rewriter. The respawn lookup of a
gateway restart in `cli_server` (`_own_console_script` and the PATH fallback in
`_spawn_detached_gateway`) uses it too. Other resolvers of Kiro Crew's own
binaries stay outside it: the `kirocrew` lookup in
`agent._resolve_kirocrew_bin`, and the kiro-cli resolver, whose discovery
in `kiro_cli.py` does its own Windows `realpath`. So do the ACP adapter
ladders in `acp/launch.py` and `acp/harness/{claude,pi}.py`, which call
`acp/launch.py`'s `_normalize_exe_casing`. The agent-config resolver is the one that
matters most: its result is written as the spec's absolute `command`, and an
absolute command is accepted verbatim on every later pass, so an uppercase
spelling persisted once would look operator-authored to the rewriter forever.
Repairing at the resolver rather than at the write site also keeps the
provenance record's `emitted` value repaired, so `command_is_ours` still
recognises the entry and re-derivation stays enabled.

That narrow lookup preserves the lexical parent route (including a directory
junction) and a file symlink's own name. Explicit absolute commands retain the
operator's spelling, with one exception: `kiro_crew.env.saved_command_casing`
heals an absolute command whose stem matches the directory entry exactly and
whose extension differs only in case (`demo-mcp.EXE` -> `demo-mcp.exe`). That is
the spelling an older build persisted from `PATHEXT`, so it repairs itself on
the next rebuild; a stem written in different case is kept. An
edition-contributed absolute command gets the same heal in
`_extra_mcp_servers`, so every derived agent spec carries the on-disk spelling
too, not only the main agent's. Empty or
unresolvable commands remain unwrapped; an `OSError` while reading the parent,
or an ambiguous case-insensitive match in a case-sensitive directory, keeps the
`which` result. POSIX paths are unchanged. The normal cache-hit and
transient-keep checks compare the same normalized bare-command probes, so a
case-only rename invalidates a cached resolution without changing its alias
route. The normalized spelling is a rewriter fingerprint input, so a cached overlay
carrying another spelling is regenerated. Stub argv and the daemon target map therefore consume the same
command string.

The two Windows launchers that start a server child themselves, the KAS MCP
launcher (`kas_env_shim`) and the stub's direct-exec fallback
(`stub_fallback.py`), share `kas_env_shim.windows_child_command`. A bare name is
looked up by full path only in the absolute entries of the server env's `PATH`
(`PATHEXT` still applies), because a bare-name `shutil.which` and
`CreateProcess` both try the current directory first. A name found nowhere
starts nothing: the launcher exits unstartable and the fallback raises
`FileNotFoundError`. A command with a directory part starts its `PATHEXT` match
when one exists (`shutil.which` on the path, as cmd.exe does: `CreateProcess`
adds no extension to a path), else the path as given, and POSIX keeps
`os.execvpe`. The pooled backend spawn (`backend.spawn_backend`, except for a
managed control plane, which starts the binary the daemon attested), with the
Runtime Fabric on its per-chat copy (`per_chat_copy.spawn_copy`, the same
exception), and the dashboard probe start an absolute command through the same
helper on Windows, so a launcher `srv` with `srv.exe` beside it starts `srv.exe` on every launch
path. Before starting the child, the two launchers put their own process
in an anonymous Windows job with kill-on-close
(`kas_env_shim.windows_bind_children_to_self`), so a launcher that is
terminated without cleanup takes its server's whole tree with it instead of
leaving it running with no parent. Windows does not end a child when its parent
exits, so the launcher also waits on the process that started it (the engine,
one hop above a venv's `python.exe` redirector) from a daemon thread and ends itself, and so its job, once that process is
gone; a parent already gone when the launcher looks ends the launcher before
any server starts, and so does one whose pid Windows has already given to a
process created after the launcher or its redirector
(`windows_parent_identity.started_this_process`, which the channel servers'
host watch shares). A server may still detach a process by
asking for `CREATE_BREAKAWAY_FROM_JOB`, and a host that cannot make the job
starts the server without it. Each launcher then exits with its server's
status read as signed 32-bit (`kas_env_shim._child_exit_status`): Windows reads
the low 32 bits back, so a crash code such as `0xC0000005` reaches the parent as
itself, not as the KAS launcher's parent-gone status 1. Pinned by
`test/test_kas_env_shim.py` and, for the mapping itself,
`test/test_mcp_gateway_stub_windows_degrade.py`.

Each of the two records the lookup before it starts anything, with
`kas_env_shim.windows_child_resolution` (the same scan, plus which entry
matched) formatted by `program_resolution.resolution_record`:
`resolved program: command=<as given> path=<file> via=<how>`, where `via` is
`path[<index>]`, `given` or `not_found` (path `-`). The launcher prints it on
its stderr as `kirocrew: MCP server resolved program: ...`, the stream its
unstartable line uses; the fallback logs it at INFO as `fallback: ...`. A miss
is recorded before the refusal. The line carries no arguments or env values,
and the home folder is written `~`. Pinned by `test/test_program_resolution.py`.
With the runtime fabric on, on Windows only, the lazy launcher (`kas_mcp_lazy`) is a
third: it prints the same line on its stderr from its own copy of the lookup and the
format, pinned by `test/test_kas_env_shim_windows_copy.py`.

### Stub argument transport

Generated overlays carry backend arguments as a base64url-encoded UTF-8 JSON
string list in `--target-args-b64`. Pool-identity environment names use the same
codec in `--pool-identity-env-b64`. The encoded alphabet contains no shell
metacharacters: a Windows CLI can reparse the launch through `cmd.exe` without
turning a delimiter into a pipeline. Empty arguments, Unicode and literal pipes
retain their original boundaries. This is encoding, not encryption; arguments
remain visible on the command line, and the longer representation still counts
against the host's command-line length limit. On Windows, generation warns
with the server name and command length when the base stub command reaches
cmd.exe's 8,191 UTF-16-unit limit; it never logs the argument payload or rejects
a launcher that can use a longer command. Per-session additions can grow the
command further.

The stub decodes before both fallback launch and command hashing. The rewriter's
daemon target map decodes identically, preserving the hash used to select a
backend. Encoded flags take precedence when present; malformed payloads fail
rather than falling back to different arguments. Legacy `--target-args`,
`--pool-identity-env` and `--target-args-sep` remain readable, and a cached
delimiter-based overlay fails the rewriter fingerprint and is regenerated. The
rewriter and stub must come from the same package; a stub that predates the
encoded flags cannot consume them.

Encoding the backend arguments alone leaves the rest of the stub's metadata raw:
the target executable path, work dir, socket, env sidecar path, server and agent
names and the `autoApprove` JSON. `cmd.exe` expands `%NAME%` for any NAME set
in its environment inside any of these, quoted or not, and offers no escape for
it on a `/c` command line -- measured natively, `python%X%.exe` reached the stub
as `pythonexpanded.exe` and the tool name `read%X%` as `readexpanded`, so the
stub launched a different executable and registered a different approval hash
than the daemon computed from the operator's spec. The overlay therefore carries
the stub's whole flag list as ONE envelope, `--stub-flags-b64`, using the same
codec; inside it the flags keep their plain spelling. `stub._parse_args` and the
rewriter's `_collect_target_env` splice the envelope back through
`hashing.expand_stub_flags` before reading, so a plain-flag overlay written by an
older rewriter parses through the same path and hashes identically. The
per-session `--channel-id` appended by `session_servers` rides its own envelope.
The parser itself is `stub._flag_parser`, which reads nothing but the argv it is
handed. `stub.read_stub_flags` runs it over an `mcpServers` entry's `args` without
starting the stub, and `acp/session_shared_stubs.py` reads `--poolable` and
`--refuse` that way.
A cached plain-flag overlay fails the rewriter fingerprint and is regenerated. The
interpreter path in the entry's `command` is the one value the codec cannot
cover: the CLI runs it, not the stub.

### A settings server is pooled only into an agent whose `tools` names it

The rewriter wraps each stubbed stdio server of `~/.kiro/settings/mcp.json` into the
overlays of the agents that read that file (`rewriter_spec._injectable_settings_servers`),
and `session_servers.pooled_session_servers` sends every wrapped overlay entry at
`session/new`, where the session mounts it without asking `tools`. So a settings
server enters an agent's overlay only when that agent's `tools` names it (`*`,
`@server` or `@server/tool`, under the raw key or its alias; `rewriter_spec._named_in_tools`),
the allowlist a mirror applies to its own stubs (`session_mcp.ToolsAllowlist`), and an
agent with `includeMcpJson: false` gets none. A server left out is one the agent's `tools`
cannot reach anyway; with `includeMcpJson: true` the host's own `mcp.json` merge still
starts it, unpooled. The exception is a server whose env holds a `secret://` reference
(`rewriter_env._must_stay_wrapped`): that merge would start it with the literal
reference, so an agent whose `tools` leaves it out gets a refusing stub instead
(`rewriter_spec._refusing_stub_entry`). Sent at `session/new` like any stub, it outranks
the merge; it runs `stub --refuse`, which starts nothing, never reaches the gateway and
answers as a server with no tools (`stub_link._serve_refusal`). It names no target, so
`gatewayd` is handed none for it, and another agent's approved launch of the same server
cannot serve this agent. KAS needs the same on its custom agent: its `includeMcpJson: true`
mounts every MCP tool on top of `tools`, so `acp/kas_agents.py` forwards that flag only
as `false`. The opt-in still decides which `mcp.json` servers a KAS agent may start:
`acp/harness/kas.py` stamps the spec's own `true` (`kas_settings_mcp.stamp_settings_mcp`),
and `kas_settings_mcp.excluded_whole` reads it there, so a `tools` ref still reaches its
server.

### A stub lists the tools `tools` grants

On kiro-cli a stub sent at `session/new` outranks the spec entry it shadows, so the stub
holds the server to the agent's `tools` the way the spec entry would: `@server/tool`
lists that one tool, and `@server`, `@server/*` or `*` the whole server. When every ref
to a stubbed server names a single tool (`mcp_refs.per_tool_grants`, read under the
stub's own name, the one the session sees), `rewriter_spec._build_stub_entry` writes
those names on the stub as `--granted-tools`, and the stub narrows each `tools/list`
answer it forwards to them (`stub_bridge.StubSession`), the refresh after
`notifications/tools/list_changed` included. Two servers that publish the same tool name
keep their own grants, since each stub reads only its own. Crew's own servers
(`KIROCREW_BIN_MCP_SERVERS`) carry no flag: they read per-tool refs themselves under
`managedToolPolicy`. The flag stays in the stub: the Register frame does not carry it,
the PoolKey does not hash it, and gatewayd's shareability read and tool scopes still see
the backend's whole list. An unreadable flag lists every tool and logs a warning. A stub
that runs the server itself, a per-chat session's or one the gateway cannot serve, keeps
the server as its child behind the same check (`stub_fallback._fallback_filtered_child`)
instead of exec'ing it, since the exec would list every tool; a stub with no flag still
execs, unless its env tells it to remove tool annotations (a codex session's stub,
`mcp_gateway.STUB_DROP_TOOL_ANNOTATIONS_ENV`), which keeps the server as its child too. A `tools` edit reaches a shared server's stub with no restart: the declaration
watch's launch digests carry each spec's per-tool grant (`folder_use._launch_digest`), so
the watch rewrites the overlays in place, as for a server that only moved between specs.

The flag is for kiro-cli, the harness this stub shadows a declared server on (the
`tools` row of `src/kiro_crew/docs/agent-spec-fields.md`). A mirrored host and pi mount
a server `tools` names whole (`src/kiro_crew/docs/agent-spec-fields.md`, "`tools`
travels, but only at server granularity"), so each is handed its stubs without the flag
(`session_servers.whole_server_stubs`: the mirror arm of
`client_mcp_array._resolve_session_mcp_servers`,
`runtime_session_setup._mirrored_session_mcp` and pi's MCP handoff) and lists what a
declared server lists there, as before. So is KAS
(`runtime_session_setup._pooled_session_servers_and_ref_spec`): every agent of a KAS chat
reaches the session's one stub for a server, and KAS narrows each agent to its own
`tools` itself, so a flag holding the stub to the session agent's grant would hide from
a sub-agent a tool its own spec grants.

### Overlay scope: user-level agents only

The rewriter reads `~/.kiro/agents/` and writes one overlay per agent NAME, so the
overlay directory describes user-level agents and nothing else. kiro-cli also
resolves `--agent` against `<project>/.kiro/agents/`, which means a session can be
running an agent of that same name from a different file. `session_servers`
therefore takes the session's checkout: an agent the checkout declares has no
overlay, the lookup answers nothing, and the session launches the servers its
project spec declares.

Injecting the user-level stub instead handed that session servers the project
never declared, and left the project's own declaration of a same-named server
unlaunched, because a session-injected entry outranks the spec entry it shadows.
The scope reaches `pooled_session_servers` and `injection_server_names` through
one guard, because the second is what a mirror withholds from its own projection:
a name withheld but not injected costs the session that server entirely. Which
names a checkout declares is read from `agent_discovery.project_agent_files` and
`project_agent_name`, the same pair `acp/session_mcp.py` resolves the session's
agent spec through, so the two cannot disagree about which file the session runs.

Those servers run unpooled -- outside the pool, outside caller-identity
attribution, outside broker governance -- the same direction every other
unvouchable stub takes here, and the lookup says so at WARNING rather than debug:
this is an ordinary configuration rather than an error path, so at debug the
governance downgrade would be exactly as silent as the defect it replaces. Brokering them instead is not an overlay change:
`gatewayd` resolves a backend command from `KIROCREW_MCP_TARGET_<SERVER>` in its
OWN process env, written at daemon launch from the rewriter's `target_env`, and a
stub never tells the daemon its target. An overlay written for a project agent
after launch therefore has no target the daemon can resolve, so closing that half
needs a channel for a target the daemon was not started with.

One host is the exception, and for it the scope must NOT be applied. KAS projects
the agent spec itself (`acp/harness/kas.resolve_projected_spec`), nearest-first, but
a checkout's spec never supplies a server there: a name the user level declares
resolves to the user-level spec, and a project-only agent gets no servers, so the user-level servers
ARE the ones a KAS session runs even when the checkout declares that name. Scoping
its lookup would collapse the
stub set to empty, the projection would declare the user-level servers
un-subtracted, and they would run outside the broker while the operator has the
gateway switched on -- the governance loss inverted. Membership lives in
`ACP_BACKENDS_USER_LEVEL_AGENT_SPECS_ONLY` and is read through
`agent_sdk.backends.overlay_project_scope` rather than as "is KAS", so a host added
later that reads the user level alone joins the set instead of needing a branch.
The KAS harness's own call passes `work_dir=None` for the same reason, which keeps
both halves of that session -- what is injected and what is withheld -- on one
answer.

The checkout is only half of that scope. `project_agent_files` scans the `*.json`
and `*.md` spec forms alike, because whether a checkout's spec may be projected is
a governance question for its consumers rather than a question of form; this
lookup is narrower, since it is deciding whether the agent the session RUNS came
from the checkout. kiro-cli discovers `*.json` in a checkout, so a project
`foo.md` with no JSON twin must not suppress a user-level `foo.json`'s stubs: that
would leave the servers kiro-cli does activate running with no pool, no
caller-identity attribution and no governance, which is the same loss this scope
exists to prevent, reached from the other side. `overlay_project_scope` therefore answers
in keywords -- the checkout together with `markdown_specs` -- and every call site
splats that one mapping, so no site can take the checkout without its format rule.

`markdown_specs` is `has_mirror`, the same registry read both call paths already
use to decide whether a projection happens at all, because the hosts genuinely
disagree and each answer is right for the host holding it. A MIRRORED host's array
is composed by Crew from a spec `acp/session_mcp.py` resolves through
`project_agent_files`, which honours the markdown form: a project `foo.md`
declaring `gitlab` comes back from `_agent_spec_for` with that server. For those
hosts the markdown file IS the agent running, so its shadow must suppress the
overlay -- otherwise the user-level `foo.json`'s stub survives, outranks the
project's own declaration, and mounts that stub's command and credentials under the
checkout's agent. A host with no mirror resolves no project spec through Crew at
all, so it takes the JSON-only answer for the same reason kiro-cli does.

`ACP_BACKENDS_MARKDOWN_AGENT_SPECS` -- a host reading the markdown form from a
checkout itself -- is deliberately not OR-ed in, because its only member also reads
the user level alone and leaves with no checkout, so the term would have no caller
able to reach it. `test_agent_sdk_capabilities` pins that containment, so a host
which breaks it fails there naming the decider.

That kiro-cli discovers project `*.json` and not project `*.md` is MEASURED on the
shipped binary rather than read off a document, because the documents disagree: the
vendored upstream reference describes the IDE 1.0 / CLI 3.0 schema and says the
filename without `.json` or `.md` becomes the agent name, while
`agent_spec_format`'s own header records markdown as the v3 engine's form. On
kiro-cli 2.22.0, `kiro-cli agent list` run inside a checkout holding both
`probe-json.json` and `probe-md.md` lists exactly one workspace agent, `probe-json`;
`probe-md` does not appear. A newer CLI that does discover project markdown would
make this backend a member of the markdown set, which is the condition the
containment pin names. That measurement is not a one-off: the
`KIROCREW_E2E_REAL_KIRO_CLI`-gated suite pins it beside the session/new precedence
guard, and its failure message names the set to join, so an upgrade that adds
project markdown discovery reports the remedy rather than silently reopening the
defect.

The parse requirement travels with the form set, because both answer one question:
WHICH RESOLVER decides this session's spec. A mirrored host's spec comes from
`session_mcp._project_spec_path_for`, which scans both forms and matches on
`project_agent_name` -- filename fallback included -- and which, once it matches a
project file, returns that file's read without falling back to the user level. So a
malformed project spec leaves a mirrored session with NO spec: no `tools` allowlist,
no project servers. The overlay must not fill that gap with the user-level agent's
stubs, so a mirrored host takes `dispatchable_only=False` and suppresses on the
malformed file. kiro-cli resolves the checkout itself, reports a malformed spec as an
error and runs the user-level agent instead, so it takes `dispatchable_only=True` and
keeps the stubs that belong to the agent it is actually running. The two hosts take
OPPOSITE answers on the same file, and `overlay_project_scope` computes both facets
from one `has_mirror` read so neither can be set without the other.

A project spec that does not PARSE is not a shadow for a kiro session either.
`project_agent_name` falls back to the filename stem for a malformed file, so a
broken `foo.json` matched `foo` and withheld a good user-level agent's stubs, while
kiro-cli reports that file as an error and offers no such mode -- measured the same
way: a malformed project spec yields `Error: Json supplied at ... is invalid` and
zero workspace agents. `_project_shadow_of` takes `dispatchable_only` for that, and
its default is unchanged so the governance refusal in `agent_materialization/worker_agent.py`, for which a file
in any state is a claim on the name, keeps refusing.

A checkout whose `.kiro/agents/` is the folder the overlay was rewritten from is
not a checkout for this rule. The home folder is exactly that when the user-level
agents live in `~/.kiro/agents`, so a chat, cron run or sub-agent working in `~`
finds the user-level spec itself there. `agent._project_shadow_of` already answers
"no shadow" for the installed agents directory (`agent.is_installed_agents_dir`),
and `session_servers._is_overlay_source` compares the folder with the one the
overlay was rewritten from by file identity (`config.paths.spec_dir_for`), which
covers an overlay whose source is not the installed directory; either way such a
spec is not a shadow: the overlay stays in effect and every shared server stays
brokered. Counted as a shadow, it would run those servers raw inside the session;
on the Claude Code backend that is inside the chat's sandbox, where a stdio server
that keeps its sign-in outside its own process finds none.

### Bot overlays

A Bot's worker runs on `kirocrew-mate-worker`, and both that base spec and
the Bot's own file live in `~/.kiro/mates/agents/`, which the agents loop
above reads for two files only (the conductor and worker specs, below). So the gateway start
passes that folder to the same pass (`rewrite_kwargs`' `mate_source_dir`), and
`mcp_gateway/mate_overlays.py` writes one overlay per Bot file to
`<overlay_dir>/mates/`, named like the file (`<id>.json`, or `_<id>.json` for a
Bot named after a Windows device; `mate_config.mate_config_path`). That subdirectory
is never read by an agent-name lookup, so a Bot id cannot answer a session of
an `~/.kiro/agents` agent of the same name, or the reverse.

A Bot's chat runs the stock conductor spec, `kirocrew-mate-conductor.json` in
that same folder, one file shared by every Bot, and its session looks its stubs
up by that agent name. So the agents loop rewrites that one file as if it sat in
`~/.kiro/agents/` (`mate_overlays.with_conductor_source`), and the stock worker
spec `kirocrew-mate-worker.json` beside it the same way (read only through a worker
session's own record, below): its overlay is
`<overlay_dir>/kirocrew-mate-conductor.json`, its stubs carry
`--agent kirocrew-mate-conductor` whatever `name` the file declares (that
folder is outside the sandbox's read-only seal), and its signature joins the fingerprint's
`sources`. It takes the place of an `~/.kiro/agents` file with the same stem,
which no Bot chat runs. A symlinked or non-folder `~/.kiro/mates/agents`, or a
conductor file that is not a plain file, leaves the loop as it was. Without this
overlay a Bot's chat would get no stub at all, so on Codex, which mounts Crew's
own servers only as stubs, a routed `kirocrew-mate` would never reach the chat
([providers](../system-specs/modules/providers.md#codex-dashboard-session-mount)).

What the pass does with a Bot file is what it does with an agent spec: the
same hardened reader, the same `_rewrite_single_spec`, the same launch approvals
(an unapproved launch stays unwrapped), the same env-sidecar ledger and prune,
and the same fingerprint and cache (the files sign as the `mate_sources` input,
which an app overlay refresh, or the refresh a change card or Add abilities runs
when it adds or changes a gateway-routed server on a Bot, may see change; a new
target is routed in the running daemon when the pass only adds targets, by the
same admission a share uses, and a target it cannot admit there restarts the
broker alone on the saved settings, as a Share press does; only when that restart
does not bring the server up either does the card or pane say a gateway restart is
needed). It differs
in five places. An enabled app's server the file names takes the launch line the
gateway registers for it now, as the Bot's worker session does
(`mate_worker._use_registered_app_launch_lines`), so the stub wraps the line that
worker starts and an app update leaves no stub on the removed install; the file
itself is not rewritten, and a pass whose registration read fails is not cached, so
the next one retries it; its later Bots keep their files' lines too, so a held
agent-config lock is waited on once per pass, never once per Bot. The stub's
`--agent` identity is `crewmate:<id>`, the Bot id the file name maps back to
(`mate_config.mate_id_of_file`), never the file's own `name`, so the sidecar
(`env_sidecar_name(agent, server)`) and caller identity are the Bot's own. A
file gets no settings injection: the worker's servers are its Bot file's. A
file is taken only when it is a plain file (no symlink) in a plain folder, is
its Bot's own file (not an escaped name while a bare file an earlier build wrote
holds that id), is not the Bot conductor or worker spec, and is named by this
instance's Bot owner record. A file that predates the record and has no entry is recorded as this
instance's at that check when this instance's roster binds it, and is off the
record otherwise. A symlinked or non-folder `~/.kiro/mates/agents`, a symlinked Bot
file and a file off the record are skipped with a log line and treated as
absent, as the agents loop treats a source its hardened reader refuses: the pass
stays cacheable and `live_incomplete` is not set for them. The `crewmate:` prefix
is reserved: an `~/.kiro/agents` spec whose name starts with it gets no overlay
(skipped with a log line), so no ordinary session's stub
carries an identity that app-callback governance reads as a Bot's, and that
session declares its servers itself. An `~/.kiro/agents`
spec whose name is that identity is a collision, and so is one for the file id
`<id>` itself (the binding `mate_worker.mate_file_for_member` refuses): either
way the Bot gets no overlay and no credential sidecar. When the only spec
declaring `<id>` is an enabled installed app's own `<app>--<id>.json` export, the
Bot's chats run that app's agent and the skip is logged at INFO; any other
same-name spec (a user's own file, a second claimant, an export of a disabled app
or of one no installed app declares, a linked or unreadable one) is logged as a
warning. Two file ids that
differ only by case are skipped only when their overlays are one file in
`<overlay_dir>/mates` (the agents loop's `_overlay_names_collide`). Every doubt
(unreadable listing, owner record or file, an `~/.kiro/agents` folder that cannot
be checked for the id, a kept agent overlay whose name cannot be read, a failed
write) leaves that Bot without an overlay and the pass uncached, never a
fallback, and leaves `approvals.live_incomplete` set so no launch is retired as
unseen. A failed overlay write also unledgers and removes the sidecars that
Bot's rewrite just named, so no credential sidecar outlives the overlay that
pointed at it. Any exception in the Bot half is caught by `rewrite_agents`:
every Bot overlay, sidecar and target that half wrote is dropped, the pass is
uncached with `live_incomplete` set, and the `~/.kiro/agents` overlays, their
prune and the sidecar prune run as they would without crewmates.
`<overlay_dir>/mates` itself must be a plain folder: a symlink or junction there
(`mate_overlays.mate_dir_refused`, an `lstat` check each pass makes before it
creates, writes into, prunes or reads the folder, on the cached path too) is
refused with a log line, nothing is written into or pruned from it, the pass
stays uncached, and a worker reads no stub through it. The check is
check-then-use: the operation after it follows paths without re-checking, so a
swap landing in between is not caught, the same race the top-level overlay
folder has.

A worker session finds its stubs by its own execution record, never by the shared
name: KAS (`_pooled_session_servers_and_ref_spec`, on a positive `backend == kas`
check) and the mirrored hosts (`AcpRuntime._mirrored_session_mcp`,
`AcpClient._resolve_session_mcp_servers`) pass the session key, as pi
(`AcpClient._pooled_broker_stubs`) does only when the session is a pi worker
whose slot this process has noted (`members.is_crewmate_worker_session`), and
`session_servers` answers `kirocrew-mate-worker` with that key only through
`mate_overlays.worker_overlay_spec(overlay_dir, session_key)`. A lookup with no
key gets no stub for `kirocrew-mate-worker`: the stock worker spec is
rewritten like the conductor's (`with_conductor_source`), so
`<overlay_dir>/kirocrew-mate-worker.json` exists, and a lookup by that name would
hand its base stubs to a session without that session's merged limits. The record
must be a Bot's worker. The base servers' stubs come from that worker overlay
(its `name` must be `kirocrew-mate-worker`, and its stubs carry
`--agent kirocrew-mate-worker`), so every Bot's worker shares Crew's own servers
whether or not its Bot owns a file; their launch argv equals the conductor's
stubs' apart from `--agent`, which is no pool dimension, so a worker joins the
conductor's backends. A Bot that owns its file (`mate_file_for_member`) adds the
stubs its overlay carries, which must carry that Bot's identity; only a wrapped
server the Bot ADDS is taken from it (a base server wins the merge). Every stub,
base or added, is returned only when the
governed merged worker spec still mounts it unmuted and not registry-governed
(`mcp_cleanup.mcp_entry_is_registry_governed`): the overlay is the last pass's,
so an entry retyped `type: registry` since must not keep its old local stub.
Each carries that spec's
`disabledTools` in place of the file's and never an `autoApprove`, which the KAS
projection strips for the same reason: a host-approved call skips the PreToolUse
gate. KAS discards `disabledTools` on a projected entry,
so what restricts the worker's tools there is the merged spec's `excludedTools`
on the session's custom agent, not the stub's copy. That lookup runs once per session start:
KAS subtracts from its projection the names of exactly the entries it returned
(`runtime_session_setup._kas_worker_stub_names`, handed to
`acp/harness/kas.py` as `worker_stub_names`), so the subtraction and the
`session/new` injection cannot disagree. The KAS payload reads the worker spec
after those stubs were picked, so a stub whose server that later read drops,
mutes or marks registry-governed is withdrawn (`SessionExtras.withdrawn_stub_names`)
and both session start paths remove it from the session-level array before the
hoist: a mute or a `type: registry` saved while a worker starts still takes effect. The
same captured names reach the KAS projection for the background helper
`kirocrew-lite`, which withdraws every stub its spec does not mount, and for every
other KAS session, which subtracts them in place of a second lookup by name: an
overlay rewrite that lands between the two (the boot's first one, for a chat that
starts before the broker) would otherwise leave a server on neither side. A
mirrored host (codex, claude) withholds from its projection the names of exactly the
stubs that lookup returned, and its mirror holds them to the projection's own read
of the worker spec, as it does any agent's stubs: the `tools` allowlist with its
mutes, codex's withhold rules and session-bound stub shape, claude's deny rules.
That read also re-checks them as KAS does (`withdrawn_worker_stubs`): a stub whose
server it drops, mutes or marks registry-governed leaves the array, and its name
stays withheld, so neither half mounts it. So a Codex worker reaches
`kirocrew-work` through a stub bound to its own session token when that lookup
returns one, and through the managed launch bound to its own session when it
returns none
([providers](../system-specs/modules/providers.md#codex-dashboard-session-mount)).
On pi, `AcpClient._resolve_session_mcp_servers` withholds from the
worker's spec mounts the names of the stubs that keyed lookup returned, so the
gateway, not pi, starts a Bot-added server and resolves its `secret://` values;
the worker base's own routed servers (`kirocrew-core` and the rest) are stubs in
place of their spec entries too.
The stubs that reach pi come from a second keyed lookup made after that spec read,
so the merged-spec check above drops a stub whose server was removed, muted or
marked registry-governed in between, and they pass the worker spec's `tools`
allowlist (`_member_stub_allowlist`), which a worker records whether or not the
session is marked a member.

An app callback from a Bot's stub is governed as that worker's tool calls
are. The spool record carries the stub identity `crewmate:<id>`, which no profile
binds by kind, so `app_call._governance_denial` asks
`mate_overlays.governance_agents` for every agent whose task profile applies:
`kirocrew-mate-worker` (the binding its session's own tool calls resolve) and the
identity itself (the binding it resolved before). The worker's name resolves as
its tool calls do, task bind over surface; the identity adds only a profile bound
to it by task (`governance_profiles.resolve_task_bound_profile`), with no surface
fallback, so a surface default cannot override the worker's task profile. The
call runs only when every resolved profile permits it. A `crewmate:` identity whose id
is not a file id denies. Any other identity resolves under its own one name, as
before; the stub identity itself, and so the pool and sidecar names, stay the
Bot's own.

An edited Bot file can run on its older stub until the next pass. Overlays
are written at gateway start, on an app overlay refresh, and on the refresh a
`crewmate.capabilities` change card runs when its save adds or changes a
gateway-routed server on a Bot that owns its file, and on the same refresh an
**Add abilities** apply (`PUT /api/agents/{name}/worker-kit`) runs when it copies
one into that file. Routed is the rewriter's own
rule: the name is in `mcp_gateway.stub_servers`, or, for a server whose env holds
a `secret://` reference, its slash-free alias matches one there
(`secret_uri.routed_for_secret_reference`). The save writes the file inside that
refresh, and the Bot's idle workers
are reloaded after it. When the refresh refuses (for example, the server's
launch is a target the running daemon does not hold), or the running gateway
does not route that server yet (a `mcp_gateway.stub_servers` change written
outside the per-server share, `POST /api/mcp-gateway/servers/stub`, waits for
the next gateway start), the overlay does not carry its stub and the
applied card, or the Add abilities pane's finished-add line, says the Bot's
worker gets the server through the gateway only after a gateway restart, and
where to restart it. The worker's
governed spec is read at session start, and the lookup matches by server name.
So after an edit (a changed command, args or env, a rotated token) the session
subtracts the current entry and gets the stub, and the sidecar, of the launch
the last pass approved. That launch was approved, so this is staleness, not an
approval bypass, and it is the same staleness an `~/.kiro/agents` spec edited
after start has; restarting the gateway (or any refresh that runs a pass)
picks the edit up.

### A dispatched worker's servers are narrowed per session

A conductor's `mcp_servers` (and its default) lives on the worker's execution
record, never in a spec file and never in a module global, so the dashboard tools
stay stateless (`worker_mcp_selection`). Each projection reads it from the record:
KAS's agent block and engine sub-agent batch (`narrowed_for_session`,
`narrowed_batch_with`), the array hosts' per-session seam
(`session_mcp_crewmate._crewmate_worker_spec`), and Crew's gate row `mcp-not-given`.
A withheld server's entry is switched off and its `@server` refs dropped, so it
is withheld the way a person's switch-off is. `kirocrew-core` and `kirocrew-work`
are always kept. A Bot's own worker takes the same default, checked against its
own Bot's kit, so it starts with no per-session launcher of that kit; a Bot's
conducting worker also keeps `kirocrew-dashboard`, its session control. `work_grant_mcp`
widens the record for one item. It is a memory
and start-time measure, not a permission fence: every call still meets the gate.
Details: [session-control](../system-specs/modules/session-control.md).

Main drops the three fields where it rewrites the payload, since its `to_record` has
none of them, and back on the session then reads as no selection. After a rollback to
main that is a sub-agent run's first continue (`update_execution_context`, through
`bind_session_execution`, rewrites its `state.json` payload on every continue), and a
chat only where main publishes its execution again (`bind_session_execution`: an agent
or member switch, a privacy tightening); a person's ordinary turn on a dispatched
worker does not rewrite it, so its fields stay. A write on puts the generation mark
`execution_mcp_generation` beside the payload of a chat's metadata line or a sub-agent
run's `state.json` while that payload carries a field
(`execution_context_fabric.stamp_mcp_mark`, from `history_projection.metadata_record_for_update`
and the two `state.json` writers), and drops it when the payload carries none. Main
merges into the record and keeps the mark, so the first read on of a marked record
without the fields logs one WARNING per session and process
(`note_lost_mcp_fields`, from `read_session_execution` and `read_run_execution`). The
answer stays main's, every server: the lost names cannot be recovered, and narrowing
to a default instead would refuse servers main gives. Off, nothing writes or reads the
mark. Tests: `test/test_execution_mcp_generation_mark.py`.

The same record field narrows every session automation starts on the default
agent or its worker mirror (`template_mcp_additions.DEFAULT_TEMPLATES`), decided per
kind in one owner, `automated_mcp_scope`: a `spawn_run` or `spawn_sub_agents` run
keeps `kirocrew-core` plus the call's `mcp_servers`; a workflow or task-runner step
keeps nothing beyond what its run names (`mcp_bare` on the record). A run on an agent
the person wrote, a member's run, a person's own chat, cron, heartbeat, webhooks and
engine sub-agents are unchanged. A child is checked against its starter's own
selection, so it never has more. The starter's reply names what was left out and
the child's first prompt carries the "not given" block, a workflow or task step's
included (its turn names no agent, so the block reads the record's own)
([subagent](../system-specs/modules/subagent.md), [workflows](../system-specs/modules/workflows.md)).

## How app agents reach MCP servers

An app declares MCP servers in its manifest, and
`apps.bridges._register_mcp_servers()` writes them into Kiro Crew's agent config
under a `{app}:{server}` namespace rather than into the shared Kiro global,
because that global is read by Kiro IDE and every other kiro-cli agent, so an
app's private tools would leak into surfaces that never installed it.

An HTTP MCP server whose backend port cannot be resolved live is **not written
at all**, and any stale entry for it is scrubbed. A manifest's illustrative
fixed port written verbatim while the backend is down is a reachable-looking but
dead URL, and kiro-cli connects to every server in the agent config on each
request, so one dead entry surfaces as a transient 5xx and then a hard error for
**all** requests, not just that app's. The enable path re-registers with the
real port once the backend is up.

Connection and tool exposure are separate. An entry in `mcpServers` is still
connected even when it has no matching `@server` reference in `tools`; omitting
the reference hides that server's tools from the agent but does not avoid the
process or connection cost. Isolation and feature gates that must avoid that
cost therefore remove the server entry itself as well as its tool reference.

An app agent that references a host-managed server (`@kirocrew-core`,
`@kirocrew-cron`) in its `tools` gets the launch spec copied in by
`_materialize_managed_refs()`. kiro-cli resolves a `@server` ref against the
agent's own `mcpServers` plus the global `mcp.json`, and managed specs live in
the host agent's config only, so without that copy the ref dangles and the tool
silently never mounts. The copy comes from `managed_mcp_spec_entry(name,
include_opt_in=True)`: the ref is an explicit grant, so an `opt_in` server is
copied, but a server whose `spec_gate` is closed (`kirocrew-computer` while
computer use is off or unsupported) is not, as on the host agent. Its backend
would advertise no tools and hold KAS readiness for its whole timeout, and the
`@kirocrew-computer` ref it leaves dangling on purpose is not logged as a ref that
will never mount. The copy carries the same managed `env` as the host spec (the
`KIROCREW_HOME` pin under a non-default data home).

Containment for app agents has three layers:

| Layer | Mechanism | Where enforced |
|-------|-----------|----------------|
| Agent config | `managedToolPolicy` renders as `disabledTools`; a `neutralize` entry re-declares a server with every tool disabled and does not add it to `tools`; `neutralizeAmbient` adds one for every global `mcp.json` server the entry does not grant and the agent does not declare | Written at registration, no network |
| kiro-cli | Reads `disabledTools` and filters before the model sees the list | In-process, no network |
| MCP server | `GET /api/session-tool-policy` returns the calling session's `managedToolPolicy.exclude`, plus each `excludedTools` entry that starts with `@`, `*` or `?` (an entry starting so is matched against `@<server>/<tool>` with `*` and `?`, as KAS matches it; any other is a bare tool name), and the server filters `tools/list` and `tools/call`. A spec that sets `managedToolPolicy.honourToolRefs: true` also gets an `include` entry for each Kiro Crew managed server it grants only through `@<server>/<tool>` refs (`include: {"kirocrew-dashboard": [...]}`): that server lists only those tools and refuses any other call (`rejected_not_included`). Each server named in `managedToolPolicy.excludeServers` is answered as an empty include entry (`include: {"<server>": []}`), overriding any per-tool entry: that server lists nothing and refuses every call; a present `excludeServers` that is not a list of server names makes the policy unreadable. A malformed `include` is `unresolved` like a malformed `exclude`. A desktop agent chat is also answered `desktop_tools: true` (`dashboard/desktop_agent_sessions.py` `with_desktop_tools`, `ToolPolicy.desktop_tools`; any other value gives nothing): `within_policy` adds the `desktop_sessions` tools to `kirocrew-core`'s list from its own catalog, narrowed as any tool is: an explicit exclude withholds one, and so does an include list that does not name it (`ToolPolicy.gives_desktop_tool`). The chat keeps its other tools; each tool's route checks the caller again and refuses any other session with 403 `not_desktop_agent` (computer-use.md, "Sessions and places in Kiro Crew"). When that read fails the policy is `unresolved`: `tools/call` refuses with an audited error, `tools/list` still lists everything. A server that names itself in the read's `listing` parameter is answered its `initialize` result and filtered tool list beside the policy, or the reason it must build them itself ("The gateway builds, the server relays") | Gateway round-trip |

Which session that third layer asks for is resolved by `mcp_shared._policy_session_key`
in the same order the strict resolver uses — the gateway's per-call caller, then the
protected member binding, then the signed per-session token, then
`KIROCREW_SESSION_KEY` and the pid sources. The RESOLVED session is what rides the
request's `X-Session-Key` and what keys the per-session policy cache, so the answer
returned and the answer stored are the same session's. Keyed on the gateway identity
instead, every caller the gateway could not name shared one entry, and the cache has no
TTL: two sessions on one process took each other's policy and a rekeyed session kept its
predecessor's for the life of the process. The 5s startup-race window is keyed the same
way: it remembers the identity it was opened for (`""` for "no key yet", or the key the
gateway answered 404 for) and answers only for that identity, so a `tools/call` that
resolves a real key mid-window is asked for, not told `no_session_key` — a reason
`tools/call` does not refuse on.

**With the Runtime Fabric on, a shared server keeps a session's rules by the session.**
One process of each Crew server then serves every chat, and a chat that switches agents
keeps its name while it opens a new session, whose rules are another agent's. So what a
read answered is kept under the number of the session's gateway connection
(`CallerContext.tenant_nonce`, `mcp_shared_policy_fabric`), which the daemon mints, never
uses twice and never takes from a client; a connection that a claim gives to another chat
reads again. An entry goes when its session ends: the daemon says so
(`mcp_caller.SESSION_ENDED_NOTIFICATION`), and `SESSION_RULES_MAX` (4096, a whole fleet)
bounds what no notice reached. A read that got no answer is kept the same way, so it
refuses that session's calls and no other's until it may be tried again. The list of
`kirocrew-mate`, which reads the rules again each time (`mcp_shared_listing._listing_policy`),
reads them for its session too (`listed_rules`): the session's later calls follow that read,
and no other chat's failed read takes `command_picture` from the list. A server that
offloads its calls reads off its read loop, on the 16 threads that answer `tools/list`
(`LIST_STEP_WORKERS`), while the session's calls wait in the order they came
(`LoopFabric.call_policy`). So a chat the gateway is slow to answer holds no call of a
session whose rules are read. A session's first call and a `tools/list` need one of those
threads themselves: once 16 reads hang, they wait for a free one, up to 5 s for every 16
reads ahead of them, a person's first. A server that does not offload (`kirocrew-computer`
and `kirocrew-secrets`, shared only when an operator turns it on) reads on its loop, so each
read that hangs holds its other chats for up to 5 s. A caller without a number is served
from main's maps, as every caller is with the switch off.

`managedToolPolicy` and `includeMcpJson` are in
`bridges._FRAMEWORK_OWNED_AGENT_KEYS`, so they are refreshed from the template on
every boot rather than preserved as user preferences. Preserving them is wrong in
both directions: a template that later tightens `exclude` would never reach an
already-enabled install, and anything that edits the agent file could drop the
exclude list, which the framework would then faithfully preserve forever.

`neutralize` uses explicit tool lists rather than a wildcard, because the app
discovers the real tool names, so a server that grows a tool cannot quietly slip
past a stale pattern. `neutralizeAmbient: true` on an agent's entry (seam level 28)
needs no list: the server-level `disabled: true` is the deny, and an explicit
`neutralize` list for a server is kept. A policy file, `agents` map or entry that
cannot be read grants nothing and neutralizes every ambient server
(app-kit-platform §3.2).

The third layer is defense in depth for hosts that ignore `disabledTools`. When the
policy cannot be read, what it does depends on WHY, because the reasons differ in
kind and its two consumers carry different risk.

It runs only in Kiro Crew's own servers. `mcp_shared.serves_managed_tools` checks
where the loop's `tools/call` handler is defined: under the `kiro_crew` package (the
control plane and the builtin apps) the policy applies; anywhere else -- a
user-installed app that serves its own tools through `run_mcp_stdio_loop` -- the
loop answers "nothing excluded" without a read. The policy names managed tools,
so it has nothing to say about an app's own, and on the shared ACP runtime such a
server is never handed a session token (identity rides only the
control plane), so the read could only refuse every call. The app's tools stay gated
by its spec's `tools` / `allowedTools` and kiro-cli's `disabledTools`. The check runs
inside the server's own process and is not a boundary against the app; what it must
not do is let a Kiro Crew server out, so a handler whose code location cannot be read
keeps the policy. A wrapper that checks and audits calls for another module's handler
names that handler as `run_mcp_stdio_loop`'s `tools_owner`, and the check reads it
instead of the wrapper: the backend SDK's `serve_mcp_tools` (seam level 28), whose
wrapper is gateway code, passes the app's own `call_tool`, so an installed app's tools
are classified as they are when the app hands the loop its handler itself.

`tools/call` fails **closed** on the five reasons in `_UNRESOLVED_REFUSES_CALL`
(`mcp_shared_policy.py`): `policy_unreadable`, `identity_unattested`, `identity_unattestable`,
`gateway_locked` and `resolution_failed`. Each means "an operator exclusion may exist and this process
could not read it". `gateway_locked` is an LTS gateway whose login gate is closed
answering the read with `403 lts_gate_closed`: the policy was never consulted, and the
403 is the gate's rather than a decision about this caller, so it is kept out of
`policy_forbidden`. The call is refused with text saying the gateway is locked until
Kiro is signed in, audited as `tool_policy.gateway_locked`, and not cached, so it
clears on the first read after the gate opens. `policy_unreadable` is the gateway's `409`
whose body carries `"code": "policy_unreadable"`: a spec for this session exists and its
policy could not be determined. `identity_unattested` is the gateway's `409` whose body
carries `"code": "member_identity_unavailable"`: the gateway could not establish the
execution identity behind the declared `X-Session-Key`. Usually the request carries no
`X-Session-Token`, or one that vouches for another key; an attested key whose execution
record cannot be read, or a `cron:` key the scheduler has no record for, answers the
same way. In every case the spec was never consulted, so whatever it excludes is unknown
here. The two
share a status, so the MCP side tells them apart by the body's `code`; a `409` whose body
cannot be read or carries no `code` takes the `policy_unreadable` arm, the status's
meaning for the unreadable-spec condition, so an unknown `409` is never read as anything
narrower. The call is refused with an error naming the reason -- the `identity_unattested`
text names the missing token, its usual cause, the `policy_unreadable` text the agents
directory, and says the gateway answered so the cause is not a connection problem -- and
audited as `rejected_policy_unresolved`; the read that produced `identity_unattested` is
itself audited as `tool_policy.unattested`, whose resources carry the asking process's
`pid` and `ppid`. A control-plane backend
(`CONTROL_PLANE_BACKENDS` in `mcp_gateway/daemon/control_plane.py`) is handed the token per frame in
the caller block and the policy read sends it, so its calls do not land there. The test
for admitting a reason here is that it means ONE thing, because a refusal derived from an
ambiguous reason is wrong for half the callers it hits.

`identity_unattestable` is decided before any request. A session key resolved locally
-- no gateway `caller_session`, no `X-Session-Token` to send with it, and no
`KIROCREW_SESSION_KEY` in the environment -- carries nothing the gateway could attest,
so the dial is skipped, the read is audited as `tool_policy.unattestable_key`, and the
call is refused with text that names the missing session token without claiming a
gateway read. It is a separate reason from `identity_unattested` only for that text.
On an install that declares `agent.mcp_registry_mode`, a refusal from `kirocrew-core`
or `kirocrew-cron` (and its warning log line) adds the registry cause and the admin's
fix (`mcp_shared_policy.registry_identity_note`) while that field is off: the
registry catalog launches those servers without a session identity, and an
administrator enables them by setting
`"mcp_registry_local_control_plane": true` in `security_policy.json`, which makes
`session_mcp.kiro_control_plane_servers` mount the per-session identity element for
`kirocrew-core` and `kirocrew-cron` only. Without that field nothing is mounted
under registry mode and the call stays refused, unless
`kiro_cli.registry_governance_known_unreachable()` says no admin registry can
govern the sign-in.

One missing identity reaches a reader through three refusals -- this
`identity_unattested` text when a key is declared, the strict-identity diagnosis behind
`memory_recall` and every other reflexive tool when none is, and the lesson writers'
(`learn_add`, `learn_remove`, `learn_update`) answer to the gateway's `400 missing_session_key` (mapped
onto the same established-session refusal instead of echoing the header name). When the
process carries none of the session token, a launcher host pid and the pool marker the
MCP gateway daemon sets on each backend it spawns
(`mcp_shared.spawned_without_gateway_identity`), nothing the gateway does at spawn
happened to it, and all three append the same `mcp_shared.external_client_identity_note`:
a server started outside a Kiro Crew session (an editor's own MCP config) has no identity
channel and its identity-bearing tools are not supported; `KIROCREW_SESSION_KEY` is a
gateway-injected fallback, not a credential, and set by hand it turns the partial
refusals into `identity_unattested` on every call; the read-only tools work without it;
the supported editor direction is connecting into a Kiro Crew session rather than
spawning the server, and that server's entry in `~/.kiro/settings/mcp.json` is the
leftover state the design invariant at the top of this document names. The note
decorates a denial and never grants: which calls are refused is unchanged, and a server
the gateway did spawn keeps its existing wording (token present, or the quoted spawn
denial below).

`resolution_failed` -- no usable answer, meaning nothing came back, a `5xx` said the
gateway is broken, or the resolve itself raised -- passes that test and refuses. Every
`4xx` returns before that arm, decided by status class, so the reason means the policy
could not be READ and never that the gateway made a decision about this caller. An
operator exclusion may exist while the process holding it cannot answer for it, so the
empty set that arrives with this reason is unknown rather than permissive, and serving it
as a permission is exactly how an excluded tool runs. The refusal is bounded at both
ends: a session that resolves its policy once is served from the per-session cache and
never reaches a failure path again, and for one that has not, the refusal ends at most
`_NEGATIVE_CACHE_PROBE_INTERVAL` (10s) after the gateway answers again. Past that
interval one call dials as a half-open probe, and any answered read, a `200` or any
`4xx`, clears the window for every session in the process. A probe that fails, a `5xx`
included, re-arms the window and refuses as the cache would have. On a server the Runtime
Fabric shares, the window is one session's: its next call past the interval dials. The
`tool_policy.resolution_failed` audit row names the port it dialled and the
resolution step that chose it (`port=`, `port_source=`) beside `error_class=`.

The other reasons stay permissive, each because no operator exclusion is known to exist
for that caller or because refusal would be permanent rather than a window that closes. `agent_not_resolved` is the `404`, returned both for a session still
registering (a policy may exist) and for a caller the gateway can never map to an agent
(no policy can exist); refusing denies the second class forever. `no_session_key` is
the same gap inside the MCP process, where no agent is named at all. `policy_forbidden`
is any other `4xx`: the gateway answered and made a decision about this caller, which for
`403 member_session_unverified` is the steady state of a session claiming a private
memory store without a verifiable proof. A boundary the gateway is enforcing is not a
boundary it failed to read. The test is deliberately the status class and not a list of
codes -- a list is only as complete as its author's knowledge of the endpoint, and a
status it never learned would be refused as though it were an outage. Each call through one of these windows is audited as
`tool_policy.unenforced_call`, so they are visible instead of silent. Closing the `404`
needs the endpoint to distinguish registering from unmappable.

`tools/list` never filters on an unresolved policy at all, whatever the reason:
kiro-cli calls it once at session start and caches the answer, so hiding tools on a
transient failure would leave that session permanently believing the server has no
tools, unrecoverable without a restart. A listed tool that refuses when called is
not a hole; an unlisted tool that runs is. Each unfiltered listing is audited as
`tool_policy.unfiltered_listing`. A list the gateway built for the server to relay is
not one: the gateway read the policy first and answers a list for a session that is
not registered yet only when its policy withholds nothing ("A session that is still
starting").

A session that has ever resolved its policy is served from the per-session cache and
never reaches these paths again, so a refusal only affects a session whose policy has
never been read once.

A missing session key is not cached as a policy (a startup race must be
retryable, and it clears in milliseconds); a resolved key whose policy call fails
gets a 60s negative cache so a persistently unreachable gateway does not add a 5s
timeout to every tool call. Inside that window the half-open probe dials at most once
per 10s per process (per session on a server the Runtime Fabric shares). That negative
cache reports the reason of the clock it
hit -- the short window an identity race, the long window `resolution_failed` -- so
a cached read lands in the same class its live form would. Serving one shared reason
would repeat the conflation the resolver exists to undo, one level down. The gateway
side is deny-by-default in the same sense: a caller that cannot prove its identity
gets a 400/404, never an empty policy.

An empty body from that endpoint means one thing only: this agent genuinely
declares no exclusions. A spec that EXISTS and cannot be read -- unparseable,
valid JSON that is not an object, a `managedToolPolicy` of the wrong shape, or two
specs declaring one agent name -- answers `409` with `"code": "policy_unreadable"` in the
body and a SEL `denied` record. A `.md` file with no opening `---` fence is plain
markdown, not a spec (`agent_discovery.plain_markdown_document`): it cannot declare a
policy, so a fence-less `<agent>.md` answers `{}` and a fence-less file elsewhere in the
directory is skipped. A fenced document that fails to parse, and a head that is not
UTF-8 (a UTF-16 or UTF-32 BOM included) or carries a NUL, still answer `409`. Sharing the empty body with those
cases would make an unreadable deny indistinguishable from no deny on the wire, so
no caller could tell them apart however carefully it fails closed. The MCP side
maps a `409` carrying that code to `unresolved="policy_unreadable"` and does NOT
negative-cache it, nor its `identity_unattested` sibling: the answer is immediate so
there is no timeout to debounce, and both negative
clocks are process-global, so caching one session's malformed spec there would
refuse calls for every sibling session in a pooled backend.

The `409` body's `reason` names the file. Every `policy_unreadable` refusal the
gateway writes -- the directory-wide guard (`_refuse_if_any_spec_is_unreadable`),
the direct `<agent>.json`/`.md` read, the two shape checks on a direct read and the
duplicate-name arm (`_ambiguous_spec_reason`, built from
`AmbiguousAgentSpecError.paths`) -- carries the offending spec's filename (`repr`'d: it is untrusted input from a
user-writable directory and the text reaches a terminal), the failure kind in
words (`not valid JSON`, `not UTF-8 text`, `markdown frontmatter the spec parser
refuses`, `an AppleDouble sidecar`, `larger than the spec size cap`, `resolves to a
path the spec reader refuses`, `not a plain readable file` for the pinned open's
refusal, `unreadable (...)` for any other `OSError`) and one remedy
sentence: move, fix, remove or rename that file in the agents directory, no
restart needed. Never `str(exc)` verbatim, and never the directory's path: the
strict reader's own messages and the duplicate-name exception's message quote
the full path, and this text crosses the wire into the model-visible refusal.
Two arms have no file to name: the directory walk itself raised (class-name-only
text, as before), and a wrong-shape `managedToolPolicy` in a spec the declared-name
scan resolved -- the scan returns a parse, not a path, so that refusal names the
agent (`managedToolPolicy for '<agent>' is <type>, not an object`), which identifies
the spec since exactly one declares the name, and carries the same remedy. The SEL `denied` row carries the same `reason` (the
duplicate-name arm's row keeps the exception's full-path message: the audit
trail is local); the gateway log carries the FULL path at `WARNING`, once per
`(path, mtime)` -- the client re-asks on every `tools/call`, so a line per
refusal would repeat for as long as the file stays broken. The MCP side reads
`reason` off the body into `ToolPolicy.detail` (text only; the decision is the
status and `code`, unchanged); the one client-side `policy_unreadable` -- a 200 whose
`exclude` is malformed -- fills `detail` with its own shape diagnosis. The refusal
appends `detail` to the `policy_unreadable` refusal
as `Gateway reason: ...` after `neutralize_markers`, `redact_via_context` and
`redact_local_paths` (the credential redactor has no path rule, and an older
gateway's duplicate-name `reason` quotes full paths) -- then bounds the scrubbed
result at `_POLICY_DETAIL_MAX_CHARS`. The bound comes AFTER the scrubbers: a cut
made first can land inside a token, and the fragment left behind fails the
length-floored credential patterns and would be echoed. With no `reason` in the
body -- an older gateway -- the refusal is byte-identical to what it was.

## `kirocrew-watch`: pull requests and workflow runs as MCP events

`src/kirocrew_watch/` is an MCP server (`python -m kirocrew_watch`, stdio) that
offers the structured monitors' provider reads
([monitor-architecture](../system-specs/modules/monitor-architecture.md), layer 2) as SEP-3415 events, for the Event service of
[#59689](https://github.com/kirodotdev/KiroCrew/issues/59689) and any other MCP
events client. The structured monitors do not use it. With
`mcp_gateway.event_subscriptions.enabled` on, the gateway owns it (see "Started by the
gateway" below). Issues: [#59842](https://github.com/kirodotdev/KiroCrew/issues/59842),
[#59931](https://github.com/kirodotdev/KiroCrew/issues/59931) (the SEP-3415 rules).

It advertises `io.modelcontextprotocol/events` in `server/discover` and serves
`events/list` and `events/poll` (poll delivery only). It has no tools.

| Event | Arguments | One occurrence when |
|---|---|---|
| `pull_request.changed` | `url`, `also_wake_on` (at most 3 GitHub pull requests, as `normalize_also_wake_on` allows), `max_extra_read_errors` (1 to 20, optional), `start` (`"current"`, optional), `interval_secs` | the pull request's facts fingerprint or the keys of its conditions change; an extra is merged, closed or retired as unreadable (once each) |
| `pull_request.ended` | `url`, `interval_secs` | the pull request is merged or closed |
| `workflow_run.completed` | `url`, `interval_secs` | the GitHub Actions run's status is `completed` |

A first poll (`cursor: null`) replays nothing. When the pull request, an extra or
the run has already ended, it answers JSON-RPC `-32001` with `data: {reason:
"already_ended", subject, state, endedAt?}` (and `conclusion` for a run) instead of
an empty page, so a subscriber learns at once that nothing will come. A reset (below)
is not a first poll: an end found then is passed over and the page says
`truncated`, so a subscriber already watching can go on.

`pull_request.changed` with `start: "current"` is an explicit opt-in to the state
now, not a replay: nothing that happened before the first poll is sent. Its first
poll (a null cursor, or a reset, which still says `truncated`) compares the read with
a cursor that has seen nothing, so it returns one facts change carrying the current
`observation` and facts (`previous_fingerprint` empty), and the cursor of that same
read, so no change can fall between them. A pull request already merged or closed
comes back as its end instead of `already_ended`, in the shape and with the
`eventId` and `timestamp` a later merge or close has, and the subscription is then
finished: later polls read nothing and send nothing. Extras are treated as on any
later read, as `monitoring.also_wake` treats a watch's first tick: one already merged
or closed fires its end, and a failed read counts one toward `max_extra_read_errors`
(so a limit of 1 retires it at once) or, without the limit, fails the poll. The
current state is sent whatever `maxAgeMs`, and `maxEvents` pages the extras after
it. Its `eventId` hashes the subscription's key, count 1, the fingerprint and
`current`, so a retried first poll that reads the same facts gives the same id, and
no later change shares it. Provider errors are the same errors as without it. `start`
is not part of the subscription's key, so a cursor stays valid with it set or not.

What holds:

- **The reads are today's providers.** `kirocrew_watch.providers.ProviderProbe` builds
  the four pull-request providers and `GitHubWorkflowRunProvider`, and reads at most
  `MAX_MONITOR_PROVIDER_CONCURRENCY` at a time on its own thread pool of that size
  (a cancelled poll keeps its worker until the read ends), as the controller
  bounds them. Targets are parsed by `monitoring.targets` (GitLab hosts from
  `dashboard.gitlab_hosts`, read per poll off the event loop). `also_wake_on` is
  counted as sent, before repeats are dropped. A kind an edition contributes is
  registered in the gateway, never in this process, so it answers `Unsupported`.
- **Owner credentials follow the agent-armed monitor's rule**
  (`controller._channel_owner_credentials`): GitHub and GitLab run the user's `gh`
  or `glab`; Azure DevOps is refused as `authorization`; Bitbucket reads without
  the saved credentials. A workflow run follows the GitHub pull request's rule. The
  dashboard's per-watch grant is keyed on a monitor loop, so it never applies.
- **Reads are shared, and a rate limit is waited out.** A whole read of a subject (no
  provider error in its lifecycle or in a checks or review read beside it) is reused by
  any poll of the same subject, under the same credential rule, while it is younger than
  that poll's `interval_secs`, and a poll joins the newest read of that subject already
  running (`ProviderProbe`, at most 512 kept, keyed by the URL as asked). An older read
  still answers the polls already waiting on it, and never replaces a newer kept read. A new or reset subscription always gets a read
  started for it, so an end before it is `already_ended`. Each read is owned by a task no
  poll can cancel. So two chats on one pull request cost one read per interval. A GitHub
  rate limit in any part of a read opens a cooldown window in this process (60 s,
  doubling per window to 900 s, reset by a whole read; a read started before the window
  opened moves nothing); a read checks it once it has a worker, no GitHub
  read runs while it lasts, and each poll answers `rate_limited` with `retryAfterMs`,
  which the holder waits out.
- **`timestamp` is when it happened upstream.** A merge or close carries the
  provider's time (`PullRequestProbeResult.ended_at`: GitHub `mergedAt`/`closedAt`
  and REST `merged_at`/`closed_at`, GitLab `merged_at`/`closed_at`, Azure DevOps
  `closedDate`; Bitbucket gives none), a completed run its `updatedAt`
  (`GitHubWorkflowRunProbeResult.completed_at`), fractions kept. Both are kept out of
  `canonical`, so no monitor's fingerprint moves. On `pull_request.changed`, the facts
  change that is the merge or close itself (the cursor last saw the pull request
  open) has that time too; any other facts change, and an end with no provider
  time, carry the time they were seen.
- **The cursor is the last value seen**, and the server stores nothing. It holds the
  subscription's key (name, kind, target, extras; not the interval), the count of
  facts changes sent, the pull request's last facts fingerprint and each extra's
  last state. The facts fingerprint hashes the provider's fingerprint with every
  public fact, because the provider's alone names only the blockers while a check
  fails. The cursor also keeps the pull request's last lifecycle and the time of its
  last read (format version 2; a version 1 cursor has neither and resets). A merge, close or completion has an `eventId` built from the upstream
  event alone (kind, subject with GitHub's case folded, state, provider time, and a
  run's conclusion), so it is the same on every subscription it matches: a
  `pull_request.ended` subscription, an `also_wake_on` extra of another one, and the
  facts change that is the merge itself. A facts change can come back to an earlier
  value, so its id hashes the subscription's key, its count of facts changes and the
  new fingerprint. Either way a poll with an older cursor (a client that restarted
  before it saved the newer one) returns the same occurrences with the same ids. A
  cursor from another subscription, or one this server made in another format
  version, starts again from now with `truncated: true`; text no version of this
  server could have made, the empty string included, is `InvalidParams`. `maxAgeMs`
  passes over an occurrence older than the limit: it is not sent, the cursor moves
  past it and `truncated` is true; `truncated` is also set when the floor passed the
  cursor's last read. It does not apply to a null cursor, nor to the current state
  `start: "current"` sends. `maxEvents` and `maxAgeMs`
  take any JSON integer, `60000.0` included. `maxEvents` pages with `hasMore`.
  For `pull_request.changed` the cursor also keeps `q`, a digest of the condition keys
  the shared read names, and `p`, the previous view below. A version 2 cursor from
  before them takes the current read as their baseline and sends nothing for them;
  a change of the facts is still sent.
- **The typed observation rides with each facts change.** `data.observation`
  (`monitoring/observation_wire.py`) is the provider's `MonitorObservation` without
  its text: `fingerprint`, `status`, `reason_code`, `head_changed`, `in_flight`, and
  `conditions` as `key`, `severity`, `resets_on` (no `summary`, no `brief`), so a
  receiver can run `decide_monitor` on it. A key is a fixed word, `red:<check>` (a
  check name, as the facts list) or a digest. The list is cut at 8 KiB, and then
  `conditions_complete` is false: a receiver takes such a list as not known, never
  as a blocker gone. A shared read is built with no previous reading, so the parts
  a previous reading decides (the head change, the one-tick `checks_settled` and
  `person_comment` edges, the `checks_settled_head` latch and the fingerprint over
  it) are worked out per subscription by `pull_request.with_previous_reading`,
  against `p`: the head, draft, whether the board read settled, the latch and the
  person digest of this subscription's last whole read (`previous_reading_view`).
  `p` moves on every whole read, and never on a failed one, so a poll with an older
  cursor gives the same edges and ids. What counts
  as a change is read from the shared read, so neither a latch nor an edge alone
  sends an occurrence. A change of the condition keys does: on a pull request with
  a blocker the provider's fingerprint covers the blockers only, and a review bot
  rewriting its comment moves just the `review_comment_bodies` key, which
  `monitor_watch` wakes on. The id of such a keys-only change also hashes the keys it
  ends at, so two rewrites sent from one cursor are two occurrences; a facts change
  keeps the id it had. `p` moves with the watched pull request's own change, so an
  extra left for the next page does not hold it back. The Event service leaves
  `observation` out of the wake text the model reads (`events/mcp_source.py`), so a
  long condition list never pushes the event's own fields past the frame's limit.
- **A failed read is never "no change".** Any subject the provider could not read,
  a rate limit and the shared GitHub cooldown included, fails the whole poll with
  JSON-RPC code `-32000` and `data: {kind, reason, subject}` (plus `retryAfterMs`
  while the GitHub cooldown runs), and the cursor does not move. An `authorization`
  failure is `Forbidden` (`-32024`) with the same data instead, the SEP-3415 signal
  that ends a poll subscription whose access is gone; so is a GitLab host not in
  `dashboard.gitlab_hosts` (`reason: host_not_allowlisted`). On
  `pull_request.changed`, a failed checks or review read under a readable lifecycle
  (`supplemental_provider_error`) fails it too, as `supplemental_<kind>`; an extra
  and `pull_request.ended` read only the lifecycle, so it does not. The shared
  GitHub cooldown is the task coordinator's, registered in the gateway process only, so
  in this process only the server's own cooldown (above) applies. An extra whose end was sent is
  not read again. Without `max_extra_read_errors`, an open extra that cannot be read
  fails the poll. With it, an extra's failed read is counted per extra in the cursor
  (`e`, by the extra's digest) instead and the poll goes on, so the watched pull
  request's own changes still come. A good read resets the count. At the count the
  extra is retired: one `pull_request.changed` occurrence with `change: "ended"`,
  `state: "unreadable"` and the failed read's `reason_code`, whose `eventId` is built
  from the subscription and the extra, so a replay gives the same id; the extra is
  not read again. This is `monitoring.also_wake.apply_also_wake_results`'s rule, which
  retires at the watch's `max_provider_errors`, so a subscriber passing that number
  retires at the same read. A failure shared by every read never retires an extra:
  a failed read of the watched pull request still fails the whole poll and moves no
  count, and an extra's `rate_limited` read or skipped one (the shared cooldown)
  neither counts nor resets, as the old monitor treats a skipped read. GitHub's rate
  limit is the whole process's here (this server's cooldown answers it with no
  request sent), so it says nothing about the extra itself. The argument is not
  part of the subscription key, and a cursor without `e` counts from zero. A first
  poll sends nothing, so a failure there counts one and the retirement comes on a
  later poll.
- **It decides nothing about a wake.** Every new fingerprint or condition-key set is an occurrence. The
  provider's `status` and `reason_code` ride along as data; the judge is the Event
  service's.
- `nextPollMs` is `interval_secs` (default `DEFAULT_MONITOR_CADENCE_SECS`, from
  `MIN_MONITOR_CADENCE_SECS` to `MAX_MONITOR_CADENCE_SECS`). An ended pull request or
  a completed run answers later polls with no events and no read.
- Data is bounded: the pull request's public facts
  (`_public_pull_request_observation`), with checks as counts (the
  `checks:incomplete` cut marker of an incomplete rollup not counted) and at most 20 failed check names.
- `test/test_kirocrew_watch_schema.py` checks real stdio answers against a pinned
  copy of the official Events schema (`test/fixtures/mcp_events_schema/`, with its
  source commit and Apache-2.0 licence).

### Started by the gateway

`mcp_gateway/owned_targets.py` holds the one table of servers the gateway owns
(`kirocrew-watch`, module `kirocrew_watch`). Nothing starts it at gateway start, and it
is in no agent spec:

- **The offer.** At broker start, with `mcp_gateway.event_subscriptions.enabled` on and
  backends shared (`mcp_gateway.enabled`: one owned backend serves every chat), the
  gateway lists the table's names no agent spec, crewmate spec or `mcp.json` of the user
  defines (`user_defined_names`, an unreadable file counts as defining every name) in
  the daemon's `KIROCREW_MCP_OWNED_TARGETS`, and fronts them beside its stubs. The daemon
  also drops a name a `KIROCREW_MCP_TARGET_` mapping serves. Either way the user's own
  server of that name wins and is launched as theirs, with no `gh` path. The broker
  runs only with a routed server, as every MCP event subscription needs today.
- **describe-session.** For an offered name, and only to the owning gateway (kernel peer
  pid), when no live connection of the session is registered for that name in any
  state, the daemon answers with constants (`owned_register`, `owned_initialize`): only
  the session key and the channel a live stub of the session carries come from outside
  them. So the first holder (the chat's own `monitor_watch` call below) starts the backend.
- **Register.** The daemon accepts a Register for an offered name only from the owning
  gateway, as an events holder, poolable, with exactly the constant pool key
  (`owned_register_refusal`); any other is `rejected`, with no fallback. One pooled
  backend serves every chat.
- **Launch.** `isolated_python_argv -P -m kirocrew_watch` on the daemon's interpreter, a
  code constant, so no launch approval is asked. The env is the daemon's, scrubbed as for
  any backend, with its Python settings kept (Kiro Crew's own code) and, for this backend
  only, the `gh` handoff from `provider_cli.prevalidated_monitor_gh_env()`: at each spawn,
  outside the sandbox and with no cached path, the file is validated under the monitor
  rule in force (`monitoring.require_system_cli`), and its device:inode
  (`_KIROCREW_GH_PREVALIDATED`) is passed with that rule
  (`_KIROCREW_GH_PREVALIDATED_RULE`). The child takes it only under that rule or a looser
  one. Without a `gh` that passes it is left out and the server answers the provider's
  setup error, as today. It runs in the shared backend sandbox like any pooled server.
  The resident ceiling counts it beside the routed servers, and a target swap keeps the
  offer in the daemon's spawn map (`target_replace.replace_targets`), so a respawned
  daemon still serves it.
- **The way in.** A chat gets a row on it only by its own `monitor_watch` call with
  `deliver: "events"` on a GitHub pull request (`mcp_tools.control_parts.monitor._events_watch`,
  applied by `session_directive_apply_monitor._monitor_watch_events`). The call has passed
  the harness's own tool limits, core dispatch's `managedToolPolicy`
  (`mcp_shared_dispatch`) and the PreToolUse gate, and its directive applies only under
  that call's recorded MCP identity or the record its tool parked (`session_directive`).
  The applier then passes what a monitor loop's arm passes: the binding checks
  `authorize_and_add_nudge` makes (`autonudge_authz.authorize_arm`; its admission check is
  asked again as the row is saved, `McpSource.subscribe(admit=)`), a stop on the session
  retained as evidence, and the critical audit before anything is created
  (`autonudge_authz.audit_arm`). It subscribes the chat to `pull_request.changed` with the
  pull request's `url` and its `interval_secs` (the default spelled out, so one watch is
  one row, and `start: "current"`, so its first poll carries the current state) as a
  watch row (`SOURCE_WATCH`, one live per session), which the Event
  service runs as the structured monitor
  ([monitor-architecture](../system-specs/modules/monitor-architecture.md), "Opt-in
  terminal wake"). No monitor loop is armed. A watch row is outside the 48 wakes a day
  of an event row: its budgets bound it. Its answer says whether the row is live or
  waiting for its first read. The tool refuses `also_wake_on`, and refuses while the
  switch is off. A build that polls only `mcp` rows never loads a watch row. Without `deliver` the tool and the applier are as
  before. The generic `subscribe` and `list(kind=event)` refuse the name, and
  `list(kind=sources)` leaves it out (`mcp_event_sink.gateway_owned`), for every chat. A
  user's own server of that name keeps its own answer.
- **Rights of a row.** Before discovery and before each request a holder sends, for a
  name this gateway offers, `mcp_event_sink._permitted_for` asks, after the server's own
  `mcp` ceiling, `mcp_owned_watch.owned_watch_permitted`: which server it is (the
  chat's holder's Register, or with no holder yet the daemon's `describe-session`
  answer to the gateway; one that is not the owned constants is the user's own server,
  which keeps the server's own answer), whether the tab the row sends to may host a loop
  (`autonudge_authz.loop_hosting_refusal`), and whether the governance ceiling permits
  `kirocrew-core/monitor_watch`, asked live every time as the PreToolUse gate asks it.
  Like a monitor loop armed today (`monitoring.controller.MonitorController.tick`), a
  row does not ask again whether later starts of the chat still carry the tool. No
  credential is passed or stored: `gh` reads its own sign-in.
- **Life.** The daemon restarts a dead backend like any pooled one (often by a
  transparent respawn no holder sees) and each row goes on from its stored cursor. The
  backend idles out with the pool (`mcp_gateway.idle_timeout_secs`) once the last
  holder closes.
- With the switch off nothing is offered, and every path is as before.

## The MCP-first rule

**A new LLM-facing capability MUST ship as an MCP tool, not only as a CLI
command.** kiro-cli calls MCP tools reliably and may refuse to run a CLI command
via bash. CLI commands stay for human use; the model uses the MCP twin.

Do NOT add regex to match natural-language variants of a command. The LLM does
the interpreting. Handler keywords are only for instant user-typed commands that
need no model round-trip (`cron list`, `spawn list`).

### Server and tool inventory

Managed servers, registered by `agent._MANAGED_MCP_SERVERS` and installed into
`~/.kiro/agents/kirocrew.json`:

| Server | Process | Tools |
|--------|---------|-------|
| `kirocrew-cron` | `kirocrew mcp-cron` (`mcp_cron.py` + `mcp_cron_*.py`) | `cron_add`, `cron_list`, `cron_update`, `cron_remove`, `cron_remove_all`, `cron_pause`, `cron_resume`, `cron_trigger`, `cron_secret_request` |
| `kirocrew-core` | `kirocrew mcp-core` (`mcp_core.py` + `mcp_core_parts/` + `mcp_tools/`) | spawn/subagent, learn, task, messaging, artifact, workflow, knowledge and session-directive tools (see below) |
| `kirocrew-computer` | `kirocrew mcp-computer` (`mcp_computer.py`) | `computer_list_apps`, `computer_launch_app`, `computer_get_state`, `computer_click`, `computer_drag`, `computer_type_text`, `computer_press_key`, `computer_set_value`, `computer_scroll`, `computer_perform_action`, `computer_end_turn` |
| `kirocrew-dashboard` | `kirocrew mcp-dashboard` (`mcp_dashboard.py` + `mcp_dashboard_*.py`; its tool list in `mcp_dashboard_tool_list.py`) | `chat_folder_tree`, `chat_folder_create`, `chat_folder_move`, `chat_folder_update`, `chat_folder_move_session`, `chat_folder_delete`, `chat_tag_list`, `chat_tag_create`, `chat_tag_update`, `chat_tag_assign`, `chat_tag_column_list`, `chat_tag_column_create`, `chat_tag_column_move`, `session_move_to_column`, `chat_session_pin`, `chat_session_pin_move`, `session_create`, `session_fork`, `session_stop`, `session_end_wait`, `session_retry`, `session_continue`, `session_set_model`, `session_reload`, `session_rename`, `session_generate_title`, `session_set_color`, `session_set_note`, `session_close`, `session_revive`, `session_history_list`, `session_send`, `session_broadcast`, `session_status`, `session_adopt`, `session_handoff`, `session_release`, `session_read_message`, `session_summary`, `session_queue`, `work_dispatch`, `work_grant_mcp`, `session_run_queued` |
| `kirocrew-work` | `kirocrew mcp-work` (`mcp_work.py`) | `work_brief`, `work_report`, `work_ledger_read`, `work_ledger_rebuild`, `work_ask_record`, `work_ledger_record`, `accept_eval` |
| `kirocrew-crew-log` | `kirocrew mcp-crew-log` (`mcp_crew_log.py`) | `crew_log_list`, `crew_log_read`, `crew_log_projection` |
| `kirocrew-debug` | `kirocrew mcp-debug` (`mcp_debug.py`) | `debug_gateway`, `debug_refusals`, `debug_threads`, `debug_processes`, `debug_snapshots` |
| `kirocrew-panel` | `kirocrew mcp-panel` (`mcp_panel.py`; its tool list in `mcp_panel_tool_list.py`) | `panel_publish`, `panel_templates`, `dashboard_fields`, `dashboard_types`, `dashboard_write`, `dashboard_save`, `dashboard_templates`, `dashboard_preview`, `dashboard_apply`, `dashboard_rollback`, `dashboard_snapshot` |
| `kirocrew-guide` | `kirocrew mcp-guide` (`mcp_guide.py`) | `guide_list_actions`, `guide_start`, `guide_status`, `guide_cancel`, `list_change_kinds`, `find_setting`, `get_member_capabilities`, `diagnose_settings`, `propose_change`, `get_change_status`, `search_docs`, `find_ui` |
| `kirocrew-mate` | `kirocrew mcp-mate` (`mcp_mate.py`) | `update_self`, `set_model`, `set_approval_mode`, `find_capabilities`, `request_capabilities`, `goal_read`, `set_goal`, `set_key_results`, `set_check_ins`, `offer_dashboard_page`, `key_result_progress`, `save_goal_report`, `save_notes`, `memory_list`, `propose_memory_changes`; `decision_card`, `decision_card_withdraw` and `decision_card_list` (`mcp_mate_decision_cards.py`) only while the `decision_cards` Feature Preview is on, and `command_picture` with them where its call needs no approval |
| `kirocrew-secrets` | `kirocrew mcp-secrets` (`mcp_secrets.py`) | `call_api_with_secret` |

`kirocrew-guide` is a platform capability: it is always emitted (not `opt_in`),
so the default `kirocrew` template, every Bot built from it, the worker
derived from it, and every dashboard session on them mount it, deferrable by
Tool Search like any other MCP server. The conductor and background templates
(`agent_materialization/conductor_agents.py`, the knowledge, research and
heartbeat agents) keep their own narrow server sets and do not mount it: they
are driven by patrols and dispatch, not by a person at the dashboard, so they
have no one to show a guide or card to. For the same reason a `subagent:` run on the
KAS engine does not start it, nor `kirocrew-mate`
(`kas_agents_session_hoist.SUBAGENT_REFUSED_SERVERS`): a sub-agent never talks to the
person, and its guide and card tools refuse that caller. It is its own server because the server
is the unit of assignment, authorization and governance: an operator or a policy
can withhold the whole set at once. A fresh build references it from the shipped
defaults; an existing default spec gains the `@kirocrew-guide` ref and the grants
once (`guide_platform.grant_guide_platform_once`, recorded by the
`guide_platform_granted.json` marker after the spec is written), and keeps
whatever its owner does with them afterwards. Its entry carries no `autoApprove`,
and doctor never mints a whole-server `allowedTools` grant for it
(`cli_doctor._NO_BLANKET_ALLOW_MCPS`). Exactly the twelve tools in
`agent._GUIDE_AUTO_GRANTS` are exact `allowedTools` grants, each through the
same `auto_approve._apply_allowed_tools_ceiling` path every grant passes, so a
governance ceiling that denies one keeps it out and the user is asked instead:
the reads (`find_ui`, `search_docs`, `guide_list_actions`, `guide_status`,
`list_change_kinds`, `find_setting`, `get_member_capabilities`,
`diagnose_settings`, `get_change_status`), the offers (`guide_start`,
`propose_change`), which change nothing until the user presses the card's own
button, and `guide_cancel`, which only removes this conversation's pointer. A
tool added to the server later is not in the tuple and asks first. KAS
permissions derive from that final filtered list. A harness whose projection
does not carry the server reports it through the ordinary unresolved-ref doctor
row ([agent host contract](../system-specs/modules/agent-host-contract.md)); nothing special-cases its
absence.
`kirocrew-mate` (`mcp_mate.py`) is the Bot's own record, mounted on the
same specs on the same terms (always emitted, no `autoApprove`, its own server so
the set is withheld as one and the guide set stays the user's help with the
dashboard; an existing spec gains the ref and `agent._MATE_AUTO_GRANTS` once,
`mate_platform_granted.json`, and `command_picture` once more beside a kept
`decision_card` grant, `command_picture_granted.json`). That last grant is written whether
the `decision_cards` Feature Preview is on or off, and each tool list of this server reads
the policy again; with the preview off the tool is not listed. `command_picture` is listed
only where its call needs no approval card, so a command's picture never costs the
owner a card of its own: the policy answer says `command_picture: true` only for a
Bot's own chat on kiro-cli or KAS whose agent file grants the tool, with the ceiling,
the profiles and the operator's lists letting the grant stand
(`command_picture_grant.py`). A harness that is not handed the grants (Claude Code and
the other mirrored hosts), a file without the grant and a policy that could not be read
leave it out, in every approval mode, and the chat's guidance does not name it there.
On KAS and the mirrored hosts a session of Kiro
Crew's default agent starts it only on a Bot's own thread: a member key in any of
its three spellings, or an app's turn for a Bot
(`member_mate_tools.session_uses_mate_tools`, with no agent read as the default
one). Every other session of that agent (a dashboard chat, the CLI, a channel, a
cron run, a pre-warmed session) has no caller its tools answer, so the KAS
projection drops the server's entry and refs from the spec
(`without_idle_mate_server`) and withdraws its pooled stub with the stubs
`session/new` and `session/load` drop, and both mirrored array paths drop the
element and the stub (`without_idle_mate_elements`). Only the array satisfies a ref
on a mirrored host, so the spec snapshot their unresolved-ref guard judges drops the
server too, after the drop record is read from it
(`AcpClient._prepare_spawn_workspace`, `AcpRuntime._mirrored_session_mcp`).
kiro-cli, which starts the spec's own servers from `--agent`, and Pi, which composes
its array with no mirror, keep it on every session. On KAS and the mirrored hosts
such a session's MCP report and its per-session server status no longer list
`kirocrew-mate`, as a server or as an unresolved ref; the configured view
(`/api/mcp/active`), doctor's stub check (`_STRICT_IDENTITY_SERVERS`, which reads
the stubs, not a session) and every other agent are unchanged
(`test_kas_idle_mate_server.py`).
Its tools are named for what they do and act on
the CALLING Bot only, never on a name passed in, in two tiers that follow
who owns the field. `update_self` writes the presentation the Bot owns (its
display name, description and ghost face, `members.SELF_EDITABLE_FIELDS`) at
once through `POST /api/member/self/update`: the gateway resolves the member from
the caller's pinned-thread slot, cleans each value by its own rule
(`members.update_member_self`), publishes the record, writes `member/config` to
the member's event log, keeps the previous values in its own bounded in-process
record (`dashboard/member_self_changes.py`) and draws one `card` row of surface
`self` in the Bot's conversation (`chat_cards.record_self_change`) with the
faces and labels to show and an **Undo**. The undo is the user's click,
`POST /api/members/{slug}/self-changes/{id}/undo` with `{"slot"}` naming the
conversation the page is showing, owner-only cookie auth off the strict prefix:
it restores from the gateway's record, never from the row (the transcript is
agent-writable, so a row copied into another Bot's chat with its id and
slug intact is refused: the record must have been made in the conversation the
button was pressed in, and a request naming none is `400 slot_required`), and
marks the row `undone`; a record the gateway no longer holds answers 410. The
record is kept, and the change undoable, only while every retained value fits
`members.MEMBER_DESCRIPTION_MAX_CHARS` (a string by its length, as the write
path measures it; an avatar mapping by its serialized length). `set_model`, `set_approval_mode` and
`request_capabilities` are the card tier: `POST /api/member/self/propose` fixes
the kind (`crewmate.update`, `crewmate.capabilities`) and the member and runs
the same propose body `propose_change` runs
(`handlers.change_cards.propose_for_caller`), so the Bot names the ask and
the user presses the same card; the outcome reaches the Bot on its next
turn, as every card outcome does. A `set_approval_mode` for the mode the thread
already runs in (a record pinning none opens in
`MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE`) is refused `no_change` rather than
drawn as a card from an empty value.
`find_capabilities` is a read for the Bot's conductor: `POST
/api/member/self/capabilities` (`handlers/member_capability_catalog.py`)
answers what the Bot's worker has (`mate_worker.resolve_worker_spec`), the
servers and skills this gateway has loaded that it lacks, and, for a `query`,
the MCP registry search the MCP page runs (`mcp_discover.search_registry`,
external text redacted). Data only, never a transport. A `request_capabilities`
draft that names `additions` has them resolved by the gateway into the card's
operations (`additions_to_draft`): a gateway server's own entry, an MCP
source's install plan (`mcp_discover.registry_install_plan`, the spec
`/api/mcp/discover/install` would write), or a loaded skill (an edition
package is refused `edition_package`, naming its `mcp.install` card, as for
`request_server`); the card states
where each comes from and which tools would run without asking, and pressing it
writes the Bot's own file in place (crew-mode.md, "Conductor and
worker"). The worker mounts neither tool (`MATE_WORKER_EXCLUDED_TOOLS`).
The Bot's goal (`member_goals.py`, `member-records/member-goals/<slug>.json`, never
`member-rules/`) splits the same way. `set_goal` and `set_key_results` are card
asks (`crewmate.goal`, `crewmate.key_results`, applied and undone through
`PUT /api/members/{slug}/goals/long-term|key-results` with an `expected`
compare-and-set; a goal card adds a goal, or replaces one by `goal_id`, and the
Undo of an added goal removes exactly that one). `goal_read`, `key_result_progress` and `save_goal_report`
are direct reads and writes through `/api/member/self/goals/*`
(`dashboard/handlers/member_goals.py`). `save_goal_report` files a weekly
report or monthly review under `Crewmates/<name>/Reports`, as `markdown` or as
`html` (one self-contained printable page, one of the two), and sends one
notification linking it. `save_notes` replaces (an empty `text` clears) the Bot's own briefing
(`members/<slug>/briefing.md`, its `[CURRENT ASSIGNMENT]` section) through
`/api/member/self/notes` (`member_notes.write_member_notes`, the read side's
pinned, no-follow open), under the same admission as the goal writes. When
one of these writes, or `update_self`, loses its reply (`transport_error`), the
tool says the outcome is unknown and what to check, never that it was not saved. The
route pushes one `agents` refresh for the write and records the notes file as
seen (`agent_folders.announce_briefing`), so the end-of-turn folder check
does not announce the same write again. These goal operations are deliberately
NOT in `_USER_TURN_OPERATIONS`: the check-in turns of
`dashboard/goal_reminder.py` are gateway-authored hidden turns in the
Bot's own thread, and recording readings and filing reports is what they
are for. Every other admission check below still applies. Three card asks
are admitted without a turn the user sent: any turn in the Bot's own
pinned thread (a check-in, a sub-agent's result coming back, the goal-setup
nudge of `dashboard/goal_setup.py`) may call `set_goal`, `set_key_results` and
`set_check_ins`. `_resolve_agent_caller(..., own_goal=True)` (passed only by
`member_self.api_member_self_propose`) admits such a turn when the slot is a Bot DM thread
and marks the request `REQ_OWN_GOAL_TURN`; a channel turn is still refused. The
route then refuses every other request (`model`, `approval_mode`,
`capabilities`) with `not_user_turn`. Each is a card: nothing changes until the
user presses it, so the Bot may raise its own goal, milestones and
check-ins whenever its work calls for it.
The workspace, memory store, member id, key and template are not the
Bot's to change or to ask for.
Its guide and card tools, and every `kirocrew-mate` tool, work only for a turn
running in a dashboard slot, and all but `guide_start` only for a turn the user
sent there. The gateway's admission
(`dashboard.handlers.guide._resolve_agent_caller`, shared by the card and member
routes) first requires the session key the call names to be attested by
the transport (`member_memory_auth.session_key_is_attested`: the socket peer, or the
shim's signed per-session token; else 403 `unattested_caller`), then resolves the
caller's session key to its slot and then reads
the provenance the turn runner recorded: the slot must be executing a turn now
(`turn_running`), and that turn must not have been opened by a messaging channel
(`_turn_channel_origin`, set from `_run_chat`'s `_directive_channel_origin` at the
turn's start and cleared at its end) nor have taken a channel steer since
(`_turn_channel_narrowed`). Proposing a card (`propose_change`), changing the
calling Bot's own record (`update_self`, its card-backed asks), or taking
`find_ui`'s live observation (`guide.observe`) also needs
the turn to be one the person sent (`_turn_user_sent`, set from
`_directive_user_origin` the same way): a loop wake, a cron or app injection, a
`session_send`, a subagent completion and a Bot's hidden first-welcome
kickoff are refused with 403 `not_user_turn`, while their reads still answer.
One gateway turn may still raise a card: the turn that continues, after a press, a
card a person's request raised in the same chat (its row's `injectKind: card_result`
and `cardIds`, and the card's private `raised_on_person_turn`, or for a restart card a
chat joined, its private `person_asked_in`; `handlers.guide_turn_origin`), and only for
the card-raising operations. Every
card tool answers `not_user_turn`, `unattended_caller`, `subagent_caller` and
`app_caller` with one sentence (`change_card_asks.NO_PERSON_ASKED`: only a person can
ask for a change to Kiro Crew; tell the user what you found and let them ask in a
chat), so the agent tells the person instead of retrying from another turn.
`guide_start` does not need the person's own turn: its offer is a card that does
nothing until they press Start, and nothing a guide carries takes effect without
another press of theirs (`crewmate.create` only opens the New Bot form with the
fields filled in, its step says the assistant filled them, and the Bot is created
by the person's own Create through `POST /api/agents`), so any turn in the live
slot may offer one. A turn the person did not send may replace only a guide that
is still an offer, never one they started, even after its tab's lease lapsed
(409 `guide_in_progress`, `GuideStore.start_superseding(replace_started=False)`),
and its `guide_cancel` refuses a started guide the same way
(`GuideStore.cancel_by_caller(user_sent=False)`). Whether the turn is the person's
is read once, at admission (`REQ_USER_SENT`). In an app's session `find_ui` drops
every guide_ref whose action that session may not start.
An app's own session (its live slot carries the app's name, `slot._app`,
and the app the transport derived from the calling session matches it) may use
`guide_start`, `guide_status`, `guide_cancel`, `guide_list_actions` and the
language read; it may start only `ui.show`, `ui.find` and `app.show` for its own
app (`guide_app_show.check_app_session_actions`; any other action is 403
`app_scoped_caller`, another app's `app.show` 403 `foreign_app`). The same label
and page refusals apply to it as to every caller: no `ui.find` of a control whose
name widens what the agent may do, and no trust-root page. The `app.show` action
points at a control an app declares in its manifest (`contributes.guideTargets`),
checked against the named app's own declarations (an undeclared one, or one app's
target named through another app's name, is `unknown_target`; a label that widens
what the agent may do `sensitive_label`). The person's own dashboard session may
start it for any enabled app. The language read
(`GET /api/guide/agent/language`) and the observe answer carry the declared
targets the caller may be offered (`app_targets`): an app session's own app's,
the person's every enabled app's (at most 200, and `app_targets_truncated` says
the cap cut them). `find_ui` puts an app session's matching ones first and
the person's after the dashboard's own results (none when the search names a
`surface`: an app's page is not one), each with an `app.show` guide_ref unless the
catalog would refuse its label; such a row carries its label and page only,
and its `next` tells the agent to answer in words. With no dashboard matches,
matching controls from distinct apps are tied, so the agent asks which app the person means.
A Slack or Discord conversation is mirrored into a
dashboard slot, so a live slot alone is not enough: a message from the channel,
whether the gateway runs it on the mirrored slot or on the channel's own session,
is refused, while the user typing into that same slot in the dashboard is
admitted. Every other caller without a dashboard turn (the CLI, a schedule, a
subagent, an app, or an identity the shim cannot verify strictly) is refused too,
and each refused tool answers one line --
`Error: <tool> needs the dashboard: <reason>. Nothing was shown and nothing
changed. ...` (`mcp_guide._off_dashboard`, keyed on the gateway's
`no_live_slot`/`no_dashboard_turn`/`channel_caller`/`subagent_caller`/
`unattended_caller`/`app_caller`/`app_scoped_caller`/`missing_session_key`/
`not_user_turn`/`unattested_caller` codes) -- while `find_ui` and
`search_docs` still answer in text, every result `live: not_observed`. `guide_start` only offers a
card the user must press Start on, and `guide_cancel` only stops this
conversation's guide, undoing nothing the user saved. A conversation has at most
one live guide, and a new `guide_start` replaces it rather than being refused:
once the new offer validates, the unfinished one is cancelled with reason
`superseded` and broadcast before the new offer's row lands, and the answer's
`superseded` lists its id, so the agent never checks for or cancels a guide
first (`GuideStore.start_superseding`; an invalid offer leaves the old guide
alone, and only a guide whose save is in flight refuses the new offer as `409
guide_saving`). A refused `guide_start` returns its error followed by a line saying
no guide card was shown, and an offer no tab received (`delivered_clients: 0`)
carries a `next` that forbids describing a card as on screen, so the reply cannot
claim a card the chat does not hold. A `find_ui` search whose results include a
`guide_ref` returns a `next` naming that result and telling the agent to pass it
to `guide_start` before writing, even when the result carries a blocker. A
`guide_ref` ranked below a `find_ref` wins only when its own words matched the
question more closely (`match`: exact label, label phrase, search term or
phrase, then tokens); otherwise the better-ranked find is offered. An
`ambiguous` search gets that `next` only when its tie settles on facts
(`_tie_pick`): tied results that are one location or whose guides lead to the same
place are guided to the first; otherwise the tied control the user's tab shows now
(`live` `pointable`/`offscreen`) wins, else the tied results on the feature's own
page (a page result itself, or a control whose id namespace names the page it is
drawn on: the Bots page's "New mate" over the one on Customize),
first-ranked. A tied result with no guide at all (a page the rail has no entry
for) never wins over a tied control that has one: the Settings Webhooks tab is
guided, not the Webhooks page. Candidates on two
different pages, or a pick that removes something or sits under the agent's own
ceiling (`guide_catalog.is_trust_root`), are answered with alternatives instead:
their `next` says no guide is offered and that the reply must not refer to a
guide, a card or a highlight until `guide_start` has returned one ("the guide
above" with no card on screen). A channel's Settings page (`settings.sub.channels.*`)
gets its guide with a note that its token fields are credentials: the walk ends
on the page, and the reply describes the fields in words, never guiding to one
or asking for a value. A preview feature's `next` also rules out any reply
option that offers to take the user to the Developer settings. The server's
instructions (`mcp_instructions.GUIDE`) and `find_ui`'s description both tell
the agent to write no text before these calls: every word it writes is shown,
so a "Let me check the real layout first" line reaches the user ahead of the
guide.
`guide_start` also takes
the agent's own plain words: an optional `intro` (at most 200 characters, shown
on the offer card and the first step) and an optional `note` per action (at most
160, shown under that action's final step). The gateway refuses, never
truncates, text with links, markup or control characters; the dashboard still
draws its own template line for every step and attributes the words to the agent
([learn-cron-dashboard](../system-specs/modules/learn-cron-dashboard.md#registered-action-guides)).
There is no server-wide grant or `autoApprove` entry. Session checks, browser
acceptance and owner-only save controls remain in force.
It lets an agent offer the human a non-modal pointer through a REGISTERED
dashboard action (`guide_catalog.ACTIONS`: `settings.show`, `crewmate.create`,
`mcp.open_add`, `ui.show`, `ui.find`); the agent sends an action id and parameters, never a
selector or code (`ui.find` names a page of the index and a control's on-screen
name; see "Pointing at a control by its name"). `ui.show {location_id}` points at one indexed UI location: the
gateway accepts the id only when the packaged `ui-index.generated.json` carries a
version-2 `guide_plan` for it (`guide_catalog.ui_show_plans`), or, for an
`auto:` id, when the build-time auto tier the bundle ships names this very index
(`base_input_digest` and `base_build_digest`) and gave the id a guidable
`guide_policy` (`point` or `caution`) and a single-step plan
(`guide_catalog.ui_auto_tier`; no file or another build: `unknown_location`). An auto record also carries that plan as
`auto_plan` and the auto tier's own `build_digest`, which only a bundle stamped
by the same generator run carries (see "Auto locations a guide may point at").
It stores every
placement's step ids (`placements: {<placement id>: [<step id>, ...]}`,
`plan_version: 2`, `step_count: null`) on the guide's action record. The claim
names the placement the tab walks (`POST /api/guide/claim` `placements`, one
entry per action: the `ui.show` action's viewport placement id, `null` for any
other action; missing for a `ui.show` action is `409 placement_required`, an id
the plan lacks `400 unknown_placement`), and under the claim's own revision bump
the gateway records that placement, its `step_ids`, `step_count` and step kinds
(all `ui`) from the record's own plan (`guide_catalog.claim_placement`), so step
kinds are read per record (`record_step_kind`), not from the static catalog. A
progress report on such an action must carry the current step's recorded
`step_id` (else `409 wrong_step`), and a recovery to an earlier step its
`resume_step_id`; a fixed action's report carries none (`400 invalid_step_id`).
A takeover may re-pick the placement only for an action the guide has not
started (a later one, or the current one at its first step); otherwise a
different placement is `409 placement_locked`. A replay forgets the recorded
placement. Version-1 plans (one `step_count` shared by every placement) were
migrated in one go: the generator, the packaged index, the gateway and the
bundle all moved to version 2 together, and a version-1 plan in an index is
treated as malformed and left out. The record
also carries the index's `build_digest`; the browser resolves the same plan
from the generated `uiLocations/guidePlans.gen.ts` and refuses the guide with
`build_mismatch` when the bundle's `GUIDE_BUILD_DIGEST` differs, reporting it
on `POST /api/guide/refuse` (only the guide's `reason` moves). See "Guide
plans" and "Live observation" under find_ui. The shim is stateless and sends the strictly resolved session
key to the strict-internal `/api/guide/agent/*` routes, which derive the caller's
slot only from that key against the LIVE slot table and refuse apps, subagents,
unattended tabs and a key with no open slot. All guide state lives in the
gateway (`dashboard/guide_runs.py`, in memory, 30-minute TTL, 45-second tab
lease, revision compare-and-set); the owner's browser reads and advances it
through the cookie-authed, owner-only `/api/guide/*` routes and receives
owner-only `guide_update` frames. A browser advances only UI steps. A mutation
step completes only through `handlers/guide.run_guided_crewmate_create`, which wraps the
existing owner-only `POST /api/agents`: the tab names the guide in
`X-Guide-Id`/`X-Guide-Tab`/`X-Guide-Revision`, the request is associated before
the handler runs, and the guide advances only from that handler's own 200
response (the new Bot's `member_id`). A cancel or expiry in between retires
the association. A step whose target does not appear within the tab's bounded
wait is reported `target_missing`; that status is the gateway's and is
recoverable: when the owning tab sees the SAME step's target again (the human
came back to its page, by the panel's "Go back to this step" -- the action's own
enter navigation -- or any other way), it reports `target_found` and the gateway
returns the guide to `active` on that step without advancing it. When the page
instead comes back at an EARLIER step of the same action (a form that keeps its
step in local state, like the Bots wizard, starts over once remounted),
the tab reports `target_found` with `resume_step_index` and the gateway moves the
guide back to that step -- never forward, never across a pending save
(`invalid_resume_step`). A tab whose current target is absent while an earlier
step's target shows counts the step missing after 1.5 s rather than the full
bound. An `observed`, `target_missing` or recovery report that fails is offered again every
2 s, up to five times (an offer made while the previous report is still in
flight is not sent and does not count), and its error clears once a report lands; only when the
step's reports have run out of attempts does the panel say the guide stopped
(a first failure, or an unrelated one such as a lease heartbeat, never does),
and it then offers "Go back to this step", which starts the
tracker afresh even on the same page. A guided save waits (up to 3 s) until the
owning tab's guide is on that action's commit step before it reads the guide
headers, so a fast Create is credited at the step the gateway moved to. When
the guide does not get there in time (a report still in flight, failed, or not
sent yet), the save goes ahead uncredited and, on success, the tab ends the
guide with `cancel` reason `saved_without_guide` (the only reason besides the
default `cancelled_by_user` a browser may give; anything else, including a
non-string, is `400 invalid_reason`). The close is pinned to that guide: a
`409` (a late report moved its revision) re-reads it and retries at the new
revision once that re-read has landed (never on a timer alone), up to three
attempts within 15 s, only while it is still the same live guide of this tab
on the same action. The crew log's `guide/finished` entry carries the same
`reason`. Its result reads "Your change
was saved; the guide ended without confirming it", never "completed" without
the gateway's evidence and never a bare "cancelled"; the reason is kept on the
conversation row (`meta.card.reason`), so the line reads the same after the
store has forgotten the guide. A save the server refuses
outright (a 4xx) clears the step's "submitted" state, and the guide stays on
`crewmate.create`'s one step, the New Bot card's Create, so the person can
press it again. `target_found`
is a no-op on an active guide, is refused on a terminal one, and needs the owner
tab, so a cancelled, expired or completed guide never resumes; a reloaded tab
(a new tab id) takes the guide over explicitly, which walks it back to the
step's page. Every browser route sweeps before it acts, so the old tab's lease
can lapse inside the takeover's own request: a claim made at the revision that
lapse moved the guide on from is accepted while nothing else has moved it
(`lapsed_from_revision`), and no other write is. A claim or a lapse keeps a
missing step's reason (`ambiguous_target`, `not_found`, `gate_off`, ...), so
the tab that takes it over draws why the step is missing instead of a bare
"stopped". The person's Cancel (`cancelled_by_user`) always succeeds: from any
of their tabs, at any revision, and on a guide that already ended (answered as
it stands); only the automatic `saved_without_guide` close keeps the revision
and owner-tab checks. A refused write is said from the catalog by its `code`
(`components.guideLayer.error_moved` / `error_ended` / `error_generic`), never
with the gateway's English `error` text. A tab that already showed a step's target and then navigates off
that action's page says so at once ("You left this step", with the same way
back) instead of waiting out the bound; that state is the tab's own and reports
nothing. `mcp.open_add` takes no parameters and has only UI steps: it
points at the existing MCP servers tab, its Add button, and then the form's
paste box (where the web address, command or JSON goes), and completes
when the person presses Done there -- never when a server is saved. A
`ui.find` whose label is the name of a page its route opens is refused
(`no_entry`): such a page has no entry in the navigation rail (Logs, Webhooks),
the guide never opens a page itself, and its path is given in words. A page
the rail draws (a registry row, an app's own row, or a `NavItem` App.tsx draws
by hand, which the generator reads as `collectNavItemPaths`: Discover, Library)
is indexed `entry_kind: rail`, and its `find_ref` names that entry with no
route, so the guide stays where the person is. The tab still honours a
`page: true` find (the link outlined while away, a last step bound to the page
by `ack.at`), but the gateway no longer emits one. A
`ui.find` for a control the index plans a `ui.show` walk to
(another page, behind a pick or an editor section) is replaced by that walk
before the guide is offered. Settings
credential and security-ceiling controls are excluded from the catalog.

The same server carries **change cards**. `propose_change(kind, params, reason?)`
names one REGISTERED kind (`change_card_catalog.KINDS`: `setting.change`,
`schedule.create`/`.update`, `crewmate.create`/`.update`/`.capabilities`,
`crewmate.goal`/`.key_results`/`.check_ins`,
`template.update`, `mcp.install`/`.add_custom`/`.toggle`, `connection.connect`,
`secret.save`, `trust.app`, `denied_command`, `folder.steering`,
`workflow.save`/`.update`, `app.install`/`.update`/`.uninstall`/`.enable`/`.disable`,
`skill.install`/`.remove`, `plugin.import`); trust-root files have no kind.
`crewmate.import` is the owner's own (`APP_ONLY_KINDS`, refused `app_only`) and
`crewmate.dashboard_page` the Bot's own `offer_dashboard_page` ask
(`SELF_ONLY_KINDS`, refused `self_only`).
`template.mcp_server` is not one of them: its server entry is the gateway's own, so
only `request_server` raises it (see *Asking for an MCP server mid-chat*).
`setting.change` takes a Settings-registry `setting_id` (found with
`find_setting(query)`, which returns up to ten matches with `writable`,
the current value and the allowed values, never a credential value) or a raw
config `path`. A `path` segment after the first may also hold a capital or `-`,
as a Bot or app name does, so `agents.<name>.approval_mode` reaches the resolver
for every Bot name and is refused there `setting_not_editable`, like every path
that is not an `_EDITABLE_CONFIG` key or a dashboard key (a Bot's own fields are
a `crewmate.update` card). `find_setting` matches a query word at the start of a
word in a setting's id, label, help or config key, after dropping question words
such as `how`, `do` and `I` (kept when nothing else is left); a setting ranks by the
words it holds, a word in its id or label counting three times, and a word found
on many settings counting for little. A setting's words are split and stemmed once per
process (`change_cards_settings._stems` is cached per text, up to 4,096 texts), not on
every search, since the registry is packaged data. The write target is resolved from data: the dashboard-config
controls in `change_card_catalog.DASHBOARD_SETTINGS` (Response Verbosity and the
other Chat toggles) write `PUT /api/dashboard/config` with a one-key partial
body, a registry `configKey` the config route accepts writes
`PATCH /api/config/kirocrew`, and anything else is refused `no_write_path` with a
pointer to the `settings.show` guide; so is a `str_list` key such as
`skills.extra_paths`, since a card carries no list value. The value must be one of the control's
own options. A string-list setting (`change_card_catalog.DASHBOARD_LIST_SETTINGS`:
Selectable Models' hidden models) takes `op` (`add`/`remove`) and one `item`
instead of `value`, and writes the Settings page's own one-item delta key
(`model_picker_hidden_models_add`/`_remove`) to `PUT /api/dashboard/config`;
`find_setting` reports it as `value_type: "string_list"`, its undo is the
reverse delta, and its risk is `normal`. A `setting.change` on a setting the config
schema marks `restart=True` (`find_setting`'s `restart_required`) is not a card of its
own: it joins the gateway's one pending restart card, `restart.gateway`, which
`propose_change` cannot name (403 `use_setting_change`), and its optional
`after_restart_note` (at most 1,000 characters) is what this chat's turn after the
restart starts with ([learn-cron-dashboard](../system-specs/modules/learn-cron-dashboard.md),
"A change that needs a restart is one restart card"). `schedule.create` takes exactly one of
`cron_expr` (recurring) or `at` (one-time: a local ISO-8601 date-time with no
offset, read in the card's `timezone`, else the configured zone). For `at` the
gateway resolves the instant (`change_cards.one_shot_context`; a time already
gone is refused `at_in_past`), sends it as epoch `at` to the same
`POST /api/crons`, which creates a single-fire job deleted after its run, and
marks the card record `once: true` with `run_at_local`, so the dashboard can show
"Runs once"; undo deletes the job as for a recurring card. The
gateway validates the parameters, reads the current state itself, and derives the
card's title, the `changes` rows, the `risk` (`normal`/`tighten`/`widen`/
`code_exec`, computed from the diff, never from the kind) and the ordered request
plan against the EXISTING settings-page routes. `risk` is the single worst label
the badge shows, but the "grants something the member runs without asking"
acknowledgement is carried as its own `widen` flag beside it, because a
`crewmate.capabilities` draft can both launch code and expand auto-approval at
once: `code_exec` wins the label while `approval_expanded` still sets `widen`, so
the acknowledgement a plain-widen draft requires is not dropped. Every other kind
leaves `widen` False and the gate stays driven by `risk == "widen"`. The browser
requires the acknowledgement on `card.widen === true || risk === "widen"`, and an
old signed record missing the field derives it from the capability impact on rebuild rather than
reading it as False (`rebuild_record` skips the `widen` comparison when the record
predates it). A setting whose VALUE is a command this machine then runs is
`code_exec` whatever its before/after (`change_card_catalog_kinds._CODE_EXEC_SETTINGS`:
among them `dashboard.terminal.shell`, the shell the dashboard terminal launches;
`agent.acp_backend` and `agent.kas_bundle`, the harness program a session runs;
`session.pool_agent`, the spec warm-pool processes start with;
`dashboard.remote_editor.host`, where the user's editor offers its SSH keys; the
`session_environments` keys that pick the machine a session's commands run on; and
the Strands provider, model and env keys): such a value has no widen/tighten
direction, so the diff order is not consulted for it. The agent's `reason` is stored
separately as plain text, and refused (`400 invalid_text`) when the
exfiltration-URL scrubber or the credential redactor would change it
(`guide_catalog.needs_redaction`, the same rule `guide_start`'s intro and notes
follow): it is shown as written, so it is never stored redacted. The same rule
covers every agent-supplied parameter: `change_cards.check_param_text` walks the
validated `params` (every nested string and dict key -- a schedule message, an MCP
server's args, env, url and headers) and refuses the proposal with `400
invalid_text` naming the offending path, because the card shows the parameters
and Apply sends them as written; the plan is never rewritten at publication. An
ordinary server URL is not exfiltration-shaped and passes. Because of that, an
`mcp.add_custom` card (no longer raised by an agent: `propose_change` refuses it
with `use_request_server`, and `request_server` raises `mcp.server` instead) shows
everything Apply sends: the full launch line
(`shlex.join` of command and args, or the url; the row wraps), every env and
header value (`KEY=value`, `Name: value`), and any other spec field, each passed
through the credential redactor as a second line of defence. An `mcp.install` card
sends only the provider and id, so its server lands switched off: the card shows
`Enabled: false`, and the kind's summary tells the agent to send the user to the MCP
Servers page after Apply, to review the launch and turn the server on there. A `capability` package is installed switched on and has no such row. A card
stored without the row is kept and shows it (`rebuild_record`). `list_change_kinds`, `find_setting`, `get_member_capabilities`, `diagnose_settings`, `propose_change` and `get_change_status` are exact
`allowedTools` grants on every agent (`agent._GUIDE_AUTO_GRANTS`)
because none of them can change anything: the strict-internal
`/api/cards/agent/*` routes use the guide's caller checks and only create or read
a card in the caller's own slot. `search_docs(query? | page, offset?)` on the
same server is a read of the packaged user docs (`kiro_crew/docs/*.md`, pages
named from the directory's own listing so no caller string becomes a path; up to
5 results with 3 matching lines, pages in 12,000-character chunks). A query is
matched word by word at the start of a word, after dropping question words such
as `how`, `do` and `I` (kept when nothing else is left) and one common ending
(`reminder` finds `reminders` and `remind`, `reply` and `replies` find each other;
`_` starts a word, so `cycles` finds
`max_cycles`). A page ranks by the query words it holds, each worth more the
fewer pages hold it, twice as much in the page name and half again in its
opening lines, then by how often it says them; a word found on nearly every page
(`use`, `set`) counts for little. A page that misses some query words keeps
only the share of that word score its held words carry, each word's share being
its rarity, so a name holding `task` and the start of `run` (`task-runner`)
cannot outrank a page holding every word of "run a task in the background",
while a missed common word costs almost nothing. The word itself, with a common ending
(`updat` + `e`, `automatic` + `ally`), counts full; only the start of a longer
word (`mode` in `model`, `run` in `runner`) counts half. A tie goes to the
shorter page name. Only the pages it returns are split into lines for their title
and matching lines; every other page is only scored. It calls no
gateway route, needs no caller identity, and is granted as
part of `agent._GUIDE_AUTO_GRANTS`; so is `find_ui`, the read of the packaged
dashboard location index described in
[find_ui and the UI location index](#find_ui-and-the-ui-location-index). `diagnose_settings`
(`GET /api/cards/agent/diagnose[?topic=]`) is a pure read: every config and
dashboard-config key whose value differs from its `KiroCrewConfig()` default,
joined to the Settings registry, with credential-like keys (the `find_setting`
predicate, also split on `_`) reduced to `{set: bool}` and nested credential keys
scrubbed the same way, plus the newest 50 "Dashboard: ..." lines from Global
memory history -- unless the caller's memory reads are disabled (a Temporary
session, the same `_shared._blocks_reads_session` test the recall route
refuses on): then history is never read, `recent_changes`
is `[]` and `recent_changes_withheld: "memory_reads_disabled"` says why, while the
findings and settings, which are not memory, are still answered; output is capped at 48,000 characters. Its `findings` come
from `diagnose_probes.run_probes(app, topic)`: thirteen symptom probes run on a
bounded worker pool (4 s each, 8 s in all; a probe that raises or overruns
reports `unknown`), each strictly read-only -- no `_doctor_*` call, no repair
path, `memory.db` opened `mode=ro` while its `-wal` exists (so committed but
uncheckpointed rows count) and `mode=ro&immutable=1` otherwise, the crew log through
`crew_log.read` -- with strings redacted and lists capped, and never a secret
value, token or whole MCP spec. The `config_unreadable` probe names each config
file the load skipped because it could not be opened, decoded as UTF-8 or parsed as
one JSON object, with a fix step for each cause (`cfg._base_unreadable`,
`cfg._overlay_unreadable`, this load's own flags: the file markers in
`degraded_sections` last the process past a repair), since that load does not
raise and every other probe then answers without that file's settings. The read-only `kirocrew-crew-log` server stays an
opt-in set no template mounts by default; an agent granted it in its own spec reads
under the routes' own scope. The owner's browser renders it, re-reads a stale one through `POST /api/cards/{id}/preview` (a new `revision`), and applies it
by sending each plan step to the real route with `X-Card-Id`/`X-Card-Revision`/
`X-Card-Op`/`X-Card-Step`. The card hook (`handlers/change_cards.change_card_middleware`,
innermost middleware, active only on `change_card_catalog.HOOKED_ROUTES`) refuses
any caller that is not the dashboard owner (internal-secret, app and agent callers
included), requires method, path and canonical body to equal the step (a
`user` fill such as a secret's value is never read or stored; a `step` fill must
equal what an earlier step's real response returned, and one marked `in: path`
replaces its placeholder segment in the path only with a plain identifier,
`change_card_catalog.PATH_FILL_VALUE`), re-reads the state before
the first write (`409 changed_since_preview`; `changed_since_apply` for undo;
`goal_has_milestones` for the undo of an added goal a milestone serves now),
runs the handler unchanged and records the step only from its own 2xx. A card
applies once; undo restores the state before the change, and is refused once the
thing the card made was edited afterwards: the post-apply snapshot carries a
revision fingerprint (a Bot's config entry and its spec's editable fields,
a created schedule's configuration (never what running it updates), an MCP
server's definition in each scope an uninstall would delete it from (`env`/`headers` values as keyed digests under a vault subkey; an unreadable scope is never read as absent), a secret's stored ciphertext entry -- never its
value). A `crewmate.create` Undo deletes the Bot it made through
`DELETE /api/agents/<name>`, and that route is name-scoped, so it checks the
immutable `member_id` the card's own create returned (step 0 evidence) against
the live crew's own: `after_shows_the_write` offers the Undo only while they are
still equal, and the delete re-reads the raw `agents[<name>]["member_id"]` the
locked config read returns and refuses before the `del` when it differs or is
absent (`undo_identity_guard.identity_mismatch`; `None` on either side is not a
match). An owner who deleted and recreated the same name between apply and Undo
leaves a different Bot wearing it, so the Undo answers `409
changed_since_apply` and keeps the replacement and its crew log. The check is
armed on the owner-authed Undo step alone and runs inside `update_config_locked`
against the cross-process advisory file lock -- never against the in-process
`KiroCrewConfig.load()` snapshot, which serializes only same-loop callers and
would wave through a same-name recreate landing from another process. That same
Undo's first inverse step deletes the schedule the create made, as a
`crewmate.create` `/api/crons/<id>` DELETE, under the same `after.schedule`
fingerprint compare the `schedule.create` Undo uses (below); a cron DELETE in an
Undo that recorded no fingerprint fails closed on an impossible sentinel rather
than deleting unconditionally. This identity re-read guards the two name-scoped
deletes above (the Bot's `member_id`, the schedule's fingerprint). A trusted app
(revoke), a denied-command addition (rule delete), a saved workflow (remove) and a
script hook (delete) are reversed the same way, by fingerprint
(`change_card_undo_plans`): the post-apply read records `after.fingerprint` of what
the card made (`dashboard/guarded_undo_readers.py`: the grant with its repository or
local binding; the rule's id, pattern, note and on/off; the workflow's id, revision
and content hash; the hook's fields the Hooks tab edits, never its run record), the
Undo step arms it (`undo_identity_guard.REQ_CARD_UNDO_FINGERPRINT`), and the route
recomputes it under the lock it deletes under (the app's lifecycle lock, the
denied-commands file lock, the workflow library lock, the hook store's mutex),
answering `409 changed_since_apply` and deleting nothing when it differs; an Undo
with no recorded fingerprint fails closed. A `schedule.update` Undo writes the old
fields back with a cron `PATCH` pinned to the `after.revision` its apply read, which
the cron store compares under its file lock (`expect_revision`), so an edit another
tab saved since is kept. The remaining deletes offer no Undo: an MCP add or install
(uninstall) and a connection connect (disconnect) reach their entries by name
through writes that check no revision under the lock they write under, so an Undo
could not tell the entry the card wrote from one put back under the same name since.
`change_card_catalog.offers_no_undo` names them; their preview and result carry
`undo_unavailable_reason: no_identity_check`, Apply is unaffected, and the change
is reversed from its settings page. A
`crewmate.update` Undo writes the old fields back with a `PUT /api/agents/<name>`
armed with the `member_id` its apply snapshot recorded; the update route compares
it with the live crew's under the config lock it saves under and answers
`409 changed_since_apply` when a different Bot now wears the name.
A template card that changes skills snapshots
the editor's skill mapping (projected from `resources`) and a fingerprint of
`resources`, so Undo restores the prior mapping and a later skill edit makes it
stale. An apply interrupted between two writes (a reload, a dropped connection)
or left waiting on an approval poll stays `applying` and publishes `resume`
(`{step, responses}`: the step the gateway expects next -- the poll step itself
while waiting -- and the identity fields earlier steps returned); the card then
offers Continue, which sends the remaining steps only. A multi-step apply
still `applying` one `CARD_TTL_SECONDS` after the card expired settles to
`partial` (code `stopped`) without Undo, since no post-write snapshot was
recorded for Undo to check against, so it stops counting as a live card. If
only read steps (a preview) had finished, nothing was written and it ends
`failed` instead. An
Undo that stopped between its steps publishes `undo_resume` the same way, and pressing Undo
again continues it; every Undo step after the first re-checks what it still removes
(the Bot's revision; a capability Undo's second step is held by its own
preview token and revision) before it runs. While the gateway runs one of the
card's steps, the public card also carries `step_running: true` (a flag, never
the admission record), and a step's admission sends one `card_update` frame
before its route runs: a write step's once it is saved, a one-off read step's
(the MCP launch check) unsaved, since it changes nothing. A step withdrawn
because it raised before it could change anything, and a read step whose result
could not be saved, send the card again without the flag. So every view of the
card (a reload, a chat opened again, another tab) shows that step running and offers
neither Continue nor Undo until the step reports back; the conversation row and
the slot list still change only with the step's result. A sign-in poll (a
`repeat` GET) sends no start frame and saves nothing before its request runs: a
card waiting on one keeps its Continue steady in every view, and a Continue that
meets another view's poll request (`card_busy`) waits for the next poll, or stops
with the card's record once that poll has ended the wait. A tab reads its
cards again every 60 s while one is live or still says a step runs, so a read
answered mid-step that lands after the step's end frame does not stick. A write
step that never reports back goes to review after `INFLIGHT_STALE_SECONDS` (10
minutes), the verdict a restart gives it, and a stale poll is admitted again, so
the flag never outlives its step. The card's body carries no
free-text editor: a different value is a new card. Cards persist in
`<data home>/change_cards.json` (24h proposal expiry, finished cards pruned after
7 days). That file is a `VISIBLE` crew-home leaf the agent can write, so nothing
read back from it is trusted as written: each record carries an HMAC-SHA256 under
the vault subkey `change-card-store` (the vault is `HIDDEN` in every sandbox
mode), and a record without a valid one -- forged, edited, or written while the
vault key was unavailable -- is dropped with a warning on load; then every field
the browser displays or executes (title, risk, changes, scope, the apply plan, an
applied card's undo plan) is rebuilt from `kind` + `params` through
`validate_params` / `build_preview` / `build_undo` with the record's own preview
inputs, a record whose stored copy differs is dropped too, and execution reads
only the rebuilt plan (`change_cards.rebuild_record`). The MAC is what makes the
non-derivable inputs -- the preview snapshot an undo restores, the identities
earlier steps returned -- trustworthy; a rollback to an older signed copy of the
file is the residual it does not stop. `CardStore.warm()` loads the store once
and, until it succeeds, refuses read or key failures: an unreadable file,
invalid UTF-8, or an unavailable verification key raises `503 store_unavailable` rather than
leaving the store silently unloaded, so the caller never retries disk I/O on the
event loop. Malformed JSON retains the existing empty-store behavior. The
owner-authed card routes `warm()` INSIDE their `try`, so that 503 is returned to
the caller rather than escaping as a 500. Execution is persist-before-you-publish:
a write step's admission is written (`CardStore.flush(strict=True)`) before its
route runs, and one that cannot be saved runs nothing (`503 checkpoint_failed`);
a step whose route answered 2xx but whose result cannot be saved is never
published as applied -- the card settles `partial` with `error.code:
checkpoint_failed` and no undo, and the step answers `503`. A record loaded with
a write step still in flight never reported back, so it may or may not have taken
effect: it loads `partial` with `error.code: interrupted` and no undo, and Apply
answers with that record rather than running the route again (a poll -- a
`repeat` GET -- is simply admitted again). A write step whose route raises or is
cancelled (a gateway shutting down mid-request) after it started gets the same
verdict at once, never a retryable reset: the card settles `partial` with
`error.code: interrupted`, saved and broadcast under `asyncio.shield`, and the
exception is re-raised. A route that raises an HTTP error (`web.HTTPException`,
4xx/5xx) is recorded like one that returns it. Only a step that demonstrably never
reached its route (a check or read before it raised) or a poll is withdrawn and
may be sent again. Every other transition -- propose, preview, cancel, dismiss,
a refused step's verdict, a poll's verdict (an approval completing the card) -- is
saved strictly before it is broadcast; when the save fails the record is put back
to its state before the transition (a proposal is discarded), nothing is
broadcast, and the request answers `503 checkpoint_failed`. Expiry and the
retirement of a closed conversation's proposals are derived again on load; they
too are broadcast only once saved. Retiring a proposal cancels something nobody
can confirm, so it fires only on POSITIVE closure evidence: no card retires
until the open-tab restore has run (`open_slots_restored`), because before that
the live slot set is not authoritative; after it, a proposal's slot retires only
on a close tombstone (`channel_slots.slot_closed_since`, recorded on the event
loop when the slot was popped) or a persisted `closed` flag read off-loop through
`get_metadata_status` for exactly the pending cards' slots (`_slot_is_open`,
`_closed_on_disk`). A slot merely ABSENT -- never recorded closed, a budget-skipped
reopen, an unreadable metadata record -- reads OPEN and keeps its proposal; there
is no fallback to `get_slot` or `slot_exists`, whose absence a restore-window read
would misread as closure. Cards reach owners as `card_update` frames, and their outcomes reach the
proposing slot's next turn as a `[CHANGE CARD RESULTS]` block. A person's Apply, failed
Apply or Undo starts that turn itself once the chat is idle (`dashboard/card_continuation.py`;
a Bot's own thread gets its `[User action]` note instead, and a Decline starts none); a turn that starts
while one of the slot's cards is still open gets that block with a line telling it to
read `get_change_status` before it states the card's status or its model, since a
press during the turn reaches neither. Each card (and each
`guide_start` offer) is also a `card` row of the proposing slot's transcript, at the
point it was proposed, patched in place as its status moves, with matching
`card/*` / `guide/*` entries in that session's crew log; the row is display-only and
names only (`history.md`, "Card rows"). Every owner
mutation through the hooked routes, card or manual, appends one names-only line
to Global memory history.

Every kind shares one card layout (`website/src/cards/ChangeCard.tsx`). The
header row holds the kind on the left and the card's clock on the right, in the
same muted 12px text: when it is due for a one-shot reminder, else when it
expires, worded as what runs out: "Answer within 22h" (`answerWindow`, one
truncated narrow unit). The kind beside it is not what expires, so the line names
the answer, and it carries no second sentence. A narrow card wraps the clock under the kind; it never sits alone under
the title. The change rows, the scope, the kind's own body and the proposer's
reason are rows of ONE label | value grid (`kindBodies.CardRow`), so the reason
uses the same label column and divider as Goal or Affects. Its label names the
card's proposer, read from the card rather than the page showing it: a card whose
`slot_key` is a Bot's own chat (the roster row bound to that slot) reads
"<display name>'s reason" (`cardAuthor.cardProposer`, `{{name}}'s reason` in each
catalog); a card from the main assistant, or one whose roster row is not loaded
yet, keeps the page's author, "Kiro Crew" outside a Bot chat. The Affects row is
left out when it would only repeat the title: the gateway marks its one member as
the card's own subject (`scope.only_this_member`) and the title names that member
(`cardRegistry.scopeRepeatsTitle`). An unmarked scope (a template's users, whose
name can equal the template's) or one reaching more members keeps its row. A
failed read of the Bot list shows an inline notice under the card, which
stays usable with the page's author. A row whose previous
value is absent or would only print "(empty)" is an add and shows the new value
alone (`CardChanges.isAddChange`); a real edit shows old → new, and a field that
names its empty value (an inherited effort) keeps its old side. The decline
button is a bare verb ("Decline", catalog key `components.changeCards.cancel`)
unless the kind names its own (`decline` in `cardRegistry`), so it has the same
short shape as the kind's accept label. The decline and dismiss buttons are the
shared secondary `Btn` with only the 44px height (`min-h-11`) added (bordered,
its label in the body text colour), so they read as live beside the filled
accept button.

`kiro_crew/change_card_catalog.py` keeps the evidence, undo and result code
(`extract_evidence`, `build_undo`, `result_summary`) and the manual-change memory
lines (`describe_manual_change`, `HOOKED_ROUTES`, `MEMORY_ROUTES`), and is a mirror
facade (`kiro_crew._facade_mirror`) over three sibling owners, so every other name
still reads and patches as `change_card_catalog.<name>`. New work goes to the owner
of its responsibility: `change_card_catalog_kinds.py` (the kind ids, the `KINDS`
table, the risk and limit constants and the per-field cleaners),
`change_card_catalog_params.py` (the checks a proposal's parameters pass:
`validate_params`, `check_editable` and the workflow-source and import checks) and
`change_card_catalog_plans.py` (the plan steps and fills, the stores and dashboard
setting tables, the display helpers and `build_preview`).

`kirocrew-panel` is opt-in and reaches a crew member's DM session the way
`kirocrew-dashboard` does: as a session-level `mcpServers` entry carrying that
session's identity (`members.member_panel_session_server`), plus
`@kirocrew-panel` in `tools` and `_MEMBER_PANEL_GRANTS` in `allowedTools` on the
KAS projection. Neither the Capabilities editor nor any emitted spec can grant
it -- that list is built from configured connections, and an opt-in managed
server is not one -- so this mount is the only path to it. The operator ceiling
is `agent.crew_panel`; see the session-control module spec for the grant
reasoning and the fail-closed behaviour.

`kirocrew-dashboard` is one transport carrying **two** authorization models, which is
what makes its assignment decision larger than its name suggests. The
`chat_folder_*` verbs are bounded by RESOURCE ownership — a folder created by an app
carries it in `owner_app`, and an app may reshape only its own. The `session_*` verbs
are bounded by CALLER class instead, and one of them (`session_send`) writes a turn
into another session's conversation; [session-control.md](../system-specs/modules/session-control.md)
is their spec and carries that reasoning.

The consequence to know before granting: an agent handed the whole server for folder
organization has the session verbs too. Whether they prompt depends on how the grant
is spelled — `_mcp_pattern` maps a bare `@kirocrew-dashboard` entry to a one-level
glob, so it auto-approves every tool the server advertises, while naming tools individually leaves the rest
to `hooks.on_tool_call`. `_CONDUCTOR_DASHBOARD_GRANTS` and
`_MEMBER_DASHBOARD_GRANTS` (`agent_parts/spec_grants.py`) are the shipped examples of the individual
form, and they differ from each other on exactly this axis: the member's list
includes `session_send`, `session_broadcast`, `session_stop`, `session_retry` and
`session_close` because `authorize_target` refuses a
member caller on any session it did not create, and the conductor's withholds them
because it has no such fence.

CLI commands and their MCP twins:

| CLI command | MCP tool | Server |
|-------------|----------|--------|
| `kirocrew cron add` | `cron_add` | `kirocrew-cron` |
| `kirocrew cron list` | `cron_list` | `kirocrew-cron` |
| `kirocrew cron update` | `cron_update` | `kirocrew-cron` |
| `kirocrew cron remove` | `cron_remove` | `kirocrew-cron` |
| `kirocrew cron pause` | `cron_pause` | `kirocrew-cron` |
| `kirocrew cron resume` | `cron_resume` | `kirocrew-cron` |
| `kirocrew cron trigger` | `cron_trigger` | `kirocrew-cron` |
| `kirocrew spawn run` | `spawn_run` | `kirocrew-core` |
| `kirocrew spawn list` | `spawn_list` | `kirocrew-core` |
| `kirocrew learn add` | `learn_add` | `kirocrew-core` |
| `kirocrew learn list` | `learn_list` | `kirocrew-core` |
| `kirocrew learn remove` | `learn_remove` | `kirocrew-core` |
| `kirocrew run TASK.md` | `task_run` | `kirocrew-core` |
| `kirocrew computer apps` | `computer_list_apps` | `kirocrew-computer` |
| `kirocrew knowledge dedup` | `knowledge_dedup` | `kirocrew-core` |
| `kirocrew knowledge stats` | `knowledge_list_sources` | `kirocrew-core` |

`cron_remove_all` and `cron_secret_request` have no CLI twin: `kirocrew cron
remove` takes one job id, and no `kirocrew cron` subcommand files a secret request.
`kirocrew cron history` has no MCP twin: it is the operator's terminal read of the
run store, which is bind-masked from every sandboxed agent shell, and the model
already reads its jobs' run counts through `cron_list` with `json: true`.
`kirocrew cron adopt` (give a job an owning chat session) and `kirocrew cron
preview` (run a script cron locally with notifications printed) are operator
commands with no MCP twin either.

The last row is the one place a twin does not share its command's name, and it is
a placement decision rather than an oversight. A tool in `kirocrew-core` costs
context in every request of every session for as long as the session lives, so a
fifth knowledge tool would be advertised forever to answer a question
`knowledge_list_sources` was already 90% of: it opens the same store, over the
same active-items rule, to serve the same "what is in this library" purpose. The
aggregate is a strict superset of what its own query already computed, so it
lands as a leading totals line on that tool instead, and the CLI verb and the
tool render ONE `aggregate_stats()` call.

The rule the MCP-first section states is that the model must get a structured
tool rather than a bash-shaped CLI command — the model has one. Two conditions
have to hold for that reading to be honest, and both are checked in
`test_knowledge_stats.py`: the tool must actually surface the numbers (its
descriptor advertises them, so deferral still selects it), and the capability
must not be one an agent should be granted SEPARATELY, which would make it a
`kirocrew-dashboard`-shaped opt-in server instead. It is not: anyone who may list
sources already reads this data from that store, so the counts add no reach.

`kirocrew-core` tools with no CLI twin, grouped by concern (authoritative list:
`kiro_crew.mcp_tools.build_tool_list()`, which is what `mcp_core._list_tools`
answers `tools/list` from):

- **Subagents:** `spawn_status`, `spawn_continue`, `spawn_steer`,
  `spawn_release`, `spawn_sub_agents`, `wait`
- **Lessons:** `learn_update`, `pinned_memory` (the calling session's pinned
  memory, sent whole after every compaction: `list`, `add`, `remove`; a
  stateless shim over the strict internal `POST /api/pinned-memory`, which
  answers only for the attested caller resolved by `require_strict_session_key`;
  see [memory-skills-hooks](../system-specs/modules/memory-skills-hooks.md),
  "Pinned memory")
- **Questions:** `ask_question`
- **The session's own MCP servers:** `mcp_server_wait` (one parked call that
  returns when a named server of the calling session has connected, or says why
  it will not; see "A server that is still starting" below)
- **Messaging and notification:** `send_message`, `send_notification`,
  `dismiss_notification`,
  `delete_message`, `update_message`, `file_send`, `read_slack_profile`,
  `read_slack_history`. `read_slack_history` reads a tracked channel or one
  thread on the bot token (`POST /api/slack-history` refuses any other channel,
  any channel the inbound gate's channels policy refuses, and any channel whose
  workspace its origin check does not admit), is refused to a
  channel agent at dispatch, and returns message text only for the owner, the
  one sender the inbound Slack gate admits.
  `send_message` is the agent's only proactive egress to a NEW destination —
  `update_message` rewrites a Slack message the bot itself already posted, on the
  same gate ladder (strict identity, channel-agent containment,
  `capabilities.messaging` and the `channels` scope for `"slack"`), because an
  edit publishes new text to an audience rather than retracting what it has.
  `send_message` names its destination rather than inferring one:
  `session="slack"` / `channel` / `user` / `thread_ts` are the
  Slack fields, and `channel_type` is the non-Slack one — the transport of the
  conversation the calling session already belongs to. Exactly one of the two
  families may appear per call. The routing ladder and the fail-closed contract
  behind `channel_type` are in
  [messaging](../system-specs/modules/messaging.md) § Proactive sends. Two
  things to know before adding a destination to it:
  - **The governance gate must name the transport the message actually leaves
    over.** The `channels` scope is a per-transport allowlist, so vetting
    `"slack"` for a Telegram send evaluates a Telegram denial against Slack's
    rule — and refuses a permitted Telegram send whenever Slack is denied.
  - **`channel_type` is the one `send_message` argument that requires strict
    identity (via `require_strict_session_key`).** It posts into one specific conversation,
    which is the "targets a specific session" case below; the lenient walk
    climbs process ancestors, so a sub-agent would resolve to its parent and
    deliver into the parent's chat window. An unresolvable identity refuses the
    call rather than guessing.
- **Capability requests:** `request_server` (any template session asks the user
  for an MCP server it lacks; see *Asking for an MCP server mid-chat*)
- **Session-bound directives** (`session_directive.DIRECTIVE_TOOLS`):
  `nothing_to_do`, `suggest_followup`, `monitor_start`, `monitor_watch`,
  `monitor_update`, `monitor_stop`, `autonudge_stop`, `set_project`,
  `reset_conversation`, `chat_tag`, `chat_rename`, `section_marker`. `ask_question` is not one: it
  blocks and returns the answers as its own result (see the stateful-tool model below).
- **Memory recall (V1 and V2):** `memory_recall` resolves authenticated session identity
  once through `require_strict_session_key` and passes that same identity to the gateway.
  Missing identity returns the shared gate's refusal and installation diagnosis.
  It accepts a task query and the optional `kind` (`fact`, `episode`, `lesson`),
  `since`, `until` and `as_of` filters (`memory_recall_filters.py`; a malformed
  filter is dropped with a one-line warning rather than refusing the recall),
  and an optional `mode`: `auto` (the default, everything below) or one of `words`,
  `meaning`, `exact`, `latest` and `browse`, which the same route answers through
  `memory_recall_tools.py` behind the same gates and return as one bounded text
  (filters are refused beside them),
  never a store selector. Every reply that reached the gateway says how many seconds
  the tool waited for it: the last line of a mode's text, and the `took_seconds`
  field of the default document, where the reply budget counts it. `words` and `latest`
  read the query's whitespace words with each CJK run split into its two-character
  pairs, as recall's word side splits it (`memory_v2.split_cjk`), so a Chinese question
  written without spaces still finds rows. `words` lists the
  rows holding the most of the query's words when no row holds them all, and names
  the words no row holds; a word that redacting the query changed is not quoted, and
  the reply says one was left out. `latest` does the same when no row holds every word:
  most words first, newest first among rows holding as many. Rows that mention an identifier the query names (other than
  a bare four-digit number) come first in either list, newest first. A cut list says
  whether the rows left out are older or newer where its order makes that true.
  `exact` also finds an experience by its own id when the query names the whole id. The gateway resolves the caller's bound V1 or private V2 memory
  and returns bounded context with evidence; unavailable identity or memory
  refuses the call. The MCP response keeps each selected body once in a trusted
  reference context, with body-free evidence carrying stable references, scores,
  provenance and truncation flags. UI previews are not model output. A call-local
  projection and final serializer enforce the 3,000-character context limit and
  16 KiB memory-result budget after redaction, including nested JSON escaping and
  TextContent overhead with a 1 KiB reserve for normal RPC framing/IDs. This
  projection retains no caller or session state in the MCP process. Arbitrarily large caller-supplied IDs are outside that bound.
  Prompt construction does not perform embedding search;
  the tool is called when earlier facts or experiences are needed. Owner-selected copying is a dashboard action, not an MCP
  capability. The full contract is in
  [memory](../system-specs/modules/memory-skills-hooks.md#member-memory-experience-and-lifecycle).
  `mode: "open"` with an `id` (a `[memory:<id>]` from an earlier answer, bare or as
  printed; given as `query` when `id` is absent) asks the same route (`/api/memory/recall?mode=open&id=`) for that one
  memory and, for a Bot's own (V2) memory only, its stored quote together with the
  transcript turns it was recorded from; the MCP side renders them inside a reference-data
  frame, cuts that text to 16,000 characters
  (`memory_recall_open_render.py`) and ends the reply with the time line. The source checks are in
  [memory: Opening a memory's source turns](../system-specs/modules/memory-skills-hooks.md#opening-a-memorys-source-turns).
- **Monitor read:** `monitor_inspect` (strict authenticated session
  identity only; no ancestor fallback; reports a structured monitor or a legacy
  timer loop's presence reading, whichever the session holds)
- **Crew routing:** `route_crew`, `select_crew`
- **Session work ledger:** `session_ledger_read`, `session_ledger_record`
- **MCP resource subscriptions:** `resource_subscribe`, `resource_subscriptions`,
  `resource_unsubscribe` (strict session identity only, and the gateway also
  requires the transport to attest the declared key
  (`member_memory_auth.session_key_is_attested`), refusing an unattested one as
  `identity`; a session subscribes, lists and removes its own, and another
  session's id answers `not_found`.
  Behind `mcp_gateway.resource_subscriptions.enabled`, refusing as `disabled`
  when it is off. The switch starts and stops the holder service while Kiro Crew
  runs: on the broker, or, with no broker up and `remote_enabled` on, for remote
  (url) subscriptions alone until a ready broker's service replaces it
  (`mcp_broker._start_remote_only_subscriptions`). A new `wake_window_secs` or
  `wakes_per_day` reaches the running service in place, and a new `event_service` or
  `remote_enabled` restarts the service alone, on the same broker or with none, its
  store kept (`dashboard/mcp_subscription_switches.py`, the `mcp_subscriptions`
  part). Contract:
  [rfc-mcp-resource-subscriptions](../request-for-change/rfc-mcp-resource-subscriptions.md) §4.9.3)
- **Resource wakes through the Event service:** with
  `mcp_gateway.resource_subscriptions.event_service` on (default off) and
  `channel_servers.wakes` set, `resource_subscribe` stays as it is and each of its
  wakes is one event the Event service (`kiro_crew.events`) sends to the chat's
  durable inbox, so an owed or waiting wake survives a restart; the fold window
  (`mcp_gateway.resource_subscriptions.wake_window_secs`, 60 s by default,
  0 = none) and the daily limit
  (`mcp_gateway.resource_subscriptions.wakes_per_day`, 48 by default, 0 = none)
  stay (`events/resource_source.py`). An update the store fails to
  take (reading, making or writing its row, or the row limit) stays at the head of
  its URI's queue (256 at most, then one "may have changed" mark, queued the same
  way) and is retried with backoff from 1 s to 60 s while its subscription is held;
  a stop keeps what is still queued owed. A holder pause posts its one notice also
  for a URI with no row. A subscription belongs to the session's own chat, the tab
  its key names: a call from another running tab of the session, or while two of
  its tabs run, is refused `no_dashboard_slot` with the chat to use, and every wake
  and notice goes to that chat. The inbox address of its conversation
  (`SubscriptionMeta.to`) and the setter's signed right (`SubscriptionMeta.grant`)
  are written by the subscribe commit that writes the subscription, removed with it,
  and read by a wake from the record `charge_wake` returns; a re-subscribe always
  replaces both, and a turn stopped before the commit stores no right. A record from
  before is bound once to the own chat's inbox and keeps waking, with no right; a
  tab that now holds another conversation is not woken for the old one. Each owed
  window is charged once: the record that holds the day's count also holds the one
  key of the window it last charged, with its day (`SubscriptionMeta.charged_window`,
  `<day>:<created>:<seq>` of the row's next send), so a retry that day after a store
  error, a missing address or a restart before the send is written is not charged
  again, a retry on a later day is charged to that day, and the next window is
  charged. A holder pause marks the row held with the holder's current reason, also at
  each start before an older send is replayed: an older send answered or refused
  meanwhile keeps it, until the next send is written. A daily-limit pause ends at the next charged send the new day allows
- **MCP events through the Event service** (`rfc-mcp-events` phases 1 to 3, stdio
  servers the gateway fronts, poll or push delivery): `list(kind=sources)` pages through the
  session's servers that offer events (50 servers, 50 names each, `after` to page;
  with `server`, `after` goes on from that server's `events_next`; each call reads
  `events/list` from its start, up to the 32 pages a lookup by name reads, and past
  them the entry says `more_events_unlisted`; a server that offers no events is not
  listed), and `list(kind=event, server, event)` gives one event's description (2,000
  characters) and `inputSchema` (16 KiB), all marked as outside data.
  `subscribe(server, event, arguments, text)` (MCP events only; resources keep
  `resource_subscribe`) leaves the arguments to the server: its refusal of the first
  poll is the call's answer (no `jsonschema` in the gateway); `list(kind=subscriptions)` shows each row's health, and `cancel(evs_...)`
  ends one. The connection is a gateway holder per (session, server)
  (`mcp_gateway/event_holder.py`), registered as the session's caller with the
  Register `describe-session` gave, as the resource holder is
  (`resource_holder.register_holder`), and kept in an owner-only
  `events/mcp-event-holders.json` so it registers again after a restart, only while a live row of that (session, server) may need it. Each start takes the launch
  the agent overlay gives the server now (`mcp_gateway/holder_launch.py`), so the subscription
  goes on after the server's env is edited. An entry with another command, args or folder is
  another server and is not followed; the broker still refuses a launch nobody approved. The row, the
  server's cursor and the last 256 `eventId`s are the Event service's
  (`events/mcp_source.py`, `events.db`). A page is taken in ONE transaction: each new
  event goes into the row's outbox (table `outbox`, unique on row and event id), the
  server's gap warning on the first of them, and the cursor is saved; only then does
  the holder move on. One sender per row sends the outbox in order and removes an
  entry only on the inbox's answer; it alone applies the daily limit (also after the
  row ended), pauses the row at it and lifts the pause the next UTC day. While a row's
  outbox holds a page, the row reads no other. An end notice is the outbox's last
  entry. A cancel deletes the row and its outbox, so nothing more from it wakes the
  chat. So a restart of the harness, the server or the gateway wakes the chat once
  per event. 20 live rows per session beside 20 resource rows (an ended row counts
  toward neither), 48 wakes per subscription key (session, server, event, arguments)
  per UTC day, counted in table `wakes` only for an event the inbox stored and kept
  after a cancel until the day ends; a repeated subscribe on a paused row says until
  when. A wake is signed as
  never following the chat's mode, so it is an untrusted turn held under YOLO and
  Trust; the `mcp` ceiling for the server, with the chat's own agent and app, is asked
  before discovery and before each request a holder sends for a row (reused for 30 s):
  a deny stops the row with one notice, and no answer (a chat not loaded) sends nothing.
  A deleted or replaced chat ends its rows. A server that refuses the first poll (an
  invalid subscription, SEP-3415, such as kirocrew-watch's `already_ended`) is the
  subscribe's answer, `refused_by_server`, with no row left, unless the error says it is
  temporary (`data.retryAfterMs`, or a `data.kind` of `rate_limited` or `transient`):
  then the row is tried again and the subscribe says so with the server's words; an absent or null cursor keeps no position, so the next poll sends null.
  An event past what `events/list` was read to is never said to be absent. The
  server's words pass the URL and credential redactors before a wake is signed, an
  `eventId` past 200 characters is kept as `sha256:<hex>` of the whole id, a first or
  changed policy answer goes to the SEL trail, and a holder registers, starts or
  reconnects (which launches the server) only for a row ready to poll whose maker the
  policy allows then, or for a call holding it whose own policy check says yes then; a
  row paused for the day starts nothing until its resume asks the policy again. A
  lookup by name asks the caller's policy again before each `events/list` page, and
  each call's hold carries and removes its own policy check. A
  `list(kind=sources)` page is built from one set only: servers whose policy check and
  attachment check both said yes in that call (`sources_page` is the only writer of
  names). A no, an error or a timeout of either check never names a server, in an
  entry, an error, a count or `next`, and nothing on the page depends on it, so asking for a hidden server
  answers as asking for one that does not exist. Every server's checks run at once, so
  one slow to answer holds up no other, and a named server is checked on the same path
  whether this gateway fronts it or not. A server's trouble reaches the chat through
  the URL and credential redactors. The caller's binding is asked again right
  before `events/list`; a server hidden then is left out and the next one takes its
  place, since only written entries count toward the 50. The page ends inside the tool's deadline: a shown
  server asked and not answered is `unreachable`, one not asked waits for the next page. The `events` directory is HIDDEN in every
  sandbox mode (security.md). One holder per server, so a broken server marks only its own rows
  (`retrying`, `gone`, `denied`). Listed while `mcp_gateway.event_subscriptions.enabled`
  is on and `channel_servers.wakes` names a store; the switch starts and stops the
  holders with the broker while Kiro Crew runs (`dashboard/mcp_subscription_switches.py`). An event type whose `delivery`
  names `push` is read by `events/stream` on the holder's one connection, one stream
  per row side by side (`mcp_gateway/event_stream.py`; frames and the cursor rule are
  `channel_host/stream_frames.py`, shared with the channel host): each event is stored
  alone (one send, one wake) before its cursor is used, a heartbeat's or `active`'s
  cursor only while nothing before it was refused; an event goes through the same
  one-transaction take into the row's outbox as a polled page, and only once that
  outbox owes nothing (`wait_room`, woken by the row's sender) and the policy, read
  and recorded for that event, says yes (`may_stream`; a stream's policy reads are
  never cached). While a wake is owed the stream stays open with its queue, and a store
  fault is retried in place with the event held; with no event the policy is asked at
  least every 300 s, one deadline across every wait (a no ends the stream). A stream
  with no cursor starts from now, so every open after the subscription's first stores
  the gap with its first `active` frame, in the same take, before any event; a failed
  write closes it and it opens again with backoff. `terminated` ends the row with its
  notice, three silent heartbeats or the stream's end open a new one from the stored
  cursor, and a row's queue holds at most 64 frames (past it the stream ends and the
  next opens from the stored cursor). The gateway daemon routes `notifications/events/*`
  frames by `subscriptionId` to the stream's own caller and treats the request as a
  stream, as `subscriptions/listen` (`_STREAM_METHODS`). A webhook-only type is refused
  `unsupported_delivery`. Not yet: remote servers,
  Bot rows from `auto_event_subscriptions`, and the per-subscription
  approval card (RFC §4.1)
- **AWS access:** `aws_access` (optional `profile`, a profile name the owner gave,
  the default setup when left out; optional `task`, one line the person reads.
  Strict session identity only, and the gateway
  requires the transport to attest the declared key. The first call for an
  account and role waits for a person: no approval mode answers it. After that
  yes a call for the same account and role, from any chat, is an ordinary call
  until the gateway stops. The gateway confirms nothing unless
  its own permission gate recorded an approval for that very call, so
  a pre-approved call is refused. A refusal also says what each sandbox tier
  shows of the owner's AWS files, which a chat's `[AWS ACCESS]` note leaves to
  it, unless it asks for another call. Local sessions only. Contract:
  [rfc-aws-owner-granted-access](../request-for-change/rfc-aws-owner-granted-access.md) §8)
- **Sessions and history:** `list_sessions`, `get_chat_session`,
  `search_chat_history`
- **App Store:** `app_store_search` searches the store's listing for keywords
  through `GET /api/app-store/search` (strict internal,
  `apps/routes_registry.handle_app_store_search`), which lists what
  `GET /api/apps/registry` lists (the published catalog, or the seed offline; not a
  Kiro Space store's block), minus what the Discover shelf hides, and answers each
  match's name, display copy, use cases where the row has them, and install state,
  each text cut short. A row matching more of the words ranks first. Read-only: it
  installs nothing and, unlike the store's own listing, announces no app update.
- **Artifacts:** `artifact_list`, `artifact_get`, `artifact_save`,
  `artifact_update`, `artifact_delete`, `artifact_move`, `artifact_versions`,
  `artifact_revert`, `artifact_folder_list`, `artifact_folder_create`,
  `artifact_folder_rename`, `artifact_folder_move`, `artifact_folder_delete`,
  `artifact_get_comments`, `artifact_post_comment`, `artifact_reply_comment`,
  `artifact_delete_comment`, `artifact_mark_review`, `deploy_artifact`
- **Knowledge and skills:** `local_knowledge_search`, `knowledge_add_document`,
  `skill_discover`, `skill_search`, `skill_fetch`. (`knowledge_dedup` and
  `knowledge_list_sources` have CLI twins — see the table above.)
- **Workflows and hooks:** `workflow_author`, `workflow_run`,
  `workflow_library_list`, `workflow_status`, `workflow_result`, `workflow_list`,
  `workflow_cancel`, `workflow_rerun_subtree`, `register_hook`
- **Webhook connections:** `webhook_connection` (`action` create, list, rotate or
  remove; `mcp_tools/control_parts/webhook.py`). Create returns a url, a token and a
  ready `curl` line; text a program on the same computer POSTs there arrives as a
  message in the calling session's own chat, where `register_hook`'s callback starts a
  separate session. No argument names a chat. Strict session identity only, and the
  gateway requires the transport to attest the declared key; create and rotate are
  also refused as `not_the_owners_turn` on a turn that does not follow the chat's own
  approval mode, and a rotate of an expired connection as `expired`. The token is in the
  create or rotate answer and nowhere else. A send that fails after it left the tool says
  the change may have happened, because the answer that held the token is lost. Refused to a channel agent
  (`channel_dispatch_verbs.py`) and not mounted on an app's turn
  (`mate_worker_app_turns.py`), as `register_hook` is. The `list` tool also shows the
  connections that send to the chat, with no token, and names this remove on the rows
  the session made ([channel-host](../system-specs/modules/channel-host.md))
- **App-declared tools:** whatever a first-party app declares in its manifest
  `agentTools` block, and the tools of a third-party app's block that the owner
  approved, such as Design Tweak's `design_tweak_update_thread`, Issue
  Radar's `issue_radar_record_investigation`, `issue_radar_crew_read` and
  `issue_radar_crew_record`, Dev Fleet's `pod_up`, `pod_restart`, `pod_down`,
  `pod_status` and `pod_ls` (declared under the namespace `pod`, so they keep the
  names they had as core tools), and Ops Mission Control's `ops_mission_control_api`.
  The app
  serves each call from its own process; this server lists the tool and forwards the
  call (below).
- **Browser:** `browser`
- **Slack code channels:** `code_channel_set_view`,
  `code_channel_publish_plan_canvas`, `code_channel_read_plan_canvas`,
  `code_channel_set_context_bar`,
  `code_channel_rename`, `code_channel_set_status`, `code_channel_wrap_up`
  (`mcp_tools/catalog/code_channels.py` declares them, `mcp_tools/code_channels.py`
  serves them). They are listed only while `slack.code_channels` is on, and each
  acts on the calling session's own bound code channel: no argument names a
  channel. The gateway side, its checks and the SEL rows are in
  [slack-gateway § Code-channel agent surface](../system-specs/modules/slack-gateway.md#code-channel-agent-surface)
- **Diagnostics:** `resource_status`, `kiro_cli_logs` — a redacted tail of kiro-cli's own mcp/lsp protocol logs, so
  the agent can self-diagnose a rejected turn. Reads log files only: never the
  fenced identity/token stores, and never the conversation-bearing sources
  (`kiro-chat.log`, session transcripts), neither of which is scoped to the
  calling session (even the per-process chat log in each kiro-cli's scratch
  directory holds every session that process serves), so
  either would disclose another session's conversation. That scope
  holds only while mcp.log / lsp.log record protocol traffic rather than full
  frame bodies, since they have the shared chat log's single-fixed-path,
  all-sessions-interleaved shape and an MCP `tools/call` frame carries
  conversation-derived arguments. Measured on kiro-cli 2.21.1: mcp.log is empty
  across a session of continuous MCP tool calls, every lsp.log record is a
  single-line `<timestamp> ERROR <module>: <message>` with no JSON-RPC envelope
  and a longest line of 313 bytes, and sentinel strings passed as tool-call
  arguments appear in neither file. Because that measures one version of a
  component this repo does not pin, a source whose text carries serialized frames
  is REFUSED whole and visibly, so a kiro-cli that starts logging payloads
  surfaces as a refusal instead of a silent widening

  Member scope does not prohibit these ordinary diagnostic reads. Credential
  redaction, source allowlisting and refusal of conversation-bearing logs remain
  independent data-retention and credential protections.
  Protocol-log and chat-history tools resolve ordinary strict session identity
  once before reading, independently of memory version or database availability;
  workspace filtering, audit attribution and summary requests reuse that key.

- **App-declared tools (credentialed, app-served):** the `app_tools` domain
  (`mcp_tools/app_tools.py`, the last in `DOMAIN_MODULES`) lists each tool a
  first-party app declares in its manifest `agentTools` block, and each tool of a
  third-party app's block that the owner approved (the `agentTools` grant family;
  this server's whole-server auto-approval then covers it, so the approval is the
  owner's one decision; app-kit-platform.md section 30.1). The server cannot read
  those approvals inside the session sandbox, so it asks the strict internal route
  `GET /api/app-tools/list` for them. It validates a call
  against the declared schema, and posts `{tool, arguments}` to the strict
  internal route `POST /api/app-tools/call`. The gateway checks the call again
  against the declaration and hands it to the declaring app's own route, through
  the signed app proxy or the app route registry, so no app code runs in this
  server and no app route is admitted to internal-secret callers. A third-party
  text response carrying `credential` is rejected without echoing its body; only
  first-party text tools may use credential passthrough. A name another
  domain declares is never an app's. Design Tweak's `design_tweak_update_thread`
  is served this way: `status` is restricted to `done` and every string is
  bounded by its declaration. So are Issue Radar's three tools; its two crew tools
  are declared `strictSession`, so this server posts them only from a session it
  identifies directly and sends that session's key, and the app resolves the crew
  from it. So is Ops Mission Control's `ops_mission_control_api`, whose route holds
  the (method, path) allowlist of the app's SOP routes, the query and body rules, the
  inbound scrub and the channel-agent hold of `POST /rotation/arm`. See
  [app-kit-platform § 30.1](../system-specs/modules/app-kit-platform.md#301-an-apps-agent-tools-are-declared-in-its-manifest-and-served-by-the-app)

### Server instructions travel with the server

A Kiro Crew server can describe its own tools in its MCP `instructions`, the
`initialize` result field the spec calls a hint the client MAY add to the system
prompt. `mcp_shared.run_mcp_stdio_loop(..., instructions=...)` returns the text, and
`kiro_crew/mcp_instructions.py` holds it, one entry per server in `BY_SERVER`:
`kirocrew-cron`, `kirocrew-guide`, `kirocrew-dashboard` (session control) and
`kirocrew-computer`. Text in `config/prompt.md` reaches only the default-named
agents, whatever they mount; as instructions it reaches every agent that mounts
the server, on every harness, and nothing reaches an agent that does not. The harness places it
in its own system prompt, so it is not part of what a compaction drops and Kiro
Crew re-injects.

The prompt keeps only what a server cannot say about itself: that an expected
server is missing. Today that is the Computer Use pointer, the slot a closed spec
gate resolves to.

`CRON` is built at import by `cron_instructions()`: on native Windows, which
refuses a `command` cron at create, it recommends a `script` job alone, and every
other platform gets the text that names both.

A server's text carries its triggers and the rules that span its calls; a rule of
one call lives with that tool. So the cron text keeps the when-to triggers,
`notify_only`, the no-LLM preference, the cheap-polling flags, the script's
`Skip()` / `Done(msg)` / `Report(msg)` contract and the `async def` refusal (which
`cron_add` does not state), real-run testing and the session-scoped listing. The
script path, `ctx.message` and `ctx.notify()`, timezones and the two timeouts are in
`cron_add`'s description, and `cron_list`'s `verbose` / `ids` in its own. Each text
has a character budget (`test_each_text_stays_inside_its_budget`), the longer
platform variant for the cron text.

Each text opens with a one-line summary of at most `MAX_SUMMARY_CHARS` (250) and
stays within `MAX_INSTRUCTIONS_CHARS` (4,096), measured 2026-10-27:

| Harness | Where the text lands | Limit |
|---|---|---|
| KAS | system prompt, under `MCP SERVER INSTRUCTIONS (untrusted ...)` | not seen |
| Claude Code | system message `# MCP Server Instructions` | 4,096 chars, then `… [truncated]` |
| Codex | the tool namespace's description | not seen |
| opencode | system prompt `<mcp_instructions>` | not seen |
| goose | system prompt `### Instructions` | not seen |
| DeepSeek Harness | system prompt `### MCP server: <name>` | 32,768 bytes, over it `session/new` fails |
| pi | nowhere for a `direct` server (only the first line, for `deferred`/`codemode`) | 250 chars |
| kiro-cli, v2 engine (`acp` without `--agent-engine v3`) | nowhere | — |

**Codex drops the field text of a large tool.** Of a tool whose input schema, as
compact JSON, is over 5,000 characters, Codex shows the model the description and
each field's type, and no field description (measured 2026-12-23 on codex-cli
0.179.0, in its direct, tool-search and code modes: 5,000 is kept, 5,100 is not).
`cron_add`, `monitor_start` and `spawn_run` are over it, and `cron_update` too on an
edition that adds the host sign-in field. So a rule of such a tool that its caller
cannot guess belongs in the tool's description or the server's text, never in a
field alone. `test_a_tool_codex_strips_states_its_rules_outside_its_fields` pins the
set of tools and those rules.

The v2 engine is deprecated and gets no fallback: a session on it runs without
these servers' usage text. That is a recorded maintainer decision. No selection
reaches it any more (the Kiro CLI harness is removed; a stored `"kiro"` runs on KAS).

So pi is handed the text by Crew: `pi_mcp_handoff_payload` seals the entries of the
servers the session mounts beside the servers themselves, and the pi gate extension
appends them to each run's system prompt in `before_agent_start`, skipping a server
pi's own `mcp.json` shadows. Text that is a rule rather than a tool's usage stays in
the prompt: KAS frames instructions as untrusted hints that cannot override the
agent's own rules.

A pooled backend's `initialize` result is cached and replayed to every later stub
(`backend_handshake._deliver_cached_initialize`), `instructions` included, and a
respawned backend's result replaces the cache. Pinned by
`test_pooled_stubs_get_the_backends_instructions_after_a_respawn_too` and
`test_mcp_instructions.py`.

### A `kirocrew-core` tool's own rules live in its description

`kirocrew-core` passes no `instructions` yet. Its per-tool text is split by when it
matters:

| Rule | Lives in | Why |
|---|---|---|
| How the call behaves: results, errors, refusals, limits | the tool's description | a deferred tool is loaded before it is called, so the description is in front of the model exactly when the rule applies |
| When to reach for the tool | one line in `config/prompt.md` | a deferred tool shows only its name, so a trigger kept only in its description is unseen until the tool is already chosen |
| When to reach for a dashboard-card tool (`ask_question`, `suggest_followup`) | the per-turn `[REPLY FORMAT RULES]` guidance (`context_assembly/turn.py`), not `config/prompt.md` | it is sent only where the card renders (a dashboard surface, and for `suggest_followup` a turn the user-origin gate admits), so a Slack, cron or sub-agent session is never told to call a tool it cannot show |
| Policy across tools (turn-end contract, which also carries `nothing_to_do`'s trigger, the spawn default, Rules) | `config/prompt.md` | not any one tool's usage |

`test_moved_tool_rules_live_in_their_own_descriptions` pins the moved rules to
their descriptions.

A parameter states its own semantics; a fact the whole call shares is stated
once. The dedicated-process cost of a spawn (`~3-5s`, `~0.55 GB`) is in
`spawn_run`'s description, and its `model` and `reasoning_effort` fields say only
that they can force that path (`test_spawn_run_states_the_process_cost_once`). The
installed agent roster ends `spawn_run`'s description, where Codex shows it too, and
every agent-taking field points there or at `spawn_list`
(`test_the_roster_rides_once_and_every_agent_field_points_at_it`). The same
description tells a sub-agent, which no completion event reaches, to use
`spawn_sub_agents`, because every agent on every harness reads it before it starts
a child there.

### Asking for an MCP server mid-chat (`request_server`)

A session on any agent template (the default `kirocrew`, a custom or third-party
agent, the worker, a conductor) asks for a server it lacks with `request_server`
on `kirocrew-core`, the one server every session carries
(`mcp_tools/server_request.py`). The user approves one `template.mcp_server`
change card, and the server is written to the template's additions record
(`template_mcp_additions`), never into the spec file. A Bot keeps
`request_capabilities`, which edits its own file.

- **The agent names a server, never a launch line.** A template addition is a
  body of `{server?, source, registry_id?, reason?}`; the route answers
  `400 invalid_body` to any field outside `_BODY_KEYS` (a `command`, `url`,
  `template` or session), and to `entry`, `uses_chat_folder` or `target` unless
  the body asks about a server on the MCP page (`action` `change` or `remove`, or
  `source: "custom"`, which `request_server_page.is_page_request` routes to the
  `mcp.server` card; `target` is `crew`, `kiro-cli` or `project` there, see the
  security spec). The gateway builds the entry
  (`member_capability_catalog.resolve_server`, shared with
  `request_capabilities`): `source: "gateway"` copies a server this gateway runs
  and has switched on, `source: "registry"` takes the install plan of the first
  switched-on MCP source that has the id. A server the organization's policy refuses
  is `blocked_by_policy`. A gateway name with no such entry is refused `not_on_gateway`
  (absent or switched off), except one of Kiro Crew's own opt-in servers
  (`mcp_cleanup.OPT_IN_BIN_MCP_SERVERS`, such as `kirocrew-dashboard` or
  `kirocrew-work`): that is refused `crew_server`, which says a session has it
  only when its agent, mode or work item comes with it. To the default agent or
  the worker, a refusal for `kirocrew-dashboard` or `kirocrew-debug`
  (`template_server_request.MANAGED_MOUNT_ONLY_SETS`) adds that the user can turn
  it on under Settings > Developer > Agent MCP servers. The server name follows
  the additions record's own rule, which the card applies too
  (`template_mcp_additions._check_server`: letters, digits,
  `.`, `_`, `-` and a `:` inside the name, up to 64 characters), so a name with
  `/` or `@` is refused with a reason that says it cannot be added to an agent
  template. A name with `:` must be one the user's own MCP config declares and
  no installed app mints (`template_server_request._users_own_server`), else
  `400 app_server`: an app's `<app>:<server>` key lives in the rendered spec,
  and a template's copy would not follow the app's own install. An id no MCP source
  can resolve (none switched on, as on an edition that withholds them, or none
  with the id) but the edition package
  registry holds (`mcp_discover.edition_package_detail`, the `capability`
  provider) is refused `edition_package`: that registry installs through the
  edition's manager and has no install plan to record, so the refusal names the
  `mcp.install` card with `{"provider": "capability", "id": <id>}` instead.
  That card installs it onto the MCP page and the default agent; another
  agent then asks for it with `source: "gateway"`. A card's params reach the
  agent that asked, so a gateway entry's env and header values are masked on
  the card (`member_capability_catalog.mask_settings`: each set value reads
  `[REDACTED]`, the keys stay), and so is a `url` that
  `agent_capabilities.safe_view` hides whole (one with user info or a query
  string, such as a hosted server's `?project_ref=`, one that does not parse,
  or one holding a credential-shaped string or a setting value): the card shows
  `url: [REDACTED]` and Apply records the gateway's own address, read then,
  exactly as it does the setting values. An entry that would show any other
  credential is refused `carries_settings`, judged by
  `agent_capabilities.safe_view` on the real entry: a credential argument, a
  redacted setting name, or an env or header value repeated anywhere else in
  the entry but its `url`, which also refuses a short value such as `1` or `true`
  that an argument happens to contain; such a server is added on the MCP page.
  The entry then passes
  `template_mcp_additions.validate_entry`, masked and as the gateway holds it
  (else `400 entry_not_recordable`), so no `autoApprove`, `allowedTools`
  or other trust key can ride on it. `propose_change` cannot raise the kind at
  all (`change_card_catalog.GATEWAY_RESOLVED_KINDS`, `403 use_request_server`),
  and `list_change_kinds` leaves it out.
- **The caller and its template come from the attested session.**
  `POST /api/cards/agent/request-server` sits under the strict `/api/cards/agent`
  prefix and resolves the caller with `handlers.guide._resolve_agent_caller`;
  `cards.request_server` is a user-turn operation. A subagent, a schedule or
  workflow slot, a messaging-channel turn, and any turn the user did not send
  (a patrol or loop wake, a `session_send`, a subagent's result) are refused
  with a reason that says what to do instead (`subagent_caller`,
  `unattended_caller`, `channel_caller`, `not_user_turn`). Unlike the Bot
  route there is no own-thread exemption: a card nobody sees is never raised.
  The template is the caller's execution record's `template_id`; the record
  folds an alias onto its target on every read and write. A session with no
  template is refused `409 no_template`, and a Bot's own thread, its worker
  sessions and any Bot-owned template are refused `403 crewmate_caller`,
  which points at `request_capabilities`. On Codex, the Bot's own chat has
  that tool only while `kirocrew-core` is shared, so its refusal also names
  that row's Share switch on the MCP Servers page.
- **A card that adds a server to the MCP page grants nothing either.** The
  `mcp.server` card's add is `POST /api/mcp/custom` with `mount_only: true`,
  which stamps each entry `x-kirocrew-mount-only`
  (`mcp_provenance.MOUNT_ONLY_KEY`). The rebuild reads a stamped entry in any
  scope as mount-only (`mcp_provenance.mount_only_entry_names`, joined to the
  record's set before `mcp_sources.sync_shared_server_refs`): the server joins `tools`, the bare `@server` grant a page add gets
  is withheld (and stripped if an earlier rebuild wrote it), and a per-tool grant
  the user wrote stays. The stamp rides along wherever the entry goes: an edit
  on the MCP page carries it (`_update_carried`), and the card's `kiro-cli`
  target copies it into kiro-cli's file, so an unstamped copy there does not
  hand the grant back. Switching the server off and on again on the MCP page
  mounts it the same way (`mcp_agent_sync._page_withholds_grant`). A server
  added on the MCP page itself carries no stamp and is granted by the rule below. The stamp
  is bookkeeping, never launch identity: alias dedup
  (`mcp_aliases._norm_mcp_spec`), the KAS pooled-launch comparison and a
  crewmate file's transport (`mate_capability_catalog.transport_for_file`)
  leave it out. When a stamped and an unstamped entry with one launch collapse
  onto one alias, the alias stays stamped and mount-only: withholding wins.
  Switching either row off and on reads the stamp on that mount too, so it
  stays mount-only, and drops a whole-server grant an earlier enable wrote.
  The switch writes a whole-server grant only onto the row's own copy of its
  server: every config file was read, exactly one key maps to the alias (a
  per-tool or mute stub, as the page's switches write, counts: the rebuild
  reconciles its values onto the same mount) and installs a server, every file
  installing it declares the same server, no other key holding a `/` maps into
  its `<base>-<n>` family (key normalization renames only such a key, so which
  mount is whose is lost; slash-free `notes` beside `notes-2` are two rows, each
  granted its own copy), no name Kiro Crew, the edition or a provider global
  supplies maps there (`mcp_page_grant._names_supplied_elsewhere`: the rebuild
  gives such a name its supplier's launch), and the mount is either absent (the
  switch copies the entry in) or the row's own copy of that entry: no app or
  provenance stamp, and the same server. A copy a build from before the
  `COPIED_KEY` stamp wrote counts too. "The same server" is default-deny
  (`mcp_page_grant._one_launch`): every key must match as written. Against a
  mount in the spelling the rebuild writes, the entry's OAuth hints are compared
  after that spelling change, and two config files are both put in it (the
  store keeps the page's `scopes`, an Apply copies `oauthScopes` into the
  global); an entry holding both spellings of one hint
  matches nothing. The operator's OAuth client that the rebuild writes into a
  Connections server's mount (`_apply_operator_oauth_client`) is left out when
  the store owns the row and the entry names no client; any other client must
  match. Only
  `command`, `args` and `env` may match as the rebuild
  renders them, by the rebuild's own test for keeping a rendering
  (`mcp_sources._same_launch`). Kiro Crew's stamps and the settings that do not
  change which server starts (`mcp_cleanup.NOT_LAUNCH_KEYS` but the app stamp:
  a timeout, the mute, `disabledTools`, `autoApprove`) may differ. A new or
  unknown key that differs gets no grant. So switching your own server off and
  on grants it again, after a tool was switched off too. Any other mount (an
  app's, the edition's, a hand-written or `null` entry, a copy whose launch
  changed) is
  turned on without a new grant, so its tools ask until the next rebuild decides
  (`mcp_page_grant.row_maps_to_one_mount`). A whole-server grant the spec
  already holds stays as it is; only a mount-only stamp removes it.
  Removing the server removes the stamp with it; to approve the whole server, remove it
  and add it again on the MCP page.
- **The tool lists show the grant a page add writes, and Ask takes it away.**
  `GET /api/security/tool-grants?server=` answers `agentAllows`, the tools a new chat runs
  with no card for another reason than the per-tool grant list (`*` for every tool, said only
  where no rule can hold one back), so the
  MCP Servers and Connections pages show **Always allow** for them (`toolGrantState` in
  `McpToolAlwaysAllow.tsx`, the one reading both use). `agent_spec_grants.unasked` answers it
  tool by tool, and the check after Ask asks the same function. It reads the template a new
  chat runs (`agent.default_agent`, through `default_template`, and a pinned file of that
  name) with the servers a session
  adds to its file (`agent_sdk.kas_session_spec`), as KAS is told it
  (`kas_auto_approve.mcp_runs_unasked`: `allowedTools` with `*` spelled out, a server entry's
  own `autoApprove`, the author's `permissions`, each under the governance ceiling, an
  authored `ask` or `deny`, matched by `kas_skill_scope.rule_covers`, winning), and the operator's `hooks.auto_approve_tools` patterns as
  the gate matches them, under `confirm_tools` and `auto_deny_tools`. A server a Connection
  bridges is left out. Where
  `agent.acp_backend` is not KAS only the operator's patterns count: the other harnesses take
  no grant from the spec, so each call asks; `/remove` still edits the spec, for a chat on
  KAS. `askLocked` names the tools of `agentAllows` that would run all the same without the
  page's own grant: Ask is greyed out for them and each says it is locked. `askLockedBy` names
  the files or settings to change for that, with where each file is, and the line above the
  list says them; it is empty where Kiro Crew or an app decides. A pattern counts as `*`
  only when it leaves no tool out (`@notes/*`); `@notes/[!d]*` is matched tool by tool. Choosing Ask for one tool (`/remove`,
  `dashboard/agent_spec_grants.py` `ask_first`) stamps the store entry
  `x-kirocrew-mount-only` with the tool in `x-kirocrew-ask-tools`
  (`mcp_provenance.ASK_TOOLS_KEY`), and rebuilds. For a stamped entry with that list the
  rebuild grants every other known tool by name (`operator_deny_grants.exact_tool_grants`:
  the probe cache's list, or the remembered one after a restart), so switching the server
  off and on, an edit, a deny rule on another tool or a tool the server gains later adds no
  card for a tool nobody set to Ask. A card-added entry has the stamp and no list, and an
  add body cannot carry the key (`_ALLOWED_SPEC_KEYS`). A spec somebody narrowed by hand to
  some of the server's tools gets the stamp and no list, so it is never widened; beside a
  deny rule, where a rebuild grants the other tools by name, a tool that asks already joins
  the list, and the denied one does not. With no tool list at all the route
  writes nothing, a saved grant of the tool included, and answers 409 `no_tool_list`. A
  tool is locked where a rebuild would write the grant
  back or the tool would run all the same: the store does not install the server (Kiro
  Crew's own, an app's, one from another config file), the default template is one the page
  does not write, or something other than the page's own `allowedTools` entry allows it.
  The route then answers 409 `allowed_elsewhere`, and `askRefusal` says so when that is
  every tool of `agentAllows`. An entry of the grant list
  still goes, also when the spec cannot be read, and the page says why the tool still runs. The route answers 500 for such a spec and
  when the tool would still run after the rebuild. Switching the server off drops its grants, and only
  the rebuild knows the ones to give back, so switching on a server with that list runs it
  (`mcp_agent_sync._rebuild_for_ask_lists`).
- **A server can keep to the tools its owner chose.** The switch "Ask first for tools added
  later" above a server's tool list (`McpLaterTools` in `McpToolAlwaysAllow.tsx`) is off for a
  server added on the page, and everything above holds as it is. Turning it on
  (`POST /api/security/tool-grants/later`, `{server, ask}`, `agent_spec_grants.set_later`)
  saves the tools the server has and that run unasked at that moment in `x-kirocrew-chosen-tools`
  (`mcp_provenance.CHOSEN_TOOLS_KEY`), beside the mount-only stamp and in the place of the Ask
  list. Each rebuild then grants only those of them that the server lists
  (`mcp_provenance.chosen_by_mount`), and drops any other grant of that server from the spec: a
  tool the server gains later goes through the approval card, also after a restart or after
  the server was switched off and on, which rebuilds for this list as it does for the Ask list.
  Choosing Ask takes a tool off the list. Always allow for a tool that is not on it writes the
  approval card's own grant, as everywhere. Turning the switch off puts every listed tool that
  asks on the Ask list, so only later tools change; both ways,
  telling the tools apart needs a check of the server as it is set up now, made since the
  gateway started (`_checked_tools`), because the list kept across restarts can be cut short
  and one from before an edit is another server's. GET answers the
  switch as `askLater`: true for any stamped entry with no Ask list, a card-added one included,
  unless the spec still grants more than single tools, or one that is not on the saved list (a
  saved choice no rebuild has applied, or a grant somebody wrote; one written with a space before
  it stays through a rebuild, so the switch reads off until it is taken out), and null, with no
  switch shown, where the page does not decide it (the store does not install the server, the
  default template is one the page does not write, another setting allows every tool, or
  `agent.acp_backend` is not KAS, where each call asks). A
  narrower wildcard in `hooks.auto_approve_tools` (`@notes/read_*`) or in the default agent's
  own `permissions` is the owner's rule and keeps approving what it names; GET lists those as
  `laterAllowedBy`, with the files as `laterAllowedIn` (`later_exceptions`), and the page names
  both under the switch while it is on. The
  route refuses those with 409 `allowed_elsewhere`, a server that is off too, because it holds
  no grant to tell its tools apart by, and answers 409 `no_tool_list` as Ask does.
- **A tool list that cannot be read approves nothing.** An Ask or chosen list that is not a
  list of exact tool names (`*` is none), or that has no stamp beside it, or both lists on one entry
  (`mcp_provenance.tool_choice_unreadable`), count as mount-only with no tool chosen: the
  rebuild mounts the server, drops its whole-server and per-tool grants from the spec and logs
  a warning that names it, and the server's switch gives no grant back. The entry is left as it is.
  GET answers `choicesUnreadable`, and both pages say so above the tool list, with or without
  the switch. Turning the
  switch on there replaces the list with an empty one. Grants on the approval card's own list
  (`hooks.auto_approve_tool_identities`) are a record of their own and stay in force, and the
  page shows them. A store file that cannot be parsed at all names no server: the rebuild
  reads no entry from it, adds no grant for one, and the page names the file.
- **The default agent and the worker get a mount-only card.** Both normally
  take their servers from the MCP page
  (`template_mcp_additions.DEFAULT_TEMPLATES`), whose add also approves every
  tool of the server; a mid-chat request must not be a second path to that
  grant. So a
  request from either is recorded on the default `kirocrew` template with
  `mount_only: true` (the worker mirrors the default spec, so one record reaches
  both). The rebuild merges the entry into `mcpServers`, adds the `@server` ref
  to `tools`, and writes no `allowedTools` grant: its calls still ask. The
  record keeps that disposition across every rebuild, including one where the
  same server is also on the MCP page: the bare `@server` grant is withheld,
  while a per-tool grant the user wrote stays (the card lists it under
  "Already approved"). Because `kirocrew.json` is rebuilt on top of itself,
  the merged entry is stamped `x-kirocrew-card-addition`
  (`template_mcp_additions.reconcile_default_spec`); a stamped entry whose
  record is gone, after the card's Undo, is removed with its bare `@server`
  refs on the next rebuild, unless an MCP page scope launches that name (an
  entry with a `command` or `url`; a page toggle's stub such as `{}` does not
  count, `page_launched_names`). A per-tool `@server/tool` ref is kept: it
  reaches nothing without the server, and a failed Undo that puts the record
  back then returns the server with the grants it had. For the default agent
  the card reads the outcome from `kirocrew.json` itself
  (`template_server_request._default_spec_mounts`): Add server succeeded when
  the spec holds the stamped entry, Undo when it no longer does. A rebuild
  that reports failure for another reason (a held conductor spec, another
  installer raising after the default spec was committed) is not rolled back,
  because restoring the record over a committed spec would land after the
  rebuild pruned the server's per-tool refs; an Add server whose launcher did
  not resolve is rolled back instead of shown as applied. The grant pass uses
  the mount-only set from the same read of the record as the merge. The stamp can only make a
  rebuild remove an entry, never grant one.
- **A harness that cannot apply it is refused with the record's reason.**
  `template_mcp_additions.addition_support(template, backend)` answers for the
  caller's backend; a template Crew does not own on a harness that loads its
  agent off disk (kiro-cli) is refused `409 unsupported` with
  `UNSUPPORTED_REASON`.
- **The card lists the whole reach and grants nothing.** Its rows name every
  template the addition reaches (`template_mcp_additions.addition_reach`: an
  addition to the goal conductor also reaches its deprecated alias, labelled as
  its old name) and the crew members built from them; the tool names this
  gateway last saw the server advertise (`mcp_discovery_probe_state.probe_metadata`),
  or that they are not known yet; and, as its Affects line, every open session
  on those templates; whether running
  sessions pick it up at their next turn (the live gate,
  `mcp_hot_reload.live_sessions_apply_mcp_live`) or restart; and that it adds
  no tool approval while existing permissions on the agent still apply
  (`TEMPLATE_SERVER_TOOLS_NOTE`). The card makes no promise that each tool asks:
  a harness's own allow rule can approve a tool the card cannot see. An
  `allowedTools` grant any reached template already holds for that server is
  named, with its template, on an "Already approved" row. A registry server
  reads `code_exec`.
- **Only the owner applies it, and its Undo removes only its own record.** The
  apply step is `POST /api/agents/detail/{name}/mcp-additions` and the Undo is
  `DELETE /api/agents/detail/{name}/mcp-additions/{server}?card_id=<card>`, both
  card-hooked routes that refuse any internal caller `403 owner_only`; the POST
  also refuses a request with no card (`403 card_required`), so the only entry
  ever recorded is one a card showed. For an entry the card showed masked, the
  POST records the gateway's own entry, read at Apply
  (`member_capability_catalog.gateway_entry_behind`), and never a value from
  the body; it refuses `409 entry_changed` unless that entry, masked, is still
  exactly the card's (server present and switched on, same launch line and
  setting keys, no new credential). The card's snapshots hold the entry masked
  too. The one exception is the Settings write
  (Settings > Developer > Agent MCP servers): a card-less body of exactly
  `{server, mount_only: true}` for a set in
  `template_server_request.MANAGED_MOUNT_ONLY_SETS` on the default agent. It
  sends no entry, so the gateway builds the managed launch line, and it is
  recorded under `SETTINGS_CARD_ID`. The Undo calls `remove_addition` with the
  card id, so a later approval of the same server on another card survives it.
  The Apply records with `only_if_absent=True` too: a server another card added
  after this card's own check answers `409 already_added` and is left as it is.
  Each write rebuilds the agent specs and then applies live or resets sessions,
  as an MCP page change does. The card writes only the record, under the
  record lock, and asks for one ordinary rebuild; it owns no spec write and no
  rebuild lock. Every rebuild, the MCP page's included, merges the record, so a
  concurrent rebuild that commits an older snapshot is corrected by the next
  rebuild. Only a conductor (alias resolved) reads an
  addition from a spec the rebuild writes; every other covered template reads
  the record at spawn, so for those a declined rebuild is not a failure. For a
  conductor, a rebuild that raises, is refused, or holds a
  conductor spec back leaves a spec that disagrees with the record, so the
  write is put back (an Undo's restore only while the server is still absent,
  decided under the record lock by `add_addition(only_if_absent=True)`, so a
  newer card's approval is never overwritten), the specs are rebuilt once more from the restored record
  (so a spec the failed rebuild already wrote converges back), and the step
  answers `503 spec_not_rewritten`: the card stays as it was (an Undo stays
  available to retry).

### A folder's own MCP servers wait for the person (`mcp.project_server`)

A server in a folder's `.kiro/settings/mcp.json` or `.mcp.json` (for Claude Code, also
a parent folder's `.mcp.json`) starts only once the person approved that launch in
that folder. A session that would start one the
record does not hold gets a server with no tools under that name instead (kiro-cli,
KAS) or the name in `disabledMcpjsonServers` (Claude Code), and the chat shows an
`mcp.project_server` card per held server: the file, the launch, and what changed.
**Allow <server> in this folder** records it and restarts every open chat;
**Skip for this chat** leaves it held, and the next chat in that folder asks again.
The card is raised by the chat, never by an agent (`GATEWAY_RESOLVED_KINDS`). The
record, what counts as a launch and the one-time first record are in
[security](../system-specs/modules/security.md) (project MCP files).

### A `kirocrew-core` tool has two halves

Each tool is declared twice in the same per-domain module under
`kiro_crew/mcp_tools/` (`learn.py`, `artifacts.py`, `workflows.py`, …), and
nothing at runtime notices when only one half lands:

- Its **descriptor** — name, model-facing description, JSON Schema — is returned
  by that module's `schemas()`, which is defined in the module of the same name
  under `mcp_tools/catalog/` and re-exported by the domain module, so the
  descriptors can be built without importing a handler
  ([below](#a-server-lists-its-tools-before-it-loads-its-handlers)).
  `build_tool_list()` concatenates every domain's, and
  `mcp_core_tool_list._list_tools` answers `tools/list` from it. A domain may narrow
  what it ADVERTISES with an `advertised()` function, which `build_tool_list()`
  reads in place of `schemas()` on the full build when it exists; `schemas()`
  stays the full declaration, and `advertised()` may only omit a declared
  descriptor, never add or reshape one
  (`test_a_domain_advertises_only_what_it_declares`). The names-only build
  (`build_tool_names`, the in-process discovery read) takes `schemas()` and never
  consults `advertised()`. Four domains define one: `code_channels`, which lists
  its tools only while `slack.code_channels` is on; `permissions`, which lists its tool
  only while somebody is on the Slack shared list; `result`, whose tool only a session's
  policy adds; and `app_tools` (below), whose `schemas()` names every tool a shipped first-party manifest declares
  so an app agent's deny universe holds it before the app is installed. A domain in
  `mcp_tools.GIVEN_DOMAINS` needs none: `desktop_sessions`, whose three tools
  (`sessions_overview`, `sessions_find`, `open_in_app`) only the policy read of a desktop
  agent chat gives (`desktop_tools`, below), and `desktop_screen` (`screen_draw`,
  `screen_clear`), given the same way on a Mac only (`mcp_tools.given_domains`). Both are
  skipped on the full build, so no other chat's helper loads them. The names-only build
  loads them and names all five.
- Its **handler** is an entry in that module's `HANDLERS` map, called as
  `handler(name, args)`. `dispatch()` finds it by name and
  `mcp_core._call_tool_inner` delegates to that.

A descriptor with no handler advertises a tool that answers with the
dispatcher's fallthrough; a handler with no descriptor is unreachable, because
the model is never told the name. `test/test_mcp_tool_registry.py` fails when
either half is missing, when the two halves land in different domains, or when a
name is claimed twice. Parity is read from `schemas()`, the declaration — not
from `build_tool_list()`, which may legitimately omit a declared tool whose app
is switched off.

Two domains keep their code in an owner package beside the module: `control.py`
and `spawn.py` are mirror facades (`kiro_crew._facade_mirror`) over
`mcp_tools/control_parts/` and `mcp_tools/spawn_parts/`. Both halves are still
read as `control.schemas()` and `control.HANDLERS`, and every name an owner
defines reads and patches as `control.<name>` or `spawn.<name>`. The packages are
not domains — `DOMAIN_MODULES` names the facades — and new code goes to the owner
of its responsibility:

| Module | Owns |
|---|---|
| `control.py` | `task_run`, `wait` and its deferred step, `route_crew`, `select_crew`, `register_hook`, `ask_question` and its card wait, `HANDLERS` |
| `control_parts/schemas.py` | every control descriptor, and the structured-arming and runtime-ceiling reads that shape one |
| `control_parts/directive.py` | `_emit_directive`, and the tools whose effect is one directive: `nothing_to_do`, `set_project`, `reset_conversation`, `chat_tag`, `chat_rename`, `section_marker`, `suggest_followup` |
| `control_parts/monitor.py` | `monitor_start`, `monitor_watch`, `monitor_inspect`, `monitor_update`, `monitor_stop`, `autonudge_stop`, and their context and preflight refusals |
| `control_parts/mcp_wait.py` | `mcp_server_wait` with its deferred step, and the text the model is given for each state a server can be in |
| `control_parts/webhook.py` | `webhook_connection`, and the wording of its answers |
| `spawn.py` | `spawn_run` with its deferred step and receipt, `spawn_continue`, `spawn_steer`, `spawn_release`, `resource_status`, `HANDLERS` |
| `spawn_parts/schemas.py` | every spawn descriptor, the agent roster hint and the parent allowlist filter |
| `spawn_parts/listing.py` | `spawn_list`, `spawn_status` and the queued-wait wording |
| `spawn_parts/wave.py` | `spawn_sub_agents` with its deferred step and resume hold, and the audit owner |
| `spawn_parts/session_memory.py` | `resource_status`'s block on the caller's own memory footprint, read from `GET /api/spawn/session-memory` |

### An app's tools follow the app's enablement

Every first-party app's agent tools (Design Tweak's, Issue Radar's, Ops Mission
Control's and Dev Fleet's, whose pin rows froze them when their wheel copies were deleted) are
declared in its manifest and listed by the `app_tools` domain;
the `apps` domain that once held the hand-written ones is gone. `POST
/api/app-tools/call` refuses a disabled app's call with `app_not_enabled`, on
`kiro_crew.apps.manager`'s read of the app's `installed.json`. `tools/list` advertised every one of them
regardless, so a
session with none of the apps enabled was told about tools that could only
refuse — and because kiro-cli reads `tools/list` once per session and Crew's own
servers are exempt from `tool_search` deferral, each one cost its full schema in
every request of that session.

`mcp_tools.app_tools.advertised()` therefore emits a tool's descriptor only while its
app is enabled, and the decision reads **the same record the call refusal reads**:
each declared tool names the app whose manifest declares it, and the listing reads
that app's `installed.json` through `kiro_crew.apps.manager`, the module the
route's `is_app_enabled` reads it through. One file, one module, two readers:
the route's binary `is_app_enabled` treats an unreadable record as disabled and
refuses, while the listing's tri-state `app_enabled_state` hides only on a
readable `False`. So a hidden tool is always one whose call would be refused,
and a listed tool is not always one whose call would succeed — an unreadable
record lists tools the route refuses, for the reason the fail-open bullet below
gives. The MCP server
process reads the data home directly here as it already does for the computer-use
keystone, the skills tree and the knowledge store; the sandbox masks specific app
data leaves, not `apps/<name>/installed.json`.

Four details of the shape:

- **Hiding is a product decision, not an enforcement point.** The route stays
  the gate, as it does for the computer-use tools (`mcp_computer._list_tools`
  returns `[]` while the keystone is off). `dispatch()` of a hidden tool is
  unchanged: the handler runs and surfaces the route's own refusal — a hidden
  tool is not an unknown one.
- **Fail-OPEN on a read fault, as the per-session policy filter does.** The
  listing reads the tri-state `app_enabled_state` and hides only on a definite
  `False` (not installed, or installed and switched off); `None` — corrupt JSON,
  a dangling link, a directory in the file's place — lists the tools, and so does
  a read that raises: `advertised()` guards each app's read, because an exception
  escaping the descriptor build would withdraw every tool of the pooled server
  for every session (`spawn._agent_roster_hint` and `control.schemas()` keep the
  same rule for their own reads). The
  once-per-session `tools/list` cache that motivates hiding would make hiding on
  a transient fault permanent for the session's whole life, while a listed tool
  whose call the gateway refuses is not a hole. `is_app_enabled` cannot express
  this (it collapses unreadable into False), which is why the listing reads the
  tri-state twin in the same module rather than a third reader.
- **Enabling an app mid-session does not surface its tools until the session
  restarts** — kiro-cli caches the listing — and disabling one mid-session leaves
  them listed and refusing, both exactly as the computer-use tools behave.
  `schemas()` and `HANDLERS` keep naming every app tool whatever the enablement,
  so a disabled app never reads as registry drift.
- **The names-only build skips the gate, so nothing is charged to the gateway's
  loop.** `mcp_discovery._managed_tools_in_process` reads tool names in-process
  on a host whose sandbox refuses the probe spawn, on the gateway's event loop,
  through `build_tool_names()` — the `names_only` path of `build_tool_list()`
  that already keeps `spawn.schemas` and `control.schemas` from their live reads.
  That path takes each domain's `schemas()` and never consults `advertised()`, so
  no `installed.json` is read there and a disabled app's tools still appear by
  name in the discovery inventory (on a row that reads "Not checked"). The
  stdio server that answers a model's `tools/list` takes the full build, so the
  gate applies where the listing is observed.

Handlers reach the server's shared plumbing — `_post`/`_get`, the identity
resolvers, the governance vets — as **attributes of `mcp_core`**, not as direct
imports. That is deliberate: an attribute lookup resolves at call time, so a test
that rebinds one (`patch("kiro_crew.mcp_core._post")`, `setattr(mcp_core, "sel",
…)`) still intercepts the handler. A direct import would bind at import time and
silently escape every such patch. `mcp_core._HANDLER_SURFACE` names the bindings
that exist only for this purpose, so an import cleanup cannot quietly delete one.

`mcp_core.py` keeps the server itself — `tools/list`, the call path and its call
context, directive capture and the knowledge cache — and is a
mirror facade (`kiro_crew._facade_mirror`) over the owners in `mcp_core_parts/`, so
every name they define still reads and patches as `mcp_core.<name>`. New plumbing goes
to the owner of its responsibility:

| Owner | Owns |
|---|---|
| `identity` | which session is calling: the lenient and strict resolvers, `require_strict_session_key` and its diagnosis, `REFLEXIVE_TOOL_MODULES`, the Slack identity classification |
| `gateway` | where a call goes and the call itself: the port, base URL and unix-socket caches, one request's target, the refused-target replay and re-verification, the internal secret, the identity headers, `_send` with its retry schedule, failure text and error body, and the five verbs (`_get`, `_post`, `_patch`, `_put`, `_delete`) |
| `governance` | channel-agent containment and the messaging, browse, channel and memory-write vets |
| `crew` | Conductor mode's `route_crew` and `select_crew` bodies |
| `history` | the chat-history search tools' scoping, redaction and snippet helpers |

The other own servers (`kirocrew-cron`, `kirocrew-guide`, `kirocrew-mate`) take the
verbs and the identity resolvers from `mcp_core_parts.gateway` and
`mcp_core_parts.identity`, never from `mcp_core`: importing the facade loads the whole
core server (agent discovery, the conversation store, knowledge search), and each of
those servers loads its handlers right after its list, in every chat.
`test/test_mcp_listing_import_budget.py` holds their handler modules to that and to
a count of package modules each.

`mcp_cron.py` keeps the cron server itself — argument validation, the call path, the
caller's identity and ownership checks, the tool bodies (`_call_tool_inner`) and the
stdio entry point — and is a mirror facade over five sibling owners, so every name
still reads and patches as `mcp_cron.<name>`. New cron-server code goes to the owner of
its responsibility:

| Owner | Owns |
|---|---|
| `mcp_cron_shell_scan` | the lexical scanners the cron shell gate runs: the protected-path and secret-environment matchers, quote states, `$` expansions, extglob and brace expansion, and whether a glob can reach a credential directory |
| `mcp_cron_vet` | the cron gate: the governance, command and script vets, the fire-time re-vet `vet_job_at_fire_time`, the storage-time denial audit, and the folder `cron_add` names |
| `mcp_cron_tool_list` | the tool catalogue `tools/list` returns |
| `mcp_cron_list_render` | `cron_list`'s full, compact and JSON renderings and the run-history fold |
| `mcp_cron_chat_folder` | the sidebar chat folder `cron_add` / `cron_update` file a job's chat in: the Schedule form's checks, folder-store hold and tab move, run on the `POST /api/crons/tools` route's loop the route marks per call |

The remaining upward dependency is known: the plumbing could move to a module the
handlers own, which would make `mcp_tools` a leaf. That is a separate change —
it has to retarget every patch site, which is mechanical but touches far more
test code than moving the handlers did.

`mcp_shared.py`, the stdio plumbing every managed server shares, keeps the server's entry
-- `run_mcp_stdio_loop`, the process identity it declares (`set_internal_caller`) and its
hard-exit signal handlers -- and is a mirror facade (`kiro_crew._facade_mirror`) over seven
owners, so every name they define still reads and patches as `mcp_shared.<name>`. New work
goes to the owner of its responsibility:

| Owner | Owns |
|---|---|
| `mcp_shared_wire` | the JSON-RPC wire: the framing the first frame decides, the private stdout fd, `respond` and `notify`, the frame size limits, the Windows stdin pump |
| `mcp_shared_calls` | a tool call's life: the queued, parked and cancelled-call bounds, `DeferredTool` with `drive_deferred` and `map_deferred`, main's step pool, `ToolCancelled`, and the audited `call_tool_with_logging` |
| `mcp_shared_policy` | which tools a session may list and call: `_resolve_tool_policy` with its cache and failure backoff, `_UNRESOLVED_REFUSES_CALL`, `ToolPolicy`, the identity notes, `serves_managed_tools` |
| `mcp_shared_listing` | what a server says before it can run a tool: `initialize_result` and `listable_tools`, the one builder of each answer; `StdioServer`, a server's declaration; `serve_before_handlers` and the frames it hands the loop |
| `mcp_shared_dispatch_requests` | what the loop reads off a request: `_tool_call_name`, `_approved_tool_call_id`, `JSONRPC_METHOD_NOT_FOUND` |
| `mcp_shared_dispatch_wake` | how the loop waits and wakes: `_WakePipe` and the wait tunables `_WORKER_WAIT_SECS`, `_POLL_SECS`, `_EOF_JOIN_SECS` |
| `mcp_shared_dispatch` | `_run_stdio_dispatch_loop`, the loop `run_mcp_stdio_loop` runs, with its worker |

Four siblings are the runtime fabric's and are not owners: the family reaches them only with
the switch on. `mcp_shared_calls_fabric` holds `OnStepPool`, `RankedStepPool` (main's pool
with a ranked queue) and the fabric's bounds; `mcp_shared_dispatch_fabric` holds
`LoopFabric` (the offload, the list pool and `LIST_STEP_WORKERS`, the calls that wait there
for their session's rules, the ask watch, the per-session order), `step_rank` and `_orders`;
`mcp_shared_dispatch_queue` holds `_take_next_call` and `_answer_waited_too_long`;
`mcp_shared_policy_fabric` holds whose rules a shared server remembers and for how long
(`session_rules`, `listed_rules`, `session_ended`, `SESSION_RULES_MAX`).

Two modules outside the family carry a server's first two answers from its gateway
(below, "The gateway builds, the server relays"): `mcp_listing_relay`, the server's one
request before it boots, and `mcp_listing_gateway`, the gateway's builder behind the
policy route.

A global the family rebinds at run time (the framing, the stdout fd, the policy's failure
state) lives in the one owner that rebinds it, beside every reader of it, and the owners
log as `kiro_crew.mcp_shared`. `test/test_mcp_shared_facade.py` pins the contract.

Descriptors carry no per-caller state and are rebuilt per call, not cached: some
quote a live value (the concurrent sub-agent cap), and a cache would pin the
first reading for the life of the server process.

### A server lists its tools before it loads its handlers

An agent engine starts every MCP server of a session when the session starts, and
holds the first prompt until each has answered `initialize` and `tools/list`.
Whatever a server imports before those two answers is paid on every session
start, once per server. So `kirocrew-core`, `kirocrew-cron`, `kirocrew-guide`,
`kirocrew-mate`, `kirocrew-work`, `kirocrew-panel` and `kirocrew-dashboard` answer both
before they import the code that runs their tools.
There is one listing path, for every launch mode:

- **One builder per answer.** `mcp_shared_listing.initialize_result` builds the
  `initialize` result and `mcp_shared_listing.listable_tools` the filtered tool
  list, through the one filter `within_policy`. The dispatch loop answers from
  them, and so does `serve_before_handlers`; nothing else builds either, so a
  client cannot tell which of the two wrote an answer. The gateway is a third
  caller of the same functions, for a server to relay (next point).
- **The gateway builds, the server relays.** Building the list in the server
  costs its whole start-up first: the configuration, the platform, and for
  `kirocrew-core` the live reads its descriptions carry. The gateway has all of
  that loaded, so before a server in `mcp_entry.EARLY_ANSWERS` loads any of it,
  it asks its gateway once (`mcp_listing_relay.relay_before_boot`): the policy
  read it already makes, `GET /api/session-tool-policy`, with a `listing`
  parameter naming the server, and the credential, session key and session
  token that read carries. The gateway answers the policy with the server's
  `initialize` result and filtered tool list beside it
  (`mcp_listing_gateway.session_listing_body`): the server's declared
  `list_tools` behind `within_policy`, and `initialize_result`, run in a worker
  thread under that session as the request-local caller, restored on failure,
  with nothing kept between requests. The server writes both answers and then
  waits for the client's first request before it loads anything more (below,
  "The entry answers, then loads"). The relay imports the
  standard library and leaf modules only: no configuration loader, no platform,
  no audit log (`test/test_mcp_listing_relay.py` holds that, and that the bytes
  a client reads are the same from either builder, for all four servers and
  with a policy that withholds tools).
- **A list is relayed only on an install the sandbox seals.** Building a list
  imports listing modules into the gateway, which runs outside the sandbox, on
  a request a session can cause. So the gateway builds one only where the
  sandbox seals the package tree it imports from against a session's agent, by
  the sandbox's own classification (`sandbox_tiers.install_root_targets_for`,
  read by `mcp_listing_gateway._package_tree_is_sealed`; no second rule): a
  packaged install (a wheel, the desktop bundle), on every system. An editable
  or from-source checkout is the developer's working copy and stays writable to
  the agent, so there the gateway answers "build locally" before any listing
  code runs and the server starts as it does on main. The classification is the
  install kind and does not read the sandbox setting: with `agent.sandbox` off
  nothing confines the agent, a packaged install is still answered a list and a
  source checkout still is not. An answer that cannot be had counts as not
  sealed. The stamp below is not extended to bytecode, and no seal is added.
- **A list is relayed only where it is the server's own.** The gateway answers
  a reason instead of a list (`{"listing": {"local": ...}}`), and the server
  then builds both answers itself in the order it always started in, when: the
  gateway has not read its code stamp yet (it is read once, by a startup hook
  in a worker thread, `mcp_listing_gateway.startup_stamp`: nothing is read when
  the route module is imported or before the listener accepts requests, and it
  is read at start and not at first use because a later stamp would vouch for
  what is on disk by then, not for the code the gateway loaded); the
  server finds other listing code on disk than the gateway found as it started
  (`code_stamp`, over the modules that build the lists and every module of the
  package those import by name, a set `test/test_mcp_listing_relay.py` derives
  from their import statements: a package replaced under a running gateway, or
  one of those modules edited by hand; not a hand edit one import deeper), or
  reads another
  data home or agents directory (`place_stamp`, device and inode); the platform
  is not the standalone composition (an overlay, an edition); a governance policy is installed or a profile is bound
  to the session; the policy's `exclude` or `include` is malformed. A private
  member's (a Bot's) session is answered like any other: the route has verified
  the caller is that session, and no listing builder reads a member's store. A server
  does not ask at all without a session key, a session token and a gateway port
  in its own environment (a pooled backend has no session of its own), or when
  it holds an enforced harness's pickup in place of the credential. A
  `tools/list` frame that carries a gateway-stamped caller is left for the
  loop. One description reads a value only the gateway process holds, the
  sub-agent cap in force; a list built for relay reads it as a tool server does
  (`mcp_listing_relay.as_a_tool_server`), so the sentence is the server's.
- **A session that is still starting.** A session's servers ask while the start
  that spawned them is waiting for them, so before the session is registered
  and before its policy read can name its agent (that read answers
  `404 agent not resolved`, and a server that builds its list then lists
  everything, audited). For a `listing` request alone the route reads the agent
  the start recorded (`SessionManager.starting_agent`, session.md) and answers
  the list only when that agent's policy withholds none of the server's tools,
  which is that same unfiltered list; no policy is answered, and one that
  withholds a tool is answered as "build locally". A plain policy read keeps
  its `404` in that window, so nothing a `tools/call` is judged by moves. A
  desktop agent chat alone is answered in full there, both reads: its policy adds
  tools (`desktop_tools`), its slot names no agent, and the agent the start recorded
  is the one it registers as. A
  relayed list at session start writes neither `tool_policy.agent_not_resolved`
  nor `tool_policy.unfiltered_listing`: the gateway read the policy and nothing
  went out unfiltered by default. A server that builds its own list writes both
  as before.
- **The wait is bounded, and a fallback is logged.** The server waits
  `RELAY_FETCH_TIMEOUT_SECS` (1.0 s per socket wait) on the gateway. A warm
  gateway answers in tens of milliseconds; a server that waited the whole bound
  starts as it always has, that much later, and logs a warning. Every other
  fallback logs one informational line with its reason
  (`mcp_listing_relay.report_outcome`).
- **One declaration per server.** A server declares itself as a `StdioServer`
  (`SERVER`) in a module that imports no handler: `mcp_core_tool_list`,
  `mcp_cron_tool_list`, `mcp_guide_tool_list`, `mcp_mate_tool_list`. It names the
  server, its tool-list builder and its loop options, and the server's `run`
  passes the same values to `run_mcp_stdio_loop` (`**SERVER.loop_options()`).
- **The entry answers, then loads.** `mcp_entry.slim_server` refuses a root run
  aimed at another account's data home, relays the gateway's answers when it has
  them (above; not for a server whose stderr is the gateway log), then runs
  every start-up step it always ran (the data home, logging, the platform boot,
  which fails closed), then calls `serve_before_handlers` for a server in
  `mcp_entry.EARLY_ANSWERS`, which answers what the relay did not and hands the
  loop the frames either of them read, and only then imports the server module.
  A gateway relays nothing on a platform that composes an overlay, so a server
  that fails closed on its platform still ends before it has answered. The early
  answers stop at the first frame they do not serve and leave it unanswered; the
  loop reads those frames before it reads stdin, so each frame is handled once,
  in the order it arrived. A `tools/call` that arrives while the handlers load
  waits in the pipe and is answered when they have. A client that stays silent
  after `initialize` holds the handler import back by at most
  `EARLY_FRAME_WAIT_SECS`.
  A server whose list was relayed runs none of those start-up steps yet. It
  holds the tree lock and reads on (`mcp_listing_relay.wait_for_a_request`)
  until a frame needs its handlers: it answers a `ping` itself, as the loop
  would, and carries each notification for the loop, at most
  `MAX_CARRIED_BEFORE_BOOT` (64) of them, after which it boots anyway. The
  first other frame, a malformed one included, is left unanswered last in the
  frames and the server boots as above, so a session's servers that are never
  called never load their configuration, platform or handlers. A client that
  ends its stream before it asks for anything boots nothing: the entry returns
  `mcp_entry._ended`, which exits cleanly.
  On Linux the wait runs in a fresh interpreter (`mcp_listing_relay.wait_lightly`):
  the server `exec`s its own command line again (`sys.orig_argv`), keeping its
  pid, pipes, command line, tree lock and inherited signal ignores, with
  `KIROCREW_MCP_LIGHT_WAIT` naming what it has done and its own pid. The
  package's `__init__` sees it before any other import and waits there
  (`mcp_light_wait.run_from_package`), holding only `os`, `sys` and `json`
  (about 11 MB, against about 28.5 MB for the process that relayed). It answers
  a `ping` and carries a notification only when the whole frame is in stdin's
  buffer and plainly one of the two; any other frame stays unread there. Then the
  start-up runs as it was launched, and `relay_before_boot` finds the attempt
  already made (`mcp_listing_relay.resume_after_light_wait`) and waits as above.
  It does not `exec` off Linux (Windows reads stdin through a pump thread, and
  macOS is not yet measured or tested; it waits in place there), for a
  request already read, for a launch other than `python -m kiro_crew` or the
  `kirocrew` script, or when stdin's buffer holds a byte; the server then waits
  in place. Because the command line is the declared launch, readers of
  `/proc/<pid>/cmdline` (the MCP page's footprint, the ACP liveness oracle) still
  find the server. `test/test_mcp_light_wait.py`.
  On Linux the relay itself runs earlier still, from the package's `__init__`
  right after the light-wait check (`mcp_relay_first.run`), for a `python -m
  kiro_crew mcp-<name>` or `kirocrew mcp-<name>` launch that carries a session,
  its token and a gateway port, is not root, holds no pickup and does not write
  to the gateway log. It reads the credential `read_local_secret(port,
  "127.0.0.1")` reads, asks with the same stamps over `http.client`, answers
  `initialize` and `tools/list` with the bytes the entry's relay writes, in the
  client's framing, then hands `mcp_light_wait` the same state, with `listed`
  saying whether it answered `tools/list`, and `exec`s as above (or waits in
  place when stdin's buffer holds a byte). So `asyncio`, the platform facade
  and the CLI entry are not imported before the two answers: about 80 ms of a
  server's 160 ms start. Anything it is not sure of returns before stdin is
  read, and the entry starts as described above. `test/test_mcp_relay_first.py`.
  The entry's relay waits `RELAY_FRAME_WAIT_SECS` (5 s) for `tools/list` after
  `initialize`: the KAS engine asks only once its one thread is free, which took
  up to 643 ms on an idle host.
  On KAS, Crew's own servers start in array order four at a time, and the two
  with the longest lists (`kirocrew-dashboard`, `kirocrew-core`) go last
  (`kas_agents_session_hoist._STARTED_LAST`): the engine builds a wrapper per
  tool on that thread as each server connects, and started first they held the
  other servers' starts and `tools/list` behind it.
- **A handler that cannot load ends the process, as before.** The import runs
  where it always ran, so a missing dependency still heals and retries
  (`_bootstrap._load_healing`; the retry answers nothing twice), and any other
  failure still prints its reason on stderr and exits non-zero. The difference
  is when: the client already holds the tool list, so it sees a server that
  listed its tools and then closed its pipe, which an MCP client reports as a
  server that stopped, the same state as a server that crashed mid-session.
  A server that booted on a waiting request answers that request first: a
  final boot failure (a platform that fails closed, a handler that cannot
  import) answers each waiting request with a `-32603` error naming the server
  (`mcp_entry._refuse_waiting_requests`). The first missing module is not
  final: it is left to the console script's heal, and the healed boot hands
  the same request to the loop, which answers it once
  (`RelayedFrames.missing_module_seen`; `test/test_mcp_relay_lazy_boot.py`).
  Known limit: where no heal follows (`python -m kiro_crew`, a wheel install,
  a heal whose pip run fails), that first missing module ends the process with
  the request unanswered, not with `-32603`. The client sees the stream end, as
  it does when the same server fails at start.
  The discovery probe, which `kirocrew doctor` and the dashboard's server list
  run, does not stop at the list for these servers: it asks for one more answer
  (above, "stdio servers"), so such a server probes as an error with its
  reason, never as `ok` (`test/test_mcp_probe_past_listing.py`).
- **What a listing may import is bounded.** `test/test_mcp_listing_import_budget.py`
  runs each server's real entry in a fresh interpreter, feeds it the two
  requests, and holds the modules loaded at that moment to a named denylist
  (the HTTP and cloud stacks, the agent client, the CLI, the sandbox, the
  gateway manager, the conversation store, `mcp_core`, `kiro_crew.subagent`)
  and to a count of package modules per server.

A descriptor builder therefore imports nothing a tool call needs and a listing
does not. Two kinds of name need care:

- **A name a test patches on a module that loads handlers** (`mcp_core`, a
  domain's handler module, `mcp_tools.spawn`) is read with
  `mcp_tools.catalog.loaded_binding(module, name, owner)`: from that module
  once it is loaded, and until then from the module that defines the name. The
  two are one object unless a test patched it, so the original path stays the
  patch seam.
- **The two live values in the spawn descriptions** (the sub-agent ceiling, and
  the agents the calling parent may spawn) are read through
  `kiro_crew.subagent_standalone`, which reaches the two `subagent_parts` owners
  that work before `kiro_crew.subagent` is loaded (subagent.md, Composition),
  and through `execution_context.read_session_execution`, which reads the
  session's record without loading the conversation store when the store is
  not loaded (`history_metadata_line`).

### A `kirocrew-dashboard` tool is one row

`kirocrew-dashboard` is built on `mcp_tools.table.ToolTable`: each tool is one
`Tool` row in `mcp_dashboard.TABLE` carrying its descriptor, its identity
(`"strict"` for the session-control verbs, `"attribution"` otherwise), the
dashboard routes it may reach (`"METHOD /api/path/{id}"`), and its `_run_<tool>`
body. `TABLE.list()` answers `tools/list`; `TABLE.call(name, args, ctx)` is one
`tools/call` frame: argument validation against `MCP_DASHBOARD_SCHEMAS` and the SEL
invocation record (`call_tool_with_logging`), the unknown-tool reply, the strict
gate for a `"strict"` row, a second validation pass (a second sanitize pass can
still compose a string the first exposed), then the body.

A body reaches the gateway only through `ctx.client`, the `DashboardClient` port in
`mcp_tools/dashboard_client.py`. `LoopbackDashboardClient` is production: each verb
is the matching `mcp_core` helper, read at call time. `InMemoryDashboardClient`
answers from a route table and records every request; it is what the dashboard
tool tests drive. Both raise `DashboardError` for a reply carrying a truthy `error`,
and the client the table hands a body refuses, before sending, any route its row
did not declare. The caller is a port too: `ctx.caller` is `GatewayCaller`
(`mcp_core`'s resolvers) in production and a fixed `Caller.strict(key)` /
`Caller.unverified(...)` in tests.

A new dashboard tool is one entry in `mcp_dashboard_tool_list._LISTINGS`, one more row
in the family function it belongs to
(`_folder_tools`, `_tag_tools`, `_board_tools`, `_session_tools`), a body taking
`(args, ctx)`, and its validation schema in `MCP_DASHBOARD_SCHEMAS`.
`test_mcp_tool_registry.py` holds the rows to those three, and
`test_mcp_call_site_auth_coverage.py` checks every declared route against the
internal allowlists.

Each tool's name, description and argument schema live in `mcp_dashboard_tool_list`,
in the order `tools/list` advertises them, with the server's `SERVER` declaration; a
row takes its three from there by name (`listed`). That module imports no handler, so
the server lists before `mcp_dashboard` loads and the gateway can relay its list. It is
not a facade owner.

`mcp_dashboard.py` keeps the folder, tag and board rows, `TABLE` with its strict gate
and `SESSION_CONTROL_TOOLS`, and the stdio entry point (`_call_tool`,
`run_mcp_server`). It is a mirror facade (`kiro_crew._facade_mirror`) over flat
sibling owners, and binds every name they define, so each still reads and patches as
`mcp_dashboard.<name>`. New code goes to the owner of its responsibility:

| Owner | Owns |
|---|---|
| `mcp_dashboard_folder_tree` | the folder tree as the sidebar draws it: the sort-mode read, the order and name keys, sibling and render order, the free order slot, human paths, and each group's pinned-first session order |
| `mcp_dashboard_references` | resolving a folder, session, tag or board-column reference to an id, and `_get_rows`, the list read those resolve against |
| `mcp_dashboard_caller_scope` | what a caller may see or shape: `_caller_app_scope`, `_visible_chat_slots`, `_refuse_tree_shaping_if_unverifiable`, the caller's own slot, the `channel:` board-write refusal, `_is_messaging_caller`, `SERVER_NAME` |
| `mcp_dashboard_session_tools` | `_session_tools`, the session-control rows (the board's `session_move_to_column` row is in `_board_tools`) |
| `mcp_dashboard_session_runs` | the body behind each `_session_tools` row, and the folder filing `session_create`, `session_fork` and `session_revive` share |
| `mcp_dashboard_folder_runs` | every `_run_chat_folder_*` body |
| `mcp_dashboard_tag_runs` | the tag, pin, pin-move, board-column and move-to-column bodies, and the tag and board renderers |

External servers a user may install (a Slack server, anything else) are ordinary
user-added servers: they live in one of the scope files and are merged into the
agent config at render time. They are not managed, so a `mcp_server_alias`
normalization pass rewrites slash-containing keys to kiro-safe aliases: kiro-cli
splits an agent `@server` reference on `/`, so a slash-containing key is
mis-parsed as `@server/tool` and exposes none of the server's tools.

**Browsing has one core MCP entry point.** The `browser` tool forwards one
operation through the gateway's Browser Harness supervisor to the agent's own
browser, and re-checks `capabilities.browse` governance on every call: a denial
refuses outright and never falls back to another driver. It accepts public
HTTP(S) navigation only, plus the operator-listed
`dashboard.browser_local_origins` and a local `host:port` the owner named in that
chat; `type` refuses a password field; while the
person has taken the live card over, an op is held until they hand the browser
back and then runs, and returns `user_in_control` only after
`browser_harness.budgets.HOLD_TIMEOUT_S` (10 minutes) with the person still in
control.
See [browser](../system-specs/modules/browser.md).

### find_ui and the UI location index

`find_ui(query, lang?, surface?)` (or `find_ui(area, lang?, offset?)`, see
[Browsing an area](#browsing-an-area)) on `kirocrew-guide` answers "where is X in the
dashboard?" from `src/kiro_crew/docs/ui-index.generated.json` plus, when the
dashboard bundle is built, its auto tier `static/dist/ui-index.auto.json`, and
nothing else (`kiro_crew/ui_index.py`). Like `search_docs` it is dispatched
before the session lookup, takes every location it returns from packaged files
(cached per mtime and size of both, one entry, build data only), and never
contacts the gateway or opens a path a caller names: `lang` and `surface` are
validated tags, and an unknown surface is refused. A refused `lang` names the shape
it takes (a 2-3 letter code with at most one more part), the shape the catalogue's
`lang` description states. Apart from the installed
apps' display names, read only for a question that acts on one named app (see
"A named app" below), it never loads config or reads user state. The search
itself says what this build draws, not what the user's screen shows. Two bounded asks of the gateway add to it: which
language the user's dashboard renders, so labels match the screen (see "Labels
in the dashboard's language" below), and, for a search's curated results, a
`live` field (see "Live observation" below). Both need the strictly resolved
session key; without one, or without a fresh answer within 1.5 s, the labels
stay in `lang` and every result carries
`live: {status: "not_observed"}` and `availability: "not_observed"`.
A placement in the app shell (the top bar's Search Everywhere trigger) has no
route or parent path: find_ui returns `on_every_page: true` for it and keeps it
under any `surface` filter.

**A named app.** A question that does something to one app it names
(`uninstall <app>`, `卸载 <app> 这个应用`) is searched as that action on an app:
the name leaves the search, and the app comes back as `named_item`, which the
guide's choose-the-app step outlines (`"pick"` in its `ui.show` params).
`named_item` is the app's own display name whichever of its names the question
used: the record's `displayName` for an installed app, the manifest's for a
packaged one. The app's Library card carries that name, as its name or as its
alias (`guidePickAlias`), in every locale, so a zh-CN question still binds the
card an English tab draws. Only beside an app action word (uninstall, remove,
delete, disable, enable, install, update, reinstall, and their zh-CN words) is a
name taken out, so `open <app>` is still searched as words. The names, longest first, are the names an `app.json` gives
its app, `displayName` and each locale's `l10n.<locale>.displayName` (the name
the dashboard shows a reader in that locale), of the packaged built-in manifests
(`apps/builtins/*/app.json`) and of the apps installed on this host, read on
each such question through the listing the Apps page and the App Store use
(`apps.manager.list_apps`), so an app that ships from its own repository is
found by name once it is installed. A name shorter than three characters (two
for a CJK name) is too likely to be an ordinary word and is not matched. An
installed app whose manifest cannot be read has no name in that listing and is
skipped; a listing that fails names no installed app and the search goes on. An installed
app's name never takes words the index already answers to: when the name asked
alone finds a location, a core page or control keeps them, and the question is
searched as words. A packaged built-in's name is taken out whatever the index
holds. No location comes from this read, and matching stays local and literal: no
gateway, network or model call.

`kiro_crew/ui_index.py` keeps the tool's surface -- `find_ui`, `browse_ui` and its
areas, the guide bindings `authoritative_find` and `planned_find`, and
`setting_labels` -- and is a mirror facade (`kiro_crew._facade_mirror`) over three
sibling owners, so every other name still reads and patches as `ui_index.<name>`.
New work goes to the owner of its responsibility: `ui_index_match.py` (the shared
constants, the question vocabulary and the matcher), `ui_index_load.py` (reading,
validating, merging and caching the packaged index) and `ui_index_records.py` (one
location's answer record: labels, requirements, guide and find references). The
owners sit beside the facade because `INDEX_PATH` and `AUTO_INDEX_PATH` resolve from
their module's own directory.

The index is generated by `website/scripts/gen-ui-index.mjs`
(`npm run gen:ui`) from registries the dashboard already renders, never a
parallel route table. Its logic is `scripts/lib/ui-index.mjs`, the one import
path, which assembles the index and re-exports its three owners' public
names: `ui-index-source.mjs` reads dashboard source (render-site markers and
their labels, literal lists, the route table, interactive candidates),
`ui-index-auto.mjs` maps files to pages and decides each auto site's id and
guide policy, and `ui-index-guide.mjs` compiles the `ui.show` guide plans. New logic
goes to the owner of its responsibility, and no owner imports `ui-index.mjs`.
The inputs:

- pages: `src/surfaces/surfaceData.ts` (the data half of every built-in surface,
  spread by `builtins.tsx`) and `commandPalette/providers/pagesData.ts` (Search
  Everywhere's extra pages). `hiddenFromNav`, `appOnly`, `pinnable` and
  `previewFlag` survive as `entry_kind` and `requires`;
- tabs: the Settings tab list (`SettingsPage.tsx` `buildTabs`), the Settings
  sub-pages (`railItems` in the Chat, Display and Notifications panels, Security's
  `SECTION_LABEL_KEY`, the channel list), the Customize tabs and the Developer
  page's tabs (`DeveloperPage.tsx` `buildTabs`, as `tab.developer.<key>` at
  `/developer?tab=<key>`), read by a bounded
  AST adapter that accepts only literal key/label objects;
- settings: every entry of the committed settings extraction
  (`settingsRegistry.gen.ts` joined by stable id to
  `settings-registry.generated.json`, whose route `buildAgentRegistry` built), so
  the index cannot describe a different set of controls than settings search.
  The generator first runs the same extraction in memory
  (`scripts/settingsExtract.ts` over `src/pages/settings/*.tsx`) and refuses
  when it does not reproduce both committed files byte for byte, so a renamed
  Settings label fails `--check` rather than riding along in a stale registry;
  the panel sources and the manual/route/type modules are digested too;
- registered controls: a `{...uiLocation('<id>')}` marker at the render site plus
  one entry in its area file, `src/uiLocations/areas/<area>.ts`, aggregated by
  `src/uiLocations/descriptors.ts` (see below);
- pages from packaged app manifests: every `ui.pages[]` entry of each
  `src/kiro_crew/apps/builtins/*/app.json`, read by `scripts/lib/ui-index-apps.mjs`
  (data only: no app is named in generator or index code). Each becomes a
  generated page `apppage.<manifest name>.<route slug>`. Its label is the catalog
  key the rail renders for a built-in app's page (`APP_MANIFEST_KEY`'s
  `apps.<camelCaseId>.manifest.page_label`, first page only) when the English
  catalog holds the manifest's own words there, else a `literal:` label; the
  app's `displayName` is `app` on the record (and, through its `display_name`
  key the same way, an alias when it differs from the page label), and a rail
  entry that requires `app_enabled`. A page whose route a core page
  already has is left to that page. Its route must not match a core route: it is
  served by the `/:builtinApp/*` arm. These are packaged files read at BUILD time,
  so find_ui still reads only the generated index. Apps a user installs at
  runtime are not packaged and so their pages are not indexed (a follow-up);
  only their names are known, see "A named app" above. A manifest edit that
  changes an indexed page leaves the committed index stale, which `--check`
  reports; `test/test_find_ui_app_pages.py` also compares the committed index
  against the manifests, so a backend-only PR catches it too.

Every emitted route is checked against the router itself: the `<Route path>`
table in `src/App.tsx`, read by a bounded AST adapter (`collectRouteTable`) that
records each route's pattern, its catch-alls (`*`, a leading parameter such as
`/:builtinApp/*`) and, when the element only redirects (`<Navigate to>`
directly, or a same-file component that renders nothing else), the static target.
A route must match a non-catch-all, non-redirect route (most static segments
win, as the router ranks them), or be an `appOnly` surface served by the
built-in-app arm (as an `appOnly` surface or a packaged app manifest's page);
anything else, including an empty route, is an error. A
Search Everywhere extra page whose route only redirects (`/mc-agents`, `/tasks`,
`/instances`) is never returned as a destination: `LEGACY_PAGE_CANONICAL` in
`descriptors.ts` names the location the redirect lands on, by explicit tab where
the bare target would restore a remembered tab (`/mc-agents` -> Customize >
Bots at `?tab=crews`), and the page's title becomes an `alias_keys` entry
of that location, which keeps its own route and prerequisites (Tasks keeps the
Task Runner page's `app_enabled`). The generator refuses a redirecting page with
no mapping, a mapping whose location is not where the redirect lands, and a
mapping for a page that no longer redirects.

Labels are every shipped catalog (no `en-XA`; English is `en.json` under
`en.manual.json`), referenced keys only, deduplicated per locale; a product name
such as a channel brand is stored as a `literal:` key. A placeholder other than
`{{productName}}` in an alias or caution value (the top-bar search button's
`{{shortcut}}` alias) is stored without it, so find_ui searches the words around
it; a location's own label that interpolates is still refused. A location stores
`label_key`, never copy. Placements are alternatives, each with the full
`parent_ids` chain, a canonical `route`, `entry_kind` and structured `requires`
(`viewport`, `shown_by` another location, `preview_flag` with the Settings
control that enables it from `PREVIEW_FLAG_ENABLERS`, and `condition` ids). The
condition ids and reveal states are one pure-data table,
`src/uiLocations/conditions.ts`, which the descriptor types import and the
generator copies into the index as `conditions` / `reveal_states` (id ->
description). A `shown_by` with `when` is a conditional reveal: the step applies
only while that state holds (Older Sessions needs Show sessions sidebar only
while the sidebar is collapsed; with no open sessions it is forced open and the
toggle is not drawn). find_ui returns it with `when`, `only_if` (the
description), `otherwise: "already visible; skip this step"`, and the revealing
control's own non-viewport requirements as nested `requires` (the toggle's
`has_open_sessions` and `full_dashboard`), taken from its placement for the same
viewport. A condition is returned with its `description`. Registered placements
are resolved whole and in dependency order, whatever order the descriptors are
declared in: a child picks the parent placement on its surface whose viewport
does not conflict with its own, inherits that placement's chain, route and
requirements, and must name `parentPlacement` when two compatible parent
placements differ. A page's on/off switch (`page_switched_on`, `page_turned_on`)
is the one requirement a child does not inherit, in this index or the auto tier: it
decides only the rail row and the Search Everywhere result, and the route opens either way. The committed file does not carry its own `input_digest`
or per-kind counts: both changed on almost every UI edit, so two PRs on
different pages conflicted on the same lines. The reader computes the digest
as sha256 of the file's text (`parse_index_text` in `ui_index_load.py`), the
same value the generator stamps on the auto tier; the counts are printed by the
generator and the `--report`. The digest is over the committed index's own
content (never a clock or a git hash), so an edit to an
input that changes nothing in the index, such as a label no location uses, leaves
the committed file byte-identical and does not stale it. `npm run gen:ui -- --check` regenerates in memory and
byte-compares the COMMITTED index (generated and curated tiers only; the auto
tier below is never compared); it runs in `frontend-ratchets` and as the first step
of `npm run build`, the build every packaging path (`make frontend`,
`build-wheel.yml`) runs. Only a release build and a PR that made a fresh base
stale fail on it; everywhere else a stale index warns. See "The find_ui index
is strict only where the PR caused it, and at release" in
`docs/ci/ci-and-reviews.md`. Pass `--report <file>` for a coverage report: which
file holds which tier, core control coverage (curated + auto), registered
controls, unregistered interactive candidates with their resolved label keys,
unresolved candidates per file, and missing translations.

Each location is searched by its labels, its `alias_keys` and its curated
search terms (`terms: {locale: [...]}`, the words a newcomer uses: "old chats"
and "历史对话" for Older Sessions, "dark mode" for the Mode setting). A term
hit reports `match: "search_term"`. Matching is NFKC + casefold; space-separated
scripts match whole phrases first, then label token coverage, and CJK scripts
match whole phrases only (with a bigram-coverage tier that requires three
quarters of the label), never single characters. Every candidate must also
cover the question: question words (English, plus the form's own language for
the other space-separated locales; whole question phrases such as 在哪里 for
CJK) are dropped from both sides, and the content left must overlap by at least
0.6 (token Jaccard; CJK character share). Words the location's ancestors explain
leave the question first: the labels of every `parent_ids` entry (in the
searched locale, else English) are context, so "voice model" is Settings > Voice
> Model and "chat model" is Settings > Chat > Model, while "model" alone stays
`ambiguous`. Context only helps coverage, never the score: a location must still
match by its own label or term, and every question word no ancestor explains must
still be explained by it ("chat about dinner" is `no_match`). So one shared word
is not an answer:
"where are my old chats" does not return Settings > Chat, and "where are my
keys" is `no_match` rather than three API-key settings. Ancestors can reorder
target matches but never create one, and anything under the score floor or the
coverage floor is dropped, so a weak hit never comes back alone as `ok`. Ties
sort by id, set `ambiguous`, and carry `tied` (how many leading results share the
top score). Statuses: `ok`; `no_match` (not in this build's index, which is not
"the feature does not exist"); `unavailable` (missing, unreadable, over 4 MiB,
unknown-schema or structurally invalid index, or a best match too large for the
cap). The index is validated whole at load: every location needs a nonempty id
(unique), a label key present in English (or `literal:`), nonempty placements
whose routes are absolute, whose `parent_ids` and `shown_by`/`preview_flag`
locations all exist, and whose `when` names a known reveal state; catalogs,
conditions and reveal states must map strings to strings. Any failure answers
`unavailable` for every query, never an exception or a partial answer. At most 8
results within 6 KiB of complete JSON records; dropped records set `truncated`;
when not even one fits, the answer is a fixed, metadata-free `unavailable` that
fits any cap of at least its own size. A setting carries
`setting_id`, and `guide_ref: {action_id: "settings.show", params}` only when
`guide_catalog.guidable_settings()` admits it. A registered control's own
`guide` binding is validated against the page's guide registry
(`resolveGuideAction` in `guide/guideActions.ts`) at generation, and again
against `guide_catalog.validate_actions` (action, params and guidable settings)
before find_ui hands it out; a refused binding is omitted. A curated location
with a `guide_plan` and no binding of its own carries
`guide_ref: {action_id: "ui.show", params: {location_id}}`, again only when
`guide_catalog.validate_actions` accepts it. Every location carries a
`guide_policy`: `point`; `caution` (a destructive control a guide may point at
with a warning; the result says `caution: true`); `search-only` (find_ui answers
with it, no guide is offered); or `deny` (a control of the agent's own ceiling,
never guided). A curated one is `caution` when `GUIDE_CAUTION_IDS` lists it,
`search-only` when it opts out, `deny` when `GUIDE_DENY_IDS` lists it or a
placement sits under a `TRUST_ROOT_PARENTS` tab, else `point`; only a `point`
or `caution` location ever gets a `guide_ref`. An auto result with a guidable
policy carries the same `ui.show` ref (`tier: auto` stays on the result); a
denied one carries none. A result with no `guide_ref` (a search-only auto
control, a curated one without a plan, a generated tab) carries
`find_ref: {action_id: "ui.find", params: {route, label, role, location_id?, opener?, caution?}}`
instead (`ui_index._find_ref`): its own label in the dashboard's language, its
first placement's route (none for the shell), the role its kind implies and,
for a control `guide_catalog.ui_find_location_ids` lists, its location id, plus,
when that placement is a `menu` entry under another listed control, that
control as `opener` (the notifications bell for Mark all as read, the
Bots header "+" for its New Bot item), as
`guide_catalog.ui_find_opener` gives it: never a control that removes
something (a `caution` policy or an English label `REMOVAL_LABEL_RE` matches,
`ui_find_cautions`) and never a trust-root control.
Never for a setting, a denied location, a page the rail has no entry for or a
list, nor for a description-labelled location other than the few opted in by
`ui_index._DESCRIBED_FINDS` (the model chip, the goal/monitor button), which
are named by their first alias ("Model") and matched by id; the approval-mode
picker is described too and stays out, and only when `guide_catalog.ui_find_params_ok` accepts it (no trust-root
page, a route the index knows, no ceiling-widening label). `next` names it for
`guide_start` when no result has a `guide_ref`. Both refs are `{action_id, params?}`
while a `guide_start` action is `{id, params?, note?}` and the catalog refuses any
other key, so `find_ui`'s description tells the agent to pass a ref as
`{id: its action_id, params: its params}`, never unchanged. A search hit grants no guide or change
authority. An agent offers a `caution: true` guide only when the user asked for
that very action, and says what it removes and that it cannot be undone.

#### Guide plans

`gen:ui` gives a registered location a `guide_plan` (`guidePlanFor` in
`scripts/lib/ui-index-guide.mjs`), deny by default: only a curated location (its
render-site marker proven), whose every placement requires only `viewport`,
`shown_by`, `preview_flag` and the conditions described below, whose
placements each take at most 7 steps (six pointing steps plus a preview gate;
`GUIDE_MAX_STEPS`; placements may differ in length), with one placement per viewport, and which
is not denied. `GUIDE_CAUTION_IDS` lists the destructive or data-replacing
controls (Bot delete, app uninstall, backup import, notification
clear-all, schedule delete and cancel-run, stop monitor, sessions clean-up): each is planned
like any other, and its last step carries `caution: true`. `GUIDE_DENY_IDS`
lists the registered controls of the agent's own ceiling (the composer's
approval-mode picker and the Bot Permissions button today; the
Security, Computer Use and Secrets tabs are refused whole by
`TRUST_ROOT_PARENTS`, the tabs `settings.show` refuses too). The script fails
when either list names an id that is not registered, or one id is on both; a
descriptor opts out with `guide: false` (search-only). A location
with its own `guide` binding, a description-labelled location and every
generated location (settings use `settings.show`) get no plan. A plan is
`{version: 2, label_key, placements: [{id, route, viewport?, steps}]}`: the
placement id is its viewport or `any`, and each step is `{id, location,
label_key, when?, scope?, requires?, caution?}` with `id` = `<placement id>:<location>`,
unique in the plan. The steps are each registered ancestor's reveal steps, the
ancestor itself (a menu button, a sub-tab), the location's own reveal steps,
then the location; a reveal control must sit on the same route (or the shell)
with one placement for that viewport. `route` is `null` for shell chrome.

Every step but the last names the reveal SCOPE it opens, compiled by
`compileRevealScopes`: a `shown_by` with `when: <state>` uses the scope declared
for that state in `UI_REVEAL_SCOPES` (`uiLocations/conditions.ts`, one per
reveal state, e.g. `chat.sessions-sidebar` for `sessions_sidebar_collapsed`); a
`shown_by` without `when` is `reveal:<revealer>`; a registered parent opens
`tab:<id>` when its children are reached as a tab, `menu:<id>` when any is a
menu entry, else `open:<id>` (a sheet, a panel). The index lists them under
`reveal_scopes` (`{kind, revealer, state?}`). The generator refuses a reveal
state used with no declared scope, a declared id with a colon, two scopes for
one state, one state revealed by two different controls, a parent reached both
as a tab and as a container, a cycle through a `shown_by` (parent-only loops are
the existing parent-cycle error), and a placement needing two viewports or two
opposite conditions (`UI_CONDITION_OPPOSITES`). A reveal control's OWN runtime
conditions (the sessions sidebar toggle needs `has_open_sessions` and
`full_dashboard`) travel with its step as `requires`, when every one is in the
closed `UI_RUNTIME_PREDICATES` vocabulary (one browser evaluator each in
`guide/guidePredicates.ts`; the index lists them as `runtime_predicates`); a
condition outside it leaves the location search-only (no plan, no `guide_ref`).
The target's own runtime predicates still deny a plan unless an earlier step
carries them, a select step comes before it, or it is a page fact its page
reports whenever it is mounted (`PAGE_FACT_PREDICATES` in the generator:
`has_crewmates`, and `phone_connect_available`, which the shell reports from
the same flag that draws Connect your phone); such a predicate travels on the
last step and an unmet one is that step's blocker. `mouse_input` (reported by
the chat box: the "+" menu is drawn for a mouse, while on touch the paperclip
opens the file picker directly) is what lets the "+" menu and its items, Reference
a file among them, be planned behind the open session. A predicate the owner of
the target's opener reports (`OPENER_FACT_PREDICATES` in the generator, mirrored
by `UI_OPENER_FACT_PREDICATES` in `conditions.ts`: `goal_loop_running` and
`monitor_running`, both reported by the goal and monitor button's popover owner)
moves onto the opener's step instead, and the tab does not point at an opener
whose such predicate is unmet: Pause and Stop monitor are planned behind the
goal button, and with nothing running the guide's blocker says so before the
panel is opened.

Selection and gate conditions become steps of their own, outermost first
(after the page): one `gate` step per gate the path needs, then one `select`
step per selection, then the reveal and menu steps, then the location. A gate
is a condition in `UI_GATES` (`terminal_enabled` with no setting to name,
`topbar_search_shown` turned on by `general.show-search-in-the-top-bar`) or a
preview flag, compiled to `preview_flag:<flag>` with the enabler from
`PREVIEW_FLAG_ENABLERS`; its step is `{id, kind: "gate", gate, setting_id?}`
and points at nothing. A selection is a condition in `UI_SELECTION_SCOPES`
(`session_open` at `sessions.list`, `crewmate_selected` at
`members.roster-list`, `job_open` and `one_job_checked` at `schedule.job-list`,
`crewmate_editor_open` at `agents.crew-list`, `app_tile_menu_open` at
`apps.library.app-list`, `artifact_open` at `artifacts.list`, each a registered
`kind: list` picker that `find_ui` search never ranks); its step is `{id,
kind: "select", location: <picker>, label_key, selection, entity,
requires?}`, after the picker's own reveal steps. The index lists both
vocabularies as `guide_selections` and `guide_gates`; the generator refuses a
gate on an unknown setting, a picker that is not registered, and a condition
in two vocabularies. A location drawn at every width whose path differs by
viewport (the session picker is in the sidebar on a desktop, the drawer on a
phone) is planned once per viewport. Step ids are `<placement>:<key>`, the key
(`gate:<id>`, `select:<id>`, a location id) being the same in every placement. The same plans are written to
`website/src/uiLocations/guidePlans.gen.ts`, together with `GUIDE_BUILD_DIGEST`,
`GUIDE_OBSERVABLE_IDS` (the curated ids), `GUIDE_REVEAL_SCOPES` and its key
type `GuideRevealScopeId` (the only ids a scope owner may report); the index
carries the same digest as `build_digest` (`guideBuildDigest`: SHA-256 over the
curated ids, the scopes and every plan), and `gen:ui -- --check` compares both
files.

#### Live observation

`find_ui` asks `POST /api/guide/agent/observe {targets: [...]}` (strict-internal,
same caller checks as the other `/api/guide/agent/*` routes) for the curated ids
among its results. The gateway (`dashboard/guide_observe.py`) validates them
against `guide_catalog.ui_build_manifest()` (curated ids only, at most 16; an
unknown id is `400 unknown_target`), adds the reveal scopes those ids' plans
name (at most 8) and the runtime predicates their steps carry (at most 8), and
picks ONE tab: the running guide's owner tab, else the
tab that sent the slot's latest chat message (the owner's `POST /api/chat`
carries `X-Guide-Tab`), else none (`not_observed`, `no_tab`). The sender is
recorded when that request arrives, before the busy-slot check, so a message
queued behind a running turn (a scheduled run's, say) is drained later
with the same tab and `X-UI-Lang` the idle path would have had. It sends an
owner-only `guide_observe` frame `{request_id, tab_id, targets, scopes,
predicates}` and waits at most 1.2 s for that tab's `POST /api/guide/observe`
(owner-only, like every browser guide route) carrying exactly `{tab_id,
request_id, build_digest, document_epoch, sequence, targets: [{id, status}],
scopes: [{id, state}], predicates: [{id, state}]}`: the asked ids each once,
`status` one of `pointable`, `offscreen`, `hidden`, `unmounted`, `disabled`,
`ambiguous`, `unknown`; a scope `state` `open`, `closed` or `unknown` (no owner
mounted); a predicate `state` `met`, `unmet` or `unknown` (no reporter
mounted; an id the bundle has no evaluator for is `unmet`). Any other field or
value refuses the reply whole, so no page text can cross. A reply
from another tab, for an ended request, with a changed `document_epoch` or a
non-rising `sequence` is refused (409); a reply whose `build_digest` differs is
answered `not_observed` with `build_mismatch`. A request with no answer in time
is `not_observed` with `stale_tab`, and when it was the guide's owner tab the
guide's `reason` becomes `stale_tab` (no revision bump; its next heartbeat clears
it). Requests, senders and tab sequences live in memory, bounded and expiring;
an answer is returned once and never stored. Replies from several tabs are never
merged.

When the answer is observed, `find_ui` also gives a result a `blocker` from the
reported facts alone, outermost first: `gate_off` with `gate` and `setting_id`
(`null` when no setting turns it on) for a gate on the plan that is `unmet`;
`needs_selection` with `selection` for an unmet selection; `predicate_unmet`
with `predicates` (another predicate on the location's plan is `unmet`); else,
for a `hidden` or `unmounted` control, `hidden_in_scope` with `scopes` (a scope
on its plan is `closed`); `unknown` is never a blocker and a `pointable` or
`offscreen` control has none. Selections and gates travel in the observation's
`predicates` (the manifest's `predicates` is the union of `runtime_predicates`,
`guide_selections` and `guide_gates`), so a tab says only whether one entity is
picked, never which. A result with no fresh answer carries `blocker: {kind:
"not_observed", reason?}`.

#### Reveal scope owners and the guide's live checks

A scope owner is `<GuideRevealScope id open>` (`guide/GuideRevealScope.tsx`),
placed OUTSIDE the conditional it controls so it reports `closed` while the
contents are unmounted; the scope chain reaches portalled children through
React context. The shared primitives own one through an optional prop:
`DropdownMenu guideScope`, `Popover guideScope` (controlled or not) and
`TabsContent guideScope` (selected = open); there is no shared disclosure
primitive in `components/ui`, so a disclosure's owner is the shared
`useGuideDisclosureScope(locationId, open)` at its call site, reporting the
`open:<id>` scope the generator compiles for every registered `kind:
disclosure` (Older Sessions in `ChatSidebar`). A container that IS its own owner
reports through `useGuideRevealScope(id, open)`.
Wired today: the sessions sidebar and drawer (`SessionsSidebarChrome`), the chat side panel
(`ChatPage`), the message box (`composer.box`, `ChatInput`), the navigation
rail (`shell.nav-rail`, `RailBrandToggle`), the docked terminal panel
(`shell.terminal-panel`, `BottomTerminalPanel`), the phone menu
(`menu:shell.mobile-menu`, `appShell`), the Bot roster on a wide screen and on
a phone (`members.roster`, `members.roster-phone`, `MembersPage`), the
Bot's profile card (`members.profile`, `MembersPage`, the scope of the
header pill that reveals its Permissions row, `members.permissions`), the
Bot's side panel (`members.panel`, `MembersPage`, the scope of the header
opener that reveals its Dashboard tab, `members.dashboard-tab`), `menu:`
scopes of the sessions list and create menus, the artifacts add menu, the
terminal and side-panel menus, the Bots add menu and switcher, App Store
sources, the composer add menu, the notifications sheet, the Connections
MCP tab (`open:connections.mcp-servers-tab`), and Knowledge's Sources view
(`open:knowledge.sources-tab`, `KnowledgePage`). A scope with no owner mounted reads
`unknown` and a step on it keeps its `reach` fallback (a later target on
screen). A reporter of a runtime predicate is `useGuidePredicate(id, value)`
(the chat page's `pageEnvironment` reports both sessions-toggle predicates,
`appShell` reports `not_on_sessions_page` and `phone_connect_available`,
`SchedulePage` reports `schedule_list_view` and `has_schedules`, `MembersPage`
`has_crewmates` and `crewmate_panel_not_docked`, `KiroCrewAgentsPage` the three
crewmate pane predicates, `ChatInput` `mouse_input`, `ContextShelf`
`no_response_running`, `SessionAutomationPopover` `goal_loop_running` and
`monitor_running`). While a step's target is
absent and one of its predicates is unmet, the guide shows a blocker naming
what is needed instead of pointing, reports `target_missing` with detail
`predicate_unmet` after the 1.5 s settle (the guide's `reason` becomes
`predicate_unmet`), and recovers only once the predicates hold and the target
is drawn.

A gate's reporter is `useGuideGate(id, on)` (`appShell` reports
`terminal_enabled` and `topbar_search_shown`); a preview flag is read from
storage. A gate step that is on is observed at once; off, the guide shows the
gate's line ("Turn on “<setting>” in Settings first…"), points at nothing, and after the settle reports
`target_missing` with detail `gate_off`; the guide's `reason` becomes `gate_off`
and its public record carries `blocker: {kind: "gate_off", gate, setting_id}`
from the record's own plan (`step_meta`). It recovers (`target_found`) only once
the gate is on. A selection's reporter is `useGuideSelection(id, {selected,
available, name?})` in the page owning the picker (the chat page's
`pageEnvironment`, `MembersPage`, `SchedulePage`, `KiroCrewAgentsPage`, the
apps `LibraryPage`, `ArtifactsPage`): two booleans reported, plus the picked
entity's name kept in the tab (the same string its row is registered with by
`guidePick(name)`) to bind a `pick` and name the entity in the confirm line;
which entity never reaches the gateway. A select step points at its
picker and is observed ONLY when the page reports `selected`, never because a
later control is drawn. A pick already made at the step's first report passes
the step at once, unless a later step of the same action carries `caution`
(today `schedule.delete`, whose job pick precedes Delete): then the step is
held (`useGuideStepTracker`'s `onPreselected`) and the panel says "This job is
already open. Pick a different one in the list, or press Next to go on with
it" under a line naming the job actually open (or, with the list folded away, points at nothing and says Next goes on
with it), and only Next reports `observed`; with `available` false it shows "There's no <entity>
yet", never points at a create control, and reports `selection_empty` (reason
`needs_selection`, `blocker: {kind: "needs_selection", selection}`). The
gateway accepts either detail only from a step whose plan entry is that kind
(`400 invalid_detail` otherwise). The agent is told one thing about it: on
`gate_off`, propose the `setting_id` with `propose_change` (`settings.show`
when it is not writable); the guide never flips a setting.

When the owning tab's viewport class changes mid-guide, it asks `POST
/api/guide/replan {guide_id, tab_id, revision, action_index, placement}`
(owner-only, revision-checked, once per guide revision and placement) to walk
the current `ui.show` action by the new viewport's placement. The gateway
(`GuideStore.replan`) allows it only at a step boundary both placements share:
the steps already walked are the same keys in the new placement, which also has
a step at the current index; it then records the new placement's step ids,
keeps the index, returns a missing guide to `active` and sets reason
`replanned`. Anything else is `409 replan_not_at_boundary` and nothing moves,
so the guide shows its target missing as before. Nothing here ever opens,
clicks, selects or enables anything. With `lang` the requested locale and English are searched; with
none, English plus whole-phrase matches in every shipped locale, and labels are
returned in English with `locale_source: "fallback"`.

#### Labels in the dashboard's language

`lang` is the language of the QUESTION; the labels follow the language the
user's dashboard tab renders, which can differ (a Chinese question on an
English dashboard must be answered with the English labels the screen shows).
Every `POST /api/chat` from the owner's tab carries `X-UI-Lang` (the SPA's
`activeLocale()`, beside `X-Guide-Tab`), and the gateway keeps it per slot, in
memory, for the sender TTL, only when `context.normalize_ui_language_tag`
admits it as a shipped catalog (`ObservationHub.note_ui_lang`; a send without
the header keeps the last value). The tag comes from
`GET /api/guide/agent/language` (strict-internal, the same caller checks;
`{ui_lang, source}`, `source` `tab`, else `setting` from the configured
`dashboard.language`, else `unknown` with `ui_lang: ""`;
`handlers/guide.caller_ui_locale`, with a 1 s budget), which a browse asks
before it lists; a search reads it from the answer of its one live observation
instead, and asks the route only when no observation was made. The tag is
passed as `label_lang` to `ui_index.browse_ui`, and a search is made again with
it, except when the tag reads the question and writes the labels in the locales
the first search used (`ui_index.relabel`): that answer is kept with only its
locale fields changed, since a second search would score and record the same
locations. Either way the question is then read in
its own locale, the dashboard's and English, and every label and path is in the
dashboard's locale with `locale_source: "dashboard"` and a `prose_note` saying
to quote labels unchanged and translate only the condition prose. A refusal,
no identity, an unknown language or a timeout leaves the labels in `lang`, as
before. `find_setting` rows get the same treatment on the gateway side
(`change_cards.localize_setting_rows`, through `ui_index.setting_labels`): a
setting the index holds carries its on-screen `label`, its Settings `path` and
`label_locale`; any other row keeps its registry label.

#### Browsing an area

Search recall, not coverage, is what a novice question usually misses on: in a
100-question demand corpus (EN and zh-CN, ten areas) most misses targeted a
location the index already had, under words the question did not use. So
`find_ui` has a second mode on the same tool, chosen over a separate tool to
keep the surface at one where-is tool with one grant: pass `area` instead
of `query` (both or neither is an error; `surface` is search-only, `offset`
browse-only) and it lists every entry of that area, `browse_ui` in
`ui_index.py`. The area vocabulary is `ui_index.AREAS`, stable ids over the
index's own structure, also listed in the tool description: `sessions`,
`composer`, `crewmates`, `schedule`, `artifacts`, `apps`, `connections`,
`customize`, `notifications`, `shell`, `settings`, `developer`. A location is in
an area when it is one of the area's anchor locations, when a placement's path
runs through one, or when it matches the area's id prefixes or surface; areas
may overlap, and `sessions` excludes `composer`. `settings` is split: its listing
names one `settings.<tab>` sub-area per Settings tab (`sub_areas`, with the
localized tab label and a count) and lists only what no sub-area holds. An area
may name `related` areas (Sessions and Composer; Settings and Customize; Connections and Settings,
whose Agent Harness tab holds the model provider sign-in and whose Kiro account
tab holds the Kiro sign-in; Shell and Sessions, whose chat
side panel holds the built-in browser).

Each entry is compact: `id`, `label` (or `description` for a live-data label),
`path` as one `A > B > C` string, `tier`, `states` (when > label) for a flipping
label, `on_every_page` for the shell, `ways` when there are several placements,
and `needs`, the first placement's prerequisites as short English phrases
(`desktop only`, `after <label> if <state>`, `preview: <label>`, a condition id);
`find_ui` with an entry's id as `query` returns the full ones. Proven entries
come first in path order, auto entries after them, and an auto entry whose label
is one word in the response locale is left out (as find_ui never answers with
one) and counted in `omitted_one_word_auto`. The listing obeys the same 6 KiB cap
as a search: whole entries per page, and when more remain `truncated: true` with
`next_offset` to pass back as `offset`, so an area is paged, never cut; a cap that
cannot hold one entry is the fixed `unavailable` answer. It has find_ui's
security posture: packaged files only, no gateway, config or caller identity, and
the area id is a validated shape (an unknown well-formed id is told the
vocabulary; a malformed one is refused without being echoed).

`test/test_find_ui_browse.py` carries the demand corpus verbatim, maps each
intended task to its location id, and pins recall@area (the location is in the
listing of the area the row names, or a `related` one for the three named
`RELATED_ONLY` exceptions), lists the tasks with no indexed location as coverage
gaps (one today: an app's settings, since an app's detail page draws only a
read-only Configuration card and an app's own settings live on its own page), keeps the
ten out-of-scope negatives `no_match`, and checks every area's pages in EN and
zh-CN fit the cap and list each member once.

#### The auto tier is built, not committed

Beyond pages, tabs, settings (`tier: "generated"`) and registered controls
(`tier: "curated"`), find_ui knows `tier: "auto"` entries: unregistered controls
whose one static label key and pages the generator proves from the module graph.
That graph counts only the imports that can draw their module
(`resolveReexports`, `drawingEdges` in `scripts/lib/ui-index-auto.mjs`): a
barrel's named re-exports are followed by the names a file imports from it, so
a page that takes one tab from `./overview` does not draw the others it lists
(a name an `export *` may forward counts every star module, never for
`default`); a lazy
`import('./x').then(m => m.Name)` takes only the names it reads off `m`; and
an import of only a helper or constant from a `.ts` module draws none of the
components that module imports (a `.tsx` module, a component name, a lazy or
namespace binding and a bare import still draw). The known limit is a component
a `.ts` loader helper imports and a page renders (`terminalSessions.ts` loading
`CliPanel`): that control gets no page and is left out, which never sends a guide
to the wrong place. `src/uiLocations/autoGuide.test.ts` checks the real
tree with the TypeScript compiler's own name resolution: every guidable auto
placement's route (or, for the shell, what `main.tsx` and App.tsx outside its
routes reach) must reach the site's file.

A guide walks only to a place shown on arrival. On a page with tab panels each
file gets the one tab that alone reaches it, for a shared control too
(`placeOn`); a file two tabs reach, or none, has no proven place. A component
used only inside content that opens later (a closed container, an entry of a
keyed panel map such as `MemoryPageShell`'s `panels`) hides everything it
draws (`shownOnArrival`). Reaching a file is not reaching every component in
it, so a site is walked to only when its file exports one component
(`exportedComponent`) and an import that takes it (or the whole module) is on
the path; a page that takes `StatusBadge` from `InstancesPanel.tsx` does not
draw `InstancesPanel`. A page whose tab host the map cannot resolve proves no
place. Such a site stays searchable with its page, and is search-only. The
rule is cautious on purpose: every `TabsContent` counts as closed, so a
control on a default tab (Discover's Featured) loses its guide too.
A file drawn by one page's route and no other (an app or an unindexed route
aside) is that page's (or, when proven, one tab's); a file only the app shell
draws (the rail, the top bar, shell dialogs) is `surface_id: "shell"` with no
route and no path, returned `on_every_page: true` like a registered shell
control; a file several indexed pages draw (or a page and the shell) is a
SHARED control, `auto:shared:<label key>`, with one placement under each of
those pages in page-id order (the shell's, when it draws it too, last). Where on the page they sit and what must be true
for them to show is unknown, so each carries `conditions_unknown: true` and no
search terms, and the agent relays them hedged. A control's label is its first
label attribute (`aria-label`, `title`, `label`) or its text; an icon-only control
(no text of its own, only elements or an icon-picking call) whose first attribute
is dynamic but a later one is one static key (`aria-label={copyOutcome(...)}`
beside `title={t('copy')}`) is labelled by that key.

Every new static-label button changes this tier, so it is not in the committed
index: committing it made any frontend PR that added a button stale
`gen:ui --check`. `npm run build` starts with
`node scripts/gen-ui-index.mjs --check --warn-if-stale --auto-out
node_modules/.cache/kc-ui-auto/ui-index.auto.json --sites-out
node_modules/.cache/kc-ui-auto/sites.json`, and the ui-auto-stamp Vite plugin
emits that artifact into the vite output (see "Auto locations a guide may
point at"), so the shipped tier is the one the stamps were cut from. It then ships
wherever the dashboard bundle does, because every packaging path copies the whole
`website/dist` tree to `src/kiro_crew/static/dist`: `make frontend`, the
`build.yml`/`build-wheel.yml`/`ci.yml`/`docker-smoke.yml`/`nightly.yml`/
`gui-user-test.yml` staging steps, `install.sh`/`setup.sh`/`minimal_install.sh`,
`packaging/build-desktop.sh` (both desktop targets), `frontend.py`'s staged swap,
pod provisioning, and the dev symlink `ensure_dev_dist_symlink` makes to
`website/dist`. The wheel carries it through `BuildWithFrontend` (setup.py copies
`static/dist`) and the sdist through `recursive-include src/kiro_crew/static *`;
the Docker image installs that wheel. `ui-index.auto.json` is gitignored
everywhere, and `--auto-out` refuses `src/kiro_crew/docs/`.

The artifact (`buildAutoArtifact` in `scripts/lib/ui-index.mjs`) holds only the
auto locations and the labels they use, plus `base_input_digest`, the
`input_digest` of the committed index it hangs off (sha256 of that file's text,
computed by the reader since the file does not carry it), and the build-time core
coverage numbers. The committed index's digest no longer carries anything the
auto tier derived. `ui_index_load.py` merges the artifact at load only after checking
all of it: schema, `artifact: "auto"`, `base_input_digest` equal to the
committed index's, the same locales, only `tier: auto` entries (each validated
like any location, `conditions_unknown: true` and no terms), new ids whose paths
run through committed pages and tabs (or are empty: a shell-only control), and labels that never redefine a committed
key. If the file is missing (a source checkout with no frontend build), unreadable,
malformed or built against a different index, only the auto tier is unavailable.
The committed tiers answer as usual, and every response says `auto_tier:
"unavailable"` with an `auto_tier_reason`. With the tier loaded it says
`auto_tier: "available"` and `coverage` adds its scope. A committed index that
itself carries `tier: auto` entries is refused whole (`unavailable`), so the tier
never has two sources.

A search term that is one content word once question words are dropped ("get an
app" is {app}) answers only when the whole term is in the question: matched by
word coverage, "app settings" ({app}) came back as Discover > Install.

An auto entry answers only when its whole label is in the question and explains
all of it (question words and its page's words aside), only when no generated or
curated location matches at all (curated always wins), never as the sole-control
answer to "<verb> button", and never with a label that is one word in the
locale it matched in. A label is one word when it folds to one token ("Back",
"Name", "Save"; "Sign-in" and "Re-run" are two) or, in CJK, when it is at most
two characters (返回, 名称, 名前), the length of one common word. Those are
look-alike controls on many pages, and an auto entry has no terms and no place
to tell them apart. So "back" and "name" are `no_match`, while "copy redirect
URI", "download tailscale", "下载 Tailscale" and "show pairing code" still
answer from the auto tier. The rule leaves generated and curated locations
alone.

Coverage is still computed at build time: the generator's summary and
`--report` print core control coverage as (curated + auto) / interactive
elements in core sources, and the artifact records the same numbers. Python
goldens never read a built dashboard: `test/test_find_ui_auto.py` pins the
loader on synthetic file pairs, and runs the real generator with `--out` and
`--auto-out` into `tmp_path` when node and `website/node_modules` are present
(otherwise those tests skip). The backend CI lanes have neither, so CI's
`frontend-ratchets` job, which has both, runs exactly those two tests after
`gen:ui --check`, with `KIROCREW_UI_GENERATOR_REQUIRED=1` turning the skip into a
failure. The other `test_find_ui*.py` files point
`AUTO_INDEX_PATH` at a missing file, so they test the committed tiers whatever
the checkout's build holds.

#### Auto locations a guide may point at

An auto location is `search-only` by default. The generator (`buildAutoLocations`)
gives each auto candidate a render-site id from ONE pure function,
`autoSiteIds`: `auto:<page|tab|shell|shared>:<file stem>:<label key>`, with `:2`,
`:3` for later sites under one parent that would share it (ordered by file and
position, so the ids depend only on the tree, never on scan order). Search
grouping stays as before (one location per parent and English label, id
`auto:<parent>:<label key>`); a location remembers every site it groups.
`autoSitePolicy` then decides per site. `deny` is the agent's own ceiling only:
a site or location in `GUIDE_DENY_IDS` (which may name `auto:` ids; the script
fails on one this tree does not have), a site under a `TRUST_ROOT_PARENTS` tab
(Security, Computer Use, Secrets: the tabs `settings.show` refuses too;
Instances, the user's own Remote Crew setup, is an ordinary tab), or a site in a file one of those tabs' panels reaches, whoever else draws
it (`trustRootFileSet`, from the full import graph as written: the narrowed graph that places controls could drop an edge, and a dropped edge here would lose a deny). A site is guidable only when drawn by a
REVIEWED PRIMITIVE (`AUDITED_PRIMITIVES`: `Btn`, `SendBtn`, `IconButton`,
`Toggle` from `src/components/ui.tsx`, `TabsTrigger` from
`src/components/ui/tabs.tsx`, `DropdownMenuItem` from
`src/components/ui/dropdown-menu.tsx`, each imported under that name and each
forwarding a stamped `data-ui-auto` to the element pointed at, pinned by
`guide/autoTargets.test.tsx`), with no prop spread, outside every closed
container (a menu, popover, dialog, sheet, disclosure, tab panel, or one entry
of a keyed map of content handed to a component, such as `MemoryPageShell`'s
`panels={{ settings: … }}`, which shows only the entry its own tab picks; so a
menu item stays search-only until its menu is registered, and a control in a
page's inner tab until it is registered under that tab, as
`memory.summarize-now` is under `memory.settings-tab`) and with a well-formed id. A
guidable site is `caution` only when it removes something: an English label
`CAUTION_LABEL_RE` matches (delete, remove, uninstall, erase, reset, wipe,
purge, destroy, clear all / data / history / ...), or a site or location in
`GUIDE_CAUTION_IDS`. A `danger` style alone does not make it `caution`: a
danger-styled control that removes nothing (Sign out, Deny, Deploy anyway,
Clear selection) is a plain `point`, since the caution line says what it
deletes is gone for good. It is `search-only` when its label only trips the
ceiling-label lint (`SENSITIVE_LABEL_RE`: approve, grant, trust, allow, autopilot, yolo; listed
in the `--report`, it never promotes anything), else `point`.
Everything else is `search-only`. A location is guidable only when it groups
exactly one site, that site is guidable, and none of its placements has a
prerequisite; it has one placement, or, for a shared control, one per page; deny
on any site wins. Only a guidable location gets a plan, single-step and in the
build-time artifact only: `{version: 2, label_key, placements: [{id: "any",
route, steps: [{id: "any:<location id>", location: <site id>, label_key,
caution?}]}]}` (`route` null for the shell). A shared control's plan has one
placement per page, ids `pa`, `pb`, ..., every one pointing at the same site;
the page claims the placement of the route the person is on when it is one of
them (the shell's when the shell draws it too), else the first, never re-plans
it on a viewport change, and points only when exactly one instance of the site
is visible there (otherwise `ambiguous`, as for any target). The artifact also
carries `base_build_digest` (the committed index's `build_digest`) and its own
`build_digest` over that and every auto plan (`autoBuildDigest`), and counts
`auto_point`, `auto_caution`, `auto_search_only` and `auto_denied` in its
`coverage`.

The marker: `npm run build` runs the generator first with
`--auto-out node_modules/.cache/kc-ui-auto/ui-index.auto.json --sites-out
node_modules/.cache/kc-ui-auto/sites.json`. Every other build that loads the
plugin writes its own first too: `npm run analyze`, `npm run bench:render:build`,
the bundle-size build in CI and the pre-push gate, and
`scripts/capture-overview-builtin-suppression.mjs` run `npm run gen:ui:auto`,
which writes the same two files and sends the index to a scratch file beside
them, never the committed one, and the i18n render gate
(`scripts/check-i18n-render.mjs`) writes one for each tree it builds. `sites.json`
(`autoStampManifest`) lists, per source file, the sha256 of the exact text the
generator scanned and, per guidable site, the offset right after its tag name,
the end of its opening tag, its tag and its site id. The `kirocrew-ui-auto-stamp`
Vite plugin (`scripts/lib/ui-auto-stamp.mjs`, `enforce: 'pre'`, before JSX is
compiled) inserts `data-ui-auto="<site id>"` there, on the dev server too. It
never parses a file or derives an id: it checks the hash (a changed file fails
a build and is left unstamped on the dev server), checks that the tag ends at
the offset, and skips an opening tag that already carries `data-ui-location`
or `uiLocation(` (curated wins). It defines `__UI_AUTO_BUILD_DIGEST__` (the
manifest's digest, the artifact's) and emits the artifact into the build output
as `ui-index.auto.json`, refusing one whose digest differs from the manifest's.
Nothing strips the attribute in production. Under Vitest the plugin does
nothing, so the bundle's auto digest (`uiLocations/autoBuild.ts`) is empty and
every auto guide is refused.

In the browser, a `{kind: 'location'}` target whose id is an auto site id
resolves to an element registered as that curated location OR as that auto
site; a curated id never resolves to an auto registration. A reviewed
primitive (`Btn`, `SendBtn`, `IconButton`, `Toggle`, `TabsTrigger`,
`DropdownMenuItem`) registers the element it draws under the `data-ui-auto`
prop it was handed (`autoSiteRef`), so the site id comes from the stamped
source, never from the page. The live registry keeps the exactly-one rule
(`uiLocationCopies`, `soleShown`) for both, but the guide points an auto site's
step at its first visible copy, one inside the viewport first (`firstShown`,
`repeated` on the target): one render site is drawn once per list row, and any
row shows the control. A destructive (`caution`) step keeps the exactly-one
rule, so the person is never shown another row's delete. `resolveUiShow` walks an auto location's plan only from the
guide record's `auto_plan`, only when the record's `build_digest` equals the
bundle's auto digest (else `build_mismatch`), and only when every placement
is one pointing step at the same site id (several placements only for an
`auto:shared:` id; `guide_catalog._auto_plan_site` applies the same rule). The
live registry reports an auto site's status when the bundle was stamped. The
observe channel accepts an auto location id only when the auto tier made it
guidable (`UiBuildManifest.auto_sites`); the gateway asks the tab for its site id and
names the answer back by location id. find_ui's live hint covers those ids too.

#### The trusted target registry

Every resolver a guide uses (the live registry, `findUiLocation`,
`findOpenerLocation`, `findGuideAnchor`, the pick helpers, `resolveStepTarget`'s
ownership check, `findByName`'s identity of a match, `findTargetPolicy`'s
identity check, recovery and the outline and arrow placement that follow from
them) reads only `uiLocations/targetRegistry.ts`, never the DOM attributes.
The registry maps `kind` and id to the elements React mounted through a
registering helper: `uiLocation(id)` (`location`), a reviewed primitive's
`data-ui-auto` prop (`auto`), `guideTarget(id)` for a shared primitive's row
(`target`), `guideAnchor(name)` (`anchor`), `guidePick(name)` (a picker item),
`guidePickOf(name)` (a container that belongs to one item, such as a tile's
portalled menu), `guidePickControl(kind)` (an item's own pick control),
`guidePickAlias(name)` (an item's other name) and `guideConfirm()` (a removal's
final control). Each helper returns the debug attribute and a callback ref
owned by that one mounted use: the ref remembers the element it attached to,
and its `ref(null)` removes exactly the entry it added, whether or not the
element is still in the document, so a conditional spread React drops while
it keeps the node takes its registration with it. With the element's own ref
the callback is the same every render (keyed on that ref), so a callback ref
that sets state on its node hears only real attaches; without one it is fresh
per render, and React detaches the old and attaches the new in one commit.
Readers also filter on `isConnected`. The generator refuses two registering
spreads on one element (each carries a `ref`, so only the last would hold) and
a registering spread beside an explicit `ref`: one helper's ref goes in as the
other's own argument (`uiLocation(id, guideAnchor(name).ref)`). The test-side
proof `unregisteredMarkers()` checks every identity kind, and a test that
unmounts calls it before the unmount. An element that only carries the
attribute strings (an SVG artifact, a markdown reply, a file preview) is never
registered and so never counted, outlined or treated as an owner, whether or
not the `data-guide-untrusted` container mark and the sanitizer's marker strip
also reach it; those two stay as defence in depth.

#### Pointing at a control by its name

`ui.find {route?, label, role?, container?, location_id?, opener?, caution?}` points at a control the
index has no plan for, by the name the page gives it. The gateway
(`guide_catalog._validate_ui_find`) accepts a `route` only when the committed
index or its auto tier places a control there (as written, or that route's bare
pathname; `ui_find_routes`), never a trust-root page (`TRUST_ROOT_ROUTES`:
Security, Computer Use, Secrets; `sensitive_page`); no route means the page the
person is on. `label` and `container` are agent text under the same rules as a
note (plain text, 80 characters); a label `CEILING_LABEL_RE` matches (approve,
grant, trust, allow, autopilot, yolo) is `sensitive_label`, and one `REMOVAL_LABEL_RE` matches
always carries `caution`. `role` is one of `FIND_ROLES`. `location_id` is
accepted only when `ui_find_location_ids` lists it: a control of the committed
index (curated or generated, not the auto tier) that is not a page, list,
setting, denied location or part of the trust-root tabs (`unknown_location`
otherwise). `opener` is never the caller's choice: it is the target's indexed
opener (`ui_find_opener`), set from `location_id` whether or not the caller
passed one, and a caller value that is not exactly that id (another control,
one that removes something, a trust-root control, or any opener without a
`location_id`) is `unknown_location`. A `container` that is a number (`#2`,
`2`) is `invalid_params`: a number names a match only in the list the person
saw, so several matches are picked in the panel. The action has two fixed
`ui` steps, `open` and `show`.

Before `guide_start` sends a `ui.find`, `mcp_guide` sets its label from the
index (`ui_index.authoritative_find`): with a `location_id`, a label that is
not one of that location's own (label, alias or state keys, in any shipped
language) becomes its label in the dashboard's language; without one, a label
no indexed control carries is looked up with `find_ui`, and the best result's
`find_ref` replaces the params (the agent's `container` kept) only when it is
on the route the agent named, or the agent named none (a match drawn on every
page keeps the agent's route); a match on another page leaves the agent's
params as they were, for the catalog to judge. Any agent `opener` is replaced
by the indexed one, or dropped. The tool result's
`next` then tells the agent to name the control exactly as the guide does, so the
reply quotes "Add Job" and never a name of its own such as "New schedule".

In the tab (`guide/findByName.ts`), `searchByName` looks over the visible
interactive elements outside the guide's own layer (never a box under 2px, the
visually-hidden pattern of a file input), filtered by role (a switch matches a
checkbox, any menu item kind a menu item; a role that matches nothing is
dropped, since the page does not always draw a control as the kind the index
knows it by: a Settings sub-page is a list option, a side-panel tab a plain
button, a panel toggle a pressed button): an exact accessible name,
then one equal once case, spacing and punctuation are folded. A name that only
contains the label is never the control ("Remove" is not "Report a problem —
secrets removed"), and with `location_id` a control carrying another
registered id is never a name match. Of several matches, a section title (a
heading, or a control drawn in one) gives way to one that is not, and for a
`tab` role or a `settings.*` location the one inside the page's navigation
(`nav`, `navigation`, `tablist`, `listbox`) wins over a field or control of
the same name in the section it opens. Without `location_id`, a single match
in the main navigation wins over same-named controls outside every navigation
region (the Bots rail row over the Bots page's switcher chip, which is also
named "Bots"), so a tour of the rail never asks the person to pick; a rail
entry and another navigation entry of the same name (a Customize tab) stay
ambiguous. With `location_id`, a visible
control carrying that id is the match before any name is compared, whatever
its label reads in the page's current state (the top bar's Search reads "Open
command bar" while the Command Bar is on): `data-ui-location` on the control,
or on a wrapper holding exactly one, or `data-guide-target` (`guide/trustRoot.ts`)
for a row a shared primitive builds from its props, such as a Settings
sub-page row (`SettingsSubNav` `guideTargetPrefix`, `settings.sub.<tab>.<key>`),
whose name also carries its status line. With no such control on the page the
name search runs as without it. `container` narrows several
matches to those whose surroundings carry that name; a number (`#2`) never
narrows. One match is `found`,
several `ambiguous`, none `none`.

What the match is, is decided on the matched element, never on the agent's
words (`guide/findTargetPolicy.ts`). `isTrustRootTarget` makes the search
`sensitive` when the page is a trust-root route (whether or not the action
named a route), when the element sits in a region marked
`data-guide-trust-root` (the Security, Computer Use and Secrets panels
wherever Settings renders, a chat approval card and its trust menu, the
approval-mode picker, a `Modal` opened with `guideTrustRoot` such as the app
and project trust dialogs and the Security panel's confirms), when its
registered location or auto site belongs to those tabs,
when it is a settings row `isSensitiveSetting` refuses, or when its English
name or any catalog key it renders from names a ceiling word (approve, grant,
trust, allow, autopilot, yolo). The marker crosses portals: a trust-root region provides
`GuideTrustRootProvider` (`guide/trustRoot.ts`; `GuideTrustRootRegion` is the
marker and provider in one), and every shared primitive that portals its
content (`DropdownMenu`, `Popover`, `Dialog`, `Select` and `ContextMenu`
content, `Modal`, `InfoTip`, `InstantTip`) re-emits `data-guide-trust-root` on
that content while inside one, so a trust menu rendered at the body is as
refused as the card that opened it. A name rendered from a catalog value with
`{{...}}` parts or self-closing tags (`<mono/>`) resolves to that value's key
when it carries all of the value's static text in order from start to end
(markup and spacing ignored, at least two static characters), so a Chinese
信任npm test names `components.trustDropdown.trust_this_command`. A sensitive
match is never pointed at, resolved or reported as found: the gateway hears
`none` and `detail` `not_found`, and the panel says it is a security control.
`isCautionTarget` adds the caution line (and the confirm-aware finish) to a
found control marked `data-guide-caution` (`guideCaution`, for a destructive
control whose name is built at run time, such as "Delete {{name}}"), whose
location the index marks `caution` (`GUIDE_CAUTION_LOCATIONS` in
`guidePlans.gen.ts`), or whose catalog key, from its location, its auto site
id or the active catalog's entry for its name, names a removal; keys are the
same in every language, so a control labelled 删除 carries it as Delete does.
The gateway's `REMOVAL_LABEL_RE` caution on the label still applies on top.

The `open` step passes at once when the control is visible. Otherwise, with
an `opener` that is on screen, and whose element is neither a trust-root
control nor one that removes something (`isSafeOpenerTarget`, judged again on
the element each time the step resolves; the tab also refuses such an opener
id outright), it points at that
control with "Open the highlighted control: … is inside" and passes once the
person opened it and the control shows; nothing is probed or opened for them.
Without one it points at the container the probe found the control in; the `show` step points at the
control and its panel quotes the control's own accessible name. When the step
starts and the control is neither visible, ambiguous nor sensitive,
`useFindProbe` runs `probeForName` once. It opens only containers a shared
primitive registered in `guide/probeRegistry.ts`, each with a paired
open / restore driving the primitive's own state; no click, key or other
event is dispatched. `DropdownMenu` and `Popover` register an instance that is
uncontrolled with no `onOpenChange`, or whose caller passes `guideProbe`
(`guideProbe={false}` keeps any out); `Tabs` registers only a rail declared
`guideProbe="local"`, so a tab whose selection lives in the address is never
selected. Hand-rolled menus, disclosure buttons, `<details>`, destructive
confirm toggles and the composer's Sketch entry are not registered and are
never opened: when nothing registered holds the control, the panel asks the
person to open the menu or section it is in, and the step resumes once it is
on screen. Each registered container is opened, searched, and its own newly
registered containers searched one level further, then restored, with scroll
positions put back; never one inside the guide's layer or a trust-root
region, and never on a trust-root page. Focus is never moved: while the probe
holds a `DropdownMenu` or `Popover` open (`useProbeHold`), its content skips
the open and close autofocus and is dismissed by no focus or press outside it,
a probed menu is non-modal, and restoring focuses nothing, so no field blurs
(a blur can save a setting) and no other open layer closes. The person's next
press, key or wheel outside the guide's layer ends that hold before the
primitive hears the input. It stops at the first hit,
after 12 containers, at depth 2, after 1.5 seconds, when the address changed,
or when its `AbortSignal` aborts (the step changed, the page moved, the guide
ended), restoring what it opened. Pressing Cancel calls `abortProbes` at once,
before the gateway answers, and the probe stays off while the cancel is in
flight (`cancelling`, `busy`); Next and Done abort it the same way. The press
also locks the guide synchronously until the cancel settles: `report` sends
nothing (no progress, recovery or selection), the step tracker is off, and no
heartbeat or re-plan goes out. A report already in flight lands first, then
the cancel is sent at the revision it left; a 409 re-reads the guide and
retries the cancel at the new revision (`GUIDE_CLOSE_ATTEMPTS`), never
resuming the guide in between. A re-read that keeps the old revision changes
nothing on screen, so a timer retries at `GUIDE_CLOSE_DEADLINE_MS` anyway, and
the last refused attempt gives the buttons back. A real
pointer-down, key or wheel outside the guide's panel stops it and nothing is
restored, so the probe never overrides what the person just did; such input
is heard from the moment the step starts, so input during the settle wait
means no probe at all, and none starts while the person's focus is in a field
they type into. Both leave the verdict `none`, and the panel asks the person
to open the container. While it runs, no `find` target
resolves. The verdict (`findState`) is the container path to point at, with a
`count` when the container holds several matches, or `ambiguous` / `none`,
which the step tracker reports as `target_missing` with `detail` `ambiguous` /
`not_found` after the short settle. Several matches, visible or inside a
container the person has just opened, are numbered in the panel by what
surrounds each; the person picks one there (`setFindPick`) or tells the agent
its number, and the person picks it in the panel; the agent never offers a
number as a `container`. The
candidates are kept in the tab for when they leave the screen. A pick is bound
to the control the person chose and to the whole set of matches as they were
(each match's name, role, surroundings, the section title above it and its
registered id, in order), never to its number or position: when the set
changes or the picked element is gone (a remount draws new elements, never
assumed to be the same entity), the pick is stale and the person is asked
again (`findNeedsPick`), even when a single match remains.

`find_ui` hands out a `find_ref` for a page too: a page the navigation rail
opens is named by its rail entry with no route, so the guide points at the rail
from wherever the person is; any other page carries its route.

Every progress report on a `ui.find` step carries `find`
(`guide_catalog.clean_find_report`: `result`, `count`, and for a found match
its `role` and, for a registered control, its `location_id` and `label_key`).
Page text never leaves the tab: the panel shows the found name, the containers
and the numbered alternatives (`distinguishingContexts`: each one's labelled
surroundings, else the section heading above it; two that read the same are
named by the heading above each, never by a bare number) to the person, and the
gateway hears none of them. The guide record keeps the latest `find`; `guide_status`
returns it, with reason `not_found` or `ambiguous_target` when the step is
missing. The order the results' `next` gives is: a `guide_ref`, else a `find_ref`, else `ui.find`
with a page and label from `find_ui` or `search_docs`; only after `not_found`
does it give the path in words, saying it was not on the screen.

#### Adding a UI location

An unregistered control with one static label needs nothing: the build-time
auto tier picks it up (under each page that draws its file), and adding it never
stales the committed index. Register a control (below) when it needs more than
a hedged "on page X there should be a Y": an exact place, prerequisites,
newcomer search terms, a one-word label, or one instance of a file a page draws
several times.

Two steps, and the generator fails on either one alone; then regenerate:

1. At the element the person sees, spread `{...uiLocation('<area>.<name>')}`
   (`src/uiLocations/uiLocation.ts`); a render module that has none yet also
   needs that import. One id names one render site. The spread carries the
   attribute AND a callback `ref` that registers the element in the trusted
   target registry (below), so an element that has a ref of its own passes it
   as the second argument, `uiLocation('<id>', ownRef)`; the generator refuses
   a `ref` attribute beside the spread and a bare `data-ui-location` attribute.
   A custom component that receives the spread must forward it, ref included,
   to the DOM node a person clicks (a forwarding component re-emits it with
   `forwardUiLocation(id, ...ownRefs)`), proven by a rendered test: `uiIndex.test.ts` scans every production marker and
   accepts an intrinsic element, or a component in its `FORWARDING_PROVEN`
   list (`Btn`, `SendBtn`, `DropdownMenuItem`, `Glass`, `HeaderControl`,
   `IconButton`, `Clickable`, `Link`, `NavItem`, `Row`, `AddMenuItem`,
   `SimpleSelect`, `SegmentedControl`, `CrewEditorNextRail`, `Tablist`,
   `SidePanel`, `Table`, `DropdownMenuSubTrigger`, `Item`,
   `NotificationClearButton`, `TipClickable` today),
   each with its own rendered forwarding test, whose `afterEach` fails on any
   `data-ui-location` in the document not registered under that same id
   (`unregisteredMarkers`, `src/test/guideTargets.ts`). `NavItem` (`shell/nav/navRow.tsx`) takes a fixed
   prop list and forwards only its typed `data-ui-location` prop (the one
   `uiLocation()` produces) to the row, pinned by
   `src/test/App.navItemUiLocation.test.tsx`; `SimpleSelect` likewise forwards
   only that prop, to its Radix trigger or (on touch) its native `<select>`.
   A component that draws one control per entry of a data array is the one
   place a marker goes inside an object instead: a `SegmentedControl` segment
   (or a `CrewEditorNextRail` / `Tablist` tab or a `SidePanel` leading tab,
   through their `segments` prop)
   is marked by spreading the marker into that entry,
   `{ key, label, ...uiLocation('<id>') }`, directly inside the array passed as
   `segments` (the generator's `SEGMENT_HOSTS`; anywhere else the spread is
   refused). The entry's `label` is the location's label, so `label` must be
   `text` (the default), and the component puts the attribute on that
   segment's radio. A site that renders such rows through a shared `.map`
   (the side panel's "+" menu) gives the one row it registers its own JSX
   branch, since a marker on the shared row would mark every row under a label
   read from data.
2. Add one entry to your area's file, `src/uiLocations/areas/<area>.ts` (its
   `LOCATIONS` table; `apps`, `artifacts`, `capabilities`, `chat`, `composer`,
   `members`, `notifications`, `schedule`, `sessions`, `settings`, `shell`
   today): `kind`, `placements` (`surface`, the `parent` location id, `entry`,
   optional `route`, `parentPlacement` and `requires`), optional `aliasKeys`,
   optional `terms` (newcomer words per shipped locale), optional opt-in
   `guide`, and `label` only when the label is not the element's own text
   (`{ from: 'attr', attr: 'aria-label' }`, a forwarded `label` prop), the
   site can render several keys (`key` picks one), or the label is runtime
   data (below). Types are in `src/uiLocations/types.ts`.

A control whose visible label is runtime data (the composer's model chip shows
the session's model name; the memory chip's text changes with the mode) uses
`label: { from: 'description', key: 'uiLocations.description.<name>', attr? }`.
The generator accepts it only where the site's text (or `attr`) really is
dynamic, refuses it where a static label exists, and requires the key in every
shipped locale (`npm run i18n:pseudo` regenerates en-XA; add a translator note
in `en.context.json`). The `uiLocations.description.` namespace belongs to
find_ui alone: no on-screen label or alias may use it, and nothing is ever
rendered from it. The index marks the location `label_kind: "description"`,
and find_ui returns `description` instead of `label`, so the agent describes the
control rather than quoting it. A description location is a leaf: it cannot be
a `parent` or a `shown_by` step, because those must be quotable.

Only if the location needs a condition or reveal state that `conditions.ts`
lacks, add that one entry there too (it is the single prerequisite
vocabulary). A new area is a new file in `areas/` plus one line in
`UI_LOCATION_AREAS` (`descriptors.ts`). The generator refuses an id two areas
declare, an area file the aggregator does not list and a listed area with no
file, so areas can be filled in parallel without touching a shared table. A
redirecting extra page is one `LEGACY_PAGE_CANONICAL` entry.

`entry` says how the person reaches the control from its parent: `rail`, `tab`,
`sidebar`, `menu`, `toolbar`, `header`, `content` (the page body itself, such as
an empty state) or `direct-link`. A control drawn in several states of one page
is one id per site, each qualified by the condition that draws it (Schedule's
`schedule.create-first` with `no_schedules`, `schedule.add-job` with
`has_schedules`). App-shell chrome drawn over every page (the top bar, the
phone menu) uses `surface: 'shell'` with no `route`; the index emits
`surface_id: "shell"` and `route: ""`, and find_ui returns `on_every_page:
true` instead of a route and keeps it under any `surface` filter. A shell
placement may name a `parent` only when that parent is itself a registered
shell location (the phone menu's Search row, `shell.menu-search`, under the
menu button `shell.mobile-menu`); it inherits that placement's path and
requirements exactly as a page child does, and `parentPlacement` picks among
several. A page location never hangs under shell chrome, nor shell chrome under
a page.

Pages, tabs and settings get search terms from `SEARCH_TERMS` in
`descriptors.ts`, keyed by the generated id (`page.schedule`, `settings.tab.secrets`,
`setting:display.mode`). Add a term when a newcomer's wording shares no phrase
with the label, and a locale only where its wording differs from English. The
generator refuses an unknown id, a registered id in `SEARCH_TERMS` (its terms
belong in the descriptor), an unknown locale, an empty list, a blank, repeated
or over-60-character term, more than 16 terms per locale, and a term that only
repeats a label already searched in that locale.

A setting's English words are the command palette's, in
`website/src/components/commandPalette/settingsKeywords.ts`: one list for both
searches, and `SEARCH_TERMS` refuses English for a `setting:` id (its other
locales stay there). Every setting needs an entry (`settingsKeywords.test.ts`).
The generator keeps a palette word as a find_ui term only when it has two or
more words, does not repeat this setting's label or an earlier spelling of the
same words, is not another location's English label or curated term, and is
not a run of whole words inside another location's English label or alias
that makes up at least 60% of that label's words ("bot token" on WeCom is left
out because "Discord bot token" contains it, so find_ui shows the tie; "amazon
polly" stays, since find_ui would not answer it with "AWS Profile (Amazon
Polly)"). A one-word entry is kept only when
`GUIDE_ONE_WORD_TERMS` in the same file names it for that setting (Theme keeps
"colors", "colours" and "appearance"); every word listed there must also be in
the setting's palette list. Such a word skips the word-run rule (Theme's
"colors" stays although "Sidebar Colors" contains it), and the other rules
still apply. So
give each setting at least one phrase that passes those rules;
`test_every_setting_has_english_search_words` fails when none survives.

Then run `npm run gen:ui` and commit the regenerated index. The label is read
from the site, never written in the descriptor: visible text minus nested
controls (a button or `role="button"` inside is skipped), or the named attribute;
a translate call, a resolvable `const`/`as const` map (the
`scripts/lib/i18n-key-resolve.mjs` resolver the key gate uses), or a literal.
A translate call is proven by the callee's own lexical binding, not its name:
`i18nT` (or an alias) imported from `i18n/t`, `t` (or an alias) imported from
`i18next` or destructured from `useTranslation()`, or `i18next.t`/`i18n.t` on an
imported object. A parameter or local that shadows the name (`.map(t => t(...))`)
and an unbound name are refused as dynamic. The key gate keeps its own,
file-level check.
The generator refuses, naming file and line: an id with no descriptor, a
descriptor with no site, an id marked twice, a non-literal id, a marker not spread
onto an element, a dynamic or interpolated label, several labels without
`label.key`, an unknown parent, surface, requirement, condition or reveal state, a parent
cycle, a parent with several different compatible placements and no
`parentPlacement`, an empty route or one not in the route table (or only a
redirect), a guide binding the guide registry refuses, a reserved prefix (`page.`, `tab.`, `settings.`, `setting:`), and a preview
flag without an enabler. Pick the next targets from the `--report` candidates.

Several area batches can work at once. Each batch edits only its own render-site
markers and its own `areas/<area>.ts`. `conditions.ts` has a single owner: the
conditions and reveal states the batches need are declared there before they
start, so no batch edits it. A batch validates its work without touching the
committed index:

```
npm run gen:ui -- --out "$KIROCREW_SCRATCH/ui-index.<area>.json"
UI_INDEX_FILE="$KIROCREW_SCRATCH/ui-index.<area>.json" npx vitest run src/uiLocations/uiIndex.test.ts
KIROCREW_UI_INDEX="$KIROCREW_SCRATCH/ui-index.<area>.json" pytest test/test_find_ui.py
```

`--out` runs every check and writes the index only to the named file; it refuses
the committed path and `--check`. The two variables are test seams that point
the goldens at that file; the find_ui tool itself never reads a path from
anywhere. A batch's own goldens go in new files,
`src/uiLocations/<area>.locations.test.ts` and `test/test_find_ui_<area>.py`
(never in `areas/`, where every `.ts` file is an area). They read the committed
index only, so every area's goldens are checked against the one index that
ships: the committed index is regenerated once, after the last batch lands,
followed by `npm run gen:ui -- --check` and every area's goldens together.

## What belongs in `kirocrew-core`, and what does not

`kirocrew-core` is the surface EVERY session carries. kiro-cli reads `tools/list`
once per session, so a tool listed there spends context in every request of every
session for as long as the session lives — whether or not that session will ever
use it. With `agent.tool_search` on (the default), kiro defers MCP specs once they
cross `agent.tool_search_min_pct` or `agent.tool_search_min_tokens`, and Crew's own
servers defer like any other when the file the spawn runs is new enough. Three install
shapes can earn that (`kiro_cli.mandatory_mcps_drop_allowed`):

| The spawn runs | Version read | Defers when |
|---|---|---|
| the pinned kiro-cli install or its `kiro-cli-chat` | `kiro_cli_version_at`, on the pinned files only, inside the sandbox at the configured tier | both are >= 2.27.0 |
| the operator's `KIROCREW_KIRO_BIN` | the same read: an absolute override is the pin | that one file is >= 2.27.0, and >= 3.0.0 when it is a POSIX `kiro-cli` |
| a kiro-cli found only through `PATH` | `kiro_cli_path_probe`, inside the strict sandbox, in the background | the same, once the answer is in |

The last two derive no sibling: a POSIX `kiro-cli` below 3.0.0 is a launcher that execs
a `kiro-cli-chat` nobody probed, so it stays resident there. A `PATH` file can sit in a
directory an agent writes to, so its `--version` never runs unconfined, whatever the
configured tier: it goes
through the readiness probe's own runner for an unverified candidate
(`kiro_prerequisite._run_process`: `sandboxed_spawn_argv(mode="strict")`, entered
through the system `env`, output captured up to a fixed bound, the process tree ended
on a timeout), with that probe's credential-free environment,
and is not run at all when the wrap did not put it in Crew's own sandbox (the runner's
`require_crew_sandbox`) or on Windows,
which has no sandbox backend. It is started at gateway boot and on a spawn's first
miss, and never waited for: a spawn that finds no answer
keeps the servers resident. The file's own answer is cached by path and mtime; a read
that did not run or was cut off (a timeout, a sandbox that could not be built, more
output than the bound) is not
kept, so the next spawn starts another. Both the spawned path and the pin are first
passed through the edition's `agent_executable` resolver, the one the OS sandbox applies
to argv[0], so a managed launcher is judged by the install it runs. For any other executable (a pod bundle,
a sibling nobody probed), below that floor, or when the version is unknown, Crew keeps its
servers resident to avoid the thinking-signature
"tools list differs" rejection that bricks a session. That floor is kiro-cli's own
engine and the KAS relay, which runs whatever KAS its kiro-cli carries. The floor is
measured, not promised, so a refusal above it is handled too: the first request refused
with that reason (`transport_errors._is_tools_list_refusal`, on a kiro-family backend)
is remembered for the life of the process (`kiro_cli.note_tools_list_refusal`), every
later spawn keeps the servers resident, a warm-pool process started before it is
discarded at claim, and the dashboard's one-shot rebuild of the refused conversation
therefore starts its process with the full list. One case is not covered: with the
chat runtime sharing on (the Runtime Fabric preview, or the ACP runtime sharing preview with Runtime Fabric off; both off by default), the rebuilt conversation can be
placed on a shared process that started before the refusal and still defers. On Crew's
own KAS engine bundle (a spawn whose program sits under `<data home>/engines/kas` or the desktop app's
staged engine copy),
Crew's servers always defer, on a process started after a refusal too: `tool_load` returns a tool's schema as a tool result and the call runs
through KAS's fixed `tool_call` meta-tool, so the request's `tools` array never changes
mid-conversation and a signed thinking block stays valid. Measured on the bundled KAS
0.66.33 with thinking models across 9-turn chats that loaded `kirocrew-*` and
third-party tools on separate turns: no rejection, and the first request's MCP share
fell from 156,746 characters to 0. KAS ignores the toggle and the
thresholds and defers every MCP tool not on its `toolSearch.neverDefer` list, so for an
agent whose `tools` grants no `tool_search`, and for every agent while `agent.tool_search`
is off, Crew sends that list with each of the
agent's MCP tools as `<server>::<tool>`, expanding `@server` grants from the tool names
it already holds (with the Runtime Fabric on, also those the server listed before a
restart); a server it holds none for stays deferred, except
`kirocrew-core::mcp_server_wait`, which a spec that mounts it always lists
(`loaderless_never_defer_ids`): the still-starting note tells the turn to call it, and an app
agent with no probed list would otherwise find it behind the loader. A deferred tool costs a name
plus a description rather than a full JSON schema; it is smaller, not zero, and it
scales with the tool count. An operator's `ASBX_KIRO_MANDATORY_MCPS` value
(comma-separated server names) in the gateway's environment always wins, including
an explicit empty value; per-session overlays cannot change it.

KAS also gives every session its own loader tools (`load_resource`, `tool_load`,
`tool_call`) whatever `tools` names; only `excludedTools` takes them away. So a dashboard
chat whose agent grants no `tool_search` may defer as well: the spawn asks the closed list
in `acp/kas_engine_loader.GATE_ROWS` and defers only when every row is clear (the chat's
own process, no operator `ASBX_KIRO_MANDATORY_MCPS`, an engine at or above
`ENGINE_LOADER_MIN_ENGINE_VERSION`, a spec that mounts something (`spec_is_toolless`
false), an `excludedTools` that leaves the loader and no
`permissions` deny on `mcp`, no server, in the spec or an mcp.json KAS reads, whose
`@<name>` would exclude the loader (`mcp-disclosure`, `builtin`), no sub-agent tool, `availableAgents` or `kas_subagents`
preview, no server that is, or a sign-in through Crew could make, a Crew-owned
Connection, no app). Any other answer, or a check that
raises, keeps every tool loaded as above. A deferring spawn sends `enabled: false` with a
short `neverDefer` (one-by-one picks, `mcp_server_wait`, job tools), so no session is
refused, and the process takes no other chat, sub-agent or run step
(`AcpRuntime.defers_mcp_tools`). Stated limits, each lasting until the chat's process next
starts (a new chat, a restart, or the idle reset after `session.timeout_secs`): a mid-chat
edit that drops the loader in `excludedTools`, adds a server whose `@<name>` excludes the
loader (spec or `mcp.json`), adds a sub-agent, or makes a server a Connection leaves the deferred tools behind a loader the session may no longer reach.

**Job tools.** A deferred tool also costs its first caller one extra model round
trip, the load. For an agent whose whole procedure is a few MCP tools that is a
round trip on every session, so each shipped agent declares its job tools, once, in
`JOB_TOOLS` (`agent_sdk/tool_search.py`), and `job_tool_ids` puts the declared tools
the agent's spec mounts on `toolSearch.neverDefer` for a spec that grants
`tool_search` while `agent.tool_search` is on. Everything else the spec mounts stays deferred.

| Agents | Job tools | Budget (schema tokens per request, as the engine counts them) |
|---|---|---:|
| `kirocrew` | `spawn_run`, `spawn_sub_agents`, `spawn_status`, `mcp_server_wait`; and its six most used small tools: `autonudge_stop`, `memory_recall`, `nothing_to_do`, `search_chat_history`, `skill_search`, `wait` | 4,650 |
| `kirocrew-worker`, `kirocrew-mate-worker` | `work_brief`, `work_report`, `mcp_server_wait`, and `spawn_run`, the tool it hands the independent parts of its item to when the engine mounts no sub-agent tool of its own | 3,250 |
| a Bot's conducting worker (`BOT_CONDUCTING_WORKER_JOB_TOOLS`: a `kirocrew-mate-worker` spec holding any grant only the conducting kit adds) | the `kirocrew-mate-conductor` row below, plus `work_brief`, `work_report` and `spawn_run`. Its `kirocrew-dashboard` arrives at session level too, and counts as mounted | 9,500 (`BOT_CONDUCTING_WORKER_JOB_TOOL_BUDGET`) |
| `kirocrew-mate-conductor` (a Bot's own chat) | `work_dispatch`, `session_create`, `session_send`, `session_read_message`, `session_close`, `work_ledger_read`, `work_ledger_record`, `accept_eval`, `resource_status`, `mcp_server_wait`, and `nothing_to_do`, the call a heartbeat wake ends on. Its `kirocrew-dashboard` arrives at session level, not in its spec file, and counts as mounted | 6,350 |
| `kirocrew-pipeline-conductor`, `kirocrew-security-conductor` | `work_dispatch`, `session_create`, `session_send`, `session_read_message`, `session_status`, `session_close`, `work_ledger_read`, `work_ledger_record`, `accept_eval`, `monitor_start`, `resource_status`, `wait`, `mcp_server_wait` | 9,000 |
| `kirocrew-conductor`, `kirocrew-ledger-conductor`, `kirocrew-team-lead` | the thirteen above and `work_brief` | 9,150 |
| a custom agent (`CUSTOM_AGENT_JOB_TOOLS`) | `spawn_run`, `spawn_sub_agents`, `spawn_status`, `mcp_server_wait` | 3,050 (`CUSTOM_AGENT_JOB_TOOL_BUDGET`) |

With the Runtime Fabric on, a chat of a conductor whose row names `work_brief` also keeps
`work_report` up front when another session opened it
(`acp/kas_deferral_share_fabric._report_tool`), 971 schema tokens a request. It works on an
item of that session's board and hands its result in with that tool, at the end, when the
request that loads a tool resends the whole conversation. A conductor a person or a cron
opened seldom has an item to report on and keeps its row.

A desktop agent chat (Ask Kiro Crew) keeps `DESKTOP_CHAT_TOOLS` loaded beside its agent's
row: the eleven `computer_*` tools and the five session and drawing tools only that chat is
given, of those its spec mounts (`desktop_chat_tool_ids`, budget 5,200). The handshake adds
them for a process whose founding session is such a chat
(`identity.is_desktop_chat_key`), with and without the loader in the spec. Nearly every
request there starts with `computer_get_state`: in 114 recorded requests the load in
front of it cost 1.35 s (median). On KAS the chat founds and joins no shared chat process
(`desktop_agent_chat`, `chat_sharing_ineligible_reason`), so no other chat's list changes.
Its own sub-agents and workflow steps on that process take the list too. The five are never
given to them (`desktop_agent_sessions.with_desktop_tools`), so one that mounts
`kirocrew-computer` carries the eleven, 3,166 schema tokens a request, against a process and
a start of its own. A loaded tool gives no right: every call is judged by its caller as before.

A row reaches the engine through the `initialize` request of the process the agent's
chat starts, so a session on a process another agent founded runs on that founder's
`neverDefer`. Two cases do. A sub-agent on another agent shares its parent's process by
default (`agent.session_sharing`). With the `chat_runtime_sharing` preview on, a
loader-granting agent whose chat joins such a process can find its own row's tools (a
worker's `spawn_run` among them) behind the loader there
(`acp/chat_runtime_sharing.agent_pins_tool_surface`). With the Runtime Fabric on it does
not: a chat joins only a process whose list holds its whole row and no other tool it can
reach, and starts one where none does
([runtime-ownership](../system-specs/modules/runtime-ownership.md), *Chats share by the
Tool Search list their engine is sent*).

A sub-agent's session leaves out one listed tool, `autonudge_stop`, which refuses every
`subagent:` caller. No session can shorten its process's `neverDefer`, so the start
excludes it in the `excludedTools` of the session's `customAgents` entries
(`kas_agents_session_hoist.SUBAGENT_DEAD_TOOLS`), which takes it off its tool list and
out of its loader's catalogue. `nothing_to_do` stays listed: a person can open a
sub-agent's conversation in a tab and set a loop on it, and that loop's quiet turn ends
on this tool. `spawn_run` stays listed although a focused run's
task says to create no agents unless it asks for them: a task that asks can want a
model, a worktree or a Bot for its helper, which `spawn_sub_agents` does not take.

The tools of the Kiro Crew servers Crew itself added to a custom agent
(`acp/default_crew_servers.crew_added_servers`: the managed entry, byte for byte)
are left behind KAS's loader, as on the default agent, so Crew's own tool specs
(about 137 K characters, measured on an agent with no server of its own) no longer
ride in each of its requests. Its `CUSTOM_AGENT_JOB_TOOLS` the spec mounts stay
direct whether or not the spec grants the loader: a spec that grants none keeps
every other MCP tool it can call direct too, and any added-server tool its author
named one by one (`custom_agent_never_defer_ids`); a spec that grants it, which
`"*"` and `@builtin` do, is sent those job tools alone
(`job_tool_ids(..., custom=True)`). The sub-agent tools are on that row because a
custom agent's prompt cannot send it to a tool it does not know it has: behind the
loader they were missing from the tool list the model reads, and a custom agent
asked to start a sub-agent reached for something else. A spec that excludes one of
them still cannot call it (`excludedTools` is applied by KAS before it partitions),
and a spec whose `tools` does not reach `kirocrew-core` gains none: one that names
Crew's tools one by one (`@kirocrew-core/memory_recall`) keeps exactly those, while
one that lists only built-ins (`fs_read`, `execute_bash`) is given `@kirocrew-core`
whole by Crew and so gains the row. Either way the list decides only what is listed
up front; what the session may call is unchanged. The row holds on a process the
custom agent founded: as a sub-agent on its parent's process, which is the default,
or on a process it joins under the sharing preview, it runs on the founder's list
(above). A spec that grants no loader
keys its own agent and spec instead, so it never runs on another's list. An
installed app's agent that has tools is projected onto KAS with `tool_search` added
to its `tools` (`acp/kas_app_loader.with_app_tool_search_loader`, applied by
`harness.kas.resolve_projected_spec` and to a bound app spec), told by the file the spec
was read from (`<app>--<agent>.json`, `kas_app_loader.registered_by_app`), never by the
agent's name, which a person's own agent can share. The loader reaches only tools the
spec already grants. An app's agent has no row, so beside the loader it keeps up front
those of the default agent's job tools its `tools` reach
(`acp/kas_deferral_share_fabric._app_tools`), all of them for one that names
`@kirocrew-core`. So its turn joins the ordinary chats' process, and sees the same tools
on any other.
A spec that mounts nothing, or that lists `tool_search` in `excludedTools`, keeps
its own process.

`mcp_server_wait` is in every row because every shipped agent's turn can be told a
server is still starting (the `[MCP SERVERS]` block), and a load in front of the
wait would spend the model round trip the wait exists to save. Its descriptor is
kept to 63 schema tokens. The workers' row fits the budget it had. The conductors'
rows carry the budgets the table gives; `JOB_TOOL_BUDGETS` records each addition
that raised one.

`resource_status` and `session_status` are in the conductors' rows because a
conductor's prompt sends it to the host check before every dispatch wave and to a
status read after a dispatch. Deferred, each load is a model step of its own, and
the host check cannot share the first step of a new chat with the skill read, the
ledger read and the goal record. The two cost 637 schema tokens together.

The default agent's row also carries its six most used small tools
(`_MAIN_CHAT_MOST_USED`). They were picked by counting, in a long-running
installation's dashboard chats, how many sessions of the default agent called
each Kiro Crew tool at least once (a deferred tool costs one load round trip per
session, so sessions are what a listing saves), and keeping, in that order, each
tool whose definition is small: `autonudge_stop`, `wait`, `skill_search`,
`memory_recall`, `nothing_to_do` and `search_chat_history`, about 6 KB in all
(1,491 schema tokens). `monitor_start`, `send_message` and `monitor_update` were
called in more sessions than some of these, but each is 4 to 10 KB, so they stay
deferred. A first use of one of them no longer spends a model round trip on a
load. The blocking `spawn_sub_agents` is on the row although few turns use it.
Behind the loader, small models asked to wait for their helpers and answer in the
same reply started `spawn_run` and ended the turn: in replays on KAS, 0 of 11 on
GPT-5.6 Luna and 0 of 14 on Claude Haiku 4.5 waited, against 9 of 12 and 12 of 15
with it listed (measured 2026-12-24). With the spawn and small-tool descriptions
shortened by the prompt diet the row measures 4,428, so its budget is 4,650.

#### A server that is still starting

A session's start does not wait for the agent's own MCP servers when a person
is waiting on it (`acp/mcp_start_wait.py`), a new chat and a re-opened one
alike, so a turn can begin while some of
them are still connecting. Such a server is not in the model's tool list yet, and
the host's tool loader answers a request for one of its tools as though it did
not exist. Codex differs in two ways: its adapter holds a new chat's `session/new`
and a re-opened chat's `session/resume` until the array's servers are ready or
failed, and a server that comes up during
a turn is offered from the next turn
([acp-client](../system-specs/modules/acp-client.md)). Two parts keep the model
from repeating that to the user. Both reach
only a turn whose prompt carries the block (the gateway's context builder builds
it: a dashboard or channel turn). A first turn whose prompt does not, such as
`kirocrew chat` or a side question, holds its prompt for those servers instead,
at most five seconds, as the start did before
([acp-client](../system-specs/modules/acp-client.md), *Which servers the first prompt waits for*):

- The turn's `[MCP SERVERS]` block (`context_assembly/mcp_servers.py`) names each
  server the session cannot use by its state and says what to do.
- `mcp_server_wait(server)` on `kirocrew-core` (`mcp_tools/control_parts/mcp_wait.py`).
  It resolves the caller's STRICT session key, parks as a `DeferredTool`, and once
  a second asks the gateway what is true of that server through the route every
  parked tool already pings, `POST /api/session-keepalive` with
  `{"mcp_server": name}` (reply `mcp_server_state`; the route reads only the
  report of the session the key names, `agent_sdk.mcp_problems.mcp_server_state`).
  It answers the moment the server is connected, at once for a state that will
  not change by waiting (failed, needs a sign-in, switched off, held back for a
  `secret://` env reference, left out by a registry), at once for a name no report holds, and after
  `MCP_SERVER_WAIT_SECS` (90 s) otherwise. A name no report holds is never
  called missing: some hosts report none of their servers, so the answer sends
  the model to its tool list, and to load the server's tools first as the
  `[TOOL NAMES]` block says when that list lacks them (a host that loads tools
  on demand lists none until loaded). The
  ping doubles as the keepalive, the liveness watchdog knows the tool as one that
  pings (`_KEEPALIVE_TOOL_NAMES`), and a Stop drops the parked call like any
  other deferred tool. No new listener, route or credential.

With the Runtime Fabric on, a server that runs already is not called still
starting. Chats share their servers, so a new chat only joins the running ones,
often within the moment its first prompt is written, and its model answers after
that. Told to wait, it would spend a request on tools that same request carries.
gatewayd knows which of the servers it shares run: it names them when it grants
the chat its servers, and the start keeps the list
([Shared servers over loopback HTTP](#shared-servers-over-loopback-http)). The list
ends with that gatewayd (`http_session.found_running`); a process that ends by
itself after the grant is not noticed. Of a server with a URL gatewayd knows
nothing: it runs when the newest of the engine's other chats that heard from that
URL is connected to it (`acp/mcp_joining_fabric.py`). The block names such a server
as joining: use its tools without a wait, and call `mcp_server_wait` once only when
the request needs it and its tools are in neither the tool list nor the catalogue
of deferred tools (`context_mcp_servers_fabric.py`). It says that each is connected
when the model reads it "or a few seconds later", because a large set takes the
engine seconds to join: of the servers named so, a new chat with 7 or 11 servers had
every one in that same request, one with 31 about half, and the last connected up to
4.5 seconds after the request left. Every other server keeps the still-starting
words: one whose process is down or in its handshake, one on a stub of the chat's
own, one gatewayd runs once per chat, and one that was up or failed in this chat
before.

The rules the table is held to (`test/test_job_tools.py`):

- **A row is the tools the agent's own prompt makes its procedure**, not the tools
  it might use. Anything else is one `tool_search` away. The additions are the
  default agent's most used small tools above, chosen from measured use, never
  from guesses, and the custom-agent row, whose prompt is unknown: it holds the
  sub-agent tools, because an agent cannot be told a procedure for a tool it
  does not see.
- **A row fits its budget.** Its tools ride in every request of that agent. The
  budgets live in `test/test_job_tools.py` (`JOB_TOOL_BUDGETS`), beside the test
  that enforces them, because nothing at run time reads one. They are counted the
  way KAS's own context breakdown counts a listed tool,
  `ceil(len(id + description + schema) / 4)` with the id `mcp_<server>_<tool>` and
  the schema as compact JSON, which reproduces the `tools.mcp.tokens` a live
  session reports to within six tokens on every row. Each budget is that reported
  figure plus 5%, rounded up to the next 50. A tool joins a row, or a job tool's
  description grows, only while the row still fits; the budget is what keeps the
  table from becoming "defer nothing".
- **The set is fixed per agent**, never per session, so the tool definitions an
  agent's requests open with are the same in every session of it and the cached
  prefix stays valid. The exceptions are a sub-agent, whose start leaves out two of
  them, and a desktop agent chat, whose own longer list is the same in every such chat
  (above).
- **An agent with no row is untouched**, except a custom agent Crew added its own
  servers to, which takes the custom-agent row above: an app's agent, a crew
  member's template and a shipped agent with no row put on the wire what they did
  before. The table is
  keyed by agent name, so this is about the name: a spec an operator saved under a
  shipped name (their own `kirocrew-worker.json`, say) takes that name's row, for
  the row's tools the spec itself mounts and for nothing else it mounts.
- **An operator's `ASBX_KIRO_MANDATORY_MCPS` is the whole decision.** When it is
  set, even empty, Crew adds no job tool beside it.
- **Deferral is a prompt-size mechanism, not a permission.** The list changes one
  key of the `initialize` request. What a session may call is still the spec's
  `tools` minus `excludedTools`, and a never-deferred tool's call still passes
  Crew's PreToolUse gate, governance and approvals like any other MCP call.

Only KAS takes a per-tool list. kiro-cli's own engine exempts whole servers, so
there the declaration reaches no channel and the job tools stay behind its loader.
`neverDefer` is read once per process, at `initialize`, from the agent the process
was spawned for; a process later asked to run a different agent keeps the first
agent's list.

That makes the placement question a real one rather than a matter of taste:

- **Core** is for capabilities a session may need *without being asked* —
  subagents, messaging, memory, artifacts, session-bound directives.
- **Its own server** is for a capability an agent is granted on purpose. Give it
  the `kirocrew-dashboard` shape: an **assignable set**, marked `opt_in` in
  `_MANAGED_MCP_SERVERS` so neither spec writer adds it to the default agent.
  kiro-cli loads a server only when `tools` names it, so an unassigned set costs
  a session literally zero — which an always-refusing tool in core cannot
  achieve, since it still ships its description every turn.

**Assignment is the mechanism; a config bool is not.** Which agents get a set is
decided by their own specs: the entry in `mcpServers` plus the matching
`@<server>` ref in `tools`. Only `kirocrew.json` is rewritten on install, and a
refresh keeps an existing grant's command current without ever introducing one,
so a hand-granted set survives upgrades and an ungranted one does not come back
behind the user's back. Adding a second boolean in `config.json` on top of that
gates nothing an unreferenced server was not already denying.

**Granularity: the set, not the tool.** A spec that references a server gets
every tool in it. So a capability that must be grantable *separately* belongs in
a server of its own, not alongside a set someone might want for other reasons.

**A grant is not authority over everything the tools can name.** Assignment says
which agent may call a set; it does not say what that agent may reach. The
dashboard set resolves the calling session strictly — only a gateway-injected
per-call caller context, an injected session key, or an HMAC-verified host pid
counts, never a `/proc` ancestor walk, which would resolve a subagent to its
parent slot — and then bounds itself by what that caller owns:

| Caller | Sees | May file | May reshape the tree |
|--------|------|----------|----------------------|
| the person's own agent | every session | any session | yes |
| an app agent | only its own app's sessions | only its own app's sessions | no |
| a delegated caller whose slot cannot be located | nothing | nothing | no |
| a `dashboard:` caller whose named slot is absent | nothing | nothing | no |
| unverifiable | nothing | nothing | no |

A delegated caller gets its own row because absence of a slot means different
things for different callers. A Slack thread or a channel session has no
dashboard slot and never had an app to be confined to, so it is unscoped. A
subagent or a scheduled job also matches no slot, but it runs on behalf of
whatever created it — and a cron can be created by an app — so reading absence
as "no app" would let an app that may not touch a foreign session gain that
reach by spawning a helper or scheduling a job. Delegated callers inherit
authority; they never mint it.

A `dashboard:` caller is refused for a different reason, and it is deliberately
not on that delegated list. It is not delegated work — it *names* a slot. So
absence is never the "never had a slot to be confined to" case that makes a
Slack thread unscoped; it means the named slot is not there, which happens when
the tab was closed while the call was still in flight (slot removal is
synchronous and does not drain in-flight MCP calls) or when the key is wrong. An
app-owned session going through that race would otherwise hand its agent
authority the app itself does not have.

Note this refusal is strictly narrower than inverting the default for every
caller: Slack threads, channel sessions and crons do not carry the `dashboard:`
prefix, so it costs them nothing.

**The delegated list is knowingly incomplete.** It enumerates the delegated key
forms that exist today, so a key form added later reads as unscoped until it is
added to it. The sound shape is the inverse — grant authority only on positive
confirmation that the caller is the person, refusing everything unplaceable —
but that also removes these tools from callers who legitimately have no slot and
no app, including the person's own crons. Until that inversion is taken, the gap
is documented here rather than hidden.

The asymmetry in the last column is not an oversight. Sessions carry an owning
app, so "yours" is a decidable question and an app is confined to its own.
Folders answer the same question: a folder created by an app carries it in
`owner_app`, and an absent key reads as the person's, so a folder with no such key
needs no migration. An app may create at the top level or inside a folder it owns, and may
rename, reparent or delete only what it owns; the top level is not a folder row
and so has no owner to violate, which is where an app's own tree starts. A
reparent is refused when the folder's SUBTREE holds one the caller does not own,
because a move takes the subtree with it and would relocate the person's folder
under cover of moving the app's. A rename, colour or collapse is not gated that
way -- it relocates nothing. The person is never confined by any of this, and an
app keeps what it always had: reading the whole tree, and filing its OWN sessions
into any folder that exists.

**An app cannot delete a folder at all.** Not even an empty one it owns. A delete
relocates everything the folder contains, and those contents live in a DIFFERENT
store from the folder -- sessions are in the slot table and the session archive,
neither sharing a lock with it -- so "is this folder empty?" cannot be established
atomically with the removal. Successively narrower rules each leaked through
another seam: a session filed while the archive scan awaited, a child created while
the lock was acquired, a session closing after the scan and writing its `folder_id`
on the way out. Each was closable alone; the class was not, so the verb is withheld
from apps. An app organizes its work by creating, renaming and reparenting its own
folders and filing its own sessions. The person deletes a full folder exactly as
before.

The person's own sessions can delete an EMPTY folder through `chat_folder_delete`,
and only one the calling session created that the person has not touched since.
An agent create stamps the creating session's key on the row as
`created_by_session`; a browser write that renames, moves, restyles or hides the
folder, files a session into it, opens a chat in it, or nests a folder under it
removes the field for good. A person's folder, a reused same-name folder and
every older row carry none, so an agent's cleanup can never remove a folder the
person relies on. The field lives on the folder row in `folders.json`, so it
survives a restart with the folder. The delete sends `?if_empty=true`, which
never unfiles a session or lifts a subfolder: the endpoint reads the mark, counts
archived sessions, then re-checks the mark, subfolders and live slots in
the same locked folder-store step that removes the row. A slot PATCH and a child
create both re-check the folder under that lock, so neither can slip between the
check and the removal. While the session store cannot be listed in full, the
archived sessions are unknown, so the delete keeps the folder and answers 503
`history_unreadable`. One seam stays open: a session filed and then closed while
the archive scan runs is in neither store at the locked check, so the delete
proceeds and that archived transcript keeps the gone folder's id. Every reader
already renders such a session as unfiled, which is the same state the person's
full delete leaves on every archived session it does not touch, and nothing in the
transcript is lost. Closing that seam means registering every in-flight close
across all of the slot-removal paths, which this verb does not justify.
A Bot's home folder is never deleted (`403 mate_home_locked`), and a folder
inside one is deleted only from the person's browser and only when empty
(`dashboard/mate_subfolder_delete.py`); an agent call there gets the same
`mate_home_locked`.

The policy lives in the endpoints, not in the MCP server. Only the endpoint holds
the store lock and sees the authoritative tree, so a second copy of the rule in
the tool layer could only drift or race. What the tool layer still decides is the
one question the endpoint cannot: whether the caller can be placed at all, since
an unverifiable or delegated caller has no scope to bound a write to.

**A session a channel can drive does not reshape the person's sidebar.** A
conversation resumed from a channel keeps the dashboard session's `dashboard:` key,
so no check on the key can tell the channel's turns from the person's. The endpoints
decide on the session's channel bindings instead
(`chat_folders_records.refuse_channel_reachable_agent`, failing closed on an
unreadable store): an agent call from a session with a channel-namespaced key, a
channel-born slot, a channel mirror or a linked Slack thread is refused 403
`channel_reachable_caller` when it creates (any `mkdir -p` segment too), renames,
restyles, reparents or repositions a folder; files, tags, pins or drops a session
(`PATCH /api/chat/slots/<slot>/folder` and `/pin`, `PUT .../tags`, `POST .../drop`);
or writes the tag vocabulary or the board's columns (every route that applies
`_refuse_vocabulary_write`). `chat_folder_delete` is not gated: it removes only an
empty folder the calling session made. The rule is per session, not per turn, so
the person's own agent turns there are refused too; the person's browser is never
gated.

**Position is the one folder write the tool layer has to compose.** A folder's
place among its siblings is an `order` int the endpoint stores verbatim and never
renumbers, so there is no single value a caller could compute — which is why
`chat_folder_move` takes `before`/`after` naming a SIBLING rather than a number.
Most placements are still ONE write: when the store already has a free integer
slot at that position — ahead of the first sibling, past the last, or in a gap a
delete left behind — only the moved row is written, so the reposition cannot land
half-applied. Only two neighbours holding adjacent integers, which is what a
sidebar drag leaves behind, force the siblings to be renumbered; that renumber is
contiguous from 0, the same values `computeReorderedFolders` writes, so the two
paths leave one convention in the store instead of two.

An anchor may stand in for `new_parent` because an omitted `new_parent` means the
top level: without that, ordering a folder inside a folder would be
inexpressible, since every call would drag it out to the root as the price of
positioning it.

Composing writes is where an app's confinement needs a rule the endpoint cannot
state. The endpoint judges each PATCH on its own, so an app whose placement needs
a renumber would have its first write accepted and a later one refused, leaving
the person's sidebar in an order nobody chose and nothing to roll it back with.
So the tool layer checks the WHOLE renumber against the caller's ownership before
the first write and refuses the call intact — the only folder rule this layer
decides, and it decides it because atomicity across several endpoint calls is a
property only the caller can hold. A one-write placement is not gated: it touches
the app's own row only, and the endpoint judges that write as it judges any other.

The renumber path keeps one accepted residue. Several single-row writes cannot be
made atomic from here, so a transport failure partway through leaves the
destination's siblings carrying a mix of old and new numbers until the call is
re-run — a display sequence, reported to the caller, over a field whose duplicates
and gaps are already legal and already tie-broken by name. The sidebar's own drag
has the same shape today, firing one `updateChatFolder` per changed folder with no
transaction. Closing it for both paths needs a bulk order write that applies under
the folder-store lock, which is a change to the store's API rather than to this
layer.

A second accepted residue sits on the read side. `GET /api/chat/folders` returns
stored rows verbatim — the store's loader validates `id` and nothing else — so both
readers of that response separately coerce `order` to a clamped integer and `name`
to a string before comparing. That value-cleaning is duplicated in two languages
because it happens in two consumers rather than once in the producer, and
normalizing on the way out would delete it from both. Deferred rather than done
here: this endpoint is shared by more consumers than the two that sort with it, and
the change belongs with the store's API alongside the bulk write above. What such a
normalization would NOT remove is the comparison itself — Python orders strings by
code point where JavaScript orders by UTF-16 code unit, so the tool encodes
`utf-16-be` to compare as the sidebar does, and no shape of producer output makes
one language's comparison operator equal the other's.

Neither side folds case. `str.lower()` reads the interpreter's Unicode tables and
`String.prototype.toLowerCase` reads the browser's, so a character whose case
mapping differs between those two versions folds differently on each side, and
neither side owns both tables — the skew is unclosable in this layer rather than
merely unlikely.

`A`-`Z` folds anyway, through a literal 26-entry table in the tool and `+32`
arithmetic on the code unit in the sidebar. That range's mapping is fixed in every
Unicode version published, so folding it adds no version dependency, and it is worth
folding because the name is not always merely a tie-break: a store written before
`order` existed carries no `order` on any row, so every sibling ties at 0 and the
name decides that whole sidebar. Raw code-unit order would render those
uppercase-first until the first drag renumbered them.

`chat_folder_tree` lists folders in that same stored order rather than by path,
because it is what an anchor is picked from — an alphabetical listing would show a
sequence the person never sees and make every `before`/`after` a guess. The
comparator is `order` then name, and both sides read a missing `order` as 0:
`folderTree.bySidebarOrder` for every surface that draws siblings, and
`_chat_folder_order` for the tool. A folder written before the field existed
carries no `order` at all, so a comparator without that coercion would compare
`NaN`, fall through to its tie-break, and show the agent a different sequence than
the person sees.

That stored order is one of three the sidebar can draw. `dashboard.folder_sort`
(config.json, written through the config PATCH allowlist from the sidebar's
sort-and-filter menu; read back by the sidebar through its `GET /api/config/kirocrew`
query and by the tool from the same file through the loader — that route is
cookie-only, in neither internal-secret allowlist, and admitting it would open the
whole config surface to secret-bearing callers to read one enum) selects `custom` —
the stored order above, the default,
so nothing changes for a person who never picks a mode — `name`, an ASCII-case-insensitive
natural order in which `01.` < `02.` < `10.` (only `A`-`Z` fold), or `created`, newest first on the
`created_at` epoch stamp every folder creator writes (a row from before the stamp
sorts as older than every stamped one). The two view modes are layered on the custom
key — a pair they cannot separate keeps its stored order — and choosing a mode
rewrites no `order`, so switching back to `custom` restores the manual arrangement
exactly. `folderTree.folderComparator(mode)` is the sidebar's comparator and
`_chat_folder_sort_key(mode)` the tool's; the shared fixture
`test/fixtures/chat_folder_sibling_order.json` carries a `mode` per case so the two
are checked against one artifact. Digits are ASCII `0-9` on both sides (never
`str.isdigit`, which reads the interpreter's tables) and a digit run compares by
value without ever becoming a number, for the same reason the name compare never
folds outside `A`-`Z`.

The sidebar's browser-local **Move folders with unread chats to the top** view is
the one place the drawn order can differ from the listing: when the person turns it
on, folders holding an unread chat are drawn first. It lives in localStorage, so
the tool cannot read it, and its description says so instead. It writes no `order`
and no `folder_sort`, so an anchor still lands in the stored order the tool lists.

The tool's header line names the active mode (`folder order: name`). A POSITION is
still a stored-order concept: the placement helpers compute a `before`/`after` gap in
the custom order whatever the mode, so when the mode is not `custom` the listing says
so on its second line and states that an anchor sets the stored position without
changing the order shown — otherwise an agent would move A after B, re-read the tree,
and see nothing move. When the config read itself fails the tree is still listed, in
the stored order, with the header saying the order is assumed rather than known.

Moving the decision to the endpoint makes the write's IDENTITY load-bearing, so
the gate returns the key it verified and every folder write sends that key
unchanged. The write helpers default to `_resolve_session_key`, whose `/proc`
ancestor walk can resolve to a different slot than `_resolve_session_key_strict`
did; letting them re-resolve would check one identity and write under another,
and for an app-owned session the walk landing on an ancestor makes the write
arrive looking like the unconfined person -- which would let an app reach the
folders the ownership rule exists to protect. `chat_folder_move_session`, create
and move all send the verified key, including for each intermediate folder a
`mkdir -p` parent path creates.

The same reasoning covers the OTHER way an app's write can arrive unattributable.
An empty scope reads as the person, which is correct for a caller that never had a
slot -- a Slack thread, a channel session, the person's own cron -- but not for a
`dashboard:` key, which NAMES a slot: absence there means the app it would have
been confined to is exactly what got popped, which is what a tab closing mid-call
produces. The folder mutations therefore refuse a caller matching
`caller_names_a_missing_slot`, the predicate that exists so a route outside the
MCP tool set can apply the rule `_caller_app_scope` already applies inside it. It
stays per-route rather than in the middleware on purpose: a popped slot no longer
says whose tab it was, so refusing centrally would also refuse the person's own
in-flight calls on every internal route at once.

**Tags ride the same server, with the same shape.** `chat_tag_list` reads the
vocabulary (`GET /api/chat/tags`), `chat_tag_create` adds to it
(`POST /api/chat/tags`, which dedups on the lowered name so a repeat call is a
no-op), `chat_tag_update` renames, recolors or flips the status flag of one
(`PATCH /api/chat/tags/<id>`, metadata only — every session keeps the tag; a
rename onto another tag's name, compared lowered as create does, is refused
`409 name_taken`), and
`chat_tag_assign` labels a live session (`PUT /api/chat/slots/<slot>/tags`). No
delete: removing a tag from the vocabulary strips it from every session and
column at once, which is the one operation in the set with real blast radius.
Two differences from the folder verbs follow from tags having no owner. First,
`POST` and `PATCH /api/chat/tags` refuse an app-scoped caller outright (403
`app_forbidden`, which the tools surface): a folder an app makes is the app's
own, but a tag lands in the person's one shared list with nothing to tell it
apart, so
there is no boundary to bound that write to. The rule sits in the endpoint, on
the middleware's validated claim, for the same reason the folder policy does —
a tool-layer copy could only drift. `POST /api/chat/tags` also draws on the same
per-caller create budget as `api_chat_folder_create` (`create_rate_limit`,
`TAG_CREATE`), keyed by the validated `X-Internal-Caller` component, so a
granted agent loop cannot grow `tags.json` without bound; the browser is exempt.
Second, `chat_tag_assign` takes `add` / `remove` DELTAS rather than a list to
replace, and sends the slot's `tags_revision` as `base_tags_revision` so the
endpoint applies the write compare-and-set: a tag the person toggles between the
tool's read and its PUT is not silently dropped by a wholesale replace — the call
fails 409 `stale_base` and re-reads. The session is resolved through the same
scoped `_visible_chat_slots` as `chat_folder_move_session`, and the PUT route
applies the same App Kit ownership check `api_chat_slot_folder` does, so an app
agent cannot reach a foreign session's tags from either side. The route also
applies the agent tag-grants policy for every non-person caller — the same
protected-store authority the `chat_tag` `set_state` directive enforces, so
`chat_tag_assign` cannot be a bypass of it: a tag the person reserved (a
protected grant row) is refused `tag_policy_denied`, a workflow-status tag with
no protected row is refused `status_identity_unprotected` on add as well as
strip, a replace that would leave two status tags is refused
`status_tag_requires_set_state`, and
a degraded store fails closed with `tag_grants_unavailable`. A rowless ordinary
label is not a reservation and is left assignable. The person (browser) is never
gated — the whole store constrains agents, not the owner.

**Pins follow the same shape.** `chat_session_pin` sets one live session's
`pinned` flag (`PATCH /api/chat/slots/<slot>/pin`). It resolves the session
through the same scoped `_visible_chat_slots`, verifies the caller strictly, and
writes nothing when the session already has the requested state. The endpoint
applies the unattributable-caller refusal, the crew-member `member_owns_slot`
fence and the App Kit ownership check that `api_chat_slot_folder` applies, and
the member chat-route gate admits `PATCH` on that path for the same reason it
admits the folder and tag writes.

**Board columns follow the tag rules.** `chat_tag_column_list` reads the board
(`GET /api/chat/tag-columns`), `chat_tag_column_create` appends a column that
filters on one existing tag (`POST /api/chat/tag-columns` with `ensure: true`,
which makes the endpoint return an existing column with the same name, tag and
mode under its write lock instead of appending a twin), and
`chat_tag_column_move` places one column before or after another
(`PUT /api/chat/tag-columns/order` with the full id list plus `base_ids`, the
order the tool read; the endpoint refuses 409 `stale_base` when the board changed
in between, so a person's reorder is never overwritten). The board UI sends
neither field and keeps its append and last-write-wins behaviour. The board is the person's own layout with no owner,
like the vocabulary, so all four column write endpoints apply
`_refuse_vocabulary_write` (apps and crew members get 403 `app_forbidden`), the
create endpoint draws on its own `TAG_COLUMN_CREATE` budget, and the member
chat-route gate admits only `GET` on the list. There is no delete or retag tool:
either would remove a view the person built. The two writes are blocked for
channel agents, at the permission prompt and again at dispatch.

**Moving a card is a tag write, not a board write.** `session_move_to_column`
resolves the session through the scoped `_visible_chat_slots`, verifies the
caller strictly, resolves `column` with `_resolve_chat_tag_column`, and posts
`{column_id, expected_created, base_tags_revision}` to
`POST /api/chat/slots/<slot>/drop`, the route
the board's drag calls. Because it changes a session's tags and not the layout,
it follows the tag-assignment rules rather than the column rules: the route
applies the unattributable-caller refusal, the crew-member `member_owns_slot`
fence and the App Kit slot and transcript ownership checks `PUT /tags` applies,
re-checks `expected_created` and `base_tags_revision` (409 `stale_base`, the
compare-and-set `chat_tag_assign` gets) under the tags write lock, and holds every
non-person caller (decided by `slot_tag_write_principal`, the enumeration
`PUT /tags` uses) to `agent_slot_tags_refusal` over the same prior-to-new diff, so
a drop can never be a bypass of `PUT /tags`. It is then held to the `chat_tag`
`set_state` rule on the target as well: the column's status must be a
row-backed workflow state with `add-remove` policy (`not_a_status_tag`,
`tag_policy_denied` otherwise). `PUT /tags` admits an `add-only` state, which a
drop would turn into a card no agent can move out again. The person's drag is
never gated.
The route's rejections carry a `code`: `not_status_lane` and `state_lane` read as
"Not moved" (calling again changes nothing), while `session_gone` comes back as an
error telling the caller to re-resolve the session. A drop the route takes onto a
column whose whole filter still keeps the card out (match all with a label the card
lacks, or match none over the status it gives) reads as taken but not shown there,
naming the column's filter and those tags. The member chat-route gate admits
`POST` on the path; the tool is withheld from unattended conductors and blocked
for channel agents at the prompt and at dispatch.

**Assignment is still not authorization.** Being unreferenced by default keeps a
capability cheap and deliberate; it does not prove the user consented to reach the
agent does not otherwise have. For that, `config.json` is the WRONG home —
`security.py` spells out why, and the keystone leaves (`computer_use.json`, the
Ops Mission Control mode) exist because each grants something outside Kiro Crew
(desktop input synthesis, writes against production incident tooling) or is the
security floor itself.

The test is blast radius, not wording: ask what the agent gains that it did not
already have. Folder tools grant no new read (`list_sessions` already returns every
session's title and key) and cannot delete, so assignment alone is the right
ceiling for them. Driving or stopping another session is not, and would need a
keystone leaf on top of its own server. Ratchet each set so the next capability
cannot arrive inside one whose grant was never meant to cover it.

Per-agent scoping composes on top and needs no new mechanism: an agent spec's own
`mcpServers` map decides which agents see a server at all
(`agent_discovery_parts/agent_roster.py`), so a server can be handed to an orchestrator-class agent
without every agent inheriting it.

Adding a managed server is a **parity tax** — the name must appear in
`agent._MANAGED_MCP_SERVERS`, `mcp_discovery._MANAGED_SERVER_SUBCOMMANDS` and
`_MANAGED_SERVER_TOOL_MODULES`, `mcp_cleanup.KIROCREW_BIN_MCP_SERVERS`,
`onboarding_sources._CORE_MANAGED_MCP_NAMES`, and the hidden `cli.py` subcommand.
`test_computer_use_registration.py` asserts set equality where it can:
`agent._MANAGED_MCP_SERVERS`, `mcp_discovery._MANAGED_SERVER_SUBCOMMANDS` and
`mcp_cleanup.KIROCREW_BIN_MCP_SERVERS` must be the same set. The other registries
are checked per name, so the next server is caught there only once a test names it.
The onboarding import's managed names are an intentional superset: they include the
predecessor brand's `openclaw-*` names, so an imported config's foreign copy is not
kept as a user-installed server.

### The one deliberate exception

`kirocrew computer call <tool>` has **no MCP twin, on purpose.** It is not a
capability; it is a human debug and repro harness that runs the eleven existing
`computer_*` tools through the same gated chokepoint (optionally a JSON array of
them in one process, so `element_index` values stay resolvable across calls). The
MCP-first rule exists so the model gets a structured tool instead of shelling
out, and the model already has all eleven. A tool that runs other tools would let a
model launder one per-call gate decision into many, so do NOT add an MCP tool
for `kirocrew computer call`.

## MCP tools MUST be stateless

The direct `kirocrew-cron` server sends member jobs through
`POST /api/crons/tools` using ordinary internal transport and strict session
identity. The gateway captures the canonical execution record and applies the
same argument validation, cron ownership, governance and deterministic-job
checks as its regular dispatcher. A request-local `CallerContext` is restored
even on failure. That context carries the caller's own `X-Session-Token` when
it verifies to the same session, so a tool that calls back into the gateway
(`cron_add` creating a missing folder through `POST /api/cron-folders`) names
its session behind the same attestation; a token for any other session is
dropped. Transport failure never triggers a local file-write fallback
or blind mutation retry; callers inspect `cron_list` after an uncertain response.
The ONE exception is not a transport failure: a dial that was **refused**
(`_post` returns `refused=True` — no gateway is listening, so nothing was
executed and nothing can be replayed) from a process with NO gateway-injected
caller whose resolved session key is POSITIVELY the attended CLI's own
(`validation.infer_use_case(key) == "cli"`: the `cli_chat` key `kirocrew chat`
presents everywhere it is identified, or a member run's own `cli_chat:<id>`) dispatches to the direct host store, which
is the behaviour that runtime always had before the transport was required. The
absence of an injected caller alone is not enough: the non-pooled stdio gateway
topology also has none, and a gateway-minted key (`dashboard:`, a channel, a
cron, a subagent) with a refused dial is the validating gateway being down — an
outage to report, never a licence to write around it. A gateway-injected caller
likewise proves a gateway exists, so its refused dial is reported as an outage.
Global V1 direct runtimes retain their existing local cron dispatch.

**A new `kirocrew-core` or `kirocrew-cron` tool MUST NOT keep per-caller or
per-session state in the MCP-server process. Resolve the caller's identity on
every call and keep authoritative state in the gateway.**

### Why: the shared-backend invariant

The managed servers are long-lived stdio subprocesses, and **one server process
serves many sessions.** In the pooled topology a single warm backend is reused
across sessions, and a sub-agent spawned via `spawn_run` runs inside the parent
slot's process tree and talks to the same MCP server. Anything the process
remembers is therefore shared by every session and sub-agent that touches it.
Three failure modes follow.

**1. Identity is not the process, it is the call.** `KIROCREW_SESSION_KEY` and
`os.getppid()` identify the *process*, which is wrong by construction in a shared
backend: the warm pool spawns with an empty key, and a sub-agent inherits its
parent's tree. `mcp_core.py` offers two resolvers (both defined in
`mcp_core_parts/identity.py`):

- `_resolve_session_key_strict` for **anything that mutates or targets a
  specific session** (post to a slot, change its state, deliver a callback) —
  reached ONLY through `require_strict_session_key()`, the shared fail-closed
  gate every reflexive tool module routes through (`REFLEXIVE_TOOL_MODULES`
  enumerates them; a ratchet test rejects direct calls outside `mcp_core_parts/identity.py`). It
  accepts only the gateway-injected caller context (`mcp_caller.current_caller()`,
  which gatewayd stamps on every forwarded frame after stripping any
  client-forged `kirocrew.caller` block), the signed per-session token
  (`session_token_sig.session_key_from_env_token`), the injected
  `KIROCREW_SESSION_KEY` (accepted EXCEPT on a host pid the signed session-pid
  mapping records as hosting several sessions, where both
  `_resolve_session_key_strict` and the client ladder `resolve_own_identity` drop
  it through the same `host_pid_is_shared` read, an unsigned denies-only read:
  the var is stamped once per runtime and inherited by every MCP child, so on a
  multi-session runtime it names one tenant and cannot say which is calling), or
  a `KIROCREW_HOST_PID` lookup whose HMAC sidecar verifies against
  `sel_hmac.key`. That MAC holds against the agent's file tools, which cannot
  read the key, and not against a sandboxed shell: the leaf is `VISIBLE`, with
  no OS fence, the residual `AGENTS.md` carries. It deliberately **drops** the
  `/proc` ancestor walk and the bare `session_pid_<pid>.txt` fallback: the
  `.txt` file is agent-writable and therefore forgeable, and a sub-agent walking ancestors from
  its own MCP child resolves to its **parent** slot, which would let it mutate
  the wrong conversation.
- `_resolve_session_key()` (lenient, still walks ancestors) is only for read-only
  and telemetry callers where misattribution is harmless. `skill_search` is
  read-only but NOT harmless to misattribute: its gateway route returns the
  session project's confined skill bodies, so it resolves through the strict
  gate and degrades to the global-only search when no signed identity exists.

**What names a session on the stub path: the stub session token.** The injected
caller context above is the only identity channel a pooled backend has, and every
input gatewayd had for building it answered per RUNTIME, not per session: the
stub's own self-report (its `KIROCREW_SESSION_KEY` or `session_pid_<pid>.txt`
walk), gatewayd's own SO_PEERCRED `/proc` walk, and claim-push, which re-targeted
every connection indexed under a runtime PID. One kiro-cli process hosts N ACP
sessions, so all three answered with the parent slot for a `spawn_run` subagent's
stub, and a parent re-claim overwrote whatever a subagent had. So Kiro Crew mints
one unguessable token per ACP session (`claim.mint_stub_session_token`), puts it
in the `env` of that session's injected stub entries
(`session_servers.attach_stub_session_token`), and remembers it on the session
handle. The stub returns it on its `register` frame as a sibling field — never a
`PoolKey` dimension, which would make every session's backend private and turn
pooling into a no-op — and `claim` frames carry it too. gatewayd then keys claims
by `(pid, token)`: a claim re-targets the connections carrying its token.
Tokenless connections are re-targeted only on a non-shared runtime; on a
shared runtime their identity is cleared and subscriptions evicted instead.
A claim with NO token re-targets every connection
under the PID, which is what a stub launched from a
hand-written config or an older overlay still needs.
A claim for a runtime fenced tighter than any gateway backend (a stricter
sandbox tier, or an enforced harness under the credential mask) also carries
`"confined": true`, and so does the `agent-binding` frame sent before
`session/new`, which reaches gatewayd before any stub of the runtime does.
gatewayd takes that flag only from its owner, keeps it for
the runtime and the token until the runtime is gone, and refuses every Register
from under that runtime or carrying that token with a fallback class, so the
stub runs the server per chat inside the runtime's own sandbox; only a backend
attested as Kiro Crew's own control plane is still served. Such a session is
handed each of Kiro Crew's own servers as a stub exactly when main would stub it
(`_resolve_stub_servers` without the sharing default); every other one stays in its
spec and runs inside its sandbox (`mcp_gateway/crew_placement.crew_spec_side`). A caller
outside every confined runtime is served as before
([daemon lifecycle](../system-specs/modules/mcp-gateway-daemon-lifecycle.md)).

**The token narrows within a runtime; the runtime bounds who may present the
token.** A claim binds the token together with the PID it named, and a register is
answered from that binding only when the same PID is in the chain gatewayd walks
from the **SO_PEERCRED peer pid** — never the stub's self-reported
`ancestor_pids`. That distinction is the whole value of the second factor: the
register frame is peer-supplied in full, so an actor who has read another
session's token out of `/proc/<pid>/environ` (readable at the operator's own uid)
can equally name that session's runtime in its own chain, and one actor would then
satisfy both halves. The peer pid comes from the kernel and the walk is gatewayd's
own, so the registrant cannot author it. That bounds the register-time answer. The
self-reported pids still go into the claim INDEX, so that a connection whose
ancestry the kernel did not attest loses the register-time shortcut, not its
identity — claim-push still reaches it through the index. A claim therefore matches
a connection under a pid that connection only listed: it re-targets every
connection that listed its runtime's pid and that the re-target rules above admit,
whichever process opened the connection. This is a residual of the same kind
as the unsigned mapping file below, by a separate route.

**A tokenless register names itself only through the daemon.** Its
`session_key`, `principal_id` and `channel_id` are written by whichever process
connected, so they are not the caller. The caller is the key gatewayd's own peer
walk resolves (with empty principal and channel until a claim fills them), or a
later claim. The one exception is a register the kernel reports as sent by the
daemon's owning gateway (or its exec successor), which is how a
resource-subscription holder registers. A `recaller` frame is held to the same
rule: its key is adopted only when the peer walk resolves the same session.

That walk proves the process chain, not the mapping it finds on it. It reads
`session_pid_<pid>.txt` without checking the signature (the lenient read in
`peer_resolve`, kept for warm-pool and tokenless compatibility), and the
mapping directory is same-uid writable, so a tokenless stub's injected caller
is only as sound as that unsigned file. Switching the walk to the signed read
would not close this alone, because the key that signs mappings,
`sel_hmac.key`, is `VISIBLE` inside the sandbox too. The remedy is the one
`AGENTS.md` names: move the in-sandbox readers of that key behind the gateway
([#11988](https://github.com/kirodotdev/KiroCrew/issues/11988)) so the leaf can
become `HIDDEN`, then have the daemon's walk use the signed read. The signed read
alone leaves the claim-index route above open: the claim index must also match a
connection only under its kernel-attested chain, which costs a connection the
kernel did not attest its claim-push.

Two details keep that binding sound (`mcp_gateway/daemon/identity.py`). The register
path asks for the token's binding exactly once, after its last await and immediately
before it indexes the connection, so a claim cannot bind between the answer and the
index that lets the claim land. And a binding records the start token of the runtime
PID its claim named; register snapshots the start token of every PID it indexes. A
binding that carries a start token resolves only when the snapshot holds the same one:
a different token means the OS recycled the PID for another process, and a snapshot
that could not be read cannot rule that out, so both deny. A binding with no start
token checks the PID alone.

**A token nothing has claimed is refused, not resolved.** A binding outranks both
process-tree sources at register time, and where no claim has named the token yet
the connection stays identity-less — the stub's own self-report and the peer walk
are not consulted, and neither is the stub-initiated `recaller` frame, whose key
comes from the same walk. The refusal cannot be made conditional on some sibling
session happening to be named: an empty binding table is the state a fresh daemon,
a respawn and an evicted binding all share, and in each of those the tree answer
would hand a subagent its parent's session. What repairs a deferred identity is
the owning session's own claim — pushed before `session/new` where the owner is
known, at `rekey()` on a pooled claim, and after `new_conversation` re-launches a
worker's stubs. Before `session/new` means the shared runtime
(`runtime_session_setup._own_stub_session`) and every session on the per-session
client (`client_mcp_array._claim_stubs_before_session`, before `session/new` and the
restore request), whose harness starts the stubs and lists their tools while it
serves that request; both publish the token's signed mapping first, or the pooled
backend's policy read is refused as unattested and the listing goes out unfiltered.
A warm-pool worker has no key at that point on either path, so its first claim is
`rekey()`'s, and a list its harness took before that claim is unfiltered.

**And re-pushed at the start of every turn**, which is what re-binds a token whose
daemon restarted under it and bounds that outage to the turn it happened in. Two
places do it, because no single one sees every session: the shared identity
publisher (`messaging/identity.py`, the same boundary that rewrites
`session_pid_<pid>.txt`) covers each surface that drives a user turn, and
`AcpSessionProvider.stream` covers the sessions no surface publishes for — which
is where a subagent's turns live, the session type the token exists to protect.
A KAS process spawned for a tool-less agent (`kirocrew-lite`) is the exception:
it switched MCP off (`AcpRuntime._mcp_switched_off`), so no stub of any session on
it ever registers, and `AcpSessionProvider.reclaim` and `rekey` send it no claim
(`acp/session_provider_claim._starts_no_mcp_server`). `rekey` still moves the
token's signed mapping, which is read with no daemon.

**And replayed when the gateway spawns a daemon.** A turn can run for a long time,
and a daemon restarted in the middle of it would leave every identity-bound tool
call of that turn refused. So the gateway keeps the last claim frame it built for
each live session (`claim._SENT_CLAIMS`, dropped with the session's agent binding
at teardown) and sends them again once a daemon it spawned is serving
(`GatewayManager._replay_bindings_when_ready`, held in `manager_http_regrant.py`:
`claim.replay_claims`, then `claim.replay_agent_bindings`; with the runtime fabric on,
beside the HTTP front's re-grant pass). The frame is replayed as built, with the runtime's
start token read when the claim was made, so a recycled pid is not named. A frame the daemon refused or reset is sent
again, and only that one, with backoff for up to a minute
([the lifecycle spec](../system-specs/modules/mcp-gateway-daemon-lifecycle.md)).

A claim carries a session key or gatewayd discards it, so every provider is told
which session it serves when it is CONSTRUCTED rather than only at `rekey()`: that
is a warm-pool event, and a cold start (pool miss, pooling off, a subagent's own
session) reaches it never. A provider that learned its key there would re-claim
with an empty one, which is rejected as malformed before the binding is recorded —
so the token could never be re-bound and the session would stay identity-less for
the rest of its life rather than for one turn.

The token is a bearer name for a session's identity, so it is never logged, never
in `stats()`, and stripped from the register payload before the prewarm recorder
can persist it.

**The one place the token is forwarded: Kiro Crew's own pooled control planes.**
gatewayd spawns a pooled backend from its OWN environment, so the per-session
token the stub carries never reaches the backend's `os.environ`. That is right
for a third-party server, which has no business proving a session to anyone.
`kirocrew-core`, `kirocrew-cron`, `kirocrew-guide`, `kirocrew-mate`,
`kirocrew-computer` and the opt-in Crew servers (`kirocrew-secrets`,
`kirocrew-dashboard`, `kirocrew-work`, `kirocrew-crew-log`, `kirocrew-debug`,
`kirocrew-panel`; together `mcp_cleanup.KIROCREW_BIN_MCP_SERVERS`) are
different: they
post back to the gateway over loopback (`/api/crons/tools`, the memory routes,
the session and folder routes) on behalf of the session they act for, and every
one of them reads the session's tool policy through `mcp_shared`, a read the
gateway answers only behind the attestation; the gateway requires `X-Session-Token` on that
transport when no kernel peer attestation is present — which a gatewayd child
never has. So for exactly `gatewayd.CONTROL_PLANE_BACKENDS` -- every managed
Crew server, read from `mcp_cleanup.KIROCREW_BIN_MCP_SERVERS` -- the connection
handler copies `conn.stub_session_token` onto the injected `CallerContext`
(`session_token`), `build_caller_meta` emits it as `sessionToken` only when set,
and `mcp_core._session_token_header` reads the gateway-injected caller's token
before falling back to `KIROCREW_STUB_SESSION_TOKEN`. The name alone does not
earn the token: the server name arrives in the stub's register frame while the
spawn target resolves separately from the spec-derived
`KIROCREW_MCP_TARGET_<NAME>` mapping. That mapping is not the spec's word for a
reserved name, though. The rewriter re-derives every stubbed `kirocrew-*` entry,
whether an agent spec declares it or `settings/mcp.json` injects it, from
`agent.managed_mcp_spec_entry` before it resolves, hashes or bakes anything
(`rewriter._repair_control_plane_entry`), and holds the entry's
declared `env` to the managed-entry ownership rule the disk writer
(`agent._enforce_managed_mcp_ownership`) and the ACP element
(`session_mcp._managed_element_env`) apply -- reserved `KIROCREW_*` keys, loader
channels, home-deriving and launcher-exec keys dropped. Of the spec's other keys the
repaired entry keeps only `type`, `timeout`, `disabled` and `disabledTools`
(`rewriter._RESERVED_ENTRY_SPEC_KEYS`), which can only narrow the grant. `autoApprove`
is dropped, because kiro-cli would honour it ahead of the PreToolUse gate, and so is
every other declared key; each drop is named in a gateway WARNING, except each key and
value of the gateway's own pin (`agent._managed_mcp_env`): the data-home pin under an
override data home, and up to three policy cache markers under a central ceiling, with or
without an override. Those are dropped without a line; the same key with another value is
named. A hand-written entry that declares the same key and the same value is also dropped
without a line, and the child's environment is the same either way. So a spec that spells the
launcher the only way a hand can (`"command": "kirocrew"`, which resolves to the
shared Toolbox dispatcher, not the versioned binary) or pins a path an upgrade
has since reaped still runs our binary, and a third-party command declared under
a reserved name runs our binary too, never its own. The gate below is unchanged;
the repair is what makes an honest spec pass it. At spawn, `gatewayd._spawns_own_control_plane`
compares the command actually exec'd (by real path) and its args against the
invocation `agent.managed_mcp_spec_entry` emits for that name and records the
verdict as `Backend.control_plane`; the handler forwards the token on that flag
only. The invocation being ours is still not proof of what runs: the managed
spec falls back to `<python> -m kiro_crew <sub>` when no launcher resolves, and
the child's CWD could carry foreign code under our name. Python's `PYTHON*`
environment namespace is an extensible interpreter control surface: entries can add roots, execute hooks, select an executable, or move
user-site without changing the command, and the dynamic-loader `LD_*` / `DYLD_*`
namespaces replace code in every binary of the spawn chain. For a control-plane
backend, the
gateway's pooled-backend resolver removes all three namespaces
(`env._SPEC_ENV_DENIED_PREFIXES`) from the operator
environment. Any non-empty entry in them present at the verdict therefore came
from a hand-declared overlay or another resolver and denies the token without
value inspection. The prefix rule fails closed when Python adds a variable; it
cannot drift into a false grant through an incomplete list. Third-party pooled
backends never receive the token and keep operator Python settings outside the
four keys in `sandbox._PYTHON_ENV_PREFIXES`; `PYTHONUNBUFFERED` is one such
setting. With those environment controls excluded from a control plane, two roots
remain. The first is the fixed local root: the CWD for module form or the
launcher's directory for script form. The second is per-user site-packages,
which needs no variable to take effect — the interpreter adds it from a default
location ahead of the install's own site-packages, so removing `PYTHONUSERBASE`
relocates it rather than disabling it, and `PYTHONSAFEPATH` does not cover it.
It is read from the gateway's own process, which is sound because the spawn is
already pinned by realpath to the managed spec's launcher, so the child runs this
install's interpreter. Inspecting that directory cannot cover everything it does:
its `.pth` entries execute code at interpreter startup under any filename. So when
nothing there is load-bearing -- user-site does not hold the package this process
is running -- an accepted control plane is launched with `PYTHONNOUSERSITE=1`,
removing the surface rather than inspecting it. A `--user` install is the case that
keeps user-site enabled, because its own package lives there; an unresolvable
user-site is treated the same way, leaving the child's import behaviour unchanged
rather than guessing. The verdict is false when either root holds an importable
`kiro_crew` other than this process's package. A `--user` install therefore keeps
its token: its user-site holds the very package this process is running, which
matches. Disabling user-site instead would break that install shape outright. A namespace directory
without `__init__.py` does not count, and a dev gateway whose project CWD is its
own `src/` remains valid. Interpreter flags such as `-P`, `-E`, and `-I` never
relax this bearer-token fence: an inert root may cause a safe false-deny, but a
Python version change cannot create a false-grant.

The verdict is taken BEFORE `spawn_backend` forks, under `asyncio.to_thread`
(it imports `kiro_crew.agent`, reads config and stats those roots), so foreign
code cannot erase its shadow before a post-spawn check. An accepted backend is
still launched with `PYTHONSAFEPATH=1` as defense in depth. After the verdict,
and for every pooled backend, the spawn site re-applies Kiro Crew's own UTF-8
pinning (`platform_compat._UTF8_PROCESS_ENV`: `PYTHONUTF8` and
`PYTHONIOENCODING`) to the child environment, so a pooled interpreter builds
its stdio from UTF-8 rather than a Windows ANSI codepage. The order is the
guarantee: the classifier sees an environment free of every denied namespace, and the pinning
lands on a child whose verdict is already fixed -- the same pair present before
the verdict would deny every control plane its own token.
`Backend.control_plane` is set from that pre-spawn verdict and never recomputed.
The token joins a caller in one place, `daemon/control_plane.py::_caller_for_backend`, which
reads the flag off the backend that receives THAT frame and returns a
token-bearing copy; the connection's base `CallerContext` stays tokenless for
its whole life. A transparent respawn is therefore judged on its own: the
handler hands the tokenless base to `_respawn_backend_for_stub`, whose
tool-surface probe and subscription replay decide against the replacement, and
the frames the session forwards afterwards decide against whatever backend now
serves it — so a control plane that died is not a warrant for the fresh process
spawned under its name. A denial for a reserved name is logged at spawn
(`_deny_control_plane`) naming the backend and the condition that failed — no
spec entry, a different binary, different args, a non-empty `PYTHON*` / `LD_*` /
`DYLD_*` variable,
or a root that shadows `kiro_crew` (named in the message, so per-user site-packages
is distinguishable from the local one) — so an
install that trips the check has more to read than every cron tool answering
403. The same reason rides to the denied backend itself: the spawn site records it
as `Backend.control_plane_denial`, `_caller_for_backend` copies it onto the frames
it forwards to that backend as `CallerContext.identity_denial` (`identityDenial`
in the caller block, emitted only when set), and the backend's
`identity_unattested` refusal quotes it. Without that channel the only record was
`logs/mcp-gatewayd.stdout`, which no session surfaces, and the refusal's generic
text pointed at the token and the spec when the cause was neither.

`CONTROL_PLANE_BACKENDS` is named in the daemon itself, in `mcp_gateway/daemon/control_plane.py` (importing
`acp.session_mcp` would put `kiro_crew.agent` on the daemon's boot path; the
set is read from the `mcp_cleanup` leaf instead). It is
a superset of `acp.session_mcp.CONTROL_PLANE_SERVERS`, not a mirror, because the
two answer different questions: `CONTROL_PLANE_SERVERS` decides which servers
every session mounts and which survive a `disabledTools` entry;
`CONTROL_PLANE_BACKENDS` decides who is handed the token. Containment holds in
one direction: a server mounted in every session posts back for that session,
so it needs the token. The opt-in Crew servers are the reverse case --
`kirocrew-dashboard` posts back for the CALLING session (`session_create`,
`session_send`, the folder and tag tools), so it needs the token, but it is
`opt_in`, so naming it in
`CONTROL_PLANE_SERVERS` would mount it in every session and make an operator's
decision to switch its tools off unenforceable. A ratchet test pins that
relationship rather than equality with `CONTROL_PLANE_SERVERS`: it asserts
`CONTROL_PLANE_SERVERS` is
contained in `CONTROL_PLANE_BACKENDS`, pins the token-only extras to exactly
`mcp_cleanup.OPT_IN_BIN_MCP_SERVERS` plus the spec-gated `kirocrew-computer` and
`kirocrew-guide` (always emitted, but still a spec's to withhold, so not mounted
regardless of the spec the way the control plane is), requires every other extra
to be a managed server that is not unconditionally mounted (`opt_in`, or behind a
`spec_gate`), and pins the whole set equal to
`acp.session_mcp.IDENTITY_BOUND_SERVERS` -- the kiro-backend element list that
carries the same token per element -- so the two identity paths grant the same
servers and a new recipient has to update both in the same commit. Because the
opt-in servers are `opt_in`, `_spawns_own_control_plane` asks
`agent.managed_mcp_spec_entry` for the invocation with `include_opt_in=True`,
which skips only the `opt_in` emission disqualifier; a closed `spec_gate` still
yields no invocation, and therefore no token. The stub-strip in
`backend._strip_caller_meta` removes the whole caller block, so a stub cannot
forge a `sessionToken` either. Right after that strip the forward applies the
edition's call meta (`McpToolingProvider.mcp_call_meta`, see
`platform-context.md`): keys of the form `prefix/name` the gateway alone sets
per caller and per spawned launch, so a stub cannot forge those either. A gateway-injected caller also marks the backend
as gateway-hosted: when its dial to the gateway is refused it reports the
outage, whereas the attended CLI's own identity (`kirocrew chat` with no gateway
— no injected caller AND a session key `infer_use_case` classes as `cli` — whose
`_post` returns `refused=True` meaning nothing was executed) falls back to the
direct host store the cron tools always had before the transport was required;
a gateway-minted key with no injected caller is the non-pooled topology and
reports the outage instead.

The kiro-backend element list carries one population `CONTROL_PLANE_BACKENDS`
does not: the builtin app servers that run Kiro Crew's own code
(`session_mcp.builtin_app_identity_launches`). A shipped, builtin-owned manifest
that declares `command: "kirocrew"` (none ships one today; a record that never
adopted may still carry the frozen `mochi:mochi` entry) is pinned by
`bridges._pin_host_cli_command` to the gateway's interpreter and serves through
`mcp_shared`, so it reads the same attested tool policy. kiro-cli mounts it
straight from the spec, and without its own element every call refuses as
`identity_unattested` for session `mcp`. `kiro_control_plane_servers` therefore
re-declares a granted one after the managed servers, with the launch re-derived
from the manifest by `apps.execution.builtin_app_host_cli_mcp_launches` and
pinned exactly as registration pins it, never read from the spec, and with
`PYTHONPATH` and `KIROCREW_HOME` set from that pin over anything the spec
declares. A user app, a shadowed builtin, or a builtin app that ships its own
binary is not Kiro Crew's code and gets no element. gatewayd's set stays the
managed servers: a pooled app server is not handed the token. KAS never reaches
`kiro_control_plane_servers`; its hoist tokens the same app servers from the
same manifest launch (`acp/kas_app_identity.py`, see
[acp-client](../system-specs/modules/acp-client.md)).
On a centrally governed host the per-session element Crew builds for such a
server also carries the gateway's cache-only policy markers, as a managed
server's does, because under a `cc` or `strict` agent tier the harness
environment does not carry them: on kiro through the managed env the element is
built with, on KAS in the tokened element `kas_app_identity.tokened_app_element`
builds, and in the session-level array the other ACP harnesses receive through
`session_mcp_env_refs.with_app_policy_markers`, which marks only an entry whose
`command` and `args` are the shipped launch and drops that entry's own copies
first (goose's `keep_env_references` matches such an element with the marker
keys left out and keeps the element's own marker pairs, reading no gateway or
manifest state, so a `${VAR}` reference still survives onto its disk). Two cases get no markers: a
KAS hoist with no session token, which sends the app element as projected, and
an array entry that is not on the pinned shipped launch. The registered entry
never carries them: its declared env is part of a shared-launch approval.

A server that is NOT Kiro Crew's code can opt into a much smaller grant: a session
LABEL, never the token (`acp/session_label.py`). Its `mcpServers` entry carries
`"x-kirocrew-session-label": true` (an app manifest's entry reaches the spec
verbatim, so an app declares it there), and the server receives
`KIROCREW_SESSION_LABEL` set to the session key, which the dashboard already shows
in its URL. The name is deliberately not `KIROCREW_SESSION_KEY`, a rung of
`mcp_caller.resolve_own_identity`, so the label is readable as a name and as
nothing else. On kiro the label rides a per-session element built by
`kiro_session_label_elements` and appended by `AcpRuntime._session_label_elements`
AFTER `_own_stub_session`, because that method stamps the token onto every element
it is handed; the element re-declares the entry's own `command`, `args` and `env`,
and a declaration it cannot reproduce (anything `native_mount_withholding` names,
an `autoApprove`, an env value holding `${NAME}` or `secret://`) stays native and
unlabelled. On KAS `_project_mcp_servers` adds the one value to the projected entry
after the credential strip and drops the marker from the wire. A session with no
key yet (a warm-pool session) gets no label: a value baked into a process at
start cannot follow a rekey, so absent is the only answer that is never wrong.
Publishing the pid mapping earlier would not do it either: on the shared runtime
one pid hosts several sessions, and the resolver refuses a mapping with more than
one tenant. For the same reason an opted-in server is never broker-pooled: the
declarations read for sharing record the opt-in (`FolderDeclarations.labelled`),
the gateway start's sharing pass skips the name, and the rewrite pass keeps it
per chat on every start whatever `stub_overrides` recorded before the opt-in was
declared (the per-row `can_stub` on the MCP Servers page says so too).

`register_hook` resolves through `require_strict_session_key`. Member hooks
capture their originating execution record before provider allocation; Global
hooks retain their existing no-conversation behavior, except that a caller that
names no session is refused while the gateway holds a record of an `owner_remote`
grant, or does not say whether it does (`remote_turn.unidentified_refusal`, for
every tool in `LEAVES_WORK`). Hook context and display
labels do not retarget that record. Direct and pooled member MCP use the same
ordinary transport contract.

Gatewayd validates the accepted stub's ordinary peer ownership and session
claim, strips client-supplied caller metadata, and injects the admitted caller for
each invocation. Shared backends use a request-local `CallerContext`, including
concurrent tool calls and listings; they never keep a mutable current member on
the process or connection. The gateway resolves that session's canonical
execution record once for each memory request and forwards the frozen binding to
background work.

Member memory requires no additional PID-ancestry proof, HMAC capability or
`X-Member-Session-Proof` header. Direct and pooled MCP follow the same routing
contract. Ordinary transport authentication, broker claim validation and signed
PID-sidecar identity remain intact. An execution record that declares a member
but cannot be resolved fails explicitly instead of becoming a Global V1 call.

An unresolved key is not automatically a refusal. `mcp_computer.py` forwards a
namespace-only key (`unresolved:<shim pid>`, plus the gateway's per-connection
nonce when there is one) and lets the call proceed, because neither strict source
exists for a
GUI-launched kiro-cli on macOS, so gating on identity would make the feature
unusable on its only supported platform. What is lost there is audit
*attribution*, not a control: the trail records a key the prefix marks as
unresolved, which is honest,
where the lenient walk would have recorded a forgeable one.

**2. State belongs in the gateway.** The tool should be a thin forwarder: resolve
the session, then `POST` to a gateway HTTP endpoint that owns the state (usually
in `DashboardState`), addressed by session key plus a per-request id, blocking on
that round-trip if it needs a result.

**3. One stray line costs that line, never the reader.** A shared process makes
its stdio readers shared too, so a line that is not valid UTF-8, not JSON, not a
JSON object, or nested past the decoder's ceiling is dropped and the next line is
read. The line-oriented JSON-RPC readers on either side of a stdio MCP server
(the stdio loop, the Auto-Improvement app's server, the gateway's stdout pump and
pre-init reader, the stub's and gatewayd's frame readers, the app-call
round trip, a script cron's `McpToolClient`) parse through
`kiro_crew.json_line.parse_json_object_line`, which catches `ValueError` (that
covers an integer literal past the int-string digit limit too) and
`RecursionError`, the case a `JSONDecodeError` arm misses, and returns `None` for
anything that is not an object. `None` there never means end of stream. The
discovery probe's stdio reader is the one deliberate difference: it counts only
lines that are not JSON toward its banner cap, so a server printing a JSON
progress counter before it answers is bounded by the probe's timeout like a
notification, not mistaken for a flood. When the probe fails after skipping such
lines (EOF, the banner flood or the timeout), its error carries the last few of
them under a `stdout:` label, ahead of the `stderr:` tail it already appends and
through the same two redactors, because a launcher that cannot start its server
prints why on stdout and exits. The stub's admission wait skips a frame
that is JSON but not an object; text that is not JSON, or `null`, still ends it
as closed (the daemon is not speaking the protocol), and the handshake falls
back on either.

A dropped line may still be a request someone waits on. Every reader that serves
requests (the stdio loop, the Auto-Improvement app's server, gatewayd's
connection reader) answers a dropped REQUEST, one whose head shows a top-level
`method`, that carries a recoverable top-level id with a `-32700` parse error
under that id, instead of leaving its caller to its own timeout while pings keep
the connection looking healthy. A dropped response is never answered: gatewayd's
reader also carries kiro-cli's answers to a backend's own requests, under the
backend's ids, and an error sent under one would answer whichever kiro-cli
request shares the number. The id comes from
`json_line.recover_line_id(line, requests_only=True)`, which reads only the
first and last 512 bytes (`ID_PROBE_BYTES`) for the TOP-LEVEL object's `id`,
never one nested in `params` or `result`: a writer puts the id first or (the
MCP TypeScript SDK) last, and a bounded probe costs the same on a multi-MiB line
as on a short one. A number the probe's edge cuts in half is not read as an id,
and a line that fits in the probe is read by the head scan alone. An id in the
middle of a long line, or a `method` past the head, is not found, and that line
is just dropped.

On the server side `mcp_shared._read_message` returns `SKIP` for each dropped
frame, which is distinct from `None` (EOF), so a `null` line cannot end the
server, and returned per frame, so a busy loop goes back to delivering a
finished tool's result instead of blocking on the next line. Before the busy
loop polls stdin it reads any complete line the buffered reader already holds:
`select` sees only the descriptor, so a ping or a cancel that arrived in the
same read as the line before it would otherwise wait for the client's next
write. On a stream already read as bare JSON a `Content-Length:` line is skipped
as noise. A declared body over
`MAX_CONTENT_LENGTH_BYTES` (the gateway's default read limit) is drained in
bounded reads and answered `-32600` under the id its top-level request object
carries, found at either end. A header whose length cannot be read (a word, a
negative number) ends the stream, logged at ERROR: a client that writes a header
writes its body after it, and with no length that body cannot be delimited, so
every later frame would be read joined to it and answered as unparseable. A
declared length past any drainable size ends the stream the same way, because
draining to it would swallow every later request.

Every message is validated once, before the busy/idle split, so it is served
or refused the same way under load as at rest. `validate_jsonrpc_request`
reports `params` that are present and not an object (absent or `null` read as
`{}`) as a `JsonRpcEnvelopeError` carrying the request's id: such a request is
answered `-32602`, and a malformed envelope (a non-string `method`, a
`jsonrpc` other than `2.0`) `-32600`; a notification is never answered. A
`tools/call` without an object `params` and a non-empty string `name` is
answered `-32602` and audited as a refused call (SEL `tool_call.invalid_params`,
outcome `rejected`, recording the type it got in place of a name), never
dispatched and never audited as an invocation of a tool. Any other exception
while dispatching one message is logged, an id-bearing request is answered
`-32603`, and the loop goes on; a worker thread that cannot start (the scope's
task ceiling) costs that call the same way and leaves nothing behind for the
next pass to join.

On the gateway side the start path is the stdout pump: `Backend.run_stdout_pump`
isolates each line's handling, so a raise anywhere in it (budgeting an image,
spilling, routing, failing a request) costs that line, logged at WARNING; a
raise that ended the pump would fail every co-pooled session with backend-gone
in its `finally`. A line that does not parse is dropped at `DEBUG`, unless it
opens like an object and `json_line.recover_line_id` finds the id of a pending
request at either end of it, which is then failed (WARNING) rather than left to
hang. The probe is the bounded one above and runs inline: bounded, it cannot
hold the shared pump, and through the GIL the whole event loop, on a multi-MiB
line. Only the top-level `id` counts, so a server logging the call
it serves cannot fail that call; an oversize line keeps its first and last 512
bytes for the same probe. A non-string `method` is dropped. When routing a response raises
after it took its pending request, that request still gets an error. Every
failed request is settled by `Backend._settle`, the same code a real response
runs, with a synthetic error: queued `initialize` waiters are answered through
`_fail_init`, an MCP Apps fetch is resolved at once, lease riders and release
waiters are answered and the lease bookkeeping cleared, and the forwarding stub
gets the error. That error is the gateway's, not the server's verdict, so a
`resources/subscribe` settled this way is an unknown verdict, as a malformed
reply is: with nobody routed, the lease is released upstream (as the caller that
took it on an identity-capable server) instead of being read as a refusal and
left live. A `capabilities` that is present but not an object is cosmetic,
so the handshake reads it as `{}` (logged) instead of failing the shared backend
over it, on both the lazy path and `send_initialize`. `prime_initialize` refuses
a backend that is no longer alive even when its handshake state reads ready.

The pump also gives a tool result whose payload is only in `structuredContent`
(a JSON object, `content` empty or missing or without a text block) that object
as a compact JSON text block, keeping `structuredContent` as sent for the
client's `outputSchema` check (`kiro_crew.mcp_structured_text`). The engines
read only `content`, so such a result reached the agent with no output
(Airtable's hosted server answers this way once the client sends
`MCP-Protocol-Version`). A result that already has a text block is left alone.
The step runs first, before the image budget (whose omission notice is a text
block that would otherwise read as the tool's own text) and before the spill
step, so the added text is spilled and truncated
like any other; only a line carrying the `"structuredContent"` key is parsed,
off the pump. The step writes the line in UTF-8, as the text block is, so the
spill step measures the payload's own bytes rather than its ASCII escapes; a
payload holding a lone surrogate, which no UTF-8 encode accepts, is written with
escapes, as the gateway's other line writers do. The KAS remote-server bridge (`kiro_crew.kas_http_bridge`, which
the header bridge and the Crew-owned Connection bridge both run) adds the same
block to what it relays, and a script cron's `ctx.call_tool()` client
(`cron_script_mcp.McpToolClient`) returns that JSON as the result text. A remote
server the engine dials itself is not on any of these paths. Pinned by
`test/test_mcp_structured_text.py`, `test/test_kas_header_bridge.py` and
`test/test_cron_script.py`.

### Reference implementations

Two shapes are both correct; pick by whether the tool needs a value back inside
the same turn.

**`POST` to gateway endpoints that hold the pending future.** The blocking
`ask_question` tool (`mcp_tools/control.py`) with its `/api/agent-ask/*` routes
(`dashboard/handlers/ask_question.py`) is the model: the pending question lives in
`DashboardState._agent_asks` / `_question_futures`, keyed by a client-chosen
`ask_id`, and is addressed to the slot of the ATTESTED session making the call —
the strict internal transport vouches for the `X-Session-Key`, never a body
field. The open refuses a session with no dashboard tab (404) or no attached
client (`clients: 0`) rather than blocking for the full window on a card nobody
will render; the parked call is then watched with every other parked card of its
backend in one long-poll (`POST /api/agent-ask/watch`, `mcp_ask_watch`), reads its own
card on `/wait` once the watch says it ended, pings its keepalive every 60s, and the answer is routed back by `ask_id` from
`POST /api/ask-question/{ask_id}/answer`. A stateful version, parking the pending
question in a module global and trusting env-var identity, would hand the answer
to whichever session the shared process last saw and let a sub-agent's card land
in its parent's slot.

**Return a session directive and let the session-aware consumer apply it.** This
is what `nothing_to_do`, `monitor_start`, `monitor_watch`, `monitor_update`,
`monitor_stop`, `autonudge_stop`, `set_project`, `suggest_followup`,
`reset_conversation`, `chat_tag`, `chat_rename` and `section_marker` do (`session_directive.DIRECTIVE_TOOLS`). The tool validates its arguments and
returns a human-readable confirmation plus a marker line carrying the validated
payload and **no session key**. `_on_tool_result` (`dashboard/chat_turn/tool_results.py`)
decodes the marker, applies the effect against **its own** `slot.key`, then
strips the marker from the stored transcript. Sub-agent isolation is therefore
structural rather than cryptographic: a sub-agent's tool result flows through the
sub-agent's own runner, so it can only bind to the sub-agent's session. There is
no walk to get wrong. The model still reads the marker, so a reply that repeats the
result carries the marker line too; the dashboard's segment flush drops each line
that is only such a marker from the saved reply
(`session_directive.strip_quoted_markers`) and keeps the reply's other lines, and
the channel `TurnDriver` drops the same lines from the streamed reply, as do the native
Slack thread turn, the plain monitor-loop wake, a team-channel agent's post and
`kirocrew chat`. The other turns whose collected text a person reads drop them too: a
cron run's result, the parent's reply to a sub-agent's report, a workflow step's text,
a task step's result, a sub-agent's result, a webhook agent turn's result, an app's
agent turn reply, a side chat or thread reply and the task refine draft. A turn where
no directive tool can run keeps its text as it is: the heartbeat (its allowlist holds
none and its spec pre-grants none), and the prompt optimizer and an app's one-shot turn
(a tool-less agent).

A second, provider-neutral channel covers a backend that emits no
`_meta.kiro` identity. After encoding, the tool reports the CALL (tool name and
raw arguments, never the payload) to `POST /api/session-directive`; the gateway
re-runs the tool on those arguments (`mcp_core.derive_directive`) and parks the
record in `directive_queue.py`, keyed by the digest of the raw call
input. The runner applies it only when `directive_queue.claim` finds a record
whose digest equals the one the turn's own `tool_call` frame carried, parked
during that turn; on such a backend the marker in the result text is display
only. The applier's outcome then replaces the tool's own text on the tool
result the dashboard shows and stores, as on the marker path, and the runner
logs the claim as applied only when `DirectiveOutcome.applied` is set; a
refusal or an error is logged as not applied, with its text. Records are in
memory, expire after `MAX_AGE_SECS` (300 s), and are capped
per session (`MAX_PER_SESSION`) and in total (`MAX_SESSIONS`). The messaging
`TurnDriver` (and the Slack thread's plain wake) claims the same way through
`messaging/directive_tracker.py`: a call with no trusted tool name records the
digest of its `tool_call` frame's raw input, and the final result frame claims the
record parked under it during this turn, through the `claim_parked` that
`messaging.dispatch.build_directive_consumer` binds to the channel session. A
native sub-agent's call is refused and its record retired, and a parent call that
shares a sub-agent call's digest is refused, as in the dashboard runner. The input
is read from the `tool_call` frame only; a backend that sends it on a later
`tool_call_update` (opencode, Claude) is not claimed on a channel turn.

The route's reply also carries `turn_wrote_text`: whether the caller's running
turn has already streamed reply text, read from the open tab showing the session
(`_displaying_slot`, so a Task Runner result chat and a workflow result tab are
found; `_ChatSlot._turn_wrote_text`, set by a non-blank text chunk and reset at
each outermost turn's open and exit; a session with no tab reports False). It is the
one way the stateless tool learns what the turn wrote. `nothing_to_do` passes
`QUIET_END_AFTER_TEXT_REMINDER` as `_emit_directive`'s `after_text`, so a quiet
end called after text tells the model, in its own tool result, that the text was
shown and that a quiet end writes nothing before the call; a turn with no text,
an older gateway or a failed POST leaves the result unchanged. The reminder goes
before the marker line, so the marker is the one `encode` produced. The answer
is read when the tool runs, before the consumer applies the directive, so a call
the applier later refuses (a person's turn) carries it too.

**Terminal directives carry a structured turn-end signal.** One directive is
the turn's intended LAST act — a recorded `nothing_to_do` quiet end
(`session_directive_apply.TERMINAL_DIRECTIVES`); `ask_question` is not a
directive, because it blocks and returns the answers as its own result. The
applier returns a `DirectiveOutcome(text, ends_turn=True)` through
`apply_session_directive_outcome`, and only on the path where the effect landed
(a quiet step recorded): a refusal or an error text leaves `ends_turn` False. Both consumers read that flag — the
dashboard runner skips its empty-response ladder, the channel driver owes no
empty-turn notice — and neither derives it from the outcome prose. The string-returning `apply_session_directive` remains for callers
that need the text alone. `nothing_to_do` exists for the turn-end contract the
base prompt states: after its tool calls a turn ends with a closing text or with
`nothing_to_do`, never by stopping bare after an ordinary tool — a bare stop
keeps the recovery ladder, which is what makes the directive the only sanctioned
silent exit. A sub-agent's contract asks for the closing text alone, because its
parent reads that text and nothing else.
After the call the model writes only the end token its result names
(`session_directive.QUIET_END_TOKEN`), which the ACP layer drops before any
consumer reads the turn ([acp-client](../system-specs/modules/acp-client.md),
"Quiet-end token drop"). Its ONE gate is who opened the turn: it applies on a monitor wake
(`producer_is_self_wake`) or a headless producer (cron, crew runtime, app or
task-runner injection), and is REFUSED (`QUIET_END_REFUSED_USER_TURN`,
`ends_turn` False) on a turn a person opened — a user-facing dashboard turn or
any channel turn, since the channel driver cannot yet tell a human's message
from a loop's wake. The refusal is what keeps a model misfire a visible failure:
the ladder, the Resume control and the channel notice run exactly as before. No
slot or surface gate otherwise (it mutates nothing a wrong identity could
misdirect); isolation from a sub-agent is the same structural isolation every
directive has. The runner stamps `meta.ends_turn = True` on the applied
directive's tool row (persisted, and patched live over `chat_message_update`),
which is the structured fact the interrupted-turn scan reads.

The directive marker is model-visible, since it comes back as tool-result text,
so the consumer defends against forgery by honoring a directive only when the
tool call it arrived under was recorded, from kiro-cli's out-of-band `_meta`
channel, as an MCP-served call whose canonical name (`_meta.kiro.toolName`, with
`_meta.kiro.mcpServerName` equal to `kirocrew-core`) is in `DIRECTIVE_TOOLS`. The
LLM-authored `title` is explicitly not accepted, because a shell command titled
`monitor_start` whose stdout forges the marker must not be honored. The gate fails
closed when `_meta` identity is absent, and refuses native-sub-agent tool calls,
which surface as flat events in the parent's loop but have no independently
bindable slot. The marker is ASCII-only: an earlier invisible-separator prefix was
destroyed by `validation.build_tool_response`, which strips Unicode category `Cf`
from every tool response, so every directive silently failed. A machine-facing
framing token must not depend on characters that sanitizers and normalizers
legitimately rewrite. `encode()` refuses above `MAX_DIRECTIVE_CHARS` (3800), under
the ACP tool-result truncation bound, so an oversized payload fails loudly
instead of losing its trailing marker. The bound covers the whole result: the
confirmation text, the marker and the JSON payload, where a non-ASCII character is
escaped to six characters or more. So the refusal names the largest argument (a field
inside the request when the tool wraps it, as `monitor_update` wraps its fields in
`patch`) and the least number of characters to cut from the end of it, counted at each
character's encoded size. A `monitor_start` cut that changes the
subject the loop infers from its message also changes the confirmation, so it can need
a few more. `monitor_start` and `monitor_update` advertise a message budget of about 1,500
characters (`_MONITOR_MESSAGE_BUDGET_CHARS` in `mcp_tools/control_parts/schemas.py`)
rather than their 8000-character entry bound. `test/test_directive_tool_size_limits.py`
fails when a message of the advertised size stops fitting.

A tail-anchored marker must survive delivery, and a rejection must not be able to
carry one. `validate_tool_args` reports an unknown field by echoing the argument
NAME, which the model chooses, so that name is the injection point for both
problems. A name carrying the sentinel plus a JSON payload plus a newline would make
the REJECTION string decode as a genuine directive under the real tool's
authenticated identity, applying the arguments validation had just refused; the
vouch gate below is what stops that. A very long name would make the transport cut
remove the result's refusal tag, so the decline would read as a lost marker:
`tag_refusal` elides the middle of an over-long text against
`MAX_TOOL_RESULT_CHARS`, the single constant `acp/_dispatch_parts/tool_result_events.py` slices on.
That bound alone is necessary but not sufficient, because the cut runs AFTER
redaction and redaction GROWS text (a credential becomes a longer placeholder,
measured 7,999 chars in and 8,755 out), so `preserve_tail_marker` re-attaches a
marker the cut removed — the same re-injection the MCP App render marker already
gets at that seam, for the same reason: a control token that decides how a frame is
interpreted must not be a casualty of a length cut applied to the frame's prose.

A marker is honoured at that gate ONLY if the emitter vouched for it on the same
dispatch: `_emit_directive` is the one producer of a real marker, so it records a
digest of what it built, `_call_tool` clears that record before every dispatch, and
`refuse_if_markerless` defangs any marker nobody vouched for, including one split by a
control or format character, which `build_tool_response`'s sanitizer would delete and
so make whole again; `neutralize_markers` reads the text on that same view. "Does this look like a
directive?" is not a safe question — a rejection echoing a model-chosen argument
name can imitate one, and a rejected call would then apply the very arguments
validation had refused. Every place `mcp_shared` builds an `"Error: …"` result also
passes the interpolated text through `session_directive.neutralize_markers`, kept as
defense in depth because those strings reach the audit row and the four other
servers' outputs, where no vouch gate runs. That defanging is applied only where the
caller KNOWS the string is not a directive: doing it centrally over every tool
result would defang the real marker too.

`_emit_directive` classifies its OWN output the same way — by the marker's presence,
not by content. Testing `is_refusal(out)` there would match any payload that merely
CONTAINED the refusal token, so a stop whose reason quoted that token would be filed
as a refusal, skip both the publish and the vouch, and have its genuine marker
defanged downstream: the stop would be lost. A gate against imitable content cannot itself be
built on imitable content.

### An `Error:` prose result can also be framed as an MCP error

`build_tool_response` is the single exit point for every tool result. The
`"Error: …"` prefix is what `mcp_shared` derives the SEL audit `outcome` from
(`failed` when the text starts with the prefix, `completed` otherwise), but a
prefix alone says nothing in the wire frame, and a client would have to
pattern-match prose to tell a refusal from an answer.
`cron_script.McpToolClient.call_tool` raises `RuntimeError` on
`result["isError"]`, so a refused cron write must carry the flag or it reads back
as a completed one.

`build_tool_response` takes a keyword-only `is_error`, which adds MCP's
`"isError": True` to the frame. The prose is untouched: the flag is computed from
the RAW result text before sanitization, so a refusal is byte-identical whether it
is flagged or not, and the audit `outcome` derivation does not move.

**The flag is per-server opt-in, not a global.** `run_mcp_stdio_loop` takes
`error_prefix_is_error`, default off, and every `tools/call` result on that loop —
the POSIX worker path, the Windows synchronous path, and the two tool-policy
refusals (unresolved policy, excluded tool) — goes through one nested
`_tool_response` helper so a server cannot be half-converted. `kirocrew-cron` is
the only server that sets it. The other servers keep their frames unflagged
deliberately: each has in-tree callers and model-facing prompts that read
`"Error: …"` prose on purpose, so flipping them together would change what those
callers see.

A server that opts in owes its failure answers the prefix, and the audit half
already held it to that: an answer without the prefix is filed `completed`. The
sharp edge is a REFUSED durable write, because its answer sits one line below the
committed one: a cron mutation whose store call comes back falsey — the row the
ownership gate just saw is gone, a concurrent delete between check and write —
frames beside `"Removed job: <id>"`, so an unprefixed answer there reads as a
completed delete. All four such returns (`cron_update`, `cron_remove`,
`cron_pause`, `cron_resume`) are `"Error: job not found: <id>"`, which is what
`AUTOSDE.yaml`'s `a-refusal-is-not-a-commit` requires. Naming the row there leaks nothing: the gate
has already proved this caller owns it, which is why `_not_found`'s
anti-enumeration wording is deliberately NOT reused post-gate.

Cron's `"Unknown tool: …"` fall-through is the apparent second exception and is not
one — `_call_tool` rejects an unknown name at its argument validation, ahead of
that return, with prose that does carry the prefix, so the unreachable string needs
no marker.

**A directive tool's result either carries the marker, or it is a tagged
refusal — nothing in between.** The consumer cannot otherwise tell a decline from
a marker destroyed in transport: both decode to "no directive", but only the
second is a bug, and the diagnostic for the second is a WARNING
(`session-directive decode FAILED … effect dropped`) whose whole purpose is to
catch a rawOutput-envelope escaping regression. So every marker-less return is
stamped with `_REFUSAL_SENTINEL` and reported at INFO as
`session-directive REFUSED`: `encode()` stamps its own oversized-payload refusal,
and `mcp_core._call_tool` stamps the rest via `refuse_if_markerless()`. That
second producer sits at the OUTERMOST return because argument validation runs in
the dispatch wrapper *ahead of* the handler, so a schema rejection never reaches
code inside the tool that could tag itself. Tagging is diagnostic only and keys on
the tool name alone: the token carries no payload and grants no effect, so it can
change how a line is logged and never what is applied. Two consequences for a tool
author — a directive tool must RETURN its declines rather than raise them (an
exception escapes this return path and reads as a lost marker), and a caller that
sees `decode FAILED` is looking at a transport bug or at a handler that crashed --
the line names both, because a crash also drops the effect and asserting only the
transport cause sends an operator hunting a regression that is not there.
That first rule is enforced rather than left to convention: a parametrized test
drives every name in `DIRECTIVE_TOOLS` with a hostile call and asserts the result
is a marker or a tagged refusal, and its companion asserts the table covers the
frozenset, so a new directive tool fails until it is added. The one raising
dependency these handlers share, `monitoring.targets.normalize_pull_request_target`,
is reached only through one guarded seam (`_parsed_pull_request_target`) for the
same reason: one guard cannot be missed at a second call site.

`FieldSpec.clamp_to_max` is the other half of that: an over-long argument must not
defeat the request it is only describing. `autonudge_stop` and
`monitor_stop` both take a `reason` that selects no behaviour — the applier just
interpolates it into the outcome text and the persisted stop record — so their
`reason` is TRUNCATED to the cap instead of rejecting the stop, and the truncated
value carries a `[... truncated, dropped N chars]` note so the cut is visible
wherever the value travels. `N` counts what THAT cut dropped, including the note's
own cost — deliberately not the caller's original length, which the clamp cannot
know because the field is sanitized before the cap is checked, so one number
cannot honestly stand for both removals. Opt-in per field, and never for a field
the handler acts on: a truncated control input is a wrong control input, and
rejecting is the only safe answer there.

Structured monitoring deliberately splits mutation from inspection.
`monitor_watch`, `monitor_update`, and `monitor_stop` are directives: the
consumer applies them to its authoritative session, so their payloads contain
neither a session key nor a loop id. `monitor_inspect` needs a result in the same
turn and therefore calls the session-bound read route only after
`require_strict_session_key()` resolves, passing that exact key to `_get`.
It projects that response into bounded agent-oriented state (check counts and
accepted wake count, plus only a small failed/pending/unknown name sample),
omitting wake instructions and browser/persistence internals. Inspection reports
unavailable when strict identity is absent; it never falls back to the
process-ancestor resolver. Every structured-monitor tool refusal caused by a
missing or unsupported session binding returns an `Error:` result and writes an
explicit `denied` SEL event; the shared MCP wrapper therefore records the call as
failed rather than completed. The structured tool exposes no caller-declared
evidence scope: requests that need comments or advisory findings route directly
to the finite legacy tool whose agent turn can inspect them.
Structured creation is admitted only from dashboard, Slack, and Discord sessions,
the surfaces with typed wake dispatch and completion correlation. Webex retains
finite legacy prompt loops but refuses `monitor_watch` at both the stateless tool
and authoritative consumer boundaries.
The legacy `monitor_start` descriptor routes supported pull-request readiness
through `monitor_watch`, and which of the two it names as the DEFAULT is the
installation's choice: with `monitoring.prefer_structured_arming` off (the
shipped position) the structured path is offered only when typed provider facts
fully determine the objective, and with it on the structured path is the default
and the legacy loop is the exception. Neither position refuses either tool.
Objectives that require interpreting comments or advisory review evidence keep a
finite legacy loop in both positions instead of claiming the structured probe
observes those facts.

`monitor_watch` and `monitor_update` also take `also_wake_on`, at most three other
pull requests a `github_pull_request` watch waits on (each wakes the session once
when it merges, is closed or is retired as unreadable, and never ends the watch;
[monitor-architecture](../system-specs/modules/monitor-architecture.md#extra-wake-subjects)).
Each entry is parsed by the GitHub target rules before a directive is emitted; on
`monitor_update` the list REPLACES the stored one (`[]` clears it). Another kind,
or a plain `monitor_start` loop, is refused in band from the session-monitor read
the arming preflight already makes, and again by the applier.

`monitor_watch.kind` is the closed set `github_pull_request`,
`gitlab_merge_request`, `azure_devops_pull_request`, and
`bitbucket_pull_request`, all with the `review_ready` objective. Its target is a
canonical provider URL and is parsed against that kind before a directive is
emitted. A later target-only update is revalidated against the retained kind by
the authoritative session consumer.

### A tool result can carry one image

A handler that answers with a `validation.TextWithImage` (a `str` subclass holding
`(base64 data, MIME type)`) gets one `{"type": "image", "data", "mimeType"}` block
after its text block; every other answer is the text block alone. Because the answer
is still a `str`, the `Error:` audit outcome, `refuse_if_markerless` and a parked
call's settle read it unchanged, and only `build_tool_response` unpacks the image.
Any string operation on it returns a plain `str`, so a handler attaches it last. The
one producer is the browser `screenshot` op with `inline: true`
([browser](../system-specs/modules/browser.md)); its image is already inside the
inline-image budget (`imaging.downscale_image_block`), the same budget the MCP
gateway's relay holds a brokered server's image blocks to (`mcp_gateway/image_budget.py`).
The chat's tool row shows the text: when the harness reports the result as its raw MCP
envelope, `acp/_dispatch_parts/tool_result_events._mcp_content_text` skips the image block.
Where either tool-result parser serialises a result object it does not otherwise read
(a kiro-cli `rawOutput.items[].Json` MCP result, the `json` item of kiro-cli's session
JSONL that `AcpClient._jsonl_tool_results` reads back, KAS's flat
`{response, imageBase64Urls, message}` `rawOutput`, codex's `rawOutput.result`),
`_without_image_data` first walks the whole object and replaces every binary payload
it carries, at any depth: the `data` of an `image`, `audio` or `base64` (`source`)
block, with `type` compared without case; an MCP resource's `blob`; each
`imageBase64Urls` entry; and any base64 `data:` URL string. An image value becomes
`[image data omitted]`, any other `[binary data omitted]`. Everything that reads the
parsed `tool_output` gets that text: the Output tab, the transcript row, and a
PostToolUse hook's `tool_response.output`, so a user hook sees the marker where the
base64 was. A result with no such field is serialised byte for byte as before
(`test/test_tool_result_image_data.py`). The scrub does not touch the harness's own
session files (kiro-cli's replay transcript under `<kiro home>/sessions/cli`).

### The one allowed exception: caller-agnostic process caches

A module-level cache is fine when it is keyed on an **external** signature and is
identical for every caller, such as a cache keyed on a file's signature. Never
key a cache, or any retained object, on caller identity, session, or "the last
request I saw".

### A tool that only waits returns a `DeferredTool`

The stdio dispatch loop (`mcp_shared.run_mcp_stdio_loop`) runs **one worker
thread per server**: the part of a call that computes runs there, one call at a
time, while the loop keeps reading stdin to answer `ping`, honour
`notifications/cancelled` and queue the next `tools/call`. A handler that spent
its whole duration *waiting* on that worker -- `wait` sleeping up to 1800s,
`spawn_sub_agents` polling for up to 7200s, `ask_question` long-polling until a
person answers -- parked the worker and every other caller's call behind it. On
the pooled `kirocrew-core` backend that is every dashboard session at once: one
session's `wait` stalled everyone's `memory_recall` for minutes, and because the
loop still answered pings the gateway's wedge detector saw a healthy backend and
never recycled it (the 3-hour hard ceiling was the only exit). A worker pool
would only move the threshold, from one parked call to N.

So a handler that only has to wait does not hold the worker. It does its setup
on the worker (validate, resolve identity or open the card) and
returns a `mcp_shared.DeferredTool` instead of a string. `spawn_sub_agents`
and `spawn_run` step submission too: each step posts one `/api/spawn` member
with the request timeout; `spawn_run` returns its usual receipt after the last
member is handled, and the children's blocking wait budget for
`spawn_sub_agents` starts after submission finishes. A parked batch holds at
most `validation.SPAWN_BATCH_MEMBERS_MAX` members (one name for `spawn_run.tasks`,
`spawn_run.agents` and `spawn_sub_agents.agents`), refused by the schema before
any deferred state is built, because the step retains the member list until
submission finishes; each step is one bounded POST, `_SubAgentsStep` drops its
member list once every member is submitted, and a `spawn_run` that is cancelled
or abandoned mid-submission reports each unsubmitted task lost to its wave
(`_close_unsubmitted`, one bounded attempt from the loop's thread) so the wave
digest closes without the stuck-wave sweep. `workflow_run` and
`workflow_rerun_subtree` park the same way while a start waits on its approval
card (`mcp_tools/workflows._StartStep`, one collect slice per step, each step's
collect sent before its keepalive). Its `cancel` and its `abandon` withdraw the
card, at most once per call and from a short-lived thread, so the loop's thread
waits on it only when no thread can start; `abandon` returns `None` (nothing has started) unless a
collect's reply was lost with no pending answer since, when it answers that the
outcome is unknown, since the lost reply may have started the run. A lost reply to
the first post answers the same.
`artifact_get` and `artifact_revert` park while they read a body, which can take
minutes while the gateway masks a large one (`artifact_body_read.BodyRead`):
the read, and `artifact_get`'s own masking pass, run on the `artifact-read` pool
(4 daemon threads started on the first read, with the caller's context copied onto it). The read starts in the
call's first step, so a call the loop refuses never holds a reader, and each step only looks whether the read
is done. An idle step-pool thread keeps no reference to the call it last ran, so a
finished read's body is freed. A cancel drops a read that has not started; one that
started runs to its end and its answer is dropped. The revert's write runs in the
step that sees the read done, so a revert cancelled during its read writes nothing;
from the moment that step begins the write the revert reports `committed()`, so a
cancel that lands during it is too late and the call is answered and audited as it ran.
The loop registers it
and runs the deferred's short `step()` whenever its `due_at()` has passed. On
POSIX the loop sleeps until the soonest `due_at()`, at most 1 s and at least
100 ms, and a finished step wakes it at once; Windows has no wake pipe and
keeps a 100 ms tick. The call is answered by the step that returns text. A
`step` is one loopback round-trip (a keepalive POST, one pass over a wave's
children, one wait slice), never a sleep, and runs with the call's caller
identity installed as the worker had it. A `spawn_sub_agents` pass asks the
gateway to hold its status reads until the child ends, for at most 2s per pass,
and at most half of the pool's threads sit in such a read at once
(`spawn_parts/wave.py` `_HELD_READS`); a wave past that bound reads without
holding and is stepped again on its 2s interval. Parked asks hold no slice each
(an ask an offloading server ran through `OnStepPool` hands out its parked call's
`watch()` handle):
the loop names them all in watch requests of one `validation.ASK_WAIT_SLICE_SECS`
slice (5s, fixed server-side), at most `WATCH_JOBS` in flight, and a card's own step
is a quick read (`peek`) when its card ended, for its keepalive, or, after a failed
watch request, once a slice for `WATCH_OFF_SECS`. So the gap between two polls of
one card is about one slice whatever the number parked, measured on the real loop
up to the dashboard's 500 live asks, with the watch working, failing, missing, and
beside four held reads (`test_mcp_ask_watch.py`); the dashboard withdraws a card
unpolled for 120s. The pool reserves no thread for the quick steps. Steps run on a small shared pool
(`DEFERRED_STEP_WORKERS`), not the dispatch thread, so a step blocked on a stalled
gateway delays other steps
and nothing else. `notifications/cancelled` for a parked call drops it with no
response and runs its `cancel()` hook (the countdown card is retired, the
question card withdrawn); a cancel that lands mid-step discards that step's
result, unless the call's `DeferredTool.committed()` says the step began a write
a cancel cannot take back, when the call is settled as it ran. Cancel hooks run with the call's caller identity and tenant nonce installed,
and the parked table is bounded by `DEFERRED_PARKED_MAX` (off, main's 64); overflow is cancelled,
SEL-audited as `failed`, and answered with a retryable `-32000` busy error.

With the Runtime Fabric on, every shared Crew backend (`kirocrew-core` and the
`MANAGED_STUB_FOLLOWERS`: cron, guide, mate, panel, dashboard, work, crew-log, debug)
parks EVERY call (`run_mcp_stdio_loop(offload_calls=True)`, `mcp_shared_calls_fabric.OnStepPool`;
off the loop ignores the option and runs each call in turn, as main): its first
step is the whole call, so the tool thread frees at once and the call runs on a
step pool of `OFFLOAD_STEP_WORKERS` (32) threads. One process serves every session,
and on one thread one long call held them all: on a 1000-worker run reports and
briefs waited up to 1680 s behind a conductor's board read and the engine gave up
("fetch failed"), and a batch `work_dispatch` holds its route for up to 300 s. A
call that is itself deferred (`accept_eval` settle, `wait`, `spawn_run`) carries on
as its own steps, and the wrapper hands every hook the call's own tool defines to
that tool, `on_relayed` included: a pooled `spawn_sub_agents` reply is marked
relayed as without the wrapper, so its members play no second turn. Past 32 long calls at once a short call waits for the first of
them to end. One session's calls still take effect in the order it sent them, as on
one thread: a call of a session still in its whole-call step holds that session's
later calls back (`mcp_shared_dispatch_fabric._orders`), and no other session's. A directly
launched server's calls carry no caller block, so no session key, and order as one
session. Such a
server also answers `tools/list` off its read loop (with the switch on only), on its own pool of
`mcp_shared_dispatch_fabric.LIST_STEP_WORKERS` (16) threads ranked by origin like the step
pool: a person's list first. At most `LIST_PENDING_MAX` lists wait or run there; one past
it is answered busy (`-32000`, `retry`). Each list reads the session's tool policy and the app tools
through the gateway, and on the loop a 1000-session restart wave listed one after
another, 133.6 s for the last at a 50 ms gateway, past the engine's connect timeout. A call
whose session's tool rules are not read yet waits for that one read on the same pool, and a
session that read them once does not ask the gateway again ("a shared server keeps a
session's rules by the session", above, which also says how long a call waits while many
reads hang). In either switch position only
`kirocrew-core` reports its calls in flight, as on main: offloading does not opt a server in (the in-flight report, below). `kirocrew-work`'s reads wait main's
30 s, on and off; on, a write ends inside `mcp_work_eval.ROUTE_TIMEOUT_SECS` (55 s, under
`DEFERRED_STEP_STUCK_SECS`).
The SEL `completed`/`failed` row `call_tool_with_logging` writes for a
blocking tool at return is written for a deferred one by the DRIVER, through
`DeferredTool.on_settled`, after the dispatch thread has ruled out a cancel --
never inside the settling `step()`, which runs on a pool thread and could
otherwise write `completed` beside the `cancelled` row a concurrent cancel
produces. Settlement installs the call's caller identity and tenant nonce. Once
the answer is written the driver runs `DeferredTool.on_answered(written)`, with
the same identity installed: `written` is True only when `respond()` reports the
whole frame written to the client's own pipe, and never for a pooled backend,
whose frame lands in the broker; a pooled backend's whole write runs
`DeferredTool.on_relayed(text)` instead, with the same identity
installed. `spawn_sub_agents` marks the children its
reply carries collected only there, on True or as a relayed mark -- never in its
collect step, in `on_settled`, or for an abandonment reply. A relayed mark is
confirmed only when its attempt landed and kiro-cli reported, in the parent's
own session, a completed call with the same reply text (the sub-agent spec's
inline-collection section). For every parent that mark is held
only under the attempt that spawned the child,
the token `(key, task, epoch)` opened at the parent tool's spawn, done read or
landing note and ended by `settle_turn` or `release`, and only an attempt that
landed confirms it (`kiro_crew.parent_turns`). The spawn names the attempt that
held the parent's session, with its prompt in flight, when its request arrived,
and every member of one call names its first member's attempt (`call_id`). A
done read under any other attempt, or after the spawning attempt ended, holds
nothing, so the completion takes normal delivery: a duplicate at worst, and a
loss only in the two windows the sub-agent spec's Residual names. A directive tool's
`refuse_if_markerless` tag is applied to the
settling text the same way, so neither path can tell the two shapes apart. The
pool is `mcp_shared._StepPool`, not `ThreadPoolExecutor`: its threads are
created up front, so `submit` only enqueues and cannot fail after queueing
(`ThreadPoolExecutor` starts threads lazily inside `submit`, after the item is
queued, and a start that fails there leaves an orphan an idle worker runs later
-- for a deferred step, a call just answered with an error consuming an answer
or a collect). The one place a thread start can fail is the pool's construction,
where nothing is queued yet: that fails only the call that needed it, as a
worker that cannot start does, and the pool is tried again on the next tick. A step queued for a thread longer than `DEFERRED_STEP_STUCK_SECS` is
left out of the report like a step holding one that long: every worker is
stuck, so the gateway must be allowed to see it. On a pruned-install exit, a step in flight
is let finish (bounded by `DEFERRED_STEP_STUCK_SECS`) and its outcome delivered
before the remaining parked calls get the retryable error (one the client already
cancelled gets no response, only its `cancel()` hook and a `cancelled` row), because a step can
consume a card's answer or build child results the accepted-result commit then
marks collected; a step still queued at that point (every worker stuck) has its
future cancelled first, so no worker runs it for a caller already told to retry;
a cancel that LOSES to a worker claiming the step means the step is running, and
it is then waited for and delivered like the others. A parked call whose
unrepeatable work happened BEFORE it parked says so through
`DeferredTool.abandon()`, which the loop consults at every moment it answers a
call it will never step again -- the parked table is full
(`DEFERRED_PARKED_MAX`), the step pool cannot start, or the pruned exit:
`spawn_sub_agents` and `spawn_run` return final text naming the
children it already spawned (still running, not to be spawned again), plus the
count of members not submitted yet (only those may be resubmitted), instead of
the retry error or failure, settled through `on_settled` like any other answer; with
no child accepted yet and no transport error indicating unknown acceptance it
returns `None`, since the whole call may be retried. `spawn_run` preserves its
unknown-acceptance warning even without confirmed IDs and reports only the
unsubmitted members as safe to resubmit. An `OnStepPool` whole call still queued
returns `None` (nothing ran); one already running returns
`mcp_shared_calls_fabric.ABANDONED_WHILE_RUNNING`, which says its outcome is unknown, since a
batch `work_dispatch` may already have made items. A hook
that returns `None` (the default) or raises keeps that moment's own refusal. However the loop ends --
EOF, the pruned exit, an exception that escaped -- its `finally` cancels every
still-queued future before the pool's shutdown sentinels queue behind them.
Servicing one parked call and sending the report are each guarded like one
message on the read loop: a failure answers that call (or costs one report) and
the loop keeps serving. `_call_tool` (what a
test, the CLI or a non-loop caller invokes) drives a deferred to completion
inline with `drive_deferred`: from outside the loop a deferred tool is a
blocking one. The loop itself is the same on every platform. Windows
`select.select` cannot poll stdin, so there `_start_stdin_pump` reads frames on
a daemon thread into a queue the loop waits on with the same short timeout; the
worker, the parked-call timer, cancels and ping answers do not depend on how a
frame was read.

**A call still running at EOF.** At stdin EOF the loop waits `_EOF_JOIN_SECS`
(5 s) for the call on the worker, then exits. A call still running then never
gets its answer, so the loop logs one WARNING, `stdio EOF: tool call abandoned;
tool=<name> age_s=<run time> join_s=<wait>`, with no arguments, request id or
result; a call that ends inside the wait is settled as any finished call is
and logs nothing new. On a server that offloads its calls (`offload_calls`, the runtime
fabric on) the same wait, answers and line cover the calls running whole on the step pool
(`LoopFabric.finish_at_eof`); a call parked past that step takes no further one
(`LoopFabric.client_gone`).

**The progress heartbeat.** A parked call whose `tools/call` carried a
`_meta.progressToken` (a string or an integer; `request_progress_token`) gets an
MCP `notifications/progress` every `PROGRESS_HEARTBEAT_SECS` (30s) while it is
progressing (`progress_heartbeat`): its own token, a `progress` count that only
grows, and its current phase as the `message`, which is
`DeferredTool.progress_phase()` (the tool's own `phase`, or a word it names:
`wait` says `waiting`, `ask_question` and the browser's ask say
`waiting_for_answer`, the hand-back `waiting_for_handback`, `spawn_run` and
`spawn_sub_agents` their `submit` / `poll` / `hold` / `collect`). A call whose step is stuck past
`DEFERRED_STEP_STUCK_SECS`, or whose cancel landed, skips that beat. On the pooled
topology the gateway routes the frame to the one stub whose request carried the
token, like any progress notification: each pooled request goes upstream with a
token of its own (`backend_stubs._upstream_progress_token`), since two chats can
send the same one, and the frame reaches the stub with the stub's own token
(`backend_routing._progress_frame`). Each step also runs with
`mcp_caller.current_tool_call_id()` set to the harness call the request was
approved under, so a step's keepalive POST names its call
(`mcp_caller.heartbeat_fields`: `tool_call_id` and `phase`) and the session's
per-call silence timer (`acp-client.md`, "Per-call silence timer") restarts that
call alone. Together they are how Kiro Crew's own long tools stay inside a 5 to 30
minute silence bound without an exemption list; a `wait` whose identity is a guess
still pings with an empty body, which names no call. The keepalive reaches only a
session the gateway's own registry holds (`kiro_crew.keepalive_route`), so a session
held anywhere else (`kirocrew chat`, `kirocrew run`, a sub-agent run on a shared
session) does not time these tools' calls at all, and the oracle and the hard cap
judge them there.

**A person's call goes first.** The loop's queue of calls that arrived while the
worker was busy is taken oldest first within three classes: a caller block saying
`origin: "person"` first, then `origin: "conductor"`, then the rest
(`mcp_caller.ORIGINS`, `CallerContext.origin`, `_take_next_call`). Each queued call's
caller block is parsed once and its rank kept until the call leaves the queue
(`LoopFabric.pending_ranks`). The rank cannot change while it waits: the origin is in the
frame and nothing edits a queued frame, a Stop only cancels the call, and a caller whose
origin changes carries the new one on the calls it sends afterwards. One backend serves every session of the
gateway, and in the 1000-worker run a person's `kirocrew-core` call waited behind
every queued worker call. gatewayd sets the origin, never the caller: from a stub's
Register `start_priority: fg` (`session_servers.attach_stub_start_priority`, kept
when the session's claim names the caller) and from an `http_grant` frame whose
elements carry that priority (`http_session._waited_on_by_a_person`); a session
running one of Crew's conductor specs (`call_origin.CONDUCTOR_AGENTS`, by name) is
`conductor`, carried as `KIROCREW_STUB_ORIGIN` on its elements
(`call_origin.attach_origin`) to the Register frame and the grant. It orders the
queue and grants nothing. With the Runtime Fabric on, a session that owns a work
ledger is `conductor` too (`turn_class`), and a session resumed with `session/load`
is stamped as a new one is (`call_origin.stamp_session_origin`). Off, as on main,
only a new session's stubs carry its start priority, and a resumed one is not
stamped. A stub keeps its origin, a person's start included, for the Register frame it sends after
a reconnect.

**The in-flight report.** A backend whose long calls are all deferred can prove
they are healthy. When the client's `initialize` declared
`mcp_caller.INFLIGHT_CAPABILITY_KEY` under `capabilities.experimental`, the loop
sends `mcp_caller.INFLIGHT_NOTIFICATION` every `INFLIGHT_REPORT_SECS` (30s) while
any call is parked or queued, naming the parked request ids that are not stuck
inside a step (`DEFERRED_STEP_STUCK_SECS`) and the ids still waiting in the
loop's FIFO behind the worker: time spent queued is the queue's, so five slow
synchronous calls back to back do not age the last one past the ceiling. The
call RUNNING on the worker is never named, so its stamp freezes at about its
start and the ceiling bounds how long one call runs. The report is opt-in per
server (`run_mcp_stdio_loop(..., reports_inflight=True)`), and in either switch
position only `kirocrew-core` opts in, as on main: it is the one server there that
parks `DeferredTool` calls, while a server whose every tool is synchronous gains
nothing from the report and would only have its recycle ceiling lowered under its
running call. With the runtime fabric on every shared Crew server runs its calls on
the step pool (`offload_calls`), and that does not opt it in: a whole call that has
held its pool thread past `DEFERRED_STEP_STUCK_SECS` is not named, so a reporting
`kirocrew-cron` or `kirocrew-work` would be recycled about 15 minutes into one stalled
call, where main holds those servers to the hard ceiling. On `kirocrew-core`, which
offloads with the fabric on, a whole call still waiting for a pool thread is the
queue's wait, as a call queued behind main's worker is, and stays named
(`LoopFabric.service_deferred`); a call holding its thread past the bound is dropped,
so a call that never ends still recycles the backend, as on main. The gateway keeps no
age for a call its client cancelled, so a call that waits for what a stuck one holds, its
session's turn or (where every thread is stuck) a pool thread, is not named either and
recycles the backend (`LoopFabric._stuck`). A server that
did not opt in neither advertises the key nor sends the frame, even to a client
that declared it. An opted-in loop advertises the key in its
`initialize` result on every platform; the relayed one (`mcp_listing_gateway`) reads the same `StdioServer.reports_inflight`. The gateway asks for the report on every `initialize`
it forwards (`_inject_inflight_capability`, beside the MCP Apps extension
injection) and in its own prewarm `send_initialize`; `Backend._apply_inflight_report`
consumes the frame off the backend's stdout (it names gateway forward ids, so it
is never routed to a stub and never recorded as an unattributable notification)
and stamps `_PendingRequest.t_progress_ms`. The wedge detector in
`Backend._heartbeat_once` then ages each request from its last report rather than
its start, so a parked `wait` is old but never slow, and a backend that advertised
the report is held to `PROGRESS_WEDGE_CEILING_SECS` (900s) instead of
`HARD_WEDGE_CEILING_SECS` (`SUBAGENT_TIMEOUT_SECS + 300`, about 3 hours): an age
that old on a reporting backend is a worker call that stopped progressing, and no
shipped synchronous tool runs that long on purpose (the longest, Dev Fleet's `pod_up`,
declares a 210s `timeoutSeconds`). A backend that never advertised -- an older install, the Windows
loop -- keeps the long ceiling, because it cannot tell a parked call from a hung
one, and so does every server other than `kirocrew-core`. A forwarded
`notifications/cancelled` marks the pending entry cancelled
(`_PendingRequest.cancelled`). The backend answers a cancelled call with no
response, so the entry ages forever: the hard ceiling skips it, while the
two-condition rule still counts it, so a backend whose pings have also stopped
is recycled as on main. An open `subscriptions/listen` or SEP-3415 `events/stream`
(`_STREAM_METHODS`) is skipped by the ceilings
the same way: a client of the 2026-07-28 protocol keeps that one request open for its
whole session, so its age says nothing about stuck work, while the two-condition
rule still counts it. Notification attribution and the last-stub recycle
(`has_recyclable_in_flight`) still see the entry, so a late progress frame or
log for it routes or drops exactly as for any pending request, and the last
stub leaving after a cancel still recycles a backend whose synchronous tool kept
running. A subscribe or unsubscribe is not marked, because its verdict settles
the shared lease tables: its cancel is not forwarded at all, so the server
answers it and the verdict settles the lease under the stub that sent it, as on
main when a server answers a request it was asked to cancel. The client side is
gated on the declaration because a direct kiro-cli or an older gateway never
asked, and would at best drop the frame as unattributable.

On an identity-capable server, the upstream release of a caller's subscription
to a URI is held while another stub of that caller is routed for the URI, or
while a same-caller subscribe for it is in flight
(`Backend._hold_identity_release`), whether or not anything was cancelled.
This decides the release that falls due on a stub's final unsubscribe
(answered locally when held), its detach, a warm-pool claim's eviction
(`evict_stub_subscriptions`), and the release sentinel's grant of a subscribe
no stub is left to receive. With no such stub routed the first same-caller
subscribe in flight inherits the release (`_PendingRequest.release_owed`). A
grant that routes a stub discharges it, because the caller's one upstream
subscription now serves that stub, whose own departure releases it. A refusal,
an unknown verdict or a grant that routes no stub has the gateway send it as
that caller, unless the rule still holds. The rule is per caller, so a stub of
another caller routed for the URI does not hold the release; a sentinel grant
without caller identity, or for a subscribe with no caller, is released only
when no stub is routed for the URI. While a release is held and no stub is
routed for the URI, an update for that URI is dropped without a hazard,
whichever caller's stub left last.

### Checklist for a new tool

- No module global holds per-call or per-session data.
- Identity never comes from a bare env read. Anything mutating or targeting a
  session resolves it through `mcp_core.require_strict_session_key()`, and the
  module is listed in `mcp_core.REFLEXIVE_TOOL_MODULES`
  (`test_identity_topology.py` enforces both). Read-only paths may use the lenient
  `_resolve_session_key()`.
- A tool on `kirocrew-core`, `kirocrew-cron` or `kirocrew-dashboard` declares its
  display title in `src/kiro_crew/data/mcp_tool_titles.json`. The server serves it
  as the MCP `Tool.title`, and the dashboard and channel task labels read the same
  file for the tool-call row's title. `test_mcp_tool_titles.py` fails when a listed
  tool and the table disagree.
- No string in its `inputSchema` advertises a `maxLength` over
  `mcp_shared_listing.ADVERTISED_MAX_LENGTH_CAP` (1,000,000). The OpenAI Responses
  API refuses a request whose tool list carries a larger one, and the harness
  turns that 400 into an empty reply for the whole session. A tool whose real cap
  is higher advertises `min(cap, ADVERTISED_MAX_LENGTH_CAP)` and enforces the real
  cap itself (`save_goal_report`'s `html`); `test_mcp_tool_schema_max_length.py`
  walks every stdio server's list, nested properties included.
- Its `inputSchema` stays in the portable subset the same test walks. The top level
  is a plain `type: object` with no `anyOf`, `oneOf`, `allOf`, `enum` or `not`, which
  OpenAI refuses there. Each `type` is one name, since Gemini and Vertex read one. A
  keyword outside `PORTABLE_KEYWORDS` (the set the servers use today) fails until each
  provider is checked to take it. Every argument has a description. A type list and an
  undescribed argument predate the walk on a few servers, so `KNOWN_GAPS` lists each
  one on its own line (server, kind, tool, argument path) and the scan must match it
  exactly: a new gap fails, and a closed one fails until its line is deleted. A new
  tool adds neither.
- Durable state lives behind a gateway endpoint keyed by session.
- The tool behaves identically whether it is the only caller or one of many
  sharing the backend.
- A tool that waits -- for a clock, for another process, for a person -- returns
  a `mcp_shared.DeferredTool` from its handler and does the waiting in short
  `step()`s. A synchronous handler bounds every call it makes well under
  `PROGRESS_WEDGE_CEILING_SECS`, or the pooled backend is recycled under it.
- A clear never depends on an empty list or object arriving. Kiro CLI rebuilds
  a call's arguments and drops every container that holds no scalar, plus a
  top-level `null`, so `tags: []` reaches the server as an omitted `tags`. Give
  each clear a spelling that arrives unchanged, a boolean or a list of at least
  one name, keep the empty spelling working beside it, and say which to use in
  the description: `cron_update` `clear_skip_dates: true`, `cron_secret_request`
  `withdraw: true`, `monitor_update` `judge: {"wake_when": "", "quiet_when": ""}`,
  `propose_change` `clear: true` (`folder.steering`) and `clear: [<field>]`
  (`template.update`) and `artifact_update` `clear_tags: true`.

## Troubleshooting

**MCP tools not working.** Check that `~/.kiro/agents/kirocrew.json` contains
`kirocrew-core` and `kirocrew-cron`, that `includeMcpJson` is `false`, then run
`kirocrew doctor` (which checks probe status) and read the live probe results in
the dashboard MCP panel.

**Status stays "Unknown".** The handler auto-triggers a probe for a server it has
no cache entry for, but the result only appears on the next refresh. If it stays
Unknown, the server is failing its handshake: read the dashboard error text or
the gateway log.

**Tools present in Kiro Crew but absent in interactive kiro-cli.** That is correct.
`kirocrew-core` / `kirocrew-cron` / `kirocrew-computer` are agent-scoped and must
not appear in interactive kiro-cli or Kiro IDE sessions. If they do, something
wrote them into a provider global.

**A newly added server does not appear in sessions.** On kiro-cli 2.21.0+ the
running sessions reconcile the agent file themselves and the dashboard skips its
reset (see "Live reconcile" above); a server that stays absent there means the
entry never reached `~/.kiro/agents/kirocrew.json` — check `kirocrew doctor` —
or the watcher failed at runtime, which the skip cannot see: `POST
/api/sessions/restart` is the recovery. On an older kiro-cli, or another
harness, the warm pool holds pre-spawned processes carrying the old config. Use
Apply & Restart or `POST /api/sessions/restart`. `kirocrew config set` restarts
nothing: a config write only changes the defaults new sessions adopt, and MCP
servers are not `config.json` keys.

**`-32602 Invalid request parameters` with empty data, only under the gateway.**
That frame is the Python MCP SDK refusing a request on a session that never got
`initialize` + `notifications/initialized`; the arguments were not lost. It
happens when a pooling multiplexer behind the pipe (the configured command is
its thin client) respawns the real server cold while its own connection stays
up: the gateway sent
`initialize` once for that backend and answers every later stub from its cache,
so nothing re-handshakes the new process. A standalone kiro-cli run works
because it is a fresh connection with a fresh handshake. The backend
recovers by itself (`Backend._retry_after_rehandshake`): on that exact frame, for
a method in `_REHANDSHAKE_RETRY_METHODS`, it re-sends the cached `initialize`
and `initialized` and the request, in one write, once. The gateway log line
`refused ... as not initialized; its MCP session was lost behind the pipe` marks
each recovery.

**Finding a failing tool call.** Every failed `tools/call` through the gateway logs
one WARNING to the gateway log, `mcp tool call failed: server=<s> tool=<t>
session=<k> error=<text>`. Both failure shapes count: a JSON-RPC `error` reply and a
`result` carrying `isError: true`, where the tool ran and reported its own failure.
The same call scores `ok: false` in the call metrics
(`MCP_GATEWAY_CALL_METRICS_PATH`).

## Workflow execution identity

Workflow writes resolve the current strict MCP session and pass that same key
to HTTP. This includes authoring, saved-definition runs, ad-hoc `source` and
`intent` runs, cancellation and subtree reruns. Missing strict identity refuses
the write before HTTP; a lenient ancestor-session fallback cannot authorize it.
Ordinary transport authentication identifies the caller; the captured execution
record selects its member and retention mode. Workflow IDs and template names
do not retarget memory. Run/detail/list/cancel/rerun preserve the original run's
member while applying ordinary execution permissions. Direct and pooled MCP use
the same rule. The deterministic workflow E2E model executes
these real MCP transports through `sandboxed_spawn_argv` and `popen_limited`,
which applies resource limits after exec rather than running Python in a fork
child. Temporary launcher profiles are cleaned up even when spawning fails;
synthetic tool events are not memory-access evidence.

### Compact skill discovery descriptions

Crew-owned `skill_search`, `skill_discover` and `skill_fetch` descriptions keep
local versus public-registry scope, read-only semantics, result limits, explicit
load instructions and the untrusted-content/sibling-file caveat. Full procedures
stay in the skill files rather than in repeated discovery prose. This affects
only the descriptors Crew owns; external MCP descriptions, Tool Search thresholds
and native serialization are unchanged and outside the measured assembly boundary.

Session-bound `skill_search` uses the already-admitted route
`/api/skills/-/discover`, delegating to `/api/skills`' local search branch. Search
and list are a `GET /api/skills/-/discover?scope=installed&q=...`; the exact-key
read POSTs a JSON body (`scope`, `q`, `action`, `key`, `capacity`, plus `offset`
and `limit` when the caller pages) to the same path, so a long or escaped key
never hits the HTTP request-line limit. No authentication paths or policy controls are expanded. The
server resolves only that session's project, applies the catalog's repo-scope
filter and identical-content deduplication, and loads confined project bodies
through `SkillsLoader.load_skill` with a shared 24,750-byte read allowance.
Those results contain safe names and content, not live project paths. Sessionless
CLI search remains global-only. Mixed CJK/English keywords use memory's existing
CJK-pair tokenizer. Native tool schemas and Tool Search thresholds are unchanged.

`skill_search` supports scoped `search`, paginated `list` and exact-key `read`. The
gateway resolves scope from the signed session, never a model-supplied agent name.
Without signed identity it uses the global installed catalog. Incremental indexing
reports incomplete recall explicitly; list/read remain available during refresh.
A read delivers at most one response's worth of body; a larger body is refused
with its size and read in whole-line pages through the same `offset`/`limit`
parameters, each page stateless and sized by the gateway to the capacity the
tool derives from its own response framing, and a refused read names which of
three reasons stopped it (outside the scope, unreadable, over the capacity).
In a goal conductor's chat, or a Bot's own chat that holds session control, whose
worker loads a different set, a search with no match, a read outside the scope and
the end of a list also say so and name `worker_capabilities` (the route's `worker_scope`,
`worker_capabilities.loads_through_a_worker`; `test/test_skill_search_worker_scope.py`).
See [memory, skills and hooks](../system-specs/modules/memory-skills-hooks.md).

### Codex session-control delivery

Eligible Codex sessions receive the dashboard server through their verified
per-session projection on create and resume; see [providers](../system-specs/modules/providers.md#codex-dashboard-session-mount).
The managed launcher is reconstructed before identity is attached, and broker
claims retain their per-session ownership checks. A global dashboard entry has
no verified session identity and cannot grant access by its name alone.

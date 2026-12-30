# Agent MCP servers and skills: who gets what

Which MCP servers and skills each of the four Crew-written agents mounts, and
whether an MCP server or skill the user installs later reaches it. The four are
the conductor and worker in conductor mode, and a crewmate's (mate's) conductor and
worker. Mechanism detail lives in [crew-mode](../system-specs/modules/crew-mode.md)
and [mcp.md](mcp.md); this page is the summary table and where each answer is
decided.

The rule behind this table is a recorded decision that future changes must
follow: [conductors stay simple, new MCP servers and skills go to workers](../decisions/2026-11-04-conductors-stay-simple-and-new-abilities-go-to-workers.md).
A change that adds capability to a conductor, or binds conductor mode or mates back
to custom agents, needs an explicit owner decision.

| Agent | MCP servers | New server from the MCP page? | Skills | New skill? |
|---|---|---|---|---|
| The conductor in conductor mode (`kirocrew-conductor`) | Crew's own: `kirocrew-core`, `kirocrew-dashboard`, `kirocrew-work` | No | Its fixed mapped list | No |
| Conductor mode worker (`kirocrew-worker`) | Its spec: same as the default `kirocrew` agent. Dispatched by a conductor: Crew's own plus the ones the conductor names | Yes, when named | Whole catalog (or the default agent's mapped set) | Yes |
| Mate conductor (`kirocrew-mate-conductor`) | In its spec: `kirocrew-core`, `kirocrew-cron`, `kirocrew-guide`, `kirocrew-mate`, `kirocrew-work`. Per session: `kirocrew-dashboard`, `kirocrew-panel` | No | Its mapped skills; this release also the user's (deprecated) | This release: yes. Next: no |
| Mate worker (`kirocrew-mate-worker`) | Platform servers + that mate's own additions | Only when added to that mate | Worker base + that mate's own additions | Only when added to that mate |

## The conductor in conductor mode

- **MCP servers.** Every conductor spec's `mcpServers` is rebuilt to exactly
  the Crew servers on every install pass
  (`_conductor_mcp_servers` in `src/kiro_crew/agent_materialization/conductor_agents.py`),
  so a server installed on the MCP page does not reach it. The one way to add
  a server is an approved per-template addition, kept outside the spec file in
  `src/kiro_crew/template_mcp_additions.py` and merged ADD-only by
  `_merge_template_additions` in the same installer. On claude, codex, pi and
  opencode a chat on one of these conductors (`INSTALLER_MERGED_TEMPLATES`: the
  pipeline and security conductors too) also starts none of the servers in that
  harness's own user or project config, as a Bot's own chat does (below).
- **Told its worker's servers.** Each turn's context can carry a `[WORKER MCP]`
  block naming the worker's MCP servers with one short description each
  (`src/kiro_crew/context_assembly/worker_mcp.py`). That is text only: no
  mount, grant or tool schema reaches the conductor. A Bot's own chat gets the
  same block for its worker.
- **Skills.** `_conductor_spec` maps the skills its prompt names
  (`goal-conductor`, `dashboard`, `widgets`, `living-ui`, `artifacts`) with
  `skill_resources.map_prompt_skills`. A mapped agent loads only its mapped
  skills (`agent_skill_globs` in
  `src/kiro_crew/agent_discovery_parts/skill_scope.py`), so a new skill does
  not reach it.

## Conductor mode worker

- **MCP servers.** The worker mirrors the default agent's `tools`,
  `allowedTools`, `excludedTools`, `mcpServers` and `model`
  (`src/kiro_crew/agent_materialization/worker_agent.py`), so a server installed
  on the MCP page reaches its spec as it reaches `kirocrew`. A worker a goal
  conductor dispatches gets Crew's own servers plus the ones the conductor names
  (`session_create(mcp_servers=...)`); naming none gives it `kirocrew-core` and
  `kirocrew-work` only, on that
  worker's record ([session-control](../system-specs/modules/session-control.md)).
- **Skills.** It carries the default agent's `skill://` mappings
  (`_mirror_worker_skill_resources` in the same file). With none it is a
  whole-catalog template (`WHOLE_CATALOG_TEMPLATES` in
  `src/kiro_crew/agent_discovery_parts/skill_scope.py`) and sees every skill in
  the catalog, a newly installed one included. Its triggers fire only over a
  list its conductor passes (`session_create(skills=...)`), which narrows
  matching and nothing else ([context-management](context-management.md)).

## Mate conductor

- **MCP servers.** `_install_mate_conductor_agent` in
  `src/kiro_crew/agent_materialization/service_agents.py` keeps only the
  servers `mate_worker.conductor_mcp_servers` names (the gateway's own
  `agent._MANAGED_MCP_SERVERS`, in `src/kiro_crew/mate_worker.py`), turns
  `includeMcpJson` off and never reads the mate's own file. A user server
  reaches the mate's worker only. On claude, codex, pi and opencode a Bot's own
  chat also starts none of the servers in that harness's own user or project
  config, as its worker does: claude runs it with `strictMcpConfig`
  (`acp/client_claude_session.py`), codex turns the `config.toml` servers off for
  it from codex-acp 2.8.0 (`acp/harness/codex.py`), pi leaves its built-in MCP
  support out (`acp/harness/pi.py`), and opencode's inline config switches off each
  server its own config mounts, read back like the rest of its seed; a release that
  does not load that switch-off keeps them and the log says so
  (`acp/harness/opencode.py`; no Bot worker runs there).
- **Which servers, by name.** `agent._MANAGED_MCP_SERVERS`
  (`src/kiro_crew/agent.py`) lists `kirocrew-core`, `kirocrew-cron`,
  `kirocrew-computer`, `kirocrew-dashboard`, `kirocrew-work`,
  `kirocrew-crew-log`, `kirocrew-debug`, `kirocrew-panel`, `kirocrew-guide`,
  `kirocrew-mate` and `kirocrew-secrets`. The spec is filtered from the default
  template, which skips the `opt_in` entries (`kirocrew-dashboard`,
  `kirocrew-work`, `kirocrew-crew-log`, `kirocrew-debug`, `kirocrew-panel`,
  `kirocrew-secrets`) and `kirocrew-computer` while its `spec_gate` is closed.
  So the spec carries:
  - `kirocrew-core`, `kirocrew-cron`, `kirocrew-guide`, `kirocrew-mate`;
  - `kirocrew-work`, added by `_mount_work_ledger`.
- **Mounted per session, not in the spec.** For a member session key only,
  `src/kiro_crew/acp/client_mcp_array.py` appends two servers named in
  `src/kiro_crew/members_parts/member_sessions.py`:
  - `kirocrew-dashboard` (`MEMBER_DISPATCH_SERVER`), switched by
    `agent.member_dispatch`;
  - `kirocrew-panel` (`MEMBER_PANEL_SERVER`), switched by `agent.crew_panel`.
    It carries `dashboard_fields`, `dashboard_write`, `dashboard_save` and
    `dashboard_apply` (`src/kiro_crew/mcp_panel.py`), which run the mate's
    Dashboard tab.
- **The two conductors differ today.** The mate conductor's spec has
  `kirocrew-cron`, `kirocrew-guide` and `kirocrew-mate`, which the conductor mode
  conductor's lacks. In conductor mode the conductor's spec has `kirocrew-dashboard`,
  which the mate conductor gets only per session. Conductor mode's list is built
  by `_conductor_mcp_servers`
  (`src/kiro_crew/agent_materialization/conductor_agents.py`); the mate's by
  `_install_mate_conductor_agent`
  (`src/kiro_crew/agent_materialization/service_agents.py`).
- **Skills.** Where its spec mounts the work ledger, the same installer maps
  `goal-conductor`, `dashboard` and the skills the widget pointer in its
  `prompt.md` contract leads to (`skill_resources.WIDGET_POINTER_SKILLS`). While the
  `decision_cards` preview is on, a mate's own chat also reaches the `decision-cards`
  skill, whatever agent the mate is bound to: no spec maps it, `session_skill_globs`
  adds it (`decision_cards_note.scope_with_skill`). The
  intended scope is that mapping alone, as on the conductor in conductor mode. This
  release is a one-release deprecation:
  `skill_scope.MATE_CONDUCTOR_INHERITS_USER_SKILLS` is on, so
  `skill_scope.mate_conductor_scope` still adds the user's `~/.kiro/skills` and a
  workspace `.kiro/skills`, on kiro-cli and on KAS (`agent_skill_globs`;
  `_spec_globs` in `src/kiro_crew/acp/kas_skill_scope.py`). No session-start
  notice names these skills: a skill to keep is added in the mate's Abilities.
  The next release turns
  the flag off and removes it; `test/test_mate_conductor_agent.py` and
  `test/test_mate_conductor_parity.py` already pin that scoped behavior with the
  flag off.

## Mate worker

- **MCP servers and skills.** The base is the source-defined
  `kirocrew-mate-worker` spec (`_install_mate_worker_agent` in
  `src/kiro_crew/agent_materialization/service_agents.py`). At spawn the mate's
  own file, `~/.kiro/mates/agents/<id>.json`, is layered on top:
  `mate_worker.worker_additions` reads its `mcpServers`, `resources` and
  `skills`, and `mate_worker.merge_worker_spec` adds them to the base, then
  applies the governance ceiling (`src/kiro_crew/mate_worker.py`). A server the
  file declares is callable only when the file's `tools` select it (`@server`,
  `@server/tool`, or `*`; `mate_worker.server_selectors`); one declared with no
  selector is mounted with no tool, and the capability catalog counts it as one
  the worker lacks. An enabled app's server in that file (one whose declared name
  has no `/`) launches with the line the gateway registers for it now, not the
  line copied when it was added; every other server keeps the line its file
  recorded
  (`docs/system-specs/modules/crew-mode.md`, "Conductor and worker").
- **When the mate's owner lets its workers conduct** (`agents.<name>.worker_conducts`,
  off by default). A worker the mate's own thread opened then also gets, at
  session start: the dashboard session-control server as a session-level entry,
  the way the thread gets it (`members.mounts_session_control`, never from the
  spec); the conductor-mode dashboard grants, the conductor's work-ledger
  grants and the `worker.conducts` prompt piece on its projected spec
  (`mate_worker_conducts.conducting_worker_kit`, through the governance ceiling
  and the mate's own revocations and held limits); and the `goal-conductor` skill mapped
  only when the spec already maps a `skill://` entry, since an unmapped worker
  reaches the whole catalog, that skill included. A worker a worker opened, and
  every worker of a mate whose switch is off, gets none of it
  (`docs/system-specs/modules/crew-mode.md`, "A Bot's worker conducts only when
  its owner says so").
- **How a new server or skill gets there.** Only by adding it to that mate:
  in chat, when the mate asks with `request_capabilities` and the user applies
  the card (`src/kiro_crew/mcp_mate.py`), or in the mate's **Abilities**
  section. That section's **Comes with** band is the worker base and is
  read-only; only the **Added to** band, the mate's own file, can change
  (`src/kiro_crew/mate_capabilities.py`). Installing a server on the MCP page,
  or a skill in `~/.kiro/skills`, does not add it to any mate's file.
- **When the mate chose no skills.** Neither the base nor the mate's file then
  maps a `skill://` entry, and the answer depends on the harness
  (`agent_skill_globs` and `session_skill_globs` in
  `src/kiro_crew/agent_discovery_parts/skill_scope.py`):
  - on kiro-cli, the worker gets the trees kiro-cli lets an agent inherit:
    `~/.kiro/skills` and a trusted workspace `.kiro/skills`
    (`inherited_skill_globs`). Crew's other skill folders are not in that scope.
  - when neither tree exists, or on any other harness, the scope is empty and
    `kirocrew-mate-worker` is a whole-catalog template, so it sees the whole
    catalog.
- **How a conductor learns what its worker reaches.** A conductor's own skill
  scope does not hold its worker's, so a skill only the worker reaches is one
  the conductor cannot see. It asks `worker_capabilities` with a `query`: the
  answer names the matching skill keys in the worker's scope and the installed
  ones outside it, with who adds one
  (`src/kiro_crew/dashboard/handlers/worker_capabilities.py`,
  `_worker_skill_keys`). Keys only; no skill is loaded into the conductor.
  When its own `skill_search` finds nothing, that answer names
  `worker_capabilities`, so a miss is not reported as "not installed".
  For a skill the user names that the conductor cannot load itself, it asks
  first. When the answer shows the worker can load the skill, it writes the
  name in the brief with what the user said about using it, never the skill's
  content or a substitute. When the skills could not be read it asks again
  once; otherwise it tells the user what the answer says
  (`conductor.operating_mode`, goal-conductor's `references/dispatch.md`).

## New chats and open chats

A session mounts its servers and skills when it starts, so an addition always
reaches a **new** chat. An open chat needs more:

- **MCP page writes.** On kiro-cli the running session picks up the changed
  spec through its own file watcher; on KAS Crew re-sends the agent at the next
  turn boundary; other harnesses either relaunch with the conversation kept or
  are reset (`ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD`,
  `ACP_BACKENDS_MCP_WIRE_REINJECT`, `ACP_BACKENDS_MCP_RELAUNCH_RELOAD` in
  `src/kiro_crew/agent_sdk/backends_mcp.py`). A remote OAuth server also needs
  a drained warm pool ([connecting-remote-oauth-mcp-server](../guides/connecting-remote-oauth-mcp-server.md)).
- **A mate's additions.** The gateway reloads that mate's running worker with
  the conversation kept, once it is idle
  (`src/kiro_crew/dashboard/crewmate_worker_reload.py`).
- **Skills elsewhere.** An open chat's skill list was built at its start. Use
  the tab menu's **Reload session**
  (`reload_slot_session` in `src/kiro_crew/dashboard/chat_api/session_relaunch.py`), or
  start a new chat.

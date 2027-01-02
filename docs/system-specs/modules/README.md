# Module specs

One spec per backend subsystem. **These are change-control contracts:** read the
spec for the subsystem you are touching before you change it, and update it in the
same commit when you change what it documents.

This is also the on-demand load target for an AI session. The routing table in
[`../../../AGENTS.md`](../../../AGENTS.md) maps a subsystem to its spec here, so an
agent loads only the one it needs.

## Core runtime

| Spec | Subsystem |
|---|---|
| [acp-client.md](acp-client.md) | The ACP JSON-RPC clients that drive supported harnesses: dedicated and shared transports, framing, timeouts, and the backend seam. |
| [providers.md](providers.md) | The `LLMProvider` interface, the `AcpProvider` the factory selects, and how a backend id is chosen. |
| [agent-host-contract.md](agent-host-contract.md) | What every known agent backend supplies besides speaking ACP: agent layout, session store, identity, sandbox, MCP delivery, billing, permission engine, auxiliary runtimes, and the new-provider checklist. |
| [claude-code-provider.md](claude-code-provider.md) | Claude Code as a selectable ACP harness: the live spawn path, the two binaries it needs on the machine, and the MCP gap a Claude session still carries. |
| [harness-parity.md](harness-parity.md) | The invariants keeping the Kiro harness first-class while other harnesses are adapted, and the test pinning each. |
| [harness-onboarding.md](harness-onboarding.md) | The sequence a new ACP harness walks to land: vocabulary, capability decisions, spawn path, handshake, install probe, selectability, and what a live harness additionally touches. |
| [model-fallback.md](model-fallback.md) | The throttle-exhaustion model fallback (`agent.fallback_model`): trigger, shared walk, sticky restore, visibility — plus the single-message content-filter refusal fallback (`agent.refusal_fallback_model`). |
| [session.md](session.md) | Sessions, slots, session keys, the warm pool, and PID tracking. |
| [runtime-ownership.md](runtime-ownership.md) | Who owns an agent process: the lease and tenancy tables, the one kill gate, death classification, the kernel-versus-registry reconciler, and the pid-reader guards. |
| [history.md](history.md) | Conversation persistence, JSONL rotation, and transcript search. |
| [session-summary.md](session-summary.md) | Intent-level session summaries: the sidecar cache, extraction, and the turn-end pass. |
| [member-event-log.md](member-event-log.md) | Per-member append-only event log, its four projections, the whole-value push frames, and load-time closers behind the Members page. |
| [session-work-ledger.md](session-work-ledger.md) | Per-session durable work state (goal, phase, tried, artifacts) on disk, its MCP tools, and monitor-loop snapshot injection. |
| [shared-crew.md](shared-crew.md) | Multi-person Crews. So far: the `dashboard.shared_crew` config section and its defaults. |
| [crew-log-core.md](crew-log-core.md) | Append-only per-crew and per-session crew logs: the wire format, type ownership and guest namespacing, the torn-tail rule, and the session-log compatibility rule. |
| [crew-log-emitter.md](crew-log-emitter.md) | The flag-gated writer that turns the ACP turn lifecycle into an append-only per-session `log.jsonl`: which facts are recorded, from which call site, and which are deliberately not. |
| [crew-log-projection.md](crew-log-projection.md) | The six session folds (`status`, `usage`, `timeline`, `tools`, `approvals`, `subagents`), their resumable checkpoints, the paged `crew-log` reads with refs resolved, and the `session_projection` push. |
| [file-search.md](file-search.md) | The `@`-mention file/folder search: index, ranking, `kinds` filter, and the sensitive-path symmetry. |
| [session-storage.md](session-storage.md) | What sessions cost on disk, and the user-initiated trash that reclaims it. |
| [session-control.md](session-control.md) | One chat session opening, stopping, and reading another. |
| [config.md](config.md) | The config schema, defaults, loading, and live reload. |
| [cli.md](cli.md) | Every CLI command, the gateway flags, and the test harness. |
| [heartbeat.md](heartbeat.md) | The liveness heartbeat and its restricted tool allowlist. |
| [metrics.md](metrics.md) | Duration histograms, system metrics, and the loop-stall watchdog. |
| [sel.md](sel.md) | The security event log: what is audited and how it is signed. |

## Security and platform

| Spec | Subsystem |
|---|---|
| [security.md](security.md) | Sensitive paths, denied commands, credential redaction, the sandbox, and the keystone. |
| [route-access.md](route-access.md) | The action name and stability tier a gateway route can declare: the route table (few entries so far) and the shrink-only baseline of unlabelled routes. |
| [file-diff.md](file-diff.md) | The file viewer's any-size, any-format diff: the `/api/file-diff/*` routes, bases, the owner/OFF no-redaction rule, formats, reasons and the cache. |
| [dashboard-token-auth.md](dashboard-token-auth.md) | Signed, IP-pinned dashboard tokens, session TTLs, and the refresh chain. Owns the mechanism; `security.md` owns the threat model. |
| [governance.md](governance.md) | The two-level governance model, the scope catalog, and the PreToolUse gate. |
| [platform-context.md](platform-context.md) | The Composed Platform Providers seam, edition resolution, and signed-plugin admission. |
| [computer-use.md](computer-use.md) | Native desktop GUI automation, its keystone opt-in, and the in-band refusals. |
| [kas-auth.md](kas-auth.md) | KAS-mode auth: the Kiro OIDC login/refresh/storage lifecycle Kiro Crew runs itself when there is no kiro-cli. |

## Agents and orchestration

| Spec | Subsystem |
|---|---|
| [subagent.md](subagent.md) | Spawning background workers, result delivery, and orphan recovery. |
| [adaptive-concurrency.md](adaptive-concurrency.md) | The adaptive concurrency controller: a runtime execution cap that starts at the user's ceiling and is halved only on corroborated work-failure evidence (never loop lag or memory), and the MCP daemon's spawn-gate capacity, cut on critical memory or failing/slow backend inits with pause-and-probe on critical memory; each +1 per clean window; provider throttling scoped to its dependency channel. |
| [taskq.md](taskq.md) | The durable task queue under every accepted unit of work: `tasks.db`, the validated state machine, write-before-ack, atomic claim with lease and generation fencing, the bounded dispatch window, legacy import and reconcile-first boot. |
| [monitor-architecture.md](monitor-architecture.md) | The paradigm every monitoring loop follows: the seven layers, the plural probe contract, level-triggered decision, versioned state, and how to add a new monitored kind. Umbrella over the two implementation specs below. |
| [agent-interrupt-controller.md](agent-interrupt-controller.md) | `kiro_crew.irq`: masking, coalescing, epoch resets and an error backstop, so a cheap probe interrupts an expensive agent turn instead of the turn polling. Also the app-facing probe SDK. |
| [babysit-pr-watch.md](babysit-pr-watch.md) | In-gateway PR watch for babysit loops: `monitor_watch` or a finite `monitor_start` loop; `PrWatchProbe` fetches the pull request each tick and the wake judge decides whether to wake the owning session. No script-cron driver. |
| [event-watch.md](event-watch.md) | Watches in Settings > Webhooks: the gateway polls GitHub, GitLab, a command, a file or an MCP tool and delivers one message for what is new. Sources, store, failures, invariants. |
| [task.md](task.md) | Task models and state. |
| [taskrunner.md](taskrunner.md) | The execution engine that runs a task spec to completion. |
| [workflows.md](workflows.md) | The dynamic-workflow engine: the frozen `ctx` contract, the event stream, budgets, and the named conformance gates with the test pinning each. |
| [kas-workflows.md](kas-workflows.md) | Kiro Workflows on Kiro Agent's own engine: the `agent.kas_workflows` gate, the run mirror, the runtime sink, which chats get the surface, the router's launches, observe and reconnect turns, step approvals and questions, which chat a run belongs to, boot recovery from Kiro Agent's run lists, the dashboard's `/api/workflows/kas/*` routes and their client in `website/src/components/workflows/kas/`. |
| [decisions.md](decisions.md) | The Jev decision seam: `decisions.enabled` as the only opt-in, session-key sampling through `decisions.bucket`, the scrub-before-send refusal, `skills.select` as the one integration that consumes an answer (with the word-overlap result as its fallback), and the basic call-metadata log. |
| [crew-mode.md](crew-mode.md) | Crews: the config record, `select_crew` roster and binding, model and workspace resolution, the Crews UI, and the record of the retired `"crew"` slot mode (the old Crew Mode). |
| [pipeline-conductor.md](pipeline-conductor.md) | The `kirocrew-pipeline-conductor` agent and its skill: the generated spec's permission narrowing, the three deterministic scripts, the patrol cycle, and what the RFC leaves unbuilt. |
| [persistent-agent-channels.md](persistent-agent-channels.md) | Long-lived channels for multi-agent collaboration. |
| [channel-history.md](channel-history.md) | The channel history buffer. |
| [channel-host.md](channel-host.md) | Chat apps served as channel MCP servers, off by default: the bot's stdio facade and per-key tool list, the events shim that steers new messages into a session, credentials and lifecycle. |
| [bot-subscription-parity.md](bot-subscription-parity.md) | What must hold before a Bot owns what it listens to: who controls an MCP event subscription, every reader and when it acknowledges, Slack routing and trust per case with the test pinning each, and what is not measured. |

## Memory and knowledge

| Spec | Subsystem |
|---|---|
| [memory-skills-hooks.md](memory-skills-hooks.md) | The memory layers, embeddings, lessons, skills, and hooks. |
| [knowledge.md](knowledge.md) | The knowledge graph and local knowledge search. |
| [onboarding-import.md](onboarding-import.md) | Importing existing content at onboarding, and its embedding cost. |
| [learn-cron-dashboard.md](learn-cron-dashboard.md) | Lessons, cron scheduling, and the dashboard handlers that expose them. |

## Channels and messaging

| Spec | Subsystem |
|---|---|
| [messaging.md](messaging.md) | The channel-neutral contracts: approvals, streaming, the mid-turn queue, and cooperative cancel. |
| [slack-gateway.md](slack-gateway.md) | The Slack gateway, its event dispatch, Block Kit rendering, and the `action::` inline-action value protocol. |
| [stt-streaming.md](stt-streaming.md) | Live dictation in the composer: the three providers, the WebSocket frames, the local recognizer's endpointing and partial pipeline, and the model download. |
| [voice-streaming.md](voice-streaming.md) | Streaming voice replies, and the text normalization applied before synthesis. |
| [turn-complete-chime.md](turn-complete-chime.md) | Audio when a conversation stops or requires input, with intermediate work kept quiet. |

## Apps and UI surfaces

| Spec | Subsystem |
|---|---|
| [app-kit-platform.md](app-kit-platform.md) | App contracts: MCP scoping, agent JSON composition, permissions, and dependencies. |
| [plugin-import.md](plugin-import.md) | Converting a manifest-declared plugin package into an installable app: manifest discovery, per-kind mapping, root containment, and what is reported instead of converted. |
| [agent-plugins.md](agent-plugins.md) | Discovering and validating installed Agent Plugins (agent-plugins.org 1.0.0) from the shared `~/.kiro/powers` tree: states, manifest, skills and `mcp.json` rules; the converter; the owner's read-only list, and what is held until the rulings. |
| [harness-plugin-mapping.md](harness-plugin-mapping.md) | Where other harnesses' plugin contribution kinds land -- an existing extension point, a converter, or nowhere -- and the reason per kind. |
| [mcp-apps.md](mcp-apps.md) | Apps that surface as MCP servers. |
| [mcp-shareability.md](mcp-shareability.md) | Predicting which MCP servers can share one backend, from local evidence. |
| [mcp-gateway-backend-replacement.md](mcp-gateway-backend-replacement.md) | Validating a replacement MCP backend's tool set before a live session adopts it. |
| [mcp-gateway-daemon-lifecycle.md](mcp-gateway-daemon-lifecycle.md) | The MCP gateway daemon has one owning gateway and one code revision: owner-liveness self-exit, the fingerprint adoption gate, the CLI stop, and the stale-backend diagnosis. |
| [mcp-probe-quarantine.md](mcp-probe-quarantine.md) | A durable consecutive-probe-failure count per MCP server, surfaced on its dashboard row with a reset control. The unmount half is deferred; the spec records why. |
| [app-notifications.md](app-notifications.md) | How an app publishes a notification to the local bus, and the two shipped producers. |
| [artifacts.md](artifacts.md) | Artifact identity, versioning, and the companion chat panel. |
| [dashboard-templates.md](dashboard-templates.md) | A dashboard page shipped with its own typed contract, provider and parity gate: the three invariants, the fold menu the numbers come from, and why a publisher writes sentences and never numbers. |
| [dashboard-instances.md](dashboard-instances.md) | One Bot's own copy of a template: the registry it adopts from, why a rollback moves the version forward, the four states and why two of them are not one, and the history that is a crew-log fold. |
| [prompt-optimizer.md](prompt-optimizer.md) | Rewriting a draft prompt on demand, and the paste-forwarding surface. |
| [steering-viewer.md](steering-viewer.md) | Reading, creating, editing and deleting the steering files a session loads, and the declared-`inclusion` reporting. |
| [turn-stats-footer.md](turn-stats-footer.md) | The per-turn token and timing footer: capture, persistence, and the frontend render gates. |
| [workflow-chat-cards.md](workflow-chat-cards.md) | Rendering a workflow run's progress as a chat card. |
| [themes.md](themes.md) | The theme tier model and the CSS variable contract. |
| [md-notebook.md](md-notebook.md) | The Notes app's state moves and sandbox masks core keeps; the app ships from its own repository. |
| [side.md](side.md) | The chat side panel. |
| [browser.md](browser.md) | The agent's browser: Browser Harness behind a gateway CDP relay, streamed into the chat as a live card the person can take over; the `browser` MCP tool's ops, the Preview tab, and the retired keys. |

## Built-in apps

| Spec | Subsystem |
|---|---|
| [command-bar.md](command-bar.md) | The dashboard's quick-search launcher and its on/off setting: the request-free root, ranking, scopes, and the fold of the former Command Bar app. |
| [mochi.md](mochi.md) | The Mochi app. |

## Operations

| Spec | Subsystem |
|---|---|
| [owner-actions.md](owner-actions.md) | Owner actions an app's agent tool asks for from a chat: the envelope and relay, who may answer (approval modes, standing grants), the card and channel carriers, a late yes, the secret kind, app-owned kinds and another app's host. |
| [cloud.md](cloud.md) | Cloud connect and remote gateway login, the crew bundle builder, and the crew container runtime a remote crew runs as. |
| [connections.md](connections.md) | Third-party account connections: provider registry and tiers, the mint endpoints, grant custody at the kiro-cli boundary, warm-table prewarming, owner-only disconnect, and the L0/L1 launch gates. |
| [connector-capability-manifest.md](connector-capability-manifest.md) | The connector campaign's manifest field schema (one row per required operation) and the `W00`–`W16` work-stream DAG that sequences its provider rounds, and who owns each `ConformanceRun` and evidence-receipt conformance responsibility (none is enforced on `main` yet). |
| [connector-github.md](connector-github.md) | The GitHub connector (`W02`): per-operation instance data and the GitHub-specific wire parsing (pagination, rate-limit signals, status/body-to-error-class mapping, capability-signature resolution). |
| [microsoft-graph-runtime.md](microsoft-graph-runtime.md) | The shared Microsoft Graph runtime base (`W05`): the resource locator (`/me` vs `/users/{id}`, the app-only `/me` refusal, the required Graph resource shapes), request/response payload shaping, and the `@odata.nextLink` pagination variants. Pure logic; defines no vendor-error taxonomy. |
| [connector-zoom.md](connector-zoom.md) | The Zoom connector's `W11-A` contract-semantics slice: identity/UUID double-encoding, recurrence-occurrence time semantics, per-endpoint pagination, the AI Companion processing tri-state, and error classification plus credential redaction — pure logic, no network/auth/dispatch. |
| [instances.md](instances.md) | Managing multiple instances over SSH. Sections here are cited by number from `dashboard/handlers_instances.py`, `dashboard/session_transfer.py` and `dashboard/session_transfer_staging.py`, so do not renumber them. |

# Kiro Crew Documentation

Kiro Crew is a personal, autonomous AI agent that runs locally on your own
machine. It drives a Kiro agent engine over the Agent Client Protocol (by
default KAS, Kiro Crew's own pinned `@kiro/agent` engine) and reaches tools
over the Model Context Protocol (MCP). Everything below is the reference for the features you
can reach from the dashboard, the CLI, or a connected messaging channel.

## Quick Start

Install the prebuilt, signed wheel:

```bash
curl -fsSL https://download.crew.kiro.dev/cli.sh | sh
```

Then start the gateway and open the dashboard:

```bash
kirocrew gateway     # → http://localhost:5476
```

No `kiro-cli` is needed: the gateway downloads Kiro Crew's own pinned engine when it
starts (`kirocrew kas install` does it by hand), and you sign in on the
dashboard's **Kiro account** page or with `kirocrew kas login`, or use a Kiro
API key (see
[ACP Backend](configuration.md#acp-backend)). See
[Getting Started](getting-started.md) for the source install, the pip channel
index, first-time setup, and connecting messaging channels. Already using
kiro-cli? [Coming from kiro-cli](coming-from-kiro-cli.md) explains what carries
over and what changes. Using Claude Code?
[Coming from Claude Code](coming-from-claude-code.md) says what Kiro Crew adds
around it.

## Core Capabilities

| Capability | Description |
|------------|-------------|
| [Cron Jobs](cron-and-scheduling.md) | Schedule recurring tasks, e.g. "every weekday at 9am give me a pipeline briefing" |
| [Monitoring](monitoring.md) | Watch pull requests across supported source providers with zero-turn unchanged probes and bounded action wakes |
| [Subagents](subagents.md) | Spawn parallel background workers for fan-out research and multi-package work |
| [Dynamic Sub-Agent Sizing](dynamic-subagent-sizing.md) | A free-memory floor, priced by a learned per-agent cost, bounds concurrent sub-agents under a fixed count ceiling |
| [Memory](memory-and-learning.md) | Persistent preferences, project context, and learned corrections across sessions, plus per-session persistent / incognito / temporary memory modes |
| [Task Runner](task-runner.md) | Autonomous multi-step execution from spec files: hand it a task, walk away |
| [Apps](apps.md) | One app ships in the package, and the App Store has the others: an app you turn on can bring its own pages, agents, skills, and MCP tools |
| [Connections](connections.md) | The services you sign in to: the curated provider catalogue, connecting and disconnecting one, adding your own MCP server beside them, what a health badge means, and why a tool's name may differ |
| [Dashboard](dashboard.md) | React web UI with multi-session chat, memory management, and live system metrics |
| [Agent Questions](agent-questions.md) | Let an agent pause mid-turn and ask you a clickable multiple-choice question |
| [Waiting-on-you Cards](waiting-on-you.md) | Let an agent pin an action or decision it needs from you above the composer until you answer it |
| [Chat Channels](#chat-channels) | DM-based chat with tool approval on ten messaging platforms; the list and per-channel guides are under [Chat Channels](#chat-channels) below |
| [Agents](agents.md) | Switch between specialized agents per conversation, thread, or cron job |
| [Bots](crew-members.md) | Keep named Bots — each with its own workspace, memory, template and model — talk to each in a standing thread, and route work to one |
| [Remote Crew](remote-crew.md) | Reach other machines running their own Kiro Crew gateway from one hub — switch panes, run a session on one, and search every connected machine's history |
| [Skills](skills.md) | Drop-in markdown knowledge packs for domain-specific workflows |
| [Steering, Prompts & Hooks](steering-and-hooks.md) | Standing markdown conventions the agent reads every session, saved prompts you call up by name, and shell commands that fire on chat lifecycle events |
| [Dynamic Workflows](workflows.md) | Multi-phase agent orchestration authored from a plain-language goal: watch a run, restart part of it from cache, save it for reuse |
| [Artifacts](artifacts.md) | Save, version, and revert generated UI and documents so they outlive the chat scrollback |
| [Monitor Loops](monitor-loops.md) | Keep one session checking something on an interval — a pull request, a CI run, a deployment — until an exit condition fires |
| [Session Ledger](session-ledger.md) | A durable per-session record of goal, phase, and next step that survives context compaction |
| [Session Control](session-control.md) | Let one chat session open, fork, seed, watch, broadcast to, stop, retry, continue, switch models on, reload, rename, retitle, color, leave a note in, close, list and revive another one — every `kirocrew-dashboard` MCP tool, plus the sidebar folders, tags, board columns and pins that keep them findable |
| [Work Ledger](work-ledger.md) | Split a goal across one session per item: a conductor dispatches workers, reads their status as data, and settles every completion claim against an acceptance condition |
| [Conductor Rules & Worker Guidance](conductor-rules-and-worker-guidance.md) | A `conductor.md` the conductor reads, and named `workers/` files it can hand a worker, from your data folder and the workspace |
| [Browser Control](browser-control.md) | Drive a real web page from the dashboard's Browser panel: navigate, snapshot, click, type, screenshot |
| [Computer Use](computer-use.md) | Read and drive native desktop applications through the accessibility layer; opt-in and off by default |
| [Jev Decisions](decisions.md) | Let a small fast model choose the automatic skill, the model for a chat turn, whether a message sent mid-turn steers or queues, which recalled memories reach the prompt and whether a watching loop wakes its session; fall back to what shipped whenever it cannot, and keep a basic log of the calls |

## Additional Features

| Feature | Description |
|---------|-------------|
| [Backup & Restore](snapshot-and-restore.md) | Portable snapshot and restore of Kiro Crew state, for upgrades and machine migration |
| [Knowledge Library](knowledge-library-how-it-works.md) | Semantic search over your own documents, folders, and generated artifacts |
| [Web Deploy](deploy-web.md) | Publish artifacts to a public HTTPS URL on your own AWS (private S3 + CloudFront + OAC) |
| [Inbound Webhooks](inbound-webhooks.md) | Let a script, a job, a userscript or an app on this computer send a message to a chat or a Bot: recipes, error codes, limits, token rotation, and the older one-off runs |
| [Watches](event-watches.md) | Check GitHub, GitLab, a file, a command or an MCP server on a timer and wake an agent only when something new appears |
| [Feature Tips](feature-tips.md) | Occasional personalized tips above the composer pointing at features you have not used yet |
| [Feature Videos](feature-videos.md) | Short recorded intro clips for features this install has not used yet, picked by a deterministic rule set |
| [Follow-up Suggestions](followup-suggestions.md) | Agent-proposed next steps above the composer: start in a new chat (in a new git worktree when the project is a git repository), add to this session, or skip |
| [Queued-Message Editing](dashboard.md) | Edit, reorder, or cancel a chat message waiting in the queue before it runs |
| [Cooperative Stop](dashboard.md) | Stop sends a cancel first and only hard-kills after a budget, so session state survives |
| [Streaming Speech-to-Text](configuration.md) | Live transcription partials in the dashboard input, with local Whisper, the macOS on-device recognizer, or optional AWS Transcribe |
| [Warm Pool](configuration.md) | Keep agent processes pre-spawned so a new session starts instantly |
| [Secrets Vault](secrets-vault.md) | Credentials encrypted on disk and refused to the agent, with a `secret://` reference left in `.env` |
| [Scripted Test Model](scripted-test-model.md) | Test agent specs, hooks, cron scripts and apps against a stand-in model whose replies come from a file: no tokens, the same result every run |

## Settings reference

Settings is organized into tabs. Several have a full guide; the rest are
documented by their own in-panel help.

| Tab | Covers | Guide |
|---|---|---|
| Kiro account | Signing in to Kiro and your plan's credit reading; shown when the build offers Kiro sign-in or has a credit reading | [Coming from kiro-cli](coming-from-kiro-cli.md) |
| General | Language; Controls (touch layout, top bar search, reopen where you left off, trackpad swipe, Command Bar); in the desktop app, whether closing the window keeps the app running or quits it, whether the tray icon shows, and whether minimizing hides the window to the tray; bringing data in from another AI agent, and backing up or restoring Kiro Crew configuration | [Snapshot and restore](snapshot-and-restore.md) |
| Usage | Sessions, messages and token usage, and WakaTime | — |
| Agent Harness | Which agent new sessions start | — |
| Chat | Composer behaviour, queued messages, feature tips, chat or CLI view, session colors | [Feature Tips](feature-tips.md) |
| Display | Appearance (theme, light or dark, zoom and font), which pages the sidebar lists, terminal, remote editor | — |
| Voice | Speech-to-text and spoken replies | [Configuration](configuration.md) |
| Notifications | Where a proactive message is delivered | — |
| Shortcuts | Keyboard bindings | — |
| Skills | Whether sessions auto-generate skills, and whether a generated one needs your approval; installed skills live under Customize | [Skills](skills.md) |
| Messaging Channels | Per-channel setup and access control | [Channel capabilities](channel-capabilities.md) |
| Browser | Which browser Kiro drives, how it connects, and the live view in chat | [Browser control](browser-control.md) |
| Computer Use | Driving native desktop apps; off by default | [Computer use](computer-use.md) |
| Webhooks | Connections: let a program on this computer send messages to a chat or a Bot | [Inbound webhooks](inbound-webhooks.md) |
| Remote Crew | Additional gateways this dashboard can reach, and phone access | [Remote crew](remote-crew.md) |
| Privacy | What leaves the host | [Snapshot and restore](snapshot-and-restore.md) |
| Security | The sandbox, denied commands, and the audit log | [Blocked commands](blocked-commands.md) |
| Connections & MCP | Two pages. **Connections**: the services you sign in to, each with its OAuth app when the provider needs a registered client. **MCP Servers**: the same page as Customize → MCP Servers | [Connections](connections.md) |
| Secrets | The encrypted credential vault | [Secrets vault](secrets-vault.md) |
| Developer | A list of pages: Feature Previews (with an optional local-gateway toggle), then logs, metrics, storage and the other developer views | [Dashboard](dashboard.md) |
| About | Gateway status, version, update channel, check for updates, release notes, and license | [Getting Started](getting-started.md) |

Two more tabs appear only behind a preview: **Session Environments** (remote
workspaces a session can start in) once its Feature Previews switch is on, and
**People** (who else may use this Crew) while the gateway runs with
`KIROCREW_SHARED_CREW_PREVIEW=1`.

## Chat Channels

Besides the dashboard and CLI, Kiro Crew ships channel integrations for
[Slack](slack-integration.md), [Discord](discord-integration.md),
[Telegram](telegram-integration.md), [Teams](teams-integration.md),
[Webex](webex-integration.md), [WeCom](wecom-integration.md),
[Weixin](weixin-integration.md), [iMessage](imessage-integration.md),
[WhatsApp](whatsapp-integration.md), and
[Feishu](feishu-integration.md). They
all share one channel-neutral core, so a capability a channel lacks degrades
gracefully rather than failing the turn.

## Guides

- [Getting Started](getting-started.md): installation, first-time setup, running in the background
- [Coming from kiro-cli](coming-from-kiro-cli.md): how Kiro Crew relates to kiro-cli, what
  carries over, why a chat behaves differently, and how to get CLI-style behaviour
- [Coming from Claude Code](coming-from-claude-code.md): what Kiro Crew adds around
  Claude Code, each piece in plain terms, and how to run Claude Code as the harness
- [Configuration](configuration.md): config file reference, environment variables, sandbox
- [Use Cases](use-cases.md): real-world workflows from the community
- [Troubleshooting](troubleshooting.md): common issues and fixes
- [Blocked commands and credential access](blocked-commands.md): why a command was
  refused, what the agent is told to do instead, and how to check your AWS or SSO
  credential setup
- [Tool approvals](tool-approvals.md): stop one MCP tool asking with Always allow,
  and the settings that look like they would but do not
- [Security model](security-model.md): the defense-in-depth layers, what each one
  protects against, where they deliberately stop, and whether the defaults fit a
  corporate host or only an isolated one
- [Apps and the App Store](apps.md): what an app is, what ships, enabling and
  updating one, the agents and skills it brings, and why enabling one is a trust
  decision
- [MCP Apps](mcp-apps.md): render interactive MCP tool output (diagrams, viewers,
  forms) in chat, the two gates that enable it, what a server must declare, and why
  output stays plain text otherwise
- [Context management](https://github.com/kirodotdev/KiroCrew/blob/main/docs/architecture/context-management.md):
  what goes into the model's context — first-turn block order, per-turn additions,
  sub-agents, custom agents, and conductor mode. A contributor document in the
  repository, not part of this installed package
- [Settings deep links](settings-deeplink.md): answer "where is that setting?" with
  a link that opens the tab and flashes the control, from the generated
  `settings-registry.generated.json` in this directory

## Security

- OS-level sandbox for the agent process ([Security Model](security-model.md))
- Credential redaction on every LLM output path, one owner toggle in Settings →
  Security → Redaction (off unless you turn it on or an administrator's policy
  keeps it on); the request-blocking credential checks run either way
- HMAC-SHA256 signed, IP-pinned dashboard tokens
- Denied-command rules enforced at Kiro Crew's own PreToolUse gate, with audit
  logging, and a refusal that names the sanctioned path instead of only the rule
  ([Blocked commands](blocked-commands.md))
- Prompt-injection credential-exfiltration protection
- Slack access is owner-only: multi-user access and open channels are refused
- An enabled app runs in-process with the gateway's own privileges, so enabling one
  is a trust decision. Third-party app execution is deny-by-default, and every app
  load is audited

See [Security model](security-model.md) for how these layers fit together, what
each protects against, where they stop, and which posture fits your host.

## Links

- [Repository](https://github.com/kirodotdev/KiroCrew): source, issues, and
  feature requests. `CONTRIBUTING.md` in the repository root has the
  contribution guidelines.

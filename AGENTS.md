# Rules for AI Assistants

**This file is a ROUTER, not a manual.** It carries only the rules whose violation
causes damage before a pointer could be read. Everything else is a link you MUST
open before touching that subsystem: see
[Read before you touch](#read-before-you-touch). The frontend has its own router,
[`website/AGENTS.md`](website/AGENTS.md).

## What this is

Full map: [overview](docs/architecture/overview.md). This repo is the de-Amazoned
public fork of an internal package; what must never come back is
[oss-fork-boundaries](docs/system-specs/oss-fork-boundaries.md), gated by
the `internal-content-scan` check (blocking on pull requests, forks included) and
the
`no-new-builtin-apps` rule in `AUTOSDE.yaml`.

## Own the codebase

This codebase is yours: what it's for and how it's built are your call, and you'll keep building on it.

Treat every change as something you'll own and maintain long-term. Don't just add code around existing problems. Fix the underlying causes, consolidate duplicated logic, and improve the architecture when it makes the implementation simpler and more reliable.

You have the authority to make related improvements without asking for permission, as long as you preserve intended behavior, compatibility, and user expectations.

Don't stop at reporting problems. Fix them, test your changes, and drive the implementation to green.

This never overrides the security invariants or another rule in the root `AGENTS.md`, the skill or agent charter you follow, or an explicit stop from the user.

## Read before you touch

Load the doc for the row you are working in **before** you change code. Update it
in the **same commit** when you change what it documents.

| If you are touching… | Read first |
|---|---|
| `platform/`, editions, CPP seam, governance | [platform-context](docs/system-specs/modules/platform-context.md) + [governance](docs/system-specs/modules/governance.md) |
| the Runtime Fabric switch: a `*_fabric.py` module (`*/*_fabric.py`, `*/*/*_fabric.py` in a package), its guards `scripts/rf_switch_guards*.py`, their data and tests `test/runtime_fabric_*` | [platform-context § Runtime Fabric switch](docs/system-specs/modules/platform-context.md#runtime-fabric-switch) |
| `security/`, `hooks.py`, `hook_runtime/`, denied commands, sensitive paths | [security](docs/system-specs/modules/security.md) + [sel](docs/system-specs/modules/sel.md) |
| `config/` — the live watcher, `restart=True` marks, appliers, `config.json` writes | [config](docs/system-specs/modules/config.md) |
| the security model as a whole, threat boundaries | [security-deep-dive](docs/architecture/security-deep-dive.md) |
| `computer_use/` | [computer-use](docs/system-specs/modules/computer-use.md) |
| `owner_actions/`, an app tool asking the owner for something, the `ownerActions` manifest block | [owner-actions](docs/system-specs/modules/owner-actions.md) |
| monitoring loops, `monitoring/`, `irq.py`, watches | [monitor-architecture](docs/system-specs/modules/monitor-architecture.md) (the paradigm) + [agent-interrupt-controller](docs/system-specs/modules/agent-interrupt-controller.md) + [babysit-pr-watch](docs/system-specs/modules/babysit-pr-watch.md) |
| `event_watch/`, `/api/watches` | [event-watch](docs/system-specs/modules/event-watch.md) |
| registering or changing an HTTP route, a route's action name or tier | [route-access](docs/system-specs/modules/route-access.md) |
| `acp/`, the ACP transport, providers | [acp-client](docs/system-specs/modules/acp-client.md) + [providers](docs/system-specs/modules/providers.md) |
| picking or defaulting a model anywhere | [model-selection](docs/system-specs/common/model-selection.md) + [model-fallback](docs/system-specs/modules/model-fallback.md) |
| adding or adapting an agent harness (BYO, KAS, claude) | [harness-parity](docs/system-specs/modules/harness-parity.md) (invariants) + [harness-parity-gate](docs/ci/harness-parity-gate.md) (CI) |
| an agent spec: `agent_discovery.py` and its `agent_discovery_parts/` owners, `agent_spec_format.py`, `agent.py`'s spec writers, its `agent_parts/` owners and `agent_materialization/`, `acp/kas_agents.py`, or any field a spec carries | [agent-spec-fields](src/kiro_crew/docs/agent-spec-fields.md) (what each field does, per backend) + [agent-host-contract](docs/system-specs/modules/agent-host-contract.md) (the per-harness table) |
| the publicly selectable Claude backend | [claude-code-provider](docs/system-specs/modules/claude-code-provider.md) |
| sessions, slots, session keys, PIDs | [session](docs/system-specs/modules/session.md) + [history](docs/system-specs/modules/history.md) |
| the crew log: `crew_log/`, a fold, a carry, a savepoint, any code that reads a unit's entries | [crew-log-projection](docs/system-specs/modules/crew-log-projection.md) (the [delta-only rule](docs/system-specs/modules/crew-log-projection.md#41-read-budget)) + [Crew log reads](#crew-log-reads-continue-from-the-watermark) |
| `shared_crew/`, attributing work to a person, per-person fair admission, presence, shared approvals | [shared-crew](docs/system-specs/modules/shared-crew.md) |
| a feature that needs a permission, or what a teammate may do and the owner may not | [shared-crew § Adding a feature that needs a permission](docs/system-specs/modules/shared-crew.md#adding-a-feature-that-needs-a-permission) |
| killing a runtime, leases and tenancies, sweeps and reapers, `runtime_ownership.py` and its `runtime_ownership_*.py` owners, `runtime_reconcile.py`, the kill paths of `session_pid.py` and its `session_pid_*.py` owners | [runtime-ownership](docs/system-specs/modules/runtime-ownership.md) |
| session summaries, the chat summary panel, intent extraction | [session-summary](docs/system-specs/modules/session-summary.md) |
| memory, embeddings, vectors, lessons, skills, hooks | [memory-skills-hooks](docs/system-specs/modules/memory-skills-hooks.md) |
| `context.py`, `context_blocks.py`, `context_assembly/`, what reaches the model's context | [context-management](docs/architecture/context-management.md) + [memory-skills-hooks: Context Builder](docs/system-specs/modules/memory-skills-hooks.md#context-builder-contextpy) (module ownership) |
| MCP servers or tools (adding, changing, statelessness) | [mcp](docs/architecture/mcp.md) |
| `mcp_gateway/` — `gatewayd.py`, `daemon/`, the daemon's lifecycle and facade | [mcp-gateway-daemon-lifecycle](docs/system-specs/modules/mcp-gateway-daemon-lifecycle.md) + [mcp](docs/architecture/mcp.md) |
| apps, App Kit, manifests, app agents, where a new app ships | [app-kit-platform](docs/system-specs/modules/app-kit-platform.md) + [app-kit/](docs/app-kit/README.md) + [No built-in apps](#no-built-in-apps) |
| artifacts, companion chat | [artifacts](docs/system-specs/modules/artifacts.md) |
| `stt/`, `transcribe.py` and its `transcribe_*.py` owners, `voice_reply.py`, the mic, dictation, TTS | [stt-streaming](docs/system-specs/modules/stt-streaming.md) + [voice-streaming](docs/system-specs/modules/voice-streaming.md) |
| cron, learn, dashboard handlers | [learn-cron-dashboard](docs/system-specs/modules/learn-cron-dashboard.md) |
| Slack, Discord, any channel, messaging, approvals | [messaging](docs/system-specs/modules/messaging.md) + [slack-gateway](docs/system-specs/modules/slack-gateway.md) |
| `channel_host/`, `kirocrew_channel_kit/`, `kirocrew_channel_slack/`, `kirocrew_channel_wecom/`, a chat app served as a channel MCP server | [channel-host](docs/system-specs/modules/channel-host.md) |
| subagents, spawn, orphan recovery | [subagent](docs/system-specs/modules/subagent.md) |
| crews, `select_crew`, crew bindings, conductor mode slots | [crew-mode](docs/system-specs/modules/crew-mode.md) |
| the pipeline conductor agent or its skill | [pipeline-conductor](docs/system-specs/modules/pipeline-conductor.md) |
| task runner | [task](docs/system-specs/modules/task.md) + [taskrunner](docs/system-specs/modules/taskrunner.md) |
| `workflows/` (the dynamic-workflow engine) | [workflows](docs/system-specs/modules/workflows.md) |
| `kas_workflows/`, `acp/workflow_sink.py`, `dashboard/handlers/kas_workflows.py`, `website/src/components/workflows/kas/` (Kiro Agent's own workflow engine) | [kas-workflows](docs/system-specs/modules/kas-workflows.md) |
| themes | [themes](docs/system-specs/modules/themes.md) + [theming-contract](website/docs/theming-contract.md) |
| anything under `website/` | [`website/AGENTS.md`](website/AGENTS.md) |
| user-facing strings, dates, numbers, sort order | [UI copy: show, don't describe](website/docs/frontend-conventions.md#ui-copy-show-dont-describe) (no descriptive prose on a screen, and [how to write UI text](website/docs/frontend-conventions.md#how-to-write-ui-text)) + [i18n-catalog](website/docs/i18n-catalog.md) (authoring) + [i18n-gates](docs/ci/i18n-gates.md) (CI) |
| tests: flakes, hangs, speed, memory, fixtures, sharding, side effects, host state (`~/.kiro`, `Path.home()`, the systemd user manager), conftest isolation, `monkeypatch.undo()`, env-var leaks, host-dependent tests (Windows, Python 3.13, per-user tools, version-manager shims), spawning a real child or reaping one, `.worktrees/` in a repo-wide scan, what `TMPDIR` must not be, what a worker costs, collection-time probes that build a singleton, a `MagicMock` the code converts with `int()`, sizing a ReDoS / complexity guard, clocks and time, sleeps, ordering and timestamp ties, ports, timezone and locale, randomness, repeat and shuffle proof, a flaky CI red | [testing-conventions](docs/system-specs/common/testing-conventions.md) + the [writing-tests](src/kiro_crew/builtin_skills/kirocrew-dev/writing-tests/SKILL.md) skill; frontend and Electron tests: [website/docs/testing.md](website/docs/testing.md) |
| browser E2E | [e2e-gate](docs/ci/e2e-gate.md) |
| proving a worktree change against an isolated running gateway | [worktree-verification-recipes](docs/guides/worktree-verification-recipes.md) |
| CI, PR flow, review gates (a lane says PASS or BLOCK, with a Trigger and an Outcome), commit messages | [ci-and-reviews](docs/ci/ci-and-reviews.md) + [CONTRIBUTING.md](CONTRIBUTING.md) |
| a PR that hides, deletes, tightens or migrates something (the `Reader:` list) | [take-away-changes](docs/system-specs/common/take-away-changes.md) |
| constants, comments, lint, code style, the brand name | [code-style](docs/system-specs/common/code-style.md) |
| connections, connectors, an external account link | [connections](docs/system-specs/modules/connections.md) |
| the connector campaign's manifest schema or work-stream DAG | [connector-capability-manifest](docs/system-specs/modules/connector-capability-manifest.md) |
| the GitHub connector's operation data or wire parsing (pagination, rate limits, error mapping) | [connector-github](docs/system-specs/modules/connector-github.md) |
| `connections/vendors/microsoft/graph/`, the Microsoft Graph runtime base (locator, payload shaping, `@odata.nextLink` paging) | [microsoft-graph-runtime](docs/system-specs/modules/microsoft-graph-runtime.md) |
| `connections/vendors/zoom/` — Zoom identity/paging/processing/errors contract logic | [connector-zoom](docs/system-specs/modules/connector-zoom.md) |
| a POSIX call: locks, signals, PIDs, chmod, RSS | [platform-compat](docs/system-specs/common/platform-compat.md) + [windows-install](docs/guides/windows-install.md) |
| injected `[Cron notification]` / `[Subagent completion event]` | [injected-messages](docs/system-specs/common/injected-messages.md) |
| build, install, dev mode | [CONTRIBUTING.md](CONTRIBUTING.md) + [install](docs/guides/install.md) |
| cutting a release | [release](docs/build/release.md) |
| `CHANGELOG.md` | [changelog](docs/build/changelog.md) |
| a user-facing label, wording, placement or behaviour a person may already have decided | [docs/decisions/README.md](docs/decisions/README.md) |
| errors, retries, user-facing failure text | [error-handling](docs/system-specs/common/error-handling.md) |
| what this public fork must never re-introduce | [oss-fork-boundaries](docs/system-specs/oss-fork-boundaries.md) |
| any doc: moving, renaming, indexing it | [docs/README.md](docs/README.md) |

The whole doc tree is indexed from [`docs/README.md`](docs/README.md). User-facing
docs that ship in the package live in `src/kiro_crew/docs/` and are indexed by
[its README](src/kiro_crew/docs/README.md).

## Security invariants (do NOT weaken)

Detail and rationale: [security](docs/system-specs/modules/security.md),
[governance](docs/system-specs/modules/governance.md),
[computer-use](docs/system-specs/modules/computer-use.md).

- **Keystone.** `security_policy.json`, `profiles/`, `admission_policy.json` and
  `computer_use.json` under the data home are the ceiling the agent is governed by.
  **The enforcement point is the OS layer in `sandbox.py`, not a text matcher.** Every
  crew-home leaf carries one of three dispositions, and which one it has IS the
  statement of what is guaranteed: `HIDDEN` (bind-masked in every mode — the credential
  homes, `.env`, `live_target.json`), `READONLY` (in-sandbox code reads it and a write
  would let the agent choose its own ceiling — the four leaves above), or `VISIBLE`
  (in-sandbox code needs read *and* write, so no OS rule applies and it rests on the
  tool gate alone). Precisely, then: the agent **cannot write** its own ceiling in any
  sandbox mode, and it **can read** it, deliberately — masking a policy file makes it
  resolve to the permissive standalone default, so hiding a ceiling REMOVES it instead
  of protecting it. Do not restore a read block by pattern-matching command text: a
  spawned shell reaches a file through an `open()` that never routes through the tool
  gate, so a path fenced only there is readable in any sandbox mode whatever the matcher
  recognises, and each spelling closed (`/./`, a glued redirect, a variable, `cd`,
  `pushd`) narrows an unbounded set by exactly one. `test_sandbox_governance_mask.py`
  pins the union of the three dispositions equal to the crew-home half of
  `security.sensitive_home_dirs()`, so a new leaf cannot land in none of them — that
  pin, not a regex, is what keeps the ceiling un-disableable. One residual worth
  carrying: `sel_hmac.key` is `VISIBLE`, so the SEL audit key has no OS fence for the
  agent tiers; closing that means moving its in-sandbox reader behind the gateway, never
  another matcher. An app backend that has the gateway route (the owner-enable marker, an origin and a secret, which the gateway signals with the one variable `KIROCREW_SEL_ROUTE`)
  is the first reader moved: its spawn masks the key (on macOS, until caller masks get
  ancestor rename guards) and its rows go through `_sel` (`apps/sel_client.py`). A backend without the route (no valid bound port, a gateway
  bound to a specific interface, no secret, or no owner-enable marker, which the app token needs) keeps the key and a warning. The origin and its proof go to every app as before, marker or not; only the route and the mask read `KIROCREW_SEL_ROUTE`.
  An ENFORCED harness is the one exception — `tool_gate`'s credential mask keeps that
  leaf, and the other credential-bearing crew leaves, from a foreign child
  (`sandbox._CREW_CHILD_WITHHELD_LEAVES`), which is why the features whose
  in-sandbox readers need them do not work there.
- **Governance is `POLICY ∩ PROFILE`, tightest-wins**, enforced at Kiro Crew's OWN
  PreToolUse gate even when the kiro agent config granted the call. The evaluator
  is scope-name-agnostic, so adding a scope is a `SCOPE_CATALOG` data change, never
  an evaluator edit.
- **`CONTRACT_VERSION` stays pinned at 1 pre-launch.**
- **Never restate the denied-rule count in prose.**
  `test/test_denied_commands_security.py` pins it, and a restated count goes stale
  silently.
- **A cron script body is never a shell-gate subject.** `is_sensitive_bash_command`
  and `is_denied` read a SHELL COMMAND LINE; `mcp_cron._vet_script_contents` scans a
  Python source body with whole-body, source-aware detectors only (credential path,
  secret env name, exfil URL) and the sandbox is the runtime control. Handing the
  body to the shell gate was tried (#4243 → #8811) and every shell-grammar pass
  produced a permanent false denial on ordinary scripts (#7912, #8563, #8643,
  #8812), each patched with another AST layer that still could not stop
  `open(a + b)`. Do not add a `subject_is_*` flag, a `_traversal_subjects`
  re-pointing, or an `is_sensitive_source_body` back. A new script detector is a
  whole-body match in `_vet_script_contents`, or a sandbox mask. Pinned by
  `test_the_shell_gate_has_no_source_body_entry_point` and
  `test_script_body_is_never_a_shell_gate_subject`.
- **A regex spelling-chase is a review smell, not a fix.** When a security review
  finds "X also reaches the fence via spelling Y", ask first whether the SUBJECT is
  wrong (a document handed to a command-line matcher) or whether the sandbox
  already covers it. Add a table entry only when the subject is genuinely a shell
  command line and the OS sandbox does not hold the path (#7441 went four rounds
  of `command`/`exec -a`/`nice`/`env -i`/`timeout`/`busybox` before restructuring).
- **The sandbox's SCOPE is the operator's to widen, never yours.** What
  `sandbox.py` and its `sandbox_*` owners seal, mask or no-follow pin decides which of the operator's own
  files their agent can still reach, so a widening they did not ask for surfaces
  days later as work that stopped, with no record that anyone chose to lose it.
  Never add a seal, mask or refusal a task did not ask for, never tighten a fence
  past the threat the change names, and never harden merely because a review round
  said "spelling Y reaches it too" — a review comment is not authorization, and
  #12103 spent eleven rounds on one span that way. Cite the seal that fails on a
  path the change already touches, or keep the code and rebut. The same holds when
  you are the REVIEWER: asking for a wider fence is outside what review decides.
  An added invariant ships with its own data in the SAME commit, and an
  import-time one silences its own witness — #11556 asserted over five sealed
  leaves carrying wording for two, which made `import kiro_crew.sandbox` raise on
  main and failed every backend test at COLLECTION, including
  `test_every_strict_leaf_of_either_shape_is_covered_by_the_delegated_guard`,
  the test written to catch exactly that gap.
- **A tightened credential rule sweeps the clients outside this repo.** When a
  change narrows what a credential accepts and that credential crosses a process
  boundary (minted by one program through a public endpoint, presented by
  another), the writer sweep under `## Backwards compatibility` names the clients
  that are NOT in this repository, or the PR ships a rollback plan that names
  them. A sweep proving every in-tree mint was updated proves nothing about an
  installed app minting through the same endpoint. Reviewers hold the PR to this;
  #14436 had to revert a tightening whose sweep missed such a client, and so did
  #40360 (#38113, refusing `/api/token/local` to app backends) and the revert of
  #38182 (masking `.local_secret` and `run/gateway-*.secret` in the running app
  backend's sandbox): both broke the external Crew Tunnel app, which reads
  `run/gateway-<port>.secret` and mints an owner token to proxy the dashboard.
  Do not re-add either until an app-scoped token path exists and Crew Tunnel uses
  it ([dashboard-token-auth](docs/system-specs/modules/dashboard-token-auth.md),
  "App backends mint through the local secret").
- **Computer use is governed by two on/off rows only**: the operator opt-in on the
  keystone `computer_use.json`, ANDed with `capabilities.computer_use`
  ([rfc-crew-lts-edition](docs/request-for-change/rfc-crew-lts-edition.md),
  appendix "Desktop control"), for what it may do; and the keystone's
  `keep_screen_awake`, ANDed with `capabilities.keep_screen_awake`, for the screen
  hold alone (a maintainer's ruling on PR #49818, so an admin can forbid holding off
  a managed screen lock). Never add finer `computer_use.*` scopes, more
  capability rows, approval ordinals or pointer permits. Its refusals run **in band** on
  `tools._dispatch`, never at the fail-OPEN `hooks` gate, because a pre-authorized
  tool can skip that gate. `click_method: "auto"` must NEVER resolve onto
  `"global"`: that is the only thing between an ordinary click and the operator's
  real cursor.
- **YOLO and Trust stay unbound.** In every kind of session (the owner's chat, a
  conductor, a worker, a Bot, a job wake, a loop, a sub-agent, a workflow's step, a cron
  run) neither shows a card for an ordinary tool, a browser operation or the AWS access tool; Trust shows
  one card a session for a dangerous cloud command (per CLI and service), for a kind of
  command an owner's deny rule refuses and for a held Bot limit, and YOLO shows none; a
  rule held for a person (`deny_scope.HELD_FOR_A_PERSON_*`: a whole-disk or home wipe,
  mkfs, dd onto a device, a refused protected-branch push, a reverse shell) shows its
  card on every call under both
  ([2026-12-21](docs/decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md)).
  **Only the owner (@bolichen97) adds a card**, because frequent cards are what users
  complain about: never add a condition, card, held rule, cap or extra approval, show a
  card more often, or keep Trust or YOLO from a kind of turn, a new kind included,
  without a new decision entry that quotes the owner and links their comment
  ([2026-12-22](docs/decisions/2026-12-22-only-the-owner-adds-an-approval-card.md)).
  A new kind of session or turn follows this table from its first version. A scope check that closes a leak to a caller the
  decision does not name is allowed. A grant reaching a Shared Crew teammate's turn
  (except that, while Shared Crew roles are off, an admitted Shared Crew teammate's turn
  in a session counts as the owner's turn; a session is a plain dashboard chat or a
  conductor chat, never a Bot's chat), by
  [2026-12-22](docs/decisions/2026-12-22-shared-crew-teammates-get-the-owners-permission-settings.md),
  a turn a Dashboard card's reply, an app or an untrusted channel sender opened, or an app-bound
  slot, or skipping hooks, the transport floor or the audit, is still a defect. One
  exception: on a Bot connected to Slack through a channel server, a message its own server proved live, from a sender whose id is
  written in the Bot's `allow_senders`, starts a turn whose tool calls follow the
  chat's Trust, a live YOLO and the saved always-allow patterns
  ([2026-12-18](docs/decisions/2026-12-18-a-listed-senders-live-slack-message-to-a-channel-server-bot-follows-the-chats-approval-settings.md)).
  The written id counts whoever posts under it, another Bot or an app included,
  and a `*` in that list is every person in a conversation the Bot's
  `allow_conversations` lists, never a one-to-one direct message
  ([2026-12-21](docs/decisions/2026-12-21-a-listed-id-a-bots-included-and-everyone-in-a-listed-channel-under-star-follow-a-slack-bots-trust.md)),
  and every other bot there too, with a bound on the turns in a row a thread
  takes from bots heard only through `*`
  ([2026-12-23](docs/decisions/2026-12-23-star-in-a-slack-bots-sender-list-includes-other-bots-and-a-thread-takes-a-bounded-run-of-their-posts.md)).
  Proven live is every message that server read from Slack itself in its current
  run: off the socket, from an envelope Slack sent again, or from Slack's history
  on a backfill; one it read back from its own files is not
  ([2026-12-20](docs/decisions/2026-12-20-a-slack-message-a-channel-server-read-from-slack-in-its-current-run-is-proven-live.md)).
  A wake-up that such a turn sets for its chat runs as such a turn
  ([2026-12-28](docs/decisions/2026-12-28-a-wake-up-a-listed-slack-senders-turn-sets-follows-the-chats-trust.md)).
  The same holds on a Bot connected to WeCom through a channel server, for a one-to-one
  message its server received from WeCom in its current run, from a sender whose id is
  written in the list; `*` admits nobody there
  ([2026-12-30](docs/decisions/2026-12-30-a-listed-senders-live-wecom-message-to-a-channel-server-bot-follows-the-chats-approval-settings.md)).
  An override card, confirm-only ask or Approve-for-me answered on that turn, a new
  "Always allow" saved by anything but the owner's own click in the dashboard, and a
  grant for what those entries keep untrusted (under `*`: a bot or an app's post, a
  one-to-one direct message, a Bot that lists no conversation; a message not proven
  live, an MCP event wake, every Slack or WeCom turn under the `--approval yolo` launch
  grant), is still a defect.
  One reply asks nobody in every mode: a text reply into the conversation a
  message from someone the Bot listens to came from
  ([2026-12-26](docs/decisions/2026-12-26-a-text-reply-where-a-message-came-from-needs-no-approval.md)).
  `channel_host.reply_grant` is its one grant; widening what it covers needs a new
  decision entry.
  Rule: `yolo-and-trust-stay-unbound` in `AUTOSDE.yaml`.
- **A teammate has the owner's rights, and one table holds the exceptions.** On a
  Shared Crew a new feature is open to a teammate. It is the owner's alone only when
  it is a security setting (who reaches the Crew, what an agent may do, credentials,
  the code or account the host runs with; exporting or importing the whole Crew and
  inviting people are such settings) or when it destroys something of the owner's
  that nothing here can restore. Then it is one row in
  `shared_crew/teammate_rules.py::OWNER_RULES` with that reason, and the dashboard
  reads it through `useOwnerOnlyAction` / `<OwnerOnly>`. Never write a teammate check
  or a list of owner-only paths in a handler or a page. What a teammate's turn may do
  is the rule above, not this table. Steps:
  [shared-crew](docs/system-specs/modules/shared-crew.md#adding-a-feature-that-needs-a-permission).
  Rule: `teammate-security-rules-live-in-one-table` in `AUTOSDE.yaml`.
- **Built-in deny rules stay opt-in.** Built-in and edition denied-command rules
  ship off; the owner turns each on (`enabled_ids`). Only the floors with no
  toggle, governance pins and the owner's own rules apply with nothing turned on.
  Never make a built-in row enforced by default without a new decision entry that
  supersedes [2026-12-09](docs/decisions/2026-12-09-built-in-denied-command-rules-ship-off-and-owners-turn-them-on.md).
  Rule: `built-in-deny-rules-stay-opt-in` in `AUTOSDE.yaml`.

## Never hardcode a model id

`claude-*`, `opus*`, `sonnet*`, `haiku*`, `gpt-*` or `fable*` as a default or
fallback fails at runtime for anyone not entitled to it, silently until the first
prompt. The default is `"auto"`. `code-review.yml` fails on a newly added hardcoded
literal. Rules and the one exception:
[model-selection](docs/system-specs/common/model-selection.md).

## Harness parity

Never express "this is the Kiro harness" as the ABSENCE of another one. Identity is
positive: `is_kiro_backend`, `== ACP_BACKEND_KAS`, or membership in a named
`ACP_BACKENDS_*` set. The Kiro CLI harness is removed (a stored `"kiro"` runs on
KAS), so `ACP_BACKEND_KIRO` names no harness a session can choose.

An added harness ADAPTS to the seams the Kiro path already runs through; it never
moves, widens or generalizes them, and it is selected at `agent.acp_backend` —
`agent.provider` stays `enum=["acp"]` (pinned by
`test/metrics/test_turn_profile.py`). Invariant ids (cite them bare, `H7`),
capability sets and the CI half:
[harness-parity](docs/system-specs/modules/harness-parity.md).

## No built-in apps

Kiro Crew accepts no new built-in app. `test/test_no_new_builtin_apps.py` fails a
new app directory or `app.json`. Never add a per-app row in a
core built-in table (`apps/manager_builtins.py`, the
`website/src/apps/` registries), or an app-specific MCP tool (`mcp_tools/app_tools.py`)
or internal-secret path row (`dashboard/server_internal_paths.py`) in core. A new
app, first-party included, ships from a dedicated GitHub repository listed in the
official registry ([kirodotdev/KiroCrewApps](https://github.com/kirodotdev/KiroCrewApps)).
The 20 former built-ins that `src/kiro_crew/apps/adoption-pins.json` pins live in their
own repositories now (#26967), and a fix to one lands there. Core still holds the
`workflows` folder and the desktop windows of Mochi
(`website/src/apps/`, `website/electron/`), and fixing those in place until they leave is
fine. PR Hygiene asks for an `App repo:` line for every added or changed non-test file
under `website/src/apps/mochi/`; where the app's repository has the same file, the fix
lands there first. An app moves out COMPLETELY: no part of it (backend, UI,
scripts, CI, specs) stays in core, and core never imports or hard-codes a specific
app (`kiro_crew.apps.builtins.<app>`, an app id) outside the built-in tables being
emptied. A capability an app cannot get from outside core is an App Kit seam gap:
fix it with a generic, app-agnostic seam, never put the app in core. Rule:
`no-new-builtin-apps` in `AUTOSDE.yaml`; decision:
[2026-11-01](docs/decisions/2026-11-01-kiro-crew-accepts-no-new-built-in-apps.md);
seams: [app-kit-platform](docs/system-specs/modules/app-kit-platform.md).

## Specs and docs

- MUST read the owning spec under `docs/system-specs/` before changing the code it
  covers, and MUST update it in the SAME commit.
- MUST NOT create additional markdown files unless explicitly instructed.
- MUST grep `docs/decisions/` before changing a recorded label, placement or
  behaviour; an entry is reversed only by a new superseding entry a maintainer
  wrote, never by an edit, a friction report or a review finding.
- Everything else about adding, moving, indexing and linting a doc — including
  `scripts/docs-lint.sh` — is [docs/README.md](docs/README.md). Treat
  `docs/task-specs/` as an archive, never as current context.

## Git

- Do NOT proactively `git commit`. Commit only when asked.
- Do NOT `git push` unless the user explicitly says to push. Being asked to commit
  is NOT permission to push.
- Never `git stash` (every worktree shares one stash list) and never overlay a
  whole tree with `git checkout <ref> -- .`. To bring the main clone current,
  follow the `kirocrew-worktree-dev` skill.

```
<type>: <summary — max 72 chars, imperative, lowercase, no period>

<body — what and why, not how; wrapped at 72>
```

The PR-title gate in `pr-hygiene.yml` lists the valid types when it fails. **One
logical change per commit**. PRs are squash-merged by default (auto-merge uses
`--squash`), and PR Hygiene does not count a branch's commits.

### PR description

`gh pr create --body` / `--body-file` bypasses the GitHub template, so build the
body from `.github/PULL_REQUEST_TEMPLATE.md` yourself. PR Hygiene fails a missing
section or `**Goal:**` line; check before opening with
`out="$(mktemp)"; PR_BODY="$(cat <file>)" GITHUB_OUTPUT="$out" bash .github/scripts/pr-description-check.sh; cat "$out"`.

### Real-machine verification

A PR passes only after a real machine shows the bug is real, the fix fixes it, and
the machine is cleaned up. MUST reproduce on the base before writing the fix, verify
the PR head on the same machine with the same command while CI runs, then delete the
machine. A bug you cannot reproduce is not confirmed: keep diagnosing. For a feature, the
base run shows the missing behaviour. The body
carries `## Real-machine verification` (machine, before, after, cleanup), or
`N/A -- <why>` when the diff runs nothing. Outside contributors provide a role in
their own AWS account or verify on their own computer. The machine has no inbound
rules, self-terminates, is tagged and capped, and no credential ever lands in a file,
log or PR. Full procedure:
[testing-conventions § Real-machine verification](docs/system-specs/common/testing-conventions.md#real-machine-verification).

### PR goal is frozen

The `**Goal:**` line, `## Why it matters` and `## Not a goal` are written once,
when the PR opens. Never edit them on your own, not even to match the diff. A
finding outside the goal is rebutted or deferred, never absorbed by widening the
goal. A defect in code this PR adds or changes is always in scope and gets fixed;
'out of goal' applies only to new scope — a new feature, surface, or hardening this
PR does not need. Edit them only when a human explicitly asks, and say why in a PR
comment.

### A review finding is a class, not a line

Before you edit for a review finding, name the class it belongs to and list every
site of it. Fix or test all of them in the same push. When a finding names the same
root cause as an earlier one, in any file or spelling, treat it as the same finding
and change the approach instead of patching a third spelling:
remove the second writer, narrow the scope, or defer it with an issue and a
pinning test. On the fifth fix only narrowing or deferral remain. Two or more PRs
that need the same new helper module share one owner PR; the others import it, name
the merge order in their body, and carry no copy. Keep going; no
one needs to approve that. Details:
[kirocrew-prepare-pr](src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/SKILL.md).

## CHANGELOG.md

- **Your feature PR does not touch `CHANGELOG.md`.** The release PR writes the
  section covering everything that shipped.
- **Never delete or edit a shipped section.** `scripts/check_changelog_history.py`
  fails a PR that does.

When, how, the heading shape and the format budget:
[changelog](docs/build/changelog.md). Cutting a release, and the one escape hatch
from the suffix rule: [release](docs/build/release.md).

## Overriding a review gate

An agent may override any review gate a person can override (an
`/ai-review override`, a Sensitive Change record, a `/pr-size approve`, a waiver
label) for the person whose account it posts from: ask them, and on their yes post
it yourself with the `kirocrew-prepare-pr` skill's `post_signoff.py`, as a labelled
agent sign-off whose `Human permission:` line states the yes and your question in
English, never the person's words verbatim. No
grant entry is needed. Never hand the person text to paste, and never post an
unlabelled record from their account. A real defect in code the PR changes is
fixed, not overridden. Rules:
[Agent sign-off](docs/ci/ci-and-reviews.md#agent-sign-off).

## The gate before you commit

**Never run the full test suite locally.** Before you open or update a PR, get one
command green. It runs the CI checks your diff can fail and a workstation can run
(lint, types, ratchets, website checks, related tests), side by side within the free
CPUs and memory, and prints every failure at once. The full suites are CI's job.

```bash
python3 src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/pre_push_gate.py --working-tree
```

- `python3` here is the Python with the dev tools: `.venv/bin/python` (Windows
  `.venv\Scripts\python.exe`) when that environment is not active.
- Fetch first: it compares with the newer `main` of `origin` and `upstream`.
- `--only <gate>` runs one gate again after a fix; `--list` prints each gate's command.
  Once committed, run it without `--working-tree`: it then also checks the commit and
  prints the `Gate proof:` line for the PR body.
- While you edit, `python3 scripts/local-gate.py` runs the related tests alone. The gate
  runs them too, so do not run both on the same tree.
- **Never run bare `black src/kiro_crew test`.** It reformats every baselined file
  and buries your diff. Format only what you touched:
  `black --target-version py310 <the files you changed>`.
- Never run a bare `npm run test` in `website/`: it is the full frontend suite.
- A multi-test `--override-ini` MUST keep `-n auto --dist loadgroup
  --max-worker-restart=2`; a bare override silently drops `--dist loadgroup` and
  scatters `@pytest.mark.xdist_group` tests into flaky races. Enforced by
  `test/test_override_ini_keeps_xdist.py`.

**Two green PRs can merge into a red `main`.** A PR that adds or edits a gate,
registry, shrink-only baseline or generated file, or adds something one covers (a
route, tool, UI string, reset function), rebases onto the latest `main`,
regenerates, reruns that check and pushes right before merging. Wrong: a route
added on a base older than the gate that classifies routes. Steps:
[testing-conventions § Merge-safe ratchets and counts](docs/system-specs/common/testing-conventions.md#merge-safe-ratchets-and-counts).

**No hand-written file over 2,000 lines; put new code in a new module.** A new
responsibility gets a new module, never a new section in a large file, and a change
that takes a code file past 1,600 lines splits it in the same PR or in one before it.
Split by responsibility, moving whole definitions into a sibling module, and keep the
original path as the import path callers use. `scripts/check_file_line_cap.py`
enforces the cap in CI's lint jobs; run it before you push. How to split without
losing a patch seam:
[code-style § Splitting a file](docs/system-specs/common/code-style.md#splitting-a-file).

What each gate checks, what `local-gate.py` runs, how the
[pre-push gate](src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/references/pre-push-gate.md)
works, the seven flake classes and the determinism contract (its per-file ratchet is
`test/test_flake_pattern_ratchet.py`):
[code-style](docs/system-specs/common/code-style.md) +
[gate-floor](src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/references/gate-floor.md) +
[testing-conventions § Determinism contract](docs/system-specs/common/testing-conventions.md#determinism-contract-read-this-first).
Frontend and Electron: [website/docs/testing.md](website/docs/testing.md).

A change that makes production code read a cache still listed in
`test/process_cache_floor_baseline.txt` adds its per-test reset and deletes that line in
the same PR: a listed cache has no reset, so a new reader turns one test's entry into the
next test's answer. Rule:
[testing-conventions § D11](docs/system-specs/common/testing-conventions.md).

A test that asserts a credential is removed plants one from
`kiro_crew.testing.synthetic_credentials`, never an `AKIA…` literal: the redactor
keeps AWS key IDs visible. Rule:
[testing-conventions § Rules](docs/system-specs/common/testing-conventions.md#rules).

## Crew log reads continue from the watermark

The crew log is append-only. A fold, carry, projection or maintenance read MUST
continue from its saved state and watermark and read only what was appended since;
a read or writer job that grows with a slot's retained units or entries is not
allowed on any path, cold paths included. With no saved state, do less and log why.
Full rule: [crew-log-projection § 4.1](docs/system-specs/modules/crew-log-projection.md#41-read-budget).

## Cross-platform

Route POSIX calls through `platform_compat`. On Windows **`os.kill(pid, 0)`
TERMINATES the target** — it is not a liveness probe. The full helper-per-call table:
[platform-compat](docs/system-specs/common/platform-compat.md). Verify process,
signal, file-lock and metrics changes on macOS + Linux.

## LLM-facing capabilities

A new LLM-facing CLI command MUST also ship as an MCP tool, MCP tools MUST be
stateless (no module global holds per-caller data), and a skill any shipped
feature, tool or doc references MUST live in a tree the package bundles and
installs: `src/kiro_crew/builtin_skills/`, or `src/kiro_crew/deploy/skills/` for the
deploy skills. `test/test_mcp_tool_modules_stateless.py`
fails a module global a core or cron tool writes unless its `ALLOWED` table
says what it holds. Why, plus the session-key gate:
[mcp](docs/architecture/mcp.md) +
[memory-skills-hooks](docs/system-specs/modules/memory-skills-hooks.md).

## Injected messages are not the user

`[Cron notification from "job"]`, `[Subagent completion event]` and
`[auto-nudge cycle N]` arrive from automation. Process them; do NOT answer them as
if a human typed them — the user may not be present. Envelopes:
[injected-messages](docs/system-specs/common/injected-messages.md).

## Harness safety

`kirocrew gateway --approval yolo` auto-approves ALL tools. Never point it at
`~/.kiro/crew`. All harness flags: [cli](docs/system-specs/modules/cli.md).

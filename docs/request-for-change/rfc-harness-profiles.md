---
title: Harness profiles, a second sign-in of a built-in harness
summary: "Phase 1 is built in the open pull request [#57289](https://github.com/kirodotdev/KiroCrew/pull/57289); nothing of it is on main. Answers [#56790](https://github.com/kirodotdev/KiroCrew/issues/56790); Phase 1 accepted 2026-12-22 by maintainer iamwhatever in [the approving review of #56792](https://github.com/kirodotdev/KiroCrew/pull/56792#pullrequestreview-6464587663). Verified at `d4f30f3ffe`: a harness reads one sign-in directory (`claude_settings_sources.claude_config_dir` reads only the gateway's `CLAUDE_CONFIG_DIR`), `agent.env` refuses the variables that move it, and no config key names a second sign-in of a built-in harness. Proposes `agent.harness_profiles` (base `claude` only): a profile id accepted wherever a backend id is, translated to its base inside `resolve_selected_backend`, `CrewBackendPin.resolve` and `_requested_backend`, applied as one `extra_env` variable in `create_provider_factory`, with each profile directory anchored on the read and write floor (`security/paths_targets._resolve_root_anchors`)."
status: in-progress
author: billygerhard, with Kiro Crew
created: 2026-12-21
last-audited: 2027-01-01
audited-at: 44d85174dc
doc-pr: 56792
implementation-prs: [57289]
tracking-issues: [56790]
supersedes: []
superseded-by: []
---

# RFC: Harness profiles, a second sign-in of a built-in harness

**Status:** in-progress. Phase 1 was accepted 2026-12-22 by maintainer iamwhatever in
[the approving review of #56792](https://github.com/kirodotdev/KiroCrew/pull/56792#pullrequestreview-6464587663).
Phase 1 is built in [#57289](https://github.com/kirodotdev/KiroCrew/pull/57289), which is open and not on main.
Every citation was checked on main at `d4f30f3ffe` (2026-12-21); the status was re-checked on main at
`44d85174dc` (2027-01-01).

## 1. Summary

An owner can declare a **harness profile**: a named variant of a built-in harness that differs
from it only in the directory the harness keeps its sign-in and settings in. A profile has its
own id, names its base, and sets the base's config-location variable:

```json
"agent": {"harness_profiles": {
  "claude-work": {"base": "claude", "env": {"CLAUDE_CONFIG_DIR": "~/.claude-work"}}
}}
```

The id is then accepted wherever a backend id is: `agent.acp_backend`,
`agents.<name>.acp_backend`, and the `backend` argument of `spawn_run` and `session_create`. So
one host can run two Claude Code accounts side by side, each in its own process. The id is a
selection spelling, never a backend identity: it is translated to its base inside the gates
every selection already crosses, so adapter, routing, capabilities, sandbox tier and parity
tests are the base's, unchanged. Phase 1 is config only and supports the `claude` base only.

## 2. Problem

- A harness reads one sign-in. Claude Code reads `CLAUDE_CONFIG_DIR`, else `~/.claude`
  (`acp/claude_settings_sources.claude_config_dir`), so a host has one Claude Code account.
- The only knob today is the gateway's own environment, which moves the sign-in for every
  session at once. `agent.env` refuses the variable on purpose: its help in
  `config/sections_agent.AgentConfig.env` lists "the variables that move a harness's sign-in
  directory (CLAUDE_CONFIG_DIR, CODEX_HOME, ...)", because the read gate anchors credential
  leaves only on the gateway's environment.
- A full custom harness (#37975) would answer this, but it brings a new adapter, routing and
  trust question with it. Two sign-ins of a harness Kiro Crew already gates need none of that.

## 3. Design

| Part | Phase 1 behaviour |
|---|---|
| Config | `agent.harness_profiles` (`AgentConfig`, `restart=True`): id to `{base, env}`. Id is 2 to 32 of `[a-z0-9-]`, starts with a letter, and is not a known backend id or `kiro`. |
| Allowed variables | Per base, positive membership: `{"claude": ("CLAUDE_CONFIG_DIR",)}`. `env` must hold exactly those, each an absolute directory that is not the base default, not the gateway's own value, not another profile's, and not inside the data home. |
| Where the id becomes its base | First line of `resolve_selected_backend` (`agent_sdk/backends.py`, the one gate of H3/H4), `CrewBackendPin.resolve` (`crewmate_harness.py`, H17) and the spawn check `_requested_backend` (`dashboard/messaging_api/spawn.py`). Each calls one helper, `harness_profiles.base_of`. |
| Where the profile applies | Once, in `create_provider_factory` (`config/loader_config.py`): a new `select_provider_choice` (`members_parts/member_sessions.py`) returns the base and the profile with today's precedence, the base goes to `build_acp_provider` as `acp_backend`, and the profile's variable is merged into `extra_env`. `select_provider_backend` keeps its signature and answers the base. |
| Carriers | The id rides only in values that already hold a selection spelling: a run's `backend`, a slot's `backend` and session pick, a Bot pin's stored value, and the raw `agent.acp_backend` (noted on the loaded config, written back as stored by `_restore_stored_harness_fields`). Their other readers already judge them through the gates above. |
| Not accepted | `agent.member_acp_backend` (warns, reads as no choice), `agent.acp_failover` chains (dropped like any unselectable member), `knowledge.extraction_backend`, a workflow step's `backend`. |
| Writers | `kirocrew config set` and `PATCH /api/kirocrew/config` share one validator. The route requires the host owner (`is_host_owner_dashboard_request`), so a Shared Crew teammate cannot add one. |
| Claude Code's own store | `agent_sdk/claude_transcripts` reads the base directory and every profile directory of `claude`, so an incognito, temporary or pruned session's files are deleted wherever they are. Session ids are UUIDs and each root keeps its symlink and containment checks. |
| Models | `GET /api/models?backend=claude-work` answers the base's list (`harness_for_query` applies `base_of`). |

## 4. Why two sign-ins never mix

- `ChatRuntimeKey` (`acp/chat_runtime_sharing.py`) already keys the child's `extra_env`, so two
  profiles, or a profile and its base, never share a chat runtime.
- A run with its own `backend` never takes its parent's runtime (`subagent_manager/run_start.py`,
  "a per-spawn backend"), and an allocation with a `backend_override` skips the warm pool
  (`session_allocation_parts/get_or_create.py`, `bypass_backend_override`). The pool fills
  through the factory with the configured choice, so it holds only the configured profile.
- Claude Code is not in `ACP_BACKENDS_SESSION_SHARING`. Usage-limit holds are Kiro-only
  (`acp/usage_limit_window.KIRO_LIMIT_BACKENDS`); a Claude Code limit parks one run.
- The advertised model list is keyed by the base's model namespace and is shared on purpose: it
  is the adapter's catalogue, not account state. A model the account cannot serve is refused by
  the adapter as it is today.

## 5. Security considerations

A profile adds no harness identity: no profile id enters `ACP_BACKENDS_KNOWN`, the selectable
registry, `ACP_BACKEND_ROUTING`, `POLICY_ID_BY_BACKEND` or a capability set, and a parity test
pins that. The only new input is one directory, and it gets exactly the protection the base's
directory gets:

- **The directory is on the floor for every session.** `_resolve_root_anchors`
  (`security/paths_targets.py`) adds each profile directory as one more `CLAUDE_CONFIG_DIR`
  root. `_OVERRIDE_ANCHORED_LEAVES` already maps that variable to `.credentials.json`
  (`host_auth`) and to `settings.json` and `settings.local.json` (`native_allow_stores`), so the
  agent's file tools are refused the token and the permission files under every profile
  directory, in base sessions and other profiles' sessions too. Enforced harnesses' OS masks
  derive from the same anchors through `sandbox_credential_targets`, so a codex child cannot
  read a profile's token either. The directories come from the table the process started with
  plus the live config (read the way `kas_machine.fenced_token_path` reads
  `agent.kas_token_path`), so removing a profile does not unfence a directory a running session
  still uses.
- **No mask exception is needed.** Claude Code's routing is `Routing.SEEDED_SETTINGS`, outside
  `tool_gate.ENFORCED_ROUTINGS`, so `adapter_hidden_credential_dirs` is empty for it today and
  stays empty. A base whose child is masked (codex) needs its own-leaf exclusion re-anchored to
  its profile's directory alone; that is why codex is not in Phase 1.
- **Only the owner writes it.** `config.json` is sealed read-only in every sandbox
  (`sandbox_leaves._CREW_READONLY_LEAVES`, the same seal that protects `agent.sandbox`), and an
  in-sandbox write is held pending until the owner applies it
  (`config/loosening_provenance.py`, which covers every key with no key table). The config route
  adds the host-owner check above.
- **Same trust as today's override.** Pointing a profile at a directory is what an owner already
  does by setting `CLAUDE_CONFIG_DIR` in the gateway's environment, which `host_auth` declares
  and the floor anchors. A profile scopes that to the sessions that name it.

## 6. Phases

1. **Config-only profiles for `claude`** (this RFC). Exit criteria: a session, a sub-agent and a
   Bot started on `claude-work` spawn with `acp_backend == "claude"` and the profile's
   `CLAUDE_CONFIG_DIR`; two profiles produce different `ChatRuntimeKey`s; a profile's
   `.credentials.json` and `settings.json` are refused to agent file tools in a base session; with
   no profile configured, every target set and selection answer equals main's.
2. A Settings row that lists, adds and removes profiles through the same validator and route.
3. A `codex` base, with the mask's own-leaf exclusion re-anchored per profile.
4. Profile ids in `agent.acp_failover` chains.

## 7. Backward compatibility

With `agent.harness_profiles` absent nothing changes: `base_of` returns its input, and the floor
and selection answers are the same. Removing a profile leaves any stored profile id in place; it
then degrades to the floor with the logged reason every unknown backend gets (H3) or refuses its
Bot (H17), and never runs on the base account. A `git revert` restores main.

## 8. Alternatives considered

- **Register each profile as a selectable backend.** Rejected: every set membership, routing
  read, card and parity test would have to learn the id, which is the reach a selection spelling
  avoids.
- **A generic custom harness (#37975).** A larger question with its own trust review. Profiles
  answer the two-sign-in case without it.
- **Allow `CLAUDE_CONFIG_DIR` in `agent.env` or per Bot.** Rejected: it applies to every process
  that takes that env, and the floor would not know the directory.
- **Crew-chosen directories under the data home.** Rejected: the data home's leaves are each
  classified hidden, read-only or visible for sandboxed children (`sandbox_leaves.py`, pinned by
  `test_sandbox_governance_mask`), and the harness must write its own sessions under its
  directory, so a profile leaf there would need a per-spawn write carve-out.

## 9. Decision requested

Accept Phase 1: `agent.harness_profiles` for base `claude`, translated to the base inside the
existing selection gates, applied as one `extra_env` variable in the provider factory, with
each profile directory anchored on the read and write floor.

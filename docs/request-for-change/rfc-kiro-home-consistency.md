---
title: With KIRO_HOME set, Kiro Crew's own readers use the folder the engine loads
status: draft
author: jstrunk (drafted with an agent session)
created: 2026-11-19
last-audited: 2026-12-29
audited-at: 346b52a80b
doc-pr: 39590
implementation-prs: []
tracking-issues: [39215, 12986]
supersedes: []
superseded-by: []
---

# RFC: `KIRO_HOME` consistency for the readers still split on main

Status: draft. Nothing is built and this document changes no code. It answers
[#39215](https://github.com/kirodotdev/KiroCrew/issues/39215), where a
maintainer asked for a design sign-off through this process. A maintainer
decides the one open question below and records it on this Status line. Every
code reference was read on main at `346b52a80b` (2026-12-29). Code is cited by
symbol and file, because `scripts/docs_lint.py` flags `file.py:NNN` citations.

## Summary

Kiro Crew runs only its own KAS engine
(`docs/decisions/2026-12-17-kiro-crew-runs-only-its-own-kas-engine-and-drops-kiro-cli.md`).
The pinned engine resolves its user folder from `KIRO_HOME` when that is set,
and reads its skills, steering, hooks, workflows and `settings/mcp.json` under
it. Kiro Crew already follows `KIRO_HOME` for the MCP registry and for the skill
scope a session gets. Several dashboard and context readers still read the host
`~/.kiro`, so under a relocated `KIRO_HOME` (every pod sets one) they show and
edit files the session does not load.

This RFC proposes two things:

1. **Consistency (a bug fix).** Each reader below resolves its folder through
   `kiro_home()` at call time, so the dashboard, the per-chat steering plan and
   the member snapshot name the folder the engine loads.
2. **Scope (a proposal for maintainers).** `KIRO_HOME` names the whole instance,
   on every harness. This matters only for the readers that feed shared,
   instance-wide artifacts (prompts and hooks). See "Shared readers".

With `KIRO_HOME` unset, nothing changes: `kiro_home()` returns `~/.kiro`.

## Already done on main

These followed `KIRO_HOME` after this RFC was first written, and are not part of
it any more:

- The MCP registry the spec builder merges: `_kiro_mcp_json` in
  `src/kiro_crew/agent.py`.
- The dashboard's MCP page reader, writer and lock: `_global_mcp_json` and
  `_mcp_lock_path` in `src/kiro_crew/dashboard/handlers/mcp_config_files.py`.
- App bridge reads, discovery, cleanup and OAuth discovery:
  `src/kiro_crew/apps/bridges_agents.py`,
  `src/kiro_crew/mcp_discovery_server_info.py`, `_kiro_mcp_json` in
  `src/kiro_crew/mcp_cleanup.py`, and `src/kiro_crew/mcp_oauth_discovery.py`.
- The skill scope a session gets: `inherited_skill_globs` in
  `src/kiro_crew/agent_discovery_parts/skill_scope.py` and
  `_default_tree_globs` in `src/kiro_crew/acp/kas_skill_scope.py`.

Because Crew's global file is now the `KIRO_HOME` file, `_kiro_home_servers` in
`src/kiro_crew/acp/kas_settings_mcp.py` always returns nothing outside tests.
Removing it is a tidy-up the implementation can include.

## Readers still split on main

Under a relocated `KIRO_HOME`, each of these reads `Path.home() / ".kiro"`
while the engine reads the same subtree under `KIRO_HOME`.

**Skills.** Sessions load `$KIRO_HOME/skills` (above). The dashboard's
`kiro-user/` roots still use the host folder: `_canonical_skill_roots` and
`_resolve_skill_root` in `src/kiro_crew/dashboard/handlers/_shared_skill_roots.py`
(the skill editor's read, write and create), `_skill_key_roots` in
`src/kiro_crew/dashboard/handlers/_shared_skill_catalog.py` (the Agent
Templates picker), and `_kiro_skill_roots` and `_collect_skills_in_view` in
`src/kiro_crew/dashboard/handlers/_shared_skill_listing.py` (the skill
listing). The editor therefore edits skills sessions do not load, and cannot
open the ones they do.

**Global steering.** The engine lists global steering from its user folder,
which follows `KIRO_HOME`. Main's own code says so:
`harness_loads_global_steering` in `src/kiro_crew/context_assembly/member.py`
answers False under a relocated `KIRO_HOME` for exactly this reason, with a
`shortcut:` note to drop the check once the essentials read the Kiro home's
tree. The readers that still use the host tree:

- the Steering tab: `steering_roots` in
  `src/kiro_crew/dashboard/handlers/steering.py` (a pod's tab writes the
  host's real `~/.kiro/steering`);
- the per-chat steering plan: `_tree_root` in `src/kiro_crew/steering_plan.py`,
  which marks host files as reaching the session natively;
- the member snapshot: `documents_for_member` and
  `global_always_steering_documents` in
  `src/kiro_crew/member_essential_context.py`;
- the folder-steering dedup root: `_double_load_roots` in
  `src/kiro_crew/folder_steering.py`, which treats the host tree as already
  delivered.

`_workspace_steering_entry` in `src/kiro_crew/acp/kas_steering.py` carries the
same `shortcut:` note.

**Hooks.** The engine's hooks module reads `<user folder>/hooks`. Crew's
default hooks folder is `_DEFAULT_KIRO_HOOKS_DIR` in `src/kiro_crew/agent.py`
(host `~/.kiro/hooks`), used by the script autoimport in
`src/kiro_crew/agent_materialization/kiro_hooks.py` and by
`resolved_kiro_hooks_dir` for the standalone hook files. A configured
`agent.kiro_hooks_dir` keeps winning and keeps its `$HOME` containment rule;
only the default moves.

**KAS workflow recipes.** The engine's home recipe folder is
`<user folder>/workflows`. The dashboard writes and removes global recipes under
the host folder: `_workflows_dir` and `_global_workflows_root` in
`src/kiro_crew/dashboard/handlers/kas_workflows.py`. A recipe saved from a pod's
dashboard lands on the host and the pod's engine does not see it.

**Two small MCP readers.** `configured_mcp_aliases` in
`src/kiro_crew/mcp_discovery_config.py` reserves names from
`user_home / ".kiro" / "settings" / "mcp.json"`, not from the registry the spec
builder reads. `_LEGACY_SHARED_MCP_PATH` in `src/kiro_crew/apps/bridges_mcp.py`
scrubs legacy app entries from the host file only; see Open questions.

**Prompts.** No engine reader was found; prompts are expanded by Crew. All of
Crew's readers use the host folder: `_user_prompts_dir` in
`src/kiro_crew/quick_prompts.py`, `_prompt_read_root` and `_user_prompt_dir` in
`src/kiro_crew/dashboard/handlers/prompts_paths.py`, and the global scan in
`_build_prompt_base` in `src/kiro_crew/dashboard/handlers/__init__.py`. They agree
with each other, so this is a scope question rather than a split; see "Shared
readers".

**Docstring.** The `kiro_home()` docstring in `src/kiro_crew/config/paths.py`
still lists session transcripts among the host readers, though
`kiro_sessions_dir` follows `KIRO_HOME`.

Not in scope: `~/.kiro/crew`, which has its own override (`KIROCREW_HOME`), and
the sandbox. `src/kiro_crew/sandbox_seals.py` already seals both spellings of the
registry; this RFC adds, removes and widens no seal.

## Design

One accessor per subtree in `src/kiro_crew/config/paths.py`, each
`kiro_home() / <leaf>` and evaluated at call time, for `skills`, `steering`,
`hooks`, `workflows` and `prompts`. Every reader above calls one. Module-level
names that tests patch stay as override hooks that default to `None`, as
`_kiro_mcp_json` already does. With `KIRO_HOME` unset each accessor returns the
path the code builds today.

**Steering position.** The Steering tab, the per-chat steering plan and the
member snapshot show the folder the engine actually loads, and the dedup skips
that folder. No new setting is proposed. Once the snapshot reads the same tree,
`harness_loads_global_steering` can drop its `KIRO_HOME` check, as its own
`shortcut:` note says.

**Trust base.** The Steering tab and the KAS recipe writer contain their writes
under the real home. A `KIRO_HOME` outside `$HOME` needs a rule for whether the
tab may write there. The proposal: admit the resolved `kiro_home()` as a root
when `KIRO_HOME` is set, since `kiro_home()` already refuses system folders. A
maintainer may prefer to keep `$HOME` containment and show such a tree read-only.

## Shared readers: a proposal for maintainers

**Proposal.** With `KIRO_HOME` set, the prompts and hooks readers follow it for
every harness on the instance, as the skills and steering readers would.
`KIRO_HOME` would then name one instance, not part of one.

Why: both feed one instance-wide artifact. The hooks folder is folded into the
one authored spec, and Crew expands a prompt into message text before any
harness sees it. A per-harness split would need a second spec and a second
prompt library per instance.

**Rejected alternative: keep non-KAS harnesses on the host readers.** For it:
nothing a Claude Code, Codex, OpenCode or Pi chat sees changes on an instance
with `KIRO_HOME` set, and a pod on those harnesses keeps the operator's host
prompts and hooks. Against it: the dashboard would need to say which harness
each edit reaches, a pod would keep writing the host's folders, and the rule is
harder to state and test.

This needs a maintainer ruling. Until then, only the consistency fixes for
skills, steering and workflows (which read what the engine reads) are proposed
without reservation.

## Backward compatibility

With `KIRO_HOME` unset: no change.

With `KIRO_HOME` set (pods, test rigs, eval runs, or by hand), the dashboard
lists and edits the files under `KIRO_HOME`. Skills, steering and recipes that
exist only on the host stop appearing in the dashboard; sessions did not load
them anyway. If the shared-readers proposal is accepted, host-only prompts and
hook scripts also stop reaching that instance's chats. Nothing is copied, moved
or deleted. The gateway logs one line at start when `KIRO_HOME` is set and the
host folder still holds content in one of the moved subtrees, naming both
folders.

## Rollback

Each change reverts with `git revert`. Files written under `KIRO_HOME` while it
was live stay there, and the engine keeps reading them. The dashboard goes back
to listing the host folders. Nothing is lost. There is no environment-variable
workaround: pointing `KIRO_HOME` at `~/.kiro` would also move the registry and
agents that already follow it.

## How it is tested

- **Decoy home.** `HOME` and `KIRO_HOME` on two scratch folders, one marker
  file in each subtree of each. Each reader above must name the `KIRO_HOME`
  marker and not the host one. On main the same test fails because the reader
  names the host marker.
- **Unset.** Each accessor equals the old expression with `KIRO_HOME` unset.
- **Call time.** Changing `KIRO_HOME` after import moves the next call.
- **Sweep.** A ratchet that fails on a new `Path.home() / ".kiro" / <leaf>` for
  the moved leaves outside an allowlist.
- **Real machine.** On a pod (which sets `KIRO_HOME` itself), on main first:
  save a global steering file and a global KAS recipe from the dashboard and
  show they land in the host `~/.kiro`, and that a KAS chat in the pod does not
  load them. On the change: the same edits land under the pod's `kiro` folder,
  the host folder is untouched, and the chat loads them. The MCP page is a
  regression check only, since main already writes the pod's file.

## Known limits

- The engine-side reads above come from the pinned engine's bundle, not from a
  live run. The real-machine check confirms them.
- Display labels that name `~/.kiro` (for example `_KIRO_GLOBAL_SURFACE`) are a
  follow-up.

## Open questions

1. **Shared readers.** Accept the proposal above, or keep non-KAS harnesses on
   the host prompts and hooks. A maintainer decides.
2. **Trust base** for a `KIRO_HOME` outside `$HOME` (Design).
3. **The legacy scrub.** Should `_LEGACY_SHARED_MCP_PATH` also run against the
   `KIRO_HOME` file? The proposal: scrub the registry under `kiro_home()`, and
   leave the host file alone from a relocated instance.

## Is an RFC still needed?

The remaining scope is a set of readers moving to an accessor that already
exists. If maintainers agree that the skills, steering and workflow readers
should name what the engine loads, a plain bug-fix PR against #39215 may be
enough, without this RFC. Maintainers decide; the shared-readers question is the
only part that needs a ruling.

---
title: Defer MCP tools on KAS for an agent whose spec grants no Tool Search loader
summary: "Accepted 2026-12-17 by maintainer bolichen97 in [the sign-off on #54870](https://github.com/kirodotdev/KiroCrew/pull/54870). Nothing built: [#51114](https://github.com/kirodotdev/KiroCrew/pull/51114) is open, not merged. Answers [#49320](https://github.com/kirodotdev/KiroCrew/issues/49320); maintainer buluoray (owner decision 2026-12-09) answered its questions in [this comment](https://github.com/kirodotdev/KiroCrew/pull/49321#issuecomment-7742725858). Verified at `41fc0c77648`: on KAS, a spec that grants no `tool_search` loader has every MCP tool it can call put on `toolSearch.neverDefer` (`loaderless_never_defer_ids` in `src/kiro_crew/agent_sdk/tool_search.py`, called from `src/kiro_crew/acp/runtime_spawn_launch.py`), although the KAS 3.9.0 engine gives every agent its loader tools unless `excludedTools` removes them. Proposes letting those tools defer unless the spec removes the engine's loader, keeping one-by-one picks, `mcp_server_wait` and Connection servers loaded. Carries an engine test run against KAS 3.9.0."
status: accepted
author: buluoray
created: 2026-12-08
last-audited: 2026-12-09
audited-at: 41fc0c77648
doc-pr: 49321
implementation-prs: [51114]
tracking-issues: [49320]
supersedes: []
superseded-by: []
---

# RFC: Defer MCP tools on KAS for an agent whose spec grants no Tool Search loader

**Status:** accepted 2026-12-17 by maintainer bolichen97 in
[the sign-off on #54870](https://github.com/kirodotdev/KiroCrew/pull/54870). Maintainer
buluoray answered the open questions on 2026-12-09 (section 8). Nothing is built, and this document changes no code. It
answers [#49320](https://github.com/kirodotdev/KiroCrew/issues/49320). Crew claims
were checked at `origin/main` `41fc0c77648`; citations name a file and a symbol.
Engine claims come from the minified KAS 3.9.0 bundle
(`node_modules/@kiro/agent/dist/server/acp-server.js`, cited by the bundle's own
function labels). The engine's tool filter was RUN (section 4); every other engine
claim is marked "read, not run".

**Correction.** The first version of this RFC rested on a false premise: that an
agent whose `tools` names no `tool_search` loader cannot reach a deferred tool on
KAS, so Crew would have to add `tool_search` to the spec it projects. Two reviews
found, and the bundle shows, that KAS gives every agent its loader tools itself:
`filterToolsWithFlags` always unions the tools tagged `@mcp-disclosure`
(`load_resource`, `tool_load`, `tool_call`), whatever `tools` grants, and
`applyDeferral` hands the session `load_resource` always and `tool_call` whenever
anything is deferred. Adding `tool_search` would grant nothing on KAS. The one
thing that does take the loader away is the spec's own `excludedTools`: the same
`filterToolsWithFlags` subtracts it after that union, matching ids and tags, so an
entry such as `read`, `@builtin`, `tool_*` or `tool_call` removes the loader. This
version is built on that.

## 1. Problem

On KAS, Crew tells the engine which MCP tools stay in every request through
`toolSearch.neverDefer`; KAS defers every other MCP tool (`isBeltPinned`, read, not
run).

For a spec that grants no `tool_search`, `@builtin` or `*`, Crew puts every MCP
tool the spec can call on that list (`_handshake_client_capabilities` in
`src/kiro_crew/acp/runtime_spawn_launch.py` calls `loaderless_never_defer_ids` in
`agent_sdk/tool_search.py`). Crew does so because it models such a session as one
with no way to reach a deferred tool (`_refuse_if_loader_unreachable` in
`acp/runtime_session_setup.py`). On KAS that model is wrong (see the correction
above).

A hand-written agent that names its servers one by one (`"tools": ["read",
"shell", "@server-a", "@server-b", ...]`) is this case. With a few dozen servers, a
new chat starts near the end of the window and fails after its first compaction.

Measured with the repo's own functions (`spec_grants_tool_search`,
`loaderless_never_defer_ids`, `job_tool_ids`, `kas_client_meta_settings`), 44
stub servers x 12 tools, Tool Search on:

| Spec `tools` | MCP server per chat | MCP server shared |
|---|---|---|
| `@server` entries, no `tool_search` | 528 tools pinned | 528 tools pinned |
| same plus `tool_search` | 0 pinned | 0 pinned |
| `"*"` | 0 pinned | 0 pinned |

Sharing a server does not change the answer: the handshake judges the user-level
spec (`_projected_spawn_spec` -> `resolve_projected_spec` in
`acp/harness/kas_spec_projection.py`), not the broker overlay.

## 2. Change

On KAS, with `agent.tool_search` on, Crew lets MCP tools defer by default. It keeps
every granted MCP tool loaded only when the spec's `excludedTools` removes the
engine's loader tools. The projection is not changed: no string is added, and the
person's agent file is never written.

One new predicate in `agent_sdk/tool_search.py`, "the engine's loader survives this
spec": none of `load_resource`, `tool_call` (tags `read`, `@builtin`,
`@mcp-disclosure`) is matched by an `excludedTools` entry under KAS's own rules
(exact id, the shell alias pair, a tag, a `*`/`?` glob), after Crew's own name
expansion (`expand_kiro_cli_tool_exclusions` in `platform/tool_names.py`).

For a spec that grants no loader itself and whose engine loader survives,
`neverDefer` is its own branch (it replaces `loaderless_never_defer_ids` there):

1. each tool the spec names one by one (`@server/tool`, no glob), since the author
   picked it (section 8, answer 2);
2. `kirocrew-core::mcp_server_wait` (`_MCP_LOADING` in `agent_sdk/tool_search.py`)
   when mounted, as today;
3. every tool of a granted Connection server (at the handshake the projection's own
   test, `crew_connection_slug` in `acp/kas_env_launch.py`; a bridge is registered
   only later, per session), until Connection tools called through the
   loader stop being refused (#40609, section 8, answer 1). That line then goes, in
   its own PR.

When the loader does not survive, today's `loaderless_never_defer_ids` stays: every
granted tool is loaded, because the session could not load one.

For a custom agent that Crew added its own servers to (today
`custom_agent_never_defer_ids`), the same split applies: Crew's added servers stay
behind the loader as today, its `CUSTOM_AGENT_JOB_TOOLS` stay loaded, and items 1-3
are added. An operator who set `ASBX_KIRO_MANDATORY_MCPS` keeps deciding alone:
Crew adds nothing beside it, as today.

`neverDefer` is set once per process, from the spec it was started for. A sub-agent
Crew registers on that process (`acp/kas_subagent_targets.py`) runs under its own
policy. So the process keeps today's pinning when any registered sub-agent's own
`excludedTools` removes the engine loader; otherwise that sub-agent could not reach
its deferred tools.

`toolSearch.enabled` goes out as `true` when the loader survives. KAS does not read
it (it reads only `toolSearch.neverDefer`, read, not run), but Crew does: the session
refusal and process sharing read it from the wire (`_tool_search_wire`), and the
`loader_granted` input of `kas_client_meta_settings` becomes the new predicate.

| Site | Today | After |
|---|---|---|
| handshake, `_handshake_client_capabilities` (`acp/runtime_spawn_launch.py`) and `kas_client_meta_settings` (`agent_sdk/tool_search.py`) | loaderless: everything pinned, `enabled: false` | loader survives: the branch above and `enabled: true`; else unchanged |
| session refusal, `_refuse_if_loader_unreachable` (`acp/runtime_session_setup.py`) | refuses a spec with no `tool_search` | on KAS refuses only a spec whose loader does not survive |
| process sharing, `agent_pins_tool_surface` (`acp/chat_runtime_sharing.py`) | keys a spec with no `tool_search` | unchanged (section 10) |
| projection, `_project_tools` (`acp/kas_agents.py`) | - | unchanged |
| cloud workspace, the loader re-append in `acp/runtime_remote_workspace.py` | authored grant | unchanged |
| app servers, the app-server branch of `acp/default_crew_servers.py` | authored grant | **unchanged**: it mounts app servers only for a spec that grants the loader itself |

The rule is checked against KAS 3.9.0. `neverDefer` goes out in `initialize`, before
the engine reports its own version, so Crew places the engine before the spawn: on
its own bundle route the engine version is the one it pinned and installed; on the
kiro-cli relay route it is the kiro-cli version Crew already reads
(`kiro_cli_version_at` in `kiro_cli.py`). An engine Crew cannot place at 3.9.0 or
later keeps today's pinning.

## 3. Lines it must hold

**A. The loader reaches only tools the spec grants.** KAS builds the loader's
catalogue from the deferred tools, filtered by
`filterToolsWithFlags(deferred, toolPolicyForAgent(agent))` with the policy
`{allowedTools: agent.tools, excludedTools, includeMcpJson, includePowers}`: a tool
passes only when a `tools` entry matches its id or a tag, then `excludedTools` is
subtracted. The session's final tool list goes through the workspace's
`filterTools`, which runs the same `filterToolsWithFlags` under the same policy.
Run: section 4, checks 3-6 and 9.

Outside this change, and unchanged by it, the catalogue has two more sources
(read, not run): deferred built-ins, under the same policy; and Power tools, which
join only when the policy reaches `kiro_powers` (`includePowers`). An operator's
`ASBX_KIRO_MANDATORY_MCPS` adds its servers' tools for every agent, as it does today.
`includeMcpJson: true` would let every MCP tool through the filter; Crew never sends
`true` (the `includeMcpJson` flag loop in `acp/kas_agents.py`).

**B. Deny rules, approvals and hooks see a loaded tool as they see a pinned one.**
A deferred call arrives as `tool_call` with a `{tool_id, arguments}` envelope; the
default agent already calls every MCP tool this way. Crew unwraps the envelope
where it judges arguments (`_workspace_call_arguments` in
`acp/_dispatch_parts/permission_requests.py`, `acp/_dispatch_parts/surfaced_text.py`,
`event_input_digest` in `session_directive.py`, all through
`deferred_call_arguments`). KAS's own permission path for `tool_call` reads the
agent's policy (`getPolicy`; read, not run). One difference is not settled: a
pinned MCP tool passes the engine's capability filter (`filterDenied`, capability
`mcp`), while a deferred catalogue entry does not, so a policy that denies `mcp`
hides pinned tools but leaves deferred ones listed (read, not run). Whether a call
to such an entry is then refused was not checked; the build checks it, and if it
is not refused, Crew keeps today's pinning for a spec under such a policy. One
known gap fails closed: a
Connection tool called through the loader is refused (#40609), which is why those
servers stay loaded (section 2, item 3).

**C. The person's file is never edited.** Nothing in the projection changes.

## 4. Reviews and the engine test

Four review passes, labelled by the model that answered (its run record):

| Round | Model | Verdict | Outcome |
|---|---|---|---|
| attack on the first design | `claude-sonnet-4.5` | BREAKS | findings 1-5 below |
| first design, after the first engine test | `claude-opus-5.5` | CHANGES | found the false premise; also findings 6-8 |
| first design, after the first engine test | a second reviewer model | CHANGES | found the same premise and that `excludedTools` removes the loader; finding 9 |
| this design | `claude-opus-5.5` | CHANGES | premise confirmed; findings 10-15, all folded in |

| Finding | Disposal | Rests on |
|---|---|---|
| 1. A Crew site reading the projected spec could widen grants | Moot: the projection no longer changes. The app-server branch keeps reading the authored grant. | Crew code, read |
| 2. The new predicate does not exist | Expected: it is the proposal. | - |
| 3. The session refusal would pass | It now passes exactly when the engine loader survives, which is when deferred tools are reachable. | Crew code read; engine run (checks 7-8) |
| 4. A sub-agent inherits the parent's tools | Not in Crew (the refusal reads the session's own entry). Not in KAS: a sub-agent starts with `withToolPolicy(SC(subagent))`, its own policy. | binding read; filter run (check 9) |
| 5. The catalogue filter was only read | Closed: it runs below. | engine run |
| 6. The false premise: KAS always gives the loader | Accepted; this version is built on it (correction above). | engine read; checks 1, 7-8 run |
| 7. The catalogue has more sources (built-ins, powers, mandatory servers) | Named in 3.A; unchanged by this change. | read, not run |
| 8. A Connection server whose tool names Crew does not hold yet is deferred and refused | Accepted as a known limit until #40609 (section 6). | Crew code, read |
| 9. `excludedTools` can remove the loader | Accepted; it is the predicate in section 2. | engine run (checks 7-8) |
| 10. With `enabled: false` the session refusal never fires | Accepted: `enabled: true` when the loader survives (section 2). | Crew code, read |
| 11. The custom-agent and operator-list branches were not covered | Accepted: named in section 2. | Crew code, read |
| 12. A registered sub-agent whose `excludedTools` removes the loader | Accepted: the process keeps today's pinning then (section 2). | Crew code and engine, read |
| 13. A half predicate (checking `tool_call` only) passed the test | Fixed: `load_resource` alone is now a case; the half predicate turns checks 7-8 red. | engine run |
| 14. No mechanism for the version gate | Accepted: named in section 2. | Crew code, read |
| 15. Capability denies treat pinned and deferred tools differently | Named in 3.B as unsettled; the build checks it. | engine, read |

**Engine test.** The script copies the KAS 3.9.0 bundle's own functions out of the
installed file at run time and runs them: `filterTools`, `filterToolsWithFlags`,
`matchesPattern`, `globMatch`, `isGlobPattern`, `unionTools`, `toolPolicyForAgent`,
`getToolCapability` and the tables they read. It replicates, as read from the
bundle, the split in `partitionMcpTools`, the list `applyDeferral` returns
(loaded tools, `load_resource`, and `tool_call` when anything is deferred) and the
workspace's final `filterTools` pass. `crewNeverDefer` simulates the rule of
section 2. Spec: `tools: ["read", "@a", "@b/p"]`, `excludedTools: ["@a/z"]`, plus
each of `read`, `@builtin`, `tool_*`, `tool_call`, `load_resource` for the case where the loader is
removed; servers `a` (`x`, `y`, `z`), `b` (`p`, `q`), `c` (`r`).

```text
$ node engine_catalogue_test.mjs <KAS 3.9.0 acp-server.js>
PASS 1 loader survives: engine gives the agent load_resource and tool_call: [true]
PASS 2 loader survives: only the one-by-one pick b/p stays loaded: ["@b/p"]
PASS 3 loader survives: catalogue holds only granted tools: ["@a/x","@a/y"]
PASS 4 excludedTools a/z is reachable nowhere: []
PASS 5 ungranted b/q and c/r are reachable nowhere: []
PASS 6 every granted tool is reachable: ["@b/p","@a/x","@a/y"]
PASS 7 excludedTools ["read"]: every granted tool stays loaded: ["@a/x","@a/y","@b/p"]
PASS 8 excludedTools ["read"]: nothing granted is unreachable: ["@a/x","@a/y","@b/p"]
PASS 7 excludedTools ["@builtin"]: every granted tool stays loaded: ["@a/x","@a/y","@b/p"]
PASS 8 excludedTools ["@builtin"]: nothing granted is unreachable: ["@a/x","@a/y","@b/p"]
PASS 7 excludedTools ["tool_*"]: every granted tool stays loaded: ["@a/x","@a/y","@b/p"]
PASS 8 excludedTools ["tool_*"]: nothing granted is unreachable: ["@a/x","@a/y","@b/p"]
PASS 7 excludedTools ["tool_call"]: every granted tool stays loaded: ["@a/x","@a/y","@b/p"]
PASS 8 excludedTools ["tool_call"]: nothing granted is unreachable: ["@a/x","@a/y","@b/p"]
PASS 7 excludedTools ["load_resource"]: every granted tool stays loaded: ["@a/x","@a/y","@b/p"]
PASS 8 excludedTools ["load_resource"]: nothing granted is unreachable: ["@a/x","@a/y","@b/p"]
PASS 9 sub-agent catalogue holds only its own grants: ["@c/r"]

all passed
```

Each check turns red under at least one deliberate break (`MUTATE=<name>`):

| Break | What it changes | Checks that turn red |
|---|---|---|
| `ignore_exclusions` | Crew defers even when the loader is removed | 7, 8 |
| `always_pin` | Crew pins everything, as today | 1, 2, 3, 9 |
| `include_mcp_json` | the policy lets every MCP tool through | 3, 5, 6, 9 |
| `drop_exclusions` | the policy forgets `excludedTools` | 3, 4, 6, 8 |
| `parent_policy` | the sub-agent runs under the parent's policy | 9 |
| half predicate | Crew checks only `tool_call` | 7, 8 (`load_resource` case) |

<details>
<summary>engine_catalogue_test.mjs</summary>

```js
// Runs the KAS 3.9.0 engine's own tool-filter functions, copied verbatim out of
// the installed bundle at run time, to check the RFC's rule:
//   on KAS, Crew lets MCP tools defer unless the spec's excludedTools removes
//   the engine's loader tools; then it keeps every granted tool loaded.
//
// Engine code that runs: filterTools (N_r), filterToolsWithFlags (v$),
// matchesPattern (bX), globMatch (M_r), isGlobPattern (Pj), unionTools (DSe),
// toolPolicyForAgent (SC), getToolCapability (Wk) and the tables they read.
// Replicated here, read from the bundle: the split in partitionMcpTools (a tool
// stays loaded when its `server::tool` id is on neverDefer), applyDeferral
// returning [...loaded, load_resource, tool_call when anything is deferred],
// and the workspace's final filterTools pass, v$(tools, policy).
// The proposed Crew rule is simulated by `crewNeverDefer`; MUTATE=<name>
// breaks it on purpose so each check can be shown to catch a wrong rule.
import fs from "node:fs";

const BUNDLE = process.argv[2];
const MUTATE = process.env.MUTATE || "";
const src = fs.readFileSync(BUNDLE, "utf8");

function extractFn(name) {
  const start = src.indexOf(`function ${name}(`);
  if (start < 0) throw new Error(`no function ${name}`);
  let i = src.indexOf("{", start), depth = 0;
  for (; i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}" && --depth === 0) return src.slice(start, i + 1);
  }
  throw new Error(`unbalanced ${name}`);
}
function extractInit(name, opener) {
  // Also matches `name=Object.freeze(<opener>...)`, closing the call after it.
  const re = new RegExp(`[,;]${name.replace(/\$/g, "\\$")}=(Object\\.freeze\\()?\\${opener}`);
  const m = re.exec(src);
  if (!m) throw new Error(`no init ${name}`);
  const closer = opener === "{" ? "}" : "]";
  let i = m.index + m[0].length - 1, depth = 0;
  for (; i < src.length; i++) {
    if (src[i] === opener) depth++;
    else if (src[i] === closer && --depth === 0) return src.slice(m.index + 1, i + 1) + (m[1] ? ")" : "");
  }
  throw new Error(`unbalanced ${name}`);
}

const fns = ["Pj", "M_r", "bX", "OZo", "dfl", "N_r", "DSe", "v$", "SC", "Wk"].map(extractFn);
const env = `
  var ${extractInit("ot", "{")};
  var ${extractInit("fqu", "{")};
  var ${extractInit("hqu", "[")};
  var ${extractInit("lfl", "{")};
  var afl="@tool-server", cfl="@sandbox";
  var HGt=new Set(["execute_bash","execute_pwsh"]), ufl=new Set(["job_list","job_cancel"]);
  var W$o=new Set(["skill"]);
  var Ij=[]; // ASBX_KIRO_MANDATORY_MCPS unset
  ${fns.join("\n")}
  return { v$, SC, bX, ot };
`;
const engine = new Function(env)();
const { ot } = engine;

// The engine's loader tools, with the tags the bundle gives them.
const loaderTag = [ot.READ, ot.BUILTIN, ot.MCP_DISCLOSURE];
const LOAD_RESOURCE = { id: "load_resource", tags: loaderTag };
const TOOL_CALL = { id: "tool_call", tags: loaderTag };

const mcp = (server, tool) => ({
  id: `${server}__${tool}`,
  tags: [`@${server}/${tool}`, `@${server}`, ot.MCP],
  server, tool,
});
const MCP = [mcp("a", "x"), mcp("a", "y"), mcp("a", "z"), mcp("b", "p"), mcp("b", "q"), mcp("c", "r")];
const key = (t) => `${t.server}::${t.tool}`;
const name = (t) => t.tags[0].startsWith("@") ? t.tags[0] : t.id;

// The proposed Crew rule. Granted MCP tools come from the spec's own grants.
function loaderSurvives(agent) {
  if (MUTATE === "ignore_exclusions") return true;
  if (MUTATE === "always_pin") return false;
  const ex = agent.excludedTools || [];
  return [LOAD_RESOURCE, TOOL_CALL].every((t) => !ex.some((e) => engine.bX(t, e)));
}
function crewNeverDefer(agent, picks) {
  const granted = engine.v$(MCP, engine.SC(agent));
  return loaderSurvives(agent) ? picks : granted.map(key);
}

// One session's tool surface, as the engine builds it.
function surface(agent, neverDefer) {
  const nd = new Set(neverDefer);
  const loaded = MCP.filter((t) => nd.has(key(t)));
  const deferredAll = MCP.filter((t) => !nd.has(key(t)));
  let policy = engine.SC(MUTATE === "parent_policy" && agent.id === "helper" ? keepSpec() : agent);
  if (MUTATE === "include_mcp_json") policy = { ...policy, includeMcpJson: true };
  if (MUTATE === "drop_exclusions") policy = { ...policy, excludedTools: undefined };
  const catalogue = engine.v$(deferredAll, policy);
  const out = [...loaded, LOAD_RESOURCE, ...(catalogue.length > 0 ? [TOOL_CALL] : [])];
  const finalTools = engine.v$(out, policy);
  const hasLoader = finalTools.includes(LOAD_RESOURCE) && finalTools.includes(TOOL_CALL);
  return {
    direct: finalTools.filter((t) => t.server).map(name),
    loader: hasLoader,
    catalogue: catalogue.map(name),
    reachable: [...finalTools.filter((t) => t.server), ...(hasLoader ? catalogue : [])].map(name),
  };
}

let failed = 0;
function check(label, got, want) {
  const ok = JSON.stringify([...got].sort()) === JSON.stringify([...want].sort());
  if (!ok) failed++;
  console.log(`${ok ? "PASS" : "FAIL"} ${label}: ${JSON.stringify(got)}${ok ? "" : ` want ${JSON.stringify(want)}`}`);
}
const granted = (agent) => engine.v$(MCP, engine.SC(agent)).map(name);

// Case B: the loader survives. No `tool_search` in tools; the engine adds it.
function keepSpec() { return keep; }
const keep = { id: "probe", tools: ["read", "@a", "@b/p"], excludedTools: ["@a/z"] };
const b = surface(keep, crewNeverDefer(keep, ["b::p"]));
check("1 loader survives: engine gives the agent load_resource and tool_call", [b.loader], [true]);
check("2 loader survives: only the one-by-one pick b/p stays loaded", b.direct, ["@b/p"]);
check("3 loader survives: catalogue holds only granted tools", b.catalogue, ["@a/x", "@a/y"]);
check("4 excludedTools a/z is reachable nowhere", b.reachable.filter((t) => t === "@a/z"), []);
check("5 ungranted b/q and c/r are reachable nowhere", b.reachable.filter((t) => ["@b/q", "@c/r"].includes(t)), []);
check("6 every granted tool is reachable", b.reachable, granted(keep));

// Case A: excludedTools removes the loader (by tag, by id glob, by id).
for (const ex of [["read"], ["@builtin"], ["tool_*"], ["tool_call"], ["load_resource"]]) {
  const strip = { id: "strip", tools: ["read", "@a", "@b/p"], excludedTools: [...ex, "@a/z"] };
  const a = surface(strip, crewNeverDefer(strip, ["b::p"]));
  check(`7 excludedTools ${JSON.stringify(ex)}: every granted tool stays loaded`, a.direct, granted(strip));
  check(`8 excludedTools ${JSON.stringify(ex)}: nothing granted is unreachable`, a.reachable, granted(strip));
}

// Finding 4: a sub-agent runs under its own policy (the engine starts it with
// withToolPolicy(SC(subagent)); that binding is read, the filter is run).
const sub = { id: "helper", tools: ["read", "@c/r"] };
check("9 sub-agent catalogue holds only its own grants", surface(sub, crewNeverDefer(sub, [])).catalogue, ["@c/r"]);

console.log(failed ? `\n${failed} FAILED${MUTATE ? ` (MUTATE=${MUTATE})` : ""}` : `\nall passed${MUTATE ? ` (MUTATE=${MUTATE})` : ""}`);
process.exit(failed ? 1 : 0);
```

</details>

## 5. What a person notices

The agent file is unchanged. A new chat starts with far less context. The first
call of each deferred tool costs one load step. Nothing to set and no message.

- Tool Search off: no change; every tool stays loaded.
- Tools named one by one (`@server/tool`): they stay loaded.
- An `excludedTools` that removes the engine's loader: no change; every tool stays
  loaded.
- A server still starting: KAS reads the MCP view per request, so a server that
  connects later joins the catalogue (read, not run); `mcp_server_wait` stays loaded.

## 6. Who it does not help, and known limits

It does not help an agent whose `excludedTools` removes the loader, an operator with
Tool Search off or their own `ASBX_KIRO_MANDATORY_MCPS`, a spec that names every tool
one by one, a non-KAS harness, or an agent that already grants a loader. If a
reported agent already grants the loader, its context comes from elsewhere.

Known limits:
- A Connection server whose tool names Crew does not hold yet (no cached
  `tools/list`, `_known_server_tool_names` returns `None`) cannot be listed on
  `neverDefer`; it is deferred and refused until #40609 merges.
- Items 1 and 3 of section 2 apply to specs that grant no loader themselves. A spec
  that writes `tool_search` keeps today's `neverDefer` (its job tools), so its
  one-by-one picks defer and its Connection tools already meet #40609. That is
  today's behaviour and this change does not alter it.
- How much context the reporter saves depends on how many of the servers are
  Connection servers or named one by one; that was not measured.

## 7. Rejected alternatives

- Add `tool_search` to the projected spec (the first version). It grants nothing
  on KAS (correction above) and only changes Crew's own readers.
- Defer only once the granted tools cross `tool_search_min_pct` /
  `tool_search_min_tokens`. KAS reads neither threshold, so Crew would have to
  estimate tool sizes itself; Crew holds tool names, not schemas
  (`cached_mcp_tool_names` in `acp/kas_hook_mcp.py`).

## 8. Answered questions

Answered by maintainer buluoray (owner decision 2026-12-09), recorded in
[this comment on #49321](https://github.com/kirodotdev/KiroCrew/pull/49321#issuecomment-7742725858).

1. #40609 (Connection tools refused through the loader): the build does not wait
   for it. Until it merges, Connection servers stay on `neverDefer` (section 2,
   item 3).
2. Tools the spec names one by one (`@server/tool`) stay loaded (section 2, item 1).
3. Section 3.A and the sub-agent question are proved by an engine test before
   acceptance. It ran; section 4 shows the command and its output.

## 9. Build

One PR against main: the predicate, the handshake branches (default and custom
agent) with `enabled`, the refusal and sharing call sites, the sub-agent rule, the
version gate, the capability-deny check of 3.B, unit tests for each, and the engine
test of section 4. A `git revert` undoes it; nothing persisted changes.

## 10. What the build changed in this design

Found while building the implementation PR (#51114), on `origin/main` `ec7179bc7383`:

- **Version gate.** The gate reads the engine's own version, the one the harness
  places before the spawn (`bundle_engine_version` on the bundle route, the relay
  extract's `relay_engine_version`), not the kiro-cli version. The floor is 0.66.104:
  the oldest engine whose filter was run. Unknown or older keeps today's pinning.
- **Engine test.** Minified names differ between engine builds, so the test now finds
  each function by the bundle's own label and copies what it reads on demand. It
  ran on 0.66.104 and 0.66.157 (the pin). The first run's spec listed `read`, which
  grants the loader by its tag alone and hid the `@mcp-disclosure` union; a case
  with no `read` and no `@builtin` was added, and passes on both. A 35-case table of
  `excludedTools` entries, run through each engine's own filter, matches Crew's
  predicate on every case (`[` is a literal to the engine).
- **Process sharing** stays on the authored grant: `agent_pins_tool_surface` cannot
  know which engine a founder process runs. A process that defers is published
  closed to other chats instead (`chat_joinable`), and its sub-agents and run steps
  take a process of their own.
- **No session refusal.** Four review rounds found inputs that made the spawn and a
  session-time check disagree (an engine-registered sub-agent, a target's capability
  deny, another session's Connection bridge, a projection-only transform), and each
  refused the agent's own session. The build removes the check. A deferring spawn
  sends `enabled: false` with the short `neverDefer`: KAS ignores `enabled` and
  defers by `neverDefer` alone, and the one reader of the sent value lets every
  session start.
- **The spawn defers only when a closed list is sure** (`GATE_ROWS`): a dashboard
  chat's own process, no operator `ASBX_KIRO_MANDATORY_MCPS`, an engine at or above
  0.66.104, an `excludedTools` that leaves the loader and no `mcp`/`all` deny, no
  sub-agent tool, `availableAgents` or `kas_subagents` preview, no Crew-owned
  Connection server, no app. Anything else, or a check that raises, keeps every tool
  loaded as before. This replaces the sub-agent rule of section 2.
- **Stated limits.** Each lasts until the chat's process next starts (a new chat, a
  gateway restart, or the idle reset after `session.timeout_secs`, one hour by
  default): an edit mid-chat that drops the loader in `excludedTools`, adds a
  sub-agent, or turns a server into a Connection leaves the deferred tools behind a
  loader that session may not reach. A server that a sign-in through Crew could
  bridge (the sign-in preview on, a bridged backend, the entry passing the bridge's
  own checks) pins at spawn, so signing in mid-chat is not one of these.
  With the `chat_runtime_sharing` preview on, each chat of a deferring agent runs its
  own process.
- **Ask to the engine owners.** The engine reads `toolSearch` once, at `initialize`,
  and applies it to every session on the process. A per-session `toolSearch` (sent
  with `session/new` or `session/load`) would let Crew defer for each session's own
  spec, lift every limit above, and let a deferring process be shared again.
- **3.B, capability denies.** Not run against the engine. The build takes the RFC's
  fallback: a spec whose `permissions` deny `mcp` or `all` keeps today's pinning.

## 11. Measurements

From the implementation PR (#51114). The spec in every run: `tools: ["read", "shell",
"@server-01" … "@server-44", "@server-03/tool_01", "@server-11/tool_02"]`, 44 stdio
stub servers with 476 tools and 474,350 bytes of tool definitions (4 to 20 tools per
server, 300 to 2,000 bytes per definition), no `tool_search`, Tool Search on.

In-process, each commit's own `_handshake_client_capabilities` (engine version
0.66.157, a dashboard chat's key; catalogue entries at an estimated 160 bytes):

| | main | the build, no Connection server | the build, one Connection server |
|---|---:|---:|---:|
| spawn defers | no | yes | no (the Connection row pins) |
| MCP tools on `neverDefer` | 476 | 2 | 476 |
| MCP bytes in the first request | 474,350 | about 76,940 | 474,350 |
| MCP tools the agent can call | 476 | 476 | 476 |

The engine's own filter (the test of section 4) on 0.66.117 for the same spec: main
loads 476 and lists 0 in the catalogue; a short `neverDefer` loads 18 and lists 458;
476 of 476 are callable either way.

Live, on an isolated signed-in test gateway (KAS bundle route, engine 0.66.127), the
servers in the user `mcp.json` and the agent with `includeMcpJson: true`, one new
dashboard chat per column, Before and After on the same tree:

| | Before (main's code) | After (the build) | After, a row that pins |
|---|---:|---:|---:|
| handshake | `never-defer ids=480` | `engine loader=True, never-defer ids=6` | `row no_sub_agents pins`, `never-defer ids=480` |
| context meter after "hello" | 44.8% | 3.0% | 24.6% |
| context meter after a second message | 45.1% | 3.2% | 45.2% |
| server tools callable directly (the model's count) | about 477 | 2 | 476 |
| loader catalogue entries (the model's count) | 95 | 569 | 95 |

In the After setup the agent loaded `tool::server-20::tool_04` through the loader and
called it. The meter after "hello" varies between chats of one setup; the
second-message figure is steady.

Not measured: the reporter's own agent and servers, macOS, Windows, and the relay
route (kiro-cli's own engine).

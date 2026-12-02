# Agent Configuration Reference

Source: https://kiro.dev/docs/custom-agents/configuration-reference/ (fetched
2026-11-30; upstream retired `/docs/cli/custom-agents/configuration-reference/`)

The schema below is the IDE 1.0 / CLI 3.0 one. A CLI 2.x JSON profile that
uses `allowedTools` or `toolsSettings` without a `permissions` block is skipped
by V3 until `/upgrade-agent` converts it. `/upgrade-agent` scans
`.kiro/agents/` and `~/.kiro/agents/`, lists only the configs that need
migration, backs each original up to `<filename>.json.bak` and converts the
supported fields in place, including object-form hooks to the array form.
`/upgrade-agent diagnostics` reviews earlier upgrades and their conversion
warnings.

## File locations

- Local (project): `.kiro/agents/` — local takes precedence
- Global (user): `~/.kiro/agents/`

Filename (without `.json` or `.md`) becomes the agent name.

## All fields

| Field | Description |
|-------|-------------|
| `name` | Agent identifier; optional, derived from the filename |
| `description` | Human-readable purpose |
| `prompt` | System prompt (inline string or `file://` URI) |
| `mcpServers` | MCP servers the agent can access |
| `tools` | Available tools list |
| `excludedTools` | Tools excluded even when `tools` allows them |
| `toolAliases` | CLI 2.x legacy tool name remapping; not applied by CLI V3 |
| `allowedTools` | CLI 2.x legacy pre-approval list; migrate to `permissions` |
| `permissions` | Inline capability-based rules; replaces `toolsSettings` |
| `toolsSettings` | CLI 2.x legacy per-tool configuration; ignored by CLI V3 |
| `resources` | Files, skills, knowledge bases |
| `hooks` | Lifecycle commands (CLI field; the IDE also accepts this format) |
| `includeMcpJson` | Include MCP servers from mcp.json files |
| `includePowers` | Include IDE-installed powers |
| `model` | Model ID (e.g. `claude-sonnet-4.6`) |
| `keyboardShortcut` | CLI 2.x legacy quick-switch shortcut (e.g. `ctrl+a`); not in the V3 schema |
| `welcomeMessage` | Message shown on agent switch |

## prompt

Inline or file URI. Relative paths resolve from agent config file directory.

```json
{ "prompt": "You are an expert" }
{ "prompt": "file://./prompts/expert.md" }
```

## mcpServers

```json
{
  "mcpServers": {
    "git": {
      "command": "git-mcp",
      "args": [],
      "env": { "GIT_CONFIG_GLOBAL": "/dev/null" },
      "timeout": 120000
    }
  }
}
```

Each server takes `command` (local) or `url` (remote, with optional `headers`),
plus optional `args`, `env` (`$` values expand at runtime), `timeout` (handshake,
default 60000 ms), `requestTimeout` (per call, default 120000 ms), `oauth`
(`clientId` as a fallback when Dynamic Client Registration fails, `redirectUri`)
and `oauthScopes`, a sibling of `oauth` rather than a key inside it.

## tools

```json
{ "tools": ["read", "write", "shell", "@git", "@fetch/fetch_url"] }
{ "tools": ["*"] }        // all tools
{ "tools": ["@builtin"] } // all built-in only
```

- Built-in: `"read"`, `"shell"`, etc.
- All MCP server tools: `"@server_name"`
- Specific MCP tool: `"@server_name/tool_name"`
- Category tags: `read`, `write`, `shell`, `web`, `subagent`; `@mcp` selects
  every MCP tool. Other built-ins, such as `knowledge`, are named by tool ID.

`tools` decides which tools the agent sees; `permissions` decides what they may
do, and uses capability names (`fs_read`, `fs_write`, `shell`) instead.

## toolAliases

CLI 2.x legacy; CLI V3 does not apply it and expects full tool selectors. In an
older profile it resolves naming collisions or creates shorter names:

```json
{
  "toolAliases": {
    "@github-mcp/get_issues": "github_issues",
    "@gitlab-mcp/get_issues": "gitlab_issues"
  }
}
```

## allowedTools

CLI 2.x legacy; new V3 profiles use `permissions.rules`, and `/upgrade-agent`
converts the entries to capability-level allow rules. In an older profile it
lists tools that run without permission prompts, by exact match or glob:

```json
{
  "allowedTools": [
    "read",                    // exact built-in
    "@git/git_status",         // exact MCP tool
    "@server/read_*",          // wildcard prefix
    "@fetch",                  // all tools from server
    "@git-*/*"                 // pattern server + all tools
  ]
}
```

Pattern rules: `*` matches any chars, `?` matches one char, case-sensitive.

## excludedTools

Removes a tool even when `tools` would allow it, so a broad `tools` entry does
not have to be enumerated to drop one member:

```json
{ "tools": ["@builtin"], "excludedTools": ["knowledge"] }
```

## permissions

Inline capability-based rules, in the same syntax as a `permissions.yaml` file
but scoped to this agent. This is what replaces `toolsSettings` for shell and
filesystem rules.

```json
{
  "permissions": {
    "rules": [
      { "capability": "shell", "match": ["npm *", "git *"], "effect": "allow" },
      { "capability": "fs_write", "match": ["src/**", "tests/**"], "effect": "allow" },
      { "capability": "shell", "match": ["rm -rf *", "sudo *"], "effect": "deny" }
    ]
  }
}
```

| Field | Description |
|---|---|
| `capability` | `fs_read`, `fs_write`, `shell`, `web_fetch`, `web_search`, `mcp`, `subagent`, `skill`, `power`, `context`, `diagnostics`, `sandbox_network`, or the meta-capabilities `all`, `builtin`, `filesystem` |
| `match` | Glob patterns scoping the rule: file paths for fs, command prefixes for shell, server or tool names for MCP |
| `effect` | `allow` proceeds silently, `ask` prompts, `deny` always blocks |
| `exclude` | Optional glob patterns that must NOT match |

Deny overrides: a `deny` in any scope wins over an `allow` anywhere else.

When the agent runs as a sub-agent, each tool call is also checked against the
parent session's policy and the stricter result wins, so the agent's `allow`
rules grant nothing the parent does not allow.

## toolsSettings

CLI 2.x per-tool configuration. CLI V3 and IDE 1.0 do not read it; express
shell, file and sub-agent rules with `permissions.rules` and `tools` (for
example `subagent/reviewer` in `tools` plus a `subagent` allow rule). The legacy
shape:

```json
{
  "toolsSettings": {
    "write": { "allowedPaths": ["src/**", "tests/**"] },
    "shell": {
      "allowedCommands": ["git status"],
      "deniedCommands": ["git push .*"],
      "autoAllowReadonly": true
    },
    "subagent": {
      "availableAgents": ["reviewer", "tester"],
      "trustedAgents": ["reviewer"]
    }
  }
}
```

## resources

```json
{
  "resources": [
    "file://README.md",                      // loaded at startup
    "file://.kiro/steering/**/*.md",         // glob patterns
    "skill://.kiro/skills/**/SKILL.md",      // on-demand loading
    {
      "type": "knowledgeBase",               // indexed search
      "source": "file://./docs",
      "name": "ProjectDocs",
      "description": "Project documentation",
      "indexType": "best",
      "autoUpdate": true
    }
  ]
}
```

- `file://` — loaded into context at startup
- `skill://` — metadata at startup, full content on demand
- `knowledgeBase` — indexed for search (millions of tokens); `indexType` is
  `best` (default) or `fast`, and `autoUpdate` (default `false`) re-indexes on
  agent spawn

From CLI 3.1.0 an agent loads at most 32 `file://` files and 100,000 characters
in total. One file is cut at 50,000 characters, a file over 1 MiB is skipped,
and loading stops at the first file that does not fit. A sub-agent that declares
its own `file://` resources loads them in place of the parent's; one that
declares none inherits the parent's.

Custom agents also inherit the default resources (steering, skills,
`AGENTS.md`) unless the `chat.disableInheritingDefaultResources` setting
(default `false`, workspace-overridable) is `true`; built-in agents always
inherit them.

## hooks

CLI V3 uses an array of hook documents with PascalCase triggers, the same
fields as a standalone `.kiro/hooks/*.json` hook: `name`, `trigger`, optional
`matcher` (tool selector or regex on the tool ID) and `action`.

```json
{
  "hooks": [
    {
      "name": "git-status",
      "trigger": "SessionStart",
      "action": { "type": "command", "command": "git status" }
    },
    {
      "name": "format-writes",
      "trigger": "PostToolUse",
      "matcher": "^(fs_write|fs_append|str_replace|delete_file)$",
      "action": { "type": "command", "command": "cargo fmt --all" }
    }
  ]
}
```

The CLI 2.x object form keyed by camelCase events (`agentSpawn`,
`preToolUse`, `postToolUse`) is still accepted as compatibility input, and
`/upgrade-agent` flattens it into the array form, keeping the camelCase trigger
as an alias.

## model

If the named model is unavailable, the first prompt can fail instead of falling
back; Kiro restores the model active before the agent pin, so a retry uses it.

## keyboardShortcut

CLI 2.x legacy, not in the V3 schema. Format: `[modifier+]key`. Modifiers: `ctrl`, `shift`. Keys: `a-z`, `0-9`. Toggle behavior (press again to switch back).

## Complete example

```json
{
  "name": "aws-rust-agent",
  "description": "Specialized agent for AWS and Rust development",
  "mcpServers": {
    "fetch": { "command": "fetch3.1", "args": [] },
    "git": { "command": "git-mcp", "args": [] }
  },
  "tools": ["read", "write", "shell", "@git", "@fetch/fetch_url"],
  "permissions": {
    "rules": [
      { "capability": "mcp", "match": ["git/git_status"], "effect": "allow" },
      { "capability": "shell", "match": ["cargo *", "git *"], "effect": "allow" },
      { "capability": "fs_write", "match": ["src/**", "tests/**", "Cargo.toml"], "effect": "allow" },
      { "capability": "shell", "match": ["rm -rf *"], "effect": "deny" }
    ]
  },
  "resources": ["file://README.md", "file://docs/**/*.md"],
  "hooks": [
    {
      "name": "git-status",
      "trigger": "SessionStart",
      "action": { "type": "command", "command": "git status" }
    },
    {
      "name": "format-writes",
      "trigger": "PostToolUse",
      "matcher": "^(fs_write|fs_append|str_replace|delete_file)$",
      "action": { "type": "command", "command": "cargo fmt --all" }
    }
  ],
  "includeMcpJson": true,
  "model": "claude-sonnet-4.6",
  "welcomeMessage": "Ready to help with AWS and Rust development!"
}
```

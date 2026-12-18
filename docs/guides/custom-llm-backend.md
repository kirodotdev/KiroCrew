# Running the agent on an Anthropic-compatible LLM endpoint

Kiro Crew's model requests normally go to your Kiro account (the default
harness is KAS; `kiro` selects kiro-cli). If you have
your own endpoint that speaks the Anthropic API — DeepSeek, a self-hosted
gateway, or another provider's Anthropic-compatible surface — you can point the
agent at it by selecting the `claude` harness. The harness is
`claude-agent-acp`, a public npm package that delegates the model turn to the
Claude Code agent SDK, which honors the standard `ANTHROPIC_*` environment
variables.

With this backend selected, your chat and worker model turns go to **your**
endpoint with **your** credentials. The dashboard keeps its own token
authentication, messaging channels keep their own bot or channel credentials,
and the kiro-cli sign-in remains for kiro-cli-specific features. Some
agent-internal and background paths still run on the Kiro account — Bot DM
threads follow a stored `agent.member_acp_backend` rather than `acp_backend`
(with the field unset or `""` they follow `acp_backend`, so `claude` carries
them too), and other internal pools may too; anything pinned to a Kiro harness
always does. If `agent.member_acp_backend` holds a value, set it to `"claude"`
as well if Bots should use your endpoint.

The contract this guide describes is
[claude-code-provider.md](../system-specs/modules/claude-code-provider.md);
the dashboard's backend probe reports which prerequisite is missing on a given
machine.

---

## 1. Select the harness

In `~/.kiro/crew/config.json`, under `agent`:

```json
{
  "agent": {
    "acp_backend": "claude"
  }
}
```

`acp_backend` selects the harness *inside* the ACP provider — `agent.provider`
stays `"acp"`. An unrecognized or unselectable value logs a warning at config
load and degrades to the build's floor backend (`"kiro"`, or `"kas"` in an LTS
build), so a typo cannot brick the gateway.

New chat sessions spawn `claude-agent-acp` as their subprocess. Background
workers (title generation, suggestions, memory consolidation) follow the same
selection automatically: they run on the provider-backed path for any non-kiro
harness, so no second setting is needed.

## 2. Install the harness prerequisites

Both are npm- or CLI-installable; the dashboard's backend status reports which
one is absent and, when the adapter is the missing half, the command that
installs it.

```bash
npm i -g @agentclientprotocol/claude-agent-acp@0.115.0
```

The harness also needs a `claude` CLI on `PATH` — `claude-agent-acp`'s SDK
delegates the turn to it and does not search `PATH` itself. If the binary
resolves for you in a terminal but not for a GUI-launched app (macOS apps get
a minimal `PATH`), pin it explicitly (see step 3).

## 3. Point the environment at your endpoint

The gateway forwards inherited `ANTHROPIC_*` and `CLAUDE_CODE_*` variables to
the harness child; see the contract in
[claude-code-provider.md](../system-specs/modules/claude-code-provider.md). Set
the non-secret routing variables before the gateway starts:

```bash
export ANTHROPIC_BASE_URL="https://api.deepseek.com/anthropic"   # your endpoint
export ANTHROPIC_MODEL="deepseek-v4-pro"                         # main model
export CLAUDE_CODE_SUBAGENT_MODEL="deepseek-v4-flash"            # subagent model
```

**Recommended — use Claude Code's `apiKeyHelper`.** In
`~/.claude/settings.json`, point Claude Code at a script that prints the
endpoint key after reading it from a real secret store such as the OS keychain,
`pass`, or a cloud secrets manager:

```json
{
  "apiKeyHelper": "/absolute/path/to/print-endpoint-key"
}
```

Claude Code sends the helper's stdout in the `X-Api-Key` and
`Authorization: Bearer` headers on model requests. It re-invokes the helper on
the interval set by `CLAUDE_CODE_API_KEY_HELPER_TTL_MS`, which defaults to five
minutes:

```bash
export CLAUDE_CODE_API_KEY_HELPER_TTL_MS="300000"
```

The helper does not run in your shell: Crew's subprocess sandbox wraps the
harness child and every descendant, the helper included (the `claude` harness
carries no internal sandbox of its own), and that sandbox hides the home
directories the common secret stores read from. In the default (`standard`)
sandbox a helper that shells out to `pass` or to a cloud-CLI secrets manager
(`gcloud secrets`, `az keyvault`) reads from a masked home and comes back
empty, so the model request fails auth and keeps failing every
`CLAUDE_CODE_API_KEY_HELPER_TTL_MS`. Pick a source that survives the sandbox:
the macOS keychain, or any store that keeps its material outside your home
directory (or that you hand the helper explicitly). The exact directories the
sandbox masks — and the stricter set under `strict`/`cc` mode — are listed
beside `_STANDARD_DIRS` in `sandbox_tiers.py`; see
[claude-code-provider.md](../system-specs/modules/claude-code-provider.md).

Do **not** export `ANTHROPIC_AUTH_TOKEN` alongside this setup; an environment
token takes precedence, so the helper is not consulted. The helper keeps the
raw token out of the ambient environment inherited by every agent-run child,
but it does not make the credential unreachable to code running as the same
user: user-level processes can read or execute the helper and may be able to
access the same secret store.

**Fallback — put the token in the gateway environment.** If a helper is not
available, export the key with the routing variables:

```bash
export ANTHROPIC_AUTH_TOKEN="sk-..."   # your endpoint's key
```

This works, but the harness child and every agent-run child process inherit the
raw token on every spawn path. A prompt-injected command can read it.

How the gateway is launched decides where the variables live:

- **macOS desktop app** — GUI launches do not read your shell profile. Use
  `launchctl setenv` so the app (and the gateway it spawns) inherits them,
  then relaunch the app. Pinning the binaries is needed only when they live
  somewhere unusual: the gateway resolves them through its own augmented
  search path, which already covers Homebrew, the npm global bin, and
  version-manager shims (mise, nvm, fnm, volta). Set `ANTHROPIC_AUTH_TOKEN` only for
  the fallback path; omit it when using `apiKeyHelper`:

  ```bash
  launchctl setenv ANTHROPIC_BASE_URL "https://api.deepseek.com/anthropic"
  launchctl setenv ANTHROPIC_MODEL "deepseek-v4-pro"
  launchctl setenv CLAUDE_CODE_SUBAGENT_MODEL "deepseek-v4-flash"
  launchctl setenv CLAUDE_CODE_API_KEY_HELPER_TTL_MS "300000"
  launchctl setenv ANTHROPIC_AUTH_TOKEN "sk-..." # fallback only
  launchctl setenv CLAUDE_CODE_EXECUTABLE "$(command -v claude)"
  launchctl setenv CLAUDE_AGENT_ACP_BIN "$(command -v claude-agent-acp)"
  ```

  Be aware that `launchctl setenv` makes the raw token readable via
  `launchctl getenv ANTHROPIC_AUTH_TOKEN` by every process in your login
  session; see [secrets-env.md](secrets-env.md) for less exposed ways to
  deliver secrets.

  The vault flow in that guide cannot supply this endpoint token: it injects a
  secret only into a bound MCP server's environment, not the agent or harness
  environment.

- **systemd service** — use an `EnvironmentFile=` unit as described in
  [secrets-env.md](secrets-env.md), or edit the service environment directly.
  Store `ANTHROPIC_AUTH_TOKEN` there only for the fallback path.

- **gateway started from a terminal** — the exported routing variables and
  helper TTL above are enough for the recommended path. Export
  `ANTHROPIC_AUTH_TOKEN` only for the fallback path.

The variables reach the harness child on every spawn path, so a gateway
restart is all that is needed after a change.

## 4. Models

The endpoint's own catalog decides what runs. A model advertised by the
endpoint runs even when it is absent from Kiro Crew's shipped model registry:
the harness keeps the verbatim id and resolves its capabilities from the SDK's
unfiltered list. `ANTHROPIC_MODEL` (and your `~/.claude/settings.json` model)
is what the SDK resolves when Kiro Crew does not pin a model.

- A chat slot on **auto** takes the model from your own settings
  (`ANTHROPIC_MODEL`, then the `model` in `~/.claude/settings.json`). Crew
  writes the endpoint's advertised models into the settings file's
  `availableModels` only when another settings source (your user, project or
  managed settings) already defines a list.
- Pin per-slot from the dashboard model chip; the pin rides on
  `session/set_config_option` and wins over the environment.
- `CLAUDE_CODE_SUBAGENT_MODEL` applies to subagents spawned by the harness
  itself.

## 5. What stays on the Kiro account

- The kiro-cli sign-in remains for kiro-cli-specific features; dashboard
  authentication uses its own tokens, and messaging channels (Slack, Discord,
  …) use their own bot or channel credentials.
- Anything explicitly pinned to the kiro harness (per-agent `acp_backend`, or
  a session that predates the switch and resumes on kiro-cli) still sends its
  model requests to the Kiro account.
- Kiro-side features the harness does not implement (kiro-cli's own tool
  search, kiro-specific MCP routing) are not available on `claude` sessions.
- A `claude` session **does receive Crew's MCP servers**: Crew fills the
  session's `mcpServers` array per spawn from the materialized agent spec, so
  Crew's control plane is mounted whenever Crew authors the session's
  `.claude/settings.local.json`; a governed registry-mode install may
  withhold spec-referenced servers. See "MCP tools on a Claude session" in
  [claude-code-provider.md](../system-specs/modules/claude-code-provider.md)
  for the exact rules. A project that already carries its own
  `.claude/settings.local.json` keeps that file untouched. With
  claude-agent-acp 0.84.0 or later Crew leaves it out of the session instead
  (`settingSources` `["user"]`, Crew's settings inline), and the session still
  gets Crew's `mcpServers` array; the cost is that the project's
  `settings.json` env and plugins and its `CLAUDE.md` do not load. The array
  is withheld only when the adapter is older or reports no version, a project
  settings file cannot be examined or sets `hooks` or `sandbox`, or the session
  asked for a permission mode other than `default` or `auto` (an `auto` session
  keeps Crew's tools but runs in `default` there). See "A project-owned settings file"
  in [claude-code-provider.md](../system-specs/modules/claude-code-provider.md).
  Tool calls pre-approved in your own `~/.claude`
  settings never reach Crew's approval path, so Crew's deny rules and audit log
  do not see them.
- A folder's own `.claude/settings.json` and `.claude/settings.local.json` wait
  for your yes when they set anything that runs something (`hooks`, `env`,
  `apiKeyHelper` and the like): until you turn them on for that folder, the
  session leaves that settings tier out and keeps only its deny and ask rules.
  A file with only inert keys (`model`, `$schema` and the like) loads as before.
  Turn a folder on from the chat's **Turn on** row or with
  `kirocrew project-settings allow <folder>`; `status` shows what waits and
  `hold` takes the yes back. A change to a held key asks again. See "A folder's
  own settings files wait for the owner's yes" in
  [claude-code-provider.md](../system-specs/modules/claude-code-provider.md).

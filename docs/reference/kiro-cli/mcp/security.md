# MCP Security

Source: https://kiro.dev/docs/mcp/security/ (fetched 2026-11-30; upstream retired
`/docs/cli/mcp/security/`, and titles the page "Best practices")

Security model principles: permission checks (the permissions system denies,
asks about or allows each MCP tool call, by workspace trust and active rules),
local execution (stdio servers locally, HTTP and SSE servers on the provider's
side), isolation (each stdio server is its own process), transparency.

## What an MCP server can reach

Upstream states plainly that a stdio MCP server runs code on your machine. The
`command` and `args` run as a process you own; by default it runs **outside**
the local command sandbox, so it can reach the files, environment variables,
credentials and network your user account can, and its own actions need no
per-call approval. A compromised server can therefore exfiltrate code and
credentials with no further confirmation, and upstream does not vet third-party
servers.

Setting `mcpSandboxing` to `true` in the sandbox configuration starts stdio
servers inside the same OS-level sandbox as the agent's shell commands, under
its network mode and `sandbox_network` host rules. Remote HTTP and SSE servers
are not affected. The sandbox limits what a server can reach; it does not make
an untrusted one safe. Workspace-level `mcp.json` separates server lists per
project but does not isolate their access.

Kiro Crew's own controls over this are separate and govern here; see
[security](../../../system-specs/modules/security.md).

## Best practices

- Only install MCP servers from trusted sources, and review the source first
- Review tool descriptions before installation
- Use least-privilege for server permissions
- Limit file system and network access
- Use `disabledTools` to keep dangerous operations out of reach
- Use environment variables for credentials (never hardcode)
- Restrict permissions on `mcp.json` itself, at both user and workspace level
- Rotate credentials regularly, and store them in a system keychain
- Use HTTPS for remote servers, verify SSL/TLS
- Review MCP server logs regularly
- Remove unused/untrusted servers promptly

```bash
# Use env vars for sensitive data
export MCP_API_KEY="your-secure-key"
kiro-cli mcp add --name my-server --command my-server-cmd --env "MCP_API_KEY=${MCP_API_KEY}"
```

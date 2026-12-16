# MCP Configuration

Source: https://kiro.dev/docs/mcp/configuration/ (fetched 2026-11-30; upstream
retired `/docs/cli/mcp/configuration/` and made the page surface-agnostic)

## Config structure

```json
{
  "mcpServers": {
    "local-server": {
      "command": "cmd",
      "args": ["arg1"],
      "env": { "KEY": "${EXPANDED_VAR}" },
      "disabled": false,
      "disabledTools": ["tool_name"],
      "autoApprove": ["tool_name"]
    },
    "remote-server": {
      "url": "https://endpoint.example.com",
      "headers": { "Authorization": "Bearer ${TOKEN}" },
      "disabled": false
    }
  }
}
```

## Local server properties

| Property | Type | Required | Description |
|----------|------|----------|-------------|
| `command` | String | Yes | Command to run the server |
| `args` | Array | No | Arguments |
| `env` | Object | No | Environment variables (`${VAR}` expansion) |
| `disabled` | Boolean | No | Default false |
| `autoApprove` | Array | No | Tools to auto-approve; `"*"` approves all |
| `disabledTools` | Array | No | Tools to omit |

## Remote server properties

| Property | Type | Required | Description |
|----------|------|----------|-------------|
| `url` | String | Yes | HTTPS endpoint (HTTP for localhost) |
| `headers` | Object | No | Connection headers |
| `env` | Object | No | Environment variables for the server process |
| `oauth` | Object | No | OAuth configuration for a server that needs authentication |
| `oauthScopes` | Array | No | Scopes to request; see [Scopes](#scopes) for which value wins over `oauth.oauthScopes` |
| `disabled` | Boolean | No | Default false |
| `autoApprove` | Array | No | Tools to auto-approve; `"*"` approves all |
| `disabledTools` | Array | No | Tools to omit |

On the CLI both server types also take `timeout`, the connection timeout in
milliseconds. `timeoutMs` is accepted as a spelling in V2 sessions and, from CLI
3.4.0, in V3 sessions; when both are set, `timeout` wins.

## Loading priority (highest → lowest)

1. Agent Config (`mcpServers` in agent JSON)
2. Workspace MCP JSON (`.kiro/settings/mcp.json`)
3. Global MCP JSON (`~/.kiro/settings/mcp.json`)

Same-name servers: higher priority wins, so an agent-config entry replaces the
lower ones outright and `disabled: true` there launches nothing. Different names:
additive.

`kiro-cli mcp add --name <server> --agent <agent>` grants a server to one agent,
including one whose `tools` list does not yet name it; `--scope global` or
`--scope workspace` writes the `mcp.json` files instead.

## Environment variables

`${VAR}` in `env` expands from the shell, so export the value before starting the
CLI; project `.env` files are not loaded. Variable expansion needs no approval
step on the CLI; the approval list is an IDE control.

## OAuth authentication

A remote server behind OAuth is handled with a browser flow on connect. Servers
without Dynamic Client Registration take your own credentials in `oauth`; the CLI
supports a confidential client, so `clientSecret` works there where the IDE is
PKCE-only.

```json
{
  "mcpServers": {
    "remote-server-with-oauth": {
      "url": "https://endpoint.example.com/mcp",
      "oauth": {
        "clientId": "...",
        "clientSecret": "...",
        "redirectUri": "http://localhost:7778/oauth/callback",
        "oauthScopes": ["files:read"]
      }
    }
  }
}
```

| Property | Description |
|---|---|
| `oauth.clientId` | Pre-registered client ID; setting it skips DCR entirely |
| `oauth.clientSecret` | For a server that requires one, meaningful only with `clientId` |
| `oauth.redirectUri` | Custom loopback callback; pin the port and path when the app pre-registered one |
| `oauth.clientMetadataUrl` | HTTPS URL of a hosted Client ID Metadata Document, used as the client identity instead of registering; falls back to DCR when the authorization server does not advertise support |
| `oauth.oauthScopes` | Scopes to request; see [Scopes](#scopes) |
| `oauth.mode` | From CLI 3.5.0 in V3 sessions: `browser` (default), `enterprise` (organization sign-in only) or `auto` (organization sign-in when the server supports it, else browser). V2 sessions ignore it |

With none of `clientId`, `clientMetadataUrl` or `redirectUri` set, Kiro uses
DCR, or (from CLI 3.2.0) its own hosted metadata document
`https://kiro.dev/oauth/client-metadata.json` when the authorization server
supports CIMD and offers no registration endpoint; the callback path is
`/oauth/callback`. A `clientId` wins over `clientMetadataUrl`. A `redirectUri`
host must be `127.0.0.1` or `localhost` over `http`, with a port from 1 to 65535
and no query or fragment; anything else is a configuration error. The issuer the
server advertises must match the authorization-server metadata `issuer` exactly,
trailing slash included.

### Scopes

When both `oauthScopes` and `oauth.oauthScopes` are set, V2 sessions use
`oauth.oauthScopes`; V3 sessions from CLI 3.4.0 use the top-level `oauthScopes`
and read the nested value only when the top-level one is unset. Set only one to
get the same result everywhere. With neither, Kiro requests `openid`, `email`,
`profile` and `offline_access`.

A scope error is often fixed with an empty `"oauthScopes": []`. Pair
`clientMetadataUrl` with a pinned `redirectUri`: the default loopback port is
random, and under CIMD the authorization server validates the callback against
the document's `redirect_uris`, so an unpinned callback is rejected every connect.

### Tokens and credentials

An expired token with no refresh token starts a new browser flow mid-session
without a restart. In a V3 session a server can ask for one more valid scope and
Kiro reauthorizes and retries. `/mcp auth` forces re-authentication,
`/mcp cancel-auth` aborts a stuck flow, and `/mcp logout` removes a server's
stored credentials.

### Organization sign-in

From CLI 3.5.0, HTTP servers in `enterprise` or `auto` mode share one sign-in
through a top-level `identityProvider` block (`issuer`, `clientId`, optional
`name`, `authorizationEndpoint`, `tokenEndpoint`; `https` only, or `http` on
loopback). Kiro reads it only from the user-level `~/.kiro/settings/mcp.json`.
`kiro-cli mcp idp setup --issuer <url> --client-id <id>` writes it,
`kiro-cli mcp idp show` prints it and `kiro-cli mcp idp remove` deletes it; sign
in from the `org sign-in` row of `/mcp`. A registry-managed server takes its
OAuth from the registry and refuses `--oauth-mode` and `--oauth-client-id`.

## Hot-reload

Saving an agent file or `mcp.json` reloads it at the next idle boundary between
turns, without a restart. Only added, removed or edited servers restart;
reordered keys do not count as a change, and servers added with `/mcp add` are
kept.

## Disabling

```json
{ "disabled": true }                                // disable server
{ "disabledTools": ["delete_file", "execute_cmd"] } // disable specific tools
```

## View loaded servers

```bash
/mcp
```

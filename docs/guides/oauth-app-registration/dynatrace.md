# Register a Dynatrace OAuth client for Kiro Crew Connections

*Who this is for: the person who operates a Kiro Crew install and wants agents to query a Dynatrace environment through the Dynatrace MCP server. Expected time: 10 minutes.*

Every Dynatrace environment serves its own MCP server at `https://<environment>.apps.dynatrace.com/platform-reserved/mcp-gateway/v0.1/servers/dynatrace-mcp/mcp`. The Dynatrace card asks for that address (paste your environment URL, for example `https://abc12345.apps.dynatrace.com`, or type just `abc12345`) and builds the MCP address from it. The sign-in always runs on `sso.dynatrace.com`, whatever the environment.

Dynatrace states that the MCP server "doesn't support CIMD, public OAuth clients, or dynamic client registration yet" and that "you must use a confidential OAuth client and provide both its client ID and client secret to your MCP client" ([Dynatrace MCP server](https://docs.dynatrace.com/latest/intelligence/dynatrace-mcp)). So an operator creates one confidential OAuth client and pastes it into Kiro Crew.

## Before you start

- A Dynatrace account that can create OAuth clients in Account Management, and that holds the permissions the agents will use: a token is "the intersection of the permissions configured on the OAuth client and the permissions of the user who created the client".
- A running Kiro Crew gateway with the dashboard open.
- The exact redirect URI you will register: `http://127.0.0.1:48112/callback` (plain HTTP on loopback; the card shows it with a copy button).

## 1. Create the OAuth client

1. Open [Account Management](https://myaccount.dynatrace.com/), pick your account, then **Identity & access management → OAuth clients → Create client**.
2. Set **Subject user email** to the user whose permissions the agents should get.
3. Choose the **Authorization Code** grant type (the confidential, user-consent flow).
4. Add the redirect URI `http://127.0.0.1:48112/callback` exactly: host, port and path are part of the match.
5. Select the scopes in section 2, then **Create client**. Copy the **Client ID** and **Client secret**; the secret is shown once.

## 2. Scopes

Kiro Crew requests these scopes, which cover the server's query, problem, entity, analysis and security tools:

`mcp-gateway:servers:invoke`, `mcp-gateway:servers:read`, `davis-copilot:nl2dql:execute`, `davis-copilot:dql2nl:execute`, `davis-copilot:conversations:execute`, `davis-copilot:document-search:execute`, `davis:analyzers:read`, `davis:analyzers:execute`, `storage:buckets:read`, `storage:logs:read`, `storage:metrics:read`, `storage:spans:read`, `storage:events:read`, `storage:bizevents:read`, `storage:entities:read`, `storage:smartscape:read`, `storage:security.events:read`, `storage:system:read`.

Give the client at least these. A scope the client lacks makes the sign-in fail. Kiro Crew leaves out `ai:operator:execute` (the agentic Operator tool), the `storage:user.*` scopes (real-user session data) and `storage:files:read`. `document:documents:read` (Search documents) is listed by Dynatrace's docs but not offered by `sso.dynatrace.com`, so that one tool answers with a permission error.

## 3. Save it in Kiro Crew

1. Open **Settings → Connections**, find the **Dynatrace** card and open its OAuth app part.
2. Paste the **Client ID** and **Client secret** and save.
3. On the card, enter your Dynatrace address and click **Connect**. Approve the consent on `sso.dynatrace.com`.

Access tokens last 10 minutes; Kiro Crew refreshes them with the client secret. Tool calls consume Dynatrace AppEngine capabilities (AI Units, function calls and query consumption).

## Revoke

Delete or disable the client under **Account Management → Identity & access management → OAuth clients**. That ends every grant made with it.

## Sources

Checked 2026-12-19: [Dynatrace MCP server](https://docs.dynatrace.com/latest/intelligence/dynatrace-mcp), [OAuth clients](https://docs.dynatrace.com/latest/administer/tokens-and-oauth-clients/oauth-clients), `https://sso.dynatrace.com/.well-known/openid-configuration` (`authorization_endpoint` `https://sso.dynatrace.com:443/oauth2/authorize`, S256 PKCE, no `registration_endpoint`), and a tenant's protected-resource metadata at `https://<environment>.apps.dynatrace.com/oauth-protected-resource/mcp-gateway/v0.1/servers/dynatrace-mcp/mcp` (named by the 401's `WWW-Authenticate`).

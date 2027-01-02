---
title: Connections cards for vendors with a per-tenant MCP address
summary: "Nothing on main: every Connections registry entry has one fixed `mcp_url` and `connections/registry.py` has no `{tenant}` template (verified at `f9ad8f5342`). Proposes Connections cards for vendors with a per-tenant MCP address, for [#55916](https://github.com/kirodotdev/KiroCrew/issues/55916); the implementation is proposed in [#55933](https://github.com/kirodotdev/KiroCrew/pull/55933)."
status: draft
author: SimonePomata, with kirocrew agent session
created: 2026-12-22
last-audited: 2026-12-22
audited-at: f9ad8f5342
doc-pr: 56795
implementation-prs: [55933]
tracking-issues: [55916]
supersedes: []
superseded-by: []
---

# RFC: Connections cards for vendors with a per-tenant MCP address

- Status: draft. Nothing is on main. The implementation is proposed in
  [#55933](https://github.com/kirodotdev/KiroCrew/pull/55933), which waits on
  this document.
- Tracking issue: [#55916](https://github.com/kirodotdev/KiroCrew/issues/55916)
  (`tier:T3`). A maintainer asked there for a design sign-off before a pull
  request can merge, and pointed at this process.
- Builds on [rfc-mcp-connections-center.md](rfc-mcp-connections-center.md)
  (the Connections page and its registry) and
  [rfc-crew-owned-oauth.md](rfc-crew-owned-oauth.md) (the gateway runs OAuth
  and holds the tokens).
- Measured at `origin/main` `f9ad8f5342`. Paths are under `src/kiro_crew/`
  unless they start with `docs/`, `test/` or `website/`.

## Summary

Every Connections registry entry has one fixed `mcp_url`. Some vendors give
each customer their own host. Dynatrace serves every environment at
`https://<environment>.apps.dynatrace.com/platform-reserved/mcp-gateway/v0.1/servers/dynatrace-mcp/mcp`,
so no single URL fits the registry, and today a Dynatrace user has to hand-add
the server on MCP Servers, with no card, no guided OAuth app setup and no
revoke link.

This RFC proposes the smallest addition that gives such a vendor a normal card:

1. A registry entry may write `{tenant}` in `mcp_url`, and only as the whole
   first host label of an HTTPS URL on a fixed vendor domain.
2. The card gains one field, "Your <vendor> address". The install stores one
   DNS label per provider, under `connections.tenants.<slug>` in `config.json`.
3. Every registry accessor hands out the resolved `mcp_url`, so sign-in, grant
   lookup, entry matching and tool calls keep reading `provider["mcp_url"]` and
   get the real address.
4. Dynatrace is the first entry: a pre-registered confidential client, a fixed
   consent host (`sso.dynatrace.com`) and launch-gated until a real
   walk-through.

## Motivation

### Current state

- `connections/registry.json` entries carry one literal `mcp_url`, and
  `connections/registry.py` validates it as a fixed HTTPS URL.
- The card, the premint, the grant lookup (`connections/status.py`) and the
  entry matcher all compare against that literal.
- A vendor whose MCP server lives on each customer's own host cannot be
  described, so its users fall back to a hand-added MCP server row.

### Problems

- Users of such vendors lose the guided path: OAuth app setup, the Connect
  button, the status line and the revoke link.
- Each new per-customer-host vendor would need its own special case unless the
  registry can express the shape once.
- A free-form URL field would solve it, but would let a card point a token at
  any host, which moves the trust boundary the registry exists to hold.

## Goals

- One registry line describes a vendor whose MCP host differs per customer.
- The user supplies a label, never a URL. Every place that can widen where a
  token goes is checked in code, on the server, on every read.
- Fixed-URL entries and every existing reader stay unchanged.
- The OAuth consent host stays a fixed, exact `(host, path)` pair in the
  banner allowlist (`security/exfil_oauth.py`, `_OAUTH_AUTHORIZATION_ENDPOINTS`).

## Non-goals

- Free-form custom URLs on cards.
- Per-tenant authorization servers. The issuer stays fixed in the registry.
- More than one tenant per provider on one install.
- Marking Dynatrace `launch_gate_passed` before a real sign-in, tool call and
  revoke check.

## Design

### 1. Registry template

- `TENANT_PLACEHOLDER = "{tenant}"` in `connections/registry.py`.
- `_tenant_template_error` accepts the placeholder only as the whole first host
  label of an HTTPS `mcp_url`, followed by a public vendor domain of at least
  two labels. It refuses the placeholder in the path, query, a partial label, a
  later label, the scheme, a port or userinfo.
- `revoke_page_url` and `docs_url` may not carry a placeholder.
- `is_tenant_templated` and `tenant_host_suffix` describe the entry, so callers
  never parse the template themselves.

### 2. Tenant label

- `normalize_tenant(provider, value)` turns what the user typed or pasted into
  one DNS label, or refuses it. It trims and lowercases, accepts a bare label
  or a URL whose host is exactly `<label>.<vendor suffix>`, and refuses
  look-alike hosts (`abc.apps.dynatrace.com.evil.com`), another host with the
  vendor name in its path, userinfo, ports, non-HTTPS schemes, `%`, brackets,
  backslashes, non-ASCII and `xn--` labels, and empty input.
- `resolve_mcp_url(provider, tenant)` fills the template, re-checking the label.

### 3. Storage

- `connections/tenants.py` reads `connections.tenants.<slug>` from
  `config.json` (inside the gateway, from the config watcher snapshot) and
  re-checks each label on every read through `tenants_from_config`, so a hand
  edit cannot point a card at another host.
- This is a new config key. It is additive: an install without it behaves as
  today, and removing it returns the card to "no address".

### 4. Accessors

- The registry accessors return the entry with `mcp_url` resolved for this
  install's saved label. With no saved label the placeholder stays in place,
  matches no real server, and the mint answers 409 `tenant_not_configured`.
- The OAuth client binds only at the resolved URL.
- The L0 probe checks only the fixed authorization server for a templated
  entry, and falls back to OpenID discovery when the issuer publishes no
  RFC 8414 document (as `sso.dynatrace.com` does). The warm plan
  (`connections/warm_runtime/spec_plan.py`) skips a card with no address.

### 5. Route

- `PUT /api/connections/tenants/{slug}` in
  `dashboard/handlers/connections_tenant.py`:
  owner-only (`require_owner_dashboard_request`), slug checked by regex and
  length cap, body capped at 2048 characters, labelled
  `connections.tenant.write` in `dashboard/route_access.py`, with a
  `PANE_ALLOW_ROUTES` row matching the existing `oauth-clients/{slug}` PUT.
- It normalizes the input, saves the label, cancels a stale premint and answers
  the resolved address.
- It answers 409 `tenant_in_use` while the card's server points at another
  address, so a token cannot follow a tenant change to a new host. The user
  disconnects first.

### 6. Card

- "Your <vendor> address" field on the shared `Input`, with the final address
  preview or the validation error as its `aria-describedby` description.
- Connect is held until the address is valid. Every Connect and Reconnect
  saves the tenant first (`connectionsTenantPut`), from the typed address, else
  the row's URL, else the saved tenant.

### 7. First entry: Dynatrace

- `sso.dynatrace.com` offers no dynamic client registration and no public
  clients, so the entry uses a pre-registered confidential client on
  `127.0.0.1:48112`, configured under Settings > Connections. The client
  secret env name is added to the agent-denied keys in `sandbox_tiers.py`.
- 18 read, query and analysis scopes from the tenant's protected-resource
  metadata, leaving out `ai:operator:execute`, `storage:user.*` and
  `storage:files:read`.
- One exact consent pair `sso.dynatrace.com /oauth2/authorize` in
  `_OAUTH_AUTHORIZATION_ENDPOINTS`, with its line-budget row. No per-tenant
  host and no wildcard.
- Runbook `docs/guides/oauth-app-registration/dynatrace.md`.

## Migration plan

### Phase 1: template, storage, route, card and Dynatrace entry

The whole design above, in [#55933](https://github.com/kirodotdev/KiroCrew/pull/55933).
Exit criteria:

- Fixed-URL entries are byte-identical in every accessor's output
  (`test_a_saved_tenant_changes_no_fixed_url_entry`).
- The validator refuses every placement of `{tenant}` other than the whole
  first host label, and a placeholder in `revoke_page_url` or `docs_url`.
- `normalize_tenant` refuses each look-alike, userinfo, port, scheme, IDN and
  empty case listed in section 2, in the card and on the server.
- The PUT route answers 403 to a non-owner and 409 `tenant_in_use` while the
  server points at another address.
- A real environment completes Authorization Code + PKCE, `tools/list` and
  `tools/call` through the resolved URL.

### Phase 2: launch gate

A real walk-through of sign-in, a tool call and revoke on one environment sets
Dynatrace `launch_gate_passed`. Exit criterion: the launch-gate record names
the environment, the date and the revoke check.

### Phase 3 (optional): next vendor

A second per-customer-host vendor ships as a registry line plus its runbook,
with no code change. Exit criterion: its pull request touches no Python or
TypeScript outside the registry, logos and locales.

## Backward compatibility

- Fixed-URL entries are untouched, and no shipped entry carries braces, so the
  validator only adds refusals.
- The new config key is additive and optional. Reverting the change leaves an
  unused key in `config.json`, which nothing reads.
- The diff removes nothing.

## Security considerations

- The token can only reach `<label>.<fixed vendor suffix>`. The label is one
  DNS label, checked on input, on save and on every read.
- The consent host is fixed in the registry and allowed as one exact pair, so
  the banner allowlist gains no tenant host and no wildcard.
- Saving an address is owner-only and refused while a server already points at
  another address, so a stored grant cannot be redirected by changing the
  tenant.
- The client secret lives in the vault and its env name is denied to agents.
- `sandbox_tiers.py` and `security/exfil_oauth.py` change, so the
  implementation needs the Sensitive Change Review, which a maintainer runs from
  a branch of this repository.

## Alternatives considered

- **Free-form URL on the card.** Simplest for the user, but it lets any host
  receive a token. Rejected: it moves the registry's trust boundary.
- **Hand-added MCP server row (status quo).** Works today, with no card, no
  guided OAuth app setup and no revoke link.
- **One registry entry per customer.** Does not scale and leaks customer
  names into a shipped file.
- **Wildcard consent host.** Not needed: the vendor's issuer is fixed, and a
  wildcard would widen the banner allowlist for every install.

## Open questions

1. Should the saved label move to a per-person store once
   [rfc-crew-oauth-per-person-connections.md](rfc-crew-oauth-per-person-connections.md)
   lands, or stay per install?
2. Should a tenant change offer "disconnect and switch" in one step, instead of
   the 409 plus a manual disconnect?
3. Is `config.json` the right home for `connections.tenants`, or should it sit
   beside the OAuth client record?

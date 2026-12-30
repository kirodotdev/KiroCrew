/**
 * MCP servers under /api/mcp and /api/mcp-gateway: the probe cache, server
 * list and scopes, discovery and custom specs, probing and quarantine release,
 * sync/apply/toggle/remove, the OAuth callback relay, and the shared gateway
 * pool with its stub allowlist and shareability measurement.
 */

import type { McpApplyChange, McpServer } from '../../types'
import type { ClientTransport } from './transport'

/** GET /api/mcp/org-sign-in: the organization sign-in row (KAS Enterprise-Managed
 *  Authorization). `oauthUrl` is set while a sign-in waits for the person; `reason`
 *  after one that did not finish. */
export interface McpOrgSignIn {
  state: 'not_configured' | 'invalid_config' | 'needs_kas' | 'unavailable' | 'signed_out' | 'signing_in' | 'signed_in'
  issuer?: string
  host?: string
  name?: string
  clientId?: string
  oauthUrl?: string
  /** The running attempt, while signing in: Cancel names it, so it ends only that one. */
  attempt?: string
  reason?: string
}

/** GET/POST /api/security/tool-grants: the grants in force, and for the named
 *  server the code that refuses its grants ('' when they may be given), the tools a
 *  new chat runs without asking for another reason ('*' is every tool), the ones of
 *  them that cannot be set to Ask, the files or settings to change for that (none where
 *  Kiro Crew or an app decides), and a code when that is all of them. */
export interface McpToolGrants { grants: { ref: string }[]; server?: string; refusal?: string; agentAllows?: string[]; askLocked?: string[]; askLockedBy?: string[]; askRefusal?: string }

/** One machine-readable ground for a sharing verdict.
 *
 *  `code` is stable and is what the UI translates. `detail` is verbatim data
 *  from the server or the config (an env name, a capability path, a protocol
 *  version) and is deliberately NOT translated.
 */
export type McpShareReason = {
  code: string
  detail: string
}

/** The gateway's advisory reading of whether a server's backend can be shared.
 *
 *  `strength` is the evidence tier, weakest first: `unknown`, `no_objection`,
 *  `declared`, `disqualified`, `refuted`. Only `declared` sets `recommendShare`,
 *  because finding nothing disqualifying is an absence of evidence rather than
 *  evidence of absence.
 *
 *  The wire object also carries a separate stub recommendation, which is not
 *  declared here: a TS type is structural, so the field costs a reader something
 *  and buys nothing until a component actually renders it.
 */
export type McpShareRecommendation = {
  strength: string
  // Two axes, not one verdict. `recommendStub` is the safe half — Kiro Crew's
  // stub in the path, backend still 1:1 with the session — while
  // `recommendShare` is the one that introduces co-tenancy. A bulk action has to
  // consult whichever one the global sharing switch makes true of a click.
  recommendStub: boolean
  recommendShare: boolean
  reasons: McpShareReason[]
}

/**
 * Where an operator-requested measurement pass got to.
 *
 * ``running`` is the only field a caller may branch on to decide whether to keep
 * polling: ``done`` and ``total`` are a readout, and both are 0 both before a
 * pass starts and when a pass found nothing to measure. ``error`` names the
 * exception class of a pass that stopped early, because a pass that dies
 * silently is indistinguishable from one that finished with nothing to do.
 */
export type McpMeasureProgress = {
  running: boolean
  // Servers attempted, which is what the progress line advances on.
  done: number
  // How many of those produced a verdict. Lower than `done` whenever a pre-flight
  // could not run, so any claim about the outcome is built from this one.
  measured: number
  total: number
  error?: string
}

export type McpCwdUse = 'uses_cwd' | 'not_used'

export type McpManagedServer = {
  name: string
  stub: boolean            // effective: can_stub AND in_allowlist
  can_stub: boolean       // the gateway's effective stubbing eligibility (stdio, not denylisted, not asking roots, not session-labelled, not kept per chat by the edition); the reason fields below name which. A property of the server, not a choice
  in_allowlist: boolean    // present in config mcp_gateway.stub_servers
  entry_poolable: boolean  // some agent entry sets poolable:true — RETIRED, informational only
  agents: string[]         // agent configs that declare this server
  transport: string        // "stdio" (stubbable) or "http" (no stdio pipe to interpose on)
  denylisted: boolean      // in UNPOOLABLE_SERVERS — can never be pooled
  // A remote (url) server the gateway shares as one upstream session: the same
  // per-server opt-out as a stub applies (`mcp_gateway.stub_overrides`), though
  // `can_stub` stays false. `remote_share`: eligible; `remote_shared`: shared now
  // (false once the operator opted out or sharing is off). Optional: an older
  // gateway does not send them.
  remote_share?: boolean
  remote_shared?: boolean
  // The operator turned this server off by hand. Turning page-wide sharing on
  // enables only servers nobody chose for, so it never re-enables this one.
  // Optional: an older gateway does not send it.
  declined?: boolean
  // The operator's answer to "share this server across chats?" (null when
  // unanswered), and whether it is Kiro Crew's own server, shared without asking.
  // Optional: an older gateway does not send them.
  cwd_use?: McpCwdUse | null
  cwd_proven?: boolean
  // The gateway saw this server ask a chat for its roots (`roots/list`): it reads
  // the chat's project folder, so it cannot share and is never asked.
  cwd_roots?: boolean
  // The server opts into the chat's session label, which a shared backend cannot
  // carry, so it never shares. Optional: an older gateway does not send it.
  session_label?: boolean
  // The edition keeps this server in each chat (it signs in with something only a
  // chat's own copy can reach), so it never shares. Optional: an older gateway
  // does not send it.
  edition_per_chat?: boolean
  // True when stubbing this server cannot produce a SHARED backend anyway: the
  // rewriter leaves an env-declaring entry unwrapped rather than spawn a pooled
  // backend without a declared key. Optional for the same reason as
  // `recommendation` — an older gateway does not send it, and its absence must
  // read as "no obstacle known", not as an obstacle.
  pooling_blocked_by_env?: boolean
  // True when, with page-wide sharing on, the env would leave this server with
  // no shared declaration at all. Reported even while sharing is off, so the
  // confirm for turning sharing on can leave it out of what will share.
  // Optional: an older gateway does not send it.
  pooling_blocked_by_env_when_shared?: boolean
  // "Always trust changes to this server": a changed launch stays shared.
  // Optional: an older gateway does not send it.
  trust_changes?: boolean
  // Sharing is on and the server's env names a vault secret, so the gateway
  // starts it on a backend of its own instead of sharing one or leaving it to
  // the session.
  private_backend?: boolean
  // Optional because the field is only as old as the shareability detector: a
  // dashboard served from this build can be pointed at an older gateway (Make
  // Live to an earlier worktree), and a row with no verdict must read as "not
  // measured" rather than crash the table.
  recommendation?: McpShareRecommendation
  // Whether the Measure button counts this row, decided by the gateway. An older
  // gateway does not send it; the page then counts the rows that read unmeasured.
  measure_due?: boolean
}

export type McpGatewayFootprint = {
  using_now_bytes: number | null
  with_sharing_bytes: number | null
  open_chats: number
  /** Chat slot names whose agent still runs its own copy of a server shared now. */
  stale_chats: string[]
}

export function createMcpEndpoints({ get, post, put, patch, del, j, jfetch: fetch }: ClientTransport) {
  const probeCache = {
    mcpProbeCache: () => fetch('/api/mcp/probe').then(j),
  }

  const servers = {
    // MCP
    mcpServers: () => fetch('/api/mcp').then(j),
    mcpGlobalScopes: () => fetch('/api/mcp/scopes').then(j),
    /** The MCP config files the servers list skipped because they are saved as UTF-16 or UTF-32. */
    mcpUnreadableFiles: () => get('/api/mcp/unreadable').then(j) as Promise<import('../../types').McpUnreadableFiles>,
    /** Multi-provider MCP server discovery (official registry, plus the
     *  edition capability provider when one is installed). A query
     *  shorter than 2 chars returns {results: [], providers: [...]} without
     *  hitting any provider — a cheap availability probe. An empty query
     *  with `featured` returns the bundled featured servers instead. */
    mcpDiscover: (query: string, opts?: { provider?: string; limit?: number; featured?: boolean }) =>
      get(`/api/mcp/discover?q=${encodeURIComponent(query)}${opts?.provider ? `&provider=${opts.provider}` : ''}${opts?.limit ? `&limit=${opts.limit}` : ''}${opts?.featured ? '&featured=1' : ''}`).then(j) as Promise<import('../../types').McpDiscoverResponse>,
    /** Full description + install-plan preview for one discovered server. */
    mcpDiscoverDetail: (provider: string, id: string) =>
      get(`/api/mcp/discover/detail?provider=${encodeURIComponent(provider)}&id=${encodeURIComponent(id)}`).then(j) as Promise<import('../../types').McpDiscoverDetail>,
    /** Install a discovered MCP server. Throws ApiError(409) on name collision.
     *  `enable` turns it on, which needs `expected`: the launch the person was shown,
     *  so an entry that changed since is refused (409 `plan_changed`), not run. `env`
     *  carries values for the entry's own `required_env` names only. */
    mcpDiscoverInstall: (provider: string, id: string, opts?: { enable: boolean; expected?: import('../../types').McpInstallPlan['spec']; env?: Record<string, string> }) =>
      post('/api/mcp/discover/install', { provider, id, ...opts }).then(j) as Promise<import('../../types').McpDiscoverInstallResult>,

    /** The places Browse searches: built in, added by the edition, or by the user. */
    mcpSources: () => get('/api/mcp/sources').then(j) as Promise<{ sources: import('../../types').McpSource[] }>,
    /** Adds a registry after the gateway has read it. `key` is write-only. */
    mcpSourceAdd: (source: { name: string; url: string; key?: string }) =>
      post('/api/mcp/sources', source).then(j) as Promise<{ source: import('../../types').McpSource }>,
    mcpSourceUpdate: (id: string, patchBody: { name?: string; url?: string; key?: string; enabled?: boolean }) =>
      patch(`/api/mcp/sources/${encodeURIComponent(id)}`, patchBody).then(j) as Promise<{ source: import('../../types').McpSource }>,
    mcpSourceRemove: (id: string) => del(`/api/mcp/sources/${encodeURIComponent(id)}`).then(j) as Promise<{ ok: boolean }>,

    mcpCustomAdd: (servers: Record<string, import('../../types').McpCustomSpec>, enable: boolean) =>
      post('/api/mcp/custom', { servers, enable }).then(j) as Promise<{ ok: boolean; added: string[]; enabled: boolean; agent_spec_rewritten?: boolean }>,

    mcpCustomGet: (name: string) =>
      get(`/api/mcp/custom/${encodeURIComponent(name)}`).then(j) as Promise<import('../../types').McpCustomSpecResponse>,

    mcpCustomUpdate: (name: string, spec: import('../../types').McpCustomSpec) =>
      put(`/api/mcp/custom/${encodeURIComponent(name)}`, { spec }).then(j) as Promise<{ ok: boolean; name: string; agent_spec_rewritten?: boolean }>,
    /** `slot` names the chat whose live session's backend the server asks; the
     *  backend is never sent from here. */
    mcpActive: (agent?: string, slot?: string) => {
      const params = new URLSearchParams()
      if (agent) params.set('agent', agent)
      if (slot) params.set('slot', slot)
      const query = params.toString()
      return fetch('/api/mcp/active' + (query ? `?${query}` : '')).then(j)
    },
    mcpProbe: () => post('/api/mcp/probe').then(j),
    mcpProbeOne: (name: string) =>
      post(`/api/mcp/probe/${encodeURIComponent(name)}`).then(j) as Promise<McpServer>,
    mcpResetProbeFailures: (name: string) =>
      post('/api/mcp/quarantine/clear', { name }).then(j) as Promise<{ ok: boolean; name: string; released: boolean }>,
    mcpSync: () => post('/api/mcp/sync').then(j),
    mcpApply: (changes: McpApplyChange[]) =>
      post('/api/mcp/apply', { changes }).then(j),
    mcpToggle: (name: string, enabled: boolean) => post('/api/mcp/toggle', { name, enabled }).then(j),
    mcpToggleTool: (server: string, tool: string, enabled: boolean) => post('/api/mcp/toggle-tool', { server, tool, enabled }).then(j),
    /** The per-tool "Always allow" grants (`@server/tool`), and with `server`
     *  the refusal code that keeps that server's toggles off ('' when allowed). */
    mcpToolGrants: (server: string) =>
      get(`/api/security/tool-grants?server=${encodeURIComponent(server)}`).then(j) as Promise<McpToolGrants>,
    mcpToolGrantSet: (ref: string, on: boolean) =>
      post(on ? '/api/security/tool-grants' : '/api/security/tool-grants/remove', { ref }).then(j) as Promise<McpToolGrants>,
    mcpToggleAll: (enabled: boolean) => post('/api/mcp/toggle-all', { enabled }).then(j),
    mcpRemove: (name: string) => post('/api/mcp/remove', { name }).then(j),
    /** Stores an MCP server's OAuth client secret in Crew's MCP sign-in vault. The
     *  secret goes in the body only; the answer never carries it. */
    mcpClientSecretSet: (name: string, target: string, secret: string) => post('/api/mcp/client-secret', { name, target, secret }).then(j),
    mcpClientSecretClear: (name: string, target: string) => post('/api/mcp/client-secret/clear', { name, target }).then(j),
    mcpOrgSignInStatus: () => get('/api/mcp/org-sign-in').then(j) as Promise<McpOrgSignIn>,
    // The organization the row showed: the gateway refuses the action (409 org_changed) when another is set up since.
    mcpOrgSignInStart: (issuer: string, clientId: string) =>
      post('/api/mcp/org-sign-in/start', { issuer, clientId }).then(j) as Promise<McpOrgSignIn>,
    mcpOrgSignInSignOut: (issuer: string, clientId: string) =>
      post('/api/mcp/org-sign-in/sign-out', { issuer, clientId }).then(j) as Promise<McpOrgSignIn>,
    // Ends a running sign-in only: one that finished meanwhile is kept, not signed out.
    mcpOrgSignInCancel: (issuer: string, clientId: string, attempt: string) =>
      post('/api/mcp/org-sign-in/sign-out', { issuer, clientId, cancel: true, attempt }).then(j) as Promise<McpOrgSignIn>,
    // `was`: the setup the form was opened on; another saved since answers 409 org_changed.
    mcpOrgSignInSetup: (issuer: string, clientId: string, name: string | undefined, was: { issuer: string; clientId: string }) =>
      post('/api/mcp/org-sign-in/setup', { issuer, clientId, name, was }).then(j) as Promise<McpOrgSignIn>,
    mcpOAuthRelay: (server: string, redirectUrl: string) =>
      post('/api/mcp/oauth/relay', { server, redirect_url: redirectUrl }).then(j) as Promise<{ ok: boolean }>,
  }

  const gateway = {
    // MCP Gateway (shared pool)
    mcpGatewayStatus: () => fetch('/api/mcp-gateway/status').then(j) as Promise<{ enabled: boolean; stub: string[]; stub_count: number; running: boolean; ping_ok: boolean; supported: boolean; share_refused?: Record<string, string>; launch_refused?: Record<string, { reason: 'added_outside_dashboard' | 'changed_needs_reapproval' | 'too_many_launches'; commands?: string[][]; envs?: string[][]; approved_commands?: string[][]; approved_envs?: string[][]; changed_env_keys?: string[]; complete?: boolean; expected_launch?: string; launch_cap?: number }> }>,
    mcpGatewayEnable: (enabled: boolean) => post('/api/mcp-gateway/enable', { enabled }).then(j) as Promise<{ ok: boolean; enabled: boolean; running: boolean; ping_ok: boolean; restart_required?: boolean }>,
    /** What the open chats' MCP servers cost this host now, and with sharing
     *  (PSS read from /proc; null when not every process could be read), and
     *  which chats still run their own copy of a server shared now. */
    mcpGatewayFootprint: () => fetch('/api/mcp-gateway/footprint').then(j) as Promise<McpGatewayFootprint>,
    mcpGatewayMetrics: () => fetch('/api/mcp-gateway/metrics').then(j) as Promise<{ running: boolean; size?: number; max_backends?: number; backends: { server: string; pid: number | null; stubs?: number; idle_s: number; rss_kb: number }[]; warm_pool_hits?: number; warm_pool_misses?: number; warm_pool_hit_rate_pct?: number }>,
    mcpGatewayServers: () => fetch('/api/mcp-gateway/servers').then(j) as Promise<{ servers: McpManagedServer[] }>,
    // What the gateway would run for this server, so the operator approves a
    // command rather than a name. `expected_launch` is the identity the approval
    // is written against and is present only when every command could be shown.
    mcpGatewayLaunchPreview: (name: string) => fetch(`/api/mcp-gateway/servers/launch?name=${encodeURIComponent(name)}`).then(j) as Promise<{ name: string; commands: string[][]; envs: string[][]; complete: boolean; expected_launch?: string }>,
    mcpGatewayLaunchPreviews: (names: string[]) => post('/api/mcp-gateway/servers/launch', { names }).then(j) as Promise<{ launches: Record<string, { name: string; commands: string[][]; envs: string[][]; complete: boolean; expected_launch?: string }>; errors: Record<string, string> }>,
    // `deferApply` records the write without changing the broker; one
    // `mcpGatewayApplyStubs` later applies every write deferred before it.
    mcpGatewaySetStub: (name: string, stub: boolean, expectedLaunch?: string, resolveEligibility = false, cwdUse?: McpCwdUse, trustChanges = false, deferApply = false) => post('/api/mcp-gateway/servers/stub', { name, stub, ...(expectedLaunch ? { expected_launch: expectedLaunch } : {}), ...(resolveEligibility ? { resolve_eligibility: true } : {}), ...(cwdUse ? { cwd_use: cwdUse } : {}), ...(trustChanges ? { trust_changes: true } : {}), ...(deferApply ? { defer_apply: true } : {}) }).then(j) as Promise<{ ok: boolean; name: string; stub: boolean; stubbed?: string[]; skipped?: Array<{ name: string; reason: string }>; sharing_on?: boolean; enabled?: boolean; applied?: boolean; restart_required?: boolean; apply_deferred?: boolean; stub_servers?: string[] }>,
    mcpGatewayApplyStubs: () => post('/api/mcp-gateway/servers/stub', { apply: true }).then(j) as Promise<{ ok: boolean; applied?: boolean; restart_required?: boolean; stub_servers?: string[] }>,
    // Takes "Always trust changes to this server" off; the share stays.
    mcpGatewayStopTrustingChanges: (name: string) => post('/api/mcp-gateway/servers/stub', { name, trust_changes: false }).then(j) as Promise<{ ok: boolean; name: string; trust_changes: false }>,
    // Turns it back on from the Sharing row, for a shared server whose launch is approved.
    mcpGatewayTrustChanges: (name: string) => post('/api/mcp-gateway/servers/stub', { name, trust_changes: true }).then(j) as Promise<{ ok: boolean; name: string; trust_changes: true }>,
    // Records the answer to "share this server across chats?" alone.
    // `routing_changed` is true when the answer routed or unrouted the server.
    mcpGatewaySetCwdUse: (name: string, cwdUse: McpCwdUse) => post('/api/mcp-gateway/servers/stub', { name, cwd_use: cwdUse }).then(j) as Promise<{ ok: boolean; name: string; applied?: boolean; restart_required?: boolean; routing_changed?: boolean }>,
    mcpResolveRefresh: () => post('/api/mcp-gateway/resolve-refresh', {}).then(j) as Promise<{ ok: boolean; reason?: string; resolved: Record<string, 'ready' | 'unresolved' | 'error'>; ready?: string[] }>,
    // Starting a measurement pass returns immediately: it spawns two processes per
    // unmeasured server, so the answer arrives through the progress read, not here.
    mcpMeasureStart: () => post('/api/mcp/measure', {}).then(j) as Promise<McpMeasureProgress>,
    mcpMeasureProgress: () => fetch('/api/mcp/measure').then(j) as Promise<McpMeasureProgress>,
    // Batch form of the above, for turning stubs OFF -- one config write for the
    // whole set, so "unstub all" can't land the allowlist half-flipped. Like the
    // single form it records rather than applies, and answers `restart_required`.
    //
    // `stub: false` only, and the endpoint refuses a batch stub=true: turning a stub
    // ON approves the exact command that server would run, and one body cannot carry
    // one launch identity per name. Enabling is therefore a request per server.
    // The response reports `stubbed` and `skipped` rather than echoing the request,
    // because the server decides which names it acts on.
    mcpGatewaySetStubMany: (names: string[], stub: false) => post('/api/mcp-gateway/servers/stub', { names, stub }).then(j) as Promise<{ ok: boolean; names: string[]; stub: false; stubbed?: string[]; skipped?: Array<{ name: string; reason: string }>; sharing_on?: boolean; applied?: boolean; restart_required?: boolean; stub_servers?: string[] }>,
  }

  return { probeCache, servers, gateway }
}

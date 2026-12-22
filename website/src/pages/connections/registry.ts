import registryJson from '../../../../src/kiro_crew/connections/registry.json'
import type { McpServer } from '../../types'

export interface ConnectionProvider {
  name: string
  slug: string
  tier: 1 | 2 | 3
  mcp_url: string
  /** Scopes a new install requests; the warm path sends the same list. */
  recommended_scopes?: string[]
  revoke_page_url: string
  docs_url: string
  /**
   * Short, imperative, BLOCKING provider-side requirement — the only string a
   * card renders as a pre-connect warning, and only when present. Long
   * reference notes live in `gotcha_copy`, which cards deliberately do not
   * render: a warning on every card is a warning on none.
   */
  prerequisite_copy?: string
  gotcha_copy: string
  smoke_fixture: {
    tool: string
    args: Record<string, unknown>
  }
  launch_gate_passed: boolean
  vendor_approval_pending: boolean
  /** Gallery bucket from the backend's closed `PROVIDER_CATEGORIES` vocabulary;
   *  catalog metadata only, nothing renders or gates on it yet. */
  category?: string
  /** `<file>.md#<anchor>` of the shipped docs section an organization admin
   *  follows to allow this install's sign-in. Its presence makes the status feed
   *  report `signInRedirect`, and a refused sign-in links to it. */
  org_admin_guide?: string
  /**
   * How the OAuth client comes into being. Absent means kiro-cli registers one
   * at runtime (DCR). `preregistered` means an operator must register an app
   * in the vendor console and enter its client id (and secret, when
   * `confidential`) under Settings → OAuth Apps before Connect can work; the
   * card renders a "needs configuration" state until `/api/connections/status`
   * says it is configured. Mirrors `AuthConfig` in the backend registry.
   */
  auth?: {
    mode: 'dcr' | 'preregistered'
    confidential?: boolean
    redirect_host?: string
    redirect_port?: number
    /** Path under `docs/guides/` of the operator runbook. */
    registration_guide?: string
  }
}

const registry = registryJson as ConnectionProvider[]

export function isPreregisteredProvider(provider: ConnectionProvider): boolean {
  return provider.auth?.mode === 'preregistered'
}

/**
 * A visible card is a promise: only providers that passed the launch gate ship --
 * with one exception that is not a promise to connect. A PRE-REGISTERED provider
 * is shown regardless of the gate, because until an operator configures a client
 * its card is an instruction ("an administrator must configure an OAuth app"),
 * and hiding the instruction is how the operator never learns the step exists.
 * Vendor approval stays a hard hide either way. Mirrors the backend's
 * `get_visible_providers`; the two must agree or a card and its status row
 * disagree about whether the provider exists.
 */
export const CONNECTION_PROVIDERS = registry.filter(
  provider =>
    !provider.vendor_approval_pending &&
    (provider.launch_gate_passed || isPreregisteredProvider(provider)),
)

function normalizedUrl(value: string | undefined): string {
  return (value || '').trim().replace(/\/+$/, '').toLowerCase()
}

/**
 * Per-tenant entries. A registry `mcp_url` may carry `{tenant}` as its whole
 * first host label (Dynatrace: `https://{tenant}.apps.dynatrace.com/...`): the
 * vendor domain and path stay fixed, and the install supplies one DNS label.
 * These mirror `normalize_tenant` / `resolve_mcp_url` in the backend registry,
 * which re-checks whatever the card sends, so the card only previews and
 * pre-validates.
 */
export const TENANT_PLACEHOLDER = '{tenant}'
const TENANT_PREFIX = `https://${TENANT_PLACEHOLDER}.`
const TENANT_LABEL = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/

export function isTenantTemplated(provider: ConnectionProvider): boolean {
  return provider.mcp_url.includes(TENANT_PLACEHOLDER)
}

/** The fixed vendor domain after the tenant label, e.g. `apps.dynatrace.com`. */
export function tenantHostSuffix(provider: ConnectionProvider): string | undefined {
  if (!provider.mcp_url.startsWith(TENANT_PREFIX)) return undefined
  return provider.mcp_url.slice(TENANT_PREFIX.length).split('/', 1)[0].toLowerCase()
}

function validLabel(label: string): boolean {
  return TENANT_LABEL.test(label) && !label.startsWith('xn--')
}

/**
 * The tenant label a typed or pasted value names, or undefined. Accepts a bare
 * label, the host, or an https address on that host with any path; refuses a
 * look-alike host, userinfo, a port, another scheme and a non-ASCII label.
 */
export function normalizeTenant(provider: ConnectionProvider, value: string): string | undefined {
  const suffix = tenantHostSuffix(provider)
  if (!suffix) return undefined
  let text = value.trim().toLowerCase()
  if (!text || /[^\x21-\x7e]/.test(text)) return undefined
  const scheme = text.indexOf('://')
  if (scheme !== -1) {
    if (text.slice(0, scheme) !== 'https') return undefined
    text = text.slice(scheme + 3)
  }
  const slash = text.indexOf('/')
  const hasPath = slash !== -1
  let host = (hasPath ? text.slice(0, slash) : text).split('?', 1)[0].split('#', 1)[0]
  if (!host || /[@:[\]\\%]/.test(host)) return undefined
  if (host.endsWith('.')) host = host.slice(0, -1)
  let label: string
  if (host.includes('.')) {
    if (!host.endsWith(`.${suffix}`)) return undefined
    label = host.slice(0, -(suffix.length + 1))
  } else if (hasPath) {
    return undefined
  } else {
    label = host
  }
  return validLabel(label) ? label : undefined
}

/** The provider's MCP address for a tenant label, or undefined for a bad label. */
export function resolveTenantUrl(provider: ConnectionProvider, label: string): string | undefined {
  if (!isTenantTemplated(provider) || !validLabel(label)) return undefined
  return provider.mcp_url.replace(TENANT_PLACEHOLDER, label)
}

/** Whether `url` is this provider's endpoint: equal to a fixed `mcp_url`, or the
 *  template filled with any valid label. */
function providerUrlMatches(provider: ConnectionProvider, url: string): boolean {
  if (!isTenantTemplated(provider)) return normalizedUrl(provider.mcp_url) === url
  const [head, tail] = normalizedUrl(provider.mcp_url).split(TENANT_PLACEHOLDER)
  if (!url.startsWith(head) || !url.endsWith(tail) || url.length <= head.length + tail.length) return false
  return validLabel(url.slice(head.length, url.length - tail.length))
}

/**
 * Connections creates remote entries under the provider slug. Requiring both
 * that stable name and the registry URL prevents a hand-authored custom server
 * that happens to use the same endpoint from being labelled as managed.
 *
 * The URL is compared without regard to a trailing slash or letter case, so the
 * card owns such a row and its Connect writes the registry URL onto it before
 * signing in. A card that does not own the row adds a second entry under the
 * slug instead, which the gateway refuses.
 */
export function providerOwningRow(server: McpServer): ConnectionProvider | undefined {
  const serverUrl = normalizedUrl(server.url)
  if (!serverUrl) return undefined
  return CONNECTION_PROVIDERS.find(provider =>
    server.name === provider.slug && providerUrlMatches(provider, serverUrl),
  )
}

/**
 * The provider whose card the MCP Servers table sends this row's sign-in to.
 *
 * A row the gateway marks `connectionUnconfigured` is left alone: its provider
 * has no OAuth Apps record yet, so the card could only fail, and the row's own
 * chat guidance is where the client the user wrote signs in on Kiro CLI (and on
 * any backend while the `crew_oauth` preview is off). The row is still
 * the card's own (`serverForConnection`). A configured row marked
 * `connectionNeedsCrewSignIn` offers setup guidance until Crew can sign in.
 */
export function connectionProviderForServer(server: McpServer): ConnectionProvider | undefined {
  return server.connectionUnconfigured === true || server.connectionNeedsCrewSignIn === true
    ? undefined
    : providerOwningRow(server)
}

/**
 * The provider at this server's url whose vendor has not admitted Kiro's sign-in
 * yet (`vendor_approval_pending`), whatever the entry is named: the vendor refuses
 * the client, not the name, so a hand-added entry at that url is refused too.
 */
export function vendorPendingProviderForServer(server: McpServer): ConnectionProvider | undefined {
  const serverUrl = normalizedUrl(server.url)
  if (!serverUrl) return undefined
  return registry.find(provider =>
    provider.vendor_approval_pending && normalizedUrl(provider.mcp_url) === serverUrl,
  )
}

/** The row a provider's card owns, marked `connectionUnconfigured` or not. */
export function serverForConnection(
  provider: ConnectionProvider,
  servers: readonly McpServer[],
): McpServer | undefined {
  return servers.find(server => providerOwningRow(server)?.slug === provider.slug)
}

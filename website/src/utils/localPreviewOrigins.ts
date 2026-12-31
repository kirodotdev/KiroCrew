/**
 * The Preview tab's allowlist, `dashboard.browser_local_origins`: the one rule
 * for what an entry looks like and whether a URL falls under the list. Shared by
 * Settings -> Browser (which edits the list) and the side panel's Preview tab
 * (which frames only what the list allows), so the two cannot disagree.
 */

/**
 * The shape one Preview-tab origin must have, as the gateway's
 * `BROWSER_LOCAL_ORIGIN_PATTERN` spells it: a loopback host and a port. Kept in
 * step with the backend rule by a backend test on the pattern and this module's
 * own test on the same examples.
 */
const ORIGIN_RE = /^(localhost|127\.0\.0\.1|\[::1\]):([0-9]{1,5})$/

/**
 * A dev host name the owner may list for the agent's browser (`myapp.test:80`),
 * as the gateway's `_BROWSER_LOCAL_NAME` spells it: dot-separated lowercase labels
 * whose last one starts with a letter, so no IP in any spelling, and no
 * `*.localhost` name. The Preview tab never frames one (`previewAllowsUrl`).
 */
const NAME_ORIGIN_RE = /^(?!(?:[a-z0-9-]+\.)*localhost:)((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?):([0-9]{1,5})$/

/**
 * A private-network IPv4 address the owner may list for the agent's browser
 * (a router at `10.0.0.1:80`), as the gateway's `_BROWSER_LOCAL_PRIVATE_IPV4`
 * spells it: the three RFC 1918 blocks in canonical dotted-quad, so no
 * link-local, CGNAT or alternate encoding. The Preview tab never frames one.
 */
const OCTET = '(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])'
const PRIVATE_IPV4_ORIGIN_RE = new RegExp(
  `^((?:10\\.${OCTET}\\.${OCTET}\\.${OCTET}|172\\.(?:1[6-9]|2[0-9]|3[01])\\.${OCTET}\\.${OCTET}|192\\.168\\.${OCTET}\\.${OCTET})):([0-9]{1,5})$`,
)

/**
 * The `host:port` of a web URL, with the scheme's default port filled in: `URL.host`
 * leaves it out (`http://localhost:80/` has host `localhost`), and the list keeps
 * only entries that name a port. The URL API already brackets an IPv6 hostname
 * (`[::1]`); only a bare form (an older engine) needs the brackets added, never a
 * second pair.
 */
export function urlHostPort(u: URL): string {
  const host = u.hostname.toLowerCase()
  const hostText = host.includes(':') && !host.startsWith('[') ? `[${host}]` : host
  return `${hostText}:${u.port || (u.protocol === 'https:' ? '443' : '80')}`
}

/**
 * Canonicalize a typed origin, or null when it is not one the gateway keeps.
 *
 * Trims, lower-cases, and accepts a pasted `http://localhost:5173/` by stripping
 * the scheme and path, because that is what a dev server prints and the field is
 * for pasting it. A port outside 1-65535, any other host, a path with content, or
 * a query are refused rather than repaired.
 */
export function normalizeLocalOrigin(raw: string): string | null {
  return normalizeOrigin(raw, false)
}

/**
 * {@link normalizeLocalOrigin}, plus a dev host name the owner typed
 * (`myapp.test:80`, `kubernetes.docker.internal:6443`): the shapes the Settings
 * editor may add to the list.
 */
export function normalizeListedOrigin(raw: string): string | null {
  return normalizeOrigin(raw, true)
}

function normalizeOrigin(raw: string, names: boolean): string | null {
  let text = raw.trim().toLowerCase()
  if (!text) return null
  if (text.startsWith('http://') || text.startsWith('https://')) {
    try {
      const u = new URL(text)
      if ((u.pathname && u.pathname !== '/') || u.search || u.hash || u.username || u.password) return null
      text = urlHostPort(u)
    } catch {
      return null
    }
  }
  const m = ORIGIN_RE.exec(text)
    ?? (names && text.length <= 64 ? NAME_ORIGIN_RE.exec(text) ?? PRIVATE_IPV4_ORIGIN_RE.exec(text) : null)
  if (!m) return null
  const port = Number(m[2])
  if (!(port > 0 && port < 65536)) return null
  return `${m[1]}:${port}`
}

/** Whether a URL is one the Preview tab may frame under the configured origins.
 *  Only a loopback entry: a listed dev name is for the agent's browser. */
export function previewAllowsUrl(url: string, origins: readonly string[]): boolean {
  let u: URL
  try {
    u = new URL(url)
  } catch {
    return false
  }
  if (u.protocol !== 'http:' && u.protocol !== 'https:') return false
  const hostPort = urlHostPort(u)
  return origins.includes(hostPort) && normalizeLocalOrigin(hostPort) !== null
}

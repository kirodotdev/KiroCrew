/**
 * Loopback-origin validation for the Instances `postMessage` unread relay.
 *
 * The embedded remote dashboards relay their unread count to the parent via
 * `window.parent.postMessage`. The parent MUST validate `event.origin` before
 * trusting any message (§5.4 "postMessage hardening"): only accept origins that
 * are exactly `http://127.0.0.1:<port>` for a port we currently have a warm
 * tunnel on. This pure helper isolates the parsing so it is unit-testable and
 * can't drift into accepting `https`, a hostname, a path, or a port we don't own.
 */

import { isPodLinkHost } from './loopbackHost'

// Exact match: http, a loopback host (127.0.0.1, localhost, or a single-label
// *.localhost name -- all resolve to the loopback the SSH forward binds), a numeric
// port, nothing else. The embedded pane uses the parent dashboard's own hostname (see
// InstancesViewport `srcFor`) so it is same-site with the parent; this allowlist must
// therefore accept the same loopback names users open the dashboard on, not only
// 127.0.0.1. Port ownership (a currently-warm tunnel) remains the primary gate.
const LOOPBACK_ORIGIN_RE = /^http:\/\/(?:127\.0\.0\.1|localhost|[a-z0-9-]+\.localhost):(\d{1,5})$/

/**
 * Return the port number if *origin* is exactly a loopback http origin, else
 * null. Rejects https, hostnames (localhost), trailing paths, and out-of-range
 * ports.
 */
export function parseLoopbackOriginPort(origin: string): number | null {
  if (typeof origin !== 'string') return null
  const m = LOOPBACK_ORIGIN_RE.exec(origin)
  if (!m) return null
  const port = Number(m[1])
  if (!Number.isInteger(port) || port < 1 || port > 65535) return null
  return port
}

// The hosts the server's CSP `frame-src` permits an embedded pane on, matched
// EXACTLY against `_LOOPBACK_FRAME_SRC` / `_INSTANCES_FRAME_SRC_EXTRA` in
// src/kiro_crew/dashboard/server_response_headers.py — not a superset:
//   - 127.0.0.1, localhost, 0.0.0.0 are admitted under BOTH http and https;
//   - a single-label `*.localhost` name is admitted under http ONLY;
//   - IPv6 loopback [::1] is deliberately NOT admitted (a bracketed IPv6 host
//     with a wildcard port is invalid CSP grammar, so the server omits it).
// A host/scheme pair outside this set has the browser refuse the pane frame
// before any gateway check runs, so the pane cannot embed there.
const IPV4_LOOPBACK_HOST_RE = /^(?:127\.0\.0\.1|localhost|0\.0\.0\.0)$/
const DOT_LOCALHOST_HOST_RE = /^[a-z0-9-]+\.localhost$/

/**
 * Return true if a pane iframe can embed under the parent dashboard's own
 * (protocol, host) — i.e. the pair is in the server's CSP `frame-src` loopback
 * set. `protocol` is a `window.location.protocol` value ("http:" / "https:");
 * `host` is a `window.location.hostname` (no brackets, no port). Whether a page
 * there may load a pane straight from its forward port is the narrower
 * `canLoadPaneDirectly`.
 */
export function isEmbeddableLoopbackOrigin(protocol: string, host: string): boolean {
  if (typeof protocol !== 'string' || typeof host !== 'string') return false
  if (protocol !== 'http:' && protocol !== 'https:') return false
  // IPv4 loopback: http or https.
  if (IPV4_LOOPBACK_HOST_RE.test(host)) return true
  // *.localhost: http only (the CSP extra is http-only).
  if (protocol === 'http:' && DOT_LOCALHOST_HOST_RE.test(host)) return true
  return false
}

/**
 * True when a dashboard page at *page* can load a pane straight from its loopback
 * forward port, on the page's own hostname. False where the browser refuses the
 * frame, and on a pod's own link host: that name is the pod's alone, so the crew's
 * gateway behind the forward refuses it, and a pane on any other name is cross-site
 * with the page and loses its sign-in cookie. Such a page opens panes through the
 * pane relay, on its own origin.
 */
export function canLoadPaneDirectly(page: Pick<Location, 'protocol' | 'hostname' | 'port'>): boolean {
  return isEmbeddableLoopbackOrigin(page.protocol, page.hostname) && !isPodLinkHost(page.hostname, page.port)
}

/**
 * Pane side: true if *origin* (a bare `scheme://host[:port]`, no path) is a
 * parent the pane can be embedded under -- the same set
 * `isEmbeddableLoopbackOrigin` admits. This is the set of exact postMessage
 * targets a pane may relay to; anything else (a non-loopback framer, `null`,
 * a URL with a path) is refused.
 */
export function isEmbeddableHubOrigin(origin: string): boolean {
  if (typeof origin !== 'string') return false
  try {
    const u = new URL(origin)
    return u.origin === origin && isEmbeddableLoopbackOrigin(u.protocol, u.hostname)
  } catch {
    return false
  }
}

/**
 * Resolve a validated message origin to one of our warm instance ids.
 *
 * @param origin   the untrusted `event.origin`
 * @param portToId map of loopback port → instance id for *currently warm* tunnels
 * @returns the instance id if the origin is a known tunnel origin, else null
 */
export function resolveTunnelOrigin(
  origin: string,
  portToId: Map<number, string>,
): string | null {
  const port = parseLoopbackOriginPort(origin)
  if (port === null) return null
  return portToId.get(port) ?? null
}

/**
 * Attribute a `postMessage` to the pane that sent it by the identity of the
 * sending window, not by what the message says it is.
 *
 * On the relay path every pane shares ONE origin (the hub), so `event.origin`
 * cannot tell two panes apart, and a self-reported id in the body could be
 * forged by any pane. `event.source` cannot: it is the sending window itself,
 * and the parent already holds each pane iframe's element. So the primary key is
 * `event.source === iframe.contentWindow`; the origin is then a SECOND condition,
 * checked against the origin that pane is expected to post from:
 *
 *   - a relay pane is served under a CSP `sandbox` with no `allow-same-origin`,
 *     so the browser gives it an OPAQUE origin and serializes its postMessage
 *     origin as the literal string `"null"` -- NOT the hub's tuple origin. So a
 *     relay pane's expected origin is `"null"`;
 *   - a direct/loopback pane posts from its own `http://<loopback>:<port>`.
 *
 * A message whose source matches no warm iframe, or whose origin does not match
 * the matched pane's expected origin, returns `null` and is dropped.
 *
 * The origin check is bound to the SPECIFIC pane, not merely to its KIND. A
 * direct pane must post from ITS OWN loopback port, the one `portToId` maps back
 * to the matched id. Accepting any loopback origin for a direct pane would let a
 * message carrying pane B's origin be attributed to pane A whenever A's
 * `contentWindow` is the sender (A navigated to B's port, say), applying B's
 * privileged actions to A -- the regression this guards. For a relay pane the
 * `event.source` identity is the whole authenticator (every relay pane shares
 * the one opaque `"null"` origin), so the origin check only confirms the frame
 * really is the opaque sandbox it should be.
 *
 * @param source           the untrusted `event.source` (a `MessageEventSource`)
 * @param origin           the untrusted `event.origin`
 * @param frames           id -> that pane's iframe element (parent-held)
 * @param portToId         loopback port -> id for currently-warm direct tunnels
 * @param isRelayPane      true if the pane with this id loads through the relay
 */
export function resolvePaneBySource(
  source: unknown,
  origin: string,
  frames: Map<string, { contentWindow: Window | null }>,
  portToId: Map<number, string>,
  isRelayPane: (id: string) => boolean,
): string | null {
  if (!source) return null
  let matchedId: string | null = null
  for (const [id, el] of frames) {
    if (el.contentWindow && el.contentWindow === source) {
      matchedId = id
      break
    }
  }
  if (matchedId === null) return null
  // Defense in depth, bound to THIS pane: the matched pane must post from the
  // exact origin it is served on, not merely an origin of the right kind.
  if (isRelayPane(matchedId)) {
    // The relay pane is an opaque sandbox: its postMessage origin is `"null"`.
    return origin === 'null' ? matchedId : null
  }
  // A direct pane must post from its OWN loopback port -- the one that maps back
  // to the matched id. A loopback origin for a DIFFERENT port is refused.
  const port = parseLoopbackOriginPort(origin)
  if (port === null) return null
  return portToId.get(port) === matchedId ? matchedId : null
}

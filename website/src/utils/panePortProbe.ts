/**
 * Can THIS browser reach a remote-crew pane's loopback port at all?
 *
 * The gateway forwards each crew to `127.0.0.1:<port>` on the GATEWAY host, and
 * the pane iframe loads `http://<window.location.hostname>:<port>/`. When the
 * dashboard is reached through a forward of its own port only (the gateway on a
 * remote host, the browser on a laptop), `localhost` resolves on the browser's
 * machine, where nothing listens on `<port>`. The tunnel still reads connected,
 * because the backend probes the port on its own host, so the load watchdog's
 * timeout is the only symptom. A probe from the browser is the one check that
 * can see that.
 *
 * The fetch is `no-cors`: the response is opaque and nothing in it is read.
 * Chromium resolves such a fetch even for the gateway's `nosniff` HTML shell
 * (Opaque Response Blocking hands back an empty opaque response, not an error),
 * so any answer resolves. A refused or reset connection rejects at once. That
 * rejection is the ONLY `unreachable`: a same-host ssh forward whose far end is
 * down also accepts and then drops the connection, so callers must word the
 * verdict as a possible cause, not a certainty. A probe that times out proves
 * nothing either way and is `unknown`.
 *
 * The dashboard CSP admits this only for the IPv4 loopback hosts in its
 * `connect-src` (`_LOOPBACK_FRAME_SRC` in
 * src/kiro_crew/dashboard/server_response_headers.py). A `*.localhost` host is framable but not connectable, so a probe there would be
 * refused by CSP and read as unreachable; `canProbePanePort` says no for it.
 */
import { i18nT } from '../i18n/t'

export const PANE_PORT_PROBE_TIMEOUT_MS = 3_000

export type PanePortProbe = 'reachable' | 'unreachable' | 'unknown'

const PROBEABLE_HOST_RE = /^(?:127\.0\.0\.1|localhost|0\.0\.0\.0)$/

/** True when the dashboard CSP lets this page fetch `http://<host>:<port>/`. */
export function canProbePanePort(host: string): boolean {
  return PROBEABLE_HOST_RE.test(host)
}

/** The pane's base URL as the iframe loads it, without the token. */
export function panePortUrl(host: string, port: number): string {
  return `http://${host}:${port}/`
}

/**
 * One `ssh` line that forwards each given port to the same port on the gateway
 * host. Duplicates are dropped; order is kept.
 *
 * ssh binds every loopback address the pane's *host* can reach, or exits: an
 * address ssh did not get may be another program's, and that program would
 * receive the pane's sign-in. An IPv4 literal reaches IPv4 alone.
 */
export function sshForwardCommand(ports: number[], host: string): string {
  const forwards = [...new Set(ports)]
    .map(p => {
      const ipv4 = `-L 127.0.0.1:${p}:127.0.0.1:${p}`
      return host !== 'localhost' ? ipv4 : `${ipv4} -L "[::1]:${p}:127.0.0.1:${p}"`
    })
    .join(' ')
  return `ssh -o ExitOnForwardFailure=yes ${forwards} <gateway-host>`
}

/**
 * What the panel says when this browser cannot reach the pane's port. Worded as
 * the likely cause next to the restart one, because a same-host forward whose
 * far end is down fails the probe the same way. The command forwards this pane's
 * port alone: ssh exits on a port it cannot bind, so naming one that already
 * works would leave this pane unreachable.
 */
export function panePortUnreachableMessage(port: number, host: string): string {
  return i18nT('components.instancesViewport.pane_port_unreachable', {
    port,
    command: sshForwardCommand([port], host),
  })
}

/** Probe the URL once. See the module note for what each verdict can prove. */
export async function probePanePort(url: string, timeoutMs = PANE_PORT_PROBE_TIMEOUT_MS): Promise<PanePortProbe> {
  const ctrl = new AbortController()
  let timedOut = false
  const t = setTimeout(() => { timedOut = true; ctrl.abort() }, timeoutMs)
  try {
    await fetch(url, { mode: 'no-cors', cache: 'no-store', credentials: 'omit', signal: ctrl.signal })
    return 'reachable'
  } catch {
    return timedOut ? 'unknown' : 'unreachable'
  } finally {
    clearTimeout(t)
  }
}

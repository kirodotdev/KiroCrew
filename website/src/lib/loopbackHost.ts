/** Loopback hostnames that share cookies by host (port-agnostic). */
const LOOPBACK_HOSTS = new Set(['localhost', '127.0.0.1', '0.0.0.0', '[::1]', '::1'])

/** True for any host that resolves to the local machine and can therefore share
 *  host-scoped cookies with a same-host dashboard — the loopback IPs/names plus
 *  the `*.localhost` reserved TLD (e.g. `kirocrew.localhost`, which the desktop
 *  app and tunnels use). Lives outside the Browser panel's modules so the
 *  offline cover can share it without importing a panel owner. */
export function isLoopbackHost(h: string): boolean {
  return LOOPBACK_HOSTS.has(h) || h === 'localhost' || h.endsWith('.localhost')
}

/** True when *hostname* is a pod's own link host for the page's *port*,
 *  `kc-pod-<port>.localhost` (the gateway's `dashboard.urls.pod_link_origin`). A pod
 *  dashboard opened from its link is on this name, a loopback name the pod alone
 *  serves. Only the exact name for *port* (80 when empty) counts, never another
 *  `*.localhost`. */
export function isPodLinkHost(hostname: string, port: string): boolean {
  // `location.port` is empty on HTTP's default port, where a pod on port 80 is.
  const served = port || '80'
  return /^[0-9]+$/.test(served) && hostname.toLowerCase() === `kc-pod-${served}.localhost`
}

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

/** The optional `-<tag>` of a pod link name: 1 to 16 of `a-z0-9`, a regular expression part. */
const POD_LINK_TAG = /(-[a-z0-9]{1,16})?/.source

/** True when *hostname* is a pod's own link host for the page's *port*:
 *  `kc-pod-<port>.localhost`, or `kc-pod-<port>-<tag>.localhost` with a tag of 1 to 16
 *  of `a-z0-9` (an app's host pod, tagged with its host's job id). Both are the gateway's
 *  `dashboard.urls.pod_link_origin`, and the pod admits a tag of its own port only
 *  (`untagged_pod_link_origin`). A pod dashboard opened from its link is on this name, a
 *  loopback name the pod alone serves. Only a name for *port* (80 when empty) counts,
 *  never another `*.localhost`. */
export function isPodLinkHost(hostname: string, port: string): boolean {
  return podLinkName(hostname, port, POD_LINK_TAG)
}

/** {@link isPodLinkHost} for the untagged name `kc-pod-<port>.localhost` alone: the page
 *  is then served from this computer's own pod. A tagged name is an app's host pod, which
 *  reaches the browser through a forward from another host, so neither an app web origin
 *  framed on this computer nor a loopback sign-in callback reaches it there. */
export function isUntaggedPodLinkHost(hostname: string, port: string): boolean {
  return podLinkName(hostname, port, '')
}

function podLinkName(hostname: string, port: string, tag: string): boolean {
  // `location.port` is empty on HTTP's default port, where a pod on port 80 is.
  const served = port || '80'
  if (!/^[1-9][0-9]{0,4}$/.test(served)) return false
  return new RegExp(`^kc-pod-${served}${tag}\\.localhost$`).test(hostname.toLowerCase())
}

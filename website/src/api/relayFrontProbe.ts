/**
 * Does the address this dashboard is open on ask for a sign-in on every request?
 * The question and its verdicts are documented at their consumer,
 * `components/useRelayFrontProbe.ts`.
 *
 * A raw `fetch`, not the journaled transport, on purpose: the probe must send no
 * credential, must not follow the front's redirect to its sign-in page, and a
 * refusal here is an expected answer, not a failure to journal or a lapsed
 * session to recover (the transport's 401/403 handling would raise the
 * sign-in banner for the gateway's own session).
 */
export type RelayFront = 'open' | 'signs-in' | 'unknown'

/** Probe the front once. See the module note for what each verdict can prove. */
export async function probeRelayFront(): Promise<RelayFront> {
  try {
    const resp = await fetch('/api/health', { credentials: 'omit', cache: 'no-store', redirect: 'manual' })
    if (resp.type === 'opaqueredirect' || resp.status === 401 || resp.status === 403) return 'signs-in'
    if (!resp.ok) return 'unknown'
    const body: unknown = await resp.json()
    return typeof body === 'object' && body !== null && 'ok' in body ? 'open' : 'unknown'
  } catch {
    return 'unknown'
  }
}

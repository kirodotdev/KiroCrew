/**
 * Does the address this dashboard is open on ask for a sign-in on every request?
 *
 * Some dashboards are reached through a front that authenticates each request by
 * its own browser cookie: an SSO-gated HTTPS tunnel, an authenticating reverse
 * proxy. The pane relay (RFC rfc-remote-crew-pane-relay) cannot work there. A
 * relayed pane is an opaque origin by design (the pane CSP's `sandbox` has no
 * `allow-same-origin`, and the frame carries `RELAY_PANE_SANDBOX`), so its
 * scripts, styles and API calls go out with no cookies and the front refuses
 * them before they reach the gateway. Only the frame navigation carries the
 * cookie, so the capability mint succeeds, the pane document loads, and the
 * pane then never announces readiness.
 *
 * The probe asks the front the question a pane request asks: one GET with no
 * credentials. `/api/health` is the gateway's public liveness route (it needs no
 * token and is exempt from the Host barrier), so the gateway never refuses it
 * and a refusal is the front's. It reads nothing but the status and whether the
 * body is the health JSON, and it changes nothing: no credential is sent and no
 * check is relaxed.
 *
 *  - `open`: a 2xx whose body is the gateway's health JSON (it always carries
 *    `ok`). The front passes requests with no sign-in.
 *  - `signs-in`: a 401, a 403 or a redirect (`opaqueredirect` under
 *    `redirect: 'manual'`). The front signs in every request.
 *  - `unknown`: anything else. A network error, another status, or a 2xx that
 *    is not the health JSON (a sign-in page served with 200) proves nothing.
 */
import { useQuery } from '@tanstack/react-query'

import { probeRelayFront, type RelayFront } from '../api/relayFrontProbe'

export type { RelayFront }

/**
 * The front's verdict, probed once per page load: the answer never goes stale
 * and is kept with no reader, so the card and the viewport share one request.
 * `unknown` until it answers, and while `enabled` is false.
 */
export function useRelayFrontProbe(enabled: boolean): RelayFront {
  const { data } = useQuery({
    queryKey: ['pane-relay-front'],
    queryFn: probeRelayFront,
    enabled,
    staleTime: Infinity,
    gcTime: Infinity,
    retry: false,
  })
  return data ?? 'unknown'
}

/**
 * The organization's model gateway as KAS reports it, and the owner's gateway key
 * (/api/gateway-key, `dashboard/handlers/gateway_key.py`). The read never carries a
 * key; a write hands KAS the key for the URL the read showed, and an error answer
 * carries a machine-readable `code`.
 */

import type { ClientTransport } from './transport'

/** Who last wrote the stored key: the user through Kiro Crew, or a script (`admin`). */
export type GatewayKeyUpdatedBy = 'user' | 'admin' | ''

export interface GatewayKeyStatus {
  /** `none` before any local KAS reported; `unknown` for a value Crew cannot read. */
  state: 'none' | 'disabled' | 'grace' | 'enforced' | 'unknown'
  /** The gateway URL, only while KAS sends model calls through it. */
  url: string
  /** When the gateway becomes required, in `grace` only, as KAS sent it. */
  enforcedDate: string
  /** Whether a key is stored for `url`; `null` when KAS did not say. Never the key. */
  key: { stored: boolean; updatedBy: GatewayKeyUpdatedBy; updatedAt: string } | null
  /** Whether a key can be entered now: a running KAS on this computer takes one,
   *  the gateway URL is `https://`, and the request did not come through the relay. */
  canEnterKey: boolean
  /** The gateway URL is not `https://`, so no key is sent to it. */
  insecureUrl?: boolean
  /** This dashboard is reached through the Kiro relay; the key is entered locally. */
  relayed?: boolean
}

export const GATEWAY_KEY_QUERY_KEY = ['gateway-key'] as const

export function createGatewayKeyEndpoints({ get, put, del, j }: ClientTransport) {
  const gatewayKey = {
    gatewayKeyStatus: () => get('/api/gateway-key').then(j) as Promise<GatewayKeyStatus>,
    gatewayKeySave: (url: string, key: string) =>
      put('/api/gateway-key', { url, key }).then(j) as Promise<GatewayKeyStatus>,
    gatewayKeyRemove: (url: string) =>
      del('/api/gateway-key', { url }).then(j) as Promise<GatewayKeyStatus>,
  }
  return { gatewayKey }
}

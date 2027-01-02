/**
 * The two chat rows that drive a KAS workflow turn which sends the model no
 * prompt of its own (`kas_workflows/router.py`), read back from a message:
 *
 *   Reconnect workflow runs (reconnect <token>)                after a restart
 *   [Workflow `name` completed] Kiro Agent's reply follows (observe <token>)
 *
 * `KasTurnMarker.tsx` draws them. Whether the gateway wrote a row at all is
 * `isKasMarkerRow` (`utils/kasMarkerRow.ts`). This module imports no part, so the
 * transcript can read a row before any workflow code has loaded.
 */
import type { ChatMessage } from '../../../types'
import { isKasMarkerRow } from '../../../utils/kasMarkerRow'

const RECONNECT_RE = /^Reconnect workflow runs \(reconnect [0-9a-f]{32}\)\s*$/
const OBSERVE_RE = /^\[Workflow `([^`\n]*)` ([a-z]+)\] .* \(observe [0-9a-f]{32}\)\s*$/

/** A gateway-written workflow turn row, by kind. */
export type KasTurnMarker =
  | { kind: 'reconnect' }
  | { kind: 'observe'; name: string; status: string }

/** The workflow turn row `message` is, or null for any other message. */
export function parseKasTurnMarker(message: Pick<ChatMessage, 'role' | 'content' | 'meta'>): KasTurnMarker | null {
  if (typeof message.content !== 'string' || !isKasMarkerRow(message)) return null
  const text = message.content
  const m = OBSERVE_RE.exec(text)
  if (m) return { kind: 'observe', name: m[1] || 'workflow', status: m[2] }
  if (RECONNECT_RE.test(text)) return { kind: 'reconnect' }
  return null
}

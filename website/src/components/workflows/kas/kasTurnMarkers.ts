/**
 * The three chat rows that drive a KAS workflow turn which sends the model no
 * prompt of its own (`kas_workflows/router.py`), read back from a message:
 *
 *   Start workflow `name` in `/path` (launch <token>)        a dashboard launch
 *   Reconnect workflow runs (reconnect <token>)                after a restart
 *   [Workflow `name` completed] Kiro Agent's reply follows (observe <token>)
 *
 * The gateway writes the reconnect and observe rows. It writes no launch row:
 * a launch starts its run on the chat's own session at once. The launch shape
 * is read only for transcripts that already hold such a row.
 *
 * The shapes are the gateway's own, so nothing a person types can pass for
 * one unless it carries a 32-hex token too. `KasTurnMarker.tsx` draws them;
 * the pinned prompt (`utils/pinnedPrompt.ts`) leaves them out, since a person
 * did not type them.
 */
import type { ChatMessage } from '../../../types'

const LAUNCH_RE = /^Start workflow `([^`\n]*)` in `[^`\n]*` \(launch [0-9a-f]{32}\)\s*$/
const RECONNECT_RE = /^Reconnect workflow runs \(reconnect [0-9a-f]{32}\)\s*$/
const OBSERVE_RE = /^\[Workflow `([^`\n]*)` ([a-z]+)\] .* \(observe [0-9a-f]{32}\)\s*$/

/** A gateway-written workflow turn row, by kind. */
export type KasTurnMarker =
  | { kind: 'launch'; name: string }
  | { kind: 'reconnect' }
  | { kind: 'observe'; name: string; status: string }

/** The workflow turn row `message` is, or null for any other message. */
export function parseKasTurnMarker(message: Pick<ChatMessage, 'role' | 'content'>): KasTurnMarker | null {
  if (message.role !== 'user' || typeof message.content !== 'string') return null
  const text = message.content
  let m = OBSERVE_RE.exec(text)
  if (m) return { kind: 'observe', name: m[1] || 'workflow', status: m[2] }
  m = LAUNCH_RE.exec(text)
  if (m) return { kind: 'launch', name: m[1] || 'workflow' }
  if (RECONNECT_RE.test(text)) return { kind: 'reconnect' }
  return null
}

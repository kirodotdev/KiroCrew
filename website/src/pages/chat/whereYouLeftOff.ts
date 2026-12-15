/**
 * What the "Where you left off" row keeps per chat in this browser: when the
 * chat last left the screen, and which summary the person dismissed there.
 * Each key ends in the raw slot key, so `utils/storageGc.ts` sweeps it with the
 * chat's other per-chat entries. A value that does not parse reads as none.
 */
import { safeGetItem, safeSetItem } from '../../utils/safeStorage'

/** localStorage key prefixes, storage identifiers that are never rendered.
 *  Both are listed in `SESSION_PREFIXES` (`utils/storageGc.ts`). */
export const LEFT_AT_KEY_PREFIX = 'mc-left-off-at:'
export const DISMISSED_KEY_PREFIX = 'mc-left-off-dismissed:'

/** How long a chat must stay off screen before a reopen counts as a return:
 *  the away time the "Since you left" brief uses by default
 *  (`dashboard.warm_task_brief_away_minutes`). */
export const AWAY_MS = 30 * 60_000

function readNumber(key: string): number | null {
  const raw = safeGetItem(key)
  const value = raw === null ? Number.NaN : Number(raw)
  return Number.isFinite(value) ? value : null
}

/** When `slot` last left the screen here, in epoch milliseconds; null when it never has. */
export const loadLeftAt = (slot: string): number | null => readNumber(LEFT_AT_KEY_PREFIX + slot)

/** Best-effort: a lost stamp only makes the next open count as a return. */
export function saveLeftAt(slot: string, at: number): void {
  safeSetItem(LEFT_AT_KEY_PREFIX + slot, String(at))
}

/** The `generated_at` of the summary the person dismissed in `slot`; null when none. */
export const loadDismissed = (slot: string): number | null => readNumber(DISMISSED_KEY_PREFIX + slot)

/** False when the browser refused the save. */
export const saveDismissed = (slot: string, generatedAt: number): boolean =>
  safeSetItem(DISMISSED_KEY_PREFIX + slot, String(generatedAt))

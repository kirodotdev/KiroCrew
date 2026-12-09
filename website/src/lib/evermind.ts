/** Pure Evermind facts shared by the store, the sidebar and Settings (see
 *  `hooks/useEvermind.ts` for the query). */

/** The one slot key the backend treats as the Evermind session. */
export const EVERMIND_SLOT_KEY = 'evermind'

/** Is a failed request the backend's 409 `evermind_protected` refusal (a close,
 *  archive or delete of the Evermind session while it is enabled)? */
export function isEvermindProtected(err: unknown): boolean {
  const e = err as { status?: unknown; code?: unknown; body?: unknown } | null
  if (!e || typeof e !== 'object' || e.status !== 409) return false
  if (e.code === 'evermind_protected') return true
  if (typeof e.body !== 'string') return false
  try {
    return (JSON.parse(e.body) as { code?: unknown } | null)?.code === 'evermind_protected'
  } catch {
    return false
  }
}

/** Is `key` the Evermind session while the store says it is enabled? The one
 *  test every client close path asks (the close thunk refuses it; the confirm
 *  prompts in front of it are skipped, since no close will follow). */
export function isEvermindLockedIn(state: { dashboard: { evermindEnabled?: boolean } }, key: string | null | undefined): boolean {
  return key === EVERMIND_SLOT_KEY && state.dashboard.evermindEnabled === true
}

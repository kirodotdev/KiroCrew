import type { ChatMessage } from '../../types'

/**
 * The row's tags, mirroring `NOTICE_KIND` and `NOTICE_PLACE_SETTINGS` in
 * `src/kiro_crew/subagent_backend_guards.py`. Kept apart from the component so the
 * renderer table can match the row without loading the component (it is lazy-loaded).
 */
const KIND = 'backend_guards'
const PLACE_SETTINGS = 'agent_harness'

type GuardNoticeMeta = { kind?: unknown; place?: unknown; copy?: unknown } | undefined

/**
 * The copy drawn before the link of a notice that an agent's own guards do not
 * run on its harness, or null when *m* is not one. Matched on its tags, never on
 * its words.
 */
export function backendGuardNoticeCopy(m: ChatMessage): string | null {
  if (m.role !== 'notice') return null
  const meta = m.meta as GuardNoticeMeta
  if (meta?.kind !== KIND || meta?.place !== PLACE_SETTINGS) return null
  return typeof meta.copy === 'string' && meta.copy ? meta.copy : null
}

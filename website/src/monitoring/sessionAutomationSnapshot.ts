import type { QueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import {
  isFullLegacyAutomationRecord,
  normalizeAutomationRecord,
  type AutomationRecord,
} from './automation'

/** The gateway answered before its loop store finished loading (`starting`).
 *  Its empty answer proves nothing, so the read is not settled yet. */
export class AutomationServiceStartingError extends Error {
  constructor() {
    super('autonudge_service_starting')
    this.name = 'AutomationServiceStartingError'
  }
}

export const isAutomationServiceStarting = (error: unknown): boolean =>
  error instanceof AutomationServiceStartingError

/** How long a reader keeps asking while the loop store loads: every 2 s, for
 *  up to 5 minutes. shortcut: a store that never loads shows as a failed read
 *  after that; a gateway frame on load would end the polling if one is added. */
export const SERVICE_STARTING_RETRY_MS = 2_000
export const SERVICE_STARTING_MAX_RETRIES = 150

/** Query options for every observer of `['session-automation', slot]`: the
 *  loading-store cadence above, and the client's own retry for anything else. */
export function sessionAutomationQueryRetry(client: QueryClient) {
  const base = client.getDefaultOptions().queries
  return {
    retry: (failureCount: number, error: unknown): boolean => {
      if (isAutomationServiceStarting(error)) return failureCount < SERVICE_STARTING_MAX_RETRIES
      const retry = base?.retry
      if (typeof retry === 'function') return retry(failureCount, error as Error)
      if (typeof retry === 'number') return failureCount < retry
      return retry ?? failureCount < 3
    },
    retryDelay: (attempt: number, error: unknown): number => {
      if (isAutomationServiceStarting(error)) return SERVICE_STARTING_RETRY_MS
      const delay = base?.retryDelay
      if (typeof delay === 'function') return delay(attempt, error as Error)
      return delay ?? Math.min(1_000 * 2 ** attempt, 30_000)
    },
  }
}

/** One slot's authoritative automation record from its two REST reads.
 *  Shared by the chat page and the crewmate Profile; throws on a malformed or
 *  conflicting pair so neither surface can invent a state, and throws
 *  `AutomationServiceStartingError` while the loop store is still loading. */
export async function readSessionAutomationSnapshot(slot: string): Promise<AutomationRecord | null> {
  const [legacy, structured] = await Promise.all([
    api.autonudgeForSlot(slot),
    api.monitorForSlot(slot),
  ])
  if (legacy.starting === true || structured.starting === true) {
    throw new AutomationServiceStartingError()
  }
  const hasFullLegacyRecord = legacy.loop !== null
    && isFullLegacyAutomationRecord(legacy.loop)
  const legacySnapshot = !hasFullLegacyRecord
    ? null
    : normalizeAutomationRecord(legacy.loop)
  const structuredRecord = structured.monitor === null
    ? null
    : normalizeAutomationRecord(structured.monitor)
  if ((hasFullLegacyRecord && !legacySnapshot)
    || (structured.monitor !== null
      && structuredRecord?.kind !== 'structured_monitor')) {
    throw new Error('Invalid session automation snapshot')
  }
  const legacyRecord = legacySnapshot?.kind === 'legacy_goal_loop'
    ? legacySnapshot
    : null
  if (legacyRecord && structuredRecord) {
    throw new Error('Conflicting session automation snapshot')
  }
  return structuredRecord ?? legacyRecord
}

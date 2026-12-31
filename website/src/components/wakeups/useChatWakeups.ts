/**
 * The data and the writes behind the wake-up list: the chat's schedules (React Query, read
 * again while the popover is open) and, per kind of row, the routes each control calls.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from '../../api/client'
import type { ChatSchedule } from '../../api/client/monitors'
import { i18nT } from '../../i18n/t'
import { normalizeAutomationRecord, type AutomationRecord } from '../../monitoring/automation'
import { AUTONUDGE_LOOPS_QUERY_KEY } from '../autoNudgeLoop'
import type { WakeupKind, WakeupRow } from './wakeupRows'
import type { WakeupKindActions } from './WakeupsList'

export const chatSchedulesQueryKey = (slotKey: string) => ['chat-schedules', slotKey] as const

/** How often the schedules are read again: often while the list is in view, rarely for the chip. */
const OPEN_REFRESH_MS = 15_000
const CLOSED_REFRESH_MS = 60_000

export function useChatSchedules(slotKey: string, open: boolean) {
  const query = useQuery({
    queryKey: chatSchedulesQueryKey(slotKey),
    queryFn: () => api.chatSchedules(slotKey),
    refetchInterval: open ? OPEN_REFRESH_MS : CLOSED_REFRESH_MS,
    staleTime: 5_000,
    retry: 1,
  })
  const schedules: ChatSchedule[] = query.data?.enabled ? query.data.schedules : []
  // `failed`: the last read failed, with or without rows kept from an earlier one.
  return { schedules, failed: query.isError, refetch: () => { void query.refetch() } }
}

/** A refused write, worded in the reader's language: the routes answer in English. */
function refusal(failure: unknown): Error {
  let code = ''
  if (failure instanceof ApiError) {
    try {
      const body = JSON.parse(failure.body) as { code?: unknown }
      code = typeof body.code === 'string' ? body.code : ''
    } catch {
      code = ''
    }
  }
  if (code === 'session_busy') return new Error(i18nT('components.wakeupsList.busy'))
  if (code === 'chat_schedule_running') return new Error(i18nT('components.wakeupsList.already_running'))
  if (code === 'chat_schedule_not_found' || code === 'autonudge_not_found' || code === 'monitor_not_found') {
    return new Error(i18nT('components.wakeupsList.gone'))
  }
  return new Error(i18nT('components.wakeupsList.action_failed'))
}

async function worded<T>(write: Promise<T>, onRefused?: () => void): Promise<T> {
  try {
    return await write
  } catch (failure) {
    // The row may be stale (gone, or changed by another tab): read it again.
    onRefused?.()
    throw failure instanceof ChangedMeanwhile ? failure : refusal(failure)
  }
}

/** A watch whose pull request changed after its Stop and remove was confirmed. */
class ChangedMeanwhile extends Error {}

/**
 * The writes of each kind of row. `apply` hands a written loop or watch record (or null
 * once removed) to the popover, which keeps it only while it still holds the record the
 * press was made on; every write also reads the slot again, which stays authoritative.
 */
export function useWakeupActions(slotKey: string, apply: (record: AutomationRecord | null) => void): Record<WakeupKind, WakeupKindActions> {
  const queryClient = useQueryClient()
  const reread = () => {
    void queryClient.invalidateQueries({ queryKey: ['session-automation', slotKey] })
    void queryClient.invalidateQueries({ queryKey: AUTONUDGE_LOOPS_QUERY_KEY })
  }
  const rereadSchedules = () => {
    void queryClient.invalidateQueries({ queryKey: chatSchedulesQueryKey(slotKey) })
  }
  const applied = (result: { loop?: unknown; monitor?: unknown }) => {
    const record = normalizeAutomationRecord(result.loop ?? result.monitor)
    if (record) apply(record)
    reread()
  }
  return {
    goal_loop: {
      runNow: async id => applied(await worded(api.autonudgeFire(id), reread)),
      setActive: async (id, active) => applied(await worded(api.autonudgeSetActive(id, active), reread)),
      remove: async (row: WakeupRow) => {
        await worded(api.autonudgeClear(row.id), reread)
        apply(null)
        reread()
      },
    },
    pull_request_watch: {
      // No Run now: the fire route refuses a structured monitor, whose probes run on its own cadence.
      setActive: async (id, active) => applied(await worded(active ? api.monitorRestart(id) : api.monitorStop(id), reread)),
      remove: async (row: WakeupRow) => {
        const removal = async () => {
          const read = await api.monitorForSlot(slotKey)
          // The store is still loading: no watch read here proves the watch is gone.
          if (read.starting) throw new ChangedMeanwhile(i18nT('components.wakeupsList.action_failed'))
          const current = normalizeAutomationRecord(read.monitor)
          if (current?.kind !== 'structured_monitor' || current.id !== row.id) return
          // The one the person confirmed: a watch moved to another pull request is not removed.
          if (current.target !== row.target) throw new ChangedMeanwhile(i18nT('components.wakeupsList.changed'))
          // A running watch is stopped first: only a stopped one can be cleared.
          if (!current.terminal) await api.monitorStop(row.id)
          await api.monitorClear(row.id)
        }
        await worded(removal(), reread)
        apply(null)
        reread()
      },
    },
    schedule: {
      runNow: async id => {
        await worded(api.chatScheduleRun(slotKey, id), rereadSchedules)
        rereadSchedules()
      },
      setActive: async (id, active) => {
        await worded(api.chatScheduleSetActive(slotKey, id, active), rereadSchedules)
        rereadSchedules()
      },
      remove: async (row: WakeupRow) => {
        await worded(api.chatScheduleRemove(slotKey, row.id), rereadSchedules)
        rereadSchedules()
      },
    },
  }
}

/**
 * What waits on the person on their connected crews, for the bell's one list: each crew's
 * own inbox read through the hub every `REMOTE_INBOX_MS`, also while this window is in the
 * background, where a crew's question must still be heard. Mounted by the bell's inbox
 * alone, so a crew is read once per window and only while both Smart notification
 * switches are on. An embedded crew pane reads none: its gateway's crews are not this
 * window's.
 *
 * A read that fails with an answer that is journaled stops that crew's poll until the
 * window regains focus, as the crew rooms' poll does: it would file one dashboard-wide
 * error report per interval.
 */
import { useCallback, useEffect, useMemo, useSyncExternalStore } from 'react'
import { useQueries, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query'
import { api, isCrewInboxPollRoutine, isCrewWithoutInbox, type InstanceView } from '../../api/client'
import { APPROVAL_KIND, dispatchMcNotification } from '../../hooks/notificationEvent'
import { dndActive, notificationDndQueryOptions, type NotificationDnd } from '../../hooks/useNotificationDnd'
import { isWindowAway } from '../../hooks/windowAway'
import { i18nT } from '../../i18n/t'
import { isEmbeddedPane } from '../../lib/embedded'
import { registerModuleStateReset } from '../../lib/moduleStateReset'
import { nativeNotificationPermitted, postNativeNotification } from '../../lib/nativeNotify'
import { useAppDispatch, useAppSelector, useAppStore } from '../../store'
import type { WarmConn } from '../../store/instancesSlice'
import { setRemoteWaiting } from '../../store/notificationsSlice'
import { answersDashboardReads } from '../../utils/remoteCrew'
import { safeGetItem, safeSetItem } from '../../utils/safeStorage'
import { useSmartNotificationRemoteCrews } from '../../utils/smartNotification'
import { visibleInstanceTabs } from '../InstanceTabBar'
import { crewApiAppOf } from './crewApiNote'
import { remoteItems, type RemoteCrew, type RemoteInboxItem } from './remoteInboxModel'

/** How often each connected crew's inbox is read. */
export const REMOTE_INBOX_MS = 20_000

/** Why a connected crew's waits are not in the list: its own Smart notification is off, its
 *  build has no inbox, or the read failed. */
export interface RemoteInboxGap { crew: RemoteCrew; why: 'off' | 'old' | 'failed'; error?: unknown }

export const remoteInboxKey = (crewId: string) => ['instances', 'crew-inbox', crewId] as const

const EMPTY_WARM: Record<string, WarmConn> = {}
const NO_INSTANCES: InstanceView[] = []

/** The items answered or taken off here, hidden until their crew stops listing them: the
 *  crew's list can still name one for a moment after it accepted the answer. */
let settled: ReadonlySet<string> = new Set()
const settledReaders = new Set<() => void>()
function writeSettled(next: ReadonlySet<string>) {
  settled = next
  for (const read of settledReaders) read()
}
const readSettled = (onChange: () => void) => { settledReaders.add(onChange); return () => { settledReaders.delete(onChange) } }
export const settleRemote = (ids: readonly string[]) => writeSettled(new Set([...settled, ...ids]))

type Read = ReturnType<typeof remoteItems>

/** Per crew, each ordinary note of its last list, and whether this gateway's Do Not Disturb
 *  was on when it came. Kept in the browser: a reload or a crew that reconnects must not
 *  count a silenced note again. A crew's entry changes only on a read of its list. */
const NOTES_KEY = 'kirocrew:crew-inbox-notes'
type SeenNotes = Record<string, Record<string, boolean>>
function readSeenNotes(): SeenNotes {
  try {
    const kept: unknown = JSON.parse(safeGetItem(NOTES_KEY) ?? '{}')
    return kept && typeof kept === 'object' && !Array.isArray(kept) ? kept as SeenNotes : {}
  } catch { return {} }
}

/** *read* with each note that came under Do Not Disturb silenced, as the gateway silences
 *  its own: it waits under Show muted and is not counted, also once Do Not Disturb ends.
 *  Approvals, questions and critical notes are left alone, and so is a note its crew says
 *  asks now (`asks_now`: a chat that failed or offers a choice). */
function hushed(crew: RemoteCrew, read: Read, dnd: NotificationDnd | undefined): Read {
  if (!read.enabled) return read
  const seen = readSeenNotes()
  // Not read here before: what its first list holds was waiting already.
  const known = seen[crew.id]
  const now = Date.now()
  const next: Record<string, boolean> = {}
  const items = read.items.map(item => {
    const { note } = item.remote
    if (!note || note.priority === 'critical' || note.asks_now === true) return item
    // By when it was posted, at most one read ago: Do Not Disturb can end in between.
    const came = Math.min(now, Math.max(item.at ?? now, now - REMOTE_INBOX_MS))
    next[item.id] = !!known && (known[item.id] ?? dndActive(dnd, came))
    return next[item.id] ? { ...item, remote: { ...item.remote, silenced: true } } : item
  })
  if (JSON.stringify(next) !== JSON.stringify(known)) safeSetItem(NOTES_KEY, JSON.stringify({ ...seen, [crew.id]: next }))
  return { ...read, items }
}

/** Each crew's items as of its last read, so only one that arrives after it rings. */
const heard = new Map<string, ReadonlySet<string>>()
registerModuleStateReset(() => { heard.clear(); settled = new Set() })

export function useRemoteInbox(): { items: readonly RemoteInboxItem[]; gaps: readonly RemoteInboxGap[] } {
  const queryClient = useQueryClient()
  const on = useSmartNotificationRemoteCrews() && !isEmbeddedPane()
  const { data } = useQuery({ queryKey: ['instances'], queryFn: () => api.listInstances(), enabled: on })
  const warm = useAppSelector(s => s.instances?.warm ?? EMPTY_WARM)
  const instances = data?.instances ?? NO_INSTANCES
  const crews = useMemo<RemoteCrew[]>(
    () => on ? visibleInstanceTabs(instances, warm).filter(c => c.status?.state === 'connected' && answersDashboardReads(c)).map(({ id, name }) => ({ id, name })) : [],
    [on, instances, warm],
  )
  const combine = useCallback((reads: UseQueryResult<Read>[]) => ({
    items: reads.flatMap(read => read.data?.items ?? []),
    gaps: reads.flatMap((read, i): RemoteInboxGap[] => {
      const crew = crews[i]
      if (!crew) return []
      if (read.isError) return isCrewWithoutInbox(read.error) ? [{ crew, why: 'old' }] : [{ crew, why: 'failed', error: read.error }]
      return read.data && !read.data.enabled ? [{ crew, why: 'off' }] : []
    }),
  }), [crews])
  const { items: listed, gaps } = useQueries({
    queries: crews.map(crew => ({
      queryKey: [...remoteInboxKey(crew.id), crew.name],
      queryFn: async () => {
        const [body, dnd] = await Promise.all([
          api.crewPeerInbox(crew.id),
          queryClient.ensureQueryData<NotificationDnd>(notificationDndQueryOptions).catch(() => undefined),
        ])
        return hushed(crew, remoteItems(crew, body), dnd)
      },
      staleTime: REMOTE_INBOX_MS,
      refetchInterval: (query: { state: { status: string; error: unknown } }) =>
        query.state.status === 'error' && !isCrewInboxPollRoutine(query.state.error) ? false as const : REMOTE_INBOX_MS,
      refetchIntervalInBackground: true,
      refetchOnWindowFocus: true,
      retry: false,
    })),
    combine,
  })
  const hidden = useSyncExternalStore(readSettled, () => settled)
  const items = useMemo(() => hidden.size ? listed.filter(item => !hidden.has(item.id)) : listed, [listed, hidden])

  // Forgotten once its crew no longer lists it, so the same chat's next wait is seen.
  useEffect(() => {
    if (!hidden.size) return
    const live = new Set(listed.map(item => item.id))
    const kept = [...hidden].filter(id => live.has(id))
    if (kept.length !== hidden.size) writeSettled(new Set(kept))
  }, [listed, hidden])

  // One that Do Not Disturb or a mute silenced, here or on its crew, is listed under Show muted.
  const waiting = items.filter(item => !item.remote.silenced).length
  const dispatch = useAppDispatch()
  useEffect(() => { dispatch(setRemoteWaiting(waiting)) }, [dispatch, waiting])
  useEffect(() => () => { dispatch(setRemoteWaiting(0)) }, [dispatch])

  useAnnounceRemote(crews, items)
  return { items, gaps }
}

/** The sound and, with this window out of sight, the desktop notification of a wait that
 *  began on a crew. A crew's open pane announces its own, so nothing is said twice. */
function useAnnounceRemote(crews: readonly RemoteCrew[], items: readonly RemoteInboxItem[]) {
  const queryClient = useQueryClient()
  const store = useAppStore()
  useEffect(() => {
    const fresh: RemoteInboxItem[] = []
    for (const crew of crews) {
      // Not read yet: what its first read lists was waiting already.
      if (!queryClient.getQueryData([...remoteInboxKey(crew.id), crew.name])) continue
      const own = items.filter(item => item.crew.id === crew.id)
      const before = heard.get(crew.id)
      heard.set(crew.id, new Set(own.map(item => item.id)))
      if (before && !store.getState().instances?.ready?.[crew.id]) fresh.push(...own.filter(item => !before.has(item.id) && !item.remote.silenced))
    }
    if (!fresh.length) return
    dispatchMcNotification(APPROVAL_KIND)
    if (!nativeNotificationPermitted() || !isWindowAway()) return
    for (const item of fresh) {
      // An app's note names its app, so its words cannot pose as Kiro Crew's or the crew's.
      const app = item.remote.note ? crewApiAppOf(item.remote.note) : ''
      const title = item.remote.title || i18nT('components.notifications.notificationInbox.waiting_title')
      postNativeNotification(item.crew.name, {
        body: app ? [i18nT('components.notifications.notificationCard.from_app', { name: app }), title].join('\n') : title,
        silent: true,
        tag: `kirocrew-crew-inbox:${item.id}`,
      })
    }
  }, [crews, items, queryClient, store])
}

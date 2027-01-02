import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from 'react'
import { refetchWhileFailed } from '../../api/queryClient'
import { shallowEqual } from 'react-redux'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { useAppDispatch, useAppSelector, useAppStore } from '../../store'
import { ackNotification, ackNotificationByTs, approvalMarks, clearNotifications, deleteNotification, DISMISS_BATCH, dismissInboxItems, isJobResult, isOneShotNote, refetchFullRing, restoreHeldPriorities, rowPhase } from '../../store/notificationsSlice'
import { useSmartNotification } from '../../utils/smartNotification'
import { useGuidePredicate } from '../../guide/guidePredicates'
import useHeldWindow from '../../hooks/useHeldWindow'
import { useWindowFocusRefetch } from '../../hooks/useWindowFocusRefetch'
import { MOVE_UNDO_MS } from '../MoveUndoBar'
import { registerModuleStateReset } from '../../lib/moduleStateReset'
import { noDrafts, useCommandCenter, type CommandCenterDrafts, type DraftState } from '../../pages/chat/command-center/useCommandCenter'
import type { ChatSlot, Notification } from '../../types'
import { buildInboxItems, type InboxItem } from './notificationInboxModel'
import { dismissedNotes, dismissIdsFor, joinInboxExtras, waitKey, waitNames } from './inboxBriefModel'
import { inboxWire } from './remoteInboxWire'
import { mergeRemote, remoteRemovable, remoteWaitNames, type RemoteCrew, type RemoteInboxItem } from './remoteInboxModel'
import type { KindMuted } from './MuteKindButton'
import { remoteInboxKey, settleRemote, useRemoteInbox } from './useRemoteInbox'

/** Take one crew's waits off its own list. The ones it had no room to remember stay. */
async function dismissWaits(crew: RemoteCrew, waits: readonly RemoteInboxItem[]): Promise<{ full: boolean }> {
  // A roll-up is off once all its requests are; any other wait by its own id.
  const own = ({ remote }: RemoteInboxItem) => remote.crewCount === undefined ? [remote.dismissId] : remote.dismissIds
  const ids = waits.flatMap(item => item.remote.dismissIds)
  const taken = new Set<unknown>()
  for (let at = 0; at < ids.length; at += DISMISS_BATCH) {
    const batch = ids.slice(at, at + DISMISS_BATCH)
    const { dismissed } = await inboxWire(crew).post('api/notifications/inbox/dismiss', { ids: batch }) as { dismissed?: unknown }
    for (const id of Array.isArray(dismissed) ? dismissed : batch) taken.add(id)
    settleRemote(waits.filter(item => own(item).every(id => taken.has(id))).flatMap(remoteWaitNames))
    const sent = new Set(batch)
    if (waits.some(item => own(item).some(id => sent.has(id) && !taken.has(id)))) return { full: true }
  }
  return { full: false }
}

/** Take other crews' items off each crew's own list, without answering them. */
async function dismissRemote(items: readonly RemoteInboxItem[]): Promise<{ full: boolean }> {
  const byCrew = new Map<string, RemoteInboxItem[]>()
  for (const item of items) byCrew.set(item.crew.id, [...byCrew.get(item.crew.id) ?? [], item])
  const done = await Promise.allSettled([...byCrew.values()].flatMap(own => {
    const { crew } = own[0]
    const notes = own.filter(item => item.remote.note)
    return [
      dismissWaits(crew, own.filter(item => item.remote.what !== 'note')),
      ...notes.map(item => inboxWire(crew).del('api/notifications', { ts: item.remote.note!.ts }).then(() => { settleRemote([item.id]); return { full: false } })),
    ]
  }))
  const failed = done.find(result => result.status === 'rejected')
  if (failed) throw (failed as PromiseRejectedResult).reason
  return { full: done.some(result => result.status === 'fulfilled' && result.value.full) }
}

/** One removal: the rows it hides, and what the gateway is told, both as they were at the press. */
interface Removal { id: number; hides: ReadonlySet<string>; ids: string[]; notes: string[]; remote: RemoteInboxItem[]; chats: boolean }

/** What a removal hides with *item*: the ids of the wait it shows, so the next wait in the same
 *  chat is listed, and a note by its row. */
const hiddenBy = (item: InboxItem, slotByKey: ReadonlyMap<string, ChatSlot>): string[] =>
  [...waitNames(item, slotByKey), ...dismissIdsFor(item, slotByKey)]

/** The list without the items *removals* hide. */
const without = <T extends InboxItem>(items: readonly T[], removals: readonly Removal[], slotByKey: ReadonlyMap<string, ChatSlot>): readonly T[] =>
  removals.length ? items.filter(item => !removals.some(r => waitNames(item, slotByKey).every(name => r.hides.has(name)))) : items

/**
 * The bell's inbox: the list (`buildInboxItems`) and what its rows need from the
 * Command Center to answer in place. Mounted once per bell, for as long as the
 * top bar is, so the badge and the sheet read one list; `attentionOnly` keeps the
 * Command Center to its two decision reads (pending questions and approvals,
 * the second shared with the rail's own read) and the slot list, and
 * `botSessions` lists each waiting session of a Bot as its own item.
 */
export function useNotificationInbox(drafts?: CommandCenterDrafts) {
  const cc = useCommandCenter(null, true, 'fleet', { attentionOnly: true, botSessions: true, drafts })
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const notes = useAppSelector(s => s.notifications.items)
  const marks = useAppSelector(s => approvalMarks(s.notifications), shallowEqual)
  const slots = useAppSelector(s => s.dashboard.slots)
  const dismissed = useAppSelector(s => s.notifications.inboxDismissed)
  const unsettled = useAppSelector(s => s.notifications.inboxDismissedPending === true)
  // A note folded into a live item is never read here when that item leaves:
  // leaving the list (the chat closed, ran on, or the connection dropped) is
  // not an answer. The gateway settles the stored note where the answer lands
  // (the person's reply or chosen option in that chat, or a newer reply from
  // the Bot), and its ack frame reaches every device.
  const listed = useMemo(() => unsettled ? [] : buildInboxItems({ attention: cc.attention, notes, marks, slots, dismissed }), [cc.attention, notes, marks, slots, dismissed, unsettled])
  // A removal hides its rows at once. The last one can be taken back until it is sent, and a
  // sent one stays hidden until the store has the gateway's answer.
  const [undoable, setUndoable] = useState<Removal | null>(null)
  const [sending, setSending] = useState<readonly Removal[]>([])
  // Each item's brief and chat context, from the gateway's own list. Read again
  // whenever the live list's membership changes, which the frames that refresh
  // the list already cause; a failed or slow read only leaves the rows without
  // it, so it is retried quietly and draws no notice of its own.
  // Keyed by each wait's own identity (`waitKey`), and each read says which waits it
  // was made for: while the next read loads, a wait the last one did not cover gets
  // nothing from it, so a new wait in a chat never shows the one before it.
  const slotByKey = useMemo(() => new Map(slots.map(s => [s.key, s])), [slots])
  const off = useMemo(() => undoable ? [...sending, undoable] : sending, [sending, undoable])
  const items = useMemo(() => without(listed, off, slotByKey), [listed, off, slotByKey])
  const keys = useMemo(() => new Map(items.map(item => [item.id, waitKey(item, slotByKey)])), [items, slotByKey])
  const idsKey = [...keys.values()].join('\n')
  // A brief carries the chat's summary intent only while session summaries are on, so a
  // change of that setting, from any tab, is another read and drops the last one. Unread
  // is a state of its own (`null`): a brief read then may carry an intent, so it never
  // stands in for one read with summaries off.
  const { data: config, isPending: configPending } = useQuery({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig() })
  const summaries = config ? (config as { session_summary?: { enabled?: boolean } }).session_summary?.enabled === true : null
  // Each listed note's read mark: a note marked unread is listed here before the gateway
  // has saved it, so the list is read again when that write is confirmed.
  const noteStamps = useAppSelector(s => items.map(i => (i.kind === 'note' ? s.notifications.ackSeqByTs?.[i.note.ts] ?? '' : '')).join('\n'))
  const extrasRead = useQuery({
    queryKey: ['notifications', 'inbox', idsKey, summaries, noteStamps],
    queryFn: async () => {
      const read = await api.notificationInbox()
      // The gateway has not read the setting's new value yet: its empty list says nothing
      // about these items, so it is asked again like any read that failed.
      if (read.enabled === false) throw new Error('Smart notification is still off at the gateway')
      return { ...read, readFor: idsKey }
    },
    enabled: items.length > 0 && !configPending,
    placeholderData: (previous, query) => query?.queryKey[3] === summaries ? previous : undefined,
    staleTime: Infinity,
    // Another bell (the setting turned on again, a phone's chat page) did not see what
    // happened while none was mounted, so it reads again over what the last one kept.
    refetchOnMount: 'always',
    // Another window may have changed what this one was told nothing of, such as the hosts a
    // reply's links may open.
    refetchOnWindowFocus: 'always',
    // A read that failed is retried on its own until it lands (a refusal is not), so a
    // gateway that recovers gives each card its brief and its buttons again.
    refetchInterval: refetchWhileFailed,
  })
  useWindowFocusRefetch(extrasRead.refetch, items.length > 0 && !configPending)
  // An item keyed by its own id keeps that key while its chat goes on, and a note can be
  // sent before its turn's reply is written: so the list is read again when a turn of its
  // chat ends, or when that chat is opened again. Invalidated rather than keyed, so a read that fails keeps the last one. An
  // item keyed by its chat's activity is another wait then, and is read again as one.
  const queryClient = useQueryClient()
  const settledChats = useRef(new Map<string, string | null>())
  useEffect(() => {
    const before = settledChats.current
    const now = new Map<string, string | null>()
    let ended = false
    for (const item of items) {
      if (!item.slot || keys.get(item.id) !== item.id) continue
      const chat = slotByKey.get(item.slot)
      const was = before.get(item.slot)
      // While a turn runs the last one's stamp stands: null when none has ended since. A
      // chat that is not open has none.
      const at = chat?.running ? was ?? null : chat?.last_activity_ts || chat?.last_turn_ts || ''
      now.set(item.slot, at)
      if (was !== undefined && at !== was) ended = true
    }
    settledChats.current = now
    if (ended) void queryClient.invalidateQueries({ queryKey: ['notifications', 'inbox'] })
  }, [items, keys, slotByKey, queryClient])
  const extras = useMemo(() => {
    const read = new Set((extrasRead.data?.readFor ?? '').split('\n'))
    return joinInboxExtras(items.filter(item => read.has(keys.get(item.id) ?? '')), extrasRead.data?.items, slotByKey)
  }, [items, keys, extrasRead.data, slotByKey])
  // Take a note off the list: a one-time job's is removed (it is not run again, so there
  // is nothing to keep), every other note is marked read. A recurring job's result is
  // acknowledged with its job first, so later runs do not repeat it; a job that is gone
  // has no later run to tell. A refused or lost one is
  // kept here, at the bell, not in the card: the card leaves with the optimistic read,
  // and the note it restores must say why.
  // The item last answered at this bell. The list moves on to the next item only when
  // the open one left for that reason: one settled elsewhere closes its card, so the
  // person never finds another request under a press meant for the last.
  const answered = useRef<string | null>(null)
  const markAnswered = useCallback((id: string) => { answered.current = id }, [])
  // An answer that did not land settles nothing here: whatever takes the item off the
  // list later is not this press, so no other item opens for it.
  const answerFailed = useCallback((id: string) => { if (answered.current === id) answered.current = null }, [])
  // Read once, as the item leaves: the same item listed again later was not answered yet.
  // An approval row the gateway refused leaves as the refusal lands, before its card hears
  // of it, and that press decided nothing either.
  const wasAnswered = useCallback((id: string) => {
    if (answered.current !== id) return false
    answered.current = null
    return !notes.some(n => `approval-row:${n.ts}` === id && rowPhase(marks, n.ts).phase === 'retired')
  }, [notes, marks])
  // The last kind of note muted from a card. Its card leaves with the note, so the list says it.
  const [kindMuted, setKindMuted] = useState<KindMuted | null>(null)
  const [settleFailed, setSettleFailed] = useState<Record<string, true>>({})
  const settleNote = useCallback((n: Notification, id: string) => {
    const { ts } = n
    // A notice this tab made itself has no stored copy to mark: it is read here, and the
    // Notifications page keeps what it says.
    if (n._local) { dispatch(ackNotificationByTs(ts)); return }
    setSettleFailed(prev => { if (!prev[ts]) return prev; const next = { ...prev }; delete next[ts]; return next })
    const failed = () => {
      answerFailed(id)
      setSettleFailed(prev => ({ ...prev, [ts]: true }))
    }
    const settle = () => void (isOneShotNote(n) ? dispatch(deleteNotification(ts)) : dispatch(ackNotification(ts))).then(result => {
      if (result.meta.requestStatus === 'rejected') failed()
    })
    if (!isJobResult(n)) { settle(); return }
    // The job's own acknowledgement also marks the note read, so only a job that is gone
    // leaves that to do. The frame that says so may come first, and a Mark unread made
    // elsewhere after it: then this answer is the older news.
    const changes = () => store.getState().notifications.ackSeqByTs?.[ts]
    const before = changes()
    void api.ackCron(n.job_id!, (n.body || '').slice(0, 200), ts).then(res => {
      const gone = res?.code === 'job_not_found'
      if (res?.ok !== true && !gone) failed()
      else if (changes() !== before) return
      else if (gone) settle()
      else dispatch(ackNotificationByTs(ts))
    }, failed)
  }, [dispatch, store, answerFailed])
  // Take items off the list without answering them, here and on every other device: the
  // agents still wait, each in its chat. The notes they stand for are deleted.
  const [dismissFailed, setDismissFailed] = useState<false | 'failed' | 'full'>(false)
  const send = useCallback(async (removal: Removal, leaving = false) => {
    setSending(prev => [...prev, removal])
    const remote = removal.remote.length ? dismissRemote(removal.remote).then(({ full }) => { if (full) setDismissFailed('full') }, () => setDismissFailed('failed')).then(() => {
      for (const crewId of new Set(removal.remote.map(item => item.crew.id))) void queryClient.invalidateQueries({ queryKey: remoteInboxKey(crewId) })
    }) : null
    try {
      // The notes first: a note left behind by a failed clear would have no row to retry from
      // once its wait is off the list, while a wait left behind keeps its own.
      const notes = removal.notes.length ? dispatch(clearNotifications({ listed: removal.notes, only: true })).unwrap() : null
      // A page that goes away runs nothing after this, so there both leave at once.
      if (!leaving) await notes
      notes?.catch(() => {}) // read below; the wait's own failure may come first
      if (removal.ids.length && (await dispatch(dismissInboxItems(removal.ids)).unwrap()).full) setDismissFailed('full')
      await notes
    } catch {
      setDismissFailed('failed')
    } finally {
      await remote
      setSending(prev => prev.filter(r => r !== removal))
    }
  }, [dispatch, queryClient])
  // The removal that can still be taken back. Whoever takes it out of here sends it or drops it,
  // so it is sent at most once: the clock, the next removal, or the bell or the page going away.
  const held = useRef<Removal | null>(null)
  const removals = useRef(0)
  const hold = useCallback((next: Removal | null) => {
    const last = held.current
    held.current = next
    setUndoable(next)
    return last
  }, [])
  const flush = useCallback((next: Removal | null = null, leaving = false) => {
    const last = hold(next)
    if (last) void send(last, leaving)
  }, [hold, send])
  const dismiss = useCallback((gone: readonly InboxItem[]) => {
    setDismissFailed(false)
    flush({
      id: ++removals.current,
      hides: new Set(gone.flatMap(item => hiddenBy(item, slotByKey))),
      ids: gone.flatMap(item => dismissIdsFor(item, slotByKey)),
      notes: gone.flatMap(dismissedNotes),
      remote: gone.filter((item): item is RemoteInboxItem => item.kind === 'remote' && remoteRemovable(item)),
      chats: gone.some(item => item.kind === 'remote' ? item.remote.what !== 'note' : item.kind !== 'note'),
    })
  }, [flush, slotByKey])
  const undoDismiss = useCallback(() => { hold(null) }, [hold])
  // The product's one undo clock, stopped while the pointer or the focus is on the offer.
  const [undoHeld, setUndoHeld] = useState(false)
  const undoWindow = useHeldWindow(undoable, MOVE_UNDO_MS, undoHeld, () => flush())
  useEffect(() => {
    const leave = () => flush(null, true)
    window.addEventListener('pagehide', leave)
    return () => { window.removeEventListener('pagehide', leave); flush() }
  }, [flush])
  // The other crews' waits join the list last: every read above is of this gateway's own.
  const remote = useRemoteInbox()
  const all = useMemo(() => mergeRemote<InboxItem>(items, without(remote.items, off, slotByKey)), [items, remote.items, off, slotByKey])
  return {
    items: all,
    /** The connected crews whose waits are not in the list, and why. */
    crewGaps: remote.gaps,
    dismiss,
    /** The last removal, while it can be taken back: whether a chat still waits behind it. */
    undoable,
    undoDismiss,
    undoWindow,
    onUndoHold: setUndoHeld,
    dismissFailed,
    // Each item's `waitKey`: the card is keyed on it, so the next wait in a chat
    // opens a new card rather than the last one's.
    keys,
    extras,
    // The brief read failed with nothing kept from before: each card says so and
    // its answer still works.
    extrasFailed: extrasRead.isError && !extrasRead.data,
    settleNote,
    settleFailed,
    kindMuted,
    setKindMuted,
    markAnswered,
    answerFailed,
    wasAnswered,
    loading: cc.loading || unsettled,
    stale: cc.stale,
    onQuestionDraftChange: cc.onQuestionDraftChange,
    onQuestionSend: cc.onQuestionSend,
    questionDraft: cc.questionDraft,
    questionSending: cc.questionSending,
    restoredQuestionNotices: cc.restoredQuestionNotices,
    dismissRestoredQuestionNotice: cc.dismissRestoredQuestionNotice,
  }
}

export type NotificationInboxData = ReturnType<typeof useNotificationInbox>

let published: NotificationInboxData | null = null
const inboxReaders = new Set<() => void>()
function publishInbox(inbox: NotificationInboxData | null) {
  published = inbox
  for (const read of inboxReaders) read()
}
const readInbox = (onChange: () => void) => { inboxReaders.add(onChange); return () => { inboxReaders.delete(onChange) } }

/** The bell's inbox for a surface outside the bell; null while no bell is mounted with
 *  Smart notification on. */
export const useBellInbox = (): NotificationInboxData | null => useSyncExternalStore(readInbox, () => published)

function InboxSource({ drafts, children }: { drafts: CommandCenterDrafts; children: (inbox: NotificationInboxData) => ReactNode }) {
  const inbox = useNotificationInbox(drafts)
  // The Notifications page draws this same list, so the two never differ and an unsent
  // answer that is handed back to its chat is handed back once.
  const mine = useRef(inbox)
  useLayoutEffect(() => { mine.current = inbox; publishInbox(inbox) }, [inbox])
  // Another bell may have mounted before this one left: its list stays.
  useLayoutEffect(() => () => { if (published === mine.current) publishInbox(null) }, [])
  return <>{children(inbox)}</>
}

/** The bell's unsent answers, held outside any one bell: on a phone the chat page draws its
 *  own bell in the top bar, so going to a chat or back mounts another one, and an answer
 *  sent from the first settles in the second. */
let bellDrafts = noDrafts(null, 'fleet')
const draftReaders = new Set<() => void>()
const setBellDrafts: CommandCenterDrafts[1] = change => {
  bellDrafts = typeof change === 'function' ? change(bellDrafts) : change
  for (const read of draftReaders) read()
}
const readDrafts = (onChange: () => void) => { draftReaders.add(onChange); return () => { draftReaders.delete(onChange) } }
const currentDrafts = (): DraftState => bellDrafts
registerModuleStateReset(() => { bellDrafts = noDrafts(null, 'fleet') })

/** Hands its child the inbox while Smart notification is on, and
 *  null otherwise. Off, the inbox's reads and subscriptions are not mounted at all; an
 *  answer typed but not sent is kept here, so it is still there when it is on again. */
export function WithNotificationInbox({ children }: { children: (inbox: NotificationInboxData | null) => ReactNode }) {
  const on = useSmartNotification()
  const held = useSyncExternalStore(readDrafts, currentDrafts)
  const drafts = useMemo<CommandCenterDrafts>(() => [held, setBellDrafts], [held])
  // The sheet draws the inbox list only while it is on: the guide's step to it reads this.
  useGuidePredicate('smart_notification_on', on)
  // Off, a note held while it was on is read with its own priority again. Turned on, the
  // ring is read again: off, this tab's own approval rows took seats of stored notes.
  const dispatch = useAppDispatch()
  const wasOn = useRef(on)
  useEffect(() => {
    if (!on) dispatch(restoreHeldPriorities())
    else if (!wasOn.current) dispatch(refetchFullRing(true))
    wasOn.current = on
  }, [on, dispatch])
  return on ? <InboxSource drafts={drafts}>{children}</InboxSource> : <>{children(null)}</>
}

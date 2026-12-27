/**
 * Bot messaging in the UI: whether it is on, React Query reads over
 * `botMessagingApi`, the actions, and the view state (which channel is open).
 *
 * It is on with the `bot_messaging` Feature Preview (`PREVIEW_BOT_MESSAGING`, kept by the
 * gateway as `dashboard.feature_previews.bot_messaging`). Off, nothing of it shows: no Channels section in the
 * Bot list and no request to its routes. Channels sit in the Bot list on
 * /members above the Bots, Slack style; a channel opens over the main chat column.
 */
import { createContext, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { registerDraftKey } from '../../../lib/paneDraftMirror'
import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'

import { ApiError } from '../../../api/apiError'
import { refreshDashboardReads } from '../../../api/dashboardRefresh'
import { useHeldReadError } from '../../../utils/queryReadFailed'
import { useViewerIsNotOwner } from '../../../hooks/sharedCrew/useSharedCrew'
import { usePreviewFlag } from '../../../hooks/usePreviewFlag'
import { PREVIEW_BOT_MESSAGING } from '../../../utils/previewFlags'
import { TIMELINE_PAGE, botMessagingApi, type Conversation, type ListenMode, type Msg, type NewChannel } from './botMessagingApi'

/** Whether bot messaging shows: its one Feature Preview on, and only
 *  once this tab is known to be the machine owner's. Its routes refuse a Shared
 *  Crew teammate (`owner_only`), so it stays off while that check is out or failed. */
export function useBotMessagingOn(): boolean {
  const on = usePreviewFlag(PREVIEW_BOT_MESSAGING)
  const { owner } = useViewerIsNotOwner()
  return on && owner
}

/** Whether a Bot's page shows its home channel: the same Feature Preview, for
 *  everyone who can open the Bot today (the owner and Shared Crew teammates).
 *  The reads below take this gate: the home routes admit teammates, while the
 *  channel list and its controls stay behind `useBotMessagingOn`. */
export function useBotHomeOn(): boolean {
  return usePreviewFlag(PREVIEW_BOT_MESSAGING)
}

// ── Reads ────────────────────────────────────────────────────────────────

const KEY = ['botMessaging'] as const
const HOME_KEY = ['botMessagingHome'] as const
const keys = {
  users: [...KEY, 'users'] as const,
  conversations: [...KEY, 'conversations'] as const,
  messages: (id: string) => [...KEY, 'messages', id] as const,
  // Outside KEY: opening a home channel is a PUT (made on first use, its caller
  // joined), so the live refresh of KEY never repeats it.
  home: (bot: string) => [...HOME_KEY, bot] as const,
  status: [...KEY, 'status'] as const,
}

/** The gateway's words while no bot messaging runs and none will until a
 *  restart (`channel_host.bot_messaging.not_running_message`). */
export const NOT_RUNNING = 'bot messaging is not running; restart applies it'

/** Whether *error* says no bot messaging runs until a restart: a steady state. */
export function isBotMessagingNotRunning(error: unknown): boolean {
  return error instanceof Error && error.message === NOT_RUNNING
}

/** For the people and channel reads: a new observer (the switcher opening) does not
 *  re-read a failed list on mount, so a notice already shown stays up; the poll
 *  re-reads it. Spread into every observer of these keys: one without it would
 *  re-read for all of them. */
const KNOWN_FAILURE = { retryOnMount: false } as const

/** The one live subscription per query client, and how many mounted hooks hold it:
 *  each tick re-reads every open read already, so a second subscription would only
 *  read the same pages again. */
const liveSubscriptions = new WeakMap<QueryClient, { holders: number; stop: () => void }>()

/** Any change the API reports refetches what is on screen. */
function useLive() {
  const qc = useQueryClient()
  const on = useBotHomeOn()
  useEffect(() => {
    if (!on) return undefined
    const held = liveSubscriptions.get(qc)
    if (held) {
      held.holders += 1
    } else {
      liveSubscriptions.set(qc, { holders: 1, stop: subscribeLive(qc) })
    }
    return () => {
      const live = liveSubscriptions.get(qc)
      if (!live) return
      live.holders -= 1
      if (live.holders > 0) return
      liveSubscriptions.delete(qc)
      live.stop()
    }
  }, [qc, on])
}

function subscribeLive(qc: QueryClient): () => void {
  const lists = [keys.users, keys.conversations]
  const isList = (k: readonly unknown[]) => lists.some(l => l.length === k.length && l.every((part, i) => part === k[i]))
  return botMessagingApi.subscribe(() => {
    // While the people or channel read is still out, the lists are left alone, not
    // owed a follow-up: one started the moment a slow failure lands would clear its
    // error before any notice saw it, and the next tick reads them again. Every
    // other read (a channel's messages, the status) still refreshes on this tick.
    // shortcut: a people or channel read that never answers keeps the lists from
    // re-reading until it does; bound the reads with lib/withDeadline if a hung
    // gateway read shows up.
    if (lists.some(k => qc.getQueryState(k)?.fetchStatus === 'fetching')) {
      for (const q of qc.getQueryCache().findAll({ queryKey: KEY })) {
        if (!isList(q.queryKey)) refreshDashboardReads(qc, q.queryKey)
      }
      return
    }
    // refreshDashboardReads, not invalidateQueries: a read slower than the poll is
    // left to finish (and followed by one more), never cancelled tick after tick.
    refreshDashboardReads(qc, KEY)
  })
}

export function useBotMessagingUsers() {
  const { t } = useTranslation()
  const on = useBotHomeOn()
  const query = useQuery({ ...KNOWN_FAILURE, queryKey: keys.users, queryFn: () => botMessagingApi.listUsers(), enabled: on, staleTime: Infinity })
  const error = useHeldReadError(query).error as Error | null
  const { data } = query
  const users = data?.users ?? {}
  return {
    me: data?.me ?? '',
    users,
    /** Whether a list has been read; until then `users` is empty. A failed
     *  refresh keeps the list it had. */
    loaded: query.data !== undefined,
    /** The last failed read's error, kept between reads, or null. */
    error,
    // An empty name is the owner's on a host named only by its machine: shown as
    // "You" in the reader's language, never the server's English.
    name: (id: string) => users[id]?.name || (id === data?.me ? t('pages.botMessaging.owner_you') : id),
    isBot: (id: string) => users[id]?.kind === 'bot',
  }
}

export function useConversations(): Conversation[] {
  useLive()
  const on = useBotHomeOn()
  const { data } = useQuery({ ...KNOWN_FAILURE, queryKey: keys.conversations, queryFn: () => botMessagingApi.listConversations(), enabled: on })
  return data ?? []
}

export interface BotHome {
  id: string | null
  pending: boolean
  /** This gateway has no home channels (the route answers 404): the page keeps
   *  the Bot's chat. */
  unsupported: boolean
  /** Any other failed open (the server still starting): the page says so and
   *  offers `retry`, rather than send the reader to the Bot's own chat. */
  error: Error | null
  retry: () => void
}

/** Bot *bot*'s home channel (opened on first ask), or the read's state while it
 *  is out or failed. A channel once opened stays: a later failed read never
 *  swaps the page away from it. */
export function useBotHome(bot: string): BotHome {
  const on = useBotHomeOn()
  const q = useQuery({ queryKey: keys.home(bot), queryFn: () => botMessagingApi.openHome(bot), enabled: on && !!bot, staleTime: Infinity, retry: false })
  const failed = on && !!bot && q.isError && !q.data
  // No home channel can open until a restart: a gateway without the route
  // (404), or bot messaging not running (a preview turned on since the
  // start). Either keeps the Bot's chat, as with the
  // preview off; only a failure that can pass (still starting) offers Retry.
  const unsupported = failed && q.error instanceof ApiError && (q.error.status === 404 || isBotMessagingNotRunning(q.error))
  return {
    id: on && bot ? q.data?.id ?? null : null,
    // The first open only: a retry after a failure keeps the chat on screen.
    pending: on && !!bot && q.isPending && q.errorUpdateCount === 0,
    unsupported,
    error: failed && !unsupported ? q.error : null,
    retry: () => { void q.refetch() },
  }
}

/** Unread per Bot slug in its home channel, for the roster rows; null while
 *  home channels are off. A Bot with no home channel yet is not in it. */
export function useBotHomeUnreads(): Readonly<Record<string, number>> | null {
  const on = useBotHomeOn()
  const conversations = useConversations()
  return useMemo(
    () => (on ? Object.fromEntries(conversations.filter(c => c.homeOf).map(c => [c.homeOf as string, c.unread])) : null),
    [on, conversations],
  )
}


export function useConversation(id: string | null): Conversation | undefined {
  const listed = useConversations().find(c => c.id === id)
  // A home channel not in the list yet (its first list read is out or failed)
  // is the row its open returned, so its stream and the list's error notice show.
  const opened = useQueryClient().getQueriesData<Conversation>({ queryKey: HOME_KEY }).map(([, c]) => c).find(c => c?.id === id)
  return listed ?? opened
}

export function useMessages(id: string) {
  useLive()
  const on = useBotHomeOn()
  return useQuery({ queryKey: keys.messages(id), queryFn: () => botMessagingApi.listMessages(id, undefined, TIMELINE_PAGE), enabled: on })
}

/** The error of the last failed read of the people and Bots, the channel list,
 *  or channel *id*'s messages, or null. Its message is the gateway's reason
 *  (a failed start), which the notices show. */
export function useBotMessagingReadError(id: string | null): Error | null {
  const on = useBotHomeOn()
  const users = useQuery({ ...KNOWN_FAILURE, queryKey: keys.users, queryFn: () => botMessagingApi.listUsers(), enabled: on, staleTime: Infinity })
  const conversations = useQuery({ ...KNOWN_FAILURE, queryKey: keys.conversations, queryFn: () => botMessagingApi.listConversations(), enabled: on })
  const messages = useQuery({ queryKey: keys.messages(id ?? ''), queryFn: () => botMessagingApi.listMessages(id ?? '', undefined, TIMELINE_PAGE), enabled: on && !!id })
  // Held through each poll's re-read: a read with no data clears its error while
  // it runs, which would unmount the notice until the read failed again.
  const usersError = useHeldReadError(users).error as Error | null
  const conversationsError = useHeldReadError(conversations).error as Error | null
  const messagesError = useHeldReadError(messages).error as Error | null
  return usersError ?? conversationsError ?? (id ? messagesError : null) ?? null
}

interface OlderPages {
  ch: string
  /** Every row held since the timeline started (its first latest page, pages
   *  above it, and each latest page since), oldest first: the latest page's rows
   *  are kept as it moves on, so new posts never take a row away or open a gap
   *  between it and the pages above. */
  rows: Msg[]
  /** Whether a page has been held; `more` is then whether one may be left above. */
  fetched: boolean
  more: boolean
  loading: boolean
  failed: boolean
}

const fresh = (ch: string): OlderPages => ({ ch, rows: [], fetched: false, more: true, loading: false, failed: false })

/** The timeline started over on *latest*, which is held at once (a row on screen
 *  stays there). A read still out keeps `loading` until it answers (and is then
 *  dropped: the row it was asked above is gone), so nothing asks again before then. */
const restart = (p: OlderPages, latest: Msg[]): OlderPages => ({
  ch: p.ch, rows: latest, fetched: true, more: mayHaveOlder(latest), loading: p.loading, failed: false,
})

/** Rows of *a* and *b*, each once (*b*'s copy wins: it is the newer read), oldest first. */
function union(a: Msg[], b: Msg[]): Msg[] {
  const byId = new Map<number, Msg>()
  for (const m of [...a, ...b]) byId.set(m.id, m)
  return [...byId.values()].sort((x, y) => x.id - y.id)
}

/** Whether *page* (oldest first) can have rows above it: a full page may, and a page
 *  that opens on the channel's creation is the start of its history. */
function mayHaveOlder(page: Msg[]): boolean {
  return page.length >= TIMELINE_PAGE && page[0]?.event?.type !== 'channel.created'
}

/** Channel *channelId*'s timeline: the latest page and the pages above it loaded on
 *  request (scrolling up, or "Show older"), each row once, oldest first.
 *  `hasOlder` while a read may still find more above. Everything is this
 *  channel's own: an answer that comes after a switch is dropped, and a refresh
 *  that skips past the held rows (more than a page arrived at once) starts over
 *  from that latest page, dropping any older page still out, never leaving a gap
 *  the read mark could cross.
 *  shortcut: rows that left the latest page are not re-read, so an edit, or another
 *  person's reaction, on one shows once the channel is reopened (the reader's own
 *  reactions show at once, `reacted`); poll them too if that matters. */
export function useTimeline(channelId: string, latest: Msg[] | undefined) {
  const [state, setState] = useState<OlderPages>(() => fresh(channelId))
  const mine = state.ch === channelId ? state : fresh(channelId)
  // The latest page as it is now, for an older page that answers after a refresh.
  const latestNow = useRef(latest)
  latestNow.current = latest
  useEffect(() => {
    if (!latest || latest.length === 0) return
    setState(p => {
      // The first latest page is held as it is read: a poll that moves the page
      // on must not take away the row at its top while the reader is on it.
      if (p.ch !== channelId) return { ...fresh(channelId), rows: latest, fetched: true, more: mayHaveOlder(latest) }
      if (!p.fetched) return { ...p, rows: latest, fetched: true, more: mayHaveOlder(latest) }
      const newest = p.rows.length ? p.rows[p.rows.length - 1].id : 0
      // The new latest page starts past every row held: rows in between were
      // never read, so the pages above no longer join it.
      if (latest[0].id > newest) return restart(p, latest)
      // The refreshed copies replace the held ones (an edit or a reaction since),
      // so a row that later leaves the latest page keeps what was last read.
      const rows = union(p.rows, latest)
      const same = rows.length === p.rows.length && rows.every((r, i) => r === p.rows[i] || JSON.stringify(r) === JSON.stringify(p.rows[i]))
      return same ? p : { ...p, rows }
    })
  }, [channelId, latest])
  const rows = useMemo(() => union(mine.rows, latest ?? []), [mine.rows, latest])
  const hasOlder = mine.fetched ? mine.more : mayHaveOlder(latest ?? [])
  // A ref, not `mine.loading`: a burst of scroll events lands before the render
  // that would show the read out, and each would ask for the same page again.
  const inFlight = useRef<string | null>(null)
  const loadOlder = async () => {
    const oldest = rows[0]
    if (!oldest || inFlight.current === channelId) return
    inFlight.current = channelId
    // The state is this channel's from here: another channel's late answer is dropped.
    setState(p => ({ ...(p.ch === channelId ? p : fresh(channelId)), loading: true, failed: false }))
    // An answer joins only above the row it was asked above, still the oldest
    // held: after another channel or a start over it would join across a gap, so
    // it only ends the wait.
    const stale = (p: OlderPages) => p.ch !== channelId || union(p.rows, latestNow.current ?? [])[0]?.id !== oldest.id
    try {
      const page = await botMessagingApi.listMessages(channelId, oldest.id, TIMELINE_PAGE)
      setState(p => {
        if (p.ch !== channelId) return p
        if (stale(p)) return { ...p, loading: false }
        // Joined to the rows held when it was asked for, then to the latest page as
        // it is now: a refresh that moved past them while it was out leaves a gap,
        // so it starts over from that page rather than show the rows around it.
        // The held copies win over the page captured at the ask (an edit shown
        // since), and the latest page as it is now wins over both.
        const held = union(page, union(latest ?? [], p.rows))
        const now = latestNow.current ?? []
        if (now.length > 0 && held.length > 0 && now[0].id > held[held.length - 1].id) return restart({ ...p, loading: false }, now)
        return { ...p, rows: union(held, now), fetched: true, more: mayHaveOlder(page), loading: false }
      })
    } catch {
      setState(p => (p.ch !== channelId ? p : stale(p) ? { ...p, loading: false } : { ...p, loading: false, failed: true }))
    } finally {
      if (inFlight.current === channelId) inFlight.current = null
    }
  }
  // A reaction the reader changed, on the rows held above the latest page: those
  // rows are not re-read, so without this the row keeps showing the old choice and
  // picking it again sends the same change. The latest page's own copy still wins.
  const reacted = (messageId: number, name: string, who: string, added: boolean) => {
    setState(p => {
      if (p.ch !== channelId || !p.rows.some(r => r.id === messageId)) return p
      return {
        ...p,
        rows: p.rows.map(r => {
          if (r.id !== messageId) return r
          const users = (r.reacts[name] ?? []).filter(u => u !== who)
          return { ...r, reacts: { ...r.reacts, [name]: added ? [...users, who] : users } }
        }),
      }
    })
  }
  return { rows, hasOlder, loading: mine.loading, failed: mine.failed, loadOlder, reacted }
}

function useStatusQuery() {
  const on = useBotMessagingOn()
  return useQuery({ queryKey: keys.status, queryFn: () => botMessagingApi.getStatus(), enabled: on })
}

export function useBotMessagingStatus() {
  return useStatusQuery().data
}

/** Whether the last read of the delivery status failed. */
export function useBotMessagingStatusFailed(): boolean {
  return useStatusQuery().isError
}

// ── Actions ──────────────────────────────────────────────────────────────

/** Each action calls the API, then refetches; a real route need not echo an event. */
export function useBotMessagingActions() {
  const qc = useQueryClient()
  const after = async <T>(p: Promise<T>): Promise<T> => {
    try { return await p } finally { refreshDashboardReads(qc, KEY) }
  }
  return {
    post: (id: string, text: string) => after(botMessagingApi.postMessage(id, text)),
    markRead: (id: string, through: number) => after(botMessagingApi.markRead(id, through)),
    toggleReaction: (id: string, messageId: number, name: string, mine: boolean) =>
      after(mine ? botMessagingApi.removeReaction(id, messageId, name) : botMessagingApi.addReaction(id, messageId, name)),
    createChannel: (channel: NewChannel) => after(botMessagingApi.createChannel(channel)),
    addMember: (id: string, who: string) => after(botMessagingApi.addMember(id, who)),
    removeMember: (id: string, who: string) => after(botMessagingApi.removeMember(id, who)),
    setListenMode: (id: string, bot: string, mode: ListenMode) => after(botMessagingApi.setListenMode(id, bot, mode)),
  }
}

// ── View state (not data: never goes through the API) ────────────────────

interface View {
  /** The channel open over the main chat column, or null. */
  open: string | null
  newOpen: boolean
  /** The Bot whose page shows its working transcript (its own chat, read
   *  only) instead of its home channel, or null. */
  transcript: string | null
  /** The transcript was opened to answer the Bot's waiting card: take the
   *  reader to it once it is drawn. */
  answer: boolean
  /** The Bots whose own chat stood in for a home channel that failed to open,
   *  this visit of the page: it stays until the reader presses Open. */
  fallback: readonly string[]
  /** The Bot whose page shows its own chat, editable, because the reader's
   *  click put a draft there (a Dashboard prompt, a card reply, a team inbox
   *  answer), or null. The text stays in that chat; only the view changes. */
  ownChat: string | null
}
let view: View = { open: null, newOpen: false, transcript: null, answer: false, fallback: [], ownChat: null }
const viewListeners = new Set<() => void>()
const setView = (next: Partial<View>) => { view = { ...view, ...next }; viewListeners.forEach(l => l()) }
const subscribeView = (l: () => void) => { viewListeners.add(l); return () => { viewListeners.delete(l) } }

export function useBotMessagingView(): View {
  return useSyncExternalStore(subscribeView, () => view)
}

export const botMessagingView = {
  openChannel(id: string) { setView({ open: id }) },
  close() { setView({ open: null }) },
  setNewOpen(newOpen: boolean) { setView({ newOpen }) },
  setTranscript(bot: string | null) { setView({ transcript: bot, answer: false, ...(bot ? { ownChat: null } : {}) }) },
  /** The reader's click put a draft in *bot*'s own chat: show that chat, while
   *  *bot*'s page is still the one shown (a late refusal of a Bot left behind
   *  restores its draft and moves no view). *opening*: the same click opens
   *  *bot*'s page (a team inbox answer). Whether it did. */
  showOwnChat(bot: string, opening = false): boolean {
    if (!opening && shownBot !== bot) return false
    setView({ ownChat: bot, transcript: view.transcript === bot ? null : view.transcript })
    return true
  },
  /** Back to *bot*'s home channel; the chat keeps its draft. */
  backToMessages() { if (view.ownChat) setView({ ownChat: null }) },
  /** Open *bot*'s transcript at the card its turn waits on. */
  answerInTranscript(bot: string) { setView({ transcript: bot, answer: true, ...(view.ownChat === bot ? { ownChat: null } : {}) }) },
  answered() { setView({ answer: false }) },
  /** *bot*'s own chat is on screen in place of its home channel. */
  showFallback(bot: string) { if (!view.fallback.includes(bot)) setView({ fallback: [...view.fallback, bot] }) },
  /** The reader pressed Open: *bot*'s home channel takes its chat's place. */
  openHome(bot: string) {
    if (!view.fallback.includes(bot)) return
    // Open shows the channel itself, never a transcript left selected earlier.
    setView({ fallback: view.fallback.filter(b => b !== bot), ...(view.transcript === bot ? { transcript: null, answer: false } : {}), ...(view.ownChat === bot ? { ownChat: null } : {}) })
  },
  /** The page closed: the next visit opens each home channel as usual. */
  endVisit() {
    shownBot = null
    if (view.fallback.length || view.ownChat || view.transcript || view.answer) setView({ fallback: [], ownChat: null, transcript: null, answer: false })
  },
}

// The Bot whose page is on screen now (`useOwnChatEndsOnBotSwitch`), or null.
let shownBot: string | null = null

/** A Bot's own chat shown for a draft is that Bot's view only: moving from it
 *  to another Bot goes back to messages. Arriving at a Bot is not a move away,
 *  so a team inbox answer that opens the Bot keeps its chat on screen. */
export function useOwnChatEndsOnBotSwitch(slug: string | undefined): void {
  const prev = useRef(slug)
  shownBot = slug ?? null
  useEffect(() => {
    if (prev.current && prev.current !== slug && view.ownChat === prev.current) botMessagingView.backToMessages()
    prev.current = slug
  }, [slug])
}

// ── Unsent drafts (view state too) ───────────────────────────────────────

/** Each channel's unsent message text, kept here rather than in its message box,
 *  so switching channels or going back never loses it; it goes only once sent
 *  or cleared. An "Ask the agent" hand-off leaves the page, so every bot
 *  messaging error notice offers none while one is held. */
// Kept in this tab's sessionStorage too, as the chat's own drafts are
// (chatPaneDrafts): a reload (a gateway restart after an update reloads every
// tab) hands the text back.
const DRAFTS_KEY = 'mc-bot-messaging-drafts'
// A relayed pane's storage is a shim the host mirrors key by key: registered,
// the home drafts survive a reconnect as the chat's own do.
registerDraftKey('session', DRAFTS_KEY)
function readStoredDrafts(): ReadonlyMap<string, string> {
  try {
    const raw: unknown = JSON.parse(sessionStorage.getItem(DRAFTS_KEY) ?? '{}')
    if (!raw || typeof raw !== 'object') return new Map()
    return new Map(Object.entries(raw).filter((e): e is [string, string] => typeof e[1] === 'string' && !!e[1]))
  } catch { return new Map() }
}
let drafts: ReadonlyMap<string, string> = readStoredDrafts()
const draftListeners = new Set<() => void>()
export function setBotMessagingDraft(channelId: string, text: string): void {
  if ((drafts.get(channelId) ?? '') === text) return
  const next = new Map(drafts)
  if (text) next.set(channelId, text)
  else next.delete(channelId)
  drafts = next
  // Storage full or blocked: the draft still lives here for this page.
  try { sessionStorage.setItem(DRAFTS_KEY, JSON.stringify(Object.fromEntries(next))) } catch { /* kept in memory */ }
  draftListeners.forEach(l => l())
}
/** The unsent text left in *channelId*'s message box, or ''. */
export function getBotMessagingDraft(channelId: string): string {
  return drafts.get(channelId) ?? ''
}
const subscribeDrafts = (l: () => void) => { draftListeners.add(l); return () => { draftListeners.delete(l) } }
/** *channelId*'s kept draft, live: a send that fails while its box was away
 *  writes the text back here, and the box showing now picks it up. */
export function useBotMessagingDraft(channelId: string): string {
  return useSyncExternalStore(subscribeDrafts, () => drafts.get(channelId) ?? '')
}
/** Channels whose last send failed: kept here, not in the box, so the notice is
 *  still there after a channel switch or Back, until the next send. */
let failedSends: ReadonlySet<string> = new Set()
export function setBotMessagingSendFailed(channelId: string, failed: boolean): void {
  if (failedSends.has(channelId) === failed) return
  const next = new Set(failedSends)
  if (failed) next.add(channelId)
  else next.delete(channelId)
  failedSends = next
  draftListeners.forEach(l => l())
}
export function useBotMessagingSendFailed(channelId: string): boolean {
  return useSyncExternalStore(subscribeDrafts, () => failedSends.has(channelId))
}
/** Whether any bot messaging channel holds an unsent draft. */
export function useBotMessagingDraftHeld(): boolean {
  return useSyncExternalStore(subscribeDrafts, () => [...drafts.values()].some(d => d.trim() !== ''))
}

/** The channel open over the main column, or null; null while bot messaging is
 *  off, so a channel left open when it was turned off hides nothing. */
export function useOpenChannel(): string | null {
  const open = useBotMessagingView().open
  return useBotMessagingOn() ? open : null
}

/** A Bot was picked: the channel over its chat steps aside. */
export function closeOpenChannel() {
  botMessagingView.close()
}

/** While a channel covers the main column, the element in its header the
 *  folded Bot switcher moves into, so the switcher stays reachable; else null. */
export const BotMessagingSwitcherSlot = createContext<HTMLElement | null>(null)
export const useBotMessagingSwitcherSlot = () => useContext(BotMessagingSwitcherSlot)

/**
 * Bot messaging in the UI: whether it is on, React Query reads over
 * `botMessagingApi`, the actions, and the view state (which channel is open).
 *
 * It is on with the `bot_messaging` Feature Preview (`PREVIEW_BOT_MESSAGING`, kept by the
 * gateway as `dashboard.feature_previews.bot_messaging`). Off, nothing of it shows: no Channels section in the
 * Bot list and no request to its routes. Channels sit in the Bot list on
 * /members above the Bots, Slack style; a channel opens over the main chat column.
 */
import { createContext, useContext, useEffect, useState, useSyncExternalStore } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'

import { refreshDashboardReads } from '../../../api/dashboardRefresh'
import { useViewerIsNotOwner } from '../../../hooks/sharedCrew/useSharedCrew'
import { usePreviewFlag } from '../../../hooks/usePreviewFlag'
import { PREVIEW_BOT_MESSAGING, PREVIEW_MCP_EVENTS } from '../../../utils/previewFlags'
import { TIMELINE_PAGE, botMessagingApi, type Conversation, type ListenMode, type Msg, type NewChannel } from './botMessagingApi'

/** Whether bot messaging shows: its Feature Preview with MCP events on, and only
 *  once this tab is known to be the machine owner's. Its routes refuse a Shared
 *  Crew teammate (`owner_only`), so it stays off while that check is out or failed. */
export function useBotMessagingOn(): boolean {
  // It needs MCP events (`PREVIEW_REQUIRES`); a saved "on" without it stays hidden.
  const on = usePreviewFlag(PREVIEW_BOT_MESSAGING)
  const events = usePreviewFlag(PREVIEW_MCP_EVENTS)
  const { owner } = useViewerIsNotOwner()
  return on && events && owner
}

// ── Reads ────────────────────────────────────────────────────────────────

const KEY = ['botMessaging'] as const
const keys = {
  users: [...KEY, 'users'] as const,
  conversations: [...KEY, 'conversations'] as const,
  messages: (id: string) => [...KEY, 'messages', id] as const,
  status: [...KEY, 'status'] as const,
}

/** Any change the API reports refetches what is on screen. */
function useLive() {
  const qc = useQueryClient()
  const on = useBotMessagingOn()
  // refreshDashboardReads, not invalidateQueries: a read slower than the poll is
  // left to finish (and followed by one more), never cancelled tick after tick.
  useEffect(() => on ? botMessagingApi.subscribe(() => { refreshDashboardReads(qc, KEY) }) : undefined, [qc, on])
}

export function useBotMessagingUsers() {
  const { t } = useTranslation()
  const on = useBotMessagingOn()
  const { data } = useQuery({ queryKey: keys.users, queryFn: () => botMessagingApi.listUsers(), enabled: on, staleTime: Infinity })
  const users = data?.users ?? {}
  return {
    me: data?.me ?? '',
    users,
    // An empty name is the owner's on a host named only by its machine: shown as
    // "You" in the reader's language, never the server's English.
    name: (id: string) => users[id]?.name || (id === data?.me ? t('pages.botMessaging.owner_you') : id),
    isBot: (id: string) => users[id]?.kind === 'bot',
  }
}

export function useConversations(): Conversation[] {
  useLive()
  const on = useBotMessagingOn()
  const { data } = useQuery({ queryKey: keys.conversations, queryFn: () => botMessagingApi.listConversations(), enabled: on })
  return data ?? []
}

export function useConversation(id: string | null): Conversation | undefined {
  return useConversations().find(c => c.id === id)
}

export function useMessages(id: string) {
  useLive()
  const on = useBotMessagingOn()
  return useQuery({ queryKey: keys.messages(id), queryFn: () => botMessagingApi.listMessages(id), enabled: on })
}

/** The error of the last failed read of the people and Bots, the channel list,
 *  or channel *id*'s messages, or null. Its message is the gateway's reason
 *  (blocked by the channels policy, a failed start), which the notices show. */
export function useBotMessagingReadError(id: string | null): Error | null {
  const on = useBotMessagingOn()
  const users = useQuery({ queryKey: keys.users, queryFn: () => botMessagingApi.listUsers(), enabled: on, staleTime: Infinity })
  const conversations = useQuery({ queryKey: keys.conversations, queryFn: () => botMessagingApi.listConversations(), enabled: on })
  const messages = useQuery({ queryKey: keys.messages(id ?? ''), queryFn: () => botMessagingApi.listMessages(id ?? ''), enabled: on && !!id })
  return users.error ?? conversations.error ?? (id ? messages.error : null) ?? null
}

const NO_ROWS: Msg[] = []

/** The pages above channel *channelId*'s latest one, loaded on request ("Show
 *  older"), oldest first; `hasOlder` while a read may still find more.
 *  shortcut: the latest page is polled and these are not, so an edit or reaction on
 *  an older row shows once the channel is reopened; poll them too if that matters. */
export function useOlderMessages(channelId: string, latest: Msg[] | undefined) {
  const [pages, setPages] = useState<{ ch: string; rows: Msg[]; more: boolean }>({ ch: channelId, rows: NO_ROWS, more: true })
  const [loading, setLoading] = useState(false)
  const [failed, setFailed] = useState(false)
  const mine = pages.ch === channelId ? pages : { ch: channelId, rows: NO_ROWS, more: true }
  const hasOlder = mine.rows.length > 0 ? mine.more : (latest?.length ?? 0) >= TIMELINE_PAGE
  const loadOlder = async () => {
    const oldest = mine.rows[0] ?? latest?.[0]
    if (!oldest || loading) return
    setLoading(true)
    setFailed(false)
    try {
      const page = await botMessagingApi.listMessages(channelId, oldest.id)
      // Only onto this channel's own pages: an answer after a switch is dropped.
      setPages(p => {
        const base = p.ch === channelId ? p.rows : []
        return { ch: channelId, rows: [...page, ...base], more: page.length >= TIMELINE_PAGE }
      })
    } catch {
      setFailed(true)
    } finally {
      setLoading(false)
    }
  }
  return { older: mine.rows, hasOlder, loading, failed, loadOlder }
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
}
let view: View = { open: null, newOpen: false }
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
}

// ── Unsent drafts (view state too) ───────────────────────────────────────

/** Each channel's unsent message text, kept here rather than in its message box,
 *  so switching channels or going back never loses it; it goes only once sent
 *  or cleared. An "Ask the agent" hand-off leaves the page, so every bot
 *  messaging error notice offers none while one is held. */
let drafts: ReadonlyMap<string, string> = new Map()
const draftListeners = new Set<() => void>()
export function setBotMessagingDraft(channelId: string, text: string): void {
  if ((drafts.get(channelId) ?? '') === text) return
  const next = new Map(drafts)
  if (text) next.set(channelId, text)
  else next.delete(channelId)
  drafts = next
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

/**
 * The chat side panel's Pinned memory item: every memory this chat pins now,
 * each with its whole text as it reads now, newest pin first.
 *
 * A pin is made by asking the agent in the chat, and the chat shows each change
 * as one line (`cards/LessonSavedRow.PinnedMemoryRow`). That line quotes only
 * the start of the memory, so pressing it opens this item at that pin. The item
 * exists only while the preview is on and the chat pins something, or while a
 * failed read's notice is open (`useChatPinnedMemoryShown`); it has no controls
 * but that notice's, because unpinning is asked of the agent too. A failed read
 * keeps the last good list on screen, and a pin line stays pressable meanwhile:
 * it opens this item at the notice and reads again.
 *
 * Data: `GET /api/chat/slots/{slot}/pinned-memory`, read under one query key
 * per chat that every pinned row and this item share. A pin or unpin the agent
 * just made adds a pinned row, and a changed row count reads the list again.
 */
import { createContext, useCallback, useContext, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { refreshDashboardReads } from '../../api/dashboardRefresh'
import { api } from '../../api/client'
import type { ChatPinnedMemoryEntry } from '../../api/client/chat'
import { useAppSelector, type AppDispatch } from '../../store'
import { openActivityPanel, selectSlotMessages, switchSlot } from '../../store/chatSlice'
import { openPanelView } from '../../hooks/usePanelTabs'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import { isNotFoundError } from '../../api/apiError'

/** How long the pin a chat line opened stays marked. */
const REVEAL_MARK_MS = 1600

/** The side panel view this item is. */
export const PINNED_MEMORY_VIEW = 'pinned-memory' as const

/** What a pinned row names: the pin's ref (rows written before it carried one
 *  open nothing; the feature is a preview, so none were released). */
export interface PinnedMemoryTarget {
  memory?: { kind: string; id: string }
}

// One count per transcript array, however many pin lines and panels read it.
const rowCounts = new WeakMap<readonly unknown[], number>()

function pinnedRowCount(slot: string | null) {
  return (s: Parameters<typeof selectSlotMessages>[0]): number => {
    if (!slot) return 0
    const messages = selectSlotMessages(s, slot)
    const known = rowCounts.get(messages)
    if (known !== undefined) return known
    let n = 0
    for (const m of messages) {
      const card = (m.meta as { card?: { surface?: unknown } } | undefined)?.card
      if (card?.surface === 'pinned') n += 1
    }
    rowCounts.set(messages, n)
    return n
  }
}

/** What a chat's pin read gave: its pins (`undefined` while unknown; the last
 *  good answer while a read fails), and the failure, if the newest read failed
 *  and the person has not closed its notice. */
export interface ChatPinnedMemoryState {
  pins: ChatPinnedMemoryEntry[] | undefined
  /** The failure's sentence, `null` when there is nothing to show. */
  failure: string | null
  /** The newest read failed, whether or not its notice was closed. */
  failed: boolean
  /** Read again, and show the notice again if this read fails too. */
  retry: () => void
  dismiss: () => void
}

// How many pin lines each chat held when its pins were last read.
const rowsRead = new Map<string, number>()

// The failure a person closed, per chat, by when it happened: a new failure shows again.
const dismissedAt = new Map<string, number>()
// When each chat's newest failed read (not a 404) happened.
const faultAt = new Map<string, number>()
const dismissListeners = new Set<() => void>()
function subscribeDismiss(listener: () => void): () => void {
  dismissListeners.add(listener)
  return () => { dismissListeners.delete(listener) }
}

// A refresh asked of a chat's pin read while its first read is still out
// (a new pin row, the Settings switch, a memory edit) joins that read, which
// answers from before the change and clears the request. So every such refresh,
// whoever asks it, owes one read after the one that is out. One watch per client.
const watchedClients = new WeakSet<QueryClient>()
function watchPinRefreshes(queryClient: QueryClient): void {
  if (watchedClients.has(queryClient)) return
  watchedClients.add(queryClient)
  queryClient.getQueryCache().subscribe(event => {
    if (event.type !== 'updated' || event.action.type !== 'invalidate') return
    const { query } = event
    if (query.queryKey[0] !== 'chat-pinned-memory') return
    if (query.state.fetchStatus !== 'fetching' || query.state.data !== undefined) return
    refreshDashboardReads(queryClient, query.queryKey)
  })
}

export function useChatPinnedMemoryState(slot: string | null | undefined): ChatPinnedMemoryState {
  const key = slot ?? null
  const rows = useAppSelector(pinnedRowCount(key))
  const queryClient = useQueryClient()
  watchPinRefreshes(queryClient)
  const { data, error, errorUpdatedAt, dataUpdatedAt, isFetching, refetch } = useQuery({
    queryKey: ['chat-pinned-memory', key],
    queryFn: ({ signal }) => api.chatPinnedMemory(key as string, signal),
    enabled: !!key,
    retry: false,
    // Every pin line holds this query, so a failed read must not read again each
    // time one mounts; the notice's retry, the next pin line or a refresh does.
    retryOnMount: false,
    staleTime: 30_000,
  })
  // A new pin line means the list changed: read it again, keeping the current
  // answer on screen meanwhile so the item and the lines do not blink.
  // Kept per chat, not per mount: a pin changed while another chat was on
  // screen is read again when this one comes back.
  useEffect(() => {
    if (!key) return
    const seen = rowsRead.get(key)
    rowsRead.set(key, rows)
    if (seen !== undefined && seen !== rows) void queryClient.invalidateQueries({ queryKey: ['chat-pinned-memory', key] })
  }, [rows, key, queryClient])
  const closed = useSyncExternalStore(subscribeDismiss, () => (key ? dismissedAt.get(key) : undefined))
  // A 404 is a chat the gateway has not registered yet: nothing to show, not a fault.
  const fault = error && !isNotFoundError(error) ? error : null
  useEffect(() => {
    if (key && fault) faultAt.set(key, errorUpdatedAt)
  }, [key, fault, errorUpdatedAt])
  // A read again after a failure with no answer yet clears the query's error
  // until it settles; the failure stays said meanwhile, so the notice and its
  // item do not vanish under the person who pressed Retry or a pin line.
  const rereading = !error && isFetching && !!key && errorUpdatedAt > dataUpdatedAt && faultAt.get(key) === errorUpdatedAt
  const failed = !!fault || rereading
  const failure = failed && closed !== errorUpdatedAt ? i18nT('components.pinnedMemoryPanel.load_failed') : null
  const pins = data ? (data.enabled ? data.pins : []) : error || rereading ? [] : undefined
  // A pin a line asked for that a settled read does not hold (it failed, or the
  // pin is gone) is dropped here, where every pin line reads, not in the tab: a
  // closed tab never sees it, and a later good read would otherwise pull focus
  // out of the composer long after the press.
  const reveal = useSyncExternalStore(subscribe, () => (key ? reveals.get(key) : undefined))
  const held = pins?.map(p => `${p.kind}:${p.id}`)
  const heldKeys = held ? held.join('\n') : null
  useEffect(() => {
    if (!key || !reveal || isFetching || heldKeys === null) return
    if (heldKeys.split('\n').includes(`${reveal.kind}:${reveal.id}`)) return
    if (reveals.get(key)?.nonce !== reveal.nonce) return
    reveals.delete(key)
    for (const listener of listeners) listener()
  }, [key, reveal, isFetching, heldKeys])
  return {
    pins,
    failure,
    failed,
    retry: () => {
      // A closed notice opens again: a person who asks again sees the answer.
      if (key && dismissedAt.delete(key)) for (const listener of dismissListeners) listener()
      void refetch()
    },
    dismiss: () => {
      if (!key) return
      dismissedAt.set(key, errorUpdatedAt)
      for (const listener of dismissListeners) listener()
    },
  }
}

/** Whether the side panel offers the item: the chat pins something, or its pin
 *  read failed and the notice saying so is still open. */
export function useChatPinnedMemoryShown(slot: string | null | undefined): boolean {
  const { pins, failure } = useChatPinnedMemoryState(slot)
  return !!pins?.length || !!failure
}

/** The pin *target* names in *pins*, or null when the chat no longer pins it. */
export function findPinnedMemory(target: PinnedMemoryTarget, pins: readonly ChatPinnedMemoryEntry[]): ChatPinnedMemoryEntry | null {
  const ref = target.memory
  return ref ? pins.find(p => p.kind === ref.kind && p.id === ref.id) ?? null : null
}

// ── The pin to bring into view, per chat ──

type Reveal = { kind: string; id: string; nonce: number }
const reveals = new Map<string, Reveal>()
const listeners = new Set<() => void>()
let revealSeq = 0

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

/** Open *slot*'s side panel at the Pinned memory item, with *pin* in view. */
export function openPinnedMemory(dispatch: AppDispatch, slot: string, activeSlot: string | null, pin: Pick<ChatPinnedMemoryEntry, 'kind' | 'id'>): void {
  reveals.set(slot, { kind: pin.kind, id: pin.id, nonce: ++revealSeq })
  for (const listener of listeners) listener()
  // Held: a chat switched to below loads its history after this, and a link in
  // it must not move the panel off this item.
  openPanelView(slot, PINNED_MEMORY_VIEW, { hold: true })
  if (slot !== activeSlot) dispatch(switchSlot({ key: slot, announceOnMissing: true, gesture: true }))
  dispatch(openActivityPanel())
}

/** How the host opens its side panel at a pin. Only the chat page provides it,
 *  because only its panel is the one `openPinnedMemory` opens; a line drawn by
 *  any other host (a bot's chat on the Members page) stays a plain line. */
export const PinnedMemoryRevealContext = createContext<((slot: string, pin: Pick<ChatPinnedMemoryEntry, 'kind' | 'id'>) => void) | null>(null)

export function usePinnedMemoryReveal(): ((slot: string, pin: Pick<ChatPinnedMemoryEntry, 'kind' | 'id'>) => void) | null {
  return useContext(PinnedMemoryRevealContext)
}

export default function PinnedMemoryTab({ slot }: { slot: string | null }) {
  const { pins, failure, retry, dismiss } = useChatPinnedMemoryState(slot)
  const [attachScroll, edges, remeasure] = useScrollEdgesY<HTMLOListElement>()
  // A pin added or removed changes the list's height without resizing its
  // box, which no observer reports, so the fades are measured again here.
  useEffect(() => { remeasure() }, [pins, remeasure])
  const reveal = useSyncExternalStore(subscribe, () => (slot ? reveals.get(slot) : undefined))
  const reducedMotion = useReducedMotion()
  const listRef = useRef<HTMLOListElement | null>(null)
  // The pin a line asked for is marked for a moment, then fades back.
  const [marked, setMarked] = useState<string | null>(null)
  useEffect(() => {
    if (!reveal || !pins || !listRef.current) return
    const item = listRef.current.querySelector<HTMLElement>(`[data-pin-key="${CSS.escape(`${reveal.kind}:${reveal.id}`)}"]`)
    if (!item) return
    item.scrollIntoView?.({ block: 'nearest', behavior: reducedMotion ? 'auto' : 'smooth' })
    item.focus({ preventScroll: true })
    // Taken once: coming back to the tab, or the list reading again, moves nothing.
    if (slot && reveals.get(slot)?.nonce === reveal.nonce) reveals.delete(slot)
    setMarked(`${reveal.kind}:${reveal.id}`)
  }, [reveal, pins, reducedMotion, slot])
  useEffect(() => {
    if (!marked) return
    const done = setTimeout(() => setMarked(null), REVEAL_MARK_MS)
    return () => clearTimeout(done)
  }, [marked])
  const setList = useCallback((node: HTMLOListElement | null) => {
    listRef.current = node
    attachScroll(node)
  }, [attachScroll])
  if (!pins?.length && !failure) return null
  return (
    <div className="flex h-full flex-col bg-bg" data-testid="pinned-memory-tab">
      {/* No hand-off: the composer beside the panel may hold an unsent draft. */}
      <ErrorNotice
        className="m-3 mb-0"
        message={failure}
        impact={pins?.length ? 'partial' : 'blocking'}
        onDismiss={dismiss}
        actions={<button type="button" onClick={retry}>{i18nT('components.chatPane.retry')}</button>}
        testId="pinned-memory-error"
      />
      <div className="relative flex min-h-0 flex-1 flex-col">
      <ol ref={setList} className="m-0 min-h-0 flex-1 list-none overflow-y-auto px-3 py-2">
        {(pins ?? []).map(pin => {
          const key = `${pin.kind}:${pin.id}`
          const lit = marked === key
          return (
            <li
              key={key}
              data-pin-key={key}
              data-testid="pinned-memory-entry"
              data-revealed={lit ? 'true' : undefined}
              tabIndex={-1}
              className={`mb-2 whitespace-pre-wrap break-words rounded-md border border-border px-3 py-2.5 text-sm leading-snug text-text outline-none transition-colors duration-500 motion-reduce:transition-none focus-ring-accent ${lit ? 'bg-accent-subtle' : 'bg-bg-elevated'}`}
            >
              {pin.text}
            </li>
          )
        })}
      </ol>
      {/* A cut pin at either edge reads as more to scroll, not the end. */}
      {edges.top && <div aria-hidden="true" data-testid="pinned-memory-fade-top" className="pointer-events-none absolute inset-x-0 top-0 z-10 h-6 bg-gradient-to-b from-bg to-transparent" />}
      {edges.bottom && <div aria-hidden="true" data-testid="pinned-memory-fade-bottom" className="pointer-events-none absolute inset-x-0 bottom-0 z-10 h-6 bg-gradient-to-t from-bg to-transparent" />}
      </div>
    </div>
  )
}

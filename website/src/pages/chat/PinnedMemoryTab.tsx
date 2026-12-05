/**
 * The chat side panel's Pinned memory item: every memory this chat pins now,
 * each with its whole text as it reads now, newest pin first.
 *
 * A pin is made by asking the agent in the chat, and the chat shows each change
 * as one line (`cards/LessonSavedRow.PinnedMemoryRow`). That line quotes only
 * the start of the memory, so pressing it opens this item at that pin. The item
 * exists only while the preview is on and the chat pins something
 * (`useChatPinnedMemory`); it has no controls, because unpinning is asked of the
 * agent too.
 *
 * Data: `GET /api/chat/slots/{slot}/pinned-memory`, read under one query key
 * per chat that every pinned row and this item share. A pin or unpin the agent
 * just made adds a pinned row, and a changed row count reads the list again.
 */
import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import type { ChatPinnedMemoryEntry } from '../../api/client/chat'
import { useAppSelector, type AppDispatch } from '../../store'
import { openActivityPanel, selectSlotMessages, switchSlot } from '../../store/chatSlice'
import { openPanelView } from '../../hooks/usePanelTabs'
import { useReducedMotion } from '../../hooks/useReducedMotion'

/** How long the pin a chat line opened stays marked. */
const REVEAL_MARK_MS = 1600

/** The side panel view this item is. */
export const PINNED_MEMORY_VIEW = 'pinned-memory' as const

/** What a pinned row names: the pin's ref when the row carries one, and the
 *  text it quotes (all an older row has). */
export interface PinnedMemoryTarget {
  memory?: { kind: string; id: string }
  text: string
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

/** This chat's pins, or `undefined` while unknown. An empty list when the
 *  preview is off, the chat pins nothing, or the read failed: the item is then
 *  not shown, and no line opens it. */
export function useChatPinnedMemory(slot: string | null | undefined): ChatPinnedMemoryEntry[] | undefined {
  const key = slot ?? null
  const rows = useAppSelector(pinnedRowCount(key))
  const queryClient = useQueryClient()
  const { data, isError } = useQuery({
    queryKey: ['chat-pinned-memory', key],
    queryFn: () => api.chatPinnedMemory(key as string),
    enabled: !!key,
    retry: false,
    staleTime: 30_000,
  })
  // A new pin line means the list changed: read it again, keeping the current
  // answer on screen meanwhile so the item and the lines do not blink.
  const seenRows = useRef(rows)
  useEffect(() => {
    if (seenRows.current === rows) return
    seenRows.current = rows
    if (key) void queryClient.invalidateQueries({ queryKey: ['chat-pinned-memory', key] })
  }, [rows, key, queryClient])
  if (isError) return []
  if (!data) return undefined
  return data.enabled ? data.pins : []
}

/** The pin *target* names in *pins*, or null when the chat no longer pins it. */
export function findPinnedMemory(target: PinnedMemoryTarget, pins: readonly ChatPinnedMemoryEntry[]): ChatPinnedMemoryEntry | null {
  if (target.memory) {
    return pins.find(p => p.kind === target.memory!.kind && p.id === target.memory!.id) ?? null
  }
  // An older row carries no ref, only the memory it quoted: whole, or its start
  // ending in an ellipsis. A start opens a pin only when no other pin shares it.
  const flat = (text: string) => text.replace(/\s+/g, ' ').trim()
  const cut = target.text.endsWith('\u2026')
  const quoted = flat(cut ? target.text.slice(0, -1) : target.text)
  if (!quoted) return null
  const hits = pins.filter(p => (cut ? flat(p.text).startsWith(quoted) : flat(p.text) === quoted))
  return hits.length === 1 ? hits[0] : null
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

export default function PinnedMemoryTab({ slot }: { slot: string | null }) {
  const pins = useChatPinnedMemory(slot)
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
  if (!pins?.length) return null
  return (
    <div className="flex h-full flex-col bg-bg" data-testid="pinned-memory-tab">
      <ol ref={listRef} className="m-0 min-h-0 flex-1 list-none overflow-y-auto px-3 py-2">
        {pins.map(pin => {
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
    </div>
  )
}

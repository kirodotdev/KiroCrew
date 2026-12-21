/**
 * Paging older in a BACKGROUND pane deduped its page by scanning the whole pane
 * once per page row, through the Immer draft: quadratic in the rows the pane
 * holds, with two proxies minted per row read. It builds one `meta.mid` set
 * from the plain rows instead, which is what the ACTIVE walk already does.
 *
 * These pin both halves: the behaviour (an overlapping page is still deduped,
 * and the pane stays contiguous and ordered) and the cost structure (no per-row
 * scan of the pane, and no draft reaching the page merge).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { configureStore } from '@reduxjs/toolkit'

type Row = { role: string; content: string; cls: string; ts: string; meta: { mid: string } }

const TOTAL = 300
/** Rows the server re-delivers above the cursor: the overlap the dedup owns. */
const OVERLAP = 5

const CORPUS: Row[] = Array.from({ length: TOTAL }, (_, i) => ({
  role: i % 2 === 0 ? 'user' : 'assistant',
  content: `m${i}`,
  cls: '',
  ts: new Date(Date.UTC(2026, 0, 1, 0, 0, i)).toISOString(),
  meta: { mid: `mid-${i}` },
}))

/** What the reducer did while the page landed, read structurally rather than
 *  by wall time: a scan per page row and a drafted read are the two shapes
 *  this change removes. */
const probe = vi.hoisted(() => ({ redeliveryScans: 0, mergeSawDraft: [] as boolean[] }))

vi.mock('./chat/transcript', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./chat/transcript')>()
  return {
    ...actual,
    isRedeliveredMessage: ((msgs, meta) => {
      probe.redeliveryScans += 1
      return actual.isRedeliveredMessage(msgs, meta)
    }) satisfies typeof actual.isRedeliveredMessage,
  }
})

vi.mock('../utils/pasteTokens', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../utils/pasteTokens')>()
  const { isDraft } = await import('@reduxjs/toolkit')
  return {
    ...actual,
    mergePreservedPastes: ((held, incoming) => {
      probe.mergeSawDraft.push(isDraft(held))
      return actual.mergePreservedPastes(held, incoming)
    }) satisfies typeof actual.mergePreservedPastes,
  }
})

vi.mock('../api/client', () => ({
  api: {
    // Answers like the handler, plus `OVERLAP` rows the client already holds:
    // the arrangement in which the dedup is the only thing standing between an
    // overlapping page and a duplicate React key.
    chatSlotDetail: vi.fn((_slot: string, limit?: number, before?: number) => {
      const end = before !== undefined ? Math.max(0, Math.min(before, TOTAL)) : TOTAL
      const start = limit === undefined ? 0 : Math.max(0, end - limit)
      return Promise.resolve({
        messages: CORPUS.slice(start, Math.min(TOTAL, end + OVERLAP)),
        has_more: start > 0,
        total: TOTAL,
        next_before: start,
        running: false,
      })
    }),
  },
}))

import chatReducer, { setActiveSlot, hydrateSlotMessages, loadOlderSlotMessages } from './chatSlice'
import { OLDER_PAGE_LIMIT } from './chat/paging'

const ACTIVE = 'chat-active'
const BG = 'chat-bg'
/** Rows the pane holds before it pages: the tail of the corpus. */
const HELD = 100

function makeStore() {
  const store = configureStore({
    reducer: { chat: chatReducer },
    middleware: (getDefault) => getDefault({ serializableCheck: false, immutableCheck: false }),
  })
  store.dispatch(setActiveSlot(ACTIVE))
  store.dispatch(hydrateSlotMessages({
    slot: BG,
    messages: CORPUS.slice(TOTAL - HELD) as never,
    hasMore: true,
    total: TOTAL,
    nextBefore: TOTAL - HELD,
  }))
  return store
}

const paneOf = (store: ReturnType<typeof makeStore>) => store.getState().chat.slotMessages[BG] ?? []

describe('loadOlderSlotMessages dedups a background pane page', () => {
  beforeEach(() => {
    probe.redeliveryScans = 0
    probe.mergeSawDraft = []
  })

  it('drops the rows the page re-delivers and keeps the pane contiguous', async () => {
    const store = makeStore()
    expect(paneOf(store)).toHaveLength(HELD)
    expect(store.getState().chat.slotPaneHasMore?.[BG]).toBe(true)

    await store.dispatch(loadOlderSlotMessages(BG) as never)

    const pane = paneOf(store)
    // The page carried OVERLAP rows the pane already held; every one of them is
    // dropped, so the pane grows by exactly one page.
    expect(pane).toHaveLength(HELD + OLDER_PAGE_LIMIT)
    expect(pane.map(m => m.content)).toEqual(
      CORPUS.slice(TOTAL - HELD - OLDER_PAGE_LIMIT).map(m => m.content),
    )
    const mids = pane.map(m => m.meta?.mid)
    expect(new Set(mids).size).toBe(mids.length)
  })

  it('scans the pane once for every mid it holds, not once for every page row', async () => {
    const store = makeStore()
    probe.redeliveryScans = 0
    probe.mergeSawDraft = []

    await store.dispatch(loadOlderSlotMessages(BG) as never)

    // Guard against a vacuous pass: the page really landed.
    expect(paneOf(store).length).toBeGreaterThan(HELD)
    // The per-page-row scan is gone. One mid set covers the whole page.
    expect(probe.redeliveryScans).toBe(0)
    // And the rows that set is built from are plain, not drafts.
    expect(probe.mergeSawDraft).toEqual([false])
  })
})

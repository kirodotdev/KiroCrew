/**
 * The chat page keeps the chat on screen while the clicked one is read, then changes once.
 *
 * Driven by the real chat reducer: the settlements below are the actions `switchSlot`
 * dispatches. The time limit is cranked by hand, so no test waits for it.
 */
import { describe, it, expect, vi } from 'vitest'

vi.mock('../api/client', () => ({ api: { chatSlotDetail: vi.fn() } }))

import { createConnectedTestStore } from '../test/helpers'
import { deleteSlot, setActiveSlot, switchSlot } from './chatSlice'
import { sseDisconnected, sseSlots } from './dashboardSlice'
import type { AppStore } from '.'
import { HOLD_LIMIT_MS, createViewHold, liveStoreOf, type ViewHoldEnv } from './viewHold'

const row = (key: string) => ({ key, title: key, messages: 1, running: false, stopping: false, mode: '' })

const pageOf = (key: string, text: string) => ({
  key, running: false, hasMore: false, nextBefore: 0, total: 1, queue: [], stopping: false,
  messages: [{ role: 'user', content: text, cls: 'msg msg-u', meta: { mid: `${key}-${text}` } }],
})

function harness({ open = 'a', visible = true }: { open?: string | null; visible?: boolean } = {}) {
  const live = createConnectedTestStore() as unknown as AppStore
  live.dispatch(sseSlots([row('a'), row('b'), row('c')] as never))
  if (open) {
    live.dispatch(setActiveSlot(open))
    live.dispatch(switchSlot.pending('r0', open))
    live.dispatch(switchSlot.fulfilled(pageOf(open, `${open} text`) as never, 'r0', open))
  }
  let timers: Array<{ run: () => void; ms: number }> = []
  const seen = { commits: 0, watching: 0 }
  let announced = 0
  let end: (() => void) | null = null
  const env: ViewHoldEnv = {
    later: (run, ms) => { const t = { run, ms }; timers.push(t); return () => { timers = timers.filter(x => x !== t) } },
    changing: () => { announced += 1 },
    commit: apply => { seen.commits += 1; apply() },
    visible: () => visible,
    watchInput: release => { seen.watching += 1; end = release; return () => { seen.watching -= 1; end = null } },
  }
  const hold = createViewHold(live, env)
  let changes = 0
  const leave = hold.store.subscribe(() => { changes += 1 })
  const shown = () => hold.store.getState().chat
  return {
    live, hold, seen, leave, shown,
    changes: () => changes,
    /** How often the browser was told that the page is about to change. */
    announced: () => announced,
    timers: () => timers.map(t => t.ms),
    limit: () => { const due = timers; timers = []; due.forEach(t => t.run()) },
    touch: () => end?.(),
    /** What a click on a session row does: the hold first, then the switch. */
    click: (key: string, requestId: string) => { hold.begin(key); live.dispatch(switchSlot.pending(requestId, key)) },
    answer: (key: string, requestId: string, text = `${key} text`) => { live.dispatch(switchSlot.fulfilled(pageOf(key, text) as never, requestId, key)) },
    fail: (key: string, requestId: string, status?: number) => {
      live.dispatch(switchSlot.rejected(new Error('failed'), requestId, key, (status ? { status } : undefined) as never))
    },
  }
}

const texts = (chat: { messages: { content?: string }[] }) => chat.messages.map(m => m.content)

describe('a chat whose rows are not in the tab', () => {
  it('stays on the chat on screen until the rows are here, then changes once', () => {
    const t = harness()
    const before = t.hold.store.getState()
    t.click('b', 'r1')
    expect(t.live.getState().chat.activeSlot).toBe('b')
    expect(t.hold.store.getState()).toBe(before)
    expect(t.hold.held()).toBe('b')
    expect(t.shown().activeSlot).toBe('a')
    expect(t.changes()).toBe(0)
    t.answer('b', 'r1')
    expect(t.shown()).toMatchObject({ activeSlot: 'b', slotLoading: false })
    expect(texts(t.shown())).toEqual(['b text'])
    expect(t.hold.store.getState()).toBe(t.live.getState())
    expect(t.changes()).toBe(1)
    expect(t.announced()).toBe(1)
    // The answer's own commit carries it: what else the answer changes is in the same one.
    expect(t.seen).toEqual({ commits: 0, watching: 0 })
    expect(t.timers()).toEqual([])
  })

  it('shows the loading state at once when the answer is not here within the limit', () => {
    const t = harness()
    t.click('b', 'r1')
    expect(t.timers()).toEqual([HOLD_LIMIT_MS])
    t.limit()
    expect(t.hold.held()).toBeNull()
    expect(t.shown()).toMatchObject({ activeSlot: 'b', slotLoading: true, messages: [] })
    expect(t.changes()).toBe(1)
    t.answer('b', 'r1')
    expect(texts(t.shown())).toEqual(['b text'])
  })

  it('shows a failed open at once: there are no rows to wait for', () => {
    const t = harness()
    t.click('b', 'r1')
    t.fail('b', 'r1')
    expect(t.hold.held()).toBeNull()
    expect(t.shown()).toMatchObject({ activeSlot: 'b', slotOpenFailed: 'b', slotLoading: false })
  })

  it('stays on the chat on screen when the clicked one is gone (404)', () => {
    const t = harness()
    t.click('b', 'r1')
    t.fail('b', 'r1', 404)
    expect(t.hold.held()).toBeNull()
    expect(t.shown().activeSlot).toBe('a')
    expect(texts(t.shown())).toEqual(['a text'])
    expect(t.hold.store.getState()).toBe(t.live.getState())
  })

  it('follows the store at once when the clicked chat is deleted meanwhile', () => {
    const t = harness()
    t.click('b', 'r1')
    t.live.dispatch(deleteSlot.fulfilled('b' as never, 'd1', 'b' as never))
    expect(t.live.getState().chat.activeSlot).toBeNull()
    expect(t.hold.held()).toBeNull()
    expect(t.hold.store.getState()).toBe(t.live.getState())
  })

  it('shows the page the list without the clicked chat once the read says it is gone', () => {
    const t = harness()
    t.click('b', 'r1')
    t.live.dispatch(sseSlots([row('a'), row('c')] as never))
    expect(t.shown().activeSlot).toBe('a')
    expect(t.hold.held()).toBe('b')
    t.fail('b', 'r1', 404)
    expect(t.hold.held()).toBeNull()
    expect(t.hold.store.getState()).toBe(t.live.getState())
    expect(t.hold.store.getState().dashboard.slots.map(s => s.key)).toEqual(['a', 'c'])
  })

  it('shows what the offline page shows when the connection drops during the wait', () => {
    const t = harness()
    t.click('b', 'r1')
    t.live.dispatch(sseDisconnected())
    expect(t.hold.store.getState().dashboard.connected).toBe(true)
    t.limit()
    expect(t.hold.store.getState().dashboard.connected).toBe(false)
    expect(t.shown()).toMatchObject({ activeSlot: 'b', slotLoading: true })
  })
})

describe('a chat whose rows are in the tab', () => {
  it('changes with the click: the page is part of the same change as what is beside it', () => {
    const t = harness()
    t.click('b', 'r1')
    t.answer('b', 'r1')
    const before = t.changes()
    t.click('a', 'r2')
    expect(t.hold.held()).toBeNull()
    expect(t.shown()).toMatchObject({ activeSlot: 'a', slotLoading: false })
    expect(texts(t.shown())).toEqual(['a text'])
    expect(t.changes()).toBe(before + 1)
    expect(t.seen).toEqual({ commits: 0, watching: 0 })
    expect(t.timers()).toEqual([])
  })

  it('takes the place of one that is being read, with the click on it', () => {
    const t = harness()
    t.click('b', 'r1')
    t.answer('b', 'r1')
    t.click('c', 'r2')
    expect(t.shown().activeSlot).toBe('b')
    t.click('a', 'r3')
    expect(t.hold.held()).toBeNull()
    expect(t.shown()).toMatchObject({ activeSlot: 'a', slotLoading: false })
    t.answer('c', 'r2')
    expect(t.shown().activeSlot).toBe('a')
    expect(texts(t.shown())).toEqual(['a text'])
  })
})

describe('a second click during the wait', () => {
  it('wins: the page goes from the first chat straight to the last one clicked', () => {
    const t = harness()
    t.click('b', 'r1')
    t.click('c', 'r2')
    expect(t.hold.held()).toBe('c')
    expect(t.timers()).toEqual([HOLD_LIMIT_MS])
    t.answer('b', 'r1')
    expect(t.shown().activeSlot).toBe('a')
    t.answer('c', 'r2')
    expect(t.shown().activeSlot).toBe('c')
    expect(texts(t.shown())).toEqual(['c text'])
    expect(t.changes()).toBe(1)
  })

  it('on the chat that is being opened changes nothing, the limit included', () => {
    const t = harness()
    t.click('b', 'r1')
    const limit = t.timers()
    t.click('b', 'r2')
    expect(t.hold.held()).toBe('b')
    expect(t.timers()).toEqual(limit)
    t.answer('b', 'r2')
    expect(t.shown().activeSlot).toBe('b')
  })

  it('back on the chat on screen cancels: the page never leaves it', () => {
    const t = harness()
    const slots: (string | null)[] = []
    t.hold.store.subscribe(() => { slots.push(t.shown().activeSlot) })
    t.click('b', 'r1')
    t.click('a', 'r2')
    t.answer('b', 'r1')
    expect(t.hold.held()).toBeNull()
    expect(t.live.getState().chat.activeSlot).toBe('a')
    expect(new Set(slots)).toEqual(new Set(['a']))
    expect(texts(t.shown())).toEqual(['a text'])
  })
})

describe('input during the wait', () => {
  it('ends the hold first, in one commit, so the input meets the page there is without one', () => {
    const t = harness()
    t.click('b', 'r1')
    expect(t.seen.watching).toBe(1)
    t.touch()
    expect(t.shown()).toMatchObject({ activeSlot: 'b', slotLoading: true })
    expect(t.seen).toEqual({ commits: 1, watching: 0 })
    expect(t.timers()).toEqual([])
  })
})

describe('when another part of the app opens a chat during the wait', () => {
  it('the page follows it at once', () => {
    const t = harness()
    t.click('b', 'r1')
    t.live.dispatch(switchSlot.pending('r2', 'c'))
    expect(t.hold.held()).toBeNull()
    expect(t.shown()).toMatchObject({ activeSlot: 'c', slotLoading: true })
  })
})

describe('clicks that are not held', () => {
  it.each([
    ['no chat is open', { open: null }, () => {}],
    ['the tab is hidden', { visible: false }, () => {}],
    ['the page draws something else than one chat', {}, (t: ReturnType<typeof harness>) => t.hold.setAllowed(false)],
    ['the chat on screen is still loading', {}, (t: ReturnType<typeof harness>) => t.live.dispatch(switchSlot.pending('r9', 'c'))],
    ['the page is gone', {}, (t: ReturnType<typeof harness>) => t.leave()],
  ] as const)('%s', (_why, how, prepare) => {
    const t = harness(how)
    prepare(t)
    t.click('b', 'r1')
    expect(t.hold.held()).toBeNull()
    expect(t.hold.store.getState()).toBe(t.live.getState())
    expect(t.timers()).toEqual([])
  })

  it('the chat is the one on screen', () => {
    const t = harness()
    t.hold.begin('a')
    expect(t.hold.held()).toBeNull()
  })
})

describe('the store of the page', () => {
  it('is the live store while nothing is held: each change reaches it once, with the same state', () => {
    const t = harness()
    t.live.dispatch(sseDisconnected())
    expect(t.changes()).toBe(1)
    expect(t.hold.store.getState()).toBe(t.live.getState())
    expect(t.hold.store.dispatch).toBe(t.live.dispatch)
  })

  it('knows its live store, for the reads that must never see a held state', () => {
    const t = harness()
    expect(liveStoreOf(t.hold.store)).toBe(t.live)
    expect(liveStoreOf(t.live)).toBe(t.live)
    t.click('b', 'r1')
    expect(liveStoreOf(t.hold.store).getState().chat.activeSlot).toBe('b')
  })

  it('holds nothing after the page is gone', () => {
    const t = harness()
    t.click('b', 'r1')
    t.hold.dispose()
    expect(t.hold.held()).toBeNull()
    expect(t.timers()).toEqual([])
    expect(t.seen).toEqual({ commits: 0, watching: 0 })
    expect(t.changes()).toBe(0)
  })
})

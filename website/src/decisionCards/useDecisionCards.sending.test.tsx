import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { act, render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, onlineManager } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { ApiError } from '../api/apiError'

const get = vi.fn((_url: string) => Promise.resolve(new Response(JSON.stringify({ epoch: 1, seq: 0, cards: [] }))))
const post = vi.fn((_url: string, _body?: object) => Promise.resolve(new Response('{}')))
vi.mock('../api/apiTransport', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/apiTransport')>()),
  apiTransport: {
    get: (url: string) => get(url),
    getWithSignal: (url: string) => get(url),
    post: (url: string, body?: object) => post(url, body),
    j: async (r: Response) => {
      if (r.status >= 400) throw new ApiError(r.status, 'refused', await r.text())
      return r.json()
    },
  },
}))
vi.mock('../hooks/usePreviewFlag', () => ({ usePreviewFlag: () => true }))
vi.mock('../hooks/usePreviewFlagServerSync', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/usePreviewFlagServerSync')>()),
  whenPreviewFlagSaved: () => Promise.resolve(),
}))

import { useDecisionCards } from './useDecisionCards'
import { writeDecisionCards, type DecisionCard } from '../api/decisionCards'
import { store } from '../store'

function card(id: string, openId = 'open-1'): DecisionCard {
  return {
    card_id: id.repeat(32), open_id: openId, slot: 'member-ada', owner_kind: 'bot', owner_name: 'ada',
    kind: 'choose', title: id, subtitle: '', answers: [{ id: 'go', label: 'Go', send: 'Go' }], has_later: false,
  }
}
const A = card('a'), B = card('b'), C = card('c')
const list = (cards: DecisionCard[], seq: number) => ({ epoch: 1, seq, cards })

/** A send held open until the test answers it. */
function held() {
  let settle!: (r: Response) => void
  const p = new Promise<Response>(r => { settle = r })
  return { p, ok: () => settle(new Response('{}')), refuse: (code: string, status: number) => settle(new Response(JSON.stringify({ code }), { status })) }
}

/** One held send per card. */
function hold(...cards: DecisionCard[]) {
  const sends = Object.fromEntries(cards.map(c => [c.card_id, held()]))
  post.mockImplementation((_u, b) => sends[(b as { decision: { card_id: string } }).decision.card_id].p)
  return (c: DecisionCard) => sends[c.card_id]
}

/** Mounts the hook; every render lands in *frames*: the cards' titles, a capital while its answer is on its way. */
function mount(cards: DecisionCard[], qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  get.mockImplementation(() => Promise.resolve(new Response(JSON.stringify(list(cards, 1)))))
  const frames: string[] = []
  const sent: string[] = []
  const hook: { current: ReturnType<typeof useDecisionCards> | null } = { current: null }
  function Probe() {
    const h = useDecisionCards(s => { sent.push(s.card.title) })
    hook.current = h
    frames.push(h.cards.map(c => (h.sending.has(c.card_id) ? c.title.toUpperCase() : c.title) + (c.open_id === 'open-1' ? '' : `@${c.open_id}`)).join(''))
    return null
  }
  const r = render(<Provider store={store}><QueryClientProvider client={qc}><Probe /></QueryClientProvider></Provider>)
  const press = (c: DecisionCard) => hook.current!.answer(c, 'go', 'Go')
  return { qc, frames, sent, press, now: () => frames.at(-1), hook: () => hook.current!, ...r }
}

const sentFor = (c: DecisionCard) => post.mock.calls.filter(([, b]) => (b as { decision: { card_id: string } }).decision.card_id === c.card_id).length
const gateway = (cards: DecisionCard[], seq: number) => get.mockImplementation(() => Promise.resolve(new Response(JSON.stringify(list(cards, seq)))))

describe('cards whose answer is on its way', () => {
  beforeEach(() => { post.mockReset(); get.mockClear() })

  it('keeps every pressed card in its place until its own send settles, and each leaves only when it is in', async () => {
    const send = hold(A, B)
    const m = mount([A, B, C])
    await waitFor(() => expect(m.now()).toBe('abc'))
    act(() => { m.press(A); m.press(B) })
    await waitFor(() => expect(m.now()).toBe('ABc'))
    expect(m.press(B)).toBe(false)
    // The gateway's lists drop each card as its answer comes in, before the send is answered.
    act(() => writeDecisionCards(m.qc, list([B, C], 2)))
    await waitFor(() => expect(m.now()).toBe('ABc'))
    await act(async () => { send(A).ok() })
    await waitFor(() => expect(m.now()).toBe('Bc'))
    expect(m.sent).toEqual(['a'])
    await waitFor(() => expect(sentFor(B)).toBe(1))
    act(() => writeDecisionCards(m.qc, list([C], 3)))
    // Its neighbour before it has gone, and it still stands before the one after it.
    await waitFor(() => expect(m.now()).toBe('Bc'))
    await act(async () => { send(B).ok() })
    await waitFor(() => expect(m.now()).toBe('c'))
    expect(m.sent).toEqual(['a', 'b'])
    expect(new Set(m.frames.slice(m.frames.indexOf('ABc')))).toEqual(new Set(['ABc', 'Bc', 'c']))
  })

  it('two refused sends leave both cards where they were, in the same order', async () => {
    const send = hold(A, B)
    const m = mount([A, B, C])
    await waitFor(() => expect(m.now()).toBe('abc'))
    act(() => { m.press(A); m.press(B) })
    await waitFor(() => expect(m.now()).toBe('ABc'))
    await act(async () => { send(A).refuse('checkpoint_failed', 503) })
    await waitFor(() => expect(m.now()).toBe('aBc'))
    expect(m.hook().refusal).toEqual({ card: A, refusal: { kind: 'not_sent' } })
    await act(async () => { send(B).refuse('checkpoint_failed', 503) })
    await waitFor(() => expect(m.now()).toBe('abc'))
    expect(m.sent).toEqual([])
    act(() => { expect(m.press(B)).toBe(true) })
  })

  it('a refused card a newer list had dropped keeps its place until the fresh list holds it again', async () => {
    const send = hold(A)
    const m = mount([A, B])
    await waitFor(() => expect(m.now()).toBe('ab'))
    act(() => { m.press(A) })
    act(() => writeDecisionCards(m.qc, list([B], 2)))
    await waitFor(() => expect(m.now()).toBe('Ab'))
    gateway([A, B], 3)
    await act(async () => { send(A).refuse('checkpoint_failed', 503) })
    await waitFor(() => expect(m.now()).toBe('ab'))
    expect(m.frames.slice(m.frames.indexOf('Ab'))).not.toContain('b')
  })

  it('a card refused as gone leaves the list without counting as sent', async () => {
    const send = hold(A)
    const m = mount([A, B])
    await waitFor(() => expect(m.now()).toBe('ab'))
    act(() => { m.press(A) })
    gateway([B], 2)
    await act(async () => { send(A).refuse('decision_card_not_found', 404) })
    await waitFor(() => expect(m.now()).toBe('b'))
    expect(m.sent).toEqual([])
  })

  it('never shows a sent card again, not for one frame, when a list that still holds it answered first', async () => {
    const send = hold(A)
    const m = mount([A, B])
    await waitFor(() => expect(m.now()).toBe('ab'))
    act(() => { m.press(A) })
    act(() => writeDecisionCards(m.qc, list([A, B], 2)))
    await waitFor(() => expect(m.now()).toBe('Ab'))
    const from = m.frames.length
    await act(async () => { send(A).ok() })
    await waitFor(() => expect(m.now()).toBe('b'))
    expect(m.frames.slice(from)).not.toContain('ab')
  })

  it('shows a new open of a card whose earlier open is still being answered, ready to answer', async () => {
    const send = hold(A)
    const m = mount([A])
    await waitFor(() => expect(m.now()).toBe('a'))
    act(() => { m.press(A) })
    act(() => writeDecisionCards(m.qc, list([card('a', 'open-2')], 2)))
    await waitFor(() => expect(m.now()).toBe('a@open-2'))
    // The new question takes its own press while the old one's send is still out.
    await waitFor(() => expect(sentFor(A)).toBe(1))
    post.mockImplementation(() => Promise.resolve(new Response('{}')))
    act(() => { expect(m.press(card('a', 'open-2'))).toBe(true) })
    await waitFor(() => expect(m.now()).toBe('A@open-2'))
    // What went wrong with the old question is not said of the new one.
    await act(async () => { send(A).refuse('checkpoint_failed', 503) })
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
    expect(m.hook().refusal).toBeNull()
  })

  it('fails at once with no connection, so no card waits on "Sending" and none behind it is stuck', async () => {
    onlineManager.setOnline(false)
    onTestFinished(() => { onlineManager.setOnline(true) })
    const m = mount([A, B], new QueryClient({ defaultOptions: { queries: { retry: false, networkMode: 'always' } } }))
    await waitFor(() => expect(m.now()).toBe('ab'))
    post.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')))
    act(() => { m.press(A); m.press(B) })
    await waitFor(() => expect(m.now()).toBe('AB'))
    await waitFor(() => expect(m.now()).toBe('ab'))
    expect(m.hook().refusal).toEqual({ card: B, refusal: { kind: 'not_sent' } })
  })

  it('a tray that mounts again finds the send: still on its way, not pressable, and told when it is in', async () => {
    const send = hold(A)
    const m = mount([A, B])
    await waitFor(() => expect(m.now()).toBe('ab'))
    act(() => { m.press(A) })
    m.unmount()
    const again = mount([A, B], m.qc)
    expect(again.now()).toBe('Ab')
    expect(again.press(A)).toBe(false)
    await act(async () => { send(A).ok() })
    await waitFor(() => expect(again.now()).toBe('b'))
    expect(again.sent).toEqual(['a'])
    expect(m.sent).toEqual([])
  })
})

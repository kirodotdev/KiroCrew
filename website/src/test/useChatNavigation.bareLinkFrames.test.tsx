/**
 * The navigation hook on the real chat store. A streamed frame replaces only
 * the streaming row and the array, so the hook must not read a settled link
 * row's text again on that frame or rebuild each bare link's label key. The
 * behaviour cases pin what the hook returns and posts for the inputs that
 * reach the bare-link path.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import type { UnknownAction } from '@reduxjs/toolkit'
import { api } from '../api/client'
import { resetNavLinkLabelsForTest, useChatNavigation } from '../hooks/useChatNavigation'
import chatReducer, { replaceMessages, retireSwappedRows, sseChatMessage, sseChatMessagePatchByTs } from '../store/chatSlice'
import { streamFlush } from '../store/streamFlush'
import { applyRunningState, buildMessageToDisplayIdx, createTurnGrouper } from '../pages/chat/groupDisplayItems'
import { createTestStore } from './helpers'
import type { ChatMessage } from '../types'

vi.mock('../api/client', () => ({ api: { resolveNavLinks: vi.fn() } }))

const resolve = vi.mocked(api.resolveNavLinks)
const SLOT = 'slot-1'
const FRAMES = 20
const labelFor = (url: string) => `Label for ${url}`

let counting = false
const reads = new Map<ChatMessage, number>()
let keysBuilt = 0
const stringify = JSON.stringify as (...args: unknown[]) => string

/** A row whose `content` getter counts the reads made while `counting` is on. */
function row(role: string, text: string, i: number): ChatMessage {
  const m = { role, cls: '', ts: `2026-01-01T00:00:00.${String(i).padStart(6, '0')}Z`, meta: { mid: `m${i}` } } as unknown as ChatMessage
  Object.defineProperty(m, 'content', { enumerable: true, get() { if (counting) reads.set(m, (reads.get(m) ?? 0) + 1); return text } })
  return m
}

const readsOf = (rows: ChatMessage[]) => rows.reduce((sum, m) => sum + (reads.get(m) ?? 0), 0)

const bareText = (i: number) => `See https://example.com/p${i} for details. `.repeat(3)
const markdownText = (i: number) => `Read [page ${i}](https://example.com/m${i}) first. `.repeat(3)
const plainText = 'A reply with some prose that runs on so the row has weight. '.repeat(3)

/** `n` settled rows: prompts, and replies holding a bare link, a markdown link
 *  or no link, in turn. `posts` is what the hook must send for the bare links. */
function transcript(n: number) {
  const rows: ChatMessage[] = []
  const bare: ChatMessage[] = []
  const markdown: ChatMessage[] = []
  const plain: ChatMessage[] = []
  const posts: { url: string; context: string }[] = []
  for (let i = 0; rows.length < n; i++) {
    rows.push(row('user', `Question ${i}`, 2 * i))
    if (rows.length === n) break
    const kind = i % 3
    const reply = row('assistant', kind === 0 ? bareText(i) : kind === 1 ? markdownText(i) : plainText, 2 * i + 1)
    ;(kind === 0 ? bare : kind === 1 ? markdown : plain).push(reply)
    if (kind === 0) posts.push({ url: `https://example.com/p${i}`, context: bareText(i).trim() })
    rows.push(reply)
  }
  return { rows, bare, markdown, plain, posts, users: rows.filter(m => m.role === 'user') }
}

const inBatches = <T,>(items: T[]) => Array.from({ length: Math.ceil(items.length / 20) }, (_, b) => items.slice(20 * b, 20 * b + 20))

/** One line per URL, each longer than the 150-character reach on both sides,
 *  so a bare link's context is exactly its own line. */
const linkLine = (k: number) => `${'x'.repeat(160)} https://example.com/many/${k} ${'y'.repeat(160)}`

function mount(messages: ChatMessage[]) {
  const store = createTestStore({ chat: { ...chatReducer(undefined, { type: '@@test/init' }), activeSlot: SLOT, messages } })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const group = createTurnGrouper()
  const props = () => {
    const ms = store.getState().chat.messages
    return { ms, idx: buildMessageToDisplayIdx(applyRunningState(group(ms), true)) }
  }
  const hook = renderHook(({ ms, idx }) => useChatNavigation(ms, idx), { wrapper, initialProps: props() })
  onTestFinished(() => { hook.unmount(); client.clear() })
  let seq = 0
  /** Hand the hook the store's current rows, counting only what the hook itself reads. */
  const sync = () => {
    const next = props()
    counting = true
    try { hook.rerender(next) } finally { counting = false }
  }
  return {
    result: hook.result,
    /** Dispatch `action` on the store, then hand the hook its rows. */
    apply(action: UnknownAction) {
      act(() => { store.dispatch(action) })
      sync()
    },
    /** One `streamFlush` frame, as the socket's frame buffer lands it, then a render. */
    stream(text: string) {
      seq += 1
      const s = seq
      act(() => { store.dispatch(streamFlush({ slots: [{ slot: SLOT, content: { text, seq: s, gen: 'g1', parts: [{ seq: s, text }] } }], subagents: [], recency: [] })) })
      sync()
    },
    /** Let every label batch land; each request carries at most 20 links. */
    async settle() {
      for (let i = 0; i < 100; i++) {
        await act(async () => { await vi.advanceTimersByTimeAsync(1) })
        const { links, resolving } = hook.result.current
        if (!resolving && links.every(l => l.fromMarkdown || l.label === labelFor(l.url))) return
      }
      throw new Error('labels did not settle')
    },
  }
}

const posted = () => resolve.mock.calls.map(([links]) => links)
const shown = (nav: ReturnType<typeof mount>) => nav.result.current.links.map(l => [l.url, l.label, l.msgIdx])

beforeEach(() => {
  vi.useFakeTimers()
  resetNavLinkLabelsForTest()
  reads.clear()
  keysBuilt = 0
  resolve.mockReset()
  resolve.mockImplementation(async links => ({ summaries: links.map(l => labelFor(l.url)) }))
  vi.spyOn(JSON, 'stringify').mockImplementation(((...args: unknown[]) => {
    const [value] = args
    if (counting && args.length === 1 && Array.isArray(value) && value.length === 2 && value.every(v => typeof v === 'string')) keysBuilt++
    return stringify(...args)
  }) as typeof JSON.stringify)
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('settled link rows on each streamed frame', () => {
  it.each([50, 500])('%i rows: no settled row read again and no label key built again', async n => {
    const t = transcript(n)
    const nav = mount(t.rows)
    await nav.settle()
    expect(posted()).toEqual(inBatches(t.posts))
    nav.stream('Starting the reply. ')
    reads.clear()
    keysBuilt = 0
    for (let f = 0; f < FRAMES; f++) nav.stream(`more text ${f}. `)
    const perFrame = {
      rows: n,
      bareLinkRowReads: readsOf(t.bare) / FRAMES,
      markdownLinkRowReads: readsOf(t.markdown) / FRAMES,
      otherRowReads: (readsOf(t.plain) + readsOf(t.users)) / FRAMES,
      labelKeys: keysBuilt / FRAMES,
    }
    expect(nav.result.current.links.filter(l => !l.fromMarkdown).map(l => l.label)).toEqual(t.posts.map(p => labelFor(p.url)))
    expect(resolve).toHaveBeenCalledTimes(inBatches(t.posts).length)
    expect(perFrame).toEqual({ rows: n, bareLinkRowReads: 0, markdownLinkRowReads: 0, otherRowReads: 0, labelKeys: 0 })
  })

  it('reads none of the rows left when a row is removed', async () => {
    const t = transcript(20)
    const nav = mount(t.rows)
    await nav.settle()
    reads.clear()
    keysBuilt = 0
    nav.apply(retireSwappedRows({ slot: SLOT, mids: ['m6', 'm7'] }))
    const left = t.rows.filter(m => m.meta?.mid !== 'm6' && m.meta?.mid !== 'm7')
    expect({ reads: readsOf(left), labelKeys: keysBuilt }).toEqual({ reads: 0, labelKeys: 0 })
  })

  it('reads an edited row once, on the frame it changes, whatever its link count', async () => {
    const t = transcript(20)
    const nav = mount(t.rows)
    await nav.settle()
    const noLink = row('assistant', 'Rewritten without a link.', 5)
    const oneLink = row('assistant', 'Moved to https://example.com/one-link.', 1)
    const manyLinks = row('assistant', Array.from({ length: 25 }, (_, k) => linkLine(k)).join('\n'), 7)
    const after = [...t.rows]
    after[5] = noLink
    after[1] = oneLink
    after[7] = manyLinks
    const edited = [noLink, oneLink, manyLinks]
    nav.apply(replaceMessages(after))
    const changeFrame = edited.map(m => readsOf([m]))
    await nav.settle()
    reads.clear()
    for (let f = 0; f < FRAMES; f++) nav.stream(`more text ${f}. `)
    const laterFrames = edited.map(m => readsOf([m]))
    const [none, one, many] = changeFrame
    expect({ oneLinkExtra: one - none, manyLinksExtra: many - none }).toEqual({ oneLinkExtra: 1, manyLinksExtra: 1 })
    expect(laterFrames).toEqual([0, 0, 0])
  })
})

describe('what the hook returns and posts', () => {
  it('posts nothing for a chat with no links, and returns its turns', async () => {
    const rows = [row('user', 'Hello', 0), row('assistant', plainText, 1), row('user', 'Again', 2), row('assistant', 'Short.', 3)]
    const nav = mount(rows)
    await nav.settle()
    for (let f = 0; f < 3; f++) nav.stream(`more text ${f}. `)
    expect(nav.result.current.links).toEqual([])
    expect(resolve).not.toHaveBeenCalled()
    expect(nav.result.current.sections.map(s => [s.prompt, s.response, s.msgIdx])).toEqual([['Hello', plainText, 0], ['Again', 'Short.', 2]])
  })

  it('labels a bare link that a streamed chunk adds once its segment lands', async () => {
    const t = transcript(10)
    const nav = mount(t.rows)
    await nav.settle()
    expect(posted()).toEqual([t.posts])
    nav.stream('Opening ')
    nav.stream('https://example.com/new')
    nav.stream(' now.')
    expect(nav.result.current.links).toHaveLength(t.bare.length + t.markdown.length)
    nav.apply(sseChatMessage({ slot: SLOT, role: '_segment', content: '' }))
    await nav.settle()
    expect(posted().slice(1)).toEqual([[{ url: 'https://example.com/new', context: 'Opening https://example.com/new now.' }]])
    expect(nav.result.current.links.at(-1)).toEqual({ url: 'https://example.com/new', type: 'other', label: labelFor('https://example.com/new'), msgIdx: t.rows.length })
    nav.stream('A second segment.')
    await nav.settle()
    expect(resolve).toHaveBeenCalledTimes(2)
  })

  it('posts an edited row\'s links again with their new context and keeps the others', async () => {
    const rows = [
      row('user', 'First', 0), row('assistant', 'See https://example.com/a for details.', 1),
      row('user', 'Second', 2), row('assistant', 'Also https://example.com/b here.', 3),
    ]
    const nav = mount(rows)
    await nav.settle()
    const edited = 'Moved: https://example.com/a2 and https://example.com/a'
    nav.apply(sseChatMessagePatchByTs({ slot: SLOT, ts: rows[1].ts, mid: 'm1', content: edited }))
    await nav.settle()
    expect(posted()).toEqual([
      [{ url: 'https://example.com/a', context: 'See https://example.com/a for details.' }, { url: 'https://example.com/b', context: 'Also https://example.com/b here.' }],
      [{ url: 'https://example.com/a2', context: edited }, { url: 'https://example.com/a', context: edited }],
    ])
    expect(shown(nav)).toEqual([
      ['https://example.com/a2', labelFor('https://example.com/a2'), 1],
      ['https://example.com/a', labelFor('https://example.com/a'), 1],
      ['https://example.com/b', labelFor('https://example.com/b'), 3],
    ])
  })

  it('keeps each label on its own link when an earlier row is removed', async () => {
    const rows = [
      row('user', 'First', 0), row('assistant', 'See https://example.com/a now.', 1),
      row('user', 'Second', 2), row('assistant', 'See https://example.com/b now.', 3),
      row('user', 'Third', 4), row('assistant', 'See https://example.com/c now.', 5),
    ]
    const nav = mount(rows)
    await nav.settle()
    nav.apply(retireSwappedRows({ slot: SLOT, mids: ['m2', 'm3'] }))
    await nav.settle()
    expect(resolve).toHaveBeenCalledTimes(1)
    expect(shown(nav)).toEqual([
      ['https://example.com/a', labelFor('https://example.com/a'), 1],
      ['https://example.com/c', labelFor('https://example.com/c'), 3],
    ])
    expect(nav.result.current.sections.map(s => s.prompt)).toEqual(['First', 'Third'])
  })

  it('posts every bare link of a many-link row with its own context, 20 per request', async () => {
    const text = [...Array.from({ length: 25 }, (_, k) => linkLine(k)), '[the index](https://example.com/many/index)', linkLine(0)].join('\n')
    const rows = [row('user', 'List them', 0), row('assistant', text, 1), row('user', 'And https://example.com/many/3 again', 2)]
    const nav = mount(rows)
    await nav.settle()
    const expected = Array.from({ length: 25 }, (_, k) => ({ url: `https://example.com/many/${k}`, context: linkLine(k) }))
    expect(posted()).toEqual([expected.slice(0, 20), expected.slice(20)])
    expect(nav.result.current.links.map(l => [l.url, l.label, l.msgIdx, l.fromMarkdown ?? false])).toEqual([
      ['https://example.com/many/index', 'the index', 1, true],
      ...expected.map(({ url }) => [url, labelFor(url), 1, false]),
    ])
  })
})

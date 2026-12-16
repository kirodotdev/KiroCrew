import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import React from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { SEND_ABORT_MS } from '../chat-core/transport/sendTurn'
import { __resetForTests as resetDrafts } from '../utils/chatDrafts'
import { __resetForTests as resetPasteDrafts } from '../utils/chatPasteDrafts'

const { app, mockGet, mockPost } = vi.hoisted(() => ({
  app: { name: 'app-a' },
  mockGet: vi.fn(),
  mockPost: vi.fn(),
}))

vi.mock('../app-sdk/index', () => ({
  useAppApi: () => ({ get: mockGet, post: mockPost }),
  useAppInfo: () => ({ name: app.name, version: '0', permissions: { api: ['/api/chat'], events: [] } }),
}))

interface Row { role: string; content: string }
vi.mock('../app-sdk/ChatMessageList', () => ({
  default: React.forwardRef(function MockList({ messages }: { messages: Row[] }, ref: React.Ref<unknown>) {
    React.useImperativeHandle(ref, () => ({ scrollToBottom: () => {} }), [])
    return <ol>{messages.map((message, index) => <li key={index} data-role={message.role}>{message.content}</li>)}</ol>
  }),
}))

import ChatEmbed from '../app-sdk/ChatEmbed'
import {
  __resetForTests as resetTails,
  readEmbedSendTails,
  writeEmbedSendTails,
} from '../app-sdk/embedSendTailStore'
import { hostTextDigest, type SendTail } from '../app-sdk/embedSendTails'
import { i18nT } from '../i18n/t'

let queryClient: QueryClient
const PERSISTED_TAIL_BUDGET = 8 * 1024
const input = () => screen.getByLabelText('Chat message') as HTMLTextAreaElement
const notices = () => screen.queryAllByRole('listitem').filter(row => row.getAttribute('data-role') === 'notice')

function embed(slot: string) {
  return <QueryClientProvider client={queryClient}><ChatEmbed slotKey={slot} /></QueryClientProvider>
}

async function mount(slot = 'slot-a') {
  let view!: ReturnType<typeof render>
  await act(async () => { view = render(embed(slot)) })
  return view
}

async function send(text: string) {
  await act(async () => { fireEvent.change(input(), { target: { value: text } }) })
  await act(async () => { fireEvent.click(screen.getByLabelText('Send message')) })
}

async function timeOutSend() {
  await act(async () => { await vi.advanceTimersByTimeAsync(SEND_ABORT_MS + 50) })
}

const lastSendId = () => (mockPost.mock.calls.at(-1)?.[1] as { meta?: { sendId?: string } })?.meta?.sendId

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  resetDrafts()
  resetPasteDrafts()
  resetTails()
  app.name = 'app-a'
  vi.useFakeTimers()
  vi.spyOn(console, 'warn').mockImplementation(() => {})
  Element.prototype.scrollIntoView = vi.fn()
  mockGet.mockResolvedValue({ messages: [], running: false, title: '' })
  mockPost.mockReturnValue(new Promise(() => {}))
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('ChatEmbed persisted send tails', () => {
  it('strips bulk recovery text from oversized persisted tails, keeps a bounded host proof, and keeps small recovery data', () => {
    const small: SendTail = {
      role: 'notice',
      content: 'Delivery unconfirmed',
      sendId: 'small',
      restore: { text: 'hello', before: '', after: 'hello' },
      hostProof: { text: 'hello', anchor: null, slot: 'slot-a' },
    }
    const largeText = 'x'.repeat(PERSISTED_TAIL_BUDGET)
    const oversized: SendTail = {
      role: 'notice',
      content: 'Delivery unconfirmed',
      sendId: 'large',
      restore: { text: largeText, before: '', after: largeText },
      hostProof: { text: `  ${largeText}\n`, anchor: 't-1', slot: 'slot-a' },
      restoreFiles: ['/staged/file.txt'],
      settled: false,
      hidden: false,
    }

    writeEmbedSendTails('app-a', 'slot-a', [small, oversized])

    const [storedSmall, storedLarge] = readEmbedSendTails('app-a', 'slot-a')
    expect(storedSmall).toEqual(expect.objectContaining({ restore: small.restore, hostProof: small.hostProof }))
    expect(storedSmall.restoreDropped).toBeUndefined()
    expect(storedLarge.restore).toBeUndefined()
    expect(storedLarge.hostProof).toEqual({
      anchor: 't-1',
      slot: 'slot-a',
      textDigest: hostTextDigest(largeText),
      textLength: largeText.length,
    })
    expect(storedLarge).toEqual(expect.objectContaining({
      role: 'notice',
      content: 'Delivery unconfirmed',
      sendId: 'large',
      slot: 'slot-a',
      restoreFiles: ['/staged/file.txt'],
      settled: false,
      hidden: false,
      restoreDropped: true,
    }))
    expect(oversized.restore?.text).toBe(largeText)
    expect(JSON.stringify(storedLarge).length).toBeLessThanOrEqual(PERSISTED_TAIL_BUDGET)
  })

  it('keeps a large unconfirmed send in the draft when tails and drafts share a tight quota', async () => {
    const quota = 45 * 1024
    const setItem = Storage.prototype.setItem
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (this === localStorage) {
        let nextSize = key.length + value.length
        for (let i = 0; i < localStorage.length; i++) {
          const storedKey = localStorage.key(i)
          if (storedKey && storedKey !== key) nextSize += storedKey.length + (localStorage.getItem(storedKey)?.length ?? 0)
        }
        if (nextSize > quota) throw new DOMException('full', 'QuotaExceededError')
      }
      setItem.call(this, key, value)
    })
    const text = 'x'.repeat(18 * 1024)
    const first = await mount()
    await send(text)
    await timeOutSend()
    expect(notices()).toHaveLength(1)
    expect(input().value).toBe(text)
    first.unmount()

    await mount()
    expect(notices()).toHaveLength(1)
    expect(input().value).toBe(text)
  })

  it('keeps oversized restored text under a calm line when delivery is proven after remount', async () => {
    const text = 'x'.repeat(PERSISTED_TAIL_BUDGET)
    const first = await mount()
    await send(text)
    await timeOutSend()
    const sendId = lastSendId()
    first.unmount()

    await mount()
    expect(notices()).toHaveLength(1)
    expect(input().value).toBe(text)
    mockGet.mockResolvedValue({
      messages: [{ role: 'user', content: text, cls: '', meta: { sendId } }],
      running: true,
      title: '',
    })
    await act(async () => { await vi.advanceTimersByTimeAsync(5100) })
    expect(input().value).toBe(text)
    expect(notices()).toHaveLength(1)
    expect(notices()[0].textContent).toBe(i18nT('appSdk.chatEmbed.delivery_seen_text_kept'))
    await act(async () => { fireEvent.change(input(), { target: { value: '' } }) })
    expect(notices()).toHaveLength(0)
  })

  it('an oversized host send that rejected is still proven by its text after remount', async () => {
    const text = 'z'.repeat(PERSISTED_TAIL_BUDGET + 4 * 1024)
    const onSend = vi.fn().mockRejectedValue(new Error('stale tab'))
    const hostEmbed = () => <QueryClientProvider client={queryClient}><ChatEmbed slotKey="slot-a" onSend={onSend} /></QueryClientProvider>
    const earlier = { role: 'user', content: 'earlier', cls: '', ts: 't-old' }
    mockGet.mockResolvedValue({ messages: [earlier], running: false, title: '' })
    let first!: ReturnType<typeof render>
    await act(async () => { first = render(hostEmbed()) })
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    await send(text)
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(onSend).toHaveBeenCalledWith(text, { sendId: expect.any(String) })
    expect(notices()).toHaveLength(1)
    expect(input().value).toBe(text)
    first.unmount()

    await act(async () => { render(hostEmbed()) })
    expect(notices()).toHaveLength(1)
    expect(input().value).toBe(text)
    mockGet.mockResolvedValue({
      messages: [earlier, { role: 'user', content: text, cls: '', ts: 't-new' }],
      running: false,
      title: '',
    })
    await act(async () => { await vi.advanceTimersByTimeAsync(5100) })
    expect(notices()).toHaveLength(1)
    expect(notices()[0].textContent).toBe(i18nT('appSdk.chatEmbed.delivery_seen_text_kept'))
    expect(input().value).toBe(text)
  })

  it('an oversized tail with no restored text is not marked as having dropped one', () => {
    const tail: SendTail = { role: 'notice', content: 'x'.repeat(PERSISTED_TAIL_BUDGET), sendId: 'chip' }
    writeEmbedSendTails('app-a', 'slot-a', [tail])
    expect(readEmbedSendTails('app-a', 'slot-a')[0].restoreDropped).toBeUndefined()
  })

  it('rehydrates an unconfirmed send once and retires its restored draft when the poll proves delivery', async () => {
    const first = await mount()
    await send('hello')
    await timeOutSend()
    const sendId = lastSendId()
    expect(notices()).toHaveLength(1)
    expect(input().value).toBe('hello')
    first.unmount()

    await mount()
    expect(notices()).toHaveLength(1)
    expect(input().value).toBe('hello')

    mockGet.mockResolvedValue({
      messages: [{ role: 'user', content: 'hello', cls: '', meta: { sendId } }],
      running: true,
      title: '',
    })
    await act(async () => { await vi.advanceTimersByTimeAsync(5100) })
    expect(notices()).toHaveLength(0)
    expect(input().value).toBe('')
  })

  it('a composer submit after remount clears the stored tail', async () => {
    const first = await mount()
    await send('hello')
    await timeOutSend()
    first.unmount()

    const second = await mount()
    expect(notices()).toHaveLength(1)
    mockPost.mockResolvedValue({ ok: true })
    await act(async () => { fireEvent.click(screen.getByLabelText('Send message')) })
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(notices()).toHaveLength(0)
    second.unmount()

    await mount()
    expect(notices()).toHaveLength(0)
  })

  it('does not overwrite another tab’s tail after leaving its slot', async () => {
    const view = await mount('slot-a')
    await act(async () => { view.rerender(embed('slot-b')) })
    writeEmbedSendTails('app-a', 'slot-a', [{
      role: 'notice',
      content: 'Delivery unconfirmed in another tab',
      sendId: 'other-tab-send',
    }])

    await send('message for slot B')

    expect(readEmbedSendTails('app-a', 'slot-a')).toEqual([
      expect.objectContaining({ sendId: 'other-tab-send', slot: 'slot-a' }),
    ])
  })

  it('writes an empty active-slot tail list when this tab removes its tail', async () => {
    writeEmbedSendTails('app-a', 'slot-a', [{
      role: 'notice',
      content: 'Delivery unconfirmed',
      sendId: 'active-send',
    }])
    await mount('slot-a')
    expect(notices()).toHaveLength(1)

    await send('retry')

    expect(readEmbedSendTails('app-a', 'slot-a')).toEqual([])
  })

  it('a re-prop to a slot shows the tail an earlier embed stored for it, with the text once', async () => {
    const first = await mount('slot-a')
    await send('hello')
    await timeOutSend()
    first.unmount()
    const view = await mount('slot-b')
    expect(notices()).toHaveLength(0)
    await act(async () => { view.rerender(embed('slot-a')) })
    expect(notices()).toHaveLength(1)
    expect(input().value).toBe('hello')
  })

  it('an app change on a mounted embed shows none of the old app\u2019s tails and stores none under the new app', async () => {
    const view = await mount('slot-a')
    await send('hello')
    await timeOutSend()
    expect(notices()).toHaveLength(1)
    app.name = 'app-b'
    await act(async () => { view.rerender(embed('slot-a')) })
    expect(notices()).toHaveLength(0)
    view.unmount()
    const otherApp = await mount('slot-a')
    expect(notices()).toHaveLength(0)
    otherApp.unmount()
    app.name = 'app-a'
    await mount('slot-a')
    expect(notices()).toHaveLength(1)
  })

  it('a round trip through another app keeps the first app\u2019s stored tail on a slot left before it', async () => {
    const view = await mount('slot-a1')
    await send('hello')
    await timeOutSend()
    expect(readEmbedSendTails('app-a', 'slot-a1')).toHaveLength(1)
    await act(async () => { view.rerender(embed('slot-a2')) })
    app.name = 'app-b'
    await act(async () => { view.rerender(embed('slot-b1')) })
    app.name = 'app-a'
    await act(async () => { view.rerender(embed('slot-a2')) })
    await send('message on a2')
    expect(readEmbedSendTails('app-a', 'slot-a1')).toHaveLength(1)
  })

  it('a send on another slot keeps the first slot\u2019s tail', async () => {
    const view = await mount('slot-a')
    await send('hello')
    await timeOutSend()
    await act(async () => { view.rerender(embed('slot-b')) })
    await send('other')
    await act(async () => { view.rerender(embed('slot-a')) })
    expect(notices()).toHaveLength(1)
    expect(input().value).toBe('hello')
    view.unmount()
    await mount('slot-a')
    expect(notices()).toHaveLength(1)
  })

  it('keeps stored tails isolated by app and slot', async () => {
    const first = await mount('slot-a')
    await send('hello')
    await timeOutSend()
    expect(notices()).toHaveLength(1)
    first.unmount()

    app.name = 'app-b'
    const otherApp = await mount('slot-a')
    expect(notices()).toHaveLength(0)
    otherApp.unmount()

    app.name = 'app-a'
    const otherSlot = await mount('slot-b')
    expect(notices()).toHaveLength(0)
    otherSlot.unmount()

    await mount('slot-a')
    expect(notices()).toHaveLength(1)
  })
})

/**
 * Home / End on macOS in the two textarea composers: the dashboard's default
 * one (`ChatInput`) and the app embed's (`ChatEmbed`). The rich-text composer's
 * half is composerLineEdge.test.tsx.
 */
import { useState } from 'react'
import { act, createEvent, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderWithProviders } from './helpers'
import type { PasteBlock } from '../utils/pasteTokens'

vi.mock('../app-sdk/index', async importOriginal => ({
  ...await importOriginal<typeof import('../app-sdk/index')>(),
  useAppApi: () => ({
    get: vi.fn().mockResolvedValue({ messages: [], running: false, title: '' }),
    post: vi.fn().mockResolvedValue({ ok: true }),
  }),
  useAppInfo: () => ({ name: 'test-app', version: '0', permissions: { api: ['/api/chat'], events: [] } }),
}))
vi.mock('../app-sdk/ChatMessageList', () => ({
  default: () => <div data-testid="chat-message-list" />,
}))

import ChatEmbed from '../app-sdk/ChatEmbed'
import ChatInput from '../components/ChatInput'

const block: PasteBlock = { id: 'p1', seq: 1, lines: 40, content: 'one\ntwo' }
const token = '[ Paste #1 · 40 lines ]'

// happy-dom has no layout. The stub does what Chromium does with a focused
// textarea, moving that textarea's own caret, on rows `ROW` characters wide.
const ROW = 10
function stubLineBoundary() {
  const modify = vi.fn((alter: string, direction: string) => {
    const ta = document.activeElement as HTMLTextAreaElement
    const back = ta.selectionDirection === 'backward'
    const focus = back ? ta.selectionStart : ta.selectionEnd
    const anchor = back ? ta.selectionEnd : ta.selectionStart
    const row = Math.floor(focus / ROW) * ROW
    const edge = direction === 'backward' ? row : Math.min(row + ROW, ta.value.length)
    if (alter === 'move') ta.setSelectionRange(edge, edge)
    else ta.setSelectionRange(Math.min(anchor, edge), Math.max(anchor, edge), edge < anchor ? 'backward' : 'forward')
  })
  Object.defineProperty(Selection.prototype, 'modify', { value: modify, configurable: true, writable: true })
  return modify
}

function Host({ initial, blocks }: { initial: string; blocks: PasteBlock[] }) {
  const [value, setValue] = useState(initial)
  return <ChatInput value={value} onChange={setValue} onSend={vi.fn()} pasteBlocks={blocks} onPasteBlocksChange={vi.fn()} />
}

function mount(initial: string, caret: number, blocks: PasteBlock[] = []) {
  renderWithProviders(<Host initial={initial} blocks={blocks} />)
  const ta = screen.getByLabelText<HTMLTextAreaElement>('Message input')
  act(() => ta.focus())
  ta.setSelectionRange(caret, caret)
  return ta
}

function press(ta: HTMLElement, init: KeyboardEventInit) {
  const event = createEvent.keyDown(ta, init)
  fireEvent(ta, event)
  return event
}

const range = (ta: HTMLTextAreaElement) => [ta.selectionStart, ta.selectionEnd]

beforeEach(() => {
  localStorage.clear()
  vi.spyOn(navigator, 'platform', 'get').mockReturnValue('MacIntel')
  vi.spyOn(navigator, 'maxTouchPoints', 'get').mockReturnValue(0)
})

afterEach(() => {
  vi.restoreAllMocks()
  delete (Selection.prototype as { modify?: unknown }).modify
})

describe('textarea composer Home / End on macOS', () => {
  it('moves the caret to the start and end of its visual line', () => {
    stubLineBoundary()
    const ta = mount('0123456789abcdefghijKLM', 14)
    expect(press(ta, { key: 'Home' }).defaultPrevented).toBe(true)
    expect(range(ta)).toEqual([10, 10])
    expect(press(ta, { key: 'End' }).defaultPrevented).toBe(true)
    expect(range(ta)).toEqual([20, 20])
  })

  it('extends the selection with Shift', () => {
    stubLineBoundary()
    const ta = mount('hello you', 6)
    press(ta, { key: 'Home', shiftKey: true })
    expect(range(ta)).toEqual([0, 6])
    ta.setSelectionRange(6, 6)
    press(ta, { key: 'End', shiftKey: true })
    expect(range(ta)).toEqual([6, 9])
  })

  // Asserted with no frame in between: a letter typed right after the key must
  // not land in the token.
  it.each([
    ['Home', false, 29, [4, 4]],
    ['End', false, 2, [27, 27]],
    ['Home', true, 29, [4, 29]],
    ['End', true, 2, [2, 27]],
  ])('%s (shift: %s) landing inside a paste token snaps out of it at once', (key, shiftKey, caret, expected) => {
    stubLineBoundary()
    const ta = mount(`pre ${token} post`, caret, [block])
    press(ta, { key, shiftKey })
    expect(range(ta)).toEqual(expected)
  })

  it.each([
    ['Cmd is held', () => {}, { metaKey: true }],
    ['an IME is composing', () => {}, { isComposing: true }],
    ['the platform is not macOS', () => { vi.spyOn(navigator, 'platform', 'get').mockReturnValue('Win32') }, {}],
    ['the browser is Firefox', () => { vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue('Mozilla/5.0 Gecko/20100101 Firefox/140.0') }, {}],
  ])('leaves the key native when %s', (_label, arrange, init) => {
    arrange()
    const modify = stubLineBoundary()
    const ta = mount('hello you', 6)
    expect(press(ta, { key: 'Home', ...init }).defaultPrevented).toBe(false)
    expect(modify).not.toHaveBeenCalled()
  })

  it('leaves the key native when the engine has no Selection.modify', () => {
    Object.defineProperty(Selection.prototype, 'modify', { value: undefined, configurable: true, writable: true })
    const ta = mount('hello you', 6)
    expect(press(ta, { key: 'Home' }).defaultPrevented).toBe(false)
    expect(range(ta)).toEqual([6, 6])
  })

  it('works in the app embed composer too', async () => {
    stubLineBoundary()
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={client}><ChatEmbed slotKey="slot-1" /></QueryClientProvider>)
    const ta = await screen.findByLabelText<HTMLTextAreaElement>('Chat message')
    fireEvent.change(ta, { target: { value: 'hello you' } })
    act(() => ta.focus())
    ta.setSelectionRange(6, 6)
    expect(press(ta, { key: 'Home' }).defaultPrevented).toBe(true)
    expect(range(ta)).toEqual([0, 0])
    press(ta, { key: 'End' })
    expect(range(ta)).toEqual([9, 9])
  })
})

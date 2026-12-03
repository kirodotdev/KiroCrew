/**
 * ChatEmbed keeps its unsent draft and paste chips in the per-slot stores the
 * full chat uses (`chatDrafts`, `chatPasteDrafts`), so a slot moved from the
 * embed to `ChatPanel`, or an embed mounted again, keeps a live chip.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useEffect, useState } from 'react'
import { render, screen, act, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { loadDrafts, saveDrafts, setDraft } from '../utils/chatDrafts'
import { loadPasteDrafts, savePasteDrafts, setPasteDraft } from '../utils/chatPasteDrafts'
import { formatToken, type PasteBlock } from '../utils/pasteTokens'

const mockGet = vi.fn()
const mockPost = vi.fn()

vi.mock('../app-sdk/index', () => ({
  useAppApi: () => ({ get: mockGet, post: mockPost }),
  useAppInfo: () => ({ name: 'test-app', version: '0', permissions: { api: ['/api/chat'], events: [] } }),
}))
vi.mock('../app-sdk/ChatMessageList', () => ({
  default: () => <div data-testid="chat-message-list" />,
}))

import ChatEmbed from '../app-sdk/ChatEmbed'

const BLOCK: PasteBlock = { id: 'p1', seq: 1, lines: 20, content: Array.from({ length: 20 }, (_, i) => `line ${i}`).join('\n') }

function park(slot: string, text: string, blocks: PasteBlock[]) {
  const drafts = loadDrafts()
  setDraft(drafts, slot, text)
  saveDrafts(drafts)
  const pastes = loadPasteDrafts()
  setPasteDraft(pastes, slot, blocks)
  savePasteDrafts(pastes)
}

describe('ChatEmbed per-slot draft', () => {
  let queryClient: QueryClient
  beforeEach(() => {
    vi.clearAllMocks()
    vi.useFakeTimers()
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    mockGet.mockResolvedValue({ messages: [], running: false, title: '' })
    mockPost.mockResolvedValue({ ok: true, dispatched: true })
  })
  afterEach(() => { vi.useRealTimers() })

  const ui = (slot: string) => <QueryClientProvider client={queryClient}><ChatEmbed slotKey={slot} /></QueryClientProvider>
  async function mount(slot: string) {
    let view!: ReturnType<typeof render>
    await act(async () => { view = render(ui(slot)) })
    await act(async () => { vi.advanceTimersByTime(100) })
    return view
  }
  const editor = () => screen.getByRole<HTMLTextAreaElement>('textbox', { name: /chat message/i })

  it('shows the chip the full chat parked for the slot and sends its pasted text', async () => {
    const token = formatToken(BLOCK)
    park('slot-1', `see ${token}`, [BLOCK])
    await mount('slot-1')
    expect(editor().value).toBe(`see ${token}`)
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /send message/i })) })
    expect(mockPost).toHaveBeenCalledTimes(1)
    expect(mockPost.mock.calls[0][1].message).toContain('line 19')
    // The send clears the slot's stored draft, as the full chat's send does.
    expect(loadDrafts()['slot-1']).toBeUndefined()
    expect(loadPasteDrafts()['slot-1']).toBeUndefined()
  })

  it('a draft typed in the embed is there when the embed mounts again', async () => {
    const token = formatToken(BLOCK)
    park('slot-1', token, [BLOCK])
    const view = await mount('slot-1')
    fireEvent.change(editor(), { target: { value: `${token} and more` } })
    view.unmount()
    expect(loadDrafts()['slot-1']).toBe(`${token} and more`)
    expect(loadPasteDrafts()['slot-1']).toEqual([BLOCK])
    await mount('slot-1')
    expect(editor().value).toBe(`${token} and more`)
  })

  it('picks up a draft the leaving surface saves on unmount in the same commit', async () => {
    const token = formatToken(BLOCK)
    // Like the full chat: it parks the slot's draft in its unmount cleanup,
    // which runs after the embed replacing it has rendered.
    function Leaving() {
      useEffect(() => () => park('slot-1', `from the full chat ${token}`, [BLOCK]), [])
      return null
    }
    const view = render(<QueryClientProvider client={queryClient}><Leaving /></QueryClientProvider>)
    await act(async () => { view.rerender(ui('slot-1')) })
    expect(editor().value).toBe(`from the full chat ${token}`)
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /send message/i })) })
    expect(mockPost.mock.calls[0][1].message).toContain('line 19')
  })

  it('a surface replacing the embed in the same commit reads the latest draft while it renders', async () => {
    const token = formatToken(BLOCK)
    park('slot-1', token, [BLOCK])
    const view = await mount('slot-1')
    fireEvent.change(editor(), { target: { value: `${token} typed just now` } })
    // Like the full chat: it reads the stores during its first render.
    const seen: { text?: string; pastes?: PasteBlock[] } = {}
    function Receiving() {
      useState(() => { seen.text = loadDrafts()['slot-1']; seen.pastes = loadPasteDrafts()['slot-1']; return null })
      return null
    }
    view.rerender(<QueryClientProvider client={queryClient}><Receiving /></QueryClientProvider>)
    expect(seen).toEqual({ text: `${token} typed just now`, pastes: [BLOCK] })
  })

  it('a slot change to an empty slot keeps the draft, writing the next edit to the new slot', async () => {
    const view = await mount('slot-1')
    fireEvent.change(editor(), { target: { value: 'slot one text' } })
    await act(async () => { view.rerender(ui('slot-2')) })
    expect(editor().value).toBe('slot one text')
    expect(loadDrafts()['slot-1']).toBe('slot one text')
    expect(loadDrafts()['slot-2']).toBeUndefined()
    fireEvent.change(editor(), { target: { value: 'edited' } })
    view.unmount()
    expect(loadDrafts()['slot-1']).toBe('slot one text')
    expect(loadDrafts()['slot-2']).toBe('edited')
  })

  it('a slot change to a slot holding a draft shows that draft and never writes over it', async () => {
    const token = formatToken(BLOCK)
    park('slot-2', `slot two ${token}`, [BLOCK])
    const view = await mount('slot-1')
    fireEvent.change(editor(), { target: { value: 'slot one text' } })
    await act(async () => { view.rerender(ui('slot-2')) })
    expect(editor().value).toBe(`slot two ${token}`)
    expect(loadDrafts()['slot-1']).toBe('slot one text')
    expect(loadDrafts()['slot-2']).toBe(`slot two ${token}`)
    expect(loadPasteDrafts()['slot-2']).toEqual([BLOCK])
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /send message/i })) })
    expect(mockPost.mock.calls[0][1].message).toContain('line 19')
    expect(loadDrafts()['slot-1']).toBe('slot one text')
  })

  it('a text-only edit refreshes the chip block\'s retention with the text\'s', async () => {
    const day = 24 * 60 * 60 * 1000
    const start = new Date('2026-01-01T00:00:00Z').getTime()
    vi.setSystemTime(start)
    const token = formatToken(BLOCK)
    park('slot-1', token, [BLOCK])
    vi.setSystemTime(start + 29 * day)
    const view = await mount('slot-1')
    fireEvent.change(editor(), { target: { value: `${token} more` } })
    view.unmount()
    vi.setSystemTime(start + 31 * day)
    expect(loadDrafts()['slot-1']).toBe(`${token} more`)
    expect(loadPasteDrafts()['slot-1']).toEqual([BLOCK])
  })

  it('the first text-only edit after a slot switch saves the kept chip block to the new slot', async () => {
    const token = formatToken(BLOCK)
    park('slot-1', token, [BLOCK])
    const view = await mount('slot-1')
    await act(async () => { view.rerender(ui('slot-2')) })
    fireEvent.change(editor(), { target: { value: `${token} more` } })
    view.unmount()
    expect(loadPasteDrafts()['slot-2']).toEqual([BLOCK])
    await mount('slot-2')
    expect(editor().value).toBe(`${token} more`)
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /send message/i })) })
    expect(mockPost.mock.calls[0][1].message).toContain('line 19')
    expect(loadDrafts()['slot-2']).toBeUndefined()
    expect(loadPasteDrafts()['slot-2']).toBeUndefined()
  })
})

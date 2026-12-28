/**
 * The side panel's Pinned memory item: every pin of the chat, whole, newest
 * first, with the pin a chat line asked for brought into view; nothing at all
 * when the chat pins nothing or the preview is off.
 */
import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { store } from '../../store'
import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { i18nT } from '../../i18n/t'
import PinnedMemoryTab, { findPinnedMemory, openPinnedMemory } from './PinnedMemoryTab'

const SLOT = 'chat-pm'

function renderTab(qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <PinnedMemoryTab slot={SLOT} />
      </QueryClientProvider>
    </Provider>,
  )
}

const LONG = 'every command a person has to run by hand goes in a run card. '.repeat(12).trim()

afterEach(() => { vi.restoreAllMocks() })

describe('the Pinned memory item', () => {
  it('lists each pin whole, newest first, as the route sends them', async () => {
    vi.spyOn(api, 'chatPinnedMemory').mockResolvedValue({ enabled: true, pins: [
      { kind: 'fact', id: 'pref.lang', pinned_at: 20, text: 'reply in Chinese' },
      { kind: 'lesson', id: 'lesson.1', pinned_at: 10, text: LONG },
    ] })
    renderTab()
    const entries = await screen.findAllByTestId('pinned-memory-entry')
    expect(entries.map(e => e.textContent)).toEqual(['reply in Chinese', LONG])
    // Long text wraps inside the panel, which scrolls; nothing is cut.
    expect(entries[1]).toHaveClass('whitespace-pre-wrap', 'break-words')
    expect(entries[1]).not.toHaveClass('truncate')
  })

  it('reads again after the first read when a refresh lands while it is out', async () => {
    let answerFirst: (v: { enabled: true; pins: { kind: 'fact'; id: string; pinned_at: number; text: string }[] }) => void = () => {}
    const old = { kind: 'fact' as const, id: 'pref.lang', pinned_at: 20, text: 'reply in Chinese' }
    const added = { kind: 'fact' as const, id: 'pref.tone', pinned_at: 30, text: 'keep it short' }
    const read = vi.spyOn(api, 'chatPinnedMemory')
      .mockReturnValueOnce(new Promise(done => { answerFirst = done }))
      .mockResolvedValueOnce({ enabled: true, pins: [added, old] })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    renderTab(qc)
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
    // A pin lands while the first read is still out; that read answers from before it.
    await act(async () => { void qc.invalidateQueries({ queryKey: ['chat-pinned-memory', SLOT] }) })
    await act(async () => { answerFirst({ enabled: true, pins: [old] }) })
    await waitFor(() => expect(screen.getAllByTestId('pinned-memory-entry')).toHaveLength(2))
    expect(read).toHaveBeenCalledTimes(2)
  })

  it('keeps the list on screen while it reads it again', async () => {
    const read = vi.spyOn(api, 'chatPinnedMemory').mockResolvedValueOnce({ enabled: true, pins: [
      { kind: 'fact', id: 'pref.lang', pinned_at: 20, text: 'reply in Chinese' },
    ] }).mockReturnValueOnce(new Promise(() => {}))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    renderTab(qc)
    await screen.findByTestId('pinned-memory-entry')
    await act(async () => { void qc.invalidateQueries({ queryKey: ['chat-pinned-memory', SLOT] }) })
    expect(read).toHaveBeenCalledTimes(2)
    expect(screen.getByTestId('pinned-memory-entry')).toHaveTextContent('reply in Chinese')
  })

  it('measures the edge fades again when the pins change', async () => {
    // The list's box keeps its size while pins come and go, so only its
    // content height moves: 40px a pin in a 100px box.
    const proto = HTMLOListElement.prototype
    const scroll = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollHeight')
    const client = Object.getOwnPropertyDescriptor(Element.prototype, 'clientHeight')
    Object.defineProperty(proto, 'scrollHeight', { configurable: true, get(this: HTMLOListElement) { return this.children.length * 40 } })
    Object.defineProperty(proto, 'clientHeight', { configurable: true, get: () => 100 })
    onTestFinished(() => {
      delete (proto as unknown as Record<string, unknown>).scrollHeight
      delete (proto as unknown as Record<string, unknown>).clientHeight
      if (scroll) Object.defineProperty(Element.prototype, 'scrollHeight', scroll)
      if (client) Object.defineProperty(Element.prototype, 'clientHeight', client)
    })
    const one = { kind: 'fact' as const, id: 'pref.lang', pinned_at: 20, text: 'reply in Chinese' }
    const many = [1, 2, 3, 4].map(n => ({ kind: 'fact' as const, id: `f.${n}`, pinned_at: 20 + n, text: `pin ${n}` }))
    vi.spyOn(api, 'chatPinnedMemory')
      .mockResolvedValueOnce({ enabled: true, pins: [one] })
      .mockResolvedValueOnce({ enabled: true, pins: [...many, one] })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    renderTab(qc)
    await screen.findByTestId('pinned-memory-entry')
    expect(screen.queryByTestId('pinned-memory-fade-bottom')).toBeNull()
    await act(async () => { await qc.invalidateQueries({ queryKey: ['chat-pinned-memory', SLOT] }) })
    await waitFor(() => expect(screen.getAllByTestId('pinned-memory-entry')).toHaveLength(5))
    expect(screen.getByTestId('pinned-memory-fade-bottom')).toBeInTheDocument()
  })

  it('says a failed read in a notice the person can close, never as no pins', async () => {
    vi.spyOn(api, 'chatPinnedMemory').mockRejectedValue(new Error('pinned memory could not be read; try again'))
    const { container } = renderTab()
    const notice = await screen.findByTestId('pinned-memory-error')
    expect(notice).toHaveTextContent(i18nT('components.pinnedMemoryPanel.load_failed'))
    fireEvent.click(within(notice).getByRole('button', { name: /dismiss/i }))
    await vi.waitFor(() => expect(container).toBeEmptyDOMElement())
  })

  it('takes a chat the gateway has not registered yet (404) for no pins, not a fault', async () => {
    vi.spyOn(api, 'chatPinnedMemory').mockRejectedValue(new ApiError(404, 'not found', '{"code":"slot_not_found"}'))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { container } = renderTab(qc)
    await waitFor(() => expect(qc.getQueryState(['chat-pinned-memory', SLOT])?.status).toBe('error'))
    expect(container).toBeEmptyDOMElement()
  })

  it('keeps the last good list on screen when a read again fails', async () => {
    vi.spyOn(api, 'chatPinnedMemory')
      .mockResolvedValueOnce({ enabled: true, pins: [{ kind: 'fact', id: 'pref.lang', pinned_at: 20, text: 'reply in Chinese' }] })
      .mockRejectedValueOnce(new Error('pinned memory could not be read; try again'))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    renderTab(qc)
    await screen.findByTestId('pinned-memory-entry')
    await act(async () => { await qc.refetchQueries({ queryKey: ['chat-pinned-memory', SLOT] }) })
    expect(await screen.findByTestId('pinned-memory-error')).toBeInTheDocument()
    expect(screen.getByTestId('pinned-memory-entry')).toHaveTextContent('reply in Chinese')
  })

  it('draws nothing while the preview is off or the chat pins nothing', async () => {
    const read = vi.spyOn(api, 'chatPinnedMemory').mockResolvedValue({ enabled: false, pins: [] })
    const { container } = renderTab()
    await vi.waitFor(() => expect(read).toHaveBeenCalledWith(SLOT, expect.any(AbortSignal)))
    expect(container).toBeEmptyDOMElement()
  })

  it('brings the pin a chat line opened into view and focuses it', async () => {
    vi.spyOn(api, 'chatPinnedMemory').mockResolvedValue({ enabled: true, pins: [
      { kind: 'fact', id: 'pref.lang', pinned_at: 20, text: 'reply in Chinese' },
      { kind: 'lesson', id: 'lesson.1', pinned_at: 10, text: LONG },
    ] })
    const scrolled = vi.fn()
    const before = Element.prototype.scrollIntoView
    Element.prototype.scrollIntoView = scrolled
    onTestFinished(() => { Element.prototype.scrollIntoView = before })
    openPinnedMemory(store.dispatch, SLOT, SLOT, { kind: 'lesson', id: 'lesson.1' })
    renderTab()
    const entries = await screen.findAllByTestId('pinned-memory-entry')
    await vi.waitFor(() => expect(document.activeElement).toBe(entries[1]))
    expect(entries[1]).toHaveAttribute('data-revealed', 'true')
    expect(entries[0]).not.toHaveAttribute('data-revealed')
    expect(scrolled).toHaveBeenCalled()
    // Taken once: the tab shown again later moves nothing.
    scrolled.mockClear()
    const again = renderTab()
    await again.findAllByTestId('pinned-memory-entry')
    expect(scrolled).not.toHaveBeenCalled()
  })
})

describe('findPinnedMemory', () => {
  const pins = [{ kind: 'lesson', id: 'lesson.1', pinned_at: 1, text: 'one two three' }]
  it('matches by the ref the row carries, and nothing without one', () => {
    expect(findPinnedMemory({ memory: { kind: 'lesson', id: 'lesson.1' } }, pins)).toBe(pins[0])
    expect(findPinnedMemory({ memory: { kind: 'fact', id: 'lesson.1' } }, pins)).toBeNull()
    expect(findPinnedMemory({}, pins)).toBeNull()
  })
})

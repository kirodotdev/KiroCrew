/**
 * The side panel's Pinned memory item: every pin of the chat, whole, newest
 * first, with the pin a chat line asked for brought into view; nothing at all
 * when the chat pins nothing or the preview is off.
 */
import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { store } from '../../store'
import { api } from '../../api/client'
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

  it('says a failed read in a notice the person can close, never as no pins', async () => {
    vi.spyOn(api, 'chatPinnedMemory').mockRejectedValue(new Error('pinned memory could not be read; try again'))
    const { container } = renderTab()
    const notice = await screen.findByTestId('pinned-memory-error')
    expect(notice).toHaveTextContent(i18nT('components.pinnedMemoryPanel.load_failed'))
    fireEvent.click(within(notice).getByRole('button', { name: /dismiss/i }))
    await vi.waitFor(() => expect(container).toBeEmptyDOMElement())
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
    await vi.waitFor(() => expect(read).toHaveBeenCalledWith(SLOT))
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
  const pins = [{ kind: 'lesson', id: 'lesson.1', pinned_at: 1, text: 'one  two three' }]
  it('matches by ref, else by the text an older row quoted', () => {
    expect(findPinnedMemory({ memory: { kind: 'lesson', id: 'lesson.1' }, text: '' }, pins)).toBe(pins[0])
    expect(findPinnedMemory({ memory: { kind: 'fact', id: 'lesson.1' }, text: 'one' }, pins)).toBeNull()
    expect(findPinnedMemory({ text: 'one two\u2026' }, pins)).toBe(pins[0])
    expect(findPinnedMemory({ text: 'one two three' }, pins)).toBe(pins[0])
    expect(findPinnedMemory({ text: 'two' }, pins)).toBeNull()
    expect(findPinnedMemory({ text: '\u2026' }, pins)).toBeNull()
  })

  it('opens no pin a whole quote does not equal, nor a start two pins share', () => {
    const two = [
      { kind: 'fact', id: 'a', pinned_at: 2, text: 'ship tomorrow' },
      { kind: 'fact', id: 'b', pinned_at: 1, text: 'ship' },
    ]
    expect(findPinnedMemory({ text: 'ship' }, two)).toBe(two[1])
    expect(findPinnedMemory({ text: 'ship\u2026' }, two)).toBeNull()
    expect(findPinnedMemory({ text: 'ship tom\u2026' }, two)).toBe(two[0])
  })
})

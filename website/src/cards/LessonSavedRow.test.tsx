/**
 * A lesson the agent saved, drawn as one quiet row with a link to the Memory
 * page: the row reads its reference off the card meta, words an enrichment as
 * "updated", and a malformed row draws nothing.
 */
import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { OPEN_DELAY_MS } from '../components/InstantTip'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { store as reduxStore } from '../store'
import { api } from '../api/client'
import { i18next } from '../i18n/all'
import { i18nT } from '../i18n/t'
import { panelStripOf } from '../hooks/usePanelTabs'
import PinnedMemoryTab, { openPinnedMemory, PINNED_MEMORY_VIEW, PinnedMemoryRevealContext } from '../pages/chat/PinnedMemoryTab'
import ConversationCard, { readLessonSavedRef, readPinnedMemoryRef } from './ConversationCard'
import { defaultMessageRenderers, resolveRenderer } from '../app-sdk/messageRenderers'
import { LESSONS_ROUTE, lessonsRoute } from './LessonSavedRow'
import type { ChatMessage } from '../types'

const SLOT = 'chat-1'

function row(card: Record<string, unknown>): ChatMessage {
  return {
    role: 'card',
    content: 'Lesson saved: always use pnpm',
    cls: 'msg msg-card',
    ts: '2026-10-14T10:00:00Z',
    meta: { mid: 'm-1', card: { surface: 'lesson', id: 'l1', slot: SLOT, rule: 'always use pnpm', status: 'inserted', ...card } },
  }
}

const chatPageReveal = (slot: string, pin: { kind: string; id: string }) => openPinnedMemory(reduxStore.dispatch, slot, null, pin)

function renderRow(message: ChatMessage, { host = true } = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={reduxStore}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <PinnedMemoryRevealContext.Provider value={host ? chatPageReveal : null}>
            <ConversationCard message={message} slot={SLOT} />
          </PinnedMemoryRevealContext.Provider>
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

describe('reading the row', () => {
  it('reads a lesson row and nothing else', () => {
    expect(readLessonSavedRef(row({}))).toEqual({ surface: 'lesson', id: 'l1', slot: SLOT, rule: 'always use pnpm', status: 'saved' })
    expect(readLessonSavedRef(row({ status: 'enriched' }))?.status).toBe('updated')
    expect(readLessonSavedRef({ role: 'card', meta: { card: { surface: 'self', id: 'x', rule: 'r' } } })).toBeNull()
    expect(readLessonSavedRef({ role: 'notice', meta: { card: { surface: 'lesson', id: 'x', rule: 'r' } } })).toBeNull()
    expect(readLessonSavedRef(row({ rule: '' }))).toBeNull()
    expect(readLessonSavedRef(row({ id: '' }))).toBeNull()
  })

  it('keeps the saved lesson key only in its own shape', () => {
    expect(readLessonSavedRef(row({ key: 'lesson.0123456789ab' }))?.key).toBe('lesson.0123456789ab')
    for (const key of ['pref.theme', 'lesson.XYZ', 'lesson.0123456789ab&focus=x', 7]) {
      expect(readLessonSavedRef(row({ key }))).not.toHaveProperty('key')
    }
  })

  it('keeps only portable named stores and includes them in the lesson link', () => {
    const store = 'member-reviewer-abc'
    expect(readLessonSavedRef(row({ store }))?.store).toBe(store)
    for (const invalid of [null, '', 7, '../other', 'two/stores', 'Uppercase', '-leading', 'trailing-', 'a'.repeat(81), 'con', 'lpt1']) {
      expect(readLessonSavedRef(row({ store: invalid }))).not.toHaveProperty('store')
    }
    renderRow(row({ key: 'lesson.0123456789ab', store }))
    expect(screen.getByTestId('lesson-saved-review')).toHaveAttribute('href', `${LESSONS_ROUTE}&lesson=lesson.0123456789ab&store=${store}`)
    expect(lessonsRoute('lesson.0123456789ab', '')).toBe(`${LESSONS_ROUTE}&lesson=lesson.0123456789ab`)
  })

  it('links to the saved lesson when its key is known', () => {
    renderRow(row({ key: 'lesson.0123456789ab' }))
    expect(screen.getByTestId('lesson-saved-review')).toHaveAttribute('href', lessonsRoute('lesson.0123456789ab'))
    expect(lessonsRoute('lesson.0123456789ab')).toBe(`${LESSONS_ROUTE}&lesson=lesson.0123456789ab`)
  })
})

describe('the full rule in a tip, not a native title', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  const full = () => i18nT('components.lessonSaved.saved', { rule: 'always use pnpm' })

  it('carries no native title, which the desktop app may not paint', () => {
    renderRow(row({}))
    expect(screen.getByTestId('lesson-saved-row').querySelector('[title]')).toBeNull()
  })

  it('shows the full rule on hover after the intent delay and hides it on leave', () => {
    renderRow(row({}))
    const pill = screen.getByTestId('lesson-saved-pill')
    fireEvent.mouseEnter(pill)
    expect(screen.queryByRole('tooltip')).toBeNull()
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    expect(screen.getByRole('tooltip')).toHaveTextContent(full())
    fireEvent.mouseLeave(pill)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('shows on keyboard focus of the link and closes on Escape', () => {
    renderRow(row({}))
    fireEvent.focus(screen.getByTestId('lesson-saved-review'))
    expect(screen.getByRole('tooltip')).toHaveTextContent(full())
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('describes the link by the full rule while the tip is closed', () => {
    renderRow(row({}))
    expect(screen.getByRole('link', { name: i18nT('components.lessonSaved.review'), description: full() })).toBeInTheDocument()
  })
})

describe('the row', () => {
  it('names the saved rule and links to the lessons', () => {
    renderRow(row({}))
    const el = screen.getByTestId('lesson-saved-row')
    expect(el).toHaveAttribute('data-lesson-status', 'saved')
    expect(screen.getByTestId('lesson-saved-text')).toHaveTextContent(
      i18nT('components.lessonSaved.saved', { rule: 'always use pnpm' }),
    )
    const link = screen.getByTestId('lesson-saved-review')
    expect(link).toHaveTextContent(i18nT('components.lessonSaved.review'))
    expect(link).toHaveAttribute('href', LESSONS_ROUTE)
  })

  it('words an enrichment as an update', () => {
    renderRow(row({ status: 'enriched' }))
    expect(screen.getByTestId('lesson-saved-row')).toHaveAttribute('data-lesson-status', 'updated')
    expect(screen.getByTestId('lesson-saved-text')).toHaveTextContent(
      i18nT('components.lessonSaved.updated', { rule: 'always use pnpm' }),
    )
  })

  it('draws nothing for a malformed lesson row', () => {
    renderRow(row({ rule: 42 }))
    expect(screen.queryByTestId('lesson-saved-row')).toBeNull()
  })
})

function pinnedRow({ memory, ...card }: Record<string, unknown>): ChatMessage {
  return {
    role: 'card',
    content: 'Pinned: reply in Chinese',
    cls: 'msg msg-card',
    ts: '2026-12-03T10:00:00Z',
    meta: { mid: 'm-2', kind: 'pinned_memory_notice', ...(memory ? { memory } : {}), card: { surface: 'pinned', id: 'p1', slot: SLOT, text: 'reply in Chinese', status: 'pinned', ...card } },
  }
}

describe('a pinned memory change, a plain line', () => {
  it('reads a pinned row, its change, and nothing malformed', () => {
    expect(readPinnedMemoryRef(pinnedRow({}))).toEqual({ surface: 'pinned', id: 'p1', slot: SLOT, text: 'reply in Chinese', status: 'pinned' })
    expect(readPinnedMemoryRef(pinnedRow({ status: 'unpinned' }))?.status).toBe('unpinned')
    // A notice a send gives names no memory text.
    expect(readPinnedMemoryRef(pinnedRow({ status: 'deleted', text: undefined }))?.status).toBe('deleted')
    expect(readPinnedMemoryRef(pinnedRow({ text: '' }))).toBeNull()
    expect(readPinnedMemoryRef(pinnedRow({ status: 'bogus' }))).toBeNull()
    expect(readPinnedMemoryRef(pinnedRow({ status: 'left_out', text: 'a' }))).toBeNull()
    expect(readPinnedMemoryRef({ ...pinnedRow({}), role: 'notice' })).toBeNull()
    expect(readLessonSavedRef(pinnedRow({}))).toBeNull()
  })

  it('draws a pinned change in the reader\'s language', async () => {
    await i18next.changeLanguage('de')
    try {
      renderRow(pinnedRow({ status: 'unpinned' }))
      expect(screen.getByTestId('pinned-memory-text').textContent).toBe('Entpinnt: reply in Chinese')
    } finally {
      await i18next.changeLanguage('en')
    }
  })

  it('draws the change with nothing to press', () => {
    renderRow(pinnedRow({ status: 'unpinned' }))
    const card = screen.getByTestId('conversation-card')
    expect(card).toHaveAttribute('data-card-surface', 'pinned')
    expect(screen.getByTestId('pinned-memory-row')).toHaveAttribute('data-pinned-status', 'unpinned')
    expect(card.querySelector('a, button')).toBeNull()
  })

  it('is a plain line that takes no focus and shows its whole text', () => {
    const long = 'reply in Chinese '.repeat(16).trim()
    renderRow(pinnedRow({ text: long }))
    const row = screen.getByTestId('pinned-memory-row')
    expect(row.querySelector('[tabindex], [role="button"]')).toBeNull()
    const text = screen.getByTestId('pinned-memory-text')
    expect(text.textContent).toContain(long)
    expect(text).not.toHaveClass('truncate')
    fireEvent.mouseEnter(row)
    fireEvent.focus(text)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })
})

describe('a pin the chat still holds opens the side panel at it', () => {
  const whole = 'Every command a person has to run by hand (post scripts, override scripts, sign-ins) goes in a run card.'
  const quoted = `${whole.slice(0, 79)}\u2026`
  afterEach(() => { vi.restoreAllMocks() })

  it('is a button that opens the Pinned memory item with that pin in view', async () => {
    vi.spyOn(api, 'chatPinnedMemory').mockResolvedValue({ enabled: true, pins: [{ kind: 'lesson', id: 'lesson.1', pinned_at: 1, text: whole }] })
    renderRow(pinnedRow({ text: quoted, memory: { kind: 'lesson', id: 'lesson.1' } }))
    const open = await screen.findByTestId('pinned-memory-open')
    expect(open.tagName).toBe('BUTTON')
    expect(open).toHaveAccessibleName(i18nT('components.pinnedMemoryChanged.pinned', { text: quoted }))
    fireEvent.click(open)
    expect(panelStripOf(SLOT).activeId).toBe(PINNED_MEMORY_VIEW)
    expect(reduxStore.getState().chat.activityOpen).toBe(true)
  })

  it('stays a plain line where the host has no panel to open (a bot chat on the Members page)', async () => {
    const read = vi.spyOn(api, 'chatPinnedMemory').mockResolvedValue({ enabled: true, pins: [{ kind: 'lesson', id: 'lesson.1', pinned_at: 1, text: whole }] })
    renderRow(pinnedRow({ text: quoted, memory: { kind: 'lesson', id: 'lesson.1' } }), { host: false })
    await act(async () => {})
    expect(screen.queryByTestId('pinned-memory-open')).toBeNull()
    expect(read).not.toHaveBeenCalled()
  })

  it('stays a button while the read fails, and opens the notice again with a new read', async () => {
    const read = vi.spyOn(api, 'chatPinnedMemory')
      .mockRejectedValueOnce(new Error('pinned memory could not be read; try again'))
      .mockReturnValueOnce(new Promise(() => {}))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <Provider store={reduxStore}>
        <QueryClientProvider client={qc}>
          <MemoryRouter>
            <PinnedMemoryRevealContext.Provider value={chatPageReveal}>
              <ConversationCard message={pinnedRow({ text: quoted, memory: { kind: 'lesson', id: 'lesson.1' } })} slot={SLOT} />
              <PinnedMemoryTab slot={SLOT} />
            </PinnedMemoryRevealContext.Provider>
          </MemoryRouter>
        </QueryClientProvider>
      </Provider>,
    )
    const notice = await screen.findByTestId('pinned-memory-error')
    expect(within(notice).getByRole('button', { name: i18nT('components.chatPane.retry') })).toBeInTheDocument()
    // The person closes the notice; the line still has somewhere to go.
    fireEvent.click(within(notice).getByRole('button', { name: /dismiss/i }))
    await waitFor(() => expect(screen.queryByTestId('pinned-memory-error')).toBeNull())
    const open = screen.getByTestId('pinned-memory-open')
    expect(open.tagName).toBe('BUTTON')
    fireEvent.click(open)
    expect(panelStripOf(SLOT).activeId).toBe(PINNED_MEMORY_VIEW)
    // Pressing it reads again, and the notice with Retry is back while it does.
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
    expect(screen.getByTestId('pinned-memory-error')).toHaveTextContent(i18nT('components.pinnedMemoryPanel.load_failed'))
  })

  it('drops a press the failed read could not serve, so a later good read moves no focus', async () => {
    const whole1 = { kind: 'lesson' as const, id: 'lesson.1', pinned_at: 1, text: whole }
    const read = vi.spyOn(api, 'chatPinnedMemory')
      .mockRejectedValueOnce(new Error('pinned memory could not be read; try again'))
      .mockRejectedValueOnce(new Error('pinned memory could not be read; try again'))
      .mockResolvedValue({ enabled: true, pins: [whole1] })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const tree = (tab: boolean) => (
      <Provider store={reduxStore}>
        <QueryClientProvider client={qc}>
          <MemoryRouter>
            <PinnedMemoryRevealContext.Provider value={chatPageReveal}>
              <ConversationCard message={pinnedRow({ text: quoted, memory: { kind: 'lesson', id: 'lesson.1' } })} slot={SLOT} />
              {tab && <PinnedMemoryTab slot={SLOT} />}
            </PinnedMemoryRevealContext.Provider>
          </MemoryRouter>
        </QueryClientProvider>
      </Provider>
    )
    // The tab is closed: only the line reads.
    const { rerender } = render(tree(false))
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
    fireEvent.click(await screen.findByTestId('pinned-memory-open'))
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(qc.getQueryState(['chat-pinned-memory', SLOT])?.fetchStatus).toBe('idle'))
    // Much later a read succeeds and the tab shows again: nothing is marked or focused.
    await act(async () => { await qc.invalidateQueries({ queryKey: ['chat-pinned-memory', SLOT] }) })
    rerender(tree(true))
    const entry = await screen.findByTestId('pinned-memory-entry')
    await act(async () => {})
    expect(entry).not.toHaveAttribute('data-revealed')
    expect(document.activeElement).not.toBe(entry)
  })

  it('stays a plain line once the chat no longer pins it, or for an unpin', async () => {
    const read = vi.spyOn(api, 'chatPinnedMemory').mockResolvedValue({ enabled: true, pins: [{ kind: 'lesson', id: 'lesson.2', pinned_at: 1, text: 'another' }] })
    renderRow(pinnedRow({ text: quoted, memory: { kind: 'lesson', id: 'lesson.1' } }))
    await vi.waitFor(() => expect(read).toHaveBeenCalled())
    await act(async () => {})
    expect(screen.queryByTestId('pinned-memory-open')).toBeNull()
    renderRow(pinnedRow({ status: 'unpinned', text: 'another', memory: { kind: 'lesson', id: 'lesson.2' } }))
    await act(async () => {})
    expect(screen.queryByTestId('pinned-memory-open')).toBeNull()
  })
})

describe('a host without the card stores', () => {
  it('draws a pinned change as its one-line text, and a lesson card not at all', () => {
    const draw = (m: ChatMessage) => {
      const r = resolveRenderer(m, defaultMessageRenderers)
      const node = r?.render(m, { messages: [m], index: 0, row: (n: React.ReactNode) => n } as never)
      return render(<>{node}</>).container
    }
    expect(draw(pinnedRow({}))).toHaveTextContent('Pinned: reply in Chinese')
    // A row written before the card, as a notice, still draws as one.
    const old = { ...pinnedRow({}), role: 'notice', content: 'Pinned: reply in Chinese', meta: { kind: 'pinned_memory_notice', reason: 'changed' } } as ChatMessage
    expect(draw(old)).toHaveTextContent('Pinned: reply in Chinese')
    expect(draw(row({})).textContent).toBe('')
  })
})

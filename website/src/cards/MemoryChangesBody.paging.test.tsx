/**
 * A memory card longer than five rows shows them five at a time (Ray, 12-06):
 * a card holds up to 100 rows, and a list scrolling inside the chat stuck under a
 * finger. Ticks are the card's own, so they hold across pages; the title counts
 * them; the card's buttons stay under the body on every page.
 */
import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { store as reduxStore } from '../store'
import type { Card, CardChange } from '../api/cards'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return { ...mod, api: { ...mod.api, memoryCopyJobs: vi.fn(async () => ({ epoch: 'e', jobs: [{
    job_id: 'j1', target_store: 'member-hc', source_store: 'member-slack', phase: 'done', state: 'done', reason: null,
    copied: 37, existing: 0, kept_own: 0, deleted: 0, failed: 0,
  }] })) } }
})

import ChangeCard from './ChangeCard'
import CardResultLine from './CardResultLine'
import { MemoryChangesBody, MEMORY_PAGE_SIZE } from './MemoryChangesBody'
import { CARD_REGISTRY, cardTitle } from './cardRegistry'
import { resizedInPlaceBelow } from '../hooks/virtualizer/inPlaceResize'

const row = (index: number, over: Partial<CardChange> = {}): CardChange => ({
  field: 'memory_change', index, memory_kind: 'fact', action: 'send', label: '', before: `memory ${index}`, included: true, ...over,
})

const sendCard = (n: number, over: Partial<Card> = {}): Card => ({
  id: 'cc1', slot_key: 'slot-A', kind: 'memory.send', revision: 1, status: 'pending', risk: 'normal',
  title: `Send ${n} memories to Headless Crew`,
  changes: Array.from({ length: n }, (_, i) => row(i)),
  scope: { members: ['Headless Crew'], count: 1, only_this_member: true },
  editable: ['skip'],
  params: { to: 'headless-crew', items: [] },
  plan: { apply: [{ method: 'POST', path: '/api/memory/copy-jobs/start', body: {} }], undo: null },
  created_at: 1_700_000_000, expires_at: 4_000_000_000_000,
  ...over,
})

const shownTexts = () => screen.getAllByTestId('change-card-memory-row').map(r => r.textContent ?? '')
const next = () => fireEvent.click(screen.getByTestId('change-card-memory-next'))
const prev = () => fireEvent.click(screen.getByTestId('change-card-memory-prev'))

describe('a memory card’s rows, five at a time', () => {
  it('has no pager at five rows or fewer', () => {
    render(<MemoryChangesBody card={sendCard(MEMORY_PAGE_SIZE)} disabled={false} preview={vi.fn()} />)
    expect(screen.getAllByTestId('change-card-memory-row')).toHaveLength(5)
    expect(screen.queryByTestId('change-card-memory-pager')).toBeNull()
  })

  it('pages 37 rows with a range line and controls disabled at the ends', () => {
    render(<MemoryChangesBody card={sendCard(37)} disabled={false} preview={vi.fn()} />)
    expect(shownTexts()).toHaveLength(5)
    expect(screen.getByTestId('change-card-memory-range').textContent).toBe('1–5 of 37')
    expect(screen.getByTestId('change-card-memory-range').getAttribute('aria-live')).toBe('polite')
    const back = screen.getByTestId('change-card-memory-prev') as HTMLButtonElement
    expect(back.disabled).toBe(true)
    expect(back.getAttribute('aria-label')).toBe('Previous page')
    expect(screen.getByTestId('change-card-memory-next').getAttribute('aria-label')).toBe('Next page')
    for (let i = 0; i < 7; i++) next()
    expect(screen.getByTestId('change-card-memory-range').textContent).toBe('36–37 of 37')
    expect(shownTexts()).toHaveLength(2)
    expect((screen.getByTestId('change-card-memory-next') as HTMLButtonElement).disabled).toBe(true)
  })

  it('puts the range and its buttons above the rows, so a shorter page cannot move them', () => {
    render(<MemoryChangesBody card={sendCard(12)} disabled={false} preview={vi.fn()} />)
    const pager = screen.getByTestId('change-card-memory-pager')
    const rows = screen.getByTestId('change-card-memory-rows')
    expect(pager.compareDocumentPosition(rows) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('puts the pager back where it was when the chat moved it during a page change', () => {
    const { container } = render(
      <div data-testid="chat" style={{ overflowY: 'auto' }}>
        <MemoryChangesBody card={sendCard(12)} disabled={false} preview={vi.fn()} />
      </div>,
    )
    const chat = screen.getByTestId('chat')
    Object.defineProperty(chat, 'scrollHeight', { configurable: true, value: 2000 })
    Object.defineProperty(chat, 'clientHeight', { configurable: true, value: 600 })
    chat.scrollTop = 900
    const pager = () => container.querySelector('[data-testid="change-card-memory-pager"]') as HTMLElement
    // At the press the pager sits at 300; once page 2 renders, the chat's pin to
    // its bottom has carried it to 380.
    const tops = [300, 380]
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      return { top: this === pager() ? (tops.length > 1 ? tops.shift()! : tops[0]) : 0 } as DOMRect
    })
    fireEvent.click(screen.getByTestId('change-card-memory-next'))
    expect(screen.getByTestId('change-card-memory-range').textContent).toBe('6–10 of 12')
    // Scrolled by the 80 px it moved, so it is back at 300 on screen.
    expect(chat.scrollTop).toBe(980)
    vi.restoreAllMocks()
  })

  it('tells the chat’s virtualizer a page change is an on-screen resize, so it does not scroll as well', () => {
    const { container } = render(<div data-testid="row"><MemoryChangesBody card={sendCard(12)} disabled={false} preview={vi.fn()} /></div>)
    const rowEl = screen.getByTestId('row')
    const pager = () => container.querySelector('[data-testid="change-card-memory-pager"]') as HTMLElement
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      return { top: this === pager() ? 300 : 0 } as DOMRect
    })
    expect(resizedInPlaceBelow(rowEl, 0)).toBe(false)
    next()
    // The row straddles the fold at 0; the change sits at 300, on screen.
    expect(resizedInPlaceBelow(rowEl, 0)).toBe(true)
    expect(resizedInPlaceBelow(rowEl, 400)).toBe(false)
    vi.restoreAllMocks()
  })

  it('keeps a row unticked on page 3 when the person goes back to page 1 and returns', () => {
    const preview = vi.fn()
    const { rerender } = render(<MemoryChangesBody card={sendCard(37)} disabled={false} preview={preview} />)
    next(); next()
    const boxes = screen.getAllByTestId('change-card-memory-box') as HTMLInputElement[]
    fireEvent.click(boxes[1])
    // Row 11 is the second row of page 3; the re-preview sends it in `skip`.
    expect(preview).toHaveBeenLastCalledWith(expect.objectContaining({ skip: [11] }))
    const unticked = sendCard(37, { changes: sendCard(37).changes.map(r => (r.index === 11 ? { ...r, included: false } : r)), params: { to: 'headless-crew', items: [], skip: [11] } })
    rerender(<MemoryChangesBody card={unticked} disabled={false} preview={preview} />)
    // The re-preview keeps the page.
    expect(screen.getByTestId('change-card-memory-range').textContent).toBe('11–15 of 37')
    prev(); prev()
    expect(screen.getAllByTestId('change-card-memory-row').every(r => r.dataset.included === 'true')).toBe(true)
    next(); next()
    expect(screen.getAllByTestId('change-card-memory-row')[1].dataset.included).toBe('false')
    // The title counts the ticks on every page.
    expect(cardTitle(unticked)).toContain('36')
  })

  it('keeps Send under the rows on a middle page', () => {
    render(
      <Provider store={reduxStore}><QueryClientProvider client={new QueryClient()}><MemoryRouter>
        <ChangeCard card={sendCard(37)} store={() => {}} refresh={() => {}} remove={() => {}} />
      </MemoryRouter></QueryClientProvider></Provider>,
    )
    next(); next(); next()
    expect(screen.getByTestId('change-card-memory-range').textContent).toBe('16–20 of 37')
    const send = screen.getByRole('button', { name: 'Send' })
    expect(send).toBeTruthy()
    // The footer with Send comes after the rows in the card.
    const rows = screen.getByTestId('change-card-memory-rows')
    expect(rows.compareDocumentPosition(send) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('pages the rows under an applied card’s Details, with the copy counts above them', async () => {
    const applied = sendCard(37, {
      status: 'applied',
      plan: { apply: [], undo: [{ method: 'POST', path: '/api/memory/copy-jobs/undo', body: { store: 'member-hc', job_id: 'j1', run: 1, epoch: 'e' } }] },
      result: { summary: 'Done' },
    })
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter>
        <CardResultLine card={applied} spec={CARD_REGISTRY['memory.send'] ?? null} headingId="h" undoing={false} statusText=""
          problem={null} onUndo={() => {}} onRecover={() => {}} onClearError={() => {}} />
      </MemoryRouter></QueryClientProvider>,
    )
    fireEvent.click(screen.getByTestId('change-card-details'))
    expect(shownTexts()).toHaveLength(5)
    const outcome = await screen.findByTestId('change-card-send-outcome')
    expect(outcome.textContent).toContain('Copied 37')
    expect(outcome.compareDocumentPosition(screen.getByTestId('change-card-memory-rows')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    next()
    expect(screen.getByTestId('change-card-memory-range').textContent).toBe('6–10 of 37')
    // A read-only card still pages.
    expect(shownTexts()[0]).toContain('memory 5')
  })
})

/**
 * A finished card's Details shows what changed, or the card has no Details.
 * A memory card's rows are drawn by its body, not by `cardChanges`, so Details
 * on an applied send or memory card opened onto nothing before (Ray, 12-06).
 */
import { beforeEach, describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import type { ReactNode } from 'react'
import type { Card, CardChange } from '../api/cards'

const jobs = vi.hoisted(() => ({ list: [] as Record<string, unknown>[] }))
vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return { ...mod, api: { ...mod.api, memoryCopyJobs: vi.fn(async () => ({ jobs: jobs.list, epoch: 'e1' })) } }
})

import { api } from '../api/client'
import CardResultLine from './CardResultLine'
import { MemoryChangesBody } from './MemoryChangesBody'
import { CardAuthorContext } from './cardAuthor'
import { CARD_REGISTRY } from './cardRegistry'

const row = (index: number, over: Partial<CardChange> = {}): CardChange => ({
  field: 'memory_change', index, memory_kind: 'directive', action: 'send', label: `why ${index}`, before: `lesson ${index}`, included: true, ...over,
})

const sendCard = (over: Partial<Card> = {}): Card => ({
  id: 'cc1', slot_key: 'slot-A', kind: 'memory.send', revision: 2, status: 'applied', risk: 'normal',
  title: 'Send 2 memories to Headless Crew',
  changes: [row(0), row(1), row(2, { included: false })],
  scope: { members: ['Headless Crew'], count: 1, only_this_member: true },
  editable: ['skip'],
  params: { to: 'headless-crew', items: [], skip: [2] },
  plan: { apply: [], undo: [{ method: 'POST', path: '/api/memory/copy-jobs/undo', body: { store: 'member-hc', job_id: 'j1', run: 1, epoch: 'e1' } }] },
  result: { summary: 'Done: Send 2 memories to Headless Crew' },
  created_at: 1_700_000_000, expires_at: 4_000_000_000_000,
  ...over,
})

const job = (over: Record<string, unknown> = {}) => ({
  job_id: 'j1', target_store: 'member-hc', source_store: 'member-slack', phase: 'done', state: 'done', reason: null,
  copied: 2, existing: 0, kept_own: 0, deleted: 0, failed: 0, ...over,
})

function show(card: Card) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrap = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider>
  )
  return render(
    <CardResultLine card={card} spec={CARD_REGISTRY[card.kind] ?? null} headingId="h" undoing={false} statusText=""
      problem={null} onUndo={() => {}} onRecover={() => {}} onClearError={() => {}} />,
    { wrapper: wrap },
  )
}

// A reset drops the one-shot failures a test queued, so none reaches the next test.
beforeEach(() => {
  vi.mocked(api.memoryCopyJobs).mockReset().mockImplementation(async () => ({ jobs: jobs.list, epoch: 'e1' }))
})

describe('an applied card’s Details', () => {
  it('a send card shows the rows it sent and what its copy did', async () => {
    jobs.list = [job({ copied: 1, existing: 1 })]
    show(sendCard())
    fireEvent.click(screen.getByTestId('change-card-details'))
    const rows = screen.getAllByTestId('change-card-memory-row')
    expect(rows.map(r => r.dataset.included)).toEqual(['true', 'true', 'false'])
    expect(rows[0].textContent).toContain('lesson 0')
    // Read-only once applied: nothing can be unticked any more.
    for (const box of screen.getAllByTestId('change-card-memory-box')) expect((box as HTMLInputElement).disabled).toBe(true)
    const outcome = await screen.findByTestId('change-card-send-outcome')
    expect(outcome.textContent).toContain('Copied 1')
    expect(outcome.textContent).toContain('Already there 1')
  })

  it('a send whose copy failed rows says so', async () => {
    jobs.list = [job({ copied: 1, failed: 1 })]
    show(sendCard())
    fireEvent.click(screen.getByTestId('change-card-details'))
    expect((await screen.findByTestId('change-card-send-failed')).textContent).toContain('1')
  })

  it('a short copy names only a way forward the card has: asking the bot again', async () => {
    jobs.list = [job({ copied: 0, failed: 2 })]
    show(sendCard())
    fireEvent.click(screen.getByTestId('change-card-details'))
    const outcome = await screen.findByTestId('change-card-send-outcome')
    expect(screen.getByTestId('change-card-send-failed').textContent).toBe("2 couldn't be copied.")
    expect(screen.getByTestId('change-card-send-ask-again').textContent).toBe('Ask Kiro Crew to send the remaining 2 again.')
    // The card has no "Copy again" control, so it never tells the person to press one.
    expect(outcome.textContent).not.toMatch(/copy again/i)
  })

  it('the way forward leaves with the notices it follows, never standing alone', async () => {
    jobs.list = [job({ phase: 'ended', state: 'ended', reason: 'repeated_error', copied: 0, failed: 1 })]
    show(sendCard({ id: 'cc-alone' }))
    fireEvent.click(screen.getByTestId('change-card-details'))
    await screen.findByTestId('change-card-send-ask-again')
    // One notice closed: the other still stands, so the sentence stays.
    fireEvent.click(within(screen.getByTestId('change-card-send-failed')).getByRole('button', { name: 'Dismiss' }))
    expect(screen.getByTestId('change-card-send-ask-again')).toBeTruthy()
    // Every notice it follows closed: it goes too.
    fireEvent.click(within(screen.getByTestId('change-card-send-stopped')).getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByTestId('change-card-send-ask-again')).toBeNull()
  })

  it('a stop for a deleted bot offers no way forward the card cannot keep', async () => {
    jobs.list = [job({ phase: 'ended', state: 'ended', reason: 'bot_deleted', copied: 1 })]
    show(sendCard())
    fireEvent.click(screen.getByTestId('change-card-details'))
    expect((await screen.findByTestId('change-card-send-stopped')).textContent).toBe('Headless Crew was deleted.')
    expect(screen.queryByTestId('change-card-send-ask-again')).toBeNull()
  })

  it('a card whose receiver was deleted keeps its stop reason and offers no Undo', async () => {
    show(sendCard({
      status: 'partial', plan: { apply: [], undo: null }, undo_unavailable_reason: 'copy_target_deleted',
      result: { copy_outcome: { failed: 0, reason: 'bot_deleted' } },
    }))
    expect(screen.queryByTestId('change-card-undo')).toBeNull()
    expect(screen.getByTestId('change-card-undo-unavailable').textContent).toBe("Undo isn't available for this change.")
    fireEvent.click(screen.getByTestId('change-card-details'))
    expect((await screen.findByTestId('change-card-send-stopped')).textContent).toBe(
      'Headless Crew was deleted.')
    expect(api.memoryCopyJobs).not.toHaveBeenCalled()
  })

  it('an undo that stopped names the copies it did not reach, not the copy’s failures', async () => {
    jobs.list = [job({
      phase: 'undo_ended', state: 'ended', reason: 'repeated_error', copied: 3, failed: 1,
      undo: { forgot: 1, kept: 0, absent: 0, unchecked: 0, left: 2 },
    })]
    show(sendCard({ status: 'partial' }))
    fireEvent.click(screen.getByTestId('change-card-details'))
    expect((await screen.findByTestId('change-card-send-undo-stopped')).textContent)
      .toBe('Undo stopped before it reached 2 of the memories copied to Headless Crew: it failed 3 times in a row.')
    // One notice: the reason is a clause of the undo sentence, not a second "Stopped".
    expect(screen.queryByTestId('change-card-send-stopped')?.textContent ?? '').toBe('')
    expect(screen.queryByTestId('change-card-send-failed')?.textContent ?? '').toBe('')
    expect(screen.queryByTestId('change-card-send-ask-again')).toBeNull()
    // Undo stays pressable beside it.
    expect(screen.getByTestId('change-card-undo')).toBeTruthy()
  })

  it('a copy that stopped names the copy as what stopped, and asks for the rows still missing', async () => {
    jobs.list = [job({ phase: 'ended', state: 'ended', reason: 'restored', copied: 1 })]
    show(sendCard())
    fireEvent.click(screen.getByTestId('change-card-details'))
    expect((await screen.findByTestId('change-card-send-stopped')).textContent)
      .toBe("Copying stopped: Headless Crew's memory was restored from a backup.")
    // Two rows were ticked (row 2 was not), one arrived: one is left to send.
    expect(screen.getByTestId('change-card-send-ask-again').textContent).toBe('Ask Kiro Crew to send the remaining 1 again.')
  })

  it('a copy that stopped after every row arrived asks for nothing', async () => {
    jobs.list = [job({ phase: 'ended', state: 'ended', reason: 'repeated_error', copied: 1, existing: 1 })]
    show(sendCard())
    fireEvent.click(screen.getByTestId('change-card-details'))
    await screen.findByTestId('change-card-send-stopped')
    expect(screen.queryByTestId('change-card-send-ask-again')).toBeNull()
  })

  it('a provider stop on the copy names the copy and offers no way forward', async () => {
    jobs.list = [job({ phase: 'ended', state: 'ended', reason: 'provider_active', copied: 0 })]
    show(sendCard())
    fireEvent.click(screen.getByTestId('change-card-details'))
    expect((await screen.findByTestId('change-card-send-stopped')).textContent)
      .toBe("Copying stopped: a memory provider replaces Headless Crew's memory.")
    expect(screen.queryByTestId('change-card-send-ask-again')).toBeNull()
  })

  it('an undo stopped by a deleted receiver keeps the deletion as its own line', async () => {
    jobs.list = [job({
      phase: 'undo_ended', state: 'ended', reason: 'bot_deleted', copied: 2,
      undo: { forgot: 0, kept: 0, absent: 0, unchecked: 0, left: 2 },
    })]
    show(sendCard({ status: 'partial' }))
    fireEvent.click(screen.getByTestId('change-card-details'))
    expect((await screen.findByTestId('change-card-send-undo-stopped')).textContent)
      .toBe('Undo stopped before it reached 2 of the memories copied to Headless Crew.')
    expect(screen.getByTestId('change-card-send-stopped').textContent).toBe('Headless Crew was deleted.')
  })

  it('a partial card whose undo stopped is titled for the undo, a short copy for the copy', () => {
    const title = (copy_outcome: Record<string, unknown>) => {
      const { unmount } = show(sendCard({ status: 'partial', result: { copy_outcome } }))
      const text = document.body.textContent ?? ''
      unmount()
      return text
    }
    expect(title({ undo_left: 2, reason: 'repeated_error' })).toContain('Undo incomplete: Send 2 memories to Headless Crew')
    expect(title({ failed: 1, reason: null })).toContain('Partly done: Send 2 memories to Headless Crew')
  })

  it('a later send to the same bot reads its job afresh, not from the cached list', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    // An earlier card's Details left the list without this card's job in the cache.
    client.setQueryData(['memory-copy-jobs', 'member-hc'], { jobs: [job({ job_id: 'j0' })], epoch: 'e1' })
    jobs.list = [job({ job_id: 'j0' }), job({ copied: 2 })]
    render(
      <QueryClientProvider client={client}><MemoryRouter>
        <CardResultLine card={sendCard()} spec={CARD_REGISTRY['memory.send'] ?? null} headingId="h" undoing={false} statusText=""
          problem={null} onUndo={() => {}} onRecover={() => {}} onClearError={() => {}} />
      </MemoryRouter></QueryClientProvider>,
    )
    fireEvent.click(screen.getByTestId('change-card-details'))
    expect((await screen.findByTestId('change-card-send-outcome')).textContent).toContain('Copied 2')
  })

  it('a failed read says the read failed, not the copy, and Retry reads again', async () => {
    jobs.list = [job({ copied: 2 })]
    vi.mocked(api.memoryCopyJobs).mockRejectedValueOnce(new Error('offline'))
    show(sendCard())
    fireEvent.click(screen.getByTestId('change-card-details'))
    const notice = await screen.findByTestId('change-card-send-read-error')
    expect(notice.textContent).toContain("Couldn't load what this copy did.")
    // The copy may have gone through: the card never says it did not.
    expect(notice.textContent).not.toContain("didn't go through")
    fireEvent.click(screen.getByTestId('change-card-send-read-retry'))
    expect((await screen.findByTestId('change-card-send-outcome')).textContent).toContain('Copied 2')
    expect(screen.queryByTestId('change-card-send-read-error')).toBeNull()
    expect(api.memoryCopyJobs).toHaveBeenCalledTimes(2)
  })

  it('a refresh that fails over cached counts still says so', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    client.setQueryData(['memory-copy-jobs', 'member-hc'], { jobs: [job({ copied: 2 })], epoch: 'e1' })
    vi.mocked(api.memoryCopyJobs).mockRejectedValueOnce(new Error('store_unavailable'))
    render(
      <QueryClientProvider client={client}><MemoryRouter>
        <CardResultLine card={sendCard()} spec={CARD_REGISTRY['memory.send'] ?? null} headingId="h" undoing={false} statusText=""
          problem={null} onUndo={() => {}} onRecover={() => {}} onClearError={() => {}} />
      </MemoryRouter></QueryClientProvider>,
    )
    fireEvent.click(screen.getByTestId('change-card-details'))
    expect((await screen.findByTestId('change-card-send-read-error')).textContent).toContain("Couldn't load what this copy did.")
    expect(screen.getByTestId('change-card-send-outcome').textContent).toContain('Copied 2')
  })

  it('a copy stopped by the sender’s memory names the sender, not the receiver', async () => {
    jobs.list = [job({ phase: 'ended', state: 'ended', reason: 'source_restored', copied: 3 })]
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}><MemoryRouter><CardAuthorContext.Provider value="Slack Issues">
        <CardResultLine card={sendCard({ params: { to: 'headless-crew', items: [], sender: 'slack' } })} spec={CARD_REGISTRY['memory.send'] ?? null}
          headingId="h" undoing={false} statusText="" problem={null} onUndo={() => {}} onRecover={() => {}} onClearError={() => {}} />
      </CardAuthorContext.Provider></MemoryRouter></QueryClientProvider>,
    )
    fireEvent.click(screen.getByTestId('change-card-details'))
    const stopped = await screen.findByTestId('change-card-send-stopped')
    expect(stopped.textContent).toContain('Slack Issues')
    expect(stopped.textContent).not.toContain('Headless Crew')
  })

  it('an undone send shows its rows but no copy counts', async () => {
    jobs.list = [job()]
    vi.mocked(api.memoryCopyJobs).mockClear()
    show(sendCard({ status: 'undone' }))
    fireEvent.click(screen.getByTestId('change-card-details'))
    expect(screen.getAllByTestId('change-card-memory-row')).toHaveLength(3)
    // The outcome is never mounted, so its job is never read.
    expect(vi.mocked(api.memoryCopyJobs)).not.toHaveBeenCalled()
    expect(screen.queryByTestId('change-card-send-outcome')).toBeNull()
  })

  it('a memory cleanup card shows its rows too', () => {
    show(sendCard({
      kind: 'crewmate.memory', title: 'Delete 1 of Scout’s memories',
      changes: [row(0, { action: 'delete', memory_kind: 'fact' })], params: { member: 'scout', store: 'member-scout', changes: [] }, plan: { apply: [], undo: null },
    }))
    fireEvent.click(screen.getByTestId('change-card-details'))
    expect(screen.getAllByTestId('change-card-memory-row')).toHaveLength(1)
  })

  it('a card with nothing to show has no Details', () => {
    show(sendCard({ kind: 'setting.change', changes: [], params: {}, plan: { apply: [], undo: null }, result: { summary: 'Done' } }))
    expect(screen.queryByTestId('change-card-details')).toBeNull()
  })
})

describe('a send card’s rows on a phone', () => {
  it('flow in the chat: the list has no scroller of its own', () => {
    const pending = sendCard({ status: 'pending', changes: Array.from({ length: 8 }, (_, i) => row(i)) })
    render(<MemoryChangesBody card={pending} disabled={false} preview={vi.fn()} />)
    const list = screen.getByTestId('change-card-memory-rows')
    expect(list.className).not.toMatch(/overflow|max-h|overscroll/)
    expect(list.getAttribute('style')).toBeNull()
  })
})

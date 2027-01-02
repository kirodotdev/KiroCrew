/**
 * The Crew log tab's Spend section: one chat's spend since its first turn, read from
 * `GET /api/usage/chat-spend`. Pins what a reader can get wrong: the total in the
 * closed header, the splits, a dash for a figure no turn reported, the dollar unit,
 * and the re-read when a turn ends.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import { CrewLogTab, CREW_LOG_FOLDS } from '../pages/chat/CrewLogPanel'
import { api } from '../api/client'
import type { ChatSpend } from '../api/client/telemetry'
import { setActiveSlot, syncSlotRunningFromServer } from '../store/chatSlice'

const SLOT = 'chat-1'

const emptyLog = {
  folds: Object.fromEntries(CREW_LOG_FOLDS.map(name => [name, { name, seq: 0, value: {} }])),
  resolved: true, writesDrained: true, recording: true, flagValue: '', flagRecognised: true,
  envFile: '~/.kiro/crew/.env',
} as never

function spend(over: Partial<ChatSpend> = {}): ChatSpend {
  return {
    slot: SLOT,
    unit: 'credits',
    credits: 12.5,
    turns: 9,
    credits_subagents: 1.5,
    subagents_pending: false,
    usd: null,
    tokens: { input: 1200, output: 340, cache_create: 50, cache_read: 9000 },
    tokens_reported: 9,
    by_model: [
      { name: 'model-b', credits: 9.0, turns: 5, share_pct: 72 },
      { name: 'model-a', credits: 3.5, turns: 4, share_pct: 28 },
    ],
    by_agent: [{ name: 'kirocrew', credits: 12.5, turns: 9, share_pct: 100 }],
    by_purpose: [
      { name: 'turn', credits: 12.0, turns: 8, share_pct: 96 },
      { name: 'helper_title', credits: 0.5, turns: 1, share_pct: 4 },
    ],
    ...over,
  }
}

const openSpend = async () => {
  const header = await screen.findByText('Spend since first turn')
  fireEvent.click(header)
}

describe('ChatSpendSection', () => {
  beforeEach(() => {
    // A one-shot answer a test queues is cleared only by a reset.
    vi.resetAllMocks()
    vi.spyOn(api, 'sessionCrewLogProjections').mockResolvedValue(emptyLog)
    vi.spyOn(api, 'usageChatSpend').mockResolvedValue(spend())
  })
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('shows the chat total in the closed header, even with no crew log', async () => {
    renderWithProviders(<CrewLogTab slot={SLOT} />)
    const header = await screen.findByText('Spend since first turn')
    const button = header.closest('button') as HTMLElement
    await waitFor(() => expect(within(button).getByText('12.5')).toBeInTheDocument())
    expect(button).toHaveAttribute('aria-expanded', 'false')
    expect(api.usageChatSpend).toHaveBeenCalledWith(SLOT)
  })

  it('opens to the tiles, the tokens and each split with more than one row', async () => {
    renderWithProviders(<CrewLogTab slot={SLOT} />)
    await openSpend()
    await waitFor(() => expect(screen.getByText('Input tokens')).toBeInTheDocument())
    expect(screen.getByText('Input tokens').parentElement?.textContent).toContain('1,200')
    expect(screen.getByText('Cache write').parentElement?.textContent).toContain('50')
    const models = screen.getByTestId('chat-spend-by-model')
    expect(within(models).getByText('model-b')).toBeInTheDocument()
    expect(within(models).getByText('9')).toBeInTheDocument()
    // One agent would repeat the tiles, so that split is not drawn.
    expect(screen.queryByTestId('chat-spend-by-agent')).not.toBeInTheDocument()
    // Purpose names read as the Spend tab words them.
    expect(within(screen.getByTestId('chat-spend-by-purpose')).getByText('helper: titles')).toBeInTheDocument()
    expect(screen.getByText(/across resets and model switches/)).toBeInTheDocument()
  })

  it('dashes the tokens no turn reported', async () => {
    vi.mocked(api.usageChatSpend).mockResolvedValue(spend({
      tokens: { input: 0, output: 0, cache_create: 0, cache_read: 0 },
      tokens_reported: 0,
    }))
    renderWithProviders(<CrewLogTab slot={SLOT} />)
    await openSpend()
    await waitFor(() => expect(screen.getByText('Input tokens')).toBeInTheDocument())
    expect(screen.getByText('Input tokens').parentElement?.textContent).toContain('—')
  })

  it('says the sub-agent part is not inside the credits total', async () => {
    renderWithProviders(<CrewLogTab slot={SLOT} />)
    await openSpend()
    const tile = await screen.findByText('Sub-agents')
    expect(tile.getAttribute('title')).toMatch(/not part of Credits/)
  })

  it('draws every row of a split, past twelve', async () => {
    const models = Array.from({ length: 14 }, (_, i) => ({
      name: `model-${i}`, credits: 14 - i, turns: 1, share_pct: 7,
    }))
    vi.mocked(api.usageChatSpend).mockResolvedValue(spend({ by_model: models }))
    renderWithProviders(<CrewLogTab slot={SLOT} />)
    await openSpend()
    const table = await screen.findByTestId('chat-spend-by-model')
    expect(within(table).getByText('model-13')).toBeInTheDocument()
    expect(within(table).getAllByRole('row')).toHaveLength(15)
  })

  it('shows both units for a chat billed in credits and dollars', async () => {
    vi.mocked(api.usageChatSpend).mockResolvedValue(spend({
      credits: 2, turns: 2, usd: { credits: 0.5 },
      by_model: [
        { name: 'model-a', credits: 2, turns: 1, share_pct: 100, usd: 0 },
        { name: 'model-b', credits: 0, turns: 1, share_pct: 0, usd: 0.5 },
      ],
    }))
    renderWithProviders(<CrewLogTab slot={SLOT} />)
    const header = await screen.findByText('Spend since first turn')
    const button = header.closest('button') as HTMLElement
    await waitFor(() => expect(within(button).getByText('2 · $0.50')).toBeInTheDocument())
    fireEvent.click(header)
    const table = await screen.findByTestId('chat-spend-by-model')
    expect(within(table).getByText('Cost')).toBeInTheDocument()
    expect(within(table).getByText('$0.50')).toBeInTheDocument()
  })

  it('asks again while the sub-agent part is still being read, then stops', async () => {
    vi.mocked(api.usageChatSpend)
      .mockResolvedValueOnce(spend({ credits_subagents: null, subagents_pending: true }))
      .mockResolvedValue(spend({ credits_subagents: 1.5, subagents_pending: false }))
    renderWithProviders(<CrewLogTab slot={SLOT} />)
    await waitFor(() => expect(api.usageChatSpend).toHaveBeenCalledTimes(2), { timeout: 4000 })
    await openSpend()
    await waitFor(() =>
      expect(screen.getByText('Sub-agents').parentElement?.textContent).toContain('1.5'))
  })

  it('offers the agent hand-off when the spend read fails', async () => {
    vi.mocked(api.usageChatSpend).mockRejectedValue(new Error('spend read failed'))
    renderWithProviders(<CrewLogTab slot={SLOT} />)
    await openSpend()
    const notice = (await screen.findByText('spend read failed')).closest('[role="alert"]') as HTMLElement
    expect(within(notice).getByText('Ask the agent')).toBeInTheDocument()
  })

  it('reads a dollar-billed chat as money', async () => {
    vi.mocked(api.usageChatSpend).mockResolvedValue(spend({
      unit: 'usd', credits: 0.0323, credits_subagents: null, by_model: [], by_purpose: [],
    }))
    renderWithProviders(<CrewLogTab slot={SLOT} />)
    const header = await screen.findByText('Spend since first turn')
    await waitFor(() =>
      expect(within(header.closest('button') as HTMLElement).getByText('$0.03')).toBeInTheDocument())
  })

  it('says a chat with no turns has none recorded', async () => {
    vi.mocked(api.usageChatSpend).mockResolvedValue(spend({
      credits: 0, turns: 0, tokens_reported: 0, by_model: [], by_agent: [], by_purpose: [],
    }))
    renderWithProviders(<CrewLogTab slot={SLOT} />)
    await openSpend()
    await waitFor(() => expect(screen.getByText('No turns recorded for this chat yet.')).toBeInTheDocument())
  })

  it('re-reads after a turn ends during the first spend fetch', async () => {
    let finishFirst!: (value: ChatSpend) => void
    const first = new Promise<ChatSpend>(resolve => { finishFirst = resolve })
    vi.mocked(api.usageChatSpend)
      .mockReturnValueOnce(first)
      .mockResolvedValue(spend({ credits: 25 }))
    const store = createTestStore()
    store.dispatch(setActiveSlot(SLOT))
    renderWithProviders(<CrewLogTab slot={SLOT} />, { store })
    await waitFor(() => expect(api.usageChatSpend).toHaveBeenCalledTimes(1))
    act(() => { store.dispatch(syncSlotRunningFromServer({ slot: SLOT, running: true, stopping: false })) })
    act(() => { store.dispatch(syncSlotRunningFromServer({ slot: SLOT, running: false, stopping: false })) })
    expect(api.usageChatSpend).toHaveBeenCalledTimes(1)
    await act(async () => { finishFirst(spend()); await first })
    await waitFor(() => expect(api.usageChatSpend).toHaveBeenCalledTimes(2))
    const header = screen.getByText('Spend since first turn').closest('button') as HTMLElement
    await waitFor(() => expect(within(header).getByText('25')).toBeInTheDocument())
  })

  it('re-reads when a turn ends', async () => {
    const store = createTestStore()
    store.dispatch(setActiveSlot(SLOT))
    renderWithProviders(<CrewLogTab slot={SLOT} />, { store })
    await waitFor(() => expect(api.usageChatSpend).toHaveBeenCalledTimes(1))
    act(() => { store.dispatch(syncSlotRunningFromServer({ slot: SLOT, running: true, stopping: false })) })
    act(() => { store.dispatch(syncSlotRunningFromServer({ slot: SLOT, running: false, stopping: false })) })
    await waitFor(() => expect(api.usageChatSpend).toHaveBeenCalledTimes(2))
  })
})

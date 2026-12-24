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
    usd: null,
    first_ts: 1, last_ts: 2,
    tokens: { input: 1200, output: 340, cache_create: 50, cache_read: 9000 },
    tokens_reported: 9,
    compactions: 2,
    context_reported: 8,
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
    await waitFor(() => expect(screen.getByText('context compactions')).toBeInTheDocument())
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

  it('dashes the tokens and compactions no turn reported', async () => {
    vi.mocked(api.usageChatSpend).mockResolvedValue(spend({
      tokens: { input: 0, output: 0, cache_create: 0, cache_read: 0 },
      tokens_reported: 0, context_reported: 0, compactions: 0,
    }))
    renderWithProviders(<CrewLogTab slot={SLOT} />)
    await openSpend()
    await waitFor(() => expect(screen.getByText('Input tokens')).toBeInTheDocument())
    expect(screen.getByText('Input tokens').parentElement?.textContent).toContain('—')
    expect(screen.getByText('context compactions').parentElement?.textContent).toContain('—')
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

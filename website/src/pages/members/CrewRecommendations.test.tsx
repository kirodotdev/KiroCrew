import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import type { MemberRecommendation } from '../../api/client'

const get = vi.fn()
const answer = vi.fn()

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>()
  return {
    ...actual,
    api: {
      memberRecommendations: {
        get: (...a: unknown[]) => get(...a),
        answer: (...a: unknown[]) => answer(...a),
      },
      memberGoals: {
        get: async () => ({ goals: [{ id: 'g00000001', number: 1, text: 'Keep CI green' }], key_results: [] }),
      },
    },
  }
})

import CrewRecommendationsPane from './CrewRecommendations'

const rec = (over: Partial<MemberRecommendation> = {}): MemberRecommendation => ({
  id: 'r0000000001',
  created_at: 1_800_000_000,
  kind: 'task',
  title: 'Fix the flaky login test',
  why: 'It failed twice this week.',
  evidence: [{ kind: 'goal', id: 'g00000001' }, { kind: 'work_item', id: 'it_1' }],
  prompt: 'Find and fix the flaky login test.',
  done_when: 'It passes ten runs in a row.',
  effort: 'small',
  status: 'open',
  status_at: 1_800_000_000,
  dismiss_reason: null,
  later_until: null,
  ...over,
})

beforeEach(() => {
  get.mockReset()
  answer.mockReset()
  answer.mockResolvedValue({ ok: true })
})

describe('CrewRecommendationsPane', () => {
  it('lists what waits and says when the Heartbeat is off', async () => {
    get.mockResolvedValue({ records: [rec(), rec({ id: 'r0000000002', status: 'dismissed', title: 'Old one' })], open: 1, heartbeat: false, kept_today: 1, daily_cap: 6, last_ask: null })
    renderWithProviders(<CrewRecommendationsPane slug="ada" member="ada" />)
    expect(await screen.findByText('Fix the flaky login test')).toBeInTheDocument()
    expect(screen.queryByText('Old one')).not.toBeInTheDocument()
    expect(screen.getByTestId('crew-reco-heartbeat-off')).toBeInTheDocument()
    expect(screen.getByTestId('crew-reco-today')).toHaveTextContent('Today: 1 of 6 allowed · Not asked yet')
    await waitFor(() => expect(screen.getByTestId('crew-reco-evidence')).toHaveTextContent('goal Keep CI green, task it_1'))
    // The exact text Accept would send is on the card.
    expect(screen.getByTestId('crew-reco-prompt')).toHaveTextContent('Find and fix the flaky login test.')
    // No chat to send into: Accept waits.
    expect(screen.getByTestId('crew-reco-accept')).toBeDisabled()
  })

  it('Accept records the answer, then sends the prompt as the owner\'s message', async () => {
    get.mockResolvedValue({ records: [rec()], open: 1, heartbeat: true, kept_today: 1, daily_cap: 6, last_ask: null })
    const onSendToChat = vi.fn().mockResolvedValue('dispatched')
    const onSent = vi.fn()
    renderWithProviders(<CrewRecommendationsPane slug="ada" member="ada" onSendToChat={onSendToChat} onSent={onSent} />)
    fireEvent.click(await screen.findByTestId('crew-reco-accept'))
    await waitFor(() => expect(onSent).toHaveBeenCalled())
    expect(answer).toHaveBeenCalledWith('ada', 'ada', 'r0000000001', { action: 'accept' })
    expect(onSendToChat.mock.calls[0][0]).toContain('Find and fix the flaky login test.')
    expect(onSendToChat.mock.calls[0][0]).toContain('r0000000001')
    expect(answer).toHaveBeenCalledTimes(1)
  })

  it('a refused send puts the recommendation back to open', async () => {
    get.mockResolvedValue({ records: [rec()], open: 1, heartbeat: true, kept_today: 1, daily_cap: 6, last_ask: null })
    const onSendToChat = vi.fn().mockResolvedValue('refused')
    renderWithProviders(<CrewRecommendationsPane slug="ada" member="ada" onSendToChat={onSendToChat} />)
    fireEvent.click(await screen.findByTestId('crew-reco-accept'))
    expect(await screen.findByTestId('crew-reco-send-failed')).toBeInTheDocument()
    expect(answer).toHaveBeenLastCalledWith('ada', 'ada', 'r0000000001', { action: 'reopen' })
  })

  it('an unconfirmed send keeps the card and says to check the chat, without reopening', async () => {
    get.mockResolvedValue({ records: [rec()], open: 1, heartbeat: true, kept_today: 1, daily_cap: 6, last_ask: null })
    const onSendToChat = vi.fn().mockResolvedValue('unknown')
    const onSent = vi.fn()
    renderWithProviders(<CrewRecommendationsPane slug="ada" member="ada" onSendToChat={onSendToChat} onSent={onSent} />)
    fireEvent.click(await screen.findByTestId('crew-reco-accept'))
    expect(await screen.findByTestId('crew-reco-send-unconfirmed')).toHaveAttribute('role', 'alert')
    expect(onSent).not.toHaveBeenCalled()
    expect(answer).toHaveBeenCalledTimes(1)
  })

  it('a Later one leaves Open and shows in All', async () => {
    get.mockResolvedValue({ records: [rec({ status: 'later', later_until: 1_800_600_000 })], open: 0, heartbeat: true, kept_today: 1, daily_cap: 6, last_ask: null })
    renderWithProviders(<CrewRecommendationsPane slug="ada" member="ada" />)
    expect(await screen.findByTestId('crew-reco-empty')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('crew-reco-view-all'))
    expect(await screen.findByTestId('crew-reco-status')).toHaveTextContent('Later')
  })

  it('a lost Accept reply that did save offers to send the prompt', async () => {
    get.mockResolvedValueOnce({ records: [rec()], open: 1, heartbeat: true, kept_today: 1, daily_cap: 6, last_ask: null })
      .mockResolvedValue({ records: [rec({ status: 'accepted' })], open: 0, heartbeat: true, kept_today: 1, daily_cap: 6, last_ask: null })
    answer.mockRejectedValueOnce(new Error('connection lost'))
    const onSendToChat = vi.fn().mockResolvedValue('dispatched')
    renderWithProviders(<CrewRecommendationsPane slug="ada" member="ada" onSendToChat={onSendToChat} />)
    fireEvent.click(await screen.findByTestId('crew-reco-accept'))
    expect(await screen.findByTestId('crew-reco-accepted-not-sent')).toHaveAttribute('role', 'alert')
    fireEvent.click(screen.getByTestId('crew-reco-send-now'))
    await waitFor(() => expect(onSendToChat).toHaveBeenCalledTimes(1))
    expect(answer).toHaveBeenCalledTimes(1)
  })

  it('an Accept another tab already made offers no second send', async () => {
    get.mockResolvedValue({ records: [rec()], open: 1, heartbeat: true, kept_today: 1, daily_cap: 6, last_ask: null })
    answer.mockRejectedValueOnce(Object.assign(new Error('changed'), { status: 409 }))
    const onSendToChat = vi.fn()
    renderWithProviders(<CrewRecommendationsPane slug="ada" member="ada" onSendToChat={onSendToChat} />)
    fireEvent.click(await screen.findByTestId('crew-reco-accept'))
    expect(await screen.findByTestId('crew-reco-answer-failed')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-reco-send-now')).toBeNull()
    expect(onSendToChat).not.toHaveBeenCalled()
  })

  it('Dismiss asks for one of the fixed reasons', async () => {
    get.mockResolvedValue({ records: [rec()], open: 1, heartbeat: true, kept_today: 1, daily_cap: 6, last_ask: null })
    renderWithProviders(<CrewRecommendationsPane slug="ada" member="ada" />)
    fireEvent.pointerDown(await screen.findByTestId('crew-reco-more'), { button: 0, pointerType: 'mouse' })
    fireEvent.click(await screen.findByTestId('crew-reco-dismiss'))
    fireEvent.change(screen.getByTestId('crew-reco-reason'), { target: { value: 'already_done' } })
    fireEvent.click(screen.getByTestId('crew-reco-dismiss-confirm'))
    await waitFor(() => expect(answer).toHaveBeenCalledWith('ada', 'ada', 'r0000000001', { action: 'dismiss', reason: 'already_done' }))
  })

  it('All shows every stored one with its outcome, and asks whether an accepted one helped', async () => {
    get.mockResolvedValue({ records: [rec({ status: 'accepted' })], open: 0, heartbeat: true, kept_today: 1, daily_cap: 6, last_ask: { ask_id: 'a1', opened_at: 1_800_000_000, result: 'kept' } })
    renderWithProviders(<CrewRecommendationsPane slug="ada" member="ada" />)
    expect(await screen.findByTestId('crew-reco-empty')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('crew-reco-view-all'))
    expect(await screen.findByTestId('crew-reco-helped')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Yes' }))
    await waitFor(() => expect(answer).toHaveBeenCalledWith('ada', 'ada', 'r0000000001', { action: 'helped' }))
  })
})

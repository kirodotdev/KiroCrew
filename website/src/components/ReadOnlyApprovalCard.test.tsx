/**
 * The read-only transcript's answer cards, outside any composer: the tool card
 * is held per request (a double click never approves the next one), and the
 * decision's receipt, error and status lines and the spawn approval card show.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import type { ReactNode } from 'react'
import { store } from '../store'
import { CARD_FADE_SETTLED } from '../test/approvalCardFixtures'

const hooks = vi.hoisted(() => ({ tool: {} as Record<string, unknown>, spawn: {} as Record<string, unknown> }))
vi.mock('./chat-input/approval', () => ({
  useToolApproval: () => hooks.tool,
  useSpawnApprovals: () => hooks.spawn,
}))
vi.mock('./chat-input/ToolApprovalCard', async (orig) => ({
  ...(await orig<typeof import('./chat-input/ToolApprovalCard')>()),
  ToolApprovalCard: ({ approval }: { approval: { approvalKey: string } }) => <button type="button">Allow once {approval.approvalKey}</button>,
}))
vi.mock('./chat-input/SpawnApprovalCard', () => ({
  SpawnApprovalCard: ({ pendingSpawnApprovals }: { pendingSpawnApprovals: unknown[] }) => (pendingSpawnApprovals.length ? <div data-testid="spawn-card" /> : null),
}))
// Fades run, so a new request on the card is held until its own fade ends.
vi.mock('../hooks/useReducedMotion', () => ({ useReducedMotion: () => false }))

import { ReadOnlyApprovalCard } from './ChatPaneReadOnly'

const wrap = (node: ReactNode) => <Provider store={store}>{node}</Provider>
const pending = (key: string) => ({
  pendingApproval: { id: key }, approvalId: key, approvalKey: key, hasApproval: true,
  approvalNotice: null, setApprovalNotice: vi.fn(), approvalNoticeKind: null, approvalReceiptKey: null, approvalReceiptSlot: null, setApprovalNoticeHeld: vi.fn(),
  showApprovalError: vi.fn(), showApprovalStatus: vi.fn(),
})

beforeEach(() => {
  hooks.tool = pending('req-1')
  hooks.spawn = { pendingSpawnApprovals: [], spawnLivenessError: null, dismissSpawnLivenessError: vi.fn() }
})

describe('ReadOnlyApprovalCard', () => {
  it('holds the card when the next request takes it in place, so a double click cannot approve it', async () => {
    const view = render(wrap(<ReadOnlyApprovalCard slotKey="member-radar" />))
    const motion = () => screen.getByTestId('approval-card-motion') as HTMLElement & { inert: boolean }
    // The first request's card waits for its fade, then takes input.
    expect(motion()).toHaveAttribute('data-settling')
    expect(motion().inert).toBe(true)
    await waitFor(() => expect(motion()).not.toHaveAttribute('data-settling'), CARD_FADE_SETTLED)
    expect(motion().inert).toBe(false)
    // Answered: the queued request takes the card in the same render.
    hooks.tool = pending('req-2')
    view.rerender(wrap(<ReadOnlyApprovalCard slotKey="member-radar" />))
    expect(screen.getByText('Allow once req-2')).toBeInTheDocument()
    // Held again: the second click of a double click lands on nothing.
    expect(motion()).toHaveAttribute('data-settling')
    expect(motion().inert).toBe(true)
  })

  it('shows a failed decision\'s error, with nothing pending', () => {
    hooks.tool = { ...pending('req-1'), pendingApproval: null, approvalId: null, approvalNotice: 'The gateway refused that answer.', approvalNoticeKind: 'error' }
    render(wrap(<ReadOnlyApprovalCard slotKey="member-radar" />))
    expect(screen.getByTestId('approval-decision-error')).toHaveTextContent('The gateway refused that answer.')
  })

  it('shows a standing grant\'s receipt for its own slot', () => {
    hooks.tool = { ...pending('req-1'), pendingApproval: null, approvalId: null, approvalNotice: 'Allowed for this session', approvalNoticeKind: 'granted', approvalReceiptSlot: 'member-radar', approvalReceiptKey: 'req-1' }
    render(wrap(<ReadOnlyApprovalCard slotKey="member-radar" />))
    expect(screen.getByText('Allowed for this session')).toBeInTheDocument()
  })

  it('shows a status line', () => {
    hooks.tool = { ...pending('req-1'), pendingApproval: null, approvalId: null, approvalNotice: 'Waiting for the owner', approvalNoticeKind: 'status' }
    render(wrap(<ReadOnlyApprovalCard slotKey="member-radar" />))
    expect(screen.getByTestId('approval-decision-status')).toHaveTextContent('Waiting for the owner')
  })

  it('shows the Bot\'s own pending spawn approval with no tool request', () => {
    hooks.tool = { ...pending('req-1'), pendingApproval: null, approvalId: null, hasApproval: false }
    hooks.spawn = { ...hooks.spawn, pendingSpawnApprovals: [{ id: 'spawn-1' }] }
    render(wrap(<ReadOnlyApprovalCard slotKey="member-radar" />))
    expect(screen.getByTestId('spawn-card')).toBeInTheDocument()
  })
})

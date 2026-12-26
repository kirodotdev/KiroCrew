/**
 * In an embedded pane that goes offline, a Crew Mode approval card is held like
 * the chat's approval cards: Approve, Reject and Trust send nothing, and
 * nothing is sent on reconnect without a new press.
 */
import { act, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createTestStore } from '../../test/helpers'
import { sseConnected, sseDisconnected } from '../../store/dashboardSlice'
import { OfflineWatcher } from '../OfflineReading'

vi.mock('../../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))
const api = vi.hoisted(() => ({ crewWorkers: vi.fn(), crewWorkerApprove: vi.fn() }))
vi.mock('../../api/client', () => ({ api }))

import CrewApprovalCards from './CrewApprovalCards'

const slots = [{
  key: 'w1', title: 'Worker w1', crew_root: 'root', pending_approval: true,
  pending_approval_info: { origin: 'native', request_id: 'rid-w1', request_mid: 'mid-w1', tool: 'Shell', tool_input: 'ls', tool_kind: 'execute', trust_grantable: '1' },
}]

describe('CrewApprovalCards offline', () => {
  afterEach(() => vi.clearAllMocks())

  it('holds Approve, Reject and Trust while the pane is offline, and sends nothing on reconnect', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    api.crewWorkerApprove.mockResolvedValue({ ok: true })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createTestStore({ dashboard: { slots } } as never)
    await act(async () => {
      render(<QueryClientProvider client={qc}><Provider store={store}><OfflineWatcher /><CrewApprovalCards root="root" /></Provider></QueryClientProvider>)
    })
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    for (const name of ['Approve', 'Reject', 'Trust this crew member']) {
      const b = screen.getByRole('button', { name })
      expect(b.getAttribute('aria-disabled')).toBe('true')
      fireEvent.click(b)
    }
    act(() => { store.dispatch(sseConnected()) })
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    expect(api.crewWorkerApprove).not.toHaveBeenCalled()
  })

  it('spaces the cards with a flex gap, which a display: contents wrapper keeps', async () => {
    // jsdom draws no layout: `space-y-*` margins land on the section's direct
    // children, and an online OfflineInert wrapper is `display: contents`,
    // which takes no margin, so the cards would touch.
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    api.crewWorkerApprove.mockResolvedValue({ ok: true })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createTestStore({ dashboard: { slots } } as never)
    await act(async () => {
      render(<QueryClientProvider client={qc}><Provider store={store}><CrewApprovalCards root="root" /></Provider></QueryClientProvider>)
    })
    act(() => { store.dispatch(sseConnected()) })
    const section = screen.getByTestId('crew-approval-cards')
    expect(section.firstElementChild?.className).toBe('contents')
    expect(section.className).not.toMatch(/space-y-/)
    expect(section.className).toMatch(/\bflex\b.*\bflex-col\b.*\bgap-2\b/)
  })
})

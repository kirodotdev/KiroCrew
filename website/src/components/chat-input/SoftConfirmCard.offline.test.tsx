/**
 * An "Always allow" menu left open as an embedded pane goes offline: a tier
 * writes Settings and then approves the call, so offline it saves nothing,
 * approves nothing, and reads as unavailable.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { sseConnected, sseDisconnected } from '../../store/dashboardSlice'

vi.mock('../../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))
vi.mock('../../api/client', () => ({ api: { setSoftConfirmRow: vi.fn(), addSoftConfirmAllow: vi.fn(), viewerOwnerOk: vi.fn() } }))

import { api } from '../../api/client'
import { SoftConfirmActions } from './SoftConfirmCard'

const setRow = api.setSoftConfirmRow as unknown as ReturnType<typeof vi.fn>
const addAllow = api.addSoftConfirmAllow as unknown as ReturnType<typeof vi.fn>

beforeEach(() => {
  vi.resetAllMocks()
  setRow.mockResolvedValue({ rows: [], all_off: false })
  addAllow.mockResolvedValue({ rows: [], all_off: false, allows: [] })
})

describe('SoftConfirmActions offline', () => {
  it('refuses a tier picked from a menu left open as the pane went offline', async () => {
    const onAllowOnce = vi.fn()
    const { store } = renderWithProviders(<SoftConfirmActions rule="aws-s3-rm-rb" always exact="aws s3 rb s3://old" root="aws s3 rb" ruleLabel="aws s3 rb, rm" disabled={false} className="" onAllowOnce={onAllowOnce} onError={vi.fn()} />)
    act(() => { store.dispatch(sseConnected()) })
    fireEvent.keyDown(screen.getByTestId('soft-confirm-always'), { key: 'Enter' })
    await screen.findByTestId('soft-confirm-always-rule')
    act(() => { store.dispatch(sseDisconnected()) })
    for (const tier of ['exact', 'root', 'rule']) {
      const row = screen.getByTestId(`soft-confirm-always-${tier}`)
      expect(row.getAttribute('aria-disabled')).toBe('true')
      fireEvent.click(row)
    }
    await act(async () => { await Promise.resolve() })
    expect(setRow).not.toHaveBeenCalled()
    expect(addAllow).not.toHaveBeenCalled()
    expect(onAllowOnce).not.toHaveBeenCalled()
  })
})

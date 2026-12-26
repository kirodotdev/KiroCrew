import { describe, it, expect, vi } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'

vi.mock('../../api/client', () => ({
  api: { checkUpdate: vi.fn(), setUpdateChannel: vi.fn() },
  ApiError: class ApiError extends Error {},
}))
vi.mock('../../store', () => ({
  useAppSelector: () => undefined,
  useAppStore: () => ({ getState: () => ({}), dispatch: vi.fn() }),
}))

import { api } from '../../api/client'
import { useAboutPanelGatewayUpdate } from './AboutPanelGatewayUpdate'

describe('gateway channel switch', () => {
  it('replaces the previous channel release notes with the new check', async () => {
    const qc = new QueryClient()
    const wrapper = ({ children }: { children: React.ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
    vi.mocked(api.checkUpdate).mockResolvedValue({ update_available: true, latest_version: '2', changes: 'stable notes', check_status: 'succeeded', channel: 'stable' } as never)
    vi.mocked(api.setUpdateChannel).mockResolvedValue({ update_available: true, latest_version: '3', changes: 'insider notes', check_status: 'succeeded', channel: 'insider' } as never)
    const { result } = renderHook(() => useAboutPanelGatewayUpdate(qc, { checkedAt: null, status: undefined }), { wrapper })
    await act(async () => { await result.current.gwCheck.mutateAsync() })
    expect(result.current.gwChanges).toBe('stable notes')
    await act(async () => { await result.current.gwChannelMutation.mutateAsync('insider') })
    await waitFor(() => expect(result.current.gwChannel).toBe('insider'))
    expect(result.current.gwChanges).toBe('insider notes')
  })
})

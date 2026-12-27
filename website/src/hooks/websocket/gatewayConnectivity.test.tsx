/** The socket layer's connect/disconnect helpers move the store flag AND the
 *  errorReport seam the "Ask the agent" button reads, so the button follows
 *  the real socket state end to end. */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import AskAgentButton from '../../components/AskAgentButton'
import reducer, { selectSlotListWaiting, sseConnected, sseDisconnected, sseStatus } from '../../store/dashboardSlice'
import type { StatusData } from '../../types'
import { __resetGatewayConnectedForTests, isGatewayConnected } from '../../utils/errorReport'
import { markGatewayConnected, markGatewayDisconnected } from './gatewayConnectivity'
import { createAppSlotPush, resetAppSlotPushForTests } from '../../utils/appSlotPush'

beforeEach(() => { __resetGatewayConnectedForTests() })
afterEach(() => { __resetGatewayConnectedForTests() })

describe('gatewayConnectivity helpers', () => {
  it('disconnect dispatches sseDisconnected and hides the hand-off; connect restores both', () => {
    const dispatch = vi.fn()
    render(<AskAgentButton message="Failed to fetch" />)
    expect(screen.getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()

    act(() => markGatewayDisconnected(dispatch as never))
    expect(dispatch).toHaveBeenLastCalledWith(sseDisconnected())
    expect(isGatewayConnected()).toBe(false)
    expect(screen.queryByRole('button', { name: /ask the agent/i })).not.toBeInTheDocument()

    act(() => markGatewayConnected(dispatch as never))
    expect(dispatch).toHaveBeenLastCalledWith(sseConnected())
    expect(isGatewayConnected()).toBe(true)
    expect(screen.getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()
  })

  // A late `/api/status` reply with no socket open must not read as online
  // (#34405): sseStatus stores the status only, so the store flag stays
  // paired with the seam.
  it('sseStatus leaves the store flag alone, keeping it paired with the seam', () => {
    let state = reducer(undefined, { type: '@@INIT' })
    const dispatch = (action: Parameters<typeof reducer>[1]) => { state = reducer(state, action) }

    markGatewayDisconnected(dispatch as never)
    expect(state.connected).toBe(false)
    expect(isGatewayConnected()).toBe(false)

    dispatch(sseStatus({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 } as StatusData))
    expect(state.status?.uptime).toBe('1h')
    expect(state.connected).toBe(false)
    expect(isGatewayConnected()).toBe(false)
  })

  // The look-preview frame drops every socket frame, so no socket list ever
  // confirms its fixture list: a wait for one would never end there.
  it('in the look-preview frame, a connect waits for no socket list', () => {
    const at = window.location.href
    const waitsAfterConnect = () => {
      let state = reducer(undefined, { type: '@@INIT' })
      const dispatch = (action: Parameters<typeof reducer>[1]) => { state = reducer(state, action) }
      markGatewayConnected(dispatch as never)
      return selectSlotListWaiting({ dashboard: state })
    }
    try {
      expect(waitsAfterConnect()).toBe(true)
      window.history.replaceState(null, '', '/chat?look-preview=1')
      expect(waitsAfterConnect()).toBe(false)
    } finally {
      window.history.replaceState(null, '', at)
    }
  })

  it('moves app embeds\' push channel with the same flag', () => {
    resetAppSlotPushForTests(() => 'spec-builder')
    const push = createAppSlotPush('spec-builder')
    const dispatch = vi.fn()
    markGatewayConnected(dispatch as never)
    expect(push.connected('s1')).toBe(true)
    markGatewayDisconnected(dispatch as never)
    expect(push.connected('s1')).toBe(false)
    resetAppSlotPushForTests()
  })
})

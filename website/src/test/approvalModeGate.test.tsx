/**
 * The one gate for approval-mode controls beyond the chat in front of you: the
 * chat menu's "Change default mode" link and YOLO row, and Settings' Default
 * Approval Mode row. The machine owner, and a Shared Crew teammate in a session.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'

const viewer = vi.hoisted(() => ({
  owner: true,
  /** `null`: the owner check failed, so neither answer is known. */
  known: true,
  /** The owner check failed outright (no answer, an error). */
  ownerFailed: false,
  ownerRetry: vi.fn(),
  enabled: [] as unknown[],
  gate: { clears: false, failed: false },
  gateEnabled: [] as unknown[],
  slots: [] as { key: string; teammate_session?: boolean }[],
}))
vi.mock('../hooks/sharedCrew/useSharedCrew', () => ({
  useViewerIsNotOwner: (_client: unknown, enabled: unknown) => {
    viewer.enabled.push(enabled)
    return { owner: viewer.known && viewer.owner, notOwner: viewer.known && !viewer.owner, failed: viewer.ownerFailed, retry: viewer.ownerRetry }
  },
  useViewerClearsOwnerGate: (_client: unknown, enabled: unknown) => {
    viewer.gateEnabled.push(enabled)
    return { ...viewer.gate, retry: () => {} }
  },
}))
vi.mock('../store', () => ({
  useAppSelector: (pick: (s: unknown) => unknown) => pick({ dashboard: { slots: viewer.slots } }),
}))

import { renderHook } from '@testing-library/react'
import { useApprovalModeGate, useCanSetApprovalModes } from '../components/approvalModeGate'

beforeEach(() => {
  viewer.owner = true
  viewer.known = true
  viewer.ownerFailed = false
  viewer.ownerRetry.mockReset()
  viewer.enabled = []
  viewer.gate = { clears: false, failed: false }
  viewer.gateEnabled = []
  viewer.slots = []
})

describe('useCanSetApprovalModes', () => {
  it('opens for the viewer the gateway confirms, on a local session', () => {
    expect(renderHook(() => useCanSetApprovalModes()).result.current).toBe(true)
  })

  it('stays closed for a remote session, whoever views it', () => {
    expect(renderHook(() => useCanSetApprovalModes(true)).result.current).toBe(false)
  })

  it('stays closed while the gateway does not confirm the viewer', () => {
    viewer.owner = false
    expect(renderHook(() => useCanSetApprovalModes()).result.current).toBe(false)
  })

  it('reads the owner check, and sends it only when asked to fetch', () => {
    renderHook(() => useCanSetApprovalModes())
    renderHook(() => useCanSetApprovalModes(false, { fetch: false }))
    expect(viewer.enabled).toEqual([true, false])
  })

  it('opens for a teammate only in a session the gateway marks theirs', () => {
    viewer.owner = false
    viewer.gate = { clears: true, failed: false }
    viewer.slots = [{ key: 'dashboard:1', teammate_session: true }, { key: 'dashboard:bot', teammate_session: false }]
    expect(renderHook(() => useCanSetApprovalModes(false, { sessionKey: 'dashboard:1' })).result.current).toBe(true)
    expect(renderHook(() => useCanSetApprovalModes(false, { sessionKey: 'dashboard:bot' })).result.current).toBe(false)
    expect(renderHook(() => useCanSetApprovalModes(false)).result.current).toBe(false)
    expect(renderHook(() => useCanSetApprovalModes(true, { sessionKey: 'dashboard:1' })).result.current).toBe(false)
  })

  it('opens nothing, owner or teammate, while the owner check has no answer', () => {
    viewer.known = false
    viewer.gate = { clears: true, failed: false }
    viewer.slots = [{ key: 'dashboard:1', teammate_session: true }]
    const { result } = renderHook(() => useApprovalModeGate(false, { sessionKey: 'dashboard:1' }))
    expect(result.current).toMatchObject({ can: false, teammate: false })
  })

  it("asks the teammate check only where it can open the gate, and says when it failed", () => {
    viewer.owner = false
    viewer.gate = { clears: false, failed: true }
    viewer.slots = [{ key: 'dashboard:1', teammate_session: true }]
    const { result } = renderHook(() => useApprovalModeGate(false, { sessionKey: 'dashboard:1' }))
    expect(result.current).toMatchObject({ can: false, checkFailed: true })
    renderHook(() => useApprovalModeGate(false))
    expect(viewer.gateEnabled).toEqual([true, false])
  })

  it('says so in a session when the owner check itself failed, and retries that check', () => {
    viewer.known = false
    viewer.ownerFailed = true
    viewer.slots = [{ key: 'dashboard:1', teammate_session: true }]
    const { result } = renderHook(() => useApprovalModeGate(false, { sessionKey: 'dashboard:1' }))
    expect(result.current).toMatchObject({ can: false, checkFailed: true })
    void result.current.retry()
    expect(viewer.ownerRetry).toHaveBeenCalledTimes(1)
    // In a chat that is no teammate's session nothing is offered, so nothing is said.
    viewer.slots.push({ key: 'dashboard:bot', teammate_session: false })
    const bots = renderHook(() => useApprovalModeGate(false, { sessionKey: 'dashboard:bot' }))
    expect(bots.result.current.checkFailed).toBe(false)
  })

  it('says so when the owner check failed where no session is named, as Settings opened directly', () => {
    viewer.known = false
    viewer.ownerFailed = true
    const { result } = renderHook(() => useApprovalModeGate(false))
    expect(result.current).toMatchObject({ can: false, checkFailed: true })
    void result.current.retry()
    expect(viewer.ownerRetry).toHaveBeenCalledTimes(1)
    expect(renderHook(() => useApprovalModeGate(true)).result.current.checkFailed).toBe(false)
  })
})

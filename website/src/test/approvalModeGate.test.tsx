/**
 * The one gate for approval-mode controls beyond the chat in front of you: the
 * chat menu's "Change default mode" link and YOLO row, and Settings' Default
 * Approval Mode row. Today it is the machine owner (TODO #56814: teammates).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'

const viewer = vi.hoisted(() => ({ owner: true, enabled: [] as unknown[] }))
vi.mock('../hooks/sharedCrew/useSharedCrew', () => ({
  useViewerIsNotOwner: (_client: unknown, enabled: unknown) => { viewer.enabled.push(enabled); return { owner: viewer.owner } },
}))

import { renderHook } from '@testing-library/react'
import { useCanSetApprovalModes } from '../components/approvalModeGate'

beforeEach(() => { viewer.owner = true; viewer.enabled = [] })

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
})

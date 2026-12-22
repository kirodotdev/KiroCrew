/**
 * The one gate for approval-mode controls beyond the chat in front of you: the
 * chat menu's "Change default mode" link and YOLO row, and Settings' Default
 * Approval Mode row. Today it is the machine owner (TODO #56814: teammates).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'

const viewer = vi.hoisted(() => ({ owner: true }))
vi.mock('../hooks/sharedCrew/useSharedCrew', () => ({ useViewerIsNotOwner: () => ({ owner: viewer.owner }) }))

import { renderHook } from '@testing-library/react'
import { useCanSetApprovalModes } from '../components/approvalModeGate'

beforeEach(() => { viewer.owner = true })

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
})

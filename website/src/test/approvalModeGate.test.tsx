/**
 * The one gate for approval-mode controls beyond the chat in front of you: the
 * chat menu's "Change default mode" link and Settings' Default Approval Mode row.
 * The machine owner, and a Shared Crew teammate the gateway says it admits.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'

const viewer = vi.hoisted(() => ({ owner: true as boolean | null, admitted: false, enabled: [] as unknown[], asked: [] as unknown[] }))
vi.mock('../hooks/sharedCrew/useSharedCrew', () => ({
  useViewerIsNotOwner: (_client: unknown, enabled: unknown) => {
    viewer.enabled.push(enabled)
    return { owner: viewer.owner === true, notOwner: viewer.owner === false }
  },
  useViewerIsAdmittedTeammate: (_client: unknown, enabled: unknown) => {
    viewer.asked.push(enabled)
    return { admitted: viewer.admitted && enabled === true }
  },
}))

import { renderHook } from '@testing-library/react'
import { useCanSetApprovalModes } from '../components/approvalModeGate'

beforeEach(() => { viewer.owner = true; viewer.admitted = false; viewer.enabled = []; viewer.asked = [] })

describe('useCanSetApprovalModes', () => {
  it('opens for the viewer the gateway confirms is the owner, on a local session', () => {
    expect(renderHook(() => useCanSetApprovalModes()).result.current).toBe(true)
  })

  it('opens for a teammate the gateway says it admits', () => {
    viewer.owner = false
    viewer.admitted = true
    expect(renderHook(() => useCanSetApprovalModes()).result.current).toBe(true)
  })

  it('stays closed for a viewer who is neither, and for a remote session', () => {
    viewer.owner = false
    expect(renderHook(() => useCanSetApprovalModes()).result.current).toBe(false)
    viewer.admitted = true
    expect(renderHook(() => useCanSetApprovalModes(true)).result.current).toBe(false)
  })

  it('stays closed while the gateway has not said who the viewer is', () => {
    viewer.owner = null
    viewer.admitted = true
    expect(renderHook(() => useCanSetApprovalModes()).result.current).toBe(false)
  })

  it('sends its reads only when asked to fetch', () => {
    viewer.owner = false
    renderHook(() => useCanSetApprovalModes())
    renderHook(() => useCanSetApprovalModes(false, { fetch: false }))
    expect(viewer.enabled).toEqual([true, false])
    expect(viewer.asked).toEqual([true, false])
  })
})

/**
 * Settings > Display's Bot status mark, as every avatar surface draws it:
 * the orbit by default, the still coloured dot once chosen, and a flip that
 * redraws a mounted avatar with no reload.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'

import type { AvatarFaceState } from '../../lib/crewAvatarState'
import { SYNC_EVENT } from '../../hooks/usePersistedBool'
import { CREW_STATUS_DOT_KEY } from '../../hooks/useCrewStatusDot'
import { createConnectedTestStore, renderWithProviders } from '../../test/helpers'

// The face's own observation is useCrewAvatarState's to test; here it is
// whatever the case sets, handed to the overlay the way the real face does.
let face: AvatarFaceState = 'idle'
vi.mock('../CrewStateAvatar', () => ({
  default: ({ overlay }: { overlay?: (s: AvatarFaceState) => React.ReactNode }) => (
    <>
      <span data-testid="face" />
      {overlay?.(face)}
    </>
  ),
}))

import CrewMonitoredAvatar from './CrewMonitoredAvatar'
import { crewDotStatus } from './CrewStatusDot'

type Slot = { key: string; mode: string; running?: boolean; pending_approval?: boolean; needs_input?: boolean }

function show({ watch = false, slots = [] as Slot[], surface }: { watch?: boolean; slots?: Slot[]; surface?: 'page' | 'elevated' } = {}) {
  const store = createConnectedTestStore({ dashboard: { slots } as never })
  return renderWithProviders(
    <CrewMonitoredAvatar seed="ada" slotKey="member-ada" watch={watch} surface={surface} size={36} indicatorTestId="member-loop-indicator" />,
    { store },
  )
}

afterEach(() => {
  face = 'idle'
  localStorage.clear()
})

describe('CrewMonitoredAvatar status mark', () => {
  it('needs no store under the default orbit, as before', () => {
    // Several hosts' tests render the avatar with no Redux Provider; only the
    // colored dot reads the slots.
    render(<CrewMonitoredAvatar seed="ada" watch size={36} indicatorTestId="member-loop-indicator" />)
    expect(screen.getByTestId('member-loop-indicator')).toBeTruthy()
  })

  it('keeps the orbit by default and draws no status dot', () => {
    show({ watch: true })
    expect(screen.getByTestId('member-loop-indicator')).toBeTruthy()
    expect(screen.queryByTestId('member-loop-indicator-status-dot')).toBeNull()
  })

  it('swaps the orbit for a named, still dot once chosen', () => {
    localStorage.setItem(CREW_STATUS_DOT_KEY, '1')
    face = 'working'
    show({ watch: true })
    expect(screen.queryByTestId('member-loop-indicator')).toBeNull()
    const dot = screen.getByTestId('member-loop-indicator-status-dot')
    expect(dot.dataset.status).toBe('working')
    expect(dot.getAttribute('role')).toBe('img')
    expect(dot.getAttribute('aria-label')).toBe('Working')
    expect(dot.getAttribute('title')).toBe('Working')
    expect(dot.className).toContain('bg-ok')
    expect(dot.className).not.toMatch(/animate|transition/)
  })

  it('shows on watch in the info colour and nothing for an idle Bot', () => {
    localStorage.setItem(CREW_STATUS_DOT_KEY, '1')
    const { unmount } = show({ watch: true })
    const dot = screen.getByTestId('member-loop-indicator-status-dot')
    expect(dot.dataset.status).toBe('on_watch')
    expect(dot.className).toContain('bg-info')
    unmount()
    show()
    expect(screen.queryByTestId('member-loop-indicator-status-dot')).toBeNull()
  })

  it('reads needs-you off the slot, and it outranks working', () => {
    localStorage.setItem(CREW_STATUS_DOT_KEY, '1')
    face = 'working'
    show({ slots: [{ key: 'member-ada', mode: 'member', running: true, pending_approval: true }] })
    const dot = screen.getByTestId('member-loop-indicator-status-dot')
    expect(dot.dataset.status).toBe('needs_you')
    expect(dot.className).toContain('bg-warn')
  })

  it('cuts the dot out of the surface it sits on: the page by default, a popover when elevated', () => {
    localStorage.setItem(CREW_STATUS_DOT_KEY, '1')
    const { unmount } = show({ watch: true })
    const pageDot = screen.getByTestId('member-loop-indicator-status-dot')
    expect(pageDot.className).toMatch(/(^| )border-bg( |$)/)
    expect(pageDot.className).not.toContain('border-bg-elevated')
    unmount()
    show({ watch: true, surface: 'elevated' })
    const popoverDot = screen.getByTestId('member-loop-indicator-status-dot')
    expect(popoverDot.className).toContain('border-bg-elevated')
    expect(popoverDot.className).not.toMatch(/(^| )border-bg( |$)/)
  })

  it('switches a mounted avatar without a reload', () => {
    show({ watch: true })
    expect(screen.getByTestId('member-loop-indicator')).toBeTruthy()
    act(() => {
      window.dispatchEvent(new CustomEvent(SYNC_EVENT, { detail: { key: CREW_STATUS_DOT_KEY, value: true } }))
    })
    expect(screen.queryByTestId('member-loop-indicator')).toBeNull()
    expect(screen.getByTestId('member-loop-indicator-status-dot').dataset.status).toBe('on_watch')
  })
})

describe('crewDotStatus', () => {
  it('ranks needs you, then working, then failed, then on watch', () => {
    expect(crewDotStatus('working', true, true)).toBe('needs_you')
    expect(crewDotStatus('working', false, true)).toBe('working')
    expect(crewDotStatus('error', false, true)).toBe('failed')
    expect(crewDotStatus('done', false, true)).toBe('on_watch')
    expect(crewDotStatus('idle', false, false)).toBeNull()
    expect(crewDotStatus('done', false, false)).toBeNull()
  })
})

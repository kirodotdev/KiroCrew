/**
 * The roster row's presence dot and the still status dot share the face's
 * bottom-right corner, so the row draws presence only while the orbit style is
 * on; with the status dot chosen, that dot says "working" instead.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { MemberRosterRow } from '../../api/client'
import { CREW_STATUS_DOT_KEY } from '../../hooks/useCrewStatusDot'

vi.mock('../../components/crew/CrewMonitoredAvatar', () => ({
  default: () => <span data-testid="avatar-stub" />,
}))

import CrewmateRowBody from './CrewmateRowBody'

const signals = { running: true, needsYou: false, unread: false, patrolling: false, goal: false }
const row = { name: 'ada', slug: 'ada', slot_key: 'member-ada', running: true, last_message: 'on it' } as MemberRosterRow

function show() {
  return render(
    <div><CrewmateRowBody m={row} signals={signals} automation={null} slotKey="member-ada" size={36} surface="page" testIdPrefix="member" /></div>,
  )
}

afterEach(() => localStorage.clear())

describe('CrewmateRowBody presence dot', () => {
  it('shows while the Bot works under the default orbit', () => {
    show()
    expect(screen.getByTestId('member-presence-dot')).toBeTruthy()
  })

  it('steps aside for the status dot, keeping the spoken word', () => {
    localStorage.setItem(CREW_STATUS_DOT_KEY, '1')
    show()
    expect(screen.queryByTestId('member-presence-dot')).toBeNull()
    expect(screen.getByTestId('member-working-label').textContent).toBe('Working')
  })
})

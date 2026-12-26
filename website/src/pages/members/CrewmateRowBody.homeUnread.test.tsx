/**
 * With home channels on, a Bot's row shows the home channel's unread count;
 * with no count, a chat left unread (a failed turn only its transcript shows)
 * keeps the row's unread dot instead of an empty space.
 */
import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { MemberRosterRow } from '../../api/client'

vi.mock('../../components/crew/CrewMonitoredAvatar', () => ({
  default: () => <span data-testid="avatar-stub" />,
}))

import CrewmateRowBody from './CrewmateRowBody'

const row = { name: 'ada', slug: 'ada', slot_key: 'member-ada', running: false, last_message: 'on it' } as MemberRosterRow
const show = (homeUnread: number, unread: boolean) => render(
  <div><CrewmateRowBody m={row} signals={{ running: false, needsYou: false, unread, patrolling: false, goal: false, homeUnread }} automation={null} slotKey="member-ada" size={36} surface="page" testIdPrefix="member" /></div>,
)

describe('CrewmateRowBody with a home channel', () => {
  it('shows the home count when there is one', () => {
    show(2, true)
    expect(screen.getByTestId('member-home-unread')).toHaveTextContent('2')
    expect(screen.queryByTestId('member-unread-dot')).toBeNull()
  })

  it('keeps the unread dot for an unread chat when the home count is 0', () => {
    show(0, true)
    expect(screen.getByTestId('member-unread-dot')).toBeTruthy()
  })

  it('draws neither when both are read', () => {
    show(0, false)
    expect(screen.queryByTestId('member-unread-dot')).toBeNull()
    expect(screen.getByTestId('member-unread-space')).toBeTruthy()
  })
})

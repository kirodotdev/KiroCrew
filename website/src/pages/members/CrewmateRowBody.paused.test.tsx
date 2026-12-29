/**
 * The Bots page row's status line: a Bot paused from its Profile card shows a
 * Paused chip where the Stopped chip sits, named for a screen reader; a row
 * without `paused` shows none.
 */
import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { MemberRosterRow } from '../../api/client'

vi.mock('../../components/crew/CrewMonitoredAvatar', () => ({
  default: () => <span data-testid="avatar-stub" />,
}))

import CrewmateRowBody from './CrewmateRowBody'

const signals = { running: false, needsYou: false, unread: false, patrolling: false, goal: false }
const row = (over: Partial<MemberRosterRow> = {}): MemberRosterRow => ({
  name: 'ada', slug: 'ada', slot_key: 'member-ada', running: false, last_message: 'on it', ...over,
} as MemberRosterRow)

function show(m: MemberRosterRow) {
  return render(
    <div><CrewmateRowBody m={m} signals={signals} automation={null} slotKey={m.slot_key} size={36} surface="bg" testIdPrefix="member" /></div>,
  )
}

describe('CrewmateRowBody paused chip', () => {
  it('shows Paused in the status line while the Bot is paused', () => {
    show(row({ paused: true }))
    const chip = screen.getByTestId('member-paused-indicator')
    expect(chip.textContent).toContain('Paused')
    expect(chip.querySelector('.sr-only')?.textContent).toBe('This bot is paused')
  })

  it('shows no chip otherwise', () => {
    show(row())
    expect(screen.queryByTestId('member-paused-indicator')).toBeNull()
  })
})

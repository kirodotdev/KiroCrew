// The markers on a Bot's row, read off one `MemberSignals`: which state draws
// what, and what a screen reader hears.
import { describe, expect, it, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import type { MemberRosterRow } from '../../api/client'
import type { MemberSignals } from './rosterFilter'

vi.mock('../../components/CrewStateAvatar', () => ({ default: () => <span data-testid="avatar-stub" /> }))
import CrewmateRowBody from './CrewmateRowBody'

const QUIET: MemberSignals = { running: false, needsYou: false, unread: false, patrolling: false, goal: false }

function show(signals: Partial<MemberSignals>, name = 'oncall') {
  // The record says running; the signals decide.
  const m = { name, slug: name, slot_key: `member-${name}`, running: true, last_message: 'Swept the board' } as MemberRosterRow
  render(
    <button type="button">
      <CrewmateRowBody m={m} signals={{ ...QUIET, ...signals }} automation={null} slotKey={m.slot_key} size={36} surface="page" testIdPrefix="member" />
    </button>,
  )
  return screen.getByRole('button')
}

describe('CrewmateRowBody signals', () => {
  it('needs-you is a named dot with the state written beside it, said once', () => {
    const row = show({ needsYou: true })
    expect(within(row).getByTestId('member-needs-you-dot')).toHaveAccessibleName('Needs your approval or answer')
    expect(within(row).getByTestId('member-needs-you')).toHaveTextContent('Needs you')
    expect(row).toHaveAccessibleName(/oncall.*Needs your approval or answer/)
    expect(row).not.toHaveAccessibleName(/Needs you\b.*Needs you/)
    expect(within(row).queryByTestId('member-unread-dot')).toBeNull()
    expect(within(row).queryByTestId('member-presence-dot')).toBeNull()
  })

  it('working is the dot on the face, and a word for the screen reader only', () => {
    const row = show({ running: true })
    expect(within(row).getByTestId('member-presence-dot')).toBeInTheDocument()
    expect(within(row).getByTestId('member-working-label')).toHaveClass('sr-only')
    expect(row).toHaveAccessibleName(/oncall.*Working/)
  })

  it('a quiet row shows no marker, whatever the record itself says', () => {
    const row = show({})
    for (const id of ['presence-dot', 'working-label', 'needs-you-dot', 'unread-dot', 'goal-mark', 'loop-label']) {
      expect(within(row).queryByTestId(`member-${id}`)).toBeNull()
    }
  })

  it('a row parked on you AND unread shows both markers, needs-you first', () => {
    const row = show({ needsYou: true, unread: true })
    expect(within(row).getAllByRole('img').map((el) => el.getAttribute('data-testid'))).toEqual(['member-needs-you-dot', 'member-unread-dot'])
  })

  it('a read row keeps the unread dot’s box, so the preview width does not change when the dot comes and goes', () => {
    // jsdom has no layout, so this pins the structure: a read row holds an
    // empty, hidden box with the dot's size classes in the dot's place.
    const read = show({}, 'radar')
    const space = within(read).getByTestId('member-unread-space')
    expect(space).toHaveAttribute('aria-hidden', 'true')
    expect(space).toBeEmptyDOMElement()
    expect(read).not.toHaveAccessibleName(/Unread/)
    const dot = (() => { document.body.innerHTML = ''; return within(show({ unread: true })).getByTestId('member-unread-dot') })()
    for (const cls of ['w-2', 'h-2', 'shrink-0']) {
      expect(space).toHaveClass(cls)
      expect(dot).toHaveClass(cls)
    }
    expect(dot).toHaveAccessibleName('Unread message')
  })

  it('a goal is a named mark on the name line; on watch is spoken, not written', () => {
    const row = show({ goal: true, patrolling: true })
    expect(within(row).getByTestId('member-goal-mark')).toHaveAccessibleName('Has a goal')
    expect(within(row).getByTestId('member-loop-label')).toHaveClass('sr-only')
    expect(within(row).getByTestId('member-loop-indicator')).toBeInTheDocument()
    expect(row).toHaveAccessibleName(/oncall.*Has a goal.*On watch/)
  })

  it('the face wrapper is a flex box, so no text line box grows it below the face and pulls it off the text centre', () => {
    // jsdom has no layout, so this pins the structure Chromium measured: a
    // BLOCK wrapper around the inline-flex avatar opened a line box whose strut
    // descent grew the box, and the row's `items-center` left the face high.
    const face = within(show({ running: true })).getByTestId('member-face')
    expect(face).toHaveClass('flex')
    expect(face.firstElementChild).toHaveClass('inline-flex')
  })
})

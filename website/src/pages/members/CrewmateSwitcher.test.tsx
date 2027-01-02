import { describe, it, expect, vi } from 'vitest'
import { createRef } from 'react'
import { render, screen, fireEvent, within } from '@testing-library/react'
import type { MemberRosterRow } from '../../api/client'
import type { MemberSignals } from './rosterFilter'

/* The Bot list put away into one header chip: the other Bots' faces, a chevron,
 * and the one signal that lights it. The chip holds no list: hover and
 * ArrowDown float the page's roster (`useRosterFloat`, pinned in
 * MembersPage.rosterFloat.test.tsx) and a press is the page's. Beside it
 * `CrewmateUnreadColumn` (issue #19045), which the page draws under the chip:
 * one pill per unread crewmate, capped, each opening that thread, the "+N" pill
 * asking the page to float the roster.
 */

vi.mock('../../components/CrewStateAvatar', () => ({
  default: ({ seed }: { seed: string }) => <span data-testid="avatar-stub">{seed}</span>,
}))
import CrewmateSwitcher, { CrewmateUnreadColumn, unreadOthers } from './CrewmateSwitcher'

const row = (name: string, overrides: Partial<MemberRosterRow> = {}): MemberRosterRow => ({
  name, slug: name.toLowerCase().replace(/\s+/g, '-'), bound: true, slot_key: `member-${name}`, running: false,
  kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default', model: '',
  ...overrides,
} as MemberRosterRow)

const MEMBERS = [
  row('oncall', { kiro_agent: 'kirocrew-oncall' }),
  row('scribe', { running: true }),
  row('Radar One', { display_name: 'Radar One', kiro_agent: 'radar-template', last_message: 'Swept the board' } as Partial<MemberRosterRow>),
  row('fixer'),
]

const FLOAT = { floating: false, chipRef: createRef<HTMLButtonElement>(), chipProps: {} } as Parameters<typeof CrewmateSwitcher>[0]['float']

function setup(props: Partial<Parameters<typeof CrewmateSwitcher>[0]> = {}) {
  const onPress = vi.fn()
  render(<CrewmateSwitcher members={MEMBERS} activeName="scribe" onPress={onPress} float={FLOAT} {...props} />)
  return { onPress }
}

const chip = () => screen.getByTestId('crewmate-switcher')
const QUIET: MemberSignals = { running: false, needsYou: false, unread: false, patrolling: false, goal: false }
/** The page's resolver, as a map by name: anyone not listed is quiet. */
const signalsBy = (by: Record<string, Partial<MemberSignals>>) => (m: MemberRosterRow): MemberSignals => ({ ...QUIET, ...by[m.name] })

describe('CrewmateSwitcher', () => {
  it('announces the open phone drawer when no list is floating', () => {
    setup({ drawerOpen: true })
    expect(chip()).toHaveAttribute('aria-expanded', 'true')
  })

  it('stacks the OTHER mates\' faces in roster order, and draws nothing that grows or opens of its own', () => {
    const { onPress } = setup()
    const faces = within(chip()).getAllByTestId('avatar-stub').map((f) => f.textContent)
    // Three faces at most, none of them the open crewmate: the identity pill
    // beside the chip already shows that face, and a copy here read as a
    // duplicate rather than as "the rest of the crew".
    expect(faces).toEqual(['oncall', 'Radar One', 'fixer'])
    // A hover has one step, the roster: no word slides in first.
    expect(screen.queryByTestId('crewmate-switcher-label')).toBeNull()
    expect(chip()).toHaveAccessibleName('Bots')
    expect(chip()).toHaveAttribute('title', 'Switch bot')
    expect(chip()).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(chip())
    expect(onPress).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.queryByRole('listbox')).toBeNull()
  })

  it('says the roster is out while it floats', () => {
    setup({ float: { ...FLOAT, floating: true } })
    expect(chip()).toHaveAttribute('aria-expanded', 'true')
  })

  it('falls back to the open mate\'s own face when it is the whole roster', () => {
    setup({ members: [MEMBERS[1]] })
    const faces = within(chip()).getAllByTestId('avatar-stub').map((f) => f.textContent)
    expect(faces).toEqual(['scribe'])
  })

  // The first Mate's entrance (#23207): while Mate's face is centre stage the
  // folded roster is the only roster on screen, so its stack holds Mate's
  // face unpainted, box kept, exactly as the pill's slot and a roster row do.
  it('holds the face of the mate on stage unpainted, keeping its place in the stack', () => {
    setup({ members: [MEMBERS[1]], faceOnStageFor: 'scribe' })
    const face = within(chip()).getByTestId('crewmate-switcher-face')
    expect(face).toHaveAttribute('data-entrance-empty', '')
    expect(face).toHaveStyle({ visibility: 'hidden' })
    expect(within(face).getByTestId('avatar-stub')).toHaveTextContent('scribe')
  })

  it('leaves every face painted when no mate is on stage', () => {
    setup()
    for (const face of within(chip()).getAllByTestId('crewmate-switcher-face')) {
      expect(face).not.toHaveAttribute('data-entrance-empty')
      expect(face).not.toHaveStyle({ visibility: 'hidden' })
    }
  })

  it('the closed chip shows a needs-you dot, and says so, only when a mate OTHER than the open one needs you', () => {
    const { unmount } = render(
      <CrewmateSwitcher members={MEMBERS} activeName="scribe" onPress={vi.fn()} float={FLOAT} signals={signalsBy({ oncall: { needsYou: true } })} />,
    )
    expect(screen.getByTestId('crewmate-switcher-needs-you')).toBeInTheDocument()
    expect(chip()).toHaveAttribute('data-needs-you', 'true')
    expect(chip()).toHaveAccessibleName('Bots, Needs your approval or answer')
    unmount()

    // Only the OPEN crewmate needs you: its thread is on screen, so the chip
    // stays quiet.
    render(
      <CrewmateSwitcher members={MEMBERS} activeName="scribe" onPress={vi.fn()} float={FLOAT} signals={signalsBy({ scribe: { needsYou: true } })} />,
    )
    expect(screen.queryByTestId('crewmate-switcher-needs-you')).toBeNull()
    expect(chip()).not.toHaveAttribute('data-needs-you')
    expect(chip()).toHaveAccessibleName('Bots')
  })

  it('working and unread elsewhere do not light the chip — only needs-you does', () => {
    render(
      <CrewmateSwitcher members={MEMBERS} activeName="scribe" onPress={vi.fn()} float={FLOAT} signals={signalsBy({ oncall: { running: true, unread: true } })} />,
    )
    expect(screen.queryByTestId('crewmate-switcher-needs-you')).toBeNull()
    expect(chip()).toHaveAccessibleName('Bots')
  })
})

describe('CrewmateUnreadColumn', () => {
  it('unreadOthers lists the rows the unread column draws', () => {
    const signals = signalsBy({ scribe: { unread: true }, fixer: { unread: true }, oncall: { unread: true } })
    const rows = unreadOthers(MEMBERS, 'scribe', signals)
    expect(rows.map((m) => m.name)).toEqual(['oncall', 'fixer'])
    render(<CrewmateUnreadColumn members={MEMBERS} activeName="scribe" onPick={vi.fn()} onMore={vi.fn()} signals={signals} />)
    expect(screen.getByTestId('crewmate-switcher-unread-column')).toHaveAttribute('data-count', String(rows.length))
  })

  it('unreadOthers lists nothing when no signals are given', () => {
    expect(unreadOthers(MEMBERS, 'scribe')).toEqual([])
  })

  const pills = () => screen.queryAllByTestId('crewmate-switcher-unread-pill')
  const column = (props: Partial<Parameters<typeof CrewmateUnreadColumn>[0]> = {}) => {
    const onPick = vi.fn()
    const onMore = vi.fn()
    const view = render(<CrewmateUnreadColumn members={MEMBERS} activeName="scribe" onPick={onPick} onMore={onMore} {...props} />)
    return { onPick, onMore, ...view }
  }

  it('one named pill per unread mate other than the open one, in roster order; a click picks it', () => {
    const { onPick } = column({ signals: signalsBy({ fixer: { unread: true }, oncall: { unread: true } }) })
    expect(screen.getByTestId('crewmate-switcher-unread-column')).toHaveAttribute('data-count', '2')
    expect(pills().map((p) => p.getAttribute('data-member'))).toEqual(['oncall', 'fixer'])
    // The pill IS the unread signal, so its name says who and why.
    expect(pills()[0]).toHaveAccessibleName('oncall, Unread message')
    expect(pills()[0]).toHaveAttribute('title', 'Unread message')
    expect(pills()[0]).toHaveTextContent('oncall')
    fireEvent.click(pills()[1])
    expect(onPick).toHaveBeenCalledWith('fixer')
    // No "+N" pill: every unread crewmate got its own.
    expect(screen.queryByTestId('crewmate-switcher-unread-more')).toBeNull()
  })

  it('draws nothing when nothing is unread, nor for the OPEN mate alone', () => {
    const { unmount } = column()
    expect(pills()).toHaveLength(0)
    expect(screen.getByTestId('crewmate-switcher-unread-column')).toHaveAttribute('data-count', '0')
    unmount()
    // The open crewmate's thread is on screen: its unread is being read.
    column({ signals: signalsBy({ scribe: { unread: true } }) })
    expect(pills()).toHaveLength(0)
  })

  it('a hidden row (the column\'s hide rule) gets no pill even when unread', () => {
    const hidden = row('ghostwriter', { has_dm_message: false, dashboard_created: false } as Partial<MemberRosterRow>)
    column({ members: [...MEMBERS, hidden], signals: signalsBy({ ghostwriter: { unread: true } }) })
    expect(pills()).toHaveLength(0)
  })

  it('past four pills the rest fold into one "+N" pill that asks for the list', () => {
    const many = ['a', 'b', 'c', 'd', 'e', 'f'].map((n) => row(n))
    const unread = Object.fromEntries(many.map((m) => [m.name, { unread: true }]))
    const { onMore } = column({ members: [MEMBERS[1], ...many], signals: signalsBy(unread) })
    expect(pills().map((p) => p.getAttribute('data-member'))).toEqual(['a', 'b', 'c', 'd'])
    const more = screen.getByTestId('crewmate-switcher-unread-more')
    expect(more).toHaveTextContent('+2 more')
    fireEvent.click(more)
    expect(onMore).toHaveBeenCalledTimes(1)
  })

  it('each pill sits in its own animated row, so it grows in and shrinks out', () => {
    column({ signals: signalsBy({ fixer: { unread: true } }) })
    const rows = screen.getAllByTestId('crewmate-switcher-unread-row')
    expect(rows).toHaveLength(1)
    // The row clips its content while its height animates; the gap above the
    // pill rides inside the row so it animates with it. The clip box is padded
    // by the focus ring's reach (and pulled back by a matching negative
    // margin), so a keyboard focus ring on the pill is not cut off.
    expect(rows[0].className).toContain('overflow-hidden')
    expect(rows[0].className).toContain('px-[3px]')
    expect(rows[0].className).toContain('-mx-[3px]')
    expect(pills()[0].className).toContain('mt-1.5')
  })
})

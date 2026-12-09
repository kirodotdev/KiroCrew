// The phone thread header marks its roster drawer toggle when another Bot has
// an unread reply, and names that state.
import { createRef } from 'react'
import { screen } from '@testing-library/react'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import { MembersPageThreadHeader } from './MembersPageThreadHeader'
import type { MemberSignals } from './rosterFilter'

const noop = () => {}
const ACTIVE = { name: 'mate', display_name: 'Mate', slot_key: 'member-mate', avatar: '' }
const OTHER = { name: 'other', display_name: 'Other', slot_key: 'member-other', avatar: '' }
const QUIET: MemberSignals = { running: false, needsYou: false, unread: false, patrolling: false, goal: false }

type Opts = {
  headerInBar?: boolean
  rosterDrawerAvailable?: boolean
  rosterDrawerOpen?: boolean
  unread?: string[]
  members?: unknown[]
}

function mount({ headerInBar = true, rosterDrawerAvailable = true, rosterDrawerOpen = false, unread = [], members = [ACTIVE, OTHER] }: Opts = {}) {
  const topbarSlot = headerInBar ? document.body.appendChild(document.createElement('div')) : null
  const props = {
    layout: { rosterPinned: false, switcherSlotRef: createRef(), setRosterPin: noop, panelVisible: false, showOpener: true },
    profileCard: {
      pillFaceRef: createRef(), openProfile: noop, requestCloseProfile: noop, togglePanel: noop,
      schedGuardRef: { current: () => Promise.resolve(true) }, schedAtStakeRef: { current: () => false },
    },
    drawers: { rosterDrawerOpen, openRosterDrawer: noop, rosterDrawerAvailable },
    rosterView: { isRunning: () => false, orderedMembers: members, toggleStar: noop, starPending: new Set() },
    thread: { activeSlot: ACTIVE.slot_key, confirmedSlot: ACTIVE.slot_key, entranceFaceHidden: false },
    threadView: {
      threadHeaderRef: createRef(), setSwitcherOpenRequest: noop, switcherOpenRequest: 0, topbarSlot,
      headerInBar, pillActivity: { kind: 'idle', label: '' },
    },
    rosterSignals: {
      automationOf: () => null,
      isLoopOn: () => false,
      signalsOf: (m: { name: string }): MemberSignals => ({ ...QUIET, unread: unread.includes(m.name) }),
    },
    profileFlight: { faceFlight: null },
    navigation: { openMember: noop },
    navigate: noop, location: { state: null }, setSearchParams: noop,
    profile: null, openQuick: noop, createHeld: null, active: ACTIVE,
  }
  return renderWithProviders(<MembersPageThreadHeader {...(props as never)} />, { store: createTestStore() })
}

const dot = () => screen.queryByTestId('member-back-unread-dot')

describe('thread header drawer toggle unread mark', () => {
  it('shows a dot and names the unread state in the shell bar when another Bot is unread', () => {
    mount({ unread: ['other'] })
    const toggle = screen.getByTestId('member-back')
    expect(dot()).not.toBeNull()
    expect(dot()).toHaveAttribute('aria-hidden', 'true')
    expect(dot()?.getAttribute('style')).toContain('var(--ok)')
    expect(toggle).toHaveAccessibleName('Toggle bots, Unread message')
    expect(toggle).toHaveAttribute('title', 'Toggle bots')
    expect(toggle.className).toContain('relative')
  })

  it('keeps the dot while the drawer is open', () => {
    mount({ unread: ['other'], rosterDrawerOpen: true })
    expect(dot()).not.toBeNull()
    expect(screen.getByTestId('member-back')).toHaveAttribute('aria-expanded', 'true')
  })

  it('shows the dot on the Glass chip when the header is not in the bar', () => {
    mount({ unread: ['other'], headerInBar: false })
    expect(dot()).not.toBeNull()
    expect(screen.getByTestId('member-back')).toHaveAccessibleName('Toggle bots, Unread message')
  })

  it('shows no dot when only the open Bot is unread', () => {
    mount({ unread: ['mate'] })
    expect(dot()).toBeNull()
  })

  it('shows no dot and keeps the plain name when nothing is unread', () => {
    mount()
    expect(dot()).toBeNull()
    expect(screen.getByTestId('member-back')).toHaveAccessibleName('Toggle bots')
  })

  it('shows no dot when the toggle is the back arrow', () => {
    mount({ unread: ['other'], rosterDrawerAvailable: false })
    expect(dot()).toBeNull()
    expect(screen.getByTestId('member-back')).toHaveAccessibleName('Toggle bots')
  })

  it('shows no dot when the only unread Bot is one the roster hides by default', () => {
    mount({ unread: ['other'], members: [ACTIVE, { ...OTHER, has_dm_message: false }] })
    expect(dot()).toBeNull()
  })
})

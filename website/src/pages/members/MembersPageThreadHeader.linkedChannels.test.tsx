// The Bot thread header mounts the linked-channel chip on the CONFIRMED slot
// only: its rows write, and a roster or cached key can name a session the
// member-thread endpoint refused (#34978).
import { createRef } from 'react'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { useQuery } from '@tanstack/react-query'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import { MembersPageThreadHeader } from './MembersPageThreadHeader'
import { sseSlots } from '../../store/dashboardSlice'
import { api } from '../../api/client'
import type { ChatSlot } from '../../types'

vi.mock('../../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../../api/client')>()
  return { ...mod, api: { ...mod.api, channelTargets: vi.fn() } }
})

/** The menu gives the focus back one task after it is gone, so wait past both. */
async function menuClosed() {
  await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())
  await act(() => new Promise(done => setTimeout(done, 0)))
}

const SLOT = 'member-mate.memory-member-mate-zzq'
const noop = () => {}

function mount(confirmedSlot: string, { linked = true, headerInBar = false, onOpenSearch }: {
  linked?: boolean; headerInBar?: boolean; onOpenSearch?: () => void
} = {}) {
  const store = createTestStore()
  store.dispatch(sseSlots([{
    key: SLOT, messages: 0, running: false,
    links: linked
      ? [{ channel: 'slack', label: 'Slack', target: 'D1', binding: 'b-1', direction: 'out', drives_session: true, live: true }]
      : [],
  } as ChatSlot]))
  const active = { name: 'mate', display_name: 'Mate', slot_key: SLOT, avatar: '' }
  const props = {
    layout: { rosterPinned: false, switcherSlotRef: createRef(), setRosterPin: noop, panelVisible: false, showOpener: true },
    profileCard: {
      pillFaceRef: createRef(), openProfile: noop, requestCloseProfile: noop, togglePanel: noop,
      schedGuardRef: { current: () => Promise.resolve(true) }, schedAtStakeRef: { current: () => false },
    },
    drawers: { rosterDrawerOpen: false, openRosterDrawer: noop, rosterDrawerAvailable: false },
    rosterView: { isRunning: () => false, orderedMembers: [active], toggleStar: noop, starPending: new Set() },
    thread: { activeSlot: SLOT, confirmedSlot, entranceFaceHidden: false },
    threadView: {
      threadHeaderRef: createRef(), setSwitcherOpenRequest: noop, switcherOpenRequest: 0, topbarSlot: null,
      headerInBar, pillActivity: { kind: 'idle', label: '' },
    },
    rosterSignals: { automationOf: () => null, isLoopOn: () => false, signalsOf: () => ({}) },
    profileFlight: { faceFlight: null },
    navigation: { openMember: noop },
    navigate: noop, location: { state: null }, setSearchParams: noop,
    profile: null, openQuick: noop, createHeld: null, active, onOpenSearch,
  }
  return renderWithProviders(<><MembersPageThreadHeader {...(props as never)} /><TargetsAnswered /></>, { store })
}

/** Renders once the shared channel-target read has answered: an observer on
 *  the same query is notified in the same batch as the header's. */
function TargetsAnswered() {
  const { data } = useQuery({ queryKey: ['channel-targets'], queryFn: () => [], enabled: false })
  return data ? <i data-testid="zzq-targets-answered" /> : null
}

describe('MembersPageThreadHeader linked-channel chip', () => {
  beforeEach(() => {
    vi.mocked(api.channelTargets).mockResolvedValue([] as never)
  })

  it('shows the chip for a confirmed Slack-linked Bot slot', () => {
    mount(SLOT)
    expect(screen.getByTestId('member-linked-channels')).toBeInTheDocument()
  })

  it.each([false, true])('an unlinked Bot chat with nothing to connect keeps Search in the header (phone bar: %s)', async headerInBar => {
    const onOpenSearch = vi.fn()
    mount(SLOT, { linked: false, headerInBar, onOpenSearch })
    await screen.findByTestId('zzq-targets-answered')
    const trail = screen.getByTestId('member-thread-header-trail')
    const search = within(trail).getByTestId('member-header-search')
    expect(within(trail).queryByTestId('member-linked-channels')).toBeNull()
    // Search and the panel opener, and no third control.
    expect(within(trail).getAllByRole('button')).toHaveLength(2)
    fireEvent.click(search)
    expect(onOpenSearch).toHaveBeenCalledTimes(1)
  })

  it('shows no chip while the thread holds only the roster or cached key', () => {
    mount('')
    expect(screen.getByTestId('member-thread-header')).toBeInTheDocument()
    expect(screen.queryByTestId('member-linked-channels')).toBeNull()
  })

  it('Search in the chip menu opens its field with the focus still there', async () => {
    // The field mounts only when Search is picked, as the chat's search box does.
    const host = document.createElement('input')
    onTestFinished(() => host.remove())
    mount(SLOT, { onOpenSearch: () => { document.body.append(host); host.focus() } })
    const chip = screen.getByTestId('member-linked-channels')
    fireEvent.keyDown(chip, { key: 'Enter' })
    fireEvent.click(await screen.findByTestId('member-header-search'))
    await waitFor(() => expect(host).toHaveFocus())
    await menuClosed()
    expect(host).toHaveFocus()
  })
})

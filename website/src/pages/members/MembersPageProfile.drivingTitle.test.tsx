/**
 * The Profile card's Sessions tab names an untitled driving session
 * "Untitled session", never by its internal slot key (#20908), and a click on a
 * row expands it in place: it never opens the session or leaves the page.
 *
 * The card is rendered for real; only its heavy siblings are stubbed, and the
 * panel stub mounts the `sessionsBody` it is handed, which is the list under test.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createTestStore } from '../../test/helpers'
import type { ReactNode } from 'react'

const crewWorkerRecap = vi.fn()
vi.mock('../../api/client', async (orig) => {
  const real = await orig<typeof import('../../api/client')>()
  return {
    ...real,
    api: {
      ...real.api,
      crewWorkers: () => Promise.reject(Object.assign(new Error('not found'), { status: 404 })),
      crewWorkerRecap: (root: string, worker: string) => crewWorkerRecap(root, worker),
    },
  }
})

vi.mock('./CrewProfilePanel', () => ({
  default: ({ sessionsBody }: { sessionsBody: ReactNode }) => <div>{sessionsBody}</div>,
}))
vi.mock('./CrewNotesTab', () => ({ default: () => null }))
vi.mock('./CrewGoals', () => ({ default: () => null, CrewSpendSections: () => null, spendSummary: () => '', useMemberGoals: () => ({}) }))
vi.mock('./CrewProfileSettings', () => ({ default: () => null }))
vi.mock('../../components/CrewWakeSection', () => ({ default: () => null }))
vi.mock('./CrewBotPauseControl', () => ({ default: () => null, CrewBotPausedLine: () => null, }))
// The page's one pause read (the card's Pause pill, its paused line and the
// Usage card's Paused since); the store mounted here is empty.
vi.mock('../chat/command-center/CrewWorkerList', async (orig) => ({
  ...await orig<typeof import('../chat/command-center/CrewWorkerList')>(),
  useCrewWorkerSummary: () => ({ rootPaused: false, pausedAt: '' }),
}))

import { MembersPageProfileCard } from './MembersPageProfile'

type MembersPageProfileCardProps = Parameters<typeof MembersPageProfileCard>[0]

type Slot = { key: string; title: string; created_by: string; mate_root?: string }

function mountCard(slots: Slot[], openSessionGuarded = vi.fn(), openSessionInPanel = vi.fn()) {
  const ref = { current: () => false }
  const member = { name: 'mate', slot_key: 'chat-mate' }
  const props = {
    crewEditing: { profileRegistryQuery: { data: undefined, isError: false } },
    profileCard: { cardFaceRef: { current: null }, schedGuardRef: ref, schedAtStakeRef: ref, requestCloseProfile: vi.fn(), clearProfileSetting: vi.fn() },
    rosterView: { isRunning: () => false, activeView: member },
    thread: { activeSlot: '', freshStart: { isPending: false }, askFreshStart: vi.fn(), confirmedSlot: '' },
    sidePanel: {
      profileCardW: 400, activeMemberKey: 'mate', openCrewView: vi.fn(), openSessionGuarded, openSessionInPanel,
      drivingSessions: slots,
    },
    schedules: {
      schedAgentField: '', profileGoalsQuery: { data: undefined, isError: false },
      schedulesCountQuery: { isPending: false, isError: false }, schedulesForActive: [],
      setSchedDraftDirty: vi.fn(), setSchedSaving: vi.fn(), requestCancelSchedDraft: vi.fn(),
    },
    profileFlight: {
      nowTs: 0, reduceMotion: true, profileDocked: true, faceFlight: null,
      profileAutomation: null, profileMonitorReadState: undefined,
    },
    navigate: vi.fn(),
    leave: vi.fn(),
    setEditingCrew: vi.fn(),
    profile: { tab: 'sessions', openNonce: 0, placement: 'docked' },
    threadColumnRef: { current: null },
    slotsLoaded: true,
    active: member,
    activeSlug: '',
    activeMemberName: '',
    onGoalsDraftChange: vi.fn(),
  } as unknown as MembersPageProfileCardProps
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={qc}><Provider store={createTestStore()}><MembersPageProfileCard {...props} /></Provider></QueryClientProvider>)
  return { openSessionGuarded, openSessionInPanel, navigate: props.navigate as unknown as ReturnType<typeof vi.fn> }
}

describe('MembersPageProfileCard Sessions tab rows', () => {
  it('labels an untitled session "Untitled session" and keeps a named one', async () => {
    mountCard([
      { key: 'chat-3-1785440411', title: '', created_by: 'mate', mate_root: 'mate' },
      { key: 'chat-named', title: 'Fix the parser', created_by: 'mate', mate_root: 'mate' },
    ])
    const rows = await screen.findAllByTestId('mate-session-row')
    const [untitled, named] = rows
    expect(untitled.textContent).toContain('Untitled session')
    expect(untitled.textContent).not.toContain('chat-3-1785440411')
    expect(named.textContent).toContain('Fix the parser')
  })

  it('opens the clicked row in the side panel, not in place and not on the chat page', async () => {
    const { openSessionGuarded, openSessionInPanel, navigate } = mountCard([{ key: 'chat-named', title: 'Fix the parser', created_by: 'mate', mate_root: 'mate' }])
    fireEvent.click(await screen.findByTestId('mate-session-open'))
    expect(openSessionInPanel).toHaveBeenCalledWith('chat-named')
    expect(screen.queryByTestId('mate-recap')).toBeNull()
    expect(crewWorkerRecap).not.toHaveBeenCalled()
    expect(openSessionGuarded).not.toHaveBeenCalled()
    expect(navigate).not.toHaveBeenCalled()
  })
})

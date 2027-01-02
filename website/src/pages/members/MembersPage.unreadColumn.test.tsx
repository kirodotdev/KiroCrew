import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { __resetPanelTabs } from '../../hooks/usePanelTabs'
import { markSlotUnread } from '../../store/dashboardSlice'

/* The unread column that hangs under the thread header's switcher chip
 * (`MembersPageThreadHeader`): one pill per OTHER crewmate with an unread
 * message, and a "+N" pill once there are more than fit. Picking a pill opens
 * that crewmate through the page's own switch path; "+N" opens the switcher's
 * list instead of choosing for the reader. */

vi.mock('../../api/client', () => ({
  api: {
    members: vi.fn(),
    // The owner check behind Import from file (`useViewerIsNotOwner`): the owner.
    viewerOwnerOk: vi.fn(() => Promise.resolve(true)),
    teams: { list: vi.fn(() => Promise.resolve({ teams: [] })) },
    crewBoard: vi.fn(() => Promise.reject(Object.assign(new Error('no_ledger'), { status: 404 }))),
    memberThread: vi.fn(),
    memberActivity: vi.fn(() => Promise.resolve({ slug: '', member: '', capped: false, entries: [] })),
    memberBriefing: vi.fn(() => Promise.resolve({ slug: '', member: '', supported: true, text: '', updated_ts: null, redacted: false, truncated: false })),
    sessionCrewLogProjections: vi.fn(() => Promise.resolve({ folds: {}, resolved: true, writesDrained: true })),
    autonudgeList: vi.fn(() => Promise.resolve({ enabled: true, loops: [] })),
  },
}))

vi.mock('../chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../chat/FilesHomePanel', () => ({ default: () => null }))
vi.mock('../chat/FolderPanel', () => ({ default: () => null }))
vi.mock('../../components/DiffPanel', () => ({ default: () => null }))
vi.mock('../../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../../components/ArtifactPanel', () => ({ default: () => null }))
vi.mock('../../components/WebPreviewPanel', () => ({ default: () => null }))
vi.mock('../../components/McpAppFrame', () => ({ default: () => null }))
vi.mock('../../components/LazyCliPanel', () => ({
  default: () => null,
}))
vi.mock('../../components/terminalSessions', () => ({
  disposeTerminalSession: vi.fn(),
  useDeleteTerminalSession: () => ({ mutate: vi.fn() }),
}))
vi.mock('../../utils/terminalRegistry', () => ({
  useTerminalEnabled: () => true,
  useTerminalTitle: () => 'Terminal',
}))
vi.mock('../../components/ChatPane', () => ({
  default: ({ slotKey }: { slotKey: string }) => <div data-testid="chat-pane-stub">{slotKey}</div>,
}))

import { api } from '../../api/client'
import MembersPage from './MembersPage'

function row(name: string) {
  return {
    name, slug: name, bound: true, slot_key: `member-${name}`, running: false,
    kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default', model: '',
  }
}

/** A thread open is a chain: the roster read resolves, the URL sync picks the
 *  crewmate, the thread-open POST (`api.memberThread`) resolves, and only then
 *  does the pane mount with the confirmed slot key. A loaded shard can take
 *  longer than the 1 s default to walk it, so the waits on it say how long. */
const THREAD_OPEN_TIMEOUT_MS = 5000

/** Opens `oncall` with the other crewmates on the roster beside it. */
async function openOncall(others: string[]) {
  ;(api.members as ReturnType<typeof vi.fn>).mockResolvedValue({ members: [row('oncall'), ...others.map(row)], default_agent: 'kirocrew' })
  ;(api.memberThread as ReturnType<typeof vi.fn>).mockImplementation((slug: string) =>
    Promise.resolve({ slot_key: `member-${slug}`, slug, member: slug, created: true }))
  const utils = renderWithProviders(<MembersPage />, { route: '/members?member=oncall' })
  // Roster read -> URL sync -> thread-open POST -> pane mount (THREAD_OPEN_TIMEOUT_MS).
  await waitFor(() => expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-oncall'), { timeout: THREAD_OPEN_TIMEOUT_MS })
  return utils
}

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  __resetPanelTabs()
  Object.defineProperty(window, 'innerWidth', { value: 1440, configurable: true, writable: true })
})

describe('MembersPage thread header unread column', () => {
  it('opens the mate whose unread pill is picked', async () => {
    const { store } = await openOncall(['research'])
    act(() => { store.dispatch(markSlotUnread('member-research')) })
    const column = screen.getByTestId('crewmate-unread-column-slot')
    const pill = await within(column).findByTestId('crewmate-switcher-unread-pill')
    fireEvent.click(pill)
    // The pick runs the same chain for `research`: switch -> thread-open POST -> pane mount.
    await waitFor(() => expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-research'), { timeout: THREAD_OPEN_TIMEOUT_MS })
    expect(api.memberThread).toHaveBeenLastCalledWith('research')
  })

  it('"+N" floats the roster, focus in its search, rather than opening a mate', async () => {
    const others = ['alpha', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot']
    const team = 'abc123abc123'
    vi.mocked(api.teams.list).mockResolvedValueOnce({ teams: [{ id: team, name: 'Team', members: others }] })
    localStorage.setItem('mc-members-starred-only', '1')
    localStorage.setItem('mc-members-source', 'package')
    localStorage.setItem('mc-members-status', '["working"]')
    localStorage.setItem('mc-members-teams-collapsed', JSON.stringify([team]))
    const { store } = await openOncall(others)
    act(() => { for (const n of others) store.dispatch(markSlotUnread(`member-${n}`)) })
    const column = screen.getByTestId('crewmate-unread-column-slot')
    const more = await within(column).findByTestId('crewmate-switcher-unread-more')
    expect(screen.getByTestId('member-roster')).toHaveAttribute('data-mode', 'hidden')
    fireEvent.click(more)
    await waitFor(() => expect(screen.getByTestId('member-roster')).toHaveAttribute('data-mode', 'floating'))
    await waitFor(() => expect(screen.getByTestId('member-search')).toHaveFocus())
    const roster = within(screen.getByTestId('member-roster'))
    for (const name of others) expect(roster.getByText(name)).toBeVisible()
    // The saved filters and the fold are back with the full list.
    fireEvent.click(screen.getByTestId('member-roster-hide'))
    expect(roster.queryByText('foxtrot')).toBeNull()
    expect(localStorage.getItem('mc-members-starred-only')).toBe('1')
    expect(localStorage.getItem('mc-members-source')).toBe('package')
    expect(localStorage.getItem('mc-members-status')).toBe('["working"]')
    expect(localStorage.getItem('mc-members-teams-collapsed')).toBe(JSON.stringify([team]))
    expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-oncall')
  })
})

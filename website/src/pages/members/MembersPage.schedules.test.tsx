import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { screen, fireEvent, waitFor, within, act, cleanup } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { NavigationLeaveGuardProvider, useMayLeaveForNavigation } from '../../components/NavigationLeaveGuard'
import { __resetPanelTabs } from '../../hooks/usePanelTabs'
import { browserStageStore } from '../../hooks/useBrowserLive.stage'
import { MotionGlobalConfig } from 'framer-motion'
import { setActiveSlot } from '../../store/chatSlice'

/* The crewmate's schedules, on the Profile card (crewmate-panel IA).
 *
 * The side panel used to carry the crew editor's Schedules pane as a fourth
 * chip with a live/total badge. The panel is the Dashboard and the Workspace
 * file browser now; what wakes a crewmate is the card's Schedules tab — a
 * READABLE list, one row per schedule, no count anywhere — and "New schedule"
 * pushes the crew editor's OWN pane (`CrewWakeSection`) as a page over the
 * card, so there is still exactly one schedules editor in the product. These
 * cases pin:
 *
 *   - The strip has no Schedules chip and no badge; the card's tab lists only
 *     what is attributed to THIS crewmate (immutable id first), and a job
 *     belonging to nobody is nobody's — the default crewmate included.
 *   - New schedule mounts the real `CrewWakeSection`, and a schedule created
 *     there is filed exactly as before: `member_id` is the crewmate's NAME,
 *     `agent` the template for a persisted identity, the display name for a
 *     legacy one.
 *   - The unsaved-draft guards that matter on this surface still ask: the
 *     card's own close / back / outside-click, a crewmate switch from the
 *     switcher, a team row, the narrow-window Back, a driving-session row, a
 *     closed-session link, the route itself, and a reload — and an in-flight
 *     create is never discardable.
 *     Panel-only hides, file opens, Side Chat switches, and Workspace from a
 *     FLOATING card keep the Profile draft mounted and therefore do not ask;
 *     Workspace from the DOCKED column unmounts the card and does.
 */

/** A closed worker session a Bot's reply links to (#55751): on disk, not open. */
const CLOSED = vi.hoisted(() => ({ key: 'chat-138-1784661951', stem: 'dashboard_chat-138-1784661951', title: 'Worker report' }))
/** How each closed-session click ended, kept outside the pane stub, which a Bot switch remounts. */
const closedOutcome = vi.hoisted(() => vi.fn())

vi.mock('../../api/client', () => ({
  api: {
    members: vi.fn(),
    // A closed-session link's lookup and the resume its click starts. The resume
    // never answers: the case asks only what was requested.
    sessionMeta: vi.fn(() => Promise.resolve({ key: CLOSED.stem, title: CLOSED.title })),
    resumeChatSlot: vi.fn(() => new Promise(() => {})),
    // The owner check behind Import from file (`useViewerIsNotOwner`): the owner.
    viewerOwnerOk: vi.fn(() => Promise.resolve(true)),
    teams: { list: vi.fn(() => Promise.resolve({ teams: [] })) },
    // The warm greeting's read of the crewmate's work ledger. No ledger is the
    // state every case not about the greeting wants: the chat opens bare.
    crewBoard: vi.fn(() => Promise.reject(Object.assign(new Error('no_ledger'), { status: 404 }))),
    memberThread: vi.fn(),
    memberActivity: vi.fn(() => Promise.resolve({ slug: '', member: '', capped: false, entries: [] })),
    memberProjections: vi.fn(() => Promise.resolve({ asOfSeq: 0, values: {} })),
    memberBriefing: vi.fn(() => Promise.resolve({ slug: '', member: '', supported: true, text: '', updated_ts: null, redacted: false, truncated: false })),
    autonudgeList: vi.fn(() => Promise.resolve({ enabled: true, loops: [] })),
    autonudgeForSlot: vi.fn(() => Promise.resolve({ enabled: true, loop: null })),
    monitorForSlot: vi.fn(() => Promise.resolve({ enabled: true, monitor: null })),
    // The card's description comes from the crew registry; none of these cases need one.
    kirocrewAgents: vi.fn(() => Promise.resolve({ agents: [], default_agent: 'kirocrew' })),
    // The card's list and the pushed section read one cron list and filter it per
    // crewmate. Each case sets its own jobs.
    crons: vi.fn(() => Promise.resolve({ jobs: [] })),
    // The Export view's plan and its one lessons draft.
    memberExportPreview: vi.fn(() => Promise.resolve({
      name: 'oncall', filename: 'oncall.crewmate', description: '', model: '', dashboard: '', avatar: '',
      rules: null, goals: null, crons: [], skills: [], mcp_servers: [], mcp_in_file: false, left_out: [], fingerprint: 'f',
    })),
    memberExportLessonsDraft: vi.fn(() => Promise.resolve({ text: '' })),
    // The create the draft-guard cases drive; each one controls its own resolution.
    createCron: vi.fn(() => Promise.resolve({ ok: true, id: 'j-new' })),
    updateCron: vi.fn(() => Promise.resolve({ ok: true })),
    defaultAgent: vi.fn(() => Promise.resolve({ default_agent: 'kirocrew' })),
    // Reached by the pushed section's row controls via `useCronActions`.
    toggleCron: vi.fn(() => Promise.resolve({})),
    runCron: vi.fn(() => Promise.resolve({})),
    cancelCron: vi.fn(() => Promise.resolve({})),
    cronToChat: vi.fn(() => Promise.resolve({})),
    models: vi.fn(() => Promise.resolve([])),
    agentCatalog: vi.fn(() => Promise.resolve({ agents: [], default_agent: 'kirocrew' })),
    workspaces: vi.fn(() => Promise.resolve({ workspaces: [] })),
    kirocrewConfig: vi.fn(() => Promise.resolve({ agents: {} })),
    // The goal record. The Schedules tab's Heartbeat row reads it too
    // (`schedules.heartbeat`), so the quiet default is a whole record with no
    // goal, not a bare `{ goals: [] }`.
    memberGoals: {
      get: vi.fn(() => Promise.resolve({
        slug: '', member: '', goals: [], key_results: [], reports: [], removed_goal: null, removed_key_result: null,
        schedules: { time: '09:00', timezone: '', daily: false, weekly: false, weekday: 1, monthly: false, month_day: 1, heartbeat: false, interval: 60 },
        limits: { goal_text_max_chars: 2000, key_result_text_max_chars: 200, key_result_value_max_chars: 40, key_result_reading_max_chars: 120 },
      })),
      setGoal: vi.fn(), setKeyResults: vi.fn(), setSchedules: vi.fn(),
    },
    sendChat: vi.fn(),
    // The starters box on the Settings page saves through this one.
    updateKirocrewAgent: vi.fn(() => Promise.resolve({ ok: true })),
  },
}))

/* Panel bodies that are not this file's business. */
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
vi.mock('../../components/ChatPane', async () => {
  const { useContext, useState } = await import('react')
  const { ClosedSessionCtx } = await import('../../components/markdown/contexts')
  /** What a transcript link to a CLOSED session asks of the page's provider. */
  function ClosedSessionProbe() {
    const closed = useContext(ClosedSessionCtx)
    const [answer, setAnswer] = useState('')
    return (
      <>
        <button onClick={() => { void closed.lookup?.(CLOSED.key).then((row) => setAnswer(row?.title ?? 'none')) }}>Look up closed session</button>
        <button onClick={() => { void closed.open?.({ key: CLOSED.stem, title: CLOSED.title }).then((a) => { closedOutcome(a); setAnswer(a) }) }}>Open closed session</button>
        <span data-testid="closed-session-answer">{answer}</span>
      </>
    )
  }
  return {
    // Driving-session, closed-session and quiet-chat links are page-owned exits
    // from the pushed schedule form, so the stub exposes them directly. File and
    // Side Chat actions stay inside the Members page and must leave Profile mounted.
    default: ({
      slotKey,
      onSessionOpen,
      onOpenCrewWorkLog,
      onOpenCapabilities,
      openSideChat,
      onFileOpen,
      threads,
    }: {
      slotKey: string
      onSessionOpen?: (k: string) => void
      onOpenCrewWorkLog?: () => void
      onOpenCapabilities?: (member: string, fix: 'capabilities' | 'member' | 'profile' | 'harness') => void
      openSideChat?: (slot: string) => boolean
      onFileOpen?: (path: string) => void
      threads?: { onOpen?: (mid: string) => void }
    }) => (
      <div data-testid="chat-pane-stub">
        {slotKey}
        <button onClick={() => onSessionOpen?.('chat-77')}>Open driving session</button>
        <ClosedSessionProbe />
        <button onClick={onOpenCrewWorkLog}>Open quiet sessions</button>
        {/* An error card's fixes: this bot's harness, another member's Capabilities. */}
        <button onClick={() => onOpenCapabilities?.(slotKey.replace('member-', ''), 'profile')}>Open bot harness</button>
        <button onClick={() => onOpenCapabilities?.('reviewer', 'capabilities')}>Open other capabilities</button>
        <button onClick={() => onOpenCapabilities?.('', 'harness')}>Open agent harness setting</button>
        <button onClick={() => openSideChat?.(slotKey)}>Open side chat</button>
        <button onClick={() => onFileOpen?.('/tmp/readme.md')}>Open file</button>
        {/* A reply's thread footer, offered only while reply threads are on. */}
        {threads?.onOpen && <button onClick={() => threads.onOpen?.('m-1')}>Open reply thread</button>}
      </div>
    ),
  }
})
// The reply thread itself is not this file's business: the case that opens one
// only asks whether it is still on screen.
vi.mock('./ThreadPanel', () => ({ default: () => <div data-testid="thread-panel" /> }))
vi.mock('../../api/threads', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/threads')>()
  return { ...actual, threadsApi: { ...actual.threadsApi, summary: vi.fn(() => Promise.resolve({ threads: {} })) } }
})

const navigateSpy = vi.fn()
vi.mock('react-router-dom', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-router-dom')>()
  return { ...actual, useNavigate: () => navigateSpy }
})

import { api } from '../../api/client'
import MembersPage, { CREW_SCHEDULES_TAB_ID } from './MembersPage'
// Loaded up front: the page draws its side panel through LazySidePanel, and a
// chunk already in the module graph resolves at once.
import '../chat/SidePanel'
import { wakesCrew } from '../../components/crew/wakesCrew'

/** Wide enough to dock the panel beside the thread — see `panelSitsBeside`. */
const WIDE_WINDOW = 1440
const NARROW_WINDOW = 900

function row(overrides: Record<string, unknown> = {}) {
  return {
    name: 'oncall', slug: 'oncall', bound: true, slot_key: 'member-oncall', running: false,
    kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default', model: '',
    ...overrides,
  }
}

/** Two jobs on `oncall`, one of them paused, plus one belonging to nobody. */
const JOBS = [
  { id: 'j1', name: 'triage new issues', message: 'go', enabled: true, schedule: '0 9 * * *', last_status: 'ok', agent: 'shared-template', member_id: 'oncall' },
  { id: 'j2', name: 'weekly digest', message: 'go', enabled: false, schedule: 'every 7d', last_status: '', agent: 'shared-template', member_id: 'oncall' },
  { id: 'j3', name: 'nightly backup', message: 'go', enabled: true, schedule: 'every 24h', last_status: 'ok', agent: '', member_id: '' },
]

function setWindowWidth(px: number) {
  Object.defineProperty(window, 'innerWidth', { value: px, configurable: true, writable: true })
}

function mockRoster(members: Array<Record<string, unknown>>) {
  ;(api.members as ReturnType<typeof vi.fn>).mockResolvedValue({ members, default_agent: 'kirocrew' })
  // Echo the requested slug: a fixed answer would report `member: <first>` for every
  // crewmate, which the page reads as a slug collision and renders instead of the thread.
  ;(api.memberThread as ReturnType<typeof vi.fn>).mockImplementation((slug: string) =>
    Promise.resolve({ slot_key: `member-${slug}`, slug, member: members.find((m) => m.slug === slug)?.name ?? slug, created: false }),
  )
}

/** Opens `name`'s thread, and answers the page's store. The roster rows are the only
 *  `name` text on screen then. */
async function openCrewmate(name = 'oncall', alsoRoster: string[] = []) {
  mockRoster([name, ...alsoRoster].map((n) => row({ name: n, slug: n, slot_key: `member-${n}` })))
  const { store } = renderWithProviders(
    <NavigationLeaveGuardProvider>
      <MembersPage />
      <LeaveProbe />
      <MenuProfileProbe />
    </NavigationLeaveGuardProvider>,
  )
  fireEvent.click(await screen.findByText(name))
  await waitFor(() => expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent(`member-${name}`))
  await screen.findByTestId('member-identity-pill')
  return store
}

/** The header pill opens the card; its Schedules tab is the list. */
async function openSchedulesTab() {
  fireEvent.click(screen.getByTestId('member-identity-pill'))
  const card = await screen.findByTestId('crew-profile-panel')
  fireEvent.click(within(card).getByRole('tab', { name: 'Schedules' }))
  return await screen.findByTestId('crew-schedule-list')
}

/** "New schedule" pushes the crew editor's pane with its form already open. */
async function openCreateForm() {
  fireEvent.click(screen.getByTestId('crew-schedule-create'))
  const page = await screen.findByTestId('crew-profile-page-new-schedule')
  const section = await within(page).findByTestId('crew-wake-section')
  await screen.findByLabelText('Name')
  return section
}

async function typeDraft(name = 'Check the board') {
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: name } })
  fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'Read the board.' } })
}

/** Open the thread, the card, the Schedules tab, the create form, and type a draft. */
async function openDraft(name = 'oncall', alsoRoster: string[] = []) {
  await openCrewmate(name, alsoRoster)
  await openSchedulesTab()
  const section = await openCreateForm()
  await typeDraft()
  return section
}

/** Answer the discard question. Scoped to the dialog: the section's own "Cancel new
 *  schedule" toggle is on screen at the same time and matches the same name. */
async function answer(choice: 'Cancel' | 'Discard') {
  const ask = await screen.findByRole('dialog')
  fireEvent.click(within(ask).getByRole('button', { name: new RegExp(choice, 'i') }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
}

/** The floating card unmounts only after its exit fade (`FACE_FLIGHT_SECS`), which can
 *  outlast waitFor's 1 s on a loaded runner. A case that waits for the card to close skips it. */
function skipCardFade() {
  MotionGlobalConfig.skipAnimations = true
  onTestFinished(() => { MotionGlobalConfig.skipAnimations = false })
}

const rows = () => screen.getAllByTestId('crew-schedule-row')
const strip = () =>
  within(screen.getByTestId('side-panel-leading-tabs')).getAllByRole('tab').map((t) => t.getAttribute('aria-label'))

/** Stands in for an app-shell navigation surface (sidebar, palette, Back): asks the
 *  page's registered leave guards and records the answer. */
function LeaveProbe() {
  const mayLeave = useMayLeaveForNavigation()
  const [answer, setAnswer] = useState('')
  return (
    <button type="button" data-testid="leave-probe" onClick={() => setAnswer(String(mayLeave()))}>
      {answer}
    </button>
  )
}
/** Stands in for the sidebar bot row menu's Profile on an address that differs from
 *  the one on screen: asks the page's guards, then pushes the carrier marked
 *  `leaveGranted` (mateRowMenu.tsx). */
function MenuProfileProbe() {
  const mayLeave = useMayLeaveForNavigation()
  const [, setSearchParams] = useSearchParams()
  const open = () => {
    if (mayLeave()) setSearchParams({ member: 'oncall', via: 'menu' }, { state: { openMateSessions: true, tab: 'profile', leaveGranted: true } })
  }
  return <button type="button" data-testid="menu-profile-probe" aria-label="Menu profile probe" onClick={open} />
}
/** Does the page hold the document open right now? The `beforeunload` listener and the
 *  published navigation stake are armed off ONE flag on adjacent lines, and this is the
 *  half a test can see: a cancelled unload event means the flag is up. */
const holdsDocument = () =>
  !window.dispatchEvent(new Event('beforeunload', { cancelable: true }))
const askToLeave = () => {
  fireEvent.click(screen.getByTestId('leave-probe'))
  return screen.getByTestId('leave-probe').textContent
}

beforeEach(() => {
  vi.clearAllMocks()
  // Back to the factory's answer: a case may hold a check pending.
  vi.mocked(api.sessionMeta).mockReset()
  localStorage.clear()
  delete (window as unknown as { __kirocrewPluginHandlesFiles?: boolean }).__kirocrewPluginHandlesFiles
  __resetPanelTabs()
  setWindowWidth(WIDE_WINDOW)
  vi.mocked(api.crons).mockResolvedValue({ jobs: JOBS } as never)
  vi.mocked(api.defaultAgent).mockResolvedValue({ default_agent: 'kirocrew' } as never)
  // Reply threads off, unless a case turns them on.
  vi.mocked(api.kirocrewConfig).mockResolvedValue({ agents: {} } as never)
})

describe('MembersPage Profile card Schedules tab', () => {
  it('the side panel carries no Schedules chip and no count badge — the strip is Dashboard and Sessions', async () => {
    await openCrewmate()
    // Waits across LazySidePanel's lazyRetry import of SidePanel.
    await waitFor(() => expect(strip()).toEqual(['Dashboard', 'Sessions']), { timeout: 5000 })
    expect(screen.queryByTestId(`side-panel-leading-tab-${CREW_SCHEDULES_TAB_ID}`)).toBeNull()
    expect(screen.queryByTestId('member-schedules-count')).toBeNull()
    // Nor is the editor's pane mounted anywhere before the card asks for it.
    expect(screen.queryByTestId('crew-wake-section')).toBeNull()
  })

  it('lists this mate\'s schedules as readable rows — name, when, state — and no others', async () => {
    await openCrewmate()
    const list = await openSchedulesTab()
    await waitFor(() => expect(within(list).getAllByTestId('crew-schedule-row')).toHaveLength(2))
    const [first, second] = rows()
    expect(first).toHaveTextContent('triage new issues')
    expect(first).toHaveTextContent('0 9 * * *')
    expect(first).toHaveAttribute('data-state', 'on')
    expect(second).toHaveTextContent('weekly digest')
    expect(second).toHaveAttribute('data-state', 'paused')
    // The ownerless job is not this crewmate's: `oncall` is not the default crew.
    expect(list).not.toHaveTextContent('nightly backup')
    // Readable, not the editor: no wake rows, no section, and still no count.
    expect(within(list).queryByTestId('wake-row')).toBeNull()
    expect(screen.queryByTestId('crew-wake-section')).toBeNull()
    expect(screen.queryByTestId('member-schedules-count')).toBeNull()
  })

  it('matches a private schedule on the mate\'s IMMUTABLE id, not its display name', async () => {
    // The fixtures above all have name === slug, which cannot tell the two identities
    // apart. A private schedule's `member_id` is the slug, so for a crewmate whose
    // display name is not already its own slug, matching on the name showed nothing.
    mockRoster([row({ name: 'Radar One', slug: 'radar-one', slot_key: 'member-radar-one' })])
    vi.mocked(api.crons).mockResolvedValue({
      jobs: [
        { id: 'p1', name: 'triage', message: 'go', enabled: true, schedule: '0 9 * * *', last_status: '', agent: 'shared-template', member_id: 'radar-one' },
        { id: 'p2', name: 'sweep', message: 'go', enabled: false, schedule: 'every 6h', last_status: '', agent: 'shared-template', member_id: 'radar-one' },
      ],
    } as never)
    renderWithProviders(<NavigationLeaveGuardProvider><MembersPage /><LeaveProbe /></NavigationLeaveGuardProvider>)
    fireEvent.click(await screen.findByText('Radar One'))
    await waitFor(() => expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-radar-one'))
    await screen.findByTestId('member-identity-pill')
    const list = await openSchedulesTab()
    await waitFor(() => expect(within(list).getAllByTestId('crew-schedule-row')).toHaveLength(2))
  })

  it('does not hand the default mate a job that belongs to nobody', async () => {
    // `kirocrew` IS the default crew, and the crew editor's pane WOULD list the
    // ownerless job there (`wakesCrew`'s last fallback). The card does not: it answers
    // what wakes this crewmate, and a schedule with no crewmate is nobody's.
    await openCrewmate('kirocrew')
    const list = await openSchedulesTab()
    await within(list).findByTestId('crew-schedule-empty')
    expect(list).not.toHaveTextContent('nightly backup')
  })

  it('a mate nothing wakes gets the quiet line, in the panel\'s own words', async () => {
    vi.mocked(api.crons).mockResolvedValue({ jobs: [] } as never)
    await openCrewmate()
    const list = await openSchedulesTab()
    expect(await within(list).findByTestId('crew-schedule-empty')).toHaveTextContent(/Nothing wakes this bot on its own yet/i)
    // No `0` anywhere — not on the rail, not in the list.
    expect(screen.queryByTestId('member-schedules-count')).toBeNull()
    expect(within(screen.getByTestId('crew-profile-tabs')).queryByText('0')).toBeNull()
  })

  it.each([
    ['a daily goal check-in', { daily: true }],
    ['a weekly goal check-in', { weekly: true }],
    ['a monthly goal check-in', { monthly: true }],
    ['the Heartbeat', { heartbeat: true }],
  ])('neither the tab nor the New schedule page says nothing wakes the mate while %s is on', async (_label, on) => {
    // The check-ins and the Heartbeat wake the mate from the Proactive rows
    // above the list, so the empty line says only that there are no schedules.
    const line = 'No schedules yet.'
    vi.mocked(api.crons).mockResolvedValue({ jobs: [] } as never)
    vi.mocked(api.memberGoals.get).mockResolvedValue({
      slug: 'oncall', member: 'oncall', goals: [], key_results: [], reports: [], removed_goal: null, removed_key_result: null,
      schedules: { time: '09:00', timezone: '', daily: false, weekly: false, weekday: 1, monthly: false, month_day: 1, heartbeat: false, interval: 60, ...on },
      limits: { goal_text_max_chars: 2000, key_result_text_max_chars: 200, key_result_value_max_chars: 40, key_result_reading_max_chars: 120 },
    } as never)
    onTestFinished(() => { vi.mocked(api.memberGoals.get).mockReset() })
    await openCrewmate()
    const list = await openSchedulesTab()
    await waitFor(() => expect(within(list).getByTestId('crew-schedule-empty')).toHaveTextContent(line))
    expect(list).not.toHaveTextContent(/Nothing wakes/)
    expect(list).not.toHaveTextContent('Goals tab')
    fireEvent.click(screen.getByTestId('crew-schedule-create'))
    const page = await screen.findByTestId('crew-profile-page-new-schedule')
    await waitFor(() => expect(within(page).getByTestId('member-schedules')).toHaveTextContent(line))
    expect(page).not.toHaveTextContent(/Nothing wakes/)
    expect(page).not.toHaveTextContent('Goals tab')
  })

  it('reads the list without asking which crew is the default', async () => {
    // The card lists only what is attributed to the open crewmate, so which crew is the
    // default changes nothing here. A failing read of it must cost the list nothing.
    vi.mocked(api.defaultAgent).mockRejectedValue(new Error('boom'))
    await openCrewmate()
    const list = await openSchedulesTab()
    await waitFor(() => expect(within(list).getAllByTestId('crew-schedule-row')).toHaveLength(2))
  })

  it('an unreadable cron list is not reported as "nothing wakes this mate"', async () => {
    // Absence of an answer is not an answer of none. The old chip dropped its badge on a
    // failed read for exactly this reason; the list must not state the affirmative
    // empty line on the strength of a request that failed.
    vi.mocked(api.crons).mockRejectedValue(new Error('boom'))
    await openCrewmate()
    const list = await openSchedulesTab()
    await waitFor(() => expect(vi.mocked(api.crons)).toHaveBeenCalled())
    // The failed read is handled once the list draws its error line; the empty line is withheld with it.
    await screen.findByTestId('crew-schedule-error')
    expect(within(list).queryByTestId('crew-schedule-empty')).toBeNull()
    expect(list).not.toHaveTextContent(/Nothing wakes this bot/i)
  })

  it('a row opens that job on the Schedule page; the footer opens the page itself', async () => {
    await openCrewmate()
    const list = await openSchedulesTab()
    await waitFor(() => expect(within(list).getAllByTestId('crew-schedule-row')).toHaveLength(2))
    navigateSpy.mockClear()
    fireEvent.click(within(list).getByRole('button', { name: /triage new issues/ }))
    await waitFor(() => expect(navigateSpy).toHaveBeenCalledWith('/schedule?job=j1'))
    navigateSpy.mockClear()
    fireEvent.click(screen.getByTestId('crew-schedule-open-all'))
    await waitFor(() => expect(navigateSpy).toHaveBeenCalledWith('/schedule'))
  })

  it('an error card\'s harness fix opens this bot\'s Profile tab in place; another fix leaves', async () => {
    await openCrewmate()
    navigateSpy.mockClear()
    fireEvent.click(screen.getByRole('button', { name: 'Open bot harness' }))
    const card = await screen.findByTestId('crew-profile-panel')
    expect(within(card).getByRole('tab', { name: 'Profile' })).toHaveAttribute('aria-selected', 'true')
    // The Profile tab's settings load lazily, then open the harness page; wait for
    // that page so every lazy resolution lands inside the test.
    await within(card).findByTestId('crew-profile-setting-page-acp_backend', {}, { timeout: 5000 })
    expect(navigateSpy).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Open other capabilities' }))
    await waitFor(() => expect(navigateSpy).toHaveBeenCalledWith('/capabilities?tab=crews&crew=reviewer&pane=capabilities', { state: undefined }))
    fireEvent.click(screen.getByRole('button', { name: 'Open agent harness setting' }))
    await waitFor(() => expect(navigateSpy).toHaveBeenCalledWith('/settings/agent', { state: undefined }))
  })

  it('reopens Sessions when its quiet-chat link is used again from another card tab', async () => {
    await openCrewmate()
    fireEvent.click(screen.getByRole('button', { name: 'Open quiet sessions' }))
    const firstCard = await screen.findByTestId('crew-profile-panel')
    expect(within(firstCard).getByRole('tab', { name: 'Sessions' })).toHaveAttribute('aria-selected', 'true')

    fireEvent.click(within(firstCard).getByRole('tab', { name: 'Profile' }))
    expect(within(firstCard).getByRole('tab', { name: 'Profile' })).toHaveAttribute('aria-selected', 'true')

    fireEvent.click(screen.getByRole('button', { name: 'Open quiet sessions' }))
    await waitFor(() => {
      const reopened = screen.getByTestId('crew-profile-panel')
      expect(reopened).not.toBe(firstCard)
      expect(within(reopened).getByRole('tab', { name: 'Sessions' })).toHaveAttribute('aria-selected', 'true')
    })
  })
})

describe('MembersPage Profile card — New schedule', () => {
  it('pushes the crew editor\'s own pane as a page over the card, with a back control naming the mate', async () => {
    await openCrewmate()
    await openSchedulesTab()
    fireEvent.click(screen.getByTestId('crew-schedule-create'))
    const page = await screen.findByTestId('crew-profile-page-new-schedule')
    // The SAME section the crew editor mounts, not a look-alike list — scoped to this
    // crewmate's own jobs.
    const body = within(page).getByTestId('member-schedules')
    const section = within(body).getByTestId('crew-wake-section')
    await waitFor(() => expect(within(section).getAllByTestId('wake-row')).toHaveLength(2))
    expect(section).not.toHaveTextContent('nightly backup')
    expect(screen.getByTestId('crew-profile-pushed-title')).toHaveTextContent('New schedule')
    expect(screen.getByTestId('crew-profile-back')).toHaveTextContent('oncall')

    // The pushed page is already the New schedule action, so its form opens in place.
    expect(within(section).getByTestId('crew-wake-create')).toBeInTheDocument()
    expect(await screen.findByLabelText('Name')).toBeInTheDocument()
    // The page's bar is the one title and the one exit: the section's own heading
    // and its New / Cancel toggle are withheld here (`chromeless`), so there is no
    // second "What wakes this crewmate" and no second close control under the bar.
    expect(section).toHaveAttribute('data-chromeless', 'true')
    expect(within(section).queryByTestId('crew-wake-add')).toBeNull()
    expect(within(page).queryByText('What wakes this bot')).toBeNull()
    expect(within(page).queryAllByRole('button', { name: /cancel new schedule/i })).toHaveLength(0)
    // The form's pinned-crew hint speaks this page's noun: the reader is on the
    // crewmate's Profile, not in the crew editor the editor's sentence names.
    expect(within(section).getByText("Created from this bot's profile, so the job runs as this bot.")).toBeInTheDocument()
    expect(within(section).queryByText(/this crew's editor/)).toBeNull()
    // A clean form: back pops to the list with no question asked.
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    await waitFor(() => expect(screen.queryByTestId('crew-profile-page-new-schedule')).toBeNull())
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByTestId('crew-schedule-list')).toBeInTheDocument()
  })

  it('writes the provider TEMPLATE for a mate whose identity persists, filed under its NAME', async () => {
    // `agent` and `member_id` are different fields and the form has to pass both. For a
    // crewmate with a persisted identity the server keeps `member_id`, so `wakesCrew`
    // matches on that and `agent` is free to carry the template — which is what
    // `/schedule` labels the job by. `member_id` is the roster row's NAME, never a
    // derived id: slugification is lossy and a derived id can collide.
    mockRoster([row({
      name: 'radar', slug: 'radar', slot_key: 'member-radar', kiro_agent: 'kirocrew-worker',
      memory_version: 2, memory_owner: 'radar',
    })])
    renderWithProviders(<NavigationLeaveGuardProvider><MembersPage /><LeaveProbe /></NavigationLeaveGuardProvider>)
    fireEvent.click(await screen.findByText('radar'))
    await waitFor(() => expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-radar'))
    await screen.findByTestId('member-identity-pill')
    await openSchedulesTab()
    const section = await openCreateForm()
    await typeDraft()
    fireEvent.click(within(section).getByTestId('crew-wake-create-submit'))

    await waitFor(() => expect(api.createCron).toHaveBeenCalled())
    const submitted = vi.mocked(api.createCron).mock.calls[0][0] as { agent?: string; member_id?: string }
    expect(submitted.agent).toBe('kirocrew-worker')
    expect(submitted.member_id).toBe('radar')
    // And the record the server would keep is listed back under this crewmate.
    expect(wakesCrew(
      { id: 'j-new', name: 'Check the board', member_id: 'radar', agent: 'kirocrew-worker' } as never,
      'radar', false, 'radar',
    )).toBe(true)
  })

  it('writes the DISPLAY NAME for a mate whose identity does not persist, and lists it back', async () => {
    // A legacy crewmate has no persisted identity, so the server CLEARS `member_id` as
    // the job is created and `wakesCrew` falls through to comparing `agent` against the
    // display name. Writing the provider template there matched neither field.
    mockRoster([row({
      name: 'Radar One', slug: 'radar-one', slot_key: 'member-radar-one',
      kiro_agent: 'kirocrew-worker', memory_version: 1, memory_owner: '',
    })])
    renderWithProviders(<NavigationLeaveGuardProvider><MembersPage /><LeaveProbe /></NavigationLeaveGuardProvider>)
    fireEvent.click(await screen.findByText('Radar One'))
    await waitFor(() => expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-radar-one'))
    await screen.findByTestId('member-identity-pill')
    await openSchedulesTab()
    const section = await openCreateForm()
    await typeDraft()
    fireEvent.click(within(section).getByTestId('crew-wake-create-submit'))

    await waitFor(() => expect(api.createCron).toHaveBeenCalled())
    const submitted = vi.mocked(api.createCron).mock.calls[0][0] as { agent?: string; member_id?: string }
    expect(submitted.agent).toBe('Radar One')
    expect(submitted.member_id).toBe('Radar One')
    expect(wakesCrew(
      { id: 'j-new', name: 'Check the board', member_id: '', agent: 'Radar One' } as never,
      'Radar One', false, 'radar-one',
    )).toBe(true)
  })
})

describe('MembersPage Profile card — unsaved schedule draft', () => {
  it('asks before the card\'s close control discards a draft, and keeps the draft on Cancel', async () => {
    skipCardFade()
    await openDraft()
    fireEvent.click(screen.getByTestId('crew-profile-close'))
    await answer('Cancel')
    expect(screen.getByTestId('crew-profile-panel')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
    // Confirmed: the card goes, draft and all.
    fireEvent.click(screen.getByTestId('crew-profile-close'))
    await answer('Discard')
    await waitFor(() => expect(screen.queryByTestId('crew-profile-panel')).toBeNull())
    expect(screen.queryByDisplayValue('Check the board')).toBeNull()
  })

  it('asks before the card\'s back control or Escape pops the form away', async () => {
    await openDraft()
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    await answer('Cancel')
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
    expect(screen.getByTestId('crew-profile-page-new-schedule')).toBeInTheDocument()

    fireEvent.keyDown(screen.getByTestId('crew-profile-panel'), { key: 'Escape' })
    await answer('Cancel')
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()

    // Confirmed: back to the list, form gone.
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    await answer('Discard')
    await waitFor(() => expect(screen.queryByTestId('crew-profile-page-new-schedule')).toBeNull())
    expect(screen.getByTestId('crew-schedule-list')).toBeInTheDocument()
  })

  it('the identity pill closes an open card through the same question instead of remounting it over a draft', async () => {
    skipCardFade()
    // The pill is `aria-expanded` and a press on it while the card is open is a
    // CLOSE. Re-opening set the card's tab back to Profile, and the tab is part of
    // its React key, so a card opened on another tab (the quiet-chat Sessions link)
    // was remounted by that press and the draft inside it destroyed unasked. Pointer
    // users rarely reach the pill under the floating card's scrim; keyboard users do.
    await openCrewmate()
    fireEvent.click(screen.getByRole('button', { name: 'Open quiet sessions' }))
    const card = await screen.findByTestId('crew-profile-panel')
    expect(within(screen.getByTestId('crew-profile-panel')).getByRole('tab', { name: 'Sessions' })).toHaveAttribute('aria-selected', 'true')
    fireEvent.click(within(card).getByRole('tab', { name: 'Schedules' }))
    await screen.findByTestId('crew-schedule-list')
    await openCreateForm()
    await typeDraft()
    expect(screen.getByTestId('member-identity-pill')).toHaveAttribute('aria-expanded', 'true')

    fireEvent.click(screen.getByTestId('member-identity-pill'))
    await answer('Cancel')
    // Refused: the SAME card, still on its pushed page, with what was typed.
    expect(screen.getByTestId('crew-profile-page-new-schedule')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('member-identity-pill'))
    await answer('Discard')
    await waitFor(() => expect(screen.queryByTestId('crew-profile-panel')).toBeNull())
    expect(screen.getByTestId('member-identity-pill')).toHaveAttribute('aria-expanded', 'false')
  })

  it('asks before a click beside the floating card dismisses it', async () => {
    await openDraft()
    // The card floats over the thread (the side panel is open on a wide window), and a
    // click on the surface around it closes it — the same question as the close control.
    const scrim = screen.getByTestId('crew-profile-modal')
    fireEvent.click(scrim)
    await answer('Cancel')
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
  })

  it('asks before a click beside the card or the identity pill drops typed Export lessons', async () => {
    skipCardFade()
    await openCrewmate()
    fireEvent.click(screen.getByTestId('member-identity-pill'))
    const card = await screen.findByTestId('crew-profile-panel')
    fireEvent.click(within(card).getByRole('tab', { name: 'Profile' }))
    fireEvent.click(await screen.findByTestId('crew-profile-export'))
    // The export view is a lazy import, then it waits on its preview query.
    fireEvent.click(within(await screen.findByTestId('crew-export-lessons', {}, { timeout: 5000 })).getByRole('switch'))
    fireEvent.change(await screen.findByTestId('crew-export-lessons-editor'), { target: { value: '# Lessons' } })

    fireEvent.click(screen.getByTestId('crew-profile-modal'))
    await answer('Cancel')
    expect(screen.getByDisplayValue('# Lessons')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('member-identity-pill'))
    await answer('Discard')
    await waitFor(() => expect(screen.queryByTestId('crew-profile-panel')).toBeNull())
  })

  it('will not close the card while a create is in flight — no prompt, no discard', async () => {
    // A POST already sent cannot be cancelled by unmounting, so that window refuses
    // outright; it is typed-but-unsent work that asks.
    let release: (v: unknown) => void = () => {}
    vi.mocked(api.createCron).mockReturnValue(new Promise((r) => { release = r }) as never)
    const section = await openDraft()
    fireEvent.click(within(section).getByTestId('crew-wake-create-submit'))
    await waitFor(() => expect(api.createCron).toHaveBeenCalled())
    // "Nothing opens within 120 ms" runs on a fake clock installed once the render has settled. A real sleep let
    // SidePanel (its 180 ms motion timer) and ThemeProvider update outside act() when the host was loaded.
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    fireEvent.click(screen.getByTestId('crew-profile-close'))
    await act(async () => { await vi.advanceTimersByTimeAsync(120) })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByTestId('crew-profile-panel')).toBeInTheDocument()
    // Real timers again: the waits below poll on them.
    vi.useRealTimers()
    await act(async () => { release({ ok: true, id: 'j-new' }) })
    // A saved schedule closes the form (CrewWakeSection onCreated): the completion has landed once it is gone.
    await waitFor(() => expect(screen.queryByTestId('crew-wake-create-submit')).toBeNull())
  })

  it('asks before a mate switch from the switcher discards a draft, and remounts the card once it does', async () => {
    // Two rules meet here. The card is keyed on the crewmate, so a switch REMOUNTS it and
    // the form cannot survive with its `memberId` silently rebound. And because that
    // remount destroys typed work, the switch asks first.
    await openDraft('oncall', ['scribe'])
    const pickScribe = async () => {
      fireEvent.keyDown(screen.getByTestId('crewmate-switcher'), { key: 'ArrowDown' })
      const list = await screen.findByTestId('crewmate-switcher-list')
      fireEvent.click(within(list).getByRole('option', { name: /scribe/ }))
    }
    await pickScribe()
    await answer('Cancel')
    // Refused: still on the same crewmate, with what was typed.
    expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-oncall')
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()

    await pickScribe()
    await answer('Discard')
    await waitFor(() => expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-scribe'))
    await waitFor(() => expect(screen.queryByDisplayValue('Check the board')).toBeNull())
  })

  it('asks before a team header row discards a draft', async () => {
    // Opening a team clears the open crewmate, unmounting the card with the form in it.
    ;(api.teams.list as ReturnType<typeof vi.fn>).mockResolvedValue({
      teams: [{ id: 't1', name: 'Ops', members: ['oncall'] }],
    })
    await openDraft()
    fireEvent.click(await screen.findByText('Ops'))
    await answer('Cancel')
    expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-oncall')
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
  })

  it('asks before the narrow-window Back button drops the member param over a draft', async () => {
    // Below md the header carries a Back button that clears `?member=`; clearing the
    // param unmounts the card and the draft with it, silently, on an ordinary tap.
    await openDraft()
    fireEvent.click(screen.getByTestId('member-back'))
    await answer('Cancel')
    expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-oncall')
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
  })

  it('asks before the quiet-chat Sessions link replaces a pushed schedule draft', async () => {
    await openDraft()
    fireEvent.click(screen.getByRole('button', { name: 'Open quiet sessions' }))
    await answer('Cancel')
    expect(screen.getByTestId('crew-profile-page-new-schedule')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Open quiet sessions' }))
    await answer('Discard')
    await waitFor(() => expect(screen.queryByDisplayValue('Check the board')).toBeNull())
    expect(within(screen.getByTestId('crew-profile-panel')).getByRole('tab', { name: 'Sessions' })).toHaveAttribute('aria-selected', 'true')
  })

  it('asks before a driving-session row leaves for the chat page over a draft', async () => {
    // A row opens the session on `/chat` — leaving `/members` by a raw `navigate`, which
    // the leave channel never sees.
    await openDraft()
    navigateSpy.mockClear()
    fireEvent.click(screen.getByRole('button', { name: 'Open driving session' }))
    await answer('Cancel')
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
    expect(navigateSpy).not.toHaveBeenCalledWith(expect.stringContaining('/chat'))
  })

  it('a closed-session link is looked up, and asks before it resumes the session on the chat page over a draft (#55751)', async () => {
    // A bare `/chat?sid=` names no open session there, so the link resumes the
    // session first: a kept draft must resume nothing.
    await openDraft()
    navigateSpy.mockClear()
    fireEvent.click(screen.getByRole('button', { name: 'Look up closed session' }))
    await waitFor(() => expect(screen.getByTestId('closed-session-answer')).toHaveTextContent(CLOSED.title))
    expect(api.sessionMeta).toHaveBeenCalledWith(CLOSED.key)

    fireEvent.click(screen.getByRole('button', { name: 'Open closed session' }))
    await answer('Cancel')
    await waitFor(() => expect(screen.getByTestId('closed-session-answer')).toHaveTextContent('superseded'))
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
    expect(api.resumeChatSlot).not.toHaveBeenCalled()
    expect(navigateSpy).not.toHaveBeenCalledWith('/chat')

    fireEvent.click(screen.getByRole('button', { name: 'Open closed session' }))
    await answer('Discard')
    await waitFor(() => expect(screen.getByTestId('closed-session-answer')).toHaveTextContent('opened'))
    expect(api.resumeChatSlot).toHaveBeenCalledWith(CLOSED.stem, CLOSED.title)
    expect(navigateSpy).toHaveBeenCalledWith('/chat')
  })

  it('a closed-session link asks about a draft typed while its check runs, and a kept draft resumes nothing (#55751)', async () => {
    await openCrewmate()
    navigateSpy.mockClear()
    let finishCheck!: () => void
    vi.mocked(api.sessionMeta).mockImplementationOnce(() => new Promise((resolve) => {
      finishCheck = () => resolve({ key: CLOSED.stem, title: CLOSED.title })
    }))
    fireEvent.click(screen.getByRole('button', { name: 'Open closed session' }))
    await waitFor(() => expect(api.sessionMeta).toHaveBeenCalledWith(CLOSED.stem))
    await openSchedulesTab()
    await openCreateForm()
    await typeDraft()

    await act(async () => { finishCheck() })
    await answer('Cancel')
    await waitFor(() => expect(screen.getByTestId('closed-session-answer')).toHaveTextContent('superseded'))
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
    expect(api.resumeChatSlot).not.toHaveBeenCalled()
    expect(navigateSpy).not.toHaveBeenCalledWith('/chat')
  })

  it('a closed-session link whose check is still running opens nothing once another Bot is picked (#55751)', async () => {
    await openCrewmate('oncall', ['scribe'])
    navigateSpy.mockClear()
    let finishCheck!: () => void
    vi.mocked(api.sessionMeta).mockImplementationOnce(() => new Promise((resolve) => {
      finishCheck = () => resolve({ key: CLOSED.stem, title: CLOSED.title })
    }))
    fireEvent.click(screen.getByRole('button', { name: 'Open closed session' }))
    await waitFor(() => expect(api.sessionMeta).toHaveBeenCalledWith(CLOSED.stem))
    fireEvent.keyDown(screen.getByTestId('crewmate-switcher'), { key: 'ArrowDown' })
    fireEvent.click(within(await screen.findByTestId('crewmate-switcher-list')).getByRole('option', { name: /scribe/ }))
    await waitFor(() => expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-scribe'))

    await act(async () => { finishCheck() })
    await waitFor(() => expect(closedOutcome).toHaveBeenCalledWith('superseded'))
    expect(api.resumeChatSlot).not.toHaveBeenCalled()
    expect(navigateSpy).not.toHaveBeenCalledWith('/chat')
    expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-scribe')
  })

  it("a closed-session link whose check is still running leaves another exit's draft question alone (#55751)", async () => {
    // One confirm dialog serves the page, and a second question answers the first
    // "no": the check returning must not take over the Bot switch's question.
    await openDraft('oncall', ['scribe'])
    navigateSpy.mockClear()
    let finishCheck!: () => void
    vi.mocked(api.sessionMeta).mockImplementationOnce(() => new Promise((resolve) => {
      finishCheck = () => resolve({ key: CLOSED.stem, title: CLOSED.title })
    }))
    fireEvent.click(screen.getByRole('button', { name: 'Open closed session' }))
    await waitFor(() => expect(api.sessionMeta).toHaveBeenCalledWith(CLOSED.stem))
    fireEvent.keyDown(screen.getByTestId('crewmate-switcher'), { key: 'ArrowDown' })
    fireEvent.click(within(await screen.findByTestId('crewmate-switcher-list')).getByRole('option', { name: /scribe/ }))
    await screen.findByRole('dialog')

    await act(async () => { finishCheck() })
    await waitFor(() => expect(closedOutcome).toHaveBeenCalledWith('superseded'))
    await answer('Discard')
    await waitFor(() => expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-scribe'))
    expect(api.resumeChatSlot).not.toHaveBeenCalled()
    expect(navigateSpy).not.toHaveBeenCalledWith('/chat')
  })

  it('a closed-session link whose check is still running opens nothing once a session is picked elsewhere (#55751)', async () => {
    const store = await openCrewmate()
    navigateSpy.mockClear()
    let finishCheck!: () => void
    vi.mocked(api.sessionMeta).mockImplementationOnce(() => new Promise((resolve) => {
      finishCheck = () => resolve({ key: CLOSED.stem, title: CLOSED.title })
    }))
    fireEvent.click(screen.getByRole('button', { name: 'Open closed session' }))
    await waitFor(() => expect(api.sessionMeta).toHaveBeenCalledWith(CLOSED.stem))
    // The person's own switch from outside the page (the command palette, say).
    act(() => { store.dispatch(setActiveSlot('chat-picked')) })

    await act(async () => { finishCheck() })
    await waitFor(() => expect(closedOutcome).toHaveBeenCalledWith('superseded'))
    expect(api.resumeChatSlot).not.toHaveBeenCalled()
    expect(navigateSpy).not.toHaveBeenCalledWith('/chat')
  })

  it('holds a reload while a draft is open, and lets go once it is discarded', async () => {
    // A reload never reaches a leave guard; the browser's own prompt is the only thing
    // that can, and it is armed off the same flag as the published navigation stake.
    await openCrewmate()
    await openSchedulesTab()
    const section = await openCreateForm()
    expect(holdsDocument()).toBe(false)
    await typeDraft()
    await waitFor(() => expect(holdsDocument()).toBe(true))

    // The pushed page's Back is the one cancel (the section's own toggle is withheld
    // there), and it routes through the host's confirm.
    expect(within(section).queryByTestId('crew-wake-add')).toBeNull()
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    await answer('Discard')
    await waitFor(() => expect(holdsDocument()).toBe(false))
  })

  it('vetoes leaving the route while a draft is open, and lets a clean card through', async () => {
    // The navigation-leave registry is synchronous, so this exit uses `window.confirm`.
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    try {
      await openCrewmate()
      await openSchedulesTab()
      await openCreateForm()
      // Clean: the shell is allowed to leave without a prompt at all.
      expect(askToLeave()).toBe('true')
      expect(confirmSpy).not.toHaveBeenCalled()

      await typeDraft()
      expect(askToLeave()).toBe('false')
      expect(confirmSpy).toHaveBeenCalledWith(expect.stringMatching(/lose the schedule/i))
    } finally {
      confirmSpy.mockRestore()
    }
  })

  it('opens Profile from the sidebar bot row menu with one question, not two, when the menu asked', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true)
    try {
      await openDraft()
      fireEvent.click(screen.getByTestId('menu-profile-probe'))
      expect(confirmSpy).toHaveBeenCalledTimes(1)
      await waitFor(() => expect(screen.getByTestId('crew-profile-panel')).toHaveAttribute('data-tab', 'profile'))
      expect(screen.queryByRole('dialog')).toBeNull()
    } finally {
      confirmSpy.mockRestore()
    }
  })

  it('panel-only actions keep a dirty Profile draft mounted without asking to discard it', async () => {
    await openDraft()
    // Waits across LazySidePanel's lazyRetry import of SidePanel.
    expect(await screen.findByTestId('side-panel-root', {}, { timeout: 5000 })).toBeInTheDocument()

    // The desktop panel chord hides only the side panel.
    act(() => { window.dispatchEvent(new Event('toggle-activity-panel')) })
    await waitFor(() => expect(screen.queryByTestId('side-panel-root')).toBeNull())
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()

    // A transcript file link likewise stays inside this page. The optional IDE
    // bridge makes the callback observable without performing a file read.
    const opened = vi.fn()
    window.addEventListener('kirocrew-file-open', opened)
    ;(window as unknown as { __kirocrewPluginHandlesFiles?: boolean }).__kirocrewPluginHandlesFiles = true
    try {
      fireEvent.click(screen.getByRole('button', { name: 'Open file' }))
      expect(opened).toHaveBeenCalledTimes(1)
      expect(screen.queryByRole('dialog')).toBeNull()
      expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
    } finally {
      window.removeEventListener('kirocrew-file-open', opened)
      delete (window as unknown as { __kirocrewPluginHandlesFiles?: boolean }).__kirocrewPluginHandlesFiles
    }
  })

  it('a trackpad swipe that would reveal the panel over a draft asks first; Cancel leaves it hidden and the next swipe asks again', async () => {
    await openDraft()
    // Side Chat is the tab on show (this strip is otherwise Dashboard alone), so a
    // reveal that lands on Dashboard is the swipe's doing.
    fireEvent.click(screen.getByRole('button', { name: 'Open side chat' }))
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Side Chat' })).toHaveAttribute('aria-selected', 'true'))
    act(() => { window.dispatchEvent(new Event('toggle-activity-panel')) })
    await waitFor(() => expect(screen.queryByTestId('side-panel-root')).toBeNull())
    const page = screen.getByTestId('members-page')
    /** A leftward two-finger run at explicit event times, `t0` onwards. */
    const swipeLeft = (t0: number) => act(() => {
      for (let i = 0; i < 12; i++) {
        const ev = new WheelEvent('wheel', { deltaX: 15, deltaY: 0, bubbles: true, cancelable: true })
        Object.defineProperty(ev, 'timeStamp', { value: t0 + i * 16 })
        page.dispatchEvent(ev)
      }
    })
    const t0 = performance.now()
    swipeLeft(t0)
    // The guard is asked BEFORE anything moves: no sheet was mounted to drag.
    expect(screen.queryByTestId('member-side-panel')).toBeNull()
    await answer('Cancel')
    // Refused: nothing slid, nothing is left half-open, the draft is untouched.
    expect(screen.queryByTestId('member-side-panel')).toBeNull()
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
    // The next swipe is not eaten: it reaches the guard again, and Discard opens.
    swipeLeft(t0 + 5000)
    await answer('Discard')
    await screen.findByTestId('side-panel-root')
    // Accepted: it opens on Dashboard, as a drag would.
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Dashboard' })).toHaveAttribute('aria-selected', 'true'))
  })

  it('under reduced motion, keeping the draft when a swipe asks leaves the saved tab alone', async () => {
    const real = window.matchMedia
    window.matchMedia = ((q: string) => ({
      matches: q.includes('prefers-reduced-motion'), media: q, onchange: null,
      addListener: () => {}, removeListener: () => {}, addEventListener: () => {}, removeEventListener: () => {},
      dispatchEvent: () => false,
    })) as typeof window.matchMedia
    onTestFinished(() => { window.matchMedia = real })
    await openDraft()
    // The Files tab appears once the slot's environment read answers: wait for it.
    fireEvent.click(screen.getByRole('button', { name: 'Open side chat' }))
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Side Chat' })).toHaveAttribute('aria-selected', 'true'))
    act(() => { window.dispatchEvent(new Event('toggle-activity-panel')) })
    await waitFor(() => expect(screen.queryByTestId('side-panel-root')).toBeNull())
    const page = screen.getByTestId('members-page')
    const t0 = performance.now()
    // A clear leftward swipe: under reduced motion it switches once, at its end.
    act(() => {
      for (let i = 0; i < 12; i++) {
        const ev = new WheelEvent('wheel', { deltaX: 15, deltaY: 0, bubbles: true, cancelable: true })
        Object.defineProperty(ev, 'timeStamp', { value: t0 + i * 16 })
        page.dispatchEvent(ev)
      }
    })
    await answer('Cancel')
    expect(screen.queryByTestId('side-panel-root')).toBeNull()
    // Reveal by the header chord, Discard: the panel shows the tab it had.
    act(() => { window.dispatchEvent(new Event('toggle-activity-panel')) })
    await answer('Discard')
    await screen.findByTestId('side-panel-root')
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Side Chat' })).toHaveAttribute('aria-selected', 'true'))
    expect(screen.getByRole('tab', { name: 'Dashboard' })).toHaveAttribute('aria-selected', 'false')
  })

  it('Side Chat switches the side panel without asking or unmounting a dirty Profile draft', async () => {
    await openDraft()
    fireEvent.click(screen.getByRole('button', { name: 'Open side chat' }))

    await waitFor(() => expect(screen.getByRole('tab', { name: 'Side Chat' })).toHaveAttribute('aria-selected', 'true'))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
  })

  it('the overlay scrim hides only the panel and keeps a dirty Profile draft', async () => {
    setWindowWidth(NARROW_WINDOW)
    await openCrewmate()
    fireEvent.click(screen.getByTestId('member-panel-toggle'))
    const overlay = await screen.findByTestId('member-side-panel')
    expect(overlay).toHaveAttribute('data-placement', 'overlay')
    await openSchedulesTab()
    await openCreateForm()
    await typeDraft()

    fireEvent.click(overlay)
    await waitFor(() => expect(screen.queryByTestId('member-side-panel')).toBeNull())
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
  })

  it('accepted Workspace navigation closes a docked Profile before revealing Files', async () => {
    localStorage.setItem('mc-members-panel-open', '0')
    await openDraft()
    expect(screen.getByTestId('crew-profile-docked')).toBeInTheDocument()
    // Keep the pushed schedule page (and its draft) mounted while selecting the
    // covered Profile tab, which puts the Workspace tile behind that page. The
    // covered subtree is inert to users; firing it directly establishes the
    // stale state this regression is about without weakening that a11y contract.
    fireEvent.click(screen.getByRole('tab', { name: 'Profile', hidden: true }))
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('crew-profile-workspace'))
    await answer('Discard')

    await waitFor(() => expect(screen.queryByTestId('crew-profile-panel')).toBeNull())
    expect(screen.queryByDisplayValue('Check the board')).toBeNull()
    expect(await screen.findByTestId('side-panel-root')).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Workspace' })).toHaveAttribute('aria-selected', 'true')
  })

  it("the Bot's own browser card opens its full-screen sheet without asking about a docked Profile's draft", async () => {
    // Unmount first: a reset's notify() would re-render the mounted page outside act().
    onTestFinished(() => { cleanup(); browserStageStore.__resetForTests() })
    localStorage.setItem('mc-members-panel-open', '0')
    await openDraft()
    expect(screen.getByTestId('crew-profile-docked')).toBeInTheDocument()
    // The page hosts the big view, yet Expand on the Bot's own card keeps the sheet it hosts.
    expect(browserStageStore.hasHost()).toBe(true)
    act(() => { browserStageStore.open('member-oncall', { turnId: null, mode: 'live' }) })
    expect(browserStageStore.get('member-oncall')?.surface).toBe('sheet')
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
  })

  it("a worker's Live asks before a docked Profile's draft goes: kept, its stage is dropped and an open reply thread stays", async () => {
    onTestFinished(() => { cleanup(); browserStageStore.__resetForTests() })
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agents: {}, dashboard: { crewmate_threads: true } } as never)
    localStorage.setItem('mc-members-panel-open', '0')
    await openDraft()
    expect(screen.getByTestId('crew-profile-docked')).toBeInTheDocument()
    fireEvent.click(await screen.findByRole('button', { name: 'Open reply thread' }))
    await screen.findByTestId('thread-panel')
    // A Sessions row's Live asks the page to show that worker's browser big.
    act(() => { browserStageStore.open('chat-w1', { turnId: null, mode: 'live' }) })
    await answer('Cancel')
    // Kept: the draft and the reply thread stay, and no stage points at the panel.
    expect(browserStageStore.get('chat-w1')).toBeNull()
    expect(screen.getByTestId('thread-panel')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
    act(() => { browserStageStore.open('chat-w1', { turnId: null, mode: 'live' }) })
    await answer('Discard')
    // Discarded: the Preview tab opens on it, and the reply thread steps aside.
    expect(await screen.findByRole('tab', { name: 'Preview' })).toHaveAttribute('aria-selected', 'true')
    expect(browserStageStore.get('chat-w1')?.surface).toBe('panel')
    await waitFor(() => expect(screen.queryByTestId('thread-panel')).toBeNull())
  })

  it('Workspace from a FLOATING Profile opens Files without asking — the card and its draft stay mounted', async () => {
    // With the panel already open the card floats, and Files opens beside it:
    // nothing unmounts, so there is no draft to ask about. The old code asked
    // anyway, and "keep my draft" then blocked Files for a draft never at risk.
    await openDraft()
    // Waits across LazySidePanel's lazyRetry import of SidePanel.
    expect(await screen.findByTestId('side-panel-root', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.getByTestId('crew-profile-modal')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-profile-docked')).toBeNull()
    fireEvent.click(screen.getByRole('tab', { name: 'Profile', hidden: true }))
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('crew-profile-workspace'))

    await waitFor(() => expect(screen.getByRole('tab', { name: 'Workspace' })).toHaveAttribute('aria-selected', 'true'))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByTestId('crew-profile-modal')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
  })

  it('keeps a dirty Profile mounted when another tab reveals the side panel', async () => {
    localStorage.setItem('mc-members-panel-open', '0')
    await openDraft()
    expect(screen.getByTestId('crew-profile-docked')).toBeInTheDocument()

    act(() => {
      window.dispatchEvent(new StorageEvent('storage', {
        key: 'mc-members-panel-open',
        newValue: '1',
      }))
    })
    expect(await screen.findByTestId('side-panel-root')).toBeInTheDocument()
    expect(screen.getByTestId('crew-profile-docked')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('keeps the draft through a resize across the docking boundary, which no guard can decline', async () => {
    // `beside` is recomputed from the live window width. Dragging the window narrow and
    // back cannot be asked about (declining cannot un-resize a window), so the card must
    // stay mounted with its form rather than fold away and take the draft with it.
    await openDraft()
    setWindowWidth(NARROW_WINDOW)
    fireEvent(window, new Event('resize'))
    await waitFor(() => expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument())
    expect(screen.queryByRole('dialog')).toBeNull()

    setWindowWidth(WIDE_WINDOW)
    fireEvent(window, new Event('resize'))
    await waitFor(() => expect(screen.getByTestId('crew-profile-panel')).toBeInTheDocument())
    expect(screen.getByDisplayValue('Check the board')).toBeInTheDocument()
  })
})

describe('MembersPage Profile card — Memory tile', () => {
  async function openProfile(member: Record<string, unknown>) {
    mockRoster([row(member)])
    renderWithProviders(<NavigationLeaveGuardProvider><MembersPage /><LeaveProbe /></NavigationLeaveGuardProvider>)
    fireEvent.click(await screen.findByText(member.name as string))
    await waitFor(() => expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent(`member-${member.slug}`))
    fireEvent.click(await screen.findByTestId('member-identity-pill'))
    const card = await screen.findByTestId('crew-profile-panel')
    fireEvent.click(within(card).getByRole('tab', { name: 'Profile' }))
    return await screen.findByTestId('crew-profile-memory')
  }

  it("opens THAT mate's private memory page, the store preselected", async () => {
    const tile = await openProfile({
      name: 'radar', slug: 'radar', slot_key: 'member-radar',
      memory_store: 'member-radar', memory_version: 2, memory_owner: 'radar',
    })
    navigateSpy.mockClear()
    fireEvent.click(tile)
    await waitFor(() => expect(navigateSpy).toHaveBeenCalledWith('/settings/memory?store=member-radar'))
  })

  it('stays a readout for a mate on the shared store', async () => {
    const tile = await openProfile({
      name: 'scout', slug: 'scout', slot_key: 'member-scout',
      memory_store: 'default', memory_version: 1, memory_owner: '',
    })
    expect(tile.tagName).toBe('DIV')
  })
})

// Goals shares the real Profile guard and placement hosts with Schedules.
describe('MembersPage Profile card — Goals retention and delivery', () => {
  const goals = {
    slug: 'oncall', member: 'oncall',
    goals: [{ id: 'g00000001', number: 1, text: 'Keep releases current', created_at: 0, updated_at: 0, updated_by: 'user' }],
    key_results: [{ id: 'k00000001', text: 'Release notes', target: '10', current: '', updated_at: 0, readings: [], goal_ids: ['g00000001'] }],
    schedules: { daily: false, weekly: false, monthly: false, weekday: 1, month_day: 1, time: '09:00', timezone: '', heartbeat: false, interval: 60 },
    reports: [], removed_goal: null, removed_key_result: null,
    limits: { goal_text_max_chars: 2000, key_result_text_max_chars: 200, key_result_value_max_chars: 40, key_result_reading_max_chars: 120 },
  }
  type Draft = 'goal' | 'milestone'
  const draftText = 'Keep this draft'

  beforeEach(() => {
    for (const fn of Object.values(api.memberGoals)) vi.mocked(fn).mockReset()
    vi.mocked(api.memberGoals.get).mockResolvedValue(goals as never)
    vi.mocked(api.sendChat).mockReset()
    vi.mocked(api.sendChat).mockResolvedValue({ ok: true, json: async () => ({ ok: true }) } as Response)
  })

  /** Open the Goals tab on the card. */
  async function openGoalsTab(docked = false) {
    if (docked) localStorage.setItem('mc-members-panel-open', '0')
    await openCrewmate('oncall', ['scout'])
    fireEvent.click(screen.getByTestId('member-identity-pill'))
    fireEvent.click(await screen.findByRole('tab', { name: 'Goals' }))
  }

  async function openGoalsDraft(kind: Draft, docked = false) {
    await openGoalsTab(docked)
    if (kind === 'goal') {
      fireEvent.click(await screen.findByTestId('crew-goals-goal'))
    } else {
      fireEvent.click(await screen.findByTestId('goal-key-result-open'))
      fireEvent.click(await screen.findByRole('button', { name: 'Edit milestone' }))
    }
    const input = kind === 'milestone'
      ? await screen.findByLabelText('Milestone')
      : await screen.findByTestId('crew-goals-long-term-input')
    fireEvent.change(input, { target: { value: draftText } })
    await waitFor(() => expect(holdsDocument()).toBe(true))
    return input
  }

  /** Open the New goal modal from the Goals card and press its one button. */
  async function sendNewGoal() {
    fireEvent.click(await screen.findByTestId('crew-goals-add'))
    const dialog = await screen.findByRole('dialog', { name: 'New goal' })
    fireEvent.click(within(dialog).getByTestId('crew-goals-new-goal-send'))
    return dialog
  }

  it.each(['goal', 'milestone'] as const)('guards every local exit and the route for a %s draft', async kind => {
    const input = await openGoalsDraft(kind)
    const exits = [
      () => fireEvent.click(screen.getByTestId('crew-profile-close')),
      () => fireEvent.click(screen.getByTestId('crew-profile-back')),
      () => fireEvent.keyDown(screen.getByTestId('crew-profile-panel'), { key: 'Escape' }),
      () => fireEvent.click(screen.getByRole('button', { name: 'Cancel' })),
      // The pushed page covers the rail, but the tab exit must also guard a
      // programmatic selection rather than unmounting the Goals body.
      () => fireEvent.click(within(screen.getByTestId('crew-profile-panel')).getByRole('tab', { name: 'Sessions', hidden: true })),
      () => fireEvent.click(screen.getByTestId('member-back')),
      () => fireEvent.click(screen.getByRole('button', { name: 'Open quiet sessions' })),
    ]
    for (const exit of exits) {
      exit()
      await answer('Cancel')
      expect(input).toBeInTheDocument()
      expect(input).toHaveValue(draftText)
      expect(screen.getByTestId('crew-profile-panel')).toHaveAttribute('data-tab', 'goals')
    }
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    try {
      expect(askToLeave()).toBe('false')
      expect(confirm).toHaveBeenCalledWith('Discard unsaved changes?')
      expect(input).toHaveValue(draftText)
    } finally { confirm.mockRestore() }
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    await answer('Discard')
    await waitFor(() => expect(holdsDocument()).toBe(false))
    await waitFor(() => expect(screen.queryByDisplayValue(draftText)).toBeNull())
  })

  it.each(['goal', 'milestone'] as const)('keeps the %s draft on a declined member switch', async kind => {
    const input = await openGoalsDraft(kind)
    fireEvent.keyDown(screen.getByTestId('crewmate-switcher'), { key: 'ArrowDown' })
    fireEvent.click(await screen.findByRole('option', { name: /scout/i }))
    await answer('Cancel')
    expect(input).toHaveValue(draftText)
    expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-oncall')
  })

  it.each(['goal', 'milestone'] as const)('retains the same %s input below md and on a remote panel reveal', async kind => {
    const original = window.matchMedia
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      media: query, get matches() { return query.includes('max-width: 767px') && window.innerWidth < 768 },
      addEventListener: vi.fn(), removeEventListener: vi.fn(), addListener: vi.fn(), removeListener: vi.fn(), dispatchEvent: vi.fn(), onchange: null,
    }))
    try {
      const input = await openGoalsDraft(kind, true)
      expect(screen.getByTestId('crew-profile-docked')).toBeInTheDocument()
      setWindowWidth(390)
      fireEvent(window, new Event('resize'))
      await waitFor(() => expect(screen.getByTestId('member-back')).toBeInTheDocument())
      expect(screen.getByDisplayValue(draftText)).toBe(input)
      expect(screen.getByTestId('crew-profile-docked')).toBeInTheDocument()
      setWindowWidth(WIDE_WINDOW)
      fireEvent(window, new Event('resize'))
      act(() => { window.dispatchEvent(new StorageEvent('storage', { key: 'mc-members-panel-open', newValue: '1' })) })
      await screen.findByTestId('side-panel-root')
      expect(screen.getByDisplayValue(draftText)).toBe(input)
      expect(screen.getByTestId('crew-profile-docked')).toBeInTheDocument()
      expect(screen.queryByRole('dialog')).toBeNull()
    } finally { window.matchMedia = original }
  })

  it.each(['goal', 'milestone'] as const)('refuses all exits while a %s request is pending', async kind => {
    let finish: (value: never) => void = () => {}
    const pending = new Promise<never>(resolve => { finish = resolve })
    const mutation = kind === 'goal' ? api.memberGoals.setGoal : api.memberGoals.setKeyResults
    vi.mocked(mutation).mockReturnValue(pending)
    await openGoalsDraft(kind)
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(mutation).toHaveBeenCalledTimes(1))
    expect(holdsDocument()).toBe(true)
    fireEvent.click(screen.getByTestId('crew-profile-close'))
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    fireEvent.click(within(screen.getByTestId('crew-profile-panel')).getByRole('tab', { name: 'Sessions', hidden: true }))
    expect(askToLeave()).toBe('false')
    expect(screen.getByTestId('crew-profile-panel')).toHaveAttribute('data-tab', 'goals')
    expect(screen.queryByRole('dialog')).toBeNull()
    await act(async () => { finish(goals as never) })
    await waitFor(() => expect(holdsDocument()).toBe(false))
  })

  it('refuses all exits while a check-in switch on the Schedules tab is saving', async () => {
    let finish: (value: never) => void = () => {}
    const pending = new Promise<never>(resolve => { finish = resolve })
    vi.mocked(api.memberGoals.setSchedules).mockReturnValue(pending)
    await openCrewmate('oncall', ['scout'])
    fireEvent.click(screen.getByTestId('member-identity-pill'))
    fireEvent.click(await screen.findByRole('tab', { name: 'Schedules' }))
    // The Check-ins card sits in the Proactive section, under the Heartbeat;
    // its tiles push the Check-ins page, where the switches are.
    fireEvent.click(await screen.findByTestId('crew-checkin-daily'))
    const page = await screen.findByTestId('crew-checkins-page')
    fireEvent.click(within(page).getByRole('switch', { name: 'Weekly report' }))
    await waitFor(() => expect(api.memberGoals.setSchedules).toHaveBeenCalledWith('oncall', 'oncall', { weekly: true }))
    await waitFor(() => expect(holdsDocument()).toBe(true))
    fireEvent.click(screen.getByTestId('crew-profile-close'))
    fireEvent.click(within(screen.getByTestId('crew-profile-panel')).getByRole('tab', { name: 'Sessions', hidden: true }))
    expect(screen.getByTestId('crew-profile-panel')).toHaveAttribute('data-tab', 'schedule')
    await act(async () => { finish(goals as never) })
    await waitFor(() => expect(holdsDocument()).toBe(false))
  })

  it('refuses all exits while the New goal message is in flight, with no discard question', async () => {
    let finish: (value: never) => void = () => {}
    const pending = new Promise<never>(resolve => { finish = resolve })
    vi.mocked(api.sendChat).mockReturnValue(pending)
    await openGoalsTab()
    const dialog = await sendNewGoal()
    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    expect(holdsDocument()).toBe(true)
    fireEvent.click(screen.getByTestId('crew-profile-close'))
    fireEvent.click(within(screen.getByTestId('crew-profile-panel')).getByRole('tab', { name: 'Sessions', hidden: true }))
    expect(askToLeave()).toBe('false')
    expect(screen.getByTestId('crew-profile-panel')).toHaveAttribute('data-tab', 'goals')
    // The one dialog on screen is the modal itself; no discard question is asked.
    expect(screen.getAllByRole('dialog')).toEqual([dialog])
    await act(async () => { finish({ ok: true, json: async () => ({ ok: true }) } as never) })
    await waitFor(() => expect(holdsDocument()).toBe(false))
  })

  it.each(['dispatched', 'queued', 'refused', 'unknown', 'response-late', 'transport-error'] as const)('handles a %s receipt without silently losing or resending the request', async status => {
    skipCardFade()
    if (status === 'transport-error' || status === 'response-late') {
      vi.mocked(api.sendChat).mockRejectedValue(status === 'response-late' ? new DOMException('deadline', 'AbortError') : new TypeError('connection lost'))
    } else {
      vi.mocked(api.sendChat).mockResolvedValue({
        ok: status !== 'refused',
        json: async () => { if (status === 'unknown') throw new SyntaxError('unreadable'); return status === 'queued' ? { ok: true, queued: true } : { ok: status === 'dispatched' } },
      } as Response)
    }
    await openGoalsTab()
    await sendNewGoal()
    if (status === 'dispatched' || status === 'queued') {
      // Delivered: the modal closes and, floating over the thread, so does the card.
      await waitFor(() => expect(screen.queryByTestId('crew-profile-panel')).toBeNull())
      expect(screen.queryByRole('dialog', { name: 'New goal' })).toBeNull()
      expect(holdsDocument()).toBe(false)
    } else {
      const notice = await screen.findByTestId(status === 'refused' ? 'crew-goals-new-goal-error' : 'crew-goals-new-goal-unconfirmed')
      if (status !== 'refused') expect(notice).toHaveTextContent('open the chat and check the conversation before sending it again')
      // The modal stays open over the card: a refusal for another try, an
      // unconfirmed delivery with Open chat in place of Send.
      expect(screen.getByRole('dialog', { name: 'New goal' })).toContainElement(notice)
      expect(screen.getByTestId('crew-profile-modal')).toBeInTheDocument()
      expect(screen.getByTestId(status === 'refused' ? 'crew-goals-new-goal-send' : 'crew-goals-new-goal-open-chat')).toBeEnabled()
      if (status !== 'refused') {
        // Open chat sends nothing and, floating over the thread, closes the card.
        fireEvent.click(screen.getByTestId('crew-goals-new-goal-open-chat'))
        await waitFor(() => expect(screen.queryByTestId('crew-profile-panel')).toBeNull())
      }
    }
    expect(api.sendChat).toHaveBeenCalledTimes(1)
    const [message, slot] = vi.mocked(api.sendChat).mock.calls[0]
    expect(message).toBe('I want to set a goal for you. Ask me what matters, then write it down for me to approve.')
    expect(slot).toBe('member-oncall')
  })
})

describe('MembersPage Profile card — Settings page starters draft', () => {
  /** The Profile tab's Settings door pushes the page; the box is on it. */
  async function openStartersBox() {
    await openCrewmate()
    fireEvent.click(screen.getByTestId('member-identity-pill'))
    const card = await screen.findByTestId('crew-profile-panel')
    fireEvent.click(within(card).getByRole('tab', { name: 'Profile' }))
    // The settings body is a lazy import.
    fireEvent.click(await screen.findByTestId('crew-profile-settings-row', {}, { timeout: 5000 }))
    return await screen.findByTestId('crew-profile-starters-input')
  }

  it('Back with an unsaved starters draft asks first, and keeps the draft on Cancel', async () => {
    const box = await openStartersBox()
    fireEvent.change(box, { target: { value: 'Plan my week' } })
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    await answer('Cancel')
    expect(screen.getByTestId('crew-profile-starters-input')).toHaveValue('Plan my week')
    expect(screen.getByTestId('crew-profile-back')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    await answer('Discard')
    // The pushed page's Back control is what says the page is open: the page itself
    // outlives the pop for its exit slide.
    await waitFor(() => expect(screen.queryByTestId('crew-profile-back')).toBeNull())
  })

  it('Back while the starters save is in flight waits: no question, the page stays', async () => {
    vi.mocked(api.updateKirocrewAgent).mockReturnValue(new Promise(() => {}) as never)
    const box = await openStartersBox()
    fireEvent.change(box, { target: { value: 'Plan my week' } })
    fireEvent.click(screen.getByTestId('crew-profile-starters-save'))
    await waitFor(() => expect(api.updateKirocrewAgent).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    // The refusal is a promise answer, so give the guard a turn before looking.
    await act(async () => { await Promise.resolve() })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByTestId('crew-profile-back')).toBeInTheDocument()
  })

  it('Back with nothing unsaved leaves the page at once, as it does on main', async () => {
    await openStartersBox()
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    await waitFor(() => expect(screen.queryByTestId('crew-profile-back')).toBeNull())
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('a starters draft also holds the document and vetoes leaving the route', async () => {
    const box = await openStartersBox()
    expect(holdsDocument()).toBe(false)
    fireEvent.change(box, { target: { value: 'Plan my week' } })
    expect(holdsDocument()).toBe(true)
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    onTestFinished(() => { confirm.mockRestore() })
    expect(askToLeave()).toBe('false')
    expect(confirm).toHaveBeenCalledTimes(1)
  })
})

/**
 * A Retry drawn BESIDE its notice on the bot pages hides with that notice while
 * the gateway is unreachable (#34355, PR #48925).
 *
 * While the offline band is on the page, every ErrorNotice draws nothing: the
 * band speaks for the outage. A Retry the page draws next to its notice, outside
 * it, used to stay on screen alone. Each row below renders the real component in
 * the error state that shows one such notice and its Retry, checks both are up
 * while online, then turns the gateway off and checks both are gone.
 *
 * Only a failure a gateway call produced hides. Each such row's read rejects the
 * way api/client.ts rejects: journaled as `api`, its report pinned. A dashboard
 * the gateway DID answer (a page that does not parse, no page, a page that never
 * said it was ready) is not a gateway failure: its notice and Retry stay.
 *
 * One file holds three components, so it carries the Members page's api mock
 * and module stubs (MembersPage.test.tsx) word for word, plus the reads the
 * dashboard frame and the thread panel make. The dashboard frame is the real
 * one only in its own rows; the page rows keep the page suite's stub of it.
 */
import { useState } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderWithProviders } from './helpers'
import { ApiError } from '../api/apiError'
import type { DashboardManifest } from '../api/client'
import { memberProjectionStore } from '../state/memberProjectionStore'
import { __resetPaneDraftsForTests } from '../utils/chatPaneDrafts'
import { _resetViewedThreadForTests } from '../lib/viewedThread'
import {
  __resetErrorJournalForTests,
  __resetGatewayConnectedForTests,
  __resetNavSeamForTests,
  attachReport,
  recordError,
  registerOfflineBand,
  setGatewayConnected,
} from '../utils/errorReport'

/** Which frame the dashboard module draws: the page cases keep the stub. */
const dash = vi.hoisted(() => ({ real: false }))
/** The sandbox document state, as CrewDynamicDashboard.retryFocus.test.tsx drives it. */
const sandbox = vi.hoisted(() => ({ failed: false }))

/* ── api client mock ─────────────────────────────────────────────────────
 * The page reads exactly two endpoints; mocking them keeps every case
 * network-free. MemberRosterRow is a type-only import so the mock does not
 * need to provide it. */
vi.mock('../api/client', () => ({
  api: {
    members: vi.fn(),
    // The bot's dynamic dashboard read (CrewDynamicDashboard), for the dashboard rows.
    memberDashboard: vi.fn(),
    memberDashboardRefetch: vi.fn(),
    sessionDashboard: vi.fn(),
    // The owner check behind Import from file (`useViewerIsNotOwner`): the owner.
    viewerOwnerOk: vi.fn(() => Promise.resolve(true)),
    // The roster's team grouping reads the team list; "no teams" keeps the
    // list flat, which is the shape every case here was written against.
    teams: { list: vi.fn(() => Promise.resolve({ teams: [] })), create: vi.fn(), update: vi.fn(), remove: vi.fn() },
    // The warm greeting's read of the crewmate's work ledger. No ledger is the
    // state every case not about the greeting wants: the chat opens bare.
    crewBoard: vi.fn(() => Promise.reject(Object.assign(new Error('no_ledger'), { status: 404 }))),
    // The side panel opens Files only for a slot confirmed to run locally.
    chatSlotEnvironment: vi.fn(() => Promise.resolve({ profile: null, profiles: [] })),
    memberThread: vi.fn(),
    // Mate's first greeting: the server decides, so the page only asks.
    memberGreet: vi.fn(() => Promise.resolve({ outcome: 'started' })),
    memberActivity: vi.fn(() => Promise.resolve({ slug: '', member: '', capped: false, entries: [] })),
    // The open member's folded views. The roster list carries the `roster` view
    // alone, so the drawer's activity timeline and patrol state read their
    // baseline here. Resolved-and-empty is the state every case not about those
    // blocks wants, and the patrol tile waits for this read before it forms a
    // verdict — an unstubbed reject would leave every drawer case racing it.
    memberProjections: vi.fn(() => Promise.resolve({ asOfSeq: 0, values: {} })),
    // The Notes tab's read. "No notes yet" is the state every case not about
    // Notes wants: an empty state, not an alert.
    memberBriefing: vi.fn(() => Promise.resolve({ slug: '', member: '', supported: true, text: '', updated_ts: null, redacted: false, truncated: false })),
    // The Work log's session record (CrewLogTab) reads the thread's crew-log
    // folds; an empty, resolved read renders its own quiet empty state.
    sessionCrewLogProjections: vi.fn(() => Promise.resolve({ folds: {}, resolved: true, writesDrained: true })),
    // The team view's "Needs you" reads each bound crewmate's chat tail.
    chatSlotDetail: vi.fn(() => Promise.resolve({ messages: [] })),
    // The auto-patrol block and roster badge read the whole loop registry;
    // the default is "feature on, nothing armed" so every other case renders
    // the page without a loop in the way.
    autonudgeList: vi.fn(() => Promise.resolve({ enabled: true, loops: [] })),
    autonudgeForSlot: vi.fn(() => Promise.resolve({ enabled: true, loop: null })),
    monitorForSlot: vi.fn(() => Promise.resolve({ enabled: true, monitor: null })),
    // The side panel's + menu gates its Summary row on this read; "disabled"
    // keeps the chat-style Summary row out of the menu, next to the Work log
    // chip it would be a second, unrelated summary of the same thread.
    sessionSummary: vi.fn(() => Promise.resolve({ enabled: false })),
    // The crew webview drawer. The Dashboard tab no longer reads it (the tab is
    // the crewmate's dynamic dashboard, mocked out below), but other surfaces on
    // this page still open it, and an unstubbed read rejects into a red alert.
    // The goal record behind the Profile card's About. "No goal yet" is the
    // state every case here wants: a failed read says so in an alert.
    memberGoals: {
      get: vi.fn(() => Promise.resolve({
        slug: '', member: '', goals: [],
        key_results: [], reports: [], removed_key_result: null, removed_goal: null,
        schedules: { time: '09:00', timezone: '', daily: false, weekly: false, weekday: 1, monthly: false, month_day: 1, heartbeat: false, interval: 60 },
        limits: { goal_text_max_chars: 2000, key_result_text_max_chars: 200, key_result_value_max_chars: 40, key_result_reading_max_chars: 120 },
      })),
    },
    // The panel's session-status frame reads the crewmate's automatic dashboard
    // card. "Waiting, nothing published" is the state every case here is about;
    // an unstubbed read rejects and the frame raises the same red alert, which
    // on the landing tab would read as an error on a page that is behaving.
    dashboardCard: vi.fn(() => Promise.resolve({ card: null, status: 'waiting', published_at: null, content_event_at: null, stale: false })),
    pendingQuestions: vi.fn(() => Promise.resolve([])),
    approvals: vi.fn(() => Promise.resolve([])),
    workflowRuns: vi.fn(() => Promise.resolve({ runs: [] })),
    sessionWorkProjection: vi.fn(() => Promise.resolve({ value: { items: [] } })),
    artifacts: vi.fn(() => Promise.resolve({ artifacts: [] })),
    // `dashboard.crewmate_threads` (reply threads) is read from the shared config
    // query; an empty config is the default -- the flag is OFF.
    kirocrewConfig: vi.fn(() => Promise.resolve({})),
    // The Schedules chip's count and its tab body read the whole cron list and
    // filter it per crewmate (`wakesCrew`). Resolved-and-empty is the state every
    // case not about schedules wants: the chip reads 0/0, which is an ANSWER of
    // none — an unstubbed reject would instead make it unknown and drop the badge,
    // and the strip assertions here would then pass for the wrong reason.
    crons: vi.fn(() => Promise.resolve({ jobs: [] })),
    // `wakesCrew`'s default-crew fallback needs to know which crew is the default,
    // or every unbound job in the install would be attributed to whichever
    // crewmate happens to be open.
    defaultAgent: vi.fn(() => Promise.resolve({ default_agent: 'kirocrew' })),
    // The schedule row's own controls (pause / run now), reached through
    // `useCronActions` once the Schedules tab is open.
    toggleCron: vi.fn(() => Promise.resolve({})),
    runCron: vi.fn(() => Promise.resolve({})),
    cancelCron: vi.fn(() => Promise.resolve({})),
    cronToChat: vi.fn(() => Promise.resolve({})),
    // New crewmate dialog's option reads (installed agents, workspaces) and its
    // create write. Quiet defaults — one custom agent list item and one
    // workspace — so the dialog renders without its own options-failed notice
    // in every case that does not open it.
    agentCatalog: vi.fn(() => Promise.resolve({ agents: [], default_agent: 'kirocrew' })),
    // The crew editor's roster read (KiroCrewAgent list), fired when the
    // thread-header pencil opens the in-place editor (CREW-18688).
    kirocrewAgents: vi.fn(() => Promise.resolve({ agents: [], default_agent: 'kirocrew' })),
    workspaces: vi.fn(() => Promise.resolve({ workspaces: [{ name: 'default' }] })),
    createWorkspace: vi.fn(() => Promise.resolve({ name: 'staging' })),
    createKirocrewAgent: vi.fn(() => Promise.resolve({ ok: true })),
    // The guided (embedded Meet CrewMates) flow's reads and its schedule write.
    agentsInstalled: vi.fn(() => Promise.resolve([])),
    getSlackConfig: vi.fn(() => Promise.resolve({ connected: false })),
    createCron: vi.fn(() => Promise.resolve({ ok: true })),
    crons: vi.fn(() => Promise.resolve({ jobs: [] })),
    // sendTurn's transport call, for any turn sent into a freshly
    // created crewmate's chat.
    sendChat: vi.fn(() =>
      Promise.resolve(new Response(JSON.stringify({ ok: true, delivered: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })),
    ),
  },
}))

// The reply-thread footer read. Spied so the flag cases below can pin that it
// is never issued while `dashboard.crewmate_threads` is off.
const threadsSummary = vi.fn(() => Promise.reject(gatewayError(new Error('threads unavailable'), '/api/threads/summary')))
const threadDetail = vi.fn()
vi.mock('../api/threads', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/threads')>()
  return {
    ...actual,
    threadsApi: {
      ...actual.threadsApi,
      summary: (...args: unknown[]) => threadsSummary(...args),
      // ThreadPanel's own reads, as ThreadPanel.test.tsx mocks them.
      detail: (...args: unknown[]) => threadDetail(...args),
      reply: vi.fn(),
    },
  }
})

/* The page now hosts the chat page's SidePanel. Its strip and + menu are what
 * these cases drive; the heavy tab BODIES (editors, terminals, previews) are
 * not, so they are stubbed the way the panel's own suites stub them
 * (test/sidePanelPinnedAlwaysPresent.test.tsx). Terminal is reported ENABLED
 * so the + menu case below can assert the per-chat Terminal row is offered on
 * a member DM. */
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
// The crew editor is exercised by its own suite. Here we only need to prove the
// thread-header pencil OPENS it in place (CREW-18688) — a route change no more —
// so a probe renders the crew it was pointed at.
vi.mock('../components/crew/CrewEditorModal', () => ({
  default: ({ ctl }: { ctl: { editing: string } }) =>
    ctl.editing ? <div data-testid="crew-editor-dialog-open">{ctl.editing}</div> : null,
}))
// The editor hook runs inside MembersPage even when closed; its option/roster
// reads are gated on an open editor, but stub the module so the hook needs no
// live query wiring in this suite. Returns a minimal controller the probe reads.
vi.mock('../components/crew/useCrewEditor', () => ({
  useCrewEditor: ({ editingName }: { editingName: string }) => ({ open: !!editingName, editing: editingName, dirtyPanes: new Set() }),
  INHERIT_MODEL: 'auto',
}))
// The Files body exposes the directory it was rooted in: one case below pins
// that it is the slot's RESOLVED project, never the crew's workspace NAME.
vi.mock('../pages/chat/FilesHomePanel', () => ({
  default: ({ projectDir }: { projectDir?: string }) => (
    <div data-testid="files-home-stub" data-project-dir={projectDir ?? ''} />
  ),
}))
vi.mock('../pages/chat/FolderPanel', () => ({ default: () => null }))
// The Dashboard tab's frame. Stubbed because its page pipeline is not this
// file's subject and its tail is asynchronous: the frame reads the dashboard,
// then mints a sandbox document for it, and a mint that settles after its own
// case has ended lands a state update on whichever case is running next --
// consuming a one-shot mock that case installed. It carries its own tests
// (CrewDynamicDashboard.test.tsx); here the stub reports the identity the tab
// passes it, which is all a page case can claim.
vi.mock('../pages/members/CrewDynamicDashboard', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../pages/members/CrewDynamicDashboard')>()
  const Stub = ({ target, displayName, preview, onPreviewGone }: {
    target: { slug?: string; member?: string }
    displayName: string
    preview?: boolean
    onPreviewGone?: (gone: boolean) => void
  }) => (
    <div
      data-testid="crew-dashboard-stub"
      data-slug={target.slug}
      data-member={target.member}
      data-display-name={displayName}
      data-preview={preview ? 'true' : 'false'}
    >
      {onPreviewGone && (
        <button type="button" data-testid="crew-dashboard-stub-gone" onClick={() => onPreviewGone(true)}>gone</button>
      )}
    </div>
  )
  return {
    ...actual,
    // The page cases keep the stub; the dashboard cases draw the real frame.
    default: (props: Parameters<typeof actual.default>[0]) =>
      dash.real ? <actual.default {...props} /> : <Stub {...props} />,
  }
})
vi.mock('../components/DiffPanel', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/ArtifactPanel', () => ({ default: () => null }))
// The Browser body's IDENTITY is what one case below pins (the slot key the
// native WebContentsView is keyed by must not flip during a thread re-POST),
// so this stub exposes it instead of rendering nothing.
vi.mock('../components/WebPreviewPanel', () => ({
  default: ({ sessionKey }: { sessionKey: string }) => (
    <div data-testid="web-preview-stub" data-session-key={sessionKey} />
  ),
}))
vi.mock('../components/McpAppFrame', () => ({ default: () => null }))
vi.mock('../components/LazyCliPanel', () => ({
  default: () => null,
}))
vi.mock('../components/terminalSessions', () => ({
  disposeTerminalSession: vi.fn(),
  useDeleteTerminalSession: () => ({ mutate: vi.fn() }),
}))
vi.mock('../utils/terminalRegistry', () => ({
  useTerminalEnabled: () => true,
  useTerminalTitle: () => 'Terminal',
}))

// The profile settings write the live slot; the stub shows which slot the page
// handed it, so a refused thread is proven to get none.
vi.mock('../pages/members/CrewProfileSettings', () => ({
  default: ({ slotKey, waiting }: { slotKey?: string | null; waiting?: boolean }) => (
    <div data-testid="profile-settings-slot" data-waiting={waiting ? '1' : '0'}>{slotKey ?? ''}</div>
  ),
}))
/** The page's own composer, read lazily so the ChatPane stub can compare identity. */
const CrewComposerRef = vi.hoisted(() => ({ current: null as unknown }))
/* ChatPane is the full chat stack (WS, Redux slot machinery). The page's own
 * contract is only "mount it with the thread's slot key", so a stub that
 * ECHOES the slot key is the strongest cheap assertion available. */
const chatPaneMounts = vi.hoisted(() => ({ count: 0 }))
vi.mock('../components/ChatPane', async () => {
  const { useEffect } = await import('react')
  function ChatPaneStub({ slotKey, agentLocked, followContentWidth, busyMode, topInset, composerInput, ...rest }: { slotKey: string; agentLocked?: boolean; followContentWidth?: boolean; busyMode?: string; topInset?: number; composerInput?: unknown } & Record<string, unknown>) {
    // Mount count: the New crewmate card must HIDE the pane, never unmount it.
    useEffect(() => { chatPaneMounts.count += 1 }, [])
    return (
      <div data-testid="chat-pane-stub" data-agent-locked={agentLocked ? '1' : '0'} data-follow-content-width={followContentWidth ? '1' : '0'} data-busy-mode={busyMode ?? 'split'} data-top-inset={topInset ?? ''} data-crew-composer={composerInput === CrewComposerRef.current ? '1' : '0'} data-push-to-talk={rest.pushToTalk ? '1' : '0'} data-find-in-chat={rest.findInChat ? '1' : '0'}>
        {slotKey}
        {/* A static opening card is gone: no host may pass one. */}
        {'assistantWelcome' in rest && <div data-testid="assistant-welcome-stub" />}
        {/* Stands in for rendered transcript links (markdown anchors). */}
        <a href="/members?create=1&name=scout&goal=Watch%20the%20release%20train" data-testid="chat-link-proposal">proposal</a>
        <a href="/members?create=1&goal=Second%20idea" data-testid="chat-link-proposal-2">second</a>
        <a href="http://[::1" data-testid="chat-link-malformed">bad</a>
        <a href="https://elsewhere.example/members?create=1&name=evil" data-testid="chat-link-foreign">foreign</a>
        {/* What the transcript's renderer hands the host for a plain click on either
            staged-dashboard link form (see dashboardPreview.link.test.tsx). */}
        {/* A folder chip in a reply, and a thread footer's Open: what the
            transcript hands the host for each click. */}
        {typeof rest.onFolderOpen === 'function' && (
          <button data-testid="chat-open-folder" onClick={() => (rest.onFolderOpen as (path: string) => void)('/home/u/work/evidence/')}>folder</button>
        )}
        {(rest.threads as { onOpen?: (mid: string) => void } | undefined)?.onOpen && (
          <button data-testid="chat-open-thread" onClick={() => (rest.threads as { onOpen: (mid: string) => void }).onOpen('m-1')}>thread</button>
        )}
        {typeof rest.onArtifactOpen === 'function' && (
          <>
            <button data-testid="chat-open-preview-member" onClick={() => (rest.onArtifactOpen as (ref: string) => void)('dashboard-preview:member:oncall')}>preview by name</button>
            <button data-testid="chat-open-preview-slug" onClick={() => (rest.onArtifactOpen as (ref: string) => void)('dashboard-preview:oncall')}>preview by slug</button>
          </>
        )}
      </div>
    )
  }
  return { default: ChatPaneStub }
})

/** Records every navigate() call AND performs it against the MemoryRouter, so
 *  the history tests below drive real entries (push/replace/pop) instead of
 *  asserting on a spy alone. */
const navigateSpy = vi.fn()
vi.mock('react-router-dom', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-router-dom')>()
  const { useCallback } = await import('react')
  return {
    ...actual,
    useNavigate: () => {
      const real = actual.useNavigate()
      // Stable identity, like the real hook's: consumers may list it in deps.
      return useCallback(
        ((...args: unknown[]) => {
          navigateSpy(...args)
          ;(real as (...a: unknown[]) => void)(...args)
        }) as typeof real,
        [real],
      )
    },
  }
})

// The dashboard frame's own seams, mocked the way CrewDynamicDashboard.retryFocus.test.tsx
// mocks them: no live field stream, and a sandbox document whose mint can fail.
vi.mock('../hooks/websocket/dashboardFields', () => ({
  subscribeDashboardFields: () => () => {},
}))
vi.mock('../hooks/useSandboxDoc', () => ({
  useSandboxDoc: (srcdoc: string | null) => {
    const [pending, setPending] = useState(false)
    const failed = Boolean(srcdoc) && sandbox.failed
    // The mint's rejection, as the real hook keeps it: a gateway POST to /api/sandbox-doc.
    const [mintError] = useState(() => gatewayError(new Error('sandbox doc mint failed'), '/api/sandbox-doc'))
    return {
      url: srcdoc ? `/sandbox-doc/${srcdoc.length}` : null,
      pending,
      failed,
      error: failed ? mintError : null,
      stalled: false,
      retry: () => { setPending(true) },
    }
  },
}))
// As ThreadPanel.test.tsx: the panel's contract is its rows, not markdown rendering.
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <span>{content}</span>,
}))

import { api } from '../api/client'
import CrewDynamicDashboard, { READY_TIMEOUT_MS } from '../pages/members/CrewDynamicDashboard'
import MembersPage from '../pages/members/MembersPage'
import ThreadPanel from '../pages/members/ThreadPanel'
import { resetDashboardOnLoad } from '../pages/members/dashboardOnLoad'
import { resetFirstGreetingRequests } from '../pages/members/useFirstGreeting'
import { __resetPanelTabs } from '../hooks/usePanelTabs'
import {
  WIDE_WINDOW,
  setWindowWidth,
  row,
  PANE_READY,
  realCreateClock,
  renderPage,
  clickAddAdvanced,
  resetApiMocks,
} from './MembersPageTestUtils'

/** A failed read as api/client.ts hands it back: journaled as a gateway (`api`) failure, report pinned. */
function gatewayError<E extends Error>(error: E, endpoint: string, status = 500): E {
  return attachReport(error, recordError({ source: 'api', message: error.message, status, endpoint }))
}

let unmountBand: () => void
beforeEach(() => {
  vi.clearAllMocks()
  resetApiMocks()
  // resetApiMocks resets these too; named here so each test's answer is visibly its own.
  ;(api.members as ReturnType<typeof vi.fn>).mockReset()
  vi.mocked(api.kirocrewConfig).mockReset()
  dashboardRead().mockReset()
  threadDetail.mockReset()
  __resetErrorJournalForTests()
  __resetGatewayConnectedForTests()
  __resetNavSeamForTests()
  __resetPaneDraftsForTests()
  resetFirstGreetingRequests()
  localStorage.clear()
  sessionStorage.clear()
  memberProjectionStore.clear()
  __resetPanelTabs()
  resetDashboardOnLoad()
  setWindowWidth(WIDE_WINDOW)
  _resetViewedThreadForTests()
  dash.real = false
  sandbox.failed = false
  unmountBand = registerOfflineBand()
})
afterEach(() => {
  unmountBand()
  realCreateClock()
  __resetErrorJournalForTests()
  __resetGatewayConnectedForTests()
})

/** Turns the gateway off with the band on the page, then checks the notice and its Retry are both gone. */
function goOfflineAndExpectBothGone(noticeId: string, retry: () => HTMLElement | null) {
  act(() => { setGatewayConnected(false) })
  expect(screen.queryByTestId(noticeId)).toBeNull()
  expect(retry()).toBeNull()
}

/** Turns the gateway off with the band on the page: a failure the gateway did not produce keeps its notice and Retry. */
function goOfflineAndExpectBothKept(noticeId: string, retry: () => HTMLElement | null) {
  act(() => { setGatewayConnected(false) })
  expect(screen.getByTestId(noticeId)).toBeInTheDocument()
  expect(retry()).toBeInTheDocument()
}

/**
 * The same, for a notice that carries no test id of its own: `rowId` names the
 * row that holds only the notice and its Retry, so with both gone it is empty.
 */
function goOfflineAndExpectRowEmpty(rowId: string, retry: () => HTMLElement | null) {
  act(() => { setGatewayConnected(false) })
  expect(screen.getByTestId(rowId)).toBeEmptyDOMElement()
  expect(retry()).toBeNull()
}

/* ── CrewDynamicDashboard ─────────────────────────────────────────────── */

const MANIFEST = { id: 'project-report', version: 1, title: 'Project report', fields: [] } as unknown as DashboardManifest
function page(over: Record<string, unknown> = {}) {
  return {
    instance_version: 1,
    template: { id: 'project-report', version: 1 },
    html: '<!doctype html><p>stored</p>',
    rendered_html: '<!doctype html><p>page</p>',
    manifest: MANIFEST,
    state: 'live' as const,
    ...over,
  }
}
const DASHBOARD_KEY = ['member-dashboard', 'oncall']
const mountDashboard = () => renderWithProviders(
  <CrewDynamicDashboard target={{ kind: 'member', slug: 'oncall', member: 'oncall' }} displayName="On Call" />,
)
const dashboardRead = () => vi.mocked(api.memberDashboard)
const bandRetry = (bandId: string) => () => {
  const band = screen.queryByTestId(bandId)
  return band ? within(band).queryByRole('button', { name: 'Try again' }) : null
}

describe('offline: a dashboard Retry goes or stays with its notice', () => {
  beforeEach(() => { dash.real = true })

  it('the failed-read Retry (crew-dashboard-error-retry)', async () => {
    dashboardRead().mockRejectedValue(gatewayError(new Error('gateway hiccup'), '/api/members/oncall/dashboard'))
    mountDashboard()
    await screen.findByTestId('crew-dashboard-error')
    expect(screen.getByTestId('crew-dashboard-error-retry')).toBeInTheDocument()
    goOfflineAndExpectBothGone('crew-dashboard-error', () => screen.queryByTestId('crew-dashboard-error-retry'))
  })

  it('the unparsed-page Retry (crew-dashboard-broken-retry) stays: the gateway answered', async () => {
    dashboardRead().mockResolvedValue(page({ state: 'error', state_reason: 'manifest does not parse', rendered_html: undefined }) as never)
    mountDashboard()
    await screen.findByTestId('crew-dashboard-broken')
    expect(screen.getByTestId('crew-dashboard-broken-retry')).toBeInTheDocument()
    goOfflineAndExpectBothKept('crew-dashboard-broken', () => screen.queryByTestId('crew-dashboard-broken-retry'))
  })

  it('the no-page Retry (crew-dashboard-empty-retry) stays: the gateway answered', async () => {
    dashboardRead().mockResolvedValue(null as never)
    mountDashboard()
    await screen.findByTestId('crew-dashboard-empty')
    expect(screen.getByTestId('crew-dashboard-empty-retry')).toBeInTheDocument()
    goOfflineAndExpectBothKept('crew-dashboard-empty', () => screen.queryByTestId('crew-dashboard-empty-retry'))
  })

  it('the broken-newer-copy band Retry (crew-dashboard-broken-band) stays: the gateway answered', async () => {
    dashboardRead().mockResolvedValue(page() as never)
    const { queryClient } = mountDashboard()
    await screen.findByTestId('crew-dashboard-frame')
    dashboardRead().mockResolvedValue(page({ instance_version: 2, state: 'error', state_reason: 'manifest does not parse', rendered_html: undefined }) as never)
    await act(async () => { await queryClient.refetchQueries({ queryKey: DASHBOARD_KEY }) })
    await screen.findByTestId('crew-dashboard-broken-band')
    expect(screen.getByTestId('crew-dashboard-broken-kept')).toBeInTheDocument()
    expect(bandRetry('crew-dashboard-broken-band')()).toBeInTheDocument()
    goOfflineAndExpectBothKept('crew-dashboard-broken-kept', bandRetry('crew-dashboard-broken-band'))
  })

  it('the kept-page band Retry (crew-dashboard-kept-band) stays: the page, not the gateway, went quiet', async () => {
    // As the #47940 case in CrewDynamicDashboard.test.tsx: a newer page that does not
    // beacon within READY_TIMEOUT_MS leaves the page on screen under the kept-page band.
    dashboardRead()
      .mockResolvedValueOnce(page() as never)
      .mockResolvedValue(page({ instance_version: 2, rendered_html: '<!doctype html><p>newer page</p>' }) as never)
    const { queryClient } = mountDashboard()
    await screen.findByTestId('crew-dashboard-frame')
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    await act(async () => { await queryClient.invalidateQueries({ queryKey: DASHBOARD_KEY }) })
    await screen.findByTestId('crew-dashboard-probe')
    await act(async () => { await vi.advanceTimersByTimeAsync(READY_TIMEOUT_MS + 100) })
    await screen.findByTestId('crew-dashboard-kept-band')
    expect(screen.getByTestId('crew-dashboard-kept')).toBeInTheDocument()
    expect(bandRetry('crew-dashboard-kept-band')()).toBeInTheDocument()
    goOfflineAndExpectBothKept('crew-dashboard-kept', bandRetry('crew-dashboard-kept-band'))
  })

  it('the failed-mint band Retry (crew-dashboard-mint-error-band)', async () => {
    sandbox.failed = true
    // The mint is a gateway POST; the real client journals its failure.
    recordError({ source: 'api', message: 'sandbox mint failed', status: 502, endpoint: '/api/sandbox-doc' })
    dashboardRead().mockResolvedValue(page() as never)
    mountDashboard()
    await screen.findByTestId('crew-dashboard-mint-error-band')
    expect(screen.getByTestId('crew-dashboard-mint-error')).toBeInTheDocument()
    expect(bandRetry('crew-dashboard-mint-error-band')()).toBeInTheDocument()
    goOfflineAndExpectBothGone('crew-dashboard-mint-error', bandRetry('crew-dashboard-mint-error-band'))
  })

  it('the failed-re-read band Retry (crew-dashboard-read-error-retry)', async () => {
    dashboardRead()
      .mockResolvedValueOnce(page() as never)
      .mockRejectedValue(gatewayError(new Error('down'), '/api/members/oncall/dashboard'))
    const { queryClient } = mountDashboard()
    await screen.findByTestId('crew-dashboard-iframe')
    await act(async () => { await queryClient.invalidateQueries({ queryKey: DASHBOARD_KEY }) })
    await screen.findByTestId('crew-dashboard-read-error')
    expect(screen.getByTestId('crew-dashboard-read-error-retry')).toBeInTheDocument()
    goOfflineAndExpectBothGone('crew-dashboard-read-error', () => screen.queryByTestId('crew-dashboard-read-error-retry'))
  })
})

/* ── MembersPageThread ────────────────────────────────────────────────── */

describe('offline: a Members page Retry hides with its notice', () => {
  it('the roster-refresh Retry after a create (member-post-create-retry)', async () => {
    // As MembersPage.newCrewmateOutcomes.test.tsx: the create lands and the roster
    // re-read after it fails, both the read and its one retry.
    const membersMock = api.members as ReturnType<typeof vi.fn>
    await renderPage([row()])
    await screen.findByTestId('chat-pane-stub', undefined, PANE_READY)
    await clickAddAdvanced()
    await screen.findByTestId('crewmate-create-form')
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'radar' } })
    membersMock.mockRejectedValueOnce(gatewayError(new Error('roster down'), '/api/members')).mockRejectedValueOnce(gatewayError(new Error('roster down'), '/api/members'))
    fireEvent.click(screen.getByTestId('crewmate-create-submit'))
    const notice = await screen.findByTestId('member-post-create-error', undefined, PANE_READY)
    expect(notice).toHaveTextContent("radar was created, but the list didn't refresh.")
    expect(screen.getByTestId('member-post-create-retry')).toBeInTheDocument()
    goOfflineAndExpectRowEmpty('member-post-create-error', () => screen.queryByTestId('member-post-create-retry'))
  })

  it('the chat column\'s roster Retry (member-column-load-retry)', async () => {
    ;(api.members as ReturnType<typeof vi.fn>).mockRejectedValue(gatewayError(new Error('boom'), '/api/members'))
    renderWithProviders(<MembersPage />, { queryDefaults: { retryDelay: 0 } })
    expect(await screen.findByTestId('member-column-load-error')).toHaveTextContent(/Could not load your Bots/i)
    expect(screen.getByTestId('member-column-load-retry')).toBeInTheDocument()
    goOfflineAndExpectRowEmpty('member-column-load-error', () => screen.queryByTestId('member-column-load-retry'))
  })

  it('the reply-threads flag Retry (member-threads-flag-retry)', async () => {
    vi.mocked(api.kirocrewConfig).mockRejectedValue(gatewayError(new Error('boom'), '/api/kirocrew/config'))
    await renderPage([row()], 'kirocrew', { route: '/members?member=oncall' })
    await screen.findByTestId('member-threads-flag-error', undefined, PANE_READY)
    expect(screen.getByTestId('member-threads-flag-retry')).toBeInTheDocument()
    goOfflineAndExpectBothGone('member-threads-flag-error', () => screen.queryByTestId('member-threads-flag-retry'))
  })

  it('the reply-threads summary Retry (member-threads-retry)', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ dashboard: { crewmate_threads: true } })
    await renderPage([row()], 'kirocrew', { route: '/members?member=oncall' })
    await screen.findByTestId('member-threads-error', undefined, PANE_READY)
    expect(screen.getByTestId('member-threads-retry')).toBeInTheDocument()
    goOfflineAndExpectBothGone('member-threads-error', () => screen.queryByTestId('member-threads-retry'))
  })
})

/* ── ThreadPanel ──────────────────────────────────────────────────────── */

describe('offline: the thread panel Retry hides with its notice', () => {
  it('the failed-load Retry (thread-load-retry)', async () => {
    // As ThreadPanel.test.tsx: its own QueryClient, no retries.
    threadDetail.mockRejectedValueOnce(gatewayError(new ApiError(500, 'boom', ''), '/api/threads/m-1'))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <ThreadPanel slot="member-radar" mid="m-1" crewmateName="Radar" onClose={vi.fn()} />
      </QueryClientProvider>,
    )
    await screen.findByTestId('thread-load-error')
    expect(screen.getByTestId('thread-load-retry')).toBeInTheDocument()
    goOfflineAndExpectBothGone('thread-load-error', () => screen.queryByTestId('thread-load-retry'))
  })
})

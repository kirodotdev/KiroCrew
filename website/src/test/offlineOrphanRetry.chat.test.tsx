/**
 * Chat-page Retry buttons drawn next to (outside) their ErrorNotice (#48925).
 *
 * While the gateway is offline and the offline band is on the page, every
 * ErrorNotice draws nothing (`useOutageHidden`). A Retry a page draws beside
 * its notice is wrapped in `OnlineOnly` with the notice's message, so it hides
 * exactly as long as that notice does instead of staying on screen alone.
 * Each row renders the real component in the failed state that shows its
 * notice and Retry, checks both online, then turns the gateway off and checks
 * both are gone. Only a gateway failure hides, so each row's read rejects the
 * way api/client.ts rejects: journaled as `api` (or as a transport rejection)
 * with its report pinned.
 *
 * One `api` module mock serves every row: the Proxy shape of
 * CrewChatWindow.feedReopen.test.tsx (any call not seeded here answers `{}`),
 * with each row's reads seeded the way that component's own tests seed them.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, screen } from '@testing-library/react'
import type { RootState } from '../store'

const mocks = vi.hoisted(() => ({
  // ActivityViewer (ActivityViewerCoverage.test.tsx)
  spawnStatus: vi.fn(), workflowRuns: vi.fn(), artifacts: vi.fn(),
  // SessionFilesList (FilesHomePanel.editedRetry.test.tsx)
  sessionFiles: vi.fn(), sessionFileDiff: vi.fn(),
  // SessionSummaryTab and SessionDashboardsPage (sessionSummaryTab / sessionDashboards tests)
  sessionSummary: vi.fn(), generateSessionSummary: vi.fn(),
  kirocrewConfig: vi.fn(), dashboardCard: vi.fn(), pendingQuestions: vi.fn(), approvals: vi.fn(),
  // CrewChatWindow (CrewChatWindow.feedReopen.test.tsx)
  crewPeerGet: vi.fn(), crewPeerPost: vi.fn(), listInstances: vi.fn(), instancesCapabilities: vi.fn(),
  instancesApprovalState: vi.fn(),
}))
const auto = vi.hoisted(() => ({} as Record<string | symbol, unknown>))
vi.mock('../api/client', async () => ({
  ApiError: (await vi.importActual<typeof import('../api/client')>('../api/client')).ApiError,
  api: new Proxy(mocks as Record<string | symbol, unknown>, {
    get: (t, prop) => {
      if (prop in t) return t[prop]
      if (!(prop in auto)) auto[prop] = vi.fn().mockResolvedValue(prop === 'slashCommands' ? [] : {})
      return auto[prop]
    },
  }),
  SEARCH_MIN_CHARS: 2,
}))
// MarkdownPanel drags in Pierre (ActivityViewerCoverage.test.tsx stubs it the same way).
vi.mock('../components/MarkdownPanel', async () => {
  const { forwardRef, useImperativeHandle } = await import('react')
  return {
    default: forwardRef<{ requestClose: () => void }, { filePath: string; content: string; onClose: () => void }>(
      ({ filePath, content, onClose }, ref) => {
        useImperativeHandle(ref, () => ({ requestClose: onClose }), [onClose])
        return <div data-testid="md-panel">{filePath}::{content}</div>
      },
    ),
  }
})
vi.mock('../hooks/useSandboxDoc', () => ({
  useSandboxDoc: (html: string | null) => ({ url: html ? '/sandbox/card' : null, pending: false, failed: false, retry: vi.fn() }),
}))
vi.mock('../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => true }))

import ActivityViewer from '../pages/chat/ActivityViewer'
import SessionFilesList from '../pages/chat/SessionFilesList'
import SessionSummaryTab from '../pages/chat/SessionSummaryTab'
import SessionDashboardsPage from '../pages/chat/command-center/SessionDashboardsPage'
import CrewChatWindow from '../pages/chat/crew-window/CrewChatWindow'
import { openCrewWindow, closeCrewWindow, useCrewWindow, writeCrewDraft } from '../pages/chat/crew-window/crewWindowStore'
import { __resetPanelTabs } from '../hooks/usePanelTabs'
import { setActiveSlot } from '../store/chatSlice'
import { createTestStore, renderWithProviders } from './helpers'
import { i18nT } from '../i18n/t'
import {
  __resetErrorJournalForTests,
  __resetGatewayConnectedForTests,
  attachReport,
  recordError,
  recordTransportRejection,
  registerOfflineBand,
  setGatewayConnected,
} from '../utils/errorReport'

/** A failed read as api/client.ts hands it back: journaled as a gateway (`api`) failure, report pinned. */
const gatewayError = (message: string, endpoint: string) =>
  attachReport(Object.assign(new Error(message), { status: 500 }), recordError({ source: 'api', message, status: 500, endpoint }))
/** A fetch that never got a Response, as api/client.ts journals and pins it. */
function transportRejection(endpoint: string) {
  const error = new TypeError('Failed to fetch')
  const report = recordTransportRejection({ message: error.message, endpoint })
  if (!report) throw new Error('the transport rejection was not journaled')
  return attachReport(error, report)
}

/** The stub EventSource of CrewChatWindow.feedReopen.test.tsx. */
class FakeEventSource {
  static all: FakeEventSource[] = []
  static CLOSED = 2
  readyState = 0
  onopen?: () => void
  onerror?: () => void
  close = vi.fn()
  constructor(public url: string) { FakeEventSource.all.push(this) }
  addEventListener() {}
}

function CrewHost() {
  const target = useCrewWindow()
  return target ? <CrewChatWindow target={target} /> : null
}

const PEER_ROW_WAIT = { timeout: 5000 }

interface Site {
  name: string
  /** Renders the component and waits until its notice is on the page; returns the notice text. */
  mountFailed: () => Promise<string>
  retry: string
}

const SITES: Site[] = [
  {
    name: 'ActivityViewer.tsx:133 transcript read',
    retry: i18nT('pages.chat.activityViewer.retry'),
    mountFailed: async () => {
      mocks.spawnStatus.mockRejectedValue(gatewayError('gone', '/api/spawn/s1/status'))
      const { container } = renderWithProviders(
        <ActivityViewer subagents={{ s1: { id: 's1', task: 'task', agent: 'ag', status: 'done', streaming: '', lastTool: '', startedAt: 1_700_000_000_000, elapsed: 4 } }}
          toolLog={[]} open onToggle={vi.fn()} slot="test-slot" view="subagents" />,
      )
      const header = container.querySelector('[aria-expanded]')
      if (!header) throw new Error('no collapsible card header rendered')
      fireEvent.click(header)
      fireEvent.click(screen.getByRole('button', { name: i18nT('pages.chat.activityViewer.load_output_from_disk') }))
      const text = i18nT('pages.chat.activityViewer.output_load_failed')
      await screen.findByText(text)
      return text
    },
  },
  {
    name: 'SessionFilesList.tsx:114 Edited list read',
    retry: i18nT('pages.chat.filesHome.retry'),
    mountFailed: async () => {
      mocks.sessionFiles.mockRejectedValue(transportRejection('/api/sessions/s1/files'))
      renderWithProviders(<SessionFilesList slot="s1" projectDir="/srv/u/proj" active onFileOpen={vi.fn()} />)
      await screen.findByTestId('session-files-error')
      return i18nT('pages.chat.filesHome.edited_failed')
    },
  },
  {
    name: 'SessionSummaryTab.tsx:457 summary read',
    retry: i18nT('pages.chat.sessionSummary.retry'),
    mountFailed: async () => {
      mocks.sessionSummary.mockRejectedValue(gatewayError('boom', '/api/sessions/chat-1/summary'))
      const store = createTestStore()
      store.dispatch(setActiveSlot('chat-1'))
      renderWithProviders(<SessionSummaryTab slot="chat-1" />, { store })
      const text = i18nT('pages.chat.sessionSummary.failed_title')
      await screen.findByText(text)
      return text
    },
  },
  {
    name: 'SessionDashboardsPage.tsx:27 saved summary read',
    retry: i18nT('pages.chat.sessionSummary.retry'),
    mountFailed: async () => {
      mocks.sessionSummary.mockRejectedValue(gatewayError('Offline', '/api/sessions/slot-0/summary'))
      const initial = createTestStore().getState()
      const store = createTestStore({ ...initial, dashboard: { ...initial.dashboard, connected: true, slotsLoaded: true, slots: [
        { key: 'slot-0', title: 'Session 0', messages: 2, running: false },
      ] } })
      renderWithProviders(<SessionDashboardsPage />, { store })
      const text = i18nT('pages.chat.sessionSummary.failed_title')
      await screen.findByText(text)
      return text
    },
  },
  {
    name: 'CrewChatWindow.tsx:665 lost event feed',
    retry: i18nT('pages.chat.crewWindow.retry'),
    mountFailed: async () => {
      const store = createTestStore({
        instances: { warm: { 'cd-1': { local_port: 1, token: 't' } } } as unknown as RootState['instances'],
      })
      renderWithProviders(<CrewHost />, { store })
      await screen.findByText('hello', {}, PEER_ROW_WAIT)
      const es = FakeEventSource.all[0]
      act(() => { es.onopen?.() })
      // The proxy answers a down tunnel with JSON: EventSource gives up for good (CLOSED).
      act(() => { es.readyState = FakeEventSource.CLOSED; es.onerror?.() })
      const text = 'Lost live updates from devbox.'
      await screen.findByText(text)
      return text
    },
  },
]

describe('a Retry beside its notice while the gateway is offline', () => {
  let unmountBand: () => void
  beforeEach(() => {
    __resetErrorJournalForTests()
    __resetGatewayConnectedForTests()
    unmountBand = registerOfflineBand()
    __resetPanelTabs()
    localStorage.clear()
    sessionStorage.clear()
    for (const fn of Object.values(mocks)) fn.mockReset()
    mocks.workflowRuns.mockResolvedValue({ runs: [] })
    mocks.artifacts.mockResolvedValue({ artifacts: [] })
    mocks.kirocrewConfig.mockResolvedValue({ dashboard: { dynamic_dashboard_cards: false } })
    mocks.dashboardCard.mockResolvedValue({ card: null, status: 'waiting', published_at: null, content_event_at: null, stale: false })
    mocks.pendingQuestions.mockResolvedValue([])
    mocks.approvals.mockResolvedValue([])
    FakeEventSource.all = []
    vi.stubGlobal('EventSource', FakeEventSource)
    writeCrewDraft({ instanceId: 'cd-1', key: 'k1' }, '')
    const slotRow = { key: 'k1', title: 'Build fix', running: false, interrupted: false }
    const detail = { running: false, messages: [{ role: 'user', content: 'hi', ts: 't1' }, { role: 'assistant', content: 'hello', ts: 't2' }] }
    mocks.listInstances.mockResolvedValue({ instances: [{ id: 'cd-1', name: 'devbox' }] })
    mocks.crewPeerGet.mockImplementation((_id: string, path: string) =>
      Promise.resolve(path === 'api/chat/slots?crew=all' ? [{ key: 'other' }, slotRow] : detail))
    mocks.crewPeerPost.mockResolvedValue({ ok: true })
    mocks.instancesCapabilities.mockResolvedValue({ version_match: true, version: '0.9.0', local_version: '0.9.0' })
    mocks.instancesApprovalState.mockResolvedValue({ yolo: false })
  })
  afterEach(() => {
    act(() => { closeCrewWindow() })
    cleanup()
    unmountBand()
    vi.unstubAllGlobals()
    __resetErrorJournalForTests()
    __resetGatewayConnectedForTests()
  })

  it.each(SITES)('$name: shows the Retry online and hides it with its notice offline', async (site) => {
    if (site.name.startsWith('CrewChatWindow')) openCrewWindow({ instanceId: 'cd-1', key: 'k1' })
    const notice = await site.mountFailed()
    expect(screen.getByText(notice)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: site.retry })).toBeInTheDocument()

    act(() => { setGatewayConnected(false) })
    expect(screen.queryByText(notice)).toBeNull()
    expect(screen.queryByRole('button', { name: site.retry })).toBeNull()
  })
})

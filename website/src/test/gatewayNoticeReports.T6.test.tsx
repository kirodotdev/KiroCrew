/**
 * Group T6 of PR #49945: each notice below shows a gateway failure, and must pass
 * that failure's report. Every test drives the real call to fail with a known
 * status and checks the report the notice renders with carries that status.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore, renderWithProviders } from './helpers'
import { gatewayFailure, lastNotice, resetSeenNotices, seenNotices } from './noticeReportProbe'
import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import type { Card } from '../api/cards'
import type { CronJob } from '../types'
import type { AppApi } from '../app-sdk/scopedApi'
import EmbedQuestionCard, { embedQuestionPath, useEmbedPendingQuestion } from '../app-sdk/EmbedQuestionCard'
import { MemorySendOutcome, resetClosedSendNotices } from '../cards/MemorySendOutcome'
import ExecutionsView from '../components/ExecutionsView'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { __resetPlantUmlRenders } from '../components/markdown/PlantUmlBlock'
import { JobRunText } from '../pages/SchedulePageJobRunText'
import { RemoteDispatchCard } from '../pages/settings/RemoteDispatchCard'
import { TeamsPanel } from '../pages/settings/TeamsPanel'
import { ComputerUseSetupDialog } from '../pages/settings/ComputerUseSetupDialog'
import type { ComputerUseConfigData, SlackConfigData, SlackManifestStatus } from '../api/client'
import SessionAutomationPopover from '../components/SessionAutomationPopover'
import NotificationFeed from '../components/notifications/NotificationFeed'
import type { RootState } from '../store'
import type { Notification } from '../types'
import { HydratingFileTab } from '../pages/chat/SidePanelTabBodies'
import SubagentProgressBar from '../pages/chat/SubagentProgressBar'
import chatReducer, { markSubagentApprovalGone, setActiveSlot, sseSubagentPending, sseSubagentSpawn } from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import ConductorModeCrewPanel from '../pages/chat/command-center/ConductorModeCrewPanel'
import type { WorkBoardItem } from '../api/crewBoard'
import { FeaturePreviewsSection } from '../pages/settings/FeaturePreviewsSection'
import { usePreviewFlagServerSync } from '../hooks/usePreviewFlagServerSync'
import type { SharedCrewPreviewSetting } from '../api/sharedCrew'
import { McpManagement } from '../pages/settings/McpManagement'
import { PostureSection } from '../pages/settings/SecurityPanelPosture'
import { SlackSetupWizard } from '../pages/settings/SlackSetupWizard'

const fileRead = vi.hoisted(() => ({ answer: null as null | Record<string, unknown> }))
vi.mock('../utils/fileReadQuery', async (importOriginal) => {
  const real = await importOriginal<typeof import('../utils/fileReadQuery')>()
  return { ...real, fetchFileRead: (...args: Parameters<typeof real.fetchFileRead>) => (fileRead.answer ? Promise.resolve(fileRead.answer as never) : real.fetchFileRead(...args)) }
})
vi.mock('../hooks/usePanelTabs', async (importOriginal) => ({ ...(await importOriginal<typeof import('../hooks/usePanelTabs')>()), openPanelView: vi.fn() }))

vi.mock('../components/ErrorNotice', async (importOriginal) => (await import('./noticeReportProbe')).probeErrorNotice(await importOriginal()))

const WAIT = { timeout: 8000 }

beforeEach(() => {
  resetSeenNotices()
  fileRead.answer = null
  localStorage.clear()
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

function withClient(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>)
}

describe('T6 notices carry the report of their failed gateway call', () => {
  it('app-sdk/EmbedQuestionCard.tsx:219 carries the report of the slot question read', async () => {
    const slot = 'slot-t6'
    const appApi = { get: vi.fn().mockRejectedValue(gatewayFailure(503, embedQuestionPath(slot))) } as unknown as AppApi
    function Host() {
      const s = useEmbedPendingQuestion(appApi, slot, false)
      return <EmbedQuestionCard api={appApi} slot={slot} pending={s.pending} loadFailed={s.loadFailed} onRestore={() => true} />
    }
    withClient(<Host />)
    await screen.findByTestId('chat-embed-question-load-failed', {}, WAIT)
    expect(lastNotice(i18nT('components.pendingQuestionCard.load_failed'))?.report?.status).toBe(503)
  })

  it('cards/MemorySendOutcome.tsx:97 carries the report of memoryCopyJobs', async () => {
    vi.spyOn(api, 'memoryCopyJobs').mockRejectedValue(gatewayFailure(502, '/api/memory/copy-jobs'))
    const card = {
      id: 'cc-t6', slot_key: 'slot-A', kind: 'memory.send', revision: 2, status: 'applied', risk: 'normal',
      title: 'Send', changes: [], scope: { members: ['Headless Crew'], count: 1, only_this_member: true }, editable: [],
      params: { to: 'headless-crew', items: [] },
      plan: { apply: [], undo: [{ method: 'POST', path: '/api/memory/copy-jobs/undo', body: { store: 'member-hc', job_id: 'j1', run: 1, epoch: 'e1' } }] },
      created_at: 1_700_000_000, expires_at: 4_000_000_000_000,
    } as unknown as Card
    withClient(<MemorySendOutcome card={card} />)
    await screen.findByText(i18nT('components.changeCards.send_outcome_unread'), {}, WAIT)
    expect(lastNotice(i18nT('components.changeCards.send_outcome_unread'))?.report?.status).toBe(502)
    resetClosedSendNotices()
  })

  it('components/ExecutionsView.tsx:78 carries the report of crons', async () => {
    vi.spyOn(api, 'crons').mockRejectedValue(gatewayFailure(500, '/api/crons'))
    vi.spyOn(api, 'cronHistoryAll').mockResolvedValue({ runs: [] } as never)
    renderWithProviders(<ExecutionsView />)
    await screen.findByText(i18nT('components.executionsView.jobs_load_failed'), {}, WAIT)
    expect(lastNotice(i18nT('components.executionsView.jobs_load_failed'))?.report?.status).toBe(500)
  })

  it('components/markdown/PlantUmlBlock.tsx:101 carries the report of plantUmlSvg', async () => {
    __resetPlantUmlRenders()
    vi.spyOn(api, 'plantUmlSvg').mockRejectedValue(gatewayFailure(504, '/api/plantuml/svg'))
    render(<MarkdownRenderer content={'```plantuml\n@startuml\nA -> B: t6\n@enduml\n```'} />)
    await screen.findByTestId('plantuml-render-error', {}, WAIT)
    expect(lastNotice(i18nT('components.markdownRenderer.mermaid_render_failed'))?.report?.status).toBe(504)
    __resetPlantUmlRenders()
  })

  it('pages/SchedulePageJobRunText.tsx:21 carries the report of cron', async () => {
    vi.spyOn(api, 'cron').mockRejectedValue(gatewayFailure(409, '/api/crons/j-t6'))
    const job = { id: 'j-t6', last_error: 'boom…', last_run_ts: 1 } as unknown as CronJob
    withClient(<JobRunText job={job} />)
    await screen.findByTestId('schedule-job-full-text-error', {}, WAIT)
    expect(lastNotice(i18nT('pages.schedulePage.full_run_text_load_failed'))?.report?.status).toBe(409)
  })

  it('pages/settings/RemoteDispatchCard.tsx:54 carries the report of kirocrewConfig', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockRejectedValue(gatewayFailure(503, '/api/config/kirocrew'))
    renderWithProviders(<RemoteDispatchCard />)
    await screen.findByText(i18nT('pages.developer.featurePreviewsTab.remote_dispatch_load_failed'), {}, WAIT)
    expect(lastNotice(i18nT('pages.developer.featurePreviewsTab.remote_dispatch_load_failed'))?.report?.status).toBe(503)
  })

  it('pages/settings/TeamsPanel.tsx:331 carries the report of getTeamsConfig', async () => {
    vi.spyOn(api, 'getTeamsConfig').mockRejectedValue(gatewayFailure(502, '/api/teams/config'))
    renderWithProviders(<TeamsPanel />)
    const text = i18nT('pages.settings.teamsPanel.cannot_load_teams_config_is_the_gateway_running')
    await screen.findByText(text, {}, WAIT)
    await waitFor(() => expect(lastNotice(text)?.report?.status).toBe(502))
  })

  it('pages/settings/ComputerUseSetupDialog.tsx:430 carries the report of getComputerUseSetup', async () => {
    vi.spyOn(api, 'getComputerUseSetup').mockRejectedValue(gatewayFailure(500, '/api/computer-use/setup'))
    const config = { enabled: false, supported: true, platform: 'macos', permissions: { accessibility: 'granted', screen_recording: 'granted', responsible_hint: '' }, allowed_apps: [], extra_denied_apps: [], limits: {} } as unknown as ComputerUseConfigData
    renderWithProviders(<ComputerUseSetupDialog open onOpenChange={() => {}} config={config} />)
    const text = i18nT('pages.settings.computerUseSetup.status_load_error')
    await waitFor(() => expect(lastNotice(text)?.report?.status).toBe(500), WAIT)
  })
})

describe('T6 notices in chat, notifications and the crew panel', () => {
  it('components/SessionAutomationPopover.tsx:891 carries the report of monitorForSlot', async () => {
    vi.spyOn(api, 'monitorForSlot').mockRejectedValue(gatewayFailure(503, '/api/monitors/slot/chat-t6'))
    withClient(<SessionAutomationPopover slotKey="chat-t6" automation={null} open onOpenChange={() => {}} onChange={() => {}} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Watch a pull request instead' }, WAIT))
    await screen.findByTestId('monitor-read-error', {}, WAIT)
    expect(lastNotice(i18nT('components.sessionAutomationPopover.snapshot_failed'))?.report?.status).toBe(503)
  })

  const feed = (notes: Notification[]) => {
    const store = createTestStore({ notifications: { items: notes } as RootState['notifications'] })
    return renderWithProviders(<NotificationFeed selectedTs={null} onSelect={() => {}} />, { store })
  }

  it('components/notifications/NotificationFeed.tsx:1009 carries the report of updateNotificationChannelSettings', async () => {
    vi.spyOn(api, 'updateNotificationChannelSettings').mockRejectedValue(gatewayFailure(502, '/api/notifications/channels'))
    feed([{ kind: 'agent', ts: '1', title: 'Ticket escalated', body: 'b', acked: false, source: 'oncall-radar', channel: 'oncall-radar.ticket-update' } as Notification])
    fireEvent.click(await screen.findByRole('button', { name: 'Mute channel' }, WAIT))
    const text = i18nT('components.notifications.notificationFeed.mute_failed')
    await screen.findByText(text, {}, WAIT)
    expect(lastNotice(text)?.report?.status).toBe(502)
  })

  it('components/notifications/NotificationFeed.tsx:608 carries the report of clearNotifications', async () => {
    vi.spyOn(api, 'clearNotifications').mockRejectedValue(gatewayFailure(500, '/api/notifications/clear'))
    feed([{ kind: 'cron', ts: '2026-07-24T10:00:00Z', title: 'Note', body: 'b', acked: false } as Notification])
    const clearAll = i18nT('components.notifications.notificationFeed.clear_all')
    fireEvent.click(await screen.findByRole('button', { name: clearAll }, WAIT))
    fireEvent.click(await screen.findByRole('button', { name: clearAll }, WAIT))
    const text = i18nT('components.notifications.notificationFeed.clear_failed')
    await screen.findByText(text, {}, WAIT)
    expect(lastNotice(text)?.report?.status).toBe(500)
  })

  it('pages/chat/SidePanelTabBodies.tsx:332 carries the report of the file read', async () => {
    fileRead.answer = { ok: false, status: 502, text: '', binary: false, truncated: false, redacted: false, lossy: false }
    withClient(<HydratingFileTab path="/repo/t6.ts" onDiskContent={() => {}} />)
    await screen.findByTestId('file-tab-hydration-error', {}, WAIT)
    expect(lastNotice('/repo/t6.ts')?.report?.status).toBe(502)
  })

  const chip = (seed: (d: (a: unknown) => void) => void) => {
    const store = configureStore({ reducer: { chat: chatReducer, dashboard: dashboardReducer, notifications: notificationsReducer } })
    store.dispatch(setActiveSlot('slot-t6'))
    seed(store.dispatch as unknown as (a: unknown) => void)
    return withClient(<Provider store={store}><SubagentProgressBar slot="slot-t6" /></Provider>)
  }

  it('pages/chat/SubagentProgressBar.tsx:463 carries the report of spawnList', async () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    vi.spyOn(api, 'spawnList').mockRejectedValue(gatewayFailure(503, '/api/spawn'))
    chip(d => {
      d(sseSubagentPending({ slot: 'slot-t6', id: 'p0', task: 'parked', approval_id: 'spawn:p0' }))
      d(markSubagentApprovalGone({ id: 'p0', approval_id: 'spawn:p0' }))
    })
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
    expect(screen.getByTestId('subagent-liveness-error')).toBeTruthy()
    expect(lastNotice(i18nT('pages.chat.subagentProgressBar.liveness_check_failed'))?.report?.status).toBe(503)
  })

  it('pages/chat/SubagentProgressBar.tsx:476 carries the report of spawnStopAll', async () => {
    vi.spyOn(api, 'spawnList').mockResolvedValue({ agents: [] })
    vi.spyOn(api, 'spawnStopAll').mockRejectedValue(gatewayFailure(502, '/api/spawn/stop-all'))
    chip(d => { d(sseSubagentSpawn({ slot: 'slot-t6', id: 'r0', task: 'running', agent: 'kirocrew' })) })
    fireEvent.click(await screen.findByTestId('subagent-stop-all', {}, WAIT))
    const text = i18nT('pages.chat.subagentProgressBar.stop_all_failed')
    await screen.findByText(text, {}, WAIT)
    expect(lastNotice(text)?.report?.status).toBe(502)
  })

  const ITEM = (over: Partial<WorkBoardItem>): WorkBoardItem => ({
    schema: 1, item_id: 'it_a', title: 'Ship the fix', acceptance: { kind: 'human_approval' }, state: 'accepted', verdict: 'pass',
    decision: '', round: 1, fails: 0, status: 'done', summary: 'Merged.', artifacts: {}, pr: null,
    last_report_at: '2026-10-30T00:05:00Z', created_at: '2026-10-30T00:00:00Z', closed_at: '2026-10-30T00:10:00Z', decided_at: null,
    orphaned: false, stale: false, acceptance_concrete: true, outstanding: false, terminal: true, alive: 'closed', events: [],
    reason: null, awaits_person: false, ...over,
  } as WorkBoardItem)
  const BOARD = { conductor: { schema: 1, slot_key: 'root-1', goal: 'Fix the login bug.', round: 1, depth: 0, parent_item: null, created_at: '' }, conductor_alive: 'idle', items: [] as WorkBoardItem[], take_over_available: false }
  const SUMMARY = { enabled: false, stale: false, intents: [], constraints: [], generated_at: null, user_turns: null, last_activity: null }
  const panel = (viewing: string, slots: unknown[]) => {
    const store = createTestStore({ dashboard: { slots } } as never)
    return withClient(<Provider store={store}><MemoryRouter><ConductorModeCrewPanel root="root-1" viewing={viewing} active /></MemoryRouter></Provider>)
  }

  it('pages/chat/command-center/ConductorModeCrewPanel.tsx:1077 carries the report of crewWorkers', async () => {
    vi.spyOn(api, 'crewWorkers').mockRejectedValue(gatewayFailure(503, '/api/crew/root-1/workers'))
    vi.spyOn(api, 'crewBoard').mockResolvedValue({ ...BOARD } as never)
    vi.spyOn(api, 'sessionSummary').mockResolvedValue(SUMMARY as never)
    panel('root-1', [])
    const text = i18nT('commandCenter.workers_error')
    await screen.findByText(text, {}, WAIT)
    expect(lastNotice(text)?.report?.status).toBe(503)
  })

  it('pages/chat/command-center/ConductorModeCrewPanel.tsx:1172 carries the report of resumeChatSlot', async () => {
    vi.spyOn(api, 'crewWorkers').mockResolvedValue({ root: 'root-1', workers: [
      { key: 'worker-1', title: 'Worker T6', agent: 'kirocrew-worker', status: 'closed', group: 'done', last_activity: '', created_by: 'root-1' },
    ] } as never)
    vi.spyOn(api, 'crewBoard').mockResolvedValue({ ...BOARD } as never)
    vi.spyOn(api, 'sessionSummary').mockResolvedValue(SUMMARY as never)
    vi.spyOn(api, 'resumeChatSlot').mockRejectedValue(gatewayFailure(502, '/api/chat/slots/dashboard_worker-1/resume'))
    panel('root-1', [{ key: 'root-1', title: 'Main' }])
    fireEvent.click(await screen.findByTestId('conductor-mode-view-list', {}, WAIT))
    const done = screen.queryByRole('button', { name: /Done/ })
    if (done && done.getAttribute('aria-expanded') === 'false') fireEvent.click(done)
    fireEvent.click((await screen.findByText('Worker T6', {}, WAIT)).closest('button') as HTMLElement)
    const text = i18nT('commandCenter.worker_reopen_failed')
    await screen.findByText(text, {}, WAIT)
    expect(lastNotice(text)?.report?.status).toBe(502)
  })

  it('pages/chat/command-center/ConductorModeCrewPanel.tsx:807 carries the report of resumeChatSlot', async () => {
    const ask = ITEM({ item_id: 'it_q', state: 'open', status: 'question', reason: 'needs_human', terminal: false, alive: 'idle', awaits_person: true, outstanding: true, closed_at: null, ask: { what: 'Pick one', why: '', options: [], pick: '', pick_why: '', written_at: '2026-10-30T00:06:00Z' } } as Partial<WorkBoardItem>)
    vi.spyOn(api, 'crewWorkers').mockResolvedValue({ root: 'root-1', workers: [] } as never)
    vi.spyOn(api, 'crewBoard').mockResolvedValue({ ...BOARD, items: [ask], run: { settled: '', open: 1, accepted: 0, not_done: 0, at_limit: false, patrol_on: true } } as never)
    vi.spyOn(api, 'sessionSummary').mockResolvedValue(SUMMARY as never)
    vi.spyOn(api, 'resumeChatSlot').mockRejectedValue(gatewayFailure(409, '/api/chat/slots/dashboard_root-1/resume'))
    panel('w-1', [{ key: 'w-1', title: 'Worker', crew_root: 'root-1' }])
    fireEvent.click(await screen.findByTestId('conductor-mode-person-ask-open-main', {}, WAIT))
    const text = i18nT('commandCenter.worker_reopen_failed')
    await screen.findByText(text, {}, WAIT)
    expect(lastNotice(text)?.report?.status).toBe(409)
  })
})

describe('T6 notices in Settings', () => {
  /** The app mounts the server sync once; it is what sends a preview switch's write. */
  function Synced() {
    usePreviewFlagServerSync()
    return null
  }
  const previews = (over: Partial<SharedCrewPreviewSetting> | null = {}, synced = false) => {
    vi.spyOn(api, 'sharedCrewCapabilities').mockResolvedValue({ shared_crew_preview: false } as never)
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: false } as never)
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({} as never)
    vi.spyOn(api, 'getDecisionsConsent').mockResolvedValue({ enabled: false, endpoint: '', configured_endpoint: '', permits: false } as never)
    if (over) vi.spyOn(api, 'sharedCrewPreview').mockResolvedValue({ enabled: false, active: false, env_override: false, restart_required: false, ...over })
    return withClient(<MemoryRouter>{synced && <Synced />}<FeaturePreviewsSection /></MemoryRouter>)
  }

  it('pages/settings/FeaturePreviewsSection.tsx:298 carries the report of patchConfig', async () => {
    vi.spyOn(api, 'patchConfig').mockRejectedValue(gatewayFailure(500, '/api/config/kirocrew'))
    previews({}, true)
    fireEvent.click(await screen.findByRole('switch', { name: /Webhooks/i }, WAIT))
    await screen.findByTestId('feature-previews-save-error', {}, WAIT)
    expect(seenNotices().filter(n => n.testId === 'feature-previews-save-error' && n.message).at(-1)?.report?.status).toBe(500)
  })

  it('pages/settings/FeaturePreviewsSection.tsx:339 carries the report of sharedCrewPreview', async () => {
    vi.spyOn(api, 'sharedCrewPreview').mockRejectedValue(gatewayFailure(503, '/api/shared-crew/preview'))
    previews(null)
    await screen.findByTestId('shared-crew-preview-load-error', {}, WAIT)
    expect(lastNotice(i18nT('sharedCrew.preview_load_failed'))?.report?.status).toBe(503)
  })

  it('pages/settings/FeaturePreviewsSection.tsx:340 carries the report of sharedCrewSetPreview', async () => {
    vi.spyOn(api, 'sharedCrewSetPreview').mockRejectedValue(gatewayFailure(502, '/api/shared-crew/preview'))
    previews()
    fireEvent.click(await screen.findByRole('switch', { name: 'Shared Crew' }, WAIT))
    await screen.findByTestId('shared-crew-preview-save-error', {}, WAIT)
    expect(lastNotice(i18nT('sharedCrew.preview_save_failed'))?.report?.status).toBe(502)
  })

  it('pages/settings/FeaturePreviewsSection.tsx:341 carries the report of restartGateway', async () => {
    vi.spyOn(api, 'restartGateway').mockRejectedValue(gatewayFailure(409, '/api/restart'))
    previews({ enabled: true, restart_required: true })
    fireEvent.click(await screen.findByTestId('shared-crew-preview-restart-button', {}, WAIT))
    await screen.findByTestId('shared-crew-preview-restart-error', {}, WAIT)
    expect(lastNotice(i18nT('sharedCrew.preview_restart_failed'))?.report?.status).toBe(409)
  })

  const mcp = () => {
    vi.spyOn(api, 'mcpGatewayFootprint').mockResolvedValue({ using_now_bytes: null, with_sharing_bytes: null, open_chats: 0, stale_chats: [] } as never)
    return withClient(<MemoryRouter><McpManagement /></MemoryRouter>)
  }
  const mcpStatus = (over: Record<string, unknown> = {}) => ({ enabled: false, stub: [] as string[], stub_count: 0, running: false, ping_ok: false, supported: true, ...over })

  it('pages/settings/McpManagement.tsx:1137 carries the report of mcpGatewayEnable', async () => {
    vi.spyOn(api, 'mcpGatewayStatus').mockResolvedValue(mcpStatus({ enabled: true }) as never)
    vi.spyOn(api, 'mcpGatewayServers').mockResolvedValue({ servers: [
      { name: 'alpha-mcp', stub: false, can_stub: false, in_allowlist: false, entry_poolable: false, agents: ['kirocrew'], transport: 'stdio', denylisted: false },
    ] } as never)
    vi.spyOn(api, 'mcpGatewayEnable').mockRejectedValue(gatewayFailure(503, '/api/mcp-gateway/enable'))
    mcp()
    const sharing = await screen.findByRole('switch', { name: i18nT('pages.mcpManagement.share_switch_label') }, WAIT)
    await waitFor(() => expect((sharing as HTMLButtonElement).disabled).toBe(false), WAIT)
    fireEvent.click(sharing)
    const text = i18nT('pages.mcpManagement.sharing_failed')
    await screen.findByText(text, {}, WAIT)
    expect(lastNotice(text)?.report?.status).toBe(503)
  })

  it('pages/settings/McpManagement.tsx:1349 carries the report of mcpGatewayLaunchPreviews', async () => {
    vi.spyOn(api, 'mcpGatewayStatus').mockResolvedValue(mcpStatus() as never)
    vi.spyOn(api, 'mcpGatewayServers').mockResolvedValue({ servers: [
      { name: 'alpha-mcp', stub: false, can_stub: true, in_allowlist: false, entry_poolable: false, agents: ['kirocrew'], transport: 'stdio', denylisted: false },
    ] } as never)
    vi.spyOn(api, 'mcpGatewayLaunchPreviews').mockRejectedValue(gatewayFailure(502, '/api/mcp-gateway/servers/launch'))
    mcp()
    const sharing = await screen.findByRole('switch', { name: i18nT('pages.mcpManagement.share_switch_label') }, WAIT)
    await waitFor(() => expect((sharing as HTMLButtonElement).disabled).toBe(false), WAIT)
    fireEvent.click(sharing)
    await screen.findByRole('dialog', undefined, WAIT)
    const text = i18nT('pages.mcpManagement.enable_all_review_failed_names', { names: 'alpha-mcp' })
    await waitFor(() => expect(lastNotice(text)?.report?.status).toBe(502), WAIT)
  })

  it('pages/settings/SecurityPanelPosture.tsx:242 carries the report of securityPosture', async () => {
    vi.spyOn(api, 'deniedCommands').mockResolvedValue({ builtins: [], user_added: [], effective_count: 0 } as never)
    vi.spyOn(api, 'securityPosture').mockRejectedValue(gatewayFailure(500, '/api/security/posture'))
    renderWithProviders(<PostureSection />)
    const text = i18nT('pages.settings.securityPanel.security_posture_detail_is_temporarily_unavailab')
    await screen.findByText(text, {}, WAIT)
    expect(lastNotice(text)?.report?.status).toBe(500)
  })

  it('pages/settings/SecurityPanelPosture.tsx:282 carries the report of deniedCommands', async () => {
    vi.spyOn(api, 'securityPosture').mockResolvedValue({
      controls: [{ key: 'denied_commands', label: 'Denied commands', unit: 'rules', summary: 'Shell commands refused.', source: 'x.py', count: 137, items: [], unavailable: false }],
      counts: {},
    } as never)
    vi.spyOn(api, 'deniedCommands').mockRejectedValue(gatewayFailure(409, '/api/security/denied-commands'))
    renderWithProviders(<PostureSection />)
    const text = i18nT('pages.settings.postureDisclosure.live_count_unavailable')
    await screen.findByText(text, {}, WAIT)
    expect(lastNotice(text)?.report?.status).toBe(409)
  })

  const slackConfig = (over: Partial<SlackConfigData> = {}) => ({
    connected: false, connect_error: '', configured: false, read_only: false, bot_token_set: false, app_token_set: false,
    bot_token_preview: '', app_token_preview: '', owner_id: '', command: 'kirocrew', allowed_enterprise_ids: [],
    reactions_enabled: true, show_thinking: false, ...over,
  } as SlackConfigData)
  const SLACK_STATUS = {
    features: [], required_scopes: [], required_events: [], required_features: [], feature_changes: {},
    install: { status: 'up_to_date', missing_scopes: [], extra_scopes: [], disabled_features: [], app_id: 'A0123ABCD', team_id: 'T0456EFGH', reason: '' },
    app_manifest_url: 'https://api.slack.com/apps/A0123ABCD/app-manifest',
    app_basic_info_url: 'https://api.slack.com/apps/A0123ABCD/general',
    app_dm_url: 'https://slack.com/app_redirect?app=A0123ABCD&team=T0456EFGH',
  } as SlackManifestStatus
  const wizard = (c: SlackConfigData) => renderWithProviders(<SlackSetupWizard data={c} onSaved={() => {}} describeConnectError={code => `E:${code}`} />)

  it('pages/settings/SlackSetupWizard.tsx:263 carries the report of getSlackManifest', async () => {
    vi.spyOn(api, 'getSlackManifestStatus').mockResolvedValue(SLACK_STATUS)
    vi.spyOn(api, 'getSlackManifest').mockRejectedValue(gatewayFailure(503, '/api/slack/manifest'))
    wizard(slackConfig())
    fireEvent.click(screen.getByRole('button', { name: /I have a workspace/ }))
    fireEvent.change(screen.getByTestId('slack-wizard-alias'), { target: { value: 'jdoe' } })
    const text = i18nT('pages.settings.slackWizard.manifest_unavailable')
    await screen.findByText(text, {}, WAIT)
    expect(lastNotice(text)?.report?.status).toBe(503)
  })

  it('pages/settings/SlackSetupWizard.tsx:395 carries the report of reconnectSlack', async () => {
    vi.spyOn(api, 'getSlackManifestStatus').mockResolvedValue(SLACK_STATUS)
    vi.spyOn(api, 'reconnectSlack').mockRejectedValue(gatewayFailure(502, '/api/slack/reconnect', 'reconnect refused'))
    wizard(slackConfig({ bot_token_set: true, app_token_set: true, owner_id: 'U0123ABCD' }))
    fireEvent.click(await screen.findByTestId('slack-wizard-reconnect', {}, WAIT))
    await waitFor(() => expect(seenNotices().filter(n => n.message).at(-1)?.report?.status).toBe(502), WAIT)
  })

  it('pages/settings/SlackSetupWizard.tsx:399 carries the report of getSlackManifestStatus', async () => {
    vi.spyOn(api, 'getSlackManifestStatus').mockRejectedValue(gatewayFailure(500, '/api/slack/manifest/status'))
    wizard(slackConfig({ bot_token_set: true, app_token_set: true, owner_id: 'U0123ABCD', connected: true }))
    const text = i18nT('pages.settings.slackPanel.slackCode.status_load_failed')
    await screen.findByText(text, {}, WAIT)
    expect(lastNotice(text)?.report?.status).toBe(500)
  })
})

/**
 * One behaviour check per `report=` that PR #49945 added (group T4): each test
 * drives the gateway call behind a notice to fail with its own status and
 * checks that the notice the person sees carries that failure's report.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useRef, type MutableRefObject } from 'react'

import { gatewayFailure, lastNotice, resetSeenNotices } from './noticeReportProbe'
import { createConnectedTestStore, renderWithProviders } from './helpers'
import { i18nT } from '../i18n/t'
import { ApiError } from '../api/apiError'
import { apiTransport } from '../api/apiTransport'
import { crewCapabilitiesApi } from '../api/crewCapabilities'
import type { CronJob } from '../types'
import type { PlaneState } from '../pages/SystemPage'
import AppDetailOwnerCeilings from '../pages/AppDetailOwnerCeilings'
import ChatHistorySearch from '../components/chatHistorySearch/ChatHistorySearch'
import CrewApprovalsEditor from '../components/crew/CrewApprovalsEditor'
import CrewWebhookSection from '../components/CrewWebhookSection'
import KiroAccountModal, { CreditUsage } from '../components/KiroAccountModal'
import McpInfoButton from '../pages/chat/McpInfoButton'
import PortabilityTab from '../pages/overview/PortabilityTab'
import RegistryManager from '../components/RegistryManager'
import ReleasesPanel from '../pages/settings/ReleasesPanel'
import SchedulePage, { JobSecretsPanel } from '../pages/SchedulePage'
import SessionsTab from '../pages/system/SessionsTab'
import { DefaultSessionFolderSetting } from '../pages/settings/DefaultSessionFolderSetting'
import { LimitContinueRow } from '../pages/chat/LimitContinueRow'
import { RemoteCrewPanel } from '../pages/settings/RemoteCrewPanel'
import { SessionsPerCreatorSetting } from '../pages/settings/SessionsPerCreatorSetting'
import { YoloDurationCard } from '../pages/settings/SecurityPanelApprovals'

vi.mock('../components/ErrorNotice', async (importOriginal) => (await import('./noticeReportProbe')).probeErrorNotice(await importOriginal()))

/** Every `api.<name>` is its own mock; one that a test does not set stays pending. */
const mockApi = vi.hoisted(() => {
  const fns = new Map<string, ReturnType<typeof vi.fn>>()
  const api = new Proxy({} as Record<string, ReturnType<typeof vi.fn>>, {
    get(_t, key) {
      if (typeof key !== 'string' || key === 'then') return undefined
      let fn = fns.get(key)
      if (!fn) { fn = vi.fn(() => new Promise(() => {})); fns.set(key, fn) }
      return fn
    },
  })
  return { fns, api }
})
vi.mock('../api/client', async (importOriginal) => ({ ...(await importOriginal<object>()), api: mockApi.api }))

// The default-folder picker draws a native <select> on touch, which the test can drive.
const touch = vi.hoisted(() => ({ on: false }))
vi.mock('../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => touch.on }))

const api = mockApi.api

async function expectReport(text: string | RegExp, status: number, kind: 'notice' | 'menu' = 'notice') {
  await waitFor(() => expect(lastNotice(text, kind)?.report?.status).toBe(status), { timeout: 5_000 })
}

beforeEach(() => {
  // Every `api.<name>` mock is dropped and reset, so no answer a test set reaches the next one.
  vi.resetAllMocks()
  mockApi.fns.clear()
  resetSeenNotices()
  touch.on = false
  localStorage.clear()
  sessionStorage.clear()
})
afterEach(() => {
  vi.restoreAllMocks()
})

const READING = {
  used: 10, limit: 100, overage: 0, bonusCredits: [], stale: false,
  email: 'owner@example.com', accountType: 'SocialGoogle', resets: '2026-11-01',
}

describe('gateway notices carry the failing call\'s report (T4)', () => {
  it('CrewWebhookSection.tsx:115 carries the report of api.webhooks', async () => {
    api.webhooks.mockRejectedValue(gatewayFailure(503, '/api/webhooks'))
    renderWithProviders(<CrewWebhookSection crew={{ name: 'pager', kiro_agent: 'oncall', memory_store: 'default' }} />)
    await screen.findByTestId('crew-webhook-load-error')
    await expectReport(i18nT('components.crewWebhookSection.could_not_load_webhooks'), 503)
  })

  it('KiroAccountModal.tsx:196 carries the report of api.kiroUsage', async () => {
    api.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } })
    api.kasLoginStatus.mockResolvedValue({ authenticated: true, provider: 'Google', identity: 'social' })
    api.kiroUsage.mockRejectedValue(gatewayFailure(502, '/api/usage/kiro'))
    renderWithProviders(<CreditUsage usage={READING} onClose={vi.fn()} />)
    await expectReport(i18nT('components.kiroAccountModal.forecast_unavailable'), 502)
  })

  it('KiroAccountModal.tsx:689 carries the report of api.kasLoginStatus', async () => {
    api.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } })
    api.kasLoginStatus.mockRejectedValue(gatewayFailure(500, '/api/kas-login'))
    renderWithProviders(<CreditUsage usage="signin-required" onClose={vi.fn()} />)
    await expectReport(i18nT('components.kasLogin.sign_in_status_unavailable'), 500)
  })

  it('KiroAccountModal.tsx:801 carries the report of api.kirocrewConfig and of the kiro-usage read', async () => {
    // `config-unreadable`: the config read's own failure.
    api.kirocrewConfig.mockRejectedValue(gatewayFailure(409, '/api/config/kirocrew'))
    renderWithProviders(<CreditUsage usage="config-unreadable" onClose={vi.fn()} />)
    await expectReport(i18nT('components.kiroAccountModal.credit_usage_config_unreadable'), 409)
    cleanup()
    resetSeenNotices()
    // `failed`: the shared `['kiro-usage']` read's failure, read from the cache.
    api.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kiro' } })
    const { queryClient, rerender } = renderWithProviders(<CreditUsage usage="failed" onClose={vi.fn()} />)
    await queryClient.prefetchQuery({ queryKey: ['kiro-usage'], queryFn: () => Promise.reject(gatewayFailure(504, '/api/usage/kiro')) })
    rerender(<CreditUsage usage="failed" onClose={vi.fn()} />)
    await expectReport(i18nT('components.kiroAccountModal.credit_usage_unavailable'), 504)
  })

  it('KiroAccountModal.tsx:961 carries the report of api.kirocrewConfig', async () => {
    api.kirocrewConfig.mockRejectedValue(gatewayFailure(503, '/api/config/kirocrew'))
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={READING} />)
    await screen.findByTestId('kiro-account-sign-in-settings-error', {}, { timeout: 5_000 })
    await expectReport(i18nT('components.kiroAccountModal.sign_out_link_config_unreadable'), 503)
  })

  it('RegistryManager.tsx:270 carries the report of api.updateRegistries', async () => {
    api.listRegistries.mockResolvedValue({ registries: [{ name: 'Team apps', repo: 'team-apps', branch: 'main' }] })
    api.updateRegistries.mockRejectedValue(gatewayFailure(409, '/api/apps/registries'))
    renderWithProviders(<RegistryManager />, { store: createConnectedTestStore() })
    await screen.findByText('Team apps')
    fireEvent.click(await screen.findByText('Add Registry'))
    fireEvent.change(screen.getByPlaceholderText(/app-registry/), { target: { value: 'new-apps' } })
    fireEvent.click(screen.getAllByText('Add Registry').at(-1)!)
    await expectReport('gateway 409', 409)
  })

  it('ChatHistorySearch.tsx:392 carries the report of api.chatHistoryCounts', async () => {
    api.chatHistorySearch.mockResolvedValue({ hits: [], next_before: null, row_layout: 'l1' })
    api.chatHistoryCounts.mockRejectedValue(gatewayFailure(502, '/api/chat/slots/chat-1/history/counts'))
    const { container } = renderWithProviders(<ChatHistorySearch slotKey="chat-1" onClose={vi.fn()} />)
    fireEvent.change(container.querySelector('[data-history-search-field]')!, { target: { value: 'deploy' } })
    await screen.findByTestId('chat-history-counts-error', {}, { timeout: 5_000 })
    await expectReport(i18nT('components.chatHistorySearch.counts_error'), 502)
  })

  it('ChatHistorySearch.tsx:399 carries the report of api.chatHistorySearch', async () => {
    api.chatHistorySearch.mockRejectedValue(gatewayFailure(500, '/api/chat/slots/chat-1/history/search'))
    const { container } = renderWithProviders(<ChatHistorySearch slotKey="chat-1" onClose={vi.fn()} />)
    fireEvent.change(container.querySelector('[data-history-search-field]')!, { target: { value: 'deploy' } })
    await screen.findByTestId('chat-history-search-error', {}, { timeout: 5_000 })
    await expectReport(i18nT('components.chatHistorySearch.error'), 500)
  })

  it('CrewApprovalsEditor.tsx:397 carries the report of crewCapabilitiesApi.get', async () => {
    vi.spyOn(crewCapabilitiesApi, 'get').mockRejectedValue(gatewayFailure(503, '/api/agents/pager/capabilities'))
    renderWithProviders(<CrewApprovalsEditor member="pager" pending={{}} setPending={vi.fn()} preview={null} setPreview={vi.fn()} />)
    await screen.findByTestId('next-approvals-error')
    await expectReport(i18nT('crewApprovalsEditor.load_error'), 503)
  })

  it('AppDetailOwnerCeilings.tsx:142 carries the report of api.setAppOwnerCeiling', async () => {
    api.getAppOwnerCeilings.mockResolvedValue({
      ceilings: [{
        file: 'limits.json', title: 'Limits', state: 'ok', revision: 'r1', values: { region: 'us-east-1' },
        fields: [{ key: 'region', label: 'Region', type: 'text', required: false }],
      }],
    })
    api.setAppOwnerCeiling.mockRejectedValue(gatewayFailure(502, '/api/apps/demo/owner-ceilings/limits.json'))
    renderWithProviders(<AppDetailOwnerCeilings appName="demo" declared={['limits.json']} />)
    const card = await screen.findByTestId('app-owner-ceiling')
    fireEvent.change(within(card).getByRole('textbox'), { target: { value: 'eu-west-1' } })
    fireEvent.click(within(card).getByRole('button', { name: i18nT('pages.appDetailPage.owner_ceilings_save') }))
    await expectReport(i18nT('pages.appDetailPage.owner_ceilings_save_failed', { error: 'gateway 502' }), 502)
  })

  describe('SchedulePage', () => {
    const job = { id: 'a', name: 'Alpha job', schedule: 'every 1d', message: 'm', enabled: true } as CronJob
    beforeEach(() => {
      api.cronFolders.mockResolvedValue([])
      api.chatFolders.mockResolvedValue([])
      api.cronHistoryAll.mockResolvedValue({ runs: [] })
      api.models.mockResolvedValue([])
      api.defaultAgent.mockResolvedValue({ default_agent: 'default', default_template: 'kirocrew' })
      api.channelTargets.mockResolvedValue([])
      api.channelTopics.mockResolvedValue([])
    })

    it('SchedulePage.tsx:770 carries the report of api.agentCatalog', async () => {
      api.crons.mockResolvedValue({ jobs: [job] })
      api.kirocrewAgents.mockRejectedValue(gatewayFailure(503, '/api/agents'))
      api.agentCatalog.mockRejectedValue(gatewayFailure(503, '/api/agents/catalog'))
      renderWithProviders(<SchedulePage />)
      await screen.findByTestId('schedule-roster-error', {}, { timeout: 5_000 })
      await expectReport(i18nT('components.agentSelector.roster_load_failed'), 503)
    })

    it('SchedulePage.tsx:1438 carries the report of api.batchDeleteCron', async () => {
      api.crons.mockResolvedValue({ jobs: [job] })
      api.kirocrewAgents.mockResolvedValue({ agents: [], default_agent: '' })
      api.agentCatalog.mockResolvedValue({ agents: [], default_agent: '' })
      api.batchDeleteCron.mockRejectedValue(gatewayFailure(409, '/api/crons'))
      renderWithProviders(<SchedulePage />)
      await screen.findByText('Alpha job', {}, { timeout: 5_000 })
      fireEvent.click(within(screen.getByText('Alpha job').closest('tr') as HTMLElement).getByRole('checkbox'))
      fireEvent.keyDown(screen.getByLabelText('Actions for the checked jobs'), { key: 'Enter' })
      fireEvent.click(await screen.findByRole('menuitem', { name: /^Delete 1 selected$/ }))
      const input = await screen.findByPlaceholderText('delete')
      fireEvent.change(input, { target: { value: 'delete' } })
      fireEvent.keyDown(input, { key: 'Enter' })
      await screen.findByTestId('schedule-batch-delete-error')
      await expectReport('gateway 409', 409)
    })

    it('SchedulePage.tsx:1627 carries the report of api.cronScript', async () => {
      api.cronScript.mockRejectedValue(gatewayFailure(502, '/api/crons/a/script'))
      const pendingJob = { ...job, script: 'report.py', secret_env_pending: { API_KEY: 'report-key' }, secret_env_pending_ts: 1 } as CronJob
      renderWithProviders(<JobSecretsPanel job={pendingJob} onSaved={vi.fn()} />)
      await expectReport(i18nT('pages.schedulePage.secrets_pending_source_failed'), 502)
    })
  })

  it('LimitContinueRow.tsx:106 carries the report of api.armLimitContinue', async () => {
    api.armLimitContinue.mockRejectedValue(gatewayFailure(500, '/api/chat/slots/chat-1/limit-continue'))
    renderWithProviders(<LimitContinueRow slot="chat-1" resetAt="2026-12-09T12:00:00Z" time="12:00" />)
    fireEvent.click(screen.getByTestId('error-card-limit-continue'))
    await expectReport(i18nT('pages.chat.errorCard.limit_continue_failed'), 500)
  })

  it('McpInfoButton.tsx:99 carries the report of api.kirocrewConfig', async () => {
    api.mcpActive.mockResolvedValue([])
    api.kirocrewConfig.mockRejectedValue(gatewayFailure(503, '/api/config/kirocrew'))
    renderWithProviders(<McpInfoButton />)
    fireEvent.click(screen.getByTitle('Session MCP servers'))
    await expectReport(i18nT('pages.chat.mcpInfoButton.mode_load_failed'), 503)
  })

  it('McpInfoButton.tsx:102 carries the report of api.mcpActive', async () => {
    api.mcpActive.mockRejectedValue(gatewayFailure(502, '/api/mcp/active'))
    api.kirocrewConfig.mockResolvedValue({ agent: { tool_search: true } })
    renderWithProviders(<McpInfoButton />)
    fireEvent.click(screen.getByTitle('Session MCP servers'))
    await expectReport(i18nT('pages.chat.mcpInfoButton.load_failed'), 502)
  })

  it('PortabilityTab.tsx:829 carries the report of the /api/portability/preview request', async () => {
    vi.spyOn(apiTransport, 'request').mockImplementation(async (input: string) => {
      if (input === '/api/portability/preview') throw gatewayFailure(500, '/api/portability/preview')
      return new Promise<Response>(() => {})
    })
    const { container } = renderWithProviders(<PortabilityTab />)
    const input = container.querySelector('#portability-import-file') as HTMLInputElement
    Object.defineProperty(input, 'files', { value: [new File(['zip'], 'backup.zip', { type: 'application/zip' })] })
    fireEvent.change(input)
    await screen.findByTestId('portability-preview-error')
    await expectReport(i18nT('pages.overview.portabilityTab.network_error_during_preview'), 500)
  })

  describe('DefaultSessionFolderSetting', () => {
    beforeEach(() => {
      api.dashboardConfig.mockResolvedValue({ default_session_folder: '' })
      api.kirocrewConfig.mockResolvedValue({ dashboard: { folder_sort: 'custom' } })
    })

    it('DefaultSessionFolderSetting.tsx:103 carries the report of api.chatFolders', async () => {
      api.chatFolders.mockRejectedValue(gatewayFailure(503, '/api/chat/folders'))
      renderWithProviders(<DefaultSessionFolderSetting />)
      await expectReport(i18nT('pages.settings.chatPanel.default_session_folder_load_failed'), 503)
    })

    it('DefaultSessionFolderSetting.tsx:116 carries the report of api.updateDashboardConfig', async () => {
      touch.on = true
      api.chatFolders.mockResolvedValue([{ id: 'work', name: 'Work', order: 0 }])
      api.updateDashboardConfig.mockRejectedValue(gatewayFailure(409, '/api/dashboard/config'))
      renderWithProviders(<DefaultSessionFolderSetting />)
      const select = await screen.findByRole('combobox', { name: i18nT('pages.settings.chatPanel.default_session_folder') }) as HTMLSelectElement
      await waitFor(() => expect(select).not.toBeDisabled())
      await waitFor(() => expect(Array.from(select.options).map(o => o.value)).toContain('work'))
      fireEvent.change(select, { target: { value: 'work' } })
      await expectReport(i18nT('pages.settings.chatPanel.default_session_folder_save_failed'), 409)
    })
  })

  it('ReleasesPanel.tsx:285 carries the report of api.releases', async () => {
    api.releases.mockRejectedValue(gatewayFailure(500, '/api/releases'))
    renderWithProviders(<ReleasesPanel />)
    await expectReport(i18nT('pages.settings.releases.load_failed'), 500)
  })

  describe('RemoteCrewPanel', () => {
    const MANUAL_INSTANCE = {
      id: 'm1', name: 'dev-box-1', connection_method: 'ssh' as const, ssm_target: '', ssh_host: 'dev-box-1',
      aws_profile: '', aws_region: '', ssm_run_as: '', remote_port: 5476, local_port: 0, ttl: '20h',
      remote_bin: '', was_connected: false, status: { instance_id: 'm1', state: 'disconnected' as const },
    }
    const AWS_EC2_ROW = {
      id: 'aws_ec2', kind: 'aws_ec2', label: 'AWS EC2 in your own account', posix_only: true,
      steps: [{ key: 'preflight', label: 'Check your AWS setup' }, { key: 'connect', label: 'Connect' }],
    }
    const SSM_DENIED = 'An error occurred (AccessDeniedException) when calling the StartSession operation'
    /** A connect the gateway refused with a code the panel turns into a plain sentence. */
    const deniedConnect = (status: number) => gatewayFailure(status, '/api/instances/m1/connect', SSM_DENIED,
      JSON.stringify({ error: SSM_DENIED, error_code: 'ssm_start_session_denied', code: 'instance_connect_failed' }))
    beforeEach(() => {
      api.cloudLaunches.mockResolvedValue({ jobs: [] })
      api.cloudProvisioners.mockResolvedValue({ provisioners: [AWS_EC2_ROW] })
      api.cloudIdentity.mockResolvedValue({ identity: null, suggested_target: null, discovery: 'read' })
    })
    const connectedRow = () => api.listInstances.mockResolvedValue({ active: true, warm_set_cap: 5, instances: [MANUAL_INSTANCE] })

    it('RemoteCrewPanel.tsx:1283 carries the report of api.patchConfig', async () => {
      api.listInstances.mockRejectedValue(new ApiError(403, 'instances feature is disabled', JSON.stringify({ error: 'instances feature is disabled', code: 'instances_disabled' })))
      api.patchConfig.mockRejectedValue(gatewayFailure(409, '/api/config/kirocrew'))
      renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })
      fireEvent.click(await screen.findByRole('button', { name: /Enable remote crew management/i }))
      await expectReport('gateway 409', 409)
    })

    it('RemoteCrewPanel.tsx:1306 carries the report of api.connectInstance', async () => {
      const u = userEvent.setup()
      // A plain failure: the report rides on the message itself.
      connectedRow()
      api.connectInstance.mockRejectedValue(gatewayFailure(503, '/api/instances/m1/connect'))
      renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })
      await u.click(await screen.findByRole('button', { name: /^Connect$/i }))
      await expectReport(i18nT('pages.settings.instancesPanel.connect_failed', { id: 'm1', error: 'gateway 503' }), 503)
      cleanup()
      resetSeenNotices()
      // A coded failure: the plain sentence stands in for the raw text, and the report comes with it.
      connectedRow()
      api.connectInstance.mockRejectedValue(deniedConnect(502))
      renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })
      await u.click(await screen.findByRole('button', { name: /^Connect$/i }))
      await screen.findByTestId('remote-crew-raw-error')
      await expectReport(/^Connect to m1 failed: /, 502)
    })

    it('RemoteCrewPanel.tsx:1368 carries the report of api.connectInstance into the setup form', async () => {
      const u = userEvent.setup()
      connectedRow()
      api.connectInstance.mockRejectedValue(deniedConnect(504))
      renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })
      await u.click(await screen.findByRole('button', { name: /^Connect$/i }))
      await screen.findByTestId('remote-crew-raw-error')
      // From here on, only the setup form's notice can render this message: the
      // panel's own notice steps aside while Add Crew is open.
      resetSeenNotices()
      fireEvent.click(await screen.findByRole('button', { name: 'Add Crew' }))
      fireEvent.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
      await expectReport(/^Connect to m1 failed: /, 504)
    })
  })

  describe('YoloDurationCard', () => {
    it('SecurityPanelApprovals.tsx:128 carries the report of api.kirocrewConfig', async () => {
      api.kirocrewConfig.mockRejectedValue(gatewayFailure(503, '/api/config/kirocrew'))
      renderWithProviders(<YoloDurationCard />)
      await expectReport(i18nT('pages.settings.securityPanel.yolo_duration_load_failed'), 503)
    })

    it('SecurityPanelApprovals.tsx:131 carries the report of api.patchConfig', async () => {
      api.kirocrewConfig.mockResolvedValue({ agent: { yolo_duration: '6h' } })
      api.patchConfig.mockRejectedValue(gatewayFailure(500, '/api/config/kirocrew'))
      renderWithProviders(<YoloDurationCard />)
      fireEvent.click(await screen.findByRole('radio', { name: i18nT('pages.settings.securityPanel.yolo_duration_1h') }))
      await expectReport(i18nT('pages.settings.securityPanel.failed_to_save_yolo_duration'), 500)
    })
  })

  it('SessionsPerCreatorSetting.tsx:108 carries the report of api.patchConfig', async () => {
    api.kirocrewConfig.mockResolvedValue({ session: {} })
    api.patchConfig.mockRejectedValue(gatewayFailure(409, '/api/config/kirocrew'))
    renderWithProviders(<SessionsPerCreatorSetting />)
    const field = await screen.findByRole('spinbutton', { name: 'Sessions per creator' }) as HTMLInputElement
    await waitFor(() => expect(field).not.toBeDisabled())
    fireEvent.change(field, { target: { value: '7' } })
    fireEvent.blur(field)
    await expectReport(i18nT('pages.settings.chatPanel.failed_to_save_sessions_per_creator'), 409)
  })

  describe('SessionsTab', () => {
    const PAYLOAD = {
      sessions: [{
        key: 'dashboard:chat-1-1', title: 'Live session', slot_key: 'chat-1-1', untitled: false,
        agent: 'kirocrew', channel: 'dashboard', pid: 4242, owns_runtime: true, prompts: 3,
        rss_mb: 512, peak_mb: 600, cpu_cores: 0.4, procs: 2, mcp: 1, uptime_s: 300,
        shared: false, credits: 1, turns: 2,
      }],
      tasks: [],
      totals: { rss_mb: 512, host_mb: 16000, procs: 2, sessions: 1, tasks: 0 },
      history: [],
    }
    function Mounted() {
      const planeStateRef = useRef<PlaneState>({}) as MutableRefObject<PlaneState>
      return <SessionsTab planeStateRef={planeStateRef} />
    }

    it('SessionsTab.tsx:420 carries the report of api.sessionsMemory', async () => {
      api.sessionsMemory.mockResolvedValueOnce(PAYLOAD).mockRejectedValue(gatewayFailure(502, '/api/sessions/memory'))
      const { queryClient } = renderWithProviders(<Mounted />, { route: '/developer?tab=system' })
      await screen.findByText('Live session')
      await act(async () => { await queryClient.refetchQueries({ queryKey: ['sessionsMemory'] }) })
      await screen.findByTestId('sessions-stale')
      await expectReport(i18nT('pages.sessionsTab.could_not_refresh'), 502)
    })

    it('SessionsTab.tsx:516 carries the report of api.sessionsMemory', async () => {
      api.sessionsMemory.mockRejectedValue(gatewayFailure(503, '/api/sessions/memory'))
      renderWithProviders(<Mounted />, { route: '/developer?tab=system' })
      await screen.findByTestId('sessions-error', {}, { timeout: 5_000 })
      await expectReport(i18nT('pages.sessionsTab.could_not_read_sessions_hint'), 503)
    })
  })
})

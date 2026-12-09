/**
 * Group T5 of the gatewayNoticeReports behaviour checks: each `it` drives one
 * notice's gateway failure through the real component and checks the notice the
 * person sees carries that failure's report (the status picked per site, so a
 * report from another call would show). See noticeReportProbe.ts.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { defaultScheduler, notifyManager } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import { __resetErrorJournalForTests } from '../utils/errorReport'
import { renderWithProviders } from './helpers'
import { gatewayFailure, lastNotice, resetSeenNotices, seenNotices } from './noticeReportProbe'
import { probe, status } from './KiroPrerequisiteGateTestUtils'

import { DataHomeOwnerStatusNotice } from '../components/DataHomeOwnerNotice'
import KiroPrerequisiteGate from '../components/KiroPrerequisiteGate'
import RemoteUpdateControl from '../components/RemoteUpdateControl'
import GlobalChatSearchDialog from '../components/globalChatSearch/GlobalChatSearchDialog'
import { closeGlobalChatSearch, openGlobalChatSearch } from '../components/globalChatSearch/globalChatSearchStore'
import { Routes, Route } from 'react-router-dom'
import RemoteArtifactDetailPage from '../pages/RemoteArtifactDetailPage'
import { SILENT_LOAD_GRACE_MS } from '../hooks/useSilentLoadWatch'
import FolderCleanupPanel from '../pages/chat-sidebar/FolderCleanupPanel'
import SessionColorPicker from '../pages/chat/SessionColorPicker'
import SideChat from '../pages/chat/SideChat'
import { DiscordPanel } from '../pages/settings/DiscordPanel'
import { InstancesPanel } from '../pages/settings/InstancesPanel'
import { RemoteCrewPanel } from '../pages/settings/RemoteCrewPanel'
import { BodyFieldsSection } from '../pages/settings/SecurityPanelBodyFields'
import { SkillsPanel } from '../pages/settings/SkillsPanel'
import { SlackSharedAccess } from '../pages/settings/SlackSharedAccess'
import { MetricsCard, MetricsErrorNotice, useMetricsReadout } from '../shell/topbar/metricsReadout'
import dashboardReducer from '../store/dashboardSlice'
import chatReducer from '../store/chatSlice'
import type { ChatFolder, ChatSlot } from '../types'
import { ApiError } from '../api/apiError'
import { createConnectedTestStore, createTestStore } from './helpers'
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { within } from '@testing-library/react'
import CrewEditorModal from '../components/crew/CrewEditorModal'
import { useCrewEditor } from '../components/crew/useCrewEditor'
import type { KiroCrewAgent } from '../components/AgentSelector'
import { crewCapabilitiesApi, crewWorkerKitApi, type CapabilityView } from '../api/crewCapabilities'

vi.mock('../components/ErrorNotice', async (importOriginal) =>
  (await import('./noticeReportProbe')).probeErrorNotice(await importOriginal()))
vi.mock('../providers/adapters/acp', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../providers/adapters/acp')>()),
  clearCachedModels: vi.fn(),
  rereadModelsAfterSwitch: vi.fn(),
}))

/** Every api member a test here stubs, spied on the real client object. */
type ApiName = keyof typeof api
const stub = (name: ApiName) => vi.spyOn(api, name as never) as unknown as ReturnType<typeof vi.fn>

beforeEach(() => {
  // `stub()` spies take their answer inside a test; reset every mock so no answer reaches the next one.
  vi.resetAllMocks()
  resetSeenNotices()
  __resetErrorJournalForTests()
})

describe('gateway notices carry their failure report (T5)', () => {
  it('components/DataHomeOwnerNotice.tsx:78 carries the report of status', async () => {
    stub('status').mockRejectedValue(gatewayFailure(503, '/api/status'))
    renderWithProviders(<DataHomeOwnerStatusNotice />)
    await screen.findByTestId('settings-data-home-owner-check-failed')
    expect(lastNotice(i18nT('components.dataHomeOwnerNotice.check_failed'))?.report?.status).toBe(503)
  })

  describe('KiroPrerequisiteGate', () => {
    const render = () => renderWithProviders(<KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>)
    afterEach(() => { notifyManager.setScheduler(defaultScheduler) })

    it('components/KiroPrerequisiteGate.tsx:999 carries the report of acpBackends', async () => {
      stub('kiroPrerequisite').mockResolvedValue(status())
      stub('kirocrewConfig').mockResolvedValue({ agent: { acp_backend: 'claude' } })
      stub('acpBackends').mockRejectedValue(gatewayFailure(502, '/api/acp-backends'))
      render()
      await screen.findByTestId('other-agents-probe-error')
      expect(lastNotice(i18nT('components.kiroPrerequisiteGate.other_agents_unavailable'))?.report?.status).toBe(502)
    })

    const markerFails = async (status_: number) => {
      notifyManager.setScheduler(queueMicrotask)
      stub('kiroPrerequisite').mockResolvedValue(status())
      stub('kirocrewConfig').mockResolvedValue({ agent: { acp_backend: 'claude' } })
      stub('acpBackends').mockResolvedValue({ backends: [probe()] })
      stub('acpBackendRecheck').mockRejectedValue(gatewayFailure(status_, '/api/acp-backends/claude/recheck'))
      render()
      await screen.findByTestId('kiro-gate-marker-write-error-region')
    }

    it('components/KiroPrerequisiteGate.tsx:1170 carries the report of acpBackendRecheck', async () => {
      await markerFails(500)
      expect(lastNotice(i18nT('components.kiroPrerequisiteGate.setup_marker_retry_body'))?.report?.status).toBe(500)
    })

    it('components/KiroPrerequisiteGate.tsx:1492 carries the report of acpBackendRecheck', async () => {
      await markerFails(409)
      expect(lastNotice(i18nT('components.kiroPrerequisiteGate.setup_marker_retry_body'))?.report?.status).toBe(409)
    })

    it('components/KiroPrerequisiteGate.tsx:1672 carries the report of kirocrewConfig', async () => {
      stub('kiroPrerequisite').mockResolvedValue(status())
      stub('kirocrewConfig').mockRejectedValue(gatewayFailure(504, '/api/config'))
      stub('acpBackends').mockResolvedValue({ backends: [probe()] })
      render()
      await screen.findByTestId('kiro-gate-config-error')
      expect(lastNotice(i18nT('components.kiroPrerequisiteGate.could_not_check_coding_agent'))?.report?.status).toBe(504)
    })
  })

  it('components/RemoteUpdateControl.tsx:180 carries the report of remoteUpdateStatus', async () => {
    stub('instancesVersions').mockResolvedValue({ instances: [] })
    // Line 180 is the notice beside a cached job (here a running one): the job
    // reads once, then its re-read fails.
    const read = stub('remoteUpdateStatus').mockResolvedValue({
      job: {
        state: 'running', phase: 'updating', started_at: 1, finished_at: null, elapsed_secs: 0, error: '',
        version_before: '0.9.0', version_after: '',
      },
    })
    const { queryClient } = renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    await waitFor(() => expect(read).toHaveBeenCalled())
    read.mockRejectedValue(gatewayFailure(503, '/api/instances/old/update'))
    await act(() => queryClient.refetchQueries({ queryKey: ['instances', 'update-job', 'old'] }))
    const text = i18nT('components.remoteUpdate.status_read_failed', { name: 'Old box', error: 'gateway 503' })
    await waitFor(() => expect(lastNotice(text)).toBeDefined())
    expect(lastNotice(text)?.report?.status).toBe(503)
  })

  describe('GlobalChatSearchDialog', () => {
    afterEach(() => { act(() => closeGlobalChatSearch()) })
    const openAndType = async () => {
      renderWithProviders(<GlobalChatSearchDialog />, { route: '/settings' })
      act(() => openGlobalChatSearch())
      const input = await screen.findByRole('textbox', { name: i18nT('components.globalChatSearch.title') })
      fireEvent.change(input, { target: { value: 'retry budget' } })
      return input
    }

    it('components/globalChatSearch/GlobalChatSearchDialog.tsx:260 carries the report of sessionsSearchMessages', async () => {
      stub('sessionsSearchMessages').mockRejectedValue(gatewayFailure(502, '/api/sessions/search'))
      await openAndType()
      await screen.findByTestId('global-chat-search-error')
      expect(lastNotice(i18nT('components.globalChatSearch.error'))?.report?.status).toBe(502)
    })

    it('components/globalChatSearch/GlobalChatSearchDialog.tsx:272 carries the report of resumeChatSlot', async () => {
      stub('sessionsSearchMessages').mockResolvedValue({
        results: [{
          key: 'chat-1-abc', title: 'Retry budget', agent: 'research', modified: 1_700_000_000, hit_count: 1,
          hits: [{ index: 4, role: 'user', ts: '2026-11-01T10:00:00Z', mid: 'm-4', snippet: 'where is the retry budget' }],
        }],
      })
      stub('resumeChatSlot').mockRejectedValue(gatewayFailure(409, '/api/chat/slots/chat-1-abc/resume'))
      const input = await openAndType()
      await screen.findAllByRole('option')
      fireEvent.keyDown(input, { key: 'Enter' })
      await screen.findByTestId('global-chat-search-open-error')
      expect(lastNotice(i18nT('components.globalChatSearch.open_failed'))?.report?.status).toBe(409)
    })
  })

  it('components/crew/CrewEditorNextDialog.tsx:951 carries the report of crewCapabilitiesApi.save', async () => {
    // The editor as the Bots page mounts it: the real controller hook behind the modal.
    function Host() {
      const [editing, setEditing] = useState('')
      const agentsQ = useQuery({ queryKey: ['kirocrew-agents'], queryFn: () => api.kirocrewAgents(), enabled: !!editing })
      const ctl = useCrewEditor({
        editingName: editing,
        agents: (agentsQ.data?.agents || []) as KiroCrewAgent[],
        agentsLoaded: agentsQ.data !== undefined || agentsQ.isError,
        defaultAgent: agentsQ.data?.default_agent || '',
        refetchAgents: () => {},
        onClose: () => setEditing(''),
        onDeleted: () => {},
        leave: (perform: () => void | Promise<void>) => { void perform() },
      })
      return <><button onClick={() => setEditing('oncall')}>edit</button><CrewEditorModal ctl={ctl} /></>
    }
    stub('kirocrewAgents').mockResolvedValue({
      agents: [{ name: 'oncall', kiro_agent: 'oncall-agent', workspace: 'oncall', memory_store: 'oncall-mem' }], default_agent: 'oncall',
    })
    stub('agentsInstalled').mockResolvedValue([{ name: 'oncall-agent' }])
    stub('workspaces').mockResolvedValue({ workspaces: [{ name: 'oncall' }] })
    stub('kirocrewConfig').mockResolvedValue({ memory_stores: { 'oncall-mem': { memory_version: 2, owner_member: 'oncall' } } })
    stub('agentResolvedModel').mockResolvedValue({ model: '', pinned: false, kiro_agent: 'oncall-agent' })
    stub('crons').mockResolvedValue({ jobs: [] })
    stub('webhooks').mockResolvedValue({ tokens: [], switch_on: true })
    stub('models').mockResolvedValue([])
    stub('members').mockResolvedValue({ members: [{ name: 'oncall', slug: 'oncall-x1' }] })
    stub('memberSoul').mockResolvedValue({ soul: '', voice: false, max_chars: 4000 })
    const view = {
      schema_version: 1, member: 'oncall', mode: 'mate', revision: 'rev-1',
      template: { name: 'c0ffee12', source: 'builtin', scope: 'mate', available: true },
      rows: [], connections: [], skills: [], parent_changes: [],
      runtime: { status: 'applied', saved_revision: 'rev-1', sessions: [] },
      worker: { rows: [{
        section: 'mcpServers', id: 'github', label: 'github', state: 'local', present: true, value: true,
        managed: false, shared_reference: false, remove: { section: 'mcpServers', id: 'github' },
      }] },
    } as unknown as CapabilityView
    vi.spyOn(crewCapabilitiesApi, 'get').mockResolvedValue(view)
    vi.spyOn(crewCapabilitiesApi, 'preview').mockResolvedValue({ ...view, preview_token: 'tok-1', impact: [] } as never)
    vi.spyOn(crewCapabilitiesApi, 'save').mockRejectedValue(gatewayFailure(503, '/api/crew/oncall/capabilities'))
    vi.spyOn(crewWorkerKitApi, 'get').mockResolvedValue({ member: 'oncall', revision: 'r1' } as never)
    renderWithProviders(<Host />)
    fireEvent.click(screen.getByRole('button', { name: 'edit' }))
    const dialog = await screen.findByTestId('crew-editor-next-dialog')
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    const added = await within(dialog).findByTestId('next-band-added')
    fireEvent.click(within(added).getByTestId('next-band-remove-mcpServers-github'))
    const ask = await screen.findByRole('dialog', { name: 'Remove “github”?' })
    fireEvent.click(within(ask).getByRole('button', { name: 'Remove' }))
    const notice = await screen.findByTestId('next-builtfrom-remove-error')
    expect(notice).toBeInTheDocument()
    expect(seenNotices().filter(n => n.testId === 'next-builtfrom-remove-error').at(-1)?.report?.status).toBe(503)
  })

  it('pages/RemoteArtifactDetailPage.tsx:569 carries the report of sandboxDocUrl', async () => {
    const mint = stub('sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/test/tok' })
    stub('remoteArtifactDetail').mockResolvedValue({
      external_id: 'ext-silent', title: 'Silent HTML', owner: 'someone', visibility: 'SHARED', content_type: 'text/html',
      current_version: 1, content: '<p>hello</p>', view_url: 'https://remote.example.com/a/ext-silent',
    })
    stub('remoteArtifactComments').mockResolvedValue({ comments: [] })
    renderWithProviders(
      <Routes><Route path="/artifacts/remote/:provider/:externalId" element={<RemoteArtifactDetailPage />} /></Routes>,
      { route: '/artifacts/remote/companion/ext-silent' },
    )
    // A silent load offers "Show artifact"; its re-mint fails over the mounted frame.
    const show = await screen.findByRole('button', { name: new RegExp(i18nT('components.artifactBody.show_artifact'), 'i') }, { timeout: SILENT_LOAD_GRACE_MS + 2000 })
    mint.mockRejectedValueOnce(gatewayFailure(502, '/api/sandbox-doc'))
    fireEvent.click(show)
    await screen.findByTestId('remote-artifact-silent-mint-error')
    const seen = lastNotice(i18nT('components.artifactBody.could_not_render'))
    expect(seen?.testId).toBe('remote-artifact-silent-mint-error')
    expect(seen?.report?.status).toBe(502)
  }, SILENT_LOAD_GRACE_MS + 8000)

  describe('FolderCleanupPanel', () => {
    const FOLDERS = [{ id: 'a', name: 'oss', parent_id: null }] as unknown as ChatFolder[]
    const mount = (props: Partial<Parameters<typeof FolderCleanupPanel>[0]> = {}) => {
      const store = createTestStore({
        dashboard: { ...dashboardReducer(undefined, { type: '@@init' }), slots: (props.slots ?? []) as ChatSlot[] },
        chat: { ...chatReducer(undefined, { type: '@@init' }), activeSlot: null },
      })
      renderWithProviders(<FolderCleanupPanel folders={FOLDERS} onClose={vi.fn()} {...props} />, { store })
    }

    it('pages/chat-sidebar/FolderCleanupPanel.tsx:218 carries the report of chatSlotClosePreview', async () => {
      stub('chatSlotClosePreview').mockRejectedValue(gatewayFailure(503, '/api/chat/slots/cond/close-preview'))
      stub('cleanupChatFolders').mockResolvedValue({ ids: ['a'], archived: {} })
      mount({
        root: FOLDERS[0],
        slots: [
          { key: 'cond', title: 'Conductor', running: false, folder_id: 'a', crew_mode_root: true },
          { key: 'w1', title: 'W1', running: false, crew_root: 'cond' },
        ] as never,
      })
      await screen.findByTestId('folder-cleanup-workers-error')
      expect(lastNotice(i18nT('pages.chatSidebar.worker_count_failed'))?.report?.status).toBe(503)
    })

    it('pages/chat-sidebar/FolderCleanupPanel.tsx:240 carries the report of cleanupChatFolders', async () => {
      stub('cleanupChatFolders').mockRejectedValue(gatewayFailure(502, '/api/chat/folders/cleanup'))
      mount()
      await screen.findByTestId('folder-cleanup-preview-error')
      expect(lastNotice(i18nT('pages.chatSidebar.failed_to_load_preview'))?.report?.status).toBe(502)
    })

    it('pages/chat-sidebar/FolderCleanupPanel.tsx:266 carries the report of cleanupChatFolders', async () => {
      stub('cleanupChatFolders').mockImplementation(async (opts: { dryRun?: boolean }) => {
        if (opts.dryRun) return { ids: ['a'], archived: {} }
        throw gatewayFailure(409, '/api/chat/folders/cleanup', 'cleanup refused')
      })
      mount()
      fireEvent.click(await screen.findByTestId('folder-cleanup-confirm'))
      await waitFor(() => expect(lastNotice('cleanup refused')).toBeDefined())
      expect(lastNotice('cleanup refused')?.report?.status).toBe(409)
    })
  })

  it('pages/chat/SessionColorPicker.tsx:82 carries the report of setSlotColor', async () => {
    stub('setSlotColor').mockRejectedValue(gatewayFailure(500, '/api/chat/slots/slot-1/color'))
    renderWithProviders(<SessionColorPicker slotKey="slot-1" colorIndex={1} />)
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.chat.sessionColorPicker.session_color') }))
    fireEvent.click(await screen.findByRole('radio', { name: i18nT('pages.chat.sessionColorPicker.no_color') }))
    const text = i18nT('pages.chat.sessionColorPicker.save_failed')
    await waitFor(() => expect(lastNotice(text)).toBeDefined())
    expect(lastNotice(text)?.report?.status).toBe(500)
  })

  describe('SideChat', () => {
    const tools = { read_only_tools: true, claude_adapter_outdated: false, config_unavailable: false }
    beforeEach(() => {
      stub('sideOpen').mockResolvedValue({ ok: true, open: true, messages: 0, last_run_id: '', created_at: '' })
      stub('sideTurn').mockResolvedValue({ ok: true, run_id: 'r9', messages: 1 })
      stub('sideClose').mockResolvedValue({ ok: true, was_open: true })
    })

    it('pages/chat/SideChat.tsx:1112 carries the report of sideState', async () => {
      stub('sideTools').mockResolvedValue(tools)
      stub('sideState').mockRejectedValue(gatewayFailure(503, '/api/chat/side/state'))
      renderWithProviders(<SideChat slot="t5-restore" />, { store: createConnectedTestStore() })
      await screen.findByTestId('side-chat-restore-failed')
      await screen.findByRole('note')
      expect(lastNotice(i18nT('pages.chat.sideChat.restore_failed'))?.report?.status).toBe(503)
    })

    it('pages/chat/SideChat.tsx:1274 carries the report of sideTools', async () => {
      // The restore read fails too, with another status, so a report taken from it would show.
      stub('sideState').mockRejectedValue(gatewayFailure(503, '/api/chat/side/state'))
      stub('sideTools').mockRejectedValue(gatewayFailure(500, '/api/chat/side/tools'))
      renderWithProviders(<SideChat slot="t5-tools" />, { store: createConnectedTestStore() })
      await screen.findByTestId('side-chat-tools-unknown')
      expect(lastNotice(i18nT('pages.chat.sideChat.context_only_tools_unknown'))?.report?.status).toBe(500)
    })
  })

  it('pages/settings/BotChannelPanel.tsx:617 carries the report of getDiscordConfig', async () => {
    stub('getDiscordConfig').mockRejectedValue(gatewayFailure(502, '/api/discord/config'))
    renderWithProviders(<DiscordPanel />)
    const text = i18nT('pages.settings.botChannelPanel.cannot_load_channel_config', { channel: 'Discord' })
    await waitFor(() => expect(lastNotice(text)).toBeDefined())
    expect(lastNotice(text)?.report?.status).toBe(502)
  })

  describe('InstancesPanel', () => {
    it('pages/settings/InstancesPanel.tsx:418 carries the report of patchConfig', async () => {
      stub('listInstances').mockRejectedValue(new ApiError(403, 'instances feature is disabled', JSON.stringify({ error: 'instances feature is disabled', code: 'instances_disabled' })))
      stub('patchConfig').mockRejectedValue(gatewayFailure(500, '/api/config', 'config write failed'))
      renderWithProviders(<InstancesPanel />)
      fireEvent.click(await screen.findByRole('button', { name: /Enable remote crew management/i }))
      await waitFor(() => expect(lastNotice('config write failed')).toBeDefined())
      expect(lastNotice('config write failed')?.report?.status).toBe(500)
    })

    it('pages/settings/InstancesPanel.tsx:464 carries the report of connectInstance', async () => {
      stub('listInstances').mockResolvedValue({
        active: true, warm_set_cap: 5,
        instances: [{
          id: 'i1', name: 'box', ssh_host: 'box', remote_port: 7777, local_port: 7801, ttl: '20h', connection_method: 'ssh',
          ssm_target: '', aws_profile: '', aws_region: '', ssm_run_as: '', remote_bin: '', was_connected: false,
          status: { state: 'disconnected' },
        }],
      })
      stub('connectInstance').mockRejectedValue(gatewayFailure(502, '/api/instances/i1/connect', 'tunnel refused'))
      renderWithProviders(<InstancesPanel />)
      fireEvent.click(await screen.findByRole('button', { name: /^Connect$/i }))
      await waitFor(() => expect(lastNotice('tunnel refused')).toBeDefined())
      expect(lastNotice('tunnel refused')?.report?.status).toBe(502)
    })
  })

  it('pages/settings/RemoteCrewPanelSetupCards.tsx:440 carries the report of cloudIdentity', async () => {
    stub('listInstances').mockResolvedValue({ active: true, warm_set_cap: 5, instances: [] })
    stub('cloudLaunches').mockResolvedValue({ jobs: [] })
    stub('cloudProvisioners').mockResolvedValue({
      provisioners: [{
        id: 'aws_ec2', kind: 'aws_ec2', label: 'AWS EC2 in your own account', posix_only: true,
        steps: [{ key: 'preflight', label: 'Check your AWS setup' }, { key: 'provision', label: 'Create the instance' }],
      }],
    })
    stub('cloudPreflight').mockResolvedValue({
      reachable: true, account: '1234•••7890', arn: 'arn:aws:iam::x:user/dev', ec2_reachable: true,
      cloudformation_reachable: true, ssm_reachable: true, session_manager_plugin: true, note: '', detail: '',
    })
    stub('cloudIdentity').mockRejectedValue(gatewayFailure(504, '/api/cloud/identity'))
    renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })
    fireEvent.click(await screen.findByRole('button', { name: 'Add Crew' }))
    fireEvent.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
    const text = i18nT('pages.settings.remoteCrewPanel.identity_lookup_failed')
    await waitFor(() => expect(lastNotice(text)).toBeDefined())
    expect(lastNotice(text)?.report?.status).toBe(504)
  })

  describe('SecurityPanelBodyFields', () => {
    it('pages/settings/SecurityPanelBodyFields.tsx:92 carries the report of mcpBodyFields', async () => {
      stub('mcpBodyFields').mockRejectedValue(gatewayFailure(502, '/api/security/mcp-body-fields'))
      renderWithProviders(<BodyFieldsSection />)
      await screen.findByTestId('body-fields-read-failed', {}, { timeout: 4000 })
      expect(lastNotice(i18nT('pages.settings.securityPanel.bodyFields.load_failed'))?.report?.status).toBe(502)
    })

    it('pages/settings/SecurityPanelBodyFields.tsx:100 carries the report of allowMcpBodyField', async () => {
      stub('mcpBodyFields').mockResolvedValue({
        defaults: [], owner: [], refused: [{ server: 'gh', tool: 'create_issue', field: 'body', refused_at: '2026-12-01T10:00:00Z' }],
      })
      stub('allowMcpBodyField').mockRejectedValue(gatewayFailure(409, '/api/security/mcp-body-fields'))
      renderWithProviders(<BodyFieldsSection />)
      fireEvent.click(await screen.findByTestId('body-fields-allow'))
      const text = i18nT('pages.settings.securityPanel.bodyFields.write_failed')
      await waitFor(() => expect(lastNotice(text)).toBeDefined())
      expect(lastNotice(text)?.report?.status).toBe(409)
    })
  })

  describe('SkillsPanel', () => {
    it('pages/settings/SkillsPanel.tsx:148 carries the report of kirocrewConfig', async () => {
      stub('kirocrewConfig').mockRejectedValue(gatewayFailure(503, '/api/config'))
      renderWithProviders(<SkillsPanel />)
      const text = i18nT('pages.settings.skillsPanel.config_load_failed')
      await waitFor(() => expect(lastNotice(text)).toBeDefined())
      expect(lastNotice(text)?.report?.status).toBe(503)
    })

    it('pages/settings/SkillsPanel.tsx:183 carries the report of patchConfig', async () => {
      stub('kirocrewConfig').mockResolvedValue({ skills: { extra_paths: [] } })
      stub('patchConfig').mockRejectedValue(gatewayFailure(500, '/api/config'))
      renderWithProviders(<SkillsPanel />)
      const field = await screen.findByRole('textbox', { name: new RegExp(i18nT('pages.settings.skillsPanel.extra_skill_paths')) })
      await waitFor(() => expect(field).toBeEnabled())
      fireEvent.change(field, { target: { value: '/srv/skills' } })
      fireEvent.blur(field)
      const text = i18nT('pages.settings.skillsPanel.failed_to_save_extra_skill_paths')
      await waitFor(() => expect(lastNotice(text)).toBeDefined())
      expect(lastNotice(text)?.report?.status).toBe(500)
    })

    it('pages/settings/SkillsPanel.tsx:193 carries the report of patchConfig', async () => {
      stub('kirocrewConfig').mockResolvedValue({ skills: { auto_create_from_sessions: false } })
      stub('patchConfig').mockRejectedValue(gatewayFailure(409, '/api/config'))
      renderWithProviders(<SkillsPanel />)
      const toggle = await screen.findByRole('switch', { name: new RegExp(i18nT('pages.settings.skillsPanel.auto_generate_skills_from_sessions')) })
      await waitFor(() => expect(toggle).toBeEnabled())
      fireEvent.click(toggle)
      const text = i18nT('pages.settings.skillsPanel.failed_to_save_skills_setting')
      await waitFor(() => expect(lastNotice(text)).toBeDefined())
      expect(lastNotice(text)?.report?.status).toBe(409)
    })
  })

  it('pages/settings/SlackSharedAccess.tsx:279 carries the report of getSlackSharedAccess', async () => {
    stub('getSlackSharedAccess').mockRejectedValue(gatewayFailure(502, '/api/slack/shared-access'))
    renderWithProviders(<SlackSharedAccess />)
    const text = i18nT('pages.settings.slackSharedAccess.load_failed')
    await waitFor(() => expect(lastNotice(text)).toBeDefined())
    expect(lastNotice(text)?.report?.status).toBe(502)
  })

  describe('metricsReadout', () => {
    // The real hook, with the two surfaces that show its read failure.
    function Readout() {
      const m = useMetricsReadout(false, false, 0)
      return (
        <>
          <button ref={m.metricsBtnRef} onClick={m.toggleMetricsPopover}>metrics</button>
          <MetricsErrorNotice metrics={m} />
          <MetricsCard metrics={m} />
        </>
      )
    }
    beforeEach(() => { localStorage.setItem('mc-topbar-metrics', '1') })
    afterEach(() => { localStorage.removeItem('mc-topbar-metrics') })

    it('shell/topbar/metricsReadout.tsx:374 carries the report of system', async () => {
      stub('system').mockRejectedValue(gatewayFailure(503, '/api/system'))
      renderWithProviders(<Readout />)
      const text = i18nT('app.metrics_unavailable')
      await waitFor(() => expect(lastNotice(text)).toBeDefined())
      expect(lastNotice(text)?.report?.status).toBe(503)
    })

    it('shell/topbar/metricsReadout.tsx:480 carries the report of system', async () => {
      stub('system').mockRejectedValue(gatewayFailure(500, '/api/system'))
      renderWithProviders(<Readout />)
      await waitFor(() => expect(lastNotice(i18nT('app.metrics_unavailable'))).toBeDefined())
      fireEvent.click(screen.getByRole('button', { name: 'metrics' }))
      const text = i18nT('app.metrics_card_fetch_failed')
      await waitFor(() => expect(lastNotice(text)).toBeDefined())
      expect(lastNotice(text)?.report?.status).toBe(500)
    })
  })
})

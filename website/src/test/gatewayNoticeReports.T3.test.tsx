/**
 * Behaviour checks for the gateway-failure notices in group T3 of #49945: each
 * site's api call is made to fail with a known status, and the notice the person
 * sees must carry that failure's report (`noticeReportProbe`). One case per site,
 * named by the `report=` line it covers.
 *
 * The api client is replaced by a proxy: a method a case answers returns that
 * answer, and every other method stays pending, so no read reaches the network
 * and no unrelated read fails beside the one under test.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, useQueryClient } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { createTestStore, renderWithProviders } from './helpers'
import { gatewayFailure, lastNotice, resetSeenNotices } from './noticeReportProbe'
import { i18nT } from '../i18n/t'
import { useAppDispatch } from '../store'
import type { ChatFolder, CronJob } from '../types'
import type { SidebarScope } from '../pages/chat-sidebar/scope'

vi.mock('../components/ErrorNotice', async (importOriginal) => (await import('./noticeReportProbe')).probeErrorNotice(await importOriginal()))

const answers = vi.hoisted(() => new Map<string, (...args: unknown[]) => unknown>())
vi.mock('../api/client', async (importOriginal) => {
  const real = await importOriginal<typeof import('../api/client')>()
  const api = new Proxy({} as Record<string, unknown>, {
    get: (_t, p) => (typeof p === 'string' && answers.has(p) ? answers.get(p) : () => new Promise(() => {})),
  })
  return { ...real, api }
})

import CrewWakeSection from '../components/CrewWakeSection'
import { renderFolderModal } from '../pages/chat-sidebar/folderModal'
import JobForm from '../components/JobForm'
import ProjectSkillsPlatformHint from '../components/ProjectSkillsPlatformHint'
import { ContextUsageControl } from '../components/chat-input/ContextShelf'
import { useAutoCompactThreshold } from '../components/chat-input/autoCompact'
import CrewApprovalCards from '../components/crew/CrewApprovalCards'
import AppDetailAgentTools from '../pages/AppDetailAgentTools'
import DecisionVerdictThumbs from '../pages/chat/DecisionVerdictThumbs'
import InitialPromptSubmenu from '../pages/chat/InitialPromptSubmenu'
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from '../components/ui/dropdown-menu'
import McpUnreadableFilesNotice from '../pages/overview/McpUnreadableFilesNotice'
import { DecisionsCard } from '../pages/settings/DecisionsCard'
import { consentOf } from './decisionsCardTestUtils'
import { DefaultMcpGrantsSection } from '../pages/settings/DefaultMcpGrantsSection'
import { PostureSection } from '../pages/settings/SecurityPanelPosture'
import { PrivacyPanel } from '../pages/settings/PrivacyPanel'
import { SessionControlSection } from '../pages/settings/SessionControlSection'
import { WhatsAppPanel } from '../pages/settings/WhatsAppPanel'
import LeakedRuntimesCard from '../pages/system/LeakedRuntimesCard'

/** `name` answers with `value`. */
const ok = (name: string, value: unknown) => answers.set(name, () => Promise.resolve(value))
/** `name` fails as the gateway would, with `status` on `endpoint`. */
const fail = (name: string, status: number, endpoint: string) =>
  answers.set(name, () => Promise.reject(gatewayFailure(status, endpoint)))

/** Waits for the notice whose message contains `text`, then returns its report's status. */
async function reportStatus(text: string, kind: 'notice' | 'menu' = 'notice') {
  await waitFor(() => expect(lastNotice(text, kind)).toBeDefined(), { timeout: 3000 })
  return lastNotice(text, kind)?.report?.status
}

beforeEach(() => {
  answers.clear()
  resetSeenNotices()
})

describe('gateway notices in group T3 carry their failure\'s report', () => {
  it('components/CrewWakeSection.tsx:321 carries the report of api.crons', async () => {
    fail('crons', 503, '/api/crons')
    renderWithProviders(<CrewWakeSection crew="Scout" memberId="scout" isDefaultCrew={false} />)
    await screen.findByTestId('crew-wake-load-error')
    expect(await reportStatus(i18nT('components.crewWakeSection.could_not_load_this_crew_s_schedules_so_what_wak'))).toBe(503)
  })

  describe('folder settings (renderFolderModal)', () => {
    const WORK = { id: 'f1', name: 'Work', order: 0, icon: '📁', project_dir: '/work/repo' } as ChatFolder
    function openSettings(qc: QueryClient, shellPatch: Record<string, unknown> = {}) {
      const shell = {
        createFolderMutation: { mutateAsync: vi.fn() }, updateFolderMutation: { mutateAsync: vi.fn() },
        defaultAgent: '', flatView: false, folders: [WORK], installedAgents: [], refetchTags: vi.fn(),
        setFlatView: vi.fn(), setFolderModal: vi.fn(), tagsData: [], tagsQueryFailed: false, ...shellPatch,
      } as unknown as SidebarScope
      render(<QueryClientProvider client={qc}>{renderFolderModal(shell, { mode: 'edit', folderId: 'f1' })}</QueryClientProvider>)
    }
    const newClient = () => new QueryClient({ defaultOptions: { queries: { retry: false } } })

    it('components/FolderConfigModal.tsx:650 carries the report of api.previewChatFolderIcon', async () => {
      fail('previewChatFolderIcon', 502, '/api/chat/folders/f1/icon/preview')
      openSettings(newClient())
      fireEvent.click(screen.getByTestId('folder-config-icon-regenerate'))
      await screen.findByTestId('folder-config-icon-generate-error')
      expect(await reportStatus(i18nT('components.folderConfigModal.icon_generate_failed'))).toBe(502)
    })

    it('components/FolderConfigModal.tsx:707 carries the report of the chat-tags read', async () => {
      const qc = newClient()
      await qc.prefetchQuery({ queryKey: ['chat-tags'], queryFn: () => Promise.reject(gatewayFailure(500, '/api/chat/tags')) })
      openSettings(qc, { tagsData: undefined, tagsQueryFailed: true })
      await screen.findByTestId('folder-config-tags-error')
      expect(await reportStatus(i18nT('components.folderConfigModal.tags_error_hint'))).toBe(500)
    })

    it('components/FolderConfigModal.tsx:908 carries the report of api.agentCatalog', async () => {
      fail('agentCatalog', 504, '/api/agents/catalog')
      openSettings(newClient())
      await screen.findByTestId('folder-config-agents-error', {}, { timeout: 3000 })
      expect(await reportStatus(i18nT('components.agentSelector.roster_load_failed'))).toBe(504)
    })

    it('components/FolderConfigModal.tsx:982 carries the report of api.listInstances', async () => {
      fail('listInstances', 409, '/api/instances')
      openSettings(newClient())
      await screen.findByTestId('folder-config-destination-error')
      expect(await reportStatus(i18nT('components.folderConfigModal.default_destination_load_failed'))).toBe(409)
    })
  })

  describe('JobForm', () => {
    const job = (overrides: Partial<CronJob> = {}) =>
      ({ id: 'j1', name: 'brief', message: 'Write the brief.', schedule: '', enabled: true, every_secs: 3600, ...overrides }) as CronJob

    it('components/JobForm.tsx:1078 carries the report of api.crons (zones)', async () => {
      fail('crons', 502, '/api/crons')
      renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={job({ every_secs: undefined, cron_expr: '0 9 * * 1' })} />)
      expect(await reportStatus(i18nT('components.jobForm.timezone_default_unavailable'))).toBe(502)
    })

    it('components/JobForm.tsx:1205 carries the report of api.chatFolders', async () => {
      fail('chatFolders', 503, '/api/chat/folders')
      renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} />)
      expect(await reportStatus(i18nT('components.jobForm.chat_folder_list_unavailable'))).toBe(503)
    })

    it('components/JobForm.tsx:1349 carries the report of api.updateCron', async () => {
      fail('updateCron', 500, '/api/crons/j1')
      renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={job()} />)
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
      expect(await reportStatus(i18nT('components.jobForm.failed_to_save'))).toBe(500)
    })
  })

  it('components/ProjectSkillsPlatformHint.tsx:40 carries the report of api.skillTrust', async () => {
    fail('skillTrust', 500, '/api/skills/-/trust')
    renderWithProviders(<ProjectSkillsPlatformHint />)
    await screen.findByTestId('project-skills-platform-hint-error')
    expect(await reportStatus(i18nT('components.projectSkillsPlatformHint.load_failed'))).toBe(500)
  })

  describe('context usage popover', () => {
    function Host() {
      const dispatch = useAppDispatch()
      const queryClient = useQueryClient()
      const autoCompactThreshold = useAutoCompactThreshold({ activeSlot: 'slot-a', ctxPopoverOpen: true, queryClient, dispatch })
      return (
        <ContextUsageControl contextPct={42} shelfCompact={false} cacheSlot="slot-a" ctxPopoverOpen
          setCtxPopoverOpen={() => {}} autoCompactThreshold={autoCompactThreshold} />
      )
    }

    it('components/chat-input/ContextShelf.tsx:256 carries the report of api.sessionCrewLogProjections', async () => {
      fail('sessionCrewLogProjections', 502, '/api/sessions/slot-a/crew-log/projections')
      renderWithProviders(<Host />)
      await screen.findByTestId('cache-hit-rate-load-error')
      expect(await reportStatus(i18nT('components.chatInput.cache_hit_rate_load_failed'))).toBe(502)
    })

    it('components/chat-input/ContextShelf.tsx:392 carries the report of api.chatSlotAutocompact', async () => {
      fail('chatSlotAutocompact', 503, '/api/chat/slots/slot-a/autocompact')
      renderWithProviders(<Host />)
      await screen.findByTestId('auto-compact-load-error')
      expect(await reportStatus(i18nT('components.chatInput.auto_compact_load_failed'))).toBe(503)
    })
  })

  it('components/crew/CrewApprovalCards.tsx:112 carries the report of api.crewWorkers', async () => {
    fail('crewWorkers', 500, '/api/crew/root/workers')
    const slots = [{
      key: 'w1', title: 'Worker B', crew_root: 'root', pending_approval: true,
      pending_approval_info: { request_id: 'rid-1', tool: 'Shell', tool_input: 'ls' },
    }]
    renderWithProviders(<CrewApprovalCards root="root" />, { store: createTestStore({ dashboard: { slots } } as never) })
    await screen.findByTestId('crew-approval-workers-error', {}, { timeout: 3000 })
    expect(await reportStatus(i18nT('commandCenter.workers_error'))).toBe(500)
  })

  it('pages/AppDetailAgentTools.tsx:100 carries the report of api.revokeAgentTools', async () => {
    fail('revokeAgentTools', 502, '/api/apps/tunes/enable')
    const NOTE = { name: 'tunes_note', description: 'Post one note.', entry: 'tunes_note@aaaaaaaaaaaa' }
    renderWithProviders(<AppDetailAgentTools appName="tunes" enabled grant={{ approved: [NOTE], staged: [] }} />)
    fireEvent.click(screen.getByRole('switch', { name: 'tunes_note' }))
    expect(await reportStatus(i18nT('pages.appDetailPage.agent_tool_change_failed', { tool: 'tunes_note', error: 'gateway 502' }))).toBe(502)
  })

  it('pages/chat/DecisionVerdictThumbs.tsx:103 carries the report of api.sendDecisionsFeedback', async () => {
    fail('sendDecisionsFeedback', 503, '/api/decisions/feedback')
    renderWithProviders(<DecisionVerdictThumbs turnId="t3-turn" side="jev" label="Rate" rightLabel="Right" wrongLabel="Wrong" />)
    fireEvent.click(screen.getByTestId('decision-strip-right-jev'))
    expect(await reportStatus(i18nT('pages.chat.decisionStrip.feedback_failed'))).toBe(503)
  })

  describe('initial prompt submenu', () => {
    const SLOT = { key: 'chat-1-100', agent: 'default', project: '/work/repo' }
    async function openSubmenu() {
      renderWithProviders(
        <DropdownMenu open>
          <DropdownMenuTrigger>menu</DropdownMenuTrigger>
          <DropdownMenuContent><InitialPromptSubmenu slotKey={SLOT.key} /></DropdownMenuContent>
        </DropdownMenu>,
        { store: createTestStore({ dashboard: { slots: [SLOT] } } as never) },
      )
      fireEvent.keyDown(await screen.findByTestId('initial-prompt-trigger'), { key: 'ArrowRight' })
    }

    it('pages/chat/InitialPromptSubmenu.tsx:163 carries the report of api.chatSlotDetail', async () => {
      fail('chatSlotDetail', 500, '/api/chat/slots/chat-1-100')
      await openSubmenu()
      await screen.findByTestId('initial-prompt-load-error')
      expect(await reportStatus(i18nT('pages.chat.initialPrompt.load_failed_detail'))).toBe(500)
    })

    it('pages/chat/InitialPromptSubmenu.tsx:188 carries the report of api.chatSlotDetail', async () => {
      fail('chatSlotDetail', 502, '/api/chat/slots/chat-1-100')
      await openSubmenu()
      expect(await reportStatus(i18nT('pages.chat.initialPrompt.load_failed_detail'), 'menu')).toBe(502)
    })
  })

  it('pages/overview/McpUnreadableFilesNotice.tsx:43 carries the report of api.mcpUnreadableFiles', async () => {
    fail('mcpUnreadableFiles', 503, '/api/mcp/unreadable')
    renderWithProviders(<McpUnreadableFilesNotice listReadAt={1} />)
    await screen.findByTestId('mcp-unreadable-files-error')
    expect(await reportStatus(i18nT('pages.overview.mcpTab.unreadable_files_failed'))).toBe(503)
  })

  describe('DecisionsCard', () => {
    const answerReads = () => {
      ok('dashboardConfig', { decisions_enabled: true })
      ok('kirocrewConfig', { decisions: { bucket: 100 } })
      ok('getDecisionsConsent', consentOf(false))
      answers.set('getDecisionsProvider', () => Promise.reject(Object.assign(new Error('not found'), { status: 404 })))
    }
    const mount = () => render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter><DecisionsCard /></MemoryRouter>
      </QueryClientProvider>,
    )

    it('pages/settings/DecisionsCard.tsx:675 carries the report of api.kirocrewConfig', async () => {
      answerReads()
      fail('kirocrewConfig', 503, '/api/config/kirocrew')
      mount()
      expect(await reportStatus(i18nT('pages.developer.featurePreviewsTab.decisions_config_unavailable'))).toBe(503)
    })

    it('pages/settings/DecisionsCard.tsx:696 carries the report of api.saveDecisionsConsent', async () => {
      answerReads()
      fail('saveDecisionsConsent', 502, '/api/decisions/consent')
      mount()
      const decisions = () => screen.getByRole('switch', { name: 'Decisions' })
      await waitFor(() => expect(decisions().getAttribute('aria-disabled')).not.toBe('true'))
      decisions().click()
      await screen.findByTestId('decisions-save-error')
      expect(await reportStatus(i18nT('pages.developer.featurePreviewsTab.decisions_save_failed'))).toBe(502)
    })
  })

  describe('DefaultMcpGrantsSection', () => {
    const OFF = { name: 'kirocrew', mcpServers: { 'kirocrew-core': { command: 'kirocrew' } }, tools: ['@kirocrew-core'] }

    it('pages/settings/DefaultMcpGrantsSection.tsx:139 carries the report of api.agentDetail', async () => {
      fail('agentDetail', 503, '/api/agents/detail/kirocrew')
      ok('kirocrewConfig', { agent: { session_control: true } })
      renderWithProviders(<DefaultMcpGrantsSection />)
      expect(await reportStatus(i18nT('pages.settings.defaultMcpGrantsSection.failed_to_load'))).toBe(503)
    })

    it('pages/settings/DefaultMcpGrantsSection.tsx:166 carries the report of api.kirocrewConfig', async () => {
      ok('agentDetail', OFF)
      fail('kirocrewConfig', 502, '/api/config/kirocrew')
      renderWithProviders(<DefaultMcpGrantsSection />)
      expect(await reportStatus(i18nT('pages.settings.defaultMcpGrantsSection.failed_to_load_session_control'))).toBe(502)
    })

    it('pages/settings/DefaultMcpGrantsSection.tsx:207 carries the report of api.defaultMcpSetAdd', async () => {
      ok('agentDetail', OFF)
      ok('kirocrewConfig', { agent: { session_control: true } })
      fail('defaultMcpSetAdd', 500, '/api/agents/detail/kirocrew/mcp-additions')
      renderWithProviders(<DefaultMcpGrantsSection />)
      const add = await screen.findByRole('button', { name: /Add to default agent/i })
      await waitFor(() => expect(add).not.toBeDisabled())
      fireEvent.click(add)
      expect(await reportStatus(i18nT('pages.settings.defaultMcpGrantsSection.failed_add', { reason: 'gateway 500' }))).toBe(500)
    })
  })

  it('pages/settings/PostureDisclosure.tsx:251 carries the report of api.deniedCommands', async () => {
    ok('securityPosture', {
      controls: [{ key: 'denied_commands', label: 'Denied commands', unit: 'rules', summary: 'Shell commands refused.', source: 'x.py', count: 137, items: [], unavailable: false }],
    })
    fail('deniedCommands', 502, '/api/security/denied-commands')
    renderWithProviders(<PostureSection />)
    expect(await reportStatus(i18nT('pages.settings.postureDisclosure.live_count_unavailable'))).toBe(502)
  })

  describe('PrivacyPanel', () => {
    const COLLECTION = { enabled: false, env_pinned: false, env_var: 'KIROCREW_TELEMETRY', overlay_override: false, otlp_configured: false, metrics_dir: '/m' }

    it('pages/settings/PrivacyPanel.tsx:173 carries the report of api.collectionStatus', async () => {
      fail('collectionStatus', 503, '/api/telemetry/collection')
      renderWithProviders(<PrivacyPanel />)
      expect(await reportStatus(i18nT('pages.settings.privacyPanel.recordMetricsStatusUnavailable'))).toBe(503)
    })

    it('pages/settings/PrivacyPanel.tsx:188 carries the report of api.patchConfig', async () => {
      ok('collectionStatus', COLLECTION)
      fail('patchConfig', 500, '/api/config/kirocrew')
      renderWithProviders(<PrivacyPanel />)
      const toggle = await screen.findByRole('switch', { name: 'Record metrics' })
      await waitFor(() => expect(toggle.getAttribute('aria-disabled')).not.toBe('true'))
      fireEvent.click(toggle)
      expect(await reportStatus(i18nT('pages.settings.privacyPanel.recordMetricsSaveFailed'))).toBe(500)
    })
  })

  it('pages/settings/SessionControlSection.tsx:48 carries the report of api.kirocrewConfig', async () => {
    fail('kirocrewConfig', 503, '/api/config/kirocrew')
    renderWithProviders(<SessionControlSection />)
    expect(await reportStatus(i18nT('pages.settings.sessionControlSection.failed_to_load'))).toBe(503)
  })

  describe('WhatsAppPanel', () => {
    const CONFIG = {
      configured: true, connected: true, connect_error: '', read_only: false, enabled: true, dm_policy: 'self',
      allowed_wa_ids: [], groups: [], session_folder: '', state: 'connected',
    }

    it('pages/settings/WhatsAppPanel.tsx:674 carries the report of api.getWhatsAppConfig', async () => {
      fail('getWhatsAppConfig', 503, '/api/whatsapp/config')
      renderWithProviders(<WhatsAppPanel />)
      expect(await reportStatus(i18nT('pages.settings.whatsAppPanel.status_unavailable'))).toBe(503)
    })

    it('pages/settings/WhatsAppPanel.tsx:1009 carries the report of api.getWhatsAppGroups', async () => {
      ok('getWhatsAppConfig', CONFIG)
      ok('whatsAppQrStatus', { state: 'connected', qr_data_url: null, detail: '' })
      fail('getWhatsAppGroups', 502, '/api/whatsapp/groups')
      renderWithProviders(<WhatsAppPanel />)
      await screen.findByTestId('whatsapp-groups-error', {}, { timeout: 3000 })
      expect(await reportStatus(i18nT('pages.settings.whatsAppPanel.groups_unavailable'))).toBe(502)
    })
  })

  it('pages/system/LeakedRuntimesCard.tsx:60 carries the report of api.leakedRuntimes', async () => {
    fail('leakedRuntimes', 503, '/api/system/leaked-runtimes')
    renderWithProviders(<LeakedRuntimesCard />)
    await screen.findByTestId('leaked-runtimes-load-error')
    expect(await reportStatus(i18nT('pages.servicesTab.leaked_load_failed'))).toBe(503)
  })
})

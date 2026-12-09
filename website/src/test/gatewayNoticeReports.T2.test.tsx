/**
 * Group T2 of the gateway-notice report checks: each `report=` the dashboard
 * passes to a notice that shows a gateway failure carries THAT failure's report.
 * Every case makes the call behind the notice fail with its own status, waits
 * for the notice the person sees, and reads the report the notice rendered with.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

vi.mock('../components/ErrorNotice', async (importOriginal) =>
  (await import('./noticeReportProbe')).probeErrorNotice(await importOriginal()))

import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { createElement } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { api } from '../api/client'
import type { RootState } from '../store'
import { i18nT } from '../i18n/t'
import { createTestStore, renderWithProviders } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { gatewayFailure, lastNotice, resetSeenNotices, type SeenNotice } from './noticeReportProbe'
import ApprovalModePicker from '../components/ApprovalModePicker'
import CommandPalette from '../components/CommandPalette'
import IssuePanel from '../components/IssuePanel'
import { ProjectAwsProfileSection } from '../components/ProjectAwsProfile'
import WorkspacePicker from '../components/WorkspacePicker'
import ChatHistoryPreview from '../components/chatHistorySearch/ChatHistoryPreview'
import LinkPreviewLayer from '../linkPreview/LinkPreviewLayer'
import { ChatHeaderMenu } from '../pages/chat/ChatHeaderMenu'
import CollapsibleToolGroup from '../pages/chat/CollapsibleToolGroup'
import McpShareRefusedNotice from '../pages/overview/McpShareRefusedNotice'
import { ChatRuntimeSharingHarnessRows } from '../pages/settings/ChatRuntimeSharingHarnessRows'
import { ComputerUseSetupStatus } from '../pages/settings/ComputerUseSetupStatus'
import { ServerDetailsBody } from '../pages/settings/McpManagementLaunchReview'
import { PeopleAdvanced } from '../pages/settings/PeopleAdvanced'
import { GovernancePolicyViewer } from '../pages/settings/SecurityPanelGovernance'
import { WeixinPanel } from '../pages/settings/WeixinPanel'
import { grants, setupDoc } from './computerUseSetupFixtures'
import { CHAINED, seed } from './slackCodePanelFixtures'
import type { McpManagedServer } from '../pages/settings/mcpManagementModel'

const LONG = { timeout: 5000 }

/** Waits until the notice whose message contains `text` rendered with a report of `status`. */
async function expectReport(text: string | RegExp, status: number, kind: SeenNotice['kind'] = 'notice') {
  await waitFor(() => expect(lastNotice(text, kind)?.report?.status).toBe(status), LONG)
}

beforeEach(() => {
  resetSeenNotices()
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('ApprovalModePicker', () => {
  const POLICY = () => i18nT('components.approvalModePicker.mode_disabled_by_policy')
  const FAILED = () => i18nT('components.approvalModePicker.approve_for_me_failed')

  beforeEach(() => {
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(null as never)
    vi.spyOn(api, 'yoloAck').mockResolvedValue({ acknowledged: false } as never)
  })

  async function pickApproveForMe() {
    render(
      <Provider store={createTestStore()}>
        <MemoryRouter>
          <ApprovalModePicker mode="normal" slotKey="dashboard:1" approveForMe={false} />
        </MemoryRouter>
      </Provider>,
    )
    fireEvent.keyDown(screen.getByLabelText('Approval mode: Normal'), { key: 'Enter' })
    const row = (await screen.findAllByRole('menuitem')).find(i => (i.textContent || '').startsWith('Approve for me'))!
    fireEvent.click(row)
  }

  function policyRefusal(status: number) {
    vi.spyOn(api, 'chatSlotApproveForMe').mockRejectedValue(
      gatewayFailure(status, '/api/chat/slot/approve-for-me', 'denied', JSON.stringify({ code: 'mode_disabled_by_policy' })),
    )
  }

  it('ApprovalModePicker.tsx:496 carries the report of chatSlotApproveForMe', async () => {
    policyRefusal(403)
    await pickApproveForMe()
    await expectReport(POLICY(), 403)
  })

  it('ApprovalModePicker.tsx:502 carries the report of chatSlotApproveForMe', async () => {
    policyRefusal(451)
    await pickApproveForMe()
    await expectReport(POLICY(), 451, 'menu')
  })

  it('ApprovalModePicker.tsx:513 carries the report of chatSlotApproveForMe', async () => {
    vi.spyOn(api, 'chatSlotApproveForMe').mockRejectedValue(gatewayFailure(500, '/api/chat/slot/approve-for-me'))
    await pickApproveForMe()
    await expectReport(FAILED(), 500)
  })

  it('ApprovalModePicker.tsx:519 carries the report of chatSlotApproveForMe', async () => {
    vi.spyOn(api, 'chatSlotApproveForMe').mockRejectedValue(gatewayFailure(502, '/api/chat/slot/approve-for-me'))
    await pickApproveForMe()
    await expectReport(FAILED(), 502, 'menu')
  })

  // A policy refusal of a plain mode pick goes through `changeApprovalMode`,
  // whose rejected payload carries the report.
  it('ApprovalModePicker.tsx:496 carries the report of chatMode on a plain mode pick', async () => {
    vi.spyOn(api, 'chatMode').mockRejectedValue(
      gatewayFailure(403, '/api/chat/mode', 'denied', JSON.stringify({ code: 'mode_disabled_by_policy' })),
    )
    render(
      <Provider store={createTestStore()}>
        <MemoryRouter>
          <ApprovalModePicker mode="normal" slotKey="dashboard:1" />
        </MemoryRouter>
      </Provider>,
    )
    fireEvent.keyDown(screen.getByLabelText('Approval mode: Normal'), { key: 'Enter' })
    fireEvent.click((await screen.findAllByRole('menuitem')).find(i => (i.textContent || '').includes('Reads'))!)
    await waitFor(() => expect(lastNotice(POLICY())).toBeDefined(), LONG)
    expect(lastNotice(POLICY())?.report?.status).toBe(403)
  })
})

describe('CommandPalette', () => {
  it('CommandPalette.tsx:543 carries the report of sessionsSearch', async () => {
    vi.spyOn(api, 'sessionsSearch').mockRejectedValue(gatewayFailure(503, '/api/sessions/search'))
    renderWithProviders(<CommandPalette open onClose={vi.fn()} />)
    fireEvent.change(await screen.findByRole('textbox', { name: 'Search everywhere' }), { target: { value: 'sess' } })
    await screen.findByText('Sessions')
    act(() => { fireEvent.keyDown(window, { key: 'Tab' }) })
    await expectReport(i18nT('components.commandPalette.search_failed'), 503)
  })
})

describe('IssuePanel', () => {
  const ghLink = { url: 'https://github.com/acme/widgets/issues/9', provider: 'github', number: 9, repo: 'widgets', kind: 'issue' } as const
  const jiraLink = { url: 'https://jira.example/browse/PROJ-1', provider: 'jira', number: 1, repo: 'PROJ', kind: 'issue' } as const
  const issue = {
    provider: 'github', url: ghLink.url, number: 9, title: 'Crash on empty label list', description: 'x',
    state: 'open', stateReason: '', author: 'octocat', createdAt: '2026-07-20T09:00:00Z', updatedAt: '2026-07-28T09:00:00Z',
    closedAt: '', closedBy: '', labels: [], assignees: [], milestone: null, commentCount: 0, locked: false,
    reactions: null, comments: [], linkedChanges: [], partialSections: [],
  }

  function renderPanel(link: typeof ghLink | typeof jiraLink) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <IssuePanel issues={[link] as never} selectedUrl={link.url} onSelect={vi.fn()} onAddToChat={vi.fn()} />
      </QueryClientProvider>,
    )
  }

  it('IssuePanel.tsx:514 carries the report of fetchIssueSource', async () => {
    const message = JSON.stringify({ error: 'gh: not logged in', code: 'provider_error', loginCommand: 'gh auth login' })
    vi.spyOn(api, 'fetchIssueSource').mockRejectedValue(gatewayFailure(401, '/api/source/issue', message))
    renderPanel(ghLink)
    await expectReport(i18nT('components.issuePanel.kiro_crew_uses_your_local_provider_cli_to_load_i'), 401)
  })

  it('IssuePanel.tsx:563 carries the report of fetchIssueSource', async () => {
    vi.spyOn(api, 'fetchIssueSource').mockRejectedValue(
      gatewayFailure(424, '/api/source/issue', 'no jira credentials', JSON.stringify({ code: 'jira_no_credentials' })),
    )
    renderPanel(jiraLink)
    await expectReport(i18nT('components.issuePanel.jira_no_credentials'), 424)
  })

  it('IssuePanel.tsx:589 carries the report of fetchIssueSource', async () => {
    const fetchIssue = vi.spyOn(api, 'fetchIssueSource').mockResolvedValue(issue as never)
    renderPanel(ghLink)
    await screen.findByText('Crash on empty label list')
    fetchIssue.mockRejectedValue(gatewayFailure(504, '/api/source/issue'))
    fireEvent.click(screen.getByRole('button', { name: 'Refresh issue' }))
    await expectReport(i18nT('components.pullRequestPanel.could_not_refresh_showing_cached'), 504)
  })
})

describe('ProjectAwsProfile', () => {
  it('ProjectAwsProfile.tsx:286 carries the report of setProjectAwsProfile', async () => {
    const PROJECT = '/home/me/src/billing'
    vi.spyOn(api, 'projectAwsProfile').mockResolvedValue({ path: PROJECT, profile: null, boundDir: null, profiles: ['dev', 'ops'], status: null } as never)
    vi.spyOn(api, 'setProjectAwsProfile').mockRejectedValue(gatewayFailure(409, '/api/aws/project-profile'))
    renderWithProviders(<ProjectAwsProfileSection project={PROJECT} />)
    fireEvent.click(await screen.findByRole('button', { name: /AWS profile for/ }))
    fireEvent.click(screen.getByRole('radio', { name: 'dev' }))
    await expectReport(i18nT('components.projectAwsProfile.save_failed'), 409)
  })
})

describe('WorkspacePicker', () => {
  let anchor: HTMLButtonElement
  beforeEach(() => {
    anchor = document.createElement('button')
    document.body.appendChild(anchor)
  })
  afterEach(() => anchor.remove())

  const renderPicker = () => renderWithProviders(
    <WorkspacePicker open onOpenChange={vi.fn()} anchorRef={{ current: anchor }} onCreated={vi.fn()} />,
  )
  /** The last notice that rendered with a message, whatever its words. */
  const shown = /./

  it('WorkspacePicker.tsx:209 carries the report of createWorkspace', async () => {
    vi.spyOn(api, 'browseDirs').mockResolvedValue({ path: '/home/u', parent: '/home', dirs: [] })
    vi.spyOn(api, 'createWorkspace').mockRejectedValue(gatewayFailure(507, '/api/workspaces'))
    renderPicker()
    fireEvent.change(await screen.findByLabelText('Project directory path'), { target: { value: '/home/u/alpha' } })
    fireEvent.click(screen.getByRole('button', { name: 'Select' }))
    await screen.findByLabelText('Workspace name')
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    await expectReport(shown, 507)
  })

  it('WorkspacePicker.tsx:242 carries the report of browseDirs', async () => {
    vi.spyOn(api, 'browseDirs').mockRejectedValue(gatewayFailure(502, '/api/browse-dirs'))
    renderPicker()
    await expectReport(shown, 502)
  })
})

describe('ChatHistoryPreview', () => {
  it('ChatHistoryPreview.tsx:141 carries the report of chatHistoryAround', async () => {
    vi.spyOn(api, 'chatHistoryAround').mockRejectedValue(gatewayFailure(503, '/api/chat/history/around'))
    renderWithProviders(
      <ChatHistoryPreview slotKey="chat-7" hit={{ index: 1, role: 'assistant', ts: '2026-11-20T10:00:11Z', mid: 'a-1', snippet: '' }} query="plum" onBack={vi.fn()} onHandoff={vi.fn()} />,
    )
    await expectReport(i18nT('components.chatHistorySearch.preview_error'), 503)
  })
})

describe('LinkPreviewLayer', () => {
  it('LinkPreviewLayer.tsx:533 carries the report of listApps', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const listApps = vi.spyOn(api, 'listApps').mockRejectedValue(gatewayFailure(502, '/api/apps'))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(createElement(QueryClientProvider, { client: qc }, createElement(LinkPreviewLayer)))
    await waitFor(() => expect(listApps).toHaveBeenCalled())
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    const a = document.createElement('a')
    a.href = 'https://tickets.example.com/t/TK-1'
    a.textContent = 'TK-1'
    a.getBoundingClientRect = () => ({ left: 100, top: 50, width: 40, height: 16, right: 140, bottom: 66, x: 100, y: 50, toJSON() {} })
    const holder = document.createElement('div')
    holder.setAttribute('data-link-preview-scope', '')
    holder.append(a)
    document.body.append(holder)
    try {
      fireEvent.pointerOver(a)
      await act(async () => { await vi.advanceTimersByTimeAsync(400) })
      expect(document.querySelector('[data-testid="link-preview-failed"]')).not.toBeNull()
      await expectReport(/./, 502)
    } finally {
      holder.remove()
    }
  })
})

describe('ChatHeaderMenu', () => {
  const LOAD_FAILED = () => i18nT('pages.chat.mcpInfoButton.load_failed')
  const dashboardState = {
    status: {}, connected: true, slots: [{ key: 'chat-1-100' }], approvalMode: 'normal',
    channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
    subagentRunning: {}, subagentDetails: {}, subagentText: {},
    sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
  } as unknown as RootState['dashboard']

  async function openMcpSubmenu(status: number) {
    vi.spyOn(api, 'mcpActive').mockRejectedValue(gatewayFailure(status, '/api/mcp/active'))
    vi.spyOn(api, 'mcpServers').mockResolvedValue([] as never)
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ agent: { tool_search: false } } as never)
    vi.spyOn(api, 'channelTargets').mockResolvedValue([] as never)
    vi.spyOn(api, 'slackChannels').mockResolvedValue([] as never)
    vi.spyOn(api, 'chatFolders').mockResolvedValue([] as never)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const utils = render(
      <QueryClientProvider client={qc}>
        <Provider store={createTestStore({ dashboard: dashboardState })}>
          <ThemeProvider>
            <MemoryRouter>
              <ChatHeaderMenu activeSlot="chat-1-100" agent="default" />
            </MemoryRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
    fireEvent.keyDown(utils.container.querySelector('button')!, { key: 'Enter' })
    const sub = await screen.findByText('MCP servers')
    fireEvent.keyDown(sub.closest('[role="menuitem"]')!, { key: 'ArrowRight' })
  }

  it('ChatHeaderMenu.tsx:278 carries the report of mcpActive', async () => {
    await openMcpSubmenu(503)
    await expectReport(LOAD_FAILED(), 503)
  })

  it('ChatHeaderMenu.tsx:284 carries the report of mcpActive', async () => {
    await openMcpSubmenu(500)
    await expectReport(LOAD_FAILED(), 500, 'menu')
  })
})

describe('CollapsibleToolGroup', () => {
  it('CollapsibleToolGroup.tsx:348 carries the report of the approval decision', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const onApprove = vi.fn(() => Promise.reject(gatewayFailure(502, '/api/chat/approval')))
    renderWithProviders(
      <CollapsibleToolGroup count={1} hasPermission permissionMeta={{ tool_input: 'zzq --run' }} onApprove={onApprove}>
        <div>zzq-child</div>
      </CollapsibleToolGroup>,
    )
    fireEvent.click(screen.getByText(i18nT('pages.chat.collapsibleToolGroup.approve')))
    await expectReport(/./, 502)
  })
})

describe('McpShareRefusedNotice', () => {
  it('McpShareRefusedNotice.tsx:56 carries the report of mcpGatewayStatus', async () => {
    vi.spyOn(api, 'mcpGatewayStatus').mockRejectedValue(gatewayFailure(503, '/api/mcp-gateway/status'))
    vi.spyOn(api, 'mcpGatewayServers').mockResolvedValue({ servers: [] } as never)
    renderWithProviders(<McpShareRefusedNotice />)
    await expectReport(i18nT('pages.overview.mcpTab.share_status_failed'), 503)
  })
})

describe('ChatRuntimeSharingHarnessRows', () => {
  it('ChatRuntimeSharingHarnessRows.tsx:105 carries the report of kirocrewConfig', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockRejectedValue(gatewayFailure(503, '/api/config/kirocrew'))
    renderWithProviders(<ChatRuntimeSharingHarnessRows />)
    await expectReport(i18nT('pages.developer.featurePreviewsTab.chat_runtime_sharing_harness_load_failed'), 503)
  })

  it('ChatRuntimeSharingHarnessRows.tsx:119 carries the report of patchConfig', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ agent: { chat_runtime_sharing_harnesses: { kas: true } } } as never)
    vi.spyOn(api, 'patchConfig').mockRejectedValue(gatewayFailure(409, '/api/config/kirocrew'))
    renderWithProviders(<ChatRuntimeSharingHarnessRows />)
    const label = i18nT('pages.developer.featurePreviewsTab.chat_runtime_sharing_harness_kas')
    const toggle = await screen.findByRole('switch', { name: label })
    await waitFor(() => expect(toggle).not.toBeDisabled())
    fireEvent.click(toggle)
    await expectReport(i18nT('pages.developer.featurePreviewsTab.chat_runtime_sharing_harness_save_failed'), 409)
  })
})

describe('ComputerUseSetupStatus', () => {
  it('ComputerUseSetupStatus.tsx:116 carries the report of getComputerUseSetup', async () => {
    vi.spyOn(api, 'getComputerUseSetup').mockRejectedValue(gatewayFailure(503, '/api/computer-use/setup'))
    renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} />)
    await expectReport(i18nT('pages.settings.computerUseSetup.status_load_error'), 503)
  })

  it('ComputerUseSetupStatus.tsx:147 carries the report of getComputerUseSetup', async () => {
    const getSetup = vi.spyOn(api, 'getComputerUseSetup').mockResolvedValue(setupDoc('ready'))
    const { queryClient } = renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} />)
    expect(await screen.findByTestId('cu-setup-status')).toBeInTheDocument()
    getSetup.mockRejectedValue(gatewayFailure(502, '/api/computer-use/setup'))
    void queryClient.invalidateQueries({ queryKey: ['computer-use-setup'] })
    await expectReport(i18nT('pages.sessionsTab.could_not_refresh'), 502)
  })

  it('ComputerUseSetupStatus.tsx:268 carries the report of runComputerUseSetupAction', async () => {
    vi.spyOn(api, 'getComputerUseSetup').mockResolvedValue(setupDoc('ready'))
    vi.spyOn(api, 'runComputerUseSetupAction').mockRejectedValue(gatewayFailure(500, '/api/computer-use/setup/action'))
    renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} />)
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.settings.computerUseSetup.verify_action') }))
    await expectReport(i18nT('pages.settings.computerUseSetup.action_failed'), 500)
  })
})

describe('McpManagementLaunchReview', () => {
  it('McpManagementLaunchReview.tsx:235 carries the report of mcpGatewayLaunchPreview', async () => {
    vi.spyOn(api, 'mcpGatewayLaunchPreview').mockRejectedValue(gatewayFailure(503, '/api/mcp-gateway/servers/launch'))
    const server = {
      name: 'alpha-mcp', stub: true, can_stub: true, in_allowlist: true,
      entry_poolable: false, agents: ['kirocrew'], transport: 'stdio', denylisted: false,
    } as unknown as McpManagedServer
    renderWithProviders(<ServerDetailsBody server={server} state="stub" />)
    await expectReport(i18nT('pages.mcpManagement.details_runs_failed'), 503)
  })
})

describe('PeopleAdvanced', () => {
  it('PeopleAdvanced.tsx:163 carries the report of kirocrewConfig', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockRejectedValue(gatewayFailure(503, '/api/config/kirocrew'))
    renderWithProviders(<PeopleAdvanced />)
    await expectReport(i18nT('sharedCrew.adv_load_failed'), 503)
  })

  it('PeopleAdvanced.tsx:199 carries the report of patchConfig', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({} as never)
    vi.spyOn(api, 'patchConfig').mockRejectedValue(gatewayFailure(409, '/api/config/kirocrew'))
    renderWithProviders(<PeopleAdvanced />)
    const toggle = await screen.findByRole('switch', { name: i18nT('sharedCrew.adv_ssm') })
    await waitFor(() => expect(toggle).not.toBeDisabled())
    fireEvent.click(toggle)
    await expectReport(i18nT('sharedCrew.adv_save_failed'), 409)
  })
})

describe('SecurityPanelGovernance', () => {
  it('SecurityPanelGovernance.tsx:548 carries the report of governancePolicy', async () => {
    vi.spyOn(api, 'governancePolicy').mockRejectedValue(gatewayFailure(503, '/api/governance/policy'))
    renderWithProviders(<GovernancePolicyViewer />)
    await expectReport(i18nT('pages.settings.securityPanel.governance_status_is_temporarily_unavailable_enf'), 503)
  })
})

describe('SlackCodeChannelDefaults', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: true,
      json: async () => ({ entries: [{ path: 'slack.code_channels', type: 'boolean', requiresRestart: true }] }),
    })) as unknown as typeof fetch)
  })

  // A failed /api/models read leaves the query without an error: the provider
  // marks the list degraded and keeps the report with the mark (`failureReport`).
  it('SlackCodeChannelDefaults.tsx:389 carries the report of models from the degraded mark', async () => {
    vi.spyOn(api, 'models').mockRejectedValue(gatewayFailure(503, '/api/models'))
    seed({ code_channels: true })
    await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    const text = i18nT('pages.settings.slackPanel.slackCode.models_unavailable')
    await waitFor(() => expect(lastNotice(text)).toBeDefined(), LONG)
    expect(lastNotice(text)?.report?.status).toBe(503)
  })

  it('SlackCodeChannelDefaults.tsx:392 carries the report of getSlackCodeChannelAgents', async () => {
    vi.spyOn(api, 'getSlackCodeChannelAgents').mockRejectedValue(gatewayFailure(502, '/api/slack/code-channel-agents'))
    seed({ code_channels: true })
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    await within(card).findByText(i18nT('pages.settings.slackPanel.slackCode.options_unavailable'), {}, LONG)
    await expectReport(i18nT('pages.settings.slackPanel.slackCode.options_unavailable'), 502)
  })
})

describe('WeixinPanel', () => {
  it('WeixinPanel.tsx:221 carries the report of getWeixinConfig', async () => {
    vi.spyOn(api, 'getWeixinConfig').mockRejectedValue(gatewayFailure(503, '/api/weixin/config'))
    renderWithProviders(<WeixinPanel />)
    await expectReport(i18nT('pages.settings.weixinPanel.status_unavailable'), 503)
  })
})

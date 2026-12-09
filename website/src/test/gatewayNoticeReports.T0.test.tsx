/**
 * One behaviour check per notice report this group's sites add (PR #49945): each
 * site's gateway call fails with its own status, and the notice the person sees
 * must carry that failure's report (`report.status` is that status). A notice
 * passing no report, or another call's, fails its test.
 *
 * `api` and `cardsApi` are plain object literals, so each test spies on the one
 * call behind its notice; `restoreMocks` puts every spy back between tests.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor, fireEvent } from '@testing-library/react'

import { renderWithProviders, createTestStore } from './helpers'
import { gatewayFailure, lastNotice, resetSeenNotices } from './noticeReportProbe'
import { i18nT } from '../i18n/t'
import { api } from '../api/client'
import { cardsApi, type Card } from '../api/cards'

import { ImportFilesBody } from '../cards/ImportFilesBody'
import HookSkillsSelect from '../components/HookSkillsSelect'
import { CrewmateRosterError } from '../components/notifications/CrewmateNoteFace'
import BedrockKbLiveChip from '../pages/knowledge/BedrockKbLiveChip'
import { FeatureTipsList } from '../pages/settings/FeatureTipsList'
import { McpSignInsSection } from '../pages/settings/McpSignInsSection'
import { SecretUsageCard } from '../pages/settings/SecretUsage'
import { RedactionSection } from '../pages/settings/SecurityPanelRedaction'
import { WebexPanel } from '../pages/settings/WebexPanel'
import ApprovalCard from '../components/ApprovalCard'
import TagManagerList from '../components/TagManagerList'
import WorkflowsRuns, { type RunDetail } from '../components/workflows/WorkflowsRuns'
import WorkflowRunCard from '../pages/chat/WorkflowRunCard'
import AgentTemplatesTab, { type TemplateRow } from '../pages/overview/AgentTemplatesTab'
import type { RootState } from '../store'
import type { ChatMessage } from '../types'
import { ChatPaneModelMenu } from '../components/ChatPanePickerMenus'
import type { useChatPanePickerActions, useChatPanePickerModels } from '../components/useChatPanePickers'
import { useModelPickerHiddenModelsQuery } from '../hooks/useInteractiveModels'
import { DECISIONS_PROVIDER_QUERY_KEY, DecisionsProviderPicker } from '../pages/settings/DecisionsProviderPicker'
import type { DecisionsLocalModel, DecisionsProviderData } from '../api/client/decisions'
import { createRef } from 'react'

vi.mock('../components/ErrorNotice', async (importOriginal) => (await import('./noticeReportProbe')).probeErrorNotice(await importOriginal()))

// The read-only source view as plain text, as WorkflowRunCard.test.tsx stubs it.
vi.mock('../components/workflows/WorkflowSourceCode', () => ({
  default: ({ source, ariaLabel }: { source: string; ariaLabel: string }) => <pre aria-label={ariaLabel}>{source}</pre>,
}))
// AgentTemplatesTab.test.tsx stubs these: the model list and the skills popover read on their own.
vi.mock('../hooks/useAvailableModels', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/useAvailableModels')>()),
  useAvailableModels: () => [{ name: 'claude-x' }],
}))
// ChatPane.pickerMenus.test.tsx stubs the effort control; its own spec covers it.
vi.mock('../components/ReasoningEffortDropdown', () => ({ default: () => null }))
vi.mock('../components/AgentSkillsEditor', () => ({ default: () => <div data-testid="skills-editor" /> }))

const jsonResponse = (body: unknown) => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) }) as Promise<Response>

/** Waits for the notice whose text contains `text` and returns its report status. */
async function reportStatusOf(text: string, kind: 'notice' | 'menu' = 'notice', timeout = 4000): Promise<number | undefined> {
  await waitFor(() => expect(lastNotice(text, kind)).toBeDefined(), { timeout })
  return lastNotice(text, kind)?.report?.status
}

beforeEach(() => {
  // The helpers' spies take a failure inside a test; reset every mock so no answer reaches the next one.
  vi.resetAllMocks()
  resetSeenNotices()
})
afterEach(() => {
  vi.unstubAllGlobals()
})

/** The model menu, open, as ChatPane.pickerMenus.test.tsx drives it, with the real
 *  hidden-models read behind it. */
function ModelMenuWithHiddenModelsRead() {
  const hiddenModelsQ = useModelPickerHiddenModelsQuery()
  const dd = {
    open: true, setOpen: vi.fn(), filter: '', setFilter: vi.fn(), filtered: [{ name: 'model-one' }],
    dropdownRef: createRef<HTMLDivElement>(), inputRef: createRef<HTMLInputElement>(),
  }
  const models = {
    modelDD: dd, modelBtnRect: { left: 12, top: 400 } as DOMRect, hiddenModelsQ, selectionCapabilitiesQ: { data: undefined },
    ownModelsFailed: false, attachModelList: vi.fn(), modelListEdges: { bottom: false }, shownModel: 'model-one',
    modelPickerConfigured: false, effortSupported: false, codexPairModels: false, defaultEffort: '',
    effortLevelsOverride: undefined, activeSlotRunsHere: true,
  } as unknown as ReturnType<typeof useChatPanePickerModels>
  const actions = {
    switchModel: vi.fn(), onModelListKeyDown: vi.fn(),
    modelDialogIme: { claimKey: vi.fn(() => true), bindComposition: () => ({}) },
  } as unknown as ReturnType<typeof useChatPanePickerActions>
  return <ChatPaneModelMenu slotKey="slot-1" paneSlot={undefined} models={models} actions={actions} navigate={vi.fn()} />
}

const PLUMB: DecisionsLocalModel = {
  id: 'plumb-4b', name: 'Plumb-4B', model: 'plumb-4b', default_port: 8102, jev_relative_pct: 103, hard_relative_pct: 109,
  peak_ram_gb: 14.8, recommended_total_ram_gb: 60, p50_secs: 2.4, p95_secs: 32, timeout_ms: 5000,
  download_bytes: 8_431_584_407, installed: false,
}
const LAYA: DecisionsLocalModel = { ...PLUMB, id: 'laya', name: 'Laya', model: 'english', default_port: 8104 }
const provider = (over: Partial<DecisionsProviderData> = {}): DecisionsProviderData => ({
  presets: [PLUMB, LAYA], active: 'jev', configured_endpoint: 'https://api.example.test/v1',
  runtime: { preset: '', state: 'idle', port: 0, bytes_done: 0, bytes_total: 0, error: '' }, ...over,
})
/** The picker's two reads, as decisionsProviderPicker.test.tsx stubs them. */
function decisionsReads(data: DecisionsProviderData = provider()) {
  return {
    provider: vi.spyOn(api, 'getDecisionsProvider').mockResolvedValue(data),
    system: vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 32 } as never),
  }
}
const textBefore = (key: string, values: Record<string, string>, marker: string) =>
  new RegExp(i18nT(key, { ...values, [marker]: '\u0000' }).split('\u0000')[0].replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))

const RUN: RunDetail = {
  run_id: 'wf_1', name: 'Debug plan', status: 'paused', result: null, error: null, author: 'taskrunner',
  session_key: 'dashboard:test', event_count: 0, source: 'agents: {}\n', source_format: 'task-plan', driver: 'taskrunner',
  task_id: 'plan_1', capabilities: ['save'], events: [],
}

/** WorkflowsRuns reads its list and detail with a bare fetch; the save goes through `api`. */
async function openWorkflowSaveDialog(status: number) {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input)
    if (url === '/api/workflows/runs') return jsonResponse({ runs: [RUN] })
    if (url === '/api/workflows/runs/wf_1') return jsonResponse(RUN)
    return Promise.reject(new Error(`unexpected ${url}`))
  }))
  vi.spyOn(api, 'promoteWorkflowRun').mockRejectedValue(gatewayFailure(status, '/api/workflows/runs/wf_1/promote'))
  renderWithProviders(<WorkflowsRuns />)
  fireEvent.click(await screen.findByText('Debug plan'))
  fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.chat.workflowRunCard.save_workflow') }))
  fireEvent.click(screen.getByRole('button', { name: i18nT('pages.overview.workflowLibrary.save_to_library') }))
}

const RUN_ID = 'wf_000042'
function workflowCard(snapshot: (url: string) => Promise<Response>) {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => snapshot(String(input))))
  const store = createTestStore({
    chat: { workflowRuns: { [RUN_ID]: { run_id: RUN_ID, name: 'Bug hunt', status: 'finished' } } } as unknown as RootState['chat'],
  })
  const message: ChatMessage = {
    role: 'tool', content: '🔧 workflow_run', cls: '',
    meta: { tool_call_id: 'tc_wf', input: '{}', output: `Started workflow run \`${RUN_ID}\`.` },
  }
  renderWithProviders(<WorkflowRunCard runId={RUN_ID} message={message} />, { store })
}

const template = (over: Partial<TemplateRow>): TemplateRow => ({
  name: 'reviewer', filename: 'reviewer.json', description: '', model: '', skills: [], mcp_servers: [],
  source: 'user', package: '', scope: 'global', kirocrew_owned: false, forked_from: '', private_to: '',
  read_only: null, default_eligible: true, used_by: [], ...over,
} as TemplateRow)

/** The tab's three reads; each test fails the one behind its notice. */
function agentTemplatesReads() {
  return {
    list: vi.spyOn(api, 'agentTemplates').mockResolvedValue({ templates: [template({})], agents_folder: '/agents' }),
    detail: vi.spyOn(api, 'agentDetail').mockResolvedValue({ name: 'reviewer', description: '', model: 'claude-x', prompt: 'p', tools: [], allowedTools: [], resources: [], mcpServers: {}, skills: [] }),
    defaults: vi.spyOn(api, 'defaultAgent').mockResolvedValue({ default_agent: 'default', default_template: 'kirocrew', overridden: false }),
  }
}

describe('gateway notices carry the failing call\'s report (group T0)', () => {
  it('cards/ImportFilesBody.tsx:45 carries the report of cardsApi.importFiles', async () => {
    vi.spyOn(cardsApi, 'importFiles').mockRejectedValue(gatewayFailure(503, '/api/members/import/{sha}/files'))
    const card: Card = {
      id: 'cc_1', slot_key: 'owner:crewmate-import', kind: 'crewmate.import', revision: 1, status: 'pending',
      risk: 'code_exec', title: 'Import', changes: [], editable: ['name'],
      params: { bundle_sha256: 'a'.repeat(64), carried: { scripts: [] } }, plan: { apply: [], undo: null },
      created_at: 0, expires_at: 0,
    }
    renderWithProviders(<ImportFilesBody card={card} disabled={false} />)
    expect(await reportStatusOf(i18nT('components.changeCards.carried_unavailable'))).toBe(503)
  })

  it('components/HookSkillsSelect.tsx:79 carries the report of api.skills', async () => {
    vi.spyOn(api, 'skills').mockRejectedValue(gatewayFailure(418, '/api/skills'))
    renderWithProviders(<HookSkillsSelect selected={[]} onChange={vi.fn()} />)
    expect(await reportStatusOf(i18nT('components.agentSkillsEditor.could_not_load_the_skill_catalog'))).toBe(418)
  })

  it('components/notifications/CrewmateNoteFace.tsx:77 carries the report of api.members', async () => {
    vi.spyOn(api, 'members').mockRejectedValue(gatewayFailure(409, '/api/members'))
    renderWithProviders(<CrewmateRosterError />)
    expect(await reportStatusOf(i18nT('components.notifications.crewmateNoteFace.roster_load_failed'))).toBe(409)
  })

  it('pages/knowledge/BedrockKbLiveChip.tsx:144 carries the report of api.awsConsent', async () => {
    vi.spyOn(api, 'awsConsent').mockRejectedValue(gatewayFailure(422, '/api/aws/consent'))
    const source = { id: 's1', name: 'kb', source_type: 'bedrock_kb', sync_status: 'ok', properties: { region: 'us-west-2', profile: 'dev' } }
    renderWithProviders(<BedrockKbLiveChip source={source} onReviewConsent={vi.fn()} />)
    expect(await reportStatusOf(i18nT('pages.knowledge.sourcesList.grant_check_failed'))).toBe(422)
  })

  it('pages/settings/FeatureTipsList.tsx:26 carries the report of api.tipsAll', async () => {
    vi.spyOn(api, 'tipsAll').mockRejectedValue(gatewayFailure(507, '/api/tips/all'))
    renderWithProviders(<FeatureTipsList />)
    expect(await reportStatusOf(i18nT('pages.settings.featureTipsList.failed_to_load'))).toBe(507)
  })

  it('pages/settings/McpSignInsSection.tsx:39 carries the report of api.kirocrewConfig', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockRejectedValue(gatewayFailure(500, '/api/config/kirocrew'))
    renderWithProviders(<McpSignInsSection />)
    expect(await reportStatusOf(i18nT('pages.settings.connectionsPanel.remember_sign_ins_load_failed'))).toBe(500)
  })

  it('pages/settings/McpSignInsSection.tsx:61 carries the report of api.patchConfig', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ agent: { kas_persist_mcp_sign_in: false } })
    vi.spyOn(api, 'patchConfig').mockRejectedValue(gatewayFailure(409, '/api/config/kirocrew'))
    renderWithProviders(<McpSignInsSection />)
    fireEvent.click(await screen.findByRole('switch', { name: i18nT('pages.settings.connectionsPanel.remember_sign_ins') }))
    expect(await reportStatusOf(i18nT('pages.settings.connectionsPanel.remember_sign_ins_save_failed'))).toBe(409)
  })

  it('pages/settings/SecretUsage.tsx:70 carries the report of api.secretsUsage', async () => {
    vi.spyOn(api, 'secretsUsage').mockRejectedValue(gatewayFailure(500, '/api/secrets/usage'))
    renderWithProviders(<SecretUsageCard name="GH_TOKEN" allowAgentHandoff={false} />)
    expect(await reportStatusOf(i18nT('settings.secrets.usage_error', { error: 'gateway 500' }))).toBe(500)
  })

  it('pages/settings/SecurityPanelRedaction.tsx:127 carries the report of api.setCredentialRedaction', async () => {
    vi.spyOn(api, 'credentialRedaction').mockResolvedValue({ enabled: false, changed_at: '', locked_by_policy: false })
    vi.spyOn(api, 'redactionAllowedHosts').mockResolvedValue({ workspaces: {} })
    vi.spyOn(api, 'setCredentialRedaction').mockRejectedValue(gatewayFailure(502, '/api/security/credential-redaction'))
    renderWithProviders(<RedactionSection />)
    fireEvent.click(await screen.findByRole('switch', { name: i18nT('pages.settings.securityPanel.credential_redaction_toggle') }))
    expect(await reportStatusOf(i18nT('pages.settings.securityPanel.credential_redaction_write_failed', {
      state: i18nT('pages.settings.securityPanel.credential_redaction_still_off'),
    }))).toBe(502)
  })

  it('pages/settings/SecurityPanelRedaction.tsx:149 carries the report of api.credentialRedaction', async () => {
    vi.spyOn(api, 'credentialRedaction').mockRejectedValue(gatewayFailure(422, '/api/security/credential-redaction'))
    vi.spyOn(api, 'redactionAllowedHosts').mockResolvedValue({ workspaces: {} })
    renderWithProviders(<RedactionSection />)
    expect(await reportStatusOf(i18nT('pages.settings.securityPanel.credential_redaction_read_failed'))).toBe(422)
  })

  it('pages/settings/WebexPanel.tsx:252 carries the report of api.getWebexConfig', async () => {
    vi.spyOn(api, 'getWebexConfig').mockRejectedValue(gatewayFailure(500, '/api/webex/config'))
    renderWithProviders(<WebexPanel />)
    expect(await reportStatusOf(i18nT('pages.settings.webexPanel.cannot_load_webex_config_is_the_gateway_running'))).toBe(500)
  })

  it('components/ApprovalCard.tsx:159 carries the report of the decision the card posted', async () => {
    const onApprove = vi.fn(() => Promise.reject(gatewayFailure(500, '/api/approvals/a1')))
    renderWithProviders(<ApprovalCard title="Running: ls" toolInput="" showButtons showTrust={false} onApprove={onApprove} />)
    fireEvent.click(screen.getByText(i18nT('components.approvalCard.approve')))
    expect(await reportStatusOf(i18nT('components.approvalCard.decision_not_recorded_error', { error: 'gateway 500' }))).toBe(500)
  })

  it('components/TagManagerList.tsx:300 carries the report of api.chatTags', async () => {
    vi.spyOn(api, 'chatTags').mockRejectedValue(gatewayFailure(503, '/api/chat-tags'))
    renderWithProviders(<TagManagerList mode="manage" />)
    expect(await reportStatusOf(i18nT('components.folderConfigModal.tags_error_hint'))).toBe(503)
  })

  it('components/workflows/WorkflowsRuns.tsx:661 carries the report of api.promoteWorkflowRun', async () => {
    await openWorkflowSaveDialog(409)
    expect(await reportStatusOf(i18nT('pages.overview.workflowLibrary.request_failed'))).toBe(409)
  })

  it('components/workflows/WorkflowsRuns.tsx:517 carries the report of api.promoteWorkflowRun', async () => {
    await openWorkflowSaveDialog(502)
    await waitFor(() => expect(lastNotice(i18nT('pages.overview.workflowLibrary.request_failed'))).toBeDefined())
    // Only the notice outside the dialog counts: close it, then read what renders.
    resetSeenNotices()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.chat.workflowRunCard.cancel') }))
    expect(await reportStatusOf(i18nT('pages.overview.workflowLibrary.request_failed'))).toBe(502)
  })

  it('pages/chat/WorkflowRunCard.tsx:360 carries the report of api.promoteWorkflowRun', async () => {
    workflowCard(() => jsonResponse({ run_id: RUN_ID, name: 'Bug hunt', status: 'finished', source: 'x = 1\n', events: [] }))
    vi.spyOn(api, 'promoteWorkflowRun').mockRejectedValue(gatewayFailure(422, `/api/workflows/runs/${RUN_ID}/promote`))
    const save = await screen.findByRole('button', { name: i18nT('pages.chat.workflowRunCard.save_workflow') })
    await waitFor(() => expect(save).not.toBeDisabled())
    fireEvent.click(save)
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.overview.workflowLibrary.save_to_library') }))
    expect(await reportStatusOf(i18nT('pages.overview.workflowLibrary.request_failed'))).toBe(422)
  })

  it('pages/overview/AgentTemplatesTab.tsx:907 carries the report of api.agentTemplates', async () => {
    agentTemplatesReads().list.mockRejectedValue(gatewayFailure(500, '/api/agent-templates'))
    renderWithProviders(<AgentTemplatesTab />)
    expect(await reportStatusOf(i18nT('pages.overview.agentTemplatesTab.load_failed'))).toBe(500)
  })

  it('pages/overview/AgentTemplatesTab.tsx:1039 carries the report of api.agentDetail', async () => {
    agentTemplatesReads().detail.mockRejectedValue(gatewayFailure(409, '/api/agents/reviewer'))
    renderWithProviders(<AgentTemplatesTab />)
    expect(await reportStatusOf(i18nT('pages.overview.agentTemplatesTab.detail_failed'))).toBe(409)
  })

  it('pages/overview/AgentTemplatesTab.tsx:872 carries the report of api.defaultAgent', async () => {
    agentTemplatesReads().defaults.mockRejectedValue(gatewayFailure(422, '/api/default-agent'))
    renderWithProviders(<AgentTemplatesTab />)
    expect(await reportStatusOf(i18nT('pages.overview.agentTemplatesTab.default_template_read_failed'))).toBe(422)
  })

  it('components/ChatPanePickerMenus.tsx:149 carries the report of api.dashboardConfig', async () => {
    vi.spyOn(api, 'dashboardConfig').mockRejectedValue(gatewayFailure(500, '/api/dashboard/config'))
    renderWithProviders(<ModelMenuWithHiddenModelsRead />)
    expect(await reportStatusOf(i18nT('pages.settings.chatPanel.failed_to_load_dashboard_config'))).toBe(500)
  })

  it('pages/settings/DecisionsProviderPicker.tsx:486 carries the report of api.getDecisionsProvider', async () => {
    decisionsReads().provider.mockRejectedValue(gatewayFailure(500, '/api/decisions/provider'))
    renderWithProviders(<DecisionsProviderPicker frozen={false} />)
    expect(await reportStatusOf(i18nT('pages.developer.featurePreviewsTab.decisions_provider_unavailable'))).toBe(500)
  })

  it('pages/settings/DecisionsProviderPicker.tsx:727 carries the report of api.getDecisionsProvider', async () => {
    const reads = decisionsReads()
    const { queryClient } = renderWithProviders(<DecisionsProviderPicker frozen={false} />)
    await waitFor(() => expect(queryClient.getQueryState(DECISIONS_PROVIDER_QUERY_KEY)?.status).toBe('success'))
    // A failed RE-read keeps the last answer on screen; this notice says it is stale.
    reads.provider.mockRejectedValue(gatewayFailure(409, '/api/decisions/provider'))
    await queryClient.refetchQueries({ queryKey: DECISIONS_PROVIDER_QUERY_KEY, exact: true })
    expect(await reportStatusOf(i18nT('pages.developer.featurePreviewsTab.decisions_provider_unavailable'))).toBe(409)
  })

  it('pages/settings/DecisionsProviderPicker.tsx:737 carries the report of api.system', async () => {
    decisionsReads().system.mockRejectedValue(gatewayFailure(422, '/api/system'))
    renderWithProviders(<DecisionsProviderPicker frozen={false} />)
    expect(await reportStatusOf(i18nT('pages.developer.featurePreviewsTab.decisions_provider_memory_unavailable'))).toBe(422)
  })

  it('pages/settings/DecisionsProviderPicker.tsx:836 carries the report of api.getDecisionsLocalRuntime', async () => {
    decisionsReads(provider({ active: 'plumb-4b', runtime: { preset: 'plumb-4b', state: 'downloading', port: 0, bytes_done: 1, bytes_total: 10, error: '' } }))
    vi.spyOn(api, 'getDecisionsLocalRuntime').mockRejectedValue(gatewayFailure(503, '/api/decisions/local-models/status'))
    renderWithProviders(<DecisionsProviderPicker frozen={false} />)
    expect(await reportStatusOf(i18nT('pages.developer.featurePreviewsTab.decisions_runtime_poll_unavailable'))).toBe(503)
  })

  it('pages/settings/DecisionsProviderPicker.tsx:918 carries the report of api.removeDecisionsLocalModel', async () => {
    decisionsReads(provider({ presets: [PLUMB, { ...LAYA, installed: true }] }))
    vi.spyOn(api, 'removeDecisionsLocalModel').mockRejectedValue(gatewayFailure(500, '/api/decisions/local-models/laya'))
    renderWithProviders(<DecisionsProviderPicker frozen={false} />)
    fireEvent.click(await screen.findByRole('button', {
      name: textBefore('pages.developer.featurePreviewsTab.decisions_provider_remove', { name: 'Laya' }, 'size'),
    }))
    expect(await reportStatusOf(i18nT('pages.developer.featurePreviewsTab.decisions_provider_remove_failed'))).toBe(500)
  })

  it('pages/settings/DecisionsProviderPicker.tsx:208 carries the report of api.testDecisionsSageMaker', async () => {
    decisionsReads(provider({
      active: 'sagemaker', sagemaker_available: true,
      sagemaker: { endpoint_name: 'decision-model-a', region: 'us-west-2', profile: '' },
    }))
    vi.spyOn(api, 'testDecisionsSageMaker').mockRejectedValue(gatewayFailure(502, '/api/decisions/provider/sagemaker-test'))
    renderWithProviders(<DecisionsProviderPicker frozen={false} />)
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_test') }))
    expect(await reportStatusOf(i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_test_request_failed'))).toBe(502)
  })
})

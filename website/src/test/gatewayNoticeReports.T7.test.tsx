/**
 * One behaviour check per `report=` that PR #49945 added (group T7): drive the
 * gateway call behind each notice to fail with a known status, then check the
 * notice the person sees carries that failure's report. Each site uses its own
 * status, so a notice that shows another call's report fails too.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
vi.mock('../components/ErrorNotice', async (importOriginal) => (await import('./noticeReportProbe')).probeErrorNotice(await importOriginal()))
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))
// ChatEmbed reads through the app API client; its tests answer that client here.
const embedGet = vi.hoisted(() => vi.fn())
vi.mock('../app-sdk/index', () => ({
  useAppApi: () => ({ get: (p: string, ...a: unknown[]) => (p.endsWith('/question') ? Promise.resolve({ pending: [] }) : embedGet(p, ...a)), post: vi.fn() }),
  useAppInfo: () => ({ name: 'test-app', version: '0', active: true, permissions: { api: ['/api/chat'], events: [] } }),
}))
// The list draws what it is handed, as in ChatEmbed.status.test.tsx: the rows above it hold the load notice.
vi.mock('../app-sdk/ChatMessageList', () => ({
  default: ({ transcript }: { transcript?: { aboveRows?: ReactNode } }) => <div data-testid="chat-message-list">{transcript?.aboveRows}</div>,
}))
import type { ReactNode } from 'react'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import { createConnectedTestStore, createTestStore, renderWithProviders } from './helpers'
import { gatewayFailure, lastNotice, resetSeenNotices } from './noticeReportProbe'
import { DoNotDisturbRow } from '../pages/settings/NotificationsDndRow'
import { ReplyThreadsRow } from '../pages/settings/ReplyThreadsRow'
import { TitleInstructionsSetting } from '../pages/settings/TitleInstructionsSetting'
import { DiscordPanel } from '../pages/settings/DiscordPanel'
import { SafetySwitchesSection } from '../pages/settings/SecurityPanelSafetySwitches'
import { ThirdPartyAppsCard, TrustedRegistriesCard } from '../pages/settings/SecurityPanelTrust'
import { CrewMemberContinue, CrewPauseRow } from '../pages/chat/command-center/CrewPauseControl'
import ExploreIntroVideo from '../components/milestones/ExploreIntroVideo'
import TelemetryPanel from '../pages/TelemetryPanel'
import { AgentBackendTab } from '../pages/developer/AgentBackendTab'
import { probeRow } from './AgentBackendTabTestUtils'
import ChatEmbed, { EMBED_STALL_MS } from '../app-sdk/ChatEmbed'
import { resetEmbedRecoveryForTests } from '../app-sdk/embedSendRecovery'
import AgentSkillsEditor from '../components/AgentSkillsEditor'
import { ConcurrencyCutMenuItem, THROTTLE_RETRY_MS, type CutMenuItemComponent } from '../components/ConcurrencyCutChip'
import { useFileArtifactComments } from '../components/FileArtifactComments'
import SlotTagPopover from '../components/SlotTagPopover'
import { TagPopoverProvider } from '../hooks/useTagPopover'
import ProjectsPage from '../pages/ProjectsPage'
import ToolCallLine from '../pages/chat/ToolCallLine'
import type { RootState } from '../store'
import type { ArtifactComment, ChatMessage } from '../types'

/** Make `api[name]` reject with a gateway failure of `status` on `endpoint`, and return that failure. */
function failCall(name: keyof typeof api, status: number, endpoint: string) {
  const err = gatewayFailure(status, endpoint)
  vi.spyOn(api, name as never).mockRejectedValue(err as never)
  return err
}

/** Make `api[name]` resolve with `value`. */
function answerCall(name: keyof typeof api, value: unknown) {
  vi.spyOn(api, name as never).mockResolvedValue(value as never)
}

/** Wait until the notice that shows `text` has rendered with a report of `status`. */
async function expectReport(text: string, status: number, kind: 'notice' | 'menu' = 'notice') {
  // Some reads retry once (about a second) before they report the failure.
  await waitFor(() => expect(lastNotice(text, kind)).toBeDefined(), { timeout: 5000 })
  await waitFor(() => expect(lastNotice(text, kind)?.report?.status).toBe(status))
}

beforeEach(() => {
  resetSeenNotices()
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

/** Run fake timers for `ms`, letting React commit what they release. */
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

describe('settings rows', () => {
  it('pages/settings/NotificationsDndRow.tsx:81 carries the report of notificationDnd', async () => {
    failCall('notificationDnd', 503, '/api/notifications/dnd')
    renderWithProviders(<DoNotDisturbRow />)
    await expectReport(i18nT('pages.settings.notificationsPanel.dnd_load_failed'), 503)
  })

  it('pages/settings/NotificationsDndRow.tsx:89 carries the report of setNotificationDnd', async () => {
    answerCall('notificationDnd', { until: null, manual: false })
    failCall('setNotificationDnd', 502, '/api/notifications/dnd')
    renderWithProviders(<DoNotDisturbRow />)
    const select = await screen.findByRole('combobox', { name: i18nT('pages.settings.notificationsPanel.do_not_disturb') })
    await waitFor(() => expect(select).not.toHaveAttribute('aria-disabled', 'true'))
    fireEvent.click(select)
    fireEvent.click(screen.getByRole('option', { name: i18nT('pages.settings.notificationsPanel.dnd_until_off') }))
    await expectReport(i18nT('pages.settings.notificationsPanel.dnd_save_failed'), 502)
  })

  it('pages/settings/ReplyThreadsRow.tsx:62 carries the report of kirocrewConfig', async () => {
    failCall('kirocrewConfig', 500, '/api/config/kirocrew')
    renderWithProviders(<ReplyThreadsRow />)
    await expectReport(i18nT('pages.settings.crewmatesSection.failed_to_load'), 500)
  })

  it('pages/settings/TitleInstructionsSetting.tsx:76 carries the report of patchConfig', async () => {
    answerCall('kirocrewConfig', { dashboard: { title_instructions: '' } })
    answerCall('titlePrompt', { default_instructions: 'A short title.', max_chars: 1000, prompts: [{ before: 'A\n', after: '\nB' }] })
    failCall('patchConfig', 409, '/api/config/kirocrew')
    renderWithProviders(<TitleInstructionsSetting />)
    const input = await screen.findByLabelText<HTMLTextAreaElement>(i18nT('pages.settings.chatPanel.title_instructions'))
    await waitFor(() => expect(input).toBeEnabled())
    fireEvent.change(input, { target: { value: 'Lead with the repo.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await expectReport(i18nT('pages.settings.chatPanel.failed_to_save_title_instructions'), 409)
  })

  it('pages/settings/DiscordPanel.tsx:171 carries the report of getDiscordIntents', async () => {
    answerCall('getDiscordConfig', {
      connected: true, connect_error: '', configured: true, read_only: false, bot_token_set: true,
      bot_token_preview: 'MTA5…GhIj', enabled: true, allowed_user_ids: ['42'], allowed_thread_ids: [],
      allowed_channel_ids: [], auto_thread: true, reactions_enabled: true, show_thinking: false,
      soft_threshold_pct: 80, session_folder: '',
    })
    failCall('getDiscordIntents', 504, '/api/discord/intents')
    renderWithProviders(<DiscordPanel />)
    await expectReport(i18nT('pages.settings.discordPanel.message_content_unknown', { error: 'gateway 504' }), 504)
  })

  it('pages/settings/SecurityPanelSafetySwitches.tsx:152 carries the report of kirocrewConfig', async () => {
    // A non-owner: the switches read is refused, and the config read behind the disabled rows fails.
    failCall('safetySwitches', 403, '/api/security/safety-switches')
    failCall('kirocrewConfig', 502, '/api/config/kirocrew')
    renderWithProviders(<SafetySwitchesSection />)
    await expectReport(i18nT('pages.settings.securityPanel.safetySwitches.read_failed'), 502)
  })

  it('pages/settings/SecurityPanelSafetySwitches.tsx:222 carries the report of safetySwitches', async () => {
    failCall('safetySwitches', 500, '/api/security/safety-switches')
    renderWithProviders(<SafetySwitchesSection />)
    await expectReport(i18nT('pages.settings.securityPanel.safetySwitches.read_failed'), 500)
  })

  it('pages/settings/SecurityPanelTrust.tsx:318 carries the report of listTrustedApps', async () => {
    failCall('listTrustedApps', 503, '/api/security/trusted-apps')
    renderWithProviders(<ThirdPartyAppsCard />)
    await expectReport(i18nT('pages.settings.securityPanel.third_party_apps_unavailable'), 503)
  })

  it('pages/settings/SecurityPanelTrust.tsx:427 carries the report of untrustApp', async () => {
    answerCall('listTrustedApps', { apps: ['auto-improvement'], ineffective: [], allowAll: false })
    failCall('untrustApp', 500, '/api/security/trusted-apps/auto-improvement')
    renderWithProviders(<ThirdPartyAppsCard />)
    const row = await screen.findByTestId('trusted-app-auto-improvement')
    fireEvent.click(within(row).getByRole('button', { name: i18nT('pages.settings.securityPanel.trustedApps.revoke') }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: i18nT('pages.settings.securityPanel.trustedApps.revoke_confirm_ok') }))
    await expectReport(i18nT('pages.settings.securityPanel.trustedApps.change_failed', { detail: 'gateway 500' }), 500)
  })

  it('pages/settings/SecurityPanelTrust.tsx:656 carries the report of listTrustedRegistries', async () => {
    failCall('listTrustedRegistries', 502, '/api/security/trusted-registries')
    renderWithProviders(<TrustedRegistriesCard />)
    await expectReport(i18nT('pages.settings.securityPanel.trustedRegistries.unavailable'), 502)
  })

  it('pages/settings/SecurityPanelTrust.tsx:767 carries the report of revokeTrustedRegistry', async () => {
    answerCall('listTrustedRegistries', {
      registries: [{ repo: 'https://example.com/acme/apps.git', name: 'acme', host: 'example.com', branch: 'main', trusted: true, granted: true, served: true }],
    })
    failCall('revokeTrustedRegistry', 409, '/api/security/trusted-registries/revoke')
    renderWithProviders(<TrustedRegistriesCard />)
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.settings.securityPanel.trustedRegistries.revoke') }))
    await expectReport(i18nT('pages.settings.securityPanel.trustedRegistries.change_failed', { detail: 'gateway 409' }), 409)
  })
})

describe('chat, Explore and telemetry', () => {
  it('pages/chat/command-center/CrewPauseControl.tsx:87 carries the report of crewResume', async () => {
    failCall('crewResume', 503, '/api/chat/slots/r/crew-workers/resume')
    renderWithProviders(<CrewPauseRow root="r" paused={{ stopped: ['w1'], paused_at: '' }} running={0} needsYou={0} />)
    fireEvent.click(screen.getByTestId('crew-resume-all'))
    await expectReport(i18nT('components.crewMode.conductor_mode_resume_failed'), 503)
  })

  it('pages/chat/command-center/CrewPauseControl.tsx:123 carries the report of continueSlot', async () => {
    failCall('continueSlot', 502, '/api/chat/slots/w1/continue')
    renderWithProviders(<CrewMemberContinue root="r" worker="w1" />)
    fireEvent.click(screen.getByTestId('crew-member-continue'))
    await expectReport(i18nT('components.crewMode.conductor_mode_continue_failed'), 502)
  })

  it('components/milestones/ExploreIntroVideo.tsx:149 carries the report of featureVideoLibrary', async () => {
    failCall('featureVideoLibrary', 500, '/api/feature-videos/library')
    renderWithProviders(<ExploreIntroVideo />)
    await expectReport(i18nT('milestones.video_failed'), 500)
  })

  it('pages/TelemetryPanelConversations.tsx:154 carries the report of usageTurns', async () => {
    const conversations = [{
      slot: 'chat-1-1700000000', channel: 'dashboard', category: 'dashboard', credits: 100, turns: 10, peak_pct: 42,
      span_days: 1, first_ts: 1700000000, growth_pct_per_turn: null, turns_to_compaction: null, title: 'Costly one',
    }]
    answerCall('telemetryStartup', {
      enabled: true, window_days: 7, shard_count: 3, metrics_dir: '/tmp/metrics', startup: null, turn: null, context: null, other: [],
      cost: {
        window_days: 7, credits: 1000, turns: 100, per_turn: 10, prior_credits: 500, prior_turns: 50, prior_per_turn: 10,
        delta_pct: 100, by_category: [], priciest: { credits: 50, slot: 'chat-1-1700000000', ts: '2026-08-01' }, by_model: [],
        by_channel: [], context_bands: [], conversations, navigable_category: 'dashboard', conversation_count: 1,
      },
    })
    failCall('usageTurns', 409, '/api/usage/turns')
    // The row expanders live in the spend table, which is closed on first paint.
    localStorage.setItem('telemetry:spend-table-open', '1')
    try {
      renderWithProviders(<TelemetryPanel />)
      fireEvent.click((await screen.findAllByRole('button', { name: 'Show per-turn detail' }))[0])
      await expectReport(i18nT('pages.telemetryPanel.turns_error'), 409)
    } finally {
      localStorage.removeItem('telemetry:spend-table-open')
    }
  })
})

describe('agent harness tab', () => {
  it('pages/developer/AgentBackendTab.tsx:554 carries the report of kirocrewConfig', async () => {
    failCall('kirocrewConfig', 503, '/api/config/kirocrew')
    failCall('acpBackends', 404, '/api/acp-backends')
    renderWithProviders(<AgentBackendTab />)
    await expectReport(i18nT('pages.developer.agentBackendTab.could_not_load_the_agent_backend'), 503)
  })

  it('pages/developer/AgentBackendTab.tsx:1036 carries the report of kiroPrerequisite', async () => {
    answerCall('kirocrewConfig', { agent: { acp_backend: 'kiro' } })
    answerCall('acpBackends', { backends: [probeRow('kiro', { installed: 'missing', missing_components: ['kiro-cli'] }), probeRow('claude'), probeRow('kas')] })
    failCall('kiroPrerequisite', 502, '/api/kiro-prerequisite')
    renderWithProviders(<AgentBackendTab />)
    await expectReport(i18nT('components.kiroPrerequisiteGate.could_not_check_kiro_cli'), 502)
  })

  it('pages/developer/AgentBackendTab.tsx:1341 carries the report of patchConfig', async () => {
    answerCall('kirocrewConfig', { agent: { acp_backend: 'kiro' } })
    failCall('acpBackends', 404, '/api/acp-backends')
    failCall('patchConfig', 500, '/api/config/kirocrew')
    renderWithProviders(<AgentBackendTab />)
    fireEvent.click(await screen.findByRole('radio', { name: 'Claude Code' }))
    fireEvent.click(screen.getByRole('button', { name: 'Use Claude Code' }))
    await expectReport(i18nT('pages.developer.agentBackendTab.could_not_save_the_agent_backend'), 500)
  })
})

describe('chat embed', () => {
  const PAGE = { messages: [{ role: 'user', content: 'hi', ts: 1 }], running: true, title: 'Demo', has_more: false }

  beforeEach(() => {
    embedGet.mockReset()
    resetEmbedRecoveryForTests()
    Element.prototype.scrollIntoView = vi.fn()
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-10-13T12:00:00Z'))
  })
  // The failures set here must not reach the tests of the describes below.
  afterEach(() => { embedGet.mockReset() })

  it('app-sdk/ChatEmbed.tsx:1681 carries the report of the slot read', async () => {
    embedGet.mockRejectedValue(gatewayFailure(503, '/api/chat/slots/slot-1'))
    renderWithProviders(<ChatEmbed slotKey="slot-1" />)
    await advance(100)
    expect(screen.getByTestId('chat-embed-load-error')).toBeInTheDocument()
    expect(lastNotice(i18nT('components.chatPane.history_load_failed'))?.report?.status).toBe(503)
  })

  it('app-sdk/ChatEmbed.tsx:1730 carries the report of the slot read', async () => {
    embedGet.mockResolvedValueOnce(PAGE).mockRejectedValue(gatewayFailure(502, '/api/chat/slots/slot-1'))
    renderWithProviders(<ChatEmbed slotKey="slot-1" />)
    await advance(100)
    await advance(EMBED_STALL_MS + 2000)
    expect(screen.getByTestId('chat-embed-stalled')).toBeInTheDocument()
    expect(lastNotice(i18nT('appSdk.chatEmbed.connection_lost'))?.report?.status).toBe(502)
  })
})

describe('components', () => {
  it('components/AgentSkillsEditor.tsx:365 carries the report of skills', async () => {
    failCall('skills', 503, '/api/skills')
    renderWithProviders(<AgentSkillsEditor agentName="specialist" skills={[]} onChange={vi.fn()} />)
    await expectReport(i18nT('components.agentSkillsEditor.could_not_load_the_skill_catalog'), 503)
  })

  const Item: CutMenuItemComponent = ({ children, onSelect, className, 'aria-describedby': describedBy }) => (
    <button type="button" className={className} aria-describedby={describedBy} onClick={() => onSelect?.(new Event('select'))}>{children}</button>
  )

  /** The menu row once the throttle read and its one retry have both failed. */
  async function failThrottleRead(status: number) {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    failCall('spawnAdaptive', status, '/api/spawn/adaptive')
    renderWithProviders(<ConcurrencyCutMenuItem Item={Item} />, { store: createConnectedTestStore() })
    await waitFor(() => expect(api.spawnAdaptive).toHaveBeenCalledTimes(1))
    await advance(THROTTLE_RETRY_MS)
    await screen.findByText(i18nT('components.concurrencyCutChip.load_failed'))
  }

  it('components/ConcurrencyCutChip.tsx:364 carries the report of spawnAdaptive', async () => {
    await failThrottleRead(503)
    expect(lastNotice(i18nT('components.concurrencyCutChip.load_failed'))?.report?.status).toBe(503)
  })

  it('components/ConcurrencyCutChip.tsx:365 carries the report of spawnAdaptive', async () => {
    await failThrottleRead(502)
    expect(lastNotice(i18nT('components.concurrencyCutChip.load_failed'), 'menu')?.report?.status).toBe(502)
  })

  it('components/FileArtifactComments.tsx:365 carries the report of resolveComment', async () => {
    const root: ArtifactComment = {
      id: 'root', origin: 'local', scope: 'private', author: 'alex', is_agent: false, body: 'anchored note',
      thread_id: 'root', status: 'open', sync_state: 'local_only', created_at: '', updated_at: '', anchor: { quote: 'beta' },
    } as ArtifactComment
    answerCall('artifactComments', { comments: [root] })
    failCall('resolveComment', 500, '/api/artifacts/doc/comments/root/resolve')
    let activate: ((id: string) => void) | null = null
    let count = 0
    function Host() {
      // The sidebar starts closed, so the failed write lands in the always-mounted popovers.
      const h = useFileArtifactComments({ slug: 'doc', previewRef: { current: null }, scrollRef: { current: null }, sidebarDefaultOpen: false })
      activate = h.activateComment
      count = h.commentCount
      return <>{h.popovers}</>
    }
    renderWithProviders(<Host />)
    await waitFor(() => expect(count).toBe(1))
    act(() => activate!('root'))
    fireEvent.click(await screen.findByTitle(i18nT('components.commentsSidebar.resolve_human_only')))
    await expectReport('gateway 500', 500)
    expect(screen.getByTestId('artifact-comments-mutation-error')).toBeInTheDocument()
  })

  it('components/SlotTagPopover.tsx:820 carries the report of chatTags', async () => {
    failCall('chatTags', 409, '/api/chat/tags')
    const store = createTestStore({
      dashboard: {
        status: {}, connected: true, slots: [{ key: 'chat-1-100', tags: [] }], approvalMode: 'normal',
        channelTrusted: false, refreshTrigger: 0, unreadSlots: [], slotsLoaded: true, updateProgress: null,
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
        sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
        enabledAppIds: [],
      } as unknown as RootState['dashboard'],
    })
    renderWithProviders(<TagPopoverProvider initialSlotKey="chat-1-100"><SlotTagPopover /></TagPopoverProvider>, { store })
    await expectReport(i18nT('components.folderConfigModal.tags_error_hint'), 409)
  })
})

describe('task runner and tool pill', () => {
  function answerTaskRunner() {
    answerCall('taskRunnerStatus', { running: false, available: true, runs: [] })
    answerCall('kirocrewAgents', { agents: [], default_agent: '' })
    answerCall('agentCatalog', { agents: [], default_agent: '' })
    answerCall('refineStatus', { status: 'idle', text: '', error: '' })
  }

  it('pages/ProjectsPage.tsx:650 carries the report of planTask', async () => {
    answerTaskRunner()
    failCall('planTask', 503, '/api/taskrunner/plan')
    renderWithProviders(<ProjectsPage />)
    fireEvent.change(await screen.findByLabelText(i18nT('pages.projectsPage.describe_your_task')), { target: { value: 'do the thing' } })
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.projectsPage.plan') }))
    await expectReport('gateway 503', 503)
  })

  it('pages/ProjectsPage.tsx:70 carries the report of planTask', async () => {
    answerTaskRunner()
    failCall('planTask', 502, '/api/taskrunner/plan')
    renderWithProviders(<ProjectsPage />)
    fireEvent.click(await screen.findByRole('radio', { name: i18nT('pages.projectsPage.from_spec') }))
    const placeholder = i18nT('pages.projectsPage.paste_spec_content_or_upload_a_file')
    fireEvent.change(await screen.findByLabelText(placeholder), { target: { value: '# spec' } })
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.projectsPage.plan') }))
    await expectReport('gateway 502', 502)
  })

  it('pages/chat/ToolCallLine.tsx:1481 carries the report of endWait', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(1_760_000_000_000)
    failCall('endWait', 500, '/api/chat/slots/slot-wait/end-wait')
    const message: ChatMessage = { role: 'tool', content: '🔧 wait', cls: '', meta: { tool_call_id: 'tc_wait' } }
    const store = createTestStore({
      chat: {
        messages: [message],
        toolLog: [{ type: 'tool', text: 'wait', tool_call_id: 'tc_wait', input: '{"seconds":300}', ts: 1 }],
        slotRunning: true,
        activeSlot: 'slot-wait',
      } as unknown as RootState['chat'],
      dashboard: {
        slots: [{ key: 'slot-wait', messages: 1, running: true, wait_state: { wait_id: 'wait-abc123', seconds: 252, deadline_ts: 1_760_000_000 + 252 } }],
        unreadSlots: [], refreshTrigger: 0, connected: true,
      } as unknown as RootState['dashboard'],
    })
    renderWithProviders(<ToolCallLine message={message} />, { store })
    fireEvent.click(screen.getByTestId('wait-end-now'))
    await advance(1)
    expect(lastNotice(i18nT('pages.chat.toolCallLine.end_wait_failed'))?.report?.status).toBe(500)
  })
})

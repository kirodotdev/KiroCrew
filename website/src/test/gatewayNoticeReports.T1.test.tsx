/**
 * One behaviour check per `report=` that PR #49945 adds (group T1): each test
 * drives the notice's own gateway failure and checks the notice the person sees
 * carries that failure's report, read through `noticeReportProbe`.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createRef, type ReactNode } from 'react'
import { screen, waitFor, fireEvent } from '@testing-library/react'
import { useQueryClient } from '@tanstack/react-query'
import { useDispatch } from 'react-redux'
import { Route, Routes, useNavigate } from 'react-router-dom'
import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import type { RootState } from '../store'
import { createConnectedTestStore, renderWithProviders } from './helpers'
import { probe, status } from './KiroPrerequisiteGateTestUtils'
import { gatewayFailure, lastNotice, resetSeenNotices, seenNotices } from './noticeReportProbe'

vi.mock('../components/ErrorNotice', async (importOriginal) => (await import('./noticeReportProbe')).probeErrorNotice(await importOriginal()))

// The sign-in flow reaches desktop and device-code paths this file does not drive.
vi.mock('../components/KiroSignInDialog', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../components/KiroSignInDialog')>()),
  KiroSignInFlow: () => null,
  KiroSignInStrip: () => null,
}))

// The real AppHost loads an app bundle over the network. This one mounts an app
// whose page asks to be kept, the way keptAppPages.test.tsx's host does.
vi.mock('../components/AppHost', async (importOriginal) => {
  const real = await importOriginal<typeof import('../components/AppHost')>()
  const { KeepAliveContext, useKeepAlive } = await import('../app-sdk/keepAlive')
  function BusyApp() {
    useKeepAlive(true)
    return <div data-testid="kept-probe" />
  }
  function MockAppHost({ keepAlive }: { keepAlive?: never }) {
    return <KeepAliveContext.Provider value={keepAlive ?? null}><BusyApp /></KeepAliveContext.Provider>
  }
  return { ...real, default: MockAppHost }
})

// ChatPane's transcript and voice input, mocked the way ChatPane.sessionModelList.test.tsx does.
vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

import TelegramDestinationSelect from '../components/TelegramDestinationSelect'
import VoiceSpeedControl, { VoiceSpeedProvider, VoiceSpeedSaveNotice } from '../components/VoiceSpeedControl'
import WorkflowStepTranscript from '../components/workflows/WorkflowStepTranscript'
import { OptimizerInstructionsSetting } from '../pages/settings/OptimizerInstructionsSetting'
import { WebhooksPanel } from '../pages/settings/WebhooksPanel'
import { SshAgentConsentCard } from '../pages/settings/SecurityPanelSshAgent'
import { IMessagePanel } from '../pages/settings/IMessagePanel'
import EnrollAsBotDialog from '../pages/overview/EnrollAsBotDialog'
import { SettingsTab as KnowledgeSettingsTab } from '../pages/knowledge/SettingsTab'
import AutoNudgePopover from '../components/AutoNudgePopover'
import ChatPane from '../components/ChatPane'
import FirstRunHarnessSetup from '../components/FirstRunHarnessSetup'
import { KeptAppPagesProvider } from '../components/KeptAppPages'
import InstalledAppSurface from '../components/InstalledAppSurface'
import { NavigationLeaveGuardProvider } from '../components/NavigationLeaveGuard'
import { renderSessionCleanupPanel, useSessionCleanup } from '../pages/chat-sidebar/sessionCleanup'
import type { SidebarScope } from '../pages/chat-sidebar/scope'
import type { Slot } from '../pages/chat-sidebar/types'
import { BrowserLiveDoneRow } from '../pages/chat/BrowserLiveCardViews'
import type { BrowserLiveTurn } from '../hooks/useBrowserLive'
import SourcesList from '../pages/knowledge/SourcesList'
import { DeniedCommandsSection } from '../pages/settings/SecurityPanelDeniedCommands'

type ApiKey = keyof typeof api
/** Spies one `api` method; the real object stays in place for every other call. */
function stub(name: ApiKey) {
  return vi.spyOn(api as Record<ApiKey, (...args: unknown[]) => unknown>, name)
}

/** Waits until the probe saw a notice with `text` (and `testId`, when given; among the
 *  renders after the first `since`), then returns its report's status. */
async function reportStatusOf(text: string, kind: 'notice' | 'menu' = 'notice', testId?: string, since = 0) {
  const find = () => (testId === undefined && since === 0
    ? lastNotice(text, kind)
    : seenNotices().slice(since).reverse()
      .find(n => n.kind === kind && (testId === undefined || n.testId === testId) && !!n.message?.includes(text)))
  await waitFor(() => expect(find()).toBeDefined(), { timeout: 5000 })
  return find()?.report?.status
}

/** Fetch for the reads this file leaves on the real transport: an empty config schema. */
function emptySchemaFetch() {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ entries: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } })))
}

beforeEach(() => {
  // `stub()` spies take their answer inside a test; reset every mock so no answer reaches the next one.
  vi.resetAllMocks()
  resetSeenNotices()
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('gateway notices carry their failure report (T1)', () => {
  it('TelegramDestinationSelect.tsx:57 carries the report of channelTargets', async () => {
    stub('channelTargets').mockRejectedValue(gatewayFailure(503, '/api/chat/channel-targets'))
    stub('channelTopics').mockResolvedValue([])
    renderWithProviders(<TelegramDestinationSelect value="" onChange={() => {}} />)
    expect(await reportStatusOf(i18nT('components.jobForm.telegram_destination_load_failed'))).toBe(503)
  })

  it('VoiceSpeedControl.tsx:192 carries the report of voiceConfig', async () => {
    stub('voiceConfig').mockRejectedValue(gatewayFailure(502, '/api/voice/config'))
    renderWithProviders(<VoiceSpeedProvider><VoiceSpeedControl /></VoiceSpeedProvider>)
    expect(await reportStatusOf(i18nT('components.voicePlaybackBar.speedLoadFailed'))).toBe(502)
  })

  it('VoiceSpeedControl.tsx:90 carries the report of updateVoiceConfig', async () => {
    stub('voiceConfig').mockResolvedValue({ rate: '100%' })
    stub('updateVoiceConfig').mockRejectedValue(gatewayFailure(409, '/api/voice/config'))
    renderWithProviders(<VoiceSpeedProvider><VoiceSpeedControl /><VoiceSpeedSaveNotice /></VoiceSpeedProvider>)
    const group = await screen.findByTestId('voice-playback-speed')
    const option = await waitFor(() => {
      const next = [...group.querySelectorAll('button')].find(b => !b.disabled && b.getAttribute('aria-checked') !== 'true')
      expect(next).toBeDefined()
      return next as HTMLButtonElement
    })
    fireEvent.click(option)
    expect(await reportStatusOf(i18nT('components.voicePlaybackBar.speedSaveFailed'))).toBe(409)
  })

  it('WorkflowStepTranscript.tsx:77 carries the report of workflowStepTranscript', async () => {
    stub('workflowStepTranscript').mockRejectedValue(gatewayFailure(500, '/api/workflows/runs/r1/agents/a1/transcript'))
    renderWithProviders(<WorkflowStepTranscript runId="r1" agentId="a1" running={false} />)
    expect(await reportStatusOf(i18nT('apps.workflows.workflowRunTree.transcript_load_failed'))).toBe(500)
  })

  it('OptimizerInstructionsSetting.tsx:53 carries the report of optimizerInstructions', async () => {
    stub('kirocrewConfig').mockResolvedValue({ agent: {} })
    stub('optimizerInstructions').mockRejectedValue(gatewayFailure(503, '/api/optimizer/instructions'))
    renderWithProviders(<OptimizerInstructionsSetting />)
    expect(await reportStatusOf(i18nT('pages.settings.chatPanel.failed_to_load_optimize_prompt_instructions'))).toBe(503)
  })

  it('OptimizerInstructionsSetting.tsx:77 carries the report of patchConfig', async () => {
    stub('kirocrewConfig').mockResolvedValue({ agent: { optimizer_instructions: '' } })
    stub('optimizerInstructions').mockResolvedValue({ framing: 'F ', default_instructions: 'D', max_chars: 1000 })
    stub('patchConfig').mockRejectedValue(gatewayFailure(409, '/api/config/kirocrew'))
    renderWithProviders(<OptimizerInstructionsSetting />)
    const box = await screen.findByRole('textbox')
    fireEvent.change(box, { target: { value: 'be brief' } })
    const save = screen.getByRole('button', { name: i18nT('pages.settings.promptInstructionsEditor.save') })
    await waitFor(() => expect(save).not.toBeDisabled())
    fireEvent.click(save)
    expect(await reportStatusOf(i18nT('pages.settings.chatPanel.failed_to_save_optimize_prompt_instructions'))).toBe(409)
  })

  it('WebhooksPanel.tsx:92 carries the report of webhooks', async () => {
    stub('webhooks').mockRejectedValue(gatewayFailure(502, '/api/webhooks'))
    renderWithProviders(<WebhooksPanel />)
    expect(await reportStatusOf(i18nT('pages.settings.webhooksPanel.could_not_read_webhook_status'))).toBe(502)
  })

  it('SecurityPanelSshAgent.tsx:321 carries the report of sshAgentConsent', async () => {
    stub('sshAgentConsent').mockRejectedValue(gatewayFailure(503, '/api/ssh-agent/consent'))
    renderWithProviders(<SshAgentConsentCard />)
    expect(await reportStatusOf(i18nT('pages.settings.securityPanel.ssh_agent_load_failed'))).toBe(503)
  })

  it('SecurityPanelSshAgent.tsx:324 carries the report of grantSshAgentConsent', async () => {
    stub('sshAgentConsent').mockResolvedValue({
      granted: false, granted_at: null, socket_present: true, forwarded_without_consent: false,
    })
    stub('grantSshAgentConsent').mockRejectedValue(gatewayFailure(409, '/api/ssh-agent/consent'))
    renderWithProviders(<SshAgentConsentCard />)
    const allow = await screen.findByTestId('ssh-agent-allow')
    await waitFor(() => expect(allow).not.toBeDisabled())
    fireEvent.click(allow)
    expect(await reportStatusOf(i18nT('pages.settings.securityPanel.ssh_agent_save_failed'))).toBe(409)
  })

  it('IMessagePanel.tsx:191 carries the report of getIMessageConfig', async () => {
    stub('getIMessageConfig').mockRejectedValue(gatewayFailure(500, '/api/imessage/config'))
    renderWithProviders(<IMessagePanel />)
    expect(await reportStatusOf(i18nT('pages.settings.iMessagePanel.cannot_load'))).toBe(500)
  })

  it('knowledge/SettingsTab.tsx:192 carries the report of patchConfig', async () => {
    stub('kirocrewConfig').mockResolvedValue({ agent: { model: 'auto' }, knowledge: { auto_add_documents: false } })
    stub('models').mockResolvedValue([{ model_name: 'auto' }])
    stub('patchConfig').mockRejectedValue(gatewayFailure(409, '/api/config/kirocrew'))
    renderWithProviders(<KnowledgeSettingsTab />)
    const toggle = (await screen.findAllByRole('switch'))[0]
    await waitFor(() => expect(toggle).not.toBeDisabled())
    fireEvent.click(toggle)
    expect(await reportStatusOf(i18nT('pages.knowledge.settings.save_failed'))).toBe(409)
  })

  it('EnrollAsBotDialog.tsx:161 carries the report of kirocrewAgents', async () => {
    stub('kirocrewAgents').mockRejectedValue(gatewayFailure(502, '/api/agents'))
    renderWithProviders(
      <EnrollAsBotDialog agent="helper" agentNames={['helper']} onCreated={() => {}} onEnrolled={() => {}} onClose={() => {}} />,
    )
    expect(await reportStatusOf(i18nT('pages.overview.agentTemplatesTab.enroll_roster_failed'))).toBe(502)
  })

  it('AutoNudgePopover.tsx:837 carries the report of crons', async () => {
    stub('crons').mockRejectedValue(gatewayFailure(500, '/api/crons'))
    renderWithProviders(
      <AutoNudgePopover slotKey="chat-1-100" loop={null} open onOpenChange={() => {}} onChange={() => {}} onFired={() => {}} />,
    )
    expect(await reportStatusOf(i18nT('components.autoNudgePopover.watches_load_failed'))).toBe(500)
  })

  describe('ChatPane', () => {
    function renderPane(slot: Record<string, unknown>) {
      const store = createConnectedTestStore({
        dashboard: {
          slots: [{ key: 'member-helper', messages: 0, running: false, mode: '', agent: 'helper', pending_approval: false, waiting_for_input: false, ...slot }],
        } as unknown as RootState['dashboard'],
      })
      // The pane's other reads, answered the way ChatPane.sessionModelList.test.tsx answers them.
      const quiet: Record<string, unknown> = {
        chatSlots: [],
        chatSlotDetail: { messages: [], running: false, has_more: false, total: 0 },
        dashboardConfig: {},
        models: [{ model_name: 'auto' }, { model_name: 'claude-opus-5-5' }],
        agentDetail: {},
        workspaces: { workspaces: [] },
        spawnList: { agents: [] },
      }
      for (const [name, value] of Object.entries(quiet)) {
        if (name in api) stub(name as ApiKey).mockResolvedValue(value)
      }
      renderWithProviders(<ChatPane slotKey="member-helper" />, { store, queryDefaults: { retryDelay: 0 } })
    }

    it('ChatPane.tsx:1409 carries the report of chatSlotSelectionCapabilities', async () => {
      stub('kirocrewConfig').mockResolvedValue({ agent: { model: 'auto' } })
      stub('agentResolvedModel').mockResolvedValue({ model: 'auto', pinned: false })
      stub('chatSlotSelectionCapabilities').mockRejectedValue(gatewayFailure(500, '/api/chat/slots/member-helper/selection-capabilities'))
      renderPane({ model: 'claude-opus-5-5' })
      expect(await reportStatusOf(i18nT('pages.chatPage.effort_options_unavailable'), 'notice', 'chat-pane-effort-capabilities-error')).toBe(500)
    })

    it('ChatPane.tsx:1418 carries the report of agentResolvedModel', async () => {
      stub('kirocrewConfig').mockResolvedValue({ agent: { model: 'auto' } })
      stub('agentResolvedModel').mockRejectedValue(gatewayFailure(409, '/api/agents/resolved-model?agent=helper'))
      stub('chatSlotSelectionCapabilities').mockResolvedValue({ known: false })
      renderPane({ model: '' })
      expect(await reportStatusOf(i18nT('pages.settings.chatPanel.failed_to_load_config'), 'notice', 'chat-pane-model-default-error')).toBe(409)
    })
  })

  describe('FirstRunHarnessSetup', () => {
    const WAIT = { timeout: 10_000 }
    const kiroInstalled = probe({ id: 'kiro', policy_id: 'kiro', installed: 'installed', independent_setup: false })
    const strands = probe({ id: 'strands', policy_id: 'strands', installed: 'installed', independent_setup: true })

    beforeEach(() => {
      emptySchemaFetch()
      stub('kasBundleStatus').mockResolvedValue({ enabled: true, engine_choice: 'engine' })
      stub('kirocrewConfig').mockResolvedValue({ agent: { acp_backend: 'kas' } })
      stub('patchConfig').mockResolvedValue({})
      stub('kasLoginStatus').mockResolvedValue({ authenticated: false, provider: null, identity: null, transport: 'loopback' })
      stub('acpBackends').mockResolvedValue({ backends: [kiroInstalled, strands] })
    })

    it('FirstRunHarnessSetup.tsx:316 carries the report of kiroPrerequisite', async () => {
      stub('kiroPrerequisite').mockRejectedValue(gatewayFailure(503, '/api/kiro-prerequisite'))
      renderWithProviders(<FirstRunHarnessSetup status={status({ installed: true, authenticated: false })} onDone={() => {}} />, { outsideApp: true })
      fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
      fireEvent.click(await screen.findByRole('radio', { name: /Kiro CLI/ }, WAIT))
      const next = screen.getByTestId('harness-setup-continue')
      await waitFor(() => expect(next).not.toBeDisabled(), WAIT)
      fireEvent.click(next)
      fireEvent.click(await screen.findByRole('button', { name: i18nT('components.kiroPrerequisiteGate.check_sign_in_again') }, WAIT))
      expect(await reportStatusOf(i18nT('components.kiroPrerequisiteGate.could_not_check_kiro_cli'))).toBe(503)
    })

    it('FirstRunHarnessSetup.tsx:461 carries the report of kasBundleStatus', async () => {
      stub('kasBundleStatus').mockRejectedValue(gatewayFailure(500, '/api/kas-bundle'))
      renderWithProviders(<FirstRunHarnessSetup status={status()} onDone={() => {}} />, { outsideApp: true })
      await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT)
      expect(await reportStatusOf(i18nT('components.firstRunHarnessSetup.setup_read_failed'), 'notice', 'harness-setup-read-error')).toBe(500)
    })

    it('FirstRunHarnessSetup.tsx:533 carries the report of kirocrewConfig', async () => {
      stub('kirocrewConfig').mockRejectedValue(gatewayFailure(409, '/api/config/kirocrew'))
      renderWithProviders(<FirstRunHarnessSetup status={status()} onDone={() => {}} />, { outsideApp: true })
      const bring = await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT)
      const since = seenNotices().length
      fireEvent.click(bring)
      await screen.findByTestId('harness-setup-without-sign-in', {}, WAIT)
      expect(await reportStatusOf(i18nT('components.firstRunHarnessSetup.setup_read_failed'), 'notice', 'harness-setup-read-error', since)).toBe(409)
    })

    it('FirstRunHarnessSetup.tsx:544 carries the report of acpBackends', async () => {
      stub('acpBackends').mockRejectedValue(gatewayFailure(502, '/api/acp-backends'))
      renderWithProviders(<FirstRunHarnessSetup status={status()} onDone={() => {}} />, { outsideApp: true })
      fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
      expect(await reportStatusOf(i18nT('components.kiroPrerequisiteGate.other_agents_unavailable'))).toBe(502)
    })

    it('FirstRunHarnessSetup.tsx:609 carries the report of kiroPrerequisite', async () => {
      stub('kiroPrerequisite').mockRejectedValue(gatewayFailure(500, '/api/kiro-prerequisite'))
      renderWithProviders(<FirstRunHarnessSetup status={status({ installed: false })} onDone={() => {}} />, { outsideApp: true })
      fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
      fireEvent.click(await screen.findByRole('radio', { name: /Kiro CLI/ }, WAIT))
      fireEvent.click(await screen.findByTestId('harness-setup-check-again', {}, WAIT))
      expect(await reportStatusOf(i18nT('components.firstRunHarnessSetup.recheck_failed', { name: i18nT('pages.developer.kasBundleCard.engine_kiro_cli') }))).toBe(500)
    })
  })

  it('KeptAppPages.tsx:252 carries the report of getApp', async () => {
    const record = { name: 'a', displayName: 'a', enabled: true, manifest: { ui: { entry: 'index.mjs' } } }
    function RoutedApp() {
      return <InstalledAppSurface app={record as never} requestedName="a" />
    }
    function GoChat() {
      const navigate = useNavigate()
      return <button type="button" onClick={() => navigate('/chat')}>go-chat</button>
    }
    stub('getApp').mockRejectedValue(gatewayFailure(503, '/api/apps/a'))
    renderWithProviders(
      <NavigationLeaveGuardProvider>
        <KeptAppPagesProvider>
          <Routes>
            <Route path="/apps/:name" element={<RoutedApp />} />
            <Route path="/chat" element={<div data-testid="chat-page" />} />
          </Routes>
          <GoChat />
        </KeptAppPagesProvider>
      </NavigationLeaveGuardProvider>,
      { route: '/apps/a' },
    )
    await screen.findByTestId('kept-probe')
    fireEvent.click(screen.getByText('go-chat'))
    expect(await reportStatusOf(i18nT('components.keptAppPages.status_check_failed', { name: 'a', error: 'gateway 503' }))).toBe(503)
  })

  describe('sessionCleanup', () => {
    const slots = [{ key: 'old-1', running: false } as Slot]
    function CleanupPanel() {
      const queryClient = useQueryClient()
      const dispatch = useDispatch()
      const sessionCleanup = useSessionCleanup({ cleanupOpen: true, setCleanupOpen: () => {}, activeSlot: null, dispatch: dispatch as never, queryClient })
      return <>{renderSessionCleanupPanel({ localSlots: slots, queryClient, setCleanupOpen: () => {}, sessionCleanup } as unknown as SidebarScope)}</>
    }

    it('sessionCleanup.tsx:95 carries the report of cleanupSessions (preview)', async () => {
      stub('cleanupSessions').mockRejectedValue(gatewayFailure(502, '/api/chat/slots/cleanup'))
      renderWithProviders(<CleanupPanel />)
      expect(await reportStatusOf(i18nT('pages.chatSidebar.failed_to_load_preview'))).toBe(502)
    })

    it('sessionCleanup.tsx:133 carries the report of cleanupSessions (archive)', async () => {
      stub('cleanupSessions').mockImplementation(((_days: number, _active?: string, dryRun?: boolean) => (dryRun
        ? Promise.resolve({ ok: true, archived: 0, keys: ['old-1'], failed: [], dry_run: true })
        : Promise.reject(gatewayFailure(409, '/api/chat/slots/cleanup')))) as never)
      renderWithProviders(<CleanupPanel />)
      const archive = await screen.findByRole('button', { name: i18nT('pages.chatSidebar.archive_session', { count: 1 }) })
      await waitFor(() => expect(archive).not.toBeDisabled())
      fireEvent.click(archive)
      expect(await reportStatusOf('gateway 409', 'notice', 'cleanup-error')).toBe(409)
    })
  })

  it('BrowserLiveCardViews.tsx:404 carries the report of browserLiveRecordings', async () => {
    stub('browserLiveRecordings').mockRejectedValue(gatewayFailure(500, '/api/browser/live/s1/recordings'))
    const turn = {
      sessionKey: 's1', turnId: 't1', state: 'done', url: 'https://example.com/', title: 'Example', browser: null, headless: true,
      step: null, steps: [], rung: 0, fps: 0, detail: '', startedAt: 0, endedAt: 1000, serverClock: true, hasFrame: false,
      ring: undefined, controlError: '', turnOver: true, tab: 'closed', log: [], loop: null, handbackOptions: [], ask: null,
    } as unknown as BrowserLiveTurn
    renderWithProviders(
      <BrowserLiveDoneRow turn={turn} onScreen canvasRef={createRef()} onReplay={() => {}} onOpenInBrowser={() => {}} canOpenLive={false} onOpenLive={() => {}} />,
    )
    expect(await reportStatusOf(i18nT('pages.chat.browserLiveCard.recording_load_failed'))).toBe(500)
  })

  it('SourcesList.tsx:1021 carries the report of dashboardConfig', async () => {
    stub('dashboardConfig').mockRejectedValue(gatewayFailure(503, '/api/dashboard/config'))
    vi.stubGlobal('fetch', vi.fn(async () => new Response('[]', { status: 200, headers: { 'Content-Type': 'application/json' } })))
    renderWithProviders(
      <SourcesList onIngest={() => {}} uploadNamespace="default" setUploadNamespace={() => {}} namespaces={['default']} ingestionJobs={[]} supportedFormatsDisplay=".md" />,
    )
    fireEvent.click(await screen.findByText('+ Add Source'))
    expect(await reportStatusOf(i18nT('pages.knowledge.sourcesList.max_file_size_unavailable'))).toBe(503)
  })

  it('SecurityPanelDeniedCommands.tsx:626 carries the report of deniedCommands', async () => {
    stub('deniedCommands').mockRejectedValue(gatewayFailure(502, '/api/security/denied-commands'))
    renderWithProviders(<DeniedCommandsSection draft="" onDraftChange={() => {}} noteDraft="" onNoteDraftChange={() => {}} />)
    expect(await reportStatusOf(i18nT('pages.settings.securityPanel.denied_commands_load_failed'))).toBe(502)
  })
})

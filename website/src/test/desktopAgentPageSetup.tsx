/**
 * The dictation engine fake, the module stubs, the shell bridge fake and the
 * helpers that the desktop agent panel's page tests share
 * (`DesktopAgentPage.test.tsx`, `DesktopAgentPage.sending.test.tsx`). Each
 * imports this module first, ahead of every page module: vitest hoists the
 * vi.mock factories below, so they are registered before any module they stub
 * loads.
 *
 * The dictation engine is a fake that keeps `recording` and its setup state in
 * React state, so a start or a stop re-renders the panel the way the real
 * engine does. With STT off it opens its setup state and records nothing, as
 * the real `startVoice` does.
 */
import { expect, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'

const fx = vi.hoisted(() => ({
  startVoice: vi.fn(),
  stopVoice: vi.fn(),
  disarmForSend: vi.fn(),
  host: null as null | { setInput: (v: string) => void; onAutoSubmit: () => void },
  speakText: vi.fn(),
  sendTurn: vi.fn(),
  sttReady: true,
  sttReason: 'disabled' as 'disabled' | 'unavailable',
  voiceError: null as string | null,
  approval: {} as Record<string, unknown>,
  handleApprovalAction: vi.fn(),
  setApprovalNotice: vi.fn(),
  forwardToMain: vi.fn(),
}))

vi.mock('@radix-ui/react-dropdown-menu', async () => await import('./__mocks__/@radix-ui/react-dropdown-menu'))
// The raised-by label reads the Shared Crew decisions; this file is about the panel.
vi.mock('../pages/chat/shared-crew/useRaisedBy', () => ({ useRaisedBy: () => '' }))
vi.mock('../utils/filePopout', async importOriginal => ({
  ...await importOriginal<typeof import('../utils/filePopout')>(),
  forwardToMain: (...args: unknown[]) => fx.forwardToMain(...args),
}))

vi.mock('../chat-core/composer/useComposerVoice', async () => {
  const React = await import('react')
  return {
    useComposerVoice: (host: { setInput: (v: string) => void; onAutoSubmit: () => void }) => {
      const [recording, setRecording] = React.useState(false)
      const [setupOpen, setSetupOpen] = React.useState(false)
      fx.host = host
      const startVoice = React.useCallback(async () => {
        fx.startVoice()
        if (!fx.sttReady) { setSetupOpen(true); return }
        setRecording(true)
      }, [])
      const stopVoice = React.useCallback((intent?: string) => { fx.stopVoice(intent); setRecording(false) }, [])
      return {
        startVoice,
        stopVoice,
        disarmForSend: fx.disarmForSend,
        noteComposerValue: () => {},
        noteUserInput: () => {},
        voice: { recording, error: fx.voiceError },
        voiceOwned: true,
        sttReady: fx.sttReady,
        setup: { open: setupOpen, setOpen: setSetupOpen, reason: fx.sttReason },
      }
    },
  }
})
vi.mock('../chat-core/transport/sendTurn', () => ({
  sendTurn: (...args: unknown[]) => fx.sendTurn(...args),
  holdForStop: () => new AbortController(),
  abortPendingSends: () => false,
  mintSendId: () => 'send-1',
}))
vi.mock('../hooks/useOwnSlotChat', () => ({
  useOwnSlotChat: () => ({ showChat: true, failure: null, retry: () => {} }),
}))
vi.mock('../components/chat-input/approval', async () => {
  const { useAppSelector } = await import('../store')
  const { selectSlotPendingApproval } = await import('../store/chatSlice')
  return {
    approvalBtnClass: '',
    useToolApproval: ({ slotId }: { slotId: string | null }) => ({
      // The card the chat's store holds, as the real hook reads it.
      pendingApproval: useAppSelector(s => selectSlotPendingApproval(s, slotId)),
      approvalNotice: null,
      approvalNoticeKind: 'status',
      approvalLabel: '',
      approvalSubmitting: false,
      approvalDenyRule: '',
      approvalDenyFamily: '',
      approvalDenyDetail: '',
      approvalDenyCommand: '',
      handleApprovalAction: fx.handleApprovalAction,
      setApprovalNotice: fx.setApprovalNotice,
      ...fx.approval,
    }),
  }
})
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div>{content}</div>,
}))
vi.mock('../pages/chat/speakReply', () => ({
  speakText: (...args: unknown[]) => fx.speakText(...args),
}))

export { fx }

import { api } from '../api/client'
import type { DesktopAgentState } from '../api/client/browserAndComputerUse'
import { createTestStore, renderWithProviders } from './helpers'
import { selectSlotMessages } from '../store/chatSlice'
import { i18nT } from '../i18n/t'
import DesktopAgentPage from '../pages/desktop-agent/DesktopAgentPage'
import { INPUT_MODE_STORAGE_KEY, UNSENT_WORDS_STORAGE_KEY } from '../pages/desktop-agent/useDesktopAgentPanel'

export const state = (run: DesktopAgentState['run']['state'], extra: Partial<DesktopAgentState> = {}): DesktopAgentState => ({
  available: true,
  reason: '',
  screenshots: false,
  speak_replies: false,
  slot: 'desktop-1',
  session_key: 'session-1',
  run: { state: run, reason: '', target_app: run === 'running' ? 'Calculator' : '' },
  ...extra,
})

export type Bridge = {
  [K in keyof DesktopAgentAPI]-?: ReturnType<typeof vi.fn>
}

export let bridge: Bridge
export let shortcut: () => void = () => {}
export let summon: () => void = () => {}
export let shellStop: () => void = () => {}
export const calls: string[] = []
/** The chat's answer to a send unless a test says otherwise: dispatched. */
export const sendDispatched = async () => { calls.push('sendTurn'); return { status: 'dispatched', body: {} } }

export type Report = { live: boolean; listening: boolean }

/** The shell's answer to each state report: by default it takes every one. */
export function installBridge(mic: DesktopAgentMicStatus = 'granted', answerReport: (state: Report) => Promise<boolean> = async () => true) {
  bridge = {
    getConfig: vi.fn(async () => ({ enabled: true, hotkey: 'Alt+Space', suggested: 'Alt+Space', offered: true })),
    setConfig: vi.fn(async () => ({ ok: true, error: '' })),
    openAskApp: vi.fn(async () => true),
    onShortcut: vi.fn((cb: () => void) => { shortcut = cb; return () => {} }),
    onSummon: vi.fn((cb: () => void) => { summon = cb; return () => {} }),
    reportState: vi.fn(answerReport),
    hidePanel: vi.fn(),
    getMicStatus: vi.fn(async () => mic),
    askMic: vi.fn(async () => ({ granted: true, error: '' })),
    onShellStop: vi.fn((cb: () => void) => { shellStop = cb; return () => {} }),
    onStopOtherVoice: vi.fn(() => () => {}),
    claimMic: vi.fn(() => { calls.push('claimMic') }),
    setPanelSize: vi.fn(),
  }
  window.desktopAgentAPI = bridge as unknown as DesktopAgentAPI
}

/** The panel page on `initial`; `queryDefaults` replaces the test client's
 *  query defaults (the app's own, for a case that depends on staleness). */
export function mount(initial: DesktopAgentState, store = createTestStore(), queryDefaults?: Record<string, unknown>) {
  vi.spyOn(api, 'getDesktopAgentState').mockResolvedValue(initial)
  return renderWithProviders(<DesktopAgentPage />, { route: '/desktop-agent', store, queryDefaults })
}

export const SLOT = 'desktop-1'
export const sendFailed = () => i18nT('desktopAgent.panel.send_failed')
export const panel = () => screen.getByTestId('desktop-agent-panel')
export const field = () => screen.getByTestId('desktop-agent-field') as HTMLInputElement
export const type = (text: string) => fireEvent.change(field(), { target: { value: text } })
export const enter = () => fireEvent.keyDown(field(), { key: 'Enter', code: 'Enter' })
export const press = (init: KeyboardEventInit) => act(() => { document.body.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init })) })
export const escape = () => press({ key: 'Escape', code: 'Escape' })
export const commandD = () => press({ key: 'd', code: 'KeyD', metaKey: true })
/** The panel has its State. */
export const ready = () => waitFor(() => expect(panel()).toHaveAttribute('data-ready', 'true'))
/** The face the panel shows: `pill`, `mark` or `island`. */
export const viewIs = (view: string) => waitFor(() => expect(panel()).toHaveAttribute('data-view', view))
/** A primary press and release on *el* and no `click`, as when the browser drops it. */
export const pressOn = (el: Element) => { fireEvent.pointerDown(el, { pointerId: 1, button: 0 }); fireEvent.pointerUp(el, { pointerId: 1, button: 0 }) }
/** Opens the run's mark into the island. */
export async function openIsland() {
  fireEvent.click(await screen.findByTestId('desktop-agent-mark'))
  await viewIs('island')
}
export const tool = (id: string, extra: Record<string, unknown> = {}) => ({
  role: 'tool', content: 'Tool: computer_click', cls: 'msg msg-t',
  meta: { tool_name: 'computer_click', tool_call_id: id, input: { app: 'Notes' }, ...extra },
})
export const reply = (content: string) => ({ role: 'assistant', content, cls: 'msg msg-a' })
export const userRow = (store: ReturnType<typeof createTestStore>) => selectSlotMessages(store.getState(), SLOT).find(m => m.role === 'user')
/** A store whose desktop chat has a turn running. */
export const runningStore = () => {
  const base = createTestStore().getState()
  return createTestStore({ ...base, chat: { ...base.chat, slotRun: { [SLOT]: { state: 'streaming' } } } } as never)
}

/** A case's fresh start, for `beforeEach`: every fake reset, the gateway's
 *  answers stubbed, and a shell that takes every report. */
export function resetDesktopAgentPageCase() {
  calls.length = 0
  fx.sttReady = true
  fx.sttReason = 'disabled'
  fx.voiceError = null
  fx.approval = {}
  fx.handleApprovalAction.mockReset()
  fx.setApprovalNotice.mockReset()
  fx.forwardToMain.mockReset()
  fx.startVoice.mockReset().mockImplementation(() => { calls.push('startVoice') })
  fx.stopVoice.mockReset()
  fx.disarmForSend.mockReset()
  fx.speakText.mockReset()
  fx.sendTurn.mockReset().mockImplementation(sendDispatched)
  vi.spyOn(api, 'summonDesktopAgent').mockImplementation(async () => { calls.push('summon'); return { front_app: null } })
  vi.spyOn(api, 'askDesktopAgent').mockImplementation(async () => { calls.push('ask'); return { ok: true, slot: SLOT, session_key: 'session-1' } })
  vi.spyOn(api, 'stopDesktopAgent').mockImplementation(async () => { calls.push('stop'); return state('stopped') })
  vi.spyOn(api, 'pauseDesktopAgent').mockResolvedValue(state('paused'))
  vi.spyOn(api, 'resumeDesktopAgent').mockResolvedValue(state('running'))
  vi.spyOn(api, 'noteDesktopAgentPanelInput').mockResolvedValue({ ok: true })
  installBridge()
}

/** A case's end, for `afterEach`. */
export function endDesktopAgentPageCase() {
  delete window.desktopAgentAPI
  localStorage.removeItem(INPUT_MODE_STORAGE_KEY)
  localStorage.removeItem(UNSENT_WORDS_STORAGE_KEY)
  vi.restoreAllMocks()
}

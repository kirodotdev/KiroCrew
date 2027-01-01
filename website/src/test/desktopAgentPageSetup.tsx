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
import type { ReactNode } from 'react'
import { expect, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'

const fx = vi.hoisted(() => ({
  startVoice: vi.fn(),
  stopVoice: vi.fn(),
  cancelVoice: vi.fn(),
  cutUtterance: vi.fn(),
  disarmForSend: vi.fn(),
  host: null as null | { inputRef: { current: string }; setInput: (v: string) => void; onAutoSubmit: (nextBegan?: boolean, beganAt?: number) => void },
  /** Ends or starts the fake's capture from outside, as the transport would. */
  setRecording: null as null | ((v: boolean) => void),
  stopSpeaking: vi.fn(),
  sendTurn: vi.fn(),
  sttReady: true,
  /** The speech settings were read. */
  sttKnown: true,
  /** `stt.streaming`: only a stream can carry a hands-free session. */
  streaming: true,
  sttReason: 'disabled' as 'disabled' | 'unavailable',
  sttNotice: null as { reason: string | null; error: boolean; action: { kind: 'login'; label: string } | null } | null,
  voiceError: null as string | null,
  /** The stream's code for it (`useVoiceInput.errorCode`). */
  voiceErrorCode: '',
  /** The microphone's level, 0 to 1. */
  level: 0,
  /** Whether the window took the page's first size: true here, where nothing is
   *  laid out to measure; null leaves it to the page's own fit. */
  placed: true as boolean | null,
  /** The face waits out of view for the window's room. */
  held: false,
  /** The person attends to the panel, and asked for it, whatever the pointer
   *  and the keys do: these cases are about the faces. false leaves it to the
   *  page's own `useAttention`, whose panel is an icon until then. */
  attends: true,
  /** How the fake's next start fails, as the engine can for a microphone that
   *  opened with no audio track: it reports the error and records nothing, or
   *  it rejects. */
  startFails: null as null | 'error' | 'reject',
  approval: {} as Record<string, unknown>,
  /** What the page last told the approval hook of the notice's clock. */
  noticeWaits: undefined as boolean | undefined,
  handleApprovalAction: vi.fn(),
  setApprovalNotice: vi.fn(),
  forwardToMain: vi.fn(),
  /** A release waits for its transcript, to send it (`sendWaits`). */
  sendWaits: false,
  /** The panel opens its chat in the store, as it does in the app; else the chat is there. */
  opensChat: false,
  /** A model rewrote what the voice writes (`DictationWriteRun.polished`). */
  polished: false,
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
  const { i18nT: t } = await import('../i18n/t')
  type Host = { inputRef: { current: string }; setInput: (v: string) => void; onAutoSubmit: (nextBegan?: boolean, beganAt?: number) => void }
  return {
    useComposerVoice: (host: Host) => {
      const [recording, setRecording] = React.useState(false)
      const [setupOpen, setSetupOpen] = React.useState(false)
      /** Why the last start failed, or null: state, as the engine's error is,
       *  so no render that commits nothing reads it. */
      const [startError, setStartError] = React.useState<string | null>(null)
      // The voice's run of writes, as the real hook records it: a test's
      // `fx.host.setInput` is the voice writing the field, at its end, so the
      // recognizer's words a write carries are what follows the run's start.
      const run = React.useRef<{ value: string; from: string | null; words: string; polished: boolean } | null>(null)
      fx.host = {
        ...host,
        setInput: (value: string) => {
          const before = host.inputRef.current
          const last = run.current
          const from = last === null ? before : last.value === before ? last.from : null
          if (from !== null && !value.startsWith(from)) throw new Error(`the fake voice writes only at the field's end, not '${value}' over '${from}'`)
          run.current = { value, from, words: from === null ? '' : value.slice(from.length).trim(), polished: fx.polished }
          host.setInput(value)
        },
      }
      fx.setRecording = setRecording
      const startVoice = React.useCallback(async (opts?: { duplex?: boolean }) => {
        fx.startVoice(opts)
        if (!fx.sttReady) { setSetupOpen(true); return }
        // A start clears the last error, as `useVoiceInput.start` does.
        fx.voiceError = null
        fx.voiceErrorCode = ''
        setStartError(null)
        if (fx.startFails === 'error') {
          setStartError(t('hooks.mic.could_not_start_the_microphone'))
          return
        }
        if (fx.startFails === 'reject') throw new DOMException('MediaStream has no audio track', 'InvalidStateError')
        run.current = null
        setRecording(true)
      }, [])
      const stopVoice = React.useCallback((intent?: string) => { fx.stopVoice(intent); if (intent !== 'send') fx.sendWaits = false; setRecording(false) }, [])
      const cancelVoice = React.useCallback(() => { fx.cancelVoice(); setRecording(false) }, [])
      // A duplex capture is one stream: an utterance's end cuts it, and it records on.
      const cutUtterance = React.useCallback(() => { fx.cutUtterance(); run.current = null; return true }, [])
      const disarmForSend = React.useCallback(() => { fx.disarmForSend(); run.current = null }, [])
      const sendWaits = React.useCallback(() => fx.sendWaits, [])
      const lastWrite = React.useCallback(() => run.current, [])
      return {
        startVoice,
        stopVoice,
        cancelVoice,
        cutUtterance,
        disarmForSend,
        sendWaits,
        lastWrite,
        noteComposerValue: () => {},
        noteUserInput: () => {},
        voice: { recording, transcribing: false, level: fx.level, partial: '', error: fx.voiceError ?? startError, errorCode: fx.voiceErrorCode, streamEnabled: fx.streaming },
        voiceOwned: true,
        sttReady: fx.sttReady,
        sttKnown: fx.sttKnown,
        setup: { open: setupOpen, setOpen: setSetupOpen, reason: fx.sttReason, providerNotice: fx.sttNotice },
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
vi.mock('../hooks/useOwnSlotChat', async importOriginal => {
  const own = await importOriginal<typeof import('../hooks/useOwnSlotChat')>()
  return { useOwnSlotChat: (opts: Parameters<typeof own.useOwnSlotChat>[0]) => (fx.opensChat ? own.useOwnSlotChat(opts) : { showChat: true, failure: null, retry: () => {} }) }
})
vi.mock('../components/chat-input/approval', async () => {
  const { useAppSelector } = await import('../store')
  const { selectSlotPendingApproval } = await import('../store/chatSlice')
  return {
    approvalBtnClass: '',
    useToolApproval: ({ slotId, noticeWaits }: { slotId: string | null; noticeWaits?: boolean }) => {
      fx.noticeWaits = noticeWaits
      // The card the chat's store holds, as the real hook reads it.
      const pendingApproval = useAppSelector(s => selectSlotPendingApproval(s, slotId))
      return {
        pendingApproval,
        approvalKey: pendingApproval?.meta?.approval_id ?? '',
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
      }
    },
  }
})
// A card's arm takes every press at once on these pages; the card tests
// (`DesktopAgentApproval.test.tsx`, `PendingQuestionCard.compact.test.tsx`)
// hold it to its time.
vi.mock('../pages/desktop-agent/useIslandWindow', async importOriginal => {
  const own = await importOriginal<typeof import('../pages/desktop-agent/useIslandWindow')>()
  return { ...own, useIslandFit: (...args: Parameters<typeof own.useIslandFit>) => { const fit = own.useIslandFit(...args); return { ...fit, placed: fx.placed ?? fit.placed, ...(fx.held ? { held: true, check: () => ({ held: true, clamp: null, box: null }) } : undefined) } } }
})
vi.mock('../pages/desktop-agent/useAttention', async importOriginal => {
  const own = await importOriginal<typeof import('../pages/desktop-agent/useAttention')>()
  return { ...own, useAttention: (...args: Parameters<typeof own.useAttention>) => { const attention = own.useAttention(...args); return fx.attends ? { ...attention, attended: true, held: true } : attention } }
})
vi.mock('../components/pressArm', async importOriginal => ({
  ...(await importOriginal<typeof import('../components/pressArm')>()),
  usePressArm: () => ({ ref: () => {}, press: (act: () => void) => act, beside: (act: () => void) => act, ready: () => true, carried: () => false, armed: true, round: 0, held: false }),
  ArmFade: ({ children }: { children: ReactNode }) => <>{children}</>,
}))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div>{content}</div>,
}))
vi.mock('../pages/chat/speakReply', () => ({
  stopSpeaking: () => fx.stopSpeaking(),
}))

export { fx }

import { api } from '../api/client'
import type { DesktopAgentState } from '../api/client/browserAndComputerUse'
import { editField } from './editField'
import { createTestStore, renderWithProviders } from './helpers'
import { appendSlotMessage, selectSlotMessages } from '../store/chatSlice'
import { i18nT } from '../i18n/t'
import { _resetSpoken } from '../lib/spokenLines'
import DesktopAgentPage from '../pages/desktop-agent/DesktopAgentPage'
import { INPUT_MODE_STORAGE_KEY, UNSENT_NEW_CHAT_STORAGE_KEY, UNSENT_WORDS_STORAGE_KEY } from '../pages/desktop-agent/useDesktopAgentPanel'

export const state = (run: DesktopAgentState['run']['state'], extra: Partial<DesktopAgentState> = {}): DesktopAgentState => ({
  available: true,
  reason: '',
  screenshots: false,
  speak_replies: false,
  preview: true,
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
/** The shortcut's first press while only sub-agents work. */
export let openField: () => void = () => {}
export let shellStop: () => void = () => {}
type FirstClick = (at: { down: boolean; x: number; y: number }) => void
/** The click that activated the panel's window went down, or came up, at these CSS pixels. */
export let firstClick: FirstClick = () => {}
export let panelHidden: () => void = () => {}
/** The panel's window shows again. */
export let panelShown: () => void = () => {}
export const calls: string[] = []
/** Whether the panel's window has the keys: the person is in it, not in another app. */
export const windowKeys = { here: true }
/** The chat's answer to a send unless a test says otherwise: dispatched. */
export const sendDispatched = async () => { calls.push('sendTurn'); return { status: 'dispatched', body: {} } }

export type Report = { live: boolean; listening: boolean; tray?: DesktopAgentTrayFace }

/** The shell's answer to each state report: by default it takes every one. */
export function installBridge(mic: DesktopAgentMicStatus = 'granted', answerReport: (state: Report) => Promise<boolean> = async () => true) {
  panelHidden = () => {}
  panelShown = () => {}
  firstClick = () => {}
  bridge = {
    // This shell keeps the panel's top-left corner (preload.js).
    pinsPanelOrigin: true,
    getConfig: vi.fn(async () => ({ enabled: true, hotkey: 'Alt+Space', suggested: 'Alt+Space', offered: true, registered: 'Alt+Space', menuBarIcon: true, stopsOutside: true })),
    setConfig: vi.fn(async () => ({ ok: true, error: '' })),
    openAskApp: vi.fn(async () => true),
    onShortcut: vi.fn((cb: () => void) => { shortcut = cb; return () => {} }),
    onSummon: vi.fn((cb: () => void) => { summon = cb; return () => {} }),
    onOpenField: vi.fn((cb: () => void) => { openField = cb; return () => {} }),
    reportState: vi.fn(answerReport),
    hidePanel: vi.fn(),
    // The keys go to the window the person was in.
    giveKeys: vi.fn(() => { windowKeys.here = false; window.dispatchEvent(new Event('blur')) }),
    pressAgain: vi.fn(async () => true),
    getMicStatus: vi.fn(async () => mic),
    askMic: vi.fn(async () => ({ granted: true, error: '' })),
    onShellStop: vi.fn((cb: () => void) => { shellStop = cb; return () => {} }),
    // The page and its panel hook each listen.
    onPanelHidden: vi.fn((cb: () => void) => { const before = panelHidden; panelHidden = () => { before(); cb() }; return () => { panelHidden = before } }),
    onPanelShown: vi.fn((cb: () => void) => { const before = panelShown; panelShown = () => { before(); cb() }; return () => { panelShown = before } }),
    isPanelShown: vi.fn(async () => true),
    // The page marks it as input, and the surface finds what it is on.
    onFirstClick: vi.fn((cb: FirstClick) => { const before = firstClick; firstClick = at => { before(at); cb(at) }; return () => { firstClick = before } }),
    onStopOtherVoice: vi.fn(() => () => {}),
    claimMic: vi.fn(() => { calls.push('claimMic') }),
    setPanelSize: vi.fn(),
    openInApp: vi.fn(async () => true),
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
export const type = (text: string) => editField(field(), text)
export const enter = () => fireEvent.keyDown(field(), { key: 'Enter', code: 'Enter' })
export const press = (init: KeyboardEventInit) => act(() => { document.body.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init })) })
export const escape = () => press({ key: 'Escape', code: 'Escape' })
export const commandD = () => press({ key: 'd', code: 'KeyD', metaKey: true })
/** The panel has its State. */
export const ready = () => waitFor(() => expect(panel()).toHaveAttribute('data-ready', 'true'))
/** The face the panel shows: `orb` (the icon alone), `mark` (its one line), `pill` (the field) or
 *  `island` (the run, or a card). */
export const viewIs = (view: string) => waitFor(() => expect(panel()).toHaveAttribute('data-view', view))
/** The panel is the icon with the one line beside it: a run is live and nobody attends. */
export const iconRuns = async () => {
  await waitFor(() => expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', 'working'))
  expect(panel()).toHaveAttribute('data-view', 'mark')
}
/** A primary press and release on *el* and no `click`, as when the browser drops it. */
export const pressOn = (el: Element) => { fireEvent.pointerDown(el, { pointerId: 1, button: 0 }); fireEvent.pointerUp(el, { pointerId: 1, button: 0 }) }
export const tool = (id: string, extra: Record<string, unknown> = {}) => ({
  role: 'tool', content: 'Tool: computer_click', cls: 'msg msg-t',
  meta: { tool_name: 'computer_click', tool_call_id: id, input: { app: 'Notes' }, ...extra },
})
export const reply = (content: string) => ({ role: 'assistant', content, cls: 'msg msg-a' })
export const userRow = (store: ReturnType<typeof createTestStore>) => selectSlotMessages(store.getState(), SLOT).find(m => m.role === 'user')
/** The gateway's echo of a steer the panel sent (*payload*, `sendTurn`'s
 *  argument): its user row with the send's id, as `steer_push` draws it. */
export function echoSteer(store: ReturnType<typeof createTestStore>, payload: { slot: string; message: string; meta?: { sendId?: string } }) {
  act(() => {
    store.dispatch(appendSlotMessage({ slot: payload.slot, message: { role: 'user', content: payload.message, cls: 'msg msg-u', meta: { steer: true, sendId: payload.meta?.sendId } } }))
  })
}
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
  fx.sttKnown = true
  fx.streaming = true
  fx.opensChat = false
  _resetSpoken()
  fx.sttReason = 'disabled'
  fx.sttNotice = null
  fx.voiceErrorCode = ''
  fx.level = 0
  fx.voiceError = null
  fx.placed = true
  fx.held = false
  fx.attends = true
  fx.startFails = null
  fx.approval = {}
  fx.handleApprovalAction.mockReset()
  fx.setApprovalNotice.mockReset()
  fx.forwardToMain.mockReset()
  fx.sendWaits = false
  fx.polished = false
  fx.startVoice.mockReset().mockImplementation(() => { calls.push('startVoice') })
  fx.stopVoice.mockReset()
  fx.cancelVoice.mockReset()
  fx.cutUtterance.mockReset()
  fx.disarmForSend.mockReset()
  fx.stopSpeaking.mockReset()
  fx.sendTurn.mockReset().mockImplementation(sendDispatched)
  windowKeys.here = true
  vi.spyOn(document, 'hasFocus').mockImplementation(() => windowKeys.here)
  vi.spyOn(api, 'summonDesktopAgent').mockImplementation(async () => { calls.push('summon'); return { front_app: null } })
  vi.spyOn(api, 'askDesktopAgent').mockImplementation(async () => { calls.push('ask'); return { ok: true, slot: SLOT, session_key: 'session-1', stops: 0 } })
  vi.spyOn(api, 'stopDesktopAgent').mockImplementation(async () => { calls.push('stop'); return { ...state('stopped'), run: { ...state('stopped').run, stops: 1 } } })
  vi.spyOn(api, 'pauseDesktopAgent').mockResolvedValue(state('paused'))
  vi.spyOn(api, 'resumeDesktopAgent').mockResolvedValue(state('running'))
  vi.spyOn(api, 'noteDesktopAgentPanelInput').mockResolvedValue({ ok: true })
  vi.spyOn(api, 'desktopAgentPresses').mockResolvedValue(null)
  installBridge()
}

/** A case's end, for `afterEach`. */
export function endDesktopAgentPageCase() {
  // Here and not only in a case's `finally`, which a case that times out has not reached yet.
  vi.useRealTimers()
  delete window.desktopAgentAPI
  localStorage.removeItem(INPUT_MODE_STORAGE_KEY)
  localStorage.removeItem(UNSENT_WORDS_STORAGE_KEY)
  localStorage.removeItem(UNSENT_NEW_CHAT_STORAGE_KEY)
  vi.restoreAllMocks()
}

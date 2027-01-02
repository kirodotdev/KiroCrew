/**
 * The desktop agent panel's behaviour, apart from how it looks.
 *
 * - The State comes from `GET /api/computer-use/desktop-agent` and every
 *   `desktop_agent_state` frame; the panel window makes the desktop chat its
 *   active chat (`useOwnSlotChat`), so its rows stream into this window.
 * - A send first has the shell take the panel's live report (`reportState`
 *   answers true once the shell applied it), so the run `ask` sets going is
 *   one the shell stops if the panel goes away. A report the shell refused, or
 *   did not answer within `LIVE_ACK_TIMEOUT_MS`, sends nothing: the words stay
 *   in the field with the send-error line. Then the send waits for the newest
 *   summon (the shortcut's or the tray Ask's read of the app in front), since
 *   `ask` seats the app the gateway kept: one that failed, or did not answer
 *   within `SUMMON_WAIT_TIMEOUT_MS`, sends nothing and the words stay with the
 *   send-error line. The next send then starts a summon of its own and waits
 *   for that one, and so does a send whose newest summon no longer names the
 *   app in front (`summonForAsk`). What the summon found selected or open there
 *   (`context`) goes with the send only as the panel showed it and the person left it.
 *   Then the send asks the gateway to ready the desktop chat
 *   (`ask`), and sends the words with the same `sendTurn` every composer uses.
 *   A Stop pressed while the shell's answer, the summon or `ask` is out wins:
 *   nothing is sent and the words stay in the field (the
 *   gateway refuses that `ask` with `desktop_agent_stopped` when the stop
 *   reached it first). A send while the panel has no State yet keeps the chat
 *   `ask` readied and the run it set going until the first State arrives, so
 *   that run keeps its Stop.
 * - A running run reads as done once the chat's turn ended with its reply in
 *   and no sub-agent of it works, as the gateway's own turn end makes it, even
 *   while the State that says so is still on its way. While one works the run is
 *   live: Stop ends all of it, and the field's words are a request that joins it.
 * - One Stop is one stop request. The panel's Stop button sends it. The tray's
 *   Stop and the shortcut pressed during a run are the shell's, which sends it
 *   and tells the panel (`onShellStop`): the panel then only ends its own
 *   listening and sends. Either way the status reads Stopping until the run
 *   is no longer live, and from the press until then no card is answered
 *   here (`cardsOpen`), though the stop request is still on its way.
 * - The shortcut the panel hears: listening sends what was heard, anything
 *   else starts input (listening in voice mode, the field in typing mode). A
 *   shortcut press never asks macOS for the microphone: without the grant the
 *   panel shows the Allow microphone step.
 * - Command+D switches voice and typing. Escape and the panel's close button
 *   (`hidePanel`) hide the panel, Escape only while nothing runs; neither stops a
 *   run. In a hands-free session the button hides at once, where Escape takes two presses
 *   to end the listening: a key can be a stray one, a click on it is not. It
 *   also stops a reply being read, which Escape leaves playing (`closePanel`).
 * - The panel never listens while its window is hidden: whatever hid it, the
 *   shell says so (`onPanelHidden`), and the listening ends as Stop listening
 *   ends it. A reply read aloud stops with a hands-free session; with no
 *   session it plays on, as it does once a finished run's mark fades.
 * - While it listens, the stop beside the field is Stop listening, or Stop
 *   voice while a reply is read aloud, which stops only the reply.
 * - With Speak replies on, the chat's replies are read aloud sentence by
 *   sentence as they stream (`speakRepliesOf`), not once the reply is done.
 *   Every Stop, the shortcut and the mic end the reading, in either mode.
 * - A request made while another works, or right after a Stop, waits its turn at the gateway
 *   (`waits`) and starts by itself: the panel stays with the run that goes on and says how
 *   many wait (`waiting`). A Stop ends those too, and the panel says how many (`cleared`).
 *   Both are the gateway's word. While one waits there is a Stop, with no run going on too
 *   (`stoppable`): nothing is live then, and the run before it reads as it ended.
 * - A question card's answer that resolves no wait is sent like the field's
 *   words, or steers into the turn a native card belongs to. The field's own
 *   words steer into the run's turn while it runs, so the person can guide it.
 * - Every send receipt status has its own ruling (`sendRequest`). A send whose
 *   answer came too late (`response-late`) is neither sent nor failed: its words
 *   come back into the field with a line that delivery is not confirmed, and
 *   the panel reads the State and the chat's slots. A turn that started keeps
 *   the run, and the words leave the field again; no turn releases the hold
 *   through the panel's one Stop. Nothing is ever sent again on its own.
 * - Words a send or steer did not deliver are back in the field with the focus
 *   (`handBack`, `focusField`), so a bare Enter sends them again.
 * - The field's unsent words outlive the panel's document: a quit, a relaunch
 *   or a reload parks them (`UNSENT_WORDS_STORAGE_KEY`), and the next panel
 *   document starts with them in its field, once. With a hands-free session
 *   open, the session says which words those are (`draft`): never an
 *   utterance in progress, which is still being said.
 * - An approval card shows only while the gateway can still hold it: a Stop
 *   the person made rejected it, and a run that ended waits on nothing, so the
 *   chat's own row is settled then, as an `approval_resolved` frame would.
 * - The shortcut sends the field's words with those just heard, but only while
 *   the field is on screen: under a card, how a run ended or a reply being
 *   read it sends the words heard alone, and a draft stays in the field.
 * - A Pause or Resume that did not go through is an error of the run it was
 *   for: once that run is over nothing is left to pause, and it goes.
 * - Every state report carries the menu bar item's face (`tray`), which the
 *   page rules (`orbRuling.ts` `trayFace`) and sets with `setTray`.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import type { DesktopAgentContext, DesktopAgentState } from '../../api/client/browserAndComputerUse'
import type { ToolActivity } from '../../types'
import { useAppDispatch, useAppSelector, useAppStore } from '../../store'
import { slotRowByKey } from '../../store/slotIndex'
import { appendSlotMessage, confirmOptimisticSend, pendingQuestionFor, resolveNativeApprovalRows, resolveOptimisticSteer, selectSendAccepted, selectSendConfirmed, selectSlotMessages, selectSlotPendingApproval, selectSlotSubagentsActive, selectSlotToolLog, selectSlotTurnRunning } from '../../store/chatSlice'
import { abortPendingSends, holdForStop, mintSendId, sendTurn, type SendReceipt, type SendReceiptStatus } from '../../chat-core/transport/sendTurn'
import { applySteerReceipt } from '../../chat-core/transport/steerReceipt'
import { isOwnInput, newOwnDraft, useOwnDraft } from '../../chat-core/composer/ownDraft'
import { useComposerVoice } from '../../chat-core/composer/useComposerVoice'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { useOwnSlotChat } from '../../hooks/useOwnSlotChat'
import { desktopAgentBridge, useDesktopAgentState } from '../../hooks/useDesktopAgent'
import { DESKTOP_AGENT_STATE_QUERY_KEY, readDesktopAgentState } from '../../api/desktopAgentStateQuery'
import { chordLetter } from '../../lib/shortcutRegistry'
import { safeGetItem, safeRemoveItem, safeSetItem } from '../../utils/safeStorage'
import { forwardToMain } from '../../utils/filePopout'
import { AWAY_ATTR } from '../../components/pressArm'
import { settingsPath } from '../../components/settingsPath'
import { CODE_PROVIDER_UNAVAILABLE } from '../../lib/sttProviders'
import { speechProviderRefusal } from '../../lib/speechProviders'
import { answerRestoredNotice } from '../../utils/questionAnswers'
import { stopSpeaking } from '../chat/speakReply'
import { speakRepliesOf } from '../../lib/autoSpeakSlots'
import { desktopAgentFeed, type DesktopAgentFeed } from './desktopAgentSteps'
import type { TrayFace } from './orbRuling'
import { setDuplexPicked } from '../../lib/duplexVoice'
import { useEnterOnceShown } from './useEnterOnceShown'
import { useHandsFreeSession } from './useHandsFreeSession'
import { useLiveConversation } from './useLiveConversation'
import { afterFieldText, beforePhrases, type ParkedPhrases } from './handsFree'
import { opensTurn } from '../chat/RecoveryCard'
import { i18nT } from '../../i18n/t'

export type DesktopAgentInputMode = 'voice' | 'typing'

export const INPUT_MODE_STORAGE_KEY = 'mc-desktop-agent-input'
/** The request field's unsent words while no panel document holds them: the
 *  document going away (a quit, a relaunch such as the Permissions card's
 *  Restart Kiro Crew, a reload) parks them here, and the next panel document
 *  takes them back into its field once. */
export const UNSENT_WORDS_STORAGE_KEY = 'mc-desktop-agent-unsent'
/** Set beside the words when they were typed after New, for a chat of their own. */
export const UNSENT_NEW_CHAT_STORAGE_KEY = 'mc-desktop-agent-unsent-new'

/** The panel's mode toggle, matched on the letter the layout types. */
export const MODE_TOGGLE_LETTER = 'd'

/** Who hears the person by *state*, whether it talks by itself, and the number that changes with the
 *  AWS account it runs in. */
const pickedVoice = (state: DesktopAgentState | null) => `${state?.duplex_voice ?? ''} ${state?.voice_converses === true} ${state?.voice_consent ?? 0}`

/** What the summon found, as the panel shows it. `settled`: the person took a chip out, and
 *  no read adds to this draft until it is sent, cleared or replaced by New. */
type PanelContext = DesktopAgentContext & { settled?: boolean }
/** Nothing goes along with this draft any more. */
const NOTHING_GOES: PanelContext = { id: '', read: 0, selection: false, document: '', settled: true }
const EMPTY_FEED: DesktopAgentFeed = { steps: [], reply: '', replyLast: false, streaming: false }
const NO_LOG: ToolActivity[] = []
/** Marks a request field that other words stand in for: mounted, off the
 *  screen. */
const OUT_OF_VIEW_ATTR = 'data-out-of-view'
export const OUT_OF_VIEW = { [OUT_OF_VIEW_ATTR]: '' }
/** That mark, or the surface's on a face that waits, unseen, for the window's room. */
const HIDES_FIELD = `[${OUT_OF_VIEW_ATTR}], [${AWAY_ATTR}]`
const inSight = (field: HTMLElement | null) => field !== null && !field.closest(HIDES_FIELD)
/** The field takes the keys where it is laid out: the surface clips its face
 *  while it grows from the orb, and a focus that scrolled the field into view
 *  would slide the ghost out of the orb. */
const FIELD_FOCUS: FocusOptions = { preventScroll: true }
/** The run reason a Computer Use turned off gives: that stop leaves the turn, and
 *  any card it waits on, to the gateway. */
const REASON_COMPUTER_USE_OFF = 'computer_use_off'

/** The `ask` refusal that means a Stop got there first: no error to show. */
export const ASK_STOPPED = 'desktop_agent_stopped'

/** How long a send waits for the shell to take the panel's live report before
 *  it gives up unsent. The shell's gate probes who holds the gateway's port
 *  first, which answers well within this. */
export const LIVE_ACK_TIMEOUT_MS = 5_000

/** How long a send waits for the newest summon (the gateway's read of the app
 *  in front) to answer before it gives up unsent. That read takes well under a
 *  second unless an app in front stops answering accessibility calls. */
export const SUMMON_WAIT_TIMEOUT_MS = 10_000

/** Resolve whether *summon* (true once it answered, false once it failed)
 *  answered within `SUMMON_WAIT_TIMEOUT_MS`. Never rejects. */
function summonAnsweredInTime(summon: Promise<boolean>): Promise<boolean> {
  return new Promise(resolve => {
    const timer = setTimeout(() => resolve(false), SUMMON_WAIT_TIMEOUT_MS)
    void summon.then(answered => {
      clearTimeout(timer)
      resolve(answered)
    })
  })
}

/** Report the panel live to the shell, and resolve whether the shell applied
 *  that report within `LIVE_ACK_TIMEOUT_MS`. Only an answer of true counts: no
 *  bridge, a refusal, a throw or no answer in time is false. Never rejects. *show*: the app
 *  brings a hidden panel up with it. */
export function shellTookLive(bridge: DesktopAgentAPI | undefined, listening: boolean, show = false): Promise<boolean> {
  if (!bridge) return Promise.resolve(false)
  return new Promise(resolve => {
    const timer = setTimeout(() => resolve(false), LIVE_ACK_TIMEOUT_MS)
    const answer = (took: boolean) => {
      clearTimeout(timer)
      resolve(took)
    }
    try {
      Promise.resolve(bridge.reportState({ live: true, listening, tray: listening ? 'mic' : 'rest', ...(show ? { show } : {}) })).then(took => answer(took === true), () => answer(false))
    } catch {
      answer(false)
    }
  })
}

/** The catalog key for an `ask` refusal. */
export function askErrorKey(code: string): string {
  if (code === 'desktop_agent_busy') return 'desktopAgent.panel.busy'
  if (code === 'computer_use_off') return 'desktopAgent.panel.computer_use_off'
  return 'desktopAgent.panel.send_failed'
}

/** Whether *e* is Command+D (the mode toggle) with no other modifier. */
export function isModeToggle(e: Pick<KeyboardEvent, 'key' | 'code' | 'metaKey' | 'ctrlKey' | 'altKey' | 'shiftKey'>): boolean {
  return e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey && chordLetter(e.key, e.code) === MODE_TOGGLE_LETTER
}

/** The status line's catalog key, or null for none. `hasFeed`: the panel shows
 *  steps or a reply, so an idle run that ended reads as Done. `stopping`: a
 *  Stop was pressed, and the run is not over yet while it is still live. A run
 *  the State says was stopped while its chat's turn is still winding down
 *  reads Stopping too, whoever sent the stop (this panel, the shell, or a panel
 *  document before this one), never Working. `listening` reads Listening only
 *  while no run is live: a capture that runs on beside a live run (a hands-free
 *  session's) leaves the status the run's. While it listens, a reply read aloud
 *  (`speaking`) reads Reading aloud. `starting`: the live turn waits for a slow
 *  session start, so it does not work on anything yet. */
export function panelStatusKey(state: DesktopAgentState | null, live: boolean, listening: boolean, hasFeed: boolean, stopping = false, speaking = false, starting = false): string | null {
  if (listening && !live) return speaking ? 'desktopAgent.panel.status_speaking' : 'desktopAgent.panel.status_listening'
  // No State yet: a run the panel set going reads as working until one comes.
  if (!state) return live ? (stopping ? 'desktopAgent.panel.status_stopping' : starting ? 'components.artifactChatPanel.starting_session' : 'desktopAgent.panel.status_working') : null
  if (!state.available) {
    return state.reason === 'computer_use_off' ? 'desktopAgent.panel.computer_use_off' : 'desktopAgent.panel.status_unavailable'
  }
  if (live && stopping) return 'desktopAgent.panel.status_stopping'
  const { state: runState, reason, target_app: app } = state.run
  // A pause reads Paused whoever made it: the person's own input to the app
  // (a takeover) or their Pause. Resume and Stop show beside it.
  if (runState === 'paused') return 'desktopAgent.panel.status_paused'
  if (live && runState === 'stopped' && reason !== 'computer_use_off') return 'desktopAgent.panel.status_stopping'
  if (live && starting) return 'components.artifactChatPanel.starting_session'
  if (live || runState === 'running') return app ? 'desktopAgent.panel.status_working_in' : 'desktopAgent.panel.status_working'
  if (runState === 'stopped') {
    if (reason === 'computer_use_off') return 'desktopAgent.panel.computer_use_off'
    return 'desktopAgent.panel.status_stopped'
  }
  return hasFeed && reason === 'done' ? 'desktopAgent.panel.status_done' : null
}

export { afterFieldText }

/** What the field keeps once *sent* (a send's words, trimmed) left it: the
 *  words typed after them while the send waited, or the whole field when it
 *  no longer starts with them. */
export function afterSentWords(field: string, sent: string): string {
  const now = field.trimStart()
  return now.startsWith(sent) ? now.slice(sent.length).trimStart() : field
}

/** A receipt status no ruling below names: a compile error first, and at run
 *  time a throw the send's own catch turns into "not sent". */
function unhandledReceipt(status: never): never {
  throw new Error(`desktop agent: no ruling for send receipt ${String(status)}`)
}

/** What a late-answered send turned out to be: the gateway took it, or nobody can say. */
export type LateSendVerdict = 'admitted' | 'unknown'
/** Such a send of a request that waits, and the field before and after its words came back. */
interface LateSend { slot: string; id: string; field: { before: string; after: string } | null }

/** Gives words to the field of the panel on the page now, before the phrases said *behind*
 *  them that it may hold, or null while there is none. */
let openField: ((words: string, behind: ParkedPhrases) => void) | null = null

/** *draft* with *said* after it, in order. */
const withPhrases = (draft: string, said: readonly string[]): string =>
  said.reduce((all, words) => (words ? afterFieldText(all, words) : all), draft)

/** The refusal of words that would have to wait in the chat, and what the person can end. */
const NOT_TAKEN = 'desktop_agent_not_taken'
function notTakenKey(why: unknown): string {
  switch (why) {
    case 'editor': return 'desktopAgent.panel.not_taken_editor'
    case 'stopping': return 'desktopAgent.panel.not_taken_stopping'
    case 'paused': return 'desktopAgent.panel.not_taken_paused'
    case 'sign_in': return 'desktopAgent.panel.not_taken_sign_in'
    default: return 'desktopAgent.panel.not_taken'
  }
}
/** What the panel says of a request that was refused or did not get through. */
function notSentText({ body, reason }: SendReceipt): string {
  if (body?.code !== NOT_TAKEN) return reason || i18nT('desktopAgent.panel.send_failed')
  return i18nT(notTakenKey(body.why))
}

function readMode(): DesktopAgentInputMode {
  return safeGetItem(INPUT_MODE_STORAGE_KEY) === 'typing' ? 'typing' : 'voice'
}

function readUnsentWords(): string {
  return safeGetItem(UNSENT_WORDS_STORAGE_KEY) ?? ''
}

export function useDesktopAgentPanel() {
  const bridge = desktopAgentBridge()
  /** The panel has been in the person's view. The app also loads its page hidden, ahead of the
   *  first shortcut: such a page opens no chat, which would mark it read on every device, and
   *  leaves the draft stored. The page asks, since a notice sent as it loads can come late. An app
   *  that cannot say so counts as showing it. */
  const [seen, setSeen] = useState(!bridge?.isPanelShown)
  useEffect(() => {
    if (!bridge?.isPanelShown) return
    const shown = () => setSeen(true)
    bridge.isPanelShown().then(yes => { if (yes) shown() }, shown)
    return bridge.onPanelShown?.(shown)
  }, [bridge])
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const queryClient = useQueryClient()
  const { state: told, failed: stateFailed, refetch: refetchState } = useDesktopAgentState()
  /** The State as it was when the gateway took a request: until it says more, that request's
   *  run is on its way. The State itself is the gateway's alone to change. */
  const [takenAt, setTakenAt] = useState<DesktopAgentState | null>(null)
  /** The request that is out, or that nobody can tell of, and the gateway's count of Stops as it
   *  was asked. Its run may be on its way until its row shows it, or a Stop was taken since. */
  const [unseen, setUnseen] = useState<{ slot: string; id: string; stops: number } | null>(null)
  const unseenShows = useAppSelector(s => !!unseen && selectSendConfirmed(s, unseen.slot, unseen.id))
  const isOut = !!unseen && !unseenShows && (!told || (told.run.stops ?? 0) === unseen.stops)
  useEffect(() => { if (!isOut) setUnseen(null) }, [isOut])
  const read = useMemo<typeof told>(() => {
    const comes = told && (told === takenAt || (isOut && !told.run.helpers && (told.run.state === 'idle' || told.run.state === 'stopped')))
    return comes ? { ...told, run: { ...told.run, state: 'running', reason: '' } } : told
  }, [told, takenAt, isOut])
  /** The chat a successful `ask` readied while the panel had no State to put
   *  it in (the first read still out or failed, and no frame yet). The panel
   *  sends to it, shows its rows and keeps the run `ask` set going, so that
   *  run has its Stop; the first State that arrives replaces it. */
  const [askedSlot, setAskedSlot] = useState('')
  if (read && askedSlot) setAskedSlot('')
  const slot = read?.slot ?? askedSlot
  const readRun = read?.run.state ?? (askedSlot ? 'running' : 'idle')

  const onSessionGone = useCallback(() => { void refetchState() }, [refetchState])
  const own = useOwnSlotChat({ slotKey: slot || null, onSessionGone, active: seen })

  const messages = useAppSelector(s => (slot ? selectSlotMessages(s, slot) : null))
  const toolLog = useAppSelector(s => (slot ? selectSlotToolLog(s, slot) : NO_LOG))
  const turnRunning = useAppSelector(s => (slot ? selectSlotTurnRunning(s, slot) : false))
  const turnStopping = useAppSelector(s => slotRowByKey(s.dashboard.slots, slot)?.stopping === true)
  const sessionStarting = useAppSelector(s => !!slotRowByKey(s.dashboard.slots, slot)?.session_starting)
  const helpersRun = useAppSelector(s => (slot ? selectSlotSubagentsActive(s, slot) : false))
  const pendingCard = useAppSelector(s => (slot ? selectSlotPendingApproval(s, slot) : null))

  const [mode, setModeState] = useState<DesktopAgentInputMode>(readMode)
  const [text, setTextState] = useState(readUnsentWords)
  /** The field's words now. Written with the state by `setText`, never from a
   *  render: a render that skipped a pending update would hand back words the
   *  field already let go of. */
  const textRef = useRef(text)
  /** The request field while one is mounted. */
  const fieldEl = useRef<HTMLInputElement | null>(null)
  /** The field holds a draft the page came with, also with words added to it out of sight, and
   *  nobody may have seen it: until the field changes in the person's sight, or is emptied. */
  const unseenDraft = useRef(text !== '')
  const setText = useCallback((next: string | ((prev: string) => string)) => {
    const value = typeof next === 'function' ? next(textRef.current) : next
    if (value === '' || inSight(fieldEl.current)) unseenDraft.current = false
    textRef.current = value
    setTextState(value)
  }, [])
  /** The field as a draft to keep past this document: the hands-free
   *  session's answer (`HandsFreeSession.draft`), which leaves out words still
   *  being said. */
  const draftRef = useRef<(switchedOff?: boolean) => string>(() => '')
  /** The words of a request, and of a steer with phrases, that are neither in the field nor
   *  with the gateway: not posted yet, or refused and waiting to be posted again. */
  const goingRef = useRef('')
  const steerGoing = useRef('')
  /** The utterances that are still to go, in the order they
   *  were said, each with the session that heard it: that session owns it until
   *  it is sent. Once it ends (Stop listening, a hide, a screen lock), one that
   *  waits here, or on the shell, the summon or `ask`, sends nothing and its
   *  words come back into the field. */
  const utterances = useRef<{ words: string; meant: () => boolean }[]>([])
  const freshRef = useRef(false)
  /** The panel went while its page stays: words handed back later go to the panel that
   *  came since, or are parked, before the phrases said after them, which it parked. */
  const goneRef = useRef<ParkedPhrases | null>(null)
  // The words a previous document parked are this one's once the person sees them,
  // so no later document takes them again; this one parks its own as it goes
  // away. A page shown again from the back/forward cache still holds them in its
  // field.
  useEffect(() => {
    if (!seen) return
    const take = () => {
      safeRemoveItem(UNSENT_WORDS_STORAGE_KEY)
      safeRemoveItem(UNSENT_NEW_CHAT_STORAGE_KEY)
    }
    take()
    const unpark = (e: PageTransitionEvent) => { if (e.persisted) take() }
    window.addEventListener('pageshow', unpark)
    return () => window.removeEventListener('pageshow', unpark)
  }, [seen])
  useEffect(() => {
    goneRef.current = null
    const park = (words: string) => {
      if (!words.trim()) return
      safeSetItem(UNSENT_WORDS_STORAGE_KEY, words)
      if (freshRef.current) safeSetItem(UNSENT_NEW_CHAT_STORAGE_KEY, '1')
    }
    const waiting = () => utterances.current.map(u => u.words)
    const leave = () => park(withPhrases(draftRef.current(), [...steerGoing.current.split('\n'), goingRef.current, ...waiting()]))
    window.addEventListener('pagehide', leave)
    return () => {
      window.removeEventListener('pagehide', leave)
      // The panel can also go while its page stays: its feature preview was turned off.
      // A request on its way outlives it, and gives its words back itself.
      const said = waiting()
      const draft = draftRef.current(true)
      const words = withPhrases(draft, said)
      const behind = withPhrases('', said)
      goneRef.current = { said: behind, at: words.length - behind.length }
      utterances.current = []
      park(words)
    }
  }, [])
  /** A send is still on its way. */
  const [sending, setSending] = useState(false)
  const [sent, setSent] = useState(0)
  const sendingRef = useRef(false)
  const [error, setError] = useState('')
  /** A Pause or Resume of the live run did not go through. */
  const [controlFailed, setControlFailed] = useState(false)
  /** The hands-free session closed because its capture would not start
   *  again, until the next listen. Apart from `error`: a capture's failure is
   *  not the run's, and the run's ending reads `error` (`DesktopAgentPage`). */
  const [listeningEnded, setListeningEnded] = useState<boolean | 'longest'>(false)
  /** A send's answer came too late to say whether it was delivered. */
  const [unconfirmed, setUnconfirmed] = useState<boolean | LateSend>(false)
  const [micBlocked, setMicBlocked] = useState(false)
  /** A summons asked for the field (the Ask app's), and nothing listened
   *  since: the face shows the field, a failed voice's too. */
  const [fieldAsked, setFieldAsked] = useState(false)
  /** New was pressed: the feed is empty and the next ask starts a new chat. */
  const [fresh, setFresh] = useState(() => safeGetItem(UNSENT_NEW_CHAT_STORAGE_KEY) === '1')
  freshRef.current = fresh
  /** A focus asked for the field that no field has taken yet: the face that
   *  shows the field may mount only after the ask (a summons from the mark),
   *  and then the field takes it as it mounts. */
  const focusOwed = useRef(false)
  const fieldRef = useCallback((el: HTMLInputElement | null) => {
    fieldEl.current = el
    if (el && focusOwed.current) {
      focusOwed.current = false
      el.focus(FIELD_FOCUS)
    }
  }, [])
  /** Counts the Stops, so a send that was waiting on `ask` sees one land. */
  const stopCountRef = useRef(0)
  /** A Stop was pressed and the run is still live. */
  const [stopping, setStopping] = useState(false)
  /** `stopping` as a ref, set at the press: a card press that lands before the
   *  render that locks the card is refused too (`cardsOpen`). */
  const stopPressedRef = useRef(false)
  /** The gateway's count of Stops as this one was pressed. */
  const stopsAtPress = useRef(0)
  const toldStops = useRef(0)
  toldStops.current = told?.run.stops ?? 0
  /** The panel's stop requests that are out, and the newest answer of them, `null` when none got
   *  through: what is asked behind them is asked after each, since one that arrives later would
   *  end it, and not at all when they failed. */
  const stopOut = useRef<Promise<{ state: unknown } | null> | null>(null)
  /** Counts the presses that summoned the panel for input (the shortcut, the
   *  tray's Ask), so the island opens as the input pill on each. */
  const [summons, setSummons] = useState(0)
  /** The newest summon's answer: true once the gateway kept the app in front
   *  for the next ask, false when the summon failed. */
  const summonRef = useRef<Promise<boolean> | null>(null)
  /** The newest summon still names the app in front, and answers: the panel had
   *  the keys as it was made, the person has not left it for another app since, and no turn of the agent's
   *  ran, which may have brought another app forward. */
  const frontKnown = useRef(false)
  /** What "this" can mean in the app the newest summon named, for the next
   *  request: that text is selected, and the document's name. */
  const [context, setContext] = useState<PanelContext | null>(() => (readUnsentWords().trim() ? NOTHING_GOES : null))
  const contextRef = useRef(context)
  contextRef.current = context
  /** The context whose chips stood on a face: what nobody saw goes nowhere. */
  const seenContext = useRef('')
  const noteContextSeen = useCallback((id: string) => { seenContext.current = id }, [])
  const showContext = useCallback((next: PanelContext | null) => {
    if (!next) seenContext.current = ''
    contextRef.current = next
    setContext(next)
  }, [])
  /** Ask the gateway to read the app in front now, the target hint the next
   *  ask seats. The read passes over Kiro Crew, so it names the person's app
   *  even after a click in the panel made Kiro Crew active. It also starts the session
   *  of the chat in use or, with New chosen, of the next one. This summon is the newest from here on. */
  const summonNow = useCallback(() => {
    // The chip that is left is of the newest summon's app, and so is the request.
    if (contextRef.current?.settled && contextRef.current.id && summonRef.current) return summonRef.current
    const found = (next: DesktopAgentContext | null) => {
      const settled = contextRef.current?.settled
      // The panel went while the read was out, or the draft takes nothing new.
      if (next && (goneRef.current || settled)) api.forgetDesktopAgentContext(next.read).catch(() => {})
      if (summonRef.current === answer) showContext(settled ? NOTHING_GOES : next)
    }
    const answer: Promise<boolean> = api.summonDesktopAgent(freshRef.current).then(
      read => { found(read?.front_app?.context ?? null); return true },
      () => { found(null); return false },
    )
    summonRef.current = answer
    // Without the keys the panel hears nothing of the person going elsewhere.
    frontKnown.current = document.hasFocus()
    return answer
  }, [showContext])
  useEffect(() => {
    const left = () => { frontKnown.current = false }
    window.addEventListener('blur', left)
    return () => window.removeEventListener('blur', left)
  }, [])
  useEffect(() => { if (turnRunning) frontKnown.current = false }, [turnRunning])
  /** The summon a request is asked with. The newest one, while it still names
   *  the app in front; else one made now. That covers every way into a
   *  request: a panel that rested while the person went to another app, a
   *  follow-up to a run, words heard while the keys are in another app, and a
   *  retry after a summon that failed or came too late. */
  const summonForAsk = useCallback(() => {
    const newest = summonRef.current
    return newest && frontKnown.current && document.hasFocus() ? newest : summonNow()
  }, [summonNow])

  const feed = useMemo(() => (fresh || !messages ? EMPTY_FEED : desktopAgentFeed(messages, toolLog)), [fresh, messages, toolLog])
  /** The chat's turn ended with the reply in. The gateway ends a running run
   *  right there (`hold.turn_ended`), but the State that says so can reach the
   *  panel after the chat's own end, so a running run reads as done from then
   *  on; a paused or stopped one stays as the State says. While the turn runs
   *  or a reply streams, the run is the State's; a send that is out keeps the
   *  panel live by itself (`live`). So is it while sub-agents of the run still
   *  work, whichever says so first, the State or their own frames, and while a
   *  card of the chat is open: the turn may have ended without its answer. */
  const answered = readRun === 'running' && !pendingCard && feed.reply !== '' && !feed.streaming && !turnRunning && !helpersRun && read?.run.helpers !== true
  const state = useMemo<DesktopAgentState | null>(
    () => (answered && read ? { ...read, run: { ...read.run, state: 'idle', reason: 'done' } } : read),
    [answered, read],
  )
  const run = answered ? 'idle' : readRun
  /** Only sub-agents of the run work: the chat's own turn is over. */
  const helpersOnly = !sending && run === 'running' && !turnRunning && (helpersRun || read?.run.helpers === true)
  // A Stop is over once all it ends has ended: until then the gateway takes no request.
  const live = sending || run === 'running' || run === 'paused' || turnRunning || (run === 'stopped' && read?.run.helpers === true)
  /** What the person can stop: the run, or a request that waits with none going on. The app
   *  knows both as live. */
  const waitingRequests = read?.waiting ?? 0
  const stoppable = live || waitingRequests > 0
  if (controlFailed && !live) setControlFailed(false)

  // The person's Stop rejected the call a card waited on, so the card goes before a
  // frame shows it beside how the run ended. Nothing else about the run says a card is
  // over: a card outlives the turn that asked (`cardOutlivesTurn`), and one the gateway
  // closed is settled by its own frame (`approval_resolved`). A
  // coordinator card waits on its registry, not on the run, and the settle
  // below never touches one; the panel stops showing it (`cardsEnded`).
  const reason = state?.run.reason ?? ''
  /** The person's Stop ended the run: no card it raised is answered here now. */
  const cardsEnded = run === 'stopped' && reason !== REASON_COMPUTER_USE_OFF
  const cardId = pendingCard?.meta?.registry !== 'coordinator' && typeof pendingCard?.meta?.approval_id === 'string' ? pendingCard.meta.approval_id : ''
  useLayoutEffect(() => {
    if (slot && cardId && cardsEnded) {
      dispatch(resolveNativeApprovalRows({ id: cardId, slot, decision: 'rejected' }))
    }
  }, [slot, cardId, cardsEnded, dispatch])

  const focusField = useCallback(() => {
    focusOwed.current = true
    fieldEl.current?.focus(FIELD_FOCUS)
  }, [])
  /** The person leaves the selection or the document out. */
  const leaveOut = useCallback((part: 'selection' | 'document') => {
    const left = { ...(contextRef.current ?? NOTHING_GOES), [part]: part === 'selection' ? false : '', settled: true }
    // With no chip left nothing is kept, and the app is read again for its name alone.
    if (!left.selection && !left.document && left.id) api.forgetDesktopAgentContext(left.read).catch(() => {})
    showContext(left.selection || left.document ? left : NOTHING_GOES)
    focusField()
  }, [focusField, showContext])
  /** Drops what the summon found, here and at the gateway: the panel closed with no
   *  words, or its time is over. The next request reads the app again. */
  const forgetContext = useCallback(() => {
    frontKnown.current = false
    // One that fails goes at the next summon.
    if (contextRef.current?.id) api.forgetDesktopAgentContext(contextRef.current.read).catch(() => {})
    showContext(contextRef.current?.settled && textRef.current ? NOTHING_GOES : null)
  }, [showContext])
  /** The draft is over: what goes with the next one is read for it. */
  const nextDraft = useCallback(() => {
    if (!contextRef.current?.settled) return
    forgetContext()
    void summonNow()
  }, [forgetContext, summonNow])
  const hasWords = text !== ''
  const hadWords = useRef(hasWords)
  useEffect(() => {
    if (!hasWords && hadWords.current) nextDraft()
    hadWords.current = hasWords
  }, [hasWords, nextDraft])
  // A render that committed with a field in place settles the ask: the field
  // either held the focus already or took it as it mounted.
  useLayoutEffect(() => {
    if (fieldEl.current) focusOwed.current = false
  })

  const applyState = useCallback((value: unknown) => {
    const next = readDesktopAgentState(value)
    if (next) queryClient.setQueryData<DesktopAgentState>(DESKTOP_AGENT_STATE_QUERY_KEY, next)
  }, [queryClient])

  const submitRef = useRef<() => void>(() => {})
  /** An utterance's end: the hands-free session's while one is open, else the
   *  field's send. */
  const endpointRef = useRef<(nextBegan?: boolean, beganAt?: number) => void>(() => submitRef.current())
  const [ownDraft] = useState(newOwnDraft)
  useOwnDraft(ownDraft, slot, text)
  const voice = useComposerVoice({
    sessionId: slot || null,
    inputRef: textRef,
    setInput: setText,
    own: ownDraft,
    onAutoSubmit: (...told) => endpointRef.current(...told),
  })
  const { disarmForSend, stopVoice, startVoice, sendWaits } = voice
  /** Words said in a hands-free session. */
  const deliverRef = useRef<(words: string) => void>(() => {})
  const typedSession = useHandsFreeSession({
    voice,
    textRef,
    setText,
    deliver: words => deliverRef.current(words),
    available: !state || (state.available && state.preview && state.voice_input !== false),
    onLost: longest => {
      setListeningEnded(longest ? 'longest' : true)
      // The gateway ended a provider's session: the next start goes by the choice that stands.
      if (longest === false) void refetchState()
    },
  })
  // Only a hands-free session runs over it, and that needs Computer Use.
  const duplexVoice = state?.duplex_voice ?? ''
  const duplexUsable = state?.available === true
  const converses = state?.voice_converses === true
  const consent = state?.voice_consent ?? 0
  useLayoutEffect(() => setDuplexPicked(duplexVoice, duplexUsable, converses, consent), [duplexVoice, duplexUsable, converses, consent])
  const handsFree = useLiveConversation(typedSession, {
    provider: converses ? duplexVoice : '',
    forgotten: state?.voice_forgotten ?? 0,
    consent,
    available: !state || (state.available && state.preview && state.voice_input !== false),
    // A paused run waits for the person, who may be gone.
    busy: live && run !== 'paused',
    onOff: () => { setListeningEnded(true); void refetchState() },
  })
  const { isOpen: sessionOpen, close: closeSession, openSession, escape: sessionEscape, onEndpoint: sessionEndpoint, handBack: sessionHandBack, sameSession: sessionStamp } = handsFree
  draftRef.current = handsFree.draft
  /** The shortcut sent a capture while the field was off the screen. */
  const spokenOnlyRef = useRef(false)
  /** The person can see the field, and any draft in it. */
  const fieldInView = useCallback(() => inSight(fieldEl.current), [])
  const enterOnceShown = useEnterOnceShown({
    inView: fieldInView,
    words: useCallback(() => textRef.current, []),
    send: useCallback(() => submitRef.current(), []),
  })
  const sendSpokenRef = useRef<() => void>(() => {})
  endpointRef.current = (nextBegan, beganAt) => {
    if (sessionOpen()) sessionEndpoint(nextBegan === true, beganAt)
    else if (spokenOnlyRef.current || !fieldInView()) sendSpokenRef.current()
    else submitRef.current()
  }
  /** The shortcut sent a capture whose words are still being written down: its
   *  request goes by itself, so the panel stays, and the app knows it as live. */
  const [sendsHeard, setSendsHeard] = useState(false)
  // `voice` is new in each render, and its own effects, which settle it, run first.
  useEffect(() => { setSendsHeard(voice.sendWaits()) }, [voice])
  /** A capture of the panel's own runs. */
  const capturing = voice.voice.recording && voice.voiceOwned
  /** The panel listens: a capture runs, or a hands-free session is open. While
   *  a run is live the status is the run's (`panelStatusKey`). */
  const listening = capturing || handsFree.open
  /** A reply is being read aloud: from its first sentence's synthesis to its
   *  end or a stop, also while its next sentence loads between two. */
  const reading = useAppSelector(s => s.chat.voicePlaying || s.chat.voicePreparing)
  const speaking = reading || handsFree.talk?.speaking === true
  /** Words the shortcut sent that still wait for the end of their transcript: on their way too. */
  const lastWrite = sendsHeard && !live && !listening && voice.voice.streamEnabled && !voice.editedDuringCapture ? voice.lastWrite() : null
  const waitingWords = lastWrite?.value === text ? lastWrite.words.trim() : ''
  /** They wait for the end of their transcript, before the send itself. */
  const wordsWait = waitingWords !== ''
  /** Enter in the field sends its words, once the person can see them (`useEnterOnceShown`). It
   *  sends nothing while other words stand in the field's place, nor, before the field shows,
   *  what still holds a draft that nobody may have seen. */
  const enter = useCallback(() => {
    const field = fieldEl.current
    if (!field || wordsWait) return
    enterOnceShown.callOff()
    if (fieldInView()) submitRef.current()
    else if (!field.closest(`[${OUT_OF_VIEW_ATTR}]`) && !unseenDraft.current) enterOnceShown.wait(field)
  }, [wordsWait, enterOnceShown, fieldInView])
  const liveRef = useRef(live)
  liveRef.current = live
  const stoppableRef = useRef(stoppable)
  stoppableRef.current = stoppable
  /** The field's next words are a request, also one that joins sub-agents at work, and no steer. */
  const asks = !live || helpersOnly
  const asksRef = useRef(asks)
  asksRef.current = asks
  // The person is back in the panel from another app: what goes with their
  // request is read again, so what the field shows is of that app.
  const refreshContext = useCallback(() => { if (asksRef.current && !frontKnown.current) void summonNow() }, [summonNow])
  useEffect(() => {
    window.addEventListener('focus', refreshContext)
    return () => window.removeEventListener('focus', refreshContext)
  }, [refreshContext])
  const listeningRef = useRef(listening)
  listeningRef.current = listening
  /** The menu bar item's face, as the page rules it (`orbRuling.ts`
   *  `trayFace`): sent with every state report. */
  const [tray, setTray] = useState<TrayFace>('rest')
  /** The run's card, with the field, or a card it waits on, is on screen, as the page rules it. */
  const [runOpen, setRunOpen] = useState(false)
  const capturingRef = useRef(capturing)
  capturingRef.current = capturing
  const modeRef = useRef(mode)
  modeRef.current = mode
  /** Counts the starts of listening and what ends one: only the newest start,
   *  with nothing since, listens. A start checks it once macOS answered for
   *  the microphone, and then after each wait of opening the microphone and
   *  its audio (`wanted`), so one that ends meanwhile, the panel window hiding
   *  included, records nothing. */
  const listenAskRef = useRef(0)
  /** The listening ends with nothing sent: the session closes, or the capture
   *  stops as a draft, and a start still out records nothing. */
  const endListening = useCallback(() => {
    listenAskRef.current += 1
    if (sessionOpen()) closeSession()
    else if (capturingRef.current) stopVoice()
  }, [stopVoice, sessionOpen, closeSession])

  /** Put *words* back in the field, after anything typed there since, and give
   *  the field the focus, so a bare Enter sends them again: what held it at the
   *  send (the pill's field, Send) left the page as the send went out. */
  const handBack = useCallback((words: string) => {
    const behind = goneRef.current
    if (behind) {
      if (openField) openField(words, behind)
      else safeSetItem(UNSENT_WORDS_STORAGE_KEY, beforePhrases(readUnsentWords(), words, behind))
      // What is given back next goes after these words.
      goneRef.current = { ...behind, at: behind.at + words.length + 1 }
      return
    }
    // While a hands-free session is open it owns the field between utterances.
    if (!sessionHandBack(words)) setText(prev => afterFieldText(prev, words))
    focusField()
  }, [setText, focusField, sessionHandBack])
  useEffect(() => {
    const take = (words: string, behind: ParkedPhrases) => {
      if (!sessionHandBack(words, behind)) setText(prev => beforePhrases(prev, words, behind))
      focusField()
    }
    openField = take
    return () => { if (openField === take) openField = null }
  }, [setText, focusField, sessionHandBack])
  /** What the waiting phrases followed did not go: they come back behind it. */
  const giveBackWaiting = useCallback(() => { for (const { words } of utterances.current.splice(0)) handBack(words) }, [handBack])

  /** What every Stop does in the panel itself: listening and unanswered sends
   *  end, nothing is spoken, and the status reads Stopping. A stop the shell
   *  sent (`onShellStop`) is only this, since the shell sent the request. */
  const stopLocally = useCallback(() => {
    stopCountRef.current += 1
    enterOnceShown.callOff()
    // Words still being written down stay in the field.
    if (sendWaits()) {
      stopVoice()
      setSendsHeard(false)
    }
    endListening()
    if (slot) abortPendingSends(slot)
    stopSpeaking()
    // The shell's stop can race the report that the run ended: with nothing
    // live there is nothing to read Stopping for, nor a card to lock.
    if (!liveRef.current && !sendingRef.current) return
    stopPressedRef.current = true
    stopsAtPress.current = toldStops.current
    setStopping(true)
  }, [enterOnceShown, endListening, slot, sendWaits, stopVoice])

  /** The panel's own Stop: its one stop request. */
  const stop = useCallback(async () => {
    stopLocally()
    const own = api.stopDesktopAgent().then(state => ({ state }), () => null)
    const through = Promise.all([stopOut.current, own]).then(([earlier, latest]) => latest ?? earlier)
    stopOut.current = through
    // A later press's request, once one is out, says the state and how it all went.
    const said = await own
    if (said && stopOut.current === through) applyState(said.state)
    const answer = await through
    if (stopOut.current !== through) return
    stopOut.current = null
    if (answer) {
      // The later one failed, and the first one's answer can be old by now.
      if (!said) void queryClient.invalidateQueries({ queryKey: DESKTOP_AGENT_STATE_QUERY_KEY })
      return
    }
    stopPressedRef.current = false
    setStopping(false)
    setError(i18nT('desktopAgent.panel.action_failed'))
  }, [stopLocally, applyState, queryClient])

  /** The words of a request were not sent. Their own turn is what starts a run, so
   *  there is none to stop: the State says again what goes on. */
  const notSent = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: DESKTOP_AGENT_STATE_QUERY_KEY })
  }, [queryClient])

  /** Whether a card may be answered here: not from a Stop's press until the
   *  run is no longer live or that stop's request failed. */
  const cardsOpen = useCallback(() => !stopPressedRef.current, [])

  /** A Stop is being carried out, also one pressed before this document loaded: nothing
   *  guides the turn it ends, and what the person says is their next request. */
  const toldStopping = useRef(false)
  // A turn that no run of the agent started is stopped too, and its chat's row alone says so.
  toldStopping.current = turnStopping || (run === 'stopped' && read?.run.helpers === true)
  const stopGoesOn = useCallback(() => stopPressedRef.current || toldStopping.current, [])

  // The card of a request that waits can come after its words were given back.
  const lateSend = typeof unconfirmed === 'object' ? unconfirmed : null
  const lateTaken = useAppSelector(s => lateSend !== null && selectSendAccepted(s, lateSend.slot, lateSend.id))
  useEffect(() => {
    if (!lateSend || !lateTaken) return
    setUnconfirmed(false)
    if (lateSend.field && textRef.current === lateSend.field.after) setText(lateSend.field.before)
  }, [lateSend, lateTaken, setText])

  /** After a send whose answer came too late (*sendId* in *target*): whether the
   *  gateway took it. A row the server echoed for this send, the chat's turn running, or
   *  the slot list's row running say it did. Of one that *waits* only its own row or card
   *  does: what runs is the turn before it. Nothing says that it did not: the words can
   *  still be on their way. Also reads the State again, so the run the panel shows is the
   *  gateway's. Reads only. */
  const lateSendVerdict = useCallback(async (target: string, sendId: string, waits: boolean): Promise<LateSendVerdict> => {
    const seen = () => waits ? selectSendAccepted(store.getState(), target, sendId) : selectSendConfirmed(store.getState(), target, sendId) || selectSlotTurnRunning(store.getState(), target)
    if (seen()) return 'admitted'
    const [rows] = await Promise.all([
      api.chatSlots().catch(() => null) as Promise<unknown>,
      refetchState().catch(() => null),
    ])
    if (seen()) return 'admitted'
    if (waits) return 'unknown'
    const row = Array.isArray(rows) ? (rows as { key?: unknown; running?: unknown }[]).find(r => r?.key === target) : undefined
    return row?.running === true ? 'admitted' : 'unknown'
  }, [store, refetchState])

  /** Send *message* as a request. `fromField`: the words are the field's, and
   *  leave it once `ask` readied the chat; words typed there while the send
   *  waited stay (`afterSentWords`). Other words (a question card's answer, an
   *  utterance) leave the field as it is, and come back into it when they are
   *  not sent. `keepCapture`: the words are a hands-free utterance's, which
   *  already left the voice input, so the next capture keeps running. `meant`:
   *  the listening session that heard them still holds; once it no longer
   *  does, a send still waiting sends nothing and the words come back.
   *  `clicked`: a card's answer, not the person's own words, so the agent does it.
   *  `typed`: the person's own words, typed or spoken (`SendTurnOptions.typed`). */
  const sendRequest = useCallback(async (message: string, fromField: boolean, opts?: { keepCapture?: boolean; meant?: () => boolean; clicked?: boolean; typed?: string }) => {
    if (!message) return
    if (sendingRef.current) {
      if (!fromField) handBack(message)
      return
    }
    // What goes with it is what the panel shows now, and only once its chips were on screen.
    const shown = contextRef.current?.id && contextRef.current.id === seenContext.current ? contextRef.current : null
    /** The field's words left it for this send. */
    let taken = false
    const settled = contextRef.current?.settled
    /** The ask took what was to go with them. */
    let spent = false
    /** The words surely did not go: what went with them is read again for the retry. */
    const readAgain = () => { if (spent && shown && !settled) void summonNow() }
    /** The words did not go: put them back after whatever the field holds now,
     *  unless they never left it, and give the field the focus either way;
     *  returns the field before and after, or null. */
    let gaveBack = false
    const giveBack = (): { before: string; after: string } | null => {
      gaveBack = true
      if (spent && settled) showContext(NOTHING_GOES)
      if (fromField && !taken) {
        focusField()
        return null
      }
      const before = textRef.current
      handBack(message)
      return { before, after: textRef.current }
    }
    if (!opts?.keepCapture) disarmForSend()
    sendingRef.current = true
    if (!fromField) goingRef.current = message
    setSending(true)
    setError('')
    setUnconfirmed(false)
    setMicBlocked(false)
    let target = ''
    const stopsAtSend = stopCountRef.current
    const behind = stopOut.current
    /** No Stop since this send began: releasing the hold is this send's to do. */
    const holdIsOurs = () => stopCountRef.current === stopsAtSend
    const meant = opts?.meant ?? (() => true)
    // The app the request names is the one in front as it is sent, not one the
    // person goes to while the shell answers.
    const summon = summonForAsk()
    try {
      // The shell takes the panel's live report before any run starts, so a
      // run `ask` sets going is one it stops if this document goes away. The
      // effect below reports the panel's own state on every change, behind
      // this report.
      const took = await shellTookLive(bridge, listeningRef.current)
      if (!holdIsOurs() || !meant()) {
        // A Stop, or the end of the session that heard the words, while the
        // shell's answer was out: nothing is asked for.
        giveBack()
        return
      }
      if (!took) {
        giveBack()
        setError(i18nT('desktopAgent.panel.send_failed'))
        return
      }
      // `ask` seats the app the gateway kept from the last summon it applied,
      // and an ask is not ordered after a summon still out: the request waits
      // for the newest one, and is not sent when that one failed or did not
      // answer in time.
      const summoned = await summonAnsweredInTime(summon)
      const stopFailed = behind !== null && !(await behind)
      if (!holdIsOurs() || !meant() || stopFailed) {
        // A Stop, or the end of the session that heard the words, while the
        // summon was out: nothing is asked for. Nor behind a Stop that failed, which the
        // panel says: the run it was for goes on, and the words were said in its place.
        giveBack()
        return
      }
      if (!summoned) {
        // The next send reads the app again, rather than wait on this one.
        if (summonRef.current === summon) frontKnown.current = false
        giveBack()
        setError(i18nT('desktopAgent.panel.send_failed'))
        return
      }
      // The gateway knows words as a request by this start of their id.
      const sendId = `desktop-${mintSendId()}`
      // Also when its answer is lost.
      spent = true
      const answer = await api.askDesktopAgent(fresh, sendId, opts?.clicked, ...(shown ? [shown] : []))
      if (!answer.ok) {
        spent = false
        giveBack()
        // A Stop that reached the gateway while `ask` was out: nothing failed.
        if (answer.error !== ASK_STOPPED) setError(i18nT(askErrorKey(answer.error)))
        return
      }
      setFresh(false)
      showContext(null)
      if (stopCountRef.current !== stopsAtSend) {
        // Stop was pressed while `ask` was out and reached the gateway after
        // it: nothing is sent and the words stay in the field.
        giveBack()
        readAgain()
        return
      }
      if (!meant()) {
        // The session that heard the words ended while `ask` was out: nothing
        // is sent.
        giveBack()
        readAgain()
        return
      }
      target = answer.slot
      // From here a Stop cancels the POST itself (sendTurn's stop hold).
      const stopHold = holdForStop(target)
      if (fromField) {
        setText(now => afterSentWords(now, message))
        taken = true
      }
      // One that waits leaves the panel with the run that goes on, and its words are a card
      // in their chat's queue: no row of a turn that began.
      const waits = answer.waits === true
      const prev = queryClient.getQueryData<DesktopAgentState>(DESKTOP_AGENT_STATE_QUERY_KEY)
      if (waits) {
        // Nothing here is its yet.
      } else if (prev) {
        queryClient.setQueryData<DesktopAgentState>(DESKTOP_AGENT_STATE_QUERY_KEY, { ...prev, slot: answer.slot, session_key: answer.session_key })
      } else {
        setAskedSlot(answer.slot)
      }
      const asked = queryClient.getQueryData<DesktopAgentState>(DESKTOP_AGENT_STATE_QUERY_KEY) ?? null
      if (!waits) {
        dispatch(appendSlotMessage({
          slot: target,
          message: { role: 'user', content: message, cls: 'msg msg-u', ts: new Date().toISOString(), meta: { optimistic: true, sendId } },
        }))
        setUnseen({ slot: target, id: sendId, stops: answer.stops })
      }
      const onOut = (out: boolean) => { goingRef.current = out ? '' : message }
      onOut(false)
      const receipt = await sendTurn({ message, slot: target, meta: { sendId }, stopHold, wanted: meant, onOut, typed: opts?.typed })
      onOut(true)
      // Only a late answer leaves it open.
      if (receipt.status !== 'response-late' || receipt.unsent) setUnseen(null)
      /** This request's row goes: nothing runs for it here. */
      const dropRow = () => {
        dispatch(resolveOptimisticSteer({ slot: target, sendId, outcome: 'queued' }))
      }
      const status: SendReceiptStatus = receipt.status
      switch (status) {
        case 'dispatched':
          if (!waits) setTakenAt(asked)
          dispatch(confirmOptimisticSend({ slot: target, sendId }))
          break
        case 'queued':
          // It waits its turn. A queued row stands for it.
          dropRow()
          break
        case 'unknown':
          // Accepted, with an answer that could not be read: a turn may run,
          // so nothing is undone and nothing comes back.
          if (!waits) setTakenAt(asked)
          break
        case 'refused':
        case 'transport-error':
          dropRow()
          giveBack()
          readAgain()
          setError(notSentText(receipt))
          notSent()
          break
        case 'response-late': {
          if (receipt.unsent) {
            // A Stop cancelled the POST before it left: nothing was delivered,
            // and that Stop is the one request.
            dropRow()
            giveBack()
            readAgain()
            break
          }
          // The field's words come back at once and leave again if the turn
          // runs. Other words, and the field's while a hands-free session is
          // open, come back only once the gateway says no turn ran for them,
          // or cannot say: an open session would keep them for a later
          // utterance, where an admitted send could not take them back.
          const atOnce = fromField && !sessionOpen()
          const field = atOnce ? giveBack() : null
          setUnconfirmed(true)
          const verdict = await lateSendVerdict(target, sendId, waits)
          if (verdict === 'admitted') {
            // The turn runs and its end closes the run: the words were sent.
            if (!waits) setTakenAt(asked)
            setUnseen(null)
            dispatch(confirmOptimisticSend({ slot: target, sendId }))
            setUnconfirmed(false)
            gaveBack = false
            if (field && textRef.current === field.after) setText(field.before)
            break
          }
          const back = atOnce ? field : giveBack()
          // Nobody can say: the words and the line stay, and so does Stop. The card of one that
          // waits can still come.
          if (waits) setUnconfirmed({ slot: target, id: sendId, field: back })
          break
        }
        default:
          unhandledReceipt(status)
      }
    } catch {
      giveBack()
      readAgain()
      setUnseen(null)
      setError(i18nT('desktopAgent.panel.send_failed'))
      notSent()
    } finally {
      sendingRef.current = false
      goingRef.current = ''
      if (gaveBack) giveBackWaiting()
      else if (fromField) setSent(n => n + 1)
      setSending(false)
    }
  }, [bridge, disarmForSend, fresh, queryClient, dispatch, handBack, focusField, setText, notSent, lateSendVerdict, summonForAsk, summonNow, showContext, sessionOpen, giveBackWaiting])
  /** Steer *message* into the desktop chat's running turn: the person guiding
   *  the run, or a native question card's answer. `fromField`: the words are
   *  the field's, which empties now. Every steer goes through here, and its
   *  receipt's outcome is chat-core's steer policy (`applySteerReceipt`), as
   *  for the chat's own steers: a steer whose echo the gateway already sent
   *  stays sent however late or failed its answer, and one with no echo comes
   *  back, with the error or the line. The turn it steers into holds the run,
   *  so there is no hold to release. The panel draws no bubble of its own.
   *  `meant`: they are hands-free phrases, which leave an approval card open, and go only
   *  while the session that heard them holds. */
  const spokenSteers = useRef<{ words: string; sendId: string }[]>([])
  const steer = useCallback(async (message: string, fromField: boolean, meant?: () => boolean) => {
    let went = true
    setError('')
    setControlFailed(false)
    setUnconfirmed(false)
    if (fromField) setText('')
    const sendId = mintSendId()
    const spoken = meant !== undefined
    const onOut = (out: boolean) => { steerGoing.current = out ? '' : message }
    if (spoken) onOut(false)
    // A Stop ends a phrase that has not left yet.
    const receipt = await sendTurn({ slot, message, steer: true, meta: { sendId, ...(spoken ? { spoken } : {}) }, ...(spoken ? { stopHold: holdForStop(slot), wanted: meant, onOut } : {}) })
    if (spoken) onOut(true)
    if (spoken && receipt.body?.steered === true) spokenSteers.current.push({ words: message, sendId })
    applySteerReceipt(receipt, {
      echoReconciled: () => selectSendConfirmed(store.getState(), slot, sendId),
      // Phrases sent together are lines, and the field holds one.
      restore: () => {
        went = false
        for (const words of spoken ? message.split('\n') : [message]) handBack(words)
        if (spoken) giveBackWaiting()
      },
      reportFailure: reason => setError(reason || i18nT('desktopAgent.panel.send_failed')),
      warnUnconfirmed: () => { if (!receipt.unsent) setUnconfirmed(true) },
      resolveBubble: () => undefined,
      stashDemoted: () => undefined,
    })
    if (went && fromField) setSent(n => n + 1)
  }, [slot, store, handBack, setText, giveBackWaiting])

  /** `event` left `value` in the field. */
  const edited = (event: Event, value: string) => {
    if (isOwnInput(event)) ownDraft.edit(textRef.current, value)
    setText(value)
    voice.noteComposerValue(value)
  }
  /** The field's words: steered into the run's turn while that turn runs, so
   *  the person can guide it, and otherwise sent as a request, as behind a Stop. */
  const submit = useCallback(() => {
    const message = textRef.current.trim()
    if (message && slot && liveRef.current && !stopGoesOn() && selectSlotTurnRunning(store.getState(), slot)) return steer(message, true)
    return sendRequest(message, true, { typed: ownDraft.of(textRef.current) })
  }, [sendRequest, steer, slot, store, ownDraft, stopGoesOn])
  submitRef.current = () => { void submit() }
  /** The words a capture heard, without the draft they joined: taken out of a
   *  field the person could not see, and sent or steered. A field someone else
   *  wrote since the voice did stays as it is, and nothing is sent: it comes
   *  into view with the keys, so the person sees the words and sends them. */
  sendSpokenRef.current = () => {
    spokenOnlyRef.current = false
    const heard = voice.lastWrite()
    const words = heard?.words.trim()
    if (!heard || !words) return
    if (heard.from === null || heard.value !== textRef.current) {
      if (liveRef.current) return
      setSummons(n => n + 1)
      focusRequest()
      return
    }
    setText(heard.from)
    if (slot && liveRef.current && !stopGoesOn() && selectSlotTurnRunning(store.getState(), slot)) void steer(words, false)
    else void sendRequest(words, false, { typed: heard.polished ? undefined : words })
  }

  /** Phrases wait for the answer to an approval card. */
  const [saidWaits, setSaidWaits] = useState(false)
  /** A steer with phrases is on its way; the count moves as one is answered. */
  const steeringRef = useRef(false)
  const [steered, setSteered] = useState(0)
  /** Send the utterances: steered into the run's turn while that turn runs, as the
   *  field's words are, and otherwise as a request. One said while a request is on its
   *  way, or before that request's turn has begun, waits for that turn; a paused run whose
   *  turn is over begins none. One said while
   *  this turn asks for an approval waits for its answer: it was not said to the card. A
   *  card of a turn before holds nothing back.
   *  Once the run is over it waits no more, also under a card that outlives the turn: a
   *  request answers no card. What waits for a turn goes in as one steer, a line each, and
   *  the next steer only after its answer: two at once can arrive in either order, and the
   *  gateway holds a repeated one for a later turn. */
  const deliverNext = useCallback(() => {
    let card = false
    while (utterances.current.length > 0 && !sendingRef.current && !steeringRef.current) {
      const { words, meant } = utterances.current[0]
      const now = store.getState()
      const turn = !!slot && !stopGoesOn() && selectSlotTurnRunning(now, slot)
      const rows = selectSlotMessages(now, slot)
      const thisTurn = rows.slice(rows.findLastIndex(m => !m.meta?.steer && opensTurn(m)) + 1)
      card = meant() && (turn || (liveRef.current && run !== 'paused')) && selectSlotPendingApproval(now, slot) !== null
        && thisTurn.some(m => m.role === 'permission' && !!m.meta?.approval_id && !m.meta.resolved)
      if (card || (meant() && !turn && !asksRef.current && !stopGoesOn() && run !== 'paused')) break
      if (!meant()) {
        utterances.current.shift()
        handBack(words)
      } else if (turn && liveRef.current) {
        const ends = utterances.current.findIndex(u => !u.meant())
        const lines = utterances.current.slice(0, ends < 0 ? undefined : ends).map(u => u.words)
        const text = lines.join('\n')
        // The gateway takes no second steer with the words of one the turn has not read yet.
        // Its row can come after its answer.
        if (thisTurn.some(m => m.meta?.steerState === 'written' && m.content === text)
          || spokenSteers.current.some(s => s.words === text && !selectSendConfirmed(now, slot, s.sendId))) break
        utterances.current.splice(0, lines.length)
        steeringRef.current = true
        void steer(text, false, meant).finally(() => {
          steeringRef.current = false
          setSteered(n => n + 1)
        })
      } else {
        utterances.current.shift()
        void sendRequest(words, false, { keepCapture: true, meant, typed: words })
      }
    }
    setSaidWaits(card)
  }, [slot, run, store, steer, sendRequest, handBack, stopGoesOn])
  useEffect(() => { if (!turnRunning) spokenSteers.current = [] }, [turnRunning])
  useEffect(deliverNext, [deliverNext, sending, steered, turnRunning, asks, handsFree.open, pendingCard, live, messages])
  deliverRef.current = words => {
    utterances.current.push({ words, meant: sessionStamp() })
    deliverNext()
  }

  /** A question card's answer that resolves no wait (the card's `onDirectSend`).
   *  A native card's own turn is still running and waits on the answer, so it
   *  steers into that turn, as the chat's own card does; any other answer is a
   *  request like the field's. Read before the card clears itself. From a
   *  Stop's press it is neither: the words come back into the field. */
  const answerQuestion = useCallback((answer: string) => {
    const message = answer.trim()
    if (!message || !slot) return
    if (!cardsOpen()) {
      handBack(message)
      return
    }
    const now = store.getState()
    if (pendingQuestionFor(now.chat.pendingQuestions, slot)?.native === true && selectSlotTurnRunning(now, slot)) {
      void steer(message, false)
      return
    }
    void sendRequest(message, false, { clicked: true })
  }, [slot, store, steer, sendRequest, cardsOpen, handBack])

  /** An answer whose wait is gone (the card's `onFallbackSend`): back into the
   *  field, unsent, since it quotes the agent's questions. */
  const restoreAnswer = useCallback((answer: string, questions?: { question: string }[]) => {
    handBack(answer)
    setError(answerRestoredNotice(questions))
  }, [handBack])

  // Stopping, and the cards' lock, last until the run is no longer live.
  const runsEnded = useRef(0)
  /** The run is one after that Stop: the request that waited behind it. */
  const nextRuns = stopping && told?.run.state === 'running' && (told.run.stops ?? 0) > stopsAtPress.current
  useEffect(() => {
    if (live && !nextRuns) return
    runsEnded.current += 1
    stopPressedRef.current = false
    setStopping(false)
  }, [live, nextRuns])

  /** A Pause or a Resume is of the run it was pressed on: an answer that comes
   *  once that run is over changes and says nothing, the next run's face included. */
  const control = useCallback(async (send: () => Promise<unknown>) => {
    const of = runsEnded.current
    setControlFailed(false)
    try {
      const next = await send()
      if (of === runsEnded.current) applyState(next)
    } catch {
      if (of === runsEnded.current) setControlFailed(true)
    }
  }, [applyState])
  const pause = useCallback(() => control(() => api.pauseDesktopAgent()), [control])
  const resume = useCallback(() => control(() => api.resumeDesktopAgent()), [control])

  // New waits for the person's request. A run that starts meanwhile is a routine's, in a chat of
  // its own: the panel shows it.
  const wasLive = useRef(live)
  useEffect(() => {
    if (live && !wasLive.current && fresh && !sendingRef.current) setFresh(false)
    wasLive.current = live
  }, [live, fresh])
  const startNew = useCallback(() => {
    setFresh(true)
    setText('')
    freshRef.current = true
    // The gateway starts the next chat now, while its words are typed or said.
    const read = contextRef.current?.settled
    nextDraft()
    if (!read) void summonNow()
    setError('')
    setUnconfirmed(false)
    focusField()
  }, [focusField, setText, nextDraft, summonNow])

  const sttReadyRef = useRef(voice.sttReady)
  sttReadyRef.current = voice.sttReady
  /** Streaming is the transport: only a stream ends an utterance by itself. */
  const streamingRef = useRef(voice.voice.streamEnabled)
  streamingRef.current = voice.voice.streamEnabled
  const availableRef = useRef(!state || state.available)
  availableRef.current = !state || state.available
  const { setOpen: setVoiceSetupOpen } = voice.setup
  /** A start of listening is a hands-free session's: voice ready, Computer Use
   *  on and a stream to end each utterance. */
  const startsSession = useCallback(
    () => sttReadyRef.current && availableRef.current && streamingRef.current, [],
  )
  const stateRef = useRef(read)
  stateRef.current = read
  /** The first State, which names who listens, and the speech settings are there. */
  const known = read !== null && voice.sttKnown !== false
  const knownRef = useRef(known)
  knownRef.current = known
  /** The start of listening waiting for them. */
  const stateAskRef = useRef<number | null>(null)
  /** The start of listening waiting for macOS's microphone answer, if any. */
  const micAskRef = useRef<number | null>(null)
  /** A hands-free session listens, or a start that opens one is out. */
  const handsFreeListening = useCallback(
    () => sessionOpen() || (micAskRef.current === listenAskRef.current && startsSession()),
    [sessionOpen, startsSession],
  )
  /** Listen, when macOS already lets the app use the microphone. Never asks.
   *  With voice ready and streaming on, this opens a hands-free session, which
   *  listens until it closes. With voice off or unable to run, `startVoice`
   *  reads the setting again and opens `voice.setup`, which the panel shows as
   *  a status line. */
  const startListening = useCallback(async () => {
    setListeningEnded(false)
    setFieldAsked(false)
    spokenOnlyRef.current = false
    // The mic button and the shortcut end a reply being read, in every mode.
    stopSpeaking()
    const asked = ++listenAskRef.current
    if (!knownRef.current) {
      stateAskRef.current = asked
      if (!stateRef.current) void refetchState()
      return
    }
    micAskRef.current = asked
    const picked = pickedVoice(stateRef.current)
    const status = bridge ? await bridge.getMicStatus().catch(() => 'unknown' as const) : 'unknown'
    if (micAskRef.current === asked) micAskRef.current = null
    if (asked !== listenAskRef.current) return
    // Another voice was picked meanwhile: what is said would go elsewhere than this press asked for.
    if (picked !== pickedVoice(stateRef.current)) {
      setListeningEnded(true)
      return
    }
    if (status !== 'granted') {
      setMicBlocked(true)
      focusField()
      return
    }
    setMicBlocked(false)
    // Voice works, and the State still says no: who may listen could not be read.
    if (stateRef.current?.voice_input === false && sttReadyRef.current) {
      setListeningEnded(true)
      return
    }
    // A session listens to the room, so it opens only while Computer Use is
    // on, and only on a stream, whose endpoints end each utterance; otherwise
    // this is one capture into the field, as with voice off.
    if (startsSession()) {
      openSession()
      return
    }
    focusField()
    // Nothing that ends the listening while the microphone and its audio open
    // lets this one record (`endListening`, the Escape that hides the panel).
    void startVoice({ wanted: () => asked === listenAskRef.current })
  }, [bridge, startVoice, focusField, openSession, startsSession, refetchState])
  useEffect(() => {
    if (known && stateAskRef.current === listenAskRef.current) void startListening()
  }, [known, startListening])

  // The microphone is the panel's once its capture runs: every dashboard
  // window's dictation stops then, and not for a start that never recorded.
  useEffect(() => { if (capturing) bridge?.claimMic() }, [bridge, capturing])

  const startInput = useCallback(() => {
    setError('')
    setVoiceSetupOpen(false)
    if (modeRef.current === 'typing') {
      focusField()
      return
    }
    void startListening()
  }, [focusField, startListening, setVoiceSetupOpen])

  /** What `startInput` does in typing mode, in either mode: the field. */
  const focusRequest = useCallback(() => {
    setError('')
    setFieldAsked(true)
    setVoiceSetupOpen(false)
    focusField()
  }, [focusField, setVoiceSetupOpen])

  const setMode = useCallback((next: DesktopAgentInputMode) => {
    setModeState(next)
    safeSetItem(INPUT_MODE_STORAGE_KEY, next)
  }, [])

  const toggleMode = useCallback(() => {
    const next: DesktopAgentInputMode = modeRef.current === 'voice' ? 'typing' : 'voice'
    modeRef.current = next
    setMode(next)
    if (next === 'typing') {
      endListening()
      setMicBlocked(false)
      setVoiceSetupOpen(false)
      focusField()
    } else if (!liveRef.current) {
      void startListening()
    }
  }, [setMode, endListening, focusField, startListening, setVoiceSetupOpen])

  /** The person's own end of the listening, and what the panel's window
   *  hiding does (`onPanelHidden`): the session or the capture ends, nothing
   *  is sent, and the input stays voice for the next summon. A hands-free
   *  session's reply stops with it, also one still loading or between two
   *  sentences; with no session a reply plays on. */
  const stopListening = useCallback(() => {
    if (handsFreeListening()) stopSpeaking()
    endListening()
  }, [handsFreeListening, endListening])

  /** The person hides the panel: its close button (`closePanel`), and Escape
   *  with no session open. Listening, or a start of it still out, ends as Stop listening ends
   *  it, and the field keeps its draft. A live run keeps its panel but for the button
   *  (*live*), and so do words that go by themselves once written down. Whether it hid. */
  const hidePanel = useCallback((live = false): boolean => {
    if ((stoppableRef.current && !live) || sendWaits()) return false
    stopListening()
    bridge?.hidePanel()
    return true
  }, [stopListening, bridge, sendWaits])
  /** The close button: what it says it does, Stop and hide, holds for a reply
   *  being read with no session too. */
  const closePanel = useCallback((live = false) => {
    if (hidePanel(live)) stopSpeaking()
  }, [hidePanel])

  /** Stop reading, the same control while a reply is read aloud: only the reply
   *  stops, and the listening goes on. */
  const stopReply = useCallback(() => { stopSpeaking() }, [])

  const onShortcut = useCallback(() => {
    // The shell sends a press during a run as its own stop; one that reaches
    // the panel while this run is live raced the panel's report, and is the
    // panel's stop.
    if (stoppableRef.current) {
      void stop()
      return
    }
    spokenOnlyRef.current = !fieldInView()
    // The shortcut ends a hands-free session, and sends what the capture
    // running now has heard, as the shortcut does outside one.
    if (sessionOpen()) {
      // The press also ends a reply being read, as it does in every mode.
      stopSpeaking()
      closeSession({ keepCapture: true })
      if (!capturingRef.current) return
    }
    if (capturingRef.current) {
      stopVoice('send')
      setSendsHeard(sendWaits())
      return
    }
    stopSpeaking()
    // The target hint is the app in front at the press, before the panel shows.
    // This summon is the newest: a send waits for it, not for one before it.
    void summonNow()
    setSummons(n => n + 1)
    startInput()
  }, [stop, stopVoice, sendWaits, startInput, summonNow, sessionOpen, closeSession, fieldInView])

  // The Ask app's click (`kirocrew://ask`, which the shell sends on its own
  // channel, never as the shortcut). Any program on the Mac can open that
  // link, so it records the summon and puts the keys in the field, in either
  // input mode: it never opens the microphone, whose endpointing would send
  // what it heard, and never sends or stops. While listening or during a run
  // the panel only shows, which the shell already did.
  const onSummon = useCallback(() => {
    if (liveRef.current || listeningRef.current) return
    void summonNow()
    setSummons(n => n + 1)
    focusRequest()
  }, [focusRequest, summonNow])

  // The shortcut's first press while only sub-agents of the run work
  // (`askFirst`): it opens the run with its field, and the shell takes the next
  // one as its stop. The press is input on the panel, as the click that activates
  // it is, or the takeover check would pause the run for it.
  const onOpenField = useCallback(() => {
    api.noteDesktopAgentPanelInput().catch(() => {})
    if (!asksRef.current || listeningRef.current) return
    void summonNow()
    setSummons(n => n + 1)
    focusRequest()
  }, [focusRequest, summonNow])

  // The panel's window hid, whatever hid it (the agent turned off, the gateway
  // no longer the app's, the panel's own hide, macOS): an Enter that waited for
  // the field is off, and with nothing on screen to end it, the listening ends as
  // Stop listening ends it. With no session a reply plays on, as it does once a
  // finished run's mark fades and hides the window.
  const onPanelHidden = useCallback(() => {
    enterOnceShown.callOff()
    stopListening()
  }, [enterOnceShown, stopListening])

  // The app's shortcut, the Ask app's summon, a stop the shell sent, and the
  // panel's window hidden.
  useEffect(() => bridge?.onShortcut(onShortcut), [bridge, onShortcut])
  useEffect(() => bridge?.onSummon?.(onSummon), [bridge, onSummon])
  useEffect(() => bridge?.onOpenField?.(onOpenField), [bridge, onOpenField])
  useEffect(() => bridge?.onShellStop(stopLocally), [bridge, stopLocally])
  useEffect(() => bridge?.onPanelHidden?.(onPanelHidden), [bridge, onPanelHidden])

  const [reports, setReports] = useState(0)
  const reportAgain = useCallback(() => setReports(n => n + 1), [])
  // What the panel is doing, for the tray Stop item, the shortcut's meaning
  // and the menu bar item's face. A send reports live itself first, for the
  // shell's answer (`shellTookLive`); this report follows every change behind
  // it in the shell's queue, so the shell ends on the panel's own state once
  // that send is over.
  useEffect(() => {
    void Promise.resolve(bridge?.reportState({ live: stoppable || sendsHeard, listening, tray, ...(helpersOnly && !stopping && !listening && !runOpen ? { askFirst: true } : {}) })).catch(() => false)
  }, [bridge, stoppable, sendsHeard, listening, tray, helpersOnly, stopping, runOpen, reports])
  // The panel can go while its page stays (its feature preview was turned off): no
  // control is left for a reply being read or a recording, so a start that still waits
  // for the microphone's answer, or for the microphone, records nothing (`wanted`).
  useEffect(() => () => {
    forgetContext()
    listenAskRef.current += 1
    stopSpeaking()
    void Promise.resolve(bridge?.reportState({ live: stoppableRef.current, listening: false, tray: 'rest' })).catch(() => false)
  }, [bridge, forgetContext])

  // Command+D, inside the panel only.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing || !isModeToggle(e)) return
      e.preventDefault()
      toggleMode()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [toggleMode])

  // Escape, through the page's Escape stack, as the panel layer: anything the
  // panel opens over itself answers first.
  useEscapeLayer(true, e => {
    if (e.isComposing) return 'yield'
    if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return 'pass'
    // A held key's repeats are not presses: they never arm or close a session
    // and never hide the panel. While a run is live with no session they pass,
    // as a press does.
    if (e.repeat) return sessionOpen() || !stoppableRef.current ? 'take' : 'pass'
    // In a hands-free session, two Escapes in a row close it; one does nothing,
    // so a stray press keeps the session.
    if (sessionEscape()) return 'take'
    // A bare Escape never stops a run; while one runs it does nothing here.
    return hidePanel() ? 'take' : 'pass'
  }, ESCAPE_PRIORITY.panel)

  // With Speak replies on, the chat's replies are read aloud sentence by
  // sentence as they stream, through the path auto-speak uses. A gateway that
  // cannot synthesize hands them to the webview's own speech, as the reply
  // menu's Read aloud does. Each sentence is its own synthesis request, so the
  // hands-free echo rule compares what the microphone hears with the sentence
  // that plays, not with the sentences joined to it.
  // Off is off for this chat here, whatever Settings > Voice's auto-speak says.
  const speakReplies = state?.speak_replies
  // Nor beside a voice that talks by itself: that one tells what came of it.
  const talks = handsFree.talk !== null
  const spoke = useRef(false)
  useEffect(() => {
    // What is stopped is the reading of a chat's reply, and no voice that talks by itself.
    if (spoke.current && speakReplies === false && !talks) stopSpeaking()
    spoke.current = speakReplies === true
  }, [speakReplies, talks])
  useEffect(() => (speakReplies !== undefined && slot ? speakRepliesOf(slot, speakReplies && !talks ? { clientFallback: true, bySentence: true } : { silent: true }) : undefined), [speakReplies, slot, talks])

  /** The way to voice input's setup once a voice start did not record, or ''. */
  const refused = voice.setup.reason === 'unavailable' ? voice.setup.providerNotice : null
  const voiceOff = voice.setup.open ? i18nT(refused ? 'components.voiceDisabledModal.open_settings' : 'desktopAgent.panel.voice_setup') : ''
  /** Why, when its provider cannot run: its own words, or ours when its check failed. */
  const voiceRefused = voice.setup.open && refused ? { failed: refused.error, words: speechProviderRefusal(refused.error ? null : refused.reason, refused.error ? '' : refused.action?.label) } : null

  // By the stream's code: the message is text in the language it failed in.
  const voiceErrorCode = handsFree.errorCode || voice.voice.errorCode
  const voiceModelMissing = voiceErrorCode === 'stt_model_missing'
  const liveVoiceNotReady = voiceErrorCode === 'duplex_not_ready'
  const voiceNeedsSettings = voiceModelMissing || liveVoiceNotReady || [CODE_PROVIDER_UNAVAILABLE, 'stt_custom_model_unusable'].includes(voiceErrorCode)

  /** Settings > Voice, or Computer Use when Live conversation lacks a step, in
   *  the main window: this window keeps its one chat. Any
   *  pop-out channel reaches the main window's one applier (`appShell`), which
   *  raises that window. The panel steps aside unless a run would lose its Stop. */
  const openVoiceSettings = useCallback(() => {
    setVoiceSetupOpen(false)
    forwardToMain({ path: settingsPath({ tab: liveVoiceNotReady && !voice.setup.open ? 'computer-use' : 'voice' }) })
    if (!stoppableRef.current) bridge?.hidePanel(true)
  }, [setVoiceSetupOpen, bridge, liveVoiceNotReady, voice.setup.open])

  return {
    state,
    reportAgain,
    stateFailed,
    refetchState,
    slot,
    run,
    cardsEnded,
    live,
    stoppable,
    helpersOnly,
    sessionStarting,
    listening,
    sendsHeard,
    speaking,
    sending,
    wordsWait,
    saidWaits,
    stopping,
    /** How many requests wait for this one, and how many the last Stop ended. */
    waiting: waitingRequests,
    // Of the last Stop, by the gateway's word: this panel's, the app's or the menu bar's.
    cleared: fresh || sending ? 0 : read?.cleared ?? 0,
    cardsOpen,
    summons,
    /** Counts what the person sent from the field, also into a turn that runs. */
    sent,
    context: asks ? context : null,
    leaveOut,
    noteContextSeen,
    forgetContext,
    refreshContext,
    tray,
    setTray,
    runOpen,
    setRunOpen,
    mode,
    toggleMode,
    enter,
    // What the shortcut does with nothing live: the field, or in voice mode a
    // listen (the voice failed face's Retry).
    startInput,
    stopListening,
    stopReply,
    closePanel,
    text,
    edited,
    error: error || (controlFailed && live ? i18nT('desktopAgent.panel.action_failed') : ''),
    /** The run ended because nobody could tell whether its sub-agents still worked. */
    helpersLost: reason === 'activity_unreadable' && !live && !fresh,
    // A voice error showing already says why the listening stopped.
    listeningEnded: listeningEnded === true && !voice.voice.error ? i18nT('desktopAgent.panel.listening_ended') : '',
    liveVoiceStopped: listeningEnded === 'longest' ? i18nT('desktopAgent.panel.live_voice_stopped') : '',
    unconfirmed: unconfirmed !== false,
    micBlocked,
    fieldAsked,
    voiceOff,
    voiceRefused,
    openVoiceSettings,
    // With no speech model downloaded another try fails the same way, so the line
    // names the way out in place of the stream's "try again".
    voiceError: handsFree.error || (voiceModelMissing ? i18nT('components.voiceDisabledModal.model_not_downloaded_open_settings') : voice.voice.error),
    /** The voice failed for that cause, or its provider cannot run until the person
     *  signs in or sets it up: the face offers Open settings, not Retry. */
    voiceNeedsSettings,
    feed,
    chatReady: own.showChat,
    chatFailure: own.failure,
    retryChat: own.retry,
    fieldRef,
    focusField,
    submit,
    answerQuestion,
    restoreAnswer,
    handBack,
    stop,
    pause,
    resume,
    startNew,
    voice,
    handsFree,
  }
}

export type DesktopAgentPanel = ReturnType<typeof useDesktopAgentPanel>

import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { MicOff } from 'lucide-react'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import PendingQuestionCard, { questionKeyOf, useQuestionRequest } from '../../components/PendingQuestionCard'
import { openQuestion } from '../../components/useQuestionCard'
import { registerQuestionDraftTarget } from '../../lib/questionDraftHandBack'
import { useToolApproval } from '../../components/chat-input/approval'
import { api } from '../../api/client'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { desktopAgentBridge } from '../../hooks/useDesktopAgent'
import { useAppDispatch, useAppSelector } from '../../store'
import { pendingQuestionFor } from '../../store/chatSlice'
import { i18nT } from '../../i18n/t'
import { panelStatusKey, useDesktopAgentPanel } from './useDesktopAgentPanel'
import { endingWordKey, ghostMood, markMood, type GhostMood } from './desktopAgentIsland'
import { iconMark, orbRing, orbSlot, trayFace, type OrbState } from './orbRuling'
import { AWAY_ATTR } from '../../components/pressArm'
import { actAs } from './desktopAgentActs'
import { OrbButton, SurfaceGhost, type GhostLife } from './DesktopAgentGhost'
import { IconGrip } from './DesktopAgentIconGrip'
import { StopButton } from './DesktopAgentSlot'
import { FIELD_FACE_GRANTS, FieldRow } from './DesktopAgentFieldRow'
import { ContextChips } from './DesktopAgentContextChips'
import { HideTipContext, HideTipLine, useHideTip } from './DesktopAgentHide'
import { VoiceBar, VoiceWayOut } from './DesktopAgentVoiceRow'
import { faceRow, faceState } from './faceRuling'
import DesktopAgentSurface from './DesktopAgentSurface'
import PermissionsCard, { useGrantsNeedPerson } from './PermissionsCard'
import { LiveTalkCard } from './LiveTalkCard'
import { LEFT, PAUSED, talkLook, useCardSlot, useSaidAfterVoice, waitsForOk } from './liveTalkLook'
import { ApprovalCard, ApprovalNotices, approvalSaid } from './DesktopAgentApproval'
import { RunHead, RunLabel } from './DesktopAgentRun'
import { besideIcon, useClearCorners, useIslandDocument, useIslandFit, useRoomBeside, type IslandSize } from './useIslandWindow'
import { islandEnding, useIslandView } from './useIslandView'
import { useDesktopAgentOpen } from './useDesktopAgentOpen'
import { useAttention } from './useAttention'
import { useKeysBack } from './useKeysBack'
import { useAppRelaunch } from '../../hooks/useAppRelaunch'
import type { KeptGrantAnswers } from '../settings/ComputerUseSetupStatus'
import { useFocusCarry } from './useFocusCarry'

/** How long the panel is closed with no words before what "this" was is dropped. */
export const FORGET_AFTER_MS = 5_000
/** How long an open panel keeps it: less than the gateway does (`CONTEXT_MAX_AGE_SECS`), so a
 *  chip never names what is gone. */
const KEEP_CONTEXT_MS = 540_000

/** Status keys that say the agent cannot run here at all. */
const UNAVAILABLE_KEYS = new Set(['desktopAgent.panel.computer_use_off', 'desktopAgent.panel.status_unavailable'])

/** The panel before the window took a size for this document
 *  (`IslandFit.placed`): nothing shows and nothing takes a press. Not hidden
 *  from the keyboard, so a field that holds the focus keeps what is typed. */
const UNPLACED: CSSProperties = { opacity: 0, pointerEvents: 'none' }

/** Marks every click and key down in this window as the panel's own, so the
 *  run does not wait for it as for the person's hands in its app. So is the press that activated the window, of which only the app has an
 *  event. A mark that fails is dropped: the next input sends another. */
function usePanelInputMarks() {
  useEffect(() => {
    const mark = () => { api.noteDesktopAgentPanelInput().catch(() => {}) }
    window.addEventListener('pointerdown', mark, true)
    window.addEventListener('keydown', mark, true)
    const off = desktopAgentBridge()?.onFirstClick?.(({ down }) => { if (down) mark() })
    return () => {
      off?.()
      window.removeEventListener('pointerdown', mark, true)
      window.removeEventListener('keydown', mark, true)
    }
  }, [])
}

/**
 * The desktop agent's panel (`/desktop-agent`): one chat, no dashboard chrome,
 * on the panel's transparent window, which takes the size of what it shows.
 * It is a round icon, and beside it a pill that comes and goes and changes its
 * shape (`DesktopAgentSurface`; `useIslandView` names its faces). The icon has the
 * size the person gave it by its grip (`IconGrip`) and stands at the window's top left,
 * so it never moves, and the pill is centered on it, and grows right and down once it is taller than the icon. On
 * an older app whose window keeps its center on a new size (no `pinsPanelOrigin`),
 * the two keep the window's center instead.
 *
 * - Unless the person attends to the panel (`useAttention`) there is the icon,
 *   whose ring, pose and mark say what goes on. While a run is live one quiet line
 *   stands beside it (`RunLabel`).
 * - Attended, the pill holds what there is to do: the field and the ways to type and
 *   speak (`FieldRow`), or the run, with Stop first and the field under it
 *   (`RunHead`), whose words steer it. The run's steps are in the chat on the
 *   dashboard, not here.
 * - A card the run waits on is a face of its own, with Stop in its head row: the
 *   approval (`DesktopAgentApproval`) or the compact question card, one at a time,
 *   the approval first.
 *
 * The icon's ring, the glyph on the pill and the menu bar item's face read one
 * ruling (`orbRuling.ts`).
 */
export default function DesktopAgentPage({ onLive, shown: shownAtFirst = true }: { onLive?: (live: boolean) => void; shown?: boolean }) {
  const panel = useDesktopAgentPanel()
  const still = useReducedMotion()
  const dispatch = useAppDispatch()
  const { live, stoppable, listening, state, feed, slot } = panel
  // A handed-back question draft (a dismissed or expired card's) goes to this panel's field, not a
  // chat composer. Held for the page's life: the card itself unmounts when its retirement frame lands.
  const { handBack } = panel
  useEffect(() => (slot ? registerQuestionDraftTarget(slot, handBack) : undefined), [slot, handBack])
  const bridge = desktopAgentBridge()
  usePanelInputMarks()
  useIslandDocument()
  // After the panel's own effect, so the app has this state's report first.
  useEffect(() => { onLive?.(stoppable) }, [onLive, stoppable])
  useDesktopAgentOpen(panel.reportAgain)

  // The icon stays where it is only on an app that keeps the window's top-left
  // corner; on an older one, whose window keeps its center, icon and pill grow
  // from the center too.
  const pinned = bridge?.pinsPanelOrigin === true
  const [iconSizes] = useState(() => bridge?.iconSize?.() ?? null)
  const report = useMemo(() => {
    const set = bridge?.setPanelSize
    return set ? (size: IslandSize) => besideIcon(size, set) : undefined
  }, [bridge])
  const roomBeside = useRoomBeside(pinned)
  const fit = useIslandFit(report)
  const { pulse } = panel.handsFree

  useEffect(() => { document.title = i18nT('desktopAgent.ask') }, [])

  // A face that has room for the approval's notice is on screen: not the icon,
  // nor the line beside it. Until then the notice's clock waits.
  const [roomy, setRoomy] = useState(false)
  // The voice's tasks work in chats of their own: a card one of them waits on shows here too.
  const { talk, said: talked } = panel.handsFree
  const cardSlot = useCardSlot(slot || null, panel.cardsEnded, talk)
  const taskAsks = cardSlot !== (slot || null)
  const approval = useToolApproval({ slotId: cardSlot, slotApprovalChrome: true, dispatch, noticeWaits: !roomy })
  const { approvalNotice, approvalNoticeKind, setApprovalNotice } = approval
  // It is of its chat only.
  useEffect(() => () => setApprovalNotice(null), [slot, setApprovalNotice])
  // And that an answer did not go through is of its card only: the next one has had none.
  const failedOnCard = useRef(false)
  failedOnCard.current = approvalNoticeKind === 'error'
  useEffect(() => () => { if (failedOnCard.current) setApprovalNotice(null) }, [approval.approvalKey, setApprovalNotice])
  // The chat's words for a failure name a console this window does not have.
  const answerFailed = approvalNotice && approvalNoticeKind === 'error' ? i18nT('desktopAgent.panel.answer_not_sent') : ''
  // The notice a face has shown, which the icon does not say again.
  const [noticeSeen, setNoticeSeen] = useState<ReactNode>(null)
  if ((roomy || !approvalNotice) && noticeSeen !== approvalNotice) setNoticeSeen(approvalNotice)
  const question = useAppSelector(s => pendingQuestionFor(s.chat.pendingQuestions, cardSlot))
  const questionNotice = useAppSelector(s => {
    const notices = s.chat.restoredQuestionNotices
    return slot && notices && Object.prototype.hasOwnProperty.call(notices, slot) ? notices[slot] : null
  })
  // A run the person stopped waits on no card here any more.
  const cards = (Boolean(slot) && !panel.cardsEnded) || taskAsks
  const cardUp = cards && (Boolean(approval.pendingApproval) || question != null || questionNotice !== null)
  const noticeShows = cards && questionNotice ? questionNotice.message : ''
  // The card face: one card at a time, the approval first. A question's
  // notice alone shows on the run.
  const cardFace = cards && (approval.pendingApproval ? 'approval' : question ? 'question' : null)
  // Nothing here is in the person's view while the window is hidden or a lock
  // covers it, which the app says, also of a page that comes meanwhile, on its
  // first report, nor before the window took the page's first size. A card waits
  // its time once it is (`AWAY_ATTR`), Enter sends no draft nobody saw, and an
  // ending stays unread. An app from before `onPanelShown` says only the way out
  // (a 0.17.0 preview that runs on as its gateway is updated): there the first
  // press, key or move of the pointer is the way back, and what that input does
  // is still unseen.
  const [shows, setShows] = useState(shownAtFirst)
  useEffect(() => {
    let back: ReturnType<typeof setTimeout> | undefined
    // Told of a panel placed again on its display too, whose cards then read
    // where they are, as after a resize.
    const shown = bridge?.onPanelShown?.(() => { setShows(true); window.dispatchEvent(new Event('resize')) })
    const hidden = bridge?.onPanelHidden?.(() => { clearTimeout(back); setShows(false) })
    const input = () => { clearTimeout(back); back = setTimeout(() => setShows(true), 0) }
    const told = new AbortController()
    if (hidden && !shown) for (const type of ['pointerdown', 'pointermove', 'keydown'] as const) window.addEventListener(type, input, { capture: true, signal: told.signal })
    return () => { shown?.(); hidden?.(); told.abort(); clearTimeout(back) }
  }, [bridge])
  const inView = shows && fit.placed
  const frame = useRef<HTMLDivElement | null>(null)
  useClearCorners(frame, inView, bridge?.passClicks)
  // The question's request outlives its card, which an approval can take off the screen.
  const questionRequest = useQuestionRequest()
  const grantsShow = useGrantsNeedPerson(panel.summons)
  // What an Allow or a Restart answered, for as long as the page: the icon has no card.
  const grantAnswers = useState<KeptGrantAnswers[0]>({})
  const relaunch = useAppRelaunch()

  const hasFeed = feed.steps.length > 0 || !!feed.reply
  const look = live && (panel.stopping || panel.run === 'paused' || state?.run.waits_in) ? null : talkLook(talk, panel.handsFree.hearing, live, panel.handsFree.connecting)
  const settledKey = look?.status ?? panelStatusKey(state, live, listening, hasFeed, panel.stopping, panel.speaking, panel.sessionStarting)
  const unavailable = !live && settledKey !== null && UNAVAILABLE_KEYS.has(settledKey)
  // Words the shortcut sent read as sent from the press on, not as how the run before ended,
  // which the State still says until it knows of the new one.
  const waits = !unavailable && (panel.wordsWait || (panel.sending && !panel.stopping && !state?.run.helpers && settledKey === 'desktopAgent.panel.status_stopping'))
  const statusKey = waits ? 'pages.chat.elicitationCard.sending' : settledKey
  const unconfirmed = panel.unconfirmed ? i18nT('pages.chatSidebar.needsMeCard.unconfirmed') : ''
  const stateFailed = panel.stateFailed ? i18nT('desktopAgent.panel.state_failed') : ''
  // The run's own failure decides how it ended. A capture's (the voice's error,
  // the listening that stopped) shows with it, and leaves a run that answered
  // done.
  const helpersLost = panel.helpersLost ? i18nT('desktopAgent.panel.activity_read_failed') : ''
  const failure = panel.error || helpersLost || stateFailed || panel.chatFailure || unconfirmed || ''
  const alert = failure || panel.voiceError || panel.listeningEnded || ''
  // A finished run reads the way its face reads it: the status line and the
  // opened island's row say how it ended, and the ghost takes that pose.
  // While the microphone is on the status line says so, and the run's card
  // still shows how it ended (`ran`).
  const runKey = panelStatusKey(state, live, false, hasFeed, panel.stopping)
  const reason = feed.ending ?? state?.run.reason ?? ''
  const ran = state && !live && hasFeed && !(runKey !== null && UNAVAILABLE_KEYS.has(runKey)) ? islandEnding(reason, feed.steps, failure) : null
  const endedAs = listening || waits ? null : ran
  const mood = markMood(ghostMood(statusKey, live), endedAs)
  // What the voice's last wish left to the person, or left undone as they paused it.
  const unfinished = Boolean(talk?.left || talk?.paused)
  const status = endedAs
    ? i18nT(endingWordKey(endedAs))
    : statusKey ? i18nT(statusKey, { app: (statusKey === PAUSED ? talk?.paused : statusKey === LEFT ? talk?.leftIn : state?.run.waits_in ?? state?.run.target_app) ?? '', name: talk?.left ?? '' }) : ''
  // The voice failed with nothing typed: the face says so in two words, and
  // the reason is the error line under them, as on every face. A summons
  // that asked for the field shows the field, with the reason under it.
  const voiceFailed = Boolean(panel.voiceError) && !listening && !live
  const failed = voiceFailed && panel.mode === 'voice' && !panel.text.trim() && !panel.fieldAsked
  const voiceFailedFace = faceRow(faceState('pill', panel, failed))?.line === 'failed'
  // Something is not right: the icon says that there is something to read.
  // A run's row has no room for what the voice or a grant needs: the icon says it once the run is over.
  const idleNote = live ? '' : (panel.micBlocked ? i18nT('desktopAgent.panel.allow_mic') : panel.voiceOff) || grantsShow
  const warning = Boolean(alert || panel.liveVoiceStopped || unavailable || (noticeShows && questionNotice?.kind === 'release_failed') || idleNote || answerFailed)
  // A summons for a microphone that cannot be had is answered with the step that
  // says so, which can come after the app was asked. A run that ends meanwhile holds
  // nothing: nobody asked for the panel then, and its ending would count as seen.
  const needsStep = panel.micBlocked || panel.voiceOff !== ''
  const voiceNeeds = !live && needsStep
  // The turn of a request that waited begins by itself, so it closes nothing the person has open.
  const attention = useAttention({ inView, summons: panel.summons, typing: panel.mode === 'typing' || panel.fieldAsked || voiceNeeds, live: stoppable, hovers: pinned })
  const { attended, hold } = attention
  const { keysStillHere, lendKeys } = useKeysBack({ works: stoppable && !panel.sending && inView, cardUp, words: Boolean(panel.text), sent: panel.sent, attention, giveKeys: bridge?.giveKeys })
  // What a summon found selected or open waits for words only while the panel is open for
  // them. It has a moment, which a start of listening takes too.
  const { context, forgetContext, refreshContext } = panel
  const read = context?.read
  const closed = !attended && !listening && !panel.speaking && !panel.sendsHeard && !panel.text
  useEffect(() => {
    if (!read || !closed) return
    const timer = setTimeout(forgetContext, FORGET_AFTER_MS)
    return () => clearTimeout(timer)
  }, [closed, read, forgetContext])
  useEffect(() => {
    if (!read) return
    const timer = setTimeout(forgetContext, KEEP_CONTEXT_MS)
    return () => clearTimeout(timer)
  }, [read, forgetContext])
  // Pointing at the icon while it listens shows what goes with the next words, as it is now.
  const pointedAt = attended && listening && !live
  useEffect(() => { if (pointedAt) refreshContext() }, [pointedAt, refreshContext])
  const [neededStep, setNeededStep] = useState(needsStep)
  if (neededStep !== needsStep) {
    setNeededStep(needsStep)
    if (voiceNeeds) hold()
  }

  const view = useIslandView({
    live,
    waiting: panel.waiting > 0,
    goesOn: panel.helpersOnly,
    chat: slot ?? '',
    steps: feed.steps,
    reply: feed.reply,
    replyLast: feed.replyLast,
    inView,
    request: feed.request ?? '',
    reason,
    failure,
    cardUp,
    cardFace: Boolean(cardFace),
    left: unfinished,
    summons: panel.summons,
    attended,
  })

  // Escape closes a live run or a request that waits, which the person opened, above the
  // panel's own Escape (which hides an idle panel and never stops a run). A card holds it
  // open, and so does a hands-free session, whose Escapes are the panel layer's.
  const { letGo } = attention
  useEscapeLayer(stoppable && attention.held && !cardUp && !panel.handsFree.open, e => {
    if (e.isComposing) return 'yield'
    if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return 'pass'
    // A held key's repeat is not a press: it closes nothing.
    if (!e.repeat) letGo()
    return 'take'
  }, ESCAPE_PRIORITY.composer)

  const face = view.view
  const opened = face === 'island'
  const { carryField, orb: orbRef, handlers: keys } = useFocusCarry(panel.fieldRef)
  // A press on the icon opens the face of its state: the run, or typing.
  const { focusField } = panel
  const runs = live || view.ending !== null
  const openIcon = useCallback(() => {
    hold()
    refreshContext()
    if (!runs && !listening) focusField()
  }, [hold, runs, refreshContext, listening, focusField])
  const write = useCallback(() => { hold(); refreshContext(); focusField() }, [hold, refreshContext, focusField])
  // A switch to typing (Command+D on the icon) asks for the field.
  const { mode } = panel
  const [wasMode, setWasMode] = useState(mode)
  if (wasMode !== mode) {
    setWasMode(mode)
    if (mode === 'typing') hold()
  }

  const markShows = markMood(mood, view.ending)
  // Nobody attends: the icon speaks for itself, with at most one line beside it.
  const icon = face === 'orb' || face === 'mark'
  const hasRoom = view.shown && inView && !icon
  if (roomy !== hasRoom) setRoomy(hasRoom)
  // A card calls from the icon until the person's Stop is on its way.
  const calls = Boolean(cardFace) && !(live && (panel.stopping || mood === 'stopped'))
  let ghost: GhostMood
  if (waits && !cardUp) ghost = 'working'
  else if (face === 'pill') ghost = voiceFailedFace ? 'stopped' : listening ? (panel.speaking ? 'speaking' : 'listening') : 'idle'
  else if (face === 'mark' && live) ghost = markShows
  else if (face === 'island') ghost = cardUp ? 'waiting' : markMood(mood, ran)
  else ghost = calls ? 'waiting' : warning && !live && !view.ending && !listening ? 'stopped' : listening && !live ? (panel.speaking ? 'speaking' : 'listening') : view.ending || live ? markShows : 'idle'
  // A Stop on its way: this panel's, or one the State reports for the live run.
  const stopping = live && (panel.stopping || mood === 'stopped')
  const hideTip = useHideTip(inView && attended && !panel.sendsHeard, face)
  const orb: OrbState = {
    live,
    sending: panel.sending,
    paused: panel.run === 'paused',
    waiting: Boolean(state?.run.waits_in),
    stopping,
    card: icon ? calls : cardUp,
    listening,
    hearing: panel.handsFree.hearing,
    speaking: panel.speaking,
    ending: live || (waits && (opened ? ran : view.ending) === 'stopped') ? null : opened ? ran : view.ending,
    unread: view.unread,
    voiceFailed,
    listeningStopped: Boolean(panel.listeningEnded),
  }
  // The microphone must not be missed: while it is on, the icon says so, and an
  // ending nobody has read says itself once the listening is over. Words still
  // written down go by themselves, so they are on their way.
  if (look) ghost = look.ghost
  const ring = look ? look.ring : (icon || (waits && !cardUp)) && panel.sendsHeard && !live && !listening ? 'sending' : orbRing(icon && listening ? { ...orb, ending: null } : orb)
  // The hourglass stays on an open panel: its words alone do not say that the run is still waiting.
  const mark = icon ? iconMark(orb, { warning, draft: panel.text !== '' && !panel.wordsWait }) : ring === 'waiting' ? ring : 'none'
  const life: GhostLife = !inView || stopping || orb.paused || ring === 'waiting' ? 'none' : ghost === 'working' ? 'work' : ghost === 'listening' || ghost === 'speaking' ? 'voice' : ghost === 'done' ? 'joy' : ghost === 'idle' && icon ? 'rest' : 'none'
  // The menu bar item's face, taken in the render that rules it, so the
  // state report that carries it goes with the live state it belongs to. A
  // badge comes only once the surface shows the face it is of, so an ending
  // read as it shows puts none there first.
  const menuBar = trayFace({ ...orb, card: calls })
  // Not while the folded face still covers it, or the panel is out of view.
  const runOpen = opened && inView && view.shown
  if (panel.runOpen !== runOpen) panel.setRunOpen(runOpen)
  if (panel.tray !== menuBar && (menuBar === 'rest' || view.shown)) panel.setTray(menuBar)
  // A question's card says the question it opens at, once, as it comes: its
  // answers so far are read then, and not again as the person gives more.
  const asked = cardFace === 'question' && question ? questionKeyOf(question) : ''
  const [questionSaid, setQuestionSaid] = useState({ of: '', text: '' })
  if (questionSaid.of !== asked) setQuestionSaid({ of: asked, text: question ? question.questions[openQuestion(question.questions, question.draftAnswers)]?.question ?? '' : '' })
  // A screen reader does not talk over the voice.
  const voiceSpeaks = talk?.speaking === true
  const cardSaid = useSaidAfterVoice(cardFace === 'approval' ? { of: approval.approvalKey, text: approvalSaid(approval) } : { of: asked, text: cardFace ? questionSaid.text : '' }, voiceSpeaks)
  const statusSaid = useSaidAfterVoice(status, voiceSpeaks)
  // What the icon's warning is about, or an answer that did not land, for a
  // screen reader: on a face the notice says itself. After those that a voice
  // connects, on the icon and on a face, while the status line is the run's.
  const unanswered = (approvalNotice !== noticeSeen && (answerFailed || approvalNotice)) || question && questionRequest.failure?.id === questionKeyOf(question) && questionRequest.failure.message
  const connects = live && panel.handsFree.connecting ? i18nT('pages.settings.instancesPanel.state_connecting') : ''
  const noteSaid = useSaidAfterVoice((icon && (unanswered || alert || panel.liveVoiceStopped || panel.voiceRefused?.words || noticeShows || idleNote)) || connects, voiceSpeaks)
  const slotHolds = orbSlot(orb)
  // While the microphone is on the status line says that, so how a run ended comes with its words.
  const endSays = [(listening || (waits && view.ending !== 'stopped')) && view.ending ? i18nT(endingWordKey(view.ending)) : '', view.caption].filter(Boolean).join(' · ')
  const endSaid = useSaidAfterVoice(live ? '' : endSays, voiceSpeaks)

  // A card's head row holds the run's Stop, with its word, while the run is
  // live; the request or the question starts under it. After it that row says
  // what the card is, so a long one that hides its answers below still says
  // that they are wanted; once a Stop is on its way it says Stopping, as the
  // run's face does.
  const cardVoice = faceRow(faceState('card', panel))
  /** The task whose step did not get its OK, and why, until the person has read it. */
  const [notTaken, setNotTaken] = useState('')
  if (notTaken && !talked) setNotTaken('')
  const taskPresses = useRef(0)
  const ownStop = live ? <StopButton panel={panel} busy={stopping} /> : null
  const cardWord = stopping && !taskAsks
    ? 'desktopAgent.panel.status_stopping'
    : cardFace === 'approval' || taskAsks ? 'desktopAgent.panel.card_needs_ok' : 'desktopAgent.panel.card_has_question'
  const queued = i18nT('desktopAgent.panel.waiting', { n: panel.waiting })
  const lead = (
    <span className="inline-flex min-w-0 items-center gap-2">
      {!taskAsks && ownStop}
      <span className="min-w-0 truncate text-[14px] font-medium text-text-strong" data-testid="desktop-agent-card-state">{i18nT(cardWord)}</span>
    </span>
  )
  // The question card, compact on the panel's columns. Locked from the
  // person's Stop, as the approval card is: an answer sent before the stop
  // lands would let the run go on. Off the card face it shows only a
  // question's notice. It gives up its height on the card face, where the
  // card's body scrolls under its head row.
  const questionCard = (
    <div className="flex min-h-0 flex-col empty:hidden" data-testid="desktop-agent-question">
      <PendingQuestionCard
        compact
        lead={lead}
        slotKey={cardSlot}
        // An OK that a task's step no longer waits for is no message to the panel's chat.
        onFallbackSend={panel.restoreAnswer}
        onNotTaken={taskAsks ? why => setNotTaken([talked?.tasks.find(task => task.slot === cardSlot && waitsForOk(task))?.name, why].filter(Boolean).join(' · ')) : undefined}
        quiet={voiceSpeaks}
        onDirectSend={panel.answerQuestion}
        locked={panel.stopping}
        canAnswer={panel.cardsOpen}
        request={questionRequest}
      />
    </div>
  )

  // Under the face's first row: the notices, and the grants from the summon
  // on. Under the field they take at least the typing face's width, and
  // the face's. A notice line widens the face up to the pill's widest
  // before it wraps.
  const below = opened ? 'w-full' : `${grantsShow ? 'w-78' : 'w-68'} max-w-full min-w-full`
  const notesWidth = opened ? 'w-full' : `w-max max-w-full ${grantsShow ? 'min-w-[min(312px,var(--da-room-w,312px))]' : 'min-w-[min(272px,var(--da-room-w,272px))]'}`
  const extras = (
    <>
      <LiveTalkCard said={talked} row={opened && !ran && (statusKey === LEFT || statusKey === PAUSED)} told={panel.handsFree.told} card={Boolean(cardFace)} presses={taskPresses} />
      {cards && !cardFace && questionNotice && <div className={below}>{questionCard}</div>}
      {cards && !cardFace && <div className={`${below} empty:hidden`}><ApprovalNotices approval={approval} quiet={voiceSpeaks} /></div>}

      {/* A grant the agent still needs, from the summon on. No hand-off: the
          request field's unsent words (`panel.text`), as for the notices
          below. */}
      <div className={`${below} empty:hidden`}>
        <PermissionsCard onlyWhenNeeded compact quiet={voiceSpeaks} kept={{ answers: grantAnswers, relaunch }} handoff={false} className="w-full shrink-0" />
      </div>

      {/* No hand-off on any of these: the request field's unsent words
          (`panel.text`), and the hand-off would load the chat page over this
          window and its Stop. */}
      <div className={`${notesWidth} flex shrink-0 flex-col gap-1 pr-3.5 pb-2.25 pl-3.5 text-[12px] leading-4 empty:hidden`} data-testid="desktop-agent-notes">
        {/* A line for a screen reader says it aloud. A line of its own: beside the stop it has no room in every language. */}
        {panel.handsFree.connecting && <div aria-hidden="true" className="text-muted" data-testid="desktop-agent-connecting">{i18nT('pages.settings.instancesPanel.state_connecting')}</div>}
        <ErrorNotice variant="inline" announce={!voiceSpeaks} message={panel.error || (panel.helpersLost ? i18nT('desktopAgent.panel.activity_read_failed_open') : '')} testId="desktop-agent-error" />
        <ErrorNotice variant="inline" announce={!voiceSpeaks} message={stateFailed || null} testId="desktop-agent-state-error" />
        <ErrorNotice variant="inline" announce={!voiceSpeaks} message={panel.chatFailure} testId="desktop-agent-chat-error" />
        {/* Only with an error: an element in here keeps the padding, even one that is not drawn. */}
        {panel.voiceError && (
          <div className="flex items-center gap-2 empty:hidden">
            <ErrorNotice variant="inline" announce={!voiceSpeaks} message={panel.voiceError} testId="desktop-agent-voice-error" className="min-w-0 flex-1" />
            {/* The run's row has no place for it, and the shortcut stops the run. */}
            {live && panel.mode === 'voice' && panel.handsFree.error && <VoiceWayOut panel={panel} />}
          </div>
        )}
        <ErrorNotice variant="inline" announce={!voiceSpeaks} message={notTaken} onDismiss={() => setNotTaken('')} testId="desktop-agent-step-gone" />
        <ErrorNotice variant="inline" announce={!voiceSpeaks} message={panel.listeningEnded || null} testId="desktop-agent-listening-ended" />
        {panel.liveVoiceStopped && (
          <div className="text-muted" role={voiceSpeaks ? undefined : 'status'} data-testid="desktop-agent-live-voice-stopped">{panel.liveVoiceStopped}</div>
        )}
        {(panel.waiting > 0 || panel.cleared > 0) && (
          <div className="flex items-center justify-between gap-2 text-muted">
            <span role={voiceSpeaks ? undefined : 'status'} data-testid="desktop-agent-waiting">{panel.waiting > 0 ? queued : i18nT('desktopAgent.panel.cleared', { n: panel.cleared })}</span>
            {/* With no run going on there is no other Stop. */}
            {panel.waiting > 0 && !live && <StopButton panel={panel} busy={false} queued />}
          </div>
        )}
        {unconfirmed && (
          <div className="text-warn-text" role={voiceSpeaks ? undefined : 'status'} data-testid="desktop-agent-unconfirmed">{unconfirmed}</div>
        )}
        {unavailable && (
          <div className="text-muted" aria-hidden="true" data-testid="desktop-agent-unavailable">{status}</div>
        )}
        {panel.voiceRefused?.failed && <ErrorNotice variant="inline" announce={!voiceSpeaks} message={panel.voiceRefused.words} testId="desktop-agent-voice-refused" />}
        {panel.voiceRefused?.failed === false && <div className="[overflow-wrap:anywhere]" role={voiceSpeaks ? undefined : 'status'} data-testid="desktop-agent-voice-refused">{panel.voiceRefused.words}</div>}
        {(panel.micBlocked || panel.voiceOff) && (
          <div className="flex items-center gap-1.5 text-text" data-testid={panel.micBlocked ? 'desktop-agent-allow-mic' : 'desktop-agent-voice-off'}>
            <MicOff size={13} className="shrink-0 text-muted" aria-hidden="true" />
            {panel.micBlocked ? (
              <span>{i18nT('desktopAgent.panel.allow_mic')}</span>
            ) : (
              <Btn type="button" onClick={panel.openVoiceSettings} {...actAs('voice-settings')} className="rounded-none border-none bg-transparent p-0 text-left text-[12px] text-accent hover:bg-transparent hover:underline" data-testid="desktop-agent-voice-settings">
                {panel.voiceOff}
              </Btn>
            )}
          </div>
        )}
      </div>
    </>
  )

  let content: ReactNode
  if (opened && cardFace) {
    content = (
      // The card's own face. Past the room the window keeps to, only the card's body scrolls,
      // under the head row that holds Stop.
      <div
        className="flex max-h-[min(360px,var(--da-room-h,360px))] max-w-[min(352px,var(--da-room-w,352px))] flex-col"
        data-testid="desktop-agent-island"
        data-card={cardFace}
      >
        {cardFace === 'approval' ? <ApprovalCard key={approval.approvalKey} approval={approval} panel={panel} lead={lead} quiet={voiceSpeaks} /> : questionCard}
        <ApprovalNotices approval={approval} quiet={voiceSpeaks} />
        {extras}
        {/* The panel's own run goes on under the card of a task: its Stop, with what it does. */}
        {taskAsks && ownStop && (
          <div className="flex h-(--da-row) shrink-0 items-center gap-2 border-t border-border pr-4 pl-(--da-slot)" data-testid="desktop-agent-own-run">
            {ownStop}
            {runKey && <span className="min-w-0 truncate text-[14px] text-text-strong">{i18nT(runKey, { app: state?.run.target_app ?? '' })}</span>}
          </div>
        )}
        {/* The voice goes on under a card: its stop. */}
        {cardVoice && <div className="shrink-0 border-t border-border"><VoiceBar panel={panel} row={cardVoice} /></div>}
      </div>
    )
  } else if (face === 'orb') {
    // The pill has drawn back into the icon.
    content = <div className="h-(--da-row) w-px" />
  } else if (face === 'mark') {
    content = <RunLabel words={cardFace ? i18nT(cardWord) : live || unfinished ? status : queued} onOpen={openIcon} />
  } else if (opened) {
    // Words from before a step that failed are no answer.
    const answer = !live && Boolean(feed.reply) && (feed.replyLast || !feed.steps.at(-1)?.failed) && ran !== 'stopped' && !panel.helpersLost
    const words = ran && !(waits && ran === 'stopped') ? [i18nT(endingWordKey(ran)), answer || ran === 'stopped' ? '' : view.caption].filter(Boolean).join(' · ') : status
    content = (
      <div className="flex max-h-[min(360px,var(--da-room-h,360px))] w-max max-w-[min(352px,var(--da-room-w,352px))] min-w-[min(272px,var(--da-room-w,272px))] flex-col" data-testid="desktop-agent-island">
        <RunHead panel={panel} answer={answer} glyph={slotHolds} words={words} said={!listening && words === status} waits={ring === 'waiting'} stopping={stopping} />
        {feed.routine && !view.stale && <p className="m-0 shrink-0 truncate px-(--da-words) pb-1 text-[12px] leading-4 text-muted" data-testid="desktop-agent-routine">{i18nT('desktopAgent.panel.routine', { name: feed.routine })}</p>}
        {extras}
        <HideTipLine panel={panel} />
        <div className="border-t border-border"><FieldRow panel={panel} foot fieldRef={carryField} /><ContextChips panel={panel} seen={inView && view.shown} foot /></div>
      </div>
    )
  } else {
    content = (
      // The face's background keeps the field's keys: a press on it, not on
      // a control, takes no focus.
      // eslint-disable-next-line jsx-a11y/no-static-element-interactions -- the handler only keeps the focus where it is and performs no action a role could announce
      <div
        className="relative flex max-h-[min(360px,var(--da-room-h,360px))] max-w-[min(352px,var(--da-room-w,352px))] flex-col"
        onMouseDown={e => { if (!(e.target as Element).closest('button, input, a, [role="button"]')) e.preventDefault() }}
        data-testid="desktop-agent-island"
      >
        <FieldRow panel={panel} failed={voiceFailedFace} fieldRef={carryField} atLeast={grantsShow ? FIELD_FACE_GRANTS : 0} />
        <ContextChips panel={panel} seen={inView && view.shown} />
        {extras}
        <HideTipLine panel={panel} />
      </div>
    )
  }

  // The frame's clear parts take no press; what is drawn does, once it is.
  const pressable = fit.placed ? 'pointer-events-auto' : ''

  return (
    <div
      className="relative h-screen w-screen overflow-clip"
      data-testid="desktop-agent-panel"
      data-live={live ? 'true' : 'false'}
      data-ready={state ? 'true' : 'false'}
      data-motion={still ? 'reduced' : 'full'}
      data-view={face}
      {...(inView ? undefined : { [AWAY_ATTR]: '' })}
    >
      <h1 className="sr-only">{i18nT('desktopAgent.ask')}</h1>
      <div className="sr-only" role="status" data-testid="desktop-agent-status">{panel.saidWaits ? i18nT('pages.chat.elicitationCard.sending') : statusSaid}</div>
      {/* A card's request or question, said once as the card comes, on the icon
          too, also when its words are the last one's; the run's status line above stays. */}
      <div className="sr-only" aria-live="polite" data-testid="desktop-agent-card-said">{cardSaid.text && <span key={cardSaid.of}>{cardSaid.text}</span>}</div>
      {/* What the run that ended says, whatever is on screen: the icon has no words. */}
      <div className="sr-only" aria-live="polite" data-testid="desktop-agent-step-said">{endSaid && <span>{endSaid}</span>}</div>
      <div className="sr-only" aria-live="polite" data-testid="desktop-agent-note-said">{noteSaid}</div>
      {/* A window with room for a larger icon and the widest pill, as while the icon's size
          changes (`besideIcon`), has the icon in the middle of the largest one's place. */}
      <div ref={frame} className={`pointer-events-none absolute top-0 flex items-start ${pinned ? 'left-0 ml-[max(0px,calc((100vw-8px-var(--da-room-w,352px)-var(--da-orb))/2))]' : 'left-1/2 -translate-x-1/2'}`} style={{ ...roomBeside, ...(fit.placed ? undefined : UNPLACED) }} data-testid="desktop-agent-frame" data-placed={fit.placed ? 'true' : 'false'} data-pointed={attention.over ? 'true' : 'false'} {...attention.handlers} {...keys}>
        <div className={`${pressable} relative mt-[max(0px,calc((var(--da-row)-var(--da-orb))/2))] size-(--da-orb) shrink-0 rounded-full bg-bg-elevated`} data-desktop-agent-icon="" data-testid="desktop-agent-icon">
          <OrbButton label={i18nT('desktopAgent.ask')} note={listening ? i18nT('desktopAgent.panel.status_listening') : undefined} act={runs ? 'open' : 'ask'} onPress={openIcon} orbRef={orbRef} testId="desktop-agent-orb" />
          <SurfaceGhost mood={ghost} still={still || !inView} life={life} mark={mark} pulse={pulse} ring={ring} level={ring === 'speaking' && !voiceSpeaks ? 0 : panel.handsFree.level} summons={panel.summons} />
          <span aria-hidden="true" className="pointer-events-none absolute inset-0 rounded-[inherit] border border-border-strong" data-desktop-agent-edge="" />
          {pinned && iconSizes && <IconGrip sizes={iconSizes} retell={fit.retell} inView={inView} lendKeys={lendKeys} onSize={hideTip.center} />}
        </div>
        {/* The way to the pill takes no click; the time the panel keeps after the pointer left covers it.
            A frame that keeps the window's center has no room for a pill that has drawn back. */}
        <div className={`ml-2 flex min-h-(--da-orb) items-center ${!pinned && face === 'orb' ? 'absolute left-full' : ''}`} style={hideTip.top === null ? undefined : { alignItems: 'flex-start', paddingTop: hideTip.top }} data-desktop-agent-beside="">
          <DesktopAgentSurface face={face} fit={fit} still={still || !inView} onOpen={openIcon} onWrite={write} keysStillHere={keysStillHere} onShow={view.show}>
            <HideTipContext.Provider value={hideTip}>{content}</HideTipContext.Provider>
          </DesktopAgentSurface>
        </div>
      </div>
    </div>
  )
}

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type FocusEvent, type ReactNode } from 'react'
import { MicOff } from 'lucide-react'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import PendingQuestionCard, { questionKeyOf, useQuestionRequest } from '../../components/PendingQuestionCard'
import { openQuestion } from '../../components/useQuestionCard'
import { registerQuestionDraftTarget } from '../../lib/questionDraftHandBack'
import { useToolApproval } from '../../components/chat-input/approval'
import { api } from '../../api/client'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { desktopAgentBridge } from '../../hooks/useDesktopAgent'
import { useAppDispatch, useAppSelector } from '../../store'
import { pendingQuestionFor } from '../../store/chatSlice'
import { i18nT } from '../../i18n/t'
import { panelStatusKey, useDesktopAgentPanel } from './useDesktopAgentPanel'
import { ghostMood, markMood, markWordKey, type GhostMood } from './desktopAgentIsland'
import { orbRing, orbSlot, trayFace, type OrbState } from './orbRuling'
import { IslandHead, Mark, OPEN_RUN, RestOrb, useCapsulePress } from './DesktopAgentOrb'
import { AWAY_ATTR } from '../../components/pressArm'
import { actAs } from './desktopAgentActs'
import { OrbButton, SurfaceGhost } from './DesktopAgentGhost'
import { PauseControl, StopButton } from './DesktopAgentSlot'
import { FIELD_FACE_GRANTS, FieldRow } from './DesktopAgentFieldRow'
import { HideTipContext, HideTipLine, useHideTip } from './DesktopAgentHide'
import { KeptRow, VoiceBar } from './DesktopAgentVoiceRow'
import { buttonIn, faceRuling, faceState } from './faceRuling'
import DesktopAgentSurface from './DesktopAgentSurface'
import PermissionsCard, { useGrantsNeedPerson } from './PermissionsCard'
import { ApprovalCard, ApprovalNotices, approvalSaid } from './DesktopAgentApproval'
import { Reply, StepList } from './DesktopAgentStepList'
import { stepLabel } from './desktopAgentSteps'
import { useIslandDocument, useIslandFit, type IslandSize } from './useIslandWindow'
import { endingStays, islandEnding, useIslandView } from './useIslandView'
import { useDesktopAgentOpen } from './useDesktopAgentOpen'
import { useOrbReveal } from './useOrbReveal'
import { useFocusCarry } from './useFocusCarry'

/** Whether *to*, the element taking the keys, is outside the panel's surface. */
const leavesPanel = (to: EventTarget | null) => !(to instanceof Element && to.closest('[data-desktop-agent-surface]'))

/** Status keys that say the agent cannot run here at all. */
const UNAVAILABLE_KEYS = new Set(['desktopAgent.panel.computer_use_off', 'desktopAgent.panel.status_unavailable'])

/** The panel before the window took a size for this document
 *  (`IslandFit.placed`): nothing shows and nothing takes a press. Not hidden
 *  from the keyboard, so a field that holds the focus keeps what is typed. */
const UNPLACED: CSSProperties = { opacity: 0, pointerEvents: 'none' }

/** Marks every click and key down in this window as the panel's own, so the
 *  run's takeover check does not read it as the person taking the target app
 *  back. So is the press that activated the window, of which only the app has an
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
 * on the panel's transparent window, which takes the size of what it shows
 * (`useIslandView` names the faces). The faces are one surface that changes
 * shape between them (`DesktopAgentSurface`), pinned at the window's top left,
 * so the orb never moves and every face grows right and down. On an older app
 * whose window keeps its center on a new size (no `pinsPanelOrigin`), the
 * surface keeps the window's center instead, as it did.
 *
 * - At rest it is the orb (`RestOrb`), with the button that hides the panel
 *   beside it on a hover or while the panel has the keyboard; summoned, the typing face or a
 *   listening face (`FieldRow`).
 * - A live run is a one-row face around the orb (`Mark`), with Stop first.
 *   A hover or a Tab into the working face reveals its newest step
 *   (`useOrbReveal`, on the frame around the surface); Pause is on the
 *   opened run's head row.
 * - The run face opens into the island: the steps, Stop and the field, whose
 *   words steer the run.
 * - A card the run waits on is a face of its own, grown out of the orb with
 *   Stop in the slot: the approval (`DesktopAgentApproval`) or the compact
 *   question card, one at a time, the approval first. Once it is answered, or
 *   the person's Stop ends the run, the panel goes back to the run's face, or
 *   to the opened run if the person had it open.
 *
 * The orb's ring, the slot beside it and the menu bar item's face read one
 * ruling (`orbRuling.ts`).
 */
export default function DesktopAgentPage({ onLive, shown: shownAtFirst = true }: { onLive?: (live: boolean) => void; shown?: boolean }) {
  const panel = useDesktopAgentPanel()
  const still = useReducedMotion()
  const dispatch = useAppDispatch()
  const { live, listening, state, feed, slot } = panel
  // A handed-back question draft (a dismissed or expired card's) goes to this panel's field, not a
  // chat composer. Held for the page's life: the card itself unmounts when its retirement frame lands.
  const { handBack } = panel
  useEffect(() => (slot ? registerQuestionDraftTarget(slot, handBack) : undefined), [slot, handBack])
  const bridge = desktopAgentBridge()
  usePanelInputMarks()
  useIslandDocument()
  // After the panel's own effect, so the app has this state's report first.
  useEffect(() => { onLive?.(live) }, [onLive, live])
  useDesktopAgentOpen()

  const report = useMemo(() => {
    const set = bridge?.setPanelSize
    return set ? (size: IslandSize) => set(size) : undefined
  }, [bridge])
  const fit = useIslandFit(report)
  // The orb stays where it is only on an app that keeps the window's top-left
  // corner; on an older one, whose window keeps its center, the surface grows
  // from the center too.
  const pinned = bridge?.pinsPanelOrigin === true
  // A hands-free session stays on screen across runs: a finished run's face
  // gives way to the listening face rather than hiding the panel.
  const { isOpen: sessionOpen, pulse } = panel.handsFree
  const hide = useCallback(() => { if (!sessionOpen()) bridge?.hidePanel() }, [bridge, sessionOpen])

  useEffect(() => { document.title = i18nT('desktopAgent.ask') }, [])

  const approval = useToolApproval({ slotId: slot || null, slotApprovalChrome: true, dispatch })
  const question = useAppSelector(s => (slot ? pendingQuestionFor(s.chat.pendingQuestions, slot) : null))
  const questionNotice = useAppSelector(s => {
    const notices = s.chat.restoredQuestionNotices
    return Boolean(slot && notices && Object.prototype.hasOwnProperty.call(notices, slot))
  })
  // A run the person stopped waits on no card here any more.
  const cards = Boolean(slot) && !panel.cardsEnded
  const cardUp = cards && (Boolean(approval.pendingApproval) || question != null || questionNotice)
  // The card face: one card at a time, the approval first. A question's
  // notice alone shows on the opened run.
  const cardFace = cards && (approval.pendingApproval ? 'approval' : question ? 'question' : null)
  // Nothing here is in the person's view while the window is hidden or a lock
  // covers it, which the app says, also of a page that comes meanwhile, on its
  // first report, nor before the window took the page's first size. A card waits
  // its time once it is (`AWAY_ATTR`), Enter sends no draft nobody saw, and an
  // ending stays unread. An app from before `onPanelShown` says only the way out
  // (a 0.17.0 preview that runs on as its gateway is updated): there the first
  // press or key is the way back, and what that input does is still unseen.
  const [shows, setShows] = useState(shownAtFirst)
  useEffect(() => {
    let back: ReturnType<typeof setTimeout> | undefined
    // Told of a panel placed again on its display too, whose cards then read
    // where they are, as after a resize.
    const shown = bridge?.onPanelShown?.(() => { setShows(true); window.dispatchEvent(new Event('resize')) })
    const hidden = bridge?.onPanelHidden?.(() => { clearTimeout(back); setShows(false) })
    const input = () => { clearTimeout(back); back = setTimeout(() => setShows(true), 0) }
    const told = new AbortController()
    if (hidden && !shown) for (const type of ['pointerdown', 'keydown'] as const) window.addEventListener(type, input, { capture: true, signal: told.signal })
    return () => { shown?.(); hidden?.(); told.abort(); clearTimeout(back) }
  }, [bridge])
  const inView = shows && fit.placed
  // The question's request outlives its card, which an approval can take off the screen.
  const questionRequest = useQuestionRequest()
  const grantsShow = useGrantsNeedPerson(panel.summons)

  const hasFeed = feed.steps.length > 0 || !!feed.reply
  const statusKey = panelStatusKey(state, live, listening, hasFeed, panel.stopping, panel.speaking)
  const unavailable = !live && statusKey !== null && UNAVAILABLE_KEYS.has(statusKey)
  const unconfirmed = panel.unconfirmed ? i18nT('pages.chatSidebar.needsMeCard.unconfirmed') : ''
  const stateFailed = panel.stateFailed ? i18nT('desktopAgent.panel.state_failed') : ''
  // The run's own failure decides how it ended. A capture's (the voice's error,
  // the listening that stopped) shows with it, and leaves a run that answered
  // done.
  const failure = panel.error || stateFailed || panel.chatFailure || unconfirmed || ''
  const alert = failure || panel.voiceError || panel.listeningEnded || ''
  // A finished run reads the way its face reads it: the status line and the
  // opened island's row say how it ended, and the ghost takes that pose.
  // While the microphone is on the status line says so, and the opened run
  // still shows how it ended (`ran`).
  const runKey = panelStatusKey(state, live, false, hasFeed, panel.stopping)
  const reason = feed.ending ?? state?.run.reason ?? ''
  const ran = state && !live && hasFeed && !(runKey !== null && UNAVAILABLE_KEYS.has(runKey)) ? islandEnding(reason, feed.steps, failure) : null
  const endedAs = listening ? null : ran
  const mood = markMood(ghostMood(statusKey, live), endedAs)
  const status = endedAs
    ? i18nT(markWordKey(mood, false, endedAs))
    : statusKey ? i18nT(statusKey, { app: state?.run.target_app ?? '' }) : ''
  // The voice failed with nothing typed: the face says so in two words, and
  // the reason is the error line under them, as on every face. A summons
  // that asked for the field shows the field, with the reason under it.
  const voiceFailed = Boolean(panel.voiceError) && !listening && !live
  const failed = voiceFailed && panel.mode === 'voice' && !panel.text.trim() && !panel.fieldAsked
  const voiceFailedFace = faceRuling(faceState('pill', panel, { failed })).field?.line === 'failed'
  // The typing face holds nothing but an empty field: losing the keys folds it
  // to the orb. A grant the person must turn on keeps it open with its card,
  // as when Open System Settings takes the keys, and so does a reply being
  // read, whose stop is on it.
  const foldable = !panel.text && !listening && !panel.speaking && !alert && !panel.liveVoiceStopped && !unavailable && !panel.micBlocked && !panel.voiceOff && !grantsShow

  const view = useIslandView({
    live,
    chat: slot ?? '',
    steps: feed.steps,
    reply: feed.reply,
    replyLast: feed.replyLast,
    inView,
    request: feed.request ?? '',
    reason,
    failure,
    alert: alert || panel.liveVoiceStopped,
    cardUp,
    cardFace: Boolean(cardFace),
    summons: panel.summons,
    foldable,
    still,
    hide,
  })

  // Escape closes the opened island, above the panel's own Escape (which
  // hides an idle panel and never stops a run). A card the chat waits on
  // holds it open, and so does an open hands-free session: its Escapes are
  // the panel layer's, where two in a row close the listening.
  const closable = view.view === 'island' && !cardUp && !panel.handsFree.open
  useEscapeLayer(closable, e => {
    if (e.isComposing) return 'yield'
    if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return 'pass'
    // A held key's repeat is not a press: it closes nothing.
    if (e.repeat) return 'take'
    view.collapse()
    return 'take'
  }, ESCAPE_PRIORITY.composer)

  const face = view.view
  const opened = face === 'island'
  const { carryField, orb: orbRef, handlers: keys } = useFocusCarry(panel.fieldRef)
  // An empty typing face folds as its field, or a control beside it, loses the
  // keys to something outside the panel; read as of the newest render, since
  // the blur may come while a newer face commits.
  const folds = useRef(false)
  folds.current = face === 'pill' && foldable && !voiceFailedFace
  const { fold, unfold } = view
  const onLeave = useCallback((e: FocusEvent) => { if (folds.current && leavesPanel(e.relatedTarget)) fold() }, [fold])
  const { focusField } = panel
  const openTyping = useCallback(() => {
    unfold()
    focusField()
  }, [unfold, focusField])
  // A switch to typing (Command+D on the orb at rest) asks for the field.
  const { mode } = panel
  useLayoutEffect(() => { if (mode === 'typing') unfold() }, [mode, unfold])
  // One press for the run's face and for its copy while it changes face: it
  // opens the island, and nothing else. Words the session kept go only by
  // their own Send, which takes its own press.
  const capsulePress = useCapsulePress(view.expand, inView)
  const coverPress = useMemo(() => ({ mark: view.expand }), [view.expand])

  // The run's face has its key where it has no button that opens the run, and
  // on every other run's face too. Off a field, whose own keys these are.
  const { expand } = view
  useEffect(() => {
    if (face !== 'mark') return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== OPEN_RUN.key || e.defaultPrevented || e.repeat || e.isComposing || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return
      e.preventDefault()
      expand()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [face, expand])

  const markShows = markMood(mood, view.ending)
  let ghost: GhostMood
  if (face === 'orb') ghost = 'idle'
  else if (face === 'pill') ghost = voiceFailedFace ? 'stopped' : listening ? (panel.speaking ? 'speaking' : 'listening') : 'idle'
  else if (face === 'mark') ghost = markShows
  else ghost = cardUp ? 'waiting' : markMood(mood, ran)
  // A Stop on its way: this panel's, or one the State reports for the live run.
  const stopping = live && (panel.stopping || mood === 'stopped')
  // The working face's reveal, and the resting orb's. The frame hears it, so the pointer over the
  // still copy the surface shows while the face grows still counts.
  // Of the runs only one that runs, with nothing of its own to say, reveals.
  const revealed = faceRuling(faceState('mark', panel, { stopping, revealed: true })).run
  const reveal = useOrbReveal(inView && ((face === 'orb' && pinned) || (face === 'mark' && panel.run === 'running' && revealed?.line === 'step')), face === 'orb')
  // The button that hides the panel is on this face, as each face draws it.
  const hides = face === 'orb' ? pinned && !panel.sendsHeard : faceRuling(faceState(opened ? 'opened' : face, panel, { notDone: endingStays(view.ending) })).hide
  const hideTip = useHideTip(inView && hides, face)
  const orb: OrbState = {
    live,
    sending: panel.sending,
    paused: panel.run === 'paused',
    stopping,
    card: cardUp,
    listening,
    hearing: panel.handsFree.hearing,
    speaking: panel.speaking,
    ending: live ? null : face === 'mark' ? view.ending : opened ? ran : null,
    unread: view.unread,
    voiceFailed,
    listeningStopped: Boolean(panel.listeningEnded),
  }
  const ring = face === 'orb' ? 'none' : orbRing(orb)
  // The menu bar item's face, taken in the render that rules it, so the
  // state report that carries it goes with the live state it belongs to. A
  // badge comes only once the surface shows the face it is of, so an ending
  // read as it shows puts none there first.
  const menuBar = trayFace(orb)
  if (panel.tray !== menuBar && (menuBar === 'rest' || view.shown)) panel.setTray(menuBar)
  // A question's card says the question it opens at, once, as it comes: its
  // answers so far are read then, and not again as the person gives more.
  const asked = opened && cardFace === 'question' && question ? questionKeyOf(question) : ''
  const [questionSaid, setQuestionSaid] = useState({ of: '', text: '' })
  if (questionSaid.of !== asked) setQuestionSaid({ of: asked, text: question ? question.questions[openQuestion(question.questions, question.draftAnswers)]?.question ?? '' : '' })
  const cardSaid = !opened || !cardFace ? '' : cardFace === 'approval' ? approvalSaid(approval) : questionSaid.text
  const slotHolds = orbSlot(orb)
  const lastStep = feed.steps.at(-1)
  const stepNow = lastStep && !view.stale ? stepLabel(lastStep) : ''
  const pauseControl = <PauseControl panel={panel} />

  // A card's head row holds the run's Stop, with its word, while the run is
  // live; the request or the question starts under it. After it that row says
  // what the card is, so a long one that hides its answers below still says
  // that they are wanted; once a Stop is on its way it says Stopping, as the
  // run's face does.
  const card = faceRuling(faceState('card', panel, { stopping }))
  const stop = buttonIn(card.run, 'stop') ? <StopButton panel={panel} busy={stopping} /> : null
  const cardWord = card.run?.line === 'stopping'
    ? 'desktopAgent.panel.status_stopping'
    : cardFace === 'approval' ? 'desktopAgent.panel.card_needs_ok' : 'desktopAgent.panel.card_has_question'
  const lead = (
    <span className="inline-flex min-w-0 items-center gap-2">
      {stop}
      <span className="min-w-0 truncate text-[13px] font-medium text-text-strong" data-testid="desktop-agent-card-state">{i18nT(cardWord)}</span>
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
        slotKey={slot}
        onFallbackSend={panel.restoreAnswer}
        onDirectSend={panel.answerQuestion}
        locked={panel.stopping}
        canAnswer={panel.cardsOpen}
        request={questionRequest}
      />
    </div>
  )

  // Under the face's first row: the notices, and the grants from the summon
  // on. On a one-row face they take at least the typing face's width, and
  // the face's. A notice line widens the face up to the panel's widest
  // before it wraps.
  const below = opened ? 'w-full' : grantsShow ? 'w-75 min-w-full' : 'w-68 min-w-full'
  const notesWidth = opened ? 'w-full' : `w-max max-w-full ${grantsShow ? 'min-w-75' : 'min-w-68'}`
  const extras = (
    <>
      {cards && !cardFace && questionNotice && <div className={below}>{questionCard}</div>}
      {cards && !cardFace && <div className={`${below} empty:hidden`}><ApprovalNotices approval={approval} /></div>}

      {/* A grant the agent still needs, from the summon on. No hand-off: the
          request field's unsent words (`panel.text`), as for the notices
          below. */}
      <div className={`${below} empty:hidden`}>
        <PermissionsCard onlyWhenNeeded compact handoff={false} className="w-full shrink-0" />
      </div>

      {/* No hand-off on any of these: the request field's unsent words
          (`panel.text`), and the hand-off would load the chat page over this
          window and its Stop. */}
      <div className={`${notesWidth} flex shrink-0 flex-col gap-1 pr-3.5 pb-2.25 pl-11 text-[12px] leading-4 empty:hidden`} data-testid="desktop-agent-notes">
        <ErrorNotice variant="inline" message={panel.error} testId="desktop-agent-error" />
        <ErrorNotice variant="inline" message={stateFailed || null} testId="desktop-agent-state-error" />
        <ErrorNotice variant="inline" message={panel.chatFailure} testId="desktop-agent-chat-error" />
        <ErrorNotice variant="inline" message={panel.voiceError} testId="desktop-agent-voice-error" />
        <ErrorNotice variant="inline" message={panel.listeningEnded || null} testId="desktop-agent-listening-ended" />
        {panel.liveVoiceStopped && (
          <div className="text-muted" role="status" data-testid="desktop-agent-live-voice-stopped">{panel.liveVoiceStopped}</div>
        )}
        {unconfirmed && (
          <div className="text-warn-text" role="status" data-testid="desktop-agent-unconfirmed">{unconfirmed}</div>
        )}
        {unavailable && (
          <div className="text-muted" aria-hidden="true" data-testid="desktop-agent-unavailable">{status}</div>
        )}
        {panel.voiceRefused?.failed && <ErrorNotice variant="inline" message={panel.voiceRefused.words} testId="desktop-agent-voice-refused" />}
        {panel.voiceRefused?.failed === false && <div className="[overflow-wrap:anywhere]" role="status" data-testid="desktop-agent-voice-refused">{panel.voiceRefused.words}</div>}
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
      // The card's own face: it grows out of the orb under the unmoved head
      // row. Past the room the window keeps to, only the card's body scrolls,
      // under the head row that holds Stop.
      <div
        className="flex max-h-[min(360px,var(--da-room-h,360px))] max-w-[min(340px,var(--da-room-w,340px))] flex-col"
        data-testid="desktop-agent-island"
        data-card={cardFace}
      >
        {cardFace === 'approval' ? <ApprovalCard key={approval.approvalKey} approval={approval} panel={panel} lead={lead} /> : questionCard}
        <ApprovalNotices approval={approval} />
        {extras}
        {/* The voice goes on under a card: its stop, and words it kept. */}
        {card.voice && <div className="shrink-0 border-t border-border"><VoiceBar panel={panel} row={card.voice} /></div>}
        {card.kept && <KeptRow panel={panel} />}
      </div>
    )
  } else if (face === 'orb') {
    content = <RestOrb panel={panel} revealed={reveal.shown} closes={hides} onOpen={openTyping} orbRef={orbRef} />
  } else if (face === 'mark') {
    content = <Mark panel={panel} view={view} slot={slotHolds} status={status} step={stepNow} stopping={stopping} still={still} press={capsulePress} revealed={reveal.shown} alert={alert} orbRef={orbRef} />
  } else if (opened) {
    content = (
      // Its height cap takes the room it keeps to (`roomStyle`), so the step
      // list gives up its height first and scrolls.
      <div className="flex max-h-[min(360px,var(--da-room-h,360px))] w-[min(340px,var(--da-room-w,340px))] flex-col" data-testid="desktop-agent-island">
        <IslandHead panel={panel} view={view} slot={slotHolds} status={ran ? i18nT(markWordKey(mood, false, ran)) : status} said={!listening} step={stepNow} stopping={stopping} control={pauseControl} orbRef={orbRef} />
        {/* Until the new request's own rows come, the feed is the run's before. */}
        {!view.stale && feed.steps.length > 0 && <StepList feed={feed} live={live} run={panel.run} still={still} />}
        {!view.stale && feed.reply && <Reply feed={feed} slot={slot} />}
        {extras}
        <div className="border-t border-border"><FieldRow panel={panel} foot fieldRef={carryField} /></div>
      </div>
    )
  } else {
    // Reading aloud, the orb opens the run the reply answers, where New is
    // one press away; listening, it switches to typing.
    const { field, kept } = faceRuling(faceState('pill', panel, { failed: voiceFailedFace }))
    let orbControl: ReactNode = null
    if (buttonIn(field, 'orb')) {
      orbControl = field?.line === 'speaking'
        ? <OrbButton label={i18nT('desktopAgent.panel.steps')} onPress={view.expand} act="open" expanded={false} orbRef={orbRef} testId="desktop-agent-orb" />
        : <OrbButton label={i18nT('components.chatInput.type_label')} onPress={panel.toggleMode} act="type" orbRef={orbRef} testId="desktop-agent-orb" />
    }
    content = (
      // The face's background keeps the field's keys: a press on it, not on
      // a control, takes no focus.
      // eslint-disable-next-line jsx-a11y/no-static-element-interactions -- the handler only keeps the focus where it is and performs no action a role could announce
      <div
        className="relative flex max-h-[min(360px,var(--da-room-h,360px))] max-w-[min(340px,var(--da-room-w,340px))] flex-col"
        onMouseDown={e => { if (!(e.target as Element).closest('button, input, a, [role="button"]')) e.preventDefault() }}
        onBlur={onLeave}
        data-testid="desktop-agent-island"
      >
        <FieldRow panel={panel} failed={voiceFailedFace} fieldRef={carryField} orbRef={orbRef} atLeast={grantsShow ? FIELD_FACE_GRANTS : 0} />
        {kept && <KeptRow panel={panel} />}
        {extras}
        <HideTipLine panel={panel} />
        {orbControl}
      </div>
    )
  }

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
      <div className="sr-only" role="status" data-testid="desktop-agent-status">{status}</div>
      {/* A card's request or question, said once as the card comes; the run's
          status line above stays. */}
      <div className="sr-only" aria-live="polite" data-testid="desktop-agent-card-said">{cardSaid}</div>
      <div className={`absolute top-0 ${pinned ? 'left-0' : 'left-1/2 -translate-x-1/2'}`} style={fit.placed ? undefined : UNPLACED} data-testid="desktop-agent-frame" data-placed={fit.placed ? 'true' : 'false'} {...reveal.handlers} {...keys}>
        {/* A run's ending fades the whole surface before the panel hides. A
            session keeps the panel, so its ending gives way to the listening
            face in the one motion of a change, with no fade. */}
        <DesktopAgentSurface
          face={face}
          fit={fit}
          still={still}
          ghost={<SurfaceGhost mood={ghost} still={still} bob={face === 'mark' && ghost === 'working'} pulse={pulse} ring={ring} level={panel.handsFree.level} summons={panel.summons} />}
          coverPress={coverPress}
          fading={view.fading && !panel.handsFree.open}
          onShow={view.show}
        >
          <HideTipContext.Provider value={hideTip}>{content}</HideTipContext.Provider>
        </DesktopAgentSurface>
      </div>
    </div>
  )
}

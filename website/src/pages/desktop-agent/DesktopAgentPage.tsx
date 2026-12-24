import { useCallback, useEffect, useMemo, type CSSProperties } from 'react'
import { motion } from 'framer-motion'
import { ArrowUp, CircleStop, Keyboard, Loader2, Mic, MicOff, Pause, Play, SquarePen } from 'lucide-react'
import { Btn, IconButton, Input, SendBtn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import PendingQuestionCard from '../../components/PendingQuestionCard'
import DenyOverrideDropdown, { DenyOverrideWarning } from '../../components/DenyOverrideDropdown'
import { approvalBtnClass, useToolApproval } from '../../components/chat-input/approval'
import { coversIrreversible, sessionAllowLabel } from '../../components/chat-input/sessionAllow'
import { SessionRiskLine } from '../../components/HighRiskLine'
import { api } from '../../api/client'
import { useImeGuard } from '../../hooks/useImeGuard'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { desktopAgentBridge } from '../../hooks/useDesktopAgent'
import { useAppDispatch, useAppSelector } from '../../store'
import { pendingQuestionFor } from '../../store/chatSlice'
import { i18nT } from '../../i18n/t'
import { panelStatusKey, useDesktopAgentPanel, type DesktopAgentPanel } from './useDesktopAgentPanel'
import { ghostMood, markMood, markWordKey, runRowText, type GhostMood } from './desktopAgentIsland'
import { Mark, StopButton, useCapsulePress } from './DesktopAgentMark'
import { IslandGhost, PillGhost, SurfaceGhost, TakeHeard } from './DesktopAgentGhost'
import DesktopAgentSurface from './DesktopAgentSurface'
import PermissionsCard from './PermissionsCard'
import { Reply, StepList } from './DesktopAgentStepList'
import { useIslandDocument, useIslandFit, type IslandSize } from './useIslandWindow'
import { islandEnding, MARK_FADE_MS, useIslandView, type IslandViewState } from './useIslandView'

/** Status keys that say the agent cannot run here at all. */
const UNAVAILABLE_KEYS = new Set(['desktopAgent.panel.computer_use_off', 'desktopAgent.panel.status_unavailable'])

/** The panel before the window took a size for this document
 *  (`IslandFit.placed`): nothing shows and nothing takes a press. Not hidden
 *  from the keyboard, so a field that holds the focus keeps what is typed. */
const UNPLACED: CSSProperties = { opacity: 0, pointerEvents: 'none' }

type Approval = ReturnType<typeof useToolApproval>

/** A permission the run waits on, answered here as in any chat. A card that
 *  would override a security rule keeps the chat's override presentation and
 *  its scopes; every other card is Deny or Allow. From the person's Stop
 *  on, the card is locked (`DesktopAgentPanel.cardsOpen`): the Stop refuses it
 *  at the gateway, and an Allow sent before that lands would let the run act. */
function ApprovalRow({ approval, panel }: { approval: Approval; panel: DesktopAgentPanel }) {
  const { approvalNotice: notice, approvalNoticeKind: noticeKind, approvalDenyRule: denyRule } = approval
  const failed = noticeKind === 'error' && typeof notice === 'string' && notice ? notice : null
  const locked = approval.approvalSubmitting || panel.stopping
  const decide = (action: string) => { if (panel.cardsOpen()) approval.handleApprovalAction(action) }
  return (
    <>
      {approval.pendingApproval && (
        <div className="mx-3 mb-2 shrink-0 rounded-lg border border-border bg-bg" data-testid="desktop-agent-approval" data-deny-override={denyRule ? 'true' : 'false'}>
          {/* The answers share one line below the label when they leave it no room. */}
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 py-1 pr-1 pl-2.5">
            <span className="min-w-56 flex-1 truncate text-[13px] text-text">{approval.approvalLabel}</span>
            <div className="ml-auto flex items-center gap-2">
              <Btn onClick={() => decide('rejected')} disabled={locked} className="py-0.5" data-testid="desktop-agent-deny">
                {i18nT('desktopAgent.panel.deny')}
              </Btn>
              {denyRule ? (
                <DenyOverrideDropdown disabled={locked} className={approvalBtnClass} family={approval.approvalDenyFamily} only={approval.approvalDenyOnly} covers={approval.approvalDenySession} onAction={decide} />
              ) : (
                <Btn primary={!coversIrreversible(approval.approvalSessionAllow)} onClick={() => decide('approved')} disabled={locked} className="py-0.5" data-testid="desktop-agent-allow">
                  {sessionAllowLabel(approval.approvalSessionAllow) || i18nT('desktopAgent.panel.allow')}
                </Btn>
              )}
            </div>
          </div>
          {!denyRule && <SessionRiskLine sessionAllow={approval.approvalSessionAllow} className="px-2.5 pb-1.5 text-[12px]" />}
          {denyRule && <DenyOverrideWarning rule={denyRule} family={approval.approvalDenyFamily} detail={approval.approvalDenyDetail} command={approval.approvalDenyCommand} irreversible={approval.approvalDenyIrreversible} />}
        </div>
      )}
      {/* No hand-off: the request field's unsent words (`panel.text`); the hand-off
          would load the chat page over this window. The card stays pending for
          another try. */}
      <div className="mx-3 mb-2 shrink-0 empty:hidden">
        <ErrorNotice variant="inline" message={failed} onDismiss={() => approval.setApprovalNotice(null)} testId="desktop-agent-approval-error" />
        {notice && noticeKind !== 'error' && <div className="text-[12px] text-muted" role="status" data-testid="desktop-agent-approval-status">{notice}</div>}
      </div>
    </>
  )
}

/** Marks every click and key down in this window as the panel's own, so the
 *  run's takeover check does not read it as the person taking the target app
 *  back. A mark that fails is dropped: the next input sends another. */
function usePanelInputMarks() {
  useEffect(() => {
    const mark = () => { api.noteDesktopAgentPanelInput().catch(() => {}) }
    window.addEventListener('pointerdown', mark, true)
    window.addEventListener('keydown', mark, true)
    return () => {
      window.removeEventListener('pointerdown', mark, true)
      window.removeEventListener('keydown', mark, true)
    }
  }, [])
}

/** New: leaves the last chat, so the next request starts a new one. Its word
 *  shows beside the icon. */
function NewButton({ onNew }: { onNew: () => void }) {
  return (
    <Btn type="button" onClick={onNew} className="h-8 shrink-0 gap-1 rounded-lg border-transparent px-2 text-muted hover:border-transparent hover:text-text" data-testid="desktop-agent-new">
      <SquarePen size={14} aria-hidden="true" />
      {i18nT('desktopAgent.panel.new')}
    </Btn>
  )
}

/** The request field and what sits beside it: Send once there are words, New
 *  where the last chat can be left, and in one slot the switch to the other
 *  input or, while it listens, Stop listening (the switch stays on Command+D),
 *  which is Stop reading while a reply is read aloud and then stops only the
 *  reply, so the listening goes on.
 *  On the pill the ghost's spot leads it; while words the session judged not
 *  meant for the agent are kept, that spot is Send with those words, and the
 *  field's Send gives way to it (Enter still sends the field). */
function FieldRow({ panel, pill = false, onNew }: { panel: DesktopAgentPanel; pill?: boolean; onNew?: () => void }) {
  const ime = useImeGuard()
  const { listening, speaking, mode } = panel
  const taking = pill && panel.handsFree.holding
  // The switch shows and names what a press does: the input it switches to.
  const SwitchIcon = mode === 'typing' ? Mic : Keyboard
  const switchLabel = i18nT(mode === 'typing' ? 'components.chatInput.switch_to_voice' : 'components.chatInput.type_label')
  // While it listens, the pill says whether the agent is reading a reply aloud.
  const placeholder = i18nT(listening ? (speaking ? 'desktopAgent.panel.status_speaking' : 'desktopAgent.panel.status_listening') : 'desktopAgent.ask')
  const stopLabel = i18nT(speaking ? 'desktopAgent.panel.stop_voice' : 'desktopAgent.panel.stop_listening')
  return (
    <div className="flex h-13.5 shrink-0 items-center gap-1.5 px-2.5" data-testid="desktop-agent-field-row">
      {pill && (taking ? <TakeHeard words={panel.handsFree.heard ?? ''} round={panel.handsFree.pulse} onTake={() => { panel.handsFree.takeHeard() }} /> : <PillGhost />)}
      <Input
        ref={panel.fieldRef}
        className="min-w-0 flex-1 border-transparent bg-transparent px-1.5"
        aria-label={i18nT('desktopAgent.ask')}
        placeholder={placeholder}
        value={panel.text}
        onChange={e => {
          panel.setText(e.target.value)
          panel.voice.noteComposerValue(e.target.value)
        }}
        onBeforeInput={() => panel.voice.noteUserInput()}
        {...ime.bindEnter<HTMLInputElement>({ onEnter: () => { void panel.submit() } })}
        data-testid="desktop-agent-field"
        data-desktop-agent-field=""
      />
      {panel.text && !taking && (
        <SendBtn
          onClick={() => void panel.submit()}
          disabled={!panel.text.trim()}
          busy={panel.sending}
          aria-label={i18nT('desktopAgent.panel.send')}
          className="inline-flex size-8 min-h-8 shrink-0 items-center justify-center rounded-lg p-0"
          data-testid="desktop-agent-send"
        >
          <ArrowUp size={16} aria-hidden="true" />
        </SendBtn>
      )}
      {onNew && <NewButton onNew={onNew} />}
      {/* The native tooltip, drawn outside the panel's small window, not the
          in-page hint, which the window's edge would cut. Stop listening is a
          recorder's stop, in the listening color: the field beside it says
          Listening, or Reading aloud while the stop, named Stop reading, ends only
          the reply. While a reply is read aloud the stop shows that name next
          to its icon: it widens to show it and narrows back once the reply is
          over. The name is the button's own, so the text is not read twice. */}
      {listening ? (
        <IconButton
          variant="active"
          aria-label={stopLabel}
          title={stopLabel}
          onClick={speaking ? panel.stopReply : panel.stopListening}
          className="inline-flex h-8 min-w-8 shrink-0 items-center justify-center rounded-lg px-2"
          data-testid="desktop-agent-stop-listening"
        >
          <CircleStop size={16} className="shrink-0" aria-hidden="true" />
          <span
            aria-hidden="true"
            className={`overflow-hidden whitespace-nowrap text-[13px] transition-[max-width,opacity,padding] duration-200 ease-[cubic-bezier(.16,1,.3,1)] motion-reduce:transition-none ${speaking ? 'max-w-48 pl-1.5 opacity-100' : 'max-w-0 pl-0 opacity-0'}`}
            data-testid="desktop-agent-stop-name"
            data-shown={speaking}
          >
            {i18nT('desktopAgent.panel.stop_voice')}
          </span>
        </IconButton>
      ) : (
        <IconButton
          aria-label={switchLabel}
          title={switchLabel}
          onClick={panel.toggleMode}
          className="inline-flex size-8 shrink-0 items-center justify-center rounded-lg"
          data-testid="desktop-agent-mode"
          data-mode={mode}
        >
          <SwitchIcon size={16} aria-hidden="true" />
        </IconButton>
      )}
    </div>
  )
}

/** The opened island's top row: the ghost (closes it), the step running now or
 *  the status words (how a finished run ended), Pause or Resume, and Stop; New
 *  once the run is over. */
function IslandHead({ panel, view, mood, status }: { panel: DesktopAgentPanel; view: IslandViewState; mood: GhostMood; status: string }) {
  const { live, run, feed } = panel
  const { text, step } = live ? runRowText(status, mood, feed.steps) : { text: status, step: false }
  const working = live && mood === 'working'
  return (
    <div className="flex h-13.5 shrink-0 items-center gap-2 px-2.5" data-testid="desktop-agent-run-row">
      {panel.handsFree.holding ? <TakeHeard words={panel.handsFree.heard ?? ''} round={panel.handsFree.pulse} onTake={() => { panel.handsFree.takeHeard() }} /> : <IslandGhost onClose={view.collapse} />}
      {working && <Loader2 size={13} className="shrink-0 animate-spin text-accent" aria-hidden="true" />}
      {/* A step's words are heard as each lands; status words are the status line's. */}
      <span className="min-w-0 flex-1 truncate text-[13px] text-text" aria-live={step ? 'polite' : undefined} aria-hidden={step ? undefined : true} data-testid="desktop-agent-now">
        {text}
      </span>
      {live && run === 'running' && (
        <IconButton aria-label={i18nT('desktopAgent.panel.pause')} onClick={() => void panel.pause()} className="inline-flex size-8 shrink-0 items-center justify-center rounded-lg" data-testid="desktop-agent-pause">
          <Pause size={15} aria-hidden="true" />
        </IconButton>
      )}
      {live && run === 'paused' && (
        <IconButton aria-label={i18nT('desktopAgent.panel.resume')} onClick={() => void panel.resume()} className="inline-flex size-8 shrink-0 items-center justify-center rounded-lg" data-testid="desktop-agent-resume">
          <Play size={15} aria-hidden="true" />
        </IconButton>
      )}
      {live && <StopButton panel={panel} />}
      {!live && (feed.steps.length > 0 || !!feed.reply) && <NewButton onNew={panel.startNew} />}
    </div>
  )
}

/**
 * The desktop agent's panel (`/desktop-agent`): one chat, no dashboard chrome,
 * on the panel's transparent window, which takes the size of what it shows
 * (`useIslandView` names the three faces). The faces are one surface that
 * changes shape between them (`DesktopAgentSurface`).
 *
 * - Summoned, it is the input pill: the ghost, the field, the voice switch.
 * - A live run collapses it to the mark at the top center.
 * - The mark opens into the island: the steps, Pause or Resume, Stop, and the
 *   field, whose words steer the run. A card the run waits on opens it by
 *   itself, and it closes back to the mark once the card is answered or the
 *   person's Stop ends the run.
 */
export default function DesktopAgentPage({ onLive }: { onLive?: (live: boolean) => void }) {
  const panel = useDesktopAgentPanel()
  const still = useReducedMotion()
  const dispatch = useAppDispatch()
  const { live, listening, state, feed, slot } = panel
  const bridge = desktopAgentBridge()
  usePanelInputMarks()
  useIslandDocument()
  // After the panel's own effect, so the app has this state's report first.
  useEffect(() => { onLive?.(live) }, [onLive, live])

  const report = useMemo(() => {
    const set = bridge?.setPanelSize
    return set ? (size: IslandSize) => set(size) : undefined
  }, [bridge])
  const fit = useIslandFit(report)
  // A hands-free session stays on screen across runs: a finished run's mark
  // gives way to the listening pill rather than hiding the panel. While Send
  // what you said shows, the working ghost rests instead of floating, so it
  // stays inside that button.
  const { isOpen: sessionOpen, holding, pulse } = panel.handsFree
  const hide = useCallback(() => { if (!sessionOpen()) bridge?.hidePanel() }, [bridge, sessionOpen])

  useEffect(() => { document.title = i18nT('desktopAgent.ask') }, [])

  const approval = useToolApproval({ slotId: slot || null, slotApprovalChrome: true, dispatch })
  const questionUp = useAppSelector(s => {
    if (!slot) return false
    const notices = s.chat.restoredQuestionNotices
    return pendingQuestionFor(s.chat.pendingQuestions, slot) != null
      || Boolean(notices && Object.prototype.hasOwnProperty.call(notices, slot))
  })
  // A run the person stopped waits on no card here any more.
  const cards = Boolean(slot) && !panel.cardsEnded
  const cardUp = cards && (Boolean(approval.pendingApproval) || questionUp)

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
  // A finished run reads the way its mark reads it: the status line and the
  // opened island's row say how it ended, and the ghost takes that pose.
  const endedAs = state && !live && !listening && hasFeed && !unavailable ? islandEnding(state.run.reason, feed.steps, failure) : null
  const mood = markMood(ghostMood(statusKey, live), endedAs)
  const status = endedAs
    ? i18nT(markWordKey(mood, false, endedAs))
    : statusKey ? i18nT(statusKey, { app: state?.run.target_app ?? '' }) : ''

  const view = useIslandView({
    live,
    steps: feed.steps,
    reply: feed.reply,
    request: feed.request ?? '',
    reason: state?.run.reason ?? '',
    failure,
    alert,
    cardUp,
    summons: panel.summons,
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
  // One press for the capsule and for its copy while it changes face: it opens
  // the island, and nothing else. Words the session kept go only by Send what
  // you said, which takes its own press.
  const capsulePress = useCapsulePress(view.expand)
  const coverPress = useMemo(() => ({ mark: capsulePress.onPointerDown }), [capsulePress])
  const markShows = markMood(mood, view.ending)
  const ghost = face === 'pill' ? (listening ? 'listening' : 'idle') : face === 'mark' ? markShows : mood
  return (
    <div
      className="relative h-screen w-screen overflow-hidden"
      data-testid="desktop-agent-panel"
      data-live={live ? 'true' : 'false'}
      data-ready={state ? 'true' : 'false'}
      data-motion={still ? 'reduced' : 'full'}
      data-view={face}
    >
      <h1 className="sr-only">{i18nT('desktopAgent.ask')}</h1>
      <div className="sr-only" role="status" data-testid="desktop-agent-status">{status}</div>
      <div className="absolute top-0 left-1/2 -translate-x-1/2" style={fit.placed ? undefined : UNPLACED} data-testid="desktop-agent-frame" data-placed={fit.placed ? 'true' : 'false'}>
        {/* A run's ending fades the whole surface before the panel hides. */}
        <motion.div initial={false} animate={{ opacity: view.fading ? 0 : 1 }} transition={{ duration: still || !view.fading ? 0 : MARK_FADE_MS / 1000 }}>
          <DesktopAgentSurface
            face={face}
            fit={fit}
            still={still}
            ghost={<SurfaceGhost mood={ghost} still={still} float={face === 'mark' && ghost === 'working' && !holding} pulse={pulse} />}
            coverPress={coverPress}
          >
            {face === 'mark' ? (
              <Mark panel={panel} view={view} mood={markShows} still={still} press={capsulePress} />
            ) : (
              // Its width and height caps take the room it keeps to (`roomStyle`), so
              // the step list gives up its height first and scrolls.
              <div className="flex max-h-[min(22.5rem,var(--da-room-h,22.5rem))] w-[min(30rem,var(--da-room-w,30rem))] flex-col" data-testid="desktop-agent-island">
                {opened ? (
                  <IslandHead panel={panel} view={view} mood={mood} status={status} />
                ) : (
                  <FieldRow panel={panel} pill onNew={hasFeed ? panel.startNew : undefined} />
                )}

                {opened && feed.steps.length > 0 && <StepList feed={feed} live={live} run={panel.run} still={still} />}
                {opened && feed.reply && <Reply feed={feed} slot={slot} />}

                {cards && (
                  // As tall as the card, so its answer buttons show; the step list
                  // gives up its room first, and the card scrolls only past the island.
                  // Locked from the person's Stop, as the approval row is: an answer
                  // sent before the stop lands would let the run go on.
                  <div className="mx-3 mb-2 min-h-0 overflow-y-auto empty:hidden" data-testid="desktop-agent-question">
                    <PendingQuestionCard
                      slotKey={slot}
                      onFallbackSend={panel.restoreAnswer}
                      onDirectSend={panel.answerQuestion}
                      locked={panel.stopping}
                      canAnswer={panel.cardsOpen}
                    />
                  </div>
                )}
                {cards && <ApprovalRow approval={approval} panel={panel} />}

                {/* A grant the agent still needs, from the summon on. No hand-off:
                    the request field's unsent words (`panel.text`), as for the
                    notices below. */}
                <PermissionsCard onlyWhenNeeded summons={panel.summons} handoff={false} className="mx-3 mb-2 shrink-0" />

                {/* No hand-off on any of these: the request field's unsent words
                    (`panel.text`), and the hand-off would load the chat page over
                    this window and its Stop. */}
                <div className="mx-3 mb-2 flex shrink-0 flex-col gap-1 empty:hidden">
                  <ErrorNotice variant="inline" message={panel.error} testId="desktop-agent-error" />
                  <ErrorNotice variant="inline" message={stateFailed || null} testId="desktop-agent-state-error" />
                  <ErrorNotice variant="inline" message={panel.chatFailure} testId="desktop-agent-chat-error" />
                  <ErrorNotice variant="inline" message={panel.voiceError} testId="desktop-agent-voice-error" />
                  <ErrorNotice variant="inline" message={panel.listeningEnded || null} testId="desktop-agent-listening-ended" />
                  {unconfirmed && (
                    <div className="text-[12px] text-warn-text" role="status" data-testid="desktop-agent-unconfirmed">{unconfirmed}</div>
                  )}
                  {unavailable && (
                    <div className="text-[12px] text-muted" aria-hidden="true" data-testid="desktop-agent-unavailable">{status}</div>
                  )}
                  {(panel.micBlocked || panel.voiceOff) && (
                    <div className="flex items-center gap-1.5 text-[12px] text-text" data-testid={panel.micBlocked ? 'desktop-agent-allow-mic' : 'desktop-agent-voice-off'}>
                      <MicOff size={13} className="shrink-0 text-muted" aria-hidden="true" />
                      {panel.micBlocked ? (
                        <span>{i18nT('desktopAgent.panel.allow_mic')}</span>
                      ) : (
                        <Btn type="button" onClick={panel.openVoiceSettings} className="rounded-none border-none bg-transparent p-0 text-left text-[12px] text-accent hover:bg-transparent hover:underline" data-testid="desktop-agent-voice-settings">
                          {panel.voiceOff}
                        </Btn>
                      )}
                    </div>
                  )}
                </div>

                {opened && <div className="border-t border-border"><FieldRow panel={panel} /></div>}
              </div>
            )}
          </DesktopAgentSurface>
        </motion.div>
      </div>
    </div>
  )
}

import { useState, type RefObject, type Dispatch, type SetStateAction, type ReactNode } from 'react'
import { motion } from 'framer-motion'
import type { ChatNavigationData } from '../../../hooks/useChatNavigation'
import type { UseVirtualChatReturn, VirtualItem } from '../../../hooks/virtualizer/types'
import type { ChatSlot, ChatMessage } from '../../../types'
import { PROMPT_ABOVE_IDX, type PinnedPromptState } from '../../../utils/pinnedPrompt'
import type { TurnItem, DisplayItem } from '../types'
import { isHiddenInvisibleAssistantRow } from '../../../utils/invisibleText'
import { ChatTranscriptSkeleton } from '../../../components/ChatTranscriptSkeleton'
import { RunInTerminalOriginSlot } from '../../../components/runInTerminalScope'
import CollapsibleToolGroup from '../CollapsibleToolGroup'
import { MeasureFarm } from '../../../hooks/virtualizer/MeasureFarm'
import { msgIdentityKey } from '../ChatPageMessageContent'
import type { useActiveSlotState } from './activeSlotState'
import { DOCK_CLEARANCE_PX } from '../composerDockMetrics'
import EarlierMessagesBar from '../EarlierMessagesBar'
import TranscriptScrollShell from '../TranscriptScrollShell'
import TurnNavigationMinimap from '../TurnNavigationMinimap'
import WelcomeView from '../../../components/WelcomeView'
import { useMarkTranscriptShown } from '../../../hooks/useAckCronNotesInView'
import { useFirstChatShown } from '../../../lib/firstScreen'
import { ChatProjectDirCtx, ChatRunsHereCtx } from '../../../components/markdown/contexts'
import { useChatRunsHere } from '../../../components/sessionEnvironmentHooks'
import CrewModeWelcome from '../../../components/CrewModeWelcome'
import SessionPulseSurveyCard from '../../../components/SessionPulseSurveyCard'
import WhereYouLeftOffRow from '../WhereYouLeftOffRow'
import { ChatFooter } from '..'
import { preparingCaption } from '../../../components/chat/preparingCaption'
import PreparingReplyBubble from '../../../components/chat/PreparingReplyBubble'
import type { ChatConfig } from '../ChatSettings'
import TurnBlock from '../TurnBlock'
import { RowLiveCards } from '../ComputerUseLiveCard'
import type { TurnLive } from '../turnLiveCards'
import type { ThinkingTipRowValue } from '../ThinkingTip'
import { lazyRetry } from '../../../components/lazyRetry'
import { i18nT } from '../../../i18n/t'

/**
 * Height of the transcript's tail spacer, in px.
 *
 * This plus the scroller's own dock clearance is the gap between the last line of
 * the transcript and the top of the composer dock when the reader is at the
 * bottom. It is a px value and not `vh` on purpose: as `2vh` the clearance tracked
 * the viewport and the margin was one pixel at 844px tall, so every shorter
 * viewport — i.e. every phone — landed the last line under the dock.
 */
const TRANSCRIPT_TAIL_SPACER_PX = 16

// The exploratory tip hooks, loaded after the first paint so they stay out of
// the dashboard's first load (ThinkingTip.tsx); until then the footer shows no
// tip. No hand-off: this sits above the chat composer, whose draft is unsaved
// local state the hand-off's navigation would discard.
const ThinkingTipController = lazyRetry(async () => ({ default: (await import('../ThinkingTip')).ThinkingTipController }), {
  layout: 'inline',
  title: () => i18nT('pages.chat.thinkingTip.load_failed'),
  scope: 'thinking-tip-controller',
  askAgent: false,
})

interface ChatTranscriptViewProps {
  embedded?: boolean
  popout?: boolean
  /** The composer under this transcript is a crew worker's steer-only one, with no Steer / Queue menu. */
  steerOnly?: boolean
  activeSlot: string | null
  appToolCallIds: ReadonlySet<string>
  titleInTopbar: boolean
  /** A worker breadcrumb sits under the phone's shell bar, so the spacer stays. */
  workerBreadcrumb?: boolean
  activityOpen: boolean
  completedTurnCount: number
  cursorIsForActiveSlot: boolean
  kiroCrewVersion: string
  loadingOlder: boolean
  olderFailed: boolean
  setTurnDisclosureFor: (key: string, expanded: boolean) => void
  slotHasMore: boolean
  slotLoading: boolean
  slotRunning: boolean
  slotState: ReturnType<typeof useActiveSlotState>['slotState']
  environmentStart: ReturnType<typeof useActiveSlotState>['environmentStart']
  slotStopping: boolean
  slotSwitchTarget: string | null
  turnDisclosure: Record<string, boolean>
  turnRowMayBeLive: (it: TurnItem) => boolean
  setInput: (next: string | ((prev: string) => string)) => void
  /** The composer's `send`, for a start-screen card (the `first_run_cards` preview).
   *  Absent while nothing can go out, so the cards are off. */
  sendCard?: (text: string, slot: undefined, steer: undefined, isolated: true, sendNow: false, onUndelivered: undefined, reportConfirmed: undefined, ownFiles: readonly string[], launchOrigin: 'software', ownFirstMessage: true) => unknown
  isWelcomeState: boolean
  /** The chat runs on the conductor (crewModeSwitch): the welcome hero is the Crew Mode page. */
  crewModeOn: boolean
  /** Opens the side panel task board (crewModeSwitch); unset when this chat has no Overview. */
  openTaskBoard?: () => void
  chatConfig: ChatConfig
  scrollerRef: RefObject<HTMLDivElement>
  bindScroller: Dispatch<SetStateAction<HTMLDivElement | null>>
  handleSurveyLayoutChange: () => void
  onScrollPin: () => void
  pinned: PinnedPromptState | null
  /** Decides a collapsed tool group's pending row, bound to the request it names. */
  decideRow: (meta: Record<string, unknown> | undefined, action: string) => Promise<void>
  currentSlot: ChatSlot | undefined
  /** The project relative transcript paths join to (`useChatProjectDir`), or null. */
  projectDir?: string | null
  regenerating: boolean
  sendUnconfirmed: boolean
  dockH: number
  lastRole: string
  streamTick: number
  /** `transcriptActivityKey(messages)` once the transcript is loaded, for the footer's stall notice. */
  footerActivityKey?: string
  /** `turnSentHere(messages)`: this tab sent the current turn, so its stall watch starts at once. */
  footerSentHere?: boolean
  /** `allToolCallsReturned` over the active slot's tool log, for the footer's stall notice. */
  footerToolsReturned?: boolean
  /** The shared frontend identity for this running turn's two tip placements. */
  tipTurnId: string | null
  /** Drawn in the live slot, above the footer (after the rows, or before them top-down): ChatPage's live card of the running turn's KAS engine sub-agents. */
  liveFoot?: ReactNode
  toggleAct: () => void
  renderedDisplayItems: DisplayItem[]
  /** What a turn draws beyond its rows (`useTurnLive`). */
  turnLive: (item: DisplayItem) => TurnLive | undefined
  stableMsgKey: (m: ChatMessage) => string
  virtualKey: (it: DisplayItem, i: number) => string
  handleLoadEarlier: () => void
  /** The page's older-messages spinner while it lives in the earlier-messages bar (no pinned card shown). */
  barSpinner?: ReactNode
  virt: UseVirtualChatReturn<DisplayItem>
  visibleDisplayItems: VirtualItem<DisplayItem>[]
  chatNav: ChatNavigationData
  navigateToTurn: (displayIndex: number, opts?: { instant?: boolean; }) => void
  turnStepAnnouncement: string
  /** Text for the transcript's one live region; see TranscriptScrollShell's `announcement`. */
  announcement?: string
  renderFarmItem: (i: number) => React.ReactNode
  renderMessage: (i: number, m: ChatMessage) => ReactNode
  renderTurnItem: (it: TurnItem, _j: number) => JSX.Element | null
  /** The top-down layout: rows are newest block first, the composer dock
   *  floats over the TOP of the scroller, and history loads at the bottom. */
  topDown?: boolean
  /** Top-down layout only: the dock's top edge in this column (the overlay
   *  title band it sits under, 0 or 64). The scroller pays it once, as part of
   *  its top padding. */
  dockTop?: number
  /** The turns in screen order (`useTranscriptPins`), for the minimap: newest
   *  first when `topDown`. Defaults to `chatNav.sections`. */
  minimapSections?: ChatNavigationData['sections']
  /** Index of the last row of the newest turn block: where the live reply
   *  streams. `renderedDisplayItems.length - 1` in the chronological order. */
  headBlockEnd?: number
}

/**
 * The transcript column: the welcome hero, or the turn minimap and the scroll shell with its rows, the earlier-messages bar, the measurement farm, the footer, the pulse survey and the tail spacer; and the restore skeleton.
 */
export default function ChatTranscriptView({
  embedded, popout, steerOnly = false, activeSlot, appToolCallIds, titleInTopbar, workerBreadcrumb = false, activityOpen, completedTurnCount, cursorIsForActiveSlot, kiroCrewVersion, loadingOlder, olderFailed, setTurnDisclosureFor, slotHasMore,
  slotLoading, slotRunning, slotState, environmentStart, slotStopping, slotSwitchTarget, turnDisclosure, turnRowMayBeLive, setInput, sendCard, isWelcomeState, crewModeOn, openTaskBoard, chatConfig, scrollerRef, bindScroller, handleSurveyLayoutChange,
  onScrollPin, pinned, decideRow, currentSlot, projectDir = null, regenerating, sendUnconfirmed, dockH, lastRole, streamTick, footerActivityKey, footerSentHere = false, footerToolsReturned = false, tipTurnId, liveFoot, toggleAct, renderedDisplayItems, turnLive, stableMsgKey, virtualKey, handleLoadEarlier,
  barSpinner, virt, visibleDisplayItems, chatNav, navigateToTurn, turnStepAnnouncement, announcement, renderFarmItem, renderMessage, renderTurnItem,
  topDown = false, dockTop = 0, minimapSections, headBlockEnd = renderedDisplayItems.length - 1,
}: ChatTranscriptViewProps) {
  // This pane shows the chat's transcript once it has loaded rows; a bell note
  // for a cron run is read against that (#23564). Not while the restore gate
  // hides the rows behind the skeleton: loaded is not yet visible.
  // The scroller is what the on-screen backstop probes.
  const chatRunsHere = useChatRunsHere(currentSlot)
  // The chats the start screen's "Show more ideas" is open in. Held here, above
  // the choice of start screen, Crew Mode page or transcript, so it outlives each.
  const [moreIdeasOpenIn, setMoreIdeasOpenIn] = useState<readonly string[]>([])
  useMarkTranscriptShown(activeSlot, !slotLoading && !virt.restoreGate && !isWelcomeState && renderedDisplayItems.length > 0, () => scrollerRef.current)
  // An empty chat counts: its welcome is what the person was waiting for.
  useFirstChatShown(!!activeSlot && !slotLoading && !virt.restoreGate)
  // Exploratory tips beside "Thinking…" (ThinkingTip.tsx): the dashboard chat
  // on a desktop or a phone. Embedded and popped-out chats, crew worker chats
  // (no ghost loader) and temporary sessions show none.
  const [thinkingTipValue, setThinkingTipValue] = useState<ThinkingTipRowValue | null>(null)
  const thinkingTipScope = tipTurnId
  const thinkingTipRow = thinkingTipValue
    && thinkingTipValue.slotKey === activeSlot
    && thinkingTipValue.scope === thinkingTipScope
    ? thinkingTipValue.row
    : null
  const thinkingTipController = (
    <ThinkingTipController
      running={slotRunning}
      slotKey={activeSlot}
      localKey={currentSlot && currentSlot.executor !== 'remote' ? currentSlot.key : null}
      blocked={!!embedded || !!popout || steerOnly || currentSlot?.memory_mode === 'temporary'}
      turnId={tipTurnId}
      projectDir={projectDir}
      splitSend={!steerOnly}
      onChange={setThinkingTipValue}
    />
  )

  const historySlot = <>
    {/* Mid-switch `slotHasMore` still describes the outgoing chat, so the cursor
        key gates the bar to match the paging thunk's own precondition. */}
    {slotHasMore && cursorIsForActiveSlot && (
      <EarlierMessagesBar loading={loadingOlder} failed={olderFailed} onLoad={handleLoadEarlier} onFocusRelease={() => scrollerRef.current?.focus()} spinner={barSpinner} />
    )}
  </>
  const liveSlot = <>
    {/* Off-screen measurement farm. Kept first in the live slot, exactly where
        it sat before the scroll shell was extracted: it renders into a
        zero-height overflow-hidden box, so its position only has to be inside
        the transcript's own column. Its width makes the measurements true. */}
    <MeasureFarm
      enabled={!!activeSlot && !slotLoading}
      scope={virt.farmScope}
      // NOT paused on slotRunning: a session with an agent working
      // is "running" for minutes at a stretch (tool executions),
      // and gating the farm on it disabled measured geometry on
      // exactly the sessions people actively read — every row they
      // scrolled to was estimate-priced and corrected under their
      // finger. Streaming regroups are safe: farmRecord revalidates
      // row identity at write time and drops stale writes.
      paused={loadingOlder}
      count={renderedDisplayItems.length}
      // No visible row yet: start from the live end, the last row
      // chronologically and row 0 in the top-down layout.
      originIndex={visibleDisplayItems[0]?.index ?? (topDown ? 0 : Math.max(0, renderedDisplayItems.length - 1))}
      isMeasured={virt.farmIsMeasured}
      isMounted={virt.farmRowMounted}
      inReach={virt.farmInReach}
      keyAt={(i) => { const it = renderedDisplayItems[i]; return it ? virtualKey(it, i) : null }}
      record={virt.farmRecord}
      renderItem={renderFarmItem}
      scrollerEl={() => scrollerRef.current}
    />
    {liveFoot}
    {/* Footer */}
    {thinkingTipController}
    <ChatFooter statusLabel={environmentStart} admissionQueued={!!currentSlot?.admission_queued} running={slotRunning} stopping={slotStopping} state={slotState} lastRole={lastRole} streamTick={streamTick} regenerating={regenerating} stopState={currentSlot?.stop_state} sendUnconfirmed={sendUnconfirmed} browserSessionKey={activeSlot} activityKey={footerActivityKey} sentHere={footerSentHere} toolsReturned={footerToolsReturned} waitingOnUser={!!currentSlot?.pending_approval || !!currentSlot?.needs_input} thinkingTipRow={thinkingTipRow} />
    {/* The warm catch-up being prepared outside a turn: the gateway's
        caption inside a reply bubble, where the welcome then lands. */}
    <PreparingReplyBubble caption={preparingCaption(currentSlot)} shown={!!currentSlot?.preparing && !slotRunning} testId="chat-preparing-catch-up" />
    {/* Keyed like the survey card below, and gated on the loaded history for
        the same reason: the row compares the transcript with how it was
        when this chat opened. A catch-up being prepared counts as busy:
        its row is about to land. */}
    {activeSlot && !slotLoading && !embedded && !popout && slotSwitchTarget !== activeSlot && (
      <WhereYouLeftOffRow key={activeSlot} slot={activeSlot} busy={slotRunning || !!currentSlot?.preparing} />
    )}
    {activeSlot && !slotLoading && !embedded && !popout && slotSwitchTarget !== activeSlot && (
      <div className="px-4 mx-auto w-full" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
        <SessionPulseSurveyCard
          // Remount on session switch: without this, React reuses
          // the same component instance across sessions, so an
          // in-progress rating/feedback/email from session A would
          // still be sitting in state when the user switches to
          // session B and hits Submit — attributing A's answers to
          // B's sessionId prop, which had already updated.
          //
          // Gated on !slotLoading: the card captures its baseline
          // turn count on FIRST MOUNT (see the component's own
          // comment), so mounting before history finishes loading
          // would baseline at 0 and then count every loaded
          // historical turn as "live" once the fetch resolves —
          // reintroducing the exact reopened-session bug the
          // baseline exists to prevent, just via a race instead of
          // a missing check.
          key={activeSlot}
          sessionId={activeSlot}
          kiroCrewVersion={kiroCrewVersion}
          turnCount={completedTurnCount}
          slotOrigin={currentSlot?.origin}
          onLayoutChange={handleSurveyLayoutChange}
        />
      </div>
    )}
    {/* Tail spacer, in px rather than vh. It plus the scroller's own
        bottom padding is the clearance between the last line of the
        transcript and the top of the floating composer dock, so
        expressing it in `vh` made that clearance viewport-dependent: at
        2vh + 8px it cleared by 1px at 844px tall and cut INTO the last
        line on anything shorter (−1px at 740, −2px at 700, −5px at 560),
        which is the sliced-glyph hairline reported from a phone and the
        reason it looked mobile-only. */}
    <div style={{ height: TRANSCRIPT_TAIL_SPACER_PX }} />
  </>

  return (
    <RunInTerminalOriginSlot.Provider value={activeSlot}>
    <ChatProjectDirCtx.Provider value={projectDir}>
    <ChatRunsHereCtx.Provider value={chatRunsHere}>
      {isWelcomeState ? (
        <motion.div
          key="welcome-hero"
          // `position`, not a full `layout`: the box now changes SIZE on
          // every dock resize (`marginBottom: dockH` below), and a full
          // layout animation would scale the greeting and cards through
          // each change -- the 0 -> dockH first measurement included --
          // instead of moving them. Position still animates.
          layout="position"
          // `isolate`: the hero is its own stacking context. WelcomeView
          // layers its cards with z-indexes of its own (a hovered card
          // grows over the next row at z-10, the Refresh link sits above
          // that at z-20). The dock root deliberately has no z-index, and
          // the composer inside it is z-10, so without a context here those
          // values compared against the composer's and the Refresh link
          // painted ON TOP of the input box. Inside its own context the
          // hero's z-indexes order only the cards against each other.
          // `safe center`: when the welcome column is taller than this
          // box (a phone, a short window), plain centring pushes its top
          // out of scroll reach; safe centring falls back to the start.
          className="isolate flex-1 flex flex-col items-center [justify-content:safe_center] gap-6 px-8 min-h-0 overflow-y-auto"
          // The hero's BOX ends above the dock (a margin, not padding
          // under it): the cards and the Refresh link are controls with
          // labels, and a label blurred under the glass reads as a glitch
          // and a tap there is ambiguous (maintainer ruling on #15820). A
          // column taller than the box scrolls inside it, never under the
          // dock; the memory-mode chip is part of the dock and so sits
          // below the box too. Top-down: the dock floats over the top of the
          // column at `dockTop`, so the box STARTS below it by the same
          // measurement instead.
          style={topDown ? { marginTop: dockTop + dockH } : { marginBottom: dockH }}
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.18 }}
        >
          {/* Not a persistent element changing form: the user's own click
              on the Crew Mode chip (which stays put) asks for a different
              page, and CrewModeWelcome fades and pops in on its own. */}
          {/* A card goes out as its own text alone: an isolated send, so nothing
              staged in the message box rides along, marked as text the person
              did not type. */}
          {crewModeOn ? <CrewModeWelcome chatKey={activeSlot ?? undefined} onOpenTaskBoard={openTaskBoard} /> : <WelcomeView setInput={setInput} onSend={sendCard && (text => sendCard(text, undefined, undefined, true, false, undefined, undefined, [], 'software', true))} agentWelcome={currentSlot?.welcome_message} chatKey={activeSlot ?? undefined} moreOpenIn={moreIdeasOpenIn} setMoreOpenIn={setMoreIdeasOpenIn} />}
        </motion.div>
      ) : (
      <>
      {/* Speaks the turn an Alt+↑ / Alt+↓ step landed on. */}
      <span className="sr-only" aria-live="polite" aria-atomic="true">{turnStepAnnouncement}</span>
      <TurnNavigationMinimap
        // Rail top = transcript top: newest first in the top-down layout,
        // which the rail is told so it still numbers turns from the oldest.
        items={minimapSections ?? chatNav.sections}
        newestFirst={topDown && minimapSections !== undefined}
        scrollerRef={scrollerRef}
        onNavigate={navigateToTurn}
        // The rail maps loaded turns only; while the server holds older
        // rows its labels say "of N loaded" (#8221's disclosure).
        windowed={slotHasMore && cursorIsForActiveSlot}
        side={chatConfig.minimapSide}
      />
      <TranscriptScrollShell
        // The 64px spacer clears the inline title row; with the row in
        // the shell's bar (phone) the transcript starts at the top of the
        // column and the spacer would be a blank band under the bar. A worker
        // breadcrumb still overlays the column there, so it keeps the spacer.
        // In the top-down layout the scroller's top padding pays that band.
        // The page places live chrome before the newest row and the earlier
        // bar after the oldest row.
        headerSpacer={(!titleInTopbar || workerBreadcrumb) && !topDown}
        liveEdgeAtTop={topDown}
        scrollerRef={scrollerRef}
        onScrollerElement={bindScroller}
        onScroll={onScrollPin}
        virt={virt}
        announcement={announcement}
        // The strip of the scroller the floating dock covers, plus
        // DOCK_CLEARANCE_PX, alongside TRANSCRIPT_TAIL_SPACER_PX. Unlike
        // the tail spacer this one also applies to a transcript short
        // enough not to scroll, so both are needed for the last line to
        // clear the dock in every state.
        // `visibility` is not one of the properties the shell claims, so
        // adding it here is inside its documented contract. Hiding rather
        // than unmounting keeps the scroller's geometry and the height
        // cache intact -- the restore needs to WRITE scrollTop while this
        // is up, which a display:none element cannot do.
        // Top-down: the dock floats over the scroller's TOP edge, so the
        // same strip (plus the title band it sits under) is top padding,
        // and the bottom keeps only the clearance. Scroll padding matches it,
        // so a native centred `scrollIntoView` (TurnBlock) lands below the dock.
        scrollerStyle={topDown
          ? { paddingTop: dockTop + dockH + DOCK_CLEARANCE_PX, paddingBottom: DOCK_CLEARANCE_PX, scrollPaddingTop: dockTop + dockH + DOCK_CLEARANCE_PX, scrollPaddingBottom: DOCK_CLEARANCE_PX, ...(virt.restoreGate ? { visibility: 'hidden' as const } : null) }
          : { paddingBottom: dockH + DOCK_CLEARANCE_PX, ...(virt.restoreGate ? { visibility: 'hidden' as const } : null) }}
        aboveRows={topDown ? liveSlot : historySlot}
        belowRows={topDown ? historySlot : liveSlot}
      >
        {/* Message items — only the mounted window renders; everything
            else is represented by the top/bottom spacers. */}
        {visibleDisplayItems.map((vi) => {
          if (!vi.mounted) return null
          const item = vi.data
          const displayIdx = vi.index
          // A hidden invisible-only assistant row grouped as a loose
          // single (short quiet-cycle batches never wrap into a turn)
          // draws nothing in renderMessage; skip its measured py-1
          // wrapper too, or each quiet cycle leaves an empty spacer row. One that a
          // sub-agent was started from keeps its row, with no padding, for that card.
          const live = turnLive(item)
          const hiddenReply = item.kind === 'single' && isHiddenInvisibleAssistantRow(item.msg)
          if (hiddenReply && !live?.runs.length) return null
          // `data-image-turn` on both wrappers below: the image viewer pages a
          // turn's markdown images and file cards as one set (dispatchLightbox).
          if (item.kind === 'turn') {
            return <div key={vi.key} ref={virt.measureRef(vi.index)} data-display-index={displayIdx} data-image-turn=""><TurnBlock turn={item} renderItem={renderTurnItem} collapseAll={chatConfig.collapseAllSteps} appToolCallIds={appToolCallIds} disclosure={turnDisclosure[vi.key]} disclosureKey={vi.key} onDisclosureChange={setTurnDisclosureFor} mayBeLive={turnRowMayBeLive} browserLiveSessionKey={activeSlot ?? undefined} live={turnLive(item)} /></div>
          }
          // This row's bubble is the one the pinned banner is standing in for
          // (identity rule below): hide the row and mark it for index.css. The
          // marker reads `folding` while the hook reports the row's re-shown
          // action strip still UNCOVERED — some of it below the card's resting
          // bottom, on screen. That is the whole fold and the strip's own
          // height of scroll after it: the card rests at its clamp while the
          // strip, hanging under the bubble, is still sliding under it, so a
          // marker keyed on the fold alone dropped the strip out from under
          // the pointer for that last stretch. It reads `strip` instead while the
          // row's pinned mark, above the strip, is already under the card: the
          // strip shows and the mark stays hidden. Once the strip is under the card
          // or behind the header the marker is empty and the strip hides with
          // its row again, or Tab would stop on controls nobody can see.
          // A prompt older than the list (PROMPT_ABOVE_IDX) has no row to stand in for.
          const pinnedStandin = !!(pinned && pinned.idx !== PROMPT_ABOVE_IDX && (pinned.ts != null
            ? (item.kind === 'single' && item.msg.ts === pinned.ts)
            : pinned.idx === displayIdx))
          return <div key={vi.key} ref={virt.measureRef(vi.index)} data-display-index={displayIdx} data-image-turn="" className={`px-4 mx-auto w-full ${hiddenReply ? '' : 'py-1'} empty:hidden`} data-pinned-standin={pinnedStandin ? (pinned?.stripUncovered ? (pinned?.markCovered ? 'strip' : 'folding') : '') : undefined} style={{
            maxWidth: 'var(--mc-content-width, 900px)',
            // The pinned banner is styled as this row's own bubble and sits
            // at the exact position and width the bubble had when its top
            // edge reached the fold, so leaving both visible is what betrays
            // them as two containers. Hide the real one (visibility, NOT
            // display — the virtualizer must keep measuring its height or
            // the transcript would reflow under the reader) and the bubble
            // appears to simply stop travelling and stick. The row hides the
            // moment its top crosses the fold (the top-edge hand-off), and
            // the card then folds down the BUBBLE's remaining height, so the
            // row's action strip beneath the bubble is never behind the card
            // — `data-pinned-standin` lets index.css re-show that strip
            // (visibility is inherited, so a `visible` descendant of a hidden
            // row is drawn and clickable). Without it a prompt taller than
            // the viewport never shows its copy / copy-link / pin row at all:
            // its bottom is only on screen once its top is above the fold.
            //
            // Match by message IDENTITY (ts), not display index. `pinned.idx`
            // is computed in a scroll rAF against `displayItemsRef`, which is
            // refreshed in a layout effect — but a streaming append or a turn
            // regroup can still shift the list between that read and this
            // render, leaving `pinned.idx` pointing one row off. When it did,
            // the WRONG row was hidden and the real pinned bubble painted
            // alongside the banner — the "two stacked boxes" bug. The ts is
            // stable across any index shift, so it hides the right row every
            // frame; fall back to the index only for a message with no ts.
            visibility: pinnedStandin ? 'hidden' : undefined,
          }}>{item.kind === 'group' ? (() => {
          const unresolvedGroupPerms = item.msgs.filter(m => m.role === 'permission' && !m.meta?.resolved)
          if (item.msgs.every(m => m.role === 'permission')) return null
          return (
          <CollapsibleToolGroup
            count={item.msgs.filter(m => m.role !== 'permission').length}
            disclosureKey={`ctg-${vi.key}`}
            hasPermission={false}
            isRunning={slotRunning && displayIdx === headBlockEnd}
            permissionMeta={unresolvedGroupPerms.at(-1)?.meta as Record<string, unknown> | undefined}
            pendingPermCount={unresolvedGroupPerms.length}
            onApprove={(() => {
              const meta = unresolvedGroupPerms.at(-1)?.meta as Record<string, unknown> | undefined
              return (action: string) => decideRow(meta, action)
            })()}
            onViewActivity={toggleAct}
            activityOpen={activityOpen}
          >{item.msgs.map((m, j) => <div key={msgIdentityKey(m, stableMsgKey)}>{renderMessage(item.startIdx + j, m)}</div>)}</CollapsibleToolGroup>)
        })() : renderMessage(item.idx, item.msg)}{live && <div className="-mx-4"><RowLiveCards sessionKey={activeSlot} live={live} /></div>}</div>
        })}
              
      </TranscriptScrollShell>
      </>
      )}
      {/* Restore cover. A session left mid-history reopens on a transcript
          that hydrates in chunks and is only positioned once its anchored
          row lands, so the rows underneath are briefly partial and in the
          wrong place. Showing them means the reader watches the transcript
          assemble and then jump; covering that window turns it into one
          deliberate load. A session left AT the live end never raises this
          -- it is placed on the first commit, with nothing to wait for. */}
      {/* ONE placeholder for both waits. Fetching the slot used to show a
          centred spinner and restoring a reading position used to show
          bars, so two readings of the same fact -- the transcript is not
          ready -- looked like different events. A spinner also says only
          "wait", where a skeleton previews the shape that is coming. */}
      {(slotLoading || virt.restoreGate) && <ChatTranscriptSkeleton />}
    </ChatRunsHereCtx.Provider>
    </ChatProjectDirCtx.Provider>
    </RunInTerminalOriginSlot.Provider>
  )
}

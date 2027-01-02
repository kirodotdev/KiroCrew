import { forwardRef, type ComponentPropsWithoutRef, type MutableRefObject, type Dispatch, type SetStateAction, type ReactNode } from 'react'
import { offlineProps } from '../../../utils/offline'
import { usePaneOnline } from '../../../lib/offlineReading'
import { CrewWorkerBreadcrumb } from '../../../components/crew/CrewWorkerBreadcrumb'
import { Undo2, ExternalLink, Columns2, Search } from 'lucide-react'
import type { SidePanelDock } from '../../../hooks/useSidePanelDock'
import type { SplitDir } from '../../../hooks/useSessionGrid'
import type { AppDispatch } from '../../../store'
import type { ChatSlot } from '../../../types'
import type { ErrorReport } from '../../../utils/errorReport'
import type { PinnedPromptState } from '../../../utils/pinnedPrompt'
import { requestSlotReveal } from '../../../store/chatSlice'
import { ChatHeaderMenu } from '../ChatHeaderMenu'
import type { useSteerDelivery } from './turnActions'
import { SELECTION_INERT_ATTR } from '../useSelectionInertOverlays'
import ChatHeaderChips from '../../../components/ChatHeaderChips'
import { CodeChannelBadge, SlackThreadLink } from '../../../components/CodeChannelBadge'
import { PinnedPrompt } from '..'
import { pinCandidateKey } from '../usePinnedPrompt'
import SessionTitleControl from '../SessionTitleControl'
import { heldLook } from './OpeningSession'
import { EdgeFade } from '../../../app-sdk/ChatScrollChrome'
import { SidePanelGlyph } from '../../../components/SidePanelGlyph'
import Clickable from '../../../components/Clickable'
import { useLabelTip } from '../../../components/InstantTip'
import { i18nT } from '../../../i18n/t'
import { isHostedDesktopWindow } from '../../../desktopWindow/desktopWindowTarget'
import { uiLocation } from '../../../uiLocations/uiLocation'
import { crewRootOf, mateRootOf } from '../../../lib/crewMode'
import { platformShortcut } from '../../../utils/platform'
import { historySearchHint } from '../../../components/chatHistorySearch/searchShortcut'

interface ChatTitleOverlayProps {
  embedMode?: 'chat' | 'sessions'
  popout?: boolean
  activeSlot: string
  dispatch: AppDispatch
  filteredSlots: ChatSlot[]
  isMobile: boolean
  titleInTopbar: boolean
  activityOpen: boolean
  setActionError: ReturnType<typeof useSteerDelivery>['setActionError']
  showActionError: (message: string, title?: string, report?: ErrorReport) => void
  onPinCollapsedHeight: (h: number) => void
  pinCardRef: MutableRefObject<HTMLDivElement | null>
  pinExpanded: boolean
  pinFoldRef: MutableRefObject<HTMLDivElement | null>
  pinned: PinnedPromptState | null
  /** The page's older-messages spinner, drawn in the pinned card while one is shown. */
  pinnedSpinner?: ReactNode
  /** The page's older-messages spinner for a waiting jump while no pinned card is shown:
   *  in its own spot after the title, apart from the row's trailing controls. */
  headerSpinner?: ReactNode
  scrollToPinnedPrompt: (target: number) => void
  scrollTranscriptBy: (dy: number) => boolean | void
  /** Counts a gesture the pinned card forwards as the reader's own input. */
  noteReaderInput?: () => void
  setPinExpanded: Dispatch<SetStateAction<boolean>>
  activePoppedOut: boolean
  focusActivePopout: (id: string) => void
  openActivePopout: (id: string, title?: string) => void
  returnSelfToMain: () => void
  splitFeatureEnabled: boolean
  currentSlot: ChatSlot | undefined
  /** CSS variables for the session colour band; absent for an uncoloured session. */
  headerColorStyle?: Record<string, string>
  headerBand?: boolean
  effectiveMode: string | undefined
  title: string
  /** The host holds the row (`heldWhile`): its controls are drawn faint, the title is not. */
  held?: boolean
  activeIsSplitAnchor: boolean
  editingTitle: boolean
  enterSplit: (anchor: string | null, dir?: SplitDir) => void
  setEditingTitleSlot: Dispatch<SetStateAction<string | null>>
  setSidebarPinned: Dispatch<SetStateAction<boolean>>
  sidebarAutoHidden: MutableRefObject<boolean | null>
  sidebarPinned: boolean
  sidePanelDock: SidePanelDock
  splitAnchorForActive: string | null
  toggleAct: () => void
  openSidebar: () => void
  sidebarOnScreen: boolean
  sidebarOpen: boolean
  sidePanelWantsMount: boolean
  mobileNewSessionItem: { label: string; disabled: boolean; onSelect: () => void; }
  mobileSessionsToggle: JSX.Element
  onPromote: () => void
  promoting: boolean
  /** Opens this chat's history search (`useMessageSearch`). */
  onOpenSearch: () => void
}

/**
 * An icon-only header control that shows its own aria-label in an InstantTip
 * on hover or keyboard focus, at once, instead of a native title the browser
 * holds back for about a second. The tip's state lives in this component, so
 * it mounts and unmounts with the control: the pop-out and side-panel toggles
 * each go away under the pointer when pressed, and a tip held above them
 * would paint again, stale, when the control came back. `tip` replaces the
 * label in the bubble when it says more (Search names its shortcut).
 */
// Forwards its ref so a `uiLocation` marker spread on it registers the real
// control, as it did when the call sites rendered `Clickable` directly.
const TipClickable = forwardRef<HTMLDivElement, ComponentPropsWithoutRef<typeof Clickable> & { 'aria-label': string; tip?: string }>(
  function TipClickable({ children, tip: tipText, ...props }, ref) {
    const tip = useLabelTip(tipText ?? props['aria-label'])
    return (
      <Clickable ref={ref} {...props} {...tip.handlers}>
        {children}
        {tip.bubble}
      </Clickable>
    )
  },
)

/**
 * The session title row over the transcript (header menu, title, pop-out, side panel and split controls, the header fade), the pinned-prompt fold sentinel, and the pinned prompt.
 */
export default function ChatTitleOverlay({
  embedMode, popout, activeSlot, dispatch, filteredSlots, isMobile, titleInTopbar, activityOpen, setActionError, showActionError, onPinCollapsedHeight, pinCardRef, pinExpanded, pinFoldRef, pinned, pinnedSpinner, headerSpinner,
  scrollToPinnedPrompt, scrollTranscriptBy, noteReaderInput, setPinExpanded, activePoppedOut, focusActivePopout, openActivePopout, returnSelfToMain, splitFeatureEnabled, currentSlot, headerColorStyle, headerBand = true, effectiveMode, title, held = false,
  activeIsSplitAnchor, editingTitle, enterSplit, setEditingTitleSlot, setSidebarPinned, sidebarAutoHidden, sidebarPinned, sidePanelDock, splitAnchorForActive, toggleAct, openSidebar, sidebarOnScreen,
  sidebarOpen, sidePanelWantsMount, mobileNewSessionItem, mobileSessionsToggle, onPromote, promoting, onOpenSearch,
}: ChatTitleOverlayProps) {
  const paneOnline = usePaneOnline()
  const currentCrewRoot = crewRootOf(currentSlot)
  // A crewmate's session, which its Bot's Sessions tab lists: the same
  // breadcrumb, back to the mate.
  const currentMateRoot = currentCrewRoot ? '' : mateRootOf(currentSlot)
  const breadcrumbRoot = currentCrewRoot || currentMateRoot
  const searchHint = historySearchHint()
  // The chat's history search, the shortcut's visible way in.
  const searchButton = (
    <TipClickable
      className="flex items-center justify-center w-7 h-7 rounded-md hover:bg-bg-hover transition-colors bg-transparent border-none cursor-pointer shrink-0 text-muted hover:text-text pointer-events-auto"
      onClick={onOpenSearch}
      aria-label={i18nT('components.chatHistorySearch.open')}
      aria-keyshortcuts={searchHint.keyshortcuts}
      tip={searchHint.tip}
      data-testid="chat-header-search"
    >
      <Search size={15} />
    </TipClickable>
  )
  return (
    <>
      {/* Claude-style title row — absolute overlay, solid top fading to transparent.
          Inset on the right by the 6px scrollbar width (see ::-webkit-scrollbar
          in index.css) so the overlay never paints over the scroller's scrollbar
          track — otherwise the thumb is hidden/un-grabbable when scrolled to top. */}
      {/* z-[45] at rest keeps this row BELOW the mobile drawer scrim
          (z-[46]) so an open sessions drawer dims it. While it hosts the
          rename editor it lifts to z-[47], above the composer status bars
          (z-[46]): those are flex-flow chrome, not overlays, and they rise
          into this band once the transcript scroller collapses to zero —
          what a phone keyboard does — where they painted over the caret.
          Scoping the lift to the edit is safe because opening the drawer
          blurs the input, which commits and closes the editor. */}
      {/* `data-transcript-top-overlay`: what the transcript scrolls under; a card
          that must keep its header visible measures it (browserLiveClearance). */}
      <div className={`absolute top-0 left-0 right-1.5 ${editingTitle ? 'z-[47]' : 'z-[45]'} pointer-events-none`} style={{ WebkitAppRegion: 'no-drag' } as React.CSSProperties} {...{ [SELECTION_INERT_ATTR]: '' }} data-transcript-top-overlay="">
        {/* The row's left padding GLIDES between its open (20px) and
            collapsed (60px, clearing the stationary toggle + divider)
            values on the same 320ms curve as the panel — an instant
            class flip here reads as the title jumping sideways at the
            start of the slide. */}
        {/* Phone: the shell's single bar hosts this row (the portal above),
            so the inline copy stands down. The fold sentinel, the pinned
            prompt and the header fade stay: they belong to the transcript
            column, not to the bar. */}
        {/* A Crew Mode worker in the main pane: the breadcrumb replaces the title
            row on every width (on a phone it sits under the shell bar), so whose
            worker this is and the way back are always on screen. */}
        {breadcrumbRoot && currentSlot && (
          <div className={`relative pr-rail-offset-4 ${!isMobile && embedMode !== 'chat' && filteredSlots.length > 0 && !sidebarOpen ? 'pl-[60px]' : 'pl-rail-offset-4'} pt-[9px] pb-2 flex items-center bg-bg border-b border-border`} data-testid="crew-worker-header">
            {/* Keyed by member: a reopen-failed notice belongs to the member it was about. */}
            <CrewWorkerBreadcrumb key={currentSlot.key} root={breadcrumbRoot} worker={currentSlot} mate={!!currentMateRoot}
              // The session menu (Reload session among its rows): no sidebar row lists a Crew
              // Mode worker, so this is the one place its menu opens. It sits after the
              // worker's name, so it reads as the worker's menu. A phone has it in the top bar.
              menu={!titleInTopbar && activeSlot ? (
                <span className="flex shrink-0 items-center rounded-md px-0.5 pointer-events-auto" data-testid="crew-worker-menu">
                  <ChatHeaderMenu
                    activeSlot={activeSlot}
                    arrowClass={heldLook(held)}
                    agent={currentSlot.agent}
                    mode={effectiveMode}
                    sidebarOnScreen={sidebarOnScreen}
                    memoryMode={currentSlot.memory_mode}
                    onPromote={onPromote}
                    promoting={promoting}
                  />
                </span>
              ) : undefined} />
            {/* A phone has Search in the shell bar's ⋯ menu (MobileTopBar). */}
            {!isMobile && <span className="ml-1.5 flex shrink-0">{searchButton}</span>}
            {/* The panel's open control, which the title row carries and the
                breadcrumb replaces: with the panel closed, one click brings the
                Workers list back beside the worker. */}
            {(!embedMode || popout) && !activityOpen && (
              <Clickable
                className="ml-1.5 flex items-center justify-center w-11 h-11 md:w-7 md:h-7 rounded-md transition-colors bg-transparent border-none shrink-0 pointer-events-auto text-muted hover:text-text hover:bg-bg-hover cursor-pointer"
                onClick={toggleAct}
                aria-label={i18nT('pages.chatPage.open_activity_panel')}
                data-testid="crew-worker-open-panel"
              >
                <SidePanelGlyph size={15} />
              </Clickable>
            )}
            {/* At the row's far end, set apart from Search and the panel opener
                by the free space, so nothing before it moves when it appears. */}
            {headerSpinner && <span className="ml-auto flex shrink-0" data-testid="header-jump-spinner">{headerSpinner}</span>}
          </div>
        )}
        {!titleInTopbar && !breadcrumbRoot && (
        <div style={headerColorStyle} className={`@container/chathead relative pr-rail-offset-1.5 pt-[9px] pb-2 flex items-center gap-2 bg-bg pointer-events-none ${headerColorStyle && headerBand ? 'chat-header-colored' : ''} transition-[padding-left] duration-[240ms] [transition-timing-function:cubic-bezier(.32,.72,0,1)] ${!isMobile && embedMode !== 'chat' && filteredSlots.length > 0 && !sidebarOpen ? 'pl-[60px]' : isMobile ? (embedMode === 'chat' ? 'pl-rail-offset-4' : 'pl-rail-offset-3') : 'pl-5'}`}>
          {/* Divider between toggle and title — ALWAYS mounted and
              absolute (zero width, no flex-gap participation) so it can
              never change the row's layout; it rides the row (title
              side) and only fades. left-[52px] = the collapsed pane's
              view of container x 44 (button 8+28 + 8px gap). */}
          {!isMobile && embedMode !== 'chat' && filteredSlots.length > 0 && (
            <span aria-hidden="true" className={`absolute left-[52px] top-[13px] w-px h-5 bg-border transition-opacity ${sidebarOpen ? 'opacity-0 duration-100' : 'opacity-100 duration-150 delay-[90ms]'}`} />
          )}
          {embedMode !== 'chat' && isMobile && mobileSessionsToggle}
          {headerColorStyle && <span className="chat-header-dot" aria-hidden="true" />}
          <div className="group/header flex min-w-0 items-stretch gap-0.5 pointer-events-auto">
          <div className="flex items-center rounded-l-md rounded-r-[2px] px-1.5 py-0.5 group-hover/header:bg-bg-hover transition-colors">
          <ChatHeaderMenu
            activeSlot={activeSlot}
            arrowClass={heldLook(held)}
            agent={currentSlot?.agent}
            onReveal={activeSlot && embedMode !== 'chat' ? () => {
              // The request rides the store, not a window event: with the
              // drawer collapsed ChatSidebar is unmounted, so an event
              // dispatched here (before the mount that setSidebarPinned
              // schedules commits) had no listener and was dropped —
              // the store entry survives until the sidebar consumes it
              // (#912). Mobile drives its own drawer state. Embed-chat
              // never mounts a sidebar, so the item is not offered there:
              // a stored request would outlive the view and fire on
              // whichever sidebar mounts next.
              sidebarAutoHidden.current = null
              if (isMobile) openSidebar()
              else if (!sidebarPinned) setSidebarPinned(true)
              dispatch(requestSlotReveal(activeSlot))
            } : undefined}
            onRename={activeSlot ? () => setEditingTitleSlot(activeSlot) : undefined}
            mode={effectiveMode}
            sidebarOnScreen={sidebarOnScreen}
            memoryMode={currentSlot?.memory_mode}
            onPromote={onPromote}
            promoting={promoting}
            newSessionHere={embedMode !== 'chat' && isMobile ? mobileNewSessionItem : undefined}
            onSplitDown={!embedMode && splitFeatureEnabled && activeSlot && !(splitAnchorForActive && !activeIsSplitAnchor) ? () => enterSplit(activeSlot, 'down') : undefined}
            // The trailing group already holds its peers (pop-out, panel
            // opener, split view), so Search is this menu's first row. A
            // phone has it in the shell bar's ⋯ menu (MobileTopBar).
            onOpenSearch={!isMobile ? onOpenSearch : undefined}
          />
          </div>
          {/* Shared with every split-view pane header (#9727). The editor
              flag stays here, pinned to the slot it opened on. */}
          {activeSlot && (
            <SessionTitleControl
              slotKey={activeSlot}
              title={title}
              editing={editingTitle}
              onEditingChange={open => setEditingTitleSlot(open ? activeSlot : null)}
              onError={showActionError}
              onAttempt={() => setActionError(null)}
            />
          )}
          </div>
        <ChatHeaderChips slotKey={activeSlot} />
        {/* The session's Slack link sits right before Pop out (Return in a
            pop-out window), the other link-out: its box grows into the free
            space and shrinks like the title, so a short row truncates the
            chip, never the controls. Empty, it is hidden and the controls'
            ml-auto takes the space. */}
        <div className="flex min-w-0 grow items-center justify-end empty:hidden">
          {/* A waiting jump's spinner with no pinned card to sit in: its own
              spot after the title, set apart from the trailing controls by the
              row's free space, so neither the title nor those controls move. */}
          {headerSpinner && <span className="mr-auto flex shrink-0" data-testid="header-jump-spinner">{headerSpinner}</span>}
          {currentSlot?.code_channel && <CodeChannelBadge info={currentSlot.code_channel} variant="header" />}
          <SlackThreadLink slot={currentSlot} />
        </div>
        {/* Trailing controls grouped under a single ml-auto so multiple
            right-aligned items don't each absorb free space (two ml-auto
            siblings split the gap, parking the split icon mid-header). */}
        {/* focus-caption-reserve: this group owns the window's top-trailing
            corner — where Windows and frameless Linux paint their caption
            controls — whenever the side panel is not holding that edge, i.e.
            while it is closed (the state that renders the reopen toggle
            below) or docked at the bottom. Right-docked and showing, the
            panel is at that edge instead and carries the reserve itself, so
            reserving here too would indent these controls for nothing. */}
        <div className={`ml-auto flex shrink-0 items-center gap-1.5 pointer-events-none ${heldLook(held)}${!sidePanelWantsMount || sidePanelDock === 'bottom' ? ' focus-caption-reserve' : ''}`}>
        {/* Pop-out control, promoted to the title bar (menu items remain for
            sidebar parity). Mirrors the split-view pattern to its left: a
            dimmed icon to act, an accent chip when the state is active.
            Inside the popout window itself the same spot carries Return. */}
        {popout ? (
          <Clickable className="flex items-center gap-1 text-muted hover:text-text transition-colors cursor-pointer pointer-events-auto text-[11px] font-medium px-1.5 py-0.5 rounded hover:bg-bg-hover" onClick={returnSelfToMain} title={i18nT('pages.chatPage.return_this_session_to_the_main_window')} aria-label={i18nT('pages.chatPage.return_to_main_window')}>
            <Undo2 size={13} /> {i18nT('pages.chatPage.return')}
          </Clickable>
        ) : !embedMode && activeSlot && (activePoppedOut ? (
          <Clickable className="flex items-center gap-1 text-accent bg-accent/10 hover:bg-accent/20 transition-colors cursor-pointer pointer-events-auto text-[11px] font-medium px-1.5 py-0.5 rounded" onClick={() => focusActivePopout(activeSlot)} title={i18nT('pages.chatPage.this_session_is_open_in_its_own_window_focus_it')} aria-label={i18nT('pages.chatPage.focus_popped_out_window')}>
            <ExternalLink size={13} /> {i18nT('pages.chatPage.popped_out')}
          </Clickable>
        ) : !isHostedDesktopWindow() && (
          <TipClickable className="flex items-center justify-center w-7 h-7 rounded-md hover:bg-bg-hover transition-colors bg-transparent border-none cursor-pointer shrink-0 text-muted hover:text-text pointer-events-auto" onClick={() => openActivePopout(activeSlot, currentSlot?.title)} aria-label={i18nT('pages.chatPage.pop_out_session_to_its_own_window')} {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.pop_out_sessions')))}>
            <ExternalLink size={15} />
          </TipClickable>
        ))}
        {/* Activity panel open toggle — relocated here from the top bar
            (item 2.4) so opening the panel no longer narrows the now
            full-width header. Shown only while the panel is closed, the
            pop-out window included; the panel's own header carries the
            close button. Never disabled:
            below the mobile breakpoint the panel opens full width, at or
            above it opens beside the chat. There is no width at which
            the button does nothing. */}
        {(!embedMode || popout) && !activityOpen && (
          <TipClickable
            className="pi-morph flex items-center justify-center w-7 h-7 rounded-md transition-colors bg-transparent border-none shrink-0 pointer-events-auto text-muted hover:text-text hover:bg-bg-hover cursor-pointer"
            onClick={toggleAct}
            aria-label={i18nT('pages.chatPage.open_activity_panel')}
            {...uiLocation('chat.side-panel-open')}
          >
            <SidePanelGlyph size={15} />
          </TipClickable>
        )}
        {!embedMode && splitFeatureEnabled && (splitAnchorForActive && !activeIsSplitAnchor ? (
          <Clickable className="flex items-center gap-1 text-accent bg-accent/10 hover:bg-accent/20 transition-colors cursor-pointer pointer-events-auto text-[11px] font-medium px-1.5 py-0.5 rounded" onClick={() => enterSplit(splitAnchorForActive)} title={i18nT('pages.chatPage.this_session_is_open_in_a_split_return_to_it')} aria-label={i18nT('pages.chatPage.return_to_split_view')}>
          <Columns2 size={13} /> {i18nT('pages.chatPage.in_split')}
        </Clickable>
        ) : (
          <Clickable className="opacity-40 hover:opacity-100 transition-opacity cursor-pointer pointer-events-auto" onClick={() => enterSplit(activeSlot)} title={i18nT('pages.chatPage.split_view_d', { shortcut: platformShortcut('Cmd+D') })} aria-label={i18nT('pages.chatPage.enter_split_view')}>
          <Columns2 size={14} />
        </Clickable>
        ))}
        </div>
        {/* Header fade — softens content passing up into the opaque title
            row, so it hangs off that row's bottom edge (anchor="below":
            as an in-flow sibling its 24px consumed layout and pushed the
            pinned card that far off the header; out of flow it overlays
            the transcript and the pinned card paints above it). */}
        <EdgeFade side="top" anchor="below" />
        </div>
        )}
        {/* Fold sentinel — zero-height, always mounted. Its top edge is the
            line the pinned prompt sticks to (see updatePinnedPrompt). */}
        <div ref={pinFoldRef} aria-hidden className="h-0" />
        {/* Anchor the phone fade at the fold so its opaque edge stays behind
            the card instead of masking the transcript below it. */}
        {titleInTopbar && (
          <div className="relative h-0">
            <EdgeFade side="top" />
          </div>
        )}
        {pinned && (
          <PinnedPrompt
            text={pinned.text}
            fullText={pinned.full}
            images={pinned.images}
            bodyBeyondPreview={pinned.bodyBeyondPreview}
            meta={pinned.meta}
            slotKey={activeSlot || undefined}
            pushUp={pinned.push}
            liveH={pinned.liveH}
            maxH={pinned.maxH}
            bannerH={pinned.bannerH}
            expanded={pinExpanded}
            onToggleExpanded={() => setPinExpanded(p => !p)}
            onJump={() => scrollToPinnedPrompt(pinned.idx)}
            cardRef={pinCardRef}
            onCollapsedHeight={onPinCollapsedHeight}
            promptKey={pinCandidateKey(pinned.idx, pinned.ts)}
            scrollTranscriptBy={scrollTranscriptBy}
            onReaderInput={noteReaderInput}
            spinner={pinnedSpinner}
          />
        )}
      </div>
    </>
  )
}

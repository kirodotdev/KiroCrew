import { type ComponentProps, type Dispatch, type MutableRefObject, type ReactNode, type SetStateAction } from 'react'
import { createPortal } from 'react-dom'
import { Columns2, ExternalLink, EyeOff, MoreHorizontal, Pin, Rows2, Search, VenetianMask } from 'lucide-react'

import { generateSlotTitle } from '../../../hooks/slotTitleGeneration'
import type { SplitDir } from '../../../hooks/useSessionGrid'
import { ConcurrencyCutDot, ConcurrencyCutLiveRegion, ConcurrencyCutMenuItem } from '../../../components/ConcurrencyCutChip'
import { ChannelBrandIcon } from '../../../components/ChannelBrandIcon'
import { CodeChannelMark, slackLinkTarget } from '../../../components/CodeChannelBadge'
import { PanelRightSolid } from '../../../components/icons/panels'
import { lazyRetry } from '../../../components/lazyRetry'
import type UpdatePill from '../../../components/UpdatePill'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem } from '../../../components/ui/dropdown-menu'
import type { useChatPopouts } from '../../../hooks/useChatPopouts'
import { i18nT } from '../../../i18n/t'
import type { AppDispatch } from '../../../store'
import { requestSlotReveal } from '../../../store/chatSlice'
import type { ChatSlot } from '../../../types'
import { errMessage } from '../../../utils/thunkError'
import { sessionDisplayTitle } from '../../../utils/sessionDisplayTitle'
import { ChatHeaderMenu } from '../ChatHeaderMenu'
import SessionTitleControl from '../SessionTitleControl'
import { heldLook, heldWhile } from './OpeningSession'
import MilestonesIndicator from '../../../components/milestones/MilestonesIndicator'
import MilestonesMenuItem from '../../../components/milestones/MilestonesMenuItem'
import { useExplorePreview } from '../../../hooks/usePreviewFlag'

// Lazy for the same reason App.tsx lazy-loads the pill: the update chunk is
// off the app-core budget, and the phone menu needs it only while an update exists.
// A chunk that fails to load stays inside the menu: this menu is the update's
// only phone home, so it says so, with Try Again, Reload page and the hand-off as
// menu items. Settings › About still checks for updates.
// Typed by hand: the pill's optional props argument infers as no props at all.
const MobileUpdateMenuItem = lazyRetry<NonNullable<ComponentProps<typeof UpdatePill>>>(() => import('../../../components/UpdatePill'), {
  layout: 'menu',
  title: () => i18nT('pages.chatPage.update_entry_load_failed'),
  scope: 'mobile-update-menu',
})

interface MobileTopBarProps {
  /** The shell's `#mobile-topbar-slot` and `#mobile-topbar-trail-slot`, or null off the phone chat route. */
  topbarSlot: HTMLElement | null
  topbarTrailSlot: HTMLElement | null
  /** The page's older-messages spinner while a jump waits with no pinned card,
   *  drawn after the title: a sign, not a third control. */
  spinner?: ReactNode
  embedMode: 'chat' | 'sessions' | undefined
  topbarSessionsToggle: ReactNode
  /** The chat the title is about: the open one, or with none open the one opening. */
  activeSlot: string | null
  splitMode: boolean
  splitFeatureEnabled: boolean
  title: string
  editingTitle: boolean
  setEditingTitleSlot: Dispatch<SetStateAction<string | null>>
  showActionError: (message: string, title?: string) => void
  setActionError: Dispatch<SetStateAction<{ title?: string; message: string; preserveOnSwitch?: boolean } | null>>
  currentSlot: ChatSlot | undefined
  /** A closed session is opening under *title*: the menus beside it, which still act on
   *  the chat being left, are held (`OpeningSession`). */
  sessionOpening: boolean
  /** Pre-expand sidebar state; a user reveal clears it (see ChatPage). */
  sidebarAutoHidden: MutableRefObject<boolean | null>
  openSidebar: () => void
  effectiveMode: string | undefined
  sidebarOnScreen: boolean
  activePoppedOut: boolean
  focusActivePopout: ReturnType<typeof useChatPopouts>['focus']
  openActivePopout: ReturnType<typeof useChatPopouts>['open']
  activityOpen: boolean
  toggleAct: () => void
  splitAnchorForActive: string | null
  activeIsSplitAnchor: boolean
  enterSplit: (anchor: string | null, dir?: SplitDir) => void
  /** The session menu's "New chat here" item (ChatPage builds it from the current folder). */
  mobileNewSessionItem: ComponentProps<typeof ChatHeaderMenu>['newSessionHere']
  onPromote: ComponentProps<typeof ChatHeaderMenu>['onPromote']
  promoting: boolean
  dispatch: AppDispatch
  /** Opens the chat's history search, a full-screen sheet on a phone. */
  onOpenSearch: () => void
  /** The Sessions list's rows (`personChatPageSlots`). */
  personSlots: ChatSlot[]
}

/**
 * The chat page's share of the phone shell's ONE top bar (narrow-viewport.md,
 * "The phone chat page has ONE top bar"): the leading cell's sessions toggle,
 * session title and menu, and the trailing overflow menu. Portaled into the
 * shell's slots; renders nothing where the shell has none.
 */
export default function MobileTopBar({
  topbarSlot,
  topbarTrailSlot,
  spinner,
  embedMode,
  topbarSessionsToggle,
  activeSlot,
  splitMode,
  splitFeatureEnabled,
  title,
  editingTitle,
  setEditingTitleSlot,
  showActionError,
  setActionError,
  currentSlot,
  sessionOpening,
  sidebarAutoHidden,
  openSidebar,
  effectiveMode,
  sidebarOnScreen,
  activePoppedOut,
  focusActivePopout,
  openActivePopout,
  activityOpen,
  toggleAct,
  splitAnchorForActive,
  activeIsSplitAnchor,
  enterSplit,
  mobileNewSessionItem,
  onPromote,
  promoting,
  dispatch,
  onOpenSearch,
  personSlots,
}: MobileTopBarProps) {
  const explore = useExplorePreview()
  const slackLink = slackLinkTarget(currentSlot)
  // A Bot's session the list leaves out, or a crew member under its listed
  // conductor, has no row to reveal; the wide header offers no menu for those.
  const listed = personSlots.some(s => s.key === activeSlot)
  return (
    <>
    {/* Phone: this page's share of the shell's single top bar. Leading cell:
        [sessions toggle][session menu chevron + session title]. The chevron
        leads the title, as in the desktop header — one control the eye reads
        as "the session, and its menu". Rendered whenever the slot exists, so
        the sessions toggle is in the bar even with no session open
        (ChatPaneChrome's fixed corner button stands down); the title half needs a
        session and is not drawn in split view, whose grid names each pane. */}
    {topbarSlot && createPortal(
      <>
        {embedMode !== 'chat' && topbarSessionsToggle}
        {activeSlot && !(splitMode && splitFeatureEnabled) && (
          <div className="group/header flex min-w-0 flex-1 items-center gap-0.5" data-testid="mobile-topbar-title" {...heldWhile(sessionOpening)}>
            {/* ONE control for title + menu: the session menu's trigger carries
                the title text, so the bar's centre holds two controls --
                the sessions toggle and this -- and the title has one tap
                target, not a rename tap beside a menu tap. Rename lives in the
                menu (`onRename`) and swaps this trigger for the shared title
                editor while it is open; the memory-mode glyphs ride the label
                so an incognito/temporary session is still marked. */}
            {editingTitle ? (
              <SessionTitleControl
                slotKey={activeSlot}
                title={title}
                editing
                onEditingChange={open => setEditingTitleSlot(open ? activeSlot : null)}
                onError={showActionError}
                onAttempt={() => setActionError(null)}
              />
            ) : (
              <ChatHeaderMenu
                activeSlot={activeSlot}
                arrowClass={heldLook(sessionOpening)}
                agent={currentSlot?.agent}
                onReveal={listed ? () => {
                  // Same as the inline row's reveal: the phone drives its own
                  // drawer, and the store carries the request (#912).
                  sidebarAutoHidden.current = null
                  openSidebar()
                  dispatch(requestSlotReveal(activeSlot))
                } : undefined}
                onRename={() => setEditingTitleSlot(activeSlot)}
                // The phone bar does not render the title row's hover-revealed
                // Auto-title button (an opacity-0 control has no touch home), so
                // the LLM rename is a menu item here, through the same shared
                // per-slot generation the sidebar row menu uses; the Undo window
                // that button offers is a hover-hold affordance and is not
                // offered from a menu -- Rename in the same menu is the way back.
                onAutoTitle={() => {
                  const run = generateSlotTitle(activeSlot, dispatch)
                  if (!run) return
                  setActionError(null)
                  run.catch(e => showActionError(errMessage(e) || i18nT('pages.chatPage.unknown_error'), i18nT('pages.chatPage.could_not_generate_title')))
                }}
                mode={effectiveMode}
                sidebarOnScreen={sidebarOnScreen}
                memoryMode={currentSlot?.memory_mode}
                onPromote={onPromote}
                promoting={promoting}
                // Pop out / focus the popped-out window live in the bar's
                // trailing ⋯ menu (below), the phone's window menu; the same
                // row in two adjacent menus read as two different actions.
                omitPopout
                newSessionHere={embedMode !== 'chat' ? mobileNewSessionItem : undefined}
                triggerLabel={
                  <>
                    {/* Same pin marker as SessionTitleControl's desktop row, so a
                        Pin or Unpin from this menu visibly takes effect on a phone. */}
                    {currentSlot?.pinned && <Pin size={12} className="lucide-inline mr-1 shrink-0 text-accent" aria-label={i18nT('pages.chatSidebar.pinned')} data-testid="session-pinned-glyph" />}
                    {currentSlot?.memory_mode === 'incognito' && <EyeOff size={13} className="lucide-inline shrink-0 text-warn" aria-label={i18nT('pages.chatPage.incognito_memory_writes_disabled')} />}
                    {currentSlot?.memory_mode === 'temporary' && <VenetianMask size={13} className="lucide-inline shrink-0 text-aim" aria-label={i18nT('pages.chatPage.temporary_no_memory_reads_or_writes')} />}
                    {/* A code channel's session is marked here too, as a glyph
                        rather than a link: the bar holds two controls and this
                        label is one of them. The ⋯ menu carries the link. */}
                    {currentSlot?.code_channel && <span className="mr-1 inline-flex"><CodeChannelMark size={12} /></span>}
                    {activeSlot ? sessionDisplayTitle({ key: activeSlot, title }) : title}
                  </>
                }
              />
            )}
            {spinner}
            {/* No InboundLinkChip here: it is a third button in a two-button
                cell, and a two-way link would make it a third trigger. Its actions are the session
                menu's "Linked surfaces" section (LinkedSurfacesSection). */}
          </div>
        )}
      </>,
      topbarSlot,
    )}
    {/* Trailing cell: the page's overflow menu, after the shell's bell — the
        second of the two controls a row may hold. It carries what the inline
        title row shows as icons: pop-out (or focus the popped-out window),
        the activity panel, and split view. Nothing here is a hard swap: the
        menu opens with DropdownMenu's own animation. */}
    {/* No session open, so no overflow menu: the trailing cell holds only the
        bell, and the milestones indicator is the second control. */}
    {explore && topbarTrailSlot && !activeSlot && !embedMode && createPortal(<MilestonesIndicator compact />, topbarTrailSlot)}
    {topbarTrailSlot && activeSlot && !embedMode && createPortal(
      <>
      {/* The inline title row, which carries the concurrency-cut chip, is not
          rendered on a phone: the cut is announced here, marked on this
          trigger, and named as the menu's first row. */}
      <ConcurrencyCutLiveRegion />
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button type="button" className={`relative mc-touch-hit w-8 h-8 rounded-md flex items-center justify-center text-text hover:text-text-strong hover:bg-bg-hover bg-transparent border-none cursor-pointer shrink-0 ${heldLook(sessionOpening)}`} aria-label={i18nT('pages.chatPage.more_actions')} title={i18nT('pages.chatPage.more_actions')} data-testid="mobile-topbar-more" {...heldWhile(sessionOpening)}>
            <MoreHorizontal size={18} />
            <ConcurrencyCutDot />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="min-w-[220px]">
          {/* A pending update leads the menu (accent row, same lifecycle label
              as the desktop pill: available → downloading N% → ready). The
              phone bar has no cell with room for the pill without making a
              three-control group, so this is its phone home. Renders nothing
              when no update exists. */}
          <MobileUpdateMenuItem variant="menu-item" />
          {/* The concurrency cut, after an update and ahead of the window
              actions: renders nothing while no cut is in force. */}
          <ConcurrencyCutMenuItem Item={DropdownMenuItem} />
          {explore && <MilestonesMenuItem Item={DropdownMenuItem} />}
          {/* The chat's history search: the bar holds two controls, so it is
              a row here, not a button of its own. */}
          <DropdownMenuItem className="[@media(hover:none)]:min-h-10" onSelect={onOpenSearch} data-testid="mobile-topbar-search">
            <span className="flex items-center gap-2"><Search size={14} className="shrink-0 text-muted" /><span>{i18nT('components.chatHistorySearch.open')}</span></span>
          </DropdownMenuItem>
          {/* The session header's Slack link (code channel or thread), which
              the phone draws no header for. */}
          {slackLink && (
            <DropdownMenuItem className="[@media(hover:none)]:min-h-10" onSelect={() => { window.open(slackLink.href, '_blank', 'noopener,noreferrer') }} data-testid="mobile-topbar-slack-link">
              <span className="flex items-center gap-2"><ChannelBrandIcon channel="slack" size={14} /><span>{slackLink.label}</span></span>
            </DropdownMenuItem>
          )}
          {activePoppedOut ? (
            <DropdownMenuItem className="[@media(hover:none)]:min-h-10" onSelect={() => focusActivePopout(activeSlot)}>
              <span className="flex items-center gap-2"><ExternalLink size={14} className="shrink-0 text-muted" /><span>{i18nT('pages.chatPage.focus_popped_out_window')}</span></span>
            </DropdownMenuItem>
          ) : (
            <DropdownMenuItem className="[@media(hover:none)]:min-h-10" onSelect={() => openActivePopout(activeSlot, currentSlot?.title)}>
              <span className="flex items-center gap-2"><ExternalLink size={14} className="shrink-0 text-muted" /><span>{i18nT('pages.chatPage.pop_out_to_window')}</span></span>
            </DropdownMenuItem>
          )}
          {!activityOpen && (
            <DropdownMenuItem className="[@media(hover:none)]:min-h-10" onSelect={toggleAct}>
              <span className="flex items-center gap-2"><PanelRightSolid size={14} className="shrink-0 text-muted" /><span>{i18nT('pages.chatPage.open_activity_panel')}</span></span>
            </DropdownMenuItem>
          )}
          {splitFeatureEnabled && (splitAnchorForActive && !activeIsSplitAnchor ? (
            <DropdownMenuItem className="[@media(hover:none)]:min-h-10" onSelect={() => enterSplit(splitAnchorForActive)}>
              <span className="flex items-center gap-2"><Columns2 size={14} className="shrink-0 text-muted" /><span>{i18nT('pages.chatPage.return_to_split_view')}</span></span>
            </DropdownMenuItem>
          ) : (
            <>
            <DropdownMenuItem className="[@media(hover:none)]:min-h-10" onSelect={() => enterSplit(activeSlot)}>
              <span className="flex items-center gap-2"><Columns2 size={14} className="shrink-0 text-muted" /><span>{i18nT('pages.chatPage.enter_split_view')}</span></span>
            </DropdownMenuItem>
            {/* Only from the single-session view: in an open grid the seed is spent,
                so this row would do nothing; the panes carry their own Split down. */}
            {!splitMode && (
              <DropdownMenuItem className="[@media(hover:none)]:min-h-10" onSelect={() => enterSplit(activeSlot, 'down')}>
                <span className="flex items-center gap-2"><Rows2 size={14} className="shrink-0 text-muted" /><span>{i18nT('components.chatPane.split_down')}</span></span>
              </DropdownMenuItem>
            )}
            </>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
      </>,
      topbarTrailSlot,
    )}
    </>
  )
}

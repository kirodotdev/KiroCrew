/**
 * The DM header that floats over the top of the thread: the folded roster's
 * switcher chip and its unread column, the back control (the roster drawer on
 * a phone), the identity pill that opens the Profile card, and the side
 * panel's opener. On a phone it moves into the shell's single top bar.
 */
import { lazy, Suspense, useLayoutEffect, useMemo, useRef } from 'react'
import { type NavigateFunction, type Location, type SetURLSearchParams } from 'react-router-dom'
import { ArrowLeft, ChevronRight, Search } from 'lucide-react'
import { PanelLeftLight, PanelLeftSolid, PanelRightSolid } from '../../components/icons/panels'
import { useTranslation } from 'react-i18next'
import { type MemberRosterRow } from '../../api/client'
import { crewDisplayName } from '../../components/AgentSelector'
import { useLabelTip } from '../../components/InstantTip'
import CrewMonitoredAvatar from '../../components/crew/CrewMonitoredAvatar'
import Glass from '../../components/Glass'
import HeaderControl from './HeaderControl'
import BotLinkedChannels from './BotLinkedChannels'
import CrewmateSwitcher, { CrewmateUnreadColumn, unreadOthers } from './CrewmateSwitcher'
import { DecisionBarSlot } from '../../decisionCards/tray/barSlot'
import { fmtList } from '../../i18n/format'
import { createPortal } from 'react-dom'
import { uiLocation } from '../../uiLocations/uiLocation'
import { historySearchHint } from '../../components/chatHistorySearch/searchShortcut'
import { type MembersPageProfileFlight, type MembersPageProfileState } from './MembersPageProfile'
import { rosterClock, type MembersPageRosterView } from './MembersPageRoster'
import { type MembersPageThreadState, type MembersPageThreadView } from './MembersPageThread'
import { type ProfileCardOpen } from './membersPageModel'
import { type MembersPageDrawers } from './useMembersPageDrawers'
import { CHAT_SLIDE } from './useChatSlide'
import { type MembersPageLayout } from './useMembersPageLayout'
import { type MembersPageNavigation } from './useMembersPageNavigation'
import { type MembersPageRosterSignals } from './useMembersPageRoster'
import { BAR_STACK_FLOOR_REM, useBarStackCap } from './useBarStackCap'
import { useBotMessagingSwitcherSlot } from './botMessaging/useBotMessaging'
import { useHostUpdateLine } from '../../components/updateLineHost'

// Lazy, as the shell loads it: the pill's code is only needed while an update shows.
const UpdatePill = lazy(() => import('../../components/UpdatePill'))

interface MembersPageThreadHeaderProps {
  layout: MembersPageLayout
  profileCard: MembersPageProfileState
  drawers: MembersPageDrawers
  rosterView: MembersPageRosterView
  thread: MembersPageThreadState
  threadView: MembersPageThreadView
  rosterSignals: MembersPageRosterSignals
  profileFlight: MembersPageProfileFlight
  navigation: MembersPageNavigation
  navigate: NavigateFunction
  location: Location
  setSearchParams: SetURLSearchParams
  profile: ProfileCardOpen | null
  active: MemberRosterRow
  /** Opens the bot chat's history search; absent while no bot chat is mounted. */
  onOpenSearch?: () => void
}

/** The side panel's opener. Icon-only, like the chat page's side-panel toggle,
 *  so it shows its aria-label in an InstantTip on hover or keyboard focus, at
 *  once, instead of a native title the browser holds back for about a second.
 *  Its own component so the tip's state mounts and unmounts with the button:
 *  a click that docks the panel removes the opener under the pointer, and a
 *  tip held by the header would paint again, stale, when the opener returns. */
function PanelOpener({ inBar, pressed, onToggle }: { inBar: boolean; pressed: boolean; onToggle: () => void }) {
  const { t } = useTranslation()
  const tip = useLabelTip(t('pages.membersPage.panel_toggle'))
  return (
    <HeaderControl
      inBar={inBar}
      chipClassName="glass-hover flex items-center justify-center w-8 h-8 rounded-full shrink-0 text-text cursor-pointer"
      barClassName="mc-touch-hit p-2 rounded-md shrink-0 text-text hover:text-text-strong hover:bg-bg-hover cursor-pointer bg-transparent border-none"
      onClick={onToggle}
      aria-pressed={pressed}
      aria-controls="member-side-panel"
      aria-label={t('pages.membersPage.panel_toggle')}
      data-testid="member-panel-toggle"
      {...uiLocation('members.details')}
      {...tip.handlers}
    >
      <PanelRightSolid size={inBar ? 18 : 15} />
      {tip.bubble}
    </HeaderControl>
  )
}

/** The chat's history search, the shortcut's visible way in. Its tip names
 *  the shortcut; its own component for the same reason as `PanelOpener`. */
function SearchOpener({ inBar, onOpen }: { inBar: boolean; onOpen: () => void }) {
  const { t } = useTranslation()
  const hint = historySearchHint()
  const tip = useLabelTip(hint.tip)
  return (
    <HeaderControl
      inBar={inBar}
      chipClassName="glass-hover flex items-center justify-center w-8 h-8 rounded-full shrink-0 text-text cursor-pointer"
      barClassName="mc-touch-hit p-2 rounded-md shrink-0 text-text hover:text-text-strong hover:bg-bg-hover cursor-pointer bg-transparent border-none"
      onClick={onOpen}
      aria-label={t('components.chatHistorySearch.open')}
      aria-keyshortcuts={hint.keyshortcuts}
      data-testid="member-header-search"
      {...tip.handlers}
    >
      <Search size={inBar ? 18 : 15} />
      {tip.bubble}
    </HeaderControl>
  )
}

/** The thread header, portaled into the shell's top bar while the page has one there. */
export function MembersPageThreadHeader({
  layout, profileCard, drawers, rosterView, thread, threadView, rosterSignals, profileFlight, navigation,
  navigate, location, setSearchParams, profile, active, onOpenSearch,
}: MembersPageThreadHeaderProps) {
  const { t } = useTranslation()
  const { rosterPinned, rosterFloat, pinMoves, roster, setRosterPin, panelVisible, showOpener, isMobile } = layout
  const { pillFaceRef, openProfile, schedGuardRef, schedAtStakeRef, requestCloseProfile, togglePanel } = profileCard
  const { rosterDrawerOpen, rosterDrawerMounted, openRosterDrawer, rosterDrawerAvailable, sidePanelPhase } = drawers
  const { isRunning, orderedMembers } = rosterView
  const { activeSlot, confirmedSlot, entranceFaceHidden } = thread
  const {
    threadHeaderRef, topbarSlot, headerInBar, pillActivity,
    updateLineRef, updateLineTop,
  } = threadView
  const { automationOf, isLoopOn, signalsOf } = rosterSignals
  // bot messaging (dev builds only): a channel covering the thread hosts the
  // folded switcher in its own header, so it stays reachable there.
  const channelSwitcherSlot = useBotMessagingSwitcherSlot()
  const switcherHost = rosterPinned && !isMobile ? null : channelSwitcherSlot
  const { focusAfterPick, setFocusAfterPick, chipRef } = rosterFloat
  useLayoutEffect(() => {
    if (!focusAfterPick || !chipRef.current?.isConnected || (focusAfterPick === 'channel') !== !!switcherHost) return
    chipRef.current.focus()
    setFocusAfterPick(null)
  }, [focusAfterPick, setFocusAfterPick, chipRef, switcherHost])
  const { faceFlight } = profileFlight
  const { openMember } = navigation
  const othersUnread = useMemo(
    () => unreadOthers(orderedMembers, active.name, signalsOf).length > 0,
    [orderedMembers, active.name, signalsOf],
  )
  const showUnreadDot = rosterDrawerAvailable && othersUnread
  // A page overlay that opens under the shell bar is on screen (phone).
  const overlayUnderBar = !!profile || panelVisible || sidePanelPhase !== 'closed' || rosterDrawerMounted
  // The phone stack is stepped out: painted at zero opacity and with its face
  // and chip no longer catching taps, but still focusable and in the
  // accessibility tree, so a keyboard user who opened Profile from it keeps
  // focus on it and can press it again to close the card.
  const stackStepsOut = headerInBar && overlayUnderBar
  const stackHit = stackStepsOut ? 'pointer-events-none' : 'pointer-events-auto'
  // In the bar, the update shows as a line under the stack, not as the shell's pill.
  useHostUpdateLine(headerInBar)
  // In the shell bar the stack is capped by what the two side groups leave
  // either side of the viewport's centre, measured (see `useBarStackCap`).
  const barHeaderRef = useRef<HTMLElement>(null)
  const leadCellRef = useRef<HTMLDivElement>(null)
  const trailCellRef = useRef<HTMLDivElement>(null)
  const stackCap = useBarStackCap(headerInBar, barHeaderRef, leadCellRef, trailCellRef)
  const switcher = (
    <CrewmateSwitcher
      members={orderedMembers}
      activeName={active.name}
      signals={signalsOf}
      // A phone has no column to pin: a channel's header hosts the chip there,
      // and a press slides the same list in as the roster drawer.
      onPress={isMobile ? openRosterDrawer : () => { rosterFloat.close(); setRosterPin(true) }}
      drawerOpen={isMobile ? rosterDrawerOpen : undefined}
      float={rosterFloat}
      faceOnStageFor={entranceFaceHidden ? active.name : ''}
    />
  )
  const threadHeader = (
    <header
      ref={headerInBar ? barHeaderRef : threadHeaderRef}
      // Phone: the row lives in the shell's one top bar (`#mobile-topbar-slot`,
      // the chat page's single-bar hand-off), so it is a plain flex row
      // there, with no fade. Off the phone the cells align to the top: the
      // identity stack is taller than the chips beside it, and centring would
      // push the switcher and the panel opener down to its middle.
      className={headerInBar
        ? 'relative grid grid-cols-[minmax(max-content,1fr)_minmax(0,auto)_minmax(max-content,1fr)] items-center gap-1.5 w-full min-w-0 h-full'
        : 'absolute top-0 inset-x-0 z-20 grid grid-cols-[1fr_minmax(0,auto)_1fr] items-start gap-2 pl-rail-offset-3 pr-rail-offset-3 py-2 pointer-events-none'}
      data-testid="member-thread-header"
      data-in-topbar={headerInBar ? '' : undefined}
    >
      {/* Fade behind the three controls: rows scrolling up into the
          band dissolve toward the page colour before they reach the
          chips, instead of printing through them; the chips sit on a
          half-faded ground and the pane's top edge stays glass. Fills
          the header's own box (`inset-0`), so it grows with the
          header and never needs a measured height of its own. */}
      {!headerInBar && <div aria-hidden className="absolute inset-0 -z-10 bg-gradient-to-b from-bg via-bg/70 to-transparent pointer-events-none" />}
      {/* In the shell bar both side cells sit above the fixed z-30 identity
          stack, so a long name chip can never take a side control's tap. The
          cells span to the middle of the bar, so there they pass input
          through and only their controls catch it, or they would cover the face. */}
      <div ref={leadCellRef} className={`flex items-center justify-start min-w-0 gap-1 [&>*]:pointer-events-auto${headerInBar ? ' relative z-40 pointer-events-none' : ''}`} data-testid="member-thread-header-lead">
        {/* The Bot list put away: one chip with the other Bots' faces. Hidden
            below md, where the drawer toggle beside it brings the list in. With
            the list pinned the chip fades out in place, on the card's clock
            (`rosterClock`), and is inert from the first frame, so the two never
            both take a press. Its `translate` cancels the chat's shift at once:
            the chip stays where the card comes out of it. Only the hide
            transitions `visibility`: on show it flips at once, or the chip would
            still be hidden on the frame focus moves to it. */}
        <div
          {...(rosterPinned ? { inert: '' } : {})}
          className={`hidden md:flex ${rosterClock(pinMoves)} motion-reduce:transition-none ${rosterPinned ? 'opacity-0 invisible transition-[opacity,visibility]' : `${rosterFloat.floating ? 'opacity-0' : 'opacity-100'} visible transition-opacity`}`}
          style={{ translate: rosterPinned ? `${-(roster.width + 8)}px` : '0px' }}
          data-testid="crewmate-switcher-slot"
        >
        {switcherHost ? createPortal(switcher, switcherHost) : switcher}
        </div>
        <HeaderControl
          inBar={headerInBar}
          chipClassName="relative md:hidden glass-hover inline-flex items-center justify-center w-8 h-8 rounded-full text-text cursor-pointer"
          // In the shell bar it is the Sessions bar's own drawer toggle, bare
          // and the same size; over the pane it stays a Glass chip.
          barClassName="relative md:hidden mc-touch-hit p-2 rounded-md text-text hover:text-text-strong hover:bg-bg-hover cursor-pointer bg-transparent border-none shrink-0"
          // Back to the roster. On a phone the roster is the drawer over
          // this chat, so the control slides it in and nothing unmounts.
          // Otherwise, when this entry was pushed from the roster on
          // this page, pop it — the browser's own Back then lands on
          // whatever preceded the roster, with no duplicate roster
          // entry. A deep link (no such state) has no roster entry
          // behind it, so drop the param in place instead.
          onClick={() => {
            if (rosterDrawerAvailable) { openRosterDrawer(); return }
            const go = () => {
              if ((location.state as { fromRoster?: boolean } | null)?.fromRoster) navigate(-1)
              else setSearchParams({}, { replace: true })
            }
            // Clearing the member param unmounts the panel subtree with the
            // Schedules form in it, so this asks like every other exit. The
            // replace branch is the one that needed it most: a replace raises no
            // `popstate`, so neither the published stake nor `NavigationBackGuard`
            // can see it, and a deep-linked crewmate on a narrow window reaches
            // it with an ordinary tap.
            if (!schedAtStakeRef.current()) { go(); return }
            void schedGuardRef.current().then((ok) => { if (ok) go() })
          }}
          aria-label={showUnreadDot
            ? fmtList([t('pages.membersPage.toggle_roster'), t('pages.membersPage.unread_message')], { type: 'unit' })
            : t('pages.membersPage.toggle_roster')}
          // A static key: the generator reads the registered label off this attribute.
          title={t('pages.membersPage.toggle_roster')}
          data-testid="member-back"
          aria-expanded={rosterDrawerAvailable ? rosterDrawerOpen : undefined}
          {...uiLocation('members.back')}
        >
          {/* On a phone this opens the roster drawer, so it wears the
              Sessions page's own drawer toggle, not a back arrow. */}
          {rosterDrawerAvailable
            ? (rosterDrawerOpen ? <PanelLeftLight size={headerInBar ? 18 : 16} /> : <PanelLeftSolid size={headerInBar ? 18 : 16} />)
            : <ArrowLeft size={16} className="lucide-inline" />}
          {showUnreadDot && (
            <span
              aria-hidden="true"
              data-testid="member-back-unread-dot"
              className="absolute top-1 right-1 w-2.5 h-2.5 rounded-full border-2 border-bg"
              style={{ background: 'var(--ok)' }}
            />
          )}
        </HeaderControl>
      </div>
      {/* The identity pill is one centred Glass chip holding the face,
          name and activity line. It opens Profile, not the editor; the
          card's pencil opens the shared CrewEditorDialog. While Profile
          owns an in-flow column the pill unmounts and the face travels to
          the card through its shared layoutId. With SidePanel open, Profile
          floats and the pill remains. The accessible name stays the
          crewmate; the tooltip describes the Profile action. */}
      {profile?.placement === 'column' ? (
        /* The card holds its own column and names the crewmate itself; the
           pill steps out and its face travels to the card's head (shared
           layoutId). An empty middle cell keeps the header's grid. */
        <span aria-hidden="true" data-testid="member-identity-pill-placeholder" />
      ) : (
      <>
      {/* In the shell bar the stack leaves the grid (it is `fixed`), so an
          empty cell holds the middle column and the trailing controls stay right. */}
      {headerInBar && <span aria-hidden="true" />}
      <button
        type="button"
        // Profile is the read surface; its pencil owns the editor door.
        // A toggle, as `aria-expanded` says: with the card already open the
        // press closes it (through the draft guard — see requestCloseProfile)
        // instead of re-opening on the default tab, which remounted the card.
        onClick={() => { if (profile) requestCloseProfile(); else openProfile() }}
        // The identity stack (#39321): a face on top, resting on the name
        // chip's top edge. In the 42px shell bar it is centred on the
        // viewport and hangs below the bar; the transcript's inset clears it.
        // The bar's stacking context (the shell header, z-45) paints it over
        // every page overlay that opens under the bar, so the whole stack
        // steps out while one is on screen: the floating Profile card (its
        // face is hidden for the card), the side panel sheet (open or mid
        // slide), and the roster drawer (open or mid slide). It steps out with
        // `opacity-0`, not `invisible`: visibility:hidden would drop focus to
        // <body> when Enter opens Profile (the card leaves focus where it is),
        // and the toggle would be unreachable from the keyboard.
        // Fixed and z-30, the button's box sits over the bar's side controls
        // wherever it is wider than its face, so there it is capped to the
        // middle of the viewport clear of the side groups' touch targets
        // (`stackCap`, measured: a remote crew's switcher widens the lead, the
        // search and panel openers make the trail; `truncate` shortens the name
        // and activity line), never below the chip's 7rem floor, and passes
        // input through: only the face and the chip catch a tap. The class cap
        // holds only until the first measurement.
        className={`group flex flex-col items-center min-w-0 justify-self-center cursor-pointer focus-ring bg-transparent border-none p-0 rounded-2xl ${headerInBar ? `fixed left-1/2 -translate-x-1/2 top-1 z-30 max-w-[calc(100vw-12rem)] pointer-events-none ${stackStepsOut ? 'opacity-0' : ''}` : 'relative max-w-full pointer-events-auto'}`}
        style={headerInBar && stackCap !== null ? { maxWidth: `max(${BAR_STACK_FLOOR_REM}rem, ${stackCap}px)` } : undefined}
        title={t('pages.membersPage.profile_card')}
        aria-expanded={!!profile}
        data-testid="member-identity-pill"
        {...CHAT_SLIDE}
        // In the shell bar the stack is what the transcript's inset measures.
        {...uiLocation('members.edit', headerInBar ? threadHeaderRef : undefined)}
      >
        {/* The same reactive CrewStateAvatar as before — a plain face,
            no scrim, no badge (issue #9425). */}
        {/* When the card docks and the pill steps out, the face flies to
            the card's head as `CrewFaceFlight`'s copy, above everything;
            this one holds its place unpainted while a flight is up. */}
        {/* And while the first Mate is centre stage (#23207), the slot waits
            empty, reserved width and all, for the face to fly into it. */}
        <span
          ref={pillFaceRef}
          className={`relative z-10 flex shrink-0 rounded-full -mb-1 ${stackHit}`}
          style={faceFlight || (profile && profile.placement === 'floating') || entranceFaceHidden ? { visibility: 'hidden' } : undefined}
          data-testid="member-pill-face"
          data-entrance-empty={entranceFaceHidden ? '' : undefined}
        >
          <CrewMonitoredAvatar
            seed={active.name}
            avatar={active.avatar}
            slotKey={activeSlot || active.slot_key}
            running={!!isRunning(active)}
            automation={automationOf(active)}
            // The same reading as the pill's "On watch" word and the roster
            // row's ring: a monitor on the slot OR the heartbeat on.
            watch={isLoopOn(active)}
            indicatorTestId="member-pill-loop-indicator"
            // Smaller in the shell bar, which is 42px tall, so the face
            // stays inside the bar and only the name chip hangs below it.
            size={headerInBar ? 36 : 52}
            working="full"
          />
        </span>
        {/* The name and activity line stay open at rest: this chip is how
            the reader knows which crewmate the page is talking to, and a
            face alone does not say that (issue #19045). */}
        <Glass
          as="span"
          variant="chip"
          radius={headerInBar ? 11 : 13}
          // In a phone's bar the waiting decisions' pill stands under it (`TrayBarIcon`).
          data-bar-hangs=""
          className={`glass-shadow glass-hover relative flex items-center justify-center ${headerInBar ? 'min-w-[7rem] px-5 pt-1.5 pb-1' : 'min-w-[8.5rem] px-6 pt-2 pb-1.5'} max-w-full ${stackHit}`}
        >
        <div className="min-w-0 leading-tight text-center">
          {/* Title row = the crewmate's display name; the ID is not shown. */}
          <div className="min-w-0 flex items-center justify-center" data-testid="member-title-row">
            <div
              className={`${headerInBar ? 'text-[12.5px]' : 'text-[13.5px]'} font-semibold truncate max-w-[24rem]`}
              data-testid="member-pill-name"
            >{crewDisplayName(active)}</div>
          </div>
          {/* Activity line — what the crewmate is doing right now, text
              only (the face above already carries presence, so no dot
              here). Always rendered, so the pill keeps one height
              whether the crewmate is busy or resting: a resting line
              says how long ago the thread last moved. A busy line is
              the shared status label, clamped in `pillActivity.ts`;
              `truncate` is the belt to that cap's braces. Out of the
              button's accessible name: the name is WHO the thread is
              with, and this line changes several times a turn — the
              screen-reader copy sits outside the button, below. */}
          <div
            className="text-[11px] text-muted truncate max-w-[24rem]"
            data-testid="member-pill-activity"
            data-activity={pillActivity.kind}
            aria-hidden="true"
          >{pillActivity.label}{isLoopOn(active) ? ` · ${t('pages.membersPage.loop_on')}` : ''}</div>
        </div>
        {/* The chevron says the stack OPENS something. It sits at the chip's
            right edge, centred on the chip's height, and shows only on hover
            or keyboard focus, so at rest it is not noise beside the name. It
            is placed absolutely inside the chip's padding, so it never takes
            width from the name, which stays centred. Decorative: the tooltip
            and `aria-expanded` say it for assistive tech. */}
        <ChevronRight size={12} className={`absolute top-1/2 -translate-y-1/2 ${headerInBar ? 'right-1.5' : 'right-2'} text-muted opacity-0 transition-opacity duration-150 group-hover:opacity-100 group-focus-visible:opacity-100 motion-reduce:transition-none`} aria-hidden="true" data-testid="member-identity-pill-chevron" />
        </Glass>
      </button>
      </>
      )}
      {/* The update status, while the stack is in the shell bar: no pill fits
          beside the name chip there (#63366), so it is a line of its own
          below the stack, as wide as the bar, with its whole label. Out of
          the grid like the stack; the transcript's inset counts its height
          (`updateLineH`). It steps out with the stack while a sheet is open
          under the bar. Empty, and so hidden, with no update to show. */}
      {headerInBar && (
        <div
          ref={updateLineRef}
          data-testid="member-update-line"
          className={`fixed left-safe-offset-2 right-safe-offset-2 z-30 empty:hidden ${stackStepsOut ? 'invisible' : ''}`}
          style={{ top: updateLineTop }}
        >
          <Suspense fallback={null}>
            <UpdatePill variant="line" />
          </Suspense>
        </div>
      )}
      {/* The panel's opener. Same icon and hit-target as the chat
          page's side-panel toggle, so the two surfaces teach one
          gesture, and the dashboard's side-panel chord fires it too.
          Docked, it appears only while the panel is hidden — the open
          panel's own strip carries the close control, which is exactly
          how the chat page splits the two halves of the gesture. As an
          overlay it stays put and reads pressed while the drawer is up.
          The pin chip was removed: every member thread is pinned by
          construction (a server invariant, not a per-thread state), so
          announcing it taught the user a term for a thing that can
          never be otherwise. The member's edit entry is not a peer of
          this toggle: it is the identity pill in the middle. */}
      <div ref={trailCellRef} className={`flex items-center justify-end gap-1.5 min-w-0 [&>*]:pointer-events-auto${headerInBar ? ' relative z-40 pointer-events-none' : ''}`} data-testid="member-thread-header-trail">
        {/* The activity line for assistive tech: the same text, outside
            the button so it never joins the crewmate's name, and NOT a
            live region — a line that changes several times a turn
            would otherwise be announced on every change. It is in the
            reading order for a reader who asks. */}
        <span className="sr-only" data-testid="member-pill-activity-sr">{pillActivity.label}{isLoopOn(active) ? ` · ${t('pages.membersPage.loop_on')}` : ''}</span>
        {/* A Glass chip over the pane, like the switcher opposite
            (#18325): there a bare icon sat on scrolled text. Bare in the
            shell bar, like the bell beside it and the Sessions bar. */}
        {/* A Bot chat has no session menu, so its channel link's pause,
            unlink and connect live here, beside the opener, while it has a
            link or a channel it can connect to. Only on
            the CONFIRMED slot: these rows write, and a cached or roster key
            can name a session the thread endpoint refused. */}
        {/* Two peers at most (`max-two-buttons-per-row`): with the channel
            chip on screen, Search is the first row of its menu; without it,
            Search is a button of its own in the chip's place. */}
        {headerInBar && <DecisionBarSlot place="phone-page" covered={stackStepsOut} />}
        <BotLinkedChannels slotKey={confirmedSlot} inBar={headerInBar} onOpenSearch={onOpenSearch} searchFallback={onOpenSearch && <SearchOpener inBar={headerInBar} onOpen={onOpenSearch} />} />
        {showOpener && <PanelOpener inBar={headerInBar} pressed={panelVisible} onToggle={togglePanel} />}
      </div>
      {/* The unread column (issue #19045), hanging under the switcher
          chip. Absolutely placed at the chip's bottom edge (the header's
          py-2 plus the 42px chip), not the header's: the identity stack
          makes the header much taller than the chip, and anchoring to its
          bottom left a gap under the chip. So it adds NOTHING to the header's measured
          height: the thread's top inset stays the chip row's, and the
          conversation keeps scrolling up under the band -- and under
          these Glass pills -- the way it scrolls under the pill. Pills
          float over the text; they never push it. Same slot rule as the
          chip: desktop only, and gone (with the chip) while the roster
          column is pinned, which carries the same dots. */}
      <div
        className={`absolute left-3 top-[calc(0.5rem+42px)] hidden md:flex [&>*]:pointer-events-auto ${rosterClock(pinMoves)} motion-reduce:transition-none ${rosterPinned ? 'opacity-0 invisible transition-[opacity,visibility]' : 'opacity-100 visible transition-opacity'}`}
        {...(rosterPinned ? { inert: '' } : {})}
        style={{ translate: rosterPinned ? `${-(roster.width + 8)}px` : '0px' }}
        data-testid="crewmate-unread-column-slot"
      >
        <CrewmateUnreadColumn
          members={orderedMembers}
          activeName={active.name}
          signals={signalsOf}
          onPick={(name) => {
            const m = orderedMembers.find((row) => row.name === name)
            if (m) void openMember(m)
          }}
          onMore={rosterFloat.openHeld}
        />
      </div>
    </header>
  );
  return headerInBar && topbarSlot ? createPortal(threadHeader, topbarSlot) : threadHeader
}

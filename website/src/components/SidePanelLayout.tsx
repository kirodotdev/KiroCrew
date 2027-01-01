import React from 'react'
import { useSearchParams, useLocation, useNavigate } from 'react-router-dom'
import { ChevronRight } from 'lucide-react'
import { MoreBelowCue } from './MoreBelowCue'
import { keepRowInMenuView } from '../lib/menuRowReveal'
import { NavBackBar } from './NavBackBar'
import { useRegisterNavigationLeaveGuard, usePublishNavigationStake } from './NavigationLeaveGuard'
import { hasSubSelection, deleteSubSelection, COARSE_TOUCH_TARGET, SUBNAV_PUSH_STATE, toPathSegment, parsePathSegments } from './subNavParams'
import { useIsMobile } from '../hooks/useIsMobile'
import { useRenderedLocationIsCurrent } from '../hooks/useRenderedLocationIsCurrent'
import { useScrollEdgesY } from '../hooks/useScrollEdges'
import { useContainerWidth } from '../hooks/useContainerWidth'
import { useVisualViewport } from '../hooks/useVisualViewport'
import { useBottomTerminalOpen, useTerminalPosition } from '../hooks/useBottomTerminal'
import { useTerminalEnabled } from '../utils/terminalRegistry'
import { useTerminalPoppedOut } from '../utils/terminalPopout'
import { safeGetSessionItem, safeSetSessionItem } from '../utils/safeStorage'

import { i18nT } from '../i18n/t'
import { Glass } from './Glass'
import ResizeHandle from './ResizeHandle'
import { useColumnResize } from '../hooks/useColumnResize'
import { NAV_WIDTH_KEY, MAX_NAV_WIDTH, MIN_NAV_WIDTH, NAV_PANE_MIN_WIDTH, loadNavWidth } from './sidePanelNavWidth'
import { guideAnchor } from '../uiLocations/targetRegistry'
/** A Settings icon-tile hue. Each names a `--tile-<hue>` fill and the
 *  `--tile-<hue>-fg` ink of the glyph on it (`styles/liquid-glass.css`). */
export type SidePanelTileHue = 'gray' | 'blue' | 'teal' | 'green' | 'indigo' | 'orange' | 'pink' | 'purple' | 'red'

/** The span this styles carries `data-icon-tile`: a custom theme maps the
 *  hues onto its palette on that element only, so a `--tile-*` hue read
 *  anywhere else keeps its fixed value. */
const tileStyle = (hue: SidePanelTileHue): React.CSSProperties => ({
  background: `var(--tile-${hue})`,
  color: `var(--tile-${hue}-fg)`,
})

export interface SidePanelTab {
  key: string
  label: string
  icon: React.ReactNode
  /** Hue of a coloured rounded tile drawn behind `icon`, the way System Settings
   *  marks each section. Omitted: the bare icon in `--muted`, as every other host
   *  of this layout renders it. The tile sizes a Lucide `svg` and a masked brand
   *  glyph (`BrandGlyph`'s `span`, whose inline size it overrides) alike. */
  tile?: SidePanelTileHue
  description?: string
  /** The pane draws its own visible header (Settings > Kiro account's centered
   *  account header), so the layout's title row with `label`, `description`
   *  and a `header`-docked `headerRight` is left out. The label stays as a
   *  visually hidden heading, so a screen reader still meets the tab's title
   *  first. */
  ownHeader?: boolean
  /** Presence dot after the label (e.g. About while an update is available). */
  dot?: boolean
  /** The dot's accessible name; defaults to "update available". */
  dotLabel?: string
  /** Count pill after the label, for items waiting on the user inside this tab
   *  (e.g. Skills while generated skill candidates wait for review). Nothing
   *  renders at a count of 0. `label` names what is counted, count included,
   *  and is the pill's accessible name: a bare number beside a tab label does
   *  not say what it counts. */
  badge?: { count: number; label: string }
  /** Optional group label. Desktop nav renders an uppercase header above the
   *  first tab of each new group; tabs without a group render header-less.
   *  Mobile ignores groups (flat pill row). */
  group?: string
  /** Render a divider above this tab in the desktop nav (e.g. before About). */
  dividerBefore?: boolean
  /** Contain THIS tab's pane to the viewport instead of letting the page grow:
   *  the tab's own header stays put and the pane's `overflow-y-auto` children
   *  do the scrolling. Per-tab because a page can legitimately mix the two —
   *  long scrolling forms beside a two-column pane with its own rail — and a
   *  page-wide switch would have to break one of them. The page-level
   *  `fixedContent` prop still forces it for every tab. */
  fixedContent?: boolean
  /** THIS tab's pane hosts a SettingsSubNav, so a second-level selection param
   *  (?sub= or a legacy alias) means a deeper level is showing its own back
   *  bar and the shell's chrome must step aside. Opt-in per tab: without it,
   *  `channel`/`section` would be globally reserved words for every
   *  SidePanelLayout consumer (Developer, Capabilities, Schedule) — a page
   *  adding an unrelated ?section= param would silently lose its mobile
   *  chrome, and nothing on that page would flag it. */
  hostsSubNav?: boolean
  /** Query params holding THIS tab's own drill-in (Settings > Overview's
   *  `?view=usage`). Every rail selection drops them, like a SubNav
   *  selection, so a picked tab opens at its root. */
  drillInParams?: readonly string[]
}

interface SidePanelLayoutProps {
  title: string
  tabs: readonly SidePanelTab[]
  defaultTab?: string
  /** Stable id under which this page's last visited tab is remembered for the
   *  rest of the browser session, so navigating away and back returns to it
   *  instead of snapping to the first tab. Omit to disable remembering.
   *  Must NOT be localized — it is a storage key, not a label. */
  rememberKey?: string
  footer?: React.ReactNode
  headerRight?: React.ReactNode
  /** A drill-in pane supplies its own identity and one-level back navigation. */
  paneOwnsHeader?: boolean
  /** Where the mobile layout docks `headerRight`. 'header' (default) keeps it
   *  in the title rows of BOTH levels — right for action buttons (e.g.
   *  Capabilities' Restart), which must stay reachable inside a tab.
   *  'bottom-float' renders it ONLY on the root list, inside the iOS-26-style
   *  floating glass capsule — right for a search field whose results
   *  deep-link anywhere (Settings opts in). On desktop 'bottom-float' renders
   *  NOTHING in the header; a desktop consumer that still wants the control
   *  supplies it through `navTop` (the sidebar-top slot) instead. */
  headerRightDock?: 'header' | 'bottom-float'
  /** Desktop-only slot pinned at the TOP of the sidebar rail — under the title,
   *  above the tab list — and STAYS put while the tab list scrolls beneath it.
   *  Settings puts its search here; the mobile equivalent is the bottom-float
   *  capsule (`headerRight` + `headerRightDock="bottom-float"`). Consumers that
   *  omit it get the unchanged rail. */
  navTop?: React.ReactNode
  /** When true, content area uses overflow-hidden + flex layout for Virtuoso/fixed-height children */
  fixedContent?: boolean
  /** Opt-in path-based navigation: the active tab reads from the first path
   *  segment under this base (`${basePath}/<tab>`) and tab selection writes
   *  path URLs via navigate(), instead of the `?tab=` query param. Settings
   *  passes "/settings" (its route is a `/settings/*` splat); consumers that
   *  omit it keep the query-param behavior byte-for-byte unchanged, so
   *  Developer/Capabilities/Schedule/Webhooks are unaffected until they opt
   *  in. The root list (mobile) is the bare basePath with no segments, and
   *  the hostsSubNav chrome-yield level test switches to path DEPTH
   *  (segment[1] present) for basePath consumers — a second-level selection
   *  is a path segment there, not a `?sub=` param. Must not end in '/'. */
  basePath?: string
  children: (activeTab: string) => React.ReactNode
}

/** sessionStorage namespace for the per-page remembered tab. Session-scoped on
 *  purpose: returning to a page inside one sitting should resume where you
 *  left off, but a fresh launch should open on the page's own first tab rather
 *  than somewhere you were days ago. */
/** How the host is presenting a `headerRight` control. 'bottom-float' is the
 *  mobile root list's iOS-26-style floating bottom capsule: the control should
 *  render full-width, chrome-less (the capsule owns the border/blur), and open
 *  any dropdown UPWARD — at the bottom of the screen a downward panel is
 *  off-screen. 'nav' is the desktop sidebar-top slot (`navTop`): full-width,
 *  boxed, dropdown opening DOWNWARD within the rail. */
export const SidePanelDockContext = React.createContext<'header' | 'bottom-float' | 'nav'>('header')

/** A mounted pane's answer to "may I leave you?". `true` allows the switch,
 *  `false` keeps the pane exactly where it is. A guard that refuses so it can
 *  ask in an in-app dialog calls `proceed` once the person confirms, which
 *  finishes the leave they started. `proceed` is present for a leave this layout
 *  owns and for an app-shell leave whose asker passed a continuation (a sidebar
 *  row, the command palette); it is absent when the asker passed none (browser
 *  Back among them), and the person repeats that leave. */
export type SidePanelLeaveGuard = (proceed?: () => void) => boolean

/** Ask `guards` from index `from` on; `true` when none refuses. A refusing
 *  guard's `proceed` asks the guards after it and then runs `leave`, so a
 *  later draft still gets its own question. */
function askLeaveGuards(guards: SidePanelLeaveGuard[], from: number, leave?: () => void): boolean {
  for (let i = from; i < guards.length; i++) {
    const proceed = leave && (() => { if (askLeaveGuards(guards, i + 1, leave)) leave() })
    if (guards[i](proceed) === false) return false
  }
  return true
}

/** How a pane hands its guard to the shell. Null outside a SidePanelLayout, so
 *  the hook below is a no-op for a pane rendered standalone (tests, embedded
 *  uses) rather than a crash. */
const SidePanelLeaveGuardContext = React.createContext<
  ((guard: SidePanelLeaveGuard) => () => void) | null
>(null)

/** The layout's own ask, for a second-level list inside a pane (`SettingsSubNav`)
 *  whose selection also unmounts what the pane holds. Null outside a layout. */
const SidePanelMayLeaveContext = React.createContext<((leave: () => void) => boolean) | null>(null)

/** `mayLeavePane` of the enclosing `SidePanelLayout`, for an exit the layout does
 *  not own. Call it from an event handler only. True means no guard refused and
 *  the caller leaves now; false means a guard asked, and it runs `leave` itself
 *  once the person confirms. */
export function useMayLeaveSidePanelPane() {
  return React.useContext(SidePanelMayLeaveContext)
}

/**
 * Let the mounted pane veto a tab switch that would unmount it.
 *
 * Every consumer of this layout renders exactly one pane at a time behind
 * `{tab === '<key>' && <Tab />}`, so switching tabs UNMOUNTS the pane and takes
 * its component-local state with it. A pane holding a draft the user typed
 * cannot defend that on its own: React fires nothing before an unmount that a
 * confirm could answer, and the click that causes it belongs to this shell.
 *
 * The guard answers "may I leave", not "am I dirty", so the pane keeps both the
 * dirtiness test and the confirm copy. The question a user reads about losing a
 * draft belongs next to the draft — the shell has no idea what is in it, and a
 * shell-owned string would have to be vague enough to cover every pane.
 *
 * One registration, several askers. Inside a layout the pane registers here and
 * the layout forwards that same answer to the app shell (see
 * NavigationLeaveGuard), so an in-app route change that unmounts the layout
 * itself is covered too. A surface mounted OUTSIDE a layout has no pane to
 * forward through; if it also needs the app shell to ask (a surface that can be
 * mounted BOTH ways, like `NewCrewmateDialog` — the Crewmates page standalone
 * and the crew manager's Crews tab inside a layout), pass `alsoGuardAppShell`
 * and this hook registers with the shell itself when there is no pane context.
 * Such a surface must NOT also call `useRegisterNavigationLeaveGuard` on its
 * own, or inside a layout the shell would hold two entries resolving to the
 * same guard and `ask()` would raise that surface's confirm TWICE for one
 * navigation — the second "Cancel" vetoing a leave the user had already
 * approved. A surface that only ever lives inside a layout leaves
 * `alsoGuardAppShell` at its default and declares dirtiness HERE and nowhere
 * else.
 *
 * `atStake` is that same dirtiness as a plain value, for the one asker that
 * cannot ask: the browser's Back button arrives with no component to intercept
 * it, so `NavigationBackGuard` has to be armed BEFORE the press (see
 * `usePublishNavigationStake`). Pass the predicate the guard itself consults —
 * `useSidePanelLeaveGuard(() => !dirty() || confirm(...), dirty())` — so the two
 * cannot drift. Omitting it leaves Back unguarded for that pane, which is where
 * every pane started.
 */
export function useSidePanelLeaveGuard(guard: SidePanelLeaveGuard, atStake = false, alsoGuardAppShell = false) {
  const register = React.useContext(SidePanelLeaveGuardContext)
  // Published from the PANE, not forwarded by the layout: the stake changes on
  // the keystroke that dirties the draft, and that keystroke re-renders the pane
  // without re-rendering the layout, so a layout-side forward would publish a
  // stale answer (or never publish at all).
  usePublishNavigationStake(atStake)
  // Register a stable trampoline over a ref, not `guard` itself: the guard
  // closes over the draft, so a new closure arrives on every keystroke.
  // Registering it directly would either re-run the effect per keystroke or
  // (with an empty dep list) pin the FIRST render's closure and read an empty
  // draft forever — losing exactly the text this exists to protect.
  const latest = React.useRef(guard)
  latest.current = guard
  // The app shell, for a surface that OPTS IN (`alsoGuardAppShell`) and is
  // mounted OUTSIDE any layout. Called UNCONDITIONALLY — hook rules — and
  // answers a bare `true` unless BOTH hold: the caller opted in AND there is no
  // pane context. Inside a layout the layout already forwards `mayLeavePane`
  // into this same channel, so answering here too would put two entries in the
  // shell's set resolving to one guard and `ask()` would raise its confirm
  // TWICE for one navigation. A caller that does NOT opt in (every pane that
  // only ever lives inside a layout, and MemoryTab, which deliberately did not
  // reach the shell) keeps its prior behaviour: a no-op outside a layout.
  useRegisterNavigationLeaveGuard(resume => (alsoGuardAppShell && !register ? latest.current(resume) : true))
  React.useEffect(() => {
    if (!register) return
    return register(proceed => latest.current(proceed))
  }, [register])
}

const TAB_MEMORY_PREFIX = 'kirocrew:sidepanel-tab:'

/** A tab's count pill (see `SidePanelTab.badge`). Same pill as the main rail's
 *  expanded badge. `role="status"` carries the label as the accessible name, as
 *  the presence dot does, so the row is announced with what the number counts. */
function TabCountBadge({ badge, className = '' }: { badge?: SidePanelTab['badge']; className?: string }) {
  if (!badge || badge.count <= 0) return null
  return (
    <span
      className={`${className} shrink-0 bg-accent text-accent-fg text-[11px] font-bold px-1.5 py-[1px] rounded-full min-w-[18px] text-center leading-[14px]`}
      role="status"
      aria-label={badge.label}
      title={badge.label}
    >{badge.count}</span>
  )
}

/** The desktop tab rail: a drag-resizable column, the same `useColumnResize` +
 *  `ResizeHandle` pair the Task Runner and Webhooks rails use. One stored width
 *  for every host of this layout, so Settings and Capabilities keep the same
 *  rail. Its own component so the resize hook unmounts with the rail when the
 *  layout switches to the phone list, which ends a drag in flight and clears
 *  the body's resize cursor and selection lock. */
function ResizableNavRail({ label, layoutWidth, children }: {
  label: string
  /** The layout's measured width; null before the first measurement. */
  layoutWidth: number | null
  children: React.ReactNode
}) {
  // Leave the pane at least NAV_PANE_MIN_WIDTH. The cap never goes below the
  // rail's minimum, the old fixed 200px, so a squeezed layout leaves the pane
  // the room it always had.
  const max = layoutWidth == null
    ? MAX_NAV_WIDTH
    : Math.max(MIN_NAV_WIDTH, Math.min(MAX_NAV_WIDTH, layoutWidth - NAV_PANE_MIN_WIDTH))
  const rail = useColumnResize(NAV_WIDTH_KEY, loadNavWidth, MIN_NAV_WIDTH, max)
  return (
    <nav aria-label={label} style={{ width: rail.width }} className="relative shrink-0 border-r border-border bg-bg pt-1 pb-3 px-3 flex flex-col">
      {children}
      {/* The grip straddles the rail's right border. With no room to widen
        * the rail there is nothing to drag, so no grip; a drag in flight keeps
        * it until release, so the drag's end still clears the body styles. */}
      {(max > MIN_NAV_WIDTH || rail.dragging) && <ResizeHandle
        handleProps={rail.handleProps}
        label={i18nT('components.sidePanelLayout.resize_section_list')}
        onNudge={rail.nudge}
        value={rail.width}
        min={MIN_NAV_WIDTH}
        max={max}
        className="absolute top-0 -right-[3px] h-full z-10"
      />}
    </nav>
  )
}

export default function SidePanelLayout({ title, tabs, defaultTab, rememberKey, footer, headerRight, headerRightDock = 'header', navTop, paneOwnsHeader = false, fixedContent, basePath, children }: SidePanelLayoutProps) {
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  const navigate = useNavigate()
  const renderedLocationIsCurrent = useRenderedLocationIsCurrent()
  const isMobile = useIsMobile()
  // Measured so the resizable rail never takes the room the pane needs.
  const [attachLayoutRoot, layoutWidth] = useContainerWidth<HTMLDivElement>()
  // "More below" cue under the desktop tab list. Settings has twenty rows, so
  // on a laptop-height window the last few (Developer, About) sit
  // below the fold, and the overlay scrollbar stays hidden until hovered: the
  // list read as complete and a first-time user could not find Developer. The
  // cue says so while rows are hidden below, in its own strip outside every
  // row. `attachContent` watches the rows themselves, so a tab appearing or a
  // late font changing a row's height re-measures too.
  const [attachTabList, tabListEdges, , attachTabListContent] = useScrollEdgesY<HTMLDivElement>()
  // The cue scrolls this list when clicked.
  const tabListRef = React.useRef<HTMLDivElement | null>(null)
  const attachTabListNode = React.useCallback((node: HTMLDivElement | null) => {
    tabListRef.current = node
    attachTabList(node)
  }, [attachTabList])
  // Keyboard avoidance for the bottom-float dock. iOS Safari shrinks only the
  // VISUAL viewport when the keyboard opens (the layout viewport `fixed`
  // resolves against keeps its height — see CommandPalette.tsx), so a
  // bottom-anchored capsule would sit behind the keyboard while its upward
  // results panel is exactly what the user is trying to read. Lift it by the
  // hidden gap. 0 on desktop and whenever no keyboard is up.
  const vv = useVisualViewport()
  const keyboardInset =
    typeof window === 'undefined' ? 0 : Math.max(0, window.innerHeight - vv.offsetTop - vv.height)
  // The bottom-docked terminal is a THIRD bottom-of-viewport occupant, next to
  // the safe area and the iOS keyboard handled above. Unlike those two it can
  // fill most of a phone screen's height, so offsetting the capsule above it
  // would strand the search in the middle of the viewport; while the terminal
  // owns the bottom edge the capsule is suppressed instead, and returns the
  // moment the terminal closes or docks to the right.
  // terminalEnabled guards the persisted-open trap: the store's `open` flag
  // survives in localStorage, but App renders the panel only while the
  // terminal feature is enabled — without this term a persisted-open bottom
  // terminal under dashboard.terminal.enabled=false would suppress the only
  // mobile Settings search with nothing actually occupying the bottom edge.
  const terminalEnabled = useTerminalEnabled()
  const bottomTerminalOpen = useBottomTerminalOpen()
  const terminalPosition = useTerminalPosition()
  // A popped-out terminal renders TerminalDetachedBar as a full-width strip at
  // the bottom of the viewport REGARDLESS of the stored dock position (see
  // App's render of TerminalDetachedBar), so popout alone also owns the edge.
  const terminalPoppedOut = useTerminalPoppedOut()
  const terminalOwnsBottom =
    terminalEnabled && (terminalPoppedOut || (bottomTerminalOpen && terminalPosition === 'bottom'))
  // Path segments under basePath: segment[0] = tab, segment[1] = a SubNav's
  // second-level selection (deeper segments reserved). Empty when the prop is
  // absent (query-param consumers) or the location is outside the base —
  // e.g. for one render during a cross-page navigate before this unmounts.
  const pathSegments = React.useMemo(
    () => (basePath ? parsePathSegments(basePath, location.pathname) : []),
    [basePath, location.pathname],
  )
  // `|| null`, not `?? null`: an empty segment (double slash) is positional
  // filler from parsePathSegments, not a tab selection.
  //
  // In basePath mode the legacy `?tab=` param is honoured as a READ-SIDE
  // fallback for the frame(s) before the host's translation effect rewrites
  // the URL. The effect is deliberately passive (react-router 7 drops
  // layout-effect navigations on initial mount), so without this fallback a
  // legacy link (`/settings?tab=chat`) renders the DEFAULT tab for one frame —
  // a visible wrong-content flash that the i18n render gate catches by
  // attributing the default tab's text to the linked surface. Same principle
  // as the query model it replaces: aliases are honoured on read, only the
  // canonical form is ever written. A value that names no tab in the roster
  // falls through the existing validation to the default, unchanged.
  const rawTab = basePath
    ? pathSegments[0] || params.get('tab') || null
    : params.get('tab')
  const first = defaultTab || tabs[0]?.key || ''

  // Read the remembered tab ONCE, before any effect can overwrite it. Reading
  // it lazily inside an effect instead would race the persist effect below,
  // which fires on the same mount with the not-yet-restored tab.
  const [remembered] = React.useState(() => (rememberKey ? safeGetSessionItem(TAB_MEMORY_PREFIX + rememberKey) : null))

  // The tab to show whenever the URL carries no `?tab=`. Seeded from the
  // remembered tab DURING THE FIRST RENDER, so the remembered pane is what
  // actually paints — restoring from an effect instead would mount the first
  // tab's pane for a frame (a visible flash, and real wasted work when that
  // pane fetches: Overview loads memory + usage metrics).
  //
  // It stays in step with whatever is shown, rather than being a one-shot,
  // because the param can vanish while this component is still MOUNTED: ⌘+,
  // runs `navigate('/settings')` and the sidebar entry is that same route, so
  // an already-open page keeps its layout alive and simply loses its param. A
  // one-shot restore fell back to the first tab there — snapping the pane to
  // Overview and letting the persist effect below overwrite the stored tab
  // with `overview`, destroying the very preference this exists to keep.
  const [fallbackTab, setFallbackTab] = React.useState<string | null>(() =>
    rememberKey && !rawTab && remembered && tabs.some(t => t.key === remembered) ? remembered : null,
  )

  // The remembered tab is checked against the current list too: a tab can leave
  // while the page stays open (its Feature Preview turned off in another tab).
  const tab = rawTab && tabs.some(t => t.key === rawTab)
    ? rawTab
    : (fallbackTab && tabs.some(t => t.key === fallbackTab) ? fallbackTab : first)
  // Keep the open tab's row inside the list. A page opened on a tab below the
  // fold (a deep link such as /settings/security/docs) otherwise leaves the
  // highlighted row clipped at the bottom of the scroller. The rail mounts only
  // on desktop, so a switch from the phone layout starts the reveal too. Only this list's
  // scrollTop moves, never the page. The helper also follows the list's own
  // resize, which covers the "More below" strip mounting after the first
  // measurement, and stops at the person's first wheel, touch, key or press.
  React.useLayoutEffect(() => {
    const list = tabListRef.current
    if (!list) return
    const stop = keepRowInMenuView(list, () => list.querySelector<HTMLElement>('[aria-current="page"]'))
    // The "More below" cue sits beside the list, outside it, and scrolls it with
    // scrollBy, so the helper's own listeners never see that click or its key.
    // Listen on the enclosing nav too, so the person's own scroll is never undone.
    const nav = list.parentElement
    const takeovers = ['pointerdown', 'keydown'] as const
    for (const type of takeovers) nav?.addEventListener(type, stop, { passive: true })
    return () => {
      stop()
      for (const type of takeovers) nav?.removeEventListener(type, stop)
    }
  }, [tab, tabs.length, isMobile])
  // Mobile is a two-level iOS-style navigation: NO explicit ?tab= means the
  // ROOT LIST (all tabs, grouped, tap to drill), an explicit one means the
  // drilled-in detail. The remembered tab deliberately does NOT auto-drill on
  // mobile — iOS Settings always opens at its root, and a phone visit that
  // teleports into last week's tab reads as being lost, not resumed.
  const mobileTab = rawTab && tabs.some(t => t.key === rawTab) ? rawTab : null

  // The pane on screen is one tab, but one tab can compose several components
  // that each guard their own draft (Settings > Developer > Config mounts the
  // workspace list and the agent config editor together). Each registrant gets
  // its own entry, so a later one never replaces an earlier one's veto.
  const leaveGuards = React.useRef(new Set<SidePanelLeaveGuard>())
  const registerLeaveGuard = React.useCallback((guard: SidePanelLeaveGuard) => {
    leaveGuards.current.add(guard)
    return () => { leaveGuards.current.delete(guard) }
  }, [])
  /** Ask the mounted pane before an action that would unmount it. A pane with
   *  nothing at stake registers no guard and this is a bare `true`. Guards are
   *  asked in registration order and the first refusal stops the leave
   *  without asking the rest. `leave` is the action itself, handed to the
   *  refusing guard as its `proceed`. A guard may show a confirm, so this must
   *  only ever be called from an event handler — never during render. */
  const mayLeavePane = React.useCallback((leave?: () => void) => askLeaveGuards([...leaveGuards.current], 0, leave), [])
  // The pane's guard answers for exits this layout owns. An in-app route change
  // unmounts this whole layout and takes the pane's draft with it, and that click
  // belongs to the app shell. Forwarding the SAME guard keeps a pane registering
  // its dirtiness in ONE place: it publishes one answer, and every asker wired to
  // the channel — the rail here, the global sidebar, the command palette — reads
  // it. The continuation an asker passes goes on to the panes as their `proceed`,
  // so a confirmed Discard finishes that asker's leave; an asker that passes none
  // leaves the panes without one. An in-app navigation surface that has NOT been
  // wired still bypasses it; see PromptsTab for what that leaves open.
  useRegisterNavigationLeaveGuard(resume => mayLeavePane(resume))
  /** The pane, with the leave-guard channel open to it. A function, not a
   *  precomputed element: the mobile root list renders no pane, and building
   *  one there would start invoking the host's render prop on a branch that
   *  never called it before. */
  const renderPane = () => (
    <SidePanelLeaveGuardContext.Provider value={registerLeaveGuard}>
      <SidePanelMayLeaveContext.Provider value={mayLeavePane}>
        {children(tab)}
      </SidePanelMayLeaveContext.Provider>
    </SidePanelLeaveGuardContext.Provider>
  )

  /** A rail selection lands on a tab's root: drop the SubNav selection and
   *  every tab's declared drill-in. */
  const dropTabSelections = (next: URLSearchParams) => {
    deleteSubSelection(next)
    for (const declared of tabs) for (const p of declared.drillInParams ?? []) next.delete(p)
  }
  const setTab = (t: string) => {
    // Before anything else: switching tabs unmounts the pane, and the pane may
    // hold work the user has not saved. Gated on the click unmounting
    // something — the desktop rail calls this for the tab already shown, which
    // unmounts nothing unless it drops that tab's drill-in, so an unqualified
    // ask would pop a discard-confirm over a click that was never going to
    // destroy anything. (PromptsTab's own row select carries the same caveat
    // for re-clicking the selected row.)
    const leavesDrillIn = (tabs.find(x => x.key === tab)?.drillInParams ?? []).some(p => params.has(p))
    if ((t !== tab || leavesDrillIn) && !mayLeavePane(() => switchTab(t))) return
    switchTab(t)
  }
  const switchTab = (t: string) => {
    // Synchronously, in the same batched update as the param write: picking the
    // FIRST tab deletes the param, so a fallback still holding the previous tab
    // would render it for a frame AND get re-written into the URL by the sync
    // effect below — silently undoing the click.
    if (rememberKey) setFallbackTab(t)
    if (basePath) {
      // Path mode mirrors the query conventions exactly: switching tabs drops
      // the second level (it is a path segment here, so writing only
      // `${basePath}/<tab>` drops it by construction — stray legacy aliases
      // are still scrubbed from the query string), desktop's first tab is the
      // bare basePath, mobile always writes the segment (the segment-less
      // path IS the root list there), and mobile drill-in is a PUSH carrying
      // the SUBNAV_PUSH_STATE marker so the back control can pop it.
      const next = new URLSearchParams(params)
      dropTabSelections(next)
      const search = next.toString()
      const seg = toPathSegment(t)
      navigate(
        {
          pathname: (t === first && !isMobile) || seg == null ? basePath : `${basePath}/${seg}`,
          search: search ? `?${search}` : '',
        },
        { replace: !isMobile, state: isMobile ? { [SUBNAV_PUSH_STATE]: true } : undefined },
      )
      return
    }
    setParams(prev => {
      const next = new URLSearchParams(prev)
      // A second-level selection is scoped to the tab that hosts it. One that
      // rides across a tab change strands a phone view whose new tab hosts no
      // SubNav: the chrome yields to a back bar that never renders.
      dropTabSelections(next)
      // Mobile always writes the param explicitly — the param-less state IS the
      // root list there, so the desktop convention (first tab = no param) would
      // make the first tab unreachable.
      if (t === first && !isMobile) next.delete('tab')
      else next.set('tab', t)
      return next
      // Mobile drill-in is a PUSH (a real history entry), so the platform back
      // gesture pops to the root list the way an iOS stack does; desktop tab
      // switching stays replace — the rail is a selector, not a stack. The
      // state marker is what lets the back control POP this entry instead of
      // writing a duplicate on top of it.
    }, { replace: !isMobile, state: isMobile ? { [SUBNAV_PUSH_STATE]: true } : undefined })
  }
  /** Mobile back: return to the root list. If THIS stack pushed the current
   *  entry, pop it — a replace-write here would leave [root, root] twins in
   *  history and the next platform back-swipe would visibly do nothing. The
   *  replace path remains for entries we did not mint (cold deep links),
   *  where `history.back()` would exit the app. */
  const backToRoot = () => {
    // The mobile back bar is the other exit that unmounts the pane: the root
    // list replaces it entirely. Same ask as a tab switch — a phone user one
    // thumb-width from the back bar loses the same draft.
    if (!mayLeavePane(goBackToRoot)) return
    goBackToRoot()
  }
  const goBackToRoot = () => {
    if ((location.state as Record<string, unknown> | null)?.[SUBNAV_PUSH_STATE]) {
      navigate(-1)
      return
    }
    if (basePath) {
      // Cold deep link in path mode: replace to the segment-less basePath
      // (the root list), same reasoning as the query branch below.
      const next = new URLSearchParams(params)
      deleteSubSelection(next)
      const search = next.toString()
      navigate({ pathname: basePath, search: search ? `?${search}` : '' }, { replace: true })
      return
    }
    setParams(prev => {
      const next = new URLSearchParams(prev)
      deleteSubSelection(next)
      next.delete('tab')
      return next
    }, { replace: true })
  }
  const meta = tabs.find(t => t.key === tab)

  // Adjacent tabs sharing a `group` render under one header in the mobile
  // root list (order in `tabs` drives everything, same contract as the
  // desktop rail's header rendering).
  const groupedTabs = tabs.reduce<{ group: string | undefined; items: SidePanelTab[] }[]>((acc, t) => {
    const last = acc[acc.length - 1]
    if (last && last.group === t.group) last.items.push(t)
    else acc.push({ group: t.group, items: [t] })
    return acc
  }, [])

  // Whether the shown pane is contained rather than page-scrolled. The
  // page-level prop is unconditional; the per-tab flag is honoured on desktop
  // only, because it exists for panes that put a fixed rail beside a scrolling
  // detail column and the mobile layout has no width for that pane to keep. On
  // a phone the rail and the detail sit in ~150px each, so containing them
  // would hand the reader two thumb-sized scrollers where one page scroll works.
  const fixed = !!fixedContent || (!isMobile && !!meta?.fixedContent)

  // Keep the URL in step with the shown tab, so the address bar stays
  // copy-pasteable — including after an in-place param drop. Keyed on the
  // resolved tab rather than mount-only, and it cannot loop: writing the param
  // makes `rawTab` truthy, which short-circuits the next run. `tab === first`
  // writes nothing, matching `setTab`'s convention that the first tab is the
  // param-less state. Desktop-only: on mobile the param-less state is the
  // ROOT LIST, and this write would silently teleport it into the
  // remembered tab.
  //
  // Deliberately a passive effect, NOT useLayoutEffect: react-router 7 drops
  // navigations fired from a layout effect during the initial mount (its ready
  // flag is set in a passive effect) — see the same note on SettingsPage's
  // legacy tab remap. The write is skipped while a newer navigation is still
  // pending, so it never replaces the entry that navigation created.
  React.useEffect(() => {
    if (isMobile || !rememberKey || rawTab || !tab || tab === first) return
    if (!renderedLocationIsCurrent()) return
    if (basePath) {
      const seg = toPathSegment(tab)
      if (seg != null) navigate({ pathname: `${basePath}/${seg}`, search: location.search }, { replace: true })
      return
    }
    setParams(prev => {
      const next = new URLSearchParams(prev)
      next.set('tab', tab)
      return next
    }, { replace: true })
  }, [isMobile, rememberKey, rawTab, tab, first, setParams, basePath, navigate, location.search, renderedLocationIsCurrent])

  // Remember the tab that is effectively shown — in component state, so an
  // in-place param drop has something to fall back to, and in sessionStorage,
  // so a later visit restores it. Keying off the shown tab (not just an
  // explicit click) means a deep link (command palette, docs link) is
  // remembered too. On mobile only an EXPLICIT drill-in is remembered:
  // at the root list `tab` merely resolves to the first tab, and persisting
  // that would overwrite the desktop preference with 'overview' on every
  // phone visit.
  React.useEffect(() => {
    if (!rememberKey || !tab) return
    if (isMobile && !rawTab) return
    setFallbackTab(tab)
    safeSetSessionItem(TAB_MEMORY_PREFIX + rememberKey, tab)
  }, [rememberKey, tab, isMobile, rawTab])

  // ── Mobile: iOS-style two-level navigation ──
  // Root (no ?tab=): the page title + a grouped vertical list of every tab,
  // each row an icon + label + chevron. Drilled in (?tab=<key>): a sticky
  // accent back bar ("‹ Settings") over the tab's own header and pane. The
  // horizontal pill strip this replaces hid fifteen of nineteen tabs behind a
  // scroll; a vertical root list shows the whole map, the way iOS Settings does.
  if (isMobile && !mobileTab) {
      return (
        // pb-24 on the SCROLL CONTAINER (below the footer, not on the list):
        // clearance for the fixed search capsule must protect the LAST in-flow
        // element, and the version footer renders after the list.
        <div className="flex-1 min-h-0 overflow-y-auto px-4 pb-24 relative">
          <div className="flex items-center justify-between gap-3 pl-rail-offset-0 pr-rail-offset-0 pt-3 pb-1">
            <div className="text-2xl font-bold tracking-tight text-text-strong">{title}</div>
            {headerRight && headerRightDock === 'header' && headerRight}
          </div>
          {/* A group of lists, not one list and not a listbox: these rows
            * NAVIGATE (push a level), they are not a selection, and a list may
            * own only listitems, so the section groups cannot sit between the
            * list and its items. Each section is a labelled group holding its
            * own list; the visual header stays aria-hidden so it is not
            * announced twice. No row is `aria-current`: nothing is open at the
            * root, and `tab` is only the default for the pane. */}
          <div role="group" aria-label={title} className="flex flex-col gap-0.5 pb-2">
            {groupedTabs.map(({ group, items }, gi) => {
              const rows = items.map(t => (
                <div key={t.key} role="listitem">
                  {t.dividerBefore && <div className="h-px bg-border mx-2.5 my-2" role="separator" />}
                  <button
                    className={`flex items-center gap-2.5 w-full px-2.5 py-2.5 ${COARSE_TOUCH_TARGET} rounded-md text-[14px] text-left font-medium cursor-pointer border-none bg-transparent text-text transition-colors hover:bg-bg-hover`}
                    onClick={() => setTab(t.key)}
                  >
                    {t.tile
                      ? <span data-icon-tile="" className="w-[30px] h-[30px] shrink-0 flex items-center justify-center rounded-[8px] [&_svg]:w-4 [&_svg]:h-4 [&>span]:!w-4 [&>span]:!h-4" style={tileStyle(t.tile)}>{t.icon}</span>
                      : <span className="w-5 h-5 shrink-0 flex items-center justify-center text-muted">{t.icon}</span>}
                    <span className="flex-1 min-w-0 truncate">{t.label}</span>
                    {t.dot && <span className="w-2 h-2 bg-accent rounded-full shrink-0" role="status" aria-label={t.dotLabel ?? i18nT('components.sidePanelLayout.update_available')} />}
                    <TabCountBadge badge={t.badge} />
                    <ChevronRight size={15} className="text-muted-strong shrink-0" />
                  </button>
                </div>
              ))
              return group ? (
                <div key={group} role="group" aria-label={group}>
                  <div className="text-[11px] text-muted uppercase tracking-wider font-medium px-2.5 pt-3 pb-1 select-none" aria-hidden="true">
                    {group}
                  </div>
                  <div role="list">{rows}</div>
                </div>
              ) : (
                <div key={`g${gi}`} role="list" className="flex flex-col gap-0.5">{rows}</div>
              )
            })}
          </div>
          {footer && <div className="pb-4">{footer}</div>}
          {/* iOS-26-style floating bottom search: a glass capsule pinned above
            * the home-indicator area with the safe-area utility family (the
            * guard test keys on `*-safe*` — a hand-rolled env() spelling is
            * invisible to it, and left-0/right-0 would sit under a landscape
            * notch). pointer-events split so the empty gutter around the
            * capsule stays scrollable. */}
          {headerRight && headerRightDock === 'bottom-float' && !terminalOwnsBottom && (
            <div
              className="fixed bottom-safe-or-[14px] left-safe right-safe z-20 px-5 pointer-events-none"
              // Translate, not `bottom`: the safe-area class must stay the
              // at-rest anchor (safeArea.guard.test pins the *-safe* family),
              // and the transform composes with it only while a keyboard
              // occludes the visual viewport.
              style={keyboardInset > 0 ? { transform: `translateY(-${keyboardInset}px)` } : undefined}
            >
              {/* Liquid Glass capsule: the shared recipe (components/Glass.tsx) with the
                * neutral rest shadow. Nothing changes on focus: the material never
                * lights up, steps or deepens (maintainer decision); the caret in the
                * search field is the focus indicator. */}
              <Glass radius={24} className="glass-shadow pointer-events-auto mx-auto max-w-sm">
                <SidePanelDockContext.Provider value="bottom-float">
                  {headerRight}
                </SidePanelDockContext.Provider>
              </Glass>
            </div>
          )}
        </div>
      )
  }
  // Keep the pane under one React ancestry at both widths. Separate mobile
  // and desktop return trees remounted its editors on resize, discarding local
  // drafts, cross-page selections and signed previews without a navigation.
  // Only the intentional mobile root-list navigation above unmounts a pane.
  const subDrilled = paneOwnsHeader || (isMobile && !!meta?.hostsSubNav && (basePath ? !!pathSegments[1] : hasSubSelection(params)))

  return (
    <div ref={attachLayoutRoot} className="flex-1 min-h-0 flex overflow-hidden">
      {!isMobile && <ResizableNavRail label={title} layoutWidth={layoutWidth}>
          <div data-testid="side-panel-nav-title" className="text-sm font-semibold text-muted px-2.5 py-2 mb-1 shrink-0">{title}</div>
          {/* Pinned sidebar-top slot: stays put while the tab list scrolls. The
            * dropdown it may open renders full-rail-width and downward (dock
            * 'nav'), so it never spills past the rail and gets clipped. */}
          {navTop && (
            <div className="shrink-0 px-0.5 pb-2">
              <SidePanelDockContext.Provider value="nav">{navTop}</SidePanelDockContext.Provider>
            </div>
          )}
          {/* Only the tab list scrolls — the title and navTop above and the
            * footer below stay fixed. */}
          <div ref={attachTabListNode} data-testid="side-panel-tab-list" className="flex-1 min-h-0 overflow-y-auto">
          <div ref={attachTabListContent} className="flex flex-col gap-0.5">
          {tabs.map((t, i) => (
            <React.Fragment key={t.key}>
              {t.dividerBefore && <div className="h-px bg-border mx-2.5 my-2" role="separator" />}
              {t.group && tabs[i - 1]?.group !== t.group && (
                <div className="text-[11px] text-muted uppercase tracking-wider font-medium px-2.5 pt-2.5 pb-1 select-none" aria-hidden="true">
                  {t.group}
                </div>
              )}
              <button
                // `focus-visible:outline-offset-[-2px]` draws the focus ring inside the
                // row: the list scrolls (`overflow-y-auto` clips the x axis too) and has
                // no side padding, so a ring outside a full-width row loses its sides.
                className={`flex items-center gap-2.5 w-full px-2.5 py-2 rounded-md text-[13px] text-left font-medium cursor-pointer border-none transition-all focus-visible:outline-offset-[-2px] ${
                  tab === t.key
                    ? 'bg-accent-subtle text-accent'
                    : 'bg-transparent text-muted hover:text-text hover:bg-bg-hover'
                }`}
                // The rows navigate, so the open tab is the current page. The class
                // above paints it; this is the part a screen reader can read.
                aria-current={tab === t.key ? 'page' : undefined}
                onClick={() => setTab(t.key)}
              >
                {t.tile
                  ? <span data-icon-tile="" className="w-5 h-5 shrink-0 flex items-center justify-center rounded-[5px] [&_svg]:w-3 [&_svg]:h-3 [&>span]:!w-3 [&>span]:!h-3" style={tileStyle(t.tile)}>{t.icon}</span>
                  : <span className={`w-4 h-4 shrink-0 flex items-center justify-center ${tab === t.key ? 'text-accent' : 'text-muted'}`}>
                      {t.icon}
                    </span>}
                {t.label}
                {t.dot && <span className="ml-auto w-2 h-2 bg-accent rounded-full shrink-0" role="status" aria-label={t.dotLabel ?? i18nT('components.sidePanelLayout.update_available')} />}
                {/* The dot, when present, already holds the row's right edge. */}
                <TabCountBadge badge={t.badge} className={t.dot ? '' : 'ml-auto'} />
              </button>
            </React.Fragment>
          ))}
          </div>
          </div>
          {/* Its own strip under the last row, so it reads as the list's edge
            * rather than part of any row. The strip keeps its height for as
            * long as the list overflows at all. */}
          {(tabListEdges.top || tabListEdges.bottom) && (
            <MoreBelowCue visible={tabListEdges.bottom} testId="side-panel-tab-list-more" scrollerRef={tabListRef} />
          )}
          {footer && <div className="shrink-0 pt-3 px-2.5">{footer}</div>}
        </ResizableNavRail>}

      <div className={`flex-1 min-w-0 min-h-0 flex flex-col ${fixed ? 'overflow-hidden' : 'overflow-y-auto'}`}>
        {isMobile && !subDrilled && <NavBackBar label={title} onBack={backToRoot} />}
        {!subDrilled && meta?.ownHeader && <h2 className="sr-only" data-testid="side-panel-header-hidden">{meta.label}</h2>}
        {!subDrilled && !meta?.ownHeader && <div data-testid={isMobile ? 'mobile-detail-header' : 'side-panel-header'} className={`flex items-end justify-between gap-4 shrink-0 ${isMobile ? 'pl-rail-offset-4 pr-rail-offset-4 pb-2' : 'pl-rail-offset-6 pr-rail-offset-6 pt-2 pb-3'}`}>
          <div>
            {/* A heading, so the tab's title is the page's first heading for a
                screen reader rather than plain text above its cards. */}
            <h2 className="text-2xl font-bold tracking-tight text-text-strong">{meta?.label || ''}</h2>
            {meta?.description && <div className="text-muted text-sm mt-1">{meta.description}</div>}
          </div>
          {/* Only the 'header' dock renders here. 'bottom-float' lives in the
            * mobile capsule and 'nav'-docked content lives in navTop, so a
            * page using either does NOT also stamp headerRight in this row. */}
          {headerRightDock === 'header' && headerRight}
        </div>}
        {/* The tab the page shows open, which a guide's page-tab find waits for: a URL can name a tab this page does not draw. */}
        <div data-testid="side-panel-pane" {...guideAnchor(`open-tab:${tab}`)} className={`${isMobile ? 'px-4 pt-1' : 'px-6'} ${fixed ? 'flex-1 min-h-0 flex flex-col' : 'flex-1 pb-8'}`}>
          {renderPane()}
        </div>
      </div>
    </div>
  )
}

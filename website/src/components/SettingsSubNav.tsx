import React, { useCallback, useEffect, useRef, useState } from 'react'
import { useSearchParams, useLocation, useNavigate } from 'react-router-dom'
import { ChevronRight } from 'lucide-react'
import { MoreBelowCue } from './MoreBelowCue'
import { NavBackBar } from './NavBackBar'
import { useMayLeaveSidePanelPane } from './SidePanelLayout'
import { SUBNAV_PARAM, SUBNAV_LEGACY_PARAMS, deleteSubSelection, COARSE_TOUCH_TARGET, SUBNAV_PUSH_STATE, toPathSegment, parsePathSegments } from './subNavParams'
import { useContainerWidth } from '../hooks/useContainerWidth'
import { useIsMobile } from '../hooks/useIsMobile'
import { useRenderedLocationIsCurrent } from '../hooks/useRenderedLocationIsCurrent'
import { useScrollEdgesY } from '../hooks/useScrollEdges'
import { guideTarget, maybe } from '../uiLocations/targetRegistry'

/** Below this container width the rail and the detail pane stack: the rail
 *  becomes the whole view and choosing an item replaces it (with a back
 *  link). Shared by every SubNav host so the responsive contract is uniform. */
const TWO_PANE_MIN_WIDTH = 760

/** Gap between the pinned two-pane list and the top of its scroll area. It is
 *  also the gap left below the list when its height is capped. */
const RAIL_PIN_INSET_PX = 8

const SCROLLING_OVERFLOW = new Set(['auto', 'scroll', 'hidden', 'overlay'])

/** The nearest ancestor that scrolls or clips, i.e. the box the browser pins a
 *  sticky element against. */
function stickyScrollport(el: HTMLElement): HTMLElement | null {
  for (let parent = el.parentElement; parent; parent = parent.parentElement) {
    const style = getComputedStyle(parent)
    if (SCROLLING_OVERFLOW.has(style.overflowX) || SCROLLING_OVERFLOW.has(style.overflowY)) return parent
  }
  return null
}

/** Space between the bottom of `row` and the end of `scrollArea`'s content. A
 *  sticky element never leaves its row, so at the end of the scroll the row's
 *  bottom, not the scroll area's, is where the pinned list can reach. */
function spaceBelow(row: HTMLElement, scrollArea: HTMLElement): number {
  const rowBottom =
    row.getBoundingClientRect().bottom - scrollArea.getBoundingClientRect().top - scrollArea.clientTop + scrollArea.scrollTop
  return scrollArea.scrollHeight - rowBottom
}

export interface SubNavItem<K extends string = string> {
  key: K
  /** Already-localized row label. */
  label: string
  /** The label is a PRODUCT NAME, not localizable copy (a channel: "WeCom",
   *  "Feishu", "Microsoft Teams"). Marks it opaque to the i18n render scan,
   *  which would otherwise read the Latin text in the pseudolocale pass as a
   *  string that escaped the catalog. Off by default: for every other SubNav
   *  host the label IS translated copy and must stay measured. */
  labelOpaque?: boolean
  /** Leading glyph: a lucide icon (rail) or a brand logo (card). */
  icon?: React.ReactNode
  /** Already-localized group header; adjacent items sharing a group render
   *  under one header. Omit for an ungrouped flat list. */
  group?: string
  /** Live, FACTUAL second line (a count, a status, an expiry) — never a
   *  verdict. Rendered under the label; a ReactNode so hosts can carry a
   *  status dot or an "off by admin" chip. */
  summary?: React.ReactNode
  /** Dim the row (e.g. a policy-denied channel). Selection stays enabled so
   *  the disabled-explanation pane remains reachable. */
  dimmed?: boolean
}

interface SettingsSubNavProps<K extends string> {
  items: readonly SubNavItem<K>[]
  /** Detail pane for the current selection. `null` only in narrow mode while
   *  the list itself is the view. The child is reconciled by POSITION across
   *  width changes (same slot order in both layouts) so a width transition
   *  never remounts it — remounting would discard unsaved form drafts.
   *  `select` opens another sub-page the same way a rail click does, so a pane
   *  can point the user at a sibling (a "go there next" link). */
  children: (active: K | null, select: (key: K) => void) => React.ReactNode
  /** Rail width in the two-pane layout. */
  railWidth?: number
  /** Accessible name for the listbox. */
  listLabel: string
  /** Narrow-mode back-link text; defaults to `listLabel`. Kept separate
   *  because hosts historically used a shorter word for the back action
   *  ("Channels") than for the list's accessible name ("Chat channels"). */
  backLabel?: string
  /** Content pinned to this SubNav in EVERY mode (e.g. Chat's save-error and
   *  config-load-failure notices). A slot rather than a host-rendered sibling
   *  because its position depends on the responsive mode: above the list at
   *  rest, but BELOW the back bar when narrow mode has drilled in — a sibling
   *  above the component would sit above the back bar and displace the
   *  one-position back control the mobile stack promises. */
  banner?: React.ReactNode
  /** Drawn under every section's content, such as the page's one guide link. */
  footer?: React.ReactNode
  /** Path-navigation seam. When set (e.g. "/settings"), the selection is
   *  URL-PATH-backed instead of query-backed: the sub key is read from path
   *  segment[1] under basePath (`${basePath}/<tab>/<sub>`) and selection
   *  writes navigate to that shape — push with the SUBNAV_PUSH_STATE marker
   *  on narrow drill-in, pop via navigate(-1) when the marker is present,
   *  replace otherwise (wide rail clicks, self-heals, cold deep links).
   *  Segments deeper than segment[1] are reserved and render as if absent.
   *  When ABSENT, the historical ?sub= + legacy-alias behavior is unchanged,
   *  so non-migrated consumers are unaffected. */
  basePath?: string
  /** The registered location id prefix of the rows (`settings.sub.<tab>.`):
   *  each row then carries `data-guide-target="<prefix><key>"`, so a guide
   *  looking a sub-page up by its location id finds the row whatever its
   *  name reads with a status line under it (`guide/trustRoot.ts`). */
  guideTargetPrefix?: string
}

/** Second-level navigation inside one Settings tab: a responsive list-detail
 *  container. Wide content area = persistent rail + detail side by side;
 *  narrow = the rail alone, drilling into a full-width detail view with a
 *  back button. Selection is URL-backed (?sub=<key>, or the second path
 *  segment under `basePath` for path-navigation hosts) so deep links survive
 *  reloads and the command palette / SettingsSearch can mount the right pane
 *  BEFORE the highlight hook queries the DOM. */
export function SettingsSubNav<K extends string>({
  items,
  children,
  railWidth = 248,
  listLabel,
  backLabel,
  banner,
  footer,
  basePath,
  guideTargetPrefix,
}: SettingsSubNavProps<K>) {
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  const navigate = useNavigate()
  const renderedLocationIsCurrent = useRenderedLocationIsCurrent()
  const [containerRef, width] = useContainerWidth<HTMLDivElement>()
  const isMobile = useIsMobile()
  // null width = first paint before measurement; assume wide to avoid flashing
  // the narrow layout on desktop.
  const twoPane = width === null || width >= TWO_PANE_MIN_WIDTH

  // Path mode: segments under basePath are [tab, sub, ...deeper-reserved].
  // Deeper segments are ignored on read and truncated on write — reserved for
  // future levels, rendering today as if absent.
  // Truthy, matching SidePanelLayout's `basePath ?` predicate exactly — the
  // two halves of the seam must never disagree on which URL model is live.
  const pathMode = !!basePath
  const pathSegments = React.useMemo(
    () => (basePath ? parsePathSegments(basePath, location.pathname) : []),
    [basePath, location.pathname],
  )
  // `|| null`: an empty tab segment (double slash) is positional filler, and
  // treating it as a tab would let select() mint `${basePath}//<key>`.
  const tabSegment = pathMode ? pathSegments[0] || null : null
  // The write-side form: null when there is no tab segment OR the segment is
  // one toPathSegment refuses (dot-only) — either way nothing may be minted
  // under it, so every path write below guards on this, not on tabSegment.
  const tabSeg = tabSegment != null ? toPathSegment(tabSegment) : null

  // Canonical param wins; legacy aliases are read-only fallbacks so a stale
  // legacy value can never override an explicit ?sub=. The alias list is the
  // shared SUBNAV_LEGACY_PARAMS constant, not a per-host prop: values are
  // validated against `items` below and the hosts' key sets are disjoint, so
  // per-host scoping bought nothing while spelling the list twice.
  // Path mode reads the path first, then falls back to the legacy selection
  // params for the frame(s) before SettingsPage's translation effect rewrites
  // the URL — the effect is passive, so a legacy deep link
  // (`?tab=channels&channel=slack`) would otherwise render the bare list for
  // one visible frame. Read-side aliases, write-side canonical: same contract
  // as the query model below.
  const legacySub =
    params.get(SUBNAV_PARAM) ?? SUBNAV_LEGACY_PARAMS.map(p => params.get(p)).find(v => v != null) ?? null
  const raw = pathMode
    ? pathSegments[1] || legacySub
    : legacySub
  const selectedKey = items.some(i => i.key === raw) ? (raw as K) : null
  // Wide mode always shows a detail pane; default to the first item.
  const effectiveKey = selectedKey ?? (twoPane ? items[0]?.key ?? null : null)

  // Mint the path-mode navigation target: `${basePath}/<tab>` (list) or
  // `${basePath}/<tab>/<sub>` (pane). The query string rides along minus any
  // leftover selection params — the path is the selection now, and a stale
  // ?sub=/alias would make SidePanelLayout's legacy level test disagree with
  // the path (exactly the two-back-bars ambiguity the canonical write kills).
  const pathTarget = (key: K | null) => {
    const search = new URLSearchParams(location.search)
    deleteSubSelection(search)
    const qs = search.toString()
    // Callers guard on tabSeg (the encoded form), so `?? ''` here is
    // unreachable; item keys are code-defined and re-encoded so a key can
    // never mint extra depth.
    const keySeg = key != null ? toPathSegment(key) : null
    return {
      pathname: keySeg != null ? `${basePath}/${tabSeg ?? ''}/${keySeg}` : `${basePath}/${tabSeg ?? ''}`,
      search: qs ? `?${qs}` : '',
    }
  }

  // Self-heal an invalid selection value (?sub=garbage, /settings/channels/
  // garbage, or a legacy alias whose key set belongs to a different host).
  // SidePanelLayout yields its chrome on selection PRESENCE while the back bar
  // here renders only for a VALID key — leaving the bogus selection in place
  // would strand a mobile pane with no navigation affordance at all. Replace,
  // not push: a healed URL is a correction, not a level.
  useEffect(() => {
    if (raw != null && selectedKey == null) {
      if (!renderedLocationIsCurrent()) return
      if (pathMode) {
        if (tabSeg != null) navigate(pathTarget(null), { replace: true })
        return
      }
      setParams(prev => {
        const next = new URLSearchParams(prev)
        deleteSubSelection(next)
        return next
      }, { replace: true })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [raw, selectedKey, renderedLocationIsCurrent])

  const select = (key: K | null) => {
    // Clearing the selection (the back bar) POPS when this stack pushed the
    // current entry: a replace-write would twin the list entry and dead-end
    // the next platform back-swipe. Replace remains for cold deep links.
    if (key == null && (location.state as Record<string, unknown> | null)?.[SUBNAV_PUSH_STATE]) {
      navigate(-1)
      return
    }
    // Narrow-mode drill-in is a PUSH so the platform back gesture pops one
    // level, matching the iOS stack; the wide-mode rail click stays replace —
    // a selector should not mint history entries. Identical in both URL
    // models: only the write target differs (path segment vs query param).
    // A narrow page that opens another one takes its place, marker included, so
    // the back bar still leads to the list it names.
    const sibling = !twoPane && key != null && selectedKey != null
    const writeOpts = {
      replace: twoPane || key == null || sibling,
      state: sibling ? location.state : !twoPane && key != null ? { [SUBNAV_PUSH_STATE]: true } : undefined,
    }
    if (pathMode) {
      // The tab segment is owned by the level above (SettingsPage / the
      // SidePanelLayout seam). Until it has been canonicalized into the URL
      // there is no valid `${basePath}/<tab>/<sub>` shape to write.
      if (tabSeg == null) return
      navigate(pathTarget(key), writeOpts)
      return
    }
    setParams(prev => {
      const next = new URLSearchParams(prev)
      if (key) next.set(SUBNAV_PARAM, key)
      else next.delete(SUBNAV_PARAM)
      // Writing supersedes the aliases: leaving a legacy param behind would make
      // the NEXT read ambiguous once ?sub= is later removed (back to list).
      for (const p of SUBNAV_LEGACY_PARAMS) next.delete(p)
      return next
    }, writeOpts)
  }

  const mayLeavePane = useMayLeaveSidePanelPane()
  /** A person's click on a row or the back bar. The page on screen may hold an
   *  unsaved draft that the new selection unmounts, so its leave guards are
   *  asked first, as the layout's own tab rail asks. Re-selecting the page
   *  already shown unmounts nothing, so it asks nothing. */
  const choose = (key: K | null) => {
    if (key !== effectiveKey && mayLeavePane && !mayLeavePane(() => select(key))) return
    select(key)
  }

  // Canonicalize the wide-mode implicit selection into the URL. Without this,
  // shrinking the container below the two-pane breakpoint would flip
  // effectiveKey to null and drop the implicitly-selected pane to the bare
  // list. Gated on a REAL measurement (width !== null): the pre-measurement
  // paint optimistically renders wide, but writing before the ResizeObserver
  // reports would make a fresh narrow visit open a pane instead of the list.
  // tabSegment is a dep so a path-mode mount that predates the tab's own
  // canonicalization (select() no-ops without a tab) retries once it lands.
  // The measurement that arms this write can commit while a tab click's
  // navigation is still pending, so the write is gated on the rendered
  // location still being the current entry.
  useEffect(() => {
    if (width !== null && twoPane && !selectedKey && items.length > 0 && renderedLocationIsCurrent()) select(items[0].key)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [width, twoPane, selectedKey, tabSegment, renderedLocationIsCurrent])

  // Height cap for the pinned two-pane list. The observer callback owns every
  // measuring setState; render reads the cap only while two-pane, and tearing
  // the observer down clears it, so re-entering two-pane starts uncapped until
  // the fresh measurement lands.
  const navRef = useRef<HTMLElement>(null)
  const listboxRef = useRef<HTMLDivElement | null>(null)
  const [railCapState, setRailCapState] = useState<number | null>(null)
  const railCap = twoPane ? railCapState : null
  // The capped list scrolls inside the nav, so the "More below" cue follows the
  // scroller's edges. Both refs below are attached in two-pane mode only.
  const [attachScroller, edges, , attachEdgeContent] = useScrollEdgesY<HTMLDivElement>()
  // The cue scrolls this box when clicked.
  const scrollerRef = useRef<HTMLDivElement | null>(null)
  const attachScrollerNode = useCallback((node: HTMLDivElement | null) => {
    scrollerRef.current = node
    attachScroller(node)
  }, [attachScroller])
  const attachListbox = useCallback((node: HTMLDivElement | null) => {
    listboxRef.current = node
    attachEdgeContent(node)
  }, [attachEdgeContent])
  useEffect(() => {
    if (!twoPane) return
    const nav = navRef.current
    const listbox = listboxRef.current
    const row = nav?.parentElement
    const scrollArea = nav ? stickyScrollport(nav) : null
    if (!nav || !row || !listbox || !scrollArea || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => {
      // The list keeps RAIL_PIN_INSET_PX clear of the area's top, and at the
      // end of the scroll clear of whatever sits below its row.
      const room = Math.floor(
        scrollArea.clientHeight - RAIL_PIN_INSET_PX - Math.max(RAIL_PIN_INSET_PX, spaceBelow(row, scrollArea)),
      )
      setRailCapState(room > 0 && listbox.offsetHeight > room ? room : null)
    })
    observer.observe(scrollArea)
    observer.observe(row)
    observer.observe(listbox)
    return () => {
      observer.disconnect()
      setRailCapState(null)
    }
  }, [twoPane])

  // Adjacent items sharing a `group` render under one header (order in
  // `items` drives everything; entries of a group must stay adjacent).
  const grouped = items.reduce<{ group: string | undefined; items: SubNavItem<K>[] }[]>((acc, item) => {
    const last = acc[acc.length - 1]
    if (last && last.group === item.group) last.items.push(item)
    else acc.push({ group: item.group, items: [item] })
    return acc
  }, [])

  const row = (item: SubNavItem<K>) => {
    const active = twoPane && item.key === effectiveKey
    // Selection semantics belong to the wide rail alone: there a row picks
    // which pane is shown beside it (listbox/option + aria-selected). Narrow
    // rows NAVIGATE — they push a level, the same action as the mobile root
    // list — so they carry the root list's list/listitem vocabulary instead.
    // One widget must not announce as a selector at one level and a list at
    // the next.
    const btn = (
      <button
        key={twoPane ? item.key : undefined}
        type="button"
        role={twoPane ? 'option' : undefined}
        aria-selected={twoPane ? active : undefined}
        onClick={() => choose(item.key)}
        {...maybe(guideTargetPrefix && `${guideTargetPrefix}${item.key}`, guideTarget)}
        // No title attribute: labels WRAP (line-clamp-2) rather than truncate,
        // and a title mirroring a hardcoded brand name (WeCom, Teams) registers
        // as an untranslated-attribute site on the i18n render gate.
        // min-h-11 under a coarse pointer = Apple HIG's 44pt touch minimum;
        // desktop pointer density is unchanged.
        // The focus ring is drawn inside the row (`focus-visible:outline-offset-[-2px]`),
        // because the capped two-pane list scrolls and its scroller clips the x axis.
        className={`flex items-center gap-2.5 w-full px-2.5 py-2 ${COARSE_TOUCH_TARGET} rounded-md text-left cursor-pointer border-none transition-colors focus-visible:outline-offset-[-2px] ${
          active ? 'bg-accent-subtle text-accent' : 'bg-transparent text-muted hover:text-text hover:bg-bg-hover'
        } ${item.dimmed ? 'opacity-60' : ''}`}
      >
        {item.icon && (
          // w-5 fits both small lucide glyphs (centered) and 20px brand logos
          // without clipping; monochrome glyphs pick up the row's active tint,
          // brand logos carry their own colors.
          <span className={`w-5 h-5 shrink-0 flex items-center justify-center ${active ? 'text-accent' : 'text-muted'}`}>
            {item.icon}
          </span>
        )}
        <span className="flex-1 min-w-0">
          {/* Wraps to two lines rather than truncating: verbose locales inflate
              the longest labels past any fixed rail width. */}
          <span
            className="text-[13px] font-medium line-clamp-2"
            data-i18n-opaque={item.labelOpaque ? '' : undefined}
          >
            {item.label}
          </span>
          {item.summary}
        </span>
        {!twoPane && <ChevronRight size={14} className="text-muted shrink-0" />}
      </button>
    )
    return twoPane ? btn : <div key={item.key} role="listitem">{btn}</div>
  }

  const list = (
    // -ml-2.5 cancels the item px-2.5 so icons sit on the page title's left
    // edge and the highlight pill bleeds into the gutter. The two-pane nav is
    // sticky inside its items-start row, so it pins RAIL_PIN_INSET_PX below the
    // top of the scroll area while the detail pane scrolls. A list taller than
    // that area is capped to the measured room and scrolls on its own; the
    // height is measured off the real scroll area, not derived from the
    // viewport, so the cap also holds in an embedded pane. The cap covers the
    // scroller and the "More below" strip under it, a flex sibling outside the
    // scrolling box so it stays on the visible bottom edge while the rows
    // scroll. The scroller is a child of the nav in both layouts so a width
    // change never remounts the list. Overflow is set only while capped.
    <nav
      aria-label={listLabel}
      ref={twoPane ? navRef : undefined}
      className={twoPane ? 'shrink-0 -ml-2.5 sticky flex flex-col' : 'w-full'}
      style={twoPane ? { width: railWidth, top: RAIL_PIN_INSET_PX, ...(railCap != null && { maxHeight: railCap }) } : undefined}
    >
      <div
        ref={twoPane ? attachScrollerNode : undefined}
        className={twoPane && railCap != null ? 'min-h-0 overflow-y-auto' : undefined}
      >
      <div ref={twoPane ? attachListbox : undefined} className="flex flex-col gap-0.5" role={twoPane ? 'listbox' : 'list'} aria-label={listLabel}>
        {grouped.map(({ group, items: groupItems }, gi) =>
          group ? (
            // `group` is a valid owned child of listbox only; inside role=list
            // it would break the list -> listitem ownership chain, so the
            // narrow branch keeps a role-less (generic, AT-transparent)
            // wrapper and lets the visible header carry the grouping.
            <div key={group} role={twoPane ? 'group' : undefined} aria-label={twoPane ? group : undefined}>
              <div className="text-[11px] text-muted uppercase tracking-wider font-medium px-2.5 pt-2.5 pb-1 select-none">
                {group}
              </div>
              {groupItems.map(row)}
            </div>
          ) : (
            <React.Fragment key={`g${gi}`}>{groupItems.map(row)}</React.Fragment>
          ),
        )}
      </div>
      </div>
      {railCap != null && (edges.top || edges.bottom) && (
        <MoreBelowCue visible={edges.bottom} testId="settings-subnav-more" scrollerRef={scrollerRef} />
      )}
    </nav>
  )

  // Both responsive modes render the SAME child slots in the same order
  // (list?, back-button?, pane-wrapper) so React reconciles the pane wrapper
  // by position and the detail pane is NEVER remounted by a width transition.
  // Only changing the selected key remounts a keyed pane, which is intended.
  return (
    <div ref={containerRef}>
      {/* Banner position tracks the mode: above everything at rest, but BELOW
        * the back bar when narrow mode has drilled in — the back control owns
        * the top-left at every level of the mobile stack. Slots stay
        * unconditional in structure ({cond && x} still occupies a child
        * position) so the pane wrapper keeps its stable index. */}
      {(twoPane || !effectiveKey) && banner}
      <div className={twoPane ? 'flex gap-6 items-start' : 'flex flex-col pb-[var(--safe-area-bottom)]'}>
        {(twoPane || !effectiveKey) && list}
        {!twoPane && effectiveKey && (
          // Bleed matches the MOBILE pane's px-4 pt-1 only: the narrow branch
          // is container-width-driven and also fires in a squeezed desktop
          // window whose pane pads px-6 — there the bar renders inset rather
          // than mis-bled by the wrong constant.
          <NavBackBar label={backLabel ?? listLabel} onBack={() => choose(null)} className={isMobile ? '-mx-4 -mt-1' : ''} />
        )}
        {!twoPane && effectiveKey && banner}
        <div className={twoPane ? 'flex-1 min-w-0' : 'w-full'}>{children(effectiveKey, select)}{effectiveKey && footer}</div>
      </div>
    </div>
  )
}

/** How every list lane draws its session rows: each row behind its window stub
 *  with its paint-order stamp, the dormant section and its expander, the
 *  Older Sessions hint that ends a lane, and the crew groups below the `Local`
 *  rows. Built once per shell render (`createLaneRows`), so the stamps belong to
 *  that render's pass. */
import { offlineProps } from '../../utils/offline'
import { readsOffline } from '../../lib/offlineReading'
import { Fragment, memo, useCallback, type ComponentProps } from 'react'
import { motion } from 'framer-motion'
import { FolderBody } from '../../components/FolderBody'
import { WindowedSessionRow } from '../chat/sessionRowWindow'
import type { StaleSplit } from '../staleCollapse'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { uiLocation } from '../../uiLocations/uiLocation'
import type { Slot } from './types'
import { sessionRowIdentity } from './rowIdentity'
import { sameRowView, type ConductorRowView } from './rows'
import type { CodeChannelCrewView } from './codeChannelCrew'
import { CrewGroupSection, LocalGroupHeader } from './CrewGroups'
import { DisclosureChevron, FOLDER_BODY_CLS, FOLDER_BODY_OPEN_PADDING, SIDEBAR_TEXT_CONTROL_CLS } from './chrome'
import { SessionRow } from './SessionRow'
import { StaleExpander } from './StaleExpander'
import type { SidebarScope } from './scope'
import { KindSectionHeader, sectionHeaders, sectionRows } from './kindSections'
import { isActiveIn, useRowStatusSelect, type RowStatus } from './rowStatus'

/** Only the first this-many paint positions enroll in layout projection; rows
 *  at or past it snap into a new position instead of springing there.
 *
 *  Framer measures every enrolled node on a layout change, so enrolling all
 *  160 rows of a big sidebar would pay 160 measurements and a group-wide spring
 *  for a change whose visible effect is a handful of rows sliding by one slot.
 *  The rows below the fold are displaced too, but nobody sees them move.
 *
 *  48 rows is roughly two sidebar viewports of 56px rows: the visible
 *  displacement stays continuous (the persistent-element rule in
 *  website/AGENTS.md is about what the user can see move), while the
 *  measurement cost is bounded by this constant instead of growing with the
 *  session count. The deliberate casualty: a user scrolled deep into the list
 *  sees rows beyond the window snap rather than slide when something above them
 *  moves. A displaced row does not re-render to be measured (`RowOrderPulse`).
 *  Pinned by ChatSidebar.animCap.test.tsx and ChatSidebar.rowMemo.test.tsx. */
export const SIDEBAR_DISPLACEMENT_WINDOW = 48

/** The lane row renderers for one shell render. */
export function createLaneRows(shell: SidebarScope) {
  const { collapsedCrews, collapsedSpaces, connected, crewEnable, historyOpen, hoverPinRef, isStaleExempt, kindSections,
    listNarrowed, openHistoryPane, rowActions, rowAnimEnabled, rowMotionHeld, rowViews, setStaleExpanded, shownCrewGroups,
    shownCrewRows, sidebarRows, staleCollapseMs, staleExpanded, staticRows, toggleCrewCollapsed,
    toggleSpaceCollapsed, slotListLoading } = shell
  // The two halves render either side of the expander, so a held row crossing it
  // leaves the sub-list the anchor was measured against. Freeze the side instead.
  const holdStaleSide = (split: StaleSplit<Slot>): StaleSplit<Slot> => {
    const pin = hoverPinRef.current
    if (!pin || pin.scope !== 'list') return split
    const from = pin.staleSide ? split.fresh : split.stale
    // `pin.key` and `seenOrder` are origin-qualified (captured from
    // `data-session-row`), so every slot must be matched through
    // `sessionRowIdentity` — a raw `s.key` compare would miss a peer row and
    // collide two rows that share a raw key.
    const at = from.findIndex(s => sessionRowIdentity(s) === pin.key)
    // Absent from the side it does not belong on is the normal case, in every
    // container that does not hold the row as well as before it migrates.
    if (at < 0) return split
    const rank = new Map(pin.seenOrder.map((k, i) => [k, i]))
    const mine = rank.get(pin.key)
    if (mine == null) return split
    const to = pin.staleSide ? split.stale : split.fresh
    // Reseat by the CAPTURED order, so it returns to the position it was read at
    // rather than to the end of the half it is going back to.
    const seat = to.reduce((n, s) => {
      const r = rank.get(sessionRowIdentity(s))
      return n + (r != null && r < mine ? 1 : 0)
    }, 0)
    const seated = to.slice()
    seated.splice(Math.min(seat, seated.length), 0, from[at])
    const rest = from.filter(s => sessionRowIdentity(s) !== pin.key)
    return pin.staleSide ? { fresh: rest, stale: seated } : { fresh: seated, stale: rest }
  }

  // The row model's dormant split (inert while narrowed or under a non-date sort),
  // then the hover hold on top of it.
  const splitStale = (list: Slot[]): StaleSplit<Slot> =>
    holdStaleSide(sidebarRows.staleSplit(list, { collapseMs: staleCollapseMs, isExempt: isStaleExempt }))
  const renderStaleSection = (containerId: string, staleSlots: Slot[], depth: number, containerName?: string): React.ReactNode => {
    if (staleSlots.length === 0) return null
    const open = staleExpanded.has(containerId)
    const regionId = `stale-rows-${containerId}`
    return (
      <Fragment key={`stale-${containerId}`}>
        <StaleExpander containerId={containerId} containerName={containerName} count={staleSlots.length}
          open={open} collapseMs={staleCollapseMs} regionId={regionId}
          onToggle={() => setStaleExpanded(prev => {
            const next = new Set(prev)
            if (next.has(containerId)) next.delete(containerId); else next.add(containerId)
            return next
          })} />
        {/* The controlled region always exists so aria-controls never dangles
            in the collapsed state; only the rows are conditionally mounted. */}
        <div id={regionId} data-stale-region={containerId} hidden={!open}>{open && renderStaleRows(staleSlots, depth, containerId)}</div>
      </Fragment>
    )
  }
  /** The open sleeping rows, split by "Group by kind" like the list above them
   *  (./kindSections): its own headings, and none when they hold one kind. */
  const renderStaleRows = (staleSlots: Slot[], depth: number, containerId: string) => {
    const ordered = sectionRows(staleSlots, sidebarRows.isPinned, kindSections)
    const headers = sectionHeaders(ordered, sidebarRows.isPinned, kindSections)
    return ordered.map((s, i) => {
      const kind = headers[i]
      return (
        <Fragment key={sessionRowIdentity(s)}>
          {kind && <KindSectionHeader key={`kind-section-stale-${kind}-${containerId}`} kind={kind} />}
          {renderSessionRow(s, depth, null)}
        </Fragment>
      )
    })
  }
  // ── end stale-session collapse ─────────────────────────────────────────────

  // In-flow discovery affordance for the Older Sessions pane: a text row that
  // follows the LAST session of a lane. It triggers the same action as the
  // persistent footer, but answers a different question. The footer is a
  // structural control pinned under the scroll area for a user who already
  // knows the pane exists; this row sits where a user scanning the list runs
  // out of rows without finding their chat — which is exactly where a session
  // evicted from the open-tab list (idle eviction, restart, cleanup, a closed
  // tab) has gone. A new user has no other cue that sessions move anywhere, so
  // the row is what connects "my chat is gone" to "it is one click below".
  // Hidden while the pane is open: the pane itself is then the continuation. Hidden
  // too while chats are still loading: the list has not run out of rows yet.
  const renderOlderSessionsHint = (lane: string): React.ReactNode => {
    if (historyOpen || slotListLoading) return null
    return (
      <button
        type="button"
        data-testid={`older-sessions-hint-${lane}`}
        onClick={openHistoryPane}
        {...(readsOffline() && !connected && !shell.gatewayConnecting ? offlineProps(false, i18nT('utils.offline.list_older_sessions')) : {})}
        {...uiLocation('sessions.show-all-older')}
        className={`mt-1 mx-1 px-2 py-1.5 ${SIDEBAR_TEXT_CONTROL_CLS}`}
      >
        {i18nT('pages.chatSidebar.show_all_older_sessions')}
      </button>
    )
  }

  // scope namespaces the Framer layoutId per render location. A multi-tag slot
  // can render in several columns at once; same layoutId in one LayoutGroup
  // collides (Framer paints one, hides the rest). Distinct scope = distinct id.
  // Paint ordinal of every row this render, which decides whether the row is
  // inside SIDEBAR_DISPLACEMENT_WINDOW and so enrolled in layout projection.
  // Ordinals are keyed by (scope, row) and remembered for this render's closure.
  // Folder blocks are rendered by a CHILD (SortableFolderBlock /
  // SortableSubfolderBlock call `renderFolderBlock` from their own render), and
  // dnd-kit re-renders those children on its own, e.g. when it re-measures a
  // droppable after a row mounts. That deferred call runs after this render's
  // pass has given every row its ordinal, so a running counter would put every
  // row in the block past the window: all of them re-render with row animation
  // off, then again when the next shell render restores the real ordinals.
  // Reusing the ordinal the pass already assigned keeps the deferred render's
  // row view identical, so the rows bail out of it. `sessionRowStampCount` is
  // the running total across scopes, which is what the window counts.
  const sessionRowStamps = new Map<string, Map<string, number>>()
  let sessionRowStampCount = 0
  // The enrolled rows in paint order, filled as this pass reaches them and read
  // by `RowOrderPulse` once the lane has rendered.
  const orderPass: RowOrderPass = { enrolled: [] }
  const renderSessionRow = (s: Slot, _indent: number, dividerNext: Slot | null, scope = 'list', navScope = scope, holdContainer = navScope, conductor?: ConductorRowView, folderConductor?: boolean, crew?: CodeChannelCrewView) => {
    let scopeStamps = sessionRowStamps.get(scope)
    if (!scopeStamps) {
      scopeStamps = new Map<string, number>()
      sessionRowStamps.set(scope, scopeStamps)
    }
    const stampKey = sessionRowIdentity(s)
    let orderStamp = scopeStamps.get(stampKey)
    if (orderStamp === undefined) {
      orderStamp = Math.min(sessionRowStampCount, SIDEBAR_DISPLACEMENT_WINDOW)
      sessionRowStampCount += 1
      scopeStamps.set(stampKey, orderStamp)
      if (orderStamp < SIDEBAR_DISPLACEMENT_WINDOW) orderPass.enrolled.push([scope, stampKey].join('\u0000'))
    }
    const view = rowViews.view(s, {
      scope, navScope, holdContainer, dividerNext, conductor, folderConductor, crew,
      // staticRows (the compositor drawer) folds into the one row-animation
      // gate: projection under a WAAPI-driven ancestor mis-attributes the
      // panel's motion to the rows, so the drawer disables row animation
      // wholesale. Outside it, enroll only the first two-viewport paint
      // window: every later row shares the clamped stamp and snaps, keeping
      // Framer's projection registry bounded at every total list size.
      rowAnimEnabled: rowAnimEnabled && orderStamp < SIDEBAR_DISPLACEMENT_WINDOW && !staticRows,
      rowMotionHeld,
    })
    // Windowed: far from the viewport the row renders as a cheap stub (see
    // pages/chat/sessionRowWindow). Each window root (the lane, or one board
    // column) mounts its own first rows at once so the initial paint shows real
    // rows; the row model's `windowOf` names the rows that never stub.
    const { title, keepMounted } = rowViews.windowOf(s)
    return (
      <LaneRow key={view.identity} view={view} title={title} keepMounted={keepMounted} actions={rowActions} />
    )
  }

  // The per-machine group chrome each list lane draws: `Local` above the lane's
  // own rows, the crew groups below them. Both are null with no crew group.
  const localGroupHeader = shownCrewGroups.length > 0 ? <LocalGroupHeader /> : null
  const renderCrewGroups = (): React.ReactNode => [crewEnable.notice, ...shownCrewGroups.map(g => (
    <CrewGroupSection key={g.id} group={g} rows={shownCrewRows.get(g.id) ?? []}
      collapsed={collapsedCrews.has(g.id)} onToggle={toggleCrewCollapsed} hideWhenEmpty={listNarrowed}
      chevron={<DisclosureChevron open={!collapsedCrews.has(g.id)} size={11} />}
      onEnable={crewEnable.onEnable}
      attention={{ isRunning: sidebarRows.isRunning, connected, actions: rowActions }}
      spaces={{
        collapsed: collapsedSpaces, onToggle: toggleSpaceCollapsed,
        // A local folder's own body: connector line, inset and collapse motion.
        body: (open, children) => <FolderBody padding={FOLDER_BODY_OPEN_PADDING} open={open}><div className={FOLDER_BODY_CLS}>{children}</div></FolderBody>,
      }}
      renderRows={(rows, scope) => rows.map((s, i) => renderSessionRow(
        s, 0, rows[i + 1] ?? null, scope,
      ))} />
  ))]
  return { splitStale, renderStaleSection, renderOlderSessionsHint, renderSessionRow, localGroupHeader, renderCrewGroups, orderPass }
}

/** The rows one shell render enrolled in layout projection, in paint order. */
export interface RowOrderPass { enrolled: string[] }

/** Starts the session rows' layout spring when their order changes.
 *
 *  Framer animates a layout change only for a node it measured before the
 *  commit, and a node is measured when it re-renders. Inside a `LayoutGroup`,
 *  though, one member measuring makes every member measure. So instead of
 *  making each displaced row re-render to be measured (a New Chat at the top
 *  would re-render the whole displacement window, menus and all), this one
 *  hidden member of the rows' group re-renders, and so measures the group,
 *  exactly when the enrolled order differs from the last one: the displaced
 *  rows then spring without rendering.
 *
 *  Render it AFTER the lanes, inside the same `LayoutGroup`: it reads the order
 *  the rows rendered before it in this pass wrote into *pass*, so a folder
 *  block's rows (rendered by a child of the shell) are counted too. */
export function RowOrderPulse({ pass }: { pass: RowOrderPass }) {
  return <RowOrderPulseNode order={pass.enrolled.join('\u0001')} />
}

const RowOrderPulseNode = memo(function RowOrderPulseNode(_: { order: string }) {
  // Prints no text, but the rows it measures re-render on a language switch,
  // and the ratchet holds every memo() boundary in this file to subscribing.
  useLanguageGeneration()
  return <motion.div layout aria-hidden="true" data-row-order-pulse="" style={{ display: 'none' }} />
})

/** One session row behind its window stub, drawn again only when the row's own view
 *  changed: the lanes render on every slots frame, and a frame is about one row.
 *
 *  A windowed row also never stubs while it is the open row, which it reads from the
 *  row-status store, so a chat switch re-renders this wrapper for the two rows
 *  involved and not the lane above them. */
const LaneRow = memo(function LaneRow({ view, title, keepMounted, actions }: ComponentProps<typeof SessionRow> & Pick<ComponentProps<typeof WindowedSessionRow>, 'title' | 'keepMounted'>) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const { slot } = view
  const isOpen = useRowStatusSelect(useCallback((st: RowStatus) => isActiveIn(st, slot), [slot]))
  return (
    <WindowedSessionRow rowId={view.identity} slotKey={slot.key} navScope={view.navScope} holdContainer={view.holdContainer}
      title={title} keepMounted={keepMounted || isOpen}>
      <SessionRow view={view} actions={actions} />
    </WindowedSessionRow>
  )
}, (a, b) => a.title === b.title && a.keepMounted === b.keepMounted && a.actions === b.actions && sameRowView(a.view, b.view))

/** What `createLaneRows` hands the folder blocks and the lanes. */
export type LaneRows = ReturnType<typeof createLaneRows>

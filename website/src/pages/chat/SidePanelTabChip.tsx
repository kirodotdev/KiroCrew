/**
 * One chip on the chat side panel's tab strip.
 *
 * `TabChip` (glyph, label, badge, close control and middle-click close),
 * `DraggableTabItem` (a reorderable chip with its press-and-hold drag and its
 * close menu), `DraggablePinnedChip` (a pinned view's chip, reorderable among
 * the pinned views). `SidePanel.tsx` lays out the strip and renders these chips;
 * this module never imports it.
 */
import TabCloseMenu, { openTabCloseMenu } from '../../components/TabCloseMenu'
import { ContextMenu, ContextMenuContent, ContextMenuItem, ContextMenuTrigger } from '../../components/ui/context-menu'
import { useRef, type ReactNode } from 'react'
import { useLongPressReorder } from '../../hooks/useLongPressReorder'
import { Reorder } from 'framer-motion'
import { X } from 'lucide-react'
import type { PanelTab } from '../../hooks/usePanelTabs'
import { isEditionPanelTabKind, isPanelTabKind, usePanelTabDescriptors } from '../../hooks/panelTabRegistry'
import { appRegistryPrefetchHandlers } from '../../components/appRegistryPrefetch'
import { i18nT } from '../../i18n/t'
import { usePaneOnline } from '../../lib/offlineReading'
import { offlineProps } from '../../utils/offline'
import { forwardUiLocation } from '../../uiLocations/uiLocation'
import { iconForKind } from './SidePanelTabIcons'
import { TAB_CHIP_ID_ATTR, TerminalTabTitle } from './SidePanelTabNav'

/** One reorderable chip in the dynamic half of the strip.
 *
 *  A component rather than inline JSX inside the map: each chip owns its own
 *  long-press drag state, and a hook cannot be called from a loop. */
function DraggableTabItem({ tab, active, separator, instantLayout, onSelect, onClose, onCloseDirect, closeOthersDisabled, closeRightDisabled, onCloseOthers, onCloseRight, onCloseAll }: {
  tab: PanelTab
  active: boolean
  separator: boolean
  /** Skip the layout spring while the panel is being resized — see the caller. */
  instantLayout: boolean
  onSelect: () => void
  /** The close-menu's "Close" item: shares the batch path with the other menu
   *  items so a last-copy/unsaved file is still confirmed. */
  onClose: () => void
  /** The chip's × (and middle-click): closes this one tab, asking first
   *  through the tab's own panel guard when it has one (`closeTabFromChip`). */
  onCloseDirect: () => void
  closeOthersDisabled: boolean
  closeRightDisabled: boolean
  onCloseOthers: () => void
  onCloseRight: () => void
  onCloseAll: () => void
}) {
  // Same hold as the terminal strip: move to reorder, lift in place for the menu.
  const { itemProps, dragging } = useLongPressReorder({ onHoldRelease: openTabCloseMenu })
  return (
    <TabCloseMenu closeOthersDisabled={closeOthersDisabled} closeRightDisabled={closeRightDisabled}
      onClose={onClose} onCloseOthers={onCloseOthers} onCloseRight={onCloseRight} onCloseAll={onCloseAll}
      // Batches act on dynamic tabs only; the note says the fixed views stay.
      keepNote={i18nT('components.tabCloseMenu.fixed_views_stay_open')}>
    <Reorder.Item
      value={tab}
      {...itemProps}
      // The close menu's trigger: a menu press anywhere on it starts a guarded
      // close, so an open thread popover leaves it to that guard.
      data-tab-menu-trigger=""
      // The ring is the only feedback a press-and-hold gets before the finger
      // moves; without it an armed drag looks identical to a missed one.
      className={`relative shrink-0 list-none rounded-t-md rounded-b-none ${dragging ? 'ring-1 ring-accent' : ''}`}
      // Reorder.Item's layout prop can't be disabled (true | "position"
      // only) — instead make the layout correction instant while resizing so
      // chips track the panel edge 1:1. Otherwise use a tight spring (high
      // stiffness, near-critical damping) so the reorder shuffle snaps into
      // place instead of floating.
      transition={instantLayout ? { duration: 0 } : { type: 'spring', stiffness: 700, damping: 45 }}
    >
      {separator && (
        // Centered in the group's gap-2.
        <span aria-hidden="true" className="absolute -left-[4.5px] top-1/2 -translate-y-1/2 w-px h-4 bg-border" />
      )}
      <TabChip chipId={tab.id} tab={tab} active={active} onSelect={onSelect} onClose={onCloseDirect} />
    </Reorder.Item>
    </TabCloseMenu>
  )
}

/** One reorderable chip in the pinned block (Changes / Artifacts / Files).
 *
 *  The dynamic chip's drag, so a mouse or pen drags on press and a touch after
 *  a hold. A pinned view cannot be closed, so its menu holds only Reset tab
 *  order, the way back from an accidental drag. It opens on right-click, or on
 *  a touch hold lifted in place, as the dynamic chip's close menu does. The
 *  value is the view's id, which is what the stored order
 *  (`pinnedViewOrder.ts`) holds. */
function DraggablePinnedChip({ tab, active, instantLayout, orderChanged, onSelect, onResetOrder }: {
  tab: PanelTab
  active: boolean
  /** Skip the layout spring while the panel is being resized, as the dynamic chips do. */
  instantLayout: boolean
  /** The block is in a dragged order; Reset tab order is disabled otherwise. */
  orderChanged: boolean
  onSelect: () => void
  onResetOrder: () => void
}) {
  const { itemProps, dragging } = useLongPressReorder({ onHoldRelease: openTabCloseMenu })
  // The pointer that started the current drag. A touch hold lifted in place
  // opens the menu while `dragging` is still true, so only a mouse or pen
  // drag may hold the menu shut.
  const dragPointer = useRef<string | null>(null)
  return (
    <ContextMenu>
      <ContextMenuTrigger asChild>
        <Reorder.Item
          as="div"
          value={tab.id}
          {...itemProps}
          onPointerDown={e => { dragPointer.current = e.pointerType; itemProps.onPointerDown(e) }}
          // A right-click during a mouse drag would open the menu over the chip
          // being dragged, so it is swallowed until the drop. A Ctrl+click is
          // let through: macOS sends it as a primary press, which arms the
          // drag, and then asks for the menu with it. A touch needs no guard
          // here: `useLongPressReorder` swallows Android's long-press
          // `contextmenu` for the whole touch.
          onContextMenu={e => { if (dragging && dragPointer.current !== 'touch' && !e.ctrlKey) e.preventDefault() }}
          data-testid={`side-panel-pinned-chip-${tab.id}`}
          data-dragging={dragging ? 'true' : undefined}
          className={`relative shrink-0 rounded-t-md rounded-b-none ${dragging ? 'ring-1 ring-accent' : ''}`}
          transition={instantLayout ? { duration: 0 } : { type: 'spring', stiffness: 700, damping: 45 }}
        >
          <TabChip chipId={tab.id} tab={tab} active={active} closable={false} pinned onSelect={onSelect} onClose={() => {}} />
        </Reorder.Item>
      </ContextMenuTrigger>
      <ContextMenuContent className="min-w-[190px]">
        <ContextMenuItem className="[@media(pointer:coarse)]:min-h-11" disabled={!orderChanged} onSelect={onResetOrder}>
          {i18nT('pages.chat.sidePanel.reset_tab_order')}
        </ContextMenuItem>
      </ContextMenuContent>
    </ContextMenu>
  )
}

function TabChip({ chipId, tab, active, onSelect, onClose, closable = true, pinned = false, host = false, icon, badge, testId, uiLocationId }: {
  /** The tab's id, read by the strip's reveal and the menu's re-reveal to find this chip. */
  chipId?: string
  /** A stored tab, or — for the host's leading tab — just a title: that chip has
   *  no `kind` (it is not a `PanelTab`) and brings its own `icon`. */
  tab: Pick<PanelTab, 'title'> & Partial<Pick<PanelTab, 'kind' | 'sessionId' | 'path'>>
  active: boolean; onSelect: () => void; onClose: () => void; closable?: boolean; pinned?: boolean
  /** A host-owned leading chip: always labelled like a document tab, but named
   *  (aria-label) like a pinned view, since it is the strip's own navigation. */
  host?: boolean
  /** Overrides the kind-derived glyph. Required when `tab.kind` is absent. */
  icon?: ReactNode
  /** Count / status pill rendered after the label. */
  badge?: ReactNode
  testId?: string
  /** A host chip's find_ui location (a `SidePanel` segment), put on the chip. */
  uiLocationId?: string
}) {
  // App-tab glyphs come from the manifest descriptor (resolved by name); a built-in
  // reads KIND_ICON. Reuses the shared ['apps'] query, so no extra fetch.
  const panelTabDescriptors = usePanelTabDescriptors()
  const glyph = icon ?? (tab.kind ? iconForKind(tab.kind, panelTabDescriptors) : null)
  const paneOnline = usePaneOnline()
  const liveTerminal = tab.kind === 'terminal' && !!tab.sessionId
  // Every chip shows its label, pinned views (Changes / Artifacts / Files)
  // included: an icon-only pinned chip leaves a first-time user guessing which
  // glyph is Files. On a strip too narrow for three labels an inactive pinned
  // chip drops to its icon (`side-tab-pinned-idle`, index.css) so none of the
  // three scrolls out of view.
  const narrowIconOnly = pinned && !active
  return (
    <div
      role="tab"
      {...{ [TAB_CHIP_ID_ATTR]: chipId }}
      {...forwardUiLocation<HTMLDivElement>(uiLocationId)}
      aria-selected={active}
      tabIndex={0}
      // An app's own tab mounts its bundle, which needs the app registry. An
      // edition tab renders its own component and never reads it.
      {...(tab.kind && isPanelTabKind(tab.kind) && !isEditionPanelTabKind(tab.kind) ? appRegistryPrefetchHandlers : undefined)}
      onClick={onSelect}
      // Guard on e.target so Enter/Space on the nested transfer/close buttons
      // activates them natively instead of also selecting the tab.
      onKeyDown={(e) => { if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); onSelect() } }}
      // Chromium on Windows enters middle-click autoscroll on the middle-button
      // MOUSEDOWN when the target sits in a scroll container, and once it does,
      // `auxclick` never reaches the page, so the close below never runs. Each
      // tab group is `overflow-x-auto` (which computes overflow-y to auto too),
      // and the active chip's corner pieces (`.side-tab-active::before/::after`,
      // bottom:-1px in index.css) overflow its group by 1px, so the group
      // holding the ACTIVE chip is always scrollable: middle-clicking a file tab
      // while a file tab is active opened autoscroll instead of closing (#9406).
      // Cancelling mousedown is the only place that stops it, the same guard the
      // chat sidebar rows carry (SessionRow.tsx). Every chip, closable or not: a
      // pinned chip has no middle-button behaviour to keep. Middle button only:
      // the primary button's pointer sequence belongs to the reorder drag.
      onMouseDownCapture={(e) => { if (e.button === 1) e.preventDefault() }}
      onAuxClick={(e) => { if (closable && e.button === 1) { e.preventDefault(); onClose() } }}
      // Pinned and host chips carry an explicit accessible name, so a badge
      // after the label never becomes part of the tab's name.
      aria-label={pinned || host ? tab.title : undefined}
      // Labeled chips CSS-truncate at max-w-[240px], so the hover tooltip is
      // the only way to read a long title in full (e.g. an MCP app's
      // server/tool identity).
      // A file/diff/folder tab's label is only `basename(path)`, so a deep tree
      // and two same-named files in different directories are indistinguishable
      // from the label alone — prefer the full path whenever the tab carries
      // one, and fall back to the title for the tabs that have none (terminal,
      // app, pinned views).
      title={tab.path ?? tab.title}
      data-testid={testId}
      // Browser-tab chip: 32px tall, top corners only (8px), bottom edge fused
      // into the panel body. Active = the body's own background (--bg) plus a
      // top/side hairline (--border, bottom open) so the silhouette survives a
      // custom theme where --bg and --bg-elevated are equal; the ::before/::after
      // corner pieces carry a matching 1px arc in their gradient, so the hairline
      // FOLLOWS the outward curve instead of running straight through it (see
      // .side-tab-active in index.css). Inactive = muted text with a hover wash.
      // This deliberately supersedes the earlier Figma "Side Navigation" pill
      // spec (28px, 6px all-corner radius, --border active fill).
      // The keyboard ring is drawn inset: each chip group is an unpadded
      // horizontal scroller, which clips an outset ring.
      className={`${narrowIconOnly ? 'side-tab-pinned-idle ' : ''}group relative isolate flex items-center gap-1 h-8 rounded-t-md rounded-b-none border cursor-pointer shrink-0 select-none transition-colors focus-visible:outline-offset-[-2px] ${
        `max-w-[240px] ${closable ? 'pl-2 pr-1' : 'px-2'}`
      } ${
        active ? 'side-tab-active bg-bg text-accent border-x-border border-t-border border-b-transparent' : 'side-tab-inactive border-transparent text-muted hover:text-text'
      }`}
    >
      <span className="shrink-0">{glyph}</span>
      <span className="side-tab-label min-w-0 text-[12px] truncate text-left">
        {tab.kind === 'terminal' && tab.sessionId
          ? <TerminalTabTitle sessionId={tab.sessionId} fallback={tab.title} />
          : tab.title}
      </span>
      {badge != null && (
        <span className="side-tab-badge shrink-0" data-testid={testId ? `${testId}-badge` : undefined}>{badge}</span>
      )}
      {closable && (
        <div className="flex items-center gap-0.5 shrink-0">
          {/* A terminal tab's close stops its shell on the gateway, so an
              embedded pane offline holds it; other tabs close locally. */}
          <button
            onClick={(e) => { e.stopPropagation(); onClose() }}
            data-guarded-close=""
            className={`shrink-0 -ml-0.5 flex items-center justify-center w-[18px] h-[18px] rounded-full transition-all bg-transparent border-none cursor-pointer text-muted hover:text-text hover:bg-bg-hover ${active ? 'opacity-70' : 'opacity-0 group-hover:opacity-70 [@media(hover:none)]:opacity-70 group-focus-within:opacity-70'}`}
            title={i18nT('pages.chat.sidePanel.close_tab')}
            aria-label={i18nT('pages.chat.sidePanel.close_tab')}
            {...(liveTerminal && !paneOnline ? offlineProps(false, i18nT('utils.offline.close_sessions')) : {})}
          >
            <X size={12} />
          </button>
        </div>
      )}
    </div>
  )
}

// The strip in `SidePanel.tsx` renders these.
export { DraggablePinnedChip, DraggableTabItem, TabChip }

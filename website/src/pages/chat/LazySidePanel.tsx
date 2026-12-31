/**
 * The side panel, loaded with its first mount instead of with the dashboard.
 *
 * The panel and its tab bodies (activity views, pull requests, side chat,
 * documents, app tabs) are a large part of the first load, and the first
 * screen draws none of them until the panel opens. The chunk is fetched only
 * when a panel first mounts; nothing fetches it ahead of time.
 *
 * While it loads, the panel's frame stands at the size the panel will take
 * (`useSidePanelSize`, the same hook the panel sizes itself with), with the
 * panel's own skeleton inside: the chat beside it never moves twice.
 *
 * Key presses aimed at a closed panel are kept as props (`sideTerminalAsk`)
 * and answered by the panel once it mounts, so a first press still lands.
 */
import { useLayoutEffect, useSyncExternalStore, type ComponentProps, type ReactNode } from 'react'
import type SidePanelComponent from './SidePanel'
import { lazyRetry } from '../../components/lazyRetry'
import { ContentSkeleton } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { useSidePanelSize } from './useSidePanelSize'

// The sizes and layout helpers the hosts read, without the panel itself.
export { CHAT_PANE_MIN_W, SIDE_PANEL_MIN_W, SIDE_PANEL_RESERVED_W, sidePanelFillWidth } from './useSidePanelSize'

type SidePanelProps = ComponentProps<typeof SidePanelComponent>

// Keep the frame around both loading and failure, but let the loaded panel
// own its sizing. Every mounted host observes successful retries too.
// The frame is one element for the panel's whole life, so the panel never
// remounts. It lets go of its size only once the loaded panel has committed
// inside it (a layout effect, before paint). Flipped as the chunk arrives,
// the still-suspended skeleton would paint unsized for a frame.
let panelLoaded = false
const panelListeners = new Set<() => void>()
function subscribePanelLoaded(listener: () => void) {
  panelListeners.add(listener)
  return () => { panelListeners.delete(listener) }
}
const isPanelLoaded = () => panelLoaded
function markPanelLoaded() {
  if (panelLoaded) return
  panelLoaded = true
  for (const listener of panelListeners) listener()
}
const loadSidePanel = () => import('./SidePanel').then(({ default: Panel }) => ({
  default: function MountedSidePanel(props: SidePanelProps) {
    useLayoutEffect(markPanelLoaded, [])
    return <Panel {...props} />
  },
}))

// A chunk that fails to load shows its notice where the panel would be, with Try Again.
// No hand-off: the chat composer beside the panel may hold an unsent draft.
const LoadedSidePanel = lazyRetry(loadSidePanel, {
  layout: 'block',
  title: () => i18nT('pages.chat.sidePanel.load_failed'),
  scope: 'side-panel',
  askAgent: false,
})

/**
 * The panel's frame at its own size, holding the skeleton or failure notice.
 * Once the panel has loaded, or while it is hidden, the frame draws no box
 * (`display: contents`) and the panel sizes itself in the same place.
 */
function SidePanelFrame({ sized, slot, slotOwner, persistSlot, widthKey, defaultWidth, extraReserveW = 0, canDockBottom = true, expanded, fillWidth, children }: SidePanelProps & { sized: boolean, children: ReactNode }) {
  const { rootRef, isBottom, effectiveWidth, effectiveHeight, dimTransition } = useSidePanelSize({
    slot, slotOwner, persistSlot, widthKey, defaultWidth, extraReserveW, canDockBottom, expanded, fillWidth,
  })
  if (!sized) return <div className="contents">{children}</div>
  return (
    <div
      ref={rootRef}
      data-testid="side-panel-loading"
      data-dock={isBottom ? 'bottom' : 'right'}
      className={`shrink-0 flex flex-col bg-bg overflow-hidden relative p-3 ${isBottom ? 'min-w-0 w-full border-t border-border' : 'min-h-0 mt-0 mb-2 border-l border-t border-b border-border rounded-l-xl'}`}
      style={isBottom
        ? { height: effectiveHeight, maxHeight: '85vh', width: '100%', ...dimTransition }
        : { width: effectiveWidth, maxWidth: '100vw', ...dimTransition }}
    >
      {children}
    </div>
  )
}

export default function LazySidePanel(props: SidePanelProps) {
  const loaded = useSyncExternalStore(subscribePanelLoaded, isPanelLoaded, isPanelLoaded)
  return (
    <SidePanelFrame {...props} sized={!loaded && !props.panelHidden}>
      <LoadedSidePanel {...props} loading={props.panelHidden ? null : <div aria-busy="true"><ContentSkeleton rows={8} /></div>} />
    </SidePanelFrame>
  )
}

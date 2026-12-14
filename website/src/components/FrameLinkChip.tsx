import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ExternalLink } from 'lucide-react'

import { Btn } from './ui'
import { OverlayPortal, useCloseWhenCrewHidden } from './overlayRoot'
import { usePreviewScrollDismiss } from './usePreviewScrollDismiss'
import { i18nT } from '../i18n/t'
import { resolveInternalNav } from '../utils/internalNav'
import { surfaceLabel } from '../surfaces/registry'
import { BUILTIN_SURFACE_NAV, CAPABILITY_SUB_ITEM_NAV } from '../surfaces/surfaceData'
import { EXTRA_PAGES, EXTRA_PAGE_TITLE_KEY } from './commandPalette/providers/pagesData'

const CHIP_LAYER = 10000
const MAX_LAYER = 2147483647
/** Height the button needs, with the screen-edge margin. */
const CHIP_ROOM = 40
/** How far the button sits in from the frame's edges when it has to sit inside. */
const INSET = 8
/** Width of the ring round the frame, drawn just outside it. */
const RING = 2

type Side = 'above' | 'below' | 'inside'
type Vertical = { top: number } | { bottom: number }
type Place = {
  side: Side
  style: Vertical & { right: number; zIndex: number }
  /** The ring drawn round the part of the frame that shows, while the button shows. */
  ring: { left: number; top: number; width: number; height: number; zIndex: number }
}

/**
 * Corners squared where the button meets the frame, so outside the frame it
 * reads as a tab of it rather than a pill floating beside it.
 */
const SIDE_SHAPE: Record<Side, string> = {
  above: 'rounded-b-none',
  below: 'rounded-t-none',
  inside: '',
}
/**
 * The focus ring is drawn inside the button: the button takes focus as it
 * appears, and the usual ring outside it would round the squared corners off
 * and spill onto the frame.
 */
const INNER_RING = 'focus-visible:outline-offset-[-3px] focus-visible:outline-accent-fg'

/**
 * The box the frame shows in: the window, cut by each scrolling box holding it.
 * A box that only hides overflow is skipped, since it cannot cut the overlay.
 */
function shownIn(frame: HTMLIFrameElement): { top: number; right: number; bottom: number; left: number } {
  const box = { top: 0, right: window.innerWidth, bottom: window.innerHeight, left: 0 }
  for (let el = frame.parentElement; el; el = el.parentElement) {
    const { overflow, overflowX, overflowY } = getComputedStyle(el)
    if (![overflow, overflowX, overflowY].some((o) => /\b(auto|scroll)\b/.test(o ?? ''))) continue
    const r = el.getBoundingClientRect()
    box.top = Math.max(box.top, r.top)
    box.right = Math.min(box.right, r.right)
    box.bottom = Math.min(box.bottom, r.bottom)
    box.left = Math.max(box.left, r.left)
  }
  return box
}

/**
 * The chip's place: touching the asking frame's top edge at its right corner,
 * outside the frame, so it hides none of what the frame draws and reads as
 * attached to it. Under the frame's bottom edge when there is no room above it,
 * and inside the top right corner of the part of the frame that shows, inset,
 * only when there is room on neither side. Room is counted inside the box the
 * frame shows in, not the window. A ring round the frame, just outside it and cut
 * to the box it shows in, says which frame the button is for; outside, the
 * button sits on that ring as a tab. It sits one layer above the frame and every box
 * holding it: a hover card or a message action popover sits far above the usual
 * overlays, so a fixed layer would draw the chip under the card it belongs to.
 */
function placeOf(frame: HTMLIFrameElement): Place {
  const rect = frame.getBoundingClientRect()
  const shown = shownIn(frame)
  const shownRight = Math.min(rect.right, shown.right)
  const rightAt = (inset: number) =>
    Math.max(8, Math.min(window.innerWidth - shownRight + inset, window.innerWidth - 120))
  let vertical: Vertical
  let side: Side
  let right = rightAt(0)
  if (rect.top - shown.top >= CHIP_ROOM) {
    side = 'above'
    vertical = { bottom: window.innerHeight - rect.top }
  } else if (shown.bottom - rect.bottom >= CHIP_ROOM) {
    side = 'below'
    vertical = { top: rect.bottom }
  } else {
    side = 'inside'
    const top = Math.max(rect.top, shown.top) + INSET
    vertical = { top: Math.max(8, Math.min(top, Math.min(rect.bottom, shown.bottom) - 48)) }
    right = rightAt(INSET)
  }
  let layer = 0
  for (let el: Element | null = frame; el; el = el.parentElement) {
    const z = Number.parseInt(getComputedStyle(el).zIndex, 10)
    if (z > layer) layer = z
  }
  const zIndex = Math.min(Math.max(CHIP_LAYER, layer + 1), MAX_LAYER)
  const left = Math.max(shown.left, rect.left - RING)
  const top = Math.max(shown.top, rect.top - RING)
  const width = Math.max(0, Math.min(shown.right, rect.right + RING) - left)
  const height = Math.max(0, Math.min(shown.bottom, rect.bottom + RING) - top)
  return { side, style: { ...vertical, right, zIndex }, ring: { left, top, width, height, zIndex } }
}

/**
 * The name the dashboard gives the page at `path` (an in-app path from
 * `resolveInternalNav`): its rail label, its Customize tab, or its Search
 * Everywhere title. Null for a page none of them names.
 */
function pageNameOf(path: string): string | null {
  const { pathname, searchParams } = new URL(path, window.location.origin)
  const extra = EXTRA_PAGES.find((p) => p.route === pathname)
  if (extra) return i18nT(EXTRA_PAGE_TITLE_KEY[extra.key])
  if (pathname === '/capabilities') {
    const tab = CAPABILITY_SUB_ITEM_NAV.find((t) => t.tab === searchParams.get('tab'))
    if (tab) return surfaceLabel(tab)
  }
  // A settings sub-page or one artifact is still under its section's name.
  const section = `/${pathname.split('/')[1]}`
  const surface = Object.values(BUILTIN_SURFACE_NAV).find((s) => s.route === section)
  return surface ? surfaceLabel(surface) : null
}

function labelOf(url: URL, path: string | null): string {
  if (path === null) return i18nT('hooks.frameLinkBridge.openHost', { host: url.host })
  if (path === '/chat' || path.startsWith('/chat?')) return i18nT('hooks.frameLinkBridge.openChat')
  const page = pageNameOf(path)
  return page === null ? i18nT('hooks.frameLinkBridge.openPage') : i18nT('hooks.frameLinkBridge.openNamedPage', { page })
}

/**
 * "Open <host>": the one way out for a link whose click the dashboard cannot tie
 * to the frame that asks for it (see `useFrameLinkBridge`).
 *
 * A click on this button is the person's own click in the dashboard, so the open
 * it makes borrows nobody's. The full URL is the title, so it shows on hover, as
 * on the link itself. The button takes focus when it appears, so a keyboard user
 * presses Enter again to open. It has no timer, so a slow reader does not lose
 * it: it stays until Escape, any other click or key, a scroll that moves the frame
 * or a window resize (it is placed by the frame, so it cannot follow either), or
 * its Crew being hidden. It does follow the frame changing size.
 *
 * A link the click opens in this window (`inPlace`) is named by where it goes
 * ("Open chat", "Open Schedule"), since the host is the dashboard's own address
 * and says nothing.
 */
export function FrameLinkChip({ url, frame, onOpen, onDismiss, inPlace = false }: {
  url: string
  frame: HTMLIFrameElement
  onOpen: () => void
  onDismiss: () => void
  inPlace?: boolean
}) {
  const ref = useRef<HTMLButtonElement | null>(null)
  const [place, setPlace] = useState(() => placeOf(frame))
  const [follows, setFollows] = useState(0)
  const dismissRef = useRef(onDismiss)
  dismissRef.current = onDismiss
  // A switch to a remote Crew hides this layer but not its window listeners, and a
  // link asked for on this Crew must not open from there: the button goes.
  useCloseWhenCrewHidden(true, onDismiss)
  // A frame that changes size on its own (a hover card resizing, a widget
  // loading more rows) moves its edge, so the button is placed again.
  useLayoutEffect(() => {
    setPlace(placeOf(frame))
    if (typeof ResizeObserver === 'undefined') return
    const watch = new ResizeObserver(() => {
      setPlace(placeOf(frame))
      setFollows((n) => n + 1)
    })
    watch.observe(frame)
    return () => watch.disconnect()
  }, [frame, url])
  // A chat transcript beside the frame scrolls on every streamed line, so only a
  // scroll that moves the frame from where the button last followed it counts.
  usePreviewScrollDismiss(true, () => frame, onDismiss, follows)
  useEffect(() => {
    ref.current?.focus({ preventScroll: true })
    const dismiss = () => dismissRef.current()
    const elsewhere = (e: Event) => {
      if (!(e.target instanceof Node) || !ref.current?.contains(e.target)) dismiss()
    }
    const opts = { capture: true, passive: true } as const
    window.addEventListener('pointerdown', elsewhere, opts)
    window.addEventListener('keydown', elsewhere, opts)
    return () => {
      window.removeEventListener('pointerdown', elsewhere, opts)
      window.removeEventListener('keydown', elsewhere, opts)
    }
  }, [url])
  const target = new URL(url)
  const path = inPlace ? resolveInternalNav(url, [target.origin]) : null
  const label = labelOf(target, path)
  return (
    <OverlayPortal>
      <div
        aria-hidden="true"
        data-frame-link-chip-ring=""
        className="pointer-events-none fixed box-border border-2 border-accent"
        style={place.ring}
      />
      <Btn
        ref={ref}
        type="button"
        primary
        data-frame-link-chip=""
        title={url}
        className={`fixed max-w-[min(32rem,calc(100vw-16px))] hover:shadow-none ${INNER_RING} ${SIDE_SHAPE[place.side]}`}
        style={place.style}
        onClick={onOpen}
        onKeyDown={(e) => { if (e.key === 'Escape') onDismiss() }}
      >
        {path === null && <ExternalLink size={14} aria-hidden="true" />}
        <span className="truncate">{label}</span>
      </Btn>
    </OverlayPortal>
  )
}

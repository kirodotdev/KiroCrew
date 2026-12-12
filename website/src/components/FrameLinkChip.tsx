import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ExternalLink } from 'lucide-react'

import { Btn } from './ui'
import { OverlayPortal, useCloseWhenCrewHidden } from './overlayRoot'
import { usePreviewScrollDismiss } from './usePreviewScrollDismiss'
import { i18nT } from '../i18n/t'
import { resolveInternalNav } from '../utils/internalNav'

const CHIP_LAYER = 10000
const MAX_LAYER = 2147483647

/**
 * The chip's place: the asking frame's top right corner, kept on screen, one
 * layer above the frame and every box holding it. A hover card or a message
 * action popover sits far above the usual overlays, so a fixed layer would
 * draw the chip under the card it belongs to.
 */
function placeOf(frame: HTMLIFrameElement): { top: number; right: number; zIndex: number } {
  const rect = frame.getBoundingClientRect()
  const top = Math.max(8, Math.min(rect.top + 8, window.innerHeight - 48))
  const right = Math.max(8, Math.min(window.innerWidth - rect.right + 8, window.innerWidth - 120))
  let layer = 0
  for (let el: Element | null = frame; el; el = el.parentElement) {
    const z = Number.parseInt(getComputedStyle(el).zIndex, 10)
    if (z > layer) layer = z
  }
  return { top, right, zIndex: Math.min(Math.max(CHIP_LAYER, layer + 1), MAX_LAYER) }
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
 * or a resize (it is placed by the frame, so it cannot follow either), or its Crew
 * being hidden.
 *
 * A link the click opens in this window (`inPlace`) is named by where it goes,
 * since the host is the dashboard's own address and says nothing.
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
  const dismissRef = useRef(onDismiss)
  dismissRef.current = onDismiss
  // A switch to a remote Crew hides this layer but not its window listeners, and a
  // link asked for on this Crew must not open from there: the button goes.
  useCloseWhenCrewHidden(true, onDismiss)
  useLayoutEffect(() => { setPlace(placeOf(frame)) }, [frame, url])
  // A chat transcript beside the frame scrolls on every streamed line, so only a
  // scroll that moves the frame (or a resize) takes the button away.
  usePreviewScrollDismiss(true, () => frame, onDismiss)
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
  const label = path === null
    ? i18nT('hooks.frameLinkBridge.openHost', { host: target.host })
    : i18nT(path === '/chat' || path.startsWith('/chat?') ? 'hooks.frameLinkBridge.openChat' : 'hooks.frameLinkBridge.openPage')
  return (
    <OverlayPortal>
      <Btn
        ref={ref}
        type="button"
        primary
        data-frame-link-chip=""
        title={url}
        className="fixed max-w-[min(32rem,calc(100vw-16px))] shadow-lg"
        style={{ top: place.top, right: place.right, zIndex: place.zIndex }}
        onClick={onOpen}
        onKeyDown={(e) => { if (e.key === 'Escape') onDismiss() }}
      >
        {path === null && <ExternalLink size={14} aria-hidden="true" />}
        <span className="truncate">{label}</span>
      </Btn>
    </OverlayPortal>
  )
}

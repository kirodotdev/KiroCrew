/**
 * The grip at the icon's lower right edge: dragged outward it makes the icon
 * larger, inward smaller, while the icon stays centered where it is (`iconSizer.ts`). It shows
 * with the pointer on the icon and for a key's focus (desktopAgentIsland.css), and is a slider
 * for the keys, after the icon in their order. A double press gives the usual size back.
 *
 * What is pressed here is never pressed on the icon under it. The first press on a panel
 * without the keys starts a drag too: the page gets no event of that press itself, only where
 * it was (`onFirstClick`), and the keys it brought go back as it ends.
 *
 * A drag is read in the screen's coordinates, since the window moves under the pointer as it
 * takes the room of the largest icon.
 */
import { MoveDiagonal2 } from 'lucide-react'
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react'
import { desktopAgentBridge } from '../../hooks/useDesktopAgent'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { i18nT } from '../../i18n/t'
import { GRIP_ATTR } from './desktopAgentActs'
import { createIconSizer, type IconSizer, type IconSizes } from './iconSizer'
import { pageZoom } from './useIslandWindow'
import type { LendKeys } from './useKeysBack'

/** How far a press moves, in points, before it is a drag. */
const DRAG_FROM = 3
/** The longest time between the ends of a double press, in ms. */
const DOUBLE_MS = 500
/** How much wider an arrow key makes the icon. */
const STEP = 8
/** How far the grip goes right and down, together, for each pixel of the icon's width: the
 *  icon's middle and top stay, and the grip is on its round, halfway between right and down. */
const GRIP_WAY = 0.5 + Math.SQRT1_2

interface Press {
  /** Where it went down on the screen, and the page's zoom then. */
  from: { x: number; y: number; zoom: number }
  /** The size it had, once the press is a drag. */
  size: number | null
  /** Gives back the keys that the press brought. */
  giveBack: ReturnType<LendKeys> | null
}

export function IconGrip({ sizes, retell, inView, lendKeys, onSize }: {
  sizes: IconSizes
  retell: () => Promise<void>
  inView: boolean
  lendKeys: LendKeys
  /** The icon is drawn at another size. */
  onSize: () => void
}) {
  const bridge = desktopAgentBridge()
  const grip = useRef<HTMLDivElement | null>(null)
  const sizer = useRef<IconSizer | null>(null)
  const press = useRef<Press | null>(null)
  const [drawn, setDrawn] = useState({ size: sizes.size, most: sizes.most })
  const [going, setGoing] = useState(false)

  // The first size is drawn before the panel measures anything.
  useLayoutEffect(() => {
    const own = createIconSizer({
      icon: grip.current!.parentElement!,
      sizes,
      keep: next => bridge?.keepIconSize?.(next),
      retell,
      drew: (size, most) => { setDrawn(was => (was.size === size && was.most === most ? was : { size, most })); onSize() },
      going: setGoing,
    })
    sizer.current = own
    own.place()
    window.addEventListener('resize', own.place)
    return () => window.removeEventListener('resize', own.place)
  }, [bridge, sizes, retell, onSize])

  /** The press and the change of size are over. *undo*: the icon has the size from before. */
  const finish = useCallback((undo = false) => {
    const was = press.current
    press.current = null
    sizer.current?.end(undo)
    // Escape was one more press.
    was?.giveBack?.(undo ? 1 : 0)
    return was
  }, [])

  useEffect(() => {
    let pressedAt = -Infinity
    const at = (e: PointerEvent) => ({ x: e.screenX, y: e.screenY, zoom: pageZoom() })
    const down = (e: PointerEvent) => {
      if (e.button === 0 && e.target instanceof Node && grip.current?.contains(e.target)) press.current = { from: at(e), size: null, giveBack: null }
    }
    const up = () => {
      if (!press.current) return
      const dragged = finish()?.size != null
      const now = Date.now()
      const again = !dragged && now - pressedAt < DOUBLE_MS
      pressedAt = dragged || again ? -Infinity : now
      if (again) sizer.current?.reset()
    }
    const move = (e: PointerEvent) => {
      const now = press.current
      const own = sizer.current
      if (!now || !own) return
      // Its end was not heard, or it is a first press of another button, which the app does not name.
      if (!(e.buttons & 1)) { finish(); return }
      // It is the grip's until it comes up, wherever it goes.
      if (!grip.current?.hasPointerCapture?.(e.pointerId)) grip.current?.setPointerCapture?.(e.pointerId)
      const x = e.screenX - now.from.x
      const y = e.screenY - now.from.y
      if (now.size === null) {
        if (Math.hypot(x, y) < DRAG_FROM) return
        now.size = own.size()
        own.begin()
      }
      own.step(now.size + (x + y) / now.from.zoom / GRIP_WAY)
    }
    const lost = () => { finish() }
    const told = new AbortController()
    const heard = { capture: true, signal: told.signal }
    window.addEventListener('pointerdown', down, heard)
    window.addEventListener('pointermove', move, heard)
    // The keys go back after a press of any button; only the first one counts for a double press.
    window.addEventListener('pointerup', e => { if (e.button === 0) up(); else if (press.current) finish() }, heard)
    window.addEventListener('pointercancel', lost, heard)
    window.addEventListener('lostpointercapture', lost, heard)
    const offFirst = bridge?.onFirstClick?.(({ down: isDown, x, y }) => {
      if (!isDown) up()
      else if (grip.current?.contains(document.elementFromPoint(x, y))) {
        const zoom = pageZoom()
        press.current = { from: { x: window.screenX + x * zoom, y: window.screenY + y * zoom, zoom }, size: null, giveBack: lendKeys() }
      }
    })
    // Told of a display that changed under it, too.
    const offShown = bridge?.onPanelShown?.(lost)
    return () => { told.abort(); offFirst?.(); offShown?.() }
  }, [bridge, finish, lendKeys])
  useEffect(() => { if (!inView) finish() }, [inView, finish])
  useEscapeLayer(going, () => { finish(true); return 'take' }, ESCAPE_PRIORITY.overlay)

  const onKeyDown = (e: KeyboardEvent) => {
    const own = sizer.current
    if (!own || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return
    const larger = e.key === 'ArrowUp' || e.key === 'ArrowRight'
    let to: number
    if (larger || e.key === 'ArrowDown' || e.key === 'ArrowLeft') to = own.size() + (larger ? STEP : -STEP)
    else if (e.key === 'Home') to = sizes.least
    else if (e.key === 'End') to = own.most()
    else return
    e.preventDefault()
    e.stopPropagation()
    if (press.current) return
    own.begin()
    own.step(to)
  }
  const letGo = () => { if (!press.current) finish() }
  const label = i18nT('desktopAgent.icon_size')

  return (
    <div
      ref={grip}
      role="slider"
      tabIndex={0}
      aria-label={label}
      title={label}
      aria-valuemin={sizes.least}
      aria-valuemax={drawn.most}
      aria-valuenow={drawn.size}
      // The keys stay where they are.
      onMouseDown={e => e.preventDefault()}
      onKeyDown={onKeyDown}
      onKeyUp={letGo}
      onBlur={letGo}
      className="absolute z-20 flex cursor-nwse-resize touch-none items-center justify-center rounded-full border border-border-strong bg-bg-elevated text-text-strong hover:border-accent hover:text-accent focus-visible:border-accent focus-visible:text-accent focus-visible:outline-none"
      {...{ [GRIP_ATTR]: going ? 'held' : '' }}
      data-testid="desktop-agent-icon-grip"
    >
      <MoveDiagonal2 strokeWidth={2.75} className="size-[76%]" aria-hidden="true" />
    </div>
  )
}

/**
 * How large the page draws the panel's icon. The app keeps the size the person chose
 * (`DesktopAgentAPI.iconSize`); the page draws that one, or the largest this display holds
 * with Stop beside it, by one number on the document (`--da-orb-zoom`, desktopAgentIsland.css).
 *
 * The icon stays centered on its spot, so another size moves the window's left edge. The
 * window and the page are drawn by two processes, and an edge moved with every step of a drag
 * would shake the icon. So a change that goes on (`begin` to `end`) has the window take the
 * room of the largest icon once (`besideIcon`), in whose middle the icon is drawn, and only
 * the page draws each step. As it ends the window takes the icon's own size again.
 */
import { ICON_ROOM_ATTR, LEAST_BESIDE, pageZoom } from './useIslandWindow'

/** What the app says of the icon's size, in CSS pixels. */
export type IconSizes = NonNullable<ReturnType<NonNullable<DesktopAgentAPI['iconSize']>>>

const ZOOM_VAR = '--da-orb-zoom'
/** What the icon is drawn for at a zoom of 1 (desktopAgentIsland.css). */
const DRAWN_FOR = 36
/** The room the icon leaves at the edges of a display, in points: twice the shell's `PANEL_EDGE_GAP`. */
const EDGES = 16

export interface IconSizer {
  /** The size drawn now. */
  size: () => number
  /** The largest size this display holds. */
  most: () => number
  /** Draws the size the person chose. Asked again as the page hears of a new zoom or display,
   *  which ends a change that goes on. */
  place: () => void
  begin: () => void
  /** Draws *size*, once the window has the room, or the nearest one there can be. */
  step: (size: number) => void
  /** The change is over: the app keeps the size, or it is again what it was before (*undo*). */
  end: (undo?: boolean) => void
  /** Back to the usual size. */
  reset: () => void
}

export function createIconSizer({ icon, sizes, keep, retell, drew, going }: {
  icon: HTMLElement
  sizes: IconSizes
  keep: (size: number) => void
  /** Tells the window its size again; resolves once it answered (`IslandFit.retell`). */
  retell: () => Promise<void>
  /** The size drawn now, and the largest this display holds. */
  drew: (size: number, most: number) => void
  /** Whether a change goes on. */
  going: (on: boolean) => void
}): IconSizer {
  let chosen = sizes.size
  let drawn = 0
  let seen = ''
  let change: { most: number; from: number; to: number; hasRoom: boolean; once: boolean } | null = null
  let frame = 0

  const most = () => {
    if (change) return change.most
    const { width, availWidth, availHeight } = window.screen
    // The icon stands in the middle of the display, and what is right of it, up to a Dock there, is the
    // pill's. Only an icon above the usual size has to leave that.
    const beside = 2 * ((availWidth - width / 2) / pageZoom() - LEAST_BESIDE)
    const room = Math.min((Math.min(availWidth, availHeight) - EDGES) / pageZoom(), Math.max(sizes.usual, beside))
    // Even, so half of it is whole and the icon's middle stays.
    return Math.max(sizes.least, Math.min(sizes.most, 2 * Math.floor(room / 2)))
  }
  const draw = (size: number) => {
    if (size === drawn) return
    drawn = size
    document.documentElement.style.setProperty(ZOOM_VAR, String(size / DRAWN_FOR))
    drew(size, most())
  }
  /** The window draws its shadow again with each size it is told, for the shape as it is drawn by then. */
  const shadow = () => {
    cancelAnimationFrame(frame)
    frame = requestAnimationFrame(() => { void retell() })
  }
  const rest = () => {
    draw(Math.min(chosen, most()))
    void retell().then(shadow)
  }
  const choose = (size: number) => {
    chosen = size
    keep(size)
  }
  const end = (undo = false) => {
    const was = change
    if (!was) return
    change = null
    icon.removeAttribute(ICON_ROOM_ATTR)
    going(false)
    if (!undo && !was.once && was.to !== was.from) choose(was.to)
    rest()
  }
  /** *to*: the change is that one step. */
  const begin = (to = drawn) => {
    if (change) return
    const now = { most: most(), from: drawn, to, hasRoom: false, once: to !== drawn }
    change = now
    icon.setAttribute(ICON_ROOM_ATTR, String(now.most))
    going(true)
    // The pill keeps to what the largest icon leaves it.
    window.dispatchEvent(new Event('resize'))
    void retell().then(() => {
      if (change !== now) return
      now.hasRoom = true
      draw(now.to)
      if (now.once) end()
    })
  }
  return {
    size: () => change?.to ?? drawn,
    most,
    place() {
      const now = [window.devicePixelRatio, window.screen.width, window.screen.availWidth, window.screen.availHeight].join()
      if (now === seen) return
      seen = now
      end()
      if (Math.min(chosen, most()) !== drawn) rest()
      else drew(drawn, most())
    },
    begin: () => begin(),
    step(size) {
      if (!change) return
      change.to = Math.max(sizes.least, Math.min(change.most, 2 * Math.round(size / 2)))
      if (!change.hasRoom) return
      draw(change.to)
      shadow()
    },
    end,
    reset() {
      if (chosen !== sizes.usual) choose(sizes.usual)
      const to = Math.min(chosen, most())
      if (to !== drawn) begin(to)
    },
  }
}

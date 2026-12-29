/**
 * The button that hides the desktop agent's panel (`DesktopAgentPanel.closePanel`),
 * and the line that says what it does and one way back that works now. A small
 * cross with no edge and no tint, in a group of its own: in the slot of the orb
 * at rest, where a run has its Stop, and at the end of the first row of the
 * other faces that have it (`faceRuling`'s `hide`).
 *
 * The line is the button's accessible description on every face, and shows as
 * the last row of the face `HIDE_TIP_MS` after the pointer comes onto the
 * button, or a keyboard's focus. It is part of the face, not a tooltip: the
 * window grows for it as for any row, and the button stays under the pointer. A
 * bubble of the page would be cut at the edge of the panel's small window, and
 * macOS shows a native tooltip only for the active app, which Kiro Crew is not
 * while the panel rests over another.
 */
import { createContext, useCallback, useContext, useEffect, useId, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import { X } from 'lucide-react'
import { IconButton } from '../../components/ui'
import { desktopAgentBridge } from '../../hooks/useDesktopAgent'
import { formatAcceleratorKeys } from '../../lib/globalHotkey'
import { isMac } from '../../utils/platform'
import { i18nT } from '../../i18n/t'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'
import { actAs } from './desktopAgentActs'

/** How long the pointer or a keyboard's focus is on the button before its line shows. */
export const HIDE_TIP_MS = 500

/** The live button, not one of a still copy the surface shows. */
const HIDE_SELECTOR = '[data-desktop-agent-face] [data-desktop-agent-hide]'

/** The click that activated the panel's window hides the panel or opens the run (*open*),
 *  and does nothing else, when it went down and came up on what does that: the page gets
 *  no event of it, only the two places. *actAt*: what the control the person sees at a
 *  place does. */
export function useFirstClick(actAt: (x: number, y: number) => string | null, open: () => void): void {
  const bridge = desktopAgentBridge()
  const opens = useRef(open)
  opens.current = open
  useEffect(() => {
    let pressed: string | null = null
    return bridge?.onFirstClick?.(({ down, x, y }) => {
      const act = actAt(x, y)
      const on = act === 'hide' || act === 'open' ? act : null
      if (!down && on && pressed === on) {
        if (on === 'open') opens.current()
        else document.querySelector<HTMLElement>(HIDE_SELECTOR)?.click()
      }
      pressed = down ? on : null
    })
  }, [bridge, actAt])
}

export interface HideTip {
  /** The line shows. */
  shown: boolean
  /** The shortcut the app holds now, as it reads on this computer, or ''. */
  shortcut: string
  /** The app's menu bar icon is shown. */
  menuBar: boolean
}

/** Given by the page to every face. */
export const HideTipContext = createContext<HideTip>({ shown: false, shortcut: '', menuBar: false })

/** When the line shows, while a person sees the button (*on*) and the panel is on
 *  one *face*; a button that goes takes its hover with it. The
 *  document hears the pointer, not the button: while the face waits for the
 *  window's room a still copy covers it, and the pointer over that is over the
 *  button all the same. */
export function useHideTip(on: boolean, face: string): HideTip {
  const [shown, setShown] = useState(false)
  // The app says which ways back work, and sends no word when one changes: read
  // as the panel shows, and again as the pointer or the focus comes onto the
  // button. Until that read answers, none is named.
  const [ways, setWays] = useState<DesktopAgentConfig | null>(null)
  const reads = useRef(0)
  const bridge = desktopAgentBridge()
  const read = useCallback(() => {
    const mine = ++reads.current
    setWays(null)
    bridge?.getConfig().then(config => { if (mine === reads.current) setWays(config) }, () => {})
  }, [bridge])
  useEffect(() => {
    read()
    return bridge?.onPanelShown?.(read)
  }, [bridge, read])
  useEffect(() => {
    if (!on) return
    let timer: ReturnType<typeof setTimeout> | undefined
    let over = false
    let focused = false
    const settle = (nowOver: boolean, nowFocused: boolean) => {
      const was = over || focused
      over = nowOver
      focused = nowFocused
      if (was === (over || focused)) return
      clearTimeout(timer)
      if (was) setShown(false)
      else {
        read()
        timer = setTimeout(() => setShown(true), HIDE_TIP_MS)
      }
    }
    const move = (e: PointerEvent) => {
      const box = document.querySelector(HIDE_SELECTOR)?.getBoundingClientRect()
      settle(e.pointerType !== 'touch' && !!box && e.clientX >= box.left && e.clientX < box.right && e.clientY >= box.top && e.clientY < box.bottom, focused)
    }
    const leave = () => settle(false, focused)
    const focus = (e: FocusEvent) => settle(over, e.target instanceof Element && e.target.matches(HIDE_SELECTOR) && e.target.matches(':focus-visible'))
    const blur = () => settle(over, false)
    document.addEventListener('pointermove', move)
    document.documentElement.addEventListener('pointerleave', leave)
    document.addEventListener('focusin', focus)
    document.addEventListener('focusout', blur)
    return () => {
      clearTimeout(timer)
      setShown(false)
      document.removeEventListener('pointermove', move)
      document.documentElement.removeEventListener('pointerleave', leave)
      document.removeEventListener('focusin', focus)
      document.removeEventListener('focusout', blur)
    }
  }, [on, face, read])
  const shortcut = formatAcceleratorKeys(ways?.registered ?? '', isMac).join(isMac ? '' : '+')
  return { shown: shown && on, shortcut, menuBar: ways?.menuBarIcon === true }
}

/** What a press on the button does, then one way back that works now: the
 *  shortcut the app holds, else the menu bar while its icon is shown, else no
 *  second sentence. */
function hideWords(panel: DesktopAgentPanel, { shortcut, menuBar }: HideTip): string {
  const does = i18nT(panel.listening || panel.speaking ? 'desktopAgent.panel.stop_and_hide' : 'desktopAgent.panel.hide_only')
  const back = shortcut ? i18nT('desktopAgent.panel.reopen_shortcut', { shortcut }) : menuBar ? i18nT('desktopAgent.panel.reopen_menu_bar') : ''
  // Chinese and Japanese set no space after a full stop.
  return back ? `${does}${does.endsWith('。') ? '' : ' '}${back}` : does
}

/** Its press is its own, so a face's press does not open the run under it.
 *  *unseen*: off the screen, where the keyboard and a screen reader still reach
 *  it. */
export function HideButton({ panel, unseen = false }: { panel: DesktopAgentPanel; unseen?: boolean }) {
  const tip = useContext(HideTipContext)
  const said = useId()
  return (
    <>
      <IconButton
        aria-label={i18nT('desktopAgent.panel.hide')}
        aria-describedby={said}
        // No hint of the page or of macOS over the line.
        title=""
        onPointerDown={(e: ReactPointerEvent) => e.stopPropagation()}
        onClick={e => { e.stopPropagation(); panel.closePanel() }}
        className={unseen ? 'sr-only' : 'relative inline-flex size-6 shrink-0 items-center justify-center rounded-full p-0 text-muted hover:bg-bg-hover hover:text-text'}
        {...actAs('hide')}
        data-desktop-agent-hide=""
        data-testid="desktop-agent-hide"
      >
        <X size={14} aria-hidden="true" />
      </IconButton>
      <span id={said} hidden>{hideWords(panel, tip)}</span>
    </>
  )
}

/** The widest the line gets at rest, in CSS pixels. */
const LINE_MAX = 240

/** The room from the window's left edge to its display's right one, in CSS
 *  pixels, at most `LINE_MAX`. The app moves a window left that is wider, and the
 *  button would leave the pointer. The window's places are points, the page's CSS
 *  pixels: the page's zoom apart. */
function roomForLine(): number {
  const zoom = window.outerWidth / window.innerWidth || 1
  const { availLeft = 0, availWidth } = window.screen as Screen & { availLeft?: number }
  const room = Math.floor((availLeft + availWidth - window.screenX) / zoom)
  return room > 0 ? Math.min(LINE_MAX, room) : LINE_MAX
}

/** The button's line, the last row of a face that has the button. As wide as
 *  the face it is on, so the button at the face's end does not move; at rest,
 *  where the button stands by the ghost, it widens the face (*widens*) into the
 *  room on its right, and wraps there. A screen
 *  reader has the words from the button. */
export function HideTipLine({ panel, widens = false }: { panel: DesktopAgentPanel; widens?: boolean }) {
  const tip = useContext(HideTipContext)
  if (!tip.shown) return null
  return (
    <div aria-hidden="true" className={`pointer-events-none shrink-0 px-3.5 pb-2.25 text-[12px] leading-4 text-muted ${widens ? 'w-max' : 'w-0 min-w-full'}`} style={widens ? { maxWidth: roomForLine() } : undefined} data-testid="desktop-agent-hide-tip">
      {hideWords(panel, tip)}
    </div>
  )
}

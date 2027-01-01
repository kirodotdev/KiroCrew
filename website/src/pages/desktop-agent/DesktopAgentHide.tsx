/**
 * The button that hides the desktop agent's panel (`DesktopAgentPanel.closePanel`),
 * and the line that says what it does and one way back that works now. A small
 * cross with no edge and no tint at the end of the first row of every face but a
 * card's, which waits for its answer. It is drawn only while the pointer is on the
 * panel or a key has put the focus on it (desktopAgentIsland.css). During a run it
 * is there only while a way back works, since that way stops the run too.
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
import { Btn, IconButton } from '../../components/ui'
import { desktopAgentBridge } from '../../hooks/useDesktopAgent'
import { formatAcceleratorKeys } from '../../lib/globalHotkey'
import { isMac } from '../../utils/platform'
import { firstClickCounts } from '../../components/pressArm'
import { i18nT } from '../../i18n/t'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'
import type { KeysStillHere } from './useKeysBack'
import { actAs, GRIP_ATTR, type Act } from './desktopAgentActs'

/** How long the pointer or a keyboard's focus is on the button before its line shows. */
export const HIDE_TIP_MS = 500

/** The live button, not one of a still copy the surface shows. */
const HIDE_SELECTOR = '[data-desktop-agent-face] [data-desktop-agent-hide]'

/** What the click that activated the panel's window may do, by the name of the control it was
 *  on: hide the panel, or one of *acts*, which only open or give the field the keys. */
export type FirstActs = Partial<Record<Act, () => void>>

/** The control at a place and the name it shows, or what else is there. */
function controlAt(x: number, y: number) {
  const at = document.elementFromPoint(x, y)
  const el = at?.closest('button, a, input, textarea, summary, [role]')
  return { el: el ?? at, name: el && (el.getAttribute('aria-label') ?? el.textContent) }
}
/** All that one press of the pointer sends the page. */
const PRESS_EVENTS = ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'] as const

/** The click that activated the panel's window hides the panel or does one of *acts*, and
 *  nothing else, when it went down and came up on what does that: the page gets
 *  no event of it, only the two places. *actAt*: what the control the person sees at a
 *  place does. When the keys were not elsewhere (*keysStillHere*), or on a card that the person
 *  had in sight and went to (`firstClickCounts`), the app sends the page
 *  the click itself instead, and it does what any click does, unless another control came
 *  to that place meanwhile (Resume where Pause was, the next card's Deny) or Send sends other words, also while the app sent it. A later press or key on the panel drops
 *  a click that still waits to be told which of the two it is. One that went down on a
 *  control in the time it takes no press in stays without effect, and one on the icon's grip is
 *  the grip's. */
export function useFirstClick(actAt: (x: number, y: number) => string | null, acts: FirstActs, keysStillHere?: KeysStillHere): void {
  const bridge = desktopAgentBridge()
  const does = useRef(acts)
  does.current = acts
  useEffect(() => {
    let pressed: string | null = null
    let whole: Promise<boolean> | null = null
    /** The presses and keys on the panel so far, and which of them the first click was. */
    let presses = 0
    let mine = 0
    /** The click the app was asked to send, until it comes. */
    let sent: { x: number; y: number; same: () => boolean } | null = null
    /** The press under way is that click, and what it was for is gone. */
    let astray = false
    const later = () => { presses += 1 }
    const came = (e: MouseEvent) => {
      if (e.type === 'pointerdown') {
        const due = sent && Math.abs(e.clientX - sent.x) < 1 && Math.abs(e.clientY - sent.y) < 1 ? sent : null
        if (due) sent = null
        astray = due !== null && !due.same()
        later()
      }
      // A key's click (no detail) has no press before it.
      if (!astray || (e.type === 'click' && e.detail === 0)) return
      e.stopImmediatePropagation()
      e.preventDefault()
    }
    const own = (act: string | null) => does.current[act as Act]
    const perform = (act: string) => {
      if (act !== 'hide') own(act)?.()
      else document.querySelector<HTMLElement>(HIDE_SELECTOR)?.click()
    }
    for (const type of PRESS_EVENTS) window.addEventListener(type, came, true)
    window.addEventListener('keydown', later, true)
    const off = bridge?.onFirstClick?.(({ down, x, y, when }) => {
      const act = actAt(x, y)
      const on = act === 'hide' || own(act) ? act : null
      if (down) {
        // No event of the page tells of this press, and it is a later one to a click that waits.
        later()
        const press = presses
        mine = press
        pressed = on
        const waits = document.elementFromPoint(x, y)?.closest(`[aria-disabled="true"], [${GRIP_ATTR}]`)
        const here = waits ? null : firstClickCounts(x, y, when) ? Promise.resolve(true) : keysStillHere?.() ?? null
        const was = controlAt(x, y)
        const same = () => {
          const now = controlAt(x, y)
          return presses === press && now.el === was.el && now.name === was.name && actAt(x, y) === act
        }
        const send = async () => {
          if (!same() || !bridge.pressAgain) return false
          const click = sent = { x, y, same }
          const made = await bridge.pressAgain().catch(() => false)
          if (!made && sent === click) sent = null
          return made
        }
        whole = here && here.then(yes => yes && send()).catch(() => false)
        return
      }
      if (on && pressed === on) {
        const press = mine
        if (whole) void whole.then(made => { if (!made && presses === press) perform(on) })
        else perform(on)
      }
      pressed = null
    })
    return () => {
      for (const type of PRESS_EVENTS) window.removeEventListener(type, came, true)
      window.removeEventListener('keydown', later, true)
      off?.()
    }
  }, [bridge, actAt, keysStillHere])
}

export interface HideTip {
  /** The line shows. */
  shown: boolean
  /** The shortcut the app holds now, as it reads on this computer, or ''. */
  shortcut: string
  /** The app's menu bar icon is shown. */
  menuBar: boolean
  /** A run can be stopped with the panel hidden, as the app said last: a read still out takes
   *  nothing back. */
  works: boolean
  /** Where the pill's top stands while the line may come, so the button stays under the
   *  pointer as the pill grows for it; null leaves the pill centered on the icon. */
  top: number | null
  /** The icon has another size, so the pill is centered on it again. */
  center: () => void
}

/** Given by the page to every face. */
export const HideTipContext = createContext<HideTip>({ shown: false, shortcut: '', menuBar: false, works: false, top: null, center: () => {} })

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
  const [works, setWorks] = useState(false)
  const [top, setTop] = useState<number | null>(null)
  const center = useCallback(() => setTop(null), [])
  const reads = useRef(0)
  const bridge = desktopAgentBridge()
  const read = useCallback(() => {
    const mine = ++reads.current
    setWays(null)
    bridge?.getConfig().then(config => { if (mine === reads.current) { setWays(config); setWorks(config.stopsOutside === true) } }, () => {})
  }, [bridge])
  useEffect(() => {
    read()
    return bridge?.onPanelShown?.(read)
  }, [bridge, read])
  // One can have come or gone while the panel was up.
  useEffect(() => { if (on) read() }, [on, read])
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
        const pill = document.querySelector('[data-desktop-agent-surface]')
        setTop((pill?.getBoundingClientRect().top ?? 0) - (pill?.closest('[data-pointed]')?.getBoundingClientRect().top ?? 0))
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
      setTop(null)
      document.removeEventListener('pointermove', move)
      document.documentElement.removeEventListener('pointerleave', leave)
      document.removeEventListener('focusin', focus)
      document.removeEventListener('focusout', blur)
    }
  }, [on, face, read])
  const shortcut = formatAcceleratorKeys(ways?.registered ?? '', isMac).join(isMac ? '' : '+')
  return { shown: shown && on, shortcut, menuBar: ways?.menuBarIcon === true, works, top, center }
}

/** What a press on the button does, during a run that it goes on, then one way back that works now: the
 *  shortcut the app holds, else the menu bar while its icon is shown, else no
 *  second sentence. During a run the shortcut stops it, so the menu bar comes first, and
 *  the shortcut is named for what it does; while only sub-agents work it opens the panel. */
function hideWords(panel: DesktopAgentPanel, { shortcut, menuBar }: HideTip): string {
  const does = i18nT(panel.handsFree.talk ? 'desktopAgent.talk.end_and_hide' : panel.listening || panel.speaking ? 'desktopAgent.panel.stop_and_hide' : 'desktopAgent.panel.hide_only')
  const stops = panel.stoppable && !panel.helpersOnly
  const fromMenu = menuBar ? i18nT('desktopAgent.panel.reopen_menu_bar') : ''
  const withKeys = shortcut ? i18nT(stops ? 'desktopAgent.panel.stop_run_shortcut' : 'desktopAgent.panel.reopen_shortcut', { shortcut }) : ''
  const back = stops ? fromMenu || withKeys : withKeys || fromMenu
  // Chinese and Japanese set no space after a full stop.
  return [does, panel.stoppable ? i18nT('desktopAgent.panel.run_goes_on') : '', back].filter(Boolean).join(does.endsWith('。') ? '' : ' ')
}

/** Its press is its own. While a run is live it stands in one row with Stop and Pause, where a
 *  cross would read as a third way to end the work, so there it is the word. */
export function HideButton({ panel }: { panel: DesktopAgentPanel }) {
  const tip = useContext(HideTipContext)
  const said = useId()
  // Words that go by themselves once written down keep the panel (`hidePanel`), and so does
  // a run, or a request that waits, with no way back that works, which stops it too.
  if (panel.sendsHeard || (panel.stoppable && !tip.works)) return null
  const Button = panel.live ? Btn : IconButton
  return (
    <>
      <Button
        type="button"
        aria-label={i18nT(panel.handsFree.talk && !panel.live ? 'desktopAgent.talk.end' : 'desktopAgent.panel.hide')}
        aria-describedby={said}
        // No hint of the page or of macOS over the line.
        title=""
        onPointerDown={(e: ReactPointerEvent) => e.stopPropagation()}
        onClick={e => { e.stopPropagation(); panel.closePanel(true) }}
        className={panel.live
          ? 'ml-2 h-7 shrink-0 justify-center rounded-full px-3 py-0 text-[13px] font-medium whitespace-nowrap *:pointer-events-none'
          : 'relative inline-flex size-7 shrink-0 items-center justify-center rounded-full p-0 text-muted hover:bg-bg-hover hover:text-text'}
        {...actAs('hide')}
        data-desktop-agent-hide=""
        data-testid="desktop-agent-hide"
      >
        {panel.live ? <span aria-hidden="true">{i18nT('desktopAgent.panel.hide_word')}</span> : <X size={14} aria-hidden="true" />}
      </Button>
      <span id={said} hidden>{hideWords(panel, tip)}</span>
    </>
  )
}

/** The button's line, the last row of a face that has the button. As wide as
 *  the face it is on, so the button at the face's end does not move. A screen
 *  reader has the words from the button. */
export function HideTipLine({ panel }: { panel: DesktopAgentPanel }) {
  const tip = useContext(HideTipContext)
  if (!tip.shown) return null
  return (
    <div aria-hidden="true" className="pointer-events-none w-0 min-w-full shrink-0 px-3.5 pb-2.25 text-[12px] leading-4 text-muted" data-testid="desktop-agent-hide-tip">
      {hideWords(panel, tip)}
    </div>
  )
}

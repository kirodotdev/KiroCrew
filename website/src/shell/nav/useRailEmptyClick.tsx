import { useCallback, useEffect, useRef, useState, type PointerEvent, type MouseEvent, type ReactNode } from 'react'
import { InstantTip, type TipPos } from '../../components/InstantTip'
import { i18nT } from '../../i18n/t'

/** The pointer must rest on empty rail this long before the hint shows. */
const HINT_DELAY_MS = 600
/** A press that moved further than this is a drag, not a click. */
const DRAG_PX = 4
/** What counts as something on the rail: a click or hover on it is its own, never the rail's. */
const OWN = 'a,button,input,select,textarea,summary,[role],[tabindex],[draggable="true"],.nav-item,.nav-section,[data-nav-id]'

/**
 * A click on empty space in the rail folds or opens it, the same as the rail's own toggle button
 * (which stays the keyboard and screen-reader path). Empty means: not an icon, link, button, row or
 * bottom item. The cue is a pointer cursor, plus the shared instant tooltip ("Expand sidebar" or
 * "Collapse sidebar") after a short rest, in the same bubble the rest of the shell uses. A press that
 * dragged, a click that ended a text selection and a right-click do nothing.
 */
export function useRailEmptyClick({ collapsed, toggleNav }: { collapsed: boolean; toggleNav: () => void }): {
  navProps: {
    onPointerDown: (e: PointerEvent<HTMLElement>) => void
    onPointerMove: (e: PointerEvent<HTMLElement>) => void
    onPointerLeave: () => void
    onClick: (e: MouseEvent<HTMLElement>) => void
  }
  navStyle: { cursor?: 'pointer' }
  tipNode: ReactNode
} {
  const [overEmpty, setOverEmpty] = useState(false)
  const [tip, setTip] = useState<TipPos | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const down = useRef<{ x: number; y: number } | null>(null)

  const clearTimer = useCallback(() => {
    if (timer.current) { clearTimeout(timer.current); timer.current = null }
  }, [])
  const hide = useCallback(() => { clearTimer(); setTip(null); setOverEmpty(false) }, [clearTimer])
  useEffect(() => clearTimer, [clearTimer])

  const isEmpty = (target: EventTarget | null, nav: HTMLElement): boolean => {
    if (!(target instanceof Element)) return false
    const own = target.closest(OWN)
    return !own || own === nav
  }

  return {
    navProps: {
      onPointerDown: e => { down.current = { x: e.clientX, y: e.clientY } },
      onPointerMove: e => {
        if (!isEmpty(e.target, e.currentTarget)) { hide(); return }
        setOverEmpty(true)
        if (tip || timer.current) return
        const { clientX, clientY } = e
        timer.current = setTimeout(() => {
          timer.current = null
          setTip({ top: clientY + 18, left: clientX + 8, placement: 'below' })
        }, HINT_DELAY_MS)
      },
      onPointerLeave: hide,
      onClick: e => {
        if (e.button !== 0 || !isEmpty(e.target, e.currentTarget)) return
        const start = down.current
        if (start && Math.hypot(e.clientX - start.x, e.clientY - start.y) > DRAG_PX) return
        if ((window.getSelection()?.toString() ?? '').length > 0) return
        hide()
        toggleNav()
      },
    },
    navStyle: overEmpty ? { cursor: 'pointer' } : {},
    tipNode: tip ? (
      <InstantTip tip={tip}>{i18nT(collapsed ? 'app.expand_sidebar' : 'app.collapse_sidebar')}</InstantTip>
    ) : null,
  }
}

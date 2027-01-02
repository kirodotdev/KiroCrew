/**
 * The minimized tray in the top bar: the tray's own pill (`PillFace`), and the thin line that sets
 * it apart from the bar's own buttons. Both are there only while the tray is minimized
 * and something waits. Pressed, the row of cards opens again at the bottom of the page, or on a phone,
 * which has no such row, the first card.
 *
 * On a phone's Bots page the pill hangs under the Bot's name chip at every width, over the page (`hang`).
 * In a chat's bar faces go, the last one first, until the title is whole, or one face is left. Where even
 * that has no room, the pill hangs in the middle under the title row. Where the page's bar has no place for
 * it at all, it hangs under the Bot's name, the chat's or the page's title, or the bar (`pageTitle`): never at the
 * bottom, where the input box is. Hung, it takes no room and moves nothing. What else comes there keeps its place,
 * and the pill stands under it: the page's notices, the tray's own and a pinned prompt. A sheet that opens under the bar has it step out.
 */
import { useCallback, useEffect, useLayoutEffect, useRef } from 'react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { AnimatePresence, motion } from 'framer-motion'
import Clickable from '../../components/Clickable'
import { fmtNumber } from '../../i18n/format'
import { chromeQueryAll } from '../../pages/chat/appChrome'
import { overlayBottom, overlayScope } from '../../pages/chat/browserLiveClearance'
import { TOPBAR_BOX_H } from '../../utils/topbarBox'
import { barRoom, type BarRoom } from './barRoom'
import { COUNT_IN_MS, NUDGE_MS, NUDGE_SCALE, PILL_H, ROW_FADE_MS, TRAY_OUT_MS } from './constants'
import { computerPace } from './pace'
import { PILL, PillFace } from './TrayCount'
import type { Bot } from '../BotFace'

/** How much of its room the icon has, 0 to 1: moved with the icon's own motion, so a press on the way takes it from where it is. */
const ROOM = '--bar-room'

export interface TrayBarIconProps {
  slot: HTMLElement | null
  shown: boolean
  count: number
  /** The last card has landed on it: a tick stands where the number was. */
  allDone?: boolean
  faces: readonly Bot[]
  /** The number's colour, as the tray has it. */
  countFg: string
  reduced: boolean
  /** The tray is on its way here (`iconFlight`): the icon holds its place and is drawn as that lands. */
  coming: boolean
  /** Counts the times a new card came that shows here alone, as on a phone: the pill grows a little and back at each. */
  nudge?: number
  /** The tray has something to say under the top bar: a pill that hangs stands under that. */
  notices?: boolean
  /** A finger is down on it: what opens can be laid out before the finger lifts. */
  onPress?: (e: React.PointerEvent) => void
  onOpen: () => void
}

/** A chat's title is cut for the pill down to this many px; past it the pill hangs under the bar instead. */
const TITLE_MIN_PX = 48
/** Kept between a pill that hangs and what is above it. */
const CLEAR_PX = 6
/** The part of the window's top that a phone's own bar covers. */
const SAFE_TOP = 'var(--safe-area-top, env(safe-area-inset-top))'

/** The chat the pill hangs over: it starts under the page's notices. */
const pane = () => chromeQueryAll(document, '[data-chat-pane], [data-transcript-top-overlay]')[0]

const onScreen = (q: string, at: (e: HTMLElement) => boolean = () => true) => chromeQueryAll(document, q).find(e => e.getBoundingClientRect().height > 0 && at(e))
/** What the pill hangs under on a page whose bar has no place for it, the first one on screen: the Bot's name, the chat's title row, the page's title, the bar. */
function pageTitle(): HTMLElement | null {
  return onScreen('[data-bar-hangs]')
    ?? onScreen('[data-pane-title-row]', e => e.closest('[data-chat-pane="focused"]') !== null)
    ?? onScreen('[data-pane-title-row]')
    ?? onScreen('[data-transcript-top-overlay]')
    ?? onScreen('[data-testid="page-header"]', e => e.closest('main') !== null)
    ?? onScreen('.topbar')
    ?? null
}

/** Whether a pill *w* px wide with its top left at *x*, *y* would lie on a field or a button of the page. */
const meets = (x: number, y: number, w: number) => [...document.querySelectorAll('main :is(input, textarea, select, button, a, [role="button"], [role="tab"])')].some(e => {
  const r = e.getBoundingClientRect()
  return r.width > 0 && r.height > 0 && r.left < x + w && r.right > x && r.top < y + PILL_H && r.bottom > y
})

/**
 * Stands *slot*, *w* px wide, under the bar and all that comes there, in the middle of what is above it. From another height it glides.
 * Under a page's title often stands its search field: then the pill stands beside the title, under the bar. That is chosen
 * again only when the page changes (*choose*), so what scrolls under the pill does not move it.
 */
function hang(slot: HTMLElement, w: number, from: number | null, reduced: boolean, choose = true): void {
  const own = slot.dataset.place === 'page', bar = own ? onScreen('.topbar') : slot.closest<HTMLElement>('.topbar')
  // The page's own slot is placed in the window, a bar's in its cell.
  const title = own ? pageTitle() : bar?.querySelector<HTMLElement>('[data-bar-hangs]') ?? bar, cell = own ? null : slot.parentElement
  if (!own && (!title || !cell)) return
  // Out of the bar before the bar is read: in it, the pill widens its cell and moves what is beside it.
  slot.dataset.hung = ''
  const above = title?.getBoundingClientRect() ?? new DOMRect(0, 0, window.innerWidth, 0), c = cell?.getBoundingClientRect() ?? { left: 0, top: 0 }
  // A title that has scrolled away leaves the pill under the bar. A chat beside this one has a title row of its own.
  const top = own ? bar?.getBoundingClientRect().bottom : pane()?.getBoundingClientRect().top
  // The phone Bots page's update line (#63366) hangs under the stack too: the pill stands below it, as below the notices.
  const notices = document.querySelector('[data-testid=decision-tray-notices]')?.getBoundingClientRect().bottom
  const line = document.querySelector('[data-testid=member-update-line]')?.getBoundingClientRect()
  const said = line && line.height > 0 ? Math.max(notices ?? 0, line.bottom) : notices
  const x = (above.left + above.right - w) / 2 - c.left, underBar = Math.max(top ?? 0, said ?? 0) + CLEAR_PX
  let y = Math.max(above.bottom, top ?? 0, overlayBottom(own && title ? overlayScope(title) : document) ?? 0, said ?? 0) + CLEAR_PX - c.top
  if (choose) slot.toggleAttribute('data-beside', own && title?.dataset.testid === 'page-header' && meets(x, y, w) && !meets(x, underBar, w))
  if (slot.hasAttribute('data-beside')) y = underBar
  slot.dataset.hung = y.toFixed(1)
  slot.style.top = title ? `${y.toFixed(1)}px` : `calc(${SAFE_TOP} + ${y.toFixed(1)}px)`
  slot.style.left = `${x.toFixed(1)}px`
  if (from !== null && !reduced && Math.abs(from - y) > 1) slot.animate?.([{ transform: `translateY(${from - y}px)` }, { transform: 'none' }], { duration: ROW_FADE_MS, easing: 'ease-out' })
}
const hungAt = (slot: HTMLElement) => (slot.dataset.hung ? parseFloat(slot.dataset.hung) : null)

/** Stands *icon* in a chat's bar with as many faces as there is room for, or under the bar with all: always so on the Bots page and in a page's own slot. */
function fitIcon(slot: HTMLElement, icon: HTMLElement, reduced: boolean): void {
  const titles = slot.dataset.place === 'phone' ? [...(slot.closest('header')?.querySelectorAll<HTMLElement>('.truncate') ?? [])].filter(e => !slot.contains(e)) : []
  const faces = [...icon.querySelectorAll<HTMLElement>('[data-pill-faces] > * > *')], draw = (n: number) => faces.forEach((f, i) => { f.style.display = i < n ? '' : 'none' })
  const cut = (e: HTMLElement) => e.scrollWidth > e.clientWidth
  // Read as it would stand in the bar, whatever it does now.
  const from = hungAt(slot)
  delete slot.dataset.hung
  slot.style.top = slot.style.left = ''
  let n = faces.length
  for (draw(n); n > 1 && titles.some(cut); draw(n)) n--
  if (slot.dataset.place === 'phone-page' || slot.dataset.place === 'page' || titles.some(e => cut(e) && e.clientWidth < TITLE_MIN_PX)) {
    draw(faces.length)
    hang(slot, icon.offsetWidth, from, reduced)
  }
}

export function TrayBarIcon({ slot, shown, count, allDone = false, faces, countFg, reduced, coming, nudge = 0, notices = false, onPress, onOpen }: TrayBarIconProps) {
  const { t } = useTranslation()
  const digits = useRef<HTMLSpanElement>(null)
  const pill = useRef<HTMLSpanElement>(null)
  // It does so too as the tray lands in it, so the eye finds where the cards went.
  const came = useRef(false), landed = came.current && !coming && shown
  const nudged = useRef(0)
  useEffect(() => { came.current = coming }, [coming])
  useEffect(() => {
    const asked = nudge !== nudged.current
    nudged.current = nudge
    if ((asked || landed) && !reduced) pill.current?.animate?.([{ transform: 'none' }, { transform: `scale(${NUDGE_SCALE})`, offset: 0.4 }, { transform: 'none' }], { duration: NUDGE_MS, easing: 'ease-in-out' })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nudge, coming])
  // A count that changes fades in at once, on a plate that stays: nothing in the bar moves or goes for it.
  const was = useRef(count)
  useEffect(() => {
    if (was.current === count) return
    was.current = count
    if (!reduced) digits.current?.animate?.([{ opacity: 0.2 }, { opacity: 1 }], { duration: COUNT_IN_MS, easing: 'ease-out' })
  }, [count, reduced])
  // Before the room is read below, and again when the bar beside it changes.
  useLayoutEffect(() => {
    if (!slot || !shown) return
    const own = slot.dataset.place === 'page', bar = own ? document.body : slot.closest('header')
    const still = !bar || slot.dataset.place === 'focus'
    const resize = still || typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => fit())
    const fit = () => {
      const icon = slot.querySelector<HTMLElement>('[data-testid=decision-bar-icon]')
      if (icon) fitIcon(slot, icon, reduced)
      if (!resize) return
      const title = own ? pageTitle() : null
      // `observe` does nothing for one it has already.
      for (const e of own ? [title, title?.parentElement, document.getElementById('main-content')] : [bar?.querySelector('[data-bar-hangs]'), pane(), document.querySelector('[data-testid=member-update-line]')]) if (e) resize.observe(e)
    }
    fit()
    if (still) return
    let frame = 0
    const soon = (what: () => void) => { if (!frame) frame = requestAnimationFrame(() => { frame = 0; what() }) }
    resize?.observe(bar)
    // The page's title comes with the page, some time after the pill, and goes with it.
    const changed = new MutationObserver(ms => { if (ms.some(m => !slot.contains(m.target))) { if (own) soon(fit); else fit() } })
    changed.observe(bar, { childList: true, characterData: !own, subtree: true })
    // A pinned prompt comes and goes with the scroll. A page's title goes with it too, and the pill stays on it.
    const scrolled = () => soon(() => { const from = hungAt(slot); if (from !== null) hang(slot, slot.offsetWidth, from, reduced || own, false) })
    document.addEventListener('scroll', scrolled, { capture: true, passive: true })
    return () => { resize?.disconnect(); changed.disconnect(); document.removeEventListener('scroll', scrolled, { capture: true }); cancelAnimationFrame(frame) }
  }, [slot, shown, count, faces, reduced, notices])
  // The search box beside it gives up the icon's room as the tray comes, and takes it back as it goes (`barRoom`).
  const room = useRef<BarRoom | null>(null)
  useLayoutEffect(() => {
    if (!slot || !shown || reduced || room.current) return
    room.current = barRoom(slot)
    room.current?.give(0)
  }, [slot, shown, reduced])
  const roomDone = useCallback(() => { room.current?.give(1); room.current = null }, [])
  useLayoutEffect(() => roomDone, [slot, reduced, roomDone])
  if (!slot) return null
  const shownCount = count > 99 ? `${fmtNumber(99)}+` : fmtNumber(count)
  // The room and the line go with the tray's own way here (`iconFlight`), which a computer's bar alone has them for.
  const { ms, ease } = computerPace(shown), roomMove = { duration: ms / 1000, ease: [...ease] as [number, number, number, number] }
  // Only where there is room to give: on a phone it would keep the faded icon in the bar, and the title cut, for longer.
  const gives = slot.dataset.place === 'focus'
  // On a wide page it is as tall as the search box beside it, its line inside that. A finger needs the larger one.
  const h = gives ? TOPBAR_BOX_H : PILL_H
  const roomAt = (u: number): Record<`--${string}`, number> => (gives ? { [ROOM]: u } : {})
  return createPortal(
    <AnimatePresence onExitComplete={roomDone}>
      {shown && (
        <motion.span
          key="icon"
          data-testid="decision-bar-group"
          className="flex items-center gap-[7px]"
          // With reduced motion nothing travels: it only fades in, its room there at once.
          initial={{ opacity: coming ? 1 : 0, ...roomAt(reduced ? 1 : 0) }}
          animate={{ opacity: 1, ...roomAt(1), transition: reduced ? { duration: ROW_FADE_MS / 1000 } : { duration: COUNT_IN_MS / 1000, [ROOM]: roomMove } }}
          exit={reduced ? undefined : { opacity: 0, ...roomAt(0), transition: { duration: TRAY_OUT_MS / 2000, [ROOM]: roomMove } }}
          onUpdate={v => room.current?.give(Number(v[ROOM]))}
        >
          <Clickable
            data-testid="decision-bar-icon"
            data-tray-toggle=""
            aria-label={t('decisionCards.tray_count', { n: fmtNumber(count) })}
            aria-expanded={false}
            title={t('decisionCards.tray_count', { n: fmtNumber(count) })}
            onPointerDown={onPress}
            onClick={onOpen}
            className="relative flex-none rounded-[16px] cursor-pointer"
            style={{ height: h, visibility: coming ? 'hidden' : undefined, ['--count-fg' as string]: countFg }}
          >
            <span ref={pill} aria-hidden data-bar-pill="" className={`${PILL} w-max`} style={{ height: h }}>
              {/* What the pill stands on in the bar, where no page passes under it. */}
              <span className={`absolute inset-0 rounded-[inherit] bg-bg-elevated ${gives ? 'shadow-[inset_0_0_0_1px_var(--border)]' : 'shadow-[0_0_0_1px_var(--border)]'}`} />
              <PillFace faces={faces} count={shownCount} digits={digits} allDone={allDone} h={h} />
            </span>
          </Clickable>
          {/* It comes in over the end of the flight, so it is there as the icon lands and not before. A pill that hangs has none (`tray.css`). */}
          <motion.span
            aria-hidden
            data-testid="decision-bar-line"
            className="w-px h-4 bg-border-strong"
            initial={coming && !reduced ? { opacity: 0 } : false}
            animate={{ opacity: 1 }}
            transition={{ delay: ms * 0.6 / 1000, duration: ms * 0.4 / 1000 }}
          />
        </motion.span>
      )}
    </AnimatePresence>,
    slot,
  )
}

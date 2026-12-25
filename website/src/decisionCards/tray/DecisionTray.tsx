/**
 * The decision tray: one flat tray at the bottom of the dashboard's main area that holds
 * the owner's waiting decision cards from every Bot and chat, in the gateway's order.
 *
 * Shown only while the `decision_cards` Feature Preview is on and something waits (a
 * card, an answer still leaving, a list that could not be read). The count on the left
 * says how many wait; the row beside it scrolls sideways when the cards do not fit, its
 * cut ends fading over `EDGE_FADE_PX`. A card opens in place: its slot grows to the open
 * width and pushes the cards beside it aside, on one clock (`trayMotion`). An answer goes
 * to the card's own chat and Bot (`useDecisionCards`). Until the gateway takes it the card
 * keeps its place and says "Sending…"; then an open card shows its done face for the hold,
 * flies back to the count and the count drops when it lands (`useLeaving`, `flightLayer`),
 * and one closed in the meantime says where the answer went and leaves the row as a
 * withdrawn card does. A refused card never moved. The layout and motion follow a mock the
 * maintainer approved; its numbers live in `constants.ts`. The tray minimizes in place to a
 * pill with the count.
 */
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useReducer, useRef, useState } from 'react'
import { MASK_SIDE, drawRowMask, rowMaskBox as rowMaskStyle } from './rowFade'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router-dom'
import { AnimatePresence, motion } from 'framer-motion'
import { Minus } from 'lucide-react'
import { Btn } from '../../components/ui'
import Clickable from '../../components/Clickable'
import ErrorNotice from '../../components/ErrorNotice'
import { useEscapeLayer } from '../../hooks/useEscapeLayer'
import { useGuardedLeave } from '../../components/NavigationLeaveGuard'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { useMemberRosterViews } from '../../state/useMemberProjection'
import { sameOpen, sameQuestion, type DecisionCard } from '../../api/decisionCards'
import { memberSlugOf, useDecisionCards, type AnswerRefusal, type SentAnswer } from '../useDecisionCards'
import {
  DOCK_IN_FADE_SHARE, DOCK_IN_MS, EASE_TRAY_OUT, EDGE_FADE_PX, FRONT_W, FRONT_W_NARROW, GAP, MIN_MS, NARROW_MAX, OPEN_MAX_H, OPEN_MS, OPEN_W,
  HOLD_MS, PILL_H, ROW_BLEED_PX, SCRIM_OUT_MS, SMALL_H, SMALL_W, SMALL_W_NARROW, TRAY_BOTTOM, TRAY_CAP, TRAY_LEAVES_AFTER_LANDING_MS,
  TRAY_OUT_MS, TRAY_PAD, TRAY_SIDE, WITHDRAW_MS,
} from './constants'
import { DockReserve, LAST_WITHDRAW, type ReserveTiming } from './dockReserve'
import { clearFold, drawFold, foldAt, type Size } from './foldMotion'
import { FoldGhosts } from './foldGhosts'
import { launchFlight, type FlightHandle } from './flightLayer'
import { themePalette, rgbCss, type FlightPalette } from './palette'
import {
  backInRow, pinTray, settleTitle, trayAtRest, slideOut, type CardParts, type Motion,
} from './trayMotion'
import { RowMotion, type RowHost } from './rowMotion'
import { openGeometry, phoneRow, readPage } from './openFit'
import { revealScroll } from './motionFrame'
import { TrayCard, type TrayCardParts } from './TrayCard'
import { FaceStack, TrayCount, type Face } from './TrayCount'
import { useLeaving, type Leaving } from './useLeaving'

const MIN_KEY = 'kirocrew.decisionTray.minimized'
/**
 * How the tray goes once its last answered card has landed and the tick has shown: one fade
 * (round 2's `closeTray`) while the room it took closes on the same clock and it sinks with
 * that room (`dockReserve`). A tray whose last card left another way has already faded with
 * that card (`QUIET_EXIT`); its room still closes over the same time.
 */
const TRAY_LEAVE_EXIT = { opacity: 0, transition: { duration: TRAY_OUT_MS / 1000, ease: [...EASE_TRAY_OUT] } }
const QUIET_EXIT = { opacity: 0, transition: { duration: 0 } }
/** The dock's arrival: it fades in over the first part of its rise (`DOCK_IN_*`). */
const TRAY_ENTER = { opacity: 0 }
const TRAY_SHOWN = { opacity: 1, transition: { duration: (DOCK_IN_MS * DOCK_IN_FADE_SHARE) / 1000, ease: 'easeOut' as const } }

/**
 * A card leaving the row without a flight: it left the gateway's list without an answer from
 * this tray, or its answer (*answerId*) went out after the card had closed.
 */
interface Gone { card: DecisionCard; at: number; wasOpen: boolean; answerId?: string }
const NOTICE_BOX = 'rounded-lg border border-border bg-bg-elevated px-3 py-2'
/** The gap between the area's notices and the tray (its `gap-2`). */
const GAP_AREA = 8

function refusalText(refusal: AnswerRefusal, t: (key: string) => string): string {
  if (refusal.kind === 'gone') return t('decisionCards.gone')
  if (refusal.kind === 'answered') return t('decisionCards.answered_elsewhere')
  if (refusal.kind === 'answering') return t('decisionCards.answering_elsewhere')
  return t('decisionCards.not_sent')
}

function useNarrow(): boolean {
  const query = `(max-width: ${NARROW_MAX}px)`
  const mq = () => (typeof window !== 'undefined' && typeof window.matchMedia === 'function' ? window.matchMedia(query) : null)
  const [narrow, setNarrow] = useState(() => mq()?.matches ?? false)
  useEffect(() => {
    const m = mq()
    if (!m) return
    const on = () => setNarrow(m.matches)
    m.addEventListener?.('change', on)
    return () => m.removeEventListener?.('change', on)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query])
  return narrow
}

/** The flight's colours, recomputed when the theme, its mode or the OS scheme changes. */
function useThemePalette(): FlightPalette {
  const [p, setP] = useState(() => themePalette(document.documentElement))
  useEffect(() => {
    const again = () => setP(themePalette(document.documentElement))
    const mo = new MutationObserver(again)
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'data-mode', 'style', 'class'] })
    const dark = typeof window.matchMedia === 'function' ? window.matchMedia('(prefers-color-scheme: dark)') : null
    dark?.addEventListener?.('change', again)
    return () => {
      mo.disconnect()
      dark?.removeEventListener?.('change', again)
    }
  }, [])
  return p
}

function readMinimized(): boolean {
  try { return localStorage.getItem(MIN_KEY) === '1' } catch { return false }
}

/** The row: the gateway's cards, with each answered card still where it sat. */
function rowOf(cards: readonly DecisionCard[], leaving: readonly { card: DecisionCard; at: number }[]): DecisionCard[] {
  const ids = new Set(cards.map(c => c.card_id))
  const out = [...cards]
  for (const l of [...leaving].sort((a, b) => a.at - b.at)) {
    if (!ids.has(l.card.card_id)) out.splice(Math.min(l.at, out.length), 0, l.card)
  }
  return out
}


export default function DecisionTray() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const guardedLeave = useGuardedLeave()
  const sentRef = useRef<(s: SentAnswer) => void>(() => {})
  const { on, cards, sending, pressed, listFailed, listStale, refusal, answer, dismissRefusal } = useDecisionCards(s => sentRef.current(s))
  const reduced = useReducedMotion()
  const narrow = useNarrow()
  const palette = useThemePalette()
  const baseId = useId()
  const [openId, setOpenId] = useState<string | null>(null)
  // The card a pointer came over last: its open face is mounted, unseen, before it is
  // pressed, so an open does not mount it in the frame the motion starts on.
  const [near, setNear] = useState<string | null>(null)
  // Cards still closing (a run of switches can leave several): each keeps its open face until its close ends.
  const [closing, setClosing] = useState<ReadonlySet<string>>(() => new Set())
  const [, redraw] = useReducer((n: number) => n + 1, 0)
  const [size, setSize] = useState({ W: OPEN_W, room: OPEN_MAX_H, roomAll: OPEN_MAX_H, past: 0 })
  const [minimized, setMinimized] = useState(readMinimized)
  // The tray folds with a card at its open size: its copy (`foldGhosts`) stands over the page until it has gone.
  const [foldsCard, setFoldsCard] = useState(false)
  const [said, setSaid] = useState('')
  const [fade, setFade] = useState({ l: false, r: false })
  // The tray's width at rest: the lines over it are as wide, so their edges stand on the tray's.
  const [noticeW, setNoticeW] = useState<number>()
  // The tray folding to the pill or back (`foldMotion`): the box it folds from, while the fold runs.
  const fold = useRef<{ from: Size; expand: boolean } | null>(null)
  // The face the fold leaves, drawn going while the new one comes (`foldGhosts`).
  const ghosts = useRef(new FoldGhosts())
  const ghostHost = useRef<HTMLDivElement>(null)
  const tray = useRef<HTMLDivElement>(null)
  const strip = useRef<HTMLDivElement>(null)
  const rowBox = useRef<HTMLDivElement>(null)
  const rowMaskBox = useRef<HTMLDivElement>(null)
  const rowContent = useRef<HTMLDivElement>(null)
  // The row's one clock for every open, close and switch (`rowMotion`).
  const driver = useRef(new RowMotion())
  const [viewW, setViewW] = useState(() => (typeof window === 'undefined' ? 1280 : window.innerWidth))
  const countN = useRef<HTMLSpanElement>(null)
  const parts = useRef(new Map<string, TrayCardParts>())
  const lifted = useRef<{ id: string; W: number; H: number; narrow: boolean } | null>(null)
  const motions = useRef(new Set<Motion>())
  // Each card's running motions and flight, so a card that comes back can stop its own.
  const motionsBy = useRef(new Map<string, Set<Motion>>())
  const flights = useRef(new Map<string, FlightHandle>())
  const [gone, setGone] = useState<readonly Gone[]>([])
  const [allDone, setAllDone] = useState(false)
  const [quietExit, setQuietExit] = useState(false)
  const allDoneTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  /** The withdrawn cards whose leave has started and not yet ended. */
  const leavingIds = useRef(new Set<string>())
  /** The cards answered from here with when each was asked, and the one of them that came back and is still to be scrolled into view. */
  const sentIds = useRef(new Map<string, string | undefined>())
  const reveal = useRef<string | null>(null)
  const sentTimers = useRef(new Set<ReturnType<typeof setTimeout>>())
  const smallW = narrow ? SMALL_W_NARROW : SMALL_W
  const rowsRef = useRef<DecisionCard[]>([])
  // The cards the gateway lists now: a card leaving the row is not one focus can land on.
  const cardsRef = useRef(cards)
  cardsRef.current = cards
  // The card the last focus inside the tray was in, so a card made inert under focus is still known as focused.
  const focusCard = useRef<string | null>(null)
  // The room the dock takes under the page (`dockReserve`): the area's content and the tray's box in it.
  const inner = useRef<HTMLDivElement>(null)
  const trayBox = useRef<HTMLDivElement>(null)
  const reserve = useRef<DockReserve | null>(null)
  reserve.current ??= new DockReserve(undefined, reduced)
  reserve.current.setReduced(reduced)
  /** The tray's room starts to close: all of it but what stands above the tray (its notices and the gap before it). */
  const leaveRoom = (timing?: ReserveTiming) => {
    const r = reserve.current, box = trayBox.current, c = inner.current
    if (!r || !box || !c) return
    const above = box.previousElementSibling ? box.offsetTop - GAP_AREA : 0
    r.leave(c.getBoundingClientRect().height - Math.max(0, above), timing)
  }

  const partsOf = useCallback((id: string): CardParts | null => {
    const p = parts.current.get(id)
    if (!p?.slot || !p.card || !tray.current || !strip.current) return null
    return { tray: tray.current, strip: strip.current, slot: p.slot, card: p.card, small: p.small, large: p.large, rider: p.rider, title: p.title, cover: p.cover, layer: p.layer }
  }, [])

  // The row is measured again once the last motion ends: a motion's frames scroll the row,
  // and reading the row's layout in each of them would cost the frame it is drawn in.
  const measureRef = useRef<() => void>(() => {})
  const track = (m: Motion, id?: string) => {
    motions.current.add(m)
    const own = id ? (motionsBy.current.get(id) ?? new Set<Motion>()) : null
    if (id && own) { own.add(m); motionsBy.current.set(id, own) }
    void m.finished.then(() => {
      motions.current.delete(m)
      own?.delete(m)
      if (motions.current.size === 0) measureRef.current()
    })
    return m
  }
  const stopFor = (id: string) => {
    driver.current.drop(id)
    for (const m of motionsBy.current.get(id) ?? []) { m.stop(); motions.current.delete(m) }
    motionsBy.current.delete(id)
    flights.current.get(id)?.cancel()
    flights.current.delete(id)
  }

  // A focus move that runs later than the press (a timer, an animation's end) happens only
  // while the tray still holds focus, or focus fell to the page when the pressed control
  // left. Once the owner has moved elsewhere (the composer, another page part) it stays there.
  const trayOwnsFocus = useCallback(() => {
    const a = document.activeElement
    return !a || a === document.body || !!tray.current?.contains(a)
  }, [])

  useEffect(() => {
    const el = tray.current
    if (!el) return
    const onIn = (e: FocusEvent) => { focusCard.current = (e.target as HTMLElement).closest<HTMLElement>('[data-card-id]')?.dataset.cardId ?? null }
    el.addEventListener('focusin', onIn)
    return () => el.removeEventListener('focusin', onIn)
  })

  // After a card has left: the card now in its place, else the one before it, else the tray's count.
  const focusAt = useCallback((at: number, gone: string) => {
    if (!trayOwnsFocus()) return
    const rest = rowsRef.current.filter(c => c.card_id !== gone && cardsRef.current.some(x => x.card_id === c.card_id))
    const next = rest[Math.min(at, rest.length - 1)]
    const el = next ? parts.current.get(next.card_id)?.small : null
    if (el) el.focus({ preventScroll: true })
    else document.getElementById('main-content')?.focus({ preventScroll: true })
  }, [trayOwnsFocus])

  const onFly = useCallback((l: Leaving) => {
    const id = l.card.card_id
    const p = partsOf(id)
    if (lifted.current?.id === id) lifted.current = null
    if (p && !reduced) {
      const f = launchFlight({
        card: p.card, target: () => countN.current, palette, late: !narrow,
        onDone: () => { if (flights.current.get(id) === f) flights.current.delete(id) },
      })
      flights.current.set(id, f)
      // The row closes the card's place from the flight's first frame, the last card's too.
      track(slideOut(p.tray, p.slot, false, () => {}), id)
    }
    focusAt(l.at, id)
  }, [focusAt, narrow, palette, partsOf, reduced])

  // The last answered card has landed: the count shows a tick and "All answered", and the
  // tray leaves once the landing's effect is over.
  const onLand = useCallback((l: Leaving) => {
    if (rowsRef.current.some(c => c.card_id !== l.card.card_id)) return
    setAllDone(true)
    setSaid(t('decisionCards.said_all_answered'))
    if (allDoneTimer.current) clearTimeout(allDoneTimer.current)
    allDoneTimer.current = setTimeout(() => { allDoneTimer.current = null; setAllDone(false) }, TRAY_LEAVES_AFTER_LANDING_MS)
  }, [t])

  const leave = useLeaving({ reduced, onFly, onLand })
  // A card that left the gateway's list without an answer from here is kept in the row
  // from the very render its list arrives in, so its element never leaves and comes back.
  const prevCards = useRef<readonly DecisionCard[]>([])
  const prevRows = useRef<readonly DecisionCard[]>([])
  const pending = useMemo(() => {
    const now = new Set(cards.map(c => c.card_id))
    const out: Gone[] = []
    for (const c of prevCards.current) {
      if (now.has(c.card_id) || leave.leaving.some(l => l.card.card_id === c.card_id) || gone.some(g => g.card.card_id === c.card_id)) continue
      out.push({ card: c, at: Math.max(0, prevRows.current.findIndex(x => x.card_id === c.card_id)), wasOpen: lifted.current?.id === c.card_id })
    }
    return out
  }, [cards, leave.leaving, gone])
  const rows = useMemo(() => rowOf(cards, [...leave.leaving, ...gone, ...pending]), [cards, leave.leaving, gone, pending])
  rowsRef.current = rows
  useLayoutEffect(() => { prevRows.current = rows }, [rows])
  const leavingOf = useMemo(() => new Map(leave.leaving.map(l => [l.card.card_id, l])), [leave.leaving])

  const slugs = useMemo(() => [...new Set(rows.map(c => memberSlugOf(c.slot) ?? c.owner_name))], [rows])
  const roster = useMemberRosterViews(slugs)
  const faceOf = useCallback((c: DecisionCard): Face => {
    const v = roster.get(memberSlugOf(c.slot) ?? c.owner_name)
    return { name: v?.display_name || c.owner_name, avatar: v?.avatar }
  }, [roster])
  const faces = useMemo(() => {
    const seen = new Map<string, Face>()
    for (const c of rows) if (!seen.has(c.owner_name)) seen.set(c.owner_name, faceOf(c))
    return [...seen.values()].slice(0, 3)
  }, [faceOf, rows])

  const openCardData = rows.find(c => c.card_id === openId) ?? null

  // A card leaving under the owner's focus hands it on, as an answered card does.
  const handFocusOn = (g: Gone) => {
    const a = document.activeElement
    const slot = parts.current.get(g.card.card_id)?.slot
    if (slot?.contains(a) || ((!a || a === document.body) && focusCard.current === g.card.card_id)) focusAt(g.at, g.card.card_id)
  }

  // A card that left the list without an answer from this tray (the Bot withdrew it, it
  // expired, or it was answered in another tab) does not fly: it leaves with the
  // pre-flight page's withdraw (`WITHDRAW_*`), its neighbours filling in over the same
  // time, and the count drops when it starts.
  useLayoutEffect(() => {
    prevCards.current = cards
    if (!pending.length) return
    for (const g of pending) {
      handFocusOn(g)
      const name = faceOf(g.card).name
      const expired = !!g.card.expires_at && Date.parse(g.card.expires_at) <= Date.now()
      setSaid(t(expired ? 'decisionCards.expired_said' : 'decisionCards.gone_said', { name, title: g.card.title }))
      // The open card closes back to its small card first (the close in the open effect), then leaves as any card does.
      if (g.wasOpen) setOpenId(null)
    }
    setGone(gs => [...gs, ...pending])
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cards])

  // A withdrawn card leaves on the row's one clock (`RowMotion.withdraw`), which also lands an
  // open card's close first, holds a card open beside it, and tells this tray when it has gone.
  const leaveGone = (g: Gone) => {
    const id = g.card.card_id
    leavingIds.current.add(id)
    const others = rowsRef.current.some(c => c.card_id !== id && !goneRef.current.some(x => x.card.card_id === c.card_id))
    const p = partsOf(id)
    const finish = () => {
      if (!leavingIds.current.delete(id)) return
      // Its motions end first, so none of their last frames lands after the reset below.
      stopFor(id)
      // Read again: a card that arrived while this one left keeps the tray.
      const stays = rowsRef.current.some(c => c.card_id !== id && !goneRef.current.some(x => x.card.card_id === c.card_id))
      if (stays) { if (p) trayAtRest(p.tray); reserve.current?.stay() } else setQuietExit(true)
      setGone(gs => gs.filter(x => x.card.card_id !== id))
    }
    const host = hostOf()
    if (!p || !host) { queueMicrotask(finish); return }
    track(driver.current.withdraw(host, id, { ms: WITHDRAW_MS, last: !others, done: finish }), id)
    // The last card's withdraw is the tray's exit: its room closes from this frame, on the clock the tray fades on.
    if (!others && !reduced) leaveRoom(LAST_WITHDRAW)
  }
  // A card the gateway lists again (its withdraw rolled back, its queued answer cancelled) stops leaving and rests.
  const goneRef = useRef<readonly Gone[]>([])
  goneRef.current = gone
  useLayoutEffect(() => {
    const listed = (id: string) => cards.some(c => c.card_id === id)
    const asked = new Map(cards.map(c => [c.card_id, c.created_at]))
    // One answered from here is brought into the row's view, gone from the row already or not, and its landing's effect ends.
    // A new question under its id is a new card and moves nothing.
    for (const [id, at] of sentIds.current) {
      if (!asked.has(id)) continue
      sentIds.current.delete(id)
      if (asked.get(id) !== at) continue
      reveal.current = id
      flights.current.get(id)?.cancel()
      flights.current.delete(id)
    }
    const back = gone.filter(g => listed(g.card.card_id)), flown = leave.leaving.filter(l => listed(l.card.card_id))
    if (!back.length && !flown.length) return
    for (const { card: { card_id: id } } of [...back, ...flown]) {
      leavingIds.current.delete(id)
      stopFor(id)
      const p = partsOf(id)
      if (p) { backInRow(p); trayAtRest(p.tray) }
    }
    // Its flight stops with its landing, and the tray stands where the row's closing had begun to move it from.
    for (const l of flown) leave.stop(l.card.card_id)
    if (flown.length && !lifted.current && tray.current) { tray.current.dataset.pin = '0'; tray.current.style.transform = '' }
    reserve.current?.stay()
    setGone(gs => gs.filter(x => !back.includes(x)))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cards])
  useLayoutEffect(() => {
    for (const g of gone) {
      const id = g.card.card_id
      if (leavingIds.current.has(id)) continue
      if (g.answerId === undefined) { leaveGone(g); continue }
      // A sent card says where its answer went for the hold, then leaves.
      leavingIds.current.add(id)
      const timer = setTimeout(() => { sentTimers.current.delete(timer); if (leavingIds.current.has(id)) leaveGone(g) }, HOLD_MS)
      sentTimers.current.add(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [gone])

  // A card arriving while the tray says "All answered" brings the count back.
  useEffect(() => {
    if (cards.length === 0) return
    if (allDoneTimer.current) { clearTimeout(allDoneTimer.current); allDoneTimer.current = null }
    setAllDone(false)
    setQuietExit(false)
    // A tray whose last card was leaving keeps its room for the card that came.
    reserve.current?.stay()
  }, [cards.length])

  // Parts of cards no longer in the row are let go.
  useEffect(() => {
    const ids = new Set(rows.map(c => c.card_id))
    for (const k of [...parts.current.keys()]) if (!ids.has(k)) parts.current.delete(k)
  }, [rows])

  // The row's gap: on a phone a share of the screen's width (`phoneRow`), the same open or at rest.
  const rowGap = narrow ? phoneRow(viewW).gap : GAP
  // The row's mask follows the cards lifted over it: after every frame the row draws, every
  // render and every measure.
  const drawMask = useCallback(() => {
    const b = rowMaskBox.current, s = strip.current
    if (b && s) drawRowMask(b, s, narrow)
  }, [narrow])
  const hostOf = useCallback((): RowHost | null => {
    const tr = tray.current, st = strip.current, ct = rowContent.current
    if (!tr || !st || !ct) return null
    const order = rowsRef.current.flatMap(c => { const q = partsOf(c.card_id); return q ? [{ id: c.card_id, parts: q }] : [] })
    return { tray: tr, strip: st, content: ct, gap: rowGap, order, w0: smallW, narrow, reduced, fresh: partsOf, drawn: drawMask }
  }, [drawMask, narrow, partsOf, reduced, rowGap, smallW])

  // An open card whose content grows or shrinks (its page opening) keeps
  // its box around it.
  useEffect(() => {
    if (!openId || typeof ResizeObserver === 'undefined') return
    const face = parts.current.get(openId)?.large
    if (!face) return
    const ro = new ResizeObserver(() => {
      const lf = lifted.current
      if (!lf || lf.id !== openId || (motionsBy.current.get(openId)?.size ?? 0) > 0) return
      const tr = tray.current
      if (!tr) return
      const H = openGeometry(readPage(tr, narrow, face), lf).H
      if (Math.abs(H - lf.H) < 0.5) return
      lf.H = H
      const host = hostOf()
      if (host) driver.current.still(host, openId, lf.W, H)
    })
    ro.observe(face)
    return () => ro.disconnect()
  }, [openId, narrow, partsOf, hostOf])

  const stretch = (id: string, scroll: number) => {
    const lf = lifted.current, tr = tray.current, face = parts.current.get(id)?.large, host = hostOf()
    if (lf?.id !== id || !tr || !face || !host) return
    lf.H = openGeometry(readPage(tr, narrow, face), lf).H
    track(driver.current.stretch(host, id, lf.H, scroll), id)
  }

  // Open, close and switch, by what `openId` says now: one motion of the whole row, which takes
  // over any motion still running from where it is drawn.
  useLayoutEffect(() => {
    const prev = lifted.current
    if ((prev?.id ?? null) === openId) return
    // An answered card leaves by its flight, not by a close.
    if (prev && leavingOf.has(prev.id)) driver.current.drop(prev.id)
    lifted.current = null
    const host = hostOf()
    const p = openId ? partsOf(openId) : null
    if (!host || (openId && !p?.large)) return
    const H = p?.large && tray.current ? openGeometry(readPage(tray.current, narrow, p.large), { W: size.W, narrow }).H : 0
    if (openId) lifted.current = { id: openId, W: size.W, H, narrow }
    // Only a close that runs marks the card closing, since only the motion's end clears the mark.
    if (prev && !leavingOf.has(prev.id) && partsOf(prev.id)) setClosing(c => new Set([...c, prev.id]).add(prev.id))
    if (openId) setClosing(c => { if (!c.has(openId)) return c; const n = new Set(c); n.delete(openId); return n })
    track(driver.current.go(host, openId ? { id: openId, W: size.W, H } : null, () => {
      setClosing(new Set())
      // The open face goes with the close's last frame, also when it ran in one step.
      redraw()
      const lf = lifted.current
      if (!trayOwnsFocus()) return
      if (lf) {
        // Send when it can go. With no answer picked (none recommended, none chosen) the
        // card's title, which a screen reader reads, so no focus ring makes an answer look
        // picked; the next Tab reaches the first answer, or the page link on a card with a
        // page. Else the first answer to pick, else any control still enabled, so focus
        // never stays on the hidden opener.
        const large = partsOf(lf.id)?.large
        const picked = large?.querySelector('[role="radio"][aria-checked="true"]')
        const title = picked ? null : large?.querySelector<HTMLElement>('h3')
        if (title) title.tabIndex = -1
        const to = large?.querySelector<HTMLElement>('[data-decision-send]:not(:disabled)')
          ?? title
          ?? large?.querySelector<HTMLElement>('[role="radio"]:not(:disabled)')
          ?? large?.querySelector<HTMLElement>('button:not(:disabled), [role="button"]')
        to?.focus({ preventScroll: true })
      }
      else if (prev) {
        // A card the row cuts at an end is scrolled into view as it takes focus, so focus never sits on a card not drawn.
        const q = cardsRef.current.some(c => c.card_id === prev.id) ? parts.current.get(prev.id) : null
        q?.small?.focus({ preventScroll: !q.card?.dataset.cut })
      }
    }), openId ?? prev?.id)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openId])

  // The pill takes the row off the page, so the close above finds no row to move: the driver forgets
  // the row it drew, and the row the pill opens again starts at rest.
  useLayoutEffect(() => {
    if (minimized) driver.current.rowGone()
  }, [minimized])

  // The row's cut ends fade; a vertical wheel scrolls it sideways; an open card follows its slot.
  const measure = useCallback(() => {
    const s = strip.current
    if (!s) return
    // A wide row that scrolls holds a whole number of cards beside one edge fade, so at
    // its scroll end the last card sits one card gap from the end controls. A phone row
    // takes the whole room instead: its open card and peeks are shares of the width.
    const box = rowBox.current, tr = tray.current
    if (box && tr) {
      let cap = ''
      if (!narrow) {
        const maxW = openGeometry(readPage(tr, narrow), null).trayMax
        const fixed = tr.getBoundingClientRect().width - (box.getBoundingClientRect().width - 2 * ROW_BLEED_PX)
        const room = maxW - fixed, step = smallW + rowGap
        const n = s.querySelectorAll('[data-testid=decision-card-slot]').length
        if (n * step - rowGap > room + 0.5) {
          const k = Math.max(1, Math.floor((room - EDGE_FADE_PX + rowGap) / step))
          cap = `${k * step - rowGap + EDGE_FADE_PX + 2 * ROW_BLEED_PX}px`
        }
      }
      if (box.style.maxWidth !== cap) box.style.maxWidth = cap
    }
    const scrolls = s.scrollWidth > s.clientWidth + 0.5
    const host0 = hostOf()
    // The driver learns of a page that crossed the phone breakpoint even with no card open.
    if (host0) { driver.current.setHost(host0); driver.current.phoneCut(host0) }
    setFade(f => {
      const l = scrolls && s.scrollLeft > 1, r = scrolls && s.scrollLeft < s.scrollWidth - s.clientWidth - 1
      return f.l === l && f.r === r ? f : { l, r }
    })
    const lf = lifted.current
    const back = !lf && motions.current.size === 0 && reveal.current ? parts.current.get(reveal.current)?.slot : null
    if (back) {
      reveal.current = null
      // Whole, clear of the end fades, moving no further than it must.
      const pad = ROW_BLEED_PX + EDGE_FADE_PX, r = back.getBoundingClientRect()
      const to = revealScroll(s.scrollLeft, r.left - s.getBoundingClientRect().left + s.scrollLeft - pad, r.width, s.clientWidth - 2 * pad, s.scrollWidth - s.clientWidth)
      if (Math.abs(to - s.scrollLeft) > 1) s.scrollTo({ left: to, behavior: reduced ? 'auto' : 'smooth' })
    }
    if (!lf && motions.current.size === 0) setNoticeW(trayBox.current?.offsetWidth || undefined)
    if (lf && motions.current.size === 0) {
      const p = partsOf(lf.id)
      // An open card follows the page (`openGeometry`): its width, the room above the row
      // and its height, its slot, its visible title and the tray's pin.
      if (p && tr && p.large) {
        const g = openGeometry(readPage(tr, narrow), lf)
        p.large.style.maxHeight = `${(p.large.dataset.all === '' ? g.roomAll : g.room).toFixed(2)}px`
        p.large.style.width = `${g.W.toFixed(2)}px`
        // Its height follows the content at that width.
        const H = openGeometry(readPage(tr, narrow, p.large), lf).H
        Object.assign(lf, { W: g.W, H, narrow })
        // The shared title stands on the heading as the heading wraps at this width.
        settleTitle(p, smallW)
        // The tray stays pinned where it stood, inside the area as it is now.
        if (!narrow) pinTray(tr, tr.getBoundingClientRect().left)
        setSize(z => (Math.abs(z.W - g.W) > 0.5 || Math.abs(z.room - g.room) > 0.5 || Math.abs(z.roomAll - g.roomAll) > 0.5 || z.past !== g.past ? { W: g.W, room: g.room, roomAll: g.roomAll, past: g.past } : z))
      }
      // Every measure, not only when the width changed: a render that changes the resting width
      // (the narrow breakpoint) writes the slot's width back, and the card stands on it again
      // (centred with the cards beside it on a phone).
      const host = hostOf()
      if (p && host) driver.current.still(host, lf.id, lf.W, lf.H)
    }
    drawMask()
  }, [partsOf, smallW, narrow, reduced, rowGap, hostOf, drawMask])
  measureRef.current = measure
  useLayoutEffect(measure, [measure, rows, minimized, narrow])

  const refocusToggle = useRef(false)
  useLayoutEffect(() => {
    if (!refocusToggle.current) return
    refocusToggle.current = false
    if (trayOwnsFocus()) tray.current?.querySelector<HTMLElement>('[data-tray-toggle]')?.focus({ preventScroll: true })
  }, [minimized, trayOwnsFocus])
  // The area's width settles after the first layout (the sidebar, the page): the row's
  // whole-card width follows it.
  const area = useRef<HTMLElement>(null)
  useEffect(() => {
    const el = area.current
    if (!el || typeof ResizeObserver === 'undefined') return
    // Its width only: its height moves on every frame the dock's room comes or goes (`dockReserve`).
    let w = -1
    const ro = new ResizeObserver(() => {
      const now = el.getBoundingClientRect().width
      if (Math.abs(now - w) < 0.5) return
      w = now
      measure()
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [measure, on])

  // The room the dock takes under the page comes and goes on the dock's own motion, so the
  // chat above settles frame by frame and never jumps by the dock's height (`dockReserve`).
  useLayoutEffect(() => {
    const s = area.current, c = inner.current, r = reserve.current
    if (!s || !c || !r) return
    r.attach(s, c)
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(entries => {
      const e = entries[entries.length - 1]
      const h = e?.borderBoxSize?.[0]?.blockSize ?? c.getBoundingClientRect().height
      r.measure(h, fold.current ? 'fold' : 'slide')
    })
    ro.observe(c)
    return () => { ro.disconnect(); r.stop() }
  }, [on])
  // A fold is drawn on the room's own frames, so the tray's plate stands on the room's top in
  // every one: it never covers the composer above it and never leaves room it does not fill.
  useLayoutEffect(() => {
    const r = reserve.current
    if (!r) return
    const parts = () => {
      const box = trayBox.current
      return { box, plate: box?.querySelector<HTMLElement>('[data-tray-plate]') ?? null, face: box?.querySelector<HTMLElement>('[data-tray-face]') ?? null }
    }
    r.onFrame = f => {
      const fd = fold.current
      if (!fd) return
      const { box, plate, face } = parts()
      if (f.mode !== 'fold' || !box || !plate) {
        fold.current = null
        ghosts.current.clear()
        setFoldsCard(false)
        clearFold(plate, face)
        if (box) box.style.pointerEvents = ''
        return
      }
      const p = Math.abs(f.to - f.from) > 0.5 ? (f.room - f.from) / (f.to - f.from) : 1
      // Its box is the tray's layout box (the fold moves only what is drawn in it).
      const d = foldAt(fd.from, { w: box.offsetWidth, h: box.offsetHeight }, p, f.u, fd.expand)
      drawFold(plate, face, d)
      ghosts.current.draw(d.plate, f.u)
      // The box stands where the plate does not yet: it takes no press meant for the page under it.
      box.style.pointerEvents = 'none'
    }
    return () => { r.onFrame = null }
  }, [on])
  useEffect(() => {
    const s = strip.current
    if (!s) return
    const wheel = (e: WheelEvent) => {
      // An open card stands on its slot: the row holds its scroll while one is open (its
      // `overflow-x: hidden`), and a wheel keeps its own default, so the open card's body scrolls.
      if (lifted.current) return
      if (Math.abs(e.deltaY) <= Math.abs(e.deltaX) || s.scrollWidth <= s.clientWidth) return
      e.preventDefault()
      s.scrollBy({ left: e.deltaY })
    }
    s.addEventListener('wheel', wheel, { passive: false })
    const resized = () => { setViewW(window.innerWidth); measure() }
    window.addEventListener('resize', resized)
    return () => {
      s.removeEventListener('wheel', wheel)
      window.removeEventListener('resize', resized)
    }
  })

  useEscapeLayer(!!openId, () => { setOpenId(null) })

  useEffect(() => () => {
    driver.current.stopAll()
    for (const m of motions.current) m.stop()
    for (const f of flights.current.values()) f.cancel()
    if (allDoneTimer.current) clearTimeout(allDoneTimer.current)
    for (const s of sentTimers.current) clearTimeout(s)
  }, [])

  // A card that left the list without an answer from here (answered elsewhere, withdrawn) closes.
  useEffect(() => {
    if (openId && !rows.some(c => c.card_id === openId)) setOpenId(null)
  }, [openId, rows])

  const open = (c: DecisionCard) => {
    const tr = tray.current
    if (!tr || openId === c.card_id) return
    // Known and accepted: an answered card still holding its done face flies at once.
    for (const l of leave.leaving) if (l.stage === 'done') leave.fly(l.card.card_id)
    const g = openGeometry(readPage(tr, narrow), null)
    setSize({ W: g.W, room: g.room, roomAll: g.roomAll, past: g.past })
    setOpenId(c.card_id)
    setNear(null)
  }

  // The card stays as it is, its answer marked as on its way, until the gateway takes it (`onSent`).
  const onAnswer = (c: DecisionCard, answerId: string, label: string) => {
    if (answer(c, answerId, label)) setSaid(t('decisionCards.sending'))
  }

  sentRef.current = ({ card: c, answerId, label }) => {
    const bot = faceOf(c).name
    const at = rows.findIndex(x => sameOpen(x, c))
    sentIds.current.set(c.card_id, c.created_at)
    if (at >= 0 && c.card_id === openId) {
      leave.start({ card: c, at, answerId, label, bot })
      setOpenId(null)
      if (trayOwnsFocus()) parts.current.get(c.card_id)?.card?.focus({ preventScroll: true })
    } else if (at >= 0) {
      // Closed while its answer was on its way: it leaves from its place in the row.
      const g: Gone = { card: c, at, wasOpen: false, answerId }
      handFocusOn(g)
      setGone(gs => [...gs, g])
    }
    const others = rows.filter(x => x.card_id !== c.card_id && !leavingOf.has(x.card_id)
      && !gone.some(g => g.card.card_id === x.card_id) && !pending.some(g => g.card.card_id === x.card_id))
    // Still waiting for the owner: not the ones whose answer is on its way.
    const left = others.filter(x => !sending.has(x.card_id)).length
    // The last card's "All answered." is said at its landing (`onLand`); under reduced
    // motion there is no landing, so it is said now.
    setSaid(left > 0 ? t('decisionCards.said_left', { name: bot, n: left })
      : reduced && !others.length ? t('decisionCards.said_all_answered') : t('decisionCards.said_sent', { name: bot }))
  }

  // Leaving for the Bot's chat asks the page on screen first (an unsaved edit there
  // keeps it, and the card stays open).
  const ask = (c: DecisionCard) => {
    const to = `/members?member=${encodeURIComponent(c.owner_name)}`
    guardedLeave(() => {
      setOpenId(null)
      navigate(to)
    }, to)
  }

  const minimize = (v: boolean) => {
    // The toggle that was pressed leaves the tree; a keyboard user's focus moves to the one that replaces it.
    refocusToggle.current = !!tray.current?.contains(document.activeElement)
    setOpenId(null)
    const box = trayBox.current
    // The fold starts from the box as it is drawn now (a fold taken over mid-way, from its plate).
    const plate = box?.querySelector<HTMLElement>('[data-tray-plate]')
    const from = plate?.style.height ? { w: parseFloat(plate.style.width), h: parseFloat(plate.style.height) } : box ? { w: box.offsetWidth, h: box.offsetHeight } : null
    fold.current = !reduced && from ? { from, expand: !v } : null
    // The face it shows now stays, going, while the new one comes: no frame shows an empty plate.
    const face = box?.querySelector<HTMLElement>('[data-tray-face]')
    if (fold.current && box && face && ghostHost.current) {
      ghosts.current.take(ghostHost.current, face, { w: box.offsetWidth, h: box.offsetHeight }, v)
      // A fold the room never draws (no change of its height to follow) leaves no copy behind.
      window.setTimeout(() => { if (!reserve.current?.moving) { ghosts.current.clear(); setFoldsCard(false) } }, MIN_MS * 2)
      if (v && face.querySelector('[data-card-large]')) setFoldsCard(true)
    } else { ghosts.current.clear(); setFoldsCard(false) }
    setMinimized(v)
    try { localStorage.setItem(MIN_KEY, v ? '1' : '0') } catch { /* private mode: the choice lasts this page */ }
  }

  // The room under the tray goes with the tray: a failed read with no tray keeps it here.
  const trayShown = rows.length > 0 || allDone
  // The tray's exit has begun (its element stays until the exit ends): the room it took starts
  // closing now, the tray sinking with it, so the chat settles while the tray fades. A tray that
  // comes back keeps its room.
  useLayoutEffect(() => {
    if (trayShown) reserve.current?.stay()
    else leaveRoom()
  }, [trayShown])
  const anyLifted = on && (openId !== null || closing.size > 0 || leave.leaving.length > 0 || gone.length > 0 || pending.length > 0 || foldsCard)
  // While a card is lifted, from its open to the end of its close or of the fold it goes with, the page is marked: the sessions
  // sidebar (`OverlayDrawer`, z 60) then stands at 42, over the scrim (41) and under the room (43).
  useLayoutEffect(() => {
    if (!anyLifted) return
    document.documentElement.setAttribute('data-decision-card-open', '')
    return () => document.documentElement.removeAttribute('data-decision-card-open')
  }, [anyLifted])
  // Last of the layout effects, so the mask and the lifted cards' shadows follow what every effect
  // before it laid out in this commit.
  useLayoutEffect(drawMask)

  if (!on) return null
  const shown = !trayShown && listFailed
  // A card leaving without an answer stops counting when it starts to go; the last one
  // keeps the 1 until the tray has gone with it.
  const count = rows.length > 0 ? Math.max(1, rows.length - gone.length - pending.length) : allDone ? 1 : 0
  // The row does not snap while a card moves on it: a snap would move the row under the motion.
  // On a phone the cards beside the open one are drawn as their own open faces, and a switch
  // moves the row through the cards between: those within three places of an open or closing card.
  const faceShown = new Set<string>()
  if (narrow) {
    const near = [openId, ...closing].map(id => rows.findIndex(c => c.card_id === id)).filter(i => i >= 0)
    rows.forEach((c, i) => { if (near.some(j => Math.abs(i - j) <= 3)) faceShown.add(c.card_id) })
  }
  // Said in the refused card while it stands open, since it covers the line over the tray.
  const refusedHere = refusal !== null && openCardData !== null && sameQuestion(refusal.card, openCardData)
  // The answered card holding its done face is still the card in front: the label and
  // the dimmed page stay until it takes off.
  const holding = leave.leaving.find(l => l.stage === 'done')?.card ?? null
  const frontCard = openCardData ?? holding
  const frontFace = frontCard ? faceOf(frontCard) : null
  const fx = {
    '--count-fg': rgbCss(palette.countFg),
    '--fx-main': rgbCss(palette.main),
    '--fx-neighbour': rgbCss(palette.neighbour),
    '--fx-contrast': rgbCss(palette.contrast),
    '--fx-highlight': rgbCss(palette.highlight),
  } as React.CSSProperties

  return (
    <section
      aria-label={t('decisionCards.region_label')}
      ref={area}
      data-testid="decision-tray-area"
      // Its content stands on its bottom edge, so the room's motion (`dockReserve`) moves
      // only the page above and, as the dock comes and goes, the dock with it.
      className={`relative flex-none flex flex-col justify-end pointer-events-none ${anyLifted ? '' : 'z-[41]'}`}
      style={fx}
    >
      <p className="sr-only" role="status" aria-live="polite" data-testid="decision-tray-said">{said}</p>
      {/* The page dims under an open card; a press on it closes the card. */}
      <AnimatePresence>
        {frontCard !== null && (
          <motion.div
            key="scrim"
            role="presentation"
            aria-hidden
            data-testid="decision-tray-scrim"
            // It dims with the card, on the open's own time and curve from its first frame, as the mock's does.
            initial={reduced ? false : { opacity: 0 }}
            animate={{ opacity: 1, transition: { duration: OPEN_MS / 1000, ease: 'easeInOut' } }}
            exit={reduced ? undefined : { opacity: 0, transition: { duration: SCRIM_OUT_MS / 1000, ease: 'easeOut' } }}
            className="fixed inset-0 z-[41] pointer-events-auto bg-[color-mix(in_srgb,var(--bg)_62%,var(--decision-scrim-tint))] [[data-mode=dark]_&]:bg-black/50"
            onClick={() => setOpenId(null)}
          />
        )}
      </AnimatePresence>
      <div
        ref={inner}
        data-testid="decision-tray-room"
        className="relative z-[43] flex-none flex flex-col items-center gap-2 w-full"
        style={{ paddingLeft: TRAY_SIDE, paddingRight: TRAY_SIDE, paddingBottom: shown ? TRAY_BOTTOM : 0 }}
      >
      {(listFailed || (listStale && !refusal) || (refusal && !refusedHere)) && (
        <div data-testid="decision-tray-notices" className="flex flex-col gap-2 w-full pointer-events-auto" style={{ width: minimized || !trayShown ? undefined : noticeW, maxWidth: `min(${TRAY_CAP}px, 100%)` }}>
          {/* No hand-off: what the page above the tray holds (a chat draft, a form) is unsaved local state. */}
          {listFailed && <div className={NOTICE_BOX}><ErrorNotice message={t('decisionCards.list_unavailable')} variant="inline" /></div>}
          {/* No hand-off: the same unsaved page. A refused answer already says what
              happened, so the stale line stays out of its way. */}
          {listStale && !refusal && <div className={NOTICE_BOX}><ErrorNotice message={t('decisionCards.list_stale')} variant="inline" impact="partial" /></div>}
          {/* No hand-off: the same unsaved page. */}
          {refusal && !refusedHere && <div className={NOTICE_BOX}><ErrorNotice message={refusalText(refusal.refusal, t)} variant="inline" onDismiss={dismissRefusal} /></div>}
        </div>
      )}
      <AnimatePresence>
        {trayShown && (
          <motion.div
            key="tray"
            ref={trayBox}
            initial={reduced ? false : TRAY_ENTER}
            animate={TRAY_SHOWN}
            data-testid="decision-tray"
            data-minimized={minimized || undefined}
            exit={reduced ? undefined : quietExit ? QUIET_EXIT : TRAY_LEAVE_EXIT}
            className="relative pointer-events-auto"
            style={{ maxWidth: `min(${TRAY_CAP}px, 100%)`, borderRadius: minimized ? 16 : 18, marginBottom: TRAY_BOTTOM }}
          >
            <div ref={tray} className="relative" style={{ width: 'max-content', maxWidth: '100%', borderRadius: 'inherit' }}>
            <div aria-hidden data-tray-plate="" className="absolute inset-0 rounded-[inherit] bg-[color-mix(in_srgb,var(--bg-elevated)_94%,transparent)] shadow-[0_0_0_1px_var(--border),0_8px_24px_rgba(0,0,0,.12)]" />
            {/* The face a fold leaves, going (`foldGhosts`); React renders nothing in it. */}
            <div ref={ghostHost} aria-hidden data-tray-ghosts="" className="absolute inset-0 pointer-events-none" />
            {minimized
              ? (
                <Clickable
                  data-testid="decision-tray-pill"
                  data-tray-face=""
                  data-tray-toggle=""
                  aria-label={t('decisionCards.expand', { n: count })}
                  onClick={() => minimize(false)}
                  className="relative flex items-center gap-2 px-2 whitespace-nowrap rounded-[16px] focus-visible:outline-2 focus-visible:outline-accent"
                  style={{ height: PILL_H }}
                >
                  <FaceStack faces={faces} size={20} ring={1.5} />
                  <span className="inline-grid place-items-center min-w-[22px] h-[22px] rounded-[11px] px-[7px] bg-accent-subtle text-[12px] font-bold tabular-nums" style={{ color: 'var(--count-fg)' }}>
                    {count}
                  </span>
                </Clickable>
              )
              : (
                <div
                  data-tray-face=""
                  className="relative flex items-end"
                  style={{ gap: GAP, padding: `${TRAY_PAD.top}px ${TRAY_PAD.right}px ${TRAY_PAD.bottom}px ${TRAY_PAD.left}px` }}
                >
                  <TrayCount ref={countN} count={count} faces={faces} front={frontFace} width={narrow ? FRONT_W_NARROW : FRONT_W} reduced={reduced} allDone={allDone} />
                  {/* The row's cut ends fade out through a mask on a box around the row
                      (`rowFade`), so the tray's own plate shows there whatever its colour and
                      translucency, and a card lifted over the row is drawn whole. */}
                  {/* Laid out as the mask box is; a lifted card's ring and shadow are drawn in it, over the box (`liftShadows`). */}
                  <div data-row-wrap="" className="relative min-w-0 flex">
                  <div ref={rowMaskBox} data-row-mask="" className="min-w-0 flex" style={rowMaskStyle(fade, size.roomAll, narrow ? Math.ceil(viewW) : MASK_SIDE + size.past)}>
                  <div ref={rowBox} className="relative min-w-0 flex pointer-events-auto" style={{ marginLeft: -ROW_BLEED_PX, marginRight: -ROW_BLEED_PX }}>
                  <div
                    ref={strip}
                    data-testid="decision-tray-row"
                    onScroll={() => { if (motions.current.size === 0) measure() }}
                    className="min-w-0 overflow-x-auto overflow-y-hidden scrollbar-none"
                    style={{
                      paddingTop: 14, marginTop: -14, paddingBottom: TRAY_PAD.bottom, marginBottom: -TRAY_PAD.bottom,
                      scrollSnapType: anyLifted ? 'none' : narrow ? 'x mandatory' : 'x proximity',
                      // A person cannot scroll the row from under an open card; the motions still set its scroll.
                      overflowX: openId ? 'hidden' : undefined,
                      scrollPaddingInline: ROW_BLEED_PX + EDGE_FADE_PX, overscrollBehaviorX: 'contain',
                    }}
                  >
                    {/* A card high with no card in it, so the tray keeps its height while its last card's place has closed. */}
                    <div ref={rowContent} className="flex items-end w-max" style={{ gap: rowGap, paddingLeft: ROW_BLEED_PX, paddingRight: ROW_BLEED_PX, minHeight: SMALL_H }}>
                      {rows.map((c, i) => {
                        const l = leavingOf.get(c.card_id)
                        const g = gone.find(x => x.card.card_id === c.card_id) ?? pending.find(x => x.card.card_id === c.card_id)
                        // A card leaving open keeps its open face while it goes.
                        const stage = l ? 'done' : c.card_id === openId ? 'open' : 'rest'
                        const face = faceOf(c)
                        // Drawn at its open size; a card near one only has its open face mounted, hidden.
                        const raised = c.card_id === openId || closing.has(c.card_id) || c.card_id === lifted.current?.id || !!l || !!g?.wasOpen
                        return (
                          <TrayCard
                            key={c.card_id}
                            card={c}
                            botName={face.name}
                            avatar={face.avatar}
                            smallW={smallW}
                            stage={stage}
                            // The card still lifted (its close starts in this commit) keeps its open face.
                            showLarge={raised || faceShown.has(c.card_id) || (near === c.card_id && stage === 'rest')}
                            raised={raised}
                            gone={!!g}
                            openW={size.W}
                            room={size.room}
                            roomAll={size.roomAll}
                            titleId={`${baseId}-t${i}`}
                            done={l ? { label: l.label } : null}
                            sending={sending.get(c.card_id) ?? l?.answerId ?? g?.answerId}
                            sent={!!l || g?.answerId !== undefined}
                            pressed={pressed(c)}
                            refused={refusedHere && c.card_id === openId ? { text: refusalText(refusal.refusal, t), onDismiss: dismissRefusal } : undefined}
                            reduced={reduced}
                            parts={p => { parts.current.set(c.card_id, p) }}
                            onOpen={() => open(c)}
                            onStretch={scroll => stretch(c.card_id, scroll)}
                            onNear={() => { if (near !== c.card_id && c.card_id !== openId) setNear(c.card_id) }}
                            onAnswer={onAnswer}
                            onAsk={() => ask(c)}
                          />
                        )
                      })}
                    </div>
                  </div>
                  </div>
                  </div>
                  </div>
                  <div className="flex-none self-stretch flex flex-col" style={{ marginTop: -12 }}>
                    <Btn
                      aria-label={t('decisionCards.minimize')}
                      data-testid="decision-tray-minimize"
                      data-tray-toggle=""
                      onClick={() => minimize(true)}
                      className="w-[26px] h-[26px] p-0 justify-center border-0 bg-transparent text-muted hover:bg-bg-hover"
                    >
                      <Minus size={14} aria-hidden />
                    </Btn>
                  </div>
                </div>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
      </div>
    </section>
  )
}

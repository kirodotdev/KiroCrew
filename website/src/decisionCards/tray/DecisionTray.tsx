/**
 * The decision tray: one flat tray at the bottom of the window that holds the owner's
 * waiting decision cards from every Bot and chat, the newest first or last (`cardOrder`).
 *
 * Shown only while the `decision_cards` Feature Preview is on and something waits (a
 * card, an answer still leaving, a list that could not be read). The count on the left
 * says how many wait; the row beside it scrolls sideways when the cards do not fit, its
 * cut ends fading over `EDGE_FADE_PX`. A card opens in place: its slot grows to the open
 * width and pushes the cards beside it aside, on one clock (`trayMotion`). An answer goes
 * to the card's own chat and Bot in the background (`useDecisionCards`), and nothing here waits for
 * it: at the press the count drops and the card shows its done face for the hold, then flies back
 * to the count (`useLeaving`, `flightLayer`). A card whose answer the gateway will not take comes
 * back with the answer picked, and the tray says what to do. The layout and motion follow a mock the
 * maintainer approved; its numbers live in `constants.ts`. The tray minimizes to a pill with
 * the count in the top bar, or under the page's title where that bar has no place for it
 * (`TrayBarIcon`, `iconFlight`). A swipe or an arrow key goes from an open card to the one beside
 * it (`cardSwipe`) and never answers.
 *
 * The tray stands over the page, at the middle of the window's bottom edge, takes no room from
 * it and is minimized until something brings it up: a press on its icon, or, unless its setting is
 * off (`opensNewCards`), a new card while the owner is not using a chat's input box (`composerUse`)
 * and has no dialog open. A card that comes while they are brings it up once they are done; no card
 * does so twice (`arrival`). Escape or a press anywhere else makes an open card small again, and one
 * more puts the tray away. Minimize, typing in a chat and the last answer put it away at once. The
 * answers picked and not sent are kept.
 *
 * A phone (`useIsMobile`) has no tray, only the pill and the open cards. A new card moves the pill a
 * little and brings nothing up; with the setting on it opens itself, by the same rules and once the
 * keyboard has gone. A press on the pill opens the first card. Minimize, Escape, a press beside
 * it and the last answer go back to the pill; a finger that pulls the card down does not. The cards
 * stand clear of the home bar and the keyboard.
 */
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useReducer, useRef, useState, type ReactNode } from 'react'
import { flushSync } from 'react-dom'
import { MASK_SIDE, drawRowMask, noRowMask, rowMaskBox as rowMaskStyle } from './rowFade'
import { useTranslation } from 'react-i18next'
import { AnimatePresence, motion, type HTMLMotionProps } from 'framer-motion'
import { Minus } from 'lucide-react'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { CuedScrollBox } from '../../components/chat-input/CuedScrollBox'
import { useEscapeLayer } from '../../hooks/useEscapeLayer'
import { fmtNumber } from '../../i18n/format'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { useIsMobile } from '../../hooks/useIsMobile'
import { pinchZoomed, useVisualViewport } from '../../hooks/useVisualViewport'
import { BLUR_LEADS_MS, BUSY_MS, EXPECT_MS, LONGEST_LEAD_MS, LONGEST_STILL_MS, REPORT_LAG_MS, TAP_BLUR_MS, isLead, keyboardBelow, likelyKeyboard, nextLead, readSeen, writeSeen } from '../../hooks/useKeyboardChatViewport'
import { focusWithoutPan, pansToFocusedField, watchFieldTaps } from '../../utils/focusWithoutPan'
import { BACK_LAG_MS } from '../../utils/keyboardSpring'
import { startPutRight, watchKeyboardStart } from '../../utils/keyboardStart'
import { DECLINED_ANSWER_ID, sameOpen, sameQuestion, type DecisionCard } from '../../api/decisionCards'
import { useBots, type Bot } from '../BotFace'
import { useDecisionCards, type SentAnswer } from '../useDecisionCards'
import { COMMAND_OVER, COMMAND_REFUSED, COMMAND_TAKEN, CommandCards, commandOf, useCommandCards, type CommandCardHost } from '../useCommandCards'
import {
  CARD_GLYPH_PX, CARD_LINE_BOTTOM, DECLINE_OUT_MS, DOCK_IN_FADE_SHARE, DOCK_IN_MS, EASE_TRAY_OUT, EDGE_FADE_PX, FLIGHT_MS, FRONT_W, READ_HOLD_MS, GAP, OPEN_MAX_H, PHONE_BOTTOM, OPEN_ROW_MAX, OPEN_W,
  ROW_BLEED_PX, ROW_FADE_MS, SCRIM_OUT_MS, SMALL_H, SMALL_W, FLOAT_BOTTOM, TRAY_BOTTOM, TRAY_CAP, TRAY_LEAVES_AFTER_LANDING_MS,
  TRAY_OUT_MS, TRAY_PAD, TRAY_SIDE, WAIT_POLL_MS, WITHDRAW_MS,
} from './constants'
import { DockReserve, LAST_WITHDRAW, type ReserveTiming } from './dockReserve'
import { fadeAway, launchFlight, type FlightHandle } from './flightLayer'
import { themePalette, rgbCss, type FlightPalette } from './palette'
import {
  backInRow, pinTray, settleTitle, trayAtRest, slideOut, type CardParts, type Motion,
} from './trayMotion'
import { RowMotion, type RowHost } from './rowMotion'
import { FOLD_TURNS, foldOf, layFold, leaveFold, type Fold } from './stretchFace'
import { openGeometry, phoneRow, phoneSide, readPage, refusedBox } from './openFit'
import { footHeight } from './cardFoot'
import { revealScroll } from './motionFrame'
import { PageDim } from './PageDim'
import { PAGE_DIM_SLOT_ID } from './pageDimSlot'
import { CARD_BUTTON, DIM, TRAY_BUTTON, awayTransition } from './trayPaint'
import { DeclineKey, useAsked, type DeclineKeyProps } from './DeclineKey'
import { TrayCard, type TrayCardParts } from './TrayCard'
import { TrayCount } from './TrayCount'
import { useLeaving, type Leaving } from './useLeaving'
import { useBarSlot } from './barSlot'
import { useRehearsal } from './rehearse'
import { byTime, orderCards, rowOf } from './cardOrder'
import { KeySteps, keyWay, pullRow, swipeCard } from './cardSwipe'
import { onTitle, panOpen, wheelOpen } from './rowPan'
import { boxOf, flyIcon, partsIn, still, type Box, type FlightParts, type IconFlight } from './iconFlight'
import { realCard } from './realCard'
import { keepView, RowQuiet, rowView } from './rowKeep'
import { RowShift } from './rowShift'
import { RecentAnswers } from './RecentAnswers'
import { TrayBarIcon } from './TrayBarIcon'
import { TraySettingsMenu } from './TraySettingsMenu'
import { opensNewCards, useTraySettings } from './traySettings'
import { TraySlide, drawPin } from './traySlide'
import { PageStill, comingOf, noteOpened, notOpenedYet } from './arrival'
import { ComposerUse } from './composerUse'
import { computerPace, cssEase, keyboardPace, phonePace, type Pace } from './pace'
import { dialogOpen, watchDialogs } from './dialogOver'
import { KEYBOARD_PX, TrayStand, isText } from './trayStand'
import { escapeFromAnotherDialog, escapeFromOpenMenu } from '../../components/chat-input/escapeOwners'

/** The tray's settings stand open. */
const panelOpen = () => document.querySelector('[data-tray-panel]:not([inert])') !== null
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

/** A card that goes with no answer sent: it fades where it stands, and nothing says that one went. */
const sentNothing = (answerId: string) => answerId === DECLINED_ANSWER_ID || answerId === COMMAND_OVER

/** A card leaving the row without a flight: it left the gateway's list without an answer from this tray. */
interface Gone { card: DecisionCard; at: number; wasOpen: boolean }
const NOTICE_BOX = 'rounded-lg border border-border bg-bg-elevated px-3 py-2'
/** A keyboard put away for a card is taken as gone by then, whatever the page was told. */
const KEYBOARD_GOES_MS = 1000
/** A press on the pill that lifted with no click after it was no press. */
const NO_CLICK_MS = 300
/** Just under the top bar. */
const UNDER_BAR = 'calc(var(--safe-area-top, env(safe-area-inset-top)) + 52px)'
/** The gap between the area's notices and the tray (its `gap-2`). */
const GAP_AREA = 8
/** The first cards of the row, whose own drawings are kept drawn ahead: each is a page of its own. */
const DRAWN_AHEAD = 3
/** A minimized tray kept laid out where it will stand, unseen, so that those drawings are drawn. It takes no room and no press. */
const KEPT_LAID_OUT: React.CSSProperties = { visibility: 'hidden', position: 'fixed', bottom: 'var(--safe-area-bottom, env(safe-area-inset-bottom))', width: 'fit-content', marginInline: 'auto' }

/** Whether the page is *max* px wide or narrower. */
function useNarrow(max: number): boolean {
  const query = `(max-width: ${max}px)`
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

/** The minimized tray's icon, while it is there. */
const barIconIn = (slot: HTMLElement | null) => slot?.querySelector<HTMLElement>('[data-testid=decision-bar-icon]') ?? null

export default function DecisionTray() {
  const { t } = useTranslation()
  const sentRef = useRef<(s: SentAnswer & { receipt?: ReactNode; chatNote?: string }) => void>(() => {})
  const putAwayRef = useRef(() => {})
  const { on, loaded, cards: asking, pressed, listFailed, listStale, refused, answer, dismissRefused } = useDecisionCards(s => sentRef.current(s))
  const reduced = useReducedMotion()
  const settings = useTraySettings()
  // The shell's own choice, for its top bar too: a phone has no tray, at any width.
  const phone = useIsMobile()
  // Its open cards stand side by side, as on any page this narrow.
  const narrow = useNarrow(OPEN_ROW_MAX) || phone
  // A page with no place in its top bar (a computer's layout on a touch screen, focus mode, an app that fills the window) has the tray's own, under its title.
  const [pageSlot, setPageSlot] = useState<HTMLElement | null>(null)
  const barSlot = useBarSlot(phone) ?? pageSlot
  const below = phone ? PHONE_BOTTOM : narrow ? TRAY_BOTTOM : FLOAT_BOTTOM
  /** How much of the page's bottom is covered under the open cards (`footHeight`). */
  const [foot, setFoot] = useState(0)
  // What a phone's keyboard covers of the window's bottom: the tray stands on it. A browser that makes the window itself shorter says 0; a pinched page is left alone.
  const seen = useVisualViewport()
  // A phone may lay the page out for its keyboard first and tell of what is seen later: until then what was covered is as it was.
  const byLayout = useRef<typeof seen | null>(null)
  /** This phone does. */
  const laysOut = useRef(false)
  const seenRef = useRef(seen)
  seenRef.current = seen
  const covered = useRef(0)
  const lift = pinchZoomed() || typeof window === 'undefined' ? 0 : byLayout.current === seen ? covered.current : Math.max(0, Math.round(window.innerHeight - seen.offsetTop - seen.height))
  covered.current = lift
  // One that a press has just put away is still told as up until it has gone: what opens goes to where it will stand.
  const stand = useRef(new TrayStand()).current
  const windowH = typeof window === 'undefined' ? 0 : window.innerHeight
  // The keyboard a field in the tray is bringing up, as tall as the last one here, until the page is told of it.
  const [expects, setExpects] = useState<{ height: number; at: number } | null>(null)
  const stands = stand.going ? 0 : Math.max(lift, expects ? expects.height - Math.max(0, stand.taken(lift) - lift) : 0)
  // How cards open and close here: as this layout's own sidebar does.
  const pace = phone ? phonePace : computerPace
  const palette = useThemePalette()
  const baseId = useId()
  const [openId, setOpenId] = useState<string | null>(null)
  // On an iPhone's keyboard its last key stands at the end of what is seen, as the chat's input box does (`useKeyboardChatViewport`): its own room goes on under it.
  const sinks = narrow && !!openId && !stand.going && Math.max(stand.taken(lift), stands) >= KEYBOARD_PX && pansToFocusedField() ? CARD_LINE_BOTTOM : 0
  const hostRef = useRef<CommandCardHost | null>(null)
  const commands = useCommandCards(on, openId, hostRef)
  const listed = useMemo(() => byTime(asking, commands.cards), [asking, commands.cards])
  const { hold, release, drop, scope, runErrors, clearRunError } = commands
  /** What went wrong with an answer whose command card is gone, or beside a run: each line stays until it is dismissed. */
  const [told, setTold] = useState<readonly { id: string; title: string; message: string }[]>([])
  const commandHost = useMemo<CommandCardHost>(() => ({
    hold, release, scope, runErrors, clearRunError,
    finish: (card, { label, as, receipt, chatNote }) => { drop(card); sentRef.current({ card, answerId: as === 'over' ? COMMAND_OVER : as === 'refused' ? COMMAND_REFUSED : COMMAND_TAKEN, label, receipt, chatNote }) },
    // A newer word on a card takes the place of the one before it.
    tell: (card, message) => setTold(l => [...l.filter(x => x.id !== card.card_id), { id: card.card_id, title: card.title, message }]),
    putAway: () => putAwayRef.current(),
  }), [hold, release, drop, scope, runErrors, clearRunError])
  hostRef.current = commandHost
  // The last press on the dimmed page came with the tray's settings open.
  const closesPanel = useRef(false)
  // The card a pointer came over last: its open face is mounted, unseen, before it is
  // pressed, so an open does not mount it in the frame the motion starts on.
  const [near, setNear] = useState<string | null>(null)
  // Cards still closing (a run of switches can leave several): each keeps its open face until its close ends.
  const [closing, setClosing] = useState<ReadonlySet<string>>(() => new Set())
  const [, redraw] = useReducer((n: number) => n + 1, 0)
  const [size, setSize] = useState({ W: OPEN_W, room: OPEN_MAX_H, past: 0 })
  const sizeRef = useRef(size)
  sizeRef.current = size
  const toSize = useCallback((g: { W: number; room: number; past: number }) => {
    setSize(z => (Math.abs(z.W - g.W) > 0.5 || Math.abs(z.room - g.room) > 0.5 || z.past !== g.past ? { W: g.W, room: g.room, past: g.past } : z))
  }, [])
  const [minimized, setMinimized] = useState(true)
  /** A finger is down on a phone's pill: the tray and its first card are laid out, unseen, so nothing is left to wait for when it lifts. */
  const [armed, setArmed] = useState(false)
  const armedRef = useRef(armed)
  armedRef.current = armed
  const [said, setSaid] = useState<ReactNode>('')
  const [fade, setFade] = useState({ l: false, r: false })
  const [noticeW, setNoticeW] = useState<number>() // The tray's width at rest: the lines over it are as wide, so their edges stand on the tray's.
  // Its way to its icon or back (`iconFlight`): where it goes, and what left.
  const [flying, setFlying] = useState<'bar' | 'tray' | null>(null)
  const iconFlight = useRef<IconFlight | null>(null)
  const takeOff = useRef<{ copy: HTMLElement; box: Box; shadow: string; parts: FlightParts['trayParts']; rest?: FlightParts['rest'] } | null>(null)
  /** The open card is on its way to the pill as itself (`realCard`): it stays the open card until it is there. */
  const goesDown = flying === 'bar' && openId !== null
  const goesDownRef = useRef(goesDown)
  goesDownRef.current = goesDown
  /** An open card is in flight either way: the row draws no mask over it. */
  const inFlight = useRef(false)
  /** The card opening now comes up with the tray (`bringOpen`). */
  const direct = useRef(false)
  /** A card opened from the pill, with no row of small cards before it, as a phone's always is: an answer goes on to the next one, and the last back into the pill. */
  const pillOpened = useRef(false)
  const fromPill = () => narrow && (phone || pillOpened.current)
  /** How many times a new card has come on a phone: the pill moves a little at each. */
  const [nudge, setNudge] = useState(0)
  /** The pill is in the top bar over the open card: an answered card lands on it. */
  const [pillUp, setPillUp] = useState(false)
  /** The tray goes to a pill that is drawn already. */
  const pillStood = useRef(false)
  /** A press or a swipe has chosen the card that opens next. */
  const chosen = useRef(false)
  const slide = useRef(new TraySlide())
  const shift = useRef(new RowShift())
  const quiet = useRef(new RowQuiet())
  const keys = useRef(new KeySteps())
  // The answers picked and not sent, kept for as long as the card waits: a press beside the tray puts it away.
  const picks = useRef(new Map<string, string>())
  const tray = useRef<HTMLDivElement>(null)
  const strip = useRef<HTMLDivElement>(null)
  const rowBox = useRef<HTMLDivElement>(null)
  const rowMaskBox = useRef<HTMLDivElement>(null)
  const rowContent = useRef<HTMLDivElement>(null)
  /** The buttons under a phone's open cards. */
  const gear = useRef<HTMLDivElement>(null)
  /** The lines under the top bar about a refused answer, or one whose card is gone: outside the area, and still the tray's own. */
  const refusedLine = useRef<HTMLDivElement>(null)
  // The row's one clock for every open, close and switch (`rowMotion`).
  const driver = useRef(new RowMotion())
  // Read in every render, as the open card's own width is (`readPage`): put away, the tray does not hear of a phone that is folded or turned.
  const viewW = typeof window === 'undefined' ? 1280 : window.innerWidth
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
  const smallW = SMALL_W
  const rowsRef = useRef<DecisionCard[]>([])
  // The cards the gateway lists now: a card leaving the row is not one focus can land on.
  const cardsRef = useRef<readonly DecisionCard[]>(listed)
  // The card the last focus inside the tray was in, so a card made inert under focus is still known as focused.
  const focusCard = useRef<string | null>(null)
  // The height of the tray's area (`dockReserve`): the area's content and the tray's box in it.
  const inner = useRef<HTMLDivElement>(null)
  const trayBox = useRef<HTMLDivElement>(null)
  const reserve = useRef<DockReserve | null>(null)
  reserve.current ??= new DockReserve(undefined, reduced)
  reserve.current.setReduced(reduced)
  reserve.current.fly = pace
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
    return { tray: tray.current, strip: strip.current, slot: p.slot, card: p.card, small: p.small, large: p.large, rider: p.rider, title: p.title, cover: p.cover, layer: p.layer, asked: p.asked }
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
    return !a || a === document.body || !!tray.current?.contains(a) || !!barSlot?.contains(a)
  }, [barSlot])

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

  /** What a card's own motions ask of the row, as the last render has it. */
  const steps = useRef<{ beside: (way: number) => DecisionCard | null; step: (way: -1 | 1) => void; open: (c: DecisionCard) => void; fromPill: () => boolean }>({ beside: () => null, step: () => {}, open: () => {}, fromPill })
  const onFly = useCallback((l: Leaving) => {
    const id = l.card.card_id
    const p = partsOf(id)
    const goesOn = steps.current.fromPill()
    const declined = sentNothing(l.answerId)
    // The last one left unanswered lands nowhere, so the tray goes with it and never stands empty with a count.
    // Cards opened from the pill have no tray: the pill goes once the card has.
    const takesTray = declined && !goesOn && !rowsRef.current.some(c => c.card_id !== id)
    const row = narrow ? undefined : computerPace(false), ms = takesTray ? 0 : declined ? row?.ms ?? DECLINE_OUT_MS : FLIGHT_MS
    if (!goesOn && lifted.current?.id === id) lifted.current = null
    if (p && !reduced) {
      const onDone = () => { if (flights.current.get(id) === f) flights.current.delete(id) }
      const f: FlightHandle = declined ? fadeAway(p.card, onDone, row) : launchFlight({
        card: p.card, target: () => (goesOn ? barIconIn(barSlot)?.querySelector('[data-fly=n]') ?? null : countN.current), palette, late: !narrow,
        // The card that opens next stands where the trail passes: its words stay clear.
        behind: () => { const o = lifted.current?.id; return o && o !== id ? parts.current.get(o)?.card ?? null : null },
        onDone,
      })
      flights.current.set(id, f)
      // The row closes the card's place from the flight's first frame, the last card's too. A row of open cards slides on instead.
      if (!goesOn && ms > 0) track(slideOut(p.tray, p.slot, false, () => {}, row), id)
    }
    if (!goesOn) { focusAt(l.at, id); return ms }
    // The row closes its place as the next card opens, chosen or not.
    driver.current.flies(id)
    if (chosen.current || !p) return ms
    const { beside, open } = steps.current, next = beside(1) ?? beside(-1)
    // With reduced motion the answered card leaves the row right after this: the next one opens while it is still there to go on from.
    if (next) { if (reduced) flushSync(() => open(next)); else open(next); return ms }
    // None is left: the row goes from under the card in flight, and the pill it lands on stays.
    setOpenId(null)
    setMinimized(true)
    focusAt(l.at, id)
    return ms
  }, [barSlot, focusAt, narrow, palette, partsOf, reduced])

  // The last answered card has landed: the count shows a tick and "All answered", and the
  // tray leaves once the landing's effect is over.
  const onLand = useCallback((l: Leaving) => {
    // One left unanswered shows no tick, also when the cards beside it went meanwhile.
    if (sentNothing(l.answerId) || rowsRef.current.some(c => c.card_id !== l.card.card_id)) return
    setAllDone(true)
    setSaid(t('decisionCards.said_all_answered'))
    if (allDoneTimer.current) clearTimeout(allDoneTimer.current)
    allDoneTimer.current = setTimeout(() => { allDoneTimer.current = null; setAllDone(false) }, TRAY_LEAVES_AFTER_LANDING_MS)
  }, [t])

  const leave = useLeaving({ reduced, onFly, onLand })
  // The row keeps its order while a card is open or leaving (`cardOrder`); an order that did not change is the same array.
  // So does one under a hand or still scrolling (`RowQuiet`): the card that came takes its place once it is quiet.
  // A card still lifted is one whose close starts in this commit.
  const holdOrder = openId !== null || lifted.current !== null || closing.size > 0 || leave.leaving.length > 0 || gone.length > 0 || quiet.current.busy
  const ordered = orderCards(listed, settings.newCards, holdOrder ? rowsRef.current.map(c => c.card_id) : null)
  quiet.current.onQuiet = holdOrder ? redraw : null
  const cards = ordered.length === cardsRef.current.length && ordered.every((c, i) => c === cardsRef.current[i]) ? cardsRef.current : ordered
  cardsRef.current = cards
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
  const rows = useMemo(() => rowOf(cards, [...leave.leaving, ...gone, ...pending], rowsRef.current.map(c => c.card_id)), [cards, leave.leaving, gone, pending])
  rowsRef.current = rows
  useLayoutEffect(() => { prevRows.current = rows }, [rows])
  const leavingOf = useMemo(() => new Map(leave.leaving.map(l => [l.card.card_id, l])), [leave.leaving])

  const botOf = useBots(rows)
  const faces = useMemo(() => {
    const seen = new Map<string, Bot>()
    for (const c of rows) if (!seen.has(c.owner_name)) seen.set(c.owner_name, botOf(c))
    return [...seen.values()].slice(0, 3)
  }, [botOf, rows])

  const openCardData = rows.find(c => c.card_id === openId) ?? null
  const asked = useAsked(openCardData && !leavingOf.has(openCardData.card_id) ? `${openCardData.card_id}:${openCardData.created_at ?? ''}` : null)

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
      const name = botOf(g.card).name
      const expired = !!g.card.expires_at && Date.parse(g.card.expires_at) <= Date.now()
      setSaid(t(expired ? 'decisionCards.expired_said' : 'decisionCards.gone_said', { name, title: g.card.title }))
      // The open card closes back to its small card first (the close in the open effect), then leaves as any card does.
      // A phone has no small card to close to: it goes back into the pill, and leaves the count there.
      if (g.wasOpen && phone && !armed) minimize(true)
      else if (g.wasOpen && !goesDown) setOpenId(null)
    }
    setGone(gs => [...gs, ...pending])
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cards])

  // A withdrawn card leaves on the row's one clock (`RowMotion.withdraw`), which also lands an
  // open card's close first, holds a card open beside it, and tells this tray when it has gone.
  const leaveGone = (g: Gone) => {
    const id = g.card.card_id
    slide.current.stop()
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
    // Minimized, it is kept laid out at most (`keepsFaces`), and nobody sees it go.
    if (!p || !host || minimized) { queueMicrotask(finish); return }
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
      if (asked.get(id) === at) {
        reveal.current = id
        flights.current.get(id)?.cancel()
        flights.current.delete(id)
      }
      // Out of the row already, it can still be on the page with a tray that fades: it is the same element, still hidden.
      const p = lifted.current?.id === id || leave.leaving.some(l => l.card.card_id === id) ? null : partsOf(id)
      if (p) { backInRow(p); trayAtRest(p.tray) }
    }
    const back = gone.filter(g => listed(g.card.card_id)), flown = leave.leaving.filter(l => listed(l.card.card_id))
    if (!back.length && !flown.length) return
    for (const { card: { card_id: id } } of [...back, ...flown]) {
      leavingIds.current.delete(id)
      // One from the pill that has not taken off yet still stands open: only its done face goes.
      if (lifted.current?.id === id && flown.some(l => l.card.card_id === id)) continue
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
    // On its way into a phone's pill it is still there, so the pill is there for it to land on.
    if ((phone && flying === 'bar') || goesDown) return
    for (const g of gone) {
      if (!leavingIds.current.has(g.card.card_id)) leaveGone(g)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [gone, phone, flying, goesDown])

  // A card arriving while the tray says "All answered" brings the count back.
  useEffect(() => {
    if (cards.length === 0) return
    if (allDoneTimer.current) { clearTimeout(allDoneTimer.current); allDoneTimer.current = null }
    setAllDone(false)
    setQuietExit(false)
    // A tray whose last card was leaving keeps its room for the card that came, and is drawn in full
    // again: here when that card has gone, in its own `finish` while it still leaves.
    reserve.current?.stay()
    if (tray.current && !leavingIds.current.size) trayAtRest(tray.current)
  }, [cards.length])

  // Parts of cards no longer in the row are let go.
  useEffect(() => {
    const ids = new Set(rows.map(c => c.card_id))
    for (const k of [...parts.current.keys()]) if (!ids.has(k)) parts.current.delete(k)
    for (const k of [...picks.current.keys()]) if (!ids.has(k.slice(0, k.indexOf(':')))) picks.current.delete(k)
  }, [rows])

  // The row's gap: on a phone a share of the screen's width (`phoneRow`), the same open or at rest.
  const rowGap = narrow ? phoneRow(viewW).gap : GAP
  // The row's mask follows the cards lifted over it: after every frame the row draws, every render and every measure.
  const drawMask = useCallback(() => {
    const b = rowMaskBox.current, s = strip.current
    if (b && s && !inFlight.current) drawRowMask(b, s, narrow)
  }, [narrow])
  const standsRef = useRef(stands)
  standsRef.current = stands
  /** The page as a phone's keyboard leaves it, with the tray where it comes to rest and not where it is on its way there. */
  const read = useCallback((tr: HTMLElement, face?: HTMLElement | null) => {
    const p = readPage(tr, narrow, face, refusedLine.current)
    return narrow ? { ...p, trayBottom: p.trayBottom - stand.off, viewH: (phone ? stand.openHeight : stand.height) - standsRef.current } : p
  }, [narrow, phone, stand])
  const hostOf = useCallback((): RowHost | null => {
    const tr = tray.current, st = strip.current, ct = rowContent.current
    if (!tr || !st || !ct) return null
    const order = rowsRef.current.flatMap(c => { const q = partsOf(c.card_id); return q ? [{ id: c.card_id, parts: q }] : [] })
    return { tray: tr, strip: st, content: ct, gap: rowGap, order, w0: smallW, narrow, pace, reduced, fresh: partsOf, drawn: drawMask }
  }, [drawMask, narrow, pace, partsOf, reduced, rowGap, smallW])

  // An open card whose content grows or shrinks (its page opening) keeps
  // its box around it.
  useEffect(() => {
    if (!openId || typeof ResizeObserver === 'undefined') return
    const face = parts.current.get(openId)?.large
    if (!face) return
    const ro = new ResizeObserver(() => {
      const lf = lifted.current
      if (!lf || lf.id !== openId || ((motionsBy.current.get(openId)?.size ?? 0) > 0 && !driver.current.nearly)) return
      // An answered card is a picture (`measure`).
      if (parts.current.get(openId)?.card?.dataset.stage === 'done') return
      const tr = tray.current
      // A window whose height has just changed has a keyboard come or go: the tray's own way there takes the card along.
      if (!tr || (narrow && window.innerHeight !== windowH)) return
      const H = openGeometry(read(tr, face), lf).H
      if (Math.abs(H - lf.H) < 0.5) return
      lf.H = H
      const host = hostOf()
      if (host) driver.current.still(host, openId, lf.W, H)
    })
    ro.observe(face)
    return () => ro.disconnect()
  }, [openId, read, partsOf, hostOf, narrow, windowH])
  // So do the cards beside a phone's open one: their details may come once they are drawn.
  useEffect(() => {
    if (!narrow || !openId || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => { const host = hostOf(); if (host) driver.current.refit(host) })
    for (const q of parts.current.values()) if (q.large) ro.observe(q.large)
    return () => ro.disconnect()
  }, [openId, narrow, hostOf, rows, closing])

  // Its reply box opened or shut with the keyboard, and so the card, on its way already.
  useEffect(() => {
    const face = openId ? parts.current.get(openId)?.large : null
    if (!openId || !face) return
    const turns = () => {
      const lf = lifted.current, tr = tray.current, fold = lf?.id === openId ? foldOf(face) : null
      if (!lf || !tr || !fold) return
      driver.current.refold(openId, fold, () => (lf.H = openGeometry(read(tr, face), lf).H))
    }
    face.addEventListener(FOLD_TURNS, turns)
    return () => face.removeEventListener(FOLD_TURNS, turns)
  }, [openId, read])

  useLayoutEffect(() => {
    const note = () => { if (tray.current && strip.current && !lifted.current && motions.current.size === 0) shift.current.note(tray.current, strip.current) }
    slide.current.atRest = note
    // Where the row stood before it was minimized is no place to come from: it is read where it stands now.
    if (!minimized) note()
  }, [minimized])

  /** The card a phone opened by itself (`bringUp`), until another is open or none is. */
  const byItself = useRef<string | null>(null)
  useLayoutEffect(() => { if (byItself.current !== openId) byItself.current = null }, [openId])
  /** The focus of the open card *id*. */
  const focusOpen = useCallback((id: string) => {
    // Send when it can go. With no answer picked (none recommended, none chosen) the
    // card's title, which a screen reader reads, so no focus ring makes an answer look
    // picked; the next Tab reaches the first answer, or the page link on a card with a
    // page. Else the first answer to pick, else any control still enabled, so focus
    // never stays on the hidden opener.
    // A card nobody pressed for takes it on its title alone: an Enter meant for the page sends nothing.
    const large = partsOf(id)?.large
    const alone = byItself.current === id
    const picked = !alone && large?.querySelector('[role="radio"][aria-checked="true"]')
    const title = picked ? null : large?.querySelector<HTMLElement>('h3')
    if (title) title.tabIndex = -1
    const to = alone ? title : large?.querySelector<HTMLElement>('[data-decision-send]:not(:disabled)')
      ?? title
      ?? large?.querySelector<HTMLElement>('[role="radio"]:not(:disabled)')
      ?? large?.querySelector<HTMLElement>('button:not(:disabled), [role="button"]')
    to?.focus({ preventScroll: true })
  }, [partsOf])

  // The keyboard came, went or was put away, or the tray came up: before anything below reads where the tray stands.
  // An open card's height goes with it, on the same time (`measure`).
  const follows = useRef(false)
  const going = stand.going
  const touchedAt = useRef(-Infinity)
  const pressedAt = useRef(0)
  /** When a frame told that the keyboard sets off (`watchKeyboardStart`). */
  const startsAt = useRef(0)
  /** The last frame since that press, and how long after the one before it that came. */
  const frames = useRef({ last: 0, gap: 0 })
  /** The tallest the keyboard has been since it came for the open card's box, at the width it came at. */
  const tallest = useRef({ height: 0, width: 0 })
  /** The pace of the keyboard's way now, which the tray and its open card go on. */
  const standPace = useRef<Pace>(keyboardPace(false))
  /** When that sets off, until the open card goes on it too. */
  const standSets = useRef<number | null>(null)
  /** How far over the page's bottom it comes to rest. */
  const stood = useRef(0)
  /** How far under the end of what is seen its room went when it last stood on a keyboard. */
  const sank = useRef(0)
  useLayoutEffect(() => {
    stand.noteHeight()
    if (!narrow || minimized) { stand.stop(); stood.current = 0; return }
    if (stand.going && !armed && stand.gone(lift)) stand.going = false
    const taken = stand.taken(lift), width = window.visualViewport?.width ?? 0, field = document.activeElement
    // The tallest keyboard since it came is kept, while the card's own box has the focus; the chat's box keeps its own.
    // One that got lower can be on its way out, in steps.
    const ours = taken >= KEYBOARD_PX && width > 0 && isText(field) && !!area.current?.contains(field)
    if (!ours || width !== tallest.current.width) tallest.current = { height: 0, width }
    if (pressedAt.current && taken >= KEYBOARD_PX) {
      // The page is told of the keyboard: how tall it is and how long it took are kept for the next one, the chat's box too. So
      // a time the chat would not keep is not kept: a busy page is told late, and some times no keyboard takes.
      const lead = Math.round((startsAt.current || performance.now() - REPORT_LAG_MS) - pressedAt.current)
      const late = !startsAt.current && Math.max(frames.current.gap, performance.now() - frames.current.last) > BUSY_MS
      const right = expects && pansToFocusedField() ? startPutRight(expects.at, startsAt.current > 0, performance.now() - REPORT_LAG_MS) : undefined
      if (right !== undefined && expects) standPace.current.retime?.(performance.now() - expects.at, expects.at - right)
      pressedAt.current = startsAt.current = 0
      if (ours) {
        const last = readSeen(width)?.lead
        tallest.current.height = taken
        writeSeen(width, { height: taken, lead: !late && isLead(lead) ? nextLead(lead, last) : last ?? 0 })
      }
      setExpects(null)
    } else if (tallest.current.height && taken > tallest.current.height) {
      // Taller than it was told at first: its time stays as kept.
      tallest.current.height = taken
      writeSeen(width, { height: taken, lead: readSeen(width)?.lead ?? 0 })
    }
    const up = !going && Math.max(taken, stands) > 0, now = performance.now()
    const to = up ? Math.max(taken, stands) - sinks : 0, from = stood.current - stand.offNow, turns = Math.abs(stand.offNow) >= 1
    // One called back on its way down has stayed where it was seen, and the keyboard comes from below the page again.
    const fresh = up && (from < 1 || (turns && !!standPace.current.stay && pansToFocusedField()))
    if (up) sank.current = sinks
    const under = !up || fresh ? keyboardBelow(viewW, windowH + stand.taken(0)) + sank.current : 0
    // On its way there already: it goes on as it does.
    const same = turns && Math.abs(to - stood.current) <= 0.5
    // A phone tells of one keyboard more than once. The open card goes on as it does too: what it grows by later is no keyboard's doing.
    follows.current = lifted.current !== null && (follows.current || !same)
    stood.current = to
    // The page laid out for a keyboard tells of one that has been on its way for a little. A press in the page takes the
    // focus first and the keyboard follows it; its own Done key takes both at once, and one on its way turns round from where it is.
    // A page that has its height back by then has a keyboard that went a while ago.
    const tall = stand.height, isBack = () => (laysOut.current && scrim ? scrim.clientHeight : window.visualViewport?.height ?? tall) > tall - KEYBOARD_PX
    const back = !up && !turns && pansToFocusedField() && isBack()
    const wait = fresh && under && !expects && byLayout.current === seenRef.current ? -REPORT_LAG_MS : up ? Math.max(0, (expects?.at ?? 0) - now) : back ? -BACK_LAG_MS : turns || now - touchedAt.current > TAP_BLUR_MS ? 0 : BLUR_LEADS_MS
    if (!same) standSets.current = now + wait
    if (!same) standPace.current = keyboardPace(up, fresh ? to : Math.abs(to - from), under, wait, turns && !fresh ? standPace.current.rises?.() : 0, turns || back || !pansToFocusedField() ? 0 : LONGEST_STILL_MS, isBack)
    // Its card goes on it by the same clock: one frame is one step for both.
    stand.place(area.current, reduced || armed ? null : same ? standPace.current : { ...standPace.current, wait: (standSets.current ?? now) - performance.now() })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lift, stands, sinks, windowH, narrow, minimized, going])
  const keyboardTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const keyboardStays = useCallback(() => {
    if (keyboardTimer.current) clearTimeout(keyboardTimer.current)
    keyboardTimer.current = null
    if (!stand.going) return
    stand.going = false
    redraw()
  }, [stand])
  /** A press opens a card: the keyboard goes, and the tray's place with it from this frame on. */
  const keyboardGoes = () => {
    if (!narrow || !stand.leave(lift)) return
    if (keyboardTimer.current) clearTimeout(keyboardTimer.current)
    keyboardTimer.current = setTimeout(keyboardStays, KEYBOARD_GOES_MS)
    flushSync(redraw)
  }
  useEffect(() => {
    // Typing somewhere again: the keyboard comes back, or never went.
    let expected: ReturnType<typeof setTimeout> | undefined, unwatch: (() => void) | undefined, beat = 0
    const beats = () => {
      const now = performance.now()
      frames.current = { last: now, gap: now - frames.current.last }
      beat = pressedAt.current ? requestAnimationFrame(beats) : 0
    }
    const back = (e: FocusEvent) => {
      if (!isText(e.target as Element)) return
      if (pansToFocusedField() && area.current?.contains(e.target as Node)) standPace.current.stay?.()
      keyboardStays()
      if (!narrow || !area.current?.contains(e.target as Node) || stand.taken(covered.current) >= KEYBOARD_PX) return
      const w = window.visualViewport?.width ?? 0, ios = pansToFocusedField(), last = reduced || pinchZoomed() ? undefined : likelyKeyboard(w)
      pressedAt.current = performance.now()
      frames.current = { last: pressedAt.current, gap: 0 }
      cancelAnimationFrame(beat)
      beat = requestAnimationFrame(beats)
      startsAt.current = 0
      clearTimeout(expected)
      unwatch?.()
      // None came: a hardware keyboard is attached. One that was expected is not expected again, and one that comes later is no answer to this press.
      expected = setTimeout(() => { if (pressedAt.current) { pressedAt.current = 0; if (last) writeSeen(w, null); setExpects(null) } }, EXPECT_MS)
      if (!last) return
      // An iPhone lays the page out for its keyboard some frames after that has set off: the card goes by the frame that tells, as the chat's own box does.
      if (ios) unwatch = watchKeyboardStart(pressedAt.current, last.lead, LONGEST_LEAD_MS, (at, sure) => {
        if (!pressedAt.current) return
        if (sure) startsAt.current = at
        flushSync(() => setExpects({ height: last.height, at }))
      })
      else setExpects({ height: last.height, at: pressedAt.current + last.lead })
    }
    // A field left for no other: its keyboard goes, however the page is told.
    const left = (e: FocusEvent) => {
      if (!narrow || !isText(e.target as Element) || isText(e.relatedTarget as Element | null) || !area.current?.contains(e.target as Node)) return
      pressedAt.current = 0
      unwatch?.()
      setExpects(null)
      // With reduced motion it goes there in one step, once the page is told.
      if (reduced || !stand.left(covered.current)) return
      if (keyboardTimer.current) clearTimeout(keyboardTimer.current)
      keyboardTimer.current = setTimeout(keyboardStays, KEYBOARD_GOES_MS)
      redraw()
    }
    const touched = () => { touchedAt.current = performance.now() }
    document.addEventListener('focusin', back)
    document.addEventListener('focusout', left)
    window.addEventListener('touchend', touched, { capture: true, passive: true })
    const untap = narrow && area.current ? watchFieldTaps(area.current, '[data-card-reply]', focusWithoutPan) : undefined
    return () => { clearTimeout(expected); cancelAnimationFrame(beat); unwatch?.(); untap?.(); document.removeEventListener('focusin', back); document.removeEventListener('focusout', left); window.removeEventListener('touchend', touched, { capture: true }); if (keyboardTimer.current) clearTimeout(keyboardTimer.current); stand.stop() }
  }, [keyboardStays, stand, narrow, on, reduced])

  // Open, close and switch, by what `openId` says now: one motion of the whole row, which takes
  // over any motion still running from where it is drawn.
  useLayoutEffect(() => {
    const prev = lifted.current
    if (openId) stand.opens()
    else stand.closes()
    if ((prev?.id ?? null) === openId) return
    // No close may run (the row is off the page): the order held for this card is let go all the same.
    if (openId === null) quiet.current.moved()
    slide.current.stop()
    // The motion below reads each card where it stands: one still on its way would be read, and left, off its place.
    shift.current.stop()
    // An answered card leaves by its flight, not by a close. Where the next one comes in its place, the row slides on from it.
    if (prev && openId === null && leavingOf.has(prev.id)) driver.current.drop(prev.id)
    lifted.current = null
    const host = hostOf()
    const p = openId ? partsOf(openId) : null
    if (!host || (openId && !p?.large)) return
    const H = p?.large && tray.current ? openGeometry(read(tray.current, p.large), { W: size.W, narrow }).H : 0
    if (openId) lifted.current = { id: openId, W: size.W, H, narrow }
    // Only a close that runs marks the card closing, since only the motion's end clears the mark.
    if (prev && !leavingOf.has(prev.id) && partsOf(prev.id)) setClosing(c => new Set([...c, prev.id]).add(prev.id))
    if (openId) setClosing(c => { if (!c.has(openId)) return c; const n = new Set(c); n.delete(openId); return n })
    // Opened with the tray, it is laid out open at once: the flight from the icon is the motion. So it is closed with a tray that has gone.
    track(driver.current.go(direct.current || minimized ? { ...host, reduced: true } : host, openId ? { id: openId, W: size.W, H } : null, () => {
      // A card that came meanwhile takes its place a moment later, once this motion is let go.
      quiet.current.moved()
      setClosing(new Set())
      // The open face goes with the close's last frame, also when it ran in one step.
      redraw()
      // Not drawn before the tray has landed: it takes the focus then.
      if (!trayOwnsFocus() || takeOff.current) return
      if (lifted.current) {
        // A field the owner has begun to type in on the way keeps the focus, and its keyboard.
        if (!isText(document.activeElement) || !partsOf(lifted.current.id)?.large?.contains(document.activeElement)) focusOpen(lifted.current.id)
      } else if (prev) {
        // A card the row cuts at an end is scrolled into view as it takes focus, so focus never sits on a card not drawn.
        const q = cardsRef.current.some(c => c.card_id === prev.id) ? parts.current.get(prev.id) : null
        q?.small?.focus({ preventScroll: !q.card?.dataset.cut })
      }
    }), openId ?? prev?.id)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openId])

  // Minimizing takes the row off the page, so the close above finds no row to move: the driver forgets
  // the row it drew, and the row the icon opens again starts at rest.
  const wasMinimized = useRef(minimized)
  useLayoutEffect(() => {
    // With reduced motion nothing travels: what takes the tray's place only fades in, here and in the top bar.
    if (reduced && wasMinimized.current !== minimized) trayBox.current?.animate?.([{ opacity: 0 }, { opacity: 1 }], ROW_FADE_MS)
    wasMinimized.current = minimized
    if (!minimized) return
    driver.current.rowGone()
    shift.current.last = null
    if (tray.current) drawPin(tray.current, 0)
  }, [minimized, reduced])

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
        const maxW = openGeometry(read(tr),null).trayMax
        const fixed = tr.offsetWidth - (box.offsetWidth - 2 * ROW_BLEED_PX)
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
    if (!lf && motions.current.size === 0) {
      setNoticeW(trayBox.current?.offsetWidth || undefined)
      if (tr) shift.current.note(tr, s)
      // The faces drawn ahead (`warmFaces`) are laid out at the size they open at, not again at the press.
      if (tr?.offsetWidth) toSize(openGeometry(read(tr), null))
    }
    // Answered and still holding its done face, it is a picture: laying it out again would show its question over that.
    // One still on its way with a keyboard that has turned round turns with it, from the height it is drawn at: later, its top would be off the page.
    const turns = !!lf && follows.current && narrow && !reduced && standSets.current !== null && motions.current.size === 1 && driver.current.stretchRoom(lf.id) !== undefined
    if (lf && (motions.current.size === 0 || turns) && !leavingOf.has(lf.id)) {
      const p = partsOf(lf.id)
      let grows = false, fold: Fold | null = null
      // An open card follows the page (`openGeometry`): its width, the room above the row
      // and its height, its slot, its visible title and the tray's pin.
      if (p && tr && p.large) {
        const g = openGeometry(read(tr),lf)
        const room = `${g.room.toFixed(2)}px`
        // On its way to this room already. What is measured once it is there is no keyboard's doing, and the card is given that at once.
        if (turns && driver.current.stretchRoom(lf.id) === room) { follows.current = false; return }
        p.large.style.maxHeight = room
        p.large.style.width = `${g.W.toFixed(2)}px`
        // Its evidence is fitted to the new room first, in the render this asks for (`CardScroll`).
        if (follows.current && narrow && Math.abs(g.room - sizeRef.current.room) > 0.5) { toSize(g); return }
        // Its height follows the content at that width.
        if (turns) driver.current.loosen()
        // A reply box on its way open or shut counts as it will be: the card goes to that height in one way, and takes the box along.
        fold = follows.current && narrow && !reduced ? foldOf(p.large) : null
        if (fold) layFold(fold)
        const H = openGeometry(read(tr, p.large), lf).H
        grows = follows.current && narrow && !reduced && (turns || Math.abs(H - lf.H) > 0.5)
        if (fold && !grows) { leaveFold(fold); fold = null }
        Object.assign(lf, { W: g.W, H, narrow })
        // The shared title stands on the heading as the heading wraps at this width.
        settleTitle(p, smallW)
        // The tray stays pinned where it stood, inside the area as it is now.
        if (!narrow) pinTray(tr, tr.getBoundingClientRect().left)
        toSize(g)
      }
      // Every measure, not only when the width changed: a render that changes the resting width
      // (the narrow breakpoint) writes the slot's width back, and the card stands on it again
      // (centred with the cards beside it on a phone).
      const host = hostOf()
      follows.current = false
      const sets = turns ? standSets.current : null
      standSets.current = null
      // With no keyboard on its way, such as for a line that comes under the top bar, it goes as it opened.
      const way = Math.abs(stand.offNow) < 1 ? pace(true) : sets === null ? standPace.current : { ...standPace.current, wait: sets - performance.now() }
      if (p && host && grows) track(driver.current.stretch(host, lf.id, lf.H, way, fold), lf.id)
      else {
        if (fold) leaveFold(fold)
        if (p && host) driver.current.still(host, lf.id, lf.W, lf.H)
      }
    }
    drawMask()
  }, [partsOf, smallW, narrow, reduced, rowGap, hostOf, drawMask, leavingOf, read, pace, stand, toSize])
  measureRef.current = measure
  // The keyboard came or went: an open card's room is read again.
  // And once its evidence is fitted to that room (`toSize`), its height with it.
  useLayoutEffect(() => { measureRef.current() }, [stands, windowH, going, size.room])
  // What fills the window tells when a phone has laid the page out for its keyboard, which can be some frames before the page is told.
  const [scrim, setScrim] = useState<HTMLDivElement | null>(null)
  useEffect(() => {
    if (!narrow || !scrim || typeof ResizeObserver === 'undefined') return
    let h = scrim.clientHeight
    const ro = new ResizeObserver(() => {
      const was = h
      h = scrim.clientHeight
      if (Math.abs(h - was) < KEYBOARD_PX) return
      laysOut.current = true
      byLayout.current = seenRef.current
      flushSync(redraw)
    })
    ro.observe(scrim)
    return () => ro.disconnect()
  }, [narrow, scrim])
  // So is where the input box under it ends, and once more when the card has landed: a keyboard has taken the box with it by then.
  useLayoutEffect(() => { if (narrow && openId) setFoot(footHeight(below + TRAY_PAD.bottom)) }, [narrow, openId, below, lift, windowH, viewW, flying])
  // Said in the refused card while it stands open, and else under the top bar with the card's title: over the tray, another open card would cover it.
  const refusedHere = refused !== null && openCardData !== null && sameQuestion(refused, openCardData)
  const refusedAway = refusedHere ? null : refused, refusedAt = refusedBox(windowH - stands)
  // A tall open card makes room for it, and takes the room back.
  const underBar = refusedAway !== null || told.length > 0
  useLayoutEffect(() => { follows.current = lifted.current !== null; measureRef.current() }, [refusedAway, told])
  // A phone's card fades at the row's ends by where it is drawn, so on its way too, and once more in its place.
  shift.current.onStep = narrow ? () => { const h = hostOf(); if (h && motions.current.size === 0) driver.current.phoneCut(h) } : null
  shift.current.onRest = () => { if (motions.current.size === 0) measureRef.current() }
  const order = rows.map(c => c.card_id).join('\n')
  useRehearsal(on && !narrow && !reduced && openId === null && closing.size === 0, order)
  // Read before the new order is on the page: the browser's snap moves the row as soon as it is.
  const viewWas = useMemo(() => {
    const tr = tray.current, s = strip.current
    // Each card where it is drawn now, on its way or scrolled, is where it sets out from.
    if (tr && s && shift.current.last && !lifted.current && motions.current.size === 0) shift.current.note(tr, s)
    return s ? rowView(s) : null
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [order])
  // Read before the measure below reads the row as it stands now.
  const rowWas = shift.current.last
  useLayoutEffect(() => {
    if (!viewWas || !strip.current || lifted.current || motions.current.size > 0) return
    shift.current.stop()
    keepView(viewWas, strip.current)
  }, [viewWas])
  useLayoutEffect(measure, [measure, rows, minimized, narrow])
  // A card came or the order changed with the row at rest: the cards go to their new places.
  useLayoutEffect(() => {
    const tr = tray.current, s = strip.current
    if (!tr || !s || lifted.current || motions.current.size > 0) return
    shift.current.run(rowWas, tr, s, narrow ? null : slide.current, reduced, narrow ? undefined : computerPace(true))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows])

  const refocusToggle = useRef(false)
  useLayoutEffect(() => {
    // Neither toggle is drawn while the tray is on its way to or from its icon.
    if (!refocusToggle.current || flying || takeOff.current) return
    refocusToggle.current = false
    if (!minimized && lifted.current) { if (trayOwnsFocus()) focusOpen(lifted.current.id); return }
    const at = minimized ? barSlot : tray.current
    if (trayOwnsFocus()) at?.querySelector<HTMLElement>('[data-tray-toggle]')?.focus({ preventScroll: true })
  }, [minimized, trayOwnsFocus, flying, barSlot, focusOpen])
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

  // The area's height comes and goes on the dock's own motion, frame by frame (`dockReserve`).
  useLayoutEffect(() => {
    const s = area.current, c = inner.current, r = reserve.current
    if (!s || !c || !r) return
    r.attach(s, c)
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(entries => {
      const e = entries[entries.length - 1]
      const h = e?.borderBoxSize?.[0]?.blockSize ?? c.getBoundingClientRect().height
      // On its way to or from its icon the tray is drawn over the page (`iconFlight`): the room follows that.
      r.measure(h, iconFlight.current || armedRef.current ? 'fly' : 'slide')
    })
    ro.observe(c)
    return () => { ro.disconnect(); r.stop() }
  }, [on])
  useEffect(() => {
    const s = strip.current
    if (!s) return
    const wheel = (e: WheelEvent) => {
      // An upright wheel stays the open card's, to scroll what it holds; a sideways one moves the row, and the card with it, also on the dimmed page: the card goes from under the pointer.
      if (lifted.current) { const slot = parts.current.get(lifted.current.id)?.slot; if (slot && !narrow) wheelOpen(e, s, slot, driver.current.busy); return }
      if (e.currentTarget !== s || Math.abs(e.deltaY) <= Math.abs(e.deltaX) || s.scrollWidth <= s.clientWidth) return
      e.preventDefault()
      s.scrollBy({ left: e.deltaY })
    }
    const heard = new AbortController(), { signal } = heard
    for (const e of [s, scrim]) e?.addEventListener('wheel', wheel, { passive: false, signal })
    s.addEventListener('click', e => { if (!phone && lifted.current && onTitle(e, lifted.current.id) && takesPress()) setOpenId(null) }, { signal })
    // A phone's window that only gets shorter or taller has a keyboard come or go: the open card follows in the render this asks for.
    const resized = () => { byLayout.current = null; redraw(); if (!narrow || !lifted.current || window.innerWidth !== viewW) measure() }
    window.addEventListener('resize', resized, { signal })
    return () => heard.abort()
  })

  // The tray's settings and a card's own menu, open over an open card, close first and leave it as it is.
  useEscapeLayer(!!openId && !goesDown, e => {
    if (escapeFromAnotherDialog(e, null) || escapeFromOpenMenu(e)) return 'yield'
    // A phone's open card closes into the icon, as a press beside it does: it has no row to go back to. So does one still on its way out of the icon.
    if (phone || flying) minimize(true)
    else setOpenId(null)
  })

  useEffect(() => () => {
    slide.current.stop()
    quiet.current.stop()
    shift.current.stop()
    keys.current.stop()
    iconFlight.current?.stop()
    driver.current.stopAll()
    for (const m of motions.current) m.stop()
    for (const f of flights.current.values()) f.cancel()
    if (allDoneTimer.current) clearTimeout(allDoneTimer.current)
  }, [])

  // A card that left the list without an answer from here (answered elsewhere, withdrawn) closes.
  useEffect(() => {
    if (openId && !rows.some(c => c.card_id === openId)) setOpenId(null)
  }, [openId, rows])

  const open = (c: DecisionCard) => {
    const tr = tray.current
    if (!tr || openId === c.card_id) return
    if (!direct.current) keyboardGoes()
    const g = openGeometry(read(tr),null)
    const go = () => {
      toSize(g)
      setOpenId(c.card_id)
      setNear(null)
    }
    // Known and accepted: an answered card still holding its done face flies at once.
    const held = leave.leaving.filter(l => l.stage === 'done')
    if (reduced && held.some(l => l.card.card_id === openId)) flushSync(go)
    else go()
    chosen.current = true
    for (const l of held) leave.fly(l.card.card_id)
    chosen.current = false
  }

  // The card beside the open one, past any that is leaving, and going to it: by a swipe or a key, never with an answer.
  const beside = (way: number): DecisionCard | null => {
    const stay = rows.filter(c => c.card_id === openId || (!leavingOf.has(c.card_id) && !gone.some(g => g.card.card_id === c.card_id)))
    const i = stay.findIndex(c => c.card_id === openId)
    return i < 0 ? null : stay[i + way] ?? null
  }
  const step = (way: -1 | 1) => {
    const to = beside(way)
    if (!to) return
    // In this frame: the row goes on from under the finger with no frame between.
    flushSync(() => {
      open(to)
      setSaid(t('decisionCards.tray_card_of', { n: fmtNumber(rows.findIndex(c => c.card_id === to.card_id) + 1), total: fmtNumber(rows.length) }))
    })
  }
  steps.current = { beside, step, open, fromPill }
  useEffect(() => {
    if (openId === null) return
    const k = keys.current
    const onKey = (e: KeyboardEvent) => {
      const at = e.target as Node | null
      if (goesDownRef.current || (at !== document.body && !area.current?.contains(at) && !refusedLine.current?.contains(at))) return
      const way = keyWay(e)
      if (!way || !steps.current.beside(way)) return
      e.preventDefault()
      k.ask(way, w => steps.current.step(w), e.repeat)
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [openId])
  useEffect(() => {
    if (openId !== null) return
    keys.current.stop()
    pillOpened.current = false
    setPillUp(false)
  }, [openId])
  // A phone never shows the row of small cards: with no card open there is the pill alone, however the card went
  // and also where the page has just become a phone's.
  useLayoutEffect(() => {
    if (phone && !minimized && openId === null && !armed && !flying && !direct.current) setMinimized(true)
  }, [phone, minimized, openId, armed, flying])
  // An answer is taken only from a card that stands: not while it opens, slides or goes to its icon. The next
  // card comes `HOLD_MS` after an answer, which no second tap of a double one waits for.
  const cardStands = useRef<() => boolean>(() => false)
  cardStands.current = () => openId !== null && !armed && !flying && !leavingOf.has(openId)
  const takesPress = useCallback(() => cardStands.current() && (!driver.current.busy || driver.current.nearly), [])

  const onPress = (e: React.PointerEvent) => {
    const tr = tray.current, s = strip.current
    // A press in the settings panel comes here too: it stands elsewhere on the page, but in this tree.
    if (!tr || !s || !tr.contains(e.target as Node)) return
    // Only the main button: the browser's menu may keep the release of a right click, which on a Mac is also Ctrl and the main button.
    if (e.button === 0 && !e.ctrlKey) quiet.current.press(e.nativeEvent)
    const slot = !narrow && openId !== null && parts.current.get(openId)?.slot
    if (!narrow) { if (slot) panOpen(e.nativeEvent, s, slot, reduced, () => lifted.current?.id === openId && !driver.current.busy); return }
    stand.press(lift)
    if (openId !== null) {
      swipeCard(e.nativeEvent, {
        driver: driver.current, host: hostOf,
        has: way => steps.current.beside(way) !== null, go: way => steps.current.step(way), back: m => track(m, openId),
      })
    } else if ((e.target as Element).closest('[data-testid=decision-tray-count]')) pullRow(e.nativeEvent, s, reduced)
  }

  // In the press itself: the card is on its way out whatever becomes of its answer.
  sentRef.current = ({ card: c, answerId, label, receipt, chatNote }) => {
    const bot = botOf(c).name
    const at = rows.findIndex(x => sameOpen(x, c))
    sentIds.current.set(c.card_id, c.created_at)
    if (at >= 0 && c.card_id === openId) {
      leave.start({ card: c, at, answerId, label, receipt, chatNote, bot }, receipt || answerId === COMMAND_OVER ? READ_HOLD_MS : undefined)
      // From the pill it stays the open card until it takes off, and the pill comes back for it to land on.
      if (fromPill()) setPillUp(true)
      else setOpenId(null)
      if (trayOwnsFocus()) parts.current.get(c.card_id)?.card?.focus({ preventScroll: true })
    }
    const others = rows.filter(x => x.card_id !== c.card_id && !leavingOf.has(x.card_id)
      && !gone.some(g => g.card.card_id === x.card_id) && !pending.some(g => g.card.card_id === x.card_id))
    const left = others.length
    // The last card's "All answered." is said at its landing (`onLand`); under reduced
    // motion there is no landing, so it is said now.
    // A command to run went to no Bot.
    if (answerId === COMMAND_OVER || commandOf(c)?.is === 'run') { setSaid(label); return }
    if (receipt) { setSaid(chatNote ? <>{receipt} {chatNote}</> : receipt); return }
    setSaid(left > 0 ? t('decisionCards.said_left', { name: bot, n: fmtNumber(left) })
      : reduced && answerId !== DECLINED_ANSWER_ID ? t('decisionCards.said_all_answered') : t('decisionCards.said_sent', { name: bot }))
  }

  /** The open card *id* as what flies, standing at *rest*: with it go the cards a phone shows beside it, and the buttons under it fade. */
  const flownCard = (id: string, card: HTMLElement, rest: Box) => {
    inFlight.current = true
    if (rowMaskBox.current) noRowMask(rowMaskBox.current)
    const beside = [...parts.current].flatMap(([k, q]) => (k !== id && q.card && driver.current.drawsFace(k) ? [q.card] : []))
    return realCard({ card, rest, beside, fades: gear.current ? [gear.current] : [] })
  }
  /** The tray is in its pill. */
  const inPill = () => { setFlying(null); setOpenId(null); setMinimized(true) }

  const minimize = (v: boolean, fly = true) => {
    // On its way there.
    if (v && goesDown) return
    const icon = barIconIn(barSlot), active = document.activeElement
    // The toggle that was pressed leaves the tree; a keyboard user's focus moves to the one that replaces it.
    refocusToggle.current = !!tray.current?.contains(active) || (icon !== null && icon === active)
    // Coming up, it shows every card there is: none is left to bring it up again.
    if (!v) seenAll()
    pillStood.current = v && pillUp
    slide.current.stop()
    const box = trayBox.current
    const live = v ? box?.querySelector<HTMLElement>('[data-tray-face]') : icon, back = box?.querySelector<HTMLElement>('[data-tray-plate]')
    if (!reduced && live && back) {
      const shadow = getComputedStyle(back).boxShadow, card = v && openId && lifted.current?.id === openId ? parts.current.get(openId)?.card : null
      if (card && tray.current && area.current) {
        // An open card goes itself. The rest of the tray fades where it stands; under a phone's open cards it is not drawn.
        let rest: FlightParts['rest']
        if (!narrow) {
          const copy = still(tray.current)
          copy.querySelectorAll<HTMLElement>('article[data-card-id], [data-lift-shadows]').forEach(e => { if (e.dataset.cardId === undefined || e.dataset.cardId === openId) e.remove() })
          rest = { copy, box: boxOf(tray.current), under: area.current }
        }
        takeOff.current = { copy: card, box: boxOf(card), shadow, parts: partsIn(card), rest }
        setFlying('bar')
        return
      }
      takeOff.current = { copy: still(live), box: boxOf(live), shadow, parts: partsIn(live) }
      // It leaves the bar with this commit, while the thin line beside it fades.
      if (!v) live.style.visibility = 'hidden'
      if (fly) setFlying(v ? 'bar' : 'tray')
    }
    setOpenId(null)
    setMinimized(v)
  }

  /** *layOut* brings the tray to the page, and *first* is opened in it at once, where it will stand. */
  const openAtOnce = (first: DecisionCard, layOut: () => void) => {
    direct.current = true
    flushSync(layOut)
    flushSync(() => steps.current.open(first))
    direct.current = false
  }
  putAwayRef.current = () => minimize(true)
  /** A finger comes down on a phone's pill: all the laying out is done now, unseen, and the finger that lifts sets it off (`bringOpen`). */
  const arm = (e: React.PointerEvent) => {
    const first = cards[0]
    if (!narrow || !minimized || !first || flying || reduced || e.button !== 0) return
    stand.going = stand.press(lift)
    openAtOnce(first, () => { setArmed(true); setMinimized(false) })
  }
  const disarm = useCallback(() => {
    stand.going = false
    setArmed(false)
    setOpenId(null)
    setMinimized(true)
  }, [stand])
  useEffect(() => {
    if (!armed) return
    let wait: ReturnType<typeof setTimeout> | undefined
    const lifts = () => { clearTimeout(wait); wait = setTimeout(disarm, NO_CLICK_MS) }
    window.addEventListener('pointerup', lifts)
    window.addEventListener('pointercancel', disarm)
    return () => { clearTimeout(wait); window.removeEventListener('pointerup', lifts); window.removeEventListener('pointercancel', disarm) }
  }, [armed, disarm])

  /** A press on the icon, or on a phone a new card. On a phone *which*, else the row's first card, comes up open, with no row of small cards before it. */
  const bringOpen = (which: DecisionCard | undefined = cards[0]) => {
    // A card still on its way into the pill is there at once, and comes out of it again.
    if (goesDown) flushSync(() => { iconFlight.current?.stop(); iconFlight.current = null; inFlight.current = false; inPill() })
    else if (!minimized && !armed) { minimize(true); return }
    const icon = barIconIn(barSlot), plate = trayBox.current?.querySelector('[data-tray-plate]')
    if (armed && openId !== null && lifted.current?.id === openId && icon && plate) {
      keyboardGoes()
      seenAll()
      takeOff.current = { copy: still(icon), box: boxOf(icon), shadow: getComputedStyle(plate).boxShadow, parts: partsIn(icon) }
      icon.style.visibility = 'hidden'
      setArmed(false)
    } else {
      // The card it was laid out with has gone meanwhile.
      if (armed) flushSync(disarm)
      keyboardGoes()
      const first = narrow ? which : undefined
      if (!first) { if (!phone) minimize(false); return }
      // Laid out, then opened, then flown to, all in this frame.
      openAtOnce(first, () => minimize(false, false))
    }
    pillOpened.current = true
    if (!takeOff.current) return
    refocusToggle.current = true
    setFlying('tray')
  }

  // The tray is laid out where it goes, unseen, and so is the icon: its copy flies between them (`iconFlight`).
  useLayoutEffect(() => {
    if (!flying) return
    const off = takeOff.current, box = trayBox.current, icon = barIconIn(barSlot)
    takeOff.current = null
    const face = box?.querySelector<HTMLElement>('[data-tray-face]')
    // An open card goes from its own place and comes to it, and the cards beside it and the settings button go with it.
    const lead = flying === 'tray' || goesDown ? lifted.current?.id : undefined, card = lead ? parts.current.get(lead)?.card : null
    const p = pace(flying === 'tray')
    // Nothing of it is pressed on the way.
    if (lead && tray.current) tray.current.inert = true
    const arrived = () => {
      iconFlight.current = null
      inFlight.current = false
      if (lead && tray.current) tray.current.inert = false
    }
    const ends = () => { if (goesDown) inPill(); else setFlying(f => (f === flying ? null : f)) }
    const land = () => { arrived(); flushSync(ends) }
    const other = flying === 'bar' ? icon : card ?? face
    if (!off || !other) { arrived(); ends(); return }
    let at = boxOf(other)
    const there = partsIn(other)
    // Its area opens with the flight, so its place is read from the area's bottom edge.
    if (flying === 'tray' && face) {
      const f = boxOf(face), down = (narrow ? stand.rests : area.current?.getBoundingClientRect().bottom ?? window.innerHeight) - below - f.height - f.top
      at = { ...at, top: at.top + down }
    }
    iconFlight.current = flying === 'bar'
      ? flyIcon({ face: card && lead ? flownCard(lead, card, off.box) : off.copy, icon: still(other), shadow: off.shadow, tray: off.box, to: at, trayParts: off.parts, toParts: there, rest: off.rest, toBar: true, stood: pillStood.current ? icon : null, pace: p, onDone: land })
      : flyIcon({ face: card && lead ? flownCard(lead, card, at) : still(other), icon: off.copy, shadow: off.shadow, tray: at, to: off.box, trayParts: there, toParts: off.parts, toBar: false, pace: p, moved: narrow ? () => stand.offNow : undefined, onDone: land })
    // A bar that leaves the page (another page, focus mode) takes the flight with it.
    return () => { if (!iconFlight.current) return; iconFlight.current.stop(); arrived(); ends() }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [flying, barSlot])

  // A card that comes while the tray is minimized opens it, or on a phone opens itself, where the setting lets it
  // (`opensNewCards`) and once nothing is in its way (`busy`). Else the pill comes, or counts one more, and is read
  // out; a phone's moves a little. The first list a page reads is not news.
  const auto = opensNewCards(settings, phone)
  const composer = useRef(new ComposerUse())
  const pageStill = useRef(new PageStill())
  const known = useRef<ReadonlySet<string> | null>(null)
  /** The cards that came while something was in their way: each still opens, once. */
  const kept = useRef<ReadonlySet<string>>(new Set())
  const [waits, setWaits] = useState(false)
  /** The last card had gone when the list was read before this one. */
  const emptied = useRef(false)
  /** The owner has every card before them, those of the first list too. */
  const seenAll = () => {
    noteOpened(listed.map(comingOf))
    kept.current = new Set()
    setWaits(false)
  }
  /** The owner writes, has a dialog open or is in another tab; on a phone also a field that has the cursor, or a frame that may hold one, a keyboard not gone yet, or a finger on the page. */
  const busy = () => composer.current.active || dialogOpen() || document.hidden
    || (phone && (isText(document.activeElement) || document.activeElement instanceof HTMLIFrameElement || lift >= KEYBOARD_PX || !pageStill.current.now))
  const bringUp = (polled = false) => {
    // Another tab may have opened for them meanwhile.
    if (kept.current.size > 0) kept.current = notOpenedYet(kept.current)
    // A phone's card is laid out and opened in one go, which an effect cannot do: the next poll does.
    if (kept.current.size === 0 || busy() || (phone && (!polled || !minimized))) { setWaits(kept.current.size > 0); return }
    // The tray takes no focus: `minimize` hands on only focus it or its icon already had.
    if (!phone) { minimize(false); return }
    const which = cards.find(c => kept.current.has(comingOf(c))) ?? cards[0]
    byItself.current = which?.card_id ?? null
    bringOpen(which)
  }
  const bringUpRef = useRef(bringUp)
  bringUpRef.current = bringUp
  const busyRef = useRef(busy)
  busyRef.current = busy
  useEffect(() => {
    if (!loaded || flying || armed) return
    const now = listed.map(comingOf), was = known.current
    known.current = new Set([...(was ?? []), ...now])
    const news = was ? now.filter(k => !was.has(k)) : [], stays = !auto || busyRef.current()
    if (news.length > 0 && (phone || !auto)) {
      if (phone && stays) setNudge(n => n + 1)
      setSaid(t('decisionCards.tray_count', { n: fmtNumber(listed.length) }))
    }
    // Caught on its way out by a card that does not open now: it goes on going, and the card counts in the bar.
    const goes = !phone && !minimized && emptied.current && news.length > 0 && stays
    if (goes) setMinimized(true)
    const away = minimized || goes || (phone && emptied.current)
    // Up already: the owner sees every card there is.
    if (!away && !document.hidden) noteOpened(now)
    kept.current = new Set(auto && away ? [...kept.current, ...news].filter(k => now.includes(k)) : [])
    bringUpRef.current()
  }, [loaded, listed, flying, armed, minimized, phone, auto, t])
  useEffect(() => {
    if (!waits) return
    // Nothing on the page tells when a draft is sent or its chat is left, so it is asked, only while a card is kept.
    const again = setInterval(() => bringUpRef.current(true), WAIT_POLL_MS)
    return () => clearInterval(again)
  }, [waits])

  // The room under the tray goes with the tray: a failed read with no tray keeps it here.
  const trayShown = rows.length > 0 || allDone
  // After the effect above, which reads what it was before a new card.
  useEffect(() => { emptied.current = !trayShown }, [trayShown])
  // What the owner does elsewhere puts the tray away: a press outside it and its settings (an open card first, as Escape does), or typing in a chat, which it may cover.
  const up = on && !minimized && !armed && trayShown
  const putAway = useRef((_pressed?: boolean) => {})
  putAway.current = pressed => { if (up && pressed && openId && !phone && !flying) setOpenId(null); else if (up) minimize(true) }
  useEffect(() => {
    if (!on) return
    const c = composer.current, s = pageStill.current
    // The dimmed page under a phone's open card takes no typing, so none puts it away.
    c.start(() => { if (!phone) putAway.current() })
    if (phone) s.start()
    // A dialog, or a card's picture opened large, stands over the tray: a press in it, or on the page it dims, is not one beside the tray.
    const pressed = (at: EventTarget | null) => {
      // On the dimmed page with the settings open, it closes only them (the scrim's own press, below).
      if (at instanceof Element && at.closest('[data-testid=decision-tray-scrim]') && panelOpen()) return
      if (at instanceof Element && !area.current?.contains(at) && !refusedLine.current?.contains(at) && !at.closest('[data-tray-panel]') && !document.querySelector('[aria-modal="true"], [data-picture-viewer], [data-radix-popper-content-wrapper]')) putAway.current(true)
    }
    const press = (e: PointerEvent) => pressed(e.target)
    // A press in a frame is told only to the frame: here the window loses the focus to it. A frame that takes the focus by itself is not under the pointer.
    // shortcut: a frame that had the focus before the tray came up tells nothing, until frames report their presses.
    const intoFrame = () => { const at = document.activeElement; if (at instanceof HTMLIFrameElement && at.matches(':hover')) pressed(at) }
    document.addEventListener('pointerdown', press, true)
    window.addEventListener('blur', intoFrame)
    return () => { c.stop(); s.stop(); document.removeEventListener('pointerdown', press, true); window.removeEventListener('blur', intoFrame) }
  }, [on, phone])
  // With a card open, Escape closes the card first (above).
  useEscapeLayer(up && !openId, e => {
    if (e.isComposing || escapeFromAnotherDialog(e, null) || escapeFromOpenMenu(e)) return 'yield'
    minimize(true)
  })
  const drawn = trayShown || listFailed || listStale || refused !== null || told.length > 0
  useLayoutEffect(() => {
    const shell = drawn ? area.current?.closest<HTMLElement>('[data-testid=dashboard-shell]') : null
    return shell ? watchDialogs(shell) : undefined
  }, [drawn])
  // The tray's exit has begun (its element stays until the exit ends): the room it took starts
  // closing now, the tray sinking with it, so the chat settles while the tray fades. A tray that
  // comes back keeps its room.
  useLayoutEffect(() => {
    if (trayShown) reserve.current?.stay()
    else leaveRoom()
  }, [trayShown])
  const anyLifted = on && (openId !== null || closing.size > 0 || leave.leaving.length > 0 || gone.length > 0 || pending.length > 0)
  // Last of the layout effects, so the mask and the lifted cards' shadows follow what every effect before it laid
  // out in this commit. A wide row on its way draws them on its next frame, before this commit is seen.
  useLayoutEffect(() => { if (narrow || !driver.current.busy) drawMask() })

  if (!on) return null
  /** The bin for the open card: its answer is that there is none. */
  const bin = (place: DeclineKeyProps['place']) => openCardData && commandOf(openCardData)?.is !== 'approval' && (
    <DeclineKey card={openCardData} asked={asked} place={place} reduced={reduced} still={takesPress} onDecline={(c, label) => { if (commandOf(c)) { drop(c); sentRef.current({ card: c, answerId: DECLINED_ANSWER_ID, label }) } else answer(c, DECLINED_ANSWER_ID, label) }} />
  )
  // A refused answer already says what happened, so the list's own lines stay out of its way.
  // A minimized tray's lines stand where the other notices do, so then one box holds them all.
  const inBox = minimized && told.length > 0 && !refused, notices = (listFailed || listStale) && !refused && !inBox
  const shown = (!trayShown && listFailed) || (minimized && notices)
  // What a Bot drew stands ready while the tray is minimized: a frame mounted at the press would come up empty.
  const keepsFaces = rows.slice(0, DRAWN_AHEAD).some(c => c.drawn)
  // A card stops counting when it starts to go, an answered one at the press; the last one
  // keeps the 1 until the tray has gone with it.
  const count = rows.length > 0 ? Math.max(1, rows.length - leave.leaving.length - gone.length - pending.length) : allDone ? 1 : 0
  // The pill an answered card flies to counts it until it lands there.
  const pillCount = pillUp ? Math.max(1, rows.length - gone.length - pending.length) : count
  // The row does not snap while a card moves on it: a snap would move the row under the motion.
  // On a phone the cards beside the open one are drawn as their own open faces, and a switch
  // moves the row through the cards between: those within three places of an open or closing card.
  const faceShown = new Set<string>(), sides = narrow ? [-2, -1, 1, 2].map(way => beside(way)?.card_id) : []
  if (narrow) {
    const near = [openId, ...closing].map(id => rows.findIndex(c => c.card_id === id)).filter(i => i >= 0)
    rows.forEach((c, i) => { if (near.some(j => Math.abs(i - j) <= 3)) faceShown.add(c.card_id) })
  }
  // A card's own drawing is measured once drawn. Drawn only as the card opens, it would change the
  // card's height after it landed, so the two on each side are drawn while the open one stands still.
  const openAt = rows.findIndex(c => c.card_id === openId)
  const nextTo = (i: number) => openAt >= 0 && i !== openAt && Math.abs(i - openAt) <= 2 && !leave.leaving.length
  // The answered card holding its done face is still the card in front: the label and
  // the dimmed page stay until it takes off.
  const holding = leave.leaving.find(l => l.stage === 'done')?.card ?? null
  const frontCard = openCardData ?? holding
  const frontFace = frontCard ? botOf(frontCard) : null
  const dimsPage = frontCard !== null && !armed && !goesDown
  // On a phone the open cards take the tray's place: it is not drawn under them, nor through the gaps between them.
  const comes = pace(true), goes = pace(false)
  /** The buttons that are there for an open card fade in and out with it. */
  const withCard: Pick<HTMLMotionProps<'div'>, 'initial' | 'animate' | 'exit'> = {
    initial: reduced || direct.current ? false : { opacity: 0 },
    animate: { opacity: 1, transition: { duration: comes.ms / 1000, ease: [...comes.ease] } },
    exit: reduced ? undefined : { opacity: 0, transition: { duration: goes.ms / 1000, ease: [...goes.ease] } },
  }
  const away: React.CSSProperties | undefined = !narrow ? undefined : frontCard
    ? { opacity: 0, visibility: 'hidden', transition: reduced ? 'none' : awayTransition(comes.ms, cssEase(comes), true) }
    : { transition: reduced ? 'none' : awayTransition(goes.ms, cssEase(goes), false) }
  const fx = {
    '--count-fg': rgbCss(palette.countFg),
    '--fx-main': rgbCss(palette.main),
    '--fx-neighbour': rgbCss(palette.neighbour),
    '--fx-contrast': rgbCss(palette.contrast),
    '--fx-highlight': rgbCss(palette.highlight),
  } as React.CSSProperties

  /** The page is dimmed with the card, on the open's own time and curve from its first frame, and clears with a close on the close's. An answered card's flight has its own time on a phone. */
  const dims: Pick<HTMLMotionProps<'div'>, 'initial' | 'animate' | 'exit'> = {
    initial: reduced ? false : { opacity: 0 },
    animate: { opacity: 1, transition: { duration: comes.ms / 1000, ease: [...comes.ease] } },
    exit: reduced ? undefined : { opacity: 0, transition: holding && narrow ? { duration: SCRIM_OUT_MS / 1000, ease: 'easeOut' } : { duration: goes.ms / 1000, ease: [...goes.ease] } },
  }
  const pageDim = narrow ? document.getElementById(PAGE_DIM_SLOT_ID) : null

  return (
    <CommandCards.Provider value={commandHost}>
      {pageDim && <PageDim slot={pageDim} on={dimsPage} foot={foot} dims={dims} />}
      {/* A press on the dimmed page closes the card. On the window, so it also tells how tall that is (`setScrim`). Beside the area, which is a layer of its own. */}
      <AnimatePresence>
        {dimsPage && (
          <motion.div
            key="scrim"
            role="presentation"
            aria-hidden
            ref={setScrim}
            data-testid="decision-tray-scrim"
            {...dims}
            data-tray-floats=""
            className="fixed inset-0 z-[64] pointer-events-auto"
            // A press that closes the tray's settings closes only them.
            onPointerDown={() => { closesPanel.current = panelOpen() }}
            // The finger that came down here has sent the card to its icon already: its click, on a scrim that is fading out, closes nothing.
            onClick={() => { if (!closesPanel.current && !goesDownRef.current) setOpenId(null) }}
          >
            {!pageDim && <div className={`absolute inset-0 ${DIM}`} />}
          </motion.div>
        )}
      </AnimatePresence>
    <section
      aria-label={t('decisionCards.region_label')}
      ref={area}
      data-testid="decision-tray-area"
      // Its content stands on its bottom edge, so as the dock comes and goes the room's motion
      // (`dockReserve`) moves the dock with it, and nothing in the page.
      // It is over the sidebar, the rail and the top bar (up to z 63), and under the shell's own dialogs, menus and toasts (from 65).
      // It stands on a phone's home bar, or on its keyboard. Under an open card its end is counted from the window's top: a phone that lays the page out for its keyboard before it tells the page moves what hangs from the bottom.
      data-tray-floats=""
      className="fixed left-safe right-safe z-[64] flex flex-col justify-end pointer-events-none"
      // What a minimized tray has to say stands under the top bar: at the bottom it would cover the input box.
      style={{ ...fx, ...(minimized ? { top: UNDER_BAR } : openId && narrow ? { top: 0, minHeight: `calc(${windowH + sinks}px - max(${stands}px, var(--safe-area-bottom, env(safe-area-inset-bottom))))` } : { bottom: `max(${stands}px, var(--safe-area-bottom, env(safe-area-inset-bottom)))` }) }}
    >
      <p className="sr-only" role="status" aria-live="polite" data-testid="decision-tray-said">{said}</p>
      <div
        ref={inner}
        data-testid="decision-tray-room"
        className="relative z-[43] flex-none flex flex-col gap-2 w-full items-center"
        style={{ paddingLeft: TRAY_SIDE, paddingRight: TRAY_SIDE, paddingBottom: shown ? below : 0 }}
      >
      {notices && (
        <div data-testid="decision-tray-notices" className={`flex flex-col gap-2 pointer-events-auto ${minimized ? 'w-[320px]' : 'w-full'}`} style={{ width: minimized || !trayShown ? undefined : noticeW, maxWidth: `min(${TRAY_CAP}px, 100%)` }}>
          {/* No hand-off: what the page above the tray holds (a chat draft, a form) is unsaved local state. */}
          {listFailed && <div className={NOTICE_BOX}><ErrorNotice message={t('decisionCards.list_unavailable')} variant="inline" /></div>}
          {/* No hand-off: the same unsaved page. */}
          {listStale && <div className={NOTICE_BOX}><ErrorNotice message={t('decisionCards.list_stale')} variant="inline" impact="partial" /></div>}
        </div>
      )}
      {/* Gone with its last card, it is minimized again for the next one. */}
      <AnimatePresence onExitComplete={() => { if (rowsRef.current.length === 0) setMinimized(true) }}>
        {trayShown && (
          <motion.div
            key="tray"
            ref={trayBox}
            initial={reduced ? false : TRAY_ENTER}
            animate={TRAY_SHOWN}
            data-testid="decision-tray"
            data-minimized={minimized || undefined}
            exit={reduced ? undefined : quietExit ? QUIET_EXIT : TRAY_LEAVE_EXIT}
            // Kept laid out, it stands `TRAY_SIDE` from both sides.
            className={minimized && keepsFaces ? 'left-safe-offset-[16px] right-safe-offset-[16px] pointer-events-auto' : 'relative pointer-events-auto'}
            style={{ maxWidth: `min(${TRAY_CAP}px, 100%)`, borderRadius: 18, marginBottom: below, visibility: flying === 'tray' || armed || goesDown ? 'hidden' : undefined, ...(minimized ? (keepsFaces ? KEPT_LAID_OUT : { display: 'none' }) : {}) }}
          >
            <div ref={tray} data-tray-box="" data-phone-row={(narrow && !minimized) || undefined} onPointerDown={onPress} className="relative" style={{ width: 'max-content', maxWidth: '100%', borderRadius: 'inherit' }}>
            <div aria-hidden data-tray-plate="" style={away} className="absolute inset-0 rounded-[inherit] bg-bg-elevated shadow-[0_0_0_1px_var(--border-strong),var(--shadow-float)]" />
            {(!minimized || keepsFaces) && (
                <div
                  data-tray-face=""
                  className="relative flex items-end"
                  style={{ gap: GAP, padding: `${TRAY_PAD.top}px ${TRAY_PAD.right}px ${TRAY_PAD.bottom}px ${TRAY_PAD.left}px` }}
                >
                  <TrayCount ref={countN} count={count} faces={faces} front={frontFace} width={FRONT_W} reduced={reduced} allDone={allDone} pulls={narrow && (fade.l || fade.r)} style={away} />
                  {/* The row's cut ends fade out through a mask on a box around the row
                      (`rowFade`), so the tray's own plate shows there whatever its colour and
                      translucency, and a card lifted over the row is drawn whole. */}
                  {/* Laid out as the mask box is; a lifted card's ring and shadow are drawn in it, over the box (`liftShadows`). */}
                  {/* Over the two buttons beside the row while a card stands open across them. */}
                  {/* While a finger moves the cards, no page's side drawer comes in under it (`useDrawerSwipe`). */}
                  <div data-row-wrap="" data-owns-swipe={narrow && openId ? 'left right' : undefined} className={`relative min-w-0 flex ${anyLifted ? 'z-[1]' : ''}`}>
                  <div ref={rowMaskBox} data-row-mask="" className="min-w-0 flex" style={rowMaskStyle(fade, size.room, narrow ? Math.ceil(viewW) : MASK_SIDE + size.past)}>
                  <div ref={rowBox} className="relative min-w-0 flex pointer-events-auto" style={{ marginLeft: -ROW_BLEED_PX, marginRight: -ROW_BLEED_PX }}>
                  <div
                    ref={strip}
                    data-testid="decision-tray-row" data-row-pans={(!narrow && !!openId) || undefined}
                    onScroll={() => { quiet.current.moved(); if (motions.current.size === 0) measure() }}
                    className="min-w-0 overflow-x-auto overflow-y-hidden scrollbar-none"
                    style={{
                      paddingTop: 14, marginTop: -14, paddingBottom: TRAY_PAD.bottom, marginBottom: -TRAY_PAD.bottom,
                      // A close starts in this commit: a snap now would move the row under it before it is read.
                      scrollSnapType: anyLifted || (!narrow && lifted.current) ? 'none' : narrow ? 'x mandatory' : 'x proximity',
                      // With a card open the browser does not scroll the row: `rowPan` does, and the motions.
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
                        // Drawn at its open size; a card near one only has its open face mounted, hidden.
                        const raised = c.card_id === openId || closing.has(c.card_id) || c.card_id === lifted.current?.id || !!l || !!g?.wasOpen
                        return (
                          <TrayCard
                            key={c.card_id}
                            card={c}
                            bot={botOf(c)}
                            smallW={smallW}
                            stage={stage}
                            // The card still lifted (its close starts in this commit) keeps its open face.
                            showLarge={raised || faceShown.has(c.card_id) || (near === c.card_id && stage === 'rest')}
                            raised={raised}
                            beside={sides.includes(c.card_id)}
                            ahead={c.drawn && nextTo(i) ? openId! : !c.drawn || i < DRAWN_AHEAD}
                            gone={!!g}
                            asked={asked.on && stage === 'open'}
                            openW={size.W}
                            room={size.room}
                            titleId={`${baseId}-t${i}`}
                            done={l ? { label: l.label, declined: l.answerId === DECLINED_ANSWER_ID, refused: l.answerId === COMMAND_REFUSED, over: l.answerId === COMMAND_OVER, own: commandOf(c)?.is === 'run', receipt: l.receipt, chatNote: l.chatNote } : null}
                            pressed={pressed(c)}
                            picks={picks.current}
                            refused={refusedHere && c.card_id === openId ? { text: t('decisionCards.not_sent'), onDismiss: dismissRefused } : undefined}
                            reduced={reduced}
                            parts={p => { parts.current.set(c.card_id, p) }}
                            onOpen={() => open(c)}
                            onNear={() => { if (near !== c.card_id && c.card_id !== openId) setNear(c.card_id) }}
                            onAnswer={answer}
                            still={takesPress}
                          />
                        )
                      })}
                    </div>
                  </div>
                  </div>
                  </div>
                  </div>
                  <div className="flex-none self-stretch flex flex-col gap-1" style={{ marginTop: -12, ...away }}>
                    <Btn
                      aria-label={t('decisionCards.minimize')}
                      data-testid="decision-tray-minimize"
                      data-tray-toggle=""
                      data-tray-control=""
                      onClick={() => minimize(true)}
                      className={TRAY_BUTTON}
                    >
                      <Minus size={14} aria-hidden />
                    </Btn>
                    <TraySettingsMenu settings={settings} reduced={reduced} />
                    <RecentAnswers reduced={reduced} onGo={() => minimize(true)} />
                    {/* Last, so none of the three moves as a card opens. As wide as a key at all times: the bin's words grow out of it and push nothing. */}
                    <AnimatePresence>{!narrow && openCardData && <motion.div {...withCard} className="flex w-[26px]">{bin('tray')}</motion.div>}</AnimatePresence>
                  </div>
                </div>
            )}
            {/* The tray's own are out of sight under a phone's open card: these stand in the line under the cards, at the window's right.
                Their place is the window's alone, so no card, and no height or number of them, moves them; they come and go with the open card. */}
            {!minimized && narrow && (
              <AnimatePresence>
                {openCardData && (
                  <motion.div
                    ref={gear}
                    data-card-gear={phone ? 'phone' : 'card'}
                    // A phone's three are one pill, its right edge where the row's last card has its own: the bin's words widen it to the left.
                    className={`absolute z-[2] flex ${phone ? 'rounded-full bg-bg-elevated shadow-[0_0_0_1px_var(--border-strong)]' : ''}`}
                    style={{ bottom: CARD_LINE_BOTTOM - below, right: `calc(50% - ${viewW / 2 - phoneSide(viewW)}px)` }}
                    {...withCard}
                  >
                    {/* Left of the others and apart from them (`max-two-buttons-per-row`): the bin's words widen those and move only this. */}
                    <span className={`absolute right-full flex ${phone ? 'mr-2 rounded-full bg-bg-elevated shadow-[0_0_0_1px_var(--border-strong)]' : ''}`}>
                      <RecentAnswers reduced={reduced} onCard={phone ? 'phone' : 'card'} onGo={() => minimize(true)} />
                      {!phone && <span aria-hidden="true" data-decision-divider="" className="shrink-0 self-center w-px h-4 mx-1.5 bg-border" />}
                    </span>
                    {bin(phone ? 'phone' : 'card')}
                    {/* The bin is for the card and the two after it for the tray: a line sets it apart (`max-two-buttons-per-row`). */}
                    {phone && <span aria-hidden="true" data-decision-divider="" className="shrink-0 self-center w-px h-4 bg-border" />}
                    {phone && (
                      <Btn
                        aria-label={t('decisionCards.minimize')}
                        data-testid="decision-card-minimize"
                        data-tray-control=""
                        onClick={() => minimize(true)}
                        className={CARD_BUTTON}
                      >
                        <Minus size={CARD_GLYPH_PX} aria-hidden />
                      </Btn>
                    )}
                    <TraySettingsMenu settings={settings} reduced={reduced} onCard={phone ? 'phone' : 'card'} />
                  </motion.div>
                )}
              </AnimatePresence>
            )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
      </div>
      <TrayBarIcon slot={barSlot} shown={trayShown && (minimized || pillUp || armed || goesDown)} count={pillCount} allDone={allDone} faces={faces} reduced={reduced} countFg={rgbCss(palette.countFg)} coming={flying === 'bar' && !pillStood.current} nudge={nudge} notices={notices || underBar} onPress={notices || underBar ? undefined : arm} onOpen={() => bringOpen()} />
    </section>
    {/* After the area, so it stands over an open card, and out of it, so it keeps its place as the tray and the cards come and go.
        No hand-off: the same unsaved page. */}
    {underBar && (
      <div data-tray-floats="" className="fixed left-safe right-safe z-[64] flex justify-center pointer-events-none" style={{ top: 'var(--safe-area-top, env(safe-area-inset-top))', marginTop: refusedAt.top, paddingLeft: TRAY_SIDE, paddingRight: TRAY_SIDE }}>
        {/* The frame stands still and whole, with the close button in view, while the words scroll in it. */}
        <div ref={refusedLine} data-testid="decision-tray-notices" className="flex max-w-full rounded-lg bg-bg-elevated pointer-events-auto" style={{ width: refusedAt.width, maxHeight: refusedAt.maxHeight }}>
          <div className="flex w-full rounded-lg border border-danger/40 bg-danger-subtle">
            <CuedScrollBox className="w-full overscroll-contain scrollbar-none [&_button]:sticky [&_button]:top-2.5">
              {refusedAway && <ErrorNotice title={refusedAway.title} message={t('decisionCards.not_sent')} onDismiss={dismissRefused} className="border-0! bg-transparent!" />}
              {told.map((l, i) => <ErrorNotice key={i} title={l.title} message={l.message} onDismiss={() => setTold(all => all.filter(x => x !== l))} className="border-0! bg-transparent!" />)}
              {/* No hand-off: the same unsaved page. */}
              {inBox && listFailed && <ErrorNotice message={t('decisionCards.list_unavailable')} className="border-0! bg-transparent!" />}
              {inBox && listStale && <ErrorNotice message={t('decisionCards.list_stale')} impact="partial" className="border-0! bg-transparent!" />}
            </CuedScrollBox>
          </div>
        </div>
      </div>
    )}
    {/* Over the page and under its drawers, their dimmed page and its dialogs (from z 46). */}
    <span ref={setPageSlot} data-testid="decision-bar-slot" data-place="page" className="fixed z-[44] flex items-center empty:hidden" />
    </CommandCards.Provider>
  )
}

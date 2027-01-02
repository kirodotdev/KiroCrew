/**
 * The Bot list's floating mode. The page has one Bot list, the roster card.
 * While it is not pinned, hovering the header chip (or Tab onto it, or
 * ArrowDown) brings that SAME card out of the chip over the chat, and leaving
 * puts it back. The card never unmounts: this hook only says whether it is out,
 * and writes the measured lengths its CSS moves between: the chip's place inside
 * the card, and the height the rows need.
 */
import {
  useCallback, useEffect, useLayoutEffect, useRef, useState,
  type FocusEvent, type KeyboardEvent, type MouseEvent, type RefObject,
} from 'react'
import { useGuide } from '../../guide/GuideContext'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { useHoverIntent } from '../../hooks/useHoverIntent'

/** A pointer crossing the chip (89px) at 600px/s is on it for about 150ms, so
 *  this opens nothing on the way past and still reads as at once. */
export const FLOAT_OPEN_MS = 160
/** The card covers the chip, so there is no gap to cross: only a slip to forgive. */
export const FLOAT_CLOSE_MS = 120
/** How long after the card comes out a press on the chip's place still pins. */
const CHIP_PRESS_MS = 400

/** A menu or dialog, portaled out of the card that opened it. While the focus
 *  is in one, the card under it stays. */
const inLayer = (el: EventTarget | null) =>
  el instanceof Element && !!el.closest('[data-radix-popper-content-wrapper],[role="menu"],[role="dialog"],[role="alertdialog"]')

/** Whether one is open, wherever the focus is: a modal mounts a beat before it
 *  takes the focus, and the closing menu hands the focus back to its button. */
const layerOpen = () =>
  inLayer(document.activeElement) || !!document.querySelector('[role="menu"],[role="dialog"][aria-modal="true"],[role="alertdialog"]')

/** Worked in from the keyboard: a text field, or a control the keyboard reached. */
const keyboardHolds = (el: Element) => el instanceof HTMLInputElement || el.matches(':focus-visible')

/** Whether this keyup is the Tab that just moved the focus onto the element: a
 *  click or a programmatic focus has none. It reads the key only. */
const landedByTab = (e: KeyboardEvent) => e.key === 'Tab'

export function useRosterFloat({ enabled, cardRef }: {
  /** Desktop, a Bot open, the list not pinned. */
  enabled: boolean
  cardRef: RefObject<HTMLElement | null>
}) {
  const chipRef = useRef<HTMLButtonElement>(null)
  // `held`: the person is working in the card (its search has the focus, a menu
  // or dialog of it is open, a row is being dragged), so a pointer that wanders
  // off does not take it away. The hover hook stands down meanwhile.
  const [held, setHeld] = useState(false)
  // A guide step that waits for the list asks for a PRESS on the chip; a hover
  // would cover the chip the guide points at, so it stands down for that step.
  const guideView = useGuide()?.view
  const step = guideView?.ownedHere ? guideView.step?.complete : undefined
  const guideWaits = step?.kind === 'reach' && step.scope === 'members.roster'
  const hover = useHoverIntent({
    enabled: enabled && !held && !guideWaits, openMs: FLOAT_OPEN_MS, closeMs: FLOAT_CLOSE_MS, triggerRef: chipRef, surfaceRef: cardRef,
  })
  const floating = enabled && (held || hover.open)
  // Tab onto the chip floats the card over it, so the card wears its focus ring.
  const [chipTabbed, setChipTabbed] = useState(false)
  const { close: closeHover } = hover
  const resting = useRef(false)
  const pointer = useRef<{ clientX: number; clientY: number } | null>(null)
  const insideChip = useCallback((point: { clientX: number; clientY: number }) => {
    const chip = chipRef.current?.getBoundingClientRect()
    return !!chip?.width && point.clientX >= chip.left && point.clientX <= chip.right && point.clientY >= chip.top && point.clientY <= chip.bottom
  }, [])
  // The chip comes back under a mouse resting on its place: that is no hover.
  const close = useCallback(() => {
    if (pointer.current && insideChip(pointer.current)) resting.current = true
    setHeld(false)
    closeHover()
  }, [closeHover, insideChip])
  const waitForLeave = () => { resting.current = true }
  useEffect(() => {
    if (!enabled) return
    const move = (e: PointerEvent) => {
      if (e.pointerType !== 'mouse') return
      pointer.current = { clientX: e.clientX, clientY: e.clientY }
      if (resting.current && !chipRef.current?.contains(e.target as Node) && !insideChip(e)) resting.current = false
    }
    document.addEventListener('pointermove', move)
    return () => document.removeEventListener('pointermove', move)
  }, [enabled, insideChip])
  const [focusAfterPick, setFocusAfterPick] = useState<'bot' | 'channel' | null>(null)
  const outAt = useRef(-Infinity)
  useEffect(() => { if (floating) outAt.current = performance.now() }, [floating])
  const focusSearch = useRef(false)
  const openHeld = useCallback(() => {
    focusSearch.current = true
    setHeld(true)
    // Already out: no commit may follow, so the focus moves now.
    cardRef.current?.querySelector('input')?.focus()
  }, [cardRef])
  // Put away, the card is `inert` and takes no focus until this commit.
  useEffect(() => {
    if (!floating || !focusSearch.current) return
    focusSearch.current = false
    cardRef.current?.querySelector('input')?.focus()
  }, [floating, held, cardRef])
  useEffect(() => { if (!enabled) { setHeld(false); setChipTabbed(false) } }, [enabled])

  const ours = useCallback((el: EventTarget | null) =>
    el instanceof Node && (!!cardRef.current?.contains(el) || !!chipRef.current?.contains(el)), [cardRef])

  // A menu or dialog the card opens takes the focus: hold the card under it.
  useEffect(() => {
    if (!floating) return
    const onFocusIn = (e: globalThis.FocusEvent) => { if (inLayer(e.target)) setHeld(true) }
    document.addEventListener('focusin', onFocusIn)
    return () => document.removeEventListener('focusin', onFocusIn)
  }, [floating])

  // Held, leaving is judged here: a press outside puts the card back at once; a
  // mouse that rests outside does once nothing in the card is being worked in.
  useEffect(() => {
    if (!held) return
    let timer: number | undefined
    const stay = () => { window.clearTimeout(timer); timer = undefined }
    const onMove = (e: PointerEvent) => {
      if (e.pointerType !== 'mouse') return
      const at = document.activeElement
      const working = !!cardRef.current?.querySelector('input')?.value || e.buttons !== 0 || layerOpen() || (!!at && !!cardRef.current?.contains(at) && keyboardHolds(at))
      if (working || ours(e.target) || inLayer(e.target)) { stay(); return }
      timer ??= window.setTimeout(() => setHeld(false), FLOAT_CLOSE_MS)
    }
    const onDown = (e: PointerEvent) => {
      // A press that only dismisses an open menu lands on the page behind it.
      if (ours(e.target) || inLayer(e.target) || layerOpen()) return
      setHeld(false)
    }
    document.addEventListener('pointermove', onMove)
    document.addEventListener('pointerup', onMove)
    document.addEventListener('pointerdown', onDown, true)
    return () => {
      stay()
      document.removeEventListener('pointermove', onMove)
      document.removeEventListener('pointerup', onMove)
      document.removeEventListener('pointerdown', onDown, true)
    }
  }, [held, cardRef, ours])
  useEscapeLayer(floating, (e) => {
    if (e.isComposing || layerOpen()) return 'yield'
    const inCard = ours(document.activeElement)
    close()
    if (inCard) chipRef.current?.focus()
    return 'take'
  }, ESCAPE_PRIORITY.flyout)

  const closeOnOutsideFocus = (e: FocusEvent) => {
    if (e.relatedTarget && !ours(e.relatedTarget) && !inLayer(e.relatedTarget)) close()
  }

  // Where the chip is inside the card, and the height the rows need. Read when
  // the card comes out or goes back, and while it is out whenever its rows change.
  useLayoutEffect(() => {
    const card = cardRef.current
    if (!card || !enabled) return
    const list = card.querySelector('ul')
    const measure = () => {
      let last = list?.lastElementChild as HTMLElement | null
      while (last && !last.offsetHeight) last = last.previousElementSibling as HTMLElement | null
      const dock = list?.offsetParent as HTMLElement | null | undefined
      // 10: the list's own 8px foot and the card's two borders. The parts may still
      // be on their way (`RosterPart`): the full list's are left out, and the
      // compact list's own, under the rows, counts at its full height.
      if (list && dock) {
        const end = last ? last.offsetTop + last.offsetHeight : list.offsetTop + (parseFloat(getComputedStyle(list).paddingTop) || 0)
        const foot = card.querySelector('[data-roster-part="compact"] > *')?.scrollHeight ?? 0
        const folding = [...card.querySelectorAll<HTMLElement>('[data-roster-part="full"]')].reduce((h, el) => h + el.offsetHeight, 0)
        card.style.setProperty('--roster-need-h', `${dock.offsetTop + end + foot - folding + 10}px`)
      }
      const chip = chipRef.current?.getBoundingClientRect()
      if (!chip?.width) return
      const box = card.getBoundingClientRect()
      const set = (name: string, px: number) => card.style.setProperty(name, `${px}px`)
      set('--chip-top', chip.top - box.top)
      set('--chip-left', chip.left - box.left)
      set('--chip-right', box.right - chip.right)
      set('--chip-foot', chip.bottom - box.top)
    }
    measure()
    if (!floating || !list) return
    // A long list comes out at the open Bot, as the pinned one keeps it in view.
    list.querySelector('[aria-current="true"]')?.scrollIntoView?.({ block: 'nearest' })
    const rows = new MutationObserver(measure)
    rows.observe(card, { childList: true, subtree: true })
    return () => rows.disconnect()
  }, [enabled, floating, cardRef])

  return {
    focusAfterPick, setFocusAfterPick,
    floating,
    chipTabbed: floating && chipTabbed,
    chipRef,
    close,
    openHeld,
    /** The hide button sits where the chip is: after a press on it the mouse rests
     *  on the chip, and that is not a hover until it has left once. */
    waitForLeave,
    /** A click that was meant for the chip: the card came out over it under a
     *  pointer already on its way down. Later the same spot is the search. */
    meantForChip: (e: MouseEvent) => {
      return e.detail > 0 && performance.now() - outAt.current < CHIP_PRESS_MS && insideChip(e)
    },
    /** The chip. */
    chipProps: {
      ...hover.triggerProps,
      onMouseEnter: (e: MouseEvent) => {
        pointer.current = { clientX: e.clientX, clientY: e.clientY }
        if (!resting.current) hover.triggerProps.onMouseEnter()
      },
      onMouseDown: (e: MouseEvent) => { if (e.button === 0 && !floating) closeHover() },
      // Tabbing onto the chip shows the list as hover does, without moving the focus.
      onKeyUp: (e: KeyboardEvent) => { if (landedByTab(e)) { setChipTabbed(true); hover.openNow() } },
      onKeyDown: (e: KeyboardEvent) => {
        if (e.key !== 'ArrowDown' || !enabled || guideWaits) return
        e.preventDefault()
        openHeld()
      },
      onBlur: (e: FocusEvent) => { setChipTabbed(false); if (held) closeOnOutsideFocus(e); else hover.triggerProps.onBlur(e) },
    },
    /** The card, while it is not pinned. */
    cardProps: {
      onMouseEnter: hover.surfaceProps.onMouseEnter,
      // A drag carried out of the card is still the card's.
      onMouseLeave: (e: MouseEvent) => { if (e.buttons) setHeld(true); else hover.surfaceProps.onMouseLeave() },
      onFocus: (e: FocusEvent) => { if (enabled && keyboardHolds(e.target)) setHeld(true) },
      onBlur: closeOnOutsideFocus,
    },
  }
}

export type RosterFloat = ReturnType<typeof useRosterFloat>

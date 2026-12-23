/**
 * Keeps the keys in the desktop agent's panel when the control that has them
 * leaves the screen or turns off: gone with its own press or with the change
 * that press makes (Resume in a Pause's place, a Send whose words went, an
 * answered card), with a change in the run (kept words that take a run row's
 * slot), or with the face it was on. A control says where its keys go
 * (`carryAs`):
 *
 * - `slot`: Pause or Resume: the one in its place now, else the face's orb.
 * - `take`: Send what you said: the same one, with the same words, on the
 *   next face; once the words went, the voice's stop, as `switch`. It never
 *   takes another's keys, since its press sends.
 * - `switch`: the input switch, or the voice's stop, which has its place while
 *   the microphone is on or a reply is read: the one now on the face, else
 *   the orb.
 * - `voice`: Retry on a failed voice: as `switch`. It takes none itself.
 * - The field, and its Send (`send`): the field of the face on screen, else
 *   the orb. Keys the field lent the orb this way go back to the field with
 *   the next face that has one, unless the person pressed something since.
 * - Any other control: in a card that stays, the card's answer that commits
 *   nothing (`CARD_FOCUS`); else the face's orb, else the field.
 *
 * They never go to Stop, Allow, Submit or another's Send what you said, and a card
 * that comes takes none, so a stray Enter commits nothing. Only a control
 * that left while it had the keys moves them: a blur that leaves its control
 * on screen and on (a press on the face's background, a program's blur)
 * moves nothing. A control that turns off loses its keys as one that left
 * does: the browser takes them off it. With nowhere to go yet (a card's
 * face, which has no orb and no field), they wait for the next face, or for
 * the control itself to turn on again, as Allow does after an answer that did
 * not go through. The
 * ring shows only after a key (`carryFocus`). The page's own commits settle
 * a loss before a paint; any other commit (a card's page, a grant read)
 * settles it when the document's nodes change or a control turns off.
 *
 * A key still held when its press moved the keys presses nothing on the
 * control that took them: its repeats are dropped until it comes up. *orb*
 * is the face's orb, or on a face whose orb is no button the element that
 * stands for the face. A window that comes back with the keys changes nothing
 * here: the control that had them has them still.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, type FocusEvent, type KeyboardEvent } from 'react'
import { CARD_FOCUS_SELECTOR, CARD_ROOT_SELECTOR } from '../../components/compactCard'
import { carryFocus, focusIsReturned } from '../../lib/quietFocusReturn'

/** Where a control's keys go when it leaves the screen. */
export type Carry = 'slot' | 'take' | 'switch' | 'voice' | 'send'

const CARRY_ATTR = 'data-carry'

/** The attribute that names where a control's keys go, to spread on it. */
export const carryAs = (kind: Carry) => ({ [CARRY_ATTR]: kind })

/** The control that has the keys, as it was when it took them. *field*: it is
 *  the field, or holds the keys the field lent it. *card*: the answer that
 *  commits nothing in the card it is in, if any. *root*: that card, whose
 *  answer may move to another row of it. *off*: it lost the keys with nowhere
 *  for them to go. */
interface Held { el: HTMLElement; carry: string | null; field: boolean; card: HTMLElement | null; root: Element | null; off: boolean }

/** Whether *el* can no longer hold the keys: off the screen, or turned off. */
const lost = (el: HTMLElement) => !el.isConnected || el.matches(':disabled')

/** *el*, when it can take the keys: on the face on screen, not on the still
 *  copy the surface shows while a face changes (`inert`), and on. */
function usable(el: HTMLElement | null | undefined): HTMLElement | null {
  return el && !lost(el) && !el.closest('[inert]') ? el : null
}

/** The first control marked to take a *kind* carry that can take the keys. */
function onScreen(kind: Carry): HTMLElement | null {
  for (const el of document.querySelectorAll<HTMLElement>(`[${CARRY_ATTR}="${kind}"]`)) {
    if (usable(el)) return el
  }
  return null
}

/** The Send of the words *el* sent, on the face on screen now. */
function sameSend(el: HTMLElement): HTMLElement | null {
  const now = onScreen('take')
  return now?.getAttribute('aria-label') === el.getAttribute('aria-label') ? now : null
}

export interface FocusCarry {
  /** The field's ref, for every face's field: it passes the element on to
   *  *fieldRef*. */
  carryField: (el: HTMLInputElement | null) => void
  /** The ref of each face's orb. */
  orb: (el: HTMLElement | null) => void
  /** For the element around every face. */
  handlers: {
    onFocusCapture: (e: FocusEvent<HTMLElement>) => void
    onBlurCapture: (e: FocusEvent<HTMLElement>) => void
    onKeyDownCapture: (e: KeyboardEvent<HTMLElement>) => void
    onPointerDownCapture: () => void
  }
}

export function useFocusCarry(fieldRef: (el: HTMLInputElement | null) => void): FocusCarry {
  const orb = useRef<HTMLElement | null>(null)
  const orbRef = useCallback((el: HTMLElement | null) => { orb.current = el }, [])
  const field = useRef<HTMLInputElement | null>(null)
  const held = useRef<Held | null>(null)
  /** The keys were carried, and no new press came since. */
  const carried = useRef(false)
  const carryField = useCallback((el: HTMLInputElement | null) => {
    field.current = el
    fieldRef(el)
  }, [fieldRef])

  /** *el* has the keys. */
  const note = useCallback((el: HTMLElement) => {
    const card = el.closest('[data-card]')?.querySelector<HTMLElement>(CARD_FOCUS_SELECTOR) ?? null
    held.current = { el, carry: el.getAttribute(CARRY_ATTR), field: el === field.current, card: card === el ? null : card, root: el.closest(CARD_ROOT_SELECTOR), off: false }
  }, [])
  /** Moves the keys to *el*. Noted here too: with the window away, the move
   *  fires no focus event. */
  const give = useCallback((el: HTMLElement) => {
    carried.current = true
    carryFocus(el)
    note(el)
  }, [note])

  const settle = useCallback(() => {
    const was = held.current
    if (!was || (!was.off && !lost(was.el))) return
    // The keys went somewhere else first: the person's, or a program's.
    const now = document.activeElement
    if (now && now !== document.body && now !== was.el) {
      held.current = null
      return
    }
    // Turned off and on again, and nothing took its keys meanwhile.
    if (!lost(was.el)) {
      give(was.el)
      return
    }
    const fromField = was.field || was.carry === 'send'
    let to: HTMLElement | null
    if (fromField) to = usable(field.current) ?? usable(orb.current)
    else if (was.carry === 'slot') to = onScreen('slot') ?? usable(orb.current)
    else if (was.carry === 'switch' || was.carry === 'voice' || was.carry === 'take') to = (was.carry === 'take' ? sameSend(was.el) : null) ?? onScreen('switch') ?? usable(orb.current)
    else to = usable(was.card) ?? usable(was.root?.querySelector<HTMLElement>(CARD_FOCUS_SELECTOR)) ?? usable(orb.current) ?? usable(field.current)
    // Nowhere yet: the next commit places them.
    if (!to) {
      was.off = true
      return
    }
    give(to)
    if (fromField && held.current) held.current.field = true
    // The card's own body scrolls, so its answer may be out of view in it.
    if (to === was.card) to.scrollIntoView?.({ block: 'nearest' })
  }, [give])

  useLayoutEffect(settle)
  useEffect(() => {
    const watch = new MutationObserver(settle)
    watch.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['disabled'] })
    return () => watch.disconnect()
  }, [settle])

  const handlers = useMemo(() => ({
    onKeyDownCapture: (e: KeyboardEvent<HTMLElement>) => {
      if (e.repeat && carried.current) {
        if (e.key !== 'Enter' && e.key !== ' ') return
        e.preventDefault()
        e.stopPropagation()
        return
      }
      carried.current = false
      if (held.current) held.current.field = held.current.el === field.current
    },
    onPointerDownCapture: () => {
      carried.current = false
      // A press that takes no focus lets the keys go for good.
      if (held.current?.off) held.current = null
      if (held.current) held.current.field = held.current.el === field.current
    },
    onFocusCapture: (e: FocusEvent<HTMLElement>) => {
      if (held.current?.el === e.target && focusIsReturned(e.target)) return
      note(e.target)
    },
    onBlurCapture: (e: FocusEvent<HTMLElement>) => {
      if (e.relatedTarget) return
      const el = e.target
      // Read once the blur is over: a control still on screen and on without
      // the keys gave them up; one that keeps them lost only its window's
      // focus.
      queueMicrotask(() => {
        if (held.current?.el === el && !held.current.off && !lost(el) && document.activeElement !== el) held.current = null
      })
    },
  }), [note])

  return { carryField, orb: orbRef, handlers }
}

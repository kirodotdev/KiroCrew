// Shared modal-dialog keyboard behaviour: focus in on mount, focus back out on
// unmount, Escape to dismiss, and Tab/Shift+Tab cycling WITHIN the dialog.
//
// An aria-modal dialog that lets focus wander behind the overlay would let
// keyboard users activate obscured controls, so every dialog needs the same
// three pieces. They live here rather than being re-implemented per dialog.
import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react'
import { useDocumentImeLatch } from './useImeGuard'
import { useLocalCrewHidden } from '../components/overlayRoot'

/** Focusable descendants of a dialog, in DOM order, skipping disabled ones. */
export const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), ' +
  'textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])'

/**
 * What Tab can land on inside *container*, in DOM order. Two kinds match
 * FOCUSABLE and are never reached by Tab: a roving-tabindex group's unchecked
 * options (`tabIndex = -1`, RadioChipGroup), and a control its `<fieldset>`
 * turned off, which has no `disabled` attribute and ignores `focus()`.
 */
const tabStops = (container: HTMLElement | null): HTMLElement[] =>
  Array.from(container?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? [])
    .filter((el) => el.tabIndex >= 0 && !el.matches(':disabled'))

/**
 * Mount order of every trap whose Tab handling is armed. Only the newest
 * MOUNTED one moves focus on Tab.
 *
 * `enabled` covers a dialog that knows it opened an inner one. This covers the
 * one that does not: the image viewer opens from a document-level event, over
 * whichever Modal holds the markdown. Two armed traps would each pull focus
 * back inside themselves on every Tab, so focus could never leave the newer
 * dialog's first control. The order is the mount order, not the arm order, so
 * an outer dialog re-arming on a re-render does not jump back in front.
 * Escape is not gated here: its owners already consume it in order (see
 * `handleEscape`).
 */
let nextTrapOrder = 0
const armedTabTraps = new Set<number>()
const newestArmedTrap = (): number => Math.max(-1, ...armedTabTraps)

/**
 * Wire a dialog element for modal keyboard use.
 *
 * `containerRef` must point at the dialog root (the `role="dialog"` element).
 * `onEscape` is called on Escape — the caller decides whether that actually
 * closes (e.g. a dialog with work in flight can refuse).
 *
 * `enabled` exists for stacked dialogs: a dialog that opens a dialog of its own
 * must stop trapping Tab, or focus is dragged back out of the inner one on every
 * keypress. Pass `false` for as long as an inner dialog owns the keyboard.
 * Only the key handling is gated — focus-in on mount and focus-restore on
 * unmount are deliberately NOT, because tying them to `enabled` would restore
 * focus to whatever was focused before the OUTER dialog opened (i.e. behind
 * both overlays) the moment the inner one appears.
 *
 * `handleEscape` may be disabled when a caller deliberately owns Escape on a
 * bubble-phase listener. Modal uses that path so a nested overlay can consume
 * Escape before the outer dialog observes it, while this hook still owns focus
 * entry, restoration, and Tab trapping.
 *
 * `restoreFocus` gates ONLY the return half: focus still moves into the dialog
 * on mount, but nothing is restored on unmount. Pass `false` from a
 * trigger-anchored popover whose host already moves focus back itself, for two
 * reasons this hook cannot decide from the inside:
 *
 *   - The capture is `document.activeElement` at mount, and on Safari a clicked
 *     button is not focused — so for a popover opened by a click the capture
 *     lands on `<body>`, and the unmount-ordered restore then runs AFTER the
 *     host's own `trigger.focus()` and blurs the trigger it just focused.
 *   - The restore is unconditional, and a trigger-anchored popover's is
 *     deliberately not: dismissal by an outside click leaves focus where the
 *     click put it (#2533) instead of yanking it back to the trigger.
 *
 * A dialog with no single trigger (the Modal family) has neither problem and
 * keeps the default.
 *
 * `returnFocusTo` names where the return goes instead, for a dialog a Radix
 * menu item opened: the item is gone by the time the dialog mounts and the
 * menu's own trigger restore is suppressed (`useMenuOpensDialog`), so the
 * element captured at mount is `<body>`. When the element it named is no
 * longer on the page at unmount, the capture is used, as without it.
 *
 * Key handling also stands down while the dialog's Crew is hidden behind a
 * remote one (`useLocalCrewHidden`): the dialog is kept for the return, and the
 * keys belong to the Crew in front.
 *
 * The keydown listener is CAPTURE phase on purpose: dialogs stop keydown
 * propagation so the page's own shortcuts don't fire while the user types
 * inside them, and a bubble-phase listener would then never see Escape or Tab
 * from inside the dialog — breaking both dismissal and the trap.
 */
export interface DialogFocusTrapOptions {
  enabled?: boolean
  handleEscape?: boolean
  restoreFocus?: boolean
  returnFocusTo?: RefObject<HTMLElement | null>
  /** Move focus in on the next animation frame instead of in the open commit,
   *  so the tap that opens the dialog paints first (`focus()` forces style and
   *  layout of the whole dialog). Focus still lands inside before the user can
   *  act on it, unless they already moved it there themselves. Default false. */
  deferFocus?: boolean
}

export function useDialogFocusTrap(
  containerRef: RefObject<HTMLElement | null>,
  onEscape: () => void,
  { enabled = true, handleEscape = true, restoreFocus = true, returnFocusTo, deferFocus = false }: DialogFocusTrapOptions = {},
): void {
  // Move focus into the dialog on open, restore it on close, so keyboard users
  // aren't dumped at the top of the document afterwards.
  //
  // `preventScroll` on both halves matters: without it the browser scrolls every
  // scrollable ancestor to reveal the target. On open the dialog is still
  // mid-entrance (translated off-screen), so that scroll lands on the page
  // BEHIND it and the workspace visibly twitches as the animation settles; on
  // close the same happens to whatever regains focus.
  //
  // The restore target is what holds focus when this effect runs, unless that
  // is inside the dialog already (React applies a child's `autoFocus` in the
  // commit, before any effect): then it is what held focus at the first
  // render. The effect-time read stays first because a dialog closing in the
  // same commit hands focus back to its own opener before this effect runs.
  const [opener] = useState(() => document.activeElement as HTMLElement | null)
  useEffect(() => {
    const active = document.activeElement as HTMLElement | null
    const target = containerRef.current?.contains(active) ? opener : active
    const restoreTo = restoreFocus ? target : null
    const focusIn = () => {
      if (deferFocus && containerRef.current?.contains(document.activeElement)) return
      const first = tabStops(containerRef.current)[0]
      ;(first ?? containerRef.current)?.focus({ preventScroll: true })
    }
    const frame = deferFocus ? requestAnimationFrame(focusIn) : (focusIn(), 0)
    // Read once, when the dialog opens: the opener is set before the dialog
    // mounts and nothing changes it while the dialog is up.
    const named = returnFocusTo?.current
    return () => {
      if (frame) cancelAnimationFrame(frame)
      ;(named?.isConnected ? named : restoreTo)?.focus?.({ preventScroll: true })
    }
  }, [containerRef, restoreFocus, returnFocusTo, opener, deferFocus])

  // IME guard for the Tab-cycles-focus path. This listener receives NATIVE
  // KeyboardEvents (window capture), which `useImeGuard`'s synthetic-only
  // `claimEnter` cannot consume — so it shares the guard's tracked latch via
  // `useDocumentImeLatch` (which owns the document-capture composition
  // tracking, the enabled-keyed reset, and the stranded-latch recovery).
  // IMEs use Tab to cycle the candidate list, and on WebKit the keydown that
  // commits a candidate arrives AFTER `compositionend` with `isComposing`
  // already false — unguarded, a Tab composed into a dialog input that
  // happens to be the last (or first) focusable element yanks focus and
  // aborts the composition.
  const imeLatch = useDocumentImeLatch(enabled)
  const crewHidden = useLocalCrewHidden()

  // This trap's place in `armedTabTraps`, fixed at mount. Declared before the
  // key effect so it is set when that effect first arms.
  const mountOrderRef = useRef(0)
  useLayoutEffect(() => { mountOrderRef.current = ++nextTrapOrder }, [])

  // A layout effect, so Escape and the Tab trap are armed in the same commit
  // that mounts the dialog: a passive effect can run a task later, and a key
  // pressed in that gap was dropped (see Modal's Escape listener).
  useLayoutEffect(() => {
    if (!enabled || crewHidden) return
    const order = mountOrderRef.current
    armedTabTraps.add(order)
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && handleEscape) {
        // An Escape the IME owns must not dismiss the dialog: the user is
        // cancelling a candidate list, not their part-filled form. `claimKey`
        // owns the whole decline (see its contract in useImeGuard.ts) — a
        // mid-composition Escape keeps its default action so the IME can
        // still cancel the candidate. The claim sits INSIDE this branch on
        // purpose: `claimKey` stops propagation on the keys it declines, and
        // a hoisted claim would swallow Escapes belonging to callers that own
        // dismissal on bubble-phase listeners (`handleEscape = false`).
        if (!imeLatch.claimKey(e)) return
        onEscape()
        return
      }
      const container = containerRef.current
      if (e.key !== 'Tab' || !container) return
      // A newer trap owns Tab (see `armedTabTraps`).
      if (newestArmedTrap() !== order) return
      // Only real Tab stops count: any other element as `lastEl` would stop the
      // trap from ever wrapping, and as `firstEl` would swallow the Tab.
      const items = tabStops(container).filter((el) => el.offsetParent !== null)
      if (!items.length) return
      const firstEl = items[0]
      const lastEl = items[items.length - 1]
      const active = document.activeElement
      const wrapsForward = !e.shiftKey && active === lastEl
      const wrapsBackward = e.shiftKey && (active === firstEl || active === container)
      const refocuses = !wrapsForward && !wrapsBackward && !container.contains(active)
      // A mid-dialog Tab is the browser's to move, not the trap's — so it is
      // also not the trap's to claim: claiming it would consume legitimate
      // navigation inside the post-composition latch window.
      if (!wrapsForward && !wrapsBackward && !refocuses) return
      // A Tab the IME owns must not cycle focus — the user is choosing a
      // candidate, not leaving the field. `claimKey` owns the whole decline
      // (stopPropagation always; preventDefault only in the post-composition
      // latch window where the browser would otherwise act) — see its
      // contract in useImeGuard.ts. It must run before the preventDefault()
      // and focus move so the IME keeps the key.
      if (!imeLatch.claimKey(e)) return
      e.preventDefault()
      ;(wrapsBackward ? lastEl : firstEl).focus()
    }
    window.addEventListener('keydown', onKey, true)
    return () => {
      window.removeEventListener('keydown', onKey, true)
      armedTabTraps.delete(order)
    }
  }, [containerRef, onEscape, enabled, handleEscape, imeLatch, crewHidden])
}

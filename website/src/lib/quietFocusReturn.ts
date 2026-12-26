/**
 * Focus return without the keyboard ring after a pointer interaction.
 *
 * Radix's DropdownMenu and Select open on `pointerdown` and cancel it, so their
 * trigger never takes mouse focus. When they close they hand focus back by
 * calling the trigger's `focus()`, and Chromium shows `:focus-visible` on a
 * scripted focus unless the previous focus came from a mouse click. Every
 * pointer open, pick and close therefore left the global accent ring painted on
 * the trigger: a keyboard cue the user never asked for, often half covered by
 * the pane beside it.
 *
 * `quietNextFocus` leaves the open/close logic to Radix, including whether
 * focus goes back at all (it does not after an outside click), and changes only
 * how that focus paints: after pointer input, the trigger's next `focus()` call
 * in the current task passes `focusVisible: false`. A keyboard close (Escape,
 * Enter on an item) keeps the ring, because there it shows where focus landed.
 *
 * `carryFocus` is the same rule for a focus the program moves on its own (a
 * control that held the keys left the screen): the ring shows only when the
 * person's last input was a key, and never after a press or before any input.
 * The focus events its call fires are the program's (`focusIsCarried`), so a
 * handler that answers the person's focus can let them pass.
 *
 * A window that gets the keys back gives the focus to the element that has it
 * in the page, and fires that element's focus events. That is no look and no
 * choice of the person's either (`focusIsReturned`).
 */

import { registerModuleStateReset } from './moduleStateReset'

/** A key that only modifies a pointer gesture (Shift+click) and is not navigation. */
function isModifierKey(key: string): boolean {
  return key === 'Shift' || key === 'Control' || key === 'Alt' || key === 'Meta'
    || key === 'CapsLock' || key === 'Fn' || key === 'AltGraph'
}

/** The most recent person input: a pointer press, a key, or none yet. */
let lastInput: 'none' | 'pointer' | 'key' = 'none'

/** The element `carryFocus` focuses, while its `focus()` call runs. */
let carrying: HTMLElement | null = null

/** The element the window gave the focus back to, until it loses it. */
let returned: Element | null = null

// Installed at import, before any overlay can open, so the first close already
// knows which input opened it. Capture phase, so a primitive's own handler
// cannot hide the input.
if (typeof window !== 'undefined') {
  window.addEventListener('pointerdown', () => { lastInput = 'pointer' }, true)
  window.addEventListener('keydown', (e) => { if (!isModifierKey(e.key)) lastInput = 'key' }, true)
  // The browser tells the window first, then the element that has the focus,
  // which may have taken it while the window was away.
  window.addEventListener('focus', (e) => { if (!(e.target instanceof Node)) returned = document.activeElement }, true)
  window.addEventListener('blur', () => { returned = null }, true)
}

/** Whether the most recent person input was a pointer press rather than a key. */
export function lastInputIsPointer(): boolean {
  return lastInput === 'pointer'
}

/** Whether the most recent person input was a key (not a bare modifier). */
export function lastInputIsKey(): boolean {
  return lastInput === 'key'
}

/** Test seam: no input seen yet, as at load. */
export function __resetQuietFocusReturnForTests(): void {
  lastInput = 'none'
  returned = null
}
registerModuleStateReset(__resetQuietFocusReturnForTests)

/**
 * Make *el*'s next `focus()` call, made later in this task, skip the
 * `:focus-visible` ring when the last input was a pointer. Call it from an
 * overlay's `onCloseAutoFocus` handler, which runs just before Radix's own
 * focus return. No-op for keyboard input, a missing element, or an element that
 * already carries its own `focus` property.
 */
export function quietNextFocus(el: HTMLElement | null | undefined): void {
  if (!el || !lastInputIsPointer() || Object.prototype.hasOwnProperty.call(el, 'focus')) return
  const native = el.focus
  const restore = () => { delete (el as { focus?: unknown }).focus }
  el.focus = (options?: FocusOptions) => {
    restore()
    // `focusVisible` is in the HTML spec and shipped in Chromium, Firefox and
    // Safari, but not yet in TypeScript's DOM lib.
    native.call(el, { ...options, focusVisible: false } as FocusOptions)
  }
  // Radix calls focus() synchronously after this handler; if it decides not
  // to, drop the shim before anything else can hit it.
  setTimeout(restore, 0)
}

/**
 * Moves the focus to *el* for the program, not the person: with the
 * `:focus-visible` ring only when the person's last input was a key, so a
 * keyboard user sees where the focus went and a press shows nothing. It
 * scrolls nothing: the person did not ask for the view to move.
 */
export function carryFocus(el: HTMLElement | null | undefined): void {
  if (!el) return
  const outer = carrying
  carrying = el
  try {
    // `focusVisible` is in the HTML spec, not yet in TypeScript's DOM lib.
    el.focus({ preventScroll: true, ...(lastInputIsKey() ? undefined : { focusVisible: false }) } as FocusOptions)
  } finally {
    carrying = outer
  }
}

/** Whether the focus arriving on *el* now is one `carryFocus` moves: the
 *  browser fires a focus's events inside the `focus()` call that moves it, so
 *  this holds only for those events, never for the person's Tab or press. */
export function focusIsCarried(el: EventTarget | null): boolean {
  return el !== null && el === carrying
}

/** Whether the focus arriving on *el* now is only the window's own, back on
 *  the element that has it in the page: the person came back to the window, and
 *  did not move the focus there. */
export function focusIsReturned(el: EventTarget | null): boolean {
  return el !== null && el === returned
}

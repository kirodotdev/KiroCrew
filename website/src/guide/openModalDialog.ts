import { GUIDE_LAYER_SELECTOR } from './probeRegistry'

/**
 * A page dialog that is modal right now (never the guide's own layer).
 *
 * The ONE spelling of "a modal holds the window", shared by the guide (which
 * steps aside for it) and by `paneVisibility` (a chat transcript behind it is
 * not on screen). Kept apart from `GuideLayer` so a hook can ask it without
 * importing the guide's component module.
 */
export function openModalDialog(root: Document = document): Element | null {
  // The topmost one: a confirm opened from inside another dialog portals
  // after it in document order (into the same root), so it comes later and
  // covers it.
  const open = Array.from(root.querySelectorAll('[role="dialog"][aria-modal="true"], [role="alertdialog"][aria-modal="true"]'))
  for (let i = open.length - 1; i >= 0; i--) {
    if (!open[i].closest(GUIDE_LAYER_SELECTOR)) return open[i]
  }
  return null
}

/** Whether any page dialog covers the page: an `openModalDialog` one, or a
 *  Radix dialog (`ui/dialog`), which marks itself `role="dialog"` with
 *  `data-state="open"` instead. A Radix popover renders the same pair inside
 *  its popper wrapper and is not modal; the guide's own layer never counts. */
export function modalDialogOpen(root: Document = document): boolean {
  return !!openModalDialog(root) || openRadixDialogs(root).length > 0
}

function openRadixDialogs(root: Document): Element[] {
  return Array.from(root.querySelectorAll('[role="dialog"][data-state="open"]'))
    .filter(el => !el.closest('[data-radix-popper-content-wrapper]') && !el.closest(GUIDE_LAYER_SELECTOR))
}

/**
 * Whether *el* is drawn: the one test a guide on an app's page puts to what it
 * finds in the whole document. An app kept alive off screen keeps its page
 * there, under a `hidden` element, and a closed layer may stay undisplayed or
 * invisible. One fading in, still at opacity 0, does count as drawn.
 */
export function inSight(el: Element): boolean {
  return typeof el.checkVisibility === 'function' ? el.checkVisibility({ visibilityProperty: true }) : !el.closest('[hidden]')
}

/** Whether an open `<dialog>` was opened with `showModal()`; one that was not
 *  covers nothing. A browser too old to know `:modal` throws: there an open
 *  one counts. */
function nativeModal(el: Element): boolean {
  try { return el.matches(':modal') } catch { return true }
}

/** `modalDialogOpen` for a guide on an app's page: only a dialog `inSight`
 *  counts, and so do those an app may bring along, a native modal `<dialog>`
 *  and Radix's AlertDialog. */
export function modalDialogInSight(root: Document = document): boolean {
  const modal = Array.from(root.querySelectorAll('[role="dialog"][aria-modal="true"], [role="alertdialog"][aria-modal="true"], [role="alertdialog"][data-state="open"]'))
  const native = Array.from(root.querySelectorAll('dialog[open]')).filter(nativeModal)
  return [...modal, ...native].filter(el => !el.closest(GUIDE_LAYER_SELECTOR)).concat(openRadixDialogs(root)).some(inSight)
}

/** `anotherEscapeOwnerIsOpen` for a guide on an app's page: only an owner
 *  `inSight` counts, and never the guide's own card, whatever the app draws.
 *  A dialog owns Escape when it is modal, an open Radix dialog or popover, or
 *  a native modal `<dialog>`; an inline, non-modal `role="dialog"` panel does
 *  not, so Escape still ends the guide beside it. */
export function escapeOwnerInSight(root: Document = document): boolean {
  const owners = Array.from(root.querySelectorAll('[role="dialog"][aria-modal="true"], [role="alertdialog"], [role="dialog"][data-state="open"], [data-escape-owner]'))
  const native = Array.from(root.querySelectorAll('dialog[open]')).filter(nativeModal)
  return [...owners, ...native].some(el => !el.closest(GUIDE_LAYER_SELECTOR) && inSight(el))
}

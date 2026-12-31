/**
 * Tells `tray.css` that a dialog stands in the shell, so the tray goes under it.
 *
 * Not a `:has()` on the shell: with one, every node that came to the page, or left it, had the whole page
 * styled again, three times over in one press on a card.
 */
import { chromeQueryAll } from '../../pages/chat/appChrome'

const DIALOG = '[aria-modal="true"]'
/** Any dialog, one that leaves the page usable too, and a card's picture opened large. */
const ANY_DIALOG = [DIALOG, 'dialog[open]', '[role="dialog"]', '[role="alertdialog"]', '[data-picture-viewer]'].join()

/** A dialog of the app's own is on screen: a new card waits for it. A message can carry the same marks, and holds nothing back. */
export const dialogOpen = () => chromeQueryAll(document, ANY_DIALOG).some(e => e.checkVisibility?.() !== false)

export function watchDialogs(shell: HTMLElement): () => void {
  const read = () => { shell.toggleAttribute('data-dialog-over', shell.querySelector(DIALOG) !== null) }
  read()
  const mo = new MutationObserver(read)
  mo.observe(shell, { childList: true, subtree: true, attributes: true, attributeFilter: ['aria-modal'] })
  return () => { mo.disconnect(); shell.removeAttribute('data-dialog-over') }
}

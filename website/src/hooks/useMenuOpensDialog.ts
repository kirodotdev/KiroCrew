// Focus hand-off for a Radix menu item that opens another layer: a dialog, a
// picker, or an inline editor that takes focus. Lives beside
// `useDialogFocusTrap` because it is the other half of the same contract: the
// trap moves focus into a dialog, and this hook keeps the closing menu from
// pulling focus back out of it.
import { useCallback, useRef, type SyntheticEvent } from 'react'
import { isTouchDevice } from '../utils/isTouchDevice'

/**
 * Hand focus from a closing Radix menu (DropdownMenu / ContextMenu) to the
 * layer one of its items opened, and back to the menu's opener afterwards.
 *
 * Two Radix behaviours meet here, one macrotask apart:
 *
 *   1. Item select is dispatched with `flushSync`, so a layer set from
 *      `onSelect` mounts in a commit where the menu's FocusScope is STILL
 *      trapping focus. The layer focuses itself, the trap yanks focus straight
 *      back into a menu that then unmounts, and focus is stranded on `body`.
 *      `openLayer` therefore defers the open by one macrotask
 *      (`setTimeout(…, 0)`), past the menu's own close commit.
 *   2. When the menu content unmounts, its FocusScope schedules the restore to
 *      the trigger one macrotask later and fires `onCloseAutoFocus` from that
 *      task. By then the layer owns focus, so restoring the trigger would steal
 *      it (a dialog loses its focus; an inline input blurs and cancels the
 *      edit). An item that opened a layer arms a one-shot flag, and the menu's
 *      `onCloseAutoFocus` consumes it and calls `preventDefault()`.
 *
 * Because the trigger restore was suppressed, a dialog hands focus back itself
 * on close, and only once it has unmounted: a dialog's own focus restore runs
 * at unmount, aimed at what had focus when it mounted, which is `body` (the
 * menu was already gone), and a Radix `Dialog` also pulls a focus moved
 * outside it back inside while it is still up. A `returnFocus()` from the
 * close handler therefore lands too early and is undone. A Radix `Dialog`
 * takes `onDialogCloseAutoFocus` on its `DialogContent`; a `Modal` takes
 * `returnFocusTo={openerRef}`. `returnFocus()` is for a layer with no restore
 * of its own, called once that layer is gone. An inline editor that owns
 * focus while mounted (a rename field) has no close hand-back and only needs
 * `armSkipRestore()`.
 *
 * Usage:
 *   - `rememberOpener` on the trigger's `onPointerDown` / `onKeyDown` /
 *     `onClick`. The `onClick` binding covers a screen reader's activation,
 *     Switch Control and `element.click()`, which open the menu with a click
 *     alone and send no pointer or key event. It reads
 *     `currentTarget` from the trigger's own event rather than
 *     `document.activeElement`: Safari does not focus a button on pointer
 *     click, so the active element would still be whatever had focus before.
 *   - `onCloseAutoFocus` on the menu content. It returns whether it consumed
 *     an armed flag, so a site with its own fallback (e.g. skip the restore
 *     after a pointer dismissal) can run that only when it returns false.
 *   - `openLayer(() => setDialog(…))` from the item's `onSelect` for a dialog
 *     or picker; `armSkipRestore()` for a layer that mounts in the same commit
 *     and grabs focus on its own next frame.
 *   - `openField(() => setEditing(true))` for a row that opens a text field. It is
 *     `openLayer`, but on a touch device the field opens at once: an iPhone shows
 *     its keyboard only for a focus inside the tap, and a touch menu is non-modal
 *     (`DropdownMenu`), so there is no trap to wait for.
 *   - `disarm()` when the caller knows no suppression can be pending, as a
 *     guard against a menu dismissed without firing `onCloseAutoFocus`.
 *
 * Every returned function has a stable identity, so passing them to memoized
 * rows does not invalidate those rows.
 */
export function useMenuOpensDialog() {
  const openerRef = useRef<HTMLElement | null>(null)
  const armedRef = useRef(false)

  const rememberOpener = useCallback((e: SyntheticEvent<HTMLElement>) => {
    openerRef.current = e.currentTarget
  }, [])

  const armSkipRestore = useCallback(() => {
    armedRef.current = true
  }, [])

  const openLayer = useCallback((open: () => void) => {
    armedRef.current = true
    setTimeout(open, 0)
  }, [])

  const openField = useCallback((open: () => void) => {
    if (!isTouchDevice()) return openLayer(open)
    armedRef.current = true
    open()
  }, [openLayer])

  const onCloseAutoFocus = useCallback((e: Event): boolean => {
    if (!armedRef.current) return false
    armedRef.current = false
    e.preventDefault()
    return true
  }, [])

  const disarm = useCallback(() => {
    armedRef.current = false
  }, [])

  const returnFocus = useCallback(() => {
    openerRef.current?.focus({ preventScroll: true })
  }, [])

  // Radix fires this after the dialog content has unmounted, in place of its
  // own restore. An opener no longer on the page (its row was deleted) leaves
  // that restore alone.
  const onDialogCloseAutoFocus = useCallback((e: Event) => {
    const opener = openerRef.current
    if (!opener?.isConnected) return
    e.preventDefault()
    opener.focus({ preventScroll: true })
  }, [])

  return { rememberOpener, armSkipRestore, openLayer, openField, onCloseAutoFocus, disarm, returnFocus, onDialogCloseAutoFocus, openerRef }
}

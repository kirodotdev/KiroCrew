/**
 * The confirm Mark done and Mark failed open before they end a step. It says
 * what the mark does: the step ends with no reply sent to it, a run whose only
 * step it is completes (or fails) at once, and a run the person paused stays
 * paused. Every surface that draws the two marks asks through this hook, so
 * they read the same wherever the buttons sit.
 */
import type { ReactNode, RefObject } from 'react'

import type { KasRunNode, KasRunRow } from '../../../api/client'
import { useConfirm } from '../../../components/ConfirmDialog'
import { i18nT } from '../../../i18n/t'
import { nodeCan, stepDisplayLabel } from './kasModel'
import { useWithdrawStaleStop } from './KasRunBits'

/** The status a mark gives the step. */
export type KasStepMark = 'completed' | 'failed'

/** The ask's title, body and confirm button, by literal key so `[key-refs]` checks each. */
function markCopy(mark: KasStepMark): { title: string; body: string; action: string } {
  return mark === 'completed'
    ? {
        title: i18nT('apps.workflows.kas.mark_done_title'),
        body: i18nT('apps.workflows.kas.mark_done_body'),
        action: i18nT('apps.workflows.kas.mark_done'),
      }
    : {
        title: i18nT('apps.workflows.kas.mark_failed_title'),
        body: i18nT('apps.workflows.kas.mark_failed_body'),
        action: i18nT('apps.workflows.kas.mark_failed'),
      }
}

/**
 * Asks before a step of `row` is marked done or failed. `confirmMark(mark)`
 * opens the confirm for `node` and resolves true only when the person presses
 * the action's own button (Mark done or Mark failed); Cancel, Escape and the
 * backdrop resolve false. The caller sends its request only on true, and
 * renders `confirmDialog` once beside its buttons. A mark picked from a menu
 * passes the menu's `openerRef` as `returnFocusTo`, so focus goes back to the
 * menu's trigger when the confirm closes.
 *
 * An open ask is withdrawn (it resolves false) once `node` can be marked
 * neither done nor failed, so a yes never goes to a step that already moved on.
 */
export function useKasStepMarkConfirm(
  row: KasRunRow,
  node: KasRunNode | null,
): { confirmMark: (mark: KasStepMark, returnFocusTo?: RefObject<HTMLElement | null>) => Promise<boolean>; confirmDialog: ReactNode } {
  const { confirm, confirmDialog, cancel: withdraw } = useConfirm()
  const markable = !!node && (nodeCan(node, 'complete') || nodeCan(node, 'fail'))
  // The Stop confirm's withdraw, keyed on whether the step can still be marked.
  const asking = useWithdrawStaleStop(markable, withdraw)

  const confirmMark = async (mark: KasStepMark, returnFocusTo?: RefObject<HTMLElement | null>): Promise<boolean> => {
    if (!node) return false
    const copy = markCopy(mark)
    asking.current = true
    try {
      return await confirm({
        title: copy.title,
        body: (
          <>
            <p className="m-0 mb-2 font-semibold text-text-strong">{stepDisplayLabel(row.nodes, node.id, node.label) || node.id}</p>
            <p className="m-0">{copy.body}</p>
          </>
        ),
        confirmLabel: copy.action,
        // The confirm button keeps the look of the button that opened it.
        danger: mark === 'failed',
        returnFocusTo,
      })
    } finally {
      asking.current = false
    }
  }
  return { confirmMark, confirmDialog }
}

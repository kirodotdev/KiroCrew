/**
 * Gap 9: a nested card above the composer for every KAS workflow approval held
 * against THIS chat (a step tool approval, or a plan approval). Without it a
 * held step approval lives only under the run card, which scrolls out of view —
 * so once it is gone there is nothing near the composer to answer.
 *
 * The card itself is the SAME `KasRunApproval` the run views draw (one source
 * of truth for how an approval renders and answers); this only sources the
 * approvals for the slot and places them in the composer stack, and notes them
 * so the run's card in this chat does not offer the same buttons again
 * (`kasComposerCopy.ts`).
 */
import { DOCK_CARD_ATTR, DOCK_CARD_MAX_H } from '../../pages/chat/composerDockMetrics'
import { KasRunApproval } from '../workflows/kas/KasRunView'
import { useNoteComposerApprovals } from '../workflows/kas/kasComposerCopy'
import { useKasComposerApprovals } from '../workflows/kas/useKasWorkflows'

export function KasComposerApprovals({ slotId }: { slotId: string | null }) {
  const approvals = useKasComposerApprovals(slotId)
  useNoteComposerApprovals(slotId, approvals.map(approval => approval.key))
  if (!slotId || approvals.length === 0) return null
  return (
    // Capped as the chat's own approval card is (`ToolApprovalCard`): a long plan, or many
    // requests, scroll here and never pass the pane's clipped top.
    <div {...{ [DOCK_CARD_ATTR]: '' }} className={`px-4 pt-2 mb-1 flex flex-col gap-2 overflow-y-auto ${DOCK_CARD_MAX_H}`} data-testid="kas-composer-approvals">
      {approvals.map(approval => (
        <KasRunApproval key={approval.key} approval={approval} asker={approval.asker} />
      ))}
    </div>
  )
}

import type { ChatMessage } from '../types'
import { parseRecoveryMessage } from '../pages/chat/RecoveryCard'
import { isHiddenInvisibleAssistantRow } from '../utils/invisibleText'

/** Mirrors `chat_utils.HOST_DECLINE_CAUSE_META_KEY` (Python); the value is the decline's cause. */
const HOST_DECLINE_CAUSE_META_KEY = 'host_decline_cause'

/**
 * True when the turn containing `index` had a tool call blocked by policy.
 *
 * Used to drop the generic "Steered" chip from that turn's reply. The chip is
 * correct for a steer the PERSON sent and wrong here: the same mechanism carries
 * a system policy notice, so the chip reads as though the user had steered the
 * turn — the exact misattribution the notice exists to correct. The blocked-tool
 * card already states what happened, so the chip is not just ambiguous but
 * redundant.
 *
 * Classifies the row through `parseRecoveryMessage` rather than re-declaring the
 * marker literal. That literal lives in exactly one production place — the
 * `PREFIXES` table in `RecoveryCard.tsx` — which is the only copy
 * `test_recovery_card_prefixes.py`'s cross-language drift guard reads. A second
 * copy here would sit outside that guard, so a change to the Python constant
 * would keep the card rendering (guarded) while silently breaking this
 * suppression (unguarded).
 *
 * Scanning backwards to the turn head means the answer is identical while the
 * reply is still streaming and after a history reload: the blocked row and the
 * notice row are both appended at deny time, which is before any of the reply's
 * text arrives. A `meta` flag on the assistant row could not do this — the
 * streaming row has no persisted meta yet, so the chip would appear live and
 * vanish on refresh.
 *
 * A host approval decline is the same misattribution: the host folds its own notice
 * into the turn, and the row telling the person the host declined carries the
 * cause under `HOST_DECLINE_CAUSE_META_KEY`, so that row suppresses the chip too.
 *
 * A turn that ALSO carries a steer the person sent keeps its chip: their steer
 * deserves its acknowledgement, and suppressing on the presence of a policy
 * notice alone would silently swallow it.
 */
export function turnHadPolicyBlock(messages: readonly ChatMessage[], index: number): boolean {
  let blocked = false
  for (let i = Math.min(index, messages.length - 1); i >= 0; i--) {
    const m = messages[i]
    if (!m) continue
    // Turn head: a real user message. A steer is also role `user`, so it must
    // NOT end the scan — it lives INSIDE the turn it was injected into.
    if (m.role === 'user') {
      if ((m.meta as Record<string, unknown> | undefined)?.steer) return false
      break
    }
    if (m.role === 'inject' && isToolBlockedNotice(m)) {
      blocked = true
    }
    if ((m.meta as Record<string, unknown> | undefined)?.[HOST_DECLINE_CAUSE_META_KEY]) {
      blocked = true
    }
  }
  return blocked
}

/** Each row's own answers, kept per message object: store rows are replaced,
 *  never edited in place, and the whole-transcript walks ask every row again on
 *  each streamed frame. An assistant row is `shown`, `hidden` (invisible-only
 *  text) or `steer-only` (hidden only when its turn drops the Steered chip). */
type RowHidden = 'shown' | 'hidden' | 'steer-only'
const rowHiddenByRow = new WeakMap<ChatMessage, RowHidden>()
const toolBlockedByRow = new WeakMap<ChatMessage, boolean>()

function rowHiddenOf(m: ChatMessage): RowHidden {
  let hidden = rowHiddenByRow.get(m)
  if (hidden === undefined) {
    if (!isHiddenInvisibleAssistantRow(m, { steerChip: false })) hidden = 'shown'
    else hidden = isHiddenInvisibleAssistantRow(m) ? 'hidden' : 'steer-only'
    rowHiddenByRow.set(m, hidden)
  }
  return hidden
}

function isToolBlockedNotice(m: ChatMessage): boolean {
  let blocked = toolBlockedByRow.get(m)
  if (blocked === undefined) {
    blocked = parseRecoveryMessage(m.content ?? '')?.kind === 'tool_blocked'
    toolBlockedByRow.set(m, blocked)
  }
  return blocked
}

/**
 * True when assistant row `m` draws nothing on a surface that shows file chips:
 * invisible-only text, or a reply that is only a `[STEERING …]` note in a turn
 * whose Steered chip `turnHadPolicyBlock` drops. `messages` and `index` locate
 * only that turn's preceding rows because the rendered row may come from a
 * deferred snapshot. The reply bubble, footer placement and Regenerate anchor
 * all ask this, so a hidden row never keeps actions from the row above it.
 */
export function isHiddenReplyAt(m: ChatMessage, messages: readonly ChatMessage[], index: number): boolean {
  const hidden = rowHiddenOf(m)
  return hidden === 'hidden' || (hidden === 'steer-only' && turnHadPolicyBlock(messages, index))
}

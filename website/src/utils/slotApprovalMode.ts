import type { ChatSlot } from '../types'
import { i18nT } from '../i18n/t'

export type SlotApprovalMode = 'yolo' | 'trust' | 'trust_reads' | 'approve_for_me' | 'normal'

/**
 * The approval mode a chat header shows for one slot.
 *
 * A slot is trusted by either the person's own "trust this session" flag or a
 * live app-armed scoped grant (`trust_scope`, blank once the grant lapses). Both
 * auto-approve the slot's tools, so both read as trust here.
 *
 * `approveForMe` is the KAS session's approve-for-me read-back (the slot's
 * selection-capabilities `approve_for_me`). The gateway turns it off under any
 * of the modes above, so it shows only in their absence.
 */
export function slotApprovalMode(
  approvalMode: string | undefined,
  slot: Pick<ChatSlot, 'trust' | 'trust_scope' | 'trust_reads' | 'chat_yolo_remaining_secs'> | undefined,
  approveForMe?: boolean,
): SlotApprovalMode {
  // The whole-gateway grant, or this chat's own YOLO (0 = off, -1 = until shutdown).
  if (approvalMode === 'yolo' || (slot?.chat_yolo_remaining_secs ?? 0) !== 0) return 'yolo'
  if (slot?.trust || slot?.trust_scope) return 'trust'
  if (slot?.trust_reads) return 'trust_reads'
  if (approveForMe) return 'approve_for_me'
  return 'normal'
}

/**
 * True when an app-armed scoped grant, not the person's own flag, is what makes
 * the slot trusted. The picker names the grant in that state.
 */
export function slotTrustIsScoped(
  slot: Pick<ChatSlot, 'trust' | 'trust_scope'> | undefined,
): boolean {
  return !slot?.trust && !!slot?.trust_scope
}

/**
 * The notice for a mode pick the gateway answered as not done, or '' for any other
 * answer: `mode_not_saved` (the record holding the pick could not be saved first),
 * `pick_superseded` (a newer pick in the chat won) and `mode_change_not_saved`
 * (the mode changed, and a restart may bring the old one back).
 */
export function pickRefusalNotice(payload: unknown): string {
  const code = (payload as { code?: unknown } | null | undefined)?.code
  if (code === 'mode_not_saved') return i18nT('components.approvalModePicker.mode_not_saved')
  // The mode did change here; only the record a restart reads was left behind.
  if (code === 'mode_change_not_saved') return i18nT('components.approvalModePicker.mode_change_not_saved')
  if (code === 'pick_superseded') return i18nT('components.approvalModePicker.pick_superseded')
  return ''
}

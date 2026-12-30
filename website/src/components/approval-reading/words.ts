import { i18nT } from '../../i18n/t'
import { fmtList } from '../../i18n/format'
import { LOSS_ANY_KEYS, LOSS_KEYS } from './lossKeys'
import type { ApprovalReading, ReadingLoss } from './types'

const KEEPS_VERB = new Set(['remote_history', 'local_changes', 'overwrite'])

/** A kind that is not a deletion, worded to follow the button's own words. */
function thenPhrase({ noun, count }: ReadingLoss): string {
  if (noun === 'remote_history') return i18nT('components.approvalReading.then_history')
  if (noun === 'local_changes') return i18nT('components.approvalReading.then_changes')
  return count > 0 ? i18nT('components.approvalReading.then_overwrite', { count }) : i18nT('components.approvalReading.then_overwrite_any')
}

function lossPhrase({ noun, count }: ReadingLoss): string {
  if (count > 0 && LOSS_KEYS[noun]) return i18nT(LOSS_KEYS[noun], { count })
  return i18nT(LOSS_ANY_KEYS[noun] ?? 'components.approvalReading.loss_any_cloud_resource')
}

/** One verb for the whole list: "Delete 1 server and 1 firewall group". A loss
 *  that is not a deletion keeps the words it has. *then* words it to follow the
 *  button's own words: "delete 1 server and 1 firewall group". */
export function lossList(losses: ReadingLoss[], then = false): string {
  const deleted = losses.filter(l => !KEEPS_VERB.has(l.noun))
  const rest = losses.filter(l => KEEPS_VERB.has(l.noun)).map(then ? thenPhrase : lossPhrase)
  if (!deleted.length) return fmtList(rest)
  const items = fmtList(deleted.map(lossPhrase))
  const verbed = then ? i18nT('components.approvalReading.then_delete', { items }) : i18nT('components.approvalReading.delete_list', { items })
  return fmtList([verbed, ...rest])
}

/** What the confirm button adds after its own words when the command cannot be
 *  undone, or null. Past two kinds it gives a total, but only when every count is
 *  known. */
export function confirmText(reading: ApprovalReading | undefined): string | null {
  if (!reading?.ok || reading.losses.length === 0) return null
  const { losses } = reading
  if (losses.length > 2 && losses.every(l => l.count > 0)) {
    return i18nT('components.approvalReading.then_many', { count: losses.reduce((sum, l) => sum + l.count, 0) })
  }
  return lossList(losses, true)
}

/** Why the card appeared, only when a rule made it; '' otherwise. */
export function whyText(why: string): string {
  switch (why) {
    case 'soft_confirm':
      return i18nT('components.approvalReading.why_soft_confirm')
    case 'deny_override':
      return i18nT('components.approvalReading.why_deny_override')
    case 'rule':
      return i18nT('components.approvalReading.why_rule')
    default:
      return ''
  }
}

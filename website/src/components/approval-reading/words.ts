import { i18nT } from '../../i18n/t'
import { fmtList } from '../../i18n/format'
import { showInvisible } from '../../utils/invisibleText'
import { LOSS_ANY_KEYS, LOSS_KEYS, MESSAGE_KEYS } from './keys'
import type { ApprovalReading, ReadingLoss, ReadingMessage } from './types'

/** Arguments come from the command being approved: invisibles are made visible. */
const shown = (args?: Record<string, string>) =>
  Object.fromEntries(Object.entries(args ?? {}).map(([name, value]) => [name, showInvisible(value)]))

/** A message in the reader's language. An id this build has no words for reads
 *  as an unrecognised line, never as nothing. */
export function say({ k, a }: Pick<ReadingMessage, 'k' | 'a'>): string {
  const key = MESSAGE_KEYS[k]
  return key ? i18nT(key, shown(a)) : i18nT('components.approvalReading.u_line_unknown')
}

const KEEPS_VERB = new Set(['remote_history', 'local_changes', 'overwrite'])

function lossPhrase({ noun, count }: ReadingLoss): string {
  if (count > 0 && LOSS_KEYS[noun]) return i18nT(LOSS_KEYS[noun], { count })
  return i18nT(LOSS_ANY_KEYS[noun] ?? 'components.approvalReading.loss_any_cloud_resource')
}

/** One verb for the whole list: "Delete 1 server and 1 firewall group". A loss
 *  that is not a deletion keeps the words it has. */
export function lossList(losses: ReadingLoss[]): string {
  const deleted = losses.filter(l => !KEEPS_VERB.has(l.noun))
  const rest = losses.filter(l => KEEPS_VERB.has(l.noun)).map(lossPhrase)
  if (!deleted.length) return fmtList(rest)
  return fmtList([i18nT('components.approvalReading.delete_list', { items: fmtList(deleted.map(lossPhrase)) }), ...rest])
}

/** What the confirm button says when the command cannot be undone, or null.
 *  Past two kinds it gives a total, but only when every count is known. */
export function confirmText(reading: ApprovalReading | undefined): string | null {
  if (!reading?.ok || reading.losses.length === 0) return null
  const { losses } = reading
  if (losses.length > 2 && losses.every(l => l.count > 0)) {
    return i18nT('components.approvalReading.allow_many', { count: losses.reduce((sum, l) => sum + l.count, 0) })
  }
  return lossList(losses)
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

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

function lossPhrase({ noun, count }: ReadingLoss): string {
  if (count > 0 && LOSS_KEYS[noun]) return i18nT(LOSS_KEYS[noun], { count })
  return i18nT(LOSS_ANY_KEYS[noun] ?? 'components.approvalReading.loss_any_cloud_resource')
}

export const lossList = (losses: ReadingLoss[]) => fmtList(losses.map(lossPhrase))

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

export function headline(reading: Extract<ApprovalReading, { ok: true }>): string {
  if (reading.losses.length) return lossList(reading.losses)
  if (reading.steps.length === 1) return say(reading.steps[0].title)
  return i18nT('components.approvalReading.run_steps', { count: reading.steps.length })
}

export function riskText(reading: Extract<ApprovalReading, { ok: true }>): string {
  const known = reading.losses.length
    ? i18nT('components.approvalReading.risk_items', { items: lossList(reading.losses) })
    : i18nT('components.approvalReading.risk_none')
  // Two sentences of their own, so each gets a line: a list joiner has none in every locale.
  return reading.unchecked ? `${known}\n${i18nT('components.approvalReading.risk_unchecked')}` : known
}

export function whyText(why: string, relayed: boolean): string {
  switch (why) {
    case 'yolo_off':
      return relayed ? i18nT('components.approvalReading.why_yolo_off_background') : i18nT('components.approvalReading.why_yolo_off')
    case 'soft_confirm':
      return i18nT('components.approvalReading.why_soft_confirm')
    case 'deny_override':
      return i18nT('components.approvalReading.why_deny_override')
    case 'rule':
      return i18nT('components.approvalReading.why_rule')
    default:
      return i18nT('components.approvalReading.why_unknown')
  }
}

import { i18nT } from '../../i18n/t'
import { fmtList } from '../../i18n/format'
import { showInvisible } from '../../utils/invisibleText'
import { LOSS_ANY_KEYS, LOSS_KEYS, MESSAGE_KEYS } from './keys'
import type { ApprovalReading, ReadingLoss, ReadingMessage } from './types'

/** A word that is one variable, alone or followed by the ``/`` that makes it a folder. */
const VARIABLE = /^"?\$\{?([A-Za-z_]\w*)\}?"?(\/\*?)?$/

/** A sentence never quotes a shell variable's sign; a variable that is the whole
 *  word is named. The folders written out ahead of one stay. */
function plain(item: string, folder = false): string {
  const whole = VARIABLE.exec(item)
  if (whole) {
    return folder || whole[2]
      ? i18nT('components.approvalReading.name_var_folder', { name: whole[1] })
      : i18nT('components.approvalReading.name_var', { name: whole[1] })
  }
  const at = item.search(/[$`]/)
  if (at < 0) return showInvisible(item)
  const written = item.slice(0, at).replace(/^["']/, '')
  return showInvisible(written.slice(0, written.lastIndexOf('/') + 1)) + i18nT('components.approvalReading.value_unknown')
}

/** Starts a name the analyzer could not write out; it is worded here. A command
 *  holding this character gets no reading, so no command text can pose as one. */
const MARK = '\u0001'

function named(item: string, folder = false): string {
  if (!item.startsWith(MARK)) return plain(item, folder)
  const [kind, first = '', ...rest] = item.slice(1).split(' ')
  switch (kind) {
    case 'many':
      return i18nT('components.approvalReading.name_many', { n: first })
    case 'ext':
      return i18nT('components.approvalReading.name_ext', { ext: showInvisible(first) })
    case 'ext_in':
      return i18nT('components.approvalReading.name_ext_in', { ext: showInvisible(first), path: plain(rest.join(' ')) })
    case 'pattern':
      return i18nT('components.approvalReading.name_pattern')
    case 'here':
      return i18nT('components.approvalReading.name_here')
    case 'files':
      return i18nT('components.approvalReading.name_files')
    case 'folders':
      return i18nT('components.approvalReading.name_folders')
    case 'long':
      return i18nT('components.approvalReading.name_long')
    default:
      return i18nT('components.approvalReading.name_unnamed')
  }
}

/** The meaning of a sign, option or value carries what the command gives it, which
 *  is shown as it is. Every argument of a line is a name to say. */
const shown = (k: string, args?: Record<string, string>) =>
  Object.fromEntries(
    Object.entries(args ?? {}).map(([name, value]) => [
      name,
      k.startsWith('g.') || k.startsWith('o.')
        ? showInvisible(value)
        : fmtList(value.split(', ').map(item => named(item, k === 's.delete_inside'))),
    ]),
  )

/** A message in the reader's language. An id this build has no words for reads
 *  as an unrecognised line, never as nothing. */
export function say({ k, a, q }: Pick<ReadingMessage, 'k' | 'a' | 'q'>): string {
  // Several short options written as one word: each is said on its own line.
  // A word of a program this computer has its own version of.
  if (k === 'o.usually') return i18nT('components.approvalReading.o_usually', { meaning: say({ k: a?.of ?? '', a }) })
  // A path names a file of its own, not the computer's version of a program.
  if (k === 'u.local_program' && a?.name?.includes('/')) return i18nT('components.approvalReading.u_program_file', shown(k, a))
  if (k === 'o.cluster') return (a?.keys ?? '').split(' ').map(one => say({ k: one })).join('\n')
  const key = MESSAGE_KEYS[k]
  const title = key ? i18nT(key, shown(k, a)) : i18nT('components.approvalReading.u_line_unknown')
  if (q === 'errors') return i18nT('components.approvalReading.hidden_errors', { title })
  return q ? i18nT('components.approvalReading.hidden_output', { title }) : title
}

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

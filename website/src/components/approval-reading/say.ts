// A reading's sentences. Loaded with the reading view: the key table is large.
import { i18nT } from '../../i18n/t'
import { fmtList } from '../../i18n/format'
import { showInvisible } from '../../utils/invisibleText'
import { MESSAGE_KEYS } from './keys'
import type { ReadingMessage } from './types'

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

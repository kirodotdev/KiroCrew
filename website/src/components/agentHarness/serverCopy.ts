import { fmtList, joinSentences } from '../../i18n/format'
import { i18nT } from '../../i18n/t'

/**
 * Harness help the server sends as finished English sentences (a probe's
 * `install_instructions`, an `auth.sign_in_remedy`), in the dashboard's language.
 *
 * Each entry lists the catalog rows whose English, joined by spaces, is one server
 * message, with its variable parts (a download URL, a file name, a version) as
 * placeholders. A message that matches an entry's English exactly renders those
 * rows' translations with the parts the server sent; any other message renders as
 * served, so a harness this table does not know, or a reworded sentence, keeps its
 * English rather than showing a stale translation. `test_harness_server_copy.py`
 * pins the server's messages against these rows' English.
 */
const SERVER_COPY: readonly { keys: readonly string[]; params: readonly string[] }[] = [
  {
    keys: [
      'components.kiroPrerequisiteGate.server_copy_antigravity_install',
      'components.kiroPrerequisiteGate.server_copy_antigravity_verified',
    ],
    params: ['url', 'server', 'helper', 'versions'],
  },
  {
    keys: [
      'components.kiroPrerequisiteGate.server_copy_antigravity_verified',
      'components.kiroPrerequisiteGate.server_copy_antigravity_install_any_host',
    ],
    params: ['versions', 'version'],
  },
  {
    keys: [
      'components.kiroPrerequisiteGate.server_copy_antigravity_sign_in',
      'components.kiroPrerequisiteGate.server_copy_host_terminal_note',
      'components.kiroPrerequisiteGate.server_copy_antigravity_verified_only',
    ],
    params: ['versions'],
  },
]

/** Marks a placeholder in the English rows; no server sentence holds U+0000. */
const MARK = '\u0000'

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** *text* in the dashboard's language when the catalog knows its English, else *text*. */
export function localizedServerCopy(text: string): string {
  for (const { keys, params } of SERVER_COPY) {
    // The product name is the server's too: an edition renaming the dashboard does not reword it.
    const marks = Object.fromEntries([...params, 'productName'].map((name) => [name, `${MARK}${name}${MARK}`]))
    const english = keys.map((key) => i18nT(key, { lng: 'en', ...marks })).join(' ')
    // A placeholder's first use captures it; a repeat must match the same text.
    const names: string[] = []
    const pattern = escapeRegExp(english).replace(new RegExp(`${MARK}(\\w+)${MARK}`, 'g'), (_, name: string) => {
      const first = names.indexOf(name)
      if (first >= 0) return `(?:\\${first + 1})`
      names.push(name)
      return '(.+?)'
    })
    const match = new RegExp(`^${pattern}$`, 's').exec(text)
    if (!match) continue
    const values: Record<string, string> = Object.fromEntries(names.map((name, i) => [name, match[i + 1]]))
    // The server joins the verified releases with " and ".
    if (values.versions) values.versions = fmtList(values.versions.split(' and '))
    return joinSentences(keys.map((key) => i18nT(key, values)))
  }
  return text
}

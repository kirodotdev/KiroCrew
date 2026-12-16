import { i18nT } from '../../i18n/t'

/**
 * Harness help the server sends as finished English sentences (a probe's
 * `install_instructions`, an `auth.sign_in_remedy`), in the dashboard's language.
 *
 * Each row names a catalog key whose English is the server's sentence with its
 * variable parts (a download URL, a file name, a version) as placeholders. A
 * sentence that matches a row's English exactly renders that row's translation
 * with the parts the server sent; any other sentence renders as served, so a
 * harness this table does not know, or a reworded sentence, keeps its English
 * rather than showing a stale translation. `test_harness_server_copy.py` pins
 * the server's sentences against these rows' English.
 */
const SERVER_COPY: readonly { key: string; params: readonly string[] }[] = [
  {
    key: 'components.kiroPrerequisiteGate.server_copy_antigravity_install',
    params: ['url', 'server', 'helper', 'version'],
  },
  {
    key: 'components.kiroPrerequisiteGate.server_copy_antigravity_install_any_host',
    params: ['versions', 'version'],
  },
  { key: 'components.kiroPrerequisiteGate.server_copy_antigravity_sign_in', params: ['version'] },
]

/** Marks a placeholder in the English template; no server sentence holds U+0000. */
const MARK = '\u0000'

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** *text* in the dashboard's language when the catalog knows its English, else *text*. */
export function localizedServerCopy(text: string): string {
  for (const { key, params } of SERVER_COPY) {
    const marks = Object.fromEntries(params.map((name, i) => [name, `${MARK}${i}${MARK}`]))
    const english = i18nT(key, { lng: 'en', ...marks })
    const order: string[] = []
    const pattern = escapeRegExp(english).replace(new RegExp(`${MARK}(\\d+)${MARK}`, 'g'), (_, i: string) => {
      order.push(params[Number(i)])
      return '(.+?)'
    })
    const match = new RegExp(`^${pattern}$`, 's').exec(text)
    if (!match) continue
    const values: Record<string, string> = {}
    order.forEach((name, i) => {
      values[name] ??= match[i + 1]
    })
    return i18nT(key, values)
  }
  return text
}

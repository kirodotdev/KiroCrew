/**
 * Whether a server's `disabledTools` entries turn a tool off: the rule kiro-cli
 * applies, as the backend keeps it in `tool_is_turned_off`
 * (`src/kiro_crew/connected_computers/mcp_filter.py`). Keep the two in step.
 *
 * - An entry equal to the tool's name turns it off.
 * - An entry with `*` or `?` is also a glob, matched like Python's
 *   `fnmatch.fnmatchcase` (`*`, `?` and `[...]` classes, case-sensitive).
 * - A glob holding `{`, `}` or `\`, whose meaning `fnmatch` does not share,
 *   turns every tool off.
 */

// Regex fragments, written as regex literals (not strings) so the i18n lint
// does not read them as user-visible text.
const ANY_RUN = /[\s\S]*/.source
const ANY_CHAR = /[\s\S]/.source
const NO_CHAR = /(?!)/.source

// One character escaped for use inside a JS regex character class.
const escapeInClass = (c: string) => c.replace(/[\\\]\[^-]/g, '\\$&')

// The body of a `[...]` glob class (between the brackets) as a JS regex, the way
// Python's `fnmatch` reads it: a leading `!` negates, `a-z` is a range, a range
// whose ends are reversed (`z-a`) matches nothing, a `-` at either end is literal.
function classToRegExp(body: string): string {
  const negate = body.startsWith('!')
  const chars = negate ? body.slice(1) : body
  let parts = ''
  let k = 0
  while (k < chars.length) {
    if (k + 2 < chars.length && chars[k + 1] === '-') {
      const [lo, hi] = [chars[k], chars[k + 2]]
      if (lo <= hi) parts += `${escapeInClass(lo)}-${escapeInClass(hi)}`
      k += 3
    } else {
      parts += escapeInClass(chars[k])
      k += 1
    }
  }
  // Nothing left (only reversed ranges): no character, or any one when negated.
  if (parts === '') return negate ? ANY_CHAR : NO_CHAR
  return `[${negate ? '^' : ''}${parts}]`
}

// Python's `fnmatch` translation: `*` any run, `?` one character, `[...]` a
// class, every other character literal. A `[` with no closing `]` is literal.
function globToRegExp(glob: string): RegExp {
  let out = ''
  let i = 0
  while (i < glob.length) {
    const c = glob[i++]
    if (c === '*') out += ANY_RUN
    else if (c === '?') out += ANY_CHAR
    else if (c === '[') {
      // The class ends at the next `]`; a `]` right after `[` or `[!` is part of it.
      let j = i
      if (glob[j] === '!') j++
      if (glob[j] === ']') j++
      while (j < glob.length && glob[j] !== ']') j++
      if (j >= glob.length) {
        out += '\\['
      } else {
        out += classToRegExp(glob.slice(i, j))
        i = j + 1
      }
    } else out += c.replace(/[.*+?^${}()|[\]\\/-]/g, '\\$&')
  }
  return new RegExp(`^${out}$`)
}

/** `entries` is read as saved: an entry that is not a string turns nothing off. */
export function toolIsTurnedOff(tool: string, entries: readonly unknown[]): boolean {
  for (const entry of entries) {
    if (typeof entry !== 'string') continue
    if (entry === tool) return true
    if (entry.includes('*') || entry.includes('?')) {
      if (/[{}\\]/.test(entry) || globToRegExp(entry).test(tool)) return true
    }
  }
  return false
}

/**
 * How many of the server's listed tools are off. `disabledTools` can still name a
 * tool the server no longer lists (it was removed after the user turned it off);
 * such a name is not counted, because there is no tool to show as off. The entry
 * stays in the config on purpose: if the server adds the tool back, it stays off.
 * A `disabledTools` that is not a list of strings (a hand-edited config) counts
 * nothing instead of breaking the row.
 */
export function offToolCount(tools: readonly string[], disabledTools: unknown): number {
  if (!Array.isArray(disabledTools)) return 0
  return tools.filter(t => toolIsTurnedOff(t, disabledTools)).length
}

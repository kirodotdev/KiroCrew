// Python's string rules, for a reader that must answer as the gateway does: JavaScript's
// whitespace, length and case-insensitive matching each differ from them.

/** One character Python's `str.isspace` accepts. JavaScript's `\s` lacks U+001C to U+001F and
 *  U+0085, and adds U+FEFF, which Python does not count. */
const SPACE_RE = /[\t-\r\x1c-\x20\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]/

/** The same characters as the body of a regex class, for a pattern built around them. */
export const GATEWAY_SPACE_CLASS = SPACE_RE.source.slice(1, -1)

/** Whether the one-character string `ch` is whitespace to Python's `str.isspace`. */
export function isGatewaySpace(ch: string): boolean {
  return SPACE_RE.test(ch)
}

/** `s` without leading whitespace, as Python's `str.lstrip()` removes it. */
export function gatewayStripStart(s: string): string {
  let i = 0
  while (i < s.length && isGatewaySpace(s[i])) i++
  return s.slice(i)
}

/** `s` without leading or trailing whitespace, as Python's `str.strip()` removes it. */
export function gatewayStrip(s: string): string {
  const head = gatewayStripStart(s)
  let end = head.length
  while (end > 0 && isGatewaySpace(head[end - 1])) end--
  return head.slice(0, end)
}

/** The length Python's `len` gives `s`: code points, where `s.length` counts UTF-16 units. */
export function codePointLength(s: string): number {
  let n = 0
  for (const _ of s) n++
  return n
}

// The letters `re.IGNORECASE` matches beyond their own two cases. Every other ASCII letter
// matches its two cases only.
const EXTRA_CASES: Readonly<Record<string, string>> = { i: '\u0130\u0131', k: '\u212a', s: '\u017f' }

/** `word` as a regex source that matches it the way Python's `re.IGNORECASE` does. `word` is
 *  ASCII letters and the punctuation `-`, `_` and `:`. */
export function gatewayIgnoreCase(word: string): string {
  let out = ''
  for (const ch of word) {
    const lower = ch.toLowerCase()
    if (lower === ch.toUpperCase()) out += ch
    else out += `[${lower}${lower.toUpperCase()}${EXTRA_CASES[lower] ?? ''}]`
  }
  return out
}

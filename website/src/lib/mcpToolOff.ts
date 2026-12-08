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
 *
 * The glob is matched without a regex: a tool name comes from the MCP server,
 * and a regex built from a glob with several `*` can backtrack for a long time
 * on a long name. The matcher below takes at most (name length × glob length)
 * steps.
 */

// One glob part: `null` is a `*` (any run of characters); a function tests
// one character (given as a code point) for `?`, a `[...]` class or a literal.
type GlobPart = ((cp: number) => boolean) | null

// The body of a `[...]` glob class (between the brackets) as a test, the way
// Python's `fnmatch` reads it: a leading `!` negates, `a-z` is a range, a range
// whose ends are reversed (`z-a`) matches nothing, a `-` at either end is literal.
function classTest(body: string[]): (cp: number) => boolean {
  const negate = body[0] === '!'
  const rest = negate ? body.slice(1) : body
  const chars = rest.map(c => c.codePointAt(0) as number)
  const ranges: Array<[number, number]> = []
  let k = 0
  while (k < chars.length) {
    if (k + 2 < chars.length && rest[k + 1] === '-') {
      // `lo-hi`; a reversed range adds nothing.
      if (chars[k] <= chars[k + 2]) ranges.push([chars[k], chars[k + 2]])
      k += 3
    } else {
      ranges.push([chars[k], chars[k]])
      k += 1
    }
  }
  return cp => ranges.some(([lo, hi]) => lo <= cp && cp <= hi) !== negate
}

// Python's `fnmatch` reading of a glob: `*` any run, `?` one character, `[...]`
// a class, every other character literal. A `[` with no closing `]` is literal.
function parseGlob(glob: string[]): GlobPart[] {
  const parts: GlobPart[] = []
  let i = 0
  while (i < glob.length) {
    const c = glob[i++]
    if (c === '*') {
      // Several `*` in a row mean the same as one.
      if (parts[parts.length - 1] !== null) parts.push(null)
    } else if (c === '?') {
      parts.push(() => true)
    } else if (c === '[') {
      // The class ends at the next `]`; a `]` right after `[` or `[!` is part of it.
      let j = i
      if (glob[j] === '!') j++
      if (glob[j] === ']') j++
      while (j < glob.length && glob[j] !== ']') j++
      if (j >= glob.length) {
        const open = c.codePointAt(0)
        parts.push(cp => cp === open)
      } else {
        parts.push(classTest(glob.slice(i, j)))
        i = j + 1
      }
    } else {
      const literal = c.codePointAt(0)
      parts.push(cp => cp === literal)
    }
  }
  return parts
}

// Whether the whole name matches the glob parts. On a mismatch it goes back
// only to the last `*` seen and lets it take one more character, so it never
// backtracks further than that.
function matchesGlob(name: number[], parts: GlobPart[]): boolean {
  let n = 0
  let p = 0
  let starPart = -1
  let starName = 0
  while (n < name.length) {
    const part = parts[p]
    if (p < parts.length && part === null) {
      // Remember this `*`; first try it as an empty run.
      starPart = p
      starName = n
      p++
    } else if (p < parts.length && part !== null && part(name[n])) {
      n++
      p++
    } else if (starPart >= 0) {
      // Let the last `*` take one more character and try again after it.
      starName++
      n = starName
      p = starPart + 1
    } else {
      return false
    }
  }
  // Only `*` parts may be left once the name is used up.
  while (p < parts.length && parts[p] === null) p++
  return p === parts.length
}

/** `entries` is read as saved: an entry that is not a string turns nothing off. */
export function toolIsTurnedOff(tool: string, entries: readonly unknown[]): boolean {
  for (const entry of entries) {
    if (typeof entry !== 'string') continue
    if (entry === tool) return true
    if (entry.includes('*') || entry.includes('?')) {
      if (/[{}\\]/.test(entry)) return true
      // Read both by code point, as Python does.
      const name = Array.from(tool, c => c.codePointAt(0) as number)
      if (matchesGlob(name, parseGlob(Array.from(entry)))) return true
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

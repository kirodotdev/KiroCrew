/**
 * No "X, so Y" in English error and failure copy.
 *
 * "Gmail did not ask for a sign-in, so nothing was connected." spends the
 * reader's first sentence on a cause and on a result the screen already shows.
 * An error line opens with what the reader does next: "Turn on MCP sign-in by
 * Kiro Crew, then press Connect again."
 *
 * The rule and its examples: website/docs/i18n-catalog.md, "Error lines say what
 * to do". Translations follow English, so the scan reads the English source.
 *
 * shortcut: a string counts as an error by its key name only, so an error under
 * a neutral key is not scanned; name such keys for what they are when you touch
 * them.
 */

import { describe, it, expect } from 'vitest'

import { CATALOGS } from './catalogs'
import BASELINE from './noSoErrorCopy.baseline.json'

// A clause, then ", so" and a result. "so that", "so far" and the like are not it.
const SO_SHAPE = /\S, so (?!(?:that|far|much|many|long)\b)\S/i

// Keys that name an error, a failure or something the reader cannot use.
const ERROR_KEY = /error|fail|unavailable|denied|refus|could_?not|cannot|invalid|timeout|timed_out|expired|blocked|not_found|missing|broken|reject|offline|unreach/i

function strings(node: unknown, path: string, out: Array<[string, string]>): void {
  if (typeof node === 'string') out.push([path, node])
  else if (node && typeof node === 'object') {
    for (const [k, v] of Object.entries(node)) strings(v, path ? `${path}.${k}` : k, out)
  }
}

const en = (CATALOGS as Record<string, { translation: Record<string, unknown> }>).en.translation

function hits(): string[] {
  const all: Array<[string, string]> = []
  strings(en, '', all)
  return all.filter(([k, v]) => ERROR_KEY.test(k) && SO_SHAPE.test(v)).map(([k]) => k)
}

describe('English error copy has no "X, so Y" line', () => {
  it('reads the English catalog', () => {
    const all: Array<[string, string]> = []
    strings(en, '', all)
    expect(all.length).toBeGreaterThan(1000)
  })

  it('adds no new "X, so Y" error string', () => {
    const known = new Set(BASELINE as string[])
    expect(hits().filter((k) => !known.has(k))).toEqual([])
  })

  it('lists only strings that still have the shape: the list only shrinks', () => {
    const found = new Set(hits())
    expect((BASELINE as string[]).filter((k) => !found.has(k))).toEqual([])
  })

  it.each([
    ['Gmail did not ask for a sign-in, so nothing was connected.', true],
    ['No sign-in page opened, so Gmail is not connected.', true],
    ['Turn on MCP sign-in by Kiro Crew, then press Connect again.', false],
    ['So far, nothing needs your attention.', false],
    ['Pick a folder so the agent can read it.', false],
    ['Save the draft, so that others can see it.', false],
    ['Two runs done, so far no errors.', false],
    ['It took an hour, so much of it waiting.', false],
  ])('%j has the shape: %s', (text, expected) => {
    expect(SO_SHAPE.test(text)).toBe(expected)
  })
})

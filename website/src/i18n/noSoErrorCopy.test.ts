/**
 * No "X, so Y" in English UI copy.
 *
 * "Gmail did not ask for a sign-in, so nothing was connected." spends the
 * reader's first sentence on a cause and on a result the screen already shows.
 * A line opens with what the reader does next: "Turn on MCP sign-in by Kiro
 * Crew, then press Connect again."
 *
 * Every English catalog string is scanned, whatever its key is called: a cause,
 * then ", so", "; so" or a dash and "so", and a result; or a sentence that opens
 * with "So". "so" with no punctuation before it ("Update one so they match.") is
 * an action and its reason, and passes.
 *
 * The rule and its examples: website/docs/i18n-catalog.md, "Error lines say what
 * to do". The scan reads the English source; translations follow it.
 */

import { describe, it, expect } from 'vitest'

import { CATALOGS } from './catalogs'
import { mergeCatalogs } from './enCatalog'
import BASELINE from './noSoErrorCopy.baseline.json'

// "so" after a comma, a semicolon or a dash, or opening a sentence. "so far" is a
// time phrase and "so-called" a word of its own; neither is the shape.
const SO_SHAPE = /(?:[,;]|\s[\u2014\u2013-])\s+so\b(?![- ]far\b|-)|(?:^|[.!?:]\s+|\n)so\b(?![- ]far\b|-)/i

function strings(node: unknown, path: string, out: Array<[string, string]>): void {
  if (typeof node === 'string') out.push([path, node])
  else if (node && typeof node === 'object') {
    for (const [k, v] of Object.entries(node)) strings(v, path ? `${path}.${k}` : k, out)
  }
}

const en = (CATALOGS as Record<string, { translation: Record<string, unknown> }>).en.translation

function hits(catalog: Record<string, unknown>): string[] {
  const all: Array<[string, string]> = []
  strings(catalog, '', all)
  return all.filter(([, v]) => SO_SHAPE.test(v)).map(([k]) => k)
}

function unlisted(catalog: Record<string, unknown>): string[] {
  const known = new Set(BASELINE as string[])
  return hits(catalog).filter((k) => !known.has(k))
}

describe('English UI copy has no "X, so Y" line', () => {
  it('reads the English catalog', () => {
    const all: Array<[string, string]> = []
    strings(en, '', all)
    expect(all.length).toBeGreaterThan(1000)
  })

  it('adds no new "X, so Y" string', () => {
    expect(unlisted(en)).toEqual([])
  })

  it('catches a new line whatever its key is called', () => {
    const added = { pages: { example: { install_removed_body: 'The old copy was removed, so it cannot start an agent.' } } }
    const merged = mergeCatalogs(en, added)
    expect(hits(merged).length).toBe(hits(en).length + 1)
    expect(unlisted(merged)).toEqual(['pages.example.install_removed_body'])
  })

  it('keeps the list sorted', () => {
    expect(BASELINE).toEqual([...(BASELINE as string[])].sort())
  })

  it('lists only strings that still have the shape: the list only shrinks', () => {
    const found = new Set(hits(en))
    expect((BASELINE as string[]).filter((k) => !found.has(k))).toEqual([])
  })

  it.each([
    ['Gmail did not ask for a sign-in, so nothing was connected.', true],
    ['No sign-in page opened, so Gmail is not connected.', true],
    ["The command wasn't sent to the new terminal, so that terminal was closed.", true],
    ['Save the draft, so that others can see it.', true],
    ['It took an hour, so much of it waiting.', true],
    ['No monitor is running on this session — so nothing will wake it.', true],
    ['Every extra word tires them more. So an error line is short.', true],
    ['Nothing was saved:\nso try again.', true],
    ['Turn on MCP sign-in by Kiro Crew, then press Connect again.', false],
    ['Update one so they match.', false],
    ['Pick a folder so the agent can read it.', false],
    ['So far, nothing needs your attention.', false],
    ['Two runs done, so far no errors.', false],
    ['Done so far', false],
    ['If so, press Save.', false],
    ['This is a so-called dry run.', false],
  ])('%j has the shape: %s', (text, expected) => {
    expect(SO_SHAPE.test(text)).toBe(expected)
  })
})

/**
 * English error lines open with what to do next, not with an "X, so Y" clause.
 *
 * "Gmail did not ask for a sign-in, so nothing was connected." restates what the
 * screen already shows, and the useful part (what to do) comes second. The line
 * should open with the action: "Turn on MCP sign-in by Kiro Crew, then press
 * Connect again."
 *
 * The rule and its findings: website/docs/i18n-catalog.md, "Error lines open with
 * what to do". The scan reads the English source; translations follow it.
 *
 * The strings that match today are listed in noSoErrorCopy.baseline.json. The
 * list may only shrink: a new match fails, and so does a listed key that no
 * longer matches. Follow-up pull requests rewrite the listed strings.
 */

import { describe, it, expect } from 'vitest'

import { CATALOGS } from './catalogs'
import baseline from './noSoErrorCopy.baseline.json'

// A key that names an error, failure, refusal or unavailable state.
const ERROR_KEY = /error|fail|refus|denied|invalid|unavailable|unreachable|rejected|couldnt|could_not|cannot|cant_/i

// ", so" after a clause in the same sentence. "so that" (purpose) and "so far" are not the shape.
const SO_CLAUSE = /\b[a-z]+\b[^.!?;:]*?, so (?!that\b|far\b)/i

function strings(node: unknown, path: string, out: Array<[string, string]>): void {
  if (typeof node === 'string') out.push([path, node])
  else if (node && typeof node === 'object') {
    for (const [k, v] of Object.entries(node)) strings(v, path ? `${path}.${k}` : k, out)
  }
}

const en = (CATALOGS as Record<string, { translation: Record<string, unknown> }>).en.translation

function matches(): string[] {
  const all: Array<[string, string]> = []
  strings(en, '', all)
  return all.filter(([k, v]) => ERROR_KEY.test(k) && SO_CLAUSE.test(v)).map(([k]) => k)
}

describe('English error lines do not open with "X, so Y"', () => {
  it('reads the English catalog', () => {
    const all: Array<[string, string]> = []
    strings(en, '', all)
    expect(all.length).toBeGreaterThan(1000)
  })

  it('adds no new "X, so Y" error string', () => {
    const listed = new Set(baseline.keys)
    expect(matches().filter(k => !listed.has(k))).toEqual([])
  })

  it('lists only keys that still match (the list only shrinks)', () => {
    const current = new Set(matches())
    expect(baseline.keys.filter(k => !current.has(k))).toEqual([])
  })

  it.each([
    ['Gmail did not ask for a sign-in, so nothing was connected.', true],
    ["Couldn't copy, so select the command and copy it by hand.", true],
    ['This file is not text, so it cannot be added.', true],
    ['Turn on MCP sign-in by Kiro Crew, then press Connect again.', false],
    ['Reload the page so the new version loads.', false],
    ['Save the key first, so that the next run can use it.', false],
    ['Nothing has failed so far.', false],
  ])('matches %j: %s', (text, expected) => {
    expect(SO_CLAUSE.test(text)).toBe(expected)
  })
})

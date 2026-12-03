/**
 * The refused-letter label: a letter's script and code point beside it.
 *
 * A Cyrillic or Greek capital renders exactly like the Latin one a slug rule allows,
 * so the label must tell the three apart, and fall back to a plain "character" for
 * any other script. Asserted against the catalog through `i18nT` rather than as
 * English literals, so a catalog can reword its labels freely.
 */

import { describe, expect, it } from 'vitest'

import '../i18n/all'
import { i18nT } from '../i18n/t'
import { codePointLabel, refusedLetterParams, scriptLabel } from './scriptLabel'

const KEYS = {
  latin: 'lib.scriptLabel.latin',
  greek: 'lib.scriptLabel.greek',
  cyrillic: 'lib.scriptLabel.cyrillic',
  other: 'lib.scriptLabel.other',
} as const

describe('scriptLabel', () => {
  it('names each look-alike script by its own catalog label', () => {
    expect(scriptLabel('A')).toBe(i18nT(KEYS.latin))
    expect(scriptLabel('Α')).toBe(i18nT(KEYS.greek))
    expect(scriptLabel('О')).toBe(i18nT(KEYS.cyrillic))
  })

  it('labels a letter of any other script a plain character', () => {
    expect(scriptLabel('א')).toBe(i18nT(KEYS.other))
    expect(scriptLabel('中')).toBe(i18nT(KEYS.other))
    expect(scriptLabel('7')).toBe(i18nT(KEYS.other))
  })

  it('gives four distinct labels, each a resolved string and not its key', () => {
    const labels = Object.values(KEYS).map(key => i18nT(key))
    expect(new Set(labels).size).toBe(4)
    for (const [index, key] of Object.values(KEYS).entries()) {
      expect(labels[index]).not.toBe(key)
      expect(labels[index].length).toBeGreaterThan(0)
    }
  })
})

describe('codePointLabel', () => {
  it('writes the code point as Unicode does, padded to four digits', () => {
    expect(codePointLabel('О')).toBe('U+041E')
    expect(codePointLabel('A')).toBe('U+0041')
  })

  it('reads a character outside the basic plane whole', () => {
    expect(codePointLabel('\u{1d400}')).toBe('U+1D400')
  })
})

describe('refusedLetterParams', () => {
  it('carries the letter, its script label and its code point', () => {
    expect(refusedLetterParams('О')).toEqual({
      char: 'О',
      script: i18nT(KEYS.cyrillic),
      code: 'U+041E',
    })
  })
})

import { describe, it, expect, onTestFinished, vi } from 'vitest'
import { fuzzyMatch, includesFolded, substringIndices } from './fuzzyMatch'

const NFC_CAFE = 'caf\u00e9'
const NFD_CAFE = 'cafe\u0301'

describe('fuzzyMatch folds what a person cannot tell apart', () => {
  it('matches a composed query against a decomposed title, and the reverse', () => {
    expect(fuzzyMatch(NFC_CAFE, `${NFD_CAFE} notes`)).not.toBeNull()
    expect(fuzzyMatch(NFD_CAFE, `${NFC_CAFE} notes`)).not.toBeNull()
  })

  it('highlights the whole decomposed letter, mark included', () => {
    expect(fuzzyMatch(NFC_CAFE, `${NFD_CAFE} notes`)?.indices).toEqual([0, 1, 2, 3, 4])
  })

  it('matches full-width letters against ASCII, both ways', () => {
    expect(fuzzyMatch('\uff21\uff22\uff23', 'abc docs')).not.toBeNull()
    expect(fuzzyMatch('abc', '\uff21\uff22\uff23 docs')?.indices).toEqual([0, 1, 2])
  })

  it('keeps highlight positions on the original text when lower-casing is longer', () => {
    // "İ".toLowerCase() is two UTF-16 units, so positions in the lower-cased
    // text drift one past the title's own.
    expect(fuzzyMatch('st', '\u0130stanbul trip')?.indices).toEqual([1, 2])
  })
})

describe('fuzzyMatch ignores accents on either side', () => {
  it('finds a composed or decomposed accented title from the bare word', () => {
    expect(fuzzyMatch('cafe', `${NFD_CAFE} notes`)?.indices).toEqual([0, 1, 2, 3, 4])
    expect(fuzzyMatch('cafe', `${NFC_CAFE} notes`)?.indices).toEqual([0, 1, 2, 3])
  })

  it('finds a bare title from the accented word', () => {
    expect(fuzzyMatch(NFC_CAFE, 'cafe notes')?.indices).toEqual([0, 1, 2, 3])
  })

  it('keeps a kana and its voiced form apart', () => {
    expect(fuzzyMatch('\u30ab', '\u30ac')).toBeNull()
  })
})

describe('fuzzyMatch with only accents to match on', () => {
  it('lists nothing for a query that folds to nothing or to a space', () => {
    expect(fuzzyMatch('\u00b4', 'cafe notes')).toBeNull()
    expect(fuzzyMatch('\u0301', 'cafe notes')).toBeNull()
  })

  it('lists nothing for a title that folds to nothing', () => {
    expect(fuzzyMatch('a', '\u0301')).toBeNull()
  })
})

describe('fuzzyMatch composes a character that is written in parts', () => {
  it('matches a half-width kana and its voicing mark as one letter', () => {
    expect(fuzzyMatch('\u30ac', '\uff76\uff9e notes')?.indices).toEqual([0, 1])
  })

  it('matches Hangul jamo as the syllable they spell', () => {
    expect(fuzzyMatch('\uac00', '\u1100\u1161 notes')?.indices).toEqual([0, 1])
  })
})

describe('fuzzyMatch lower-cases the whole title, not each letter alone', () => {
  it('matches a final sigma the way a whole-string lower-case writes it', () => {
    // "ΟΣ".toLowerCase() is "ος": a capital sigma ending a word becomes ς.
    expect(fuzzyMatch('ος', '\u039f\u03a3')?.indices).toEqual([0, 1])
  })
})

describe('substringIndices folds the same way', () => {
  it('finds a composed query in a decomposed snippet', () => {
    expect(substringIndices(NFC_CAFE, `a ${NFD_CAFE} b`)).toEqual([2, 3, 4, 5, 6])
  })

  it('keeps positions on the original text when lower-casing is longer', () => {
    expect(substringIndices('stan', '\u0130stanbul')).toEqual([1, 2, 3, 4])
  })

  it('is empty for a blank query or a missing word', () => {
    expect(substringIndices('  ', 'text')).toEqual([])
    expect(substringIndices('zzz', 'text')).toEqual([])
  })
})

describe('fuzzyMatch in a browser without Intl.Segmenter', () => {
  it('loads and still folds a base letter with its combining mark', async () => {
    const original = Intl.Segmenter
    onTestFinished(() => {
      Intl.Segmenter = original
      vi.resetModules()
    })
    vi.resetModules()
    // @ts-expect-error simulate Firefox before 125
    Intl.Segmenter = undefined
    const bare = await import('./fuzzyMatch')
    expect(bare.fuzzyMatch(NFC_CAFE, `${NFD_CAFE} notes`)?.indices).toEqual([0, 1, 2, 3, 4])
  })
})

describe('includesFolded', () => {
  it('finds a composed word in a decomposed name and the reverse', () => {
    expect(includesFolded(`${NFD_CAFE} notes`, NFC_CAFE)).toBe(true)
    expect(includesFolded(`${NFC_CAFE} notes`, NFD_CAFE)).toBe(true)
  })

  it('ignores case, accents and full-width letters', () => {
    expect(includesFolded('Caf\u00e9 Notes', 'cafe')).toBe(true)
    expect(includesFolded('abc docs', '\uff21\uff22\uff23')).toBe(true)
  })

  it('holds nothing for a query that folds to nothing, and misses an absent word', () => {
    expect(includesFolded('cafe notes', '\u0301')).toBe(false)
    expect(includesFolded('cafe notes', '')).toBe(false)
    expect(includesFolded('cafe notes', 'tea')).toBe(false)
  })
})

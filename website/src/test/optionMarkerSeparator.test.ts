/**
 * How an `[OPTIONS:]` marker's label text splits into choices.
 *
 * `|` separates choices. A marker with no `|` splits at its commas only when every part
 * is a short label that starts with a capital letter (`Merge, Rebase, Hold`); a choice
 * written as a sentence (`Updated it, check the install`) stays one pill.
 */
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, it, expect } from 'vitest'
import { parseOptions } from '../app-sdk/protocol'

describe('shared option-label corpus (parity pin with backend option_labels)', () => {
  // Same fixture asserted by test/test_options_marker_same_line.py on the Python side.
  const corpusPath = path.resolve(__dirname, '../../../test/fixtures/option_label_corpus.json')
  const corpus = JSON.parse(readFileSync(corpusPath, 'utf-8')) as {
    cases: { name: string; labels: string; options: string[] }[]
  }

  it.each(corpus.cases)('$name', ({ labels, options }) => {
    expect(parseOptions(`Pick [OPTIONS: ${labels}]`)).toEqual({ text: 'Pick', options, multi: true })
  })
})

describe('the single-select head follows the same rule', () => {
  it('keeps a sentence-shaped choice whole', () => {
    expect(parseOptions('[OPTION: Yes, reset to main]').options).toEqual(['Yes, reset to main'])
  })

  it('splits short capitalized choices', () => {
    expect(parseOptions('[OPTION: Merge, Rebase]').options).toEqual(['Merge', 'Rebase'])
  })
})

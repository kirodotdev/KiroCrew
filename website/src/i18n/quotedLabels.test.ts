/**
 * A notice that names a control uses that control's own label.
 *
 * Notices such as "Press Try again" name a button, a field or a row by its
 * label. A translator who types the label by hand can write different words
 * than the button shows, and nothing else fails: the reader looks for a
 * button that is not there. Each pair in ./quotedLabels/*.json names a message
 * key and the label key it names; in every locale the message must contain
 * that locale's label value.
 *
 * `exempt` lists the locales that may not quote the label word for word. Today
 * that is hi and bn when the label ends in a formal imperative, which the
 * hiStyle and bnStyle changed-value gates refuse in a new message.
 */

import { describe, it, expect } from 'vitest'

import { CATALOGS } from './catalogs'

type Pair = { message: string; label: string; exempt?: string[] }

const files = import.meta.glob<{ default: Pair[] }>('./quotedLabels/*.json', { eager: true })
const PAIRS: Pair[] = Object.values(files).flatMap((m) => m.default)

const LOCALES = ['en', 'zh-CN', 'ja', 'ko', 'de', 'fr', 'es', 'pt', 'ru', 'it', 'hi', 'bn', 'tr', 'uk']

function lookup(tree: Record<string, unknown>, key: string): string | undefined {
  let node: unknown = tree
  for (const part of key.split('.')) {
    if (!node || typeof node !== 'object') return undefined
    node = (node as Record<string, unknown>)[part]
  }
  return typeof node === 'string' ? node : undefined
}

function norm(text: string): string {
  return text
    .replace(/[\s“”"'‘’«»「」『』„*]+/gu, ' ')
    .trim()
    .toLocaleLowerCase()
}

describe('notices name controls by their own label', () => {
  it('has pairs to check', () => {
    expect(PAIRS.length).toBeGreaterThan(0)
  })

  it('every locale quotes the label value of the control it names', () => {
    const misses: string[] = []
    for (const { message, label, exempt = [] } of PAIRS) {
      for (const loc of LOCALES) {
        if (exempt.includes(loc)) continue
        const tree = CATALOGS[loc]?.translation
        if (!tree) continue
        const text = lookup(tree, message)
        const name = lookup(tree, label)
        if (text === undefined || name === undefined) {
          misses.push(`${loc} ${message}: missing ${text === undefined ? message : label}`)
          continue
        }
        if (!norm(text).includes(norm(name))) misses.push(`${loc} ${message}: does not contain ${label} "${name}"`)
      }
    }
    expect(misses).toEqual([])
  })
})

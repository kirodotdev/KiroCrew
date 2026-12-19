/**
 * The strip shows a number as the file writes it. The shared reader prints a
 * non-string scalar through `String(value)`, which would show `version: 1.0` as
 * `1`, and the raw block is hidden from the body, so nothing else would show it.
 */
import { describe, it, expect } from 'vitest'
import { splitFrontmatter } from '../components/markdown/frontmatter'

describe('frontmatter numbers as written', () => {
  it('shows version-like scalars and list items as the file writes them', () => {
    const raw = ['---', 'version: 1.0', 'next: 1.10', 'mask: 0x1F', 'big: 1e3', 'tags: [1.0, 2.50]', 'name: x', '---', 'Body'].join('\n')
    const r = splitFrontmatter(raw)
    const byKey = Object.fromEntries(r.entries.map((e) => [e.key, e]))
    expect(byKey.version.value).toBe('1.0')
    expect(byKey.next.value).toBe('1.10')
    expect(byKey.mask.value).toBe('0x1F')
    expect(byKey.big.value).toBe('1e3')
    expect(byKey.tags.value).toBe('1.0, 2.50')
    expect(byKey.tags.items!.map((i) => i.text)).toEqual(['1.0', '2.50'])
    expect(byKey.name.value).toBe('x')
  })
})

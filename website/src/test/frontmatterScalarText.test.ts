/**
 * One flattener: a frontmatter value reads exactly as the file writes it, in the
 * skill meta strips (`parseFrontmatter`) and in the file preview strip
 * (`splitFrontmatter`). `1` stays `1`, `1.0` stays `1.0`, and neither becomes
 * the other.
 */
import { describe, it, expect } from 'vitest'
import { parseFrontmatter } from '../components/SkillForm'
import { splitFrontmatter } from '../components/markdown/frontmatter'

// Each case: the YAML value as written, which is also what both surfaces must show.
const SCALARS = [
  '1', '1.0', '1.10', '01', '0x1F', '0o17', '1e3', '-0', '+1', '.5', '1_000',
  '12345678901234567890', '.inf', '-.Inf', '.nan',
  'true', 'True', 'FALSE', 'false',
  '"1.0"', "'1'",
]
// What a quoted string shows: the string, without its quotes.
const shown = (written: string) => written.replace(/^(["'])(.*)\1$/, '$2')

function doc(lines: string[]): string {
  return ['---', ...lines, '---', 'Body'].join('\n')
}

describe('frontmatter scalars read as written', () => {
  it.each(SCALARS)('`v: %s` shows the same text in both strips', (written) => {
    const raw = doc([`v: ${written}`, 'name: x'])
    expect(parseFrontmatter(raw).meta.v).toBe(shown(written))
    const entry = splitFrontmatter(raw).entries.find((e) => e.key === 'v')!
    expect(entry.value).toBe(shown(written))
    expect(entry.value).toBe(parseFrontmatter(raw).meta.v)
  })

  it('shows a non-string key as written in the strip, and keeps the backend key in the reader', () => {
    const raw = doc(['1.0: one', '0x1F: mask', 'name: x'])
    // The reader's fields are looked up by name, never shown, so they follow the
    // backend's `str(key)`: an odd spelling cannot stand in for a real `name`.
    expect(parseFrontmatter(raw).meta).toEqual({ 1: 'one', 31: 'mask', name: 'x' })
    expect(splitFrontmatter(raw).entries.map((e) => [e.key, e.value, e.keySourcepos])).toEqual([
      ['1.0', 'one', '2:1-2:4'],
      ['0x1F', 'mask', '3:1-3:5'],
      ['name', 'x', '4:1-4:5'],
    ])
  })

  it('shows rows in file order, integer-like keys included', () => {
    const raw = doc(['title: T', '10: ten', '2: two', 'name: x'])
    expect(splitFrontmatter(raw).entries.map((e) => e.key)).toEqual(['title', '10', '2', 'name'])
  })

  it('shows a `__proto__` key as a row instead of hiding its line', () => {
    const raw = doc(['title: Notes', '__proto__: important text'])
    const r = splitFrontmatter(raw)
    expect(r.hasFrontmatter).toBe(true)
    expect(r.entries.map((e) => [e.key, e.value])).toEqual([['title', 'Notes'], ['__proto__', 'important text']])
    // The skill meta strips read the same field.
    const meta = parseFrontmatter(raw).meta
    expect(Object.keys(meta)).toEqual(['title', '__proto__'])
    expect(Object.getOwnPropertyDescriptor(meta, '__proto__')?.value).toBe('important text')
  })

  it('keeps a blank line inside a nested block scalar as a row, as the file holds it', () => {
    const raw = doc(['settings:', '  template: |-', '    first', '', '    second', 'name: x'])
    const settings = splitFrontmatter(raw).entries.find((e) => e.key === 'settings')!
    expect(settings.lines!.map((l) => [l.indent, l.text])).toEqual([
      [0, 'template: |-'], [2, 'first'], [0, ''], [2, 'second'],
    ])
    // The blank row is the source line it stands for (line 5 of the file).
    expect(settings.lines![2].sourcepos).toBe('5:1-5:1')
  })

  it('keeps trailing spaces inside a nested block scalar, which are part of its value', () => {
    const raw = doc(['settings:', '  template: |-', '    first  ', '    second', 'name: x'])
    const settings = splitFrontmatter(raw).entries.find((e) => e.key === 'settings')!
    expect(settings.lines![1].text).toBe('first  ')
    expect(parseFrontmatter(raw).meta.settings).toContain('first  \n')
  })

  it('keeps the spaces on a whitespace-only line inside a nested block scalar', () => {
    const raw = doc(['settings:', '  template: |-', '    first', '      ', '    second', 'name: x'])
    const settings = splitFrontmatter(raw).entries.find((e) => e.key === 'settings')!
    // The base indent is 2 (the `template` row); the rest of the line is kept as text.
    expect(settings.lines![2]).toEqual({ text: '    ', indent: 0, sourcepos: '5:3-5:7' })
  })

  it('keeps a tab after the indent inside a nested block scalar as text', () => {
    const raw = doc(['settings:', '  template: |', '    \tcode', 'name: x'])
    const settings = splitFrontmatter(raw).entries.find((e) => e.key === 'settings')!
    expect(settings.lines![1]).toMatchObject({ text: '\tcode', indent: 2 })
  })

  it('reads a keep-chomped last value the same as the shared reader', () => {
    const raw = ['---', 'name: x', 'd: |+', '  a', '', '---', 'Body'].join('\n')
    const strip = splitFrontmatter(raw).entries.find((e) => e.key === 'd')!.value
    expect(strip).toBe(parseFrontmatter(raw).meta.d)
  })

  it('keeps a trailing comment out of the value', () => {
    const raw = doc(['version: 1.0 # bump on release', 'name: x'])
    expect(parseFrontmatter(raw).meta.version).toBe('1.0')
    expect(splitFrontmatter(raw).entries[0].value).toBe('1.0')
  })

  it('shows list items as written and keeps per-item positions', () => {
    const raw = doc(['tags: [1, 1.0, 0x1F, true]', 'name: x'])
    expect(parseFrontmatter(raw).meta.tags).toBe('1, 1.0, 0x1F, true')
    const tags = splitFrontmatter(raw).entries.find((e) => e.key === 'tags')!
    expect(tags.value).toBe('1, 1.0, 0x1F, true')
    expect(tags.items!.map((i) => i.text)).toEqual(['1', '1.0', '0x1F', 'true'])
  })

  it('keeps item positions with a written null item', () => {
    const raw = doc(['owner: beta', 'tags:', '  - alpha', '  - null', '  - beta'])
    const tags = splitFrontmatter(raw).entries.find((e) => e.key === 'tags')!
    expect(parseFrontmatter(raw).meta.tags).toBe('alpha, null, beta')
    expect(tags.value).toBe('alpha, null, beta')
    // `beta` the item is on line 6, not `owner: beta` on line 2.
    expect(tags.items).toEqual([
      { text: 'alpha', sourcepos: '4:5-4:10' },
      { text: 'null', sourcepos: '5:5-5:9' },
      { text: 'beta', sourcepos: '6:5-6:9' },
    ])
  })

  it('leaves the block unsplit when a list holds an empty item the strip would drop', () => {
    const raw = doc(['owner: beta', 'tags:', '  - alpha', '  - null', '  - ', '  - beta'])
    const r = splitFrontmatter(raw)
    expect(r.hasFrontmatter).toBe(false)
    expect(r.body).toBe(raw)
  })

  it('shows a written null as written and a missing value as empty, in both strips', () => {
    const raw = doc(['a: null', 'b: ~', 'c:', 'd: Null # note', 'name: x'])
    const want: Record<string, string> = { a: 'null', b: '~', c: '', d: 'Null' }
    for (const [key, text] of Object.entries(want)) {
      expect(parseFrontmatter(raw).meta[key]).toBe(text)
      expect(splitFrontmatter(raw).entries.find((e) => e.key === key)!.value).toBe(text)
    }
  })

  it('reads `name` from the real `name` line, not from a block-scalar key that shows like it', () => {
    const raw = doc(['name: real', '? |', '  name', ': other'])
    expect(parseFrontmatter(raw).meta.name).toBe('real')
  })

  it.each(['null', '~'])('shows a written `%s` key as written in the strip', (written) => {
    const raw = doc([`${written}: a`, 'name: x'])
    // The reader's fields are only looked up by name, as the backend reads them,
    // and the backend reads no name for a null key.
    expect(Object.keys(parseFrontmatter(raw).meta)).toEqual(['name'])
    expect(splitFrontmatter(raw).entries.map((e) => [e.key, e.value])).toEqual([[written, 'a'], ['name', 'x']])
  })

  it.each([
    ['a complex key', ['? [linux, arm64]', ': Arm build', 'title: Notes']],
    ['two keys read alike', ['"1": a', '1: b']],
    ['two keys that differ only by end spaces', ['"name ": a', 'name: b']],
  ])('leaves the block unsplit for %s, so no line of it is hidden', (_name, lines) => {
    const raw = doc(lines as string[])
    const r = splitFrontmatter(raw)
    expect(r.hasFrontmatter).toBe(false)
    expect(r.body).toBe(raw)
  })
})

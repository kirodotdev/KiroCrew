import { describe, it, expect } from 'vitest'
import { splitFrontmatter } from '../components/markdown/frontmatter'
import { parseFrontmatter } from '../components/SkillForm'

describe('splitFrontmatter', () => {
  it('parses an OKF frontmatter block into ordered entries and keeps the body line-aligned', () => {
    const raw = [
      '---', // line 1
      'okf_version: "0.1"', // line 2
      'title: Quarterly incident retrospective', // line 3
      'tags: [retrospective, reliability]', // line 4
      '---', // line 5
      '# Quarterly incident retrospective', // line 6
      '',
      'Body here.',
    ].join('\n')
    const r = splitFrontmatter(raw)
    expect(r.hasFrontmatter).toBe(true)
    expect(r.entries.map((e) => e.key)).toEqual(['okf_version', 'title', 'tags'])
    expect(r.entries[0]).toEqual({ key: 'okf_version', value: '0.1', keySourcepos: '2:1-2:12', sourcepos: '2:14-2:19' })
    expect(r.entries[2].value).toBe('retrospective, reliability')
    // The raw frontmatter block (the `key: value` lines) is no longer in the body.
    expect(r.body).not.toContain('okf_version:')
    // But the heading keeps its true source line: it is on line 6 of the full
    // document, so it must be on line 6 of the padded body too (lines are
    // 1-based, so index 5 after splitting on '\n'). Without the pad the resolver
    // that indexes the full file would anchor body comments to the wrong line.
    const bodyLines = r.body.split('\n')
    expect(bodyLines[5]).toBe('# Quarterly incident retrospective')
    // The five frontmatter source lines are preserved as blank padding.
    expect(bodyLines.slice(0, 5)).toEqual(['', '', '', '', ''])
  })

  it('returns the raw document unchanged when there is no frontmatter', () => {
    const raw = '# Just a heading\n\nNo frontmatter.'
    const r = splitFrontmatter(raw)
    expect(r.hasFrontmatter).toBe(false)
    expect(r.body).toBe(raw)
    expect(r.entries).toEqual([])
  })

  it('does not treat a lone horizontal rule as frontmatter', () => {
    const raw = '---\n\nnot a closing fence, just a rule above text'
    const r = splitFrontmatter(raw)
    expect(r.hasFrontmatter).toBe(false)
    expect(r.body).toBe(raw)
  })

  it('reads the same block as the shared reader when a closing line starts with --- but holds more', () => {
    // The shared reader's `splitBlock` closes at the first line starting with `---`;
    // the rest of that line, and every later `---` rule, is body text, kept on its own line.
    for (const [raw, rest] of [['---\na: 1\n---frontmatterish\nbody\n\n---\n\nmore', 'frontmatterish\nbody\n\n---\n\nmore'], ['---\na: 1\n-----\nbody', '--\nbody']]) {
      const r = splitFrontmatter(raw)
      expect(r.entries.map((e) => [e.key, e.value])).toEqual([['a', '1']])
      expect(parseFrontmatter(raw).meta).toEqual({ a: '1' })
      expect(r.body).toBe(`\n\n${rest}`)
    }
  })
  it('leaves the document unchanged when a list holds a value the strip cannot show', () => {
    // The shared reader drops non-scalar list items, so stripping would hide
    // `Alice` from both the strip and the body.
    for (const raw of [
      '---\ntitle: Notes\nauthors: [{name: Alice}]\n---\n# Body',
      '---\nauthors:\n  - name: Alice\n---\n# Body',
      '---\nmatrix: [[1, 2]]\n---\n# Body',
      // An explicit empty string: the shared reader drops it, so the strip would show a shorter list.
      '---\nvalues: [alpha, "", beta]\n---\n# Body',
      "---\nvalues:\n  - alpha\n  - ''\n---\n# Body",
    ]) {
      const r = splitFrontmatter(raw)
      expect(r.hasFrontmatter).toBe(false)
      expect(r.body).toBe(raw)
      expect(r.entries).toEqual([])
    }
  })

  it('leaves the document unchanged when a list is empty or holds an item with no display text', () => {
    for (const raw of [
      '---\ntags: []\n---\n# Body',
      '---\ntags:\n  - alpha\n  -\n  - beta\n---\n# Body',
      '---\ntags:\n  - alpha\n  - ""\n  - beta\n---\n# Body',
    ]) {
      const r = splitFrontmatter(raw)
      expect(r.hasFrontmatter).toBe(false)
      expect(r.body).toBe(raw)
      expect(r.entries).toEqual([])
    }
  })

  it('still strips a block whose lists hold only plain values', () => {
    const r = splitFrontmatter('---\ntags: [a, b]\n---\n# Body')
    expect(r.hasFrontmatter).toBe(true)
    expect(r.entries).toEqual([
      { key: 'tags', value: 'a, b', keySourcepos: '2:1-2:5', sourcepos: '2:7-2:13', items: [{ text: 'a', sourcepos: '2:8-2:9' }, { text: 'b', sourcepos: '2:11-2:12' }] },
    ])
  })

  it('tolerates CRLF line endings and trailing spaces on the fences', () => {
    const raw = '--- \r\ntitle: Hello\r\n--- \r\n# Hello\r\n'
    const r = splitFrontmatter(raw)
    expect(r.hasFrontmatter).toBe(true)
    expect(r.entries).toEqual([{ key: 'title', value: 'Hello', keySourcepos: '2:1-2:6', sourcepos: '2:8-2:13' }])
    // `# Hello` is the 4th source line (--- / title / --- / # Hello), so after
    // three blank pad lines it sits on body line 4 (index 3). The body keeps
    // the document's original CRLF endings, so split on '\n' leaves the '\r'.
    expect(r.body.split('\n')[3]).toBe('# Hello\r')
  })

  it('places each value at its own source line, so a value two fields share keeps two positions', () => {
    const r = splitFrontmatter('---\nname: demo\ntitle: demo\nlist:\n  - a\n  - b\nblank:\n---\n# Body')
    expect(r.entries.map((e) => [e.key, e.sourcepos])).toEqual([
      ['name', '2:7-2:11'],
      ['title', '3:8-3:12'],
      ['list', '5:3-7:1'],
      ['blank', undefined],
    ])
  })

  it('pads the body so the body keeps the same line count below the block', () => {
    const raw = '---\na: 1\nb: 2\n---\nline6\nline7\n'
    const r = splitFrontmatter(raw)
    expect(r.hasFrontmatter).toBe(true)
    // Block spans lines 1-4 (--- / a / b / ---); body text starts on line 5.
    const lines = r.body.split('\n')
    expect(lines[4]).toBe('line6')
    expect(lines[5]).toBe('line7')
    expect(lines.slice(0, 4)).toEqual(['', '', '', ''])
  })
})

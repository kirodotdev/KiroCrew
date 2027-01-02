/**
 * Two frontmatter shapes the strip must not misrepresent: a flow map written on
 * its key's line, and a block whose YAML does not parse cleanly (a duplicated
 * key). The strip shows a flow map's own text only, and leaves an unparseable
 * block in the document as the file holds it.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { splitFrontmatter } from '../components/markdown/frontmatter'
import { FrontmatterCard } from '../components/markdown/FrontmatterCard'
import '../i18n/all'

describe('frontmatter flow maps and duplicate keys', () => {
  it('shows a flow map without repeating its key, positioned on the map text', () => {
    const raw = ['---', 'settings: {enabled: true}', 'name: x', '---', 'Body'].join('\n')
    const r = splitFrontmatter(raw)
    expect(r.hasFrontmatter).toBe(true)
    expect(r.entries[0].lines).toEqual([{ text: '{enabled: true}', indent: 0, sourcepos: '2:11-2:26' }])
    render(<FrontmatterCard entries={r.entries} />)
    expect(screen.getByTestId('md-frontmatter').textContent).not.toContain('settings: {')
  })

  it('keeps a multi-line flow map clipped to its own lines', () => {
    const raw = ['---', 'settings: {', '  a: 1', '}', '---', 'Body'].join('\n')
    const r = splitFrontmatter(raw)
    expect(r.entries[0].lines!.map((l) => [l.indent, l.text])).toEqual([[0, '{'], [2, 'a: 1'], [0, '}']])
  })

  it('leaves a block with a duplicated key unsplit so no text is hidden', () => {
    const raw = ['---', 'title: Draft', 'title: Final', '---', 'Body'].join('\n')
    const r = splitFrontmatter(raw)
    expect(r.hasFrontmatter).toBe(false)
    expect(r.body).toBe(raw)
  })
})

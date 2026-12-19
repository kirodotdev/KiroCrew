// A comment on one item of a list value resolves to that item's own source line,
// not to the first line that repeats its text.
import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import { FrontmatterCard } from '../components/markdown/FrontmatterCard'
import { splitFrontmatter } from '../components/markdown/frontmatter'
import { resolveSourcePos } from '../components/markdownPanelSourcePos'

const doc = '---\nowner: beta\ntags:\n  - alpha\n  - beta\n---\n# Heading\n'

function lineOfSelectionIn(container: HTMLElement, text: string) {
  const node = Array.from(container.querySelectorAll('span[data-sourcepos]')).find((s) => s.textContent === text)!.firstChild!
  const range = document.createRange()
  range.setStart(node, 0)
  return resolveSourcePos(range, container, doc)
}

describe('frontmatter list item source positions', () => {
  it('gives each list item its own position and keeps the joined text', () => {
    const entry = splitFrontmatter(doc).entries.find((e) => e.key === 'tags')!
    expect(entry.items?.map((i) => i.text)).toEqual(['alpha', 'beta'])
    expect(entry.value).toBe('alpha, beta')
  })

  it('resolves the second item to line 5, not the owner field on line 2', () => {
    const { container } = render(<FrontmatterCard entries={splitFrontmatter(doc).entries} />)
    expect(lineOfSelectionIn(container, 'beta')?.line).toBe(5)
    expect(lineOfSelectionIn(container, 'alpha')?.line).toBe(4)
  })

  it('omits items for a scalar value', () => {
    expect(splitFrontmatter(doc).entries.find((e) => e.key === 'owner')?.items).toBeUndefined()
  })
})

describe('frontmatter key source positions', () => {
  it('resolves a comment on a key to the key line, not the first line repeating its text', () => {
    const keyDoc = '---\nowner: tags\ntags: x\n---\n# Heading\n'
    const { container } = render(<FrontmatterCard entries={splitFrontmatter(keyDoc).entries} />)
    const dt = Array.from(container.querySelectorAll('dt')).find((d) => d.textContent === 'tags')!
    const range = document.createRange()
    range.setStart(dt.firstChild!, 0)
    expect(resolveSourcePos(range, container as HTMLElement, keyDoc)?.line).toBe(3)
  })
})

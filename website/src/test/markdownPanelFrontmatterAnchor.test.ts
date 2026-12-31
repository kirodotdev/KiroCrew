import { describe, it, expect } from 'vitest'
import { frontmatterLayout } from '../components/markdownPanelFrontmatterAnchor'

describe('frontmatterLayout', () => {
  it.each([
    ['no leading block', '# Title\n\nbody\n', { frontmatterLines: 0, frontmatterChars: 0, fencedLines: 0 }],
    ['a block YAML reads as a map', '---\ntitle: x\n---\n# T\n', { frontmatterLines: 3, frontmatterChars: 8, fencedLines: 3 }],
    // Duplicate key and an unclosed list: YAML rejects them, but they read like frontmatter.
    ['a block YAML rejects whose first line is a key', '---\ntitle: a\ntitle: b\n---\n# T\n', { frontmatterLines: 0, frontmatterChars: 0, fencedLines: 4 }],
    ['an unclosed flow list', '---\ntitle: [x\n---\n# T\n', { frontmatterLines: 0, frontmatterChars: 0, fencedLines: 3 }],
    ['a block YAML rejects whose first key is indented', '---\n  title: [x\n---\n# T\n', { frontmatterLines: 0, frontmatterChars: 0, fencedLines: 3 }],
    ['a block YAML rejects that opens with a YAML comment', '---\n# metadata\ntitle: [x\n---\n# T\n', { frontmatterLines: 0, frontmatterChars: 0, fencedLines: 4 }],
    // Two horizontal rules around prose are body text, as on main.
    ['two rules around prose', '---\n\nSome text.\n\n---\n\nMore.\n', { frontmatterLines: 0, frontmatterChars: 0, fencedLines: 0 }],
    ['two rules around a heading', '---\n\n# foo\n\n---\n\n# foo\n', { frontmatterLines: 0, frontmatterChars: 0, fencedLines: 0 }],
  ])('sizes %s', (_name, content, want) => {
    expect(frontmatterLayout(content as string)).toEqual(want)
  })
})

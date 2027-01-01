// @vitest-environment happy-dom
//
// Regression for the blocking review finding on #22990: the file preview renders
// the frontmatter-stripped body with `sourcePos`, but the inline-comment
// resolver (`resolveSourcePos`) indexes the FULL document. If the body is not
// padded for the stripped block, every `data-sourcepos` line is short by the
// block's height, so a comment on body text anchors to the wrong source line —
// and a heading that repeats the frontmatter `title` resolves INTO the
// frontmatter. This test renders the real MarkdownRenderer over
// `splitFrontmatter(doc).body` and asserts the resolver lands on the true line,
// and pins the pad that keeps the body's lines the file's.
import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { resolveSourcePos } from '../components/markdownPanelSourcePos'
import { splitFrontmatter } from '../components/markdown/frontmatter'

// An OKF-style document whose body heading repeats the frontmatter `title`, the
// exact shape the reviewers called out: without the pad, the heading's selection
// can resolve into the `title:` line of the frontmatter.
const DOC = ['---', 'title: Hello', 'tags: [a, b]', '---', '# Hello', '', 'Body paragraph.'].join('\n')

/** Render a markdown string with source positions and return the element the
 *  preview emits for the first `<h1>`, plus a range over its text. */
function renderAndRangeH1(body: string): { root: HTMLElement; range: Range } {
  const { container } = render(<MarkdownRenderer content={body} sourcePos />)
  const h1 = container.querySelector('h1')
  if (!h1) throw new Error('no h1 rendered')
  const walker = document.createTreeWalker(h1, NodeFilter.SHOW_TEXT)
  const text = walker.nextNode() as Text
  const range = document.createRange()
  range.setStart(text, 0)
  range.setEnd(text, Math.min(1, text.data.length))
  return { root: container as HTMLElement, range }
}

describe('frontmatter preview preserves source-line mapping', () => {
  it('splits the body with a pad that keeps the heading on its true source line', () => {
    const r = splitFrontmatter(DOC)
    expect(r.hasFrontmatter).toBe(true)
    // `# Hello` is line 5 of the full document (1-based). The padded body must
    // keep it on line 5 so a resolver that indexes the full doc is correct.
    expect(r.body.split('\n')[4]).toBe('# Hello')
  })

  it('resolves a body heading to its TRUE source line through the real renderer', () => {
    const r = splitFrontmatter(DOC)
    const { root, range } = renderAndRangeH1(r.body)
    const coords = resolveSourcePos(range, root, DOC)
    // The heading is on line 5 of DOC; the resolver must say line 5, not line 2
    // (the `title: Hello` frontmatter line that repeats the same text).
    expect(coords).toBeDefined()
    expect(coords!.line).toBe(5)
  })
})

import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { QuoteJumpCtx } from '../components/markdown/contexts'

/** Text direction follows each block's own content: Arabic, Hebrew, Persian and Urdu
 *  read right to left, and a mixed message keeps one direction per paragraph. English
 *  keeps its layout: `dir="auto"` reads it left to right, where the start side is the left. */
const TRANSCRIPT_CSS = readFileSync(resolve(__dirname, '../styles/chat-transcript.css'), 'utf8')
const ARABIC = 'مرحبا بالعالم، هذه رسالة قصيرة'
const HEBREW = 'שלום עולם'

describe('chat text direction', () => {
  it('gives an Arabic paragraph dir="auto" and keeps code, and a quoted table\'s scroller, left to right', () => {
    const md = `${ARABIC}\n\n\`\`\`bash\nls -la\n\`\`\`\n\n${HEBREW} and English`
    const { container } = render(<MarkdownRenderer content={md} />)
    const paragraphs = [...container.querySelectorAll('p')]
    expect(paragraphs.length).toBeGreaterThanOrEqual(2)
    for (const p of paragraphs) expect(p).toHaveAttribute('dir', 'auto')
    const block = container.querySelector('.code-block')
    expect(block?.hasAttribute('dir')).toBe(false)
    expect(block!.querySelector('[dir]')).toBeNull()
    // Code, preformatted text, drawings and formulas stay left to right under the renderer's own root, which every view that renders markdown has.
    expect(paragraphs[0].closest('[data-message-body]')).not.toBeNull()
    expect(TRANSCRIPT_CSS).toContain('\n[data-message-body] code,[data-message-body] pre,[data-message-body] svg,[data-message-body] .katex,[data-message-body] .code-block,[data-message-body] .diff-block,[data-message-body] .markdown-table>.overflow-x-auto{direction:ltr;unicode-bidi:isolate}')
    expect(render(<MarkdownRenderer content={`> ${ARABIC}\n>\n> | a | b |\n> | --- | --- |\n> | c | d |`} />).container.querySelector('[data-message-body] blockquote[dir="auto"] .markdown-table>.overflow-x-auto')).not.toBeNull()
  })

  it('gives headings, list items, quotes and table cells their own direction', () => {
    const md = [
      `# ${ARABIC}`,
      '',
      `- ${ARABIC}`,
      `- ${HEBREW}`,
      '',
      `1. ${ARABIC}`,
      '',
      `> ${ARABIC}`,
      '',
      `| ${ARABIC} | b |`,
      '| --- | --- |',
      `| ${HEBREW} | d |`,
    ].join('\n')
    const { container } = render(<MarkdownRenderer content={md} />)
    for (const tag of ['h1', 'li', 'blockquote', 'th', 'td']) {
      const found = [...container.querySelectorAll(tag)]
      expect(found.length, tag).toBeGreaterThan(0)
      for (const el of found) expect(el, tag).toHaveAttribute('dir', 'auto')
    }
    // Columns do not mirror, so a cell keeps its gutter on the table's side whatever direction its text reads.
    for (const cell of container.querySelectorAll('th, td')) {
      expect(cell.className.split(' ').filter(c => /^p[lrse]-/.test(c))).toEqual(['pl-0', expect.stringMatching(/^pr-\[/)])
    }
  })

  // jsdom lays nothing out, so these pin which element carries `dir` (its search must reach
  // the text) and which carries `unicode-bidi: plaintext` (it still picks its own direction).
  const PLAINTEXT = '[unicode-bidi:plaintext]'
  const ownsDir = (el: Element | null) => expect(el).toHaveAttribute('dir', 'auto')
  const followsOwnText = (el: Element) => {
    expect(el.hasAttribute('dir'), el.outerHTML).toBe(false)
    expect(el.className.split(' '), el.outerHTML).toContain(PLAINTEXT)
  }

  it('lets a loose list item read its paragraph, so the marker sits on the text side', () => {
    const { container } = render(<MarkdownRenderer content={`1. ${ARABIC}\n\n2. ${HEBREW}`} />)
    const items = [...container.querySelectorAll('li')]
    expect(items).toHaveLength(2)
    for (const li of items) {
      ownsDir(li)
      followsOwnText(li.querySelector('p')!)
    }
  })

  it('lets a quote read the list item, heading or quote it opens with, and no later one', () => {
    const list = render(<MarkdownRenderer content={`> - ${ARABIC}\n>   - nested English\n> - ${HEBREW}`} />).container
    ownsDir(list.querySelector('blockquote'))
    const [first, nested, second] = [...list.querySelectorAll('li')]
    followsOwnText(first)
    ownsDir(second)
    ownsDir(nested)
    const later = render(<MarkdownRenderer content={`> Note:\n>\n> - ${ARABIC}\n> - ${HEBREW}\n>\n> > ${ARABIC}`} />).container
    for (const el of later.querySelectorAll('li, blockquote')) ownsDir(el)
    const heading = render(<MarkdownRenderer content={`> # ${ARABIC}\n>\n> ${HEBREW}`} />).container
    ownsDir(heading.querySelector('blockquote'))
    followsOwnText(heading.querySelector('blockquote h1')!)
    const nestedQuote = render(<MarkdownRenderer content={`> > 1. ${ARABIC}`} />).container
    const [outer, inner] = [...nestedQuote.querySelectorAll('blockquote')]
    ownsDir(outer)
    expect(inner.hasAttribute('dir')).toBe(false)
    followsOwnText(nestedQuote.querySelector('li')!)
  })

  it('keeps an English paragraph in a right-to-left quote on its own direction', () => {
    const { container } = render(<MarkdownRenderer content={`> ${ARABIC}\n>\n> Hello world.`} />)
    ownsDir(container.querySelector('blockquote'))
    const paragraphs = [...container.querySelectorAll('blockquote p')]
    expect(paragraphs.map(p => p.textContent)).toEqual([ARABIC, 'Hello world.'])
    for (const p of paragraphs) followsOwnText(p)
  })

  it('lets a table cell read a paragraph inside it', () => {
    const { container } = render(<MarkdownRenderer content={`<table><tr><td><p>${ARABIC}</p></td></tr></table>`} />)
    ownsDir(container.querySelector('td'))
    followsOwnText(container.querySelector('td p')!)
  })

  it('keeps a top-level paragraph and heading on their own dir="auto" with no plaintext class', () => {
    const { container } = render(<MarkdownRenderer content={`# ${ARABIC}\n\n${HEBREW}`} />)
    for (const el of container.querySelectorAll('h1, p')) {
      ownsDir(el)
      expect(el.className).not.toContain(PLAINTEXT)
    }
  })

  it('keeps an English message left to right with the same layout it has on main', () => {
    const md = '# Title\n\nHello world.\n\n- one\n- two\n\n> quoted\n\n| a | b |\n| - | - |\n| c | d |'
    const { container } = render(<MarkdownRenderer content={md} />)
    for (const el of container.querySelectorAll('[dir]')) expect(el.getAttribute('dir')).not.toBe('rtl')
    for (const el of container.querySelectorAll('p, li, td, th, h1, blockquote')) {
      expect(el.className.includes('text-right') || el.className.includes('text-end')).toBe(false)
    }
    expect(container.querySelector('p')!.textContent).toBe('Hello world.')
    expect(container.querySelectorAll('li')).toHaveLength(2)
  })

  it('keeps the jump button of a quote on its end side, in the gutter the quote reserves there', () => {
    const { getByTestId } = render(
      <QuoteJumpCtx.Provider value={() => () => {}}>
        <MarkdownRenderer content={`> ${ARABIC}`} />
      </QuoteJumpCtx.Provider>,
    )
    const classes = (id: string) => getByTestId(id).className.split(' ')
    // The gutter (`pe-12`) and the copy button (`end-0`) follow the quote's direction; so does the jump.
    expect(getByTestId('blockquote-jump').closest('blockquote')!.className.split(' ')).toContain('pe-12')
    expect(classes('blockquote-copy')).toContain('end-0')
    expect(classes('blockquote-jump')).toEqual(expect.arrayContaining(['end-6', '[@media(hover:none)]:end-11']))
    expect(classes('blockquote-jump').filter(c => c.includes('right-') || c.includes('left-'))).toEqual([])
  })

  it('keeps the gap of a task checkbox between the box and its text in either direction', () => {
    const { container } = render(<MarkdownRenderer content={`- [ ] ${ARABIC}`} />)
    const item = container.querySelector('li')!
    expect(item.getAttribute('dir')).toBe('auto')
    expect(item.className.split(' ')).toContain('[&_input[type=checkbox]]:me-1.5')
    expect(item.className).not.toContain(':mr-')
  })
})

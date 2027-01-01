import { afterEach, describe, expect, it, vi } from 'vitest'
import type { ReactNode } from 'react'
import { cleanup, fireEvent, render } from '@testing-library/react'
import source from './CardPageText.tsx?raw'
import { CardPageText as Page, checkedLine } from './CardPageText'

const LABELS = { before: 'Now', after: 'After' }
const CardPageText = ({ html, chart }: { html: string; chart?: ReactNode }) => <Page html={html} labels={LABELS} chart={chart} />

// Every construct the shared chat renderer turns into a frame, a script, media or
// a request, plus what the allow-list keeps.
const BODY = [
  '<h2>Plan</h2><p>Use <b>B</b>, <i>soon</i>.<br>Then <code>run()</code>.</p>',
  '<ul><li>one</li></ul><ol><li>two</li></ol><pre>line 1\nline 2</pre>',
  '<p><a href="https://example.com/z">the page</a> <a href="/go/setting/browser.which-browser">Which browser</a> <a href="/etc/hosts">hosts</a></p>',
  '<mcwidget title="Frame"><p>w</p><script>window.__pwned = 1</script></mcwidget>',
  '<pre><code class="language-mermaid">graph TD; A-->B</code></pre>',
  '<img src="https://example.com/x.png" alt="raw"><img src="/tmp/l.png" onerror="window.__pwned = 2">',
  '<video src="/tmp/v.mp4"></video><audio src="https://example.com/a.mp3"></audio>',
  '<picture><source srcset="https://example.com/p.png"></picture>',
  '<iframe src="https://example.com"></iframe><object data="https://example.com/o"></object><embed src="https://example.com/e">',
  '<svg><use href="https://example.com/s.svg#x"></use><rect fill="url(/api/x.svg#a)"></rect></svg>',
  '<p>$$x^2$$ and `/etc/hosts`</p><style>p{background:url(/api/s.png)}</style>',
].join('')

/** An element of *doc* holding *text*, made without parsing markup. */
function el(doc: Document, tag: string, text: string): HTMLElement {
  const node = doc.createElement(tag)
  node.textContent = text
  return node
}

/** Every character of `want`, in order, somewhere in `got`: what was shown may add text, never lose any. */
function isSubsequence(want: string, got: string): boolean {
  let at = 0
  for (const ch of got) if (at < want.length && ch === want[at]) at += 1
  return at === want.length
}

const ALLOWED = new Set(['P', 'BR', 'STRONG', 'EM', 'UL', 'OL', 'LI', 'CODE', 'PRE', 'SPAN', 'DIV'])

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('CardPageText', () => {
  it.each([
    ['<p>Ran at 21:10 on main.</p><p>Checked Dec 3, 22:40.</p>', ['text-text', 'text-muted']],
    ['<p>昨天也没过。</p><p>12 月 3 日 22:40 查的。</p>\n', ['text-text', 'text-muted']],
    ['<p>Both failed yesterday.</p><p>Nothing else changed.</p>', ['text-text', 'text-text']],
    ['<p>One.</p><p>The run that started at 22:40 stopped half-way and left files.</p>', ['text-text', 'text-text']],
  ])('mutes only the line that says when it was checked: %s', (html, want) => {
    const { container } = render(<CardPageText html={html} />)
    expect([...container.querySelectorAll('p')].map(p => p.className.split(' ').at(-1))).toEqual(want)
  })

  it('draws the allow-list, shows everything else as source text, and asks for nothing', () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(() => new Promise<Response>(() => {}))
    const { container } = render(<div data-testid="page"><CardPageText html={BODY} /></div>)
    const page = container.firstElementChild!
    const tags = new Set([...page.querySelectorAll('*')].map(e => e.tagName))
    expect([...tags].filter(t => !ALLOWED.has(t))).toEqual([])
    expect(page.querySelector('strong')?.textContent).toBe('Plan')
    expect(page.querySelector('pre')?.textContent).toBe('line 1\nline 2')
    for (const text of [
      'the page (https://example.com/z)', 'Which browser (/go/setting/browser.which-browser)', 'hosts (/etc/hosts)',
      '<mcwidget title="Frame">', '<script>window.__pwned = 1</script>', 'graph TD', '<img src="https://example.com/x.png"',
      '<video src="/tmp/v.mp4">', '<iframe src="https://example.com">', 'fill="url(/api/x.svg#a)"', '$$x^2$$', '<style>',
    ]) expect(page.textContent).toContain(text)
    // Pointing at or pressing anything asks for nothing either.
    for (const el of page.querySelectorAll('*')) { fireEvent.pointerEnter(el); fireEvent.click(el) }
    expect(fetchSpy).not.toHaveBeenCalled()
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined()
  })

  it('shows a leading style, script or title as source text too, not nothing', () => {
    // A browser's parser moves these into the head; this test DOM does not, so build that document.
    vi.spyOn(DOMParser.prototype, 'parseFromString').mockImplementation(() => {
      const doc = document.implementation.createHTMLDocument('')
      doc.head.replaceChildren(el(doc, 'style', 'p { color: red }'), el(doc, 'script', 'x()'), el(doc, 'title', 'T'))
      doc.body.replaceChildren(el(doc, 'p', 'Evidence'))
      return doc
    })
    const { container } = render(<div><CardPageText html="(parsed above)" /></div>)
    const page = container.firstElementChild!
    for (const text of ['<style>p { color: red }</style>', '<script>x()</script>', '<title>T</title>', 'Evidence']) expect(page.textContent).toContain(text)
    expect(page.querySelector('style, script, title')).toBeNull()
  })

  it('shows an element inside a code block and a comment as source text, not nothing', () => {
    const { container } = render(<div><CardPageText html={'<pre>a <img alt="evidence"> <style>p{}</style> <code>b</code></pre><p>x<!-- note --></p>'} /></div>)
    const page = container.firstElementChild!
    for (const text of ['<img alt="evidence">', '<style>p{}</style>', '<!-- note -->']) expect(page.textContent).toContain(text)
    expect(page.querySelector('pre code')?.textContent).toBe('b')
    expect(page.querySelector('img, style')).toBeNull()
  })

  // Each parent the allow-list draws, and each kind of node it does not.
  const PARENTS = ['p', 'b', 'strong', 'i', 'em', 'ul', 'ol', 'li', 'h2', 'code', 'pre', 'a href="/x"']
  const CHILDREN: ReadonlyArray<[string, string]> = [
    ['element', '<img alt="z">'], ['nested element', '<span>s<img alt="y"></span>'], ['comment', '<!--c-->'],
    ['processing instruction', '<?pi data?>'], ['CDATA', '<![CDATA[d]]>'],
  ]
  for (const parent of PARENTS) for (const [kind, child] of CHILDREN) {
    it(`shows a ${kind} inside <${parent.split(' ')[0]}> as its source`, () => {
      const tag = parent.split(' ')[0]
      const { container } = render(<div><CardPageText html={`<${parent}>t${child}u</${tag}>`} /></div>)
      const page = container.firstElementChild!
      expect(page.textContent).toContain('t')
      expect(page.textContent).toContain('u')
      expect(isSubsequence(child, page.textContent ?? '')).toBe(true)
      expect(page.querySelector('img')).toBeNull()
    })
  }

  it('shows a node the parser hangs on the document or on <html> as its source, in order', () => {
    // A browser's parser puts a leading comment on the document, one after </body> on <html>
    // and one after </html> on the document again; this test DOM does not, so build that.
    vi.spyOn(DOMParser.prototype, 'parseFromString').mockImplementation(() => {
      const doc = document.implementation.createHTMLDocument('')
      doc.insertBefore(doc.createComment(' lead '), doc.documentElement)
      doc.body.replaceChildren(el(doc, 'p', 'Evidence'))
      doc.documentElement.appendChild(doc.createComment(' after body '))
      doc.appendChild(doc.createComment(' after html '))
      return doc
    })
    const { container } = render(<div><CardPageText html="(parsed above)" /></div>)
    expect(container.textContent).toBe('<!-- lead -->Evidence<!-- after body --><!-- after html -->')
  })

  it('shows a leading doctype as its source', () => {
    const { container } = render(<div><CardPageText html="<!DOCTYPE html><p>x</p>" /></div>)
    expect(container.textContent).toContain('<!DOCTYPE html>')
  })

  // Lowercase tags, no character references, no doctype after the start: what the parser
  // keeps as written, so the input minus the allow-listed tags must all be on screen.
  const SAMPLES = [
    BODY,
    '<h1 id="t">Title</h1><p class="lead">Lead <a href="https://example.com">site</a></p><table><tr><td>1</td></tr></table>',
    '<!--top--><div><p>in div</p><br><em>e</em></div><pre>a <b>b</b> <x-tag k="v">x</x-tag></pre><?pi data?>',
    '<ul><li>a<ul><li>b<select><option>o</option></select></li></ul></li></ul><form action="/f"><input value="v"></form>',
  ]
  const ALLOWED_TAG = /<\/?(?:p|br|b|strong|i|em|ul|ol|li|h[1-6]|code|pre|a)(?:\s[^>]*)?>/g
  it.each(SAMPLES.map((body, i) => [i, body]))('loses no character of sample %i but the allow-listed tags', (_i, body) => {
    const { container } = render(<div><CardPageText html={String(body)} /></div>)
    expect(isSubsequence(String(body).replace(ALLOWED_TAG, ''), container.textContent ?? '')).toBe(true)
  })

  it('never reads passed or failed from bold or italic: a list is always a plain list', () => {
    const { container } = render(<div><CardPageText html="<ul><li><strong>License scan</strong>: failed</li><li><em>Unit tests</em> passed</li></ul>" /></div>)
    const list = container.querySelector('ul')!
    expect(list.className).toContain('list-disc')
    expect(list.querySelector('svg, [data-check], [class*="danger"], [class*="ok"]')).toBeNull()
    expect(list.innerHTML).toBe('<li><strong>License scan</strong>: failed</li><li><em>Unit tests</em> passed</li>')
  })

  it.each([
    ['<h4>3 / 14</h4>', true],
    ['<h4>180 → 410 ms</h4>', true],
    ['<h4>1.8 GB</h4>', true],
    ['<h4>What changed</h4>', false],
    ['<h4>12 of the 40 servers were slower</h4>', false],
    ['<h4>有十二台服务器比昨天慢了 3 倍</h4>', false],
    ['<h3>3 / 14</h3>', false],
  ])('draws %s as the big number: %s', (html, big) => {
    const { container } = render(<div><CardPageText html={html} /></div>)
    expect(container.querySelector('[data-number]') !== null).toBe(big)
    expect(container.querySelector('p > strong') !== null).toBe(!big)
  })

  const marked = (c: HTMLElement) => [...c.querySelectorAll('[data-changed]')].map(e => e.textContent)
  it.each([
    ['Buyers can return within 14 days.', 'Buyers can return within 30 days.', ['14', '30']],
    ['买家可以在 14 天内退款。', '买家可以在 30 天内退款。', ['14', '30']],
    ['timeout = 1.5', 'timeout = 1.75', ['1.5', '1.75']],
    ['Send it', 'Send it now', [' now']],
    ['सीमा दस है', 'सीमा बीस है', ['दस', 'बीस']],
  ])('draws a one-line change as before and after: %s', (a, b, diff) => {
    const { container } = render(<div><CardPageText html={`<pre>- ${a}\n+ ${b}</pre>`} /></div>)
    expect(container.textContent).toBe(`Now${a}After${b}`)
    expect(marked(container)).toEqual(diff)
    // A sentence is in the card's own type in every language; only `<code>` asks for code type.
    expect(container.querySelector('.font-mono')).toBeNull()
  })

  it.each(['<pre><code>- limit = 10\n+ limit = 50</code></pre>', '<pre>\n<code>- limit = 10\n+ limit = 50</code>\n</pre>'])('draws a changed line of code in code type: %j', html => {
    const { container } = render(<div><CardPageText html={html} /></div>)
    expect(marked(container)).toEqual(['10', '50'])
    expect(container.querySelectorAll('.font-mono')).toHaveLength(2)
  })

  it.each([
    ['a changed line of code', "<pre><code>- LIKE 'A  B%'\n+ LIKE 'A  C%'</code></pre>", ["LIKE 'A  B%'", "LIKE 'A  C%'"]],
    ['a changed sentence', "<pre>- LIKE 'A  B%'\n+ LIKE 'A  C%'</pre>", ["LIKE 'A  B%'", "LIKE 'A  C%'"]],
    ['a code block', "<pre>LIKE 'A  B%'</pre>", ["LIKE 'A  B%'"]],
    ['code in a sentence', "<p>Run <code>LIKE 'A  B%'</code></p>", ["LIKE 'A  B%'"]],
    ['code in a list', "<ul><li><code>LIKE 'A  B%'</code></li></ul>", ["LIKE 'A  B%'"]],
    ['code in the big number', '<h4><code>1  2</code></h4>', ['1  2']],
    ['source shown as text', "<div><code>LIKE 'A  B%'</code></div>", ["<div><code>LIKE 'A  B%'</code></div>"]],
  ])('keeps the spaces inside code, and wraps a long line: %s', (_, html, texts) => {
    const { container } = render(<div><CardPageText html={html} /></div>)
    expect([...container.querySelectorAll('.whitespace-pre-wrap')].map(e => e.textContent)).toEqual(texts)
  })

  it('reads a page-long run of spaces after a changed line in one pass', () => {
    const { container } = render(<div><CardPageText html={`<pre>- a\n+ b${' '.repeat(120_000)}x</pre>`} /></div>)
    expect(container.querySelector('[data-changed]')).not.toBeNull()
    // A pattern that also skips the space before the end tries it from every start: ten seconds here.
    expect(source).not.toMatch(/\\s[*+]\$/)
  })

  it.each(['- a\n- b\n+ c', '- a', 'x\n+ b', '- a\n+ b\nmore', '- a <b>b</b>\n+ c', '-5\n+5'])('leaves any other code block as it is: %j', text => {
    const { container } = render(<div><CardPageText html={`<pre>${text}</pre>`} /></div>)
    expect(container.querySelector('pre')?.textContent).toBe(text.replace(/<\/?b>/g, ''))
  })

  it('stands the picture under an opening big number and its caption, else first', () => {
    const order = (html: string) => {
      const { container } = render(<div><CardPageText html={html} chart={<i key="c">PIC</i>} /></div>)
      return container.textContent
    }
    expect(order('<h4>1.8 GB</h4><p>cap</p><p>rest</p>')).toBe('1.8 GBcapPICrest')
    // Written one tag to a line, as a person or a model does: the new lines change nothing.
    expect(order('<h4>1.8 GB</h4>\n<p>cap</p>\n<p>rest</p>')).toBe('1.8 GB\ncapPIC\nrest')
    expect(order('<h4>1.8 GB</h4>\n<ul><li>x</li></ul>')).toBe('1.8 GBPIC\nx')
    expect(order('<h4>1.8 GB</h4>words<p>rest</p>')).toBe('1.8 GBPICwordsrest')
    expect(order('<h4>1.8 GB</h4><ul><li>x</li></ul>')).toBe('1.8 GBPICx')
    expect(order('<h4>Plan</h4><p>rest</p>')).toBe('PICPlanrest')
    expect(order('')).toBe('PIC')
  })

  it('keeps the numbers a list was written with', () => {
    const { container } = render(<CardPageText html={'<ol start="4"><li>four</li><li value="9">nine</li></ol><ol reversed type="a"><li>b</li><li>a</li></ol><ol start="x"><li>one</li></ol><ol start="1000000000"><li value="2147483647">most</li></ol><ol start="2147483648"><li>too many</li></ol>'} />)
    const [from4, back, plain, long, tooLong] = [...container.querySelectorAll('ol')]
    expect(long).toHaveAttribute('start', '1000000000')
    expect(long.firstElementChild).toHaveAttribute('value', '2147483647')
    expect(tooLong).not.toHaveAttribute('start')
    expect(from4).toHaveAttribute('start', '4')
    expect(from4.lastElementChild).toHaveAttribute('value', '9')
    expect(back).toHaveAttribute('reversed')
    expect(back.style.listStyleType).toBe('lower-alpha')
    expect(plain).not.toHaveAttribute('start')
  })

  it('leaves a link in the page, where its address can be read, though it names a time', () => {
    expect(checkedLine('<p>Up a third.</p><p>Checked 14:00.</p>', false)).toBe('Checked 14:00')
    expect(checkedLine('<p>Up a third.</p><p><a href="https://example.com/r">Report at 14:00</a></p>', false)).toBeUndefined()
  })

  it('imports nothing but React: no renderer, highlighter, KaTeX, diagram or media code', () => {
    const imports = [...source.matchAll(/from\s+'([^']+)'|import\(\s*'([^']+)'/g)].map(m => m[1] ?? m[2])
    expect(imports).toEqual(['react'])
  })
})

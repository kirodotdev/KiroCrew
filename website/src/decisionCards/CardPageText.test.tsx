import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render } from '@testing-library/react'
import source from './CardPageText.tsx?raw'
import { CardPageText } from './CardPageText'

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

const ALLOWED = new Set(['P', 'BR', 'STRONG', 'EM', 'UL', 'OL', 'LI', 'CODE', 'PRE', 'SPAN'])

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('CardPageText', () => {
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

  it('imports nothing but React: no renderer, highlighter, KaTeX, diagram or media code', () => {
    const imports = [...source.matchAll(/from\s+'([^']+)'|import\(\s*'([^']+)'/g)].map(m => m[1] ?? m[2])
    expect(imports).toEqual(['react'])
  })
})

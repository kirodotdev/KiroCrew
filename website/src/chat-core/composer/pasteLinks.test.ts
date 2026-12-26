import type { Nodes as MdastNodes, Root as MdastRoot } from 'mdast'
import remarkMath from 'remark-math'
import remarkParse from 'remark-parse'
import { unified } from 'unified'
import { describe, it, expect } from 'vitest'
import { REMARK_BASE_PLUGINS } from '../../components/markdown/remarkBase'
import { ALLOWED_TAGS, VERBATIM_CONTENT_TAGS } from '../../components/markdown/sanitize'
import { remarkLatexDelimiters } from '../../utils/remarkLatexDelimiters'
import { keepPastedLinks, keepPastedLinksInDraft } from './pasteLinks'

// The transcript's parser, as pasteLinkContext builds it.
const parser = unified()
  .use(remarkParse)
  .use(REMARK_BASE_PLUGINS)
  .use([
    [remarkMath, { singleDollarTextMath: false }],
    [remarkLatexDelimiters, { verbatimTag: (tag: string) => VERBATIM_CONTENT_TAGS.has(tag) || !ALLOWED_TAGS.has(tag) }],
  ])
  .freeze()

function linkHrefs(markdown: string): string[] {
  const root = parser.runSync(parser.parse(markdown), markdown) as MdastRoot
  const hrefs: string[] = []
  const stack: MdastNodes[] = [root]
  while (stack.length > 0) {
    const node = stack.pop() as MdastNodes
    if (node.type === 'link') hrefs.push(node.url)
    if ('children' in node) stack.push(...(node.children as MdastNodes[]))
  }
  return hrefs
}

describe('keepPastedLinks', () => {
  it('writes an Outlook-style link as a markdown link and keeps the rest of the text', () => {
    const html = '<html><body><div class="WordSection1"><p class="MsoNormal">Please read the '
      + '<a href="https://w.example.com/runbook">runbook</a> before <b>Friday</b>.<o:p></o:p></p></div></body></html>'
    const plain = 'Please read the runbook before Friday.\r\n'
    expect(keepPastedLinks(plain, html)).toBe('Please read the [runbook](https://w.example.com/runbook) before Friday.\r\n')
  })

  it('writes Gmail-style links across several lines', () => {
    const html = '<div dir="ltr">Hi,<div><br></div><div>See <a href="https://docs.example.com/a" target="_blank">the doc</a>'
      + ' and <a href="https://tickets.example.com/T-1">T-1</a>.</div></div>'
    const plain = 'Hi,\n\nSee the doc and T-1.'
    expect(keepPastedLinks(plain, html)).toBe('Hi,\n\nSee [the doc](https://docs.example.com/a) and [T-1](https://tickets.example.com/T-1).')
  })

  it('leaves a link whose text already is its URL', () => {
    const html = '<p>Go to <a href="https://example.com/">https://example.com</a> or <a href="http://www.example.org">www.example.org</a></p>'
    const plain = 'Go to https://example.com or www.example.org'
    expect(keepPastedLinks(plain, html)).toBe(plain)
  })

  it('writes a mailto link, and leaves one whose text is the address', () => {
    const html = '<p><a href="mailto:ops@example.com">the ops team</a>, <a href="mailto:a@example.com">a@example.com</a></p>'
    const plain = 'the ops team, a@example.com'
    expect(keepPastedLinks(plain, html)).toBe('[the ops team](mailto:ops@example.com), a@example.com')
  })

  it('writes a mailto link whose text is the address when it carries a subject', () => {
    const html = '<p><a href="mailto:a@example.com?subject=Hi">a@example.com</a></p>'
    expect(keepPastedLinks('a@example.com', html)).toBe('[a@example.com](mailto:a@example.com?subject=Hi)')
  })

  it('writes a mailto link with a subject over an address the draft parser reads as a bare autolink', () => {
    const html = '<p>Mail <a href="mailto:ops@example.com?subject=Incident">ops@example.com</a> now</p>'
    const plain = 'Mail ops@example.com now'
    const linked = 'Mail [ops@example.com](mailto:ops@example.com?subject=Incident) now'
    expect(keepPastedLinksInDraft(plain, html, '')).toBe(linked)
    expect(keepPastedLinksInDraft(plain, html, 'Hi, ', ' please')).toBe(linked)
  })

  it('never writes a link inside an explicit markdown link or angle autolink in the draft', () => {
    const html = '<p><a href="mailto:ops@example.com?subject=Incident">ops@example.com</a></p>'
    const plain = 'ops@example.com'
    expect(keepPastedLinksInDraft(plain, html, 'See [', '](https://example.com/a)')).toBe(plain)
    expect(keepPastedLinksInDraft(plain, html, 'Mail <', '>')).toBe(plain)
    expect(keepPastedLinksInDraft(plain, html, '[See ', '](https://example.com/a)')).toBe(plain)
  })

  it.each([
    ['javascript:alert(1)'],
    ['data:text/html,hi'],
    ['file:///etc/passwd'],
    ['/relative/path'],
    ['#section'],
  ])('ignores a %s link', (href) => {
    const html = `<p>Click <a href="${href}">here</a></p>`
    expect(keepPastedLinks('Click here', html)).toBe('Click here')
  })

  it('keeps an Outlook Safe Link as it is', () => {
    const url = 'https://nam02.safelinks.protection.outlook.com/?url=https%3A%2F%2Fexample.com&data=05'
    const html = `<p>See <a href="${url.replace(/&/g, '&amp;')}">this</a></p>`
    expect(keepPastedLinks('See this', html)).toBe(`See [this](${url})`)
  })

  it('links the occurrence of a repeated phrase that the HTML links', () => {
    const html = '<p>Click here to read. Then click <a href="https://example.com/x">here</a> to apply.</p>'
    const plain = 'Click here to read. Then click here to apply.'
    expect(keepPastedLinks(plain, html)).toBe('Click here to read. Then click [here](https://example.com/x) to apply.')
  })

  it('links each repeated link to its own occurrence', () => {
    const html = '<p><a href="https://a.example.com">docs</a> and <a href="https://b.example.com">docs</a></p>'
    expect(keepPastedLinks('docs and docs', html)).toBe('[docs](https://a.example.com/) and [docs](https://b.example.com/)')
  })

  it('skips a link whose text is not in the plain copy, and keeps matching later links', () => {
    const html = '<p><a href="https://a.example.com">Missing</a> then <a href="https://b.example.com">found</a></p>'
    expect(keepPastedLinks('then found', html)).toBe('then [found](https://b.example.com/)')
  })

  it('matches link text across nbsp and line-break differences', () => {
    const html = '<p>Read the <a href="https://example.com/g">setup&nbsp;guide\n  for   teams</a> today</p>'
    const plain = 'Read the setup\u00a0guide\nfor teams today'
    expect(keepPastedLinks(plain, html)).toBe('Read the [setup guide for teams](https://example.com/g) today')
  })

  it('escapes brackets in the text and spaces and parentheses in the URL', () => {
    const html = '<p><a href="https://example.com/a b_(c)">[draft] plan</a></p>'
    expect(keepPastedLinks('[draft] plan', html)).toBe('[\\[draft\\] plan](https://example.com/a%20b_\\(c\\))')
  })

  it.each([
    ['an Angular outlet path', 'https://example.org/team/33(aux:chat)', '[Open chat](https://example.org/team/33\\(aux:chat\\))'],
    ['an unbalanced parenthesis', 'https://example.org/wiki/Foo_(bar', '[Open chat](https://example.org/wiki/Foo_\\(bar)'],
    ['a URL ending in a parenthesis', 'https://example.org/wiki/Mercury_(planet)', '[Open chat](https://example.org/wiki/Mercury_\\(planet\\))'],
    ['a backslash in the query', 'https://example.org/find?path=a\\b', '[Open chat](https://example.org/find?path=a\\\\b)'],
  ])('escapes the URL of %s so the transcript opens the URL itself', (_name, url, expected) => {
    const html = `<p><a href="${url}">Open chat</a></p>`
    const written = keepPastedLinksInDraft('Open chat', html, 'See ')
    expect(written).toBe(expected)
    expect(linkHrefs(`See ${written}`)).toEqual([url])
  })

  it('does not repeat a URL the plain copy already prints after the text', () => {
    const html = '<p>See <a href="https://example.com/x">the page</a></p>'
    const plain = 'See the page <https://example.com/x>'
    expect(keepPastedLinks(plain, html)).toBe(plain)
  })

  it('leaves a markdown link the plain copy already carries', () => {
    const html = '<p>See <a href="https://example.com">site</a> now</p>'
    const plain = 'See [site](https://example.com) now'
    expect(keepPastedLinks(plain, html)).toBe(plain)
  })

  it('leaves angle-destination and reference markdown links unchanged', () => {
    const html = '<p>See <a href="https://example.com/manual">runbook</a>, '
      + '<a href="https://example.com/docs">setup guide</a>, and '
      + '<a href="https://example.com/release">release notes</a>.</p>'
    const plain = 'See [runbook](<https://example.com/manual>), [setup guide][1], and [release notes][].'
      + '\n\n[1]: https://example.com/docs\n[Release Notes]: https://example.com/release'
    expect(keepPastedLinks(plain, html)).toBe(plain)
  })

  it('leaves copy-as-rich-text markdown with closing inline markers unchanged', () => {
    const html = '<p>See <a href="https://example.com/guide">docs</a> now</p>'
    const plain = 'See [**docs**](https://example.com/guide) now'
    expect(keepPastedLinks(plain, html)).toBe(plain)
  })

  it('finds link text that a <br> splits across lines', () => {
    const html = '<p><a href="https://example.com/setup">setup<br>guide</a></p>'
    expect(keepPastedLinks('setup\nguide', html)).toBe('[setup guide](https://example.com/setup)')
  })

  it('finds link text across a block boundary inside an anchor', () => {
    const html = '<p><a href="https://example.com/setup"><span>Setup</span><div>guide</div></a></p>'
    expect(keepPastedLinks('Setup\nguide', html)).toBe('[Setup guide](https://example.com/setup)')
  })

  it('counts a phrase split across paragraphs as an earlier occurrence', () => {
    const html = '<p>Please read</p><p>more later. <a href="https://example.com/m">read more</a></p>'
    const plain = 'Please read\n\nmore later. read more'
    expect(keepPastedLinks(plain, html)).toBe('Please read\n\nmore later. [read more](https://example.com/m)')
  })

  it('does not repeat a URL the plain copy prints after a long run of whitespace', () => {
    const html = '<p>See <a href="https://example.com/x">the page</a></p>'
    const plain = 'See the page\n        <https://example.com/x>'
    expect(keepPastedLinks(plain, html)).toBe(plain)
  })

  it('drops tabs and newlines from the URL and encodes other controls, so the target stays one link', () => {
    const html = '<p><a href="https://example.com/a\n# b\tc\u0001d\u3000e">doc</a></p>'
    expect(keepPastedLinks('doc', html)).toBe('[doc](https://example.com/a#%20bc%01d%E3%80%80e)')
  })

  it('leaves text plain when the HTML holds a link with that text the plain copy hides', () => {
    const html = '<div style="display:none"><a href="https://example.com/hidden">docs</a></div>'
      + '<p>Read the <a href="https://example.com/real">docs</a>.</p>'
    expect(keepPastedLinks('Read the docs.', html)).toBe('Read the docs.')
  })

  it('writes a link whose text names another scheme or case of its URL', () => {
    const html = '<p><a href="https://example.com/Runbook">http://example.com/runbook</a></p>'
    expect(keepPastedLinks('http://example.com/runbook', html))
      .toBe('[http://example.com/runbook](https://example.com/Runbook)')
  })

  it('writes a link whose text is its URL with the host in another case', () => {
    const html = '<p><a href="https://example.com/Docs">Example.COM/Docs</a></p>'
    expect(keepPastedLinks('Example.COM/Docs', html)).toBe('[Example.COM/Docs](https://example.com/Docs)')
  })

  it('keeps a final slash inside a query as part of the URL', () => {
    const html = '<p><a href="https://example.com/search?prefix=team/">example.com/search?prefix=team</a></p>'
    expect(keepPastedLinks('example.com/search?prefix=team', html))
      .toBe('[example.com/search?prefix=team](https://example.com/search?prefix=team/)')
  })

  it('leaves a link text too long to search for as plain text', () => {
    const label = 'word '.repeat(500) + 'end'
    const html = `<p><a href="https://example.com/long">${label}</a></p>`
    expect(keepPastedLinks(label, html)).toBe(label)
  })

  it('keeps the plain text of a paste with too many links to search', () => {
    const words = Array.from({ length: 5000 }, (_, i) => `w${i}`)
    const html = `<p>${words.map((w) => `<a href="https://example.com/${w}">${w}</a>`).join(' ')}${' x'.repeat(5000)}</p>`
    const plain = `${words.join(' ')}${' x'.repeat(5000)}`
    expect(keepPastedLinks(plain, html)).toBe(plain)
  })

  it('keeps the plain text inside inline HTML code', () => {
    const html = '<p>pip install <a href="https://pypi.org/project/requests">requests</a></p>'
    const plain = 'pip install requests'
    expect(keepPastedLinksInDraft(plain, html, 'Run <code>npm install ', '</code>')).toBe(plain)
    expect(keepPastedLinksInDraft(plain, html, 'Press <kbd>', '</kbd>')).toBe(plain)
  })

  it('keeps the plain text when a later pasted paragraph holds inline HTML', () => {
    const html = '<p>Intro <a href="https://a.example.com">docs</a></p>'
      + '<p>Run <code>npm install <a href="https://pypi.org/project/requests">requests</a></code></p>'
    const plain = 'Intro docs\n\nRun <code>npm install requests</code>'
    expect(keepPastedLinksInDraft(plain, html, '')).toBe(plain)
    expect(keepPastedLinksInDraft(plain, html, 'Note:\n\n', '\n\nThanks')).toBe(plain)
  })

  it('keeps the plain text after a shell command draft or inside an open code fence', () => {
    const html = '<p>pip install <a href="https://pypi.org/project/requests">requests</a></p>'
    const plain = 'pip install requests'
    expect(keepPastedLinksInDraft(plain, html, '! ')).toBe(plain)
    expect(keepPastedLinksInDraft(plain, html, 'Run this:\n```bash\n')).toBe(plain)
    expect(keepPastedLinksInDraft(plain, html, 'Run `')).toBe(plain)
    expect(keepPastedLinksInDraft(plain, html, 'Run ``a ` ')).toBe(plain)
    expect(keepPastedLinksInDraft(plain, html, 'Run ``a ')).toBe(plain)
    expect(keepPastedLinksInDraft(plain, html, 'Run `POST\n')).toBe(plain)
    expect(keepPastedLinksInDraft(plain, html, 'Code:\n\n    ')).toBe(plain)
    const linked = 'pip install [requests](https://pypi.org/project/requests)'
    expect(keepPastedLinksInDraft(plain, html, 'Run this: ')).toBe(linked)
    expect(keepPastedLinksInDraft(plain, html, 'Run `x` then ')).toBe(linked)
    expect(keepPastedLinksInDraft(plain, html, 'Run ``a`b`` ')).toBe(linked)
    expect(keepPastedLinksInDraft(plain, html, 'A `stray\n\nNew paragraph: ')).toBe(linked)
    expect(keepPastedLinksInDraft(plain, html, 'A \\` is a backtick; ')).toBe(linked)
  })

  it('keeps a rich link plain in an indented blockquote line', () => {
    const html = '<p><a href="https://example.com/command">echo docs</a></p>'
    const plain = 'echo docs'
    expect(keepPastedLinksInDraft(plain, html, '>     ')).toBe(plain)
  })

  it('rewrites after an inline span or fenced block closes before the caret', () => {
    const html = '<p>Read <a href="https://example.com/guide">the guide</a></p>'
    const plain = 'Read the guide'
    const linked = 'Read [the guide](https://example.com/guide)'
    expect(keepPastedLinksInDraft(plain, html, 'Use `C:\\` and see ')).toBe(linked)
    expect(keepPastedLinksInDraft(plain, html, '```\n`unclosed inside the fence\n```\nProse ')).toBe(linked)
    // A fence delimiter ends the paragraph, so a stray backtick or bracket
    // inside a closed ~~~ fence does not reach the prose after it.
    expect(keepPastedLinksInDraft(plain, html, '~~~\n`unclosed inside the fence\n~~~\nProse ')).toBe(linked)
    expect(keepPastedLinksInDraft(plain, html, '~~~\nitems[0\n~~~\nProse ')).toBe(linked)
  })

  it('starts the paragraph at a line of another blockquote depth', () => {
    const html = '<p><a href="https://pypi.org/project/requests">requests</a></p>'
    expect(keepPastedLinksInDraft('requests', html, 'Run this:\n>     pip install ')).toBe('requests')
  })

  it('escapes a | in the URL so a table cell keeps the link', () => {
    const html = '<p><a href="https://example.com/oncall?teams=ops|support">rota</a></p>'
    expect(keepPastedLinks('rota', html)).toBe('[rota](https://example.com/oncall?teams=ops\\|support)')
  })

  it('keeps a paste plain when it starts an empty terminal draft', () => {
    const html = '<p>! echo <a href="https://example.com/latest">latest</a></p>'
    const plain = '! echo latest'
    expect(keepPastedLinksInDraft(plain, html, '')).toBe(plain)
  })

  it('writes the URL the browser opens, so a backslash cannot move the host', () => {
    const html = '<p><a href="https://trusted.example\\@evil.example/">account</a></p>'
    expect(keepPastedLinks('account', html)).toBe('[account](https://trusted.example/@evil.example/)')
  })

  it('links the occurrence the HTML links when matches overlap', () => {
    const html = '<p>ban<a href="https://example.com/x">ana</a></p>'
    expect(keepPastedLinks('banana', html)).toBe('ban[ana](https://example.com/x)')
  })

  it('writes a mailto link whose text differs from the address only in the case of its user part', () => {
    const html = '<p><a href="mailto:a@example.com">A@Example.com</a></p>'
    expect(keepPastedLinks('A@Example.com', html)).toBe('[A@Example.com](mailto:a@example.com)')
  })

  it('places long link texts that a long repeated text nearly matches', () => {
    const filler = ' a'.repeat(100_000)
    const labels = Array.from({ length: 100 }, (_, i) => `${'a '.repeat(998)}t${i}`)
    const html = `<p>${filler}${labels.map((l, i) => ` <a href="https://example.com/${i}">${l}</a>`).join('')}</p>`
    const plain = `${filler}${labels.map((l) => ` ${l}`).join('')}`
    const linked = `${filler}${labels.map((l, i) => ` [${l}](https://example.com/${i})`).join('')}`
    expect(keepPastedLinks(plain, html)).toBe(linked)
  })

  it('leaves a link plain after an exclamation mark or a backslash', () => {
    const html = '<p>Done!<a href="https://example.com/a">here</a> and C:\\<a href="https://example.com/b">dir</a></p>'
    expect(keepPastedLinks('Done!here and C:\\dir', html)).toBe('Done!here and C:\\dir')
  })

  it('writes the link when the plain copy prints a longer URL after the text', () => {
    const html = '<p><a href="https://example.com/">site</a></p>'
    expect(keepPastedLinks('site <https://example.com/x>', html)).toBe('[site](https://example.com/) <https://example.com/x>')
  })

  it('leaves a link whose text is its URL with a non-ASCII host', () => {
    const html = '<p><a href="https://bücher.de/über">https://bücher.de/über</a></p>'
    expect(keepPastedLinks('https://bücher.de/über', html)).toBe('https://bücher.de/über')
  })

  it('writes a Unicode URL whose href is its encoded form', () => {
    const html = '<p><a href="https://xn--bcher-kva.de/%C3%BCber">https://bücher.de/über</a></p>'
    expect(keepPastedLinks('https://bücher.de/über', html))
      .toBe('[https://bücher.de/über](https://xn--bcher-kva.de/%C3%BCber)')
  })

  it('writes the link when the plain copy prints the URL bare, before a full stop', () => {
    const html = '<p>See <a href="https://example.com/x">me</a> https://example.com/x.</p>'
    expect(keepPastedLinks('See me https://example.com/x.', html))
      .toBe('See [me](https://example.com/x) https://example.com/x.')
  })

  it('writes the link when the plain copy prints the URL bare inside parentheses', () => {
    const html = '<p>(<a href="https://example.com/a">see</a> https://example.com/a.)</p>'
    expect(keepPastedLinks('(see https://example.com/a.)', html))
      .toBe('([see](https://example.com/a) https://example.com/a.)')
  })

  it('does not repeat a URL the plain copy prints in parentheses', () => {
    const html = '<p>See <a href="https://example.com/x">the page</a></p>'
    expect(keepPastedLinks('See the page (https://example.com/x)', html)).toBe('See the page (https://example.com/x)')
  })

  it('writes the link when the printed URL is a prefix of a longer one in parentheses', () => {
    const html = '<p><a href="https://example.com/">site</a></p>'
    expect(keepPastedLinks('site (https://example.com/x)', html)).toBe('[site](https://example.com/) (https://example.com/x)')
  })

  it('leaves a titled markdown link in the plain copy unchanged', () => {
    const html = '<p><a href="https://example.com/x" title="Setup">Runbook</a></p>'
    const plain = '[Runbook](https://example.com/x "Setup")'
    expect(keepPastedLinks(plain, html)).toBe(plain)
  })

  it('escapes an & that starts a character reference so markdown keeps it', () => {
    const html = '<p><a href="https://example.com/?a=1&amp;copy;=2&amp;b=3">doc</a></p>'
    expect(keepPastedLinks('doc', html)).toBe('[doc](https://example.com/?a=1\\&copy;=2&b=3)')
  })

  it('returns quickly and unchanged for a large plain copy of unclosed markdown labels', () => {
    const html = '<p><a href="https://example.com/a">a</a></p>'
    const huge = '[a]('.repeat(250_000)
    const near = '[a]('.repeat(100_000)
    // The quadratic scan this replaced ran for tens of seconds on these
    // copies, past the test timeout, so finishing at all is the check.
    expect(keepPastedLinks(huge, html)).toBe(huge)
    expect(keepPastedLinks(near, html)).toBe(near)
  })

  it('keeps the plain text when pasting over a link label in the draft', () => {
    const html = '<p><a href="https://example.com/new">New</a></p>'
    expect(keepPastedLinksInDraft('New', html, 'See [')).toBe('New')
    expect(keepPastedLinksInDraft('New', html, 'See [a](https://example.com/a) and [')).toBe('New')
    expect(keepPastedLinksInDraft('New', html, 'See \\[ ')).toBe('[New](https://example.com/new)')
  })

  it('writes the link on an indented continuation line of a paragraph', () => {
    const html = '<p>See <a href="https://example.com/setup">setup</a></p>'
    expect(keepPastedLinksInDraft('setup', html, '10. Setup\n    See ')).toBe('[setup](https://example.com/setup)')
  })

  it('keeps the plain text on a later line of an indented code block', () => {
    const html = '<p><a href="https://pypi.org/project/requests">requests</a></p>'
    expect(keepPastedLinksInDraft('requests', html, '    pip install x\n    pip install ')).toBe('requests')
    expect(keepPastedLinksInDraft('requests', html, '>     pip install x\n>     pip install ')).toBe('requests')
    expect(keepPastedLinksInDraft('requests', html, '  \tpip install ')).toBe('requests')
  })

  it('writes the link after a bracket inside a closed inline code span', () => {
    const html = '<p><a href="https://example.com/guide">the guide</a></p>'
    expect(keepPastedLinksInDraft('the guide', html, 'See `items[` and read '))
      .toBe('[the guide](https://example.com/guide)')
    expect(keepPastedLinksInDraft('the guide', html, 'See `a` [ ')).toBe('the guide')
  })

  it('leaves a link plain when the draft before the caret ends with an exclamation mark', () => {
    const html = '<p><a href="https://example.com/a">here</a></p>'
    expect(keepPastedLinksInDraft('here', html, 'Wow!')).toBe('here')
    expect(keepPastedLinksInDraft('here', html, 'Wow! ')).toBe('[here](https://example.com/a)')
  })

  it('keeps the plain text in an indented code block after a heading', () => {
    const html = '<p><a href="https://pypi.org/project/requests">requests</a></p>'
    expect(keepPastedLinksInDraft('requests', html, '# Setup\n    pip install ')).toBe('requests')
  })

  it('keeps the plain text when pasting into a link destination', () => {
    const html = '<p><a href="https://example.com/new">New</a></p>'
    expect(keepPastedLinksInDraft('New', html, '[API](https://example.org/', ')')).toBe('New')
  })

  it('keeps the plain text when pasting into a link label', () => {
    const html = '<p><a href="https://example.com/new">New</a></p>'
    expect(keepPastedLinksInDraft('New', html, '[A', 'PI](https://example.org/v1)')).toBe('New')
    // A lazy continuation line keeps the blockquote's paragraph, and its label, open.
    expect(keepPastedLinksInDraft('New', html, '> [A\n', '](https://example.org/v1)')).toBe('New')
  })

  it('keeps the plain text in an indented code block after a quote-only blank line', () => {
    const html = '<p><a href="https://pypi.org/project/requests">requests</a></p>'
    expect(keepPastedLinksInDraft('requests', html, '> a\n>\n>     pip install ')).toBe('requests')
  })

  it('leaves a link plain inside the pasted text\'s own indented block, and writes the others', () => {
    const html = '<p><a href="https://example.com/intro">Intro</a></p><pre>    see <a href="https://example.com/docs">docs</a></pre>'
    expect(keepPastedLinksInDraft('Intro\n\n    see docs', html, ''))
      .toBe('[Intro](https://example.com/intro)\n\n    see docs')
  })

  it('leaves a link plain inside the pasted text\'s own code fence', () => {
    const html = '<p>See:</p><pre>```\nget <a href="https://example.com/docs">docs</a>\n```</pre>'
    const plain = 'See:\n```\nget docs\n```'
    expect(keepPastedLinksInDraft(plain, html, '')).toBe(plain)
  })

  it('keeps the plain text when the written link would change the draft around it', () => {
    const html = '<p><a href="https://example.com/x">x</a></p>'
    // `a*x*b` is emphasis; `a*[x](…)*b` is not, since `*[` cannot open it.
    expect(keepPastedLinksInDraft('x', html, 'a*', '*b')).toBe('x')
    expect(keepPastedLinksInDraft('x', html, 'See [foo ', ' bar](https://v.example/)')).toBe('x')
    // Emphasis that still reads as emphasis around the link keeps it.
    expect(keepPastedLinksInDraft('x', html, 'a *', '* b')).toBe('[x](https://example.com/x)')
  })

  it('keeps the plain text of a paste into a draft over the size cap', () => {
    const html = '<p><a href="https://example.com/x">x</a></p>'
    expect(keepPastedLinksInDraft('x', html, 'a '.repeat(10_000))).toBe('x')
    expect(keepPastedLinksInDraft('x', html, 'a '.repeat(9_999))).toBe('[x](https://example.com/x)')
    // List markers stacked on one line cost the parser far more than their length.
    expect(keepPastedLinksInDraft('x', html, '- '.repeat(129))).toBe('x')
    expect(keepPastedLinksInDraft('x', html, '- '.repeat(8))).toBe('[x](https://example.com/x)')
  })

  it('leaves text plain that occurs too often to place', () => {
    const plain = 'go '.repeat(1_001) + 'end'
    const html = `<p>${'go '.repeat(1_000)}<a href="https://example.com/go">go</a> end</p>`
    expect(keepPastedLinks(plain, html)).toBe(plain)
  })

  it('returns the plain text when there is no HTML or no link', () => {
    expect(keepPastedLinks('hello', '')).toBe('hello')
    expect(keepPastedLinks('hello', '<p>hello</p>')).toBe('hello')
    expect(keepPastedLinks('a <b> c', 'a <b> c')).toBe('a <b> c')
  })

  it('never inserts the pasted HTML into the live document', () => {
    const html = '<p><img src="x" onerror="window.__pasteLinkProbe = 1"><a href="https://example.com">x y</a></p>'
    keepPastedLinks('x y', html)
    expect((window as unknown as { __pasteLinkProbe?: number }).__pasteLinkProbe).toBeUndefined()
    expect(document.querySelector('img[src="x"]')).toBeNull()
  })
})

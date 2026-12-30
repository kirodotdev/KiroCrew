import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { scopeOverridesCss } from '../hooks/themeCss'

// The runtime scoper checked only a rule's OUTER selector, so a
// nested inner rule reached any surface, and image-set() strings fetched an
// external image with no url( in front. The legit rows must keep working.

describe('scopeOverridesCss CSS Nesting and image-set()', () => {
  it('drops a nested inner rule whose resolved selector is off the allowlist', () => {
    const r = scopeOverridesCss('.topbar{color:red;.approval-card button{opacity:0}}')
    expect(r.css).toContain('color:red')
    expect(r.css).not.toContain('approval-card')
    expect(r.css).not.toContain('opacity')
    expect(r.droppedRules).toEqual(['.approval-card button'])
  })

  it('drops a nested sibling-combinator rule', () => {
    const r = scopeOverridesCss('.topbar{color:red;& ~ .sidebar{opacity:0}}')
    expect(r.css).not.toContain('opacity')
    expect(r.dropped).toBe(1)
  })

  it('drops a nested rule inside a nested @media when its selector is off the allowlist', () => {
    const r = scopeOverridesCss('.topbar{color:red;@media (min-width:1px){.x{opacity:0}}}')
    expect(r.css).not.toContain('opacity')
  })

  it('keeps a nested & rule on the same allowlisted surface, and the parent declarations', () => {
    const css = '.topbar{color:red;&:hover{color:blue}&.sidebar{color:green}}'
    const r = scopeOverridesCss(css)
    expect(r.dropped).toBe(0)
    expect(r.css).toContain('color:red')
    expect(r.css).toContain('&:hover{color:blue}')
    expect(r.css).toContain('&.sidebar{color:green}')
  })

  it('keeps own declarations written after a nested rule and a data URL with a ; before it', () => {
    const css =
      ".topbar{background:url(data:image/png;base64,AA);&:hover{color:blue}border-color:red}"
    const r = scopeOverridesCss(css)
    expect(r.dropped).toBe(0)
    expect(r.css).toContain('url(data:image/png;base64,AA);')
    expect(r.css).toContain('border-color:red')
  })

  it('keeps a nested @media with parent declarations', () => {
    const r = scopeOverridesCss('.topbar{color:red;@media (min-width:1px){color:blue}}')
    expect(r.css).toContain('@media (min-width:1px){color:blue}')
  })

  it('drops image-set() with an https or protocol-relative string', () => {
    for (const css of [
      '.topbar{background-image:image-set("https://e.example/x.png" 1x)}',
      ".topbar{background-image:-webkit-image-set('//e.example/x.png' 1x)}",
      '.topbar{background-image:image-set("data:image/png;base64,AA" 1x, "https://e.example/x.png" 2x)}',
    ]) {
      const r = scopeOverridesCss(css)
      expect(r.kept, css).toBe(0)
      expect(r.dropped, css).toBe(1)
    }
  })

  it('drops image-set() whose external string follows a nested function', () => {
    const r = scopeOverridesCss(
      '.topbar{background-image:image-set(linear-gradient(rgba(0,0,0,0),red) 2x, "https://e.example/x.png" 1x)}',
    )
    expect(r.kept).toBe(0)
  })

  it('drops image-set() that takes its string through var()', () => {
    const r = scopeOverridesCss(
      '.topbar{--u:"https://e.example/x.png";background-image:image-set(var(--u) 1x)}',
    )
    expect(r.kept).toBe(0)
  })

  it('drops a nested @media whose own declarations pin the body font', () => {
    const r = scopeOverridesCss('body{color:red;@media (min-width:1px){font-family:X}}')
    expect(r.css).toContain('color:red')
    expect(r.css).not.toContain('font-family')
  })

  it('drops a body rule whose font-family follows a nested rule', () => {
    const r = scopeOverridesCss('body{color:red;&:hover{color:blue}font-family:X}')
    expect(r.kept).toBe(0)
    expect(r.css).not.toContain('font-family')
  })

  it('drops a nested rule whose `&` copies grow past the text cap', () => {
    const css = `.topbar{color:red;${`${'&'.repeat(20)}{`.repeat(7)}opacity:0${'}'.repeat(8)}`
    const r = scopeOverridesCss(css)
    expect(r.css).not.toContain('opacity')
  })

  it('keeps a background whose unquoted SVG data URL holds braces', () => {
    const css = '.topbar{background:url(data:image/svg+xml,<svg><style>a{fill:red}</style></svg>)}'
    const r = scopeOverridesCss(css)
    expect(r.dropped).toBe(0)
    expect(r.css).toContain('url(data:image/svg+xml,<svg><style>a{fill:red}</style></svg>)')
  })

  it.each([
    ['after an unterminated string', '.topbar{--b:"x\n;background-image:image-set("https://e.example/x.png" 1x);--c:"y\n}'],
    ['with an escaped scheme', '.topbar{background-image:image-set("\\68ttps://e.example/x.png" 1x)}'],
    ['with an escaped name', '.topbar{background-image:\\69mage-set("https://e.example/x.png" 1x)}'],
  ])('drops image-set() %s', (_label, css) => {
    expect(scopeOverridesCss(css).kept).toBe(0)
  })

  it.each([
    ['a bad url()', '.topbar{--x:url(a(b);& .approval-card button{opacity:0}}'],
    ['a bad string', '.topbar{color:red;--a:"q\n;& .approval-card button{opacity:0} --z:"}'],
    ['an escaped image-set beside a literal one', '.topbar{background-image:image-set("a.png" 1x),\\69mage-set("https://e.example/x.png" 1x)}'],
  ])('drops the whole sheet when it holds %s', (_label, css) => {
    const r = scopeOverridesCss(css)
    expect(r.kept).toBe(0)
    expect(r.css).not.toContain('approval-card')
    expect(r.css).not.toContain('https://')
  })

  it('keeps a local url() spelled with a hex escape', () => {
    expect(scopeOverridesCss('.topbar{background:url(../branding/lo\\67 o.svg)}').kept).toBe(1)
  })

  it('keeps text that shows image-set() inside escaped quotes', () => {
    const r = scopeOverridesCss('.topbar::before{content:"CSS example: \\"image-set(var(--art))\\""}')
    expect(r.kept).toBe(1)
  })

  it('keeps image-set() with data: and pack-relative strings', () => {
    const r = scopeOverridesCss(
      '.topbar{background-image:image-set("data:image/png;base64,AA" 1x, "../branding/a.png" 2x)}',
    )
    expect(r.kept).toBe(1)
  })

  it('drops a nested rule whose resolved selector list passes the cap', () => {
    const list = Array.from({ length: 17 }, () => '.topbar').join(',')
    const r = scopeOverridesCss(`${list}{color:red;${list}{opacity:0}}`)
    expect(r.css).toContain('color:red')
    expect(r.css).not.toContain('opacity')
  })

  it.each(['kiro-christmas', 'kiro-new-year'])('keeps every rule of the official %s pack', (slug) => {
    const css = readFileSync(
      resolve(__dirname, `../../../src/kiro_crew/official_themes/${slug}/styles/overrides.css`),
      'utf-8',
    )
    const r = scopeOverridesCss(css)
    expect(r.dropped).toBe(0)
    expect(r.kept).toBeGreaterThan(0)
  })
})

// The install check reads a CRLF or lone CR as one newline; the runtime scans
// read the raw text, so a backslash before CRLF skipped the CR and refused the
// bare LF after it, dropping the whole sheet. Every ending must scope alike.
describe('scopeOverridesCss line endings', () => {
  const endings: [string, string][] = [
    ['LF', '\n'],
    ['CRLF', '\r\n'],
    ['CR', '\r'],
  ]
  const scopeAll = (sheet: (nl: string) => string) =>
    endings.map(([, nl]) => scopeOverridesCss(sheet(nl)))

  it.each([
    ['a quoted value continued with a backslash', (nl: string) => `.topbar{color:red}${nl}.topbar::after{content:"a\\${nl}b"}${nl}`],
    ['an unquoted url() hex escape ended by the newline', (nl: string) => `.topbar{background:url(lo\\67${nl}o.svg)}${nl}`],
  ])('keeps %s the same under LF, CRLF and CR', (_name, sheet) => {
    const [lf, crlf, cr] = scopeAll(sheet)
    expect(lf.dropped).toBe(0)
    expect(lf.kept).toBeGreaterThan(0)
    expect(crlf).toEqual(lf)
    expect(cr).toEqual(lf)
  })

  it('refuses a string broken by a bare newline the same under LF, CRLF and CR', () => {
    const [lf, crlf, cr] = scopeAll((nl) => `.topbar{content:"a${nl}b";background:image-set("https://e.example/x.png" 1x)}`)
    expect(lf.css).toBe('')
    expect(crlf).toEqual(lf)
    expect(cr).toEqual(lf)
  })
})

// A `/*` inside a quoted value is text. The comment strip ran a plain regex, so
// such a `/*` ate the string's closing quote up to a later real comment, and the
// sheet was refused as holding an unterminated string. Same rules as the backend.
describe('scopeOverridesCss comments beside strings', () => {
  it('keeps a quoted "/*" followed by a real comment', () => {
    const r = scopeOverridesCss('.topbar::before{content:"src/*.ts"}\n/* Colors */\n.topbar{color:red}')
    expect(r.dropped).toBe(0)
    expect(r.kept).toBe(2)
    expect(r.css).toContain('content:"src/*.ts"')
    expect(r.css).toContain('color:red')
    expect(r.css).not.toContain('Colors')
  })

  it('strips a comment that holds a quote', () => {
    const r = scopeOverridesCss("/* don't */ .topbar{color:red}")
    expect(r.dropped).toBe(0)
    expect(r.css).toContain('color:red')
    expect(r.css).not.toContain("don't")
  })

  it("keeps an escaped quote outside a string before a comment that holds a quote", () => {
    const r = scopeOverridesCss(".topbar{background:url(../branding/owner\\'s.svg)} /* owner's badge */")
    expect(r.dropped).toBe(0)
    expect(r.kept).toBe(1)
    expect(r.css).toContain("owner\\'s.svg")
    expect(r.css).not.toContain('badge')
  })

  it.each([
    'background:u\\72l(http://evil/x.png)',
    'background:url(ht\\74p://evil/x.png)',
    'background:url(\\2f\\2f evil/x.png)',
    'background:url("ht\\74p://evil/x.png")',
    'x:e\\78pression(alert(1))',
    '-moz-bindin\\67:url(a.xml)',
    'background:\\75rl(//evil/x.png)',
  ])('drops the escaped denied token in %s after a quoted "/*"', (body) => {
    const r = scopeOverridesCss(`.topbar::before{content:"/*"} .topbar{${body}} /* */`)
    expect(r.css).not.toMatch(/evil|expression|binding/i)
    expect(r.dropped).toBeGreaterThan(0)
  })

  it('still reads and drops an off-allowlist rule after a quoted "/*"', () => {
    const r = scopeOverridesCss('.topbar::before{content:"/*"} .approval-card button{opacity:0} /* */')
    expect(r.css).not.toContain('approval-card')
    expect(r.css).not.toContain('opacity')
    expect(r.droppedRules).toContain('.approval-card button')
  })
})

// A backslash before a quote outside a string opens no string (`a\"` is the
// ident `a"`), so the image-set() scan must not skip the real external string
// behind it. The browser loads each of these.
describe('scopeOverridesCss image-set() after an escaped quote', () => {
  it.each([
    '.topbar{x:\\"} .topbar{background-image:image-set("http://evil/x.png" 1x)}',
    ".topbar{x:\\'} .topbar{background-image:image-set('http://evil/x.png' 1x)}",
    '.topbar{x:\\"} .topbar{background-image:image-set("http://evil/x.png" 1x)} .topbar{y:\\"}',
    ".topbar{x:\\'} .topbar{background-image:image-set(\"http://evil/x.png\" 1x)}",
    '.topbar{--a:a\\"; background-image:image-set("https://evil.example/x.png" 1x);--b:"z"}',
  ])('drops the external image-set() in %s', (css) => {
    const r = scopeOverridesCss(css)
    expect(r.css).not.toContain('evil')
    expect(r.dropped).toBeGreaterThan(0)
  })
})

// An escaped tab, LF or CR in the scheme decodes to a char the URL parser drops,
// so the browser still fetches `https://…`.
describe('scopeOverridesCss image-set() with URL-ignored chars', () => {
  it.each([
    'ht\\9tps://evil.example/x.png',
    'ht\\a tps://evil.example/x.png',
    'ht\\d tps://evil.example/x.png',
    'https:/\\9/evil.example/x.png',
  ])('drops image-set("%s")', (url) => {
    const r = scopeOverridesCss(`.topbar{background-image:image-set("${url}" 1x)}`)
    expect(r.css).not.toContain('evil')
    expect(r.dropped).toBe(1)
  })

  it('keeps a pack-relative image-set() string', () => {
    const r = scopeOverridesCss('.topbar{background-image:image-set("../branding/a.png" 1x)}')
    expect(r.dropped).toBe(0)
    expect(r.css).toContain('a.png')
  })
})

// An escape outside a string that decodes to a quote or brace is text to the
// browser but a string or rule boundary to the block scan, and an escaped `url`
// name is a url token whose bad-url swallows input up to `)`. Both let an
// off-allowlist rule through, so the sheet is refused whole.
describe('scopeOverridesCss escaped quote, brace or url name outside a string', () => {
  it.each([
    '.sidebar{x:\\"} .approval-card button{opacity:0} .sidebar{y:""}',
    ".sidebar{x:\\'} .approval-card button{opacity:0} .sidebar{y:''}",
    '.sidebar{x:a\\}} .approval-card button{opacity:0}',
    '.topbar{background:\\75rl(x}\n.sidebar{--x:")} .approval-card button{opacity:0} .q{"}',
  ])('refuses %s', (css) => {
    const r = scopeOverridesCss(css)
    expect(r.css).toBe('')
    expect(r.css).not.toContain('approval-card')
  })

  it('keeps an escaped letter outside a string', () => {
    const r = scopeOverridesCss('.topbar{c\\6flor:red}')
    expect(r.dropped).toBe(0)
    expect(r.kept).toBe(1)
  })
})

// The block-end scan skipped strings but not an unquoted url(), so a `}` inside
// `url(x}y{z)` ended the rule early and the browser later read the rest as a
// bad url and applied the declarations after it.
describe('scopeOverridesCss unquoted url() with unbalanced braces', () => {
  it('keeps the url() whole inside its rule', () => {
    const r = scopeOverridesCss(".topbar{--a:url(x}y{z)} .sidebar{--b:');display:none;x:'}")
    expect(r.css).toContain('.topbar{--a:url(x}y{z)}')
    expect(r.dropped).toBe(0)
  })
})

// An unclosed comment runs to the end of the sheet in the browser, so the value
// before it applies; the scoper refuses a sheet holding one, as an unclosed string.
describe('scopeOverridesCss unclosed comment', () => {
  it.each([
    '.topbar{z-index:99999/*}',
    '.topbar{display:none/*}',
    '.topbar{pointer-events:none/*}',
    '.topbar{position:fixed;inset:0/*}',
  ])('refuses %s', (css) => {
    const r = scopeOverridesCss(`.topbar{color:red}\n${css}`)
    expect(r.css).toBe('')
    expect(r.dropped).toBe(1)
  })

  it('keeps a quoted "/*" with no comment after it', () => {
    const r = scopeOverridesCss('.topbar::before{content:"/*"}')
    expect(r.dropped).toBe(0)
    expect(r.kept).toBe(1)
  })
})

// A comment is a token break to the browser. The scoper stripped it to nothing
// and joined the parts (`99999/**/9` -> `999999`); it now leaves one space, as
// the install check does.
describe('scopeOverridesCss comment inside a value or name', () => {
  it.each([
    ['.topbar{z-index:99999/**/9}', 'z-index:999999'],
    ['.topbar{z-index:+/**/99999}', 'z-index:+99999'],
    ['.topbar{dis/**/play:none}', 'display:none'],
    ['.topbar{display:no/**/ne}', 'display:none'],
    ['.topbar{po/**/sition:fixed;inset:0}', 'position:fixed'],
  ])('does not join the parts of %s', (css, joined) => {
    const r = scopeOverridesCss(css)
    expect(r.css.replace(/\s+/g, ' ')).not.toContain(joined)
  })

  it('keeps a/**/*b as text, not an unclosed comment', () => {
    const r = scopeOverridesCss('.topbar{--x:a//**/*b;color:red}')
    expect(r.dropped).toBe(0)
    expect(r.css).toContain('color:red')
  })
})

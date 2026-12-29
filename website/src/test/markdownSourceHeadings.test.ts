/**
 * Worker-side Markdown heading parsing and pure source-line navigation helpers.
 */
import { describe, it, expect } from 'vitest'
import { headingIndexAt, headingPathAt } from '../components/markdownSourceHeadings'
import { parseSourceHeadings } from '../components/markdownSourceHeadingParser'

const DOC = [
  '# Guide',            // 1
  '',                   // 2
  'Intro text.',        // 3
  '## Setup ##',        // 4
  '```sh',              // 5
  '# not a heading',    // 6
  '```',                // 7
  '### Build',          // 8
  '~~~~',               // 9
  '## still code',      // 10
  '~~~',                // 11 (shorter: does not close)
  '~~~~',               // 12
  '## Usage',           // 13
  '#hashtag',           // 14
  '   #### Deep',       // 15
  'Title',              // 16
  '=====',              // 17
].join('\n')

const DOC_HEADINGS = [
  { level: 1, text: 'Guide', line: 1 },
  { level: 2, text: 'Setup', line: 4 },
  { level: 3, text: 'Build', line: 8 },
  { level: 2, text: 'Usage', line: 13 },
  { level: 4, text: 'Deep', line: 15 },
  { level: 1, text: 'Title', line: 16 },
]

describe('parseSourceHeadings', () => {
  it('reads Preview headings with their level, plain text and 1-based line', () => {
    expect(parseSourceHeadings(DOC)).toEqual(DOC_HEADINGS)
  })

  it('names an image-only heading by its alt text', () => {
    expect(parseSourceHeadings('# ![Acme](https://example.org/logo.png)\n\n## Install\n\n[logo]: https://example.org/l.png\n### ![Logo][logo]')).toEqual([
      { level: 1, text: 'Acme', line: 1 },
      { level: 2, text: 'Install', line: 3 },
      { level: 3, text: 'Logo', line: 6 },
    ])
  })

  it('skips an empty heading and maps CRLF or lone-CR source lines', () => {
    expect(parseSourceHeadings('#\r\n## A\r\n')).toEqual([{ level: 2, text: 'A', line: 2 }])
    expect(parseSourceHeadings('# A\r## B')).toEqual([
      { level: 1, text: 'A', line: 1 },
      { level: 2, text: 'B', line: 2 },
    ])
  })

  it('reads inline backticks as text instead of opening a fence', () => {
    expect(parseSourceHeadings('```foo```\n## After\n')).toEqual([{ level: 2, text: 'After', line: 2 }])
    expect(parseSourceHeadings('~~~a`b\n## Inside\n~~~\n## After\n')).toEqual([{ level: 2, text: 'After', line: 4 }])
  })

  it('maps headings to original lines and follows Preview\'s fences around glued backticks', () => {
    const cases = [
      {
        // Preview's block split opens a fence at line 3 that never closes,
        // so `## Visible` is drawn as code there too.
        source: '🙂 intro```\n# Hidden\n```\n## Visible',
        headings: [],
      },
      {
        // `358KB` after the closer keeps Preview's block split inside the
        // fence, so `## After` is drawn as code there too.
        source: '# Before\n```\ncode\n```358KB\n## After',
        headings: [{ level: 1, text: 'Before', line: 1 }],
      },
      {
        source: '# Visible\noutro```\n# Hidden\n```',
        headings: [{ level: 1, text: 'Visible', line: 1 }],
      },
    ]

    for (const { source, headings } of cases) {
      expect(parseSourceHeadings(source)).toEqual(headings)
    }
  })

  it('uses Preview grammar for a list-contained fence beyond the old 5,000-line cutoff', () => {
    const prefix = Array.from({ length: 5_001 }, () => 'plain').join('\n')
    const source = `${prefix}\n- ~~~sh\n  # comment\n  ~~~\n## After`
    expect(parseSourceHeadings(source)).toEqual([
      { level: 2, text: 'After', line: 5_005 },
    ])
  })

  it('matches Preview across blockquotes, HTML and math blocks, and setext headings', () => {
    const source = [
      '# Guide',
      '',
      '> - item',
      '>   > ```js',
      '>   > # fenced comment',
      '>   > ```',
      '>   > ### Nested heading',
      '',
      '<div>',
      '# raw HTML',
      '</div>',
      '',
      'Setext heading',
      '---',
      '',
      '$$',
      '# display math',
      '$$',
      '',
      '## After',
    ].join('\n')

    expect(parseSourceHeadings(source)).toEqual([
      { level: 1, text: 'Guide', line: 1 },
      { level: 3, text: 'Nested heading', line: 7 },
      { level: 2, text: 'Setext heading', line: 13 },
      { level: 2, text: 'After', line: 20 },
    ])
  })

  it('extracts inline math and CJK-friendly formatted heading text like Preview', () => {
    expect(parseSourceHeadings('# $$x^2$$\n# **中文（带括号）。**这句\n')).toEqual([
      { level: 1, text: 'x^2', line: 1 },
      { level: 1, text: '中文（带括号）。这句', line: 2 },
    ])
  })

  it('keeps source lines and visible text for formatted container headings', () => {
    expect(parseSourceHeadings('> ## **Bold** and `code`\n\n- Child\n  -----\n')).toEqual([
      { level: 2, text: 'Bold and code', line: 1 },
      { level: 2, text: 'Child', line: 3 },
    ])
  })

  it('stays inside an unclosed fence to the end of the file', () => {
    expect(parseSourceHeadings('# A\n```\n# B')).toEqual([{ level: 1, text: 'A', line: 1 }])
  })

  it('reads raw HTML headings Preview renders, block or inline, and none in code', () => {
    const src = [
      '# Top',                                                     // 1
      'inline <h2>Inline</h2> here',                               // 2
      '',                                                          // 3
      '<div>',                                                     // 4
      '<h3 id="x">Deep <em>one</em> &amp; more &#99999999;</h3>', // 5
      '</div>',                                                    // 6
      '',                                                          // 7
      '```html',                                                   // 8
      '<h2>In code</h2>',                                          // 9
      '```',                                                       // 10
      '<h4>Out</h4>',                                              // 11
    ].join('\n')
    expect(parseSourceHeadings(src)).toEqual([
      { level: 1, text: 'Top', line: 1 },
      { level: 2, text: 'Inline', line: 2 },
      { level: 3, text: 'Deep one & more \uFFFD', line: 5 },
      { level: 4, text: 'Out', line: 11 },
    ])
  })

  it('keeps inline code and escaped markup as text when reading inline HTML headings', () => {
    const src = [
      'code `<h3>Example</h3>` then <h2>Setup</h2>',
      'escaped \\<h4>Draft</h4> then <h5>Usage</h5>',
    ].join('\n')
    expect(parseSourceHeadings(src)).toEqual([
      { level: 2, text: 'Setup', line: 1 },
      { level: 5, text: 'Usage', line: 2 },
    ])
  })

  it('uses rendered Markdown text inside an inline HTML heading', () => {
    expect(parseSourceHeadings('See <h2>Install [the CLI](./cli.md)</h2>')).toEqual([
      { level: 2, text: 'Install the CLI', line: 1 },
    ])
  })

  it('maps a raw HTML heading through blockquote source lines', () => {
    const src = ['> <div>', '> x', '> <h2>Setup</h2></div>'].join('\n')
    expect(parseSourceHeadings(src)).toEqual([
      { level: 2, text: 'Setup', line: 3 },
    ])
  })

  it('maps a heading after stripped multiline tool markup to its marker line', () => {
    const src = ['  <tool_use>', 'payload', '</tool_use>## Setup'].join('\n')
    expect(parseSourceHeadings(src)).toEqual([
      { level: 2, text: 'Setup', line: 3 },
    ])
  })

  it('maps an HTML heading after stripped multiline tool markup to its marker line', () => {
    const src = ['  <tool_use>', 'payload', '</tool_use><h2>Setup</h2>'].join('\n')
    expect(parseSourceHeadings(src)).toEqual([
      { level: 2, text: 'Setup', line: 3 },
    ])
  })

  it('does not descend into HTML containers Preview renders as literal text', () => {
    const src = [
      '<main><h2>Install</h2></main>',
      '<div><h3>Rendered</h3></div>',
    ].join('\n')
    expect(parseSourceHeadings(src)).toEqual([
      { level: 3, text: 'Rendered', line: 2 },
    ])
  })

  it('reads no HTML heading inside a comment, an attribute, a raw-text element or a template', () => {
    const src = [
      '# Top',                                       // 1
      '',                                            // 2
      '<!-- <h2>Draft</h2> -->',                     // 3
      '',                                            // 4
      '<!--',                                        // 5
      '<h2>Draft two</h2>',                          // 6
      '-->',                                         // 7
      '',                                            // 8
      '<h2>Real <!-- x --> one</h2>',                // 9
      '',                                            // 10
      'text <!-- <h3>Inline draft</h3> --> more',    // 11
      '',                                            // 12
      '<div>',                                       // 13
      '<textarea><h2>In textarea</h2></textarea>',   // 14
      '<h3>After area</h3>',                         // 15
      '</div>',                                      // 16
      '',                                            // 17
      '<div title="<h2>Example</h2>">text</div>',    // 18
      '',                                            // 19
      'a <span data-x="<h3>no</h3>">b</span> c',     // 20
      '',                                            // 21
      '<template><h2>In template</h2></template>',   // 22
    ].join('\n')
    expect(parseSourceHeadings(src)).toEqual([
      { level: 1, text: 'Top', line: 1 },
      { level: 2, text: 'Real one', line: 9 },
      { level: 3, text: 'After area', line: 15 },
    ])
  })

  it('closes a nested example fence where Preview closes it', () => {
    const src = ['# Top', '```markdown', '# In example', '```python', 'x = 1', '```', '```', '', '# After', '## After two'].join('\n')
    expect(parseSourceHeadings(src)).toEqual([
      { level: 1, text: 'Top', line: 1 },
      { level: 1, text: 'After', line: 9 },
      { level: 2, text: 'After two', line: 10 },
    ])
  })

  it('reads no heading from a widget body, which Preview draws as a widget', () => {
    const src = ['# Top', '', '<mcwidget title="w">', '<div>', '', '# In widget', '', '</div>', '</mcwidget>', '', '## After'].join('\n')
    expect(parseSourceHeadings(src)).toEqual([
      { level: 1, text: 'Top', line: 1 },
      { level: 2, text: 'After', line: 11 },
    ])
  })

  it('leaves out headings Preview strips as stray <tool_use> markup', () => {
    const src = [
      '# Kept',                     // 1
      '<tool_use>',                 // 2
      '# Hidden tool',              // 3
      '</tool_use>',                // 4
      '## Mentioned `<tool_use>`',  // 5
      '```',                        // 6
      '<tool_use>',                 // 7 (code: not a tag)
      '```',                        // 8
      '## After',                   // 9
      '<tool_use>',                 // 10 (unclosed: cut to the block end)
      '# Hidden tail',              // 11
    ].join('\n')
    expect(parseSourceHeadings(src)).toEqual([
      { level: 1, text: 'Kept', line: 1 },
      { level: 2, text: 'Mentioned <tool_use>', line: 5 },
      { level: 2, text: 'After', line: 9 },
    ])
  })
})

describe('headingPathAt and headingIndexAt', () => {
  const hs = DOC_HEADINGS

  it('gives the enclosing headings, outermost first', () => {
    expect(headingPathAt(hs, 9).map(h => h.text)).toEqual(['Guide', 'Setup', 'Build'])
    expect(headingPathAt(hs, 13).map(h => h.text)).toEqual(['Guide', 'Usage'])
    expect(headingPathAt(hs, 15).map(h => h.text)).toEqual(['Guide', 'Usage', 'Deep'])
    expect(headingPathAt(hs, 16).map(h => h.text)).toEqual(['Title'])
  })

  it('has no path and index -1 above the first heading', () => {
    const late = [{ level: 2, text: 'A', line: 3 }]
    expect(headingPathAt(late, 1)).toEqual([])
    expect(headingIndexAt(late, 1)).toBe(-1)
  })

  it('indexes the section a line falls in', () => {
    expect(headingIndexAt(hs, 4)).toBe(1)
    expect(headingIndexAt(hs, 12)).toBe(2)
    expect(headingIndexAt(hs, 100)).toBe(5)
  })
})

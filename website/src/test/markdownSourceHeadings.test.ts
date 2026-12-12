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

  it('maps headings to original lines when Preview preparation inserts lines around them', () => {
    const cases = [
      {
        source: '🙂 intro```\n# Hidden\n```\n## Visible',
        headings: [{ level: 2, text: 'Visible', line: 4 }],
      },
      {
        source: '# Before\n```\ncode\n```358KB\n## After',
        headings: [
          { level: 1, text: 'Before', line: 1 },
          { level: 2, text: 'After', line: 5 },
        ],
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

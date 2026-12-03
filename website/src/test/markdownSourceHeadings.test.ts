/**
 * Headings read from markdown source for the Edit view's outline: which lines
 * count, which are skipped, and the section path and index a line falls in.
 */
import { describe, it, expect } from 'vitest'
import { headingIndexAt, headingPathAt, sourceHeadings } from '../components/markdownSourceHeadings'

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

describe('sourceHeadings', () => {
  it('reads ATX headings with their level, text and 1-based line', () => {
    expect(sourceHeadings(DOC)).toEqual([
      { level: 1, text: 'Guide', line: 1 },
      { level: 2, text: 'Setup', line: 4 },
      { level: 3, text: 'Build', line: 8 },
      { level: 2, text: 'Usage', line: 13 },
      { level: 4, text: 'Deep', line: 15 },
    ])
  })

  it('skips an empty heading and reads CRLF sources', () => {
    expect(sourceHeadings('#\r\n## A\r\n')).toEqual([{ level: 2, text: 'A', line: 2 }])
  })

  it('stays inside an unclosed fence to the end of the file', () => {
    expect(sourceHeadings('# A\n```\n# B')).toEqual([{ level: 1, text: 'A', line: 1 }])
  })
})

describe('headingPathAt and headingIndexAt', () => {
  const hs = sourceHeadings(DOC)

  it('gives the enclosing headings, outermost first', () => {
    expect(headingPathAt(hs, 9).map(h => h.text)).toEqual(['Guide', 'Setup', 'Build'])
    expect(headingPathAt(hs, 13).map(h => h.text)).toEqual(['Guide', 'Usage'])
    expect(headingPathAt(hs, 16).map(h => h.text)).toEqual(['Guide', 'Usage', 'Deep'])
  })

  it('has no path and index -1 above the first heading', () => {
    const late = sourceHeadings('text\n\n## A\n')
    expect(headingPathAt(late, 1)).toEqual([])
    expect(headingIndexAt(late, 1)).toBe(-1)
  })

  it('indexes the section a line falls in', () => {
    expect(headingIndexAt(hs, 4)).toBe(1)
    expect(headingIndexAt(hs, 12)).toBe(2)
    expect(headingIndexAt(hs, 100)).toBe(4)
  })
})

/**
 * File chips in Mochi replies keep a Windows drive letter (kirodotdev/KiroCrew#42289).
 */
import React from 'react'
import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { mdComponents, StreamingMarkdown } from './ChatPanelMarkdown'

type PathEl = React.ReactElement<{ path: string }>

function paragraphChipPaths(text: string): string[] {
  const p = (mdComponents.p as (props: { children: string }) => React.ReactElement<{ children: unknown[] }>)({ children: text })
  // A paragraph with chips wraps its parts in one Fragment.
  const fragment = p.props.children[0] as React.ReactElement<{ children: unknown[] }>
  const parts = React.Children.toArray(fragment.props.children)
  return parts.filter((c): c is PathEl => typeof c !== 'string').map((c) => c.props.path)
}

function inlineCodeChipPath(text: string): string | null {
  const el = (mdComponents.code as (props: { children: string }) => PathEl)({ children: text })
  return typeof el.type === 'string' ? null : el.props.path
}

describe('Mochi file chip paths', () => {
  it.each([
    ['Saved to C:/Users/x/file.txt now', 'C:/Users/x/file.txt'],
    ['Saved to D:/work/proj/readme.md', 'D:/work/proj/readme.md'],
    ['Saved to /Users/me/notes.md now', '/Users/me/notes.md'],
    ['Saved to src/app/main.ts now', 'src/app/main.ts'],
    ['D:/work/proj/readme.md', 'D:/work/proj/readme.md'],
    ['/Users/me/notes.md', '/Users/me/notes.md'],
  ])('paragraph %j gives one chip with the whole path', (text, path) => {
    expect(paragraphChipPaths(text)).toEqual([path])
  })

  it.each([
    'C:/Users/x/file.txt',
    'C:\\Users\\x\\file.txt',
    '/home/me/a.md',
  ])('inline code %j is a chip with the whole path', (text) => {
    expect(inlineCodeChipPath(text)).toBe(text)
  })
})

// Through the real <Markdown> pipeline, so the markdown parser's own handling of a backslash runs.
describe('Mochi file chip rendered from markdown', () => {
  function chipTitles(markdown: string): string[] {
    const { container } = render(<StreamingMarkdown content={markdown} />)
    return Array.from(container.querySelectorAll('span[title]')).map((el) => el.getAttribute('title') ?? '')
  }

  function chipLabels(markdown: string): string[] {
    const { container } = render(<StreamingMarkdown content={markdown} />)
    return Array.from(container.querySelectorAll('span[title]')).map((el) => el.textContent ?? '')
  }

  it('labels a backticked backslash path with forward slashes and the last two parts', () => {
    expect(chipLabels('Saved to `C:\\Users\\x\\file.txt` now')).toEqual(['…/x/file.txt'])
  })

  it('keeps the whole path of a backticked backslash path whose folder starts with a dot', () => {
    expect(chipTitles('Saved to `C:\\Users\\me\\.kiro\\crew\\notes.md` now')).toEqual(['C:\\Users\\me\\.kiro\\crew\\notes.md'])
  })

  it('makes no chip of a backslash path in running text, where the parser has already eaten `\\.`', () => {
    expect(chipTitles('Saved to C:\\Users\\me\\.kiro\\crew\\notes.md now')).toEqual([])
  })

  it('renders a reply that is only a path as a chip', () => {
    expect(chipTitles('/Users/me/notes.md')).toEqual(['/Users/me/notes.md'])
  })
})

/**
 * File chips in Mochi replies keep a Windows drive letter (kirodotdev/KiroCrew#42289).
 */
import React from 'react'
import { describe, expect, it } from 'vitest'

import { mdComponents } from './ChatPanelMarkdown'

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
    ['Saved to C:\\Users\\x\\file.txt now', 'C:\\Users\\x\\file.txt'],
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

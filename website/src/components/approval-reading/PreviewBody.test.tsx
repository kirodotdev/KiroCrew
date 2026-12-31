import { cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { PreviewBody } from './PreviewBody'
import type { Preview } from './preview'

const text = (data?: Preview, wrote = false) => render(<PreviewBody path="/w/a.bin" wrote={wrote} data={data} />).container

describe('PreviewBody', () => {
  afterEach(cleanup)

  it('says it is loading, missing or refused', () => {
    for (const data of [undefined, { type: 'missing' }, { type: 'refused' }] as const) {
      expect(text(data).textContent).not.toContain('a.bin')
      expect(text(data).textContent).not.toBe('')
      cleanup()
    }
  })

  it('draws a picture, and says when a file is binary or empty', () => {
    expect(text({ type: 'image', size: 5, src: '/x.png' }).querySelector('img')?.getAttribute('src')).toBe('/x.png')
    const binary = text({ type: 'binary' }).textContent ?? ''
    const empty = text({ type: 'file', size: 0, lines: [] }, true).textContent ?? ''
    expect(binary).not.toBe('a.bin')
    expect(empty).toContain('a.bin')
    expect(empty).not.toBe(binary)
  })

  it('lists a folder, marking names it left out', () => {
    const shown = text({ type: 'dir', names: ['b/', 'c'], total: 9, more: true }).textContent
    expect(shown).toContain('b/c…')
    expect(shown).toContain('9')
  })
})

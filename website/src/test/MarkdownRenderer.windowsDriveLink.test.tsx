/**
 * A Markdown link to a drive path names a file on a Windows gateway, as a
 * `/home/…` link does on POSIX: it is probed and a plain click opens it in the
 * file panel. A backslash destination reaches the renderer percent-encoded.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, waitFor } from '@testing-library/react'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { __resetPathKindCache } from '../hooks/usePathKind'
import { probedPaths, stubPathKinds } from './pathKindStub'

const realFetch = globalThis.fetch

beforeEach(() => {
  __resetPathKindCache()
})

afterEach(() => {
  globalThis.fetch = realFetch
})

describe('a Markdown link to a Windows drive path', () => {
  it.each([
    ['forward slashes', '[open](C:/Users/me/doc.html)', 'C:/Users/me/doc.html'],
    ['backslashes', '[open](C:\\Users\\me\\doc.html)', 'C:\\Users\\me\\doc.html'],
  ])('opens the file in the file panel (%s)', async (_label, content, path) => {
    const fetchMock = stubPathKinds(p => (p === path ? 'file' : null))
    const onFileOpen = vi.fn()
    const { getByRole } = render(<MarkdownRenderer content={content} onFileOpen={onFileOpen} />)
    const link = getByRole('link', { name: 'open' })
    await waitFor(() => expect(probedPaths(fetchMock)).toEqual([path]))
    await waitFor(() => expect(link.matches('a[data-state]:not([data-disabled])')).toBe(true))
    expect(link.getAttribute('href')?.startsWith('/')).toBe(true)
    const click = new MouseEvent('click', { bubbles: true, cancelable: true, button: 0 })
    fireEvent(link, click)
    expect(click.defaultPrevented).toBe(true)
    expect(onFileOpen).toHaveBeenCalledWith(path)
  })

  it('a drive folder named `artifacts` is probed as a file, not taken for an artifact route', async () => {
    // `C:/artifacts/report.html` parses as scheme `c:` with path
    // `/artifacts/report.html`, the artifact-route shape.
    const path = 'C:/artifacts/report.html'
    const fetchMock = stubPathKinds(p => (p === path ? 'file' : null))
    const onFileOpen = vi.fn()
    const { getByRole } = render(<MarkdownRenderer content={`[open](${path})`} onFileOpen={onFileOpen} />)
    const link = getByRole('link', { name: 'open' })
    await waitFor(() => expect(probedPaths(fetchMock)).toEqual([path]))
    await waitFor(() => expect(link.matches('a[data-state]:not([data-disabled])')).toBe(true))
    const click = new MouseEvent('click', { bubbles: true, cancelable: true, button: 0 })
    fireEvent(link, click)
    expect(click.defaultPrevented).toBe(true)
    expect(onFileOpen).toHaveBeenCalledWith(path)
  })

  it('in the backslash form a CommonMark escape (`\\.`) drops its backslash before the probe (known limit)', async () => {
    // `\.` and `\_` are CommonMark escapes, so the separator before `.kiro` is
    // gone by the time the renderer sees the destination. Pinned so a change
    // to this limit is a decision, not an accident.
    const fetchMock = stubPathKinds(() => 'file')
    render(<MarkdownRenderer content={'[open](C:\\Users\\me\\.kiro\\a_\\_b.md)'} onFileOpen={vi.fn()} />)
    await waitFor(() => expect(probedPaths(fetchMock)).toEqual(['C:\\Users\\me.kiro\\a__b.md']))
  })

  it('a missing drive-path file swallows the plain click and opens nothing', async () => {
    stubPathKinds(() => null)
    const onFileOpen = vi.fn()
    const { getByRole } = render(<MarkdownRenderer content="[gone](C:/Users/me/gone.md)" onFileOpen={onFileOpen} />)
    const link = getByRole('link', { name: 'gone' })
    await waitFor(() => expect(link.getAttribute('class')).toContain('text-muted'))
    const click = new MouseEvent('click', { bubbles: true, cancelable: true, button: 0 })
    fireEvent(link, click)
    expect(click.defaultPrevented).toBe(true)
    expect(onFileOpen).not.toHaveBeenCalled()
  })
})

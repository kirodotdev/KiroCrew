import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Steps } from './Steps'
import { loadPreview, PreviewHostCtx, type PreviewHost } from './preview'
import type { ReadingStep } from './types'

const step = (p: string): ReadingStep => ({
  title: { k: 's.show', a: { path: 'notes.txt' } },
  lines: [{ n: 1, segs: [{ t: 'cat', c: 'kw', k: 'p.cat' }, { t: ' ' }, { t: 'notes.txt', p }] }],
})

/** Answers by method and route; records every URL asked. */
function routes(answers: Record<string, () => Response>) {
  const asked: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? 'GET'} ${url.split('?')[0]}`
    asked.push(`${key}?${url.split('?')[1]}`)
    return answers[key]?.() ?? new Response('', { status: 500 })
  }))
  return asked
}
const kind = (status: number, value: string) => () => new Response(null, { status, headers: { 'X-Path-Kind': value } })

function draw(host: PreviewHost | null) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <PreviewHostCtx.Provider value={host}><Steps steps={[step('/w/notes.txt')]} command="cat notes.txt" /></PreviewHostCtx.Provider>
    </QueryClientProvider>,
  )
}
const host = () => ({ slot: 's1', onFileOpen: vi.fn(), onFolderOpen: vi.fn() })
const path = () => screen.getByText('notes.txt', { selector: '[data-testid="approval-part"]' })

describe('previewing a path of the command', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('reads nothing until the part is pointed at', () => {
    const asked = routes({})
    draw(host())
    expect(path()).toBeTruthy()
    expect(asked).toEqual([])
  })

  it('is plain text with no way to open it', () => {
    draw(null)
    expect(screen.queryByText('notes.txt', { selector: '[data-testid="approval-part"]' })).toBeNull()
  })

  it('opens the file on click, asking for this chat', async () => {
    const h = host()
    const asked = routes({ 'HEAD /api/file-read': kind(200, 'file'), 'GET /api/file-read': () => new Response('one\ntwo\n') })
    draw(h)
    fireEvent.click(path())
    await waitFor(() => expect(h.onFileOpen).toHaveBeenCalledWith('/w/notes.txt'))
    expect(asked.every(url => url.includes('slot=s1'))).toBe(true)
  })

  it('opens a folder as a folder', async () => {
    const h = host()
    routes({ 'HEAD /api/file-read': kind(404, 'dir'), 'GET /api/browse-files': () => Response.json({ dirs: [{ name: 'a' }], files: [{ name: 'b' }] }) })
    draw(h)
    fireEvent.click(path())
    await waitFor(() => expect(h.onFolderOpen).toHaveBeenCalledWith('/w/notes.txt'))
    expect(h.onFileOpen).not.toHaveBeenCalled()
  })

  it.each([
    ['missing', kind(404, 'missing'), 'does not exist'],
    ['refused', () => new Response(null, { status: 400 }), "can't be previewed"],
    ['remote chat', () => new Response(null, { status: 409 }), "can't be previewed"],
  ])('%s: says so, shows nothing and opens nothing', async (_name, head, words) => {
    const h = host()
    const asked = routes({ 'HEAD /api/file-read': head })
    draw(h)
    fireEvent.click(path())
    await waitFor(() => expect(screen.getByRole('tooltip').textContent).toContain(words))
    expect(h.onFileOpen).not.toHaveBeenCalled()
    // Refused at the first question, so no listing and no content is asked for.
    expect(asked.every(url => url.startsWith('HEAD /api/file-read'))).toBe(true)
  })

  it('counts what a folder lists and keeps ten names', async () => {
    const files = Array.from({ length: 12 }, (_, i) => ({ name: `f${i}` }))
    routes({ 'HEAD /api/file-read': kind(404, 'dir'), 'GET /api/browse-files': () => Response.json({ dirs: [], files }) })
    await expect(loadPreview('/w/d', 's1')).resolves.toMatchObject({ type: 'dir', total: 12, names: files.slice(0, 10).map(f => f.name) })
  })
})

describe('the code', () => {
  const two: ReadingStep[] = ['cd a &&', 'ls'].map((text, n) => ({ title: { k: 's.control' }, lines: [{ n, segs: [{ t: text }] }] }))

  it('has no line numbers', () => {
    const { container } = render(<QueryClientProvider client={new QueryClient()}><Steps steps={two} /></QueryClientProvider>)
    expect([...container.querySelectorAll('[data-testid="approval-code"]')].map(c => c.textContent)).toEqual(['cd a &&', 'ls'])
  })

  it('copies the whole command as sent, and a part of it as selected', () => {
    const { container } = render(<QueryClientProvider client={new QueryClient()}><Steps steps={two} command="cd a && ls" /></QueryClientProvider>)
    const copy = (selected: string) => {
      const spy = vi.spyOn(window, 'getSelection').mockReturnValue({ toString: () => selected } as Selection)
      const setData = vi.fn()
      fireEvent.copy(container.querySelector('[data-testid="approval-code"]')!, { clipboardData: { setData } })
      spy.mockRestore()
      return setData.mock.calls
    }
    expect(copy('cd a &&\nls')).toEqual([['text/plain', 'cd a && ls']])
    expect(copy('cd a')).toEqual([])
  })
})

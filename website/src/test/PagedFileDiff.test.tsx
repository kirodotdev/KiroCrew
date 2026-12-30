/**
 * `components/largeDiff/PagedFileDiff`: the gateway-computed, paged diff view.
 *
 * The client (`api/fileDiff`) is a recorded stand-in answering from `state`,
 * and the Pierre surfaces print the patch text they are handed, so each case
 * reads what the view asked for and what it drew. The W5 views are stand-ins
 * of their module ids. Each case removes the setup's IntersectionObserver
 * stub (which reports every element visible as soon as it is observed), so
 * every hunk mounts and paging goes through the Load more button; the one case
 * about scrolling keeps the stub.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ApiError } from '../api/apiError'
import type { FileDiffHunk, FileDiffHunksPage, FileDiffReason, FileDiffSummary } from '../api/fileDiffTypes'
import type { FileDiffHunksQuery } from '../components/largeDiff/HunkPages'

// Every view here waits on chained queries: the summary, then the hunks page
// it enables, then a lines page or a recovered summary. Each such wait names
// this bound instead of the 1 s default, which a loaded shard can outlast.
const CHAIN = { timeout: 5_000 }

const state = vi.hoisted(() => ({
  summaries: [] as Array<{ params: Record<string, unknown> }>,
  summary: null as unknown as (params: Record<string, unknown>) => FileDiffSummary,
  hunkCalls: [] as Array<[string, number, number]>,
  hunks: [] as FileDiffHunk[],
  lineCalls: [] as Array<[string, string, number, number]>,
  linesFail: false,
  /** Most lines one lines read answers with (the gateway's byte budget). */
  linesCap: Number.POSITIVE_INFINITY,
  /** A line the gateway cut, with its full byte length, named in every lines page holding it. */
  cutLine: null as null | { line: number; bytes: number },
  /** Rejections the next hunks / lines reads answer with, in order. */
  hunkFailures: [] as Error[],
  lineFailures: [] as Error[],
  /** `fetchFileDiffLinePart` calls, and the parts it answers with in order. */
  partCalls: [] as Array<[string, string, number, number]>,
  parts: [] as Array<{ text: string; next: number | null }>,
  /** Rejections the next part reads answer with, in order. */
  partFailures: [] as Error[],
  /** While set, hunk reads wait on it before they answer. */
  hunksGate: null as Promise<void> | null,
  branding: { remoteEditor: '', remoteEditorHost: '' },
  local: false,
  downloads: [] as string[],
}))

vi.mock('../api/fileDiff', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  pollFileDiffSummary: (params: Record<string, unknown>) => {
    state.summaries.push({ params })
    return Promise.resolve(state.summary(params))
  },
  fetchFileDiffHunks: async (diffId: string, start: number, count: number): Promise<FileDiffHunksPage> => {
    state.hunkCalls.push([diffId, start, count])
    if (state.hunksGate) await state.hunksGate
    const failure = state.hunkFailures.shift()
    if (failure) throw failure
    return { hunks: state.hunks.slice(start, start + count), total: state.hunks.length }
  },
  fetchFileDiffLinePart: (diffId: string, side: string, line: number, offset: number) => {
    state.partCalls.push([diffId, side, line, offset])
    const failure = state.partFailures.shift()
    if (failure) return Promise.reject(failure)
    const part = state.parts.shift() ?? { text: '', next: null }
    return Promise.resolve({ start: line, lines: [part.text], total_lines: 10_000, offset, next_offset: part.next })
  },
  fetchFileDiffLines: (diffId: string, side: string, start: number, count: number) => {
    state.lineCalls.push([diffId, side, start, count])
    const failure = state.lineFailures.shift()
    if (failure) return Promise.reject(failure)
    if (state.linesFail) return Promise.reject(new Error('boom'))
    // The gateway's response budget: a page may hold fewer lines than asked.
    const served = Math.min(count, state.linesCap)
    const cut = state.cutLine && state.cutLine.line >= start && state.cutLine.line < start + served ? [state.cutLine] : undefined
    return Promise.resolve({ start, lines: Array.from({ length: served }, (_, i) => `ctx${start + i}`), total_lines: 10_000, ...(cut ? { cut_lines: cut } : {}) })
  },
}))

vi.mock('../pierre', () => ({
  PierrePatch: ({ patch, options }: { patch: string; options?: { hunkSeparators?: string } }) => (
    <pre data-testid="patch" data-separators={options?.hunkSeparators ?? ''}>{patch}</pre>
  ),
  PierreFilePair: (p: { oldFile: { contents: string } | null; newFile: { contents: string } | null; autoLineByLine?: boolean }) => (
    <div data-testid="pair" data-auto={String(!!p.autoLineByLine)}>{p.oldFile?.contents}|{p.newFile?.contents}</div>
  ),
}))


vi.mock('../hooks/useBranding', () => ({ useBranding: () => state.branding }))
vi.mock('../lib/electron', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  canPickFolderNatively: () => Promise.resolve(state.local),
}))
vi.mock('../utils/fileReadUrl', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  downloadFileToDisk: (path: string) => { state.downloads.push(path); return Promise.resolve() },
}))

const { default: PagedFileDiff } = await import('../components/largeDiff/PagedFileDiff')
const { default: HunkList } = await import('../components/largeDiff/HunkList')
const { PAGES_PER_PRESS } = await import('../components/largeDiff/ContextGap')

function hunk(i: number, newStart: number, lines = 1): FileDiffHunk {
  return {
    index: i, old_start: newStart, old_lines: lines, new_start: newStart, new_lines: lines,
    header: `@@ -${newStart},${lines} +${newStart},${lines} @@`, patch: `@@ -${newStart},${lines} +${newStart},${lines} @@\n-old${i}\n+new${i}\n`,
  }
}

function make(over: Partial<FileDiffSummary> = {}): FileDiffSummary {
  return {
    diff_id: 'd1', status: 'modified', kind: 'text', view: 'text', views: ['text'], redacted: false,
    old: { exists: true, size: 10, lines: 500 }, new: { exists: true, size: 10, lines: 500 },
    stats: { additions: 1234, deletions: 5, hunks: 2 },
    ...over,
  }
}

/** The gateway's answer for a `diff_id` whose cache entry is gone. */
function expired(): ApiError {
  return new ApiError(404, 'This diff is no longer available', JSON.stringify({ error: 'This diff is no longer available', code: 'diff_expired' }))
}

const basePicker = () => screen.getByRole('combobox', { name: 'Compare with' })

function mount(props: Partial<React.ComponentProps<typeof PagedFileDiff>> = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <PagedFileDiff path="/repo/big.ts" {...props} />
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  state.summaries.length = 0
  state.hunkCalls.length = 0
  state.lineCalls.length = 0
  state.linesFail = false
  state.linesCap = Number.POSITIVE_INFINITY
  state.cutLine = null
  state.hunkFailures = []
  state.lineFailures = []
  state.partFailures = []
  state.hunksGate = null
  state.hunks = [hunk(0, 10), hunk(1, 100)]
  state.summary = () => make()
  state.branding = { remoteEditor: '', remoteEditorHost: '' }
  state.local = false
  state.downloads.length = 0
  vi.stubGlobal('IntersectionObserver', undefined)
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('PagedFileDiff', () => {
  it('draws each hunk with its header and the summary stats', async () => {
    mount()
    const hunks = await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    expect(hunks).toHaveLength(2)
    expect(within(hunks[0]).getByTestId('patch').textContent).toContain('+new0')
    expect(screen.getByTestId('large-diff-stats').textContent).toContain('+1,234')
    expect(state.summaries[0].params).toMatchObject({ path: '/repo/big.ts', base: 'head' })
  })

  it('asks the summary for the view it opens on', async () => {
    mount({ initialView: 'text' })
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    expect(state.summaries[0].params).toMatchObject({ path: '/repo/big.ts', base: 'head', view: 'text' })
  })

  it('leaves the hidden lines to the gap bar: a hunk draws no second count of them', async () => {
    mount()
    const [first] = await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    // 'line-info', the panel default, draws an "N unmodified lines" row in the patch.
    expect(within(first).getByTestId('patch')).toHaveAttribute('data-separators', 'simple')
  })

  it('fetches the next page of hunks only when asked', async () => {
    state.hunks = Array.from({ length: 150 }, (_, i) => hunk(i, 10 + i * 10))
    mount()
    await waitFor(() => expect(screen.getAllByTestId('large-diff-hunk')).toHaveLength(100), CHAIN)
    expect(state.hunkCalls).toEqual([['d1', 0, 100]])
    fireEvent.click(screen.getByTestId('large-diff-load-more'))
    await waitFor(() => expect(screen.getAllByTestId('large-diff-hunk')).toHaveLength(150), CHAIN)
    expect(state.hunkCalls[1]).toEqual(['d1', 100, 100])
    expect(screen.queryByTestId('large-diff-load-more')).not.toBeInTheDocument()
  })

  it('expands the unchanged lines between two hunks through the lines API', async () => {
    mount()
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    const gaps = screen.getAllByTestId('large-diff-gap')
    // Lines 1-9 before the first hunk, 11-99 between, 101-500 after.
    expect(gaps).toHaveLength(3)
    // Nine hidden lines are fewer than one step, so the one button offers all of them.
    expect(gaps[0].textContent).toContain('Unchanged lines hidden: 9')
    expect(within(gaps[0]).getAllByRole('button').map(el => el.textContent)).toEqual(['Show all hidden lines'])
    // The bar says how many lines are hidden, so "20 more" and "all" read as different amounts.
    expect(gaps[1].textContent).toContain('Unchanged lines hidden: 89')
    fireEvent.click(within(gaps[1]).getByRole('button', { name: 'Show 20 more lines' }))
    await waitFor(() => expect(within(gaps[1]).getByTestId('patch').textContent).toContain(' ctx11\n'), CHAIN)
    expect(gaps[1].textContent).toContain('Unchanged lines hidden: 69')
    expect(state.lineCalls).toEqual([['d1', 'new', 11, 20]])
    expect(within(gaps[1]).getByTestId('patch').textContent).toContain('@@ -11,20 +11,20 @@')
    fireEvent.click(within(gaps[1]).getByRole('button', { name: 'Show all hidden lines' }))
    await waitFor(() => expect(state.lineCalls[1]).toEqual(['d1', 'new', 31, 69]), CHAIN)
    await waitFor(() => expect(within(gaps[1]).queryByRole('button', { name: 'Show 20 more lines' })).not.toBeInTheDocument(), CHAIN)
  })

  it('names the page size and the hidden count on a gap longer than one page', async () => {
    state.summary = () => make({ old: { exists: true, size: 10, lines: 5000 }, new: { exists: true, size: 10, lines: 5000 } })
    mount()
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    // Lines 101-5000 after the last hunk: more than one lines page.
    const last = screen.getAllByTestId('large-diff-gap')[2]
    expect(last.textContent).toContain('Unchanged lines hidden: 4,900')
    fireEvent.click(within(last).getByRole('button', { name: 'Show 2,000 more lines' }))
    await waitFor(() => expect(state.lineCalls).toEqual([['d1', 'new', 101, 2000]]), CHAIN)
  })

  it('says when an expanded context line was cut, with its size and the download', async () => {
    state.cutLine = { line: 15, bytes: 6 * 1024 * 1024 }
    mount()
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    const gap = () => screen.getAllByTestId('large-diff-gap')[1]
    expect(within(gap()).queryByTestId('large-diff-line-cut')).not.toBeInTheDocument()
    fireEvent.click(within(gap()).getByRole('button', { name: 'Show 20 more lines' }))
    const notice = await within(gap()).findByTestId('large-diff-line-cut', {}, CHAIN)
    expect(notice.textContent).toContain('Only the start of this 6.3MB line is shown')
    // The button names the version it saves.
    expect(within(notice).getByTestId('large-diff-line-cut-download').textContent).toBe('Download current file')
  })

  it('reads a gap a press asks for whole, by the lines each page returned', async () => {
    state.linesCap = 30
    mount()
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    const gap = () => screen.getAllByTestId('large-diff-gap')[1]
    // Lines 11-99: 89 hidden lines, one press asks for all of them.
    fireEvent.click(within(gap()).getByRole('button', { name: 'Show all hidden lines' }))
    // The budget cuts each page at 30 lines: the gap asks again after the last
    // line shown until the press's lines are in, so one press shows them all.
    await waitFor(() => expect(state.lineCalls).toEqual([['d1', 'new', 11, 89], ['d1', 'new', 41, 59], ['d1', 'new', 71, 29]]), CHAIN)
    const pageText = () => within(gap()).getAllByTestId('patch').map(p => p.textContent ?? '')
    await waitFor(() => expect(pageText()).toHaveLength(3), CHAIN)
    // Each page is its own surface at its own lines, so no patch string grows with the pages.
    expect(pageText()[0]).toContain('@@ -11,30 +11,30 @@')
    expect(pageText()[1]).toContain('@@ -41,30 +41,30 @@')
    expect(pageText()[1]).toContain(' ctx70\n')
    expect(pageText()[1]).not.toContain(' ctx40\n')
    expect(pageText()[2]).toContain('@@ -71,29 +71,29 @@')
    expect(pageText()[2]).toContain(' ctx99\n')
    expect(within(gap()).queryByRole('button')).not.toBeInTheDocument()
  })

  it('stops one press after a bounded number of pages, leaving the rest to the next', async () => {
    state.linesCap = 1
    mount()
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    const gap = () => screen.getAllByTestId('large-diff-gap')[1]
    fireEvent.click(within(gap()).getByRole('button', { name: 'Show all hidden lines' }))
    await waitFor(() => expect(state.lineCalls).toHaveLength(PAGES_PER_PRESS), CHAIN)
    await waitFor(() => expect(within(gap()).getAllByTestId('patch')).toHaveLength(PAGES_PER_PRESS), CHAIN)
    expect(state.lineCalls).toHaveLength(PAGES_PER_PRESS)
    // The bar stays with the lines still hidden, and the next press goes on after them.
    expect(gap().textContent).toContain(`${89 - PAGES_PER_PRESS}`)
    fireEvent.click(within(gap()).getByRole('button', { name: 'Show all hidden lines' }))
    await waitFor(() => expect(state.lineCalls[PAGES_PER_PRESS]).toEqual(['d1', 'new', 11 + PAGES_PER_PRESS, 89 - PAGES_PER_PRESS]), CHAIN)
  })

  it('starts a gap of another comparison with nothing expanded', async () => {
    // Two cached comparisons of one file whose first hunk ends at a different line:
    // the middle gap is 11-99 in d1 and 21-99 in d2.
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const hunksOf = (list: FileDiffHunk[]) => ({ hunks: list, hasNextPage: false, isPending: false, error: null }) as unknown as FileDiffHunksQuery
    const view = (diffId: string, list: FileDiffHunk[]) => (
      <QueryClientProvider client={qc}>
        <HunkList summary={make({ diff_id: diffId })} hunks={hunksOf(list)} fileName="big.ts" path="/repo/big.ts" options={{}} editor={null} />
      </QueryClientProvider>
    )
    const { rerender } = render(view('d1', [hunk(0, 10), hunk(1, 100)]))
    const gap = () => screen.getAllByTestId('large-diff-gap')[1]
    fireEvent.click(within(gap()).getByRole('button', { name: 'Show 20 more lines' }))
    await waitFor(() => expect(within(gap()).getByTestId('patch').textContent).toContain('@@ -11,20 +11,20 @@'), CHAIN)
    rerender(view('d2', [hunk(0, 10, 11), hunk(1, 100)]))
    expect(within(gap()).queryByTestId('patch')).not.toBeInTheDocument()
    fireEvent.click(within(gap()).getByRole('button', { name: 'Show 20 more lines' }))
    await waitFor(() => expect(within(gap()).getByTestId('patch').textContent).toContain(' ctx21\n'), CHAIN)
    expect(within(gap()).getByTestId('patch').textContent).toContain('@@ -21,20 +21,20 @@')
    // The new comparison read its own gap from its own first line, never d1's offsets.
    expect(state.lineCalls).toEqual([['d1', 'new', 11, 20], ['d2', 'new', 21, 20]])
  })

  it('reads a fresh summary when the tab is re-opened for a newer recorded edit', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const view = (change: string) => (
      <QueryClientProvider client={qc}>
        <PagedFileDiff path="/repo/big.ts" slot="chat-1" initialBase="snapshot" change={change} />
      </QueryClientProvider>
    )
    const { rerender } = render(view('edit-1'))
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    expect(state.summaries).toHaveLength(1)
    // The same mounted body, as the side panel keeps it: only the edit's identity changed.
    rerender(view('edit-2'))
    await waitFor(() => expect(state.summaries).toHaveLength(2), CHAIN)
    expect(state.summaries[1].params).toMatchObject({ base: 'snapshot', slot: 'chat-1', change: 'edit-2' })
  })

  it('goes back to the snapshot base when the tab is re-opened for another recorded edit', async () => {
    // A base picked while the earlier edit was shown would compare the file with
    // git in place of this edit, or of the notice that its snapshot expired.
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const view = (change: string) => (
      <QueryClientProvider client={qc}>
        <PagedFileDiff path="/repo/big.ts" slot="chat-1" initialBase="snapshot" change={change} />
      </QueryClientProvider>
    )
    const { rerender } = render(view('edit-1'))
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    fireEvent.click(basePicker())
    fireEvent.click(await screen.findByRole('option', { name: 'Last commit' }, CHAIN))
    await waitFor(() => expect(state.summaries[state.summaries.length - 1].params).toMatchObject({ base: 'head' }), CHAIN)
    // The same edit focused again keeps the reader's choice.
    rerender(view('edit-1'))
    expect(basePicker()).toHaveTextContent('Last commit')
    rerender(view('edit-2'))
    await waitFor(() => expect(state.summaries[state.summaries.length - 1].params).toMatchObject({ base: 'snapshot', change: 'edit-2' }), CHAIN)
    expect(basePicker()).toHaveTextContent("Before this chat's edit")
  })

  it('says a failed lines read as itself, with a retry', async () => {
    state.linesFail = true
    mount()
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    fireEvent.click(within(screen.getAllByTestId('large-diff-gap')[0]).getByRole('button', { name: 'Show all hidden lines' }))
    expect(await screen.findByTestId('large-diff-lines-error', {}, CHAIN)).toBeInTheDocument()
  })

  it('keeps the in-panel pair when the gateway sent both texts', async () => {
    state.summary = () => make({ small: { original: 'a\n', current: 'b\n' } })
    mount()
    const pair = await screen.findByTestId('pair', {}, CHAIN)
    expect(pair.textContent).toBe('a\n|b\n')
    expect(pair.dataset.auto).toBe('true')
    expect(state.hunkCalls).toEqual([])
  })

  it('shows both versions of a changed image side by side', async () => {
    state.summary = () => make({ kind: 'image', view: 'media', views: ['media'] })
    mount({ path: '/repo/a.png' })
    const sides = await screen.findByTestId('media-sides', {}, CHAIN)
    const imgs = [...sides.querySelectorAll('img')].map(img => [img.alt, img.getAttribute('src')])
    expect(imgs).toEqual([
      ['Before', expect.stringContaining('side=old')],
      ['After', expect.stringContaining('side=new')],
    ])
    expect(screen.queryByTestId('large-diff-reason')).toBeNull()
    // Line counts mean nothing for a picture: no "+0 -0" in the header.
    expect(screen.queryByTestId('large-diff-stats')).toBeNull()
  })

  it('names a PDF side whose frame loaded the gateway\'s JSON refusal instead of the file', async () => {
    state.summary = () => make({ kind: 'pdf', view: 'media', views: ['extracted', 'media'] })
    mount({ path: '/repo/a.pdf' })
    await screen.findByTestId('media-sides', {}, CHAIN)
    const frame = screen.getByTestId('media-side-old').querySelector('iframe')!
    // A load with a PDF is no failure; a load of a `diff_expired` JSON answer is.
    Object.defineProperty(frame, 'contentDocument', { configurable: true, get: () => ({ contentType: 'application/pdf' }) })
    fireEvent.load(frame)
    expect(screen.queryByTestId('media-side-failed-old')).toBeNull()
    Object.defineProperty(frame, 'contentDocument', { configurable: true, get: () => ({ contentType: 'application/json' }) })
    fireEvent.load(frame)
    expect(screen.getByTestId('media-side-failed-notice-old')).toHaveTextContent('This version could not be shown.')
    expect(screen.getByTestId('media-side-new').querySelector('iframe')).not.toBeNull()
  })

  it('leaves out the side an added media file does not have, and names a side that fails to load', async () => {
    state.summary = () => make({ kind: 'video', view: 'media', views: ['media'], old: { exists: false, size: 0 } })
    mount({ path: '/repo/a.mp4' })
    await screen.findByTestId('media-sides', {}, CHAIN)
    expect(screen.queryByTestId('media-side-old')).toBeNull()
    const video = screen.getByTestId('media-side-new').querySelector('video')!
    fireEvent.error(video)
    expect(screen.getByTestId('media-side-failed-new')).toHaveTextContent('This version could not be shown.')
    // The shared error surface, so a screen reader hears it.
    expect(screen.getByTestId('media-side-failed-notice-new')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('media-side-retry-new'))
    expect(await screen.findByTestId('media-side-new', {}, CHAIN)).toContainElement(document.querySelector('video'))
    expect(screen.queryByTestId('media-side-failed-new')).toBeNull()
  })

  it('mounts a failed media side again once the one automatic recovery has run, with no click', async () => {
    state.summary = () => make({ kind: 'video', view: 'media', views: ['media'], old: { exists: false, size: 0 } })
    mount({ path: '/repo/a.mp4' })
    await screen.findByTestId('media-sides', {}, CHAIN)
    fireEvent.error(screen.getByTestId('media-side-new').querySelector('video')!)
    // The summary names the same content-addressed id after the recovery, so the failed
    // url alone would keep the notice; the side is cleared and mounted again instead.
    await waitFor(() => expect(screen.queryByTestId('media-side-failed-new')).toBeNull())
    expect(screen.getByTestId('media-side-new').querySelector('video')).not.toBeNull()
  })

  it('mounts both sides of a modified image again after the one automatic recovery', async () => {
    state.summary = () => make({ kind: 'image', view: 'media', views: ['media'] })
    mount({ path: '/repo/a.png' })
    await screen.findByTestId('media-sides', {}, CHAIN)
    // Both blob reads fail together when the entry was evicted.
    fireEvent.error(screen.getByTestId('media-side-old').querySelector('img')!)
    fireEvent.error(screen.getByTestId('media-side-new').querySelector('img')!)
    await waitFor(() => {
      expect(screen.queryByTestId('media-side-failed-old')).toBeNull()
      expect(screen.queryByTestId('media-side-failed-new')).toBeNull()
    })
    expect(screen.getByTestId('media-side-old').querySelector('img')).not.toBeNull()
    expect(screen.getByTestId('media-side-new').querySelector('img')).not.toBeNull()
  })

  it('draws the cells of a csv as the hunk list', async () => {
    state.summary = () => make({ kind: 'csv', view: 'cells', views: ['cells', 'text'] })
    mount({ path: '/repo/a.csv' })
    expect(await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)).toHaveLength(2)
  })

  it('shows a loading state while the first page of hunks is read', async () => {
    let open = () => {}
    state.hunksGate = new Promise<void>(resolve => { open = resolve })
    mount()
    expect(await screen.findByTestId('large-diff-hunks-loading', {}, CHAIN)).toHaveTextContent('Loading changes…')
    open()
    expect(await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)).toHaveLength(2)
    expect(screen.queryByTestId('large-diff-hunks-loading')).not.toBeInTheDocument()
  })

  it('says a hunk is loading until its patch mounts, never an empty slot', async () => {
    // An observer that reports only when the test says so: the hunk stays
    // outside the viewport margin until then.
    const callbacks: IntersectionObserverCallback[] = []
    class HeldObserver {
      constructor(callback: IntersectionObserverCallback) { callbacks.push(callback) }
      observe() {}
      disconnect() {}
    }
    vi.stubGlobal('IntersectionObserver', HeldObserver)
    mount()
    const hunks = await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    const slot = within(hunks[0]).getByTestId('large-diff-hunk-placeholder')
    expect(slot).toHaveTextContent('Loading changes…')
    expect(slot.querySelectorAll('[data-slot="skeleton"]').length).toBeGreaterThan(0)
    expect(within(hunks[0]).queryByTestId('patch')).not.toBeInTheDocument()
    act(() => {
      for (const report of callbacks) report([{ isIntersecting: true } as IntersectionObserverEntry], {} as IntersectionObserver)
    })
    expect(within(hunks[0]).getByTestId('patch').textContent).toContain('+new0')
    expect(within(hunks[0]).queryByTestId('large-diff-hunk-placeholder')).not.toBeInTheDocument()
  })

  it('recomputes an expired diff and reads its hunks again, even under the same diff_id', async () => {
    state.hunkFailures = [expired()]
    mount()
    expect(await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)).toHaveLength(2)
    expect(state.summaries).toHaveLength(2)
    expect(state.hunkCalls).toEqual([['d1', 0, 100], ['d1', 0, 100]])
  })

  it('recovers an expired diff from the retry once the automatic attempt is spent', async () => {
    state.hunkFailures = [expired(), expired()]
    mount()
    // The second read starts only after the automatic recovery reset the pages,
    // so the notice found after it is the one that read left.
    await waitFor(() => expect(state.hunkCalls).toHaveLength(2), CHAIN)
    const notice = await screen.findByTestId('large-diff-hunks-error', {}, CHAIN)
    expect(state.summaries).toHaveLength(2)
    fireEvent.click(within(notice).getByRole('button', { name: 'Try again' }))
    expect(await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)).toHaveLength(2)
    expect(state.summaries).toHaveLength(3)
  })

  it('recomputes an expired diff when a context read finds it gone', async () => {
    state.lineFailures = [expired()]
    mount()
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    fireEvent.click(within(screen.getAllByTestId('large-diff-gap')[1]).getByRole('button', { name: 'Show 20 more lines' }))
    await waitFor(() => expect(within(screen.getAllByTestId('large-diff-gap')[1]).getByTestId('patch').textContent).toContain(' ctx11\n'), CHAIN)
    expect(state.summaries).toHaveLength(2)
    expect(state.lineCalls).toEqual([['d1', 'new', 11, 20], ['d1', 'new', 11, 20]])
    expect(screen.queryByTestId('large-diff-lines-error')).not.toBeInTheDocument()
  })

  it('says a cut line as itself, with the file download', async () => {
    state.hunks = [{ ...hunk(0, 10), line_cut: true, line_bytes: 600 * 1024 * 1024 }, hunk(1, 100)]
    mount()
    const [first, second] = await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    const note = within(first).getByTestId('large-diff-line-cut')
    expect(note).toHaveTextContent(/^Only the start of this .+ line is shown\./)
    expect(within(second).queryByTestId('large-diff-line-cut')).not.toBeInTheDocument()
    fireEvent.click(within(note).getByTestId('large-diff-line-cut-download'))
    expect(state.downloads).toEqual(['/repo/big.ts'])
  })

  it('reads the rest of a cut line part by part, from the side that holds it', async () => {
    const MiB = 1024 * 1024
    const removed: FileDiffHunk = { ...hunk(0, 7), new_lines: 0, header: '@@ -7 +6,0 @@', line_cut: true, line_bytes: 9 * MiB, line_next_offset: 4 * MiB }
    const added: FileDiffHunk = { ...hunk(1, 7), old_lines: 0, header: '@@ -6,0 +7 @@', line_cut: true, line_bytes: 9 * MiB, line_next_offset: 4 * MiB - 1 }
    state.hunks = [removed, added]
    state.partCalls = []
    state.parts = [{ text: 'middle', next: 8 * MiB - 1 }, { text: 'NEW-edit', next: null }]
    mount()
    const [, second] = await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    fireEvent.click(within(second).getByTestId('large-diff-line-part-next'))
    expect(await within(second).findByText('middle', {}, CHAIN)).toBeInTheDocument()
    fireEvent.click(within(second).getByTestId('large-diff-line-part-next'))
    expect(await within(second).findByText('NEW-edit', {}, CHAIN)).toBeInTheDocument()
    // The part replaces the one before it, and at the line's end there is nothing more to read.
    expect(within(second).queryByText('middle')).not.toBeInTheDocument()
    expect(within(second).getByTestId('large-diff-line-part')).toHaveAttribute('data-to', String(9 * MiB))
    expect(within(second).queryByTestId('large-diff-line-part-next')).not.toBeInTheDocument()
    expect(state.partCalls).toEqual([['d1', 'new', 7, 4 * MiB - 1], ['d1', 'new', 7, 8 * MiB - 1]])
    const [first] = screen.getAllByTestId('large-diff-hunk')
    fireEvent.click(within(first).getByTestId('large-diff-line-part-next'))
    await waitFor(() => expect(state.partCalls[2]).toEqual(['d1', 'old', 7, 4 * MiB]))
    // The part follows the line's start, and wears its own side's tint: new is green, old red.
    const body = within(second).getByTestId('large-diff-hunk-cut-body')
    const part = within(second).getByTestId('large-diff-line-part')
    expect(body.compareDocumentPosition(part) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(part.querySelector('pre')).toHaveAttribute('data-tint', 'new')
    expect(part.querySelector('pre')?.className).toContain('bg-ok-subtle')
    expect(await within(first).findByTestId('large-diff-line-part', {}, CHAIN)).toBeInTheDocument()
    expect(within(first).getByTestId('large-diff-line-part').querySelector('pre')?.className).toContain('bg-danger-subtle')
  })

  it('starts the cut line of another comparison with no part of the one before', async () => {
    // Two cached comparisons, each with a cut line in hunk 0: the card is kept, the notice is not.
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const cut = (offset: number): FileDiffHunk => ({ ...hunk(0, 7), line_cut: true, line_bytes: 200, line_next_offset: offset })
    const hunksOf = (list: FileDiffHunk[]) => ({ hunks: list, hasNextPage: false, isPending: false, error: null }) as unknown as FileDiffHunksQuery
    const view = (diffId: string, offset: number) => (
      <QueryClientProvider client={qc}>
        <HunkList summary={make({ diff_id: diffId })} hunks={hunksOf([cut(offset)])} fileName="big.ts" path="/repo/big.ts" options={{}} editor={null} />
      </QueryClientProvider>
    )
    state.partCalls = []
    state.parts = [{ text: 'tail-of-d1', next: null }]
    const { rerender } = render(view('d1', 64))
    fireEvent.click(screen.getByTestId('large-diff-line-part-next'))
    expect(await screen.findByText('tail-of-d1', {}, CHAIN)).toBeInTheDocument()
    expect(screen.queryByTestId('large-diff-line-part-next')).not.toBeInTheDocument()
    rerender(view('d2', 64))
    expect(screen.queryByText('tail-of-d1')).not.toBeInTheDocument()
    expect(screen.queryByTestId('large-diff-line-part')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('large-diff-line-part-next'))
    await waitFor(() => expect(state.partCalls).toEqual([['d1', 'new', 7, 64], ['d2', 'new', 7, 64]]), CHAIN)
  })

  it('opens each next part at its first byte, not where the reader left the box scrolled', async () => {
    const MiB = 1024 * 1024
    state.hunks = [{ ...hunk(0, 7), old_lines: 0, line_cut: true, line_bytes: 9 * MiB, line_next_offset: 4 * MiB }]
    state.partCalls = []
    state.parts = [{ text: 'first-part', next: 8 * MiB }, { text: 'second-part', next: null }]
    mount()
    const [first] = await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    fireEvent.click(within(first).getByTestId('large-diff-line-part-next'))
    expect(await within(first).findByText('first-part', {}, CHAIN)).toBeInTheDocument()
    const box = within(first).getByTestId('large-diff-line-part').querySelector('pre') as HTMLElement
    box.scrollTop = 120
    expect(box.scrollTop).toBe(120)
    fireEvent.click(within(first).getByTestId('large-diff-line-part-next'))
    expect(await within(first).findByText('second-part', {}, CHAIN)).toBeInTheDocument()
    expect(within(first).getByTestId('large-diff-line-part').querySelector('pre')).toBe(box)
    expect(box.scrollTop).toBe(0)
  })

  it('fades the lower edge of a part that scrolls, so more text below the fold is signalled', async () => {
    state.hunks = [{ ...hunk(0, 7), old_lines: 0, line_cut: true, line_bytes: 200, line_next_offset: 64 }]
    state.partCalls = []
    state.parts = [{ text: 'tall-part', next: null }]
    const proto = HTMLElement.prototype
    const saved = { sh: Object.getOwnPropertyDescriptor(proto, 'scrollHeight'), ch: Object.getOwnPropertyDescriptor(proto, 'clientHeight') }
    // A part box 600 px tall of content in a 240 px box: jsdom has no layout of its own.
    Object.defineProperty(proto, 'scrollHeight', { configurable: true, get: () => 600 })
    Object.defineProperty(proto, 'clientHeight', { configurable: true, get: () => 240 })
    try {
      mount()
      const [first] = await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
      fireEvent.click(within(first).getByTestId('large-diff-line-part-next'))
      expect(await within(first).findByText('tall-part', {}, CHAIN)).toBeInTheDocument()
      const box = within(first).getByTestId('large-diff-line-part').querySelector('pre')
      await waitFor(() => expect(box?.className).toContain('mask-image'))
    } finally {
      if (saved.sh) Object.defineProperty(proto, 'scrollHeight', saved.sh); else delete (proto as unknown as Record<string, unknown>).scrollHeight
      if (saved.ch) Object.defineProperty(proto, 'clientHeight', saved.ch); else delete (proto as unknown as Record<string, unknown>).clientHeight
    }
  })

  it('draws the part of an unchanged cut line with no tint, so context is not shown as added', async () => {
    state.hunks = [{ ...hunk(0, 7), old_lines: 3, new_lines: 3, line_cut: true, line_bytes: 200, line_next_offset: 64 }]
    state.partCalls = []
    state.parts = [{ text: 'context-rest', next: null }]
    mount()
    const [first] = await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    fireEvent.click(within(first).getByTestId('large-diff-line-part-next'))
    expect(await within(first).findByText('context-rest', {}, CHAIN)).toBeInTheDocument()
    const box = within(first).getByTestId('large-diff-line-part').querySelector('pre')
    expect(box).toHaveAttribute('data-tint', 'none')
    expect(box?.className).not.toContain('bg-ok-subtle')
    expect(box?.className).not.toContain('bg-danger-subtle')
  })

  it('recomputes an expired diff when a part of a cut line finds it gone, and reads the part on the next press', async () => {
    state.hunks = [{ ...hunk(0, 7), line_cut: true, line_bytes: 200, line_next_offset: 64 }, hunk(1, 100)]
    state.partCalls = []
    state.partFailures = [expired()]
    state.parts = [{ text: 'rest-after-recovery', next: null }]
    mount()
    const [first] = await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    fireEvent.click(within(first).getByTestId('large-diff-line-part-next'))
    // The summary and the pages are read again; the notice of the rebuilt entry starts over.
    await waitFor(() => expect(state.summaries).toHaveLength(2), CHAIN)
    const [again] = await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    fireEvent.click(await within(again).findByTestId('large-diff-line-part-next', {}, CHAIN))
    expect(await screen.findByText('rest-after-recovery', {}, CHAIN)).toBeInTheDocument()
    expect(state.partCalls).toEqual([['d1', 'new', 7, 64], ['d1', 'new', 7, 64]])
  })

  it('offers no download of a cut line in a recorded chat edit: the file on disk is not the side on screen', async () => {
    state.hunks = [{ ...hunk(0, 10), line_cut: true, line_bytes: 600 * 1024 * 1024 }, hunk(1, 100)]
    mount({ slot: 'chat-1', initialBase: 'snapshot' })
    const [first] = await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    expect(within(first).getByTestId('large-diff-line-cut')).toBeInTheDocument()
    expect(within(first).queryByTestId('large-diff-line-cut-download')).not.toBeInTheDocument()
  })

  it('offers no download on a cut segment that only removes a line: the current file does not hold it', async () => {
    const removed: FileDiffHunk = { ...hunk(0, 1), new_lines: 0, header: '@@ -1 +0,0 @@', line_cut: true, line_bytes: 5 * 1024 * 1024 }
    const added: FileDiffHunk = { ...hunk(1, 1), old_lines: 0, header: '@@ -1,0 +1 @@', line_cut: true, line_bytes: 5 * 1024 * 1024 }
    state.hunks = [removed, added]
    mount()
    const [first, second] = await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    expect(within(first).getByTestId('large-diff-line-cut')).toBeInTheDocument()
    expect(within(first).queryByTestId('large-diff-line-cut-download')).not.toBeInTheDocument()
    expect(within(second).getByTestId('large-diff-line-cut-download')).toBeInTheDocument()
  })

  it('keeps a cut line in a box of a few rows, so the segment after it stays in reach', async () => {
    state.hunks = [{ ...hunk(0, 10), line_cut: true, line_bytes: 5 * 1024 * 1024 }, hunk(1, 100)]
    mount()
    const [first, second] = await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    const box = within(first).getByTestId('large-diff-hunk-cut-body')
    expect(box).toHaveStyle({ maxHeight: '240px' })
    expect(box).toHaveClass('overflow-auto')
    expect(within(box).getByTestId('patch').textContent).toContain('+new0')
    // A hunk with no cut line is drawn at its own height.
    expect(within(second).queryByTestId('large-diff-hunk-cut-body')).not.toBeInTheDocument()
    expect(within(second).getByTestId('patch')).toBeInTheDocument()
  })

  it('says a change of the executable bit alone, never as no changes', async () => {
    state.hunks = []
    state.summary = () => make({
      old: { exists: true, size: 8, mode: '100644' },
      new: { exists: true, size: 8, mode: '100755' },
      same_bytes: true,
      stats: { additions: 0, deletions: 0, hunks: 0 },
    })
    mount()
    expect(await screen.findByTestId('large-diff-mode-change', {}, CHAIN)).toHaveTextContent('File mode changed from 100644 to 100755.')
    expect(screen.queryByTestId('large-diff-clean')).not.toBeInTheDocument()
  })

  it.each([
    ['over the pair budget', undefined],
    ['inside the pair budget', { original: 'token = [REDACTED]\n', current: 'token = [REDACTED]\n' }],
  ])('says a changed file whose served sides draw nothing has a change it cannot show (%s)', async (_where, small) => {
    // A rotated credential: the raw files differ, both masked sides read the same.
    state.hunks = []
    state.summary = () => make({ redacted: true, stats: { additions: 0, deletions: 0, hunks: 0 }, ...(small ? { small } : {}) })
    mount()
    expect(await screen.findByTestId('large-diff-change-not-shown', {}, CHAIN)).toHaveTextContent("Git reports a change to this file that the diff view can't show")
    expect(screen.queryByTestId('large-diff-hunk')).not.toBeInTheDocument()
    expect(screen.queryByTestId('large-diff-clean')).not.toBeInTheDocument()
  })

  it.each([
    ['a pass that replaced nothing', 0, false],
    ['an older gateway that sends no count', undefined, false],
    ['a pass that replaced a value', 2, true],
  ])('says credentials are hidden only after %s', async (_case, count, shown) => {
    state.summary = () => make({ redacted: true, ...(count === undefined ? {} : { redacted_count: count }) })
    mount()
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    expect(screen.queryByText('Credentials hidden') !== null).toBe(shown)
  })

  it.each([
    ['over the pair budget', undefined],
    ['inside the pair budget', { original: 'a\n', current: 'a\n' }],
  ])('keeps the change-not-shown notice beside a mode change when the bytes differ (%s)', async (_where, small) => {
    // LF to CRLF and the executable bit: both served sides fold to the same text.
    state.hunks = []
    state.summary = () => make({
      old: { exists: true, size: 4, mode: '100644' },
      new: { exists: true, size: 5, mode: '100755' },
      stats: { additions: 0, deletions: 0, hunks: 0 },
      ...(small ? { small } : {}),
    })
    mount()
    expect(await screen.findByTestId('large-diff-mode-change', {}, CHAIN)).toBeInTheDocument()
    expect(await screen.findByTestId('large-diff-change-not-shown', {}, CHAIN)).toBeInTheDocument()
  })

  it('draws a pair whose sides differ, whatever its hunk count says', async () => {
    state.summary = () => make({ stats: { additions: 0, deletions: 0, hunks: 0 }, small: { original: 'a\n', current: 'b\n' } })
    mount()
    await vi.waitFor(() => expect(screen.getByTestId('large-diff')).toBeInTheDocument(), CHAIN)
    await vi.waitFor(() => expect(screen.queryByTestId('large-diff-loading')).not.toBeInTheDocument(), CHAIN)
    expect(screen.queryByTestId('large-diff-change-not-shown')).not.toBeInTheDocument()
  })

  it.each([
    ['added', { exists: false, size: 0 }, { exists: true, size: 0 }, 'untracked'],
    ['added to the index', { exists: false, size: 0 }, { exists: true, size: 0 }, 'modified'],
    ['deleted', { exists: true, size: 0 }, { exists: false, size: 0 }, 'modified'],
    ['added as a zero-byte SVG', { exists: false, size: 0 }, { exists: true, size: 0 }, 'untracked', { kind: 'svg', view: 'media', views: ['media', 'text'] }],
    ['deleted as a zero-byte SVG', { exists: true, size: 0 }, { exists: false, size: 0 }, 'modified', { kind: 'svg', view: 'media', views: ['media', 'text'] }],
  ] as const)('says an empty file %s is empty, never a blank body', async (side, oldSide, newSide, status, shape) => {
    state.hunks = []
    state.summary = () => make({
      status,
      old: oldSide,
      new: newSide,
      stats: { additions: 0, deletions: 0, hunks: 0 },
      ...(shape ? { ...shape, views: [...shape.views] } : { small: { original: '', current: '' } }),
    })
    mount()
    const note = await screen.findByTestId('large-diff-empty-file', {}, CHAIN)
    expect(note).toHaveTextContent('Empty file')
    expect(note).toHaveAttribute('data-side', side.startsWith('deleted') ? 'deleted' : 'added')
    expect(screen.queryByTestId('large-diff-change-not-shown')).not.toBeInTheDocument()
  })

  it.each([
    ['not_found', 'base_missing', 'large-diff-choose-base'],
    ['not_edited', 'base_missing', 'large-diff-choose-base'],
    ['invalid_base', 'base_missing', 'large-diff-choose-base'],
    ['access_denied', '', 'large-diff-retry'],
    ['unc_path_refused', '', 'large-diff-retry'],
    ['transcript_unreadable', '', 'large-diff-retry'],
    ['something_new', '', 'large-diff-retry'],
  ])('says why a summary request failed with the code %s, not only that it did', async (code, reason, action) => {
    state.summary = () => { throw new ApiError(code === 'not_found' ? 404 : 400, code, JSON.stringify({ error: code, code })) }
    mount()
    const notice = await screen.findByTestId('large-diff-reason', {}, CHAIN)
    expect(notice).toHaveAttribute('data-reason', reason)
    expect(within(notice).getByTestId(action)).toBeInTheDocument()
  })

  it('says a refused revision name was refused, not that it names nothing', async () => {
    // The gateway refuses a name over 255 characters before git reads it, so a
    // tag of that length may exist: the sentence names the limit instead.
    const tag = `refs/tags/${'v'.repeat(246)}`
    state.summary = () => { throw new ApiError(400, 'invalid_base', JSON.stringify({ error: 'unknown base', code: 'invalid_base' })) }
    mount({ initialBase: `ref:${tag}` })
    const notice = await screen.findByTestId('large-diff-reason', {}, CHAIN)
    expect(within(notice).getByTestId('large-diff-reason-notice')).toHaveTextContent('This revision name is not accepted: a name can have at most 255 characters.')
    expect(notice.textContent).not.toContain('No commit, branch or tag is named')
  })

  it('says a clean file has no changes', async () => {
    state.summary = () => make({ status: 'clean' })
    mount()
    expect(await screen.findByTestId('large-diff-clean', {}, CHAIN)).toBeInTheDocument()
  })

  const ACTIONS: Array<[FileDiffReason, string]> = [
    ['timeout', 'large-diff-retry'],
    ['unreadable', 'large-diff-retry'],
    ['unsafe_repo_driver', 'large-diff-download'],
    ['too_large', 'large-diff-download'],
    ['unsupported', 'large-diff-download'],
    ['not_git', 'large-diff-choose-base'],
    ['base_missing', 'large-diff-choose-base'],
    ['snapshot_expired', 'large-diff-choose-base'],
  ]
  it.each(ACTIONS)('says %s as itself with its action', async (reason, action) => {
    state.summary = () => make({ status: 'error', reason, reason_detail: 'gateway detail' })
    mount()
    const notice = await screen.findByTestId('large-diff-reason', {}, CHAIN)
    expect(notice.dataset.reason).toBe(reason)
    // The main read failed, so there is no diff: blocking, whatever the action.
    expect(within(notice).getByTestId('large-diff-reason-notice')).toHaveAttribute('role', 'alert')
    expect(notice.textContent).not.toContain('The diff could not be computed.')
    // The gateway's code picks the sentence and stays on the element for a bug
    // report. Only a repository driver's name is drawn: the reader set it up.
    expect(notice.dataset.detail).toBe('gateway detail')
    expect(notice.textContent?.includes('gateway detail')).toBe(reason === 'unsafe_repo_driver')
    fireEvent.click(within(notice).getByTestId(action))
    if (action === 'large-diff-retry') await waitFor(() => expect(state.summaries.length).toBe(2), CHAIN)
    if (action === 'large-diff-download') expect(state.downloads).toEqual(['/repo/big.ts'])
    if (action === 'large-diff-choose-base') expect(document.activeElement).toBe(basePicker())
  })

  it.each([
    ['unknown_ref', 'ref:release-2024', 'No commit, branch or tag is named “release-2024”.'],
    ['invalid_ref', 'ref:release-2024', 'No commit, branch or tag is named “release-2024”.'],
    ['unmerged', 'index', 'This file is in the middle of a merge and has no staged copy to compare with.'],
    ['still_changing', 'snapshot', 'The chat is still editing this file. Try again when it finishes.'],
    ['no_snapshot', 'snapshot', 'This chat kept no whole copy of the file from before its edit.'],
    ['not_edited', 'snapshot', 'This chat kept no whole copy of the file from before its edit.'],
    ['', 'ref:main', 'This file is not in what you chose to compare with.'],
  ] as const)('says why the base is missing (%s) in a sentence, never as a code', async (detail, base, sentence) => {
    state.summary = () => make({ status: 'error', reason: 'base_missing', ...(detail ? { reason_detail: detail } : {}) })
    mount({ initialBase: base, slot: 'chat-1' })
    const notice = await screen.findByTestId('large-diff-reason', {}, CHAIN)
    expect(within(notice).getByTestId('large-diff-reason-notice')).toHaveTextContent(sentence)
    if (detail) expect(notice.textContent).not.toContain(detail)
    expect(within(notice).getByTestId('large-diff-choose-base')).toHaveTextContent('Compare with something else')
  })

  it('draws the recorded pair when the snapshot base has no whole sides, around its notice', async () => {
    state.summary = () => make({ status: 'error', reason: 'base_missing', reason_detail: 'no_snapshot' })
    const recorded = vi.fn((notice: React.ReactNode) => <div data-testid="recorded-pair">{notice}</div>)
    mount({ slot: 'chat-1', initialBase: 'snapshot', recorded })
    const drawn = await screen.findByTestId('recorded-pair', {}, CHAIN)
    // The notice is handed over for the record that holds no pair either.
    expect(within(drawn).getByTestId('large-diff-reason').dataset.reason).toBe('base_missing')
    // The header still names the file and offers the other bases.
    expect(screen.getByText('big.ts')).toBeInTheDocument()
    expect(basePicker()).toHaveTextContent("Before this chat's edit")
  })

  it('keeps the reason notice for another reason, another base, or no recorded view', async () => {
    const recorded = vi.fn(() => <div data-testid="recorded-pair" />)
    const cases: Array<[Partial<FileDiffSummary>, Partial<React.ComponentProps<typeof PagedFileDiff>>]> = [
      [{ status: 'error', reason: 'base_missing', reason_detail: 'not_edited' }, { slot: 'chat-1', initialBase: 'snapshot', recorded }],
      [{ status: 'error', reason: 'snapshot_expired' }, { slot: 'chat-1', initialBase: 'snapshot', recorded }],
      [{ status: 'error', reason: 'base_missing', reason_detail: 'no_snapshot' }, { slot: 'chat-1', initialBase: 'head', recorded }],
      [{ status: 'error', reason: 'base_missing', reason_detail: 'no_snapshot' }, { slot: 'chat-1', initialBase: 'snapshot' }],
    ]
    for (const [summary, props] of cases) {
      state.summary = () => make(summary)
      mount(props)
      expect(await screen.findByTestId('large-diff-reason', {}, CHAIN)).toBeInTheDocument()
      expect(screen.queryByTestId('recorded-pair')).not.toBeInTheDocument()
      cleanup()
    }
    expect(recorded).not.toHaveBeenCalled()
  })

  it('offers the snapshot base only with a chat, and asks for it', async () => {
    mount()
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    fireEvent.click(basePicker())
    expect(await screen.findByRole('option', { name: 'Last commit' }, CHAIN)).toBeInTheDocument()
    // The options are Git's words: each is one a first-time reader can pick, and
    // a tip beside the menu says what they mean.
    expect(screen.getByRole('option', { name: 'Staged changes' })).toBeInTheDocument()
    expect(screen.getByRole('option', { name: 'Another commit or branch…' })).toBeInTheDocument()
    expect(screen.getByTestId('large-diff-base-hint')).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: "Before this chat's edit" })).not.toBeInTheDocument()
    cleanup()
    mount({ slot: 'chat-1', initialBase: 'snapshot' })
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    expect(state.summaries[state.summaries.length - 1].params).toMatchObject({ base: 'snapshot', slot: 'chat-1' })
    expect(basePicker()).toHaveTextContent("Before this chat's edit")
  })

  it('compares with a named commit and refuses an option-shaped one', async () => {
    mount()
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    fireEvent.click(basePicker())
    fireEvent.click(await screen.findByRole('option', { name: 'Another commit or branch…' }, CHAIN))
    const input = screen.getByTestId('large-diff-ref')
    fireEvent.change(input, { target: { value: '--output=/x' } })
    expect(screen.getByRole('button', { name: 'Compare' })).toBeDisabled()
    fireEvent.change(input, { target: { value: 'main~2' } })
    fireEvent.click(screen.getByRole('button', { name: 'Compare' }))
    await waitFor(() => expect(state.summaries[state.summaries.length - 1].params).toMatchObject({ base: 'ref:main~2' }), CHAIN)
    // A narrow pane wraps the commit field onto its own row; nothing pins its width.
    expect(screen.getByTestId('large-diff-base-picker').className).toContain('flex-wrap')
    expect(screen.getByTestId('large-diff-ref-form').className).toContain('flex-1')
    expect(input.className).not.toMatch(/\bw-\[/)
  })

  it('opens the current file at each hunk in the remote editor', async () => {
    state.branding = { remoteEditor: 'kiro', remoteEditorHost: 'dev-box' }
    mount()
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    expect(screen.getByTestId('large-diff-open-editor').getAttribute('href')).toBe('kiro://vscode-remote/ssh-remote+dev-box/repo/big.ts:10')
    const lines = screen.getAllByTestId('large-diff-open-line')
    expect(lines.map(a => a.getAttribute('href'))).toEqual([
      'kiro://vscode-remote/ssh-remote+dev-box/repo/big.ts:10',
      'kiro://vscode-remote/ssh-remote+dev-box/repo/big.ts:100',
    ])
    expect(lines[1].getAttribute('aria-label')).toBe('Open line 100 in Kiro IDE')
    // The icon alone says nothing: the line it opens is drawn beside it.
    expect(lines.map(a => a.textContent)).toEqual(['10', '100'])
  })

  it('opens an inline pair at its first changed line, not at the top of the file', async () => {
    state.local = true
    state.summary = () => make({ small: { original: 'a\nb\nc\nd\n', current: 'a\nb\nX\nd\n' } })
    mount({ path: '/repo/big.ts' })
    await waitFor(() => expect(screen.getByTestId('large-diff-open-editor').getAttribute('href')).toBe('kiro://file/repo/big.ts:3'), CHAIN)
  })

  it('opens at the top of the file when a credential was replaced, since the lines may be renumbered', async () => {
    state.local = true
    state.summary = () => make({ redacted: true, redacted_count: 1 })
    mount({ path: '/repo/big.ts' })
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    expect(screen.getByTestId('large-diff-open-editor').getAttribute('href')).toBe('kiro://file/repo/big.ts:1')
    expect(screen.queryByTestId('large-diff-open-line')).not.toBeInTheDocument()
  })

  it('opens a recorded chat edit at the top of the file, since the file on disk may have moved on', async () => {
    state.local = true
    mount({ path: '/repo/big.ts', slot: 'chat-1', initialBase: 'snapshot' })
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    expect(screen.getByTestId('large-diff-open-editor').getAttribute('href')).toBe('kiro://file/repo/big.ts:1')
    expect(screen.queryByTestId('large-diff-open-line')).not.toBeInTheDocument()
  })

  it('opens a formatted view at the top of the file, never at a line it renumbered', async () => {
    state.local = true
    state.summary = () => make({ kind: 'json', view: 'pretty', views: ['pretty', 'text'] })
    mount({ path: '/repo/big.ts' })
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    expect(screen.getByTestId('large-diff-open-editor').getAttribute('href')).toBe('kiro://file/repo/big.ts:1')
    expect(screen.queryByTestId('large-diff-open-line')).not.toBeInTheDocument()
  })

  it('opens locally in Kiro IDE when the gateway runs on this machine and no remote editor is set', async () => {
    state.local = true
    mount()
    await waitFor(() => expect(screen.getByTestId('large-diff-open-editor').getAttribute('href')).toBe('kiro://file/repo/big.ts:10'), CHAIN)
  })

  it('shows no editor action when no link can be built, or the file is deleted', async () => {
    mount()
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    expect(screen.queryByTestId('large-diff-open-editor')).not.toBeInTheDocument()
    expect(screen.queryByTestId('large-diff-open-line')).not.toBeInTheDocument()
    cleanup()
    state.branding = { remoteEditor: 'vscode', remoteEditorHost: 'dev-box' }
    state.summary = () => make({ new: { exists: false, size: 0 } })
    mount()
    await screen.findAllByTestId('large-diff-hunk', {}, CHAIN)
    expect(screen.queryByTestId('large-diff-open-editor')).not.toBeInTheDocument()
    expect(screen.queryByTestId('large-diff-open-line')).not.toBeInTheDocument()
  })
})

/**
 * The file panel's diff mode picks its engine from the gateway's answer: a
 * pair small enough for the in-panel renderer keeps today's Pierre pair (and,
 * clean and whole, names the file so an over-budget pair is diffed by the
 * gateway), while `reason: 'too_large'` and every byte-backed type (an image
 * here, which had no diff before) mount the paged view instead.
 *
 * The paged view and the pair are recorded stand-ins: `PagedFileDiff`'s own
 * behaviour is pinned in `PagedFileDiff.test.tsx`.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

// The panel's diff waits on chained queries (the file read, then the diff it
// enables) and a lazily loaded view: each such wait names this bound.
const CHAIN = { timeout: 5_000 }

vi.mock('../pierre', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  PierreFilePair: (props: { gatewayDiff?: { path: string } }) => <div data-testid="pierre-diff" data-gateway={props.gatewayDiff?.path ?? ''} />,
  PierrePatch: () => <div data-testid="pierre-patch" />,
}))

vi.mock('../components/largeDiff/PagedFileDiff', () => ({
  default: (props: { path: string; initialView?: string }) => <div data-testid="paged-diff" data-path={props.path} data-view={props.initialView ?? ''} />,
}))

vi.mock('../api/client', () => ({
  api: {
    artifacts: vi.fn(),
    artifact: vi.fn(),
    createArtifact: vi.fn(),
    updateArtifact: vi.fn(),
    setArtifactPinned: vi.fn(),
    revealPath: vi.fn(),
    fileDiff: vi.fn(),
  },
}))

const { api } = await import('../api/client')
const { default: MarkdownPanel } = await import('../components/MarkdownPanel')

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })

function Panel({ filePath, content, diffMode = true }: { filePath: string; content: string; diffMode?: boolean }) {
  return (
    <MemoryRouter>
      <QueryClientProvider client={qc}>
        <MarkdownPanel embedded readOnly={diffMode} initialDiffMode onContentChange={() => {}} onSave={async () => {}} onClose={() => {}} filePath={filePath} content={content} />
      </QueryClientProvider>
    </MemoryRouter>
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  qc.clear()
  localStorage.clear()
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true, status: 200,
    headers: { get: () => null },
    json: async () => ({ enabled: false, supported_formats: [] }),
    text: async () => '',
  })))
  vi.mocked(api.artifacts).mockResolvedValue({ artifacts: [] } as never)
  // Each test sets its own diff answer; none carries into the next.
  vi.mocked(api.fileDiff).mockReset()
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('MarkdownPanel diff engine', () => {
  it('keeps the in-panel pair when the gateway sent both texts, naming the file for the gateway engine', async () => {
    vi.mocked(api.fileDiff).mockResolvedValue({ diff: '@@ -1 +1 @@\n-a\n+b\n', original: 'a\n', status: 'modified' })
    render(<Panel filePath="/repo/notes.md" content={'b\n'} />)
    const pair = await screen.findByTestId('pierre-diff', {}, CHAIN)
    expect(pair).toHaveAttribute('data-gateway', '/repo/notes.md')
    expect(screen.queryByTestId('paged-diff')).toBeNull()
  })

  it('pages the diff from the gateway when the pair is over the small budget', async () => {
    vi.mocked(api.fileDiff).mockResolvedValue({ diff: '', original: '', status: 'error', reason: 'too_large' })
    render(<Panel filePath="/repo/huge.md" content={'b\n'} />)
    expect(await screen.findByTestId('paged-diff', {}, CHAIN)).toHaveAttribute('data-path', '/repo/huge.md')
    expect(screen.queryByTestId('pierre-diff')).toBeNull()
    expect(screen.queryByTestId('markdown-panel-diff-compute-error')).toBeNull()
    expect(screen.queryByText('No changes in this file')).toBeNull()
  })

  it('pages a refused named driver too, so its reason and download are shown', async () => {
    vi.mocked(api.fileDiff).mockResolvedValue({ diff: '', original: '', status: 'error', reason: 'unsafe_repo_driver' })
    render(<Panel filePath="/repo/driver.md" content={'b\n'} />)
    expect(await screen.findByTestId('paged-diff', {}, CHAIN)).toHaveAttribute('data-path', '/repo/driver.md')
    expect(screen.queryByTestId('markdown-panel-diff-compute-error')).toBeNull()
  })

  it('opens an over-budget edit in the paged diff by itself, from git\'s status', async () => {
    // No diff choice was saved: a real edit turns diff mode on, a clean file does not.
    vi.mocked(api.fileDiff).mockResolvedValue({ diff: '', original: '', status: 'modified', reason: 'too_large' })
    render(<Panel filePath="/repo/huge.ts" content={'b\n'} diffMode={false} />)
    expect(await screen.findByTestId('paged-diff', {}, CHAIN)).toHaveAttribute('data-path', '/repo/huge.ts')
  })

  it('leaves a clean over-budget file on its plain view', async () => {
    vi.mocked(api.fileDiff).mockResolvedValue({ diff: '', original: '', status: 'clean', reason: 'too_large' })
    render(<Panel filePath="/repo/same.ts" content={'b\n'} diffMode={false} />)
    await vi.waitFor(() => expect(api.fileDiff).toHaveBeenCalled(), CHAIN)
    expect(screen.queryByTestId('paged-diff')).toBeNull()
  })

  it('does not call the file cut short above a diff that reads the whole file', async () => {
    // The buffer is the capped read, so the editor says it cannot be saved; the
    // paged diff comes from the gateway and is complete.
    vi.mocked(api.fileDiff).mockResolvedValue({ diff: '', original: '', status: 'modified', reason: 'too_large' })
    const panel = () => (
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <MarkdownPanel embedded partial="truncated" initialDiffMode onContentChange={() => {}} onSave={async () => {}} onClose={() => {}} filePath="/repo/huge.ts" content={'b\n'} />
        </QueryClientProvider>
      </MemoryRouter>
    )
    render(panel())
    expect(await screen.findByTestId('paged-diff', {}, CHAIN)).toHaveAttribute('data-path', '/repo/huge.ts')
    expect(screen.queryByTestId('markdown-panel-partial-notice')).toBeNull()
  })

  it('pages a pair the gateway decoded lossily, and opens it by itself', async () => {
    // Two different Latin-1 bytes decode to one replacement character, so the
    // pair's patch is empty although git saw a change.
    vi.mocked(api.fileDiff).mockResolvedValue({ diff: '', original: 'caf\ufffd\n', status: 'modified', lossy: true })
    render(<Panel filePath="/repo/latin.txt" content={'caf\ufffd\n'} diffMode={false} />)
    expect(await screen.findByTestId('paged-diff', {}, CHAIN)).toHaveAttribute('data-path', '/repo/latin.txt')
    expect(screen.queryByTestId('pierre-diff')).toBeNull()
  })

  it('opens a lossy notebook pair on its text view, and any other paged pair on the default', async () => {
    // A notebook's cells view decodes both bytes to one replacement character,
    // so the lossy fallback starts on the source text.
    vi.mocked(api.fileDiff).mockResolvedValue({ diff: '', original: '{}\n', status: 'modified', lossy: true })
    const { unmount } = render(<Panel filePath="/repo/latin.ipynb" content={'{}\n'} diffMode={false} />)
    expect(await screen.findByTestId('paged-diff', {}, CHAIN)).toHaveAttribute('data-view', 'text')
    unmount()
    qc.clear()
    vi.mocked(api.fileDiff).mockResolvedValue({ diff: '', original: '', status: 'modified', reason: 'too_large' })
    render(<Panel filePath="/repo/huge.ipynb" content={'{}\n'} diffMode={false} />)
    expect(await screen.findByTestId('paged-diff', {}, CHAIN)).toHaveAttribute('data-view', '')
  })

  it('gives a byte-backed file a diff through the paged view', async () => {
    render(<Panel filePath="/repo/logo.png" content="" />)
    expect(await screen.findByTestId('paged-diff', {}, CHAIN)).toHaveAttribute('data-path', '/repo/logo.png')
    expect(api.fileDiff).not.toHaveBeenCalled()
  })
})

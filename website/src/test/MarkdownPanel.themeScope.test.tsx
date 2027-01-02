/**
 * The side preview and the full-screen preview both render Markdown inside the
 * theme scope: `.mc-md-frame > .mc-markdown`. Each is its own ContentRenderer
 * call in MarkdownPanel, so each needs `themeScope`.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

vi.mock('../pierre', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  PierreCode: () => <div data-testid="pierre-code" />,
  PierreEditor: () => <div data-testid="pierre-editor" />,
  PierreFilePair: () => <div data-testid="pierre-diff" />,
}))

vi.mock('../api/client', () => ({
  api: {
    artifacts: vi.fn().mockResolvedValue({ artifacts: [] }),
    artifact: vi.fn().mockResolvedValue({ live_dirty: false, pinned: false }),
    fileDiff: vi.fn().mockResolvedValue({ diff: '', original: '', status: 'clean' }),
    revealPath: vi.fn(),
  },
}))

const { default: MarkdownPanel } = await import('../components/MarkdownPanel')

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })

beforeEach(() => {
  qc.clear()
  localStorage.clear()
  vi.stubGlobal('fetch', vi.fn(async (input: unknown) => {
    const url = String(input)
    if (url.startsWith('/api/knowledge/config')) return { ok: true, json: async () => ({ enabled: false, supported_formats: [] }) }
    if (url.startsWith('/api/knowledge/sources')) return { ok: true, json: async () => [] }
    return { ok: true, status: 200, headers: { get: () => null }, text: async () => '# Title\n' }
  }))
})

afterEach(() => {
  vi.unstubAllGlobals()
  document.body.style.overflow = ''
})

describe('MarkdownPanel theme scope', () => {
  it('scopes the side preview and the full-screen preview', async () => {
    render(
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <MarkdownPanel embedded filePath="/tmp/notes.md" content={'# Title\n'} onContentChange={vi.fn()} onSave={vi.fn(async () => {})} onClose={vi.fn()} />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    await screen.findByRole('heading', { name: 'Title' })
    expect(document.querySelectorAll('.mc-md-frame > .mc-markdown')).toHaveLength(1)
    fireEvent.click(screen.getAllByTestId('markdown-panel-more-options')[0])
    fireEvent.click(screen.getByText('Full screen'))
    const dialog = await screen.findByRole('dialog')
    await waitFor(() => expect(dialog.querySelector('.mc-md-frame > .mc-markdown')).not.toBeNull())
  })
})

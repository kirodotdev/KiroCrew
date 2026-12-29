/**
 * A `.txt` file's Preview draws its lines as written (`isPlainText` in
 * ContentRenderer), so `# First` is text there, not a heading. The panel's
 * section outline must agree: it is off for a `.txt` file and on for `.md`,
 * and Edit keeps no gutter for a rail a `.txt` file never shows.
 */
import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

vi.mock('../pierre', () => ({
  PierreCode: () => null,
  PierrePatch: () => null,
  PierreFilePair: () => null,
  PierreEditor: () => null,
  fenceLanguage: () => 'text',
}))

vi.mock('../components/MarkdownEditOutline', () => ({
  MarkdownPanelOutline: ({ isMarkdown }: { isMarkdown: boolean }) => (
    <div data-testid="panel-outline" data-markdown={String(isMarkdown)} />
  ),
}))

const { default: MarkdownPanel } = await import('../components/MarkdownPanel')

function mount(filePath: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <MarkdownPanel
          embedded
          filePath={filePath}
          content={'# First\n# Second'}
          onContentChange={vi.fn()}
          onSave={vi.fn(async () => {})}
          onClose={vi.fn()}
          initialDiffMode={false}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('MarkdownPanel section outline for plain text', () => {
  it('turns the outline off for a .txt file', () => {
    mount('/tmp/notes.txt')
    for (const el of screen.getAllByTestId('panel-outline')) expect(el.dataset.markdown).toBe('false')
  })

  it('keeps the rail gutter in Preview but not in Edit for a .txt file', () => {
    mount('/tmp/notes.txt')
    const region = screen.getByRole('region', { name: 'notes.txt' })
    expect(region.className).toMatch(/\bpr-6\b/)
    fireEvent.click(screen.getAllByRole('button', { name: 'Edit' })[0])
    expect(screen.getByRole('region', { name: 'notes.txt' }).className).not.toMatch(/\bpr-6\b/)
  })

  it('keeps the rail gutter in Edit for a .md file', () => {
    mount('/tmp/notes.md')
    fireEvent.click(screen.getAllByRole('button', { name: 'Edit' })[0])
    expect(screen.getByRole('region', { name: 'notes.md' }).className).toMatch(/\bpr-6\b/)
  })

  it('keeps the outline on for a .md file', () => {
    mount('/tmp/notes.md')
    for (const el of screen.getAllByTestId('panel-outline')) expect(el.dataset.markdown).toBe('true')
  })
})

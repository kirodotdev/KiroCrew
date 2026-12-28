/**
 * App rows on the file-change row under a reply (`file-change-row`, #61246).
 *
 * A row that names the surface renders on an existing file's row and POSTs the
 * same context the file viewer's overflow menu sends; a row without the surface
 * does not render; a file the turn deleted gets no row.
 */
import { act, render, screen, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, expect, it, vi, beforeEach } from 'vitest'

const invokeApi = vi.fn()
vi.mock('../api/client', () => ({
  api: {
    invokeFileMenuItem: (...a: unknown[]) => invokeApi(...a),
    listApps: vi.fn(),
  },
}))
vi.mock('../components/AppIcon', () => ({ default: () => null }))
vi.mock('../store', () => ({
  // The ACTIVE chat differs from the one whose transcript holds the card.
  store: { getState: () => ({ chat: { activeSlot: 'other-chat' } }) },
}))

import FileChangeChips, { type FileChangeEntry } from '../components/FileChangeChips'

const DECL = {
  id: 'send',
  label: 'Send to store',
  icon: 'Package',
  endpoint: '/api/apps/doc-store/send',
  when: { kinds: ['file'] },
}

function renderCard(fileChanges: FileChangeEntry[], decls: unknown[], slotKey: string | null = 'slot-1') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  qc.setQueryData(['apps'], [{
    name: 'doc-store',
    enabled: true,
    manifest: { contributes: { fileMenuItems: decls } },
  }])
  return render(
    <QueryClientProvider client={qc}>
      <FileChangeChips fileChanges={fileChanges} slotKey={slotKey ?? undefined} />
    </QueryClientProvider>,
  )
}

const written: FileChangeEntry = { path: '/w/notes.md', before: '', after: 'hi\n', after_read: true } as FileChangeEntry

beforeEach(() => { invokeApi.mockReset(); invokeApi.mockResolvedValue({}) })

describe('file-change-row app rows', () => {
  it('renders a row naming the surface and POSTs the file-overflow context', () => {
    renderCard([written], [{ ...DECL, surfaces: ['file-change-row'] }])
    const btn = screen.getByTestId('fcc-app-action-doc-store-send')
    expect(btn.textContent).toContain('Send to store')
    fireEvent.click(btn)
    expect(invokeApi).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'send', endpoint: '/api/apps/doc-store/send' }),
      { surface: 'file-change-row', path: '/w/notes.md', kind: 'file' },
      'dashboard:slot-1',
    )
  })

  it('renders nothing for a row that does not name the surface', () => {
    const { container } = renderCard([written], [{ ...DECL, surfaces: ['file-overflow', 'tree-context'] }])
    expect(container.querySelector('[data-fcc-app-actions]')).toBeNull()
  })

  it('renders no row for a file the turn deleted', () => {
    const deleted = { path: '/w/gone.md', before: 'old\n', after: '', after_read: false } as FileChangeEntry
    const { container } = renderCard([deleted], [{ ...DECL, surfaces: ['file-change-row'] }])
    expect(container.querySelector('[data-fcc-app-actions]')).toBeNull()
  })

  it('puts the first row inline and the rest behind a menu', () => {
    renderCard([written], [
      { ...DECL, surfaces: ['file-change-row'] },
      { ...DECL, id: 'share', label: 'Share link', surfaces: ['file-change-row'] },
    ])
    expect(screen.getByTestId('fcc-app-action-doc-store-send')).toBeTruthy()
    expect(screen.queryByText('Share link')).toBeNull()
    fireEvent.click(screen.getByTestId('fcc-app-actions-more'))
    fireEvent.click(screen.getByText('Share link'))
    expect(invokeApi).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'share' }),
      { surface: 'file-change-row', path: '/w/notes.md', kind: 'file' },
      'dashboard:slot-1',
    )
  })

  it('renders no row when the owning chat is unknown', () => {
    const { container } = renderCard([written], [{ ...DECL, surfaces: ['file-change-row'] }], null)
    expect(container.querySelector('[data-fcc-app-actions]')).toBeNull()
  })

  it('clears the last failure when the next action starts', async () => {
    invokeApi.mockRejectedValueOnce(new Error('store refused'))
    renderCard([written], [{ ...DECL, surfaces: ['file-change-row'] }])
    const btn = screen.getByTestId('fcc-app-action-doc-store-send')
    await act(async () => { fireEvent.click(btn) })
    expect(screen.getByTestId('fcc-app-action-error').textContent).toContain('store refused')
    await act(async () => { fireEvent.click(btn) })
    expect(screen.queryByTestId('fcc-app-action-error')).toBeNull()
  })

  it('renders the card with no QueryClientProvider and no app rows', () => {
    const { container } = render(<FileChangeChips fileChanges={[written]} slotKey="slot-1" />)
    expect(container.querySelector('[data-testid="fcc-row-/w/notes.md"]')).toBeTruthy()
    expect(container.querySelector('[data-fcc-app-actions]')).toBeNull()
  })
})

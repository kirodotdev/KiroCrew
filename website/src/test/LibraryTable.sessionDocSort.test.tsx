/**
 * The library table's column sort also orders the "From your chats" rows among
 * themselves, still after every artifact; no sort keeps the gateway's order.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { DndContext } from '@dnd-kit/core'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type React from 'react'
import { LibraryTable, LibraryTree } from '../components/library/LibraryTable'
import type { SortState, FolderActions } from '../components/library/LibraryTable'
import type { Artifact, SessionDoc } from '../types'

vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: () => vi.fn().mockResolvedValue({ providers: [] }),
  }),
}))
vi.mock('../hooks/useConnected', () => ({ useConnected: () => true, useGatewayConnecting: () => false }))
vi.mock('../hooks/useBranding', () => ({
  useBranding: () => ({ botName: 'Test', avatar: '', directLocal: false }),
}))

const doc = (name: string, updated_at: string, session_title: string): SessionDoc => ({
  path: `/ws/${name}`,
  name,
  updated_at,
  session_key: `dashboard_${name}`,
  session_title,
  message_ts: 'm1',
  saved: false,
  slug: '',
})

// The gateway's order: newest session first (`_collect_session_docs`), which is
// neither by name nor oldest-first, so every sort visibly rearranges it.
const DOCS: SessionDoc[] = [
  doc('zeta.md', '2026-03-01T10:00:00.000000+00:00', 'Chat B'),
  doc('alpha.txt', '2026-02-01T10:00:00.000000+00:00', 'Chat C'),
  doc('mid.md', '2026-01-01T10:00:00.000000+00:00', 'Chat A'),
]

const ART: Artifact = {
  slug: 'report', name: 'Report', kind: 'markdown', source: 'chat', pinned: false,
  description: '', tags: [], version: 1,
  created_at: '2025-01-01T00:00:00.000000+00:00', updated_at: '2025-01-01T00:00:00.000000+00:00',
}

const NAMES = [ART.name, ...DOCS.map((d) => d.name)]
function rowNames(): string[] {
  return screen
    .getAllByRole('row')
    .map((r) => NAMES.find((n) => r.textContent?.includes(n)) ?? '')
    .filter(Boolean)
}

const noop = () => {}
const tableProps = {
  items: [ART], onSort: noop, onOpen: noop, onDelete: noop, deletingSlug: null,
  onTogglePin: noop, pinningSlug: null, sessionDocs: DOCS, onMaterialize: noop,
}
const folderActions: FolderActions = {
  onOpen: noop, onRename: noop, onMove: noop, onDelete: noop, onSetColor: noop,
  renamingId: null, onRenameSubmit: noop, onRenameCancel: noop,
}

function wrap(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={qc}><DndContext>{ui}</DndContext></QueryClientProvider>)
}
function renderTable(sort: SortState) {
  return wrap(<LibraryTable {...tableProps} sort={sort} />)
}
function renderTree(sort: SortState) {
  return wrap(
      <LibraryTree
        {...tableProps}
        sort={sort}
        folders={[]}
        expandedIds={new Set()}
        onToggleExpand={noop}
        folderActions={folderActions}
        overFolderId={null}
        dragActive={false}
      />,
  )
}

describe.each([
  ['LibraryTable', renderTable],
  ['LibraryTree', renderTree],
])('%s session-document rows follow the column sort', (_label, renderIt) => {
  it('Name ascending orders the document rows by name', () => {
    renderIt({ key: 'name', dir: 'asc' })
    expect(rowNames()).toEqual(['Report', 'alpha.txt', 'mid.md', 'zeta.md'])
  })

  it('Updated ascending puts the oldest document first', () => {
    renderIt({ key: 'updated', dir: 'asc' })
    expect(rowNames()).toEqual(['Report', 'mid.md', 'alpha.txt', 'zeta.md'])
  })

  it('Source ascending orders them by chat title', () => {
    renderIt({ key: 'source', dir: 'asc' })
    expect(rowNames()).toEqual(['Report', 'mid.md', 'zeta.md', 'alpha.txt'])
  })

  it('Kind ascending puts markdown before text', () => {
    renderIt({ key: 'kind', dir: 'asc' })
    expect(rowNames()).toEqual(['Report', 'zeta.md', 'mid.md', 'alpha.txt'])
  })

  // Left alone: no sort, and the columns a document has no value in (slug,
  // version, tags), keep the gateway's newest-first order.
  it.each([
    ['no sort', null],
    ['slug', { key: 'slug', dir: 'asc' }],
  ] as const)('%s keeps the gateway order', (_k, sort) => {
    renderIt(sort as SortState)
    expect(rowNames()).toEqual(['Report', 'zeta.md', 'alpha.txt', 'mid.md'])
  })
})

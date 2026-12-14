/**
 * A source row's pager follows the list when the list shrinks under it.
 *
 * A row pages through its source's items 100 at a time. When the items on the
 * last page are deleted or archived (or the folder loses the files behind
 * them), the refetched last page is empty. The pager is hidden whenever one
 * page is left, so a row that kept its page number would show an empty list
 * with a non-zero count and no control to go back.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { namedCeiling } from './namedCeiling'

// Each wait spans the open row's items request: a named lost-run ceiling
// (website/docs/testing.md).
const GROUP_REQUEST_CHAIN = () => namedCeiling('GROUP_REQUEST_CHAIN', 5000)

const mockKnowledgeApi = vi.fn()
vi.mock('../pages/knowledge/api', () => ({
  knowledgeApi: (...args: unknown[]) => mockKnowledgeApi(...args),
}))

const { SourceGroup, GROUP_PAGE_SIZE } = await import('../pages/knowledge/SourceGroup')

// The app's own default: a read stays fresh until something invalidates it.
const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
const Wrapper = ({ children }: { children: React.ReactNode }) => (
  <QueryClientProvider client={qc}>{children}</QueryClientProvider>
)

const SOURCE = { id: 's1', name: 'Handbook', source_type: 'upload', uri: '', sync_status: 'synced', item_count: 0 }

const item = (id: string) => ({
  id, title: `Item ${id}`, item_type: 'document', status: 'active',
  source_id: 's1', created_at: '2026-01-01', updated_at: '2026-01-01',
})

// What the gateway holds for this source: ids in order, paged like GET /items.
let held: string[]
function answer(path: string) {
  const q = new URLSearchParams(path.split('?')[1])
  const page = Number(q.get('page'))
  const limit = Number(q.get('limit'))
  return { items: held.slice((page - 1) * limit, page * limit).map(item), total: held.length }
}

function renderGroup() {
  return render(
    <SourceGroup sourceId="s1" source={SOURCE} count={held.length} filters={{ status: 'active' }}
      onItemClick={() => {}} selectedItems={new Set()} onSelect={() => {}} defaultOpen />,
    { wrapper: Wrapper },
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  qc.clear()
  mockKnowledgeApi.mockImplementation((path: string) => Promise.resolve(answer(String(path))))
})

describe('SourceGroup when its last page empties', () => {
  // [case, full pages left after the delete, items on the last page before it]
  it.each([
    ['the only item on page 2 is deleted', 1, 1],
    ['every item on a multi-item page 2 is deleted', 1, 3],
    ['every item on page 3 is deleted', 2, 3],
  ])('goes back to the last page that has items when %s', async (_name, fullPages, onLastPage) => {
    held = Array.from({ length: fullPages * GROUP_PAGE_SIZE + onLastPage }, (_, i) => `i${i}`)
    renderGroup()
    await screen.findByText('Item i0', {}, GROUP_REQUEST_CHAIN())
    for (let p = 1; p <= fullPages; p++) {
      await userEvent.click(screen.getByRole('button', { name: /Next/ }))
      await screen.findByText(`Item i${p * GROUP_PAGE_SIZE}`, {}, GROUP_REQUEST_CHAIN())
    }

    // The gateway drops the last page's items; the page re-reads, as it does after any delete.
    held = held.slice(0, fullPages * GROUP_PAGE_SIZE)
    await qc.invalidateQueries({ queryKey: ['knowledge-items'] })

    // Both in one wait: the step back first shows the stale cached page, whose
    // total still counts the deleted items, until its own re-read lands.
    await waitFor(() => {
      expect(screen.getByText(`Item i${(fullPages - 1) * GROUP_PAGE_SIZE}`)).toBeInTheDocument()
      if (fullPages === 1) expect(screen.queryByRole('button', { name: /Next/ })).toBeNull()
      else expect(screen.getByText(`Page ${fullPages} of ${fullPages}`)).toBeInTheDocument()
    }, GROUP_REQUEST_CHAIN())
  })

  it('stays put while the page it is on still has items', async () => {
    held = Array.from({ length: GROUP_PAGE_SIZE + 3 }, (_, i) => `i${i}`)
    renderGroup()
    await screen.findByText('Item i0', {}, GROUP_REQUEST_CHAIN())
    await userEvent.click(screen.getByRole('button', { name: /Next/ }))
    await screen.findByText(`Item i${GROUP_PAGE_SIZE}`, {}, GROUP_REQUEST_CHAIN())
    held = held.slice(0, GROUP_PAGE_SIZE + 2)
    await qc.invalidateQueries({ queryKey: ['knowledge-items'] })
    await waitFor(() => expect(screen.queryByText(`Item i${GROUP_PAGE_SIZE + 2}`)).toBeNull(), GROUP_REQUEST_CHAIN())
    expect(screen.getByText(`Item i${GROUP_PAGE_SIZE}`)).toBeInTheDocument()
    expect(screen.getByText(/Page 2 of 2/)).toBeInTheDocument()
  })
})

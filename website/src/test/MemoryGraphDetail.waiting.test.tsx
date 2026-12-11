import { act, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

vi.mock('../api/client', () => ({
  api: {
    memoryRecords: vi.fn(() => new Promise(() => {})),
    memoryRecordHistory: vi.fn(async () => ({ entries: [], has_more: false, current_revision: 1 })),
    memoryStores: vi.fn(async () => ({ stores: [] })),
  },
}))

import { api } from '../api/client'
import { GRAPH_LABEL_CHARS } from '../api/client/memory'
import { i18nT } from '../i18n/t'
import { MemoryGraphDetail } from '../pages/overview/memoryPage/MemoryGraphDetail'

// Each test starts from a record read that never answers; a one-shot answer a test queues ends with it.
beforeEach(() => { vi.mocked(api.memoryRecords).mockReset().mockImplementation((() => new Promise(() => {})) as never) })

/** The card a tap opens before its record answers (no ref yet: nothing is asked). */
function waiting(label: string, phone = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  onTestFinished(() => client.clear())
  render(<QueryClientProvider client={client}><MemoryGraphDetail store="member-a" record={{ kind: 'episode', id: 'aa' }} nodeRef="" label={label} phone={phone} onClose={() => {}} /></QueryClientProvider>)
  return screen.getByTestId('memory-graph-detail-pending')
}

describe('the phone sheet of a tapped memory', () => {
  it('is one dialog from the tap to the record: it stays while its content changes', async () => {
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryRecords).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    onTestFinished(() => client.clear())
    render(<QueryClientProvider client={client}><MemoryGraphDetail store="member-a" record={{ kind: 'directive', id: 'bb' }} nodeRef="bb00000000" label="a title" phone onClose={() => {}} /></QueryClientProvider>)
    const sheet = screen.getByRole('dialog')
    expect(within(sheet).getByTestId('memory-graph-detail-pending')).toBeTruthy()
    await act(async () => { answer({ entries: [{ kind: 'directive', id: 'bb', text: 'bb the whole lesson', revision: 'r1', source: 'manual' }], total: 1, has_more: false }) })
    await waitFor(() => expect(within(screen.getByRole('dialog')).queryByTestId('memory-graph-detail-pending')).toBeNull())
    expect(screen.getByRole('dialog')).toBe(sheet)
    expect(screen.getAllByRole('dialog')).toHaveLength(1)
    expect(within(sheet).getByRole('button', { name: i18nT('memoryV2.edit_action') })).toBeTruthy()
  })
})

describe('the waiting card of a tapped memory', () => {
  it('ends a title the server cut with an ellipsis', () => {
    const cut = 'w'.repeat(GRAPH_LABEL_CHARS)
    expect(waiting(cut).textContent).toContain(`${cut}…`)
  })

  it('leaves a title shorter than the cut as it is', () => {
    const short = 'w'.repeat(GRAPH_LABEL_CHARS - 1)
    const card = waiting(short)
    expect(within(card).getByText(short).textContent).toBe(short)
  })

  it('cuts at the same length the server cuts a label to', () => {
    const source = readFileSync(join(__dirname, '../../../src/kiro_crew/memory_graph_files.py'), 'utf8')
    expect(Number(/^LABEL_CHARS = (\d+)$/m.exec(source)?.[1])).toBe(GRAPH_LABEL_CHARS)
  })

  it('says more is coming with the words the full card shows while its history loads', () => {
    const card = waiting('a title')
    expect(within(card).getByRole('status').textContent).toBe(i18nT('pages.overview.memoryTab.loading'))
  })
})

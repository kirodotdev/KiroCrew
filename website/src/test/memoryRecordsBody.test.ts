/** A graph box select reaches the server in a request body, never in a URL:
 *  its disc boxes outgrow one. */
import { describe, expect, it, vi } from 'vitest'
import { createMemoryEndpoints, type GraphDiscBox } from '../api/client/memory'
import type { ClientTransport } from '../api/client/transport'

function endpoints() {
  const ok = { ok: true } as unknown as Response
  const transport = {
    get: vi.fn(async () => ok), post: vi.fn(async () => ok), put: vi.fn(async () => ok), del: vi.fn(async () => ok),
    j: vi.fn(async () => ({})), jfetch: vi.fn(async () => ok),
  }
  return { transport, api: createMemoryEndpoints(transport as unknown as ClientTransport).memoryAndVectors }
}

const boxes: GraphDiscBox[] = [[0, -1, -2, 3, 4], [5, 6, 7, 8, 9]]

describe('a box select in a body', () => {
  it('counts by POST with the boxes, kinds, words and mode in the body and the store in the query', async () => {
    const { transport, api } = endpoints()
    await api.memoryGraphSelect('member-a', boxes, ['fact'], 'zebra', 'meaning')
    expect(transport.post).toHaveBeenCalledWith('/api/memory/graph/select?store=member-a', { boxes, kinds: ['fact'], q: 'zebra', mode: 'meaning' })
    expect(transport.jfetch).not.toHaveBeenCalled()
  })

  it('lists the records of a box by POST, the box in the body and the rest as the query string has it', async () => {
    const { transport, api } = endpoints()
    await api.memoryRecords('member-a', { q: 'zebra', kind: 'all', filters: { box: boxes, box_layout: 'L1', box_kinds: ['fact', 'lesson'], tag: ['ops'] } }, 50, 25)
    expect(transport.jfetch).not.toHaveBeenCalled()
    expect(transport.post).toHaveBeenCalledWith('/api/memory/records', {
      box: boxes, store: 'member-a', q: 'zebra', kind: 'all', offset: '50', limit: '25', tag: 'ops', box_layout: 'L1', box_kinds: ['fact', 'lesson'],
    })
  })

  it('hands a boxed selection to the bulk preview and the selection refresh as its disc boxes', async () => {
    const { transport, api } = endpoints()
    const query = { q: '', kind: 'all' as const, filters: { box: boxes, box_layout: 'L1', box_count: 3 } }
    await api.memoryEditPreview('member-a', { query, exclude: [] }, { type: 'forget' })
    await api.memoryQuerySelectionRefresh('member-a', { query, exclude: [] })
    const sent = { query: { q: '', kind: 'all', filters: { box: boxes, box_layout: 'L1' } }, exclude: [] }
    expect(transport.post).toHaveBeenCalledWith('/api/memory/bulk/preview', { store: 'member-a', selection: sent, operation: { type: 'forget' } })
    expect(transport.post).toHaveBeenCalledWith('/api/memory/records/refresh', { store: 'member-a', selection: sent })
  })

  it('lists records with no box by GET', async () => {
    const { transport, api } = endpoints()
    await api.memoryRecords('member-a', { q: 'zebra', kind: 'all' })
    expect(transport.post).not.toHaveBeenCalled()
    expect(String(vi.mocked(transport.jfetch).mock.calls[0][0])).toMatch(/^\/api\/memory\/records\?/)
  })
})

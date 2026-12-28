/**
 * A server that was just fixed changes group, and its row slides there instead of
 * vanishing from one card and appearing in another: one element (`layoutId`) in
 * every group. Rows slide for a change of group only.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, renderHook, screen, waitFor, within } from '@testing-library/react'
import type { McpGroup } from '../pages/overview/mcpServerModel'
import { useMcpRowMoves } from '../pages/overview/useMcpRowMoves'
import type { McpServer } from '../types'
import { findRow, groupOf, queryRow, renderMcpTab, rowOf } from './McpTabTestUtils'

const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(), mcpProbe: vi.fn(), mcpProbeOne: vi.fn(), mcpGlobalScopes: vi.fn(), mcpResetProbeFailures: vi.fn(), kirocrewConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

const server = (name: string, over: Partial<McpServer> = {}): McpServer => ({
  name, command: 'npx', args: ['-y', name], status: 'ok', enabled: true, tools: ['a'], probedAt: 1_790_000_000, source: 'mcp.json', kirocrewManaged: true, ...over,
} as McpServer)

beforeEach(() => {
  vi.resetAllMocks()
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({})
})

describe('a row whose server changes group', () => {
  it('is the same element in both, drawn above the rows it passes', async () => {
    const broken = server('broken', { command: '', url: 'https://broken.example/mcp', status: 'error', error: 'HTTP 502' })
    mockApi.mcpServers.mockResolvedValue([broken, server('notes')])
    mockApi.mcpProbeOne.mockResolvedValue({ ...broken, status: 'ok', error: undefined })
    renderMcpTab()
    await findRow('broken')
    expect(groupOf('broken')).toBe('attention')
    const id = rowOf('broken').dataset.layoutId
    expect(id).toBeTruthy()
    expect(rowOf('notes').dataset.layoutId).not.toBe(id)

    fireEvent.click(within(rowOf('broken')).getByRole('button', { name: 'Reconnect' }))
    await waitFor(() => expect(groupOf('broken')).toBe('ready'))
    expect(rowOf('broken').dataset.layoutId).toBe(id)
    expect(rowOf('broken')).toHaveClass('relative')
    expect(rowOf('notes')).not.toHaveClass('relative')
  })
})

// A row below another one moves up when that one goes. jsdom has no layout, so every
// row stands 500px higher once `alpha` is gone.
describe('the rows that stay', () => {
  beforeEach(() => {
    const rect = vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, queryRow('alpha') ? 500 : 0, 100, 40))
    return () => rect.mockRestore()
  })
  const moved = async () => {
    await waitFor(() => expect(queryRow('alpha')).toBeNull())
    await act(async () => { await new Promise(requestAnimationFrame) })
    return rowOf('beta').style.transform
  }

  it('are at their place at once when the filter hides one', async () => {
    mockApi.mcpServers.mockResolvedValue([server('alpha'), server('beta')])
    renderMcpTab()
    await findRow('alpha')
    fireEvent.change(screen.getByPlaceholderText(/filter/i), { target: { value: 'beta' } })
    expect(await moved()).not.toMatch(/translate/)
  })

  it('are at their place at once when one is removed', async () => {
    mockApi.mcpServers.mockResolvedValue([server('alpha'), server('beta')])
    const { qc } = renderMcpTab()
    await findRow('alpha')
    act(() => { qc.setQueryData(['mcp-servers'], [server('beta')]) })
    expect(await moved()).not.toMatch(/translate/)
  })

  // The same measure sees a slide where there is one.
  it('slide when a server changes group', async () => {
    mockApi.mcpServers.mockResolvedValue([server('alpha'), server('beta')])
    const { qc } = renderMcpTab()
    await findRow('alpha')
    act(() => { qc.setQueryData(['mcp-servers'], [server('beta', { enabled: false })]) })
    expect(await moved()).toMatch(/translate/)
  })
})

describe('useMcpRowMoves', () => {
  const groups = (over: Record<string, McpGroup> = {}) => new Map<string, McpGroup>(Object.entries({ a: 'attention', b: 'ready', ...over }))

  it('gives one key for the same groups, and names only the servers that moved', () => {
    const { result, rerender } = renderHook(({ g }) => useMcpRowMoves(g), { initialProps: { g: groups() } })
    const first = result.current.layoutKey
    rerender({ g: groups() })
    expect(result.current.layoutKey).toBe(first)
    expect([...result.current.moved]).toEqual([])

    rerender({ g: groups({ a: 'ready', c: 'off' }) })
    expect(result.current.layoutKey).not.toBe(first)
    expect([...result.current.moved]).toEqual(['a'])
  })

  it('keeps its key when a server is added or removed, so no row slides', () => {
    const { result, rerender } = renderHook(({ g }) => useMcpRowMoves(g), { initialProps: { g: groups() } })
    const first = result.current.layoutKey
    rerender({ g: groups({ c: 'off' }) })
    expect(result.current.layoutKey).toBe(first)
    rerender({ g: new Map<string, McpGroup>([['b', 'ready']]) })
    expect(result.current.layoutKey).toBe(first)
    rerender({ g: new Map<string, McpGroup>([['b', 'attention']]) })
    expect(result.current.layoutKey).not.toBe(first)
  })
})

/**
 * #62953: a space before or behind the words in "Filter servers or tools" changes
 * no result. A phone keyboard puts one behind each word it suggests.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent } from '@testing-library/react'
import type { McpServer } from '../types'

const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpApply: vi.fn(),
  kirocrewConfig: vi.fn(),
  acpBackends: vi.fn(),
  mcpGatewayStatus: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi, ApiError: class ApiError extends Error {} }))

import { findRow, queryRow, renderMcpTab } from './McpTabTestUtils'

const server = (name: string): McpServer => ({
  name,
  command: `/x/${name}`,
  status: 'ok',
  source: 'kirocrew',
  enabled: true,
  tools: [],
  presence: { kirocrew: true, kiroGlobal: false },
})

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpServers.mockResolvedValue([server('github'), server('github-enterprise'), server('notes')])
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.kirocrewConfig.mockResolvedValue({})
  mockApi.acpBackends.mockResolvedValue({ backends: [] })
  mockApi.mcpGatewayStatus.mockResolvedValue({ enabled: false })
})

describe('McpTab filter: spaces around the words', () => {
  it.each(['github ', ' github', ' github\t'])('%j still finds github', async (typed) => {
    renderMcpTab()
    await findRow('github')
    fireEvent.change(screen.getByPlaceholderText(/Filter servers or tools/), { target: { value: typed } })
    expect(queryRow('github')).not.toBeNull()
    expect(queryRow('github-enterprise')).not.toBeNull()
    expect(queryRow('notes')).toBeNull()
  })

  it('shows every server when the box holds only spaces', async () => {
    renderMcpTab()
    await findRow('github')
    fireEvent.change(screen.getByPlaceholderText(/Filter servers or tools/), { target: { value: '   ' } })
    expect(queryRow('github')).not.toBeNull()
    expect(queryRow('notes')).not.toBeNull()
  })
})

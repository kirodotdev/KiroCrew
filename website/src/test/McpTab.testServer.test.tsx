import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, waitFor, within } from '@testing-library/react'
import type { McpServer } from '../types'
import { closeMenu, findRow, openDetails, openRowMenu, reasonOf, renderMcpTab, rowOf, statusIn } from './McpTabTestUtils'
import { waitForMenuFocusRestore } from './focusRestore'

/* Reconnect on one server: that server is checked, its row is replaced, and a
 * check that could not run says so on that server only. */

const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpProbe: vi.fn(),
  mcpProbeOne: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  kirocrewConfig: vi.fn(),
  acpBackends: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

const ROW_WAIT = { timeout: 5000 }

const alpha: McpServer = {
  name: 'alpha',
  command: 'alpha-cmd',
  status: 'ok',
  source: 'user',
  enabled: true,
  tools: ['search'],
}
const beta: McpServer = { ...alpha, name: 'beta', command: 'beta-cmd', tools: ['fetch'] }

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpProbeOne.mockReset() // by name: CarriedMockAnswerRatchet cannot read the loop above
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.mcpServers.mockResolvedValue([alpha, beta])
  mockApi.acpBackends.mockResolvedValue({ backends: [] })
  mockApi.kirocrewConfig.mockResolvedValue({})
})

async function reconnectFromMenu(name: string) {
  fireEvent.click(within(await openRowMenu(name)).getByRole('menuitem', { name: 'Reconnect' }))
  await waitForMenuFocusRestore()
}

const expectStatus = (name: string, status: string) =>
  waitFor(() => expect(statusIn(rowOf(name)).textContent).toBe(status), ROW_WAIT)

/** Each check stays unanswered until its server's entry is called. */
function holdChecks() {
  const answer: Record<string, (row: McpServer) => void> = {}
  mockApi.mcpProbeOne.mockImplementation((name: string) => new Promise<McpServer>(resolve => { answer[name] = resolve }))
  return answer
}

describe('McpTab: Reconnect on one server', () => {
  it('checks only that server and shows its fresh row', async () => {
    mockApi.mcpProbeOne.mockResolvedValue({ ...alpha, tools: ['search', 'list'], probedAt: 1700000000 })
    renderMcpTab()
    await reconnectFromMenu('alpha')

    await waitFor(() => expect(reasonOf('alpha')).toBe('2 tools'), ROW_WAIT)
    expect(mockApi.mcpProbeOne.mock.calls).toEqual([['alpha']])
    expect(mockApi.mcpProbe).not.toHaveBeenCalled()
    await expectStatus('alpha', 'Connected')
  })

  it('swaps in only the checked row, which offers no second check while it runs', async () => {
    const answer = holdChecks()
    renderMcpTab()
    await reconnectFromMenu('alpha')

    // While the check runs its row says so and has no Reconnect to press again.
    await expectStatus('alpha', 'Checking…')
    expect(within(await openRowMenu('alpha')).getByRole('menuitem', { name: 'Reconnect' })).toHaveAttribute('aria-disabled', 'true')
    await closeMenu()
    expect(statusIn(rowOf('beta'))).toHaveTextContent(/^Connected$/)

    answer.alpha({ ...alpha, status: 'error', error: 'timeout' })

    // Only alpha's row changes; beta keeps the reading it had.
    await expectStatus('alpha', "Can't start")
    expect(statusIn(rowOf('beta'))).toHaveTextContent(/^Connected$/)
    expect(reasonOf('beta')).toBe('1 tool')
    expect(within(await openDetails('alpha')).getByTestId('mcp-probe-error')).toHaveTextContent('timeout')
    const details = within(await openDetails('beta'))
    expect(details.getByText('beta-cmd')).toBeInTheDocument()
    expect(details.queryByTestId('mcp-probe-error')).toBeNull()
  })

  it('checks two servers at the same time, and each answer lands on its own row', async () => {
    const answer = holdChecks()
    renderMcpTab()
    await reconnectFromMenu('alpha')
    await reconnectFromMenu('beta')
    await expectStatus('alpha', 'Checking…')
    await expectStatus('beta', 'Checking…')

    answer.alpha({ ...alpha, status: 'error', error: 'timeout' })
    await expectStatus('alpha', "Can't start")
    expect(statusIn(rowOf('beta'))).toHaveTextContent('Checking…')

    answer.beta({ ...beta, tools: ['fetch', 'post'] })
    await expectStatus('beta', 'Connected')
    expect(reasonOf('beta')).toBe('2 tools')
    expect(statusIn(rowOf('alpha'))).toHaveTextContent("Can't start")
  })

  it('says so on that server when the check could not run', async () => {
    mockApi.mcpProbeOne.mockRejectedValue(new Error('network down'))
    renderMcpTab()
    await findRow('alpha')
    fireEvent.click(within(await openDetails('alpha')).getByRole('button', { name: 'Reconnect' }))

    const details = within(await openDetails('alpha'))
    expect(await details.findByTestId('mcp-reconnect-failed', undefined, ROW_WAIT)).toHaveTextContent(
      'The check could not run. The status shown is from the last check.',
    )
    // The row still shows that last reading, and can be checked again.
    expect(statusIn(rowOf('alpha'))).toHaveTextContent(/^Connected$/)
    expect(details.getByRole('button', { name: 'Reconnect' })).toBeEnabled()
    expect(within(await openDetails('beta')).queryByTestId('mcp-reconnect-failed')).toBeNull()
  })
})

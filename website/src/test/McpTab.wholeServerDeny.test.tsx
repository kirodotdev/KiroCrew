import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, within, waitFor } from '@testing-library/react'
import type { QueryClient } from '@tanstack/react-query'
import type { McpServer } from '../types'
import type { AcpBackendProbe } from '../api/client'
import { ApiError } from '../api/apiError'

/* ── Mocks: must run before importing the component ── */
const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpProbe: vi.fn(),
  mcpApply: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpResetProbeFailures: vi.fn(),
  kirocrewConfig: vi.fn(),
  acpBackends: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

import { chooseToolRule, findRow, openDetails, renderMcpTab, stagedBar, toolRule } from './McpTabTestUtils'

// Every assertion waits on the mocked queries resolving and the list rendering.
const ROW_WAIT = { timeout: 5000 }

const RULE = /stops every tool on the same server/
const EXCEPTION = /One exception/
const SPARED = /stops only that tool/

const server: McpServer = {
  name: 'kirocrew-core',
  command: 'kirocrew-core-cmd',
  status: 'ok',
  source: 'kirocrew',
  enabled: true,
  tools: ['send_message', 'work_report'],
}

/** One `/api/acp-backends` row; only `mcp` matters to this surface. */
function probeRow(id: string, perToolDeny: string, policyId = id, spared?: string[]): AcpBackendProbe {
  return {
    id,
    policy_id: policyId,
    selectable: true,
    independent_setup: true,
    installed: 'installed',
    missing_components: [],
    install_command: '',
    // The server ships its own classification beside the reach
    // (`registry.PerToolDeny.costs_whole_server`).
    mcp: {
      per_tool_deny: perToolDeny,
      costs_whole_server: perToolDeny === 'whole-server' || perToolDeny === 'per-call',
      // The servers that reach spares, from the gateway's CONTROL_PLANE_SERVERS.
      ...(spared ? { spared_servers: spared } : {}),
      ineffective: [],
    },
  } as AcpBackendProbe
}

const BACKENDS = {
  backends: [
    probeRow('goose', 'whole-server', 'Goose', []),
    probeRow('codex', 'per-call', 'Codex', ['kirocrew-core', 'kirocrew-cron']),
    probeRow('claude', 'settings-file', 'claude', []),
    // An older gateway sends no list.
    probeRow('codex-old', 'per-call', 'Codex'),
  ],
}

let qc: QueryClient

function renderTab() {
  qc = renderMcpTab().qc
}

const thirdParty: McpServer = {
  name: 'github',
  command: 'github-cmd',
  status: 'ok',
  source: 'user',
  enabled: true,
  tools: ['create_issue', 'list_issues'],
}

/** Open the server's details and return its tool list. */
async function openTools(name = 'kirocrew-core', first = 'send_message'): Promise<HTMLElement> {
  const panel = within(await openDetails(name)).getByTestId('mcp-tools-panel')
  expect(within(panel).getByText(first, { selector: 'code' })).toBeInTheDocument()
  return panel
}

/**
 * Wait until the queries the line reads have settled, whatever they answered, so
 * an absence asserted afterwards is the component's answer and not a race with a
 * pending fetch. `keys` names the ones expected to settle in that test.
 */
async function settled(keys: string[] = ['kirocrewConfig', 'acpBackends']) {
  await waitFor(() => {
    for (const key of keys) expect(['success', 'error']).toContain(qc.getQueryState([key])?.status)
  }, ROW_WAIT)
}

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.mcpServers.mockResolvedValue([server])
  mockApi.acpBackends.mockResolvedValue(BACKENDS)
})

describe('McpTab: what turning one tool off costs on the harness in use (#11969)', () => {
  it('states the rule above the tools on a whole-server harness, before any choice', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'goose' } })
    renderTab()
    const panel = await openTools()
    const reach = await within(panel).findByTestId('mcp-deny-reach', undefined, ROW_WAIT)
    const rule = within(reach).getByText(RULE)
    expect(rule.textContent).toContain('goose')
    expect(rule).toHaveClass('text-text-strong')
    // A whole-server reach has no exception.
    expect(within(reach).queryByText(EXCEPTION)).toBeNull()
    // Above the list, so it is read before a rule is chosen.
    expect(reach.compareDocumentPosition(toolRule('send_message')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('on a per-call harness, Crew\'s own server shows only the tool-by-tool fact (#21334)', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'codex' } })
    renderTab()
    const panel = await openTools()
    const reach = await within(panel).findByTestId('mcp-deny-reach', undefined, ROW_WAIT)
    const spared = within(reach).getByText(SPARED)
    expect(spared.textContent).toContain('Codex')
    expect(spared).toHaveClass('text-muted')
    expect(within(reach).queryByText(RULE)).toBeNull()
    expect(within(reach).queryByText(EXCEPTION)).toBeNull()
  })

  it('on a per-call harness, any other server shows only the rule (#21334)', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'codex' } })
    mockApi.mcpServers.mockResolvedValue([server, thirdParty])
    renderTab()
    const panel = await openTools('github', 'create_issue')
    const reach = await within(panel).findByTestId('mcp-deny-reach', undefined, ROW_WAIT)
    expect(within(reach).getByText(RULE).textContent).toContain('Codex')
    expect(within(reach).queryByText(EXCEPTION)).toBeNull()
    expect(within(reach).queryByText(SPARED)).toBeNull()
  })

  it('keeps the rule and its exception on a gateway that sends no spared list', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'codex-old' } })
    renderTab()
    const panel = await openTools()
    const reach = await within(panel).findByTestId('mcp-deny-reach', undefined, ROW_WAIT)
    const rule = within(reach).getByText(RULE)
    const exception = within(reach).getByText(EXCEPTION)
    expect(rule.textContent).toContain('Codex')
    expect(exception.textContent).toContain('kirocrew-core')
    expect(exception).toHaveClass('text-muted')
    expect(rule.compareDocumentPosition(exception) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('says nothing on a harness whose tool-off stops only that tool', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'claude' } })
    renderTab()
    await openTools()
    await settled()
    expect(screen.queryByTestId('mcp-deny-reach')).toBeNull()
    expect(screen.queryByText(RULE)).toBeNull()
  })

  it('says nothing when the probe is refused (403 for a non-owner)', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'goose' } })
    mockApi.acpBackends.mockRejectedValue(new ApiError(403, 'forbidden', '{}'))
    renderTab()
    await openTools()
    await settled()
    expect(screen.queryByTestId('mcp-deny-reach')).toBeNull()
  })

  it('says nothing while the config is still loading', async () => {
    // The probe has answered; without the config there is no harness to name.
    mockApi.kirocrewConfig.mockReturnValue(new Promise(() => {}))
    renderTab()
    await openTools()
    await settled(['acpBackends'])
    expect(screen.queryByTestId('mcp-deny-reach')).toBeNull()
  })

  it('stays inside the tool list: with no details open the page shows nothing', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'goose' } })
    renderTab()
    await findRow('kirocrew-core')
    await settled()
    expect(screen.queryByTestId('mcp-deny-reach')).toBeNull()
  })

  it('only declares: the tool still turns off on a whole-server harness', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'goose' } })
    renderTab()
    const panel = await openTools()
    await within(panel).findByTestId('mcp-deny-reach', undefined, ROW_WAIT)
    expect(toolRule('send_message')).toBeEnabled()
    chooseToolRule('send_message', 'off')
    await waitFor(() => expect(toolRule('send_message')).toHaveValue('off'))
    // Staged like every other switch, so Apply is what turns it off.
    expect(stagedBar()).toHaveTextContent('1 change not applied yet')
  })
})
